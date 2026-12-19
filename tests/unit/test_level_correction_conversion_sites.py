"""Plan 545 M6a: every place that turns a stage into discharge (or back) is
classified, so a new conversion site cannot appear without a decision about the
level correction. Keyed by (file, enclosing function), not by line."""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path
from typing import Literal

import pytest

SRC = Path(__file__).resolve().parents[2] / "src"

Kind = Literal["corrected", "exempt", "preview_only"]

ATTRIBUTES = frozenset({"convert", "inverse", "stages", "from_curve"})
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
    # Forecast-level chain (plan 2026-12-19 M1): pure, takes the correction explicitly.
    ("services/level_chain.py", "forecast_level"): (
        "corrected",
        "forecast discharge to sensor-scale level; removes the correction (full chain)",
    ),
    ("services/level_chain.py", "threshold_to_discharge"): (
        "corrected",
        "sensor-scale threshold to discharge; applies the correction (full chain)",
    ),
    ("services/level_chain.py", "_invert"): (
        "exempt",
        "table inverse inside forecast_level; the correction is handled there",
    ),
    ("services/level_chain.py", "_extrapolate_above"): (
        "exempt",
        "bounded table-end extension inside forecast_level",
    ),
    ("services/level_chain.py", "_extrapolate_below"): (
        "exempt",
        "bounded table-end extension inside forecast_level",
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


"""Number of conversion-site uses pinned per function: a new use inside a listed
function needs a conscious change here, next to its classification."""
PINNED_USES: dict[tuple[str, str], int] = {
    ("adapters/recap_gateway.py", "RecapGatewayForecastAdapter._accumulate_member"): 1,
    ("adapters/recap_gateway.py", "RecapGatewayForecastAdapter._accumulate_snow"): 1,
    (
        "adapters/recap_gateway.py",
        "RecapGatewayReanalysisAdapter._rows_for_variable",
    ): 1,
    (
        "adapters/recap_gateway.py",
        "RecapGatewayReanalysisAdapter._snow_reanalysis_rows_for_variable",
    ): 1,
    ("adapters/recap_operational.py", "parse_operational_samples"): 1,
    ("api/forecast_peak_comparison.py", "ForecastPeakReader.read"): 5,
    ("api/forecast_peak_comparison.py", "_convert_peak"): 2,
    ("api/rated_threshold_skills.py", "evaluation_response"): 2,
    ("cli/import_dhm_delivery.py", "build_delivery_curves"): 1,
    ("services/level_chain.py", "_extrapolate_above"): 3,
    ("services/level_chain.py", "_extrapolate_below"): 3,
    ("services/level_chain.py", "_invert"): 2,
    ("services/level_chain.py", "forecast_level"): 1,
    ("services/level_chain.py", "threshold_to_discharge"): 1,
    ("services/level_correction_diagnosis.py", "compare_with_reference"): 2,
    ("services/level_correction_diagnosis.py", "effect_table"): 3,
    ("services/provisional_discharge.py", "convert_reference_discharge"): 2,
    ("services/rating_conversion.py", "RatingConverter.convert"): 1,
    ("services/rating_conversion.py", "RatingConverter.inverse"): 3,
    ("services/rating_conversion.py", "convert_level_to_discharge"): 2,
    ("services/rating_conversion.py", "convert_provisional_level"): 3,
    ("services/rating_delivery.py", "admit_rating_deliveries"): 1,
    ("services/rating_derived.py", "derive_rating_sample"): 1,
    ("services/skill/rated_thresholds.py", "prepare_ratings"): 2,
    ("services/skill/rated_thresholds.py", "resolve_rated_crossing"): 2,
    ("services/station_rating.py", "derive_discharge"): 2,
    ("services/station_rating.py", "parse_rating_csv"): 1,
    ("services/station_rating.py", "point_count"): 2,
    ("services/station_rating.py", "stage_range"): 2,
    ("store/rated_threshold_codec.py", "curve_from_snapshot"): 1,
}


def scan_source(source: str) -> Counter[str]:
    """Conversion-site uses per enclosing function in `source`.

    Import aliases are resolved (`import x as y`), so renaming a converter or a
    wrapper does not hide a use; `.convert`, `.inverse`, `.stages` and
    `.from_curve` count on any expression; `RatingConverter` annotations count on
    every parameter kind (including `*args` and `**kwargs`). A name imported under
    several originals (in different functions) matches if ANY of them is a
    conversion name.

    This is a heuristic tripwire, not a proof. It does not follow values: a
    converter handed in untyped, `getattr(c, "convert")`, `functools.partial`,
    re-exports through another module's namespace (`mod.convert_provisional_level`
    is caught, `from mod import *` is not) and anything built with `exec` escape
    it. Review catches those; this test catches the common drift (a new direct use)
    and pins how many uses each classified function has."""
    tree = ast.parse(source)
    aliases: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom | ast.Import):
            for name in node.names:
                aliases.setdefault(name.asname or name.name.split(".")[0], set()).add(
                    name.name
                )
    found: Counter[str] = Counter()

    def originals(name: str) -> set[str]:
        return aliases.get(name, set()) | {name}

    def annotated(annotation: ast.expr | None) -> bool:
        return annotation is not None and any(
            isinstance(n, ast.Name)
            and "RatingConverter" in originals(n.id)
            or isinstance(n, ast.Constant)
            and isinstance(n.value, str)
            and "RatingConverter" in n.value
            for n in ast.walk(annotation)
        )

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            scope = (*scope, node.name)
            args = node.args
            every = (
                *args.posonlyargs,
                *args.args,
                *args.kwonlyargs,
                *([args.vararg] if args.vararg else []),
                *([args.kwarg] if args.kwarg else []),
            )
            found.update(".".join(scope) for arg in every if annotated(arg.annotation))
        elif isinstance(node, ast.ClassDef):
            scope = (*scope, node.name)
        here = ".".join(scope) or "<module>"
        if isinstance(node, ast.Attribute) and node.attr in ATTRIBUTES:
            found[here] += 1
        if isinstance(node, ast.Call):
            func = node.func
            names = (
                originals(func.id)
                if isinstance(func, ast.Name)
                else {func.attr}
                if isinstance(func, ast.Attribute)
                else set()
            )
            if names & CALLS:
                found[here] += 1
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, ())
    return found


def scanned_sites() -> Counter[tuple[str, str]]:
    root = SRC / "sapphire_flow"
    found: Counter[tuple[str, str]] = Counter()
    for path in sorted(root.rglob("*.py")):
        for function, count in scan_source(path.read_text()).items():
            found[(path.relative_to(root).as_posix(), function)] = count
    return found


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
        assert set(scanned) - set(SITES) == set(), "unclassified conversion site"
        assert set(SITES) - set(scanned) == set(), "listed site no longer exists"

    def test_number_of_uses_per_function_is_pinned(self) -> None:
        assert set(PINNED_USES) == set(SITES)
        assert dict(scanned_sites()) == PINNED_USES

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
            "def back(converter, q):\n    return converter.inverse(q)\n",
            "def wrapper(level, curve):\n"
            "    return convert_provisional_level(level, curve)\n",
            "from m import convert_provisional_level as rate\n"
            "def renamed(level, curve):\n    return rate(level, curve)\n",
            "def takes(converter: RatingConverter) -> None:\n    return None\n",
            "from m import RatingConverter as RC\n"
            "def aliased(converter: RC) -> None:\n    return None\n",
            "def star(*converters: RatingConverter) -> None:\n    return None\n",
            'def quoted(c: "RatingConverter") -> None:\n    return None\n',
            "def kw(**converters: RatingConverter) -> None:\n    return None\n",
        ],
    )
    def test_scanner_flags_injected_unlisted_site(self, source: str) -> None:
        injected = {
            ("services/injected.py", function) for function in scan_source(source)
        }
        assert injected
        assert (set(scanned_sites()) | injected) - set(SITES) == injected

    def test_a_local_alias_overwritten_by_another_functions_import_is_still_caught(
        self,
    ) -> None:
        source = (
            "def first(level, curve):\n"
            "    from m import convert_provisional_level as rate\n"
            "    return rate(level, curve)\n"
            "def second(x):\n"
            "    from n import str as rate\n"
            "    return rate(x)\n"
        )
        assert scan_source(source)["first"] == 1

    def test_scanner_counts_every_use_in_a_function(self) -> None:
        source = "def two(c, d):\n    return c.convert(1), d.convert(2)\n"
        assert scan_source(source) == Counter({"two": 2})

    def test_scanner_flags_a_method_site_by_qualified_name(self) -> None:
        source = "class A:\n    def m(self, c):\n        return c.convert(1)\n"
        assert set(scan_source(source)) == {"A.m"}
