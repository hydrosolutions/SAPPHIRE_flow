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

## Weekly scoreboard (Plan 805 B3)

Scores the shadow model against BAFU's own forecasts and persistence on the common sample, split by
`icon_filled_days` (values present are printed with their counts; the split is 1 vs 2-3, because the value is 1 to 3 and
never 0), with failure counts by reason (with share of all gauge-issues in the window) and an expected-vs-present
check of the heartbeat (a missed cycle shows as "missing"). Everything is descriptive below 10 independent events, and a
shadow forecast is available about 7 h after its stamped issue time (the report says so).
Nothing is written on the mini except `~/scoreboard_out/b3/`. Replace `MINI` with the mini's SSH address and `W` with a
working folder on the laptop; run from a checkout with `uv sync` done.

Choosing the window: `START` at least 1 day before the first issue (BAFU runs issued before the first shadow issue are
needed to pair with it). `END` no later than the live hourly file's newest hour (`~/bafu_hourly_live/refresh.json`,
refreshed daily, about 1.5 h behind): the newest issues only have truth for short leads, and everything past that hour
drops out (the log line `scoreboard.dropped ... no_truth` counts it). Waiting at least 3 days after the last issue
before the weekly run avoids short-lead-only samples. `score` without `--config` marks every row `clean`, which is
fine here because the model's training ended before the shadow period.

```bash
W=~/scoreboard_b3; mkdir -p $W/live $W/h802
START=2026-12-12T00:00:00; END=2026-12-20T00:00:00      # see above
# 1. copy the shadow files (read only) and the hourly truth files (2026 only)
scp sapphire@MINI:subdaily_shadow/{forecasts,failures,heartbeat}.parquet $W/
rsync -a --include='*/' --include='2026.parquet' --exclude='*' sapphire@MINI:bafu_hourly_live/q_hourly/ $W/live/q_hourly/
rsync -a --include='*/' --include='2026.parquet' --exclude='*' sapphire@MINI:bafu_hourly/q_hourly/ $W/h802/q_hourly/
scp sapphire@MINI:bafu_hourly/event_levels.parquet $W/
# 2. BAFU forecasts: the archive is a docker volume on the mini, so extract there (outputs only under ~/scoreboard_out)
CODES=$(uv run python -c "import polars as pl,sys;print(' '.join('--station-code '+c for c in sorted(pl.read_parquet('$W/forecasts.parquet')['station_code'].unique())))")
ssh sapphire@MINI "export PATH=/usr/local/bin:\$PATH DOCKER_HOST=unix:///var/run/docker.sock; mkdir -p ~/scoreboard_out/b3; \
  docker run --rm --entrypoint '' -v sapphire_flow_bafu_forecast_archive:/data/bafu_forecasts:ro \
  -v /Users/sapphire/scoreboard_out/b3:/out sapphire-flow:<IMAGE_TAG> python -m sapphire_flow.cli.scoreboard \
  extract bafu --archive-path /data/bafu_forecasts --start $START --end $END $CODES --output /out/bafu.parquet"
scp sapphire@MINI:scoreboard_out/b3/bafu.parquet $W/
# 3. extract and score on the laptop; the report prints and is saved as $W/out/shadow_report.md
SB="uv run python -m sapphire_flow.cli.scoreboard"
$SB extract shadow --shadow-dir $W --output $W/shadow.parquet
$SB extract hourly-files --hourly-dir $W/h802 --hourly-dir $W/live --start $START --end $END --output $W/truth.parquet
$SB score --forecasts $W/shadow.parquet --forecasts $W/bafu.parquet --truth $W/truth.parquet \
  --levels $W/event_levels.parquet --grid-hours 3 --shadow-failures $W/failures.parquet \
  --shadow-heartbeat $W/heartbeat.parquet --output-dir $W/out
```

The report window is the first to the last shadow or heartbeat issue (override with `--window-start`/`--window-end`);
failure counts and the share denominator (forecast plus failed gauge-issues) cover only that window. Without
`--shadow-failures` or `--shadow-heartbeat` the report says the file was not given. `<IMAGE_TAG>` is the tag of the
running worker image (`docker ps` on the mini). `extract shadow` refuses a table whose valid time is not the interval END or
whose step is not 3 h. A control-only model, if the table carries one, appears as its own row; the group counts use the
model with the most gauge-issues.
