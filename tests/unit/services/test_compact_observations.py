from datetime import UTC, datetime, timedelta

import pytest

from sapphire_flow.services.network_overview import compact_observation_slots
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import ObservationSource, QcStatus
from sapphire_flow.types.network_overview import (
    ObservationAvailability,
    OverviewObservation,
    OverviewObservationSlot,
)


def slots() -> tuple[OverviewObservationSlot, ...]:
    end = datetime(2026, 11, 29, 12, tzinfo=UTC)
    return tuple(
        OverviewObservationSlot(
            end=ensure_utc(end - timedelta(hours=71 - i)),
            availability=ObservationAvailability.AVAILABLE,
            sample=OverviewObservation(
                timestamp=ensure_utc(end - timedelta(hours=71 - i, minutes=5)),
                value=float(i),
                source=ObservationSource.MEASURED,
                qc_status=QcStatus.QC_PASSED,
            ),
        )
        for i in range(72)
    )


@pytest.mark.parametrize("age", [0, 59, 119, 179, 180])
def test_compact_preserves_trend_reference(age: int) -> None:
    original = slots()
    compact, state = compact_observation_slots(original)
    latest_time = original[-1].end - timedelta(minutes=age)
    target = latest_time - timedelta(minutes=60)

    def reference(
        values: tuple[OverviewObservationSlot, ...],
    ) -> OverviewObservation | None:
        candidates = [
            s.sample
            for s in values
            if s.sample
            and s.sample.timestamp < latest_time
            and abs((s.sample.timestamp - target).total_seconds()) <= 1200
        ]
        return (
            min(candidates, key=lambda s: abs((s.timestamp - target).total_seconds()))
            if candidates
            else None
        )

    assert reference(compact) == reference(original)
    assert compact[-6:] == original[-6:]
    assert len(compact) <= 24
    assert state == "original_slots_gap_extrema_anchors"


def test_many_gaps_keep_recent_slots_instead_of_bridging_old_chart() -> None:
    original = tuple(
        OverviewObservationSlot(
            end=s.end,
            availability=ObservationAvailability.AMBIGUOUS_SOURCE
            if i % 2
            else s.availability,
            sample=None if i % 2 else s.sample,
        )
        for i, s in enumerate(slots())
    )
    compact, state = compact_observation_slots(original)
    assert compact == original[-6:]
    assert state == "older_chart_unavailable"


def test_partial_hour_reference_absence_is_preserved() -> None:
    original = tuple(
        OverviewObservationSlot(
            end=s.end, availability=ObservationAvailability.NO_ELIGIBLE, sample=None
        )
        if i < 71
        else s
        for i, s in enumerate(slots())
    )
    compact, _ = compact_observation_slots(original)
    latest = original[-1].end + timedelta(minutes=10)
    target = latest - timedelta(hours=1)
    for values in (original, compact):
        assert not any(
            s.sample and abs((s.sample.timestamp - target).total_seconds()) <= 1200
            for s in values
        )
