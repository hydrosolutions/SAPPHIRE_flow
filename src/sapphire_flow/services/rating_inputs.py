from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import polars as pl
import structlog

from sapphire_flow.exceptions import ConfigurationError, InsufficientDataError
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AggregationMethod
from sapphire_flow.types.forecast_lineage import ForecastInputLineage
from sapphire_flow.types.rating_input_lineage import (
    RatingDaySupport,
    RatingInputLineage,
    RatingPeriodInputLineage,
    RatingPeriodSupport,
    RatingSampleSupport,
    RatingUnreconciledSource,
)
from sapphire_flow.types.rating_reconciliation import (
    RatingEvidenceError,
    RatingHeldSource,
    RatingHoldReason,
    RatingInputsUnavailable,
    RatingWindowRead,
)
from sapphire_flow.types.time_grid import PeriodLabel

if TYPE_CHECKING:
    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.config.provisional_rating import NativeRatingBinding
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
    from sapphire_flow.types.hindcast_inputs import HistoricalSourcePeriod
    from sapphire_flow.types.ids import ModelId, StationId
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.rating_derived import RatingDerivedDischarge
    from sapphire_flow.types.time_grid import TimeGrid

log = structlog.get_logger(__name__)


class RatingCurrentReader(Protocol):
    def read_current(
        self,
        binding: NativeRatingBinding,
        dhm: DhmConfig,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
    ) -> tuple[RatingDerivedDischarge, ...]: ...


@runtime_checkable
class RatingCurrentWindowReader(Protocol):
    def read_current_window(
        self,
        binding: NativeRatingBinding,
        dhm: DhmConfig,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
    ) -> RatingWindowRead: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class NativeRatingInputs:
    reader: RatingCurrentReader
    bindings: tuple[NativeRatingBinding, ...]
    dhm: DhmConfig

    def binding(self, station_id: StationId, model_id: ModelId) -> NativeRatingBinding:
        matches = [
            b
            for b in self.bindings
            if b.station_id == station_id and model_id in b.model_ids
        ]
        if len(matches) != 1:
            raise InsufficientDataError(
                "station/model lacks unique provisional rating opt-in"
            )
        return matches[0]

    def period_start(
        self,
        station_id: StationId,
        model_id: ModelId,
        *,
        start: UtcDatetime,
        issue: UtcDatetime,
        period: ForecastPeriodDefinition,
    ) -> UtcDatetime:
        binding = self.binding(station_id, model_id)
        lower = max(start, issue - timedelta(days=binding.reconciliation_days))
        aligned = period.grid.floor(ensure_utc(lower))
        return ensure_utc(aligned + period.grid.step) if aligned < lower else aligned

    def read(
        self,
        station_id: StationId,
        model_id: ModelId,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
    ) -> tuple[RatingDerivedDischarge, ...]:
        return self.read_window(
            station_id, model_id, start=start, end=end, at=at
        ).records

    def read_window(
        self,
        station_id: StationId,
        model_id: ModelId,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
        allow_held_gaps: bool = False,
    ) -> RatingWindowRead:
        binding = self.binding(station_id, model_id)
        if end - start > timedelta(days=binding.reconciliation_days):
            raise ConfigurationError(
                "rating reconciliation window is shorter than native model lookback"
            )
        result: list[RatingDerivedDischarge] = []
        held: list[RatingHeldSource] = []
        source_count = 0
        source_availability: list[tuple[str, UtcDatetime]] = []
        cursor = start
        while cursor < end:
            stop = ensure_utc(min(end, cursor + timedelta(hours=6)))
            try:
                if isinstance(self.reader, RatingCurrentWindowReader):
                    window = self.reader.read_current_window(
                        binding,
                        self.dhm,
                        start=cursor,
                        end=stop,
                        at=at,
                    )
                    hard = tuple(
                        source
                        for source in window.held
                        if source.reason is not RatingHoldReason.UNRECONCILED
                    )
                    if hard and not allow_held_gaps:
                        raise RatingInputsUnavailable(hard)
                    result.extend(window.records)
                    held.extend(
                        replace(source, timestamp=cursor)
                        if allow_held_gaps and source.timestamp is None
                        else source
                        for source in window.held
                    )
                    source_count += window.source_count
                    source_availability.extend(window.source_availability)
                else:
                    records = self.reader.read_current(
                        binding,
                        self.dhm,
                        start=cursor,
                        end=stop,
                        at=at,
                    )
                    result.extend(records)
                    source_count += len(records)
            except ValueError as exc:
                source = RatingHeldSource(
                    observation_id=None,
                    source_version_sha256=None,
                    timestamp=cursor if allow_held_gaps else None,
                    reason=exc.reason
                    if isinstance(exc, RatingEvidenceError)
                    else RatingHoldReason.SOURCE_IDENTITY_MISMATCH,
                )
                if not allow_held_gaps:
                    raise RatingInputsUnavailable((source,)) from None
                held.append(source)
                source_count += 1
            cursor = stop
        return RatingWindowRead(
            start=start,
            end=end,
            records=tuple(result),
            held=tuple(held),
            source_count=source_count,
            source_availability=tuple(source_availability),
        )

    def read_gaps(
        self,
        station_id: StationId,
        model_id: ModelId,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
        issue: UtcDatetime,
        period: ForecastPeriodDefinition,
        accepted: pl.DataFrame,
    ) -> RatingWindowRead:
        covered = accepted_rating_labels(accepted, period=period, issue=issue)
        offset = period.grid.step if period.label is PeriodLabel.END else timedelta(0)
        ranges: list[tuple[UtcDatetime, UtcDatetime]] = []
        cursor = start
        while cursor < end:
            stop = ensure_utc(cursor + period.grid.step)
            if cursor + offset not in covered:
                if ranges and ranges[-1][1] == cursor:
                    ranges[-1] = (ranges[-1][0], stop)
                else:
                    ranges.append((cursor, stop))
            cursor = stop
        windows = [
            self.read_window(
                station_id, model_id, start=lo, end=hi, at=at, allow_held_gaps=True
            )
            for lo, hi in ranges
        ]
        held = tuple(source for window in windows for source in window.held)
        reasons = Counter(source.reason.value for source in held)
        reasons["no_native_capture"] += sum(
            window.source_count == 0 for window in windows
        )
        if any(reasons.values()):
            log.info(
                "rating.dated_gaps_held",
                station_id=str(station_id),
                model_id=str(model_id),
                start=start.isoformat(),
                end=end.isoformat(),
                known_at=at.isoformat(),
                reasons={key: count for key, count in reasons.items() if count},
            )
        return RatingWindowRead(
            start=start,
            end=end,
            records=tuple(record for window in windows for record in window.records),
            held=held,
            source_count=sum(window.source_count for window in windows),
            source_availability=tuple(
                pair for window in windows for pair in window.source_availability
            ),
        )


def _qualified_accepted(
    measured: pl.DataFrame,
    issue: UtcDatetime,
    *,
    require_availability: bool,
) -> pl.DataFrame:
    if "discharge" not in measured.columns:
        return measured
    usable = pl.col("discharge").is_finite()
    if require_availability:
        availability = "available_at_us:discharge"
        if availability not in measured.columns:
            measured = measured.with_columns(
                pl.lit(None, dtype=pl.Int64).alias(availability)
            )
        issue_us = int(issue.timestamp() * 1_000_000)
        usable &= pl.col(availability).is_not_null() & (
            pl.col(availability) <= issue_us
        )
    return measured.with_columns(
        pl.when(usable).then("discharge").otherwise(None).alias("discharge")
    )


def accepted_rating_labels(
    measured: pl.DataFrame,
    *,
    period: ForecastPeriodDefinition,
    issue: UtcDatetime,
) -> set[UtcDatetime]:
    qualified = _qualified_accepted(measured, issue, require_availability=True)
    if "discharge" not in qualified.columns:
        return set()
    return {
        ensure_utc(label)
        for label in qualified.filter(pl.col("discharge").is_not_null())[
            "timestamp"
        ].to_list()
        if period.bounds(ensure_utc(label))[1] <= issue
    }


def accepted_discharge_periods(
    observations: list[Observation],
    *,
    binding: NativeRatingBinding,
    period: ForecastPeriodDefinition,
    issue: UtcDatetime,
) -> pl.DataFrame:
    from sapphire_flow.services.hindcast_inputs import aggregate_historical_periods
    from sapphire_flow.types.hindcast_inputs import HistoricalAvailabilityPolicy

    schema = {
        "timestamp": pl.Datetime("us", "UTC"),
        "value": pl.Float64,
        "available_at_us": pl.Int64,
    }
    by_source: dict[str, list[dict[str, object]]] = defaultdict(list)
    for observation in observations:
        if observation.created_at <= issue:
            by_source[observation.source.value].append(
                {
                    "timestamp": observation.timestamp,
                    "value": observation.value,
                    "available_at_us": int(
                        observation.created_at.timestamp() * 1_000_000
                    ),
                }
            )
    parts = [
        aggregate_historical_periods(
            pl.DataFrame(by_source[source.source], schema=schema),
            source=source,
            target=period,
            availability_policy=HistoricalAvailabilityPolicy.RECORDED_ONLY,
        ).filter(
            pl.col("value").is_not_null()
            & (pl.col("available_at_us") <= int(issue.timestamp() * 1_000_000))
        )
        for source in binding.accepted_source_periods
        if source.source in by_source and matching_discharge_support(source, period)
    ]
    # Declarations specify accepted-source precedence. Pick whole intervals per source.
    selected = (
        pl.concat(parts).unique(subset="timestamp", keep="first")
        if parts
        else pl.DataFrame(schema=schema)
    )
    return selected.rename(
        {"value": "discharge", "available_at_us": "available_at_us:discharge"}
    )


def matching_discharge_support(
    source: HistoricalSourcePeriod, period: ForecastPeriodDefinition
) -> bool:
    from sapphire_flow.types.hindcast_inputs import HistoricalSampling

    return (
        not source.input_support_displacement
        and source.period.grid.nests_into(period.grid)
        and (
            source.period.aggregation == period.aggregation
            or source.sampling is HistoricalSampling.SNAPSHOT
        )
    )


def merge_rating_days(
    measured: pl.DataFrame,
    samples: tuple[RatingDerivedDischarge, ...],
    *,
    issue_time: UtcDatetime,
    weather_cycle_time: UtcDatetime | None,
    unreconciled_sources: tuple[RatingUnreconciledSource, ...] = (),
    period: ForecastPeriodDefinition | None = None,
    native_grid: TimeGrid | None = None,
    held_periods: frozenset[UtcDatetime] = frozenset(),
    accepted_cutoff: UtcDatetime | None = None,
) -> tuple[pl.DataFrame, ForecastInputLineage | None, UtcDatetime | None]:
    if period is not None and (
        period.grid.step != timedelta(days=1)
        or period.aggregation not in (AggregationMethod.MEAN, AggregationMethod.MAX)
    ):
        raise ConfigurationError(
            "native rating points require daily mean or max aggregation"
        )
    cutoff = (
        period.grid.floor(issue_time)
        if period is not None
        else issue_time.replace(hour=0, minute=0, second=0, microsecond=0)
    )
    label_offset = (
        period.grid.step
        if period is not None and period.label is PeriodLabel.END
        else timedelta(0)
    )
    if any(source.timestamp >= cutoff for source in unreconciled_sources):
        raise ValueError("rating omissions must precede the current UTC day")
    availability = "available_at_us:discharge"
    measured = _qualified_accepted(
        measured, accepted_cutoff or issue_time, require_availability=period is not None
    )
    buckets: dict[UtcDatetime, list[RatingDerivedDischarge]] = defaultdict(list)
    identities: dict[object, RatingDerivedDischarge] = {}
    natural: dict[tuple[object, UtcDatetime], RatingDerivedDischarge] = {}
    for sample in samples:
        if sample.timestamp >= cutoff:
            raise ValueError("rating inputs must precede the current UTC day")
        previous = identities.setdefault(sample.observation_id, sample)
        duplicate = natural.setdefault((sample.station_id, sample.timestamp), sample)
        if previous != sample or duplicate != sample:
            raise ValueError("conflicting derived source identity or natural key")
    for sample in identities.values():
        if period is not None and (
            sample.recorded_at is None or sample.recorded_at > issue_time
        ):
            continue
        day = (
            period.grid.floor(sample.timestamp)
            if period is not None
            else ensure_utc(
                sample.timestamp.replace(hour=0, minute=0, second=0, microsecond=0)
            )
        )
        buckets[day].append(sample)
    measured_days = {
        row["timestamp"]
        for row in measured.iter_rows(named=True)
        if isinstance(row.get("discharge"), (int, float))
        and math.isfinite(row["discharge"])
    }
    additions: list[dict[str, object]] = []
    legacy_support: list[RatingDaySupport] = []
    period_support: list[RatingPeriodSupport] = []
    latest = None
    policies: set[str] = set()
    insufficient_support = 0
    for day, rows in sorted(buckets.items()):
        label = day + label_offset
        if label in measured_days or day in held_periods:
            continue
        accepted = [row for row in rows if row.discharge is not None]
        if not accepted:
            insufficient_support += int(native_grid is not None)
            continue
        if native_grid is not None:
            step = period.grid.step if period is not None else timedelta(days=1)
            first = native_grid.floor(day)
            if first < day:
                first = ensure_utc(first + native_grid.step)
            if step % native_grid.step or {row.timestamp for row in accepted} != {
                first + index * native_grid.step
                for index in range(step // native_grid.step)
            }:
                insufficient_support += 1
                continue
        policies.update(json.loads(row.content)["policy"] for row in rows)
        value = math.fsum(
            row.discharge / len(accepted)
            for row in accepted
            if row.discharge is not None
        )
        if period is not None and period.aggregation is AggregationMethod.MAX:
            value = max(row.discharge for row in accepted if row.discharge is not None)
        if not math.isfinite(value):
            raise ValueError("nonfinite rating daily aggregate")
        warnings = {warning for row in rows for warning in row.warnings}
        # No coverage claim is inferred from sparse readings or unknown cadence.
        warnings.add("partial_daily_support")
        warnings.add("accepted_measured_discharge_absent")
        if any(
            day <= source.timestamp < day + timedelta(days=1)
            for source in unreconciled_sources
        ):
            warnings.add("rating_unreconciled_sources_omitted")
        for row in rows:
            valid_to = json.loads(row.content)["curve"]["valid_to"]
            if valid_to is not None and datetime.fromisoformat(valid_to) <= issue_time:
                warnings.add("rating_expired_at_issue")
        times = sorted(row.timestamp for row in accepted)
        latest = max(latest, times[-1]) if latest else times[-1]
        unassessed = sum("qc_unassessed" in row.warnings for row in accepted)
        available_at = max(
            [
                day + timedelta(days=1),
                *(row.recorded_at for row in rows if row.recorded_at is not None),
            ]
        )
        support = RatingSampleSupport(
            day=day,
            fingerprints=tuple(sorted(row.fingerprint for row in rows)),
            accepted=len(accepted),
            rejected=len(rows) - len(accepted),
            extrapolated=sum(
                any(w.startswith("extrapolated_") for w in row.warnings)
                for row in accepted
            ),
            assessed=len(accepted) - unassessed,
            unassessed=unassessed,
            first=times[0],
            last=times[-1],
            warnings=tuple(sorted(warnings)),
        )
        if period is None:
            legacy_support.append(RatingDaySupport(**asdict(support)))
        else:
            period_support.append(
                RatingPeriodSupport(**asdict(support), available_at=available_at)
            )
        addition: dict[str, object] = {"timestamp": label, "discharge": value}
        if period is not None:
            epoch = ensure_utc(datetime.fromisoformat("1970-01-01T00:00:00+00:00"))
            addition["available_at_us:discharge"] = (available_at - epoch) // timedelta(
                microseconds=1
            )
        additions.append(addition)
    if insufficient_support:
        log.info(
            "rating.dated_period_support_incomplete",
            periods=insufficient_support,
            issue_time=issue_time.isoformat(),
            station_id=str(samples[0].station_id),
        )
    if not additions:
        return measured, None, None
    derived = pl.DataFrame(additions)
    if "timestamp" not in measured.columns:
        merged = derived
    else:
        renamed = {"discharge": "_rating_q"}
        if period is not None:
            renamed[availability] = "_rating_available"
        merged = measured.join(
            derived.rename(renamed),
            on="timestamp",
            how="full",
            coalesce=True,
        )
        if "discharge" not in merged.columns:
            merged = merged.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("discharge")
            )
        if period is not None:
            if availability not in merged.columns:
                merged = merged.with_columns(
                    pl.lit(None, dtype=pl.Int64).alias(availability)
                )
            merged = merged.with_columns(
                pl.when(pl.col("discharge").is_not_null())
                .then(pl.col(availability))
                .otherwise(pl.col("_rating_available"))
                .cast(pl.Int64)
                .alias(availability)
            ).drop("_rating_available")
        merged = merged.with_columns(
            pl.coalesce("discharge", "_rating_q").alias("discharge")
        ).drop("_rating_q")
    omissions = tuple(
        source
        for source in unreconciled_sources
        if (
            period.grid.floor(source.timestamp) + label_offset
            if period is not None
            else source.timestamp.replace(hour=0, minute=0, second=0, microsecond=0)
        )
        not in measured_days
    )
    rating_lineage: RatingInputLineage | RatingPeriodInputLineage
    if period is None:
        if weather_cycle_time is None:
            raise ValueError("legacy rating lineage requires a weather cycle")
        rating_lineage = RatingInputLineage(
            issue_time=issue_time,
            weather_cycle_time=weather_cycle_time,
            days=tuple(legacy_support),
            unreconciled_sources=omissions,
        )
    else:
        rating_lineage = RatingPeriodInputLineage(
            issue_time=issue_time,
            weather_cycle_time=weather_cycle_time,
            days=tuple(period_support),
            unreconciled_sources=omissions,
            period_definition=period,
        )
    lineage = ForecastInputLineage(
        transformation_versions=tuple(sorted(policies)),
        rating_input=rating_lineage,
    )
    return merged.sort("timestamp"), lineage, latest
