from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import polars as pl  # noqa: TC002

from sapphire_flow.types.enums import EnsembleMode, ForcingRoute, TrainingProvenance

# Runtime import (not TYPE_CHECKING-only): StoredArtifact subclasses
# `tuple[ArtifactId, str]` below, and a class's base-list is evaluated at
# import time even under `from __future__ import annotations` (which only
# defers ANNOTATIONS, not base classes).
from sapphire_flow.types.ids import ArtifactId

if TYPE_CHECKING:
    from datetime import timedelta
    from uuid import UUID

    import xarray as xr

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.enums import (
        AggregationMethod,
        ArtifactScope,
        ModelArtifactStatus,
        SpatialRepresentation,
    )
    from sapphire_flow.types.forecast_evidence import StationSourceEvidence
    from sapphire_flow.types.ids import ModelId, StationGroupId, StationId
    from sapphire_flow.types.time_grid import ModelTimeGrid

ModelParams = dict[str, Any]
ModelArtifact = Any

PROVENANCE_SUFFIX = "_provenance"


def forcing_provenance_columns(forcing: pl.DataFrame) -> list[str]:
    return [c for c in forcing.columns if c.endswith(PROVENANCE_SUFFIX)]


def parameter_columns(forcing: pl.DataFrame) -> list[str]:
    return [
        c
        for c in forcing.columns
        if c not in ("timestamp", "station_id") and not c.endswith(PROVENANCE_SUFFIX)
    ]


def validate_forcing_provenance(forcing: pl.DataFrame) -> None:
    param_cols = parameter_columns(forcing)
    expected = {f"{p}{PROVENANCE_SUFFIX}" for p in param_cols}
    actual = set(forcing_provenance_columns(forcing))
    if missing := expected - actual:
        raise ValueError(f"Missing provenance columns: {missing}")
    if extra := actual - expected:
        raise ValueError(f"Orphaned provenance columns: {extra}")


@dataclass(frozen=True, kw_only=True, slots=True)
class BranchFrames:
    """One secondary dynamic branch's input frames (Plan 805 A2b).

    Same wide shape as the primary frames, at this branch's own `time_step`
    and on its own grid. On `GroupModelInputs` the frames are stacked with a
    leading ``station_id`` column; on `StationInputData` they have none.
    """

    time_step: timedelta
    past_targets: pl.DataFrame
    past_dynamic: pl.DataFrame
    future_dynamic: pl.DataFrame


def _reject_duplicate_steps(branches: tuple[BranchFrames, ...]) -> None:
    steps = [branch.time_step for branch in branches]
    if len(steps) != len(set(steps)):
        raise ValueError(f"duplicate secondary_dynamic time_step in {steps}")


@dataclass(frozen=True, kw_only=True, slots=True)
class StationInputData:
    past_targets: pl.DataFrame
    past_dynamic: pl.DataFrame
    future_dynamic: pl.DataFrame
    static: pl.DataFrame | None
    # Plan 805 A2b: frames of every secondary branch (`secondary_branches_of`);
    # empty for a single-branch model. Not training data (Plan 806).
    secondary_dynamic: tuple[BranchFrames, ...] = ()

    def __post_init__(self) -> None:
        _reject_duplicate_steps(self.secondary_dynamic)


@dataclass(frozen=True, kw_only=True, slots=True)
class StationModelInputs:
    station_id: StationId
    data: StationInputData
    issue_time: UtcDatetime
    forecast_horizon_steps: int
    time_step: timedelta
    # Plan 151 D10: the EXPLICIT legacy-vs-per-track discriminant, set by
    # whichever assembler built these inputs. The FI boundary reads it to
    # decide whether D9's per-variable ``future_steps`` slice applies; the
    # legacy superset route must stay byte-for-byte unchanged, so it is the
    # default and every incumbent construction site keeps it.
    forcing_route: ForcingRoute = ForcingRoute.LEGACY_SUPERSET
    source_evidence: StationSourceEvidence | None = None
    time_grid: ModelTimeGrid | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class StationTrainingData:
    past_targets: pl.DataFrame  # wide: [timestamp, param1, param2, ...]
    past_dynamic: pl.DataFrame  # wide: [timestamp, precip, temp, ...]
    future_dynamic: pl.DataFrame  # wide: [timestamp, precip, temp, ...]
    static: pl.DataFrame | None  # single-row: [attr1, attr2, ...]
    time_step: timedelta
    val_start: UtcDatetime | None
    time_grid: ModelTimeGrid | None = None
    # Dataset provenance rides beside the target frame; models never see it.
    target_provenance: pl.DataFrame | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupModelInputs:
    group_id: StationGroupId
    station_ids: tuple[StationId, ...]
    past_targets: pl.DataFrame
    past_dynamic: pl.DataFrame
    future_dynamic: pl.DataFrame
    static: pl.DataFrame | None
    issue_time: UtcDatetime
    forecast_horizon_steps: int
    time_step: timedelta
    source_evidence: tuple[tuple[StationId, StationSourceEvidence], ...] = ()
    forcing_route: ForcingRoute = ForcingRoute.LEGACY_SUPERSET
    time_grid: ModelTimeGrid | None = None
    # Plan 805 A2b: stacked frames (leading `station_id` column) of every
    # secondary branch; empty for a single-branch model.
    secondary_dynamic: tuple[BranchFrames, ...] = ()

    def __post_init__(self) -> None:
        _reject_duplicate_steps(self.secondary_dynamic)

    def for_station(self, station_id: StationId) -> StationInputData:
        if station_id not in self.station_ids:
            msg = f"Station {station_id} not in group {self.group_id}"
            raise ValueError(msg)
        sid_str = str(station_id)

        def _filter(df: pl.DataFrame) -> pl.DataFrame:
            return df.filter(pl.col("station_id") == sid_str).drop("station_id")

        def _filter_branch(df: pl.DataFrame) -> pl.DataFrame:
            # A zero-column frame is "no data for this branch", not a schema.
            return df if not df.columns else _filter(df)

        static_filtered: pl.DataFrame | None = None
        if self.static is not None:
            sf = _filter(self.static)
            static_filtered = sf if not sf.is_empty() else None

        return StationInputData(
            past_targets=_filter(self.past_targets),
            past_dynamic=_filter(self.past_dynamic),
            future_dynamic=_filter(self.future_dynamic),
            static=static_filtered,
            secondary_dynamic=tuple(
                BranchFrames(
                    time_step=branch.time_step,
                    past_targets=_filter_branch(branch.past_targets),
                    past_dynamic=_filter_branch(branch.past_dynamic),
                    future_dynamic=_filter_branch(branch.future_dynamic),
                )
                for branch in self.secondary_dynamic
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupTrainingData:
    group_id: StationGroupId
    station_ids: tuple[StationId, ...]
    past_targets: pl.DataFrame  # [timestamp, station_id, param1, ...]
    past_dynamic: pl.DataFrame  # [timestamp, station_id, precip, temp, ...]
    future_dynamic: pl.DataFrame  # [timestamp, station_id, precip, temp, ...]
    static: pl.DataFrame | None  # [station_id, attr1, attr2, ...] — N rows
    time_step: timedelta
    val_start: UtcDatetime | None
    time_grid: ModelTimeGrid | None = None
    target_provenance: dict[StationId, pl.DataFrame] | None = None

    def for_station(self, station_id: StationId) -> StationTrainingData:
        """Extract single-station slices from stacked DataFrames."""
        if station_id not in self.station_ids:
            msg = f"Station {station_id} not in group {self.group_id}"
            raise ValueError(msg)
        sid_str = str(station_id)

        def _filter(df: pl.DataFrame) -> pl.DataFrame:
            return df.filter(pl.col("station_id") == sid_str).drop("station_id")

        static_filtered: pl.DataFrame | None = None
        if self.static is not None:
            sf = _filter(self.static)
            static_filtered = sf if not sf.is_empty() else None

        return StationTrainingData(
            past_targets=_filter(self.past_targets),
            past_dynamic=_filter(self.past_dynamic),
            future_dynamic=_filter(self.future_dynamic),
            static=static_filtered,
            time_step=self.time_step,
            val_start=self.val_start,
            time_grid=self.time_grid,
            target_provenance=(self.target_provenance or {}).get(station_id),
        )


# ---------------------------------------------------------------------------
# Legacy types retained for stack_model_inputs (GroupModelInputs stacking).
# ModelInputs uses xr.Dataset in forcing — kept until hindcast refactor lands.
# ---------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True, slots=True)
class ModelInputs:
    station_id: StationId
    forcing: pl.DataFrame | xr.Dataset
    observations: pl.DataFrame
    static_attributes: pl.DataFrame | None
    issue_time: UtcDatetime
    forecast_horizon_steps: int
    time_step: timedelta
    warm_up_steps: int | None


def _reorder_station_id_first(df: pl.DataFrame) -> pl.DataFrame:
    cols = ["station_id"] + [c for c in df.columns if c != "station_id"]
    return df.select(cols)


def stack_model_inputs(
    group_id: StationGroupId,
    inputs: dict[StationId, ModelInputs],
    issue_time: UtcDatetime,
) -> GroupModelInputs:
    """Stack per-station ModelInputs into a single GroupModelInputs.

    Adds a ``station_id`` (Utf8) column as the first column of each DataFrame.
    Splits ``ModelInputs.forcing`` into past_dynamic (≤ issue_time) and
    future_dynamic (> issue_time) based on the timestamp column.
    Maps ``ModelInputs.observations`` → past_targets.

    Boundary semantics: the row at exactly ``issue_time`` is included in
    ``past_dynamic`` (the last known state), not in ``future_dynamic``.
    """
    if not inputs:
        raise ValueError("Cannot stack empty inputs dict")

    station_ids = tuple(inputs.keys())
    first = next(iter(inputs.values()))

    for sid, inp in inputs.items():
        if inp.issue_time != first.issue_time:
            raise ValueError(
                f"Inconsistent issue_time: station {sid} has {inp.issue_time}, "
                f"expected {first.issue_time}"
            )
        if inp.forecast_horizon_steps != first.forecast_horizon_steps:
            raise ValueError(
                f"Inconsistent forecast_horizon_steps: station {sid} has "
                f"{inp.forecast_horizon_steps}, expected {first.forecast_horizon_steps}"
            )
        if inp.time_step != first.time_step:
            raise ValueError(
                f"Inconsistent time_step: station {sid} has {inp.time_step}, "
                f"expected {first.time_step}"
            )

    past_targets_parts: list[pl.DataFrame] = []
    past_dynamic_parts: list[pl.DataFrame] = []
    future_dynamic_parts: list[pl.DataFrame] = []
    static_parts: list[pl.DataFrame] = []

    for sid, inp in inputs.items():
        if isinstance(inp.forcing, pl.DataFrame):
            forcing = inp.forcing
        else:
            raise TypeError(
                f"GroupModelInputs stacking requires pl.DataFrame forcing, "
                f"got {type(inp.forcing).__name__} for station {sid}"
            )

        sid_col = pl.lit(str(sid)).alias("station_id")

        past = forcing.filter(pl.col("timestamp") <= issue_time)
        future = forcing.filter(pl.col("timestamp") > issue_time)

        past_dynamic_parts.append(past.with_columns(sid_col))
        future_dynamic_parts.append(future.with_columns(sid_col))

        past_targets_parts.append(inp.observations.with_columns(sid_col))

        if inp.static_attributes is not None:
            static_parts.append(inp.static_attributes.with_columns(sid_col))

    return GroupModelInputs(
        group_id=group_id,
        station_ids=station_ids,
        past_targets=_reorder_station_id_first(pl.concat(past_targets_parts)),
        past_dynamic=_reorder_station_id_first(pl.concat(past_dynamic_parts)),
        future_dynamic=_reorder_station_id_first(pl.concat(future_dynamic_parts)),
        static=(
            _reorder_station_id_first(pl.concat(static_parts)) if static_parts else None
        ),
        issue_time=first.issue_time,
        forecast_horizon_steps=first.forecast_horizon_steps,
        time_step=first.time_step,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class ModelRecord:
    id: ModelId
    display_name: str
    artifact_scope: ArtifactScope
    description: str
    created_at: UtcDatetime
    display_name_short: str | None = None

    def __post_init__(self) -> None:
        validate_model_display_name_short(self.display_name_short)


def validate_model_display_name_short(value: object) -> None:
    if value is not None and (
        not isinstance(value, str)
        or not 1 <= len(value) <= 32
        or value != value.strip()
    ):
        raise ValueError("display_name_short must be trimmed and 1–32 characters")


@dataclass(frozen=True, kw_only=True, slots=True)
class ModelDataRequirements:
    target_parameters: frozenset[str]
    past_dynamic_features: frozenset[str]
    future_dynamic_features: frozenset[str]
    static_features: frozenset[str]
    supported_time_steps: frozenset[timedelta]
    lookback_steps: int
    forecast_horizon_steps: int
    spatial_input_type: SpatialRepresentation
    ensemble_mode: EnsembleMode = EnsembleMode.SINGLE
    # Plan 228 review fixer round (blocker): the model's DECLARED per-variable
    # aggregation (FI `PastKnownVariable.aggregation` / `FutureKnownVariable.
    # aggregation`), captured by the FI adapter so input assembly can honour
    # it instead of falling back to matching purely on parameter NAME (see
    # `services/training_data.py::resolved_aggregation_methods`). A `tuple`-
    # of-pairs `frozenset`, not a `dict`, to keep this dataclass hashable.
    declared_aggregations: frozenset[tuple[str, AggregationMethod]] = frozenset()
    # Plan 239 T1b review (major): `lookback_steps` above is the MAXIMUM across
    # every declared past variable, because input assembly fetches one frame
    # wide enough for all of them. Judging gap severity on that maximum is
    # wrong — a model declaring precipitation=45 and temperature=14 would have
    # a 30-day-old temperature hole, a bucket it never reads, reported as a
    # gap. This keeps each variable's OWN declared lookback so quality
    # assessment can judge each series on its own window. Same tuple-of-pairs
    # shape as `declared_aggregations`, for the same hashability reason. Empty
    # means nothing was declared and callers fall back to `lookback_steps`.
    declared_lookbacks: frozenset[tuple[str, int]] = frozenset()
    # Plan 241 T2: the model's OWN horizon declaration (FI >= 0.1.20
    # `FutureKnownVariable.horizon_semantics` / `min_future_steps`), captured by
    # the FI adapter so `services/horizon_semantics.py` can honour it. Without
    # this the declaration dies at the adapter boundary — the adapter consumes
    # `input_requirement` internally and never re-exposes it, so rung 1 could
    # never fire for ANY FI-discovered model, on ANY FI version.
    #
    # `"exact"` means the model explicitly requires its full horizon; `"at_most"`
    # means fewer steps are acceptable, with `declared_min_future_steps` the
    # binding floor. `None` means the model declares nothing (FI < 0.1.20, a
    # native model, or a model that simply did not say) — preserving today's
    # strict default. Plain `str`/`int` rather than the FI enum so this dataclass
    # stays hashable and free of an FI import.
    declared_horizon_semantics: str | None = None
    declared_min_future_steps: int | None = None
    # None preserves legacy native declarations; empty explicitly needs no
    # target history. Output target names alone do not imply input history.
    required_past_targets: frozenset[str] | None = None
    time_grid: ModelTimeGrid | None = None

    def __post_init__(self) -> None:
        if self.time_grid is not None and self.supported_time_steps != frozenset(
            {self.time_grid.grid.step}
        ):
            raise ValueError("declared time grid must match the supported time step")
        if self.lookback_steps < 1:
            raise ValueError(f"lookback_steps must be ≥ 1, got {self.lookback_steps}")
        if self.forecast_horizon_steps < 1:
            raise ValueError(
                f"forecast_horizon_steps must be ≥ 1, got {self.forecast_horizon_steps}"
            )
        if self.required_past_targets is not None:
            if any(not name.strip() for name in self.required_past_targets):
                raise ValueError("required_past_targets names must be nonempty strings")
            if not self.required_past_targets.issubset(self.target_parameters):
                raise ValueError(
                    "required_past_targets must be a subset of target_parameters"
                )
        names = [name for name, _ in self.declared_aggregations]
        if len(names) != len(set(names)):
            raise ValueError(
                "declared_aggregations must not declare conflicting methods "
                f"for the same parameter: {sorted(names)}"
            )
        lookback_names = [name for name, _ in self.declared_lookbacks]
        if len(lookback_names) != len(set(lookback_names)):
            raise ValueError(
                "declared_lookbacks must not declare conflicting lookbacks "
                f"for the same parameter: {sorted(lookback_names)}"
            )
        for name, declared in self.declared_lookbacks:
            if declared < 1:
                raise ValueError(
                    f"declared lookback for {name!r} must be ≥ 1, got {declared}"
                )
            if declared > self.lookback_steps:
                raise ValueError(
                    f"declared lookback for {name!r} is {declared}, which exceeds "
                    f"lookback_steps {self.lookback_steps} — the assembled frame "
                    "would be too narrow to judge it"
                )
        # Plan 241 T4 (independent review, minor): an incoherent horizon
        # declaration must be unrepresentable rather than silently resolved.
        # `resolve_required_steps` accepts any non-boolean int as a floor, so a
        # 0 or negative value would quietly mean "require nothing".
        if self.declared_horizon_semantics not in (None, "exact", "at_most"):
            raise ValueError(
                "declared_horizon_semantics must be 'exact', 'at_most' or None, "
                f"got {self.declared_horizon_semantics!r}"
            )
        if self.declared_min_future_steps is not None:
            if self.declared_horizon_semantics != "at_most":
                raise ValueError(
                    "declared_min_future_steps is only meaningful with "
                    "declared_horizon_semantics='at_most', got "
                    f"{self.declared_horizon_semantics!r}"
                )
            if self.declared_min_future_steps < 1:
                raise ValueError(
                    "declared_min_future_steps must be ≥ 1, got "
                    f"{self.declared_min_future_steps}"
                )


@dataclass(frozen=True, kw_only=True, slots=True)
class BranchRequirement:
    """A secondary dynamic branch of a multi-resolution model (Plan 805 A2a).

    The primary branch (the finest future-forced step) is projected into
    `ModelDataRequirements`; each other branch is kept here, with its own
    lookback, horizon, grid, units and tolerances — never merged across
    branches. `forecast_horizon_steps` is None for a past-only branch.
    """

    time_step: timedelta
    time_grid: ModelTimeGrid | None
    lookback_steps: int
    forecast_horizon_steps: int | None
    past_dynamic_features: frozenset[str]
    future_dynamic_features: frozenset[str]
    required_past_targets: frozenset[str]
    declared_lookbacks: frozenset[tuple[str, int]]
    declared_aggregations: frozenset[tuple[str, AggregationMethod]]
    declared_units: frozenset[tuple[str, str]]
    max_nan: frozenset[tuple[str, int]]
    # Plan 805 A2b: names whose FI unit has no SAP3 canonical mapping; they
    # are absent from `declared_units`, so onboarding needs them to refuse.
    unsupported_units: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.lookback_steps < 1:
            raise ValueError(f"lookback_steps must be ≥ 1, got {self.lookback_steps}")
        if self.forecast_horizon_steps is not None and self.forecast_horizon_steps < 1:
            raise ValueError(
                f"forecast_horizon_steps must be ≥ 1, got {self.forecast_horizon_steps}"
            )
        if self.time_grid is not None and self.time_grid.grid.step != self.time_step:
            raise ValueError("branch time grid must match the branch time step")


def secondary_branches_of(model: object) -> tuple[BranchRequirement, ...]:
    """The model's secondary branches; empty for any single-branch or native model."""
    return getattr(model, "secondary_branches", ())


@dataclass(frozen=True, kw_only=True, slots=True)
class ModelRegistryEntry:
    id: ModelId
    display_name: str
    description: str
    artifact_scope: ArtifactScope
    data_requirements: ModelDataRequirements
    registered_at: UtcDatetime
    display_name_short: str | None = None

    def __post_init__(self) -> None:
        validate_model_display_name_short(self.display_name_short)


@dataclass(frozen=True, kw_only=True, slots=True)
class ModelArtifactRecord:
    id: ArtifactId
    model_id: ModelId
    station_id: StationId | None
    group_id: StationGroupId | None
    status: ModelArtifactStatus
    artifact_path: str
    sha256_hash: str
    training_period_start: UtcDatetime | None
    training_period_end: UtcDatetime | None
    trained_at: UtcDatetime | None
    promoted_at: UtcDatetime | None
    promoted_by: UUID | None
    superseded_at: UtcDatetime | None
    created_at: UtcDatetime
    training_provenance: TrainingProvenance = TrainingProvenance.KNOWN
    serving_config_sha256: str | None = None
    imported_config_sha256: str | None = None

    def __post_init__(self) -> None:
        validate_training_provenance(
            self.training_provenance,
            self.trained_at,
            self.training_period_start,
            self.training_period_end,
        )


def validate_training_provenance(
    provenance: TrainingProvenance,
    trained_at: UtcDatetime | None,
    period_start: UtcDatetime | None,
    period_end: UtcDatetime | None,
) -> None:
    dates = (trained_at, period_start, period_end)
    if provenance is TrainingProvenance.UNKNOWN and all(d is None for d in dates):
        return
    if provenance is TrainingProvenance.KNOWN and all(d is not None for d in dates):
        return
    raise ValueError(
        "training provenance requires all three dates for known, "
        "or no dates for unknown"
    )


class StoredArtifact(tuple[ArtifactId, str]):
    """`ModelArtifactStore.store_artifact`'s return value (Plan 157 T3 fixer
    round). IS-A `tuple[ArtifactId, str]` — the historical
    `(artifact_id, sha256_hash)` 2-tuple every existing 2-value-unpacking
    call site expects, statically typed (not just runtime-duck-typed, which
    a `__iter__`-only shape would only give as `object`). `.artifact_path`
    is a plain attribute alongside it — the NEW, store-owned path known
    atomically with the write, so a caller needing it for failure cleanup
    (e.g. `services/model_import.py`) no longer has to run a SEPARATE,
    fallible `fetch_artifact_record` query after the fact."""

    artifact_path: str

    def __new__(
        cls, artifact_id: ArtifactId, sha256_hash: str, artifact_path: str
    ) -> StoredArtifact:
        self = super().__new__(cls, (artifact_id, sha256_hash))
        self.artifact_path = artifact_path
        return self

    @property
    def artifact_id(self) -> ArtifactId:
        return self[0]

    @property
    def sha256_hash(self) -> str:
        return self[1]


@dataclass(frozen=True, kw_only=True, slots=True)
class ModelArtifactProvenance:
    """Plan 157 T3 (G4/G7): marks a `model_artifacts` row as EXTERNALLY
    IMPORTED rather than trained by SAP3. Presence of a row keyed by
    `artifact_id` is the provenance signal — absence means SAP3-trained.
    `imported_at` (this import's own instant) is deliberately a SEPARATE
    field from `ModelArtifactRecord.trained_at` (the artifact's external
    training-completion instant, supplied by the importer) — conflating
    them would backdate the import event to the model's training date."""

    artifact_id: ArtifactId
    source_repository: str | None
    source_commit: str | None
    config_hash: str | None
    imported_at: UtcDatetime
    imported_by: str | None
    notes: str | None
