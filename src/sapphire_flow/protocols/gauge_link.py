from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from uuid import UUID

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.gauge_link import GaugeLink, GaugeZeroPoint
    from sapphire_flow.types.ids import StationId, TenantId


class GaugeLinkStore(Protocol):
    def fetch_for_station(self, station_id: StationId) -> GaugeLink | None:
        """The station's gauge location with its zero points; None when it has none."""
        raise NotImplementedError


class GaugeLinkWriter(Protocol):
    """Operator-only write side; the read store stays read-only."""

    def lock_station(self, station_id: StationId) -> None:
        """Transaction-scoped advisory lock keyed on the station: serialises
        concurrent commands before they read the row they merge into."""
        raise NotImplementedError

    def create_location(self, *, tenant_id: TenantId, station_id: StationId) -> UUID:
        raise NotImplementedError

    def insert_zero_point(
        self,
        location_id: UUID,
        point: GaugeZeroPoint,
        *,
        note: str | None,
        updated_by: str,
        updated_at: UtcDatetime,
    ) -> None:
        raise NotImplementedError

    def update_zero_point(
        self,
        location_id: UUID,
        point: GaugeZeroPoint,
        *,
        note: str | None,
        updated_by: str,
        updated_at: UtcDatetime,
    ) -> None:
        """Replace the mutable columns of the (location, kind) row; a None note
        keeps the stored one."""
        raise NotImplementedError
