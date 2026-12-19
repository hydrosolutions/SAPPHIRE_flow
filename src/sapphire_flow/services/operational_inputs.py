from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import timedelta
from enum import Enum
from math import isfinite
from typing import TYPE_CHECKING

import polars as pl
import structlog

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.protocols.forecast_model import GroupInputGate
from sapphire_flow.services.caravan_statics import resolve_shared_static_frame
from sapphire_flow.services.input_quality import (
    MODEL_INPUT_QC_STATUSES,
    classify_observation_qc_coverage,
)
from sapphire_flow.services.training_data import (
    aligned_lookback_bounds,
    expected_past_buckets,
    floor_to_time_step,
    reindex_to_expected_buckets,
    resample_to_time_step,
    resolved_aggregation_methods,
    validate_time_step_cadence,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    AggregationMethod,
    ArtifactScope,
    EnsembleMode,
    ForcingRoute,
    FutureWeatherPolicy,
    ObservationQcCoverage,
    PastTargetGaps,
    ProvisionalIfsTailMode,
    QcStatus,
    WarmUpSource,
)
from sapphire_flow.types.forecast_evidence import StationSourceEvidence
from sapphire_flow.types.ids import PERSISTENCE_DAILY_GRID_MODEL_ID
from sapphire_flow.types.model import (
    ModelDataRequirements,
    StationInputData,
    StationModelInputs,
)
from sapphire_flow.types.operational_weather_v2 import FutureWeatherUseV2, WeatherUseV2
from sapphire_flow.types.recap_intervals import (
    RADIATION_PARAMETERS,
    qualified_interval_duration,
)
from sapphire_flow.types.time_grid import PeriodLabel

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from sapphire_flow.protocols.adapters import WeatherReanalysisSource
    from sapphire_flow.protocols.forecast_model import (
        GroupForecastModel,
        StationForecastModel,
    )
    from sapphire_flow.protocols.stores import (
        BasinStore,
        ModelStateStore,
        ObservationStore,
        StationStore,
        WeatherForecastStore,
    )
    from sapphire_flow.services.rating_inputs import NativeRatingInputs
    from sapphire_flow.services.selected_weather_inputs import AssignmentWeatherInputs
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.forecast_lineage import ForecastInputLineage
    from sapphire_flow.types.historical_forcing import RawHistoricalForcing
    from sapphire_flow.types.ids import ModelId, StationId
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.time_grid import TimeGrid
    from sapphire_flow.types.weather import WeatherForecastRecord

log = structlog.get_logger(__name__)


class DegradedInput(Enum):
    """Plan 805 A10f tier 2: which NEWEST past-discharge bucket was missing when
    the sub-daily model forecast anyway (shadow use only). `NONE` is a complete
    newest 3 h bin and newest CET day."""

    NONE = "none"
    NEWEST_BIN = "newest_bin"
    NEWEST_DAY = "newest_day"
    NEWEST_BIN_AND_DAY = "newest_bin_and_day"

    @property
    def degraded(self) -> bool:
        return self is not DegradedInput.NONE


@dataclass(frozen=True, kw_only=True, slots=True)
class OperationalInputMetadata:
    warm_up_source: WarmUpSource
    warm_up_state_age_hours: float | None
    observation_staleness_hours: float | None
    nwp_age_hours: float
    # Plan 316 T2: the model-input read accepts QC_UNCHECKED rows (Plan 272
    # D5), so the forecast has to be able to say it ran on them. The
    # dataframe conversion below keeps no QC column, so the fact is taken
    # from the observations and carried here.
    observation_qc_coverage: ObservationQcCoverage
    input_lineage: ForecastInputLineage | None = None
    normalized_discharge_steps: int | None = None
    # Group schema conformance must not erase pre-fill temporal/column gaps.
    past_forcing_before_conformance: pl.DataFrame | None = field(
        default=None, compare=False, repr=False
    )
    # Plan 805 A4b: newest daily-past days taken from ICON (sub-daily path
    # only, 0 to 3); `None` on every daily path.
    icon_filled_days: int | None = None
    # Plan 805 A10b: past discharge buckets left NaN (CET days, 3 h bins) and
    # imported hourly means used in the past windows; sub-daily path only.
    discharge_missing_days: int | None = None
    discharge_missing_bins: int | None = None
    discharge_imported_hours: int | None = None
    # Plan 805 A10f: the newest 3 h bin and/or newest CET day were missing and the
    # gauge forecast anyway (tier 2); `None` on every path but the sub-daily one.
    # `discharge_missing_*` count the OLDER gaps (tier 1) only.
    degraded_input: DegradedInput | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class WarmUpState:
    """The three warm-up fields, as loaded from the ``ModelStateStore`` for a
    single ``(station_id, model_id)``. Returned by :func:`load_warm_up_state`.
    """

    prior_state: bytes | None
    warm_up_source: WarmUpSource
    warm_up_state_age_hours: float | None


@dataclass(frozen=True, kw_only=True, slots=True)
class ModelRunContext:
    """Assignment-keyed run unit (Plan 148 D1). Carries the shared inputs +
    shared non-state scalars (``observation_staleness_hours``,
    ``nwp_age_hours``) plus THIS assignment's own per-assignment warm-up
    state — never an ``OperationalInputMetadata`` object (which would expose
    the representative-scoped warm-up under the same field names).
    """

    station_id: StationId
    model_id: ModelId
    inputs: StationModelInputs
    observation_staleness_hours: float | None
    observation_qc_coverage: ObservationQcCoverage
    nwp_age_hours: float | None
    prior_state: bytes | None
    warm_up_source: WarmUpSource
    warm_up_state_age_hours: float | None


def load_warm_up_state(
    model_state_store: ModelStateStore,
    station_id: StationId,
    model_id: ModelId,
    clock: Callable[[], UtcDatetime],
) -> WarmUpState:
    """Read this ``(station_id, model_id)``'s latest state and classify it.

    ``clock`` is consulted ONLY when a state is present (to classify its age)
    — an empty store returns ``COLD_START`` without calling ``clock()`` at
    all (Plan 148 D2/D4).
    """
    state_result = model_state_store.fetch_latest_state(station_id, model_id)
    if state_result is None:
        return WarmUpState(
            prior_state=None,
            warm_up_source=WarmUpSource.COLD_START,
            warm_up_state_age_hours=None,
        )
    state_time, state_bytes = state_result
    age_hours = (clock() - state_time).total_seconds() / 3600.0
    warm_up_source = WarmUpSource.FRESH if age_hours < 24.0 else WarmUpSource.SNAPSHOT
    return WarmUpState(
        prior_state=state_bytes,
        warm_up_source=warm_up_source,
        warm_up_state_age_hours=age_hours,
    )


@dataclass(frozen=True, slots=True)
class _AggregatedNwpPoint:
    """A single per-member NWP value aggregated to the model's time_step."""

    valid_time: UtcDatetime
    parameter: str
    member_id: int | None
    value: float


def _member_records_to_wide(records: list[WeatherForecastRecord]) -> pl.DataFrame:
    all_times = sorted({r.valid_time for r in records})
    pivot: dict[UtcDatetime, dict[str, object]] = {
        ts: {"timestamp": ts} for ts in all_times
    }
    for r in records:
        pivot[r.valid_time][r.parameter] = r.value
    return pl.DataFrame(list(pivot.values()))


def _aggregate_nwp_records_to_time_step(
    records: list[WeatherForecastRecord],
    time_step: timedelta,
    *,
    grid: TimeGrid | None = None,
    weather_policy: FutureWeatherPolicy = FutureWeatherPolicy.LEGACY,
) -> list[_AggregatedNwpPoint]:
    """Aggregate hourly per-member NWP records to the model's ``time_step``.

    Keyed on ``(bare-parameter, member_id, UTC-calendar-day)`` via the shared
    ``resample_to_time_step`` machinery (mirrors ``_future_dynamic_from_forcing``):
    precipitation SUMs, temperature MEANs (from ``_V0_AGGREGATION_FALLBACK`` on the
    BARE parameter name), on UTC-midnight buckets. All members are preserved.
    """
    if not records:
        return []

    radiation = [
        record for record in records if record.parameter in RADIATION_PARAMETERS
    ]
    weighted: list[_AggregatedNwpPoint] = []
    if radiation:
        if (
            weather_policy is not FutureWeatherPolicy.RECAP_COMPLETE_DAILY
            or time_step != timedelta(days=1)
        ):
            raise ValueError(
                "radiation requires qualified complete daily Recap support"
            )
        groups: dict[
            tuple[str, int | None, UtcDatetime], list[WeatherForecastRecord]
        ] = defaultdict(list)
        for record in radiation:
            stamp = (
                grid.floor(record.valid_time)
                if grid is not None
                else floor_to_time_step(record.valid_time, time_step)
            )
            groups[(record.parameter, record.member_id, stamp)].append(record)
        for (parameter, member, stamp), rows in groups.items():
            weighted.append(
                _AggregatedNwpPoint(
                    valid_time=stamp,
                    parameter=parameter,
                    member_id=member,
                    value=math.fsum(
                        row.value
                        * qualified_interval_duration(
                            row.valid_time, row.cycle_time, "ifs"
                        ).total_seconds()
                        for row in rows
                    )
                    / 86400,
                )
            )
        records = [
            record for record in records if record.parameter not in RADIATION_PARAMETERS
        ]

    by_member: dict[int | None, list[WeatherForecastRecord]] = defaultdict(list)
    for r in records:
        by_member[r.member_id].append(r)

    aggregated: list[_AggregatedNwpPoint] = []
    for member_id, member_records in by_member.items():
        wide = _member_records_to_wide(member_records)
        if grid is not None:
            if grid.step != time_step:
                raise ValueError("weather aggregation grid differs from time step")
            wide = wide.with_columns(pl.col("timestamp") - grid.phase)
        daily = resample_to_time_step(wide, time_step, aggregation_methods=None)
        if grid is not None:
            daily = daily.with_columns(pl.col("timestamp") + grid.phase)
        param_cols = [c for c in daily.columns if c != "timestamp"]
        for row in daily.iter_rows(named=True):
            ts = ensure_utc(row["timestamp"])
            for param in param_cols:
                value = row[param]
                if value is None:
                    continue
                aggregated.append(
                    _AggregatedNwpPoint(
                        valid_time=ts,
                        parameter=param,
                        member_id=member_id,
                        value=float(value),
                    )
                )
    return aggregated + weighted


def _broadcast_deterministic_features_to_members(
    records: list[_AggregatedNwpPoint],
) -> list[_AggregatedNwpPoint]:
    """Broadcast deterministic (``member_id=None``) daily points across every
    ensemble member present in the SAME batch (Plan 082 Task 2H-snow).

    recap Gateway snow forecasts are deterministic (single run, no ensemble)
    while IFS precipitation/temperature carry 51 members (``fc``=0, ``pf``
    1-50). A model declaring both as ``future_dynamic_features`` needs the
    SAME snow value repeated under every member's column so
    ``_pivot_nwp_records`` (ensemble path) produces ``snow_depth_0``,
    ``snow_depth_1``, ... alongside ``precipitation_0``, ``precipitation_1``,
    ... rather than a single unsuffixed ``snow_depth`` column that only the
    deterministic pivot branch would ever populate.

    No resampling happens here — inputs are already daily-aggregated by
    :func:`_aggregate_nwp_records_to_time_step`. If no real (non-None)
    member is present in the batch, records are returned unchanged (a purely
    deterministic model receives the single ``member_id=None`` series as-is).
    """
    member_ids = sorted({r.member_id for r in records if r.member_id is not None})
    if not member_ids:
        return records

    broadcast: list[_AggregatedNwpPoint] = []
    for r in records:
        if r.member_id is not None:
            broadcast.append(r)
            continue
        broadcast.extend(
            _AggregatedNwpPoint(
                valid_time=r.valid_time,
                parameter=r.parameter,
                member_id=member_id,
                value=r.value,
            )
            for member_id in member_ids
        )
    return broadcast


def _filter_and_cap_daily_records(
    records: list[_AggregatedNwpPoint],
    issue_time: UtcDatetime,
    forecast_horizon_steps: int,
    feature_horizons: dict[str, int] | None = None,
) -> list[_AggregatedNwpPoint]:
    """Drop backdated daily buckets and cap to the forecast horizon.

    Keeps only buckets whose ``valid_time`` is at or after ``issue_time``
    (``>=``, not ``>``): a non-midnight cycle backdates the UTC-midnight
    issue-day bucket to strictly BEFORE ``issue_time`` (it mixes already-
    elapsed hours with future ones) and that bucket is correctly dropped. A
    midnight-exact ``issue_time`` (a daily cycle issued at UTC 00:00) instead
    labels the issue-day bucket AT ``issue_time`` itself — the whole day is
    still ahead of "now" with zero elapsed-hour contamination, so ``>``
    would wrongly drop a full day of genuinely future NWP precip and open a
    day-wide gap against the past array's last day (Plan 129's "no gap"
    seam-continuity claim). Then keeps the earliest ``forecast_horizon_steps``
    distinct future valid_times.

    ``feature_horizons`` (Plan 151 T6, review fold-in — major), when given,
    caps EACH parameter to its own earliest ``feature_horizons[parameter]``
    valid_times independently (falling back to ``forecast_horizon_steps``
    for a parameter absent from the mapping) — so the retained valid_time
    set can now DIFFER per feature. ``None`` (the default, and every legacy
    caller) keeps one shared valid_time set across every parameter and
    member, exactly as before.
    """
    if feature_horizons is None:
        future_times = sorted(
            {r.valid_time for r in records if r.valid_time >= issue_time}
        )
        kept_times = frozenset(future_times[:forecast_horizon_steps])
        return [r for r in records if r.valid_time in kept_times]

    by_parameter: dict[str, list[_AggregatedNwpPoint]] = defaultdict(list)
    for r in records:
        by_parameter[r.parameter].append(r)

    kept: list[_AggregatedNwpPoint] = []
    for parameter, param_records in by_parameter.items():
        horizon = feature_horizons.get(parameter, forecast_horizon_steps)
        future_times = sorted(
            {r.valid_time for r in param_records if r.valid_time >= issue_time}
        )
        kept_times = frozenset(future_times[:horizon])
        kept.extend(r for r in param_records if r.valid_time in kept_times)
    return kept


def _complete_daily_weather(
    records: list[WeatherForecastRecord],
    *,
    issue_time: UtcDatetime,
    forecast_horizon_steps: int,
    features: frozenset[str],
    ensemble_mode: EnsembleMode,
) -> list[WeatherForecastRecord]:
    """Return only a complete, contiguous day-zero prefix on a declared grid.

    ICON precipitation is an hourly interval ending at valid_time; temperature
    is an hourly point. Unknown source/feature contracts fail closed, not inferred.
    Raw evidence remains untouched; only the reduction copy is interval-aligned.
    """
    selected = [
        r
        for r in records
        if r.parameter in features
        and (ensemble_mode is EnsembleMode.ENSEMBLE or r.member_id in (None, 0))
    ]
    if not selected or any(
        r.nwp_source != "icon_ch2_eps"
        or r.parameter not in {"precipitation", "temperature"}
        for r in selected
    ):
        return []
    members = {r.member_id for r in selected}
    # Never infer a missing member from another feature or broadcast a partial grid.
    keys = {(feature, member) for feature in features for member in members}
    normalized = [
        replace(r, valid_time=ensure_utc(r.valid_time - timedelta(hours=1)))
        if r.parameter == "precipitation"
        else r
        for r in selected
        if isfinite(r.value)
        and not r.is_gap
        and (r.parameter != "precipitation" or r.valid_time > r.cycle_time)
    ]
    points: dict[tuple[str, int | None, UtcDatetime], list[WeatherForecastRecord]] = (
        defaultdict(list)
    )
    for record in normalized:
        points[(record.parameter, record.member_id, record.valid_time)].append(record)
    complete: list[WeatherForecastRecord] = []
    for day in range(forecast_horizon_steps):
        bucket = ensure_utc(issue_time + timedelta(days=day))
        grid = _complete_bucket_grid(bucket, timedelta(days=1), timedelta(hours=1))
        assert grid is not None
        required = [
            (feature, member, stamp) for feature, member in keys for stamp in grid
        ]
        if any(len(points[key]) != 1 for key in required):
            break
        complete.extend(points[key][0] for key in required)
    return complete


def build_future_dynamic_frame(
    records: list[WeatherForecastRecord],
    *,
    time_step: timedelta,
    issue_time: UtcDatetime,
    forecast_horizon_steps: int,
    future_dynamic_features: frozenset[str],
    ensemble_mode: EnsembleMode,
    feature_horizons: dict[str, int] | None = None,
    weather_policy: FutureWeatherPolicy = FutureWeatherPolicy.LEGACY,
    grid: TimeGrid | None = None,
    first_period_start: UtcDatetime | None = None,
    eligibility_cutoff: UtcDatetime | None = None,
) -> pl.DataFrame:
    """Public: the shared hourly-to-model-time_step reduction (aggregate,
    broadcast deterministic features across members, drop backdated buckets,
    cap to the horizon, pivot to a wide frame). Extracted so Plan 151 T6's
    per-assignment assembler can build a ``future_dynamic`` frame from a
    forcing track's OWN records with byte-identical behaviour to the legacy
    superset assembler below, which now calls this too (pure refactor, no
    behaviour change).

    ``feature_horizons`` (Plan 151 T6, review fold-in — major) is the
    PER-FEATURE cap: when given, each parameter is capped to its OWN
    ``feature_horizons[parameter]`` (falling back to the scalar
    ``forecast_horizon_steps`` for a parameter absent from the mapping)
    INSTEAD of one scalar cap applied uniformly to every feature. Without
    this, a 2-day precip / 10-day temp assignment fed 10 raw days of both
    would retain 10 values for precip too — silently over-delivering data
    the assignment never declared (D9). ``None`` (the default) preserves the
    legacy scalar-cap behaviour byte-for-byte — the superset assembler below
    never passes it.
    """
    if grid is not None:
        from sapphire_flow.services.recap_daily_weather import (
            recap_complete_period_records,
        )
        from sapphire_flow.types.operational_weather_v2 import require_context

        if first_period_start is None or eligibility_cutoff is None:
            raise ValueError("period weather requires explicit start and cutoff")
        require_context(grid, issue_time, eligibility_cutoff)
        if (
            weather_policy is not FutureWeatherPolicy.RECAP_COMPLETE_DAILY
            or time_step != grid.step
        ):
            raise ValueError("period weather requires qualified daily Recap support")
        records = recap_complete_period_records(
            records,
            first_period_start=first_period_start,
            cycle_ceiling=eligibility_cutoff,
            grid=grid,
            ensemble_mode=ensemble_mode,
            feature_horizons={
                feature: (feature_horizons or {}).get(feature, forecast_horizon_steps)
                for feature in future_dynamic_features
            },
        )
    elif first_period_start is not None or eligibility_cutoff is not None:
        raise ValueError("period bounds require an explicit grid")
    elif weather_policy is FutureWeatherPolicy.COMPLETE_DAILY:
        if (
            time_step != timedelta(days=1)
            or floor_to_time_step(issue_time, time_step) != issue_time
        ):
            return pl.DataFrame()
        records = _complete_daily_weather(
            records,
            issue_time=issue_time,
            forecast_horizon_steps=forecast_horizon_steps,
            features=future_dynamic_features,
            ensemble_mode=ensemble_mode,
        )
    elif weather_policy is FutureWeatherPolicy.RECAP_COMPLETE_DAILY:
        from sapphire_flow.services.recap_daily_weather import (
            recap_complete_daily_records,
        )

        if (
            time_step != timedelta(days=1)
            or floor_to_time_step(issue_time, time_step) != issue_time
        ):
            return pl.DataFrame()
        records = recap_complete_daily_records(
            records,
            issue_time=issue_time,
            feature_horizons={
                feature: (feature_horizons or {}).get(feature, forecast_horizon_steps)
                for feature in future_dynamic_features
            },
            ensemble_mode=ensemble_mode,
        )
    daily_nwp_records = _aggregate_nwp_records_to_time_step(
        records, time_step, grid=grid, weather_policy=weather_policy
    )
    daily_nwp_records = _broadcast_deterministic_features_to_members(daily_nwp_records)
    kept_daily_records = _filter_and_cap_daily_records(
        daily_nwp_records,
        issue_time=first_period_start if first_period_start is not None else issue_time,
        forecast_horizon_steps=forecast_horizon_steps,
        feature_horizons=feature_horizons,
    )
    return _pivot_nwp_records(
        kept_daily_records, future_dynamic_features, ensemble_mode
    )


def reduced_daily_step_times(
    records: list[WeatherForecastRecord],
    *,
    time_step: timedelta,
    issue_time: UtcDatetime,
    weather_policy: FutureWeatherPolicy = FutureWeatherPolicy.LEGACY,
) -> dict[tuple[str, int | None], frozenset[UtcDatetime]]:
    """Public: the clean daily bucket VALID_TIMES per ``(parameter,
    member_id)`` AFTER the same aggregation + backdated-bucket drop that
    :func:`build_future_dynamic_frame` (and legacy assembly) apply — Plan
    151 T5's completeness gate (D8) needs the exact SET, not just a count
    (review fold-in, blocker): two members can each individually reach a
    horizon's step COUNT while covering entirely different calendar days
    (member 0 = days 1-2, member 1 = days 3-4), which a count-only compare
    would wrongly accept even though ``_filter_and_cap_daily_records``'s
    global earliest-N-times cap would then silently retain one member and
    drop the other. Deliberately does NOT apply the horizon CAP
    (`_filter_and_cap_daily_records`'s ``forecast_horizon_steps``
    truncation) — a completeness check needs the true available set, not
    one already truncated to some other consumer's horizon.
    """
    daily_nwp_records = _aggregate_nwp_records_to_time_step(
        records, time_step, weather_policy=weather_policy
    )
    kept_times = frozenset(
        r.valid_time for r in daily_nwp_records if r.valid_time >= issue_time
    )
    times: dict[tuple[str, int | None], set[UtcDatetime]] = defaultdict(set)
    for r in daily_nwp_records:
        if r.valid_time in kept_times:
            times[(r.parameter, r.member_id)].add(r.valid_time)
    return {key: frozenset(vals) for key, vals in times.items()}


def reduced_daily_step_counts(
    records: list[WeatherForecastRecord],
    *,
    time_step: timedelta,
    issue_time: UtcDatetime,
) -> dict[tuple[str, int | None], int]:
    """Public: count clean daily buckets per ``(parameter, member_id)`` —
    see :func:`reduced_daily_step_times` for the underlying set this counts
    and why a count alone is not sufficient for the completeness gate."""
    return {
        key: len(vals)
        for key, vals in reduced_daily_step_times(
            records, time_step=time_step, issue_time=issue_time
        ).items()
    }


def _pivot_nwp_records(
    records: list[_AggregatedNwpPoint],
    future_dynamic_features: frozenset[str],
    ensemble_mode: EnsembleMode,
) -> pl.DataFrame:
    """Pivot aggregated NWP points to a wide per-timestamp frame.

    Column naming is keyed on the MODEL's ``ensemble_mode`` (the requirement),
    never on which members happen to be present (Plan 127 Fix 2): a ``SINGLE``
    model must get BARE columns even on a complete-ensemble cycle, so it
    selects the CONTROL rows (``member_id`` in ``{None, 0}`` -- snow is
    ``None``, IFS ``fc``/control is ``0``) and drops any ``pf`` members
    (``member_id >= 1``) before pivoting. ``ENSEMBLE`` is unchanged: columns
    are member-suffixed (``precipitation_0``, ...) whenever a real member is
    present, falling back to bare columns for a wholly deterministic batch.
    """
    if not records:
        return pl.DataFrame()

    feature_cols = list(future_dynamic_features)

    if ensemble_mode is EnsembleMode.SINGLE:
        records = [r for r in records if r.member_id in (None, 0)]

    all_times = sorted({r.valid_time for r in records})
    members = sorted({r.member_id for r in records if r.member_id is not None})

    if ensemble_mode is EnsembleMode.ENSEMBLE and members:
        # Ensemble: columns are param_member (e.g. precipitation_0, precipitation_1)
        pivot: dict[object, dict] = {ts: {"timestamp": ts} for ts in all_times}
        for r in records:
            if r.parameter not in feature_cols:
                continue
            ts = r.valid_time
            col = (
                f"{r.parameter}_{r.member_id}"
                if r.member_id is not None
                else r.parameter
            )
            pivot[ts][col] = r.value
        return pl.DataFrame(list(pivot.values()))
    else:
        # SINGLE (control-only, bare columns) or a deterministic batch (no
        # real member present): columns are bare param names.
        pivot2: dict[object, dict] = {ts: {"timestamp": ts} for ts in all_times}
        for r in records:
            if r.parameter not in feature_cols:
                continue
            pivot2[r.valid_time][r.parameter] = r.value
        return pl.DataFrame(list(pivot2.values()))


def observations_to_wide_dataframe(
    observations: list[Observation], parameters: list[str]
) -> pl.DataFrame:
    if not observations:
        return pl.DataFrame()
    all_timestamps = sorted({o.timestamp for o in observations})
    pivot: dict[object, dict] = {ts: {"timestamp": ts} for ts in all_timestamps}
    for o in observations:
        if o.parameter in parameters:
            pivot[o.timestamp][o.parameter] = o.value
    return pl.DataFrame(list(pivot.values()))


def raw_forcing_to_dataframe(
    raw_records: list[RawHistoricalForcing],
    station_id: StationId,
    parameters: list[str],
) -> pl.DataFrame | None:
    rows = [
        {"timestamp": r.valid_time, r.parameter: r.value}
        for r in raw_records
        if r.station_id == station_id and r.parameter in parameters
    ]
    if not rows:
        return None
    all_timestamps = sorted({r["timestamp"] for r in rows})
    pivot: dict[object, dict] = {ts: {"timestamp": ts} for ts in all_timestamps}
    for row in rows:
        ts = row["timestamp"]
        for key, val in row.items():
            if key != "timestamp":
                pivot[ts][key] = val
    return pl.DataFrame(list(pivot.values()))


# Plan 261 T1: the control run is `member_id in {None, 0}` — deterministic
# sources (snow) carry None, an ensemble's control carries 0. Mirrors
# `_pivot_nwp_records`'s SINGLE branch so the filled past leg and the future
# leg select the same series.
_CONTROL_MEMBER_IDS: frozenset[int | None] = frozenset({None, 0})

# Plan 261 D5: the fill covers these parameters and no others. Not a
# convenience — `member_id=None` means "deterministic", which is BOTH an
# ensemble-free control run AND how recap Gateway stores Nepal's snow
# (`adapters/recap_gateway.py:1574`). Without this restriction a model
# declaring past snow would receive forecast-filled snow on the Nepal
# operational path, which this plan explicitly defers.
_FILLABLE_PARAMETERS: frozenset[str] = frozenset({"precipitation", "temperature"})

# Parameters stored as a de-accumulated RUNNING TOTAL, for which a run's own
# first step carries no interval and must never be used. Only `tp` is
# de-accumulated at ingest (`adapters/meteoswiss_nwp.py:262`); temperature is
# converted K->degC and nothing else, so ITS first step is a real reading.
_DEACCUMULATED_PARAMETERS: frozenset[str] = frozenset({"precipitation"})

# The native cadence of stored NWP is a property of the SOURCE, and is DECLARED
# here rather than inferred from the rows being validated — inferring it is
# circular: a bucket holding only hours 0,2,...,22 reads as a 2-hourly source,
# "completes" at 12 steps, and yields a precipitation total that is silently
# half the truth (independent review round 1).
#
# `icon_ch2_eps` is hourly by its adapter's own declaration
# (`adapters/meteoswiss_nwp.py:95`, `_FORECAST_STEP_HOURS = 1`).
#
# ⚠ `ifs_ecmwf` is DELIBERATELY ABSENT (independent review round 2). The recap
# Gateway stores IFS timestamps verbatim — it does not resample
# (`adapters/recap_gateway.py:613`) — and IFS is lead-dependent (3-hourly, then
# 6-hourly), so no single step describes it. Plan 261 defers Nepal explicitly
# ("any change to Nepal's existing recap forecast-fill, which already works"),
# so the fill does NOT run there rather than run on a guessed grid that would
# silently accept 8 three-hourly steps as a whole day. Declaring IFS's real
# lead-dependent grid belongs to whichever plan takes Nepal's past leg on.
#
# An undeclared source is not filled, and says so — failing closed is only safe
# when it is visible.
_NATIVE_STEP_BY_SOURCE: dict[str, timedelta] = {
    "icon_ch2_eps": timedelta(hours=1),
}


def _freshest_control_points(
    records: list[WeatherForecastRecord],
) -> dict[tuple[str, UtcDatetime], float]:
    """One value per ``(parameter, valid_time)``, from the cycle issued LAST
    among those covering it (Plan 261 D3).

    The freshest covering cycle is typically one issued on the day in question
    (lead ~= 0), which is the closest thing to an observation the store holds.
    """
    freshest: dict[tuple[str, UtcDatetime], tuple[UtcDatetime, float]] = {}
    for r in records:
        # The store-side `member_ids` filter is a COST measure (a ~21x read).
        # Selecting the control run is CORRECTNESS, so it is enforced here too
        # rather than trusted to the caller's query.
        if r.member_id not in _CONTROL_MEMBER_IDS:
            continue
        # ⛔ For a de-accumulated parameter, NEVER the run's own first step.
        # `_deaccumulate_precipitation` pads by one and diffs
        # (`adapters/meteoswiss_nwp.py:186`), so the first output is `tp(0)`
        # itself — the pad is what makes that step survive `diff` at all. ICON's
        # `tp(0)` is zero because accumulation starts at the run's start, so the
        # step carries no interval. (Independent review, 2026-09-10: the pad
        # PRESERVES tp(0); it does not manufacture the zero. Measured on the
        # staging host the same day, all 96,726 stored lead-0 precipitation rows
        # are exactly 0.0, against 0.1037 mean at leads 1-5 h.)
        #
        # "Freshest covering cycle" picks the maximum cycle_time, and for a
        # `valid_time` that IS a cycle stamp (00/06/12/18Z) that is always that
        # run's first step — so four of every twenty-four hourly increments would
        # be zeroed and the daily total silently under-read by ~17%, with no null
        # and a complete 24-stamp grid. Skipping it falls back to the
        # next-freshest covering run, which carries a real increment; if none
        # does, the stamp is absent, the bucket fails the grid check and the fill
        # declines — the right outcome, because the alternative is a silently
        # short sum.
        #
        # Scoped to de-accumulated parameters (independent review, 2026-09-10):
        # an unconditional skip also discarded a run's first TEMPERATURE reading,
        # which is a genuine point value and the freshest one available.
        if r.parameter in _DEACCUMULATED_PARAMETERS and ensure_utc(
            r.valid_time
        ) == ensure_utc(r.cycle_time):
            continue
        key = (r.parameter, ensure_utc(r.valid_time))
        incumbent = freshest.get(key)
        if incumbent is None or ensure_utc(r.cycle_time) > incumbent[0]:
            freshest[key] = (ensure_utc(r.cycle_time), r.value)
    return {key: value for key, (_cycle, value) in freshest.items()}


def _complete_bucket_grid(
    bucket: UtcDatetime, time_step: timedelta, native_step: timedelta
) -> frozenset[UtcDatetime] | None:
    """Every native timestamp a COMPLETE ``bucket`` must contain.

    Compared as a SET, not a count: a count is satisfied by any twelve rows,
    including twelve two-hourly ones standing in for twenty-four hourly ones.
    ``None`` when ``time_step`` is not a whole number of native steps, which the
    caller must treat as "do not fill".
    """
    bucket_s = time_step.total_seconds()
    native_s = native_step.total_seconds()
    if native_s <= 0 or bucket_s % native_s != 0:
        return None
    return frozenset(
        ensure_utc(bucket + i * native_step) for i in range(int(bucket_s // native_s))
    )


def _ifs_control_tail_points(
    records: list[WeatherForecastRecord],
    *,
    station_id: StationId,
    parameters: frozenset[str],
    start: UtcDatetime,
    end: UtcDatetime,
) -> tuple[dict[tuple[str, UtcDatetime], float], list[WeatherForecastRecord]]:
    candidates: dict[tuple[str, UtcDatetime, UtcDatetime], dict[UtcDatetime, float]] = (
        defaultdict(dict)
    )
    conflicts: set[tuple[str, UtcDatetime, UtcDatetime]] = set()
    eligible: list[WeatherForecastRecord] = []
    for record in records:
        stamp, cycle = ensure_utc(record.valid_time), ensure_utc(record.cycle_time)
        lead = stamp - cycle
        if (
            record.station_id != station_id
            or record.nwp_source != "ifs_ecmwf"
            or record.member_id != 0
            or record.parameter not in parameters
            or record.is_gap
            or not isfinite(record.value)
            or not start <= stamp < end
            or not timedelta(0) <= lead <= timedelta(hours=144)
            or lead % timedelta(hours=3) != timedelta(0)
        ):
            continue
        eligible.append(record)
        bucket = floor_to_time_step(stamp, timedelta(days=1))
        key = (record.parameter, bucket, cycle)
        values = candidates[key]
        if stamp in values and values[stamp] != record.value:
            conflicts.add(key)
        values[stamp] = record.value
    chosen: dict[
        tuple[str, UtcDatetime], tuple[UtcDatetime, dict[UtcDatetime, float]]
    ] = {}
    for (param, bucket, cycle), values in candidates.items():
        if (param, bucket, cycle) in conflicts or frozenset(
            values
        ) != _complete_bucket_grid(bucket, timedelta(days=1), timedelta(hours=3)):
            continue
        incumbent = chosen.get((param, bucket))
        if incumbent is None or cycle > incumbent[0]:
            chosen[(param, bucket)] = (cycle, values)
    return {
        (param, stamp): value
        for (param, _bucket), (_cycle, values) in chosen.items()
        for stamp, value in values.items()
    }, eligible


def fill_past_forcing_tail(
    past_dynamic: pl.DataFrame,
    *,
    station_id: StationId,
    nwp_source: str,
    weather_forecast_store: WeatherForecastStore,
    parameters: list[str],
    window_end: UtcDatetime,
    time_step: timedelta,
    aggregation_methods: dict[str, AggregationMethod],
    source_records: list[WeatherForecastRecord] | None = None,
    provisional_ifs_tail_mode: ProvisionalIfsTailMode = ProvisionalIfsTailMode.DISABLED,
) -> pl.DataFrame:
    """Extend each past-forcing series to the end of the aligned lookback
    window using stored NWP forecasts (Plan 261 T1).

    Operational assemblers only. Nothing is persisted; the rows exist inside
    this frame and nowhere else, which is what keeps forecast values out of
    training and hindcast BY CONSTRUCTION (D2) rather than by a guard.

    Three rules carry the correctness, all of them from review round 2:

    * **Resample each source separately.** The reanalysis frame is already at
      ``time_step``; NWP rows are native-cadence. Concatenating them and
      resampling once would sum a daily precipitation total together with 24
      hourly increments in the same bucket.
    * **Stop at ``window_end``, never at the issue time.** ``window_end`` is
      ``aligned_lookback_bounds``' exclusive end, which deliberately omits the
      in-progress bucket; filling past it appends a partial bucket that the
      resample then presents as a whole one, and leaves this frame one row
      longer than ``past_targets``.
    * **Reanalysis precedence, TAIL only.** A bucket the reanalysis already
      holds is never overwritten, and only buckets strictly after a series'
      own last measured bucket are filled. Interior holes are deliberately
      left alone (owner decision, 2026-09-09).

    A bucket is filled only when its full complement of native steps is
    present: a partly covered bucket would resample to a silently low
    precipitation total with no null, which neither ``max_nan`` nor the
    past-forcing gap flag would catch.
    """
    if past_dynamic.is_empty() or not parameters:
        return past_dynamic

    # D5: restrict to the parameters this plan fills BEFORE anchoring, so an
    # out-of-scope series neither pulls the read window back nor gets filled.
    present = [
        p for p in parameters if p in past_dynamic.columns and p in _FILLABLE_PARAMETERS
    ]
    if not present:
        return past_dynamic

    # Per-series anchor: the last bucket this parameter actually measured.
    # Per-series, not per-frame, because the products publish independently.
    last_measured: dict[str, UtcDatetime] = {}
    for param in present:
        stamps = (
            past_dynamic.filter(pl.col(param).is_not_null())
            .get_column("timestamp")
            .to_list()
        )
        if stamps:
            last_measured[param] = ensure_utc(max(stamps))
    if not last_measured:
        return past_dynamic

    fetch_start = ensure_utc(min(last_measured.values()) + time_step)
    if fetch_start >= window_end:
        return past_dynamic

    ifs_tail = (
        nwp_source == "ifs_ecmwf"
        and provisional_ifs_tail_mode is ProvisionalIfsTailMode.CONTROL_3H
    )
    if ifs_tail and (
        time_step != timedelta(days=1)
        or any(
            aggregation_methods.get(param)
            is not {
                "precipitation": AggregationMethod.SUM,
                "temperature": AggregationMethod.MEAN,
            }[param]
            for param in last_measured
        )
    ):
        return past_dynamic
    native_step = (
        timedelta(hours=3) if ifs_tail else _NATIVE_STEP_BY_SOURCE.get(nwp_source)
    )
    if native_step is None:
        # Resolved BEFORE the read: an undeclared source cannot complete a
        # bucket, so fetching thousands of rows to discard them would be waste.
        log.warning(
            "operational_inputs.past_forcing_tail_unfilled",
            station_id=str(station_id),
            nwp_source=nwp_source,
            reason="undeclared_native_cadence",
            declared_sources=sorted(_NATIVE_STEP_BY_SOURCE),
        )
        return past_dynamic

    records = weather_forecast_store.fetch_lookback(
        station_id=station_id,
        nwp_source=nwp_source,
        start=fetch_start,
        end=window_end,
        parameters=list(last_measured),
        member_ids=frozenset({0}) if ifs_tail else _CONTROL_MEMBER_IDS,
    )
    if source_records is not None and not ifs_tail:
        source_records.extend(records)
    if not records:
        log.info(
            "operational_inputs.past_forcing_tail_unfilled",
            station_id=str(station_id),
            nwp_source=nwp_source,
            reason="no_forecast_records",
            start=str(fetch_start),
            end=str(window_end),
        )
        return past_dynamic

    if ifs_tail:
        points, eligible = _ifs_control_tail_points(
            records,
            station_id=station_id,
            parameters=frozenset(last_measured),
            start=fetch_start,
            end=window_end,
        )
        if source_records is not None:
            source_records.extend(eligible)
        if not points:
            return past_dynamic
    else:
        points = _freshest_control_points(records)

    wide_rows: dict[UtcDatetime, dict[str, object]] = {}
    for (param, valid_time), value in points.items():
        wide_rows.setdefault(valid_time, {"timestamp": valid_time})[param] = value
    fill_frame = resample_to_time_step(
        # `infer_schema_length=None` scans every row: the store read has no
        # ORDER BY, so a parameter whose first appearance falls past polars'
        # default 100-row sample would have its column dropped outright and
        # that series would silently never fill (independent review 2026-09-10).
        pl.DataFrame(list(wide_rows.values()), infer_schema_length=None),
        time_step,
        aggregation_methods=aggregation_methods,
    )

    # A bucket is complete only when it holds EVERY native timestamp the grid
    # requires, per parameter, on the RAW points — the resample aggregates
    # whatever it is handed without judging coverage. Compared as a set, not a
    # count: twelve two-hourly rows satisfy a count of twelve while carrying
    # half the precipitation.
    covered: dict[tuple[str, UtcDatetime], set[UtcDatetime]] = defaultdict(set)
    for param, valid_time in points:
        bucket = floor_to_time_step(valid_time, time_step)
        covered[(param, bucket)].add(valid_time)

    merged: dict[UtcDatetime, dict[str, object]] = {
        ensure_utc(row["timestamp"]): dict(row)
        for row in past_dynamic.iter_rows(named=True)
    }
    filled: list[str] = []
    for row in fill_frame.iter_rows(named=True):
        bucket = ensure_utc(row["timestamp"])
        for param in last_measured:
            value = row.get(param)
            if value is None or bucket <= last_measured[param]:
                continue
            grid = _complete_bucket_grid(bucket, time_step, native_step)
            if grid is None or covered[(param, bucket)] != grid:
                continue
            # No precedence check is needed: `last_measured[param]` is this
            # series' last NON-NULL bucket, so every bucket past it is null or
            # absent. The tail-only rule above is the single guard.
            merged.setdefault(bucket, {"timestamp": bucket})[param] = value
            filled.append(f"{param}@{bucket}")

    if not filled:
        # Records were fetched and NONE of them completed a bucket. The usual
        # cause is a cadence mismatch: `_NWP_NATIVE_STEP` is declared, so a
        # source delivering anything else never completes the grid and the fill
        # silently stops being a fill. Say so — failing closed is only safe
        # when it is visible, and the counts are what identify the cause.
        observed = {
            f"{param}@{bucket}": len(stamps)
            for (param, bucket), stamps in covered.items()
        }
        log.warning(
            "operational_inputs.past_forcing_tail_unfilled",
            station_id=str(station_id),
            nwp_source=nwp_source,
            reason="no_complete_bucket",
            declared_native_step_seconds=native_step.total_seconds(),
            expected_steps_per_bucket=len(
                _complete_bucket_grid(
                    ensure_utc(min(last_measured.values()) + time_step),
                    time_step,
                    native_step,
                )
                or ()
            ),
            observed_steps_per_bucket=dict(sorted(observed.items())[:6]),
        )
        return past_dynamic

    log.info(
        "operational_inputs.past_forcing_tail_filled",
        station_id=str(station_id),
        nwp_source=nwp_source,
        filled=sorted(filled),
    )
    columns = list(past_dynamic.columns)
    return pl.DataFrame(
        [
            {column: row.get(column) for column in columns}
            for _ts, row in sorted(merged.items())
        ],
        schema=past_dynamic.schema,
    ).sort("timestamp")


def _merge_declared_aggregations(
    requirements: list[ModelDataRequirements],
) -> frozenset[tuple[str, AggregationMethod]]:
    """Union every assigned model's declared per-parameter aggregation,
    raising if two models declare CONFLICTING aggregations for the same
    parameter name (Plan 228 review fixer round, blocker) — a superset
    assembly cannot honour both at once, so this fails loudly rather than
    silently picking one model's declaration over the other's."""
    merged: dict[str, AggregationMethod] = {}
    for req in requirements:
        for name, method in req.declared_aggregations:
            existing = merged.get(name)
            if existing is not None and existing != method:
                raise ConfigurationError(
                    "Station assigns models with conflicting declared "
                    f"aggregation for {name!r}: {existing!r} != {method!r}"
                )
            merged[name] = method
    return frozenset(merged.items())


def build_superset_requirements(
    requirements: list[ModelDataRequirements],
) -> ModelDataRequirements:
    """Union the data requirements of all a station's assigned models.

    A station may be assigned models with heterogeneous requirements (e.g. NWP
    models declaring ``future_dynamic_features`` alongside native models that
    declare none). Assembling inputs from only the first model's requirements
    starves the others. This unions feature sets and takes the MAX of the step
    counts so a single per-station assembly covers every assigned model. Feeding
    a model more columns than it needs is harmless — each model slices/reads only
    what it declares. ``spatial_input_type`` / ``supported_time_steps`` are not
    consumed by assembly; the first model's values are carried through (with
    ``supported_time_steps`` unioned). ``ensemble_mode`` IS consumed (Plan 127 —
    NWP forcing-column shape) and is derived from the NWP-consuming models, with a
    fail-fast guard on a mixed SINGLE/ENSEMBLE station (see below).
    """
    if not requirements:
        raise ValueError("Cannot build superset requirements from an empty list")

    # Plan 127: ``ensemble_mode`` IS now consumed by assembly (the NWP forcing-
    # column shape keys on it). Derive it from the models that actually consume
    # NWP (``future_dynamic_features`` non-empty), not blindly from the first
    # model. A station mixing SINGLE and ENSEMBLE NWP-consuming models would need
    # both bare AND member-suffixed columns from one assembly — not supported
    # here; that is deferred to Plan 126. Fail fast rather than silently serve one
    # model the wrong column shape.
    nwp_modes = {r.ensemble_mode for r in requirements if r.future_dynamic_features}
    if len(nwp_modes) > 1:
        raise ConfigurationError(
            "Station assigns both SINGLE and ENSEMBLE NWP-consuming models; a "
            "single input assembly cannot serve both bare and member-suffixed "
            "forcing columns (deferred to Plan 126). Assign homogeneous "
            "ensemble_mode NWP models per station."
        )
    superset_ensemble_mode = next(iter(nwp_modes), requirements[0].ensemble_mode)

    return ModelDataRequirements(
        target_parameters=frozenset[str]().union(
            *(r.target_parameters for r in requirements)
        ),
        past_dynamic_features=frozenset[str]().union(
            *(r.past_dynamic_features for r in requirements)
        ),
        future_dynamic_features=frozenset[str]().union(
            *(r.future_dynamic_features for r in requirements)
        ),
        static_features=frozenset[str]().union(
            *(r.static_features for r in requirements)
        ),
        supported_time_steps=requirements[0].supported_time_steps.union(
            *(r.supported_time_steps for r in requirements[1:])
        ),
        lookback_steps=max(r.lookback_steps for r in requirements),
        forecast_horizon_steps=max(r.forecast_horizon_steps for r in requirements),
        spatial_input_type=requirements[0].spatial_input_type,
        ensemble_mode=superset_ensemble_mode,
        declared_aggregations=_merge_declared_aggregations(requirements),
    )


def _normalize_provisional_discharge(
    frame: pl.DataFrame,
    *,
    start: UtcDatetime,
    end: UtcDatetime,
    grid: TimeGrid | None = None,
) -> pl.DataFrame:
    timestamps = frame["timestamp"]
    dtype = timestamps.dtype
    if not isinstance(dtype, pl.Datetime) or dtype.time_zone != "UTC":
        raise ConfigurationError("provisional discharge requires UTC datetime labels")
    if timestamps.null_count() or timestamps.n_unique() != frame.height:
        raise ConfigurationError(
            "provisional discharge requires unique non-null labels"
        )
    if ((timestamps < start) | (timestamps >= end)).any():
        raise ConfigurationError("provisional discharge labels outside assembly bounds")
    phase = grid.phase if grid is not None else timedelta(0)
    ticks_per_second = {"ns": 1_000_000_000, "us": 1_000_000, "ms": 1_000}[
        dtype.time_unit
    ]
    phase_ticks = int(phase.total_seconds()) * ticks_per_second
    if (
        (timestamps.cast(pl.Int64) - phase_ticks) % (86400 * ticks_per_second) != 0
    ).any():
        raise ConfigurationError("provisional discharge labels off the UTC daily grid")
    if frame.is_empty():
        return frame
    # Only validated UTC midnights cross Python's microsecond datetime boundary.
    labels = timestamps.to_list()
    calendar = pl.DataFrame(
        {"timestamp": pl.datetime_range(min(labels), max(labels), "1d", eager=True)}
    ).cast({"timestamp": dtype})
    return calendar.join(
        frame, on="timestamp", how="left", validate="1:1"
    ).with_columns(pl.col("discharge").fill_null(float("nan")))


def _normalize_standard_discharge(
    frame: pl.DataFrame, *, start: UtcDatetime, end: UtcDatetime
) -> pl.DataFrame:
    calendar = pl.DataFrame(
        {"timestamp": pl.datetime_range(start, end, "1d", closed="left", eager=True)}
    )
    if frame.is_empty():
        return calendar.with_columns(pl.lit(float("nan")).alias("discharge"))
    # Validate labels before casting, preserving the provisional route's rules.
    validated = _normalize_provisional_discharge(frame, start=start, end=end)
    return (
        calendar.cast({"timestamp": validated.schema["timestamp"]})
        .join(validated, on="timestamp", how="left", validate="1:1")
        .with_columns(pl.col("discharge").cast(pl.Float64).fill_null(float("nan")))
    )


def station_cycle_past_target_gaps(time_step: timedelta) -> PastTargetGaps:
    """Plan 810 N2: only the daily station cycle keeps null rows for missing
    days; sub-daily keeps the strict skip (Plan 805 owns its own bound)."""
    return (
        PastTargetGaps.KEEP_NULL
        if time_step == timedelta(days=1)
        else PastTargetGaps.REFUSE
    )


def assemble_station_operational_inputs(
    station_id: StationId,
    model: StationForecastModel | GroupForecastModel,
    model_id: ModelId,
    issue_time: UtcDatetime,
    cycle_time: UtcDatetime,
    nwp_source: str,
    forcing_source: WeatherReanalysisSource | None,
    weather_forecast_store: WeatherForecastStore,
    obs_store: ObservationStore,
    station_store: StationStore,
    basin_store: BasinStore,
    model_state_store: ModelStateStore,
    clock: Callable[[], UtcDatetime],
    forecast_horizon_steps: int,
    time_step: timedelta,
    requirements_override: ModelDataRequirements | None = None,
    static_naming_models: Sequence[object] | None = None,
    weather_policy: FutureWeatherPolicy = FutureWeatherPolicy.LEGACY,
    rating_inputs: NativeRatingInputs | None = None,
    provisional_ifs_tail_mode: ProvisionalIfsTailMode = ProvisionalIfsTailMode.DISABLED,
    selected_weather: AssignmentWeatherInputs | None = None,
    past_target_gaps: PastTargetGaps = PastTargetGaps.REFUSE,
) -> tuple[StationModelInputs, OperationalInputMetadata] | None:
    if selected_weather is not None:
        from sapphire_flow.types.operational_weather import FutureWeatherUse

        if (
            selected_weather.use.station_id != station_id
            or selected_weather.use.issue_time != issue_time
        ):
            raise ConfigurationError(
                "selected weather does not belong to this assignment"
            )
        if isinstance(
            selected_weather.use.future, (FutureWeatherUse, FutureWeatherUseV2)
        ):
            cycle_time = selected_weather.use.future.receipt.cycle_time
        elif rating_inputs is not None:
            raise ConfigurationError(
                "provisional rating lineage requires a verified future weather cycle"
            )

    if provisional_ifs_tail_mode is ProvisionalIfsTailMode.CONTROL_3H:
        if nwp_source != "ifs_ecmwf" or rating_inputs is None:
            raise ConfigurationError(
                "provisional IFS tail requires IFS and native rating inputs"
            )
        if (
            sum(
                binding.station_id == station_id and model_id in binding.model_ids
                for binding in rating_inputs.bindings
            )
            != 1
        ):
            raise ConfigurationError(
                "provisional IFS tail requires a unique station/model binding"
            )
    now = clock()
    # When a station is assigned models with heterogeneous requirements, the
    # caller passes a SUPERSET ``requirements_override`` so every model receives
    # the data it declares (e.g. NWP future forcing). ``model`` is retained only
    # for its ``data_requirements`` fallback when no override is supplied.
    reqs = (
        requirements_override
        if requirements_override is not None
        else model.data_requirements
    )
    declared_grid = reqs.time_grid
    rating_only_persistence = (
        model_id == PERSISTENCE_DAILY_GRID_MODEL_ID
        and getattr(model, "artifact_scope", None) is ArtifactScope.STATION
        and not reqs.past_dynamic_features
        and not reqs.future_dynamic_features
        and not reqs.static_features
        and rating_inputs is not None
        and selected_weather is None
    )
    if declared_grid is not None:
        if (
            declared_grid != model.data_requirements.time_grid
            or declared_grid.label is not PeriodLabel.START
            or declared_grid.grid.step != time_step
            or time_step != timedelta(days=1)
            or reqs.required_past_targets != frozenset({"discharge"})
            or reqs.target_parameters != frozenset({"discharge"})
            or (
                not rating_only_persistence
                and (
                    selected_weather is None
                    or not isinstance(selected_weather.use, WeatherUseV2)
                    or selected_weather.use.grid != declared_grid.grid
                    or getattr(model, "artifact_scope", None) is not ArtifactScope.GROUP
                )
            )
        ):
            raise ConfigurationError(
                "declared-grid inputs require matching selected daily START "
                "group weather"
            )
    elif rating_only_persistence:
        raise ConfigurationError("rating-only persistence requires a declared grid")
    elif selected_weather is not None and isinstance(
        selected_weather.use, WeatherUseV2
    ):
        raise ConfigurationError("period weather requires an explicit model time grid")
    # Plan 228 D4: past_targets bounds are ALIGNED to UTC-calendar bucket
    # boundaries and EXTENDED so `reqs.lookback_steps` buckets are all
    # complete — a non-midnight `issue_time` (a 06/12/18Z cycle) otherwise
    # presents the most recent bucket as a full day when it is really a
    # partial one (measured: 37 rows where a full day is 144).
    #
    # Plan 239 T1: these bounds now serve `past_dynamic` TOO. The earlier
    # comment here called `past_dynamic`'s different, unresampled cadence
    # legitimate — it is the defect, not an exemption: a model declaring a
    # daily step was handed whatever cadence the reanalysis happened to have.
    normalize_standard_discharge = (
        declared_grid is None
        and rating_inputs is None
        and getattr(model, "artifact_scope", None) is ArtifactScope.GROUP
        and requirements_override is None
        and time_step == timedelta(days=1)
        and model.data_requirements.required_past_targets == frozenset({"discharge"})
        and reqs.target_parameters == frozenset({"discharge"})
        and isinstance(model, GroupInputGate)
    )
    target_lookback_steps = (
        dict(reqs.declared_lookbacks).get("discharge", reqs.lookback_steps)
        if normalize_standard_discharge or declared_grid is not None
        else reqs.lookback_steps
    )
    past_targets_start, past_targets_end = aligned_lookback_bounds(
        issue_time, target_lookback_steps, time_step
    )
    past_dynamic_start, _ = aligned_lookback_bounds(
        issue_time, reqs.lookback_steps, time_step
    )
    if declared_grid is not None:
        past_targets_start, past_targets_end = declared_grid.grid.lookback_bounds(
            issue_time, target_lookback_steps
        )
        past_dynamic_start, _ = declared_grid.grid.lookback_bounds(
            issue_time, reqs.lookback_steps
        )

    # --- past_targets ---
    target_parameters = list(reqs.target_parameters)
    all_observations: list[Observation] = []
    # No compatible period/availability declaration exists for the stored daily
    # discharge yet. Keep it missing rather than relabelling DHM reporting days.
    for parameter in target_parameters if declared_grid is None else ():
        obs = obs_store.fetch_observations(
            station_id=station_id,
            parameter=parameter,
            start=past_targets_start,
            end=past_targets_end,
            qc_status=MODEL_INPUT_QC_STATUSES,
        )
        all_observations.extend(obs)

    # Taken from the MODEL-INPUT rows only — the freshness probe below
    # extends `freshness_observations` with more rows, and D5 says that probe
    # must not by itself degrade the forecast.
    observation_qc_coverage = classify_observation_qc_coverage(all_observations)

    past_targets = observations_to_wide_dataframe(all_observations, target_parameters)
    past_targets = resample_to_time_step(
        past_targets, time_step, aggregation_methods=resolved_aggregation_methods(reqs)
    )
    if declared_grid is not None:
        past_targets = pl.DataFrame(
            {
                "timestamp": pl.datetime_range(
                    past_targets_start,
                    past_targets_end,
                    interval=time_step,
                    closed="left",
                    eager=True,
                    time_unit="us",
                ),
            }
        ).with_columns(pl.lit(float("nan")).alias("discharge"))
    rating_lineage = None
    latest_rating_timestamp = None
    if rating_inputs is not None:
        from sapphire_flow.services.rating_inputs import (
            accepted_discharge_periods,
            merge_rating_days,
        )
        from sapphire_flow.types.forecast_period import ForecastPeriodDefinition

        if time_step != timedelta(days=1):
            raise ConfigurationError(
                "provisional rating input requires native daily cadence"
            )
        rating_period = (
            ForecastPeriodDefinition(
                grid=declared_grid.grid,
                label=declared_grid.label,
                aggregation=resolved_aggregation_methods(reqs)["discharge"],
            )
            if declared_grid is not None
            else None
        )
        binding = rating_inputs.binding(station_id, model_id)
        if binding.dated_selection and rating_period is None:
            raise ConfigurationError("dated rating input requires a declared period")
        if (
            binding.dated_selection
            and rating_period is not None
            and binding.accepted_source_periods
        ):
            from sapphire_flow.services.hindcast_inputs import source_fetch_bounds

            read_start, read_end = source_fetch_bounds(
                past_targets_start, past_targets_end, binding.accepted_source_periods
            )
            all_observations = obs_store.fetch_observations(
                station_id=station_id,
                parameter="discharge",
                start=read_start,
                end=read_end,
                qc_status=QcStatus.QC_PASSED,
            )
            observation_qc_coverage = classify_observation_qc_coverage(all_observations)
            accepted = accepted_discharge_periods(
                all_observations,
                binding=binding,
                period=rating_period,
                issue=issue_time,
            )
            offset = (
                time_step
                if declared_grid is not None and declared_grid.label is PeriodLabel.END
                else timedelta(0)
            )
            past_targets = past_targets.select(
                (pl.col("timestamp") + offset).alias("timestamp")
            ).join(accepted, on="timestamp", how="left")
        rating_start = (
            rating_inputs.period_start(
                station_id,
                model_id,
                start=past_targets_start,
                issue=issue_time,
                period=rating_period,
            )
            if rating_period is not None
            else past_targets_start
        )
        from sapphire_flow.types.rating_reconciliation import RatingWindowRead

        if (
            binding.dated_selection
            and rating_period is not None
            and rating_start < past_targets_end
        ):
            rating_window = rating_inputs.read_gaps(
                station_id,
                model_id,
                start=rating_start,
                end=past_targets_end,
                at=issue_time,
                issue=issue_time,
                period=rating_period,
                accepted=past_targets,
            )
        else:
            rating_window = (
                rating_inputs.read_window(
                    station_id,
                    model_id,
                    start=rating_start,
                    end=past_targets_end,
                    at=now,
                )
                if rating_start < past_targets_end
                else RatingWindowRead(
                    start=past_targets_start,
                    end=past_targets_end,
                    records=(),
                    held=(),
                    source_count=0,
                )
            )
        from sapphire_flow.types.rating_input_lineage import RatingUnreconciledSource

        omissions = tuple(
            RatingUnreconciledSource(
                observation_id=source.observation_id,
                timestamp=source.timestamp,
                source_snapshot_sha256=source.source_snapshot_sha256,
            )
            for source in rating_window.held
            if source.observation_id is not None
            and source.timestamp is not None
            and source.source_snapshot_sha256 is not None
        )
        past_targets, rating_lineage, latest_rating_timestamp = merge_rating_days(
            past_targets,
            rating_window.records,
            issue_time=issue_time,
            weather_cycle_time=None if rating_only_persistence else cycle_time,
            unreconciled_sources=omissions,
            period=rating_period,
            native_grid=binding.native_level_grid if binding.dated_selection else None,
            held_periods=frozenset(
                rating_period.grid.floor(source.timestamp)
                for source in rating_window.held
                if source.timestamp is not None
            )
            if binding.dated_selection and rating_period is not None
            else frozenset(),
        )
        if rating_lineage is None:
            log.info(
                "operational_inputs.no_provisional_rating_days",
                station_id=str(station_id),
            )
            no_accepted = (
                "discharge" not in past_targets.columns
                or past_targets.filter(pl.col("discharge").is_finite()).is_empty()
            )
            if (no_accepted or not binding.dated_selection) and (
                rating_only_persistence
                or not (
                    reqs.required_past_targets == frozenset({"discharge"})
                    and reqs.target_parameters == frozenset({"discharge"})
                    and isinstance(model, GroupInputGate)
                )
            ):
                return None
            # Missing target history is an input to the model's FI tolerance gate,
            # not evidence that rating-derived discharge was consumed.
            if past_targets.is_empty():
                past_targets = pl.DataFrame(
                    {
                        "timestamp": pl.datetime_range(
                            past_targets_start,
                            past_targets_end,
                            interval=time_step,
                            closed="left",
                            eager=True,
                        ),
                    }
                ).with_columns(pl.lit(float("nan")).alias("discharge"))
        else:
            assert rating_lineage.rating_input is not None
            rejected_measured = (
                obs_store.fetch_observations(
                    station_id=station_id,
                    parameter="discharge",
                    start=past_targets_start,
                    end=past_targets_end,
                    qc_status=(
                        QcStatus.QC_FAILED,
                        QcStatus.QC_SUSPECT,
                        QcStatus.MISSING,
                    ),
                )
                if declared_grid is None
                else []
            )
            rejected_counts: dict[UtcDatetime, int] = {}
            for observation in rejected_measured:
                day = ensure_utc(
                    observation.timestamp.replace(
                        hour=0, minute=0, second=0, microsecond=0
                    )
                )
                rejected_counts[day] = rejected_counts.get(day, 0) + 1
            rating_lineage = replace(
                rating_lineage,
                rating_input=replace(
                    rating_lineage.rating_input,
                    days=tuple(
                        replace(
                            day,
                            measured_rejected=rejected_counts.get(day.day, 0),
                            warnings=tuple(
                                sorted(
                                    set(day.warnings)
                                    | (
                                        {"measured_discharge_rejected"}
                                        if rejected_counts.get(day.day, 0)
                                        else set()
                                    )
                                )
                            ),
                        )
                        for day in rating_lineage.rating_input.days
                    ),
                ),
            )
            assert rating_lineage.rating_input is not None
            if any(day.unassessed for day in rating_lineage.rating_input.days):
                observation_qc_coverage = ObservationQcCoverage.CONTAINS_UNCHECKED

    # Plan 228 D1(C): backstop shared with the hindcast assembler — see
    # `validate_time_step_cadence` for why this is scoped to past_targets.
    #
    # Review fixer round (major): a real BAFU/SwissMetNet lookback window
    # can legitimately contain an isolated missing bucket (sensor/comms
    # gap) — the SAME real-world condition this module already treats as
    # "skip this station's forecast for this cycle" (e.g. `no_observations`
    # above, `no_nwp` below), never as a station-failed bug. Skip the SAME
    # way here: return `None` so the caller's `inputs_result is None`
    # branch degrades this one cycle cleanly, instead of raising into the
    # generic per-station `except Exception` that counts it as a failure.
    normalize_discharge = (
        rating_inputs is not None
        and time_step == timedelta(days=1)
        and reqs.target_parameters == frozenset({"discharge"})
        and {"timestamp", "discharge"} <= set(past_targets.columns)
        and set(past_targets.columns)
        <= {"timestamp", "discharge", "available_at_us:discharge"}
        and isinstance(model, GroupInputGate)
    )
    try:
        if normalize_standard_discharge:
            past_targets = _normalize_standard_discharge(
                past_targets, start=past_targets_start, end=past_targets_end
            )
        elif normalize_discharge:
            past_targets = _normalize_provisional_discharge(
                past_targets,
                start=past_targets_start,
                end=past_targets_end,
                grid=declared_grid.grid if declared_grid is not None else None,
            )
        elif (
            past_target_gaps is PastTargetGaps.KEEP_NULL
            and declared_grid is None
            and rating_inputs is None
        ):
            # Plan 810: keep the grid regular with null rows; each model
            # decides what a missing day means. Nothing is filled.
            past_targets = reindex_to_expected_buckets(
                past_targets,
                expected_past_buckets(issue_time, time_step, target_lookback_steps),
            )
        # The shared cadence guard reads integer durations as microseconds.
        # Exact daily alignment above makes this validation-only cast lossless.
        cadence_targets = (
            past_targets.cast({"timestamp": pl.Datetime("us", "UTC")})
            if normalize_discharge or normalize_standard_discharge
            else past_targets
        )
        validate_time_step_cadence(
            cadence_targets, time_step, context="operational_inputs.past_targets"
        )
    except ConfigurationError as exc:
        log.warning(
            "operational_inputs.cadence_mismatch_skip",
            station_id=str(station_id),
            issue_time=str(issue_time),
            error=str(exc),
        )
        return None

    # Freshness must reflect the LATEST raw observation, not the aligned
    # `past_targets` window (review fixer round, major): `past_targets_end`
    # excludes the current UTC-calendar bucket entirely (D4), so at a
    # 06/12/18Z cycle `all_observations` stops ~6-18h before `issue_time`
    # even when a fresh reading landed minutes ago — manufacturing spurious
    # staleness (measured: ~6.2h at 06Z, enough to cross the default
    # warning threshold; worse at 12Z/18Z). Fetch the trailing gap
    # `[past_targets_end, issue_time)` separately, UNRESAMPLED, for
    # freshness only — it is never mixed into `past_targets`.
    freshness_observations: list[Observation] = list(all_observations)
    if declared_grid is None and past_targets_end < issue_time:
        for parameter in target_parameters:
            freshness_observations.extend(
                obs_store.fetch_observations(
                    station_id=station_id,
                    parameter=parameter,
                    start=past_targets_end,
                    end=issue_time,
                    qc_status=MODEL_INPUT_QC_STATUSES,
                )
            )

    latest_obs_ts = max((o.timestamp for o in freshness_observations), default=None)
    if latest_rating_timestamp is not None:
        latest_obs_ts = (
            max(latest_obs_ts, latest_rating_timestamp)
            if latest_obs_ts
            else latest_rating_timestamp
        )
    observation_staleness_hours: float | None = None
    if latest_obs_ts is not None:
        observation_staleness_hours = (now - latest_obs_ts).total_seconds() / 3600.0
    else:
        log.warning(
            "operational_inputs.no_observations",
            station_id=str(station_id),
            issue_time=str(issue_time),
        )

    # Short-lookback check: warn when some target observations exist but the
    # per-target minimum non-null count is fewer than reqs.lookback_steps.
    # Skips the wholly-absent-obs case (owned by no_observations above) and
    # early-exits for zero-target models (avoids min() of an empty sequence).
    # Column-presence guard: a declared target with zero obs has no column in
    # the resampled frame (observations_to_wide_dataframe only builds a column
    # when at least one obs exists); indexing an absent column raises
    # ColumnNotFoundError, so count it as 0 instead.
    if latest_obs_ts is not None and reqs.target_parameters:
        per_target_counts = {
            p: (
                int(past_targets[p].is_finite().sum())
                if normalize_discharge
                or normalize_standard_discharge
                or declared_grid is not None
                else past_targets[p].drop_nulls().len()
            )
            if p in past_targets.columns
            else 0
            for p in reqs.target_parameters
        }
        lookback_got = min(per_target_counts.values())
        if lookback_got < target_lookback_steps:
            log.warning(
                "operational_inputs.short_lookback",
                station_id=str(station_id),
                issue_time=str(issue_time),
                representative_model_id=str(model_id),
                per_target_counts=per_target_counts,
                lookback_needed=target_lookback_steps,
                lookback_got=lookback_got,
            )

    # --- past_dynamic ---
    past_dynamic_features = list(reqs.past_dynamic_features)
    raw_forcing: list[RawHistoricalForcing] = []
    tail_records: list[WeatherForecastRecord] = []
    if selected_weather is not None:
        past_dynamic = selected_weather.past_dynamic
    elif past_dynamic_features:
        if forcing_source is None:
            raise ConfigurationError("past weather inputs require a reanalysis source")
        reanalysis_bindings = station_store.fetch_reanalysis_bindings(station_id)
        raw_forcing = forcing_source.fetch_reanalysis(
            station_configs=reanalysis_bindings,
            # Plan 239 T1: the SAME aligned, complete-bucket window
            # `past_targets` uses. The naive `lookback_start`/`issue_time`
            # window has a partial bucket at both ends whenever `issue_time`
            # is not itself a boundary (any 06/12/18Z cycle for a daily model).
            start=past_dynamic_start,
            end=past_targets_end,
            parameters=past_dynamic_features,
        )
        past_dynamic = raw_forcing_to_dataframe(
            raw_forcing, station_id, past_dynamic_features
        )
        if past_dynamic is None:
            log.warning(
                "operational_inputs.no_past_dynamic",
                station_id=str(station_id),
                issue_time=str(issue_time),
            )
            past_dynamic = pl.DataFrame()
        else:
            # Plan 239 T1: resample to the model's DECLARED step, exactly as
            # `past_targets` has been since Plan 228. Without this a daily model
            # bound to an hourly reanalysis silently received 24x the rows it
            # declared — nothing raised, the forecast was simply computed from
            # the wrong thing. Per-variable aggregation is the model's own
            # declaration (precip SUM, temperature MEAN, ...), never a guess.
            past_dynamic = resample_to_time_step(
                past_dynamic,
                time_step,
                aggregation_methods=resolved_aggregation_methods(reqs),
            )
            # Plan 261 T1: MeteoSwiss publishes ~2.4 days behind, so the
            # measured leg always stops short of the window. Extend it from
            # stored forecasts (freshest covering cycle, control member) —
            # in memory, never persisted.
            past_dynamic = fill_past_forcing_tail(
                past_dynamic,
                station_id=station_id,
                nwp_source=nwp_source,
                weather_forecast_store=weather_forecast_store,
                parameters=past_dynamic_features,
                window_end=past_targets_end,
                time_step=time_step,
                aggregation_methods=resolved_aggregation_methods(reqs),
                source_records=tail_records,
                provisional_ifs_tail_mode=provisional_ifs_tail_mode,
            )
    else:
        past_dynamic = pl.DataFrame()

    # --- future_dynamic (NWP) ---
    if rating_only_persistence:
        nwp_records = []
    elif selected_weather is not None:
        nwp_records = list(selected_weather.future_records)
    else:
        nwp_records = weather_forecast_store.fetch_weather_forecasts(
            station_id=station_id,
            nwp_source=nwp_source,
            cycle_time=cycle_time,
            parameters=list(reqs.future_dynamic_features)
            if reqs.future_dynamic_features
            else None,
        )
    if not nwp_records and reqs.future_dynamic_features:
        # Plan 145 D3.2d: log-and-continue rather than abort-the-whole-assembly.
        # `_pivot_nwp_records([], ...)` below yields an empty `future_dynamic`
        # frame, and the per-model `assess_future_coverage` gate (run per-model,
        # AFTER assembly, on the model's OWN `future_dynamic_features` — never
        # this station-superset `reqs`) is what suppresses an NWP-fed model on
        # that empty frame ("required feature '<x>' absent"), advancing the
        # fallback loop to a non-NWP model. Returning `None` here used to skip
        # the WHOLE station — including a non-NWP fallback assigned alongside
        # the NWP-fed model — whenever the superset future read was empty
        # (snow-absent or IFS-absent alike). No superset pruning and no
        # per-variable availability is threaded here; this is the general,
        # simpler fix (see the plan's Problem §3.4 / D3.2d).
        log.warning(
            "operational_inputs.no_nwp",
            station_id=str(station_id),
            issue_time=str(issue_time),
            nwp_source=nwp_source,
            cycle_time=str(cycle_time),
        )

    # Aggregate hourly per-member NWP to the model's time_step (daily), drop
    # backdated buckets, cap to the horizon, and pivot to a wide frame — see
    # `build_future_dynamic_frame` for the full rationale (Plan 151 T6
    # extraction; behaviour unchanged, now shared with the per-track
    # assembler).
    if selected_weather is not None:
        future_dynamic = selected_weather.future_dynamic
    else:
        future_dynamic = build_future_dynamic_frame(
            nwp_records,
            time_step=time_step,
            issue_time=issue_time,
            forecast_horizon_steps=forecast_horizon_steps,
            future_dynamic_features=reqs.future_dynamic_features,
            ensemble_mode=reqs.ensemble_mode,
            weather_policy=weather_policy,
        )
    # The quality checker ignores age for RUNOFF_ONLY forecasts.
    nwp_age_hours = (
        0.0 if rating_only_persistence else (now - cycle_time).total_seconds() / 3600.0
    )
    if nwp_age_hours < 0:
        log.warning(
            "operational_inputs.nwp_cycle_in_future", nwp_age_hours=nwp_age_hours
        )
        nwp_age_hours = 0.0

    # --- static ---
    static_df: pl.DataFrame | None = None
    station_config = station_store.fetch_station(station_id)
    if station_config is not None and station_config.basin_id is not None:
        basin = basin_store.fetch_basin(station_config.basin_id)
        if basin is not None and basin.attributes:
            # Plan 155 T2 (G8) + D16, fixer round (major finding): the
            # frame is shared across EVERY model assigned to this station
            # (``reqs.static_features`` is a cross-model UNION when a
            # ``requirements_override`` superset is supplied -- see
            # ``flows/run_forecast_cycle.py::build_superset_requirements``),
            # so resolution must be scoped PER assigned model, not gated on
            # ``model`` alone (a single representative, e.g. the
            # highest-priority assignment) -- see
            # ``services/caravan_statics.py::resolve_shared_static_frame``
            # for why: a bare-name collision between a CARAVAN-declaring and
            # a NATIVE co-assignment must raise, not silently share one
            # model's resolution with the other. Defaults to ``[model]``
            # when the caller has no broader assignment set (e.g. the GROUP
            # path, which only ever assembles for one model).
            # Round-3 review (MAJOR): the invoked ``model`` is ALWAYS part
            # of the resolution set, never merely the fallback when the
            # caller passes nothing. A ``static_naming_models`` that omitted
            # it -- ``[]``, or a list built from a different assignment set
            # -- made ``resolve_shared_static_frame`` see no CARAVAN
            # declaration and hand this model the raw bare attributes, i.e.
            # CAMELS-CH's ``area``, which rescales every discharge. Uniting
            # rather than replacing makes that leak structurally impossible
            # instead of relying on every caller to pass a correct list; a
            # genuine regime disagreement still raises via the
            # differing-regimes guard inside the resolver.
            static_df = pl.DataFrame(
                [
                    resolve_shared_static_frame(
                        basin.attributes,
                        [model, *(static_naming_models or ())],
                        station_code=station_config.code,
                    )
                ]
            )

    # --- warm-up state ---
    # ``clock=lambda: now`` reuses the SAME instant already computed above
    # (for observation staleness / nwp age) so this extraction is exactly
    # behaviour-preserving: no second real ``clock()`` call is introduced.
    # The state BYTES (``warm_up.prior_state``) are not carried out of the
    # assembler — the station-cycle path reads its own per-assignment state
    # via ``ModelRunContext`` (Plan 148 D2). Only source/age survive on
    # ``OperationalInputMetadata`` as shared provenance for the GROUP path.
    warm_up = (
        WarmUpState(
            prior_state=None,
            warm_up_source=WarmUpSource.COLD_START,
            warm_up_state_age_hours=None,
        )
        if rating_inputs is not None
        else load_warm_up_state(model_state_store, station_id, model_id, lambda: now)
    )
    if rating_lineage is not None:
        assert rating_lineage.rating_input is not None
        rating_lineage = replace(
            rating_lineage,
            rating_input=replace(
                rating_lineage.rating_input,
                weather_record_ids=tuple(
                    sorted({str(record.id) for record in [*nwp_records, *tail_records]})
                ),
                forcing_versions=tuple(
                    sorted({(record.source, record.version) for record in raw_forcing})
                ),
            ),
        )
    warm_up_state_age_hours = warm_up.warm_up_state_age_hours
    warm_up_source = warm_up.warm_up_source

    inputs = StationModelInputs(
        time_grid=declared_grid,
        station_id=station_id,
        data=StationInputData(
            past_targets=past_targets,
            past_dynamic=past_dynamic,
            future_dynamic=future_dynamic,
            static=static_df,
        ),
        issue_time=issue_time,
        forecast_horizon_steps=forecast_horizon_steps,
        time_step=time_step,
        # Plan 151 D10: stated explicitly (it is also the default) — this is
        # the LEGACY superset assembler. `build_superset_requirements` sizes
        # ONE frame to the MAX horizon across the station's co-assigned
        # models, so a shorter-horizon model is over-delivered BY DESIGN and
        # the FI boundary must NOT truncate it to that model's own
        # `future_steps` (`models/nwp_regression.py`: over-delivery "is
        # tolerated and forecast in full").
        forcing_route=ForcingRoute.LEGACY_SUPERSET
        if selected_weather is None
        else ForcingRoute.PER_TRACK,
        source_evidence=StationSourceEvidence(
            observations=tuple(all_observations),
            freshness_observations=tuple(freshness_observations),
            historical_forcing=tuple(raw_forcing),
            future_weather=tuple(nwp_records),
            tail_weather=tuple(tail_records),
            weather_use=None if selected_weather is None else selected_weather.use,
        ),
    )
    metadata = OperationalInputMetadata(
        warm_up_source=warm_up_source,
        warm_up_state_age_hours=warm_up_state_age_hours,
        observation_staleness_hours=observation_staleness_hours,
        observation_qc_coverage=observation_qc_coverage,
        input_lineage=rating_lineage,
        normalized_discharge_steps=target_lookback_steps
        if normalize_standard_discharge or declared_grid is not None
        else None,
        nwp_age_hours=nwp_age_hours,
    )

    return inputs, metadata
