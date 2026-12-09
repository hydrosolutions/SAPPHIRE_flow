# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
from __future__ import annotations

import struct
from typing import TYPE_CHECKING

import sqlalchemy as sa

from sapphire_flow.db.metadata import reference_daily_discharge as t
from sapphire_flow.db.metadata import (
    reference_discharge_deliveries as ledger,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date

    from sapphire_flow.adapters.dhm_files import DailyFlowValue
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId

_STATION_LOCK_NAMESPACE = 0x52454644
"""First half of a two-integer advisory key ("REFD"), distinct from the tenant
lock namespace, so an import never blocks live capture commits."""
_CHUNK = 5000


class PgReferenceDischargeStore:
    def __init__(self, conn: sa.Connection) -> None:
        self._conn = conn

    def lock_station(self, station_id: StationId) -> None:
        (key,) = struct.unpack(">i", station_id.bytes[:4])
        self._conn.execute(
            sa.select(sa.func.pg_advisory_xact_lock(_STATION_LOCK_NAMESPACE, key))
        )

    def fetch_delivery_digests(
        self, station_id: StationId, delivery_id: str
    ) -> set[str]:
        rows = self._conn.execute(
            sa.select(ledger.c.source_sha256).where(
                ledger.c.station_id == station_id, ledger.c.delivery_id == delivery_id
            )
        )
        return {digest for (digest,) in rows}

    def record_delivery(
        self,
        station_id: StationId,
        *,
        delivery_id: str,
        source_file: str,
        source_sha256: str,
        imported_by: str,
        imported_at: UtcDatetime,
        rows_inserted: int,
        rows_already_present: int,
    ) -> None:
        self._conn.execute(
            sa.insert(ledger).values(
                station_id=station_id,
                delivery_id=delivery_id,
                source_file=source_file,
                source_sha256=source_sha256,
                imported_by=imported_by,
                imported_at=imported_at,
                rows_inserted=rows_inserted,
                rows_already_present=rows_already_present,
            )
        )

    def fetch_values(
        self, station_id: StationId, start: date, end: date
    ) -> dict[date, tuple[float, str]]:
        rows = self._conn.execute(
            sa.select(t.c.day, t.c.discharge_m3s, t.c.delivery_id).where(
                t.c.station_id == station_id, t.c.day >= start, t.c.day <= end
            )
        )
        return {day: (float(value), d) for day, value, d in rows}

    def insert_values(
        self,
        station_id: StationId,
        values: Sequence[DailyFlowValue],
        *,
        delivery_id: str,
        source_file: str,
        source_sha256: str,
        imported_by: str,
        imported_at: UtcDatetime,
    ) -> None:
        rows = [
            {
                "station_id": station_id,
                "day": v.day,
                "discharge_m3s": v.discharge_m3s,
                "delivery_id": delivery_id,
                "source_file": source_file,
                "source_sha256": source_sha256,
                "imported_by": imported_by,
                "imported_at": imported_at,
            }
            for v in values
        ]
        for offset in range(0, len(rows), _CHUNK):
            self._conn.execute(sa.insert(t), rows[offset : offset + _CHUNK])
