from dataclasses import replace
from datetime import timedelta

import polars as pl
import pytest

from sapphire_flow.api.overview_probabilities import overview_probabilities
from tests.unit.api.test_forecast_probabilities import _forecast, _threshold


def test_resolved_maximum_carries_threshold_and_time() -> None:
    record = _forecast()
    result = overview_probabilities(record, [_threshold(record)], record.issued_at)
    value = result.thresholds[0]
    assert value.probability == 0.5
    assert value.valid_time == record.issued_at + timedelta(days=1)
    assert value.threshold.source.value == "authority"


def test_unresolved_larger_tail_never_disappears_behind_point() -> None:
    record = _forecast()
    second = record.ensemble.values.with_columns(
        (pl.col("valid_time") + timedelta(days=1)), (pl.col("value") + 100)
    )
    record = replace(
        record,
        ensemble=replace(
            record.ensemble,
            values=pl.concat([record.ensemble.values, second]),
            forecast_horizon_steps=2,
        ),
    )
    result = overview_probabilities(record, [_threshold(record)], record.issued_at)
    value = result.thresholds[0]
    assert value.probability is None
    assert value.lower == 0.95
    assert value.upper == 1.0
    assert value.valid_time is None


def test_missing_period_does_not_claim_complete_maximum() -> None:
    record = _forecast()
    record = replace(
        record, ensemble=replace(record.ensemble, forecast_horizon_steps=2)
    )
    value = overview_probabilities(
        record, [_threshold(record)], record.issued_at
    ).thresholds[0]
    assert value.lower == pytest.approx(0.05)
    assert value.probability is None
    assert value.upper is None
    assert value.unavailable_count == 1


def test_no_thresholds_is_not_no_forecast() -> None:
    record = _forecast()
    result = overview_probabilities(record, [], record.issued_at)
    assert result.availability == "thresholds_not_configured"


def test_undeclared_current_period_matches_chart_selection() -> None:
    record = _forecast()
    result = overview_probabilities(
        record, [_threshold(record)], record.issued_at + timedelta(days=1, hours=12)
    )
    assert result.thresholds[0].period_count == 1
    assert result.thresholds[0].probability == 0.5
    assert result.temporal_support == "unknown"
