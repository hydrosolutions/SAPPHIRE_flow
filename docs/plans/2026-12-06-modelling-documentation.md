---
status: PARTIAL
created: 2026-12-06
title: Publish SAPPHIRE Flow modelling methods and benchmark evidence
---

# Publish SAPPHIRE Flow modelling methods and benchmark evidence

The owner authorized the first methods release and the two-week AquaCast
documentation milestone. The first SAPPHIRE Flow pages are prepared for
review and publishing from `main`.

Put machine learning first on **Science & models**. A forecaster should be able
to see what the model takes in, how it learns, and what its forecast range
represents. A hydrologist should be able to trace those explanations to the
method literature and to a specific SAPPHIRE Flow model configuration.

## Publication decisions

| Source | Public documentation | Recommendation |
| --- | --- | --- |
| AquaCast | Publish the first ML explanation on SAPPHIRE Flow using public implementation sources and academic literature. Link to AquaCast's own reviewed method notes once they have public URLs. | Keep the source repository private. Plan a separate Pages site for approved documents within the next two weeks. Treat any eventual code, weights, or data release as a separate decision. |
| Static extraction | Explain how outlet locations, delineated basins, source layers, and climate summaries produce basin attributes. Use a synthetic basin package to show the handoff to SAPPHIRE Flow. | Treat the current appliance as a Nepal implementation. Its prepared hydrography, HydroATLAS, and ERA5-Land inputs cover the Nepal release. Broader usability would need region-specific inputs and an independently verified example outside Nepal. |
| ForecastInterface | Link model developers to the public contract from **Technical reference & API**. Describe required inputs and forecast outputs briefly on **Science & models**. | Link to the upstream documentation. [ForecastInterface](https://github.com/hydrosolutions/ForecastInterface) |
| Training resources | Link to the hands-on tutorial at the end of the ML guide. Keep **Training** as the home for exercises. | Use the existing public tutorial. [Deep Learning for Runoff Forecasting](https://hydrosolutions.github.io/dl_runoff_tutorial/) |
| Flow Map and other operational tools | Give each tool a short role where it helps explain a model input or a forecaster's task. Link from the relevant guide when a public, maintained description exists. | Keep restricted operator material with its intended audience. Put forecast interpretation in the **Forecaster manual** and skill results in **Forecast evaluation**. |

Public methods can cite released literature, reviewed summaries, and the public
SAPPHIRE Flow implementation. Keep private source revisions, weights, data
bundles, and operating instructions in the team's controlled materials.
Keep public methods deployment-neutral. Use the Kyrgyz Hydromet collaboration
to credit the origins of the work and a dated Swiss test case to demonstrate
the workflow. Include deployment-specific evidence when it helps readers
interpret an approved example or result.

## Phase 1 — Verify the methods and source permissions

### T1 — Establish what the public guide can claim

- **Outcome.** Each method claim has an implementation source and each
  external finding has a primary citation.
- **Scope.** Reuse the AquaCast methods notes, the SAPPHIRE Flow model wrappers
  and input requirements, the Nepal modelling design notes, and the project
  literature review. Have the model maintainer confirm the relevant backbone,
  uncertainty head, training approach, input list, horizon, and current
  deployment or research status for each model card. Have the static package
  maintainer confirm the data sources, geographic coverage, and package
  handoff. Use already-public sources and synthetic examples for the first
  release. Seek approval for any private material and for claims about actual
  deployment status before including them.
- **Verification.** Record the source revision, evidence for each claim,
  publication disposition, and approving maintainer. Keep the source record
  with the team and use public references in the reader-facing guide. Resolve
  every DOI and describe each study's results in its own evaluation context.
- **Baseline.** The existing science page covers Nepal design choices and
  ForecastInterface. The detailed ML methods and model guides are pending.

## Phase 2 — Publish methods and the Nepal example

### T2 — Write the ML guide and initial model card

- **Outcome.** A reader can follow a streamflow forecast from inputs at issue
  time to its median and predictive quantiles.
- **Scope.** Start with dynamic inputs and static basin attributes. Explain
  how a model can learn across basins, the verified use of pretraining or
  local fine-tuning, how training and evaluation periods are separated, and
  what is available at forecast issuance. Use the first verified AquaCast
  configuration as a model card. Describe the network backbone and the
  CMAL distribution head separately. Explain conditional streamflow
  uncertainty, how it differs from variation across weather ensemble
  members, and what a forecaster can infer from quantiles. Include one short
  synthetic forecast example and annotate the limitations that matter for
  sparse observations, unfamiliar basins, and high flows.
- **Verification.** A hydrologist checks the model card against the configured
  model and checks each scientific claim against its cited paper. Date the
  model card and revisit it when the configuration, inputs, or deployment
  status changes. Place published research results beside their original
  study context and reserve SAPPHIRE Flow performance figures for T5.

### T3 — Document static inputs and route readers to related tools

- **Outcome.** Readers understand how to prepare catchment attributes and
  how those inputs reach a forecast model.
- **Scope.** Add a **Preparing catchment attributes** section using a
  synthetic example. Explain delineation, source versions, feature units,
  period or coverage where relevant, and how the package reaches the model.
  Apply the tool links in the publication table. Put longer operator
  procedures in their maintained documentation.
- **Verification.** Check the example against the
  [SAPPHIRE Flow basin-package contract](../requirements/04-basin-static-artifact-contract.md).
  Verify the scope with the package maintainer and open each public link in
  a signed-out browser.

### T4 — Publish the methods

- **Outcome.** The **Science & models** page traces a forecast from its
  inputs to verification and links to focused methods pages. Use the
  [SnowMapper science documentation](https://snowmapper.ch/docs/science/) as
  the benchmark for scientific depth, source traceability and navigation.
- **Scope.** Cover forecast inputs and catchments, machine learning and models,
  and scientific references. Preserve previously shared anchors. Document
  persistence and event detection under **Forecast evaluation**, with examples
  labelled synthetic. Mark measured results as coming soon until T5 is ready.
  Use the existing GitHub Pages check and publication workflow.
- **Verification.** Review citations, link targets, headings, and phone-width
  readability. Verify the deployed pages without signing in.

## Phase 3 — Add results when a benchmark clears review

### T5 — Release the first approved benchmark

- **Outcome.** A reader can compare model skill against a named baseline at
  each reported lead time, with enough context to interpret the result.
- **Scope.** Start with one approved public-data or disclosure-cleared result.
  A Swiss public-data comparison is a candidate if its inputs and results
  clear that review. Prefer a shared forecast grid and a credible persistence
  baseline. Compare the same issue times, lead times, and observations with
  common observation quality criteria and target units. Each model uses the
  inputs that would have been available to it at issue time.
  Exclude cases with missing scoring observations or a missing forecast from
  both sides of the comparison. Report the resulting counts and exclusions.
  For ensemble-member forecasts, report mean CRPS and skill relative to
  persistence, computed as one minus the ratio of their mean CRPS values
  whenever the baseline mean is positive. Compare quantile forecasts using
  the finite-grid quantile score on a shared probability grid.
  For event detection, report hits, misses, false alarms, POD, FAR, and CSI
  at each lead time. Record the station threshold, its averaging basis, the
  probability cutoff, and exclusions. Match eligible pairs when comparing
  the model with persistence.
  Record training and evaluation separation, forcing type, sample counts,
  coverage gaps, metric definitions, and model versions. Before scoring,
  define the minimum number of independent periods needed to report
  uncertainty. For thinner evidence, report the comparison as descriptive.
  Limit each conclusion to the tested region and conditions. Document at
  least one measured limitation or failure mode with its sample size, lead
  time and uncertainty when the evidence supports it. Label operational
  forecasts, forecast-driven hindcasts, and reanalysis-driven experiments
  according to the evidence. Keep provisional rating-derived discharge in a separately
  qualified evaluation. Use aggregates or approved named stations according
  to the data owner's release decision.
- **Verification.** A hydrologist checks comparability and interpretation and
  the data owner clears the exact table or figure for publication. Record
  its sources, run provenance, limitations, and review date. Publish it
  under **Forecast evaluation** as soon as those checks pass, with a link
  from the relevant model card.
- **Baseline.** The public site has a synthetic CRPS example. The repository
  provides matched-grid persistence and evaluation tooling that can support
  a candidate comparison.

## Two-week milestone — Publish AquaCast's public method notes

### T6 — Publish selected documentation from the private AquaCast repository

- **Outcome.** By 20 December 2026, aim to give the first reviewed AquaCast
  method notes their own public URLs. The SAPPHIRE Flow methods release can
  ship as soon as T4 is verified. Benchmark publication follows its own evidence.
- **Scope.** The organization's plan supports Pages from private repositories.
  Check its publication policy and confirm the AquaCast
  maintainer and owner approval route at the start of the two-week window.
  Put the approved ML and CMAL documentation and its public assets in a
  dedicated `public-docs/` folder. Use a GitHub Actions build that uploads
  only an explicit list of approved files. Assign an AquaCast maintainer to
  review changes to that list and to the published material. Keep the AquaCast
  repository private. The expected site address is
  `https://hydrosolutions.github.io/aquacast/`. Use the verified URLs from the
  relevant SAPPHIRE Flow sections once both sites are ready.
  [GitHub Pages publishing sources](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site) ·
  [Custom GitHub Pages workflows](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)
- **Fallback.** If publication permission or content approval is pending at
  the target date, keep using the reviewed SAPPHIRE Flow guide and revisit the
  separate AquaCast release when the approval is available.
- **Verification.** Have the owner approve the exact files for public release.
  Compare the Pages artifact with that file list and check the final pages and
  links without signing in. Confirm the repository's visibility is private and
  record the deployed revision. Verify the cross-links after the SAPPHIRE Flow
  update.

## Phase 4 — Document the project origins and the Swiss test workflow

### T7 — Acknowledge co-development and publish a dated BAFU example

- **Outcome.** Readers can trace SAPPHIRE Flow to the operational experience of
  the SAPPHIRE Forecast Tools and follow one reproducible forecast-review
  exercise with public Swiss observations. This work can proceed while
  benchmark verification and the AquaCast publication are underway.
- **Scope.** Add a short **Project origins** note to **Overview**. Credit
  Kyrgyz Hydromet’s co-design of the SAPPHIRE Forecast Tools through the
  SDC-funded SAPPHIRE Central Asia project and link the reported operational
  use. Check the wording against the public accounts and continue to describe
  SAPPHIRE Flow itself as a system in testing.
  [Forecast Tools project origins](https://github.com/hydrosolutions/SAPPHIRE_Forecast_Tools#project-origins) ·
  [October 2026 operational update](https://www.hydrosolutions.ch/news/sapphire-central-asia-four-years-of-working-and-learning-together-with-the-national-hydromets).
- **Worked example.** Use one dated set of public BAFU observations and a fixed
  synthetic forecast. Label the forecast synthetic in the text, figures and
  any downloadable files. Identify the station, source, units, issue time
  and averaging window. Show the observation quality status where available
  and describe how to spot a missing reading. A single case demonstrates the
  review workflow. Keep measured skill results under T5 and consider any
  release of actual test forecasts under T8.
  [BAFU open data](https://data.bafu.admin.ch/en/) ·
  [Swiss demo quickstart](https://github.com/hydrosolutions/SAPPHIRE_flow#developer-quick-start).
- **Verification.** A hydrologist other than the author checks matched
  windows, units, synthetic labels, and how missing readings or quality
  flags are shown. Verify reuse and attribution terms for the chosen BAFU
  observations. Open the dated example and its links in a signed-out browser.
  Serve it as static content without requests to the keyed dashboard or API.

### T8 — Reassess public access to the BAFU forecast dashboard

- **Current recommendation.** Keep the live BAFU forecast dashboard behind a
  key while the displayed models await evaluation and quality-control checks. A dated
  case in the public docs gives readers a way to inspect the workflow at
  this stage.
- **Evidence for a decision.** Agree on the intended audience, use, stations,
  model versions and lead times. Evaluate the exact feeds proposed for
  public display on matched observations and against suitable persistence
  baselines, using the relevant T5 methods. Record the BAFU findings for
  this decision. Any public benchmark follows T5. Document missing cycles,
  coverage, and known failure modes, including misses and false alarms
  where thresholds are displayed. Verify what the dashboard shows when
  gauge or weather inputs are stale, quality flags are present, or a
  forecast is missing or superseded. Agree which values to label or
  withhold under those conditions and test that behavior.
- **Publication decision.** A hydrologist reviews the scoped evidence and the
  intended use. The owner decides whether to continue with keyed access or
  open a limited public view. Before any opening, check that readers can
  identify the observation source, issue and valid times, and quality status.
  State who issues official warnings and link to the authoritative source.
  Agree who can withdraw the view if its data or checks fail. Record the
  decision and the particular feeds it covers.
  [WMO hydrological forecast verification guidance](https://public.wmo.int/media/news/wmo-issues-guidelines-verification-of-hydrological-forecasts).

## Phase 5 — Trace a forecast from inputs to review

**Status:** Draft follow-up. T9 is the next public guide update. T10 checks
the behavior needed for T11. The benchmark and AquaCast method notes can
progress in parallel.

SnowMapper examples for planning include
[meteorological downscaling](https://snowmapper.ch/docs/science/downscaling/),
[forecast interpretation](https://snowmapper.ch/docs/manual/forecasts/),
[variables and units](https://snowmapper.ch/docs/reference/variables/),
[live status](https://snowmapper.ch/docs/operational/status/), and
[forecast schedules](https://snowmapper.ch/docs/operational/forecast-schedule/).

### T9 — Connect the input chain, forecaster example, and API response

- **Outcome.** A reader can follow one illustrative daily forecast from the
  inputs available at issue time to the quantiles shown in the manual and
  returned by the API.
- **Forecast inputs.** Extend **Forecast inputs & catchments** with one
  worked example for the public CMAL example configuration. Identify the
  example weather product, cycle and availability time. Show how gridded
  precipitation becomes a daily catchment input, which gauge readings are
  available by issue time, and how one static attribute gets its value and
  unit. Use an approved public or synthetic basin package. Record the exact
  example inputs, source versions, and spatial and temporal aggregation
  steps in the page or a versioned public fixture so a reader can reproduce
  the illustrated daily value. Attribute public data and label illustrative
  values and choices where shown.
- **Forecast and API.** Reuse the **Forecaster manual** forecast in the
  **Technical reference & API** example and link the two to the input
  walkthrough. Use the manual's fixed teaching values and label them
  synthetic. Show issue time, valid window, lead time, discharge units and
  the documented quantile fields.
  Explain derived values such as a lead time when the response carries the
  timestamps needed to calculate it. The dated BAFU exercise remains a
  separate lesson on matching forecasts and observations.
- **Verification.** Validate the example response against the maintained
  schema for the documented API endpoint. A hydrologist checks input
  alignment, units, daily windows, and agreement between the manual and
  response values. The Pages package must build, the three guides must
  cross-link correctly, and the examples must be readable at 320 pixels
  without horizontal scrolling of the page.

### T10 — Verify what a forecaster can see when data or forecasts are late

- **Evidence.** Check the supported forecast API in a local setup or with
  representative fixtures. Include the local demo review interface where it
  exposes those signals. Check a late gauge reading, delayed weather inputs,
  a failed forecast cycle, and an earlier forecast that remains available
  where supported.
- **Outcome.** For each case, record which timestamps, quality flags or
  statuses readers can see and when they need to check with the operator.
  Review those findings with an operator before using them in T11.

### T11 — Explain what to check when a forecast is late or unavailable

- **Outcome.** Add a short table to the **Forecaster manual**, linked from
  **When to use extra caution**. For each confirmed case, identify the signal,
  what the forecaster can conclude, and what to check next before relying on
  the forecast. Where the interface cannot establish freshness or diagnose
  a failure, direct the reader to the operator. Thresholds for lateness and
  escalation contacts belong in deployment guidance. Retain hydrologist
  review and the responsible agency's warning role.
- **Verification.** An operator and a hydrologist walk through the documented
  cases and confirm that the signals and actions match supported behavior.

## Starter literature

| Reader question | Primary source |
| --- | --- |
| How can a single model learn across many basins and use their attributes? | [Kratzert et al. (2019), regional learning and the entity-aware LSTM](https://doi.org/10.5194/hess-23-5089-2019). |
| How does a distributional model estimate streamflow uncertainty? | [Klotz et al. (2022), rainfall–runoff uncertainty and CMAL](https://doi.org/10.5194/hess-26-1673-2022). |
| What has been demonstrated in a separate large-scale flood forecasting study? | [Nearing et al. (2024), extreme floods in ungauged watersheds](https://doi.org/10.1038/s41586-024-07145-1). |
| What are the origins of large-sample hydrology benchmarks? | [Kratzert et al. (2023), Caravan](https://doi.org/10.1038/s41597-023-01975-w). |
| Where do the Nepal example's basin and climate inputs come from? | [Yamazaki et al. (2019), MERIT Hydro](https://doi.org/10.1029/2019WR024873), [Linke et al. (2019), HydroATLAS](https://doi.org/10.1038/s41597-019-0300-6), and [Muñoz-Sabater et al. (2021), ERA5-Land](https://doi.org/10.5194/essd-13-4349-2021). |
| How should distribution forecasts be verified? | [WMO guidance on hydrological forecast verification](https://library.wmo.int/records/item/69478-guidelines-on-the-verification-of-hydrological-forecasts) and [Ben Bouallègue et al. (2020), ensemble CRPS, equation 1](https://doi.org/10.1080/16000870.2019.1697165). |

## Dependencies

```json
{
  "T1": [],
  "T2": ["T1"],
  "T3": ["T1"],
  "T4": ["T2", "T3"],
  "T5": ["T4"],
  "T6": ["T4"],
  "T7": ["T4"],
  "T8": ["T7"],
  "T9": ["T4"],
  "T10": ["T4"],
  "T11": ["T9", "T10"]
}
```
