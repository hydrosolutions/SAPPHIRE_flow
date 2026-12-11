"""Long-table contract and small config types for the scoreboard (Plan 804)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import Enum
from typing import TYPE_CHECKING

import polars as pl

if TYPE_CHECKING:
    from pathlib import Path

TS = pl.Datetime("us", "UTC")

FORECAST_COLUMNS: dict[str, pl.DataType | type[pl.DataType]] = {
    "source": pl.String,
    "model": pl.String,
    "station_code": pl.String,
    "issue_time_utc": TS,
    "valid_time_utc": TS,
    "lead_hours": pl.Float64,
    "q25": pl.Float64,
    "q50": pl.Float64,
    "q75": pl.Float64,
    "q_min": pl.Float64,
    "q_max": pl.Float64,
}
_REQUIRED = ("source", "model", "station_code", "issue_time_utc", "valid_time_utc")
_QUANTILES = ("q25", "q50", "q75")

BAFU_SOURCE = "bafu"
PERSISTENCE_SOURCE = "persistence"


class DataStatus(Enum):
    CLEAN = "clean"
    CONTAMINATED = "contaminated"


class SampleLabel(Enum):
    RANKED = "ranked"
    DESCRIPTIVE = "descriptive"


class DetectionQuantile(Enum):
    Q50 = "q50"
    Q75 = "q75"


def empty_forecast_table() -> pl.DataFrame:
    return pl.DataFrame(schema=FORECAST_COLUMNS)


def parse_forecast_table(frame: pl.DataFrame) -> pl.DataFrame:
    """Parse at the boundary: required columns present, types cast, lead derived."""
    missing = [c for c in (*_REQUIRED, *_QUANTILES) if c not in frame.columns]
    if missing:
        raise ValueError(f"forecast table is missing columns: {missing}")
    out = frame
    for name in ("q_min", "q_max"):
        if name not in out.columns:
            out = out.with_columns(pl.lit(None, dtype=pl.Float64).alias(name))
    out = out.with_columns(
        pl.col("issue_time_utc").cast(TS),
        pl.col("valid_time_utc").cast(TS),
        *(pl.col(c).cast(pl.Float64) for c in (*_QUANTILES, "q_min", "q_max")),
    )
    out = out.with_columns(
        (
            (pl.col("valid_time_utc") - pl.col("issue_time_utc")).dt.total_seconds()
            / 3600.0
        )
        .cast(pl.Float64)
        .alias("lead_hours")
    )
    return out.select(list(FORECAST_COLUMNS))


def native_step_hours(frame: pl.DataFrame) -> float:
    """Most common spacing between consecutive valid times of one run."""
    steps = (
        frame.sort("station_code", "issue_time_utc", "valid_time_utc")
        .with_columns(
            pl.col("valid_time_utc")
            .diff()
            .over("station_code", "issue_time_utc")
            .dt.total_seconds()
            .alias("_d")
        )
        .filter(pl.col("_d").is_not_null() & (pl.col("_d") > 0))["_d"]
    )
    if steps.is_empty():
        raise ValueError("cannot infer a step from a table with single-point runs")
    return float(steps.mode().sort()[0]) / 3600.0


def split_by_model(tables: list[pl.DataFrame]) -> dict[tuple[str, str], pl.DataFrame]:
    """One frame per (source, model); tables sharing a pair are concatenated."""
    out: dict[tuple[str, str], list[pl.DataFrame]] = {}
    for table in tables:
        if table.is_empty():
            continue
        for key, part in table.partition_by(
            "source", "model", as_dict=True, maintain_order=True
        ).items():
            out.setdefault((str(key[0]), str(key[1])), []).append(part)
    return {k: pl.concat(v) for k, v in out.items()}


@dataclass(frozen=True, kw_only=True, slots=True)
class ModelConfig:
    model: str
    training_end: date | None
    # Hours added to this model's valid times before comparing, for models whose step
    # equals the grid step (a daily model that stamps CET day D as D 00:00 UTC: +23).
    stamp_shift_hours: float = 0.0

    def contaminated_before(self) -> datetime | None:
        if self.training_end is None:
            return None
        return datetime.combine(
            self.training_end + timedelta(days=1), datetime.min.time(), UTC
        )


def load_model_configs(path: Path) -> dict[str, ModelConfig]:
    """TOML: ``[models.<name>]`` with optional ``training_end = 2025-12-31`` and
    ``stamp_shift_hours = 23``."""
    raw = tomllib.loads(path.read_text())
    models = raw.get("models", {})
    out: dict[str, ModelConfig] = {}
    for name, body in models.items():
        end = body.get("training_end")
        if end is not None and not isinstance(end, date):
            raise ValueError(f"models.{name}.training_end must be a TOML date")
        shift = body.get("stamp_shift_hours", 0.0)
        if isinstance(shift, bool) or not isinstance(shift, int | float):
            raise ValueError(f"models.{name}.stamp_shift_hours must be a number")
        out[name] = ModelConfig(
            model=name, training_end=end, stamp_shift_hours=float(shift)
        )
    return out
