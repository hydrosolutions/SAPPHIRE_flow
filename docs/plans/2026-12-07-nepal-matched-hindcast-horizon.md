---
status: READY
created: 2026-12-07
---

# Match Nepal hindcast and forecast horizons

Use ten daily periods for the initial historical comparison. The Nepal staging
SE CMAL and Engression issue of 7 December 2026 both retained ten periods
starting at leads −6 to 210 hours. This is a fixed evaluation choice for the
2012–2019 ERA5-Land replay. An archived forecast evaluation uses the complete
periods available from its original weather issue.

## Expose the existing horizon option

Add an optional `forecast_horizon_steps` argument to the hindcast flow and pass
it through the station and group tasks to their existing service arguments.
The omitted value keeps each model's declared default. An explicit value must
be a strict integer at the Prefect boundary and between the declared floor and
ceiling. Reuse `resolve_required_steps` for the floor. Exact and undeclared
models retain their declared horizon when called through the flow. Keep the
direct service contract, input qualification, issue timing, artifact checks,
stored output validation and ForecastInterface behavior.

Test explicit group and station horizon threading, omitted defaults and refusal
of invalid or unsupported values, including type coercion at the decorated flow
boundary. Use distinct run IDs for different horizons; the hindcast store
replaces values when reusing a run ID and issue.

## Evaluate the historical comparison

Verify a ten-period Engression canary against the active checkpoint. Preserve
all twenty members. Staging stored all 21 gauges with ten periods and 20
members at leads −6 to 210 on 4 January 2013. Replay Engression and SE CMAL
on the same eligible issue dates in 2013–2019 for twenty gauges and 2012 for
Barhbise. Use `issue_batch_size=1` for the shortened Aquacast runs. The first
multi-issue Engression batch failed the period contract after the single-issue
canary passed. Daily-grid persistence
keeps its fixed output; use its first ten periods for matched tests. The existing
two-model fifteen-period comparison does not run this cohort. Use the matching
cases for three-model comparison, and keep Engression's individual continuous
and ensemble skill available on its own qualified run. Keep
straddling and future periods identifiable. Match issue, gauge, physical period,
lead and observation reference. Report training exposure as unknown where the
artifact supplies no lineage.

Dry-run the fifteen gauges outside the existing threshold pilot. Use dated
reported-level crossings and the separately named Q5 runoff event where
qualified. Preserve gauges and thresholds held for lack of source or support.
Recompute publication from the selected matched runs. The existing event
scorer intersects samples at each lead; later persistence-only periods provide
no matched scores. Verify the results and threshold context through the
staging reviewer API. Keep this historical work independent of the 2020–2026
provisional archive reader.

An independent Codex review confirmed the flow-only validation boundary,
the existing comparison-flow limits and the need for new run IDs per horizon.
The staging canary verified the live model's output contract before bulk work.

```json
{"phases":[{"id":"expose-horizon","depends_on":[]},{"id":"qualify-matched-runs","depends_on":["expose-horizon"]},{"id":"publish-threshold-skill","depends_on":["qualify-matched-runs"]}]}
```
