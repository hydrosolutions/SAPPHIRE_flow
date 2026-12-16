"""Plan 805 A9 — dead-man for the sub-daily shadow model's SHADOW_ISSUE records.

Off by default (no URL: the probe would read `no_records` as stale before A5c
and the cron activation). On, it ages the NEWEST `cycle_time` of a page of
records (the store orders by `checked_at`, so a manual rerun of an old issue
can come first) and alerts once when that age exceeds 14 h plus grace.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx

from sapphire_flow.ops import watchdog
from sapphire_flow.ops.watchdog import (
    SHADOW_ISSUE_STALE_THRESHOLD,
    ForecastFreshnessResult,
    WatchdogConfig,
    WatchdogState,
    probe_forecast_freshness,
    run_once,
)
from tests.unit.ops.test_watchdog import (
    _NOW,
    _bafu_obs_ok_probe,
    _bafu_ok_probe,
    _config,
    _disk_ok_probe,
    _forecast_freshness_ok_probe,
    _launchd_ok_probe,
    _make_fresh_backup,
    _ok_probe,
    _SlackRecorder,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

URL = "http://localhost:8000/api/v1/health/detail?check_type=shadow_issue&limit=100"
WEBHOOK = "https://hooks.slack.com/FAKE"


def _newest(cycle_age: timedelta | None) -> Callable[[str], ForecastFreshnessResult]:
    def probe(_url: str) -> ForecastFreshnessResult:
        if cycle_age is None:
            return ForecastFreshnessResult(
                found=False,
                checked_at=None,
                cycle_time=None,
                status=None,
                error="no_records",
            )
        return ForecastFreshnessResult(
            found=True,
            checked_at=_NOW,
            cycle_time=_NOW - cycle_age,
            status="warning",  # gauge failures are normal: never an alarm here
        )

    return probe


def _never_called(_url: str) -> ForecastFreshnessResult:
    raise AssertionError("the shadow-issue check is off: no probe")


def _tick(
    tmp_path: Path,
    probe: Callable[[str], ForecastFreshnessResult],
    slack: _SlackRecorder,
    *,
    url: str | None = URL,
    now: datetime = _NOW,
) -> WatchdogState:
    cfg = replace(
        _config(tmp_path, backup_dir=_make_fresh_backup(tmp_path, hours_ago=2)),
        shadow_issue_health_detail_url=url,
    )
    cfg.slack_path.write_text(WEBHOOK)
    return run_once(
        config=cfg,
        clock=lambda: now,
        probe=_ok_probe,
        slack_poster=slack,
        bafu_probe=_bafu_ok_probe,
        bafu_obs_probe=_bafu_obs_ok_probe,
        forecast_freshness_probe=_forecast_freshness_ok_probe,
        shadow_issue_probe=probe,
        disk_probe=_disk_ok_probe,
        backup_device_verifier=lambda _: True,
        launchd_probe=_launchd_ok_probe,
    )


def _shadow_messages(slack: _SlackRecorder) -> list[str]:
    return [m for _u, m in slack.calls if "shadow" in m]


class TestOffByDefault:
    def test_config_default_has_no_url(self) -> None:
        assert WatchdogConfig().shadow_issue_health_detail_url is None

    def test_without_url_nothing_is_probed_or_alerted(self, tmp_path: Path) -> None:
        slack = _SlackRecorder()
        state = _tick(tmp_path, _never_called, slack, url=None)
        assert slack.calls == []
        assert state.consecutive_shadow_issue_failures == 0

    def test_cli_without_the_flag_leaves_it_off_and_with_it_binds_the_token(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[dict[str, Any]] = []
        monkeypatch.setattr(watchdog, "run_once", lambda **kw: seen.append(kw))
        token = tmp_path / "token"
        token.write_text("prefix.secret")
        base = ["--state-path", str(tmp_path / "s.json"), "--probe-token-path"]
        watchdog.main([*base, str(token)])
        watchdog.main([*base, str(token), "--shadow-issue-health-detail-url", URL])
        assert seen[0]["config"].shadow_issue_health_detail_url is None
        assert seen[1]["config"].shadow_issue_health_detail_url == URL
        bound = seen[1]["shadow_issue_probe"]
        assert bound.keywords == {"token": "prefix.secret", "pick": "newest_cycle_time"}


class TestStoppedScheduleShowsRed:
    def test_fresh_newest_issue_is_quiet(self, tmp_path: Path) -> None:
        slack = _SlackRecorder()
        state = _tick(tmp_path, _newest(timedelta(hours=9)), slack)
        assert _shadow_messages(slack) == []
        assert state.consecutive_shadow_issue_failures == 0

    def test_threshold_is_14h_plus_grace(self) -> None:
        assert timedelta(hours=14) < SHADOW_ISSUE_STALE_THRESHOLD <= timedelta(hours=16)

    def test_stopped_schedule_alerts_once_then_recovers(self, tmp_path: Path) -> None:
        """Fake clock: the newest record stays at one issue while time runs on."""
        slack = _SlackRecorder()
        newest = _NOW - SHADOW_ISSUE_STALE_THRESHOLD - timedelta(minutes=1)

        def probe(_url: str) -> ForecastFreshnessResult:
            return ForecastFreshnessResult(
                found=True, checked_at=newest, cycle_time=newest, status="ok"
            )

        _tick(tmp_path, probe, slack, now=_NOW - timedelta(minutes=2))
        assert _shadow_messages(slack) == []

        state = _tick(tmp_path, probe, slack, now=_NOW)
        assert state.consecutive_shadow_issue_failures == 1
        [alert] = _shadow_messages(slack)
        assert "STALE" in alert
        assert newest.isoformat() in alert
        assert WEBHOOK not in alert

        _tick(tmp_path, probe, slack, now=_NOW + timedelta(minutes=5))
        assert len(_shadow_messages(slack)) == 1  # alert once

        newest = _NOW - timedelta(hours=8)
        state = _tick(tmp_path, probe, slack, now=_NOW + timedelta(minutes=10))
        assert state.consecutive_shadow_issue_failures == 0
        assert "RECOVERED" in _shadow_messages(slack)[-1]

    def test_no_records_with_the_check_on_is_stale(self, tmp_path: Path) -> None:
        slack = _SlackRecorder()
        state = _tick(tmp_path, _newest(None), slack)
        assert state.consecutive_shadow_issue_failures == 1
        assert len(_shadow_messages(slack)) == 1

    def test_state_round_trips(self, tmp_path: Path) -> None:
        path = tmp_path / "state.json"
        WatchdogState(
            consecutive_shadow_issue_failures=2,
            shadow_issue_notification_pending="stale",
        ).dump(path)
        got = WatchdogState.load(path)
        assert got.consecutive_shadow_issue_failures == 2
        assert got.shadow_issue_notification_pending == "stale"


class TestProbeTakesTheNewestCycleTime:
    @staticmethod
    def _client() -> httpx.Client:
        def handler(_req: httpx.Request) -> httpx.Response:
            # checked_at DESC: a manual rerun of an OLD issue was written last
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "checked_at": "2026-12-16T12:00:00+00:00",
                            "cycle_time": "2026-12-10T06:00:00+00:00",
                            "status": "ok",
                        },
                        {
                            "checked_at": "2026-12-16T08:00:00+00:00",
                            "cycle_time": "2026-12-16T00:00:00+00:00",
                            "status": "warning",
                        },
                        {"checked_at": "2026-12-15T20:00:00+00:00", "status": "ok"},
                    ]
                },
            )

        return httpx.Client(transport=httpx.MockTransport(handler))

    def test_newest_cycle_time_wins_over_the_newest_write(self) -> None:
        got = probe_forecast_freshness(
            URL, client=self._client(), pick="newest_cycle_time"
        )
        assert got.cycle_time == datetime(2026, 12, 16, 0, tzinfo=UTC)

    def test_default_still_reads_the_first_item(self) -> None:
        got = probe_forecast_freshness(URL, client=self._client())
        assert got.cycle_time == datetime(2026, 12, 10, 6, tzinfo=UTC)
