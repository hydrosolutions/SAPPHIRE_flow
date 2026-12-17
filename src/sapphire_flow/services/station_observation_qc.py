"""Plan 540 M3b: Stage 1 QC for observations loaded by the station tools.

⛔ A COPY of ``flows/ingest_observations.py::_evaluate_qc_window`` (and the
logic of its private ``_aggregate_qc_status``), deliberately not shared: the live
ingest path stays untouched. Keep the two in lockstep; the parity test
``tests/unit/services/test_station_observation_qc.py::TestParityWithLiveIngest``
is the only guard against drift.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from sapphire_flow.services.qc import Stage1QualityChecker, resolve_selection
from sapphire_flow.services.qc_datum import (
    add_observation_datum_details,
    obs_qc_rule_version,
    obs_skipped_rules,
    shift_observations_for_water_level_datum,
)
from sapphire_flow.services.station_qc_overrides import (
    resolve_configured_station_qc,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.domain import QcFlag
from sapphire_flow.types.enums import QcStatus
from sapphire_flow.types.ids import ObservationId
from sapphire_flow.types.observation import Observation

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from uuid import UUID

    from sapphire_flow.protocols.stores import (
        ClimBaselineStore,
        ObservationStore,
        TenantStore,
    )
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.domain import QcRuleSet, StationQcOverride
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.observation import RawObservation
    from sapphire_flow.types.station import StationConfig

QC_CONTEXT = timedelta(hours=2)
DATUM_SKIP_VERSION_SUFFIX = "-datum-skip"
USABLE_STATUSES: frozenset[QcStatus] = frozenset(
    {QcStatus.QC_PASSED, QcStatus.QC_UNCHECKED}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class QcZeroRuleGroup:
    station_id: StationId
    parameter: str
    inferred_time_step_seconds: float | None
    reason: Literal["no_cadence_inferable", "no_rule_declares_it"]


@dataclass(frozen=True, kw_only=True, slots=True)
class Stage1QcReport:
    counts: dict[str, int]
    rule_version: str
    zero_rule_groups: tuple[QcZeroRuleGroup, ...]
    stale: bool
    baseline_ran: bool
    statuses: dict[ObservationId, QcStatus]
    # The flags each judged row received (empty when the evaluation was stale).
    flags: dict[ObservationId, tuple[QcFlag, ...]] = field(
        default_factory=dict[ObservationId, tuple[QcFlag, ...]]
    )


def _empty_counts() -> dict[str, int]:
    return {
        "passed": 0,
        "failed": 0,
        "suspect": 0,
        "unchecked": 0,
        "unjudged": 0,
        "rechecked": 0,
        "newly_checked": 0,
        "stale_evaluation": 0,
    }


def _aggregate(flags: list[QcFlag], *, rules_ran: bool) -> QcStatus:
    if not flags:
        return QcStatus.QC_PASSED if rules_ran else QcStatus.QC_UNCHECKED
    if any(f.status == QcStatus.QC_FAILED for f in flags):
        return QcStatus.QC_FAILED
    return QcStatus.QC_SUSPECT


def run_stage1_qc(
    all_obs: list[Observation],
    obs_store: ObservationStore | None,
    baseline_store: ClimBaselineStore,
    station_id: StationId,
    parameter: str,
    qc_rules: QcRuleSet,
    *,
    station_networks: Mapping[StationId, str],
    datum: float | None,
    overrides: tuple[StationQcOverride, ...],
    target_ids: frozenset[ObservationId],
    time_step: timedelta | None = None,
) -> Stage1QcReport:
    """``obs_store=None`` evaluates in memory (dry run) and writes nothing."""
    version = obs_qc_rule_version(parameter, datum)
    statuses = {o.id: o.qc_status for o in all_obs}
    pending_obs = [
        o for o in all_obs if o.id in target_ids and o.qc_status is QcStatus.RAW
    ]
    baselines = baseline_store.fetch_baselines(station_id, parameter)
    if not pending_obs:
        return Stage1QcReport(
            counts=_empty_counts(),
            rule_version=version,
            zero_rule_groups=(),
            stale=False,
            baseline_ran=bool(baselines),
            statuses=statuses,
        )

    pending_ids = {o.id for o in pending_obs}
    qc_observations = shift_observations_for_water_level_datum(
        all_obs, parameter=parameter, datum=datum
    )
    skipped = obs_skipped_rules(parameter, datum)
    checked = Stage1QualityChecker().check_with_coverage(
        observations=qc_observations,
        rule_set=qc_rules,
        overrides=list(overrides),
        baselines=baselines,
        station_networks=station_networks,
        skipped_rule_ids=skipped,
        time_step=time_step,
    )
    flags = add_observation_datum_details(
        checked.flags,
        raw_observations=all_obs,
        shifted_observations=qc_observations,
        parameter=parameter,
        datum=datum,
    )
    selection = resolve_selection(
        qc_observations,
        qc_rules,
        station_networks=station_networks,
        skipped_rule_ids=skipped,
        time_step=time_step,
    )
    unresolved = {key for key, (_, n_rules) in selection.items() if n_rules == 0}
    zero_rule_groups: list[QcZeroRuleGroup] = []
    for station_key, parameter_key in sorted(
        unresolved, key=lambda k: (str(k[0]), k[1])
    ):
        inferred, _ = selection[(station_key, parameter_key)]
        reason: Literal["no_cadence_inferable", "no_rule_declares_it"] = (
            "no_cadence_inferable" if inferred is None else "no_rule_declares_it"
        )
        zero_rule_groups.append(
            QcZeroRuleGroup(
                station_id=station_key,
                parameter=parameter_key,
                inferred_time_step_seconds=(
                    inferred.total_seconds() if inferred is not None else None
                ),
                reason=reason,
            )
        )

    obs_by_id = {obs.id: obs for obs in all_obs}
    updates = [
        (
            obs_by_id[obs_id],
            _aggregate(
                obs_flags,
                rules_ran=(obs_by_id[obs_id].station_id, obs_by_id[obs_id].parameter)
                not in unresolved
                and obs_id in checked.judged,
            ),
            obs_flags,
        )
        for obs_id, obs_flags in flags.items()
        if obs_id in pending_ids
    ]
    if obs_store is not None and not obs_store.update_qc_batch_if_current(
        updates, qc_rule_version=version
    ):
        counts = _empty_counts()
        counts["stale_evaluation"] = len(updates)
        return Stage1QcReport(
            counts=counts,
            rule_version=version,
            zero_rule_groups=(),
            stale=True,
            baseline_ran=bool(baselines),
            statuses=statuses,
        )

    rechecked_ids = {o.id for o in pending_obs if o.qc_status == QcStatus.QC_UNCHECKED}
    counts = _empty_counts()
    for obs, status, _ in updates:
        statuses[obs.id] = status
        zero_rule = (obs.station_id, obs.parameter) in unresolved
        counts["rechecked" if obs.id in rechecked_ids else "newly_checked"] += 1
        if status == QcStatus.QC_PASSED:
            counts["passed"] += 1
        elif status == QcStatus.QC_FAILED:
            counts["failed"] += 1
        elif status == QcStatus.QC_UNCHECKED and zero_rule:
            counts["unchecked"] += 1
        elif status == QcStatus.QC_UNCHECKED:
            counts["unjudged"] += 1
        else:
            counts["suspect"] += 1
    return Stage1QcReport(
        counts=counts,
        rule_version=version,
        zero_rule_groups=tuple(zero_rule_groups),
        stale=False,
        baseline_ran=bool(baselines),
        statuses=statuses,
        flags={obs.id: tuple(obs_flags) for obs, _, obs_flags in updates},
    )


def qc_loaded_observations(
    *,
    station: StationConfig,
    parameter: str,
    raws: Sequence[RawObservation],
    first: UtcDatetime,
    last: UtcDatetime,
    datum: float | None,
    observations: ObservationStore | None,
    baselines: ClimBaselineStore,
    qc_rules: QcRuleSet,
    tenants: TenantStore,
    clock: Callable[[], UtcDatetime],
    new_id: Callable[[], UUID],
    context: Sequence[Observation] = (),
    time_step: timedelta | None = None,
) -> tuple[Stage1QcReport, list[Observation]]:
    """Stage 1 QC over a load: its rows plus a `QC_CONTEXT` lead-in before `first`.

    With a store the rows were already stored: they and their neighbours are read
    back through the QC-context reader and their verdicts are written. With
    ``observations=None`` the rows are judged in memory as RAW (plus `context`,
    already-stored readings that only serve as neighbours) and nothing is written.
    Returns the report and every observation it covered. `time_step` forces the
    cadence the rules are chosen for (default: inferred from the rows, as the load
    tool does); the lead-in and `context` rows then only serve as neighbours.
    """
    window_end = ensure_utc(last + timedelta(microseconds=1))
    window_start = ensure_utc(first - QC_CONTEXT)
    qc_store: ObservationStore | None = None
    if observations is not None:
        qc_store = observations.qc_context_reader()
        all_obs = qc_store.fetch_observations(
            station.id, parameter, window_start, window_end
        )
        loaded = {(r.timestamp, r.source) for r in raws}
        target_ids = frozenset(
            o.id for o in all_obs if (o.timestamp, o.source) in loaded
        )
    else:
        loaded_obs = [
            Observation(
                id=ObservationId(new_id()),
                station_id=r.station_id,
                timestamp=r.timestamp,
                parameter=r.parameter,
                value=r.value,
                source=r.source,
                rating_curve_id=r.rating_curve_id,
                rating_curve_correction_version=r.rating_curve_correction_version,
                qc_status=QcStatus.RAW,
                qc_flags=[],
                qc_rule_version=None,
                created_at=clock(),
            )
            for r in raws
        ]
        all_obs = sorted(
            [*context, *loaded_obs], key=lambda o: (o.timestamp, o.source.value)
        )
        target_ids = frozenset(o.id for o in loaded_obs)
    report = run_stage1_qc(
        all_obs,
        qc_store,
        baselines,
        station.id,
        parameter,
        qc_rules,
        station_networks={station.id: station.network},
        datum=datum,
        overrides=resolve_configured_station_qc([station], qc_rules, tenants).overrides,
        target_ids=target_ids,
        time_step=time_step,
    )
    return report, all_obs
