"""Keycloak admin tasks over the loopback admin port.

The browser admin console is unusable: it logs in through the public login host, where
the proxy answers 404 for the master realm (by design). These tasks use the admin REST
API on the loopback-published port; tunnel it first: ssh -L 8180:localhost:8180 <host>

  idp_admin.py --admin NAME list-users
  idp_admin.py --admin NAME create-user USERNAME      (sapphire realm)
  idp_admin.py --admin NAME set-password USERNAME
  idp_admin.py --admin NAME disable-user USERNAME
  idp_admin.py --admin NAME create-admin USERNAME     (master realm)
  idp_admin.py --admin NAME delete-user USERNAME --realm master
  idp_admin.py --admin NAME --realm master enable-admin-events
  idp_admin.py --admin NAME scratch-diff              (upgrade check)
  idp_admin.py --admin NAME list-keys                 (sapphire realm signing keys)
  idp_admin.py --admin NAME add-passive-key           (key rotation step 1)
  idp_admin.py --admin NAME activate-key KEY_ID       (step 3, after waiting over 300 s)
  idp_admin.py --admin NAME retire-key KEY_ID         (step 4, later)

Passwords come from a hidden prompt (or one stdin line when piped), never argv. The
admin password comes from --admin-password-file or a prompt. `create-user` prints the
user id: that id is the OIDC `sub` for `hydrologists create --subject`.
"""

from __future__ import annotations

import argparse
import difflib
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def _call(
    base: str, method: str, path: str, *, token: str | None = None, body: object = None
) -> tuple[int, bytes, dict[str, str]]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(  # noqa: S310
        base + path, data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def _token(base: str, admin: str, password: str) -> str:
    form = urllib.parse.urlencode(
        {
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": admin,
            "password": password,
        }
    ).encode()
    request = urllib.request.Request(  # noqa: S310
        f"{base}/realms/master/protocol/openid-connect/token", data=form
    )
    with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
        return str(json.load(response)["access_token"])


def _user_id(base: str, token: str, realm: str, username: str) -> str:
    query = urllib.parse.urlencode({"username": username, "exact": "true"})
    _, body, _ = _call(base, "GET", f"/admin/realms/{realm}/users?{query}", token=token)
    users = json.loads(body)
    if not users:
        sys.exit(f"no user {username!r} in realm {realm}")
    return str(users[0]["id"])


def _secret(prompt: str) -> str:
    """Hidden prompt on a terminal; one line from stdin when piped (never argv)."""
    return (
        getpass.getpass(prompt) if sys.stdin.isatty() else sys.stdin.readline().strip()
    )


def _new_password() -> str:
    first = _secret("new password (min 12 characters): ")
    if sys.stdin.isatty() and first != _secret("repeat: "):
        sys.exit("passwords differ")
    return first


_KEY_ACTIONS = {"list-keys", "add-passive-key", "activate-key", "retire-key"}
_NEEDS_NAME = {
    "create-user",
    "set-password",
    "disable-user",
    "create-admin",
    "delete-user",
    "activate-key",
    "retire-key",
}
_KEY_PROVIDER = "org.keycloak.keys.KeyProvider"


def _key_components(base: str, token: str, realm: str) -> list[dict[str, object]]:
    query = urllib.parse.urlencode({"type": _KEY_PROVIDER})
    _, body, _ = _call(
        base, "GET", f"/admin/realms/{realm}/components?{query}", token=token
    )
    return list(json.loads(body))


def _key_action(args: argparse.Namespace, token: str) -> None:
    realm, base = args.realm, args.base
    components = f"/admin/realms/{realm}/components"
    if args.action == "list-keys":
        for comp in _key_components(base, token, realm):
            config = comp.get("config", {})
            print(
                comp["id"],
                comp["name"],
                "priority",
                config.get("priority", ["100"])[0],
                "active",
                config.get("active", ["true"])[0],
                "enabled",
                config.get("enabled", ["true"])[0],
            )
    elif args.action == "add-passive-key":
        top = max(
            (
                int(c.get("config", {}).get("priority", ["0"])[0])  # type: ignore[union-attr]
                for c in _key_components(base, token, realm)
            ),
            default=100,
        )
        status, body, headers = _call(
            base,
            "POST",
            components,
            token=token,
            body={
                "name": f"rsa-rotated-{top + 100}",
                "providerId": "rsa-generated",
                "providerType": _KEY_PROVIDER,
                "config": {
                    "priority": [str(top + 100)],
                    "active": ["false"],
                    "enabled": ["true"],
                    "keySize": ["2048"],
                },
            },
        )
        if status != 201:
            sys.exit(f"add failed: {status} {body.decode()[:200]}")
        print("passive key", headers["Location"].rsplit("/", 1)[1])
        print("NEXT: wait over 300 s (the API caches the JWKS), then activate-key")
    else:
        _, body, _ = _call(base, "GET", f"{components}/{args.username}", token=token)
        comp = json.loads(body)
        activate = args.action == "activate-key"
        comp["config"]["active"] = ["true" if activate else "false"]
        comp["config"]["enabled"] = ["true" if activate else "false"]
        status, body, _ = _call(
            base, "PUT", f"{components}/{args.username}", token=token, body=comp
        )
        print("ok" if status == 204 else f"failed: {status} {body.decode()[:200]}")


REALM_FILE = Path(__file__).resolve().parents[1] / "config/keycloak/sapphire-realm.json"
_NOISE = {"id", "containerId", "realm", "components", "displayName"}


def _normalise(node: object) -> object:
    """Drop generated ids and rotating key providers, sort lists: a stable diff."""
    if isinstance(node, dict):
        return {k: _normalise(v) for k, v in sorted(node.items()) if k not in _NOISE}
    if isinstance(node, list):
        items = [_normalise(v) for v in node]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True))
    return node


def _partial_export(base: str, token: str, realm: str) -> str:
    _, body, _ = _call(
        base,
        "POST",
        f"/admin/realms/{realm}/partial-export?exportClients=true",
        token=token,
    )
    text = json.dumps(_normalise(json.loads(body)), indent=1, sort_keys=True)
    return text.replace(f"/{realm}/", "/REALM/").replace(f'-{realm}"', '-REALM"')


def _scratch_diff(args: argparse.Namespace, token: str) -> None:
    """Import the committed file into a scratch realm of THIS Keycloak, diff it against
    the live realm, then delete the scratch realm. Empty diff = the live realm still
    matches the file under the running version's defaults."""
    scratch = "sapphire-scratch"
    env = {"SAPPHIRE_HUMAN_OIDC_AUDIENCE": "sapphire-flow-api"} | dict(os.environ)
    text = re.sub(
        r"\$\{([A-Z_]+)\}",
        lambda m: env.get(m.group(1), m.group(0)),
        REALM_FILE.read_text(),
    )
    if "${" in text:
        sys.exit("set SAPPHIRE_HUMAN_DASHBOARD_ORIGIN (and the audience) as in .env")
    realm = json.loads(text) | {"realm": scratch}
    status, body, _ = _call(args.base, "POST", "/admin/realms", token=token, body=realm)
    if status != 201:
        sys.exit(f"scratch import failed: {status} {body.decode()[:200]}")
    try:
        live = _partial_export(args.base, token, args.realm)
        fresh = _partial_export(args.base, token, scratch)
    finally:
        _call(args.base, "DELETE", f"/admin/realms/{scratch}", token=token)
    diff = list(
        difflib.unified_diff(
            fresh.splitlines(), live.splitlines(), "file-import", "live", lineterm=""
        )
    )
    print("\n".join(diff) if diff else "no drift: live realm equals the file import")
    sys.exit(1 if diff else 0)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--base", default="http://localhost:8180")
    parser.add_argument("--admin", required=True, help="admin user name (master realm)")
    parser.add_argument("--admin-password-file", type=Path)
    parser.add_argument("--realm", default="sapphire")
    parser.add_argument(
        "action",
        choices=[
            "list-users",
            "create-user",
            "set-password",
            "disable-user",
            "create-admin",
            "delete-user",
            "enable-admin-events",
            "scratch-diff",
            "list-keys",
            "add-passive-key",
            "activate-key",
            "retire-key",
        ],
    )
    parser.add_argument("username", nargs="?")
    args = parser.parse_args()
    if args.action in _NEEDS_NAME and not args.username:
        sys.exit("username (or KEY_ID) is required")

    admin_password = (
        args.admin_password_file.read_text().strip()
        if args.admin_password_file
        else _secret("admin password: ")
    )
    token = _token(args.base, args.admin, admin_password)
    realm = "master" if args.action == "create-admin" else args.realm
    users = f"/admin/realms/{realm}/users"

    if args.action == "scratch-diff":
        _scratch_diff(args, token)
    elif args.action in _KEY_ACTIONS:
        _key_action(args, token)
    elif args.action == "enable-admin-events":
        _, body, _ = _call(
            args.base, "GET", f"/admin/realms/{args.realm}/events/config", token=token
        )
        config = json.loads(body) | {
            "adminEventsEnabled": True,
            "adminEventsDetailsEnabled": True,
        }
        status, _, _ = _call(
            args.base,
            "PUT",
            f"/admin/realms/{args.realm}/events/config",
            token=token,
            body=config,
        )
        print("admin events on" if status == 204 else f"failed: {status}")
    elif args.action == "list-users":
        _, body, _ = _call(args.base, "GET", users + "?max=200", token=token)
        for user in json.loads(body):
            print(
                user["id"],
                user["username"],
                "enabled" if user["enabled"] else "DISABLED",
            )
    elif args.action in ("create-user", "create-admin"):
        credential = {"type": "password", "value": _new_password(), "temporary": False}
        status, body, headers = _call(
            args.base,
            "POST",
            users,
            token=token,
            body={
                "username": args.username,
                "enabled": True,
                "credentials": [credential],
            },
        )
        if status != 201:
            sys.exit(f"create failed: {status} {body.decode()[:200]}")
        user_id = headers["Location"].rsplit("/", 1)[1]
        if args.action == "create-admin":
            _, role_body, _ = _call(
                args.base, "GET", "/admin/realms/master/roles/admin", token=token
            )
            _call(
                args.base,
                "POST",
                f"{users}/{user_id}/role-mappings/realm",
                token=token,
                body=[json.loads(role_body)],
            )
        print("created", args.username, "id (the OIDC sub):", user_id)
    elif args.action == "set-password":
        user_id = _user_id(args.base, token, realm, args.username)
        credential = {"type": "password", "value": _new_password(), "temporary": False}
        status, body, _ = _call(
            args.base,
            "PUT",
            f"{users}/{user_id}/reset-password",
            token=token,
            body=credential,
        )
        print(
            "password set"
            if status == 204
            else f"failed: {status} {body.decode()[:200]}"
        )
    elif args.action == "disable-user":
        user_id = _user_id(args.base, token, realm, args.username)
        _call(
            args.base, "PUT", f"{users}/{user_id}", token=token, body={"enabled": False}
        )
        _call(args.base, "POST", f"{users}/{user_id}/logout", token=token)
        print("disabled, sessions ended (CLI `disable` comes FIRST: it is the cut-off)")
    else:
        user_id = _user_id(args.base, token, realm, args.username)
        status, _, _ = _call(args.base, "DELETE", f"{users}/{user_id}", token=token)
        print("deleted" if status == 204 else f"failed: {status}")


if __name__ == "__main__":
    main()
