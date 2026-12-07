from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from sapphire_flow.services.skill.threshold_comparison import (
    ThresholdCase,
    score_threshold_comparison,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import ModelId
from sapphire_flow.types.probability import ExceedanceProbability, ProbabilityMethod


def _case(day: int) -> ThresholdCase:
    issue = datetime(2019, 8, day, tzinfo=UTC)
    start = issue + timedelta(hours=18)
    return ThresholdCase(
        issue_time=ensure_utc(issue),
        period_start=ensure_utc(start),
        period_end=ensure_utc(start + timedelta(days=1)),
    )


def _point(value: float) -> ExceedanceProbability:
    return ExceedanceProbability(
        probability=value,
        lower=value,
        upper=value,
        method=ProbabilityMethod.EMPIRICAL_MEMBERS,
    )


def _bounds(lower: float, upper: float) -> ExceedanceProbability:
    return ExceedanceProbability(
        probability=None,
        lower=lower,
        upper=upper,
        method=ProbabilityMethod.QUANTILE_BOUNDS,
    )


class TestScoreThresholdComparison:
    def test_uses_exact_common_resolved_cases_for_every_model(self) -> None:
        model_a, model_b, model_c = map(ModelId, ("A", "B", "C"))
        days = [_case(day) for day in range(1, 6)]
        result = score_threshold_comparison(
            {
                model_a: {
                    days[0]: _point(1),
                    days[1]: _point(0),
                    days[2]: _point(1),
                    days[3]: _point(1),
                },
                model_b: {
                    days[0]: _point(0.5),
                    days[1]: _point(0.5),
                    days[2]: _bounds(0.25, 0.75),
                    days[3]: _point(1),
                },
                model_c: {
                    days[0]: _point(1),
                    days[1]: _point(1),
                    days[2]: _point(0),
                    days[4]: _point(0),
                },
            },
            {days[0]: True, days[1]: False, days[2]: True, days[3]: True},
        )
        assert (
            result.paired_count,
            result.probabilities.sample_count,
            result.probabilities.event_count,
        ) == (
            3,
            2,
            1,
        )
        assert [score.metrics["brier"] for score in result.skills] == [0, 0.25, 0.5]
        assert [score.metrics["bss"] for score in result.skills] == [1, 0, -1]
        assert all(score.roc is not None for score in result.skills)

    def test_equal_size_disjoint_runs_do_not_produce_scores(self) -> None:
        a, b = _case(1), _case(2)
        result = score_threshold_comparison(
            {ModelId("A"): {a: _point(1)}, ModelId("B"): {b: _point(1)}},
            {a: True, b: True},
        )
        assert result.probabilities.sample_count == result.decisions.sample_count == 0
        assert result.skills == ()

    def test_one_model_can_use_all_qualified_cases(self) -> None:
        case = _case(1)
        result = score_threshold_comparison(
            {ModelId("A"): {case: _point(0.5)}}, {case: True}
        )
        assert result.probabilities.sample_count == result.decisions.sample_count == 1
        assert result.skills[0].metrics["pod"] == 1
        assert result.skills[0].metrics["bss"] is None
        assert result.skills[0].roc is None

    def test_tail_bounds_resolve_decisions_without_inventing_probabilities(
        self,
    ) -> None:
        first, second, ambiguous = (_case(day) for day in range(1, 4))
        result = score_threshold_comparison(
            {
                ModelId("A"): {
                    first: _bounds(0.5, 1),
                    second: _bounds(0, 0.1),
                    ambiguous: _bounds(0, 0.5),
                },
                ModelId("B"): {
                    first: _point(1),
                    second: _point(1),
                    ambiguous: _point(1),
                },
            },
            {first: True, second: False, ambiguous: True},
        )
        assert result.paired_event_count == 2
        assert result.decisions.sample_count == 2
        assert result.decisions.event_count == 1
        assert result.probabilities.sample_count == 0
        assert result.decisions.sample_sha256 != result.probabilities.sample_sha256
        assert [score.metrics["csi"] for score in result.skills] == [1, 0.5]
        assert all(score.metrics["brier"] is None for score in result.skills)
        assert all(
            score.reliability is None and score.roc is None for score in result.skills
        )

    def test_at_least_one_model_is_required(self) -> None:
        with pytest.raises(ValueError, match="at least one model"):
            score_threshold_comparison({}, {})
