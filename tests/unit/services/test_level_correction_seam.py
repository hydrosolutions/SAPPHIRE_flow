"""Plan 545 M6a: the optional `correction` seam at every corrected site."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from sapphire_flow.api.forecast_peak_comparison import _convert_peak
from sapphire_flow.services.forecast_peaks import (
    ForecastPeak,
    PeakQuantile,
)
from sapphire_flow.services.level_correction_apply import (
    CORRECTION_GAP_REJECTION,
    RatingGapError,
    StacksOnProofOffsetError,
    check_stacks_on_proof_offset,
    correct_frame_level,
    frozen_correction_from_content,
)
from sapphire_flow.services.provisional_discharge import convert_reference_discharge
from sapphire_flow.services.rating_conversion import RatingConverter
from sapphire_flow.services.rating_derived import (
    CorrectedLevelRating,
    RatingGap,
    derive_rating_sample,
    select_rating_for_corrected_level,
)
from sapphire_flow.services.station_rating import derive_discharge
from sapphire_flow.types.ids import RatingCurveId, StationId
from sapphire_flow.types.level_correction import (
    FrozenLevelCorrection,
    LevelCorrection,
    apply_level_correction,
    remove_level_correction,
)
from sapphire_flow.types.provisional_discharge import ProvisionalDischarge
from tests.unit.services.level_correction_seam_support import (
    BEFORE_EXPIRY,
    NOW,
    custody,
    feed_evidence,
    fixed_correction,
    fixed_curve,
    fixed_linear,
    fixed_observation,
    verified_proof,
)
from tests.unit.types.test_rating_reference import assumed_reference

GOLDEN = {
    "derive_verified": (
        "f5ff442262226e80c167ee554615e7133156df6a0635c801edd9eedee8b5b6aa"
    ),
    "derive_assumed": (
        "054042c2b14ee08b5618fcd94265bdf23d9bed8a8f75de013ad6bfbcf30bea9d"
    ),
    "provisional_verified": (
        "011d7eaf089e81a192eb2ae161cfe215c4681605631ca2b8b4c871751ab6ec08"
    ),
    "provisional_assumed": (
        "adc1875b86fa79dff78c50680d90ac3017b77c03a8f1ecbab00036fe51be4dff"
    ),
}
"""Fingerprints computed on origin/main BEFORE the seam existed (same inputs)."""


def hand_rated(level_m: float) -> float:
    """The fixture curve by hand: 1.0 m -> 10, 2.0 m -> 20 m3/s."""
    return 10.0 + (level_m - 1.0) * 10.0


def derive(reference, curve, obs, **extra):
    return derive_rating_sample(
        obs,
        curve,
        file_id=UUID(int=7),
        file_sha256="a" * 64,
        delivered_on="2026-09-08",
        feed=custody(curve, obs.timestamp),
        reference=reference,
        at=NOW,
        **extra,
    )


def provisional(reference, curve, obs, **extra):
    return convert_reference_discharge(
        observation=obs,
        curves=[curve],
        feed_evidence=feed_evidence(obs, verified_proof(curve)),
        reference_evidence=reference,
        at=NOW,
        **extra,
    )


@pytest.fixture
def curve():
    return fixed_curve()


@pytest.fixture
def obs(curve):
    """Measured while the curve was still valid: a correction can apply."""
    return fixed_observation(curve, at=BEFORE_EXPIRY)


@pytest.fixture
def golden_obs(curve):
    """The pre-seam golden measurement, taken after the curve expired."""
    return fixed_observation(curve)


@pytest.fixture
def proof(curve):
    return verified_proof(curve, offset_m=0.25)


class TestGoldenWithoutRecord:
    """Acceptance 1 and 11: no record, byte-identical to the pre-seam code."""

    def test_derived_sample_matches_pre_seam_fingerprint(
        self, curve, golden_obs
    ) -> None:
        verified = verified_proof(curve, offset_m=0.25)
        assumed = assumed_reference(verified)
        assert (
            derive(verified, curve, golden_obs).fingerprint == GOLDEN["derive_verified"]
        )
        assert (
            derive(assumed, curve, golden_obs).fingerprint == GOLDEN["derive_assumed"]
        )

    def test_explicit_none_equals_omitted(self, curve, obs, proof) -> None:
        assert derive(proof, curve, obs, correction=None) == derive(proof, curve, obs)

    def test_provisional_matches_pre_seam_fingerprint(self, curve, golden_obs) -> None:
        verified = verified_proof(curve, offset_m=0.25)
        assumed = assumed_reference(verified)
        assert (
            provisional(verified, curve, golden_obs).fingerprint
            == GOLDEN["provisional_verified"]
        )
        assert (
            provisional(assumed, curve, golden_obs).fingerprint
            == GOLDEN["provisional_assumed"]
        )

    def test_no_lineage_key_without_record(self, curve, obs, proof) -> None:
        assert "level_correction" not in json.loads(derive(proof, curve, obs).content)
        assert "level_correction" not in json.loads(
            provisional(proof, curve, obs).content
        )

    def test_offline_derive_unchanged(self, curve, obs) -> None:
        plain = derive_discharge([obs], curve)
        explicit = derive_discharge([obs], curve, correction=None)
        assert plain == explicit
        assert [r.value for r in plain.rows] == [hand_rated(1.5)]

    def test_inverse_unchanged(self, curve, proof) -> None:
        assert peak_level(curve, proof, None) == pytest.approx(1.5)


def peak_level(curve, reference, correction, discharge: float = 17.5):
    peak = ForecastPeak(
        quantile=PeakQuantile.MEDIAN,
        method="stored_quantile",
        discharge=discharge,
        valid_time=NOW,
        support_start=NOW,
        support_end=NOW + timedelta(days=1),
        member_count=1,
    )
    response = _convert_peak(
        peak,
        curve=curve,
        reference=reference,
        converter=RatingConverter.from_curve(curve),
        reason=None,
        as_of=NOW,
        correction=correction,
    )
    return response.water_level_equivalent


class TestSeamWithRecord:
    """Acceptance 2: with a record, each site equals apply-then-rate by hand."""

    def test_derived_sample_verified_offset_then_correction(
        self, curve, obs, proof
    ) -> None:
        record = fixed_correction(curve)  # +0.10 m
        result = derive(proof, curve, obs, correction=record)
        assert result.discharge == pytest.approx(hand_rated(1.5 + 0.25 + 0.10))

    def test_derived_sample_assumed_zero_offset(self, curve, obs, proof) -> None:
        record = fixed_correction(curve)
        result = derive(assumed_reference(proof), curve, obs, correction=record)
        assert result.discharge == pytest.approx(hand_rated(1.5 + 0.10))

    def test_derived_sample_linear_and_held_range_edge(self, curve, obs, proof) -> None:
        record = fixed_linear(curve)
        frame = 1.5 + 0.25
        expected = frame + 0.05 + 0.1 * (frame - 1.5)
        result = derive(proof, curve, obs, correction=record)
        assert result.discharge == pytest.approx(hand_rated(expected))
        held = fixed_linear(curve, range_max_m=1.6)
        result = derive(proof, curve, obs, correction=held)
        assert result.discharge == pytest.approx(
            hand_rated(frame + 0.05 + 0.1 * (1.6 - 1.5))
        )

    def test_provisional_equals_apply_then_rate(self, curve, obs, proof) -> None:
        record = fixed_correction(curve)
        result = provisional(proof, curve, obs, correction=record)
        assert result.discharge == pytest.approx(hand_rated(1.5 + 0.25 + 0.10))

    def test_offline_derive_matches_live_frame(self, curve, obs, proof) -> None:
        """Acceptance 7: same level in, same discharge out, both paths."""
        record = fixed_correction(curve)
        live = derive(proof, curve, obs, correction=record).discharge
        offline = derive_discharge(
            [obs], curve, correction=record, effective_offset_m=proof.offset_m
        )
        assert [r.value for r in offline.rows] == [live]
        no_record = derive(proof, curve, obs).discharge
        offline_plain = derive_discharge(
            [obs], curve, effective_offset_m=proof.offset_m
        )
        assert [r.value for r in offline_plain.rows] == [no_record]

    def test_record_not_covering_the_instant_changes_nothing(
        self, curve, obs, proof
    ) -> None:
        later = fixed_correction(curve, valid_from=NOW + timedelta(days=1))
        assert derive(proof, curve, obs, correction=later) == derive(proof, curve, obs)
        assert provisional(proof, curve, obs, correction=later) == provisional(
            proof, curve, obs
        )

    def test_correction_can_push_a_level_out_of_range(self, curve, obs, proof) -> None:
        record = fixed_correction(curve, offset_m=0.9, range_max_m=3.0)
        assert (
            derive_discharge(
                [obs], curve, correction=record, effective_offset_m=0.25
            ).skipped_above
            == 1
        )
        with pytest.raises(ValueError, match="range"):
            provisional(proof, curve, obs, correction=record)


class TestEvidence:
    """Acceptance 5, 6 and 11."""

    def test_derived_evidence_carries_record_and_fingerprint_changes(
        self, curve, obs, proof
    ) -> None:
        record = fixed_correction(curve)
        base = derive(proof, curve, obs)
        corrected = derive(proof, curve, obs, correction=record)
        lineage = json.loads(corrected.content)["level_correction"]
        assert lineage["record_id"] == str(record.id)
        assert lineage["method"] == "constant"
        assert lineage["offset_m"] == 0.10
        assert lineage["effective_offset_m"] == 0.25
        assert corrected.fingerprint != base.fingerprint

    def test_effective_offset_is_zero_for_assumed_reference(
        self, curve, obs, proof
    ) -> None:
        result = derive(
            assumed_reference(proof), curve, obs, correction=fixed_correction(curve)
        )
        assert (
            json.loads(result.content)["level_correction"]["effective_offset_m"] == 0.0
        )

    def test_provisional_row_carries_record_and_round_trips(
        self, curve, obs, proof
    ) -> None:
        record = fixed_correction(curve)
        result = provisional(proof, curve, obs, correction=record)
        assert json.loads(result.content)["level_correction"]["record_id"] == str(
            record.id
        )
        rebuilt = ProvisionalDischarge(
            **{
                f: getattr(result, f)
                for f in result.__dataclass_fields__  # noqa: SLF001
            }
        )
        assert rebuilt == result

    def test_provisional_rejects_wrong_offset_frame_in_lineage(
        self, curve, obs, proof
    ) -> None:
        result = provisional(proof, curve, obs, correction=fixed_correction(curve))
        document = json.loads(result.content)
        document["level_correction"]["effective_offset_m"] = 0.0
        from sapphire_flow.types.rating_reference import (
            canonical_content,
            content_digest,
        )

        content = canonical_content(document)
        with pytest.raises(ValueError, match="offset frame"):
            replace(result, content=content, fingerprint=content_digest(content))

    def test_frozen_state_survives_the_record_being_ended(
        self, curve, obs, proof
    ) -> None:
        record = fixed_correction(curve)
        frozen = frozen_correction_from_content(
            derive(proof, curve, obs, correction=record).content
        )
        assert frozen is not None and frozen.id == record.id
        ended = replace(
            record,
            valid_to=NOW - timedelta(days=1),
            ended_by="lead",
            ended_at=NOW,
            end_reason="wrong",
        )
        discharge = hand_rated(1.5 + 0.25 + 0.10)
        live_inverse = peak_level(curve, proof, record, discharge)
        frozen_inverse = peak_level(curve, proof, frozen, discharge)
        after_end = peak_level(curve, proof, frozen, discharge)
        assert live_inverse == pytest.approx(1.5)
        assert frozen_inverse == pytest.approx(1.5)
        assert after_end == frozen_inverse
        assert peak_level(curve, proof, ended, discharge) == pytest.approx(
            1.5 + 0.10
        )  # a live, ended record no longer covers the peak: it would be wrong

    def test_inverse_without_evidence_is_absent(self, curve, obs, proof) -> None:
        assert frozen_correction_from_content(derive(proof, curve, obs).content) is None

    def test_peak_inverse_boundary_follows_frozen_validity(
        self, curve, obs, proof
    ) -> None:
        record = fixed_correction(curve, valid_to=NOW)  # ends exactly at the peak
        frozen = record.freeze(0.25)
        assert not frozen.covers(NOW)
        discharge = hand_rated(1.5 + 0.25)
        assert peak_level(curve, proof, frozen, discharge) == pytest.approx(1.5)


class TestClampedResidualInverse:
    @pytest.mark.parametrize("stage", [-100.0, 100.0])
    def test_round_trip_at_plus_and_minus_four_metres(
        self, curve, stage: float
    ) -> None:
        record = fixed_linear(
            curve,
            offset_m=0.05,
            slope=0.2,
            pivot_stage_m=0.0,
            range_min_m=-100.0,
            range_max_m=100.0,
        )
        applied = apply_level_correction(stage, NOW, [record])
        assert abs(applied.value_m - stage) == pytest.approx(4.0)
        assert remove_level_correction(applied.value_m, NOW, [record]) == (
            pytest.approx(stage, abs=1e-9)
        )

    def test_frozen_matches_live_record(self, curve) -> None:
        record = fixed_linear(curve)
        frozen = record.freeze(0.0)
        for stage in (0.5, 1.2, 1.8, 3.0):
            assert frozen.residual_at(stage, NOW) == record.residual_at(stage, NOW)

    def test_evidence_round_trip(self, curve) -> None:
        frozen = fixed_linear(curve).freeze(0.25)
        assert FrozenLevelCorrection.from_evidence(frozen.to_evidence()) == frozen

    def test_evidence_with_unknown_field_is_refused(self, curve) -> None:
        document = fixed_correction(curve).freeze(0.0).to_evidence()
        document["extra"] = 1
        with pytest.raises(ValueError, match="fields"):
            FrozenLevelCorrection.from_evidence(document)


class TestCheckStacksOnProofOffset:
    """Acceptance 10."""

    def record(self) -> LevelCorrection:
        return fixed_correction(fixed_curve())

    @pytest.mark.parametrize(
        ("offset", "acknowledged"), [(0.0, False), (0.0, True), (0.25, True)]
    )
    def test_accepts(self, offset: float, acknowledged: bool) -> None:
        check_stacks_on_proof_offset(self.record(), offset, acknowledged)

    def test_refuses_unacknowledged_nonzero_offset(self) -> None:
        with pytest.raises(StacksOnProofOffsetError, match="acknowledged"):
            check_stacks_on_proof_offset(self.record(), 0.25, False)

    @pytest.mark.parametrize("acknowledged", [True, False])
    def test_refuses_unresolvable_offset(self, acknowledged: bool) -> None:
        with pytest.raises(StacksOnProofOffsetError, match="unresolved"):
            check_stacks_on_proof_offset(self.record(), None, acknowledged)


class TestExpiredCurveGap:
    """Acceptance 4."""

    def curves(self, curve):
        return [curve]

    def test_level_after_expiry_is_a_gap_not_a_stale_conversion(
        self, curve, proof
    ) -> None:
        result = select_rating_for_corrected_level(
            [curve], curve.valid_to + timedelta(seconds=1), proof
        )
        assert result == RatingGap(reason="curve_expired")

    def test_expiry_instant_itself_is_a_gap(self, curve, proof) -> None:
        assert select_rating_for_corrected_level(
            [curve], curve.valid_to, proof
        ) == RatingGap(reason="curve_expired")

    def test_valid_curve_supplies_offset_of_its_bound_proof(self, curve, proof) -> None:
        open_curve = replace(curve, valid_to=None)
        bound = replace(proof, rating_curve_id=open_curve.id, offset_m=0.25)
        result = select_rating_for_corrected_level([open_curve], NOW, bound)
        assert result == CorrectedLevelRating(curve=open_curve, effective_offset_m=0.25)

    def test_assumed_same_zero_supplies_zero(self, curve, proof) -> None:
        open_curve = replace(curve, valid_to=None)
        assumed = assumed_reference(replace(proof, rating_curve_id=open_curve.id))
        result = select_rating_for_corrected_level([open_curve], NOW, assumed)
        assert isinstance(result, CorrectedLevelRating)
        assert result.effective_offset_m == 0.0

    def test_proof_bound_to_another_curve_is_a_gap(self, curve, proof) -> None:
        open_curve = replace(curve, valid_to=None)
        other_curve = replace(open_curve, id=RatingCurveId(uuid4()))
        other = verified_proof(other_curve)
        assert select_rating_for_corrected_level([open_curve], NOW, other) == RatingGap(
            reason="proof_not_bound_to_curve"
        )

    def test_no_curve_started_yet_is_a_gap(self, curve, proof) -> None:
        assert select_rating_for_corrected_level(
            [curve], curve.valid_from - timedelta(days=1), proof
        ) == RatingGap(reason="no_eligible_curve")


class TestGapInsideTheSeam:
    """A corrected level on an expired rating is a gap at every conversion site;
    without a record the expired-rating behaviour is unchanged."""

    def test_native_derive_records_a_gap_not_a_stale_conversion(
        self, curve, golden_obs, proof
    ) -> None:
        record = fixed_correction(curve)
        result = derive(proof, curve, golden_obs, correction=record)
        assert result.discharge is None
        assert result.rejection == CORRECTION_GAP_REJECTION
        assert "level_correction" not in json.loads(result.content)
        stale = derive(proof, curve, golden_obs)
        assert stale.discharge is not None
        assert "rating_expired_at_measurement" in stale.warnings

    def test_provisional_conversion_refuses_a_gap(
        self, curve, golden_obs, proof
    ) -> None:
        with pytest.raises(RatingGapError, match="curve_expired"):
            provisional(proof, curve, golden_obs, correction=fixed_correction(curve))
        assert provisional(proof, curve, golden_obs).discharge is not None

    def test_offline_derive_counts_the_gap(self, curve, golden_obs, proof) -> None:
        derived = derive_discharge(
            [golden_obs], curve, correction=fixed_correction(curve)
        )
        assert derived.rows == [] and derived.skipped_gap == 1

    def test_measurement_before_the_curve_started_is_a_gap(self, curve) -> None:
        early = fixed_observation(curve, at=curve.valid_from - timedelta(days=1))
        record = fixed_correction(curve, valid_from=early.timestamp - timedelta(days=1))
        derived = derive_discharge([early], curve, correction=record)
        assert derived.skipped_gap == 1

    def test_non_covering_record_is_not_a_gap(self, curve, golden_obs, proof) -> None:
        later = fixed_correction(curve, valid_from=NOW + timedelta(days=1))
        assert derive(proof, curve, golden_obs, correction=later) == derive(
            proof, curve, golden_obs
        )


class TestPeakInverseIsNotUnderTheGapRule:
    """Documented decision (plan, M6a notes): the gap rule is for converting a
    MEASURED level to discharge. The forecast-peak inverse keeps its own expiry
    reporting (`rating_expired_at_peak`); it neither refuses nor hides a corrected
    equivalent. M6b decides whether to change that."""

    def test_corrected_equivalent_after_expiry_is_reported_with_the_warning(
        self, curve, proof
    ) -> None:
        peak = ForecastPeak(
            quantile=PeakQuantile.MEDIAN,
            method="stored_quantile",
            discharge=17.5,
            valid_time=NOW,
            support_start=NOW,
            support_end=NOW + timedelta(days=1),
            member_count=1,
        )
        response = _convert_peak(
            peak,
            curve=curve,
            reference=proof,
            converter=RatingConverter.from_curve(curve),
            reason=None,
            as_of=NOW,
            correction=fixed_correction(curve).freeze(0.25),
        )
        assert response.water_level_equivalent is not None
        assert "rating_expired_at_peak" in response.warnings


class TestConversionLimits:
    def test_a_record_below_the_slope_floor_is_refused_at_the_seam(
        self, curve, obs, proof
    ) -> None:
        tiny = fixed_linear(curve, slope=5e-324)
        with pytest.raises(ValueError, match="at least"):
            derive(proof, curve, obs, correction=tiny)
        with pytest.raises(ValueError, match="at least"):
            derive_discharge([obs], curve, correction=tiny)

    def test_a_pivot_beyond_the_cap_is_refused_at_the_seam(
        self, curve, obs, proof
    ) -> None:
        huge = fixed_linear(curve, pivot_stage_m=-1e308)
        with pytest.raises(ValueError, match="within"):
            derive(proof, curve, obs, correction=huge)


class TestStationBinding:
    def foreign(self, curve):
        return replace(fixed_correction(curve), station_id=StationId(uuid4()))

    def test_native_derive_refuses_another_stations_record(
        self, curve, obs, proof
    ) -> None:
        with pytest.raises(ValueError, match="different station"):
            derive(proof, curve, obs, correction=self.foreign(curve))

    def test_provisional_conversion_refuses_another_stations_record(
        self, curve, obs, proof
    ) -> None:
        with pytest.raises(ValueError, match="different station"):
            provisional(proof, curve, obs, correction=self.foreign(curve))

    def test_offline_derive_refuses_another_stations_record(self, curve, obs) -> None:
        with pytest.raises(ValueError, match="different station"):
            derive_discharge([obs], curve, correction=self.foreign(curve))

    def test_a_curve_of_another_station_is_refused_only_with_a_record(
        self, curve, obs
    ) -> None:
        foreign = replace(curve, station_id=StationId(uuid4()))
        with pytest.raises(ValueError, match="rating curve belongs"):
            derive_discharge([obs], foreign, correction=fixed_correction(curve))
        # Without a record the offline derive is exactly what it was.
        assert derive_discharge([obs], foreign).rows

    def test_a_curve_of_another_station_is_refused_even_by_a_non_covering_record(
        self, curve, obs
    ) -> None:
        foreign = replace(curve, station_id=StationId(uuid4()))
        later = fixed_correction(curve, valid_from=NOW + timedelta(days=1))
        with pytest.raises(ValueError, match="rating curve belongs"):
            derive_discharge([obs], foreign, correction=later)

    def test_evidence_freezes_the_station(self, curve, obs, proof) -> None:
        result = derive(proof, curve, obs, correction=fixed_correction(curve))
        lineage = json.loads(result.content)["level_correction"]
        assert lineage["station_id"] == str(curve.station_id)

    def test_peak_inverse_refuses_another_stations_frozen_record(
        self, curve, proof
    ) -> None:
        frozen = replace(
            fixed_correction(curve).freeze(0.25), station_id=StationId(uuid4())
        )
        assert peak_level(curve, proof, frozen, 18.5) is None


class TestFrozenFrame:
    def test_frozen_record_in_another_offset_frame_is_refused(
        self, curve, obs, proof
    ) -> None:
        frozen = fixed_correction(curve).freeze(0.0)  # applied with offset 0.0
        with pytest.raises(ValueError, match="offset frame"):
            correct_frame_level(
                1.75,
                obs.timestamp,
                frozen,
                effective_offset_m=0.25,
                station_id=curve.station_id,
                curve=curve,
            )

    def test_non_covering_frozen_record_keeps_the_reference_offset(
        self, curve, proof
    ) -> None:
        ended = replace(fixed_correction(curve).freeze(0.9), valid_to=NOW)
        assert peak_level(curve, proof, ended, 17.5) == pytest.approx(1.5)

    def test_linear_without_a_range_is_not_a_valid_frozen_record(self, curve) -> None:
        document = fixed_linear(curve).freeze(0.0).to_evidence()
        document["range_min_m"] = document["range_max_m"] = None
        with pytest.raises(ValueError, match="checked range"):
            FrozenLevelCorrection.from_evidence(document)

    def test_non_finite_feed_offset_is_refused_even_when_acknowledged(
        self, curve
    ) -> None:
        with pytest.raises(StacksOnProofOffsetError, match="unresolved"):
            check_stacks_on_proof_offset(
                fixed_correction(curve), float("nan"), acknowledged=True
            )
