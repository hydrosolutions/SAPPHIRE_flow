from __future__ import annotations

import hashlib
import math
import threading  # noqa: TC003
from bisect import bisect_right
from collections.abc import (
    Callable,  # noqa: TC003
    Collection,  # noqa: TC003 — runtime isinstance/set use in fetch_observations
    Sequence,  # noqa: TC003
)
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta  # noqa: TC003
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias
from uuid import UUID, uuid4

import polars as pl
from sqlalchemy.exc import IntegrityError

from sapphire_flow.exceptions import (
    ArtifactIntegrityError,
    CaptureAbandonedError,
    ConfigurationError,
    ConflictError,
    DeliveryCollisionError,
    ForecastRetryConflictError,
    StoreError,
)
from sapphire_flow.services.forecast_retry import (
    SUPERSEDING_ROWS,
    ForecastRetryRow,
    classify_forecast_retry,
    retry_conflict_message,
)
from sapphire_flow.services.observation_history import (
    check_history_bounds,
    unique_readings,
)
from sapphire_flow.store.observation_store import _dedupe_raw_observations
from sapphire_flow.types.alert import Alert  # noqa: TC001
from sapphire_flow.types.auth import AuditEntry  # noqa: TC001
from sapphire_flow.types.basin import Basin  # noqa: TC001
from sapphire_flow.types.calculated_station import ComponentWeight  # noqa: TC001
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc  # noqa: TC001
from sapphire_flow.types.domain import (  # noqa: TC001
    ClimBaseline,
    ParameterDefinition,
    QcFlag,
    StationThreshold,
)
from sapphire_flow.types.ensemble import ForecastEnsemble  # noqa: TC001
from sapphire_flow.types.enums import (
    AlertSource,
    AlertStatus,
    EnsembleRepresentation,
    FlowRegime,
    ForcingType,
    ForecastDataUse,
    ForecastStatus,
    InputQualityLevel,
    ModelArtifactStatus,
    ModelAssignmentStatus,
    ObservationSource,
    PipelineCheckType,
    QcStatus,
    SkillFreshness,
    SkillSource,
    SpatialRepresentation,
    StationKind,
    StationOwnership,
    StationStatus,
    TrainingProvenance,
    WeatherSourceRole,
)
from sapphire_flow.types.forecast import (  # noqa: TC001
    ForecastAdjustment,
    ForeignForecast,
    HindcastForecast,
    OperationalForecast,
)
from sapphire_flow.types.forecast_evidence import (
    EvidenceStatus,
    PersistedForecastEvidence,
    incomplete_evidence,
)
from sapphire_flow.types.forecast_summary import ForecastSummaryRow  # noqa: TC001
from sapphire_flow.types.historical_forcing import (
    HistoricalForcingRecord,  # noqa: TC001
    RawHistoricalForcing,  # noqa: TC001
)
from sapphire_flow.types.ids import (
    AlertId,
    ArtifactId,
    BasinId,
    ForecastAdjustmentId,
    ForecastId,
    ForeignForecastId,
    HindcastForecastId,
    HistoricalForcingId,
    ModelId,
    ObservationId,
    ObservationVersionId,
    PackageId,
    RatingCurveId,
    RejectedForecastId,
    StationGroupId,
    StationId,
    TenantId,
)
from sapphire_flow.types.model import (  # noqa: TC001
    ModelArtifactProvenance,
    ModelArtifactRecord,
    ModelRecord,
    StoredArtifact,
)
from sapphire_flow.types.observation import (  # noqa: TC001
    ArchivedObservationValue,
    Observation,
    RawObservation,
    RawObservationWriteResult,
)
from sapphire_flow.types.observation_history import HistoryRead, HistoryReading
from sapphire_flow.types.observation_read import (
    ObservationReadPurpose,
    ObservationWindowStart,
    QcContextRequirement,
    QcContextWindow,
    QcReadToken,
)
from sapphire_flow.types.pipeline import PipelineHealthRecord  # noqa: TC001
from sapphire_flow.types.rating_curve import RatingCurve  # noqa: TC001
from sapphire_flow.types.rejected_forecast import (
    PersistedRejectedForecast,
    RejectedForecastEntry,
    validate_rejected_assignment,
)
from sapphire_flow.types.skill import (  # noqa: TC001
    FlowRegimeConfig,
    SkillBreakdown,
    SkillDiagram,
    SkillEvaluationContext,
    SkillScore,
)
from sapphire_flow.types.skill_evaluation import EvaluationInputPurpose
from sapphire_flow.types.station import (  # noqa: TC001
    GroupModelAssignment,
    ModelAssignment,
    StationConfig,
    StationGroup,
    StationWeatherSource,
)
from sapphire_flow.types.station_readiness import (  # noqa: TC001
    ForcingSummaryRow,
    ObservationSummaryRow,
)
from sapphire_flow.types.tenant import (  # noqa: TC001
    DEFAULT_TENANT_CODE,
    DEFAULT_TENANT_ID,
    Tenant,
)
from sapphire_flow.types.threshold_import import (
    ThresholdImportStatus,
    classify_threshold_import,
)
from sapphire_flow.types.weather import (  # noqa: TC001
    GriddedForecast,
    WeatherForecastRecord,
)

_ObservationNaturalKey: TypeAlias = tuple[
    StationId, UtcDatetime, str, ObservationSource
]


if TYPE_CHECKING:
    from sapphire_flow.types.provisional_hindcast import ProvisionalSkillEvidence
    from sapphire_flow.types.rated_threshold_skill import RatedThresholdEvaluation
    from sapphire_flow.types.weather_summary import PersistedWeatherSummary


class FakeObservationStore:
    def __init__(
        self, *, purpose: ObservationReadPurpose = ObservationReadPurpose.TRUSTED
    ) -> None:
        if purpose not in tuple(ObservationReadPurpose):
            raise ValueError("observation read purpose must be typed")
        if purpose is ObservationReadPurpose.SOURCE_AUDIT:
            raise ValueError("SOURCE_AUDIT requires a restricted D2 capability")
        self._purpose = purpose
        self._observations: dict[ObservationId, Observation] = {}
        self._unit_holds: dict[ObservationId, set[str]] = {}
        self._unit_evidence: dict[ObservationId, Observation] = {}
        self.fetch_observations_call_count: int = 0

    def qc_context_reader(self) -> FakeObservationStore:
        reader = FakeObservationStore(purpose=ObservationReadPurpose.QC_CONTEXT)
        reader._observations = self._observations
        reader._unit_holds = self._unit_holds
        reader._unit_evidence = self._unit_evidence
        return reader

    def hold_unit_observation(
        self, observation_id: ObservationId, hold_id: str
    ) -> None:
        self._unit_holds.setdefault(observation_id, set()).add(hold_id)

    def release_unit_hold(self, observation_id: ObservationId, hold_id: str) -> None:
        self._unit_holds.get(observation_id, set()).discard(hold_id)

    def record_unit_evidence(self, observation: Observation) -> None:
        self._unit_evidence[observation.id] = observation

    def _unit_visible(self, observation: Observation) -> bool:
        evidence = self._unit_evidence.get(observation.id)
        canonical = evidence is not None and all(
            getattr(evidence, key) == getattr(observation, key)
            for key in (
                "station_id",
                "timestamp",
                "parameter",
                "value",
                "source",
                "rating_curve_id",
                "rating_curve_correction_version",
                "delivery_id",
            )
        )
        if evidence is not None and not canonical:
            return False
        if self._unit_holds.get(observation.id):
            return self._purpose is ObservationReadPurpose.QC_CONTEXT and canonical
        return True

    _snapshot_fields = (
        "id",
        "station_id",
        "timestamp",
        "parameter",
        "value",
        "source",
        "rating_curve_id",
        "rating_curve_correction_version",
        "delivery_id",
    )

    def _snapshot_context(
        self,
        observation: Observation,
        window: QcContextWindow | None,
    ) -> tuple[str, int, list[UtcDatetime]]:
        rows = [
            row
            for row in self._observations.values()
            if row.station_id == observation.station_id
            and row.parameter == observation.parameter
            and (window is None or window.start <= row.timestamp < window.end)
            and (window is None or window.source is None or row.source == window.source)
        ]
        series_ids = {row.id for row in rows}
        context = (
            window,
            sorted(
                (str(row.id), tuple(getattr(row, key) for key in self._snapshot_fields))
                for row in rows
            ),
            sorted(
                (
                    str(key),
                    tuple(getattr(evidence, name) for name in self._snapshot_fields),
                )
                for key, evidence in self._unit_evidence.items()
                if key in series_ids
            ),
            sorted(
                (str(key), sorted(holds))
                for key, holds in self._unit_holds.items()
                if key in series_ids
            ),
        )
        excluded = sorted(row.timestamp for row in rows if not self._unit_visible(row))
        return (
            hashlib.sha256(repr(context).encode()).hexdigest(),
            len(rows) - len(excluded),
            excluded,
        )

    def _snapshot(
        self,
        observation: Observation,
        window: QcContextWindow | None = None,
        context: tuple[str, int, list[UtcDatetime]] | None = None,
    ) -> Observation:
        if self._purpose is ObservationReadPurpose.TRUSTED:
            return replace(
                observation,
                qc_read_token=None,
                qc_context_segment=0,
                qc_context_requirement=QcContextRequirement.ORDINARY,
            )
        context_hash, cohort_size, excluded = (
            self._snapshot_context(observation, window) if context is None else context
        )
        state = tuple(getattr(observation, key) for key in self._snapshot_fields)
        return replace(
            observation,
            qc_read_token=QcReadToken(
                state_sha256=hashlib.sha256(repr(state).encode()).hexdigest(),
                context_sha256=context_hash,
                qc_state_sha256=hashlib.sha256(
                    repr(
                        (
                            observation.qc_status,
                            observation.qc_flags,
                            observation.qc_rule_version,
                        )
                    ).encode()
                ).hexdigest(),
                cohort_size=cohort_size,
                window=window,
            ),
            qc_context_segment=bisect_right(excluded, observation.timestamp),
            qc_context_requirement=(
                QcContextRequirement.UNIT_GOVERNED
                if self._unit_holds.get(observation.id)
                or observation.id in self._unit_evidence
                else QcContextRequirement.ORDINARY
            ),
        )

    def fetch_observation_by_id(
        self, observation_id: ObservationId
    ) -> Observation | None:
        obs = self._observations.get(observation_id)
        if obs is None or not self._unit_visible(obs):
            return None
        window = (
            QcContextWindow(
                station_id=obs.station_id,
                parameter=obs.parameter,
                start=obs.timestamp,
                end=obs.timestamp + timedelta(microseconds=1),
                source=obs.source,
            )
            if self._purpose is ObservationReadPurpose.QC_CONTEXT
            else None
        )
        return self._snapshot(obs, window)

    def update_qc_if_current(
        self,
        observation: Observation,
        qc_status: QcStatus,
        qc_flags: list[QcFlag],
        qc_rule_version: str | None = None,
    ) -> bool:
        return self.update_qc_batch_if_current(
            [(observation, qc_status, qc_flags)], qc_rule_version
        )

    def update_qc_batch_if_current(
        self,
        updates: list[tuple[Observation, QcStatus, list[QcFlag]]],
        qc_rule_version: str | None = None,
    ) -> bool:
        if not updates:
            return True
        if len({obs.id for obs, _, _ in updates}) != len(updates):
            raise ValueError("conditional QC batch requires distinct targets")
        first = updates[0][0].qc_read_token
        if any(
            obs.qc_read_token is None
            or obs.qc_read_token.window is None
            or obs.qc_read_token.qc_state_sha256 is None
            for obs, _, _ in updates
        ):
            raise ValueError("conditional QC requires a bounded snapshot read token")
        assert first is not None and first.window is not None
        if any(
            o.qc_read_token is None
            or o.qc_read_token.window != first.window
            or o.qc_read_token.context_sha256 != first.context_sha256
            for o, _, _ in updates
        ):
            raise ValueError("conditional QC batch requires one shared snapshot")
        context = self._snapshot_context(updates[0][0], first.window)
        for obs, _, _ in updates:
            current = self._observations.get(obs.id)
            if current is None or not self._unit_visible(current):
                return False
            token = obs.qc_read_token
            if (
                self._snapshot(
                    current, token.window if token else None, context
                ).qc_read_token
                != token
            ):
                return False
        for obs, status, flags in updates:
            self.update_qc(obs.id, status, flags, qc_rule_version)
        return True

    def fetch_observation_history(
        self, request: HistoryRead
    ) -> tuple[HistoryReading, ...]:
        if self._purpose is not ObservationReadPurpose.TRUSTED:
            raise ValueError("observation history requires a trusted read purpose")
        rows = unique_readings(
            HistoryReading(
                station_id=row.station_id, timestamp=row.timestamp, value=row.value
            )
            for row in self._observations.values()
            if row.station_id in request.station_ids
            and request.start <= row.timestamp <= request.as_of
            and row.parameter == request.parameter
            and row.source is request.source
            and row.qc_status is request.qc_status
            and row.delivery_id not in request.excluded_delivery_ids
            and self._unit_visible(row)
            and row.value is not None
            and math.isfinite(row.value)
        )
        check_history_bounds(request, rows)
        return rows

    def fetch_latest_observations(
        self,
        station_ids: list[StationId],
        parameter: str,
        window_start: UtcDatetime,
        as_of: UtcDatetime,
        *,
        source: ObservationSource,
        excluded_delivery_ids: frozenset[str] = frozenset(),
        qc_status: QcStatus | None = None,
        window_start_bound: ObservationWindowStart = ObservationWindowStart.INCLUSIVE,
    ) -> dict[StationId, Observation | None]:
        if self._purpose is not ObservationReadPurpose.TRUSTED:
            raise ValueError("latest observations require a trusted read purpose")
        if window_start > as_of:
            raise ValueError("latest observation window starts after as_of")
        result: dict[StationId, Observation | None] = dict.fromkeys(station_ids)
        for observation in self._observations.values():
            if (
                observation.station_id not in result
                or observation.parameter != parameter
                or observation.source != source
                or not window_start <= observation.timestamp <= as_of
                or (
                    window_start_bound is ObservationWindowStart.EXCLUSIVE
                    and observation.timestamp == window_start
                )
                or (qc_status is not None and observation.qc_status is not qc_status)
                or not self._unit_visible(observation)
                or (
                    excluded_delivery_ids
                    and observation.delivery_id in excluded_delivery_ids
                )
            ):
                continue
            previous = result[observation.station_id]
            if previous is None or observation.timestamp > previous.timestamp:
                result[observation.station_id] = self._snapshot(observation)
        return result

    def fetch_latest_capture_timestamp(
        self, station_id: StationId, parameter: str
    ) -> UtcDatetime | None:
        stamps = [
            o.timestamp
            for o in self._observations.values()
            if o.station_id == station_id and o.parameter == parameter
        ]
        return max(stamps) if stamps else None

    def fetch_delivery_observations(
        self, delivery_id: str, station_ids: list[StationId]
    ) -> list[Observation]:
        if self._purpose is ObservationReadPurpose.QC_CONTEXT:
            raise ValueError("delivery QC requires an explicit bounded context window")
        wanted = set(station_ids)
        return sorted(
            (
                self._snapshot(observation)
                for observation in self._observations.values()
                if observation.delivery_id == delivery_id
                and self._unit_visible(observation)
                and observation.station_id in wanted
            ),
            key=lambda observation: (
                str(observation.station_id),
                observation.timestamp,
            ),
        )

    def delete_delivery_observations(
        self, delivery_id: str, station_ids: list[StationId]
    ) -> int:
        observations = self.fetch_delivery_observations(delivery_id, station_ids)
        for observation in observations:
            del self._observations[observation.id]
        return len(observations)

    def store_observations(self, observations: list[Observation]) -> None:
        by_natural_key = self._natural_key_index()
        self._check_delivery_collisions(observations, by_natural_key)
        for obs in observations:
            key = self._natural_key(obs)
            existing = by_natural_key.get(key)
            stored = replace(obs, id=existing.id) if existing is not None else obs
            previous = self._observations.get(stored.id)
            self._observations[stored.id] = stored
            self._replace_index_entry(by_natural_key, stored, previous)

    @staticmethod
    def _natural_key(
        observation: Observation | RawObservation,
    ) -> _ObservationNaturalKey:
        return (
            observation.station_id,
            observation.timestamp,
            observation.parameter,
            observation.source,
        )

    def _natural_key_index(self) -> dict[_ObservationNaturalKey, Observation]:
        by_natural_key: dict[_ObservationNaturalKey, Observation] = {}
        for stored in self._observations.values():
            by_natural_key.setdefault(self._natural_key(stored), stored)
        return by_natural_key

    def _replace_index_entry(
        self,
        by_natural_key: dict[_ObservationNaturalKey, Observation],
        stored: Observation,
        previous: Observation | None,
    ) -> None:
        if previous is not None:
            previous_key = self._natural_key(previous)
            old_key_points_to_previous = by_natural_key.get(previous_key) == previous
            if previous_key != self._natural_key(stored) and old_key_points_to_previous:
                del by_natural_key[previous_key]
                replacement = next(
                    (
                        observation
                        for observation in self._observations.values()
                        if observation.id != stored.id
                        and self._natural_key(observation) == previous_key
                    ),
                    None,
                )
                if replacement is not None:
                    by_natural_key[previous_key] = replacement
        by_natural_key[self._natural_key(stored)] = stored

    def _check_delivery_collisions(
        self,
        observations: list[Observation] | list[RawObservation],
        by_natural_key: dict[_ObservationNaturalKey, Observation],
    ) -> None:
        incoming: dict[_ObservationNaturalKey, str | None] = {}
        for observation in observations:
            key = self._natural_key(observation)
            if key in incoming and incoming[key] != observation.delivery_id:
                raise DeliveryCollisionError(observation.station_id)
            incoming[key] = observation.delivery_id
            existing = by_natural_key.get(key)
            if existing is not None and existing.delivery_id != observation.delivery_id:
                raise DeliveryCollisionError(observation.station_id)

    def store_raw_observations(
        self, observations: list[RawObservation]
    ) -> list[ObservationId]:
        return list(self.store_raw_observations_detailed(observations).written_ids)

    def store_raw_observations_detailed(
        self, observations: list[RawObservation]
    ) -> RawObservationWriteResult:
        deduped = _dedupe_raw_observations(observations)
        by_natural_key = self._natural_key_index()
        self._check_delivery_collisions(deduped, by_natural_key)
        inserted: list[ObservationId] = []
        updated: list[ObservationId] = []
        for raw in deduped:
            existing = by_natural_key.get(self._natural_key(raw))
            if existing is not None:
                provenance_unchanged = (
                    existing.rating_curve_id == raw.rating_curve_id
                    and existing.rating_curve_correction_version
                    == raw.rating_curve_correction_version
                )
                if existing.value == raw.value and provenance_unchanged:
                    continue
                stored = replace(
                    existing,
                    value=raw.value,
                    rating_curve_id=raw.rating_curve_id,
                    rating_curve_correction_version=(
                        raw.rating_curve_correction_version
                    ),
                    qc_status=QcStatus.RAW,
                    qc_flags=[],
                    qc_rule_version=None,
                    delivery_id=raw.delivery_id,
                )
                previous = self._observations.get(existing.id)
                self._observations[existing.id] = stored
                self._replace_index_entry(by_natural_key, stored, previous)
                updated.append(existing.id)
                continue

            oid = ObservationId(uuid4())
            obs = Observation(
                id=oid,
                station_id=raw.station_id,
                timestamp=raw.timestamp,
                parameter=raw.parameter,
                value=raw.value,
                source=raw.source,
                rating_curve_id=raw.rating_curve_id,
                rating_curve_correction_version=raw.rating_curve_correction_version,
                qc_status=QcStatus.RAW,
                qc_flags=[],
                qc_rule_version=None,
                created_at=raw.timestamp,
                delivery_id=raw.delivery_id,
            )
            self._observations[oid] = obs
            self._replace_index_entry(by_natural_key, obs, None)
            inserted.append(oid)
        return RawObservationWriteResult(
            written_ids=tuple([*inserted, *updated]),
            inserted_ids=tuple(inserted),
            updated_ids=tuple(updated),
        )

    def update_qc(
        self,
        observation_id: ObservationId,
        qc_status: QcStatus,
        qc_flags: list[QcFlag],
        qc_rule_version: str | None = None,
    ) -> None:
        obs = self._observations[observation_id]
        self._observations[observation_id] = replace(
            obs, qc_status=qc_status, qc_flags=qc_flags, qc_rule_version=qc_rule_version
        )

    def update_delivery_qc(
        self,
        observation_id: ObservationId,
        delivery_id: str,
        qc_status: QcStatus,
        qc_flags: list[QcFlag],
        qc_rule_version: str | None,
    ) -> bool:
        observation = self._observations.get(observation_id)
        if observation is None or observation.delivery_id != delivery_id:
            return False
        self.update_qc(observation_id, qc_status, qc_flags, qc_rule_version)
        return True

    def fetch_observations(
        self,
        station_id: StationId,
        parameter: str,
        start: UtcDatetime,
        end: UtcDatetime,
        qc_status: QcStatus | Collection[QcStatus] | None = None,
        source: ObservationSource | None = None,
    ) -> list[Observation]:
        if self._purpose is ObservationReadPurpose.QC_CONTEXT and qc_status is not None:
            raise ValueError(
                "QC context requires full cohort; select targets after reading"
            )
        self.fetch_observations_call_count += 1
        # Plan 316 T1: mirror the store's scalar-or-collection filter exactly.
        # A fake that accepted only the scalar would make every two-status
        # caller untestable against it.
        accepted: set[QcStatus] | None
        if qc_status is None:
            accepted = None
        elif isinstance(qc_status, QcStatus):
            accepted = {qc_status}
        else:
            accepted = set(qc_status)
        window = QcContextWindow(
            station_id=station_id,
            parameter=parameter,
            start=start,
            end=end,
            source=source,
        )
        rows = [
            o
            for o in self._observations.values()
            if o.station_id == station_id
            and self._unit_visible(o)
            and o.parameter == parameter
            and start <= o.timestamp < end
            and (accepted is None or o.qc_status in accepted)
            and (source is None or o.source == source)
        ]
        context = (
            self._snapshot_context(rows[0], window)
            if rows and self._purpose is ObservationReadPurpose.QC_CONTEXT
            else None
        )
        return [self._snapshot(row, window, context) for row in rows]

    def fetch_latest_timestamp(
        self, station_id: StationId, parameter: str
    ) -> UtcDatetime | None:
        timestamps = [
            o.timestamp
            for o in self._observations.values()
            if o.station_id == station_id
            and o.parameter == parameter
            and self._unit_visible(o)
        ]
        return max(timestamps) if timestamps else None

    def fetch_station_summary(
        self, station_id: StationId
    ) -> tuple[ObservationSummaryRow, ...]:
        groups: dict[tuple[str, str, QcStatus, str | None], list[UtcDatetime]] = {}
        for o in self._observations.values():
            if o.station_id == station_id and self._unit_visible(o):
                key = (o.parameter, o.source.value, o.qc_status, o.qc_rule_version)
                groups.setdefault(key, []).append(o.timestamp)
        return tuple(
            ObservationSummaryRow(
                parameter=p,
                source=src,
                qc_status=qc,
                qc_rule_version=v,
                count=len(ts),
                first=min(ts),
                last=max(ts),
            )
            for (p, src, qc, v), ts in sorted(
                groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2].value)
            )
        )

    def fetch_observations_batch(
        self,
        station_ids: list[StationId],
        parameter: str,
        start: UtcDatetime,
        end: UtcDatetime,
        qc_status: QcStatus | None = None,
        source: ObservationSource | None = None,
    ) -> dict[StationId, list[Observation]]:
        if self._purpose is ObservationReadPurpose.QC_CONTEXT and qc_status is not None:
            raise ValueError(
                "QC context requires full cohort; select targets after reading"
            )
        return {
            sid: self.fetch_observations(sid, parameter, start, end, qc_status, source)
            for sid in station_ids
        }

    def observations(self) -> list[Observation]:
        return list(self._observations.values())

    def fetch_derived_observations_by_curve(
        self,
        station_id: StationId,
        rating_curve_id: RatingCurveId,
    ) -> list[Observation]:
        rows = [
            o
            for o in self._observations.values()
            if o.station_id == station_id
            and o.rating_curve_id == rating_curve_id
            and self._unit_visible(o)
        ]
        contexts: dict[str, tuple[str, int, list[UtcDatetime]]] = {}
        snapshots = []
        for row in rows:
            if (
                self._purpose is ObservationReadPurpose.QC_CONTEXT
                and row.parameter not in contexts
            ):
                contexts[row.parameter] = self._snapshot_context(row, None)
            snapshots.append(self._snapshot(row, context=contexts.get(row.parameter)))
        return snapshots


class FakeForecastStore:
    """Models `uq_forecasts_station_model_issued_param` and Plan 327's retry
    decision table, because a fake that silently overwrites on the natural key
    cannot exercise EITHER half of the behaviour the real store has: the
    duplicate it refuses, or the identical re-run it resumes.

    Plan 328: it also models supersession — a row 1 or 2 re-run marks the
    stored forecast `SUPERSEDED` and writes the replacement, the natural-key
    map follows the replacement, and every CURRENT reader excludes the
    superseded row while by-id access keeps it. ⚠️ If this drifts from
    `PgForecastStore` the flow tests built on it prove nothing.

    ⚠️ Evidence fidelity stops there, deliberately. Like `PgForecastStore`,
    every stored forecast gets an evidence record (`evidence=None` becomes
    `prediction_capture_unavailable`, matching the real store) — historical
    absence is reached ONLY through `seed_pre_capture_forecast`, never by
    passing `evidence=None`. This fake does NOT run the combined-contributor
    gap check, so persistence fidelity for a combination's evidence can only
    be proven against Postgres
    (`tests/integration/store/test_forecast_store_retry.py`,
    `tests/integration/flows/test_forecast_cycle_resume_pg.py`)."""

    def __init__(self, *, data_use: ForecastDataUse = ForecastDataUse.STANDARD) -> None:
        if not isinstance(data_use, ForecastDataUse):
            raise ValueError("forecast store data use must be typed")
        self._data_use = data_use
        self._forecasts: dict[ForecastId, OperationalForecast] = {}
        self._by_key: dict[
            tuple[StationId, ModelId, UtcDatetime, str, ForecastDataUse], ForecastId
        ] = {}
        # A forecast MISSING from this map has no evidence row: the
        # pre-migration-0057 historical case, which `fetch_evidence` reports as
        # a synthetic `pre_capture_forecast` marker rather than `None`.
        self._evidence: dict[ForecastId, PersistedForecastEvidence] = {}
        self._weather_summaries: dict[ForecastId, PersistedWeatherSummary] = {}

    @property
    def data_use(self) -> ForecastDataUse:
        return self._data_use

    def _current_id_for_key(
        self, key: tuple[StationId, ModelId, UtcDatetime, str, ForecastDataUse]
    ) -> ForecastId | None:
        """Mirror `uq_forecasts_station_model_issued_param`'s PARTIAL
        predicate: a SUPERSEDED row does not occupy the natural key.

        ⛔ Reading `_by_key` directly is the divergence this exists to stop.
        A seeded-superseded row (or one superseded earlier) would otherwise
        make an identical submission return the SUPERSEDED id, where Postgres
        excludes it from the lookup and inserts a new forecast.
        """
        existing_id = self._by_key.get(key)
        if existing_id is None:
            return None
        stored = self._forecasts.get(existing_id)
        if stored is None or stored.status is ForecastStatus.SUPERSEDED:
            return None
        return existing_id

    def store_forecast(self, forecast: OperationalForecast) -> ForecastId:
        if forecast.data_use is not self._data_use:
            raise ValueError("forecast data use differs from store purpose")
        from sapphire_flow.services.selected_weather_evidence import (
            validate_selected_forecast,
        )

        validated_weather = validate_selected_forecast(forecast)
        key = (
            forecast.station_id,
            forecast.model_id,
            forecast.issued_at,
            forecast.ensemble.parameter,
            forecast.data_use,
        )
        superseding: ForecastId | None = None
        existing_id = self._current_id_for_key(key)
        if existing_id is not None:
            stored = self._forecasts[existing_id]
            row = classify_forecast_retry(stored=stored, recomputed=forecast)
            if (
                row is ForecastRetryRow.IDENTICAL
                and forecast.weather_evidence_version == 1
            ):
                from sapphire_flow.services.selected_weather_evidence import (
                    selected_weather_retry_key,
                )

                if selected_weather_retry_key(
                    self.fetch_evidence(existing_id), forecast=stored
                ) != selected_weather_retry_key(forecast.evidence, forecast=forecast):
                    row = ForecastRetryRow.WEATHER_INPUT_DIFFERS
            if row is ForecastRetryRow.IDENTICAL:
                return existing_id
            if row not in SUPERSEDING_ROWS:
                raise ForecastRetryConflictError(
                    retry_conflict_message(row, stored=stored, recomputed=forecast),
                    row=row,
                    forecast_id=existing_id,
                    station_id=forecast.station_id,
                    model_id=forecast.model_id,
                    issued_at=forecast.issued_at,
                    parameter=forecast.ensemble.parameter,
                )
            superseding = existing_id
        # `forecasts.id` is the PRIMARY KEY. This guard sits AFTER the
        # resume/refuse branches — a row-4 resume never reaches the INSERT, so
        # re-submitting the very same forecast object still resumes — but
        # BEFORE any mutation, because this fake has no transaction to roll
        # back. Postgres marks, hits the PK violation on the INSERT, and
        # rolls the mark back with it; the only way to end in the same state
        # here is to refuse before touching anything.
        # ⛔ Raising AFTER the mark leaves the original SUPERSEDED and
        # therefore invisible to every current read, where Postgres leaves it
        # untouched and a later re-submission resumes it cleanly.
        if forecast.id in self._forecasts:
            raise IntegrityError(
                "INSERT INTO forecasts",
                {},
                Exception(
                    f"duplicate key value violates unique constraint "
                    f'"forecasts_pkey" (id={forecast.id})'
                ),
            )
        if superseding is not None:
            # Plan 328 T2 — mark, then write the replacement. The original's
            # evidence record is NOT touched (the real store cannot touch it:
            # migration 0057 rejects UPDATE/DELETE on it).
            superseded = self._forecasts[superseding]
            self._forecasts[superseding] = replace(
                superseded,
                status=ForecastStatus.SUPERSEDED,
                version=superseded.version + 1,
            )
        self._forecasts[forecast.id] = forecast
        self._by_key[key] = forecast.id
        evidence = forecast.evidence or incomplete_evidence(
            "prediction_capture_unavailable"
        )
        self._evidence[forecast.id] = PersistedForecastEvidence(
            status=evidence.status,
            manifest_json=evidence.manifest_json,
            snapshot=evidence.snapshot,
            snapshot_sha256=evidence.snapshot_sha256,
            artifact=evidence.artifact,
            artifact_sha256=evidence.artifact_sha256,
            thresholds_json=None,
            reason=evidence.reason,
        )
        if validated_weather is not None:
            from sapphire_flow.services.weather_summary import summarize_weather_use
            from sapphire_flow.store.weather_summary_codec import bind_weather_summary

            assert evidence.snapshot_sha256 is not None
            assert forecast.weather_evidence_version in (1, 2)
            self._weather_summaries[forecast.id] = bind_weather_summary(
                summarize_weather_use(validated_weather),
                manifest_json=evidence.manifest_json,
                snapshot_sha256=evidence.snapshot_sha256,
                weather_evidence_version=forecast.weather_evidence_version,
            )
        return forecast.id

    def fetch_weather_summary(
        self, forecast_id: ForecastId
    ) -> PersistedWeatherSummary | None:
        if self.fetch_forecast(forecast_id) is None:
            return None
        return self._weather_summaries.get(forecast_id)

    def seed_pre_capture_forecast(self, forecast: OperationalForecast) -> ForecastId:
        """Write a forecast with NO evidence record — the pre-migration-0057
        historical case. `store_forecast` cannot produce this (neither can the
        real store), so it is seeded explicitly rather than by handing
        `store_forecast` an `evidence=None` forecast."""
        self._forecasts[forecast.id] = forecast
        self._by_key[
            (
                forecast.station_id,
                forecast.model_id,
                forecast.issued_at,
                forecast.ensemble.parameter,
                forecast.data_use,
            )
        ] = forecast.id
        return forecast.id

    def fetch_forecasts_by_ids(
        self,
        forecast_ids: list[ForecastId],
    ) -> dict[ForecastId, OperationalForecast]:
        return {
            fid: row
            for fid in forecast_ids
            if (row := self.fetch_forecast(fid)) is not None
        }

    def fetch_forecast(self, forecast_id: ForecastId) -> OperationalForecast | None:
        forecast = self._forecasts.get(forecast_id)
        return (
            forecast
            if forecast is not None and forecast.data_use is self._data_use
            else None
        )

    def fetch_evidence(
        self, forecast_id: ForecastId
    ) -> PersistedForecastEvidence | None:
        if self.fetch_forecast(forecast_id) is None:
            return None
        persisted = self._evidence.get(forecast_id)
        if persisted is not None:
            return persisted
        if forecast_id not in self._forecasts:
            return None
        return PersistedForecastEvidence(
            status=EvidenceStatus.INCOMPLETE,
            manifest_json="{}",
            snapshot=None,
            snapshot_sha256=None,
            artifact=None,
            artifact_sha256=None,
            thresholds_json=None,
            reason="pre_capture_forecast",
        )

    def fetch_latest_forecast_at(
        self,
        station_id: StationId,
        model_id: ModelId,
        as_of: UtcDatetime,
    ) -> OperationalForecast | None:
        matches = [
            f
            for f in self._forecasts.values()
            if f.data_use is self._data_use
            and f.station_id == station_id
            and f.model_id == model_id
            and f.issued_at <= as_of
            and f.status is not ForecastStatus.SUPERSEDED
            and f.combination_strategy is None
        ]
        return max(
            matches, key=lambda f: (f.issued_at, f.version, str(f.id)), default=None
        )

    def fetch_latest_forecast(
        self,
        station_id: StationId,
        model_id: ModelId | None = None,
        parameter: str | None = None,
    ) -> OperationalForecast | None:
        matches = [
            f
            for f in self._forecasts.values()
            if f.data_use is self._data_use
            and f.station_id == station_id
            and f.status is not ForecastStatus.SUPERSEDED
            and (model_id is None or f.model_id == model_id)
            and (parameter is None or f.ensemble.parameter == parameter)
        ]
        return max(matches, key=lambda f: f.issued_at) if matches else None

    def fetch_forecasts_for_cycle(
        self,
        issued_at: UtcDatetime,
        station_id: StationId | None = None,
        parameter: str | None = None,
    ) -> list[OperationalForecast]:
        return [
            f
            for f in self._forecasts.values()
            if f.data_use is self._data_use
            and f.issued_at == issued_at
            and f.status is not ForecastStatus.SUPERSEDED
            and (station_id is None or f.station_id == station_id)
            and (parameter is None or f.ensemble.parameter == parameter)
        ]

    def transition_status(
        self,
        forecast_id: ForecastId,
        expected_version: int,
        new_status: ForecastStatus,
    ) -> int:
        f = self.fetch_forecast(forecast_id)
        if f is None:
            raise ConflictError(f"Forecast {forecast_id} not found")
        if f.version != expected_version:
            raise ConflictError(
                f"Version mismatch: expected {expected_version}, got {f.version}"
            )
        new_version = f.version + 1
        self._forecasts[forecast_id] = replace(
            f, status=new_status, version=new_version
        )
        return new_version

    def fetch_forecasts_in_range(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        model_id: ModelId | None = None,
        status: ForecastStatus | None = None,
        parameter: str | None = None,
    ) -> list[OperationalForecast]:
        return [
            f
            for f in self._forecasts.values()
            if f.data_use is self._data_use
            and f.station_id == station_id
            and start <= f.issued_at < end
            and (model_id is None or f.model_id == model_id)
            and (
                f.status == status
                if status is not None
                else f.status is not ForecastStatus.SUPERSEDED
            )
            and (parameter is None or f.ensemble.parameter == parameter)
        ]

    def fetch_forecast_summaries(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        *,
        model_id: ModelId | None = None,
        parameter: str | None = None,
        degraded_only: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ForecastSummaryRow], int]:
        matches = [
            ForecastSummaryRow(
                id=f.id,
                data_use=f.data_use,
                station_id=f.station_id,
                model_id=f.model_id,
                issued_at=f.issued_at,
                parameter=f.ensemble.parameter,
                representation=f.representation,
                status=f.status,
                qc_status=f.qc_status,
                nwp_cycle_source=f.nwp_cycle_source,
                created_at=f.created_at,
                input_quality=f.input_quality,
                input_quality_flags=f.input_quality_flags,
                qc_flags=f.qc_flags,
            )
            for f in self._forecasts.values()
            if f.data_use is self._data_use
            and f.station_id == station_id
            and start <= f.issued_at < end
            and (model_id is None or f.model_id == model_id)
            and (parameter is None or f.ensemble.parameter == parameter)
            and (
                not degraded_only
                or f.input_quality
                in (InputQualityLevel.PARTIAL, InputQualityLevel.DEGRADED)
            )
        ]
        matches.sort(key=lambda s: (s.issued_at, s.id), reverse=True)
        total = len(matches)
        return matches[offset : offset + limit], total

    def fetch_latest_uncombined_issued_at(
        self, cutoff: UtcDatetime
    ) -> UtcDatetime | None:
        matches = [
            f.issued_at
            for f in self._forecasts.values()
            if f.data_use is self._data_use
            and f.combination_strategy is None
            and f.issued_at <= cutoff
            and f.status is not ForecastStatus.SUPERSEDED
        ]
        return max(matches) if matches else None


class FakeHindcastStore:
    def __init__(self) -> None:
        self._hindcasts: dict[HindcastForecastId, HindcastForecast] = {}
        # Maps the 6-column natural key to the stored HindcastForecastId.
        self._natural_key_to_id: dict[
            tuple[StationId, ModelId, UtcDatetime, str, UUID, ForcingType],
            HindcastForecastId,
        ] = {}

    def store_hindcast(self, hindcast: HindcastForecast) -> HindcastForecastId:
        key = (
            hindcast.station_id,
            hindcast.model_id,
            hindcast.hindcast_step,
            hindcast.ensemble.parameter,
            hindcast.hindcast_run_id,
            hindcast.forcing_type,
        )
        existing_id = self._natural_key_to_id.get(key)
        if existing_id is not None:
            existing = self._hindcasts[existing_id]
            if (
                existing.ensemble.period_definition,
                existing.source_periods,
                existing.input_availability_policy,
                existing.input_purpose,
                existing.provisional_evidence,
            ) != (
                hindcast.ensemble.period_definition,
                hindcast.source_periods,
                hindcast.input_availability_policy,
                hindcast.input_purpose,
                hindcast.provisional_evidence,
            ):
                raise StoreError(
                    "hindcast run identity cannot change period "
                    "or availability contract"
                )
            # Conflict: full-replace under the existing id.
            # HindcastForecast is frozen — must use dataclasses.replace to
            # swap in the existing id so fetched objects carry the correct id.
            self._hindcasts[existing_id] = replace(hindcast, id=existing_id)
            return existing_id
        # Clean insert.
        self._hindcasts[hindcast.id] = hindcast
        self._natural_key_to_id[key] = hindcast.id
        return hindcast.id

    def fetch_hindcasts(
        self,
        station_id: StationId,
        model_id: ModelId,
        start: UtcDatetime,
        end: UtcDatetime,
        forcing_type: ForcingType | None = None,
        hindcast_run_id: UUID | None = None,
        parameter: str | None = None,
        input_purpose: EvaluationInputPurpose = EvaluationInputPurpose.ORDINARY,
        evidence_read: Literal["full", "summary"] = "full",  # noqa: ARG002
    ) -> list[HindcastForecast]:
        return [
            h
            for h in self._hindcasts.values()
            if h.station_id == station_id
            and h.model_id == model_id
            and h.input_purpose is input_purpose
            and start <= h.hindcast_step < end
            and (forcing_type is None or h.forcing_type == forcing_type)
            and (hindcast_run_id is None or h.hindcast_run_id == hindcast_run_id)
            and (parameter is None or h.ensemble.parameter == parameter)
        ]

    def fetch_hindcasts_by_station(
        self,
        station_id: StationId,
        parameter: str,
        period_start: UtcDatetime,
        period_end: UtcDatetime,
        hindcast_run_ids: dict[ModelId, UUID] | None = None,
    ) -> dict[ModelId, list[HindcastForecast]]:
        # Plan 235 fixer round (blocker): mirrors `PgHindcastStore` — an
        # explicitly EMPTY mapping names zero models and must match zero
        # rows, never fall back to "no filter" the way `None` does.
        if hindcast_run_ids is not None and not hindcast_run_ids:
            return {}
        result: dict[ModelId, list[HindcastForecast]] = {}
        for h in self._hindcasts.values():
            if (
                h.station_id == station_id
                and h.ensemble.parameter == parameter
                and h.input_purpose is EvaluationInputPurpose.ORDINARY
                and period_start <= h.hindcast_step < period_end
                and (
                    hindcast_run_ids is None
                    or h.hindcast_run_id == hindcast_run_ids.get(h.model_id)
                )
            ):
                result.setdefault(h.model_id, []).append(h)
        return result


class FakeWeatherForecastStore:
    def __init__(self) -> None:
        self._records: list[WeatherForecastRecord] = []

    def store_weather_forecasts(self, records: list[WeatherForecastRecord]) -> None:
        self._records.extend(records)

    def fetch_weather_forecasts(
        self,
        station_id: StationId,
        nwp_source: str,
        cycle_time: UtcDatetime,
        parameters: list[str] | None = None,
    ) -> list[WeatherForecastRecord]:
        return [
            r
            for r in self._records
            if r.station_id == station_id
            and r.nwp_source == nwp_source
            and r.cycle_time == cycle_time
            and (parameters is None or r.parameter in parameters)
        ]

    def fetch_lookback(
        self,
        station_id: StationId,
        nwp_source: str,
        start: UtcDatetime,
        end: UtcDatetime,
        parameters: list[str] | None = None,
        member_ids: frozenset[int | None] | None = None,
    ) -> list[WeatherForecastRecord]:
        return [
            r
            for r in self._records
            if r.station_id == station_id
            and r.nwp_source == nwp_source
            and start <= r.valid_time < end
            and (parameters is None or r.parameter in parameters)
            and (member_ids is None or r.member_id in member_ids)
        ]

    def fetch_received_cycles(
        self,
        nwp_source: str,
        start: UtcDatetime,
        end: UtcDatetime,
    ) -> list[UtcDatetime]:
        cycles = {
            r.cycle_time
            for r in self._records
            if r.nwp_source == nwp_source and start <= r.cycle_time < end
        }
        return sorted(cycles)

    def mark_gap(
        self,
        station_id: StationId,
        nwp_source: str,
        cycle_time: UtcDatetime,
        recoverable: bool,
    ) -> None:
        pass  # v0: no gap tracking

    def fetch_latest_cycle_time(self, nwp_source: str) -> UtcDatetime | None:
        cycles = [r.cycle_time for r in self._records if r.nwp_source == nwp_source]
        return max(cycles) if cycles else None

    def record_count(self) -> int:
        return len(self._records)


class FakeAlertStore:
    def __init__(self) -> None:
        self._alerts: dict[AlertId, Alert] = {}

    def upsert_alert(self, alert: Alert) -> AlertId:
        if alert.status != AlertStatus.RESOLVED:
            for existing in self._alerts.values():
                if (
                    existing.station_id == alert.station_id
                    and existing.alert_level == alert.alert_level
                    and existing.source == alert.source
                    and existing.status != AlertStatus.RESOLVED
                    and existing.id != alert.id
                ):
                    self._alerts[existing.id] = replace(alert, id=existing.id)
                    return existing.id
        self._alerts[alert.id] = alert
        return alert.id

    def fetch_alert(self, alert_id: AlertId) -> Alert | None:
        return self._alerts.get(alert_id)

    def fetch_active_alerts(
        self,
        station_id: StationId | None = None,
        source: AlertSource | None = None,
    ) -> list[Alert]:
        return [
            a
            for a in self._alerts.values()
            if a.status != AlertStatus.RESOLVED
            and (station_id is None or a.station_id == station_id)
            and (source is None or a.source == source)
        ]

    def fetch_alerts(
        self,
        *,
        station_id: StationId | None = None,
        source: AlertSource | None = None,
        status: AlertStatus | None = None,
        level: str | None = None,
        scope_station_ids: frozenset[StationId] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Alert], int]:
        matches = [
            a
            for a in self._alerts.values()
            if (station_id is None or a.station_id == station_id)
            and (source is None or a.source == source)
            and (status is None or a.status == status)
            and (level is None or a.alert_level == level)
            and (
                scope_station_ids is None
                or (a.station_id is not None and a.station_id in scope_station_ids)
            )
        ]
        matches.sort(key=lambda a: (a.triggered_at, a.id), reverse=True)
        total = len(matches)
        return matches[offset : offset + limit], total

    def resolve_alert(self, alert_id: AlertId) -> None:
        a = self._alerts[alert_id]
        self._alerts[alert_id] = replace(a, status=AlertStatus.RESOLVED)

    def acknowledge_alert(self, alert_id: AlertId, acknowledged_by: UUID) -> None:
        a = self._alerts[alert_id]
        self._alerts[alert_id] = replace(
            a, status=AlertStatus.ACKNOWLEDGED, acknowledged_by=acknowledged_by
        )

    def alerts(self) -> list[Alert]:
        return list(self._alerts.values())

    def fetch_alert_history(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        source: AlertSource | None = None,
    ) -> list[Alert]:
        return [
            a
            for a in self._alerts.values()
            if a.station_id == station_id
            and start <= a.triggered_at < end
            and (source is None or a.source == source)
        ]


class _FakeGeneration:
    __slots__ = (
        "id",
        "station_id",
        "model_id",
        "model_artifact_id",
        "parameter",
        "skill_source",
        "forcing_type",
        "computation_version",
        "published_at",
        "evaluation_contexts",
        "threshold_evaluation",
        "provisional_evaluation",
    )

    def __init__(
        self,
        *,
        id: UUID,  # noqa: A002
        station_id: StationId,
        model_id: ModelId,
        model_artifact_id: ArtifactId | None,
        parameter: str,
        skill_source: SkillSource,
        forcing_type: ForcingType | None,
        computation_version: int,
        published_at: UtcDatetime,
        evaluation_contexts: tuple[SkillEvaluationContext, ...] = (),
        threshold_evaluation: RatedThresholdEvaluation | None = None,
        provisional_evaluation: ProvisionalSkillEvidence | None = None,
    ) -> None:
        self.id = id
        self.station_id = station_id
        self.model_id = model_id
        self.model_artifact_id = model_artifact_id
        self.parameter = parameter
        self.skill_source = skill_source
        self.forcing_type = forcing_type
        self.computation_version = computation_version
        self.published_at = published_at
        self.evaluation_contexts = evaluation_contexts
        self.threshold_evaluation = threshold_evaluation
        self.provisional_evaluation = provisional_evaluation

    def scope_key(self, *, include_forcing_type: bool = True) -> tuple[object, ...]:
        """Fixer round (major): takes `include_forcing_type` so a DIAGRAM
        caller can drop forcing_type from BOTH sides of the comparison —
        `skill_diagrams` carries no `forcing_type` column at all (mirrors
        `store.skill_store.latest_generation_predicate`'s
        `scope_includes_forcing_type` guard). The previous fixed-shape key
        always included the generation's REAL forcing_type, which a
        diagram caller could only ever compare against a forced constant
        `None` on its own side — never equal, so a published REANALYSIS
        generation could never supersede a baseline diagram.
        """
        base = (
            self.station_id,
            self.model_id,
            self.model_artifact_id,
            self.parameter,
            self.skill_source,
        )
        return (*base, self.forcing_type) if include_forcing_type else base

    def covers(self, context: SkillEvaluationContext | None) -> bool:
        return (
            not self.evaluation_contexts
            if context is None
            else context in self.evaluation_contexts
        )

    def rank(self) -> tuple[object, ...]:
        return (self.computation_version, self.published_at, self.id)


class FakeSkillStore:
    """Plan 235 D2 — mirrors `store.skill_store.latest_generation_predicate`
    in Python: a row is current iff its generation is the highest-ranked
    (D2b#1: version, then published_at, then id) PUBLISHED generation for
    its (station, model, artifact, parameter, skill_source, forcing_type)
    scope AND no baseline row in that scope sits at a STRICTLY HIGHER
    computation_version (D2b#1 applies to baselines too — version is read
    first); or — for a baseline (`generation_id is None`) row — no OTHER
    baseline row at that scope outranks it by `computation_version` (T1:
    pre-235 data can legitimately hold baseline rows at more than one
    version) AND no generation at that scope sits at a computation_version
    >= this row's own (fixer round, blocker: a generation only ever
    displaces a baseline at the SAME or a HIGHER version, never a lower
    one — D2b#1 "version first").
    """

    def __init__(self) -> None:
        self._scores: list[SkillScore] = []
        self._diagrams: list[SkillDiagram] = []
        self._generations: list[_FakeGeneration] = []
        self._score_keys: set[tuple[object, ...]] = set()
        self._diagram_keys: set[tuple[object, ...]] = set()

    @staticmethod
    def _score_natural_key(s: SkillScore) -> tuple[object, ...]:
        """Mirrors `uq_skill_scores_natural_key(_generation)` in
        `db/metadata.py` — the columns `PgSkillStore.store_skill_scores`'s
        real `ON CONFLICT DO NOTHING` collides on."""
        return (
            s.station_id,
            s.model_id,
            s.model_artifact_id,
            s.parameter,
            s.skill_source,
            s.forcing_type,
            s.computation_version,
            s.lead_time_hours,
            s.season,
            s.flow_regime,
            s.metric,
            s.time_step_seconds,
            s.phase_offset_seconds,
            s.generation_id,
            s.evaluation_context,
        )

    @staticmethod
    def _diagram_natural_key(d: SkillDiagram) -> tuple[object, ...]:
        """Mirrors `uq_skill_diagrams_natural_key(_generation)`."""
        return (
            d.station_id,
            d.model_id,
            d.model_artifact_id,
            d.parameter,
            d.skill_source,
            d.computation_version,
            d.lead_time_hours,
            d.season,
            d.flow_regime,
            d.diagram_type,
            d.threshold_level,
            d.time_step_seconds,
            d.phase_offset_seconds,
            d.generation_id,
            d.evaluation_context,
        )

    def store_skill_scores(self, scores: list[SkillScore]) -> int:
        """Returns the count ACTUALLY inserted, mirroring
        `PgSkillStore.store_skill_scores` — a row whose natural key
        collides with one already stored is silently dropped, exactly like
        real `ON CONFLICT DO NOTHING` (Plan 235 fixer round, major)."""
        inserted = 0
        for s in scores:
            key = self._score_natural_key(s)
            if key in self._score_keys:
                continue
            self._score_keys.add(key)
            self._scores.append(s)
            inserted += 1
        return inserted

    def store_skill_diagrams(self, diagrams: list[SkillDiagram]) -> int:
        """See `store_skill_scores` — same accurate-rowcount contract."""
        inserted = 0
        for d in diagrams:
            key = self._diagram_natural_key(d)
            if key in self._diagram_keys:
                continue
            self._diagram_keys.add(key)
            self._diagrams.append(d)
            inserted += 1
        return inserted

    def publish_generation(
        self,
        *,
        generation_id: UUID,
        station_id: StationId,
        model_id: ModelId,
        model_artifact_id: ArtifactId | None,
        parameter: str,
        skill_source: SkillSource,
        forcing_type: ForcingType | None,
        computation_version: int,
        published_at: UtcDatetime,
        score_count: int,  # noqa: ARG002 — diagnostic only, matches PgSkillStore's signature
        diagram_count: int,  # noqa: ARG002
        evaluation_contexts: tuple[SkillEvaluationContext, ...] = (),
        threshold_evaluation: RatedThresholdEvaluation | None = None,
        provisional_evaluation: ProvisionalSkillEvidence | None = None,
    ) -> None:
        self._generations.append(
            _FakeGeneration(
                id=generation_id,
                station_id=station_id,
                model_id=model_id,
                model_artifact_id=model_artifact_id,
                parameter=parameter,
                skill_source=skill_source,
                forcing_type=forcing_type,
                computation_version=computation_version,
                published_at=published_at,
                evaluation_contexts=evaluation_contexts,
                threshold_evaluation=threshold_evaluation,
                provisional_evaluation=provisional_evaluation,
            )
        )

    def fetch_threshold_evaluation(
        self, generation_id: UUID
    ) -> RatedThresholdEvaluation | None:
        return next(
            (
                row.threshold_evaluation
                for row in self._generations
                if row.id == generation_id
            ),
            None,
        )

    def count_generation_rows(self, generation_id: UUID) -> tuple[int, int]:
        """See `store.skill_store.PgSkillStore.count_generation_rows` —
        the TOTAL count for `generation_id` regardless of which
        `store_skill_scores`/`store_skill_diagrams` call persisted it,
        which is what lets a retry-safe caller (`flows.compute_skills`)
        tell "already fully persisted from an earlier attempt" apart from
        a genuine gap.
        """
        score_count = sum(1 for s in self._scores if s.generation_id == generation_id)
        diagram_count = sum(
            1 for d in self._diagrams if d.generation_id == generation_id
        )
        return score_count, diagram_count

    def _scope_key(
        self,
        *,
        station_id: StationId,
        model_id: ModelId,
        model_artifact_id: ArtifactId | None,
        parameter: str,
        skill_source: SkillSource,
        forcing_type: ForcingType | None,
        include_forcing_type: bool = True,
    ) -> tuple[object, ...]:
        """Fixer round (blocker): `model_artifact_id` is part of scope
        identity — mirrors `store.skill_store.latest_generation_predicate`'s
        `_artifact_id_expr` — otherwise a generation minted for one
        artifact (e.g. a candidate under retraining evaluation) would rank
        against and could supersede the STILL-ACTIVE artifact's generation
        for the same model. `include_forcing_type=False` drops forcing_type
        from the key for diagram callers (see `_FakeGeneration.scope_key`).
        """
        base = (station_id, model_id, model_artifact_id, parameter, skill_source)
        return (*base, forcing_type) if include_forcing_type else base

    def _is_current(
        self,
        *,
        station_id: StationId,
        model_id: ModelId,
        model_artifact_id: ArtifactId | None,
        parameter: str,
        skill_source: SkillSource,
        forcing_type: ForcingType | None,
        generation_id: UUID | None,
        computation_version: int,
        peers: Sequence[SkillScore] | Sequence[SkillDiagram],
        peer_forcing_type: object,
        evaluation_context: SkillEvaluationContext | None = None,
        include_forcing_type: bool = True,
    ) -> bool:
        """`peers` is the SAME table this row came from (`self._scores` for
        a `SkillScore`, `self._diagrams` for a `SkillDiagram`) — mirrors the
        real predicate's self-join, which never mixes the two tables.
        `peer_forcing_type` is a callable extracting a peer's forcing_type
        (`SkillDiagram` has none, so diagram callers pass a constant
        `lambda _: None`).
        """
        scope = self._scope_key(
            station_id=station_id,
            model_id=model_id,
            model_artifact_id=model_artifact_id,
            parameter=parameter,
            skill_source=skill_source,
            forcing_type=forcing_type,
            include_forcing_type=include_forcing_type,
        )

        def _peer_scope(p: SkillScore | SkillDiagram) -> tuple[object, ...]:
            return self._scope_key(
                station_id=p.station_id,
                model_id=p.model_id,
                model_artifact_id=p.model_artifact_id,
                parameter=p.parameter,
                skill_source=p.skill_source,
                forcing_type=peer_forcing_type(p),
                include_forcing_type=include_forcing_type,
            )

        # Fixer round (blocker, D2b#1 "version first"): a baseline row at a
        # STRICTLY HIGHER computation_version than the scope's other rows
        # outranks any generation there, regardless of the generation's own
        # rank among generations — mirrors `latest_generation_predicate`'s
        # `baseline_outranks_generation`/`no_generation_at_or_above_version_
        # for_scope`.
        max_baseline_version = max(
            (
                p.computation_version
                for p in peers
                if p.generation_id is None
                and _peer_scope(p) == scope
                and p.evaluation_context == evaluation_context
            ),
            default=None,
        )
        if generation_id is not None:
            # Per-run-scope fixer round (major): look up `self_gen` among
            # ALL generations by id — never among `scoped_generations`
            # (filtered by THIS ROW's own, possibly forcing-LESS, scope) —
            # then rank it against OTHER generations sharing ITS OWN scope,
            # ALWAYS including forcing type (a `_FakeGeneration` always
            # carries a real one, regardless of whether the ROW TYPE being
            # evaluated tracks it). Filtering `scoped_generations` by the
            # row's forcing-less scope let two generations differing ONLY
            # by forcing type compete for the same diagram scope instead of
            # ranking independently — mirrors `store.skill_store.
            # latest_generation_predicate`'s identical per-run-scope fix.
            self_gen = next(
                (g for g in self._generations if g.id == generation_id), None
            )
            if self_gen is None or not self_gen.covers(evaluation_context):
                return False
            if (
                max_baseline_version is not None
                and max_baseline_version > self_gen.computation_version
            ):
                return False
            competing_generations = [
                g
                for g in self._generations
                if g.scope_key(include_forcing_type=True)
                == self_gen.scope_key(include_forcing_type=True)
                and g.covers(evaluation_context)
            ]
            return self_gen.rank() == max(g.rank() for g in competing_generations)

        scoped_generations = [
            g
            for g in self._generations
            if g.scope_key(include_forcing_type=include_forcing_type) == scope
            and g.covers(evaluation_context)
        ]
        # Baseline row: displaced by a generation at the SAME or a HIGHER
        # computation_version (never a lower one).
        if any(
            g.computation_version >= computation_version for g in scoped_generations
        ):
            return False
        return computation_version == max(
            (
                p.computation_version
                for p in peers
                if p.generation_id is None
                and _peer_scope(p) == scope
                and p.evaluation_context == evaluation_context
            ),
            default=computation_version,
        )

    def fetch_latest_scores(
        self,
        station_id: StationId,
        model_id: ModelId,
        skill_source: SkillSource | None = None,
        parameter: str | None = None,
        *,
        artifact_id: ArtifactId | None = None,
        breakdown: SkillBreakdown = SkillBreakdown.ALL,
        evaluation_key: str | None = None,
    ) -> list[SkillScore]:
        matches = [
            s
            for s in self._scores
            if s.station_id == station_id
            and s.model_id == model_id
            and (skill_source is None or s.skill_source == skill_source)
            and (parameter is None or s.parameter == parameter)
            and (artifact_id is None or s.model_artifact_id == artifact_id)
            and breakdown.includes(s.season, s.flow_regime)
            and (
                s.evaluation_context.evaluation.key
                if s.evaluation_context is not None
                and s.evaluation_context.evaluation is not None
                else None
            )
            == evaluation_key
        ]
        return [
            s
            for s in matches
            if self._is_current(
                station_id=s.station_id,
                model_id=s.model_id,
                model_artifact_id=s.model_artifact_id,
                parameter=s.parameter,
                skill_source=s.skill_source,
                forcing_type=s.forcing_type,
                generation_id=s.generation_id,
                evaluation_context=s.evaluation_context,
                computation_version=s.computation_version,
                peers=self._scores,
                peer_forcing_type=lambda p: p.forcing_type,
            )
        ]

    def fetch_latest_diagrams(
        self,
        station_id: StationId,
        model_id: ModelId,
        diagram_type: Literal["reliability", "roc", "rank_histogram"] | None = None,
        parameter: str | None = None,
    ) -> list[SkillDiagram]:
        matches = [
            d
            for d in self._diagrams
            if d.station_id == station_id
            and d.model_id == model_id
            and (diagram_type is None or d.diagram_type == diagram_type)
            and (parameter is None or d.parameter == parameter)
        ]
        return [
            d
            for d in matches
            if self._is_current(
                station_id=d.station_id,
                model_id=d.model_id,
                model_artifact_id=d.model_artifact_id,
                parameter=d.parameter,
                skill_source=d.skill_source,
                forcing_type=None,
                generation_id=d.generation_id,
                evaluation_context=d.evaluation_context,
                computation_version=d.computation_version,
                peers=self._diagrams,
                peer_forcing_type=lambda _p: None,
                include_forcing_type=False,
            )
        ]

    def fetch_scores_by_regime(
        self,
        station_id: StationId,
        model_id: ModelId,
        flow_regime: FlowRegime,
        parameter: str | None = None,
    ) -> list[SkillScore]:
        matches = [
            s
            for s in self._scores
            if s.station_id == station_id
            and s.model_id == model_id
            and s.flow_regime == flow_regime
            and (parameter is None or s.parameter == parameter)
        ]
        return [
            s
            for s in matches
            if self._is_current(
                station_id=s.station_id,
                model_id=s.model_id,
                model_artifact_id=s.model_artifact_id,
                parameter=s.parameter,
                skill_source=s.skill_source,
                forcing_type=s.forcing_type,
                generation_id=s.generation_id,
                evaluation_context=s.evaluation_context,
                computation_version=s.computation_version,
                peers=self._scores,
                peer_forcing_type=lambda p: p.forcing_type,
            )
        ]

    def fetch_skill_scores(
        self,
        model_id: ModelId,
        model_artifact_id: ArtifactId,
        parameter: str | None = None,
    ) -> tuple[SkillScore, ...]:
        matches = [
            s
            for s in self._scores
            if s.model_id == model_id
            and s.model_artifact_id == model_artifact_id
            and (parameter is None or s.parameter == parameter)
        ]
        return tuple(
            s
            for s in matches
            if self._is_current(
                station_id=s.station_id,
                model_id=s.model_id,
                model_artifact_id=s.model_artifact_id,
                parameter=s.parameter,
                skill_source=s.skill_source,
                forcing_type=s.forcing_type,
                generation_id=s.generation_id,
                evaluation_context=s.evaluation_context,
                computation_version=s.computation_version,
                peers=self._scores,
                peer_forcing_type=lambda p: p.forcing_type,
            )
        )

    def mark_stale(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        parameter: str | None = None,
    ) -> int:
        count = 0
        new_scores = []
        for s in self._scores:
            overlaps = s.eval_period_start < end and s.eval_period_end > start
            is_current = s.freshness == SkillFreshness.CURRENT
            param_match = parameter is None or s.parameter == parameter
            if s.station_id == station_id and is_current and overlaps and param_match:
                new_scores.append(replace(s, freshness=SkillFreshness.STALE))
                count += 1
            else:
                new_scores.append(s)
        self._scores = new_scores
        return count


class FakeModelArtifactStore:
    def __init__(self, group_store: FakeStationGroupStore | None = None) -> None:
        self._records: dict[ArtifactId, ModelArtifactRecord] = {}
        self._bytes: dict[ArtifactId, bytes] = {}
        self._group_store = group_store

    def store_artifact(
        self,
        model_id: ModelId,
        artifact_bytes: bytes,
        training_period_start: UtcDatetime | None,
        training_period_end: UtcDatetime | None,
        trained_at: UtcDatetime | None,
        *,
        training_provenance: TrainingProvenance = TrainingProvenance.KNOWN,
        serving_config_sha256: str | None = None,
        station_id: StationId | None = None,
        group_id: StationGroupId | None = None,
        status: ModelArtifactStatus = ModelArtifactStatus.TRAINING,
    ) -> StoredArtifact:
        aid = ArtifactId(uuid4())
        sha256 = hashlib.sha256(artifact_bytes).hexdigest()
        artifact_path = f"artifacts/{aid}.bin"
        record = ModelArtifactRecord(
            id=aid,
            model_id=model_id,
            station_id=station_id,
            group_id=group_id,
            status=status,
            artifact_path=artifact_path,
            sha256_hash=sha256,
            training_period_start=training_period_start,
            training_period_end=training_period_end,
            trained_at=trained_at,
            promoted_at=None,
            promoted_by=None,
            superseded_at=None,
            created_at=trained_at or ensure_utc(datetime(2000, 1, 1, tzinfo=UTC)),
            training_provenance=training_provenance,
            serving_config_sha256=serving_config_sha256,
        )
        self._records[aid] = record
        self._bytes[aid] = artifact_bytes
        return StoredArtifact(
            artifact_id=aid, sha256_hash=sha256, artifact_path=artifact_path
        )

    def fetch_artifact(
        self, artifact_id: ArtifactId
    ) -> tuple[ArtifactId, bytes] | None:
        if artifact_id not in self._bytes:
            return None
        stored = self._bytes[artifact_id]
        rec = self._records[artifact_id]
        actual = hashlib.sha256(stored).hexdigest()
        if actual != rec.sha256_hash:
            raise ArtifactIntegrityError(
                f"SHA-256 mismatch for artifact {artifact_id}: "
                f"expected {rec.sha256_hash}, got {actual}"
            )
        return artifact_id, stored

    def fetch_active_artifact(
        self,
        model_id: ModelId,
        *,
        station_id: StationId | None = None,
        group_id: StationGroupId | None = None,
    ) -> tuple[ArtifactId, bytes] | None:
        for aid, rec in self._records.items():
            if rec.model_id == model_id and rec.status == ModelArtifactStatus.ACTIVE:
                if station_id is not None and rec.station_id == station_id:
                    return self.fetch_artifact(aid)
                if group_id is not None and rec.group_id == group_id:
                    return self.fetch_artifact(aid)
        return None

    def fetch_active_artifact_for_station(
        self,
        station_id: StationId,
        model_id: ModelId,
    ) -> tuple[ArtifactId, bytes] | None:
        result = self.fetch_active_artifact(model_id, station_id=station_id)
        if result is not None:
            return result
        if self._group_store is not None:
            for group in self._group_store.fetch_groups_for_station(station_id):
                result = self.fetch_active_artifact(model_id, group_id=group.id)
                if result is not None:
                    return result
        return None

    def fetch_active_artifact_id_for_station(
        self,
        station_id: StationId,
        model_id: ModelId,
    ) -> ArtifactId | None:
        # Plan 402 T2: shares `fetch_active_artifact_for_station`'s
        # resolution, minus the bytes.
        found = self.fetch_active_artifact_for_station(station_id, model_id)
        return found[0] if found is not None else None

    def fetch_artifact_record(
        self, artifact_id: ArtifactId
    ) -> ModelArtifactRecord | None:
        return self._records.get(artifact_id)

    def fetch_artifacts_by_status(
        self,
        model_id: ModelId,
        status: ModelArtifactStatus,
        *,
        station_id: StationId | None = None,
        group_id: StationGroupId | None = None,
    ) -> list[ArtifactId]:
        return [
            aid
            for aid, rec in self._records.items()
            if rec.model_id == model_id
            and rec.status == status
            and (station_id is None or rec.station_id == station_id)
            and (group_id is None or rec.group_id == group_id)
        ]

    def transition_artifact_status(
        self,
        artifact_id: ArtifactId,
        new_status: ModelArtifactStatus,
        promoted_by: UUID | None = None,
    ) -> None:
        rec = self._records[artifact_id]
        now = rec.created_at  # deterministic clock proxy in fakes
        if new_status == ModelArtifactStatus.ACTIVE:
            self._records[artifact_id] = replace(
                rec, status=new_status, promoted_at=now, promoted_by=promoted_by
            )
        elif new_status == ModelArtifactStatus.SUPERSEDED:
            self._records[artifact_id] = replace(
                rec, status=new_status, superseded_at=now
            )
        else:
            self._records[artifact_id] = replace(rec, status=new_status)


class FakeArtifactLineageWriter:
    """Plan 120 Task 2D — records `(artifact_id, trained_station_ids)` calls
    for flow-level assertions, in place of `PgArtifactLineageWriter`."""

    def __init__(self) -> None:
        self.calls: list[tuple[ArtifactId, tuple[StationId, ...]]] = []

    def record(self, artifact_id: ArtifactId, trained_station_ids: object) -> None:
        self.calls.append((artifact_id, tuple(trained_station_ids)))  # type: ignore[arg-type]


class FakeModelStore:
    def __init__(self) -> None:
        self._models: dict[ModelId, ModelRecord] = {}

    def register_model(self, record: ModelRecord) -> None:
        self._models[record.id] = record

    def fetch_model(self, model_id: ModelId) -> ModelRecord | None:
        return self._models.get(model_id)

    def fetch_all_models(self) -> list[ModelRecord]:
        return list(self._models.values())

    def fetch_models_by_ids(self, model_ids: Collection[ModelId]) -> list[ModelRecord]:
        return [
            self._models[mid] for mid in sorted(set(model_ids)) if mid in self._models
        ]


class FakeModelStateStore:
    def __init__(self) -> None:
        self._states: dict[tuple[StationId, ModelId], tuple[UtcDatetime, bytes]] = {}

    def store_state(
        self,
        station_id: StationId,
        model_id: ModelId,
        issue_time: UtcDatetime,
        state_bytes: bytes,
    ) -> None:
        self._states[(station_id, model_id)] = (issue_time, state_bytes)

    def fetch_latest_state(
        self,
        station_id: StationId,
        model_id: ModelId,
    ) -> tuple[UtcDatetime, bytes] | None:
        return self._states.get((station_id, model_id))


class FakeTenantStore:
    def __init__(self) -> None:
        # Seed the default tenant so fakes match production out of the box
        # (migration 0041 seeds the same row) — most tests never need a
        # second tenant.
        self._tenants: dict[TenantId, Tenant] = {
            DEFAULT_TENANT_ID: Tenant(
                id=DEFAULT_TENANT_ID,
                code=DEFAULT_TENANT_CODE,
                name="SAPPHIRE (Swiss v0)",
                created_at=ensure_utc(datetime(2025, 1, 1, tzinfo=UTC)),
            )
        }

    def fetch_tenant(self, tenant_id: TenantId) -> Tenant | None:
        return self._tenants.get(tenant_id)

    def fetch_tenant_by_code(self, code: str) -> Tenant | None:
        return next((t for t in self._tenants.values() if t.code == code), None)

    def lock_tenant(self, tenant_id: TenantId) -> Tenant:
        tenant = self.fetch_tenant(tenant_id)
        if tenant is None:
            raise ValueError(f"tenant {tenant_id} is missing")
        return tenant

    def fetch_all_tenants(self) -> list[Tenant]:
        return list(self._tenants.values())

    def store_tenant(self, tenant: Tenant) -> TenantId:
        self._tenants[tenant.id] = tenant
        return tenant.id

    def ensure_tenant(self, *, tenant_id: TenantId, code: str, name: str) -> Tenant:
        existing = self.fetch_tenant_by_code(code)
        if existing is None:
            existing = Tenant(
                id=tenant_id,
                code=code,
                name=name,
                created_at=ensure_utc(datetime(2026, 1, 1, tzinfo=UTC)),
            )
            self._tenants[tenant_id] = existing
        if existing.name != name:
            raise ConfigurationError(
                f"tenant {code!r} already exists with name {existing.name!r}; "
                f"declared name is {name!r}"
            )
        return existing


class FakeStationStore:
    def __init__(self) -> None:
        self._stations: dict[StationId, StationConfig] = {}
        self._thresholds: list[StationThreshold] = []
        self._assignments: list[ModelAssignment] = []
        self._weather_sources: list[StationWeatherSource] = []

    def fetch_station(self, station_id: StationId) -> StationConfig | None:
        return self._stations.get(station_id)

    def fetch_station_by_code(self, code: str, network: str) -> StationConfig | None:
        return next(
            (
                s
                for s in self._stations.values()
                if s.code == code and s.network == network
            ),
            None,
        )

    def fetch_all_stations(
        self, kind: StationKind | None = None
    ) -> list[StationConfig]:
        return [
            s for s in self._stations.values() if kind is None or s.station_kind == kind
        ]

    def fetch_stations_by_ownership(
        self,
        ownership: StationOwnership,
        kind: StationKind | None = None,
    ) -> list[StationConfig]:
        return [
            s
            for s in self._stations.values()
            if s.ownership == ownership and (kind is None or s.station_kind == kind)
        ]

    def store_station(self, station: StationConfig) -> StationId:
        self._stations[station.id] = station
        return station.id

    def update_station(self, station: StationConfig) -> None:
        if station.id in self._stations:
            self._stations[station.id] = station

    def fetch_thresholds(self, station_id: StationId) -> list[StationThreshold]:
        return [t for t in self._thresholds if t.station_id == station_id]

    def import_thresholds(
        self, thresholds: list[StationThreshold]
    ) -> ThresholdImportStatus:
        existing = self.fetch_thresholds(thresholds[0].station_id) if thresholds else []
        status = classify_threshold_import(thresholds, existing)
        if status is ThresholdImportStatus.PREVIEW:
            self.store_thresholds(thresholds)
            return ThresholdImportStatus.IMPORTED
        return status

    def store_thresholds(self, thresholds: list[StationThreshold]) -> None:
        for t in thresholds:
            self._thresholds = [
                x
                for x in self._thresholds
                if not (
                    x.station_id == t.station_id
                    and x.danger_level == t.danger_level
                    and x.parameter == t.parameter
                )
            ]
            self._thresholds.append(t)

    def fetch_model_assignments(self, station_id: StationId) -> list[ModelAssignment]:
        return [a for a in self._assignments if a.station_id == station_id]

    def store_model_assignment(self, assignment: ModelAssignment) -> None:
        self._assignments = [
            a
            for a in self._assignments
            if not (
                a.station_id == assignment.station_id
                and a.model_id == assignment.model_id
            )
        ]
        self._assignments.append(assignment)

    def fetch_weather_sources(
        self, station_id: StationId
    ) -> list[StationWeatherSource]:
        return [s for s in self._weather_sources if s.station_id == station_id]

    def store_weather_source(self, source: StationWeatherSource) -> None:
        existing = next(
            (
                s
                for s in self._weather_sources
                if s.station_id == source.station_id
                and s.nwp_source == source.nwp_source
            ),
            None,
        )
        if existing is not None and existing.role != source.role:
            raise ConfigurationError(
                f"weather source {source.nwp_source!r} for station "
                f"{source.station_id} already has role {existing.role.value!r}; "
                f"refusing to silently overwrite it with {source.role.value!r} "
                "(one nwp_source serves exactly one role per station)"
            )
        self._weather_sources = [
            s
            for s in self._weather_sources
            if not (
                s.station_id == source.station_id and s.nwp_source == source.nwp_source
            )
        ]
        self._weather_sources.append(source)

    def fetch_forecast_binding(self, station_id: StationId) -> StationWeatherSource:
        matches = [
            s
            for s in self.fetch_weather_sources(station_id)
            if s.role == WeatherSourceRole.FORECAST
        ]
        if len(matches) != 1:
            found = [m.nwp_source for m in matches]
            raise ConfigurationError(
                f"station {station_id} has {len(matches)} FORECAST weather-source "
                f"binding(s), expected exactly 1: {found!r}"
            )
        return matches[0]

    def fetch_operational_binding(self, station_id: StationId) -> StationWeatherSource:
        matches = [
            source
            for source in self.fetch_weather_sources(station_id)
            if source.role is WeatherSourceRole.OPERATIONAL
        ]
        if len(matches) != 1:
            raise ConfigurationError(
                f"station {station_id} has {len(matches)} OPERATIONAL bindings, "
                "expected exactly 1"
            )
        return matches[0]

    def fetch_reanalysis_bindings(
        self, station_id: StationId
    ) -> list[StationWeatherSource]:
        return [
            s
            for s in self.fetch_weather_sources(station_id)
            if s.role == WeatherSourceRole.REANALYSIS
        ]

    def stations(self) -> dict[StationId, StationConfig]:
        return dict(self._stations)

    def update_station_status(
        self, station_id: StationId, new_status: StationStatus
    ) -> None:
        station = self._stations.get(station_id)
        if station is not None:
            self._stations[station_id] = replace(station, station_status=new_status)

    def update_station_ingest_paused(
        self, station_id: StationId, ingest_paused: bool
    ) -> None:
        station = self._stations.get(station_id)
        if station is not None:
            self._stations[station_id] = replace(station, ingest_paused=ingest_paused)

    def assign_basin(self, station_id: StationId, basin_id: BasinId) -> None:
        station = self._stations.get(station_id)
        if station is not None:
            self._stations[station_id] = replace(station, basin_id=basin_id)


class FakeStationGroupStore:
    def __init__(self) -> None:
        self._groups: dict[StationGroupId, StationGroup] = {}
        self._group_model_assignments: dict[
            tuple[StationGroupId, ModelId], GroupModelAssignment
        ] = {}

    def seed_group_model_assignment(
        self,
        group_id: StationGroupId,
        model_id: ModelId,
        assignment: GroupModelAssignment,
    ) -> None:
        self._group_model_assignments[(group_id, model_id)] = assignment

    def store_group(self, group: StationGroup) -> None:
        self._groups[group.id] = group

    def fetch_group(self, group_id: StationGroupId) -> StationGroup | None:
        return self._groups.get(group_id)

    def fetch_group_by_name(
        self, tenant_id: TenantId, name: str
    ) -> StationGroup | None:
        return next(
            (
                g
                for g in self._groups.values()
                if g.tenant_id == tenant_id and g.name == name
            ),
            None,
        )

    def fetch_groups_for_station(self, station_id: StationId) -> list[StationGroup]:
        return [g for g in self._groups.values() if station_id in g.station_ids]

    def fetch_groups_for_model(self, model_id: ModelId) -> list[StationGroup]:
        assigned_group_ids = {
            group_id
            for (group_id, mid), assignment in self._group_model_assignments.items()
            if mid == model_id and assignment.status == ModelAssignmentStatus.ACTIVE
        }
        return [g for g in self._groups.values() if g.id in assigned_group_ids]

    def add_station_to_group(
        self, group_id: StationGroupId, station_id: StationId
    ) -> None:
        g = self._groups[group_id]
        self._groups[group_id] = replace(g, station_ids=g.station_ids | {station_id})

    def remove_station_from_group(
        self, group_id: StationGroupId, station_id: StationId
    ) -> None:
        g = self._groups[group_id]
        self._groups[group_id] = replace(g, station_ids=g.station_ids - {station_id})

    def store_group_model_assignment(self, assignment: GroupModelAssignment) -> None:
        key = (assignment.group_id, assignment.model_id)
        self._group_model_assignments[key] = assignment

    def fetch_group_model_assignments(
        self,
        group_id: StationGroupId,
    ) -> tuple[GroupModelAssignment, ...]:
        return tuple(
            a
            for (gid, _), a in self._group_model_assignments.items()
            if gid == group_id
        )


class FakeAuditLogStore:
    """Plan 147 Slice B: append-only — no update/delete method exists here
    either, matching `AuditLogStore`/`PgAuditLogStore`."""

    def __init__(self) -> None:
        self._entries: list[AuditEntry] = []

    def append_entry(self, entry: AuditEntry) -> None:
        self._entries.append(entry)

    @property
    def entries(self) -> list[AuditEntry]:
        return list(self._entries)


class FakeArtifactProvenanceStore:
    """Plan 157 T3: mirrors `PgArtifactProvenanceStore`'s `.record(...)`
    shape — the object `import_external_artifact` calls in test/replay
    wiring (no real `AuditedWriter`)."""

    def __init__(self) -> None:
        self._records: dict[ArtifactId, ModelArtifactProvenance] = {}

    def record(self, provenance: ModelArtifactProvenance) -> None:
        self._records[provenance.artifact_id] = provenance

    def fetch(self, artifact_id: ArtifactId) -> ModelArtifactProvenance | None:
        return self._records.get(artifact_id)


class FakePipelineHealthStore:
    def __init__(self) -> None:
        self._records: list[PipelineHealthRecord] = []

    def append_health_record(self, record: PipelineHealthRecord) -> None:
        self._records.append(record)

    def fetch_recent(
        self,
        check_type: PipelineCheckType | None = None,
        limit: int = 100,
    ) -> list[PipelineHealthRecord]:
        """Plan 222 fixer round — mirrors `PgPipelineHealthStore.fetch_recent`'s
        `ORDER BY checked_at DESC, id DESC` (newest first, last append wins ties). The
        old `matches[-limit:]` silently relied on tests appending records in
        chronological order; any caller reading `records[0]` expecting "the
        newest record" would false-pass against the fake even with a wrong
        "oldest" or "first-appended" implementation.
        (`fetch_latest_publication_cycle_time()` no longer reads this store
        at all as of the same fixer round — its T7 marker moved to
        `ForecastStore.fetch_latest_uncombined_issued_at()` — but other
        `FORECAST_FRESHNESS` consumers still rely on this ordering.)"""
        matches = [
            r
            for r in reversed(self._records)
            if check_type is None or r.check_type == check_type
        ]
        matches.sort(key=lambda r: r.checked_at, reverse=True)
        return matches[:limit]


class FakeRatingCurveStore:
    def __init__(self) -> None:
        self._curves: dict[RatingCurveId, RatingCurve] = {}

    def store_rating_curve(self, curve: RatingCurve) -> RatingCurveId:
        self._curves[curve.id] = curve
        return curve.id

    def fetch_all_curves_for_station(self, station_id: StationId) -> list[RatingCurve]:
        return sorted(
            (
                curve
                for curve in self._curves.values()
                if curve.station_id == station_id
            ),
            key=lambda curve: (curve.valid_from, curve.version),
        )

    def fetch_delivery_curves(
        self, delivery_id: str, station_ids: list[StationId]
    ) -> list[RatingCurve]:
        wanted = set(station_ids)
        return sorted(
            (
                curve
                for curve in self._curves.values()
                if curve.delivery_id == delivery_id and curve.station_id in wanted
            ),
            key=lambda curve: (str(curve.station_id), curve.valid_from, curve.version),
        )

    def delete_delivery_curves(
        self, delivery_id: str, station_ids: list[StationId]
    ) -> int:
        curves = self.fetch_delivery_curves(delivery_id, station_ids)
        for curve in curves:
            del self._curves[curve.id]
        return len(curves)

    def fetch_active_curve(self, station_id: StationId) -> RatingCurve | None:
        return next(
            (
                c
                for c in self._curves.values()
                if c.station_id == station_id and c.valid_to is None
            ),
            None,
        )

    def fetch_curve_at(
        self, station_id: StationId, at: UtcDatetime
    ) -> RatingCurve | None:
        matches = (
            curve
            for curve in self._curves.values()
            if curve.station_id == station_id
            and curve.valid_from <= at
            and (curve.valid_to is None or at < curve.valid_to)
        )
        return max(
            matches, key=lambda curve: (curve.valid_from, curve.version), default=None
        )

    def supersede_curve(self, curve_id: RatingCurveId, valid_to: UtcDatetime) -> None:
        c = self._curves[curve_id]
        self._curves[curve_id] = replace(c, valid_to=valid_to)

    def fetch_curves_in_range(
        self, station_id: StationId, start: UtcDatetime, end: UtcDatetime
    ) -> list[RatingCurve]:
        return [
            c
            for c in self._curves.values()
            if c.station_id == station_id
            # Half-open overlap [valid_from, valid_to) vs [start, end).
            and c.valid_from < end
            and (c.valid_to is None or c.valid_to > start)
        ]

    def fetch_active_curves_batch(
        self, station_ids: list[StationId]
    ) -> dict[StationId, RatingCurve]:
        wanted = set(station_ids)
        return {
            c.station_id: c
            for c in self._curves.values()
            if c.station_id in wanted and c.valid_to is None
        }

    def fetch_active_curves_batch_at(
        self, station_ids: list[StationId], at: UtcDatetime
    ) -> dict[StationId, RatingCurve]:
        wanted = set(station_ids)
        out: dict[StationId, RatingCurve] = {}
        for c in sorted(self._curves.values(), key=lambda c: c.valid_from):
            if (
                c.station_id in wanted
                and c.valid_from <= at
                and (c.valid_to is None or at < c.valid_to)
            ):
                out[c.station_id] = c  # last-wins: latest valid_from
        return out


class FakeObservationVersionStore:
    def __init__(self) -> None:
        # keyed by (observation_id, rating_curve_id) for idempotence
        self._archived: dict[
            tuple[ObservationId, RatingCurveId], ArchivedObservationValue
        ] = {}

    def archive_observation_values(
        self,
        observations: Sequence[Observation],
        superseded_by_curve_id: RatingCurveId,
    ) -> int:
        inserted = 0
        for obs in observations:
            if (
                obs.source != ObservationSource.RATING_CURVE_DERIVED
                or obs.rating_curve_id is None
            ):
                raise ValueError(
                    "archive_observation_values accepts only rating-curve-derived "
                    "observations with a rating_curve_id; got "
                    f"source={obs.source.value}, rating_curve_id={obs.rating_curve_id}"
                )
            key = (obs.id, obs.rating_curve_id)
            if key in self._archived:  # idempotent
                continue
            self._archived[key] = ArchivedObservationValue(
                id=ObservationVersionId(uuid4()),
                observation_id=obs.id,
                station_id=obs.station_id,
                timestamp=obs.timestamp,
                parameter=obs.parameter,
                value=obs.value,
                rating_curve_id=obs.rating_curve_id,
                superseded_at=obs.timestamp,  # fake: deterministic stand-in
                superseded_by_curve_id=superseded_by_curve_id,
            )
            inserted += 1
        return inserted

    def fetch_archived_values(
        self,
        station_id: StationId,
        parameter: str,
        start: UtcDatetime,
        end: UtcDatetime,
        rating_curve_id: RatingCurveId | None = None,
    ) -> Sequence[ArchivedObservationValue]:
        return sorted(
            (
                a
                for a in self._archived.values()
                if a.station_id == station_id
                and a.parameter == parameter
                and start <= a.timestamp < end  # half-open
                and (rating_curve_id is None or a.rating_curve_id == rating_curve_id)
            ),
            key=lambda a: a.timestamp,
        )


class FakeFormulaStore:
    def __init__(self) -> None:
        self._rows: list[ComponentWeight] = []

    def store_formula(self, rows: Sequence[ComponentWeight]) -> None:
        self._rows.extend(rows)

    def close_formula(
        self,
        calculated_station_id: StationId,
        parameter: str,
        effective_to: UtcDatetime,
    ) -> int:
        closed = 0
        for i, r in enumerate(self._rows):
            if (
                r.calculated_station_id == calculated_station_id
                and r.parameter == parameter
                and r.effective_to is None
            ):
                self._rows[i] = replace(r, effective_to=effective_to)
                closed += 1
        return closed

    def fetch_current_formula(
        self, calculated_station_id: StationId, parameter: str
    ) -> Sequence[ComponentWeight]:
        return sorted(
            (
                r
                for r in self._rows
                if r.calculated_station_id == calculated_station_id
                and r.parameter == parameter
                and r.effective_to is None
            ),
            key=lambda r: r.component_station_id,
        )

    def fetch_formula_at(
        self, calculated_station_id: StationId, parameter: str, at: UtcDatetime
    ) -> Sequence[ComponentWeight]:
        # Per component, the greatest effective_from <= at whose validity covers `at`.
        candidates = [
            r
            for r in self._rows
            if r.calculated_station_id == calculated_station_id
            and r.parameter == parameter
            and r.effective_from <= at
            and (r.effective_to is None or r.effective_to > at)
        ]
        winners: dict[StationId, ComponentWeight] = {}
        # Stable tie-breaker matching Pg: effective_from, then created_at, then id.
        # Last in ascending order wins → the greatest (effective_from, created_at, id).
        for r in sorted(
            candidates, key=lambda r: (r.effective_from, r.created_at, r.id)
        ):
            winners[r.component_station_id] = r
        return sorted(winners.values(), key=lambda r: r.component_station_id)

    def fetch_formulas_for_stations(
        self, station_ids: list[StationId]
    ) -> dict[tuple[StationId, str], list[ComponentWeight]]:
        wanted = set(station_ids)
        grouped: dict[tuple[StationId, str], list[ComponentWeight]] = {}
        for r in self._rows:
            if r.calculated_station_id in wanted and r.effective_to is None:
                grouped.setdefault((r.calculated_station_id, r.parameter), []).append(r)
        for rows in grouped.values():
            rows.sort(key=lambda r: r.component_station_id)
        return grouped


class FakeFlowRegimeConfigStore:
    def __init__(self) -> None:
        self._configs: dict[StationId, list[FlowRegimeConfig]] = {}

    def store_config(self, config: FlowRegimeConfig) -> None:
        self._configs.setdefault(config.station_id, []).append(config)

    def fetch_latest(
        self, station_id: StationId, parameter: str
    ) -> FlowRegimeConfig | None:
        configs = [
            c for c in self._configs.get(station_id, []) if c.parameter == parameter
        ]
        return max(configs, key=lambda c: c.version) if configs else None


class FakeForecastAdjustmentStore:
    def __init__(self) -> None:
        self._adjustments: list[ForecastAdjustment] = []

    def store_adjustment(self, adjustment: ForecastAdjustment) -> ForecastAdjustmentId:
        self._adjustments.append(adjustment)
        return adjustment.id

    def fetch_adjustments(self, forecast_id: ForecastId) -> list[ForecastAdjustment]:
        return sorted(
            [a for a in self._adjustments if a.forecast_id == forecast_id],
            key=lambda a: a.adjusted_at,
        )


class FakeBasinStore:
    def __init__(self) -> None:
        self._basins: dict[BasinId, Basin] = {}

    def fetch_basin(self, basin_id: BasinId) -> Basin | None:
        return self._basins.get(basin_id)

    def fetch_basin_by_code(self, code: str, network: str) -> Basin | None:
        return next(
            (
                b
                for b in self._basins.values()
                if b.code == code and b.network == network
            ),
            None,
        )

    def fetch_all_basins(self) -> list[Basin]:
        return list(self._basins.values())

    def store_basin(
        self,
        basin: Basin,
        *,
        package_id: PackageId | None = None,
        gateway_mapping: list[dict[str, object]] | None = None,
    ) -> BasinId:
        del gateway_mapping  # not modeled in-memory (no §5a fake table here)
        # Mirror PgBasinStore.store_basin's effective-value + mismatch logic so
        # the fake and the real store agree (parse, don't validate).
        if (
            package_id is not None
            and basin.package_id is not None
            and package_id != basin.package_id
        ):
            raise ValueError(
                "conflicting package_id: kwarg "
                f"{package_id!r} != basin.package_id {basin.package_id!r}"
            )
        effective_package_id = (
            package_id if package_id is not None else basin.package_id
        )
        if effective_package_id != basin.package_id:
            basin = replace(basin, package_id=effective_package_id)
        self._basins[basin.id] = basin
        return basin.id


class FakeParameterStore:
    def __init__(self) -> None:
        self._params: dict[str, ParameterDefinition] = {}

    def fetch_all(self) -> list[ParameterDefinition]:
        return list(self._params.values())

    def fetch_by_name(self, name: str) -> ParameterDefinition | None:
        return self._params.get(name)

    def seed(self, params: list[ParameterDefinition]) -> None:
        for p in params:
            self._params[p.name] = p


class FakeForeignForecastStore:
    def __init__(self) -> None:
        self._forecasts: dict[ForeignForecastId, ForeignForecast] = {}

    def store_foreign_forecast(self, forecast: ForeignForecast) -> ForeignForecastId:
        self._forecasts[forecast.id] = forecast
        return forecast.id

    def fetch_foreign_forecast(
        self, forecast_id: ForeignForecastId
    ) -> ForeignForecast | None:
        return self._forecasts.get(forecast_id)

    def fetch_latest_foreign_forecast(
        self, station_id: StationId
    ) -> ForeignForecast | None:
        matches = [f for f in self._forecasts.values() if f.station_id == station_id]
        return max(matches, key=lambda f: f.issued_at) if matches else None

    def fetch_foreign_forecasts_in_range(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
    ) -> list[ForeignForecast]:
        return [
            f
            for f in self._forecasts.values()
            if f.station_id == station_id and start <= f.issued_at < end
        ]


class FakeHistoricalForcingStore:
    def __init__(self) -> None:
        self._records: list[HistoricalForcingRecord] = []

    def store_forcing(self, records: list[RawHistoricalForcing]) -> None:
        for raw in records:
            fid = HistoricalForcingId(uuid4())
            record = HistoricalForcingRecord(
                id=fid,
                station_id=raw.station_id,
                source=raw.source,
                version=raw.version,
                valid_time=raw.valid_time,
                parameter=raw.parameter,
                spatial_type=raw.spatial_type,
                band_id=raw.band_id,
                member_id=raw.member_id,
                value=raw.value,
                created_at=raw.valid_time,
            )
            self._records.append(record)

    def fetch_forcing(
        self,
        station_id: StationId,
        source: str,
        start: UtcDatetime,
        end: UtcDatetime,
        parameters: list[str] | None = None,
        version: str | None = None,
        member_id: int | None = None,
    ) -> list[HistoricalForcingRecord]:
        return [
            r
            for r in self._records
            if r.station_id == station_id
            and r.source == source
            and start <= r.valid_time < end
            and (parameters is None or r.parameter in parameters)
            and (version is None or r.version == version)
            and (member_id is None or r.member_id == member_id)
        ]

    def fetch_forcing_as_dataframe(
        self,
        station_id: StationId,
        source: str,
        start: UtcDatetime,
        end: UtcDatetime,
        parameters: list[str] | None = None,
        version: str | None = None,
    ) -> pl.DataFrame | None:
        records = self.fetch_forcing(
            station_id, source, start, end, parameters, version
        )
        if not records:
            return None
        rows = [
            {"valid_time": r.valid_time, "parameter": r.parameter, "value": r.value}
            for r in records
        ]
        df = pl.DataFrame(rows)
        return df.pivot(on="parameter", index="valid_time", values="value")

    def fetch_available_sources(self, station_id: StationId) -> list[str]:
        return sorted({r.source for r in self._records if r.station_id == station_id})

    def fetch_station_summary(
        self, station_id: StationId
    ) -> tuple[ForcingSummaryRow, ...]:
        groups: dict[tuple[str, str], set[UtcDatetime]] = {}
        for r in self._records:
            if r.station_id == station_id:
                groups.setdefault((r.parameter, r.source), set()).add(r.valid_time)
        return tuple(
            ForcingSummaryRow(
                parameter=p, source=src, count=len(ts), first=min(ts), last=max(ts)
            )
            for (p, src), ts in sorted(groups.items())
        )

    def fetch_covered_days(
        self,
        station_ids: list[StationId],
        source: str,
        parameter: str,
        spatial_type: SpatialRepresentation,
        start: UtcDatetime,
        end: UtcDatetime,
    ) -> dict[StationId, set[date]]:
        out: dict[StationId, set[date]] = {sid: set() for sid in station_ids}
        station_id_set = set(station_ids)
        for r in self._records:
            if (
                r.station_id in station_id_set
                and r.source == source
                and r.parameter == parameter
                and r.spatial_type == spatial_type
                and start <= r.valid_time < end
            ):
                out[r.station_id].add(r.valid_time.date())
        return out

    def fetch_latest_valid_time(
        self,
        station_ids: list[StationId],
        source: str,
        start: UtcDatetime,
        end: UtcDatetime,
    ) -> UtcDatetime | None:
        station_id_set = set(station_ids)
        candidates = [
            r.valid_time
            for r in self._records
            if r.station_id in station_id_set
            and r.source == source
            and start <= r.valid_time < end
        ]
        return max(candidates) if candidates else None


class FakeClimBaselineStore:
    def __init__(self) -> None:
        self._baselines: dict[tuple[StationId, str, int], ClimBaseline] = {}

    def store_baselines(self, baselines: list[ClimBaseline]) -> None:
        for b in baselines:
            self._baselines[(b.station_id, b.parameter, b.day_of_year)] = b

    def delete_baselines(self, station_id: StationId, parameter: str) -> None:
        for key in [
            key
            for key in self._baselines
            if key[0] == station_id and key[1] == parameter
        ]:
            del self._baselines[key]

    def fetch_baselines(
        self, station_id: StationId, parameter: str
    ) -> list[ClimBaseline]:
        return sorted(
            [
                b
                for (sid, param, _), b in self._baselines.items()
                if sid == station_id and param == parameter
            ],
            key=lambda b: b.day_of_year,
        )

    def fetch_baseline(
        self, station_id: StationId, parameter: str, day_of_year: int
    ) -> ClimBaseline | None:
        return self._baselines.get((station_id, parameter, day_of_year))


class FakeNwpGridStore:
    def __init__(self, *, exception: Exception | None = None) -> None:
        self._archives: dict[tuple[str, UtcDatetime], GriddedForecast] = {}
        self.archive_count: int = 0
        self._exception = exception

    def archive(self, forecast: GriddedForecast, base_path: Path) -> Path:
        if self._exception is not None:
            raise self._exception
        self._archives[(forecast.nwp_source, forecast.cycle_time)] = forecast
        self.archive_count += 1
        return Path(f"/fake/{forecast.nwp_source}/{forecast.cycle_time}")

    def load(
        self, base_path: Path, nwp_source: str, cycle_time: UtcDatetime
    ) -> GriddedForecast:
        key = (nwp_source, cycle_time)
        if key not in self._archives:
            raise StoreError(f"No archived forecast for {key}")
        return self._archives[key]


def _fake_encode_series(
    ensemble: ForecastEnsemble,
) -> dict[str, tuple[tuple[UtcDatetime, float], ...]]:
    """Groups an ensemble's rows into `PersistedRejectedForecast.values`'
    shape — a plain, un-JSON-encoded mirror of
    `store/rejected_forecast_store.py::encode_rejected_series` +
    `_decode_series` composed, since the fake never round-trips through
    JSONB."""
    is_members = ensemble.representation == EnsembleRepresentation.MEMBERS
    key_col = "member_id" if is_members else "quantile"
    series: dict[str, list[tuple[UtcDatetime, float]]] = {}
    for row in ensemble.values.sort([key_col, "valid_time"]).iter_rows(named=True):
        key = str(row[key_col])
        series.setdefault(key, []).append((ensure_utc(row["valid_time"]), row["value"]))
    return {key: tuple(points) for key, points in series.items()}


class FakeRejectedForecastStore:
    """Plan 404 T1/T2 — mirrors `PgRejectedForecastStore.write_batch`'s
    all-or-none, abandon-checked-before-commit contract (D5/D6), so a flow
    test exercising the capture path proves the same behaviour a Postgres
    round-trip would. `clock` stands in for the DB's `recorded_at` server
    default."""

    def __init__(
        self,
        *,
        clock: Callable[[], UtcDatetime] | None = None,
        data_use: ForecastDataUse = ForecastDataUse.STANDARD,
    ) -> None:
        self._clock = (
            clock if clock is not None else lambda: ensure_utc(datetime.now(UTC))
        )
        if not isinstance(data_use, ForecastDataUse):
            raise ValueError("rejected forecast store requires a typed purpose")
        self._data_use = data_use
        self._rows: list[PersistedRejectedForecast] = []
        self.write_batch_calls: int = 0

    @property
    def data_use(self) -> ForecastDataUse:
        return self._data_use

    def write_batch(
        self,
        entries: Sequence[RejectedForecastEntry],
        *,
        abandon: threading.Event,
    ) -> None:
        for entry in entries:
            validate_rejected_assignment(entry.payload, self._data_use)
        rows: list[PersistedRejectedForecast] = []
        for entry in entries:
            payload = entry.payload
            for param in payload.parameters:
                ensemble = param.ensemble
                rows.append(
                    PersistedRejectedForecast(
                        id=RejectedForecastId(uuid4()),
                        attempt_id=entry.attempt_id,
                        data_use=payload.data_use,
                        input_lineage=payload.input_lineage,
                        recorded_at=self._clock(),
                        station_id=payload.station_id,
                        model_id=payload.model_id,
                        model_artifact_id=payload.model_artifact_id,
                        group_id=payload.group_id,
                        issued_at=payload.issued_at,
                        parameter=ensemble.parameter,
                        representation=ensemble.representation,
                        units=ensemble.units,
                        time_step_seconds=int(ensemble.time_step.total_seconds()),
                        qc_status=param.qc_status,
                        qc_flags=param.qc_flags,
                        values=_fake_encode_series(ensemble),
                    )
                )
        if abandon.is_set():
            raise CaptureAbandonedError(
                "rejected-forecast capture abandoned before commit"
            )
        self.write_batch_calls += 1
        self._rows.extend(rows)

    def fetch_rejected_forecasts_by_ids(
        self,
        forecast_ids: list[RejectedForecastId],
    ) -> dict[RejectedForecastId, PersistedRejectedForecast]:
        return {
            fid: row
            for fid in forecast_ids
            if (row := self.fetch_rejected_forecast(fid)) is not None
        }

    def fetch_rejected_forecast(
        self, rejected_forecast_id: RejectedForecastId
    ) -> PersistedRejectedForecast | None:
        return next(
            (
                row
                for row in self._rows
                if row.id == rejected_forecast_id and row.data_use is self._data_use
            ),
            None,
        )

    def fetch_latest_rejected_forecast_at(
        self,
        station_id: StationId,
        model_id: ModelId,
        as_of: UtcDatetime,
        group_ids: tuple[StationGroupId, ...],
    ) -> PersistedRejectedForecast | None:
        return max(
            (
                row
                for row in self._rows
                if row.data_use is self._data_use
                and row.station_id == station_id
                and row.model_id == model_id
                and row.issued_at <= as_of
                and row.recorded_at <= as_of
                and (row.group_id is None or row.group_id in group_ids)
            ),
            key=lambda row: (row.issued_at, row.recorded_at, row.id),
            default=None,
        )

    def fetch_rejected_forecasts(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        model_id: ModelId | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[PersistedRejectedForecast], int]:
        matches = [
            row
            for row in self._rows
            if row.data_use is self._data_use
            and row.station_id == station_id
            and start <= row.issued_at < end
            and (model_id is None or row.model_id == model_id)
        ]
        matches.sort(key=lambda r: (r.issued_at, r.recorded_at, r.id), reverse=True)
        return matches[offset : offset + limit], len(matches)
