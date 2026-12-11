# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false
"""The level-correction slice of the live OpenAPI document, committed as
`docs/api/level-correction-openapi.json` and drift-tested."""

from __future__ import annotations

import copy
from typing import Any, Final

from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute

PREFIX: Final = "/api/v1/stations/{station_id}/level-correction"


def _referenced(node: object, found: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            found.add(ref.rsplit("/", 1)[1])
        for value in node.values():
            _referenced(value, found)
    elif isinstance(node, list):
        for value in node:
            _referenced(value, found)


def build_level_correction_openapi() -> dict[str, Any]:
    from sapphire_flow.api import app

    routes = [
        route
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.startswith(PREFIX)
    ]
    document = get_openapi(
        title="SAPPHIRE Flow — level-correction review API",
        version="1",
        description="Level-correction routes that exist today (reviewer, admin).",
        routes=routes,
    )
    components: dict[str, Any] = copy.deepcopy(
        document.get("components", {}).get("schemas", {})
    )
    needed: set[str] = set()
    _referenced(document["paths"], needed)
    while True:
        before = len(needed)
        _referenced([components[name] for name in needed], needed)
        if len(needed) == before:
            break
    document["components"] = {"schemas": {n: components[n] for n in sorted(needed)}}
    return document
