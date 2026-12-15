"""The committed level-correction contract holds exactly the routes that exist and
matches what the live app generates (drift fails in both directions)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.routing import APIRoute

from sapphire_flow.api import app
from sapphire_flow.api.level_correction_contract import (
    PREFIX,
    build_level_correction_openapi,
)

_CONTRACT = (
    Path(__file__).resolve().parents[3] / "docs/api/level-correction-openapi.json"
)

_EXPECTED_ROUTES = {
    ("GET", f"{PREFIX}/diagnosis"),
    ("GET", f"{PREFIX}/records"),
    ("GET", f"{PREFIX}/suggestion"),
    ("GET", f"{PREFIX}/records/{{record_id}}"),
    ("POST", f"{PREFIX}/records"),
    ("POST", f"{PREFIX}/records/preview"),
    ("POST", f"{PREFIX}/records/{{record_id}}/end"),
    ("POST", f"{PREFIX}/records/{{record_id}}/change"),
}
_EXPECTED_PATHS = {path for _, path in _EXPECTED_ROUTES}


def _committed() -> dict:
    return json.loads(_CONTRACT.read_text())


def _live_routes() -> set[tuple[str, str]]:
    return {
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.startswith(PREFIX)
        for method in route.methods
    }


class TestLevelCorrectionContract:
    def test_committed_file_equals_the_generated_document(self) -> None:
        assert _committed() == build_level_correction_openapi(), (
            "docs/api/level-correction-openapi.json has drifted; regenerate it with "
            "`uv run python tools/generate_level_correction_contract.py`"
        )

    def test_the_contract_holds_only_routes_that_exist(self) -> None:
        assert set(_committed()["paths"]) == _EXPECTED_PATHS

    def test_every_live_route_under_the_prefix_is_in_the_contract(self) -> None:
        in_contract = {
            (method.upper(), path)
            for path, item in _committed()["paths"].items()
            for method in item
        }
        assert _live_routes() == in_contract == _EXPECTED_ROUTES

    def test_the_record_schema_names_the_agreed_columns(self) -> None:
        schema = _committed()["components"]["schemas"]["LevelCorrectionRecord"]
        assert {
            "method",
            "offset_m",
            "valid_from",
            "valid_to",
            "basis",
            "fit_start",
            "fit_end",
            "stacks_on_proof_offset",
            "confirmed_by",
            "confirmed_at",
            "requested_by",
            "reason",
            "surveyed_by",
            "survey_date",
        } <= set(schema["properties"])

    def test_the_write_request_schema_carries_the_time_linear_and_ack_fields(
        self,
    ) -> None:
        schema = _committed()["components"]["schemas"]["AddCorrectionRequest"]
        assert {
            "offset_end_m",
            "preview_digest",
            "acknowledge_offset_zero",
        } <= set(schema["properties"])
        assert {"preview_digest", "acknowledge_offset_zero"} <= set(schema["required"])
