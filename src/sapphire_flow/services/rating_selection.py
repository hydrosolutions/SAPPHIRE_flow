from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from uuid import UUID

    from sapphire_flow.types.datetime import UtcDatetime


@dataclass(frozen=True, kw_only=True, slots=True)
class RatingSelection:
    id: UUID
    valid_from: UtcDatetime
    valid_to: UtcDatetime | None
    supersedes: UUID | None

    def covers(self, timestamp: UtcDatetime) -> bool:
        return self.valid_from <= timestamp and (
            self.valid_to is None or timestamp < self.valid_to
        )


def resolve_rating_selection(
    selections: tuple[RatingSelection, ...], measurement: UtcDatetime
) -> RatingSelection:
    """Resolve eligible approvals before inspecting the winner's proof."""
    covering = [item for item in selections if item.covers(measurement)]
    if covering:
        candidates = covering
    else:
        earlier = [item for item in selections if item.valid_from <= measurement]
        if not earlier:
            raise ValueError("no eligible approved rating curve")
        latest = max(item.valid_from for item in earlier)
        candidates = [item for item in earlier if item.valid_from == latest]
    superseded = {item.supersedes for item in candidates}
    remaining = [item for item in candidates if item.id not in superseded]
    if len(remaining) != 1:
        raise ValueError("ambiguous approved rating curves")
    return remaining[0]
