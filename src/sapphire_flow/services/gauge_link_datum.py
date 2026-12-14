"""Pure rules over a gauge link: the applied feed offset and whether a difference
between the two zero points is explained. One home for the rule so the diagnosis,
the suggestion and the board share it."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sapphire_flow.types.gauge_link import GaugeLink

ZERO_POINT_TOLERANCE_M = 0.01
_ROUNDING_DIGITS = 9


def applied_feed_offset(link: GaugeLink | None) -> float | None:
    """The offset to add to stored automatic stage to get the rating frame, or None
    (not applied) unless the automatic row is confirmed and carries an offset."""
    automatic = None if link is None else link.automatic
    if (
        automatic is None
        or automatic.datum_status != "confirmed"
        or automatic.feed_offset_m is None
    ):
        return None
    return automatic.feed_offset_m


def zero_point_difference_m(link: GaugeLink | None) -> float | None:
    if link is None or link.automatic is None or link.manual is None:
        return None
    a, m = link.automatic.zero_point_masl, link.manual.zero_point_masl
    if a is None or m is None:
        return None
    return abs(a - m)


def zero_points_unexplained(link: GaugeLink | None) -> bool:
    """True only when both zero points are known and differ by more than 1 cm and
    the difference is not yet covered: the manual row is `assumed`, or the automatic
    row is not confirmed or has no feed offset."""
    difference = zero_point_difference_m(link)
    if difference is None or link is None or link.manual is None:
        return False
    if round(difference, _ROUNDING_DIGITS) <= ZERO_POINT_TOLERANCE_M:
        return False
    return link.manual.datum_status == "assumed" or applied_feed_offset(link) is None
