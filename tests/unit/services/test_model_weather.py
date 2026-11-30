from __future__ import annotations

import dataclasses

from sapphire_flow.adapters.forecast_interface import ForecastInterfaceAdapter
from sapphire_flow.services.model_weather import declares_no_weather
from tests.fakes.fake_models import FakeStationForecastModel


def _model(*, past: frozenset[str], future: frozenset[str]) -> FakeStationForecastModel:
    model = FakeStationForecastModel()
    model.data_requirements = dataclasses.replace(
        model.data_requirements,
        past_dynamic_features=past,
        future_dynamic_features=future,
    )
    return model


class TestDeclaresNoWeather:
    def test_empty_dynamic_features_is_weather_free(self) -> None:
        assert declares_no_weather(_model(past=frozenset(), future=frozenset()))

    def test_past_or_future_features_need_weather(self) -> None:
        assert not declares_no_weather(
            _model(past=frozenset({"p"}), future=frozenset())
        )
        assert not declares_no_weather(
            _model(past=frozenset(), future=frozenset({"p"}))
        )

    def test_forecast_interface_adapter_never_qualifies(self) -> None:
        class FiLike(ForecastInterfaceAdapter):
            def __init__(self) -> None:
                self.data_requirements = _model(
                    past=frozenset(), future=frozenset()
                ).data_requirements

        assert not declares_no_weather(FiLike())  # type: ignore[arg-type]
