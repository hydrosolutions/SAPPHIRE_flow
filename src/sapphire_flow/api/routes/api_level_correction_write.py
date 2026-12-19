# pyright: reportUnknownMemberType=false
"""Level-correction write routes (Stage 2 M2-write): preview, add, end, change.

Every route needs a signed-in person (human OIDC token) holding the `correct` grant
(and so `review`) on the station; only the end route also admits a tenant
Administrator (no grant needed, plan 2026-12-16 A2). Writes run on their own
connection pool as the `sapphire_correction_writer` LOGIN role, which exists only
when the opt-in overlay enables it; without it the write routes answer 404 (sign-in
plan R5). The API role stays read-only. Digest and feed-offset checks read on the
API connection; the database guard triggers (tenant, overlap, end-only) apply to the
writer's session.

The person recorded (`requested_by`, the audit actor) is asserted by this layer from
the verified token; the database cannot tell which person wrote."""

from __future__ import annotations

import dataclasses
import hmac
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Final, TypeVar
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from sapphire_flow.api.deps import get_connection, get_observation_clock
from sapphire_flow.api.human_auth import require_human_principal
from sapphire_flow.api.level_correction_diagnosis import DiagnosisReader
from sapphire_flow.api.level_correction_digest import preview_digest
from sapphire_flow.api.level_correction_records import (
    LevelCorrectionRecord,
    active_curve,
    to_record,
)
from sapphire_flow.api.level_correction_write import (
    AddCorrectionRequest,
    ChangeResult,
    ConfirmMode,
    CorrectionProposal,
    EndCorrectionRequest,
    PreviewDigest,
)
from sapphire_flow.api.schemas import ErrorResponse
from sapphire_flow.services.gauge_link_datum import applied_feed_offset
from sapphire_flow.services.level_correction_apply import (
    StacksOnProofOffsetError,
    check_stacks_on_proof_offset,
)
from sapphire_flow.services.level_correction_diagnosis import (
    DiagnosisLimitError,
    offset_cautions,
)
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.human_identity_store import PgHumanIdentityStore
from sapphire_flow.store.level_correction_store import PgLevelCorrectionStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.types.auth import AuditEntry
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.enums import AuditEventType
from sapphire_flow.types.human_auth import HumanPermission, HumanPrincipal
from sapphire_flow.types.ids import LevelCorrectionId, StationId
from sapphire_flow.types.level_correction import (
    LevelCorrection,
    LevelCorrectionOverlapError,
)

if TYPE_CHECKING:
    from sapphire_flow.types.rating_curve import RatingCurve

router = APIRouter(prefix="/api/v1", tags=["api-level-correction-write"])

_ERROR = {"model": ErrorResponse}
_COMMON: Final[dict[int | str, dict[str, object]]] = {
    400: {**_ERROR, "description": "Malformed station or record id."},
    401: {**_ERROR, "description": "Missing or invalid human access token."},
    403: {**_ERROR, "description": "The person lacks Correct data on this station."},
    404: {
        **_ERROR,
        "description": "Unknown or other-tenant station or record, or the "
        "correction writer login is not enabled on this deployment.",
    },
    409: {**_ERROR, "description": "Stale preview, overlap, or a busy station."},
    422: {**_ERROR, "description": "The request is refused by a correction rule."},
}
_PREVIEW_STATEMENT_TIMEOUT: Final = "20s"
_ATTRIBUTION: Final = "application_asserted"
_LOCK_NOT_AVAILABLE: Final = "55P03"
_QUERY_CANCELED: Final = "57014"
_EXCLUSION_VIOLATION: Final = "23P01"
_INSUFFICIENT_PRIVILEGE: Final = "42501"
_FOREIGN_KEY_VIOLATION: Final = "23503"
_PAIRING_FK: Final = "fk_level_corrections_rating_curve"

T = TypeVar("T")


def correction_writer_engine(request: Request) -> sa.Engine:
    engine: sa.Engine | None = getattr(
        request.app.state, "correction_writer_engine", None
    )
    if engine is None:
        raise HTTPException(status_code=404, detail="Not found")
    return engine


def _correcting_station(
    station_id: str,
    principal: HumanPrincipal,
    conn: sa.Connection,
    *,
    allow_administrator: bool = False,
) -> StationId:
    try:
        sid = StationId(UUID(station_id))
    except ValueError:
        raise HTTPException(
            status_code=400, detail=f"Invalid station_id: {station_id}"
        ) from None
    station = PgStationStore(conn).fetch_station(sid)
    if station is None or station.tenant_id != principal.tenant_id:
        raise HTTPException(status_code=404, detail="Station not found")
    if allow_administrator and principal.is_administrator:
        return sid
    if not principal.allows(sid, HumanPermission.CORRECT):
        raise HTTPException(
            status_code=403, detail="Correct data permission required on this station"
        )
    return sid


def _person(principal: HumanPrincipal, conn: sa.Connection) -> str:
    user = PgHumanIdentityStore(conn).fetch_user(principal.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Unknown person")
    return user.display_name


def _record_from(
    body: CorrectionProposal,
    sid: StationId,
    *,
    person: str,
    now: datetime,
) -> LevelCorrection:
    try:
        return body.to_record(sid, requested_by=person, now=ensure_utc(now))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _read_curves(conn: sa.Connection, sid: StationId) -> list[RatingCurve]:
    """The request's single curve read, under the preview statement timeout (set
    first, so the read and the digest queries are both bounded)."""
    conn.execute(
        sa.text(f"SET LOCAL statement_timeout = '{_PREVIEW_STATEMENT_TIMEOUT}'")
    )
    return DiagnosisReader(conn).curves(sid)


def _digest_of(
    conn: sa.Connection, record: LevelCorrection, curves: Sequence[RatingCurve]
) -> str:
    try:
        return preview_digest(DiagnosisReader(conn), record, curves)
    except DiagnosisLimitError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _verified(
    conn: sa.Connection,
    record: LevelCorrection,
    body: AddCorrectionRequest,
    curves: Sequence[RatingCurve],
) -> None:
    """The digest recomputed on the API connection (the writer cannot read
    observations) and the feed-offset rule. Inputs may change between this read and
    the write; the record carries its own fit period and digest-time evidence, and a
    later diagnosis shows any drift (accepted for the MVP)."""
    if not hmac.compare_digest(_digest_of(conn, record, curves), body.preview_digest):
        raise HTTPException(
            status_code=409,
            detail="The preview is stale or does not match this request; "
            "preview again.",
        )
    effective = applied_feed_offset(DiagnosisReader(conn).gauge_link(record.station_id))
    acknowledged = record.stacks_on_proof_offset
    if effective is None and body.acknowledge_offset_zero:
        effective, acknowledged = 0.0, True
    try:
        check_stacks_on_proof_offset(record, effective, acknowledged)
    except StacksOnProofOffsetError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _paired(record: LevelCorrection, curves: Sequence[RatingCurve]) -> LevelCorrection:
    """The record with the station's active rating table (None when it has none).
    `curves` is the list the digest was computed from (read once per request on the
    API connection: the writer login cannot read `rating_curves`)."""
    curve = active_curve(curves)
    return dataclasses.replace(
        record, rating_curve_id=None if curve is None else curve.id
    )


def _confirmed(
    record: LevelCorrection,
    body: AddCorrectionRequest,
    *,
    person: str,
    now: UtcDatetime,
) -> LevelCorrection:
    match body.confirm_mode:
        case ConfirmMode.CONFIRMED_NOW:
            return dataclasses.replace(record, confirmed_by=person, confirmed_at=now)


def _write(
    engine: sa.Engine, sid: StationId, action: Callable[[sa.Connection], T]
) -> T:
    """One writer transaction under the station lock. Database refusals map to
    clear statuses; anything else is a bug and propagates."""
    try:
        with engine.begin() as wconn:
            PgLevelCorrectionStore(wconn).lock_station(sid)
            return action(wconn)
    except LevelCorrectionOverlapError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except DBAPIError as exc:
        state = getattr(exc.orig, "sqlstate", None)
        if state in (_LOCK_NOT_AVAILABLE, _QUERY_CANCELED):
            raise HTTPException(
                status_code=503, detail="The station is busy; try again."
            ) from None
        if state == _EXCLUSION_VIOLATION:
            raise HTTPException(
                status_code=409, detail="The interval overlaps another record."
            ) from None
        if (
            state == _FOREIGN_KEY_VIOLATION
            and getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            == _PAIRING_FK
        ):
            raise HTTPException(
                status_code=409,
                detail="The rating table changed; preview again.",
            ) from None
        if state == _INSUFFICIENT_PRIVILEGE:
            raise HTTPException(
                status_code=403, detail="The database refused this correction."
            ) from None
        if isinstance(exc, OperationalError) and state is None:
            raise HTTPException(
                status_code=503, detail="The database is unavailable; try again."
            ) from None
        raise
    except PoolTimeoutError:
        raise HTTPException(
            status_code=503, detail="The database is busy; try again."
        ) from None


def _audit(
    wconn: sa.Connection,
    event: AuditEventType,
    principal: HumanPrincipal,
    record: LevelCorrection,
    now: UtcDatetime,
    detail: dict[str, str],
) -> None:
    PgAuditLogStore(wconn).append_entry(
        AuditEntry.user(
            actor_id=principal.user_id,
            event_type=event,
            target_type="level_correction",
            target_id=str(record.id),
            detail={
                "attribution": _ATTRIBUTION,
                "station_id": str(record.station_id),
                "method": record.method,
                "basis": record.basis,
                "valid_from": record.valid_from.isoformat(),
                **detail,
            },
            ip_address=None,
            created_at=now,
        )
    )


def _add_audit(
    wconn: sa.Connection,
    principal: HumanPrincipal,
    record: LevelCorrection,
    body: AddCorrectionRequest,
    now: UtcDatetime,
    extra: dict[str, str] | None = None,
) -> None:
    _audit(
        wconn,
        AuditEventType.LEVEL_CORRECTION_ADDED,
        principal,
        record,
        now,
        {
            "requested_by": record.requested_by,
            "confirm_mode": body.confirm_mode.value,
            "confirmed_by": record.confirmed_by or "",
            "reason": record.reason,
            "acknowledge_offset_zero": str(body.acknowledge_offset_zero).lower(),
            "preview_digest": body.preview_digest,
            **(extra or {}),
        },
    )


def _record_id(record_id: str) -> LevelCorrectionId:
    try:
        return LevelCorrectionId(UUID(record_id))
    except ValueError:
        raise HTTPException(
            status_code=400, detail=f"Invalid record_id: {record_id}"
        ) from None


def _existing(conn: sa.Connection, sid: StationId, record_id: str) -> LevelCorrection:
    record = PgLevelCorrectionStore(conn).fetch(_record_id(record_id))
    if record is None or record.station_id != sid:
        raise HTTPException(status_code=404, detail="Record not found")
    return record


@router.post(
    "/stations/{station_id}/level-correction/records/preview",
    response_model=PreviewDigest,
    responses=_COMMON,
)
def preview_level_correction(
    station_id: str,
    body: CorrectionProposal,
    principal: HumanPrincipal = Depends(require_human_principal),
    conn: sa.Connection = Depends(get_connection),
    now: datetime = Depends(get_observation_clock),
) -> PreviewDigest:
    sid = _correcting_station(station_id, principal, conn)
    record = _record_from(body, sid, person=_person(principal, conn), now=now)
    curves = _read_curves(conn, sid)
    digest = _digest_of(conn, record, curves)
    curve = active_curve(curves)
    return PreviewDigest(
        digest=digest,
        assumptions=offset_cautions(record),
        rating_curve_id=None if curve is None else str(curve.id),
        rating_version=None if curve is None else curve.version,
        rating_valid_from=None if curve is None else curve.valid_from,
        rating_valid_to=None if curve is None else curve.valid_to,
    )


@router.post(
    "/stations/{station_id}/level-correction/records",
    response_model=LevelCorrectionRecord,
    status_code=201,
    responses=_COMMON,
)
def add_level_correction(
    station_id: str,
    body: AddCorrectionRequest,
    writer: sa.Engine = Depends(correction_writer_engine),
    principal: HumanPrincipal = Depends(require_human_principal),
    conn: sa.Connection = Depends(get_connection),
    now: datetime = Depends(get_observation_clock),
) -> LevelCorrectionRecord:
    sid = _correcting_station(station_id, principal, conn)
    person = _person(principal, conn)
    record = _record_from(body, sid, person=person, now=now)
    curves = _read_curves(conn, sid)
    _verified(conn, record, body, curves)
    record = _confirmed(
        _paired(record, curves), body, person=person, now=ensure_utc(now)
    )

    def action(wconn: sa.Connection) -> None:
        PgLevelCorrectionStore(wconn).add(record)
        _add_audit(wconn, principal, record, body, record.created_at)

    _write(writer, sid, action)
    return to_record(record, curves)


@router.post(
    "/stations/{station_id}/level-correction/records/{record_id}/end",
    response_model=LevelCorrectionRecord,
    responses=_COMMON,
)
def end_level_correction(
    station_id: str,
    record_id: str,
    body: EndCorrectionRequest,
    writer: sa.Engine = Depends(correction_writer_engine),
    principal: HumanPrincipal = Depends(require_human_principal),
    conn: sa.Connection = Depends(get_connection),
    now: datetime = Depends(get_observation_clock),
) -> LevelCorrectionRecord:
    sid = _correcting_station(station_id, principal, conn, allow_administrator=True)
    as_administrator = not principal.allows(sid, HumanPermission.CORRECT)
    existing = _existing(conn, sid, record_id)
    valid_to = ensure_utc(body.valid_to)
    if valid_to < ensure_utc(now):
        raise HTTPException(
            status_code=422,
            detail="A correction cannot be ended in the past; add a new one instead.",
        )
    person = _person(principal, conn)
    stamp = ensure_utc(now)

    def action(wconn: sa.Connection) -> LevelCorrection:
        store = PgLevelCorrectionStore(wconn)
        store.end(
            existing.id,
            valid_to=valid_to,
            ended_by=person,
            ended_at=stamp,
            end_reason=body.reason,
        )
        _audit(
            wconn,
            AuditEventType.LEVEL_CORRECTION_ENDED,
            principal,
            existing,
            stamp,
            {
                "valid_to": valid_to.isoformat(),
                "reason": body.reason,
                **({"as_administrator": "true"} if as_administrator else {}),
            },
        )
        ended = store.fetch(existing.id)
        assert ended is not None
        return ended

    return to_record(_write(writer, sid, action), DiagnosisReader(conn).curves(sid))


@router.post(
    "/stations/{station_id}/level-correction/records/{record_id}/change",
    response_model=ChangeResult,
    status_code=201,
    responses=_COMMON,
)
def change_level_correction(
    station_id: str,
    record_id: str,
    body: AddCorrectionRequest,
    writer: sa.Engine = Depends(correction_writer_engine),
    principal: HumanPrincipal = Depends(require_human_principal),
    conn: sa.Connection = Depends(get_connection),
    now: datetime = Depends(get_observation_clock),
) -> ChangeResult:
    """End the old record where the new one starts, then add the new one: one
    writer transaction, so a refusal leaves the old record open."""
    sid = _correcting_station(station_id, principal, conn)
    existing = _existing(conn, sid, record_id)
    person = _person(principal, conn)
    record = _record_from(body, sid, person=person, now=now)
    curves = _read_curves(conn, sid)
    _verified(conn, record, body, curves)
    stamp = ensure_utc(now)
    record = _confirmed(_paired(record, curves), body, person=person, now=stamp)
    if record.valid_from < stamp and record.method != "linear_time":
        raise HTTPException(
            status_code=422,
            detail="A correction cannot be ended in the past; add a new one instead.",
        )

    def action(wconn: sa.Connection) -> LevelCorrection:
        store = PgLevelCorrectionStore(wconn)
        store.end(
            existing.id,
            valid_to=record.valid_from,
            ended_by=person,
            ended_at=stamp,
            end_reason=f"changed: {record.reason}",
        )
        _audit(
            wconn,
            AuditEventType.LEVEL_CORRECTION_ENDED,
            principal,
            existing,
            stamp,
            {"valid_to": record.valid_from.isoformat(), "reason": record.reason},
        )
        store.add(record)
        _add_audit(
            wconn,
            principal,
            record,
            body,
            stamp,
            {"replaces": str(existing.id)},
        )
        ended = store.fetch(existing.id)
        assert ended is not None
        return ended

    ended = _write(writer, sid, action)
    return ChangeResult(
        ended=to_record(ended, curves), created=to_record(record, curves)
    )
