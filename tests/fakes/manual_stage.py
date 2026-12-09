from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from sapphire_flow.adapters.dhm_files import StaffGaugeReading
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.manual_stage import StageReference


class FakeManualStageStore:
    def __init__(self) -> None:
        self.rows: list[dict[str, object]] = []
        self.locked: list[StationId] = []

    def lock_station(self, station_id: StationId) -> None:
        self.locked.append(station_id)

    def fetch_delivery_values(
        self, station_id: StationId, delivery_id: str
    ) -> dict[UtcDatetime, float]:
        return {
            r["timestamp"]: r["stage_m"]  # type: ignore[misc]
            for r in self.rows
            if r["station_id"] == station_id and r["delivery_id"] == delivery_id
        }

    def fetch_delivery_stage_references(
        self, station_id: StationId, delivery_id: str
    ) -> set[str]:
        return {
            r["stage_reference"]  # type: ignore[misc]
            for r in self.rows
            if r["station_id"] == station_id and r["delivery_id"] == delivery_id
        }

    def fetch_current_values(
        self, station_id: StationId, start: UtcDatetime, end: UtcDatetime
    ) -> dict[UtcDatetime, tuple[float, str]]:
        return {
            r["timestamp"]: (r["stage_m"], r["delivery_id"])  # type: ignore[misc]
            for r in self.rows
            if r["station_id"] == station_id
            and r["superseded_at"] is None
            and start <= r["timestamp"] <= end  # type: ignore[operator]
        }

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
        self.rows.extend(
            {
                "station_id": station_id,
                "timestamp": r.timestamp,
                "stage_m": r.stage_m,
                "delivery_id": delivery_id,
                "stage_reference": stage_reference,
                "superseded_at": imported_at if r.timestamp in history_only else None,
            }
            for r in readings
        )

    def supersede_current(
        self,
        station_id: StationId,
        timestamps: Sequence[UtcDatetime],
        *,
        superseded_by_delivery_id: str,
        superseded_at: UtcDatetime,
    ) -> int:
        wanted = set(timestamps)
        hit = [
            r
            for r in self.rows
            if r["station_id"] == station_id
            and r["superseded_at"] is None
            and r["timestamp"] in wanted
        ]
        for r in hit:
            r["superseded_at"] = superseded_at
        return len(hit)

    def current(self) -> dict[object, float]:
        return {
            r["timestamp"]: r["stage_m"]
            for r in self.rows
            if r["superseded_at"] is None  # type: ignore[misc]
        }
