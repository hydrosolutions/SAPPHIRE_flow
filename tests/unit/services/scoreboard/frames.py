"""Tiny synthetic frames for the scoreboard tests (answers known by hand)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl

from sapphire_flow.services.scoreboard.schema import parse_forecast_table

T0 = datetime(2026, 8, 1, 0, 0, tzinfo=UTC)


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def forecast(
    values: list[float],
    *,
    source: str = "m1",
    station: str = "A",
    issue_h: float = 0.0,
    first_lead_h: float = 1.0,
    step_h: float = 1.0,
    q25: list[float] | None = None,
    q75: list[float] | None = None,
) -> pl.DataFrame:
    valid = [at(issue_h + first_lead_h + i * step_h) for i in range(len(values))]
    return parse_forecast_table(
        pl.DataFrame(
            {
                "source": source,
                "model": source,
                "station_code": station,
                "issue_time_utc": [at(issue_h)] * len(values),
                "valid_time_utc": valid,
                "q25": q25 or values,
                "q50": values,
                "q75": q75 or values,
            }
        )
    )


def truth(
    values: list[float], *, station: str = "A", first_h: float = 1.0
) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "station_code": station,
            "valid_time_utc": [at(first_h + i) for i in range(len(values))],
            "truth": values,
        }
    ).with_columns(pl.col("valid_time_utc").cast(pl.Datetime("us", "UTC")))


MODEL = "cmal_global_subdaily_PT"


def shadow_table(
    *,
    issue_h: float = 3.0,
    n: int = 6,
    first_lead_h: float = 3.0,
    step_h: float = 3.0,
    icon: int = 1,
    model: str = MODEL,
    station: str = "A",
    value: float = 5.0,
) -> pl.DataFrame:
    issue = at(issue_h)
    valid = [issue + timedelta(hours=first_lead_h + i * step_h) for i in range(n)]
    return pl.DataFrame(
        {
            "source": "shadow",
            "model": model,
            "station_code": station,
            "issue_time_utc": [issue] * n,
            "valid_time_utc": valid,
            "lead_hours": [first_lead_h + i * step_h for i in range(n)],
            "q25": value,
            "q50": value,
            "q75": value,
            "q_min": value,
            "q_max": value,
            "icon_filled_days": icon,
        }
    ).with_columns(
        pl.col("issue_time_utc").cast(pl.Datetime("us", "UTC")),
        pl.col("valid_time_utc").cast(pl.Datetime("us", "UTC")),
    )
