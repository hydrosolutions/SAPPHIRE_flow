# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false
from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa

from sapphire_flow.db.metadata import gauge_locations, gauge_zero_points
from sapphire_flow.types.gauge_link import GaugeLink, GaugeZeroPoint

if TYPE_CHECKING:
    from sapphire_flow.types.ids import StationId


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
