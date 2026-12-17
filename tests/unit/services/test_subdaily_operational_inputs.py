"""Plan 805 A4b: two-branch (3 h primary + fixed-CET daily secondary) input
assembly for a sub-daily group model, and its failure mapping.

Synthetic world, issue 2026-11-13 12:00 UTC: discharge is an imported hourly
record (end-stamped rows, value 5.0) up to two days before the issue, then
ten-minute readings (value 6.0); ICON control cycles every 6 h (precip 0.1 per
hour, temperature 2.0); the issuing cycle has 21 members (precip 0.01 * (m + 1)
per hour, temperature m); daily reanalysis (precip 3.0, temperature 1.0) lacks
the newest two days, which come from ICON.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl
import pytest

from sapphire_flow.adapters import forecast_interface as fi_boundary
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services import run_group_forecast as group_service
from sapphire_flow.services import subdaily_operational_inputs as subdaily
from sapphire_flow.services.operational_inputs import DegradedInput
from sapphire_flow.services.subdaily_operational_inputs import (
    SubdailyInputFailure,
    assemble_subdaily_station_inputs,
)
from sapphire_flow.types.basin import Basin
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.enums import (
    ObservationSource,
    QcStatus,
    SpatialRepresentation,
    WeatherSourceRole,
    WeatherSourceStatus,
)
from sapphire_flow.types.group_input import (
    GroupMemberInputIssue,
    GroupMemberInputReason,
)
from sapphire_flow.types.ids import BasinId, ModelId, ObservationId, StationId
from sapphire_flow.types.observation import Observation
from sapphire_flow.types.station import StationGroup, StationWeatherSource
from sapphire_flow.types.weather import WeatherForecastRecord
from tests.conftest import make_raw_historical_forcing, make_station_config
from tests.fakes.fake_adapters import FakeWeatherReanalysisSource
from tests.fakes.fake_models import FakeGroupForecastModel
from tests.fakes.fake_stores import (
    FakeBasinStore,
    FakeModelStateStore,
    FakeObservationStore,
    FakeStationStore,
    FakeWeatherForecastStore,
)
from tests.unit.adapters.test_forecast_interface_adapter_delivery import (
    TwoBranchRecordingModel,
)

if TYPE_CHECKING:
    from sapphire_flow.services.operational_inputs import OperationalInputMetadata
    from sapphire_flow.types.model import StationModelInputs

_ISSUE = ensure_utc(datetime(2026, 11, 13, 12, tzinfo=UTC))
_DAY0 = ensure_utc(datetime(2026, 11, 13, tzinfo=UTC))  # aquacast label of day D
_SEAM = ensure_utc(_ISSUE - timedelta(days=2))  # last imported hourly row
_HOUR = timedelta(hours=1)
_3H = timedelta(hours=3)
_DAY = timedelta(days=1)
_NWP = "icon_ch2_eps"
_MODEL_ID = ModelId("cmal_global_subdaily_pt")
_PRIMARY_LOOKBACK = 8
_DAILY_LOOKBACK = 6
_MEMBERS = tuple(range(21))
_TS = pl.Datetime("us", "UTC")


def _utc(value: datetime) -> UtcDatetime:
    return ensure_utc(value)


def _requirement(
    primary_lookback: int = _PRIMARY_LOOKBACK, daily_lookback: int = _DAILY_LOOKBACK
) -> fi_boundary.InputRequirement:
    def spec(lookback: int, future_steps: int) -> fi_boundary.DynamicInputSpec:
        def past(max_nan: int, unit: fi_boundary.Unit) -> fi_boundary.PastKnownVariable:
            return fi_boundary.PastKnownVariable(
                lookback=lookback, max_nan=max_nan, unit=unit
            )

        def future(unit: fi_boundary.Unit) -> fi_boundary.FutureKnownVariable:
            return fi_boundary.FutureKnownVariable(
                future_steps=future_steps,
                max_nan=0,
                unit=unit,
                ensemble_mode=fi_boundary.FIEnsembleMode.ENSEMBLE,
            )

        return fi_boundary.DynamicInputSpec(
            past_known={
                "aquacast": {
                    # as the checkpoint: the discharge gate is off (A3 result)
                    "discharge": past(lookback, fi_boundary.Unit.M3_PER_S),
                    "precipitation": past(0, fi_boundary.Unit.MM),
                    "temperature": past(0, fi_boundary.Unit.DEG_C),
                }
            },
            future_known={
                "aquacast": {
                    "precipitation": future(fi_boundary.Unit.MM),
                    "temperature": future(fi_boundary.Unit.DEG_C),
                }
            },
        )

    return fi_boundary.InputRequirement(
        targets={
            "discharge": fi_boundary.TargetSpec(
                unit=fi_boundary.Unit.M3_PER_S,
                representations=frozenset(
                    {fi_boundary.OutputRepresentation.DETERMINISTIC}
                ),
            )
        },
        dynamic={
            step: fi_boundary.SpatialInputSpec(
                data={fi_boundary.FISpatialRepresentation.BASIN_AVERAGE: spec(lb, fs)}
            )
            for step, lb, fs in ((_3H, primary_lookback, 24), (_DAY, daily_lookback, 4))
        },
        static={"area"},
    )


def _adapter(
    codes: dict[StationId, str],
    *,
    primary_lookback: int = _PRIMARY_LOOKBACK,
    daily_lookback: int = _DAILY_LOOKBACK,
) -> tuple[fi_boundary.ForecastInterfaceAdapter, _RecordingModel]:
    model = _RecordingModel(fi_boundary.FIArtifactScope.GROUP)
    model.input_requirement = _requirement(primary_lookback, daily_lookback)
    adapter = fi_boundary.ForecastInterfaceAdapter(
        model, station_code_resolver=lambda sid: codes[sid]
    )
    return adapter, model


class _RecordingModel(TwoBranchRecordingModel):
    """Records what the adapter delivers; every station succeeds."""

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
        return fi_boundary.ModelSuccess(
            output=fi_boundary.ModelOutput(
                model_name="subdaily",
                issue_datetime=issue_datetime,
                variables={
                    code: {"discharge": self._output(issue_datetime)}
                    for code in inputs.stations
                },
            )
        )


def _observation(
    sid: StationId,
    stamp: UtcDatetime,
    value: float,
    source: ObservationSource = ObservationSource.MEASURED,
) -> Observation:
    return Observation(
        id=ObservationId(uuid4()),
        station_id=sid,
        timestamp=stamp,
        parameter="discharge",
        value=value,
        source=source,
        rating_curve_id=None,
        rating_curve_correction_version=None,
        qc_status=QcStatus.QC_PASSED,
        qc_flags=[],
        qc_rule_version=None,
        created_at=_ISSUE,
    )


def _weather(
    sid: StationId,
    cycle: UtcDatetime,
    valid: UtcDatetime,
    member: int,
    parameter: str,
    value: float,
) -> WeatherForecastRecord:
    return WeatherForecastRecord(
        id=uuid4(),
        station_id=sid,
        nwp_source=_NWP,
        cycle_time=cycle,
        valid_time=valid,
        parameter=parameter,
        spatial_type=SpatialRepresentation.BASIN_AVERAGE,
        band_id=None,
        member_id=member,
        value=value,
        created_at=_ISSUE,
    )


def _hours(
    start: UtcDatetime, end: UtcDatetime, step: timedelta = _HOUR
) -> list[UtcDatetime]:
    out: list[UtcDatetime] = []
    t = start
    while t <= end:
        out.append(ensure_utc(t))
        t = t + step
    return out


@dataclass
class _World:
    """One gauge's stored data; knobs remove or add pieces."""

    sid: StationId = field(default_factory=lambda: StationId(uuid4()))
    code: str = "2009"
    missing_reanalysis_tail: int = 2
    reanalysis_gap: UtcDatetime | None = None
    drop_discharge: frozenset[UtcDatetime] = frozenset()
    members: tuple[int, ...] = _MEMBERS
    drop_member_hours: frozenset[tuple[int, UtcDatetime]] = frozenset()
    drop_control_cycles: frozenset[UtcDatetime] = frozenset()
    area: float | None = 100.0
    extra_observations: tuple[Observation, ...] = ()
    # The store orders by timestamp only; rows of one timestamp come in any order.
    manual_row_last: bool = False
    # Days of discharge and reanalysis history; raise both with a longer daily lookback.
    history_days: int = 8
    daily_lookback: int = _DAILY_LOOKBACK

    def observations(self) -> list[Observation]:
        imported = [
            _observation(self.sid, t, 5.0)
            for t in _hours(_utc(_ISSUE - timedelta(days=self.history_days)), _SEAM)
            if t not in self.drop_discharge
        ]
        readings = [
            _observation(self.sid, t, 6.0)
            for t in _hours(
                _utc(_SEAM + timedelta(minutes=10)), _ISSUE, timedelta(minutes=10)
            )
            if t not in self.drop_discharge
        ]
        return sorted(
            [*imported, *readings, *self.extra_observations],
            key=lambda o: (
                o.timestamp,
                (o.source is ObservationSource.MANUAL_IMPORT) == self.manual_row_last,
            ),
        )

    def control(self) -> list[WeatherForecastRecord]:
        cycles = _hours(
            _utc(_ISSUE - timedelta(days=8)), _utc(_ISSUE - 6 * _HOUR), 6 * _HOUR
        )
        return [
            _weather(self.sid, cycle, _utc(cycle + lead * _HOUR), 0, name, value)
            for cycle in cycles
            if cycle not in self.drop_control_cycles
            for lead in range(13)
            for name, value in (("precipitation", 0.1), ("temperature", 2.0))
        ]

    def issuing(self) -> list[WeatherForecastRecord]:
        return [
            _weather(self.sid, _ISSUE, valid, m, name, value)
            for m in self.members
            for lead in range(97)
            if (m, (valid := _utc(_ISSUE + lead * _HOUR))) not in self.drop_member_hours
            for name, value in (
                ("precipitation", 0.01 * (m + 1)),
                ("temperature", float(m)),
            )
        ]

    def reanalysis(self) -> list:
        labels = [
            _utc(_DAY0 - k * _DAY)
            for k in range(1 + self.missing_reanalysis_tail, self.daily_lookback + 4)
        ]
        return [
            make_raw_historical_forcing(
                station_id=self.sid,
                source="meteoswiss_rhiresd",
                valid_time=label,
                parameter=name,
                value=value,
            )
            for label in labels
            if label != self.reanalysis_gap
            for name, value in (("precipitation", 3.0), ("temperature", 1.0))
        ]


@dataclass
class _Stores:
    station: FakeStationStore = field(default_factory=FakeStationStore)
    basin: FakeBasinStore = field(default_factory=FakeBasinStore)
    obs: FakeObservationStore = field(default_factory=FakeObservationStore)
    weather: FakeWeatherForecastStore = field(default_factory=FakeWeatherForecastStore)
    state: FakeModelStateStore = field(default_factory=FakeModelStateStore)
    reanalysis: FakeWeatherReanalysisSource = field(
        default_factory=FakeWeatherReanalysisSource
    )

    def add(self, world: _World) -> None:
        basin_id = BasinId(uuid4())
        self.station.store_station(
            make_station_config(
                station_id=world.sid, code=world.code, basin_id=basin_id
            )
        )
        for role, source in (
            (WeatherSourceRole.FORECAST, _NWP),
            (WeatherSourceRole.REANALYSIS, "meteoswiss_rhiresd"),
        ):
            self.station.store_weather_source(
                StationWeatherSource(
                    station_id=world.sid,
                    nwp_source=source,
                    extraction_type=SpatialRepresentation.BASIN_AVERAGE,
                    status=WeatherSourceStatus.ACTIVE,
                    role=role,
                )
            )
        self.basin.store_basin(
            Basin(
                id=basin_id,
                code=f"B-{world.code}",
                name="basin",
                geometry=None,
                area_km2=100.0,
                attributes={} if world.area is None else {"area": world.area},
                band_geometries=None,
                created_at=_ISSUE,
                network="bafu",
            )
        )
        self.obs.store_observations(world.observations())
        self.weather.store_weather_forecasts([*world.control(), *world.issuing()])
        self.reanalysis.extend_records(world.reanalysis())


def _assemble(
    world: _World,
    *,
    stores: _Stores | None = None,
    model: object | None = None,
    cycle_time: UtcDatetime = _ISSUE,
) -> tuple[StationModelInputs, OperationalInputMetadata] | SubdailyInputFailure:
    if stores is None:
        stores = _Stores()
        stores.add(world)
    adapter = model if model is not None else _adapter({world.sid: world.code})[0]
    return assemble_subdaily_station_inputs(
        station_id=world.sid,
        model=adapter,  # type: ignore[arg-type]
        model_id=_MODEL_ID,
        issue_time=_ISSUE,
        cycle_time=cycle_time,
        nwp_source=_NWP,
        forcing_source=stores.reanalysis,
        weather_forecast_store=stores.weather,
        obs_store=stores.obs,
        station_store=stores.station,
        basin_store=stores.basin,
        model_state_store=stores.state,
        clock=lambda: _utc(_ISSUE + 8 * _HOUR),
        forecast_horizon_steps=24,
        time_step=_3H,
    )


def _ok(
    result: tuple[StationModelInputs, OperationalInputMetadata] | SubdailyInputFailure,
) -> tuple[StationModelInputs, OperationalInputMetadata]:
    assert not isinstance(result, SubdailyInputFailure), result
    return result


def _failure(
    result: tuple[StationModelInputs, OperationalInputMetadata] | SubdailyInputFailure,
) -> tuple[GroupMemberInputReason, str]:
    assert isinstance(result, SubdailyInputFailure), "expected a failure"
    return result.reason, result.detail


def _stamps(start: UtcDatetime, step: timedelta, n: int) -> list[datetime]:
    return [start + k * step for k in range(n)]


def _member_columns(name: str) -> list[str]:
    return [f"{name}_{m}" for m in _MEMBERS]


# ---------------------------------------------------------------------------------
# Happy path: both branches, dense, on their grids, values as the M3 rules give
# ---------------------------------------------------------------------------------


class TestPrimaryBranch:
    def test_past_targets_are_three_hour_means_of_complete_hours(self) -> None:
        inputs, _ = _ok(_assemble(_World()))

        targets = inputs.data.past_targets
        assert targets["timestamp"].to_list() == _stamps(
            _utc(_ISSUE - _PRIMARY_LOOKBACK * _3H), _3H, _PRIMARY_LOOKBACK
        )
        assert targets["discharge"].to_list() == pytest.approx([6.0] * 8)

    def test_past_weather_is_the_stitched_control_leg_binned_to_three_hours(
        self,
    ) -> None:
        inputs, _ = _ok(_assemble(_World()))

        past = inputs.data.past_dynamic
        assert past.columns == ["timestamp", "precipitation", "temperature"]
        assert past.height == _PRIMARY_LOOKBACK
        assert past["precipitation"].to_list() == pytest.approx([0.3] * 8)
        assert past["temperature"].to_list() == pytest.approx([2.0] * 8)

    def test_future_has_21_member_columns_in_numeric_order(self) -> None:
        inputs, _ = _ok(_assemble(_World()))

        future = inputs.data.future_dynamic
        assert future.columns == [
            "timestamp",
            *_member_columns("precipitation"),
            *_member_columns("temperature"),
        ]
        assert future["timestamp"].to_list() == _stamps(_ISSUE, _3H, 24)
        assert future["precipitation_0"].to_list() == pytest.approx([0.03] * 24)
        assert future["precipitation_20"].to_list() == pytest.approx([0.63] * 24)
        assert future["temperature_7"].to_list() == pytest.approx([7.0] * 24)

    def test_static_frame_carries_the_declared_attribute(self) -> None:
        inputs, _ = _ok(_assemble(_World()))

        assert inputs.data.static is not None
        assert inputs.data.static["area"].to_list() == [100.0]
        assert inputs.time_step == _3H
        assert inputs.forecast_horizon_steps == 24


class TestSecondaryDailyBranch:
    def _daily(self, world: _World | None = None):  # type: ignore[no-untyped-def]
        inputs, metadata = _ok(_assemble(world or _World()))
        (branch,) = inputs.data.secondary_dynamic
        assert branch.time_step == _DAY
        return branch, metadata

    def test_cet_days_are_relabelled_to_utc_midnight_of_the_day(self) -> None:
        branch, _ = self._daily()

        # bucket starts are 23:00 UTC of the previous day; aquacast reads D 00:00
        past_days = _stamps(_utc(_DAY0 - _DAILY_LOOKBACK * _DAY), _DAY, 6)
        for frame in (branch.past_targets, branch.past_dynamic):
            assert frame["timestamp"].to_list() == past_days
        assert branch.future_dynamic["timestamp"].to_list() == _stamps(_DAY0, _DAY, 4)

    def test_daily_discharge_is_the_cet_day_mean_of_hourly_values(self) -> None:
        branch, _ = self._daily()

        # day 11-11 (end stamps 00:00..23:00): 13 imported hours, 11 reading hours
        assert branch.past_targets["discharge"].to_list() == pytest.approx(
            [5.0, 5.0, 5.0, 5.0, (13 * 5.0 + 11 * 6.0) / 24, 6.0]
        )

    def test_reanalysis_then_icon_filled_newest_days(self) -> None:
        branch, metadata = self._daily()

        assert branch.past_dynamic["precipitation"].to_list() == pytest.approx(
            [3.0, 3.0, 3.0, 3.0, 2.4, 2.4]
        )
        assert branch.past_dynamic["temperature"].to_list() == pytest.approx(
            [1.0, 1.0, 1.0, 1.0, 2.0, 2.0]
        )
        assert metadata.icon_filled_days == 2

    def test_no_fill_when_reanalysis_is_complete(self) -> None:
        _, metadata = self._daily(_World(missing_reanalysis_tail=0))

        assert metadata.icon_filled_days == 0

    def test_future_day_d_joins_the_stitched_prefix_and_each_member(self) -> None:
        branch, _ = self._daily()

        future = branch.future_dynamic
        assert future.columns == [
            "timestamp",
            *_member_columns("precipitation"),
            *_member_columns("temperature"),
        ]
        # day D: 13 stitched hours (end stamps 00:00..12:00) + 11 member hours
        assert future["precipitation_4"].to_list() == pytest.approx(
            [1.3 + 11 * 0.05, 1.2, 1.2, 1.2]
        )
        assert future["temperature_4"][0] == pytest.approx((13 * 2.0 + 11 * 4.0) / 24)

    def test_real_primary_lookback_shapes(self) -> None:
        world = _World()
        adapter, _ = _adapter(
            {world.sid: world.code}, primary_lookback=56, daily_lookback=6
        )

        inputs, _ = _ok(_assemble(world, model=adapter))

        assert inputs.data.past_targets.height == 56
        assert inputs.data.past_dynamic.height == 56
        assert inputs.data.future_dynamic.height == 24


class TestMetadata:
    def test_daily_metadata_default_leaves_the_field_unset(self) -> None:
        from sapphire_flow.services.operational_inputs import OperationalInputMetadata
        from sapphire_flow.types.enums import ObservationQcCoverage, WarmUpSource

        metadata = OperationalInputMetadata(
            warm_up_source=WarmUpSource.COLD_START,
            warm_up_state_age_hours=None,
            observation_staleness_hours=None,
            nwp_age_hours=0.0,
            observation_qc_coverage=ObservationQcCoverage.ALL_CHECKED,
        )

        assert metadata.icon_filled_days is None

    def test_nwp_age_and_staleness_are_measured_from_the_clock(self) -> None:
        _, metadata = _ok(_assemble(_World()))

        assert metadata.nwp_age_hours == pytest.approx(8.0)
        assert metadata.observation_staleness_hours == pytest.approx(8.0)


def _stitch_hole_world(code: str = "2009") -> _World:
    """No cycle reaches end stamps 11-12 13:00..18:00 within its 12 h lead: only
    primary past bins are hit (reanalysis is complete, so no ICON fill day)."""
    dropped = frozenset(_utc(_DAY0 - _DAY + h * _HOUR) for h in (6, 12))
    return _World(code=code, missing_reanalysis_tail=0, drop_control_cycles=dropped)


# ---------------------------------------------------------------------------------
# Each rule gives its reason and category
# ---------------------------------------------------------------------------------


class TestFailureRules:
    def test_resolved_cycle_other_than_the_issue_is_weather_expired(self) -> None:
        result = _assemble(_World(), cycle_time=_utc(_ISSUE - 6 * _HOUR))

        assert _failure(result) == (
            GroupMemberInputReason.WEATHER_EXPIRED,
            "late_icon_cycle",
        )

    def test_one_missing_hour_in_a_three_hour_bin_leaves_the_bin_absent(self) -> None:
        hour = _utc(_ISSUE - 2 * _HOUR)
        readings = frozenset({hour, _utc(hour - timedelta(minutes=10))})

        _, metadata = _ok(_assemble(_World(drop_discharge=readings)))

        # the newest bin: tier 2, the gauge forecasts and is labelled degraded
        assert metadata.degraded_input is DegradedInput.NEWEST_BIN

    def test_five_of_six_readings_make_a_complete_hour(self) -> None:
        result = _assemble(_World(drop_discharge=frozenset({_utc(_ISSUE - _HOUR)})))

        _ok(result)

    def test_four_of_six_readings_leave_the_hour_absent(self) -> None:
        dropped = frozenset(
            _utc(_ISSUE - _HOUR - timedelta(minutes=m)) for m in (0, 10)
        )

        _, metadata = _ok(_assemble(_World(drop_discharge=dropped)))

        assert metadata.degraded_input is DegradedInput.NEWEST_BIN

    def test_cet_day_tolerates_one_missing_imported_hour(self) -> None:
        old = _utc(_DAY0 - 4 * _DAY + 5 * _HOUR)

        _ok(_assemble(_World(drop_discharge=frozenset({old}))))

    def test_cet_day_with_two_missing_hours_leaves_the_day_absent(self) -> None:
        old = _utc(_DAY0 - 4 * _DAY + 5 * _HOUR)

        result = _assemble(_World(drop_discharge=frozenset({old, _utc(old + _HOUR)})))

        _, metadata = _ok(result)
        assert metadata.discharge_missing_days == 1

    def test_more_than_three_days_without_reanalysis_is_past_weather(self) -> None:
        result = _assemble(_World(missing_reanalysis_tail=4))

        assert _failure(result) == (
            GroupMemberInputReason.INPUTS_UNAVAILABLE,
            "past_weather",
        )

    def test_three_days_without_reanalysis_are_filled(self) -> None:
        _, metadata = _ok(_assemble(_World(missing_reanalysis_tail=3)))

        assert metadata.icon_filled_days == 3

    def test_reanalysis_gap_before_the_newest_days_is_past_weather(self) -> None:
        # ICON could fill D-2, so only the gap-before-newest rule refuses it
        gap = _utc(_DAY0 - 2 * _DAY)

        result = _assemble(_World(missing_reanalysis_tail=0, reanalysis_gap=gap))

        assert _failure(result) == (
            GroupMemberInputReason.INPUTS_UNAVAILABLE,
            "past_weather",
        )

    def test_incomplete_icon_day_for_a_fill_is_past_weather(self) -> None:
        # the cycles covering day 11-12 afternoon are gone: that fill day is short
        dropped = frozenset(_utc(_DAY0 - _DAY + h * _HOUR) for h in (6, 12))

        result = _assemble(_World(drop_control_cycles=dropped))

        assert _failure(result) == (
            GroupMemberInputReason.INPUTS_UNAVAILABLE,
            "past_weather",
        )

    def test_missing_issuing_cycle_member_is_late_icon_cycle(self) -> None:
        result = _assemble(_World(members=tuple(range(20))))

        assert _failure(result) == (
            GroupMemberInputReason.INSUFFICIENT_FUTURE,
            "late_icon_cycle",
        )

    def test_member_short_of_a_three_hour_step_is_future_weather(self) -> None:
        hole = frozenset({(7, _utc(_ISSUE + 30 * _HOUR))})

        result = _assemble(_World(drop_member_hours=hole))

        assert _failure(result) == (
            GroupMemberInputReason.INSUFFICIENT_FUTURE,
            "future_weather",
        )

    def test_member_short_of_a_future_day_is_future_weather(self) -> None:
        hole = frozenset({(3, _utc(_ISSUE + 80 * _HOUR))})

        result = _assemble(_World(drop_member_hours=hole))

        assert _failure(result)[1] == "future_weather"

    def test_missing_declared_static_is_statics(self) -> None:
        result = _assemble(_World(area=None))

        assert _failure(result) == (
            GroupMemberInputReason.MISSING_DECLARED_STATIC,
            "statics",
        )

    def test_primary_past_weather_hole_is_past_weather(self) -> None:
        result = _assemble(_stitch_hole_world())

        assert _failure(result) == (
            GroupMemberInputReason.INPUTS_UNAVAILABLE,
            "past_weather",
        )

    def test_stitched_hole_on_issue_day_is_past_weather_not_future(self) -> None:
        # no control cycle reaches end stamps D 07:00..12:00
        dropped = frozenset({_DAY0, _utc(_DAY0 + 6 * _HOUR)})

        result = _assemble(_World(drop_control_cycles=dropped))

        assert _failure(result) == (
            GroupMemberInputReason.INPUTS_UNAVAILABLE,
            "past_weather",
        )

    def test_live_hour_with_its_on_the_hour_reading_and_three_others_is_absent(
        self,
    ) -> None:
        hour_end = _utc(_ISSUE - _HOUR)
        dropped = frozenset(hour_end - timedelta(minutes=m) for m in (40, 50))

        _, metadata = _ok(
            _assemble(_World(drop_discharge=frozenset(map(_utc, dropped))))
        )

        assert metadata.degraded_input is DegradedInput.NEWEST_BIN


def _hour_readings(
    hour_end: UtcDatetime, *, keep: tuple[int, ...] = ()
) -> frozenset[UtcDatetime]:
    """The ten-minute stamps of the hour ending at `hour_end` to drop: all six
    except those `keep` minutes before the end (`keep=(0, 10)` keeps HH:00 and
    HH:50 of the hour's last ten minutes)."""
    return frozenset(
        _utc(hour_end - timedelta(minutes=m)) for m in range(0, 60, 10) if m not in keep
    )


class TestImportedHoursBeatLiveRows:
    """Plan 805 A10b: a live `measured` row and an imported `manual_import` row
    can share an HH:00 stamp in either order; the imported row must win."""

    _HOUR_END = _utc(_ISSUE - _HOUR)  # 11:00, the hour (10:00, 11:00]

    def _world(
        self, *, keep_live: tuple[int, ...], manual_row_last: bool = False
    ) -> _World:
        """Live readings of the 11:00 hour kept at `keep_live` minutes before
        the end, plus an imported hourly mean of 12.0 for that hour."""
        sid = StationId(uuid4())
        return _World(
            sid=sid,
            drop_discharge=_hour_readings(self._HOUR_END, keep=keep_live),
            manual_row_last=manual_row_last,
            extra_observations=(
                _observation(
                    sid, self._HOUR_END, 12.0, ObservationSource.MANUAL_IMPORT
                ),
            ),
        )

    def _last_bin(self, world: _World) -> float:
        inputs, _ = _ok(_assemble(world))
        return float(inputs.data.past_targets["discharge"][-1])

    @pytest.mark.parametrize("manual_row_last", [False, True])
    def test_imported_hour_replaces_a_live_mean_with_five_readings(
        self, manual_row_last: bool
    ) -> None:
        # live readings at HH:10..HH:40 and HH:00 (the 11:00 reading): 5 of 6
        world = self._world(
            keep_live=(0, 20, 30, 40, 50), manual_row_last=manual_row_last
        )

        # bin 09:00-12:00 = hours ending 10, 11, 12 = 6, imported 12, 6
        assert self._last_bin(world) == pytest.approx((6.0 + 12.0 + 6.0) / 3)

    def test_imported_hour_replaces_a_complete_live_hour(self) -> None:
        world = self._world(keep_live=(0, 10, 20, 30, 40, 50))

        assert self._last_bin(world) == pytest.approx((6.0 + 12.0 + 6.0) / 3)

    def test_imported_hour_fills_an_hour_the_live_record_lacks(self) -> None:
        world = self._world(keep_live=(0, 10))  # 2 of 6 live readings: absent

        inputs, metadata = _ok(_assemble(world))

        assert inputs.data.past_targets["discharge"][-1] == pytest.approx(8.0)
        assert metadata.discharge_missing_bins == 0

    @pytest.mark.parametrize("manual_row_last", [False, True])
    def test_manual_import_beats_a_measured_row_at_the_same_imported_stamp(
        self, manual_row_last: bool
    ) -> None:
        # before the first live reading the default world holds a MEASURED
        # hourly row (5.0); a MANUAL_IMPORT row (20.0) shares its stamp
        stamp = _utc(_DAY0 - 3 * _DAY + 5 * _HOUR)
        sid = StationId(uuid4())
        world = _World(
            sid=sid,
            manual_row_last=manual_row_last,
            extra_observations=(
                _observation(sid, stamp, 20.0, ObservationSource.MANUAL_IMPORT),
            ),
        )

        inputs, _ = _ok(_assemble(world))

        (branch,) = inputs.data.secondary_dynamic
        # CET day 11-10: 23 hours of 5.0 and the imported 20.0
        assert branch.past_targets["discharge"][3] == pytest.approx(
            (23 * 5.0 + 20.0) / 24
        )

    def test_live_wins_where_no_imported_row_exists(self) -> None:
        assert self._last_bin(_World()) == pytest.approx(6.0)

    def test_imported_hours_are_counted_in_the_past_windows(self) -> None:
        # default world: hourly import to the seam (11-11 12:00); the windows
        # start at the 11-06 CET day start (23:00 UTC), so 4 days + 13 hours
        _, metadata = _ok(_assemble(_World()))
        assert metadata.discharge_imported_hours == 4 * 24 + 13

        _, with_live_import = _ok(_assemble(self._world(keep_live=(0, 10))))
        assert with_live_import.discharge_imported_hours == 4 * 24 + 13 + 1


def _drop_hours(*hour_ends: UtcDatetime) -> frozenset[UtcDatetime]:
    """Every stored stamp of the hours ending at `hour_ends` (the imported row or the
    six ten-minute readings), so each hour is absent."""
    return frozenset().union(*(_hour_readings(h) for h in hour_ends))


def _day_label(days_back: int) -> UtcDatetime:
    return _utc(_DAY0 - days_back * _DAY)


def _day_holes(*days_back: int) -> frozenset[UtcDatetime]:
    """Two hours of each CET day `days_back` days before D: the day is absent (23 of
    24 hours needed). Their hours sit before 12:00, outside a 24 h bin window."""
    return _drop_hours(
        *(_utc(_day_label(k) + h * _HOUR) for k in days_back for h in (5, 6))
    )


def _bin_holes_one_per_day(*days_back: int) -> frozenset[UtcDatetime]:
    """One hour at 13:00 of each CET day: one 3 h bin absent, no day lost."""
    return _drop_hours(*(_utc(_day_label(k) + 13 * _HOUR) for k in days_back))


_NEWEST_BIN_HOLE = _drop_hours(_utc(_ISSUE - _HOUR))
_NEWEST_DAY_HOLE = _day_holes(1)
# 10 older days in runs of 3, 3, 3 and 1; the 11th joins the last run to make 2.
_TEN_DAYS = (2, 3, 4, 6, 7, 8, 10, 11, 12, 14)
_LONG_DAILY = 20


def _long_world(**kwargs: object) -> _World:
    return _World(history_days=_LONG_DAILY + 4, daily_lookback=_LONG_DAILY, **kwargs)  # type: ignore[arg-type]


def _assemble_long(
    world: _World, *, primary_lookback: int = _PRIMARY_LOOKBACK
) -> tuple[StationModelInputs, OperationalInputMetadata] | SubdailyInputFailure:
    adapter, _ = _adapter(
        {world.sid: world.code},
        primary_lookback=primary_lookback,
        daily_lookback=_LONG_DAILY,
    )
    return _assemble(world, model=adapter)


class TestTierOneGapBound:
    """Older buckets: at most 10 CET days (runs of at most 3) and 7 3 h bins (A10f)."""

    def test_the_bound_constants_are_the_owner_decision(self) -> None:
        assert subdaily.MAX_MISSING_DISCHARGE_DAYS == 10
        assert subdaily.MAX_MISSING_DISCHARGE_DAY_RUN == 3
        assert subdaily.MAX_MISSING_DISCHARGE_BINS == 7

    def test_ten_older_days_in_runs_of_three_are_tolerated_and_stay_nan(self) -> None:
        world = _long_world(drop_discharge=_day_holes(*_TEN_DAYS))

        inputs, metadata = _ok(_assemble_long(world))

        (branch,) = inputs.data.secondary_dynamic
        assert branch.past_targets["discharge"].is_nan().sum() == 10
        assert metadata.discharge_missing_days == 10
        assert metadata.degraded_input is DegradedInput.NONE

    def test_eleven_older_days_fail_with_the_counts(self) -> None:
        world = _long_world(drop_discharge=_day_holes(*_TEN_DAYS, 15))

        result = _assemble_long(world)

        assert _failure(result) == (
            GroupMemberInputReason.MISSING_REQUIRED_TARGET,
            "past_discharge",
        )
        assert isinstance(result, SubdailyInputFailure)
        assert "11 older CET days (bound 10, longest run 3" in result.message

    def test_a_run_of_three_days_is_tolerated(self) -> None:
        _, metadata = _ok(
            _assemble_long(_long_world(drop_discharge=_day_holes(2, 3, 4)))
        )
        assert metadata.discharge_missing_days == 3

    def test_a_run_of_four_days_fails_with_the_run_length(self) -> None:
        world = _long_world(drop_discharge=_day_holes(2, 3, 4, 5))

        result = _assemble_long(world)

        assert _failure(result)[1] == "past_discharge"
        assert isinstance(result, SubdailyInputFailure)
        assert "longest run 4, bound 3" in result.message

    def test_days_apart_do_not_form_a_run(self) -> None:
        world = _long_world(drop_discharge=_day_holes(2, 3, 5, 6, 8, 9, 11, 12))
        _, metadata = _ok(_assemble_long(world))
        assert metadata.discharge_missing_days == 8

    def test_seven_older_bins_are_tolerated_and_stay_nan(self) -> None:
        world = _long_world(drop_discharge=_bin_holes_one_per_day(*range(1, 8)))

        inputs, metadata = _ok(_assemble_long(world, primary_lookback=56))

        assert inputs.data.past_targets["discharge"].is_nan().sum() == 7
        assert (metadata.discharge_missing_bins, metadata.discharge_missing_days) == (
            7,
            0,
        )
        assert metadata.degraded_input is DegradedInput.NONE

    def test_eight_older_bins_fail_with_the_counts(self) -> None:
        extra = _drop_hours(_utc(_day_label(7) + 16 * _HOUR))  # a second bin on D-7
        world = _long_world(drop_discharge=_bin_holes_one_per_day(*range(1, 8)) | extra)

        result = _assemble_long(world, primary_lookback=56)

        assert _failure(result)[1] == "past_discharge"
        assert isinstance(result, SubdailyInputFailure)
        assert "8 older 3 h bins (bound 7)" in result.message

    def test_a_failure_is_returned_not_raised_for_every_bound(self) -> None:
        for holes in (_day_holes(*_TEN_DAYS, 15), _day_holes(2, 3, 4, 5)):
            result = _assemble_long(_long_world(drop_discharge=holes))
            assert isinstance(result, SubdailyInputFailure)


class TestTierTwoDegradedInput:
    """The newest 3 h bin and the newest CET day may be absent: the gauge forecasts
    and is labelled degraded, and neither counts toward a tier-1 bound."""

    @pytest.mark.parametrize(
        ("holes", "label"),
        [
            (_NEWEST_BIN_HOLE, DegradedInput.NEWEST_BIN),
            (_NEWEST_DAY_HOLE, DegradedInput.NEWEST_DAY),
            (_NEWEST_BIN_HOLE | _NEWEST_DAY_HOLE, DegradedInput.NEWEST_BIN_AND_DAY),
            (frozenset(), DegradedInput.NONE),
        ],
    )
    def test_the_newest_gap_forecasts_and_is_labelled(
        self, holes: frozenset[UtcDatetime], label: DegradedInput
    ) -> None:
        _, metadata = _ok(_assemble(_World(drop_discharge=holes)))

        assert metadata.degraded_input is label
        assert (metadata.discharge_missing_bins, metadata.discharge_missing_days) == (
            0,
            0,
        )

    def test_a_newest_bin_gap_alone_is_one_nan_bin_and_no_day_gap(self) -> None:
        inputs, _ = _ok(_assemble(_World(drop_discharge=_NEWEST_BIN_HOLE)))

        assert inputs.data.past_targets["discharge"].is_nan().to_list()[-1] is True
        (branch,) = inputs.data.secondary_dynamic
        assert branch.past_targets["discharge"].is_nan().sum() == 0

    def test_a_newest_day_gap_alone_is_one_nan_day_and_no_bin_gap(self) -> None:
        inputs, _ = _ok(_assemble(_World(drop_discharge=_NEWEST_DAY_HOLE)))

        (branch,) = inputs.data.secondary_dynamic
        assert branch.past_targets["discharge"].is_nan().to_list()[-1] is True
        assert inputs.data.past_targets["discharge"].is_nan().sum() == 0

    def test_both_tiers_at_once_count_only_the_older_gaps(self) -> None:
        holes = (
            _NEWEST_BIN_HOLE
            | _NEWEST_DAY_HOLE
            | _day_holes(3, 4)
            | _drop_hours(_utc(_ISSUE - 7 * _HOUR))
        )

        _, metadata = _ok(_assemble(_World(drop_discharge=holes)))

        assert metadata.degraded_input is DegradedInput.NEWEST_BIN_AND_DAY
        assert (metadata.discharge_missing_days, metadata.discharge_missing_bins) == (
            2,
            1,
        )

    def test_the_newest_day_counts_toward_neither_the_day_bound_nor_the_run(
        self,
    ) -> None:
        # 10 older days plus the newest day: 11 absent in all, still inside the bound,
        # and D-1 next to a run starting at D-2 would be a run of 4 if it counted.
        world = _long_world(drop_discharge=_day_holes(1, *_TEN_DAYS))

        _, metadata = _ok(_assemble_long(world))

        assert metadata.degraded_input is DegradedInput.NEWEST_DAY
        assert metadata.discharge_missing_days == 10

    def test_the_newest_bin_counts_toward_neither_the_bin_bound(self) -> None:
        world = _long_world(
            drop_discharge=_NEWEST_BIN_HOLE | _bin_holes_one_per_day(*range(1, 8))
        )

        _, metadata = _ok(_assemble_long(world, primary_lookback=56))

        assert metadata.degraded_input is DegradedInput.NEWEST_BIN
        assert metadata.discharge_missing_bins == 7

    def test_a_newest_gap_does_not_excuse_older_gaps_beyond_the_bound(self) -> None:
        world = _long_world(drop_discharge=_day_holes(1, 2, 3, 4, 5))

        result = _assemble_long(world)

        assert _failure(result)[1] == "past_discharge"

    @pytest.mark.parametrize(
        "holes",
        [
            _NEWEST_BIN_HOLE,
            _NEWEST_DAY_HOLE,
            _NEWEST_BIN_HOLE | _NEWEST_DAY_HOLE,
            _day_holes(3) | _drop_hours(_utc(_ISSUE - 7 * _HOUR)),
        ],
    )
    def test_nan_rows_keep_their_availability_stamp_on_every_path(
        self, holes: frozenset[UtcDatetime]
    ) -> None:
        inputs, _ = _ok(_assemble(_World(drop_discharge=holes)))

        (branch,) = inputs.data.secondary_dynamic
        for frame, step in (
            (inputs.data.past_targets, _3H),
            (branch.past_targets, _DAY),
        ):
            expected = [
                int((t + step).timestamp() * 1_000_000) for t in frame["timestamp"]
            ]
            assert frame["available_at_us:discharge"].to_list() == expected
        assert (
            inputs.data.past_targets["discharge"].is_nan().sum()
            + branch.past_targets["discharge"].is_nan().sum()
            >= 1
        )

    def test_a_group_of_three_one_fails_tier_one_two_forecast_one_degraded(
        self,
    ) -> None:
        clean = _long_world(code="2009")
        degraded = _long_world(code="2056", drop_discharge=_NEWEST_BIN_HOLE)
        broken = _long_world(code="2099", drop_discharge=_day_holes(2, 3, 4, 5))
        adapter, model = _adapter(
            {w.sid: w.code for w in (clean, degraded, broken)},
            daily_lookback=_LONG_DAILY,
        )

        outcome = _group_outcome([clean, degraded, broken], adapter)

        assert [
            (i.station_id, i.reason, i.detail) for i in outcome.unavailable_members
        ] == [
            (
                broken.sid,
                GroupMemberInputReason.MISSING_REQUIRED_TARGET,
                "past_discharge",
            )
        ]
        assert outcome.inputs is not None
        assert set(outcome.inputs.station_ids) == {clean.sid, degraded.sid}
        assert {
            sid: m.degraded_input for sid, m in outcome.metadata_by_station.items()
        } == {clean.sid: DegradedInput.NONE, degraded.sid: DegradedInput.NEWEST_BIN}
        assert adapter.assess_group_inputs(outcome.inputs) == ()
        forecasts = adapter.predict_batch(b"artifact", outcome.inputs, random.Random(1))
        assert set(forecasts) == {clean.sid, degraded.sid}
        assert model.received is not None
        data = next(iter(model.received.stations["2056"].dynamic[_3H].data.values()))
        delivered = data.past_known["aquacast"]["discharge"].data
        assert delivered["available_at_us"].null_count() == 0
        assert delivered["discharge"].is_nan().sum() == 1


class TestTolerantDischargeAssembly:
    def test_complete_inputs_report_zero_counts_and_no_degradation(self) -> None:
        _, metadata = _ok(_assemble(_World()))

        assert (metadata.discharge_missing_days, metadata.discharge_missing_bins) == (
            0,
            0,
        )
        assert metadata.degraded_input is DegradedInput.NONE


class TestNoLeakage:
    def test_data_stamped_after_the_issue_changes_nothing(self) -> None:
        world = _World()
        stores = _Stores()
        stores.add(world)
        before = _ok(_assemble(world, stores=stores))

        later = [_utc(_ISSUE + timedelta(minutes=m)) for m in range(10, 600, 10)]
        stores.obs.store_observations([_observation(world.sid, t, 99.0) for t in later])
        next_cycle = _utc(_ISSUE + 6 * _HOUR)
        stores.weather.store_weather_forecasts(
            [
                _weather(world.sid, next_cycle, _utc(next_cycle + k * _HOUR), m, p, 9.0)
                for m in _MEMBERS
                for k in range(97)
                for p in ("precipitation", "temperature")
            ]
        )
        stores.reanalysis.extend_records(
            [
                make_raw_historical_forcing(
                    station_id=world.sid,
                    source="meteoswiss_rhiresd",
                    valid_time=_utc(_DAY0 + k * _DAY),
                    parameter=p,
                    value=99.0,
                )
                for k in range(3)
                for p in ("precipitation", "temperature")
            ]
        )
        after = _ok(_assemble(world, stores=stores))

        for frame in ("past_targets", "past_dynamic", "future_dynamic"):
            assert getattr(after[0].data, frame).equals(getattr(before[0].data, frame))
        (b_branch,) = before[0].data.secondary_dynamic
        (a_branch,) = after[0].data.secondary_dynamic
        for frame in ("past_targets", "past_dynamic", "future_dynamic"):
            assert getattr(a_branch, frame).equals(getattr(b_branch, frame))
        assert after[1].icon_filled_days == before[1].icon_filled_days
        assert after[1].observation_staleness_hours == pytest.approx(
            before[1].observation_staleness_hours
        )


class TestUnsupportedShapes:
    def test_single_branch_model_is_a_configuration_error(self) -> None:
        with pytest.raises(ConfigurationError, match="two-branch"):
            _assemble(_World(), model=FakeGroupForecastModel())


# ---------------------------------------------------------------------------------
# Dispatch and failure mapping in the group assembler; the adapter downstream
# ---------------------------------------------------------------------------------


def _group(*sids: StationId) -> StationGroup:
    from sapphire_flow.types.ids import StationGroupId

    return StationGroup(
        id=StationGroupId(uuid4()),
        name="subdaily",
        station_ids=frozenset(sids),
        created_at=_ISSUE,
    )


def _group_outcome(
    worlds: list[_World], adapter: fi_boundary.ForecastInterfaceAdapter
) -> group_service.GroupInputAssembly:
    stores = _Stores()
    for world in worlds:
        stores.add(world)
    return group_service.assemble_group_operational_inputs_outcome(
        group=_group(*(w.sid for w in worlds)),
        model=adapter,
        model_id=_MODEL_ID,
        issue_time=_ISSUE,
        cycle_time=_ISSUE,
        nwp_source_by_station={w.sid: _NWP for w in worlds},
        forcing_source=stores.reanalysis,
        weather_forecast_store=stores.weather,
        obs_store=stores.obs,
        station_store=stores.station,
        basin_store=stores.basin,
        model_state_store=stores.state,
        clock=lambda: _utc(_ISSUE + 8 * _HOUR),
        forecast_horizon_steps=24,
        time_step=_3H,
    )


class TestGroupDispatch:
    def test_failure_maps_to_a_member_issue_with_its_category(self) -> None:
        good, short = _World(code="2009"), _World(code="2056", members=(0, 1, 2))
        adapter, _ = _adapter({good.sid: good.code, short.sid: short.code})

        outcome = _group_outcome([good, short], adapter)

        assert outcome.unavailable_members == (
            GroupMemberInputIssue(
                station_id=short.sid,
                reason=GroupMemberInputReason.INSUFFICIENT_FUTURE,
                detail="late_icon_cycle",
            ),
        )
        assert outcome.inputs is not None
        assert outcome.inputs.station_ids == (good.sid,)
        assert outcome.metadata_by_station[good.sid].icon_filled_days == 2

    def test_group_inputs_pass_the_gate_and_deliver_members_on_both_branches(
        self,
    ) -> None:
        worlds = [_World(code="2009"), _World(code="2056")]
        adapter, model = _adapter({w.sid: w.code for w in worlds})

        outcome = _group_outcome(worlds, adapter)
        assert outcome.inputs is not None
        assert adapter.assess_group_inputs(outcome.inputs) == ()
        forecasts = adapter.predict_batch(b"artifact", outcome.inputs, random.Random(1))

        assert set(forecasts) == {w.sid for w in worlds}
        assert model.received is not None
        for code in ("2009", "2056"):
            for step, heights in ((_3H, (8, 24)), (_DAY, (6, 4))):
                data = next(
                    iter(model.received.stations[code].dynamic[step].data.values())
                )
                past = data.past_known["aquacast"]["discharge"].data
                future = data.future_known["aquacast"]["precipitation"].data
                assert (past.height, future.height) == heights
                assert future.columns == ["datetime", *_member_columns("precipitation")]

    def test_stitch_hole_maps_to_a_past_weather_member_issue(self) -> None:
        good, holed = _World(code="2009"), _stitch_hole_world(code="2056")
        adapter, _ = _adapter({good.sid: good.code, holed.sid: holed.code})

        outcome = _group_outcome([good, holed], adapter)

        assert [
            (i.station_id, i.reason, i.detail) for i in outcome.unavailable_members
        ] == [(holed.sid, GroupMemberInputReason.INPUTS_UNAVAILABLE, "past_weather")]

    def test_delivered_discharge_carries_availability_on_both_branches(
        self,
    ) -> None:
        # The pinned aquacast nulls observed discharge without available_at_us.
        worlds = [_World(code="2009"), _World(code="2056")]
        adapter, model = _adapter({w.sid: w.code for w in worlds})
        issue_us = int(_ISSUE.timestamp() * 1_000_000)

        outcome = _group_outcome(worlds, adapter)
        assert outcome.inputs is not None
        adapter.predict_batch(b"artifact", outcome.inputs, random.Random(1))

        assert model.received is not None
        for code in ("2009", "2056"):
            for step in (_3H, _DAY):
                data = next(
                    iter(model.received.stations[code].dynamic[step].data.values())
                )
                past = data.past_known["aquacast"]["discharge"].data
                expected = [
                    int((t + step).timestamp() * 1_000_000) for t in past["datetime"]
                ]
                assert past["available_at_us"].to_list() == expected
                assert past["available_at_us"].max() <= issue_us

    def test_single_branch_model_never_reaches_the_subdaily_assembler(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(**_: object) -> None:
            raise AssertionError("daily model dispatched to the sub-daily assembler")

        monkeypatch.setattr(group_service, "assemble_subdaily_station_inputs", refuse)
        world = _World()
        stores = _Stores()

        outcome = group_service.assemble_group_operational_inputs_outcome(
            group=_group(world.sid),
            model=FakeGroupForecastModel(),
            model_id=ModelId("daily"),
            issue_time=_DAY0,
            cycle_time=_utc(_DAY0 - 6 * _HOUR),
            nwp_source_by_station={world.sid: _NWP},
            forcing_source=stores.reanalysis,
            weather_forecast_store=stores.weather,
            obs_store=stores.obs,
            station_store=stores.station,
            basin_store=stores.basin,
            model_state_store=stores.state,
            clock=lambda: _DAY0,
            forecast_horizon_steps=2,
            time_step=_DAY,
        )

        assert all(issue.detail is None for issue in outcome.unavailable_members)
        if outcome.inputs is not None:
            assert outcome.inputs.secondary_dynamic == ()
            assert all(
                m.icon_filled_days is None for m in outcome.metadata_by_station.values()
            )

    def test_missing_reanalysis_source_is_refused_before_any_station(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(**_: object) -> None:
            raise AssertionError("station assembly reached")

        monkeypatch.setattr(group_service, "assemble_subdaily_station_inputs", refuse)
        world = _World()
        adapter, _ = _adapter({world.sid: world.code})
        stores = _Stores()

        with pytest.raises(ConfigurationError, match="reanalysis source"):
            group_service.assemble_group_operational_inputs_outcome(
                group=_group(world.sid),
                model=adapter,
                model_id=_MODEL_ID,
                issue_time=_ISSUE,
                cycle_time=_ISSUE,
                nwp_source_by_station={world.sid: _NWP},
                forcing_source=None,
                weather_forecast_store=stores.weather,
                obs_store=stores.obs,
                station_store=stores.station,
                basin_store=stores.basin,
                model_state_store=stores.state,
                clock=lambda: _ISSUE,
                forecast_horizon_steps=24,
                time_step=_3H,
            )

    def test_selected_weather_is_refused_for_a_two_branch_model(self) -> None:
        world = _World()
        adapter, _ = _adapter({world.sid: world.code})
        stores = _Stores()
        stores.add(world)

        with pytest.raises(ConfigurationError, match="sub-daily"):
            group_service.assemble_group_operational_inputs_outcome(
                group=_group(world.sid),
                model=adapter,
                model_id=_MODEL_ID,
                issue_time=_ISSUE,
                cycle_time=_ISSUE,
                nwp_source_by_station={world.sid: _NWP},
                forcing_source=stores.reanalysis,
                weather_forecast_store=stores.weather,
                obs_store=stores.obs,
                station_store=stores.station,
                basin_store=stores.basin,
                model_state_store=stores.state,
                clock=lambda: _ISSUE,
                forecast_horizon_steps=24,
                time_step=_3H,
                selected_weather_by_station={world.sid: object()},  # type: ignore[dict-item]
            )
