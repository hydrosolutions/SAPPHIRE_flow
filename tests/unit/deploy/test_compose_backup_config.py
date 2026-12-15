"""The backup worker reads `[backup]` from the deployment config, so every host
overlay that selects a config overlay for the other services must select and
mount it on `prefect-worker-backup` too (otherwise the host's `[backup]` setting
is silently ignored and the code defaults apply)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]

HOSTS = [
    ("docker-compose.macmini.yml", "mac-mini.toml"),
    ("docker-compose.nepal-cloud.yml", "nepal-cloud.toml"),
    ("docker-compose.staging.yml", "staging-5-stations.toml"),
]


def _service(compose: str, name: str) -> dict[str, object]:
    return yaml.safe_load((ROOT / compose).read_text())["services"][name]


class TestBackupWorkerReadsTheHostOverlay:
    @pytest.mark.parametrize(("compose", "overlay"), HOSTS)
    def test_selects_and_mounts_the_overlay(self, compose: str, overlay: str) -> None:
        service = _service(compose, "prefect-worker-backup")
        env = dict(service["environment"])  # type: ignore[call-overload]
        assert env["SAPPHIRE_CONFIG_OVERLAY"] == f"/app/config/overlays/{overlay}"
        mounts = list(service["volumes"])  # type: ignore[call-overload]
        mount = f"./config/overlays/{overlay}:/app/config/overlays/{overlay}:ro"
        assert mount in mounts

    def test_the_base_service_mounts_config_toml_and_names_it(self) -> None:
        service = _service("docker-compose.yml", "prefect-worker-backup")
        assert service["environment"]["SAPPHIRE_CONFIG"] == "/app/config.toml"  # type: ignore[index]
        assert "./config.toml:/app/config.toml:ro" in service["volumes"]  # type: ignore[operator]

    def test_no_backup_environment_variable_is_forwarded(self) -> None:
        for compose, _ in HOSTS:
            env = dict(_service(compose, "prefect-worker-backup")["environment"])  # type: ignore[call-overload]
            assert "BACKUP_KEEP_COUNT" not in env
            assert "BACKUP_EXCLUDE_TABLE_DATA" not in env
