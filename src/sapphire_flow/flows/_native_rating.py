from __future__ import annotations

from typing import cast

from sapphire_flow.config.deployment import DeploymentConfig
from sapphire_flow.config.dhm import DhmConfig
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.rating_inputs import NativeRatingInputs, RatingCurrentReader


def native_rating_inputs(config: object, reader: object) -> NativeRatingInputs:
    if isinstance(reader, NativeRatingInputs):
        return reader
    if not isinstance(config, DeploymentConfig) or not config.provisional_ratings:
        raise ConfigurationError(
            "native evaluation requires configured scoped rating bindings"
        )
    if reader is None:
        raise ConfigurationError("native evaluation requires a rating evidence reader")
    from sapphire_flow.flows.ingest_observations import load_adapter_config

    dhm = load_adapter_config()
    if not isinstance(dhm, DhmConfig):
        raise ConfigurationError("native evaluation requires the DHM adapter")
    return NativeRatingInputs(
        reader=cast("RatingCurrentReader", reader),
        dhm=dhm,
        bindings=tuple(binding.to_domain() for binding in config.provisional_ratings),
    )
