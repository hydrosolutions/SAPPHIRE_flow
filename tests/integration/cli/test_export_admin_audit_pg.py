from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

from sapphire_flow.cli.export_admin_audit import export_rows
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.types.auth import AuditEntry
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AuditEventType

if TYPE_CHECKING:
    import sqlalchemy as sa

_T0 = ensure_utc(datetime(2026, 1, 1, 12, tzinfo=UTC))


def _append(
    conn: sa.Connection,
    event: AuditEventType,
    *,
    at: datetime,
    detail: dict[str, str],
    actor=None,  # noqa: ANN001
    target: str | None = None,
) -> None:
    PgAuditLogStore(conn).append_entry(
        AuditEntry.user(
            actor_id=actor or uuid4(),
            event_type=event,
            target_type="x",
            target_id=target or str(uuid4()),
            detail=detail,
            ip_address=None,
            created_at=ensure_utc(at),
        )
    )


class TestExportRows:
    def test_exports_only_replay_relevant_rows(
        self, db_connection: sa.Connection
    ) -> None:
        conn = db_connection
        _append(conn, AuditEventType.HUMAN_GRANT_CHANGED, at=_T0, detail={"a": "1"})
        _append(conn, AuditEventType.USER_DEACTIVATED, at=_T0, detail={})
        _append(
            conn,
            AuditEventType.FORECAST_PUBLICATION_DECIDED,
            at=_T0,
            detail={"action": "withdraw"},
        )
        _append(
            conn,
            AuditEventType.FORECAST_PUBLICATION_DECIDED,
            at=_T0,
            detail={"action": "publish"},
        )
        _append(conn, AuditEventType.USER_CREATED, at=_T0, detail={})
        rows = [r for r in export_rows(conn) if r["created_at"] >= _T0.isoformat()]
        kinds = sorted(r["event_type"] for r in rows)
        assert kinds.count("forecast_publication_decided") >= 1
        assert all(
            r["detail"].get("action") == "withdraw"
            for r in rows
            if r["event_type"] == "forecast_publication_decided"
        )
        assert "user_created" not in kinds
        assert "human_grant_changed" in kinds
        assert "user_deactivated" in kinds

    def test_ended_change_is_paired_with_its_added_half(
        self, db_connection: sa.Connection
    ) -> None:
        conn = db_connection
        actor, station = uuid4(), str(uuid4())
        at = _T0 + timedelta(hours=5)
        old, new = str(uuid4()), str(uuid4())
        _append(
            conn,
            AuditEventType.LEVEL_CORRECTION_ENDED,
            at=at,
            actor=actor,
            target=old,
            detail={"station_id": station, "reason": "changed: fix"},
        )
        _append(
            conn,
            AuditEventType.LEVEL_CORRECTION_ADDED,
            at=at,
            actor=actor,
            target=new,
            detail={"station_id": station},
        )
        ended = [r for r in export_rows(conn) if r["target_id"] == old]
        assert len(ended) == 1
        assert ended[0]["paired_added"]["target_id"] == new

    def test_plain_end_has_no_pair(self, db_connection: sa.Connection) -> None:
        conn = db_connection
        target = str(uuid4())
        _append(
            conn,
            AuditEventType.LEVEL_CORRECTION_ENDED,
            at=_T0 + timedelta(hours=9),
            target=target,
            detail={"station_id": str(uuid4()), "reason": "wrong"},
        )
        ended = [r for r in export_rows(conn) if r["target_id"] == target]
        assert ended[0]["paired_added"] is None
