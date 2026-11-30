"""One definition of "this model needs no weather" for promotion and the cycle."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire_flow.adapters.forecast_interface import ForecastInterfaceAdapter

if TYPE_CHECKING:
    from sapphire_flow.protocols.forecast_model import ForecastModel


def declares_no_weather(model: ForecastModel) -> bool:
    """No past/future dynamic features; ForecastInterface models never qualify
    (the FI adapter requires future forcing)."""
    requirements = model.data_requirements
    return not isinstance(model, ForecastInterfaceAdapter) and not (
        requirements.past_dynamic_features | requirements.future_dynamic_features
    )
