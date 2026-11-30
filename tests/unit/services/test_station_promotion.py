from __future__ import annotations

import dataclasses
from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from sapphire_flow.adapters.forecast_interface import ForecastInterfaceAdapter
from sapphire_flow.exceptions import TenantIsolationError
from sapphire_flow.services.station_promotion import (
    BRIDGE_SENSOR_WARNING,
    PromotionAction,
    PromotionError,
    PromotionPlan,
    apply_promotion,
    plan_promotion,
)
from sapphire_flow.services.station_readiness import ReadinessStores
from sapphire_flow.types.enums import (
    AuditEventType,
    InterpolationMethod,
    ModelAssignmentStatus,
    ObservationSource,
    QcStatus,
    SpatialRepresentation,
    StationStatus,
    WaterLevelGaugeType,
    WeatherSourceRole,
    WeatherSourceStatus,
)
from sapphire_flow.types.ids import (
    LINEAR_REGRESSION_DAILY_MODEL_ID,
    PERSISTENCE_FALLBACK_MODEL_ID,
    ModelId,
    RatingCurveId,
    TenantId,
)
from sapphire_flow.types.rating_curve import RatingCurve
from sapphire_flow.types.station import (
    GatewayPolygonBindingRow,
    ModelAssignment,
    StationWeatherSource,
)
from sapphire_flow.types.write_principal import WritePrincipal
from tests.conftest import make_observation
from tests.fakes.fake_stores import FakeAuditLogStore
from tests.unit.services.test_station_readiness import (
    MODEL_ID,
    NOW,
    TestGroupAndModel,
    World,
    _basin,  # pyright: ignore[reportPrivateUsage]
    _model,  # pyright: ignore[reportPrivateUsage]
)

if TYPE_CHECKING:
    from collections.abc import Callable

HRU = "hru1"
ANY = WritePrincipal(id=None, tenant_id=None)


def _ready(
    *,
    assignment: ModelAssignmentStatus = ModelAssignmentStatus.ACTIVE,
    inactive_role: WeatherSourceRole | None = None,
    **station_kwargs: object,
) -> World:
    kwargs: dict[str, object] = {"station_status": StationStatus.ONBOARDING}
    kwargs.update(station_kwargs)
    basin = _basin({})
    world = World(basin_id=basin.id, **kwargs)
    world.basins.store_basin(basin)
    TestGroupAndModel()._group(world, assignment)  # pyright: ignore[reportPrivateUsage]
    for role in WeatherSourceRole:
        world.stations.store_weather_source(
            StationWeatherSource(
                station_id=world.station.id,
                nwp_source=f"src_{role.value}",
                extraction_type=SpatialRepresentation.BASIN_AVERAGE,
                status=(
                    WeatherSourceStatus.INACTIVE
                    if role is inactive_role
                    else WeatherSourceStatus.ACTIVE
                ),
                role=role,
            )
        )
    world.polygons.store_binding(
        GatewayPolygonBindingRow(
            station_id=world.station.id,
            basin_id=basin.id,
            gateway_hru_name=HRU,
            name=HRU,
            spatial_type=SpatialRepresentation.BASIN_AVERAGE,
            band_id=None,
        )
    )
    world.add_discharge(5)
    return world


def _stores(world: World) -> ReadinessStores:
    return ReadinessStores(
        stations=world.stations,
        basins=world.basins,
        observations=world.observations,
        forcing=world.forcing,
        ratings=world.ratings,
        groups=world.groups,
        polygons=world.polygons,
    )


def _plan(
    world: World,
    audit: FakeAuditLogStore,
    *,
    principal: WritePrincipal = ANY,
    scope: str | None = HRU,
    code: str | None = None,
    statics: frozenset[str] = frozenset(),
    installed: bool = True,
    target: str = "discharge",
    model_factory: Callable[[], object] | None = None,
) -> PromotionPlan:
    return plan_promotion(
        station_code=code or world.station.code,
        network="research",
        target=target,
        principal=principal,
        stores=_stores(world),
        audit=audit,
        resolve_model=lambda _m: (  # type: ignore[return-value]
            (model_factory() if model_factory else _model(statics))
            if installed
            else None
        ),
        scope_hru_name=scope,
        scope_polygon_name=scope,
        clock=lambda: NOW,
    )


def _apply(world: World, audit: FakeAuditLogStore, plan: PromotionPlan) -> None:
    apply_promotion(
        plan, stores=_stores(world), audit=audit, principal=ANY, clock=lambda: NOW
    )


class TestPromote:
    def test_ready_station_is_promoted_with_one_audit_row(self) -> None:
        world, audit = _ready(), FakeAuditLogStore()
        plan = _plan(world, audit)
        assert plan.action is PromotionAction.PROMOTE
        assert plan.models == (MODEL_ID,)
        _apply(world, audit, plan)
        stored = world.stations.fetch_station_by_code(world.station.code, "research")
        assert stored is not None
        assert stored.station_status is StationStatus.OPERATIONAL
        assert stored.forecast_targets == frozenset({"discharge"})
        (entry,) = audit.entries
        assert entry.event_type is AuditEventType.STATION_STATUS_CHANGE
        assert entry.detail is not None
        assert (entry.detail["from"], entry.detail["to"]) == (
            "onboarding",
            "operational",
        )
        assert entry.detail["conditions"] == {c.name: True for c in plan.conditions}

    def test_second_run_is_a_noop(self) -> None:
        world, audit = _ready(), FakeAuditLogStore()
        _apply(world, audit, _plan(world, audit))
        again = _plan(world, audit)
        assert again.action is PromotionAction.ALREADY_OPERATIONAL
        with pytest.raises(PromotionError):
            _apply(world, audit, again)
        assert len(audit.entries) == 1

    def test_bridge_sensor_warns_without_blocking(self) -> None:
        world = _ready()
        _set_station(
            world,
            water_level_gauge_type=WaterLevelGaugeType.BRIDGE_SENSOR,
            water_level_datum_masl=100.0,
            water_level_sensor_masl=105.0,
            measured_parameters=frozenset({"discharge", "water_level"}),
        )
        _add_curve(world)
        plan = _plan(world, FakeAuditLogStore())
        assert plan.action is PromotionAction.PROMOTE
        assert plan.warnings == (BRIDGE_SENSOR_WARNING,)


def _add_curve(w: World) -> None:
    w.ratings.store_rating_curve(
        RatingCurve(
            id=RatingCurveId(uuid4()),
            station_id=w.station.id,
            version=1,
            valid_from=NOW - timedelta(days=100),
            valid_to=None,
            points=[{"stage": 1.0, "discharge": 1.0}],
            interpolation=InterpolationMethod.LINEAR,
            uploaded_by=None,
            created_at=NOW,
        )
    )


def _set_station(w: World, **changes: object) -> None:
    station = dataclasses.replace(w.station, **changes)  # type: ignore[arg-type]
    w.stations.update_station(station)
    w.station = station


def _break_status(w: World) -> None:
    w.stations.update_station_status(w.station.id, StationStatus.SUSPENDED)


def _break_datum(w: World) -> None:
    _set_station(w, measured_parameters=frozenset({"discharge", "water_level"}))


def _break_basin(w: World) -> None:
    _set_station(w, basin_id=None)


def _break_group(w: World) -> None:
    w.groups = type(w.groups)()


def _break_weather(w: World) -> None:
    w.polygons.rows.clear()


def _break_lookback(w: World) -> None:
    w.observations = type(w.observations)()


BREAKERS = {
    1: _break_status,
    2: _break_datum,
    3: _break_basin,
    4: _break_group,
    5: _break_weather,
    7: _break_lookback,
}


class TestRefusals:
    @pytest.mark.parametrize("number", sorted(BREAKERS))
    def test_each_condition_blocks_and_nothing_is_written(self, number: int) -> None:
        world, audit = _ready(), FakeAuditLogStore()
        BREAKERS[number](world)
        plan = _plan(world, audit)
        assert plan.action is PromotionAction.REFUSED
        assert number in {c.number for c in plan.failing()}
        assert audit.entries == []

    def test_statics_missing_blocks(self) -> None:
        plan = _plan(_ready(), FakeAuditLogStore(), statics=frozenset({"area"}))
        assert [c.number for c in plan.failing()] == [6]

    def test_every_failing_condition_is_listed(self) -> None:
        world = _ready()
        for number in (3, 4, 1):
            BREAKERS[number](world)
        plan = _plan(world, FakeAuditLogStore())
        assert {1, 3, 4} <= {c.number for c in plan.failing()}

    def test_missing_weather_scope_blocks_condition_5(self) -> None:
        plan = _plan(_ready(), FakeAuditLogStore(), scope=None)
        assert [c.number for c in plan.failing()] == [5]

    def test_uninstalled_model_blocks_statics_and_lookback(self) -> None:
        plan = _plan(_ready(), FakeAuditLogStore(), installed=False)
        assert [c.number for c in plan.failing()] == [6, 7]

    def test_decommissioned_station_is_refused(self) -> None:
        world = _ready()
        world.stations.update_station_status(
            world.station.id, StationStatus.DECOMMISSIONED
        )
        assert _plan(world, FakeAuditLogStore()).action is PromotionAction.REFUSED

    def test_apply_of_a_refused_plan_raises(self) -> None:
        world, audit = _ready(), FakeAuditLogStore()
        _break_basin(world)
        with pytest.raises(PromotionError):
            _apply(world, audit, _plan(world, audit))


class TestGates:
    def test_cross_tenant_raises_audits_and_changes_nothing(self) -> None:
        world, audit = _ready(), FakeAuditLogStore()
        principal = WritePrincipal(id=None, tenant_id=TenantId(uuid4()))
        with pytest.raises(TenantIsolationError):
            _plan(world, audit, principal=principal)
        (entry,) = audit.entries
        assert entry.detail is not None
        assert entry.detail["outcome"] == "rejected_tenant_mismatch"
        stored = world.stations.fetch_station_by_code(world.station.code, "research")
        assert stored is not None
        assert stored.station_status is StationStatus.ONBOARDING

    def test_unknown_station_is_a_clear_error(self) -> None:
        with pytest.raises(PromotionError, match="no station"):
            _plan(_ready(), FakeAuditLogStore(), code="nope")


class TestReviewFixes:
    def test_gauge_type_is_required_when_water_level_is_measured(self) -> None:
        world = _ready()
        _set_station(
            world,
            measured_parameters=frozenset({"discharge", "water_level"}),
            water_level_datum_masl=100.0,
            water_level_gauge_type=None,
        )
        plan = _plan(world, FakeAuditLogStore())
        assert 2 in {c.number for c in plan.failing()}

    def test_level_and_discharge_with_target_discharge_needs_a_curve(self) -> None:
        world = _ready()
        _set_station(
            world,
            measured_parameters=frozenset({"discharge", "water_level"}),
            water_level_datum_masl=100.0,
            water_level_gauge_type=WaterLevelGaugeType.STAFF_OR_PRESSURE,
        )
        plan = _plan(world, FakeAuditLogStore())
        assert [c.number for c in plan.failing()] == [7]
        assert "no active rating curve" in plan.failing()[0].detail
        _add_curve(world)
        assert _plan(world, FakeAuditLogStore()).action is PromotionAction.PROMOTE

    def test_derived_discharge_in_the_window_needs_a_curve_for_any_target(
        self,
    ) -> None:
        world = _ready()
        _set_station(
            world,
            measured_parameters=frozenset({"discharge", "water_level"}),
            water_level_datum_masl=100.0,
            water_level_gauge_type=WaterLevelGaugeType.STAFF_OR_PRESSURE,
        )
        world.observations.store_observations(
            [
                dataclasses.replace(
                    make_observation(
                        station_id=world.station.id,
                        value=1.0,
                        timestamp=NOW,
                        qc_status=QcStatus.QC_PASSED,
                    ),
                    source=ObservationSource.RATING_CURVE_DERIVED,
                )
            ]
        )
        plan = plan_promotion(
            station_code=world.station.code,
            network="research",
            target="water_level",
            principal=ANY,
            stores=_stores(world),
            audit=FakeAuditLogStore(),
            resolve_model=lambda _m: _model(),  # type: ignore[return-value]
            scope_hru_name=HRU,
            scope_polygon_name=HRU,
            clock=lambda: NOW,
        )
        assert 7 in {c.number for c in plan.failing()}

    def test_passing_conditions_name_the_model_not_no_model(self) -> None:
        plan = _plan(_ready(), FakeAuditLogStore())
        details = {c.number: c.detail for c in plan.conditions}
        assert MODEL_ID in details[6]
        assert "days usable" in details[7]
        assert "no model to check" not in details[6] + details[7]

    def test_inactive_assignment_is_not_active(self) -> None:
        world = _ready(assignment=ModelAssignmentStatus.INACTIVE)
        plan = _plan(world, FakeAuditLogStore())
        assert {4, 6, 7} <= {c.number for c in plan.failing()}
        assert plan.models == ()

    @pytest.mark.parametrize("role", list(WeatherSourceRole))
    def test_inactive_weather_binding_blocks_with_polygon_intact(
        self, role: WeatherSourceRole
    ) -> None:
        plan = _plan(_ready(inactive_role=role), FakeAuditLogStore())
        assert [c.number for c in plan.failing()] == [5]

    def test_operational_without_targets_is_not_a_noop(self) -> None:
        world = _ready()
        world.stations.update_station_status(
            world.station.id, StationStatus.OPERATIONAL
        )
        _set_station(
            world, station_status=StationStatus.OPERATIONAL, forecast_targets=None
        )
        plan = _plan(world, FakeAuditLogStore())
        assert plan.action is PromotionAction.REFUSED


def _assign(
    world: World,
    model_id: ModelId,
    status: ModelAssignmentStatus = ModelAssignmentStatus.ACTIVE,
) -> None:
    world.stations.store_model_assignment(
        ModelAssignment(
            station_id=world.station.id,
            model_id=model_id,
            time_step=timedelta(hours=24),
            status=status,
            priority=1,
            created_at=NOW,
        )
    )


def _station_scoped(
    status: ModelAssignmentStatus = ModelAssignmentStatus.ACTIVE,
) -> World:
    world = _ready()
    _break_group(world)
    _assign(world, MODEL_ID, status)
    return world


def _forecast(
    world: World,
    source: str = "ifs_ecmwf",
    status: WeatherSourceStatus = WeatherSourceStatus.ACTIVE,
) -> None:
    world.stations.store_weather_source(
        StationWeatherSource(
            station_id=world.station.id,
            nwp_source=source,
            extraction_type=SpatialRepresentation.BASIN_AVERAGE,
            status=status,
            role=WeatherSourceRole.FORECAST,
        )
    )


def _weather_free_world(
    *, models: tuple[ModelId, ...] = (MODEL_ID,), forecast: bool = True
) -> World:
    world = World(station_status=StationStatus.ONBOARDING)
    basin = _basin({})
    world.basins.store_basin(basin)
    _set_station(world, basin_id=basin.id)
    for model_id in models:
        _assign(world, model_id)
    world.add_discharge(5)
    if forecast:
        _forecast(world)
    return world


def _free_model() -> object:
    model = _model()
    model.data_requirements = dataclasses.replace(  # type: ignore[attr-defined]
        model.data_requirements,  # type: ignore[attr-defined]
        past_dynamic_features=frozenset(),
        future_dynamic_features=frozenset(),
    )
    return model


def _failing(plan: PromotionPlan) -> list[int]:
    return [c.number for c in plan.failing()]


class TestStationScopedAssignments:
    def test_active_station_assignment_satisfies_the_model_condition(self) -> None:
        world = _station_scoped()
        plan = _plan(world, FakeAuditLogStore())
        assert plan.action is PromotionAction.PROMOTE
        assert plan.models == (MODEL_ID,)

    def test_inactive_station_assignment_does_not(self) -> None:
        plan = _plan(
            _station_scoped(ModelAssignmentStatus.INACTIVE), FakeAuditLogStore()
        )
        assert 4 in _failing(plan)
        assert plan.models == ()

    def test_group_assignment_still_counts(self) -> None:
        assert _plan(_ready(), FakeAuditLogStore()).models == (MODEL_ID,)

    def test_station_and_group_models_are_a_sorted_union(self) -> None:
        world = _ready()
        _assign(world, ModelId("a_station_model"))
        plan = _plan(world, FakeAuditLogStore())
        assert plan.models == (ModelId("a_station_model"), MODEL_ID)

    def test_fallback_only_assignments_are_refused(self) -> None:
        world = _ready()
        _break_group(world)
        _assign(world, PERSISTENCE_FALLBACK_MODEL_ID)
        plan = _plan(world, FakeAuditLogStore())
        assert 4 in _failing(plan)
        assert plan.models == (PERSISTENCE_FALLBACK_MODEL_ID,)

    def test_a_real_model_next_to_a_fallback_passes(self) -> None:
        world = _station_scoped()
        _assign(world, PERSISTENCE_FALLBACK_MODEL_ID)
        assert _plan(world, FakeAuditLogStore()).action is PromotionAction.PROMOTE


class TestWeatherFreeCondition:
    def _plan(
        self, world: World, *, scope: str | None = None, installed: bool = True
    ) -> PromotionPlan:
        return _plan(
            world,
            FakeAuditLogStore(),
            scope=scope,
            installed=installed,
            model_factory=_free_model,
        )

    def test_one_active_forecast_binding_passes_without_scope_or_roles(self) -> None:
        plan = self._plan(_weather_free_world())
        assert plan.action is PromotionAction.PROMOTE

    def test_missing_forecast_binding_fails(self) -> None:
        plan = self._plan(_weather_free_world(forecast=False))
        assert _failing(plan) == [5]

    def test_inactive_forecast_binding_fails(self) -> None:
        world = _weather_free_world(forecast=False)
        _forecast(world, status=WeatherSourceStatus.INACTIVE)
        assert _failing(self._plan(world)) == [5]

    def test_two_forecast_bindings_fail(self) -> None:
        world = _weather_free_world()
        _forecast(world, "icon_ch2_eps")
        assert _failing(self._plan(world)) == [5]

    def test_empty_model_set_is_not_relaxed(self) -> None:
        world = _weather_free_world(models=())
        plan = self._plan(world)
        assert {4, 5} <= set(_failing(plan))

    def test_forecast_interface_model_is_never_weather_free(self) -> None:
        class FiLike(ForecastInterfaceAdapter):
            def __init__(self) -> None:
                self.data_requirements = _free_model().data_requirements  # type: ignore[attr-defined]

        plan = _plan(
            _weather_free_world(),
            FakeAuditLogStore(),
            scope=None,
            model_factory=FiLike,
        )
        assert 5 in _failing(plan)
        assert "pass --weather-scope" in next(
            c.detail for c in plan.conditions if c.number == 5
        )

    def test_weather_using_model_still_needs_all_roles_and_scope(self) -> None:
        world = _weather_free_world()
        plan = _plan(world, FakeAuditLogStore(), scope=None)
        assert _failing(plan) == [5]
        assert "pass --weather-scope" in plan.failing()[0].detail

    def test_uninstalled_model_fails_closed_on_weather(self) -> None:
        plan = self._plan(_weather_free_world(), installed=False)
        assert {5, 6, 7} <= set(_failing(plan))
        assert "pass --weather-scope" in next(
            c.detail for c in plan.conditions if c.number == 5
        )

    def test_weather_using_group_model_makes_the_full_condition_apply(self) -> None:
        world = _weather_free_world()
        TestGroupAndModel()._group(world, ModelAssignmentStatus.ACTIVE)  # pyright: ignore[reportPrivateUsage]
        _assign(world, LINEAR_REGRESSION_DAILY_MODEL_ID)
        weather_free = {LINEAR_REGRESSION_DAILY_MODEL_ID}
        plan = plan_promotion(
            station_code=world.station.code,
            network="research",
            target="discharge",
            principal=ANY,
            stores=_stores(world),
            audit=FakeAuditLogStore(),
            resolve_model=lambda m: (  # type: ignore[return-value]
                _free_model() if m in weather_free else _model()
            ),
            scope_hru_name=None,
            scope_polygon_name=None,
            clock=lambda: NOW,
        )
        assert 5 in _failing(plan)
        assert "pass --weather-scope" in next(
            c.detail for c in plan.conditions if c.number == 5
        )


class TestTargetCondition:
    def test_target_outside_the_declared_one_is_refused(self) -> None:
        world = _ready()
        _set_station(world, forecast_targets=frozenset({"water_level"}))
        plan = _plan(world, FakeAuditLogStore(), target="discharge")
        assert _failing(plan) == [8]

    def test_target_inside_the_declared_one_passes(self) -> None:
        world = _ready()
        _set_station(
            world,
            forecast_targets=frozenset({"water_level"}),
            measured_parameters=frozenset({"discharge", "water_level"}),
            water_level_datum_masl=100.0,
            water_level_gauge_type=WaterLevelGaugeType.STAFF_OR_PRESSURE,
        )
        plan = _plan(world, FakeAuditLogStore(), target="water_level")
        assert 8 not in _failing(plan)

    def test_without_declared_targets_behaviour_is_unchanged(self) -> None:
        plan = _plan(_ready(), FakeAuditLogStore())
        assert plan.action is PromotionAction.PROMOTE
        assert any(c.number == 8 and c.ok for c in plan.conditions)

    def test_condition_is_after_the_short_circuit_and_in_the_audit_map(self) -> None:
        world, audit = _ready(), FakeAuditLogStore()
        _apply(world, audit, _plan(world, audit))
        assert _plan(world, audit, target="water_level").action is (
            PromotionAction.ALREADY_OPERATIONAL
        )
        (entry,) = audit.entries
        assert entry.detail is not None
        assert entry.detail["conditions"]["target"] is True
