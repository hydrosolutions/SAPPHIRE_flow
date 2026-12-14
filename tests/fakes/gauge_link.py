from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sapphire_flow.types.gauge_link import GaugeLink, GaugeZeroPoint

if TYPE_CHECKING:
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId, TenantId


class FakeGaugeLink:
    """Reader and writer over one in-memory set of locations and zero points."""

    def __init__(self) -> None:
        self.locations: dict[StationId, UUID] = {}
        self.points: dict[tuple[UUID, str], GaugeZeroPoint] = {}
        self.notes: dict[tuple[UUID, str], str | None] = {}
        self.writes: list[str] = []
        self.locked: list[StationId] = []
        self.calls: list[str] = []

    def fetch_for_station(self, station_id: StationId) -> GaugeLink | None:
        self.calls.append("read")
        location_id = self.locations.get(station_id)
        if location_id is None:
            return None
        return GaugeLink(
            location_id=location_id,
            automatic=self.points.get((location_id, "automatic")),
            manual=self.points.get((location_id, "manual")),
        )

    def lock_station(self, station_id: StationId) -> None:
        self.locked.append(station_id)
        self.calls.append("lock")

    def create_location(self, *, tenant_id: TenantId, station_id: StationId) -> UUID:
        self.writes.append("create_location")
        self.locations[station_id] = uuid4()
        return self.locations[station_id]

    def insert_zero_point(
        self,
        location_id: UUID,
        point: GaugeZeroPoint,
        *,
        note: str | None,
        updated_by: str,
        updated_at: UtcDatetime,
    ) -> None:
        self.writes.append("insert_zero_point")
        self.points[(location_id, point.gauge_kind)] = point
        self.notes[(location_id, point.gauge_kind)] = note

    def update_zero_point(
        self,
        location_id: UUID,
        point: GaugeZeroPoint,
        *,
        note: str | None,
        updated_by: str,
        updated_at: UtcDatetime,
    ) -> None:
        self.writes.append("update_zero_point")
        key = (location_id, point.gauge_kind)
        self.points[key] = replace(point)
        if note is not None:
            self.notes[key] = note
