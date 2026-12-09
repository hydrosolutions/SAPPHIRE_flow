import inspect
from dataclasses import replace
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from sapphire_flow.adapters.dhm_files import parse_daily_flow
from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.exceptions import ConfigurationError, TenantIsolationError
from sapphire_flow.services.reference_discharge_import import (
    ReferenceDischargeRequest,
    import_reference_discharge,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AuditEventType
from sapphire_flow.types.ids import TenantId
from tests.conftest import make_station_config
from tests.fakes.fake_stores import (
    FakeAuditLogStore,
    FakeStationStore,
    FakeTenantStore,
)
from tests.fakes.reference_discharge import FakeReferenceDischargeStore

NOW = ensure_utc(datetime(2026, 12, 1, tzinfo=UTC))
HEAD = "Daily Flow of Station: 445 in m3/s\n2024\n"
TEXT = HEAD + "01/Jan/2024,10\n02/Jan/2024,11.5\n03/Jan/2024,0\n"
CHANGED = HEAD + "01/Jan/2024,10\n02/Jan/2024,12.5\n03/Jan/2024,0\n"
EXTENDED = TEXT + "04/Jan/2024,9\n"
SHA_A = "a" * 64
SHA_B = "b" * 64


class World:
    def __init__(self, *, tenant_code: str = "chwrr") -> None:
        self.tenants = FakeTenantStore()
        tenant = self.tenants.ensure_tenant(
            tenant_id=TenantId(uuid4()), code=tenant_code, name="T"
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
        self.reference = FakeReferenceDischargeStore()
        self.audit = FakeAuditLogStore()

    def run(
        self,
        text: str = TEXT,
        *,
        delivery_id: str = "d1",
        sha256: str = SHA_A,
        operator: str = "op",
        tenant: str = "chwrr",
        writable: frozenset[str] = frozenset({"chwrr"}),
        now: object = NOW,
    ):
        return import_reference_discharge(
            ReferenceDischargeRequest(
                file=parse_daily_flow(text),
                sha256=sha256,
                source_file="DFL_445.txt",
                delivery_id=delivery_id,
                tenant_code=tenant,
                network="dhm",
                operator=operator,
            ),
            identity=DeploymentIdentityConfig(
                writable_tenants=writable, global_admin=False
            ),
            tenants=self.tenants,
            stations=self.stations,
            reference=self.reference,
            audit=self.audit,
            now=now,  # type: ignore[arg-type]
        )


class TestImport:
    def test_stores_days_in_the_reference_table_and_never_in_observations(
        self,
    ) -> None:
        world = World()
        result = world.run()
        assert (result.inserted, result.already_present) == (3, 0)
        assert sorted(r["discharge_m3s"] for r in world.reference.rows) == [
            0.0,
            10.0,
            11.5,
        ]
        assert {r["day"] for r in world.reference.rows} == {
            date(2024, 1, 1),
            date(2024, 1, 2),
            date(2024, 1, 3),
        }
        assert "observation" not in " ".join(
            inspect.signature(import_reference_discharge).parameters
        )
        assert world.reference.locked == [world.station.id]

    def test_writes_one_audit_row_without_values(self) -> None:
        world = World()
        world.run()
        (entry,) = world.audit.entries
        assert entry.event_type is AuditEventType.DELIVERY_IMPORTED
        assert entry.detail["command"] == "reference_daily_discharge"
        assert entry.detail["source_sha256"] == SHA_A
        assert "11.5" not in str(entry.detail)

    def test_replay_is_a_noop_with_no_second_audit_row(self) -> None:
        world = World()
        world.run()
        again = world.run()
        assert (again.inserted, again.already_present) == (0, 3)
        assert len(world.reference.rows) == 3
        assert len(world.audit.entries) == 1

    def test_an_overlapping_delivery_adds_only_the_new_days(self) -> None:
        world = World()
        world.run()
        result = world.run(EXTENDED, delivery_id="d2", sha256=SHA_B)
        assert (result.inserted, result.already_present) == (1, 3)
        assert len(world.reference.rows) == 4
        assert len(world.audit.entries) == 2


class TestDeliveryLedger:
    def test_an_all_overlap_delivery_binds_its_id_to_its_digest(self) -> None:
        world = World()
        world.run()
        result = world.run(delivery_id="d2", sha256=SHA_B)
        assert (result.inserted, result.already_present) == (0, 3)
        assert len(world.reference.rows) == 3
        assert len(world.audit.entries) == 2
        with pytest.raises(ConfigurationError, match="different file"):
            world.run(delivery_id="d2", sha256="c" * 64)

    def test_a_replay_of_an_all_overlap_delivery_writes_nothing_more(self) -> None:
        world = World()
        world.run()
        world.run(delivery_id="d2", sha256=SHA_B)
        world.run(delivery_id="d2", sha256=SHA_B)
        assert len(world.reference.deliveries) == 2
        assert len(world.audit.entries) == 2


class TestConflicts:
    def test_a_different_value_for_a_stored_day_is_refused_and_nothing_written(
        self,
    ) -> None:
        world = World()
        world.run()
        with pytest.raises(ConfigurationError, match="insert-only"):
            world.run(CHANGED, delivery_id="d2", sha256=SHA_B)
        assert len(world.reference.rows) == 3
        assert len(world.audit.entries) == 1

    def test_a_delivery_id_cannot_be_reused_for_another_file(self) -> None:
        world = World()
        world.run()
        with pytest.raises(ConfigurationError, match="different file"):
            world.run(EXTENDED, sha256=SHA_B)
        assert len(world.reference.rows) == 3


class TestRequestLabels:
    @pytest.mark.parametrize("bad", ["", "   ", " d1", "d1 ", "x" * 129])
    def test_a_bad_delivery_id_never_reaches_the_store(self, bad: str) -> None:
        world = World()
        with pytest.raises(ConfigurationError, match="delivery id"):
            world.run(delivery_id=bad)
        assert world.reference.rows == []
        assert world.reference.locked == []

    def test_a_blank_operator_never_reaches_the_store(self) -> None:
        world = World()
        with pytest.raises(ConfigurationError, match="operator"):
            world.run(operator=" ")
        assert world.reference.rows == []

    @pytest.mark.parametrize("bad", ["", "a" * 63, "A" * 64])
    def test_a_malformed_digest_is_refused(self, bad: str) -> None:
        with pytest.raises(ConfigurationError, match="sha256"):
            World().run(sha256=bad)


class TestSanityChecks:
    def test_unknown_station_is_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="registered station"):
            World().run(TEXT.replace("445", "446"))

    def test_the_current_nepal_day_is_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="past days"):
            World().run(now=ensure_utc(datetime(2024, 1, 3, 1, tzinfo=UTC)))

    def test_an_implausibly_large_value_is_refused_without_writing(self) -> None:
        world = World()
        with pytest.raises(ConfigurationError, match="implausibly"):
            world.run(HEAD + "01/Jan/2024,1e9\n")
        assert world.reference.rows == []


class TestTenantIsolation:
    def test_an_operator_scoped_to_another_tenant_is_refused_before_any_write(
        self,
    ) -> None:
        world = World()
        with pytest.raises(TenantIsolationError):
            world.run(tenant="other", writable=frozenset({"other"}))
        assert world.reference.rows == []
        assert world.reference.locked == []
