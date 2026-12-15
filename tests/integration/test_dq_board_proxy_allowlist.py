"""Board HTTPS host: the REAL Caddyfile in front of an echo upstream.

The upstream answers 200 "UPSTREAM" to anything, so a request that returns it was
proxied. Only the realm paths a login needs may reach it; the admin console, master
realm, account console, client registration, health, metrics and traversal tricks
must all get 404 from the proxy itself.
"""

from __future__ import annotations

import re
import socket
import ssl
import subprocess
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml

if TYPE_CHECKING:
    from collections.abc import Iterator

_ROOT = Path(__file__).resolve().parents[2]
_HOST = "board.test"
_PORT = 9443

ALLOWED = ["/", "/board", "/?code=abc&state=xyz", "/board?x=1"]
BLOCKED = [
    "/api/v1/health",
    "/board/",
    "/boards",
    "/admin",
    "/metrics",
    "/board/../admin",
]


def _docker(*args: str, check: bool = True) -> str:
    result = subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=check,
        timeout=120,
    )
    return result.stdout.strip()


def _caddy_image() -> str:
    compose = yaml.safe_load((_ROOT / "docker-compose.yml").read_text())
    return str(compose["services"]["caddy"]["image"])


def _request(port: int, path: str) -> tuple[bytes, bytes]:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with (
        socket.create_connection(("127.0.0.1", port), timeout=10) as raw,
        context.wrap_socket(raw, server_hostname=_HOST) as tls,
    ):
        request = f"GET {path} HTTP/1.1\r\nHost: {_HOST}:{_PORT}\r\n"
        tls.sendall((request + "Connection: close\r\n\r\n").encode())
        data = b""
        while chunk := tls.recv(65536):
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    return head, body


def _get(port: int, path: str) -> tuple[int, str]:
    head, body = _request(port, path)
    match = re.match(rb"HTTP/1\.1 (\d+)", head)
    assert match is not None, head
    return int(match.group(1)), body.decode(errors="replace")


@pytest.fixture(scope="module")
def proxy_port() -> Iterator[int]:
    image = _caddy_image()
    tag = uuid.uuid4().hex[:8]
    network = f"idp-allowlist-{tag}"
    upstream = f"idp-upstream-{tag}"
    proxy = f"idp-proxy-{tag}"
    _docker("network", "create", network)
    try:
        _docker(
            *("run", "-d", "--name", upstream, "--network", network),
            *("--network-alias", "dq-board", image),
            *("caddy", "respond", "--listen", ":8001", "--body", "UPSTREAM"),
        )
        _docker(
            *("run", "-d", "--name", proxy, "--network", network),
            *("-p", f"127.0.0.1::{_PORT}"),
            *("-e", f"DQ_BOARD_HOST={_HOST}", "-e", f"DQ_BOARD_PORT={_PORT}"),
            *("-v", f"{_ROOT / 'Caddyfile'}:/etc/caddy/Caddyfile:ro", image),
        )
        mapping = _docker("port", proxy, str(_PORT)).splitlines()[0]
        port = int(mapping.rsplit(":", 1)[1])
        for _ in range(60):
            try:
                _get(port, "/")
                break
            except OSError:
                time.sleep(0.5)
        yield port
    finally:
        _docker("rm", "-f", proxy, upstream, check=False)
        _docker("network", "rm", network, check=False)


def _non_get(port: int, method: str) -> int:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with (
        socket.create_connection(("127.0.0.1", port), timeout=10) as raw,
        context.wrap_socket(raw, server_hostname=_HOST) as tls,
    ):
        request = (
            f"{method} / HTTP/1.1\r\nHost: {_HOST}:{_PORT}\r\nContent-Length: 0\r\n"
        )
        tls.sendall((request + "Connection: close\r\n\r\n").encode())
        data = b""
        while chunk := tls.recv(65536):
            data += chunk
    match = re.match(rb"HTTP/1\.1 (\d+)", data)
    assert match is not None, data
    return int(match.group(1))


class TestBoardProxyAllowlist:
    @pytest.mark.parametrize("path", ALLOWED)
    def test_the_two_board_routes_reach_the_upstream(
        self, proxy_port: int, path: str
    ) -> None:
        assert _get(proxy_port, path) == (200, "UPSTREAM")

    @pytest.mark.parametrize("path", BLOCKED)
    def test_everything_else_is_a_404_from_the_proxy(
        self, proxy_port: int, path: str
    ) -> None:
        status, body = _get(proxy_port, path)
        assert status == 404
        assert "UPSTREAM" not in body

    @pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
    def test_only_get_is_allowed(self, proxy_port: int, method: str) -> None:
        assert _non_get(proxy_port, method) == 404

    def test_response_carries_no_default_site_csp(self, proxy_port: int) -> None:
        head, _ = _request(proxy_port, "/")
        assert b"content-security-policy" not in head.lower()


class TestBoardBlockIsInertAtTheDefault:
    def test_a_real_host_name_is_not_served_without_configuration(self) -> None:
        image = _caddy_image()
        tag = uuid.uuid4().hex[:8]
        name = f"board-inert-{tag}"
        _docker(
            *("run", "-d", "--name", name, "-p", "127.0.0.1::443"),
            *("-v", f"{_ROOT / 'Caddyfile'}:/etc/caddy/Caddyfile:ro", image),
        )
        try:
            port = int(_docker("port", name, "443").splitlines()[0].rsplit(":", 1)[1])
            for _ in range(60):
                try:
                    _get(port, "/")
                    break
                except (OSError, ssl.SSLError):
                    time.sleep(0.5)
            with pytest.raises(ssl.SSLError):
                _get(port, "/")
        finally:
            _docker("rm", "-f", name, check=False)
