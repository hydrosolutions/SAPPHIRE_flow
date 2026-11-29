# Provisional raw water levels during station onboarding

status: READY

Owner: Nepal orchestrator. Branch: `feat/nepal-onboarding-raw-levels-20261129`.

## Outcome and limits

Collect raw DHM water levels for explicitly selected existing onboarding stations
without changing their historical identity/basin. Owner approved the explicit raw
collection opt-in on 2026-11-29 and subsequently approved assuming the historical
gauge zero and using the latest available rating table for all four stations.
Record that authority as owner-assumed, not independently verified. Implement and
review locally, hold code at PR for owner merge, then prepare the exact host
activation. Preserve existing forecast/promotion gates; no NHS server changes.

Owner-selected provisional mappings: 450 → BIPAD 25 (series 4140, River Watch
265, Devghat); 445 → BIPAD 100 (series 3572, Aarughat; River Watch ID unknown);
280 → BIPAD 104 (series 691, Chisapani); 695 → BIPAD 58 (series 1508,
"Saptakoshi at Chatara (old)"). Retain the provider's installation label; both
additional feeds were reporting on 2026-11-29. Do not infer River Watch IDs.
Exclude Narayanghat Bridge: BIPAD 106 / series 3701 / River Watch 241.
Native captures retain their unknown reference. For provisional conversion, use
the existing owner-assumed-same-zero evidence type with operator Beatrice Marti,
the exact feed/curve mapping and this approval. NHS confirmation of installation,
datum and rating applicability remains pending and does not block the approved
MVP assumption. Operational provider coordinates are evidence,
not replacements for historical station coordinates. Arughat remains stale.
The owner identifies the September 2026 station-priorities workbook as the source
for 280/104 and 695/58 and reports that NHW returned additional gauge data after
receiving it. Record this review history separately from the subsequent explicit owner
gauge-zero/latest-rating approval. Direct workbook reading is currently denied by macOS; its contents have
not been independently verified. Live provider metadata confirms names/series.

## Existing behavior

`DhmAdapter` already bounds polling to seven days, paces requests at least five
seconds apart, caps pages/bytes/time, validates station IDs and continuation URLs,
ignores count, rejects repeated pages, deduplicates timestamps and parses aware
provider timestamps once to UTC. Reuse it unchanged unless tests reveal a defect.
`ingest_observations_flow` currently admits only operational stations. Existing
`NativeCaptureScope` and `dispatch_native_captures` preserve provider/request/value
provenance without requiring a rating. Routine QC recovery currently applies to
rating bindings; capture-only recovery requires separate explicit bounds.

## Phases

1. Configuration and admission: add optional `onboarding_station_id` to a DHM
   binding. Absence preserves current behavior. Parse UUID at the boundary and
   require an exact existing station UUID/network/code match, ONBOARDING river,
   measured water_level and compatible existing units/reference. Reject duplicate
   opt-in UUIDs/provider identity aliases and conflicts with configured provisional
   rating bindings before requests. Never infer admission from a name or DHM code
   alone. Suspended/decommissioned stations remain excluded; pause still wins.
2. Capture-only flow: reuse the existing shared DHM request budget and cursor path.
   Create `NativeCaptureScope` from the selected station tenant and binding. Require
   the native capture writer before fetching. Include these scopes only in capture
   dispatch, not operational rating recovery. Exclude their observations from the
   generic storage fallback, QC/recovery, calculated-discharge inputs and alerts.
   Retain RAW status, original measurement time and unknown reference. Fail closed
   on unexpected non-water-level rows. Add explicit raw-onboarding station IDs to
   fetch health; do not advance measurement freshness on an empty poll. Existing
   operational ingest, ratings, forecasting and other provider selection stay intact.
3. Nepal preparation/docs: add an append-only example, not a two-row deployment
   overlay (binding arrays replace). Preserve the 17 existing bindings and add four. Record
   proposed 445 measured-parameter addition and verify 450 units/metadata at deploy
   time. No duplicate station, coordinate overwrite, status or forecast-target
   change. Keep the NHS-pending mapping evidence and provider snapshot privately.
   Document that raw storage alone does not enable the usual QC-passed dashboard
   view or persistence. Any old Arughat history import is a separate bounded action;
   routine polling must not redownload it.
4. Provisional rating preparation: inventory the newest delivered file and latest
   eligible block for each station; freeze its exact identity and preserve validity.
   Reuse `OwnerAssumedZeroReference`, native captures and the existing provisional
   rating service rather than changing conversion semantics. Keep the initial
   onboarding raw-collection path separate from configured operational ratings.
   Missing tables remain a specific hold, not an invented curve. A future table or
   ambiguous newest delivery is not selected silently. Expiry and any range warnings
   remain visible under the existing provisional policy; no ordinary discharge is
   fabricated or relabelled. Prepare an exact activation receipt with the selected
   tables, station metadata and opt-ins before host writes. Forecast activation
   still requires current usable inputs; stale Arughat does not become current.
5. Verification and handoff: test strict config and identity admission, default
   unchanged behavior, pause/status exclusions, real adapter with fake HTTP for
   IDs 25/100/104/58 and aware timestamps, huge count/empty/repeated pages, repeat ingestion
   and RAW provenance preservation, no ratings/alerts/forecasts, mixed operational
   batch preservation, writer failure with no generic fallback. Run relevant unit
   and native-capture integration tests, lint/types, independent patch review and
   full CI. Hold at PR for owner merge. Apply only reviewed, owner-authorized host
   changes in a later activation; do not change other station bindings or schedules.

```json
{"phases":[{"id":"P1","depends_on":[]},{"id":"P2","depends_on":["P1"]},{"id":"P3","depends_on":["P2"]},{"id":"P4","depends_on":["P3"]},{"id":"P5","depends_on":["P4"]}]}
```

## Acceptance evidence

Read-only provider checks on 2026-11-29 verified metadata and actual observations:
Devghat 89 rows in the queried day, latest 16:20 NPT; Arughat 42 rows on its last
reporting day, latest 2026-10-11 08:40 NPT, and zero rows for 2026-11-28. Count
reported 9223372036854775807 on nonempty pages and was ignored. These are bounded
samples, not complete-history counts. Existing DHM adapter/config tests: 113 pass.
The added feeds returned 76 unique Chisapani readings and 31 unique Chatara
readings in the queried 2026-11-29 window, both reaching 17:10 NPT. Replaying these
responses through the current adapter preserved UTC instants and values; a second
fetch from the newest watermark returned no new readings. A local configuration
check admitted exactly 21 bindings, preserving the prior 17 and adding only the
four selected mappings. These checks do not prove future flow changes or activation.
Full review reports remain outside Git.
The mixed-ingest database test scopes its station registry and row assertions to
its own fixtures, and seeds unrelated data to guard against shared-database state.

## Independent review resolution

Claude review completed 2026-11-29; implement after the following corrections.
The orchestrator accepts these corrections and sets READY. Full report stays local.

- Keep onboarding scopes and capture dispatch separate. Include their written/failure
  counts, exclude every row for those station IDs from generic fallback, and never
  append their canonical rows to QC/derivation/alert inputs or recovery bindings.
  An unexpected parameter/source holds that station with no writes; others continue.
- Add admitted, unpaused onboarding stations after operational stations in the poll
  list; force the water-level cursor. Test repeat ingestion through the real store.
  Require a capture writer before HTTP. Scope admission uses the exact UUID, code,
  network and unknown-reference binding. UUID strings must be canonical.
- Adapter preflight must keep operational admission separate from best-effort
  onboarding work, while actual fetches retain one shared request/byte/time budget.
  Operational work comes first; optional preflight/runtime exhaustion cannot
  discard its completed results. Onboarding failures count in stations_failed and
  health, not as an exception after successful operational collection. Empty stale
  feeds retain their measurement date and are not provider failures.
- Activation must first add measured water_level and unit m to 445, preserving
  status/targets/QC thresholds, then install the four exact opt-ins. Validate all
  names/series again. Initial polling uses the existing short default lookback;
  old imported cursors remain capped at seven days. Arughat's bounded empty polls
  are accepted for the MVP. Record host budgets/schedule before activation and
  retain them; do not increase limits implicitly.
- The later operational handoff removes the raw-only opt-in before enabling the
  same station's native provisional-rating binding. It reuses retained captures,
  uses the existing bounded QC recovery/reconciliation task, and preserves its
  missing/expired/out-of-range warnings. Ordinary forecast/promotion gates remain.
  Test configuration conflict refusal and the handoff without duplicate storage.
- Series IDs and wrong-installation ID 106 are checked in the Nepal example and
  live activation evidence; the generic adapter continues validating its configured
  provider station ID. Do not hard-code Nepal series IDs into the adapter.
- Test RAW exclusion through trusted observation reads and station lifecycle gates.
  The 21-binding parser check above is pre-change config-shape evidence only.
