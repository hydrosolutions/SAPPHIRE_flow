"""Plan 805 A2c: member-suffixed (``name_<k>``) future columns reach a group
model, on the primary and the secondary branch.

The ``name_k`` layout is a SAP3 convention pending ForecastInterface issue #2.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

import polars as pl
import pytest
import structlog

from sapphire_flow.adapters import forecast_interface as fi_boundary
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.models.aquacast._shim import _split_members
from sapphire_flow.types.enums import ForcingRoute
from sapphire_flow.types.group_input import GroupMemberInputReason
from tests.fakes.fake_fi_models import (
    TWO_BRANCH_PRIMARY_STEP,
    TWO_BRANCH_SECONDARY_STEP,
    two_branch_fi_input_requirement,
)
from tests.unit.adapters.test_forecast_interface_adapter_delivery import (
    _CODES,
    _SID_A,
    _SID_B,
    TwoBranchRecordingModel,
    _branch_data,
    _group_inputs,
    _primary,
    _secondary,
    _station_data,
    _station_inputs,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sapphire_flow.types.model import BranchFrames, GroupModelInputs

_NAME = "precip_forecast"
_ALL = tuple(range(21))


def _ensemble_requirement(*, max_nan: int = 0) -> fi_boundary.InputRequirement:
    requirement = two_branch_fi_input_requirement()
    for step, spatial in requirement.dynamic.items():
        spec = spatial.data[fi_boundary.FISpatialRepresentation.POINT]
        variable = spec.future_known["nwp"][_NAME].model_copy(
            update={
                "ensemble_mode": fi_boundary.FIEnsembleMode.ENSEMBLE,
                "max_nan": max_nan,
            }
        )
        requirement.dynamic[step] = fi_boundary.SpatialInputSpec(
            data={
                fi_boundary.FISpatialRepresentation.POINT: spec.model_copy(
                    update={"future_known": {"nwp": {_NAME: variable}}}
                )
            }
        )
    return requirement


def _adapter(
    scope: fi_boundary.FIArtifactScope = fi_boundary.FIArtifactScope.GROUP,
    *,
    max_nan: int = 0,
) -> tuple[fi_boundary.ForecastInterfaceAdapter, TwoBranchRecordingModel]:
    model = TwoBranchRecordingModel(scope)
    model.input_requirement = _ensemble_requirement(max_nan=max_nan)
    adapter = fi_boundary.ForecastInterfaceAdapter(
        model, station_code_resolver=lambda sid: _CODES[sid]
    )
    return adapter, model


def _members(frame: pl.DataFrame, members: Iterable[int]) -> pl.DataFrame:
    """Replace the bare future column by ``name_<k>`` columns (value + k)."""
    return frame.with_columns(
        *((pl.col(_NAME) + float(k)).alias(f"{_NAME}_{k}") for k in members)
    ).drop(_NAME)


def _member_secondary(marker: float, members: Iterable[int] = _ALL) -> BranchFrames:
    branch = _secondary(marker)
    return replace(branch, future_dynamic=_members(branch.future_dynamic, members))


def _member_group(members: Iterable[int] = _ALL) -> GroupModelInputs:
    members = tuple(members)
    base = _group_inputs(
        {
            _SID_A: _member_secondary(100.0, members),
            _SID_B: _member_secondary(101.0, members),
        }
    )
    return replace(base, future_dynamic=_members(base.future_dynamic, members))


def _future_columns(
    model: TwoBranchRecordingModel, code: str, step: timedelta
) -> list[str]:
    assert model.received is not None
    data = _branch_data(model.received, code, step)
    return data.future_known["nwp"][_NAME].data.columns


def _member_names(members: Iterable[int]) -> list[str]:
    return [f"{_NAME}_{k}" for k in members]


class TestMemberColumnsAreDelivered:
    def test_group_batch_delivers_member_columns_on_both_branches(self) -> None:
        adapter, model = _adapter()

        forecasts = adapter.predict_batch(
            b"artifact", _member_group(), random.Random(1)
        )

        assert set(forecasts) == {_SID_A, _SID_B}
        for code in _CODES.values():
            for step in (TWO_BRANCH_PRIMARY_STEP, TWO_BRANCH_SECONDARY_STEP):
                assert _future_columns(model, code, step) == [
                    "datetime",
                    *_member_names(_ALL),
                ]

    def test_station_predict_delivers_member_columns_on_both_branches(self) -> None:
        adapter, model = _adapter(fi_boundary.FIArtifactScope.STATION)
        primary = _primary(1.0)
        data = replace(
            _station_data(secondary=(_member_secondary(100.0),)),
            future_dynamic=_members(primary.future_dynamic, _ALL),
        )

        adapter.predict(b"artifact", _station_inputs(data), random.Random(1))

        (code,) = (model.received or pytest.fail("no inputs")).stations
        for step in (TWO_BRANCH_PRIMARY_STEP, TWO_BRANCH_SECONDARY_STEP):
            assert _future_columns(model, code, step) == [
                "datetime",
                *_member_names(_ALL),
            ]

    def test_member_values_and_heights_are_delivered_per_member(self) -> None:
        adapter, model = _adapter()

        adapter.predict_batch(b"artifact", _member_group(), random.Random(1))

        assert model.received is not None
        daily = _branch_data(model.received, "AARE", TWO_BRANCH_SECONDARY_STEP)
        series = daily.future_known["nwp"][_NAME].data
        assert series.height == 4
        assert series[f"{_NAME}_0"].to_list() == [100.25] * 4
        assert series[f"{_NAME}_7"].to_list() == [107.25] * 4

    def test_three_of_twenty_one_members_are_delivered_unchanged(self) -> None:
        adapter, model = _adapter()

        forecasts = adapter.predict_batch(
            b"artifact", _member_group((0, 1, 2)), random.Random(1)
        )

        assert set(forecasts) == {_SID_A, _SID_B}
        assert _future_columns(model, "AARE", TWO_BRANCH_SECONDARY_STEP) == [
            "datetime",
            *_member_names((0, 1, 2)),
        ]

    def test_bare_column_is_still_delivered_as_one_series(self) -> None:
        adapter, model = _adapter()

        adapter.predict_batch(b"artifact", _group_inputs(), random.Random(1))

        for step in (TWO_BRANCH_PRIMARY_STEP, TWO_BRANCH_SECONDARY_STEP):
            assert _future_columns(model, "AARE", step) == ["datetime", _NAME]

    def test_member_columns_win_over_a_bare_column(self) -> None:
        adapter, model = _adapter()
        base = _member_group((0, 1))
        with_bare = replace(
            base,
            future_dynamic=base.future_dynamic.with_columns(pl.lit(9.0).alias(_NAME)),
        )

        adapter.predict_batch(b"artifact", with_bare, random.Random(1))

        assert _future_columns(model, "AARE", TWO_BRANCH_PRIMARY_STEP) == [
            "datetime",
            *_member_names((0, 1)),
        ]

    def test_delivered_members_split_through_the_real_shim(self) -> None:
        adapter, model = _adapter()
        adapter.predict_batch(b"artifact", _member_group(), random.Random(1))
        assert model.received is not None

        split, members, rejected = _split_members(model.received)

        assert rejected == {}
        assert members == {"AARE": _ALL, "RHINE": _ALL}
        assert split is not None
        assert len(split.stations) == 2 * len(_ALL)

    def test_three_delivered_members_split_into_three_trajectories(self) -> None:
        adapter, model = _adapter()
        adapter.predict_batch(b"artifact", _member_group((0, 1, 2)), random.Random(1))
        assert model.received is not None

        _, members, rejected = _split_members(model.received)

        assert rejected == {}
        assert members == {"AARE": (0, 1, 2), "RHINE": (0, 1, 2)}


class TestWorstMemberNanGate:
    @staticmethod
    def _with_nulls(
        inputs: GroupModelInputs, member: int, *, count: int, station: str
    ) -> GroupModelInputs:
        column = f"{_NAME}_{member}"
        future = inputs.future_dynamic.with_columns(
            pl.when(
                (pl.col("station_id") == station)
                & (pl.int_range(pl.len()).over("station_id") < count)
            )
            .then(None)
            .otherwise(pl.col(column))
            .alias(column)
        )
        return replace(inputs, future_dynamic=future)

    def test_one_member_over_tolerance_excludes_only_that_gauge(self) -> None:
        adapter, _ = _adapter()
        inputs = self._with_nulls(_member_group(), 3, count=1, station=str(_SID_B))

        issues = adapter.assess_group_inputs(inputs)

        assert [(i.station_id, i.reason) for i in issues] == [
            (_SID_B, GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED)
        ]

    def test_an_all_null_member_column_excludes_the_gauge(self) -> None:
        adapter, _ = _adapter()
        inputs = self._with_nulls(_member_group(), 5, count=10_000, station=str(_SID_A))

        issues = adapter.assess_group_inputs(inputs)

        assert [(i.station_id, i.reason) for i in issues] == [
            (_SID_A, GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED)
        ]

    def test_the_count_is_the_worst_member_not_the_sum(self) -> None:
        adapter, _ = _adapter(max_nan=2)
        inputs = _member_group()
        for member in (0, 1):
            inputs = self._with_nulls(inputs, member, count=2, station=str(_SID_A))

        assert adapter.assess_group_inputs(inputs) == ()

        worse = self._with_nulls(inputs, 2, count=3, station=str(_SID_A))
        with structlog.testing.capture_logs() as logs:
            issues = adapter.assess_group_inputs(worse)

        assert [i.station_id for i in issues] == [_SID_A]
        (event,) = [e for e in logs if e["event"].endswith("nan_tolerance_exceeded")]
        assert event["variables"] == {f"future_known.{_NAME}": 3}

    def test_a_float_nan_in_a_member_is_counted(self) -> None:
        adapter, _ = _adapter()
        base = _member_group()
        nan = base.future_dynamic.with_columns(
            pl.when(pl.col("station_id") == str(_SID_A))
            .then(float("nan"))
            .otherwise(pl.col(f"{_NAME}_4"))
            .alias(f"{_NAME}_4")
        )

        issues = adapter.assess_group_inputs(replace(base, future_dynamic=nan))

        assert [i.station_id for i in issues] == [_SID_A]

    def test_secondary_branch_worst_member_excludes_the_gauge(self) -> None:
        adapter, _ = _adapter()
        branch = _member_secondary(101.0)
        holed = replace(
            branch,
            future_dynamic=branch.future_dynamic.with_columns(
                pl.lit(None, dtype=pl.Float64).alias(f"{_NAME}_9")
            ),
        )
        inputs = _group_inputs({_SID_A: _member_secondary(100.0), _SID_B: holed})
        inputs = replace(inputs, future_dynamic=_members(inputs.future_dynamic, _ALL))

        issues = adapter.assess_group_inputs(inputs)

        assert [(i.station_id, i.reason) for i in issues] == [
            (_SID_B, GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED)
        ]


class TestSliceToFutureStepsWithMembers:
    def test_all_null_rows_are_dropped_and_partial_rows_survive(self) -> None:
        adapter, model = _adapter(fi_boundary.FIArtifactScope.STATION, max_nan=1)
        branch = _secondary(100.0)
        later = branch.future_dynamic.with_columns(
            (pl.col("timestamp") + timedelta(days=4)).alias("timestamp")
        )
        # 8 days delivered, 4 declared. Day 0 is null in every member (a
        # structural row); day 1 is null in member 0 only (a real hole).
        future = _members(branch.future_dynamic.vstack(later), (0, 1)).with_columns(
            pl.when(pl.int_range(pl.len()) == 0)
            .then(None)
            .otherwise(pl.col(f"{_NAME}_1"))
            .alias(f"{_NAME}_1"),
            pl.when(pl.int_range(pl.len()) <= 1)
            .then(None)
            .otherwise(pl.col(f"{_NAME}_0"))
            .alias(f"{_NAME}_0"),
        )
        data = replace(
            _station_data(secondary=(replace(branch, future_dynamic=future),)),
            future_dynamic=_members(_primary(1.0).future_dynamic, (0, 1)),
        )

        adapter.predict(b"artifact", _station_inputs(data), random.Random(1))

        assert model.received is not None
        (code,) = model.received.stations
        series = _branch_data(model.received, code, TWO_BRANCH_SECONDARY_STEP)
        delivered = series.future_known["nwp"][_NAME].data
        assert delivered.height == 4
        assert delivered["datetime"][0] == future["timestamp"][1]
        assert delivered[f"{_NAME}_0"].null_count() == 1


class TestEnsembleVariableWithoutAnyColumn:
    @staticmethod
    def _without_future_column(inputs: GroupModelInputs) -> GroupModelInputs:
        return replace(
            inputs,
            future_dynamic=inputs.future_dynamic.drop(
                [c for c in inputs.future_dynamic.columns if c.startswith(_NAME)]
            ),
        )

    def test_primary_is_inputs_unavailable_not_a_raise(self) -> None:
        adapter, _ = _adapter()
        inputs = self._without_future_column(_member_group())

        issues = adapter.assess_group_inputs(inputs)

        assert {(i.station_id, i.reason) for i in issues} == {
            (_SID_A, GroupMemberInputReason.INPUTS_UNAVAILABLE),
            (_SID_B, GroupMemberInputReason.INPUTS_UNAVAILABLE),
        }

    def test_secondary_is_inputs_unavailable(self) -> None:
        adapter, _ = _adapter()
        columnless = replace(
            _member_secondary(100.0),
            future_dynamic=_member_secondary(100.0).future_dynamic.select("timestamp"),
        )
        inputs = _group_inputs({_SID_A: columnless, _SID_B: columnless})
        inputs = replace(inputs, future_dynamic=_members(inputs.future_dynamic, _ALL))

        issues = adapter.assess_group_inputs(inputs)

        assert {(i.station_id, i.reason) for i in issues} == {
            (_SID_A, GroupMemberInputReason.INPUTS_UNAVAILABLE),
            (_SID_B, GroupMemberInputReason.INPUTS_UNAVAILABLE),
        }

    def test_evidence_inputs_does_not_raise_for_an_excluded_gauge(self) -> None:
        adapter, _ = _adapter()
        inputs = _group_inputs({_SID_A: _member_secondary(100.0), _SID_B: None})
        inputs = replace(inputs, future_dynamic=_members(inputs.future_dynamic, _ALL))

        evidence = adapter.evidence_inputs(inputs)

        assert set(evidence.stations) == {"AARE"}

    def test_evidence_inputs_carries_the_member_columns(self) -> None:
        adapter, _ = _adapter()

        evidence = adapter.evidence_inputs(_member_group((0, 1)))

        daily = _branch_data(evidence, "AARE", TWO_BRANCH_SECONDARY_STEP)
        assert daily.future_known["nwp"][_NAME].data.columns == [
            "datetime",
            *_member_names((0, 1)),
        ]

    def test_a_non_ensemble_variable_keeps_the_missing_column_error(self) -> None:
        model = TwoBranchRecordingModel(fi_boundary.FIArtifactScope.GROUP)
        adapter = fi_boundary.ForecastInterfaceAdapter(
            model, station_code_resolver=lambda sid: _CODES[sid]
        )
        inputs = self._without_future_column(_group_inputs())

        with pytest.raises(ConfigurationError, match="missing ForecastInterface"):
            adapter.assess_group_inputs(inputs)


class TestDailyPathIsUnchanged:
    def test_per_track_route_still_slices_a_bare_column(self) -> None:
        adapter, model = _adapter(fi_boundary.FIArtifactScope.STATION)
        model.input_requirement = two_branch_fi_input_requirement()
        adapter = fi_boundary.ForecastInterfaceAdapter(
            model, station_code_resolver=lambda sid: _CODES[sid]
        )
        inputs = replace(_station_inputs(), forcing_route=ForcingRoute.PER_TRACK)

        adapter.predict(b"artifact", inputs, random.Random(1))

        (code,) = (model.received or pytest.fail("no inputs")).stations
        assert _future_columns(model, code, TWO_BRANCH_PRIMARY_STEP) == [
            "datetime",
            _NAME,
        ]
