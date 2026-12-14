from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.exceptions import ConfigurationError, TenantIsolationError
from sapphire_flow.services.gauge_zero_points import (
    GaugeZeroPointContext,
    ZeroPointRequest,
    set_zero_point,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AuditEventType
from sapphire_flow.types.gauge_link import GaugeZeroPoint
from sapphire_flow.types.ids import TenantId
from tests.conftest import make_station_config
from tests.fakes.fake_stores import FakeAuditLogStore, FakeStationStore, FakeTenantStore
from tests.fakes.gauge_link import FakeGaugeLink

NOW = ensure_utc(datetime(2026, 12, 14, tzinfo=UTC))
DATUM = 1200.0


class World:
    def __init__(self, *, station_tenant: str = "chwrr") -> None:
        self.tenants = FakeTenantStore()
        ids = {
            code: self.tenants.ensure_tenant(
                tenant_id=TenantId(uuid4()), code=code, name=code
            ).id
            for code in ("chwrr", "other")
        }
        self.stations = FakeStationStore()
        self.station = replace(
            make_station_config(code="445", network="dhm", tz="Asia/Kathmandu"),
            tenant_id=ids[station_tenant],
            water_level_datum_masl=DATUM,
        )
        self.stations.store_station(self.station)
        self.link = FakeGaugeLink()
        self.audit = FakeAuditLogStore()
        self.ctx = GaugeZeroPointContext(
            identity=DeploymentIdentityConfig(
                writable_tenants=frozenset({"chwrr"}), global_admin=False
            ),
            tenant_code="chwrr",
            network="dhm",
            station_code="445",
            operator="op-handle",
            now=NOW,
        )

    def run(self, request: ZeroPointRequest, *, apply: bool = True):
        return set_zero_point(
            self.ctx,
            tenants=self.tenants,
            stations=self.stations,
            reader=self.link,
            writer=self.link,
            audit=self.audit,
            request=request,
            apply=apply,
        )

    def stored(self, kind: str) -> GaugeZeroPoint | None:
        link = self.link.fetch_for_station(self.station.id)
        assert link is not None
        return getattr(link, kind)


class TestRequest:
    def test_a_request_that_sets_nothing_is_refused(self) -> None:
        with pytest.raises(ValueError, match="nothing to set"):
            ZeroPointRequest(gauge_kind="automatic")

    def test_a_feed_offset_on_the_manual_row_is_refused(self) -> None:
        with pytest.raises(ValueError, match="automatic"):
            ZeroPointRequest(gauge_kind="manual", feed_offset_m=0.1)

    @pytest.mark.parametrize("offset", [1.01, -1.01])
    def test_an_offset_above_one_metre_is_refused(self, offset: float) -> None:
        with pytest.raises(ValueError, match="1.0"):
            ZeroPointRequest(gauge_kind="automatic", feed_offset_m=offset)

    @pytest.mark.parametrize("offset", [1.0, -1.0])
    def test_an_offset_of_exactly_one_metre_is_accepted(self, offset: float) -> None:
        assert ZeroPointRequest(gauge_kind="automatic", feed_offset_m=offset)

    @pytest.mark.parametrize("value", [float("nan"), float("inf")])
    def test_a_non_finite_value_is_refused(self, value: float) -> None:
        with pytest.raises(ValueError, match="finite"):
            ZeroPointRequest(gauge_kind="manual", zero_point_masl=value)

    def test_a_blank_note_is_refused(self) -> None:
        with pytest.raises(ValueError, match="note"):
            ZeroPointRequest(gauge_kind="manual", zero_point_masl=1.0, note="  ")


class TestSet:
    def test_creates_the_location_and_the_row_when_none_exist(self) -> None:
        world = World()
        change = world.run(
            ZeroPointRequest(gauge_kind="manual", zero_point_masl=1201.5)
        )
        assert world.link.writes == ["create_location", "insert_zero_point"]
        assert change.old is None
        assert world.stored("manual") == GaugeZeroPoint(
            gauge_kind="manual",
            zero_point_masl=1201.5,
            datum_status="assumed",
            feed_offset_m=None,
        )

    def test_inserts_a_missing_kind_next_to_an_existing_one(self) -> None:
        world = World()
        world.run(ZeroPointRequest(gauge_kind="manual", zero_point_masl=1201.5))
        world.link.writes.clear()
        world.run(ZeroPointRequest(gauge_kind="automatic", zero_point_masl=DATUM))
        assert world.link.writes == ["insert_zero_point"]

    def test_updates_an_existing_row_keeping_the_fields_not_given(self) -> None:
        world = World()
        world.run(
            ZeroPointRequest(
                gauge_kind="automatic", zero_point_masl=DATUM, feed_offset_m=0.1
            )
        )
        world.link.writes.clear()
        world.run(ZeroPointRequest(gauge_kind="automatic", datum_status="confirmed"))
        assert world.link.writes == ["update_zero_point"]
        assert world.stored("automatic") == GaugeZeroPoint(
            gauge_kind="automatic",
            zero_point_masl=DATUM,
            datum_status="confirmed",
            feed_offset_m=0.1,
        )

    def test_an_update_without_a_note_keeps_the_stored_note(self) -> None:
        world = World()
        world.run(
            ZeroPointRequest(gauge_kind="manual", zero_point_masl=1.0, note="first")
        )
        world.run(ZeroPointRequest(gauge_kind="manual", datum_status="confirmed"))
        (location_id,) = world.link.locations.values()
        assert world.link.notes[(location_id, "manual")] == "first"

    def test_confirming_without_a_zero_point_is_refused(self) -> None:
        world = World()
        with pytest.raises(ConfigurationError, match="zero point"):
            world.run(ZeroPointRequest(gauge_kind="manual", datum_status="confirmed"))
        assert world.link.writes == []

    def test_an_unknown_station_is_refused(self) -> None:
        world = World()
        world.ctx = replace(world.ctx, station_code="nope")
        with pytest.raises(ConfigurationError, match="station"):
            world.run(ZeroPointRequest(gauge_kind="manual", zero_point_masl=1.0))


class TestStationLock:
    @pytest.mark.parametrize("apply", [True, False])
    def test_the_station_is_locked_before_the_row_is_read(self, apply: bool) -> None:
        world = World()
        world.run(
            ZeroPointRequest(gauge_kind="manual", zero_point_masl=1.0), apply=apply
        )
        assert world.link.locked == [world.station.id]
        assert world.link.calls.index("lock") < world.link.calls.index("read")


class TestDryRun:
    def test_writes_nothing_and_audits_nothing(self) -> None:
        world = World()
        change = world.run(
            ZeroPointRequest(gauge_kind="manual", zero_point_masl=1201.5), apply=False
        )
        assert world.link.writes == []
        assert world.audit.entries == []
        assert world.link.fetch_for_station(world.station.id) is None
        assert change.applied is False
        assert change.new.zero_point_masl == 1201.5

    def test_still_refuses_what_apply_would_refuse(self) -> None:
        world = World()
        with pytest.raises(ConfigurationError, match="zero point"):
            world.run(
                ZeroPointRequest(gauge_kind="manual", datum_status="confirmed"),
                apply=False,
            )


class TestTenantIsolation:
    def test_a_station_of_another_tenant_is_refused_and_nothing_is_written(
        self,
    ) -> None:
        world = World(station_tenant="other")
        with pytest.raises(TenantIsolationError):
            world.run(ZeroPointRequest(gauge_kind="manual", zero_point_masl=1.0))
        assert world.link.writes == []


class TestAudit:
    def test_one_system_row_with_old_and_new_values_and_the_operator(self) -> None:
        world = World()
        world.run(
            ZeroPointRequest(
                gauge_kind="automatic", zero_point_masl=DATUM, feed_offset_m=0.05
            )
        )
        world.audit._entries.clear()  # noqa: SLF001
        world.run(
            ZeroPointRequest(
                gauge_kind="automatic", datum_status="confirmed", feed_offset_m=0.1
            )
        )
        (entry,) = world.audit.entries
        assert entry.event_type is AuditEventType.GAUGE_ZERO_POINT_SET
        assert entry.actor_id is None
        assert entry.detail is not None
        assert entry.detail["operator"] == "op-handle"
        assert entry.detail["station_code"] == "445"
        assert entry.detail["gauge_kind"] == "automatic"
        assert entry.detail["old"] == {
            "zero_point_masl": DATUM,
            "datum_status": "assumed",
            "feed_offset_m": 0.05,
        }
        assert entry.detail["new"] == {
            "zero_point_masl": DATUM,
            "datum_status": "confirmed",
            "feed_offset_m": 0.1,
        }

    def test_a_first_write_records_no_old_values(self) -> None:
        world = World()
        world.run(ZeroPointRequest(gauge_kind="manual", zero_point_masl=1201.5))
        (entry,) = world.audit.entries
        assert entry.detail is not None
        assert entry.detail["old"] is None


class TestDatumParity:
    def _confirm(self, world: World, zero: float, note: str | None) -> None:
        world.run(
            ZeroPointRequest(
                gauge_kind="automatic",
                zero_point_masl=zero,
                datum_status="confirmed",
                note=note,
            )
        )

    def test_confirming_a_value_different_from_the_station_datum_needs_a_note(
        self,
    ) -> None:
        world = World()
        with pytest.raises(ConfigurationError, match="--note"):
            self._confirm(world, DATUM + 0.03, None)
        assert world.link.writes == []

    def test_a_note_lets_it_through_and_is_stored(self) -> None:
        world = World()
        self._confirm(world, DATUM + 0.03, "survey 2026-12-01, instruction on file")
        (location_id,) = world.link.locations.values()
        assert world.link.notes[(location_id, "automatic")] == (
            "survey 2026-12-01, instruction on file"
        )

    def test_confirming_the_station_datum_needs_no_note(self) -> None:
        world = World()
        self._confirm(world, DATUM, None)
        assert world.stored("automatic") is not None

    def test_an_assumed_value_needs_no_note(self) -> None:
        world = World()
        world.run(ZeroPointRequest(gauge_kind="automatic", zero_point_masl=DATUM + 1))
        assert world.stored("automatic") is not None

    def test_an_offset_only_update_of_a_confirmed_off_datum_row_needs_no_new_note(
        self,
    ) -> None:
        world = World()
        self._confirm(world, DATUM + 0.03, "instruction")
        world.run(ZeroPointRequest(gauge_kind="automatic", feed_offset_m=0.05))
        stored = world.stored("automatic")
        assert stored is not None and stored.feed_offset_m == 0.05

    def test_the_manual_row_is_not_held_to_the_station_datum(self) -> None:
        world = World()
        world.run(
            ZeroPointRequest(
                gauge_kind="manual", zero_point_masl=DATUM + 1, datum_status="confirmed"
            )
        )
        assert world.stored("manual") is not None

    @pytest.mark.parametrize("datum", [float("nan"), float("inf")])
    def test_a_non_finite_station_datum_counts_as_different(self, datum: float) -> None:
        world = World()
        world.stations.store_station(
            replace(world.station, water_level_datum_masl=datum)
        )
        with pytest.raises(ConfigurationError, match="--note"):
            self._confirm(world, DATUM, None)

    def test_only_a_status_on_a_discrepant_row_needs_a_note(self) -> None:
        world = World()
        world.run(ZeroPointRequest(gauge_kind="automatic", zero_point_masl=DATUM + 1))
        with pytest.raises(ConfigurationError, match="--note"):
            world.run(
                ZeroPointRequest(gauge_kind="automatic", datum_status="confirmed")
            )

    def test_only_a_zero_point_on_a_confirmed_row_needs_a_note(self) -> None:
        world = World()
        self._confirm(world, DATUM, None)
        with pytest.raises(ConfigurationError, match="--note"):
            world.run(
                ZeroPointRequest(gauge_kind="automatic", zero_point_masl=DATUM + 1)
            )

    def test_a_station_without_a_datum_counts_as_different(self) -> None:
        world = World()
        world.stations.store_station(
            replace(world.station, water_level_datum_masl=None)
        )
        with pytest.raises(ConfigurationError, match="--note"):
            self._confirm(world, DATUM, None)
