---
status: DRAFT   # revised 2026-12-15 after one independent review; only the orchestrator sets READY after re-review. Before READY only T0a (public files, no DB) may run, and T0b only with the owner's approval of read-only access to the mini DB
created: 2026-12-15
plan: 803
title: Hourly basin-mean precipitation and 2 m temperature for the past, from open MeteoSwiss station data
scope: One operator script that downloads the open SwissMetNet hourly station files (precipitation, 2 m temperature), interpolates them to the basins of the Swiss BAFU gauges, rescales the precipitation to the open daily MeteoSwiss basin totals we already store (plain variant kept beside it), and writes a parquet archive of hourly basin means (UTC, interval-end stamps) on the Mac mini. Not a Prefect flow, not a store or schema change, not a forward collector, not ICON, not any data that needs a request to MeteoSwiss.
depends_on: [800 M0]
blocks: [806]   # fine-tuning (Plan 800 M4) needs a past forcing; M3 and Plan 805 do not
related: [800, 801, 802, 804, 805, 252, 2026-12-14-mini-storage-retention]
open_decisions: [D1, D2, D3, D4, D5]   # see "Owner decisions"
source: Plan 800 M2b. Owner rule 2026-12-11 (D9 withdrawn): open data only, no data requests to MeteoSwiss.
---

# Hourly forcing for the past (Plan 800 M2b)

## Why, and when to build it

Fine-tuning `cmal_global_subdaily_PT` (Plan 800 M4 / Plan 806) needs hourly past precipitation and
temperature for the Swiss basins over years. Nothing like it exists: our ICON archive starts in 2026-07 and the
MeteoSwiss reanalysis we hold is daily. **This is conditional work (Plan 800 M2b).** M3 graded A with the flood
part undecidable, so the frozen table says "provisional onboard for evaluation", not "fine-tune".
**T1 onward starts only when the owner wants fine-tuning (D1).**

## What MeteoSwiss publishes openly (public pages and files, 2026-12-15)

| Product | Facts | Use here |
|---|---|---|
| SwissMetNet, `ch.meteoschweiz.ogd-smn` | 158 stations; 10-min (`t`), hourly (`h`), daily files; per station `historical` (decade files for `t`/`h`), `recent` (1 January to yesterday), `now` (yesterday 12 UTC to the present, rewritten every 10 min). Hourly `rre150h0` (precipitation total, mm) and `tre200h0` (2 m temperature, hourly mean, degC). CC BY 4.0, credit "Source: MeteoSwiss". | **Primary source** |
| `ch.meteoschweiz.ogd-smn-precip` | 141 stations, hourly files with one parameter (precipitation); no temperature. | **Primary source** (precipitation) |
| Station inventory CSV (`data_since`, `data_till`; counts are ours, from the CSV) | Hourly precipitation: 138 active smn + 139 active precip-only stations; temperature 148. smn stations with hourly precipitation since 2000: 70, since 2010: 82, since 2016: 136; precip-only: 8 since 2010, 119 since 2016. 10-min precipitation (`rre150z0`) is listed since 2004 at most smn stations (84 by 2010, 140 by 2017) and since 2010 to 2014 at precip-only ones. Only 27 smn and 24 precip-only stations stand above 1500 m. | Network density, bias caveat, 10-min rebuild |
| Daily grids RhiresD / TabsD | Daily, monthly, yearly only; no hourly asset. Already stored as basin means (`historical_forcing`). "Day D" of RhiresD = 06:00 UTC D to 06:00 UTC D+1, stored stamp D 00:00; TabsD = 00:00 to 24:00 UTC (Plan 252). | Daily anchor and check, not a source |
| CombiPrecip hourly (`ogd-radar-precip`) | Open for a rolling 14 days; archive "on request through the contact form". | **Excluded**; a forward collector is D3 |
| Hourly gridded temperature (TabsH) | A product document exists; no open collection found; **not verified.** | Not used |
| ICON-CH2-EPS archive (ours) | Basin means since 2026-07, 21 members. | Overlap check only |

**Time conventions (MeteoSwiss docs, `opendatadocs.meteoswiss.ch/general/download`).**
All stamps UTC. For `t` and `h` the stamp is the **end** of the interval ("16:00 = 15:10 to 16:00"); for `d` the start; CSV is
semicolon, decimal point, Windows-1252, `dd.mm.yyyy HH:MM`, missing = empty field. **Before 2018 hourly values were "calculated
differently based on the SYNOP schedule": a reference time of 16:00 then covers 15:50 to 16:40**, about 40 minutes after the
interval end of the current definition (this is a different window, not a small timing error). **Our check at one station
(BER, public files):** summing hourly `rre150h0` over the end stamps D 07:00 to D+1 06:00 reproduces the station's daily
`rre150d0` (06:00 to 06:00) within 0.15 mm on every day of 2018 (365), 2019 (364) and 2020-2022 (1096 of 1096), but on only
74 to 86 % of days per year in 2010-2017 (day differences up to 6.6 mm; the 2010-2017 totals agree: 7657 mm both). This is
consistent with the documented shift. **The two definitions are never treated alike** (anchoring, gates, flags below).
Still unverified: whether `tre200h0` before 2018 is a mean or an instantaneous value; the exact switch date per station; whether the 10-min files really reach back to the inventory dates.

## Decision: source, and the stated bias

**Source: SwissMetNet hourly stations (smn + precip-only), interpolated to the basins; precipitation rescaled to the open daily
MeteoSwiss basin total (RhiresD) as the default, plain interpolation kept.** No other open source gives hourly values for the past.
Default period: **from 2018** (current definition). Earlier years only if T0a shows that 10-min sums rebuild a current-definition hour and the owner chooses it (D2; that adds task T6). Caveats, stated in every result that uses this forcing:

- **High catchments are under-represented**: few stations above 1500 m; heated tipping buckets under-catch snow. Precipitation has **no altitude term**
  (hourly gradients are unstable), so plain interpolation is biased dry where stations sit in valleys. Only the daily anchor corrects the *volume* (RhiresD is
  built from a denser gauge network; counts not verified) and it cannot fix timing inside the day. The anchor is not valid for legacy-definition hours.
- **The anchor drops what the stations missed**: a day on which the interpolated sum is under 0.1 mm but RhiresD shows rain is set to null (`anchor_undefined`), which removes exactly the convective events the stations did not catch. Counts per year and altitude class are reported (gate 5).
- **Hourly timing is smoothed**: a few stations average a convective cell away; peak intensity is too low, which matters for floods.
- **Definition and density change over time**: legacy SYNOP-based hours before 2018; about 70 hourly precipitation smn stations in 2000, 136 from 2016.
- **Basins partly outside Switzerland** have no foreign stations; their forcing is extrapolated. T0b lists them; they are flagged, not hidden.
- The train/serve gap of Plan 800 stays: this series is observation-based, serving is ICON.

## Design

**Reader** `src/sapphire_flow/adapters/meteoswiss_smn_hourly.py` (no SMN reader exists; the STAC and download helpers of `adapters/meteoswiss_open_data_reanalysis.py` are the reuse candidate for item walking and retries):
- Lists a station's assets from its STAC item; never constructs file names. Uses `historical` and `recent` only; **`now` is not used** (rewritten every 10 minutes, so checksums fail spuriously, and it holds only the last day). The series ends at the last day of `recent` at run time. STAC `file:checksum` is a multihash (prefix `1220` + SHA-256, 68 hex characters): the reader strips the prefix and compares the 64 hex characters. Sequential, paced; the docs recommend conditional requests (`If-None-Match` with ETags) but **whether the file store honours them is unverified** (T1 tests it); the fallback is to compare the STAC checksum before downloading and fetch only on change. Truncated exponential backoff with jitter on 5xx; a listed asset that 404s is recorded missing, never skipped silently. No numeric rate limit is published but "excessive" frequency or volume is not allowed: one request at a time.
- Parses into an end-stamped frame `station_abbr, valid_time_utc, precip_mm, t2m_c` (only those two of the 36 columns; empty = null), `UtcDatetime` via `ensure_utc` at the boundary. Types: `NewType` `SmnStationAbbr`; frozen dataclass for station metadata (LV95 coordinates and altitude from `ogd-smn_meta_stations.csv` and the precip-only equivalent); enums `PrecipVariant` (`INTERPOLATED`, `DAILY_ANCHORED`) and `HourDefinition` (`HOURLY_END`, `LEGACY_SYNOP`; a third value `REBUILT_FROM_10MIN` exists only if D2 chooses pre-2018 years and task T6 is built). **How a row gets its definition:** T0a(a) writes a per-station switch date (first date from which hourly sums equal the daily value); the reader keeps it in a small checked-in table and tags every hour before it `LEGACY_SYNOP`, from it `HOURLY_END`. The default start is the later of 2018-01-01 and the latest switch date among the stations used (2018-01-01 is safe only if no station switched later); legacy hours are not written by default. No Pydantic in the services.

**Interpolation** `src/sapphire_flow/services/hourly_basin_forcing.py` (pure numpy/polars; no DB, network or aggregation):
- Per basin: sample points on a 2 km LV95 grid inside the polygon (centroid if smaller). Station set S_b = the K nearest stations of every point within a radius cap. Weight of station s = sum over points of inverse-distance-power weights, normalised. K, radius and the power (2 is the starting value; a high power makes a small basin a point gauge) are **tuned by leave-one-out in T2**, not guessed. One matrix product per month.
- Per hour stations with a null drop out and weights renormalise. **The hour is null if fewer than 3 stations of S_b are present** (count rule; the largest renormalised weight is stored as `max_weight` and reported). Nothing is filled from another hour or from the daily value.
- Temperature: per hour the lapse rate is the regression slope of T on altitude over the **same stations S_b present**, clipped to a range fixed in T2; each station is moved to the basin's mean altitude, then weighted. **Fixed -6.5 K/km is the baseline**; the regression is adopted only if it beats it in leave-one-out RMSE (margin fixed in T2). Mean basin altitude source: T0b.
- **Daily anchor (`DAILY_ANCHORED`)**, `HOURLY_END` hours only (and `REBUILT_FROM_10MIN` if T6 exists): per basin and RhiresD day D (stored stamp D 00:00; window = end stamps D 07:00 to D+1 06:00), with S = the sum of the 24 interpolated hours and R = RhiresD(D):
  - a null hour among the 24, or no RhiresD: all 24 hours null, flag `anchor_undefined`;
  - S < 0.1 mm and R < `R_dry` (about 1 mm, fixed in T3): **keep the interpolated values**, flag `dry_passthrough` (a dry day is not an error);
  - S < 0.1 mm and R >= `R_dry`: null, flag `anchor_undefined` (never spread from the daily value);
  - otherwise multiply by f = R / S; f above 5 is capped at 5 and flagged `capped`; **f below 0.2 is applied and flagged `shrunk`.**
  Diagnostic (reported): factors step at 06:00 UTC and can split a storm; for each 06:00 boundary with at least 1 mm/h on either side, the ratio of the two days' factors; the count above 2 is printed. Counts of `anchor_undefined`, `capped`, `shrunk` and `dry_passthrough` days are reported per year and basin altitude class. The manifest records the RhiresD source mix (definitive vs preliminary days) and the SHA-256 of the frozen `rhiresd_daily.parquet`.
- Temperature is not anchored; TabsD is a check.

**Alignment to the model grid (decided now).** Output is hourly, UTC, interval-end stamped (`valid_time_utc` t holds (t-1 h, t]), as the ICON archive and `scripts/m3_core.py`. MeteoSwiss stamps are ends already: no shift (BAFU bulk files are start-stamped, Plan 802: never mix the readers). `m3_core.bin_hourly_to_3h` and `bin_to_cet_days` are correct for end-stamped input but expect columns `valid_time`, `precip`, `t2m`; a `src/` module cannot import from `scripts/`, so **aggregation stays in the script layer**: `scripts/backfill_hourly_forcing.py` has one function `to_m3_frame(variant)` that renames (`valid_time_utc` to `valid_time`, `precip_<variant>_mm` to `precip`, `t2m_c` to `t2m`) and imports `m3_core`. If Plan 805 A4 has moved the binning into `src/` by T4, only that import changes. Bins with any missing hour are null (never partial).

**Output and size.** Mini host `~/bafu_forcing/` (outside the database and Docker volumes, like Plan 802's `~/bafu_hourly`):
`basin_hourly/<station_code>/<yyyy>.parquet` (`station_code, valid_time_utc, precip_interp_mm, precip_anchored_mm, t2m_c, n_stations_p, n_stations_t, max_weight, definition, flags`),
`stations_hourly/<abbr>.parquet`, `manifest.json` (file, bytes, checksum, rows, rule counts, RhiresD source mix, code version, "Source: MeteoSwiss, CC BY 4.0").
Kept size, 40 gauges: from 2018 (8.9 y, 3.1 M rows) about 20 to 40 MB plus a station cache (about 2,600 station-years) of 80 to 160 MB; from 2000 about 60 to 120 MB plus 150 to 300 MB. **Under 0.5 GB either way.**
Transfer is per decade-sized file, not per station-year: BER `historical_2010-2019` is 12.5 MB, `historical_2020-2029` 7.6 MB, `recent` 1.2 MB (smn files carry all 36 columns); precip-only files are about one fifth of that (ABE `recent` 0.2 MB, measured). From 2018: about 21 MB x 151 smn stations + about 4 MB x 142 precip-only stations, **about 3.5 GB**, plus about 1.2 GB if `2000-2009` files are added. 10-min files are roughly six times larger per file (**unmeasured; T0a measures one**, extrapolated 10 to 25 GB). All transient: one file at a time, reduced to two columns, deleted; peak scratch about 13 MB (hourly), about 80 MB extrapolated (10-min). Compare the mini's database growth of about 4 GB/day (storage plan 2026-12-14): negligible. Reproducible from open files plus the frozen RhiresD export; no backup beyond the manifest. Disk guard as Plan 802: abort below 20 GiB free.

**Basin inputs are exported, not queried by `build`.** `export-basins` (worker image, read-only DB) writes `basins_lv95.parquet` (code, WKT in LV95, area, mean altitude if known) and a frozen `rhiresd_daily.parquet` (RhiresD/TabsD basin days with their source and version); `build` needs only polars, numpy, httpx, structlog, pyarrow, shapely, pyproj (the mini cannot install the private dependencies, Plan 802 T4). `pyproj` is only transitive in `uv.lock`: add it explicitly if used directly; T4 confirms shapely and pyproj install in the minimal checkout on the mini (arm64).

## Tasks

```json
{
  "T0a": [],
  "T0b": [],
  "T1": ["T0a"],
  "T2": ["T0a", "T1"],
  "T3": ["T0b", "T2"],
  "T4": ["T0b", "T1", "T2", "T3"],
  "T5": ["T4"],
  "T6": ["T0a", "T1", "T2", "T4", "T5"]
}
```

Tests first. One PR, patch version bump, one independent review, owner merges. The run on the mini needs the owner's go-ahead to write files there.

**T0a Public probe, no DB, no code merged.** (a) At 6 more stations (3 high, 3 low, one precip-only) and at the 10 stations with the longest records: first date from which summed hourly values equal the daily value (per station); size of the legacy differences; whether `tre200h0` before 2018 matches the mean of six 10-min values. (b) **Can 10-min files rebuild a current-definition hour?** Sum six end-stamped 10-min `rre150z0` over (t-1 h, t]: require **exact equality** with the post-2018 hourly precipitation. `tre200s0` is the 10-min *current value*, not a mean (`ogd-smn_meta_parameters.csv`), so for temperature the mean of the six values is compared with `tre200h0` against a tolerance (RMSE below 0.2 degC), not equality. Then check coverage back to 2004 and measure one 10-min file size. (a) also writes the per-station switch dates for the probed stations only (about 16). **Rule for every other station used (about 290):** taken as `HOURLY_END` from 2018-01-01; T4 adds a daily-equality consistency check (summed hourly end stamps against the station's daily value, as in T0a) that flags any station where it fails, and the flagged stations are listed in the manifest and excluded until read. (c) Read the Terms of Use page and record limits. **Gate:** answers written here; D2 can be decided.

**T0b Read-only queries on the mini DB (needs the owner's approval of that access; D1).** (a) Mean altitude per basin: `Basin.attributes` or band geometries; if absent, the fallback source. (b) Gauges whose basin has more than 10 % of its area outside the RhiresD grid or more than 25 km from the nearest station: flag or exclude. (c) RhiresD/TabsD coverage per gauge in `historical_forcing` (first and last day, gaps, definitive vs preliminary share). (d) Map the 40 gauge codes to basins. (e) **Stored-stamp check** (T3 depends on it): read the stored RhiresD and TabsD `valid_time` for a few days per product and confirm D 00:00 with the Plan 252 windows. **Gate:** written here.

**T1 Reader.** Fixtures: Windows-1252 byte, empty field, a station with no `tre200h0`, a missing asset, a bad checksum (multihash prefix stripped), a truncated file, an unchanged rerun skipped, a `recent` file that changed (hash replaced, old kept in the manifest). **Gate:** green; one real station-year equals a hand count.

**T2 Interpolation, with leave-one-out tuning.** Synthetic tests: constant field; field linear in altitude recovered; a dropped station renormalises; fewer than 3 present gives null; basin smaller than the grid uses its centroid; weights sum to 1. **Tuning step (real station data from T1, hourly, tuned on 2018 to 2021 only; gate 3 is scored on 2022 onward, so the gate is out of sample in time):** hold each station out, predict it from the others, choose K, radius, power, lapse clip and fixed-vs-regression lapse by median RMSE: **one parameter set for all basins; the altitude classes (below 800, 800 to 1500, above 1500 m) are used for reporting only**; write the choices here. **Gate:** green and the tuned values recorded.

**T3 Anchor.** Tests: on an **uncapped** day the 24 hours sum to RhiresD; a capped day is flagged and its sum differs; a null hour gives `anchor_undefined` with no values; **a day with no RhiresD value gives `anchor_undefined` with no values;** **a 0/0 day (S = 0, R = 0) keeps its zeros and is flagged `dry_passthrough`, not null;** S under 0.1 mm with R above `R_dry` gives `anchor_undefined`; f below 0.2 is applied and flagged `shrunk`; `R_dry` is fixed here from the stored RhiresD resolution; a stamp test **written from the real stored RhiresD stamp** (D 00:00 for D 07:00 to D+1 06:00) and TabsD (stored D 00:00 for D 01:00 to D+1 00:00); legacy hours are never anchored. **Gate:** green.

**T4 Operator script.** `export-basins`, `build`, `to_m3_frame`, manifest, disk guard, no database write; 3-hour and CET-day bins match a hand-built example at a bin boundary. **Gate:** a 2-gauge, 2-year run reproduces byte-for-byte (the frozen RhiresD file makes this possible).

**T6 (only if D2 chooses pre-2018 years).** Parse the 10-min files, rebuild end-stamped hours (precipitation sum exact; temperature per the T0a tolerance), tag `REBUILT_FROM_10MIN`, rerun the gates for that definition separately; one test that the anchor rule gives the same result on rebuilt hours as on `HOURLY_END` hours. Not part of the default delivery.

**T5 Run and check.** 40 gauges, from the D2 start year to the last day of `recent`. Numbers go into this plan; the owner reads them (D5).

## Exit gate (T5)

Thresholds are owner-judgement values fixed here before data (as Plan 800's bar); a later change is logged with its reason. **Every gate is evaluated separately per `HourDefinition` and never pooled across definitions.** Binding gates 1 to 4 (the daily-grid and leave-one-out checks are at least as binding as the ICON check) must hold for the plan to be complete; if one fails, the numbers go to Plan 800 and M4 may not start without the owner's explicit D5 decision (a failed gate is recorded as a result, it is not hidden or waived).

1. **Alignment (binding).** Every 3-hourly UTC bin is complete or null; none has a partial hour. One 3 h bin at one gauge is hand-checked by an independent reader (hours, stamps, unit). Valid share per gauge, year and definition is printed; gauge-years under 90 % are listed.
2. **Daily check against the open daily grids (binding; all years in the product).** RhiresD window = end stamps D 07:00 to D+1 06:00 (06:00 to 06:00 UTC), TabsD window = end stamps D 01:00 to D+1 00:00 (00:00 to 24:00 UTC); **not** CET days. The precipitation check tests the **plain `INTERPOLATED` variant**, because the anchored one equals RhiresD by construction except on capped, `dry_passthrough` and undefined days (`shrunk` days equal RhiresD). Annual totals use complete days only (24 valid hours and a RhiresD value). Annual basin total of `INTERPOLATED` over RhiresD: median over gauges within **0.80 to 1.25**, no gauge below 0.60, ratios printed by basin altitude class. Daily mean `t2m_c` against TabsD: median |bias| at most **0.5 degC**, median daily RMSE at most **1.5 degC**.
3. **Leave-one-out, scored on 2022 onward with parameters tuned on 2018 to 2021 (binding for temperature in every class and for precipitation below 1500 m; precipitation above 1500 m is reported only).** Each station is predicted from the others. Hourly temperature RMSE, **reported and binding per altitude class** (a median over all stations is dominated by the lowlands): median at most **2.5 degC** below 800 m and 800 to 1500 m, at most **3.5 degC** above 1500 m. Precipitation: per station the **ratio of totals** (sum predicted / sum observed over complete days; a per-day ratio is meaningless), median per altitude class within **0.80 to 1.25** below 1500 m; the class above 1500 m is reported, and a median outside 0.5 to 2.0 is written into the caveat before any result is used.
4. **Check against ICON on the 2026 overlap (binding, but covers only the dense-station 2026 period and says nothing about earlier years).** ICON is itself a forecast with its own orography and timing biases, not truth. Window 2026-09-01 to 2026-11-30, the gauges M3 used; ICON basin means from the freshest earlier cycle at leads 1 to 12 h, control member, as M3 builds its past (lead 0 is unusable: its precipitation is zero by construction). On the 3-hourly grid, for the **shipped default (`DAILY_ANCHORED` precipitation)**: temperature median |mean difference| at most **1.0 degC**, 90 % of gauges at most **2.0 degC**, median RMSE at most **2.0 degC**; precipitation total ratio within **0.75 to 1.33** for at least 70 % of gauges, median within **0.9 to 1.1**, median Pearson r of 3 h sums at least **0.6**. Gauges with fewer than 100 wet 3 h blocks are "not decidable" (the window is dry); the count is printed. The plain variant is reported alongside, split by altitude class.
5. **Reported only:** the storm-across-06:00 diagnostic; counts of `anchor_undefined`, `capped`, `shrunk` and `dry_passthrough` days per year and altitude class; RhiresD source mix.

## Risks

- Smoother and, in high basins, biased forcing: a fine-tune can learn a bias that the ICON-served forecast lacks. M4 is scored on the BAFU comparison, never on this forcing.
- Mixing definitions: legacy hours are a different window (about 40 min later). Default start 2018 avoids it; `definition` is stored on every row and the gates never pool across it.
- Two time conventions: MeteoSwiss end-stamped here, BAFU start-stamped in Plan 802. T3's stamp tests and the manifest field `stamp_convention` guard this.
- Anchoring inherits the daily grid's errors and can erase rain the stations saw (counted); day-boundary factor steps at 06:00 can split storms (reported).
- About 3.5 GB (up to roughly 25 GB with a 10-min rebuild) from a public service: sequential, paced, conditional requests; the Terms of Use are read in T0a.
- File and asset names may change; the STAC listing is the source of truth and a missing listed asset fails loudly.

## Owner decisions (plain language; recommendation first)

- **D1. Build now, or wait?** The hourly forcing is only needed if you want to fine-tune. Recommendation: approve now only the two probes (T0a on public files; T0b is read-only queries on the mini's database, which needs your approval), and start T1 on your word that you want fine-tuning.
- **D2. How far back?** From 2018 the hourly rain and temperature files use one consistent definition; before 2018 each hour is shifted by about 40 minutes (old SYNOP-based method). Recommendation: build from 2018 only. If the probe shows we can rebuild consistent hours from the 10-minute files (it may reach back to about 2004 for most stations, a much larger download), decide then whether the extra years are worth an added task (T6: parse the 10-minute files and build the hours). Old-definition hours are never used by default.
- **D3. Start collecting CombiPrecip now?** MeteoSwiss's radar-plus-gauge hourly precipitation is open only for the last 14 days; history needs a request, which is not allowed. We could save basin means from now on. Recommendation: yes, as a small separate plan (extending Plan 801), not part of this one.
- **D4. Precipitation variant.** Rescaled to MeteoSwiss's daily totals (recommended default, plain kept beside it) or plain only. The T5 numbers confirm.
- **D5 (only if a binding gate fails).** Fine-tune with a labelled caveat, or stop. Recommendation: decide on the printed numbers.
