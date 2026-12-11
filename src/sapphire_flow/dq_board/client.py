from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from sapphire_flow.dq_board.settings import BoardSettings


@dataclass(frozen=True, kw_only=True, slots=True)
class OverviewResult:
    payload: dict[str, Any] | None  # None means 304: keep the cached body
    etag: str | None


class OverviewClient(Protocol):
    def fetch(self, etag: str | None) -> OverviewResult: ...


class HttpOverviewClient:
    def __init__(self, settings: BoardSettings) -> None:
        self._settings = settings

    def fetch(self, etag: str | None) -> OverviewResult:
        s = self._settings
        headers = {"Authorization": f"Bearer {s.api_token}"}
        if etag:
            headers["If-None-Match"] = etag
        resp = httpx.get(
            f"{s.api_base_url}/api/v1/networks/{s.network}/overview",
            params={"view": "summary"},
            headers=headers,
            timeout=30.0,
        )
        if resp.status_code == 304:
            return OverviewResult(payload=None, etag=etag)
        resp.raise_for_status()
        return OverviewResult(payload=resp.json(), etag=resp.headers.get("ETag"))
