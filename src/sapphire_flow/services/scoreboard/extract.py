"""Extractors (Plan 804 T2): sources to the long-table contract. Read-only."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

import polars as pl
import structlog

from sapphire_flow.services.forecast_lab.bafu_archive import (
    BafuArchiveRun,
    list_run_issued_ats,
    read_bafu_run,
)
from sapphire_flow.services.scoreboard.schema import (
    BAFU_SOURCE,
    empty_forecast_table,
    parse_forecast_table,
)
from sapphire_flow.types.enums import EnsembleRepresentation, QcStatus

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.forecast import OperationalForecast
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.observation import Observation

log = structlog.get_logger(__name__)

# Truth keeps suspect readings and drops failed ones (T1 d); unchecked are kept too
# (newest readings not yet through QC) and counted by the caller.
TRUTH_QC_STATUSES = (QcStatus.QC_PASSED, QcStatus.QC_SUSPECT, QcStatus.QC_UNCHECKED)


@dataclass(frozen=True, kw_only=True, slots=True)
class BafuExtraction:
    table: pl.DataFrame
    runs_read: int
    runs_unavailable: int


def extract_bafu(
    base_path: Path,
    station_codes: Iterable[str],
    *,
    start: UtcDatetime,
    end: UtcDatetime,
    issue_margin: timedelta = timedelta(hours=6),
) -> BafuExtraction:
    """Archived runs issued in ``[start - issue_margin, end]`` as long-table rows.

    The margin keeps the run a first model issue time pairs with (max BAFU age 6 h).

    No shifting: BAFU stamps are interval ends (Plan 804 T1 a)."""
    frames: list[pl.DataFrame] = []
    read = unavailable = 0
    for code in station_codes:
        for issued in sorted(
            t
            for t in list_run_issued_ats(base_path, code)
            if start - issue_margin <= t <= end
        ):
            run = read_bafu_run(base_path, code, issued_at=issued)
            if not isinstance(run, BafuArchiveRun):
                unavailable += 1
                continue
            read += 1
            frames.append(
                pl.DataFrame(
                    {
                        "source": BAFU_SOURCE,
                        "model": BAFU_SOURCE,
                        "station_code": code,
                        "issue_time_utc": [issued] * run.point_count,
                        "valid_time_utc": [p.valid_time for p in run.points],
                        "q25": [p.p25 for p in run.points],
                        "q50": [p.median for p in run.points],
                        "q75": [p.p75 for p in run.points],
                        "q_min": [p.minimum for p in run.points],
                        "q_max": [p.maximum for p in run.points],
                    },
                    schema_overrides={
                        c: pl.Float64 for c in ("q25", "q50", "q75", "q_min", "q_max")
                    },
                )
            )
    if not frames:
        return BafuExtraction(
            table=empty_forecast_table(), runs_read=0, runs_unavailable=unavailable
        )
    table = parse_forecast_table(pl.concat(frames)).filter(pl.col("q50").is_not_null())
    return BafuExtraction(table=table, runs_read=read, runs_unavailable=unavailable)


def observations_to_readings(
    observations: Iterable[Observation], station_code_by_id: Mapping[StationId, str]
) -> pl.DataFrame:
    """Measured readings (station_code, timestamp, value); failed ones dropped."""
    rows = [
        {
            "station_code": station_code_by_id[o.station_id],
            "timestamp": o.timestamp,
            "value": o.value,
        }
        for o in observations
        if o.value is not None and o.qc_status in TRUTH_QC_STATUSES
    ]
    return pl.DataFrame(
        rows,
        schema={
            "station_code": pl.String,
            "timestamp": pl.Datetime("us", "UTC"),
            "value": pl.Float64,
        },
    )


_TARGETS = {"q25": 0.25, "q50": 0.5, "q75": 0.75}


def _reduce_members(values: pl.DataFrame) -> pl.DataFrame:
    return values.group_by("valid_time").agg(
        *(pl.col("value").quantile(q, "linear").alias(n) for n, q in _TARGETS.items()),
        pl.col("value").min().alias("q_min"),
        pl.col("value").max().alias("q_max"),
    )


def _reduce_quantiles(values: pl.DataFrame) -> pl.DataFrame:
    """Nearest published quantile level for each target; min/max left empty."""
    levels = values["quantile"].unique().to_list()
    exprs: list[pl.Expr] = []
    for name, target in _TARGETS.items():
        nearest = min(levels, key=lambda q: abs(q - target))
        exprs.append(
            pl.col("value").filter(pl.col("quantile") == nearest).first().alias(name)
        )
    return (
        values.group_by("valid_time")
        .agg(*exprs)
        .with_columns(
            pl.lit(None, dtype=pl.Float64).alias("q_min"),
            pl.lit(None, dtype=pl.Float64).alias("q_max"),
        )
    )


def sap3_forecasts_to_long(
    forecasts: Iterable[OperationalForecast],
    station_code_by_id: Mapping[StationId, str],
    *,
    source: str = "sap3",
) -> pl.DataFrame:
    """Stored SAP3 forecasts reduced to q25/q50/q75.

    Members give empirical quantiles; quantile forecasts the nearest level."""
    frames: list[pl.DataFrame] = []
    for f in forecasts:
        values = f.ensemble.values
        reduced = (
            _reduce_members(values)
            if f.representation is EnsembleRepresentation.MEMBERS
            else _reduce_quantiles(values)
        )
        frames.append(
            reduced.rename({"valid_time": "valid_time_utc"}).with_columns(
                pl.lit(source).alias("source"),
                pl.lit(str(f.model_id)).alias("model"),
                pl.lit(station_code_by_id[f.station_id]).alias("station_code"),
                pl.lit(f.issued_at).alias("issue_time_utc"),
            )
        )
    if not frames:
        return empty_forecast_table()
    return parse_forecast_table(pl.concat(frames))
