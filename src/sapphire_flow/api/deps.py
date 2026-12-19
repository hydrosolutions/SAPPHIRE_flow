# ruff: noqa: TC001 -- FastAPI/Pydantic resolve annotations at runtime.
from __future__ import annotations

from collections.abc import AsyncGenerator, Generator, Mapping
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from fastapi import Depends, FastAPI, Request

from sapphire_flow.config.deployment import DeploymentConfig, load_config
from sapphire_flow.db.engine import create_engine_from_env
from sapphire_flow.services.evaluation_forecasts import DailyEvaluationReader
from sapphire_flow.types.daily_forecast_claim import DailyClaimKey
from sapphire_flow.types.daily_forecast_snapshot import DailyDaySnapshot
from sapphire_flow.types.daily_output import DailyOutputContract
from sapphire_flow.types.ids import ModelId


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Plan 147 Slice C: fail-closed startup — the API refuses to boot
    # without a readable, non-empty pepper (R1). Imported lazily to avoid a
    # module import cycle (api.security imports api.deps.get_connection).
    from sapphire_flow.api.human_auth import (
        build_human_token_verifier,
        load_oidc_config,
    )
    from sapphire_flow.api.security import load_access_token_pepper

    app.state.access_token_pepper = load_access_token_pepper()
    human_config = load_oidc_config()
    app.state.human_oidc_verifier = (
        build_human_token_verifier(human_config) if human_config is not None else None
    )
    from sapphire_flow.api.publication_gate import PublicationGate

    app.state.publication_gate = PublicationGate()
    # A configured API validates the activation field at boot. An unset
    # SAPPHIRE_CONFIG leaves ordinary legacy reads available but cannot
    # construct a publication store or accept a publication write.
    import os

    app.state.deployment_config = (
        load_config() if os.environ.get("SAPPHIRE_CONFIG") else None
    )
    app.state.engine = create_engine_from_env()
    from sapphire_flow.db.correction_writer import build_writer_engine

    app.state.correction_writer_engine = build_writer_engine()
    yield
    app.state.engine.dispose()
    if app.state.correction_writer_engine is not None:
        app.state.correction_writer_engine.dispose()


def get_connection(request: Request) -> Generator[sa.Connection, None, None]:
    """The SINGLE request-scoped connection — one transaction per request.

    Plan 147 Slice C (major fix, Codex round 2): auth (`require_principal`)
    and every route handler share this one RW-capable connection (FastAPI
    caches the dependency per request), so a request opens EXACTLY ONE
    connection (`042:105-111` — reuse the request connection, never open a
    second). It is `engine.begin()` (not `engine.connect()`) so the
    `last_used_at` write on a successful auth actually commits; read-only
    routes simply commit an empty transaction.
    """
    engine: sa.Engine = request.app.state.engine
    with engine.begin() as conn:
        yield conn


def get_deployment_config(request: Request) -> DeploymentConfig | None:
    config: DeploymentConfig | None = getattr(
        request.app.state, "deployment_config", None
    )
    return config


def get_stores(
    conn: sa.Connection = Depends(get_connection),
    config: DeploymentConfig | None = Depends(get_deployment_config),
) -> dict[str, Any]:
    from sapphire_flow.config.paths import resolve_artifact_dir
    from sapphire_flow.store.alert_store import PgAlertStore
    from sapphire_flow.store.basin_store import PgBasinStore
    from sapphire_flow.store.clim_baseline_store import PgClimBaselineStore
    from sapphire_flow.store.flow_regime_config_store import PgFlowRegimeConfigStore
    from sapphire_flow.store.forecast_publication_store import (
        PgForecastPublicationStore,
    )
    from sapphire_flow.store.forecast_store import PgForecastStore
    from sapphire_flow.store.hindcast_store import PgHindcastStore
    from sapphire_flow.store.historical_forcing_store import (
        PgHistoricalForcingStore,
    )
    from sapphire_flow.store.level_correction_store import PgLevelCorrectionStore
    from sapphire_flow.store.model_artifact_provenance import PgArtifactProvenanceStore
    from sapphire_flow.store.model_artifact_store import PgModelArtifactStore
    from sapphire_flow.store.model_store import PgModelStore
    from sapphire_flow.store.observation_store import PgObservationStore
    from sapphire_flow.store.pipeline_health_store import PgPipelineHealthStore
    from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
    from sapphire_flow.store.rejected_forecast_store import PgRejectedForecastStore
    from sapphire_flow.store.skill_store import PgSkillStore
    from sapphire_flow.store.station_group_store import PgStationGroupStore
    from sapphire_flow.store.station_store import PgStationStore
    from sapphire_flow.store.tenant_store import PgTenantStore

    artifact_dir = resolve_artifact_dir()

    return {
        "station_store": PgStationStore(conn),
        "rating_curve_store": PgRatingCurveStore(conn),
        "level_correction_store": PgLevelCorrectionStore(conn),
        "obs_store": PgObservationStore(conn),
        "forcing_store": PgHistoricalForcingStore(conn),
        "baseline_store": PgClimBaselineStore(conn),
        "flow_regime_store": PgFlowRegimeConfigStore(conn),
        "model_store": PgModelStore(conn),
        "artifact_store": PgModelArtifactStore(conn, artifact_dir),
        "group_store": PgStationGroupStore(conn),
        "hindcast_store": PgHindcastStore(conn),
        "skill_store": PgSkillStore(conn),
        "forecast_store": PgForecastStore(conn),
        "publication_store": (
            PgForecastPublicationStore(
                conn,
                backup_max_age=timedelta(hours=config.protected_backup_max_age_hours),
                proof_window=timedelta(hours=config.publication_proof_window_hours),
            )
            if config is not None
            else None
        ),
        "alert_store": PgAlertStore(conn),
        "pipeline_health_store": PgPipelineHealthStore(conn),
        # Plan 198 T5 — the Forecast Lab snapshot route's read-only DB
        # readers (services/forecast_lab/db_sources.py) need these two;
        # nothing else in the API used them before.
        "basin_store": PgBasinStore(conn),
        "provenance_store": PgArtifactProvenanceStore(conn),
        # Plan 402 T1: GET /api/v1/qc/rules?station_id= resolves a declared
        # block's tenant the same way ingest does
        # (services/station_qc_overrides.py::resolve_configured_station_qc).
        "tenant_store": PgTenantStore(conn),
        # Plan 404 T3 — read-only: the API never writes this store (its role
        # has SELECT only); `transaction_factory=None` makes a write refuse
        # loudly (ConfigurationError) rather than silently no-op.
        "rejected_forecast_store": PgRejectedForecastStore(
            conn, transaction_factory=None
        ),
    }


def get_observation_clock() -> datetime:
    return datetime.now(UTC)


def get_evaluation_clock() -> datetime:
    return datetime.now(UTC)


def get_evaluation_contracts(
    config: DeploymentConfig | None = Depends(get_deployment_config),
) -> Mapping[ModelId, tuple[DailyOutputContract, ...]]:
    if config is None or config.evaluation_forecasts is None:
        return {}
    return config.evaluation_forecasts.declared_fallback_contracts()


class _RequestDailyReader:
    def __init__(self, conn: sa.Connection) -> None:
        from sapphire_flow.store.daily_forecast_store import PgDailyForecastStore

        self._store = PgDailyForecastStore(lambda: nullcontext(conn))

    def read_day(self, key: DailyClaimKey) -> DailyDaySnapshot:
        return self._store.read_day(key)


def get_daily_evaluation_reader(
    conn: sa.Connection = Depends(get_connection),
) -> DailyEvaluationReader:
    return _RequestDailyReader(conn)
