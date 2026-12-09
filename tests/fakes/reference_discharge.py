from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date

    from sapphire_flow.adapters.dhm_files import DailyFlowValue
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId


class FakeReferenceDischargeStore:
    def __init__(self) -> None:
        self.rows: list[dict[str, object]] = []
        self.deliveries: list[dict[str, object]] = []
        self.locked: list[StationId] = []

    def lock_station(self, station_id: StationId) -> None:
        self.locked.append(station_id)

    def fetch_delivery_digests(
        self, station_id: StationId, delivery_id: str
    ) -> set[str]:
        return {
            d["source_sha256"]  # type: ignore[misc]
            for d in self.deliveries
            if d["station_id"] == station_id and d["delivery_id"] == delivery_id
        }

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
        self.deliveries.append(
            {
                "station_id": station_id,
                "delivery_id": delivery_id,
                "source_sha256": source_sha256,
                "rows_inserted": rows_inserted,
            }
        )

    def fetch_values(
        self, station_id: StationId, start: date, end: date
    ) -> dict[date, tuple[float, str]]:
        return {
            r["day"]: (r["discharge_m3s"], r["delivery_id"])  # type: ignore[misc]
            for r in self.rows
            if r["station_id"] == station_id and start <= r["day"] <= end  # type: ignore[operator]
        }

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
        self.rows.extend(
            {
                "station_id": station_id,
                "day": v.day,
                "discharge_m3s": v.discharge_m3s,
                "delivery_id": delivery_id,
                "source_sha256": source_sha256,
            }
            for v in values
        )
