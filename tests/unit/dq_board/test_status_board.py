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
        th = [{"parameter": "discharge", "value": 0.5, "danger_level": "w"}]
        # water level 1.0 exceeds 0.5 but the threshold is for discharge
        row = classify_station(item(wl=obs(1.0), q=obs(0.1), thresholds=th), NOW, CUT)
        assert row.colour is Colour.GREEN
        row = classify_station(item(q=obs(1.0), thresholds=th), NOW, CUT)
        assert row.colour is Colour.YELLOW

    def test_red_wins_over_yellow(self) -> None:
        th = [{"parameter": "water_level", "value": 0.5, "danger_level": "w"}]
        row = classify_station(
            item(q=obs(None, newer_failed=None), thresholds=th), NOW, CUT
        )
        assert row.colour is Colour.RED


def check(
    difference: float | None = 0.2,
    age_days: float = 1,
    state: str = "explained",
) -> dict[str, Any]:
    return {
        "latest_manual_at": (NOW - timedelta(days=age_days)).isoformat(),
        "difference_m": difference,
        "pair_gap_minutes": 5.0,
        "datum_state": state,
    }


class TestManualGaugeRow:
    def row(self, manual: dict[str, Any] | None, **kw: Any) -> Any:
        it = item(**kw)
        if manual is not None:
            it["manual_gauge_check"] = manual
        return classify_station(it, NOW, CUT)

    def test_above_limit_is_yellow_with_reason(self) -> None:
        row = self.row(check(-0.2))
        assert row.colour is Colour.YELLOW
        assert "sensor differs from manual gauge by 0.20 m" in row.reason
        assert "zero points" not in row.reason

    def test_exactly_at_limit_is_green(self) -> None:
        assert self.row(check(0.10)).colour is Colour.GREEN

    def test_configurable_limit(self) -> None:
        row = classify_station(
            {**item(), "manual_gauge_check": check(0.2)}, NOW, CUT, 0.5
        )
        assert row.colour is Colour.GREEN

    def test_old_manual_reading_shows_no_row(self) -> None:
        assert self.row(check(0.5, age_days=8)).colour is Colour.GREEN

    def test_absent_field_or_no_pair_shows_no_row(self) -> None:
        assert self.row(None).colour is Colour.GREEN
        assert self.row(check(None)).colour is Colour.GREEN

    def test_unexplained_zero_points_mentioned_only_over_limit(self) -> None:
        assert self.row(check(0.05, state="unexplained")).colour is Colour.GREEN
        assert (
            "zero points not confirmed"
            in self.row(check(0.2, state="unexplained")).reason
        )

    def test_never_overrides_red(self) -> None:
        row = self.row(check(0.5), wl=obs(None, newer_failed=None))
        assert row.colour is Colour.RED
        assert "manual" not in row.reason


class FakeClient:
    def __init__(self, fail: Exception | bool = False, payload: Any = None) -> None:
        self.payload = payload
        self.etags: list[str | None] = []
        self.fail = fail

    def fetch(self, etag: str | None) -> OverviewResult:
        self.etags.append(etag)
        if isinstance(self.fail, Exception):
            raise self.fail
        if self.fail:
            raise httpx.ConnectError("down")
        if etag == "v1":
            return OverviewResult(payload=None, etag=etag)
        return OverviewResult(
            payload=self.payload or {"generated_at": "t", "items": [item()]},
            etag="v1",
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


def _status_error(code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "http://x")
    return httpx.HTTPStatusError("e", request=req, response=httpx.Response(code))


class TestFailureModes:
    @pytest.mark.parametrize("code", [401, 500, 503])
    def test_api_http_errors_map_to_503(self, code: int) -> None:
        assert (
            make(FakeClient(fail=_status_error(code))).get("/board").status_code == 503
        )

    def test_bad_json_maps_to_503(self) -> None:
        assert (
            make(FakeClient(fail=ValueError("bad json"))).get("/board").status_code
            == 503
        )

    def test_payload_missing_parameter_maps_to_503(self) -> None:
        bad = {
            "generated_at": "t",
            "items": [{"code": "A", "name": "n", "thresholds": []}],
        }
        assert make(FakeClient(payload=bad)).get("/board").status_code == 503

    def test_station_name_is_html_escaped(self) -> None:
        it = item()
        it["name"] = "<script>x</script>"
        html = (
            make(FakeClient(payload={"generated_at": "t", "items": [it]}))
            .get("/board")
            .text
        )
        assert "<script>x" not in html and "&lt;script&gt;" in html


class TestMoreRules:
    def test_newer_failed_with_fresh_sample_is_red(self) -> None:
        row = classify_station(item(wl=obs(1.0, newer_failed=True)), NOW, CUT)
        assert row.colour is Colour.RED and "newer failed" in row.reason

    def test_value_at_threshold_is_not_above(self) -> None:
        th = [{"parameter": "water_level", "value": 1.0, "danger_level": "watch"}]
        assert classify_station(item(thresholds=th), NOW, CUT).colour is Colour.GREEN

    def test_reason_names_level_and_value(self) -> None:
        th = [{"parameter": "water_level", "value": 0.5, "danger_level": "watch"}]
        assert (
            "'watch' level (0.5)"
            in classify_station(item(thresholds=th), NOW, CUT).reason
        )


def test_settings_reject_nonpositive_cutoff() -> None:
    with pytest.raises(ValueError, match="positive"):
        BoardSettings(
            api_base_url="x", api_token="t", network="n", overnight_cutoff_hours=0
        )


def _imports(path: Path) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            out += [(a.name, 0) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            out.append((base, node.level))
            out += [(f"{base}.{a.name}", node.level) for a in node.names]
    return out


def test_import_boundary() -> None:
    src = Path(__file__).parents[3] / "src" / "sapphire_flow"
    tool = src / "dq_board"
    for path in src.rglob("*.py"):
        if tool in path.parents:
            for name, level in _imports(path):
                assert level == 0, path
                assert not name.startswith("sapphire_flow") or name.startswith(
                    "sapphire_flow.dq_board"
                ), path
        else:
            for name, _ in _imports(path):
                assert not name.startswith("sapphire_flow.dq_board"), path


def test_settings_reject_empty_token() -> None:
    import pytest

    from sapphire_flow.dq_board.settings import BoardSettings

    with pytest.raises(ValueError, match="api_token"):
        BoardSettings.from_env(
            {"DQ_API_BASE_URL": "http://x", "DQ_API_TOKEN": "", "DQ_NETWORK": "n"}
        )


class TestSignIn:
    def _page(self, **kw: Any) -> str:
        s = BoardSettings(api_base_url="http://x", api_token="t", network="n", **kw)
        return TestClient(create_app(s, client=None)).get("/").text  # type: ignore[arg-type]

    def test_absent_by_default(self) -> None:
        page = self._page()
        assert 'id="who"' not in page and "oidc_tx" not in page

    def test_configured_page_carries_pkce_flow_and_memory_only_tokens(self) -> None:
        page = self._page(
            signin_issuer="https://idp.example/realms/sapphire",
            signin_api_base_url="https://api.example",
        )
        assert "https://idp.example/realms/sapphire" in page
        assert "S256" in page and "code_verifier" in page
        assert "localStorage" not in page
        assert "'POST'" not in page.replace(
            "method:'POST',body:new URLSearchParams", ""
        )

    def test_issuer_and_api_must_be_set_together(self) -> None:
        with pytest.raises(ValueError, match="together"):
            BoardSettings(
                api_base_url="http://x",
                api_token="t",
                network="n",
                signin_issuer="https://idp.example/realms/sapphire",
            )
