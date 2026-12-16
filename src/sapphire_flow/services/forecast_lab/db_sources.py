"""Plan 198 T2b — database readers for the Forecast Lab snapshot.

Thin, pure query functions over the EXISTING store Protocols
(`protocols/stores.py`) — no new store code and no migration. ⚠️ Plan 329
amended D14's "no new query surface": the bundle now carries a
`StationGroupStore`, and `fetch_active_model_assignments` issues, PER
ELIGIBLE STATION, one station→groups lookup plus — for each group returned —
one member-set query (inside `_build_group`) and one assignment query. That is
`1 + 2g` queries per station, and the member-set query materialises the FULL
membership of every matching group: for the 139-member pilot group that is
~139 × 139 ≈ 19k membership rows built and discarded per export, plus one
extra round-trip for every station in no group at all.

⚖️ **Measured, named and ACCEPTED** rather than optimised: the export is an
offline batch document over ~148 stations, not a request-path query. No new
store CODE (the Protocol and both implementations already existed). ⛔ If the
station count or the group size grows by an order of magnitude, resolve
station→groups→assignments ONCE per snapshot instead of once per station.

`build_snapshot()` (T3) constructs a `ForecastLabStores` bundle once per
invocation and passes it down.

D17 — the eligible station set is narrowed BEFORE principal scoping, on
BOTH the list-all sweep and the explicitly-requested-code path:
``network='bafu' AND station_kind='river' AND station_status='operational'``.
Station AND group model assignments are filtered to ``ACTIVE`` (D17b,
extended by Plan 329) — an inactive assignment must never be exported or win
`is_primary`, and ACTIVE is filtered BEFORE the minimum priority is taken.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from sapphire_flow.services.forecast_read import (
    require_standard_forecast_results,
    require_standard_forecast_store,
)
from sapphire_flow.types.enums import (
    ModelAssignmentStatus,
    QcStatus,
    StationKind,
    StationStatus,
)

# Plan 329 — constructed at runtime (a group assignment is projected into
# one), so this cannot stay under TYPE_CHECKING.
from sapphire_flow.types.station import ModelAssignment

if TYPE_CHECKING:
    from sapphire_flow.protocols.stores import (
        BasinStore,
        ForecastStore,
        ModelArtifactStore,
        ModelStore,
        ObservationStore,
        StationGroupStore,
        StationStore,
    )
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.forecast import OperationalForecast
    from sapphire_flow.types.ids import ArtifactId, BasinId, ModelId, StationId
    from sapphire_flow.types.model import ModelArtifactProvenance, ModelRecord
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.station import StationConfig

_ELIGIBLE_NETWORK = "bafu"
_ELIGIBLE_KIND = StationKind.RIVER
_ELIGIBLE_STATUS = StationStatus.OPERATIONAL
_DISCHARGE_PARAMETER = "discharge"


class ArtifactProvenanceStore(Protocol):
    """Minimal shape of `store/model_artifact_provenance.py`'s
    `PgArtifactProvenanceStore`/`FakeArtifactProvenanceStore` — no repo-wide
    Protocol exists for this one (it is only ever called from the import
    path today), so this is scoped locally to what T2b needs (F6)."""

    def fetch(self, artifact_id: ArtifactId) -> ModelArtifactProvenance | None: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class ForecastLabStores:
    station_store: StationStore
    observation_store: ObservationStore
    forecast_store: ForecastStore
    model_store: ModelStore
    artifact_store: ModelArtifactStore
    provenance_store: ArtifactProvenanceStore
    basin_store: BasinStore
    # Plan 329 — group assignments. `fetch_active_model_assignments` reads
    # station AND group assignments; without this field the snapshot is
    # structurally blind to a group-assigned model.
    group_store: StationGroupStore


def _is_eligible(station: StationConfig) -> bool:
    return (
        station.network == _ELIGIBLE_NETWORK
        and station.station_kind is _ELIGIBLE_KIND
        and station.station_status is _ELIGIBLE_STATUS
    )


def is_eligible_station(station: StationConfig) -> bool:
    """D17a — the Forecast Lab station set, for callers that resolved the
    station by id (Plan 808)."""
    return _is_eligible(station)


def fetch_eligible_stations(stores: ForecastLabStores) -> list[StationConfig]:
    """D17a — every operational BAFU river station, sorted by `code` (D12)."""
    all_stations = stores.station_store.fetch_all_stations(kind=_ELIGIBLE_KIND)
    return sorted(
        (s for s in all_stations if _is_eligible(s)),
        key=lambda s: s.code,
    )


def fetch_eligible_station_by_code(
    stores: ForecastLabStores, code: str
) -> StationConfig | None:
    """D17a — resolves against the canonical `bafu` network and re-checks
    kind/status, so an explicitly requested lake/onboarding/other-network
    station is indistinguishable from a typo (the caller maps `None` to
    `404`, D8)."""
    station = stores.station_store.fetch_station_by_code(code, _ELIGIBLE_NETWORK)
    if station is None or not _is_eligible(station):
        return None
    return station


def fetch_basin_area_km2(
    stores: ForecastLabStores, basin_id: BasinId | None
) -> float | None:
    if basin_id is None:
        return None
    basin = stores.basin_store.fetch_basin(basin_id)
    return basin.area_km2 if basin is not None else None


def fetch_observation_window(
    stores: ForecastLabStores,
    station_id: StationId,
    *,
    window_start: UtcDatetime,
    window_end: UtcDatetime,
) -> list[Observation]:
    """`measured` + `qc_passed` + `discharge` only (F8/AC7), ordered by
    `timestamp` ascending (D12)."""
    from sapphire_flow.types.enums import ObservationSource, QcStatus

    observations = stores.observation_store.fetch_observations(
        station_id,
        _DISCHARGE_PARAMETER,
        window_start,
        window_end,
        qc_status=QcStatus.QC_PASSED,
        source=ObservationSource.MEASURED,
    )
    # AC5, at the source — the same treatment the BAFU traces and the
    # ensemble members already get. A qc_passed reading whose value is
    # non-finite is corrupt, not "missing": the contract has no per-point
    # null for an observation, so the honest rendering is no point at all.
    # Doing it HERE and not only at the schema keeps the required-float
    # validator an unreachable invariant rather than a live raise on a code
    # path that has no D13 guard (which would 500 the whole request).
    finite = [o for o in observations if o.value is not None and math.isfinite(o.value)]
    return sorted(finite, key=lambda o: o.timestamp)


def fetch_active_model_assignments(
    stores: ForecastLabStores, station_id: StationId
) -> list[ModelAssignment]:
    """D17b — ACTIVE only, pre-sorted `(priority asc, model_key asc)`
    (D12's `is_primary` tiebreak — `priority` has no uniqueness
    constraint and a `server_default` of 0).

    Plan 329 — the station's OWN assignments UNION the ACTIVE assignments of
    every group it belongs to. A `GroupModelAssignment` is projected into a
    `ModelAssignment` carrying THIS station's id (it has none of its own);
    nothing downstream reads any field but `model_id`, so the fabricated
    record is inert. A model assigned both ways appears ONCE at the MINIMUM
    priority, with ACTIVE filtered BEFORE the minimum is taken — filtering
    after would let an inactive row lower the exported priority. At an equal
    minimum the station assignment wins, else the lowest `group_id`: neither
    group query is ordered, so without a rule the winner is undefined."""
    station_assignments = [
        a
        for a in stores.station_store.fetch_model_assignments(station_id)
        if a.status is ModelAssignmentStatus.ACTIVE
    ]
    # `(priority, is_group, group_id)` — False sorts before True, so a station
    # assignment wins an equal-priority tie; group_id breaks a group/group tie.
    candidates: dict[ModelId, tuple[tuple[int, bool, str], ModelAssignment]] = {
        a.model_id: ((a.priority, False, ""), a) for a in station_assignments
    }
    for group in stores.group_store.fetch_groups_for_station(station_id):
        for ga in stores.group_store.fetch_group_model_assignments(group.id):
            if ga.status is not ModelAssignmentStatus.ACTIVE:
                continue
            rank = (ga.priority, True, str(group.id))
            existing = candidates.get(ga.model_id)
            if existing is not None and existing[0] <= rank:
                continue
            candidates[ga.model_id] = (
                rank,
                ModelAssignment(
                    station_id=station_id,
                    model_id=ga.model_id,
                    time_step=ga.time_step,
                    status=ga.status,
                    priority=ga.priority,
                    created_at=ga.created_at,
                ),
            )
    return sorted(
        (a for _, a in candidates.values()),
        key=lambda a: (a.priority, a.model_id),
    )


def fetch_latest_forecast_for_model(
    stores: ForecastLabStores, station_id: StationId, model_id: ModelId
) -> OperationalForecast | None:
    """D14 — reuses `ForecastStore.fetch_latest_forecast()` (no new query
    surface, no query-count contract)."""
    require_standard_forecast_store(stores.forecast_store)
    forecast = stores.forecast_store.fetch_latest_forecast(
        station_id, model_id, _DISCHARGE_PARAMETER
    )
    if forecast is not None:
        require_standard_forecast_results((forecast,))
    return forecast


def fetch_latest_publication_cycle_time(
    stores: ForecastLabStores,
    *,
    data_cutoff_at: UtcDatetime,
) -> UtcDatetime | None:
    """Plan 222 T7 (D7, revised after implement round 2) — the ONE
    snapshot-wide publication cycle every combined-forecast fetch is pinned
    to: `MAX(forecasts.issued_at) WHERE combination_strategy IS NULL AND
    issued_at <= data_cutoff_at`, across every station and model.

    NOT the `FORECAST_FRESHNESS` heartbeat. That append is best-effort —
    its producer catches every failure and continues
    (`flows/run_forecast_cycle.py`) — so a cycle that correctly writes no
    combined row but whose heartbeat append silently fails would leave the
    export pinned to the PREVIOUS cycle, still serving its stale
    `_pooled`/`_bma` row while the flow reports success. The forecast rows
    are the authoritative record of what was actually published and need
    no separate marker that can itself fail to write.

    Deliberately not a timestamp comparison against `clock()`: a scheduled
    cycle's issue time is a runtime read the export cannot reconstruct
    ahead of time, so "current" is answered by looking up what was
    actually published, bounded by `data_cutoff_at` so a future-dated
    backfill/replay override can never publish early. `None` means no
    ordinary forecast has ever been recorded — there is no cycle to pin to
    yet."""
    require_standard_forecast_store(stores.forecast_store)
    return stores.forecast_store.fetch_latest_uncombined_issued_at(data_cutoff_at)


def fetch_combined_forecast_for_cycle(
    stores: ForecastLabStores,
    station_id: StationId,
    model_id: ModelId,
    publication_cycle_time: UtcDatetime | None,
) -> OperationalForecast | None:
    """Plan 222 T7 (D6/D7) — fetches the combined (`_pooled`/`_bma`) row
    for the EXACT selected publication cycle
    (`fetch_latest_publication_cycle_time`), never
    `ForecastStore.fetch_latest_forecast()` (which returns whatever
    `_pooled`/`_bma` row was written last, however old, and would keep
    serving it as `available` forever once the pooling intersection goes
    empty — see Plan 222's D7). `publication_cycle_time=None` (no
    ordinary forecast recorded yet) means there is no current cycle to
    serve, so no row is ever returned."""
    require_standard_forecast_store(stores.forecast_store)
    if publication_cycle_time is None:
        return None
    candidates = stores.forecast_store.fetch_forecasts_for_cycle(
        publication_cycle_time, station_id, _DISCHARGE_PARAMETER
    )
    require_standard_forecast_results(candidates)
    # Plan 253 T2a / OD-1a: a QC_FAILED combination is stored (OD-1 --
    # evidence of what was rejected and why) but must never be served here
    # as an ordinary available forecast. This is a filter, not a schema
    # change: the snapshot format stays at v2 (Plan 251 is what would
    # surface it).
    return next(
        (
            f
            for f in candidates
            if f.model_id == model_id and f.qc_status != QcStatus.QC_FAILED
        ),
        None,
    )


def fetch_model_display(
    stores: ForecastLabStores, model_id: ModelId
) -> ModelRecord | None:
    return stores.model_store.fetch_model(model_id)


@dataclass(frozen=True, kw_only=True, slots=True)
class ArtifactInfo:
    artifact_sha256: str | None
    source_commit: str | None


def fetch_artifact_info(
    stores: ForecastLabStores, artifact_id: ArtifactId | None
) -> ArtifactInfo:
    """F6 — `source_commit` from `model_artifact_provenance` when present
    (0 rows on the mini today, so `null` in practice), never the running
    image tag (a property of *now*, not of the forecast)."""
    if artifact_id is None:
        return ArtifactInfo(artifact_sha256=None, source_commit=None)
    record = stores.artifact_store.fetch_artifact_record(artifact_id)
    sha256 = record.sha256_hash if record is not None else None
    provenance = stores.provenance_store.fetch(artifact_id)
    source_commit = provenance.source_commit if provenance is not None else None
    return ArtifactInfo(artifact_sha256=sha256, source_commit=source_commit)
