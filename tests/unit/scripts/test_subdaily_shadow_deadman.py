import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(_SCRIPTS))
import subdaily_shadow_deadman as dm  # noqa: E402


def t(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


def beats_through(
    last_issue: datetime, first_issue: datetime, skip=()
) -> list[dm.Beat]:
    out = []
    cur = first_issue
    while cur <= last_issue:
        if cur not in skip:
            out.append(
                dm.Beat(
                    issue=cur,
                    finished=cur + timedelta(hours=7, minutes=5),
                    n_forecast_gauges=34,
                )
            )
        cur += timedelta(hours=6)
    return out


class TestDueIssues:
    def test_window_is_12_to_48_hours_old(self) -> None:
        now = t(13, 20, 30)
        due = dm.due_issues(now)
        assert due[-1] == t(13, 6)
        assert due[0] == t(12, 0)
        assert all(timedelta(hours=12) <= now - d <= timedelta(hours=48) for d in due)

    def test_cycle_exactly_12h_old_is_due(self) -> None:
        assert dm.due_issues(t(13, 12))[-1] == t(13, 0)


class TestEvaluate:
    now = t(13, 20)

    def test_green_when_all_due_issues_present(self) -> None:
        beats = beats_through(t(13, 12), t(11, 0))
        v = dm.evaluate(beats, self.now)
        assert v.healthy and v.newest_gauges == 34 and "OK" in v.text()

    def test_red_when_one_cycle_heartbeat_missing(self) -> None:
        beats = beats_through(t(13, 12), t(11, 0), skip={t(12, 6)})
        v = dm.evaluate(beats, self.now)
        assert not v.healthy
        assert v.missing == (t(12, 6),)
        assert "2026-12-12 06Z" in v.text()

    def test_red_when_schedule_stopped(self) -> None:
        beats = beats_through(t(12, 0), t(10, 0))
        v = dm.evaluate(beats, t(13, 20))
        assert not v.healthy
        assert "schedule stopped" in v.text() and v.missing

    def test_stopped_schedule_flagged_by_age_even_with_nothing_due(self) -> None:
        beat = dm.Beat(issue=t(1, 0), finished=t(1, 7), n_forecast_gauges=3)
        v = dm.evaluate([beat], t(13, 20))
        assert not v.healthy and v.newest_beat_age is not None

    def test_no_heartbeats_is_red(self) -> None:
        v = dm.evaluate([], self.now)
        assert not v.healthy and "no heartbeat" in v.text()

    def test_newest_gauge_count_is_informational_only(self) -> None:
        beats = beats_through(t(13, 12), t(11, 0))
        beats[-1] = dm.Beat(
            issue=beats[-1].issue, finished=beats[-1].finished, n_forecast_gauges=0
        )
        assert dm.evaluate(beats, self.now).healthy


class TestFirstRun:
    def test_issues_before_the_first_heartbeat_are_not_owed(self) -> None:
        beats = beats_through(t(13, 6), t(13, 0))
        assert dm.evaluate(beats, t(13, 20)).healthy


class TestReport:
    def test_healthy_pings_base_url(self) -> None:
        calls: list[tuple[str, str]] = []
        dm.report(
            dm.evaluate(beats_through(t(13, 12), t(11, 0)), t(13, 20)),
            "https://x/u",
            lambda u, b: calls.append((u, b)),
        )
        assert calls == [("https://x/u", "")]

    def test_unhealthy_pings_fail_with_verdict(self) -> None:
        calls: list[tuple[str, str]] = []
        dm.report(
            dm.evaluate([], t(13, 20)), "https://x/u", lambda u, b: calls.append((u, b))
        )
        assert calls[0][0] == "https://x/u/fail" and "FAIL" in calls[0][1]

    def test_no_url_means_no_ping(self) -> None:
        dm.report(dm.evaluate([], t(13, 20)), "", lambda u, b: pytest.fail("pinged"))


class TestMain:
    def write(self, out: Path, beats: list[dm.Beat]) -> None:
        pl.DataFrame(
            {
                "issue_time_utc": [b.issue for b in beats],
                "run_finished_utc": [b.finished for b in beats],
                "n_forecast_gauges": [b.n_forecast_gauges for b in beats],
            }
        ).write_parquet(out / "heartbeat.parquet")

    def test_exit_codes_with_injected_clock(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self.write(tmp_path, beats_through(t(13, 12), t(11, 0)))
        assert (
            dm.main(
                ["--out", str(tmp_path), "--no-ping", "--now", "2026-12-13T20:00:00"]
            )
            == 0
        )
        assert (
            dm.main(
                ["--out", str(tmp_path), "--no-ping", "--now", "2026-12-15T20:00:00"]
            )
            == 1
        )
        assert "FAIL" in capsys.readouterr().out

    def test_missing_file_is_red(self, tmp_path: Path) -> None:
        assert (
            dm.main(
                ["--out", str(tmp_path), "--no-ping", "--now", "2026-12-13T20:00:00"]
            )
            == 1
        )

    def test_url_never_printed(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        url_file = tmp_path / "u"
        url_file.write_text("https://invalid.invalid/secret-uuid\n")
        dm.main(
            [
                "--out",
                str(tmp_path),
                "--url-file",
                str(url_file),
                "--now",
                "2026-12-13T20:00:00",
            ]
        )
        cap = capsys.readouterr()
        assert "secret-uuid" not in cap.out + cap.err
