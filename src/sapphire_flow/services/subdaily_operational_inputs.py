"""Input assembly for a two-branch sub-daily group model (Plan 805 A4b).

Primary branch, 3-hourly: past weather is the stitched ICON control leg (never
reanalysis), future weather the issuing ICON cycle's 21 members. Secondary
branch, fixed-CET days (UTC+1): past weather is the stored daily reanalysis, its
1 to 3 newest missing days built from the stitched ICON control leg. Discharge
is never filled or interpolated: hourly means (5 of 6 ten-minute readings; an
imported hourly row is one complete hour and beats the live readings of its
hour), 3 of 3 hours per 3 h bin, 23 of 24 per CET day. A bucket that fails its
rule stays NaN. Two tiers (Plan 805 A10f, from the A10a measurement): older
buckets may be NaN up to ``MAX_MISSING_DISCHARGE_BINS`` bins and
``MAX_MISSING_DISCHARGE_DAYS`` days, the days in runs of at most
``MAX_MISSING_DISCHARGE_DAY_RUN``, more fails the gauge (tier 1); the NEWEST 3 h
bin and the NEWEST CET day may be NaN without failing it, the gauge forecasts
and is labelled degraded, and those two count toward neither bound (tier 2,
shadow use only). Observed discharge carries ``available_at_us:discharge``
(bucket stamp + step, epoch us) on NaN rows too: the pinned aquacast nulls all
observed values without it. Nothing stamped after the issue is read.

A CET day is bucketed at its START (D-1 23:00 UTC) and relabelled ``D 00:00
UTC``, the label aquacast and the M3/Track B scripts use. Every anticipated
shortfall is returned as a ``SubdailyInputFailure``, never raised.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from math import isnan
from typing import TYPE_CHECKING

import polars as pl

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.caravan_statics import resolve_shared_static_frame
from sapphire_flow.services.input_quality import (
    MODEL_INPUT_QC_STATUSES,
    classify_observation_qc_coverage,
)
from sapphire_flow.services.operational_inputs import (
    DegradedInput,
    OperationalInputMetadata,
    load_warm_up_state,
    raw_forcing_to_dataframe,
)
from sapphire_flow.services.scoreboard.align import ceil_hours, hourly_truth
from sapphire_flow.services.subdaily_resample import (
    CET_DAY_GRID,
    HOUR,
    ICON_3H_RULE,
    ICON_CET_DAY_RULE,
    THREE_HOUR_GRID,
    BucketRule,
    complete_bucket_resample,
    end_to_start,
    stitch_past_leg,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AggregationMethod, ObservationSource
from sapphire_flow.types.forecast_evidence import StationSourceEvidence
from sapphire_flow.types.group_input import GroupMemberInputReason
from sapphire_flow.types.model import (
    BranchFrames,
    StationInputData,
    StationModelInputs,
    secondary_branches_of,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from sapphire_flow.protocols.adapters import WeatherReanalysisSource
    from sapphire_flow.protocols.forecast_model import GroupForecastModel
    from sapphire_flow.protocols.stores import (
        BasinStore,
        ModelStateStore,
        ObservationStore,
        StationStore,
        WeatherForecastStore,
    )
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.group_input import InputFailureDetail
    from sapphire_flow.types.ids import ModelId, StationId
    from sapphire_flow.types.model import BranchRequirement
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.time_grid import TimeGrid
    from sapphire_flow.types.weather import WeatherForecastRecord

N_ICON_MEMBERS = 21
MAX_ICON_FILLED_DAYS = 3
MIN_READINGS_PER_HOUR = 5
# Plan 805 A10f tier-1 gap bound for the OLDER past discharge, owner decision
# 2026-12-17 from the A10a measurement (`docs/plans/805-subdaily-model-onboarding.md`
# A10a, A10f): of the 210 CET days at most 10 missing, in runs of at most 3
# consecutive days; of the 56 3 h bins at most 7 missing. The newest bin and the
# newest day are NOT counted here (tier 2, `DegradedInput`): a missing newest bin
# costs about +13 % MAE and a missing newest day about +12 %, so those issues are
# labelled degraded and kept out of the scoreboard headline. Tier 2 is for shadow
# use only: when the model leaves shadow use it becomes a hard refusal.
MAX_MISSING_DISCHARGE_DAYS = 10
MAX_MISSING_DISCHARGE_DAY_RUN = 3
MAX_MISSING_DISCHARGE_BINS = 7

_DAY = timedelta(days=1)
# CET bucket start (D-1 23:00 UTC) to the aquacast label (D 00:00 UTC).
_CET_LABEL_SHIFT = CET_DAY_GRID.step - CET_DAY_GRID.phase
_CONTROL_MEMBERS: frozenset[int | None] = frozenset({None, 0})
_TS = pl.Datetime("us", "UTC")
_DISCHARGE_3H = {
    "discharge": BucketRule(method=AggregationMethod.MEAN, min_slots=3),
}
_DISCHARGE_DAY = {
    "discharge": BucketRule(method=AggregationMethod.MEAN, min_slots=23),
}


@dataclass(frozen=True, kw_only=True, slots=True)
class SubdailyInputFailure:
    """One gauge's anticipated input shortfall, mapped to a member issue."""

    reason: GroupMemberInputReason
    detail: InputFailureDetail
    message: str


SubdailyAssembly = (
    tuple[StationModelInputs, OperationalInputMetadata] | SubdailyInputFailure
)


def assemble_subdaily_station_inputs(
    *,
    station_id: StationId,
    model: GroupForecastModel,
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
) -> SubdailyAssembly:
    reqs = model.data_requirements
    daily, reanalysis_source = check_subdaily_model(
        model, time_step=time_step, forcing_source=forcing_source
    )
    weather = sorted(reqs.future_dynamic_features)
    issue = ensure_utc(issue_time)
    if ensure_utc(cycle_time) != issue:
        return _fail(
            GroupMemberInputReason.WEATHER_EXPIRED,
            "late_icon_cycle",
            f"resolved weather cycle {cycle_time} is not the issue {issue}",
        )
    past_bins = _bucket_starts(THREE_HOUR_GRID, issue, reqs.lookback_steps)
    past_days = _bucket_starts(CET_DAY_GRID, issue, daily.lookback_steps)
    day_d = CET_DAY_GRID.floor(issue)
    future_bins = [
        ensure_utc(issue + k * time_step) for k in range(forecast_horizon_steps)
    ]
    future_days = [
        _label(ensure_utc(day_d + k * _DAY))
        for k in range(daily.forecast_horizon_steps or 0)
    ]
    up_to_issue = ensure_utc(issue + timedelta(microseconds=1))

    # --- discharge: never filled; absent buckets stay NaN up to the A10b bound ---
    observations = obs_store.fetch_observations(
        station_id=station_id,
        parameter="discharge",
        start=ensure_utc(min(past_bins[0], past_days[0]) - HOUR),
        end=up_to_issue,
        qc_status=MODEL_INPUT_QC_STATUSES,
    )
    hourly, imported = _hourly_discharge(observations)
    hourly_q = end_to_start(hourly)
    q_bins = complete_bucket_resample(
        hourly_q, THREE_HOUR_GRID.step, phase=THREE_HOUR_GRID.phase, rule=_DISCHARGE_3H
    )
    q_days = complete_bucket_resample(
        hourly_q, CET_DAY_GRID.step, phase=CET_DAY_GRID.phase, rule=_DISCHARGE_DAY
    )
    absent_bins = _absent(q_bins, past_bins)
    absent_days = _absent(q_days, past_days)
    degraded = _degraded(
        newest_bin_absent=past_bins[-1] in absent_bins,
        newest_day_absent=past_days[-1] in absent_days,
    )
    # Tier 1 counts the older buckets only; the newest of each is tier 2.
    missing_bins = [b for b in absent_bins if b != past_bins[-1]]
    missing_days = [d for d in absent_days if d != past_days[-1]]
    day_run = _longest_run(missing_days, _DAY)
    if (
        len(missing_bins) > MAX_MISSING_DISCHARGE_BINS
        or len(missing_days) > MAX_MISSING_DISCHARGE_DAYS
        or day_run > MAX_MISSING_DISCHARGE_DAY_RUN
    ):
        return _fail(
            GroupMemberInputReason.MISSING_REQUIRED_TARGET,
            "past_discharge",
            f"{len(missing_days)} older CET days (bound {MAX_MISSING_DISCHARGE_DAYS}, "
            f"longest run {day_run}, bound {MAX_MISSING_DISCHARGE_DAY_RUN}) and "
            f"{len(missing_bins)} older 3 h bins (bound {MAX_MISSING_DISCHARGE_BINS}) "
            f"of the past discharge incomplete, first "
            f"{min(missing_days + missing_bins)}",
        )
    window_start = min(past_bins[0], past_days[0])
    imported_hours = sum(window_start < t <= issue for t in imported)

    # --- past weather: stitched control leg; daily reanalysis + capped fill ---
    control = weather_forecast_store.fetch_lookback(
        station_id=station_id,
        nwp_source=nwp_source,
        start=ensure_utc(min(past_bins[0], day_d - MAX_ICON_FILLED_DAYS * _DAY) + HOUR),
        end=up_to_issue,
        parameters=weather,
        member_ids=_CONTROL_MEMBERS,
    )
    control = [r for r in control if ensure_utc(r.cycle_time) < issue]
    stitched = stitch_past_leg(control).select("timestamp", *weather)
    hourly_w = end_to_start(stitched)
    w_bins = complete_bucket_resample(
        hourly_w,
        THREE_HOUR_GRID.step,
        phase=THREE_HOUR_GRID.phase,
        rule=_rule(ICON_3H_RULE, weather),
    )
    raw_forcing = reanalysis_source.fetch_reanalysis(
        station_configs=station_store.fetch_reanalysis_bindings(station_id),
        start=_label(past_days[0]),
        end=_label(day_d),
        parameters=weather,
    )
    daily_weather = _daily_past_weather(
        raw_forcing_to_dataframe(raw_forcing, station_id, weather),
        icon_days=_cet_days(hourly_w, weather),
        labels=[_label(d) for d in past_days],
        weather=weather,
    )
    if isinstance(daily_weather, SubdailyInputFailure):
        return daily_weather
    daily_past, filled_days = daily_weather
    # Also catches a hole in the stitched hours of issue day D (Track B: past).
    if gaps := _absent(w_bins.drop_nulls(weather), past_bins):
        return _fail(
            GroupMemberInputReason.INPUTS_UNAVAILABLE,
            "past_weather",
            f"{len(gaps)} 3 h past-weather bins incomplete, first {gaps[0]}",
        )

    # --- future weather: the issuing cycle, exactly 21 members ---
    records = weather_forecast_store.fetch_weather_forecasts(
        station_id=station_id,
        nwp_source=nwp_source,
        cycle_time=issue,
        parameters=weather,
    )
    members = sorted({r.member_id for r in records if r.member_id is not None})
    if len(members) != N_ICON_MEMBERS:
        return _fail(
            GroupMemberInputReason.INSUFFICIENT_FUTURE,
            "late_icon_cycle" if len(members) < N_ICON_MEMBERS else "future_weather",
            f"issuing cycle has {len(members)} of {N_ICON_MEMBERS} members",
        )
    future = _future_frames(
        records,
        members=members,
        weather=weather,
        day_d_prefix=stitched.filter(pl.col("timestamp") > day_d),
        bins=future_bins,
        days=future_days,
    )
    if future is None:
        return _fail(
            GroupMemberInputReason.INSUFFICIENT_FUTURE,
            "future_weather",
            f"a member lacks a step of {len(future_bins)} or a day of "
            f"{len(future_days)}",
        )
    future_3h, future_daily = future

    # --- statics ---
    static = _static_frame(model, station_id, station_store, basin_store)
    # Same rule as the daily group path (`run_group_forecast._missing_static`).
    absent_statics = sorted(
        name
        for name in reqs.static_features
        if static is None
        or name not in static.columns
        or (value := static[name][0]) is None
        or (isinstance(value, float) and isnan(value))
    )
    if absent_statics:
        return _fail(
            GroupMemberInputReason.MISSING_DECLARED_STATIC,
            "statics",
            f"declared statics missing: {', '.join(absent_statics)}",
        )

    now = clock()
    warm_up = load_warm_up_state(model_state_store, station_id, model_id, lambda: now)
    latest = max((o.timestamp for o in observations), default=None)
    inputs = StationModelInputs(
        station_id=station_id,
        data=StationInputData(
            past_targets=_with_availability(
                _dense(q_bins, past_bins, ["discharge"]), THREE_HOUR_GRID.step
            ),
            past_dynamic=_dense(w_bins, past_bins, weather),
            future_dynamic=future_3h,
            static=static,
            secondary_dynamic=(
                BranchFrames(
                    time_step=daily.time_step,
                    past_targets=_with_availability(
                        _dense(
                            _relabel(q_days),
                            [_label(d) for d in past_days],
                            ["discharge"],
                        ),
                        _DAY,
                    ),
                    past_dynamic=daily_past,
                    future_dynamic=future_daily,
                ),
            ),
        ),
        issue_time=issue_time,
        forecast_horizon_steps=forecast_horizon_steps,
        time_step=time_step,
        time_grid=reqs.time_grid,
        source_evidence=StationSourceEvidence(
            observations=tuple(observations),
            freshness_observations=tuple(observations),
            historical_forcing=tuple(raw_forcing),
            future_weather=tuple(records),
            tail_weather=tuple(control),
        ),
    )
    metadata = OperationalInputMetadata(
        warm_up_source=warm_up.warm_up_source,
        warm_up_state_age_hours=warm_up.warm_up_state_age_hours,
        observation_staleness_hours=None
        if latest is None
        else (now - latest).total_seconds() / 3600.0,
        nwp_age_hours=max(0.0, (now - issue).total_seconds() / 3600.0),
        observation_qc_coverage=classify_observation_qc_coverage(observations),
        icon_filled_days=filled_days,
        discharge_missing_days=len(missing_days),
        discharge_missing_bins=len(missing_bins),
        discharge_imported_hours=imported_hours,
        degraded_input=degraded,
    )
    return inputs, metadata


def check_subdaily_model(
    model: GroupForecastModel,
    *,
    time_step: timedelta,
    forcing_source: WeatherReanalysisSource | None,
) -> tuple[BranchRequirement, WeatherReanalysisSource]:
    """The model's daily branch and the reanalysis source, or ConfigurationError
    for a shape or a configuration this assembler does not serve."""
    branches = secondary_branches_of(model)
    reqs = model.data_requirements
    if (
        len(branches) != 1
        or branches[0].time_step != _DAY
        or branches[0].forecast_horizon_steps is None
        or time_step != THREE_HOUR_GRID.step
        or reqs.required_past_targets != frozenset({"discharge"})
        or not reqs.future_dynamic_features <= ICON_3H_RULE.keys()
        or reqs.past_dynamic_features != reqs.future_dynamic_features
        or branches[0].future_dynamic_features != reqs.future_dynamic_features
    ):
        raise ConfigurationError(
            "sub-daily assembly supports a two-branch model only: 3 h primary and "
            "daily secondary, discharge target, ICON precipitation/temperature"
        )
    if forcing_source is None:
        raise ConfigurationError(
            "sub-daily daily past weather needs a reanalysis source"
        )
    return branches[0], forcing_source


def _fail(
    reason: GroupMemberInputReason, detail: InputFailureDetail, message: str
) -> SubdailyInputFailure:
    return SubdailyInputFailure(reason=reason, detail=detail, message=message)


def _bucket_starts(grid: TimeGrid, issue: UtcDatetime, steps: int) -> list[UtcDatetime]:
    start, _ = grid.lookback_bounds(issue, steps)
    return [ensure_utc(start + k * grid.step) for k in range(steps)]


def _label(cet_bucket_start: UtcDatetime) -> UtcDatetime:
    return ensure_utc(cet_bucket_start + _CET_LABEL_SHIFT)


def _relabel(cet_days: pl.DataFrame) -> pl.DataFrame:
    return cet_days.with_columns(pl.col("timestamp") + _CET_LABEL_SHIFT)


def _rule(rule: dict[str, BucketRule], names: Sequence[str]) -> dict[str, BucketRule]:
    return {name: rule[name] for name in names}


def _cet_days(hourly_start_stamped: pl.DataFrame, weather: list[str]) -> pl.DataFrame:
    """Labelled CET days of a start-stamped hourly frame; complete days only."""
    days = complete_bucket_resample(
        hourly_start_stamped,
        CET_DAY_GRID.step,
        phase=CET_DAY_GRID.phase,
        rule=_rule(ICON_CET_DAY_RULE, weather),
    )
    return _relabel(days).drop_nulls(weather)


def _degraded(*, newest_bin_absent: bool, newest_day_absent: bool) -> DegradedInput:
    match (newest_bin_absent, newest_day_absent):
        case (True, True):
            return DegradedInput.NEWEST_BIN_AND_DAY
        case (True, False):
            return DegradedInput.NEWEST_BIN
        case (False, True):
            return DegradedInput.NEWEST_DAY
        case _:
            return DegradedInput.NONE


def _longest_run(stamps: list[UtcDatetime], step: timedelta) -> int:
    """The longest run of consecutive `step`-spaced stamps (0 for none)."""
    longest = run = 0
    previous: UtcDatetime | None = None
    for stamp in sorted(stamps):
        run = run + 1 if previous is not None and stamp - previous == step else 1
        longest = max(longest, run)
        previous = stamp
    return longest


def _absent(frame: pl.DataFrame, stamps: list[UtcDatetime]) -> list[UtcDatetime]:
    have = set(frame["timestamp"].to_list())
    return [stamp for stamp in stamps if stamp not in have]


def _dense(
    frame: pl.DataFrame, stamps: list[UtcDatetime], columns: list[str]
) -> pl.DataFrame:
    grid = pl.DataFrame({"timestamp": pl.Series(stamps, dtype=_TS)})
    return (
        grid.join(frame.select("timestamp", *columns), on="timestamp", how="left")
        .with_columns(
            pl.col(c).cast(pl.Float64).fill_null(float("nan")) for c in columns
        )
        .sort("timestamp")
    )


def _with_availability(frame: pl.DataFrame, step: timedelta) -> pl.DataFrame:
    """Observed discharge known at stamp + step (UTC epoch us), as
    `scripts/m3_run_model.py` passes it to the pinned aquacast."""
    return frame.with_columns(
        (pl.col("timestamp") + step).dt.epoch("us").alias("available_at_us:discharge")
    )


def _hourly_discharge(
    observations: Sequence[Observation],
) -> tuple[pl.DataFrame, list[UtcDatetime]]:
    """End-stamped hourly means and the stamps of the imported hours among them.

    An on-the-hour row is an imported hourly mean (one complete hour) when its
    source is `MANUAL_IMPORT`, or when it lies before the first sub-hourly
    reading (Plan 805 A6 stores those as `MEASURED`). Imported rows are split
    from live readings before any de-duplication, which is per (timestamp,
    source): an imported hour replaces the live-derived mean of its hour, and
    that hour's live readings (the 10 minute readings in (hour - 1 h, hour])
    do not count towards the 5-of-6 rule. Every other reading counts under the
    5-of-6 rule (`scoreboard.align.hourly_truth`)."""
    frame = (
        pl.DataFrame(
            {
                "timestamp": [o.timestamp for o in observations],
                "value": [o.value for o in observations],
                "manual": [
                    o.source is ObservationSource.MANUAL_IMPORT for o in observations
                ],
            },
            schema={"timestamp": _TS, "value": pl.Float64, "manual": pl.Boolean},
        )
        .filter(pl.col("value").is_finite())
        .unique(subset=["timestamp", "manual"], keep="last", maintain_order=True)
    )
    on_hour = pl.col("timestamp") == pl.col("timestamp").dt.truncate("1h")
    first_live = frame.filter(~on_hour)["timestamp"].min()
    imported_rule = on_hour & (
        pl.col("manual")
        if first_live is None
        else pl.col("manual") | (pl.col("timestamp") < first_live)
    )
    # An imported hour held under both sources: the MANUAL_IMPORT row wins.
    imported = (
        frame.filter(imported_rule)
        .sort("manual", descending=True, maintain_order=True)
        .unique(subset="timestamp", keep="first", maintain_order=True)
        .select("timestamp", pl.col("value").alias("discharge"))
    )
    live = (
        frame.filter(~imported_rule)
        .unique(subset="timestamp", keep="last", maintain_order=True)
        .filter(~ceil_hours("timestamp", 1).is_in(imported["timestamp"].implode()))
        .select("timestamp", "value", pl.lit("").alias("station_code"))
    )
    means = hourly_truth(live, min_readings=MIN_READINGS_PER_HOUR)
    hourly = pl.concat(
        [
            imported,
            means.select(
                pl.col("valid_time_utc").alias("timestamp"),
                pl.col("truth").alias("discharge"),
            ),
        ]
    ).sort("timestamp")
    return hourly, [ensure_utc(t) for t in imported["timestamp"].to_list()]


def _daily_past_weather(
    reanalysis: pl.DataFrame | None,
    *,
    icon_days: pl.DataFrame,
    labels: list[UtcDatetime],
    weather: list[str],
) -> tuple[pl.DataFrame, int] | SubdailyInputFailure:
    """Reanalysis days; only a trailing run of at most 3 missing days comes
    from ICON (Track B `fill_recent_days`). Anything else is `past_weather`."""
    have = (
        pl.DataFrame(schema={"timestamp": _TS, **dict.fromkeys(weather, pl.Float64)})
        if reanalysis is None or not set(weather) <= set(reanalysis.columns)
        else reanalysis.select(
            pl.col("timestamp").cast(_TS),
            *(pl.col(w).cast(pl.Float64) for w in weather),
        ).filter(pl.all_horizontal(pl.col(w).is_finite() for w in weather))
    ).filter(pl.col("timestamp").is_in(labels))
    missing = _absent(have, labels)
    if missing != labels[len(labels) - len(missing) :]:
        return _fail(
            GroupMemberInputReason.INPUTS_UNAVAILABLE,
            "past_weather",
            f"daily reanalysis gap before the newest days: {missing[0]}",
        )
    if len(missing) > MAX_ICON_FILLED_DAYS:
        return _fail(
            GroupMemberInputReason.INPUTS_UNAVAILABLE,
            "past_weather",
            f"{len(missing)} newest days lack reanalysis (cap {MAX_ICON_FILLED_DAYS})",
        )
    fill = icon_days.filter(pl.col("timestamp").is_in(missing))
    if fill.height != len(missing):
        return _fail(
            GroupMemberInputReason.INPUTS_UNAVAILABLE,
            "past_weather",
            "stitched ICON series incomplete for the newest days",
        )
    frame = pl.concat([have, fill.select(have.columns).cast(have.schema)])
    return _dense(frame, labels, weather), len(missing)


def _future_frames(
    records: Sequence[WeatherForecastRecord],
    *,
    members: list[int],
    weather: list[str],
    day_d_prefix: pl.DataFrame,
    bins: list[UtcDatetime],
    days: list[UtcDatetime],
) -> tuple[pl.DataFrame, pl.DataFrame] | None:
    """Wide ``name_<k>`` frames (members in numeric order) for both branches,
    or None when any member lacks a step or a day. Each CET day D joins the
    stitched past hours of D (up to the issue) to the member's own hours."""
    rows = [
        (r.member_id, ensure_utc(r.valid_time), r.parameter, r.value)
        for r in records
        if r.valid_time > r.cycle_time
    ]
    long = pl.DataFrame(
        rows,
        schema={
            "member": pl.Int64,
            "timestamp": _TS,
            "parameter": pl.String,
            "value": pl.Float64,
        },
        orient="row",
    )
    wide = long.pivot(
        on="parameter",
        index=["member", "timestamp"],
        values="value",
        aggregate_function="last",
    )
    bin_frames: list[pl.DataFrame] = []
    day_frames: list[pl.DataFrame] = []
    for member in members:
        hours = wide.filter(pl.col("member") == member)
        if not set(weather) <= set(hours.columns):
            return None
        hours = hours.select("timestamp", *weather)
        three = complete_bucket_resample(
            end_to_start(hours),
            THREE_HOUR_GRID.step,
            phase=THREE_HOUR_GRID.phase,
            rule=_rule(ICON_3H_RULE, weather),
        ).filter(pl.col("timestamp").is_in(bins))
        daily = _cet_days(
            end_to_start(pl.concat([day_d_prefix, hours.cast(day_d_prefix.schema)])),
            weather,
        ).filter(pl.col("timestamp").is_in(days))
        if three.drop_nulls(weather).height != len(bins) or daily.height != len(days):
            return None
        suffix = {w: f"{w}_{member}" for w in weather}
        bin_frames.append(three.rename(suffix))
        day_frames.append(daily.rename(suffix))

    def wide_frame(frames: list[pl.DataFrame]) -> pl.DataFrame:
        joined = frames[0]
        for frame in frames[1:]:
            joined = joined.join(frame, on="timestamp", how="inner")
        ordered = [f"{w}_{m}" for w in weather for m in members]
        return joined.select("timestamp", *ordered).sort("timestamp")

    return wide_frame(bin_frames), wide_frame(day_frames)


def _static_frame(
    model: GroupForecastModel,
    station_id: StationId,
    station_store: StationStore,
    basin_store: BasinStore,
) -> pl.DataFrame | None:
    station = station_store.fetch_station(station_id)
    if station is None or station.basin_id is None:
        return None
    basin = basin_store.fetch_basin(station.basin_id)
    if basin is None or not basin.attributes:
        return None
    return pl.DataFrame(
        [
            resolve_shared_static_frame(
                basin.attributes, [model], station_code=station.code
            )
        ]
    )
