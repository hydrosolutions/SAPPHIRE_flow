"""The optional dq-board overlay: off by default, hardened, frontend-only, no ports."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml


def _root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "docker-compose.yml").is_file():
            return parent
    raise FileNotFoundError("docker-compose.yml not found above test file")


def _load(name: str) -> dict[str, Any]:
    return yaml.safe_load((_root() / name).read_text())


def _board() -> dict[str, Any]:
    return _load("docker-compose.dq-board.yml")["services"]["dq-board"]


class TestBaseComposeIsUnchanged:
    def test_base_has_no_board_service_or_secret(self) -> None:
        base = _load("docker-compose.yml")
        assert "dq-board" not in base["services"]
        assert "dq_api_token" not in base["secrets"]


class TestCaddyReceivesBoardHost:
    def test_caddy_service_passes_dq_board_host_with_inert_default(self) -> None:
        env = _load("docker-compose.yml")["services"]["caddy"]["environment"]
        assert env["DQ_BOARD_HOST"] == "${DQ_BOARD_HOST:-dq-board.internal.invalid}"
        assert env["DQ_BOARD_PORT"] == "${DQ_BOARD_PORT:-443}"
        assert env["DQ_API_HOST"] == "${DQ_API_HOST:-api.internal.invalid}"
        assert env["DQ_API_PORT"] == "${DQ_API_PORT:-443}"


class TestDqBoardService:
    def test_off_by_default_via_profile(self) -> None:
        assert _board()["profiles"] == ["dq-board"]

    def test_no_published_ports_and_frontend_only(self) -> None:
        board = _board()
        assert "ports" not in board
        assert board["networks"] == ["frontend"]

    def test_hardened(self) -> None:
        board = _board()
        assert board["cap_drop"] == ["ALL"]
        assert set(board["cap_add"]) == {"SETUID", "SETGID"}
        assert board["read_only"] is True
        assert "mem_limit" in board

    def test_token_comes_from_secret_file_not_env(self) -> None:
        board = _board()
        assert board["secrets"] == ["dq_api_token"]
        assert "DQ_API_TOKEN" not in board["environment"]
        assert _load("docker-compose.dq-board.yml")["secrets"]["dq_api_token"] == {
            "file": "./secrets/dq_api_token"
        }


class TestCaddyRoute:
    def _block(self) -> str:
        text = (_root() / "Caddyfile").read_text()
        start = text.index("{$DQ_BOARD_HOST")
        return text[start : text.index("{$DQ_API_HOST")]

    def test_board_block_allows_only_private_ips_and_two_routes(self) -> None:
        block = self._block()
        assert "remote_ip private_ranges" in block
        assert "path / /board" in block
        assert "method GET" in block

    def test_upstream_only_inside_allowed_handle_with_404_fallback(self) -> None:
        block = self._block()
        assert block.count("dq-board:8001") == 1
        allowed, fallback = block.split("handle @allowed", 1)[1].split("handle {", 1)
        assert "reverse_proxy dq-board:8001" in allowed
        assert "dq-board:8001" not in fallback
        assert "respond 404" in fallback


class TestEntrypoint:
    def test_fails_closed_on_unreadable_or_empty_token(self) -> None:
        script = _board()["entrypoint"][2]
        assert "|| exit 1" in script
        assert '[ -n "$$t" ] || exit 1' in script


class TestHttpsBoardOrigin:
    def test_board_block_is_https_with_local_ca_and_inert_default(self) -> None:
        text = (_root() / "Caddyfile").read_text()
        head = "{$DQ_BOARD_HOST:dq-board.internal.invalid}:{$DQ_BOARD_PORT:443} {"
        assert head in text
        assert "tls internal" in text.split(head, 1)[1].split("handle", 1)[0]
        assert "http://{$DQ_BOARD_HOST" not in text

    def test_env_example_derives_every_origin_from_the_one_host(self) -> None:
        lines = (_root() / ".env.example").read_text().splitlines()
        derived = {
            line.removeprefix("# ").split("=", 1)[0]: line.split("=", 1)[1]
            for line in lines
            if line.startswith(
                ("# SAPPHIRE_HUMAN_DASHBOARD_ORIGIN=https://${DQ", "# DQ_SIGNIN")
            )
        }
        origin = derived["SAPPHIRE_HUMAN_DASHBOARD_ORIGIN"]
        assert origin == "https://${DQ_BOARD_HOST}${DQ_BOARD_PORT:+:}${DQ_BOARD_PORT}"
        assert derived["DQ_SIGNIN_API_BASE_URL"].startswith("https://${DQ_API_HOST}")
        assert derived["DQ_SIGNIN_ISSUER"].startswith("https://${KEYCLOAK_HOST}")

    def test_realm_takes_the_board_origin_only_from_the_import_placeholder(
        self,
    ) -> None:
        realm = json.loads(
            (_root() / "config/keycloak/sapphire-realm.json").read_text()
        )
        client = next(
            c for c in realm["clients"] if c["clientId"] == "sapphire-dashboard"
        )
        origin = "${SAPPHIRE_HUMAN_DASHBOARD_ORIGIN}"
        assert client["redirectUris"] == [origin + "/"]
        assert client["webOrigins"] == [origin]
        assert client["attributes"]["post.logout.redirect.uris"] == origin + "/"
        keycloak = _load("docker-compose.keycloak.yml")["services"]["keycloak"]
        assert "SAPPHIRE_HUMAN_DASHBOARD_ORIGIN" in keycloak["environment"]


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not installed")
class TestOneHostDrivesEveryOrigin:
    @pytest.mark.parametrize(
        ("port", "origin"),
        [("", "https://board.example.lan"), ("8444", "https://board.example.lan:8444")],
    )
    def test_env_example_lines_give_api_and_realm_the_same_board_origin(
        self, tmp_path: Path, port: str, origin: str
    ) -> None:
        derived = [
            line.removeprefix("# ")
            for line in (_root() / ".env.example").read_text().splitlines()
            if line.startswith(
                ("# SAPPHIRE_HUMAN_DASHBOARD_ORIGIN=https://${DQ", "# DQ_SIGNIN")
            )
        ]
        env = tmp_path / "t.env"
        env.write_text(
            "\n".join(
                [
                    "VERSION=0.1.0",
                    "SAPPHIRE_RELEASE_VERSION=0.1.0",
                    f"SAPPHIRE_SOURCE_REVISION={'0' * 40}",
                    "DQ_NETWORK=x",
                    "KEYCLOAK_HOST=idp.example.lan",
                    "DQ_BOARD_HOST=board.example.lan",
                    f"DQ_BOARD_PORT={port}",
                    "DQ_API_HOST=api.example.lan",
                    "DQ_API_PORT=",
                    *derived,
                ]
            )
        )
        files = (
            "docker-compose.yml",
            "docker-compose.dq-board.yml",
            "docker-compose.keycloak.yml",
        )
        out = subprocess.run(  # noqa: S603
            [  # noqa: S607
                "docker",
                "compose",
                "--env-file",
                str(env),
                *(a for f in files for a in ("-f", str(_root() / f))),
                "--profile",
                "dq-board",
                "config",
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
        services = json.loads(out)["services"]
        for name in ("api", "keycloak"):
            got = services[name]["environment"]["SAPPHIRE_HUMAN_DASHBOARD_ORIGIN"]
            assert got == origin
        assert (
            services["dq-board"]["environment"]["DQ_SIGNIN_API_BASE_URL"]
            == "https://api.example.lan"
        )
