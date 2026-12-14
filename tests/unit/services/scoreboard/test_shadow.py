from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import polars as pl
import pytest

from sapphire_flow.services.scoreboard import extract
from sapphire_flow.services.scoreboard.schema import parse_forecast_table
from sapphire_flow.services.scoreboard.score import ScoreConfig
from sapphire_flow.services.scoreboard.shadow import (
    DESCRIPTIVE_NOTE,
    LATENCY_CAVEAT,
    IconGroup,
    failure_counts,
    failure_denominator,
    heartbeat_line,
    icon_split,
    icon_values,
    pick_shadow_model,
    render_shadow_report,
    replay_issues,
)
from tests.unit.services.scoreboard.frames import (
    MODEL,
    at,
    forecast,
    shadow_table,
    truth,
)

if TYPE_CHECKING:
    from pathlib import Path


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


OBS = [1.0, 1.0, 1.0, 1.0, 20.0, 20.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]
LEVELS = {"A": 10.0, "B": 10.0, "C": 10.0}


def _tables(
    *icons: int, with_bafu: bool = False
) -> tuple[list[pl.DataFrame], pl.DataFrame]:
    """One shadow gauge per icon value (A, B, C), optionally a BAFU run for all."""
    codes = "ABC"[: len(icons)]
    raw = pl.concat(
        [
            shadow_table(issue_h=3, n=3, station=c, icon=i, value=1.0)
            for c, i in zip(codes, icons, strict=True)
        ]
    )
    tables = [extract.shadow_forecasts_to_long(raw)]
    if with_bafu:
        tables += [
            forecast(OBS[1:], source="bafu", station=c, issue_h=1) for c in codes
        ]
    truth_all = pl.concat([truth(OBS, station=c) for c in codes])
    return tables, truth_all


def _split(*icons: int, with_bafu: bool = False) -> list[IconGroup]:
    tables, truth_all = _tables(*icons, with_bafu=with_bafu)
    return icon_split(
        ScoreConfig(grid_hours=3), tables, truth_all, LEVELS, shadow_model=MODEL
    )


class TestIconSplit:
    def test_default_groups_are_one_vs_two_to_three(self) -> None:
        res = _split(1, 2, 3)
        assert [g.label for g in res] == ["<=1", ">=2"]
        assert {g.label: g.n_issued for g in res} == {"<=1": 1, ">=2": 2}

    def test_value_counts_list_every_value_present(self) -> None:
        tables, _ = _tables(1, 1, 3)
        assert icon_values(tables, MODEL) == {1: 2, 3: 1}

    def test_group_without_gauge_issues_is_reported_with_zero(self) -> None:
        zero = next(g for g in _split(1, 1) if g.label == ">=2")
        assert zero.n_issued == 0 and zero.scores.is_empty()

    def test_bafu_and_persistence_share_the_sample_in_each_group(self) -> None:
        for g in _split(1, 2, with_bafu=True):
            mae = g.scores.filter(
                (pl.col("metric") == "mae") & (pl.col("lead_bucket") == "all")
            )
            assert {"shadow", "bafu", "persistence"} <= set(mae["source"].to_list())
            assert mae["n"].n_unique() == 1
            assert g.n_scored_rows == mae["n"][0]

    def test_bafu_rows_follow_the_group_not_the_whole_table(self) -> None:
        g_low, g_high = _split(1, 2, with_bafu=True)
        # one gauge each: the same number of scored rows, not double
        assert g_low.n_scored_rows == g_high.n_scored_rows

    def test_pooled_model_is_the_one_with_most_gauge_issues(self) -> None:
        raw = pl.concat(
            [
                shadow_table(station="A"),
                shadow_table(station="B"),
                shadow_table(station="A", model="control_only"),
            ]
        )
        assert pick_shadow_model([extract.shadow_forecasts_to_long(raw)]) == MODEL


class TestFailureCounts:
    failures = pl.DataFrame(
        {
            "issue_time_utc": [at(0), at(0), at(6), at(60)],
            "station_code": ["A", "B", "A", "A"],
            "reason": ["past_discharge", "past_discharge", "past_weather", "late"],
        }
    )

    def test_counts_share_and_denominator_inside_the_window(self) -> None:
        out = failure_counts(self.failures, at(0), at(12), forecast_gauge_issues=6)
        by = {r["reason"]: r for r in out.iter_rows(named=True)}
        assert set(by) == {"past_discharge", "past_weather"}  # 'late' is outside
        assert (
            by["past_discharge"]["gauge_issues"],
            by["past_discharge"]["issues"],
        ) == (2, 1)
        assert by["past_discharge"]["share"] == pytest.approx(2 / 9)

    def test_denominator_is_forecast_plus_failed_gauge_issues(self) -> None:
        assert failure_denominator(self.failures, at(0), at(12), 6) == 9


class TestHeartbeat:
    @staticmethod
    def _hb(issues: list[int], status: str = "ok") -> pl.DataFrame:
        return pl.DataFrame(
            {"issue_time_utc": [at(h) for h in issues], "status": status}
        ).with_columns(pl.col("issue_time_utc").cast(pl.Datetime("us", "UTC")))

    def test_missed_cycle_shows_as_expected_minus_present(self) -> None:
        line = heartbeat_line(self._hb([0, 6, 18]), at(0), at(18))
        assert "expected 4, present 3" in line and "missing: 2026-08-01 12Z" in line

    def test_complete_window_has_no_missing(self) -> None:
        line = heartbeat_line(self._hb([0, 6, 12]), at(0), at(12))
        assert "expected 3, present 3" in line and "missing: none" in line

    def test_status_counts_are_listed(self) -> None:
        assert "ok 2" in heartbeat_line(self._hb([0, 6]), at(0), at(6))


class TestRenderShadowReport:
    def _text(self, **kw: object) -> str:
        res = _split(1, 2, with_bafu=True)
        args: dict[str, object] = {
            "icon_counts": {1: 1, 2: 1},
            "failures": failure_counts(
                pl.DataFrame(
                    {
                        "issue_time_utc": [at(3)],
                        "station_code": ["C"],
                        "reason": ["past_weather"],
                    }
                ),
                at(0),
                at(12),
                forecast_gauge_issues=2,
            ),
            "denominator": 3,
            "heartbeat_line": "Heartbeat: expected 1, present 1, missing: none",
            "window": (at(0), at(12)),
            "n_issues": 1,
        }
        args.update(kw)
        return render_shadow_report([(3, res)], **args)  # type: ignore[arg-type]

    def test_carries_labels_counts_caveat_failures_and_heartbeat(self) -> None:
        text = self._text()
        assert LATENCY_CAVEAT in text and DESCRIPTIVE_NOTE in text
        assert "1: 1, 2: 1" in text
        assert "icon_filled_days <= 1" in text and "icon_filled_days >= 2" in text
        assert "issued" in text and "scored rows" in text
        assert "past_weather" in text and "33%" in text
        assert "Heartbeat: expected 1" in text
        assert "| shadow/" in text and "| bafu |" in text and "| persistence |" in text

    def test_missing_failures_file_is_said_not_shown_empty(self) -> None:
        text = self._text(failures=None)
        assert "failures file not given" in text
        assert "| reason |" not in text

    def test_caveat_names_the_fresher_discharge_and_the_replay_count(self) -> None:
        assert "2 h fresher" in LATENCY_CAVEAT and "flattered" in LATENCY_CAVEAT
        text = self._text(replays_excluded=2)
        assert "Replay issues (manual --replace reruns) excluded: 2" in text


class TestReplayIssues:
    def test_only_replay_rows_are_returned(self) -> None:
        beat = pl.DataFrame(
            {"issue_time_utc": [at(3), at(9)], "run_mode": ["replay", "live"]}
        )
        assert replay_issues(beat) == [at(3)]

    def test_heartbeat_without_the_column_or_with_nulls_has_no_replays(self) -> None:
        assert replay_issues(pl.DataFrame({"issue_time_utc": [at(3)]})) == []
        nulls = pl.DataFrame(
            {"issue_time_utc": [at(3)], "run_mode": [None]},
            schema={"issue_time_utc": pl.Datetime("us", "UTC"), "run_mode": pl.String},
        )
        assert replay_issues(nulls) == []
