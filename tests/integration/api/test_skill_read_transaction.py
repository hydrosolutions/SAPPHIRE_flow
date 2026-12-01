from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi import Depends

from sapphire_flow.api import app
from sapphire_flow.api.deps import get_connection, get_stores
from sapphire_flow.store.skill_store import PgSkillStore
from sapphire_flow.types.ids import ModelId, StationId
from tests.fakes.fake_stores import FakeSkillStore
from tests.unit.api.conftest import client as client
from tests.unit.api.conftest import fake_stores as fake_stores
from tests.unit.api.test_api_review_skill import _seed_station_with_active_artifact

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from sapphire_flow.types.skill import SkillScore


@pytest.mark.parametrize("outcome", ["complete", "error"])
def test_skill_jit_setting_resets_on_reused_connection(
    client: TestClient,
    fake_stores: dict[str, Any],
    db_engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    engine = sa.create_engine(
        db_engine.url,
        pool_size=1,
        max_overflow=0,
        connect_args={"options": "-c jit=on"},
    )
    station, _ = _seed_station_with_active_artifact(
        fake_stores, model_id=ModelId("request_jit")
    )
    with engine.connect() as conn:
        backend = conn.scalar(sa.text("SELECT pg_backend_pid()"))
        assert conn.scalar(sa.text("SHOW jit")) == "on"

    class CheckingSkillStore(FakeSkillStore):
        def __init__(self, connection: sa.Connection) -> None:
            super().__init__()
            self.connection = connection

        def fetch_latest_scores(self, *args: Any, **kwargs: Any) -> list[SkillScore]:
            assert self.connection.scalar(sa.text("SHOW jit")) == "off"
            assert self.connection.scalar(sa.text("SELECT pg_backend_pid()")) == backend
            if outcome == "error":
                raise RuntimeError("skill read failed")
            return super().fetch_latest_scores(*args, **kwargs)

    def request_stores(
        conn: Annotated[sa.Connection, Depends(get_connection)],
    ) -> dict[str, Any]:
        return {**fake_stores, "skill_store": CheckingSkillStore(conn)}

    monkeypatch.setattr(app.state, "engine", engine)
    # Exercise the production engine.begin() dependency, including its cleanup.
    app.dependency_overrides.pop(get_connection)
    app.dependency_overrides[get_stores] = request_stores
    try:
        if outcome == "error":
            with pytest.raises(RuntimeError, match="skill read failed"):
                client.get(f"/api/v1/stations/{station.id}/skill?breakdown=overall")
        else:
            response = client.get(
                f"/api/v1/stations/{station.id}/skill?breakdown=overall"
            )
            assert response.status_code == 200
        with engine.connect() as conn:
            assert conn.scalar(sa.text("SELECT pg_backend_pid()")) == backend
            assert conn.scalar(sa.text("SHOW jit")) == "on"
    finally:
        engine.dispose()


def test_shared_skill_store_does_not_change_autocommit_jit(
    db_engine: sa.Engine,
) -> None:
    with db_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        before = conn.scalar(sa.text("SHOW jit"))
        assert (
            PgSkillStore(conn).fetch_latest_scores(
                StationId(uuid4()), ModelId("absent_model")
            )
            == []
        )
        assert conn.scalar(sa.text("SHOW jit")) == before
