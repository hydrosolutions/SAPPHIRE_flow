from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Literal, cast

import structlog
from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from prefect.runtime import flow_run, task_run

from sapphire_flow.config.provisional_rating import RatingStationAdmission
from sapphire_flow.exceptions import ConfigurationError, DeliveryCollisionError
from sapphire_flow.flows.bafu_ingest import dispatch_bafu_captures
from sapphire_flow.flows.onboarding_observations import (
    onboarding_capture_scopes,
    restrict_onboarding_rows,
)
from sapphire_flow.services.qc import Stage1QualityChecker, resolve_selection
from sapphire_flow.services.qc_datum import (
    add_observation_datum_details,
    obs_qc_rule_version,
    obs_skipped_rules,
    shift_observations_for_water_level_datum,
)
from sapphire_flow.services.station_qc_overrides import (
    is_ingest_station_judged,
    resolve_configured_station_qc,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    FetchOutcomeCause,
    GaugingStatus,
    PipelineCheckType,
    PipelineHealthStatus,
    QcStatus,
    StationKind,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    import httpx

    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.config.river_stations import HydroScraperConfig
    from sapphire_flow.flows.bafu_ingest import BafuCaptureWriter, BafuDispatchResult
    from sapphire_flow.flows.native_ingest import NativeCaptureDispatch
    from sapphire_flow.protocols.adapters import BatchStationDataSource
    from sapphire_flow.protocols.native_capture import (
        NativeCaptureReader,
        NativeCaptureWriter,
    )
    from sapphire_flow.protocols.stores import ObservationStore
    from sapphire_flow.services.rating_reconciliation import RatingReconciliationResult
    from sapphire_flow.store.calculated_station_formula_store import PgFormulaStore
    from sapphire_flow.store.clim_baseline_store import PgClimBaselineStore
    from sapphire_flow.store.observation_store import PgObservationStore
    from sapphire_flow.store.station_store import PgStationStore
    from sapphire_flow.types.bafu_unit_registry import BafuUnitRegistry
    from sapphire_flow.types.bafu_write_result import BafuWriteResult
    from sapphire_flow.types.calculated_station import ComponentWeight
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.domain import QcFlag, QcRuleSet, StationQcOverride
    from sapphire_flow.types.ids import ObservationId, StationId
    from sapphire_flow.types.native_capture import CaptureRecoveryWindow
    from sapphire_flow.types.observation import (
        HydroScraperBatchResult,
        Observation,
        RawObservation,
        StationFetchOutcome,
    )
    from sapphire_flow.types.rating_reconciliation import RatingHeldSource
    from sapphire_flow.types.station import StationConfig
    from sapphire_flow.types.station_qc import ThresholdConfigOutcome

log = structlog.get_logger(__name__)


@dataclass(frozen=True, kw_only=True, slots=True)
class IngestResult:
    stations_polled: int
    observations_fetched: int
    observations_stored: int
    observations_skipped: int
    qc_passed: int
    qc_failed: int
    qc_suspect: int
    qc_stale_evaluation: int = 0
    qc_unchecked: int = 0
    # Plan 323 T4 (D5): readings whose group selected rules but which no rule
    # could judge. Stored `QC_UNCHECKED` like `qc_unchecked`, counted apart so
    # the zero-rule count keeps its meaning; the two add up to the stored
    # `QC_UNCHECKED` rows.
    qc_unjudged: int = 0
    # Plan 317 T1: of the rows QC judged this run, how many were re-examined
    # after being stored `QC_UNCHECKED` by an earlier run, and how many were
    # judged for the first time. Kept apart so the effect is visible rather
    # than inferred from a total.
    qc_rechecked: int = 0
    qc_newly_checked: int = 0
    stations_failed: int
    errors: tuple[str, ...]
    # Plan 015 step 2.5 — calculated-station derivation (0 when no calculated stations).
    bafu_unit_results: tuple[BafuWriteResult, ...] = ()
    observations_derived: int = 0
    observations_missing: int = 0
    qc_threshold_pending: int = 0
    qc_threshold_rejected: int = 0
    qc_threshold_not_applicable: int = 0
    rating_results: tuple[RatingReconciliationResult, ...] = ()
    native_capture_backlog: tuple[tuple[StationId, int | None], ...] = ()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _validate_dated_backfill_bounds(
    start: UtcDatetime | None,
    end: UtcDatetime | None,
    now: UtcDatetime,
) -> None:
    if (
        start is None
        or end is None
        or start >= end
        or end > now
        or end - start > timedelta(days=366)
    ):
        raise ConfigurationError(
            "dated rating backfill requires scoped past bounds up to 366 days"
        )


@task(name="reconcile-native-rating", cache_policy=NO_CACHE)
def _reconcile_native_ratings_task(
    writer: object,
    config: object,
    now: UtcDatetime,
    *,
    station_ids: list[str] | None = None,
    start: UtcDatetime | None = None,
    end: UtcDatetime | None = None,
    explicit_backfill: bool = False,
) -> tuple[RatingReconciliationResult, ...]:
    from dataclasses import replace
    from uuid import UUID

    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.services.rating_reconciliation import (
        RatingDerivedWriter,
        RatingReconciliationResult,
        RatingReconciliationState,
        reconcile_rating_window,
    )
    from sapphire_flow.types.ids import StationId

    configured = getattr(config, "provisional_ratings", ())
    bindings = [item.to_domain() for item in configured]
    if station_ids is not None:
        requested = {StationId(UUID(identity)) for identity in station_ids}
        bindings = [binding for binding in bindings if binding.station_id in requested]
        if {binding.station_id for binding in bindings} != requested:
            raise ConfigurationError(
                "rating backfill stations require explicit opt-in bindings"
            )
    if not bindings:
        return ()
    if explicit_backfill and any(binding.dated_selection for binding in bindings):
        if not station_ids:
            raise ConfigurationError("dated rating backfill requires explicit stations")
        _validate_dated_backfill_bounds(start, end, now)
    try:
        dhm = _load_adapter_config()
        if not isinstance(dhm, DhmConfig) or writer is None:
            raise ValueError(
                "native rating requires DHM config and transactional writer"
            )
    except Exception:
        return tuple(
            RatingReconciliationResult(
                station_id=binding.station_id,
                state=RatingReconciliationState.HELD,
                accepted=0,
                rejected=0,
                failed_chunks=1,
                reasons=("source_identity_mismatch",),
            )
            for binding in bindings
        )
    outcomes = []
    run_started = perf_counter()
    midnight = ensure_utc(now.replace(hour=0, minute=0, second=0, microsecond=0))
    for binding in bindings:
        station_started = perf_counter()
        if binding.dated_selection and explicit_backfill:
            binding = replace(binding, dated_backfill=True)
        lower = start or ensure_utc(
            midnight - timedelta(days=binding.reconciliation_days)
        )
        upper = end or now
        windows = [(lower, upper)]
        if start is None and end is None and midnight < now:
            windows = [(lower, midnight), (midnight, now)]
        parts = []
        for window_start, window_end in windows:
            try:
                parts.append(
                    reconcile_rating_window(
                        cast("RatingDerivedWriter", writer),
                        binding,
                        dhm,
                        start=window_start,
                        end=window_end,
                        at=now,
                    )
                )
            except Exception:
                parts.append(
                    RatingReconciliationResult(
                        station_id=binding.station_id,
                        state=RatingReconciliationState.HELD,
                        accepted=0,
                        rejected=0,
                        failed_chunks=1,
                        reasons=("storage_error",),
                    )
                )
        failed = sum(part.failed_chunks for part in parts)
        from sapphire_flow.types.rating_reconciliation import AuditRecordState

        audit_states = [part.audit_record_state for part in parts]
        outcomes.append(
            RatingReconciliationResult(
                station_id=binding.station_id,
                state=RatingReconciliationState.HELD
                if failed
                else RatingReconciliationState.COMPLETE,
                accepted=sum(part.accepted for part in parts),
                rejected=sum(part.rejected for part in parts),
                failed_chunks=failed,
                reasons=tuple(
                    sorted({reason for part in parts for reason in part.reasons})
                ),
                inserted=sum(part.inserted for part in parts),
                held_count=sum(part.held_count for part in parts),
                qc_unassessed=sum(part.qc_unassessed for part in parts),
                audit_record_state=AuditRecordState.FAILED
                if AuditRecordState.FAILED in audit_states
                else AuditRecordState.RECORDED
                if audit_states
                and all(state is AuditRecordState.RECORDED for state in audit_states)
                else None,
            )
        )
        log.info(
            "ingest.rating_reconciliation_station",
            station_id=str(binding.station_id),
            window_days=(upper - lower).days,
            state=outcomes[-1].state.value,
            failed_chunks=failed,
            duration_s=round(perf_counter() - station_started, 1),
        )
    log.info(
        "ingest.rating_reconciliation_complete",
        stations=len(bindings),
        duration_s=round(perf_counter() - run_started, 1),
    )
    return tuple(outcomes)


def _load_qc_rules() -> QcRuleSet:
    from sapphire_flow.config.qc_rules import resolve_qc_rules

    rule_set, _source = resolve_qc_rules()
    return rule_set


def load_adapter_config() -> HydroScraperConfig | DhmConfig:
    from sapphire_flow.config._overlay import (
        _resolve_overlay_paths,  # pyright: ignore[reportPrivateUsage]
    )
    from sapphire_flow.config.river_stations import load_river_station_config

    config_path = os.environ.get("SAPPHIRE_CONFIG")
    return load_river_station_config(
        Path(config_path) if config_path is not None else None,
        _resolve_overlay_paths(),
    )


def _load_adapter_config() -> HydroScraperConfig | DhmConfig:
    return load_adapter_config()


# Plan 217 (M-G1) D3: the `fetch_latest_timestamp` cursor parameter, keyed
# explicitly by StationKind. Replaces the old `"water_level" if LAKE else
# "discharge"` binary, which silently read a WEATHER station's cursor from
# its (usually absent, always wrong) discharge watermark. This governs the
# CURSOR only — not what the adapter polls, which the adapter decides for
# itself from the station configs it is handed.
_CURSOR_PARAMETER_BY_KIND: dict[StationKind, str] = {
    StationKind.RIVER: "discharge",
    StationKind.LAKE: "water_level",
    StationKind.WEATHER: "precipitation",
}


def _cursor_parameter_for_kind(kind: StationKind) -> str:
    try:
        return _CURSOR_PARAMETER_BY_KIND[kind]
    except KeyError:
        raise ConfigurationError(
            f"No cursor parameter mapping for station kind: {kind!r}"
        ) from None


def _cursor_parameter_for_station(station: StationConfig) -> str:
    if station.network == "dhm" and station.station_kind == StationKind.RIVER:
        return "water_level"
    return _cursor_parameter_for_kind(station.station_kind)


def _dhm_http_client(config: DhmConfig) -> httpx.Client:
    import httpx

    return httpx.Client(timeout=config.timeout_s, verify=True, follow_redirects=False)


def _fetch_configured_dhm(
    config: DhmConfig,
    station_configs: list[StationConfig],
    since: dict[StationId, UtcDatetime],
    now: UtcDatetime,
    *,
    request_clock: Callable[[], UtcDatetime] | None = None,
) -> HydroScraperBatchResult:
    from sapphire_flow.adapters.dhm import DhmAdapter

    # Allocate only once fetch is ready; construction and fetch share the lifetime.
    with _dhm_http_client(config) as client:
        adapter = DhmAdapter(
            config=config,
            http_client=client,
            clock=lambda: now,
            request_clock=request_clock,
        )
        return _fetch_observations_task(adapter, station_configs, since)


def _aggregate_qc_status(flags: list[QcFlag], *, rules_ran: bool = True) -> QcStatus:
    """Plan 272 T2b: an empty flag list means one of two OPPOSITE things.

    With a rule that judged the reading, it means that rule found nothing
    wrong — `QC_PASSED`. With none, nothing was checked at all, which used to
    be stored as the same clean pass. `rules_ran=False` separates them — and,
    since Plan 323 T4, it is per READING: a group can select rules none of
    which could judge a given reading (no neighbour, no baseline).
    """
    if not flags:
        return QcStatus.QC_PASSED if rules_ran else QcStatus.QC_UNCHECKED
    if any(f.status == QcStatus.QC_FAILED for f in flags):
        return QcStatus.QC_FAILED
    return QcStatus.QC_SUSPECT


# ---------------------------------------------------------------------------
# Prefect tasks
# ---------------------------------------------------------------------------


def _resolve_fetch_observations_run_name() -> str:
    params = task_run.parameters or {}
    since = params.get("since") or {}
    if since:
        earliest = min(since.values())
        return f"fetch-observations-{earliest:%Y-%m-%dT%H}"
    scheduled = task_run.scheduled_start_time
    if scheduled is not None:
        return f"fetch-observations-{scheduled:%Y-%m-%dT%H}"
    return "fetch-observations"


@task(
    name="fetch-observations",
    task_run_name=_resolve_fetch_observations_run_name,
    cache_policy=NO_CACHE,
)
def _fetch_observations_task(
    adapter: BatchStationDataSource,
    station_configs: list[StationConfig],
    since: dict[StationId, UtcDatetime],
) -> HydroScraperBatchResult:
    # Plan 175 T3: the typed batch method, NOT the `StationDataSource`
    # Protocol's list façade — per-station failure causes (D9) are only
    # observable here, and this flow needs them to report a truthful
    # `stations_failed` (D8) instead of silently swallowing failures.
    # Minor fix (round 2): typed against `BatchStationDataSource` (a narrow
    # capability Protocol), not the concrete `HydroScraperAdapter` — any
    # adapter offering this method (e.g. `ReplayStationAdapter`) works here.
    return adapter.fetch_observations_batch(station_configs, since)


def _fetch_failure_category(
    cause: FetchOutcomeCause,
) -> Literal["provider", "configuration", "resource", "unattempted", "other"]:
    match cause:
        case (
            FetchOutcomeCause.RATE_LIMITED
            | FetchOutcomeCause.HTTP_STATUS_ERROR
            | FetchOutcomeCause.TRANSPORT_ERROR
            | FetchOutcomeCause.MALFORMED_RESPONSE
        ):
            return "provider"
        case FetchOutcomeCause.CONFIGURATION_ERROR:
            return "configuration"
        case FetchOutcomeCause.RESOURCE_LIMIT:
            return "resource"
        case FetchOutcomeCause.BATCH_ABORTED:
            return "unattempted"
        case _:
            return "other"


def _lookback_capped_intervals(
    config: DhmConfig,
    stations: list[StationConfig],
    since: dict[StationId, UtcDatetime],
    now: UtcDatetime,
    observations: list[RawObservation],
) -> list[dict[str, object]]:
    """Intervals the bounded DHM poll abandoned: `[old cursor, first new reading]`.

    The adapter clamps each start to `now - lookback`; `end` is the first newly
    fetched reading (polling drops a reading exactly at its start), or None
    while the station stays silent.
    """
    clamp_start = now - timedelta(days=config.polling_lookback_days)
    first_new: dict[StationId, UtcDatetime] = {}
    for obs in observations:
        known = first_new.get(obs.station_id)
        if known is None or obs.timestamp < known:
            first_new[obs.station_id] = obs.timestamp
    return [
        {
            "station_id": str(s.id),
            "start": since[s.id].isoformat(),
            "end": first_new[s.id].isoformat() if s.id in first_new else None,
        }
        for s in stations
        if s.network == "dhm"
        and s.station_kind == StationKind.RIVER
        and since[s.id] < clamp_start
    ]


def _fetch_health_detail(
    outcomes: tuple[StationFetchOutcome, ...],
) -> dict[str, object]:
    failed = [o for o in outcomes if o.failure_cause is not None]
    failure_counts: dict[str, int] = {}
    categories: dict[str, int] = {}
    for outcome in failed:
        if outcome.failure_cause is None:
            continue
        category = _fetch_failure_category(outcome.failure_cause)
        categories[category] = categories.get(category, 0) + 1
        cause_value = outcome.failure_cause.value
        failure_counts[cause_value] = failure_counts.get(cause_value, 0) + 1
    return {
        "stations_polled": len(outcomes),
        "stations_fetch_failed": len(failed),
        "failure_counts_by_cause": failure_counts,
        "failure_counts_by_category": categories,
        "failed_station_ids": sorted(str(o.station_id) for o in failed),
        "stations_parameter_withheld": sum(
            bool(o.parameter_diagnostics) for o in outcomes
        ),
        "parameter_diagnostics": [
            {
                "station_id": str(o.station_id),
                "parameter": "discharge",
                "reason": d.reason.value,
            }
            for o in outcomes
            for d in o.parameter_diagnostics
        ],
    }


def _fetch_health_status(
    *, stations_polled: int, stations_fetch_failed: int
) -> PipelineHealthStatus:
    # T3 design detail (plan §Residual forks #2): with a handful of onboarded
    # stations an absolute-count rule is honest where a percentage threshold
    # would be noise. "Any failure is invisible" is the defect being fixed —
    # so any nonzero failure count is at least WARNING; every eligible
    # station failing is CRITICAL (the whole run produced nothing).
    if stations_fetch_failed == 0:
        return PipelineHealthStatus.OK
    if stations_polled > 0 and stations_fetch_failed >= stations_polled:
        return PipelineHealthStatus.CRITICAL
    return PipelineHealthStatus.WARNING


@dataclass(frozen=True, kw_only=True, slots=True)
class ZeroRuleGroup:
    """Plan 318 T1: one `(station, parameter)` group that resolved zero rules.

    The reason separates two regimes with different fixes — a cadence that
    could not be inferred at all, versus one no rule declares.
    """

    station_id: StationId
    parameter: str
    inferred_time_step_seconds: float | None
    reason: Literal["no_cadence_inferable", "no_rule_declares_it"]


@dataclass(frozen=True, kw_only=True, slots=True)
class QcTaskOutcome:
    """Plan 318 T1: what `_run_qc_task` reports back.

    ⚠️ It used to return `counts` alone, so the station, parameter and inferred
    cadence existed ONLY inside the `qc.no_rules_selected` log call and could
    not reach a health record. Widening this return is what makes the record
    writable at all.
    """

    counts: dict[str, int]
    zero_rule_groups: tuple[ZeroRuleGroup, ...]
    unjudged_groups: tuple[UnjudgedGroup, ...] = ()
    evaluated_ids: tuple[ObservationId, ...] = ()
    recovery_holds: tuple[RatingHeldSource, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class UnjudgedGroup:
    """Plan 323 T4 (D4, D5): a group that selected rules, with pending readings
    none of them could judge — stored `QC_UNCHECKED`, reported in their own
    health record, not alarmed on.

    ⛔ A zero-rule group is never also reported here: zero-rule wins.
    """

    station_id: StationId
    parameter: str
    inferred_time_step_seconds: float | None
    observation_ids: tuple[ObservationId, ...]


def _append_zero_rule_health_record(
    pipeline_health_store: object | None,
    *,
    checked_at: UtcDatetime,
    groups: tuple[ZeroRuleGroup, ...],
    totals: dict[str, int],
) -> None:
    """Plan 318 T1. Shaped after `_append_fetch_health_record` below — same
    no-op on a missing store, same best-effort try/except.

    ⛔ Two differences from that helper, both deliberate:
    - **Nothing is written when `groups` is empty.** An always-written record
      is noise, and the absence IS the healthy signal the T2 probe reads.
    - **One record per RUN**, carrying every affected group, not one per group:
      a fleet-wide cadence problem must not write hundreds of records for one
      cause.
    """
    if not groups or pipeline_health_store is None:
        return
    append = getattr(pipeline_health_store, "append_health_record", None)
    if not callable(append):
        return

    from sapphire_flow.types.pipeline import PipelineHealthRecord

    detail: dict[str, object] = {
        "zero_rule_groups": [
            {
                "station_id": str(g.station_id),
                "parameter": g.parameter,
                "inferred_time_step_seconds": g.inferred_time_step_seconds,
                "reason": g.reason,
            }
            for g in groups
        ],
        "groups_affected": len(groups),
        "observations_unchecked": totals["unchecked"],
        "observations_passed": totals["passed"],
        "observations_failed": totals["failed"],
        "observations_suspect": totals["suspect"],
        # Plan 317 T1: `QC_UNCHECKED` is no longer terminal, so a record must
        # say how much of this run was re-examination of earlier unchecked
        # rows — otherwise a falling `observations_unchecked` cannot be told
        # from a quiet feed.
        "observations_rechecked": totals["rechecked"],
        "observations_newly_checked": totals["newly_checked"],
    }
    try:
        append(
            PipelineHealthRecord(
                check_type=PipelineCheckType.OBSERVATION_QC_UNCHECKED,
                checked_at=checked_at,
                status=PipelineHealthStatus.WARNING,
                subject="ingest_observations",
                detail=detail,
                cycle_time=None,
                created_at=checked_at,
            )
        )
    except Exception as exc:  # noqa: BLE001 - best-effort telemetry write
        log.warning(
            "pipeline.health_record_write_failed",
            check_type=PipelineCheckType.OBSERVATION_QC_UNCHECKED.value,
            subject="ingest_observations",
            error=str(exc),
        )


def _append_unjudged_health_record(
    pipeline_health_store: object | None,
    *,
    checked_at: UtcDatetime,
    groups: tuple[UnjudgedGroup, ...],
    totals: dict[str, int],
) -> None:
    """Plan 323 T4 (D5). Shaped after `_append_zero_rule_health_record`, under
    its own check type, which the watchdog does NOT probe.

    ⛔ A separate record, not a reason inside the zero-rule one: the watchdog
    reads only the LATEST zero-rule record, so a run carrying only unjudged
    readings would otherwise hide an earlier run's real alarm and post a false
    recovery.
    ⚠️ Observation ids are written as strings: they are UUIDs, the JSONB
    column has no serializer for them, and a failed insert here is only
    logged — the record would vanish while every fake-store test passed.
    ⚠️ A reading stays pending while unjudged, so it is re-reported on every
    run in its window: count distinct ids across records, never records.
    """
    if not groups or pipeline_health_store is None:
        return
    append = getattr(pipeline_health_store, "append_health_record", None)
    if not callable(append):
        return

    from sapphire_flow.types.pipeline import PipelineHealthRecord

    detail: dict[str, object] = {
        "reason": "no_check_could_run",
        "unjudged_groups": [
            {
                "station_id": str(g.station_id),
                "parameter": g.parameter,
                "inferred_time_step_seconds": g.inferred_time_step_seconds,
                "observation_ids": [str(obs_id) for obs_id in g.observation_ids],
            }
            for g in groups
        ],
        "groups_affected": len(groups),
        "observations_unjudged": totals["unjudged"],
    }
    try:
        append(
            PipelineHealthRecord(
                check_type=PipelineCheckType.OBSERVATION_QC_UNJUDGED,
                checked_at=checked_at,
                status=PipelineHealthStatus.WARNING,
                subject="ingest_observations",
                detail=detail,
                cycle_time=None,
                created_at=checked_at,
            )
        )
    except Exception as exc:  # noqa: BLE001 - best-effort telemetry write
        log.warning(
            "pipeline.health_record_write_failed",
            check_type=PipelineCheckType.OBSERVATION_QC_UNJUDGED.value,
            subject="ingest_observations",
            error=str(exc),
        )


def _append_fetch_health_record(
    pipeline_health_store: object | None,
    *,
    checked_at: UtcDatetime,
    outcomes: tuple[StationFetchOutcome, ...],
    unit_dispatch: BafuDispatchResult | None = None,
    lookback_capped: list[dict[str, object]] | None = None,
    ingest_paused_station_ids: list[str] | None = None,
    onboarding_raw_station_ids: list[str] | None = None,
    onboarding_dispatch: NativeCaptureDispatch | None = None,
) -> None:
    # Best-effort (mirrors flows/collect_bafu_observations.py's identically
    # -shaped helper): a health-store outage must never fail the ingest run
    # itself, and unit tests that don't inject a store simply no-op here.
    if pipeline_health_store is None:
        return
    append = getattr(pipeline_health_store, "append_health_record", None)
    if not callable(append):
        return

    from sapphire_flow.types.pipeline import PipelineHealthRecord

    detail = _fetch_health_detail(outcomes)
    # Informational only: a capped station is not a failure.
    detail["lookback_capped"] = lookback_capped or []
    # Informational only: paused stations are not polled and not failures.
    detail["ingest_paused_station_ids"] = ingest_paused_station_ids or []
    if onboarding_raw_station_ids:
        detail["onboarding_raw_station_ids"] = onboarding_raw_station_ids
    failed_station_ids = {
        outcome.station_id
        for outcome in outcomes
        if outcome.failure_cause is not None
        or (not outcome.observations and outcome.parameter_diagnostics)
    }
    if unit_dispatch is not None:
        failed_station_ids.update(unit_dispatch.failed_station_ids)
    if onboarding_dispatch is not None:
        failed_station_ids.update(onboarding_dispatch.failed_station_ids)
        detail["onboarding_capture_failed_station_ids"] = sorted(
            str(s) for s in onboarding_dispatch.failed_station_ids
        )
        detail["onboarding_capture_errors"] = list(onboarding_dispatch.errors)
    status = _fetch_health_status(
        stations_polled=detail["stations_polled"],  # type: ignore[arg-type]
        stations_fetch_failed=len(failed_station_ids),
    )
    if unit_dispatch is not None:
        detail["unit_capture_results"] = [
            {
                "batch_id": str(result.batch_id),
                "status": result.status.value,
                "applicability": result.applicability.value,
                "quarantined": result.counts.quarantined if result.counts else None,
            }
            for result in unit_dispatch.results
        ]
        detail["unit_capture_failed_station_ids"] = sorted(
            str(s) for s in unit_dispatch.failed_station_ids
        )
        detail["unit_capture_errors"] = list(unit_dispatch.errors)
        detail["unit_refresh_due_station_ids"] = sorted(
            str(s) for s in unit_dispatch.refresh_due_station_ids
        )
        if status is PipelineHealthStatus.OK and (
            unit_dispatch.failed_station_ids
            or unit_dispatch.refresh_due_station_ids
            or any(
                result.counts is not None and result.counts.quarantined
                for result in unit_dispatch.results
            )
        ):
            status = PipelineHealthStatus.WARNING
    if status is PipelineHealthStatus.OK and detail["stations_parameter_withheld"]:
        status = PipelineHealthStatus.WARNING
    try:
        append(
            PipelineHealthRecord(
                check_type=PipelineCheckType.OBSERVATION_INGEST_FETCH,
                checked_at=checked_at,
                status=status,
                subject="ingest_observations",
                detail=detail,
                cycle_time=None,
                created_at=checked_at,
            )
        )
    except Exception as exc:  # noqa: BLE001 - best-effort telemetry write
        log.warning(
            "pipeline.health_record_write_failed",
            check_type=PipelineCheckType.OBSERVATION_INGEST_FETCH.value,
            subject="ingest_observations",
            error=str(exc),
        )


@task(
    name="store-raw-observations",
    task_run_name="store-raw-observations",
    cache_policy=NO_CACHE,
)
def _store_raw_task(
    obs_store: PgObservationStore,
    observations: list[RawObservation],
) -> int:
    ids = obs_store.store_raw_observations(observations)
    return len(ids)


# Plan 317 T1 (the owner's decision in 272 T2b item 8): `QC_UNCHECKED` is NOT
# terminal. "No rule could be selected for this group" is usually a TRANSIENT
# condition — a station's first row of the day, a feed catching up after an
# outage, a window that straddled a gap — so the row is picked up again and
# re-judged once the window holds enough context.
# ⛔ This is the IN-MEMORY pick-up set, never a filter on the fetch below: the
# unfiltered fetch is what supplies the already-checked neighbours that cadence
# inference and the temporal rules need.
_QC_PICKUP_STATUSES: frozenset[QcStatus] = frozenset(
    {QcStatus.RAW, QcStatus.QC_UNCHECKED}
)


def _empty_qc_counts() -> dict[str, int]:
    # `rechecked` / `newly_checked` (Plan 317 T1) split the rows counted above
    # by what they were BEFORE this run, so re-examination is visible in its
    # own right rather than inferred from a total that moved.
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


def _configured_station_qc(
    all_stations: list[StationConfig],
    qc_rules: QcRuleSet,
    tenant_store: object | None,
) -> ThresholdConfigOutcome:
    """Plan 402 T1: the resolution itself now lives in
    `services/station_qc_overrides.py::resolve_configured_station_qc` (so a
    route can call it too, without a flow-module import); ingest keeps only
    its own logging, unchanged."""
    outcome = resolve_configured_station_qc(all_stations, qc_rules, tenant_store)
    for subject in outcome.pending:
        log.info("ingest.qc_threshold_pending", subject=subject)
    for subject in (*outcome.rejected, *outcome.not_applicable):
        log.warning("ingest.qc_threshold_unapplied", subject=subject)
    return outcome


def _append_threshold_config_health_record(
    pipeline_health_store: object | None,
    *,
    checked_at: UtcDatetime,
    outcome: ThresholdConfigOutcome,
) -> None:
    if pipeline_health_store is None or not (
        outcome.rejected or outcome.not_applicable
    ):
        return
    append = getattr(pipeline_health_store, "append_health_record", None)
    if not callable(append):
        return
    from sapphire_flow.types.pipeline import PipelineHealthRecord

    try:
        append(
            PipelineHealthRecord(
                check_type=PipelineCheckType.OBSERVATION_QC_THRESHOLD_CONFIG,
                checked_at=checked_at,
                status=PipelineHealthStatus.WARNING,
                subject="ingest_observations",
                detail={
                    "rejected": list(outcome.rejected),
                    "not_applicable": list(outcome.not_applicable),
                },
                cycle_time=None,
                created_at=checked_at,
            )
        )
    except Exception as exc:  # noqa: BLE001 - best-effort health record
        log.warning("pipeline.health_record_write_failed", error=str(exc))


class QcWindowMode(Enum):
    ORDINARY_AND_RECOVERY = "ordinary_and_recovery"
    RECOVERY_ONLY = "recovery_only"


@task(
    name="run-qc-and-update",
    task_run_name="run-qc-{station_id}-{parameter}",
    cache_policy=NO_CACHE,
)
def _run_qc_task(
    obs_store: ObservationStore,
    baseline_store: PgClimBaselineStore,
    station_id: StationId,
    parameter: str,
    qc_rules: QcRuleSet,
    now: UtcDatetime,
    *,
    station_networks: Mapping[StationId, str],
    datum: float | None = None,
    context_window_hours: float = 2.0,
    fetched_times: tuple[UtcDatetime, ...] = (),
    overrides: tuple[StationQcOverride, ...] = (),
    recovery_windows: tuple[CaptureRecoveryWindow, ...] = (),
    window_mode: QcWindowMode = QcWindowMode.ORDINARY_AND_RECOVERY,
) -> QcTaskOutcome:
    window_start = ensure_utc(now - timedelta(hours=context_window_hours))
    window_end = ensure_utc(now + timedelta(hours=1))
    if fetched_times:
        window_start = ensure_utc(
            min(
                window_start,
                min(fetched_times) - timedelta(hours=context_window_hours),
            )
        )
        window_end = ensure_utc(
            max(
                window_end,
                max(fetched_times) + timedelta(microseconds=1),
            )
        )

    if window_mode is QcWindowMode.RECOVERY_ONLY:
        ordinary = QcTaskOutcome(counts=_empty_qc_counts(), zero_rule_groups=())
    else:
        all_obs = obs_store.fetch_observations(
            station_id=station_id,
            parameter=parameter,
            start=window_start,
            end=window_end,
        )
        ordinary = _evaluate_qc_window(
            all_obs,
            obs_store,
            baseline_store,
            station_id,
            parameter,
            qc_rules,
            station_networks=station_networks,
            datum=datum,
            overrides=overrides,
        )
    if not recovery_windows:
        return ordinary
    from sapphire_flow.protocols.native_capture import CaptureQcRecoveryReader
    from sapphire_flow.types.rating_reconciliation import (
        RatingHeldSource,
        RatingHoldReason,
        RatingInputsUnavailable,
    )

    if not isinstance(obs_store, CaptureQcRecoveryReader):
        raise ConfigurationError("native recovery requires a bounded QC reader")
    parts = [ordinary]
    evaluated = set(ordinary.evaluated_ids)
    holds: list[RatingHeldSource] = []
    for recovery in recovery_windows:
        try:
            context = obs_store.fetch_capture_qc_window(
                recovery,
                context_window_hours=context_window_hours,
                excluded_ids=frozenset(evaluated),
            )
            part = _evaluate_qc_window(
                list(context.observations),
                obs_store,
                baseline_store,
                station_id,
                parameter,
                qc_rules,
                station_networks=station_networks,
                datum=datum,
                overrides=overrides,
                target_ids=context.target_ids,
            )
            parts.append(part)
            evaluated.update(part.evaluated_ids)
        except RatingInputsUnavailable as exc:
            holds.extend(exc.held)
        except Exception:
            holds.append(
                RatingHeldSource(
                    observation_id=None,
                    source_version_sha256=None,
                    reason=RatingHoldReason.STORAGE_ERROR,
                )
            )
    totals = {
        key: sum(part.counts[key] for part in parts) for key in _empty_qc_counts()
    }
    unjudged: dict[tuple[StationId, str, float | None], set[ObservationId]] = {}
    for part in parts:
        for group in part.unjudged_groups:
            key = (group.station_id, group.parameter, group.inferred_time_step_seconds)
            unjudged.setdefault(key, set()).update(group.observation_ids)
    return QcTaskOutcome(
        counts=totals,
        zero_rule_groups=tuple(
            dict.fromkeys(group for part in parts for group in part.zero_rule_groups)
        ),
        unjudged_groups=tuple(
            UnjudgedGroup(
                station_id=key[0],
                parameter=key[1],
                inferred_time_step_seconds=key[2],
                observation_ids=tuple(sorted(ids, key=str)),
            )
            for key, ids in unjudged.items()
        ),
        evaluated_ids=tuple(sorted(evaluated, key=str)),
        recovery_holds=tuple(holds),
    )


def _evaluate_qc_window(
    all_obs: list[Observation],
    obs_store: ObservationStore,
    baseline_store: PgClimBaselineStore,
    station_id: StationId,
    parameter: str,
    qc_rules: QcRuleSet,
    *,
    station_networks: Mapping[StationId, str],
    datum: float | None,
    overrides: tuple[StationQcOverride, ...],
    target_ids: frozenset[ObservationId] | None = None,
) -> QcTaskOutcome:
    if not all_obs:
        return QcTaskOutcome(counts=_empty_qc_counts(), zero_rule_groups=())

    pending_obs = [
        o
        for o in all_obs
        if (
            o.qc_status in _QC_PICKUP_STATUSES
            if target_ids is None
            else o.id in target_ids and o.qc_status is QcStatus.RAW
        )
    ]
    if not pending_obs:
        return QcTaskOutcome(counts=_empty_qc_counts(), zero_rule_groups=())

    pending_ids = {o.id for o in pending_obs}
    # Plan 317 T1: a row an earlier run could not judge. Its new verdict
    # overwrites the old one (272:847) — there is no verdict history.
    rechecked_ids = {o.id for o in pending_obs if o.qc_status == QcStatus.QC_UNCHECKED}

    baselines = baseline_store.fetch_baselines(station_id, parameter)

    qc_observations = shift_observations_for_water_level_datum(
        all_obs,
        parameter=parameter,
        datum=datum,
    )
    checker = Stage1QualityChecker()
    checked = checker.check_with_coverage(
        observations=qc_observations,
        rule_set=qc_rules,
        overrides=list(overrides),
        baselines=baselines,
        station_networks=station_networks,
        skipped_rule_ids=obs_skipped_rules(parameter, datum),
    )
    flags = add_observation_datum_details(
        checked.flags,
        raw_observations=all_obs,
        shifted_observations=qc_observations,
        parameter=parameter,
        datum=datum,
    )

    # Plan 272 T3: what did selection actually resolve? Computed over the SAME
    # rows `check` saw, so the two agree by construction.
    selection = resolve_selection(
        qc_observations,
        qc_rules,
        station_networks=station_networks,
        skipped_rule_ids=obs_skipped_rules(parameter, datum),
    )
    unresolved = {key for key, (_, n_rules) in selection.items() if n_rules == 0}
    # Plan 318 T1: the same facts the warning carries, kept as VALUES so they
    # can reach a health record. Before this they existed only inside the log
    # call and the record could not be written at all.
    zero_rule_groups: list[ZeroRuleGroup] = []
    ordered = sorted(unresolved, key=lambda k: (str(k[0]), k[1]))
    for station_key, parameter_key in ordered:
        inferred, _ = selection[(station_key, parameter_key)]
        reason: Literal["no_cadence_inferable", "no_rule_declares_it"] = (
            "no_cadence_inferable" if inferred is None else "no_rule_declares_it"
        )
        seconds = inferred.total_seconds() if inferred is not None else None
        zero_rule_groups.append(
            ZeroRuleGroup(
                station_id=station_key,
                parameter=parameter_key,
                inferred_time_step_seconds=seconds,
                reason=reason,
            )
        )
        log.warning(
            "qc.no_rules_selected",
            station_id=str(station_key),
            parameter=parameter_key,
            inferred_time_step_seconds=seconds,
            reason=reason,
            outcome="qc_unchecked",
        )

    counts: dict[str, int] = _empty_qc_counts()
    version = obs_qc_rule_version(parameter, datum)
    obs_by_id = {obs.id: obs for obs in all_obs}
    unjudged_ids: dict[tuple[StationId, str], list[ObservationId]] = {}
    updates = [
        (
            obs_by_id[obs_id],
            _aggregate_qc_status(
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
    if not obs_store.update_qc_batch_if_current(updates, qc_rule_version=version):
        counts["stale_evaluation"] = len(updates)
        return QcTaskOutcome(
            counts=counts,
            zero_rule_groups=(),
            evaluated_ids=tuple(sorted(pending_ids, key=str)),
        )
    for obs_id, obs_flags in flags.items():
        if obs_id not in pending_ids:
            continue
        obs_for_id = obs_by_id[obs_id]
        group = (obs_for_id.station_id, obs_for_id.parameter)
        # Plan 323 T4: passed only if some selected rule actually judged this
        # reading. Zero-rule wins: an unresolved group's readings are counted
        # and reported as zero-rule, never also as unjudged.
        zero_rule = group in unresolved
        status = _aggregate_qc_status(
            obs_flags,
            rules_ran=not zero_rule and obs_id in checked.judged,
        )
        if obs_id in rechecked_ids:
            counts["rechecked"] += 1
        else:
            counts["newly_checked"] += 1
        for flag in obs_flags:
            if flag.status == QcStatus.QC_FAILED:
                obs = obs_by_id[obs_id]
                log.debug(
                    "qc.rejected",
                    station_id=str(station_id),
                    parameter=parameter,
                    rule_id=flag.rule_id,
                    value=obs.value,
                    threshold=flag.detail,
                )
        if status == QcStatus.QC_PASSED:
            counts["passed"] += 1
        elif status == QcStatus.QC_FAILED:
            counts["failed"] += 1
        elif status == QcStatus.QC_UNCHECKED and zero_rule:
            # ⛔ NOT `suspect`: a group nothing checked and a group a rule
            # found odd are different facts, and the counter is what an
            # operator reads.
            counts["unchecked"] += 1
        elif status == QcStatus.QC_UNCHECKED:
            counts["unjudged"] += 1
            unjudged_ids.setdefault(group, []).append(obs_id)
        else:
            counts["suspect"] += 1

    unjudged_groups: list[UnjudgedGroup] = []
    for (station_key, parameter_key), ids in sorted(
        unjudged_ids.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])
    ):
        inferred, _ = selection[(station_key, parameter_key)]
        seconds = inferred.total_seconds() if inferred is not None else None
        unjudged_groups.append(
            UnjudgedGroup(
                station_id=station_key,
                parameter=parameter_key,
                inferred_time_step_seconds=seconds,
                observation_ids=tuple(sorted(ids, key=str)),
            )
        )
        log.info(
            "qc.no_check_could_run",
            station_id=str(station_key),
            parameter=parameter_key,
            inferred_time_step_seconds=seconds,
            observations=len(ids),
            outcome="qc_unchecked",
        )

    return QcTaskOutcome(
        counts=counts,
        zero_rule_groups=tuple(zero_rule_groups),
        unjudged_groups=tuple(unjudged_groups),
        evaluated_ids=tuple(sorted(pending_ids, key=str)),
    )


def _component_eligible(cfg: StationConfig | None) -> bool:
    # Read-time defensive check (Plan 015 §Tiered Derivation): the formula trigger is a
    # write-time guarantee only. A component that is no longer gauged+operational is
    # treated exactly like a missing observation.
    return (
        cfg is not None
        and cfg.gauging_status == GaugingStatus.GAUGED
        and cfg.station_status.value == "operational"
    )


def _skip_reason(
    weights: list[ComponentWeight],
    best_by_component: dict[StationId, dict[UtcDatetime, Observation]],
    eligible: dict[StationId, bool],
    timestamp: UtcDatetime,
) -> str:
    for weight in weights:
        cid = weight.component_station_id
        if not eligible[cid]:
            return f"component {cid} not gauged+operational"
        obs = best_by_component[cid].get(timestamp)
        if obs is None:
            return f"component {cid} missing observation"
        if obs.qc_status not in (QcStatus.QC_PASSED, QcStatus.QC_SUSPECT):
            return f"component {cid} qc_status={obs.qc_status.value}"
    return "unknown"


@task(
    name="derive-calculated-stations",
    task_run_name="derive-calculated-stations",
    cache_policy=NO_CACHE,
)
def _derive_calculated_task(
    obs_store: PgObservationStore,
    formula_store: PgFormulaStore,
    station_store: PgStationStore,
    calculated: list[StationConfig],
    raw_obs: list[RawObservation],
    now: UtcDatetime,
) -> dict[str, int]:
    from uuid import uuid4

    from sapphire_flow.services.component_derivation import (
        DERIVATION_RULE_VERSION,
        derive_point,
        select_by_precedence,
    )
    from sapphire_flow.types.enums import ObservationSource
    from sapphire_flow.types.ids import ObservationId
    from sapphire_flow.types.observation import Observation

    counts = {"derived": 0, "missing": 0}
    formulas = formula_store.fetch_formulas_for_stations([s.id for s in calculated])
    if not formulas:
        return counts

    # Re-read current component status at derivation time (§Tiered Derivation): Flow 2
    # runs in AUTOCOMMIT, so the step-2.0 snapshot may be stale if a component was
    # suspended/decommissioned between selection and derivation.
    station_by_id: dict[StationId, StationConfig] = {
        s.id: s for s in station_store.fetch_all_stations()
    }

    to_store: list[Observation] = []
    for (calc_id, parameter), weights in formulas.items():
        component_ids = [w.component_station_id for w in weights]
        component_id_set = set(component_ids)
        eligible = {
            cid: _component_eligible(station_by_id.get(cid)) for cid in component_ids
        }
        # Derivation window = the timestamps some component reported this run for the
        # formula's parameter. Empty ⇒ nothing to derive (never a placeholder for a
        # timestamp no component reported).
        candidate_ts = sorted(
            {
                o.timestamp
                for o in raw_obs
                if o.station_id in component_id_set and o.parameter == parameter
            }
        )
        if not candidate_ts:
            continue

        window_start = candidate_ts[0]
        window_end = ensure_utc(candidate_ts[-1] + timedelta(seconds=1))
        best_by_component: dict[StationId, dict[UtcDatetime, Observation]] = {}
        for cid in component_ids:
            if not eligible[cid]:
                best_by_component[cid] = {}
                continue
            grouped: dict[UtcDatetime, list[Observation]] = {}
            for row in obs_store.fetch_observations(
                station_id=cid,
                parameter=parameter,
                start=window_start,
                end=window_end,
            ):
                grouped.setdefault(row.timestamp, []).append(row)
            best_by_component[cid] = {
                ts: best
                for ts, group in grouped.items()
                if (best := select_by_precedence(group)) is not None
            }

        for ts in candidate_ts:
            resolved = [
                (w, best_by_component[w.component_station_id].get(ts)) for w in weights
            ]
            point = derive_point(resolved)
            to_store.append(
                Observation(
                    id=ObservationId(uuid4()),
                    station_id=calc_id,
                    timestamp=ts,
                    parameter=parameter,
                    value=point.value,
                    source=ObservationSource.COMPONENT_DERIVED,
                    rating_curve_id=None,
                    rating_curve_correction_version=None,
                    qc_status=point.qc_status,
                    qc_flags=point.qc_flags,
                    qc_rule_version=(
                        DERIVATION_RULE_VERSION if point.value is not None else None
                    ),
                    created_at=now,
                )
            )
            if point.value is None:
                counts["missing"] += 1
                log.info(
                    "observation.derivation_skipped",
                    calculated_station_id=str(calc_id),
                    parameter=parameter,
                    timestamp=ts.isoformat(),
                    reason=_skip_reason(weights, best_by_component, eligible, ts),
                )
            else:
                counts["derived"] += 1

    if to_store:
        obs_store.store_observations(to_store)
    log.info(
        "ingest.derivation_complete",
        derived=counts["derived"],
        missing=counts["missing"],
    )
    return counts


# ---------------------------------------------------------------------------
# Flow
# ---------------------------------------------------------------------------


def _resolve_ingest_observations_run_name() -> str:
    scheduled = flow_run.scheduled_start_time
    if scheduled is not None:
        return f"ingest-obs-{scheduled:%Y-%m-%dT%H}"
    return "ingest-obs"


@flow(
    name="ingest-observations",
    log_prints=False,
    flow_run_name=_resolve_ingest_observations_run_name,
)
def ingest_observations_flow(
    station_store: object = None,
    obs_store: object = None,
    baseline_store: object = None,
    alert_store: object = None,
    adapter: object = None,
    qc_rules: object = None,
    deployment_config: object = None,
    clock: object = None,
    formula_store: object = None,
    pipeline_health_store: object = None,
    tenant_store: object = None,
    context_window_hours: float = 2.0,
    default_lookback_hours: float = 1.0,
    qc_obs_store: object = None,
    bafu_unit_registry: object = None,
    bafu_unit_writer: object = None,
    rating_derived_store: object = None,
    native_capture_store: object = None,
    rating_backfill_station_ids: list[str] | None = None,
    rating_backfill_start: datetime | None = None,
    rating_backfill_end: datetime | None = None,
    historical_tenant_code: str | None = None,
    historical_station_ids: list[str] | None = None,
    historical_start: datetime | None = None,
    historical_end: datetime | None = None,
) -> IngestResult:
    historical_fields = (
        historical_tenant_code,
        historical_station_ids,
        historical_start,
        historical_end,
    )
    if any(value is not None for value in historical_fields):
        dependencies = (
            station_store,
            obs_store,
            baseline_store,
            alert_store,
            adapter,
            qc_rules,
            deployment_config,
            clock,
            formula_store,
            pipeline_health_store,
            tenant_store,
            qc_obs_store,
            bafu_unit_registry,
            bafu_unit_writer,
            rating_derived_store,
            native_capture_store,
        )
        if (
            any(value is None for value in historical_fields)
            or any(value is not None for value in dependencies)
            or any(
                value is not None
                for value in (
                    rating_backfill_station_ids,
                    rating_backfill_start,
                    rating_backfill_end,
                )
            )
            or context_window_hours != 2.0
            or "SAPPHIRE_BAFU_UNIT_INGEST_CONFIG" in os.environ
        ):
            raise ConfigurationError(
                "Historical capture requires complete native-only parameters"
            )
        from sapphire_flow.flows.historical_ingest import run_historical_ingest

        return run_historical_ingest(
            tenant_code=cast("str", historical_tenant_code),
            station_ids=cast("list[str]", historical_station_ids),
            start=cast("datetime", historical_start),
            end=cast("datetime", historical_end),
        )
    if clock is None:
        clock = lambda: ensure_utc(datetime.now(UTC))  # noqa: E731

    unit_config = None
    unit_config_path = os.environ.get("SAPPHIRE_BAFU_UNIT_INGEST_CONFIG")
    if unit_config_path is not None:
        from sapphire_flow.config.bafu_units import load_bafu_unit_ingest_config

        if bafu_unit_registry is not None or bafu_unit_writer is not None:
            raise ConfigurationError(
                "BAFU unit config cannot override injected dependencies"
            )
        unit_config = load_bafu_unit_ingest_config(Path(unit_config_path))
        bafu_unit_registry = unit_config.registry

    # --- Production setup ---
    _conn: object = None
    if station_store is None:
        from sapphire_flow.flows._db import setup_production_stores

        database_url = os.environ["DATABASE_URL"]
        if unit_config is not None:
            from sqlalchemy.engine import make_url

            from sapphire_flow.store.bafu_unit_writer import (
                PgBafuUnitWriter,
                bafu_unit_transaction_factory,
            )

            bafu_unit_writer = PgBafuUnitWriter(
                bafu_unit_transaction_factory(make_url(database_url)),
                quota=unit_config.quota,
            )
        _conn, stores = setup_production_stores(database_url)
        rating_derived_store = stores["rating_derived_store"]
        if native_capture_store is None:
            from uuid import uuid4

            from sqlalchemy.engine import make_url

            from sapphire_flow.store.native_capture_store import PgNativeCaptureStore
            from sapphire_flow.store.rating_derived_store import (
                rating_transaction_factory,
            )

            native_capture_store = PgNativeCaptureStore(
                rating_transaction_factory(make_url(database_url)),
                clock=cast("Callable[[], UtcDatetime]", clock),
                id_gen=uuid4,
            )
        station_store = stores["station_store"]  # type: ignore[assignment]
        obs_store = stores["obs_store"]  # type: ignore[assignment]
        qc_obs_store = stores["qc_obs_store"]
        baseline_store = stores["baseline_store"]  # type: ignore[assignment]
        alert_store = stores["alert_store"]  # type: ignore[assignment]
        formula_store = stores["formula_store"]  # type: ignore[assignment]
        tenant_store = stores["tenant_store"]
        if pipeline_health_store is None:
            pipeline_health_store = stores["pipeline_health_store"]  # type: ignore[assignment]

    if deployment_config is None:
        config_path = os.environ.get("SAPPHIRE_CONFIG")
        if config_path is not None:
            from sapphire_flow.config.deployment import load_config

            deployment_config = load_config(config_path)

    if rating_backfill_station_ids is not None:
        if (
            not rating_backfill_station_ids
            or rating_backfill_start is None
            or rating_backfill_end is None
        ):
            raise ConfigurationError(
                "rating backfill requires stations and explicit bounds"
            )
        from uuid import UUID

        from sapphire_flow.flows.native_ingest import (
            discover_native_recovery,
            native_capture_bindings,
        )

        requested = {UUID(identity) for identity in rating_backfill_station_ids}
        configured_ratings = {
            item.station_id: item
            for item in getattr(deployment_config, "provisional_ratings", ())
        }
        if not requested <= configured_ratings.keys():
            raise ConfigurationError(
                "rating backfill stations require explicit opt-in bindings"
            )
        backfill_now = cast("Callable[[], UtcDatetime]", clock)()
        backfill_start = ensure_utc(rating_backfill_start)
        backfill_end = ensure_utc(rating_backfill_end)
        if any(configured_ratings[sid].dated_selection for sid in requested):
            _validate_dated_backfill_bounds(backfill_start, backfill_end, backfill_now)
        bindings = tuple(
            binding
            for binding in native_capture_bindings(deployment_config)
            if binding.station_id in requested
            and binding.station_admission is RatingStationAdmission.OPERATIONAL_ONLY
        )
        totals = _empty_qc_counts()
        failed_qc: set[StationId] = set()
        backfill_errors: list[str] = []
        backlog: tuple[tuple[StationId, int | None], ...] = ()
        if bindings:
            if obs_store is None or baseline_store is None:
                raise ConfigurationError(
                    "native backfill requires observation and baseline stores"
                )
            if qc_obs_store is None:
                qc_obs_store = cast("ObservationStore", obs_store).qc_context_reader()
            if qc_rules is None:
                qc_rules = _load_qc_rules()
            configured_stations = []
            for binding in bindings:
                station = cast("PgStationStore", station_store).fetch_station(
                    binding.station_id
                )
                if (
                    station is None
                    or station.tenant_id != binding.tenant_id
                    or station.network != "dhm"
                ):
                    raise ConfigurationError("native backfill station scope mismatch")
                configured_stations.append(station)
            threshold = _configured_station_qc(
                configured_stations, cast("QcRuleSet", qc_rules), tenant_store
            )
            recovery = discover_native_recovery(
                cast("NativeCaptureReader | None", native_capture_store),
                bindings,
                now=backfill_now,
                start=backfill_start,
                end=backfill_end,
            )
            backlog = recovery.backlog
            failed_qc.update(recovery.failed_station_ids)
            backfill_errors.extend(recovery.errors)
            networks = {station.id: station.network for station in configured_stations}
            for station in configured_stations:
                windows = tuple(
                    window
                    for window in recovery.windows
                    if window.station_id == station.id
                )
                if not windows:
                    continue
                try:
                    outcome = _run_qc_task(
                        cast("ObservationStore", qc_obs_store),
                        cast("PgClimBaselineStore", baseline_store),
                        station.id,
                        "water_level",
                        cast("QcRuleSet", qc_rules),
                        backfill_now,
                        station_networks=networks,
                        datum=station.water_level_datum_masl,
                        context_window_hours=context_window_hours,
                        overrides=threshold.overrides,
                        recovery_windows=windows,
                        window_mode=QcWindowMode.RECOVERY_ONLY,
                    )
                    for key in totals:
                        totals[key] += outcome.counts[key]
                    if outcome.recovery_holds:
                        failed_qc.add(station.id)
                        backfill_errors.extend(
                            f"native_qc_recovery_held:{station.id}:{held.reason.value}"
                            for held in outcome.recovery_holds
                        )
                    _append_zero_rule_health_record(
                        pipeline_health_store,
                        checked_at=backfill_now,
                        groups=outcome.zero_rule_groups,
                        totals=outcome.counts,
                    )
                    _append_unjudged_health_record(
                        pipeline_health_store,
                        checked_at=backfill_now,
                        groups=outcome.unjudged_groups,
                        totals=outcome.counts,
                    )
                except ConfigurationError:
                    raise
                except Exception:
                    failed_qc.add(station.id)
                    backfill_errors.append(
                        f"native_qc_recovery_held:{station.id}:storage_error"
                    )
        results = _reconcile_native_ratings_task(
            rating_derived_store,
            deployment_config,
            backfill_now,
            station_ids=rating_backfill_station_ids,
            start=backfill_start,
            end=backfill_end,
            explicit_backfill=True,
        )
        return IngestResult(
            stations_polled=0,
            observations_fetched=0,
            observations_stored=0,
            observations_skipped=0,
            qc_passed=totals["passed"],
            qc_failed=totals["failed"],
            qc_suspect=totals["suspect"],
            qc_unchecked=totals["unchecked"],
            qc_unjudged=totals["unjudged"],
            qc_rechecked=totals["rechecked"],
            qc_newly_checked=totals["newly_checked"],
            qc_stale_evaluation=totals["stale_evaluation"],
            stations_failed=len(failed_qc),
            errors=tuple(backfill_errors),
            rating_results=results,
            native_capture_backlog=backlog,
        )
    if rating_backfill_start is not None or rating_backfill_end is not None:
        raise ConfigurationError("rating backfill bounds require explicit stations")

    if (bafu_unit_registry is None) != (bafu_unit_writer is None):
        raise ConfigurationError("BAFU unit registry and writer are required together")

    dhm_config: DhmConfig | None = None
    if adapter is None:
        import httpx

        from sapphire_flow.adapters.hydro_scraper import HydroScraperAdapter
        from sapphire_flow.config.dhm import DhmConfig

        adapter_config = _load_adapter_config()
        if isinstance(adapter_config, DhmConfig):
            if bafu_unit_registry is not None:
                raise ConfigurationError(
                    "BAFU unit configuration cannot govern DHM ingest"
                )
            dhm_config = adapter_config
        else:
            adapter = HydroScraperAdapter(
                endpoint=adapter_config.endpoint,
                http_client=httpx.Client(timeout=30.0),
                unit_registry=cast("BafuUnitRegistry | None", bafu_unit_registry),
                clock=cast("Callable[[], UtcDatetime]", clock),
            )

    from sapphire_flow.adapters.hydro_scraper import HydroScraperAdapter

    if (
        isinstance(adapter, HydroScraperAdapter)
        and adapter.unit_registry != bafu_unit_registry
    ):
        raise ConfigurationError(
            "BAFU live adapter registry must match the atomic writer binding"
        )

    if qc_rules is None:
        qc_rules = _load_qc_rules()

    if deployment_config is None:
        config_path = os.environ.get("SAPPHIRE_CONFIG")
        if config_path is not None:
            from sapphire_flow.config.deployment import load_config

            deployment_config = load_config(config_path)

    if station_store is None:
        raise ConfigurationError("station_store is required but was not provided")
    if obs_store is None:
        raise ConfigurationError("obs_store is required but was not provided")
    if baseline_store is None:
        raise ConfigurationError("baseline_store is required but was not provided")

    if qc_obs_store is None:
        qc_obs_store = cast("ObservationStore", obs_store).qc_context_reader()

    now: UtcDatetime = clock()  # type: ignore[assignment]

    # --- Step 2.0: Fetch eligible stations (RIVER + LAKE + WEATHER) ---
    # Plan 217 (M-G1) D1: WEATHER joins the existing fetch rather than
    # getting its own flow.
    # `station_store` is typed `object` (see the parameter default above),
    # so pyright flags `fetch_all_stations` as an unknown attribute on all
    # three of the following calls alike; ignored consistently rather than
    # on just one of the three.
    river_stations = station_store.fetch_all_stations(  # type: ignore[attr-defined]
        kind=StationKind.RIVER
    )
    lake_stations = station_store.fetch_all_stations(  # type: ignore[attr-defined]
        kind=StationKind.LAKE
    )
    weather_stations = station_store.fetch_all_stations(  # type: ignore[attr-defined]
        kind=StationKind.WEATHER
    )
    all_stations = [*river_stations, *lake_stations, *weather_stations]
    threshold_config = _configured_station_qc(
        all_stations, cast("QcRuleSet", qc_rules), tenant_store
    )
    _append_threshold_config_health_record(
        pipeline_health_store, checked_at=now, outcome=threshold_config
    )
    # D2: "gauged" is a discharge concept (does this river/lake station have
    # a rating curve?) — it does not apply to weather stations, which gate
    # on station_status alone. Applying the GAUGED filter uniformly would
    # let a WEATHER station pass by the `gauging_status` DEFAULT rather than
    # by decision (`Station.gauging_status` defaults to GAUGED).
    eligible = [s for s in all_stations if is_ingest_station_judged(s)]
    rating_bindings = tuple(
        item.to_domain()
        for item in getattr(deployment_config, "provisional_ratings", ())
    )
    onboarding_scopes = onboarding_capture_scopes(
        dhm_config,
        all_stations,
        frozenset(binding.station_id for binding in rating_bindings),
        rating_bindings=rating_bindings,
    )
    onboarding_ids = frozenset(scope.station_id for scope in onboarding_scopes)
    reconciliation_station_ids = [
        str(binding.station_id)
        for binding in rating_bindings
        if binding.station_admission is RatingStationAdmission.OPERATIONAL_ONLY
        or binding.station_id in onboarding_ids
    ]
    onboarding = [s for s in all_stations if s.id in onboarding_ids]
    if any(not s.ingest_paused for s in onboarding) and not callable(
        getattr(native_capture_store, "commit_batch", None)
    ):
        raise ConfigurationError("DHM onboarding capture requires a native writer")

    if not eligible and not onboarding:
        log.info("ingest.no_stations")
        _append_fetch_health_record(pipeline_health_store, checked_at=now, outcomes=())
        return IngestResult(
            stations_polled=0,
            observations_fetched=0,
            observations_stored=0,
            observations_skipped=0,
            qc_passed=0,
            qc_failed=0,
            qc_suspect=0,
            stations_failed=0,
            errors=(),
            qc_threshold_pending=len(threshold_config.pending),
            qc_threshold_rejected=len(threshold_config.rejected),
            qc_threshold_not_applicable=len(threshold_config.not_applicable),
        )

    # Paused stations are not polled; they stay in `eligible` for QC, native
    # recovery and BAFU dispatch.
    polled = [s for s in [*eligible, *onboarding] if not s.ingest_paused]
    paused_ids = sorted(str(s.id) for s in [*eligible, *onboarding] if s.ingest_paused)
    onboarding_health_ids = sorted(str(s) for s in onboarding_ids)
    log.info("ingest.starting", stations=len(polled), paused=len(paused_ids))

    # --- Build since dict ---
    default_since = ensure_utc(now - timedelta(hours=default_lookback_hours))
    since: dict[StationId, UtcDatetime] = {}
    for station in polled:
        param = (
            "water_level"
            if station.id in onboarding_ids
            else _cursor_parameter_for_station(station)
        )
        latest = cast("ObservationStore", obs_store).fetch_latest_capture_timestamp(
            station.id, param
        )
        since[station.id] = latest if latest is not None else default_since

    from uuid import UUID

    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.flows.native_ingest import (
        discover_native_recovery,
        dispatch_native_captures,
        native_capture_bindings,
    )

    eligible_ids = {station.id for station in eligible}
    native_bindings = tuple(
        binding
        for binding in native_capture_bindings(deployment_config)
        if binding.station_id in eligible_ids
    )
    native_dhm = dhm_config
    if native_bindings and native_dhm is None:
        try:
            configured_adapter = _load_adapter_config()
            native_dhm = (
                configured_adapter
                if isinstance(configured_adapter, DhmConfig)
                else None
            )
        except Exception:
            native_dhm = None
    # --- Step 2.1: Fetch observations ---
    if not polled:
        # Every eligible station is paused: nothing to poll (the fetch task's run
        # name also needs a non-empty `since`).
        from sapphire_flow.types.observation import HydroScraperBatchResult

        batch_result = HydroScraperBatchResult(outcomes=())
    elif dhm_config is not None:
        batch_result = _fetch_configured_dhm(
            dhm_config,
            polled,
            since,
            now,
            request_clock=cast("Callable[[], UtcDatetime]", clock),
        )
    else:
        batch_result = _fetch_observations_task(adapter, polled, since)
    batch_result = restrict_onboarding_rows(batch_result, onboarding_ids)
    raw_obs = batch_result.observations
    log.info("ingest.fetch_complete", observations=len(raw_obs))

    # D8: the fetch health record is written IMMEDIATELY after fetch
    # reconciliation — before store/QC — so a later storage or QC failure
    # can never suppress this signal. This is the fix for T3's defect: a
    # mass-429 run used to report success because `raw_obs` being empty
    # short-circuited before any failure was ever recorded.
    lookback_capped = (
        _lookback_capped_intervals(dhm_config, polled, since, now, raw_obs)
        if dhm_config is not None
        else []
    )
    _append_fetch_health_record(
        pipeline_health_store,
        checked_at=now,
        outcomes=batch_result.outcomes,
        lookback_capped=lookback_capped,
        ingest_paused_station_ids=paused_ids,
        onboarding_raw_station_ids=onboarding_health_ids,
    )
    fetch_failed = batch_result.failed
    fetch_failed_station_ids = {o.station_id for o in fetch_failed}
    fetch_failed_station_ids.update(
        o.station_id
        for o in batch_result.outcomes
        if not o.observations and o.parameter_diagnostics
    )
    fetch_errors = tuple(
        f"fetch failed for {o.station_id}: {o.failure_cause.value} "  # type: ignore[union-attr]
        f"({o.failure_detail})"
        for o in fetch_failed
    )

    native_dispatch = dispatch_native_captures(
        batch_result,
        native_bindings,
        native_dhm,
        cast("NativeCaptureWriter | None", native_capture_store),
        flow_run_id=UUID(str(flow_run.id)) if flow_run.id else None,
    )
    onboarding_dispatch = dispatch_native_captures(
        batch_result,
        onboarding_scopes,
        dhm_config,
        cast("NativeCaptureWriter | None", native_capture_store),
        flow_run_id=UUID(str(flow_run.id)) if flow_run.id else None,
    )
    if onboarding_dispatch.failed_station_ids:
        _append_fetch_health_record(
            pipeline_health_store,
            checked_at=now,
            outcomes=batch_result.outcomes,
            lookback_capped=lookback_capped,
            ingest_paused_station_ids=paused_ids,
            onboarding_raw_station_ids=onboarding_health_ids,
            onboarding_dispatch=onboarding_dispatch,
        )
    native_recovery = discover_native_recovery(
        cast("NativeCaptureReader | None", native_capture_store),
        native_bindings,
        now=now,
    )

    unit_dispatch = dispatch_bafu_captures(
        batch_result,
        eligible,
        cast("BafuUnitRegistry | None", bafu_unit_registry),
        cast("BafuCaptureWriter | None", bafu_unit_writer),
    )
    if batch_result.captured_outcomes:
        _append_fetch_health_record(
            pipeline_health_store,
            checked_at=now,
            outcomes=batch_result.outcomes,
            unit_dispatch=unit_dispatch,
            lookback_capped=lookback_capped,
            ingest_paused_station_ids=paused_ids,
            onboarding_raw_station_ids=onboarding_health_ids,
            onboarding_dispatch=onboarding_dispatch,
        )
    if (
        not raw_obs
        and not batch_result.captured_outcomes
        and not native_recovery.windows
    ):
        log.info("ingest.no_new_data")
        return IngestResult(
            stations_polled=len(polled),
            observations_fetched=0,
            observations_stored=0,
            observations_skipped=0,
            qc_passed=0,
            qc_failed=0,
            qc_suspect=0,
            stations_failed=len(
                fetch_failed_station_ids
                | native_dispatch.failed_station_ids
                | onboarding_dispatch.failed_station_ids
                | native_recovery.failed_station_ids
            ),
            errors=(
                fetch_errors
                + native_dispatch.errors
                + onboarding_dispatch.errors
                + native_recovery.errors
            ),
            native_capture_backlog=native_recovery.backlog,
            rating_results=(
                _reconcile_native_ratings_task(
                    rating_derived_store,
                    deployment_config,
                    now,
                    station_ids=reconciliation_station_ids,
                )
                if getattr(deployment_config, "provisional_ratings", ())
                else ()
            ),
            qc_threshold_pending=len(threshold_config.pending),
            qc_threshold_rejected=len(threshold_config.rejected),
            qc_threshold_not_applicable=len(threshold_config.not_applicable),
        )

    # --- Step 2.2: Store raw observations ---
    # Captured station batches never reach the generic collision fallback.
    generic_obs = [
        row
        for row in raw_obs
        if row.station_id not in unit_dispatch.captured_station_ids
        and row.station_id not in onboarding_ids
        and not (
            row.station_id in native_dispatch.station_ids
            and row.parameter == "water_level"
            and row.source.value == "measured"
        )
    ]
    storage_failed_station_ids = (
        set(unit_dispatch.failed_station_ids)
        | set(native_dispatch.failed_station_ids)
        | set(onboarding_dispatch.failed_station_ids)
    )
    storage_errors = list(
        unit_dispatch.errors + native_dispatch.errors + onboarding_dispatch.errors
    )
    generic_stored = 0
    if generic_obs:
        try:
            generic_stored = _store_raw_task(obs_store, generic_obs)
        except DeliveryCollisionError:
            for station_id in {row.station_id for row in generic_obs}:
                station_rows = [
                    row for row in generic_obs if row.station_id == station_id
                ]
                try:
                    generic_stored += _store_raw_task(obs_store, station_rows)
                except DeliveryCollisionError:
                    storage_failed_station_ids.add(station_id)
                    storage_errors.append(f"delivery collision at station {station_id}")
                    log.warning("ingest.delivery_collision", station_id=str(station_id))
    stored_count = (
        generic_stored
        + unit_dispatch.observations_written
        + native_dispatch.observations_written
        + onboarding_dispatch.observations_written
    )
    stored_obs = [
        row for row in generic_obs if row.station_id not in storage_failed_station_ids
    ]
    stored_obs.extend(unit_dispatch.canonical_observations)
    stored_obs.extend(native_dispatch.canonical_observations)
    skipped_count = len(raw_obs) - stored_count
    log.info("ingest.store_complete", stored=stored_count, skipped=skipped_count)

    # --- Steps 2.3–2.4: QC per (station, parameter) ---
    station_params: set[tuple[StationId, str]] = {
        (o.station_id, o.parameter) for o in stored_obs
    }
    ordinary_station_params = frozenset(station_params)
    station_params.update(
        (window.station_id, "water_level") for window in native_recovery.windows
    )
    station_networks = {station.id: station.network for station in eligible}
    datums: dict[tuple[StationId, str], float | None] = {
        (station.id, "water_level"): station.water_level_datum_masl
        for station in eligible
    }

    totals = _empty_qc_counts()
    # Plan 318 T1: accumulated across every (station, parameter) so the run
    # writes ONE record carrying all of them, not one record per group.
    zero_rule_groups: list[ZeroRuleGroup] = []
    unjudged_groups: list[UnjudgedGroup] = []
    errors: list[str] = storage_errors + list(native_recovery.errors)
    qc_failed_station_ids: set[StationId] = set(native_recovery.failed_station_ids)
    dhm_station_ids = {
        s.id
        for s in eligible
        if s.network == "dhm" and s.station_kind == StationKind.RIVER
    }
    recovered_times: dict[tuple[StationId, str], list[UtcDatetime]] = {}
    for observation in stored_obs:
        if (
            observation.station_id in dhm_station_ids
            and observation.parameter == "water_level"
        ):
            recovered_times.setdefault(
                (observation.station_id, observation.parameter),
                [],
            ).append(observation.timestamp)

    for station_id, parameter in station_params:
        try:
            counts = _run_qc_task(
                cast("ObservationStore", qc_obs_store),
                baseline_store,
                station_id,
                parameter,
                qc_rules=qc_rules,
                now=now,
                station_networks=station_networks,
                datum=datums.get((station_id, parameter)),
                context_window_hours=context_window_hours,
                fetched_times=()
                if station_id in native_dispatch.station_ids
                else tuple(recovered_times.get((station_id, parameter), ())),
                overrides=threshold_config.overrides,
                recovery_windows=tuple(
                    window
                    for window in native_recovery.windows
                    if window.station_id == station_id and parameter == "water_level"
                ),
                window_mode=QcWindowMode.ORDINARY_AND_RECOVERY
                if (station_id, parameter) in ordinary_station_params
                else QcWindowMode.RECOVERY_ONLY,
            )
            if counts.recovery_holds:
                qc_failed_station_ids.add(station_id)
                errors.extend(
                    f"native_qc_recovery_held:{station_id}:{held.reason.value}"
                    for held in counts.recovery_holds
                )
            totals["passed"] += counts.counts["passed"]
            totals["failed"] += counts.counts["failed"]
            totals["suspect"] += counts.counts["suspect"]
            totals["unchecked"] += counts.counts["unchecked"]
            totals["unjudged"] += counts.counts["unjudged"]
            totals["rechecked"] += counts.counts["rechecked"]
            totals["newly_checked"] += counts.counts["newly_checked"]
            totals["stale_evaluation"] += counts.counts["stale_evaluation"]
            zero_rule_groups.extend(counts.zero_rule_groups)
            unjudged_groups.extend(counts.unjudged_groups)
        except ConfigurationError:
            raise
        except Exception as exc:
            log.warning(
                "ingest.qc_failed",
                station_id=str(station_id),
                parameter=parameter,
                error=str(exc),
            )
            errors.append(f"QC failed for {station_id}/{parameter}: {exc}")
            qc_failed_station_ids.add(station_id)

    log.info(
        "ingest.qc_complete",
        passed=totals["passed"],
        failed=totals["failed"],
        suspect=totals["suspect"],
        unchecked=totals["unchecked"],
        unjudged=totals["unjudged"],
        # Plan 317 T1: of the rows judged above, how many were re-examined
        # after an earlier run could not check them.
        rechecked=totals["rechecked"],
        newly_checked=totals["newly_checked"],
    )

    # Plan 318 T1: one record for the whole run, and ONLY when the condition
    # occurred. The absence of a record is the healthy signal the T2 probe
    # reads, which is why this is not written unconditionally like the fetch
    # record above.
    _append_zero_rule_health_record(
        pipeline_health_store,
        checked_at=now,
        groups=tuple(zero_rule_groups),
        totals=totals,
    )
    # Plan 323 T4 (D5): recorded, not alarmed on — its own check type.
    _append_unjudged_health_record(
        pipeline_health_store,
        checked_at=now,
        groups=tuple(unjudged_groups),
        totals=totals,
    )

    rating_results = (
        _reconcile_native_ratings_task(
            rating_derived_store,
            deployment_config,
            now,
            station_ids=reconciliation_station_ids,
        )
        if getattr(deployment_config, "provisional_ratings", ())
        else ()
    )

    # --- Step 2.5: Calculated-station derivation (Plan 015) ---
    # Sequential post-QC step (NOT a task.map fan-out): the QC loop finishing is the
    # barrier. Calculated stations were excluded from `eligible` by the GAUGED guard, so
    # this reads their components' just-QC'd observations. No-op when there are none.
    # Plan 217 (M-G1) D4: derivation is a discharge concept, restricted to
    # RIVER/LAKE explicitly — WEATHER now joins `all_stations` (D1) and,
    # unlike RIVER/LAKE, is not gated out of this filter by `gauging_status`
    # (D2), so a WEATHER station whose `gauging_status` happens to read
    # CALCULATED must still not reach derivation.
    derived = {"derived": 0, "missing": 0}
    calculated = [
        s
        for s in all_stations
        if s.gauging_status == GaugingStatus.CALCULATED
        and s.station_status.value == "operational"
        and s.station_kind in (StationKind.RIVER, StationKind.LAKE)
    ]
    if calculated and formula_store is not None:
        derived = _derive_calculated_task(
            obs_store,  # type: ignore[arg-type]
            formula_store,  # type: ignore[arg-type]
            station_store,  # type: ignore[arg-type]
            calculated,
            stored_obs,
            now,
        )
    elif calculated and formula_store is None:
        log.warning("ingest.derivation_skipped_no_store", calculated=len(calculated))

    # --- Steps 2.8–2.10: Observation alerts (v0: disabled by default) ---
    if deployment_config is not None and deployment_config.enable_observation_alerts:
        from sapphire_flow.services.observation_alert_checker import (
            check_observation_alerts,
        )

        if alert_store is None:
            raise ConfigurationError("alert_store is required but was not provided")
        check_observation_alerts(
            station_params=station_params,
            obs_store=obs_store,
            station_store=station_store,
            alert_store=alert_store,
            now=now,
        )
    else:
        log.debug("ingest.observation_alerts_disabled")

    # --- Result ---
    # D8: stations_failed is the UNION of fetch failures and QC-task
    # exceptions — a station can fail either way, and both must count.
    all_failed_station_ids = (
        fetch_failed_station_ids | qc_failed_station_ids | storage_failed_station_ids
    )
    result = IngestResult(
        stations_polled=len(polled),
        observations_fetched=len(raw_obs),
        observations_stored=stored_count,
        observations_skipped=skipped_count,
        qc_passed=totals["passed"],
        qc_failed=totals["failed"],
        qc_suspect=totals["suspect"],
        qc_unchecked=totals["unchecked"],
        qc_stale_evaluation=totals["stale_evaluation"],
        qc_unjudged=totals["unjudged"],
        qc_rechecked=totals["rechecked"],
        qc_newly_checked=totals["newly_checked"],
        stations_failed=len(all_failed_station_ids),
        errors=fetch_errors + tuple(errors),
        bafu_unit_results=unit_dispatch.results,
        rating_results=rating_results,
        native_capture_backlog=native_recovery.backlog,
        observations_derived=derived["derived"],
        observations_missing=derived["missing"],
        qc_threshold_pending=len(threshold_config.pending),
        qc_threshold_rejected=len(threshold_config.rejected),
        qc_threshold_not_applicable=len(threshold_config.not_applicable),
    )

    log.info(
        "ingest.complete",
        stations_polled=result.stations_polled,
        observations_fetched=result.observations_fetched,
        observations_stored=result.observations_stored,
        observations_skipped=result.observations_skipped,
        qc_passed=result.qc_passed,
        qc_failed=result.qc_failed,
        qc_suspect=result.qc_suspect,
        qc_unchecked=result.qc_unchecked,
        qc_stale_evaluation=result.qc_stale_evaluation,
        qc_unjudged=result.qc_unjudged,
        qc_rechecked=result.qc_rechecked,
        qc_newly_checked=result.qc_newly_checked,
        stations_failed=result.stations_failed,
        observations_derived=result.observations_derived,
        observations_missing=result.observations_missing,
        qc_threshold_pending=result.qc_threshold_pending,
        qc_threshold_rejected=result.qc_threshold_rejected,
        qc_threshold_not_applicable=result.qc_threshold_not_applicable,
    )

    return result
