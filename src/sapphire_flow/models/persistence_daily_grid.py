from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import polars as pl
from forecast_interface.common import (
    AggregationMethod,
    PeriodLabel,
    SpatialRepresentation,
    TimeAnchor,
    TimeGrid,
    TrainingGridDeclaration,
    Unit,
)
from forecast_interface.input import InputRequirement, ModelInputs
from forecast_interface.input.requirement import DynamicInputSpec, SpatialInputSpec
from forecast_interface.input.target import OutputRepresentation, TargetSpec
from forecast_interface.input.variable import PastKnownVariable
from forecast_interface.interface import ArtifactScope, ModelFailure, ModelSuccess
from forecast_interface.interface.failure import FailureCause
from forecast_interface.output.metadata import VariableMetadata
from forecast_interface.output.model_output import ModelOutput
from forecast_interface.output.status import VariableStatus
from forecast_interface.output.variable_output import QuantileData, VariableOutput

from sapphire_flow.adapters.forecast_interface import ForecastInterfaceAdapter
from sapphire_flow.models.persistence_fallback import PERSISTENCE_QUANTILE_LEVELS

if TYPE_CHECKING:
    from collections.abc import Mapping
    from random import Random

    from forecast_interface.interface.artifact import TrainedArtifact
    from forecast_interface.interface.result import ModelResult

_STEP = timedelta(days=1)
_ORIGIN = timedelta(hours=18)
_HORIZON = 10
_MAX_ARTIFACT_SPREAD = 1 / 13.5
_GRID = TimeGrid(step=_STEP, origin=_ORIGIN, label=PeriodLabel.START)


@dataclass(frozen=True, kw_only=True, slots=True)
class DailyPersistenceArtifact:
    spread_pct_per_step: float = 0.05

    def __post_init__(self) -> None:
        if (
            not math.isfinite(self.spread_pct_per_step)
            or not 0 <= self.spread_pct_per_step <= _MAX_ARTIFACT_SPREAD
        ):
            raise ValueError(
                "persistence spread must be finite and between 0 and 1/13.5"
            )

    @property
    def training_grid(self) -> TrainingGridDeclaration:
        return TrainingGridDeclaration(grid=_GRID)


class DailyGridPersistenceModel:
    artifact_scope = ArtifactScope.STATION
    # Keep the v1 artifact fingerprint used by imports and existing deployments.
    # The output horizon does not change the stored grid or spread.
    config_hash = hashlib.sha256(
        b"persistence-daily-grid-v1;86400;64800;start;mean;15;linear-relative-spread"
    ).hexdigest()

    @property
    def input_requirement(self) -> InputRequirement:
        return InputRequirement(
            targets={
                "discharge": TargetSpec(
                    unit=Unit.M3_PER_S,
                    representations=frozenset({OutputRepresentation.QUANTILES}),
                    aggregation=AggregationMethod.MEAN,
                    label=PeriodLabel.START,
                )
            },
            dynamic={
                _STEP: SpatialInputSpec(
                    anchor=TimeAnchor(origin=_ORIGIN, label=PeriodLabel.START),
                    data={
                        SpatialRepresentation.POINT: DynamicInputSpec(
                            past_known={
                                "obs": {
                                    "discharge": PastKnownVariable(
                                        lookback=1,
                                        max_nan=0,
                                        unit=Unit.M3_PER_S,
                                        aggregation=AggregationMethod.MEAN,
                                    )
                                }
                            }
                        )
                    },
                )
            },
        )

    def train(
        self, inputs: ModelInputs, *, config: Mapping[str, Any], rng: Random
    ) -> DailyPersistenceArtifact:
        return DailyPersistenceArtifact(
            spread_pct_per_step=float(config.get("spread_pct_per_step", 0.05))
        )

    def predict(
        self,
        artifact: TrainedArtifact,
        *,
        inputs: ModelInputs,
        issue_datetime: datetime,
        rng: Random,
    ) -> ModelResult:
        if not isinstance(artifact, DailyPersistenceArtifact):
            return self._failure(
                issue_datetime,
                "invalid persistence artifact",
                FailureCause.CONFIGURATION,
            )
        if inputs.grid != _GRID:
            return self._failure(
                issue_datetime,
                "persistence requires the declared grid",
                FailureCause.GRID_MISMATCH,
            )
        if len(inputs.stations) != 1:
            return self._failure(issue_datetime, "persistence requires one station")
        station_id, station = next(iter(inputs.stations.items()))
        branch = station.dynamic.get(_STEP)
        dynamic = branch.data.get(SpatialRepresentation.POINT) if branch else None
        series = dynamic.past_known.get("obs", {}).get("discharge") if dynamic else None
        first = issue_datetime.replace(hour=18, minute=0, second=0, microsecond=0)
        if first > issue_datetime:
            first -= _STEP
        if series is None:
            return self._failure(issue_datetime, "missing discharge history")
        frame = series.data.filter(pl.col("datetime") == first - _STEP)
        if frame.height != 1 or frame["discharge"][0] is None:
            return self._failure(
                issue_datetime, "missing last complete discharge period"
            )
        value = float(frame["discharge"][0])
        if not math.isfinite(value) or value < 0:
            return self._failure(
                issue_datetime, "invalid last complete discharge period"
            )
        if "available_at_us" not in frame.columns:
            return self._failure(issue_datetime, "discharge availability is unknown")
        available = frame["available_at_us"][0]
        issue_us = (issue_datetime - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(
            microseconds=1
        )
        if available is None or available > issue_us:
            return self._failure(issue_datetime, "discharge was unavailable at issue")
        rows = [
            {
                "issue_datetime": issue_datetime,
                "datetime": first + step * _STEP,
                **{
                    str(q): max(
                        0.0,
                        value
                        + abs(value)
                        * artifact.spread_pct_per_step
                        * (step + 1)
                        * (2 * q - 1),
                    )
                    for q in PERSISTENCE_QUANTILE_LEVELS
                },
            }
            for step in range(_HORIZON)
        ]
        output = VariableOutput(
            metadata=VariableMetadata(
                unit=Unit.M3_PER_S,
                timedelta=_STEP,
                forecast_horizon=_HORIZON,
                offset=1,
                origin=_ORIGIN,
                label=PeriodLabel.START,
                aggregation=AggregationMethod.MEAN,
            ),
            quantiles=QuantileData(
                quantile_levels=PERSISTENCE_QUANTILE_LEVELS, data=pl.DataFrame(rows)
            ),
            status=VariableStatus.SUCCESS,
        )
        return ModelSuccess(
            output=ModelOutput(
                model_name="persistence_daily_grid",
                issue_datetime=issue_datetime,
                variables={station_id: {"discharge": output}},
            )
        )

    @staticmethod
    def _failure(
        issue: datetime, message: str, cause: FailureCause = FailureCause.INPUT_DATA
    ) -> ModelFailure:
        return ModelFailure(
            model_name="persistence_daily_grid",
            issue_datetime=issue,
            cause=cause,
            message=message,
        )

    def serialize_artifact(self, artifact: TrainedArtifact) -> bytes:
        if not isinstance(artifact, DailyPersistenceArtifact):
            raise ValueError("invalid persistence artifact")
        return json.dumps(
            {
                "version": 1,
                "config_hash": self.config_hash,
                "spread_pct_per_step": artifact.spread_pct_per_step,
                "training_grid": artifact.training_grid.model_dump(mode="json"),
            }
        ).encode()

    def deserialize_artifact(self, raw: bytes) -> DailyPersistenceArtifact:
        try:
            parsed: object = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError("invalid persistence artifact payload") from exc
        if not isinstance(parsed, dict):
            raise ValueError("invalid persistence artifact payload")
        payload = cast("dict[str, object]", parsed)
        if not {
            "version",
            "training_grid",
            "spread_pct_per_step",
        }.issubset(payload):
            raise ValueError("invalid persistence artifact payload")
        spread = payload["spread_pct_per_step"]
        if isinstance(spread, bool) or not isinstance(spread, (float, int)):
            raise ValueError("invalid persistence spread")
        if (
            payload["version"] != 1
            or payload.get("config_hash") != self.config_hash
            or TrainingGridDeclaration.model_validate(payload["training_grid"]).grid
            != _GRID
        ):
            raise ValueError("unsupported persistence artifact version or grid")
        return DailyPersistenceArtifact(spread_pct_per_step=spread)


def daily_grid_persistence() -> ForecastInterfaceAdapter:
    return ForecastInterfaceAdapter(
        DailyGridPersistenceModel(), output_horizon_steps=_HORIZON
    )
