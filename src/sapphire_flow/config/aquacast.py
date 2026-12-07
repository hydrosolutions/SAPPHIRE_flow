"""Deployment boundary for AquaCast model definitions and resource settings."""

from pathlib import Path
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.types.ids import NEPAL_ENGRESSION_MODEL_ID, ModelId


class AquacastRuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    device: Annotated[str, Field(pattern=r"^(cpu|mps|cuda(:[0-9]+)?)$")] | None = None
    batch_size: Annotated[int, Field(strict=True, gt=0)] | None = None
    num_workers: Annotated[int, Field(strict=True, ge=0)] | None = None


class AquacastModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    config_path: Path
    config_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    runtime: AquacastRuntimeConfig = Field(default_factory=AquacastRuntimeConfig)

    @field_validator("config_path")
    @classmethod
    def _require_absolute_path(cls, path: Path) -> Path:
        if not path.is_absolute():
            raise ValueError("AquaCast configuration path must be absolute")
        return path


_AQUACAST_MODELS: TypeAdapter[dict[ModelId, AquacastModelConfig] | None] = TypeAdapter(
    dict[ModelId, AquacastModelConfig] | None
)


def parse_aquacast_models(value: object) -> dict[ModelId, AquacastModelConfig] | None:
    try:
        return _AQUACAST_MODELS.validate_python(value)
    except ValidationError:
        raise ConfigurationError(
            "Invalid AquaCast selection. Check model IDs, absolute paths, "
            "config SHA-256 values and runtime settings."
        ) from None


def load_aquacast_discovery_config(
    path: str | Path,
) -> tuple[dict[ModelId, AquacastModelConfig] | None, int | None]:
    from sapphire_flow.config._overlay import (
        _resolve_overlay_paths,  # pyright: ignore[reportPrivateUsage]
        load_merged_toml,
    )

    raw = load_merged_toml(Path(path), _resolve_overlay_paths())
    models = parse_aquacast_models(raw.get("aquacast_models"))
    if models is None or NEPAL_ENGRESSION_MODEL_ID not in models:
        return models, None

    from sapphire_flow.config.deployment import parse_deployment_config

    return models, parse_deployment_config(raw).min_operational_ensemble_size
