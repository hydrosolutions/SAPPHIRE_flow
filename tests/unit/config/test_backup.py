"""``[backup]``: what the nightly dump keeps and skips, per deployment."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pydantic
import pytest

from sapphire_flow.config._overlay import load_merged_toml
from sapphire_flow.config.backup import (
    DEFAULT_EXCLUDE_TABLE_DATA,
    DEFAULT_KEEP_COUNT,
    BackupConfig,
    load_backup_config,
    validate_exclude_table_data,
)
from sapphire_flow.config.deployment import parse_deployment_config

if TYPE_CHECKING:
    from typing import Any

ROOT = Path(__file__).resolve().parents[3]
BASE = ROOT / "config.toml"
OVERLAYS = ROOT / "config/overlays"


class TestBackupConfigDefaults:
    def test_defaults_keep_one_copy_and_skip_the_default_closed_set(self) -> None:
        config = BackupConfig()
        assert config.keep_count == DEFAULT_KEEP_COUNT == 1
        assert config.exclude_table_data == DEFAULT_EXCLUDE_TABLE_DATA

    def test_default_set_is_closed_under_foreign_key_reference(self) -> None:
        """Computed from the live metadata, so a future foreign key into these
        tables fails here instead of at a restore."""
        from sapphire_flow.db.metadata import metadata

        excluded = set(DEFAULT_EXCLUDE_TABLE_DATA)
        referencing = {
            table.name
            for table in metadata.tables.values()
            for fk in table.foreign_keys
            if fk.column.table.name in excluded
        }
        assert referencing <= excluded
        assert validate_exclude_table_data(DEFAULT_EXCLUDE_TABLE_DATA) == (
            DEFAULT_EXCLUDE_TABLE_DATA
        )

    def test_empty_list_means_exclude_nothing(self) -> None:
        assert BackupConfig(exclude_table_data=()).exclude_table_data == ()

    def test_leaf_table_can_be_excluded_alone(self) -> None:
        config = BackupConfig(exclude_table_data=("weather_forecasts",))
        assert config.exclude_table_data == ("weather_forecasts",)

    def test_duplicates_are_collapsed(self) -> None:
        config = BackupConfig(exclude_table_data=("weather_forecasts",) * 2)
        assert config.exclude_table_data == ("weather_forecasts",)


class TestBackupConfigValidation:
    @pytest.mark.parametrize("bad", [0, -1, 1.5, True, "2"])
    def test_keep_count_must_be_an_integer_of_at_least_one(self, bad: object) -> None:
        with pytest.raises(pydantic.ValidationError, match="keep_count"):
            BackupConfig.model_validate({"keep_count": bad})

    def test_unknown_table_is_rejected(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="do not exist"):
            BackupConfig(exclude_table_data=("no_such_table",))

    @pytest.mark.parametrize(
        "bad",
        [
            "weather_forecasts;rm",
            "--schema=public",
            "public.weather_forecasts",
            "weather_*",
            "",
            "Upper",
            "weather forecasts",
        ],
    )
    def test_non_identifier_entries_are_rejected(self, bad: str) -> None:
        with pytest.raises(pydantic.ValidationError, match="plain identifiers"):
            BackupConfig(exclude_table_data=(bad,))

    def test_list_missing_a_referencing_table_is_rejected(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="not closed") as exc:
            BackupConfig(
                exclude_table_data=("weather_forecasts", "forecast_evidence_blobs")
            )
        assert "forecast_evidence" in str(exc.value)

    def test_unknown_key_is_rejected(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="keep_copies"):
            BackupConfig.model_validate({"keep_copies": 2})


class TestLoadBackupConfig:
    def test_missing_section_gives_the_code_defaults(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SAPPHIRE_CONFIG_OVERLAY", raising=False)
        base = tmp_path / "config.toml"
        base.write_text("max_retention_days = 3650\n")
        assert load_backup_config(base) == BackupConfig()

    def test_overlay_replaces_the_base_list_wholesale(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        base = tmp_path / "config.toml"
        base.write_text('[backup]\nexclude_table_data = ["weather_forecasts"]\n')
        overlay = tmp_path / "overlay.toml"
        overlay.write_text("[backup]\nexclude_table_data = []\n")
        monkeypatch.setenv("SAPPHIRE_CONFIG_OVERLAY", str(overlay))
        assert load_backup_config(base).exclude_table_data == ()

    def test_bad_host_config_fails_at_load(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SAPPHIRE_CONFIG_OVERLAY", raising=False)
        base = tmp_path / "config.toml"
        base.write_text('[backup]\nexclude_table_data = ["forecast_evidence_blobs"]\n')
        with pytest.raises(pydantic.ValidationError, match="not closed"):
            load_backup_config(base)


def _deployment(*overlays: str) -> Any:
    raw = load_merged_toml(BASE, [OVERLAYS / name for name in overlays])
    return parse_deployment_config(raw)


class TestDeploymentConfigCarriesBackup:
    def test_base_config_uses_the_code_defaults(self) -> None:
        assert _deployment().backup == BackupConfig()

    def test_bad_backup_section_fails_the_whole_deployment_config_load(self) -> None:
        raw = load_merged_toml(BASE, [])
        raw["backup"] = {"exclude_table_data": ["forecast_evidence_blobs"]}
        with pytest.raises(pydantic.ValidationError, match="not closed"):
            parse_deployment_config(raw)

    def test_mac_mini_overlay_states_the_owner_decision_explicitly(self) -> None:
        text = (OVERLAYS / "mac-mini.toml").read_text()
        assert "[backup]" in text  # declared, not inherited by accident
        backup = _deployment("mac-mini.toml").backup
        assert backup.keep_count == 1
        assert set(backup.exclude_table_data) == {
            "weather_forecasts",
            "forecast_evidence_blobs",
            "forecast_evidence",
            "forecast_preservation_attestations",
            "forecast_weather_summaries",
            "protected_backup_forecast_proofs",
        }

    def test_backup_worker_loader_reads_the_mac_mini_overlay(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SAPPHIRE_CONFIG_OVERLAY", str(OVERLAYS / "mac-mini.toml"))
        assert load_backup_config(BASE) == _deployment("mac-mini.toml").backup

    def test_nepal_overlay_keeps_the_code_defaults(self) -> None:
        text = (OVERLAYS / "nepal-cloud.toml").read_text()
        assert "\n[backup]" not in text  # the example there is a comment only
        assert _deployment("nepal-cloud.toml").backup == BackupConfig()

    @pytest.mark.parametrize("overlay", sorted(p.name for p in OVERLAYS.glob("*.toml")))
    def test_every_shipped_overlay_has_a_valid_backup_section(
        self, overlay: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SAPPHIRE_RECAP_BASE_URL", "https://gateway.invalid")
        assert isinstance(_deployment(overlay).backup, BackupConfig)
