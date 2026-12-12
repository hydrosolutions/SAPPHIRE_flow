from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from sapphire_flow.types.gauge_link import GaugeLink
    from sapphire_flow.types.ids import StationId


class GaugeLinkStore(Protocol):
    def fetch_for_station(self, station_id: StationId) -> GaugeLink | None:
        """The station's gauge location with its zero points; None when it has none."""
        raise NotImplementedError
