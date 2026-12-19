"""Build the public OpenAPI description of the read routes."""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs/spec/api-v1-map.openapi.json"
TARGET = ROOT / "docs/site/openapi.json"

PUBLIC_PATHS = (
    "/api/v1/stations",
    "/api/v1/stations/{station_id}/forecasts",
    "/api/v1/forecasts/{forecast_id}",
    "/api/v1/stations/{station_id}/observations",
    "/api/v1/observations/latest",
)
DROP_PARAMETERS = frozenset(
    {"data_use", "degraded_only", "rating_comparison", "source"}
)
DROP_PROPERTIES = {
    "ForecastDetail": frozenset(
        {
            "publication_state",
            "publication_decision_id",
            "published_at",
            "preservation_at_publish",
            "selection_version",
            "forecast_status",
            "forecast_version",
            "peak_water_level_comparison",
            "level_forecast",
        }
    ),
    "ForecastSummary": frozenset(
        {
            "publication_state",
            "publication_decision_id",
            "published_at",
            "preservation_at_publish",
            "selection_version",
            "forecast_status",
            "forecast_version",
        }
    ),
}
FORBIDDEN = re.compile(
    r"provisional|\breview|publication|published|\brating|bafu|swiss|nepal|chwrr"
    r"|plan \d|flow map|tombstone|decision_id|data_use|degraded|tenant",
    re.IGNORECASE,
)
OPERATION_TEXT = {
    "/api/v1/stations": (
        "List stations within your access scope, with their configured lifecycle "
        "status. Use the returned UUID in paths; code is the provider's display "
        "identifier."
    ),
    "/api/v1/stations/{station_id}/forecasts": (
        "Forecast summaries for one station, newest first. The default window is "
        "the preceding seven days of issue time; start is inclusive and end "
        "exclusive."
    ),
    "/api/v1/forecasts/{forecast_id}": (
        "One forecast with its ensemble or quantiles, input quality and output QC."
    ),
    "/api/v1/stations/{station_id}/observations": (
        "Stored observations for one station and parameter at native timestamps, "
        "with QC status and typed QC flags. start and end are required; end is "
        "exclusive. An empty array means no visible matching observations."
    ),
    "/api/v1/observations/latest": (
        "The latest visible observation of the requested parameter at each station "
        "in scope, within an inclusive window ending at generated_at. A station "
        "without a reading has a null observation. Latest does not imply "
        "quality-checked or recent."
    ),
}
RESPONSE_TEXT = {
    "403": "Your key is not permitted to read this resource.",
    "410": "The forecast was withdrawn; the body identifies it.",
    "503": "Required data is unavailable.",
}
DROP_SCHEMA_PROPERTIES = {
    "StationSummary": frozenset({"has_provisional_forecast"}),
    "PublicationTombstone": frozenset({"publication_state", "decision_id"}),
}
RENAMES = {
    "PublicationTombstone": "WithdrawnForecast",
    "ReviewThresholdResponse": "ThresholdResponse",
}
SCHEMA_OVERRIDES = {
    ("LatestObservationsResponse", "source"): {
        "type": "string",
        "enum": ["measured"],
        "title": "Source",
    },
}
KEPT_FIRST_BRANCHES = frozenset(
    {
        "ForecastDetail",
        "PaginatedResponse_ForecastSummary_",
        "PaginatedResponse_StationSummary_",
    }
)
STRIPPED_PREFIX = "/api/v1"
TEXT_FIXES = (("QC and provisional status are those", "and QC status are those"),)
INFO = {
    "title": "SAPPHIRE Flow REST API: read routes",
    "version": "1",
    "description": (
        "Read-only routes for stations, forecasts and observations. "
        "Requests authenticate with a personal API key sent as a bearer token. "
        "The base URL is supplied by the administrator of a deployment."
    ),
}


def refs(node: object) -> set[str]:
    if isinstance(node, dict):
        found = {node["$ref"].rsplit("/", 1)[-1]} if "$ref" in node else set()
        return found.union(*(refs(v) for v in node.values()))
    if isinstance(node, list):
        return set().union(*(refs(v) for v in node))
    return set()


def first_branch(schema: dict) -> dict:
    branches = schema.get("anyOf")
    if not branches:
        return schema
    chosen = branches[0]
    name = chosen.get("$ref", "").rsplit("/", 1)[-1]
    if name not in KEPT_FIRST_BRANCHES:
        raise SystemExit(f"unexpected first response branch: {name!r}")
    return chosen


def build(source: dict) -> dict:
    paths = copy.deepcopy({p: source["paths"][p] for p in PUBLIC_PATHS})
    for path, item in paths.items():
        for operation in item.values():
            operation["parameters"] = [
                p
                for p in operation.get("parameters", [])
                if p["name"] not in DROP_PARAMETERS
            ]
            ok = operation["responses"]["200"]["content"]["application/json"]
            ok["schema"] = first_branch(ok["schema"])
            operation["description"] = OPERATION_TEXT[path]
            if path.endswith("/forecasts") or "{forecast_id}" in path:
                operation["responses"].pop("403", None)
            for code, text in RESPONSE_TEXT.items():
                if code in operation["responses"]:
                    operation["responses"][code]["description"] = text
    pending = refs(paths)
    schemas: dict[str, dict] = {}
    while pending:
        name = pending.pop()
        if name in schemas:
            continue
        schema = copy.deepcopy(source["components"]["schemas"][name])
        for prop in DROP_PROPERTIES.get(name, frozenset()) | DROP_SCHEMA_PROPERTIES.get(
            name, frozenset()
        ):
            if prop not in schema["properties"]:
                raise SystemExit(f"{name}.{prop} is not in the source contract")
            del schema["properties"][prop]
            if prop in schema.get("required", []):
                schema["required"].remove(prop)
        for (target, prop), replacement in SCHEMA_OVERRIDES.items():
            if name == target:
                schema["properties"][prop] = replacement
        schemas[name] = schema
        pending |= refs(schema) - schemas.keys()
    text = json.dumps({"paths": paths, "components": schemas})
    for old, new in TEXT_FIXES:
        assert old in text, old
        text = text.replace(old, new)
    for old, new in RENAMES.items():
        text = text.replace(old, new)
    parsed = json.loads(text)
    paths, schemas = parsed["paths"], parsed["components"]
    document = {
        "openapi": source["openapi"],
        "info": INFO,
        "paths": {k.removeprefix(STRIPPED_PREFIX): v for k, v in paths.items()},
        "components": {
            "schemas": dict(sorted(schemas.items())),
            "securitySchemes": source["components"]["securitySchemes"],
        },
        "security": [{"bearerAuth": []}],
    }
    leaked = sorted(set(FORBIDDEN.findall(json.dumps(document))))
    if leaked:
        raise SystemExit(f"internal wording in public OpenAPI: {leaked}")
    return document


def render() -> str:
    document = build(json.loads(SOURCE.read_text(encoding="utf-8")))
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = render()
    if args.check:
        if TARGET.read_text(encoding="utf-8") != text:
            sys.stderr.write("docs/site/openapi.json is out of date\n")
            return 1
        return 0
    TARGET.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
