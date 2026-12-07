---
status: DRAFT
created: 2026-12-07
---

# Latest BIPAD water levels for the Nepal replay

This updates the [2020–2026 replay](2026-12-07-nepal-2020-2026-replay.md).
Historical capture collides with about 1.23 million BIPAD-tagged readings
at 18 gauges. Use the latest provider reading at each gauge and measurement
timestamp without point-by-point review. Keep the earlier deliveries intact.

## Freeze the replay source

Use the existing bounded DHM adapter and verified provider station mapping.
Retain accepted response pages after the adapter's existing bounds and identity
checks. Store them once in the restricted replay archive with the request
window, retrieval timestamp, provider identity and content hash. Choose the
latest successful capture for each point at an explicit cutoff. If one capture
contains conflicting values with no provider revision order, hold that point
automatically. Empty and failed requests do not withdraw any earlier values.
Freeze the selected source and its revision per replay generation. A change in
provenance creates a new generation even when the rounded discharge agrees.
Handle this in the archive path before the existing historical fetch collapses
duplicate timestamps. Preserve routine polling behavior.

Use explicit retrospective closure for reconstructed model inputs, a separate
rating reconstruction cutoff and an independently frozen verification reference.
Keep physical period close and actual capture time in the evidence. Use these
cutoffs and policies in provisional evaluation and generation identities,
including when the weather comes from an original forecast cycle.

## Convert and retain daily values

Use the applicable historical block in the admitted rating delivery, exact
gauge binding and existing provisional conversion rules for each reading.
Retain conversion failures and partial daily support as summary counts. No
per-point review is required. Use the daily model's existing 18:00 UTC START
grid and mean discharge aggregation over the converted samples.
Keep the existing Nepal-local-midnight rating-block validity and hold missing
or ambiguous blocks. Test a block change and rejected or extrapolated readings.

Keep one compact binary full-precision value per gauge and day for scoring.
Export daily discharge at two decimal places in cubic metres per second. Keep a
manifest linking the daily inputs to raw capture hashes, the curve snapshot and
conversion policy, and record sample support and rejection counts. Test one
restore and rebuild before bulk conversion. Retain source water levels so a
subdaily model can regenerate discharge when needed.

## Connect the evaluation

Start with Devghat and Turkeghat for a two-day sample. Check current provider
mapping, historical curve, counts, daily labels and precision. Compare against
the existing conversion-and-aggregation path on an overlapping qualified
slice. Exercise a corrected provider reading, retry with the same snapshot
and verify that a source gap remains visible.

The staging scratch canary fetched 235 Devghat and 256 Turkeghat readings
covering 1 September 2026 18:00 UTC through 3 September 2026 18:00 UTC.
All 491 converted within their rating ranges and produced four daily values.
All four matched the earlier delivery at the export precision and sample count.
The canary kept the provider receipt and source and curve hashes separately
from the rounded daily output. It did not write observations or forecasts.

Reuse the existing model and ForecastInterface. Add a replay-only archive
reader at the provisional hindcast and verification boundaries. Both callers
should check the same immutable daily manifest, with tenant and gauge scope and
an explicit provisional evaluation identity and archive evidence type.
Preserve the existing native reader and its required per-sample captures.
Test the two-day conversion first,
then run persistence end to end on a window with qualified input and verification
support. Check retries, value-neutral revisions with different provenance,
reviewer readback and out-of-scope station denial. SE CMAL additionally needs
its declared 365-day lookback.

Scalar skill can be evaluated before the threshold publisher supports
provisional references. Bulk threshold publication depends on that separate
change and reviewer readback.

```json
{"phases":[{"id":"freeze-source","depends_on":[]},{"id":"verify-daily-conversion","depends_on":["freeze-source"]},{"id":"integrate-provisional-replay","depends_on":["verify-daily-conversion"]},{"id":"run-bounded-replay","depends_on":["integrate-provisional-replay"]}]}
```
