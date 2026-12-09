from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from sapphire_flow.adapters.dhm_files import StaffGaugeReading
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.manual_stage import StageReference


class ManualStageStore(Protocol):
    def lock_station(self, station_id: StationId) -> None:
        raise NotImplementedError

    def fetch_delivery_values(
        self, station_id: StationId, delivery_id: str
    ) -> dict[UtcDatetime, float]:
        """Every row of this delivery, superseded or not."""
        raise NotImplementedError

    def fetch_delivery_stage_references(
        self, station_id: StationId, delivery_id: str
    ) -> set[str]:
        raise NotImplementedError

    def fetch_current_values(
        self, station_id: StationId, start: UtcDatetime, end: UtcDatetime
    ) -> dict[UtcDatetime, tuple[float, str]]:
        """Current (not superseded) rows in [start, end] as (stage, delivery_id)."""
        raise NotImplementedError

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
        """Store every reading of the delivery. Timestamps in `history_only`
        repeat the value of a current row of another delivery (the mapped id);
        they are stored already superseded, so the delivery's own history is
        complete without a second current row."""
        raise NotImplementedError

    def supersede_current(
        self,
        station_id: StationId,
        timestamps: Sequence[UtcDatetime],
        *,
        superseded_by_delivery_id: str,
        superseded_at: UtcDatetime,
    ) -> int:
        raise NotImplementedError
