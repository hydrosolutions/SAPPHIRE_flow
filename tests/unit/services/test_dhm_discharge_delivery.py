from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from sapphire_flow.adapters.dhm_files import parse_daily_flow
from sapphire_flow.adapters.nepal_local_day import nepal_day_start
from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.dhm_discharge_delivery import (
    DischargeDeliveryFile,
    import_discharge_file,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.dhm_delivery import OCTOBER_DELIVERY_ID
from sapphire_flow.types.domain import QcRuleParams, QcRuleSet
from sapphire_flow.types.enums import ObservationSource, QcStatus
from sapphire_flow.types.ids import TenantId
from tests.conftest import make_station_config
from tests.fakes.fake_stores import (
    FakeAuditLogStore,
    FakeObservationStore,
    FakeStationStore,
    FakeTenantStore,
)

NOW = ensure_utc(datetime(2026, 12, 1, tzinfo=UTC))
TEXT = (
    "Daily Flow of Station: 445 in m3/s\n2013\n"
    "01/Jan/2013,10\n02/Jan/2013,20\n03/Jan/2013,30\n"
)


@pytest.fixture
def scope() -> dict:
    tenants = FakeTenantStore()
    tenant = tenants.ensure_tenant(
        tenant_id=TenantId(uuid4()), code="chwrr", name="CHWRR"
    )
    stations = FakeStationStore()
    station = replace(
        make_station_config(code="445", network="dhm", tz="Asia/Kathmandu"),
        tenant_id=tenant.id,
    )
    stations.store_station(station)
    return dict(
        identity=DeploymentIdentityConfig(
            writable_tenants=frozenset({"chwrr"}), global_admin=False
        ),
        tenants=tenants,
        stations=stations,
        observations=FakeObservationStore(),
        audit=FakeAuditLogStore(),
        now=NOW,
        overrides=[],
        rules=QcRuleSet(
            version="1",
            rules=(
                QcRuleParams(
                    rule_id="range_check",
                    rule_version="1",
                    parameter="discharge",
                    time_step=timedelta(days=1),
                    thresholds={"value_min": 0, "value_max": 25},
                    network="dhm",
                ),
            ),
        ),
    )


def delivery(text: str = TEXT) -> DischargeDeliveryFile:
    return DischargeDeliveryFile(source=parse_daily_flow(text), sha256="a" * 64)


class TestImportDischargeFile:
    def test_import_retains_provenance_and_real_qc(self, scope: dict) -> None:
        station = scope["stations"].fetch_station_by_code("445", "dhm")
        result = import_discharge_file(delivery(), **scope)
        rows = scope["observations"].fetch_delivery_observations(
            OCTOBER_DELIVERY_ID, [station.id]
        )
        assert result.inserted == 3
        assert [row.value for row in rows] == [10, 20, 30]
        assert rows[-1].qc_status is QcStatus.QC_FAILED
        assert all(
            row.source is ObservationSource.MANUAL_IMPORT
            and row.rating_curve_id is None
            for row in rows
        )
        assert scope["stations"].fetch_station(station.id) == station
        assert scope["audit"].entries[0].detail["source_sha256"] == "a" * 64

    def test_retry_keeps_qc_and_does_not_add_audit(self, scope: dict) -> None:
        import_discharge_file(delivery(), **scope)
        before = list(scope["audit"].entries)
        result = import_discharge_file(delivery(), **scope)
        assert result.inserted == 0
        assert scope["audit"].entries == before
        assert result.qc_counts["qc_failed"] == 1

    def test_changed_value_is_refused(self, scope: dict) -> None:
        import_discharge_file(delivery(), **scope)
        with pytest.raises(ConfigurationError, match="collides"):
            import_discharge_file(delivery(TEXT.replace(",10", ",11")), **scope)

    def test_wrong_tenant_is_refused(self, scope: dict) -> None:
        scope["identity"] = DeploymentIdentityConfig(
            writable_tenants=frozenset({"other"}), global_admin=False
        )
        with pytest.raises(ConfigurationError, match="CHWRR-only"):
            import_discharge_file(delivery(), **scope)

    def test_absent_daily_qc_is_refused(self, scope: dict) -> None:
        scope["rules"] = QcRuleSet(version="1", rules=())
        with pytest.raises(ConfigurationError, match="daily discharge range"):
            import_discharge_file(delivery(), **scope)
        assert scope["audit"].entries == []

    def test_nepal_historical_offset_is_preserved(self, scope: dict) -> None:
        source = delivery(
            "Daily Flow of Station: 445 in m3/s\n1985\n1986\n31/Dec/1985,10\n"
            "01/Jan/1986,20\n02/Jan/1986,30\n"
        )
        import_discharge_file(source, **scope)
        station = scope["stations"].fetch_station_by_code("445", "dhm")
        rows = scope["observations"].fetch_delivery_observations(
            OCTOBER_DELIVERY_ID, [station.id]
        )
        assert rows[0].timestamp == datetime(1985, 12, 30, 18, 30, tzinfo=UTC)
        assert rows[-1].timestamp == datetime(1986, 1, 1, 18, 15, tzinfo=UTC)
        assert [r.timestamp for r in rows] == [
            nepal_day_start(v.day) for v in source.source.values
        ]


class TestDischargeDeliveryFile:
    def test_existing_six_station_scope_is_not_admitted(self) -> None:
        with pytest.raises(ConfigurationError, match="outside October"):
            delivery(TEXT.replace("Station: 445", "Station: 447"))
