"""Plan 545 M6a: every place that turns a stage into discharge (or back) is
classified, so a new conversion site cannot appear without a decision about the
level correction. Keyed by (file, enclosing function), not by line."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Literal

import pytest

SRC = Path(__file__).resolve().parents[2] / "src"

Kind = Literal["corrected", "exempt", "preview_only"]

ATTRIBUTES = frozenset({"convert", "stages", "from_curve"})
CALLS = frozenset({"convert_provisional_level", "convert_level_to_discharge"})

SITES: dict[tuple[str, str], tuple[Kind, str]] = {
    # Corrected: take an explicit optional `correction` argument.
    ("services/rating_derived.py", "derive_rating_sample"): (
        "corrected",
        "native derived discharge; evidence carries the record",
    ),
    ("services/provisional_discharge.py", "convert_reference_discharge"): (
        "corrected",
        "protected provisional conversion (and its writer)",
    ),
    ("services/station_rating.py", "derive_discharge"): (
        "corrected",
        "offline derive path, same offset frame as the live path",
    ),
    ("api/forecast_peak_comparison.py", "_convert_peak"): (
        "corrected",
        "peak water-level inverse, from the frozen record",
    ),
    # Exempt: no stage-to-discharge conversion of a measured level series.
    ("api/forecast_peak_comparison.py", "ForecastPeakReader.read"): (
        "exempt",
        "validates the curve and reports its range; the inverse is _convert_peak",
    ),
    ("services/station_rating.py", "parse_rating_csv"): (
        "exempt",
        "validates an uploaded rating table",
    ),
    ("services/station_rating.py", "stage_range"): ("exempt", "curve range only"),
    ("services/station_rating.py", "point_count"): ("exempt", "curve size only"),
    ("store/rated_threshold_codec.py", "curve_from_snapshot"): (
        "exempt",
        "validates a stored curve snapshot",
    ),
    ("services/skill/rated_thresholds.py", "prepare_ratings"): (
        "exempt",
        "rates a flow threshold, not a measured level",
    ),
    ("services/skill/rated_thresholds.py", "resolve_rated_crossing"): (
        "exempt",
        "rates a flow threshold, not a measured level",
    ),
    ("api/rated_threshold_skills.py", "evaluation_response"): (
        "exempt",
        "reports the converter's stage range only",
    ),
    ("cli/import_dhm_delivery.py", "build_delivery_curves"): (
        "exempt",
        "validates delivered curves on import",
    ),
    ("services/rating_delivery.py", "admit_rating_deliveries"): (
        "exempt",
        "admits delivered curves; provisional check on the delivery itself",
    ),
    ("adapters/recap_gateway.py", "RecapGatewayForecastAdapter._accumulate_member"): (
        "exempt",
        "weather unit conversion, not a rating",
    ),
    ("adapters/recap_gateway.py", "RecapGatewayForecastAdapter._accumulate_snow"): (
        "exempt",
        "weather unit conversion, not a rating",
    ),
    (
        "adapters/recap_gateway.py",
        "RecapGatewayReanalysisAdapter._rows_for_variable",
    ): ("exempt", "weather unit conversion, not a rating"),
    (
        "adapters/recap_gateway.py",
        "RecapGatewayReanalysisAdapter._snow_reanalysis_rows_for_variable",
    ): ("exempt", "weather unit conversion, not a rating"),
    ("adapters/recap_operational.py", "parse_operational_samples"): (
        "exempt",
        "weather unit conversion, not a rating",
    ),
    # The converter itself and its one-shot wrappers.
    ("services/rating_conversion.py", "RatingConverter.convert"): (
        "exempt",
        "the converter: reads its own table",
    ),
    ("services/rating_conversion.py", "RatingConverter.inverse"): (
        "exempt",
        "the converter: reads its own table",
    ),
    ("services/rating_conversion.py", "convert_level_to_discharge"): (
        "exempt",
        "one-shot wrapper; callers are classified separately",
    ),
    ("services/rating_conversion.py", "convert_provisional_level"): (
        "exempt",
        "one-shot wrapper; callers are classified separately",
    ),
    # Preview only: the diagnosis shows the effect and stores nothing.
    ("services/level_correction_diagnosis.py", "compare_with_reference"): (
        "preview_only",
        "diagnosis preview",
    ),
    ("services/level_correction_diagnosis.py", "effect_table"): (
        "preview_only",
        "diagnosis preview",
    ),
}


def scan_source(source: str) -> set[tuple[str, str]]:
    """(enclosing function, token) for every conversion-site use in `source`."""
    found: set[tuple[str, str]] = set()

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            scope = (*scope, node.name)
            args = node.args
            for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                if arg.annotation is not None and "RatingConverter" in ast.unparse(
                    arg.annotation
                ):
                    found.add((".".join(scope), "RatingConverter parameter"))
        elif isinstance(node, ast.ClassDef):
            scope = (*scope, node.name)
        if isinstance(node, ast.Attribute) and node.attr in ATTRIBUTES:
            found.add((".".join(scope) or "<module>", "." + node.attr))
        if isinstance(node, ast.Call):
            func = node.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr
                if isinstance(func, ast.Attribute)
                else None
            )
            if name in CALLS:
                found.add((".".join(scope) or "<module>", name))
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(ast.parse(source), ())
    return found


def scanned_sites() -> set[tuple[str, str]]:
    root = SRC / "sapphire_flow"
    return {
        (path.relative_to(root).as_posix(), function)
        for path in sorted(root.rglob("*.py"))
        for function, _ in scan_source(path.read_text())
    }


def function_parameters(file: str, qualified: str) -> set[str]:
    tree = ast.parse((SRC / "sapphire_flow" / file).read_text())
    node: ast.AST = tree
    for name in qualified.split("."):
        node = next(
            child
            for child in ast.walk(node)
            if isinstance(child, ast.FunctionDef | ast.ClassDef) and child.name == name
        )
    assert isinstance(node, ast.FunctionDef)
    args = node.args
    return {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}


class TestConversionSiteClassifier:
    def test_every_site_is_classified_and_none_has_vanished(self) -> None:
        scanned = scanned_sites()
        listed = set(SITES)
        assert scanned - listed == set(), "unclassified conversion site"
        assert listed - scanned == set(), "listed conversion site no longer exists"

    def test_corrected_sites_take_an_explicit_correction(self) -> None:
        corrected = [key for key, (kind, _) in SITES.items() if kind == "corrected"]
        assert len(corrected) == 4
        for file, function in corrected:
            assert "correction" in function_parameters(file, function), function

    def test_every_entry_states_a_reason(self) -> None:
        assert all(reason.strip() for _, reason in SITES.values())

    @pytest.mark.parametrize(
        "source",
        [
            "def sneaky(c, level):\n    return c.convert(level)\n",
            "def chained(curve, level):\n"
            "    return RatingConverter.from_curve(curve).convert(level)\n",
            "def reads(converter):\n    return converter.stages[0]\n",
            "def wrapper(level, curve):\n"
            "    return convert_provisional_level(level, curve)\n",
            "def takes(converter: RatingConverter) -> None:\n    return None\n",
        ],
    )
    def test_scanner_flags_injected_unlisted_site(self, source: str) -> None:
        injected = {
            ("services/injected.py", function) for function, _ in scan_source(source)
        }
        assert injected
        assert (scanned_sites() | injected) - set(SITES) == injected

    def test_scanner_flags_a_method_site_by_qualified_name(self) -> None:
        source = "class A:\n    def m(self, c):\n        return c.convert(1)\n"
        assert {f for f, _ in scan_source(source)} == {"A.m"}
