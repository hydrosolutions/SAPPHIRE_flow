from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest

from sapphire_flow.services.rating_delivery import rating_day_start
from sapphire_flow.services.rating_selection import (
    RatingSelection,
    resolve_rating_selection,
)
from sapphire_flow.types.datetime import ensure_utc


def test_dated_supersession_is_limited_to_the_successor_period() -> None:
    start = ensure_utc(datetime(2010, 1, 1, tzinfo=UTC))
    original = RatingSelection(
        id=uuid4(),
        valid_from=start,
        valid_to=start + timedelta(days=10),
        supersedes=None,
    )
    successor = RatingSelection(
        id=uuid4(),
        valid_from=start + timedelta(days=3),
        valid_to=start + timedelta(days=6),
        supersedes=original.id,
    )
    assert resolve_rating_selection((original, successor), start) == original
    assert (
        resolve_rating_selection((original, successor), successor.valid_from)
        == successor
    )
    assert (
        resolve_rating_selection((original, successor), start + timedelta(days=6))
        == original
    )
    assert (
        resolve_rating_selection((original, successor), start + timedelta(days=11))
        == successor
    )
    with pytest.raises(ValueError, match="no eligible"):
        resolve_rating_selection((original, successor), start - timedelta(seconds=1))


def test_tied_and_conflicting_approvals_require_explicit_precedence() -> None:
    at = ensure_utc(datetime(2010, 1, 1, tzinfo=UTC))
    first = RatingSelection(id=uuid4(), valid_from=at, valid_to=None, supersedes=None)
    second = RatingSelection(id=uuid4(), valid_from=at, valid_to=None, supersedes=None)
    with pytest.raises(ValueError, match="ambiguous"):
        resolve_rating_selection((first, second), at)


def test_rating_date_boundaries_follow_the_declared_civil_timezone() -> None:
    day = date(2026, 4, 5)
    nepal = rating_day_start("Asia/Kathmandu")
    new_york = rating_day_start("America/New_York")
    assert nepal(day) == datetime(2026, 4, 4, 18, 15, tzinfo=UTC)
    assert nepal(day + timedelta(days=1)) == datetime(2026, 4, 5, 18, 15, tzinfo=UTC)
    assert new_york(day) == datetime(2026, 4, 5, 4, tzinfo=UTC)
