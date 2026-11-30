from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from sapphire_flow.cli import declare_station_targets as cli
from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AuditEventType, StationStatus
from sapphire_flow.types.ids import TenantId
from sapphire_flow.types.tenant import DEFAULT_TENANT_CODE
from tests.conftest import make_station_config
from tests.fakes.fake_stores import FakeAuditLogStore, FakeStationStore, FakeTenantStore

if TYPE_CHECKING:
    from sapphire_flow.types.auth import AuditEntry

NOW = ensure_utc(datetime(2026, 11, 30, tzinfo=UTC))
CODE = "TEST-001"


def _argv(target: str = "discharge", *extra: str) -> list[str]:
    return [
        "--tenant", DEFAULT_TENANT_CODE, "--network", "research", "--code", CODE,
        "--target", target, "--operator", "bea", *extra,
    ]  # fmt: skip


def _station(**kwargs: object) -> FakeStationStore:
    defaults: dict[str, object] = {
        "code": CODE,
        "network": "research",
        "station_status": StationStatus.ONBOARDING,
        "forecast_targets": None,
        "measured_parameters": frozenset({"discharge"}),
    }
    store = FakeStationStore()
    store.store_station(make_station_config(**{**defaults, **kwargs}))  # type: ignore[arg-type]
    return store


def _run(stations: FakeStationStore, argv: list[str], audit: FakeAuditLogStore) -> int:
    return cli.run_declare(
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


def _targets(stations: FakeStationStore) -> frozenset[str] | None:
    station = stations.fetch_station_by_code(CODE, "research")
    assert station is not None
    return station.forecast_targets


def _detail(entry: AuditEntry) -> dict[str, object]:
    detail: dict[str, object] | None = entry.detail  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    assert detail is not None
    return detail


class TestParser:
    def test_target_is_required_and_exactly_one(self) -> None:
        with pytest.raises(SystemExit):
            cli._build_parser().parse_args(  # pyright: ignore[reportPrivateUsage]
                [a for a in _argv() if a not in ("--target", "discharge")]
            )

    def test_target_typo_is_rejected(self) -> None:
        with pytest.raises(SystemExit):
            cli._build_parser().parse_args(_argv("dischage"))  # pyright: ignore[reportPrivateUsage]


class TestRun:
    def test_dry_run_writes_nothing(self, capsys: pytest.CaptureFixture[str]) -> None:
        stations, audit = _station(), FakeAuditLogStore()
        assert _run(stations, _argv(), audit) == 0
        assert "DRY RUN" in capsys.readouterr().out
        assert _targets(stations) is None
        assert audit.entries == []

    def test_apply_writes_target_one_audit_row_and_keeps_status(self) -> None:
        stations, audit = _station(), FakeAuditLogStore()
        assert _run(stations, _argv("discharge", "--apply"), audit) == 0
        assert _targets(stations) == frozenset({"discharge"})
        station = stations.fetch_station_by_code(CODE, "research")
        assert station is not None
        assert station.station_status is StationStatus.ONBOARDING
        [entry] = audit.entries
        assert entry.event_type is AuditEventType.STATION_TARGETS_DECLARED
        assert _detail(entry)["targets"] == ["discharge"]
        assert _detail(entry)["previous_targets"] is None
        assert _detail(entry)["operator"] == "bea"

    def test_repeat_is_no_change_and_writes_nothing(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        stations, audit = _station(), FakeAuditLogStore()
        _run(stations, _argv("discharge", "--apply"), audit)
        capsys.readouterr()
        assert _run(stations, _argv("discharge", "--apply"), audit) == 0
        assert "NO CHANGE" in capsys.readouterr().out
        assert len(audit.entries) == 1

    def test_changing_an_existing_target_records_the_previous_one(self) -> None:
        stations = _station(
            forecast_targets=frozenset({"water_level"}),
            measured_parameters=frozenset({"discharge", "water_level"}),
        )
        audit = FakeAuditLogStore()
        assert _run(stations, _argv("discharge", "--apply"), audit) == 0
        assert _detail(audit.entries[0])["previous_targets"] == ["water_level"]

    def test_operational_station_is_refused(self) -> None:
        stations, audit = (
            _station(station_status=StationStatus.OPERATIONAL),
            (FakeAuditLogStore()),
        )
        assert _run(stations, _argv("discharge", "--apply"), audit) == 3
        assert _targets(stations) is None
        assert audit.entries == []

    def test_unmeasured_underivable_target_is_refused(self) -> None:
        stations, audit = _station(), FakeAuditLogStore()
        assert _run(stations, _argv("water_level", "--apply"), audit) == 3
        assert _targets(stations) is None
        assert audit.entries == []

    def test_discharge_on_a_water_level_only_station_is_accepted(self) -> None:
        stations = _station(measured_parameters=frozenset({"water_level"}))
        assert _run(stations, _argv("discharge", "--apply"), FakeAuditLogStore()) == 0
        assert _targets(stations) == frozenset({"discharge"})

    def test_unknown_station_exits_2(self) -> None:
        argv = _argv()
        argv[argv.index(CODE)] = "nope"
        assert _run(_station(), argv, FakeAuditLogStore()) == 2

    def test_other_tenant_is_refused_with_a_row_and_no_write(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        stations, audit = _station(), FakeAuditLogStore()
        owner = TenantId(uuid4())
        station = stations.fetch_station_by_code(CODE, "research")
        assert station is not None
        stations.update_station(dataclasses.replace(station, tenant_id=owner))
        assert _run(stations, _argv("discharge", "--apply"), audit) == 3
        out = capsys.readouterr().out
        assert str(owner) not in out and str(station.id) not in out
        assert _targets(stations) is None
        [entry] = audit.entries
        assert entry.event_type is AuditEventType.STATION_TARGETS_DECLARED
