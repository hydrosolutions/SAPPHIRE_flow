# Sign-in operations runbook (Keycloak overlay)

Plan: `docs/plans/2026-12-09-local-human-sign-in.md` (M3, R4, R6). Design and trust:
`docs/standards/security.md` § Local human sign-in; stack and variables:
`docs/standards/cicd.md` § Local human sign-in (Keycloak).

Conventions used below:

- `idp` = `uv run python scripts/idp_admin.py --base http://localhost:8180 --admin <YOU>`.
  The admin port is loopback only: from your computer first run
  `ssh -L 8180:localhost:8180 <host>`. (A different `KEYCLOAK_ADMIN_PORT` changes both.)
  The admin password comes from a hidden prompt or `--admin-password-file`; new user passwords from a
  hidden prompt (12 characters or more). Never put a password in a command line.
- `cli` = `docker compose [-f ...] exec api python -m sapphire_flow.cli.hydrologists --operator <YOUR HANDLE>`.
  The handle is a typed label in the audit row, not a verified person.
- `ISSUER` = `https://<KEYCLOAK_HOST>[:<KEYCLOAK_PORT>]/realms/sapphire` (the exact string in the API's
  `SAPPHIRE_HUMAN_OIDC_ISSUER`).
- The offboarding list is `docs/runbooks/sign-in-offboarding-list.txt` (kept outside the database on
  purpose). Commit nothing secret to it: names and ids only.

## 0. Before the first use of a fresh stack

1. `uv run python scripts/idp_realm_lint.py` passes (it also runs in the unit suite). It fails on any
   enabled client other than `sapphire-dashboard`, a wildcard redirect or web origin, direct-access or
   implicit flow, service accounts, `offline_access`, a non-public dashboard client, missing PKCE S256,
   missing audience or `nbf` mapper, events off, self-registration, secrets or users in the file.
   `--require-mfa` additionally demands the password+TOTP flow. The committed realm does NOT carry that
   flow yet (MVP runs with the second factor off, owner decision 2026-12-09); turning
   `SAPPHIRE_HUMAN_REQUIRE_MFA` on needs the flow added to the realm first, and the lint then enforces it.
2. Stack up as in `docker-compose.keycloak.yml` (first-run order is in its header).
3. Create two named administrators and remove the temporary first admin (section 1).

## 1. First administrator, two named admins, remove the bootstrap admin

The overlay creates `bootstrap-admin` ONCE, with the password in `./secrets/keycloak_admin_password`
(Keycloak does so only while the master realm has no users). Two people (owner decides who) each get a
named administrator account:

```
uv run python scripts/idp_admin.py --base http://localhost:8180 --admin bootstrap-admin \
    --admin-password-file ./secrets/keycloak_admin_password create-admin <name1>
# same for <name2>; each person types their own password at the prompt
```

Then, signed in as `<name1>`:

1. `idp --realm master list-users` shows both names and `bootstrap-admin`.
2. `idp --realm master delete-user bootstrap-admin`.
3. `idp --realm master enable-admin-events` (master realm; the sapphire realm already has admin events on
   in the file). Admin events are the only verified record of who created or changed an account
   (retention 90 days, set in the realm file; the owner decides whether to keep longer, plan question 9d).
4. Restart Keycloak once and confirm `list-users` still shows exactly the two names (no second bootstrap
   admin appears). The `keycloak_admin_password` file may stay: it only matters while the master realm is
   empty. (The wrapper change that stops mounting it is the M5 item of plan R6.)

## 2. Onboard a hydrologist

1. `idp create-user <username>` (sapphire realm). Prints the user id: this is the OIDC `sub`.
2. `cli create --tenant <tenant code> --display-name "<Name>" --issuer ISSUER --subject <sub>`. Prints the
   LOCAL user UUID. Write it next to the person's name.
3. `cli grant <local uuid> <station uuid> review` (and `publish` where agreed; publish needs review).
4. When `SAPPHIRE_HUMAN_REQUIRE_MFA` is true: the person must register TOTP at the first login (the
   realm flow forces it). While it is false the realm asks for a password only.
5. Check: the person signs in on the dashboard, or from the command line request a token for
   `sapphire-dashboard` (PKCE) and call a named-human route such as
   `GET /api/v1/review/forecasts?station_id=<uuid>&start=...&end=...` with it. 200 or 404 (no grant on
   that station) means signed in; 401 means the token or the local user was refused; 503 means human
   sign-in is switched off in the API.

Lost password: `idp set-password <username>` (the administrator sets a new one; no email reset in the MVP).
Lost phone (when TOTP is on): a second administrator approves, then remove the person's OTP credential
in the IdP (admin console or admin API) so the next login registers a new one.

## 3. Offboard (order matters)

1. **CLI first, it is the cut-off:** `cli disable <local uuid>`. Takes effect on the next request.
2. Verify: the person's still-unexpired access token now gets 401 on a named-human route.
3. Then the IdP: `idp disable-user <username>` (also ends their sessions). Check the login is refused.
4. Append one line to `docs/runbooks/sign-in-offboarding-list.txt` IN THE SAME STEP (format in that file:
   UTC time | person | local UUID | IdP id | operator). Commit and back it up outside the database host.
   A restored database would otherwise bring the person back (section 6).

Never delete the IdP user instead of disabling: the audit trail and the `(issuer, sub)` link must remain.

## 4. Key rotation (the spike's exact order)

The API caches the JWKS (about 300 s). Adding a new ACTIVE key at once makes the long-running API
reject new tokens. So:

1. `idp add-passive-key` (prints the new key id; the old key stays active).
2. **Wait more than 300 seconds.**
3. `idp activate-key <new key id>`. New tokens are signed with the new key; old tokens still verify.
4. Later (after the longest token life, 12 hours is the session maximum): `idp retire-key <old key id>`.
   `idp list-keys` shows ids, priority, active and enabled.

A restore (section 6) rolls the signing key back to the dump's state: tokens issued after the dump stop
verifying and people sign in again.

## 5. Keycloak upgrade (scratch-realm diff)

Realm import only applies to a realm that does not exist, so a live realm can drift from the file.

1. Before upgrading: take the database dump (the nightly backup job does; check it is fresh) and run the
   lint on the file.
2. Change the pinned image digest in `docker-compose.keycloak.yml`, recreate `keycloak` (the upgrade
   migrates the database; an older image on a migrated database is unsafe, rollback = restore the dump).
3. With the tunnel open and `SAPPHIRE_HUMAN_DASHBOARD_ORIGIN` exported as in `.env`:
   `idp scratch-diff`. It imports the committed file into a scratch realm of the SAME Keycloak, diffs it
   against the live `sapphire` realm (ids and key providers ignored), deletes the scratch realm, and
   prints `no drift` or the differing lines (exit 1). Read every line: new upstream defaults are expected
   to appear in both; a difference means the live realm was changed by hand or the new version treats the
   file differently. Fix the file or the live realm, never ignore.
4. Smoke: one sign-in, one named-human call. Check the token has `typ: Bearer`, the audience and `nbf`.

## 6. Backup and restore (R4 order)

What is backed up: the nightly job writes `sapphire_*.dump` and `keycloak_*.dump` (the IdP database holds
password hashes, TOTP seeds and the signing key) to the encrypted backups volume. The `sapphire` dump
alone brings back every user as it was at dump time, including people disabled since.

Restore procedure (both databases, stack stopped, fresh PostgreSQL volume; standard recovery in
`docs/standards/cicd.md` for the general steps):

1. Start only PostgreSQL. `pg_restore --single-transaction --exit-on-error --clean --if-exists --no-owner --no-acl -U sapphire -d sapphire < sapphire_<stamp>.dump`.
2. Run `docker compose run --rm init` (migrations + role bootstrap: creates the empty `keycloak` role and
   database).
3. `pg_restore --single-transaction --exit-on-error --no-owner --no-acl -U keycloak -d keycloak < keycloak_<stamp>.dump`
   (use the `keycloak` role and its password), then `docker compose run --rm init` again so the read-only
   backup role gets its grants on the restored tables.
4. Start Keycloak and the proxy. If `caddy_data` was lost the proxy CA root changed: rebuild
   `certs/idp-ca-bundle.pem` (`scripts/idp_ca_bundle.sh`), recreate the `api` container, re-trust the root
   on the viewing computers.
5. Start the API with `SAPPHIRE_HUMAN_OIDC_*` UNSET (a restore overlay or `.env` without them): named-human
   routes answer 503.
6. Replay the offboarding list through the CLI. For every non-comment line, the third column is the local
   UUID:
   ```
   for id in $(grep -v '^#' docs/runbooks/sign-in-offboarding-list.txt | awk -F' [|] ' 'NF>=5 {print $3}'); do
     cli disable "$id" </dev/null
   done
   ```
   (The ids are collected first and `</dev/null` keeps the command from reading the list; if `cli` is
   `docker compose exec`, add `-T`.)
   Then check: `SELECT display_name, is_active FROM users` shows every listed person inactive.
7. Replay the IdP side too (the restored IdP database also forgot the disable): `idp disable-user <username>` for
   each listed person.
8. Only now reopen: restore the `SAPPHIRE_HUMAN_OIDC_*` settings and recreate `api`. Check one active
   person signs in (200/404) and one listed person is refused (401, and the IdP refuses the login).
9. Anyone created after the dump exists in neither database: create them again (section 2). Anyone whose
   password or TOTP changed after the dump gets the older state.

## 7. Rehearsal record (2026-12-15, scratch stack, plan R4 / M3)

Environment: scratch compose project on the developer Mac (Docker), `postgis/postgis:16-3.5` (emulated
amd64), Keycloak 26.6.4 (later re-checked on 26.8.2-5, below) and Caddy from the repo overlay, the repo's real `bootstrap-roles.sh`, alembic head,
the repo API run from the local environment against that database (no `sapphire-flow` image could be built:
the private `recap-dg-client` token is not available to the agent), `idp_admin.py` and the hydrologists CLI
unchanged except for the new actions. Everything below ran for real; passwords were generated and never
printed.

| Step | Result |
|---|---|
| Lint on the committed realm | passes; 14 negative cases fail as expected (unit tests) |
| Fresh realm import, bootstrap admin, two named admins, delete bootstrap admin, restart | exactly two admins remain after restart, no bootstrap admin recreated |
| Onboard test user (idp create-user, cli create, cli grant, PKCE login, named-human route) | 401 before the CLI link and grant, 200 after |
| Disable order: cli disable, same unexpired bearer, idp disable-user, login | 401 on the next request, then IdP refuses the login ("Account is disabled") |
| Dumps with the two backup roles, `pg_restore --list` | `user_entity` and `users` present; sapphire 0.64 MB, keycloak 0.23 MB |
| Destroy the whole stack and volumes, restore both databases into fresh PostgreSQL (steps 1-4) | both restore clean; the person disabled AFTER the dump is active again in both databases (the hazard) |
| API started with sign-in OFF | named-human route 503 |
| Reopened WITHOUT replay (a slip in the rehearsal, once) | the offboarded person signed in and got 200 on a named-human route: the order matters |
| Replay list through the CLI (sign-in off), IdP disable, reopen | list person inactive; old token 401; IdP login refused; test user 200 |
| Key rotation (section 4), API left running throughout | passive key: old tokens still 200; after 320 s activate: a new token 200 at once and the old-key token still 200; after retiring the old key and more than 300 s: new token 200, old-key token 401 |
| `scratch-diff` on the restored realm | `no drift` |

### Keycloak 26.8.2-5 re-check (2026-12-15)

The overlay's image is now `26.8.2-5` (digest-pinned), updated through Dependabot. Each Keycloak bump needs a
rehearsal like this one. Scratch stack (own Postgres 16, the pinned image, the committed realm, Caddy local CA):
realm import clean; lint passes; bootstrap admin and `idp_admin.py` create-user, list-users, list-keys, disable-user
work; a PKCE browser-flow login over HTTPS returns a token and the repo's `HumanTokenVerifier` accepts it (and refuses
a tampered one); HTTPS fails without the proxy root and works with it; a read-only role dumps the keycloak database
(`user_entity` present). Not re-run: capability grants (API database, not Keycloak), the full backup flow, scratch-diff
(needs the dashboard origin variables), the disabled-user login refusal.

Not rehearsed live (written only): the nightly backup FLOW itself (needs Prefect; the dumps were taken by
hand with the same roles and flags), `scripts/idp_ca_bundle.sh` (needs the api image; the root was
copied from the proxy by hand), TOTP (second factor is off in the MVP), the real browser (the login was
scripted through the browser flow with PKCE), Keycloak upgrade (scratch-diff ran against the running
version only), second-person approval of an MFA reset.
