"""M2b: a confirmed automatic feed offset is applied in the rating frame."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from sapphire_flow.api.level_correction_diagnosis import (
    ASSUMPTION_FEED_OFFSET_ZERO,
    build_diagnosis,
)
from sapphire_flow.services import level_correction_diagnosis as core
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.gauge_link import DatumStatus, GaugeLink, GaugeZeroPoint
from sapphire_flow.types.ids import StationId

START = ensure_utc(datetime(2025, 1, 1, tzinfo=UTC))
END = START + timedelta(days=3)
STATION = StationId(uuid4())


class _Reader:
    def __init__(self, link: GaugeLink | None) -> None:
        self._link = link
        t = START + timedelta(hours=6)
        self.auto = [core.StagePoint(timestamp=t, stage_m=1.90)]
        self.man = [core.StagePoint(timestamp=t, stage_m=2.00)]

    def automatic(
        self, *_: object
    ) -> tuple[list[core.StagePoint], dict[str, int], int]:
        return self.auto, {"qc_passed": len(self.auto)}, 0

    def manual(self, *_: object) -> tuple[list[core.StagePoint], list[str], int]:
        return self.man, ["assumed_same_as_rating"], 0

    def curves(self, *_: object) -> list[object]:
        return []

    def reference(self, *_: object) -> dict[object, float]:
        return {}

    def gauge_link(self, *_: object) -> GaugeLink | None:
        return self._link


def _link(status: DatumStatus, offset: float | None) -> GaugeLink:
    return GaugeLink(
        location_id=uuid4(),
        automatic=GaugeZeroPoint(
            gauge_kind="automatic",
            zero_point_masl=100.0,
            datum_status=status,
            feed_offset_m=offset,
        ),
        manual=None,
    )


def _run(link: GaugeLink | None):
    return build_diagnosis(
        _Reader(link),  # type: ignore[arg-type]
        STATION,
        start=START,
        end=END,
        pairing_window_minutes=30,
        now=START,
    )


class TestConfirmedFeedOffset:
    def test_sign_pins_manual_2_00_automatic_1_90_offset_plus_0_10_to_zero(
        self,
    ) -> None:
        body = _run(_link("confirmed", 0.10))
        assert body.stage.median_difference_m == pytest.approx(0.0, abs=1e-9)

    def test_the_assumption_and_provisional_flags_go_away(self) -> None:
        body = _run(_link("confirmed", 0.10))
        assert body.assumptions == []
        assert body.stage.provisional is False
        assert all(not s.provisional for s in body.discharge.series)
        assert all(not e.provisional for e in body.discharge.effect)
        note = next(g for g in body.gaps if g.code == "binding_not_read").detail
        assert "confirmed feed offset" in note
        assert body.discharge.rating_frame == note

    def test_the_boundary_offset_of_one_metre_is_applied(self) -> None:
        reader = _Reader(_link("confirmed", 1.0))
        reader.man = [core.StagePoint(timestamp=reader.auto[0].timestamp, stage_m=2.90)]
        body = build_diagnosis(
            reader,  # type: ignore[arg-type]
            STATION,
            start=START,
            end=END,
            pairing_window_minutes=30,
            now=START,
        )
        assert body.stage.median_difference_m == pytest.approx(0.0, abs=1e-9)

    @pytest.mark.parametrize(
        "link",
        [None, _link("assumed", 0.10), _link("confirmed", None)],
    )
    def test_otherwise_the_output_is_as_before(self, link: GaugeLink | None) -> None:
        body = _run(link)
        assert body.stage.median_difference_m == pytest.approx(0.10, abs=1e-9)
        assert body.assumptions == [ASSUMPTION_FEED_OFFSET_ZERO]
        assert body.stage.provisional is True
        assert any(s.provisional for s in body.discharge.series)
        note = next(g for g in body.gaps if g.code == "binding_not_read").detail
        assert note.startswith("Stage is read as stored (raw stage plus")
