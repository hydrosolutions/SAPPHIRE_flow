from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from sapphire_flow.services.scoreboard.schema import (
    load_model_configs,
    parse_forecast_table,
)
from tests.unit.services.scoreboard.frames import forecast

if TYPE_CHECKING:
    from pathlib import Path


class TestParseForecastTable:
    def test_missing_column_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="q75"):
            parse_forecast_table(forecast([1.0]).drop("q75"))

    def test_lead_is_derived_from_the_timestamps(self) -> None:
        frame = forecast([1.0, 2.0], issue_h=2).drop("lead_hours")
        assert parse_forecast_table(frame)["lead_hours"].to_list() == [1.0, 2.0]

    def test_optional_columns_are_added(self) -> None:
        frame = forecast([1.0]).drop("q_min", "q_max")
        assert parse_forecast_table(frame)["q_min"].to_list() == [None]


class TestModelConfig:
    def test_training_end_day_is_contaminated_until_its_end(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "models.toml"
        path.write_text("[models.m1]\ntraining_end = 2025-12-31\n\n[models.m2]\n")
        configs = load_model_configs(path)
        assert configs["m1"].training_end == date(2025, 12, 31)
        cutoff = configs["m1"].contaminated_before()
        assert cutoff is not None and cutoff.isoformat().startswith("2026-01-01T00:00")
        assert configs["m2"].contaminated_before() is None

    def test_stamp_shift_hours_accepts_numbers_and_rejects_text_and_bool(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "models.toml"
        path.write_text("[models.m1]\nstamp_shift_hours = 23\n[models.m2]\n")
        configs = load_model_configs(path)
        assert configs["m1"].stamp_shift_hours == 23.0
        assert configs["m2"].stamp_shift_hours == 0.0
        for bad in ('"23"', "true"):
            path.write_text(f"[models.m1]\nstamp_shift_hours = {bad}\n")
            with pytest.raises(ValueError, match="stamp_shift_hours"):
                load_model_configs(path)

    def test_bad_training_end_is_rejected(self, tmp_path: Path) -> None:
        path = tmp_path / "models.toml"
        path.write_text('[models.m1]\ntraining_end = "soon"\n')
        with pytest.raises(ValueError, match="training_end"):
            load_model_configs(path)
