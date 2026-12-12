from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from uuid import UUID

GaugeKind = Literal["automatic", "manual"]
DatumStatus = Literal["assumed", "confirmed"]


@dataclass(frozen=True, kw_only=True, slots=True)
class GaugeZeroPoint:
    gauge_kind: GaugeKind
    zero_point_masl: float | None
    datum_status: DatumStatus
    feed_offset_m: float | None


@dataclass(frozen=True, kw_only=True, slots=True)
class GaugeLink:
    location_id: UUID
    automatic: GaugeZeroPoint | None
    manual: GaugeZeroPoint | None
