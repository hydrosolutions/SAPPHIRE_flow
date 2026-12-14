# October daily-discharge onboarding and skill

The October DHM source delivery contains histories for 15 gauges absent from the
ordinary observation store. This bounded command appends those original daily Q
values; it does not derive discharge from current water level. It leaves station
status, targets, assignments, ratings, water levels and September histories intact.
It is narrower than the reusable delivery-admission proposal in the November draft.

Deploy migration 0099 and matching readers **before importing**. Both September and
October are restricted deliveries. Existing reviewer/admin exceptions are unchanged;
Swiss observation/history routes still exclude restricted rows for everyone.
Use the normal limited `sapphire_operator` service, not the owner or worker role.

Keep original files and the manifest outside the checkout. The manifest is JSON:

```json
{
  "tenant": "chwrr",
  "network": "dhm",
  "delivery_id": "dhm-barkhk-2026-10-04",
  "files": [{"station_code": "445", "path": "DFL_445.txt", "sha256": "<original SHA256>"}]
}
```

Supply up to 15 unique gauge codes. Only 225, 280, 350, 404.7, 439.7, 440, 445,
550.05, 602, 602.5, 610, 620, 650, 652 and 695 are admitted. Codes stay strings.
The source header and hash must agree. Inputs are parsed before database writes.
Manifest size is limited to 64 KiB, each source to 4 MiB.

Run each station separately, first without `--apply`:

```sh
uv run python -m sapphire_flow.cli.import_dhm_discharge \
  --config /etc/sapphire/config.toml --manifest /private/dhm/manifest.json \
  --station-code 445
```

The default dry run executes the real import and QC transaction and rolls it back.
Inspect the aggregate `dhm_discharge.import_result` report, then repeat with
`--apply`. Dry runs do not retain audit entries; applied changes record original
file hash, actual delivery, operator, row counts and QC outcomes. Exact retries do
not change existing QC or add duplicate audits. Changed values, cross-delivery
collisions or a mismatch on read-back abort the station transaction. No delete or
replacement mode exists. Retain originals and the run report privately.
The database requires incoming October rows to be raw, without preassigned QC.
Empty QC flags may use SQL NULL or JSON null, matching the observation store's
serialization; populated flags or a preassigned QC version remain refused.
The report and audit retain the effective QC rule versions and thresholds, skipped
rules and isolated-day counts. An overlapping other-source discharge is refused
so the import cannot silently create duplicate verification references.

Timestamp conversion uses Nepal civil-day starts, including the historical offset.
QC is evaluated on contiguous local-day segments with uniform 24-hour spacing.
It uses configured daily DHM rules and applicable station overrides; no new ceiling
is inferred from the delivered values. Reports distinguish station range overrides
from network defaults. Gross-outlier checking is skipped without a qualified
baseline, as for September. The configured permissive daily rate rule is not a
claim of scientific validation. Unchecked, suspect and failed values remain stored
with their flags; skill calculation uses QC-passed references only.

For evaluation, call the existing `compute_skills_flow` for the exact station,
model, artifact and hindcast run, with skill generations enabled. Do not use the
six-station `qualify_discharge_targets` command. Reuse existing 2013–2019 SE CMAL
hindcasts where references overlap. Gauges 280, 445 and 695 need hindcasts first;
610's delivery ends in 2012 and requires an earlier forcing-covered period. Record
model training exposure and temporal conventions; these are retrospective
reanalysis evaluations, not archived operational performance.

Completion evidence is per gauge: imported counts and hashes, QC counts, paired
reference coverage, hindcast identity/period, score generation, and scalar/diagram
API reconciliation. Preserve undefined metrics and missing threshold support as
unavailable. API endpoints are the existing station-scoped `skill`, `skill-options`
and `skill-diagrams` routes. No new observation access is granted by scoring.

Rollback software must retain both restricted-delivery filters. Schema downgrade
refuses while October observations remain. Do not delete evidence to force it.

## Manual staff-gauge stage (GHT files)

Manual stage lands in its own restricted table `manual_stage_readings`, never in
`observations`. Run as the operator role, first without `--apply` (the dry run
executes the real transaction and rolls it back):

```sh
uv run python -m sapphire_flow.cli.import_manual_stage \
  --config /etc/sapphire/config.toml --file /private/dhm/GHT_450.txt \
  --tenant chwrr --delivery-id <unique-delivery-id> \
  --stage-reference assumed_same_as_rating --operator <handle>
```

`--stage-reference` records the GHT-to-rating datum claim (`assumed_same_as_rating`
or, once confirmed, `confirmed_same_as_rating`); stage is never transformed.
Clock times are Nepal local time and are converted to UTC. The station's rating
tables must already be imported: stage must lie within the rating's stage span plus
2 m. Re-running a delivery is a no-op; a later delivery that gives a different value
for an existing timestamp is refused unless `--supersede` is passed (the old row is
kept, marked superseded). Use `--date-format` when a file's dates differ from
`dd/Mon/yyyy`. The file must be outside the checkout; no stage values are logged.

The importer refuses until the station's rating tables are loaded (import ratings
first), because stage plausibility is judged against the rating's stage span; an
exact replay of an accepted file is exempt from that check. A duplicate timestamp
inside one file is rejected even when the values are identical. A delivery id is
immutable: re-using it with any different content is refused.
The delivery id and operator handle must be non-blank, trimmed and at most 128 characters; they are checked
before any database write so a rejected row (which PostgreSQL would log) is never sent. A replay must repeat
the original `--stage-reference`.

## CHWRR daily discharge reference (DFL files, Plan 545 M0b)

CHWRR daily discharge is the truth the models train on. To let the diagnose
endpoint compare it with discharge converted from stage, the same `DFL_<station>.txt`
files are loaded into the read-only reference table `reference_daily_discharge`.
It is not `observations`; training, QC and forecasting never read it. Run as the
operator role, first without `--apply`:

```sh
uv run python -m sapphire_flow.cli.import_reference_discharge \
  --config /etc/sapphire/config.toml --file /private/dhm/DFL_450.txt \
  --tenant chwrr --delivery-id <unique-delivery-id> --operator <handle>
```

The file name must be `DFL_<station>.txt` of the station in its title; the station
must exist. One value per station and Nepal civil day. Re-running a file is a no-op;
a file overlapping an earlier delivery adds only the new days; a file that gives a
different value for a stored day is refused and nothing is written (the table is
insert-only; correcting a stored day needs an owner decision). A delivery id is tied
to one file (its sha256), also when every day of the file was already stored. Days must be in the past and at most 100000 m3/s. The file
must be outside the checkout; no values are logged.

## Level-correction records (developer and test CLI, Plan 545 M1)

Stores a time-limited stage correction of the automatic water-level series. In
Stage 1 NOTHING applies a record: forecasting, rating conversion, training,
QC and readers ignore it. Run as the operator role; a dry run executes the real
transaction and rolls it back, `--apply` commits.

```sh
uv run python -m sapphire_flow.cli.level_corrections \
  --config /etc/sapphire/config.toml --tenant chwrr --station 450 \
  --operator <handle> [--apply] add --method constant --basis estimated_from_pairs \
  --offset-m 0.08 --range-min-m 0.4 --range-max-m 2.1 \
  --valid-from 2026-01-01T00:00:00+00:00 --fit-start ... --fit-end ... \
  --reason "<why>" --requested-by "<free text>"
```

`end --id <uuid> --valid-to <time> --reason ...` ends an open record;
`change --id <uuid> <record arguments>` ends that record where the new one starts
and adds the new one in one transaction. Nothing is edited or deleted. A
`surveyed_datum` record needs `--surveyed-by` and `--survey-date` and has no range.
The actor in the audit row is the SYSTEM with `--operator` in its detail;
`--requested-by` is free text and is NOT a verified person. `--stacks-on-proof-offset`
only records the acknowledgement; the CLI does not look up the effective offset and nothing enforces it against the
rating-reference offset in Stage 1 (that belongs to Stage 2, M2/M4a, decision 9). An end time in the past is
accepted in Stage 1. Run the CLI with the default READ COMMITTED isolation.
Intervals are half-open `[valid_from, valid_to)` and may not overlap for a station.

## Gauge zero points (operator command, gauge-link plan M2a)

Records the zero point (elevation, `assumed` or `confirmed`) of the automatic or manual gauge of one station, and the
automatic gauge's confirmed sensor-to-curve offset. Set only on the hydrologist's written instruction; put it in
`--note`. Nothing reads the values to change an output yet. Run as the operator role; dry run unless `--apply`.

```sh
uv run python -m sapphire_flow.cli.gauge_zero_points \
  --config /etc/sapphire/config.toml --tenant chwrr --station 450 \
  --operator <handle> [--apply] set --kind automatic --zero-point-masl 1234.56 \
  --status confirmed --feed-offset-m 0.04 --note "<instruction>"
```

A field left out keeps the stored value; a missing row is created `assumed`. `confirmed` needs a zero point;
`--feed-offset-m` is for `--kind automatic` only and at most 1 m either way; confirming an automatic zero point that
differs from the station's datum needs `--note`. Nothing is deleted; each change writes one audit row with the old and
new values.
