"""Fill holes in the live discharge record from BAFU's hourly files (Plan 805 A10c).

Registered unscheduled as `fill-bafu-hourly-gaps`; run once by hand (A10d), or on a
cron set by `SCHEDULE_FILL_BAFU_HOURLY_GAPS` (A10e). Dry run by default. The logic
is `services/bafu_hourly_gap_fill.py`; this module wires stores, the BAFU download
and the health record.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast
from uuid import uuid4

import httpx
import structlog
from prefect import flow

from sapphire_flow.config.bafu_units import (
    litre_labelled_gauges,
    load_bafu_unit_ingest_config,
)
from sapphire_flow.config.qc_rules import resolve_qc_rules
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.bafu_hourly import FetchError, FetchResponse
from sapphire_flow.services.bafu_hourly_gap_fill import (
    HOURLY_HISTORY_START,
    FlaggedGate,
    GapFillDeps,
    GapFillError,
    GapFillReport,
    GaugeStatus,
    RunOutcome,
    UncheckedPolicy,
    WriteMode,
    fill_hourly_gaps,
)
from sapphire_flow.services.tenant_boundary import resolve_tenant_code
from sapphire_flow.services.write_principal import resolve_flow_run_principal
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import PipelineCheckType, PipelineHealthStatus
from sapphire_flow.types.pipeline import PipelineHealthRecord
from sapphire_flow.types.tenant import DEFAULT_TENANT_CODE

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    import sqlalchemy as sa

    from sapphire_flow.protocols.stores import (
        PipelineHealthStore,
        StationGroupStore,
        TenantStore,
    )
    from sapphire_flow.types.datetime import UtcDatetime

log = structlog.get_logger(__name__)

DEFAULT_GROUP_NAME = "bafu-subdaily-shadow"
_HTTP_TIMEOUT_SECONDS = 120.0


class HttpxFetcher:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def get(self, url: str) -> FetchResponse:
        try:
            response = self._client.get(url)
        except httpx.TransportError as exc:
            raise FetchError(str(exc)) from exc
        return FetchResponse(status=response.status_code, content=response.content)


@contextmanager
def _transaction(engine: sa.Engine) -> Iterator[PgObservationStore]:
    """One gauge's write and QC in one transaction, rolled back if anything raises."""
    with engine.begin() as connection:
        yield PgObservationStore(connection)


def _health_status(report: GapFillReport) -> PipelineHealthStatus:
    refused = report.outcome in {
        RunOutcome.REFUSED_FLAGGED_ABOVE_THRESHOLD,
        RunOutcome.REFUSED_UNCHECKED,
    } or any(g.status is GaugeStatus.REFUSED_LITRE_LABELLED for g in report.gauges)
    return PipelineHealthStatus.WARNING if refused else PipelineHealthStatus.OK


def _record(
    store: PipelineHealthStore | None,
    *,
    group_name: str,
    status: PipelineHealthStatus,
    detail: dict[str, object],
    now: UtcDatetime,
) -> None:
    if store is None:
        return
    store.append_health_record(
        PipelineHealthRecord(
            check_type=PipelineCheckType.BAFU_HOURLY_GAP_FILL,
            checked_at=now,
            status=status,
            subject=group_name,
            detail=detail,
            cycle_time=None,
            created_at=now,
        )
    )


@flow(name="fill-bafu-hourly-gaps", log_prints=False)
def fill_bafu_hourly_gaps_flow(
    group_name: str = DEFAULT_GROUP_NAME,
    tenant_code: str = DEFAULT_TENANT_CODE,
    until: datetime | None = None,
    mode: WriteMode = WriteMode.DRY_RUN,
    allow_flagged_above_threshold: FlaggedGate = FlaggedGate.ENFORCE,
    allow_unchecked: UncheckedPolicy = UncheckedPolicy.REFUSE,
    since: datetime | None = None,
    gauge_codes: list[str] | None = None,
    deps: object | None = None,
    group_store: object | None = None,
    pipeline_health_store: object | None = None,
    clock: object | None = None,
) -> GapFillReport:
    clock_fn = cast(
        "Callable[[], UtcDatetime]",
        clock or (lambda: ensure_utc(datetime.now(UTC))),
    )
    conn: object = None
    http_client: httpx.Client | None = None
    if deps is None:
        from sapphire_flow.flows._db import setup_production_stores

        conn, stores = setup_production_stores(os.environ["DATABASE_URL"])
        http_client = httpx.Client(timeout=_HTTP_TIMEOUT_SECONDS, follow_redirects=True)
        tenants = cast("TenantStore", stores["tenant_store"])
        group_store = stores["group_store"]
        pipeline_health_store = stores["pipeline_health_store"]
        deps = GapFillDeps(
            stations=stores["station_store"],  # pyright: ignore[reportArgumentType]
            observations=stores["obs_store"],  # pyright: ignore[reportArgumentType]
            baselines=stores["baseline_store"],  # pyright: ignore[reportArgumentType]
            tenants=tenants,
            audit=stores["audit_log_store"],  # pyright: ignore[reportArgumentType]
            qc_rules=resolve_qc_rules()[0],
            fetcher=HttpxFetcher(http_client),
            clock=clock_fn,
            sleep=time.sleep,
            new_id=uuid4,
            write_scope=lambda: _transaction(conn.engine),
            principal=resolve_flow_run_principal(
                tenant_store=tenants, tenant_code=tenant_code, operator=None
            ),
        )
    deps_t = cast("GapFillDeps", deps)
    health = cast("PipelineHealthStore | None", pipeline_health_store)
    try:
        group = cast("StationGroupStore", group_store).fetch_group_by_name(
            resolve_tenant_code(deps_t.tenants, tenant_code), group_name
        )
        if group is None:
            raise ConfigurationError(
                f"no station group {group_name!r} for tenant {tenant_code!r}"
            )
        unit_config = os.environ.get("SAPPHIRE_BAFU_UNIT_INGEST_CONFIG")
        registry = (
            load_bafu_unit_ingest_config(Path(unit_config)).registry
            if unit_config
            else None
        )
        now = clock_fn()
        try:
            report = fill_hourly_gaps(
                group,
                deps_t,
                until=ensure_utc(until) if until is not None else now,
                mode=mode,
                gate=allow_flagged_above_threshold,
                unchecked=allow_unchecked,
                since=ensure_utc(since) if since is not None else HOURLY_HISTORY_START,
                gauge_codes=frozenset(gauge_codes) if gauge_codes is not None else None,
                excluded_gauges=litre_labelled_gauges(registry),
            )
        except GapFillError as exc:
            # A file that cannot be read writes nothing; say so, then fail the run.
            _record(
                health,
                group_name=group_name,
                status=PipelineHealthStatus.CRITICAL,
                detail={
                    "mode": mode.value,
                    "error": str(exc),
                    "committed_gauges": list(exc.committed),
                },
                now=clock_fn(),
            )
            raise
        _record(
            health,
            group_name=group_name,
            status=_health_status(report),
            detail=report.to_json(),
            now=clock_fn(),
        )
        return report
    finally:
        if http_client is not None:
            http_client.close()
        close = getattr(conn, "close", None)
        if callable(close):
            close()
