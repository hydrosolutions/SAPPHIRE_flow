from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from sapphire_flow.api.deps import get_connection
from sapphire_flow.db.metadata import metadata as _app_metadata
from sapphire_flow.store.bafu_unit_read_filter import trusted_unit_predicate
from sapphire_flow.types.enums import ForecastDataUse

router = APIRouter(tags=["tables"])

# Protected inputs/proofs/lineage never belong to the generic admin browser.
# Exclude them before COUNT and before either by-name read, not by granting access.
_PROTECTED_INPUT_TABLES = frozenset(
    {
        "measurement_feed_evidence",
        "rating_reference_proofs",
        "provisional_discharges",
        "provisional_discharge_permissions",
        "forecast_input_stations",
        "operational_weather_cache",
        "rating_delivery_files",
        "rating_delivery_curves",
        "rating_derived_discharge",
        "rating_selections",
        "native_measurement_captures",
        "native_capture_batches",
        "native_capture_sightings",
        "provisional_evaluation_grants",
        "provisional_evaluation_active_grants",
        "bafu_unit_batch_admissions",
        "bafu_unit_batch_receipts",
        "bafu_unit_events",
        "bafu_unit_read_holds",
        "bafu_unit_hold_releases",
        "bafu_unit_write_scopes",
        "bafu_unit_event_reconciliation",
        "bafu_unit_receipt_reconciliation",
        "bafu_unit_observation_read_state",
        "manual_stage_readings",
        "level_corrections",
        "reference_daily_discharge",
        "reference_discharge_deliveries",
    }
)
SAPPHIRE_TABLES: frozenset[str] = (
    frozenset(t.name for t in _app_metadata.tables.values()) - _PROTECTED_INPUT_TABLES
)

PAGE_SIZE = 50


def ordinary_forecast_rows(table: sa.Table) -> sa.ColumnElement[bool]:
    if table.name == "observations":
        return trusted_unit_predicate(table)
    if table.name == "rating_curves":
        return table.c.dated_only.is_(False)
    if table.name in {"forecasts", "rejected_forecasts"}:
        return table.c.data_use == ForecastDataUse.STANDARD.value
    if table.name == "hindcast_forecasts":
        return table.c.input_purpose == "ordinary"
    if table.name == "hindcast_values":
        hindcasts = _app_metadata.tables["hindcast_forecasts"].alias(
            "ordinary_hindcast"
        )
        return sa.exists(
            sa.select(hindcasts.c.id).where(
                hindcasts.c.id == table.c.hindcast_forecast_id,
                hindcasts.c.input_purpose == "ordinary",
            )
        )
    headers = _app_metadata.tables["forecasts"].alias("ordinary_forecast")
    if table.name in {
        "forecast_values",
        "forecast_evidence",
        "forecast_weather_summaries",
        "forecast_preservation_attestations",
        "protected_backup_forecast_proofs",
    }:
        return sa.exists(
            sa.select(headers.c.id).where(
                headers.c.id == table.c.forecast_id,
                headers.c.data_use == ForecastDataUse.STANDARD.value,
            )
        )
    if table.name == "forecast_evidence_blobs":
        evidence = _app_metadata.tables["forecast_evidence"].alias("ordinary_evidence")

        def standard_references(column: sa.ColumnElement[Any]) -> sa.Select[Any]:
            return (
                sa.select(column)
                .select_from(evidence)
                .join(headers, headers.c.id == evidence.c.forecast_id)
                .where(headers.c.data_use == ForecastDataUse.STANDARD.value)
                .where(column.is_not(None))
            )

        return sa.or_(
            table.c.sha256.in_(standard_references(evidence.c.snapshot_sha256)),
            table.c.sha256.in_(standard_references(evidence.c.artifact_sha256)),
        )
    return sa.true()


def visible_columns(table: sa.Table) -> list[sa.Column[Any]]:
    return [
        column
        for column in table.columns
        if not (
            table.name in {"forecasts", "rejected_forecasts"}
            and column.name == "input_lineage"
        )
        and not (table.name == "rating_curves" and column.name == "dated_only")
    ]


# Reflected metadata — populated on first request per engine
_reflected: sa.MetaData | None = None


def get_reflected(conn: sa.Connection) -> sa.MetaData:
    """Lazily reflect the live database schema; cached after first call."""
    global _reflected  # noqa: PLW0603
    if _reflected is None:
        # Side-effect import: registers the PostGIS geometry type with
        # SQLAlchemy so MetaData.reflect() can map geometry columns.
        import geoalchemy2  # noqa: F401  # pyright: ignore[reportUnusedImport]  # 2026-06-01: re-review 2026-12-01

        _reflected = sa.MetaData()
        _reflected.reflect(bind=conn)
    return _reflected


def _format_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        s = json.dumps(value, default=str)
        return s[:120] + "..." if len(s) > 120 else s
    if isinstance(value, list):
        s = json.dumps(value, default=str)
        return s[:120] + "..." if len(s) > 120 else s
    return str(value)


def _build_select(table: sa.Table) -> list[sa.ColumnElement[Any]]:
    cols: list[sa.ColumnElement[Any]] = []
    for col in visible_columns(table):
        type_str = str(col.type).upper()
        if "GEOMETRY" in type_str or "GEOGRAPHY" in type_str:
            cols.append(sa.func.ST_AsText(col).label(col.name))
        elif isinstance(col.type, sa.LargeBinary):
            cols.append(sa.func.length(col).label(col.name))
        else:
            cols.append(col)
    return cols


@router.get("/tables/", response_class=HTMLResponse)
def table_list(
    request: Request, conn: sa.Connection = Depends(get_connection)
) -> HTMLResponse:
    from sapphire_flow.api import templates

    reflected = get_reflected(conn)
    tables_info: list[dict[str, object]] = []
    for name in sorted(reflected.tables.keys()):
        if name not in SAPPHIRE_TABLES:
            continue
        table = reflected.tables[name]
        count = conn.execute(
            sa.select(sa.func.count())
            .select_from(table)
            .where(ordinary_forecast_rows(table))
        ).scalar_one()
        tables_info.append(
            {
                "name": name,
                "columns": len(visible_columns(table)),
                "rows": count,
            }
        )

    return templates.TemplateResponse(
        request,
        "tables/list.html",
        {"tables": tables_info, "active_nav": "tables"},
    )


@router.get("/tables/{table_name}/", response_class=HTMLResponse)
def table_detail(
    request: Request,
    table_name: str,
    page: int = Query(0, ge=0),
    conn: sa.Connection = Depends(get_connection),
) -> HTMLResponse:
    from sapphire_flow.api import templates

    reflected = get_reflected(conn)
    if table_name not in SAPPHIRE_TABLES or table_name not in reflected.tables:
        raise HTTPException(status_code=404, detail=f"Table '{table_name}' not found")

    table = reflected.tables[table_name]
    total = conn.execute(
        sa.select(sa.func.count())
        .select_from(table)
        .where(ordinary_forecast_rows(table))
    ).scalar_one()

    cols = _build_select(table)
    offset = page * PAGE_SIZE
    rows_raw = (
        conn.execute(
            sa.select(*cols)
            .where(ordinary_forecast_rows(table))
            .limit(PAGE_SIZE)
            .offset(offset)
        )
        .mappings()
        .all()
    )

    column_names = [c.name for c in visible_columns(table)]
    rows = [[_format_cell(row[c]) for c in column_names] for row in rows_raw]

    return templates.TemplateResponse(
        request,
        "tables/detail.html",
        {
            "table_name": table_name,
            "columns": column_names,
            "rows": rows,
            "total_rows": total,
            "page": page,
            "offset": offset,
            "row_count": len(rows),
            "has_next": offset + PAGE_SIZE < total,
            "active_nav": "tables",
        },
    )


@router.get("/tables/{table_name}/rows", response_class=HTMLResponse)
def table_rows_partial(
    request: Request,
    table_name: str,
    page: int = Query(0, ge=0),
    conn: sa.Connection = Depends(get_connection),
) -> HTMLResponse:
    from sapphire_flow.api import templates

    reflected = get_reflected(conn)
    if table_name not in SAPPHIRE_TABLES or table_name not in reflected.tables:
        raise HTTPException(status_code=404, detail=f"Table '{table_name}' not found")

    table = reflected.tables[table_name]
    total = conn.execute(
        sa.select(sa.func.count())
        .select_from(table)
        .where(ordinary_forecast_rows(table))
    ).scalar_one()

    cols = _build_select(table)
    offset = page * PAGE_SIZE
    rows_raw = (
        conn.execute(
            sa.select(*cols)
            .where(ordinary_forecast_rows(table))
            .limit(PAGE_SIZE)
            .offset(offset)
        )
        .mappings()
        .all()
    )

    column_names = [c.name for c in visible_columns(table)]
    rows = [[_format_cell(row[c]) for c in column_names] for row in rows_raw]

    return templates.TemplateResponse(
        request,
        "tables/_rows.html",
        {
            "table_name": table_name,
            "columns": column_names,
            "rows": rows,
            "total_rows": total,
            "page": page,
            "offset": offset,
            "row_count": len(rows),
            "has_next": offset + PAGE_SIZE < total,
        },
    )
