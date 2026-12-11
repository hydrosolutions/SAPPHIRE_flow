"""Pure classification of overview items into board rows."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import IntEnum
from typing import Any

PARAMETERS: tuple[str, ...] = ("water_level", "discharge")


class Colour(IntEnum):
    GREEN = 0
    YELLOW = 1
    RED = 2


@dataclass(frozen=True, kw_only=True, slots=True)
class ParameterStatus:
    parameter: str
    colour: Colour
    reason: str


@dataclass(frozen=True, kw_only=True, slots=True)
class StationRow:
    code: str
    name: str
    colour: Colour
    reason: str


def _parse(ts: str) -> datetime:
    parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def classify_parameter(
    parameter: str,
    obs: Mapping[str, Any],
    thresholds: list[Mapping[str, Any]],
    now: datetime,
    cutoff: timedelta,
) -> ParameterStatus:
    sample = obs["latest"]["sample"]
    failed_at = obs.get("latest_failed_at")
    if (sample is None and failed_at is not None) or obs.get("newer_failed") is True:
        return ParameterStatus(
            parameter=parameter, colour=Colour.RED, reason="readings failed QC"
        )
    if sample is None or _parse(sample["timestamp"]) < now - cutoff:
        return ParameterStatus(
            parameter=parameter,
            colour=Colour.RED,
            reason="no data received, cause unknown",
        )
    limits = [t["value"] for t in thresholds if t["parameter"] == parameter]
    if limits and sample["value"] > min(limits):
        return ParameterStatus(
            parameter=parameter, colour=Colour.YELLOW, reason="above alert threshold"
        )
    return ParameterStatus(parameter=parameter, colour=Colour.GREEN, reason="ok")


def classify_station(
    item: Mapping[str, Any], now: datetime, cutoff: timedelta
) -> StationRow:
    statuses = [
        classify_parameter(p, item[p], list(item["thresholds"]), now, cutoff)
        for p in PARAMETERS
    ]
    worst = max(s.colour for s in statuses)
    reasons = [
        f"{s.parameter.replace('_', ' ')}: {s.reason}"
        for s in statuses
        if s.colour == worst
    ]
    reason = "; ".join(reasons) if worst != Colour.GREEN else "ok"
    return StationRow(code=item["code"], name=item["name"], colour=worst, reason=reason)


def classify_network(
    payload: Mapping[str, Any], now: datetime, cutoff: timedelta
) -> list[StationRow]:
    rows = [classify_station(i, now, cutoff) for i in payload["items"]]
    return sorted(rows, key=lambda r: (-r.colour, r.code))
