#!/usr/bin/env python3
"""Plan 800 M3 stage 2: run `cmal_global_subdaily_PT` on the input bundle.

Pure files in, pure files out. Needs the aquacast environment (torch,
forecast_interface), not the SAP3 one:

    /path/to/aquacast/.venv/bin/python scripts/m3_run_model.py \
        --bundle OUT_FROM_STAGE_1 --model-dir <cmal_global_subdaily_PT> \
        --out RUN_DIR [--device cpu|mps] [--max-issues N]

Every (gauge, ensemble member) of one issue is a pseudo-station ``<gauge>|<member>``
of ONE aquacast call (one issue per call: stations of one call share a timeline).
Outputs under --out:
  scoreboard_m3.parquet  pooled equal-weight member mixture (model
                         ``cmal_global_subdaily_PT``) and control member only
                         (``..._control``), Plan 804 long-table columns, valid
                         time = start + 3 h, q_min/q_max = pooled 5 % / 95 %.
  failures.csv           issues the model refused, with its message.
  diagnostics.csv        per-gauge train/serve seam diagnostics (stage 1 files).
  manifest.json          checkpoint hash, arguments, counts.
The Dropbox model folder is only read; a copy of the yaml with a dense quantile
grid is written under --out.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import sys
from pathlib import Path
from random import Random
from typing import Any

import numpy as np
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m3_core as core  # noqa: E402

log = logging.getLogger("m3_run_model")
MODEL = "cmal_global_subdaily_PT"
OUT_LEVELS = (0.05, 0.25, 0.5, 0.75, 0.95)
DENSE_K = 99


def naive(t: dt.datetime) -> dt.datetime:
    return t.replace(tzinfo=None)


def load_model(model_dir: Path, out: Path, device: str) -> tuple[Any, Any, Any]:
    import torch
    import yaml
    from aquacast.operational import AquacastModel, ModelTemplate

    cfg = yaml.safe_load((model_dir / "config.yaml").read_text())
    levels = [round(float(x), 6) for x in core.dense_levels(DENSE_K)]
    cfg["inference"]["quantile_levels"] = levels
    dense_yaml = out / "config_dense_quantiles.yaml"
    dense_yaml.write_text(yaml.safe_dump(cfg, sort_keys=False))
    template = ModelTemplate.from_yaml(dense_yaml)
    template.validate()
    model = AquacastModel(template, device=torch.device(device))
    artifact = model.deserialize_artifact(
        (model_dir / "checkpoints/best.pt").read_bytes()
    )
    return model, artifact, np.asarray(levels)


def series(
    fi: Any,
    unit: Any,
    name: str,
    pair: tuple[list[dt.datetime], Any],
    avail: dt.timedelta | None = None,
) -> Any:
    """`avail` marks an observed series: aquacast (pinned fc772226) nulls every
    observed value without an `available_at_us` column (UTC epoch microseconds
    at which the value became known = stamp + step), silently."""
    stamps, vals = pair
    frame = pl.DataFrame({"datetime": [naive(t) for t in stamps], name: list(vals)})
    if avail is not None:
        frame = frame.with_columns(
            (pl.col("datetime") + avail)
            .dt.replace_time_zone("UTC")
            .dt.epoch("us")
            .alias("available_at_us")
        )
    try:
        return fi.InputSeries(unit=unit, data=frame)
    except ValueError:
        # newer forecastinterface (the mini image) requires the literal 'UTC' zone
        aware = frame.with_columns(pl.col("datetime").dt.replace_time_zone("UTC"))
        return fi.InputSeries(unit=unit, data=aware)


def station_inputs(
    fi: Any,
    req: Any,
    *,
    statics: dict[str, float],
    area_km2: float,
    issue: dt.datetime,
    past3: pl.DataFrame,
    pastd: pl.DataFrame,
    fut3: pl.DataFrame,
    futd: pl.DataFrame,
) -> Any:
    """One pseudo-station's feed: 3-hourly and daily past/future legs."""
    p3 = past3.sort("start")
    pd_ = pastd.sort("day")
    f3 = fut3.sort("start")
    fd = futd.sort("day")
    past_starts = p3["start"].to_list()
    past_days = pd_["day"].to_list()
    q_step = core.m3s_to_mm_per_step(p3["q_m3s"].to_numpy(), area_km2)
    q_day = core.m3s_to_mm_per_day(pd_["q"].to_numpy(), area_km2)
    legs = {
        dt.timedelta(hours=core.STEP_H): (
            {
                "discharge": (past_starts, q_step),
                "precipitation": (past_starts, p3["precip"]),
                "mean_temperature": (past_starts, p3["t2m"]),
            },
            {
                "precipitation": (f3["start"].to_list(), f3["precip"]),
                "mean_temperature": (f3["start"].to_list(), f3["t2m"]),
            },
        ),
        dt.timedelta(days=1): (
            {
                "discharge": (past_days, q_day),
                "precipitation": (past_days, pd_["precip"]),
                "mean_temperature": (past_days, pd_["t2m"]),
            },
            {
                "precipitation": (fd["day"].to_list(), fd["precip"]),
                "mean_temperature": (fd["day"].to_list(), fd["t2m"]),
            },
        ),
    }
    dynamic = {}
    for td, spec in req.dynamic.items():
        spatial = spec.data[fi.SpatialRepresentation.BASIN_AVERAGE]
        past_cols, fut_cols = legs[td]
        past = {
            prod: {
                n: series(fi, v.unit, n, past_cols[n], td if n == "discharge" else None)
                for n, v in vs.items()
            }
            for prod, vs in spatial.past_known.items()
        }
        fut = {
            prod: {n: series(fi, v.unit, n, fut_cols[n]) for n, v in vs.items()}
            for prod, vs in spatial.future_known.items()
        }
        dynamic[td] = fi.SpatialInputs(
            data={
                fi.SpatialRepresentation.BASIN_AVERAGE: fi.DynamicInputs(
                    past_known=past, future_known=fut
                )
            }
        )
    static = {k: float(statics[k]) for k in req.static}
    return fi.StationInputs(static=static, dynamic=dynamic)


def quantile_frame_to_array(
    vo: Any, grid: np.ndarray
) -> tuple[list[dt.datetime], np.ndarray]:
    """Model quantile frame to (start stamps, (steps, K)) in mm per step."""
    frame = vo.quantiles.data.sort("datetime")
    level_cols = [c for c in frame.columns if c not in ("issue_datetime", "datetime")]
    by_level = {round(float(c), 6): c for c in level_cols}
    use = [by_level[round(float(x), 6)] for x in grid]
    return frame["datetime"].to_list(), frame.select(use).to_numpy().astype(np.float64)


def load_bundle(
    bundle: Path, gauges: list[str] | None
) -> dict[str, dict[str, pl.DataFrame]]:
    out: dict[str, dict[str, pl.DataFrame]] = {}
    for gdir in sorted((bundle / "gauges").iterdir()):
        if gauges and gdir.name not in gauges:
            continue
        out[gdir.name] = {p.stem: pl.read_parquet(p) for p in gdir.glob("*.parquet")}
    return out


def slice_issue(
    data: dict[str, pl.DataFrame], issue: dt.datetime, member: int
) -> dict[str, pl.DataFrame]:
    starts = core.bin_starts_before(issue)
    days = core.day_starts_before(issue)
    return {
        "past3": data["past3h"].filter(pl.col("start").is_in(starts)),
        "pastd": data["past_daily"].filter(pl.col("day").is_in(days)),
        "fut3": data["future3h"].filter(
            (pl.col("issue") == issue) & (pl.col("member_id") == member)
        ),
        "futd": data["future_daily"].filter(
            (pl.col("issue") == issue) & (pl.col("member_id") == member)
        ),
    }


def run_issue(
    fi: Any,
    model: Any,
    artifact: Any,
    grid: np.ndarray,
    issue: dt.datetime,
    bundle: dict[str, dict[str, pl.DataFrame]],
    statics: pl.DataFrame,
    *,
    require_all_members: bool = False,
) -> tuple[list[pl.DataFrame], str | None]:
    """With `require_all_members`, a gauge that got fewer member outputs than it had
    member inputs is left out (no forecast) instead of pooled over fewer members."""
    req = model.input_requirement
    stations: dict[str, Any] = {}
    meta: dict[str, tuple[str, int, float]] = {}
    n_inputs: dict[str, int] = {}
    for code, data in bundle.items():
        issues = data["issues"]
        row = issues.filter((pl.col("issue") == issue) & (pl.col("reason") == "ok"))
        if row.is_empty():
            continue
        srow = statics.filter(pl.col("station_code") == code).to_dicts()[0]
        members = (
            data["future3h"]
            .filter(pl.col("issue") == issue)["member_id"]
            .unique()
            .to_list()
        )
        n_inputs[code] = len(members)
        for m in sorted(members):
            key = f"{code}|{m}"
            stations[key] = station_inputs(
                fi,
                req,
                statics=srow,
                area_km2=srow["area_bafu_km2"],
                issue=issue,
                **slice_issue(data, issue, m),
            )
            meta[key] = (code, m, srow["area_bafu_km2"])
    if not stations:
        return [], None
    result = model.predict(
        artifact,
        inputs=fi.ModelInputs(stations=stations),
        issue_datetime=naive(issue),
        rng=Random(0),
    )
    if not isinstance(result, fi.ModelSuccess):
        return (
            [],
            f"{getattr(result, 'cause', '?')}: {getattr(result, 'message', '')[:400]}",
        )
    per_gauge: dict[str, dict[int, np.ndarray]] = {}
    stamps: list[dt.datetime] = []
    for key, (code, m, area) in meta.items():
        vo = result.output.variables.get(key, {}).get("discharge")
        if vo is None or vo.quantiles is None:
            continue
        stamps, mm = quantile_frame_to_array(vo, grid)
        per_gauge.setdefault(code, {})[m] = core.mm_per_step_to_m3s(mm, area)
    tables: list[pl.DataFrame] = []
    utc_stamps = [s.replace(tzinfo=dt.UTC) for s in stamps]
    for code, members in per_gauge.items():
        if require_all_members and len(members) < n_inputs[code]:
            log.warning(
                "gauge %s: %d of %d member outputs, left out",
                code,
                len(members),
                n_inputs[code],
            )
            continue
        stack = np.stack([members[m] for m in sorted(members)])
        pooled = core.pool_member_quantiles(stack, np.asarray(OUT_LEVELS))
        control = (
            core.quantile_at(members[0], grid, OUT_LEVELS) if 0 in members else None
        )
        for name, arr in ((MODEL, pooled), (f"{MODEL}_control", control)):
            if arr is None:
                continue
            tables.append(
                core.long_rows(
                    model=name,
                    station_code=code,
                    issue=issue,
                    start_stamps=utc_stamps,
                    q25=arr[:, 1],
                    q50=arr[:, 2],
                    q75=arr[:, 3],
                    q_min=arr[:, 0],
                    q_max=arr[:, 4],
                )
            )
    return tables, None


def seam_table(bundle: dict[str, dict[str, pl.DataFrame]]) -> pl.DataFrame:
    rows = []
    for code, data in bundle.items():
        d = data.get("stitch_diag")
        if d is None or d.is_empty():
            continue
        rows.append(
            {
                "station_code": code,
                "n_issues": d.height,
                "t2m_lead0_bias_c": d["t2m_lead0_diff_c"].mean(),
                "t2m_lead0_mae_c": d["t2m_lead0_diff_c"].abs().mean(),
                "seam_t2m_mean_diff_c": d["t2m_diff_c"].mean(),
                "seam_precip_fresh_over_older": (
                    d["precip_fresh_mm"].sum() / d["precip_older_mm"].sum()
                    if (d["precip_older_mm"].sum() or 0) > 0
                    else None
                ),
            }
        )
    return pl.DataFrame(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--bundle", type=Path, required=True)
    ap.add_argument("--model-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--gauges", default=None)
    ap.add_argument("--max-issues", type=int, default=None)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    args.out.mkdir(parents=True, exist_ok=True)
    import forecast_interface as fi

    gauges = args.gauges.split(",") if args.gauges else None
    bundle = load_bundle(args.bundle, gauges)
    statics = pl.read_parquet(args.bundle / "statics.parquet")
    model, artifact, grid = load_model(args.model_dir, args.out, args.device)
    issues = sorted(
        {
            i
            for d in bundle.values()
            for i in d["issues"].filter(pl.col("reason") == "ok")["issue"].to_list()
        }
    )
    if args.max_issues:
        issues = issues[: args.max_issues]
    tables: list[pl.DataFrame] = []
    failures: list[dict[str, str]] = []
    for n, issue in enumerate(issues, 1):
        got, error = run_issue(fi, model, artifact, grid, issue, bundle, statics)
        tables.extend(got)
        if error:
            failures.append({"issue": issue.isoformat(), "message": error})
        log.info(
            "issue %d/%d %s rows=%d %s",
            n,
            len(issues),
            issue,
            sum(t.height for t in got),
            error or "",
        )
    table = pl.concat(tables) if tables else pl.DataFrame()
    cols = [
        "source",
        "model",
        "station_code",
        "issue_time_utc",
        "valid_time_utc",
        "lead_hours",
        "q25",
        "q50",
        "q75",
        "q_min",
        "q_max",
    ]
    if table.height:
        table.select(cols).write_parquet(args.out / "scoreboard_m3.parquet")
    pl.DataFrame(failures, schema={"issue": pl.String, "message": pl.String}).write_csv(
        args.out / "failures.csv"
    )
    seam = seam_table(bundle)
    seam.write_csv(args.out / "diagnostics.csv")
    manifest = {
        "checkpoint_sha256": hashlib.sha256(
            (args.model_dir / "checkpoints/best.pt").read_bytes()
        ).hexdigest(),
        "args": {k: str(v) for k, v in vars(args).items()},
        "issues": len(issues),
        "failures": len(failures),
        "rows": table.height,
    }
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    with pl.Config(tbl_rows=60, tbl_cols=12, tbl_width_chars=200):
        print(seam)
    print(manifest)


if __name__ == "__main__":
    main()
