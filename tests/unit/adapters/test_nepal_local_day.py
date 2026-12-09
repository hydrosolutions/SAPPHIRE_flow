from datetime import UTC, date, datetime, time

import pytest

from sapphire_flow.adapters.nepal_local_day import (
    nepal_day_start,
    nepal_local_date,
    nepal_local_instant,
)
from sapphire_flow.types.datetime import ensure_utc


def test_historical_kathmandu_day_boundaries() -> None:
    assert nepal_day_start(date(1970, 1, 1)) == datetime(
        1969, 12, 31, 18, 30, tzinfo=UTC
    )
    assert nepal_day_start(date(1986, 1, 1)) == datetime(
        1985, 12, 31, 18, 30, tzinfo=UTC
    )
    assert nepal_day_start(date(1986, 1, 2)) == datetime(1986, 1, 1, 18, 15, tzinfo=UTC)
    assert nepal_day_start(date(2000, 1, 1)) == datetime(
        1999, 12, 31, 18, 15, tzinfo=UTC
    )


def test_local_date_returns_day_across_the_1986_jump() -> None:
    first = nepal_day_start(date(1986, 1, 1))
    second = nepal_day_start(date(1986, 1, 2))
    assert nepal_local_date(first) == date(1986, 1, 1)
    assert nepal_local_date(second) == date(1986, 1, 2)
    assert second - first != datetime(1986, 1, 2, tzinfo=UTC) - datetime(
        1986, 1, 1, tzinfo=UTC
    )
    assert nepal_local_date(
        ensure_utc(datetime(1985, 12, 31, 18, 45, tzinfo=UTC))
    ) == date(1986, 1, 1)


class TestNepalLocalInstant:
    def test_morning_reading_is_local_minus_five_forty_five(self) -> None:
        assert nepal_local_instant(date(2024, 1, 1), time(8, 0)) == datetime(
            2024, 1, 1, 2, 15, tzinfo=UTC
        )

    def test_local_midnight_lands_on_the_previous_utc_day(self) -> None:
        assert nepal_local_instant(date(2024, 1, 1), time(0, 0)) == datetime(
            2023, 12, 31, 18, 15, tzinfo=UTC
        )

    def test_historical_offset_before_the_1986_change(self) -> None:
        assert nepal_local_instant(date(1985, 6, 1), time(8, 0)) == datetime(
            1985, 6, 1, 2, 30, tzinfo=UTC
        )

    def test_a_local_time_skipped_by_the_1986_change_is_refused(self) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            nepal_local_instant(date(1986, 1, 1), time(0, 10))
