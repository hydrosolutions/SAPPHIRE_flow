# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
from __future__ import annotations

import struct
from typing import TYPE_CHECKING

import sqlalchemy as sa

from sapphire_flow.db.metadata import manual_stage_readings as t
from sapphire_flow.store._helpers import utc_from_row

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from sapphire_flow.adapters.dhm_files import StaffGaugeReading
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.manual_stage import StageReference

_STATION_LOCK_NAMESPACE = 0x4D535447
"""First half of a two-integer advisory key ("MSTG"), distinct from the tenant
lock namespace, so an import never blocks live capture commits."""
_CHUNK = 5000


class PgManualStageStore:
    def __init__(self, conn: sa.Connection) -> None:
        self._conn = conn

    def lock_station(self, station_id: StationId) -> None:
        (key,) = struct.unpack(">i", station_id.bytes[:4])
        self._conn.execute(
            sa.select(sa.func.pg_advisory_xact_lock(_STATION_LOCK_NAMESPACE, key))
        )

    def fetch_delivery_values(
        self, station_id: StationId, delivery_id: str
    ) -> dict[UtcDatetime, float]:
        rows = self._conn.execute(
            sa.select(t.c.timestamp, t.c.stage_m).where(
                t.c.station_id == station_id, t.c.delivery_id == delivery_id
            )
        )
        return {utc_from_row(ts): float(value) for ts, value in rows}

    def fetch_delivery_stage_references(
        self, station_id: StationId, delivery_id: str
    ) -> set[str]:
        rows = self._conn.execute(
            sa.select(t.c.stage_reference)
            .where(t.c.station_id == station_id, t.c.delivery_id == delivery_id)
            .distinct()
        )
        return {reference for (reference,) in rows}

    def fetch_current_values(
        self, station_id: StationId, start: UtcDatetime, end: UtcDatetime
    ) -> dict[UtcDatetime, tuple[float, str]]:
        rows = self._conn.execute(
            sa.select(t.c.timestamp, t.c.stage_m, t.c.delivery_id).where(
                t.c.station_id == station_id,
                t.c.superseded_at.is_(None),
                t.c.timestamp >= start,
                t.c.timestamp <= end,
            )
        )
        return {utc_from_row(ts): (float(v), d) for ts, v, d in rows}

    def insert_readings(
        self,
        station_id: StationId,
        readings: Sequence[StaffGaugeReading],
        *,
        delivery_id: str,
        source_file: str,
        stage_reference: StageReference,
        imported_by: str,
        imported_at: UtcDatetime,
        history_only: Mapping[UtcDatetime, str],
    ) -> None:
        rows = [
            {
                "station_id": station_id,
                "timestamp": r.timestamp,
                "stage_m": r.stage_m,
                "delivery_id": delivery_id,
                "source_file": source_file,
                "stage_reference": stage_reference,
                "imported_by": imported_by,
                "imported_at": imported_at,
                "superseded_at": imported_at if r.timestamp in history_only else None,
                "superseded_by_delivery_id": history_only.get(r.timestamp),
            }
            for r in readings
        ]
        for offset in range(0, len(rows), _CHUNK):
            self._conn.execute(sa.insert(t), rows[offset : offset + _CHUNK])

    def supersede_current(
        self,
        station_id: StationId,
        timestamps: Sequence[UtcDatetime],
        *,
        superseded_by_delivery_id: str,
        superseded_at: UtcDatetime,
    ) -> int:
        updated = 0
        for offset in range(0, len(timestamps), _CHUNK):
            result = self._conn.execute(
                sa.update(t)
                .where(
                    t.c.station_id == station_id,
                    t.c.superseded_at.is_(None),
                    t.c.timestamp.in_(timestamps[offset : offset + _CHUNK]),
                )
                .values(
                    superseded_at=superseded_at,
                    superseded_by_delivery_id=superseded_by_delivery_id,
                )
            )
            updated += result.rowcount
        return updated
