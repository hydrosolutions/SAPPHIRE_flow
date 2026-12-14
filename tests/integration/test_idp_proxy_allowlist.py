"""Local human sign-in M2 (R2): the REAL Caddyfile in front of an echo upstream.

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
_HOST = "idp.test"
_PORT = 8443

ALLOWED = [
    "/realms/sapphire/.well-known/openid-configuration",
    "/realms/sapphire/protocol/openid-connect/certs",
    "/realms/sapphire/protocol/openid-connect/auth?client_id=x",
    "/realms/sapphire/protocol/openid-connect/token",
    "/realms/sapphire/login-actions/authenticate?x=1",
    "/resources/abc/login/keycloak.v2/css/styles.css",
]
BLOCKED = [
    "/",
    "/admin/master/console/",
    "/admin/realms",
    "/realms/master/.well-known/openid-configuration",
    "/realms/master/protocol/openid-connect/token",
    "/realms/sapphire",
    "/realms/sapphire/account/",
    "/realms/sapphire/clients-registrations/openid-connect",
    "/realms/sapphire/protocol/saml",
    "/health",
    "/health/ready",
    "/metrics",
    "/js/keycloak.js",
    "/resources/../admin/master/console/",
    "/resources/%2e%2e/admin/master/console/",
    "/resources/x/..%2f..%2fadmin/master/console/",
    "/realms/sapphire/protocol/openid-connect/../../../master/",
    "/realms/sapphire/.well-known/..%2f..%2fmaster",
    "//admin/master/console/",
    "/REALMS/sapphire/account",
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
            *("--network-alias", "keycloak", image),
            *("caddy", "respond", "--listen", ":8080", "--body", "UPSTREAM"),
        )
        _docker(
            *("run", "-d", "--name", proxy, "--network", network),
            *("-p", f"127.0.0.1::{_PORT}"),
            *("-e", f"KEYCLOAK_HOST={_HOST}", "-e", f"KEYCLOAK_PORT={_PORT}"),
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


class TestIdpProxyAllowlist:
    @pytest.mark.parametrize("path", ALLOWED)
    def test_login_paths_reach_the_upstream(self, proxy_port: int, path: str) -> None:
        assert _get(proxy_port, path) == (200, "UPSTREAM")

    @pytest.mark.parametrize("path", BLOCKED)
    def test_everything_else_is_a_404_from_the_proxy(
        self, proxy_port: int, path: str
    ) -> None:
        status, body = _get(proxy_port, path)
        assert status == 404
        assert "UPSTREAM" not in body

    def test_response_carries_no_default_site_csp(self, proxy_port: int) -> None:
        head, _ = _request(proxy_port, "/realms/sapphire/.well-known/x")
        assert b"content-security-policy" not in head.lower()
