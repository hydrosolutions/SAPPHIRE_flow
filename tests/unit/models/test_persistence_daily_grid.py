import json
from datetime import UTC, datetime, timedelta
from random import Random
from uuid import uuid4

import polars as pl
import pytest
from forecast_interface.interface import ModelFailure

from sapphire_flow.adapters.forecast_interface import ForecastInterfaceAdapter
from sapphire_flow.exceptions import (
    ConfigurationError,
    UnsupportedModelRequirementError,
)
from sapphire_flow.models.persistence_daily_grid import (
    DailyGridPersistenceModel,
    DailyPersistenceArtifact,
    daily_grid_persistence,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import StationId
from sapphire_flow.types.model import StationInputData, StationModelInputs


def _inputs() -> StationModelInputs:
    model = daily_grid_persistence()
    issue = ensure_utc(datetime(2020, 1, 3, tzinfo=UTC))
    return StationModelInputs(
        station_id=StationId(uuid4()),
        issue_time=issue,
        time_step=timedelta(days=1),
        forecast_horizon_steps=10,
        time_grid=model.data_requirements.time_grid,
        data=StationInputData(
            past_targets=pl.DataFrame(
                {
                    "timestamp": [issue - timedelta(hours=30)],
                    "discharge": [100.0],
                    "available_at_us:discharge": [
                        int((issue - timedelta(hours=6)).timestamp() * 1_000_000)
                    ],
                }
            ),
            past_dynamic=pl.DataFrame(),
            future_dynamic=pl.DataFrame(),
            static=None,
        ),
    )


class TestDailyGridPersistence:
    def test_ten_periods_match_nepal_se_cmal_and_engression(self) -> None:
        model = daily_grid_persistence()
        inputs = _inputs()
        outputs, state = model.predict(DailyPersistenceArtifact(), inputs, Random(1))
        ensemble = outputs["discharge"]
        leads = [
            (stamp - inputs.issue_time).total_seconds() / 3600
            for stamp in ensemble.values["valid_time"].unique().sort()
        ]
        assert leads == list(range(-6, 211, 24))
        assert len([lead for lead in leads if lead >= 0]) == 9
        assert ensemble.period_definition is not None
        assert ensemble.period_definition.grid.phase == timedelta(hours=18)
        assert (
            ensemble.values.filter(pl.col("quantile") == 0.5)["value"].to_list()
            == [100.0] * 10
        )
        assert state is None

    def test_missing_complete_period_is_typed_failure(self) -> None:
        adapter = daily_grid_persistence()
        inputs = adapter.evidence_inputs(_inputs())
        series = next(iter(inputs.stations.values())).dynamic[timedelta(days=1)]
        for dynamic in series.data.values():
            dynamic.past_known["obs"]["discharge"].data = dynamic.past_known["obs"][
                "discharge"
            ].data.with_columns(pl.lit(None, dtype=pl.Float64).alias("discharge"))
        result = DailyGridPersistenceModel().predict(
            DailyPersistenceArtifact(),
            inputs=inputs,
            issue_datetime=_inputs().issue_time,
            rng=Random(1),
        )
        assert isinstance(result, ModelFailure)
        assert "complete discharge period" in result.message

    @pytest.mark.parametrize("availability", [None, "late"])
    def test_unknown_or_late_availability_returns_failure(
        self, availability: str | None
    ) -> None:
        adapter = daily_grid_persistence()
        station = _inputs()
        inputs = adapter.evidence_inputs(station)
        series = next(iter(inputs.stations.values())).dynamic[timedelta(days=1)]
        value = (
            int((station.issue_time + timedelta(seconds=1)).timestamp() * 1_000_000)
            if availability
            else None
        )
        for dynamic in series.data.values():
            source = dynamic.past_known["obs"]["discharge"]
            source.data = source.data.with_columns(
                pl.lit(value, dtype=pl.Int64).alias("available_at_us")
            )
        result = DailyGridPersistenceModel().predict(
            DailyPersistenceArtifact(),
            inputs=inputs,
            issue_datetime=station.issue_time,
            rng=Random(1),
        )
        assert isinstance(result, ModelFailure)
        assert "unavailable" in result.message

    def test_artifact_roundtrip_preserves_grid_and_spread(self) -> None:
        model = DailyGridPersistenceModel()
        artifact = DailyPersistenceArtifact(spread_pct_per_step=0.02)
        restored = model.deserialize_artifact(model.serialize_artifact(artifact))
        assert restored == artifact
        assert restored.training_grid == artifact.training_grid

    def test_legacy_artifact_produces_ten_periods(self) -> None:
        legacy_hash = "f87ffbadc1ba053cf77e64c92f9305480aef2a5e7196dabd62853a583463587d"
        artifact = DailyPersistenceArtifact(spread_pct_per_step=0.03)
        legacy = json.dumps(
            {
                "version": 1,
                "config_hash": legacy_hash,
                "spread_pct_per_step": 0.03,
                "training_grid": artifact.training_grid.model_dump(mode="json"),
            }
        ).encode()
        model = daily_grid_persistence()
        assert model.serialize_artifact(artifact) == legacy
        forecasts, _ = model.predict(
            model.deserialize_artifact(legacy), _inputs(), Random(1)
        )
        assert forecasts["discharge"].forecast_horizon_steps == 10

    def test_past_only_requires_explicit_execution_horizon(self) -> None:
        with pytest.raises(
            UnsupportedModelRequirementError, match="explicit output horizon"
        ):
            ForecastInterfaceAdapter(DailyGridPersistenceModel())

    @pytest.mark.parametrize("horizon", [0, -1, True, 1.5])
    def test_invalid_execution_horizon_refused(self, horizon: int) -> None:
        with pytest.raises(ConfigurationError, match="positive integer"):
            ForecastInterfaceAdapter(
                DailyGridPersistenceModel(), output_horizon_steps=horizon
            )


@pytest.mark.parametrize("policy", ["recorded_only", "retrospective_closure"])
def test_real_hindcast_preparation_delivers_available_last_period(policy: str) -> None:
    from sapphire_flow.services.hindcast_inputs import prepare_hindcast_inputs
    from sapphire_flow.types.enums import AggregationMethod
    from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
    from sapphire_flow.types.hindcast_inputs import (
        HistoricalAvailabilityPolicy,
        HistoricalSourcePeriod,
    )
    from sapphire_flow.types.time_grid import PeriodLabel, TimeGrid
    from tests.conftest import make_observation

    model = daily_grid_persistence()
    issue = ensure_utc(datetime(2014, 1, 3, tzinfo=UTC))
    start = ensure_utc(issue - timedelta(hours=30))
    station_id = StationId(uuid4())
    observation = make_observation(
        station_id=station_id,
        timestamp=ensure_utc(start + timedelta(minutes=15)),
        value=100.0,
    )
    source = HistoricalSourcePeriod(
        station_id=station_id,
        source="measured",
        parameter="discharge",
        period=ForecastPeriodDefinition(
            grid=TimeGrid(
                step=timedelta(days=1), phase=timedelta(hours=18, minutes=15)
            ),
            label=PeriodLabel.START,
            aggregation=AggregationMethod.MEAN,
        ),
        input_support_displacement=timedelta(minutes=15),
        evidence="qualified ordinary manual archive",
    )
    prepared = prepare_hindcast_inputs(
        station_id=station_id,
        requirements=model.data_requirements,
        source_periods=(source,),
        availability_policy=HistoricalAvailabilityPolicy(policy),
        observations=[observation],
        forcing=[],
        start=start,
        end=ensure_utc(issue + timedelta(days=10)),
        static=None,
        observed_availability={observation.id: ensure_utc(issue - timedelta(hours=5))}
        if policy == "recorded_only"
        else None,
    )
    outputs, _ = model.predict(
        DailyPersistenceArtifact(), prepared.for_issue(issue, 10), Random(1)
    )
    ensemble = outputs["discharge"]
    assert ensemble.forecast_horizon_steps == 10
    assert (
        ensemble.values.filter(pl.col("quantile") == 0.5)["value"].to_list()
        == [100.0] * 10
    )
    assert min(ensemble.values["valid_time"]) == issue - timedelta(hours=6)


@pytest.mark.parametrize("spread", [-1.0, 0.075, 1.0, float("inf"), float("nan")])
def test_invalid_spread_refused(spread: float) -> None:
    with pytest.raises(ValueError, match="between 0 and"):
        DailyPersistenceArtifact(spread_pct_per_step=spread)


def test_largest_spread_retains_nonnegative_discharge() -> None:
    model = daily_grid_persistence()
    outputs, _ = model.predict(
        DailyPersistenceArtifact(spread_pct_per_step=1 / 13.5), _inputs(), Random(1)
    )
    assert outputs["discharge"].values["value"].min() >= 0


def test_grid_persistence_is_a_fallback_with_explicit_discovery() -> None:
    from sapphire_flow.services.model_registry import discover_models
    from sapphire_flow.types.ids import (
        FALLBACK_ASSIGNMENT_PRIORITIES,
        FALLBACK_MODEL_IDS,
        PERSISTENCE_DAILY_GRID_MODEL_ID,
    )

    assert PERSISTENCE_DAILY_GRID_MODEL_ID in FALLBACK_MODEL_IDS
    assert FALLBACK_ASSIGNMENT_PRIORITIES[PERSISTENCE_DAILY_GRID_MODEL_ID] == 90
    assert PERSISTENCE_DAILY_GRID_MODEL_ID not in discover_models()
    assert PERSISTENCE_DAILY_GRID_MODEL_ID in discover_models(
        include_evaluation_models=True
    )
