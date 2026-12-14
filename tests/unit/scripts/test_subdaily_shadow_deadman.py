import sys
from dataclasses import replace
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
                    status="ok",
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
        beat = dm.Beat(
            issue=t(1, 0), finished=t(1, 7), n_forecast_gauges=3, status="ok"
        )
        v = dm.evaluate([beat], t(13, 20))
        assert not v.healthy and v.newest_beat_age is not None

    def test_no_heartbeats_is_red(self) -> None:
        v = dm.evaluate([], self.now)
        assert not v.healthy and "no heartbeat" in v.text()

    def test_gauge_count_alone_does_not_alert_when_status_ok_and_nonzero(self) -> None:
        beats = beats_through(t(13, 12), t(11, 0))
        beats[-1] = replace(beats[-1], n_forecast_gauges=3, status="ok")
        assert dm.evaluate(beats, self.now).healthy


class TestBadIssues:
    now = t(13, 20)

    def bad(
        self, *issues: datetime, status: str = "missed", gauges: int = 0
    ) -> list[dm.Beat]:
        return [
            replace(b, status=status, n_forecast_gauges=gauges)
            if b.issue in issues
            else b
            for b in beats_through(t(13, 6), t(11, 0))
        ]

    @pytest.mark.parametrize("status", ["missed", "infrastructure_failure"])
    def test_two_consecutive_bad_statuses_are_red(self, status: str) -> None:
        v = dm.evaluate(self.bad(t(13, 0), t(13, 6), status=status), self.now)
        assert not v.healthy and status in v.text()

    def test_zero_gauges_twice_is_red(self) -> None:
        beats = [
            replace(b, n_forecast_gauges=0) if b.issue >= t(13, 0) else b
            for b in beats_through(t(13, 6), t(11, 0))
        ]
        v = dm.evaluate(beats, self.now)
        assert not v.healthy and "0 forecast gauges" in v.text()

    def test_single_bad_issue_is_tolerated(self) -> None:
        assert dm.evaluate(self.bad(t(13, 6)), self.now).healthy

    def test_bad_then_good_is_green(self) -> None:
        assert dm.evaluate(self.bad(t(12, 18)), self.now).healthy

    def test_two_bad_but_not_the_newest_two_is_green(self) -> None:
        assert dm.evaluate(self.bad(t(12, 0), t(12, 6)), self.now).healthy


class TestFirstRun:
    def test_issues_before_the_first_heartbeat_are_not_owed(self) -> None:
        beats = beats_through(t(13, 6), t(13, 0))
        assert dm.evaluate(beats, t(13, 20)).healthy


class TestReport:
    good = dm.evaluate(beats_through(t(13, 12), t(11, 0)), t(13, 20))

    def test_healthy_pings_base_url_with_verdict_body(self) -> None:
        calls: list[tuple[str, str]] = []
        ok = dm.report(
            self.good, "https://x/u", lambda u, b: calls.append((u, b)) or True
        )
        assert ok and calls == [("https://x/u", self.good.text())]

    def test_unhealthy_pings_fail_with_verdict(self) -> None:
        calls: list[tuple[str, str]] = []
        dm.report(
            dm.evaluate([], t(13, 20)),
            "https://x/u",
            lambda u, b: calls.append((u, b)) or True,
        )
        assert calls[0][0] == "https://x/u/fail" and "FAIL" in calls[0][1]

    def test_no_url_means_no_ping(self) -> None:
        assert dm.report(
            dm.evaluate([], t(13, 20)), "", lambda u, b: pytest.fail("pinged")
        )

    def test_failed_ping_is_reported(self) -> None:
        assert not dm.report(self.good, "https://x/u", lambda u, b: False)


class TestPost:
    def test_http_error_returns_false_and_hides_url(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import httpx

        def boom(*a: object, **k: object) -> None:
            raise httpx.ConnectError("secret-uuid")

        monkeypatch.setattr(httpx, "post", boom)
        assert dm._post("https://h/secret-uuid", "x") is False
        cap = capsys.readouterr()
        assert "ping error" in cap.err and "secret-uuid" not in cap.out + cap.err

    def test_invalid_url_returns_false(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert dm._post("not a url \x00", "x") is False
        assert "ping error" in capsys.readouterr().err

    def test_success_returns_true(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpx

        class R:
            def raise_for_status(self) -> None: ...

        monkeypatch.setattr(httpx, "post", lambda *a, **k: R())
        assert dm._post("https://h/u", "x") is True


class TestMain:
    def write(self, out: Path, beats: list[dm.Beat]) -> None:
        pl.DataFrame(
            {
                "issue_time_utc": [b.issue for b in beats],
                "run_finished_utc": [b.finished for b in beats],
                "n_forecast_gauges": [b.n_forecast_gauges for b in beats],
                "status": [b.status for b in beats],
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

    def test_failed_ping_exits_2_and_never_prints_url(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        self.write(tmp_path, beats_through(t(13, 12), t(11, 0)))
        url_file = tmp_path / "u"
        url_file.write_text("https://invalid.invalid/secret-uuid\n")
        monkeypatch.setattr(dm, "_post", lambda u, b: False)
        rc = dm.main(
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
        assert (
            rc == 2
            and "ping failed" in cap.err
            and "secret-uuid" not in cap.out + cap.err
        )

    def test_logs_when_no_url_configured(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self.write(tmp_path, beats_through(t(13, 12), t(11, 0)))
        dm.main(
            [
                "--out",
                str(tmp_path),
                "--url-file",
                str(tmp_path / "absent"),
                "--now",
                "2026-12-13T20:00:00",
            ]
        )
        assert "no ping URL configured" in capsys.readouterr().out

    def test_garbage_parquet_is_red_and_sends_fail(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        (tmp_path / "heartbeat.parquet").write_bytes(b"not a parquet file")
        url_file = tmp_path / "u"
        url_file.write_text("https://h/u")
        calls: list[tuple[str, str]] = []
        monkeypatch.setattr(dm, "_post", lambda u, b: calls.append((u, b)) or True)
        rc = dm.main(
            [
                "--out",
                str(tmp_path),
                "--url-file",
                str(url_file),
                "--now",
                "2026-12-13T20:00:00",
            ]
        )
        assert rc == 1 and "heartbeat unreadable" in capsys.readouterr().out
        assert calls[0][0] == "https://h/u/fail"

    def test_missing_column_is_red(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        pl.DataFrame({"issue_time_utc": [t(13, 0)]}).write_parquet(
            tmp_path / "heartbeat.parquet"
        )
        rc = dm.main(
            ["--out", str(tmp_path), "--no-ping", "--now", "2026-12-13T20:00:00"]
        )
        assert rc == 1 and "heartbeat unreadable" in capsys.readouterr().out


class TestReplayRows:
    now = t(13, 20)

    def test_replay_row_fills_its_issue_but_never_refreshes_freshness(self) -> None:
        # schedule stopped after the 12-0Z issue: a replay finished now must not hide it
        beats = beats_through(t(12, 0), t(10, 0))
        replay = dm.Beat(
            issue=t(12, 0),
            finished=t(13, 19),
            n_forecast_gauges=34,
            status="ok",
            run_mode="replay",
        )
        beats = [b for b in beats if b.issue != t(12, 0)] + [replay]
        v = dm.evaluate(beats, self.now)
        assert not v.healthy
        assert "schedule stopped" in v.text()

    def test_replay_row_still_satisfies_the_due_issue(self) -> None:
        beats = beats_through(t(13, 6), t(11, 0))
        beats = [
            replace(b, run_mode="replay") if b.issue == t(12, 6) else b for b in beats
        ]
        v = dm.evaluate(beats, self.now)
        assert v.healthy and v.missing == ()

    def test_only_replay_rows_is_red(self) -> None:
        beats = [
            replace(b, run_mode="replay") for b in beats_through(t(13, 0), t(13, 0))
        ]
        assert not dm.evaluate(beats, self.now).healthy


class TestReadBeatsRunMode:
    def _write(self, path: Path, with_mode: bool) -> None:
        data: dict[str, list[object]] = {
            "issue_time_utc": [t(13, 0), t(13, 6)],
            "run_finished_utc": [t(13, 7), t(13, 13)],
            "n_forecast_gauges": [34, 34],
            "status": ["ok", "ok"],
        }
        if with_mode:
            data["run_mode"] = ["replay", None]
        pl.DataFrame(data).write_parquet(path)

    def test_file_without_the_column_reads_as_live(self, tmp_path: Path) -> None:
        self._write(tmp_path / "hb.parquet", with_mode=False)
        assert {b.run_mode for b in dm.read_beats(tmp_path / "hb.parquet")} == {"live"}

    def test_replay_and_null_are_read(self, tmp_path: Path) -> None:
        self._write(tmp_path / "hb.parquet", with_mode=True)
        got = {b.issue: b.run_mode for b in dm.read_beats(tmp_path / "hb.parquet")}
        assert got == {t(13, 0): "replay", t(13, 6): "live"}
