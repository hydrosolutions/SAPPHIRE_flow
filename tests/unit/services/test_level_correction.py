from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.exceptions import ConfigurationError, TenantIsolationError
from sapphire_flow.services.level_correction import (
    LevelCorrectionContext,
    add_level_correction,
    change_level_correction,
    end_level_correction,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AuditEventType
from sapphire_flow.types.ids import LevelCorrectionId, TenantId
from sapphire_flow.types.level_correction import LevelCorrectionOverlapError
from tests.conftest import make_station_config
from tests.fakes.fake_stores import FakeAuditLogStore, FakeStationStore, FakeTenantStore
from tests.fakes.level_correction import FakeLevelCorrectionStore
from tests.unit.types.test_level_correction import T0, T1, record

NOW = ensure_utc(datetime(2026, 12, 1, tzinfo=UTC))


class World:
    def __init__(self, *, writable: frozenset[str] = frozenset({"chwrr"})) -> None:
        self.tenants = FakeTenantStore()
        tenant = self.tenants.ensure_tenant(
            tenant_id=TenantId(uuid4()), code="chwrr", name="T"
        )
        self.tenants.ensure_tenant(
            tenant_id=TenantId(uuid4()), code="other", name="Other"
        )
        self.stations = FakeStationStore()
        self.station = replace(
            make_station_config(code="445", network="dhm", tz="Asia/Kathmandu"),
            tenant_id=tenant.id,
        )
        self.stations.store_station(self.station)
        self.store = FakeLevelCorrectionStore()
        self.audit = FakeAuditLogStore()
        self.ctx = LevelCorrectionContext(
            identity=DeploymentIdentityConfig(
                writable_tenants=writable, global_admin=False
            ),
            tenant_code="chwrr",
            network="dhm",
            station_code="445",
            operator="op-handle",
            now=NOW,
        )

    def wiring(self) -> dict[str, object]:
        return {
            "tenants": self.tenants,
            "stations": self.stations,
            "store": self.store,
            "audit": self.audit,
        }

    def rec(self, **overrides: object):
        return record(station_id=self.station.id, **overrides)

    def add(self, **overrides: object):
        rec = self.rec(**overrides)
        add_level_correction(self.ctx, **self.wiring(), record=rec)  # type: ignore[arg-type]
        return rec


class TestAdd:
    def test_stores_the_record_and_audits_as_the_system_with_the_operator(self) -> None:
        world = World()
        rec = world.add()
        assert world.store.records == [rec]
        assert world.store.locked == [world.station.id]
        (entry,) = world.audit.entries
        assert entry.event_type is AuditEventType.LEVEL_CORRECTION_ADDED
        assert entry.actor_id is None
        assert entry.detail["operator"] == "op-handle"
        assert entry.detail["requested_by_verified"] == "false"

    def test_an_overlapping_record_is_refused_and_not_audited(self) -> None:
        world = World()
        world.add()
        with pytest.raises(LevelCorrectionOverlapError):
            world.add(valid_from=T0 + timedelta(days=1), valid_to=None)
        assert len(world.audit.entries) == 1

    def test_a_station_outside_the_tenant_is_refused(self) -> None:
        world = World(writable=frozenset({"other"}))
        with pytest.raises((TenantIsolationError, ConfigurationError)):
            world.add()
        assert world.store.records == []

    def test_a_blank_operator_is_refused(self) -> None:
        world = World()
        world.ctx = replace(world.ctx, operator=" ")
        with pytest.raises(ConfigurationError, match="operator"):
            world.add()


class TestEnd:
    def test_ends_an_open_record_and_audits(self) -> None:
        world = World()
        rec = world.add(valid_to=None)
        end_level_correction(
            world.ctx,
            **world.wiring(),  # type: ignore[arg-type]
            record_id=rec.id,
            valid_to=T1,
            reason="sensor replaced",
        )
        (stored,) = world.store.records
        assert (stored.valid_to, stored.ended_by) == (T1, "op-handle")
        assert (
            world.audit.entries[-1].event_type is AuditEventType.LEVEL_CORRECTION_ENDED
        )

    def test_an_unknown_record_is_refused(self) -> None:
        world = World()
        with pytest.raises(ConfigurationError, match="Unknown"):
            end_level_correction(
                world.ctx,
                **world.wiring(),  # type: ignore[arg-type]
                record_id=LevelCorrectionId(uuid4()),
                valid_to=T1,
                reason="x",
            )


class TestChange:
    def test_ends_the_old_record_where_the_new_one_starts(self) -> None:
        world = World()
        old = world.add(valid_to=None)
        new = world.rec(valid_from=T0 + timedelta(days=5), valid_to=None, offset_m=0.2)
        change_level_correction(
            world.ctx,
            **world.wiring(),  # type: ignore[arg-type]
            ending=old.id,
            replacement=new,
        )
        ended, added = world.store.fetch_for_station(world.station.id)
        assert ended.valid_to == new.valid_from
        assert added.id == new.id

    def test_a_refused_replacement_is_raised_after_the_end_was_applied(self) -> None:
        # The service has no transaction of its own: the end stays applied in the
        # store and the caller's transaction undoes it (proved against Postgres in
        # tests/integration/db/test_level_correction_store.py).
        world = World()
        old = world.add(valid_to=None)
        world.store.records.append(
            world.rec(
                valid_from=T0 + timedelta(days=10), valid_to=T0 + timedelta(days=20)
            )
        )
        new = world.rec(valid_from=T0 + timedelta(days=5), valid_to=None)
        with pytest.raises(LevelCorrectionOverlapError):
            change_level_correction(
                world.ctx,
                **world.wiring(),  # type: ignore[arg-type]
                ending=old.id,
                replacement=new,
            )
        assert world.store.fetch(old.id).valid_to == new.valid_from  # type: ignore[union-attr]
        assert world.store.fetch(new.id) is None
        assert [e.event_type for e in world.audit.entries][-1] is (
            AuditEventType.LEVEL_CORRECTION_ENDED
        )
