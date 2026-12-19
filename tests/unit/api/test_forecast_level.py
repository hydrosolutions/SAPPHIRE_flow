from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

import pytest

from sapphire_flow.api import app
from sapphire_flow.api.forecast_level import (
    DEFAULT_LEVEL_LIMITS,
    ForecastLevelReader,
    LevelForecastResponse,
    LevelPointResponse,
    get_forecast_level_reader,
    threshold_point,
)
from sapphire_flow.api.provisional_forecasts import (
    ProvisionalHeader,
    get_provisional_reader,
    rating_metadata,
)
from sapphire_flow.api.publication_gate import PublicationGate, get_publication_gate
from sapphire_flow.services.level_chain import LevelStatus
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.domain import StationThreshold
from sapphire_flow.types.enums import (
    EnsembleRepresentation,
    InterpolationMethod,
    LevelForecastMode,
    ThresholdSource,
)
from sapphire_flow.types.ids import LevelCorrectionId
from sapphire_flow.types.level_correction import LevelCorrection
from sapphire_flow.types.rating_reference import curve_snapshot
from tests.unit.api.test_forecast_peak_comparison import CurveStore, setup_reader
from tests.unit.api.test_provisional_forecasts import case
from tests.unit.services.test_forecast_peaks import AT, STATION, forecast
from tests.unit.types.test_rating_reference import assumed_reference

if TYPE_CHECKING:
    from sapphire_flow.config.provisional_rating import NativeRatingBinding

VALUES = [[1, 2, 3, 50, 60, 70, 100]]


class CorrectionStore:
    def __init__(self, records: list[LevelCorrection]) -> None:
        self.records = records

    def fetch_for_station(self, _: Any) -> list[LevelCorrection]:
        return self.records


def correction(*, confirmed: bool = True, offset: float = 0.03) -> LevelCorrection:
    t0 = ensure_utc(AT - timedelta(days=30))
    return LevelCorrection(
        id=LevelCorrectionId(uuid4()),
        station_id=STATION,
        method="constant",
        offset_m=offset,
        slope=0.0,
        pivot_stage_m=None,
        range_min_m=0.0,
        range_max_m=2.0,
        valid_from=t0,
        valid_to=None,
        basis="estimated_from_pairs",
        reason="test",
        requested_by="a",
        created_at=t0,
        confirmed_by="b" if confirmed else None,
        confirmed_at=t0 if confirmed else None,
        fit_start=t0,
        fit_end=ensure_utc(t0 + timedelta(days=1)),
    )


def level_reader(
    mode: LevelForecastMode = LevelForecastMode.ON,
    records: list[LevelCorrection] | None = None,
) -> tuple[ForecastLevelReader, NativeRatingBinding, CurveStore]:
    peak, binding, curves = setup_reader()
    stores = {**peak.stores, "level_correction_store": CorrectionStore(records or [])}
    return (
        ForecastLevelReader(mode=mode, stores=stores, bindings=(binding,)),
        binding,
        curves,
    )


def threshold(
    value: float,
    *,
    parameter: Literal["discharge", "water_level"] = "water_level",
    level: str = "High",
) -> StationThreshold:
    return StationThreshold(
        station_id=STATION,
        danger_level=level,
        parameter=parameter,
        value=value,
        source=ThresholdSource.AUTHORITY,
        created_at=AT,
        updated_at=AT,
    )


def reader_with(
    thresholds: list[StationThreshold], records: list[LevelCorrection] | None = None
) -> ForecastLevelReader:
    reader, _, _ = level_reader(records=records)
    reader.stores["station_store"].store_thresholds(thresholds)
    return reader


def read(reader: ForecastLevelReader, values: list[list[float]] = VALUES) -> Any:
    block = reader.read(forecast(values))
    assert block is not None
    return block


class TestLevelBlockValues:
    def test_worked_values_on_sensor_scale(self) -> None:
        # Table 1 m = 10, 3 m = 90 m3/s; e = 0.25: R^-1(50) = 2.0, minus e = 1.75.
        block = read(level_reader()[0])
        points = block.levels["0.5"]
        assert block.availability == "available"
        assert block.gauge_offset_m == 0.25
        assert (points[0].level_m, points[0].status) == (1.75, "in_range")
        assert block.valid_times[0] == AT
        assert block.level_scale == "sensor"

    def test_block_level_descriptors_state_the_basis_once(self) -> None:
        block = read(level_reader()[0])
        assert block.basis == "daily_mean_discharge_equivalent"
        assert block.input_correction == "not_corrected_yet"
        assert block.scale_accuracy == "up_to_correction_size"
        assert block.use == "not_for_warning_decisions"
        assert block.extrapolated_notice.startswith("EXTRAPOLATED")
        assert block.beyond_limit_notice == "outside the configured range"
        assert "note" not in block.levels["0.5"][0].model_dump()

    def test_statuses_below_in_range_and_extrapolated(self) -> None:
        block = read(level_reader()[0], [[1, 2, 3, 50, 60, 70, 100]])
        by_q = {q: pts[0] for q, pts in block.levels.items()}
        assert by_q["0.01"].status == "beyond_limit"
        assert by_q["0.01"].level_m is None
        assert by_q["0.99"].status == "extrapolated_above"
        assert by_q["0.99"].level_m == pytest.approx(3.0)
        assert by_q["0.99"].metres_above_table_top == pytest.approx(0.25)
        assert block.extrapolated is True

    def test_default_limit_is_fifty_metres_above_the_top(self) -> None:
        # 100 m3/s is 0.25 m over the top; 2090 m3/s is 50.0 m over; 2130 is beyond.
        block = read(level_reader()[0], [[1, 2, 3, 50, 60, 2090, 2130]])
        assert block.extrapolation_above_top_m == 50.0
        assert DEFAULT_LEVEL_LIMITS.above_top_m == 50.0
        assert block.levels["0.9"][0].status == "extrapolated_above"
        beyond = block.levels["0.99"][0]
        assert (beyond.level_m, beyond.status) == (None, "beyond_limit")

    def test_binding_override_replaces_the_default_limit(self) -> None:
        reader, binding, _ = level_reader()
        reader.bindings = (replace(binding, level_extrapolation_above_m=1.0),)
        block = read(reader, [[1, 2, 3, 50, 60, 70, 400]])
        assert block.extrapolation_above_top_m == 1.0
        point = block.levels["0.99"][0]
        assert (point.level_m, point.status) == (None, "beyond_limit")

    def test_below_fraction_comes_from_the_reader(self) -> None:
        reader, _, _ = level_reader()
        reader.limits = replace(reader.limits, below_bottom_discharge_fraction=0.1)
        block = read(reader, [[1, 2, 3, 50, 60, 70, 100]])
        assert block.extrapolation_below_bottom_discharge_fraction == 0.1
        assert block.levels["0.01"][0].status == "extrapolated_below"

    def test_assumed_same_zero_uses_no_offset(self) -> None:
        reader, binding, _ = level_reader()
        reader.bindings = (
            replace(binding, reference=assumed_reference(binding.reference)),
        )
        block = read(reader)
        assert block.gauge_offset_m == 0.0
        assert block.levels["0.5"][0].level_m == 2.0

    def test_status_names_match_the_levelstatus_enum(self) -> None:
        from typing import get_args

        from sapphire_flow.api.forecast_level import LevelPointStatus

        assert set(get_args(LevelPointStatus)) == {s.value for s in LevelStatus}


class TestCorrectionIsInformationOnly:
    def test_confirmed_correction_is_shown_and_does_not_change_the_level(self) -> None:
        plain = read(level_reader()[0])
        record = correction()
        shown = read(level_reader(records=[record])[0])
        assert shown.correction is not None
        assert shown.correction.id == str(record.id)
        assert shown.correction.offset_m == 0.03
        assert shown.correction.used_for_model_input is False
        assert {
            q: [(p.level_m, p.status) for p in pts] for q, pts in shown.levels.items()
        } == {
            q: [(p.level_m, p.status) for p in pts] for q, pts in plain.levels.items()
        }

    def test_unconfirmed_correction_is_ignored(self) -> None:
        block = read(level_reader(records=[correction(confirmed=False)])[0])
        assert block.correction is None

    def test_level_above_the_checked_range_is_flagged(self) -> None:
        block = read(level_reader(records=[correction()])[0])
        flags = {q: p[0].above_paired_range for q, p in block.levels.items()}
        # frame level of the 100 m3/s quantile is 3.25 m, above the 2.0 m range top
        assert flags["0.99"] is True
        assert flags["0.5"] is False


class TestPairedRange:
    def test_inside_and_above_for_a_stage_range_correction(self) -> None:
        block = read(level_reader(records=[correction()])[0])
        assert block.levels["0.5"][0].paired_range == "inside"
        assert block.levels["0.99"][0].paired_range == "above"
        assert block.levels["0.99"][0].above_paired_range is True

    def test_no_range_value_when_no_level_or_no_correction(self) -> None:
        with_correction = read(level_reader(records=[correction()])[0])
        assert with_correction.levels["0.01"][0].paired_range is None
        assert read(level_reader()[0]).levels["0.5"][0].paired_range is None

    def test_time_linear_correction_is_not_evaluated(self) -> None:
        drift = replace(
            correction(),
            method="linear_time",
            range_min_m=None,
            range_max_m=None,
            valid_to=ensure_utc(AT + timedelta(days=30)),
            offset_end_m=0.06,
            fit_start=None,
            fit_end=None,
            basis="surveyed_datum",
            surveyed_by="s",
            survey_date=AT.date(),
        )
        block = read(level_reader(records=[drift])[0])
        ranges = {p[0].paired_range for p in block.levels.values() if p[0].level_m}
        assert ranges == {"not_evaluated"}

    def test_surveyed_correction_is_not_evaluated(self) -> None:
        surveyed = replace(
            correction(),
            basis="surveyed_datum",
            surveyed_by="s",
            survey_date=AT.date(),
            fit_start=None,
            fit_end=None,
            range_min_m=None,
            range_max_m=None,
        )
        block = read(level_reader(records=[surveyed])[0])
        assert block.levels["0.99"][0].paired_range == "not_evaluated"


class TestCorrectionAmbiguous:
    def test_two_overlapping_confirmed_corrections_are_flagged(self) -> None:
        block = read(level_reader(records=[correction(), correction(offset=0.05)])[0])
        assert block.correction is None
        assert block.correction_ambiguous is True
        assert block.correction_note is not None
        assert "correction ambiguous" in block.correction_note
        assert block.levels["0.5"][0].level_m == 1.75

    def test_single_correction_is_not_ambiguous(self) -> None:
        block = read(level_reader(records=[correction()])[0])
        assert block.correction_ambiguous is False
        assert block.correction_note is None


class TestThresholdsOnBothScales:
    def test_level_threshold_is_converted_forward_and_compared_on_both(self) -> None:
        # T = 1.75 m sensor scale: R(1.75 + 0.25) = R(2.0) = 50 m3/s.
        block = read(reader_with([threshold(1.75)]))
        (item,) = block.thresholds
        assert (item.parameter, item.units, item.value) == ("water_level", "m", 1.75)
        assert item.level_m == 1.75
        assert item.discharge_m3s == pytest.approx(50.0)
        assert item.conversion_status == "in_range"
        # quantile 0.75 -> 60 m3/s (2.25 m), 0.5 -> 50 m3/s (1.75 m: not strictly over)
        high, median = item.points["0.75"][0], item.points["0.5"][0]
        assert (high.discharge_exceeded, high.level_exceeded) == (True, True)
        assert (median.discharge_exceeded, median.level_exceeded) == (False, False)
        assert block.thresholds_disagree is False

    def test_discharge_threshold_shows_its_level_equivalent(self) -> None:
        block = read(reader_with([threshold(50.0, parameter="discharge")]))
        (item,) = block.thresholds
        assert item.units == "m3/s"
        assert item.discharge_m3s == 50.0
        assert item.level_m == pytest.approx(1.75)
        assert item.points["0.75"][0].level_exceeded is True

    def test_value_without_a_level_is_not_evaluated_on_the_level_scale(self) -> None:
        block = read(reader_with([threshold(1.75)]))
        (item,) = block.thresholds
        below = item.points["0.01"][0]  # 1 m3/s: beyond the configured limit
        assert below.level_exceeded is None
        assert below.discharge_exceeded is False
        assert below.thresholds_disagree is False

    def test_nonfinite_threshold_is_not_convertible(self) -> None:
        block = read(reader_with([threshold(float("inf"))]))
        (item,) = block.thresholds
        assert item.conversion_status == "not_convertible"
        assert item.discharge_m3s is None
        assert item.points["0.5"][0].discharge_exceeded is None

    def test_negative_extrapolated_discharge_is_not_convertible(self) -> None:
        block = read(reader_with([threshold(-100.0)]))
        assert block.thresholds[0].conversion_status == "not_convertible"

    def test_thresholds_are_sorted_and_listed_once_each(self) -> None:
        block = read(
            reader_with([threshold(3.0, level="Warning"), threshold(2.0, level="High")])
        )
        assert [t.danger_level for t in block.thresholds] == ["High", "Warning"]

    def test_no_thresholds_gives_an_empty_list(self) -> None:
        block = read(level_reader()[0])
        assert block.thresholds == []
        assert block.thresholds_disagree is False

    def test_block_states_basis_and_that_neither_scale_governs(self) -> None:
        block = read(level_reader()[0])
        assert block.thresholds_basis == "current_thresholds"
        assert block.use == "not_for_warning_decisions"
        assert "neither governs" in block.thresholds_notice

    def test_unavailable_block_has_no_thresholds(self) -> None:
        reader, _, curves = level_reader()
        curves.curve = None
        block = reader.read(forecast(VALUES))
        assert block is not None
        assert block.availability == "unavailable"
        assert block.thresholds == []


class TestThresholdDisagreement:
    def _point(self, level: float | None) -> LevelPointResponse:
        return LevelPointResponse(
            level_m=level, status="in_range" if level is not None else "beyond_limit"
        )

    def test_flag_is_set_when_the_two_scales_differ(self) -> None:
        point = threshold_point(60.0, self._point(1.0), 50.0, 1.75)
        assert (point.discharge_exceeded, point.level_exceeded) == (True, False)
        assert point.thresholds_disagree is True

    def test_flag_is_clear_when_they_agree_or_one_is_unknown(self) -> None:
        agree = threshold_point(60.0, self._point(2.0), 50.0, 1.75)
        unknown = threshold_point(60.0, self._point(None), 50.0, 1.75)
        assert agree.thresholds_disagree is False
        assert unknown.thresholds_disagree is False

    def test_equal_values_are_not_exceeded(self) -> None:
        point = threshold_point(50.0, self._point(1.75), 50.0, 1.75)
        assert (point.discharge_exceeded, point.level_exceeded) == (False, False)

    def test_block_flag_is_the_or_of_the_threshold_flags(self) -> None:
        block = read(reader_with([threshold(1.75)]))
        item = block.thresholds[0]
        assert block.thresholds_disagree == item.thresholds_disagree


class TestLookupRule:
    def test_mode_off_gives_no_block(self) -> None:
        reader, _, curves = level_reader(LevelForecastMode.OFF)
        assert reader.read(forecast(VALUES)) is None
        assert curves.reads == 0

    def test_no_binding_gives_no_block(self) -> None:
        reader, _, _ = level_reader()
        reader.bindings = ()
        assert reader.read(forecast(VALUES)) is None

    def test_ambiguous_binding_gives_reason(self) -> None:
        reader, binding, _ = level_reader()
        reader.bindings = (binding, binding)
        block = read(reader)
        assert block.availability == "unavailable"
        assert block.unavailable_reason == "reference_ambiguous"
        assert block.levels == {}

    def test_dated_selection_binding_gives_reason_and_reads_no_curve(self) -> None:
        reader, binding, curves = level_reader()
        reader.bindings = (replace(binding, dated_selection=True),)
        assert read(reader).unavailable_reason == "dated_selection"
        assert curves.reads == 0

    def test_member_forecasts_are_not_converted(self) -> None:
        reader, _, curves = level_reader()
        block = reader.read(
            forecast([[1, 2, 3, 4, 5]], representation=EnsembleRepresentation.MEMBERS)
        )
        assert block is not None
        assert block.unavailable_reason == "member_forecast"
        assert block.notice == "level not available for member forecasts"
        assert curves.reads == 0

    def test_missing_curve(self) -> None:
        reader, _, curves = level_reader()
        curves.curve = None
        assert read(reader).unavailable_reason == "curve_missing"

    def test_changed_curve(self) -> None:
        reader, _, curves = level_reader()
        curves.curve = replace(curves.curve, created_at=AT)
        block = read(reader)
        assert block.unavailable_reason == "curve_changed"
        assert block.levels == {}

    def test_scope_mismatch(self) -> None:
        reader, binding, _ = level_reader()
        reader.bindings = (replace(binding, station_code="different"),)
        assert read(reader).unavailable_reason == "reference_scope_mismatch"

    def test_reference_from_the_future(self) -> None:
        reader, binding, _ = level_reader()
        later = ensure_utc(AT + timedelta(seconds=1))
        reader.bindings = (
            replace(binding, reference=replace(binding.reference, verified_at=later)),
        )
        assert read(reader).unavailable_reason == "reference_from_future"

    def test_log_linear_table_is_unsupported(self) -> None:
        reader, binding, curves = level_reader()
        curves.curve = replace(
            curves.curve, interpolation=InterpolationMethod.LOG_LINEAR
        )
        reader.bindings = (
            replace(
                binding,
                reference=replace(
                    binding.reference, curve=curve_snapshot(curves.curve)
                ),
            ),
        )
        assert read(reader).unavailable_reason == "unsupported_interpolation"

    @pytest.mark.parametrize(
        "valid_from,valid_to,reason",
        [
            (AT, AT, "curve_expired_at_issue"),
            (ensure_utc(AT + timedelta(days=1)), None, "curve_not_yet_valid"),
        ],
    )
    def test_curve_not_valid_at_issue(
        self, valid_from: Any, valid_to: Any, reason: str
    ) -> None:
        reader, binding, curves = level_reader()
        curves.curve = replace(curves.curve, valid_from=valid_from, valid_to=valid_to)
        reader.bindings = (
            replace(
                binding,
                reference=replace(
                    binding.reference,
                    curve=curve_snapshot(curves.curve),
                    verified_at=AT,
                ),
            ),
        )
        block = read(reader)
        assert block.unavailable_reason == reason
        assert block.levels == {}

    def test_curve_is_fetched_by_id_once(self) -> None:
        reader, _, curves = level_reader()
        read(reader, VALUES * 30)
        assert curves.reads == 1

    def test_non_discharge_forecast_gets_no_block(self) -> None:
        reader, _, _ = level_reader()
        item = forecast(VALUES)
        item = replace(item, ensemble=replace(item.ensemble, parameter="water_level"))
        assert reader.read(item) is None


def _body(response: Any) -> dict[str, Any]:
    return json.loads(response.content)


class TestDetailRoutesGolden:
    def _standard(
        self, client: Any, fake_stores: dict[str, Any], mode: LevelForecastMode
    ) -> dict[str, Any]:
        reader, _, _ = level_reader(mode)
        fake_stores["station_store"].store_station(
            reader.stores["station_store"].fetch_station(STATION)
        )
        item = forecast(VALUES)
        fake_stores["forecast_store"].store_forecast(item)
        app.dependency_overrides[get_forecast_level_reader] = lambda: reader
        app.dependency_overrides[get_publication_gate] = lambda: PublicationGate(
            active_tenant_ids=frozenset()
        )
        response = client.get(f"/api/v1/forecasts/{item.id}")
        assert response.status_code == 200
        return _body(response)

    def test_standard_detail_unchanged_apart_from_the_new_key(
        self, client: Any, fake_stores: dict[str, Any]
    ) -> None:
        off = self._standard(client, fake_stores, LevelForecastMode.OFF)
        on = self._standard(client, fake_stores, LevelForecastMode.ON)
        assert off["level_forecast"] is None
        assert on["level_forecast"]["availability"] == "available"
        off.pop("level_forecast")
        on.pop("level_forecast")
        assert json.dumps(on, sort_keys=True) == json.dumps(off, sort_keys=True)

    def test_standard_block_validates_against_its_schema(
        self, client: Any, fake_stores: dict[str, Any]
    ) -> None:
        on = self._standard(client, fake_stores, LevelForecastMode.ON)
        assert LevelForecastResponse.model_validate(on["level_forecast"])

    def _provisional(
        self,
        client: Any,
        fake_stores: dict[str, Any],
        mode: LevelForecastMode,
        original: Any,
        row: dict[str, Any],
        thresholds: list[StationThreshold] | None = None,
    ) -> dict[str, Any]:
        reader, binding, _ = level_reader(mode)
        if thresholds:
            reader.stores["station_store"].store_thresholds(thresholds)
            fake_stores["station_store"].store_thresholds(thresholds)
        source = forecast(VALUES)
        item = replace(
            original,
            station_id=STATION,
            model_id=next(iter(binding.model_ids)),
            representation=EnsembleRepresentation.QUANTILES,
            ensemble=replace(source.ensemble, model_id=next(iter(binding.model_ids))),
            issued_at=AT,
        )
        metadata = rating_metadata(ProvisionalHeader.from_row(row), item.input_lineage)

        class ProvisionalReader:
            store = fake_stores["forecast_store"]

            def detail(self, _: Any) -> Any:
                return item, metadata

        app.dependency_overrides[get_provisional_reader] = ProvisionalReader
        app.dependency_overrides[get_forecast_level_reader] = lambda: reader
        response = client.get(
            f"/api/v1/forecasts/{UUID(int=5)}?data_use=provisional_rating"
        )
        assert response.status_code == 200
        return _body(response)

    def test_provisional_detail_unchanged_apart_from_the_new_key(
        self, client: Any, fake_stores: dict[str, Any]
    ) -> None:
        original, row, _ = case()
        off = self._provisional(
            client, fake_stores, LevelForecastMode.OFF, original, row
        )
        on = self._provisional(client, fake_stores, LevelForecastMode.ON, original, row)
        assert off["level_forecast"] is None
        assert on["level_forecast"]["availability"] == "available"
        assert on["level_forecast"]["levels"]["0.5"][0]["level_m"] == 1.75
        off.pop("level_forecast")
        on.pop("level_forecast")
        assert json.dumps(on, sort_keys=True) == json.dumps(off, sort_keys=True)

    def test_default_dependency_is_off_without_config(
        self, client: Any, fake_stores: dict[str, Any]
    ) -> None:
        item = forecast(VALUES)
        fake_stores["forecast_store"].store_forecast(item)
        response = client.get(f"/api/v1/forecasts/{item.id}")
        assert _body(response)["level_forecast"] is None

    def test_old_peak_comparison_is_unchanged_by_the_new_thresholds(
        self, client: Any, fake_stores: dict[str, Any]
    ) -> None:
        original, row, _ = case()
        limits = [threshold(1.75), threshold(50.0, parameter="discharge", level="Q")]
        off = self._provisional(
            client, fake_stores, LevelForecastMode.OFF, original, row, limits
        )
        on = self._provisional(
            client, fake_stores, LevelForecastMode.ON, original, row, limits
        )
        assert len(on["level_forecast"]["thresholds"]) == 2
        assert on["peak_water_level_comparison"] == off["peak_water_level_comparison"]
        off.pop("level_forecast")
        on.pop("level_forecast")
        assert json.dumps(on, sort_keys=True) == json.dumps(off, sort_keys=True)


class TestConfiguration:
    def test_reader_from_a_real_deployment_config_reads_a_level_block(self) -> None:
        from dataclasses import asdict

        from sapphire_flow.config.deployment import DeploymentConfig
        from sapphire_flow.config.provisional_rating import ProvisionalRatingConfig
        from sapphire_flow.types.rating_reference import canonical_content

        peak, binding, _ = setup_reader()
        station = peak.stores["station_store"].fetch_station(STATION)
        config = DeploymentConfig(
            max_retention_days=3650,
            level_forecast_mode=LevelForecastMode.ON,
            level_extrapolation_above_m=0.1,
            provisional_ratings=(
                ProvisionalRatingConfig(
                    tenant_id=station.tenant_id,
                    station_id=STATION,
                    station_code=station.code,
                    model_ids=tuple(str(m) for m in binding.model_ids),
                    reference_content=canonical_content(asdict(binding.reference)),
                    reconciliation_days=7,
                    custody_start=ensure_utc(AT - timedelta(days=30)),
                    custody_end=ensure_utc(AT + timedelta(days=30)),
                    custody_reference="fixture custody",
                ),
            ),
        )
        reader = get_forecast_level_reader(
            {**peak.stores, "level_correction_store": CorrectionStore([])}, config
        )
        assert [b.station_id for b in reader.bindings] == [STATION]
        block = read(reader)
        assert block.availability == "available"
        assert block.levels["0.5"][0].level_m == 1.75
        # 0.25 m over the table top exceeds the configured 0.1 m limit
        assert block.extrapolation_above_top_m == 0.1
        assert block.levels["0.99"][0].status == "beyond_limit"

    def test_mode_off_deployment_config_wires_no_bindings(self) -> None:
        from sapphire_flow.config.deployment import DeploymentConfig

        reader = get_forecast_level_reader(
            {}, DeploymentConfig(max_retention_days=3650)
        )
        assert reader.mode is LevelForecastMode.OFF
        assert reader.bindings == ()

    def test_deployment_defaults(self) -> None:
        from sapphire_flow.config.deployment import DeploymentConfig

        config = DeploymentConfig(max_retention_days=3650)
        assert config.level_forecast_mode is LevelForecastMode.OFF
        assert config.level_extrapolation_above_m == 50.0
        assert config.level_extrapolation_below_fraction == 0.5

    def test_reader_takes_limits_and_mode_from_the_deployment(self) -> None:
        from sapphire_flow.config.deployment import DeploymentConfig

        config = DeploymentConfig(
            max_retention_days=3650,
            level_forecast_mode=LevelForecastMode.ON,
            level_extrapolation_above_m=12.5,
            level_extrapolation_below_fraction=0.25,
        )
        reader = get_forecast_level_reader({}, config)
        assert reader.mode is LevelForecastMode.ON
        assert reader.limits.above_top_m == 12.5
        assert reader.limits.below_bottom_discharge_fraction == 0.25
        assert get_forecast_level_reader({}, None).mode is LevelForecastMode.OFF

    def test_binding_override_is_a_config_field_defaulting_to_none(self) -> None:
        from sapphire_flow.config.provisional_rating import ProvisionalRatingConfig

        assert "level_extrapolation_above_m" in ProvisionalRatingConfig.model_fields
        _, binding, _ = setup_reader()
        assert binding.level_extrapolation_above_m is None
