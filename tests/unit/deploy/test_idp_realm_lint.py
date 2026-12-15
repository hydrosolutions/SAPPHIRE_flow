"""Local human sign-in M3 (R6): realm-file lint."""

from __future__ import annotations

import copy
import importlib.util
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

_Realm = dict[str, Any]
_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "idp_realm_lint", _ROOT / "scripts/idp_realm_lint.py"
)
assert _spec and _spec.loader
_lint_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_lint_mod)
lint = _lint_mod.lint


def _realm() -> _Realm:
    return json.loads((_ROOT / "config/keycloak/sapphire-realm.json").read_text())


def _dashboard(realm: _Realm) -> _Realm:
    return next(c for c in realm["clients"] if c["clientId"] == "sapphire-dashboard")


class TestCommittedRealm:
    def test_passes_the_lint(self) -> None:
        assert lint(_realm()) == []

    def test_mfa_flow_is_not_committed_yet(self) -> None:
        assert any("MFA" in p for p in lint(_realm(), require_mfa=True))


_Mutation = Callable[[_Realm], object]

_BAD: dict[str, tuple[_Mutation, str]] = {
    "extra enabled client": (
        lambda r: r["clients"].append({"clientId": "test", "enabled": True}),
        "client test is enabled",
    ),
    "admin-cli enabled": (
        lambda r: r["clients"][0].update(enabled=True),
        "admin-cli is enabled",
    ),
    "admin-cli password grant": (
        lambda r: r["clients"][0].update(directAccessGrantsEnabled=True),
        "password or implicit",
    ),
    "wildcard redirect": (
        lambda r: _dashboard(r).update(redirectUris=["https://x/*"]),
        "wildcard",
    ),
    "wildcard origin": (lambda r: _dashboard(r).update(webOrigins=["*"]), "wildcard"),
    "direct access": (
        lambda r: _dashboard(r).update(directAccessGrantsEnabled=True),
        "directAccess",
    ),
    "implicit": (lambda r: _dashboard(r).update(implicitFlowEnabled=True), "implicit"),
    "confidential": (lambda r: _dashboard(r).update(publicClient=False), "public"),
    "no pkce": (
        lambda r: _dashboard(r)["attributes"].pop("pkce.code.challenge.method"),
        "PKCE",
    ),
    "no audience mapper": (
        lambda r: _dashboard(r)["protocolMappers"].pop(0),
        "audience",
    ),
    "offline_access": (
        lambda r: _dashboard(r)["defaultClientScopes"].append("offline_access"),
        "offline_access",
    ),
    "ssl": (lambda r: r.update(sslRequired="external"), "sslRequired"),
    "admin events off": (lambda r: r.update(adminEventsEnabled=False), "admin events"),
    "users in file": (lambda r: r.update(users=[{"username": "x"}]), "no users"),
}


class TestLintRejects:
    @pytest.mark.parametrize("case", sorted(_BAD))
    def test_flags_the_problem(self, case: str) -> None:
        mutate, fragment = _BAD[case]
        realm = copy.deepcopy(_realm())
        mutate(realm)
        assert any(fragment in p for p in lint(realm))

    def test_allows_other_clients_when_disabled(self) -> None:
        realm = _realm()
        realm["clients"].append({"clientId": "account", "enabled": False})
        assert lint(realm) == []
