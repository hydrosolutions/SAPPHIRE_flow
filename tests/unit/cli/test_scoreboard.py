from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl
import pytest

from sapphire_flow.cli import scoreboard
from sapphire_flow.services.scoreboard.score import LevelLeakageError
from tests.unit.services.scoreboard.frames import at, forecast, truth

if TYPE_CHECKING:
    from pathlib import Path

OBS = [1.0, 1.0, 1.0, 1.0, 20.0, 20.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]


def _write_inputs(tmp_path: Path, record_end_h: float = 0.0) -> None:
    forecast(OBS[3:], source="m1", issue_h=3).write_parquet(tmp_path / "m1.parquet")
    truth(OBS).write_parquet(tmp_path / "truth.parquet")
    pl.DataFrame(
        {
            "station_code": ["A"],
            "grid_hours": [1],
            "level_m3s": [10.0],
            "window_start": [at(2)],
            "record_end": [at(record_end_h)],
        }
    ).write_parquet(tmp_path / "levels.parquet")


class TestScoreCommand:
    def test_writes_scores_parquet_and_markdown(self, tmp_path: Path) -> None:
        _write_inputs(tmp_path)
        out = tmp_path / "out"
        code = scoreboard.main(
            [
                "score",
                "--forecasts", str(tmp_path / "m1.parquet"),
                "--truth", str(tmp_path / "truth.parquet"),
                "--levels", str(tmp_path / "levels.parquet"),
                "--grid-hours", "1",
                "--output-dir", str(out),
            ]
        )  # fmt: skip
        assert code == 0
        scores = pl.read_parquet(out / "scores.parquet")
        assert {"m1", "persistence"} <= set(scores["source"].to_list())
        assert "| m1 |" in (out / "scores.md").read_text()

    def test_grid_origin_is_refused_for_grids_other_than_24h(
        self, tmp_path: Path
    ) -> None:
        _write_inputs(tmp_path)
        with pytest.raises(SystemExit, match="24 h grid only"):
            scoreboard.main(
                [
                    "score",
                    "--forecasts", str(tmp_path / "m1.parquet"),
                    "--truth", str(tmp_path / "truth.parquet"),
                    "--levels", str(tmp_path / "levels.parquet"),
                    "--grid-hours", "3",
                    "--grid-origin-hours", "-1",
                    "--output-dir", str(tmp_path / "out"),
                ]
            )  # fmt: skip

    def test_report_renders_existing_scores(self, tmp_path: Path) -> None:
        _write_inputs(tmp_path)
        out = tmp_path / "out"
        scoreboard.main(
            [
                "score",
                "--forecasts", str(tmp_path / "m1.parquet"),
                "--truth", str(tmp_path / "truth.parquet"),
                "--levels", str(tmp_path / "levels.parquet"),
                "--grid-hours", "1",
                "--output-dir", str(out),
            ]
        )  # fmt: skip
        target = tmp_path / "report.md"
        scoreboard.main(
            ["report", "--scores", str(out / "scores.parquet"), "--output", str(target)]
        )
        assert "Grid 1 h" in target.read_text()


class TestLevelsCommand:
    def test_levels_come_from_the_pre_window_record_only(self, tmp_path: Path) -> None:
        n = int(6 * 365.25 * 24)
        record = pl.DataFrame(
            {
                "station_code": "A",
                "valid_time_utc": [at(i) for i in range(n)],
                "truth": [float(i % 100) for i in range(n)],
            }
        ).with_columns(pl.col("valid_time_utc").cast(pl.Datetime("us", "UTC")))
        record.write_parquet(tmp_path / "truth.parquet")
        scoreboard.main(
            [
                "extract", "levels",
                "--truth", str(tmp_path / "truth.parquet"),
                "--window-start", "2032-01-01",
                "--grid-hours", "1",
                "--output", str(tmp_path / "levels.parquet"),
            ]
        )  # fmt: skip
        levels = pl.read_parquet(tmp_path / "levels.parquet")
        assert levels["station_code"].to_list() == ["A"]
        assert 90 < levels["level_m3s"][0] < 99


class TestLevelLeakageGuard:
    def test_score_refuses_levels_whose_record_reaches_the_first_issue(
        self, tmp_path: Path
    ) -> None:
        _write_inputs(tmp_path, record_end_h=3.0)  # first issue is hour 3
        with pytest.raises(LevelLeakageError, match="not before the first issue"):
            scoreboard.main(
                [
                    "score",
                    "--forecasts", str(tmp_path / "m1.parquet"),
                    "--truth", str(tmp_path / "truth.parquet"),
                    "--levels", str(tmp_path / "levels.parquet"),
                    "--grid-hours", "1",
                    "--output-dir", str(tmp_path / "out"),
                ]
            )  # fmt: skip

    def test_levels_file_stores_the_cutoff_it_used(self, tmp_path: Path) -> None:
        n = int(6 * 365.25 * 24)
        pl.DataFrame(
            {
                "station_code": "A",
                "valid_time_utc": [at(i) for i in range(n)],
                "truth": [float(i % 100) for i in range(n)],
            }
        ).with_columns(
            pl.col("valid_time_utc").cast(pl.Datetime("us", "UTC"))
        ).write_parquet(tmp_path / "truth.parquet")
        scoreboard.main(
            [
                "extract", "levels",
                "--truth", str(tmp_path / "truth.parquet"),
                "--window-start", "2032-01-01",
                "--grid-hours", "1",
                "--output", str(tmp_path / "levels.parquet"),
            ]
        )  # fmt: skip
        row = pl.read_parquet(tmp_path / "levels.parquet").row(0, named=True)
        assert row["window_start"].year == 2032
        assert row["record_end"] < row["window_start"]
