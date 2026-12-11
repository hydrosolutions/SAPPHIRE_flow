from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from sapphire_flow.cli import scoreboard
from tests.unit.services.scoreboard.frames import at, forecast, truth

if TYPE_CHECKING:
    from pathlib import Path

OBS = [1.0, 1.0, 1.0, 1.0, 20.0, 20.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]


def _write_inputs(tmp_path: Path) -> None:
    forecast(OBS[3:], source="m1", issue_h=3).write_parquet(tmp_path / "m1.parquet")
    truth(OBS).write_parquet(tmp_path / "truth.parquet")
    pl.DataFrame(
        {"station_code": ["A"], "grid_hours": [1], "level_m3s": [10.0]}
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
