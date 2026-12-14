# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false
from __future__ import annotations

import struct
from typing import TYPE_CHECKING

import sqlalchemy as sa

from sapphire_flow.db.metadata import gauge_locations, gauge_zero_points
from sapphire_flow.types.gauge_link import GaugeLink, GaugeZeroPoint

if TYPE_CHECKING:
    from uuid import UUID

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId, TenantId


# First half of the two-integer advisory key ("GZPT").
LOCK_NAMESPACE = 0x475A5054


class PgGaugeLinkStore:
    """Read-only: the runtime logins hold SELECT on both tables and nothing else."""

    def __init__(self, conn: sa.Connection) -> None:
        self._conn = conn

    def fetch_for_station(self, station_id: StationId) -> GaugeLink | None:
        loc = gauge_locations
        zp = gauge_zero_points
        location_id = self._conn.scalar(
            sa.select(loc.c.id).where(loc.c.station_id == station_id)
        )
        if location_id is None:
            return None
        points = {
            row.gauge_kind: GaugeZeroPoint(
                gauge_kind=row.gauge_kind,
                zero_point_masl=row.zero_point_masl,
                datum_status=row.datum_status,
                feed_offset_m=row.feed_offset_m,
            )
            for row in self._conn.execute(
                sa.select(zp).where(zp.c.location_id == location_id)
            )
        }
        return GaugeLink(
            location_id=location_id,
            automatic=points.get("automatic"),
            manual=points.get("manual"),
        )


class PgGaugeLinkWriter:
    """Operator-only writes (migration 0111 guards: tenant, immutable kind and
    location). INSERT and UPDATE only; nothing is deleted."""

    def __init__(self, conn: sa.Connection) -> None:
        self._conn = conn

    def lock_station(self, station_id: StationId) -> None:
        (key,) = struct.unpack(">i", station_id.bytes[:4])
        self._conn.execute(
            sa.select(sa.func.pg_advisory_xact_lock(LOCK_NAMESPACE, key))
        )

    def create_location(self, *, tenant_id: TenantId, station_id: StationId) -> UUID:
        loc = gauge_locations
        return self._conn.execute(
            sa.insert(loc)
            .values(tenant_id=tenant_id, station_id=station_id)
            .returning(loc.c.id)
        ).scalar_one()

    def insert_zero_point(
        self,
        location_id: UUID,
        point: GaugeZeroPoint,
        *,
        note: str | None,
        updated_by: str,
        updated_at: UtcDatetime,
    ) -> None:
        self._conn.execute(
            sa.insert(gauge_zero_points).values(
                location_id=location_id,
                gauge_kind=point.gauge_kind,
                zero_point_masl=point.zero_point_masl,
                datum_status=point.datum_status,
                feed_offset_m=point.feed_offset_m,
                note=note,
                updated_by=updated_by,
                updated_at=updated_at,
            )
        )

    def update_zero_point(
        self,
        location_id: UUID,
        point: GaugeZeroPoint,
        *,
        note: str | None,
        updated_by: str,
        updated_at: UtcDatetime,
    ) -> None:
        zp = gauge_zero_points
        values: dict[str, object] = {
            "zero_point_masl": point.zero_point_masl,
            "datum_status": point.datum_status,
            "feed_offset_m": point.feed_offset_m,
            "updated_by": updated_by,
            "updated_at": updated_at,
        }
        if note is not None:
            values["note"] = note
        result = self._conn.execute(
            sa.update(zp)
            .where(zp.c.location_id == location_id, zp.c.gauge_kind == point.gauge_kind)
            .values(**values)
        )
        if result.rowcount != 1:
            raise ValueError(f"no {point.gauge_kind} zero point to update")
