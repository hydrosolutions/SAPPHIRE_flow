"""Read-only level-correction routes (Plan 545 M3, Stage 2 M2-read): records and
diagnosis, reviewer and admin tokens."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import OperationalError

from sapphire_flow.api.deps import get_connection, get_observation_clock
from sapphire_flow.api.level_correction_diagnosis import (
    DEFAULT_WINDOW_DAYS,
    MAX_WINDOW,
    DiagnosisReader,
    LevelCorrectionDiagnosis,
    build_diagnosis,
)
from sapphire_flow.api.level_correction_records import (
    LevelCorrectionRecord,
    LevelCorrectionRecordList,
    to_record,
)
from sapphire_flow.api.level_correction_suggestion import (
    LevelCorrectionSuggestion,
    build_suggestion,
)
from sapphire_flow.api.schemas import ErrorResponse
from sapphire_flow.api.security import (
    Principal,
    ensure_station_in_scope,
    require_reviewer,
)
from sapphire_flow.services.level_correction_diagnosis import (
    DEFAULT_WINDOW,
    DiagnosisLimitError,
)
from sapphire_flow.store.level_correction_store import PgLevelCorrectionStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.ids import LevelCorrectionId, StationId

router = APIRouter(prefix="/api/v1", tags=["api-level-correction"])

_ERROR = {"model": ErrorResponse}
_COMMON: Final[dict[int | str, dict[str, object]]] = {
    400: {**_ERROR, "description": "Malformed station or record id."},
    401: {**_ERROR, "description": "Missing or invalid access token."},
    403: {**_ERROR, "description": "Reviewer or admin token required."},
    404: {
        **_ERROR,
        "description": "Unknown, out-of-scope or other-tenant station; unknown record.",
    },
}


def _aware(value: datetime | None, label: str) -> datetime | None:
    if value is not None and value.tzinfo is None:
        raise HTTPException(
            status_code=422, detail=f"`{label}` needs a timezone offset"
        )
    return value


STATEMENT_TIMEOUT: Final = "20s"
_QUERY_CANCELED = "57014"


def _scoped_station(
    station_id: str, principal: Principal, conn: sa.Connection
) -> StationId:
    try:
        sid = StationId(UUID(station_id))
    except ValueError:
        raise HTTPException(
            status_code=400, detail=f"Invalid station_id: {station_id}"
        ) from None
    ensure_station_in_scope(principal, sid)
    station = PgStationStore(conn).fetch_station(sid)
    if station is None or (
        principal.tenant_id is not None and station.tenant_id != principal.tenant_id
    ):
        raise HTTPException(status_code=404, detail="Station not found")
    return sid


def _overlap_window(
    reader: DiagnosisReader, station_id: StationId
) -> tuple[UtcDatetime, UtcDatetime]:
    try:
        overlap = reader.overlap(station_id)
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) != _QUERY_CANCELED:
            raise
        raise HTTPException(
            status_code=503,
            detail="The overlap could not be determined in time; pass `from` and `to`.",
        ) from None
    if overlap is None:
        raise HTTPException(
            status_code=422,
            detail="The manual and automatic series do not overlap; "
            "pass `from` and `to`.",
        )
    start, end = overlap
    if end - start > MAX_WINDOW:
        raise HTTPException(
            status_code=422,
            detail=f"The overlap is longer than {MAX_WINDOW.days} days; "
            "pass `from` and `to`.",
        )
    return start, end


@router.get(
    "/stations/{station_id}/level-correction/records",
    response_model=LevelCorrectionRecordList,
    responses=_COMMON,
)
def level_correction_records(
    station_id: str,
    principal: Principal = Depends(require_reviewer),
    conn: sa.Connection = Depends(get_connection),
) -> LevelCorrectionRecordList:
    sid = _scoped_station(station_id, principal, conn)
    # Records first, then curves: a table stored in between can only add a
    # "newer table stored" flag, never hide one.
    stored = PgLevelCorrectionStore(conn).fetch_for_station(sid)
    curves = DiagnosisReader(conn).curves(sid)
    return LevelCorrectionRecordList(
        station_id=str(sid), records=[to_record(r, curves) for r in stored]
    )


@router.get(
    "/stations/{station_id}/level-correction/records/{record_id}",
    response_model=LevelCorrectionRecord,
    responses=_COMMON,
)
def level_correction_record(
    station_id: str,
    record_id: str,
    principal: Principal = Depends(require_reviewer),
    conn: sa.Connection = Depends(get_connection),
) -> LevelCorrectionRecord:
    sid = _scoped_station(station_id, principal, conn)
    try:
        rid = LevelCorrectionId(UUID(record_id))
    except ValueError:
        raise HTTPException(
            status_code=400, detail=f"Invalid record_id: {record_id}"
        ) from None
    record = PgLevelCorrectionStore(conn).fetch(rid)
    if record is None or record.station_id != sid:
        raise HTTPException(status_code=404, detail="Record not found")
    return to_record(record, DiagnosisReader(conn).curves(sid))


def _requested_window(
    reader: DiagnosisReader,
    station_id: StationId,
    from_: datetime | None,
    to: datetime | None,
    now: datetime,
) -> tuple[UtcDatetime, UtcDatetime]:
    if from_ is None and to is None:
        return _overlap_window(reader, station_id)
    end = ensure_utc(_aware(to, "to") or now.astimezone(UTC))
    start = ensure_utc(
        _aware(from_, "from") or end - timedelta(days=DEFAULT_WINDOW_DAYS)
    )
    return start, end


@router.get(
    "/stations/{station_id}/level-correction/diagnosis",
    response_model=LevelCorrectionDiagnosis,
    responses=_COMMON
    | {
        422: {
            **_ERROR,
            "description": "Window invalid or too large, reading cap exceeded, "
            "or no overlap between the manual and automatic series.",
        },
        503: {
            **_ERROR,
            "description": "The overlap default could not be determined in time.",
        },
    },
)
def level_correction_diagnosis(
    station_id: str,
    from_: datetime | None = Query(None, alias="from"),
    to: datetime | None = Query(None),
    window: int = Query(int(DEFAULT_WINDOW.total_seconds() // 60)),
    principal: Principal = Depends(require_reviewer),
    conn: sa.Connection = Depends(get_connection),
    now: datetime = Depends(get_observation_clock),
) -> LevelCorrectionDiagnosis:
    sid = _scoped_station(station_id, principal, conn)
    # The token stamp from authentication keeps its row lock until this request
    # ends, so bound the analysis (and with it the lock) in time.
    conn.execute(sa.text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))
    reader = DiagnosisReader(conn)
    start, end = _requested_window(reader, sid, from_, to, now)
    try:
        return build_diagnosis(
            reader,
            sid,
            start=start,
            end=end,
            pairing_window_minutes=window,
            now=ensure_utc(now),
        )
    except DiagnosisLimitError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get(
    "/stations/{station_id}/level-correction/suggestion",
    response_model=LevelCorrectionSuggestion,
    responses=_COMMON
    | {
        422: {
            **_ERROR,
            "description": "Window invalid or too large, reading cap exceeded, "
            "or no overlap between the manual and automatic series.",
        },
        503: {
            **_ERROR,
            "description": "The overlap default could not be determined in time.",
        },
    },
)
def level_correction_suggestion(
    station_id: str,
    from_: datetime | None = Query(None, alias="from"),
    to: datetime | None = Query(None),
    principal: Principal = Depends(require_reviewer),
    conn: sa.Connection = Depends(get_connection),
    now: datetime = Depends(get_observation_clock),
) -> LevelCorrectionSuggestion:
    sid = _scoped_station(station_id, principal, conn)
    conn.execute(sa.text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))
    reader = DiagnosisReader(conn)
    start, end = _requested_window(reader, sid, from_, to, now)
    try:
        return build_suggestion(reader, sid, start=start, end=end, now=ensure_utc(now))
    except DiagnosisLimitError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
