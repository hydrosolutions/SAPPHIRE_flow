"""Single ForecastInterface conformance boundary for SAP3."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import TYPE_CHECKING, TypeVar, cast

import polars as pl
import structlog
from forecast_interface import (
    AggregationMethod as FIAggregationMethod,
)
from forecast_interface import (
    ArtifactScope as FIArtifactScope,
)
from forecast_interface import (
    BatchHindcastModel as FIBatchHindcastModel,
)
from forecast_interface import (
    DeterministicData,
    DynamicInputs,
    DynamicInputSpec,
    EpistemicUncertaintyData,
    FailureCause,
    ForecastFlag,
    ForecastModel,
    FutureKnownVariable,
    InputRequirement,
    InputSeries,
    ModelFailure,
    ModelInputs,
    ModelOutput,
    ModelResult,
    ModelSuccess,
    OutputRepresentation,
    PastKnownVariable,
    QuantileData,
    SpatialInputs,
    SpatialInputSpec,
    StationInputs,
    TargetSpec,
    TrajectoryData,
    Unit,
    VariableMetadata,
    VariableOutput,
    VariableStatus,
    artifact_training_grid,
)
from forecast_interface import (
    EnsembleMode as FIEnsembleMode,
)
from forecast_interface import (
    PeriodLabel as FIPeriodLabel,
)
from forecast_interface import (
    RetrainableModel as FIRetrainableModel,
)
from forecast_interface import (
    SpatialRepresentation as FISpatialRepresentation,
)
from forecast_interface import (
    TimeGrid as FITimeGrid,
)
from forecast_interface import (
    Unknown as FIUnknown,
)
from forecast_interface.common.temporal import validate_on_grid
from forecast_interface.input.variable import effective_label

from sapphire_flow.exceptions import (
    ConfigurationError,
    ModelOutputError,
    ModelPredictionFailure,
    UnsupportedModelRequirementError,
)
from sapphire_flow.services.nwp_coverage import col_matches_feature
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.ensemble import ForecastEnsemble
from sapphire_flow.types.enums import (
    AggregationMethod,
    ArtifactScope,
    EnsembleMode,
    ForcingRoute,
    SpatialRepresentation,
)
from sapphire_flow.types.forcing_track import FeatureName, FutureSteps
from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
from sapphire_flow.types.group_input import (
    GroupMemberInputIssue,
    GroupMemberInputReason,
    InputFailureDetail,
)
from sapphire_flow.types.model import (
    BranchFrames,
    BranchRequirement,
    GroupModelInputs,
    ModelDataRequirements,
    StationInputData,
)
from sapphire_flow.types.time_grid import ModelTimeGrid, PeriodLabel, TimeGrid

if TYPE_CHECKING:
    import random
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from datetime import datetime

    from sapphire_flow.types.forcing_track import FeatureFetchHorizons
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.model import (
        GroupTrainingData,
        ModelArtifact,
        ModelParams,
        StationModelInputs,
        StationTrainingData,
    )

log = structlog.get_logger(__name__)

T = TypeVar("T")

SUPPORTED_FI_VERSION: str = "0.2.10"
# STATION artifacts are store-bound; FI key is fixed (1.10 gauge-code is GROUP-scoped).
_STATION_SCOPE_KEY: str = "station"

__all__ = [
    "DynamicInputs",
    "DynamicInputSpec",
    "DeterministicData",
    "FailureCause",
    "FIArtifactScope",
    "FISpatialRepresentation",
    "ForecastInterfaceAdapter",
    "ForecastModel",
    "ForecastFlag",
    "FutureKnownVariable",
    "InputSeries",
    "InputRequirement",
    "ModelFailure",
    # Re-exported for FI boundary tests; avoid confusing with legacy SAP3 ModelInputs.
    "ModelInputs",
    "ModelOutput",
    "ModelResult",
    "ModelSuccess",
    "OutputRepresentation",
    "PastKnownVariable",
    "SpatialInputs",
    "SpatialInputSpec",
    "StationInputs",
    "SUPPORTED_FI_VERSION",
    "TargetSpec",
    "TrajectoryData",
    "QuantileData",
    "Unit",
    "VariableMetadata",
    "VariableOutput",
    "VariableStatus",
    "adapt_if_fi",
    "check_fi_version",
    "fi_unit_to_canonical",
    "is_fi_model",
]

_FI_UNIT_TO_CANONICAL: dict[Unit, str] = {
    # MM_PER_DAY, MM_PER_S, UNITLESS, DEGREE intentionally absent: no SAP3 canonical string; v0 NWP allows tp+t_2m, so onboarding rejects unsupported units loudly.  # noqa: E501
    Unit.M3_PER_S: "m³/s",
    Unit.MM: "mm",
    Unit.CM: "cm",
    Unit.M: "m",
    Unit.DEG_C: "°C",
    Unit.PERCENT: "%",
    Unit.M_PER_S: "m/s",
    Unit.W_PER_M2: "W/m²",
    Unit.MM_PER_HOUR: "mm/h",
}


def check_fi_version() -> None:
    import forecast_interface

    actual_version: str = forecast_interface.__version__
    if actual_version != SUPPORTED_FI_VERSION:
        raise ConfigurationError(
            "ForecastInterface version mismatch: "
            f"supported forecastinterface=={SUPPORTED_FI_VERSION}, "
            f"actual forecast_interface.__version__=={actual_version}. "
            f"Install forecastinterface=={SUPPORTED_FI_VERSION} "
            "and sync the environment."
        )

    log.debug(
        "forecast_interface.version_compatible",
        supported_version=SUPPORTED_FI_VERSION,
        actual_version=actual_version,
    )


def fi_unit_to_canonical(unit: Unit) -> str:
    """Return SAP3's exact canonical string for a ForecastInterface unit."""
    try:
        return _FI_UNIT_TO_CANONICAL[unit]
    except KeyError as exc:
        raise ConfigurationError(
            f"No SAP3 canonical unit mapping for ForecastInterface Unit.{unit.name}"
        ) from exc


def fi_aggregation_to_canonical(method: FIAggregationMethod) -> AggregationMethod:
    """Map a ForecastInterface ``AggregationMethod`` to SAP3's own enum of
    the same name (Plan 228 review fixer round, blocker) — the two are
    separate classes so a declared aggregation must be translated, never
    assumed interchangeable just because their VALUES happen to match."""
    try:
        return AggregationMethod(method.value)
    except ValueError as exc:
        raise ConfigurationError(
            f"No SAP3 AggregationMethod mapping for ForecastInterface "
            f"AggregationMethod.{method.name}"
        ) from exc


def is_fi_model(obj: object) -> bool:
    return isinstance(obj, ForecastModel)


def adapt_if_fi(
    obj: T,
    *,
    station_code_resolver: Callable[[StationId], str] | None = None,
) -> ForecastInterfaceAdapter | T:
    # discover_models() wraps FI models at discovery time with no resolver; a
    # later adapt_if_fi(..., station_code_resolver=...) (e.g. GROUP onboarding)
    # must ATTACH the resolver to the already-wrapped adapter, not drop it.
    if isinstance(obj, ForecastInterfaceAdapter):
        if station_code_resolver is not None:
            obj.with_station_code_resolver(station_code_resolver)
        return obj
    if is_fi_model(obj):
        return ForecastInterfaceAdapter(
            cast("ForecastModel", obj),
            station_code_resolver=station_code_resolver,
        )
    return obj


def _ensemble_from_variable_output(
    *,
    station_id: StationId,
    parameter: str,
    issue_datetime: datetime,
    var_output: VariableOutput,
    time_grid: ModelTimeGrid | None = None,
) -> ForecastEnsemble:
    issued_at = ensure_utc(issue_datetime)
    units = fi_unit_to_canonical(var_output.metadata.unit)
    time_step = var_output.metadata.timedelta
    period = None
    if time_grid is not None:
        metadata = var_output.metadata
        if (
            metadata.timedelta != time_grid.grid.step
            or metadata.origin != time_grid.grid.phase
            or metadata.label.value != time_grid.label.value
            or metadata.offset != 1
            or metadata.aggregation is FIUnknown.UNKNOWN
        ):
            raise ModelOutputError(
                "output period metadata differs from declared model grid"
            )
        period = ForecastPeriodDefinition(
            grid=time_grid.grid,
            label=time_grid.label,
            aggregation=fi_aggregation_to_canonical(metadata.aggregation),
        )

    # Trajectories/MEMBERS is richest and the only combinable representation (FI 1.14).
    if var_output.trajectories is not None:
        values = _members_from_trajectories(
            var_output.trajectories,
            metadata=var_output.metadata,
            parameter=parameter,
        )
        try:
            return ForecastEnsemble.from_members(
                station_id=station_id,
                issued_at=issued_at,
                parameter=parameter,
                units=units,
                time_step=time_step,
                values=values,
                model_id=None,
                period_definition=period,
            )
        except ValueError as exc:
            raise ModelOutputError(
                f"ForecastInterface output for parameter {parameter!r} failed "
                f"ensemble validation: {exc}"
            ) from exc

    if var_output.quantiles is not None:
        values = _quantiles_from_quantile_data(
            var_output.quantiles,
            metadata=var_output.metadata,
            parameter=parameter,
        )
        try:
            return ForecastEnsemble.from_quantiles(
                station_id=station_id,
                issued_at=issued_at,
                parameter=parameter,
                units=units,
                time_step=time_step,
                values=values,
                model_id=None,
                period_definition=period,
            )
        except ValueError as exc:
            raise ModelOutputError(
                f"ForecastInterface output for parameter {parameter!r} failed "
                f"ensemble validation: {exc}"
            ) from exc

    if var_output.deterministic is not None:
        values = _members_from_deterministic(
            var_output.deterministic,
            metadata=var_output.metadata,
            parameter=parameter,
        )
        try:
            return ForecastEnsemble.from_members(
                station_id=station_id,
                issued_at=issued_at,
                parameter=parameter,
                units=units,
                time_step=time_step,
                values=values,
                model_id=None,
                period_definition=period,
            )
        except ValueError as exc:
            raise ModelOutputError(
                f"ForecastInterface output for parameter {parameter!r} failed "
                f"ensemble validation: {exc}"
            ) from exc

    raise ModelOutputError(
        f"ForecastInterface output for parameter {parameter!r} has no convertible "
        "deterministic, quantile, or trajectory data"
    )


def _members_from_trajectories(
    data: TrajectoryData,
    *,
    metadata: VariableMetadata,
    parameter: str,
) -> pl.DataFrame:
    member_columns = [str(member_id) for member_id in range(1, data.num_samples + 1)]
    values = (
        _with_utc_valid_time(data.data, parameter=parameter)
        .unpivot(
            index="valid_time",
            on=member_columns,
            variable_name="member_id",
            value_name="value",
        )
        .select(
            "valid_time",
            pl.col("member_id").cast(pl.Int32),
            pl.col("value").cast(pl.Float64),
        )
        .sort("valid_time", "member_id")
    )
    _assert_forecast_horizon(values, metadata=metadata, parameter=parameter)
    return values


def _quantiles_from_quantile_data(
    data: QuantileData,
    *,
    metadata: VariableMetadata,
    parameter: str,
) -> pl.DataFrame:
    quantile_columns = [str(level) for level in data.quantile_levels]
    values = (
        _with_utc_valid_time(data.data, parameter=parameter)
        .unpivot(
            index="valid_time",
            on=quantile_columns,
            variable_name="quantile",
            value_name="value",
        )
        .select(
            "valid_time",
            pl.col("quantile").cast(pl.Float64),
            pl.col("value").cast(pl.Float64),
        )
        .sort("valid_time", "quantile")
    )
    _assert_forecast_horizon(values, metadata=metadata, parameter=parameter)
    return values


def _members_from_deterministic(
    data: DeterministicData,
    *,
    metadata: VariableMetadata,
    parameter: str,
) -> pl.DataFrame:
    values = (
        _with_utc_valid_time(data.data, parameter=parameter)
        .select(
            "valid_time",
            pl.lit(1).cast(pl.Int32).alias("member_id"),
            pl.col("value").cast(pl.Float64),
        )
        .sort("valid_time", "member_id")
    )
    _assert_forecast_horizon(values, metadata=metadata, parameter=parameter)
    return values


def _with_utc_valid_time(frame: pl.DataFrame, *, parameter: str) -> pl.DataFrame:
    if "datetime" not in frame.columns:
        raise ModelOutputError(
            f"ForecastInterface output for parameter {parameter!r} is missing "
            "'datetime' column"
        )
    # FI datetimes are UTC by contract; tz-naive values are localized, not shifted.
    return frame.rename({"datetime": "valid_time"}).with_columns(
        pl.col("valid_time").cast(pl.Datetime("us", "UTC"))
    )


def _assert_forecast_horizon(
    values: pl.DataFrame,
    *,
    metadata: VariableMetadata,
    parameter: str,
) -> None:
    actual = values["valid_time"].n_unique()
    expected = metadata.forecast_horizon
    if actual != expected:
        raise ModelOutputError(
            f"ForecastInterface output for parameter {parameter!r} has {actual} "
            f"unique valid_time values; expected forecast_horizon={expected}"
        )


def _output_from_result(result: ModelResult) -> ModelOutput:
    if isinstance(result, ModelFailure):
        raise ModelPredictionFailure(
            f"ForecastInterface model failure: {result.cause.name}: {result.message}"
        )
    output = result.output
    if not output.variables:
        raise ModelOutputError("ForecastInterface model produced empty variables")
    return output


def _station_variables_for_single_station(
    output: ModelOutput,
) -> tuple[str, dict[str, VariableOutput]]:
    if _STATION_SCOPE_KEY in output.variables:
        return _STATION_SCOPE_KEY, output.variables[_STATION_SCOPE_KEY]
    if len(output.variables) == 1:
        return next(iter(output.variables.items()))

    station_keys = ", ".join(sorted(output.variables))
    raise ModelOutputError(
        "ForecastInterface station output could not be resolved for STATION "
        f"prediction; expected {_STATION_SCOPE_KEY!r} or one station, got: "
        f"{station_keys}"
    )


def _availability_expr(frame: pl.DataFrame, column: str) -> pl.Expr:
    dtype = frame.schema.get(column)
    if dtype is None or dtype == pl.Null:
        return pl.lit(None, dtype=pl.Int64).alias(column)
    if not dtype.is_integer():
        raise ConfigurationError(
            f"{column} must contain integer UTC epoch microseconds"
        )
    return pl.col(column).cast(pl.Int64)


def _merge_hindcast_frames(
    cohort: list[GroupModelInputs], selected: list[str], name: str, keys: list[str]
) -> pl.DataFrame:
    frames: list[pl.DataFrame] = []
    for item in cohort:
        frame = getattr(item, name)
        if not isinstance(frame, pl.DataFrame):
            raise ConfigurationError(f"missing hindcast frame: {name}")
        frames.append(frame.filter(pl.col("station_id").is_in(selected)))
    availability_columns = sorted(
        {
            c
            for frame in frames
            for c in frame.columns
            if c.startswith("available_at_us:")
        }
    )
    if availability_columns:
        frames = [
            frame.with_columns(
                _availability_expr(frame, c) for c in availability_columns
            ).select(
                *[c for c in frame.columns if c not in availability_columns],
                *availability_columns,
            )
            for frame in frames
        ]
    merged = pl.concat(frames, how="vertical_relaxed").unique()
    if merged.is_empty():
        return merged
    if merged.unique(subset=keys).height != merged.height:
        raise ConfigurationError(f"conflicting hindcast input rows: {name}")
    return merged.sort(keys)


def _hindcast_variable_at_issue(
    variable: VariableOutput, issue: UtcDatetime, requested: set[UtcDatetime]
) -> VariableOutput | None:
    payload = {name: getattr(variable, name) for name in type(variable).model_fields}
    has_values = False
    for name in ("deterministic", "quantiles", "trajectories", "epistemic_uncertainty"):
        container: (
            DeterministicData
            | QuantileData
            | TrajectoryData
            | EpistemicUncertaintyData
            | None
        ) = getattr(variable, name)
        if container is None:
            continue
        # Apply the same FI-0.1.20 UTC boundary convention as valid times.
        # Aquacast 0.1.378 emits UTC wall times without a Polars timezone.
        frame = container.data.with_columns(
            pl.col("issue_datetime").cast(pl.Datetime("us", "UTC"))
        )
        if frame["issue_datetime"].null_count():
            raise ModelOutputError("batch hindcast returned null issue times")
        if set(frame["issue_datetime"].to_list()) - requested:
            raise ModelOutputError("batch hindcast returned unrequested issues")
        frame = frame.filter(pl.col("issue_datetime") == issue)
        if frame.is_empty():
            payload[name] = None
        else:
            fields = {
                key: getattr(container, key) for key in type(container).model_fields
            }
            fields["data"] = frame
            payload[name] = type(container).model_validate(fields)
            has_values = has_values or name != "epistemic_uncertainty"
    if variable.status is not VariableStatus.FAILURE and not has_values:
        return None
    return VariableOutput.model_validate(payload)


def _ensembles_from_station_variables(
    *,
    station_id: StationId,
    station_key: str,
    station_vars: dict[str, VariableOutput],
    issue_datetime: datetime,
    time_grid: ModelTimeGrid | None = None,
) -> dict[str, ForecastEnsemble]:
    ensembles: dict[str, ForecastEnsemble] = {}
    for parameter, var_output in station_vars.items():
        if var_output.status is VariableStatus.FAILURE:
            continue
        _log_variable_output_warning(
            station_key=station_key,
            parameter=parameter,
            var_output=var_output,
        )
        ensembles[parameter] = _ensemble_from_variable_output(
            station_id=station_id,
            parameter=parameter,
            issue_datetime=issue_datetime,
            var_output=var_output,
            time_grid=time_grid,
        )
    return ensembles


def _log_variable_output_warning(
    *,
    station_key: str,
    parameter: str,
    var_output: VariableOutput,
) -> None:
    if var_output.status is not VariableStatus.PARTIAL and not var_output.flags:
        return

    log.warning(
        "forecast_interface.variable_output_warning",
        station_key=station_key,
        parameter=parameter,
        status=var_output.status.name,
        flags=sorted(flag.name for flag in var_output.flags),
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class _InputProblem:
    reason: GroupMemberInputReason
    cause: FailureCause
    message: str
    counts: dict[str, int] = field(default_factory=dict[str, int])


def _future_columns(columns: Sequence[str], name: str) -> list[str]:
    """Plan 805 A2c: the value columns delivering future variable ``name``.

    ``name_<k>`` member columns win, in member order (as in
    ``ensemble_fanout._slice_member``); otherwise the bare column; otherwise
    none. The ``name_k`` layout is a SAP3 convention pending FI issue #2.
    """
    members = sorted(
        (c for c in columns if c != name and col_matches_feature(c, name)),
        key=lambda c: int(c[len(name) + 1 :]),
    )
    return members or ([name] if name in columns else [])


class ForecastInterfaceAdapter:
    def __init__(
        self,
        fi_model: ForecastModel,
        station_code_resolver: Callable[[StationId], str] | None = None,
        *,
        output_horizon_steps: int | None = None,
    ) -> None:
        if output_horizon_steps is not None and (
            type(output_horizon_steps) is not int or output_horizon_steps < 1
        ):
            raise ConfigurationError("output horizon must be a positive integer")
        self._output_horizon_steps = output_horizon_steps
        check_fi_version()
        self._model = fi_model
        self._station_code_resolver = station_code_resolver
        self.artifact_scope = ArtifactScope(fi_model.artifact_scope.value)
        self.data_requirements = self._project_requirements(fi_model.input_requirement)
        self.secondary_branches = self._project_secondary_branches(
            fi_model.input_requirement
        )

    def with_station_code_resolver(
        self, resolver: Callable[[StationId], str]
    ) -> ForecastInterfaceAdapter:
        """Attach (or replace) the GROUP station-code resolver; returns self."""
        self._station_code_resolver = resolver
        return self

    @property
    def station_code_resolver(self) -> Callable[[StationId], str] | None:
        """Plan 312: read-only view of the attached GROUP resolver, ``None``
        when absent. The operational cycle needs to observe absence to attach
        only when a resolver is missing (D3, existing-wins) without reaching
        into a private field. Read-only by design — there is no clearing API.
        """
        return self._station_code_resolver

    @property
    def config_hash(self) -> str | None:
        """Plan 157 T3 fixer round: an FI model's own `config_hash` (a
        SAP3-side convention, not part of the FI protocol — D1 ships an
        aquacast-style shim's config as package data alongside the native
        artifact, and this is how import-time drift between the two is
        detected) is NOT forwarded by default — this class has no
        `__getattr__` passthrough. Without this, every real FI model reaches
        `import_external_artifact` wrapped, and `getattr(model,
        "config_hash", None)` silently returns `None` regardless of what the
        wrapped model declares, disabling the drift check entirely."""
        return getattr(self._model, "config_hash", None)

    @property
    def serving_config_sha256(self) -> str | None:
        return getattr(self._model, "serving_config_sha256", None)

    @property
    def deployment_runtime(self) -> dict[str, str | int] | None:
        return getattr(self._model, "deployment_runtime", None)

    @property
    def config_path(self) -> str | None:
        """Plan 405 T2 — the companion to `config_hash` above, and for the same
        reason: this class has no `__getattr__` passthrough, so without an
        explicit property every wrapped model would report `None` and
        warm-start provenance would keep recording a NULL config path forever.

        ⛔ Not part of the FI protocol — a SAP3-side convention, like
        `config_hash`. A model that declares no path simply yields `None`, and
        the resolver then records NULL WITH A REASON rather than guessing."""
        return getattr(self._model, "config_path", None)

    @property
    def wrapped_model_class(self) -> str:
        model_type = type(self._model)
        return f"{model_type.__module__}.{model_type.__qualname__}"

    def _future_forced_time_steps(self, req: InputRequirement) -> tuple[timedelta, ...]:
        # Iterates req.dynamic directly (NOT _iter_dynamic_specs, which
        # discards the time_step key) so each branch's future_known-ness can
        # be attributed to ITS time_step, not flattened away.
        return tuple(
            sorted(
                time_step
                for time_step, spatial_spec in req.dynamic.items()
                if any(spec.future_known for spec in spatial_spec.data.values())
            )
        )

    def _assert_single_future_known_product(self, spec: DynamicInputSpec) -> None:
        # Plan 151 T2 (D4): Phase 3's per-track contract supports exactly ONE
        # non-empty future_known product per branch, with ONE ensemble_mode.
        # past_known products are NOT counted (D4 review fix) —
        # SeasonalPrecipRunoffRegression's second past_known product must
        # keep constructing. Same exception class as the sibling guards
        # above/below: discover_models() SKIPS this entry point rather than
        # darkening the whole registry (D21).
        future_products = [
            product for product, variables in spec.future_known.items() if variables
        ]
        if len(future_products) > 1:
            names = ", ".join(sorted(future_products))
            raise UnsupportedModelRequirementError(
                "ForecastInterface InputRequirement declares "
                f"{len(future_products)} non-empty future_known products in one "
                f"branch ({names}); Phase 3 supports exactly ONE forcing track "
                "per assignment (multi-product/mixed-mode requirements are a "
                "follow-on, D22)."
            )
        if not future_products:
            return
        modes = {
            variable.ensemble_mode
            for variable in spec.future_known[future_products[0]].values()
        }
        if len(modes) > 1:
            mode_names = ", ".join(sorted(mode.value for mode in modes))
            raise UnsupportedModelRequirementError(
                "ForecastInterface InputRequirement future_known product "
                f"{future_products[0]!r} mixes ensemble_mode values "
                f"({mode_names}) within one branch; Phase 3 supports exactly "
                "ONE ensemble_mode per forcing track (D4)."
            )

    def future_feature_horizons(self, time_step: timedelta) -> FeatureFetchHorizons:
        """Per-time-step, per-feature future horizons for the branch at
        ``time_step`` (Plan 151 D3) — WITHOUT the cross-branch/cross-variable
        max collapse `_project_requirements` performs. Looks up the branch
        selected by `time_step` directly (not necessarily the model's single
        deliverable branch, D32) so a caller can query ANY declared branch.
        Returns an EMPTY mapping — never raises — for a branch with no
        `future_known` (including a past-only branch or an undeclared
        `time_step`)."""
        return {
            FeatureName(name): FutureSteps(value=variable.future_steps)
            for _, variables in self._future_known_for_time_step(time_step)
            for name, variable in variables.items()
        }

    def future_feature_modes(
        self, time_step: timedelta
    ) -> Mapping[FeatureName, EnsembleMode]:
        """Per-time-step, per-feature ensemble mode for the branch at
        ``time_step`` (Plan 151 D3) — companion to `future_feature_horizons`.
        Empty mapping for a past-only/undeclared branch; never raises."""
        return {
            FeatureName(name): (
                EnsembleMode.ENSEMBLE
                if variable.ensemble_mode is FIEnsembleMode.ENSEMBLE
                else EnsembleMode.SINGLE
            )
            for _, variables in self._future_known_for_time_step(time_step)
            for name, variable in variables.items()
        }

    def future_feature_minima(self, time_step: timedelta) -> FeatureFetchHorizons:
        """FI admission floors for the selected branch; EXACT stays strict."""
        from forecast_interface.input.variable import HorizonSemantics

        return {
            FeatureName(name): FutureSteps(
                value=variable.min_future_steps
                if variable.horizon_semantics is HorizonSemantics.AT_MOST
                and variable.min_future_steps is not None
                else variable.future_steps
            )
            for _, variables in self._future_known_for_time_step(time_step)
            for name, variable in variables.items()
        }

    def _future_known_for_time_step(
        self, time_step: timedelta
    ) -> list[tuple[str, dict[str, FutureKnownVariable]]]:
        branch = self._model.input_requirement.dynamic.get(time_step)
        if branch is None:
            return []
        return [
            (product, variables)
            for _, spec in branch.data.items()
            for product, variables in spec.future_known.items()
        ]

    def _project_requirements(self, req: InputRequirement) -> ModelDataRequirements:
        # Plan 805 A2a: with several future-forced branches the FINEST step is
        # the primary and is all that `ModelDataRequirements` describes; the
        # others are projected separately (`secondary_branches`).
        future_forced_time_steps = self._future_forced_time_steps(req)[:1]

        spatial_reps: set[FISpatialRepresentation] = set()
        future_dynamic_features: set[str] = set()
        past_variables: list[tuple[str, PastKnownVariable]] = []
        future_variables: list[tuple[str, FutureKnownVariable]] = []
        forecast_horizon_steps: int | None = None
        any_ensemble_future = False

        for fi_rep, spec in self._iter_dynamic_specs(req):
            spatial_reps.add(fi_rep)
            self._assert_single_future_known_product(spec)

            for variables in spec.past_known.values():
                past_variables.extend(variables.items())

            for variables in spec.future_known.values():
                for name, variable in variables.items():
                    future_dynamic_features.add(name)
                    future_variables.append((name, variable))
                    if variable.ensemble_mode is FIEnsembleMode.ENSEMBLE:
                        any_ensemble_future = True
                    if forecast_horizon_steps is None:
                        forecast_horizon_steps = variable.future_steps
                    else:
                        forecast_horizon_steps = max(
                            forecast_horizon_steps, variable.future_steps
                        )

        # These three are all "a VALID FI requirement whose shape SAP3 cannot
        # represent" — the same class as the multi-future-forced-branch guard
        # above, and therefore the same exception type. Using ConfigurationError
        # here would defeat the plan's registry invariant: discover_models()
        # re-raises ConfigurationError, so ONE model declaring an unsupported
        # (but legal) shape would darken discovery for EVERY model. Genuine
        # application-configuration faults — a missing ModelTier, say — keep
        # raising ConfigurationError and keep hard-failing. Review major,
        # 2026-08-13.
        if not spatial_reps:
            raise UnsupportedModelRequirementError(
                "cannot derive spatial input type: InputRequirement declares no "
                "dynamic input"
            )
        if len(spatial_reps) > 1:
            rep_names = ", ".join(sorted(rep.value for rep in spatial_reps))
            raise UnsupportedModelRequirementError(
                f"multi-spatial input not supported in v1: {rep_names}"
            )
        if forecast_horizon_steps is None:
            if self._output_horizon_steps is None or len(req.dynamic) != 1:
                raise UnsupportedModelRequirementError(
                    "cannot derive forecast horizon: past-only FI models require "
                    "an explicit output horizon "
                    "and exactly one dynamic time-step branch"
                )
            forecast_horizon_steps = self._output_horizon_steps
            future_forced_time_steps = tuple(req.dynamic)
        elif self._output_horizon_steps is not None:
            raise ConfigurationError(
                "explicit output horizon is only supported for past-only models"
            )

        # A target's own past_known history is autoregressive conditioning
        # delivered from the TARGET channel (past_targets), never a forcing
        # feature — it must not leak into past_dynamic_features (the forcing
        # channel keyed for reanalysis fetch), regardless of its lookback vs the
        # forecast horizon. Its lookback STILL counts toward lookback_steps: the
        # model needs those past target steps, delivered from past_targets.
        past_dynamic_features: set[str] = set()
        lookback_steps = 1
        # Plan 239 T1b review (major): keep each forcing variable's OWN declared
        # lookback alongside the collapsed maximum. Target history uses its own
        # window too; forcing diagnostics select only forcing feature names.
        #
        # Per name this is a MAX across branches, NOT a conflict check. Unlike a
        # declared aggregation or unit — where two different values for one name
        # are a genuine model-configuration fault — the same variable legitimately
        # carries different lookbacks in different (product, time_step) branches,
        # and an early revision that raised on that broke 14 adapter tests. Max is
        # also exactly how `lookback_steps` above is derived, so the per-series
        # window can never exceed the frame actually assembled.
        declared_lookback: dict[str, int] = {}
        for name, variable in past_variables:
            lookback_steps = max(lookback_steps, variable.lookback)
            declared_lookback[name] = max(
                declared_lookback.get(name, 0), variable.lookback
            )
            if name not in req.targets:
                past_dynamic_features.add(name)

        # Plan 228 review fixer round (blocker): a model's DECLARED
        # per-variable aggregation (`PastKnownVariable.aggregation` /
        # `FutureKnownVariable.aggregation`) must survive projection into
        # `ModelDataRequirements` — dropping it here is exactly what let
        # input assembly fall back to matching purely on parameter NAME,
        # silently downgrading a legally-declared MAX to MEAN. `None`
        # (undeclared) is skipped, not recorded as a conflict-checkable
        # value; the SAME name declared with two DIFFERENT non-None methods
        # (across branches, or between a past- and future-known variable) is
        # a genuine model-configuration fault and raises, exactly like the
        # existing unit-conflict check below.
        declared_aggregation: dict[str, AggregationMethod] = {}
        for name, past_variable in past_variables:
            if past_variable.aggregation is None:
                continue
            self._record_conflict_checked(
                values=declared_aggregation,
                name=name,
                value=fi_aggregation_to_canonical(past_variable.aggregation),
                label="aggregation",
            )
        for name, future_variable in future_variables:
            if future_variable.aggregation is None:
                continue
            self._record_conflict_checked(
                values=declared_aggregation,
                name=name,
                value=fi_aggregation_to_canonical(future_variable.aggregation),
                label="aggregation",
            )

        # Plan 241 T2 — project the model's own horizon declaration.
        # Resolution rules, identical to `services/horizon_semantics.py`: ONE
        # variable declaring EXACT makes the whole model strict (an explicit
        # "I need my full horizon" must not be overridden by another variable's
        # tolerance), and otherwise the binding floor is the LARGEST declared —
        # satisfying the least tolerant variable satisfies the rest. Read
        # defensively: on FI < 0.1.20 the attributes simply do not exist, and
        # anything unreadable means "not declared", never a raise.
        declared_horizon_semantics: str | None = None
        declared_min_future_steps: int | None = None
        _floors: list[int] = []
        _saw_at_most = False
        for _name, _future_variable in future_variables:
            # 🔴 FI >= 0.1.20 DEFAULTS `horizon_semantics` to EXACT, so the field
            # being EXACT does NOT mean the model said so. Treating the default as
            # an explicit declaration would make every model look strict, the
            # provider opt-in would never be consulted again, and `cmal_pool_pt`
            # would fall from its 5-step floor to its declared ~15 — breaking a
            # model that works today. Pydantic's `model_fields_set` carries only
            # what the caller actually passed, which is the one reliable way to
            # tell "declared EXACT" from "did not declare".
            _fields_set: frozenset[str] = getattr(
                _future_variable, "model_fields_set", frozenset[str]()
            )
            if "horizon_semantics" not in _fields_set:
                declared_horizon_semantics = None
                declared_min_future_steps = None
                _saw_at_most = False
                break
            _semantics = getattr(_future_variable, "horizon_semantics", None)
            _value = getattr(_semantics, "value", None)
            if _value is None:
                declared_horizon_semantics = None
                declared_min_future_steps = None
                _saw_at_most = False
                break
            if _value != "at_most":
                declared_horizon_semantics = "exact"
                declared_min_future_steps = None
                _saw_at_most = False
                break
            _saw_at_most = True
            _floor = getattr(_future_variable, "min_future_steps", None)
            if isinstance(_floor, int) and not isinstance(_floor, bool):
                _floors.append(_floor)
        if _saw_at_most:
            declared_horizon_semantics = "at_most"
            declared_min_future_steps = max(_floors) if _floors else None

        [spatial_rep] = spatial_reps
        return ModelDataRequirements(
            target_parameters=frozenset(req.targets),
            required_past_targets=frozenset(
                name for name, _variable in past_variables if name in req.targets
            ),
            past_dynamic_features=frozenset(past_dynamic_features),
            future_dynamic_features=frozenset(future_dynamic_features),
            static_features=frozenset(req.static),
            # Plan 156: the FUTURE-FORCED branch(es) only — never a past-only
            # branch — so a downstream `next(iter(supported_time_steps))`
            # (services/model_onboarding.py, services/onboarding.py) can no
            # longer land on a resolution the model cannot forecast at. At
            # most one entry survives the guard above.
            supported_time_steps=frozenset(future_forced_time_steps),
            lookback_steps=lookback_steps,
            # V1 proxy: FI declares horizon only at output time; future_steps is
            # the input-forcing length used as the horizon proxy, endorsed in SF2.
            forecast_horizon_steps=forecast_horizon_steps,
            spatial_input_type=SpatialRepresentation(spatial_rep.value),
            ensemble_mode=(
                EnsembleMode.ENSEMBLE if any_ensemble_future else EnsembleMode.SINGLE
            ),
            declared_aggregations=frozenset(declared_aggregation.items()),
            declared_lookbacks=frozenset(declared_lookback.items()),
            declared_horizon_semantics=declared_horizon_semantics,
            declared_min_future_steps=declared_min_future_steps,
            time_grid=self._project_time_grid(
                req, next(iter(future_forced_time_steps))
            ),
        )

    def _secondary_time_steps(self, req: InputRequirement) -> tuple[timedelta, ...]:
        # Only a model with SEVERAL future-forced branches has secondary
        # branches; every other shape (including one future-forced branch plus
        # past-only branches) keeps the single flattened projection.
        future_forced = self._future_forced_time_steps(req)
        if len(future_forced) < 2:
            return ()
        return tuple(sorted(step for step in req.dynamic if step != future_forced[0]))

    def _project_secondary_branches(
        self, req: InputRequirement
    ) -> tuple[BranchRequirement, ...]:
        return tuple(
            self._project_branch(req, step) for step in self._secondary_time_steps(req)
        )

    def _project_branch(
        self, req: InputRequirement, time_step: timedelta
    ) -> BranchRequirement:
        # Same shape rules as the primary, applied to THIS branch alone; every
        # conflict check below is per branch, never across branches.
        branch_specs = req.dynamic[time_step].data
        if len(branch_specs) != 1:
            raise UnsupportedModelRequirementError(
                f"multi-spatial input not supported in v1: branch {time_step}"
            )
        [(fi_rep, spec)] = branch_specs.items()
        if SpatialRepresentation(fi_rep.value) is not (
            self.data_requirements.spatial_input_type
        ):
            raise UnsupportedModelRequirementError(
                f"branch {time_step} spatial input differs from the primary branch"
            )
        self._assert_single_future_known_product(spec)
        past = [
            item for variables in spec.past_known.values() for item in variables.items()
        ]
        future = [
            item
            for variables in spec.future_known.values()
            for item in variables.items()
        ]
        declared_lookback: dict[str, int] = {}
        for name, past_variable in past:
            declared_lookback[name] = max(
                declared_lookback.get(name, 0), past_variable.lookback
            )
        aggregation: dict[str, AggregationMethod] = {}
        max_nan: dict[str, int] = {}
        units: dict[str, Unit] = {
            name: target.unit for name, target in req.targets.items()
        }
        for name, variable in (*past, *future):
            if variable.aggregation is not None:
                self._record_conflict_checked(
                    values=aggregation,
                    name=name,
                    value=fi_aggregation_to_canonical(variable.aggregation),
                    label="aggregation",
                )
            self._record_conflict_checked(
                values=max_nan, name=name, value=variable.max_nan, label="max_nan"
            )
            self._record_conflict_checked(
                values=units, name=name, value=variable.unit, label="unit"
            )
        branch_names = {name for name, _ in (*past, *future)}
        canonical_units: dict[str, str] = {}
        unsupported_units: set[str] = set()
        for name in branch_names:
            try:
                canonical_units[name] = fi_unit_to_canonical(units[name])
            except ConfigurationError:
                unsupported_units.add(name)
        return BranchRequirement(
            time_step=time_step,
            time_grid=self._project_time_grid(req, time_step),
            lookback_steps=max((v.lookback for _, v in past), default=1),
            forecast_horizon_steps=max(
                (v.future_steps for _, v in future), default=None
            ),
            past_dynamic_features=frozenset(
                name for name, _ in past if name not in req.targets
            ),
            future_dynamic_features=frozenset(name for name, _ in future),
            required_past_targets=frozenset(
                name for name, _ in past if name in req.targets
            ),
            declared_lookbacks=frozenset(declared_lookback.items()),
            declared_aggregations=frozenset(aggregation.items()),
            declared_units=frozenset(canonical_units.items()),
            max_nan=frozenset(max_nan.items()),
            unsupported_units=frozenset(unsupported_units),
        )

    @staticmethod
    def _project_time_grid(
        req: InputRequirement, step: timedelta
    ) -> ModelTimeGrid | None:
        anchor = req.dynamic[step].anchor
        if anchor.origin is FIUnknown.UNKNOWN and anchor.label is FIPeriodLabel.UNKNOWN:
            return None
        if (
            not isinstance(anchor.origin, timedelta)
            or anchor.label is FIPeriodLabel.UNKNOWN
        ):
            raise UnsupportedModelRequirementError(
                "model time grid requires both a known origin and period label"
            )
        for spec in req.dynamic[step].data.values():
            for variables in (*spec.past_known.values(), *spec.future_known.values()):
                for name, variable in variables.items():
                    if effective_label(variable, anchor) is not anchor.label:
                        raise UnsupportedModelRequirementError(
                            f"variable {name!r} label differs "
                            "from the supported branch label"
                        )
        return ModelTimeGrid(
            grid=TimeGrid(step=step, phase=anchor.origin),
            label=PeriodLabel(anchor.label.value),
        )

    def _input_grid(
        self, delivered: ModelTimeGrid | None, time_step: timedelta
    ) -> FITimeGrid | FIUnknown:
        declared = self.data_requirements.time_grid
        if delivered != declared:
            raise ConfigurationError(
                "delivered time grid differs from model declaration"
            )
        if delivered is None:
            return FIUnknown.UNKNOWN
        if delivered.grid.step != time_step:
            raise ConfigurationError("delivered time grid differs from input time step")
        return FITimeGrid(
            step=delivered.grid.step,
            origin=delivered.grid.phase,
            label=FIPeriodLabel(delivered.label.value),
        )

    def _validate_artifact_grid(self, artifact: ModelArtifact) -> None:
        declared = self.data_requirements.time_grid
        if declared is None:
            return
        expected = self._input_grid(declared, declared.grid.step)
        actual = artifact_training_grid(artifact).grid
        if actual != expected:
            raise ConfigurationError(
                "artifact training grid is unknown or differs from model declaration"
            )

    def _declared_fi_units(self) -> dict[str, Unit]:
        units: dict[str, Unit] = {}

        for name, target in self._model.input_requirement.targets.items():
            self._record_conflict_checked(
                values=units,
                name=name,
                value=target.unit,
                label="unit",
            )

        for name, variable in self._iter_dynamic_variables(
            self._model.input_requirement
        ):
            self._record_conflict_checked(
                values=units,
                name=name,
                value=variable.unit,
                label="unit",
            )

        return units

    # declared_units() and unsupported_units() partition declared variables by
    # whether SAP3 has a canonical unit mapping for the ForecastInterface unit.
    def declared_units(self) -> dict[str, str]:
        units: dict[str, str] = {}

        for name, unit in self._declared_fi_units().items():
            try:
                units[name] = fi_unit_to_canonical(unit)
            except ConfigurationError:
                continue

        return units

    def unsupported_units(self) -> frozenset[str]:
        unsupported: set[str] = set()

        for name, unit in self._declared_fi_units().items():
            try:
                fi_unit_to_canonical(unit)
            except ConfigurationError:
                unsupported.add(name)

        return frozenset(unsupported)

    def past_weather_nan_tolerances(self, time_step: timedelta) -> dict[str, int]:
        _, spec = self._dynamic_spec_for_time_step(time_step)
        return self._past_known_nan_tolerances_for_spec(spec)

    def max_nan_tolerances(self) -> dict[str, int]:
        tolerances: dict[str, int] = {}

        for name, variable in self._iter_dynamic_variables(
            self._model.input_requirement
        ):
            self._record_conflict_checked(
                values=tolerances,
                name=name,
                value=variable.max_nan,
                label="max_nan",
            )

        return tolerances

    def _past_known_nan_tolerances(self) -> dict[str, int]:
        tolerances: dict[str, int] = {}

        for name, variable in self._iter_past_known_variables(
            self._model.input_requirement
        ):
            self._record_conflict_checked(
                values=tolerances,
                name=name,
                value=variable.max_nan,
                label="max_nan",
            )

        return tolerances

    def _future_known_nan_tolerances(self) -> dict[str, int]:
        tolerances: dict[str, int] = {}

        for name, variable in self._iter_future_known_variables(
            self._model.input_requirement
        ):
            self._record_conflict_checked(
                values=tolerances,
                name=name,
                value=variable.max_nan,
                label="max_nan",
            )

        return tolerances

    def _past_known_nan_tolerances_for_spec(
        self, spec: DynamicInputSpec
    ) -> dict[str, int]:
        """Plan 151 T6 (D9): the SELECTED branch's own tolerances — no
        flattening across every declared branch. Companion to
        `_past_known_nan_tolerances`, which stays the GROUP path's
        unmigrated (D8-group) flattened form."""
        tolerances: dict[str, int] = {}
        for variables in spec.past_known.values():
            for name, variable in variables.items():
                self._record_conflict_checked(
                    values=tolerances,
                    name=name,
                    value=variable.max_nan,
                    label="max_nan",
                )
        return tolerances

    def _future_known_nan_tolerances_for_spec(
        self, spec: DynamicInputSpec
    ) -> tuple[dict[str, int], dict[str, int]]:
        """Companion to `_past_known_nan_tolerances_for_spec` (D9). Also
        returns each variable's OWN declared ``future_steps`` — the NaN gate
        slices to it (D9: "a short-horizon feature is not counted NaN for
        lacking long-horizon steps") exactly as `_future_known_inputs` slices
        for `InputSeries` construction."""
        tolerances: dict[str, int] = {}
        future_steps: dict[str, int] = {}
        for variables in spec.future_known.values():
            for name, variable in variables.items():
                self._record_conflict_checked(
                    values=tolerances,
                    name=name,
                    value=variable.max_nan,
                    label="max_nan",
                )
                self._record_conflict_checked(
                    values=future_steps,
                    name=name,
                    value=variable.future_steps,
                    label="future_steps",
                )
        return tolerances, future_steps

    def _variables_over_nan_tolerance(
        self,
        *,
        past_targets: pl.DataFrame,
        past_dynamic: pl.DataFrame,
        future_dynamic: pl.DataFrame,
        time_step: timedelta | None = None,
        forcing_route: ForcingRoute = ForcingRoute.LEGACY_SUPERSET,
        time_grid: ModelTimeGrid | None = None,
        issue_time: UtcDatetime | None = None,
    ) -> dict[str, int]:
        # Gated independently per temporality (past_known vs future_known) and
        # checked against ONLY that temporality's frame(s). A model may declare
        # a past_known and a future_known variable with the SAME bare name
        # (e.g. SeasonalPrecipRunoffRegression's past_known
        # reanalysis/precipitation vs the base's future_known nwp/precipitation,
        # Plan 129) — resolving both to a single name-keyed tolerance dict and
        # picking "whichever frame has the column first" would silently drop
        # the NaN gate for whichever temporality is checked second. Reporting
        # keys are prefixed with the temporality so a name collision across
        # past/future stays distinguishable in the raised/logged detail.
        #
        # Plan 151 T6 (D9) + D10: ``forcing_route`` — NOT the presence of
        # ``time_step`` — is the discriminant here ("explicit discriminant,
        # never inference"). Only PER_TRACK inputs take the per-spec path,
        # where both tolerance maps derive from THAT ONE `DynamicInputSpec`
        # and each future_known variable's own declared ``future_steps``
        # bounds the count.
        #
        # LEGACY_SUPERSET keeps the pre-T6 FLATTENED tolerance maps and never
        # resolves ``time_step`` *in this gate* — that route is byte-for-byte
        # unchanged, error paths included. (Later input conversion still
        # calls `_dynamic_spec_for_time_step` for BOTH routes, exactly as
        # pre-T6 did: `_station_inputs_from_frames`.) Resolving it here would
        # let `_dynamic_spec_for_time_step`'s ConfigurationError pre-empt the
        # pre-T6 missing-column / max_nan error whenever a legacy caller
        # carries a ``time_step`` the requirement does not declare. The GROUP
        # path (predict_batch, D8-group — out of Phase 3 scope) reaches here
        # with the LEGACY default and ``time_step is None``, so it lands on
        # the same flattened branch it always did.
        future_steps_by_name: dict[str, int] = {}
        past_steps_by_name: dict[str, int] = {}
        if forcing_route is ForcingRoute.PER_TRACK or time_grid is not None:
            # The route is the ONLY discriminant: a missing ``time_step`` must
            # never demote a PER_TRACK input onto the flattened legacy branch,
            # which would silently apply tolerances this input never selected.
            # ``StationModelInputs.time_step`` is statically non-optional
            # (`types/model.py`) but unvalidated at runtime, and this helper's
            # own signature admits ``None`` — so fail loudly here, at the
            # boundary, BEFORE `predict()` runs. This is a SAP3-side
            # configuration fault, not an anticipated model failure, so it
            # raises (matching `_dynamic_spec_for_time_step`) rather than
            # returning ModelFailure.
            if time_step is None:
                declared = ", ".join(
                    str(step) for step in self._model.input_requirement.dynamic
                )
                raise ConfigurationError(
                    "ForecastInterface NaN gate reached on the "
                    f"{ForcingRoute.PER_TRACK.value!r} forcing route without a "
                    "time_step; per-track inputs must carry the resolved "
                    "time_step that selects the DynamicInputSpec "
                    f"(declared time steps: {declared})"
                )
            _, spec = self._dynamic_spec_for_time_step(time_step)
            past_tolerances = self._past_known_nan_tolerances_for_spec(spec)
            future_tolerances, future_steps_by_name = (
                self._future_known_nan_tolerances_for_spec(spec)
            )
            if time_grid is not None:
                if issue_time is None:
                    raise ConfigurationError(
                        "declared input gate requires an issue time"
                    )
                for variables in spec.past_known.values():
                    for name, variable in variables.items():
                        past_steps_by_name[name] = max(
                            past_steps_by_name.get(name, 0), variable.lookback
                        )
        else:
            past_tolerances = self._past_known_nan_tolerances()
            future_tolerances = self._future_known_nan_tolerances()

        over_tolerance: dict[str, int] = {}

        for name, tolerance in past_tolerances.items():
            frame = self._frame_with_column(
                name=name,
                frames=(
                    ("past_dynamic", past_dynamic),
                    ("past_targets", past_targets),
                ),
                temporality="past_known",
            )
            if time_grid is not None and issue_time is not None:
                start, end = time_grid.grid.lookback_bounds(
                    issue_time, past_steps_by_name[name]
                )
                frame = self._declared_window(frame, time_grid, start, end)
                availability = f"available_at_us:{name}"
                if availability in frame.columns:
                    frame = frame.with_columns(
                        pl.when(
                            pl.col(availability)
                            <= int(issue_time.timestamp() * 1_000_000)
                        )
                        .then(pl.col(name))
                        .otherwise(None)
                        .alias(name)
                    )
            missing_count = self._missing_value_count(frame=frame, name=name)
            if missing_count > tolerance:
                over_tolerance[f"past_known.{name}"] = missing_count

        for name, tolerance in future_tolerances.items():
            frame = self._future_frame(name=name, future_dynamic=future_dynamic)
            # Plan 151 T6 (D9): slice to THIS variable's own declared
            # `future_steps` before counting — a short-horizon feature must
            # not be evaluated over the whole (possibly longer, D5/D26)
            # frame a sibling feature/assignment needed. `future_steps_by_name`
            # is empty on every non-PER_TRACK route (D10), so the LEGACY
            # superset route and unselected GROUP paths remain unchanged.
            if time_grid is not None and issue_time is not None:
                start = time_grid.grid.floor(issue_time)
                frame = self._declared_window(
                    frame,
                    time_grid,
                    start,
                    ensure_utc(
                        start + future_steps_by_name[name] * time_grid.grid.step
                    ),
                )
            elif name in future_steps_by_name:
                frame = self._slice_to_future_steps(
                    frame=frame, name=name, future_steps=future_steps_by_name[name]
                )
            # Plan 805 A2c: the worst member (not the sum) is the count; a bare
            # column is its own single "member".
            missing_count = max(
                self._missing_value_count(frame=frame, name=column)
                for column in _future_columns(frame.columns, name)
            )
            if missing_count > tolerance:
                over_tolerance[f"future_known.{name}"] = missing_count

        return over_tolerance

    @staticmethod
    def _declared_window(
        frame: pl.DataFrame,
        grid: ModelTimeGrid,
        start: UtcDatetime,
        end: UtcDatetime,
    ) -> pl.DataFrame:
        offset = grid.grid.step if grid.label is PeriodLabel.END else timedelta(0)
        return frame.filter(
            (pl.col("timestamp") >= start + offset)
            & (pl.col("timestamp") < end + offset)
        )

    def _missing_value_count(self, *, frame: pl.DataFrame, name: str) -> int:
        series = frame.get_column(name)
        missing_count = series.null_count()

        # SAP3 treats both Polars nulls and IEEE float NaNs as missing for the
        # FI max_nan gate; values within tolerance are delivered unchanged.
        if series.dtype.is_float():
            missing_count += int(series.is_nan().fill_null(False).sum())

        return missing_count

    def _format_nan_tolerance_counts(self, counts: dict[str, int]) -> str:
        return ", ".join(f"{name}={count}" for name, count in sorted(counts.items()))

    def serialize_artifact(self, artifact: ModelArtifact) -> bytes:
        return self._model.serialize_artifact(artifact)

    def deserialize_artifact(self, raw: bytes) -> ModelArtifact:
        artifact = self._model.deserialize_artifact(raw)
        self._validate_artifact_grid(artifact)
        return artifact

    def train(
        self,
        data: StationTrainingData | GroupTrainingData,
        params: ModelParams,
        rng: random.Random,
    ) -> ModelArtifact:
        self._assert_single_deliverable_dynamic_branch()
        model_inputs = self._model_inputs_from_data(data)
        return self._model.train(model_inputs, config=params, rng=rng)

    @property
    def supports_warm_start(self) -> bool:
        """Plan 399 T1 — whether the WRAPPED FI model implements `retrain`.

        Read off `self._model`, exactly like `config_hash` above and for the
        same reason: this class has NO `__getattr__` passthrough. Because
        `retrain` below is defined unconditionally, a structural
        `isinstance(adapter, RetrainableStationModel)` would be True for EVERY
        FI model — including one whose inner model cannot retrain — and the
        refusal SAP3 owes (D2) would never fire for the one case it exists for.
        Callers MUST consult this property, not `isinstance`.
        """
        inner_supports = getattr(self._model, "supports_warm_start", None)
        if isinstance(inner_supports, bool):
            return inner_supports
        return callable(getattr(self._model, "retrain", None))

    def retrain(
        self,
        base_artifact: ModelArtifact,
        data: StationTrainingData | GroupTrainingData,
        params: ModelParams,
        rng: random.Random,
    ) -> ModelArtifact:
        """Plan 399 T1 — warm-start from an existing artifact.

        ⛔ No fall-back to `train`. The service layer refuses first
        (`services/training.py::supports_warm_start`); the narrow below is the
        library-level backstop, against FI's OWN `RetrainableModel` contract
        rather than reaching for an attribute the base `ForecastModel` protocol
        does not declare.
        """
        self._assert_single_deliverable_dynamic_branch()
        if not isinstance(self._model, FIRetrainableModel):
            raise ConfigurationError(
                "wrapped model does not implement ForecastInterface's "
                "RetrainableModel; SAP3 refuses rather than falling back to "
                "train (Plan 399 D2)"
            )
        self._validate_artifact_grid(base_artifact)
        model_inputs = self._model_inputs_from_data(data)
        return self._model.retrain(base_artifact, model_inputs, config=params, rng=rng)

    def evidence_inputs(
        self, inputs: StationModelInputs | GroupModelInputs
    ) -> ModelInputs:
        """Return the FI arrays this adapter will pass into prediction."""
        if isinstance(inputs, GroupModelInputs):
            serviceable_station_ids = tuple(
                station_id
                for station_id in inputs.station_ids
                if self._member_problem(inputs, station_id) is None
            )
            return self._model_inputs_from_group_data(
                inputs, station_ids=serviceable_station_ids
            )
        return self._model_inputs_from_data(
            self._within_declared_target_lookback(inputs)
        )

    def _within_declared_target_lookback(
        self, inputs: StationModelInputs
    ) -> StationModelInputs:
        """Plan 810: cut ``past_targets`` to the newest ``lookback`` rows the
        model declares, so the ``max_nan`` gate counts, and the model receives,
        only the window it asked for. The legacy superset frame is sized to the
        longest lookback among the station's co-assigned models; without the cut
        a null outside a model's own window refuses (or reaches) a model that
        never reads it.

        Predict-time only: the shared builders behind ``train`` and ``retrain``
        must keep delivering the full series. PER_TRACK and declared-grid inputs
        are already assembled per assignment and are left alone.
        """
        if (
            inputs.forcing_route is not ForcingRoute.LEGACY_SUPERSET
            or inputs.time_grid is not None
        ):
            return inputs
        spatial = self._model.input_requirement.dynamic.get(inputs.time_step)
        past_targets = inputs.data.past_targets
        if (
            spatial is None
            or len(spatial.data) != 1
            or "timestamp" not in past_targets.columns
        ):
            return inputs
        spec = next(iter(spatial.data.values()))
        past_dynamic = inputs.data.past_dynamic
        lookbacks = [
            variable.lookback
            for variables in spec.past_known.values()
            for name, variable in variables.items()
            if name in past_targets.columns and name not in past_dynamic.columns
        ]
        if not lookbacks:
            return inputs
        return replace(
            inputs,
            data=replace(
                inputs.data,
                past_targets=past_targets.sort("timestamp").tail(max(lookbacks)),
            ),
        )

    def predict(
        self,
        artifact: ModelArtifact,
        inputs: StationModelInputs,
        rng: random.Random,
        prior_state: bytes | None = None,
    ) -> tuple[dict[str, ForecastEnsemble], bytes | None]:
        if self.artifact_scope is ArtifactScope.GROUP:
            raise ConfigurationError("dispatch must key on artifact_scope")

        # BEFORE the NaN gate (review blocker, 2026-08-13): the gate flattens
        # across ALL branches, so a multi-branch requirement previously
        # surfaced as a misleading ModelOutputError ("max_nan exceeded") or
        # ConfigurationError ("missing <past-only-branch variable>") rather
        # than the real cause. The guard must be the FIRST thing every
        # delivery entry point does.
        self._assert_deliverable_dynamic_branches()
        self._validate_artifact_grid(artifact)
        self._input_grid(inputs.time_grid, inputs.time_step)
        inputs = self._within_declared_target_lookback(inputs)

        over_tolerance = self._variables_over_nan_tolerance(
            past_targets=inputs.data.past_targets,
            past_dynamic=inputs.data.past_dynamic,
            future_dynamic=inputs.data.future_dynamic,
            time_step=inputs.time_step,
            forcing_route=inputs.forcing_route,
            time_grid=inputs.time_grid,
            issue_time=inputs.issue_time,
        )
        if over_tolerance:
            raise ModelOutputError(
                "ForecastInterface input max_nan tolerance exceeded for "
                f"station {inputs.station_id}: "
                f"{self._format_nan_tolerance_counts(over_tolerance)}"
            )
        # Plan 805 A2b: an incomplete secondary branch is an anticipated input
        # failure; it is returned as FI's ModelFailure (translated like the
        # model's own), never half-delivered and never a bare exception.
        if (
            problem := self._secondary_branch_problem(
                inputs.data, inputs.issue_time, inputs.station_id
            )
        ) is not None:
            _output_from_result(
                ModelFailure(
                    model_name=self.wrapped_model_class,
                    issue_datetime=ensure_utc(inputs.issue_time),
                    cause=problem.cause,
                    message=problem.message,
                )
            )

        model_inputs = self._model_inputs_from_data(inputs)
        result = self._model.predict(
            artifact,
            inputs=model_inputs,
            issue_datetime=ensure_utc(inputs.issue_time),
            rng=rng,
        )
        output = _output_from_result(result)
        station_key, station_vars = _station_variables_for_single_station(output)
        if inputs.time_grid is not None and output.issue_datetime != inputs.issue_time:
            raise ModelOutputError("period output issue differs from requested issue")
        ensembles = _ensembles_from_station_variables(
            station_id=inputs.station_id,
            station_key=station_key,
            station_vars=station_vars,
            issue_datetime=output.issue_datetime,
            time_grid=inputs.time_grid,
        )
        if self._output_horizon_steps is not None and any(
            ensemble.forecast_horizon_steps != self._output_horizon_steps
            for ensemble in ensembles.values()
        ):
            raise ModelOutputError("output differs from configured execution horizon")
        if not ensembles:
            raise ModelOutputError("model produced no usable output")

        # ForecastInterface is state-free; prior_state is intentionally ignored.
        return ensembles, None

    def assess_group_inputs(
        self, inputs: GroupModelInputs
    ) -> tuple[GroupMemberInputIssue, ...]:
        self._assert_deliverable_dynamic_branches()
        issues: list[GroupMemberInputIssue] = []
        for station_id in inputs.station_ids:
            problem = self._member_problem(inputs, station_id)
            if problem is None:
                continue
            log.warning(
                "forecast_interface.station_input_nan_tolerance_exceeded"
                if problem.reason is GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED
                else "forecast_interface.station_input_branch_unusable",
                station_id=str(station_id),
                variables=problem.counts,
                reason=problem.reason.value,
            )
            issues.append(
                GroupMemberInputIssue(
                    station_id=station_id,
                    reason=problem.reason,
                    detail=self._issue_detail(problem.counts),
                )
            )
        return tuple(issues)

    def _issue_detail(self, counts: Mapping[str, int]) -> InputFailureDetail | None:
        """Plan 805 A4b: the shadow-scoreboard category of a NaN-gate issue,
        from its ``past_known.<name>`` / ``future_known.<name>`` keys; only for
        a multi-branch model, so every daily path keeps ``None``."""
        if not self.secondary_branches:
            return None
        targets = self.data_requirements.target_parameters
        found: set[InputFailureDetail] = set()
        for key in counts:
            temporality, _, name = key.partition(".")
            if temporality == "future_known":
                found.add("future_weather")
            elif name in targets:
                found.add("past_discharge")
            else:
                found.add("past_weather")
        order: tuple[InputFailureDetail, ...] = (
            "past_discharge",
            "past_weather",
            "future_weather",
        )
        return next((detail for detail in order if detail in found), None)

    def _member_problem(
        self, inputs: GroupModelInputs, station_id: StationId
    ) -> _InputProblem | None:
        data = inputs.for_station(station_id)
        if unavailable := self._unavailable_ensemble_inputs(
            inputs.time_step, data.future_dynamic
        ):
            return _InputProblem(
                reason=GroupMemberInputReason.INPUTS_UNAVAILABLE,
                cause=FailureCause.INPUT_DATA,
                message="no bare or member column for ensemble input(s): "
                + ", ".join(unavailable),
            )
        over_tolerance = self._variables_over_nan_tolerance(
            past_targets=data.past_targets,
            past_dynamic=data.past_dynamic,
            future_dynamic=data.future_dynamic,
            time_step=inputs.time_step,
            forcing_route=inputs.forcing_route,
            time_grid=inputs.time_grid,
            issue_time=inputs.issue_time,
        )
        if over_tolerance:
            return _InputProblem(
                reason=GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED,
                cause=FailureCause.INPUT_DATA,
                message="max_nan tolerance exceeded: "
                + self._format_nan_tolerance_counts(over_tolerance),
                counts=over_tolerance,
            )
        return self._secondary_branch_problem(data, inputs.issue_time, station_id)

    def _unavailable_ensemble_inputs(
        self, time_step: timedelta, future_dynamic: pl.DataFrame
    ) -> list[str]:
        """Plan 805 A2c: ENSEMBLE future variables with neither a bare nor a
        member column. A failure the gauge is excluded for, never a raise (FI:
        anticipated failure is returned); non-ENSEMBLE variables keep the
        pinned ``_frame_with_column`` ConfigurationError."""
        return sorted(
            name
            for _, variables in self._future_known_for_time_step(time_step)
            for name, variable in variables.items()
            if variable.ensemble_mode is FIEnsembleMode.ENSEMBLE
            and not _future_columns(future_dynamic.columns, name)
        )

    def _secondary_branch_problem(
        self,
        data: StationInputData,
        issue_time: UtcDatetime,
        station_id: StationId,
    ) -> _InputProblem | None:
        """First anticipated shortfall in a secondary branch's delivered frames.

        Absent frames, off-grid stamps and ``max_nan`` are SAP3's to catch;
        a series that is merely too short is the model's own ModelFailure.
        """
        for branch in self.secondary_branches:
            label = f"station {station_id} branch {branch.time_step}"
            frames = next(
                (b for b in data.secondary_dynamic if b.time_step == branch.time_step),
                None,
            )
            if frames is None or not (
                frames.past_targets.height
                or frames.past_dynamic.height
                or frames.future_dynamic.height
            ):
                return _InputProblem(
                    reason=GroupMemberInputReason.INPUTS_UNAVAILABLE,
                    cause=FailureCause.INPUT_DATA,
                    message=f"no input frames delivered for {label}",
                )
            if missing := self._missing_branch_columns(branch, frames):
                return _InputProblem(
                    reason=GroupMemberInputReason.INPUTS_UNAVAILABLE,
                    cause=FailureCause.INPUT_DATA,
                    message=f"{label} has no column for: {', '.join(missing)}",
                )
            if (stamp := self._off_grid_stamp(branch, frames)) is not None:
                return _InputProblem(
                    reason=GroupMemberInputReason.CADENCE_MISMATCH,
                    cause=FailureCause.GRID_MISMATCH,
                    message=f"{label} has timestamps off its declared grid: {stamp}",
                )
            over_tolerance = self._variables_over_nan_tolerance(
                past_targets=frames.past_targets,
                past_dynamic=frames.past_dynamic,
                future_dynamic=frames.future_dynamic,
                time_step=branch.time_step,
                forcing_route=ForcingRoute.PER_TRACK,
                time_grid=branch.time_grid,
                issue_time=issue_time,
            )
            if over_tolerance:
                return _InputProblem(
                    reason=GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED,
                    cause=FailureCause.INPUT_DATA,
                    message=f"{label} max_nan tolerance exceeded: "
                    + self._format_nan_tolerance_counts(over_tolerance),
                    counts=over_tolerance,
                )
        return None

    @staticmethod
    def _missing_branch_columns(
        branch: BranchRequirement, frames: BranchFrames
    ) -> list[str]:
        # A column counts only if its frame has rows: a station that lost all
        # its rows of a declared variable has nothing to deliver, which is not
        # the same as a series that is merely too short.
        past = {name for name, _ in branch.declared_lookbacks}
        have_past = {
            *(frames.past_dynamic.columns if frames.past_dynamic.height else ()),
            *(frames.past_targets.columns if frames.past_targets.height else ()),
        }
        future_columns = (
            frames.future_dynamic.columns if frames.future_dynamic.height else []
        )
        # A future variable is present as a bare column or as `name_k` members.
        missing_future = {
            name
            for name in branch.future_dynamic_features
            if not _future_columns(future_columns, name)
        }
        return sorted([*(past - have_past), *missing_future])

    @staticmethod
    def _off_grid_stamp(branch: BranchRequirement, frames: BranchFrames) -> str | None:
        if branch.time_grid is None:
            return None
        grid = branch.time_grid.grid
        for frame in (frames.past_targets, frames.past_dynamic, frames.future_dynamic):
            if "timestamp" not in frame.columns or frame.is_empty():
                continue
            try:
                validate_on_grid(frame["timestamp"], grid.step, grid.phase, "timestamp")
            except ValueError as exc:
                return str(exc)
        return None

    def predict_batch(
        self,
        artifact: ModelArtifact,
        inputs: GroupModelInputs,
        rng: random.Random,
    ) -> dict[StationId, tuple[dict[str, ForecastEnsemble], bytes | None]]:
        if self.artifact_scope is ArtifactScope.STATION:
            raise ConfigurationError("dispatch must key on artifact_scope")

        # BEFORE the per-station NaN gate — see predict() above.
        self._assert_deliverable_dynamic_branches()
        self._validate_artifact_grid(artifact)
        self._input_grid(inputs.time_grid, inputs.time_step)

        station_codes_by_id = {
            station_id: self._station_code(station_id)
            for station_id in inputs.station_ids
        }
        excluded_ids = {issue.station_id for issue in self.assess_group_inputs(inputs)}
        serviceable_station_ids = [
            sid for sid in inputs.station_ids if sid not in excluded_ids
        ]
        if not serviceable_station_ids:
            raise ModelOutputError(
                "ForecastInterface input max_nan tolerance exceeded for all stations"
            )

        station_ids_by_code = {
            station_codes_by_id[station_id]: station_id
            for station_id in serviceable_station_ids
        }
        model_inputs = self._model_inputs_from_group_data(
            inputs,
            station_ids=tuple(serviceable_station_ids),
        )
        result = self._model.predict(
            artifact,
            inputs=model_inputs,
            issue_datetime=ensure_utc(inputs.issue_time),
            rng=rng,
        )
        output = _output_from_result(result)
        missing = set(station_ids_by_code) - set(output.variables)
        if inputs.time_grid is not None and output.issue_datetime != inputs.issue_time:
            raise ModelOutputError("period output issue differs from requested issue")
        if missing:
            raise ModelOutputError(
                f"ForecastInterface model omitted requested stations: {sorted(missing)}"
            )

        forecasts: dict[
            StationId, tuple[dict[str, ForecastEnsemble], bytes | None]
        ] = {}
        for station_key, station_vars in output.variables.items():
            try:
                station_id = station_ids_by_code[station_key]
            except KeyError as exc:
                raise ModelOutputError(
                    "ForecastInterface model returned unknown station key "
                    f"{station_key!r}"
                ) from exc

            ensembles = _ensembles_from_station_variables(
                station_id=station_id,
                station_key=station_key,
                station_vars=station_vars,
                issue_datetime=output.issue_datetime,
                time_grid=inputs.time_grid,
            )
            if not ensembles:
                log.warning(
                    "forecast_interface.station_output_skipped",
                    station_key=station_key,
                    reason="no usable variable output",
                )
                continue

            forecasts[station_id] = (ensembles, None)

        if not forecasts:
            if all(
                station_vars
                and all(
                    v.status is VariableStatus.FAILURE for v in station_vars.values()
                )
                for station_vars in output.variables.values()
            ):
                raise ModelPredictionFailure(
                    "model produced no usable output: "
                    "model returned only failed variables"
                )
            raise ModelOutputError("model produced no usable output")
        return forecasts

    @property
    def supports_batch_hindcast(self) -> bool:
        advertised = getattr(self._model, "supports_batch_hindcast", True)
        return advertised is True and isinstance(self._model, FIBatchHindcastModel)

    def hindcast_batch(
        self,
        artifact: ModelArtifact,
        inputs: tuple[GroupModelInputs, ...],
        rng: random.Random,
    ) -> dict[
        UtcDatetime, dict[StationId, tuple[dict[str, ForecastEnsemble], bytes | None]]
    ]:
        if not self.supports_batch_hindcast or not isinstance(
            self._model, FIBatchHindcastModel
        ):
            raise ConfigurationError("wrapped model does not support FI batch hindcast")
        if not inputs:
            raise ValueError("hindcast batch requires at least one issue")
        inputs = tuple(
            replace(item, issue_time=ensure_utc(item.issue_time)) for item in inputs
        )
        issues = tuple(item.issue_time for item in inputs)
        if issues != tuple(sorted(set(issues))):
            raise ValueError("hindcast issues must be unique and increasing")
        self._assert_single_deliverable_dynamic_branch()
        self._validate_artifact_grid(artifact)
        first = inputs[0]
        for item in inputs:
            self._input_grid(item.time_grid, item.time_step)
            if (item.group_id, item.time_step, item.forecast_horizon_steps) != (
                first.group_id,
                first.time_step,
                first.forecast_horizon_steps,
            ) or item.forcing_route is not ForcingRoute.LEGACY_SUPERSET:
                raise ConfigurationError("incompatible hindcast batch input context")
        results: dict[
            UtcDatetime,
            dict[StationId, tuple[dict[str, ForecastEnsemble], bytes | None]],
        ] = {issue: {} for issue in issues}
        errors: dict[tuple[UtcDatetime, StationId], str] = {}
        cohorts: dict[tuple[StationId, ...], list[GroupModelInputs]] = {}
        for item in inputs:
            problems = self.assess_group_inputs(item)
            excluded = {problem.station_id for problem in problems}
            for problem in problems:
                errors[item.issue_time, problem.station_id] = problem.reason.value
            eligible = tuple(sorted(set(item.station_ids) - excluded, key=str))
            if eligible:
                cohorts.setdefault(eligible, []).append(item)
        for station_ids, cohort in cohorts.items():
            try:
                codes = {self._station_code(sid): sid for sid in station_ids}
                if len(codes) != len(station_ids):
                    raise ConfigurationError(
                        "duplicate station codes in hindcast cohort"
                    )
                if len(cohort) == 1:
                    results[cohort[0].issue_time] = self.predict_batch(
                        artifact, cohort[0], rng
                    )
                    continue
                selected = [str(sid) for sid in station_ids]

                if any(
                    (item.static is None) != (cohort[0].static is None)
                    for item in cohort
                ):
                    raise ConfigurationError("inconsistent hindcast static context")
                merged = replace(
                    cohort[0],
                    station_ids=station_ids,
                    past_targets=_merge_hindcast_frames(
                        cohort, selected, "past_targets", ["station_id", "timestamp"]
                    ),
                    past_dynamic=_merge_hindcast_frames(
                        cohort, selected, "past_dynamic", ["station_id", "timestamp"]
                    ),
                    future_dynamic=_merge_hindcast_frames(
                        cohort, selected, "future_dynamic", ["station_id", "timestamp"]
                    ),
                    static=_merge_hindcast_frames(
                        cohort, selected, "static", ["station_id"]
                    )
                    if cohort[0].static is not None
                    else None,
                )
                requested = {item.issue_time for item in cohort}
                result = self._model.hindcast(
                    artifact,
                    inputs=self._model_inputs_from_group_data(merged),
                    issue_datetimes=[item.issue_time for item in cohort],
                    rng=rng,
                )
                output = _output_from_result(result)
                if set(output.variables) - set(codes):
                    raise ModelOutputError("batch hindcast returned unknown stations")
                for code, variables in output.variables.items():
                    for issue in requested:
                        sliced = {
                            name: value
                            for name, variable in variables.items()
                            if (
                                value := _hindcast_variable_at_issue(
                                    variable, issue, requested
                                )
                            )
                            is not None
                        }
                        missing = [
                            name
                            for name, variable in variables.items()
                            if variable.status is not VariableStatus.FAILURE
                            and name not in sliced
                        ]
                        if missing:
                            errors[issue, codes[code]] = (
                                "missing issue block: " + ", ".join(sorted(missing))
                            )
                            continue
                        ensembles = _ensembles_from_station_variables(
                            station_id=codes[code],
                            station_key=code,
                            station_vars=sliced,
                            issue_datetime=issue,
                            time_grid=first.time_grid,
                        )
                        if ensembles:
                            results[issue][codes[code]] = (ensembles, None)
            except (ModelOutputError, ConfigurationError, ValueError) as exc:
                for item in cohort:
                    results[item.issue_time].clear()
                    for sid in station_ids:
                        errors[item.issue_time, sid] = f"{type(exc).__name__}: {exc}"
        for item in inputs:
            for sid in set(item.station_ids) - set(results[item.issue_time]):
                log.warning(
                    "forecast_interface.hindcast_member_failed",
                    station_id=str(sid),
                    issue_time=str(item.issue_time),
                    reason=errors.get(
                        (item.issue_time, sid), "missing or failed model output"
                    ),
                )
        return results

    def _iter_dynamic_specs(
        self, req: InputRequirement
    ) -> Iterator[tuple[FISpatialRepresentation, DynamicInputSpec]]:
        secondary = self._secondary_time_steps(req)
        for time_step, spatial_spec in req.dynamic.items():
            if time_step not in secondary:
                yield from spatial_spec.data.items()

    def _iter_dynamic_variables(
        self, req: InputRequirement
    ) -> Iterator[tuple[str, PastKnownVariable | FutureKnownVariable]]:
        for _, spec in self._iter_dynamic_specs(req):
            for variables in spec.past_known.values():
                yield from variables.items()
            for variables in spec.future_known.values():
                yield from variables.items()

    def _iter_past_known_variables(
        self, req: InputRequirement
    ) -> Iterator[tuple[str, PastKnownVariable]]:
        for _, spec in self._iter_dynamic_specs(req):
            for variables in spec.past_known.values():
                yield from variables.items()

    def _iter_future_known_variables(
        self, req: InputRequirement
    ) -> Iterator[tuple[str, FutureKnownVariable]]:
        for _, spec in self._iter_dynamic_specs(req):
            for variables in spec.future_known.values():
                yield from variables.items()

    def _model_inputs_from_data(
        self,
        data: (
            StationModelInputs
            | GroupModelInputs
            | StationTrainingData
            | GroupTrainingData
        ),
    ) -> ModelInputs:
        if hasattr(data, "station_ids"):
            return self._model_inputs_from_group_data(
                cast("GroupModelInputs | GroupTrainingData", data)
            )
        if hasattr(data, "station_id"):
            return self._model_inputs_from_station_model_inputs(
                cast("StationModelInputs", data)
            )
        return self._model_inputs_from_station_training_data(
            cast("StationTrainingData", data)
        )

    def _model_inputs_from_station_model_inputs(
        self,
        data: StationModelInputs,
    ) -> ModelInputs:
        # Plan 151 T6 (D9) + D10: the per-variable future_steps slice applies
        # on the single-station, single-cycle `predict()` route AND ONLY when
        # `forcing_route` says these inputs came from the per-track assembler.
        # Both `train()` (a multi-sample window, `.head(future_steps)` would
        # truncate the whole training set to its first N rows) and
        # `predict_batch` (GROUP, explicitly out of Phase 3 scope, D8-group)
        # keep the UNSLICED frame — this is the one place a `future_dynamic`
        # frame genuinely represents "one cycle's worth of future rows".
        #
        # The LEGACY superset route (`services/operational_inputs.py`) also
        # keeps the UNSLICED frame: `build_superset_requirements` sizes ONE
        # frame to the MAX horizon across the station's co-assigned models
        # (`services/operational_inputs.py:495`), so a shorter-horizon model
        # is routinely over-delivered BY DESIGN and forecasts the full frame
        # (`models/nwp_regression.py`: "Over-delivery ... is tolerated and
        # forecast in full"). Slicing there would silently shorten that
        # model's horizon.
        station_inputs = self._station_inputs_from_station_data(
            data=data.data,
            time_step=data.time_step,
            forcing_route=data.forcing_route,
        )
        return ModelInputs(
            stations={_STATION_SCOPE_KEY: station_inputs},
            grid=self._input_grid(data.time_grid, data.time_step),
        )

    def _model_inputs_from_station_training_data(
        self,
        data: StationTrainingData,
    ) -> ModelInputs:
        station_inputs = self._station_inputs_from_frames(
            past_targets=data.past_targets,
            past_dynamic=data.past_dynamic,
            future_dynamic=data.future_dynamic,
            static=data.static,
            time_step=data.time_step,
        )
        return ModelInputs(
            stations={_STATION_SCOPE_KEY: station_inputs},
            grid=self._input_grid(data.time_grid, data.time_step),
        )

    def _model_inputs_from_group_data(
        self,
        data: GroupModelInputs | GroupTrainingData,
        *,
        station_ids: tuple[StationId, ...] | None = None,
    ) -> ModelInputs:
        selected_station_ids = data.station_ids if station_ids is None else station_ids
        return ModelInputs(
            grid=self._input_grid(data.time_grid, data.time_step),
            stations={
                self._station_code(station_id): self._station_inputs_from_station_data(
                    data=data.for_station(station_id),
                    time_step=data.time_step,
                    forcing_route=data.forcing_route
                    if isinstance(data, GroupModelInputs)
                    else ForcingRoute.LEGACY_SUPERSET,
                )
                for station_id in selected_station_ids
            },
        )

    def _station_inputs_from_station_data(
        self,
        *,
        data: StationInputData | StationTrainingData,
        time_step: timedelta,
        forcing_route: ForcingRoute = ForcingRoute.LEGACY_SUPERSET,
    ) -> StationInputs:
        return self._station_inputs_from_frames(
            past_targets=data.past_targets,
            past_dynamic=data.past_dynamic,
            future_dynamic=data.future_dynamic,
            static=data.static,
            time_step=time_step,
            forcing_route=forcing_route,
            secondary_dynamic=(
                data.secondary_dynamic if isinstance(data, StationInputData) else ()
            ),
        )

    def _assert_deliverable_dynamic_branches(self) -> None:
        # Plan 805 A2b: a model with several future-forced branches delivers
        # its primary plus every secondary branch. What stays undeliverable is
        # a PAST-ONLY branch beside one future-forced branch (Plan 156): it is
        # folded into the primary lookback, so SAP3 has no frames of its own
        # for it and would omit it silently.
        secondary = set(self._secondary_time_steps(self._model.input_requirement))
        primary = sorted(
            step
            for step in self._model.input_requirement.dynamic
            if step not in secondary
        )
        if len(primary) > 1:
            raise self._undeliverable_branches_error(primary)

    def _steps_text(self) -> str:
        return ", ".join(
            str(step) for step in sorted(self._model.input_requirement.dynamic)
        )

    @staticmethod
    def _undeliverable_branches_error(
        steps: list[timedelta],
    ) -> UnsupportedModelRequirementError:
        resolutions = ", ".join(str(step) for step in steps)
        return UnsupportedModelRequirementError(
            "ForecastInterface InputRequirement declares more than one "
            f"time_step branch ({resolutions}) that SAP3 cannot deliver: a "
            "past-only branch beside a single future-forced branch has no "
            "input frames of its own and would be silently omitted from "
            "ModelInputs (Plan 156)."
        )

    def _assert_single_deliverable_dynamic_branch(self) -> None:
        # Plan 156 (blocker follow-up): a requirement with one FUTURE-FORCED
        # branch plus a past-only branch is ACCEPTED at construction (Plan
        # 151 T2 needs that shape constructible), but delivery below builds
        # only ONE `dynamic={time_step: ...}` entry — the ACTIVE branch
        # matching the caller's `time_step`. A second, past-only branch's
        # variables (e.g. a daily `soil_moisture`) would be fetched and
        # NaN-checked (both flatten across ALL branches) yet silently
        # OMITTED from what the model actually receives — an incomplete
        # input that produces a plausible but wrong result, exactly what
        # this plan exists to prevent. Until real multi-resolution delivery
        # lands (Plan 153), fail loudly here instead of construction time,
        # so Plan 151's per-branch accessors stay usable without the
        # adapter claiming full operational support.
        branches = self._model.input_requirement.dynamic
        if len(branches) > 1 and self.secondary_branches:
            raise UnsupportedModelRequirementError(
                "training, retraining and batch hindcast of a multi-branch "
                "model are not supported: this ForecastInterface model "
                f"declares several time_step branches ({self._steps_text()}); "
                "only predict delivers them (Plan 806 scope)."
            )
        if len(branches) > 1:
            raise self._undeliverable_branches_error(sorted(branches))

    def _station_inputs_from_frames(
        self,
        *,
        past_targets: pl.DataFrame,
        past_dynamic: pl.DataFrame,
        future_dynamic: pl.DataFrame,
        static: pl.DataFrame | None,
        time_step: timedelta,
        forcing_route: ForcingRoute = ForcingRoute.LEGACY_SUPERSET,
        secondary_dynamic: tuple[BranchFrames, ...] = (),
    ) -> StationInputs:
        self._assert_deliverable_dynamic_branches()
        rep, spec = self._dynamic_spec_for_time_step(time_step)
        dynamic_inputs = DynamicInputs(
            past_known=self._past_known_inputs(
                spec=spec,
                past_targets=past_targets,
                past_dynamic=past_dynamic,
            ),
            future_known=self._future_known_inputs(
                spec=spec,
                future_dynamic=future_dynamic,
                forcing_route=forcing_route,
            ),
        )
        return StationInputs(
            dynamic={
                time_step: SpatialInputs(data={rep: dynamic_inputs}),
                **self._secondary_dynamic_inputs(secondary_dynamic),
            },
            static=self._static_inputs(static),
        )

    def _secondary_dynamic_inputs(
        self, delivered: tuple[BranchFrames, ...]
    ) -> dict[timedelta, SpatialInputs]:
        # A branch with absent frames or declared columns is omitted. predict()
        # has already returned it as a failure (`_secondary_branch_problem`)
        # before the model is called, so omission only shows up in evidence of
        # an input that was not served.
        by_step = {b.time_step: b for b in delivered}
        return {
            branch.time_step: self._secondary_spatial_inputs(
                branch, by_step[branch.time_step]
            )
            for branch in self.secondary_branches
            if branch.time_step in by_step
            and not self._missing_branch_columns(branch, by_step[branch.time_step])
        }

    def _secondary_spatial_inputs(
        self, branch: BranchRequirement, frames: BranchFrames
    ) -> SpatialInputs:
        rep, spec = self._dynamic_spec_for_time_step(branch.time_step)
        return SpatialInputs(
            data={
                rep: DynamicInputs(
                    past_known=self._past_known_inputs(
                        spec=spec,
                        past_targets=frames.past_targets,
                        past_dynamic=frames.past_dynamic,
                    ),
                    # A secondary branch is always assembled per branch, so
                    # each variable is cut to its own declared future_steps.
                    future_known=self._future_known_inputs(
                        spec=spec,
                        future_dynamic=frames.future_dynamic,
                        forcing_route=ForcingRoute.PER_TRACK,
                    ),
                )
            }
        )

    def _past_known_inputs(
        self,
        *,
        spec: DynamicInputSpec,
        past_targets: pl.DataFrame,
        past_dynamic: pl.DataFrame,
    ) -> dict[str, dict[str, InputSeries]]:
        return {
            product: product_inputs
            for product, variables in spec.past_known.items()
            if (
                product_inputs := {
                    name: self._past_input_series(
                        name=name,
                        variable=variable,
                        past_targets=past_targets,
                        past_dynamic=past_dynamic,
                    )
                    for name, variable in variables.items()
                }
            )
        }

    def _future_known_inputs(
        self,
        *,
        spec: DynamicInputSpec,
        future_dynamic: pl.DataFrame,
        forcing_route: ForcingRoute = ForcingRoute.LEGACY_SUPERSET,
    ) -> dict[str, dict[str, InputSeries]]:
        def _series_frame(name: str, variable: FutureKnownVariable) -> pl.DataFrame:
            frame = self._future_frame(name=name, future_dynamic=future_dynamic)
            if forcing_route is ForcingRoute.PER_TRACK:
                frame = self._slice_to_future_steps(
                    frame=frame, name=name, future_steps=variable.future_steps
                )
            return frame

        return {
            product: product_inputs
            for product, variables in spec.future_known.items()
            if (
                product_inputs := {
                    name: self._future_input_series(
                        frame=_series_frame(name, variable),
                        name=name,
                        unit=variable.unit,
                    )
                    for name, variable in variables.items()
                }
            )
        }

    def _slice_to_future_steps(
        self, *, frame: pl.DataFrame, name: str, future_steps: int
    ) -> pl.DataFrame:
        """Plan 151 T6 (D9): the earliest ``future_steps`` rows by
        ``timestamp`` — this variable's OWN declared horizon, never the
        frame's full length. A per-assignment frame may be assembled longer
        than one variable needs (its own `InputFrameHorizon` is the MAX
        across the assignment's own features, D9), and the underlying track
        may be fetched longer still to satisfy a sibling assignment sharing
        the track (D5/D26) — this is the slice that keeps a short-horizon
        feature from receiving (and being NaN-checked against) more rows
        than it ever declared.

        ``frame`` is ``future_dynamic`` — a UNION frame potentially pivoted
        across every future_known variable, each of which may carry its own
        feature-local timestamp set (D9 permits this). A row absent from
        THIS variable's own set is a STRUCTURAL null the pivot introduced,
        never a value this variable declared and never one of its "earliest"
        rows (review fold-in — blocker): filtering to ``name``'s non-null
        rows BEFORE sorting/capping is what makes ``head(future_steps)``
        select this variable's own earliest real values rather than the
        union frame's earliest positions, which can interleave a sibling
        variable's longer-horizon-only timestamps ahead of this variable's
        genuine (but later-sorted-among-nulls) ones. A genuine in-window
        NaN (a float NaN, not a polars null) still survives this filter and
        is still counted by the NaN gate — only STRUCTURAL absence is
        removed.

        Reached ONLY from ``ForcingRoute.PER_TRACK`` inputs (D10); the legacy
        superset route never calls it."""
        if "timestamp" not in frame.columns:
            return frame
        # Plan 805 A2c: with member columns a row is structural only when ALL
        # of them are null (a bare column is its own single member).
        return (
            frame.filter(
                pl.any_horizontal(
                    pl.col(column).is_not_null()
                    for column in _future_columns(frame.columns, name)
                )
            )
            .sort("timestamp")
            .head(future_steps)
        )

    def _past_input_series(
        self,
        *,
        name: str,
        variable: PastKnownVariable,
        past_targets: pl.DataFrame,
        past_dynamic: pl.DataFrame,
    ) -> InputSeries:
        return self._input_series_from_frame(
            frame=self._frame_with_column(
                name=name,
                frames=(
                    ("past_dynamic", past_dynamic),
                    ("past_targets", past_targets),
                ),
                temporality="past_known",
            ),
            name=name,
            unit=variable.unit,
            availability_column=f"available_at_us:{name}",
        )

    def _future_input_series(
        self, *, frame: pl.DataFrame, name: str, unit: Unit
    ) -> InputSeries:
        return self._input_series_from_frame(
            frame=frame,
            name=name,
            unit=unit,
            value_columns=_future_columns(frame.columns, name),
        )

    def _input_series_from_frame(
        self,
        *,
        frame: pl.DataFrame,
        name: str,
        unit: Unit,
        availability_column: str | None = None,
        value_columns: list[str] | None = None,
    ) -> InputSeries:
        if "timestamp" not in frame.columns:
            raise ConfigurationError(
                f"missing timestamp column for ForecastInterface input {name!r}"
            )
        columns: list[str | pl.Expr] = ["timestamp", *(value_columns or [name])]
        if availability_column is not None:
            columns.append(
                _availability_expr(frame, availability_column).alias("available_at_us")
            )
        data = frame.select(columns).rename({"timestamp": "datetime"})
        return InputSeries(unit=unit, data=data.sort("datetime"))

    def _future_frame(self, *, name: str, future_dynamic: pl.DataFrame) -> pl.DataFrame:
        """``future_dynamic`` if it carries ``name`` as a bare or ``name_k``
        member column (Plan 805 A2c); otherwise the pinned missing-column
        ConfigurationError."""
        if _future_columns(future_dynamic.columns, name):
            return future_dynamic
        return self._frame_with_column(
            name=name,
            frames=(("future_dynamic", future_dynamic),),
            temporality="future_known",
        )

    def _frame_with_column(
        self,
        *,
        name: str,
        frames: tuple[tuple[str, pl.DataFrame], ...],
        temporality: str,
    ) -> pl.DataFrame:
        for _frame_name, frame in frames:
            if name in frame.columns:
                return frame

        source_names = ", ".join(frame_name for frame_name, _ in frames)
        raise ConfigurationError(
            f"missing ForecastInterface {temporality} input {name!r}; "
            f"not found in {source_names}"
        )

    def _static_inputs(
        self, static: pl.DataFrame | None
    ) -> dict[str, int | float | str]:
        static_names = self._model.input_requirement.static
        if static is None or not static_names:
            return {}

        missing = static_names - set(static.columns)
        if missing:
            missing_names = ", ".join(sorted(missing))
            raise ConfigurationError(
                f"missing ForecastInterface static input(s): {missing_names}"
            )
        if static.height != 1:
            raise ConfigurationError(
                "ForecastInterface static input frame must contain exactly one row"
            )

        row = static.select(sorted(static_names)).row(0, named=True)
        return {name: self._static_value(name, row[name]) for name in static_names}

    def _static_value(self, name: str, value: object) -> int | float | str:
        if isinstance(value, bool):
            raise ConfigurationError(
                f"ForecastInterface static input {name!r} must be int, float, or str"
            )
        if isinstance(value, int | float | str):
            return value
        raise ConfigurationError(
            f"ForecastInterface static input {name!r} must be int, float, or str"
        )

    def _dynamic_spec_for_time_step(
        self,
        time_step: timedelta,
    ) -> tuple[FISpatialRepresentation, DynamicInputSpec]:
        try:
            spatial_spec = self._model.input_requirement.dynamic[time_step]
        except KeyError as exc:
            supported = ", ".join(
                str(step) for step in self._model.input_requirement.dynamic
            )
            raise ConfigurationError(
                f"ForecastInterface input requirement does not declare time_step "
                f"{time_step}; supported time steps: {supported}"
            ) from exc

        if len(spatial_spec.data) != 1:
            rep_names = ", ".join(sorted(rep.value for rep in spatial_spec.data))
            raise ConfigurationError(
                f"multi-spatial input not supported in v1: {rep_names}"
            )
        return next(iter(spatial_spec.data.items()))

    def _station_code(self, station_id: StationId) -> str:
        try:
            return self._require_resolver()(station_id)
        except KeyError as exc:
            raise ConfigurationError(
                f"station_code_resolver could not resolve station_id {station_id!r}"
            ) from exc

    def _require_resolver(self) -> Callable[[StationId], str]:
        if self._station_code_resolver is None:
            raise ConfigurationError(
                "station_code_resolver required for GROUP input conversion / train "
                "/ predict"
            )
        return self._station_code_resolver

    def _record_conflict_checked(
        self,
        *,
        values: dict[str, T],
        name: str,
        value: T,
        label: str,
    ) -> None:
        existing = values.get(name)
        if existing is not None and existing != value:
            raise ConfigurationError(
                f"conflicting ForecastInterface {label} for variable {name!r}: "
                f"{existing!r} != {value!r}"
            )
        values[name] = value
