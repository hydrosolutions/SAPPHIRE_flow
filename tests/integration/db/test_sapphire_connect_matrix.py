"""Local human sign-in M2 (R3): CONNECT matrix over ALL roles plus Keycloak.

`REVOKE CONNECT ON DATABASE sapphire FROM PUBLIC` is unconditional on every host, so
this test walks EVERY non-system role in the cluster and fails on any role it does not
know: a new role must be added to the matrix on purpose.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from tests.integration.db.test_role_bootstrap import (
    role_harness,  # noqa: F401
)

if TYPE_CHECKING:
    from tests.integration.db.test_role_bootstrap import _RoleBootstrapHarness

_ALL_SAPPHIRE = {
    "sapphire_api",
    "sapphire_worker",
    "sapphire_backup",
    "sapphire_operator",
    "sapphire_correction_writer",
    "sapphire_publication_health",
    "sapphire_bafu_maintenance",
}
# role -> databases it may CONNECT to once Keycloak is provisioned
EXPECTED = {
    **{r: {"sapphire"} for r in _ALL_SAPPHIRE},
    "keycloak": {"keycloak"},
    "sapphire_keycloak_backup": {"keycloak"},
}
DATABASES = ("sapphire", "prefect", "keycloak")


def _non_system_roles(harness: _RoleBootstrapHarness) -> list[str]:
    with harness.owner_engine.connect() as conn:
        return [
            r[0]
            for r in conn.execute(
                sa.text(
                    "SELECT rolname FROM pg_roles WHERE rolname NOT LIKE 'pg\\_%' "
                    "AND NOT rolsuper ORDER BY rolname"
                )
            )
        ]


def _can_connect(harness: _RoleBootstrapHarness, role: str, database: str) -> bool:
    with harness.owner_engine.connect() as conn:
        return bool(
            conn.execute(
                sa.text("SELECT has_database_privilege(:r, :d, 'CONNECT')"),
                {"r": role, "d": database},
            ).scalar_one()
        )


@pytest.fixture
def with_keycloak(role_harness: _RoleBootstrapHarness) -> _RoleBootstrapHarness:  # noqa: F811
    result = role_harness.run_bootstrap(
        "api-pw-1",
        "worker-pw-1",
        "backup-pw-1",
        operator_password="operator-pw-1",
        keycloak_password="keycloak-pw-1",
        keycloak_backup_password="kcbackup-pw-1",
    )
    assert result.returncode == 0, result.stderr
    return role_harness


class TestConnectMatrixWithKeycloak:
    def test_every_role_has_exactly_its_expected_databases(
        self, with_keycloak: _RoleBootstrapHarness
    ) -> None:
        roles = _non_system_roles(with_keycloak)
        assert set(roles) == set(EXPECTED), "unknown role: extend the matrix on purpose"
        for role in roles:
            actual = {d for d in DATABASES if _can_connect(with_keycloak, role, d)}
            assert actual == EXPECTED[role], role

    def test_public_cannot_connect_to_sapphire_or_keycloak(
        self, with_keycloak: _RoleBootstrapHarness
    ) -> None:
        with with_keycloak.owner_engine.connect() as conn:
            rows = conn.execute(
                sa.text(
                    "SELECT datname, has_database_privilege(0::oid, oid, 'CONNECT') "
                    "FROM pg_database WHERE datname IN ('sapphire', 'keycloak')"
                )
            ).all()
        assert {name: allowed for name, allowed in rows} == {
            "sapphire": False,
            "keycloak": False,
        }

    def test_real_logins(self, with_keycloak: _RoleBootstrapHarness) -> None:
        h = with_keycloak
        assert not h.denied(h.role_url("sapphire_api", "api-pw-1"), "SELECT 1")
        assert not h.denied(h.role_url("sapphire_worker", "worker-pw-1"), "SELECT 1")
        assert not h.denied(h.role_url("sapphire_backup", "backup-pw-1"), "SELECT 1")
        assert not h.denied(
            h.role_url("sapphire_operator", "operator-pw-1"), "SELECT 1"
        )
        assert not h.denied(
            h.role_url("keycloak", "keycloak-pw-1", dbname="keycloak"), "SELECT 1"
        )
        assert h.denied(h.role_url("keycloak", "keycloak-pw-1"), "SELECT 1")
        assert h.denied(
            h.role_url("sapphire_api", "api-pw-1", dbname="keycloak"), "SELECT 1"
        )
        assert h.denied(
            h.role_url("sapphire_backup", "backup-pw-1", dbname="keycloak"),
            "SELECT 1",
        )
        assert not h.denied(
            h.role_url("sapphire_keycloak_backup", "kcbackup-pw-1", dbname="keycloak"),
            "SELECT 1",
        )
        assert h.denied(
            h.role_url("sapphire_keycloak_backup", "kcbackup-pw-1"), "SELECT 1"
        )

    def test_keycloak_role_is_a_plain_database_owner(
        self, with_keycloak: _RoleBootstrapHarness
    ) -> None:
        with with_keycloak.owner_engine.connect() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT r.rolsuper, r.rolcreatedb, r.rolcreaterole, "
                    "r.rolreplication, "
                    "r.rolbypassrls, pg_get_userbyid(d.datdba) "
                    "FROM pg_roles r, pg_database d "
                    "WHERE r.rolname = 'keycloak' AND d.datname = 'keycloak'"
                )
            ).one()
        assert tuple(row) == (False, False, False, False, False, "keycloak")

    def test_rerun_is_idempotent_and_rotates_the_password(
        self, with_keycloak: _RoleBootstrapHarness
    ) -> None:
        h = with_keycloak
        result = h.run_bootstrap(
            "api-pw-1",
            "worker-pw-1",
            "backup-pw-1",
            operator_password="operator-pw-1",
            keycloak_password="keycloak-pw-2",
        )
        assert result.returncode == 0, result.stderr
        assert h.denied(
            h.role_url("keycloak", "keycloak-pw-1", dbname="keycloak"), "SELECT 1"
        )
        assert not h.denied(
            h.role_url("keycloak", "keycloak-pw-2", dbname="keycloak"), "SELECT 1"
        )

    def test_keycloak_backup_role_can_dump_keycloak_but_not_write_it(
        self, with_keycloak: _RoleBootstrapHarness
    ) -> None:
        h = with_keycloak
        result = h.dump_as_backup_role(
            "kcbackup-pw-1", database="keycloak", role="sapphire_keycloak_backup"
        )
        assert result.returncode == 0, result.stderr
        url = h.role_url("sapphire_keycloak_backup", "kcbackup-pw-1", dbname="keycloak")
        assert h.denied(url, "CREATE TABLE public.x (i int)")

    def test_general_backup_role_cannot_dump_keycloak(
        self, with_keycloak: _RoleBootstrapHarness
    ) -> None:
        result = with_keycloak.dump_as_backup_role("backup-pw-1", database="keycloak")
        assert result.returncode != 0
