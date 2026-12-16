---
status: DRAFT   # owner said yes to this plan 2026-12-16; READY only after one independent review of the exact text
created: 2026-12-16
plan: 808
title: Read route for the archived BAFU forecast runs (public Flow Map, Event review)
scope: Two read-only GET routes that list the archived BAFU discharge forecast runs of one station for a period, and pick the run issued closest to N hours before a chosen time. Built on the existing archive reader.
depends_on: []
blocks: []
related: [198, 204, 111, 800]
open_decisions: []
source: The public Flow Map team (2026-12-16) wants BAFU's forecast with its ranges next to SAPPHIRE's stored forecast for the Doubs at Ocourt event of 2026-11-24, in the Event review page. Owner: yes to this plan, this month, ahead of further sub-daily work.
---

# BAFU forecast archive read route (Plan 808)

## Why

A collector has saved BAFU's published discharge forecast runs hourly since 2026-07-10 (40 stations, a run every 3 to 4 hours, about 1000 runs
per station). Measured 2026-12-16 on the mini: station 2210 (Ocourt) has 1001 runs, 844 before 2026-11-24, seven in the 24 hours before the
peak; the largest archive gaps are 340 h (from 2026-07-29), 21 h (2026-08-12), 10 h (2026-10-19), 20 h (2026-11-18) and 6 h (2026-12-15).
No API route can return a past run: the Forecast Lab snapshot (`GET /api/v1/forecast-lab/snapshot`) takes station codes and an
`observation_hours` lookback counted from now and returns only the newest run per station (`build_snapshot`, `read_latest_bafu_run`).

## Facts

- Archive: parquet files `parsed/<station>_q_forecast_<yyyymmddThhmmssZ>.parquet` under `bafu_forecast_archive_path` (mini: `/data/bafu_forecasts`,
  set by `config/overlays/mac-mini.toml`; `None` on a host without it). Outside the database, quarantined: nothing here may feed training,
  model input, alerts or thresholds (Plan 111 Safeguard #2); a read route does not break that.
- Reader (`services/forecast_lab/bafu_archive.py`), pure functions of the base path: `list_run_issued_ats(base, station)` (one pass over the
  directory, all runs), `read_bafu_run(base, station, issued_at=..., unit_policy=...)` returning `BafuArchiveRun` (issue time, unit,
  `native_step_seconds`, horizon, points with `valid_time`, min, p25, median, p75, max, quality flags) or `BafuRunUnavailable`.
  `read_latest_bafu_run` and `read_bafu_headlines` (Swiss overview) already use it. The F3 percentile-band sign correction lives in that reader
  and is reused unchanged.
- Route family and gating to copy: `api/routes/forecast_lab.py` (eligible-station lookup, `ensure_station_in_scope`, publication gate returns
  403 for a gated tenant, archive path dependency `get_bafu_forecast_archive_path`) and `api/routes/api_event_review.py` (GET-only, role
  `require_reviewer`, station id in the path). The public Flow Map key is a reviewer-role, tenant-scoped, GET-only key
  (token `flow-map-public-20261216`).
- The committed API contract (Plan 402, `api/map_contract.py` and its committed JSON) must be regenerated for any route the contract covers;
  check whether the new routes belong in it.

## Design (minimal)

1. `GET /api/v1/stations/{station_id}/bafu-forecast-runs?start=&end=&include_points=` (reviewer role). `start`/`end` are aware datetimes bounding
   the ISSUE time (closed on both ends); the range is capped (default maximum 14 days, else 422), `include_points` defaults true; with points the
   response is capped (at most 60 runs, else 422 asking to narrow or set `include_points=false`). Each item: `issued_at`, `unit`,
   `native_step_seconds`, `horizon_start`, `horizon_end`, `quality_flags` and, when requested, `points[]` (`valid_time`, `minimum`, `p25`,
   `median`, `p75`, `maximum`). Newest last (ascending `issued_at`). Runs that fail to read are listed in `unavailable[]` with their `issued_at` and
   reason, never silently dropped.
2. `GET /api/v1/stations/{station_id}/bafu-forecast-runs/closest?valid_at=&hours_before=&max_offset_hours=` (reviewer role): the target issue
   time is `valid_at - hours_before`; the answer is the archived run whose `issued_at` is nearest to it, with `selected_issued_at`,
   `target_issued_at`, `offset_seconds` (signed) in the answer so the page can show which run it used. Tie: the EARLIER run (the information
   that existed at the target time). `max_offset_hours` default 6: beyond that the answer is `run: null, reason: "no_run_within_tolerance"`
   (HTTP 200, a state, not an error, as the review routes do), the same for an empty archive (`"no_archive"`) or station without forecasts
   (`"no_bafu_forecast_for_station"`). `hours_before` 0 to 720.
3. Gating and scope exactly as the snapshot route: eligible station only (else 404, same for every principal), `ensure_station_in_scope`,
   publication gate (403 when active for the station's tenant), `archive path is None` gives a clear 503/absent state, not a crash.
   Discharge only (`q_forecast`); level forecasts are out of scope. Unit policy `SNAPSHOT_COMPATIBLE` as the snapshot does; the response states
   the unit.
4. Implementation: one new service function (`list` and `closest` over `list_run_issued_ats`) and one route module with its Pydantic response
   models; no change to the reader's parsing, to stores, to the database, to the collector or to any flow.
5. The directory scan is one pass over about 53 000 files per request. Measure on the mini; if a request takes more than 1 s, add a small
   per-process cache of the issue-time list keyed by the directory's modification time (not before).

## Gate

- Unit tests with a temporary archive built from the reader's own fixture shape: list in range, bounds closed, ascending order, cap 422, empty
  archive, unreadable file goes to `unavailable[]`; `closest`: exact hit, nearer-before versus nearer-after, tie picks the earlier run,
  tolerance exceeded gives `run: null`, `hours_before` bounds; the Ocourt-shaped case (peak 2026-11-24, targets 24, 48 and 72 h before, runs
  every 3 h with a 20 h gap) returns the documented runs and the offset.
- Route tests: reviewer allowed, consumer 403, no key 401, out-of-scope station 404/403 as the snapshot, gated tenant 403, unknown station 404,
  no archive path, a POST gets 405.
- The reader's output for a run equals what the snapshot route returns for the same run (same parser; test on the same fixture).
- Docs: the API reference and `docs/spec/forecast-lab-snapshot.md` cross-reference; `docs/touchpoint-maps.md` (API and Forecast Lab); the committed
  contract regenerated if it covers these routes. Version bump once.
- Ops check after deploy (not a PR gate): on the mini, request Ocourt (2210) for 2026-11-23 .. 2026-11-24 and the `closest` pick for 24, 48 and
  72 h before 2026-11-24 12:00 UTC, and compare one returned run with the parquet file by hand.

## Deploy

The API container on the mini must run the new code. This rides on the same mini build decision as Plan 805 (a narrow hybrid build on the mini's
current base plus the needed PRs, or a full main build with the five pending database migrations): owner decision still open 2026-12-16.
Nothing here needs a migration, a new secret or a new key; the existing public key `flow-map-public-20261216` already has the role and scope.

## Not in scope

Level (`p_forecast`) runs, mixing BAFU runs into SAPPHIRE review series or skill scores, writing or editing archive files, any new access-token
role, a cache beyond the one in design point 5, and the Flow Map site itself.

## Tasks

| Task | What | Review | Size |
|---|---|---|---|
| T1 | Service function + both routes + tests + docs + contract | one independent reviewer | ~150 lines + ~250 lines tests |
| T2 | Deploy with the mini build, ops check, tell the Flow Map team | none (ops) | n/a |

```json
{"tasks": {"T1": [], "T2": ["T1"]}}
```
