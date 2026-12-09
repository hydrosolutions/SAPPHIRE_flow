# Native provisional rating discharge

The opt-in native rating channel is separate from observations and from protected
expired-rating test discharge. It never certifies measured discharge or changes
source QC. Default deployment configuration has no provisional rating bindings.

## Rating admission

Use the existing DHM delivery command with `ratings-only --manifest FILE --tenant
chwrr`; `--dry-run` rolls back the real transaction. A JSON manifest contains
`deliveries`, each with `delivery_id`, `delivered_on` (ISO date), and `files`.
Each file has `station_code`, `network` (`dhm`), `path` (relative to the manifest
or an operator-local absolute path), and the original byte `sha256`.

Admission stores immutable originals and hashes, resolves existing tenant-owned
stations, and inserts only numerically valid blocks from the newest delivery.
It never creates stations, changes measured observations, or runs reprocessing.
Older originals remain provenance. Same-delivery content conflicts refuse.

Selection uses the original newest file's latest eligible start, before checking
block validity. Invalid or tied historical blocks hold conversion; they never
cause fallback to a previous block or delivery. Both approved Nepal deliveries
contain 23 files for 21 stations. Their 21 newest blocks validate. Twenty older
blocks across five October files fail numerical validation; originals remain
unchanged and validation outcomes are audited. No point repair is applied.

### Dated rating selection

A gauge can opt in with `dated_selection = true` and a documented
`native_level_step_minutes` in its `provisional_ratings` entry. Set
`native_level_phase_minutes` to the offset within that interval in UTC when
readings fall off the on-the-hour grid. For example, hourly readings at
`:45` use phase `45`. Use the
station's configured civil timezone for dated deliveries. The inclusive end
date remains valid until the next local midnight. The opt-in is off by default.

1. Upgrade every process that reads or imports native ratings to a version that
   supports pinned baselines before admitting candidate files. Use the opted-in
   overlay for the owner command first. In the scoped DHM import command, run
   `rating-selection --tenant chwrr --station CODE --event-id UUID --authority NOTE pin`
   as the database owner. It pins the file currently selected by the legacy
   path and the exact reference in the station binding. The baseline's
   historical cutoff uses the evidence timestamps already available for its
   file, block and binding. Archived blocks without approval are candidates.
2. Enable the dated reader for the gauge and compare its eligible results and
   held periods with the pinned legacy reader. The upgraded legacy reader also
   honors the pin. Repeat this check before admitting files on any running
   deployment. A pre-upgrade worker still reads the newest original and must
   keep running only while the original legacy delivery is the latest file.
3. Run `ratings-only --manifest FILE --tenant chwrr --candidates` after the
   readback. Candidate admission requires the station pin and validates every
   supplied delivery. The validation audit records the file UUID and the IDs
   of its validated blocks. The operator may use `--dry-run` to roll back
   the command. Admitting either older or newer files leaves both readers
   pinned until an explicit dated approval. Candidate blocks are outside
   ordinary rating lookup and threshold selection.
4. Use `rating-selection` with the same station, a new event ID and the
   evidence authority, followed by `approve --file-id UUID --reference-id UUID`.
   The command accepts `--reference FILE` instead of the reference ID to
   record the exact owner-approved reference JSON in the same transaction.
   Add `--preliminary` for a provisionally approved block, and
   `--supersedes UUID` when the successor takes precedence in an overlap.
   Approvals apply at the actual approval/recording time. Use `withdraw
   --target-id UUID` to withdraw an approval. The prior approved curve can
   then apply again. The register retains the original evidence and issued
   forecast history.

Use `accepted_source_periods` on the gauge binding to describe physically
compatible sources for operational discharge. The declaration format matches
the hindcast source periods and identifies the source, method, interval grid,
label, station and evidence. List the sources in the order to use when more
than one eligible source supplies a whole period. For replay, pass the exact
support and the existing recorded or retrospective availability policy in the
hindcast inputs. A delivered daily value can fill a compatible daily request
and leaves subdaily requests open. Preliminary daily inputs require usable
stage-derived support at every point of the declared native sampling grid.
Hindcast source priority applies after the availability check at each issue.
When no accepted source covers the day, a day with insufficient support or an
unresolved rating stays missing and goes to the model's existing input gate.
The lineage names each consumed frozen sample, including multiple curve
selections on days that cross a validity boundary. The existing sample-based
support warning remains even when the declared sampling schedule is complete.

Run a bounded explicit backfill to apply a newly approved selection to
retained source versions. Before it records the matching conversion, those
now-selected rating gaps report `backfill_required`. The existing ingest
backfill parameters select the gauges and the retained time range, up to 366
days. The six-hour reconciliation audit records the backfill intent and
chunk range. Ordinary reconciliation can derive
newly registered source versions within its usual bounded window. Dated reads
take the last native version known by the cutoff and use only the matching
conversion that had already been recorded. To roll back after candidate
admission, use a worker image that supports pinned baselines or withdraw the
affected approvals. Rolling back to an earlier reader requires restoring a
pre-candidate database snapshot.

Once a dated-enabled operational assignment has all its inputs from accepted
ordinary discharge, its persistence forecast or hindcast is stored under the
ordinary purpose. A run with any consumed preliminary rating evidence keeps
the provisional purpose. The onboarding evaluation path still requires
actual preliminary input to publish a forecast.

## Reference and ingestion

`provisional_ratings` in deployment configuration scopes each explicit opt-in by
tenant, station, and model IDs. It includes an attributed exact reference binding,
source custody interval/reference and bounded `reconciliation_days` (1–366).
The native DHM adapter mapping must match that binding's endpoint and provider
station ID. Missing or mismatched bindings hold that station. A same-zero owner
assumption remains unverified; it is not extended to new files automatically.

The isolated derived store locks and rereads source/curve rows in a real
transaction. Source value/QC, delivery, reference and policy determine the retry
fingerprint. Calculation time does not. Original source and as-used evidence
cannot be deleted through cascading foreign keys. Historical derived generations
remain immutable; readers match the current generation before use.

`ingest_observations_flow` uses the same service after normal QC, including on
empty fetches. Explicit `rating_backfill_station_ids`, `rating_backfill_start`, and
`rating_backfill_end` take the no-fetch path before provider, alerts and watermark
stages. Existing QC remains as persisted; RAW/unchecked values are labeled
unassessed. Derived failures are reported separately in `rating_results` and do
not roll back genuine raw ingestion. Processing uses bounded six-hour chunks
with a 1,000-source-row ceiling per transaction.

## Native forecast channel

The forecast cycle accepts explicit `data_use=provisional_rating`. The default remains
`standard`. Scoped deployment bindings and a purpose-scoped store are required.
The current cycle uses native GROUP dispatch. Provisional inputs never read or save
standard model state and never enter daily standard attempts or alerts.
Daily conversion runs before aggregation. Accepted measured discharge takes precedence
for the whole day. Partial daily support and unassessed source QC remain visible.

Missing rating-derived discharge does not veto prediction. Daily discharge-only
models implementing the input gate receive an explicitly missing lookback when
no target history exists; the model's FI `max_nan` declaration decides admission.
Partially delivered histories retain their edges. Identity and reconciliation
holds still refuse, and precipitation/temperature requirements stay strict.
No observations or rating evidence are created for missing input slots.

An output that consumes no rating-derived discharge is stored as `standard`,
including measured-only forecasts. Completely missing discharge carries a
DEGRADED observation-input warning. Actual rating consumers retain
`provisional_rating` and their lineage. The same cycle routes successful outputs
and QC rejections to matching purpose-scoped stores; database guards are unchanged.
Consumers requesting only `provisional_rating` must also request `standard` to
see the weather-only outputs. Neither category is a claim of predictive skill.

Authenticated forecast list/detail and `data.json` accept
`data_use=provisional_rating`. They show a persistent PROVISIONAL label and persisted
input warnings. Default requests remain standard-only. Publication remains forbidden.
The bounded lineage reader only returns this new purpose; it does not grant access to
protected expired-test lineage.

Runtime bootstrap grants the worker SELECT/INSERT on the three immutable native
rating tables. It grants API/worker execution only on the purpose-filtered lineage
reader. The generic table browser excludes native source/provenance tables.
Delivery admission and reconciliation serialize through the existing tenant advisory
lock. Immutable delivery rows need no UPDATE permission or row lock.

## Bounded local validation

The local genuine-data replay admitted 23 original files for 21 stations and kept
133 water-level readings unchanged. Backfill and recurring reconciliation produced
133 immutable derived records; retries did not add records. October won the 604.5
and 647 overlaps. September supplied 447, 450, 670 and 684.
The one-day 450 aggregate was 1964.8684 m³/s. All 133 readings remained unassessed.
Expired, assumed-reference and partial-support warnings were retained. No reading
in this bounded sample required extrapolation; endpoint tests cover that path.

This proof used explicit local-only fixture bindings, not activation authority.
It did not forecast: one genuine discharge day is not a complete 30-day Q/P/T
window, and no complete future-weather fixture was available. No provider was called.

The bootstrap operator guard uses `pg_get_triggerdef` for exact WHEN-condition
comparison. Unlike `pg_get_expr`, it handles unrelated OLD/NEW trigger contexts
without relying on optimizer filter order. Missing, disabled and altered operator
conditions still withhold operator writes. Trigger-only native guards use the
migration/schema owner with a fixed catalog/temp search path and qualified objects;
PUBLIC and runtime roles have no direct EXECUTE authority.

### Reconciliation safeguards

Recurring runs cover the configured 1–366 complete UTC days and today's partial
interval in separate bounded calls. A failed binding returns a hold and does not
abort ordinary ingest. Nonfinite raw values retain tagged source evidence and
produce rejected derived records; finite siblings remain available. Missing
observations retain rejection records. Units and datum must match the native DHM
binding and reference evidence. The reference offset is applied once; native
observations are not normalized or rewritten by this channel.

Reconciliation audits report only newly inserted rows. No-op retries add no audit
row. The forecast SQL guard requires nonempty per-day fingerprints on both output
kinds. Native identity, issue time, artifact, lineage and output-curve exclusion
remain immutable. Day bounds require a complete UTC day ending by issue time, using 24 elapsed hours.

Role bootstrap restores the exact native function ACLs after `pg_restore --no-acl`
before its existing unknown-definer preflight. It does not grant direct execution
of trigger guards or relax rejection of unrelated executable definers.

Native runs do not write the standard forecast-freshness heartbeat, including
failure paths. Shared weather health and the native cycle result remain visible.

The bounded genuine-data replay uses fixture station metadata and fixture reference
bindings. It does not validate deployed metadata or authorize live activation.
Actual station units and datum bindings must be checked before activation.

When no native binding is configured, ordinary ingest does not invoke a native
reconciliation task at all, including empty-fetch runs. Explicit backfill still
requires scoped opt-ins and bounds. Enabled empty-fetch runs still reconcile.

## Explicit evaluation during station onboarding

`station_admission = "onboarding_evaluation"` on a provisional-rating binding
admits its exact station/model pairs to a `provisional_rating` group cycle while
the station remains `onboarding`. The default `operational_only` keeps the
existing behavior. This is a private operator configuration choice after owner
approval, not ordinary station promotion or a verified datum.

Admission requires native capture, an exact owner-assumed reference, metre water
levels, and the same explicit raw-onboarding provider mapping. Legacy custody
segments are not accepted for this mode. Tenant, canonical UUID, code, network
and provider identity must agree. Model assignment, artifact, weather, static
attributes, declared input requirements and QC still apply.

Keep the raw `onboarding_station_id` mapping in this mode. Collection still uses
the raw-onboarding writer exactly once, preserving bounds, cursors, pause and
unknown reference. It remains outside ordinary QC, derived observations and
alerts. Native reconciliation can use these retained unassessed captures without
refetching them. Explicit rating backfill also leaves their source QC unchanged.
Suspended/decommissioned stations are excluded, including from conversion; moving
to ordinary operational status requires removing both onboarding opt-ins.

Only outputs or rejections with actual provisional rating input are persisted
for an onboarding station. Missing or measured-only input cannot create a
standard-purpose forecast through this opt-in: the cycle reports
`onboarding_requires_provisional_rating_input` and withholds that result. Thus
enabling a station may still produce no forecast when its inputs are unavailable.
Existing operational stations retain their mixed standard/provisional output
behavior. Model state, ordinary publication and alerting remain excluded.

Roll out matching private complete binding arrays to the ingest worker, forecast
worker/provider chain and API. Arrays replace rather than append. Verify a dry
configuration load, bounded reconciliation, a forecast run, actual persisted
purpose/lineage and API reads. Removing the evaluation binding disables future
runs without deleting retained evidence. It does not withdraw existing forecasts.
