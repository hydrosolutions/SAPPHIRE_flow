from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire_flow.cli.export_admin_audit import _backup_engine

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


class TestBackupEngine:
    def test_reads_backup_login_from_env_and_password_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = tmp_path / "pw"
        secret.write_text("s3cret\n")
        monkeypatch.setenv("SAPPHIRE_BACKUP_DB_PASSWORD_FILE", str(secret))
        monkeypatch.setenv("SAPPHIRE_BACKUP_PGUSER", "sapphire_backup")
        monkeypatch.setenv("SAPPHIRE_BACKUP_PGHOST", "db.invalid")
        monkeypatch.setenv("SAPPHIRE_BACKUP_PGPORT", "5432")
        monkeypatch.setenv("SAPPHIRE_BACKUP_PGDATABASE", "sapphire")
        url = _backup_engine().url
        assert (url.username, url.host, url.port, url.database) == (
            "sapphire_backup",
            "db.invalid",
            5432,
            "sapphire",
        )
        assert url.password == "s3cret"
