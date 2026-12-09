from typing import NewType
from uuid import UUID

from sapphire_flow.types.enums import AlertEligibility, ModelTier

StationId = NewType("StationId", UUID)
LevelCorrectionId = NewType("LevelCorrectionId", UUID)
BasinId = NewType("BasinId", UUID)
ForecastId = NewType("ForecastId", UUID)
PublicationDecisionId = NewType("PublicationDecisionId", UUID)
HindcastForecastId = NewType("HindcastForecastId", UUID)
ArtifactId = NewType("ArtifactId", UUID)
AlertId = NewType("AlertId", UUID)
RatingCurveId = NewType("RatingCurveId", UUID)
ObservationId = NewType("ObservationId", UUID)
ObservationVersionId = NewType("ObservationVersionId", UUID)
FormulaId = NewType("FormulaId", UUID)
ForecastAdjustmentId = NewType("ForecastAdjustmentId", UUID)
# Plan 404 T1 — a QC-rejected member/group-station forecast row, kept in its
# own append-only record rather than `forecasts` (D2).
RejectedForecastId = NewType("RejectedForecastId", UUID)
UserId = NewType("UserId", UUID)
AccessTokenId = NewType("AccessTokenId", UUID)
RefreshTokenId = NewType("RefreshTokenId", UUID)
ModelId = NewType("ModelId", str)
POOLED_MODEL_ID = ModelId("_pooled")
BMA_MODEL_ID = ModelId("_bma")
CONSENSUS_MODEL_ID = ModelId("_consensus")
#: The sentinel ids a COMBINED forecast is stored under (Plan 327). A
#: combination is never a key in the cycle's per-model ensemble dict — alerting
#: rebuilds the pool from the contributors — so a refused combination has to be
#: propagated into alert STRATEGY selection, not into that dict.
COMBINED_MODEL_IDS: frozenset[ModelId] = frozenset(
    {POOLED_MODEL_ID, BMA_MODEL_ID, CONSENSUS_MODEL_ID}
)
FALLBACK_PRIORITY_THRESHOLD: int = 90
LINEAR_REGRESSION_DAILY_MODEL_ID = ModelId("linear_regression_daily")
NWP_REGRESSION_MODEL_ID = ModelId("nwp_regression")
NWP_RAINFALL_RUNOFF_MODEL_ID = ModelId("nwp_rainfall_runoff")
# Plan 129: past-runoff + season + continuous-precip (RhiresD/RprelimD past +
# NWP future) regression — the RprelimD-consuming continuous-precip-knit model.
SEASONAL_PRECIP_RUNOFF_REGRESSION_MODEL_ID = ModelId(
    "seasonal_precip_runoff_regression"
)
CLIMATOLOGY_FALLBACK_MODEL_ID = ModelId("climatology_fallback")
PERSISTENCE_FALLBACK_MODEL_ID = ModelId("persistence_fallback")
PERSISTENCE_DAILY_GRID_MODEL_ID = ModelId("persistence_daily_grid")
NEPAL_SE_CMAL_MODEL_ID = ModelId("cmal_nepal_static_encoder_20261123")
NEPAL_ENGRESSION_MODEL_ID = ModelId("engression_nepal")
MODEL_TIERS: dict[ModelId, ModelTier] = {
    LINEAR_REGRESSION_DAILY_MODEL_ID: ModelTier.SKILL,
    NWP_REGRESSION_MODEL_ID: ModelTier.SKILL,
    NWP_RAINFALL_RUNOFF_MODEL_ID: ModelTier.SKILL,
    SEASONAL_PRECIP_RUNOFF_REGRESSION_MODEL_ID: ModelTier.SKILL,
    CLIMATOLOGY_FALLBACK_MODEL_ID: ModelTier.FALLBACK,
    PERSISTENCE_FALLBACK_MODEL_ID: ModelTier.FALLBACK,
    PERSISTENCE_DAILY_GRID_MODEL_ID: ModelTier.FALLBACK,
}
ALERT_ELIGIBILITIES: dict[ModelId, AlertEligibility] = {
    LINEAR_REGRESSION_DAILY_MODEL_ID: AlertEligibility.SKILL_FORECAST,
    NWP_REGRESSION_MODEL_ID: AlertEligibility.SKILL_FORECAST,
    NWP_RAINFALL_RUNOFF_MODEL_ID: AlertEligibility.SKILL_FORECAST,
    SEASONAL_PRECIP_RUNOFF_REGRESSION_MODEL_ID: AlertEligibility.SKILL_FORECAST,
    CLIMATOLOGY_FALLBACK_MODEL_ID: AlertEligibility.NO_EVENT_INFORMATION,
    PERSISTENCE_FALLBACK_MODEL_ID: AlertEligibility.CURRENT_OBS_PROXY,
    PERSISTENCE_DAILY_GRID_MODEL_ID: AlertEligibility.NO_EVENT_INFORMATION,
}
AQUACAST_CMAL_POOL_PT_MODEL_ID = ModelId("cmal_pool_pt")

FALLBACK_MODEL_IDS: frozenset[ModelId] = frozenset(
    model_id for model_id, tier in MODEL_TIERS.items() if tier is ModelTier.FALLBACK
)
FALLBACK_ASSIGNMENT_PRIORITIES: dict[ModelId, int] = {
    CLIMATOLOGY_FALLBACK_MODEL_ID: 100,
    PERSISTENCE_FALLBACK_MODEL_ID: 90,
    PERSISTENCE_DAILY_GRID_MODEL_ID: 90,
}
StationGroupId = NewType("StationGroupId", UUID)
ForeignForecastId = NewType("ForeignForecastId", UUID)
# Plan 147 Slice A: the tenant-model foundation. A tenant's identity, used to
# scope stations/groups (canonical on `stations.tenant_id`, see
# `types/tenant.py`).
TenantId = NewType("TenantId", UUID)
HistoricalForcingId = NewType("HistoricalForcingId", UUID)
# Plan 120: basin/static package importer provenance + versioning.
# Producer-declared identifier (manifest.json "package_id"), NOT a UUID —
# see tests/fixtures/basin_static/nepal-dhm-basins/manifest.json:3.
PackageId = NewType("PackageId", str)
BasinVersionId = NewType("BasinVersionId", UUID)
# Plan 147 Slice E: a config-declared operator handle (the `[deployment]`
# block's `operator` field, or a `--operator` CLI override) carried by a
# `WritePrincipal`. A plain string label — NOT a UUID, NOT a UserId, and NOT
# an AccessTokenId (a WritePrincipal is never materialized from an
# access-token; see `types/write_principal.py`).
PrincipalId = NewType("PrincipalId", str)

MeasurementFeedEvidenceId = NewType("MeasurementFeedEvidenceId", UUID)
RatingReferenceProofId = NewType("RatingReferenceProofId", UUID)
