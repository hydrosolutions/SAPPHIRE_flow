from __future__ import annotations

import importlib.metadata
import os
from typing import TYPE_CHECKING, Final, cast

import structlog

from sapphire_flow.exceptions import (
    ConfigurationError,
    UnsupportedModelRequirementError,
)
from sapphire_flow.services.caravan_statics import declared_static_naming
from sapphire_flow.types.enums import AlertEligibility, ModelTier
from sapphire_flow.types.ids import ALERT_ELIGIBILITIES, MODEL_TIERS
from sapphire_flow.types.model import (
    ModelRecord,
    ModelRegistryEntry,
    validate_model_display_name_short,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from sapphire_flow.config.deployment import DeploymentConfig
    from sapphire_flow.protocols.forecast_model import ForecastModel
    from sapphire_flow.protocols.stores import ModelStore, StationStore
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import ModelId, StationId

log = structlog.get_logger()

_ENTRY_POINT_GROUP = "sapphire_flow.models"
_AQUACAST_MODULE = "sapphire_flow.models.aquacast"


def installed_aquacast_model_ids() -> frozenset[ModelId]:
    from sapphire_flow.types.ids import ModelId as _ModelId

    return frozenset(
        _ModelId(ep.name)
        for ep in importlib.metadata.entry_points(group=_ENTRY_POINT_GROUP)
        if ep.module == _AQUACAST_MODULE
    )


def build_station_code_resolver(
    station_store: StationStore,
) -> Callable[[StationId], str]:
    def resolve_station_code(station_id: StationId) -> str:
        station = station_store.fetch_station(station_id)  # type: ignore[union-attr]
        if station is None:
            raise ConfigurationError(
                f"station_store could not resolve station_id {station_id!r}"
            )

        station_code = station.code.strip()
        if not station_code:
            raise ConfigurationError(
                f"station_store resolved station_id {station_id!r} without a code"
            )
        return station_code

    return resolve_station_code


def with_group_station_code_resolvers(
    models: dict[ModelId, ForecastModel],
    station_store: StationStore,
) -> dict[ModelId, ForecastModel]:
    """Attach a station-code resolver to every FI model that lacks one.

    The guard tests RESOLVER ABSENCE, not adapter existence: discovery hands
    back already-wrapped adapters with no resolver, which is exactly the case
    this exists for. Non-FI models pass through untouched.
    Adapters are bound in place; do not reuse a bound adapter across station stores.
    """
    from sapphire_flow.adapters.forecast_interface import (
        ForecastInterfaceAdapter,
        adapt_if_fi,
    )

    resolver = build_station_code_resolver(station_store)

    def _with_resolver(model: ForecastModel) -> ForecastModel:
        if (
            isinstance(model, ForecastInterfaceAdapter)
            and model.station_code_resolver is not None
        ):
            return model
        adapted = adapt_if_fi(model, station_code_resolver=resolver)
        if adapted is not model:
            # A FRESH adapter — a RAW caller-supplied FI model. The adapter
            # forwards nothing, so the raw model's own classification
            # declarations would be lost here; discovery copies them at wrap
            # time and this route is the only other one that wraps.
            carry_model_classification(model, adapted)
        return cast("ForecastModel", adapted)

    return {model_id: _with_resolver(model) for model_id, model in models.items()}


def _derive_display_name(model_id: str) -> str:
    return " ".join(part.capitalize() for part in model_id.split("_"))


def _declared_model_tier(model_id: ModelId, model: object) -> ModelTier:
    configured = MODEL_TIERS.get(model_id)
    if configured is not None:
        return configured
    declared = getattr(model, "model_tier", None)
    if isinstance(declared, ModelTier):
        return declared
    raise ConfigurationError(
        f"model {model_id} must declare ModelTier via MODEL_TIERS or model_tier"
    )


def _declared_alert_eligibility(
    model_id: ModelId,
    model: object,
) -> AlertEligibility:
    configured = ALERT_ELIGIBILITIES.get(model_id)
    if configured is not None:
        return configured
    declared = getattr(model, "alert_eligibility", None)
    if isinstance(declared, AlertEligibility):
        return declared
    raise ConfigurationError(
        f"model {model_id} must declare AlertEligibility via "
        "ALERT_ELIGIBILITIES or alert_eligibility"
    )


def _assert_model_classification_declared(
    model_id: ModelId,
    raw_model: object,
    adapted_model: object,
) -> None:
    """Read classification declarations off the RAW model and copy them
    onto the ADAPTED model, once, at discovery time.

    Plan 155 D16 fixer round (blocker finding — Codex traced the path and
    found "raw model = caravan, adapted model = native"): a real FI model
    is wrapped by `ForecastInterfaceAdapter`
    (`adapters/forecast_interface.py`) before anything downstream ever
    sees it, and that adapter forwards NOTHING by default (see its
    `config_hash` property's own docstring — "this class has no
    `__getattr__` passthrough"). `model_tier`/`alert_eligibility` already
    survive this by being copied here, onto the adapted instance, exactly
    once; `static_naming` (`types/enums.py::StaticNaming`,
    `services/caravan_statics.py::declared_static_naming`) gets the
    identical treatment so every one of the five Plan 155 call sites that
    branch on `declared_static_naming(model)` sees the RAW model's own
    declaration, not the adapter's un-forwarded default.
    """
    tier = _declared_model_tier(model_id, raw_model)
    eligibility = _declared_alert_eligibility(model_id, raw_model)
    static_naming = declared_static_naming(raw_model)
    adapted_model.model_tier = tier  # type: ignore[attr-defined]
    adapted_model.alert_eligibility = eligibility  # type: ignore[attr-defined]
    adapted_model.static_naming = static_naming  # type: ignore[attr-defined]
    for attribute in ("display_name", "display_name_short"):
        declared = getattr(raw_model, attribute, _UNDECLARED)
        if declared is not _UNDECLARED:
            setattr(adapted_model, attribute, declared)


_UNDECLARED: Final[object] = object()


def carry_model_classification(raw_model: object, adapted_model: object) -> None:
    """Copy whatever the RAW model declares onto a freshly wrapped adapter.

    `ForecastInterfaceAdapter` forwards NOTHING (no `__getattr__`), so wrapping
    a raw FI model drops its own `model_tier`/`alert_eligibility`/
    `static_naming`. Discovery avoids that with
    `_assert_model_classification_declared`, which also consults the config
    tables and RAISES when nothing declares a value. A caller-supplied raw
    model reaching the forecast cycle must not acquire that failure merely
    because the cycle now wraps it to attach a resolver (Plan 312), so this
    copies what the raw model declares and stays silent about what it does not.

    The gate is a SENTINEL, not `is not None`, for the reason
    `services/caravan_statics.py::declared_static_naming` uses one: an ABSENT
    `static_naming` legitimately defaults to `NATIVE`, while one declared AS
    `None` is malformed and must raise. Skipping `None` here would leave the
    adapter with no attribute at all, turning the loud case back into the
    silent one — the exact hole the Plan 155 D16 fixer round closed. A present
    declaration is copied verbatim, malformed or not, so the wrap changes
    nothing a downstream validator can observe.
    """
    for attribute in (
        "model_tier",
        "alert_eligibility",
        "static_naming",
        "display_name",
        "display_name_short",
    ):
        declared = getattr(raw_model, attribute, _UNDECLARED)
        if declared is not _UNDECLARED:
            setattr(adapted_model, attribute, declared)


def discover_models(
    *,
    include_evaluation_models: bool = False,
    config: DeploymentConfig | None = None,
    config_path: str | Path | None = None,
) -> dict[ModelId, ForecastModel]:
    # adapt_if_fi wraps a `forecastinterface` model into the SAP3
    # StationForecastModel boundary; native SAP3 models pass through unchanged
    # (idempotent). Wrapping HERE means every discovery caller — train-models,
    # onboard-model, the forecast cycle — gets a SAP3-compatible model with
    # `data_requirements`, not a raw FI object exposing only `input_requirement`.
    from sapphire_flow.adapters.forecast_interface import adapt_if_fi
    from sapphire_flow.config.aquacast import load_aquacast_discovery_config
    from sapphire_flow.types.ids import (
        NEPAL_ENGRESSION_MODEL_ID,
        PERSISTENCE_DAILY_GRID_MODEL_ID,
    )
    from sapphire_flow.types.ids import ModelId as _ModelId

    if config is not None:
        configured = config.aquacast_models
        minimum_ensemble_size = config.min_operational_ensemble_size
    elif path := config_path or os.environ.get("SAPPHIRE_CONFIG"):
        configured, minimum_ensemble_size = load_aquacast_discovery_config(path)
    else:
        configured = None
        minimum_ensemble_size = None
    eps = importlib.metadata.entry_points(group=_ENTRY_POINT_GROUP)
    if configured is not None:
        supported = {_ModelId(ep.name) for ep in eps if ep.module == _AQUACAST_MODULE}
        if unknown := configured.keys() - supported:
            raise ConfigurationError(
                f"Unknown AquaCast model IDs: {', '.join(sorted(unknown))}"
            )
    result: dict[ModelId, ForecastModel] = {}
    for ep in eps:
        model_id = _ModelId(ep.name)
        external = None
        if configured is not None and ep.module == _AQUACAST_MODULE:
            external = configured.get(model_id)
            if external is None:
                continue
        if model_id == NEPAL_ENGRESSION_MODEL_ID and external is None:
            continue
        if (
            model_id == PERSISTENCE_DAILY_GRID_MODEL_ID
            and not include_evaluation_models
        ):
            continue
        try:
            cls = ep.load()
            if model_id == NEPAL_ENGRESSION_MODEL_ID:
                raw_instance = cls(
                    deployment=external, minimum_ensemble_size=minimum_ensemble_size
                )
            else:
                raw_instance = cls() if external is None else cls(deployment=external)
            instance = adapt_if_fi(raw_instance)
            _assert_model_classification_declared(
                model_id,
                raw_instance,
                instance,
            )
            result[model_id] = instance
            log.info("model_discovered", model_id=ep.name)
        except UnsupportedModelRequirementError:
            if external is not None:
                raise ConfigurationError(
                    f"AquaCast model {model_id} declares unsupported input requirements"
                ) from None
            # Plan 156: one model's unsupported (multi-FUTURE-FORCED-
            # resolution) FI requirement must not darken the WHOLE registry —
            # unlike ConfigurationError below, this entry point is skipped
            # and discovery continues for the rest.
            log.exception("model_discovery_unsupported_requirement", model_id=ep.name)
        except ConfigurationError:
            log.exception("model_discovery_classification_failed", model_id=ep.name)
            raise
        except Exception:
            if external is not None:
                raise ConfigurationError(
                    f"AquaCast model {model_id} could not load its deployment "
                    "configuration or optional AquaCast dependency"
                ) from None
            log.exception("model_discovery_failed", model_id=ep.name)
    return result


def build_registry_entry(
    model_id: ModelId,
    model: ForecastModel,
    registered_at: UtcDatetime,
) -> ModelRegistryEntry:
    display_name: str = getattr(model, "display_name", None) or _derive_display_name(
        str(model_id)
    )
    description: str = getattr(model, "description", "") or ""
    short_name = getattr(model, "display_name_short", None)
    try:
        validate_model_display_name_short(short_name)
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from exc

    return ModelRegistryEntry(
        id=model_id,
        display_name=display_name,
        display_name_short=short_name,
        description=description,
        artifact_scope=model.artifact_scope,
        data_requirements=model.data_requirements,
        registered_at=registered_at,
    )


def register_models(
    models: dict[ModelId, ForecastModel],
    store: ModelStore,
    clock: Callable[[], UtcDatetime],
) -> list[ModelRegistryEntry]:
    now = clock()
    entries: list[ModelRegistryEntry] = []
    for model_id, model in models.items():
        entry = build_registry_entry(model_id, model, registered_at=now)
        record = ModelRecord(
            id=entry.id,
            display_name=entry.display_name,
            display_name_short=entry.display_name_short,
            artifact_scope=entry.artifact_scope,
            description=entry.description,
            created_at=now,
        )
        store.register_model(record)
        entries.append(entry)
        log.info("model_registered", model_id=str(model_id))
    return entries
