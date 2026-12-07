"""Plan 159 T1 — the aquacast shim: zero-argument construction + the SAP3 boundary.
Plan 181 completes the boundary: proxying the five FI methods (T1), rewriting the
declaration to canonical names/units (T2), and translating the data both directions
(T3).

Two things force this class to exist, both verified against the real package:

1. **Construction.** `discover_models` builds every entry point with NO arguments
   (`services/model_registry.py`), while `AquacastModel.__init__` requires a
   `template` (`aquacast/operational/model.py`). SAP3 therefore cannot instantiate
   it, and something must bind the config at import time. That is what a
   zero-argument subclass per trained config is for.
2. **Discovery.** `discover_models()` sees only INSTALLED entry points, and aquacast
   declares none at all.

Two further boundaries are handled here by CHOICE, not necessity (Plan 159 D17 holds
the reasoning): SAP3 does have `area`, so the unit conversion could live in the FI
adapter. Keeping it here keeps `adapters/forecast_interface.py` — the single
SAP3<->FI boundary — free of per-model special cases.

Horizon semantics come from the installed model's FI declaration, including
`AT_MOST` where supported. Preserve its trained maximum and minimum; never
shorten the declaration to hide missing forcing. See
`docs/fi-issues/002-future-steps-at-most-semantics.md` for the original issue.

**Plan 181 design note — why the shim converts numerically, not just relabels.**
Aquacast's OWN `InMemoryDataSource` (`aquacast/operational/datasource.py`) already
converts a declared FI unit into whatever it internally expects, area included. So in
production, relabeling alone (handing aquacast the SAP3-canonical unit + untouched
values) would ALSO end up numerically correct once the real inner model runs. But this
shim's own tests exercise it against a FAKE inner (Plan 159 established that pattern to
keep the FI-surface tests fast and real-package-grounded without needing a trained
artifact), so nothing downstream of `self._inner.predict(...)` ever runs to do that
conversion. The shim therefore owns the numeric translation itself, using `_units.py`,
and hands the inner model values already in ITS OWN declared units — which also means a
real `AquacastModel` receives an identity conversion at its own boundary (no double
scaling).
"""

from __future__ import annotations

import dataclasses
import hashlib
import importlib
from datetime import timedelta
from importlib import resources
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any, ClassVar, Final, TypeVar

import polars as pl
import structlog
from forecast_interface import (
    AggregationMethod,
    DeterministicData,
    DynamicInputs,
    DynamicInputSpec,
    EpistemicUncertaintyData,
    FailureCause,
    ForecastFlag,
    InputRequirement,
    InputSeries,
    ModelFailure,
    ModelInputs,
    ModelOutput,
    ModelSuccess,
    QuantileData,
    SpatialInputs,
    SpatialInputSpec,
    StationInputs,
    TrajectoryData,
    Unit,
    VariableOutput,
    VariableStatus,
)

from sapphire_flow.exceptions import ConfigurationError, ModelOutputError
from sapphire_flow.models.aquacast._units import (
    AreaConversionError,
    m3_per_s_to_mm_per_day,
    mm_per_day_to_m3_per_s,
)
from sapphire_flow.types.enums import AlertEligibility, ModelTier, StaticNaming

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from pathlib import Path
    from random import Random

    from forecast_interface import (
        FutureKnownVariable,
        ModelResult,
        PastKnownVariable,
        TrainedArtifact,
    )

    from sapphire_flow.config.aquacast import AquacastModelConfig

log = structlog.get_logger(__name__)

_CONFIG_PACKAGE: Final[str] = "sapphire_flow.models.aquacast.configs"

# aquacast declares `mean_temperature`; SAP3's canonical dynamic vocabulary is
# {"precipitation", "temperature"} (`config/deployment.py`). One entry, not a general
# mechanism: a second divergence should be a second explicit line, not a pattern.
AQUACAST_TO_CANONICAL_NAME: Final[dict[str, str]] = {"mean_temperature": "temperature"}
CANONICAL_TO_AQUACAST_NAME: Final[dict[str, str]] = {
    canonical: aquacast for aquacast, canonical in AQUACAST_TO_CANONICAL_NAME.items()
}

# The two names Plan 181 gives a special-cased unit translation. Same "one entry, not
# a general mechanism" style as the name map above.
_DISCHARGE: Final[str] = "discharge"
_PRECIPITATION: Final[str] = "precipitation"
_DAILY_STEP: Final[timedelta] = timedelta(days=1)


def _config_path(filename: str) -> Path:
    """The vendored trained config, shipped as package data (Plan 152 D1).

    Read at IMPORT time because the adapter computes `data_requirements` during
    construction and `discover_models` constructs with no arguments — there is no
    later hook to supply it.
    """
    return resources.files(_CONFIG_PACKAGE).joinpath(filename)  # type: ignore[return-value]


# ---------------------------------------------------------------------------------
# T2 — declaration rewrite: aquacast's own InputRequirement -> SAP3-canonical.
# ---------------------------------------------------------------------------------


def _translate_target_unit(name: str, unit: Unit) -> Unit:
    if name == _DISCHARGE and unit is Unit.MM_PER_DAY:
        return Unit.M3_PER_S
    return unit


def _translate_declared_unit(name: str, unit: Unit, *, time_step: timedelta) -> Unit:
    """aquacast's declared (name, unit) -> the SAP3-canonical unit for it.

    Plan 181 D1: the discharge conversion is a genuine physical conversion (a rate,
    valid at any step); the precipitation relabel is numerically identical to the
    aquacast unit ONLY at a daily step, so a non-daily branch must raise rather than
    silently be wrong by up to 8x.

    ⚠️ This is the UNIT half of `_translate_declared_variable`, which is what
    declared variables go through — it translates unit and aggregation together so
    the two cannot drift. Targets do not come through here at all; they have their
    own `_translate_target_unit`, and `TargetSpec` carries no aggregation to get
    out of step with. *(Independent review 2026-09-22 corrected an earlier note
    that named this function as "kept for the target path".)*
    """
    if name == _DISCHARGE and unit is Unit.MM_PER_DAY:
        return Unit.M3_PER_S
    if name == _PRECIPITATION and unit is Unit.MM_PER_DAY:
        if time_step != _DAILY_STEP:
            raise ConfigurationError(
                f"cannot relabel {_PRECIPITATION!r} {unit.value!r} as "
                f"{Unit.MM.value!r} at time_step {time_step}: mm/day over a "
                "non-daily step is not mm (Plan 181 D1)"
            )
        return Unit.MM
    return unit


def _translate_declared_aggregation(
    name: str,
    unit: Unit,
    aggregation: AggregationMethod | None,
    *,
    translated_unit: Unit,
) -> AggregationMethod | None:
    """The aggregation that belongs with `translated_unit`.

    🔴 Plan 262 T3b (2026-09-21). aquacast declares `discharge` in **mm/day** with
    ``SUM``. Inside aquacast that is inert: it is a daily model, so "sum" over the one
    value it has per day is the value. SAP3 is where it stops being inert — this shim
    relabels the unit to **m³/s** and SAP3 then resamples LIVE SUB-DAILY observations
    into the daily step using this declaration.

    Summing sub-daily discharge is wrong under EITHER unit, because the observations
    are instantaneous *rates*, not per-interval accumulations. *(Independent review
    2026-09-21 corrected an earlier comment here that called mm/day "a depth" and
    claimed ``SUM`` was therefore right for it; mm/day is a depth RATE, and summing
    142 samples of it overstates by the same 142x.)* Measured on the mini: station
    2091 on 2026-09-19 had 142 ten-minute readings, a daily mean of 356.37 m³/s and a
    daily SUM of 50,604.8 — and it was the sum that reached the model. The multiplier
    is the reading count, so it is not even a constant error.

    `precipitation` is deliberately NOT included, and the reason is about the DATA,
    not the unit: precipitation observations ARE per-interval accumulations, so
    summing them into a daily total is right. That is also why the canonical unit for
    it is `mm` rather than a rate. Same "one entry, not a general mechanism" rule as
    the name and unit maps above.

    Only ``SUM`` is corrected. ``MAX`` survives basin-area conversion untouched —
    positive linear scaling maps a maximum to a maximum — so a model legally
    declaring peak-flow semantics must keep them. *(Independent review 2026-09-21,
    medium: an earlier version mapped EVERY non-None aggregation to ``MEAN`` and so
    silently destroyed ``MAX``.)*

    ``None`` is preserved. It means the model declared nothing, and SAP3's name-keyed
    v0 fallback (`services/training_data.py`) then applies — inventing a declaration
    here would override that table instead of deferring to it.
    """
    if aggregation is not AggregationMethod.SUM:
        return aggregation
    if (
        name == _DISCHARGE
        and unit is Unit.MM_PER_DAY
        and translated_unit is Unit.M3_PER_S
    ):
        return AggregationMethod.MEAN
    return aggregation


_DeclaredVariable = TypeVar(
    "_DeclaredVariable", "PastKnownVariable", "FutureKnownVariable"
)


def _translate_declared_group(
    group: dict[str, dict[str, _DeclaredVariable]],
    *,
    time_step: timedelta,
) -> dict[str, dict[str, _DeclaredVariable]]:
    return {
        product: {
            AQUACAST_TO_CANONICAL_NAME.get(name, name): _translate_declared_variable(
                name, variable, time_step=time_step
            )
            for name, variable in variables.items()
        }
        for product, variables in group.items()
    }


def _translate_declared_variable(
    name: str, variable: _DeclaredVariable, *, time_step: timedelta
) -> _DeclaredVariable:
    """Translate ONE declared variable's unit and aggregation in a single
    `model_copy`, so the two cannot drift apart.

    🔴 They did drift: the previous version updated only ``unit``, so `discharge`
    was re-declared as m³/s while still carrying the ``SUM`` it had inherited from
    aquacast (Plan 262 T3b). ⚠️ That ``SUM`` was never right *for the unit* — a
    discharge sample is a rate under mm/day just as much as under m³/s. It was
    simply **harmless inside aquacast**, a daily model where summing one value per
    day returns that value, and consequential here, because SAP3 hands this
    declaration to a sub-daily resample. Doing both in one copy is the point: a
    future unit translation gets the aggregation question put in front of it.
    """
    translated_unit = _translate_declared_unit(name, variable.unit, time_step=time_step)
    return variable.model_copy(
        update={
            "unit": translated_unit,
            "aggregation": _translate_declared_aggregation(
                name,
                variable.unit,
                variable.aggregation,
                translated_unit=translated_unit,
            ),
        }
    )


def _canonical_requirement(req: InputRequirement) -> InputRequirement:
    """aquacast's own `input_requirement` -> the SAP3-canonical declaration this shim
    exposes. Preserves the nesting (`dynamic[step].data[spatial].{past,future}_known
    [SOURCE][name]`, source key "aquacast") and every other field — **with one
    deliberate exception: `discharge`'s ``aggregation``**, which
    `_translate_declared_aggregation` corrects from ``SUM`` to ``MEAN`` alongside
    the unit (Plan 262 T3b). Targets carry no aggregation, so only the declared
    variables are affected."""
    return InputRequirement(
        targets={
            AQUACAST_TO_CANONICAL_NAME.get(name, name): spec.model_copy(
                update={"unit": _translate_target_unit(name, spec.unit)}
            )
            for name, spec in req.targets.items()
        },
        dynamic={
            time_step: SpatialInputSpec(
                anchor=spatial_spec.anchor,
                data={
                    rep: DynamicInputSpec(
                        past_known=_translate_declared_group(
                            spec.past_known, time_step=time_step
                        ),
                        future_known=_translate_declared_group(
                            spec.future_known, time_step=time_step
                        ),
                    )
                    for rep, spec in spatial_spec.data.items()
                },
            )
            for time_step, spatial_spec in req.dynamic.items()
        },
        static=set(req.static),
    )


# ---------------------------------------------------------------------------------
# T3 — data translation, inbound (canonical -> aquacast-native).
# ---------------------------------------------------------------------------------


def _scale_columns(
    frame: pl.DataFrame, *, columns: Sequence[str], factor: float
) -> pl.DataFrame:
    if not columns:
        return frame
    return frame.with_columns((pl.col(c) * factor).alias(c) for c in columns)


def _discharge_scale(*, area_km2: object, station: str, to_aquacast: bool) -> float:
    """Multiplicative factor for ONE discharge value, in the requested direction.

    Delegates entirely to `_units.py`'s validated, tested conversion — computed
    against 1.0 so the returned number IS the scale factor. `area_km2` is `object`
    because it comes straight off `StationInputs.static` (`int | float | str`); the
    narrowing to a real `float` (or the D3 "raise, naming the station" failure) is
    `_units.py`'s job, not this call site's.
    """
    if to_aquacast:
        return m3_per_s_to_mm_per_day(1.0, area_km2=area_km2, station=station)  # type: ignore[arg-type]
    return mm_per_day_to_m3_per_s(1.0, area_km2=area_km2, station=station)  # type: ignore[arg-type]


def _aquacast_value_and_unit(
    name: str,
    unit: Unit,
    data: pl.DataFrame,
    *,
    value_columns: Sequence[str],
    area_km2: object,
    station: str,
    time_step: timedelta,
) -> tuple[Unit, pl.DataFrame]:
    """canonical -> aquacast, for ONE declared (name, unit, data) triple.

    Mirrors `_translate_declared_unit`'s D1 daily-step guard: the precipitation
    `mm` -> `mm/day` relabel is numerically identical to the aquacast unit ONLY at a
    daily step, so this data path must refuse a non-daily step exactly like the
    declaration path does, rather than silently mislabeling by up to 8x.
    """
    if name == _DISCHARGE and unit is Unit.M3_PER_S:
        factor = _discharge_scale(area_km2=area_km2, station=station, to_aquacast=True)
        return Unit.MM_PER_DAY, _scale_columns(
            data, columns=value_columns, factor=factor
        )
    if name == _PRECIPITATION and unit is Unit.MM:
        if time_step != _DAILY_STEP:
            raise ConfigurationError(
                f"cannot relabel {_PRECIPITATION!r} {unit.value!r} as "
                f"{Unit.MM_PER_DAY.value!r} at time_step {time_step}: mm over a "
                "non-daily step is not mm/day (Plan 181 D1)"
            )
        return Unit.MM_PER_DAY, data
    return unit, data


def _series_inbound(
    name: str,
    series: InputSeries,
    *,
    area_km2: object,
    station: str,
    time_step: timedelta,
) -> tuple[str, InputSeries]:
    aquacast_name = CANONICAL_TO_AQUACAST_NAME.get(name, name)
    value_columns = [
        c for c in series.data.columns if c not in {"datetime", "available_at_us"}
    ]
    unit, data = _aquacast_value_and_unit(
        name,
        series.unit,
        series.data,
        value_columns=value_columns,
        area_km2=area_km2,
        station=station,
        time_step=time_step,
    )
    if len(value_columns) == 1 and value_columns[0] != aquacast_name:
        data = data.rename({value_columns[0]: aquacast_name})
    return aquacast_name, InputSeries(unit=unit, data=data)


def _translate_data_group(
    group: dict[str, dict[str, InputSeries]],
    *,
    area_km2: object,
    station: str,
    time_step: timedelta,
) -> dict[str, dict[str, InputSeries]]:
    return {
        product: dict(
            _series_inbound(
                name, series, area_km2=area_km2, station=station, time_step=time_step
            )
            for name, series in variables.items()
        )
        for product, variables in group.items()
    }


def _to_aquacast_station_inputs(
    station_key: str, station: StationInputs
) -> StationInputs:
    area_km2 = station.static.get("area")
    return StationInputs(
        static=station.static,
        dynamic={
            time_step: SpatialInputs(
                data={
                    rep: DynamicInputs(
                        past_known=_translate_data_group(
                            dyn.past_known,
                            area_km2=area_km2,
                            station=station_key,
                            time_step=time_step,
                        ),
                        future_known=_translate_data_group(
                            dyn.future_known,
                            area_km2=area_km2,
                            station=station_key,
                            time_step=time_step,
                        ),
                    )
                    for rep, dyn in spatial.data.items()
                }
            )
            for time_step, spatial in station.dynamic.items()
        },
    )


def _to_aquacast_inputs(inputs: ModelInputs) -> ModelInputs:
    return ModelInputs(
        grid=inputs.grid,
        stations={
            station_key: _to_aquacast_station_inputs(station_key, station)
            for station_key, station in inputs.stations.items()
        },
    )


def _inference_inputs(
    inputs: ModelInputs,
    *,
    model_name: str,
) -> tuple[ModelInputs | None, dict[str, AreaConversionError]]:
    stations: dict[str, StationInputs] = {}
    failures: dict[str, AreaConversionError] = {}
    for key, station in inputs.stations.items():
        try:
            stations[key] = _to_aquacast_station_inputs(key, station)
        except AreaConversionError as exc:
            failures[key] = exc
            log.warning(
                "aquacast.station_excluded",
                station_key=key,
                model_name=model_name,
                reason="invalid_catchment_area",
            )
    return (
        ModelInputs(stations=stations, grid=inputs.grid) if stations else None
    ), failures


# ---------------------------------------------------------------------------------
# T3 — data translation, outbound (aquacast-native -> canonical).
# ---------------------------------------------------------------------------------

_TEMPORAL_COLUMNS: Final[frozenset[str]] = frozenset({"issue_datetime", "datetime"})

_DataContainer = TypeVar(
    "_DataContainer",
    DeterministicData,
    QuantileData,
    TrajectoryData,
    EpistemicUncertaintyData,
)


def _scaled_data_container(
    container: _DataContainer | None, *, factor: float
) -> _DataContainer | None:
    if container is None:
        return None
    value_columns = [c for c in container.data.columns if c not in _TEMPORAL_COLUMNS]
    return container.model_copy(
        update={
            "data": _scale_columns(container.data, columns=value_columns, factor=factor)
        }
    )


def _area_for_output_station(inputs: ModelInputs, station_key: str) -> object:
    try:
        station = inputs.stations[station_key]
    except KeyError as exc:
        raise ConfigurationError(
            f"aquacast returned station {station_key!r}, which was not present in "
            "the inputs it was given"
        ) from exc
    return station.static.get("area")


def _variable_output_outbound(
    name: str, var: VariableOutput, *, area_km2: object, station: str
) -> VariableOutput:
    if name != _DISCHARGE or var.metadata.unit is not Unit.MM_PER_DAY:
        return var
    metadata = var.metadata.model_copy(update={"unit": Unit.M3_PER_S})
    if var.status is VariableStatus.FAILURE and not any(
        (var.deterministic, var.quantiles, var.trajectories, var.epistemic_uncertainty)
    ):
        return var.model_copy(update={"metadata": metadata})
    try:
        factor = _discharge_scale(area_km2=area_km2, station=station, to_aquacast=False)
    except AreaConversionError:
        return _area_variable_failure(var, name=name)
    return var.model_copy(
        update={
            "metadata": metadata,
            "deterministic": _scaled_data_container(var.deterministic, factor=factor),
            "quantiles": _scaled_data_container(var.quantiles, factor=factor),
            "trajectories": _scaled_data_container(var.trajectories, factor=factor),
            "epistemic_uncertainty": _scaled_data_container(
                var.epistemic_uncertainty, factor=factor
            ),
        }
    )


def _to_canonical_output(output: ModelOutput, *, inputs: ModelInputs) -> ModelOutput:
    return ModelOutput(
        model_name=output.model_name,
        issue_datetime=output.issue_datetime,
        variables={
            station_key: {
                name: _variable_output_outbound(
                    name,
                    var,
                    area_km2=_area_for_output_station(inputs, station_key),
                    station=station_key,
                )
                for name, var in station_vars.items()
            }
            for station_key, station_vars in output.variables.items()
        },
    )


def _area_variable_failure(var: VariableOutput, *, name: str) -> VariableOutput:
    return VariableOutput(
        metadata=var.metadata.model_copy(
            update={"unit": _translate_target_unit(name, var.metadata.unit)}
        ),
        status=VariableStatus.FAILURE,
        flags=var.flags | {ForecastFlag.DATA_AVAILABILITY},
    )


def _to_canonical_result(
    result: ModelResult,
    *,
    inputs: ModelInputs,
    failed_stations: Sequence[str] = (),
    targets: Mapping[str, Unit] | None = None,
) -> ModelResult:
    if isinstance(result, ModelFailure):
        return result
    output = _to_canonical_output(result.output, inputs=inputs)
    if failed_stations:
        # Failed entries have no data. Use the model's actual returned target
        # cadence/horizon, not a guessed horizon from its input declaration.
        if not targets:
            raise ModelOutputError("aquacast failure entries require declared targets")
        templates: dict[str, VariableOutput] = {}
        for name, unit in targets.items():
            candidates = [
                station_vars[name]
                for station_vars in output.variables.values()
                if name in station_vars
            ]
            if not candidates:
                raise ModelOutputError(
                    f"aquacast output omitted declared target {name!r}"
                )
            # Existing no-data failures may carry nominal timing rather than the
            # served timing. Keep them unchanged; prefer members with real output.
            candidates = [
                var for var in candidates if var.status is not VariableStatus.FAILURE
            ] or candidates
            metadata = candidates[0].metadata
            if metadata.unit is not unit:
                raise ModelOutputError(
                    f"aquacast output unit differs for target {name!r}"
                )
            if any(var.metadata != metadata for var in candidates[1:]):
                raise ModelOutputError(
                    "unsupported aquacast shim output: ambiguous failure metadata "
                    f"for target {name!r}"
                )
            templates[name] = candidates[0]
        for station in failed_stations:
            output.variables[station] = {
                name: VariableOutput(
                    metadata=templates[name].metadata.model_copy(),
                    status=VariableStatus.FAILURE,
                    flags=frozenset({ForecastFlag.DATA_AVAILABILITY}),
                )
                for name in targets
            }
    return ModelSuccess(output=output)


def _area_failure(
    exc: AreaConversionError, *, model_name: str, issue_datetime: datetime
) -> ModelFailure:
    """Report total inbound failure after no station could be translated."""
    return ModelFailure(
        model_name=model_name,
        issue_datetime=issue_datetime,
        cause=FailureCause.INPUT_DATA,
        message=str(exc),
    )


class AquacastShim:
    """Base for one trained aquacast config.

    Subclasses set `CONFIG_FILENAME` and the classification attributes
    `discover_models` requires. Instantiating this base directly is a programming
    error — it has no config to bind.
    """

    CONFIG_FILENAME: ClassVar[str]
    REQUIRED_TRAJECTORY_HEAD: ClassVar[str | None] = None

    # `discover_models` requires both, via MODEL_TIERS/ALERT_ELIGIBILITIES or these
    # attributes. Declared per subclass so a new artifact must state its own.
    model_tier: ClassVar[ModelTier]
    alert_eligibility: ClassVar[AlertEligibility]

    # Plan 155 D16: aquacast's statics are Caravan-named, so this model opts into the
    # strict `caravan:`-namespaced, no-bare-fallback resolution. Plan 155 records the
    # shim as the natural owner of this flag, since it already binds the config.
    static_naming: ClassVar[StaticNaming] = StaticNaming.CARAVAN

    # Fine-tuning strategies this deployment permits. Held here, NOT in the vendored
    # yaml: `config_hash` digests the yaml's bytes and a retrain refuses a donor whose
    # recorded hash differs, so editing the yaml would invalidate every imported donor.
    FINETUNE_STRATEGIES: ClassVar[frozenset[str]] = frozenset()

    # Training data loaders run in-process. The vendored configs ask for 4 worker
    # processes, but aquacast builds its collate function as a local closure, which
    # cannot be pickled for the `forkserver` start method that Python 3.14 uses by
    # default on Linux, so any retrain or train raised `PicklingError`. Held here, not
    # in the vendored yaml, for the same reason as `FINETUNE_STRATEGIES`: the yaml's
    # bytes are `config_hash`. Remove once aquacast makes its collate picklable.
    DATA_NUM_WORKERS: ClassVar[int | None] = 0

    def __init__(
        self,
        *,
        deployment: AquacastModelConfig | None = None,
        minimum_ensemble_size: int | None = None,
    ) -> None:
        cls = type(self)
        filename = getattr(cls, "CONFIG_FILENAME", None)
        if not filename:
            raise TypeError(
                f"{cls.__name__} must set CONFIG_FILENAME — AquacastShim binds a "
                "trained config at import time and cannot be constructed without one"
            )
        trajectory_head = cls.REQUIRED_TRAJECTORY_HEAD
        if trajectory_head is not None and (
            deployment is None or minimum_ensemble_size is None
        ):
            raise ConfigurationError(
                f"{cls.__name__} requires a deployment YAML and ensemble minimum"
            )
        # A stable name for `ModelFailure.model_name`, captured up front: an
        # anticipated `predict`/`hindcast` input failure (Plan 181 fixer, FI
        # adherence) must be able to name itself even though the failure can happen
        # BEFORE `self._inner` is ever reached.
        self._model_name: str = filename.removesuffix(".yaml")
        # Imported lazily so `sapphire_flow` stays importable WITHOUT the `aquacast`
        # extra. discover_models tolerates an entry point that fails to construct, but
        # an import-time failure here would break unrelated model discovery.
        # `aquacast` is an OPTIONAL extra, absent from the base install that CI
        # type-checks. Imported through `importlib` rather than a `from` statement so
        # the optionality is explicit and no unresolved-import diagnostics have to be
        # silenced: the module genuinely is not present in every environment.
        config_mod: Any = importlib.import_module("aquacast.operational.config")
        model_mod: Any = importlib.import_module("aquacast.operational.model")

        path = _config_path(filename) if deployment is None else deployment.config_path
        if not path.is_file():
            raise ConfigurationError(
                "AquaCast configuration must be a readable regular file"
            )
        source = path.read_bytes()
        self._config_hash = hashlib.sha256(source).hexdigest()
        self._config_path = (
            str(path)
            if deployment is None
            else f"model-configs/{self._config_hash}.yaml"
        )
        if deployment is not None and self._config_hash != deployment.config_sha256:
            raise ConfigurationError(
                f"AquaCast model {self._model_name} configuration SHA-256 mismatch"
            )
        # AquaCast's parser takes a filename. Use a private snapshot of the
        # bytes we verified, even if an operator replaces the mount afterward.
        with NamedTemporaryFile(suffix=".yaml") as snapshot:
            snapshot.write(source)
            snapshot.flush()
            template: Any = config_mod.ModelTemplate.from_yaml(snapshot.name)
        if cls.FINETUNE_STRATEGIES:
            template = dataclasses.replace(
                template, finetune_strategies=cls.FINETUNE_STRATEGIES
            )
        if cls.DATA_NUM_WORKERS is not None:
            data = dataclasses.replace(
                template.config.data, num_workers=cls.DATA_NUM_WORKERS
            )
            template = dataclasses.replace(
                template, config=dataclasses.replace(template.config, data=data)
            )
        self.deployment_runtime: dict[str, str | int] | None = None
        if deployment is None:
            self._inner: Any = model_mod.AquacastModel(template)
        else:
            runtime = deployment.runtime
            inference = template.config.inference
            inference = dataclasses.replace(
                inference,
                batch_size=runtime.batch_size
                if runtime.batch_size is not None
                else inference.batch_size,
                num_workers=runtime.num_workers
                if runtime.num_workers is not None
                else inference.num_workers,
            )
            template = dataclasses.replace(
                template,
                config=dataclasses.replace(template.config, inference=inference),
            )
            if trajectory_head is not None and minimum_ensemble_size is not None:
                if (
                    template.config.model.head.type != trajectory_head
                    or inference.strategy.kind not in ("auto", trajectory_head)
                    or inference.n_aleatoric < 1
                ):
                    raise ConfigurationError(
                        f"AquaCast model {self._model_name} requires a "
                        f"{trajectory_head} head with its "
                        "probabilistic inference strategy"
                    )
                # ForecastInterface requires at least eight native trajectories.
                required = max(8, minimum_ensemble_size)
                if inference.n_trajectories < required:
                    raise ConfigurationError(
                        f"AquaCast model {self._model_name} retains "
                        f"{inference.n_trajectories} trajectories; "
                        f"at least {required} are required"
                    )
            template.validate()
            torch: Any = importlib.import_module("torch")
            if runtime.device is None:
                trainer = importlib.import_module("aquacast.training.trainer")
                device = trainer.default_device()
            else:
                device = torch.device(runtime.device)
            if device.type == "cuda":
                if not torch.cuda.is_available() or (
                    device.index is not None
                    and device.index >= torch.cuda.device_count()
                ):
                    raise ConfigurationError(
                        "Configured AquaCast CUDA device is unavailable"
                    )
                if device.index is None:
                    device = torch.device("cuda", torch.cuda.current_device())
            if device.type == "mps" and not torch.backends.mps.is_available():
                raise ConfigurationError(
                    "Configured AquaCast MPS device is unavailable"
                )
            self.deployment_runtime = {
                "device": str(device),
                "batch_size": inference.batch_size,
                "num_workers": inference.num_workers,
            }
            self._inner = model_mod.AquacastModel(template, device=device)

    @property
    def artifact_scope(self) -> object:
        return self._inner.artifact_scope

    @property
    def config_hash(self) -> str:
        return self._config_hash

    @property
    def serving_config_sha256(self) -> str:
        return self._config_hash

    @property
    def config_path(self) -> str:
        return self._config_path

    @property
    def input_requirement(self) -> InputRequirement:
        return _canonical_requirement(self._inner.input_requirement)

    def train(
        self, inputs: ModelInputs, *, config: Mapping[str, Any], rng: Random
    ) -> TrainedArtifact:
        if "finetune" in config:
            raise ConfigurationError(
                "a `finetune` block asks for a warm-start retrain, but this run "
                "names no base_artifact_id, so it would train from scratch and "
                "promote the result; name the donor artifact or remove the "
                "`finetune` block"
            )
        return self._inner.train(_to_aquacast_inputs(inputs), config=config, rng=rng)

    @property
    def supports_warm_start(self) -> bool:
        """Plan 399 T1 — whether the WRAPPED model implements `retrain`.

        Read off `self._inner`, never off this shim: a shim that always defines
        `retrain` would make a structural `isinstance` check pass for a model
        that cannot retrain, and SAP3's refusal (D2) would never fire.
        """
        return callable(getattr(self._inner, "retrain", None))

    def retrain(
        self,
        base_artifact: TrainedArtifact,
        inputs: ModelInputs,
        *,
        config: Mapping[str, Any],
        rng: Random,
    ) -> TrainedArtifact:
        return self._inner.retrain(
            base_artifact, _to_aquacast_inputs(inputs), config=config, rng=rng
        )

    def predict(
        self,
        artifact: TrainedArtifact,
        *,
        inputs: ModelInputs,
        issue_datetime: datetime,
        rng: Random,
    ) -> ModelResult:
        aquacast_inputs, failures = _inference_inputs(
            inputs, model_name=self._model_name
        )
        if aquacast_inputs is None:
            return _area_failure(
                next(iter(failures.values())),
                model_name=self._model_name,
                issue_datetime=issue_datetime,
            )
        result = self._inner.predict(
            artifact, inputs=aquacast_inputs, issue_datetime=issue_datetime, rng=rng
        )
        return _to_canonical_result(
            result,
            inputs=aquacast_inputs,
            failed_stations=tuple(failures),
            targets={
                name: spec.unit for name, spec in self.input_requirement.targets.items()
            }
            if failures and isinstance(result, ModelSuccess)
            else None,
        )

    def serialize_artifact(self, artifact: TrainedArtifact) -> bytes:
        return self._inner.serialize_artifact(artifact)

    def deserialize_artifact(self, raw: bytes) -> TrainedArtifact:
        return self._inner.deserialize_artifact(raw)

    @property
    def supports_batch_hindcast(self) -> bool:
        from forecast_interface import BatchHindcastModel

        return isinstance(self._inner, BatchHindcastModel)

    def hindcast(
        self,
        artifact: TrainedArtifact,
        *,
        inputs: ModelInputs,
        issue_datetimes: Sequence[datetime],
        rng: Random,
    ) -> ModelResult:
        inner_hindcast = getattr(self._inner, "hindcast", None)
        if inner_hindcast is None:
            raise ConfigurationError(
                f"{type(self._inner).__name__} does not implement hindcast; "
                f"{type(self).__name__} cannot proxy it"
            )
        if not issue_datetimes:
            raise ValueError("hindcast requires at least one issue datetime")
        aquacast_inputs, failures = _inference_inputs(
            inputs, model_name=self._model_name
        )
        if aquacast_inputs is None:
            return _area_failure(
                next(iter(failures.values())),
                model_name=self._model_name,
                issue_datetime=issue_datetimes[0],
            )
        result = inner_hindcast(
            artifact, inputs=aquacast_inputs, issue_datetimes=issue_datetimes, rng=rng
        )
        return _to_canonical_result(
            result,
            inputs=aquacast_inputs,
            failed_stations=tuple(failures),
            targets={
                name: spec.unit for name, spec in self.input_requirement.targets.items()
            }
            if failures and isinstance(result, ModelSuccess)
            else None,
        )


class CmalPoolPT(AquacastShim):
    """`cmal_pool_PT` — the pooled CMAL artifact (12,952 basins).

    DAILY only, precipitation + temperature, 50 Caravan-named statics, quantile and
    deterministic heads, ArtifactScope.GROUP.
    """

    CONFIG_FILENAME = "cmal_pool_pt.yaml"
    model_tier = ModelTier.SKILL
    alert_eligibility = AlertEligibility.SKILL_FORECAST


class CmalSmall(AquacastShim):
    """`cmal_small` — the small CMAL artifact (15,489 training basins), Plan 262.

    DAILY only, precipitation + temperature, 78 Caravan-named statics,
    ArtifactScope.GROUP. Its **30-day lookback** is the entire reason this artifact is
    reachable on Swiss data and `cmal_pool_pt`'s 210 is not.

    `NO_EVENT_INFORMATION`, not `SKILL_FORECAST` (owner, 2026-09-09): ranked with the
    real forecasting models, but barred from raising alerts until it has been seen to
    work on Swiss rivers.
    """

    CONFIG_FILENAME = "cmal_small.yaml"
    FINETUNE_STRATEGIES = frozenset({"static_only", "last_layer", "lora"})
    model_tier = ModelTier.SKILL
    alert_eligibility = AlertEligibility.NO_EVENT_INFORMATION


class CmalNepalStaticEncoder(AquacastShim):
    """Supplied daily CMAL static encoder; requires both net radiation inputs."""

    CONFIG_FILENAME = "cmal_nepal_static_encoder.yaml"
    model_tier = ModelTier.SKILL
    alert_eligibility = AlertEligibility.NO_EVENT_INFORMATION


class CmalNepalStaticEncoder20261123(AquacastShim):
    """23 November artifact: daily START18UTC, explicit missing-Q tolerance."""

    CONFIG_FILENAME = "cmal_nepal_static_encoder_20261123.yaml"
    display_name_short = "CMAL SE"
    model_tier = ModelTier.SKILL
    alert_eligibility = AlertEligibility.NO_EVENT_INFORMATION


class EngressionNepal(AquacastShim):
    """Nepal static encoder with deployment-owned serving configuration."""

    CONFIG_FILENAME = "engression_nepal.yaml"
    REQUIRED_TRAJECTORY_HEAD = "engression"
    display_name_short = "Engression SE"
    model_tier = ModelTier.SKILL
    alert_eligibility = AlertEligibility.NO_EVENT_INFORMATION
