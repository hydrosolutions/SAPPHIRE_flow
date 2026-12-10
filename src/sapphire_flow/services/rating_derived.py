from __future__ import annotations

import json
import math
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, cast

from sapphire_flow.services.level_correction_apply import (
    CORRECTION_GAP_REJECTION,
    GapReason,
    RatingGapError,
    correct_frame_level,
    rating_gap_at,
)
from sapphire_flow.services.rating_conversion import (
    RatingConversionError,
    RatingRange,
    convert_provisional_level,
)
from sapphire_flow.types.enums import QcStatus
from sapphire_flow.types.level_correction import EVIDENCE_KEY
from sapphire_flow.types.rating_derived import (
    CAPTURE_POLICY,
    POLICY,
    NativeCaptureFeed,
    NativeFeedCustody,
    RatingDerivedDischarge,
)
from sapphire_flow.types.rating_reference import (
    OwnerAssumedZeroReference,
    assumed_curve_content,
    canonical_content,
    curve_snapshot,
    measurement_snapshot,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.level_correction import (
        FrozenLevelCorrection,
        LevelCorrection,
    )
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.rating_curve import RatingCurve
    from sapphire_flow.types.rating_reference import (
        RatingReferenceEvidence,
    )


def select_eligible_rating(curves: list[RatingCurve], at: UtcDatetime) -> RatingCurve:
    eligible = [curve for curve in curves if curve.valid_from <= at]
    if not eligible:
        raise ValueError("selected delivery has no eligible historical block")
    newest = max(curve.valid_from for curve in eligible)
    matches = [curve for curve in eligible if curve.valid_from == newest]
    if len(matches) != 1:
        raise ValueError("selected delivery has ambiguous tied blocks")
    return matches[0]


@dataclass(frozen=True, kw_only=True, slots=True)
class RatingGap:
    """A level that has no rating to be converted with: reported, never guessed."""

    reason: GapReason


@dataclass(frozen=True, kw_only=True, slots=True)
class CorrectedLevelRating:
    curve: RatingCurve
    effective_offset_m: float
    """From the reference proof bound to `curve` (0 for an assumed same zero)."""


def select_rating_for_corrected_level(
    curves: list[RatingCurve], at: UtcDatetime, reference: RatingReferenceEvidence
) -> CorrectedLevelRating | RatingGap:
    """Curve and offset frame for a corrected level at `at`.

    `select_eligible_rating` ignores `valid_to`, so the newest curve can be long
    expired. For a corrected level that is a gap (a correction fitted on a valid
    curve must not ride on a stale one), and the offset must come from the proof
    bound to the chosen curve, not from any proof of the station."""
    try:
        curve = select_eligible_rating(curves, at)
    except ValueError:
        return RatingGap(reason="no_eligible_curve")
    reason = rating_gap_at(curve, at)
    if reason is not None:
        return RatingGap(reason=reason)
    if reference.rating_curve_id != curve.id:
        return RatingGap(reason="proof_not_bound_to_curve")
    assumed = isinstance(reference, OwnerAssumedZeroReference)
    return CorrectedLevelRating(
        curve=curve, effective_offset_m=0.0 if assumed else reference.offset_m
    )


def derive_rating_sample(
    observation: Observation,
    curve: RatingCurve,
    *,
    file_id: UUID,
    file_sha256: str,
    delivered_on: str,
    feed: NativeFeedCustody | NativeCaptureFeed,
    reference: RatingReferenceEvidence,
    at: UtcDatetime,
    selection: dict[str, object] | None = None,
    correction: LevelCorrection | None = None,
) -> RatingDerivedDischarge:
    if observation.timestamp > at or observation.timestamp < curve.valid_from:
        raise ValueError("measurement outside eligible conversion time")
    reference_endpoint = reference.endpoint
    if isinstance(feed, NativeCaptureFeed):
        from sapphire_flow.types.native_capture import canonical_provider_endpoint

        reference_endpoint = canonical_provider_endpoint(reference.endpoint)
        if feed.capture.source_version.measurement != measurement_snapshot(observation):
            raise ValueError("capture differs from current raw measurement")
        if not isinstance(reference, OwnerAssumedZeroReference) and (
            feed.capture.source_version.level_reference.value
            != reference.level_reference
        ):
            raise ValueError("capture datum differs from exact reference binding")
    if (
        (feed.tenant_id, feed.station_id, feed.endpoint, feed.api_station_id)
        != (
            reference.tenant_id,
            reference.station_id,
            reference_endpoint,
            reference.api_station_id,
        )
        or observation.station_id != curve.station_id
        or observation.station_id != feed.station_id
    ):
        raise ValueError("same-gauge feed/reference association required")
    snapshot = curve_snapshot(curve)
    if snapshot.content != assumed_curve_content(reference.curve.content):
        raise ValueError("selected curve differs from exact reference binding")
    assumed = isinstance(reference, OwnerAssumedZeroReference)
    reference_at = reference.binding_at if assumed else reference.verified_at
    if reference_at > at:
        raise ValueError("future reference evidence")
    if isinstance(feed, NativeFeedCustody) and not (
        feed.start <= observation.timestamp < feed.end
    ):
        raise ValueError("measurement outside documented native feed custody")
    if observation.parameter != "water_level" or observation.source.value != "measured":
        raise ValueError("native conversion requires genuine measured water level")
    warnings: list[str] = []
    if assumed:
        warnings.append("owner_assumed_same_zero_unverified")
    if curve.valid_to is not None and observation.timestamp >= curve.valid_to:
        warnings.append("rating_expired_at_measurement")
    if selection is not None and selection["preliminary"]:
        warnings.append("rating_approved_as_preliminary")
    assessed = (
        observation.qc_status is QcStatus.QC_PASSED
        and bool(observation.qc_rule_version)
        and bool(observation.qc_flags)
    )
    if not assessed:
        warnings.append("qc_unassessed")
    rejected = observation.qc_status in (
        QcStatus.QC_FAILED,
        QcStatus.QC_SUSPECT,
        QcStatus.MISSING,
    ) or any(
        flag.status in (QcStatus.QC_FAILED, QcStatus.QC_SUSPECT, QcStatus.MISSING)
        for flag in observation.qc_flags
    )
    value = None
    rejection = "source_qc_rejected" if rejected else None
    endpoints = None
    frozen_correction: FrozenLevelCorrection | None = None
    if rejection is None:
        if observation.value is None:
            rejection = "missing_source_value"
        elif not math.isfinite(observation.value):
            rejection = "nonfinite_source_value"
    if rejection is None and observation.value is not None:
        effective_offset = 0.0 if assumed else reference.offset_m
        try:
            level, frozen_correction = correct_frame_level(
                observation.value + effective_offset,
                observation.timestamp,
                correction,
                effective_offset_m=effective_offset,
                station_id=observation.station_id,
                curve=curve,
            )
            result = convert_provisional_level(level, curve)
            value = result.discharge
            if result.range_flag is not RatingRange.IN_RANGE:
                warnings.append("extrapolated_" + result.range_flag.name.lower())
                points = sorted(
                    cast("list[dict[str, float]]", curve.points),  # pyright: ignore[reportUnknownMemberType]
                    key=lambda point: point["water_level"],
                )
                endpoints = (
                    points[:2]
                    if result.range_flag is RatingRange.BELOW
                    else points[-2:]
                )
        except RatingGapError:
            rejection = CORRECTION_GAP_REJECTION
            value = None
            endpoints = None
            frozen_correction = None
        except (RatingConversionError, OverflowError) as exc:
            rejection = str(exc)
    identity = dict(
        tenant_id=feed.tenant_id,
        station_id=observation.station_id,
        observation_id=observation.id,
        rating_curve_id=curve.id,
        file_id=file_id,
    )
    source = {
        field.name: getattr(observation, field.name) for field in fields(observation)
    }
    if observation.value is not None and not math.isfinite(observation.value):
        literal = (
            "NaN"
            if math.isnan(observation.value)
            else "+Inf"
            if observation.value > 0
            else "-Inf"
        )
        source["value"] = {"nonfinite_float": literal}
    for name in ("qc_read_token", "qc_context_segment", "qc_context_requirement"):
        source.pop(name)
    content = canonical_content(
        {
            **identity,
            "policy": CAPTURE_POLICY if isinstance(feed, NativeCaptureFeed) else POLICY,
            "source": source,
            "curve": json.loads(snapshot.content),
            "file_sha256": file_sha256,
            "delivered_on": delivered_on,
            "selection": selection or "newest_delivery_then_latest_eligible_start",
            "feed": feed.content if isinstance(feed, NativeCaptureFeed) else feed,
            "reference": reference,
            "discharge": value,
            "rejection": rejection,
            "warnings": warnings,
            "endpoints": endpoints,
            "level_unit": "m",
            "discharge_unit": "m3/s",
            **(
                {EVIDENCE_KEY: frozen_correction.to_evidence()}
                if frozen_correction is not None
                else {}
            ),
        },
        dataclass_values=True,
    )
    return RatingDerivedDischarge(
        tenant_id=feed.tenant_id,
        station_id=observation.station_id,
        observation_id=observation.id,
        rating_curve_id=curve.id,
        file_id=file_id,
        timestamp=observation.timestamp,
        discharge=value,
        rejection=rejection,
        warnings=tuple(warnings),
        content=content,
        capture_id=feed.capture.id if isinstance(feed, NativeCaptureFeed) else None,
        evidence_version=2 if isinstance(feed, NativeCaptureFeed) else 1,
    )
