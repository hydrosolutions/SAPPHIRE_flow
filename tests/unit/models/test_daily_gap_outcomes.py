"""Plan 810 outcome table: what each daily model does with a gap in the past
discharge window. The table is the spec; ``True`` = the model forecasts."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import polars as pl
import pytest

from sapphire_flow.adapters import forecast_interface as fi_boundary
from sapphire_flow.exceptions import (
    ConfigurationError,
    InsufficientObservationsError,
    ModelOutputError,
)
from sapphire_flow.models.climatology_fallback import ClimatologyFallbackModel
from sapphire_flow.models.linear_regression_daily import LinearRegressionDaily
from sapphire_flow.models.nwp_regression import NwpRainfallRunoff, NwpRegression
from sapphire_flow.models.persistence_fallback import PersistenceFallbackModel
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import StationId
from sapphire_flow.types.model import (
    StationInputData,
    StationModelInputs,
    StationTrainingData,
)
from tests.unit.models.test_nwp_regression import _fit

if TYPE_CHECKING:
    from collections.abc import Callable

_STEP = timedelta(days=1)
_ISSUE = ensure_utc(datetime(2024, 6, 8, tzinfo=UTC))
_SID = StationId("outcome_station")
_REFUSALS = (InsufficientObservationsError, ModelOutputError, ConfigurationError)

_MODELS = (
    "nwp_regression",
    "nwp_rainfall_runoff",
    "linear_regression_daily",
    "persistence_fallback",
    "climatology_fallback",
)

_V = 10.0
_N: float | None = None
# Seven daily rows, oldest to newest, as the superset frame delivers them.
_SCENARIOS: dict[str, tuple[list[float | None] | None, tuple[bool, ...]]] = {
    "no_gap": ([_V] * 7, (True, True, True, True, True)),
    "interior_two_day_hole": (
        [_V, _V, _V, _N, _N, _V, _V],
        (False, True, False, True, True),
    ),
    "newest_day_missing": ([_V] * 6 + [_N], (False, True, False, True, True)),
    "newest_three_missing": ([_V] * 4 + [_N] * 3, (False, True, False, True, True)),
    "newest_four_missing": ([_V] * 3 + [_N] * 4, (False, True, False, False, True)),
    "window_empty": (None, (False, False, False, False, True)),
}


def _inputs(discharge: list[float | None] | None) -> StationModelInputs:
    future_ts = [_ISSUE + (k + 1) * _STEP for k in range(5)]
    if discharge is None:
        past_targets = pl.DataFrame()
        past_dynamic = pl.DataFrame()
    else:
        past_ts = [_ISSUE - (len(discharge) - i) * _STEP for i in range(len(discharge))]
        past_targets = pl.DataFrame(
            {"timestamp": past_ts, "discharge": pl.Series(discharge, dtype=pl.Float64)}
        ).with_columns(pl.col("timestamp").cast(pl.Datetime("us", "UTC")))
        past_dynamic = pl.DataFrame({"timestamp": past_ts}).with_columns(
            pl.col("timestamp").cast(pl.Datetime("us", "UTC"))
        )
    future = pl.DataFrame(
        {
            "timestamp": future_ts,
            "precipitation": [2.0] * 5,
            "temperature": [5.0] * 5,
        }
    ).with_columns(pl.col("timestamp").cast(pl.Datetime("us", "UTC")))
    return StationModelInputs(
        station_id=_SID,
        data=StationInputData(
            past_targets=past_targets,
            past_dynamic=past_dynamic,
            future_dynamic=future,
            static=None,
        ),
        issue_time=_ISSUE,
        forecast_horizon_steps=5,
        time_step=_STEP,
    )


def _training_data() -> StationTrainingData:
    base = datetime(2022, 1, 1, tzinfo=UTC)
    ts = [ensure_utc(base + timedelta(days=i)) for i in range(400)]
    rng = random.Random(1)
    return StationTrainingData(
        past_targets=pl.DataFrame(
            {"timestamp": ts, "discharge": [max(0.1, rng.gauss(10.0, 2.0)) for _ in ts]}
        ),
        past_dynamic=pl.DataFrame({"timestamp": ts}),
        future_dynamic=pl.DataFrame({"timestamp": ts[:5]}),
        static=None,
        time_step=_STEP,
        val_start=None,
    )


def _fi_runner(variant: type) -> Callable[[StationModelInputs], object]:
    adapter = fi_boundary.adapt_if_fi(
        variant(), station_code_resolver=lambda _sid: "gauge"
    )
    assert isinstance(adapter, fi_boundary.ForecastInterfaceAdapter)
    artifact = _fit(variant())
    return lambda inputs: adapter.predict(artifact, inputs, random.Random(0))


def _native_runner(model: object) -> Callable[[StationModelInputs], object]:
    artifact = model.train(_training_data(), {}, random.Random(0))  # type: ignore[attr-defined]
    return lambda inputs: model.predict(artifact, inputs, random.Random(0))  # type: ignore[attr-defined]


@pytest.fixture(scope="module")
def runners() -> dict[str, Callable[[StationModelInputs], object]]:
    return {
        "nwp_regression": _fi_runner(NwpRegression),
        "nwp_rainfall_runoff": _fi_runner(NwpRainfallRunoff),
        "linear_regression_daily": _native_runner(LinearRegressionDaily()),
        "persistence_fallback": _native_runner(PersistenceFallbackModel()),
        "climatology_fallback": _native_runner(ClimatologyFallbackModel()),
    }


@pytest.mark.parametrize("scenario", list(_SCENARIOS))
@pytest.mark.parametrize("model_name", _MODELS)
def test_outcome_table(
    runners: dict[str, Callable[[StationModelInputs], object]],
    scenario: str,
    model_name: str,
) -> None:
    discharge, expected = _SCENARIOS[scenario]
    forecasts = expected[_MODELS.index(model_name)]
    run = runners[model_name]

    if forecasts:
        result = run(_inputs(discharge))
        assert result is not None
    else:
        with pytest.raises(_REFUSALS):
            run(_inputs(discharge))
