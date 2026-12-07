from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Literal, cast
from uuid import UUID, uuid5

from sapphire_flow.types.skill_evaluation import (
    EvaluationInputPurpose,
    EvaluationReference,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sapphire_flow.types.provisional_hindcast import ProvisionalReference

import numpy as np
import polars as pl
import structlog

from sapphire_flow.exceptions import ConfigurationError, SkillGenerationIncompleteError
from sapphire_flow.services.hindcast_verification import (
    declared_observation_fetch_bounds,
    declared_observation_lookup,
    evaluation_context,
    verification_sources,
)
from sapphire_flow.services.skill.diagrams import (
    compute_rank_histogram,
    compute_reliability_from_probabilities,
    compute_roc_from_probabilities,
)
from sapphire_flow.services.skill.metrics import (
    compute_brier_from_probabilities,
    compute_bss_from_probabilities,
    compute_contingency_from_probabilities,
    compute_crps,
    compute_kge,
    compute_mae,
    compute_nse,
    compute_pbias,
    compute_peak_timing_error,
    compute_sharpness,
)
from sapphire_flow.services.skill.quantiles import QUANTILE_SCORE, QuantileSample
from sapphire_flow.services.skill.rated_thresholds import (
    PairedSkillSample,
    paired_rated_probabilities,
    prepare_ratings,
)
from sapphire_flow.services.skill.thresholds import paired_threshold_probabilities
from sapphire_flow.services.training_data import (
    aggregation_method_for,
    resample_to_time_step,
)
from sapphire_flow.store.skill_period_codec import evaluation_context_content
from sapphire_flow.store.threshold_skill_codec import encode_threshold_context
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import EnsembleRepresentation, FlowRegime, SkillFreshness
from sapphire_flow.types.rated_threshold_skill import RatedThresholdDiagnostic
from sapphire_flow.types.rating_reference import canonical_content, content_digest
from sapphire_flow.types.skill_evaluation import ReferenceSupport, SkillEvaluation

if TYPE_CHECKING:
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.domain import SeasonDefinition, StationThreshold
    from sapphire_flow.types.enums import ForcingType, SkillSource
    from sapphire_flow.types.forecast import HindcastForecast
    from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
    from sapphire_flow.types.hindcast_inputs import (
        HistoricalAvailabilityPolicy,
        HistoricalSourcePeriod,
    )
    from sapphire_flow.types.ids import ArtifactId, ModelId, StationId
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.rated_threshold_skill import (
        RatedThresholdManifest,
        RatedThresholdSkillContext,
    )
    from sapphire_flow.types.skill import FlowRegimeConfig, SkillDiagram, SkillScore
    from sapphire_flow.types.threshold_skill import ThresholdSkillContext

log = structlog.get_logger(__name__)

# Plan 228 review fixer round (blocker): the natural key on `skill_scores`/
# `skill_diagrams` includes `computation_version` (`uq_skill_scores_natural_key`,
# `db/metadata.py`), and `store_skill_scores`/`store_skill_diagrams` insert with
# `ON CONFLICT DO NOTHING`. `mark_stale` (`skill_store.py`) only flips
# `freshness`, it never changes `computation_version` — so recomputing at the
# SAME version collides with the now-stale row's still-live natural key and
# the corrected row is silently dropped, never inserted. Bumping the version
# here gives every post-Plan-228 recompute a natural key the old (stale) rows
# never occupy, so the insert succeeds AND `fetch_latest_scores`'s
# `max(computation_version)` picks the new rows up automatically.
_COMPUTATION_VERSION = 4
_DECLARED_COMPUTATION_VERSION = 5
_DEFAULT_DECISION_PROBABILITY = 0.5


ForecastSample = np.ndarray | QuantileSample
HindcastCohortKey = tuple[
    timedelta,
    int | None,
    "ForecastPeriodDefinition | None",
    "HistoricalAvailabilityPolicy | None",
    "tuple[HistoricalSourcePeriod, ...]",
]


def forecast_sample_at(
    hindcast: HindcastForecast, valid_time: object
) -> ForecastSample:
    df = hindcast.ensemble.values
    if hindcast.ensemble.representation == EnsembleRepresentation.MEMBERS:
        filtered = df.filter(df["valid_time"] == valid_time)
        return filtered["value"].to_numpy()
    filtered = df.filter(df["valid_time"] == valid_time).sort("quantile")
    return QuantileSample(
        probabilities=tuple(filtered["quantile"].to_list()),
        values=tuple(filtered["value"].to_list()),
    )


def _valid_time_phase_us(hc: HindcastForecast, time_step: timedelta) -> int | None:
    """The offset (microseconds) of ``hc``'s ``valid_time``s from the nearest
    UTC-calendar ``time_step`` boundary at or before them — ``None`` when the
    ensemble carries no ``valid_time`` at all (empty). Used to detect a
    forecast whose cadence disagrees with the calendar grid every assembly
    path now aggregates onto (Plan 228 D4).

    Plan 228 per-run scope (major): a previous version of this function
    classified the WHOLE ensemble's phase from ``vts[0]`` alone — a
    multi-step hindcast whose own ``valid_time``s mix phases (e.g. daily
    steps at both midnight and 06:00, a differently-configured lead sitting
    inside one hindcast) was silently misclassified by whichever phase
    happened to be first, passed homogeneity validation, and then had the
    off-phase leads silently drop out of ``_resample_observations_to_
    forecast_step``'s exact-key lookup (they never fall on a calendar
    boundary, so they never match a bucket). Every distinct ``valid_time``
    is now checked; an internally inconsistent ensemble raises loudly
    instead of quietly losing leads.
    """
    vts = hc.ensemble.values["valid_time"].to_list()
    if not vts:
        return None
    step_us = int(time_step.total_seconds() * 1_000_000)
    if step_us <= 0:
        return None
    phases = {int(vt.timestamp() * 1_000_000) % step_us for vt in vts}
    if len(phases) > 1:
        raise ConfigurationError(
            f"hindcast {hc.id} has internally mixed valid_time phase within "
            f"time_step {time_step}: offsets {sorted(phases)} µs — a single "
            "ensemble's valid_times must share one UTC-calendar-grid phase "
            "(Plan 228 D4)."
        )
    return next(iter(phases))


def validate_homogeneous_time_step_and_phase(
    hindcasts: list[HindcastForecast],
) -> tuple[timedelta, int | None]:
    """The ONE ``(time_step, phase)`` a skill computation covers (Plan 228
    D2, ALSO FIX #3), as ``(time_step, phase_offset_us)``.

    Every model sets ``ForecastEnsemble.time_step`` directly from its OWN
    declared ``time_step`` at construction (e.g.
    ``models/linear_regression_daily.py``) — it is a mandatory field, never
    inferred — and migration 0050 persists it losslessly through the DB
    round-trip specifically so callers read it back here.

    A previous version of this function silently coerced a MIXED set of
    ``hindcasts`` to ``min(time_step)`` plus the first forecast's phase —
    corrupting a cross-model or cross-cycle comparison with no signal that
    anything was wrong. This raises instead: a single skill computation must
    cover one ``(time_step, phase)``; partition callers upstream (by model,
    by cycle) before calling. ``hindcasts`` is guaranteed non-empty by the
    caller's early ``if not hindcasts: return [], []``. Also raises (via
    ``_valid_time_phase_us``) when a SINGLE hindcast's own ``valid_time``s
    internally mix phase.

    The returned phase is persisted (``SkillScore``/``SkillDiagram``'s
    ``time_step_seconds``/``phase_offset_seconds``, migration 0052) so two
    genuinely distinct cohorts sharing every other natural-key column never
    collide under ``ON CONFLICT DO NOTHING`` (Plan 228 per-run scope,
    blocker).
    """
    time_steps = {hc.ensemble.time_step for hc in hindcasts}
    if len(time_steps) > 1:
        raise ConfigurationError(
            "skill computation received hindcasts with mixed time_step "
            f"{sorted(str(s) for s in time_steps)} — partition by time_step "
            "before computing skill (Plan 228 D4)."
        )
    time_step = next(iter(time_steps))

    phases = {
        phase
        for hc in hindcasts
        if (phase := _valid_time_phase_us(hc, time_step)) is not None
    }
    if len(phases) > 1:
        raise ConfigurationError(
            f"skill computation received hindcasts with mixed valid_time "
            f"phase within time_step {time_step} — partition by "
            "(time_step, phase) before computing skill (Plan 228 D4)."
        )
    evaluation_context(hindcasts)
    return time_step, (next(iter(phases)) if phases else None)


def partition_by_time_step_and_phase(
    hindcasts: list[HindcastForecast],
) -> tuple[dict[HindcastCohortKey, list[HindcastForecast]], int]:
    """Split ``hindcasts`` into the homogeneous ``(time_step, phase)``
    cohorts ``validate_homogeneous_time_step_and_phase`` requires (Plan 228
    review fixer round, major).

    ``compute_skills_task``/``compute_combined_skills_task`` fetch a
    station/model's ENTIRE unpartitioned hindcast history (no
    ``hindcast_run_id`` filter, a 1970-2100 window) and used to hand it
    straight to ``observation_fetch_bounds``/``compute_skill_for_station``,
    both of which now hard-raise (Plan 228 D4) on any mixed ``time_step`` or
    ``valid_time`` phase within that history. A single differently
    configured hindcast run — a retraining, a future per-cycle anchoring
    change — would then turn into a permanent, uncaught outage for that
    station/model's skill scoring, since every subsequent run refetches the
    same mixed history and raises again. Callers partition upstream with
    this function instead and compute skill once per cohort, so a mismatch
    degrades to "fewer cohorts scored this run" rather than "none, forever".

    Plan 228 per-run scope (major, alongside the ``_valid_time_phase_us``
    fix): a hindcast whose OWN ``valid_time``s internally mix phase now
    makes ``_valid_time_phase_us`` raise rather than silently classify by
    ``vts[0]``. The same graceful-degradation principle applies here — one
    malformed hindcast is excluded and logged, not allowed to take down
    partitioning (and therefore scoring) for every other hindcast in the
    same fetch.

    Plan 235 per-run scope (blocker #1): the second element of the
    returned tuple is the count of hindcasts REJECTED here (internally
    mixed-phase, per ``_valid_time_phase_us``) — every caller's own
    completeness gate must fold this into its "did I score everything I
    fetched" check. Before this, a rejected hindcast simply vanished:
    ``cohorts_missing`` in ``flows.compute_skills`` only counted cohorts
    that survived partitioning and came back empty, so a run that silently
    dropped a malformed INPUT (never even reaching a cohort) still reported
    ``cohorts_complete`` and published a generation that was a valid
    SUBSET, not the whole thing.
    """
    groups: dict[HindcastCohortKey, list[HindcastForecast]] = defaultdict(list)
    rejected = 0
    for hc in hindcasts:
        time_step = hc.ensemble.time_step
        try:
            phase = _valid_time_phase_us(hc, time_step)
        except ConfigurationError:
            log.warning(
                "skill.partition.internally_mixed_phase_hindcast_skipped",
                hindcast_id=str(hc.id),
                station_id=str(hc.station_id),
                model_id=str(hc.model_id),
            )
            rejected += 1
            continue
        groups[
            (
                time_step,
                phase,
                hc.ensemble.period_definition,
                hc.input_availability_policy,
                tuple(
                    sorted(
                        hc.source_periods,
                        key=lambda item: (
                            str(item.station_id),
                            item.source,
                            item.parameter,
                        ),
                    )
                ),
            )
        ].append(hc)
    return dict(groups), rejected


def observation_fetch_bounds(
    hindcasts: list[HindcastForecast],
    *,
    reference_displacement: timedelta = timedelta(0),
    source_periods: tuple[HistoricalSourcePeriod, ...] = (),
) -> tuple[UtcDatetime, UtcDatetime]:
    """The ``[start, end)`` window of observations a skill computation needs
    (Plan 228 ALSO FIX #2), derived from the ensemble's own ``valid_time``s
    and ``time_step`` — never from ``hindcast_step`` (the ISSUE time): a
    forecast's skill-relevant observation is at ``valid_time``, which for a
    multi-step horizon extends well past its own ``hindcast_step``, and for
    a SINGLE hindcast ``min(hindcast_step) == max(hindcast_step)`` collapses
    to an empty range that fetches nothing at all.
    """
    time_step, _phase = validate_homogeneous_time_step_and_phase(hindcasts)
    context = evaluation_context(hindcasts, reference_displacement, source_periods)
    if context is not None:
        return declared_observation_fetch_bounds(
            hindcasts, context, verification_sources(hindcasts, source_periods)
        )
    all_valid_times = [
        vt for hc in hindcasts for vt in hc.ensemble.values["valid_time"].to_list()
    ]
    if not all_valid_times:
        raise ValueError("observation_fetch_bounds: hindcasts carry no valid_time")
    start = ensure_utc(min(all_valid_times))
    end = ensure_utc(max(all_valid_times) + time_step)
    return start, end


def _resample_observations_to_forecast_step(
    observations: list[Observation],
    parameter: str,
    time_step: timedelta,
    now: UtcDatetime,
) -> dict[object, float]:
    """Aggregate raw observations to ``time_step`` (Plan 228 P2/D2), keyed by
    the resulting bucket ``timestamp`` for an exact-key lookup against a
    forecast's ``valid_time``. This uses the fallback-only
    ``aggregation_method_for`` (a single-parameter join has no
    ``ModelDataRequirements`` in scope here) — unlike
    ``_assemble_hindcast_inputs``/the operational assemblers, which now call
    ``resolved_aggregation_methods(reqs)`` and let a model's FI-declared
    per-variable aggregation override the v0 name-keyed fallback
    (`docs/touchpoint-maps.md`). A model that legally declares a non-default
    aggregation for its target parameter is therefore scored against a mean
    even if it trains against, say, a max — a narrower gap than P2 (still a
    quantity mismatch, not a resampling omission) and out of this plan's
    scope (assigned to Plan 234).

    A daily-mean forecast compared against a single instantaneous reading is
    a pure quantity mismatch present in every skill score regardless of
    forecast quality (measured: median 6.4%, p95 48.6% error).

    Buckets are UTC-calendar-aligned (Plan 228 D4) — never phase-aligned to
    the forecast's own ``valid_time``. A forecast whose ``valid_time`` does
    not itself fall on a calendar boundary (a non-midnight daily cycle) will
    not exact-match any key here; that mismatch is Plan 226's to fix
    (anchoring ``valid_time`` to the calendar), not something this function
    papers over by shifting the grid to meet it.

    Review fixer round (major): a bucket is only trusted once its END has
    actually elapsed as of ``now``. Fetching observations through
    ``valid_time + time_step`` (``observation_fetch_bounds``) does not
    guarantee those future-relative-to-now rows exist — a still-forming
    bucket (e.g. today's daily mean, built from whatever hours have
    happened to land so far) would otherwise silently exact-match a
    forecast's ``valid_time`` and score a partial mean as a complete one.
    """
    valued = [(o.timestamp, o.value) for o in observations if o.value is not None]
    if not valued:
        return {}
    df = pl.DataFrame(
        {
            "timestamp": [t for t, _ in valued],
            parameter: [v for _, v in valued],
        }
    )
    resampled = resample_to_time_step(
        df,
        time_step,
        aggregation_methods={parameter: aggregation_method_for(parameter)},
    )
    return {
        ts: v
        for ts, v in zip(
            resampled["timestamp"].to_list(),
            resampled[parameter].to_list(),
            strict=True,
        )
        if ensure_utc(ts) + time_step <= now
    }


def _classify_flow_regime(
    obs_value: float,
    config: FlowRegimeConfig,
) -> FlowRegime:
    if obs_value > config.p90:
        return FlowRegime.FLOOD
    if obs_value > config.p50:
        return FlowRegime.HIGH
    return FlowRegime.LOW


def _find_season(timestamp: UtcDatetime, seasons: list[SeasonDefinition]) -> str | None:
    month = timestamp.month
    for s in seasons:
        if month in s.months:
            return s.name
    return None


StratumKey = tuple[int, str | None, FlowRegime | None]


def _build_strata(
    hindcasts: list[HindcastForecast],
    obs_lookup: dict[object, float],
    seasons: list[SeasonDefinition],
    flow_regime_config: FlowRegimeConfig | None,
) -> dict[StratumKey, list[PairedSkillSample]]:
    # Returns: stratum_key -> (list of ensemble_1d arrays, list of observed values)
    # Stratum key: (lead_time_hours, season_name | None, flow_regime | None)
    # None season = "all seasons" aggregate; None flow_regime = "all regimes" aggregate

    # raw_pairs[lead_time_hours] = list of (ensemble_1d, obs_value, hindcast_step)
    raw_pairs: dict[int, list[tuple[PairedSkillSample, object]]] = defaultdict(list)

    grids: set[tuple[float, ...] | None] = set()
    for hc in hindcasts:
        df = hc.ensemble.values
        valid_times = df["valid_time"].unique().sort()
        for vt in valid_times:
            if vt not in obs_lookup:
                continue
            obs_val = obs_lookup[vt]
            members = forecast_sample_at(hc, vt)
            if isinstance(members, QuantileSample):
                grids.add(members.probabilities)
            else:
                if len(members) == 0:
                    continue
                grids.add(None)
            if len(grids) > 1:
                raise ConfigurationError(
                    "skill computation requires one representation and quantile grid"
                )
            dt_diff = (vt - hc.hindcast_step).total_seconds()
            if hc.ensemble.period_definition is not None and dt_diff % 3600:
                raise ConfigurationError(
                    "declared-period skill requires whole-hour elapsed leads"
                )
            lead_hours = int(round(dt_diff / 3600))
            raw_pairs[lead_hours].append(
                (
                    PairedSkillSample(
                        prediction=members, observed=obs_val, valid_time=ensure_utc(vt)
                    ),
                    hc.hindcast_step,
                )
            )

    strata: dict[StratumKey, list[PairedSkillSample]] = defaultdict(list)

    for lead_hours, pairs in raw_pairs.items():
        for sample, hindcast_step in pairs:
            season = _find_season(hindcast_step, seasons)  # type: ignore[arg-type]
            regime = (
                _classify_flow_regime(sample.observed, flow_regime_config)
                if flow_regime_config is not None
                else None
            )

            # All-season + all-regime aggregate
            strata[(lead_hours, None, None)].append(sample)

            # Season-specific + all-regime
            if season is not None:
                strata[(lead_hours, season, None)].append(sample)

            # All-season + regime-specific
            if regime is not None:
                strata[(lead_hours, None, regime)].append(sample)

            # Season-specific + regime-specific
            if season is not None and regime is not None:
                strata[(lead_hours, season, regime)].append(sample)

    return strata


def _compute_scores(
    station_id: StationId,
    model_id: ModelId,
    artifact_id: ArtifactId | None,
    parameter: str,
    lead_hours: int,
    season: str | None,
    regime: FlowRegime | None,
    ensemble_list: list[ForecastSample],
    obs_list: list[float],
    thresholds: list[StationThreshold],
    units: str,
    skill_source: SkillSource,
    forcing_type: ForcingType | None,
    flow_regime_config_id: UUID | None,
    eval_start: UtcDatetime,
    eval_end: UtcDatetime,
    clock: Callable[[], UtcDatetime],
    uuid_factory: Callable[[], UUID],
    time_step_seconds: int,
    phase_offset_seconds: int | None,
    generation_id: UUID | None,
) -> list[SkillScore]:
    from sapphire_flow.types.skill import SkillScore

    obs_arr = np.array(obs_list, dtype=float)
    sample_size = len(obs_arr)
    now = clock()

    scores: list[SkillScore] = []

    def _add(
        metric: str, value: float, context: ThresholdSkillContext | None = None
    ) -> None:
        scores.append(
            SkillScore(
                id=uuid_factory(),
                station_id=station_id,
                model_id=model_id,
                parameter=parameter,
                model_artifact_id=artifact_id,
                skill_source=skill_source,
                forcing_type=forcing_type,
                computation_version=_COMPUTATION_VERSION,
                computed_at=now,
                lead_time_hours=lead_hours,
                season=season,
                flow_regime=regime,
                flow_regime_config_id=flow_regime_config_id,
                metric=metric,
                score=value,
                sample_size=sample_size if context is None else context.scored_count,
                threshold_context=context,
                freshness=SkillFreshness.CURRENT,
                eval_period_start=eval_start,
                eval_period_end=eval_end,
                created_at=now,
                time_step_seconds=time_step_seconds,
                phase_offset_seconds=phase_offset_seconds,
                generation_id=generation_id,
            )
        )

    quantile_samples = [m for m in ensemble_list if isinstance(m, QuantileSample)]
    member_samples = [m for m in ensemble_list if isinstance(m, np.ndarray)]
    if quantile_samples:
        _add(
            QUANTILE_SCORE,
            float(
                np.mean(
                    [
                        m.score(o)
                        for m, o in zip(quantile_samples, obs_list, strict=True)
                    ]
                )
            ),
        )
    else:
        _add(
            "crps",
            float(
                np.mean(
                    [
                        compute_crps(m, o)
                        for m, o in zip(member_samples, obs_list, strict=True)
                    ]
                )
            ),
        )

    # Deterministic metrics using ensemble median
    medians = np.array(
        [
            m.at(0.5) if isinstance(m, QuantileSample) else float(np.median(m))
            for m in ensemble_list
        ]
    )
    _add("nse", compute_nse(medians, obs_arr))
    _add("kge", compute_kge(medians, obs_arr))
    _add("pbias", compute_pbias(medians, obs_arr))
    _add("mae", compute_mae(medians, obs_arr))

    # Sharpness (requires 2D array — pad/align members by stacking)
    if sample_size > 0:
        if quantile_samples:
            _add(
                "sharpness_p10_p90",
                float(np.mean([m.at(0.9) - m.at(0.1) for m in quantile_samples])),
            )
            _add(
                "sharpness_p25_p75",
                float(np.mean([m.at(0.75) - m.at(0.25) for m in quantile_samples])),
            )
        else:
            min_n = min(len(m) for m in member_samples)
            ens_2d = np.stack([m[:min_n] for m in member_samples])
            sharp_p10_p90, sharp_p25_p75, ens_range = compute_sharpness(ens_2d)
            _add("sharpness_p10_p90", sharp_p10_p90)
            _add("sharpness_p25_p75", sharp_p25_p75)
            _add("ensemble_range", ens_range)

        # Peak timing error
        peak_threshold = float(np.percentile(obs_arr, 90))
        pta = compute_peak_timing_error(medians, obs_arr, peak_threshold)
        if pta is not None:
            _add("peak_timing_error", pta)

        for thr in thresholds:
            probabilities, events, context = paired_threshold_probabilities(
                ensemble_list, obs_list, thr, units
            )
            _add(
                f"brier_danger_{thr.danger_level}",
                compute_brier_from_probabilities(probabilities, events),
                context,
            )
            _add(
                f"bss_danger_{thr.danger_level}",
                compute_bss_from_probabilities(probabilities, events),
                context,
            )
            pod, far, csi = compute_contingency_from_probabilities(
                probabilities, events, _DEFAULT_DECISION_PROBABILITY
            )
            _add(f"pod_danger_{thr.danger_level}", pod, context)
            _add(f"far_danger_{thr.danger_level}", far, context)
            _add(f"csi_danger_{thr.danger_level}", csi, context)

    return scores


def _compute_diagrams(
    station_id: StationId,
    model_id: ModelId,
    artifact_id: ArtifactId | None,
    parameter: str,
    lead_hours: int,
    season: str | None,
    regime: FlowRegime | None,
    ensemble_list: list[ForecastSample],
    obs_list: list[float],
    thresholds: list[StationThreshold],
    units: str,
    skill_source: SkillSource,
    flow_regime_config_id: UUID | None,
    eval_start: UtcDatetime,
    eval_end: UtcDatetime,
    clock: Callable[[], UtcDatetime],
    uuid_factory: Callable[[], UUID],
    time_step_seconds: int,
    phase_offset_seconds: int | None,
    generation_id: UUID | None,
) -> list[SkillDiagram]:
    from sapphire_flow.types.skill import SkillDiagram

    if not ensemble_list:
        return []
    member_samples = [m for m in ensemble_list if isinstance(m, np.ndarray)]

    obs_arr = np.array(obs_list, dtype=float)
    now = clock()

    diagrams: list[SkillDiagram] = []

    def _add(
        diagram_type: str,
        data: dict[str, object],
        threshold_level: str | None = None,
        context: ThresholdSkillContext | None = None,
    ) -> None:
        diagrams.append(
            SkillDiagram(
                id=uuid_factory(),
                station_id=station_id,
                model_id=model_id,
                parameter=parameter,
                model_artifact_id=artifact_id,
                skill_source=skill_source,
                computation_version=_COMPUTATION_VERSION,
                lead_time_hours=lead_hours,
                season=season,
                flow_regime=regime,
                flow_regime_config_id=flow_regime_config_id,
                threshold_context=context,
                diagram_type=diagram_type,  # type: ignore[arg-type]
                threshold_level=threshold_level,
                data=data,
                eval_period_start=eval_start,
                eval_period_end=eval_end,
                created_at=now,
                time_step_seconds=time_step_seconds,
                phase_offset_seconds=phase_offset_seconds,
                generation_id=generation_id,
            )
        )

    if member_samples:
        min_n = min(len(m) for m in member_samples)
        ens_2d = np.stack([m[:min_n] for m in member_samples])
        _add("rank_histogram", compute_rank_histogram(ens_2d, obs_arr))

    for thr in thresholds:
        probabilities, events, context = paired_threshold_probabilities(
            ensemble_list, obs_list, thr, units
        )
        if not context.scored_count:
            continue
        _add(
            "reliability",
            compute_reliability_from_probabilities(probabilities, events),
            threshold_level=thr.danger_level,
            context=context,
        )
        _add(
            "roc",
            compute_roc_from_probabilities(probabilities, events),
            threshold_level=thr.danger_level,
            context=context,
        )

    return diagrams


def _rated_outputs(
    template: SkillScore,
    probabilities: np.ndarray,
    events: np.ndarray,
    context: RatedThresholdSkillContext,
    uuid_factory: Callable[[], UUID],
) -> tuple[list[SkillScore], list[SkillDiagram]]:
    from sapphire_flow.types.skill import SkillDiagram

    log.info(
        "skill.rated_threshold_coverage",
        station_id=str(template.station_id),
        model_id=str(template.model_id),
        lead_time_hours=template.lead_time_hours,
        season=template.season,
        threshold_context=encode_threshold_context(context),
    )
    if not context.scored_count:
        return [], []
    pod, far, csi = compute_contingency_from_probabilities(probabilities, events, 0.5)
    metrics = {
        "brier": compute_brier_from_probabilities(probabilities, events),
        "bss": compute_bss_from_probabilities(probabilities, events),
        "pod": pod,
        "far": far,
        "csi": csi,
    }
    scores = [
        replace(
            template,
            id=uuid_factory(),
            metric=f"{name}_stage_equivalent_{context.danger_level}",
            score=float(value),
            sample_size=context.scored_count,
            threshold_context=context,
        )
        for name, value in metrics.items()
        if np.isfinite(value)
    ]
    diagrams = [
        SkillDiagram(
            id=uuid_factory(),
            station_id=template.station_id,
            model_id=template.model_id,
            parameter=template.parameter,
            model_artifact_id=template.model_artifact_id,
            skill_source=template.skill_source,
            computation_version=template.computation_version,
            lead_time_hours=template.lead_time_hours,
            season=template.season,
            flow_regime=template.flow_regime,
            flow_regime_config_id=template.flow_regime_config_id,
            diagram_type=cast("Literal['reliability', 'roc']", kind),
            threshold_level=f"stage_equivalent:{context.danger_level}",
            threshold_context=context,
            data=data,
            eval_period_start=template.eval_period_start,
            eval_period_end=template.eval_period_end,
            created_at=template.created_at,
            time_step_seconds=template.time_step_seconds,
            phase_offset_seconds=template.phase_offset_seconds,
            generation_id=template.generation_id,
            evaluation_context=template.evaluation_context,
        )
        for kind, data in (
            (
                "reliability",
                compute_reliability_from_probabilities(probabilities, events),
            ),
            ("roc", compute_roc_from_probabilities(probabilities, events)),
        )
    ]
    return scores, diagrams


def compute_skill_for_station(
    station_id: StationId,
    model_id: ModelId,
    artifact_id: ArtifactId | None,
    hindcasts: list[HindcastForecast],
    observations: list[Observation],
    thresholds: list[StationThreshold],
    flow_regime_config: FlowRegimeConfig | None,
    seasons: list[SeasonDefinition],
    skill_source: SkillSource,
    forcing_type: ForcingType | None,
    clock: Callable[[], UtcDatetime],
    uuid_factory: Callable[[], UUID],
    *,
    parameter: str,
    generation_id: UUID | None = None,
    reference_displacement: timedelta = timedelta(0),
    source_periods: tuple[HistoricalSourcePeriod, ...] = (),
    rated_thresholds: RatedThresholdManifest | None = None,
    rated_diagnostics: list[RatedThresholdDiagnostic] | None = None,
    evaluation: SkillEvaluation | None = None,
    provisional_reference: ProvisionalReference | None = None,
) -> tuple[list[SkillScore], list[SkillDiagram]]:
    if evaluation is not None and evaluation.event_scope_sha256 is not None:
        raise ConfigurationError(
            "ordinary scoring cannot write a threshold event scope"
        )
    if not hindcasts:
        # Plan 228 fixer round (major): distinguish "nothing to score
        # because there is no hindcast history yet" from every other
        # zero-rows-stored outcome below — a silent `return [], []` here
        # looked identical to a clean, fully-scored run.
        log.warning(
            "skill.compute_skill_for_station.no_hindcasts",
            station_id=str(station_id),
            model_id=str(model_id),
            parameter=parameter,
        )
        return [], []

    if not observations and provisional_reference is None:
        # Plan 228 fixer round (major): distinguish "the observation fetch
        # returned zero rows" (this branch) from "observations exist but no
        # resampled bucket has elapsed yet" (`no_elapsed_observation_buckets`
        # below) — both silently stored nothing before this split, and only
        # one of them means "check the observation store/QC pipeline".
        log.warning(
            "skill.compute_skill_for_station.no_observations_fetched",
            station_id=str(station_id),
            model_id=str(model_id),
            parameter=parameter,
            hindcast_count=len(hindcasts),
        )
        return [], []

    if evaluation is None and (
        provisional_reference is not None
        or any(
            hc.input_purpose is EvaluationInputPurpose.PROVISIONAL for hc in hindcasts
        )
    ):
        raise ConfigurationError("provisional scoring requires an explicit evaluation")
    context = evaluation_context(hindcasts, reference_displacement, source_periods)
    if evaluation is not None:
        if context is None or generation_id is None:
            raise ConfigurationError(
                "bounded evaluations require declared periods and generations"
            )
        if any(hc.input_purpose is not evaluation.input_purpose for hc in hindcasts):
            raise ConfigurationError("evaluation input purpose differs from hindcasts")
        if evaluation.input_purpose is EvaluationInputPurpose.PROVISIONAL and any(
            hc.provisional_evidence is None
            or hc.provisional_evidence.knowledge is not evaluation.knowledge
            or hc.provisional_evidence.source_availability
            is not evaluation.source_availability
            or hc.input_availability_policy is not evaluation.source_availability
            for hc in hindcasts
        ):
            raise ConfigurationError(
                "evaluation knowledge differs from provisional evidence"
            )
        if (evaluation.reference is EvaluationReference.PROVISIONAL) != (
            provisional_reference is not None
        ):
            raise ConfigurationError(
                "provisional reference requires native retained evidence"
            )
        if rated_thresholds is not None and evaluation.provisional:
            raise ConfigurationError(
                "rated thresholds require an ordinary historical evaluation"
            )
        reference_parameter = (
            "water_level"
            if evaluation.reference is EvaluationReference.WATER_LEVEL
            else "discharge"
        )
        if parameter != reference_parameter:
            raise ConfigurationError(
                "evaluation reference parameter differs from forecasts"
            )
        if (
            evaluation.input_purpose is EvaluationInputPurpose.ORDINARY
            and evaluation.knowledge.value != context.input_availability_policy.value
        ):
            expected = (
                "recorded_only"
                if evaluation.knowledge.value == "strict_as_of"
                else evaluation.knowledge.value
            )
            if expected != context.input_availability_policy.value:
                raise ConfigurationError(
                    "evaluation knowledge differs from hindcast availability"
                )
        if (
            evaluation.support is ReferenceSupport.NATIVE_AGGREGATE
            and reference_displacement
        ):
            raise ConfigurationError(
                "native aggregate references require exact support"
            )
        context = replace(context, evaluation=evaluation)

    mismatched = [hc for hc in hindcasts if hc.ensemble.parameter != parameter]
    if mismatched:
        raise ValueError(
            f"compute_skill_for_station received hindcasts with parameters "
            f"other than '{parameter}': "
            f"{sorted({hc.ensemble.parameter for hc in mismatched})}"
        )

    if any(t.station_id != station_id for t in thresholds):
        raise ValueError("skill thresholds belong to another station")
    thresholds = [t for t in thresholds if t.parameter == parameter]
    if len({t.danger_level for t in thresholds}) != len(thresholds):
        raise ValueError("ambiguous threshold sources for the same danger level")
    units = "m3/s" if parameter == "discharge" else "m"
    allowed_units = {"m3/s", "m³/s"} if parameter == "discharge" else {"m"}
    if thresholds and any(hc.ensemble.units not in allowed_units for hc in hindcasts):
        raise ValueError("threshold skill requires canonical forecast units")

    # Plan 228 P2/D2: the forecast is a step-mean; the observation must be
    # aggregated to the SAME step before comparison, never joined against a
    # raw instantaneous reading. `hindcasts` is non-empty here (guarded
    # above), so `validate_homogeneous_time_step_and_phase` always resolves a
    # real value — it reads `hc.ensemble.time_step`, a mandatory field every
    # model sets — and raises rather than silently mixing (ALSO FIX #3).
    time_step, phase_us = validate_homogeneous_time_step_and_phase(hindcasts)
    time_step_seconds = int(time_step.total_seconds())
    # Plan 228 per-run scope (blocker): persisted so two distinct
    # (time_step, phase) cohorts never collide in the natural key
    # (migration 0052) — see `SkillScore.time_step_seconds`.
    phase_offset_seconds = None if phase_us is None else phase_us // 1_000_000

    if provisional_reference is not None and (
        context is None
        or provisional_reference.station_id != station_id
        or provisional_reference.period != context.reference_period
    ):
        raise ConfigurationError("provisional reference station or period differs")
    obs_lookup: dict[object, float] = (
        dict(provisional_reference.values)
        if provisional_reference is not None
        else (
            dict[object, float](
                declared_observation_lookup(
                    observations,
                    sources=verification_sources(hindcasts, source_periods),
                    context=context,
                    now=clock(),
                ).items()
            )
            if context is not None
            else _resample_observations_to_forecast_step(
                observations, parameter, time_step, clock()
            )
        )
    )

    if evaluation is not None and context is not None:
        before = len(obs_lookup)
        obs_lookup = {
            stamp: value
            for stamp, value in obs_lookup.items()
            if evaluation.contains(
                *(
                    ensure_utc(bound + context.reference_displacement)
                    for bound in context.forecast_period.bounds(
                        cast("UtcDatetime", stamp)
                    )
                )
            )
        }
        log.info(
            "skill.evaluation_window_selected",
            retained=len(obs_lookup),
            excluded=before - len(obs_lookup),
            evaluation_key=evaluation.key,
        )

    if not obs_lookup:
        # Plan 228 per-run scope: distinguish "no observations available"
        # (this branch — `observations` is non-empty, but every resampled
        # bucket is still incomplete as of `clock()`) from "scored nothing"
        # for an unrelated reason, so a recompute that silently stores zero
        # rows is diagnosable rather than looking identical to a clean run.
        log.warning(
            "skill.compute_skill_for_station.no_elapsed_observation_buckets",
            station_id=str(station_id),
            model_id=str(model_id),
            parameter=parameter,
            observation_count=len(observations),
            time_step_seconds=time_step_seconds,
        )
        return [], []

    if rated_thresholds is not None and (
        rated_thresholds.station_id != station_id or parameter != "discharge"
    ):
        raise ValueError("rated threshold manifest requires this station's discharge")
    if rated_thresholds is not None and any(
        hc.ensemble.units not in {"m3/s", "m³/s"} for hc in hindcasts
    ):
        raise ValueError("rated threshold skill requires canonical discharge units")
    ratings = prepare_ratings(rated_thresholds) if rated_thresholds is not None else ()
    strata = _build_strata(hindcasts, obs_lookup, seasons, flow_regime_config)

    if not strata:
        log.warning(
            "skill.compute_skill_for_station.no_matching_strata",
            station_id=str(station_id),
            model_id=str(model_id),
            parameter=parameter,
            observation_bucket_count=len(obs_lookup),
        )
        return [], []

    # Determine eval period from hindcast steps
    hindcast_steps = [hc.hindcast_step for hc in hindcasts]
    eval_start = evaluation.start if evaluation is not None else min(hindcast_steps)
    eval_end = evaluation.end if evaluation is not None else max(hindcast_steps)

    flow_regime_config_id = flow_regime_config.id if flow_regime_config else None

    all_scores: list[SkillScore] = []
    all_diagrams: list[SkillDiagram] = []

    for (lead_hours, season, regime), samples in strata.items():
        ensemble_list = [sample.prediction for sample in samples]
        obs_list = [sample.observed for sample in samples]
        if len(obs_list) == 0:
            continue

        stratum_scores = _compute_scores(
            station_id=station_id,
            model_id=model_id,
            artifact_id=artifact_id,
            parameter=parameter,
            lead_hours=lead_hours,
            season=season,
            regime=regime,
            ensemble_list=ensemble_list,
            obs_list=obs_list,
            thresholds=thresholds,
            units=units,
            skill_source=skill_source,
            forcing_type=forcing_type,
            flow_regime_config_id=flow_regime_config_id,
            eval_start=eval_start,
            eval_end=eval_end,
            clock=clock,
            uuid_factory=uuid_factory,
            time_step_seconds=time_step_seconds,
            phase_offset_seconds=phase_offset_seconds,
            generation_id=generation_id,
        )
        all_scores.extend(stratum_scores)
        all_diagrams.extend(
            _compute_diagrams(
                station_id=station_id,
                model_id=model_id,
                artifact_id=artifact_id,
                parameter=parameter,
                lead_hours=lead_hours,
                season=season,
                regime=regime,
                ensemble_list=ensemble_list,
                obs_list=obs_list,
                thresholds=thresholds,
                units=units,
                skill_source=skill_source,
                flow_regime_config_id=flow_regime_config_id,
                eval_start=eval_start,
                eval_end=eval_end,
                clock=clock,
                uuid_factory=uuid_factory,
                time_step_seconds=time_step_seconds,
                phase_offset_seconds=phase_offset_seconds,
                generation_id=generation_id,
            )
        )

        if rated_thresholds is not None and stratum_scores:
            for threshold in rated_thresholds.thresholds:
                probabilities, events, rated_context = paired_rated_probabilities(
                    samples,
                    threshold,
                    rated_thresholds,
                    ratings,
                    time_step=time_step,
                    period=context.forecast_period if context is not None else None,
                    reference_displacement=reference_displacement,
                )
                if rated_diagnostics is not None:
                    rated_diagnostics.append(
                        RatedThresholdDiagnostic(
                            lead_time_hours=stratum_scores[0].lead_time_hours,
                            season=stratum_scores[0].season,
                            flow_regime=stratum_scores[0].flow_regime.value
                            if stratum_scores[0].flow_regime
                            else None,
                            time_step_seconds=stratum_scores[0].time_step_seconds,
                            phase_offset_seconds=stratum_scores[0].phase_offset_seconds,
                            context=rated_context,
                            evaluation_context_sha256=content_digest(
                                canonical_content(evaluation_context_content(context))
                            )
                            if context is not None
                            else None,
                        )
                    )
                scores, diagrams = _rated_outputs(
                    stratum_scores[0],
                    probabilities,
                    events,
                    rated_context,
                    uuid_factory,
                )
                all_scores.extend(scores)
                all_diagrams.extend(diagrams)

    if context is not None:
        all_scores = [
            replace(
                item,
                evaluation_context=context,
                computation_version=_DECLARED_COMPUTATION_VERSION,
            )
            for item in all_scores
        ]
        all_diagrams = [
            replace(
                item,
                evaluation_context=context,
                computation_version=_DECLARED_COMPUTATION_VERSION,
            )
            for item in all_diagrams
        ]
    return all_scores, all_diagrams


def compute_generation_fingerprint(
    scores: list[SkillScore], diagrams: list[SkillDiagram]
) -> str:
    """A stable content digest over computed score/diagram VALUES (Plan 235
    per-run-scope, blocker #3) — never over their ``id``s (freshly minted
    every call) or their ``computed_at``/``created_at`` timestamps (which
    legitimately differ across a retry even when nothing else does). Two
    calls that compute BIT-IDENTICAL results (the safe, ordinary retry
    case) hash to the SAME digest; two calls whose underlying observations
    changed between them (e.g. a correction landed mid-retry) hash
    DIFFERENTLY.

    Used by ``resolve_generation_id`` to give a changed retry input a
    DIFFERENT generation identity instead of silently colliding with an
    earlier attempt's now-stale rows under ``ON CONFLICT DO NOTHING``
    (natural key + ``generation_id`` —
    ``db.metadata.uq_skill_scores_natural_key_generation``).
    """
    # Independent-review fixer round (blocker): the fingerprint must cover
    # every PERSISTED semantic field, not just the ones that happen to be
    # scalar scores. `flow_regime_config_id` is provenance that changes
    # what a row MEANS (which flow-regime thresholds produced it) without
    # necessarily changing `repr(score)`; omitting it let a retry whose
    # only difference was a reconfigured flow-regime boundary collide
    # under `ON CONFLICT DO NOTHING` and publish the earlier, stale
    # config's row as if it were current.
    score_parts = sorted(
        "|".join(
            str(v)
            for v in (
                s.station_id,
                s.model_id,
                s.model_artifact_id,
                s.parameter,
                s.skill_source,
                s.forcing_type,
                s.computation_version,
                s.lead_time_hours,
                s.season,
                s.flow_regime,
                s.flow_regime_config_id,
                s.metric,
                s.time_step_seconds,
                s.phase_offset_seconds,
                s.eval_period_start.isoformat(),
                s.eval_period_end.isoformat(),
                repr(s.score),
                s.sample_size,
            )
        )
        + (
            "|"
            + json.dumps(encode_threshold_context(s.threshold_context), sort_keys=True)
            if s.threshold_context is not None
            else ""
        )
        + (
            "|"
            + json.dumps(
                evaluation_context_content(s.evaluation_context), sort_keys=True
            )
            if s.evaluation_context is not None
            else ""
        )
        for s in scores
    )
    # `d.data` (the diagram's own JSONB diagnostic blob) IS included — the
    # previous "a score always covers it" reasoning was wrong: a diagram
    # can change (e.g. a corrected reliability curve, or a config-id-only
    # change to which flow-regime boundaries produced it) with every
    # SCORE's `repr(score)` unchanged, since scores and diagrams are
    # independent outputs of the same computation. Serialized with
    # `sort_keys=True` so key order (never semantically meaningful in a
    # dict built fresh each call) cannot perturb the digest.
    diagram_parts = sorted(
        "|".join(
            str(v)
            for v in (
                d.station_id,
                d.model_id,
                d.model_artifact_id,
                d.parameter,
                d.skill_source,
                d.computation_version,
                d.lead_time_hours,
                d.season,
                d.flow_regime,
                d.flow_regime_config_id,
                d.diagram_type,
                d.threshold_level,
                d.time_step_seconds,
                d.phase_offset_seconds,
                d.eval_period_start.isoformat(),
                d.eval_period_end.isoformat(),
                json.dumps(
                    cast("dict[str, object]", d.data),  # type: ignore[reportUnknownMemberType]
                    sort_keys=True,
                    default=str,
                ),
            )
        )
        + (
            "|"
            + json.dumps(encode_threshold_context(d.threshold_context), sort_keys=True)
            if d.threshold_context is not None
            else ""
        )
        + (
            "|"
            + json.dumps(
                evaluation_context_content(d.evaluation_context), sort_keys=True
            )
            if d.evaluation_context is not None
            else ""
        )
        for d in diagrams
    )
    digest_input = "\n".join(score_parts) + "\n--\n" + "\n".join(diagram_parts)
    return hashlib.sha256(digest_input.encode()).hexdigest()


def resolve_generation_id(
    invocation_id: UUID,
    scores: list[SkillScore],
    diagrams: list[SkillDiagram],
) -> UUID:
    """Combine a flow-minted, Prefect-retry-stable ``invocation_id`` with a
    content fingerprint of the actually-computed outputs into ONE
    deterministic generation id (Plan 235 D1 + per-run-scope blocker #3).

    Same invocation + unchanged inputs (an ordinary retry after a
    transient crash) -> identical fingerprint -> the SAME generation id, so
    a replayed ``ON CONFLICT DO NOTHING`` insert is a safe no-op against
    bit-identical rows. Same invocation + CHANGED inputs (e.g. observations
    corrected between an earlier attempt's crash and its retry) -> a
    different fingerprint -> a DIFFERENT generation id, so the retry's rows
    land under their own identity instead of silently losing to the
    earlier attempt's stale, orphaned ones — the D2b input-identity
    requirement this blocker exists to close.
    """
    return uuid5(invocation_id, compute_generation_fingerprint(scores, diagrams))


def rebind_generation_id(
    scores: list[SkillScore],
    diagrams: list[SkillDiagram],
    generation_id: UUID,
) -> tuple[list[SkillScore], list[SkillDiagram]]:
    """Rewrites every score/diagram's ``generation_id`` to the FINAL,
    content-derived id from ``resolve_generation_id``. Every score/diagram
    is constructed against the caller's ``invocation_id`` placeholder
    DURING computation — the fingerprint needs the computed VALUES, which
    do not exist until computation is already done — so the real id can
    only be applied afterward."""
    from dataclasses import replace

    return (
        [replace(s, generation_id=generation_id) for s in scores],
        [replace(d, generation_id=generation_id) for d in diagrams],
    )


def store_skill_results_or_raise(
    skill_store: object,
    generation_id: UUID,
    scores: list[SkillScore],
    diagrams: list[SkillDiagram],
) -> None:
    """Stores scores/diagrams, then reconciles against the generation's
    TOTAL persisted row count — not each store call's own inserted-THIS-
    call count (Plan 235 fixer round, blocker, D1 retry stability; shared
    by ``flows.compute_skills`` and ``services.onboarding`` so both paths
    apply the SAME whole-generation accounting). `generation_id` is
    retry-stable (from ``resolve_generation_id``/an outer mint), so a
    Prefect retry of the SAME task run replays this call with the
    IDENTICAL id — its rows then collide against the earlier attempt's
    identical natural key + generation_id, and ``store_skill_scores``/
    ``store_skill_diagrams`` report 0 newly inserted THIS call, even though
    the generation is, in fact, already fully persisted. Comparing against
    ``count_generation_rows``'s total (which counts rows from EVERY
    attempt, not just this one) tells that apart from a genuine gap.

    A REAL mismatch — fewer rows persisted for ``generation_id`` than THIS
    attempt's own scores/diagrams call for — is a genuine bug and must not
    be swallowed into "skip publication, log an error, return normally":
    the caller would look SUCCESSFUL despite the generation being
    genuinely broken. Raises instead.
    """
    skill_store.store_skill_scores(scores)  # type: ignore[attr-defined]
    skill_store.store_skill_diagrams(diagrams)  # type: ignore[attr-defined]
    persisted_scores, persisted_diagrams = skill_store.count_generation_rows(  # type: ignore[attr-defined]
        generation_id
    )
    if persisted_scores != len(scores) or persisted_diagrams != len(diagrams):
        log.error(
            "skill.store_skill_results.count_mismatch",
            generation_id=str(generation_id),
            scores_expected=len(scores),
            scores_persisted=persisted_scores,
            diagrams_expected=len(diagrams),
            diagrams_persisted=persisted_diagrams,
        )
        raise SkillGenerationIncompleteError(
            f"generation {generation_id} incomplete after store: expected "
            f"{len(scores)} scores / {len(diagrams)} diagrams, found "
            f"{persisted_scores} / {persisted_diagrams} persisted"
        )
