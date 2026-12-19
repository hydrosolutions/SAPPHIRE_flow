# ruff: noqa: SIM117 -- raises-then-transaction nesting keeps the rollback visible.
"""Stage 2 M2-write: the level-correction write routes against real roles.

The API reads as `sapphire_api`; writes go through the real `sapphire_correction_writer`
LOGIN role, so the grants and the 0104/0112 guards are the production ones. Only the
person's identity is injected (the OIDC verifier is covered by its own tests): the
write-route matrix proves every route needs a signed-in person plus the station
`correct` grant, and answers 404 while the writer login is disabled (R5).
"""

from __future__ import annotations

import dataclasses
import random
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.pool import NullPool

from sapphire_flow.api import app
from sapphire_flow.api.deps import get_observation_clock
from sapphire_flow.api.human_auth import HumanAuthError, require_human_principal
from sapphire_flow.api.level_correction_diagnosis import DiagnosisReader
from sapphire_flow.api.routes import api_level_correction_write as write_routes
from sapphire_flow.db.correction_writer import build_writer_engine
from sapphire_flow.store.gauge_link_store import PgGaugeLinkWriter
from sapphire_flow.store.human_identity_store import PgHumanIdentityStore
from sapphire_flow.store.level_correction_store import (
    LOCK_NAMESPACE,
    PgLevelCorrectionStore,
)
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import InterpolationMethod, QcStatus
from sapphire_flow.types.gauge_link import GaugeZeroPoint
from sapphire_flow.types.human_auth import HumanPermission, HumanPrincipal
from sapphire_flow.types.ids import (
    LevelCorrectionId,
    RatingCurveId,
    StationId,
    TenantId,
    UserId,
)
from sapphire_flow.types.level_correction import FrozenLevelCorrection
from sapphire_flow.types.rating_curve import RatingCurve
from tests.conftest import make_observation, make_station_config
from tests.integration.db.dhm_import_support import run_stations
from tests.integration.db.test_correction_writer_role import WRITER_PW
from tests.integration.db.test_role_bootstrap import (
    role_harness,  # noqa: F401
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from tests.integration.db.test_role_bootstrap import _RoleBootstrapHarness

NOW = datetime(2026, 1, 15, tzinfo=UTC)
FIT_START = datetime(2025, 1, 1, tzinfo=UTC)
FIT_END = datetime(2025, 1, 11, tzinfo=UTC)
BASE = "/api/v1/stations/{sid}/level-correction/records"
_NOW = ensure_utc(NOW)


@dataclass
class Env:
    harness: _RoleBootstrapHarness
    api: sa.Engine
    writer: sa.Engine
    chwrr: TenantId
    s447: StationId
    s450: StationId
    s_other_tenant: StationId
    correct: HumanPrincipal
    review_only: HumanPrincipal
    correct_on_450: HumanPrincipal
    correct_user: UserId

    def owner(self) -> sa.Connection:
        return self.harness.owner_engine.connect()

    def rows(self, sql: str, **params: object) -> list[Any]:
        with self.owner() as conn:
            return list(conn.execute(sa.text(sql), params))


def _person(
    conn: sa.Connection, tenant: TenantId, name: str, grants: dict[StationId, list[str]]
) -> HumanPrincipal:
    store = PgHumanIdentityStore(conn)
    user_id = UserId(uuid4())
    store.create_user(
        user_id=user_id,
        tenant_id=tenant,
        display_name=name,
        issuer="https://idp.example.org/",
        subject=str(user_id),
        now=_NOW,
    )
    for station, permissions in grants.items():
        for permission in permissions:
            store.grant(user_id, station, HumanPermission(permission), now=_NOW)
    principal = store.resolve_principal(
        issuer="https://idp.example.org/", subject=str(user_id)
    )
    assert principal is not None
    return principal


def _seed_series(conn: sa.Connection, station: StationId) -> None:
    t = ensure_utc(FIT_START)
    autos = []
    index = 0
    while t < ensure_utc(FIT_END + timedelta(days=2)):
        autos.append(
            make_observation(
                station_id=station,
                parameter="water_level",
                value=1.5 + 0.0001 * index,
                timestamp=t,
                qc_status=QcStatus.QC_PASSED,
                rng=random.Random(f"{station}-{index}"),
            )
        )
        t += timedelta(hours=1)
        index += 1
    PgObservationStore(conn).store_observations(autos)
    conn.execute(
        sa.text(
            "INSERT INTO manual_stage_readings (station_id, timestamp, stage_m, "
            "delivery_id, source_file, stage_reference, imported_by, imported_at) "
            "VALUES (:s, :t, :v, 'd', 'f', 'assumed_same_as_rating', 'op', now())"
        ),
        [
            {"s": station, "t": FIT_START + timedelta(hours=6 * k + 1), "v": 1.55}
            for k in range(20)
        ],
    )


def _writer_engine(harness: _RoleBootstrapHarness) -> sa.Engine:
    """The production pool builder (its own statement and lock timeouts)."""
    secret = Path(tempfile.mkdtemp()) / "writer_pw"
    secret.write_text(WRITER_PW)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DATABASE_URL", harness.role_url("test", "test"))
        patch.setenv("SAPPHIRE_CORRECTION_WRITER_DB_PASSWORD_FILE", str(secret))
        engine = build_writer_engine()
    assert engine is not None
    return engine


@pytest.fixture(scope="module")
def env(role_harness: _RoleBootstrapHarness) -> Iterator[Env]:  # noqa: F811
    result = role_harness.run_bootstrap(
        "api-pw", "worker-pw", "backup-pw", correction_writer_password=WRITER_PW
    )
    assert result.returncode == 0, result.stderr
    with role_harness.owner_engine.begin() as conn:
        tenants = PgTenantStore(conn)
        tenants.ensure_tenant(
            tenant_id=TenantId(uuid4()), code="chwrr", name="CHWRR Nepal"
        )
        run_stations(conn)
        stations = PgStationStore(conn)
        s447 = stations.fetch_station_by_code("447", "dhm")
        s450 = stations.fetch_station_by_code("450", "dhm")
        assert s447 is not None
        assert s450 is not None
        swiss = make_station_config(code="SWISS-1")
        stations.store_station(swiss)
        _seed_series(conn, s447.id)
        _seed_series(conn, s450.id)
        links = PgGaugeLinkWriter(conn)
        location = links.create_location(tenant_id=s450.tenant_id, station_id=s450.id)
        links.insert_zero_point(
            location,
            GaugeZeroPoint(
                gauge_kind="automatic",
                zero_point_masl=100.0,
                datum_status="confirmed",
                feed_offset_m=0.0,
            ),
            note=None,
            updated_by="test",
            updated_at=_NOW,
        )
        correct = _person(
            conn, s447.tenant_id, "Hydro Logist", {s447.id: ["review", "correct"]}
        )
        review_only = _person(
            conn, s447.tenant_id, "Review Only", {s447.id: ["review"]}
        )
        on_450 = _person(
            conn, s447.tenant_id, "Other Station", {s450.id: ["review", "correct"]}
        )
        env = Env(
            harness=role_harness,
            api=sa.create_engine(
                role_harness.role_url("sapphire_api", "api-pw"), poolclass=NullPool
            ),
            writer=_writer_engine(role_harness),
            chwrr=s447.tenant_id,
            s447=s447.id,
            s450=s450.id,
            s_other_tenant=swiss.id,
            correct=correct,
            review_only=review_only,
            correct_on_450=on_450,
            correct_user=correct.user_id,
        )
    yield env
    env.api.dispose()
    env.writer.dispose()


@pytest.fixture
def clean(env: Env) -> Iterator[None]:
    def wipe() -> None:
        with env.harness.owner_engine.begin() as conn:
            conn.execute(sa.text("ALTER TABLE level_corrections DISABLE TRIGGER USER"))
            conn.execute(sa.text("DELETE FROM level_corrections"))
            conn.execute(sa.text("ALTER TABLE level_corrections ENABLE TRIGGER USER"))

    wipe()
    yield
    wipe()


class Session:
    def __init__(self, env: Env, *, writer_enabled: bool = True) -> None:
        self.env = env
        self.client = TestClient(app, raise_server_exceptions=False)
        app.state.engine = env.api
        app.state.correction_writer_engine = env.writer if writer_enabled else None
        app.dependency_overrides[get_observation_clock] = lambda: NOW

    def as_person(self, principal: HumanPrincipal | None) -> Session:
        if principal is None:
            app.dependency_overrides.pop(require_human_principal, None)
        else:
            app.dependency_overrides[require_human_principal] = lambda: principal
        return self

    def close(self) -> None:
        app.dependency_overrides.pop(require_human_principal, None)
        app.dependency_overrides.pop(get_observation_clock, None)
        app.state.correction_writer_engine = None


@pytest.fixture
def session(env: Env, clean: None) -> Iterator[Session]:  # noqa: ARG001
    current = Session(env).as_person(env.correct)
    yield current
    current.close()


def _body(**extra: object) -> dict[str, Any]:
    body: dict[str, Any] = {
        "method": "constant",
        "basis": "estimated_from_pairs",
        "offset_m": 0.03,
        "range_min_m": 1.0,
        "range_max_m": 2.0,
        "valid_from": "2026-01-01T00:00:00Z",
        "reason": "Gauge zero moved after the flood",
        "fit_start": FIT_START.isoformat(),
        "fit_end": FIT_END.isoformat(),
    }
    return body | extra


def _preview(session: Session, sid: StationId, body: dict[str, Any]) -> str:
    response = session.client.post(BASE.format(sid=sid) + "/preview", json=body)
    assert response.status_code == 200, response.text
    return response.json()["digest"]


def _add(
    session: Session,
    sid: StationId,
    body: dict[str, Any],
    *,
    ack: bool = True,
    digest: str | None = None,
) -> Any:
    digest = digest or _preview(session, sid, body)
    return session.client.post(
        BASE.format(sid=sid),
        json=body | {"preview_digest": digest, "acknowledge_offset_zero": ack},
    )


def _close(env: Env, curve: UUID, valid_to: datetime) -> None:
    with env.harness.owner_engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE rating_curves SET valid_to = :t WHERE id = :c"),
            {"t": valid_to, "c": curve},
        )


def _curve(
    env: Env, sid: StationId, version: int, valid_from: datetime, closed: bool = False
) -> UUID:
    curve = RatingCurve(
        id=RatingCurveId(uuid4()),
        station_id=sid,
        version=version,
        valid_from=ensure_utc(valid_from),
        valid_to=ensure_utc(datetime(2023, 12, 1, tzinfo=UTC)) if closed else None,
        points=[
            {"water_level": 0.0, "discharge": 0.0},
            {"water_level": 4.0, "discharge": 100.0},
        ],
        interpolation=InterpolationMethod.LINEAR,
        uploaded_by=None,
        created_at=_NOW,
    )
    with env.harness.owner_engine.begin() as conn:
        return PgRatingCurveStore(conn).store_rating_curve(curve)


@pytest.fixture
def curves(env: Env, clean: None) -> Iterator[None]:  # noqa: ARG001
    yield
    with env.harness.owner_engine.begin() as conn:
        conn.execute(sa.text("ALTER TABLE level_corrections DISABLE TRIGGER USER"))
        conn.execute(sa.text("DELETE FROM level_corrections"))
        conn.execute(sa.text("ALTER TABLE level_corrections ENABLE TRIGGER USER"))
        conn.execute(
            sa.text("DELETE FROM rating_curves WHERE station_id = :s"), {"s": env.s447}
        )


class TestWriterLoginDisabled:
    def test_every_write_route_is_404_while_the_writer_is_not_enabled(
        self,
        env: Env,
        session: Session,
    ) -> None:
        rid = _add(session, env.s447, _body()).json()["id"]
        digest = _preview(session, env.s447, _body(valid_from="2026-02-01T00:00:00Z"))
        full = _body(valid_from="2026-02-01T00:00:00Z") | {
            "preview_digest": digest,
            "acknowledge_offset_zero": True,
        }
        app.state.correction_writer_engine = None
        responses = [
            session.client.post(BASE.format(sid=env.s447), json=full),
            session.client.post(
                BASE.format(sid=env.s447) + f"/{rid}/end",
                json={"valid_to": "2026-03-01T00:00:00Z", "reason": "x"},
            ),
            session.client.post(
                BASE.format(sid=env.s447) + f"/{rid}/change", json=full
            ),
        ]
        assert [r.status_code for r in responses] == [404, 404, 404]
        assert [
            r.valid_to for r in env.rows("SELECT valid_to FROM level_corrections")
        ] == [None]

    def test_the_preview_does_not_need_the_writer(
        self,
        env: Env,
        clean: None,  # noqa: ARG002
    ) -> None:
        session = Session(env, writer_enabled=False).as_person(env.correct)
        try:
            assert _preview(session, env.s447, _body())
        finally:
            session.close()


class _FakeVerifier:
    def verify(self, token: str) -> object:
        raise HumanAuthError("invalid")


class TestWriteRouteMatrix:
    """Every write route: a signed-in person plus the station `correct` grant."""

    @staticmethod
    def _calls(
        env: Env, sid: StationId
    ) -> list[tuple[str, Callable[[TestClient], Any]]]:
        rid = uuid4()
        full = _body() | {"preview_digest": "a" * 64, "acknowledge_offset_zero": True}
        url = BASE.format(sid=sid)
        end = {"valid_to": "2026-03-01T00:00:00Z", "reason": "x"}
        return [
            ("preview", lambda c: c.post(url + "/preview", json=_body())),
            ("add", lambda c: c.post(url, json=full)),
            ("end", lambda c: c.post(url + f"/{rid}/end", json=end)),
            ("change", lambda c: c.post(url + f"/{rid}/change", json=full)),
        ]

    def test_no_signed_in_person_is_401(self, env: Env, clean: None) -> None:  # noqa: ARG002
        session = Session(env).as_person(None)
        app.state.human_oidc_verifier = _FakeVerifier()
        try:
            for name, call in self._calls(env, env.s447):
                assert call(session.client).status_code == 401, name
                headers = {"Authorization": "Bearer a.b.c"}
                session.client.headers.update(headers)
                assert call(session.client).status_code == 401, name
                session.client.headers.pop("Authorization")
        finally:
            app.state.human_oidc_verifier = None
            session.close()

    def test_a_person_without_correct_data_is_403(self, env: Env, clean: None) -> None:  # noqa: ARG002
        session = Session(env).as_person(env.review_only)
        try:
            statuses = {
                name: call(session.client).status_code
                for name, call in self._calls(env, env.s447)
            }
        finally:
            session.close()
        assert statuses == {"preview": 403, "add": 403, "end": 403, "change": 403}

    def test_a_grant_on_another_station_is_403(self, env: Env, clean: None) -> None:  # noqa: ARG002
        session = Session(env).as_person(env.correct_on_450)
        try:
            statuses = {
                name: call(session.client).status_code
                for name, call in self._calls(env, env.s447)
            }
        finally:
            session.close()
        assert statuses == {"preview": 403, "add": 403, "end": 403, "change": 403}

    def test_a_station_of_another_tenant_or_unknown_is_404(
        self,
        env: Env,
        clean: None,  # noqa: ARG002
    ) -> None:
        session = Session(env).as_person(env.correct)
        try:
            for sid in (env.s_other_tenant, StationId(uuid4())):
                statuses = {
                    name: call(session.client).status_code
                    for name, call in self._calls(env, sid)
                }
                assert set(statuses.values()) == {404}, statuses
        finally:
            session.close()


class TestAdd:
    def test_it_stores_the_record_and_audits_the_person(
        self, env: Env, session: Session
    ) -> None:
        response = _add(session, env.s447, _body())
        assert response.status_code == 201, response.text
        record = response.json()
        assert (record["requested_by"], record["method"]) == (
            "Hydro Logist",
            "constant",
        )
        stored = env.rows(
            "SELECT requested_by, offset_m FROM level_corrections WHERE id = :i",
            i=UUID(record["id"]),
        )
        assert [tuple(r) for r in stored] == [("Hydro Logist", 0.03)]
        audit = env.rows(
            "SELECT actor_type, actor_id, detail FROM audit_log "
            "WHERE event_type = 'level_correction_added' AND target_id = :t",
            t=record["id"],
        )
        assert len(audit) == 1
        assert audit[0].actor_type == "user"
        assert audit[0].actor_id == env.correct_user
        assert audit[0].detail["attribution"] == "application_asserted"
        assert audit[0].detail["acknowledge_offset_zero"] == "true"
        assert audit[0].detail["reason"] == "Gauge zero moved after the flood"

    def test_it_is_written_already_confirmed_and_both_people_are_audited(
        self, env: Env, session: Session
    ) -> None:
        response = _add(session, env.s447, _body())
        assert response.status_code == 201, response.text
        record = response.json()
        assert record["confirmed_by"] == "Hydro Logist"
        assert datetime.fromisoformat(record["confirmed_at"]) == NOW
        stored = env.rows(
            "SELECT confirmed_by, confirmed_at FROM level_corrections WHERE id = :i",
            i=UUID(record["id"]),
        )
        assert [tuple(r) for r in stored] == [("Hydro Logist", NOW)]
        (audit,) = env.rows(
            "SELECT detail FROM audit_log "
            "WHERE event_type = 'level_correction_added' AND target_id = :t",
            t=record["id"],
        )
        assert audit.detail["requested_by"] == "Hydro Logist"
        assert audit.detail["confirmed_by"] == "Hydro Logist"
        assert audit.detail["confirm_mode"] == "confirmed_now"

    def test_an_explicit_confirmed_now_equals_the_default(
        self, env: Env, session: Session
    ) -> None:
        digest = _preview(session, env.s447, _body())
        response = _add(
            session, env.s447, _body(confirm_mode="confirmed_now"), digest=digest
        )
        assert response.status_code == 201, response.text
        assert response.json()["confirmed_by"] == "Hydro Logist"

    def test_the_preview_does_not_accept_the_mode(
        self, env: Env, session: Session
    ) -> None:
        response = session.client.post(
            BASE.format(sid=env.s447) + "/preview",
            json=_body(confirm_mode="confirmed_now"),
        )
        assert response.status_code == 422

    def test_an_unknown_mode_is_refused_and_draft_is_not_offered(
        self, env: Env, session: Session
    ) -> None:
        digest = _preview(session, env.s447, _body())
        for mode in ("draft", "nonsense"):
            response = session.client.post(
                BASE.format(sid=env.s447),
                json=_body(confirm_mode=mode)
                | {"preview_digest": digest, "acknowledge_offset_zero": True},
            )
            assert response.status_code == 422, mode
        assert env.rows("SELECT 1 FROM level_corrections") == []

    def test_the_mode_does_not_change_the_preview_digest(
        self, env: Env, session: Session
    ) -> None:
        plain = _preview(session, env.s447, _body())
        again = _add(
            session, env.s447, _body(confirm_mode="confirmed_now"), digest=plain
        )
        assert again.status_code == 201, again.text

    def test_a_blank_reason_is_refused(self, env: Env, session: Session) -> None:
        body = _body(reason="")
        response = session.client.post(
            BASE.format(sid=env.s447),
            json=body | {"preview_digest": "a" * 64, "acknowledge_offset_zero": True},
        )
        assert response.status_code == 422

    def test_an_overlapping_add_is_409(self, env: Env, session: Session) -> None:
        assert _add(session, env.s447, _body()).status_code == 201
        second = _add(session, env.s447, _body(valid_from="2026-02-01T00:00:00Z"))
        assert second.status_code == 409

    def test_a_rule_violation_is_422(self, env: Env, session: Session) -> None:
        response = _add(session, env.s447, _body(slope=0.1), digest="a" * 64)
        assert response.status_code == 422


class TestOffsetLimit:
    @pytest.mark.parametrize("offset", [-3.1, -1.25, 4.0])
    def test_a_large_offset_is_stored_with_a_caution_in_the_preview(
        self, env: Env, session: Session, offset: float
    ) -> None:
        body = _body(offset_m=offset)
        preview = session.client.post(BASE.format(sid=env.s447) + "/preview", json=body)
        assert preview.status_code == 200, preview.text
        assert len(preview.json()["assumptions"]) == 1
        assert "datum" in preview.json()["assumptions"][0]
        assert "full shift is applied" in preview.json()["assumptions"][0]
        assert _add(session, env.s447, body).status_code == 201
        stored = env.rows("SELECT offset_m FROM level_corrections")
        assert [r.offset_m for r in stored] == [offset]

    @pytest.mark.parametrize("offset", [0.9, 1.0])
    def test_an_offset_up_to_one_metre_has_no_caution(
        self, env: Env, session: Session, offset: float
    ) -> None:
        preview = session.client.post(
            BASE.format(sid=env.s447) + "/preview", json=_body(offset_m=offset)
        )
        assert preview.json()["assumptions"] == []

    @pytest.mark.parametrize("offset", [4.01, -4.01])
    def test_an_offset_above_the_limit_is_422(
        self, env: Env, session: Session, offset: float
    ) -> None:
        response = _add(session, env.s447, _body(offset_m=offset), digest="a" * 64)
        assert response.status_code == 422

    def test_the_database_refuses_4_5_for_the_writer_role(
        self,
        env: Env,
        clean: None,  # noqa: ARG002
    ) -> None:
        insert = (
            "INSERT INTO level_corrections (station_id, method, offset_m, valid_from, "
            "basis, reason, requested_by, created_at, range_min_m, range_max_m, "
            "fit_start, fit_end) VALUES (:s, 'constant', :o, '2026-01-01', "
            "'estimated_from_pairs', 'r', 'x', now(), 1, 2, '2025-01-01', '2025-02-01')"
        )
        with env.writer.begin() as conn:
            conn.execute(sa.text(insert), {"s": env.s447, "o": -3.1})
        with (
            env.writer.connect() as conn,
            pytest.raises(sa.exc.IntegrityError, match="ck_level_corrections_bounds"),
        ):
            conn.execute(sa.text(insert), {"s": env.s450, "o": 4.5})


class TestRatingPairing:
    def test_an_add_records_the_active_curve_and_flags_a_later_table(
        self,
        env: Env,
        session: Session,
        curves: None,  # noqa: ARG002
    ) -> None:
        old = _curve(env, env.s447, 1, datetime(2024, 1, 1, tzinfo=UTC))
        _close(env, old, datetime(2024, 6, 1, tzinfo=UTC))
        active = _curve(env, env.s447, 2, datetime(2024, 6, 1, tzinfo=UTC))
        preview = session.client.post(
            BASE.format(sid=env.s447) + "/preview", json=_body()
        ).json()
        assert preview["rating_curve_id"] == str(active)
        assert preview["rating_version"] == 2
        created = _add(session, env.s447, _body())
        assert created.status_code == 201, created.text
        record = created.json()
        assert record["rating_curve_id"] == str(active)
        assert record["rating_version"] == 2
        assert record["rating_valid_from"].startswith("2024-06-01")
        assert record["rating_review_needed"] == "current"
        _close(env, active, datetime(2025, 6, 1, tzinfo=UTC))
        _curve(env, env.s447, 3, datetime(2025, 6, 1, tzinfo=UTC))

    def test_a_station_without_a_table_records_null(
        self,
        env: Env,
        session: Session,
        curves: None,  # noqa: ARG002
    ) -> None:
        record = _add(session, env.s447, _body()).json()
        assert record["rating_curve_id"] is None
        assert record["rating_review_needed"] == "not_recorded"

    def test_a_client_sent_rating_curve_id_is_refused(
        self,
        env: Env,
        session: Session,
        curves: None,  # noqa: ARG002
    ) -> None:
        body = _body(rating_curve_id=str(uuid4()))
        response = session.client.post(
            BASE.format(sid=env.s447),
            json=body | {"preview_digest": "a" * 64, "acknowledge_offset_zero": True},
        )
        assert response.status_code == 422

    def test_a_table_stored_after_the_preview_refuses_the_save(
        self,
        env: Env,
        session: Session,
        curves: None,  # noqa: ARG002
    ) -> None:
        _curve(env, env.s447, 1, datetime(2024, 1, 1, tzinfo=UTC))
        digest = _preview(session, env.s447, _body())
        _curve(env, env.s447, 0, datetime(2023, 1, 1, tzinfo=UTC), closed=True)
        assert _add(session, env.s447, _body(), digest=digest).status_code == 409

    def test_end_and_change_carry_the_pairing_on_both_records(
        self,
        env: Env,
        session: Session,
        curves: None,  # noqa: ARG002
    ) -> None:
        first = _curve(env, env.s447, 1, datetime(2024, 1, 1, tzinfo=UTC))
        rid = _add(session, env.s447, _body()).json()["id"]
        _close(env, first, datetime(2024, 6, 1, tzinfo=UTC))
        second = _curve(env, env.s447, 2, datetime(2024, 6, 1, tzinfo=UTC))
        body = _body(valid_from="2026-02-01T00:00:00Z", offset_m=0.05)
        digest = _preview(session, env.s447, body)
        changed = session.client.post(
            BASE.format(sid=env.s447) + f"/{rid}/change",
            json=body | {"preview_digest": digest, "acknowledge_offset_zero": True},
        ).json()
        assert changed["ended"]["rating_curve_id"] == str(first)
        assert changed["ended"]["rating_review_needed"] == "newer_table_stored"
        assert changed["created"]["rating_curve_id"] == str(second)
        assert changed["created"]["rating_review_needed"] == "current"
        ended = session.client.post(
            BASE.format(sid=env.s447) + f"/{changed['created']['id']}/end",
            json={"valid_to": "2026-06-01T00:00:00Z", "reason": "closing"},
        ).json()
        assert ended["rating_curve_id"] == str(second)
        assert ended["rating_review_needed"] == "current"

    def test_a_referenced_table_cannot_be_deleted_and_the_pairing_is_immutable(
        self,
        env: Env,
        session: Session,
        curves: None,  # noqa: ARG002
    ) -> None:
        curve = _curve(env, env.s447, 1, datetime(2024, 1, 1, tzinfo=UTC))
        rid = _add(session, env.s447, _body()).json()["id"]
        with (
            env.harness.owner_engine.connect() as conn,
            pytest.raises(
                sa.exc.IntegrityError, match="fk_level_corrections_rating_curve"
            ),
        ):
            conn.execute(
                sa.text("DELETE FROM rating_curves WHERE id = :c"), {"c": curve}
            )
        with (
            env.writer.connect() as conn,
            pytest.raises(sa.exc.ProgrammingError, match="permission denied"),
        ):
            conn.execute(
                sa.text(
                    "UPDATE level_corrections SET rating_curve_id = NULL WHERE id = :i"
                ),
                {"i": UUID(rid)},
            )


class TestRatingPairingRaces:
    def test_the_digest_and_the_pairing_use_one_curve_read(
        self,
        env: Env,
        session: Session,
        curves: None,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        first = _curve(env, env.s447, 1, datetime(2024, 1, 1, tzinfo=UTC))
        digest = _preview(session, env.s447, _body())
        real = DiagnosisReader.curves
        calls: list[int] = []

        def racing(self: DiagnosisReader, sid: StationId) -> list[RatingCurve]:
            calls.append(1)
            listed = real(self, sid)
            if len(calls) == 1:
                return listed
            later = dataclasses.replace(listed[0], id=RatingCurveId(uuid4()), version=2)
            return [*listed, later]

        monkeypatch.setattr(DiagnosisReader, "curves", racing)
        response = _add(session, env.s447, _body(), digest=digest)
        assert response.status_code == 201, response.text
        assert response.json()["rating_curve_id"] == str(first)
        assert len(calls) == 1

    @pytest.mark.parametrize("route", ["preview", "add", "change"])
    def test_the_curve_read_runs_under_the_preview_statement_timeout(
        self,
        env: Env,
        session: Session,
        monkeypatch: pytest.MonkeyPatch,
        route: str,
    ) -> None:
        rid = _add(session, env.s447, _body()).json()["id"]
        real = DiagnosisReader.curves
        seen: list[str] = []

        def watching(self: DiagnosisReader, sid: StationId) -> list[RatingCurve]:
            seen.append(str(self._conn.scalar(sa.text("SHOW statement_timeout"))))  # noqa: SLF001
            return real(self, sid)

        monkeypatch.setattr(DiagnosisReader, "curves", watching)
        base = BASE.format(sid=env.s447)
        stale = {"preview_digest": "a" * 64, "acknowledge_offset_zero": True}
        body = _body(valid_from="2026-02-01T00:00:00Z")
        response = {
            "preview": lambda: session.client.post(base + "/preview", json=body),
            "add": lambda: session.client.post(base, json=body | stale),
            "change": lambda: session.client.post(
                base + f"/{rid}/change", json=body | stale
            ),
        }[route]()
        assert response.status_code in (200, 409), response.text
        assert seen == ["20s"]

    def test_a_table_deleted_after_the_preview_is_a_stale_preview_409(
        self,
        env: Env,
        session: Session,
        curves: None,  # noqa: ARG002
    ) -> None:
        gone = _curve(env, env.s447, 1, datetime(2024, 1, 1, tzinfo=UTC))
        digest = _preview(session, env.s447, _body())
        with env.harness.owner_engine.begin() as conn:
            conn.execute(
                sa.text("DELETE FROM rating_curves WHERE id = :c"), {"c": gone}
            )
        response = _add(session, env.s447, _body(), digest=digest)
        assert response.status_code == 409
        assert "preview" in response.json()["error"]

    def test_a_pairing_foreign_key_failure_on_the_insert_is_409(
        self,
        env: Env,
        session: Session,
        curves: None,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        digest = _preview(session, env.s447, _body())
        monkeypatch.setattr(
            write_routes,
            "_paired",
            lambda record, _curves: dataclasses.replace(
                record, rating_curve_id=RatingCurveId(uuid4())
            ),
        )
        response = _add(session, env.s447, _body(), digest=digest)
        assert response.status_code == 409
        assert "rating table changed" in response.json()["error"]
        assert env.rows("SELECT 1 FROM level_corrections") == []

    def test_a_closed_latest_table_is_still_the_paired_one(
        self,
        env: Env,
        session: Session,
        curves: None,  # noqa: ARG002
    ) -> None:
        older = _curve(env, env.s447, 1, datetime(2020, 1, 1, tzinfo=UTC))
        _close(env, older, datetime(2022, 1, 1, tzinfo=UTC))
        latest = _curve(env, env.s447, 2, datetime(2022, 1, 1, tzinfo=UTC), closed=True)
        record = _add(session, env.s447, _body()).json()
        assert record["rating_curve_id"] == str(latest)
        assert record["rating_review_needed"] == "current"

    def test_a_dated_only_table_is_not_paired(
        self,
        env: Env,
        session: Session,
        curves: None,  # noqa: ARG002
    ) -> None:
        normal = _curve(env, env.s447, 1, datetime(2024, 1, 1, tzinfo=UTC))
        dated = RatingCurve(
            id=RatingCurveId(uuid4()),
            station_id=env.s447,
            version=2,
            valid_from=ensure_utc(datetime(2025, 6, 1, tzinfo=UTC)),
            valid_to=ensure_utc(datetime(2025, 9, 1, tzinfo=UTC)),
            points=[
                {"water_level": 0.0, "discharge": 0.0},
                {"water_level": 4.0, "discharge": 100.0},
            ],
            interpolation=InterpolationMethod.LINEAR,
            uploaded_by=None,
            created_at=_NOW,
        )
        with env.harness.owner_engine.begin() as conn:
            PgRatingCurveStore(conn).store_rating_curve(dated, dated_only=True)
        record = _add(session, env.s447, _body()).json()
        assert record["rating_curve_id"] == str(normal)
        assert record["rating_review_needed"] == "current"


class TestOffsetAcknowledgement:
    def test_it_is_refused_without_the_field_on_a_station_not_recorded_same_zero(
        self, env: Env, session: Session
    ) -> None:
        response = _add(session, env.s447, _body(), ack=False)
        assert response.status_code == 422
        assert "unresolved" in response.json()["error"]
        assert env.rows("SELECT 1 FROM level_corrections") == []

    def test_it_is_accepted_with_the_field(self, env: Env, session: Session) -> None:
        assert _add(session, env.s447, _body(), ack=True).status_code == 201

    def test_a_station_recorded_same_zero_needs_no_field(
        self,
        env: Env,
        clean: None,  # noqa: ARG002
    ) -> None:
        session = Session(env).as_person(env.correct_on_450)
        try:
            assert _add(session, env.s450, _body(), ack=False).status_code == 201
        finally:
            session.close()


class TestDigest:
    def test_a_digest_of_another_proposal_is_refused(
        self, env: Env, session: Session
    ) -> None:
        wrong = _preview(session, env.s447, _body(offset_m=0.04))
        assert _add(session, env.s447, _body(), digest=wrong).status_code == 409

    def test_a_changed_value_inside_the_fit_window_makes_it_stale(
        self, env: Env, session: Session
    ) -> None:
        digest = _preview(session, env.s447, _body())
        with env.harness.owner_engine.begin() as conn:
            conn.execute(
                sa.text(
                    "UPDATE manual_stage_readings SET stage_m = stage_m + 0.01 "
                    "WHERE station_id = :s AND timestamp = :t"
                ),
                {"s": env.s447, "t": FIT_START + timedelta(hours=1)},
            )
        try:
            assert _add(session, env.s447, _body(), digest=digest).status_code == 409
        finally:
            with env.harness.owner_engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "UPDATE manual_stage_readings SET stage_m = 1.55 "
                        "WHERE station_id = :s AND timestamp = :t"
                    ),
                    {"s": env.s447, "t": FIT_START + timedelta(hours=1)},
                )

    def test_a_changed_qc_status_with_the_same_count_makes_it_stale(
        self, env: Env, session: Session
    ) -> None:
        digest = _preview(session, env.s447, _body())
        stamp = ensure_utc(FIT_START + timedelta(hours=5))
        with env.harness.owner_engine.begin() as conn:
            conn.execute(
                sa.text(
                    "UPDATE observations SET qc_status = 'raw' WHERE station_id = :s "
                    "AND parameter = 'water_level' AND timestamp = :t"
                ),
                {"s": env.s447, "t": stamp},
            )
        try:
            assert _add(session, env.s447, _body(), digest=digest).status_code == 409
        finally:
            with env.harness.owner_engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "UPDATE observations SET qc_status = 'qc_passed' "
                        "WHERE station_id = :s AND parameter = 'water_level' "
                        "AND timestamp = :t"
                    ),
                    {"s": env.s447, "t": stamp},
                )

    def test_new_readings_after_the_fit_window_do_not_change_it(
        self, env: Env, session: Session
    ) -> None:
        digest = _preview(session, env.s447, _body())
        late = ensure_utc(FIT_END + timedelta(hours=3, minutes=7))
        with env.harness.owner_engine.begin() as conn:
            PgObservationStore(conn).store_observations(
                [
                    make_observation(
                        station_id=env.s447,
                        parameter="water_level",
                        value=1.6,
                        timestamp=late,
                        rng=random.Random("late"),
                    )
                ]
            )
        try:
            assert _preview(session, env.s447, _body()) == digest
            assert _add(session, env.s447, _body(), digest=digest).status_code == 201
        finally:
            with env.harness.owner_engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "DELETE FROM observations WHERE station_id = :s "
                        "AND parameter = 'water_level' AND timestamp = :t"
                    ),
                    {"s": env.s447, "t": late},
                )


class TestTimeLinear:
    def _body(self, **extra: object) -> dict[str, Any]:
        return (
            _body(
                method="linear_time",
                offset_m=0.019,
                offset_end_m=0.041,
                range_min_m=None,
                range_max_m=None,
                valid_to="2026-01-31T00:00:00Z",
            )
            | extra
        )

    def test_the_record_round_trips_as_the_twelve_field_evidence(
        self, env: Env, session: Session
    ) -> None:
        response = _add(session, env.s447, self._body())
        assert response.status_code == 201, response.text
        assert response.json()["offset_end_m"] == 0.041
        with env.api.connect() as conn:
            stored = PgLevelCorrectionStore(conn).fetch(
                LevelCorrectionId(UUID(response.json()["id"]))
            )
        assert stored is not None
        evidence = stored.freeze(0.0).to_evidence()
        assert len(evidence) == 12
        assert FrozenLevelCorrection.from_evidence(evidence) == stored.freeze(0.0)

    def test_an_add_without_an_end_date_is_refused(
        self, env: Env, session: Session
    ) -> None:
        response = _add(session, env.s447, self._body(valid_to=None), digest="a" * 64)
        assert response.status_code == 422
        assert "end date" in response.json()["error"]

    @pytest.mark.parametrize("method", ["constant", "linear"])
    def test_offset_end_is_refused_on_the_stage_methods(
        self, env: Env, session: Session, method: str
    ) -> None:
        pivot = 1.5 if method == "linear" else None
        body = _body(method=method, offset_end_m=0.04, pivot_stage_m=pivot)
        response = _add(session, env.s447, body, digest="a" * 64)
        assert response.status_code == 422
        assert "offset_end_m" in response.json()["error"]

    def test_ending_a_time_linear_record_early_is_refused(
        self, env: Env, session: Session
    ) -> None:
        rid = _add(session, env.s447, self._body()).json()["id"]
        response = session.client.post(
            BASE.format(sid=env.s447) + f"/{rid}/end",
            json={"valid_to": "2026-01-20T00:00:00Z", "reason": "early"},
        )
        assert response.status_code == 422
        assert "cannot be ended early" in response.json()["error"]


class TestEnd:
    def test_it_ends_an_open_record_and_audits_the_person(
        self, env: Env, session: Session
    ) -> None:
        rid = _add(session, env.s447, _body()).json()["id"]
        response = session.client.post(
            BASE.format(sid=env.s447) + f"/{rid}/end",
            json={"valid_to": "2026-03-01T00:00:00Z", "reason": "re-surveyed"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["ended_by"] == "Hydro Logist"
        audit = env.rows(
            "SELECT detail FROM audit_log WHERE event_type = 'level_correction_ended' "
            "AND target_id = :t",
            t=rid,
        )
        assert audit[0].detail["attribution"] == "application_asserted"

    def test_an_end_in_the_past_is_refused(self, env: Env, session: Session) -> None:
        rid = _add(session, env.s447, _body()).json()["id"]
        response = session.client.post(
            BASE.format(sid=env.s447) + f"/{rid}/end",
            json={"valid_to": "2026-01-10T00:00:00Z", "reason": "x"},
        )
        assert response.status_code == 422
        assert (
            env.rows("SELECT 1 FROM level_corrections WHERE valid_to IS NOT NULL") == []
        )

    def test_a_record_of_another_station_is_404(
        self, env: Env, session: Session
    ) -> None:
        rid = _add(session, env.s447, _body()).json()["id"]
        other = Session(env).as_person(env.correct_on_450)
        try:
            response = other.client.post(
                BASE.format(sid=env.s450) + f"/{rid}/end",
                json={"valid_to": "2026-03-01T00:00:00Z", "reason": "x"},
            )
        finally:
            other.close()
        assert response.status_code == 404


class TestChange:
    def _change(
        self, session: Session, sid: StationId, rid: str, body: dict[str, Any]
    ) -> Any:
        digest = _preview(session, sid, body)
        return session.client.post(
            BASE.format(sid=sid) + f"/{rid}/change",
            json=body | {"preview_digest": digest, "acknowledge_offset_zero": True},
        )

    def test_it_ends_the_old_record_where_the_new_one_starts(
        self, env: Env, session: Session
    ) -> None:
        rid = _add(session, env.s447, _body()).json()["id"]
        response = self._change(
            session,
            env.s447,
            rid,
            _body(valid_from="2026-02-01T00:00:00Z", offset_m=0.05),
        )
        assert response.status_code == 201, response.text
        payload = response.json()
        assert payload["ended"]["valid_to"] == payload["created"]["valid_from"]
        assert payload["created"]["offset_m"] == 0.05
        assert payload["created"]["confirmed_by"] == "Hydro Logist"
        assert datetime.fromisoformat(payload["created"]["confirmed_at"]) == NOW
        assert payload["ended"]["confirmed_by"] == "Hydro Logist"

    def test_a_change_that_would_end_the_old_record_in_the_past_is_refused(
        self, env: Env, session: Session
    ) -> None:
        rid = _add(session, env.s447, _body()).json()["id"]
        response = self._change(
            session, env.s447, rid, _body(valid_from="2026-01-10T00:00:00Z")
        )
        assert response.status_code == 422
        rows = env.rows("SELECT id, valid_to FROM level_corrections")
        assert [(str(r.id), r.valid_to) for r in rows] == [(rid, None)]

    def test_a_failure_after_the_end_leaves_the_old_record_open(
        self, env: Env, session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rid = _add(session, env.s447, _body()).json()["id"]

        def boom(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("forced failure after the end")

        monkeypatch.setattr(write_routes, "_add_audit", boom)
        response = self._change(
            session, env.s447, rid, _body(valid_from="2026-02-01T00:00:00Z")
        )
        assert response.status_code == 500
        rows = env.rows("SELECT id, valid_to FROM level_corrections")
        assert [(str(r.id), r.valid_to) for r in rows] == [(rid, None)]
        assert (
            env.rows(
                "SELECT 1 FROM audit_log WHERE event_type = 'level_correction_ended' "
                "AND target_id = :t",
                t=rid,
            )
            == []
        )


class TestLockTimeout:
    def test_a_stuck_station_lock_answers_503_not_a_hang(
        self, env: Env, session: Session
    ) -> None:
        key = int.from_bytes(env.s447.bytes[:4], "big", signed=True)
        holder = env.harness.owner_engine.connect()
        try:
            with holder.begin():
                holder.execute(
                    sa.text("SELECT pg_advisory_xact_lock(:ns, :k)"),
                    {"ns": LOCK_NAMESPACE, "k": key},
                )
                response = _add(session, env.s447, _body())
        finally:
            holder.close()
        assert response.status_code == 503


class TestWriterPoolExhaustion:
    def test_a_pool_timeout_or_a_lost_connection_answers_503(
        self, env: Env, session: Session
    ) -> None:
        class _Exhausted:
            def __init__(self, error: Exception) -> None:
                self._error = error

            def begin(self) -> None:
                raise self._error

        digest = _preview(session, env.s447, _body())
        body = _body() | {"preview_digest": digest, "acknowledge_offset_zero": True}
        for error in (
            PoolTimeoutError("QueuePool limit reached"),
            OperationalError("connect", {}, Exception("server closed")),
        ):
            app.state.correction_writer_engine = _Exhausted(error)
            assert (
                session.client.post(BASE.format(sid=env.s447), json=body).status_code
                == 503
            )


def test_the_api_role_stays_read_only(env: Env) -> None:
    with pytest.raises(sa.exc.ProgrammingError, match="permission denied"):
        with env.api.begin() as conn:
            conn.execute(sa.text("DELETE FROM level_corrections"))
