"""Score threshold events on the same forecast and observation cases."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import numpy as np

from sapphire_flow.services.skill.diagrams import (
    compute_reliability_from_probabilities,
    compute_roc_from_probabilities,
)
from sapphire_flow.services.skill.metrics import (
    compute_brier_from_probabilities,
    compute_bss_from_probabilities,
    compute_contingency_from_probabilities,
)
from sapphire_flow.types.rating_reference import canonical_content, content_digest

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import ModelId
    from sapphire_flow.types.probability import ExceedanceProbability

_DECISION_CUTOFF = 0.5


@dataclass(frozen=True, kw_only=True, order=True, slots=True)
class ThresholdCase:
    issue_time: UtcDatetime
    period_start: UtcDatetime
    period_end: UtcDatetime


@dataclass(frozen=True, kw_only=True, slots=True)
class ThresholdEventSkill:
    model_id: ModelId
    metrics: dict[str, float | None]
    reliability: dict[str, object] | None
    roc: dict[str, object] | None


@dataclass(frozen=True, kw_only=True, slots=True)
class ThresholdCoverage:
    sample_count: int
    event_count: int
    sample_sha256: str


@dataclass(frozen=True, kw_only=True, slots=True)
class ThresholdComparison:
    paired_count: int
    paired_event_count: int
    probabilities: ThresholdCoverage
    decisions: ThresholdCoverage
    skills: tuple[ThresholdEventSkill, ...]


def _decision(result: ExceedanceProbability) -> bool | None:
    if result.probability is not None:
        return result.probability >= _DECISION_CUTOFF
    if result.lower is not None and result.lower >= _DECISION_CUTOFF:
        return True
    if result.upper is not None and result.upper < _DECISION_CUTOFF:
        return False
    return None


def _coverage(
    cases: list[ThresholdCase], observed_events: Mapping[ThresholdCase, bool]
) -> ThresholdCoverage:
    return ThresholdCoverage(
        sample_count=len(cases),
        event_count=sum(observed_events[case] for case in cases),
        sample_sha256=content_digest(
            canonical_content(
                [(case, observed_events[case]) for case in cases], dataclass_values=True
            )
        ),
    )


def score_threshold_comparison(
    probabilities: Mapping[ModelId, Mapping[ThresholdCase, ExceedanceProbability]],
    observed_events: Mapping[ThresholdCase, bool],
) -> ThresholdComparison:
    """Use common cases separately for probabilities and decisions at one lead."""
    if not probabilities:
        raise ValueError("threshold scoring requires at least one model")
    paired = sorted(set(observed_events).intersection(*probabilities.values()))
    probability_cases = [
        case
        for case in paired
        if all(
            forecast[case].probability is not None
            for forecast in probabilities.values()
        )
    ]
    decisions = {
        model_id: {case: _decision(forecast[case]) for case in paired}
        for model_id, forecast in probabilities.items()
    }
    decision_cases = [
        case
        for case in paired
        if all(model[case] is not None for model in decisions.values())
    ]
    probability_observed = np.asarray(
        [observed_events[case] for case in probability_cases], dtype=bool
    )
    decision_observed = np.asarray(
        [observed_events[case] for case in decision_cases], dtype=bool
    )
    probability_coverage = _coverage(probability_cases, observed_events)
    decision_coverage = _coverage(decision_cases, observed_events)
    skills: list[ThresholdEventSkill] = []
    for model_id, forecast in probabilities.items():
        if not decision_cases:
            break
        decided = np.asarray(
            [decisions[model_id][case] for case in decision_cases], dtype=bool
        )
        pod, far, csi = compute_contingency_from_probabilities(
            decided.astype(float),
            decision_observed,
            decision_probability=_DECISION_CUTOFF,
        )
        metrics = {
            "pod": pod,
            "far": far,
            "csi": csi,
            "brier": math.nan,
            "bss": math.nan,
        }
        reliability = None
        roc = None
        if probability_cases:
            predicted = np.asarray(
                [
                    cast("float", forecast[case].probability)
                    for case in probability_cases
                ]
            )
            metrics["brier"] = compute_brier_from_probabilities(
                predicted, probability_observed
            )
            metrics["bss"] = compute_bss_from_probabilities(
                predicted, probability_observed
            )
            reliability = compute_reliability_from_probabilities(
                predicted, probability_observed
            )
            if 0 < probability_coverage.event_count < probability_coverage.sample_count:
                roc = compute_roc_from_probabilities(predicted, probability_observed)
        skills.append(
            ThresholdEventSkill(
                model_id=model_id,
                metrics={
                    name: score if math.isfinite(score) else None
                    for name, score in metrics.items()
                },
                reliability=reliability,
                roc=roc,
            )
        )
    return ThresholdComparison(
        paired_count=len(paired),
        paired_event_count=sum(observed_events[case] for case in paired),
        probabilities=probability_coverage,
        decisions=decision_coverage,
        skills=tuple(skills),
    )
