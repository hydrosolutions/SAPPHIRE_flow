from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

FORECAST: dict[str, Any] = {
    "id": "11111111-2222-3333-4444-555555555555",
    "station_id": "aaaaaaaa-0000-0000-0000-000000000001",
    "model_id": "m1",
    "model_tier": "skill",
    "parameter": "discharge",
    "issued_at": "2026-12-19T00:00:00+00:00",
    "status": "active",
    "representation": "quantiles",
    "qc_status": "ok",
    "horizon_hours": 48,
    "weather_use": None,
}
VALUES: list[dict[str, Any]] = [
    {"lead_time_hours": 24, "member_id": 0, "value": 12.5},
    {"lead_time_hours": 48, "member_id": 0, "value": 13.0},
]
T1 = datetime(2026, 12, 20, tzinfo=UTC)
T2 = datetime(2026, 12, 21, tzinfo=UTC)


def base_context() -> dict[str, Any]:
    return {
        "forecast": FORECAST,
        "values": VALUES,
        "active_nav": "forecasts",
        "data_use": "standard",
    }
