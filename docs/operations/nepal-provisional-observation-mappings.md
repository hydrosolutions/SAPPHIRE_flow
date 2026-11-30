# Nepal provisional observation mappings

The owner selected these links on 29 November 2026. Reuse existing DHM station
and basin records; provider coordinates do not replace historical coordinates.
NHS verification of installation continuity, gauge zero and rating applicability
is pending. The owner separately authorized assuming the historical gauge zero
and using the latest available rating for the MVP. Record that assumption in the
existing `OwnerAssumedZeroReference`; it is not a verified datum or numeric offset.

| DHM code | BIPAD station ID | Series | Installation | Provider coordinates (lat, lon) |
|---|---:|---:|---|---|
| 450 | 25 | 4140 | Narayani at Devghat | 27.71, 84.43 |
| 445 | 100 | 3572 | Budhi Gandaki at Aarughat | 28.046, 84.816 |
| 280 | 104 | 691 | Karnali at Chisapani | 28.65305556, 81.28694444 |
| 695 | 58 | 1508 | Saptakoshi at Chatara (old) | 26.855192, 87.152283 |

450's owner-supplied River Watch record is 265. Exclude Narayanghat Bridge
(River Watch 241, BIPAD 106, series 3701). No confirmed River Watch record ID is
available for the other three. Provider metadata is read at
`https://bipadportal.gov.np/api/v1/river-stations/{BIPAD station ID}/`; observation
queries use that same BIPAD station ID, never the DHM code or series ID.

Read-only samples on 29 November reached 16:20 NPT at Devghat and 17:10 NPT at
Chisapani and Chatara. Aarughat remained at 11 October 2026, 08:40 NPT, with an
empty recent window. These are measurement times, not retrieval times. Keep
aware timestamps and the adapter's existing UTC conversion; do not convert twice.
The provider's implausible `count` is ignored. Existing window, pagination,
no-progress, byte, request and deadline limits remain in force.

## Raw collection while onboarding

Deploy the reviewed change before configuring this opt-in. Refresh the actual
ingest worker's config chain and station metadata, not just the API worker's.
Capture the before/after config and release in a private activation receipt.

1. Resolve each existing station by tenant `chwrr`, network `dhm` and code. Check
   the exact UUID, status, measured parameters, unit and null datum. 445 currently
   needs measured `water_level` and unit `m` added before admission. Preserve its
   other metadata, status, historical data, targets and QC thresholds.
2. Preserve every existing binding. Append the four mappings above to the full
   `[[adapters.river_stations.bindings]]` array; overlays replace arrays. Each new
   entry has `network = "dhm"`, its code, `api_station_id` from the table,
   `level_reference = "unknown"`, and `onboarding_station_id` set to the exact
   existing canonical UUID. Names/series are cross-checks, never inferred IDs.
3. Confirm the native capture writer is available. Onboarding bindings must not
   overlap provisional-rating configuration. Suspended/decommissioned stations
   stay excluded; `ingest_paused` wins. No global eligibility rule changes.
4. Run normal ingest and inspect `observation_ingest_fetch` health:
   `onboarding_raw_station_ids` identifies capture-only stations;
   `onboarding_capture_failed_station_ids` and `onboarding_capture_errors` report
   storage holds when present. Operational stations poll first. The same actual
   request/byte/deadline budget governs both groups; optional preflight failures
   or exhausted budgets must not discard completed operational data.
5. Repeat ingest: the water-level cursor includes native RAW captures, unchanged
   readings do not duplicate observations, and empty polls retain measurement
   freshness. Initial collection uses the existing short default lookback; old
   cursors remain capped at seven days. No implicit history download or limit
   increase. A stale station's bounded empty polls still cost requests.

Captured rows retain RAW status, unknown level reference and request provenance.
They cannot enter generic storage fallback, routine QC recovery, calculated
discharge or observation alerts. Raw collection alone does not make forecasts,
persistence or ordinary QC-passed dashboard readings available.

## Handoff to provisional ratings

Prepare the exact owner-assumed reference for each feed and selected curve,
including delivered-file evidence, units, operator, approval date and hashes.
Select the newest unambiguous delivered table and latest eligible block using
the existing service. Do not invent a curve, select a future block for an older
measurement, extend validity dates or relabel provisional discharge as ordinary.
All four latest tables inventoried on 29 November are expired. Aarughat's last
reading (8.4314 m) also exceeds its latest table's 8 m upper endpoint; retain
expiry/range warnings under the existing provisional policy.

For owner-approved evaluation before ordinary promotion, retain
`onboarding_station_id` and use the explicit `onboarding_evaluation` admission
described in [Native provisional rating discharge](../native-provisional-rating.md#explicit-evaluation-during-station-onboarding).
Raw observations keep their QC and unknown reference; bounded reconciliation
can supply provisional inputs. Standard promotion still requires removing both
onboarding opt-ins and satisfying its normal readiness gates. The handoff must
not refetch history merely to obtain provenance or duplicate observations. Test
actual discharge inputs before claiming successful forecast activation. A stale
or empty feed remains stale or empty, and can prevent a forecast.

The owner traced 280/104 and 695/58 to the September station-priorities workbook
sent to NHW, followed by additional gauge data. Direct local workbook reading
was denied by macOS; this review history is owner-reported. It does not establish
NHS confirmation of gauge zero or rating validity.
