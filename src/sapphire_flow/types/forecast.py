from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

from sapphire_flow.types.enums import ForecastDataUse, InputQualityLevel, QcStatus
from sapphire_flow.types.forecast_lineage import ForecastInputLineage
from sapphire_flow.types.skill_evaluation import EvaluationInputPurpose

if TYPE_CHECKING:
    from uuid import UUID

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.domain import InputQualityFlag, QcFlag
    from sapphire_flow.types.ensemble import ForecastEnsemble
    from sapphire_flow.types.enums import (
        EnsembleRepresentation,
        ForcingType,
        ForecastStatus,
        ForeignForecastStatus,
        NwpCycleSource,
        WarmUpSource,
    )
    from sapphire_flow.types.forecast_evidence import ForecastEvidence
    from sapphire_flow.types.hindcast_inputs import (
        HistoricalAvailabilityPolicy,
        HistoricalSourcePeriod,
    )
    from sapphire_flow.types.ids import (
        ArtifactId,
        ForecastAdjustmentId,
        ForecastId,
        ForeignForecastId,
        HindcastForecastId,
        ModelId,
        RatingCurveId,
        StationId,
    )
    from sapphire_flow.types.provisional_hindcast import (
        ProvisionalHindcastEvidence,
        ProvisionalHindcastSummary,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class ForecastProvenance:
    """Forward-compatible NWP provenance value object.

    RUNOFF_ONLY carries a null reference time (there is no NWP cycle). Kept
    extensible so future degradation facts (e.g. FI input shortfall) fold in
    here rather than sprawling across flat forecast fields.
    """

    nwp_cycle_source: NwpCycleSource
    nwp_cycle_reference_time: UtcDatetime | None


@dataclass(frozen=True, kw_only=True, slots=True)
class OperationalForecast:
    id: ForecastId
    station_id: StationId
    model_id: ModelId
    model_artifact_id: ArtifactId | None
    issued_at: UtcDatetime
    nwp_cycle_reference_time: UtcDatetime | None
    nwp_cycle_source: NwpCycleSource
    representation: EnsembleRepresentation
    status: ForecastStatus
    version: int
    warm_up_source: WarmUpSource | None
    warm_up_state_age_hours: float | None
    observation_staleness_hours: float | None
    ensemble: ForecastEnsemble
    created_at: UtcDatetime
    updated_at: UtcDatetime
    qc_status: QcStatus = QcStatus.RAW
    qc_flags: tuple[QcFlag, ...] = ()
    # None = unknown (no assessment recorded — legacy row, Plan 253 T1a).
    # Never defaulted to FULL: that would substitute a confident false
    # answer for "no assessment ran". See migration 0054's docstring.
    input_quality: InputQualityLevel | None = None
    input_quality_flags: tuple[InputQualityFlag, ...] = ()
    combination_strategy: str | None = None
    source_model_ids: list[ModelId] | None = None
    rating_curve_id: RatingCurveId | None = None
    """Active rating curve bound to this forecast's station at ``issued_at``.

    NULL for stations that report discharge directly (Swiss BAFU, weather-only).
    Set at forecast-storage time by Task 4; Task 2 only plumbs the column.
    """
    evidence: ForecastEvidence | None = None
    weather_evidence_version: Literal[1, 2] | None = None
    data_use: ForecastDataUse = ForecastDataUse.STANDARD
    input_lineage: ForecastInputLineage | None = None

    def __post_init__(self) -> None:
        if self.weather_evidence_version is not None and (
            type(self.weather_evidence_version) is not int
            or self.weather_evidence_version not in (1, 2)
        ):
            raise ValueError("unsupported weather evidence version")
        if not isinstance(cast("object", self.data_use), ForecastDataUse):
            raise ValueError("forecast data use must be typed")
        if self.data_use is ForecastDataUse.PROVISIONAL_RATING:
            if self.input_lineage is None or self.input_lineage.rating_input is None:
                raise ValueError(
                    "provisional rating forecast requires rating input lineage"
                )
            if self.rating_curve_id is not None:
                raise ValueError(
                    "provisional source curves belong only in input lineage"
                )
        elif self.data_use is ForecastDataUse.EXPIRED_RATING_TEST:
            if not isinstance(self.input_lineage, ForecastInputLineage):
                raise ValueError("test forecast requires input lineage")
            if self.input_lineage.rating_input is not None:
                raise ValueError(
                    "expired test forecast cannot carry rating input lineage"
                )
        elif self.input_lineage is not None:
            raise ValueError("standard forecast cannot carry test input lineage")

    @property
    def provenance(self) -> ForecastProvenance:
        return ForecastProvenance(
            nwp_cycle_source=self.nwp_cycle_source,
            nwp_cycle_reference_time=self.nwp_cycle_reference_time,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class HindcastForecast:
    id: HindcastForecastId
    station_id: StationId
    model_id: ModelId
    model_artifact_id: ArtifactId
    hindcast_step: UtcDatetime
    forcing_type: ForcingType
    representation: EnsembleRepresentation
    hindcast_run_id: UUID
    ensemble: ForecastEnsemble
    created_at: UtcDatetime
    qc_status: QcStatus = QcStatus.RAW
    qc_flags: tuple[QcFlag, ...] = ()
    source_periods: tuple[HistoricalSourcePeriod, ...] = ()
    input_availability_policy: HistoricalAvailabilityPolicy | None = None
    input_purpose: EvaluationInputPurpose = EvaluationInputPurpose.ORDINARY
    provisional_evidence: (
        ProvisionalHindcastEvidence | ProvisionalHindcastSummary | None
    ) = None

    def __post_init__(self) -> None:
        if (self.input_purpose is EvaluationInputPurpose.PROVISIONAL) != (
            self.provisional_evidence is not None
        ):
            raise ValueError("provisional hindcast purpose requires retained evidence")
        if self.provisional_evidence is not None and (
            self.provisional_evidence.source_availability
            is not self.input_availability_policy
            or self.provisional_evidence.station_id != self.station_id
            or self.provisional_evidence.issue_time != self.hindcast_step
            or self.ensemble.period_definition is None
        ):
            raise ValueError("provisional evidence must match declared hindcast issue")


@dataclass(frozen=True, kw_only=True, slots=True)
class ForecastAdjustment:
    id: ForecastAdjustmentId
    forecast_id: ForecastId
    forecaster_id: UUID
    adjusted_at: UtcDatetime
    rationale: str
    adjustments: list[dict]  # type: ignore[type-arg]


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignForecast:
    id: ForeignForecastId
    station_id: StationId
    upstream_instance_url: str
    upstream_station_id: str
    upstream_forecast_id: str
    issued_at: UtcDatetime
    valid_from: UtcDatetime
    valid_to: UtcDatetime
    representation: EnsembleRepresentation
    status: ForeignForecastStatus
    ensemble: ForecastEnsemble
    fetched_at: UtcDatetime
    created_at: UtcDatetime
