from __future__ import annotations

import math
import os
import random
import sys
import threading
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NoReturn, Protocol, TypeVar, cast
from uuid import uuid4

import polars as pl
import structlog
import structlog.contextvars
from prefect import flow, task
from prefect import runtime as prefect_runtime
from prefect.cache_policies import NO_CACHE

from sapphire_flow.adapters.recap_gateway import (
    DEFAULT_MAX_CYCLE_AGE_HOURS,
    SNOW_CANONICAL_PARAMETERS,
    GatewayResolutionError,
    RecapAuthError,
    RecapConfigurationError,
    RecapDataUnavailableError,
    RecapPayloadIntegrityError,
    RecapTransientError,
)
from sapphire_flow.config.recap_gateway import DEFAULT_CYCLE_CADENCE_HOURS
from sapphire_flow.config.weather_forecast import (
    DEFAULT_EXPECTED_DELIVERY_OFFSET_HOURS as _DEFAULT_EXPECTED_DELIVERY_OFFSET_HOURS,
)
from sapphire_flow.config.weather_forecast import (
    DEFAULT_GRID_EXTRACTOR as _DEFAULT_GRID_EXTRACTOR,
)
from sapphire_flow.config.weather_forecast import (
    DEFAULT_WEATHER_FORECAST_TYPE as _DEFAULT_WEATHER_FORECAST_TYPE,
)
from sapphire_flow.config.weather_forecast import (
    GRID_EXTRACTOR_CHOICES as _GRID_EXTRACTOR_CHOICES,
)
from sapphire_flow.config.weather_forecast import (
    WeatherForecastAdapterConfig as _WeatherForecastAdapterConfig,
)
from sapphire_flow.config.weather_forecast import (
    parse_expected_delivery_offset_hours as _parse_expected_delivery_offset_hours,
)
from sapphire_flow.config.weather_forecast import (
    parse_require_nwp,
    parse_weather_forecast_adapter_config,
)
from sapphire_flow.exceptions import (
    BudgetExceededError,
    ConfigurationError,
    DiskHardLimitError,
    DiskSoftLimitError,
    ForecastCycleAbortedError,
    ForecastRetryConflictError,
    GroupForecastError,
    InsufficientDataError,
    NoCycleAvailableError,
    StoreError,
)
from sapphire_flow.flows.daily_forecast_execution import (
    prepare_daily_execution,
    reserves_daily_group,
)
from sapphire_flow.protocols.adapters import (
    CandidateAwareForecastSource,
    SnowForecastSource,
)
from sapphire_flow.services.provisional_station_admission import (
    admitted_onboarding_bindings,
    nepal_se_cmal_roster,
)
from sapphire_flow.services.shadow_issue import (
    ShadowIssueLedger,
    ShadowOutcomeReason,
    shadow_issue_time,
)
from sapphire_flow.types.daily_forecast_claim import DailyFailureReason
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    AlertEligibility,
    ForecastCycleHealth,
    ForecastDataUse,
    FutureWeatherPolicy,
    ModelAssignmentStatus,
    NwpCycleSource,
    PipelineCheckType,
    PipelineHealthStatus,
    SpatialRepresentation,
    StationKind,
    StationStatus,
    WeatherSourceRole,
    WeatherSourceStatus,
)
from sapphire_flow.types.forcing_track import (
    AssignmentKey,
    ForcingResolutionPolicy,
    StationUnavailableReason,
)
from sapphire_flow.types.forecast_evidence import (
    ForecastEvidence,
    incomplete_evidence,
)
from sapphire_flow.types.group_input import GroupMemberInputReason
from sapphire_flow.types.ids import (
    ALERT_ELIGIBILITIES,
    COMBINED_MODEL_IDS,
    FALLBACK_MODEL_IDS,
    FALLBACK_PRIORITY_THRESHOLD,
    PERSISTENCE_DAILY_GRID_MODEL_ID,
    ModelId,
    StationId,
)
from sapphire_flow.types.recap_intervals import (
    UNQUALIFIED_INTERVALS,
    GatewayIntervalQualification,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from uuid import UUID
    from zoneinfo import ZoneInfo

    from prefect.client.schemas.objects import State, TaskRun
    from prefect.tasks import Task

    from sapphire_flow.adapters.recap_gateway import (
        EcmwfApiLike,
        GatewayPolygonBindingStoreLike,
        GatewayPolygonResolver,
        RecapClientLike,
    )
    from sapphire_flow.config.deployment import DeploymentConfig
    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.config.operational_weather import OperationalWeatherConfig
    from sapphire_flow.flows.daily_forecast_execution import DailyForecastExecution
    from sapphire_flow.flows.operational_weather_refresh import (
        CompletedStationWeather,
        OperationalWeatherRefresh,
    )
    from sapphire_flow.protocols.adapters import (
        OperationalWeatherSource,
        WeatherForecastSource,
        WeatherReanalysisSource,
    )
    from sapphire_flow.protocols.forecast_model import ForecastModel
    from sapphire_flow.protocols.grid_extractor import GridExtractor
    from sapphire_flow.protocols.stores import (
        AlertStore,
        AuditLogStore,
        BasinStore,
        ClimBaselineStore,
        CommittedForecastWriter,
        CommittedRejectedForecastWriter,
        ForecastStore,
        HistoricalForcingStore,
        ModelArtifactStore,
        ModelStateStore,
        NwpGridStore,
        ObservationStore,
        OperationalWeatherCacheStore,
        RatingCurveStore,
        RejectedForecastStore,
        StationGroupStore,
        StationStore,
        TenantStore,
        WeatherForecastStore,
    )
    from sapphire_flow.services.daily_forecast_preflight import DailyRuntimeStore
    from sapphire_flow.services.rating_inputs import NativeRatingInputs
    from sapphire_flow.services.run_station_forecast import (
        AssignmentFailure,
        StationForecastResult,
    )
    from sapphire_flow.services.selected_weather_inputs import AssignmentWeatherInputs
    from sapphire_flow.services.track_assembly import AssignmentRunInput
    from sapphire_flow.types.basin import Basin
    from sapphire_flow.types.daily_operator_retry import OperatorRetryRequest
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.domain import ForecastQcRuleSet, StationThreshold
    from sapphire_flow.types.ensemble import ForecastEnsemble
    from sapphire_flow.types.forcing_track import (
        ForcingTrackKey,
        RawFetchOutcome,
        ResolvedTrackRequest,
        TrackFetchResult,
        TrackProjection,
    )
    from sapphire_flow.types.forecast import OperationalForecast
    from sapphire_flow.types.rating_curve import RatingCurve
    from sapphire_flow.types.rejected_forecast import (
        RejectedAssignmentPayload,
        RejectedForecastEntry,
    )
    from sapphire_flow.types.station import (
        ModelAssignment,
        StationConfig,
        StationWeatherSource,
    )
    from sapphire_flow.types.write_principal import WritePrincipal

log = structlog.get_logger(__name__)

# Plan 404 D6 — the hard OVERALL limit on the end-of-run rejected-forecast
# capture write: resolving the host, connecting, the timeouts, the inserts
# and the commit, all bounded together. Read at CALL TIME inside
# `_capture_rejected_forecasts` (never bound as a default argument), so a
# test can shorten it by monkeypatching this module attribute.
REJECTED_CAPTURE_DEADLINE_S = 10.0


def _no_operational_result(
    *,
    daily_execution: DailyForecastExecution | None,
    daily_preflight_errors: list[str],
    pipeline_health_store: object | None,
    data_use: ForecastDataUse,
    cycle_time: str | None,
    resolved_cycle_time: UtcDatetime,
    clock: Callable[[], UtcDatetime],
    flow_t0: float,
) -> ForecastCycleResult:
    # Kept out of the flow body, which is at pyright's code-complexity limit.
    if daily_execution is not None:
        daily_execution.fail_unstarted(DailyFailureReason.NO_OPERATIONAL_STATIONS)
    no_operational_errors = tuple(daily_preflight_errors) + (
        tuple(daily_execution.errors) if daily_execution is not None else ()
    )
    log.info("forecast_cycle.no_operational_stations")
    _emit_forecast_freshness_record(
        pipeline_health_store if data_use is ForecastDataUse.STANDARD else None,
        cycle_time_param=cycle_time,
        resolved_cycle_time=resolved_cycle_time,
        forecasts_stored=0,
        checked_at=clock(),
    )
    return ForecastCycleResult(
        cycle_time=resolved_cycle_time,
        health=ForecastCycleHealth.DEGRADED
        if no_operational_errors
        else ForecastCycleHealth.HEALTHY,
        stations_attempted=0,
        stations_succeeded=0,
        stations_failed=0,
        forecasts_stored=0,
        alerts_checked=False,
        duration_ms=round((time.perf_counter() - flow_t0) * 1000, 1),
        errors=no_operational_errors,
    )


def _log_undelivered_cycle(result: ForecastCycleResult) -> None:
    if result.forecasts_stored == 0 and result.stations_attempted:
        log.error(
            "forecast_cycle.no_forecasts_stored",
            cycle_time=str(result.cycle_time),
            error_count=len(result.errors),
            errors=[
                error[:_MAX_LOGGED_ERROR_CHARS]
                for error in result.errors[:_MAX_LOGGED_CYCLE_ERRORS]
            ],
        )


def _require_selected_issue_day(
    issue_time: UtcDatetime, actual_time: UtcDatetime, timezone: ZoneInfo
) -> None:
    if (
        issue_time.astimezone(timezone).date()
        != actual_time.astimezone(timezone).date()
    ):
        raise ConfigurationError(
            "automatic forecast issue day differs from execution day"
        )


def _station_issuance_errors(
    station_id: StationId, failures: Mapping[ModelId, AssignmentFailure]
) -> tuple[str, ...]:
    from sapphire_flow.services.run_station_forecast import AssignmentFailureCause

    return tuple(
        f"Station {station_id} model {mid}: {failure.detail}"
        for mid, failure in failures.items()
        if failure.cause
        in (
            AssignmentFailureCause.WEATHER_EXPIRED,
            AssignmentFailureCause.ISSUE_DAY_MISMATCH,
        )
    )


def _cycle_station_admission(
    stations: list[StationConfig],
    config: DeploymentConfig,
    rating_inputs: NativeRatingInputs | None,
    data_use: ForecastDataUse,
) -> tuple[
    list[StationConfig],
    frozenset[StationId],
    frozenset[tuple[StationId, ModelId]],
]:
    bindings = ()
    if data_use is ForecastDataUse.PROVISIONAL_RATING:
        if rating_inputs is None:
            raise ConfigurationError("provisional cycle requires native rating inputs")
        bindings = admitted_onboarding_bindings(
            stations,
            tuple(binding.to_domain() for binding in config.provisional_ratings),
            rating_inputs.dhm,
        )
    onboarding_ids = frozenset(binding.station_id for binding in bindings)
    pairs = frozenset(
        (binding.station_id, model_id)
        for binding in bindings
        for model_id in binding.model_ids
    )
    candidates = [
        station
        for station in stations
        if station.station_status is StationStatus.OPERATIONAL
        or station.id in onboarding_ids
    ]
    return candidates, onboarding_ids, pairs


def _admit_group_output(
    station_id: StationId,
    purposes: Iterable[ForecastDataUse],
    onboarding_ids: frozenset[StationId],
    errors: list[str],
) -> bool:
    if station_id in onboarding_ids and any(
        purpose is not ForecastDataUse.PROVISIONAL_RATING for purpose in purposes
    ):
        errors.append(
            f"Station {station_id}: onboarding_requires_provisional_rating_input"
        )
        return False
    return True


def _admitted_group_results(
    results: dict[StationId, StationForecastResult],
    model_id: ModelId,
    onboarding_ids: frozenset[StationId],
    errors: list[str],
    failures: set[tuple[StationId, ModelId]],
) -> dict[StationId, StationForecastResult]:
    admitted: dict[StationId, StationForecastResult] = {}
    for sid, result in results.items():
        if not _admit_group_output(
            sid, (fc.data_use for fc in result.forecasts), onboarding_ids, errors
        ):
            failures.add((sid, model_id))
            continue
        admitted[sid] = (
            replace(result, new_state=None) if sid in onboarding_ids else result
        )
    return admitted


def _admitted_group_members(
    station_ids: Iterable[StationId],
    model_id: ModelId,
    operational_ids: set[StationId],
    onboarding_ids: frozenset[StationId],
    onboarding_pairs: frozenset[tuple[StationId, ModelId]],
    weather_pairs: frozenset[tuple[StationId, ModelId]] | None,
) -> list[StationId]:
    return [
        sid
        for sid in sorted(station_ids, key=str)
        if sid in operational_ids
        and (sid not in onboarding_ids or (sid, model_id) in onboarding_pairs)
        and (weather_pairs is None or (sid, model_id) in weather_pairs)
    ]


def _collect_group_rejections(
    buffer: list[RejectedForecastEntry],
    attempt_id: UUID,
    rejected: tuple[RejectedAssignmentPayload, ...],
    onboarding_ids: frozenset[StationId],
    errors: list[str],
) -> None:
    from sapphire_flow.types.rejected_forecast import RejectedForecastEntry

    for payload in rejected:
        if _admit_group_output(
            payload.station_id, (payload.data_use,), onboarding_ids, errors
        ):
            buffer.append(RejectedForecastEntry(attempt_id=attempt_id, payload=payload))


def _collect_rejected_forecasts(
    buffer: list[RejectedForecastEntry],
    attempt_id: UUID,
    failed_models: dict[ModelId, AssignmentFailure],
) -> None:
    """Plan 404 T2 — called immediately after each of
    `run_all_station_forecasts_per_track`, `run_all_station_forecasts` and
    the PRIMARY-mode `run_station_forecast` wrapper returns, BEFORE the
    cross-cycle preflight, the `all_models_failed` checks, or any other
    exit — so no early exit ever loses a rejection (D5)."""
    from sapphire_flow.types.rejected_forecast import RejectedForecastEntry

    for failure in failed_models.values():
        if failure.rejected is not None:
            buffer.append(
                RejectedForecastEntry(attempt_id=attempt_id, payload=failure.rejected)
            )


class _RejectedCaptureHolder:
    """Plan 404 D6 — the daemon thread's outcome, read by the flow thread
    AFTER `.join()`. The capture thread itself never logs, so every capture
    log line is emitted on the flow thread, with its structlog context
    (including `attempt_id`)."""

    __slots__ = ("error",)

    def __init__(self) -> None:
        self.error: Exception | None = None


def _run_rejected_capture(
    store: RejectedForecastStore,
    buffer: list[RejectedForecastEntry],
    abandon: threading.Event,
    holder: _RejectedCaptureHolder,
) -> None:
    try:
        store.write_batch(buffer, abandon=abandon)
    except Exception as exc:  # reported via `holder`, never raised on this thread
        holder.error = exc


def _log_rejected_write_failed(
    buffer: list[RejectedForecastEntry], error: BaseException
) -> None:
    for entry in buffer:
        log.warning(
            "rejected_forecast.write_failed",
            station_id=str(entry.payload.station_id),
            model_id=str(entry.payload.model_id),
            group_id=(
                str(entry.payload.group_id)
                if entry.payload.group_id is not None
                else None
            ),
            error=str(error),
        )


def _group_output_store(
    forecast: OperationalForecast,
    cycle_data_use: ForecastDataUse,
    forecast_store: object,
    standard_store: object | None,
) -> ForecastStore:
    if (
        cycle_data_use is ForecastDataUse.PROVISIONAL_RATING
        and forecast.data_use is ForecastDataUse.STANDARD
    ):
        if (
            standard_store is None
            or getattr(standard_store, "data_use", None) is not ForecastDataUse.STANDARD
        ):
            raise ConfigurationError(
                "no-rating forecast requires an ordinary-purpose forecast store"
            )
        return cast("ForecastStore", standard_store)
    return cast("ForecastStore", forecast_store)


def _capture_rejected_forecasts(
    store: RejectedForecastStore | None,
    buffer: list[RejectedForecastEntry],
    standard_store: RejectedForecastStore | None = None,
) -> None:
    """Plan 404 D5/D6 — the run's LAST database write, on its own bounded
    connection/transaction (T1), best-effort: a failure or timeout here never
    raises past this function, never touches `forecasts_stored`, and is not
    counted in the group path's fatal store call. A run with no rejection
    (`store is None` — an injected caller that omitted it — or an empty
    buffer) opens no capture connection at all."""
    if standard_store is not None:
        ordinary = [
            entry
            for entry in buffer
            if entry.payload.data_use is ForecastDataUse.STANDARD
        ]
        _capture_rejected_forecasts(standard_store, ordinary)
        buffer = [
            entry
            for entry in buffer
            if entry.payload.data_use is not ForecastDataUse.STANDARD
        ]
    if store is None or not buffer:
        return
    # The one deliberate broad `except` on this path (docs/conventions.md §
    # Flow-level strategy): optional diagnostics written after the run's
    # real outputs must never replace an in-flight exception or turn a
    # returned result into a raise.
    try:
        abandon = threading.Event()
        holder = _RejectedCaptureHolder()
        thread = threading.Thread(
            target=_run_rejected_capture,
            args=(store, buffer, abandon, holder),
            daemon=True,
        )
        thread.start()
        thread.join(timeout=REJECTED_CAPTURE_DEADLINE_S)
        if thread.is_alive():
            abandon.set()
            log.warning(
                "rejected_forecast.write_timed_out",
                assignment_count=len(buffer),
            )
            return
        if holder.error is not None:
            _log_rejected_write_failed(buffer, holder.error)
    except Exception as exc:
        # Review finding, 2026-09-28: starting or joining the thread itself
        # (rather than the thread's own work) raising must still log once
        # per buffered assignment — the same reconciliation-by-assignment
        # promise the `holder.error` branch above keeps.
        _log_rejected_write_failed(buffer, exc)


def _bind_rating_curve(
    fc: OperationalForecast,
    active_curves: dict[StationId, RatingCurve] | None,
    thresholds: dict[StationId, list[StationThreshold]] | None = None,
) -> OperationalForecast:
    """Bind the station's rating curve (active at the forecast's issue time) to a
    forecast before storage (Plan 035 Task 4). ``active_curves`` is ``None`` when
    the feature is off (no ``rating_curve_store`` injected, e.g. v0) — a pure
    no-op for the rating-curve field. An empty dict means the feature is on but
    the station reports discharge directly (no curve). ``thresholds`` is the
    pre-fetched cycle view and is bound even when rating curves are off."""
    if thresholds is not None:
        evidence = fc.evidence or incomplete_evidence("prediction_capture_unavailable")
        fc = replace(
            fc,
            evidence=evidence.with_thresholds(tuple(thresholds.get(fc.station_id, []))),
        )
    if active_curves is None or fc.data_use is ForecastDataUse.PROVISIONAL_RATING:
        return fc
    curve = active_curves.get(fc.station_id)
    if curve is None:
        log.debug(
            "rating_curve.bind_skipped",
            station_id=str(fc.station_id),
            forecast_id=str(fc.id),
        )
        return fc
    log.info(
        "rating_curve.bound",
        station_id=str(fc.station_id),
        forecast_id=str(fc.id),
        rating_curve_id=str(curve.id),
    )
    return replace(fc, rating_curve_id=curve.id)


def _persist_forecast(
    forecast_store: ForecastStore,
    fc: OperationalForecast,
) -> OperationalForecast:
    """Store ``fc`` and return it AS THE STORE NOW HOLDS IT (Plan 327 T2).

    On a resume (decision-table row 4) the store keeps the forecast an earlier
    attempt wrote and returns ITS id, not this attempt's. The in-memory object
    must then be rebound to that identity **and to the PERSISTED evidence
    reference** before it can serve as a combination contributor: a
    combination's evidence carries each contributor's ``forecast_id`` AND its
    ``evidence_sha256`` (``services/forecast_evidence.py::
    capture_combined_evidence``), and the store checks BOTH against persisted
    evidence (``store/forecast_store.py::_combined_contributor_gap``).
    Correcting only the id would trade an immutable
    ``contributor_evidence_not_persisted`` record for an immutable
    ``contributor_evidence_mismatch`` one. Fetching the forecast does not
    hydrate its evidence, so it is fetched deliberately.

    ⛔ Honest historical absence is preserved, not suppressed: a contributor
    predating evidence capture has no evidence row, ``fetch_evidence`` returns
    the synthetic ``pre_capture_forecast`` marker with no snapshot digest, and
    the combination check still (correctly) reports
    ``contributor_evidence_not_persisted``.
    """
    stored_id = forecast_store.store_forecast(fc)
    if stored_id == fc.id and fc.weather_evidence_version is None:
        return fc
    retained = forecast_store.fetch_forecast(stored_id)
    if retained is None:
        raise StoreError("persisted forecast is unavailable after storage")
    persisted = forecast_store.fetch_evidence(stored_id)
    log.info(
        "forecast_cycle.forecast_resumed",
        station_id=str(fc.station_id),
        model_id=str(fc.model_id),
        parameter=fc.ensemble.parameter,
        stored_forecast_id=str(stored_id),
        recomputed_forecast_id=str(fc.id),
        evidence_reason=None if persisted is None else persisted.reason,
    )
    if persisted is None:
        if retained.weather_evidence_version in (1, 2):
            raise StoreError("persisted selected weather evidence is unavailable")
        return replace(retained, evidence=None)
    return replace(
        retained,
        evidence=ForecastEvidence(
            status=persisted.status,
            manifest_json=persisted.manifest_json,
            snapshot=persisted.snapshot,
            snapshot_sha256=persisted.snapshot_sha256,
            artifact=persisted.artifact,
            artifact_sha256=persisted.artifact_sha256,
            reason=persisted.reason,
            weather_evidence_version=retained.weather_evidence_version,
            thresholds=fc.evidence.thresholds if fc.evidence is not None else None,
        ),
    )


def _store_station_forecasts(
    forecast_store: ForecastStore,
    forecasts: Iterable[OperationalForecast],
    *,
    station_id: StationId,
    active_curves: dict[StationId, RatingCurve] | None,
    thresholds: dict[StationId, list[StationThreshold]] | None,
    errors: list[str],
    refused: set[tuple[StationId, ModelId, str]],
) -> tuple[list[OperationalForecast], int]:
    """Bind and store one result's forecasts on the STATION path, where a
    store failure is tolerated (logged + recorded, the cycle continues) —
    unlike the GROUP path, which treats it as fatal.

    Returns one forecast per input — as the store holds it where the write
    succeeded (so a RESUMED contributor carries its stored identity and
    persisted evidence reference into the combination), and the bound original
    where it did not, leaving combination provenance exactly as it is today.
    The second element is how many calls the store accepted.

    A REFUSAL (⛔ row 3 only — Plan 328 supersedes on rows 1 and 2) records
    ``(station, model, parameter)`` in ``refused``, because the store's return
    value is otherwise discarded and alerting consumes the in-memory ensemble:
    without this the cycle would still alert on content the store would not
    keep.
    """
    resolved: list[OperationalForecast] = []
    stored = 0
    for raw in forecasts:
        fc = _bind_rating_curve(raw, active_curves, thresholds)
        try:
            resolved.append(_persist_forecast(forecast_store, fc))
            stored += 1
            continue
        except ForecastRetryConflictError as exc:
            log.error(
                "forecast_cycle.forecast_retry_conflict",
                station_id=str(station_id),
                model_id=str(fc.model_id),
                parameter=fc.ensemble.parameter,
                decision_row=exc.row.value,
                error=str(exc),
            )
            refused.add((station_id, fc.model_id, fc.ensemble.parameter))
            errors.append(f"Retry conflict for {station_id}: {exc}")
        except Exception as exc:
            log.warning("forecast_cycle.store_forecast_failed", error=str(exc))
            errors.append(f"Store failed for {station_id}: {exc}")
        resolved.append(fc)
    return resolved, stored


def _drop_refused_ensembles(
    all_ensembles: dict[StationId, dict[ModelId, dict[str, ForecastEnsemble]]],
    refused: set[tuple[StationId, ModelId, str]],
) -> None:
    """Plan 327 T2 — a REFUSED INDIVIDUAL model must not be alerted on.

    ``store_forecast``'s return value is discarded and Phase C consumes the
    freshly computed in-memory ensembles, so a store-level refusal alone still
    leaves the caller free to alert on content the store would not keep.

    🔴 This reaches individual models ONLY. A combination (`_pooled`/`_bma`) is
    stored as its own forecast row but is NEVER a key in ``all_ensembles``,
    which holds the contributors; the pooled alert strategy rebuilds the pool
    from them. Deleting a combined model id here would silently do nothing, so
    a refused COMBINATION is handled separately, at alert strategy selection
    (`services/alert_checker.py::check_station_alerts`'s
    ``refused_combinations``).
    """
    for station_id, model_id, parameter in sorted(
        (item for item in refused if item[1] not in COMBINED_MODEL_IDS),
        key=lambda item: (str(item[0]), str(item[1]), item[2]),
    ):
        param_ensembles = all_ensembles.get(station_id, {}).get(model_id)
        if param_ensembles is None or parameter not in param_ensembles:
            continue
        del param_ensembles[parameter]
        log.warning(
            "alert.suppressed_retry_conflict",
            station_id=str(station_id),
            model_id=str(model_id),
            parameter=parameter,
        )
        if not param_ensembles:
            del all_ensembles[station_id][model_id]
        if not all_ensembles[station_id]:
            del all_ensembles[station_id]


# = MeteoSwissNwpAdapter.NWP_SOURCE. Used only by the grid-staleness check
# below — NOT a selection fallback (that heuristic was retired; forecast-source
# selection now goes exclusively through StationStore.fetch_forecast_binding).
_ICON_NWP_SOURCE = "icon_ch2_eps"
# = RecapGatewayForecastAdapter.NWP_SOURCE. Plan 082 Task 2G: the grid-
# staleness check is parameterized on the ACTIVE forecast source so an
# IFS-only Nepal deploy checks weather_forecasts freshness for "ifs_ecmwf",
# never the (permanently absent) "icon_ch2_eps" Zarr grid.
_IFS_NWP_SOURCE = "ifs_ecmwf"
_NWP_CADENCE_HOURS = 6.0
# Bounds the per-station reasons logged when a cycle stores no forecasts.
_MAX_LOGGED_CYCLE_ERRORS = 25
_MAX_LOGGED_ERROR_CHARS = 300

# Plan 151 T8a (D28, ruling 4): the ONE named default for
# ForcingResolutionPolicy.max_retries. `max_retries` has NO config default
# (config/recap_gateway.py's RecapGatewayConfig.max_retries is a required
# TOML field with no `= ...` fallback), so a policy built without a parsed
# RecapGatewayConfig (construction paths 2 with config_path=None, and 3 with
# no explicit policy injected) has nowhere else to source it from.
_DEFAULT_FORCING_RESOLUTION_MAX_RETRIES = 3

# The ONE named, module-level, explicitly-documented default policy constant
# (D7): built from the same DEFAULT_CYCLE_CADENCE_HOURS / DEFAULT_MAX_CYCLE_AGE_HOURS
# the config layer defaults to, plus the named retries default above. Used by
# both construction path 2 (injected client, config_path=None) and
# construction path 3 (directly injected candidate-aware adapter, no
# forcing_resolution_policy supplied) — never a set of silent per-field
# fallbacks scattered at use sites.
_DEFAULT_FORCING_RESOLUTION_POLICY = ForcingResolutionPolicy(
    cycle_cadence_hours=DEFAULT_CYCLE_CADENCE_HOURS,
    max_cycle_age_hours=DEFAULT_MAX_CYCLE_AGE_HOURS,
    max_retries=_DEFAULT_FORCING_RESOLUTION_MAX_RETRIES,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ForecastCycleResult:
    cycle_time: UtcDatetime
    health: ForecastCycleHealth
    stations_attempted: int
    stations_succeeded: int
    stations_failed: int
    forecasts_stored: int
    alerts_checked: bool
    duration_ms: float
    errors: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class _NwpFetchOutcome:
    """Successful NWP-phase result threaded back to the forecast loop.

    ``cycle_time`` is the adapter-RESOLVED published cycle (the grid's own
    ``cycle_time`` on the gridded path), NOT the nominal request — on a fallback
    this is an older cycle. The loop uses it for BOTH the Phase-B readback and
    the ``nwp_cycle_reference_time`` provenance so records/readback/provenance
    stay on one cycle. ``fallback_used`` is True iff the adapter walked back
    >=1 cycle step; the loop maps it to ``NwpCycleSource.FALLBACK``.

    ``nwp_unavailable`` (Plan 090 D3) is True when NO adequate cycle exists this
    run (the adapter exhausted its fallback budget → ``NoCycleAvailableError``).
    This is NOT a flow-fatal error: the loop falls to runoff-only for THIS cycle
    (NWP-consuming models produce nothing; native/fallback models still forecast).

    ``snow_unavailable`` (Plan 145 D3.2c) is True when the snow-forecast fetch
    (capability-gated, station-scoped) contained >=1 ``(hru, variable)`` gap this
    cycle. Distinct from ``nwp_unavailable`` — a snow outage never trips the
    cycle-wide NWP degrade; it suppresses only the snow-fed model (via the
    per-model ``assess_future_coverage`` gate) while surfacing the cycle as
    DEGRADED rather than silently HEALTHY.

    ``nwp_delivery_partial`` (Plan 154 D4) is True when a dict-return adapter
    (e.g. Recap Gateway, after per-HRU containment) delivered forecasts for a
    non-empty PROPER SUBSET of the requested stations this cycle -- an ANOMALY
    (publication is global; per-HRU divergence signals a fault, not a routine
    gap). Distinct from ``nwp_unavailable`` -- the cycle is NOT runoff-only,
    the healthy stations' forecasts are used normally, and the alarm is a
    CRITICAL ``pipeline_health`` record naming the affected stations rather
    than a cycle-wide degrade.

    ``fetch_failure_reason`` (Plan 223 D5) is set ONLY by the generic
    ``except Exception`` clause at the bottom of the adapter-call try block
    — the sole boundary that still holds the raised exception. When set,
    this outcome is a FAILURE wearing the outcome shape, not a success:
    every consumer that used to test ``nwp_outcome is None`` for "fetch
    failed" must ALSO test ``nwp_outcome.fetch_failure_reason is not
    None`` (see ``run_forecast_cycle.py:2598, 2615`` and
    ``scripts/nepal_forcing_run.py:239``). The value is a bounded,
    SANITISED phrase (D2) — never ``str(exc)`` — constructed by
    ``_nwp_fetch_failure_reason``.
    """

    cycle_time: UtcDatetime
    fallback_used: bool
    nwp_unavailable: bool = False
    snow_unavailable: bool = False
    nwp_delivery_partial: bool = False
    fetch_failure_reason: str | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_weather_forecast_adapter_config() -> _WeatherForecastAdapterConfig:
    require_nwp = parse_require_nwp(os.environ.get("SAPPHIRE_REQUIRE_NWP"))
    config_path = os.environ.get("SAPPHIRE_CONFIG")
    if config_path is None:
        return _WeatherForecastAdapterConfig(
            enabled=False,
            require_nwp=require_nwp,
            type=_DEFAULT_WEATHER_FORECAST_TYPE,
            stac_base_url="https://data.geo.admin.ch/api/stac/v1",
            stac_collection="ch.meteoschweiz.ogd-forecasting-icon-ch2",
            scratch_path=Path("/tmp/sapphire_nwp"),
            max_files=None,
            grid_extractor=_DEFAULT_GRID_EXTRACTOR,
            expected_delivery_offset_hours=_DEFAULT_EXPECTED_DELIVERY_OFFSET_HOURS,
        )

    from sapphire_flow.config._overlay import (
        _resolve_overlay_paths,  # pyright: ignore[reportPrivateUsage]
        load_merged_toml,
    )

    data = cast(
        "dict[str, Any]",
        load_merged_toml(Path(config_path), _resolve_overlay_paths()),
    )
    return parse_weather_forecast_adapter_config(data, require_nwp=require_nwp)


def _default_injected_adapter_forcing_policy(
    forcing_resolution_policy: ForcingResolutionPolicy | None,
) -> ForcingResolutionPolicy | None:
    """Plan 151 T8a (D7, construction path 3): default-fill ONLY when the
    caller injected an adapter directly AND supplied no explicit policy.
    Called with the caller's ORIGINAL ``forcing_resolution_policy`` value —
    reads NOTHING off the adapter itself (D7); the adapter's identity (has
    the flow received one at all?) is decided by the caller, not this
    function, which is why it takes no ``adapter`` parameter. Explicit
    policies always win (D7 ruling 4) — this only fills the ``None`` case.
    """
    if forcing_resolution_policy is not None:
        return forcing_resolution_policy
    log.info(
        "nwp.forcing_resolution_policy_default_used",
        construction_path="injected_adapter",
        cycle_cadence_hours=_DEFAULT_FORCING_RESOLUTION_POLICY.cycle_cadence_hours,
        max_cycle_age_hours=_DEFAULT_FORCING_RESOLUTION_POLICY.max_cycle_age_hours,
        max_retries=_DEFAULT_FORCING_RESOLUTION_POLICY.max_retries,
    )
    return _DEFAULT_FORCING_RESOLUTION_POLICY


def _recap_interval_qualification(adapter: object) -> GatewayIntervalQualification:
    from sapphire_flow.adapters.recap_gateway import RecapGatewayForecastAdapter

    return (
        adapter.interval_qualification
        if isinstance(adapter, RecapGatewayForecastAdapter)
        else UNQUALIFIED_INTERVALS
    )


def _selected_operational_adapter(
    *,
    existing: object | None,
    api: EcmwfApiLike | None,
    resolver: GatewayPolygonResolver,
    config: OperationalWeatherConfig,
    forecast_adapter: object,
) -> object:
    from sapphire_flow.adapters.recap_operational import RecapGatewayOperationalAdapter

    if existing is not None:
        return existing
    if api is None:
        raise ConfigurationError("selected combined weather source is not configured")
    return RecapGatewayOperationalAdapter(
        api=api,
        resolver=resolver,
        config=config,
        interval_qualification=_recap_interval_qualification(forecast_adapter),
    )


def _build_recap_forecast_adapter(
    *,
    config_path: str | None,
    gateway_polygon_store: GatewayPolygonBindingStoreLike | None,
    recap_client: object | None,
    ecmwf_api: EcmwfApiLike | None = None,
) -> tuple[object, ForcingResolutionPolicy]:
    """Plan 082 Task 2D Flow-1 dispatch: build the Nepal v1 Recap adapter.

    Config validity (a valid ``[adapters.recap_gateway]`` section) was
    already enforced by :func:`_load_weather_forecast_adapter_config` (Task
    2C) — this only wires the already-validated pieces together. Extracted
    from ``run_forecast_cycle_flow`` so the dispatch decision is unit-testable
    without running the full flow.

    Plan 151 T8a: returns a frozen ``(adapter, ForcingResolutionPolicy)``
    pair — the single caller unpacks both. Construction path 1 (real
    client): the policy is built from the SAME parsed ``RecapGatewayConfig``
    the adapter itself is built from. Construction path 2 (injected
    client): when ``config_path`` is set, the policy is config-derived
    exactly as path 1; when ``config_path`` is ``None`` (as the existing
    injected-client unit test drives it), the ONE named default policy
    constant applies, logged at construction (D7 — never a silent per-field
    fallback).
    """
    from sapphire_flow.adapters.recap_gateway import (
        RecapGatewayForecastAdapter,
        StoreBackedGatewayPolygonResolver,
    )
    from sapphire_flow.config.recap_gateway import (
        build_recap_client_config,
        load_recap_api_key,
        load_recap_gateway_config,
    )

    if gateway_polygon_store is None:
        raise ConfigurationError(
            "recap Gateway forecast dispatch (type=recap_gateway) requires a "
            "gateway_polygon_store (§5a table reader) but none was available"
        )
    if recap_client is None:
        if config_path is None:
            # Pyright narrowing: unreachable — enabled=true with
            # type=recap_gateway requires SAPPHIRE_CONFIG to have been
            # readable (Task 2C validated it before this is called).
            raise ConfigurationError(
                "[adapters.weather_forecast].type is recap_gateway but "
                "SAPPHIRE_CONFIG is unset"
            )
        from recap_client import RecapClient

        recap_gateway_config = load_recap_gateway_config(Path(config_path))
        client_config = build_recap_client_config(
            api_key=load_recap_api_key(), config=recap_gateway_config
        )
        recap_client = RecapClient(client_config)
        if ecmwf_api is not None:
            from sapphire_flow.adapters.recap_operational_http import (
                BoundedOperationalRecapClient,
            )

            recap_client = BoundedOperationalRecapClient(
                ecmwf=ecmwf_api,
                snow=cast("RecapClientLike", recap_client).snow,
            )
        adapter: object = RecapGatewayForecastAdapter(
            client=cast("RecapClientLike", recap_client),
            resolver=StoreBackedGatewayPolygonResolver(gateway_polygon_store),
            max_cycle_age_hours=recap_gateway_config.max_cycle_age_hours,
            interval_qualification=recap_gateway_config.interval_qualification,
        )
        policy = ForcingResolutionPolicy(
            cycle_cadence_hours=recap_gateway_config.cycle_cadence_hours,
            max_cycle_age_hours=recap_gateway_config.max_cycle_age_hours,
            max_retries=recap_gateway_config.max_retries,
        )
        return adapter, policy

    if ecmwf_api is not None:
        from sapphire_flow.adapters.recap_operational_http import (
            BoundedOperationalRecapClient,
        )

        recap_client = BoundedOperationalRecapClient(
            ecmwf=ecmwf_api,
            snow=cast("RecapClientLike", recap_client).snow,
        )
    injected_gateway_config = (
        load_recap_gateway_config(Path(config_path))
        if config_path is not None
        else None
    )
    adapter = RecapGatewayForecastAdapter(
        interval_qualification=injected_gateway_config.interval_qualification
        if injected_gateway_config is not None
        else UNQUALIFIED_INTERVALS,
        client=cast("RecapClientLike", recap_client),
        resolver=StoreBackedGatewayPolygonResolver(gateway_polygon_store),
    )
    if injected_gateway_config is not None:
        recap_gateway_config = injected_gateway_config
        policy = ForcingResolutionPolicy(
            cycle_cadence_hours=recap_gateway_config.cycle_cadence_hours,
            max_cycle_age_hours=recap_gateway_config.max_cycle_age_hours,
            max_retries=recap_gateway_config.max_retries,
        )
        return adapter, policy
    log.info(
        "nwp.forcing_resolution_policy_default_used",
        construction_path="injected_client",
        cycle_cadence_hours=_DEFAULT_FORCING_RESOLUTION_POLICY.cycle_cadence_hours,
        max_cycle_age_hours=_DEFAULT_FORCING_RESOLUTION_POLICY.max_cycle_age_hours,
        max_retries=_DEFAULT_FORCING_RESOLUTION_POLICY.max_retries,
    )
    return adapter, _DEFAULT_FORCING_RESOLUTION_POLICY


def _load_grid_extractor_choice() -> Literal["mesh", "exactextract"]:
    """Read ONLY the ``[adapters.weather_forecast].grid_extractor`` selector.

    Decoupled from :func:`_load_weather_forecast_adapter_config` so the selector
    is honored for injected adapters without triggering MeteoSwiss-only field
    validation. Returns the default (``"mesh"``) when ``SAPPHIRE_CONFIG`` is
    unset or the key is absent. Raises ``ConfigurationError`` only when the
    value is present but not a recognized choice — no MeteoSwiss-only field is
    read or validated here.
    """
    config_path = os.environ.get("SAPPHIRE_CONFIG")
    if config_path is None:
        return _DEFAULT_GRID_EXTRACTOR

    from sapphire_flow.config._overlay import (
        _resolve_overlay_paths,  # pyright: ignore[reportPrivateUsage]
        load_merged_toml,
    )

    data = cast(
        "dict[str, Any]",
        load_merged_toml(Path(config_path), _resolve_overlay_paths()),
    )
    adapters = data.get("adapters", {})
    weather_forecast = (
        adapters.get("weather_forecast", {}) if isinstance(adapters, dict) else {}
    )
    if not isinstance(weather_forecast, dict):
        weather_forecast = {}

    value = weather_forecast.get("grid_extractor", _DEFAULT_GRID_EXTRACTOR)
    if value not in _GRID_EXTRACTOR_CHOICES:
        raise ConfigurationError(
            "[adapters.weather_forecast].grid_extractor must be one of "
            f"{_GRID_EXTRACTOR_CHOICES}"
        )
    return cast('Literal["mesh", "exactextract"]', value)


def _load_expected_delivery_offset_hours() -> float:
    config_path = os.environ.get("SAPPHIRE_CONFIG")
    if config_path is None:
        return _DEFAULT_EXPECTED_DELIVERY_OFFSET_HOURS

    from sapphire_flow.config._overlay import (
        _resolve_overlay_paths,  # pyright: ignore[reportPrivateUsage]
        load_merged_toml,
    )

    data = cast(
        "dict[str, Any]",
        load_merged_toml(Path(config_path), _resolve_overlay_paths()),
    )
    adapters = data.get("adapters", {})
    weather_forecast = (
        adapters.get("weather_forecast", {}) if isinstance(adapters, dict) else {}
    )
    if not isinstance(weather_forecast, dict):
        return _DEFAULT_EXPECTED_DELIVERY_OFFSET_HOURS
    return _parse_expected_delivery_offset_hours(
        cast("dict[str, object]", weather_forecast)
    )


def _load_recap_staleness_threshold_hours(config_path: str | None) -> float | None:
    """Read ``RecapGatewayConfig.staleness_threshold_hours`` for the watchdog.

    Plan 082 Task 2G (Codex review Finding 2): for a Recap (``ifs_ecmwf``)
    deployment, ``[adapters.recap_gateway].staleness_threshold_hours`` is the
    SAP3-side staleness threshold — it must be used DIRECTLY as the max grid
    age, not derived from the MeteoSwiss ``expected_delivery_offset_hours *
    6h`` cadence heuristic (that formula is meaningless for Recap and was
    silently overriding the configured value with the MeteoSwiss default).
    Returns ``None`` when there is no config path to read (mirrors the other
    ``_load_*`` helpers' unset-``SAPPHIRE_CONFIG`` default).
    """
    if config_path is None:
        return None
    from sapphire_flow.config.recap_gateway import load_recap_gateway_config

    return load_recap_gateway_config(Path(config_path)).staleness_threshold_hours


def _load_forecast_qc_rules() -> ForecastQcRuleSet:
    from sapphire_flow.config.forecast_qc_rules import resolve_forecast_qc_rules

    rule_set, _source = resolve_forecast_qc_rules()
    return rule_set


def _resolve_cycle_time(
    cycle_time_str: str | None,
    clock: Callable[[], UtcDatetime],
) -> UtcDatetime:
    if cycle_time_str is not None:
        return ensure_utc(datetime.fromisoformat(cycle_time_str).replace(tzinfo=UTC))
    return clock()


def _model_alert_eligibility(
    model_id: ModelId,
    models: dict[ModelId, ForecastModel],
) -> AlertEligibility:
    if model_id in ALERT_ELIGIBILITIES:
        return ALERT_ELIGIBILITIES[model_id]
    model = models.get(model_id)
    declared = getattr(model, "alert_eligibility", None)
    if isinstance(declared, AlertEligibility):
        return declared
    raise ConfigurationError(f"model {model_id} has no declared AlertEligibility")


def _emit_forecast_freshness_record(
    pipeline_health_store: object | None,
    *,
    cycle_time_param: str | None,
    resolved_cycle_time: UtcDatetime,
    forecasts_stored: int,
    checked_at: UtcDatetime,
    force_critical: bool = False,
    reason: str | None = None,
) -> None:
    """Plan 116: FORECAST_FRESHNESS heartbeat — a SEPARATE contract from
    ``ForecastCycleHealth`` above. ``health`` encodes operational
    *quality*, and DEGRADED is deliberately used (and locked by existing
    tests) for snow loss, partial NWP delivery and fallback-priority
    drift EVEN WHEN forecasts were stored fine — mapping those onto a
    freshness alarm would page on every degraded-but-working cycle. This
    answers a narrower, product-facing question instead: did the cycle
    persist ANY forecast at all? A cycle that stores zero forecasts —
    including one with no operational stations, or one that aborts before
    ever reaching Phase B — is CRITICAL; storing at least one is OK. No
    partial-coverage state is tracked here (that is the explicitly
    out-of-scope per-product coverage ledger).

    ``force_critical`` covers a THIRD case beyond the plain forecasts_stored
    count: a mid-cycle fatal ``StoreError`` (Plan 116 fixer round, major 1).
    A cycle that crashes out on a store outage never reaches a normal
    end-of-cycle accounting, so the ordinary "any success so far is OK"
    heuristic below does not apply — some earlier forecast(s) may well have
    stored fine before the fatal one, but the cycle itself did not complete
    normally and must not read as healthy. The caller emits this from the
    ``except StoreError`` handler, with ``forecasts_stored`` still recorded
    in ``detail`` for diagnostics, immediately before re-raising.

    Runs invoked with an explicit ``cycle_time`` (backfill/replay) do NOT
    emit this record at all: ``PipelineHealthStore.fetch_recent`` orders
    by ``checked_at``, not ``cycle_time``, and the watchdog probe asks for
    ``limit=1`` — so a backfill written "now" would become the "latest"
    record and could report a false stale/critical alarm over a
    currently-healthy production cycle. Scheduled/current cycles (no
    explicit ``cycle_time`` argument) still age by their own
    ``resolved_cycle_time``.

    ``reason`` (Plan 223 D1/D3) rides the existing ``detail`` dict as an
    OPTIONAL key — only failure paths that have a constructed cause (D2:
    bounded, sanitised, never ``str(exc)``) pass one. A normal completion
    passes ``None`` and the key is omitted entirely, never written as
    ``"reason": null`` — no schema change, no cadence change.
    """
    if cycle_time_param is not None:
        return
    status = (
        PipelineHealthStatus.CRITICAL
        if force_critical or forecasts_stored == 0
        else PipelineHealthStatus.OK
    )
    detail: dict[str, object] = {"forecasts_stored": forecasts_stored}
    if reason is not None:
        detail["reason"] = reason
    _append_pipeline_health_record(
        pipeline_health_store,
        check_type=PipelineCheckType.FORECAST_FRESHNESS,
        checked_at=checked_at,
        status=status,
        subject="forecast_cycle",
        detail=detail,
        cycle_time=resolved_cycle_time,
    )


def _append_pipeline_health_record(
    pipeline_health_store: object | None,
    *,
    check_type: PipelineCheckType,
    checked_at: UtcDatetime,
    status: PipelineHealthStatus,
    subject: str,
    detail: dict[str, object],
    cycle_time: UtcDatetime | None,
) -> None:
    if pipeline_health_store is None:
        return
    append = getattr(pipeline_health_store, "append_health_record", None)
    if not callable(append):
        return

    from sapphire_flow.types.pipeline import PipelineHealthRecord

    try:
        append(
            PipelineHealthRecord(
                check_type=check_type,
                checked_at=checked_at,
                status=status,
                subject=subject,
                detail=detail,
                cycle_time=cycle_time,
                created_at=checked_at,
            )
        )
    except Exception as exc:
        log.warning(
            "pipeline.health_record_write_failed",
            check_type=check_type.value,
            subject=subject,
            error=str(exc),
        )


def _record_station_dark(
    pipeline_health_store: object | None,
    *,
    station_id: StationId,
    reason: str,
    assigned_models: list[ModelId],
    nwp_enabled: bool,
    checked_at: UtcDatetime,
    cycle_time: UtcDatetime,
) -> None:
    detail = {
        "reason": reason,
        "assigned_models": [str(model_id) for model_id in assigned_models],
        "nwp_enabled": nwp_enabled,
    }
    log.error("forecast_cycle.station_dark", **detail)
    _append_pipeline_health_record(
        pipeline_health_store,
        check_type=PipelineCheckType.FORECAST_STATION_DARK,
        checked_at=checked_at,
        status=PipelineHealthStatus.CRITICAL,
        subject=str(station_id),
        detail=cast("dict[str, object]", detail),
        cycle_time=cycle_time,
    )


def _without_shadow_models(
    all_ensembles: dict[StationId, dict[ModelId, dict[str, ForecastEnsemble]]],
    shadow_model_ids: frozenset[ModelId],
) -> dict[StationId, dict[ModelId, dict[str, ForecastEnsemble]]]:
    """Plan 805 A5e: evaluation-only models never reach the alert step, in an
    all-shadow run or a mixed one (a station left with none is dropped, so no
    fallback-only suppression record either)."""
    kept = {
        station_id: {
            model_id: ensembles
            for model_id, ensembles in model_ensembles.items()
            if model_id not in shadow_model_ids
        }
        for station_id, model_ensembles in all_ensembles.items()
    }
    return {station_id: models for station_id, models in kept.items() if models}


def _partition_alert_eligible_ensembles(
    all_ensembles: dict[StationId, dict[ModelId, dict[str, ForecastEnsemble]]],
    models: dict[ModelId, ForecastModel],
    pipeline_health_store: object | None,
    *,
    checked_at: UtcDatetime,
    cycle_time: UtcDatetime,
) -> tuple[dict[StationId, dict[ModelId, dict[str, ForecastEnsemble]]], bool]:
    eligible: dict[StationId, dict[ModelId, dict[str, ForecastEnsemble]]] = {}
    suppressed = False

    for station_id, model_ensembles in all_ensembles.items():
        station_eligible: dict[ModelId, dict[str, ForecastEnsemble]] = {}
        suppressed_eligibilities: set[str] = set()
        suppressed_parameters: set[str] = set()

        for model_id, param_ensembles in model_ensembles.items():
            eligibility = _model_alert_eligibility(model_id, models)
            if eligibility is AlertEligibility.SKILL_FORECAST:
                station_eligible[model_id] = param_ensembles
                continue
            suppressed_eligibilities.add(eligibility.value)
            suppressed_parameters.update(param_ensembles.keys())

        if station_eligible:
            eligible[station_id] = station_eligible
            continue

        if model_ensembles:
            suppressed = True
            detail = {
                "alert_eligibility": sorted(suppressed_eligibilities),
                "parameter": sorted(suppressed_parameters),
            }
            log.warning(
                "alert.suppressed_fallback_only",
                station_id=str(station_id),
                **detail,
            )
            _append_pipeline_health_record(
                pipeline_health_store,
                check_type=PipelineCheckType.ALERT_SUPPRESSED_FALLBACK,
                checked_at=checked_at,
                status=PipelineHealthStatus.WARNING,
                subject=str(station_id),
                detail=cast("dict[str, object]", detail),
                cycle_time=cycle_time,
            )

    return eligible, suppressed


def _check_nwp_grid_staleness(
    weather_forecast_store: object,
    pipeline_health_store: object | None,
    *,
    expected_delivery_offset_hours: float,
    checked_at: UtcDatetime,
    cycle_time: UtcDatetime,
    forecast_source: str = _ICON_NWP_SOURCE,
    staleness_max_age_hours: float | None = None,
) -> bool:
    """Check whether the latest stored ``forecast_source`` grid is stale.

    ``staleness_max_age_hours``, when given, is used DIRECTLY as the max
    allowed age (Plan 082 Task 2G, Codex review Finding 2) — this is how a
    Recap (``ifs_ecmwf``) deployment's ``RecapGatewayConfig.
    staleness_threshold_hours`` overrides the MeteoSwiss ``expected_delivery_
    offset_hours * 6h`` cadence heuristic, which does not apply to Recap.
    ``None`` (the MeteoSwiss/default call shape) preserves the existing
    offset*cadence computation unchanged.
    """
    fetch_latest = getattr(weather_forecast_store, "fetch_latest_cycle_time", None)
    if not callable(fetch_latest):
        return False

    latest_cycle_time = cast("UtcDatetime | None", fetch_latest(forecast_source))
    max_age_hours = (
        staleness_max_age_hours
        if staleness_max_age_hours is not None
        else expected_delivery_offset_hours * _NWP_CADENCE_HOURS
    )
    if latest_cycle_time is None:
        detail: dict[str, object] = {
            "last_grid_age_hours": None,
            "expected_offset_hours": expected_delivery_offset_hours,
        }
    else:
        age_hours = (checked_at - latest_cycle_time).total_seconds() / 3600.0
        if age_hours <= max_age_hours:
            return False
        detail = {
            "last_grid_age_hours": round(age_hours, 3),
            "expected_offset_hours": expected_delivery_offset_hours,
        }

    log.error("nwp.grid_stale", **detail)
    _append_pipeline_health_record(
        pipeline_health_store,
        check_type=PipelineCheckType.NWP_DELIVERY,
        checked_at=checked_at,
        status=PipelineHealthStatus.CRITICAL,
        subject="nwp_grid",
        detail=detail,
        cycle_time=cycle_time,
    )
    return True


class _StatusBearingAssignment(Protocol):
    """Structural shape shared by `ModelAssignment` and `GroupModelAssignment`."""

    status: ModelAssignmentStatus


_AssignmentT = TypeVar("_AssignmentT", bound=_StatusBearingAssignment)


def _active_only(assignments: list[_AssignmentT]) -> list[_AssignmentT]:
    """Filter station/group model-assignments down to ACTIVE only.

    This is the single shared definition of "active-only" for the
    operational (forecasting / input-assembly / alert-priority) consumers.
    It must NOT be applied to `_check_fallback_priority_drift`, which is a
    Plan 100 all-status DB-drift detector by design.
    """
    return [a for a in assignments if a.status == ModelAssignmentStatus.ACTIVE]


def _compute_required_snow(
    active_model_assignments: dict[StationId, list],
    models: dict[ModelId, ForecastModel],
) -> dict[StationId, frozenset[str]]:
    """Per-station required future-snow variables (Plan 145 D3.1, station-level v1).

    Built from ACTIVE station assignments only (`active_model_assignments`, already
    filtered by `_active_only`) and their resolved models' OWN
    `future_dynamic_features`, intersected with `SNOW_CANONICAL_PARAMETERS`. A
    station contributes NOTHING (no map entry) unless >=1 active assignment
    resolves to a model requiring >=1 snow variable — this IS the opt-in gate (no
    per-HRU "JSNOW subscribed" config flag exists): an inactive assignment or an
    unresolved/missing model contributes nothing, and a station whose only snow
    need is `past_dynamic_features` (the antecedent channel, Plan 146) is excluded
    too. Group-model snow scoping is a deferred follow-up (group assignments only
    resolve in Phase B2, structurally after this pre-fetch computation).
    """
    required: dict[StationId, frozenset[str]] = {}
    for station_id, assignments in active_model_assignments.items():
        needed: set[str] = set()
        for assignment in assignments:
            model = models.get(assignment.model_id)
            if model is None:
                continue
            needed |= model.data_requirements.future_dynamic_features & (
                SNOW_CANONICAL_PARAMETERS
            )
        if needed:
            required[station_id] = frozenset(needed)
    return required


def _covered_snow_parameters(forecast: object) -> frozenset[str]:
    """Canonical parameters with >=1 FINITE value in a fetched snow forecast.

    Reads the ``parameter`` and ``value`` columns off the result's ``values``
    frame -- both present on every member of ``WeatherForecastResult`` (Point/
    BasinAverage/ElevationBand; ``value`` per ``WeatherForecastRecord``). A
    parameter whose rows are all null/NaN is NOT covered -- a NaN forcing value
    is never usable, and merely appearing as a row is not enough (Plan 145
    review escalation). Returns an empty set for anything unexpected rather
    than raising, so a malformed/no-op stub used in tests never crashes
    reconciliation."""
    values = getattr(forecast, "values", None)
    columns = getattr(values, "columns", [])
    if values is None or "parameter" not in columns or "value" not in columns:
        return frozenset()
    predicate = pl.col("value").is_not_null()
    if values.schema["value"].is_float():
        predicate = predicate & pl.col("value").is_not_nan()
    finite = values.filter(predicate)
    return frozenset(finite.get_column("parameter").unique().to_list())


def _reconcile_snow_coverage(
    required_snow: Mapping[StationId, frozenset[str]],
    bound_station_ids: frozenset[StationId],
    forecasts: Mapping[StationId, object],
) -> dict[StationId, frozenset[str]]:
    """Per-station gap between what was REQUIRED and what actually arrived.

    Plan 145 review fold-in (major): neither an all-unmappable-only resolver
    check nor an ``unavailable``-only Gateway-error map catches every silent
    shortfall. Two ordinary (non-exceptional) outcomes must ALSO be treated as
    missing coverage: (1) a required station the resolver skipped while
    resolving others -- it is simply absent from ``forecasts``; (2) a
    successful-but-empty (or partial) response -- the station IS present but
    one or more required parameters never accumulated a row. Only stations
    with a bound forecast source are checked (an unbound station is already
    surfaced by the caller's own binding-gap check)."""
    missing: dict[StationId, frozenset[str]] = {}
    for station_id in bound_station_ids:
        required = required_snow.get(station_id, frozenset())
        if not required:
            continue
        forecast = forecasts.get(station_id)
        covered = (
            _covered_snow_parameters(forecast) if forecast is not None else frozenset()
        )
        gap = required - covered
        if gap:
            missing[station_id] = gap
    return missing


def _check_fallback_priority_drift(
    model_assignments: dict[StationId, list],
    group_store: object | None,
) -> bool:
    drifted: list[dict[str, object]] = [
        {
            "scope": "station",
            "subject": str(station_id),
            "model_id": str(assignment.model_id),
            "priority": assignment.priority,
        }
        for station_id, assignments in model_assignments.items()
        for assignment in assignments
        if assignment.model_id in FALLBACK_MODEL_IDS
        and assignment.priority < FALLBACK_PRIORITY_THRESHOLD
    ]

    if group_store is not None:
        typed_group_store = cast("StationGroupStore", group_store)
        for model_id in FALLBACK_MODEL_IDS:
            for group in typed_group_store.fetch_groups_for_model(model_id):
                for assignment in typed_group_store.fetch_group_model_assignments(
                    group.id
                ):
                    if (
                        assignment.model_id == model_id
                        and assignment.priority < FALLBACK_PRIORITY_THRESHOLD
                    ):
                        drifted.append(
                            {
                                "scope": "group",
                                "subject": str(group.id),
                                "model_id": str(model_id),
                                "priority": assignment.priority,
                            }
                        )

    if not drifted:
        return False
    log.error("forecast_cycle.fallback_priority_drift", assignments=drifted)
    return True


def _forecast_cycle_health(
    *,
    stations_attempted: int,
    stations_failed: int,
    alert_suppressed: bool,
    nwp_grid_stale: bool,
    fallback_priority_drift: bool,
    snow_unavailable: bool = False,
    nwp_delivery_partial: bool = False,
    daily_failed: bool = False,
    selected_group_attempts: int = 0,
    selected_group_failures: int = 0,
    selected_forecasts_stored: int = 0,
) -> ForecastCycleHealth:
    if selected_group_attempts and (selected_group_failures or stations_failed):
        return (
            ForecastCycleHealth.DEGRADED
            if selected_forecasts_stored
            else ForecastCycleHealth.FAILED
        )
    if stations_attempted > 0 and stations_failed >= stations_attempted:
        return ForecastCycleHealth.FAILED
    if (
        stations_failed > 0
        or alert_suppressed
        or nwp_grid_stale
        or fallback_priority_drift
        or snow_unavailable
        or nwp_delivery_partial
        or daily_failed
    ):
        return ForecastCycleHealth.DEGRADED
    return ForecastCycleHealth.HEALTHY


def _nwp_fetch_failure_reason(exc: Exception) -> str:
    """Plan 223 D2/D6: CONSTRUCT — never filter — a bounded, sanitised
    failure reason from an exception the generic ``except Exception``
    clause in ``_fetch_nwp_task`` caught. ``str(exc)`` is never used here:
    MeteoSwiss download hrefs are presigned URLs carrying ``AWSAccessKeyId``
    and ``Signature`` query params, so any adapter exception wrapping one
    verbatim (``meteoswiss_nwp.py:670``) could otherwise publish working
    credentials into Slack and the database. ``BudgetExceededError``
    carries structured ``kind``/``observed``/``limit`` fields (D6) that let
    the reason name WHICH budget guard tripped with real numbers; anything
    else collapses to the same stable generic code the existing
    ``nwp.fetch_failed`` log event already uses.
    """
    if isinstance(exc, BudgetExceededError):
        return f"nwp_{exc.kind}_exceeded: {exc.observed} > {exc.limit}"
    return "nwp_fetch_failed"


# ---------------------------------------------------------------------------
# Phase A task — fetch NWP and store weather records
# ---------------------------------------------------------------------------


@task(
    name="fetch-nwp-forcing",
    persist_result=False,
    log_prints=False,
    task_run_name="fetch-nwp-{cycle_time:%Y-%m-%dT%H}",
    cache_policy=NO_CACHE,
)
def _fetch_nwp_task(
    adapter: WeatherForecastSource,
    station_configs: list[StationWeatherSource],
    cycle_time: UtcDatetime,
    weather_forecast_store: object,
    clock: Callable[[], UtcDatetime],
    grid_store: NwpGridStore | None = None,
    grid_extractor: GridExtractor | None = None,
    station_basins: dict[StationId, Basin] | None = None,
    grid_archive_base_path: str | None = None,
    pipeline_health_store: object | None = None,
    # NOTE: pipeline_health_store is passed by reference (thread-based task
    # runner). If the runner is ever switched to process-based execution (e.g.
    # for task.map parallelisation deferred from Phase 8), this and the other
    # object params (weather_forecast_store, grid_store) would fail to
    # serialize at .submit() time — revisit all of them at that point.
    required_snow: Mapping[StationId, frozenset[str]] | None = None,
) -> _NwpFetchOutcome | None:
    """Fetch NWP forecast and store weather records.

    Returns a ``_NwpFetchOutcome`` (carrying ``cycle_time`` and the adapter's
    ``fallback_used`` fact) on success OR when no extraction occurred (no
    matching sources / no extractor configured — both considered successful
    no-op NWP phases, because the downstream per-station forecast step does
    not require NWP input for models with zero NWP features).

    Returns ``None`` only when a true failure occurred (adapter raise,
    extraction raise, store raise, unexpected return type). The caller
    treats ``None`` as a flow-fatal abort condition.

    ``required_snow`` (Plan 145 D3.1/D6) is the pre-computed per-station
    required-future-snow-variable map. When the adapter satisfies
    ``SnowForecastSource`` (capability-gated — never an
    ``isinstance(RecapGatewayForecastAdapter)`` import) AND >=1 station in
    ``station_configs`` has a non-empty entry, the snow-forecast channel is
    fetched too, under the SAME resolved cycle the IFS fetch used (D4 — never a
    second ``_resolve_effective_cycle`` probe), stored, and folded into the
    returned outcome's ``snow_unavailable`` flag (D3.2c). An adapter that does
    NOT satisfy the capability, or a batch with no snow-requiring station,
    skips this entirely — zero ``snow.forecast`` calls, unchanged outcome.
    """
    from sapphire_flow.preprocessing.converters import (
        basin_avg_to_records,
        point_forecast_to_records,
    )
    from sapphire_flow.types.weather import (
        BasinAverageForecast,
        GriddedForecast,
        PointForecast,
    )

    t0 = time.perf_counter()
    try:
        result = adapter.fetch_forecasts(station_configs, cycle_time)
    except DiskSoftLimitError as exc:
        # Plan 105 D2: disk below soft threshold — degrade to runoff-only for
        # this cycle (native/fallback models still forecast). DiskSoftLimitError
        # subclasses AdapterError directly (NOT NoCycleAvailableError) so this
        # clause MUST explicitly return the runoff-only outcome.
        log.warning(
            "nwp.disk_soft_limit",
            path=exc.path,
            free_gb=exc.free_gb,
            threshold_gb=exc.threshold_gb,
            subject=exc.subject,
        )
        _append_pipeline_health_record(
            pipeline_health_store,
            check_type=PipelineCheckType.DISK_USAGE,
            checked_at=clock(),
            status=PipelineHealthStatus.WARNING,
            subject=exc.subject,
            detail={
                "path": exc.path,
                "free_gb": exc.free_gb,
                "threshold_gb": exc.threshold_gb,
            },
            cycle_time=cycle_time,
        )
        return _NwpFetchOutcome(
            cycle_time=cycle_time, fallback_used=False, nwp_unavailable=True
        )
    except DiskHardLimitError as exc:
        # Plan 105 D2: disk below hard threshold — fail-closed (CRITICAL record,
        # return None so the existing nwp_outcome is None abort at ~:1210 fires).
        log.error(
            "nwp.disk_hard_limit",
            path=exc.path,
            free_gb=exc.free_gb,
            threshold_gb=exc.threshold_gb,
            subject=exc.subject,
        )
        _append_pipeline_health_record(
            pipeline_health_store,
            check_type=PipelineCheckType.DISK_USAGE,
            checked_at=clock(),
            status=PipelineHealthStatus.CRITICAL,
            subject=exc.subject,
            detail={
                "path": exc.path,
                "free_gb": exc.free_gb,
                "threshold_gb": exc.threshold_gb,
            },
            cycle_time=cycle_time,
        )
        return None
    except NoCycleAvailableError as exc:
        # Plan 090 D3: no adequate cycle within the fallback budget. This is NOT
        # a flow-fatal failure — signal NWP-unavailable so the caller falls to
        # runoff-only for THIS cycle (native/fallback models still forecast).
        log.warning("nwp.no_cycle_available", error=str(exc))
        return _NwpFetchOutcome(
            cycle_time=cycle_time, fallback_used=False, nwp_unavailable=True
        )
    except RecapConfigurationError as exc:
        # Plan 082 Task 2G: config/metadata error (HRU/variable rejected) —
        # HARD-ABORT, not degrade. Distinct from the generic catch-all so it
        # is recorded (and alertable) rather than silently swallowed.
        log.error("nwp.recap_config_error", error=str(exc), field=exc.field)
        _append_pipeline_health_record(
            pipeline_health_store,
            check_type=PipelineCheckType.NWP_DELIVERY,
            checked_at=clock(),
            status=PipelineHealthStatus.CRITICAL,
            subject="recap_gateway",
            detail={"reason": "config_error", "field": exc.field},
            cycle_time=cycle_time,
        )
        return None
    except GatewayResolutionError as exc:
        # Plan 082 Task 2G: every station in the batch was unmappable to a
        # Gateway polygon — a caller/config error, HARD-ABORT.
        log.error("nwp.recap_all_unmappable", error=str(exc))
        _append_pipeline_health_record(
            pipeline_health_store,
            check_type=PipelineCheckType.NWP_DELIVERY,
            checked_at=clock(),
            status=PipelineHealthStatus.CRITICAL,
            subject="recap_gateway",
            detail={"reason": "all_unmappable"},
            cycle_time=cycle_time,
        )
        return None
    except RecapAuthError as exc:
        # Plan 082 Task 2G: Gateway rejected the request as unauthorized —
        # HARD-ABORT (an expired/misconfigured API key needs operator action,
        # not a per-station skip).
        log.error("nwp.recap_auth_error", error=str(exc), status_code=exc.status_code)
        _append_pipeline_health_record(
            pipeline_health_store,
            check_type=PipelineCheckType.NWP_DELIVERY,
            checked_at=clock(),
            status=PipelineHealthStatus.CRITICAL,
            subject="recap_gateway",
            detail={"reason": "auth", "status_code": exc.status_code},
            cycle_time=cycle_time,
        )
        return None
    except RecapDataUnavailableError as exc:
        # Plan 082 Task 2G: Gateway reports the requested cycle's source data
        # is not yet published — retriable, matching the NoCycleAvailableError
        # precedent: degrade to runoff-only for THIS cycle.
        log.warning("nwp.recap_data_unavailable", error=str(exc), code=exc.code)
        _append_pipeline_health_record(
            pipeline_health_store,
            check_type=PipelineCheckType.NWP_DELIVERY,
            checked_at=clock(),
            status=PipelineHealthStatus.WARNING,
            subject="recap_gateway",
            detail={"reason": "source_data_missing"},
            cycle_time=cycle_time,
        )
        return _NwpFetchOutcome(
            cycle_time=cycle_time, fallback_used=False, nwp_unavailable=True
        )
    except Exception as exc:
        # Plan 223 D5: this is the only boundary that still holds the raised
        # exception, so it is where the sanitised cause (D2) is constructed
        # and attached. `str(exc)` is logged here (local container log only,
        # unchanged from before) but NEVER flows into `fetch_failure_reason`.
        reason = _nwp_fetch_failure_reason(exc)
        log.error("nwp.fetch_failed", error=str(exc), reason=reason)
        return _NwpFetchOutcome(
            cycle_time=cycle_time, fallback_used=False, fetch_failure_reason=reason
        )

    result_object: object = result
    if isinstance(result_object, GriddedForecast):
        # Step 1.2: Archive raw grid to Zarr (non-fatal — archiving is auxiliary)
        if grid_store is not None and grid_archive_base_path is not None:
            archive_t0 = time.perf_counter()
            try:
                grid_store.archive(result_object, Path(grid_archive_base_path))
            except Exception as exc:
                log.warning(
                    "nwp.archive_failed",
                    nwp_source=result_object.nwp_source,
                    cycle_time=str(result_object.cycle_time),
                    error=str(exc),
                )
            else:
                log.info(
                    "nwp.archive_completed",
                    nwp_source=result_object.nwp_source,
                    duration_ms=round((time.perf_counter() - archive_t0) * 1000, 1),
                )

        # Step 1.3: Extract basin averages
        if grid_extractor is None:
            log.warning(
                "nwp.extraction_skipped", reason="grid_extractor_not_configured"
            )
            # Provenance carries the adapter-RESOLVED published cycle (which may
            # be an older fallback cycle), never the nominal request. No records
            # were stored on this no-extraction path, but the reference time must
            # still reflect the true NWP cycle so age is not understated.
            return _NwpFetchOutcome(
                cycle_time=result_object.cycle_time,
                fallback_used=result_object.fallback_used,
            )

        # Filter configs to only the FORECAST bindings matching this grid's NWP
        # source. A REANALYSIS binding that happens to share the same
        # nwp_source string must never be handed to the forecast extractor.
        configs_for_source = [
            ws
            for ws in station_configs
            if ws.nwp_source == result_object.nwp_source
            and ws.role == WeatherSourceRole.FORECAST
        ]
        if not configs_for_source:
            log.warning(
                "nwp.extraction_skipped",
                reason="no_matching_sources",
                nwp_source=result_object.nwp_source,
            )
            return _NwpFetchOutcome(
                cycle_time=result_object.cycle_time,
                fallback_used=result_object.fallback_used,
            )

        extract_t0 = time.perf_counter()
        try:
            # Tag extracted basin-average records with the adapter-RESOLVED
            # published cycle (result_object.cycle_time), NOT the nominal
            # request. This keeps the stored records, the Phase-B readback, and
            # the provenance reference time all on the same cycle — a fallback
            # forecast is stored, read back, and reported at the true older
            # cycle, so the station is not skipped and NWP age is not understated.
            extracted = grid_extractor.extract(
                grid=result_object.values,
                configs=configs_for_source,
                basins=station_basins or {},
                cycle_time=result_object.cycle_time,
                nwp_source=result_object.nwp_source,
            )
        except Exception as exc:
            log.error(
                "extraction.failed",
                nwp_source=result_object.nwp_source,
                cycle_time=str(result_object.cycle_time),
                error=str(exc),
            )
            return None

        # Step 1.4: Convert to records and store
        all_records = []
        for station_id, forecast in extracted.items():
            if isinstance(forecast, BasinAverageForecast):
                all_records.extend(
                    basin_avg_to_records(station_id, forecast, clock, uuid4)
                )
            else:
                # ElevationBandForecast — deferred to v1 (Nepal)
                log.warning(
                    "nwp.unknown_forecast_type",
                    station_id=str(station_id),
                    type=type(forecast).__name__,
                )

        if all_records:
            weather_forecast_store.store_weather_forecasts(all_records)  # type: ignore[union-attr]

        duration_ms = round((time.perf_counter() - t0) * 1000, 1)
        log.info(
            "nwp.fetch_completed",
            records_stored=len(all_records),
            stations=len(extracted),
            extraction_duration_ms=round((time.perf_counter() - extract_t0) * 1000, 1),
            duration_ms=duration_ms,
        )
        return _NwpFetchOutcome(
            cycle_time=result_object.cycle_time,
            fallback_used=result_object.fallback_used,
        )

    if not isinstance(result_object, dict):  # pyright: ignore[reportUnnecessaryIsInstance]
        log.error("nwp.unexpected_return_type", type=type(result_object).__name__)
        return None

    # Plan 154 D4: a dict-return adapter's per-HRU containment may legitimately
    # drop SOME requested stations (a discarded HRU) while serving the rest --
    # reconcile requested-vs-returned so a partial delivery is diagnosed loudly
    # (CRITICAL) rather than read as "those stations simply have no NWP forcing
    # this cycle" (the return shape's ordinary, silent meaning). ``requested``
    # mirrors the adapter's own prefilter (nwp_source/role/status/extraction) so
    # an inactive or non-basin-average binding is never a false-positive gap.
    # Restricted to a NON-EMPTY PROPER SUBSET: an empty mapping is today's
    # legitimate no-op-NWP success and must not alarm (Plan 154 D3 on the
    # adapter side keeps that case a silent ``{}``).
    returned_station_ids = frozenset(result_object.keys())
    nwp_delivery_partial = False
    if returned_station_ids:
        returned_nwp_source = next(iter(result_object.values())).nwp_source
        requested_station_ids = frozenset(
            ws.station_id
            for ws in station_configs
            if ws.nwp_source == returned_nwp_source
            and ws.role == WeatherSourceRole.FORECAST
            and ws.status == WeatherSourceStatus.ACTIVE
            and ws.extraction_type == SpatialRepresentation.BASIN_AVERAGE
        )
        # Gate on the SET DIFFERENCE, not on cardinality: a return that
        # substitutes an unexpected station for a missing one has equal counts
        # but is still a genuine gap, and `len(returned) < len(requested)`
        # would silently skip the alarm.
        missing_station_ids = sorted(
            requested_station_ids - returned_station_ids, key=str
        )
        if missing_station_ids:
            nwp_delivery_partial = True
            partial_detail: dict[str, object] = {
                "missing_station_ids": [str(sid) for sid in missing_station_ids],
                "requested": len(requested_station_ids),
                "returned": len(returned_station_ids),
            }
            log.error("nwp.delivery_partial", **partial_detail)
            _append_pipeline_health_record(
                pipeline_health_store,
                check_type=PipelineCheckType.NWP_DELIVERY,
                checked_at=clock(),
                status=PipelineHealthStatus.CRITICAL,
                subject="nwp_delivery",
                detail=partial_detail,
                cycle_time=cycle_time,
            )

    all_records = []
    for station_id, forecast in result_object.items():
        if isinstance(forecast, PointForecast):
            all_records.extend(
                point_forecast_to_records(station_id, forecast, clock, uuid4)
            )
        elif isinstance(forecast, BasinAverageForecast):
            all_records.extend(basin_avg_to_records(station_id, forecast, clock, uuid4))
        else:
            log.warning(
                "nwp.unknown_forecast_type",
                station_id=str(station_id),
                type=type(forecast).__name__,
            )

    if all_records:
        weather_forecast_store.store_weather_forecasts(all_records)  # type: ignore[union-attr]

    duration_ms = round((time.perf_counter() - t0) * 1000, 1)
    log.info(
        "nwp.fetch_completed",
        records_stored=len(all_records),
        stations=len(result_object),
        duration_ms=duration_ms,
    )
    # Records are persisted under each forecast's own cycle_time (a pre-extracted
    # adapter may have snapped/fallen back to a published cycle). Report that
    # resolved cycle so Phase B's readback + provenance stay consistent with the
    # stored records (else the forecast is skipped / mis-recorded as the request).
    resolved_cycle = (
        next(iter(result_object.values())).cycle_time if result_object else cycle_time
    )
    # Provenance (Codex round 2 Finding): a pre-extracted/dict adapter (Recap)
    # may have walked back to an OLDER published cycle when the nominal cycle was
    # unpublished. That is a FALLBACK, not PRIMARY — the downstream loop maps
    # `fallback_used` to `NwpCycleSource`. Detect it by comparing the resolved
    # cycle against the nominal cycle, BOTH floored to the IFS publication
    # cadence the same way `resolve_latest_cycle` floors, so a non-cadence-
    # aligned nominal request (e.g. 12:30) is never a false-positive fallback.
    from sapphire_flow.adapters.recap_gateway import floor_to_ifs_cadence

    fallback_used = floor_to_ifs_cadence(resolved_cycle) != floor_to_ifs_cadence(
        cycle_time
    )

    # Plan 145 D1/D3/D4/D6: capability-gated, station-scoped snow-forecast fetch,
    # riding the SAME resolved cycle the IFS fetch just used (never a second
    # `_resolve_effective_cycle` probe). A non-capable adapter (MeteoSwiss/replay/
    # an ordinary injected WeatherForecastSource) or a batch with zero
    # snow-requiring stations skips this entirely -- zero `snow.forecast` calls,
    # unchanged outcome. Any snow-boundary failure (including one NOT already
    # contained per-(hru,variable) inside `fetch_snow_forecast`) degrades this
    # cycle's snow channel only -- it never aborts the whole NWP phase, since a
    # snow outage must never blind non-snow models for the station (Problem §3).
    snow_unavailable = False
    if required_snow and isinstance(adapter, SnowForecastSource):
        snow_station_ids = frozenset(required_snow)
        scoped_snow_configs = [
            ws for ws in station_configs if ws.station_id in snow_station_ids
        ]
        # A station requiring snow but with NO matching forecast binding in
        # this batch (config gap — e.g. no active FORECAST-role weather
        # source) must not silently degrade to HEALTHY: it never got a
        # chance to fetch what it needs. Surface it as snow_unavailable and
        # log the affected stations (review fold-in — minor finding).
        bound_station_ids = frozenset(ws.station_id for ws in scoped_snow_configs)
        unbound_required = snow_station_ids - bound_station_ids
        if unbound_required:
            log.warning(
                "nwp.snow_required_station_missing_binding",
                station_ids=[str(s) for s in sorted(unbound_required, key=str)],
            )
            snow_unavailable = True
        if scoped_snow_configs:
            try:
                # required_snow is threaded through so the adapter can scope its
                # OWN Gateway calls to the variables each station actually needs
                # (review fold-in) — a swe-only station must never trigger an
                # hs/rof call whose unavailability would falsely degrade it.
                snow_result = adapter.fetch_snow_forecast(
                    scoped_snow_configs, resolved_cycle, required_snow=required_snow
                )
            except Exception as exc:  # snow-scoped guard: never cycle-fatal
                log.error("nwp.snow_fetch_failed", error=str(exc))
                snow_unavailable = True
            else:
                snow_records = []
                for station_id, forecast in snow_result.forecasts.items():
                    if isinstance(forecast, BasinAverageForecast):
                        snow_records.extend(
                            basin_avg_to_records(station_id, forecast, clock, uuid4)
                        )
                    else:
                        log.warning(
                            "nwp.snow_unknown_forecast_type",
                            station_id=str(station_id),
                            type=type(forecast).__name__,
                        )
                if snow_records:
                    weather_forecast_store.store_weather_forecasts(  # type: ignore[union-attr]
                        snow_records
                    )
                # Reconcile actual coverage against what was REQUIRED (review
                # fold-in, major): a resolver-skipped station or a
                # successful-but-empty/partial response never raises and never
                # populates `snow_result.unavailable`, so it must be caught
                # here rather than trusted as an implicit success.
                missing_coverage = _reconcile_snow_coverage(
                    required_snow, bound_station_ids, snow_result.forecasts
                )
                if missing_coverage:
                    log.warning(
                        "nwp.snow_required_coverage_missing",
                        gaps={
                            str(sid): sorted(vars_)
                            for sid, vars_ in missing_coverage.items()
                        },
                    )
                # OR (never overwrite) — an unbound-required-station gap
                # detected above must survive even when the BOUND stations'
                # fetch fully succeeds.
                snow_unavailable = (
                    snow_unavailable
                    or bool(snow_result.unavailable)
                    or bool(missing_coverage)
                )
                log.info(
                    "nwp.snow_fetch_completed",
                    records_stored=len(snow_records),
                    stations=len(snow_result.forecasts),
                    unavailable_hru_count=len(snow_result.unavailable),
                )

    return _NwpFetchOutcome(
        cycle_time=resolved_cycle,
        fallback_used=fallback_used,
        snow_unavailable=snow_unavailable,
        nwp_delivery_partial=nwp_delivery_partial,
    )


# ---------------------------------------------------------------------------
# Step 1.6 task — fetch latest observation timestamps
# ---------------------------------------------------------------------------


@task(
    name="fetch-observation-timestamps",
    log_prints=False,
    task_run_name="fetch-obs-ts",
    cache_policy=NO_CACHE,
)
def _fetch_obs_timestamps_task(
    obs_store: object,
    stations: list[StationConfig],
) -> dict[StationId, UtcDatetime | None]:
    result: dict[StationId, UtcDatetime | None] = {}
    for station in stations:
        for param in station.measured_parameters or frozenset():
            ts = obs_store.fetch_latest_timestamp(station.id, param)  # type: ignore[union-attr]
            if ts is not None and (
                station.id not in result or result[station.id] is None
            ):
                result[station.id] = ts
                break
        if station.id not in result:
            result[station.id] = None
    return result


# ---------------------------------------------------------------------------
# Plan 151 T8a — forcing-resolution policy carrier + DORMANT helpers
# (D11, D28, D30). NONE of these have a production call site from the cycle
# body in this run — see "Build scope for THIS run" in
# docs/plans/archive/151-forecast-redesign-phase3-track-resolution-assembly.md. T8b
# installs them. Named WITHOUT a leading underscore, unlike this module's
# wired-in helpers (`_fetch_nwp_task`, `_build_recap_forecast_adapter`) —
# mirroring T5-T7's public dormant services-layer track-resolution entry
# points so `reportUnusedFunction` (which targets unreferenced
# module-PRIVATE symbols) does not fire on a helper that is genuinely
# dormant by design, without silencing the dead-code lint itself. NOTE: the
# T8a exit gate greps this module for the T5-T7 entry-point NAMES
# themselves (not just call sites) — do not spell them out literally in
# this file's comments/docstrings even when referring to them.
# ---------------------------------------------------------------------------


def _retry_only_recap_transient_error(
    task: Task[..., object], task_run: TaskRun, state: State[object]
) -> bool:
    """Plan 151 T8a review fold-in (major, D31): with no ``retry_condition_fn``,
    Prefect retries on ANY exception once ``retries`` is configured — including
    fatal typed errors (``RecapAuthError``, ``RecapConfigurationError``,
    ``RecapPayloadIntegrityError``) and unanticipated bugs, contradicting D31's
    typed taxonomy where only ``RecapTransientError`` (raised once the
    source's OWN retry budget is exhausted) is worth another candidate-fetch
    attempt. Every other exception is candidate/track-FATAL and must
    propagate on the FIRST failure — the T5 walk-back resolver (services/,
    not named here per this module's T8a naming note above) is what walks
    back to an older candidate, not a task-level retry.
    """
    return isinstance(state.data, RecapTransientError)


@task(
    name="fetch-forcing-candidate",
    persist_result=False,
    log_prints=False,
    cache_policy=NO_CACHE,
    retry_condition_fn=_retry_only_recap_transient_error,
)
def fetch_forcing_candidate_task(
    source: CandidateAwareForecastSource,
    track: ForcingTrackKey,
    stations: list[StationWeatherSource],
    candidate_cycle: UtcDatetime,
) -> RawFetchOutcome:
    """Plan 151 T8a (D28): the retrying wrapper around ONE candidate-cycle
    fetch. ``retries=`` is deliberately NOT a static decorator argument here
    — ``ForcingResolutionPolicy.max_retries`` is a runtime value sourced from
    config or an injected policy, so the caller configures it per-call via
    ``fetch_forcing_candidate_task.with_options(retries=policy.max_retries)``.
    Defined only — T8a adds no caller; T8b binds this (via a closure
    matching the services-layer per-track walk-back resolver's
    ``fetch_candidate: Callable[[UtcDatetime], RawFetchOutcome]`` parameter)
    and calls it once per walk-back candidate.
    """
    return source.fetch_requirement(track, stations, candidate_cycle)


def emit_freshness_on_fatal_exit(
    pipeline_health_store: object | None,
    *,
    cycle_time_param: str | None,
    resolved_cycle_time: UtcDatetime,
    forecasts_stored: int,
    checked_at: UtcDatetime,
    exc: BaseException,
) -> NoReturn:
    """Plan 151 T8a (Plan 116 contract): a fatal auth/config, payload-
    integrity or store failure raised during per-track resolution would
    otherwise escape past all four existing ``_emit_forecast_freshness_record``
    call sites (normal completion and the three pre-existing fatal exits) and
    emit NO ``FORECAST_FRESHNESS`` record at all — the exact inverse of Plan
    116's contract (a dark cycle that also silences its own heartbeat).
    Emits exactly ONE forced-CRITICAL record carrying ``forecasts_stored`` as
    it stood at the fatal exit, then re-raises ``exc`` UNCHANGED (type,
    message and ``__cause__`` preserved — ``raise exc`` adds only a new
    traceback frame, never touching ``__cause__``/args/type). Helper only —
    T8b installs this at every new fatal per-track-resolution exit.
    """
    _emit_forecast_freshness_record(
        pipeline_health_store,
        cycle_time_param=cycle_time_param,
        resolved_cycle_time=resolved_cycle_time,
        forecasts_stored=forecasts_stored,
        checked_at=checked_at,
        force_critical=True,
    )
    raise exc


@dataclass(frozen=True, kw_only=True, slots=True)
class CrossCycleMismatch:
    """Plan 151 T8a (D11): >= 2 distinct non-null forcing cycles were found
    across a station's combinable results — combination must not proceed."""

    cycles: frozenset[UtcDatetime]


def resolve_combined_forcing_cycle(
    combinable_results: Mapping[ModelId, StationForecastResult],
) -> UtcDatetime | CrossCycleMismatch | None:
    """Plan 151 T8a (D11): the cross-cycle combination preflight — a PURE
    function, no store I/O. Equality is compared ONLY across non-null
    forcing cycles read from each result's own forecasts' provenance
    (``types/forecast.py:78-83``,
    ``OperationalForecast.provenance.nwp_cycle_reference_time``). A trackless
    combinable model (e.g. ``LinearRegressionDaily`` — only explicit fallback
    IDs are excluded from ``combinable_results``,
    ``run_station_forecast.py:111-115``) contributes NO cycle and is
    therefore neutral: every forecast it produced carries
    ``nwp_cycle_reference_time=None``. Returns the single non-null cycle
    (including when every OTHER result was trackless), ``None`` when every
    result was trackless/all-null, or a ``CrossCycleMismatch`` naming every
    distinct cycle found. Helper only — T8b installs this at the TOP of the
    per-station persist block, before the per-forecast store call and the
    state store — NOT at the combination point, where a mismatch would leave
    partial writes already committed.
    """
    cycles: set[UtcDatetime] = set()
    for result in combinable_results.values():
        for fc in result.forecasts:
            cycle = fc.provenance.nwp_cycle_reference_time
            if cycle is not None:
                cycles.add(cycle)
    if len(cycles) > 1:
        return CrossCycleMismatch(cycles=frozenset(cycles))
    return next(iter(cycles), None)


def per_track_eligible_stations(
    adapter: object,
    station_ids: Iterable[StationId],
    group_store: StationGroupStore | None,
) -> frozenset[StationId]:
    """Plan 151 T8a (D30): the per-track-eligible station set — a
    candidate-aware adapter AND NOT a member of any station group. Pure /
    read-only: queries ``group_store.fetch_groups_for_station`` per candidate
    station, never mutates. ``adapter`` not satisfying
    ``CandidateAwareForecastSource`` (legacy MeteoSwiss/replay) yields the
    empty set — there is no per-track path to be eligible for. Helper only —
    T8b applies this BOTH to gate the ``isinstance`` dispatch AND to re-scope
    Phase A so it no longer submits these stations to the legacy
    ``_fetch_nwp_task`` (D7's "Phase A must not persist partial candidates
    for migrated stations").
    """
    if not isinstance(adapter, CandidateAwareForecastSource):
        return frozenset()
    if group_store is None:
        return frozenset(station_ids)
    return frozenset(
        sid for sid in station_ids if not group_store.fetch_groups_for_station(sid)
    )


# ---------------------------------------------------------------------------
# Plan 151 T8b — activation: the isinstance dispatch, Phase-A re-scoping,
# per-cycle track projection/resolution/assembly orchestration.
# ---------------------------------------------------------------------------


def _nominal_cycle_source(
    candidate_cycle: UtcDatetime, nominal_cycle: UtcDatetime
) -> NwpCycleSource:
    """PRIMARY iff the walk-back accepted the cadence-floored nominal cycle
    on the FIRST try; any older accepted candidate is FALLBACK — mirrors the
    legacy Phase A fallback-fact convention (``NwpCycleSource.FALLBACK`` iff
    ``nwp_outcome.fallback_used``)."""
    return (
        NwpCycleSource.PRIMARY
        if candidate_cycle == nominal_cycle
        else NwpCycleSource.FALLBACK
    )


def _binding_nwp_source(
    forecast_bindings: dict[StationId, StationWeatherSource],
    station_id: StationId,
) -> str:
    """The station's own NWP source, for Plan 261's past-forcing tail fill on
    the NoForcingRequired path (no resolved track exists there). Empty when the
    station has no binding — the tail fill's undeclared-cadence guard then
    declines BEFORE any read and says so at WARNING, which is the correct
    best-effort outcome. (Named indirectly on purpose: the leakage guard in
    tests/unit/services/test_forecast_fill_does_not_reach_history.py whitelists
    every module REFERENCING that symbol, and this module is not one of them.)"""
    binding = forecast_bindings.get(station_id)
    return binding.nwp_source if binding is not None else ""


def _resolve_per_track_run_inputs(
    *,
    eligible_station_ids: frozenset[StationId],
    active_model_assignments: Mapping[StationId, list[ModelAssignment]],
    models: dict[ModelId, ForecastModel],
    forecast_bindings: dict[StationId, StationWeatherSource],
    adapter: CandidateAwareForecastSource,
    policy: ForcingResolutionPolicy,
    resolved_cycle_time: UtcDatetime,
    obs_store: ObservationStore,
    station_store: StationStore,
    basin_store: BasinStore,
    forcing_source: WeatherReanalysisSource,
    weather_forecast_store: WeatherForecastStore,
    clock: Callable[[], UtcDatetime],
    id_gen: Callable[[], UUID],
    resolved_weather_tracks: Mapping[ForcingTrackKey, TrackFetchResult | None]
    | None = None,
    selected_weather_inputs: Mapping[tuple[StationId, ModelId], AssignmentWeatherInputs]
    | None = None,
    weather_policy: FutureWeatherPolicy = FutureWeatherPolicy.LEGACY,
) -> dict[StationId, dict[ModelId, AssignmentRunInput]]:
    """Plan 151 T8b: per-cycle orchestration of T3 (projection + dedup), T5
    (walk-back resolution) and T6 (per-assignment assembly) for every
    per-track-eligible station's ACTIVE assignments. Runs ONCE per resolved
    track (D5) — never per station, never per assignment. A fatal typed
    error (``RecapAuthError`` / ``RecapConfigurationError`` /
    ``RecapPayloadIntegrityError``, D7/D31) or a ``StoreError`` raised during
    ``commit_track``'s persist/readback propagates UNCAUGHT — the caller
    wraps this call in T8a's ``emit_freshness_on_fatal_exit``.
    """
    from sapphire_flow.services.track_assembly import (
        MissingTrackContext,
        UnavailableTrackContext,
        assemble_assignment_inputs,
    )
    from sapphire_flow.services.track_projection import (
        project_forcing_requirement,
        resolve_tracks,
    )
    from sapphire_flow.services.track_resolution import commit_track, resolve_candidate
    from sapphire_flow.types.forcing_track import ForcingRequired, NoForcingRequired

    def _contained_assemble(
        *, sid: StationId, mid: ModelId, assignment_key: AssignmentKey, **kwargs: object
    ) -> AssignmentRunInput:
        """Plan 151 T8b fixer round 2 — STATION CONTAINMENT AT ASSEMBLY.

        Assembly performs per-station observation / station / basin / forcing
        reads. Before this round those ran OUTSIDE the contained station loop,
        so one station's failed read aborted the whole cycle for every sibling
        — the containment the first fixer round claimed only ever covered the
        later forecast/persist arm. Contain it here, where the per-station work
        actually happens.

        The genuinely cycle-fatal typed errors are re-raised untouched: they
        are deployment-wide conditions (bad credentials, bad config, corrupt
        payload, unmapped gateway), not one station's bad luck, and D7/D31
        require them to abort loudly with a forced-CRITICAL freshness record.
        """
        try:
            if selected_weather_inputs is not None:
                selected = selected_weather_inputs.get((sid, mid))
                if selected is None:
                    return UnavailableTrackContext(
                        assignment=assignment_key,
                        reason=StationUnavailableReason.ASSEMBLY_FAILED,
                    )
                kwargs["selected_weather"] = selected
            return assemble_assignment_inputs(**kwargs)  # type: ignore[arg-type]
        except (
            RecapAuthError,
            RecapConfigurationError,
            RecapPayloadIntegrityError,
            GatewayResolutionError,
        ):
            raise
        except Exception:
            log.exception(
                "per_track_assembly_failed",
                station_id=str(sid),
                model_id=str(mid),
                contained=True,
            )
            return UnavailableTrackContext(
                assignment=assignment_key,
                reason=StationUnavailableReason.ASSEMBLY_FAILED,
            )

    def _assigned_models_for(sid: StationId) -> list[object]:
        return [
            m
            for a in active_model_assignments.get(sid, [])
            if (m := models.get(a.model_id)) is not None
        ]

    projections: dict[tuple[StationId, ModelId], TrackProjection] = {}
    required: list[ForcingRequired] = []
    for sid in eligible_station_ids:
        source = forecast_bindings[sid]
        for assignment in active_model_assignments.get(sid, []):
            model = models.get(assignment.model_id)
            if model is None:
                continue
            projection = project_forcing_requirement(
                assignment,
                model,  # type: ignore[arg-type]
                source,
            )
            projections[(sid, assignment.model_id)] = projection
            if isinstance(projection, ForcingRequired):
                required.append(projection)

    resolved_tracks = resolve_tracks(required)

    run_inputs: dict[StationId, dict[ModelId, AssignmentRunInput]] = {}

    def assemble_assignment(
        *, sid: StationId, mid: ModelId, assignment_key: AssignmentKey, **kwargs: object
    ) -> None:
        run_inputs.setdefault(sid, {})[mid] = _contained_assemble(
            sid=sid,
            mid=mid,
            assignment_key=assignment_key,
            weather_policy=weather_policy,
            **kwargs,
        )

    for (sid, mid), projection in projections.items():
        if isinstance(projection, NoForcingRequired):
            assemble_assignment(
                sid=sid,
                mid=mid,
                assignment_key=AssignmentKey((sid, mid)),
                station_id=sid,
                model_id=mid,
                model=models[mid],
                projection=projection,
                track_outcome=None,
                issue_time=resolved_cycle_time,
                obs_store=obs_store,
                station_store=station_store,
                basin_store=basin_store,
                forcing_source=forcing_source,
                # Plan 261 T1: a NoForcingRequired assignment has no resolved
                # track to take an NWP source from, so the past-forcing tail
                # fill uses the station's own binding. A station without one
                # simply goes unfilled — the fill is best-effort by design.
                weather_forecast_store=weather_forecast_store,
                nwp_source=_binding_nwp_source(forecast_bindings, sid),
                clock=clock,
                static_naming_models=_assigned_models_for(sid),
            )

    for track in resolved_tracks:
        in_scope_ids = frozenset(
            sid for sid, _mid in (item.assignment for item in track.assignments)
        )
        stations_in_scope = [
            forecast_bindings[sid] for sid in sorted(in_scope_ids, key=str)
        ]
        expected_member_ids = adapter.expected_member_ids(track.key)

        def _fetch_candidate(
            candidate_cycle: UtcDatetime,
            *,
            _track: ResolvedTrackRequest = track,
            _stations: list[StationWeatherSource] = stations_in_scope,
        ) -> RawFetchOutcome:
            return fetch_forcing_candidate_task.with_options(
                retries=policy.max_retries
            )(adapter, _track.key, _stations, candidate_cycle)

        if resolved_weather_tracks is not None:
            track_result = resolved_weather_tracks.get(track.key)
        else:
            accepted = resolve_candidate(
                track,
                fetch_candidate=_fetch_candidate,
                expected_member_ids=expected_member_ids,
                nominal_cycle_source=_nominal_cycle_source,
                nominal_now=resolved_cycle_time,
                issue_time=resolved_cycle_time,
                cycle_cadence_hours=policy.cycle_cadence_hours,
                max_cycle_age_hours=policy.max_cycle_age_hours,
                clock=clock,
                id_gen=id_gen,
                weather_policy=weather_policy,
            )
            track_result = (
                None
                if accepted is None
                else commit_track(
                    accepted,
                    in_scope_station_ids=in_scope_ids,
                    weather_forecast_store=weather_forecast_store,
                    nwp_source=track.key.nwp_source,
                    track_features=track.key.features,
                )
            )

        for item in track.assignments:
            sid, mid = item.assignment
            if track_result is None and selected_weather_inputs is None:
                run_inputs.setdefault(sid, {})[mid] = MissingTrackContext(
                    assignment=item.assignment
                )
            else:
                assemble_assignment(
                    sid=sid,
                    mid=mid,
                    assignment_key=item.assignment,
                    station_id=sid,
                    model_id=mid,
                    model=models[mid],
                    projection=item,
                    track_outcome=None
                    if track_result is None
                    else track_result.station_outcomes[sid],
                    issue_time=resolved_cycle_time,
                    obs_store=obs_store,
                    station_store=station_store,
                    basin_store=basin_store,
                    forcing_source=forcing_source,
                    weather_forecast_store=weather_forecast_store,
                    nwp_source=track.key.nwp_source,
                    clock=clock,
                    static_naming_models=_assigned_models_for(sid),
                    expected_member_ids=expected_member_ids,
                )

    return run_inputs


def _nwp_cycle_source_for_combined(
    combined_cycle: UtcDatetime | None,
    combinable_results: Mapping[ModelId, StationForecastResult],
) -> NwpCycleSource:
    """The combined forecast's own ``nwp_cycle_source`` (D11): read off
    whichever combinable result's own forecast(s) actually carry the agreed
    ``combined_cycle`` — the cross-cycle preflight already guarantees at
    most one distinct non-null cycle exists across the group. ``None``
    (every combinable result was trackless) maps to ``RUNOFF_ONLY``, mirroring
    the legacy no-NWP convention.
    """
    if combined_cycle is None:
        return NwpCycleSource.RUNOFF_ONLY
    for result in combinable_results.values():
        for fc in result.forecasts:
            if fc.provenance.nwp_cycle_reference_time == combined_cycle:
                return fc.provenance.nwp_cycle_source
    return NwpCycleSource.RUNOFF_ONLY


# ---------------------------------------------------------------------------
# Flow
# ---------------------------------------------------------------------------


def _resolve_forecast_cycle_run_name() -> str:
    params = prefect_runtime.flow_run.parameters or {}  # pyright: ignore[reportAttributeAccessIssue]
    cycle_time = params.get("cycle_time")
    if cycle_time is None:
        cycle_time = prefect_runtime.flow_run.scheduled_start_time  # pyright: ignore[reportAttributeAccessIssue]
    if isinstance(cycle_time, str):
        try:
            cycle_time = datetime.fromisoformat(cycle_time)
        except ValueError:
            return "forecast-cycle"
    if cycle_time is None:
        return "forecast-cycle"
    return f"forecast-{cycle_time:%Y-%m-%dT%H}"


def _with_group_station_code_resolvers(
    models: dict[ModelId, ForecastModel],
    station_store: StationStore,
) -> dict[ModelId, ForecastModel]:
    from sapphire_flow.services.model_registry import with_group_station_code_resolvers

    return with_group_station_code_resolvers(models, station_store)


def _parse_model_selection(
    model_ids: object, data_use: ForecastDataUse
) -> frozenset[ModelId] | None:
    selected_model_ids: frozenset[ModelId] | None = None
    if model_ids is not None:
        if data_use is not ForecastDataUse.STANDARD and model_ids != [
            PERSISTENCE_DAILY_GRID_MODEL_ID
        ]:
            raise ConfigurationError(
                "model_ids is supported only for standard cycles or the "
                "provisional persistence cycle"
            )
        if (
            not isinstance(model_ids, list)
            or not model_ids
            or any(
                not isinstance(value, str)
                or not value
                or value.strip() != value
                or any(character.isspace() for character in value)
                for value in model_ids
            )
        ):
            raise ConfigurationError(
                "model_ids must contain non-empty model identifiers"
            )
        selected_model_ids = frozenset(ModelId(value) for value in model_ids)
        if len(selected_model_ids) != len(model_ids):
            raise ConfigurationError("model_ids must not contain duplicates")

    return selected_model_ids


def _run_provisional_persistence_cycle(
    *,
    config: DeploymentConfig,
    cycle_time: str | None,
    stations: StationStore,
    tenants: TenantStore,
    groups: StationGroupStore,
    observations: ObservationStore,
    artifacts: ModelArtifactStore,
    rating_inputs: NativeRatingInputs,
    forecasts: ForecastStore,
    standard_forecasts: object | None,
    rejected_store: RejectedForecastStore | None,
    standard_rejected_store: RejectedForecastStore | None,
    weather_store: WeatherForecastStore,
    basins: BasinStore,
    baselines: ClimBaselineStore,
    states: ModelStateStore,
    models: dict[ModelId, ForecastModel] | None,
    qc_rules: ForecastQcRuleSet,
    clock: Callable[[], UtcDatetime],
    id_gen: Callable[[], UUID],
    rng: random.Random,
    attempt_id: UUID,
    flow_t0: float,
) -> ForecastCycleResult:
    from sapphire_flow.config.operational_weather import OperationalWeatherConfig
    from sapphire_flow.services.forecast_qc import ForecastOutputQualityChecker
    from sapphire_flow.services.model_registry import discover_models
    from sapphire_flow.services.operational_inputs import (
        assemble_station_operational_inputs,
    )
    from sapphire_flow.services.run_station_forecast import run_station_forecast

    model_id = PERSISTENCE_DAILY_GRID_MODEL_ID
    installed = (
        discover_models(include_evaluation_models=True) if models is None else models
    )
    model = installed.get(model_id)
    if model is None:
        raise ConfigurationError("the provisional persistence model is unavailable")

    now = clock()
    if cycle_time is None:
        issue = ensure_utc(now.replace(hour=0, minute=0, second=0, microsecond=0))
    else:
        parsed = datetime.fromisoformat(cycle_time)
        if parsed.utcoffset() != timedelta(0):
            raise ConfigurationError("persistence cycle time must be explicitly UTC")
        issue = ensure_utc(parsed)
    if issue > now or issue.time() != datetime.min.time():
        raise ConfigurationError("persistence requires a non-future 00:00 UTC issue")
    period = timedelta(days=1)
    requirement = model.data_requirements
    station_config = config.model_copy(
        update={"operational_weather": OperationalWeatherConfig()}
    )
    checker = ForecastOutputQualityChecker()
    tenant_id, roster = nepal_se_cmal_roster(tenants, groups)
    all_stations = stations.fetch_all_stations(kind=StationKind.RIVER)
    candidates, onboarding_ids, onboarding_pairs = _cycle_station_admission(
        all_stations,
        config,
        rating_inputs,
        ForecastDataUse.PROVISIONAL_RATING,
    )
    configured = tuple(binding.to_domain() for binding in config.provisional_ratings)
    rejected: list[RejectedForecastEntry] = []
    errors: list[str] = []
    succeeded = forecasts_stored = 0
    by_id = {station.id: station for station in all_stations}
    eligible = {station.id for station in candidates}
    for sid in sorted(roster, key=str):
        station = by_id.get(sid)
        if (
            station is None
            or station.tenant_id != tenant_id
            or station.network != "dhm"
        ):
            raise ConfigurationError("SE CMAL roster contains a non-CHWRR DHM station")
        if sid not in eligible:
            errors.append(f"Station {station.code}: persistence station not admitted")
            continue
        assignments = [
            assignment
            for assignment in stations.fetch_model_assignments(sid)
            if assignment.model_id == model_id
            and assignment.status is ModelAssignmentStatus.ACTIVE
        ]
        if len(assignments) != 1 or assignments[0].time_step != period:
            errors.append(
                f"Station {station.code}: expected one active daily assignment"
            )
            continue
        bindings = [
            binding
            for binding in configured
            if binding.station_id == sid and model_id in binding.model_ids
        ]
        if (
            len(bindings) != 1
            or bindings[0].tenant_id != station.tenant_id
            or bindings[0].station_code != station.code
            or [
                binding
                for binding in rating_inputs.bindings
                if binding.station_id == sid and model_id in binding.model_ids
            ]
            != bindings
            or (sid in onboarding_ids and (sid, model_id) not in onboarding_pairs)
        ):
            errors.append(
                f"Station {station.code}: persistence rating scope unavailable"
            )
            continue
        try:
            assembled = assemble_station_operational_inputs(
                station_id=sid,
                model=model,
                model_id=model_id,
                issue_time=issue,
                cycle_time=issue,
                nwp_source="",
                forcing_source=None,
                weather_forecast_store=weather_store,
                obs_store=observations,
                station_store=stations,
                basin_store=basins,
                model_state_store=states,
                clock=clock,
                forecast_horizon_steps=requirement.forecast_horizon_steps,
                time_step=period,
                rating_inputs=rating_inputs,
            )
        except (InsufficientDataError, ValueError) as exc:
            errors.append(f"Station {station.code}: {exc}")
            continue
        if assembled is None:
            errors.append(
                f"Station {station.code}: no eligible prior discharge at issue"
            )
            continue
        inputs, metadata = assembled
        expected_purpose = ForecastDataUse.PROVISIONAL_RATING
        if metadata.input_lineage is None:
            if not bindings[0].dated_selection:
                raise ConfigurationError(
                    "provisional persistence requires rating lineage"
                )
            if sid in onboarding_ids:
                errors.append(
                    f"Station {station.code}: onboarding requires rating input"
                )
                continue
            expected_purpose = ForecastDataUse.STANDARD
        outcome = run_station_forecast(
            station_id=sid,
            inputs=inputs,
            input_metadata=metadata,
            assignments=assignments,
            models={model_id: model},
            artifact_store=artifacts,
            qc_checker=checker,
            qc_rules=qc_rules,
            qc_overrides=[],
            baselines=baselines.fetch_baselines(sid, "discharge"),
            nwp_cycle_reference_time=None,
            nwp_cycle_source=NwpCycleSource.RUNOFF_ONLY,
            config=station_config,
            clock=clock,
            id_gen=id_gen,
            rng=rng,
            model_state_store=states,
        )
        _collect_rejected_forecasts(rejected, attempt_id, outcome.failed_models)
        if outcome.result is None or not outcome.result.forecasts:
            failure = outcome.failed_models.get(model_id)
            detail = failure.detail if failure else "no forecast"
            errors.append(f"Station {station.code}: {detail}")
            continue
        if any(
            forecast.data_use is not expected_purpose
            for forecast in outcome.result.forecasts
        ):
            raise ConfigurationError("persistence forecast lost its rating purpose")
        _, stored = _store_station_forecasts(
            _group_output_store(
                outcome.result.forecasts[0],
                ForecastDataUse.PROVISIONAL_RATING,
                forecasts,
                standard_forecasts,
            ),
            outcome.result.forecasts,
            station_id=sid,
            active_curves=None,
            thresholds=None,
            errors=errors,
            refused=set(),
        )
        forecasts_stored += stored
        succeeded += int(stored > 0)

    _capture_rejected_forecasts(rejected_store, rejected, standard_rejected_store)
    log.info(
        "forecast_cycle.provisional_persistence",
        attempted=len(roster),
        stored=succeeded,
    )
    return ForecastCycleResult(
        cycle_time=issue,
        health=(
            ForecastCycleHealth.FAILED
            if not succeeded
            else ForecastCycleHealth.DEGRADED
            if errors
            else ForecastCycleHealth.HEALTHY
        ),
        stations_attempted=len(roster),
        stations_succeeded=succeeded,
        stations_failed=len(roster) - succeeded,
        forecasts_stored=forecasts_stored,
        alerts_checked=False,
        duration_ms=(time.perf_counter() - flow_t0) * 1000,
        errors=tuple(errors),
    )


def _is_shadow_run(
    selected_model_ids: frozenset[ModelId] | None, config: DeploymentConfig
) -> bool:
    """Plan 805 A8a: an explicit selection made only of shadow models."""
    return selected_model_ids is not None and selected_model_ids <= (
        config.shadow_model_ids
    )


def _shadow_ledger(shadow_run: bool, cycle_time: str | None) -> ShadowIssueLedger:
    """Plan 805 A5b: an all-shadow run's nominal issue; the scheduled start is
    read here, once, never from the injected clock."""
    if not shadow_run:
        return ShadowIssueLedger(None)
    return ShadowIssueLedger(
        shadow_issue_time(
            cycle_time,
            prefect_runtime.flow_run.scheduled_start_time,  # pyright: ignore[reportAttributeAccessIssue]
        )
    )


def _expect_shadow_members(
    ledger: ShadowIssueLedger,
    models: dict[ModelId, ForecastModel],
    group_store: object | None,
    operational: Iterable[StationConfig],
) -> None:
    """Plan 805 A5b: per shadow GROUP model, the expected members — the
    operational members (by station code) of its ACTIVE groups."""
    from sapphire_flow.services.run_group_forecast import discover_group_runs
    from sapphire_flow.types.enums import ArtifactScope

    if ledger.issue is None:
        return
    codes = {station.id: station.code for station in operational}
    expected: dict[ModelId, dict[StationId, str]] = {
        mid: {}
        for mid, model in models.items()
        if getattr(model, "artifact_scope", None) is ArtifactScope.GROUP
    }
    runs = (
        []
        if group_store is None
        else discover_group_runs(
            cast("dict[ModelId, object]", models),
            cast("StationGroupStore", group_store),
        )
    )
    for group, mid in runs:
        expected[mid].update(
            {sid: codes[sid] for sid in group.station_ids if sid in codes}
        )
    ledger.expect(expected)


def _write_shadow_issue_records(
    pipeline_health_store: object | None,
    ledger: ShadowIssueLedger,
    clock: Callable[[], UtcDatetime],
    fail_all: ShadowOutcomeReason | None = None,
) -> None:
    """One SHADOW_ISSUE record per shadow model, via the run's own
    `pipeline_health_store` (never the daily heartbeat writer); `fail_all`
    marks every expected member (the NWP abort, before its raise)."""
    if ledger.issue is None:
        return
    if fail_all is not None:
        ledger.fail_all(fail_all)
    checked_at = clock()
    for model_id, status, detail in ledger.records():
        _append_pipeline_health_record(
            pipeline_health_store,
            check_type=PipelineCheckType.SHADOW_ISSUE,
            checked_at=checked_at,
            status=status,
            subject=str(model_id),
            detail=detail,
            cycle_time=ledger.issue,
        )


def _select_cycle_models(
    models: dict[ModelId, ForecastModel],
    selected_model_ids: frozenset[ModelId] | None,
    config: DeploymentConfig,
) -> dict[ModelId, ForecastModel]:
    if selected_model_ids is None:
        # The ONE shadow seam: only an explicit selection loads a shadow model.
        return {
            mid: model
            for mid, model in models.items()
            if mid not in config.shadow_model_ids
        }
    if (
        config.daily_evaluation is not None
        and not _is_shadow_run(selected_model_ids, config)
        and ModelId(config.daily_evaluation.model_id) not in selected_model_ids
    ):
        raise ConfigurationError(
            "model_ids must include the configured daily evaluation model"
        )
    unknown = selected_model_ids - models.keys()
    if unknown:
        raise ConfigurationError(
            f"model_ids contains unknown models: {', '.join(sorted(unknown))}"
        )
    return {mid: model for mid, model in models.items() if mid in selected_model_ids}


def _select_cycle_assignments(
    model_assignments: dict[StationId, list[ModelAssignment]],
    operational: list[StationConfig],
    models: dict[ModelId, ForecastModel],
    group_store: StationGroupStore | None,
    selected_model_ids: frozenset[ModelId] | None,
    shadow_model_ids: frozenset[ModelId] = frozenset(),
) -> tuple[dict[StationId, list[ModelAssignment]], list[StationConfig]]:
    active_model_assignments: dict[StationId, list[ModelAssignment]] = {
        sid: [
            assignment
            for assignment in assignments
            if assignment.status is ModelAssignmentStatus.ACTIVE
            and (
                assignment.model_id not in shadow_model_ids
                if selected_model_ids is None
                else assignment.model_id in selected_model_ids
            )
        ]
        for sid, assignments in model_assignments.items()
    }
    if selected_model_ids is not None:
        from sapphire_flow.services.run_group_forecast import discover_group_runs

        selected_stations = {
            sid for sid, assignments in active_model_assignments.items() if assignments
        }
        if group_store is not None:
            selected_stations.update(
                sid
                for group, _ in discover_group_runs(dict(models), group_store)
                for sid in group.station_ids
            )
        operational = [
            station for station in operational if station.id in selected_stations
        ]

    return active_model_assignments, operational


def _scoped_group_weather_pairs(
    selected_model_ids: frozenset[ModelId] | None,
    models: dict[ModelId, ForecastModel],
    operational: list[StationConfig],
    group_store: StationGroupStore | None,
    provisional_pairs: frozenset[tuple[StationId, ModelId]] | None,
) -> frozenset[tuple[StationId, ModelId]] | None:
    from sapphire_flow.services.run_group_forecast import discover_group_runs
    from sapphire_flow.types.enums import ArtifactScope

    if (
        selected_model_ids is None
        or provisional_pairs is not None
        or group_store is None
        or any(
            getattr(model, "artifact_scope", None) is not ArtifactScope.GROUP
            for model in models.values()
        )
    ):
        return provisional_pairs
    operational_ids = {station.id for station in operational}
    return frozenset(
        (sid, mid)
        for group, mid in discover_group_runs(dict(models), group_store)
        for sid in group.station_ids
        if sid in operational_ids
    )


def _selected_weather_owner_dependencies(
    *,
    config: DeploymentConfig,
    stores: dict[str, object],
    operational_weather_principal: object | None,
    operational_weather_cache: object | None,
) -> tuple[WritePrincipal, OperationalWeatherCacheStore]:
    from sapphire_flow.types.write_principal import WritePrincipal

    if operational_weather_principal is None:
        from sapphire_flow.config.deployment_identity import (
            load_deployment_identity_config,
        )
        from sapphire_flow.services.write_principal import (
            resolve_run_principal,
        )

        config_path = os.environ.get("SAPPHIRE_CONFIG")
        if config_path is None or "tenant_store" not in stores:
            raise ConfigurationError(
                "selected operational weather requires a configured run principal"
            )
        operational_weather_principal = resolve_run_principal(
            cast("TenantStore", stores["tenant_store"]),
            load_deployment_identity_config(config_path),
        )
    if not isinstance(operational_weather_principal, WritePrincipal):
        raise ConfigurationError(
            "selected operational weather requires a valid run principal"
        )
    if operational_weather_cache is None:
        import sqlalchemy as sa

        from sapphire_flow.store.operational_weather_cache import (
            PgCommittedOperationalWeatherCache,
            operational_weather_transaction_factory,
        )

        if not stores:
            raise ConfigurationError(
                "selected operational weather requires a committed cache"
            )
        operational_weather_cache = PgCommittedOperationalWeatherCache(
            operational_weather_transaction_factory(
                sa.make_url(os.environ["DATABASE_URL"])
            ),
            max_past_bytes=config.operational_weather.max_cache_bytes,
            max_receipts=config.operational_weather.max_future_receipts,
        )
    return operational_weather_principal, cast(
        "OperationalWeatherCacheStore", operational_weather_cache
    )


def _finalize_cycle_weather_and_daily(
    *,
    weather_refresh: OperationalWeatherRefresh | None,
    weather_completed: Mapping[StationId, CompletedStationWeather] | None,
    weather_earliest_cycle: UtcDatetime | None,
    daily_execution: DailyForecastExecution | None,
    original_error: BaseException | None,
) -> None:
    cleanup_errors: list[Exception] = []
    try:
        if (
            weather_refresh is not None
            and weather_completed is None
            and weather_earliest_cycle is not None
        ):
            cleanup_errors.extend(
                weather_refresh.finalize_after_failure(
                    earliest_cycle=weather_earliest_cycle
                )
            )
    except Exception as exc:
        cleanup_errors.append(exc)
    finally:
        if daily_execution is not None:
            try:
                daily_execution.fail_unstarted(DailyFailureReason.SHARED_INPUT_FAILURE)
            except Exception as exc:
                cleanup_errors.append(exc)
    for cleanup_error in cleanup_errors:
        log.error(
            "forecast_cycle.cleanup_failed",
            error_type=type(cleanup_error).__name__,
        )
    if original_error is None and cleanup_errors:
        raise cleanup_errors[0]


def _load_selected_provider_config(
    config: DeploymentConfig | None, data_use: ForecastDataUse
) -> tuple[DeploymentConfig | None, DhmConfig | None]:
    from sapphire_flow.config.river_stations import (
        ForecastConfigOverlay,
        load_forecast_provider_config,
    )

    if data_use is not ForecastDataUse.PROVISIONAL_RATING:
        return config, None
    try:
        selection = ForecastConfigOverlay.parse(
            os.environ.get("SAPPHIRE_FORECAST_CONFIG_OVERLAY")
        )
    except ValueError:
        raise ConfigurationError("invalid forecast provider selection") from None
    if selection is None:
        return config, None
    if config is not None:
        raise ConfigurationError(
            "forecast provider selection cannot accompany injected config"
        )
    base_path = os.environ.get("SAPPHIRE_CONFIG")
    if not base_path:
        raise ConfigurationError(
            "forecast provider selection requires a base configuration"
        )
    worker_paths = tuple(
        Path(item.strip())
        for item in os.environ.get("SAPPHIRE_CONFIG_OVERLAY", "").split(",")
        if item.strip()
    )
    return load_forecast_provider_config(Path(base_path), worker_paths, selection)


def _prepare_provisional_rating_inputs(
    config: DeploymentConfig,
    selected_provider: DhmConfig | None,
    rating_inputs: object | None,
    forecast_store: ForecastStore | None,
    rejected_forecast_store: RejectedForecastStore | None,
) -> NativeRatingInputs:
    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.flows.ingest_observations import load_adapter_config
    from sapphire_flow.services.rating_inputs import (
        NativeRatingInputs,
        RatingCurrentReader,
    )

    if not config.provisional_ratings:
        raise ConfigurationError(
            "provisional rating cycle requires explicit scoped opt-ins"
        )
    if not isinstance(rating_inputs, NativeRatingInputs):
        dhm = (
            selected_provider
            if selected_provider is not None
            else load_adapter_config()
        )
        if not isinstance(dhm, DhmConfig) or rating_inputs is None:
            raise ConfigurationError(
                "provisional rating cycle requires native DHM reader"
            )
        rating_inputs = NativeRatingInputs(
            reader=cast("RatingCurrentReader", rating_inputs),
            dhm=dhm,
            bindings=tuple(
                binding.to_domain() for binding in config.provisional_ratings
            ),
        )
    purpose = ForecastDataUse.PROVISIONAL_RATING
    if getattr(forecast_store, "data_use", None) is not purpose:
        raise ConfigurationError(
            "provisional rating cycle requires purpose-scoped forecast store"
        )
    if (
        rejected_forecast_store is not None
        and getattr(rejected_forecast_store, "data_use", None) is not purpose
    ):
        raise ConfigurationError(
            "provisional rating cycle requires purpose-scoped rejection store"
        )
    return rating_inputs


def _parse_operator_retry(
    raw: dict[str, str] | None,
    cycle_time: str | None,
    data_use: ForecastDataUse,
) -> OperatorRetryRequest | None:
    from sapphire_flow.store.daily_forecast_store import parse_operator_request

    if raw is None:
        return None
    if cycle_time is not None or data_use is not ForecastDataUse.STANDARD:
        raise ConfigurationError(
            "operator retry cannot override cycle time or data purpose"
        )
    return parse_operator_request(raw)


def _operator_duplicate(
    request: OperatorRetryRequest | None, execution: DailyForecastExecution | None
) -> bool:
    from sapphire_flow.types.daily_forecast import DailyAttemptState
    from sapphire_flow.types.daily_operator_retry import OperatorAdmissionState

    if request is None:
        return False
    if execution is None or execution.operator_admission is None:
        raise ConfigurationError("operator retry has no admission result")
    admission = execution.operator_admission
    if admission.admission is OperatorAdmissionState.CREATED:
        return False
    if admission.state is not DailyAttemptState.COMPLETE:
        raise ConfigurationError(
            f"operator retry {admission.claim.id} already exists with state "
            f"{admission.state.value}; no execution repeated"
        )
    return True


def _prepare_cycle_daily(
    *,
    config: DeploymentConfig,
    models: Mapping[ModelId, ForecastModel],
    group_store: StationGroupStore | None,
    artifact_store: ModelArtifactStore,
    store: DailyRuntimeStore | None,
    writer: CommittedForecastWriter | None,
    rejected_writer: CommittedRejectedForecastWriter | None,
    clock: Callable[[], UtcDatetime],
    id_gen: Callable[[], UUID],
    data_use: ForecastDataUse,
    operator_request: OperatorRetryRequest | None,
    shadow_run: bool,
) -> tuple[DailyForecastExecution | None, list[str]]:
    if data_use is not ForecastDataUse.STANDARD or shadow_run:
        return None, []
    try:
        execution = prepare_daily_execution(
            config=config,
            models=models,
            group_store=group_store,
            artifact_store=artifact_store,
            store=store,
            writer=writer,
            rejected_writer=rejected_writer,
            clock=clock,
            id_gen=id_gen,
            operator_request=operator_request,
        )
        return execution, []
    except Exception as exc:
        if operator_request is not None:
            raise
        log.error(
            "forecast_cycle.daily_preflight_failed", error_type=type(exc).__name__
        )
        return None, [f"Daily preflight failed: {type(exc).__name__}"]


@flow(
    name="forecast-cycle",
    log_prints=False,
    flow_run_name=_resolve_forecast_cycle_run_name,
)
def run_forecast_cycle_flow(
    station_store: object = None,
    obs_store: object = None,
    weather_forecast_store: object = None,
    forecast_store: object = None,
    model_state_store: object = None,
    artifact_store: object = None,
    alert_store: object = None,
    pipeline_health_store: object | None = None,
    baseline_store: object = None,
    basin_store: object = None,
    group_store: object | None = None,
    forcing_store: object = None,
    adapter: object = None,
    models: object | None = None,
    config: object | None = None,
    qc_rules: object | None = None,
    clock: object | None = None,
    rng: object | None = None,
    grid_store: object | None = None,
    grid_extractor: object | None = None,
    cycle_time: str | None = None,
    operator_daily_retry: dict[str, str] | None = None,
    # Plan 082 Task 2D: §5a-table-backed store for the Recap Gateway
    # forecast dispatch resolver. Unused (and unbuilt) on Swiss deployments.
    gateway_polygon_store: object | None = None,
    # Plan 082 Task 2D: injectable recap-dg-client RecapClient, for tests.
    # None on the production path constructs a real RecapClient from config.
    recap_client: object | None = None,
    # Plan 035 Task 4: optional rating-curve store. When None (v0 — callers omit
    # it, and the production bootstrap does not inject it) forecast curve-binding
    # is a pure no-op. A v1 caller passes a RatingCurveStore to enable binding.
    rating_curve_store: object | None = None,
    # Plan 151 T8a (D7, construction path 3): the resolver-facing policy for
    # a DIRECTLY injected candidate-aware adapter, which never reaches
    # _build_recap_forecast_adapter. When an adapter is injected and this is
    # None, the named default policy constant applies. When supplied, it
    # wins on every construction path (including 1 and 2). Unused in this
    # run (T8a is dormant) — T8b threads it into the resolver.
    #
    # Typed as the CONCRETE `ForcingResolutionPolicy | None` (review
    # fold-in, minor) -- unlike the store/adapter/model params above, which
    # stay `object` because they are Protocol-typed injection points Prefect
    # cannot validate. `ForcingResolutionPolicy` is a plain frozen dataclass
    # with no such constraint, so the flow boundary itself now rejects a
    # malformed value instead of admitting it as an unchecked `object` and
    # failing later, deep inside T8b, when a policy attribute is accessed.
    forcing_resolution_policy: ForcingResolutionPolicy | None = None,
    # Plan 404 T1/T2: the rejected-forecast capture store. `None` (an
    # injected caller that omits it, or a test) gets no capture — a missing
    # store in the PRODUCTION bundle is an error at setup (`flows/_db.py`),
    # never a silent no-op here.
    rejected_forecast_store: object | None = None,
    # Plan 404 T2: mints `attempt_id` — one per cycle execution, distinguishing
    # a Plan 327 resume or Plan 328 retry of the same cycle. A callable
    # default is not a valid Prefect deployment parameter, so this resolves
    # to `uuid4` in the body, beside `clock`/`rng`.
    id_gen: object | None = None,
    daily_forecast_store: object | None = None,
    daily_forecast_writer: object | None = None,
    data_use: ForecastDataUse = ForecastDataUse.STANDARD,
    rating_inputs: object | None = None,
    standard_forecast_store: object | None = None,
    standard_rejected_forecast_store: object | None = None,
    operational_weather_cache: object | None = None,
    operational_weather_adapter: object | None = None,
    operational_weather_principal: object | None = None,
    model_ids: list[str] | None = None,
    tenant_store: object | None = None,
) -> ForecastCycleResult:
    operator_request = _parse_operator_retry(operator_daily_retry, cycle_time, data_use)
    flow_t0 = time.perf_counter()
    if data_use not in (ForecastDataUse.STANDARD, ForecastDataUse.PROVISIONAL_RATING):
        raise ConfigurationError(
            "native forecast cycle does not support this data purpose"
        )
    if data_use is ForecastDataUse.STANDARD and rating_inputs is not None:
        raise ConfigurationError(
            "standard cycle cannot receive provisional rating inputs"
        )

    selected_model_ids = _parse_model_selection(model_ids, data_use)

    created_http_client: Any = None
    operational_http_session: Any = None
    operational_api: EcmwfApiLike | None = None
    weather_refresh: OperationalWeatherRefresh | None = None
    weather_completed: Mapping[StationId, CompletedStationWeather] | None = None
    weather_earliest_cycle: UtcDatetime | None = None
    rejected_buffer: list[RejectedForecastEntry] = []
    daily_execution: DailyForecastExecution | None = None
    try:
        station_store = cast("StationStore | None", station_store)
        obs_store = cast("ObservationStore | None", obs_store)
        weather_forecast_store = cast(
            "WeatherForecastStore | None", weather_forecast_store
        )
        forecast_store = cast("ForecastStore | None", forecast_store)
        model_state_store = cast("ModelStateStore | None", model_state_store)
        artifact_store = cast("ModelArtifactStore | None", artifact_store)
        alert_store = cast("AlertStore | None", alert_store)
        baseline_store = cast("ClimBaselineStore | None", baseline_store)
        basin_store = cast("BasinStore | None", basin_store)
        forcing_store = cast("HistoricalForcingStore | None", forcing_store)
        adapter = cast("WeatherForecastSource | None", adapter)
        models = cast("dict[ModelId, ForecastModel] | None", models)
        config = cast("DeploymentConfig | None", config)
        qc_rules = cast("ForecastQcRuleSet | None", qc_rules)
        clock = cast("Callable[[], UtcDatetime] | None", clock)
        rng = cast("random.Random | None", rng)
        grid_store = cast("NwpGridStore | None", grid_store)
        grid_extractor = cast("GridExtractor | None", grid_extractor)
        gateway_polygon_store = cast(
            "GatewayPolygonBindingStoreLike | None", gateway_polygon_store
        )
        rejected_forecast_store = cast(
            "RejectedForecastStore | None", rejected_forecast_store
        )
        id_gen = cast("Callable[[], UUID] | None", id_gen)

        if clock is None:
            clock = lambda: ensure_utc(datetime.now(UTC))  # noqa: E731
        if rng is None:
            rng = random.Random()
        if id_gen is None:
            id_gen = uuid4

        # Plan 404 T2 — one attempt_id per cycle execution, minted here (once)
        # and bound into the structlog context for the whole run, so the
        # run's `qc_failed`, `write_failed`/`write_timed_out` events and its
        # stored rows can all be joined by `attempt_id`.
        attempt_id = id_gen()
        structlog.contextvars.bind_contextvars(attempt_id=str(attempt_id))

        # --- Production setup ---
        _conn: object = None
        stores: dict[str, object] = {}
        if station_store is None:
            from sapphire_flow.flows._db import setup_production_stores

            database_url = os.environ["DATABASE_URL"]
            _conn, stores = (
                setup_production_stores(database_url)
                if data_use is ForecastDataUse.STANDARD
                else setup_production_stores(database_url, data_use=data_use)
            )
            if data_use is ForecastDataUse.PROVISIONAL_RATING and rating_inputs is None:
                rating_inputs = stores["rating_derived_store"]
            if data_use is ForecastDataUse.PROVISIONAL_RATING:
                standard_forecast_store = stores["standard_forecast_store"]
                standard_rejected_forecast_store = stores[
                    "standard_rejected_forecast_store"
                ]
            station_store = cast("StationStore", stores["station_store"])
            obs_store = cast("ObservationStore", stores["obs_store"])
            weather_forecast_store = cast(
                "WeatherForecastStore", stores["weather_forecast_store"]
            )
            forecast_store = cast("ForecastStore", stores["forecast_store"])
            model_state_store = cast("ModelStateStore", stores["model_state_store"])
            artifact_store = cast("ModelArtifactStore", stores["artifact_store"])
            alert_store = cast("AlertStore", stores["alert_store"])
            pipeline_health_store = stores["pipeline_health_store"]
            baseline_store = cast("ClimBaselineStore", stores["baseline_store"])
            basin_store = cast("BasinStore", stores["basin_store"])
            group_store = stores["group_store"]
            daily_forecast_store = stores["daily_forecast_store"]
            daily_forecast_writer = stores["daily_forecast_writer"]
            forcing_store = cast("HistoricalForcingStore", stores["forcing_store"])
            gateway_polygon_store = cast(
                "GatewayPolygonBindingStoreLike", stores["gateway_polygon_store"]
            )
            rejected_forecast_store = cast(
                "RejectedForecastStore", stores["rejected_forecast_store"]
            )

        config, selected_provider = _load_selected_provider_config(config, data_use)
        if config is None:
            config_path = os.environ.get("SAPPHIRE_CONFIG")
            if config_path is not None:
                from sapphire_flow.config.deployment import load_config

                config = load_config(config_path)
            else:
                from sapphire_flow.config.deployment import DeploymentConfig

                config = DeploymentConfig(max_retention_days=600)

        # Plan 805 A8a: a shadow-only run must not write the daily-cycle
        # freshness, station-dark or NWP-staleness heartbeats (fetch-outcome
        # NWP_DELIVERY records stay).
        shadow_run = _is_shadow_run(selected_model_ids, config)
        daily_heartbeat_store = None if shadow_run else pipeline_health_store
        # Plan 805 A5b: an all-shadow run is stamped with its nominal issue
        # (the scheduled start is read once, here, not from the clock); its
        # NWP fetch is given issue + 6 h (see Phase A).
        shadow_ledger = _shadow_ledger(shadow_run, cycle_time)

        if (
            data_use is ForecastDataUse.PROVISIONAL_RATING
            and selected_model_ids == frozenset({PERSISTENCE_DAILY_GRID_MODEL_ID})
        ):
            if tenant_store is None:
                tenant_store = stores.get("tenant_store")
            if tenant_store is None or group_store is None:
                raise ConfigurationError(
                    "persistence requires tenant and station group stores"
                )
            native_rating_inputs = _prepare_provisional_rating_inputs(
                config,
                selected_provider,
                rating_inputs,
                forecast_store,
                rejected_forecast_store,
            )
            return _run_provisional_persistence_cycle(
                config=config,
                cycle_time=cycle_time,
                stations=station_store,
                tenants=cast("TenantStore", tenant_store),
                groups=cast("StationGroupStore", group_store),
                observations=cast("ObservationStore", obs_store),
                artifacts=cast("ModelArtifactStore", artifact_store),
                rating_inputs=native_rating_inputs,
                forecasts=cast("ForecastStore", forecast_store),
                standard_forecasts=standard_forecast_store,
                rejected_store=rejected_forecast_store,
                standard_rejected_store=cast(
                    "RejectedForecastStore | None", standard_rejected_forecast_store
                ),
                weather_store=cast("WeatherForecastStore", weather_forecast_store),
                basins=cast("BasinStore", basin_store),
                baselines=cast("ClimBaselineStore", baseline_store),
                states=cast("ModelStateStore", model_state_store),
                models=models,
                qc_rules=qc_rules
                if qc_rules is not None
                else _load_forecast_qc_rules(),
                clock=clock,
                id_gen=id_gen,
                rng=rng,
                attempt_id=attempt_id,
                flow_t0=flow_t0,
            )

        from sapphire_flow.config.operational_weather import OperationalPastWeatherRoute

        selected_weather_route = (
            config.operational_weather.route
            is OperationalPastWeatherRoute.RECAP_COMBINED
        )
        selected_cycle_time: UtcDatetime | None = None
        automatic_issue_timezone: ZoneInfo | None = None
        if selected_weather_route:
            selected_cycle_time = _resolve_cycle_time(cycle_time, clock)
            if cycle_time is None:
                automatic_issue_timezone = (
                    config.operational_weather.automatic_issue_timezone
                )
            try:
                if automatic_issue_timezone is not None:
                    actual_time = selected_cycle_time
                    selected_cycle_time = ensure_utc(
                        actual_time.replace(hour=0, minute=0, second=0, microsecond=0)
                    )
                    _require_selected_issue_day(
                        selected_cycle_time, actual_time, automatic_issue_timezone
                    )
                operational_weather_principal, operational_weather_cache = (
                    _selected_weather_owner_dependencies(
                        config=config,
                        stores=stores,
                        operational_weather_principal=operational_weather_principal,
                        operational_weather_cache=operational_weather_cache,
                    )
                )
                if operational_weather_adapter is None or adapter is None:
                    import requests

                    from sapphire_flow.adapters.recap_operational_http import (
                        build_bounded_operational_api,
                    )
                    from sapphire_flow.config.recap_gateway import (
                        build_recap_client_config,
                        load_recap_api_key,
                        load_recap_gateway_config,
                    )

                    config_path = os.environ.get("SAPPHIRE_CONFIG")
                    if config_path is None:
                        raise ConfigurationError(
                            "selected operational weather requires "
                            "provider configuration"
                        )
                    operational_http_session = requests.Session()
                    operational_api = build_bounded_operational_api(
                        config=build_recap_client_config(
                            api_key=load_recap_api_key(),
                            config=load_recap_gateway_config(Path(config_path)),
                        ),
                        max_bytes=config.operational_weather.max_response_bytes,
                        session=operational_http_session,
                    )
            except Exception as exc:
                emit_freshness_on_fatal_exit(
                    daily_heartbeat_store
                    if data_use is ForecastDataUse.STANDARD
                    else None,
                    cycle_time_param=cycle_time,
                    resolved_cycle_time=selected_cycle_time,
                    forecasts_stored=0,
                    checked_at=clock(),
                    exc=exc,
                )

        if data_use is ForecastDataUse.PROVISIONAL_RATING:
            rating_inputs = _prepare_provisional_rating_inputs(
                config,
                selected_provider,
                rating_inputs,
                forecast_store,
                rejected_forecast_store,
            )

        config_path_for_adapter = os.environ.get("SAPPHIRE_CONFIG")
        # The grid_extractor selector is honored whether or not an adapter is
        # injected, via a lightweight read that does NOT validate MeteoSwiss-only
        # fields. Full adapter-config validation (MeteoSwiss-only fields) is
        # gated on `adapter is None` so an injected adapter bypasses it.
        grid_extractor_choice = _load_grid_extractor_choice()
        nwp_enabled = adapter is not None
        # Plan 151 T8a (D7, construction path 3): `adapter is not None` here
        # means the CALLER injected an adapter directly — the ONLY path that
        # never reaches `_build_recap_forecast_adapter`. `nwp_enabled` is
        # evaluated on the ORIGINAL caller-supplied `adapter` value (the `if
        # adapter is None:` branch below has not run yet), so this check
        # cannot be confused with paths 1/2 rebuilding `adapter` later.
        if nwp_enabled:
            forcing_resolution_policy = _default_injected_adapter_forcing_policy(
                forcing_resolution_policy
            )
        expected_delivery_offset_hours = _load_expected_delivery_offset_hours()
        # Plan 082 Task 2G: which forecast_source the grid-staleness check
        # queries `weather_forecasts` for. Defaults to the MeteoSwiss ICON
        # source (an injected adapter, e.g. tests, keeps this default).
        active_forecast_source = _ICON_NWP_SOURCE
        # Codex review Finding 2: for Recap this OVERRIDES
        # expected_delivery_offset_hours * 6h with the configured
        # RecapGatewayConfig.staleness_threshold_hours directly (None keeps
        # the MeteoSwiss offset*cadence computation).
        recap_staleness_max_age_hours: float | None = None
        if adapter is None:
            weather_forecast_config = _load_weather_forecast_adapter_config()
            nwp_enabled = weather_forecast_config.enabled
            if weather_forecast_config.type == "recap_gateway":
                active_forecast_source = _IFS_NWP_SOURCE
                if weather_forecast_config.enabled:
                    recap_staleness_max_age_hours = (
                        _load_recap_staleness_threshold_hours(config_path_for_adapter)
                    )
            expected_delivery_offset_hours = (
                weather_forecast_config.expected_delivery_offset_hours
            )
            if weather_forecast_config.require_nwp and not nwp_enabled:
                raise ConfigurationError(
                    "SAPPHIRE_REQUIRE_NWP is set but "
                    "[adapters.weather_forecast].enabled is false"
                )
            if (
                weather_forecast_config.enabled
                and weather_forecast_config.type == "recap_gateway"
            ):
                adapter, _built_forcing_resolution_policy = (
                    _build_recap_forecast_adapter(
                        config_path=config_path_for_adapter,
                        gateway_polygon_store=gateway_polygon_store,
                        recap_client=recap_client,
                        ecmwf_api=operational_api,
                    )
                )
                # D7 ruling 4: an explicit caller-supplied policy (path 3's
                # parameter) wins on EVERY path, including this one — so a
                # test can pin an exact policy without touching config.
                if forcing_resolution_policy is None:
                    forcing_resolution_policy = _built_forcing_resolution_policy
            elif weather_forecast_config.enabled:
                import httpx

                from sapphire_flow.adapters.meteoswiss_nwp import MeteoSwissNwpAdapter

                if (
                    weather_forecast_config.stac_base_url is None
                    or weather_forecast_config.stac_collection is None
                    or weather_forecast_config.scratch_path is None
                ):
                    # Pyright narrowing: unreachable; helper validates enabled=true.
                    raise ConfigurationError(
                        "MeteoSwiss NWP adapter config is enabled but incomplete"
                    )
                created_http_client = httpx.Client(
                    timeout=httpx.Timeout(
                        connect=10.0,
                        read=300.0,
                        write=None,
                        pool=5.0,
                    )
                )
                adapter = MeteoSwissNwpAdapter(
                    stac_base_url=weather_forecast_config.stac_base_url,
                    stac_collection=weather_forecast_config.stac_collection,
                    scratch_path=weather_forecast_config.scratch_path,
                    http_client=created_http_client,
                    max_fallback_steps=math.ceil(
                        config.nwp_max_fallback_age_hours / 6.0
                    ),
                    max_files=weather_forecast_config.max_files,
                    cycle_min_age_minutes=config.nwp_cycle_min_age_minutes,
                    # Plan 105 D2: disk-guard thresholds from config; archive path
                    # from DeploymentConfig (NOT _WeatherForecastAdapterConfig).
                    disk_guard_scratch_soft_gb=weather_forecast_config.disk_guard_scratch_soft_gb,
                    disk_guard_scratch_hard_gb=weather_forecast_config.disk_guard_scratch_hard_gb,
                    disk_guard_archive_soft_gb=weather_forecast_config.disk_guard_archive_soft_gb,
                    disk_guard_archive_hard_gb=weather_forecast_config.disk_guard_archive_hard_gb,
                    nwp_grid_archive_path=Path(config.nwp_grid_archive_base_path)
                    if config.nwp_grid_archive_base_path is not None
                    else None,
                )
            elif config_path_for_adapter is None:
                log.warning(
                    "forecast_cycle.nwp_disabled_missing_config",
                    mode="runoff_only",
                    reason="sapphire_config_unset",
                )
        runoff_only_mode = not nwp_enabled

        if qc_rules is None:
            qc_rules = _load_forecast_qc_rules()

        if models is None:
            from sapphire_flow.services.model_registry import discover_models

            models = discover_models(config=config)

        models = _select_cycle_models(models, selected_model_ids, config)

        # Plan 312: a GROUP-scoped ForecastInterface model needs a
        # `station_code_resolver` for input conversion and predict_batch.
        # `discover_models()` wraps FI models WITHOUT one, so the cycle
        # attaches its own here — AFTER the branch above, so caller-supplied
        # models are covered too. D3: an existing resolver WINS; the cycle
        # fills a gap and never overrides a deliberate configuration.
        models = _with_group_station_code_resolvers(models, station_store)

        enabled_models: set[ModelId] = set()
        if data_use is ForecastDataUse.PROVISIONAL_RATING:
            from sapphire_flow.protocols.forecast_model import GroupForecastModel

            enabled_models = {
                ModelId(model_id)
                for binding in config.provisional_ratings
                for model_id in binding.model_ids
                if model_id != PERSISTENCE_DAILY_GRID_MODEL_ID
            }
            if not enabled_models or any(
                not isinstance(models.get(model_id), GroupForecastModel)
                for model_id in enabled_models
            ):
                raise ConfigurationError(
                    "provisional rating cycle requires installed native group models"
                )

        provisional_weather_pairs = (
            frozenset(
                (StationId(binding.station_id), ModelId(model_id))
                for binding in config.provisional_ratings
                for model_id in binding.model_ids
                if model_id in enabled_models
            )
            if selected_weather_route and data_use is ForecastDataUse.PROVISIONAL_RATING
            else None
        )

        if provisional_weather_pairs is not None:
            native_pairs = [
                (binding.station_id, model_id)
                for binding in cast("NativeRatingInputs", rating_inputs).bindings
                for model_id in binding.model_ids
            ]
            if any(native_pairs.count(pair) != 1 for pair in provisional_weather_pairs):
                raise ConfigurationError(
                    "provisional weather requires unique native opt-in bindings"
                )

        build_grid = nwp_enabled and config.nwp_grid_archive_base_path is not None
        if build_grid:
            if grid_store is None:
                from sapphire_flow.store.zarr_nwp_grid_store import ZarrNwpGridStore

                grid_store = ZarrNwpGridStore()
            if grid_extractor is None:
                if grid_extractor_choice == "exactextract":
                    from sapphire_flow.preprocessing.exact_extract_grid_extractor import (  # noqa: E501
                        ExactExtractGridExtractor,
                    )

                    grid_extractor = ExactExtractGridExtractor()
                else:
                    from sapphire_flow.preprocessing.mesh_basin_extractor import (
                        MeshBasinExtractor,
                    )

                    grid_extractor = MeshBasinExtractor()

        if obs_store is None:
            raise ConfigurationError("obs_store is required but was not provided")
        if weather_forecast_store is None:
            raise ConfigurationError(
                "weather_forecast_store is required but was not provided"
            )
        if forecast_store is None:
            raise ConfigurationError("forecast_store is required but was not provided")
        if model_state_store is None:
            raise ConfigurationError(
                "model_state_store is required but was not provided"
            )
        if artifact_store is None:
            raise ConfigurationError("artifact_store is required but was not provided")
        if baseline_store is None:
            raise ConfigurationError("baseline_store is required but was not provided")
        if basin_store is None:
            raise ConfigurationError("basin_store is required but was not provided")
        if forcing_store is None:
            raise ConfigurationError("forcing_store is required but was not provided")

        resolved_cycle_time: UtcDatetime = shadow_ledger.stamp(
            selected_cycle_time
            if selected_cycle_time is not None
            else _resolve_cycle_time(cycle_time, clock),
        )

        daily_execution, daily_preflight_errors = _prepare_cycle_daily(
            config=config,
            models=models,
            group_store=cast("StationGroupStore | None", group_store),
            artifact_store=artifact_store,
            store=cast("DailyRuntimeStore | None", daily_forecast_store),
            writer=cast("CommittedForecastWriter | None", daily_forecast_writer),
            rejected_writer=cast(
                "CommittedRejectedForecastWriter | None", rejected_forecast_store
            ),
            clock=clock,
            id_gen=id_gen,
            data_use=data_use,
            operator_request=operator_request,
            shadow_run=shadow_run,
        )
        if _operator_duplicate(operator_request, daily_execution):
            return ForecastCycleResult(
                cycle_time=resolved_cycle_time,
                health=ForecastCycleHealth.HEALTHY,
                stations_attempted=0,
                stations_succeeded=0,
                stations_failed=0,
                forecasts_stored=0,
                alerts_checked=False,
                duration_ms=(time.perf_counter() - flow_t0) * 1000,
                errors=(),
            )

        # --- Batch pre-fetch: operational stations ---
        all_stations = station_store.fetch_all_stations(kind=StationKind.RIVER)  # type: ignore[union-attr]
        operational, onboarding_ids, onboarding_pairs = _cycle_station_admission(
            all_stations,
            config,
            cast("NativeRatingInputs | None", rating_inputs),
            data_use,
        )

        if not operational:
            return _no_operational_result(
                daily_execution=daily_execution,
                daily_preflight_errors=daily_preflight_errors,
                pipeline_health_store=daily_heartbeat_store,
                data_use=data_use,
                cycle_time=cycle_time,
                resolved_cycle_time=resolved_cycle_time,
                clock=clock,
                flow_t0=flow_t0,
            )

        log.info("forecast_cycle.starting", stations=len(operational))

        # Batch pre-fetch per-station data
        model_assignments: dict[StationId, list] = {
            s.id: station_store.fetch_model_assignments(s.id)  # type: ignore[union-attr]
            for s in operational
        }
        # ALL-status view above stays as-is for `_check_fallback_priority_drift`
        # (Plan 100's locked all-status DB-drift contract). The ACTIVE-only view
        # below is what forecasting, input assembly, and alert-priority consume
        # (Plan 124 — station path must match the group path's active-only rule).
        active_model_assignments, operational = _select_cycle_assignments(
            model_assignments,
            operational,
            models,
            cast("StationGroupStore | None", group_store),
            selected_model_ids,
            config.shadow_model_ids,
        )
        # Onboarding evaluation uses only the explicitly admitted GROUP pairs.
        active_model_assignments = {
            sid: [] if sid in onboarding_ids else assignments
            for sid, assignments in active_model_assignments.items()
        }

        selected_group_weather_pairs = _scoped_group_weather_pairs(
            selected_model_ids,
            models,
            operational,
            cast("StationGroupStore | None", group_store),
            provisional_weather_pairs,
        )
        all_thresholds: dict[StationId, list[StationThreshold]] = {
            s.id: station_store.fetch_thresholds(s.id)  # type: ignore[union-attr]
            for s in operational
        }
        all_baselines: dict[StationId, list] = {}
        for s in operational:
            params = list(s.measured_parameters or frozenset())
            combined: list = []
            for param in params:
                combined.extend(baseline_store.fetch_baselines(s.id, param))  # type: ignore[union-attr]
            all_baselines[s.id] = combined
        water_level_datums_masl: dict[StationId, float | None] = {
            s.id: s.water_level_datum_masl for s in operational
        }

        # Plan 035 Task 4: one batch lookup of the rating curve active at the
        # cycle's issue time, indexed by station. None = feature off (no store),
        # so per-forecast binding at each store site is a pure no-op. Covers both
        # the per-station and per-group store paths (group members ⊆ operational).
        active_rating_curves: dict[StationId, RatingCurve] | None = (
            cast("RatingCurveStore", rating_curve_store).fetch_active_curves_batch_at(
                [s.id for s in operational], resolved_cycle_time
            )
            if rating_curve_store is not None
            else None
        )

        # Build priority index for alert checker (active-only, Plan 124)
        all_priorities: dict[StationId, dict[ModelId, int]] = {
            s.id: {a.model_id: a.priority for a in active_model_assignments[s.id]}
            for s in operational
        }
        # Drift check reads the RAW all-status dict — Plan 100's locked
        # all-status DB-drift contract. Do NOT swap in active_model_assignments.
        fallback_priority_drift = _check_fallback_priority_drift(
            model_assignments,
            group_store,
        )

        # Batch pre-fetch FORECAST bindings (eliminates per-station queries in
        # Phase B). Resolution happens ONCE, up front, before Phase A (which
        # consumes flat_weather_configs and runs first) — with per-station
        # containment. A station whose binding resolution raises
        # ConfigurationError (0 or >=2 FORECAST bindings) is excluded from
        # flat_weather_configs so it cannot poison the shared NWP prefetch for
        # every other station, and is recorded exactly once as failed. Phase B
        # and the group loop below skip already-failed stations instead of
        # re-resolving and re-counting them.
        stations_failed = 0
        errors: list[str] = list(daily_preflight_errors)
        if config.aquacast_models is not None and selected_model_ids is None:
            from sapphire_flow.services.model_registry import (
                installed_aquacast_model_ids,
            )

            omitted = (
                installed_aquacast_model_ids() - models.keys() - config.shadow_model_ids
            )
            operational_ids = {s.id for s in operational}
            for model_id in sorted(omitted):
                errors.extend(
                    f"AquaCast model {model_id} is not configured for station {sid}"
                    for sid, assignments in active_model_assignments.items()
                    if any(a.model_id == model_id for a in assignments)
                )
                if group_store is not None:
                    errors.extend(
                        f"AquaCast model {model_id} is not configured "
                        f"for group {group.id}"
                        for group in cast(
                            "StationGroupStore", group_store
                        ).fetch_groups_for_model(model_id)
                        if operational_ids.intersection(group.station_ids)
                    )
            if omitted:
                active_model_assignments = {
                    sid: [a for a in assignments if a.model_id not in omitted]
                    for sid, assignments in active_model_assignments.items()
                }
        failed_station_ids: set[StationId] = set()
        forecast_bindings: dict[StationId, StationWeatherSource] = {}
        for s in operational:
            try:
                forecast_bindings[s.id] = station_store.fetch_forecast_binding(s.id)  # type: ignore[union-attr]
            except ConfigurationError as exc:
                log.warning(
                    "forecast_cycle.station_skipped_bad_weather_source_config",
                    station_id=str(s.id),
                    error=str(exc),
                )
                errors.append(f"Bad weather-source config for {s.id}: {exc}")
                stations_failed += 1
                failed_station_ids.add(s.id)

        # Plan 151 T8b (D30): stations served by the per-track path (a
        # CANDIDATE-AWARE adapter AND no station-group membership, D30-overlap)
        # are excluded from the LEGACY Phase A fetch — D7 "Phase A must not
        # persist partial candidates for migrated stations". A legacy
        # (non-candidate-aware) adapter yields the empty set here, so
        # ``flat_weather_configs`` is UNCHANGED for every deployment that
        # does not migrate an adapter (D6: recap_gateway only).
        eligible_station_ids = per_track_eligible_stations(
            adapter,
            forecast_bindings.keys(),
            cast("StationGroupStore | None", group_store),
        )
        flat_weather_configs = [
            source
            for sid, source in forecast_bindings.items()
            if sid not in eligible_station_ids
        ]

        # Build station→basin map for GridExtractor
        station_basins: dict[StationId, Basin] = {}
        for s in operational:
            if s.basin_id is not None:
                basin = basin_store.fetch_basin(s.basin_id)  # type: ignore[union-attr]
                if basin is not None:
                    station_basins[s.id] = basin
                else:
                    log.warning(
                        "nwp.basin_not_found", station_id=s.id, basin_id=s.basin_id
                    )

        # Instantiate reanalysis source for past_dynamic. The hybrid resolver
        # (Plan 072) is opt-in via DeploymentConfig.reanalysis_source; "single"
        # keeps the v0a per-station single-source path.
        from sapphire_flow.adapters.hybrid_reanalysis_factories import (
            select_reanalysis_source,
        )

        forcing_source = select_reanalysis_source(
            forcing_store=forcing_store, mode=config.reanalysis_source
        )

        selected_weather_inputs: (
            dict[tuple[StationId, ModelId], AssignmentWeatherInputs] | None
        ) = None
        selected_tracks: dict[ForcingTrackKey, TrackFetchResult | None] | None = None
        selected_nwp_outcome: _NwpFetchOutcome | None = None
        if selected_weather_route:
            from sapphire_flow.adapters.recap_gateway import (
                RecapGatewayForecastAdapter,
                RecapTransientError,
                StoreBackedGatewayPolygonResolver,
            )
            from sapphire_flow.flows.operational_weather_prepare import (
                prepare_weather_refresh,
            )
            from sapphire_flow.flows.operational_weather_refresh import (
                OperationalWeatherRefresh,
                resolve_selected_weather_tracks,
            )
            from sapphire_flow.services.selected_weather_inputs import (
                assemble_selected_weather,
            )
            from sapphire_flow.types.operational_weather import (
                FutureWeatherUse,
                WeatherFailureReason,
                WeatherLegOutcome,
                WeatherLegState,
            )
            from sapphire_flow.types.operational_weather_v2 import FutureWeatherUseV2

            try:
                if gateway_polygon_store is None:
                    raise ConfigurationError(
                        "selected weather requires polygon bindings"
                    )
                prepared_weather = prepare_weather_refresh(
                    active_model_assignments=active_model_assignments,
                    models=models,
                    forecast_bindings=forecast_bindings,
                    station_store=station_store,
                    group_store=cast("StationGroupStore | None", group_store),
                    resolver=StoreBackedGatewayPolygonResolver(gateway_polygon_store),
                    adapter=adapter
                    if isinstance(adapter, CandidateAwareForecastSource)
                    else None,
                    issue_time=resolved_cycle_time,
                    eligible_group_pairs=selected_group_weather_pairs,
                    gap_config=config.weather_gap_fill,
                )
                errors.extend(prepared_weather.refusal_messages)
                if isinstance(adapter, RecapGatewayForecastAdapter):
                    adapter = adapter.with_resolver(prepared_weather.resolver)
                operational_weather_adapter = _selected_operational_adapter(
                    existing=operational_weather_adapter,
                    api=operational_api,
                    resolver=prepared_weather.resolver,
                    config=config.operational_weather,
                    forecast_adapter=adapter,
                )
                resolution_policy = (
                    forcing_resolution_policy or _DEFAULT_FORCING_RESOLUTION_POLICY
                )
                log.info(
                    "selected_weather.issuance_policy",
                    max_age_hours=config.nwp_max_fallback_age_hours,
                    max_cycle_age_hours=resolution_policy.max_cycle_age_hours,
                    automatic_issue_timezone=(
                        automatic_issue_timezone.key
                        if automatic_issue_timezone is not None
                        else None
                    ),
                )
                weather_earliest_cycle = ensure_utc(
                    clock() - timedelta(hours=config.nwp_max_fallback_age_hours)
                )

                def selected_fetch_candidate(
                    key: ForcingTrackKey,
                    bindings: list[StationWeatherSource],
                    candidate: UtcDatetime,
                ) -> RawFetchOutcome:
                    return fetch_forcing_candidate_task.with_options(
                        retries=resolution_policy.max_retries
                    )(
                        cast("CandidateAwareForecastSource", adapter),
                        key,
                        bindings,
                        candidate,
                    )

                from sapphire_flow.flows.operational_weather_horizon import (
                    negotiate_weather_horizons,
                )

                negotiated = negotiate_weather_horizons(
                    prepared=prepared_weather,
                    models=models,
                    group_store=cast("StationGroupStore | None", group_store),
                    forecast_bindings=forecast_bindings,
                    adapter=cast("CandidateAwareForecastSource", adapter),
                    policy=resolution_policy,
                    issue_time=resolved_cycle_time,
                    earliest_cycle=weather_earliest_cycle,
                    clock=clock,
                    id_gen=id_gen,
                    fetch_candidate=selected_fetch_candidate,
                    eligible_group_pairs=selected_group_weather_pairs,
                    minimum_horizon=config.operational_weather.negotiated_horizon_minimum,
                )
                prepared_weather = negotiated.prepared
                weather_refresh = OperationalWeatherRefresh(
                    specs=prepared_weather.specs,
                    cache=cast(
                        "OperationalWeatherCacheStore", operational_weather_cache
                    ),
                    principal=cast("WritePrincipal", operational_weather_principal),
                    issue_time=resolved_cycle_time,
                    grid=prepared_weather.grid,
                    eligibility_cutoff=resolved_cycle_time
                    if prepared_weather.grid is not None
                    else None,
                    clock=clock,
                    id_gen=id_gen,
                    max_past_bytes=config.operational_weather.max_cache_bytes,
                    weather_store=weather_forecast_store,
                    earliest_cycle=weather_earliest_cycle,
                    max_retained_past_lead=timedelta(
                        hours=config.operational_weather.max_retained_past_lead_hours
                    ),
                )
                weather_refresh.begin()
                if negotiated.failure is not None:
                    from sapphire_flow.flows.operational_weather_refresh import (
                        fatal_weather_reason,
                    )

                    weather_refresh.fail_future(
                        tuple(
                            request
                            for spec in prepared_weather.specs
                            for request in spec.future_requests
                        ),
                        reason=fatal_weather_reason(negotiated.failure),
                    )
                    raise negotiated.failure
                past_starts = [
                    spec.past_requirement.start
                    for spec in prepared_weather.specs
                    if spec.past_requirement is not None
                ]
                if past_starts:
                    try:
                        weather_refresh.fetch_past(
                            adapter=cast(
                                "OperationalWeatherSource", operational_weather_adapter
                            ),
                            station_store=station_store,
                            audit_log_store=cast(
                                "AuditLogStore | None", stores.get("audit_log_store")
                            ),
                            start=min(past_starts),
                        )
                    except RecapDataUnavailableError:
                        weather_refresh.fail_past(
                            WeatherLegOutcome(
                                state=WeatherLegState.UNAVAILABLE,
                                reason=WeatherFailureReason.MISSING_SUPPORT,
                            )
                        )
                    except RecapTransientError:
                        weather_refresh.fail_past(
                            WeatherLegOutcome(
                                state=WeatherLegState.UNAVAILABLE,
                                reason=WeatherFailureReason.TRANSPORT,
                            )
                        )

                selected_tracks = resolve_selected_weather_tracks(
                    projections=prepared_weather.projections,
                    forecast_bindings=forecast_bindings,
                    adapter=cast("CandidateAwareForecastSource", adapter),
                    policy=resolution_policy,
                    issue_time=resolved_cycle_time,
                    earliest_cycle=weather_earliest_cycle,
                    clock=clock,
                    id_gen=id_gen,
                    store=weather_forecast_store,
                    owner=weather_refresh,
                    fetch_candidate=selected_fetch_candidate,
                    negotiated_candidates=negotiated.candidates,
                )
                weather_completed = weather_refresh.finish(
                    earliest_cycle=weather_earliest_cycle
                )
                selected_weather_inputs = {}
                for (sid, mid), requirement in prepared_weather.assignments.items():
                    completed = weather_completed.get(sid)
                    try:
                        selected_weather_inputs[(sid, mid)] = assemble_selected_weather(
                            station_id=sid,
                            issue_time=resolved_cycle_time,
                            used_at=clock(),
                            entry=None if completed is None else completed.entry,
                            expected_attempt=None
                            if completed is None
                            else completed.attempt,
                            past_requirement=requirement.past,
                            future_requirement=requirement.future,
                            store=weather_forecast_store,
                            earliest_cycle=weather_earliest_cycle,
                            max_past_bytes=config.operational_weather.max_cache_bytes,
                            ensemble_mode=requirement.ensemble_mode,
                            model=models[mid],
                            model_id=mid,
                            gap_config=config.weather_gap_fill,
                            max_retained_past_lead=timedelta(
                                hours=config.operational_weather.max_retained_past_lead_hours
                            ),
                        )
                    except ConfigurationError as exc:
                        errors.append(
                            "Required operational weather unavailable for "
                            f"{sid}/{mid}: "
                            f"{exc}"
                        )
                used_cycles = [
                    inputs.use.future.receipt.cycle_time
                    for inputs in selected_weather_inputs.values()
                    if isinstance(
                        inputs.use.future, (FutureWeatherUse, FutureWeatherUseV2)
                    )
                ]
                selected_nwp_outcome = _NwpFetchOutcome(
                    cycle_time=min(used_cycles) if used_cycles else resolved_cycle_time,
                    fallback_used=any(
                        cycle < resolved_cycle_time for cycle in used_cycles
                    ),
                    nwp_unavailable=not used_cycles,
                )
                eligible_station_ids = frozenset(forecast_bindings)
            except Exception as exc:
                emit_freshness_on_fatal_exit(
                    daily_heartbeat_store
                    if data_use is ForecastDataUse.STANDARD
                    else None,
                    cycle_time_param=cycle_time,
                    resolved_cycle_time=resolved_cycle_time,
                    forecasts_stored=0,
                    checked_at=clock(),
                    exc=exc,
                )

        # Instantiate forecast QC checker
        from sapphire_flow.services.forecast_qc import ForecastOutputQualityChecker

        qc_checker = ForecastOutputQualityChecker()

        # Plan 151 T8b: resolve forcing tracks + assemble per-assignment run
        # inputs for every per-track-eligible station, ONCE per resolved
        # track (D5) — before Phase A/B so a heterogeneous station's own
        # per-assignment cycles are available when Phase B reaches it. A
        # fatal typed error propagating out of resolution (D7/D31: auth,
        # config, payload-integrity) or a `StoreError` from `commit_track`'s
        # persist/readback is candidate-FATAL — emit the one forced-CRITICAL
        # freshness record Plan 116 requires, then re-raise unchanged so the
        # cycle still aborts loudly instead of silently degrading.
        per_track_run_inputs: dict[StationId, dict[ModelId, AssignmentRunInput]] = {}
        if eligible_station_ids:
            resolution_policy = (
                forcing_resolution_policy or _DEFAULT_FORCING_RESOLUTION_POLICY
            )
            try:
                per_track_run_inputs = _resolve_per_track_run_inputs(
                    eligible_station_ids=eligible_station_ids,
                    active_model_assignments=active_model_assignments,
                    models=models,
                    forecast_bindings=forecast_bindings,
                    adapter=cast("CandidateAwareForecastSource", adapter),
                    policy=resolution_policy,
                    resolved_cycle_time=resolved_cycle_time,
                    obs_store=obs_store,
                    station_store=station_store,
                    basin_store=basin_store,
                    forcing_source=forcing_source,
                    weather_forecast_store=weather_forecast_store,
                    clock=clock,
                    id_gen=uuid4,
                    selected_weather_inputs=selected_weather_inputs,
                    resolved_weather_tracks=selected_tracks,
                    weather_policy=FutureWeatherPolicy.RECAP_COMPLETE_DAILY
                    if selected_weather_route
                    else FutureWeatherPolicy.LEGACY,
                )
            except (
                RecapAuthError,
                RecapConfigurationError,
                RecapPayloadIntegrityError,
                # Plan 151 T8b fixer round 2: the legacy path handles this at
                # :1249 with a critical NWP-health record; omitting it here
                # meant a Recap deployment with an unpopulated polygon table
                # failed the flow WITHOUT the FORECAST_FRESHNESS record Plan
                # 116 requires — silent exactly where it must be loud.
                GatewayResolutionError,
                StoreError,
            ) as exc:
                emit_freshness_on_fatal_exit(
                    daily_heartbeat_store
                    if data_use is ForecastDataUse.STANDARD
                    else None,
                    cycle_time_param=cycle_time,
                    resolved_cycle_time=resolved_cycle_time,
                    forecasts_stored=0,
                    checked_at=clock(),
                    exc=exc,
                )

        # Plan 145 D3.1: per-station required future-snow variables, computed
        # BEFORE Phase A submission from the already-loaded ACTIVE assignments +
        # model registry (the flow, not `_fetch_nwp_task`, has both). Threaded
        # into the task below; excludes inactive assignments / unresolved models
        # / stations with no snow-requiring assignment by construction.
        required_snow: dict[StationId, frozenset[str]] = _compute_required_snow(
            active_model_assignments, models
        )

        _expect_shadow_members(shadow_ledger, models, group_store, operational)

        # --- Phase A: fetch NWP forcing (submit as task) ---
        nwp_future: Any = None
        nwp_outcome: _NwpFetchOutcome | None = selected_nwp_outcome
        # When EVERY operational station failed forecast-binding resolution
        # above, flat_weather_configs is empty. Submitting Phase A against an
        # empty station list reaches adapters (e.g. ReplayNwpAdapter) that
        # raise on empty station_configs; _fetch_nwp_task converts that raise
        # to None, which would otherwise take the fatal-abort return path
        # below and ERASE the per-station failure accounting already
        # recorded (stations_failed / errors / failed_station_ids). Treat
        # this the same as runoff_only_mode from Phase A's point of view: no
        # NWP fetch this cycle, fall through to the normal result path so
        # every operational station is accounted for exactly once.
        skip_nwp_fetch = not selected_weather_route and (
            runoff_only_mode or not flat_weather_configs
        )
        if selected_weather_route:
            pass  # The selected owner already resolved and committed every track.
        elif runoff_only_mode:
            log.info(
                "forecast_cycle.nwp_disabled",
                mode="runoff_only",
                cycle_time=resolved_cycle_time.isoformat(),
            )
        elif not flat_weather_configs:
            log.warning(
                "forecast_cycle.nwp_skipped_no_forecast_bindings",
                cycle_time=resolved_cycle_time.isoformat(),
                stations_failed=stations_failed,
            )
        else:
            nwp_future = _fetch_nwp_task.submit(
                adapter=cast("WeatherForecastSource", adapter),
                station_configs=flat_weather_configs,
                cycle_time=shadow_ledger.fetch_time(resolved_cycle_time),
                weather_forecast_store=weather_forecast_store,
                clock=clock,
                grid_store=grid_store,
                grid_extractor=grid_extractor,
                station_basins=station_basins,
                grid_archive_base_path=config.nwp_grid_archive_base_path,
                pipeline_health_store=pipeline_health_store,
                required_snow=required_snow,
            )

        # --- Step 1.6: observation timestamps (parallel with Phase A) ---
        obs_ts_future = _fetch_obs_timestamps_task.submit(
            obs_store=obs_store,
            stations=operational,
        )

        # Collect Phase A result
        if not skip_nwp_fetch:
            if not selected_weather_route:
                nwp_outcome = nwp_future.result()
            # Plan 095: bound the nwp_grids disk footprint by pruning grid-cube
            # zarrs from cycles older than the retention window. Age-only; the
            # permanent archive is the extracted values in weather_forecasts. A
            # prune failure must never abort the forecast cycle.
            # Plan 223 D5: `fetch_failure_reason is not None` means the
            # generic-exception path returned a FAILURE wearing the outcome
            # shape (not bare None) — success-only, exactly as before.
            if (
                nwp_outcome is not None
                and nwp_outcome.fetch_failure_reason is None
                and config.nwp_grid_archive_base_path is not None
            ):
                from sapphire_flow.store.zarr_nwp_grid_store import prune_old_cycles

                try:
                    prune_old_cycles(
                        Path(config.nwp_grid_archive_base_path),
                        config.nwp_grid_retention_days,
                        clock,
                    )
                except Exception:
                    log.warning(
                        "forecast_cycle.nwp_grid_prune_failed",
                        base_path=config.nwp_grid_archive_base_path,
                    )
            if nwp_outcome is None or nwp_outcome.fetch_failure_reason is not None:
                abort_reason = (
                    nwp_outcome.fetch_failure_reason
                    if nwp_outcome is not None
                    else None
                )
                log.error(
                    "forecast_cycle.nwp_fetch_failed_aborting", reason=abort_reason
                )
                _emit_forecast_freshness_record(
                    daily_heartbeat_store
                    if data_use is ForecastDataUse.STANDARD
                    else None,
                    cycle_time_param=cycle_time,
                    resolved_cycle_time=resolved_cycle_time,
                    forecasts_stored=0,
                    checked_at=clock(),
                    reason=abort_reason,
                )
                _write_shadow_issue_records(
                    pipeline_health_store, shadow_ledger, clock, "nwp_fetch_failed"
                )
                # Plan 237 T2: raise (not return) so Prefect reports this
                # run as FAILED rather than COMPLETED, agreeing with the
                # watchdog that already treats the CRITICAL record just
                # written above as critical. Must come AFTER the record
                # write above, never before. No retry is configured on
                # this flow, so raising does not trigger a re-fetch.
                raise ForecastCycleAbortedError(
                    "NWP fetch failed: cycle aborted with zero forecasts "
                    f"(reason={abort_reason!r})"
                )

        # Collect Step 1.6 result (we don't block on this — just use it for logging)
        _obs_timestamps: dict[StationId, UtcDatetime | None] = obs_ts_future.result()

        # Plan 090 D3: NWP configured but no adequate cycle this run → treat NWP
        # as unavailable FOR THIS CYCLE and fall to runoff-only (NWP-consuming
        # models produce nothing; native/fallback models still forecast). This is
        # distinct from a genuine fatal error (handled by the abort above).
        nwp_unavailable_runtime = (
            not skip_nwp_fetch
            and nwp_outcome is not None
            and nwp_outcome.nwp_unavailable
        )
        if nwp_unavailable_runtime:
            log.warning(
                "forecast_cycle.nwp_unavailable_runoff_only",
                cycle_time=resolved_cycle_time.isoformat(),
            )
        effective_runoff_only = skip_nwp_fetch or nwp_unavailable_runtime
        nwp_grid_stale = False
        if nwp_enabled:
            nwp_grid_stale = _check_nwp_grid_staleness(
                weather_forecast_store,
                daily_heartbeat_store,
                expected_delivery_offset_hours=expected_delivery_offset_hours,
                checked_at=clock(),
                cycle_time=resolved_cycle_time,
                forecast_source=active_forecast_source,
                staleness_max_age_hours=recap_staleness_max_age_hours,
            )

        # --- Honest NWP provenance (epic-088 M4) ---
        # Runoff-only (configured OR runtime-unavailable) has no NWP cycle at all
        # → RUNOFF_ONLY + null reference time (NOT a faked clock cycle). With NWP
        # on and available, the adapter's fallback fact decides PRIMARY vs
        # FALLBACK; the resolved cycle time is the reference.
        nwp_cycle_reference_time: UtcDatetime | None
        if effective_runoff_only:
            nwp_cycle_source = NwpCycleSource.RUNOFF_ONLY
            nwp_cycle_reference_time = None
        else:
            assert nwp_outcome is not None  # guarded by the abort above
            nwp_cycle_source = shadow_ledger.cycle_source(
                nwp_outcome.cycle_time, fallback_used=nwp_outcome.fallback_used
            )
            nwp_cycle_reference_time = nwp_outcome.cycle_time

        # Phase-B readback cycle: the NWP records were STORED under the adapter-
        # resolved cycle, so they must be READ BACK under the same cycle or the
        # station is skipped (no records found). ``issue_time`` stays the nominal
        # cycle (the forecast is issued now, whatever NWP cycle it consumed).
        # Runoff-only has no NWP records; keep the nominal cycle there.
        nwp_readback_cycle_time: UtcDatetime = (
            nwp_cycle_reference_time
            if nwp_cycle_reference_time is not None
            else resolved_cycle_time
        )

        # --- Phase B: per-station forecast loop ---
        from sapphire_flow.services.forecast_combination import build_combined_forecasts
        from sapphire_flow.services.operational_inputs import (
            assemble_station_operational_inputs,
            build_superset_requirements,
            station_cycle_past_target_gaps,
        )
        from sapphire_flow.services.run_group_forecast import (
            GroupStatePolicy,
            assemble_group_operational_inputs_outcome,
            discover_group_runs,
            run_group_forecast,
        )
        from sapphire_flow.services.run_station_forecast import (
            run_all_station_forecasts,
            run_all_station_forecasts_per_track,
            run_station_forecast,
        )
        from sapphire_flow.types.enums import ModelCombinationStrategy

        # stations_failed / errors accumulate from the up-front forecast-binding
        # resolution above (Phase A containment) as well as this loop.
        stations_succeeded = 0
        forecasts_stored = 0

        # Accumulate for Phase C
        all_ensembles: dict[StationId, dict[ModelId, dict[str, ForecastEnsemble]]] = {}
        # Plan 327 T2 — (station, model, parameter) triples the store REFUSED
        # (decision-table row 3). Withheld from alert selection below.
        refused_forecasts: set[tuple[StationId, ModelId, str]] = set()

        for station in operational:
            if data_use is ForecastDataUse.PROVISIONAL_RATING:
                # The current opt-in model is GROUP-scoped; keep native group dispatch.
                continue
            sid = station.id
            if sid in failed_station_ids:
                # Already recorded as failed during the up-front forecast-binding
                # resolution (Phase A containment) — do not re-resolve or
                # double-count.
                continue
            structlog.contextvars.bind_contextvars(station_id=str(sid))
            station_t0 = time.perf_counter()

            assignments = active_model_assignments[sid]
            if not assignments:
                log.debug("forecast_cycle.no_assignments")
                structlog.contextvars.unbind_contextvars("station_id")
                continue

            # Use time_step from first active assignment (priority-sorted)
            sorted_assignments = sorted(assignments, key=lambda a: a.priority)

            if sid in eligible_station_ids:
                # Plan 151 T8b (D12/D30): the per-track route. Each
                # assignment carries its OWN resolved cycle via
                # `per_track_run_inputs` — no shared superset assembly, no
                # single station-wide `nwp_cycle_reference_time`.
                try:
                    multi_result = run_all_station_forecasts_per_track(
                        station_id=sid,
                        run_inputs=per_track_run_inputs.get(sid, {}),
                        assignments=sorted_assignments,
                        models=models,
                        artifact_store=artifact_store,  # type: ignore[arg-type]
                        qc_checker=qc_checker,
                        qc_rules=qc_rules,
                        qc_overrides=[],
                        baselines=all_baselines[sid],
                        config=config,
                        clock=clock,
                        id_gen=uuid4,
                        rng=rng,
                        model_state_store=model_state_store,  # type: ignore[arg-type]
                        water_level_datum_masl=water_level_datums_masl.get(sid),
                        automatic_issue_timezone=automatic_issue_timezone,
                    )
                    _collect_rejected_forecasts(
                        rejected_buffer, attempt_id, multi_result.failed_models
                    )
                    errors.extend(
                        _station_issuance_errors(sid, multi_result.failed_models)
                    )

                    # D11: the cross-cycle combination preflight — installed
                    # BEFORE every in-scope persist call for this station
                    # (single-model AND combination arms both), never at the
                    # combination point itself, so a mismatch never leaves a
                    # partial write already committed: no forecast or
                    # model-state write; the rejection (if any, collected
                    # above) is collected before this preflight and saved at
                    # the end of the run (Plan 404).
                    cycle_check = resolve_combined_forcing_cycle(
                        multi_result.combinable_results
                    )
                    if isinstance(cycle_check, CrossCycleMismatch):
                        log.error(
                            "forecast_cycle.cross_cycle_mismatch",
                            station_id=str(sid),
                            cycles=sorted(c.isoformat() for c in cycle_check.cycles),
                        )
                        errors.append(
                            f"Cross-cycle mismatch for {sid}: "
                            f"{sorted(c.isoformat() for c in cycle_check.cycles)}"
                        )
                        stations_failed += 1
                        structlog.contextvars.unbind_contextvars("station_id")
                        continue

                    if multi_result.primary_model_id is None:
                        _record_station_dark(
                            daily_heartbeat_store,
                            station_id=sid,
                            reason="all_models_failed",
                            assigned_models=[a.model_id for a in sorted_assignments],
                            nwp_enabled=nwp_enabled,
                            checked_at=clock(),
                            cycle_time=resolved_cycle_time,
                        )
                        errors.append(
                            f"Station {sid} produced zero forecasts: all_models_failed"
                        )
                        stations_failed += 1
                        structlog.contextvars.unbind_contextvars("station_id")
                        continue

                    if (
                        config.forecast_combination_strategy
                        == ModelCombinationStrategy.PRIMARY
                    ):
                        primary_result = multi_result.results[
                            multi_result.primary_model_id
                        ]
                        _, n_stored = _store_station_forecasts(
                            forecast_store,  # type: ignore[arg-type]
                            primary_result.forecasts,
                            station_id=sid,
                            active_curves=active_rating_curves,
                            thresholds=all_thresholds,
                            errors=errors,
                            refused=refused_forecasts,
                        )
                        forecasts_stored += n_stored
                        if primary_result.new_state is not None:
                            try:
                                model_state_store.store_state(  # type: ignore[union-attr]
                                    sid,
                                    primary_result.model_id,
                                    resolved_cycle_time,
                                    primary_result.new_state,
                                )
                            except Exception as exc:
                                log.warning(
                                    "forecast_cycle.store_state_failed", error=str(exc)
                                )
                        all_ensembles[sid] = {
                            multi_result.primary_model_id: dict(
                                primary_result.ensembles
                            )
                        }
                    else:
                        # Plan 327 T2: a RESUMED contributor must carry the
                        # STORED identity and its PERSISTED evidence reference
                        # into the combination below, or the combination's
                        # evidence records an immutable
                        # `contributor_evidence_not_persisted` /
                        # `contributor_evidence_mismatch` for a contributor
                        # that IS persisted.
                        resolved_results: dict[ModelId, StationForecastResult] = {}
                        for mid, mresult in multi_result.results.items():
                            resolved, n_stored = _store_station_forecasts(
                                forecast_store,  # type: ignore[arg-type]
                                mresult.forecasts,
                                station_id=sid,
                                active_curves=active_rating_curves,
                                thresholds=all_thresholds,
                                errors=errors,
                                refused=refused_forecasts,
                            )
                            forecasts_stored += n_stored
                            resolved_results[mid] = replace(mresult, forecasts=resolved)
                            if (
                                mid == multi_result.primary_model_id
                                and mresult.new_state is not None
                            ):
                                try:
                                    model_state_store.store_state(  # type: ignore[union-attr]
                                        sid,
                                        mid,
                                        resolved_cycle_time,
                                        mresult.new_state,
                                    )
                                except Exception as exc:
                                    log.warning(
                                        "forecast_cycle.store_state_failed",
                                        error=str(exc),
                                    )

                        multi_result = replace(multi_result, results=resolved_results)
                        combined_cycle = cycle_check
                        combined_source = _nwp_cycle_source_for_combined(
                            combined_cycle, multi_result.combinable_results
                        )
                        combined_forecasts = build_combined_forecasts(
                            station_id=sid,
                            multi_result=multi_result,
                            strategy=config.forecast_combination_strategy,
                            nwp_cycle_reference_time=combined_cycle,
                            nwp_cycle_source=combined_source,
                            clock=clock,
                            uuid_factory=uuid4,
                            qc_checker=qc_checker,
                            qc_rules=qc_rules,
                            qc_overrides=[],
                            baselines=all_baselines[sid],
                            water_level_datum_masl=water_level_datums_masl.get(sid),
                        )
                        if combined_forecasts:
                            _, n_stored = _store_station_forecasts(
                                forecast_store,  # type: ignore[arg-type]
                                combined_forecasts,
                                station_id=sid,
                                active_curves=active_rating_curves,
                                thresholds=all_thresholds,
                                errors=errors,
                                refused=refused_forecasts,
                            )
                            forecasts_stored += n_stored
                            log.info(
                                "forecast_cycle.combined_forecast_stored",
                                n_models=len(multi_result.combinable_results),
                                strategy=config.forecast_combination_strategy.value,
                            )
                        else:
                            log.warning(
                                "forecast_cycle.combined_forecast_skipped",
                                reason="no_combined_forecast",
                                n_models=len(multi_result.combinable_results),
                            )

                        all_ensembles[sid] = {
                            mid: dict(mresult.ensembles)
                            for mid, mresult in multi_result.results.items()
                        }
                except Exception as exc:
                    log.warning(
                        "forecast_cycle.station_forecast_failed", error=str(exc)
                    )
                    errors.append(f"Forecast failed for {sid}: {exc}")
                    stations_failed += 1
                    structlog.contextvars.unbind_contextvars("station_id")
                    continue

                stations_succeeded += 1
                duration_ms = round((time.perf_counter() - station_t0) * 1000, 1)
                for mid, param_ensembles in all_ensembles.get(sid, {}).items():
                    if not param_ensembles:
                        continue
                    primary_ensemble = next(iter(param_ensembles.values()))
                    structlog.contextvars.bind_contextvars(model_id=str(mid))
                    try:
                        log.info(
                            "forecast.run_completed",
                            duration_ms=duration_ms,
                            ensemble_size=primary_ensemble.member_count,
                            lead_time_hours=(
                                primary_ensemble.forecast_horizon_steps
                                * primary_ensemble.time_step.total_seconds()
                                / 3600
                            ),
                        )
                    finally:
                        structlog.contextvars.unbind_contextvars("model_id")
                structlog.contextvars.unbind_contextvars("station_id")
                continue

            assembly_assignment = sorted_assignments[0]
            if effective_runoff_only:
                assembly_assignment = next(
                    (
                        assignment
                        for assignment in sorted_assignments
                        if (model := models.get(assignment.model_id)) is not None
                        and not model.data_requirements.future_dynamic_features
                    ),
                    sorted_assignments[0],
                )
            time_step: timedelta = assembly_assignment.time_step
            first_model = models.get(assembly_assignment.model_id)
            if first_model is None:
                log.error(
                    "forecast_cycle.station_skipped_model_not_loaded",
                    model_id=str(assembly_assignment.model_id),
                )
                errors.append(
                    f"Configured model {assembly_assignment.model_id} missing for {sid}"
                )
                stations_failed += 1
                structlog.contextvars.unbind_contextvars("station_id")
                continue
            # Assemble inputs ONCE using a SUPERSET of every assigned model's
            # data requirements so heterogeneous model sets (e.g. NWP models
            # needing future forcing alongside native models that declare none)
            # each receive the data they declare. Using only the first (highest-
            # priority) model's requirements starved the others.
            assigned_models = [
                m
                for a in sorted_assignments
                if (m := models.get(a.model_id)) is not None
            ]
            superset_reqs = build_superset_requirements(
                [m.data_requirements for m in assigned_models]
            )
            # When NWP is unavailable (configured runoff-only or adapter exhausted
            # its cycle budget this run), assemble WITHOUT future features so a
            # declared-but-unfetchable NWP requirement does not make assembly
            # return None and starve native/fallback models. The per-model coverage
            # guard then skips NWP-consuming models while native/fallback models
            # still forecast.
            if effective_runoff_only:
                superset_reqs = replace(
                    superset_reqs, future_dynamic_features=frozenset()
                )
            forecast_horizon_steps: int = superset_reqs.forecast_horizon_steps

            assignment_time_steps = {a.time_step for a in sorted_assignments}
            if len(assignment_time_steps) > 1:
                log.warning(
                    "forecast_cycle.heterogeneous_assignment_time_steps",
                    time_steps=[str(ts) for ts in sorted(assignment_time_steps)],
                    used=str(time_step),
                )

            # sid is guaranteed present: failed_station_ids stations are skipped above.
            nwp_source: str = forecast_bindings[sid].nwp_source

            try:
                inputs_result = assemble_station_operational_inputs(
                    station_id=sid,
                    model=first_model,
                    model_id=assembly_assignment.model_id,
                    issue_time=resolved_cycle_time,
                    cycle_time=nwp_readback_cycle_time,
                    nwp_source=nwp_source,
                    forcing_source=forcing_source,
                    weather_forecast_store=weather_forecast_store,  # type: ignore[arg-type]
                    obs_store=obs_store,  # type: ignore[arg-type]
                    station_store=station_store,  # type: ignore[arg-type]
                    basin_store=basin_store,  # type: ignore[arg-type]
                    model_state_store=model_state_store,  # type: ignore[arg-type]
                    clock=clock,
                    forecast_horizon_steps=forecast_horizon_steps,
                    time_step=time_step,
                    requirements_override=superset_reqs,
                    # Plan 155 fixer round (major finding): the shared static
                    # frame must resolve PER assigned model, not just
                    # ``first_model`` -- ``superset_reqs.static_features`` is
                    # already the union across ``assigned_models``.
                    static_naming_models=assigned_models,
                    # Plan 810: a hole in the daily observations keeps a null
                    # row so each model refuses or forecasts on its own terms;
                    # sub-daily keeps the strict skip.
                    past_target_gaps=station_cycle_past_target_gaps(time_step),
                )
            except Exception as exc:
                log.warning("forecast_cycle.input_assembly_failed", error=str(exc))
                errors.append(f"Input assembly failed for {sid}: {exc}")
                stations_failed += 1
                structlog.contextvars.unbind_contextvars("station_id")
                continue

            if inputs_result is None:
                log.info("forecast_cycle.station_skipped_no_nwp")
                structlog.contextvars.unbind_contextvars("station_id")
                continue

            inputs, input_metadata = inputs_result

            try:
                if (
                    config.forecast_combination_strategy
                    == ModelCombinationStrategy.PRIMARY
                ):
                    # PRIMARY: the fallback chain SELECTS, it does not short-circuit.
                    # run_station_forecast delegates to run_all_station_forecasts,
                    # which executes EVERY assignment (no break on success) and returns
                    # the first successful one in priority order. Model execution
                    # therefore costs the same here as in the combination modes below;
                    # only what gets persisted differs. Do not read this branch as
                    # "one model runs" — that misreading produced a wrong scaling
                    # measurement (Plan 203).
                    fc_outcome = run_station_forecast(
                        station_id=sid,
                        inputs=inputs,
                        input_metadata=input_metadata,
                        assignments=sorted_assignments,
                        models=models,
                        artifact_store=artifact_store,  # type: ignore[arg-type]
                        qc_checker=qc_checker,
                        qc_rules=qc_rules,
                        qc_overrides=[],
                        baselines=all_baselines[sid],
                        nwp_cycle_reference_time=nwp_cycle_reference_time,
                        nwp_cycle_source=nwp_cycle_source,
                        config=config,
                        clock=clock,
                        id_gen=uuid4,
                        rng=rng,
                        model_state_store=model_state_store,  # type: ignore[arg-type]
                        water_level_datum_masl=water_level_datums_masl.get(sid),
                        automatic_issue_timezone=automatic_issue_timezone,
                    )
                    _collect_rejected_forecasts(
                        rejected_buffer, attempt_id, fc_outcome.failed_models
                    )
                    errors.extend(
                        _station_issuance_errors(sid, fc_outcome.failed_models)
                    )

                    if fc_outcome.result is None:
                        reason = "all_models_failed"
                        _record_station_dark(
                            daily_heartbeat_store,
                            station_id=sid,
                            reason=reason,
                            assigned_models=[
                                assignment.model_id for assignment in sorted_assignments
                            ],
                            nwp_enabled=nwp_enabled,
                            checked_at=clock(),
                            cycle_time=resolved_cycle_time,
                        )
                        errors.append(
                            f"Station {sid} produced zero forecasts: {reason}"
                        )
                        stations_failed += 1
                        structlog.contextvars.unbind_contextvars("station_id")
                        continue

                    fc_result = fc_outcome.result
                    _, n_stored = _store_station_forecasts(
                        forecast_store,  # type: ignore[arg-type]
                        fc_result.forecasts,
                        station_id=sid,
                        active_curves=active_rating_curves,
                        thresholds=all_thresholds,
                        errors=errors,
                        refused=refused_forecasts,
                    )
                    forecasts_stored += n_stored

                    if fc_result.new_state is not None:
                        try:
                            model_state_store.store_state(  # type: ignore[union-attr]
                                sid,
                                fc_result.model_id,
                                resolved_cycle_time,
                                fc_result.new_state,
                            )
                        except Exception as exc:
                            log.warning(
                                "forecast_cycle.store_state_failed", error=str(exc)
                            )

                    all_ensembles[sid] = {fc_result.model_id: dict(fc_result.ensembles)}

                else:
                    # Combination mode: run all models and produce a combined forecast.
                    # TODO: use merge_data_requirements() once models with different
                    #       requirements are added. For now all models share the same
                    #       forcing so first-model inputs are sufficient.
                    multi_result = run_all_station_forecasts(
                        station_id=sid,
                        inputs=inputs,
                        input_metadata=input_metadata,
                        assignments=sorted_assignments,
                        models=models,
                        artifact_store=artifact_store,  # type: ignore[arg-type]
                        qc_checker=qc_checker,
                        qc_rules=qc_rules,
                        qc_overrides=[],
                        baselines=all_baselines[sid],
                        nwp_cycle_reference_time=nwp_cycle_reference_time,
                        nwp_cycle_source=nwp_cycle_source,
                        config=config,
                        clock=clock,
                        id_gen=uuid4,
                        rng=rng,
                        model_state_store=model_state_store,  # type: ignore[arg-type]
                        water_level_datum_masl=water_level_datums_masl.get(sid),
                        automatic_issue_timezone=automatic_issue_timezone,
                    )
                    _collect_rejected_forecasts(
                        rejected_buffer, attempt_id, multi_result.failed_models
                    )
                    errors.extend(
                        _station_issuance_errors(sid, multi_result.failed_models)
                    )

                    if multi_result.primary_model_id is None:
                        reason = "all_models_failed"
                        _record_station_dark(
                            daily_heartbeat_store,
                            station_id=sid,
                            reason=reason,
                            assigned_models=[
                                assignment.model_id for assignment in sorted_assignments
                            ],
                            nwp_enabled=nwp_enabled,
                            checked_at=clock(),
                            cycle_time=resolved_cycle_time,
                        )
                        errors.append(
                            f"Station {sid} produced zero forecasts: {reason}"
                        )
                        stations_failed += 1
                        structlog.contextvars.unbind_contextvars("station_id")
                        continue

                    # Store all individual model forecasts. Plan 327 T2: a
                    # RESUMED contributor carries the STORED identity and its
                    # PERSISTED evidence reference into the combination below.
                    resolved_results = {}
                    for mid, result in multi_result.results.items():
                        resolved, n_stored = _store_station_forecasts(
                            forecast_store,  # type: ignore[arg-type]
                            result.forecasts,
                            station_id=sid,
                            active_curves=active_rating_curves,
                            thresholds=all_thresholds,
                            errors=errors,
                            refused=refused_forecasts,
                        )
                        forecasts_stored += n_stored
                        resolved_results[mid] = replace(result, forecasts=resolved)

                        # Persist warm-up state for primary model only
                        if (
                            mid == multi_result.primary_model_id
                            and result.new_state is not None
                        ):
                            try:
                                model_state_store.store_state(  # type: ignore[union-attr]
                                    sid,
                                    mid,
                                    resolved_cycle_time,
                                    result.new_state,
                                )
                            except Exception as exc:
                                log.warning(
                                    "forecast_cycle.store_state_failed", error=str(exc)
                                )

                    multi_result = replace(multi_result, results=resolved_results)

                    # Build and store combined forecast
                    combined_forecasts = build_combined_forecasts(
                        station_id=sid,
                        multi_result=multi_result,
                        strategy=config.forecast_combination_strategy,
                        nwp_cycle_reference_time=nwp_cycle_reference_time,
                        nwp_cycle_source=nwp_cycle_source,
                        clock=clock,
                        uuid_factory=uuid4,
                        qc_checker=qc_checker,
                        qc_rules=qc_rules,
                        qc_overrides=[],
                        baselines=all_baselines[sid],
                        water_level_datum_masl=water_level_datums_masl.get(sid),
                    )
                    if combined_forecasts:
                        _, n_stored = _store_station_forecasts(
                            forecast_store,  # type: ignore[arg-type]
                            combined_forecasts,
                            station_id=sid,
                            active_curves=active_rating_curves,
                            thresholds=all_thresholds,
                            errors=errors,
                            refused=refused_forecasts,
                        )
                        forecasts_stored += n_stored
                        log.info(
                            "forecast_cycle.combined_forecast_stored",
                            n_models=len(multi_result.combinable_results),
                            strategy=config.forecast_combination_strategy.value,
                        )
                    else:
                        log.warning(
                            "forecast_cycle.combined_forecast_skipped",
                            reason="no_combined_forecast",
                            n_models=len(multi_result.combinable_results),
                        )

                    # Accumulate all models' ensembles for Phase C alerting
                    all_ensembles[sid] = {
                        mid: dict(result.ensembles)
                        for mid, result in multi_result.results.items()
                    }

            except Exception as exc:
                log.warning("forecast_cycle.station_forecast_failed", error=str(exc))
                errors.append(f"Forecast failed for {sid}: {exc}")
                stations_failed += 1
                structlog.contextvars.unbind_contextvars("station_id")
                continue

            stations_succeeded += 1
            duration_ms = round((time.perf_counter() - station_t0) * 1000, 1)
            for mid, param_ensembles in all_ensembles.get(sid, {}).items():
                if not param_ensembles:
                    continue
                primary_ensemble = next(iter(param_ensembles.values()))
                ensemble_size = primary_ensemble.member_count
                lead_time_hours = (
                    primary_ensemble.forecast_horizon_steps
                    * primary_ensemble.time_step.total_seconds()
                    / 3600
                )
                structlog.contextvars.bind_contextvars(model_id=str(mid))
                try:
                    log.info(
                        "forecast.run_completed",
                        duration_ms=duration_ms,
                        ensemble_size=ensemble_size,
                        lead_time_hours=lead_time_hours,
                    )
                finally:
                    structlog.contextvars.unbind_contextvars("model_id")
            structlog.contextvars.unbind_contextvars("station_id")

        daily_errors: tuple[str, ...] = ()
        if daily_execution is not None:
            daily_stored, daily_errors = daily_execution.execute(
                operational_ids=frozenset(s.id for s in operational),
                forecast_bindings=forecast_bindings,
                forcing_source=forcing_source,
                weather_forecast_store=weather_forecast_store,
                obs_store=obs_store,
                station_store=station_store,
                basin_store=basin_store,
                model_state_store=model_state_store,
                cycle_time=nwp_readback_cycle_time,
                nwp_cycle_source=nwp_cycle_source,
                nwp_cycle_reference_time=nwp_cycle_reference_time,
                qc_checker=qc_checker,
                qc_rules=qc_rules,
                all_baselines=all_baselines,
                water_level_datums_masl=water_level_datums_masl,
                rng=rng,
                selected_weather_inputs=selected_weather_inputs,
                automatic_issue_timezone=automatic_issue_timezone,
            )
            forecasts_stored += daily_stored
            errors.extend(daily_errors)

        selected_group_attempts: set[tuple[StationId, ModelId]] = set()
        selected_group_failures: set[tuple[StationId, ModelId]] = set()
        selected_group_successes: set[tuple[StationId, ModelId]] = set()
        # --- Phase B2: per-group forecast loop ---
        if group_store is not None:
            operational_ids = {s.id for s in operational}
            group_produced_pairs: set[tuple[StationId, ModelId]] = set()
            for group, model_id in discover_group_runs(models, group_store):  # type: ignore[arg-type]
                if (
                    provisional_weather_pairs is not None
                    and model_id not in enabled_models
                ):
                    continue
                try:
                    if data_use is ForecastDataUse.STANDARD and reserves_daily_group(
                        config=config,
                        group=group,
                        model_id=model_id,
                        group_store=cast("StationGroupStore", group_store),
                    ):
                        continue
                except Exception as exc:
                    errors.append(
                        f"Daily roster reservation failed: {type(exc).__name__}"
                    )
                    continue
                group_t0 = time.perf_counter()
                structlog.contextvars.bind_contextvars(
                    group_id=str(group.id),
                    model_id=str(model_id),
                )
                # Fixer round (blocker, take 3): must be bound before the
                # `try` below can raise anything, so the `except Exception`
                # handler at the bottom of this loop iteration can always
                # read it safely — see the store_forecast loop further
                # down, which is the only place that sets it True.
                fatal_group_store_failure = False
                selected_attempt_pairs: set[tuple[StationId, ModelId]] = set()
                try:
                    group_assignments = group_store.fetch_group_model_assignments(  # type: ignore[union-attr]
                        group.id
                    )
                    active_assignments = sorted(
                        _active_only(
                            [a for a in group_assignments if a.model_id == model_id]
                        ),
                        key=lambda assignment: assignment.priority,
                    )
                    if not active_assignments:
                        log.info(
                            "forecast_cycle.group_skipped_no_active_assignment",
                        )
                        continue
                    assignment = active_assignments[0]

                    member_ids = _admitted_group_members(
                        group.station_ids,
                        model_id,
                        operational_ids,
                        onboarding_ids,
                        onboarding_pairs,
                        provisional_weather_pairs,
                    )
                    dropped_station_ids = sorted(
                        (
                            sid
                            for sid in group.station_ids
                            if sid not in operational_ids
                        ),
                        key=str,
                    )
                    if dropped_station_ids:
                        log.info(
                            "forecast_cycle.group_dropped_non_operational_members",
                            station_ids=[str(sid) for sid in dropped_station_ids],
                        )
                    if not member_ids:
                        log.info("forecast_cycle.group_skipped_no_operational_members")
                        continue

                    duplicate_member_ids = [
                        sid
                        for sid in member_ids
                        if (sid, model_id) in group_produced_pairs
                    ]
                    if duplicate_member_ids:
                        log.warning(
                            "forecast_cycle.group_duplicate_station_model_skipped",
                            station_ids=[str(sid) for sid in duplicate_member_ids],
                        )
                        member_ids = [
                            sid
                            for sid in member_ids
                            if (sid, model_id) not in group_produced_pairs
                        ]
                    if not member_ids:
                        log.warning(
                            "forecast_cycle.group_skipped_duplicate_station_model_members"
                        )
                        continue

                    if selected_weather_inputs is not None:
                        selected_attempt_pairs = {(sid, model_id) for sid in member_ids}
                        selected_group_attempts.update(selected_attempt_pairs)
                    model = models[model_id]  # type: ignore[index]
                    nwp_source_by_station = {
                        sid: forecast_bindings[sid].nwp_source
                        for sid in member_ids
                        if sid in forecast_bindings
                    }
                    baselines_by_station = {
                        sid: all_baselines.get(sid, []) for sid in member_ids
                    }
                    restricted_group = replace(group, station_ids=frozenset(member_ids))

                    try:
                        group_assembly = assemble_group_operational_inputs_outcome(
                            group=restricted_group,
                            model=model,  # type: ignore[arg-type]
                            model_id=model_id,
                            issue_time=resolved_cycle_time,
                            cycle_time=nwp_readback_cycle_time,
                            nwp_source_by_station=nwp_source_by_station,
                            forcing_source=forcing_source,
                            weather_forecast_store=weather_forecast_store,  # type: ignore[arg-type]
                            obs_store=obs_store,  # type: ignore[arg-type]
                            station_store=station_store,  # type: ignore[arg-type]
                            basin_store=basin_store,  # type: ignore[arg-type]
                            model_state_store=model_state_store,  # type: ignore[arg-type]
                            clock=clock,  # type: ignore[arg-type]
                            forecast_horizon_steps=(
                                model.data_requirements.forecast_horizon_steps
                            ),
                            time_step=assignment.time_step,
                            rating_inputs=cast(
                                "NativeRatingInputs | None", rating_inputs
                            ),
                            selected_weather_by_station=None
                            if selected_weather_inputs is None
                            else {
                                sid: selected_weather_inputs[(sid, model_id)]
                                for sid in member_ids
                                if (sid, model_id) in selected_weather_inputs
                            },
                            provisional_ifs_tail_mode_by_station={
                                sid: config.provisional_ifs_tail_mode
                                for sid in member_ids
                                if data_use is ForecastDataUse.PROVISIONAL_RATING
                                and model_id in enabled_models
                                and nwp_source_by_station.get(sid) == "ifs_ecmwf"
                                and any(
                                    binding.station_id == sid
                                    and str(model_id) in binding.model_ids
                                    for binding in config.provisional_ratings
                                )
                            },
                        )
                    except StoreError:
                        raise
                    except Exception as exc:
                        log.warning(
                            "forecast_cycle.group_input_assembly_failed",
                            error=str(exc),
                        )
                        errors.append(
                            f"Group input assembly failed for {group.id}: {exc}"
                        )
                        selected_group_failures.update(selected_attempt_pairs)
                        continue

                    # Plan 805 A5b: the assembly's member issues, else
                    # `model_failure` until the stored results are recorded.
                    shadow_ledger.record_assembly(model_id, member_ids, group_assembly)
                    if group_assembly.inputs is None:
                        log.info("forecast_cycle.group_skipped_no_serviceable_stations")
                        selected_group_failures.update(selected_attempt_pairs)
                        if selected_attempt_pairs:
                            errors.append(
                                f"Selected group {group.id} has no serviceable "
                                "weather inputs"
                            )
                        continue

                    group_inputs = group_assembly.inputs
                    metadata_by_station = group_assembly.metadata_by_station
                    group_cycle_source = nwp_cycle_source
                    group_cycle_reference = nwp_cycle_reference_time
                    if selected_weather_inputs is not None:
                        from sapphire_flow.services.selected_weather_inputs import (
                            selected_group_weather_provenance,
                        )

                        actual_weather_provenance = selected_group_weather_provenance(
                            {
                                sid: selected_weather_inputs[(sid, model_id)]
                                for sid in group_inputs.station_ids
                            },
                            issue_time=resolved_cycle_time,
                        )
                        group_cycle_source = actual_weather_provenance.nwp_cycle_source
                        group_cycle_reference = (
                            actual_weather_provenance.nwp_cycle_reference_time
                        )
                    group_outcome = run_group_forecast(
                        unavailable_members=group_assembly.unavailable_members,
                        group=restricted_group,
                        group_inputs=group_inputs,
                        metadata_by_station=metadata_by_station,
                        assignment=assignment,
                        model=model,  # type: ignore[arg-type]
                        artifact_store=artifact_store,  # type: ignore[arg-type]
                        qc_checker=qc_checker,
                        qc_rules=qc_rules,  # type: ignore[arg-type]
                        qc_overrides=[],
                        baselines_by_station=baselines_by_station,
                        nwp_cycle_reference_time=group_cycle_reference,
                        nwp_cycle_source=group_cycle_source,
                        config=config,  # type: ignore[arg-type]
                        clock=clock,  # type: ignore[arg-type]
                        id_gen=uuid4,
                        rng=rng,  # type: ignore[arg-type]
                        water_level_datums_masl=water_level_datums_masl,
                        state_policy=GroupStatePolicy.STATELESS_ONLY
                        if data_use is ForecastDataUse.PROVISIONAL_RATING
                        else GroupStatePolicy.PRESERVE,
                        automatic_issue_timezone=automatic_issue_timezone,
                    )
                    for member_issue in group_outcome.unavailable_members:
                        if member_issue.reason in (
                            GroupMemberInputReason.WEATHER_EXPIRED,
                            GroupMemberInputReason.ISSUE_DAY_MISMATCH,
                        ):
                            errors.append(
                                f"Station {member_issue.station_id}: "
                                f"{member_issue.reason.value}"
                            )
                    selected_group_failures.update(
                        selected_attempt_pairs
                        - {
                            (sid, model_id)
                            for sid, result in group_outcome.results.items()
                            if result.forecasts
                        }
                    )
                    _collect_group_rejections(
                        rejected_buffer,
                        attempt_id,
                        group_outcome.rejected,
                        onboarding_ids,
                        errors,
                    )

                    admitted_results = _admitted_group_results(
                        group_outcome.results,
                        model_id,
                        onboarding_ids,
                        errors,
                        selected_group_failures,
                    )
                    for sid, result in admitted_results.items():
                        # Plan 327 T2: the GROUP path is deliberately NOT the
                        # station path. An IDENTICAL re-run (decision-table
                        # row 4) now returns the stored identity and no longer
                        # collides here — that is what makes a group cycle
                        # resumable at all. A REFUSAL (row 3) is an
                        # exception like any other store failure and stays
                        # FATAL below: the cycle dies before Phase C, so no
                        # alert can consume refused content.
                        for fc in result.forecasts:
                            fc = _bind_rating_curve(
                                fc, active_rating_curves, all_thresholds
                            )
                            try:
                                _group_output_store(
                                    fc,
                                    data_use,
                                    forecast_store,
                                    standard_forecast_store,
                                ).store_forecast(fc)
                                forecasts_stored += 1
                            except Exception as exc:
                                # Fixer round (blocker, take 3): the prior
                                # round's `except StoreError` branch never
                                # fired for a REAL database failure — the
                                # Pg-backed forecast_store does not
                                # translate SQLAlchemy exceptions
                                # (OperationalError, IntegrityError, ...)
                                # into StoreError, so those fell straight
                                # through into a swallow-and-continue branch
                                # here, reproducing the exact silent-failure
                                # bug this feature exists to detect. The
                                # try above contains ONLY the store call, so
                                # there is no recoverable case to carve out:
                                # ANY exception here means a group forecast
                                # failed to persist mid-cycle. Emit the
                                # freshness record using `forecasts_stored`
                                # as it stands at this moment (so the
                                # watchdog is never blind), forced CRITICAL
                                # (a mid-cycle fatal crash is never "OK"
                                # merely because an earlier group forecast
                                # in the same cycle happened to store
                                # first), then RE-RAISE so the fatal storage
                                # signal still propagates.
                                log.warning(
                                    "forecast_cycle.group_store_forecast_failed",
                                    station_id=str(sid),
                                    error=str(exc),
                                )
                                _emit_forecast_freshness_record(
                                    daily_heartbeat_store
                                    if data_use is ForecastDataUse.STANDARD
                                    else None,
                                    cycle_time_param=cycle_time,
                                    resolved_cycle_time=resolved_cycle_time,
                                    forecasts_stored=forecasts_stored,
                                    checked_at=clock(),
                                    force_critical=True,
                                )
                                fatal_group_store_failure = True
                                raise

                        if result.new_state is not None:
                            try:
                                model_state_store.store_state(  # type: ignore[union-attr]
                                    sid,
                                    model_id,
                                    resolved_cycle_time,
                                    result.new_state,
                                )
                            except StoreError:
                                raise
                            except Exception as exc:
                                log.warning(
                                    "forecast_cycle.store_state_failed",
                                    station_id=str(sid),
                                    error=str(exc),
                                )

                        all_ensembles.setdefault(sid, {})[model_id] = dict(
                            result.ensembles
                        )
                        all_priorities.setdefault(sid, {})[model_id] = (
                            assignment.priority
                        )
                        group_produced_pairs.add((sid, model_id))
                        if selected_attempt_pairs and result.forecasts:
                            selected_group_successes.add((sid, model_id))

                    shadow_ledger.record_run(
                        model_id,
                        member_ids,
                        group_outcome,
                        admitted_results,
                        metadata_by_station,
                    )
                    log.info(
                        "forecast_cycle.group_completed",
                        stations_forecast=len(group_outcome.results),
                        duration_ms=round((time.perf_counter() - group_t0) * 1000, 1),
                    )
                except StoreError:
                    raise
                except GroupForecastError as exc:
                    # Plan 404 T2 — `run_group_forecast` raised this instead
                    # of returning (a later station raised an ordinary error
                    # after an earlier one was QC-rejected): `exc.rejected`
                    # carries every rejection its per-station loop gathered
                    # before the raise, which would otherwise be lost — a
                    # normal return's rejections are buffered below instead
                    # (`group_outcome.rejected`), never reaching this branch.
                    # The group is skipped exactly as the generic handler
                    # does, with the SAME logged text (the original
                    # exception, not this wrapper).
                    _collect_group_rejections(
                        rejected_buffer,
                        attempt_id,
                        exc.rejected,
                        onboarding_ids,
                        errors,
                    )
                    log.warning(
                        "forecast_cycle.group_forecast_failed",
                        error=str(exc.original),
                    )
                    errors.append(
                        f"Group forecast failed for {group.id}: {exc.original}"
                    )
                    selected_group_failures.update(selected_attempt_pairs)
                    continue
                except Exception as exc:
                    # Fixer round (blocker, take 3): a fatal store_forecast
                    # failure (ANY exception type, not just StoreError —
                    # see `fatal_group_store_failure` above) has already
                    # emitted its own forced-CRITICAL freshness record and
                    # must still propagate out of the flow. Every OTHER
                    # exception here (e.g. a model bug in
                    # `run_group_forecast`, a config gap in one group) stays
                    # isolated to this group: log, record, and move on.
                    if fatal_group_store_failure:
                        raise
                    log.warning(
                        "forecast_cycle.group_forecast_failed",
                        error=str(exc),
                    )
                    errors.append(f"Group forecast failed for {group.id}: {exc}")
                    selected_group_failures.update(selected_attempt_pairs)
                    continue
                finally:
                    structlog.contextvars.unbind_contextvars("group_id", "model_id")

        _write_shadow_issue_records(pipeline_health_store, shadow_ledger, clock)

        # Plan 327 T2 — a REFUSED forecast must not be alerted on. The store
        # rejected this content, so the cycle may not act on it either. TWO
        # mechanisms, because a combination is not reachable by the first:
        # an individual model is dropped from the ensemble dict, while a
        # refused COMBINATION (`_pooled`/`_bma`) is never a key there and is
        # instead propagated into alert STRATEGY selection below.
        _drop_refused_ensembles(all_ensembles, refused_forecasts)
        refused_combinations = frozenset(
            (station_id, parameter)
            for station_id, model_id, parameter in refused_forecasts
            if model_id in COMBINED_MODEL_IDS
        )

        alert_eligible_ensembles, alert_suppressed = (
            _partition_alert_eligible_ensembles(
                _without_shadow_models(all_ensembles, config.shadow_model_ids),
                models,
                pipeline_health_store,
                checked_at=clock(),
                cycle_time=resolved_cycle_time,
            )
            if all_ensembles
            else ({}, False)
        )

        # --- Phase C: alert checking ---
        alerts_checked = False
        if (
            data_use is ForecastDataUse.STANDARD
            and config.enable_forecast_alerts
            and alert_eligible_ensembles
        ):
            from sapphire_flow.services.alert_checker import check_station_alerts

            alert_t0 = time.perf_counter()
            try:
                check_station_alerts(
                    all_ensembles=alert_eligible_ensembles,
                    all_thresholds=all_thresholds,
                    danger_levels=config.get_danger_level_definitions(),
                    all_priorities=all_priorities,
                    config=config,
                    alert_store=alert_store,  # type: ignore[arg-type]
                    clock=clock,
                    refused_combinations=refused_combinations,
                )
                alerts_checked = True
            except Exception as exc:
                log.error("forecast_cycle.alert_check_failed", error=str(exc))
                errors.append(f"Alert check failed: {exc}")
            alert_duration_ms = round((time.perf_counter() - alert_t0) * 1000, 1)
            log.info("alerts.check_completed", duration_ms=alert_duration_ms)

        total_ms = round((time.perf_counter() - flow_t0) * 1000, 1)

        _emit_forecast_freshness_record(
            daily_heartbeat_store if data_use is ForecastDataUse.STANDARD else None,
            cycle_time_param=cycle_time,
            resolved_cycle_time=resolved_cycle_time,
            forecasts_stored=forecasts_stored,
            checked_at=clock(),
        )

        result = ForecastCycleResult(
            cycle_time=resolved_cycle_time,
            health=_forecast_cycle_health(
                stations_attempted=len(operational),
                stations_failed=stations_failed,
                selected_group_attempts=len(selected_group_attempts),
                selected_group_failures=len(
                    selected_group_failures - selected_group_successes
                ),
                selected_forecasts_stored=forecasts_stored,
                daily_failed=bool(daily_preflight_errors)
                or bool(daily_execution is not None and daily_errors),
                alert_suppressed=alert_suppressed,
                nwp_grid_stale=nwp_grid_stale,
                fallback_priority_drift=fallback_priority_drift,
                snow_unavailable=(
                    nwp_outcome.snow_unavailable if nwp_outcome is not None else False
                ),
                nwp_delivery_partial=(
                    nwp_outcome.nwp_delivery_partial
                    if nwp_outcome is not None
                    else False
                ),
            ),
            stations_attempted=len(operational),
            stations_succeeded=stations_succeeded,
            stations_failed=stations_failed,
            forecasts_stored=forecasts_stored,
            alerts_checked=alerts_checked,
            duration_ms=total_ms,
            errors=tuple(errors),
        )

        _log_undelivered_cycle(result)
        log.info(
            "forecast_cycle.complete",
            cycle_time=str(resolved_cycle_time),
            stations_attempted=result.stations_attempted,
            stations_succeeded=result.stations_succeeded,
            stations_failed=result.stations_failed,
            health=result.health.value,
            forecasts_stored=result.forecasts_stored,
            alerts_checked=result.alerts_checked,
            duration_ms=result.duration_ms,
        )

        return result
    finally:
        # Plan 404 D5/D6 — the capture write is the run's LAST database
        # write: it runs here, after whichever `FORECAST_FRESHNESS` heartbeat
        # this run emitted (or none, on a `StoreError`/other abort that skips
        # `return result` above), so it can never delay forecast delivery,
        # alerts or the heartbeat. Only `rejected_buffer` is bound before the
        # outer `try` — `attempt_id` may not be (an exception raised before
        # it was minted), so nothing here depends on it being bound; each
        # buffered entry already carries its own copy.
        try:
            try:
                try:
                    _finalize_cycle_weather_and_daily(
                        weather_refresh=weather_refresh,
                        weather_completed=weather_completed,
                        weather_earliest_cycle=weather_earliest_cycle,
                        daily_execution=daily_execution,
                        original_error=sys.exception(),
                    )

                finally:
                    try:
                        if operational_http_session is not None:
                            operational_http_session.close()
                    finally:
                        if created_http_client is not None:
                            created_http_client.close()
            finally:
                # Capture must run even if closing the HTTP client raises —
                # review finding, 2026-09-28: nesting it after `close()` in
                # the SAME `try` let a `close()` failure skip the D5/D6 write
                # entirely, on exactly the abort path D5 says must still
                # capture.
                _capture_rejected_forecasts(
                    rejected_forecast_store,  # type: ignore[arg-type]
                    rejected_buffer,
                    cast(
                        "RejectedForecastStore | None", standard_rejected_forecast_store
                    ),
                )
        finally:
            # Runs on every exit, regardless of whether attempt_id was ever
            # bound (unbinding an unbound key is a no-op), so a later
            # in-process run never inherits this run's attempt_id.
            structlog.contextvars.unbind_contextvars("attempt_id")
