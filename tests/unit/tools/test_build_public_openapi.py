from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location(
    "build_public_openapi_test", ROOT / "tools/build_public_openapi.py"
)
assert spec is not None and spec.loader is not None
tool = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tool
spec.loader.exec_module(tool)


@pytest.fixture(scope="module")
def source() -> dict:
    return json.loads(tool.SOURCE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def public() -> dict:
    return json.loads(tool.TARGET.read_text(encoding="utf-8"))


class TestPublishedFile:
    def test_matches_generator_output(self) -> None:
        assert tool.TARGET.read_text(encoding="utf-8") == tool.render()

    def test_exposes_only_the_public_read_routes(self, public: dict) -> None:
        assert set(public["paths"]) == set(tool.PUBLIC_PATHS)
        assert all(set(item) == {"get"} for item in public["paths"].values())

    def test_has_no_dangling_references(self, public: dict) -> None:
        schemas = public["components"]["schemas"]
        assert tool.refs(public) <= set(schemas)

    def test_carries_no_internal_wording(self, public: dict) -> None:
        assert tool.FORBIDDEN.search(json.dumps(public)) is None

    def test_names_no_server(self, public: dict) -> None:
        assert "servers" not in public


class TestSubsetOfSource:
    def test_every_parameter_exists_in_the_source(
        self, source: dict, public: dict
    ) -> None:
        for path, item in public["paths"].items():
            names = {p["name"] for p in item["get"]["parameters"]}
            assert names <= {
                p["name"] for p in source["paths"][path]["get"]["parameters"]
            }

    def test_every_property_exists_in_the_source(
        self, source: dict, public: dict
    ) -> None:
        renames = {v: k for k, v in tool.RENAMES.items()}
        for name, schema in public["components"]["schemas"].items():
            original = source["components"]["schemas"][renames.get(name, name)]
            assert set(schema.get("properties", {})) <= set(
                original.get("properties", {})
            )

    def test_internal_parameters_are_absent(self, public: dict) -> None:
        names = {
            p["name"]
            for item in public["paths"].values()
            for p in item["get"]["parameters"]
        }
        assert names.isdisjoint(tool.DROP_PARAMETERS)


class TestBuild:
    def test_refuses_internal_wording(self, source: dict) -> None:
        tampered = json.loads(json.dumps(source))
        tampered["components"]["schemas"]["StationSummary"]["description"] = (
            "reviewer only"
        )
        with pytest.raises(SystemExit, match="internal wording"):
            tool.build(tampered)
