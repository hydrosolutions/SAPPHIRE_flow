from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, cast

import polars as pl

from sapphire_flow.services.training_data import (
    expected_past_buckets,
    floor_to_time_step,
    missing_buckets,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.domain import InputQualityFlag, aggregate_input_quality
from sapphire_flow.types.operational_weather_v2 import (
    FutureWeatherUseV2,
    PastWeatherUseV2,
    WeatherUseV2,
)
from sapphire_flow.types.weather_gap_v2 import WeatherGapFillV2

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from sapphire_flow.config.deployment import InputQualityConfig
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.forecast_evidence import StationSourceEvidence
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.time_grid import TimeGrid
    from sapphire_flow.types.weather_gap import WeatherGapFill
from sapphire_flow.types.enums import (
    InputQualityCategory,
    InputQualityLevel,
    NwpCycleSource,
    ObservationQcCoverage,
    QcStatus,
    WarmUpSource,
)

# Plan 272 D5 / Plan 316 T2: the statuses a MODEL-INPUT read accepts. An
# observation no QC rule could be selected for is still forecast on — it is
# the forecast's `input_quality` that carries the fact, not an exclusion.
# ⛔ Every other consumer (alerting, skill, training, hindcast, onboarding,
# calculated-station derivation, the forecast lab) keeps asking for
# QC_PASSED alone.
MODEL_INPUT_QC_STATUSES: frozenset[QcStatus] = frozenset(
    {QcStatus.QC_PASSED, QcStatus.QC_UNCHECKED}
)


def classify_observation_qc_coverage(
    observations: Iterable[Observation],
) -> ObservationQcCoverage:
    """The coverage fact, taken BEFORE the dataframe conversion drops it."""
    return (
        ObservationQcCoverage.CONTAINS_UNCHECKED
        if any(obs.qc_status is QcStatus.QC_UNCHECKED for obs in observations)
        else ObservationQcCoverage.ALL_CHECKED
    )


def assess_input_quality(
    *,
    observation_staleness_hours: float | None,
    observation_qc_coverage: ObservationQcCoverage,
    warm_up_source: WarmUpSource | None,
    warm_up_state_age_hours: float | None,
    nwp_cycle_source: NwpCycleSource,
    nwp_age_hours: float,
    obs_partial_hours: float,
    config: InputQualityConfig,
    warmup_partial_hours: float,
    warmup_degraded_hours: float,
) -> tuple[InputQualityLevel, tuple[InputQualityFlag, ...]]:
    if obs_partial_hours >= config.obs_degraded_hours:
        raise ValueError(
            f"obs_partial_hours ({obs_partial_hours}) must be less than "
            f"obs_degraded_hours ({config.obs_degraded_hours})"
        )
    if warmup_partial_hours >= warmup_degraded_hours:
        raise ValueError(
            f"warmup_partial_hours ({warmup_partial_hours}) must be less than "
            f"warmup_degraded_hours ({warmup_degraded_hours})"
        )

    flags: list[InputQualityFlag] = []

    # Plan 272 D5: unchecked observations reach forecasting, and say so. This
    # is INDEPENDENT of staleness below — a fresh reading no rule examined is
    # degraded provenance, not a stale one.
    if observation_qc_coverage is ObservationQcCoverage.CONTAINS_UNCHECKED:
        flags.append(
            InputQualityFlag(
                category=InputQualityCategory.OBSERVATION,
                level=InputQualityLevel.DEGRADED,
                detail=(
                    "Observations include readings no QC rule examined (qc_unchecked)"
                ),
            )
        )

    # Observation staleness
    if observation_staleness_hours is not None:
        if observation_staleness_hours >= config.obs_degraded_hours:
            flags.append(
                InputQualityFlag(
                    category=InputQualityCategory.OBSERVATION,
                    level=InputQualityLevel.DEGRADED,
                    detail=(
                        f"Observations {observation_staleness_hours:.1f}h stale "
                        f"(threshold: {config.obs_degraded_hours:.1f}h)"
                    ),
                )
            )
        elif observation_staleness_hours >= obs_partial_hours:
            flags.append(
                InputQualityFlag(
                    category=InputQualityCategory.OBSERVATION,
                    level=InputQualityLevel.PARTIAL,
                    detail=(
                        f"Observations {observation_staleness_hours:.1f}h stale "
                        f"(threshold: {obs_partial_hours:.1f}h)"
                    ),
                )
            )

    # NWP cycle age. Runoff-only mode has no NWP at all: emit a distinct
    # human-readable flag regardless of nwp_age_hours (which is meaningless
    # without a cycle) and short-circuit the age-based branches below.
    if nwp_cycle_source == NwpCycleSource.RUNOFF_ONLY:
        flags.append(
            InputQualityFlag(
                category=InputQualityCategory.NWP,
                level=InputQualityLevel.DEGRADED,
                detail="No NWP forcing: runoff-only mode (weather forecast disabled)",
            )
        )
    elif nwp_age_hours >= config.nwp_age_degraded_hours:
        fallback_note = (
            ", fallback cycle" if nwp_cycle_source == NwpCycleSource.FALLBACK else ""
        )
        flags.append(
            InputQualityFlag(
                category=InputQualityCategory.NWP,
                level=InputQualityLevel.DEGRADED,
                detail=(
                    f"NWP {nwp_age_hours:.1f}h stale{fallback_note} "
                    f"(threshold: {config.nwp_age_degraded_hours:.1f}h)"
                ),
            )
        )
    elif nwp_age_hours >= config.nwp_age_partial_hours:
        fallback_note = (
            ", fallback cycle" if nwp_cycle_source == NwpCycleSource.FALLBACK else ""
        )
        flags.append(
            InputQualityFlag(
                category=InputQualityCategory.NWP,
                level=InputQualityLevel.PARTIAL,
                detail=(
                    f"NWP {nwp_age_hours:.1f}h stale{fallback_note} "
                    f"(threshold: {config.nwp_age_partial_hours:.1f}h)"
                ),
            )
        )

    # Warm-up state
    if warm_up_source is not None and warm_up_source != WarmUpSource.FRESH:
        if warm_up_source == WarmUpSource.COLD_START:
            flags.append(
                InputQualityFlag(
                    category=InputQualityCategory.WARM_UP,
                    level=InputQualityLevel.DEGRADED,
                    detail="Cold start (no warm-up snapshot available)",
                )
            )
        elif warm_up_source == WarmUpSource.SNAPSHOT:
            if warm_up_state_age_hours is None:
                flags.append(
                    InputQualityFlag(
                        category=InputQualityCategory.WARM_UP,
                        level=InputQualityLevel.DEGRADED,
                        detail="Warm-up snapshot age unknown",
                    )
                )
            elif warm_up_state_age_hours >= warmup_degraded_hours:
                flags.append(
                    InputQualityFlag(
                        category=InputQualityCategory.WARM_UP,
                        level=InputQualityLevel.DEGRADED,
                        detail=(
                            f"Warm-up snapshot {warm_up_state_age_hours:.1f}h old "
                            f"(threshold: {warmup_degraded_hours:.1f}h)"
                        ),
                    )
                )
            elif warm_up_state_age_hours >= warmup_partial_hours:
                flags.append(
                    InputQualityFlag(
                        category=InputQualityCategory.WARM_UP,
                        level=InputQualityLevel.PARTIAL,
                        detail=(
                            f"Warm-up snapshot {warm_up_state_age_hours:.1f}h old "
                            f"(threshold: {warmup_partial_hours:.1f}h)"
                        ),
                    )
                )

    level = aggregate_input_quality(flags)
    return level, tuple(flags)


def assess_past_forcing_gaps(
    *,
    series: str,
    expected: Sequence[UtcDatetime],
    missing: Sequence[UtcDatetime],
    anchor: UtcDatetime,
    time_step: timedelta,
    recent_steps: int,
    grid: TimeGrid | None = None,
    category: InputQualityCategory = InputQualityCategory.FORCING,
) -> InputQualityFlag | None:
    """Label gaps in one past-forcing series. NEVER refuses.

    Plan 239 T1b, owner decision 2026-09-08: **where** the gap sits decides
    severity, not how many there are. Two missing days out of 210 long ago is
    not a problem; the same two at the END is, because the model leans on
    recent conditions. Either way the forecast is still produced — a refusal
    throws away information the forecast still carries.

    `recent_steps` is a FIXED count of most-recent buckets, one rule for every
    model. Scaling it with `lookback` was considered and rejected as harder to
    explain for no gain, and a per-model declaration would need an FI contract
    change first (no model declares this today).

    Returns ``None`` when nothing is missing. Refusing on values is not this
    function's job — that is `max_nan`'s, per the T0 specification.
    """
    if not missing:
        return None

    base = floor_to_time_step(anchor, time_step) if grid is None else grid.floor(anchor)
    # The recent window is the `recent_steps` complete buckets before `base`:
    # base - 1*step ... base - recent_steps*step. `base` itself is the bucket
    # in progress and is never in the expected past set (T0).
    cutoff = ensure_utc(base - recent_steps * time_step)
    recent = sorted(slot for slot in missing if slot >= cutoff)

    if recent:
        shown = ", ".join(str(slot) for slot in recent[:3])
        more = f" (+{len(recent) - 3} more)" if len(recent) > 3 else ""
        return InputQualityFlag(
            category=category,
            level=InputQualityLevel.DEGRADED,
            detail=(
                f"'{series}' missing {len(recent)} of the {recent_steps} most "
                f"recent steps: {shown}{more} "
                f"({len(missing)} of {len(expected)} missing overall)"
            ),
        )

    return InputQualityFlag(
        category=category,
        level=InputQualityLevel.PARTIAL,
        detail=(
            f"'{series}' missing {len(missing)} of {len(expected)} past steps, "
            f"none within the {recent_steps} most recent"
        ),
    )


def _unusable_buckets(
    df: pl.DataFrame, column: str, expected: Sequence[UtcDatetime]
) -> list[UtcDatetime]:
    """Which of `expected` have no usable value for `column`: the row is absent,
    or its value is null or non-finite (Plan 810). Unlike `missing_buckets`
    (membership only) this sees the explicit null rows that the daily station
    assembler keeps on the grid."""
    if not expected:
        return []
    if column not in df.columns or "timestamp" not in df.columns:
        return list(expected)
    usable = {
        ensure_utc(cast("datetime", ts))
        for ts in df.filter(
            pl.col(column).cast(pl.Float64, strict=False).is_finite().fill_null(False)
        )["timestamp"].to_list()
    }
    return [slot for slot in expected if slot not in usable]


def past_forcing_flags(
    *,
    past_dynamic: pl.DataFrame,
    features: Iterable[str],
    anchor: UtcDatetime,
    time_step: timedelta,
    lookback_steps: int,
    recent_steps: int,
    declared_lookbacks: Mapping[str, int] | None = None,
    filled: Sequence[WeatherGapFill | WeatherGapFillV2] = (),
    grid: TimeGrid | None = None,
    category: InputQualityCategory = InputQualityCategory.FORCING,
) -> list[InputQualityFlag]:
    """One flag per declared past series that has gaps (Plan 239 T1b).

    Plan 810: also labels past TARGET series (pass the target frame as
    ``past_dynamic`` and ``category=OBSERVATION``). For OBSERVATION a gap is a
    missing VALUE (absent row, null or non-finite), so the null rows the daily
    station assembler keeps on the grid are seen. The default FORCING category
    keeps the membership (absent-row) test exactly as before.

    Per-SERIES, not per-frame: the T0 specification is explicit that a model
    declaring unequal lookbacks (7-day target, 45-day precipitation, 14-day
    temperature) must be judged on each series' own window, never on a
    collapsed maximum.

    `lookback_steps` IS that collapsed maximum — input assembly fetches one
    frame wide enough for every declared variable. An earlier revision judged
    every series against it, which reported a 30-day-old temperature hole for a
    model that only reads 14 days of temperature (independent review,
    2026-09-09). `declared_lookbacks` carries each variable's own declaration
    from `ModelDataRequirements`; a series absent from it falls back to the
    maximum, which is the correct conservative default for a model that
    declares one window for everything.
    """
    if lookback_steps <= 0:
        return []
    declared = declared_lookbacks or {}
    find_gaps = (
        _unusable_buckets
        if category is InputQualityCategory.OBSERVATION
        else missing_buckets
    )
    # One `expected` set per DISTINCT window, not per series — a model with 20
    # features on one window should not rebuild the same bucket list 20 times.
    expected_by_window: dict[int, Sequence[UtcDatetime]] = {}
    flags: list[InputQualityFlag] = []
    for series in sorted(features):
        window = min(declared.get(series, lookback_steps), lookback_steps)
        if window <= 0:
            continue
        if window not in expected_by_window:
            expected_by_window[window] = expected_past_buckets(
                anchor, time_step, window, grid=grid
            )
        expected = expected_by_window[window]
        flag = assess_past_forcing_gaps(
            grid=grid,
            series=series,
            expected=expected,
            missing=[
                stamp
                for stamp in find_gaps(past_dynamic, series, expected)
                if (series, stamp)
                not in {
                    (
                        fill.parameter,
                        fill.start if isinstance(fill, WeatherGapFillV2) else fill.day,
                    )
                    for fill in filled
                }
            ],
            anchor=anchor,
            time_step=time_step,
            recent_steps=recent_steps,
            category=category,
        )
        if flag is not None:
            flags.append(flag)
    return flags


def selected_weather_quality_flags(
    source: StationSourceEvidence | None,
    *,
    issue_time: UtcDatetime | None = None,
) -> tuple[InputQualityFlag, ...]:
    from sapphire_flow.types.operational_weather import (
        FutureWeatherUse,
        PastWeatherUse,
        WeatherFreshness,
    )

    flags: list[InputQualityFlag] = []
    use = None if source is None else source.weather_use
    anchor = (
        issue_time
        if issue_time is not None
        else None
        if use is None
        else use.issue_time
    )
    if isinstance(use, WeatherUseV2) and isinstance(use.past, PastWeatherUseV2):
        anchor = use.past.requirement.end
    if anchor is not None:
        cutoff = (
            anchor
            if isinstance(use, WeatherUseV2)
            else anchor.replace(hour=0, minute=0, second=0, microsecond=0)
        ) - timedelta(days=5)
        recent = [
            fill
            for fill in source_weather_gap_fills(source)
            if cutoff
            < (fill.start if isinstance(fill, WeatherGapFillV2) else fill.day)
            < anchor
        ]
        if recent:
            shown = ", ".join(
                (
                    f"{fill.parameter} [{fill.start.isoformat()}, "
                    f"{fill.end.isoformat()}) "
                    f"({fill.method.value})"
                    if isinstance(fill, WeatherGapFillV2)
                    else f"{fill.parameter} {fill.day.date()} ({fill.method.value})"
                )
                for fill in recent[:5]
            )
            flags.append(
                InputQualityFlag(
                    category=InputQualityCategory.FORCING,
                    level=InputQualityLevel.DEGRADED,
                    detail=(
                        f"Missing weather data estimated in {len(recent)} "
                        f"recent daily inputs: {shown}"
                    ),
                )
            )
    if use is None:
        return tuple(flags)
    if (
        isinstance(use.past, (PastWeatherUse, PastWeatherUseV2))
        and use.past.freshness is WeatherFreshness.STALE
    ):
        from sapphire_flow.services.retained_operational_weather import past_sample_lead
        from sapphire_flow.types.operational_weather import OperationalWeatherSource

        samples = [
            sample
            for day in (
                use.past.days
                if isinstance(use.past, PastWeatherUse)
                else use.past.periods
            )
            for sample in day.samples
            if sample.source is OperationalWeatherSource.IFS
        ]
        provenance = ""
        supports = [(sample.source_run, past_sample_lead(sample)) for sample in samples]
        supports.extend(
            (
                row.cycle_time,
                row.valid_time
                + timedelta(
                    hours=3
                    if row.valid_time - row.cycle_time < timedelta(hours=144)
                    else 6
                )
                - row.cycle_time,
            )
            for fill in use.past.gap_fills
            for row in fill.donor_records
        )
        if supports:
            runs = [run for run, _lead in supports]
            lead = max(duration.total_seconds() / 3600 for _run, duration in supports)
            provenance = (
                f"; IFS runs {min(runs).isoformat()} to {max(runs).isoformat()}, "
                f"maximum original support lead {lead:g} hours"
            )
        flags.append(
            InputQualityFlag(
                category=InputQualityCategory.FORCING,
                level=InputQualityLevel.DEGRADED,
                detail=(
                    "Past operational weather STALE: "
                    "using retained operational weather; latest usable product "
                    f"retrieved {use.past.retrieved_at.isoformat()}"
                    f"{provenance}"
                ),
            )
        )
    if (
        isinstance(use.future, (FutureWeatherUse, FutureWeatherUseV2))
        and use.future.freshness is WeatherFreshness.STALE
    ):
        flags.append(
            InputQualityFlag(
                category=InputQualityCategory.NWP,
                level=InputQualityLevel.DEGRADED,
                detail=(
                    "Future operational weather STALE: retained complete support "
                    "after refresh failure"
                ),
            )
        )
    return tuple(flags)


def source_weather_gap_fills(
    source: StationSourceEvidence | None,
) -> tuple[WeatherGapFill | WeatherGapFillV2, ...]:
    from sapphire_flow.types.operational_weather import PastWeatherUse

    if source is None:
        return ()
    use = source.weather_use
    selected = (
        use.past.gap_fills
        if use is not None and isinstance(use.past, (PastWeatherUse, PastWeatherUseV2))
        else ()
    )
    return (*source.weather_gap_fills, *selected)
