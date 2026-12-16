# SAPPHIRE Flow API guide

Read station data and forecasts with your personal API key. The API is shared
across deployments; your administrator supplies the base URL, access scope and
available features. All examples below are read-only.

| I want to… | Request below the API base URL |
|---|---|
| See station names, codes and configured status | `GET /stations` |
| See a network's observations and forecasts together | `GET /networks/{network}/overview` |
| List one station's forecasts | `GET /stations/{station_id}/forecasts` |
| Download a forecast's complete ensemble | `GET /forecasts/{forecast_id}` |
| Read a station's observation time series | `GET /stations/{station_id}/observations` |
| Read native or hourly discharge, including rating-derived values | `GET /stations/{station_id}/observation-history` |
| Find the latest stored reading at each station | `GET /observations/latest` |
| Inspect daily rating-derived inputs to a forecast | `GET /forecasts/{forecast_id}/rating-input-history` |
| Discover stored models and leads for event review | `GET /stations/{station_id}/review-options` |
| Review stored forecasts at one lead over a past period | `GET /stations/{station_id}/review-series` |
| List archived BAFU forecast runs issued in a period | `GET /stations/{station_id}/bafu-forecast-runs` |
| Find the archived BAFU run that existed N hours before a time | `GET /stations/{station_id}/bafu-forecast-runs/closest` |

The [OpenAPI reference](../spec/api-v1-map.openapi.json) defines exact request and
response structures for the supported dashboard/read routes. It does not describe
every internal or administrator route. The [maintainer reference](../spec/api-v1-review.md)
covers specialist QC, skill, evaluation and deployment contracts.

## Connect and make your first request

Set `API_BASE` to the URL supplied by your administrator, ending in `/api/v1`
with no trailing slash. Load your personal key into `SAPPHIRE_API_KEY` using your
organization's secure instructions. Keep it out of URLs, screenshots and shared
scripts. Requests authenticate with `Authorization: Bearer`:

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer ${SAPPHIRE_API_KEY}" \
  "${API_BASE}/stations?kind=river&limit=200"
```

Copy commands from a plain-text source. Word processors, chat tools and some
web pages turn `"` and `'` into curly quotes (`“ ” ‘ ’`); the shell then does not
treat them as quotes and `curl` fails with a confusing URL or header error. Use
`--fail-with-body` instead of `--fail` to see the server's explanation of an error.
A hands-on [workshop notebook](workshop/sapphire_api_workshop.ipynb) walks through
stations, the network overview and a full ensemble.

The dashboard's emailed one-time login code is **not** an API key. Your API key
is reusable until it expires or is revoked; a one-time link used to retrieve it
does not make the key single-use. Dashboard access can have additional deployment
login steps. For a hosted dashboard, keep the API key in its server-side secret
store, never in browser code.

Your key also determines which stations and routes you can read. Ordinary reads
accept consumer, reviewer or administrator keys. **Provisional-rating forecasts
and daily rating-input history require reviewer or administrator access.** A
consumer key gets `403` for those requests.

## Find stations

The station list returns `items`, `total`, `limit` and `offset`. This is an
**excerpt** from the [complete synthetic station example](examples/stations.json):

```json
{"id":"00000000-0000-4000-8000-000000000001","code":"DEMO-1","name":"Example River","station_status":"operational"}
```

Use `id`, the UUID, in API paths. `code` is the provider's display identifier;
passing a code instead of a UUID does not work. `station_status` is configured
lifecycle status: `operational` does not promise recent sensor readings or a
successful forecast. `measured_parameters` also describes configuration, not
data availability. `has_provisional_forecast` is an existence hint for reviewers,
not a freshness check; it is `null` for consumers.

For a smaller terminal table, with `jq` and `column` installed:

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer ${SAPPHIRE_API_KEY}" \
  "${API_BASE}/stations?kind=river&limit=200" \
  | jq -r '["CODE","NAME","STATUS"], (.items | sort_by(.code)[] | [.code,.name,.station_status]) | @tsv' \
  | column -t -s "$(printf '\t')"
```

The station list supports `kind` and `status`, for example
`kind=river&status=operational`. It has no network filter. A page contains at most
200 stations; when `offset + items.length < total`, request the next page with
an increased `offset`. The table command displays one page.

## Get forecasts

Forecast and overview responses include `model_display_name` and nullable
`model_display_name_short`. For compact labels use the short name, then the full
name, then `model_id`. Always use `model_id` as the stable key. See
[model display labels](../spec/network-overview.md#model-display-labels).


Set `STATION_ID` from the station list. Ordinary forecasts use `data_use=standard`:

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer ${SAPPHIRE_API_KEY}" \
  "${API_BASE}/stations/${STATION_ID}/forecasts?parameter=discharge&data_use=standard&limit=20"
```

Lists are newest first and default to the preceding seven days of **issue time**.
Use `model_id`, `start`, `end`, `limit` and `offset` to narrow or page results.
Use ISO 8601 times with `Z` or a UTC offset; `start` is inclusive and `end` is
exclusive. A model or category can legitimately return an empty `items` list.

For **both categories**, reviewer/admin callers make two list requests: one with
`data_use=standard`, one with `data_use=provisional_rating`. Omitting the parameter
returns standard only. The list and detail routes accept one category per request.
The two categories can coexist at the same issue time; neither automatically wins.
Keep the category alongside the forecast ID.

Set `FORECAST_ID` from a list item and `DATA_USE` to the category used for that list:

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer ${SAPPHIRE_API_KEY}" \
  "${API_BASE}/forecasts/${FORECAST_ID}?data_use=${DATA_USE}"
```

Using the wrong category returns `404`. A detail includes `ensemble.units`,
`ensemble.representation`, `ensemble.valid_times` and `ensemble.series`. Each series
array aligns with `valid_times`; its key is a member ID or quantile level according
to `representation`. See the complete synthetic
[ordinary](examples/forecast-standard.json) and
[provisional](examples/forecast-provisional.json) detail responses.

This ordinary detail **excerpt** illustrates the timing distinction:

```json
{"issued_at":"2026-11-16T00:00:00Z","created_at":"2026-11-16T00:30:00Z","nwp_cycle_reference_time":"2026-11-15T00:00:00Z"}
```

`issued_at` is the forecast issue time, `created_at` is storage time, and the NWP
reference is the weather run. `weather_use` adds retained weather-source/freshness
facts when recorded. Missing weather metadata means unknown, not current.

Where a deployment enables human publication, ordinary reads follow that gate:
an unpublished forecast is not a public forecast; withdrawn detail can return
`410`. Provisional forecasts have `badge: "PROVISIONAL"` and
`publication_applicability: "not_applicable"`. Preserve their warnings.

### Network overview

Set `NETWORK` to a network returned by your station list. Unlike list/detail,
the overview accepts repeated `data_use` values for both categories in one request
(reviewer/admin access required):

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer ${SAPPHIRE_API_KEY}" \
  "${API_BASE}/networks/${NETWORK}/overview?data_use=standard&data_use=provisional_rating"
```

Use each forecast's `detail_url` unchanged for category-correct detail lookup.
Forecast `freshness` is separate from input quality; `unknown` does not mean
current. The overview includes a compact series, not the full ensemble. Its
observation blocks contain an independent seven-day latest-reading lookup and
72 completed hourly slots, selecting the last eligible reading in each hour.
They are not hourly means. Missing slots stay gaps. In the documented Nepal
baseline, the discharge block does **not** project rating-table conversions.
See the [overview contract](../spec/network-overview.md) for availability states,
compact series and private conditional polling.

## Discover event-review options

The event-review branch adds `GET /stations/{station_id}/review-options` to
contract **2.14**; this is not yet a deployed feature. It requires reviewer or
administrator access and accepts no query parameters. Use the returned source
identities and `lead_hours` to populate choices: these are actual stored exact
elapsed-hour leads, including historical artifacts, not model horizon guesses.

Sources keep operational and hindcast identities separate, with recorded artifact
hash, training dates, run, forcing and cadence. Missing provenance remains null.
Bounds are inclusive stored valid-time bounds, not proof of continuous coverage.
`completeness: unknown` means expected coverage is not recorded; detectable orphan
headers or inconsistent lead timestamps are `incomplete` with reasons.

Only ordinary discharge is offered. Under an active publication gate, the catalog
contains selected operational forecasts and reports hindcast availability as
`unsupported`, without enumerating hindcast metadata. Out-of-scope stations return
404. All responses are `no-store`. Bounded catalog overflow returns 422 with
`detail.code: review_catalog_limit_exceeded`; a five-second database timeout returns
503 with `detail.code: review_query_timeout`. No partial catalog is returned.

The limits are 100,000 headers, 1,000,000 stored value rows, 100 source identities
and 2 MiB. See the [event-review contract](../spec/event-review-draft.md).

### Read a period at one lead

See the [frontend handoff and measured limits](event-review-handoff.md) for the
immutable implementation snapshot, year-sized payloads and three-request timing.

The same branch adds `/stations/{station_id}/review-series` in contract **2.15**;
not yet deployed. Supply `model_id`, `lead_hours` (integer 0–8784), `start`, `end`
and `source_mode=operational` or `source_mode=hindcast`. Bounds are aware timestamps
covering at most 366 elapsed days, `[start,end)`, with no future end. They select
**valid times**, including forecasts whose issue anchor precedes `start`.

Hindcast requests additionally require `hindcast_run_id`, `hindcast_artifact_id`,
`forcing_type`, and `time_step_seconds`, copied from options. An unknown or changed
identity returns 404. An unoffered lead returns 422 `lead_not_offered`; an offered
lead with an empty period is a successful missing result. Unknown and repeated
parameters, including unsupported `data_use`, are rejected with typed 422 errors.

Each segment contains source provenance, timestamped points and gap markers.
Points include issue anchor, valid time, forecast ID, first storage time and QC.
Storage time is not model generation or publication time. Members use the shared
empirical type-7 reducer (bands need at least five members); quantiles require exact
p50 and use exact p25/p75 if stored. Missing bands stay null with `band_reason`.
Failed or suspect QC, invalid values and missing values expose no numbers. RAW
hindcasts are labelled `qc_unchecked`, not QC-passed. See the
[synthetic hindcast example](examples/review-series.json).

`temporal_support` is currently `unknown`: display the labelled timestamps, but do
not infer daily means, score these values or automatically combine sources.
`operational_with_hindcast` therefore returns 422 `review_source_unsupported`.
The recorded forecast timestep is not the cadence of issues at a fixed lead.
Expected issue cadence is unknown, so `gaps` is empty: no missing issue or schedule
is inferred from timestamp spacing. An empty gap list does not promise continuity
or completeness. Preserve stored missing/null points when drawing lines. Series source bounds describe
recorded values at the selected lead inside the requested period; options provides
the wider stored bounds. Neither establishes an evaluation period or expected count.

Operational reads use the current non-superseded revision for each issue, or the
authoritative publication selection when the gate is active. Hidden issue dates,
values and counts are not enumerated. An empty selected period under that gate is
generically `withheld` (`no_visible_published_forecasts_in_period`); that does not
assert that an unpublished forecast exists. Either hindcast-involving mode is
refused before source lookup under the publication gate.

Series reads share the work and byte limits above, add an 8,784 candidate-point
limit and use a five-second SQL timeout. Work/output overflow returns 422
`review_series_limit_exceeded` with advice to narrow the request; timeout returns
503 `review_query_timeout`. No per-issue requests, refresh timer, forecast execution
or skill calculation is triggered. Period skill remains future scope.

### Compare with archived BAFU forecasts

Reviewer/admin keys can read BAFU's own discharge forecasts as archived since
2026-07-10, for BAFU operational river stations (contract 3.25). A consumer key
gets `403`; a station outside your scope, unknown, or not eligible gets `404`.

`GET /stations/{station_id}/bafu-forecast-runs?start=&end=` lists the runs whose
BAFU issue time lies in `[start, end]` (both inclusive, aware timestamps, at most
7 days and 60 runs; otherwise `422`), oldest first. Each run has `issued_at`,
`unit` (`m3/s`), `native_step_seconds`, `horizon_start`, `horizon_end`,
`quality_flags` and `points` (`valid_time`, `minimum`, `p25`, `median`, `p75`,
`maximum`). A run that cannot be verified or read appears in `unavailable` with
its `issued_at` and `reason`.

`GET /stations/{station_id}/bafu-forecast-runs/closest?valid_at=&hours_before=`
answers "what did BAFU forecast N hours before this time": it returns the newest
run issued at most `max_offset_hours` (default 6, 1–24) before
`valid_at - hours_before` (0–120), never a later one. `offset_seconds` is zero or
negative. The run may end before `valid_at`; check `horizon_end`. With no run,
`run` is null and `reason` says why (`no_matching_run`, `archive_not_mounted`, or
the reason the selected run could not be read; no other run is substituted).
See the [maintainer reference](../spec/api-v1-review.md#archived-bafu-forecast-runs-contract-325-plan-808).

## Read stored model skill

Reviewer/admin tokens can discover scored artifacts through
`GET /api/v1/stations/{station_id}/skill-options?model_id={model_id}`.
For a displayed forecast, retain its `model_artifact_id`; a currently active
artifact can differ from the one that produced an older forecast.

From contract 3.17, use
`GET /api/v1/stations/{station_id}/skill?model_id={model_id}&artifact_id={artifact_id}&breakdown=overall`
for the first view. Request `breakdown=season`, `flow_regime` or
`season_flow_regime` separately when opening those breakdowns. Overall has both
stratum fields null; season-only and regime-only each have one non-null field;
the joint breakdown has both. Omitted `breakdown` (or `all`) returns the existing
complete result. The response shape is unchanged; an empty `rows` list means
that breakdown has no readable stored scores. Season names are deployment-defined.
This selector requires deployment of the new backend contract.

From contract3.18, bounded historical/modern evaluations are an explicit opt-in:
request `skill-options?include_evaluations=true`, then copy the returned
`evaluation_context.evaluation_key` into scalar and diagram requests. Scalar
selection also requires `model_id` and `artifact_id`. The descriptor records
half-open reference-period bounds, input purpose, reference class, support and
knowledge policy. Default reads exclude these cohorts. Explicit bounded reads
can show an unassigned evaluation model without enabling it operationally.
See the [bounded evaluation runbook](../operations/nepal-skill-evaluation.md).

These are stored **discharge** scores with their own evaluation dates, sample
counts, training-exposure labels and period context. They are not scores of the
currently selected chart window or today's individual forecast. A historical
discharge reference need not be the same data source as current operational
rating-derived inputs. Do not combine different artifacts, generation/source
cohorts or declared reference periods. Unknown training exposure remains unknown.

Use the existing `skill-diagrams` read for ROC/reliability and a row's
`generation_id` with `skill-generations/{generation_id}/threshold-context` for
rated-threshold evidence. The [specialist reference](../spec/api-v1-review.md#skill-get-apiv1stationsidskill)
documents selectors, metric interpretation and coverage limits. No read triggers
hindcasts or score computation. All these reads retain reviewer station scope
and `Cache-Control: no-store`.

## Get observations and discharge history

Choose a bounded window appropriate to the selected station:

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer ${SAPPHIRE_API_KEY}" \
  "${API_BASE}/stations/${STATION_ID}/observations?parameter=water_level&start=2026-11-15T00:00:00Z&end=2026-11-16T00:00:00Z"
```

Replace the sample dates with your window. This returns a JSON array at native
stored timestamps, with no pagination. Both dates are required; `end` is exclusive.
Use `parameter=discharge` for stored discharge. This route has **no `data_use`
switch** and does not expose provisional rating-table conversions. Adding
`data_use=provisional_rating` does not turn water levels into discharge.
An empty array means no visible matching observations, not zero flow. See the
[complete synthetic observation example](examples/observations.json).

For the latest reading across your station scope:

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer ${SAPPHIRE_API_KEY}" \
  "${API_BASE}/observations/latest?parameter=water_level&observation_hours=168&limit=200"
```

`observation_hours` accepts 1–720 hours. The inclusive window ends at `generated_at`.
Each station has a nullable `observation`: no visible record gives `null`; a stored
missing record retains its timestamp and QC with `value: null`. Latest does not
mean QC-passed or recent enough for your application; read the timestamp and QC.

For daily rating-derived context, use a **provisional forecast ID** and a
reviewer/admin key:

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer ${SAPPHIRE_API_KEY}" \
  "${API_BASE}/forecasts/${FORECAST_ID}/rating-input-history"
```

This returns seven completed daily periods before that forecast's issue time, with
daily discharge, support, warnings and frozen curve identities/validity. It is
daily input-assembly context, **not** native discharge history or the final model
tensor. `no_retained_derived_day` does not prove the model had no input. The
forecast detail's empty `rating_curves` with `rating_provenance_status: "not_exposed"`
means that detail does not list curves, not that none were used.

### Shared native/hourly discharge history

Available on the Nepal test deployment in **v0.1.1139**, contract **2.13**, as
verified on **16 November 2026**. Other deployments require their own activation.

The station history route serves agency-provided discharge and provisional
rating-table discharge. The network overview and existing observations routes are
unchanged.

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer ${SAPPHIRE_API_KEY}" \
  "${API_BASE}/stations/${STATION_ID}/observation-history?parameter=discharge&start=2026-11-09T00:00:00Z&end=2026-11-16T00:00:00Z&resolution=hourly&data_use=standard&data_use=provisional_rating"
```

Omit `data_use` for ordinary data only. Provisional data requires a reviewer or
administrator key and the station must be in its tenant/station scope. A consumer
key can request ordinary data. All responses, including errors, are `no-store`.

`parameter=discharge`, `start` and `end` are required. The half-open interval
`[start,end)` may cover at most seven days and may not end in the future. Aware
timestamps are normalized to UTC. `resolution` is `native` (default) or `hourly`.
Unknown or repeated query parameters are rejected, except distinct repeated
`data_use=standard` and `data_use=provisional_rating` values. Invalid queries return
422. Out-of-scope stations return 404; unauthorized provisional requests return 403.

The response includes `station_id`, `parameter`, `unit`, `start`, `end`,
`generated_at`, `resolution`, `aggregation`, `series` and a `curves` dictionary.
Each series has a `(source, data_use)` identity: `measured`/`standard`,
`supplied`/`standard`, or `rating_derived`/`provisional_rating`. Never combine these
series into one statistical series or silently switch sources. All use the same
point schema; no aggregate has an invented observation UUID.

Native points retain actual source timestamps. `value`, `minimum` and `maximum`
are equal for an accepted native point; `sample_count` is one. Held/rejected native
points have null values, zero accepted samples and an explicit `outcome` and
`reasons`. No source means an empty native array. No value is filled or carried.

Hourly points report arithmetic **sample means**, minima, maxima and accepted
sample counts. They are not time-weighted means or the overview's last-reading
slots. Buckets align to UTC hours, with requested boundary buckets clipped.
`interval` is `complete_hour`, `clipped_hour` or `unfinished_hour`; an unfinished
hour remains incomplete in time even when every available result is accepted.
`completeness` separately describes held/rejected source results. Empty hours have
null statistics and zero samples. Physical sampling `coverage` is always `unknown`.

The following illustrative array contains field excerpts, not a response body:

```json
[
  {"source":"measured","data_use":"standard","availability":"available","completeness":"complete","latest_timestamp":"2026-11-15T23:55:00Z"},
  {"source":"rating_derived","data_use":"provisional_rating","availability":"available","completeness":"partial","counts":{"source":12,"accepted":10,"rejected":1,"held":1,"rejected_source_qc":1}},
  {"source":"rating_derived","data_use":"provisional_rating","availability":"no_source","latest_timestamp":null,"points":[]},
  {"timestamp":"2026-11-15T23:55:00Z","value":null,"outcome":"held","reasons":["source_changed"]}
]
```

`no_source` means no visible discharge readings for an ordinary series, or no
visible source water levels for a derived series. `no_eligible_result` means source
readings exist but none yield a returned number. `available` requires at least one
number. Counts describe sources after trust/delivery exclusions, accepted numbers,
rejected results and held sources. Any held/rejected source makes result
completeness `partial`. `latest_timestamp` is the latest numeric result, not the
request time. Use it to identify stale stations; a fresh response does not imply
fresh observations.

Derived results identify `derived_basis=stored_worker_result`. GET performs no
conversion. Warnings are retained worker assertions; the API does not independently
recalculate or certify their scientific meaning. The newest persisted conversion is selected before matching its
frozen measurement and QC to the live source. A source/QC change yields a held gap;
the API never falls back to an older successful version. Missing configuration or
conversion is also a hold. Changed rating settings appear after worker
reconciliation produces a new result, potentially later if ingestion is paused.

Native `source_qc_status`/`source_assessment` and hourly `source_qc_counts`/
`source_assessment_counts` describe water-level QC for derived Q; they do not
certify discharge. Ordinary finite raw, unchecked, suspect
and passed readings are displayed. The converter's stricter rejection of suspect,
failed or missing water-level QC is preserved. Numeric acceptance is not approval
for operational warnings or training.

Points carry unions of `warnings`, `curve_refs`, `policies` and support counts.
Warning codes include `qc_unassessed`, `rating_expired_at_measurement`,
`owner_assumed_same_zero_unverified`, `extrapolated_below`, `extrapolated_above`.
Curve references are frozen content SHA-256 keys in `curves`, whose entries give
curve ID, version and validity. `stored_at` on native points, and hourly
`stored_at_min`/`stored_at_max`, are initial storage times, **not last validation
times**. Raw capture, reference documents and provider details are never returned.

Request at most seven days at a time. Unavailable evidence or a request exceeding
resource limits returns `503`; the API never truncates the requested history or
returns an empty success in its place. Try a shorter window where appropriate.
See the [maintainer reference](../spec/api-v1-review.md#shared-station-discharge-history-map-contract-213)
for technical limits and deployment requirements.

The separate
[Swiss observation-history route](../spec/api-v1-review.md#swiss-observation-history-map-contract-27-disabled-build)
is configuration-dependent and disabled by default; it is not a Nepal substitute.

## Interpret quality and missing values

Keep these messages separate:

| Field or condition | Meaning |
|---|---|
| `input_quality_flags[].category = "observation"` | River-observation input assessment; read `detail` for missing or insufficient observations. |
| `input_quality_flags[].category = "forcing"` | Past weather input assessment. Recent estimated gaps have detail beginning `Missing weather data estimated in`; forcing degradation can have other causes. |
| `input_quality_flags[].category = "nwp"` | Future weather input assessment, separate from past forcing. |
| Provisional `warnings` | Rating-derived provenance/quality warnings; retain alongside input-quality messages. |
| `qc_status`, `qc_flags` | Checks on stored observations or forecast outputs, not input freshness. `raw` and `qc_unchecked` are not a pass. |
| `null` or unavailable component | Missing, withheld or unknown according to that field; never substitute zero. |

For example, `accepted_measured_discharge_absent` can accompany forecasts that
used converted water levels; it does not mean all river observations are absent.
Older weather gaps filled under the configured policy need not carry a degraded
input flag. Keep the backend's detail text visible rather than treating every
`forcing` flag as gap filling. An input-quality `null` means unknown; an assessed
empty flag list means something different. Overview `input_quality_codes` contain
compact `category:level` pairs; retrieve detail for full messages.

Retained operational weather is reported separately from estimated gaps. Its
past-weather detail states the original retrieval time and contributing IFS runs
and lead. A later successful run can replace the current forecast for the same
issue day, including when runoff values stay equal but weather improves. Refresh
the forecast list to find its current ID; earlier IDs retain their evidence.

Read units from the payload when supplied. Discharge is expressed in cubic metres
per second (`m³/s` or `m3/s`); water level is in metres, with the gauge/absolute
reference determined by station datum metadata. Do not compare levels from
different references without that information.

## Resolve common errors

| Status | What to check |
|---|---|
| `400` / `422` | Parameter names, accepted values, UUIDs and dates for this particular route. |
| `401` | Missing, expired, revoked or invalid key. |
| `403` | Your key's role, or a deployment publication/feature restriction. |
| `404` | Wrong ID/category, outside your scope, unavailable publication, or a disabled feature that hides its existence. |
| `410` | Ordinary forecast publication was withdrawn; preserve the returned metadata. |
| `500` | Server failure; report the route and time without your key. Some older routes also return this for malformed UUIDs. |
| `503` | Required evidence/configuration is unavailable or a bound was exceeded. Do not turn this into an empty successful result. |

Most HTTP errors use `{"error":"…","detail":null}`. Framework validation uses
`{"detail":[...]}`; overview validation instead uses the ordinary error envelope.
Clients must handle both. Use UUIDs returned by the API instead of guessing them.

## Deployment compatibility

As verified on **16 November 2026**, the Nepal test deployment runs **v0.1.1139**
with contract **2.13**, including shared native/hourly discharge history,
rating-input history and network overview. The new history route is enabled;
the overview's discharge block and existing observations routes are unchanged.
Features requiring configuration remain conditional on other deployments.
When sharing instructions, check this dated deployment note against the
recipient's server; a newer documentation commit alone does not establish deployment.

### Unknown external training provenance (MVP)

Imported models may explicitly declare unknown training exposure. The station
skill response returns `training_period_start: null`, `training_period_end: null`
and `evaluated_on: "unknown"` for their scores. These scores do not establish
independence from training. Existing known-period classifications are unchanged.
Event-review training bounds are also null when unknown.


For declared-grid rating inputs, `rating-input-history` includes `period_definition`
(step/origin seconds, label, aggregation). Its `day` is always the physical period
start; the definition states how the model labels that interval. Legacy history
has null period metadata and UTC-midnight days. Optional support `available_at`
is a conservative system-recording bound, not a claimed provider publication time.
Native timestamps and partial-support warnings remain unchanged.

### Network list views

Use `GET /api/v1/networks/{network}/overview?view=summary` for lists without charts
or `view=compact` for bulk mini-charts and Nepal's existing water-level trend.
Omitting view preserves existing full chart projection. Latest readings, model
identity, peaks, threshold probability summaries and comparator availability remain
in all views. Do not treat omitted chart arrays as missing measurements. See
[the view contract](../spec/network-overview.md#summary-and-compact-views-contract-316)
for gap/overflow states, probability bounds and selected-station comparator reads.

Contract3.19 adds explicit provisional evaluation source availability, reference
knowledge and reference cutoff to the descriptor. Absent optional fields remain
omitted from ordinary canonical identities. Reference knowledge/cutoff are
independent of hindcast rating knowledge; see the
[bounded operator path](../operations/nepal-skill-evaluation.md#provisional-native-evaluation).
