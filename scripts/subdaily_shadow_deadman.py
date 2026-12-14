"""Plan 805 B2: dead-man check for the sub-daily shadow runner.

Reads `<out>/heartbeat.parquet` (one row per issue the runner finished, even a
`missed` one) and decides whether the schedule is alive. Healthy iff

  * every nominal issue (00/06/12/18Z) that is at least 12 h old, not older
    than 48 h and not before the first heartbeat ever has a heartbeat row, and
  * the newest live heartbeat was finished no more than 12 h + one cycle (18 h) ago
    (a `run_mode` replay row fills its issue but never counts for freshness), and
  * the two newest due issues are not both bad (status missed /
    infrastructure_failure, or zero forecast gauges): a
    single hiccup is tolerated.

Healthy: pings the off-box Healthchecks URL (a stopped or dead host then stops
pinging and alerts). Unhealthy: pings `<url>/fail` with the verdict text. The URL
is read from a secret file, optional (absent/empty = log only), never printed.

Runs on the host python, not in docker:
  uv run --no-project --with httpx --with polars \
    python subdaily_shadow_deadman.py --out ~/subdaily_shadow
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

CYCLE = timedelta(hours=6)
DUE_AFTER = timedelta(hours=12)
WINDOW = timedelta(hours=48)
MAX_BEAT_AGE = DUE_AFTER + CYCLE
BAD_STATUSES = frozenset({"missed", "infrastructure_failure"})
REPLAY = "replay"
DEFAULT_URL_FILE = Path.home() / "SAPPHIRE_flow" / "secrets" / "subdaily_deadman_url"


@dataclass(frozen=True, kw_only=True, slots=True)
class Beat:
    issue: datetime
    finished: datetime
    n_forecast_gauges: int
    status: str
    run_mode: str = "live"

    @property
    def bad(self) -> bool:
        return self.status in BAD_STATUSES or self.n_forecast_gauges == 0

    def describe(self) -> str:
        return (
            f"{self.issue:%Y-%m-%d %H}Z {self.status}, "
            f"{self.n_forecast_gauges} forecast gauges"
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class Verdict:
    healthy: bool
    missing: tuple[datetime, ...]
    newest_beat_age: timedelta | None
    newest_issue: datetime | None
    newest_gauges: int | None
    bad_issues: tuple[str, ...] = ()
    unreadable: str | None = None

    def text(self) -> str:
        if self.unreadable is not None:
            return f"FAIL: heartbeat unreadable: {self.unreadable}"
        info = (
            f"newest issue {self.newest_issue:%Y-%m-%d %H}Z "
            f"forecast {self.newest_gauges} gauges"
            if self.newest_issue is not None
            else "no heartbeat rows"
        )
        if self.healthy:
            return f"OK: every due issue has a heartbeat, schedule running; {info}"
        reasons: list[str] = []
        if self.missing:
            reasons.append(
                "missing heartbeat for "
                + ", ".join(f"{m:%Y-%m-%d %H}Z" for m in self.missing)
            )
        if self.newest_beat_age is None:
            reasons.append("no heartbeat at all")
        elif self.newest_beat_age > MAX_BEAT_AGE:
            hours = self.newest_beat_age.total_seconds() / 3600
            reasons.append(
                f"newest heartbeat is {hours:.1f} h old (limit 18 h): schedule stopped"
            )
        if self.bad_issues:
            reasons.append("two newest issues bad: " + " | ".join(self.bad_issues))
        return "FAIL: " + "; ".join(reasons) + f"; {info}"


def due_issues(now: datetime) -> list[datetime]:
    """Nominal cycles at least 12 h old and not older than 48 h."""
    newest = (now - DUE_AFTER).replace(minute=0, second=0, microsecond=0)
    newest -= timedelta(hours=newest.hour % 6)
    count = int(WINDOW / CYCLE) + 1
    return [t for t in (newest - CYCLE * k for k in range(count)) if now - t <= WINDOW][
        ::-1
    ]


def evaluate(beats: list[Beat], now: datetime) -> Verdict:
    have = {b.issue for b in beats}
    first = min(have, default=None)  # issues before the first run ever are not owed
    missing = tuple(
        t for t in due_issues(now) if t not in have and first is not None and t >= first
    )
    # a replay (manual `--replace` rerun) must not mask a stopped schedule
    newest = max(
        (b for b in beats if b.run_mode != REPLAY),
        key=lambda b: b.finished,
        default=None,
    )
    age = now - newest.finished if newest else None
    newest_issue = max(beats, key=lambda b: b.issue, default=None)
    due = set(due_issues(now))
    last_two = sorted((b for b in beats if b.issue in due), key=lambda b: b.issue)[-2:]
    bad_issues = (
        tuple(b.describe() for b in last_two)
        if len(last_two) == 2 and all(b.bad for b in last_two)
        else ()
    )
    return Verdict(
        healthy=not missing
        and not bad_issues
        and age is not None
        and age <= MAX_BEAT_AGE,
        bad_issues=bad_issues,
        missing=missing,
        newest_beat_age=age,
        newest_issue=newest_issue.issue if newest_issue else None,
        newest_gauges=newest_issue.n_forecast_gauges if newest_issue else None,
    )


def read_beats(path: Path) -> list[Beat]:
    import polars as pl

    if not path.exists():
        return []
    columns = ["issue_time_utc", "run_finished_utc", "n_forecast_gauges", "status"]
    has_mode = "run_mode" in pl.scan_parquet(path).collect_schema().names()
    df = pl.read_parquet(path, columns=[*columns, *(["run_mode"] if has_mode else [])])
    return [
        Beat(
            issue=_utc(row[0]),
            finished=_utc(row[1]),
            n_forecast_gauges=int(row[2]),
            status=str(row[3]),
            run_mode=str(row[4]) if len(row) > 4 and row[4] else "live",
        )
        for row in df.iter_rows()
    ]


def _utc(t: datetime) -> datetime:
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def read_url(path: Path) -> str:
    try:
        return "".join(path.read_text().split())
    except OSError:
        return ""


def report(verdict: Verdict, url: str, post: Callable[[str, str], bool]) -> bool:
    """Healthy pings `url`, unhealthy `url/fail`, both with the verdict text as body.

    Returns False only when a ping was attempted and failed."""
    if not url:
        return True
    return post(url if verdict.healthy else url + "/fail", verdict.text())


def _post(url: str, body: str) -> bool:
    import httpx

    try:
        httpx.post(url, content=body.encode(), timeout=10).raise_for_status()
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        # never print the URL or the exception text: it can carry the secret
        print(f"ping error ({type(exc).__name__})", file=sys.stderr)
        return False
    return True


def _verdict(path: Path, now: datetime) -> Verdict:
    import polars as pl

    try:
        return evaluate(read_beats(path), now)
    except (OSError, pl.exceptions.PolarsError) as exc:
        return Verdict(
            healthy=False,
            missing=(),
            newest_beat_age=None,
            newest_issue=None,
            newest_gauges=None,
            unreadable=type(exc).__name__,
        )


def main(
    argv: list[str] | None = None, *, clock: Callable[[], datetime] | None = None
) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--url-file", type=Path, default=DEFAULT_URL_FILE)
    p.add_argument("--now", help="ISO UTC time, for tests and dry runs")
    p.add_argument("--no-ping", action="store_true", help="print the verdict only")
    args = p.parse_args(argv)
    now = (
        _utc(datetime.fromisoformat(args.now))
        if args.now
        else (clock or (lambda: datetime.now(UTC)))()
    )
    verdict = _verdict(args.out / "heartbeat.parquet", now)
    print(f"{now:%Y-%m-%dT%H:%MZ} {verdict.text()}")
    ping_ok = True
    if not args.no_ping:
        url = read_url(args.url_file)
        if not url:
            print("no ping URL configured: log only")
        ping_ok = report(verdict, url, _post)
    if not ping_ok:
        print("ping failed", file=sys.stderr)
        return 2
    return 0 if verdict.healthy else 1


if __name__ == "__main__":
    sys.exit(main())
