"""Plan 805 A2b: every declared branch of a multi-resolution FI model is
delivered at predict / predict_batch, and an incomplete branch is a returned
failure, not a half-built input."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID

import polars as pl
import pytest

from sapphire_flow.adapters import forecast_interface as fi_boundary
from sapphire_flow.config.deployment import DeploymentConfig
from sapphire_flow.exceptions import (
    ModelPredictionFailure,
    UnsupportedModelRequirementError,
)
from sapphire_flow.services.forecast_evidence import capture_group_evidence
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.domain import ForecastQcRuleSet
from sapphire_flow.types.group_input import GroupMemberInputReason
from sapphire_flow.types.ids import ModelId, StationGroupId, StationId
from sapphire_flow.types.model import (
    BranchFrames,
    GroupModelInputs,
    StationInputData,
    StationModelInputs,
)
from sapphire_flow.types.time_grid import ModelTimeGrid, PeriodLabel, TimeGrid
from tests.fakes.fake_fi_models import (
    TWO_BRANCH_PRIMARY_STEP,
    TWO_BRANCH_SECONDARY_STEP,
    two_branch_fi_input_requirement,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_ISSUE = ensure_utc(datetime(2025, 3, 1, 0, tzinfo=UTC))
_SID_A = StationId(UUID("00000000-0000-0000-0000-000000000001"))
_SID_B = StationId(UUID("00000000-0000-0000-0000-000000000002"))
_GROUP_ID = StationGroupId(UUID("00000000-0000-0000-0000-000000000100"))
_CODES = {_SID_A: "AARE", _SID_B: "RHINE"}

# (lookback, horizon) as declared by two_branch_fi_input_requirement()
_PRIMARY_SHAPE = (56, 24)
_SECONDARY_SHAPE = (210, 4)


def _ts(step: timedelta, offsets: range) -> list[UtcDatetime]:
    return [ensure_utc(_ISSUE + k * step) for k in offsets]


def _time_frame(data: Mapping[str, Sequence[object]]) -> pl.DataFrame:
    return pl.DataFrame(data).with_columns(
        pl.col("timestamp").cast(pl.Datetime("us", "UTC"))
    )


def _frames(
    step: timedelta,
    shape: tuple[int, int],
    *,
    marker: float,
    drop_past: int = 0,
    drop_future: int = 0,
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    lookback, horizon = shape
    past = _ts(step, range(-lookback + drop_past, 0))
    future = _ts(step, range(0, horizon - drop_future))
    return (
        _time_frame({"timestamp": past, "discharge": [marker] * len(past)}),
        _time_frame({"timestamp": past, "precip": [marker + 0.5] * len(past)}),
        _time_frame(
            {"timestamp": future, "precip_forecast": [marker + 0.25] * len(future)}
        ),
    )


def _primary(marker: float = 1.0) -> BranchFrames:
    targets, dynamic, future = _frames(
        TWO_BRANCH_PRIMARY_STEP, _PRIMARY_SHAPE, marker=marker
    )
    return BranchFrames(
        time_step=TWO_BRANCH_PRIMARY_STEP,
        past_targets=targets,
        past_dynamic=dynamic,
        future_dynamic=future,
    )


def _secondary(
    marker: float = 100.0, *, drop_past: int = 0, drop_future: int = 0
) -> BranchFrames:
    targets, dynamic, future = _frames(
        TWO_BRANCH_SECONDARY_STEP,
        _SECONDARY_SHAPE,
        marker=marker,
        drop_past=drop_past,
        drop_future=drop_future,
    )
    return BranchFrames(
        time_step=TWO_BRANCH_SECONDARY_STEP,
        past_targets=targets,
        past_dynamic=dynamic,
        future_dynamic=future,
    )


def _station_data(
    marker: float = 1.0, secondary: tuple[BranchFrames, ...] | None = None
) -> StationInputData:
    primary = _primary(marker)
    return StationInputData(
        past_targets=primary.past_targets,
        past_dynamic=primary.past_dynamic,
        future_dynamic=primary.future_dynamic,
        static=None,
        secondary_dynamic=(_secondary(marker + 99.0),)
        if secondary is None
        else secondary,
    )


def _station_inputs(
    data: StationInputData | None = None, *, time_grid: ModelTimeGrid | None = None
) -> StationModelInputs:
    return StationModelInputs(
        station_id=_SID_A,
        data=data or _station_data(),
        issue_time=_ISSUE,
        forecast_horizon_steps=24,
        time_step=TWO_BRANCH_PRIMARY_STEP,
        time_grid=time_grid,
    )


def _stack(frames: dict[StationId, pl.DataFrame]) -> pl.DataFrame:
    return pl.concat(
        [
            frame.with_columns(pl.lit(str(sid)).alias("station_id")).select(
                ["station_id", *frame.columns]
            )
            for sid, frame in frames.items()
            if not frame.is_empty()  # a station with no rows contributes none
        ]
    )


def _group_inputs(
    secondary_by_station: dict[StationId, BranchFrames | None] | None = None,
) -> GroupModelInputs:
    markers = {_SID_A: 1.0, _SID_B: 2.0}
    secondary = (
        {sid: _secondary(m + 99.0) for sid, m in markers.items()}
        if secondary_by_station is None
        else secondary_by_station
    )
    primaries = {sid: _primary(m) for sid, m in markers.items()}
    present = {sid: b for sid, b in secondary.items() if b is not None}
    return GroupModelInputs(
        group_id=_GROUP_ID,
        station_ids=(_SID_A, _SID_B),
        past_targets=_stack({s: p.past_targets for s, p in primaries.items()}),
        past_dynamic=_stack({s: p.past_dynamic for s, p in primaries.items()}),
        future_dynamic=_stack({s: p.future_dynamic for s, p in primaries.items()}),
        static=None,
        issue_time=_ISSUE,
        forecast_horizon_steps=24,
        time_step=TWO_BRANCH_PRIMARY_STEP,
        secondary_dynamic=(
            BranchFrames(
                time_step=TWO_BRANCH_SECONDARY_STEP,
                past_targets=_stack({s: b.past_targets for s, b in present.items()}),
                past_dynamic=_stack({s: b.past_dynamic for s, b in present.items()}),
                future_dynamic=_stack(
                    {s: b.future_dynamic for s, b in present.items()}
                ),
            ),
        )
        if present
        else (),
    )


class TwoBranchRecordingModel:
    """Records the delivered inputs; returns ModelFailure when a delivered
    branch is shorter than the lookback / horizon it declared (the model's own
    responsibility, FI: shape shortfalls are not the SAP3 NaN gate's)."""

    def __init__(self, scope: fi_boundary.FIArtifactScope) -> None:
        self.artifact_scope = scope
        self.input_requirement = two_branch_fi_input_requirement()
        self.received: fi_boundary.ModelInputs | None = None
        self.calls = 0

    def train(self, *args: object, **kwargs: object) -> object:
        raise NotImplementedError

    def serialize_artifact(self, artifact: object) -> bytes:
        return b"artifact"

    def deserialize_artifact(self, raw: bytes) -> object:
        return raw

    def hindcast(self, *args: object, **kwargs: object) -> object:
        raise NotImplementedError

    def predict(
        self,
        artifact: object,
        *,
        inputs: fi_boundary.ModelInputs,
        issue_datetime: datetime,
        rng: random.Random,
    ) -> fi_boundary.ModelResult:
        self.calls += 1
        self.received = inputs
        for code, station in inputs.stations.items():
            for step, (lookback, horizon) in (
                (TWO_BRANCH_PRIMARY_STEP, _PRIMARY_SHAPE),
                (TWO_BRANCH_SECONDARY_STEP, _SECONDARY_SHAPE),
            ):
                data = next(iter(station.dynamic[step].data.values()))
                past = data.past_known["obs"]["discharge"].data
                future = data.future_known["nwp"]["precip_forecast"].data
                if past.height < lookback or future.height < horizon:
                    return fi_boundary.ModelFailure(
                        model_name="two-branch",
                        issue_datetime=issue_datetime,
                        cause=fi_boundary.FailureCause.INPUT_DATA,
                        message=f"{code}: branch {step} is short",
                    )
        return fi_boundary.ModelSuccess(
            output=fi_boundary.ModelOutput(
                model_name="two-branch",
                issue_datetime=issue_datetime,
                variables={
                    code: {"discharge": self._output(issue_datetime)}
                    for code in inputs.stations
                },
            )
        )

    @staticmethod
    def _output(issue_datetime: datetime) -> fi_boundary.VariableOutput:
        frame = pl.DataFrame(
            {
                "issue_datetime": [issue_datetime] * 3,
                "datetime": [
                    issue_datetime + (k + 1) * TWO_BRANCH_PRIMARY_STEP for k in range(3)
                ],
                "value": [1.0, 2.0, 3.0],
            }
        ).with_columns(
            pl.col("issue_datetime").cast(pl.Datetime("us", "UTC")),
            pl.col("datetime").cast(pl.Datetime("us", "UTC")),
        )
        return fi_boundary.VariableOutput(
            metadata=fi_boundary.VariableMetadata(
                unit=fi_boundary.Unit.M3_PER_S,
                timedelta=TWO_BRANCH_PRIMARY_STEP,
                forecast_horizon=3,
                offset=0,
            ),
            deterministic=fi_boundary.DeterministicData(data=frame),
            flags=frozenset(),
            status=fi_boundary.VariableStatus.SUCCESS,
        )


def _adapter(
    scope: fi_boundary.FIArtifactScope = fi_boundary.FIArtifactScope.GROUP,
) -> tuple[fi_boundary.ForecastInterfaceAdapter, TwoBranchRecordingModel]:
    model = TwoBranchRecordingModel(scope)
    adapter = fi_boundary.ForecastInterfaceAdapter(
        model, station_code_resolver=lambda sid: _CODES[sid]
    )
    return adapter, model


def _branch_data(
    inputs: fi_boundary.ModelInputs, code: str, step: timedelta
) -> fi_boundary.DynamicInputs:
    return next(iter(inputs.stations[code].dynamic[step].data.values()))


class TestPredictDeliversEveryBranch:
    def test_station_predict_gets_both_branches_complete(self) -> None:
        adapter, model = _adapter(fi_boundary.FIArtifactScope.STATION)

        ensembles, _ = adapter.predict(b"artifact", _station_inputs(), random.Random(1))

        assert "discharge" in ensembles
        assert model.received is not None
        (station,) = model.received.stations.values()
        assert set(station.dynamic) == {
            TWO_BRANCH_PRIMARY_STEP,
            TWO_BRANCH_SECONDARY_STEP,
        }
        three_hourly = _branch_data(
            model.received, next(iter(model.received.stations)), TWO_BRANCH_PRIMARY_STEP
        )
        daily = _branch_data(
            model.received,
            next(iter(model.received.stations)),
            TWO_BRANCH_SECONDARY_STEP,
        )
        assert three_hourly.past_known["obs"]["discharge"].data.height == 56
        assert three_hourly.future_known["nwp"]["precip_forecast"].data.height == 24
        assert daily.past_known["obs"]["discharge"].data.height == 210
        assert daily.future_known["nwp"]["precip_forecast"].data.height == 4

    def test_each_branch_carries_its_own_values_not_the_primarys(self) -> None:
        adapter, model = _adapter(fi_boundary.FIArtifactScope.STATION)

        adapter.predict(b"artifact", _station_inputs(), random.Random(1))

        assert model.received is not None
        code = next(iter(model.received.stations))
        three_hourly = _branch_data(model.received, code, TWO_BRANCH_PRIMARY_STEP)
        daily = _branch_data(model.received, code, TWO_BRANCH_SECONDARY_STEP)
        assert set(three_hourly.past_known["obs"]["discharge"].data["discharge"]) == {
            1.0
        }
        assert set(daily.past_known["obs"]["discharge"].data["discharge"]) == {100.0}
        # Same variable names in both branches: the daily precip is its own.
        assert set(daily.past_known["obs"]["precip"].data["precip"]) == {100.5}

    def test_predict_batch_delivers_both_branches_per_station(self) -> None:
        adapter, model = _adapter()

        forecasts = adapter.predict_batch(
            b"artifact", _group_inputs(), random.Random(1)
        )

        assert set(forecasts) == {_SID_A, _SID_B}
        assert model.received is not None
        for sid, marker in ((_SID_A, 100.0), (_SID_B, 101.0)):
            daily = _branch_data(model.received, _CODES[sid], TWO_BRANCH_SECONDARY_STEP)
            assert daily.past_known["obs"]["discharge"].data.height == 210
            assert set(daily.past_known["obs"]["discharge"].data["discharge"]) == {
                marker
            }

    def test_secondary_future_leg_is_cut_to_its_declared_steps(self) -> None:
        adapter, model = _adapter(fi_boundary.FIArtifactScope.STATION)
        long_future = _frames(
            TWO_BRANCH_SECONDARY_STEP, (210, 9), marker=100.0
        )  # 9 future days delivered, 4 declared
        secondary = BranchFrames(
            time_step=TWO_BRANCH_SECONDARY_STEP,
            past_targets=long_future[0],
            past_dynamic=long_future[1],
            future_dynamic=long_future[2],
        )

        adapter.predict(
            b"artifact",
            _station_inputs(_station_data(secondary=(secondary,))),
            random.Random(1),
        )

        assert model.received is not None
        daily = _branch_data(
            model.received,
            next(iter(model.received.stations)),
            TWO_BRANCH_SECONDARY_STEP,
        )
        assert daily.future_known["nwp"]["precip_forecast"].data.height == 4


class TestIncompleteBranchIsAFailure:
    def test_missing_secondary_branch_returns_model_failure_without_calling_model(
        self,
    ) -> None:
        adapter, model = _adapter(fi_boundary.FIArtifactScope.STATION)

        with pytest.raises(ModelPredictionFailure, match="INPUT_DATA"):
            adapter.predict(
                b"artifact",
                _station_inputs(_station_data(secondary=())),
                random.Random(1),
            )

        assert model.calls == 0

    def test_failure_names_the_missing_step(self) -> None:
        adapter, _ = _adapter(fi_boundary.FIArtifactScope.STATION)

        with pytest.raises(ModelPredictionFailure, match="1 day"):
            adapter.predict(
                b"artifact",
                _station_inputs(_station_data(secondary=())),
                random.Random(1),
            )

    def test_short_secondary_branch_is_the_models_returned_failure(self) -> None:
        adapter, model = _adapter(fi_boundary.FIArtifactScope.STATION)
        short = _secondary(drop_past=10)

        with pytest.raises(ModelPredictionFailure, match="is short"):
            adapter.predict(
                b"artifact",
                _station_inputs(_station_data(secondary=(short,))),
                random.Random(1),
            )

        assert model.calls == 1

    def test_secondary_nan_over_tolerance_is_a_failure_not_an_exception_type_leak(
        self,
    ) -> None:
        adapter, model = _adapter(fi_boundary.FIArtifactScope.STATION)
        secondary = _secondary()
        holes = secondary.past_targets.with_columns(
            pl.when(pl.int_range(pl.len()) < 2)
            .then(None)
            .otherwise(pl.col("discharge"))
            .alias("discharge")
        )  # discharge max_nan is 0

        with pytest.raises(ModelPredictionFailure, match="discharge"):
            adapter.predict(
                b"artifact",
                _station_inputs(
                    _station_data(secondary=(replace(secondary, past_targets=holes),))
                ),
                random.Random(1),
            )

        assert model.calls == 0

    def test_group_member_without_secondary_rows_is_excluded_with_a_reason(
        self,
    ) -> None:
        adapter, model = _adapter()
        inputs = _group_inputs({_SID_A: _secondary(100.0), _SID_B: None})

        issues = adapter.assess_group_inputs(inputs)

        assert [(i.station_id, i.reason) for i in issues] == [
            (_SID_B, GroupMemberInputReason.INPUTS_UNAVAILABLE)
        ]
        forecasts = adapter.predict_batch(b"artifact", inputs, random.Random(1))
        assert set(forecasts) == {_SID_A}
        assert model.received is not None
        assert set(model.received.stations) == {"AARE"}

    def test_group_secondary_nan_over_tolerance_excludes_only_that_station(
        self,
    ) -> None:
        adapter, _ = _adapter()
        bad = _secondary(101.0)
        bad = replace(
            bad,
            past_targets=bad.past_targets.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("discharge")
            ),
        )
        inputs = _group_inputs({_SID_A: _secondary(100.0), _SID_B: bad})

        issues = adapter.assess_group_inputs(inputs)

        assert [(i.station_id, i.reason) for i in issues] == [
            (_SID_B, GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED)
        ]

    def test_group_short_secondary_branch_is_the_models_returned_failure(
        self,
    ) -> None:
        adapter, _ = _adapter()
        inputs = _group_inputs(
            {_SID_A: _secondary(100.0, drop_future=2), _SID_B: _secondary(101.0)}
        )

        with pytest.raises(ModelPredictionFailure, match="is short"):
            adapter.predict_batch(b"artifact", inputs, random.Random(1))


class TestGroupIssueDetail:
    """Plan 805 A4b: a two-branch model's NaN-gate issue names the category the
    shadow scoreboard counts; every single-branch (daily) issue keeps `None`."""

    @staticmethod
    def _with_nulls(frame: pl.DataFrame, column: str) -> pl.DataFrame:
        return frame.with_columns(pl.lit(None, dtype=pl.Float64).alias(column))

    def _issue_details(self, inputs: GroupModelInputs) -> list[object]:
        adapter, _ = _adapter()
        return [(i.reason, i.detail) for i in adapter.assess_group_inputs(inputs)]

    def test_secondary_discharge_hole_is_past_discharge(self) -> None:
        bad = _secondary(101.0)
        bad = replace(bad, past_targets=self._with_nulls(bad.past_targets, "discharge"))

        details = self._issue_details(
            _group_inputs({_SID_A: _secondary(100.0), _SID_B: bad})
        )

        assert details == [
            (GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED, "past_discharge")
        ]

    def test_primary_past_weather_hole_is_past_weather(self) -> None:
        inputs = _group_inputs()
        inputs = replace(
            inputs, past_dynamic=self._with_nulls(inputs.past_dynamic, "precip")
        )

        details = self._issue_details(inputs)

        assert (
            details
            == [(GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED, "past_weather")] * 2
        )

    def test_future_hole_is_future_weather(self) -> None:
        inputs = _group_inputs()
        inputs = replace(
            inputs,
            future_dynamic=self._with_nulls(inputs.future_dynamic, "precip_forecast"),
        )

        details = self._issue_details(inputs)

        assert (
            details
            == [(GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED, "future_weather")] * 2
        )

    def test_single_branch_model_issue_keeps_no_detail(self) -> None:
        model = TwoBranchRecordingModel(fi_boundary.FIArtifactScope.GROUP)
        model.input_requirement = two_branch_fi_input_requirement(primary_only=True)
        adapter = fi_boundary.ForecastInterfaceAdapter(
            model, station_code_resolver=lambda sid: _CODES[sid]
        )
        inputs = _group_inputs({_SID_A: None, _SID_B: None})
        inputs = replace(
            inputs, past_targets=self._with_nulls(inputs.past_targets, "discharge")
        )

        issues = adapter.assess_group_inputs(inputs)

        assert [(i.reason, i.detail) for i in issues] == [
            (GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED, None)
        ] * 2


class TestAnchoredSecondaryBranch:
    @staticmethod
    def _anchored() -> tuple[fi_boundary.ForecastInterfaceAdapter, ModelTimeGrid]:
        model = TwoBranchRecordingModel(fi_boundary.FIArtifactScope.GROUP)
        model.input_requirement = two_branch_fi_input_requirement(anchored=True)
        adapter = fi_boundary.ForecastInterfaceAdapter(
            model, station_code_resolver=lambda sid: _CODES[sid]
        )
        grid = adapter.data_requirements.time_grid
        assert grid is not None
        assert grid == ModelTimeGrid(
            grid=TimeGrid(step=TWO_BRANCH_PRIMARY_STEP, phase=timedelta(0)),
            label=PeriodLabel.START,
        )
        return adapter, grid

    @staticmethod
    def _with_discharge_hole_at(stamp: datetime) -> BranchFrames:
        secondary = _secondary(101.0)
        hole = _time_frame({"timestamp": [stamp], "discharge": [None]}).with_columns(
            pl.col("discharge").cast(pl.Float64)
        )
        return replace(
            secondary, past_targets=pl.concat([hole, secondary.past_targets])
        )

    def test_hole_outside_the_branchs_declared_window_does_not_count(self) -> None:
        adapter, grid = self._anchored()
        outside = self._with_discharge_hole_at(_ISSUE - timedelta(days=400))
        inputs = replace(
            _group_inputs({_SID_A: _secondary(100.0), _SID_B: outside}),
            time_grid=grid,
        )

        assert adapter.assess_group_inputs(inputs) == ()

    def test_hole_inside_the_branchs_declared_window_counts(self) -> None:
        adapter, grid = self._anchored()
        inside = self._with_discharge_hole_at(_ISSUE - timedelta(days=3))
        inputs = replace(
            _group_inputs({_SID_A: _secondary(100.0), _SID_B: inside}),
            time_grid=grid,
        )

        issues = adapter.assess_group_inputs(inputs)

        assert [(i.station_id, i.reason) for i in issues] == [
            (_SID_B, GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED)
        ]

    def test_stamps_off_the_branchs_own_grid_are_a_cadence_mismatch(self) -> None:
        adapter, grid = self._anchored()
        shifted = _secondary(101.0)
        shifted = replace(
            shifted,
            future_dynamic=shifted.future_dynamic.with_columns(
                pl.col("timestamp") + pl.duration(hours=1)
            ),
        )
        inputs = replace(
            _group_inputs({_SID_A: _secondary(100.0), _SID_B: shifted}),
            time_grid=grid,
        )

        issues = adapter.assess_group_inputs(inputs)

        assert [(i.station_id, i.reason) for i in issues] == [
            (_SID_B, GroupMemberInputReason.CADENCE_MISMATCH)
        ]


class TestAnticipatedGapsInASecondaryBranchNeverRaise:
    def test_zero_column_future_frame_is_a_returned_failure(self) -> None:
        adapter, model = _adapter(fi_boundary.FIArtifactScope.STATION)
        gap = replace(_secondary(), future_dynamic=pl.DataFrame())

        with pytest.raises(ModelPredictionFailure, match="precip_forecast"):
            adapter.predict(
                b"artifact",
                _station_inputs(_station_data(secondary=(gap,))),
                random.Random(1),
            )

        assert model.calls == 0

    def test_missing_past_column_is_a_returned_failure(self) -> None:
        adapter, model = _adapter(fi_boundary.FIArtifactScope.STATION)
        secondary = _secondary()
        gap = replace(secondary, past_dynamic=secondary.past_dynamic.drop("precip"))

        with pytest.raises(ModelPredictionFailure, match="precip"):
            adapter.predict(
                b"artifact",
                _station_inputs(_station_data(secondary=(gap,))),
                random.Random(1),
            )

        assert model.calls == 0

    def test_group_member_with_a_zero_column_frame_is_excluded_alone(self) -> None:
        adapter, model = _adapter()
        gap = replace(_secondary(101.0), future_dynamic=pl.DataFrame())
        inputs = _group_inputs({_SID_A: _secondary(100.0), _SID_B: gap})

        issues = adapter.assess_group_inputs(inputs)

        assert [(i.station_id, i.reason) for i in issues] == [
            (_SID_B, GroupMemberInputReason.INPUTS_UNAVAILABLE)
        ]
        assert set(adapter.predict_batch(b"a", inputs, random.Random(1))) == {_SID_A}
        assert model.received is not None
        assert set(model.received.stations) == {"AARE"}

    def test_station_evidence_omits_an_absent_secondary_branch(self) -> None:
        adapter, _ = _adapter(fi_boundary.FIArtifactScope.STATION)

        delivered = adapter.evidence_inputs(
            _station_inputs(_station_data(secondary=()))
        )

        (station,) = delivered.stations.values()
        assert set(station.dynamic) == {TWO_BRANCH_PRIMARY_STEP}


class TestEvidenceCaptureWithSecondaryBranches:
    def test_group_evidence_capture_does_not_crash_on_a_multi_branch_group(
        self,
    ) -> None:
        adapter, _ = _adapter()

        evidence = capture_group_evidence(
            inputs=_group_inputs(),
            model=adapter,
            model_id=ModelId("two_branch"),
            artifact_bytes=b"weights",
            rng_state=random.Random(3).getstate(),
            config=DeploymentConfig(max_retention_days=1000),
            qc_rules=ForecastQcRuleSet(version="1", rules=()),
            qc_overrides=[],
            baselines_by_station={},
            water_level_datums_masl={},
        )

        assert evidence.snapshot is not None


class TestRefusalsThatRemain:
    def test_train_still_refuses_a_multi_branch_model(self) -> None:
        adapter, _ = _adapter()

        with pytest.raises(UnsupportedModelRequirementError, match="Plan 806") as err:
            adapter.train(object(), {}, random.Random(1))  # type: ignore[arg-type]
        assert "past-only" not in str(err.value)

    def test_batch_hindcast_still_refuses_a_multi_branch_model(self) -> None:
        adapter, _ = _adapter()

        assert adapter.supports_batch_hindcast
        with pytest.raises(UnsupportedModelRequirementError, match="Plan 806") as err:
            adapter.hindcast_batch(b"artifact", (_group_inputs(),), random.Random(1))
        assert "past-only" not in str(err.value)
