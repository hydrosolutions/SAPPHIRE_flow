"""The correction-writer overlay carries the optional secret; the base compose file
never knows it (Stage 2 M2-write, sign-in plan R5)."""

from __future__ import annotations

from pathlib import Path

import yaml

_SECRET = "sapphire_correction_writer_db_password"
_ENV = "SAPPHIRE_CORRECTION_WRITER_DB_PASSWORD_FILE"


def _root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "docker-compose.yml").is_file():
            return parent
    raise FileNotFoundError("docker-compose.yml not found above test file")


def _load(name: str) -> dict[str, object]:
    return yaml.safe_load((_root() / name).read_text())


def _secret_names(service: dict[str, object]) -> list[str]:
    return [
        s["source"] if isinstance(s, dict) else s
        for s in service.get("secrets", [])  # type: ignore[attr-defined]
    ]


class TestBaseComposeIsUnchanged:
    def test_the_base_file_declares_and_names_no_writer_secret(self) -> None:
        text = (_root() / "docker-compose.yml").read_text()
        assert "correction_writer" not in text
        assert "CORRECTION_WRITER" not in text
        assert _SECRET not in _load("docker-compose.yml")["secrets"]  # type: ignore[operator]

    def test_the_host_overlays_do_not_know_the_writer(self) -> None:
        for name in ("docker-compose.macmini.yml", "docker-compose.staging.yml"):
            assert "correction_writer" not in (_root() / name).read_text()


class TestOverlay:
    def test_the_secret_is_a_file_under_secrets(self) -> None:
        assert _load("docker-compose.correction-writer.yml")["secrets"] == {
            _SECRET: {"file": f"./secrets/{_SECRET}"}
        }

    def test_only_init_and_api_get_the_secret_and_its_path_variable(self) -> None:
        services = _load("docker-compose.correction-writer.yml")["services"]
        assert set(services) == {"init", "api"}  # type: ignore[arg-type]
        for service in services.values():  # type: ignore[attr-defined]
            assert _secret_names(service) == [_SECRET]
            assert service["environment"] == {_ENV: f"/run/secrets/{_SECRET}"}

    def test_the_overlay_adds_no_privilege_or_port(self) -> None:
        text = (_root() / "docker-compose.correction-writer.yml").read_text()
        for forbidden in ("ports:", "privileged", "cap_add", "user:"):
            assert forbidden not in text
