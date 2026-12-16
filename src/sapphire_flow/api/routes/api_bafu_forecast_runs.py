# ruff: noqa: TC001, TC003 -- FastAPI resolves annotations at runtime.
"""Plan 808 — archived BAFU discharge forecast runs of one station: by issue
period, and the newest run as of N hours before a chosen time. REVIEW-gated,
read-only; gating order copied from `api_event_review.py`."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel

from sapphire_flow.api.deps import get_stores
from sapphire_flow.api.forecast_lab_schemas import NullableFiniteFloat, Rfc3339Utc
from sapphire_flow.api.publication_gate import PublicationGate, get_publication_gate
from sapphire_flow.api.routes.forecast_lab import get_bafu_forecast_archive_path
from sapphire_flow.api.security import (
    Principal,
    ensure_station_in_scope,
    require_reviewer,
)
from sapphire_flow.services.forecast_lab.bafu_archive import BafuArchiveRun
from sapphire_flow.services.forecast_lab.bafu_runs import (
    BafuRunQueryError,
    read_bafu_run_as_of,
    read_bafu_runs,
)
from sapphire_flow.services.forecast_lab.db_sources import is_eligible_station
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import StationId
from sapphire_flow.types.station import StationConfig

router = APIRouter(prefix="/api/v1/stations", tags=["bafu-forecast-runs"])

_ARCHIVE_NOT_MOUNTED = "archive_not_mounted"


class BafuArchivedRunPoint(BaseModel):
    valid_time: Rfc3339Utc
    minimum: NullableFiniteFloat
    p25: NullableFiniteFloat
    median: NullableFiniteFloat
    p75: NullableFiniteFloat
    maximum: NullableFiniteFloat


class BafuArchivedRun(BaseModel):
    issued_at: Rfc3339Utc
    unit: Literal["m3/s"]
    native_step_seconds: int
    horizon_start: Rfc3339Utc
    horizon_end: Rfc3339Utc
    quality_flags: list[str]
    points: list[BafuArchivedRunPoint]

    @classmethod
    def from_domain(cls, run: BafuArchiveRun) -> BafuArchivedRun:
        return cls(
            issued_at=run.issued_at,
            unit="m3/s",
            native_step_seconds=run.native_step_seconds,
            horizon_start=run.horizon_start,
            horizon_end=run.horizon_end,
            quality_flags=list(run.quality_flags),
            points=[
                BafuArchivedRunPoint(
                    valid_time=p.valid_time,
                    minimum=p.minimum,
                    p25=p.p25,
                    median=p.median,
                    p75=p.p75,
                    maximum=p.maximum,
                )
                for p in run.points
            ],
        )


class BafuArchivedRunGap(BaseModel):
    issued_at: Rfc3339Utc
    reason: str


class BafuArchivedRunsResponse(BaseModel):
    runs: list[BafuArchivedRun]
    unavailable: list[BafuArchivedRunGap]
    reason: Literal["archive_not_mounted"] | None


class BafuClosestRunResponse(BaseModel):
    target_issued_at: Rfc3339Utc
    selected_issued_at: Rfc3339Utc | None
    offset_seconds: int | None
    run: BafuArchivedRun | None
    reason: str | None


def _eligible_station(
    station_id: str,
    stores: dict[str, Any],
    principal: Principal,
    gate: PublicationGate,
) -> StationConfig:
    try:
        sid = StationId(UUID(station_id))
    except ValueError:
        raise HTTPException(400, "Malformed station_id") from None
    ensure_station_in_scope(principal, sid)
    station: StationConfig | None = stores["station_store"].fetch_station(sid)
    if (
        station is None
        or (not principal.is_admin and station.tenant_id != principal.tenant_id)
        or not is_eligible_station(station)
    ):
        raise HTTPException(404, "Station not found")
    if gate.active(station.tenant_id):
        raise HTTPException(
            403, "BAFU forecast runs are unavailable for publication-gated stations"
        )
    return station


@router.get(
    "/{station_id}/bafu-forecast-runs",
    response_model=BafuArchivedRunsResponse,
    description=(
        "Archived BAFU discharge forecast runs whose issue time lies in the "
        "closed period [start, end] (at most 7 days, at most 60 runs), oldest "
        "first. A run that fails the unit, identity or raw-evidence check, or "
        "does not parse, is listed in unavailable with its reason. Without a "
        "mounted archive: reason archive_not_mounted. Reviewer/admin only; "
        "all responses are no-store."
    ),
)
def list_bafu_forecast_runs(
    station_id: str,
    start: AwareDatetime = Query(description="Inclusive start of the issue time."),
    end: AwareDatetime = Query(description="Inclusive end of the issue time."),
    stores: dict[str, Any] = Depends(get_stores),
    archive: Path | None = Depends(get_bafu_forecast_archive_path),
    principal: Principal = Depends(require_reviewer),
    gate: PublicationGate = Depends(get_publication_gate),
) -> BafuArchivedRunsResponse:
    station = _eligible_station(station_id, stores, principal, gate)
    if archive is None:
        return BafuArchivedRunsResponse(
            runs=[], unavailable=[], reason=_ARCHIVE_NOT_MOUNTED
        )
    try:
        result = read_bafu_runs(
            archive, station.code, start=ensure_utc(start), end=ensure_utc(end)
        )
    except BafuRunQueryError as exc:
        raise HTTPException(422, str(exc)) from None
    except OverflowError:
        raise HTTPException(422, "start or end is out of range") from None
    return BafuArchivedRunsResponse(
        runs=[BafuArchivedRun.from_domain(run) for run in result.runs],
        unavailable=[
            BafuArchivedRunGap(issued_at=gap.issued_at, reason=gap.reason)
            for gap in result.unavailable
        ],
        reason=None,
    )


@router.get(
    "/{station_id}/bafu-forecast-runs/closest",
    response_model=BafuClosestRunResponse,
    description=(
        "The newest archived BAFU discharge run issued at most max_offset_hours "
        "before target = valid_at - hours_before, and never after it; "
        "offset_seconds is selected minus target. No fallback to another run "
        "when the selected run cannot be read. The run may end before valid_at. "
        "Absence is 200 with run null and a reason (archive_not_mounted, "
        "no_matching_run or the archive reader's reason). Reviewer/admin only; "
        "all responses are no-store."
    ),
)
def closest_bafu_forecast_run(
    station_id: str,
    valid_at: AwareDatetime = Query(),
    hours_before: int = Query(ge=0, le=120),
    max_offset_hours: int = Query(6, ge=1, le=24),
    stores: dict[str, Any] = Depends(get_stores),
    archive: Path | None = Depends(get_bafu_forecast_archive_path),
    principal: Principal = Depends(require_reviewer),
    gate: PublicationGate = Depends(get_publication_gate),
) -> BafuClosestRunResponse:
    station = _eligible_station(station_id, stores, principal, gate)
    max_offset = timedelta(hours=max_offset_hours)
    try:
        target = ensure_utc(valid_at - timedelta(hours=hours_before))
        _ = target - max_offset
    except OverflowError:
        raise HTTPException(422, "valid_at is out of range") from None
    if archive is None:
        return BafuClosestRunResponse(
            target_issued_at=target,
            selected_issued_at=None,
            offset_seconds=None,
            run=None,
            reason=_ARCHIVE_NOT_MOUNTED,
        )
    pick = read_bafu_run_as_of(
        archive,
        station.code,
        target=target,
        max_offset=max_offset,
    )
    selected = pick.selected_issued_at
    offset = None if selected is None else int((selected - target).total_seconds())
    if isinstance(pick.result, BafuArchiveRun):
        return BafuClosestRunResponse(
            target_issued_at=target,
            selected_issued_at=selected,
            offset_seconds=offset,
            run=BafuArchivedRun.from_domain(pick.result),
            reason=None,
        )
    return BafuClosestRunResponse(
        target_issued_at=target,
        selected_issued_at=selected,
        offset_seconds=offset,
        run=None,
        reason=pick.result.reason,
    )
