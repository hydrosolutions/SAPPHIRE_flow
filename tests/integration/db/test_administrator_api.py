# ruff: noqa: SIM117, F811, ARG001
"""Plan 2026-12-16 A2: the Administrator routes and the end-correction widening,
against real roles (API login for reads, the real writer login for the end)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from sapphire_flow.api import app
from sapphire_flow.api.human_auth import OidcIdentity
from sapphire_flow.store.human_identity_store import PgHumanIdentityStore
from sapphire_flow.types.human_auth import HumanPermission, HumanPrincipal
from sapphire_flow.types.ids import StationId, TenantId, UserId
from tests.integration.db.test_level_correction_write_api import (
    _NOW,
    BASE,
    Env,
    Session,
    _add,
    _body,
    clean,  # noqa: F401
    env,  # noqa: F401
)
from tests.integration.db.test_role_bootstrap import role_harness  # noqa: F401

if TYPE_CHECKING:
    from collections.abc import Iterator

END = {"valid_to": "2026-03-01T00:00:00Z", "reason": "ended by administrator"}
ISSUER = "https://idp.example.org/"


def _user(
    env: Env,
    tenant: TenantId,
    name: str,
    *,
    administrator: bool = False,
    grants: dict[StationId, list[str]] | None = None,
) -> HumanPrincipal:
    with env.harness.owner_engine.begin() as conn:
        store = PgHumanIdentityStore(conn)
        user_id = UserId(uuid4())
        store.create_user(
            user_id=user_id,
            tenant_id=tenant,
            display_name=name,
            issuer=ISSUER,
            subject=str(user_id),
            now=_NOW,
            administrator=administrator,
        )
        for station, permissions in (grants or {}).items():
            for permission in permissions:
                store.grant(user_id, station, HumanPermission(permission), now=_NOW)
        principal = store.resolve_principal(issuer=ISSUER, subject=str(user_id))
    assert principal is not None
    return principal


@pytest.fixture
def people(env: Env, clean: None) -> Iterator[dict[str, HumanPrincipal]]:
    with env.harness.owner_engine.connect() as conn:
        other_tenant = TenantId(
            conn.execute(
                sa.text("SELECT tenant_id FROM stations WHERE id = :s"),
                {"s": env.s_other_tenant},
            ).scalar_one()
        )
    result = {
        "admin": _user(env, env.chwrr, "Admin One", administrator=True),
        "admin2": _user(env, env.chwrr, "Admin Two", administrator=True),
        "hydro": _user(
            env, env.chwrr, "Target Hydro", grants={env.s447: ["review", "correct"]}
        ),
        "other_tenant": _user(env, other_tenant, "Foreign Person"),
        "foreign_admin": _user(env, other_tenant, "Foreign Admin", administrator=True),
    }
    yield result
    with env.harness.owner_engine.begin() as conn:
        ids = [str(p.user_id) for p in result.values()]
        conn.execute(
            sa.text("DELETE FROM human_station_grants WHERE user_id = ANY(:i)"),
            {"i": ids},
        )
        conn.execute(
            sa.text("DELETE FROM user_external_identities WHERE user_id = ANY(:i)"),
            {"i": ids},
        )


def _as(env: Env, principal: HumanPrincipal) -> Session:
    return Session(env).as_person(principal)


def _audit(env: Env, event: str, target: str) -> list[Any]:
    return env.rows(
        "SELECT actor_id, detail FROM audit_log WHERE event_type = :e "
        "AND target_id = :t",
        e=event,
        t=target,
    )


class TestAdministratorGate:
    def test_a_non_administrator_gets_404_on_every_route(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        uid = people["hydro"].user_id
        session = _as(env, people["hydro"])
        try:
            c = session.client
            statuses = [
                c.get("/api/v1/admin/users").status_code,
                c.get("/api/v1/admin/level-corrections").status_code,
                c.get("/api/v1/admin/publications").status_code,
                c.post(
                    f"/api/v1/admin/users/{people['other_tenant'].user_id}/disable",
                    json={"reason": "x"},
                ).status_code,
                c.post(
                    f"/api/v1/admin/users/{uid}/grants/revoke",
                    json={
                        "reason": "x",
                        "station_id": str(env.s447),
                        "permission": "correct",
                    },
                ).status_code,
            ]
        finally:
            session.close()
        assert statuses == [404] * 5


class _Verifier:
    def __init__(self, principal: HumanPrincipal) -> None:
        self.subject = str(principal.user_id)

    def verify(self, token: str) -> OidcIdentity:
        return OidcIdentity(issuer=ISSUER, subject=self.subject)


class TestRealPrincipalResolution:
    def _get(self, env: Env, admin: HumanPrincipal) -> int:
        session = Session(env).as_person(None)
        app.state.human_oidc_verifier = _Verifier(admin)
        try:
            return session.client.get(
                "/api/v1/admin/users", headers={"Authorization": "Bearer a.b.c"}
            ).status_code
        finally:
            app.state.human_oidc_verifier = None
            session.close()

    def test_an_active_administrator_reads(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        assert self._get(env, people["admin"]) == 200

    def test_a_disabled_administrator_is_401(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        with env.harness.owner_engine.begin() as conn:
            conn.execute(
                sa.text("UPDATE users SET is_active = false WHERE id = :u"),
                {"u": people["admin"].user_id},
            )
        assert self._get(env, people["admin"]) == 401

    def test_a_signed_in_non_administrator_is_404(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        assert self._get(env, people["hydro"]) == 404


class TestListUsers:
    def test_it_lists_the_tenant_only_with_grants(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        session = _as(env, people["admin"])
        try:
            response = session.client.get("/api/v1/admin/users")
        finally:
            session.close()
        assert response.status_code == 200
        by_id = {u["id"]: u for u in response.json()}
        assert str(people["other_tenant"].user_id) not in by_id
        assert str(people["foreign_admin"].user_id) not in by_id
        hydro = by_id[str(people["hydro"].user_id)]
        assert {g["permission"] for g in hydro["grants"]} == {"review", "correct"}
        assert by_id[str(people["admin"].user_id)]["is_administrator"] is True


class TestDisable:
    def _post(self, env: Env, actor: HumanPrincipal, target: UserId, body: Any) -> Any:
        session = _as(env, actor)
        try:
            return session.client.post(
                f"/api/v1/admin/users/{target}/disable", json=body
            )
        finally:
            session.close()

    def test_it_disables_and_audits_the_verified_person_and_reason(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        target = people["hydro"].user_id
        response = self._post(
            env, people["admin"], target, {"reason": " left the team "}
        )
        assert response.status_code == 204, response.text
        active = env.rows("SELECT is_active FROM users WHERE id = :u", u=target)
        assert active[0].is_active is False
        (row,) = _audit(env, "user_deactivated", str(target))
        assert row.actor_id == people["admin"].user_id
        assert row.detail["reason"] == "left the team"

    @pytest.mark.parametrize("body", [{}, {"reason": ""}, {"reason": "   "}])
    def test_a_missing_or_blank_reason_is_422_and_changes_nothing(
        self, env: Env, people: dict[str, HumanPrincipal], body: dict[str, str]
    ) -> None:
        target = people["hydro"].user_id
        assert self._post(env, people["admin"], target, body).status_code == 422
        active = env.rows("SELECT is_active FROM users WHERE id = :u", u=target)
        assert active[0].is_active is True

    @pytest.mark.parametrize(
        "target", ["admin", "admin2", "other_tenant", "foreign_admin"]
    )
    def test_self_other_administrator_and_other_tenant_are_refused(
        self, env: Env, people: dict[str, HumanPrincipal], target: str
    ) -> None:
        response = self._post(
            env, people["admin"], people[target].user_id, {"reason": "x"}
        )
        assert response.status_code == 403
        active = env.rows(
            "SELECT is_active FROM users WHERE id = :u", u=people[target].user_id
        )
        assert active[0].is_active is True

    def test_an_unknown_user_is_refused(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        response = self._post(env, people["admin"], UserId(uuid4()), {"reason": "x"})
        assert response.status_code == 403

    def test_an_administrator_disabled_in_the_database_is_refused(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        with env.harness.owner_engine.begin() as conn:
            conn.execute(
                sa.text("UPDATE users SET is_active = false WHERE id = :u"),
                {"u": people["admin"].user_id},
            )
        response = self._post(
            env, people["admin"], people["hydro"].user_id, {"reason": "x"}
        )
        assert response.status_code == 403
        active = env.rows(
            "SELECT is_active FROM users WHERE id = :u", u=people["hydro"].user_id
        )
        assert active[0].is_active is True


class TestRevoke:
    def _post(
        self, env: Env, actor: HumanPrincipal, target: UserId, **body: Any
    ) -> Any:
        session = _as(env, actor)
        try:
            return session.client.post(
                f"/api/v1/admin/users/{target}/grants/revoke",
                json={
                    "station_id": str(env.s447),
                    "permission": "review",
                    "reason": "no longer on duty",
                }
                | body,
            )
        finally:
            session.close()

    def test_revoking_review_cascades_and_audits_actor_and_reason(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        target = people["hydro"].user_id
        response = self._post(env, people["admin"], target)
        assert response.status_code == 204, response.text
        assert (
            env.rows("SELECT 1 FROM human_station_grants WHERE user_id = :u", u=target)
            == []
        )
        (row,) = _audit(env, "human_grant_changed", str(target))
        assert row.actor_id == people["admin"].user_id
        assert row.detail["reason"] == "no longer on duty"
        assert row.detail["action"] == "revoke"
        assert row.detail["also_revoked_correct"] == "true"

    def test_a_grant_the_person_does_not_hold_is_404(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        response = self._post(
            env, people["admin"], people["hydro"].user_id, permission="publish"
        )
        assert response.status_code == 404

    @pytest.mark.parametrize("target", ["admin", "admin2", "other_tenant"])
    def test_self_administrator_and_other_tenant_are_refused(
        self, env: Env, people: dict[str, HumanPrincipal], target: str
    ) -> None:
        assert (
            self._post(env, people["admin"], people[target].user_id).status_code == 403
        )

    def test_a_blank_reason_is_422(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        response = self._post(env, people["admin"], people["hydro"].user_id, reason=" ")
        assert response.status_code == 422
        assert env.rows(
            "SELECT 1 FROM human_station_grants WHERE user_id = :u",
            u=people["hydro"].user_id,
        )

    def test_the_route_cannot_grant(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        response = self._post(
            env, people["admin"], people["hydro"].user_id, permission="publish"
        )
        assert response.status_code == 404
        assert not env.rows(
            "SELECT 1 FROM human_station_grants WHERE user_id = :u "
            "AND permission = 'publish'",
            u=people["hydro"].user_id,
        )


class TestOpenCorrections:
    def test_it_lists_open_records_of_the_tenant_only(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        hydro = _as(env, env.correct)
        try:
            open_id = _add(hydro, env.s447, _body()).json()["id"]
        finally:
            hydro.close()
        on_450 = _as(env, env.correct_on_450)
        try:
            ended_id = _add(on_450, env.s450, _body()).json()["id"]
            ended = on_450.client.post(
                BASE.format(sid=env.s450) + f"/{ended_id}/end", json=END
            )
            assert ended.status_code == 200, ended.text
        finally:
            on_450.close()
        listed = self._get(env, people["admin"])
        foreign = self._get(env, people["foreign_admin"])
        assert [r["id"] for r in listed["records"]] == [open_id]
        assert foreign["records"] == []

    @staticmethod
    def _get(env: Env, actor: HumanPrincipal) -> Any:
        session = _as(env, actor)
        try:
            return session.client.get("/api/v1/admin/level-corrections").json()
        finally:
            session.close()


class TestEndByAdministrator:
    def _open(self, env: Env) -> str:
        hydro = _as(env, env.correct)
        try:
            return _add(hydro, env.s447, _body()).json()["id"]
        finally:
            hydro.close()

    def test_it_ends_anyones_record_without_a_grant_and_audits_the_administrator(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        rid = self._open(env)
        session = _as(env, people["admin"])
        try:
            response = session.client.post(
                BASE.format(sid=env.s447) + f"/{rid}/end", json=END
            )
        finally:
            session.close()
        assert response.status_code == 200, response.text
        assert response.json()["ended_by"] == "Admin One"
        (row,) = _audit(env, "level_correction_ended", rid)
        assert row.actor_id == people["admin"].user_id
        assert row.detail["reason"] == END["reason"]
        assert row.detail["as_administrator"] == "true"

    @pytest.mark.parametrize("who", ["admin", "hydro"])
    def test_a_blank_reason_is_422_leaves_the_record_open_and_audits_nothing(
        self, env: Env, people: dict[str, HumanPrincipal], who: str
    ) -> None:
        rid = self._open(env)
        actor = people["admin"] if who == "admin" else env.correct
        session = _as(env, actor)
        try:
            response = session.client.post(
                BASE.format(sid=env.s447) + f"/{rid}/end",
                json=END | {"reason": "   "},
            )
        finally:
            session.close()
        assert response.status_code == 422
        assert env.rows("SELECT valid_to FROM level_corrections")[0].valid_to is None
        assert _audit(env, "level_correction_ended", rid) == []

    def test_the_stored_end_reason_is_stripped(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        rid = self._open(env)
        session = _as(env, people["admin"])
        try:
            response = session.client.post(
                BASE.format(sid=env.s447) + f"/{rid}/end",
                json=END | {"reason": "  re-surveyed  "},
            )
        finally:
            session.close()
        assert response.json()["end_reason"] == "re-surveyed"

    def test_an_ordinary_end_is_not_marked_as_administrator(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        rid = self._open(env)
        hydro = _as(env, env.correct)
        try:
            hydro.client.post(BASE.format(sid=env.s447) + f"/{rid}/end", json=END)
        finally:
            hydro.close()
        (row,) = _audit(env, "level_correction_ended", rid)
        assert "as_administrator" not in row.detail

    def test_the_administrator_is_refused_on_add_change_and_preview(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        rid = self._open(env)
        url = BASE.format(sid=env.s447)
        full = _body() | {"preview_digest": "a" * 64, "acknowledge_offset_zero": True}
        session = _as(env, people["admin"])
        try:
            statuses = [
                session.client.post(url + "/preview", json=_body()).status_code,
                session.client.post(url, json=full).status_code,
                session.client.post(url + f"/{rid}/change", json=full).status_code,
            ]
        finally:
            session.close()
        assert statuses == [403, 403, 403]
        assert env.rows("SELECT valid_to FROM level_corrections")[0].valid_to is None

    def test_another_tenants_administrator_cannot_end(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        rid = self._open(env)
        session = _as(env, people["foreign_admin"])
        try:
            response = session.client.post(
                BASE.format(sid=env.s447) + f"/{rid}/end", json=END
            )
        finally:
            session.close()
        assert response.status_code == 404

    def test_a_non_administrator_without_the_grant_is_still_403(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        rid = self._open(env)
        session = _as(env, env.review_only)
        try:
            response = session.client.post(
                BASE.format(sid=env.s447) + f"/{rid}/end", json=END
            )
        finally:
            session.close()
        assert response.status_code == 403

    def test_the_end_is_404_while_the_writer_login_is_not_enabled(
        self, env: Env, people: dict[str, HumanPrincipal]
    ) -> None:
        rid = self._open(env)
        session = Session(env, writer_enabled=False).as_person(people["admin"])
        try:
            response = session.client.post(
                BASE.format(sid=env.s447) + f"/{rid}/end", json=END
            )
        finally:
            session.close()
        assert response.status_code == 404
        assert env.rows("SELECT valid_to FROM level_corrections")[0].valid_to is None
