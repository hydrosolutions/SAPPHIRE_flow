"""`_write` maps a rating-table foreign key failure to the stale-preview 409 and lets
any other 23503 propagate."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

from sapphire_flow.api.routes import api_level_correction_write as routes
from sapphire_flow.types.ids import StationId


class _Engine:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def begin(self) -> Any:
        raise self._error


def _failure(constraint: str | None, state: str = "23503") -> sa.exc.IntegrityError:
    orig = SimpleNamespace(
        sqlstate=state, diag=SimpleNamespace(constraint_name=constraint)
    )
    return sa.exc.IntegrityError("INSERT", {}, orig)  # type: ignore[arg-type]


class TestWriteForeignKeyMapping:
    def test_the_pairing_foreign_key_is_a_409(self) -> None:
        engine: Any = _Engine(_failure("fk_level_corrections_rating_curve"))
        with pytest.raises(HTTPException) as caught:
            routes._write(engine, StationId(uuid4()), lambda _c: None)
        assert caught.value.status_code == 409
        assert "preview again" in caught.value.detail

    def test_any_other_foreign_key_still_propagates(self) -> None:
        engine: Any = _Engine(_failure("fk_something_else"))
        with pytest.raises(sa.exc.IntegrityError):
            routes._write(engine, StationId(uuid4()), lambda _c: None)

    def test_a_foreign_key_failure_without_diagnostics_propagates(self) -> None:
        engine: Any = _Engine(_failure(None))
        with pytest.raises(sa.exc.IntegrityError):
            routes._write(engine, StationId(uuid4()), lambda _c: None)
