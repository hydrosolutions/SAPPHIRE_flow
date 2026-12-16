"""Hourly off-host export of the audit rows an offline replay needs (plan
2026-12-16-administrator-permission, A3). Writes one JSON object per line to
stdout; the host wrapper ``scripts/export-admin-audit.sh`` ships the file off the
host. The export is the full history each run, so no cursor state exists."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from sapphire_flow.db.metadata import audit_log
from sapphire_flow.types.enums import AuditEventType

if TYPE_CHECKING:
    from collections.abc import Iterator

_ALWAYS = (
    AuditEventType.HUMAN_GRANT_CHANGED,
    AuditEventType.USER_DEACTIVATED,
    AuditEventType.LEVEL_CORRECTION_ENDED,
)


def _row(row: sa.Row[Any]) -> dict[str, Any]:
    return {
        "event_type": row.event_type,
        "created_at": row.created_at.isoformat(),
        "actor_id": str(row.actor_id) if row.actor_id else None,
        "actor_type": row.actor_type,
        "target_type": row.target_type,
        "target_id": row.target_id,
        "detail": row.detail,
    }


def _station(row: sa.Row[Any]) -> object:
    detail: dict[str, Any] = row.detail or {}
    return detail.get("station_id")


def export_rows(conn: sa.Connection) -> Iterator[dict[str, Any]]:
    """Grant changes, disables, ended corrections and withdrawals, oldest first.
    The ENDED half of a correction change carries its ADDED half in
    ``paired_added`` (same actor, same instant, same station)."""
    withdrawn = sa.and_(
        audit_log.c.event_type == AuditEventType.FORECAST_PUBLICATION_DECIDED.value,
        audit_log.c.detail["action"].astext == "withdraw",
    )
    rows = conn.execute(
        sa.select(audit_log)
        .where(
            sa.or_(audit_log.c.event_type.in_([e.value for e in _ALWAYS]), withdrawn)
        )
        .order_by(audit_log.c.created_at, audit_log.c.id)
    ).all()
    ended_at = {
        r.created_at
        for r in rows
        if r.event_type == AuditEventType.LEVEL_CORRECTION_ENDED.value
    }
    added = conn.execute(
        sa.select(audit_log).where(
            audit_log.c.event_type == AuditEventType.LEVEL_CORRECTION_ADDED.value,
            audit_log.c.created_at.in_(ended_at),
        )
    ).all()
    for r in rows:
        out = _row(r)
        if r.event_type == AuditEventType.LEVEL_CORRECTION_ENDED.value:
            out["paired_added"] = next(
                (
                    _row(a)
                    for a in added
                    if a.created_at == r.created_at
                    and a.actor_id == r.actor_id
                    and _station(a) == _station(r)
                    and a.target_id != r.target_id
                ),
                None,
            )
        yield out


def _backup_engine() -> sa.Engine:
    """The read-everything backup login (``sapphire_backup``): the API and worker
    roles are INSERT-only on ``audit_log``. Runs in the backup worker container,
    which already holds that credential; no URL string carries the password."""
    password = Path(os.environ["SAPPHIRE_BACKUP_DB_PASSWORD_FILE"]).read_text()
    return sa.create_engine(
        sa.URL.create(
            "postgresql+psycopg",
            username=os.environ["SAPPHIRE_BACKUP_PGUSER"],
            password=password.rstrip("\n"),
            host=os.environ["SAPPHIRE_BACKUP_PGHOST"],
            port=int(os.environ["SAPPHIRE_BACKUP_PGPORT"]),
            database=os.environ["SAPPHIRE_BACKUP_PGDATABASE"],
        )
    )


def main() -> None:
    engine = _backup_engine()
    try:
        with engine.connect() as conn:
            for out in export_rows(conn):
                sys.stdout.write(json.dumps(out, sort_keys=True) + "\n")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
