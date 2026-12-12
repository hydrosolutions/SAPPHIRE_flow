"""The optional dq-board overlay: off by default, hardened, frontend-only, no ports."""

from __future__ import annotations

from pathlib import Path
from typing import Any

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
        return text[text.index("http://{$DQ_BOARD_HOST") :]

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
