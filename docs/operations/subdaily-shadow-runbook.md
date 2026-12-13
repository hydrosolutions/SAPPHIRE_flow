# Sub-daily shadow runner: dead-man check (Plan 805 B2)

The shadow runner writes one heartbeat row per nominal issue (00/06/12/18Z) to
`~/subdaily_shadow/heartbeat.parquet`, even for a missed issue. The dead-man job reads it hourly.

**Healthy** = every nominal issue that is 12 to 48 h old has a heartbeat row, and the newest heartbeat
finished no more than 18 h ago (12 h + one cycle). Otherwise it is red and names the missing issues.
It is also red when the two newest due issues are both bad: status `missed`, `infrastructure_failure` or
`database_unavailable`, or zero forecast gauges. One bad issue is tolerated. A low but non-zero gauge count
never alerts. An unreadable or corrupt heartbeat file is red (`heartbeat unreadable: <type>`).

The success ping carries the verdict text as its body. If a ping fails the job logs `ping failed` (never the
URL) and exits 2; exit 1 is red, 0 is green. With no URL file it logs `no ping URL configured`.

**How long red lasts:** a heartbeat that never arrives for an issue keeps the check red for up to 36 h
(until that issue is 48 h old and leaves the window). A single missed run therefore stays red for a day and a half
unless the runner is rerun for that issue. In a failing run there is one extra flap at +12 h: the check can turn green when the
newest issue has just become due and only one bad issue is in the last two, then red again once the next also fails.

Healthy: pings the off-box Healthchecks URL. Unhealthy: pings `<url>/fail` with the verdict text. A dead
mini sends no ping, so Healthchecks alerts on silence. No URL file means log only. The URL is never logged.

## Install (by hand, not part of install-launchd.sh)

1. Copy the script: `cp scripts/subdaily_shadow_deadman.py ~/shadow_work/`
2. Owner: create a Healthchecks check (period 1 h, grace 2 h), then
   `printf '%s' 'https://hc-ping.com/<UUID>' > ~/SAPPHIRE_flow/secrets/subdaily_deadman_url` and `chmod 600` it.
3. `cp scripts/launchd/ch.hydrosolutions.sapphire-subdaily-deadman.plist ~/Library/LaunchAgents/`
4. `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/ch.hydrosolutions.sapphire-subdaily-deadman.plist`

It runs on the host python via `uv run --no-project --with httpx --with polars` (the same way as the ICON probe), not in docker.

## Read the log

`~/Library/Logs/sapphire-subdaily-deadman.log`: one line per run, `<time> OK: ...` or `<time> FAIL: missing heartbeat for <issues>; ...`.
Manual check without pinging: `uv run --no-project --with polars python ~/shadow_work/subdaily_shadow_deadman.py --out ~/subdaily_shadow --no-ping [--now 2026-12-15T20:00:00]`
(exit 0 green, 1 red).

## Remove

`launchctl bootout gui/$(id -u)/ch.hydrosolutions.sapphire-subdaily-deadman`, delete the plist from `~/Library/LaunchAgents/`, and pause or delete the Healthchecks check.
