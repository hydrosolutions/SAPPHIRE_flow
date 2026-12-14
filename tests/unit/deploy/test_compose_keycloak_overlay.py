"""Local human sign-in M2: overlay, proxy block and committed realm."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

_ISSUER_HOST = "https://${KEYCLOAK_HOST:?KEYCLOAK_HOST is required}"
_PORT = "${KEYCLOAK_PORT:+:}${KEYCLOAK_PORT:-}"


def _root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "docker-compose.yml").is_file():
            return parent
    raise FileNotFoundError("docker-compose.yml not found above test file")


def _load(name: str) -> dict[str, Any]:
    return yaml.safe_load((_root() / name).read_text())


def _overlay() -> dict[str, Any]:
    return _load("docker-compose.keycloak.yml")


def _keycloak() -> dict[str, Any]:
    return _overlay()["services"]["keycloak"]


def _realm() -> dict[str, Any]:
    return json.loads((_root() / "config/keycloak/sapphire-realm.json").read_text())


class TestBaseComposeNeedsNothingFromKeycloak:
    def test_base_has_no_keycloak_service_secret_or_init_wiring(self) -> None:
        base = _load("docker-compose.yml")
        assert "keycloak" not in base["services"]
        assert not [s for s in base["secrets"] if "keycloak" in s]
        init_env = base["services"]["init"]["environment"]
        assert "SAPPHIRE_KEYCLOAK_DB_PASSWORD_FILE" not in init_env

    def test_caddy_host_defaults_to_an_inert_invalid_name(self) -> None:
        env = _load("docker-compose.yml")["services"]["caddy"]["environment"]
        assert env["KEYCLOAK_HOST"] == "${KEYCLOAK_HOST:-keycloak.internal.invalid}"
        assert env["KEYCLOAK_PORT"] == "${KEYCLOAK_PORT:-443}"

    def test_api_gets_no_human_sign_in_values_or_mounts_from_the_base_file(
        self,
    ) -> None:
        api = _load("docker-compose.yml")["services"]["api"]
        assert "SSL_CERT_FILE" not in api["environment"]
        assert not [v for v in api.get("volumes", []) if "idp-ca" in str(v)]


class TestKeycloakService:
    def test_image_is_pinned_by_digest(self) -> None:
        assert re.search(r"@sha256:[0-9a-f]{64}$", _keycloak()["image"])

    def test_secrets_reach_only_the_process_through_the_wrapper(self) -> None:
        service = _keycloak()
        wrapper = " ".join(service["entrypoint"])
        assert "/run/secrets/keycloak_db_password" in wrapper
        assert "/run/secrets/keycloak_admin_password" in wrapper
        assert "exec /opt/keycloak/bin/kc.sh" in wrapper
        for name in ("KC_DB_PASSWORD", "KC_BOOTSTRAP_ADMIN_PASSWORD"):
            assert name not in service["environment"]

    def test_only_a_loopback_port_is_published(self) -> None:
        ports = _keycloak()["ports"]
        assert len(ports) == 1
        assert ports[0].startswith("127.0.0.1:")

    def test_hardened_and_bounded(self) -> None:
        service = _keycloak()
        assert service["cap_drop"] == ["ALL"]
        assert "no-new-privileges:true" in service["security_opt"]
        assert service["mem_limit"] == "1g"

    def test_behind_a_proxy_over_plain_http_with_strict_hostname(self) -> None:
        env = _keycloak()["environment"]
        assert env["KC_HTTP_ENABLED"] == "true"
        assert env["KC_PROXY_HEADERS"] == "xforwarded"
        assert env["KC_HOSTNAME_STRICT"] == "true"
        assert env["KC_HOSTNAME_ADMIN"].startswith("http://localhost:")

    def test_healthcheck_probes_the_management_port_without_curl(self) -> None:
        test = " ".join(_keycloak()["healthcheck"]["test"])
        assert "/dev/tcp/localhost/9000" in test
        assert "/health/ready" in test
        assert "curl" not in test

    def test_database_uses_the_own_role_not_the_owner(self) -> None:
        env = _keycloak()["environment"]
        assert env["KC_DB_USERNAME"] == "keycloak"
        assert env["KC_DB_URL"].endswith("/keycloak")

    def test_waits_for_init_so_the_role_and_database_exist(self) -> None:
        depends = _keycloak()["depends_on"]
        assert depends["init"]["condition"] == "service_completed_successfully"


class TestOneHostNameDrivesEverything:
    def test_hostname_and_issuer_and_jwks_share_host_and_port(self) -> None:
        overlay = _overlay()["services"]
        kc_hostname = overlay["keycloak"]["environment"]["KC_HOSTNAME"]
        api = overlay["api"]["environment"]
        host = (
            "https://${KEYCLOAK_HOST:?KEYCLOAK_HOST is required "
            "(the login page host name, e.g. idp.localhost for dev)}"
        )
        assert kc_hostname == host + _PORT
        assert (
            api["SAPPHIRE_HUMAN_OIDC_ISSUER"]
            == _ISSUER_HOST + _PORT + "/realms/sapphire"
        )
        assert api["SAPPHIRE_HUMAN_OIDC_JWKS_URL"] == (
            "https://${KEYCLOAK_HOST}"
            + _PORT
            + "/realms/sapphire/protocol/openid-connect/certs"
        )

    def test_caddy_answers_to_the_host_name_inside_docker(self) -> None:
        caddy = _overlay()["services"]["caddy"]
        aliases = caddy["networks"]["frontend"]["aliases"]
        assert aliases == ["${KEYCLOAK_HOST:?KEYCLOAK_HOST is required}"]

    def test_second_factor_is_off_by_default_until_the_realm_has_the_flow(
        self,
    ) -> None:
        api = _overlay()["services"]["api"]["environment"]
        assert (
            api["SAPPHIRE_HUMAN_REQUIRE_MFA"] == "${SAPPHIRE_HUMAN_REQUIRE_MFA:-false}"
        )
        assert api["SAPPHIRE_HUMAN_OIDC_ALGORITHM"] == "RS256"


class TestApiTrustsTheProxyCaThroughOneFile:
    def test_one_bind_mounted_bundle_file_and_ssl_cert_file(self) -> None:
        api = _overlay()["services"]["api"]
        (mount,) = api["volumes"]
        assert mount["type"] == "bind"
        assert mount["source"] == "./certs/idp-ca-bundle.pem"
        assert mount["read_only"] is True
        assert mount["bind"]["create_host_path"] is False
        assert api["environment"]["SSL_CERT_FILE"] == mount["target"]

    def test_caddy_data_is_never_mounted_outside_caddy(self) -> None:
        for name in sorted(p.name for p in _root().glob("docker-compose*.yml")):
            for service, spec in _load(name).get("services", {}).items():
                mounts = [str(v) for v in spec.get("volumes", [])]
                if service != "caddy":
                    assert not [m for m in mounts if "caddy_data" in m], (name, service)


class TestDatabaseProvisioningAndBackup:
    def test_init_gets_the_password_file_and_secret_only_from_the_overlay(self) -> None:
        init = _overlay()["services"]["init"]
        assert init["environment"] == {
            "SAPPHIRE_KEYCLOAK_DB_PASSWORD_FILE": "/run/secrets/keycloak_db_password",
            "SAPPHIRE_KEYCLOAK_BACKUP_DB_PASSWORD_FILE": (
                "/run/secrets/keycloak_backup_db_password"
            ),
        }
        assert init["secrets"] == [
            "keycloak_db_password",
            "keycloak_backup_db_password",
        ]

    def test_backup_worker_dumps_the_keycloak_database_too(self) -> None:
        backup = _overlay()["services"]["prefect-worker-backup"]["environment"]
        assert backup["SAPPHIRE_BACKUP_KEYCLOAK_PGDATABASE"] == "keycloak"
        assert backup["SAPPHIRE_BACKUP_KEYCLOAK_PGUSER"] == "sapphire_keycloak_backup"
        assert (
            backup["SAPPHIRE_BACKUP_KEYCLOAK_DB_PASSWORD_FILE"]
            == "/run/secrets/keycloak_backup_db_password"
        )
        service = _overlay()["services"]["prefect-worker-backup"]
        assert service["secrets"] == ["keycloak_backup_db_password"]

    def test_secrets_are_host_files_not_env(self) -> None:
        secrets = _overlay()["secrets"]
        assert secrets["keycloak_db_password"] == {
            "file": "./secrets/keycloak_db_password"
        }
        assert secrets["keycloak_backup_db_password"] == {
            "file": "./secrets/keycloak_backup_db_password"
        }
        assert secrets["keycloak_admin_password"] == {
            "file": "./secrets/keycloak_admin_password"
        }


class TestCaddyBlock:
    def _block(self) -> str:
        text = (_root() / "Caddyfile").read_text()
        return text[text.index("{$KEYCLOAK_HOST:") :]

    def test_own_https_host_with_the_local_ca_and_inert_default(self) -> None:
        block = self._block()
        assert block.startswith(
            "{$KEYCLOAK_HOST:keycloak.internal.invalid}:{$KEYCLOAK_PORT:443} {"
        )
        assert "tls internal" in block

    def test_allowlist_then_404_and_no_default_csp(self) -> None:
        block = self._block()
        assert "Content-Security-Policy" not in block
        matcher = re.search(r"@login_paths path (.+)", block)
        assert matcher is not None
        assert matcher.group(1).split() == [
            "/realms/sapphire/protocol/openid-connect/*",
            "/realms/sapphire/login-actions/*",
            "/realms/sapphire/.well-known/*",
            "/resources/*",
        ]
        allowed, fallback = block.split("handle @login_paths", 1)[1].split(
            "handle {", 1
        )
        assert "reverse_proxy keycloak:8080" in allowed
        assert "keycloak:8080" not in fallback
        assert "respond 404" in fallback

    def test_admin_console_and_master_realm_are_not_routed(self) -> None:
        block = self._block()
        assert "admin" not in block.replace("administrator", "")
        assert "master" not in block


class TestCommittedRealm:
    def test_only_the_dashboard_client_without_wildcards_or_direct_access(self) -> None:
        clients = _realm()["clients"]
        (client,) = [c for c in clients if c["enabled"]]
        assert client["clientId"] == "sapphire-dashboard"
        assert client["publicClient"] is True
        assert client["directAccessGrantsEnabled"] is False
        assert client["implicitFlowEnabled"] is False
        assert client["serviceAccountsEnabled"] is False
        assert client["attributes"]["pkce.code.challenge.method"] == "S256"
        for uri in client["redirectUris"] + client["webOrigins"]:
            assert "*" not in uri

    def test_audience_and_static_nbf_mappers_are_on_the_access_token_only(self) -> None:
        (client,) = [c for c in _realm()["clients"] if c["enabled"]]
        mappers = {m["name"]: m for m in client["protocolMappers"]}
        audience = mappers["sapphire-flow-api-audience"]["config"]
        assert audience["included.custom.audience"] == "${SAPPHIRE_HUMAN_OIDC_AUDIENCE}"
        assert audience["id.token.claim"] == "false"
        nbf = mappers["static-nbf"]["config"]
        assert (nbf["claim.name"], nbf["claim.value"]) == ("nbf", "0")
        assert nbf["access.token.claim"] == "true"

    def test_lifetimes_lockout_and_policy(self) -> None:
        realm = _realm()
        assert realm["accessTokenLifespan"] <= 600
        assert realm["registrationAllowed"] is False
        assert realm["bruteForceProtected"] is True
        assert realm["revokeRefreshToken"] is True
        assert "length(12)" in realm["passwordPolicy"]
        assert realm["adminEventsEnabled"] is True

    def test_no_secret_in_the_committed_file(self) -> None:
        text = (_root() / "config/keycloak/sapphire-realm.json").read_text().lower()
        for word in ("secret", "credentials", 'password":'):
            assert word not in text.replace("passwordpolicy", "")


class TestRealmClosesTheBackDoors:
    def test_admin_cli_password_grant_client_is_disabled(self) -> None:
        clients = {c["clientId"]: c for c in _realm()["clients"]}
        assert clients["admin-cli"]["enabled"] is False
        assert clients["admin-cli"]["directAccessGrantsEnabled"] is False

    def test_dashboard_cannot_ask_for_offline_tokens(self) -> None:
        clients = {c["clientId"]: c for c in _realm()["clients"]}
        dashboard = clients["sapphire-dashboard"]
        scopes = dashboard["defaultClientScopes"] + dashboard["optionalClientScopes"]
        assert "offline_access" not in scopes
        assert dashboard["defaultClientScopes"]


class TestOffboardingListFormat:
    def test_header_names_the_local_user_uuid_the_cli_takes(self) -> None:
        text = (_root() / "docs/runbooks/sign-in-offboarding-list.txt").read_text()
        assert "disable <local user UUID>" in text
        assert "<local user UUID> | <IdP user id (sub)>" in text

    def test_entries_have_five_columns_with_uuid_third(self) -> None:
        text = (_root() / "docs/runbooks/sign-in-offboarding-list.txt").read_text()
        for line in text.splitlines():
            body = line.removeprefix("# 2026").removeprefix("2026")
            if "|" not in line or "Format:" in line or not body.strip():
                continue
            columns = [c.strip() for c in line.lstrip("# ").split("|")]
            assert len(columns) == 5, line
            UUID(columns[2])
