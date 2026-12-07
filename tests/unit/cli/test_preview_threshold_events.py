from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast
from uuid import uuid4

import polars as pl

from sapphire_flow.cli import preview_threshold_events as cli
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import (
    ArtifactId,
    HindcastForecastId,
    ModelId,
    ObservationId,
)
from sapphire_flow.types.rating_reference import canonical_content
from tests.conftest import make_observation, make_station_config
from tests.fakes.fake_stores import (
    FakeHindcastStore,
    FakeObservationStore,
    FakeStationStore,
)
from tests.unit.services.test_hindcast_verification import _hindcast

if TYPE_CHECKING:
    import pytest
    import sqlalchemy as sa


def test_run_file_selects_non_nepal_models_and_uses_station_calendar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = _hindcast()
    earlier_issue = ensure_utc(original.hindcast_step - timedelta(days=2))
    values = pl.concat(
        [
            original.ensemble.values.with_columns(
                pl.col("valid_time") - timedelta(days=day)
            )
            for day in (2, 1, 0)
        ]
    )
    first = replace(
        original,
        hindcast_step=earlier_issue,
        ensemble=replace(
            original.ensemble,
            issued_at=earlier_issue,
            values=values,
            forecast_horizon_steps=3,
        ),
    )
    station = first.station_id
    source = first.source_periods[0]
    weather = replace(source, source="forecast-forcing", parameter="precipitation")
    second = replace(
        first,
        id=HindcastForecastId(uuid4()),
        model_id=ModelId("another-model"),
        model_artifact_id=ArtifactId(uuid4()),
        hindcast_run_id=uuid4(),
        source_periods=(source, weather),
    )
    hindcasts = FakeHindcastStore()
    hindcasts.store_hindcast(first)
    hindcasts.store_hindcast(second)
    stations = FakeStationStore()
    stations.store_station(make_station_config(station_id=station, tz="UTC"))
    observations = FakeObservationStore()
    archive_start = datetime(2021, 1, 1, 18, 15, tzinfo=UTC)
    valid_label = original.ensemble.values["valid_time"][0] + timedelta(minutes=15)
    observations.store_observations(
        [
            replace(
                make_observation(
                    station_id=station, timestamp=ensure_utc(stamp), value=value
                ),
                id=ObservationId(uuid4()),
            )
            for stamp, value in [
                *((archive_start + timedelta(days=day), 20.0) for day in range(1461)),
                (valid_label, 25.0),
            ]
        ]
    )
    monkeypatch.setattr(cli, "PgHindcastStore", lambda _: hindcasts)
    monkeypatch.setattr(cli, "PgStationStore", lambda _: stations)
    monkeypatch.setattr(cli, "PgObservationStore", lambda _: observations)

    request = cli.ThresholdPreviewRun.model_validate_json(
        canonical_content(
            {
                "station_id": station,
                "issue_start": "2026-10-30T00:00:00Z",
                "issue_end": "2026-11-01T00:00:00Z",
                "hindcasts": [
                    {
                        "model_id": item.model_id,
                        "artifact_id": item.model_artifact_id,
                        "run_id": item.hindcast_run_id,
                    }
                    for item in (first, second)
                ],
                "evaluation": {
                    "start": "2026-11-01T00:00:00Z",
                    "end": "2026-12-01T00:00:00Z",
                    "reference": "ordinary_discharge",
                    "input_purpose": "ordinary",
                    "knowledge": "retrospective_closure",
                    "support": "manual_daily_archive",
                },
                "forcing_type": "reanalysis",
                "observation_sources": ["measured"],
                "reference_displacement_seconds": 900,
                "runoff_archive": {"source": "measured", "minimum_complete_years": 4},
            }
        )
    )
    report = cli.preview_threshold_events(
        cast("sa.Connection", None), request, None, first.created_at
    )
    result = json.loads(canonical_content(report, dataclass_values=True))
    assert result["runoff_threshold"]["calendar_timezone"] == "UTC"
    assert result["runoff_threshold"]["fit"]["years"] == [2021, 2022, 2023, 2024]
    comparison = result["threshold_results"][0]
    assert comparison["lead_seconds"] == 151200
    assert comparison["score"]["decisions"]["event_count"] == 1
    assert [skill["metrics"]["brier"] for skill in comparison["score"]["skills"]] == [
        1,
        1,
    ]
