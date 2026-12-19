from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import polars as pl
import pytest

from sapphire_flow.cli import scoreboard
from sapphire_flow.services.scoreboard.report import render_markdown
from sapphire_flow.services.scoreboard.schema import parse_forecast_table
from sapphire_flow.services.scoreboard.score import LevelLeakageError
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import PipelineCheckType, PipelineHealthStatus
from sapphire_flow.types.pipeline import PipelineHealthRecord
from tests.unit.services.scoreboard.frames import at, forecast, shadow_table, truth

if TYPE_CHECKING:
    from collections.abc import Callable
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


class TestShadowCommands:
    @staticmethod
    def _shadow_dir(tmp_path: Path) -> Path:
        d = tmp_path / "shadow"
        d.mkdir()
        pl.concat(
            [
                shadow_table(issue_h=3, n=3, station="A", icon=1, value=1.0),
                shadow_table(issue_h=3, n=3, station="B", icon=2, value=1.0),
            ]
        ).write_parquet(d / "forecasts.parquet")
        pl.DataFrame(
            {
                "issue_time_utc": [at(3), at(3)],
                "station_code": ["C", "D"],
                "reason": ["past_weather", "past_discharge"],
            }
        ).write_parquet(d / "failures.parquet")
        pl.DataFrame({"issue_time_utc": [at(3)], "status": ["ok"]}).with_columns(
            pl.col("issue_time_utc").cast(pl.Datetime("us", "UTC"))
        ).write_parquet(d / "heartbeat.parquet")
        return d

    def _score(
        self, tmp_path: Path, *extra: str, shadow_dir: Path | None = None
    ) -> tuple[int, Path]:
        d = shadow_dir or self._shadow_dir(tmp_path)
        shadow_pq = tmp_path / "shadow.parquet"
        scoreboard.main(
            ["extract", "shadow", "--shadow-dir", str(d), "--output", str(shadow_pq)]
        )
        pl.concat([truth(OBS, station="A"), truth(OBS, station="B")]).write_parquet(
            tmp_path / "truth.parquet"
        )
        pl.DataFrame(
            {
                "station_code": ["A", "B"],
                "grid_hours": [3, 3],
                "level_m3s": [10.0, 10.0],
                "window_start": [at(2), at(2)],
                "record_end": [at(0), at(0)],
            }
        ).write_parquet(tmp_path / "levels.parquet")
        out = tmp_path / "out"
        code = scoreboard.main(
            [
                "score",
                "--forecasts", str(shadow_pq),
                "--truth", str(tmp_path / "truth.parquet"),
                "--levels", str(tmp_path / "levels.parquet"),
                "--grid-hours", "3",
                "--output-dir", str(out),
                *extra,
            ]
        )  # fmt: skip
        return code, out

    def test_extract_shadow_writes_the_long_table_with_icon_column(
        self, tmp_path: Path
    ) -> None:
        d = self._shadow_dir(tmp_path)
        out = tmp_path / "shadow.parquet"
        assert (
            scoreboard.main(
                ["extract", "shadow", "--shadow-dir", str(d), "--output", str(out)]
            )
            == 0
        )
        got = pl.read_parquet(out)
        assert got["source"].unique().to_list() == ["shadow"]
        assert "icon_filled_days" in got.columns

    def test_score_prints_split_failures_heartbeat_and_caveat(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        d = tmp_path / "shadow"
        code, out = self._score(
            tmp_path,
            "--shadow-failures", str(d / "failures.parquet"),
            "--shadow-heartbeat", str(d / "heartbeat.parquet"),
        )  # fmt: skip
        text = capsys.readouterr().out
        assert code == 0
        assert "icon_filled_days <= 1" in text and "icon_filled_days >= 2" in text
        assert "1: 1, 2: 1" in text
        assert "past_weather" in text and "about 7 h after" in text
        assert "expected 1, present 1" in text
        assert text.endswith((out / "shadow_report.md").read_text())

    def test_report_states_the_fresher_discharge_caveat(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._score(tmp_path)
        assert "short-lead skill is flattered" in capsys.readouterr().out

    def test_extract_shadow_excludes_replay_issues_and_says_how_many(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        d = self._shadow_dir(tmp_path)
        pl.concat(
            [
                pl.read_parquet(d / "forecasts.parquet"),
                shadow_table(issue_h=9, n=3, station="A", icon=1, value=1.0),
            ]
        ).write_parquet(d / "forecasts.parquet")
        pl.DataFrame(
            {
                "issue_time_utc": [at(3), at(9)],
                "status": ["ok", "ok"],
                "run_mode": ["live", "replay"],
            }
        ).with_columns(
            pl.col("issue_time_utc").cast(pl.Datetime("us", "UTC"))
        ).write_parquet(d / "heartbeat.parquet")
        out = tmp_path / "shadow.parquet"
        args = ["extract", "shadow", "--shadow-dir", str(d), "--output", str(out)]
        scoreboard.main(args)
        assert pl.read_parquet(out)["issue_time_utc"].n_unique() == 1
        assert "replay issues excluded: 1" in capsys.readouterr().out
        scoreboard.main([*args, "--include-replays"])
        assert pl.read_parquet(out)["issue_time_utc"].n_unique() == 2
        assert "replay issues excluded: 0" in capsys.readouterr().out

    def test_extract_shadow_with_an_old_heartbeat_without_run_mode_excludes_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        d = self._shadow_dir(tmp_path)  # heartbeat has no run_mode column
        out = tmp_path / "shadow.parquet"
        scoreboard.main(
            ["extract", "shadow", "--shadow-dir", str(d), "--output", str(out)]
        )
        assert "replay issues excluded: 0" in capsys.readouterr().out
        assert pl.read_parquet(out).height > 0

    def test_window_with_no_shadow_rows_is_a_message_not_a_crash(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, out = self._score(tmp_path, "--window-start", "2027-01-01T00:00:00")
        text = capsys.readouterr().out
        assert code == 0
        assert "No shadow forecasts" in text
        assert (out / "scores.parquet").exists()
        assert text.endswith((out / "shadow_report.md").read_text())

    def test_window_cuts_the_scored_shadow_sample(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        d = self._shadow_dir(tmp_path)
        pl.concat(
            [
                pl.read_parquet(d / "forecasts.parquet"),
                shadow_table(issue_h=9, n=3, station="A", icon=1, value=1.0),
            ]
        ).write_parquet(d / "forecasts.parquet")
        self._score(tmp_path, "--window-end", "2026-08-01T04:00:00", shadow_dir=d)
        text = capsys.readouterr().out
        assert "(1 with a shadow forecast)" in text
        assert "scores.md / scores.parquet cover" in text

    def test_replay_issues_do_not_count_in_failures(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        d = self._shadow_dir(tmp_path)
        pl.concat(
            [
                pl.read_parquet(d / "forecasts.parquet"),
                shadow_table(issue_h=9, n=3, station="A", icon=1, value=1.0),
            ]
        ).write_parquet(d / "forecasts.parquet")
        pl.DataFrame(
            {
                "issue_time_utc": [at(3), at(9)],
                "status": ["ok", "ok"],
                "run_mode": ["replay", "live"],
            }
        ).with_columns(
            pl.col("issue_time_utc").cast(pl.Datetime("us", "UTC"))
        ).write_parquet(d / "heartbeat.parquet")
        pl.read_parquet(d / "failures.parquet").with_columns(
            pl.col("issue_time_utc").cast(pl.Datetime("us", "UTC"))
        ).write_parquet(d / "failures.parquet")
        self._score(
            tmp_path,
            "--shadow-failures", str(d / "failures.parquet"),
            "--shadow-heartbeat", str(d / "heartbeat.parquet"),
            shadow_dir=d,
        )  # fmt: skip
        text = capsys.readouterr().out
        assert "past_weather" not in text
        assert "Replay issues (manual --replace reruns) excluded: 1" in text

    def test_bafu_run_issued_before_the_window_still_pairs(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        bafu = tmp_path / "bafu.parquet"
        forecast(OBS[1:], source="bafu", station="A", issue_h=1).write_parquet(bafu)
        forecast(OBS[1:], source="bafu", station="B", issue_h=1).write_parquet(
            tmp_path / "bafu_b.parquet"
        )
        pl.concat(
            [pl.read_parquet(bafu), pl.read_parquet(tmp_path / "bafu_b.parquet")]
        ).write_parquet(bafu)
        self._score(tmp_path, "--forecasts", str(bafu))
        text = capsys.readouterr().out
        assert "| bafu |" in text
        assert "Window: issues 2026-08-01 03Z to 2026-08-01 03Z (1 with" in text

    def test_without_failures_file_the_report_says_so(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._score(tmp_path)
        assert "failures file not given" in capsys.readouterr().out

    def test_without_a_shadow_table_nothing_extra_is_printed_or_written(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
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
        assert "icon_filled_days" not in capsys.readouterr().out
        assert not (out / "shadow_report.md").exists()
        scores = pl.read_parquet(out / "scores.parquet")
        assert (out / "scores.md").read_text() == render_markdown(scores)


class TestShadowSap3Merge:
    """Plan 805 A9 / D7: `extract shadow --sap3-model-id` (the DB read faked)."""

    MODEL_ID = "cmal_global_subdaily_pt"

    def _fake_db(
        self,
        monkeypatch: pytest.MonkeyPatch,
        detail: dict[str, dict[str, object]] | None = None,
    ) -> None:
        issue = at(9)
        sap3_long = parse_forecast_table(
            pl.DataFrame(
                {
                    "source": "sap3",
                    "model": self.MODEL_ID,
                    "station_code": "A",
                    "issue_time_utc": [issue] * 3,
                    # START-stamped, as the A5b finding expects
                    "valid_time_utc": [
                        issue + timedelta(hours=3 * i) for i in range(3)
                    ],
                    "q25": 1.0,
                    "q50": 1.0,
                    "q75": 1.0,
                }
            )
        )
        record = PipelineHealthRecord(
            check_type=PipelineCheckType.SHADOW_ISSUE,
            checked_at=ensure_utc(at(17)),
            status=PipelineHealthStatus.WARNING,
            subject=self.MODEL_ID,
            detail=detail
            or {
                "A": {"reason": "ok", "detail": None, "icon_filled_days": 3},
                "E": {
                    "reason": "inputs_unavailable",
                    "detail": "past_discharge",
                    "icon_filled_days": None,
                },
            },
            cycle_time=ensure_utc(issue),
            created_at=ensure_utc(at(17)),
        )
        monkeypatch.setattr(
            scoreboard, "_read_sap3_shadow", lambda *_a: (sap3_long, [record])
        )

    def test_merged_table_and_failures_one_source_per_issue(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._fake_db(monkeypatch)
        d = TestShadowCommands._shadow_dir(tmp_path)
        out, failures = tmp_path / "shadow.parquet", tmp_path / "failures.parquet"
        code = scoreboard.main(
            [
                "extract", "shadow", "--shadow-dir", str(d), "--output", str(out),
                "--sap3-model-id", self.MODEL_ID,
                "--switch-at", "2026-08-01T06:00:00",
                "--end", "2026-08-02T00:00:00",
                "--failures-output", str(failures),
            ]
        )  # fmt: skip
        assert code == 0
        got = pl.read_parquet(out)
        per_issue = sorted(
            got.group_by("station_code", "issue_time_utc")
            .agg(pl.col("icon_filled_days").first(), pl.col("lead_hours").min())
            .rows()
        )
        assert per_issue == [
            ("A", at(3), 1, 3.0),
            ("A", at(9), 3, 3.0),  # SAP3, shifted +3 h to the END stamp
            ("B", at(3), 2, 3.0),
        ]
        assert got["model"].unique().to_list() == [self.MODEL_ID]
        assert sorted(
            pl.read_parquet(failures).select("station_code", "reason").rows()
        ) == [("C", "past_weather"), ("D", "past_discharge"), ("E", "past_discharge")]

    @pytest.mark.parametrize(
        "option",
        [
            ["--switch-at", "2026-08-01T06:00:00"],
            ["--end", "2026-08-02T00:00:00"],
            ["--sap3-valid-shift-hours", "0"],
            ["--failures-output", "f.parquet"],
        ],
    )
    def test_sap3_options_without_a_model_are_refused(
        self, tmp_path: Path, option: list[str]
    ) -> None:
        d = TestShadowCommands._shadow_dir(tmp_path)
        with pytest.raises(SystemExit, match="need --sap3-model-id"):
            scoreboard.main(
                [
                    "extract", "shadow", "--shadow-dir", str(d),
                    "--output", str(tmp_path / "x.parquet"), *option,
                ]
            )  # fmt: skip

    def test_stored_forecast_without_ok_entry_is_excluded_not_a_failure(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A's forecast is stored (an earlier run) but the only record of the
        issue says A failed (a rerun): no icon, so excluded and counted; and
        stored, so not a failure."""
        self._fake_db(
            monkeypatch,
            detail={
                "A": {"reason": "model_failure", "detail": None},
                "E": {"reason": "model_failure", "detail": None},
            },
        )
        d = TestShadowCommands._shadow_dir(tmp_path)
        out, failures = tmp_path / "shadow.parquet", tmp_path / "failures.parquet"
        scoreboard.main(
            [
                "extract", "shadow", "--shadow-dir", str(d), "--output", str(out),
                "--sap3-model-id", self.MODEL_ID,
                "--switch-at", "2026-08-01T06:00:00",
                "--end", "2026-08-01T12:00:00",
                "--failures-output", str(failures),
            ]
        )  # fmt: skip
        printed = capsys.readouterr().out
        assert "without icon_filled_days, excluded: 1" in printed
        assert pl.read_parquet(out).filter(pl.col("issue_time_utc") == at(9)).is_empty()
        sap3_failed = pl.read_parquet(failures).filter(
            pl.col("issue_time_utc") == at(9)
        )
        assert sap3_failed["station_code"].to_list() == ["E"]

    def test_issues_with_and_without_discharge_gaps_are_reported_apart(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        self._fake_db(
            monkeypatch,
            detail={
                "A": {
                    "reason": "ok",
                    "detail": None,
                    "icon_filled_days": 3,
                    "discharge_missing_days": 1,
                    "discharge_missing_bins": 2,
                    "discharge_imported_hours": 7,
                },
            },
        )
        d = TestShadowCommands._shadow_dir(tmp_path)
        out = tmp_path / "shadow.parquet"
        scoreboard.main(
            [
                "extract", "shadow", "--shadow-dir", str(d), "--output", str(out),
                "--sap3-model-id", self.MODEL_ID,
                "--switch-at", "2026-08-01T06:00:00",
                "--end", "2026-08-02T00:00:00",
                "--failures-output", str(tmp_path / "failures.parquet"),
            ]
        )  # fmt: skip
        printed = capsys.readouterr().out
        assert "gauge-issues without_discharge_gaps: 0 " in printed
        assert (
            "gauge-issues with_discharge_gaps: 1 (with imported hourly means: 1)"
            in printed
        )
        sap3_rows = pl.read_parquet(out).filter(pl.col("issue_time_utc") == at(9))
        assert sap3_rows.select(
            "discharge_missing_days", "discharge_missing_bins"
        ).unique().rows() == [(1, 2)]

    def test_degraded_issues_are_a_separate_row_and_leave_the_headline(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        self._fake_db(
            monkeypatch,
            detail={
                "A": {
                    "reason": "ok",
                    "detail": None,
                    "icon_filled_days": 3,
                    "discharge_missing_days": 0,
                    "discharge_missing_bins": 0,
                    "discharge_imported_hours": 0,
                    "degraded_input": True,
                    "degraded_newest": "newest_bin",
                },
            },
        )
        d = TestShadowCommands._shadow_dir(tmp_path)
        out = tmp_path / "shadow.parquet"
        scoreboard.main(
            [
                "extract", "shadow", "--shadow-dir", str(d), "--output", str(out),
                "--sap3-model-id", self.MODEL_ID,
                "--switch-at", "2026-08-01T06:00:00",
                "--end", "2026-08-02T00:00:00",
                "--failures-output", str(tmp_path / "failures.parquet"),
            ]
        )  # fmt: skip
        printed = capsys.readouterr().out
        assert "gauge-issues degraded_input: 1 " in printed
        assert "gauge-issues without_discharge_gaps: 0 " in printed
        assert pl.read_parquet(out).filter(pl.col("issue_time_utc") == at(9)).is_empty()

    def test_issues_without_a_record_are_printed(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        self._fake_db(monkeypatch)  # one record, issue 09Z (off the 6 h grid)
        d = TestShadowCommands._shadow_dir(tmp_path)
        scoreboard.main(
            [
                "extract", "shadow", "--shadow-dir", str(d),
                "--output", str(tmp_path / "shadow.parquet"),
                "--sap3-model-id", self.MODEL_ID,
                "--switch-at", "2026-08-01T06:00:00",
                "--end", "2026-08-01T18:00:00",
                "--failures-output", str(tmp_path / "failures.parquet"),
            ]
        )  # fmt: skip
        assert (
            "6 h issues without a SHADOW_ISSUE record: 2 2026-08-01 06Z 2026-08-01 12Z"
            in capsys.readouterr().out
        )

    def test_a_full_page_of_records_is_refused(self) -> None:
        class _Store:
            def append_health_record(self, record: PipelineHealthRecord) -> None:
                raise NotImplementedError

            def fetch_recent(
                self, check_type: PipelineCheckType | None = None, limit: int = 100
            ) -> list[PipelineHealthRecord]:
                record = PipelineHealthRecord(
                    check_type=PipelineCheckType.SHADOW_ISSUE,
                    checked_at=ensure_utc(at(9)),
                    status=PipelineHealthStatus.OK,
                    subject=self.__class__.__name__,
                    detail={},
                    cycle_time=ensure_utc(at(6)),
                    created_at=ensure_utc(at(9)),
                )
                return [record] * limit

        with pytest.raises(SystemExit, match="3 SHADOW_ISSUE records read"):
            scoreboard._fetch_shadow_issue_records(_Store(), limit=3)  # pyright: ignore[reportPrivateUsage]

    def test_model_without_switch_at_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._fake_db(monkeypatch)
        d = TestShadowCommands._shadow_dir(tmp_path)
        with pytest.raises(SystemExit, match="needs --switch-at"):
            scoreboard.main(
                [
                    "extract", "shadow", "--shadow-dir", str(d),
                    "--output", str(tmp_path / "x.parquet"),
                    "--sap3-model-id", self.MODEL_ID,
                ]
            )  # fmt: skip


class TestExtractSap3ExcludesShadowModels:
    """Plan 805 A5e: `extract sap3` leaves out `shadow_model_ids` unless
    `--model-id` names one (the DB read faked)."""

    DAILY = "daily_model"
    SHADOW = "cmal_global_subdaily_pt"

    @pytest.fixture
    def models_in_output(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> Callable[..., set[str]]:
        from contextlib import nullcontext
        from types import SimpleNamespace

        from sapphire_flow.config import deployment
        from sapphire_flow.db import engine
        from sapphire_flow.services.forecast_lab import db_sources
        from sapphire_flow.types.enums import EnsembleRepresentation

        def stored(model_id: str) -> SimpleNamespace:
            values = pl.DataFrame(
                {
                    "valid_time": [ensure_utc(at(10))],
                    "quantile": [0.5],
                    "value": [1.0],
                }
            ).with_columns(pl.col("valid_time").cast(pl.Datetime("us", "UTC")))
            return SimpleNamespace(
                station_id="s1",
                model_id=model_id,
                issued_at=ensure_utc(at(9)),
                representation=EnsembleRepresentation.QUANTILES,
                ensemble=SimpleNamespace(values=values),
            )

        forecasts = [stored(self.DAILY), stored(self.SHADOW)]
        stores = SimpleNamespace(
            forecast_store=SimpleNamespace(
                fetch_forecasts_in_range=lambda *_a, **_k: forecasts
            )
        )
        monkeypatch.setattr(
            engine,
            "create_engine_from_env",
            lambda: SimpleNamespace(connect=nullcontext),
        )
        monkeypatch.setattr(scoreboard, "_db_stores", lambda _conn: stores)
        monkeypatch.setattr(
            db_sources,
            "fetch_eligible_stations",
            lambda _stores: [SimpleNamespace(id="s1", code="A")],
        )
        monkeypatch.setattr(
            deployment,
            "load_config",
            lambda *_a: SimpleNamespace(shadow_model_ids=frozenset({self.SHADOW})),
        )

        def run(*extra: str) -> set[str]:
            out = tmp_path / "sap3.parquet"
            scoreboard.main(
                ["extract", "sap3", "--start", "2026-01-01", "--end", "2026-02-01",
                 "--output", str(out), *extra]
            )  # fmt: skip
            return set(pl.read_parquet(out)["model"].to_list())

        return run

    def test_unfiltered_extract_has_no_shadow_rows(
        self, models_in_output: Callable[..., set[str]]
    ) -> None:
        assert models_in_output() == {self.DAILY}

    def test_naming_the_shadow_model_returns_it(
        self, models_in_output: Callable[..., set[str]]
    ) -> None:
        assert models_in_output("--model-id", self.SHADOW) == {self.SHADOW}

    def test_naming_the_daily_model_returns_only_it(
        self, models_in_output: Callable[..., set[str]]
    ) -> None:
        assert models_in_output("--model-id", self.DAILY) == {self.DAILY}


class TestHourlyFilesCommand:
    def test_802_files_then_live_file_with_the_seam_and_window(
        self, tmp_path: Path
    ) -> None:
        def write(base: Path, stamps: list[str], values: list[float]) -> None:
            d = base / "q_hourly" / "S"
            d.mkdir(parents=True)
            pl.DataFrame(
                {"raw_timestamp_utc": stamps, "value_m3s": values}
            ).write_parquet(d / "2026.parquet")

        write(
            tmp_path / "h802",
            ["2026-12-01T22:00:00Z", "2026-12-01T23:00:00Z"],
            [1.0, 2.0],
        )
        # the live file repeats the last 802 hour with another value, then continues
        write(
            tmp_path / "live",
            ["2026-12-01T23:00:00Z", "2026-12-02T00:00:00Z", "2026-12-20T00:00:00Z"],
            [99.0, 3.0, 4.0],
        )
        out = tmp_path / "truth.parquet"
        code = scoreboard.main(
            [
                "extract", "hourly-files",
                "--hourly-dir", str(tmp_path / "h802"),
                "--hourly-dir", str(tmp_path / "live"),
                "--start", "2026-12-01T00:00:00", "--end", "2026-12-10T00:00:00",
                "--output", str(out),
            ]
        )  # fmt: skip
        assert code == 0
        got = pl.read_parquet(out).sort("valid_time_utc")
        # start stamps become end stamps (+1 h); the 802 value wins at the seam; the
        # 12-20 row is outside the window
        assert got["truth"].to_list() == [1.0, 2.0, 3.0]
        assert got["valid_time_utc"].dt.hour().to_list() == [23, 0, 1]


class TestHourlyFilesAcrossNewYear:
    @staticmethod
    def _write(base: Path, year: int, stamps: list[str], values: list[float]) -> None:
        d = base / "q_hourly" / "S"
        d.mkdir(parents=True, exist_ok=True)
        pl.DataFrame({"raw_timestamp_utc": stamps, "value_m3s": values}).write_parquet(
            d / f"{year}.parquet"
        )

    def _extract(self, tmp_path: Path, start: str, end: str) -> pl.DataFrame:
        self._write(
            tmp_path / "h",
            2026,
            ["2026-12-31T22:00:00Z", "2026-12-31T23:00:00Z"],
            [1.0, 2.0],
        )
        self._write(
            tmp_path / "h",
            2027,
            ["2027-01-01T00:00:00Z", "2027-01-01T01:00:00Z"],
            [3.0, 4.0],
        )
        out = tmp_path / "truth.parquet"
        scoreboard.main(
            [
                "extract", "hourly-files",
                "--hourly-dir", str(tmp_path / "h"),
                "--start", start, "--end", end,
                "--output", str(out),
            ]
        )  # fmt: skip
        return pl.read_parquet(out).sort("valid_time_utc")

    def test_window_across_new_year_reads_both_year_files(self, tmp_path: Path) -> None:
        got = self._extract(tmp_path, "2026-12-30T00:00:00", "2027-01-05T00:00:00")
        assert got["truth"].to_list() == [1.0, 2.0, 3.0, 4.0]

    def test_window_starting_at_new_year_still_has_the_hour_ending_at_midnight(
        self, tmp_path: Path
    ) -> None:
        # the hour 23:00-24:00 of 12-31 is stamped 2027-01-01 00:00 but lives in 2026
        got = self._extract(tmp_path, "2027-01-01T00:00:00", "2027-01-05T00:00:00")
        assert got["truth"].to_list() == [2.0, 3.0, 4.0]
