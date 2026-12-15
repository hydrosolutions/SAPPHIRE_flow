"""Lint the committed Keycloak realm file (sign-in plan R6, M3).

  uv run python scripts/idp_realm_lint.py [REALM.json] [--require-mfa]

Exit 1 with one line per problem. Realm import only applies to a realm that does not
exist yet, so this guards the FILE; drift in a live realm is checked on upgrade.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

DASHBOARD = "sapphire-dashboard"
REALM_FILE = Path(__file__).resolve().parents[1] / "config/keycloak/sapphire-realm.json"
REQUIRED_MAPPERS = {
    "oidc-audience-mapper": ("access.token.claim", "true"),
    "oidc-hardcoded-claim-mapper": ("claim.name", "nbf"),
}


def _scope_names(obj: dict[str, Any]) -> list[str]:
    keys = (
        "defaultClientScopes",
        "optionalClientScopes",
        "defaultDefaultClientScopes",
        "defaultOptionalClientScopes",
    )
    return [scope for key in keys for scope in obj.get(key, [])]


def _lint_dashboard(client: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if client.get("publicClient") is not True:
        problems.append("dashboard client must be public (PKCE, no client secret)")
    for flag in (
        "directAccessGrantsEnabled",
        "implicitFlowEnabled",
        "serviceAccountsEnabled",
    ):
        if client.get(flag):
            problems.append(f"dashboard client must not set {flag}")
    if client.get("attributes", {}).get("pkce.code.challenge.method") != "S256":
        problems.append("dashboard client must require PKCE S256")
    for key in ("redirectUris", "webOrigins"):
        values = client.get(key, [])
        if not values:
            problems.append(f"dashboard {key} must be set exactly")
        problems += [f"wildcard in dashboard {key}: {v}" for v in values if "*" in v]
    if "*" in client.get("attributes", {}).get("post.logout.redirect.uris", ""):
        problems.append("wildcard in post.logout.redirect.uris")
    mappers = client.get("protocolMappers", [])
    for provider, (key, value) in REQUIRED_MAPPERS.items():
        if not any(
            m.get("protocolMapper") == provider
            and m.get("config", {}).get(key) == value
            for m in mappers
        ):
            problems.append(
                f"dashboard client lacks the {provider} mapper ({key}={value})"
            )
    return problems


def lint(realm: dict[str, Any], *, require_mfa: bool = False) -> list[str]:
    problems: list[str] = []
    clients = realm.get("clients", [])
    ids = [c.get("clientId") for c in clients]
    if ids.count(DASHBOARD) != 1:
        problems.append(f"realm must define exactly one {DASHBOARD} client")
    for client in clients:
        cid = client.get("clientId")
        if cid != DASHBOARD and client.get("enabled", True):
            problems.append(f"client {cid} is enabled: only {DASHBOARD} may be")
        if cid != DASHBOARD and (
            client.get("directAccessGrantsEnabled") or client.get("implicitFlowEnabled")
        ):
            problems.append(
                f"disabled client {cid} still allows password or implicit flow"
            )
        if cid == DASHBOARD:
            problems += _lint_dashboard(client)
    scopes = _scope_names(realm) + [s for c in clients for s in _scope_names(c)]
    if "offline_access" in scopes:
        problems.append("offline_access scope is granted (long-lived refresh tokens)")
    if realm.get("sslRequired") != "all":
        problems.append("sslRequired must be 'all'")
    if realm.get("registrationAllowed"):
        problems.append("self-registration must be off")
    if not 0 < realm.get("accessTokenLifespan", 0) <= 600:
        problems.append("accessTokenLifespan must be 1..600 seconds")
    if not (realm.get("adminEventsEnabled") and realm.get("eventsEnabled")):
        problems.append("events and admin events must be on")
    if not realm.get("bruteForceProtected"):
        problems.append("brute-force protection must be on")
    if realm.get("users") or realm.get("secret") or "credentials" in json.dumps(realm):
        problems.append("realm file must carry no users, secrets or credentials")
    if require_mfa:
        flows = json.dumps(realm.get("authenticationFlows", []))
        if (
            "conditional-level-of-authentication" not in flows
            or "otp-form" not in flows
        ):
            problems.append(
                "MFA required: realm has no password+OTP level-of-authentication flow"
            )
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("realm", nargs="?", type=Path, default=REALM_FILE)
    parser.add_argument("--require-mfa", action="store_true")
    args = parser.parse_args()
    problems = lint(json.loads(args.realm.read_text()), require_mfa=args.require_mfa)
    for problem in problems:
        print(f"realm lint: {problem}", file=sys.stderr)
    if problems:
        sys.exit(1)
    print(f"realm lint: {args.realm} ok")


if __name__ == "__main__":
    main()
