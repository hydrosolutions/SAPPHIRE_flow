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

Passwords come from a hidden prompt (or one stdin line when piped), never argv. The
admin password comes from --admin-password-file or a prompt. `create-user` prints the
user id: that id is the OIDC `sub` for `hydrologists create --subject`.
"""

from __future__ import annotations

import argparse
import getpass
import json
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
        ],
    )
    parser.add_argument("username", nargs="?")
    args = parser.parse_args()
    if args.action != "list-users" and not args.username:
        sys.exit("username is required")

    admin_password = (
        args.admin_password_file.read_text().strip()
        if args.admin_password_file
        else _secret("admin password: ")
    )
    token = _token(args.base, args.admin, admin_password)
    realm = "master" if args.action == "create-admin" else args.realm
    users = f"/admin/realms/{realm}/users"

    if args.action == "list-users":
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
