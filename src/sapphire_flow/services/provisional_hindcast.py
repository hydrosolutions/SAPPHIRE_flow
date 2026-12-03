from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import polars as pl

from sapphire_flow.exceptions import ConfigurationError, InsufficientDataError
from sapphire_flow.services.rating_inputs import NativeRatingInputs, merge_rating_days
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
from sapphire_flow.types.hindcast_inputs import HistoricalAvailabilityPolicy
from sapphire_flow.types.provisional_hindcast import (
    ProvisionalHindcastEvidence,
    ProvisionalSampleEvidence,
)
from sapphire_flow.types.rating_reconciliation import RatingInputsUnavailable
from sapphire_flow.types.skill_evaluation import EvaluationKnowledge
from sapphire_flow.types.time_grid import PeriodLabel

if TYPE_CHECKING:
    from sapphire_flow.types.ids import ModelId, StationId
    from sapphire_flow.types.model import ModelDataRequirements, StationModelInputs


@dataclass(frozen=True, kw_only=True, slots=True)
class ProvisionalHindcastInputs:
    native: NativeRatingInputs
    knowledge: EvaluationKnowledge
    reconstruction_time: UtcDatetime
    source_availability: HistoricalAvailabilityPolicy = (
        HistoricalAvailabilityPolicy.RECORDED_ONLY
    )

    def __post_init__(self) -> None:
        ensure_utc(self.reconstruction_time)
        if type(self.source_availability) is not HistoricalAvailabilityPolicy:
            raise ConfigurationError("unsupported source availability policy")
        if self.knowledge not in (
            EvaluationKnowledge.STRICT_AS_OF,
            EvaluationKnowledge.REVISED_RATING,
        ):
            raise ConfigurationError("unsupported provisional hindcast knowledge")

    def for_issue(
        self,
        station_id: StationId,
        model_id: ModelId,
        *,
        start: UtcDatetime,
        issue: UtcDatetime,
        period: ForecastPeriodDefinition,
        end: UtcDatetime | None = None,
    ) -> tuple[pl.DataFrame, ProvisionalHindcastEvidence]:
        cutoff = (
            min(period.grid.floor(issue), end)
            if end is not None
            else period.grid.floor(issue)
        )
        knowledge_time = (
            issue
            if self.knowledge is EvaluationKnowledge.STRICT_AS_OF
            else self.reconstruction_time
        )
        if knowledge_time < issue:
            raise ConfigurationError("rating reconstruction precedes hindcast issue")
        window = self.native.read_window(
            station_id, model_id, start=start, end=cutoff, at=knowledge_time
        )
        if any(row.station_id != station_id for row in window.records):
            raise ConfigurationError("provisional samples belong to another station")
        if window.held:
            raise RatingInputsUnavailable(window.held)
        registered = dict(window.source_availability)
        unqualified = tuple(
            row.fingerprint
            for row in window.records
            if row.fingerprint not in registered
            and (
                self.source_availability is HistoricalAvailabilityPolicy.RECORDED_ONLY
                or row.evidence_version != 1
            )
        )
        if unqualified:
            raise InsufficientDataError(
                "native source-version availability is unqualified: "
                f"count={len(unqualified)}, "
                f"sample_fingerprints={','.join(unqualified[:10])}"
            )
        availability = {
            row.fingerprint: ensure_utc(
                period.grid.floor(row.timestamp) + period.grid.step
            )
            if self.source_availability
            is HistoricalAvailabilityPolicy.RETROSPECTIVE_CLOSURE
            else registered[row.fingerprint]
            for row in window.records
        }
        eligible = tuple(
            row
            for row in window.records
            if availability[row.fingerprint] <= issue
            and row.recorded_at is not None
            and row.recorded_at <= knowledge_time
        )
        frame, lineage, _ = merge_rating_days(
            pl.DataFrame(),
            eligible,
            issue_time=knowledge_time,
            weather_cycle_time=issue,
            period=period,
        )
        if lineage is None or lineage.rating_input is None:
            raise InsufficientDataError(
                "no provisional discharge available at hindcast issue"
            )
        # Aggregation keeps the actual conversion clock. Only revised-rating inputs
        # use the independently proven source clock at the historical model boundary.
        consumed = {
            key for day in lineage.rating_input.days for key in day.fingerprints
        }
        samples = tuple(
            ProvisionalSampleEvidence(
                fingerprint=row.fingerprint,
                source_available_at=availability[row.fingerprint],
                source_registered_at=registered.get(row.fingerprint),
                conversion_recorded_at=row.recorded_at,
            )
            for row in eligible
            if row.fingerprint in consumed and row.recorded_at is not None
        )
        evidence = ProvisionalHindcastEvidence(
            station_id=station_id,
            source_availability=self.source_availability,
            issue_time=issue,
            knowledge_time=knowledge_time,
            knowledge=self.knowledge,
            samples=samples,
            aggregation=lineage,
        )
        if (
            self.knowledge is EvaluationKnowledge.REVISED_RATING
            or self.source_availability
            is HistoricalAvailabilityPolicy.RETROSPECTIVE_CLOSURE
        ):
            epoch = ensure_utc(datetime(1970, 1, 1, tzinfo=UTC))
            offset = (
                period.grid.step if period.label is PeriodLabel.END else timedelta(0)
            )
            source_times = {
                day.day + offset: max(
                    day.day + period.grid.step,
                    *(availability[key] for key in day.fingerprints),
                )
                for day in lineage.rating_input.days
            }
            missing = set(frame["timestamp"].to_list()) - source_times.keys()
            if missing:
                raise InsufficientDataError(
                    "native period availability is missing for aggregate labels"
                )
            frame = frame.with_columns(
                pl.Series(
                    "available_at_us:discharge",
                    [
                        (source_times[label] - epoch) // timedelta(microseconds=1)
                        for label in frame["timestamp"].to_list()
                    ],
                    dtype=pl.Int64,
                )
            )
        return frame, evidence


def apply_provisional_inputs(
    inputs: StationModelInputs,
    model_id: ModelId,
    requirements: ModelDataRequirements,
    provisional: ProvisionalHindcastInputs,
) -> tuple[StationModelInputs, ProvisionalHindcastEvidence]:
    from dataclasses import replace

    from sapphire_flow.services.training_data import resolved_aggregation_methods

    declared = requirements.time_grid
    if declared is None or requirements.target_parameters != frozenset({"discharge"}):
        raise ConfigurationError(
            "provisional hindcast requires declared discharge grid"
        )
    start, _ = declared.grid.lookback_bounds(
        inputs.issue_time, requirements.lookback_steps
    )
    period = ForecastPeriodDefinition(
        grid=declared.grid,
        label=declared.label,
        aggregation=resolved_aggregation_methods(requirements)["discharge"],
    )
    frame, evidence = provisional.for_issue(
        inputs.station_id,
        model_id,
        start=start,
        issue=inputs.issue_time,
        period=period,
    )
    targets = inputs.data.past_targets.select("timestamp").join(
        frame, on="timestamp", how="left"
    )
    return replace(inputs, data=replace(inputs.data, past_targets=targets)), evidence
