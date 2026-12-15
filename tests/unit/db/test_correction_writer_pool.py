"""The writer pool exists only with the overlay secret and never switches role."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from sapphire_flow.db.correction_writer import (
    PASSWORD_FILE_ENV,
    WRITER_ROLE,
    build_writer_engine,
)
from sapphire_flow.exceptions import ConfigurationError

if TYPE_CHECKING:
    from pathlib import Path as PathType

_SRC = Path(__file__).resolve().parents[3] / "src" / "sapphire_flow"
_WRITER_PATHS = (
    _SRC / "db" / "correction_writer.py",
    _SRC / "api" / "routes" / "api_level_correction_write.py",
    _SRC / "api" / "level_correction_write.py",
    _SRC / "api" / "level_correction_digest.py",
)


class TestNoSessionSwitching:
    @pytest.mark.parametrize("path", _WRITER_PATHS, ids=lambda p: p.name)
    def test_the_writer_path_never_switches_role_or_authorization(
        self, path: PathType
    ) -> None:
        text = path.read_text().lower()
        assert "set role" not in text
        assert "set local role" not in text
        assert "session authorization" not in text


class TestBuildWriterEngine:
    def test_no_variable_means_no_pool(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(PASSWORD_FILE_ENV, raising=False)
        assert build_writer_engine() is None

    def test_an_empty_variable_means_no_pool(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(PASSWORD_FILE_ENV, " ")
        assert build_writer_engine() is None

    def test_an_unreadable_secret_is_a_configuration_error(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: PathType
    ) -> None:
        monkeypatch.setenv(PASSWORD_FILE_ENV, str(tmp_path / "missing"))
        with pytest.raises(ConfigurationError, match="unreadable"):
            build_writer_engine()

    def test_an_empty_secret_is_a_configuration_error(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: PathType
    ) -> None:
        secret = tmp_path / "pw"
        secret.write_text("\n")
        monkeypatch.setenv(PASSWORD_FILE_ENV, str(secret))
        with pytest.raises(ConfigurationError, match="empty"):
            build_writer_engine()

    def test_the_url_names_the_writer_role_and_the_secret_password(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: PathType
    ) -> None:
        secret = tmp_path / "pw"
        secret.write_text("s3cret\n")
        monkeypatch.setenv(PASSWORD_FILE_ENV, str(secret))
        monkeypatch.setenv(
            "DATABASE_URL", "postgresql+psycopg://sapphire_api:other@db:5432/sapphire"
        )
        engine = build_writer_engine()
        assert engine is not None
        try:
            assert engine.url.username == WRITER_ROLE
            assert engine.url.password == "s3cret"
            assert (engine.url.host, engine.url.database) == ("db", "sapphire")
        finally:
            engine.dispose()
