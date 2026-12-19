from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import re
import zlib
from dataclasses import fields, is_dataclass
from datetime import datetime, timedelta
from enum import Enum
from functools import lru_cache
from io import BytesIO
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

import polars as pl
import structlog
from pydantic import BaseModel

from sapphire_flow import __version__
from sapphire_flow.adapters.forecast_interface import ForecastInterfaceAdapter
from sapphire_flow.config.operational_weather import (
    MAX_SELECTED_WEATHER_EVIDENCE_BYTES,
    OperationalPastWeatherRoute,
)
from sapphire_flow.exceptions import ConfigurationError, WeatherEvidenceCaptureError
from sapphire_flow.services.ensemble_fanout import prediction_member_inputs
from sapphire_flow.store.weather_period_wire import period_use_wire
from sapphire_flow.types.forecast_evidence import (
    IMAGE_ARCHIVE_GAP,
    MODEL_CONFIG_ARCHIVE_GAP,
    EvidenceStatus,
    ForecastEvidence,
    StationSourceEvidence,
    incomplete_evidence,
)
from sapphire_flow.types.operational_weather import FutureWeatherUse, WeatherUse
from sapphire_flow.types.operational_weather_v2 import (
    ContributingWeatherUseV2,
    DerivedWeatherUseV2,
    FutureWeatherUseV2,
    WeatherUseV2,
)

if TYPE_CHECKING:
    from sapphire_flow.config.deployment import DeploymentConfig
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.domain import (
        ClimBaseline,
        ForecastQcRuleSet,
        StationForecastQcOverride,
        StationThreshold,
    )
    from sapphire_flow.types.forecast import OperationalForecast
    from sapphire_flow.types.ids import ModelId, StationId
    from sapphire_flow.types.model import GroupModelInputs, StationModelInputs

log = structlog.get_logger(__name__)

# Settings that are not forecast inputs (display-only, or operational concerns
# such as the nightly backup) stay out of the evidence snapshot so adding or
# changing them never changes a forecast's snapshot digest.
_NON_FORECAST_INPUT_CONFIG_FIELDS = {
    "delivered_data_provider",
    "backup",
    "shadow_model_ids",
    # Read-time level display only; never a forecast input.
    "level_forecast_mode",
    "level_extrapolation_above_m",
    "level_extrapolation_below_fraction",
}


@lru_cache(maxsize=1)
def _dependency_versions() -> dict[str, str]:
    return {
        distribution.metadata["Name"]: distribution.version
        for distribution in importlib.metadata.distributions()
        if distribution.metadata.get("Name")
    }


def _plain(value: Any) -> Any:
    if isinstance(value, (WeatherUseV2, DerivedWeatherUseV2)):
        return period_use_wire(value)
    if isinstance(value, pl.DataFrame):
        return {"polars_ipc_base64": _frame_bytes(value)}
    if isinstance(value, BaseModel):
        return _plain(value.model_dump(mode="python"))
    if is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _plain(getattr(value, field.name))
            for field in fields(value)
            if not (
                isinstance(value, StationSourceEvidence)
                and (
                    (field.name == "weather_use" and value.weather_use is None)
                    or (
                        field.name == "weather_gap_fills"
                        and not value.weather_gap_fills
                    )
                )
            )
        }
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, float) and not math.isfinite(value):
        return {"nonfinite": repr(value)}
    if isinstance(value, dict):
        entries = cast("dict[object, object]", value)
        return {str(_plain(key)): _plain(item) for key, item in entries.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        entries = cast(
            "list[object] | tuple[object, ...] | set[object] | frozenset[object]", value
        )
        items = [_plain(item) for item in entries]
        return sorted(items, key=repr) if isinstance(value, (set, frozenset)) else items
    return value


def serialize_thresholds(thresholds: tuple[StationThreshold, ...]) -> str:
    return json.dumps(_plain(thresholds), sort_keys=True, separators=(",", ":"))


def _frame_bytes(frame: pl.DataFrame) -> str:
    buffer = BytesIO()
    frame.write_ipc(buffer)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _frame_map(frames: dict[str, pl.DataFrame | None]) -> dict[str, str | None]:
    return {
        name: (_frame_bytes(frame) if frame is not None else None)
        for name, frame in frames.items()
    }


def _evidence(
    payload: dict[str, object],
    *,
    artifact_bytes: bytes | None,
    missing_reason: str | None = None,
    weather_evidence_version: Literal[1, 2] | None = None,
    max_snapshot_bytes: int | None = None,
    model: object = None,
    config_digests: tuple[str, ...] = (),
) -> ForecastEvidence:
    runtime = getattr(model, "deployment_runtime", None)
    if isinstance(runtime, dict):
        digest = getattr(model, "serving_config_sha256", None)
        if not isinstance(digest, str):
            raise ConfigurationError(
                "External model configuration digest is unavailable"
            )
        payload["model_runtime"] = runtime
        config_digests = (digest,)
    if max_snapshot_bytes is None:
        raw = json.dumps(
            _plain(payload), sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        compressed = zlib.compress(raw, level=6)
    else:
        encoder = json.JSONEncoder(
            sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=True
        )
        compressor = zlib.compressobj(level=6)
        chunks: list[bytes] = []
        pending = bytearray()
        size = 0
        for text in encoder.iterencode(_plain(payload)):
            size += len(text)
            if size > max_snapshot_bytes:
                raise ConfigurationError(
                    "selected weather evidence exceeds snapshot limit"
                )
            pending.extend(text.encode("ascii"))
            if len(pending) >= 64 * 1024:
                chunks.append(compressor.compress(pending))
                pending.clear()
        chunks.append(compressor.compress(pending))
        chunks.append(compressor.flush())
        compressed = b"".join(chunks)
    artifact_hash = (
        hashlib.sha256(artifact_bytes).hexdigest()
        if artifact_bytes is not None
        else None
    )
    manifest = {
        "schema_version": 1,
        "kind": payload["kind"],
        "model_id": payload.get("model_id"),
        "snapshot_sha256": hashlib.sha256(compressed).hexdigest(),
        "artifact_sha256": artifact_hash,
        "code_version": __version__,
        "runtime_image_digest": os.environ.get("SAPPHIRE_IMAGE_DIGEST"),
        "python_version": platform.python_version(),
        "dependency_versions": _dependency_versions(),
    }
    if weather_evidence_version is not None:
        manifest["weather_evidence_version"] = weather_evidence_version
        manifest["weather_station_ids"] = (
            [payload["station_id"]]
            if payload["kind"] in ("station", "combined")
            else sorted(cast("list[str]", payload["station_ids"]))
        )
    if config_digests:
        manifest["external_model_config_sha256"] = config_digests
    missing = [missing_reason] if missing_reason else []
    image_digest = manifest["runtime_image_digest"]
    if not image_digest:
        missing.append("runtime_image_digest_unavailable")
    elif not re.fullmatch(r"sha256:[0-9a-f]{64}", str(image_digest)):
        missing.append("runtime_image_digest_invalid")
    else:
        # A digest identifies an image; T2 must prove its bytes survive a restore.
        missing.append(IMAGE_ARCHIVE_GAP)
    if config_digests:
        missing.append(MODEL_CONFIG_ARCHIVE_GAP)
    combined_reason = ";".join(missing) if missing else None
    return ForecastEvidence(
        status=(
            EvidenceStatus.INCOMPLETE if combined_reason else EvidenceStatus.COMPLETE
        ),
        manifest_json=json.dumps(manifest, sort_keys=True, separators=(",", ":")),
        snapshot=compressed,
        snapshot_sha256=hashlib.sha256(compressed).hexdigest(),
        artifact=artifact_bytes,
        artifact_sha256=artifact_hash,
        reason=combined_reason,
        weather_evidence_version=weather_evidence_version,
    )


def _require_selected_source(
    source: StationSourceEvidence | None, station_id: StationId, issue_time: UtcDatetime
) -> None:
    if source is None or not isinstance(source.weather_use, (WeatherUse, WeatherUseV2)):
        raise WeatherEvidenceCaptureError(
            "selected forecast requires complete as-used weather evidence"
        )
    use = source.weather_use
    if use.station_id != station_id or use.issue_time != issue_time:
        raise WeatherEvidenceCaptureError("selected forecast weather identity mismatch")
    if source.historical_forcing or source.tail_weather:
        raise WeatherEvidenceCaptureError(
            "selected weather cannot claim historical or tail-fill lineage"
        )
    ids = tuple(row.id for row in source.future_weather)
    if isinstance(use.future, (FutureWeatherUse, FutureWeatherUseV2)):
        if ids != use.future.consumed_record_ids:
            raise WeatherEvidenceCaptureError(
                "selected future evidence does not match consumed archive records"
            )
    elif ids:
        raise WeatherEvidenceCaptureError(
            "unused future weather cannot carry archive records"
        )


def _weather_marker(sources: list[StationSourceEvidence | None]) -> Literal[1, 2]:
    uses = [source.weather_use for source in sources if source is not None]
    versions = {2 if isinstance(use, WeatherUseV2) else 1 for use in uses}
    if len(versions) != 1:
        raise WeatherEvidenceCaptureError("selected weather evidence versions differ")
    if versions == {2}:
        if len({use.grid for use in uses if isinstance(use, WeatherUseV2)}) != 1:
            raise WeatherEvidenceCaptureError("selected group weather grids differ")
        return 2
    return 1


def capture_station_evidence(
    *,
    inputs: StationModelInputs,
    model: object,
    model_id: ModelId,
    artifact_bytes: bytes,
    prior_state: bytes | None,
    rng_state: object,
    config: DeploymentConfig,
    qc_rules: ForecastQcRuleSet,
    qc_overrides: list[StationForecastQcOverride],
    baselines: list[ClimBaseline],
    water_level_datum_masl: float | None,
    fanout_features: frozenset[str] | None = None,
) -> ForecastEvidence:
    selected = (
        config.operational_weather.route is OperationalPastWeatherRoute.RECAP_COMBINED
    )
    if selected:
        _require_selected_source(
            inputs.source_evidence, inputs.station_id, inputs.issue_time
        )
    try:
        payload: dict[str, object] = {
            "schema_version": 1,
            "kind": "station",
            "station_id": str(inputs.station_id),
            "model_id": str(model_id),
            "model_class": (
                model.wrapped_model_class
                if isinstance(model, ForecastInterfaceAdapter)
                else f"{type(model).__module__}.{type(model).__qualname__}"
            ),
            "adapter_class": (
                f"{type(model).__module__}.{type(model).__qualname__}"
                if isinstance(model, ForecastInterfaceAdapter)
                else None
            ),
            "model_config_hash": getattr(model, "config_hash", None),
            "issue_time": inputs.issue_time,
            "time_step_seconds": inputs.time_step.total_seconds(),
            "forecast_horizon_steps": inputs.forecast_horizon_steps,
            "forcing_route": inputs.forcing_route.value,
            "frames": _frame_map(
                {
                    "past_targets": inputs.data.past_targets,
                    "past_dynamic": inputs.data.past_dynamic,
                    "future_dynamic": inputs.data.future_dynamic,
                    "static": inputs.data.static,
                }
            ),
            "fi_model_inputs": (
                model.evidence_inputs(inputs)
                if isinstance(model, ForecastInterfaceAdapter)
                and fanout_features is None
                else None
            ),
            "fanout_inputs": (
                [
                    {
                        "member_id": member,
                        "frames": _frame_map(
                            {
                                "past_targets": member_inputs.data.past_targets,
                                "past_dynamic": member_inputs.data.past_dynamic,
                                "future_dynamic": member_inputs.data.future_dynamic,
                                "static": member_inputs.data.static,
                            }
                        ),
                        "fi_model_inputs": (
                            model.evidence_inputs(member_inputs)
                            if isinstance(model, ForecastInterfaceAdapter)
                            else None
                        ),
                    }
                    for member, member_inputs in prediction_member_inputs(
                        inputs, future_features=fanout_features
                    )
                ]
                if fanout_features is not None
                else None
            ),
            "source_records": inputs.source_evidence,
            "prior_state": prior_state,
            "rng_state": rng_state,
            "data_requirements": getattr(model, "data_requirements", None),
            "config_sha256": hashlib.sha256(
                config.model_dump_json(
                    exclude=_NON_FORECAST_INPUT_CONFIG_FIELDS
                ).encode("utf-8")
            ).hexdigest(),
            "deployment_config": config.model_dump(
                mode="json", exclude=_NON_FORECAST_INPUT_CONFIG_FIELDS
            ),
            "forecast_qc_rules": qc_rules,
            "forecast_qc_overrides": qc_overrides,
            "forecast_qc_baselines": baselines,
            "water_level_datum_masl": water_level_datum_masl,
        }
        if inputs.time_grid is not None:
            payload["time_grid"] = inputs.time_grid
        return _evidence(
            payload,
            artifact_bytes=artifact_bytes,
            model=model,
            weather_evidence_version=_weather_marker([inputs.source_evidence])
            if selected
            else None,
            max_snapshot_bytes=config.operational_weather.max_evidence_bytes
            if selected
            else None,
            missing_reason=(
                "source_provenance_unavailable"
                if inputs.source_evidence is None
                else None
            ),
        )
    except Exception as exc:
        if selected:
            raise WeatherEvidenceCaptureError(
                "selected forecast evidence capture failed"
            ) from exc
        log.warning("forecast_evidence.capture_failed", error=str(exc))
        return incomplete_evidence(f"capture_failed:{type(exc).__name__}")


def capture_group_evidence(
    *,
    inputs: GroupModelInputs,
    model: object,
    model_id: ModelId,
    artifact_bytes: bytes,
    rng_state: object,
    config: DeploymentConfig,
    qc_rules: ForecastQcRuleSet,
    qc_overrides: list[StationForecastQcOverride],
    baselines_by_station: dict[StationId, list[ClimBaseline]],
    water_level_datums_masl: dict[StationId, float | None],
) -> ForecastEvidence:
    selected = (
        config.operational_weather.route is OperationalPastWeatherRoute.RECAP_COMBINED
    )
    if selected:
        sources = dict(inputs.source_evidence)
        if set(sources) != set(inputs.station_ids) or len(sources) != len(
            inputs.source_evidence
        ):
            raise WeatherEvidenceCaptureError(
                "selected group requires weather evidence for every member"
            )
        for station_id in inputs.station_ids:
            _require_selected_source(sources[station_id], station_id, inputs.issue_time)
    try:
        payload: dict[str, object] = {
            "schema_version": 1,
            "kind": "group",
            "group_id": str(inputs.group_id),
            "station_ids": [str(station_id) for station_id in inputs.station_ids],
            "model_id": str(model_id),
            "model_class": (
                model.wrapped_model_class
                if isinstance(model, ForecastInterfaceAdapter)
                else f"{type(model).__module__}.{type(model).__qualname__}"
            ),
            "adapter_class": (
                f"{type(model).__module__}.{type(model).__qualname__}"
                if isinstance(model, ForecastInterfaceAdapter)
                else None
            ),
            "model_config_hash": getattr(model, "config_hash", None),
            "issue_time": inputs.issue_time,
            "time_step_seconds": inputs.time_step.total_seconds(),
            "forecast_horizon_steps": inputs.forecast_horizon_steps,
            "frames": _frame_map(
                {
                    "past_targets": inputs.past_targets,
                    "past_dynamic": inputs.past_dynamic,
                    "future_dynamic": inputs.future_dynamic,
                    "static": inputs.static,
                }
            ),
            "fi_model_inputs": (
                model.evidence_inputs(inputs)
                if isinstance(model, ForecastInterfaceAdapter)
                else None
            ),
            "source_records": inputs.source_evidence,
            "rng_state": rng_state,
            "data_requirements": getattr(model, "data_requirements", None),
            "config_sha256": hashlib.sha256(
                config.model_dump_json(
                    exclude=_NON_FORECAST_INPUT_CONFIG_FIELDS
                ).encode("utf-8")
            ).hexdigest(),
            "deployment_config": config.model_dump(
                mode="json", exclude=_NON_FORECAST_INPUT_CONFIG_FIELDS
            ),
            "forecast_qc_rules": qc_rules,
            "forecast_qc_overrides": qc_overrides,
            "forecast_qc_baselines_by_station": baselines_by_station,
            "water_level_datums_masl": water_level_datums_masl,
        }
        has_all_sources = {
            station_id for station_id, _ in inputs.source_evidence
        } == set(inputs.station_ids)
        if inputs.time_grid is not None:
            payload["time_grid"] = inputs.time_grid
        return _evidence(
            payload,
            artifact_bytes=artifact_bytes,
            model=model,
            weather_evidence_version=_weather_marker(
                [source for _, source in inputs.source_evidence]
            )
            if selected
            else None,
            max_snapshot_bytes=config.operational_weather.max_evidence_bytes
            if selected
            else None,
            missing_reason=None if has_all_sources else "source_provenance_unavailable",
        )
    except Exception as exc:
        if selected:
            raise WeatherEvidenceCaptureError(
                "selected group evidence capture failed"
            ) from exc
        log.warning("forecast_evidence.capture_failed", error=str(exc))
        return incomplete_evidence(f"capture_failed:{type(exc).__name__}")


def capture_combined_evidence(
    *,
    model_id: ModelId,
    strategy: str,
    contributors: tuple[OperationalForecast, ...],
    weights: dict[ModelId, float] | None,
    qc_rules: ForecastQcRuleSet,
    qc_overrides: list[StationForecastQcOverride],
    baselines: list[ClimBaseline],
    water_level_datum_masl: float | None,
    bma_sampling_counts: dict[ModelId, int] | None = None,
) -> ForecastEvidence:
    selected = any(fc.weather_evidence_version in (1, 2) for fc in contributors)
    versions = {fc.weather_evidence_version for fc in contributors}
    if 2 in versions and versions != {2}:
        raise ConfigurationError(
            "v2 combined weather requires uniform contributor versions"
        )
    derived = None
    if selected:
        from sapphire_flow.services.selected_weather_evidence import (
            restore_selected_weather,
        )
        from sapphire_flow.types.operational_weather import (
            ContributingWeatherUse,
            DerivedWeatherUse,
        )

        facts: list[ContributingWeatherUse | ContributingWeatherUseV2] = []
        for fc in contributors:
            use = None
            if fc.weather_evidence_version in (1, 2):
                if fc.evidence is None:
                    raise ConfigurationError("selected contributor evidence missing")
                use = restore_selected_weather(
                    fc.evidence,
                    model_id=fc.model_id,
                    issue_time=fc.issued_at,
                ).get(fc.station_id)
                if not isinstance(use, (WeatherUse, WeatherUseV2)):
                    raise ConfigurationError(
                        "selected contributor weather fact unavailable"
                    )
            facts.append(
                ContributingWeatherUseV2(
                    forecast_id=fc.id,
                    evidence_sha256=fc.evidence.snapshot_sha256
                    if fc.evidence
                    else None,
                    weather_use=use,
                )
                if isinstance(use, WeatherUseV2)
                else ContributingWeatherUse(
                    forecast_id=fc.id,
                    evidence_sha256=fc.evidence.snapshot_sha256
                    if fc.evidence
                    else None,
                    weather_use=use,
                )
            )
        if len({(fc.station_id, fc.issued_at) for fc in contributors}) != 1:
            raise ConfigurationError("combined weather contributor scope mismatch")
        if versions == {2}:
            period_facts = cast("tuple[ContributingWeatherUseV2, ...]", tuple(facts))
            first_use = period_facts[0].weather_use
            assert first_use is not None
            derived = DerivedWeatherUseV2(
                grid=first_use.grid,
                station_id=contributors[0].station_id,
                issue_time=contributors[0].issued_at,
                contributors=period_facts,
            )
        else:
            derived = DerivedWeatherUse(
                station_id=contributors[0].station_id,
                issue_time=contributors[0].issued_at,
                contributors=cast("tuple[ContributingWeatherUse, ...]", tuple(facts)),
            )
    try:
        payload: dict[str, object] = {
            "schema_version": 1,
            "kind": "combined",
            "model_id": str(model_id),
            "strategy": strategy,
            "contributors": [
                {
                    "forecast_id": str(fc.id),
                    "model_id": str(fc.model_id),
                    "artifact_id": str(fc.model_artifact_id),
                    "nwp_cycle_reference_time": fc.nwp_cycle_reference_time,
                    "nwp_cycle_source": fc.nwp_cycle_source.value,
                    "evidence_sha256": (
                        fc.evidence.snapshot_sha256 if fc.evidence else None
                    ),
                }
                for fc in contributors
            ],
            "weights": {str(key): value for key, value in (weights or {}).items()},
            "bma_eligible_model_order": (
                [str(mid) for mid in bma_sampling_counts]
                if bma_sampling_counts is not None
                else None
            ),
            "bma_sampling_counts": (
                {str(mid): count for mid, count in bma_sampling_counts.items()}
                if bma_sampling_counts is not None
                else None
            ),
            "forecast_qc_rules": qc_rules,
            "forecast_qc_overrides": qc_overrides,
            "forecast_qc_baselines": baselines,
            "water_level_datum_masl": water_level_datum_masl,
            "sampling_seeds": (
                {
                    str(model_id): int(abs(hash(str(model_id)))) % (2**31)
                    for model_id in (weights or {})
                }
                if strategy == "bma"
                else None
            ),
        }
        if derived is not None:
            payload.update(
                station_id=str(derived.station_id),
                issue_time=derived.issue_time,
                weather_use=derived,
            )
        missing = any(
            fc.evidence is None or fc.evidence.status is EvidenceStatus.INCOMPLETE
            for fc in contributors
        )
        from sapphire_flow.types.forecast_evidence import external_model_config_digests

        config_digests = {
            digest
            for fc in contributors
            if fc.evidence is not None
            for digest in external_model_config_digests(
                json.loads(fc.evidence.manifest_json).get(
                    "external_model_config_sha256", []
                )
            )
        }
        return _evidence(
            payload,
            artifact_bytes=None,
            config_digests=tuple(sorted(config_digests)),
            missing_reason="contributor_evidence_incomplete" if missing else None,
            weather_evidence_version=(2 if versions == {2} else 1)
            if selected
            else None,
            max_snapshot_bytes=MAX_SELECTED_WEATHER_EVIDENCE_BYTES
            if selected
            else None,
        )
    except Exception as exc:
        if selected:
            raise ConfigurationError(
                "selected combined weather capture failed"
            ) from exc
        log.warning("forecast_evidence.capture_failed", error=str(exc))
        return incomplete_evidence(f"capture_failed:{type(exc).__name__}")


def restore_snapshot(snapshot: bytes) -> dict[str, object]:
    return json.loads(zlib.decompress(snapshot))


def restore_frame(encoded: str) -> pl.DataFrame:
    return pl.read_ipc(BytesIO(base64.b64decode(encoded)))
