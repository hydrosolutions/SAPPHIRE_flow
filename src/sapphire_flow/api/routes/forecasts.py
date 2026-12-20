from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from sapphire_flow.api.deps import get_connection, get_evaluation_clock
from sapphire_flow.api.forecast_level import (
    ForecastLevelReader,
    LevelForecastResponse,
    get_forecast_level_reader,
)
from sapphire_flow.api.forecast_peak_comparison import (
    ForecastPeakReader,
    PeakWaterLevelComparisonResponse,
)
from sapphire_flow.api.model_visibility import model_tier_for_model_id
from sapphire_flow.api.routes.tables import PAGE_SIZE, get_reflected, visible_columns
from sapphire_flow.api.weather_evidence import read_weather_summary
from sapphire_flow.store.forecast_period_codec import parse_forecast_period
from sapphire_flow.store.forecast_store import PgForecastStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import ForecastDataUse, LevelForecastMode
from sapphire_flow.types.forecast_lineage import ForecastInputLineage
from sapphire_flow.types.ids import ForecastId, ModelId, StationId

router = APIRouter(tags=["forecasts"])


@router.get("/forecasts/", response_class=HTMLResponse)
def forecast_list(
    request: Request,
    station_id: str | None = Query(None),
    page: int = Query(0, ge=0),
    data_use: Literal["standard", "provisional_rating"] = Query("standard"),
    conn: sa.Connection = Depends(get_connection),
) -> HTMLResponse:
    from sapphire_flow.api import templates

    reflected = get_reflected(conn)
    forecasts = reflected.tables.get("forecasts")

    rows: list[dict[str, Any]] = []
    total = 0
    has_forecasts = forecasts is not None

    if has_forecasts:
        q = (
            sa.select(*visible_columns(forecasts))
            .where(forecasts.c.data_use == data_use)
            .order_by(forecasts.c.issued_at.desc())
        )
        count_q = (
            sa.select(sa.func.count())
            .select_from(forecasts)
            .where(forecasts.c.data_use == data_use)
        )

        if station_id:
            q = q.where(forecasts.c.station_id == station_id)
            count_q = count_q.where(forecasts.c.station_id == station_id)

        total = conn.execute(count_q).scalar_one()
        offset = page * PAGE_SIZE
        raw = conn.execute(q.limit(PAGE_SIZE).offset(offset)).mappings().all()
        rows = [dict(r) for r in raw]
        for row in rows:
            row["model_tier"] = model_tier_for_model_id(row.get("model_id")).value

    # Also get hindcast counts
    hindcasts = reflected.tables.get("hindcast_forecasts")
    hindcast_count = 0
    if hindcasts is not None:
        hindcast_count = conn.execute(
            sa.select(sa.func.count())
            .select_from(hindcasts)
            .where(hindcasts.c.input_purpose == "ordinary")
        ).scalar_one()

    return templates.TemplateResponse(
        request,
        "forecasts/list.html",
        {
            "forecasts": rows,
            "total": total,
            "page": page,
            "has_next": (page + 1) * PAGE_SIZE < total,
            "station_id": station_id or "",
            "hindcast_count": hindcast_count,
            "has_forecasts": has_forecasts,
            "active_nav": "forecasts",
            "data_use": data_use,
        },
    )


@router.get("/forecasts/{forecast_id}/", response_class=HTMLResponse)
def forecast_detail(
    request: Request,
    forecast_id: str,
    data_use: Literal["standard", "provisional_rating"] = Query("standard"),
    conn: sa.Connection = Depends(get_connection),
    level_reader: ForecastLevelReader = Depends(get_forecast_level_reader),
    as_of: datetime = Depends(get_evaluation_clock),
) -> HTMLResponse:
    from sapphire_flow.api import templates

    reflected = get_reflected(conn)
    forecasts = reflected.tables.get("forecasts")
    if forecasts is None:
        raise HTTPException(status_code=404, detail="Not found")

    row = (
        conn.execute(
            sa.select(*visible_columns(forecasts)).where(
                forecasts.c.id == forecast_id,
                forecasts.c.data_use == data_use,
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Forecast not found")

    forecast = dict(row)
    forecast["model_tier"] = model_tier_for_model_id(forecast.get("model_id")).value
    forecast.update(_response_summary(conn, forecast, data_use))

    # Get forecast values
    fv = reflected.tables.get("forecast_values")
    values: list[dict[str, Any]] = []
    if fv is not None:
        raw = (
            conn.execute(
                sa.select(fv)
                .where(fv.c.forecast_id == forecast_id)
                .order_by(fv.c.lead_time_hours, fv.c.member_id)
            )
            .mappings()
            .all()
        )
        values = [dict(r) for r in raw]

    level = level_block(conn, level_reader, forecast_id, data_use)
    return templates.TemplateResponse(
        request,
        "forecasts/detail.html",
        {
            "forecast": forecast,
            "values": values,
            "level": level,
            "peaks": peak_block(
                conn, level_reader, level, forecast_id, data_use, as_of
            ),
            "active_nav": "forecasts",
            "data_use": data_use,
        },
    )


def level_block(
    conn: sa.Connection,
    reader: ForecastLevelReader,
    forecast_id: str,
    data_use: Literal["standard", "provisional_rating"],
) -> LevelForecastResponse | None:
    """The same read-time block the API serves; None (no extra query) when off."""
    if reader.mode is not LevelForecastMode.ON:
        return None
    store = PgForecastStore(conn, data_use=ForecastDataUse(data_use))
    forecast = store.fetch_forecast(ForecastId(UUID(forecast_id)))
    return None if forecast is None else reader.read(forecast)


def peak_block(
    conn: sa.Connection,
    reader: ForecastLevelReader,
    level: LevelForecastResponse | None,
    forecast_id: str,
    data_use: Literal["standard", "provisional_rating"],
    as_of: datetime,
) -> PeakWaterLevelComparisonResponse | None:
    """The old config-table peak comparison, shown beside the level block only."""
    if level is None:
        return None
    store = PgForecastStore(conn, data_use=ForecastDataUse(data_use))
    forecast = store.fetch_forecast(ForecastId(UUID(forecast_id)))
    if forecast is None:
        return None
    return ForecastPeakReader(
        stores=reader.stores, bindings=reader.bindings, as_of=ensure_utc(as_of)
    ).read(forecast)


@router.get("/api/v1/forecasts/{forecast_id}/data.json")
def forecast_data_json(
    forecast_id: str,
    data_use: Literal["standard", "provisional_rating"] = Query("standard"),
    conn: sa.Connection = Depends(get_connection),
) -> JSONResponse:
    reflected = get_reflected(conn)
    forecasts = reflected.tables.get("forecasts")
    fv = reflected.tables.get("forecast_values")
    if forecasts is None or fv is None:
        return JSONResponse({"lead_times": [], "members": {}})

    # Get forecast metadata
    forecast = (
        conn.execute(
            sa.select(*visible_columns(forecasts)).where(
                forecasts.c.id == forecast_id,
                forecasts.c.data_use == data_use,
            )
        )
        .mappings()
        .one_or_none()
    )
    if forecast is None:
        return JSONResponse({"lead_times": [], "members": {}})

    rows = (
        conn.execute(
            sa.select(fv)
            .where(fv.c.forecast_id == forecast_id)
            .order_by(fv.c.lead_time_hours, fv.c.member_id)
        )
        .mappings()
        .all()
    )

    representation = forecast.get("representation", "members")

    units = forecast.get("units")
    issued_at = forecast["issued_at"].isoformat()
    model_tier = model_tier_for_model_id(forecast.get("model_id")).value

    if representation == "quantiles":
        # Group by quantile
        quantiles: dict[str, dict[str, list[Any]]] = {}
        for r in rows:
            q = str(r.get("quantile", r.get("member_id", "?")))
            if q not in quantiles:
                quantiles[q] = {"lead_times": [], "valid_times": [], "values": []}
            quantiles[q]["lead_times"].append(r["lead_time_hours"])
            quantiles[q]["valid_times"].append(r["valid_time"].isoformat())
            quantiles[q]["values"].append(r["value"])
        return JSONResponse(
            {
                **_response_summary(conn, forecast, data_use),
                "representation": "quantiles",
                "quantiles": quantiles,
                "units": units,
                "issued_at": issued_at,
                "model_tier": model_tier,
            }
        )
    else:
        # Group by member
        members: dict[str, dict[str, list[Any]]] = {}
        for r in rows:
            m = str(r.get("member_id", "?"))
            if m not in members:
                members[m] = {"lead_times": [], "valid_times": [], "values": []}
            members[m]["lead_times"].append(r["lead_time_hours"])
            members[m]["valid_times"].append(r["valid_time"].isoformat())
            members[m]["values"].append(r["value"])
        return JSONResponse(
            {
                **_response_summary(conn, forecast, data_use),
                "representation": "members",
                "members": members,
                "units": units,
                "issued_at": issued_at,
                "model_tier": model_tier,
            }
        )


def _response_summary(
    conn: sa.Connection,
    forecast: Mapping[str, Any] | sa.RowMapping,
    data_use: Literal["standard", "provisional_rating"],
) -> dict[str, object]:
    rating = _rating_summary(conn, str(forecast["id"]), data_use)
    purpose = ForecastDataUse(data_use)
    weather = read_weather_summary(
        version=forecast.get("weather_evidence_version"),
        forecast_id=ForecastId(UUID(str(forecast["id"]))),
        station_id=StationId(UUID(str(forecast["station_id"]))),
        model_id=ModelId(str(forecast["model_id"])),
        issue_time=ensure_utc(forecast["issued_at"]),
        data_use=purpose,
        store=PgForecastStore(conn, data_use=purpose),
    )
    period = parse_forecast_period(forecast.get("period_definition"))
    return {
        **rating,
        "period_definition": period.content if period is not None else None,
        "weather_use": weather.model_dump(mode="json") if weather is not None else None,
        "input_quality": forecast.get("input_quality"),
        "input_quality_flags": forecast.get("input_quality_flags"),
    }


def _rating_summary(
    conn: sa.Connection, forecast_id: str, data_use: str
) -> dict[str, object]:
    if data_use != "provisional_rating":
        return {}
    content = conn.execute(
        sa.select(sa.func.native_rating_lineage(sa.cast(forecast_id, sa.Uuid), False))
    ).scalar_one_or_none()
    if content is None:
        raise HTTPException(503, "Provisional rating evidence is unavailable")
    try:
        lineage = ForecastInputLineage.from_content(content).rating_input
    except (ValueError, TypeError, KeyError):
        raise HTTPException(503, "Provisional rating evidence is unavailable") from None
    if lineage is None:
        raise HTTPException(503, "Provisional rating evidence is unavailable")
    return {
        "data_use": "provisional_rating",
        "badge": "PROVISIONAL",
        "warnings": sorted(
            {warning for day in lineage.days for warning in day.warnings}
        ),
        "rating_input": json.loads(content)["rating_input"],
    }
