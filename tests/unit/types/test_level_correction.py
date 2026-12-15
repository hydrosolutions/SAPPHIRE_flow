from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest

from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import LevelCorrectionId, StationId
from sapphire_flow.types.level_correction import (
    MAX_OFFSET_M,
    MAX_RESIDUAL_M,
    FrozenLevelCorrection,
    LevelCorrection,
    RangeFlag,
    _residual,
    apply_level_correction,
    remove_level_correction,
)

T0 = ensure_utc(datetime(2026, 1, 1, tzinfo=UTC))
T1 = T0 + timedelta(days=10)


def record(**overrides: object) -> LevelCorrection:
    base: dict[str, object] = {
        "id": LevelCorrectionId(uuid4()),
        "station_id": StationId(uuid4()),
        "method": "constant",
        "offset_m": 0.10,
        "slope": 0.0,
        "pivot_stage_m": None,
        "range_min_m": 1.0,
        "range_max_m": 3.0,
        "valid_from": T0,
        "valid_to": T1,
        "basis": "estimated_from_pairs",
        "reason": "paired readings",
        "requested_by": "someone",
        "created_at": T0,
        "fit_start": T0 - timedelta(days=30),
        "fit_end": T0,
    }
    base.update(overrides)
    return LevelCorrection(**base)  # type: ignore[arg-type]


def linear(**overrides: object) -> LevelCorrection:
    return record(
        **{
            "method": "linear",
            "offset_m": 0.10,
            "slope": 0.10,
            "pivot_stage_m": 2.0,
            **overrides,
        }
    )


def surveyed(**overrides: object) -> LevelCorrection:
    return record(
        **{
            "basis": "surveyed_datum",
            "range_min_m": None,
            "range_max_m": None,
            "fit_start": None,
            "fit_end": None,
            "surveyed_by": "surveyor",
            "survey_date": date(2026, 1, 1),
            **overrides,
        }
    )


class TestApply:
    def test_no_record_is_identity(self) -> None:
        applied = apply_level_correction(2.0, T0, [])
        assert (applied.value_m, applied.record_id) == (2.0, None)
        assert applied.range_flag is RangeFlag.WITHIN

    def test_constant_adds_the_offset(self) -> None:
        rec = record()
        applied = apply_level_correction(2.0, T0, [rec])
        assert applied.value_m == pytest.approx(2.10)
        assert applied.record_id == rec.id

    def test_linear_is_offset_plus_slope_about_the_pivot(self) -> None:
        assert apply_level_correction(2.5, T0, [linear()]).value_m == pytest.approx(
            2.5 + 0.10 + 0.10 * 0.5
        )

    def test_holds_the_edge_residual_above_and_below_the_range(self) -> None:
        rec = linear()
        above = apply_level_correction(5.0, T0, [rec])
        below = apply_level_correction(0.2, T0, [rec])
        assert above.value_m == pytest.approx(5.0 + 0.10 + 0.10 * 1.0)
        assert above.range_flag is RangeFlag.ABOVE
        assert below.value_m == pytest.approx(0.2 + 0.10 + 0.10 * -1.0)
        assert below.range_flag is RangeFlag.BELOW

    def test_surveyed_datum_has_no_range_and_never_holds(self) -> None:
        applied = apply_level_correction(50.0, T0, [surveyed(offset_m=-0.3)])
        assert applied.value_m == pytest.approx(49.7)
        assert applied.range_flag is RangeFlag.WITHIN

    def test_validity_is_half_open(self) -> None:
        rec = record()
        assert apply_level_correction(2.0, T0, [rec]).record_id == rec.id
        assert apply_level_correction(2.0, T1, [rec]).record_id is None
        assert (
            apply_level_correction(2.0, T0 - timedelta(seconds=1), [rec]).value_m == 2.0
        )

    def test_an_open_ended_record_covers_the_future(self) -> None:
        rec = record(valid_to=None)
        assert apply_level_correction(2.0, T1 + timedelta(days=999), [rec]).record_id

    def test_the_residual_is_clamped(self) -> None:
        rec = linear(offset_m=1.0, slope=0.2, range_min_m=-100.0, range_max_m=100.0)
        assert apply_level_correction(50.0, T0, [rec]).value_m == pytest.approx(54.0)

    def test_two_covering_records_are_refused(self) -> None:
        with pytest.raises(ValueError, match="more than one"):
            apply_level_correction(2.0, T0, [record(), record()])


class TestRemove:
    @pytest.mark.parametrize("stage", [0.2, 1.0, 1.7, 3.0, 4.5])
    def test_round_trips_through_apply_for_linear(self, stage: float) -> None:
        rec = linear(slope=-0.2)
        corrected = apply_level_correction(stage, T0, [rec]).value_m
        assert remove_level_correction(corrected, T0, [rec]) == pytest.approx(stage)

    def test_round_trips_through_the_clamp(self) -> None:
        rec = linear(offset_m=1.0, slope=0.2, range_min_m=-100.0, range_max_m=100.0)
        corrected = apply_level_correction(50.0, T0, [rec]).value_m
        assert remove_level_correction(corrected, T0, [rec]) == pytest.approx(50.0)

    @pytest.mark.parametrize("offset", [-4.0, -3.1, 3.1, 4.0])
    def test_round_trips_a_metre_scale_offset(self, offset: float) -> None:
        rec = record(offset_m=offset)
        corrected = apply_level_correction(2.0, T0, [rec]).value_m
        assert corrected == pytest.approx(2.0 + offset)
        assert remove_level_correction(corrected, T0, [rec]) == pytest.approx(2.0)

    def test_no_record_is_identity(self) -> None:
        assert remove_level_correction(2.0, T0, []) == 2.0


class TestInvariants:
    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            ({"offset_m": 4.01}, "offset"),
            ({"offset_m": -4.01}, "offset"),
            ({"offset_m": float("nan")}, "finite"),
            ({"valid_to": T0}, "valid_to"),
            ({"slope": 0.1}, "no slope"),
            ({"range_min_m": None}, "checked range"),
            ({"range_min_m": 4.0}, "minimum exceeds"),
            ({"fit_start": None}, "fit period"),
            ({"reason": " "}, "blank"),
            ({"confirmed_by": "x"}, "together"),
            ({"ended_by": "x"}, "together"),
        ],
    )
    def test_invalid_records_are_refused(
        self, overrides: dict[str, object], message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            record(**overrides)

    @pytest.mark.parametrize("offset", [-4.0, -3.1, -1.25, 1.0, 4.0])
    def test_offsets_up_to_the_record_limit_are_accepted(self, offset: float) -> None:
        assert record(offset_m=offset).offset_m == offset

    def test_a_time_linear_end_offset_up_to_the_limit_is_accepted(self) -> None:
        assert drift(offset_end_m=-3.1).offset_end_m == -3.1

    def test_slope_above_the_limit_is_still_refused(self) -> None:
        with pytest.raises(ValueError, match="slope"):
            linear(slope=0.21)

    def test_a_metre_scale_offset_is_applied_in_full(self) -> None:
        """MAX_RESIDUAL_M is the record limit (M2d), so nothing is clamped below it."""
        assert record(offset_m=-3.1).residual_at(2.0, T0)[0] == pytest.approx(-3.1)

    def test_the_residual_limit_is_the_record_limit(self) -> None:
        assert MAX_RESIDUAL_M == MAX_OFFSET_M == 4.0

    def test_slope_bounds(self) -> None:
        with pytest.raises(ValueError, match="slope"):
            linear(slope=0.21)
        with pytest.raises(ValueError, match="slope"):
            linear(slope=-1.0)

    def test_a_tiny_slope_loads_but_cannot_be_applied(self) -> None:
        """Migration 0104 permits it, so a stored row must still load; Postgres cannot
        multiply it, so freezing (applying) it is refused."""
        tiny = linear(slope=5e-324)
        assert tiny.slope == 5e-324
        with pytest.raises(ValueError, match="at least"):
            tiny.freeze(0.0)
        assert linear(slope=1e-12).freeze(0.0).slope == 1e-12
        assert linear(slope=1e-13).slope == 1e-13

    @pytest.mark.parametrize(
        "overrides",
        [
            {"pivot_stage_m": 1e6 + 1},
            {"pivot_stage_m": -1e308},
            {"range_min_m": -1e6 - 1},
            {"range_max_m": 1e308},
        ],
    )
    def test_pivot_and_range_beyond_the_cap_load_but_cannot_be_applied(
        self, overrides: dict[str, float]
    ) -> None:
        rec = linear(**{"range_min_m": 0.0, "range_max_m": 1.0, **overrides})
        with pytest.raises(ValueError, match="within"):
            rec.freeze(0.0)
        within = linear(pivot_stage_m=1e6, range_min_m=-1e6, range_max_m=1e6)
        assert within.freeze(0.0).pivot_stage_m == 1e6

    def test_a_stage_distance_below_the_minimum_counts_as_zero(self) -> None:
        rec = linear(offset_m=0.1, slope=0.2, pivot_stage_m=2.0)
        assert rec.residual_at(2.0 + 1e-13, T0)[0] == rec.residual_at(2.0, T0)[0]
        assert rec.residual_at(2.0 + 1e-6, T0)[0] > rec.residual_at(2.0, T0)[0]

    def test_an_estimated_record_forbids_survey_fields(self) -> None:
        with pytest.raises(ValueError, match="surveyed datum only"):
            record(surveyed_by="someone")

    def test_linear_needs_a_pivot(self) -> None:
        with pytest.raises(ValueError, match="pivot"):
            linear(pivot_stage_m=None)

    def test_a_surveyed_datum_needs_survey_fields_and_no_range(self) -> None:
        with pytest.raises(ValueError, match="surveyed_by"):
            surveyed(surveyed_by=None)
        with pytest.raises(ValueError, match="no range"):
            surveyed(range_min_m=1.0, range_max_m=2.0)

    def test_records_are_frozen(self) -> None:
        with pytest.raises(AttributeError):
            record().offset_m = 0.5  # type: ignore[misc]

    def test_replace_revalidates(self) -> None:
        with pytest.raises(ValueError, match="offset"):
            replace(record(), offset_m=5.0)


def drift(**overrides: object) -> LevelCorrection:
    return record(
        **{
            "method": "linear_time",
            "offset_m": 0.10,
            "offset_end_m": 0.40,
            "range_min_m": None,
            "range_max_m": None,
            **overrides,
        }
    )


class TestLinearTime:
    def test_endpoints_midpoint_and_independence_of_stage(self) -> None:
        rec = drift()
        mid = T0 + (T1 - T0) / 2
        assert rec.residual_at(2.0, T0) == (pytest.approx(0.10), RangeFlag.WITHIN)
        assert rec.residual_at(2.0, mid)[0] == pytest.approx(0.25)
        assert rec.residual_at(-50.0, mid) == rec.residual_at(50.0, mid)
        assert rec.residual_at(2.0, T1 - timedelta(microseconds=1))[0] == (
            pytest.approx(0.40)
        )

    def test_descending_and_sign_changing_drift(self) -> None:
        down = drift(offset_m=0.4, offset_end_m=0.1)
        crossing = drift(offset_m=-0.2, offset_end_m=0.2)
        mid = T0 + (T1 - T0) / 2
        assert down.residual_at(1.0, mid)[0] == pytest.approx(0.25)
        assert crossing.residual_at(1.0, mid)[0] == pytest.approx(0.0, abs=1e-12)
        assert (
            crossing.residual_at(1.0, T0)[0]
            < 0
            < crossing.residual_at(1.0, T1 - timedelta(hours=1))[0]
        )

    def test_the_interpolation_is_pinned(self) -> None:
        """A sample where `timedelta / timedelta` and the pinned `total_seconds()`
        division differ in the last bit (the SQL side computes the latter)."""
        rec = drift(offset_m=0.1, offset_end_m=0.7)
        at = T0 + timedelta(microseconds=71999863749)
        pinned = (at - T0).total_seconds() / (T1 - T0).total_seconds()
        assert pinned != (at - T0) / (T1 - T0)
        assert rec.residual_at(0.0, at)[0] == 0.1 + (0.7 - 0.1) * pinned

    def test_the_clamp_is_a_safety_net(self) -> None:
        residual, flag = _residual(
            offset_m=0.9,
            slope=0.0,
            pivot_stage_m=None,
            range_min_m=None,
            range_max_m=None,
            stage_m=1.0,
            at=T1 - timedelta(seconds=1),
            valid_from=T0,
            valid_to=T1,
            offset_end_m=5.0,
        )
        assert (residual, flag) == (4.0, RangeFlag.WITHIN)

    def test_nothing_applies_outside_the_period(self) -> None:
        rec = drift()
        for at in (T0 - timedelta(seconds=1), T1, T1 + timedelta(days=1)):
            applied = apply_level_correction(2.0, at, [rec])
            assert (applied.value_m, applied.record_id) == (2.0, None)

    def test_the_inverse_round_trips(self) -> None:
        rec = drift()
        at = T0 + timedelta(days=3, hours=5)
        applied = apply_level_correction(2.0, at, [rec])
        assert applied.value_m == pytest.approx(2.0 + 0.1 + 0.3 * (3 + 5 / 24) / 10)
        assert remove_level_correction(applied.value_m, at, [rec]) == (
            pytest.approx(2.0, abs=1e-9)
        )

    def test_a_surveyed_time_linear_record_has_no_range(self) -> None:
        rec = surveyed(method="linear_time", offset_end_m=0.3)
        assert rec.basis == "surveyed_datum"
        with pytest.raises(ValueError, match="no stage range"):
            surveyed(
                method="linear_time", offset_end_m=0.3, range_min_m=0.0, range_max_m=1.0
            )

    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            ({"valid_to": None}, "end date"),
            ({"offset_end_m": None}, "offset_end_m"),
            ({"slope": 0.05}, "no slope or pivot"),
            ({"pivot_stage_m": 1.0}, "no slope or pivot"),
            ({"range_min_m": 1.0, "range_max_m": 2.0}, "no stage range"),
            ({"offset_end_m": 4.01}, "at most"),
            ({"offset_end_m": -4.01}, "at most"),
            ({"offset_end_m": float("nan")}, "finite"),
            ({"offset_end_m": float("inf")}, "finite"),
            ({"basis": "estimated_from_pairs", "fit_start": None}, "fit period"),
        ],
    )
    def test_matrix_rules_refuse(
        self, overrides: dict[str, object], message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            drift(**overrides)

    @pytest.mark.parametrize("method", ["constant", "linear"])
    def test_offset_end_belongs_to_time_linear_only(self, method: str) -> None:
        extra = {"slope": 0.1, "pivot_stage_m": 2.0} if method == "linear" else {}
        with pytest.raises(ValueError, match="time-linear correction only"):
            record(method=method, offset_end_m=0.2, **extra)

    def test_surveyed_linear_states_its_stage_range(self) -> None:
        ok = surveyed(
            method="linear",
            slope=0.1,
            pivot_stage_m=2.0,
            range_min_m=1.0,
            range_max_m=3.0,
        )
        assert ok.range_min_m == 1.0
        with pytest.raises(ValueError, match="checked range"):
            surveyed(method="linear", slope=0.1, pivot_stage_m=2.0)

    def test_surveyed_constant_still_has_no_range(self) -> None:
        with pytest.raises(ValueError, match="no range"):
            surveyed(range_min_m=1.0, range_max_m=2.0)


class TestLinearTimeEvidence:
    def test_twelve_fields_for_time_linear_and_eleven_otherwise(self) -> None:
        frozen = drift().freeze(0.0)
        assert frozen.offset_end_m == 0.40
        document = frozen.to_evidence()
        assert len(document) == 12 and document["offset_end_m"] == 0.40
        assert FrozenLevelCorrection.from_evidence(document) == frozen
        assert len(record().freeze(0.0).to_evidence()) == 11
        assert "offset_end_m" not in linear().freeze(0.0).to_evidence()

    def test_frozen_matches_the_live_record(self) -> None:
        rec = drift()
        at = T0 + timedelta(days=2, seconds=11)
        assert rec.freeze(0.0).residual_at(1.0, at) == rec.residual_at(1.0, at)

    @pytest.mark.parametrize(
        ("mutate", "message"),
        [
            (lambda d: d.pop("offset_end_m"), "fields"),
            (lambda d: d.update(extra=1) or d.pop("offset_end_m"), "fields"),
            (lambda d: d.update(method="constant"), "fields"),
            (lambda d: d.update(method="cubic"), "method"),
            (lambda d: d.update(offset_end_m="0.3"), "number"),
            (lambda d: d.update(valid_to=None), "end date"),
            (lambda d: d.update(slope=0.1), "slope"),
            (lambda d: d.update(pivot_stage_m=1.0), "slope or pivot"),
            (lambda d: d.update(range_min_m=0.0, range_max_m=1.0), "stage range"),
        ],
    )
    def test_strictness(self, mutate: object, message: str) -> None:
        document = drift().freeze(0.0).to_evidence()
        mutate(document)  # type: ignore[operator]
        with pytest.raises(ValueError, match=message):
            FrozenLevelCorrection.from_evidence(document)

    def test_a_constant_with_an_offset_end_field_is_refused(self) -> None:
        document = record().freeze(0.0).to_evidence()
        document["offset_end_m"] = 0.1
        with pytest.raises(ValueError, match="fields"):
            FrozenLevelCorrection.from_evidence(document)

    def test_the_slope_floor_and_caps_still_hold_for_linear(self) -> None:
        with pytest.raises(ValueError, match="at least"):
            linear(slope=1e-13, range_min_m=0.0, range_max_m=1.0).freeze(0.0)
