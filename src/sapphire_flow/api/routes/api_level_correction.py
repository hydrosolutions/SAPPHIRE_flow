"""Read-only level-correction diagnosis (Plan 545 M3), reviewer and admin tokens."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query

from sapphire_flow.api.deps import get_connection, get_observation_clock
from sapphire_flow.api.level_correction_diagnosis import (
    DEFAULT_WINDOW_DAYS,
    DiagnosisReader,
    LevelCorrectionDiagnosis,
    build_diagnosis,
)
from sapphire_flow.api.security import (
    Principal,
    ensure_station_in_scope,
    require_reviewer,
)
from sapphire_flow.services.level_correction_diagnosis import (
    DEFAULT_WINDOW,
    DiagnosisLimitError,
)
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import StationId

router = APIRouter(prefix="/api/v1", tags=["api-level-correction"])


def _aware(value: datetime | None, label: str) -> datetime | None:
    if value is not None and value.tzinfo is None:
        raise HTTPException(
            status_code=422, detail=f"`{label}` needs a timezone offset"
        )
    return value


@router.get(
    "/stations/{station_id}/level-correction/diagnosis",
    response_model=LevelCorrectionDiagnosis,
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
    # The token stamp from authentication keeps its row lock until this request
    # ends, so bound the analysis (and with it the lock) in time.
    conn.execute(sa.text("SET LOCAL statement_timeout = '20s'"))
    end = ensure_utc(_aware(to, "to") or now.astimezone(UTC))
    start = ensure_utc(
        _aware(from_, "from") or end - timedelta(days=DEFAULT_WINDOW_DAYS)
    )
    try:
        return build_diagnosis(
            DiagnosisReader(conn),
            sid,
            start=start,
            end=end,
            pairing_window_minutes=window,
            now=ensure_utc(now),
        )
    except DiagnosisLimitError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
