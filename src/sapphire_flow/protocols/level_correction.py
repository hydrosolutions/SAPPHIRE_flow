from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import LevelCorrectionId, StationId
    from sapphire_flow.types.level_correction import LevelCorrection


class LevelCorrectionStore(Protocol):
    def lock_station(self, station_id: StationId) -> None:
        """Transaction-scoped advisory lock keyed on the station."""
        raise NotImplementedError

    def fetch_for_station(self, station_id: StationId) -> list[LevelCorrection]:
        """Every record of the station, oldest valid_from first."""
        raise NotImplementedError

    def fetch(self, record_id: LevelCorrectionId) -> LevelCorrection | None:
        raise NotImplementedError

    def add(self, record: LevelCorrection) -> None:
        """Insert; raises LevelCorrectionOverlapError on any interval overlap
        (half-open, open-ended included). The caller holds the station lock."""
        raise NotImplementedError

    def end(
        self,
        record_id: LevelCorrectionId,
        *,
        valid_to: UtcDatetime,
        ended_by: str,
        ended_at: UtcDatetime,
        end_reason: str,
    ) -> None:
        """End an open record; raises ValueError if it is unknown, already
        ended, or `valid_to` is not after its `valid_from`."""
        raise NotImplementedError
