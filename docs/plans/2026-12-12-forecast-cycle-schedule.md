---
status: READY   # set by the orchestrator 2026-12-12 after two independent reviews of the final text; T1/T2 may start, T3 blocked on T2
created: 2026-12-12
related: docs/plans/archive/196-nwp-cycle-fallback-is-structural.md, docs/plans/805-subdaily-model-onboarding.md, docs/standards/orchestration.md
scope: Swiss staging deployment only. When the forecast cycle runs, so the newest published ICON-CH2-EPS cycle is stored sooner after it is issued. Nepal host is a separate deployment and is not changed by this plan.
---

# Forecast-cycle schedule: use the latest available weather forecast sooner

## Why
Owner decision 2026-12-12: "at each runoff forecast cycle we will just use the latest available weather forecast"; optimise the weather ingestion schedule.

Measured on the mini (read-only, last 31 days, n = 119 cycles): the cron `0 */6 * * *` (`cli/register_deployments.py:160`, env `SCHEDULE_FORECAST_CYCLE`) fires exactly at 00/06/12/18Z. The age guard (`nwp_cycle_min_age_minutes = 210`, `config.toml:33`) skips the cycle stamped at that instant, so the run at nominal T fetches cycle T-6h. Every ICON cycle is stored at median nominal + 392 min (min 259, p90 393, max 435). MeteoSwiss items appear 160-173 min after the reference time (Plan 196 T1, 6 cycles, one August window; `created` as proxy). So the weather data sits unused for about 3.5 h after it exists. There is no separate fetch job: the forecast cycle itself writes the `icon_ch2_eps` `weather_forecasts` rows.

## What a run does today (code facts)
- Owner wording, 2026-12-12: "at each runoff forecast cycle we will just use the latest available weather forecast". This plan answers it as "latest available **at run time**": a run does not wait for a late cycle and can still fall back one cycle.
- Cycle choice: without an explicit `cycle_time` the flow uses the wall clock at execution, not the scheduled instant. `resolve_cycle` (`adapters/meteoswiss_nwp.py:624-680`) snaps to the latest 6 h slot, skips slots younger than the guard without probing, otherwise probes STAC and walks back at most 2 slots. Not published -> previous cycle (`not_published`); nothing found -> `NoCycleAvailableError`.
- (a) Daily-evaluation path: `issued_at = date_trunc('day', scheduled_tick)` (`db/metadata.py:3083`); the tick is the Prefect `run.expected_start_time` (`flows/daily_forecast_context.py:33-41`). So issue time stays midnight of the tick date whatever the hour; ticks 03:30..21:30 stay on the same date.
- (b) Ordinary path: issue time is the execution wall clock (`resolved_cycle_time = clock()`, `run_forecast_cycle.py:1117-1123`, used about `:2607`). **Every ordinary forecast's `issued_at` moves from about :00 to about :30 (03:30 etc.).**
- Run name `forecast-%Y-%m-%dT%H` (`run_forecast_cycle.py:2567-2575`) becomes T03/T09/T15/T21; only humans read it. Deployment `concurrency_limit=1`.
- Coupling rule (`docs/standards/orchestration.md` § "A cron time and an NWP publication-latency guard are coupled"): re-measure before changing cron or guard.
- Real guard hazard: STAC can list an item before all allowlisted files exist. `_cycle_is_published` only checks that one item with the right reference time appears on the walked pages, so it does not prove completeness; the 210 min guard is the only protection. T2 must therefore check that every allowlisted variable and step exists at the chosen offset, or the owner accepts the risk explicitly.

## Options
**(a) Shift the whole forecast-cycle cron to +3.5 h** (`30 3,9,15,21 * * *`, one env var, no code). Run at nominal+3.5 h finds the nominal cycle 30-40 min after it appears (guard 210 passes exactly at 210 min, so 30 min after). Stored about nominal + 4 h (saves about 2.5 h).
- Daily models and daily evaluation: logical day unchanged (tick date), but the first forecast for day D now appears at about 03:30 plus run time, not 00:00. **Model selection changes for that first run** (see Decision 2): on main the 00:00 run uses the previous-day 18Z cycle and has only 4 clean daily buckets, so it falls through to `linear_regression_daily` (runoff-only); a 03:30 run takes the 00Z cycle with 5 buckets, like today's 06:00 run, so the first forecast of the day becomes NWP-driven with a different winning model and provenance (bucket counts and the fall-through: Plan 113; `models/nwp_regression.py:617` and `:640` only show that a 03:30 issue anchors safely on `(issue - step).date()`).
- Observations: forecasts see observations up to 3.5 h later; hindcast and skill matching of issue time must be checked (T1).
- Alerts and freshness checks: 18 h threshold still holds (gap stays 6 h). Run names change (T1 greps for parsers).
- Concurrency: unchanged (1). Storage: unchanged (still 4 cycles/day). Hindcast: unaffected. Nepal host: separate `SCHEDULE_FORECAST_CYCLE`, untouched.
- Race: a run at +3.5 h sits only about 30-40 min above the measured 160-173 min. If the cycle is late, the run falls back to the previous cycle (no failure, same as today but one cycle old). With guard 210 the risk is only that STAC shows the item but the allowlisted files are incomplete; the guard exists to prevent that.

**(b) Separate light weather-fetch deployment at +3 h 10 min, with polling until the cycle is published; keep the forecast cron.** Needs new code (a fetch-only flow, a polling/retry loop, a way for the forecast cycle to reuse stored rows instead of fetching), a new deployment, and a decision about who owns the write. Gets the weather in as early as it exists (about nominal + 3 h), but the runoff forecast still runs at nominal and still uses the previous cycle, unless the cron is also moved, which is (a) plus code. Largest change; two writers of `weather_forecasts` rows per cycle unless carefully deduplicated.

**(c) Lower the guard only.** Does nothing alone: the cron fires at the cycle instant, so the stamped cycle is skipped for any guard above about 0. Useful only combined with (a), to tighten the offset (e.g. guard 180 and cron +3 h 10 min). Needs the 14-day re-measurement first (a guard below the true latency silently reads incomplete cycles, Plan 090 D2c/D4).

## Recommendation
Option (a): move the forecast-cycle cron to `30 3,9,15,21 * * *` and leave the guard at 210. It is a one-line configuration change, keeps one writer, keeps all consumers on the same 6-hourly rhythm and the same logical days, and removes about 2.5 h of delay. Do not touch the guard in this plan. If the owner later wants the remaining 30-40 min, do (c) after the re-measurement below. Option (b) is only worth it if the runoff forecast must start before the weather is stable at +3.5 h, which nothing today requires.

## Tasks
**T1 - Tests and consumer check (before any change).** Exit: tests green, grep findings listed in the PR.
- Tests first: (i) a 03:30 run with fake clock and STAC resolves the 00Z cycle as PRIMARY and the ordinary path selects `nwp_regression` with 5 clean buckets; item absent -> walks back to 18Z with `not_published`; 03:29:59 against guard 210 -> `too_recent`. (ii) Daily path (`services/daily_weather_cycle.py`): a 03:30 tick gives midnight issue time with a 00Z cycle; claim ordinals 1 and 2 work across ticks 03:30/09:30/15:30/21:30. (iii) Existing cron-default tests updated.
- Read-only grep for anything assuming cycle time = cron time or issue time on the hour: scoreboard extract and align lag/staleness cutoffs; `services/evaluation_forecasts.py`; hindcast and skill issue-time matching; Plan 805 shadow runner schedule; smoke/e2e tests; run-name parsers (T03/T09/T15/T21).
- Watchdog: `FORECAST_FRESHNESS_STALE_THRESHOLD` = 18 h stays valid (gap stays 6 h), but the first healthy record of a day now arrives at 03:30. `expected_delivery_offset_hours = 5.0` (`config.toml:630`, `_check_nwp_grid_staleness`) was derived from the 6.5 h pattern: re-check it. Update the comment at `ops/watchdog.py:222-225`.
- UI/consumers: `api_swiss_overview.py` windows are relative to `as_of` (checked: no hour-of-day expectation). Check `network_overview` and the flow-map/dashboard the same way and name any UI or user expecting early-morning data, or state none was found.

**T2 - Re-measurement (read-only, heredoc, no new script).** Source of truth: STAC item `created` minus `forecast:reference_datetime` for ALL allowlisted items (every variable and step the fetch uses), per cycle. Our stored-at includes our own delay and is a different clock; it is only used in T4. Window: 14 consecutive days including a weekend and a Monday (a longer window if any cycle is missing). Report n, min, median, p95, p99, max, and which variable/step was last. Exit rule: guard >= p99 + 15 min and cron offset >= guard. If 210 / +3.5 h fails, move later before T3. **T3 is blocked on T2's numbers.**

**T3 - Change (blocked on T2).** Exit: full suite, `ruff`, `pyright` ratchet, patch bump, one independent review (cron/NWP/daily-evaluation risk), PR to main, owner merges. Edit scope, all of it: default in `cli/register_deployments.py:160`; `docker-compose.yml` (`SCHEDULE_FORECAST_CYCLE:` entry, `${SCHEDULE_FORECAST_CYCLE:-0 */6 * * *}`); `docs/standards/orchestration.md` (coupling paragraph and cron mentions, about `:273`/`:290-310`/`:512`); Plans 091, 113, 138 text; comment in `models/nwp_regression.py:640`; watchdog comment; dated note in archived Plan 196; guard in `config.toml` only if T2 requires. Check the mini's `.env` or overlay for an override of `SCHEDULE_FORECAST_CYCLE` and state which is authoritative on the mini (the env wins over the code default).

**T4 - Deploy and verify (orchestrator, staging mini only).** Re-register, restart worker (bind-mount trap). After 7 days: stored-at minus nominal (target median about 4 h, max under 5 h); share of runs with `fallback_reason=not_published`; **incomplete rows**, measured per stored cycle as the count of (member, variable, step) rows against the expected set (allowlist x 21 members x steps, the same allowlist as T2); a cycle below the expected count is incomplete; daily evaluation, cmal_small and regression models one forecast per day as before; watchdog quiet; Plan 805 shadow runner 4 per day; the model/provenance of the first run of each day recorded as expected.

## Rollback
Set `SCHEDULE_FORECAST_CYCLE="0 */6 * * *"` on the mini and re-register (no migration; rows keyed by reference time). **Revert if `not_published` fallbacks exceed 5 % of runs in 7 days, or any cycle is read incomplete.** Revert the code default if already merged.

## Decisions for the owner
1. Accept option (a) (cron +3.5 h, guard stays 210 unless T2 says otherwise)? Recommended: yes.
2. The daily forecast for day D first appears at about 03:30 plus run time, not 00:00. And the first run of the day changes character: today's 00:00 run is runoff-only (`linear_regression_daily`); the 03:30 run will be NWP-driven with different model and provenance. Accept? Recommended: yes, it is the point of "latest available weather".
3. The daily claim for a date closes after the first success (first attempt plus one retry on a strictly later tick); with ticks 03:30/09:30/15:30/21:30 the last retry tick is 21:30, 2.5 h before midnight. Accept? Recommended: yes.
4. Tighten to about +3 h 10 min later, only after T2 shows p99 supports it. Recommended: only if the sub-daily shadow model needs it.
5. The Nepal host keeps its own schedule: confirm.
