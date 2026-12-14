from __future__ import annotations

from uuid import uuid4

import pytest

from sapphire_flow.services.gauge_link_datum import (
    applied_feed_offset,
    zero_points_unexplained,
)
from sapphire_flow.types.gauge_link import (
    DatumStatus,
    GaugeLink,
    GaugeZeroPoint,
)


def _link(
    *,
    auto_zero: float | None = 100.0,
    manual_zero: float | None = 100.0,
    auto_status: DatumStatus = "confirmed",
    manual_status: DatumStatus = "confirmed",
    offset: float | None = 0.1,
) -> GaugeLink:
    return GaugeLink(
        location_id=uuid4(),
        automatic=GaugeZeroPoint(
            gauge_kind="automatic",
            zero_point_masl=auto_zero,
            datum_status=auto_status,
            feed_offset_m=offset,
        ),
        manual=GaugeZeroPoint(
            gauge_kind="manual",
            zero_point_masl=manual_zero,
            datum_status=manual_status,
            feed_offset_m=None,
        ),
    )


class TestAppliedFeedOffset:
    def test_confirmed_with_offset_applies(self) -> None:
        assert applied_feed_offset(_link(offset=0.1)) == 0.1

    @pytest.mark.parametrize(
        "link",
        [
            _link(auto_status="assumed"),
            _link(offset=None),
            None,
        ],
    )
    def test_anything_else_does_not_apply(self, link: GaugeLink | None) -> None:
        assert applied_feed_offset(link) is None


class TestZeroPointsUnexplained:
    def test_difference_with_manual_assumed_is_unexplained(self) -> None:
        assert zero_points_unexplained(
            _link(manual_zero=100.011, manual_status="assumed")
        )

    def test_difference_with_automatic_not_confirmed_is_unexplained(self) -> None:
        assert zero_points_unexplained(
            _link(manual_zero=100.011, auto_status="assumed")
        )

    def test_difference_with_null_offset_is_unexplained(self) -> None:
        assert zero_points_unexplained(_link(manual_zero=100.011, offset=None))

    def test_exactly_one_centimetre_is_not_unexplained(self) -> None:
        assert not zero_points_unexplained(
            _link(auto_zero=100.01, manual_zero=100.0, manual_status="assumed")
        )

    def test_both_confirmed_with_offset_is_explained(self) -> None:
        assert not zero_points_unexplained(_link(manual_zero=100.5))

    def test_unknown_zero_point_is_explained(self) -> None:
        assert not zero_points_unexplained(
            _link(manual_zero=None, manual_status="assumed")
        )

    def test_no_link_or_missing_row_is_explained(self) -> None:
        link = _link()
        assert not zero_points_unexplained(None)
        assert not zero_points_unexplained(
            GaugeLink(
                location_id=link.location_id, automatic=link.automatic, manual=None
            )
        )
