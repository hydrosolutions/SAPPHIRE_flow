import inspect
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from sapphire_flow.adapters.dhm_files import parse_staff_gauge
from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.exceptions import ConfigurationError, TenantIsolationError
from sapphire_flow.services.manual_stage_import import (
    ManualStageRequest,
    import_manual_stage,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AuditEventType, InterpolationMethod
from sapphire_flow.types.ids import RatingCurveId, TenantId
from sapphire_flow.types.rating_curve import RatingCurve
from tests.conftest import make_station_config
from tests.fakes.fake_stores import (
    FakeAuditLogStore,
    FakeRatingCurveStore,
    FakeStationStore,
    FakeTenantStore,
)
from tests.fakes.manual_stage import FakeManualStageStore

NOW = ensure_utc(datetime(2026, 12, 1, tzinfo=UTC))
HEAD = "Staff Gauge Readings of Station: 445 in m\n2024\n"
TEXT = HEAD + "01/Jan/2024,08:00,1.00\n01/Jan/2024,12:00,1.25\n01/Jan/2024,16:00,1.50\n"
CHANGED = (
    HEAD + "01/Jan/2024,08:00,1.00\n01/Jan/2024,12:00,1.35\n01/Jan/2024,16:00,1.50\n"
)


class World:
    def __init__(self, *, with_rating: bool = True, tenant_code: str = "chwrr") -> None:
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
        self.ratings = FakeRatingCurveStore()
        if with_rating:
            self.ratings.store_rating_curve(
                RatingCurve(
                    id=RatingCurveId(uuid4()),
                    station_id=self.station.id,
                    version=1,
                    valid_from=ensure_utc(datetime(2000, 1, 1, tzinfo=UTC)),
                    valid_to=None,
                    points=[
                        {"water_level": 0.5, "discharge": 1.0},
                        {"water_level": 3.0, "discharge": 50.0},
                    ],
                    interpolation=InterpolationMethod.LINEAR,
                    uploaded_by=None,
                    created_at=NOW,
                )
            )
        self.manual = FakeManualStageStore()
        self.audit = FakeAuditLogStore()

    def run(
        self,
        text: str = TEXT,
        *,
        delivery_id: str = "d1",
        supersede: bool = False,
        stage_reference: str = "assumed_same_as_rating",
        operator: str = "op",
        tenant: str = "chwrr",
        writable: frozenset[str] = frozenset({"chwrr"}),
    ):
        return import_manual_stage(
            ManualStageRequest(
                file=parse_staff_gauge(text),
                sha256="a" * 64,
                source_file="GHT_445.txt",
                delivery_id=delivery_id,
                stage_reference=stage_reference,  # type: ignore[arg-type]
                supersede=supersede,
                tenant_code=tenant,
                network="dhm",
                operator=operator,
            ),
            identity=DeploymentIdentityConfig(
                writable_tenants=writable, global_admin=False
            ),
            tenants=self.tenants,
            stations=self.stations,
            ratings=self.ratings,
            manual=self.manual,
            audit=self.audit,
            now=NOW,
        )


class TestImport:
    def test_stores_rows_in_the_manual_table_and_never_in_observations(self) -> None:
        world = World()
        result = world.run()
        assert result.inserted == 3
        assert sorted(world.manual.current().values()) == [1.0, 1.25, 1.5]
        assert "observation" not in " ".join(
            inspect.signature(import_manual_stage).parameters
        )
        assert world.manual.locked == [world.station.id]

    def test_writes_one_audit_row(self) -> None:
        world = World()
        world.run()
        (entry,) = world.audit.entries
        assert entry.event_type is AuditEventType.DELIVERY_IMPORTED
        assert entry.detail["command"] == "manual_stage"
        assert "stage_m" not in str(entry.detail)

    def test_replay_is_a_noop_with_no_second_audit_row(self) -> None:
        world = World()
        world.run()
        again = world.run()
        assert (again.inserted, again.replayed) == (0, 3)
        assert len(world.manual.rows) == 3
        assert len(world.audit.entries) == 1

    def test_same_delivery_id_with_different_content_is_refused(self) -> None:
        world = World()
        world.run()
        with pytest.raises(ConfigurationError, match="different content"):
            world.run(CHANGED)


class TestConflicts:
    def test_later_delivery_with_a_different_value_is_rejected(self) -> None:
        world = World()
        world.run()
        with pytest.raises(ConfigurationError, match="--supersede"):
            world.run(CHANGED, delivery_id="d2")
        assert len(world.manual.rows) == 3

    def test_supersede_keeps_the_old_row_and_replaces_the_current_one(self) -> None:
        world = World()
        world.run()
        result = world.run(CHANGED, delivery_id="d2", supersede=True)
        assert (result.inserted, result.superseded, result.redundant) == (1, 1, 2)
        assert len(world.manual.rows) == 6
        assert sorted(world.manual.current().values()) == [1.0, 1.35, 1.5]

    def test_replaying_a_superseded_delivery_leaves_the_current_row_unchanged(
        self,
    ) -> None:
        world = World()
        world.run()
        world.run(CHANGED, delivery_id="d2", supersede=True)
        replay = world.run(TEXT, delivery_id="d1")
        assert (replay.inserted, replay.replayed) == (0, 3)
        assert sorted(world.manual.current().values()) == [1.0, 1.35, 1.5]

    def test_identical_values_add_history_not_a_second_current_row(
        self,
    ) -> None:
        world = World()
        world.run()
        result = world.run(TEXT, delivery_id="d2")
        assert (result.inserted, result.redundant) == (0, 3)
        assert len(world.manual.current()) == 3
        assert len(world.manual.fetch_delivery_values(world.station.id, "d2")) == 3

    def test_replaying_a_repeating_delivery_never_overwrites_a_later_correction(
        self,
    ) -> None:
        world = World()
        world.run()  # A
        world.run(TEXT, delivery_id="b")  # B repeats A's values
        world.run(CHANGED, delivery_id="c", supersede=True)  # C corrects one value
        for supersede in (False, True):
            replay = world.run(TEXT, delivery_id="b", supersede=supersede)
            assert (replay.inserted, replay.superseded) == (0, 0)
        assert sorted(world.manual.current().values()) == [1.0, 1.35, 1.5]

    def test_a_superseded_delivery_replayed_with_supersede_does_not_restore_it(
        self,
    ) -> None:
        world = World()
        world.run()
        world.run(CHANGED, delivery_id="d2", supersede=True)
        replay = world.run(TEXT, delivery_id="d1", supersede=True)
        assert (replay.inserted, replay.superseded) == (0, 0)
        assert sorted(world.manual.current().values()) == [1.0, 1.35, 1.5]

    def test_replay_with_a_different_stage_reference_is_refused(self) -> None:
        world = World()
        world.run()
        with pytest.raises(ConfigurationError, match="stage reference"):
            world.run(stage_reference="confirmed_same_as_rating")

    def test_new_timestamps_under_an_imported_delivery_id_are_refused(self) -> None:
        world = World()
        world.run()
        longer = TEXT + "01/Jan/2024,18:00,1.6\n"
        with pytest.raises(ConfigurationError, match="different content"):
            world.run(longer)
        assert len(world.manual.rows) == 3

    def test_a_file_missing_rows_of_the_imported_delivery_id_is_refused(self) -> None:
        world = World()
        world.run()
        shorter = HEAD + "01/Jan/2024,08:00,1.00\n"
        with pytest.raises(ConfigurationError, match="different content"):
            world.run(shorter)


class TestRequestLabels:
    @pytest.mark.parametrize("bad", ["", "   ", " d1", "d1 ", "x" * 129])
    def test_a_bad_delivery_id_never_reaches_the_store(self, bad: str) -> None:
        world = World()
        with pytest.raises(ConfigurationError, match="delivery id"):
            world.run(delivery_id=bad)
        assert world.manual.rows == []
        assert world.manual.locked == []

    def test_a_blank_operator_never_reaches_the_store(self) -> None:
        world = World()
        with pytest.raises(ConfigurationError, match="operator"):
            world.run(operator=" ")
        assert world.manual.rows == []


class TestSanityChecks:
    def test_an_accepted_file_replays_after_the_rating_tables_are_gone(self) -> None:
        world = World()
        world.run()
        world.ratings = FakeRatingCurveStore()
        replay = world.run()
        assert (replay.inserted, replay.replayed) == (0, 3)

    def test_implausible_stage_is_rejected_without_writing(self) -> None:
        world = World()
        with pytest.raises(ConfigurationError, match="plausible range"):
            world.run(HEAD + "01/Jan/2024,08:00,45.0\n")
        assert world.manual.rows == []

    def test_a_station_without_rating_tables_cannot_be_judged(self) -> None:
        with pytest.raises(ConfigurationError, match="rating tables"):
            World(with_rating=False).run()

    def test_unknown_station_is_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="registered station"):
            World().run(TEXT.replace("445", "446"))

    def test_future_readings_are_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="past readings"):
            World().run(HEAD.replace("2024", "2027") + "01/Jan/2027,08:00,1\n")


class TestTenantIsolation:
    def test_an_operator_scoped_to_another_tenant_is_refused_before_any_write(
        self,
    ) -> None:
        world = World()
        with pytest.raises(TenantIsolationError):
            world.run(tenant="other", writable=frozenset({"other"}))
        assert world.manual.rows == []
        assert world.manual.locked == []
