from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import polars as pl
import pytest

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.flows.compare_nepal_persistence import pair_complete_daily_hindcasts
from sapphire_flow.models.persistence_fallback import PERSISTENCE_QUANTILE_LEVELS
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ensemble import ForecastEnsemble
from sapphire_flow.types.enums import AggregationMethod, ForcingType
from sapphire_flow.types.forecast import HindcastForecast
from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
from sapphire_flow.types.ids import (
    PERSISTENCE_DAILY_GRID_MODEL_ID,
    ArtifactId,
    HindcastForecastId,
    ModelId,
    StationId,
)
from sapphire_flow.types.time_grid import PeriodLabel, TimeGrid


def daily_grid_hindcast(horizon: int = 15) -> HindcastForecast:
    station = StationId(uuid4())
    issue = ensure_utc(datetime(2019, 1, 3, tzinfo=UTC))
    step = timedelta(days=1)
    grid = TimeGrid(step=step, phase=timedelta(hours=18))
    ensemble = ForecastEnsemble.from_quantiles(
        station,
        issue,
        "discharge",
        "m³/s",
        step,
        pl.DataFrame(
            [
                {
                    "valid_time": grid.floor(issue) + index * step,
                    "value": 10.0,
                    "quantile": q,
                }
                for index in range(horizon)
                for q in PERSISTENCE_QUANTILE_LEVELS
            ]
        ),
        period_definition=ForecastPeriodDefinition(
            grid=grid,
            label=PeriodLabel.START,
            aggregation=AggregationMethod.MEAN,
        ),
    )
    return HindcastForecast(
        id=HindcastForecastId(uuid4()),
        station_id=station,
        model_id=PERSISTENCE_DAILY_GRID_MODEL_ID,
        model_artifact_id=ArtifactId(uuid4()),
        hindcast_step=issue,
        forcing_type=ForcingType.REANALYSIS,
        representation=ensemble.representation,
        hindcast_run_id=uuid4(),
        ensemble=ensemble,
        created_at=issue,
    )


@pytest.mark.parametrize("horizon", [10, 15])
def test_pairs_matching_current_and_historical_horizons(horizon: int) -> None:
    persistence = daily_grid_hindcast(horizon)
    cmal = replace(persistence, model_id=ModelId("cmal_nepal_static_encoder_20261123"))
    assert pair_complete_daily_hindcasts([cmal], [persistence]) == [(cmal, persistence)]


def test_rejects_mismatched_horizons() -> None:
    cmal = replace(
        daily_grid_hindcast(15), model_id=ModelId("cmal_nepal_static_encoder_20261123")
    )
    persistence = daily_grid_hindcast(10)
    with pytest.raises(ConfigurationError, match="no common complete daily"):
        pair_complete_daily_hindcasts([cmal], [persistence])


def test_equal_run_sizes_do_not_replace_matching_issue_times() -> None:
    first = daily_grid_hindcast()
    with pytest.raises(ConfigurationError, match="no common complete daily"):
        pair_complete_daily_hindcasts(
            [first],
            [replace(first, hindcast_step=first.hindcast_step + timedelta(days=1))],
        )
