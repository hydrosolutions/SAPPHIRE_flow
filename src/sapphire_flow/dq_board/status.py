"""Pure classification of overview items into board rows."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import IntEnum
from typing import Any

PARAMETERS: tuple[str, ...] = ("water_level", "discharge")
MANUAL_MAX_AGE = timedelta(days=7)
DEFAULT_MANUAL_DIFF_LIMIT_M = 0.10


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
            parameter=parameter,
            colour=Colour.RED,
            reason="readings failed QC or a newer failed reading exists, check station",
        )
    if sample is None or _parse(sample["timestamp"]) < now - cutoff:
        return ParameterStatus(
            parameter=parameter,
            colour=Colour.RED,
            reason="no data received, cause unknown",
        )
    matching = [t for t in thresholds if t["parameter"] == parameter]
    lowest = min(matching, key=lambda t: t["value"], default=None)
    if lowest is not None and sample["value"] > lowest["value"]:
        return ParameterStatus(
            parameter=parameter,
            colour=Colour.YELLOW,
            reason=f"above '{lowest['danger_level']}' level ({lowest['value']})",
        )
    return ParameterStatus(parameter=parameter, colour=Colour.GREEN, reason="ok")


def classify_manual_check(
    check: Mapping[str, Any] | None, now: datetime, limit_m: float
) -> ParameterStatus | None:
    """Yellow only, never red; a missing or old check shows no row."""
    if check is None or _parse(check["latest_manual_at"]) < now - MANUAL_MAX_AGE:
        return None
    difference = check.get("difference_m")
    if difference is None or abs(difference) <= limit_m:
        return None
    reason = f"sensor differs from manual gauge by {abs(difference):.2f} m"
    if check.get("datum_state") == "unexplained":
        reason += ", gauge zero points not confirmed"
    return ParameterStatus(
        parameter="manual_gauge", colour=Colour.YELLOW, reason=reason
    )


def classify_station(
    item: Mapping[str, Any],
    now: datetime,
    cutoff: timedelta,
    manual_diff_limit_m: float = DEFAULT_MANUAL_DIFF_LIMIT_M,
) -> StationRow:
    statuses = [
        classify_parameter(p, item[p], list(item["thresholds"]), now, cutoff)
        for p in PARAMETERS
    ]
    manual = classify_manual_check(
        item.get("manual_gauge_check"), now, manual_diff_limit_m
    )
    if manual is not None:
        statuses.append(manual)
    worst = max(s.colour for s in statuses)
    reasons = [
        f"{s.parameter.replace('_', ' ')}: {s.reason}"
        for s in statuses
        if s.colour == worst
    ]
    reason = "; ".join(reasons) if worst != Colour.GREEN else "ok"
    return StationRow(code=item["code"], name=item["name"], colour=worst, reason=reason)


def classify_network(
    payload: Mapping[str, Any],
    now: datetime,
    cutoff: timedelta,
    manual_diff_limit_m: float = DEFAULT_MANUAL_DIFF_LIMIT_M,
) -> list[StationRow]:
    rows = [
        classify_station(i, now, cutoff, manual_diff_limit_m) for i in payload["items"]
    ]
    return sorted(rows, key=lambda r: (-r.colour, r.code))
