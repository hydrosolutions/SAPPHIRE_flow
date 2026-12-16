"""Plan 805 A2b gate: onboarding compatibility covers secondary branches."""

from __future__ import annotations

from typing import Any

from sapphire_flow.adapters import forecast_interface as fi_boundary
from sapphire_flow.services.model_onboarding import validate_compatibility_for_unit
from sapphire_flow.types.ids import ModelId
from tests.conftest import make_station_config, make_training_unit
from tests.fakes.fake_fi_models import (
    TWO_BRANCH_PRIMARY_STEP,
    TWO_BRANCH_SECONDARY_STEP,
    RequirementOnlyFIModel,
    two_branch_fi_input_requirement,
)
from tests.fakes.fake_stores import FakeStationStore

_MODEL_ID = ModelId("two_branch")
_CANONICAL = {"discharge": "m³/s", "precip": "mm", "precip_forecast": "mm"}
_PAST = frozenset({"precip"})
_FUTURE = frozenset({"precip_forecast"})


def _adapter(
    requirement: fi_boundary.InputRequirement,
) -> fi_boundary.ForecastInterfaceAdapter:
    return fi_boundary.ForecastInterfaceAdapter(RequirementOnlyFIModel(requirement))


def _with_secondary_past_variable(
    requirement: fi_boundary.InputRequirement,
    name: str,
    unit: fi_boundary.Unit,
) -> fi_boundary.InputRequirement:
    point = fi_boundary.FISpatialRepresentation.POINT
    spec = requirement.dynamic[TWO_BRANCH_SECONDARY_STEP].data[point]
    extended = spec.model_copy(
        update={
            "past_known": {
                **spec.past_known,
                "ancillary": {
                    name: fi_boundary.PastKnownVariable(
                        lookback=7, max_nan=0, unit=unit
                    )
                },
            }
        }
    )
    requirement.dynamic[TWO_BRANCH_SECONDARY_STEP] = fi_boundary.SpatialInputSpec(
        data={point: extended}
    )
    return requirement


def _report(
    model: fi_boundary.ForecastInterfaceAdapter,
    *,
    available_past: frozenset[str] = _PAST,
    canonical: dict[str, str] | None = None,
) -> Any:
    station = make_station_config(code="TEST-001")
    stations = FakeStationStore()
    stations.store_station(station)
    return validate_compatibility_for_unit(
        model_id=_MODEL_ID,
        model=model,
        unit=make_training_unit(model_id=_MODEL_ID, station_id=station.id),
        station_store=stations,
        group_store=None,  # type: ignore[arg-type]
        available_past_features=available_past,
        available_future_features=_FUTURE,
        available_static_by_station={station.id: frozenset()},
        requested_time_step=TWO_BRANCH_PRIMARY_STEP,
        canonical_units=canonical or _CANONICAL,
    )


def test_two_branch_model_with_matching_units_and_features_is_compatible() -> None:
    report = _report(_adapter(two_branch_fi_input_requirement()))

    assert report.is_compatible


def test_secondary_branch_unit_mismatch_rejects_the_model() -> None:
    report = _report(
        _adapter(
            two_branch_fi_input_requirement(secondary_precip_unit=fi_boundary.Unit.CM)
        )
    )

    # the fake gives the daily branch's precip and precip_forecast one unit
    assert report.fi_unit_mismatches == frozenset({"precip", "precip_forecast"})
    assert not report.is_compatible


def test_secondary_branch_unit_without_canonical_mapping_is_unsupported() -> None:
    report = _report(
        _adapter(
            two_branch_fi_input_requirement(
                secondary_precip_unit=fi_boundary.Unit.MM_PER_DAY
            )
        )
    )

    assert "precip" in report.fi_unsupported_units
    assert not report.is_compatible


def test_secondary_only_variable_unknown_to_the_catalog_is_unsupported() -> None:
    requirement = _with_secondary_past_variable(
        two_branch_fi_input_requirement(), "soil_moisture", fi_boundary.Unit.PERCENT
    )

    report = _report(_adapter(requirement), available_past=_PAST | {"soil_moisture"})

    assert report.fi_unsupported_units == frozenset({"soil_moisture"})
    assert not report.is_compatible


def test_secondary_only_past_feature_missing_from_the_data_is_reported() -> None:
    requirement = _with_secondary_past_variable(
        two_branch_fi_input_requirement(), "soil_moisture", fi_boundary.Unit.PERCENT
    )

    report = _report(
        _adapter(requirement), canonical={**_CANONICAL, "soil_moisture": "%"}
    )

    assert report.missing_past_dynamic == frozenset({"soil_moisture"})
    assert not report.is_compatible


def test_secondary_only_feature_present_in_the_data_is_compatible() -> None:
    requirement = _with_secondary_past_variable(
        two_branch_fi_input_requirement(), "soil_moisture", fi_boundary.Unit.PERCENT
    )

    report = _report(
        _adapter(requirement),
        available_past=_PAST | {"soil_moisture"},
        canonical={**_CANONICAL, "soil_moisture": "%"},
    )

    assert report.is_compatible
