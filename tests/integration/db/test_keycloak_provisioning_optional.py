"""Local human sign-in M2: no Keycloak overlay means nothing is provisioned."""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa

from tests.integration.db.test_role_bootstrap import (
    role_harness,  # noqa: F401
)

if TYPE_CHECKING:
    from tests.integration.db.test_role_bootstrap import _RoleBootstrapHarness


class TestWithoutKeycloakSecret:
    def test_bootstrap_succeeds_and_creates_no_keycloak_role_or_database(
        self,
        role_harness: _RoleBootstrapHarness,  # noqa: F811
    ) -> None:
        result = role_harness.run_bootstrap("api-pw", "worker-pw", "backup-pw")
        assert result.returncode == 0, result.stderr
        with role_harness.owner_engine.connect() as conn:
            roles = conn.execute(
                sa.text(
                    "SELECT count(*) FROM pg_roles "
                    "WHERE rolname IN ('keycloak', 'sapphire_keycloak_backup')"
                )
            ).scalar_one()
            dbs = conn.execute(
                sa.text("SELECT count(*) FROM pg_database WHERE datname = 'keycloak'")
            ).scalar_one()
        assert (roles, dbs) == (0, 0)

    def test_unreadable_secret_file_is_a_warning_not_a_failure(
        self,
        role_harness: _RoleBootstrapHarness,  # noqa: F811
    ) -> None:
        result = role_harness.run_bootstrap(
            "api-pw", "worker-pw", "backup-pw", keycloak_password_file="/nonexistent"
        )
        assert result.returncode == 0, result.stderr
        assert "keycloak role/database not provisioned" in result.stderr
