from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from sapphire_flow.cli import bind_station_forecast_source as cli
from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.services.nepal_onboarding import (
    _bindings_to_add,  # pyright: ignore[reportPrivateUsage]
    forecast_binding,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    AuditEventType,
    SpatialRepresentation,
    StationKind,
    StationStatus,
    WeatherSourceRole,
    WeatherSourceStatus,
)
from sapphire_flow.types.ids import TenantId
from sapphire_flow.types.station import StationWeatherSource
from sapphire_flow.types.tenant import DEFAULT_TENANT_CODE
from tests.conftest import make_station_config
from tests.fakes.fake_stores import FakeAuditLogStore, FakeStationStore, FakeTenantStore

if TYPE_CHECKING:
    from sapphire_flow.types.station import StationConfig

NOW = ensure_utc(datetime(2026, 11, 30, tzinfo=UTC))
CODE = "TEST-001"


def _argv(source: str = "ifs_ecmwf", *extra: str) -> list[str]:
    return [
        "--tenant", DEFAULT_TENANT_CODE, "--network", "research", "--code", CODE,
        "--nwp-source", source, "--operator", "bea", *extra,
    ]  # fmt: skip


def _store(**kwargs: object) -> tuple[FakeStationStore, StationConfig]:
    defaults: dict[str, object] = {
        "code": CODE,
        "network": "research",
        "station_status": StationStatus.ONBOARDING,
    }
    store = FakeStationStore()
    station = make_station_config(**{**defaults, **kwargs})  # type: ignore[arg-type]
    store.store_station(station)
    return store, station


def _source(
    station: StationConfig,
    nwp_source: str = "ifs_ecmwf",
    *,
    role: WeatherSourceRole = WeatherSourceRole.FORECAST,
    extraction: SpatialRepresentation = SpatialRepresentation.BASIN_AVERAGE,
    status: WeatherSourceStatus = WeatherSourceStatus.ACTIVE,
) -> StationWeatherSource:
    return StationWeatherSource(
        station_id=station.id,
        nwp_source=nwp_source,
        extraction_type=extraction,
        status=status,
        role=role,
    )


def _run(stations: FakeStationStore, argv: list[str], audit: FakeAuditLogStore) -> int:
    return cli.run_bind(
        cli._build_parser().parse_args(argv),  # pyright: ignore[reportPrivateUsage]
        identity=DeploymentIdentityConfig(
            writable_tenants=frozenset({DEFAULT_TENANT_CODE}),
            global_admin=False,
            promotion_allowed=False,
        ),
        tenants=FakeTenantStore(),
        stations=stations,
        audit=audit,
        clock=lambda: NOW,
    )


class TestParser:
    def test_unknown_source_is_a_usage_error(self) -> None:
        with pytest.raises(SystemExit) as exc:
            cli._build_parser().parse_args(_argv("era5_land"))  # pyright: ignore[reportPrivateUsage]
        assert exc.value.code == 2


class TestRun:
    def test_dry_run_writes_nothing(self) -> None:
        stations, station = _store()
        audit = FakeAuditLogStore()
        assert _run(stations, _argv(), audit) == 0
        assert stations.fetch_weather_sources(station.id) == []
        assert audit.entries == []

    @pytest.mark.parametrize("source", ["icon_ch2_eps", "ifs_ecmwf"])
    def test_apply_writes_one_binding_and_one_audit_row(self, source: str) -> None:
        stations, station = _store()
        audit = FakeAuditLogStore()
        assert _run(stations, _argv(source, "--apply"), audit) == 0
        assert stations.fetch_weather_sources(station.id) == [_source(station, source)]
        stored = stations.fetch_station_by_code(CODE, "research")
        assert stored is not None
        assert stored.station_status is StationStatus.ONBOARDING
        [entry] = audit.entries
        assert entry.event_type is AuditEventType.STATION_WEATHER_SOURCE_BOUND

    def test_ifs_binding_equals_the_nepal_writer(self) -> None:
        stations, station = _store()
        _run(stations, _argv("ifs_ecmwf", "--apply"), FakeAuditLogStore())
        assert stations.fetch_weather_sources(station.id) == [
            forecast_binding(station.id)
        ]

    def test_repeat_is_no_change(self, capsys: pytest.CaptureFixture[str]) -> None:
        stations, _ = _store()
        audit = FakeAuditLogStore()
        _run(stations, _argv("ifs_ecmwf", "--apply"), audit)
        capsys.readouterr()
        assert _run(stations, _argv("ifs_ecmwf", "--apply"), audit) == 0
        assert "NO CHANGE" in capsys.readouterr().out
        assert len(audit.entries) == 1

    def test_later_nepal_full_setup_accepts_the_binding_unchanged(self) -> None:
        stations, station = _store()
        _run(stations, _argv("ifs_ecmwf", "--apply"), FakeAuditLogStore())
        to_add = _bindings_to_add(
            station.id, stations.fetch_weather_sources(station.id)
        )
        assert {b.role for b in to_add} == {
            WeatherSourceRole.REANALYSIS,
            WeatherSourceRole.OPERATIONAL,
        }

    def test_operational_station_is_refused(self) -> None:
        stations, station = _store(station_status=StationStatus.OPERATIONAL)
        assert _run(stations, _argv("ifs_ecmwf", "--apply"), FakeAuditLogStore()) == 3
        assert stations.fetch_weather_sources(station.id) == []

    def test_weather_station_is_refused(self) -> None:
        stations, station = _store(station_kind=StationKind.WEATHER)
        assert _run(stations, _argv("ifs_ecmwf", "--apply"), FakeAuditLogStore()) == 3
        assert stations.fetch_weather_sources(station.id) == []

    @pytest.mark.parametrize(
        "existing",
        [
            {"nwp_source": "icon_ch2_eps"},
            {"extraction": SpatialRepresentation.POINT},
            {"status": WeatherSourceStatus.INACTIVE},
        ],
        ids=["other_source", "other_extraction", "inactive"],
    )
    def test_non_identical_forecast_binding_is_refused(
        self, existing: dict[str, object]
    ) -> None:
        stations, station = _store()
        stations.store_weather_source(_source(station, **existing))  # type: ignore[arg-type]
        before = stations.fetch_weather_sources(station.id)
        audit = FakeAuditLogStore()
        assert _run(stations, _argv("ifs_ecmwf", "--apply"), audit) == 3
        assert stations.fetch_weather_sources(station.id) == before
        assert audit.entries == []

    def test_same_source_in_another_role_is_refused(self) -> None:
        stations, station = _store()
        stations.store_weather_source(
            _source(station, role=WeatherSourceRole.REANALYSIS)
        )
        audit = FakeAuditLogStore()
        assert _run(stations, _argv("ifs_ecmwf", "--apply"), audit) == 3
        assert audit.entries == []

    def test_store_role_conflict_backstop_exits_3_without_a_success_row(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sapphire_flow.exceptions import ConfigurationError

        stations, _ = _store()

        def conflict(_source: StationWeatherSource) -> None:
            raise ConfigurationError("role conflict")

        monkeypatch.setattr(stations, "store_weather_source", conflict)
        audit = FakeAuditLogStore()
        assert _run(stations, _argv("ifs_ecmwf", "--apply"), audit) == 3
        assert audit.entries == []

    def test_unknown_station_exits_2(self) -> None:
        argv = _argv()
        argv[argv.index(CODE)] = "nope"
        assert _run(_store()[0], argv, FakeAuditLogStore()) == 2

    def test_other_tenant_is_refused_with_a_row_and_no_write(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        stations, station = _store()
        owner = TenantId(uuid4())
        stations.update_station(dataclasses.replace(station, tenant_id=owner))
        audit = FakeAuditLogStore()
        assert _run(stations, _argv("ifs_ecmwf", "--apply"), audit) == 3
        out = capsys.readouterr().out
        assert str(owner) not in out and str(station.id) not in out
        assert stations.fetch_weather_sources(station.id) == []
        [entry] = audit.entries
        assert entry.event_type is AuditEventType.STATION_WEATHER_SOURCE_BOUND
