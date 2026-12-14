from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import polars as pl
import pytest

from sapphire_flow.services.scoreboard import extract
from sapphire_flow.services.scoreboard.schema import parse_forecast_table
from sapphire_flow.services.scoreboard.score import ScoreConfig
from sapphire_flow.services.scoreboard.shadow import (
    DESCRIPTIVE_NOTE,
    LATENCY_CAVEAT,
    failure_counts,
    icon_split,
    render_shadow_report,
)
from tests.unit.services.scoreboard.frames import at, truth

if TYPE_CHECKING:
    from pathlib import Path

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


class TestShadowExtract:
    def test_keeps_source_model_and_icon_column_and_changes_nothing_else(
        self,
    ) -> None:
        raw = shadow_table()
        out = extract.shadow_forecasts_to_long(raw)
        assert out["source"].unique().to_list() == ["shadow"]
        assert out["model"].unique().to_list() == [MODEL]
        assert out["valid_time_utc"].to_list() == raw["valid_time_utc"].to_list()
        assert out["q50"].to_list() == raw["q50"].to_list()
        assert out["icon_filled_days"].to_list() == [1] * 6

    def test_second_model_row_passes_through(self) -> None:
        raw = pl.concat([shadow_table(), shadow_table(model="cmal_global_control")])
        out = extract.shadow_forecasts_to_long(raw)
        assert sorted(out["model"].unique().to_list()) == [
            "cmal_global_control",
            MODEL,
        ]

    def test_start_stamped_valid_time_is_refused(self) -> None:
        with pytest.raises(ValueError, match="interval END"):
            extract.shadow_forecasts_to_long(shadow_table(first_lead_h=0.0))

    def test_step_other_than_three_hours_is_refused(self) -> None:
        with pytest.raises(ValueError, match="3 h"):
            extract.shadow_forecasts_to_long(shadow_table(step_h=1.0, first_lead_h=1.0))

    def test_missing_icon_column_is_refused(self) -> None:
        with pytest.raises(ValueError, match="icon_filled_days"):
            extract.shadow_forecasts_to_long(shadow_table().drop("icon_filled_days"))

    def test_parse_forecast_table_still_drops_the_extra_column(self) -> None:
        out = extract.shadow_forecasts_to_long(shadow_table())
        assert "icon_filled_days" not in parse_forecast_table(out).columns


class TestHourlyFilesToTruth:
    @staticmethod
    def _write(base: Path, code: str, stamps: list[str], values: list[float]) -> None:
        d = base / "q_hourly" / code
        d.mkdir(parents=True)
        pl.DataFrame({"raw_timestamp_utc": stamps, "value_m3s": values}).write_parquet(
            d / "2026.parquet"
        )

    def test_start_stamp_becomes_end_stamp_and_first_directory_wins(
        self, tmp_path: Path
    ) -> None:
        a, b = tmp_path / "a", tmp_path / "b"
        self._write(a, "S", ["2026-12-13T00:00:00Z"], [1.0])
        self._write(
            b, "S", ["2026-12-13T00:00:00Z", "2026-12-13T01:00:00Z"], [9.0, 2.0]
        )
        out = extract.hourly_files_to_truth([a, b], ["S"], [2026])
        got = dict(
            zip(out["valid_time_utc"].to_list(), out["truth"].to_list(), strict=True)
        )
        assert got == {
            datetime(2026, 12, 13, 1, tzinfo=UTC): 1.0,
            datetime(2026, 12, 13, 2, tzinfo=UTC): 2.0,
        }


def _tables(icon_a: int, icon_b: int) -> tuple[list[pl.DataFrame], pl.DataFrame]:
    obs = [1.0, 1.0, 1.0, 1.0, 20.0, 20.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]
    sh_a = shadow_table(issue_h=3, n=3, station="A", icon=icon_a, value=1.0)
    sh_b = shadow_table(issue_h=3, n=3, station="B", icon=icon_b, value=10.0)
    raw = pl.concat([sh_a, sh_b])
    truth_all = pl.concat([truth(obs, station="A"), truth(obs, station="B")])
    return [extract.shadow_forecasts_to_long(raw)], truth_all


class TestIconSplit:
    cfg = ScoreConfig(grid_hours=3)
    levels = {"A": 10.0, "B": 10.0}

    def test_each_group_is_scored_on_its_own_gauge_issues(self) -> None:
        tables, truth_all = _tables(icon_a=0, icon_b=2)
        res = icon_split(self.cfg, tables, truth_all, self.levels, shadow_model=MODEL)
        assert [g.label for g in res] == ["0", ">0"]
        n = {g.label: g.n_gauge_issues for g in res}
        assert n == {"0": 1, ">0": 1}
        zero = res[0].scores.filter(
            (pl.col("source") == "shadow")
            & (pl.col("metric") == "mae")
            & (pl.col("lead_bucket") == "all")
        )
        assert zero["n"][0] > 0

    def test_empty_group_is_reported_with_zero_not_dropped(self) -> None:
        tables, truth_all = _tables(icon_a=1, icon_b=3)
        res = icon_split(self.cfg, tables, truth_all, self.levels, shadow_model=MODEL)
        zero = next(g for g in res if g.label == "0")
        assert zero.n_gauge_issues == 0 and zero.scores.is_empty()

    def test_persistence_is_in_each_group_on_the_same_sample(self) -> None:
        tables, truth_all = _tables(icon_a=0, icon_b=2)
        res = icon_split(self.cfg, tables, truth_all, self.levels, shadow_model=MODEL)
        for g in res:
            mae = g.scores.filter(
                (pl.col("metric") == "mae") & (pl.col("lead_bucket") == "all")
            )
            assert {"shadow", "persistence"} <= set(mae["source"].to_list())
            assert mae["n"].n_unique() == 1


class TestFailureCounts:
    def test_counts_by_reason_with_gauge_issues_and_issues(self) -> None:
        f = pl.DataFrame(
            {
                "issue_time_utc": [at(0), at(0), at(6)],
                "station_code": ["A", "B", "A"],
                "reason": ["past_discharge", "past_discharge", "past_weather"],
            }
        )
        out = failure_counts(f)
        by = {
            r["reason"]: (r["gauge_issues"], r["issues"])
            for r in out.iter_rows(named=True)
        }
        assert by == {"past_discharge": (2, 1), "past_weather": (1, 1)}


class TestRenderShadowReport:
    def test_carries_labels_sample_sizes_caveat_and_failures(self) -> None:
        tables, truth_all = _tables(icon_a=0, icon_b=2)
        res = icon_split(
            ScoreConfig(grid_hours=3), tables, truth_all, {"A": 10.0, "B": 10.0},
            shadow_model=MODEL,
        )  # fmt: skip
        fails = failure_counts(
            pl.DataFrame(
                {
                    "issue_time_utc": [at(0)],
                    "station_code": ["A"],
                    "reason": ["past_weather"],
                }
            )
        )
        text = render_shadow_report([(3, res)], fails, n_issues=1)
        assert LATENCY_CAVEAT in text and DESCRIPTIVE_NOTE in text
        assert "icon_filled_days = 0" in text and "icon_filled_days > 0" in text
        assert "past_weather" in text
        assert "| shadow/" in text and "| persistence |" in text
