import runpy
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import DBAPIError

from sapphire_flow.adapters.dhm_files import parse_daily_flow
from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.services.dhm_discharge_delivery import (
    DischargeDeliveryFile,
    import_discharge_file,
)
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.domain import QcRuleParams, QcRuleSet
from sapphire_flow.types.ids import StationId
from tests.conftest import make_station_config
from tests.integration.db.test_operator_role import OperatorDb  # noqa: F401
from tests.integration.db.test_operator_role import db as db
from tests.integration.db.test_role_bootstrap import (
    role_harness as role_harness,  # noqa: F401
)

INSERT = """INSERT INTO observations
(id,station_id,timestamp,parameter,value,source,delivery_id)
VALUES (gen_random_uuid(),:october,'2013-01-01T18:15Z','discharge',10,
'manual_import','dhm-barkhk-2026-10-04')"""


@pytest.fixture(scope="module")
def october(db: OperatorDb) -> Iterator[OperatorDb]:
    with db.owner.begin() as conn:
        tenant = PgTenantStore(conn).fetch_tenant_by_code("chwrr")
        assert tenant is not None
        station = replace(
            make_station_config(
                station_id=StationId(uuid4()),
                code="445",
                network="dhm",
                tz="Asia/Kathmandu",
            ),
            tenant_id=tenant.id,
        )
        PgStationStore(conn).store_station(station)
        db.ids["october"] = station.id
    yield db


class TestOctoberOperatorGuard:
    @pytest.mark.parametrize("flags", ["NULL", "'null'::jsonb"])
    def test_raw_insert_accepts_empty_sql_and_json_flags(
        self, october: OperatorDb, flags: str
    ) -> None:
        statement = INSERT.replace(
            "source,delivery_id)", "source,delivery_id,qc_flags)"
        ).replace("'dhm-barkhk-2026-10-04')", f"'dhm-barkhk-2026-10-04',{flags})")
        assert october.attempt([statement]).ok

    @pytest.mark.parametrize(
        "column,value",
        [
            ("qc_status", "'qc_passed'"),
            ("qc_flags", "'[]'::jsonb"),
            ("qc_rule_version", "'invented'"),
        ],
    )
    def test_insert_cannot_claim_prior_qc(
        self, october: OperatorDb, column: str, value: str
    ) -> None:
        statement = INSERT.replace(
            "source,delivery_id)", f"source,delivery_id,{column})"
        )
        statement = statement.replace(
            "'dhm-barkhk-2026-10-04')", f"'dhm-barkhk-2026-10-04',{value})"
        )
        result = october.attempt([statement])
        assert not result.ok
        assert result.pgcode == "42501"

    @pytest.mark.parametrize(
        "before,after",
        [
            ("'discharge'", "'water_level'"),
            ("'manual_import'", "'measured'"),
        ],
    )
    def test_wrong_parameter_or_source_refused(
        self, october: OperatorDb, before: str, after: str
    ) -> None:
        result = october.attempt([INSERT.replace(before, after)])
        assert not result.ok
        assert result.pgcode == "42501"

    def test_downgrade_refuses_retained_evidence(self, october: OperatorDb) -> None:
        migration = runpy.run_path(
            str(
                Path(__file__).resolve().parents[3]
                / "alembic/versions/0099_october_discharge_delivery.py"
            )
        )
        with october.owner.connect() as conn:
            transaction = conn.begin()
            conn.execute(sa.text(INSERT), october.ids)
            with (
                pytest.raises(DBAPIError, match="retained October discharge"),
                conn.begin_nested(),
                Operations.context(MigrationContext.configure(conn)),
            ):
                migration["downgrade"]()
            assert (
                conn.scalar(
                    sa.text(
                        "SELECT count(*) FROM observations WHERE station_id=:october"
                    ),
                    october.ids,
                )
                == 1
            )
            transaction.rollback()

    def test_insert_and_qc_allowed(self, october: OperatorDb) -> None:
        assert october.attempt(
            [
                INSERT,
                "UPDATE observations SET qc_status='qc_passed' "
                "WHERE station_id=:october",
            ]
        ).ok

    @pytest.mark.parametrize(
        "mutation",
        [
            "UPDATE observations SET value=11 WHERE station_id=:october",
            "UPDATE observations SET timestamp=timestamp+interval '1 day' "
            "WHERE station_id=:october",
            "UPDATE observations SET delivery_id='dhm-barkhk-2026-09-08' "
            "WHERE station_id=:october",
            "DELETE FROM observations WHERE station_id=:october",
        ],
    )
    def test_original_evidence_cannot_be_changed(
        self, october: OperatorDb, mutation: str
    ) -> None:
        result = october.attempt([INSERT, mutation])
        assert not result.ok
        assert result.pgcode == "42501"

    @pytest.mark.parametrize("station", [":swiss", ":s447"])
    def test_other_station_scope_refused(
        self, october: OperatorDb, station: str
    ) -> None:
        result = october.attempt([INSERT.replace(":october", station)])
        assert not result.ok
        assert result.pgcode == "42501"

    def test_real_import_retry_and_rollback(self, october: OperatorDb) -> None:
        file = DischargeDeliveryFile(
            source=parse_daily_flow(
                "Daily Flow of Station: 445 in m3/s\n2013\n"
                "01/Jan/2013,10\n02/Jan/2013,12\n03/Jan/2013,11\n"
            ),
            sha256="a" * 64,
        )
        engine = october.engine()
        try:
            with engine.connect() as conn:
                txn = conn.begin()
                args = dict(
                    identity=DeploymentIdentityConfig(
                        writable_tenants=frozenset({"chwrr"}), global_admin=False
                    ),
                    tenants=PgTenantStore(conn),
                    stations=PgStationStore(conn),
                    observations=PgObservationStore(conn),
                    audit=PgAuditLogStore(conn),
                    rules=QcRuleSet(
                        version="1",
                        rules=(
                            QcRuleParams(
                                rule_id="range_check",
                                rule_version="1",
                                parameter="discharge",
                                time_step=timedelta(days=1),
                                thresholds={"value_min": 0, "value_max": 100},
                                network="dhm",
                            ),
                        ),
                    ),
                    overrides=[],
                    now=ensure_utc(datetime(2026, 12, 1, tzinfo=UTC)),
                )
                first = import_discharge_file(file, **args)
                retry = import_discharge_file(file, **args)
                assert first.qc_counts == {"qc_passed": 3}
                assert retry.inserted == 0
                txn.rollback()
            assert (
                october.scalar(
                    "SELECT count(*) FROM observations WHERE station_id=:sid",
                    sid=october.ids["october"],
                )
                == 0
            )
        finally:
            engine.dispose()
