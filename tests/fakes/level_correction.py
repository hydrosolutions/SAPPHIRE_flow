from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from sapphire_flow.types.level_correction import LevelCorrectionOverlapError

if TYPE_CHECKING:
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import LevelCorrectionId, StationId
    from sapphire_flow.types.level_correction import LevelCorrection


class FakeLevelCorrectionStore:
    def __init__(self) -> None:
        self.records: list[LevelCorrection] = []
        self.locked: list[StationId] = []

    def lock_station(self, station_id: StationId) -> None:
        self.locked.append(station_id)

    def fetch_for_station(self, station_id: StationId) -> list[LevelCorrection]:
        return sorted(
            (r for r in self.records if r.station_id == station_id),
            key=lambda r: r.valid_from,
        )

    def fetch(self, record_id: LevelCorrectionId) -> LevelCorrection | None:
        return next((r for r in self.records if r.id == record_id), None)

    def add(self, record: LevelCorrection) -> None:
        for other in self.fetch_for_station(record.station_id):
            ends_after = other.valid_to is None or record.valid_from < other.valid_to
            starts_before = (
                record.valid_to is None or other.valid_from < record.valid_to
            )
            if ends_after and starts_before:
                raise LevelCorrectionOverlapError("overlap")
        self.records.append(record)

    def end(
        self,
        record_id: LevelCorrectionId,
        *,
        valid_to: UtcDatetime,
        ended_by: str,
        ended_at: UtcDatetime,
        end_reason: str,
    ) -> None:
        current = self.fetch(record_id)
        if current is None or current.valid_to is not None:
            raise ValueError("not open")
        self.records[self.records.index(current)] = replace(
            current,
            valid_to=valid_to,
            ended_by=ended_by,
            ended_at=ended_at,
            end_reason=end_reason,
        )
