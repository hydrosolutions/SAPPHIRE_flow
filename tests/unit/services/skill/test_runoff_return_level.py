from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from sapphire_flow.services.skill.runoff_return_level import (
    complete_daily_annual_maxima,
    estimate_five_year_runoff,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AggregationMethod
from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
from sapphire_flow.types.hindcast_inputs import HistoricalSourcePeriod
from sapphire_flow.types.ids import StationId
from sapphire_flow.types.time_grid import PeriodLabel, TimeGrid
from tests.conftest import make_observation


class TestEstimateFiveYearRunoff:
    def test_interpolates_the_five_year_weibull_plotting_position(self) -> None:
        result = estimate_five_year_runoff(
            {1996: 60.0, 1992: 20.0, 1994: 40.0, 1993: 30.0, 1995: 50.0}
        )
        assert result.discharge_m3s == pytest.approx(58)
        assert result.years == (1992, 1993, 1994, 1995, 1996)

    def test_refuses_an_estimate_beyond_the_empirical_support(self) -> None:
        with pytest.raises(ValueError, match="at least four annual maxima"):
            estimate_five_year_runoff({1992: 20, 1993: 30, 1994: 40})

    @pytest.mark.parametrize("invalid", [-1.0, float("nan"), float("inf")])
    def test_refuses_invalid_maxima(self, invalid: float) -> None:
        with pytest.raises(ValueError, match="finite and non-negative"):
            estimate_five_year_runoff({1992: 20, 1993: 30, 1994: 40, 1995: invalid})


def test_annual_maxima_follow_the_configured_calendar_and_complete_years() -> None:
    local = ZoneInfo("Asia/Kolkata")
    start = datetime(1996, 1, 1, tzinfo=local)
    station = StationId(uuid4())
    source = HistoricalSourcePeriod(
        station_id=station,
        source="measured",
        parameter="discharge",
        period=ForecastPeriodDefinition(
            grid=TimeGrid(
                step=timedelta(days=1), phase=timedelta(hours=18, minutes=30)
            ),
            label=PeriodLabel.END,
            aggregation=AggregationMethod.MEAN,
        ),
        evidence="End-labelled daily averages",
        stored_label_shift=-timedelta(minutes=10),
    )
    observations = [
        make_observation(
            station_id=station,
            timestamp=ensure_utc(start + timedelta(days=i + 1, minutes=10)),
            value=float(i),
        )
        for i in range(366)
    ]
    now = ensure_utc(datetime(1997, 2, 1, tzinfo=UTC))
    assert complete_daily_annual_maxima(observations, source, local, now) == {1996: 365}
    assert (
        complete_daily_annual_maxima(observations, source, ZoneInfo("UTC"), now) == {}
    )
    assert complete_daily_annual_maxima(observations[:-1], source, local, now) == {}
    conflict = replace(observations[0], value=1.0)
    assert (
        complete_daily_annual_maxima([*observations, conflict], source, local, now)
        == {}
    )
