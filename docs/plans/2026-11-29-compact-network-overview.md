# Shared summary and compact network overview

status: READY

Tracking: #677. Base: d1e81c0da, main inspected 2026-11-29.

## Scope and contract

Extend the existing shared reader for BAFU and Nepal with
`view=full|summary|compact`, default full (today's response, not native forecast
trajectories). Reject duplicate/unknown values after authentication. Echo view
and include it in ETags. No frontend edits, Aquacast changes, model activation,
Nepal deployment or release publication. Reuse existing services and configuration.

Summary retains station identity/location, measured parameters, forecast
availability, thresholds and role-filtered datum; latest observations with original
timestamp, QC, availability and newer-failed markers; every assigned model's IDs
(including artifact), display names, parameter/purpose, availability/freshness,
issue/deadline, units, QC/input quality, provisional status, detail URL and peak
(median, same-time quartiles and time). Chart omission is explicit, not missing data.
Compact adds bounded bulk charts. No per-station fan-out or model truncation.

## Data invariants

- Preserve current shared observation source/QC selection and publication/access
  rules. Retained fields must agree across views. Legacy Swiss selection differs;
  document that difference, do not silently change it during payload optimization.
- Preserve true latest separately and all six most recent completed hourly slots
  in compact, including null/ambiguous slots, original source timestamps, QC and
  failed-reading markers. Hourly values remain last eligible readings, not means.
  Reduce only older slots within72 hours. Use24 chart slots, preserving endpoints,
  extrema and gap edges. No interpolation or gap bridging. If required anchors
  exceed budget, retain recent six and explicitly mark older chart unavailable.
  Disclose reduction/coverage. Reuse established forecast24-point reduction.
- Nepal frontend trend stays provisional and frontend-owned: nearest reference
  to latest-minus60 minutes within ±20 minutes; delta rounded to millimetres;
  rising >=0.09m, falling <=-0.09m, otherwise steady. No reference, age>180 minutes,
  newer failed reading or read error means no trend. Six recent slots preserve
  inputs even near the staleness boundary. Test full-versus-compact reference
  selection equivalence; do not claim hourly slots always contain a reference.
  Frontend explicitly confirmed its current inputs are latest plus the overview
  hourly slots, not raw observations. Preserve oldest-first order and the final six
  completed slots (indices66–71 in a zero-based72-slot array). A latest at12:10
  with only11:55 in the preceding slot must remain no-trend in both views, even
  if an unexposed raw11:08 reading exists. Keep latest_failed_at/newer_failed from
  the existing full-lookback selection, never recompute from reduced slots.
- Derive peak and probability summaries from all admitted values before chart
  reduction. Per model/threshold expose maximum marginal strict-exceedance
  probability with threshold snapshot/source, period, bounds and unavailable reason.
  Reuse probability services. No invented tail points, unknown never zero.
  Max bounds = max of lower bounds and max of upper bounds over supported periods.
  Never choose a smaller resolved probability while hiding a larger unknown tail.
  Identify winning time only if supported; otherwise state ambiguity. Disclose
  incomplete coverage. Emit a maximum point estimate only if every included
  period has a resolved estimate; retain the bounds and estimation method. If any
  period is unavailable, an available partial lower bound may be shown, but the
  upper bound and point are null with an incomplete reason. Never silently skip
  unavailable periods. Daily wording requires declared daily support. This is not
  the probability of any event over the horizon; no joint/window approximation.
- Assigned model absence gets a safe reason (no active artifact or no eligible
  output within disclosed lookback). Preserve withheld/ineligible nondisclosure.
  Unassigned models remain absent, rather than inventing registry-wide entries.
- Add optional per-station comparator availability/reason using existing bulk
  BAFU archive reader and publication checks. No series in list. Confirm and
  document scoped selected-station comparator read within three-call budget;
  if absent, implement the smallest shared detail extension. Other deployments
  report not configured without provider calls.

## Milestones

1. M1: representation selector, schemas, reader/store projection and compact
   observation reduction. Summary skips hourly reads, but retains forecast value
   reads needed for peaks. Tests for view equivalence, gaps and trend boundaries.
2. M2: probability summaries, safe absence reasons, comparator metadata/detail
   contract through shared services. No separate Swiss/Nepal reader. Test tails,
   ambiguous maxima, missing periods, undeclared support and publication scope.
3. M3: qualification, API examples/contract version, client guide and touchpoint
   updates, including stale four-model-cap documentation. One independent patch
   review; full CI after final code changes; owner merges. Handoff exact route,
   fields, coverage/overflow meanings and measured results before frontend switch.

```json
{"steps":[{"id":"review","depends_on":[]},{"id":"M1","depends_on":["review"]},{"id":"M2","depends_on":["M1"]},{"id":"M3","depends_on":["M2"]},{"id":"owner_merge","depends_on":["M3"]},{"id":"authorized_deploy","depends_on":["owner_merge"]}]}
```

## Qualification and cost

Reuse overview/store/security/CORS/contract tests. Include latest near180 minutes,
hour boundaries, reference40/80 minutes, missing/ambiguous slots, newer failed
readings and old gaps. Assert same reference and trend from full/compact inputs.
Keep scope before reads, publication before values and all existing resource caps.
Explicitly test that both new views reuse eligible/protected-visibility filters,
including ambiguous slots; no alternate query bypasses the existing trust boundary.

Measure21/183 stations with actual model counts and existing200 capacity fixture:
query count/time, assembly, wire/gzip bytes and latency. Test three concurrent
reviewers with different views/scopes and ETag isolation. Targets: list<=5s,
station review<=10s; report misses without raising caps or adding infrastructure.
No timers, evaluation-on-GET or fan-out. Thirty requests/minute/page remains a
ceiling, not a claim of limiter identity; verify deployed limiter separately before
promising independent quotas. Defer precomputation/caching services until evidence
shows they are needed. No production change is authorized by this plan alone.

## Review

Independent Claude review completed2026-11-29. Its trend-input question is
resolved by the frontend statement supplied by the owner: current inputs are
hourly slots, not raw readings. Incorporated failed-marker provenance, probability
missingness/point rules, slot ordering and explicit authorization parity tests.
Full review stays local; no additional review loop. Orchestrator marks READY;
implementation, patch review, CI and owner merge remain outstanding.


## Implementation progress (2026-11-30)

M1 and M2 implemented on this branch. M3 local contract/native-role checks and
capacity qualification in progress; full CI and owner merge required. Independent
Claude patch review found a remaining-period selection mismatch, missing targeted
coverage and comparator links for ineligible stations. Corrected selection to
match the chart without claiming declared support, added view-specific publication,
protected-observation, comparator/absence and store-query tests, and restrict archive
links to operational BAFU rivers. Review reports remain local. Three-call frontend
integration and live-server latency remain unverified; no deployment performed.

### Deployment finding: bulk-store admission

The BAFU deployment exposed an older800-header guard inside the store, below the
already-reviewed3,200-output overview admission. It exists in the prior deployment
as well. Share one3,200 constant between overview and its sole bulk-store consumer;
retain the8MiB header-evidence and250,000-value bounds. Add persisted801-forecast
coverage and oversized refusal, independent patch review and full CI before owner
merge. This completes the existing all-model admission requirement; no new limit
policy, station filtering or runtime bypass is introduced.
