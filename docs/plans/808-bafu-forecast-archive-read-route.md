---
status: READY   # set by the orchestrator 2026-12-16 after two independent review rounds (round 1 NEEDS FIXES folded; round 2 READY-WORTHY plus two verbatim wording tweaks); owner said yes to the plan 2026-12-16
created: 2026-12-16
plan: 808
title: Read route for the archived BAFU forecast runs (public Flow Map, Event review)
scope: Two read-only GET routes that list the archived BAFU discharge forecast runs of one station for a period, and pick the run that was the newest as of N hours before a chosen time. Built on the existing archive reader.
depends_on: []
blocks: []
related: [198, 204, 111, 800]
open_decisions: []
source: The public Flow Map team (2026-12-16) wants BAFU's forecast with its ranges next to SAPPHIRE's stored forecast for the Doubs at Ocourt event of 2026-11-24, in the Event review page. Owner: yes to this plan, this month, ahead of further sub-daily work.
---

# BAFU forecast archive read route (Plan 808)

## Why

A collector has saved BAFU's published discharge forecast runs hourly since 2026-07-10 (40 stations, a run every 3 to 4 hours, about 1000 runs
per station). Measured 2026-12-16 on the mini (file names in `parsed/`): station 2210 (Ocourt) has 1001 runs, 844 before 2026-11-24, seven in
the 24 hours before the peak (2026-11-23 13, 15, 17, 21 UTC; 2026-11-24 03, 06, 10 UTC); the largest archive gaps are 340 h (from 2026-07-29),
21 h (2026-08-12), 10 h (2026-10-19), 20 h (2026-11-18) and 6 h (2026-12-15). No API route can return a past run: the Forecast Lab snapshot
(`GET /api/v1/forecast-lab/snapshot`) takes station codes and an `observation_hours` lookback counted from now and returns only the newest run
per station (`build_snapshot`, `read_latest_bafu_run`).

## Facts

- Archive: parquet files `parsed/<station>_q_forecast_<yyyymmddThhmmssZ>.parquet` (and `_p_` level files) under `bafu_forecast_archive_path`
  (mini: `/data/bafu_forecasts`, a read-only named volume in the API container, path set by `config/overlays/mac-mini.toml`; `None` on a host
  without it). Outside the database, quarantined: nothing here may feed training, model input, alerts or thresholds (Plan 111 Safeguard #2);
  a read route does not break that.
- **Public exposure and the record.** Plan 111's Export extension (2026-08-21) lists as not authorised "any public Internet exposure ... and any
  commercial publication of BAFU forecast data", and `docs/spec/forecast-lab-snapshot.md` (§ Licence marker) calls the data research-only with
  `licence_status: "unresolved"`. The owner's decision of 2026-11-14 (BAFU/Swiss public data licence is permissive) supersedes only the company-LAN-only,
  research-only and public-exposure limits, and only for this route; the commercial-publication bar, Safeguard #2 and the no-training/no-benchmark
  limits stay in force (review round 3 of PR 827 wording). The snapshot export itself stays LAN-only and research-only. The owner approved this plan and the public key on 2026-12-16, and the owner approved this plan and the public key on 2026-12-16. T1 amends Plan 111's Export extension and the snapshot spec's
  Licence marker and Data lifecycle sections in the same PR (the public site's cache is a further copy outside the archive). The Flow Map
  labels the series "BAFU forecast" and carries the footer note that SAPPHIRE gives no warnings; that is the site's job.
- Reader (`services/forecast_lab/bafu_archive.py`), pure functions of the base path: `list_run_issued_ats(base, station)` (one pass over the
  whole `parsed/` directory, q and p files, unsorted), `find_latest_run_issued_at(base, station, now=, lookback=)`, `read_bafu_run(base,
  station, issued_at=, unit_policy=)` returning `BafuArchiveRun` (issue time, `unit`, `native_step_seconds`, horizon, points with `valid_time`,
  `minimum`, `p25`, `median`, `p75`, `maximum`, quality flags) or `BafuRunUnavailable(reason, message)`. The F3 percentile-band sign correction
  lives in that reader and is reused unchanged. `issued_at` is BAFU's own "Forecast as of" time converted to UTC; publication comes later
  (Plan 111).
- **Unit policy.** The closest sibling is the Swiss overview (`services/swiss_overview.py::read_bafu_headlines`), reviewer-gated and read by the
  Flow Map; it uses `BafuUnitPolicy.EXPLICIT_DISCHARGE` because a parquet unit alone is not evidence (the collector may have defaulted it;
  `docs/spec/api-v1-review.md` around the BAFU headline rules). `SNAPSHOT_COMPATIBLE` checks nothing and the snapshot schema pins the unit to
  `m3/s` regardless. The known unit trouble (stations 2251, 2252, 2206, 2414) is in LINDAS observations, not forecasts.
- Route family and gating to copy: `api/routes/api_event_review.py` (router prefix `/api/v1/stations`, station UUID in the path, GET-only,
  `require_reviewer`, scope check) and `api/routes/forecast_lab.py` (eligible-station rule, publication gate). Every bearer key is read-only
  by design; a consumer key gets 403 on a reviewer route. The public Flow Map key is reviewer-role and tenant-scoped (token
  `flow-map-public-20261216`).
- The committed map contract (Plan 402): `api/map_contract.py` states `_MAP_ROUTES` is "the exact route set the map reads"; its drift tests only
  compare routes already in that set, so a route left out passes silently.

## Design (minimal)

Both routes live in a new module `api/routes/api_bafu_forecast_runs.py`, registered in `api/__init__.py` with
`app.include_router(<module>.router, dependencies=[Depends(require_reviewer)])` next to the event-review router; each handler also takes
`principal: Principal = Depends(require_reviewer)` for the scope check. Nothing else on main uses the path `bafu-forecast-runs`.

**Station, gating order** (copied from `api_event_review.py`): the path carries the station UUID (a malformed one gives 400 as the review
routes do); then (1) `ensure_station_in_scope` (404, never 403); (2) `fetch_station`, missing or another tenant gives 404; (3) eligibility
(bafu, river, operational) gives 404, through a public `is_eligible_station` added next to the private `_is_eligible` in `db_sources.py` (no existing public helper fits a station UUID: `fetch_eligible_station_by_code` needs the `ForecastLabStores` bundle; do not call a private function from the route); (4) publication gate gives 403. The archive file stem
comes from `station.code` read from the database, never from user input (`_archive_filename_pattern` escapes it; confirmed by the reviewer).
Discharge only (`q`); level forecasts are out of scope.

1. `GET /api/v1/stations/{station_id}/bafu-forecast-runs?start=&end=`: `start` and `end` are `AwareDatetime` (a naive value gives 422) bounding
   the ISSUE time, closed on both ends (state this in the description; the review routes use half-open windows). The range is at most 7 days
   (else 422) and at most 60 runs are returned (else 422 asking to narrow the range); there is no `include_points` switch, because every run
   is parsed for its horizon and flags anyway. Each run: `issued_at`, `unit` (the constant `m3/s`), `native_step_seconds`, `horizon_start`,
   `horizon_end`, `quality_flags`, `points[]` (`valid_time`, `minimum`, `p25`, `median`, `p75`, `maximum`). Ascending `issued_at` (the
   implementation sorts, the reader returns an unsorted list). A run that fails the unit, identity or raw-evidence check, or whose file does
   not parse (catch `ValueError`, `TypeError`, `KeyError`, `pl.exceptions.PolarsError` as `read_bafu_headlines` does), goes to
   `unavailable[]` with its `issued_at` and the reader's reason; it is never silently dropped and never a 500. Absence states: archive path
   `None` gives HTTP 200, `runs: []`, `reason: "archive_not_mounted"` (the snapshot's slug); an empty result gives `runs: []`, no reason.
2. `GET /api/v1/stations/{station_id}/bafu-forecast-runs/closest?valid_at=&hours_before=&max_offset_hours=`: **as-of rule, no look-ahead.** The
   target issue time is `valid_at - hours_before`; the answer is the NEWEST archived run with `target - max_offset_hours <= issued_at <=
   target` (`find_latest_run_issued_at(base, code, now=target, lookback=timedelta(hours=max_offset_hours))`), so the run existed at the target
   time and `offset_seconds` (selected minus target) is zero or negative. The response carries `selected_issued_at`, `target_issued_at`,
   `offset_seconds` and the run (same fields as in the list), so the page can state which run it used. Parameters: `valid_at` is
   `AwareDatetime`; `hours_before` 0 to 120 (the horizon is about 114 steps, so a run may not cover `valid_at`: the response includes
   `horizon_end` and the page decides); `max_offset_hours` default 6, range 1 to 24. Absence: `run: null` with `reason` HTTP 200, as the
   snapshot does: `archive_not_mounted`; `no_matching_run` (none within tolerance, including none at all); or, if the selected run cannot be
   read, the reader's `BafuRunUnavailable.reason` together with `selected_issued_at`. It never falls back to another run (the Swiss overview
   rule).
3. Response models are new Pydantic classes with distinct names (not `QuantileEnvelopeSchema` or `BafuForecast*Schema` with a different shape:
   `_add_snapshot_schema` raises a component-name collision). Unit policy `EXPLICIT_DISCHARGE`.
4. Contract: both routes are added to the map contract: `_MAP_ROUTES`, `_REVIEW_PATHS`, `_400_PATHS`, `_404_PATHS`, `_OPERATION_LABELS` (without a
   label `build_map_openapi` raises `KeyError`); `MAP_CONTRACT_VERSION` 3.24 to 3.25 (additive; `tools/check_map_contract_version.py` gates it);
   regenerate `docs/spec/api-v1-map.openapi.json` with `tools/generate_map_contract.py`. Check the current version number in the file before
   editing; the numbers here were read 2026-12-16.
5. The directory scan is one pass over about 53 000 files per request (a named volume, so plausibly well under 1 s, unmeasured). The list route
   also costs up to 60 parquet reads and 60 raw-JSON parses (each up to 1 MiB) under `EXPLICIT_DISCHARGE`. Measure both cases on the mini; if a
   request exceeds about 2 s, add a per-process cache of the issue-time list keyed by the directory's modification time (not before). The
   response size is about 60 runs x 114 points, near 1 MB, under the review routes' 2 MiB precedent (`MAX_REVIEW_BYTES`).

## Gate

- Unit tests with a temporary archive built in the reader's fixture shape: list in range, closed bounds, ascending order, range cap 422, run cap
  422, naive datetime 422, empty archive, `archive_not_mounted`, an unreadable or schema-broken file goes to `unavailable[]` (not a 500), a
  run failing the unit check goes to `unavailable[]`; `closest`: exact hit, newest-at-or-before wins, a run issued after the target is never
  chosen, tolerance exceeded gives `run: null` with `no_matching_run`, selected-run read failure gives its reason and no fallback,
  `hours_before` and `max_offset_hours` bounds; the Ocourt-shaped case (peak 2026-11-24, targets 24, 48 and 72 h before, runs every 3 h with a
  20 h gap) returns the documented runs and offsets.
- For a run that passes, `points` equal the snapshot's for the same run (same parser, same fixture).
- Route tests: reviewer allowed; consumer key 403; no key 401; out-of-scope station 404 (never 403); other-tenant or ineligible station 404;
  malformed station id 400; gated tenant 403 (needs an injected gate: the production gate set is empty, Plan 341 T3); no archive path; POST gives
  405. `tests/unit/api/test_security.py::TestRouteAuthMatrixExhaustive._EXPECTED` lists both paths as `"REVIEW"` (it fails on any unclassified
  route); the map-contract drift tests and the version check pass.
- Docs: `docs/api/README.md` (route table) and `docs/spec/api-v1-review.md` (maintainer reference, where the Swiss overview BAFU rules live);
  a cross-reference from `docs/spec/forecast-lab-snapshot.md`; the Plan 111 Export extension and the snapshot spec Licence marker and Data
  lifecycle amendments (Facts above); `docs/touchpoint-maps.md` (API, Forecast Lab, security matrix). Patch version bump on each code commit
  (AGENTS.md); the `MAP_CONTRACT_VERSION` bump is separate.
- Ops check after deploy (T2, not a PR gate): on the mini, confirm Ocourt (2210) is bafu/river/operational in the database and that the
  public key's scope contains it; request Ocourt for 2026-11-23 to 2026-11-24 and the `closest` pick for 24, 48 and 72 h before 2026-11-24 12:00
  UTC; compare one returned run with its parquet file by hand; time both routes; count how many Ocourt runs from 2026-11-17 to 2026-11-24 land in `unavailable[]` and with which reason (measured 2026-12-16: Ocourt has 1001 parquet and 1001 raw JSON files, so the raw evidence exists).

## Deploy

The API container on the mini must run the new code. This rides on the same mini build decision as Plan 805 (a narrow hybrid build on the
mini's current base plus the needed PRs, or a full main build with the five pending database migrations): owner decision open 2026-12-16.
Nothing here needs a migration, a new secret or a new key; the existing public key already has the role and scope.

## Not in scope

Level (`p_forecast`) runs, mixing BAFU runs into SAPPHIRE review series or skill scores, writing or editing archive files, any new access-token
role, a cache beyond the one in design point 5, and the Flow Map site itself.

## Tasks

| Task | What | Review | Size |
|---|---|---|---|
| T1 | Service function + both routes + registration + contract + tests + docs and record amendments | one independent reviewer | ~200 lines + ~300 lines tests |
| T2 | Deploy with the mini build, ops check, tell the Flow Map team | none (ops) | n/a |

```json
{"tasks": {"T1": [], "T2": ["T1"]}}
```
