# pyright: reportUnknownMemberType=false
# ruff: noqa: TC001, TC003 -- FastAPI/Pydantic resolve annotations at runtime.
"""Administrator routes (plan 2026-12-16, A2): list the tenant's users, grants, open
level corrections and publications; revoke a grant; disable a user.

A tenant Administrator holds no station grant, so these read routes are its own. Every
route answers 404 to a person who is not an active Administrator. Revoke and disable
reuse the A1 in-app actor path of `cli/hydrologists.py` (verified actor, mandatory
reason, audit row). Ending a correction and withdrawing a forecast stay on their own
routes, which also admit the Administrator. Granting, creating users and the
Administrator marker stay on the host CLI."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from sapphire_flow.api.deps import get_connection, get_observation_clock, get_stores
from sapphire_flow.api.human_auth import require_human_principal
from sapphire_flow.api.level_correction_diagnosis import DiagnosisReader
from sapphire_flow.api.level_correction_records import (
    LevelCorrectionRecord,
    to_record,
)
from sapphire_flow.api.publication_gate import (
    PublicationGate,
    get_publication_gate,
    require_active_publication,
    require_publication_store,
)
from sapphire_flow.api.publication_views import (
    decision_response,
    make_cursor,
    parse_cursor,
)
from sapphire_flow.api.schemas import PublicationDecisionResponse
from sapphire_flow.cli.hydrologists import (
    change_hydrologist_grant,
    disable_hydrologist,
)
from sapphire_flow.db.metadata import human_station_grants, users
from sapphire_flow.store.human_identity_store import HumanIdentityError
from sapphire_flow.store.level_correction_store import PgLevelCorrectionStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.forecast_publication import WithdrawalState
from sapphire_flow.types.human_auth import HumanPermission, HumanPrincipal
from sapphire_flow.types.ids import StationId, UserId

router = APIRouter(prefix="/api/v1/admin", tags=["api-administrator"])


def require_administrator(
    principal: HumanPrincipal = Depends(require_human_principal),
) -> HumanPrincipal:
    if not principal.is_administrator:
        raise HTTPException(status_code=404, detail="Not found")
    return principal


class _Reason(BaseModel):
    model_config = {"extra": "forbid"}

    reason: str = Field(min_length=1)

    @field_validator("reason")
    @classmethod
    def _nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("a reason is required")
        return value.strip()


class DisableUserRequest(_Reason):
    pass


class RevokeGrantRequest(_Reason):
    station_id: UUID
    permission: Literal["review", "publish", "correct"]


class AdminGrant(BaseModel):
    station_id: str
    permission: str


class AdminUser(BaseModel):
    id: str
    display_name: str
    is_active: bool
    is_administrator: bool
    grants: list[AdminGrant]


class AdminPublicationEvent(BaseModel):
    sequence: int
    event_type: Literal["published", "replaced", "withdrawn"]
    withdrawn: bool
    current_selection_version: int | None
    """The key's selection version now: what a withdrawal must send as
    `expected_selection_version` (the decision's own version can be stale)."""
    decision: PublicationDecisionResponse


class AdminPublicationPage(BaseModel):
    items: list[AdminPublicationEvent]
    next_cursor: str | None


class AdminCorrectionList(BaseModel):
    records: list[LevelCorrectionRecord]


@router.get("/users", response_model=list[AdminUser])
def list_users(
    principal: HumanPrincipal = Depends(require_administrator),
    conn: sa.Connection = Depends(get_connection),
) -> list[AdminUser]:
    grants: dict[UUID, list[AdminGrant]] = {}
    for user_id, station_id, permission in conn.execute(
        sa.select(
            human_station_grants.c.user_id,
            human_station_grants.c.station_id,
            human_station_grants.c.permission,
        )
        .where(human_station_grants.c.tenant_id == principal.tenant_id)
        .order_by(human_station_grants.c.station_id, human_station_grants.c.permission)
    ):
        grants.setdefault(user_id, []).append(
            AdminGrant(station_id=str(station_id), permission=permission)
        )
    return [
        AdminUser(
            id=str(row.id),
            display_name=row.display_name,
            is_active=row.is_active,
            is_administrator=row.role == "org_admin",
            grants=grants.get(row.id, []),
        )
        for row in conn.execute(
            sa.select(users.c.id, users.c.display_name, users.c.is_active, users.c.role)
            .where(users.c.tenant_id == principal.tenant_id)
            .order_by(users.c.display_name, users.c.id)
        )
    ]


def _refused(exc: ValueError) -> HTTPException:
    if isinstance(exc, HumanIdentityError):
        return HTTPException(status_code=403, detail=str(exc))
    return HTTPException(status_code=422, detail=str(exc))


@router.post("/users/{user_id}/disable", status_code=204)
def disable_user(
    user_id: UUID,
    body: DisableUserRequest,
    principal: HumanPrincipal = Depends(require_administrator),
    conn: sa.Connection = Depends(get_connection),
    now: datetime = Depends(get_observation_clock),
) -> None:
    try:
        disable_hydrologist(
            conn,
            user_id=UserId(user_id),
            now=ensure_utc(now),
            actor=principal,
            reason=body.reason,
        )
    except ValueError as exc:
        raise _refused(exc) from None


@router.post("/users/{user_id}/grants/revoke", status_code=204)
def revoke_grant(
    user_id: UUID,
    body: RevokeGrantRequest,
    principal: HumanPrincipal = Depends(require_administrator),
    conn: sa.Connection = Depends(get_connection),
    now: datetime = Depends(get_observation_clock),
) -> None:
    try:
        changed = change_hydrologist_grant(
            conn,
            user_id=UserId(user_id),
            station_id=StationId(body.station_id),
            permission=HumanPermission(body.permission),
            action="revoke",
            now=ensure_utc(now),
            actor=principal,
            reason=body.reason,
        )
    except ValueError as exc:
        raise _refused(exc) from None
    if not changed:
        raise HTTPException(status_code=404, detail="Grant not found")


@router.get("/level-corrections", response_model=AdminCorrectionList)
def open_level_corrections(
    principal: HumanPrincipal = Depends(require_administrator),
    conn: sa.Connection = Depends(get_connection),
) -> AdminCorrectionList:
    records = PgLevelCorrectionStore(conn).fetch_open_for_tenant(principal.tenant_id)
    curves = {
        sid: DiagnosisReader(conn).curves(sid)
        for sid in {r.station_id for r in records}
    }
    return AdminCorrectionList(
        records=[to_record(r, curves[r.station_id]) for r in records]
    )


@router.get("/publications", response_model=AdminPublicationPage)
def publications(
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    principal: HumanPrincipal = Depends(require_administrator),
    stores: dict[str, Any] = Depends(get_stores),
    gate: PublicationGate = Depends(get_publication_gate),
) -> AdminPublicationPage:
    require_active_publication(principal.tenant_id, gate)
    after = parse_cursor(cursor)
    pub = require_publication_store(stores)
    pub.lock_read_snapshot()
    events = pub.fetch_events(
        after_sequence=after,
        limit=limit,
        tenant_ids=frozenset({principal.tenant_id}),
    )
    versions = {
        key: None if (sel := pub.fetch_selection(key)) is None else sel.version
        for key in {e.decision.key for e in events}
    }
    return AdminPublicationPage(
        items=[
            AdminPublicationEvent(
                sequence=e.sequence,
                event_type=e.event_type.value,
                withdrawn=e.withdrawal_state is WithdrawalState.WITHDRAWN,
                current_selection_version=versions[e.decision.key],
                decision=decision_response(e.decision),
            )
            for e in events
        ],
        next_cursor=make_cursor(events[-1].sequence if events else after),
    )
