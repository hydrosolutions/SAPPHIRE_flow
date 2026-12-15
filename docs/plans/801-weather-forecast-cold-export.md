---
status: DRAFT   # revised 2026-12-15 after two rounds of independent review (one reviewer); owner decisions D1-D3 and the read-only probe T1 are open; only the orchestrator sets READY; nothing here may be implemented before that
created: 2026-12-15
plan: 801
title: Cold export of old weather forecast rows (180-day hot window) on the Swiss host
scope: A per-deployment, opt-in daily Prefect sweep that writes `weather_forecasts` rows older than a hot window to verified Parquet, deletes the hot rows only after verification, and a read helper for the cold files. Swiss/mini host only (configured in its overlay). The Nepal host is not changed unless it sets the same config section. Not the evidence tables, not raw NWP grids, not radiation / CH1-EPS / Google collectors.
depends_on: [800 M0]
blocks: []
related: [800, 803, 804, 805, 2026-12-14-mini-storage-retention, 2026-12-12-forecast-cycle-schedule, 095, 340, 344, 341]
open_decisions: [D1, D2, D3]   # see "Owner decisions" and the gates in the task graph
source: Plan 800 M2c (retention rule + monitoring). Owner decision 2026-12-15 (mini-storage plan D-B): build the cold export the architecture describes, 180-day hot window, verified before delete.
---

# Cold export of `weather_forecasts` (Plan 800 M2c; replaces mini-storage T2's design)

## Why
`weather_forecasts` is 108 GB (305 M rows, 522 cycles since 2026-07-03, one source `icon_ch2_eps`), grows 0.8 to 1.3 GB/day, and is
permanent today. The nightly dump skips its data (`config/backup.py:36`, owner 2026-12-15). The Parquet written here may therefore be the
**only copy** of old rows (D2 explains the one possible exception). `weather_hot_days` exists (`config/deployment.py:204`) but nothing reads it.
Nothing is old enough yet: the first day leaves the hot window on **2026-12-31** (2026-07-03 + 180 d; T1 confirms the earliest cycle).

## Findings (code facts, checked 2026-12-15 on this branch)

**Who reads rows older than 180 days: nobody live; two operator scripts do.**
- Live forecast path reads only the current cycle or the last days: `services/operational_inputs.py:932` (`fetch_lookback`, tail
  from the last reanalysis bucket to the window end, days), `:1779` (one `cycle_time`), `services/selected_weather_inputs.py:343`,
  `services/operational_weather_projection.py:396`, `services/track_resolution.py:469`, `services/daily_weather_cycle.py:97` (window bounded
  to `max_age_hours`), `flows/run_forecast_cycle.py:1346` (`max(cycle_time)`), `cli/deployment_smoke.py:326`. Hindcast, training and skill do
  not read this table (`flows/run_hindcast.py`, `train_models.py`, `compute_skills.py` use `historical_forcing`).
- **Breaks once cold days exist unless changed (T4):** `scripts/m3_extract_inputs.py:136` and `:167` select by `cycle_time` range with raw SQL
  (the store is bypassed, so a store-level dispatch would not help); `:343` uses `min(cycle_time)` as "archive start", which would silently
  become the hot-window start. With a daily sweep, M3's lookback start (2026-07-01) is cold from 2026-12-31 and its whole window (from 2026-07-10)
  from 2027-01-07. Plan 803 gate 4 (window from 2026-09-01, lookback from 08-24) is cold from 2027-02-20 and wholly cold by 2027-05-29.
  `scripts/subdaily_shadow_run.py:583` and `scripts/nepal_forcing_run.py:158` read one current cycle: unaffected.
- The architecture promises transparent hot/cold dispatch in `WeatherForecastStore` (`architecture-context.md` § Storage details). No live
  consumer needs it, so it is **not built**; a read helper is (T4). The architecture text is amended in T7.

**No weather row is evidence-linked, so deletion is not blocked and the six-year floor is not touched.** Nothing references
`weather_forecasts` by foreign key (only `station_id -> stations`, `db/metadata.py:893-899`) and no trigger sits on it. Evidence stores the
**consumed value itself**, not a pointer (`types/forecast_lineage.py:113-135`), inside `forecast_evidence_blobs`. The only coupling is an
**insert-time** check (`alembic/versions/0069_forecast_data_use.py:47, 241`, AFTER INSERT on `forecasts`, skipped for `data_use = 'standard'`):
a future replay inserting forecasts that cite 180-day-old rows would need the cold reader first. `0089` downgrade only counts rows.

**Access path (the central cost).** All four indexes lead with `station_id`: the primary key on `id`, and the three of `db/metadata.py:928-951`
(`(station_id, nwp_source, cycle_time, valid_time)`, `(station_id, nwp_source, valid_time, cycle_time DESC)`, and the natural-key unique index).
PostgreSQL 16 has no skip scan, so **any query filtered on `cycle_time` alone is a full scan of 108 to 250 GB**: selecting a day, `DELETE ... WHERE
cycle_time` range, "are rows left?" checks, and listing eligible days. Every query in this plan is therefore **per `(station_id, nwp_source)`**
with a `cycle_time` range, which uses the first index; stations come from `stations` (the FK guarantees it covers every row), sources from config.

**Privileges.** `sapphire_worker` has SELECT and INSERT only on `weather_forecasts` (`docker/bootstrap-roles.sql:709`); nobody can delete. The
sweep needs its own role (D3). `VACUUM` is owner-only in PostgreSQL 16, so the sweep does not call it.

**M2c leftovers.** *Staleness alert already exists:* `flows/run_forecast_cycle.py:1326-1385` writes a CRITICAL `NWP_DELIVERY` record and
`nwp.grid_stale` when the newest cycle is older than `expected_delivery_offset_hours * 6 h` (`config.toml:649`). It checks only the newest cycle;
the manifests record distinct cycles per day (expected 4) and the sweep warns below that, the cheap hole check. **Out of scope:** radiation (no
candidate model uses it; sub-daily checkpoint takes P and T2m only, Plan 800 M0 item 2); CH1-EPS (only if M3 shows the short horizon matters);
Google collector (GRRR ends 2025-12-31 and never overlaps the BAFU archive).

## Design

**D-cfg. Per-deployment, off by default (Nepal untouched).** Section `[weather_cold_export]` (`hot_days: int >= 14`, `nwp_sources: non-empty
list[str]`, `cold_root: Path = /data/cold`), frozen pydantic like `config/backup.py`; `DeploymentConfig.weather_cold_export: ... | None = None`.
`weather_hot_days` is **not** reused (its 180 default applies everywhere and would switch the sweep on in Nepal). Rows of a source not listed are
never exported and never deleted. Absent section: log `weather_cold_export.not_configured` and return. The deployment is registered only when
`SCHEDULE_COLD_EXPORT_WEATHER` is set (as `register_deployments.py:82-96`). `mac-mini.toml` sets `hot_days = 180`; `deployment_profile.py` lists the
section as nested (like `:216`). No Alembic migration, no change to the hot table or live readers.

**D-unit and layout.** Unit = (source, UTC cycle date). Eligible when `date + hot_days < today_utc` (strict). Parts:
`<cold_root>/weather_forecasts/<nwp_source>/<yyyy>/<yyyy-mm-dd>.parquet` (part 0) and `<yyyy-mm-dd>.late-N.parquet` (append-only parts, N = 1, 2...),
each with `<part>.manifest.json`: row count, order-independent digest, per-station counts, file sha256, distinct cycles, schema version, written-at,
and a `manifest_sha256` over its own body. Columns and order equal the hot table (id as 16-byte binary, UTC microsecond timestamps, float64
value), zstd, sorted in Polars by (station_id, parameter, member_id, cycle_time, valid_time) with row groups per station. This differs from the
architecture's `{station_code}/{year}/{parameter}` path (an append-only sweep cannot extend files that stay static); amended in T7.

**D-digest (order-independent, collation-free).** Per row, the first 16 bytes of SHA-256 over a length-prefixed canonical form of every column
read as an integer; digest = (row count, sum of those integers mod 2^128). It is **one Python/Arrow function applied identically to the database batches and to the re-read file frames** (never SQL), so there is no second implementation to drift. Fixed encoding, specified in T3: `member_id` and `band_id` NULL carry their own tag byte (distinct from -1 and 0), floats are the IEEE-754 bit pattern (NaN payload and `-0.0` kept as stored), timestamps are int64 UTC microseconds, UUIDs 16 bytes, text UTF-8 with a length prefix. No `ORDER BY` anywhere (a database text sort and a
Polars byte sort disagree; order is irrelevant here). Applied to the database rows and to a fresh re-read of each file. Tests: a changed value, a dropped
row, a duplicated row and a swapped member each change it.

**D-sweep (idempotent; state derived from files and rows; no new table).** Run: preflight, verify existing parts, then days oldest-first, at most
`max_days_per_run` (default 7; **failed days do not count toward it**, so a bad day cannot starve later ones). The next day to process is the earliest `min(cycle_time)` over (station, source) index probes at or after the previous day
(never a scan). Per (source, day), one `REPEATABLE READ` transaction:
1. **Read** the day's rows per station (index range query, Arrow/Polars batches of at most 100 k rows; no `ORDER BY`). A day of 2.3 M rows is
   about 0.2 to 0.4 GB columnar, buffered once (Polars has no incremental Parquet writer; the worker gets `mem_limit: 2g`, and a day above 6 M rows is a
   **per-day failure** (below), never a run abort and never an out-of-memory kill; if real days exceed it, the same day is split into station-group parts using the `late-N` part
   mechanism, decided from T1/T3 peak-memory numbers, and `pyarrow` is added only if needed).
2. **Classify** each hot row against the committed parts of that day (ids from their files): id present and every column equal = already exported
   (a crash left it); id absent = new; same natural key but different values = conflict. A conflict fails the day (below).
3. **Export** the new rows (part 0 if the day has none, else `late-N`): write `<part>.parquet.tmp`, **fsync the file**, rename, **fsync the directory**,
   re-read the renamed file and compare count and digest with the database side; then write the manifest as `.tmp`, **fsync**, rename, fsync the directory.
   A manifest that does not parse or fails its own `manifest_sha256` does not exist (uncommitted: the part is redone). The re-read proves the bytes,
   fsync proves durability on the volume before any delete.
4. **Delete** per station, scoped `station_id = s AND nwp_source = src AND cycle_time >= d AND cycle_time < d+1 day`. The summed rowcount must equal
   the number of rows read in step 1 (and each station's must equal its own); **a mismatch rolls the transaction back before commit.** Then commit.
5. Rows inserted after the snapshot survive and are exported as a `late-N` part on a later run (a straggler never blocks anything). A "none left"
   query is informational only.

**Failure isolation.** A day that fails (conflict, mismatch, corrupt part, I/O error) is rolled back, logged `weather_cold_export.day_failed`, **skipped, and the
run continues with later days**; at the end the run writes a CRITICAL pipeline-health record (new `PipelineCheckType.COLD_EXPORT`; `check_type` is a plain
text column, so no migration) and fails the Prefect run. **Every run writes a record, including one with nothing eligible** (OK, with the oldest un-exported day), or the 36 h silence rule below would fire falsely. T5 adds a watchdog check on it:
`ops/watchdog.py:846-952` is the forecast-freshness probe, not a template to reuse blindly; a new check needs its own probe, state, hysteresis and notification plumbing like the existing
ones (listed in T5): a CRITICAL record, or no record for 36 h, alerts. A failing run nobody watches is the
failure this prevents. Preflight (any failure aborts the run, nothing written): the **sentinel file `<cold_root>/.sapphire_cold_volume`** exists (created
once by the operator on the mounted volume, never by the sweep, so an unmounted path in the container's writable layer cannot pass), and at least 50 GiB is free on it
and on the database volume. Start of run: sha256 of every existing part against its manifest; a mismatch fails that day only, and a day with a bad part is never
deleted from. `--dry-run`: same selection and reads, encodes in memory, prints per day rows, estimated bytes and seconds; writes no file, issues no DELETE; its
`dry_run_hot_days` override works only in dry-run (so the sweep can be rehearsed on a recent day before the calendar date).

**Reclaim: delete-and-reuse, no schema change (recommended).**

| Option | Extra disk | Locks and cycle impact | Cost / risk |
|---|---|---|---|
| **A. Per-day DELETE, autovacuum reuses the space** | none | row locks on old rows; ROW EXCLUSIVE like the cycle's INSERT; no reader blocked; IO contention only | The file never shrinks; it plateaus at about 181 days of data. Four indexes (PK on a random UUID plus three) are vacuumed. Nothing is unlinked, so the 12-15 held-open-file leak cannot occur. |
| B. Partition by cycle month, drop partitions | about 2x table plus WAL for a one-off conversion | PK becomes (id, cycle_time); short exclusive swap with the cycle paused | Risky 108 GB live conversion, schema change for every deployment, a missing partition fails the cycle's insert. |
| C. `VACUUM FULL` planned window | about the remaining hot size | ACCESS EXCLUSIVE for the whole rewrite (estimated 1 to 3 h) | Recurring downtime; `pg_repack` is not in the image. |

**Run daily, not monthly.** One monthly run would delete about 70 M rows: with the default `maintenance_work_mem` of 64 MB (about 11 M dead row
pointers per pass) that is at least 7 passes over four indexes, with `max_wal_size` at its 1 GB default forcing checkpoints. A daily run (cron
`20 4 * * *`, `max_days_per_run = 7`) deletes about 2.3 M rows in steady state (one pass), notices a failure within a day, and gives a plateau of 181 days:
**about 150 GB at 0.83 GB/day, about 235 GB at the recent 1.3 GB/day** (2.34 M rows/day, 584 k per cycle x 4, at the measured 354 B/row). Without deletes the file
would keep growing; with the sweep it flattens from the first run: the archive starts 2026-07-03, so on 2026-12-31 only one day is eligible and each later run exports about one more (no backlog; a manual large run
would need `autovacuum_work_mem` raised, a one-off server setting). Operator step, owner role: `ALTER TABLE weather_forecasts SET (autovacuum_vacuum_scale_factor = 0.01)`
(the default 0.2 means 60 M dead rows first). Host free space is about 2.2 TiB, so the plateau is affordable; whether the Docker VM image gives freed blocks back to
macOS is unverified (T1). Slot 04:20 UTC is after the 02:00 dump (90 to 105 min, 4 h ceiling), before the 06:00 weather-history ingest, clear of the 00/06/12/18 cycles
and the planned 03:30/09:30/15:30/21:30 ones (2026-12-12 plan; T1 rechecks which is live); the sweep is IO only, so an overlap is harmless.

**Where the Parquet lives.** New **named volume `weather_cold`** at `/data/cold` (the architecture's `cold_storage`, never created in compose), not a host bind
mount (12-15 finding: deleted files on a bind-mounted host folder stay held by the VM process). The sweep never deletes a large file: finished parts are immutable,
only an uncommitted part of about 60 MB is ever removed, and the row deletions happen inside Postgres. `rw` on the archive worker, `ro` on the default worker (M3/805
readers). **Size (estimate; T1 dry-run measures):** about 25 B/row zstd (16 B of it the random id) = about 58 MB/day, 21 GB/year, 8 GB for the 305 M rows now.

**Read-back (T4).** `store/weather_cold.py`: `read_cold_weather_forecasts(cold_root, nwp_source, cycle_from, cycle_to, station_ids=None, parameters=None,
member_ids=None) -> pl.DataFrame` (hot column names; pushdown on station), `cold_cycle_bounds(...)`, `verify_cold_files(...)`. **Readers combine cold first, then hot,
and drop duplicates on the natural key** (earliest part wins): a sweep that commits between the two reads then makes a row appear in both, never in neither.
`m3_extract_inputs.py` (3 sites) and the Plan 803 gate-4 reader use it; "archive start" is `min(cold, hot)`. `WeatherForecastStore` and the live path stay unchanged.

**Worker and role (D3).** A full `prefect-worker-archive` service stanza in `docker-compose.macmini.yml` (the backup worker lives in the base file, so an overlay
cannot extend it: copy its hardening, `mem_limit: 2g`, `read_only`, tmpfs, caps, secrets, logging), pool `archive`, mounting `weather_cold` rw. Role
`sapphire_archive`: NOLOGIN, `SELECT, DELETE ON weather_forecasts`, `SELECT ON stations`, and exactly two grants for the health record (as `sapphire_worker` has at `bootstrap-roles.sql:722` and `:638-641`): `INSERT ON pipeline_health` and `USAGE` on its BIGSERIAL sequence; nothing else; LOGIN and a host-only password file enabled by the operator
(the `sapphire_publication_health` pattern, `bootstrap-roles.sql:320-332`).

## Tasks
- **T1 Measure (read-only on the mini; needs the owner's approval of read-only queries).** Table and **each of the four indexes' sizes**, dead tuples, rows per
  cycle and per station-day; **`EXPLAIN (ANALYZE, BUFFERS)` of the per-station day SELECT, the per-station day DELETE (in a rolled-back transaction) and the per-station
  `min(cycle_time)` probe, and the real seconds for one whole day**. If any plan scans the table, or a day takes more than 30 minutes, stop and redesign the access path before
  T3 (an extra index on `cycle_time` is the fallback; a BRIN index is not, because row reuse after deletes destroys the physical order it relies on). Also: autovacuum
  settings and last runs, `maintenance_work_mem`, `max_wal_size`; free space inside the VM versus the host; one day encoded in memory (bytes per row, peak memory); whether
  `max(cycle_time)` per source (each cycle) uses an index; which cycle cron is live; **whether the mini runs the protected evidence backup (Plan 341/344), whether it succeeds
  with its fixed 1800 s `pg_dump` timeout (`ops/evidence_backup_worker.py:196`), and whether its dumps contain `weather_forecasts` data** (it uses no exclusions). **Gate:** numbers
  written into this plan; estimates above replaced.
- **T2 Config.** Model, section, `deployment_profile.py`, `docs/spec/config-reference.toml`, `docs/spec/types-and-protocols.md`, overlay. Tests: absent = `None`; `hot_days < 14`, empty
  `nwp_sources`, unknown keys rejected; the Nepal overlay loads unchanged.
- **T3 Sweep core** (`services/weather_cold_export.py`, codec, digest, manifest; port `WeatherDayStore` with in-memory fake and Postgres implementation; injected clock). Tests with the fake:
  dry-run writes nothing; happy path; killed after `.tmp`, after rename, after a torn manifest, after the manifest, after delete (each rerun converges; no double export, no early delete);
  a second source on the same day is neither exported nor deleted; DELETE rowcount mismatch rolls back (nothing lost); a straggler row after export becomes `late-1` and is verified; a
  conflict skips that day while later days still run and the run fails at the end; a corrupt part stops deletes for its day; digest sensitivity; hot-window boundary day; unmounted/sentinel-less
  path aborts; space preflight; an oversized day fails only that day and does not count toward `max_days_per_run`; a run with nothing eligible writes an OK record; digest round-trip tests exactly the encoding
  above (NULL vs -1/0 for member and band, NaN, -0.0, microsecond timestamps, UUID bytes), through the real Parquet write and re-read.
- **T4 Read-back** as above; tests: round trip bit-exact (NULL member and band); cold-then-hot dedupe when a sweep commits between the reads; pushdown; `cold_cycle_bounds`. **Must land before the
  first non-dry run.**
- **T5 Flow and plumbing.** `flows/weather_cold_export.py`; env-gated `DeploymentSpec`; `PipelineCheckType.COLD_EXPORT` plus the **watchdog check with its full plumbing** (probe that reads the latest record through the API like the existing ones, state/hysteresis so one bad day alerts once and recovery clears it, notification path, config thresholds, and unit tests for CRITICAL, 36 h silence, a nothing-eligible OK run, and recovery); volume and full worker stanza; `bootstrap-roles.sql`: the
  role must be added to **every hard-coded role list** (function-REVOKE loops `:368, 387, 423, 441`; lineage runtime-role checks `:459, 493, 516, 528, 560`; the final `GRANT CONNECT` list `:1578`
  after `REVOKE CONNECT FROM PUBLIC`; `GRANT USAGE ON SCHEMA public`; the DROP OWNED / REVOKE ALL convergence block `:800-827`), verified by `tests/integration/db/test_sapphire_connect_matrix.py`
  extended to the new role; the two health-record grants (`INSERT ON pipeline_health`, sequence `USAGE`) and nothing wider; `docs/standards/security.md:888` (`/data/cold` becomes read-write for `prefect-worker-archive`, read-only elsewhere; it names a `prefect-worker-ops` that does not exist in compose);
  `cicd.md` (volume, worker, role, runbook, autovacuum step, sentinel creation) and `orchestration.md`. Backup of the cold folder is documented **as decided in D2**, not assumed. Tests: no deployment without
  the env var; compose structure test like `tests/unit/deploy/test_compose_backup_pool.py`.
- **T6 Integration (testcontainer PostGIS).** Seed 3 stations x 2 sources x 3 cycle days plus a straggler; run with a fixed clock; assert files, manifests, digest, other days and the other source intact,
  second run no-op, read-back equal, `EXPLAIN` of the day query uses the station index (the seed is large enough for the planner to prefer it, or the test sets `enable_seqscan = off` and says so); role test (`sapphire_archive` deletes only from `weather_forecasts`, can insert a `pipeline_health` row using its sequence, and nothing else; `sapphire_worker` still cannot); a cycle-style INSERT
  during a sweep is not blocked. **T1 to T7 have no calendar dependence: nothing is eligible on the mini before 2026-12-31, so this and the dry-run override are the rehearsal.**
- **T7 Docs and gates.** `architecture-context.md` (weather row and § Storage details), mini-storage plan T2 pointer, Plan 800 M2c result, patch bump, full suite, `ruff`, `pyright`; one independent review
  (data-deletion and DB-privilege risk).
- **T8 Deploy and prove (orchestrator, staging mini only; after READY and merge; the first real run is on or after 2026-12-31).** Create volume, sentinel, role; autovacuum setting; `--dry-run` with the override on a
  recent day; then a real run with `max_days_per_run = 3`, confirm cycles kept running; then the daily schedule. **30 days after the first real run:** table size within +/-3 % over 14 days, one cold day compared with
  the M3 input bundle extracted before the sweep, `verify_cold_files` clean, free space re-measured into the mini-storage plan.

```json
{ "D1": [], "D2": [], "D3": [], "T1": [],
  "T2": ["T1"], "T3": ["T1", "D1"], "T4": ["T3"], "T5": ["T2", "T3", "D3"], "T6": ["T3", "T5"],
  "T7": ["T4", "T5", "T6"], "T8": ["T7", "D2"] }
```
(D1 reclaim choice shapes T3, D3 worker/role choice shapes T5, D2 backup answer gates the first real run.)

## Exit gate
T1 numbers recorded and the access path proven index-only; dry run printed; tests green; first real run exports and deletes whole verified days with the forecast cycles unaffected; a failing day alerts within 36 h; 30 days
30 days after the first real run the table is flat and the cold folder verifies. Nepal: no deployment, worker or behaviour change (tests in T2/T5).

## Risks
- **Possibly the only copy, on the same disk.** The nightly dump skips the table. The protected evidence backup (`ops/evidence_backup_worker.py:196`, plain `pg_dump --format=custom`, no exclusions) would contain it if the mini
  runs it, but those dumps are periodic and pruned; do not rely on them. A disk failure or Docker VM reset otherwise loses all rows older than 180 days. Verification guards bad writes, not loss (D2).
- A full-table-scan access path would make the sweep unusable and load the live database; T1 gates it.
- Docker VM free space: a named volume lives in the VM image; freed blocks may not return to the host (unverified; T1).
- M3/805/803 readers: raw SQL against old cycles breaks silently once cold days exist. T4 is a hard gate before the first real run.
- Autovacuum lag leaves growth longer before the plateau; the operator setting and the T8 gate cover it. WAL and IO load are estimates.
- Cold volume not mounted: the sentinel preflight aborts before any write or delete.
- `weather_hot_days` stays in config but is not used for this table; documented in T7. Cold-to-delete at `max_retention_days` is not built (cold files are kept permanently).

## Owner decisions (plain language; recommendation first)
- **D1. Is "the table stops growing" enough, or must disk space go back to the operating system?** Recommendation: enough. The table keeps its size and reuses freed space; giving it back needs a risky one-time conversion or hours of downtime, and the Mac mini has about 2.2 TiB free.
- **D2. Where should a second copy of the old weather data live?** The nightly backup skips it and the backup disk is missing, so the new files may be the only copy, on the same disk as the database. A fuller evidence backup might hold a copy; we check that first (T1). Recommendation: copy the cold folder to a second place regularly (add only, never delete) as soon as one exists (about 8 GB now, 60 MB a day); until then accept the risk, as for the evidence tables.
- **D3. A small dedicated worker and database role for the sweep, or widen the existing worker?** Recommendation: dedicated. The role may delete only from this one table and the forecast worker (which runs model code) stays unable to delete anything. The cost is one more container, a password file you enable by hand, and edits to the access-control script.
