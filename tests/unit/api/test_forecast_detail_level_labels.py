"""Plan 2026-12-19 M7: level labels on the forecast detail page."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sapphire_flow.api import templates
from sapphire_flow.api.forecast_level import (
    ForecastLevelReader,
    LevelCorrectionInfoResponse,
    LevelForecastResponse,
    LevelPointResponse,
    LevelTableResponse,
)
from sapphire_flow.api.routes.forecasts import level_block
from sapphire_flow.types.enums import LevelForecastMode
from tests.unit.api._level_render_ctx import T1, T2, base_context

GOLDEN = Path(__file__).parent / "golden" / "forecast_detail_no_level.html"


def normalise(html: str) -> str:
    # The golden file passes repo whitespace hooks; compare modulo trailing blanks.
    return "\n".join(line.rstrip() for line in html.strip().splitlines())


def render(level: LevelForecastResponse | None) -> str:
    ctx = {**base_context(), "level": level}
    return templates.env.get_template("forecasts/detail.html").render(ctx)


def point(status: str, level_m: float | None = 1.5, **kw: Any) -> LevelPointResponse:
    return LevelPointResponse(level_m=level_m, status=status, **kw)  # pyright: ignore[reportArgumentType]


def block(
    points: list[LevelPointResponse], *, extrapolated: bool = False, **kw: Any
) -> LevelForecastResponse:
    base: dict[str, Any] = {
        "availability": "available",
        "extrapolated": extrapolated,
        "table": LevelTableResponse(
            id="tbl-7", version=3, valid_from=T1, valid_to=None
        ),
        "gauge_offset_m": 0.0,
        "extrapolation_above_top_m": 50.0,
        "extrapolation_below_bottom_discharge_fraction": 0.5,
        "valid_times": [T1, T2][: len(points)],
        "levels": {"0.5": points},
    }
    return LevelForecastResponse(**{**base, **kw})


def unavailable(reason: str, notice: str | None = None) -> LevelForecastResponse:
    return LevelForecastResponse(
        availability="unavailable",
        unavailable_reason=reason,  # pyright: ignore[reportArgumentType]
        notice=notice,
        extrapolation_above_top_m=50.0,
        extrapolation_below_bottom_discharge_fraction=0.5,
    )


def table_html(html: str) -> str:
    return html.split('id="level-table"', 1)[1].split("</table>", 1)[0]


class TestBlockAbsent:
    def test_page_is_byte_identical_to_the_pre_change_page(self) -> None:
        assert normalise(render(None)) == normalise(GOLDEN.read_text())

    def test_no_view_control_or_level_markup(self) -> None:
        html = render(None)
        assert "level-view-control" not in html
        assert "level-section" not in html
        assert "discharge-view" not in html


class TestNoticeAndViewControl:
    def test_notice_rendered_once_with_descriptor(self) -> None:
        html = render(block([point("in_range"), point("in_range", 1.7)]))
        assert html.count('id="level-notice"') == 1
        for fragment in (
            "daily mean discharge",
            "sensor scale",
            "not corrected yet",
            "tbl-7",
            "version 3",
            "50.0 m above the table top",
        ):
            assert fragment in html
        # the thresholds panel carries its own notice; the descriptor states it once
        assert html.split("level-thresholds")[0].count("Not for warning decisions") == 1

    def test_three_way_control_defaults_to_both(self) -> None:
        html = render(block([point("in_range")]))
        for value in ("level", "discharge", "both"):
            assert f'name="level-view" value="{value}"' in html
        assert 'value="both" checked' in html
        assert 'id="discharge-view"' in html
        assert 'role="radiogroup"' in html

    def test_table_has_caption_and_header_scopes(self) -> None:
        table = table_html(render(block([point("in_range")])))
        assert "<caption>" in table
        assert 'scope="col"' in table
        assert 'scope="row"' in table

    def test_in_range_has_no_warning_badges(self) -> None:
        html = render(block([point("in_range", 1.234)]))
        assert "1.23 m" in table_html(html)
        assert "EXTRAPOLATED" not in table_html(html)
        assert "level-extrapolated-banner" not in html


class TestPerValueBadges:
    def test_extrapolated_above_shows_banner_and_text(self) -> None:
        html = render(
            block(
                [point("extrapolated_above", 9.0, metres_above_table_top=0.4)],
                extrapolated=True,
            )
        )
        assert 'role="alert" id="level-extrapolated-banner"' in html
        assert "EXTRAPOLATED +0.40 m above table top" in table_html(html)
        assert "level-cell-extrapolated" in table_html(html)

    def test_extrapolated_below_is_text_labelled(self) -> None:
        html = render(block([point("extrapolated_below", 0.1)], extrapolated=True))
        assert "EXTRAPOLATED below table bottom" in table_html(html)

    def test_beyond_limit_has_no_level_and_says_why(self) -> None:
        cell = table_html(render(block([point("beyond_limit", None)])))
        assert "no level: outside the configured range" in cell
        assert "None" not in cell

    def test_above_paired_range_badge(self) -> None:
        html = render(block([point("in_range", above_paired_range=True)]))
        assert "ABOVE PAIRED RANGE" in table_html(html)

    def test_correction_information_only(self) -> None:
        correction = LevelCorrectionInfoResponse(
            id="corr-9",
            method="constant",
            offset_m=0.12,
            checked_range_top_m=3.5,
            confirmed_at=T1,
        )
        html = render(block([point("in_range")], correction=correction))
        assert "corr-9" in html
        assert "INFORMATION ONLY" in html
        assert "checked up to 3.50 m" in html

    def test_no_correction_caption(self) -> None:
        assert "No confirmed correction in force" in render(block([point("in_range")]))

    @pytest.mark.parametrize(
        ("status", "text"),
        [
            ("ambiguous_plateau", "ambiguous"),
            ("table_expired", "table expired"),
            ("not_convertible", "not convertible"),
            ("member_not_available", "level not available for member forecasts"),
        ],
    )
    def test_no_level_statuses_are_labelled(self, status: str, text: str) -> None:
        assert text in table_html(render(block([point(status, None)])))


class TestUnavailable:
    def test_member_forecast_notice(self) -> None:
        html = render(
            unavailable("member_forecast", "level not available for member forecasts")
        )
        assert "level not available for member forecasts" in html
        assert "level-table" not in html
        assert 'id="level-notice"' in html

    def test_reason_text_when_no_level(self) -> None:
        html = render(unavailable("curve_changed"))
        assert "NO LEVEL" in html
        assert "changed since it was configured" in html


class TestHtmlRouteHelper:
    def testlevel_block_is_none_without_a_query_when_mode_off(self) -> None:
        reader = ForecastLevelReader(mode=LevelForecastMode.OFF, stores={}, bindings=())
        assert level_block(None, reader, "x", "standard") is None  # pyright: ignore[reportArgumentType]
