"""Pure-logic tests for scripts/icon_availability_probe.py (no network)."""

from __future__ import annotations

import base64
import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sapphire_flow.adapters.meteoswiss_nwp import PARAM_GROUPS

_PATH = Path(__file__).parents[3] / "scripts" / "icon_availability_probe.py"
_spec = importlib.util.spec_from_file_location("icon_availability_probe", _PATH)
assert _spec is not None and _spec.loader is not None
probe = importlib.util.module_from_spec(_spec)
sys.modules["icon_availability_probe"] = probe
_spec.loader.exec_module(probe)

REF = datetime(2026, 12, 11, 18, tzinfo=UTC)


def _feature(
    token: str,
    step: int,
    variant: str,
    created_min: float,
    ref: datetime = REF,
) -> dict[str, Any]:
    created = ref + timedelta(minutes=created_min)
    return {
        "id": f"{ref:%m%d%Y}-{ref:%H%M}-{step}-{token}-{variant}-abc",
        "properties": {
            "forecast:reference_datetime": ref.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "forecast:horizon": f"P{step // 24}DT{step % 24:02d}H00M00S",
            "forecast:perturbed": variant == "perturbed",
            "created": created.strftime("%Y-%m-%dT%H:%M:%S.123456Z"),
            "updated": (created + timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "expires": (created + timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }


def _infos(features: list[dict[str, Any]]) -> list[Any]:
    return [p[1] for f in features if (p := probe.parse_item(f)) is not None]


class TestVendoredConstants:
    def test_tokens_match_adapter_allowlist(self) -> None:
        assert tuple(row[0] for row in PARAM_GROUPS) == probe.ALLOWLIST_TOKENS

    def test_expected_set_is_484_items(self) -> None:
        assert len(probe.expected_keys()) == 484


class TestParseItem:
    def test_parses_allowlisted_item(self) -> None:
        parsed = probe.parse_item(_feature("t_2m", 30, "perturbed", 170))
        assert parsed is not None
        ref, info = parsed
        assert ref == REF
        assert info.key == ("t_2m", 30, "perturbed")
        assert info.created - REF == timedelta(minutes=170, microseconds=123456)

    def test_ignores_variable_outside_allowlist(self) -> None:
        assert probe.parse_item(_feature("alb_dif", 0, "ctrl", 160)) is None

    def test_horizon_parsing(self) -> None:
        assert probe.parse_horizon_hours("P4DT23H00M00S") == 119
        assert probe.parse_horizon_hours("P0DT00H30M00S") is None


class TestSnapshotCycle:
    def _full(self, created_min: float = 165) -> list[dict[str, Any]]:
        return [
            _feature(t, s, v, created_min + s * 0.1)
            for (t, s, v) in sorted(probe.expected_keys())
        ]

    def test_complete_cycle(self) -> None:
        taken = REF + timedelta(minutes=190)
        snap = probe.snapshot_cycle(_infos(self._full()), probe.expected_keys(), taken)
        assert (snap.present, snap.expected, snap.missing) == (484, 484, ())
        assert snap.last_item == ("t_2m", 120, "perturbed") or snap.last_item[1] == 120
        assert snap.expires_minus_created_h == 24.0

    def test_missing_items_are_named(self) -> None:
        feats = [f for f in self._full() if "-t_2m-perturbed-" not in f["id"]]
        snap = probe.snapshot_cycle(
            _infos(feats), probe.expected_keys(), REF + timedelta(minutes=180)
        )
        assert snap.present == 484 - 121
        assert ("t_2m", 5, "perturbed") in snap.missing

    def test_duplicates_counted_once(self) -> None:
        feats = self._full()
        snap = probe.snapshot_cycle(
            _infos(feats + feats[:10]), probe.expected_keys(), REF
        )
        assert snap.present == 484


class TestBuildRow:
    def test_first_seen_row_with_checkpoints(self) -> None:
        feats = [
            _feature("tot_prec", s, v, 165 + s * 0.1)
            for s in range(121)
            for v in probe.VARIANTS
        ]
        first = probe.snapshot_cycle(
            _infos(feats), probe.expected_keys(), REF + timedelta(minutes=170)
        )
        full = [_feature(t, s, v, 175) for (t, s, v) in sorted(probe.expected_keys())]
        later = probe.snapshot_cycle(
            _infos(full), probe.expected_keys(), REF + timedelta(minutes=200)
        )
        row = probe.build_row(
            REF,
            REF + timedelta(minutes=170),
            {0: first, 15: later, 30: later},
            REF - timedelta(hours=20),
        )
        assert row["status"] == "first_seen"
        assert row["first_listed_delay_min"] == "170.0"
        assert (row["present_first"], row["present_15"], row["present_30"]) == (
            "242",
            "484",
            "484",
        )
        assert row["created_last_delay_min"] == "175.0"
        assert set(row) == set(probe.CSV_COLUMNS)

    def test_startup_row_has_no_first_listing(self) -> None:
        snap = probe.snapshot_cycle(
            _infos([_feature("t_2m", 0, "ctrl", 160)]),
            probe.expected_keys(),
            REF + timedelta(hours=2, minutes=50),
        )
        row = probe.build_row(REF, None, {"startup": snap}, None)
        assert row["status"] == "startup"
        assert row["first_listed_poll_utc"] == ""
        assert row["present_15"] == ""


class TestScheduling:
    def test_recent_slots_newest_first(self) -> None:
        now = datetime(2026, 12, 12, 7, 5, tzinfo=UTC)
        slots = probe.recent_slots(now)
        assert [s.hour for s in slots] == [6, 0, 18, 12]
        assert slots[0] == datetime(2026, 12, 12, 6, tzinfo=UTC)

    def test_cursor_encodes_item_id_prefix(self) -> None:
        raw = base64.b64decode(probe.cycle_cursor(REF)).decode()
        assert raw == "p=12112026-1800-"

    def test_cursor_prefix_matches_real_item_ids_when_day_differs_from_month(
        self,
    ) -> None:
        # Real id of 2026-12-13 12Z: "12132026-1200-0-alb_dif-ctrl-...". The
        # catalogue uses MMDDYYYY; DDMMYYYY only coincides when day == month.
        ref = datetime(2026, 12, 13, 12, tzinfo=UTC)
        raw = base64.b64decode(probe.cycle_cursor(ref)).decode()
        assert "12132026-1200-0-alb_dif-ctrl-6y3grdzy".startswith(raw[2:])

    @pytest.mark.parametrize(
        ("minutes_after", "done", "expected"),
        [
            (0, [], [0]),
            (10, [0], []),
            (16, [0], [15]),
            (31, [0, 15], [30]),
            (31, [0, 15, 30], []),
        ],
    )
    def test_due_checkpoints(
        self, minutes_after: int, done: list[int], expected: list[int]
    ) -> None:
        first = datetime(2026, 12, 12, 3, 5, tzinfo=UTC)
        now = first + timedelta(minutes=minutes_after)
        assert probe.due_checkpoints(first, done, now) == expected


class _FakeStac:
    def __init__(self, listed: set[datetime]) -> None:
        self._listed = listed

    def oldest_reference(self) -> datetime | None:
        return min(self._listed, default=None)

    def is_listed(self, ref: datetime) -> bool:
        return ref in self._listed

    def cycle_infos(self, ref: datetime) -> list[Any]:
        return _infos(
            [_feature(t, s, v, 165, ref) for (t, s, v) in sorted(probe.expected_keys())]
        )


class TestPollOnce:
    def _state(self, tmp_path: Path, last_poll: str | None) -> None:
        state: dict[str, Any] = {"cycles": {"2026-12-12T18:00:00Z": {"done": True}}}
        if last_poll:
            state["last_poll"] = last_poll
        (tmp_path / probe.STATE_NAME).write_text(__import__("json").dumps(state))

    def _rows(self, tmp_path: Path) -> list[dict[str, str]]:
        import csv

        with (tmp_path / probe.CSV_NAME).open() as fh:
            return list(csv.DictReader(fh))

    def test_cycle_first_seen_after_polling_gap_is_startup_not_first_listed_now(
        self, tmp_path: Path
    ) -> None:
        # State written by the pre-fix probe has no `last_poll`.
        self._state(tmp_path, None)
        ref = datetime(2026, 12, 14, 0, tzinfo=UTC)
        now = ref + timedelta(hours=9)
        probe.poll_once(_FakeStac({ref}), tmp_path, now)
        (row,) = self._rows(tmp_path)
        assert row["status"] == "startup"
        assert row["first_listed_poll_utc"] == ""

    def test_cycle_listed_between_regular_polls_is_first_seen(
        self, tmp_path: Path
    ) -> None:
        ref = datetime(2026, 12, 14, 0, tzinfo=UTC)
        now = ref + timedelta(hours=2, minutes=3)
        self._state(tmp_path, probe.fmt_ts(now - timedelta(minutes=5)))
        probe.poll_once(_FakeStac({ref}), tmp_path, now)
        # first snapshot taken now; +15/+30 not due yet, so no row yet
        state = __import__("json").loads((tmp_path / probe.STATE_NAME).read_text())
        entry = state["cycles"][probe.fmt_ts(ref)]
        assert entry["first_listed"] == probe.fmt_ts(now)
        assert not (tmp_path / probe.CSV_NAME).exists()

    def test_old_cycle_with_zero_listed_items_is_an_error_event(
        self, tmp_path: Path
    ) -> None:
        # catalogue has a newer cycle only; the 00Z cycle (inside its range) is absent
        newer = datetime(2026, 12, 14, 6, tzinfo=UTC)
        older = datetime(2026, 12, 14, 0, tzinfo=UTC)
        now = newer + timedelta(hours=4)
        events = probe.poll_once(
            _FakeStac({older - timedelta(hours=6), newer}), tmp_path, now
        )
        errors = [e for e in events if e.startswith(probe.ERROR_PREFIX)]
        assert any(f"ref={probe.fmt_ts(older)}" in e for e in errors)

    def test_cycle_younger_than_three_hours_or_before_the_catalogue_is_not_an_error(
        self, tmp_path: Path
    ) -> None:
        ref = datetime(2026, 12, 14, 0, tzinfo=UTC)
        young = probe.poll_once(_FakeStac({ref}), tmp_path, ref + timedelta(hours=7))
        assert not [e for e in young if e.startswith(probe.ERROR_PREFIX)]
        # 06Z slot is 1 h old: not an error yet even though it is not listed
        newest = ref + timedelta(hours=6)
        events = probe.poll_once(
            _FakeStac({ref}), tmp_path / "b", newest + timedelta(hours=1)
        )
        assert not [
            e for e in events if e.startswith(probe.ERROR_PREFIX) and "06:00" in e
        ]

    def test_main_exits_nonzero_and_writes_the_error_to_stderr(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setattr(
            probe,
            "poll_once",
            lambda *_a, **_k: ["poll now=x", f"{probe.ERROR_PREFIX}no items listed"],
        )
        assert probe.main(["--out", str(tmp_path)]) == 1
        cap = capsys.readouterr()
        assert "ERROR no items listed" in cap.err and "ERROR" not in cap.out

    def test_unlisted_slot_is_reported_once_and_only_after_eight_hours(
        self, tmp_path: Path
    ) -> None:
        newer = datetime(2026, 12, 14, 6, tzinfo=UTC)
        older = datetime(2026, 12, 14, 0, tzinfo=UTC)
        stac = _FakeStac({older - timedelta(hours=6), newer})

        def errors(now: datetime) -> list[str]:
            events = probe.poll_once(stac, tmp_path, now)
            return [
                e
                for e in events
                if e.startswith(probe.ERROR_PREFIX) and probe.fmt_ts(older) in e
            ]

        assert errors(older + timedelta(hours=7, minutes=55)) == []
        assert len(errors(older + timedelta(hours=8))) == 1
        assert errors(older + timedelta(hours=8, minutes=5)) == []
        assert errors(older + timedelta(hours=9)) == []
        state = __import__("json").loads((tmp_path / probe.STATE_NAME).read_text())
        assert probe.fmt_ts(older) in state["unlisted_errors"]


class TestLoadState:
    @pytest.mark.parametrize("text", ["{", "null", "[]", '"x"'])
    def test_corrupt_state_falls_back_to_empty_with_one_stderr_line(
        self, tmp_path: Path, text: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        path = tmp_path / probe.STATE_NAME
        path.write_text(text)
        assert probe.load_state(path) == {"cycles": {}}
        assert len(capsys.readouterr().err.strip().splitlines()) == 1

    @pytest.mark.parametrize("bad", [None, "x", 3])
    def test_non_list_unlisted_errors_is_reset_and_poll_does_not_crash(
        self, tmp_path: Path, bad: Any, capsys: pytest.CaptureFixture[str]
    ) -> None:
        path = tmp_path / probe.STATE_NAME
        path.write_text(
            __import__("json").dumps({"cycles": {}, "unlisted_errors": bad})
        )
        state = probe.load_state(path)
        assert state["unlisted_errors"] == []
        assert "unlisted_errors" in capsys.readouterr().err
        ref = datetime(2026, 12, 14, 0, tzinfo=UTC)
        probe.poll_once(_FakeStac({ref}), tmp_path, ref + timedelta(hours=1))
