import ast
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from sapphire_flow.dq_board.app import create_app
from sapphire_flow.dq_board.client import OverviewResult
from sapphire_flow.dq_board.settings import BoardSettings
from sapphire_flow.dq_board.status import Colour, classify_station

NOW = datetime(2026, 12, 11, 6, 0, tzinfo=UTC)
CUT = timedelta(hours=12)


def obs(
    value: float | None = 1.0,
    age_h: float = 1,
    failed_at: str | None = None,
    newer_failed: bool | None = False,
) -> dict[str, Any]:
    sample = (
        None
        if value is None
        else {"timestamp": (NOW - timedelta(hours=age_h)).isoformat(), "value": value}
    )
    return {
        "latest": {"sample": sample},
        "latest_failed_at": failed_at,
        "newer_failed": newer_failed,
    }


def item(
    wl: dict[str, Any] | None = None,
    q: dict[str, Any] | None = None,
    thresholds: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "code": "A1",
        "name": "Alpha",
        "thresholds": thresholds or [],
        "water_level": wl or obs(),
        "discharge": q or obs(),
    }


class TestClassify:
    def test_green(self) -> None:
        assert classify_station(item(), NOW, CUT).colour is Colour.GREEN

    def test_no_data_is_red(self) -> None:
        row = classify_station(item(wl=obs(None, newer_failed=None)), NOW, CUT)
        assert row.colour is Colour.RED and "no data" in row.reason

    def test_stale_data_is_red(self) -> None:
        row = classify_station(item(q=obs(1.0, age_h=13)), NOW, CUT)
        assert row.colour is Colour.RED and "discharge" in row.reason

    def test_failed_qc_with_null_sample(self) -> None:
        row = classify_station(
            item(wl=obs(None, failed_at="2026-12-11T00:00:00Z", newer_failed=None)),
            NOW,
            CUT,
        )
        assert row.colour is Colour.RED and "QC" in row.reason

    def test_threshold_matches_own_parameter(self) -> None:
        th = [{"parameter": "discharge", "value": 0.5}]
        # water level 1.0 exceeds 0.5 but the threshold is for discharge
        row = classify_station(item(wl=obs(1.0), q=obs(0.1), thresholds=th), NOW, CUT)
        assert row.colour is Colour.GREEN
        row = classify_station(item(q=obs(1.0), thresholds=th), NOW, CUT)
        assert row.colour is Colour.YELLOW

    def test_red_wins_over_yellow(self) -> None:
        th = [{"parameter": "water_level", "value": 0.5}]
        row = classify_station(
            item(q=obs(None, newer_failed=None), thresholds=th), NOW, CUT
        )
        assert row.colour is Colour.RED


class FakeClient:
    def __init__(self, fail: bool = False) -> None:
        self.etags: list[str | None] = []
        self.fail = fail

    def fetch(self, etag: str | None) -> OverviewResult:
        self.etags.append(etag)
        if self.fail:
            raise httpx.ConnectError("down")
        if etag == "v1":
            return OverviewResult(payload=None, etag=etag)
        return OverviewResult(
            payload={"generated_at": "t", "items": [item()]}, etag="v1"
        )


def make(client: FakeClient) -> TestClient:
    s = BoardSettings(api_base_url="http://x", api_token="t", network="n")
    return TestClient(create_app(s, client, clock=lambda: NOW))


class TestApp:
    def test_page_shows_loading_state(self) -> None:
        assert "Loading" in make(FakeClient()).get("/").text

    def test_etag_sent_on_repeat_and_cached_body_reused(self) -> None:
        fake = FakeClient()
        c = make(fake)
        first = c.get("/board").text
        second = c.get("/board").text
        assert fake.etags == [None, "v1"] and first == second and "Alpha" in second

    def test_api_down_gives_503(self) -> None:
        assert make(FakeClient(fail=True)).get("/board").status_code == 503


def test_settings_reject_nonpositive_cutoff() -> None:
    with pytest.raises(ValueError, match="positive"):
        BoardSettings(
            api_base_url="x", api_token="t", network="n", overnight_cutoff_hours=0
        )


def test_import_boundary() -> None:
    src = Path(__file__).parents[3] / "src" / "sapphire_flow"
    tool = src / "dq_board"
    for path in src.rglob("*.py"):
        if tool in path.parents:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            assert not any(n.startswith("sapphire_flow.dq_board") for n in names), path
    for path in tool.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                "sapphire_flow"
            ):
                assert (node.module or "").startswith("sapphire_flow.dq_board"), path
