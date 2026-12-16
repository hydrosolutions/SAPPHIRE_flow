# Sub-daily shadow runner: dead-man check (Plan 805 B2)

The shadow runner writes one heartbeat row per nominal issue (00/06/12/18Z) to
`~/subdaily_shadow/heartbeat.parquet`, even for a missed issue. The dead-man job reads it hourly.

**Healthy** = every nominal issue that is 12 to 48 h old has a heartbeat row, and the newest heartbeat
finished no more than 18 h ago (12 h + one cycle). Otherwise it is red and names the missing issues.
It is also red when the two newest due issues are both bad: status `missed` or `infrastructure_failure`, or zero
forecast gauges. A heartbeat row with `run_mode = replay` (any manual run, see "Safe rerun") fills its
issue but never counts for the 18 h freshness check, so a replay cannot hide a stopped schedule. Heartbeat files
written before the `run_mode` column existed read as `live`. One bad issue is tolerated. A low but non-zero gauge count
never alerts. An unreadable or corrupt heartbeat file is red (`heartbeat unreadable: <type>`).

The success ping carries the verdict text as its body. If a ping fails the job logs `ping failed` (never the
URL) and exits 2; exit 1 is red, 0 is green. With no URL file it logs `no ping URL configured`.

**How long red lasts:** a heartbeat that never arrives for an issue keeps the check red for up to 36 h
(until that issue is 48 h old and leaves the window). A single missed run therefore stays red for a day and a half
unless the runner is rerun for that issue. In a failing run there is one extra flap at +12 h: the check can turn green when the
newest issue has just become due and only one bad issue is in the last two, then red again once the next also fails.

Healthy: pings the off-box Healthchecks URL. Unhealthy: pings `<url>/fail` with the verdict text. A dead
mini sends no ping, so Healthchecks alerts on silence. No URL file means log only. The URL is never logged.

## Install the shadow runner and the hourly-file refresh (by hand, not part of install-launchd.sh)

Both are LaunchAgents of the `sapphire` user on the mini. The wrapper `scripts/launchd/run-subdaily-shadow.sh` runs them in the
worker image and expects these files in `~/shadow_work` (copy them again after every change to any of them):
`m3_core.py m3_extract_inputs.py m3_run_model.py subdaily_shadow_core.py subdaily_shadow_run.py bafu_hourly_live_refresh.py`.

```bash
mkdir -p ~/shadow_work ~/subdaily_shadow ~/bafu_hourly_live
cp scripts/{m3_core,m3_extract_inputs,m3_run_model,subdaily_shadow_core,subdaily_shadow_run,bafu_hourly_live_refresh}.py ~/shadow_work/
cp scripts/launchd/ch.hydrosolutions.sapphire-subdaily-shadow.plist scripts/launchd/ch.hydrosolutions.sapphire-bafu-hourly-live.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/ch.hydrosolutions.sapphire-subdaily-shadow.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/ch.hydrosolutions.sapphire-bafu-hourly-live.plist
launchctl print gui/$(id -u)/ch.hydrosolutions.sapphire-subdaily-shadow | head   # loaded?
```

Remove with `launchctl bootout gui/$(id -u)/<label>` and delete the plist. The checkpoint lives in `~/subdaily_shadow/model`.
Logs: `~/Library/Logs/sapphire-subdaily-shadow.launchd.log` and `~/Library/Logs/sapphire-bafu-hourly-live.launchd.log`.

**Log size:** launchd never rotates these files and the shadow job writes every 15 minutes (mostly "already produced" lines).
Check their size now and then (`ls -lh ~/Library/Logs/sapphire-*.log`); when one passes about 50 MB, truncate it with
`: > ~/Library/Logs/sapphire-subdaily-shadow.launchd.log` (safe while launchd holds it open) or add a `newsyslog` line like
`scripts/launchd/newsyslog-sapphire-watchdog.conf`. The result tables are not logs and are never rotated.

## Red alert: what to check, in order

1. Read the verdict text of the alert (or `~/Library/Logs/sapphire-subdaily-deadman.log`): `missing heartbeat for <issues>`,
   `newest heartbeat is N h old`, or `two newest issues bad`.
2. Is the mini up and the agent loaded? `launchctl print gui/$(id -u)/ch.hydrosolutions.sapphire-subdaily-shadow`, then
   `tail -50 ~/Library/Logs/sapphire-subdaily-shadow.launchd.log`. Look for `shadow.infrastructure_failure_will_retry`
   (database or model fault: it retries every 15 minutes until the issue is 12 h old, then records it with a heartbeat),
   `shadow.model_load_failed`, `shadow.database_error`, or `locked_by_another_run`.
3. Disk space and the checkpoint: `df -h ~`, `ls ~/subdaily_shadow/model/checkpoints/best.pt`.
4. Inputs: the ICON cycle is in the database (the ICON probe log), `~/bafu_hourly_live/refresh.json` is from today. A data outage shows
   as failures by reason in `~/subdaily_shadow/failures.parquet` (the issue still gets an `ok` heartbeat with 0 forecasts).
5. The state of the issues (last heartbeat rows, with status, forecast gauges and run mode):

   ```bash
   uv run --no-project --with polars python3 - <<'PY'
   import os, polars as pl
   print(pl.read_parquet(os.path.expanduser("~/subdaily_shadow/heartbeat.parquet")).tail(8))
   PY
   ```
6. A repeating `shadow.missed_would_overwrite` line (every 15 minutes, exit 3) means an issue older than 12 h has forecast rows but
   no heartbeat row (a crash between the writes). Nothing is wrong with the data: run the replay command of "Safe rerun" for that
   issue (`--issue <that issue> --replace --allow-missed`); its heartbeat row ends the alert.
7. ICON probe silent or noisy? Its logs are `~/icon_probe/probe.log` (events) and `~/icon_probe/probe.err.log` (stderr): a line
   `ERROR no items listed for ref=...` is written once per reference slot that is still unlisted 8 h after nominal while the
   catalogue's oldest reference is older (the database holds a cycle about 6.5 h after nominal, so earlier is not an error);
   the probe exits 1 only on the poll that writes it.
8. Fix the cause, then see "Safe rerun". A single hole stays red until the issue is 48 h old unless it is rerun.

## Safe rerun

An issue's rows are never reduced by a rerun. Rules:

* The scheduled `--auto` run needs nothing: while an issue has no heartbeat it is retried every 15 minutes (until 12 h after nominal).
  Only `--auto` writes `run_mode = live`. **Every manual run (any `--issue` run, with or without rows) is a replay**
  (`run_mode = replay`).
* A manual run for an issue that already has a heartbeat row or forecast rows is **refused** (exit code 3, nothing written)
  unless `--replace` is given. This includes an old `--issue` that would otherwise be recorded `missed`: `missed` never
  overwrites rows. `--replace` on an issue without rows is allowed and is also a replay. For an issue older than 12 h also
  pass `--allow-missed`, otherwise it is still refused.
* What a replay does with an issue that has rows, per gauge: a gauge the replay forecasts again is **replaced** (new forecast rows,
  no failure row); a gauge the replay does not forecast **keeps its old forecast rows** and gets no failure row from the replay;
  gauges without old forecasts get the replay's failure rows. The heartbeat row is replaced by the replay's (`replay`, with the
  merged forecast-gauge count). A replay that forecasts **nothing** writes nothing and exits 3 (log
  `shadow.replay_forecast_nothing_nothing_written`); a replay that hits an infrastructure failure also writes nothing (exit 1).
* `--gauges` replays leave the other gauges alone: their forecast rows and their failure rows (with the original `run_at_utc`)
  stay untouched; only the gauges the replay ran can change. The heartbeat counts are taken from the merged tables.
* Do not rerun the **current** issue by hand unless the scheduled run has failed: a manual run is always a replay row (never
  labelled live), so that issue drops out of the scoreboard by default and the scheduled `--auto` run then skips it (the heartbeat
  row exists).
* A crash between the three file writes of a replay (forecasts, failures, heartbeat) can leave merged forecasts with a stale
  failure row and a live heartbeat; after any crash during a replay run it again with `--replace`.
* A replay is **excluded from the scoreboard** by default (`extract shadow` prints `replay issues excluded: N`;
  `--include-replays` keeps them) and ignored by the dead-man's freshness check. Its forecasts may use data that arrived after the
  nominal time, so it is not a like-for-like sample. Replaying the newest issue replaces its live heartbeat row, so the freshness
  margin drops by up to one cycle until the next scheduled run.
* If `--auto` finds forecast rows without a heartbeat (a crash between the writes) it redoes the issue as a normal live run, unless
  the issue is already older than 12 h: then it refuses every 15 minutes (exit 3, the dead-man goes red, log
  `shadow.missed_would_overwrite` with the command to run). Fix it with the replay command below.
* Exit codes of `subdaily_shadow_run.py`: 0 done, skipped (`--auto`, already produced) or `--auto` found the lock held;
  1 infrastructure failure; 2 bad arguments; 3 refused (see above); **4 a manual run could not take the lock** because the scheduled
  job is running (nothing was done: retry in a few minutes).

The replay command: the wrapper takes no extra arguments, so run the same container command by hand (as `sapphire` on the mini,
`RECAP_DG_CLIENT_TOKEN` exported as for any compose run there):

```bash
export PATH=/usr/local/bin:$PATH DOCKER_HOST=unix:///var/run/docker.sock
cd ~/SAPPHIRE_flow && docker compose -f docker-compose.yml -f docker-compose.macmini.yml run --rm --no-deps -T \
  -v ~/shadow_work:/m3:ro -v ~/bafu_hourly:/bafu_hourly:ro -v ~/bafu_hourly_live:/bafu_hourly_live:ro \
  -v ~/subdaily_shadow/model:/model:ro -v ~/subdaily_shadow:/out \
  prefect-worker python /m3/subdaily_shadow_run.py --out /out --hourly-dir /bafu_hourly --live-dir /bafu_hourly_live \
  --model-dir /model --issue 2026-12-12T12:00Z --replace --allow-missed
```

Without `--replace` the same command is the safe way to look: it exits 3 and writes nothing if the issue already has rows.

## Dead-man install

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
shadow forecast is available about 7 h after its stamped issue time and sees discharge about 2 h fresher than persistence and
BAFU, so short-lead skill is flattered (the report says both).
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
# 1. copy the shadow files (read only) and the hourly truth files: one file per year the window touches,
#    plus the year before START only when START is on 1 January (the hour ending at 00:00 of 1 January is
#    stored in the previous year's file)
scp sapphire@MINI:subdaily_shadow/{forecasts,failures,heartbeat}.parquet $W/
FIRST=${START:0:4}; [[ ${START:5:5} == 01-01 ]] && FIRST=$((FIRST - 1))
INC=(); for Y in $(seq $FIRST ${END:0:4}); do INC+=(--include="$Y.parquet"); done
rsync -a --include='*/' "${INC[@]}" --exclude='*' sapphire@MINI:bafu_hourly_live/q_hourly/ $W/live/q_hourly/
rsync -a --include='*/' "${INC[@]}" --exclude='*' sapphire@MINI:bafu_hourly/q_hourly/ $W/h802/q_hourly/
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

The report window is the first to the last shadow or heartbeat issue (override with `--window-start`/`--window-end`, which
also cut the shadow issues scored in `scores.parquet` / `scores.md`; BAFU runs issued before the window still pair, so the
report and the main scores cover the same shadow sample). Failure counts and the share denominator (forecast plus failed
gauge-issues) cover only that window and leave out replay issues. A window with no shadow forecast prints a short
"No shadow forecasts" report instead of failing. Without
`--shadow-failures` or `--shadow-heartbeat` the report says the file was not given. `<IMAGE_TAG>` is the tag of the
running worker image (`docker ps` on the mini). `extract shadow` refuses a table whose valid time is not the interval END or
whose step is not 3 h. A control-only model, if the table carries one, appears as its own row; the group counts use the
model with the most gauge-issues.

## After the switch-over: SAP3 issues on the scoreboard (Plan 805 A9)

D7: one source per gauge and issue. Issues before the switch time come from the Track B files, issues from it on
from SAP3 (stored forecasts of the registered model plus its `SHADOW_ISSUE` records). This step reads the database, so
it runs on the mini in the worker container (the same compose run as the replay command above, which has the database
settings), with the shadow files mounted read-only; copy both outputs to `$W` afterwards. Run it as `sapphire` on the
mini with `RECAP_DG_CLIENT_TOKEN` exported, as for any compose run there; `SWITCH` and `END` are UTC times set in this
shell on the mini (the variables of the laptop block above do not reach it):

```bash
export PATH=/usr/local/bin:$PATH DOCKER_HOST=unix:///var/run/docker.sock
SWITCH=<switch time, e.g. 2027-01-10T00:00:00>; END=<same END as the laptop run>
cd ~/SAPPHIRE_flow && docker compose -f docker-compose.yml -f docker-compose.macmini.yml run --rm --no-deps -T \
  -v ~/subdaily_shadow:/shadow:ro -v ~/scoreboard_out/b3:/out \
  prefect-worker python -m sapphire_flow.cli.scoreboard extract shadow --shadow-dir /shadow \
  --output /out/shadow.parquet --sap3-model-id cmal_global_subdaily_pt --switch-at $SWITCH --end $END \
  --failures-output /out/failures_merged.parquet
```

Then score as above with `--shadow-failures $W/failures_merged.parquet` (the merged file, not Track B's). After the switch the
Track B heartbeat covers only issues before it: leave `--shadow-heartbeat` out for windows past the switch. SAP3 rows
are moved +3 h to the END stamp (`--sap3-valid-shift-hours`, default 3; A5c checks the stored stamp on the first manual
issue and sets 0 if it is END already; a wrong value is refused). `SAP3 gauge-issues without icon_filled_days,
excluded: N` counts stored forecasts with no `ok` entry in any `SHADOW_ISSUE` record of their issue (they are neither scored nor failures); `SAP3 gauge-issues without_discharge_gaps / with_discharge_gaps / gaps_unknown: N (with imported hourly means: M)` splits the stored SAP3 gauge-issues by the A10b counts (a gap = a NaN CET day or 3 h bin in the past discharge; `gaps_unknown` = a record written before the counts existed), and the merged parquet carries the three count columns (null on Track B rows); `6 h issues without a SHADOW_ISSUE record: N <issues>` lists nominal issues after the switch with no record at all (a missed run); failures with
reason `not_stored` are gauges a record calls `ok` without a current stored forecast. For the 7-day A-versus-B
comparison run once with `--switch-at` before the window (all SAP3) and once without the SAP3 options (all Track B).

**Dead-man (A9).** The host watchdog checks the newest `SHADOW_ISSUE` issue only when started with
`--shadow-issue-health-detail-url http://localhost:8000/api/v1/health/detail?check_type=shadow_issue&limit=100`
(add the two strings to the watchdog plist's `ProgramArguments` after the cron is enabled; before that there are no
records and the check would be red). It alerts once in Slack when the newest issue is more than 15 h old (14 h plus 1 h
grace) and once on recovery.
