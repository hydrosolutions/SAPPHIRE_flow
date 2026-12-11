from __future__ import annotations

from datetime import date

import polars as pl

from sapphire_flow.services.scoreboard.report import render_markdown
from sapphire_flow.services.scoreboard.schema import ModelConfig
from sapphire_flow.services.scoreboard.score import ScoreConfig, score_grid
from tests.unit.services.scoreboard.frames import forecast, truth

# Truth hours 1..12 with one flood (20 > level 10) at hours 5-6.
OBS = [1.0, 1.0, 1.0, 1.0, 20.0, 20.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]
LEVELS = {"A": 10.0}


def _value(
    scores: pl.DataFrame, source: str, metric: str, status: str = "clean"
) -> float | None:
    row = scores.filter(
        (pl.col("source") == source)
        & (pl.col("metric") == metric)
        & (pl.col("lead_bucket") == "all")
        & (pl.col("data_status") == status)
    )
    assert row.height == 1, (source, metric, status)
    return row["value"][0]


def _run(frames: list[pl.DataFrame], **kwargs: object) -> pl.DataFrame:
    cfg = ScoreConfig(grid_hours=1, **kwargs)  # type: ignore[arg-type]
    return score_grid(cfg, frames, truth(OBS, first_h=1.0), LEVELS).scores


class TestScoreGrid:
    def test_perfect_model_beats_persistence_and_bafu_is_paired(self) -> None:
        # model issues at hour 3; BAFU issued at hour 1 (age 2 h), forecasting the
        # truth exactly; persistence holds hour-1 truth (cut-off hour 1) = 1.0.
        model = forecast(OBS[3:], source="m1", issue_h=3)
        bafu = forecast(OBS[1:], source="bafu", issue_h=1)
        scores = _run([model, bafu])
        assert _value(scores, "m1", "mae") == 0.0
        assert _value(scores, "bafu", "mae") == 0.0
        assert _value(scores, "persistence", "mae") is not None
        assert _value(scores, "m1", "skill_vs_persistence") == 1.0
        assert _value(scores, "m1", "csi_q50") == 1.0
        assert _value(scores, "persistence", "csi_q50") == 0.0

    def test_few_events_are_labelled_descriptive_and_not_ranked(self) -> None:
        model = forecast(OBS[3:], source="m1", issue_h=3)
        scores = _run([model])
        labels = scores.filter(pl.col("source") == "m1")["label"].unique().to_list()
        assert labels == ["descriptive"]
        assert scores["rank"].drop_nulls().is_empty()

    def test_bafu_run_older_than_max_age_is_not_paired(self) -> None:
        model = forecast(OBS[8:], source="m1", issue_h=8)
        bafu = forecast(OBS[1:], source="bafu", issue_h=1)  # 7 h older
        scores = _run([model, bafu])
        assert scores.is_empty()

    def test_issue_before_training_end_is_contaminated_not_clean(self) -> None:
        # issue 2026-08-01 03:00: training end 08-01 contaminates it, 07-31 does not
        model = forecast(OBS[3:], source="m1", issue_h=3)
        models = {"m1": ModelConfig(model="m1", training_end=date(2026, 8, 1))}
        scores = _run([model], models=models)
        assert set(scores["data_status"].unique().to_list()) == {"contaminated"}
        clean = {"m1": ModelConfig(model="m1", training_end=date(2026, 7, 31))}
        assert set(_run([model], models=clean)["data_status"].unique().to_list()) == {
            "clean"
        }

    def test_source_coarser_than_the_grid_is_skipped(self) -> None:
        daily = forecast(
            [1.0, 1.0], source="daily", issue_h=0, step_h=24.0, first_lead_h=24.0
        )
        assert _run([daily]).is_empty()

    def test_markdown_lists_each_source_with_sample_size(self) -> None:
        model = forecast(OBS[3:], source="m1", issue_h=3)
        text = render_markdown(_run([model]))
        assert "| m1 |" in text
        assert "| persistence |" in text
        assert "Descriptive only" in text


class TestRanking:
    def test_ten_independent_events_give_ranks_for_clean_models(self) -> None:
        obs = [20.0 if (h - 10) % 30 == 0 else 1.0 for h in range(1, 331)]
        good, poor = [], []
        for k in range(1, 10):
            issue = 30 * k + 1
            window = obs[issue : issue + 20]  # truth hours issue+1 .. issue+20
            good.append(forecast(window, source="good", issue_h=issue))
            poor.append(forecast([1.0] * 20, source="poor", issue_h=issue))
        cfg = ScoreConfig(grid_hours=1)
        scores = score_grid(
            cfg, [pl.concat(good), pl.concat(poor)], truth(obs), LEVELS
        ).scores
        assert scores.filter(pl.col("metric") == "csi_q50")[
            "label"
        ].unique().to_list() == [
            "descriptive"
        ]  # 9 floods inside the scored windows -> not enough
        good.append(forecast(obs[301:321], source="good", issue_h=301))
        poor.append(forecast([1.0] * 20, source="poor", issue_h=301))
        scores = score_grid(
            cfg, [pl.concat(good), pl.concat(poor)], truth(obs), LEVELS
        ).scores
        ranks = scores.filter(
            (pl.col("metric") == "csi_q50") & pl.col("rank").is_not_null()
        )
        assert dict(zip(ranks["source"], ranks["rank"], strict=True)) == {
            "good": 1,
            "poor": 2,
        }


class TestSeveralModelsInOneSource:
    def test_models_sharing_a_source_name_are_scored_separately(self) -> None:
        good = forecast(OBS[3:], source="sap3", issue_h=3).with_columns(
            pl.lit("good").alias("model")
        )
        bad = forecast([1.0] * len(OBS[3:]), source="sap3", issue_h=3).with_columns(
            pl.lit("bad").alias("model")
        )
        scores = _run([pl.concat([good, bad])])
        mae = scores.filter(
            (pl.col("metric") == "mae") & (pl.col("lead_bucket") == "all")
        )
        by_model = {r["model"]: r for r in mae.iter_rows(named=True)}
        assert by_model["good"]["value"] == 0.0
        assert by_model["bad"]["value"] > 0.0
        assert by_model["good"]["n"] == by_model["bad"]["n"]
        assert by_model["good"]["n"] <= len(OBS[3:])

    def test_contamination_is_decided_per_model(self) -> None:
        a = forecast(OBS[3:], source="sap3", issue_h=3).with_columns(
            pl.lit("old").alias("model")
        )
        b = forecast(OBS[3:], source="sap3", issue_h=3).with_columns(
            pl.lit("new").alias("model")
        )
        models = {"old": ModelConfig(model="old", training_end=date(2026, 8, 1))}
        scores = _run([pl.concat([a, b])], models=models)
        status = scores.filter(
            (pl.col("metric") == "mae") & (pl.col("lead_bucket") == "all")
        )
        # same issue time: contaminated if ANY compared model is; both rows share it
        assert set(status["data_status"].to_list()) == {"contaminated"}


class TestStagesAndGrids:
    def test_dropped_rows_are_counted_per_stage_and_source(self) -> None:
        model = forecast(OBS[3:], source="m1", issue_h=3)  # leads 1..9
        short_truth = truth(OBS[:8], first_h=1.0)  # truth ends at hour 8
        bafu_old = forecast(OBS[1:], source="bafu", issue_h=-10)
        run = score_grid(
            ScoreConfig(grid_hours=1), [model, bafu_old], short_truth, LEVELS
        )
        assert run.dropped_rows["bafu/bafu"]["anchors_unpaired"] == 1
        # no BAFU pairs -> nothing is scored
        assert run.scores.is_empty()

    def test_missing_truth_rows_are_counted_for_the_model(self) -> None:
        model = forecast(OBS[3:], source="m1", issue_h=3)  # valid hours 4..12
        run = score_grid(
            ScoreConfig(grid_hours=1), [model], truth(OBS[:10], first_h=1.0), LEVELS
        )
        assert run.dropped_rows["m1/m1"]["no_truth"] == 2
        assert run.dropped_rows["m1/m1"]["horizon"] == 0

    def test_three_hour_grid_with_an_anchor_off_the_grid(self) -> None:
        obs = [1.0] * 6 + [20.0] * 3 + [1.0] * 15  # 24 hourly truth values
        # BAFU issued at hour 3 (on the 3 h grid); model issued at hour 4 (off it),
        # forecasting the truth exactly; BAFU is 1 h old at the model anchor.
        bafu = forecast(obs[3:], source="bafu", issue_h=3)
        model = forecast(obs[4:], source="m1", issue_h=4)
        cfg = ScoreConfig(grid_hours=3)
        run = score_grid(cfg, [model, bafu], truth(obs), LEVELS)
        mae = run.scores.filter(
            (pl.col("metric") == "mae") & (pl.col("lead_bucket") == "all")
        )
        by = {r["source"]: r for r in mae.iter_rows(named=True)}
        assert by["m1"]["value"] == 0.0
        assert by["bafu"]["n"] == by["m1"]["n"] > 0
        # leads count from the model issue time and blocks start at/after it
        assert by["bafu"]["median_bafu_age_h"] == 1.0

    def test_independent_events_only_count_scored_issue_times(self) -> None:
        # Flood at hours 5-6 is ongoing at the only issue time (hour 8, cut-off 6)
        model = forecast(OBS[8:], source="m1", issue_h=8)
        scores = _run([model])
        assert set(scores["n_independent_events"].to_list()) == {0}
