from __future__ import annotations

from datetime import timedelta

import pytest

from sapphire_flow.adapters import forecast_interface as fi_boundary
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.types.model import BranchRequirement
from sapphire_flow.types.time_grid import ModelTimeGrid, PeriodLabel, TimeGrid
from tests.fakes.fake_fi_models import (
    TWO_BRANCH_PRIMARY_STEP,
    TWO_BRANCH_SECONDARY_STEP,
    RequirementOnlyFIModel,
    two_branch_fi_input_requirement,
)


def _adapter(
    requirement: fi_boundary.InputRequirement,
) -> fi_boundary.ForecastInterfaceAdapter:
    return fi_boundary.ForecastInterfaceAdapter(RequirementOnlyFIModel(requirement))


class TestTwoBranchProjection:
    def test_constructs_with_finest_future_forced_step_as_primary(self) -> None:
        adapter = _adapter(two_branch_fi_input_requirement())

        assert adapter.data_requirements.supported_time_steps == frozenset(
            {TWO_BRANCH_PRIMARY_STEP}
        )

    def test_primary_requirements_equal_single_branch_model_with_same_primary(
        self,
    ) -> None:
        two = _adapter(two_branch_fi_input_requirement())
        one = _adapter(two_branch_fi_input_requirement(primary_only=True))

        assert two.data_requirements == one.data_requirements
        assert two.data_requirements.lookback_steps == 56
        assert two.data_requirements.forecast_horizon_steps == 24

    def test_secondary_branch_is_projected_separately(self) -> None:
        adapter = _adapter(two_branch_fi_input_requirement())

        (branch,) = adapter.secondary_branches
        assert isinstance(branch, BranchRequirement)
        assert branch.time_step == TWO_BRANCH_SECONDARY_STEP
        assert branch.lookback_steps == 210
        assert branch.forecast_horizon_steps == 4
        assert branch.past_dynamic_features == frozenset({"precip"})
        assert branch.future_dynamic_features == frozenset({"precip_forecast"})
        assert branch.required_past_targets == frozenset({"discharge"})
        assert dict(branch.declared_lookbacks) == {"discharge": 210, "precip": 210}
        assert dict(branch.max_nan) == {
            "discharge": 0,
            "precip": 1,
            "precip_forecast": 0,
        }
        assert dict(branch.declared_units)["precip"] == "mm"

    def test_single_branch_model_has_no_secondary_branches(self) -> None:
        adapter = _adapter(two_branch_fi_input_requirement(primary_only=True))

        assert adapter.secondary_branches == ()

    def test_each_branch_carries_its_own_time_grid(self) -> None:
        adapter = _adapter(two_branch_fi_input_requirement(anchored=True))

        assert adapter.data_requirements.time_grid == ModelTimeGrid(
            grid=TimeGrid(step=TWO_BRANCH_PRIMARY_STEP, phase=timedelta(0)),
            label=PeriodLabel.START,
        )
        (branch,) = adapter.secondary_branches
        assert branch.time_grid == ModelTimeGrid(
            grid=TimeGrid(step=TWO_BRANCH_SECONDARY_STEP, phase=timedelta(0)),
            label=PeriodLabel.START,
        )

    def test_past_only_branch_beside_two_future_forced_ones_is_secondary(self) -> None:
        requirement = two_branch_fi_input_requirement()
        hourly = fi_boundary.DynamicInputSpec(
            past_known={
                "obs": {
                    "precip": fi_boundary.PastKnownVariable(
                        lookback=336, max_nan=2, unit=fi_boundary.Unit.CM
                    )
                }
            }
        )
        requirement.dynamic[timedelta(hours=1)] = fi_boundary.SpatialInputSpec(
            data={fi_boundary.FISpatialRepresentation.POINT: hourly}
        )

        adapter = _adapter(requirement)

        assert adapter.data_requirements.supported_time_steps == frozenset(
            {TWO_BRANCH_PRIMARY_STEP}
        )
        hourly_branch, daily_branch = adapter.secondary_branches
        assert daily_branch.time_step == TWO_BRANCH_SECONDARY_STEP
        assert hourly_branch.time_step == timedelta(hours=1)
        assert hourly_branch.lookback_steps == 336
        assert hourly_branch.forecast_horizon_steps is None
        assert hourly_branch.future_dynamic_features == frozenset()
        assert dict(hourly_branch.declared_units) == {"precip": "cm"}
        assert dict(hourly_branch.max_nan) == {"precip": 2}


class TestPerBranchConflictChecks:
    def test_unit_difference_across_branches_does_not_raise(self) -> None:
        adapter = _adapter(
            two_branch_fi_input_requirement(secondary_precip_unit=fi_boundary.Unit.CM)
        )

        assert adapter.declared_units()["precip"] == "mm"
        (branch,) = adapter.secondary_branches
        assert dict(branch.declared_units)["precip"] == "cm"

    def test_flattened_tolerances_and_units_cover_the_primary_branch_only(
        self,
    ) -> None:
        adapter = _adapter(
            two_branch_fi_input_requirement(secondary_precip_unit=fi_boundary.Unit.CM)
        )

        assert adapter.max_nan_tolerances() == {
            "discharge": 0,
            "precip": 1,
            "precip_forecast": 0,
        }

    def test_unit_conflict_inside_the_primary_branch_still_raises(self) -> None:
        requirement = two_branch_fi_input_requirement()
        primary = requirement.dynamic[TWO_BRANCH_PRIMARY_STEP]
        spec = primary.data[fi_boundary.FISpatialRepresentation.POINT]
        conflicting = spec.model_copy(
            update={
                "past_known": {
                    **spec.past_known,
                    "radar": {
                        "precip": fi_boundary.PastKnownVariable(
                            lookback=3, max_nan=1, unit=fi_boundary.Unit.CM
                        )
                    },
                }
            }
        )
        requirement.dynamic[TWO_BRANCH_PRIMARY_STEP] = fi_boundary.SpatialInputSpec(
            data={fi_boundary.FISpatialRepresentation.POINT: conflicting}
        )

        with pytest.raises(ConfigurationError, match="conflicting"):
            _adapter(requirement).declared_units()

    def test_unit_conflict_inside_a_secondary_branch_raises_at_construction(
        self,
    ) -> None:
        requirement = two_branch_fi_input_requirement()
        secondary = requirement.dynamic[TWO_BRANCH_SECONDARY_STEP]
        spec = secondary.data[fi_boundary.FISpatialRepresentation.POINT]
        conflicting = spec.model_copy(
            update={
                "past_known": {
                    **spec.past_known,
                    "radar": {
                        "precip": fi_boundary.PastKnownVariable(
                            lookback=3, max_nan=1, unit=fi_boundary.Unit.CM
                        )
                    },
                }
            }
        )
        requirement.dynamic[TWO_BRANCH_SECONDARY_STEP] = fi_boundary.SpatialInputSpec(
            data={fi_boundary.FISpatialRepresentation.POINT: conflicting}
        )

        with pytest.raises(ConfigurationError, match="conflicting"):
            _adapter(requirement)

    def test_aggregation_difference_across_branches_does_not_raise(self) -> None:
        requirement = two_branch_fi_input_requirement()
        for step, method in (
            (TWO_BRANCH_PRIMARY_STEP, fi_boundary.FIAggregationMethod.MEAN),
            (TWO_BRANCH_SECONDARY_STEP, fi_boundary.FIAggregationMethod.SUM),
        ):
            spec = requirement.dynamic[step].data[
                fi_boundary.FISpatialRepresentation.POINT
            ]
            past = {
                product: {
                    name: var.model_copy(update={"aggregation": method})
                    if name == "precip"
                    else var
                    for name, var in variables.items()
                }
                for product, variables in spec.past_known.items()
            }
            requirement.dynamic[step] = fi_boundary.SpatialInputSpec(
                data={
                    fi_boundary.FISpatialRepresentation.POINT: spec.model_copy(
                        update={"past_known": past}
                    )
                }
            )

        adapter = _adapter(requirement)

        assert dict(adapter.data_requirements.declared_aggregations) == {
            "precip": fi_boundary.fi_aggregation_to_canonical(
                fi_boundary.FIAggregationMethod.MEAN
            )
        }
        (branch,) = adapter.secondary_branches
        assert dict(branch.declared_aggregations) == {
            "precip": fi_boundary.fi_aggregation_to_canonical(
                fi_boundary.FIAggregationMethod.SUM
            )
        }
