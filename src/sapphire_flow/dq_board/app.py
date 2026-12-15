from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from html import escape
from typing import Any

import httpx
import structlog
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from sapphire_flow.dq_board.client import HttpOverviewClient, OverviewClient
from sapphire_flow.dq_board.settings import BoardSettings
from sapphire_flow.dq_board.signin import signin_html
from sapphire_flow.dq_board.status import Colour, StationRow, classify_network

log = structlog.get_logger()

_SHELL = """<!doctype html><html><head><meta charset="utf-8">
<title>Station status board</title>
<style>body{font-family:sans-serif}td,th{padding:4px 10px;text-align:left}
.RED{background:#f4b6b6}.YELLOW{background:#f7e19c}.GREEN{background:#bfe3bf}</style>
</head><body><h1>Station status board</h1>
__WHO__<div id="board">Loading station status (this can take a few seconds)...</div>
<script>const b=document.getElementById('board');
fetch('/board').then(r=>r.text()).then(t=>{b.innerHTML=t})
.catch(()=>{b.textContent='Could not load the board.'})</script>
__SIGNIN__</body></html>"""


def render_rows(rows: list[StationRow], generated_at: str) -> str:
    body = "".join(
        f'<tr class="{r.colour.name}"><td>{r.colour.name.lower()}</td>'
        f"<td>{escape(r.code)}</td><td>{escape(r.name)}</td>"
        f"<td>{escape(r.reason)}</td></tr>"
        for r in rows
    )
    return (
        f"<p>Data as of {escape(generated_at)}</p><table>"
        "<tr><th>Status</th><th>Code</th><th>Station</th><th>Reason</th></tr>"
        f"{body}</table>"
    )


def create_app(
    settings: BoardSettings,
    client: OverviewClient | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    app = FastAPI(title="SAPPHIRE data-quality board")
    api = client or HttpOverviewClient(settings)
    cache: dict[str, Any] = {"etag": None, "payload": None}
    cutoff = timedelta(hours=settings.overnight_cutoff_hours)

    who, signin_script = signin_html(settings)
    shell = _SHELL.replace("__WHO__", who).replace("__SIGNIN__", signin_script)

    def index() -> str:
        return shell

    def board() -> HTMLResponse:
        try:
            result = api.fetch(cache["etag"])
            if result.payload is not None:
                rows = classify_network(
                    result.payload, clock(), cutoff, settings.manual_diff_limit_m
                )
                cache.update(etag=result.etag, payload=result.payload)
            else:
                rows = classify_network(
                    cache["payload"], clock(), cutoff, settings.manual_diff_limit_m
                )
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            log.error("dq_board_api_unavailable", error=type(exc).__name__)
            return HTMLResponse("<p>Status data is unavailable.</p>", status_code=503)
        return HTMLResponse(render_rows(rows, str(cache["payload"]["generated_at"])))

    app.add_api_route("/", index, response_class=HTMLResponse)
    app.add_api_route("/board", board, response_class=HTMLResponse)
    return app


def main() -> FastAPI:
    return create_app(BoardSettings.from_env())


__all__ = ["Colour", "create_app", "main"]
