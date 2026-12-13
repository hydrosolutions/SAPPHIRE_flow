# Sub-daily shadow runner: dead-man check (Plan 805 B2)

The shadow runner writes one heartbeat row per nominal issue (00/06/12/18Z) to
`~/subdaily_shadow/heartbeat.parquet`, even for a missed issue. The dead-man job reads it hourly.

**Healthy** = every nominal issue that is 12 to 48 h old has a heartbeat row, and the newest heartbeat
finished no more than 18 h ago (12 h + one cycle). Otherwise it is red and names the missing issues.
The gauge count of the newest issue is printed for information only; it never alerts.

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
