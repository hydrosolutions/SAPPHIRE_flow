from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from uuid import UUID

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.enums import (
        FlowRegime,
        ForcingType,
        SkillFreshness,
        SkillSource,
    )
    from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
    from sapphire_flow.types.hindcast_inputs import (
        HistoricalAvailabilityPolicy,
        HistoricalSourcePeriod,
    )
    from sapphire_flow.types.ids import ArtifactId, ModelId, StationId
    from sapphire_flow.types.rated_threshold_skill import RatedThresholdSkillContext
    from sapphire_flow.types.skill_evaluation import SkillEvaluation
    from sapphire_flow.types.threshold_skill import ThresholdSkillContext


class SkillBreakdown(StrEnum):
    ALL = "all"
    OVERALL = "overall"
    SEASON = "season"
    FLOW_REGIME = "flow_regime"
    SEASON_FLOW_REGIME = "season_flow_regime"

    def includes(self, season: str | None, flow_regime: FlowRegime | None) -> bool:
        match self:
            case SkillBreakdown.ALL:
                return True
            case SkillBreakdown.OVERALL:
                return season is None and flow_regime is None
            case SkillBreakdown.SEASON:
                return season is not None and flow_regime is None
            case SkillBreakdown.FLOW_REGIME:
                return season is None and flow_regime is not None
            case SkillBreakdown.SEASON_FLOW_REGIME:
                return season is not None and flow_regime is not None


@dataclass(frozen=True, kw_only=True, slots=True)
class SkillEvaluationContext:
    forecast_period: ForecastPeriodDefinition
    reference_period: ForecastPeriodDefinition
    reference_displacement: timedelta
    input_availability_policy: HistoricalAvailabilityPolicy
    source_periods: tuple[HistoricalSourcePeriod, ...]
    evaluation: SkillEvaluation | None = None

    def __post_init__(self) -> None:
        if not self.source_periods or len(
            {item.key for item in self.source_periods}
        ) != len(self.source_periods):
            raise ValueError(
                "evaluation requires a nonempty unique native source catalogue"
            )
        object.__setattr__(
            self,
            "source_periods",
            tuple(
                sorted(
                    self.source_periods,
                    key=lambda item: (
                        str(item.station_id),
                        item.source,
                        item.parameter,
                    ),
                )
            ),
        )
        forecast = self.forecast_period
        reference = self.reference_period
        displacement = self.reference_displacement
        if displacement % timedelta(seconds=1):
            raise ValueError("reference displacement requires whole seconds")
        if abs(displacement) >= forecast.grid.step:
            raise ValueError("reference displacement must be smaller than a period")
        if (
            forecast.grid.step != reference.grid.step
            or forecast.aggregation != reference.aggregation
            or reference.grid.phase
            != (forecast.grid.phase + displacement) % forecast.grid.step
        ):
            raise ValueError("forecast and reference physical periods are incompatible")


@dataclass(frozen=True, kw_only=True, slots=True)
class SkillScore:
    id: UUID
    station_id: StationId
    model_id: ModelId
    parameter: str
    model_artifact_id: ArtifactId | None
    skill_source: SkillSource
    forcing_type: ForcingType | None
    computation_version: int
    computed_at: UtcDatetime
    lead_time_hours: int
    season: str | None
    flow_regime: FlowRegime | None
    flow_regime_config_id: UUID | None
    metric: str
    score: float
    sample_size: int
    freshness: SkillFreshness
    eval_period_start: UtcDatetime
    eval_period_end: UtcDatetime
    created_at: UtcDatetime
    # Plan 228 per-run scope (blocker): part of the natural key so two
    # (time_step, phase) cohorts producing the same (station, model, lead,
    # ...) never collide under `ON CONFLICT DO NOTHING` — see
    # `db.metadata.uq_skill_scores_natural_key`. Defaults to today's only
    # cadence (1 day, no phase offset) so call sites that don't care about
    # cohort distinctness need no changes; the real value is threaded
    # through by `services.skill.service.compute_skill_for_station`.
    time_step_seconds: int = 86400
    phase_offset_seconds: int | None = None
    # Plan 235 D1: the logical-recompute identity that lets a corrected
    # recompute of an IDENTICAL stratum survive instead of colliding under
    # `ON CONFLICT DO NOTHING` (`db.metadata.uq_skill_scores_natural_key_generation`)
    # and lets readers select the newest generation per D2b. `None` marks a
    # pre-Plan-235 baseline row (`store.skill_store.PgSkillStore` never
    # writes `None` itself — every store call sets a real generation via
    # `flows.compute_skills`). Defaults to `None` so every existing call
    # site/test that predates generations still constructs a valid row.
    generation_id: UUID | None = None
    threshold_context: ThresholdSkillContext | RatedThresholdSkillContext | None = None
    evaluation_context: SkillEvaluationContext | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SkillDiagram:
    id: UUID
    station_id: StationId
    model_id: ModelId
    parameter: str
    model_artifact_id: ArtifactId | None
    skill_source: SkillSource
    computation_version: int
    lead_time_hours: int
    season: str | None
    flow_regime: FlowRegime | None
    flow_regime_config_id: UUID | None
    diagram_type: Literal["reliability", "roc", "rank_histogram"]
    threshold_level: str | None
    data: dict  # type: ignore[type-arg]
    eval_period_start: UtcDatetime
    eval_period_end: UtcDatetime
    created_at: UtcDatetime
    # Plan 228 per-run scope (blocker): see `SkillScore.time_step_seconds`.
    time_step_seconds: int = 86400
    phase_offset_seconds: int | None = None
    # Plan 235 D1: see `SkillScore.generation_id`.
    generation_id: UUID | None = None
    threshold_context: ThresholdSkillContext | RatedThresholdSkillContext | None = None
    evaluation_context: SkillEvaluationContext | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class FlowRegimeConfig:
    id: UUID
    station_id: StationId
    parameter: str
    p50: float
    p90: float
    computed_at: UtcDatetime
    observation_count: int
    version: int
    created_at: UtcDatetime
