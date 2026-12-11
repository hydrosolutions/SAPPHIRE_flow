"""Deterministic inputs for the M6a level-correction seam tests.

Every id is derived from a name, so a content fingerprint is the same on every
run and can be pinned against the pre-seam implementation."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, UUID, uuid5

from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.domain import QcFlag
from sapphire_flow.types.enums import InterpolationMethod, QcStatus
from sapphire_flow.types.ids import (
    LevelCorrectionId,
    MeasurementFeedEvidenceId,
    RatingCurveId,
    RatingReferenceProofId,
    StationId,
    TenantId,
)
from sapphire_flow.types.level_correction import LevelCorrection
from sapphire_flow.types.rating_curve import RatingCurve
from sapphire_flow.types.rating_derived import NativeFeedCustody
from sapphire_flow.types.rating_reference import (
    MeasurementFeedEvidence,
    RatingReferenceProof,
    curve_snapshot,
    measurement_snapshot,
)
from tests.conftest import make_observation

if TYPE_CHECKING:
    from sapphire_flow.types.observation import Observation

NOW = ensure_utc(datetime(2026, 10, 1, tzinfo=UTC))
EXPIRY = ensure_utc(datetime(2025, 6, 1, tzinfo=UTC))
BEFORE_EXPIRY = ensure_utc(datetime(2025, 5, 1, tzinfo=UTC))
"""A measurement the fixture curve is still valid for (a correction needs that)."""
RECORD_START = ensure_utc(datetime(2025, 1, 1, tzinfo=UTC))


def uid(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, "m6a/" + name)


def fixed_curve() -> RatingCurve:
    return RatingCurve(
        id=RatingCurveId(uid("curve")),
        station_id=StationId(uid("station")),
        version=1,
        valid_from=ensure_utc(datetime(2020, 1, 1, tzinfo=UTC)),
        valid_to=EXPIRY,
        points=[
            {"water_level": 1.0, "discharge": 10.0},
            {"water_level": 2.0, "discharge": 20.0},
        ],
        interpolation=InterpolationMethod.LINEAR,
        uploaded_by=None,
        created_at=NOW,
    )


def fixed_observation(
    curve: RatingCurve, value: float = 1.5, at: datetime = NOW
) -> Observation:
    return replace(
        make_observation(
            station_id=curve.station_id,
            parameter="water_level",
            value=value,
            timestamp=ensure_utc(at),
        ),
        qc_rule_version="level-v1",
        qc_flags=[
            QcFlag(rule_id="range_check", rule_version="1", status=QcStatus.QC_PASSED)
        ],
    )


def fixed_correction(curve: RatingCurve, **overrides: object) -> LevelCorrection:
    base: dict[str, object] = {
        "id": LevelCorrectionId(uid("record")),
        "station_id": curve.station_id,
        "method": "constant",
        "offset_m": 0.10,
        "slope": 0.0,
        "pivot_stage_m": None,
        "range_min_m": 1.0,
        "range_max_m": 3.0,
        "valid_from": RECORD_START,
        "valid_to": None,
        "basis": "estimated_from_pairs",
        "reason": "paired readings",
        "requested_by": "someone",
        "created_at": RECORD_START,
        "fit_start": RECORD_START - timedelta(days=30),
        "fit_end": RECORD_START,
    }
    base.update(overrides)
    return LevelCorrection(**base)  # type: ignore[arg-type]


def fixed_linear(curve: RatingCurve, **overrides: object) -> LevelCorrection:
    values: dict[str, object] = {
        "method": "linear",
        "offset_m": 0.05,
        "slope": 0.1,
        "pivot_stage_m": 1.5,
        "range_min_m": 1.0,
        "range_max_m": 2.0,
    }
    values.update(overrides)
    return fixed_correction(curve, **values)


def custody(curve: RatingCurve, at: datetime = NOW) -> NativeFeedCustody:
    return NativeFeedCustody(
        tenant_id=TenantId(uid("tenant")),
        station_id=curve.station_id,
        endpoint="https://example.invalid/levels/",
        api_station_id=1,
        evidence_reference="fixture native custody",
        start=at - timedelta(days=1),
        end=at + timedelta(days=2),
    )


def verified_proof(curve: RatingCurve, offset_m: float = 0.25) -> RatingReferenceProof:
    return RatingReferenceProof(
        id=RatingReferenceProofId(uid("proof")),
        tenant_id=TenantId(uid("tenant")),
        station_id=curve.station_id,
        endpoint="https://example.invalid/levels/",
        api_station_id=1,
        evidence_reference="fixture-reference",
        verified_by="fixture-reviewer",
        verified_at=NOW,
        rating_curve_id=curve.id,
        curve=curve_snapshot(curve),
        level_unit="m",
        curve_unit="m",
        level_reference="gauge_zero",
        curve_reference="gauge_zero",
        offset_m=offset_m,
    )


def feed_evidence(
    obs: Observation, proof: RatingReferenceProof
) -> MeasurementFeedEvidence:
    return MeasurementFeedEvidence(
        id=MeasurementFeedEvidenceId(uid("feed")),
        tenant_id=proof.tenant_id,
        station_id=proof.station_id,
        endpoint=proof.endpoint,
        api_station_id=proof.api_station_id,
        evidence_reference="fixture-reference",
        verified_by="fixture-reviewer",
        verified_at=NOW,
        observation_id=obs.id,
        measurement=measurement_snapshot(obs),
    )
