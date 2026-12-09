from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date

    from sapphire_flow.adapters.dhm_files import DailyFlowValue
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId


class ReferenceDischargeStore(Protocol):
    def lock_station(self, station_id: StationId) -> None:
        raise NotImplementedError

    def fetch_delivery_digests(
        self, station_id: StationId, delivery_id: str
    ) -> set[str]:
        """Source digests recorded under this delivery id (empty if unused)."""
        raise NotImplementedError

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
        """Bind the delivery id to its digest; called once per accepted delivery,
        also when every day of the file was already stored."""
        raise NotImplementedError

    def fetch_values(
        self, station_id: StationId, start: date, end: date
    ) -> dict[date, tuple[float, str]]:
        """Stored (discharge, delivery_id) per Nepal civil day in [start, end]."""
        raise NotImplementedError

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
        raise NotImplementedError
