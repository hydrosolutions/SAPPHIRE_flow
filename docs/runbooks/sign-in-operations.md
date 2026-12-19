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
3. `cli grant <local uuid> <station uuid> review` (and `correct`, `publish` where agreed; publish needs
   review). An Administrator is a tenant capability, not a station grant: `cli grant-admin <local uuid>`
   (host CLI only; plan 2026-12-16). IdP administrators (section 1) are separate people with separate
   rights; the same two persons may hold both.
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
4. Append one line to `docs/runbooks/sign-in-offboarding-list.txt` IN THE SAME STEP (a CLI `revoke` gets
   a `REVOKE` line; format in that file, disables: UTC time | person | local UUID | IdP id | operator). Commit and back it up outside the database host.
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

Hourly audit export (plan 2026-12-16, A3): `scripts/export-admin-audit.sh` (cron, hourly) writes
`admin_audit_<UTC stamp>.jsonl` (one JSON object per line) and copies it with `rsync` to
`AUDIT_EXPORT_DEST`, a location on ANOTHER machine kept in the host environment, not in the repo. It runs
`python -m sapphire_flow.cli.export_admin_audit` inside `prefect-worker-backup` (the read-only `sapphire_backup`
login; note `sapphire_api` and `sapphire_worker` can also READ `audit_log`, they just cannot change it). Each file is the FULL history of: `human_grant_changed`, `user_deactivated`,
`level_correction_ended` (with its `paired_added` half when the end was a "change") and
`forecast_publication_decided` where `detail.action` is `withdraw`. The newest file is the one to replay.
**Recovery point: up to ONE HOUR of in-app changes can be lost** (the dump itself is nightly). Files hold user
and station ids and reason text: keep the destination access-restricted and encrypted. Check it is running:
the newest file on the destination is under 2 hours old (a cron failure mails the host).
**Before activation (section 8): the first export must have run and the replay below been tested once.**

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
   for id in $(grep -v '^#' docs/runbooks/sign-in-offboarding-list.txt | grep -v '^REVOKE' | awk -F' [|] ' 'NF>=5 {print $3}'); do
     cli disable "$id" </dev/null
   done
   ```
   Then the REVOKE lines of the same file, AFTER all disables (a disable needs no station; the order keeps
   a revoked person from being briefly active):
   ```
   grep '^REVOKE' docs/runbooks/sign-in-offboarding-list.txt | awk -F' [|] ' '{split($4,a," "); print $3, a[1], a[2]}' | while read -r u s p; do
     cli revoke "$u" "$s" "$p" </dev/null
   done
   ```
   (`</dev/null` keeps the `cli` call from eating the loop's input; if `cli` is `docker compose exec`,
   also add `-T`.)
   Then check: `SELECT display_name, is_active FROM users` shows every listed person inactive.
6b. Replay the audit export. It covers the in-app actions the offboarding list cannot hold. Use the newest `admin_audit_*.jsonl`, copied back from the off-host destination.
   Order: disables first, then revokes. Take `user_deactivated` rows (`target_id` = local user UUID):
   `cli disable <target_id>`. Then `human_grant_changed` rows with `detail.action` = `revoke` and
   `detail.permission` other than `administrator`: `cli revoke <target_id> <detail.station_id> <detail.permission>`
   (the cascade of review to correct and publish happens by itself). A revoke for a user who is not in the
   restored database fails once with "not found": expected, skip it (that person was created after the
   dump, see step 9). Rows with `detail.permission` =
   `administrator` or `detail.action` = `grant` are host-operator events: re-check them by hand against the
   people you intend to hold access (a `grant` after the dump is NOT replayed here; repeat it deliberately,
   section 2). `cli revoke` for an absent grant is a no-op; `cli disable` for an already-disabled person
   prints "user is unknown or already disabled" and exits 1: harmless on a re-run, skip it.
   Rehearsed commands (`F` = the newest export file; `cli` as in the header of this runbook; needs `jq`):
   ```
   for id in $(jq -r 'select(.event_type=="user_deactivated") | .target_id' "$F"); do
     cli disable "$id" </dev/null
   done
   jq -r 'select(.event_type=="human_grant_changed" and .detail.action=="revoke" and .detail.permission!="administrator") | [.target_id,.detail.station_id,.detail.permission]|@tsv' "$F" |
     while IFS=$'\t' read -r u s p; do cli revoke "$u" "$s" "$p" </dev/null; done
   ```
   Then list for manual follow-up and give the list to an Administrator, to act after sign-in reopens:
   every `level_correction_ended` row (a correction to end again; for a "change" the `paired_added`
   half shows the replacement that was lost too) and every `forecast_publication_decided` withdraw row
   (forecast to withdraw again: `detail.forecast_id`; `target_id` is the decision id, not the forecast).
   Listing: `jq -c 'select(.event_type=="level_correction_ended") | {ended:.target_id, station:.detail.station_id, reason:.detail.reason, lost_replacement:.paired_added.target_id}' "$F"` and
   `jq -c 'select(.event_type=="forecast_publication_decided") | {forecast:.detail.forecast_id, reason:.detail.reason_text}' "$F"`. These CANNOT be replayed by a host command: the end route refuses a
   past end time, and a withdrawn forecast can only be withdrawn, not republished. Not undoable in
   the app and therefore also not recoverable by this replay: data already published or read while a
   correction was active, and forecasts already fetched by consumers.
7. Replay the IdP side too (the restored IdP database also forgot the disable): `idp disable-user <username>` for
   each listed person, and for each person disabled in the audit export. The export holds only local user
   UUIDs: look up the sign-in name with `SELECT id, display_name FROM users WHERE id = '<target_id>'` in the
   restored database (or the earlier dump), then disable that name in the IdP.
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

## 7b. Administrator rehearsal (2026-12-16, scratch stack, plan 2026-12-16 A4)

Environment: scratch Postgres 16 (`postgis/postgis:16-3.4`, own container, scratch data only), alembic head,
the repo's real `bootstrap-roles.sh` (real `sapphire_api`, `sapphire_worker`, `sapphire_backup` and writer
logins, none a superuser). No `sapphire-flow` image (private token): the real FastAPI app code ran in-process
(TestClient) against that database as the real `sapphire_api` login, with the verified person INJECTED
(the OIDC token check is covered by its own tests, not by this rehearsal) and the real correction-writer login for
the end route. Everything below ran for real unless listed under "Not rehearsed".

| Step | Result |
|---|---|
| Administrator list routes (users, open corrections, publications) | 200, the Administrator finds what to act on |
| A hydrologist CHANGES a correction (ENDED plus ADDED at one instant) | 201 |
| Administrator disables self, or another Administrator | 403 both, nothing changed |
| Administrator ends another person's open correction (end route only) | 200, audit row carries the Administrator |
| Administrator revokes `review` (cascades `correct`) | 204, audit row has actor and reason |
| Administrator disables a user | 204, user inactive |
| Administrator (no publish grant) withdraws a published forecast | 200 as `sapphire_api` (the `FOR SHARE` on the actor's `users` row works for the non-superuser role) |
| Concurrent disable of the actor while the withdraw transaction holds `FOR SHARE` | blocks (a 1.5 s lock timeout fires; without a timeout it proceeds only after the commit, waited 3.0 s) |
| Withdraw while a disable of the actor is in flight | waits, then refused (no grant) |
| `audit_log` privileges | `sapphire_backup`: SELECT only. `sapphire_api` and `sapphire_worker`: SELECT and INSERT, no UPDATE/DELETE (they CAN read it; earlier text said INSERT-only, corrected in section 6 and `docs/standards/security.md`) |
| `scripts/export-admin-audit.sh` (a local stand-in for `docker compose exec`, a local directory as `AUDIT_EXPORT_DEST`) | exit 0, 5 rows (change-ENDED with `paired_added`, plain end, revoke, disable, withdraw); file mode 600; fails fast when `AUDIT_EXPORT_DEST` is unset |
| Dump taken BEFORE the actions (as `sapphire_backup`), restored into a fresh database (section 6 steps 1-2: `pg_restore` with the runbook flags, `alembic upgrade head`, `bootstrap-roles.sh`) | clean; the restored database shows the pre-action state (disabled user active again, revoked grants back, two corrections open) |
| Section 6b replay, then compare | `disable` and `revoke` work; users and grants of the restored database are identical to the live database after the actions; the two ended corrections (one with its lost replacement) and the withdrawn forecast are listed for manual follow-up |
| Section 6 offboarding-list loops (literal commands, a two-line synthetic list) | disable then revoke both run |

Fixes made to this runbook from the rehearsal: the replay commands for 6b are written out (they were prose);
`cli disable` on an already-disabled person exits 1 (the text said no-op); the forecast to withdraw again is
`detail.forecast_id`; `sapphire_api` and `sapphire_worker` can read `audit_log`.

Not rehearsed: the hourly cron entry itself (scripts run by hand), a real `rsync` over ssh to another machine,
the `prefect-worker-backup` container (the same Python module ran with the same variable names from the host),
real OIDC sign-in and Keycloak, the IdP-side disable (section 6 step 7), the `--no-acl` REVOKE for old dumps,
reopening sign-in.

### 7c. Real-dump rehearsal of migrations 0112-0114 (2026-12-17)

The Nepal staging nightly dump of 2026-12-17 (schema 0106, 4.7 GB) was restored with
`--single-transaction --exit-on-error --no-owner --no-acl` (about 10 minutes) into a scratch PostGIS 16
container on a laptop, then `alembic upgrade head` ran on it. Result: **pass, no errors**, version 0114.
Run twice: without the scoped roles, and with `sapphire_worker`, `sapphire_api`, `sapphire_backup` and
`sapphire_correction_writer` present (as on the real host); in the second run the worker had EXECUTE on
`level_correction_validate` and PUBLIC did not. A downgrade to 0106 and a second upgrade also passed.
The `--no-acl` trap does not arise for a dump at 0106: the functions are created by the migrations
themselves. It only matters for a dump already at 0110-0112. Not checked: running `init`'s role bootstrap
after the upgrade, and the real migration time on the server (the copy took about 80 s per upgrade here).

## 8. M5 activation checklist (staging host only, owner-triggered)

Plan: sign-in M5 plus R5/R6. Not production (there is none). Marks: **OWNER** = only the owner or a
named admin can do it; **AGENT** = an agent can prepare or run it when the owner says go. Take the
steps in order; stop at the first failure and use "Switch off" below. No secrets, names or hostnames
go into the repo: they live in `.env` and `./secrets/` on the host.

**Before you start (open items, section "Unknown" below must be answered first):** the host, the two
admin names, the sign-in host name, and who trusts the proxy certificate on staff computers.

1. **AGENT: check the host config.** The host's proxy file must contain the login block and (if the
   board is used) the board and API HTTPS blocks. The base `Caddyfile` has all three. `Caddyfile.nepal`
   (the Nepal cloud host) gets Tailscale-only copies of all three from the edge-split PR (section 9);
   check that PR is merged and deployed, and that Tailscale is installed (section 9) first. Confirm which file the staging host actually uses before anything else.
2. **OWNER: set `.env` on the host** (`.env.example` has the lines, copy them as written):
   `KEYCLOAK_HOST`, `DQ_BOARD_HOST`, `DQ_API_HOST` (only if the base site is not https), and the
   derived `SAPPHIRE_HUMAN_DASHBOARD_ORIGIN`, `DQ_SIGNIN_ISSUER`, `DQ_SIGNIN_API_BASE_URL`. Leave
   `SAPPHIRE_HUMAN_REQUIRE_MFA` unset (second factor off, owner decision).
3. **AGENT: back up, then rehearse migrations 0112-0114 on a COPY of the real dump.** Take a fresh
   dump (it is slim: see cicd.md "Nightly database dump"). Restore it into a throwaway container with
   `scripts/restore-rehearsal.sh <dump>` (it uses `--no-owner --no-acl`), then run `init` against the
   copy. The restore-with-`--no-acl` trap: a dump taken at schema 0110-0112 and restored that way
   leaves default PUBLIC execute on the correction functions, which 0113 refuses. Before `init` on
   the copy, run the REVOKE/GRANT from cicd.md (database restore step 3, the paragraph starting
   "A dump taken at schema 0110-0112"). The same applies to any real restore. This rehearsal was done
   on 2026-12-17 (section 7c, pass). Repeat it only if the dump is newer than 0106. Do not
   continue on a failure.
4. **OWNER: deploy the code** (normal deploy procedure, `docker compose ... up -d`, base stack, the
   host overlay already in use, NO new overlays yet). `init` applies 0112-0114. Check
   `alembic current` shows 0114 and the forecast cycle is still healthy. Correction writer stays
   NOLOGIN and the correction write routes answer 404: that is the expected "off" state.
5. **AGENT (prepare) + OWNER (run): bring up sign-in** by the order in `docker-compose.keycloak.yml`'s
   header: base stack, `scripts/idp_ca_bundle.sh`, create `keycloak_db_password`,
   `keycloak_backup_db_password` (letters and digits only) and `keycloak_admin_password` in
   `./secrets/`, then `up -d` with `-f docker-compose.keycloak.yml` added. Run the realm lint first
   (section 0). Recreate `api` after the CA bundle exists.
6. **OWNER: trust the proxy certificate** on each viewing computer (security.md "Local human sign-in":
   macOS, Windows, Firefox steps). Someone must do this on every CHWRR computer, or those users go
   through Tailscale from a computer that trusts it. Until done, nobody at CHWRR can sign in.
7. **OWNER: R6 admins.** Section 1: open the SSH tunnel, create the two named administrators (each
   types their own password), delete `bootstrap-admin`, turn on admin events, restart Keycloak and
   confirm exactly the two names remain. This is the "first admin" and the "two named admins" in one
   pass: the bootstrap admin is only the temporary first one.
8. **OWNER: switch on the board** (optional, only if staff use it):
   `docker compose -f docker-compose.yml -f <host overlay> -f docker-compose.keycloak.yml -f docker-compose.dq-board.yml --profile dq-board up -d dq-board`
   (needs `./secrets/dq_api_token`, see cicd.md "Station status board"). Always list ALL overlays
   in the same `-f` set on every later `up`, or the missing ones are switched off.
9. **OWNER: enable the correction writer login (R5).** Create the secret
   (`printf '%s' "$(openssl rand -base64 33)" > ./secrets/sapphire_correction_writer_db_password`,
   file permissions per security.md `./secrets/` row), add `-f docker-compose.correction-writer.yml`
   to the same `-f` set, `up -d`. `init` sets LOGIN and the password; `api` opens its writer pool.
   Leave this step for last, after sign-in works (step 10 first if you prefer to test sign-in with
   writes still off).
10. **Onboard people (section 2) and assign the two grant bundles**, per person and station. **AGENT** can
    run these once the owner gives the names and station list:
    - Hydrologist = `cli grant <user> <station> review` then `... correct`.
    - Lead = Hydrologist plus `... publish`. There is no "Manage" bundle.
    - Administrator (tenant capability, plan 2026-12-16): `cli grant-admin <user>`, host CLI only; not a
      station grant. In the app it may revoke, disable, end a correction and withdraw a forecast. It is
      separate from the IdP administrators (step 7), who manage sign-in accounts in the IdP; the same two
      people may be both, but neither role implies the other. Two named Administrators before real use;
      they should hold no correct or publish grant.
    - Before step 9 / real use: the hourly audit export (section 6) must be running and its replay tested
      once.
11. **Smoke test (AGENT with a test user, or OWNER).** (a) Sign in on the board over https; the board
    shows "accepted". (b) A user with no grant gets 404 on a station route, a granted one 200.
    (c) With the writer enabled, open the correction screen for one test station and request a
    PREVIEW only (the preview route works without saving and shows the digest and the discharge
    block); do NOT save or apply. (d) Sign out; a token for a disabled test user is refused
    (section 3). Record who tested and when (names stay out of the repo; use handles).
12. **Record**: add one dated line to section 7 (what was run, pass/fail). Keep the offboarding list
    file current from now on.

**Switch off (any time, in this order of urgency).**
- Stop corrections only: redeploy with the same `-f` set MINUS `docker-compose.correction-writer.yml`;
  the bootstrap sets the writer NOLOGIN again and ends its sessions; write routes answer 404. For an
  immediate stop see cicd.md (NOLOGIN plus `pg_terminate_backend`). Delete the secret file after.
- Stop sign-in: `docker compose -f docker-compose.yml -f docker-compose.keycloak.yml stop keycloak`, drop
  that `-f` and the `SAPPHIRE_HUMAN_OIDC_*` values, recreate `api`: named-human routes answer 503. The
  `keycloak` database stays and keeps being dumped.
- Stop the board: `docker compose ... stop dq-board`.
- Migrations 0112-0114 are NOT rolled back casually: leave them applied (writer stays NOLOGIN); a
  downgrade of 0114/0113 is an evidence-checked step (cicd.md, database restore step 3 notes).
  If the code deploy itself is bad, redeploy the previous version only after checking the schema it
  expects (0111 expects none of 0112-0114 columns being required, but ask before downgrading).

**Unknown (owner must answer; none block steps 1-4):**
- Which host is "staging": the mini (base Caddyfile, has the login, board and API https blocks) or the
  Nepal cloud host (`Caddyfile.nepal`, has none; an agent must add them first, step 1).
- Is the host reachable only over Tailscale or also publicly (public means the "Required if exposure
  changes" list in the plan applies, including the second factor).
- Which sign-in host name and DNS entry (or a Tailscale name), and the board host name.
- Who the two named administrators are, and who deletes the bootstrap admin (step 7).
- Who installs the proxy certificate on CHWRR computers (step 6), or whether they use Tailscale.
- The CHWRR identity provider: nothing in M5 depends on it (own sign-in), but whether CHWRR will
  later want to sign in through theirs is unanswered; leave it out of M5.
- Resolved (plan 2026-12-16): "Manage" is dropped as a bundle; the Lead is Hydrologist plus `publish`.
  The Administrator is a tenant capability assigned with `cli grant-admin` (step 10), separate from the
  IdP administrators.
- How long admin events are kept beyond 90 days (plan question 9d); default is fine for MVP.
- The dump-copy rehearsal (step 3) has never been run on real data.

## 9. Nepal host: Tailscale and the public/private route split

Owner decision 2026-12-16: on the Nepal cloud host the API stays public over HTTPS for the read
routes (bearer keys), and everything else (sign-in host, board, correction routes, review and
publication writes, admin) is reachable only from Tailscale addresses and answers 404 from the
public side. Caddy does the filtering (it sees the real visitor address; the API does not).
Hostnames and keys stay in `.env` / `./secrets/` on the host, never in the repo.

### Install Tailscale on the Nepal host (owner or Infomaniak agent)

1. Install Tailscale on the host with the official install script or package for its Linux
   distribution (https://tailscale.com/download/linux). Check the script before running it.
2. Join the tailnet: `sudo tailscale up` and approve the host in the Tailscale admin page (owner).
   Do NOT enable "advertise as exit node" or subnet routes.
3. Note the host's Tailscale name and addresses: `tailscale status` and `tailscale ip -4 -6`.
   The name (MagicDNS, `<host>.<tailnet>.ts.net`) is what staff type; a DNS record pointing a normal
   name at the Tailscale address also works.
4. Put the names in the host `.env` (the three below; the board and API-host names are only needed
   if the board is used) and recreate Caddy with the same `-f` set as always:
   `KEYCLOAK_HOST`, `DQ_BOARD_HOST`, `DQ_API_HOST`. All three may be the same machine name with
   different ports (`*_PORT`, publish the port in a local override) or three names for the same
   Tailscale address. Certificates come from Caddy's local CA, so each viewing computer trusts the
   proxy root once (security.md "Local human sign-in"); a public certificate cannot be issued for a
   tailnet-only name by the HTTP challenge.
5. Test from a tailnet device and from outside (checklist below).
6. Only after step 5 passes: close public SSH (firewall: allow SSH from the Tailscale interface
   only, keep 80 and 443 open), and keep one tested way back in (Infomaniak console) before
   closing it.

### Test checklist for the route split (after the edge PR is deployed)

From OUTSIDE the tailnet (any normal network, Tailscale off):
- [ ] `GET https://<public domain>/api/v1/health` returns 200 (with a key where the route needs one).
- [ ] With a normal reviewer key, `GET /api/v1/stations` and one station's `/skill` return 200.
- [ ] Without a key the read routes return 401, not 404 (they are reachable, the key gate works).
- [ ] 404 on the public domain: `/api/v1/stations/<id>/level-correction/records` (GET), the same
      with `POST .../records/preview`, `/api/v1/review/forecasts`, `/api/v1/health/detail`,
      `/api/v1/stations/<id>/observations.json`, `/`, `/stations/`.
- [ ] BEFORE activation, IPv6: the sign-in host admits the Docker range 172.16.0.0/12, so check from
      outside that the public address cannot reach it by an unexpected path: `curl -6 -k --resolve
      <sign-in host>:443:[<host public IPv6>] https://<sign-in host>/realms/sapphire/.well-known/openid-configuration`
      must NOT return the sign-in document. An EMPTY 200 (0 bytes, no JSON) on port 443 is Caddy's
      answer when the Host name matches no site there (reproduced 2026-12-18 with the tailnet name
      and the final Caddyfile); it exposes nothing, so check the body size, not only the code. The
      same request to port 8443 on the public address must be refused or time out, because that
      port is published on the Tailscale address only. If the host has no public IPv6, record that;
      otherwise publish the Caddy ports on IPv4 only or confirm the source address Caddy logs is the real visitor's.
- [ ] The sign-in host, board host and private-API host names do not answer (404 or no connection)
      even with the correct Host name sent to the public address.
- [ ] After a read request with a bearer key and a query value, the Caddy log
      (`docker compose logs caddy`) shows the path but no `Authorization`, no query, no key.

From a tailnet device (Tailscale on):
- [ ] The sign-in host shows the login page; the board host shows the board; the private API host
      answers `GET /api/v1/stations/<id>/level-correction/records` with 401/403/200 (not 404)
      depending on the sign-in.
- [ ] The same private URLs through the PUBLIC name still 404 from this device.
- [ ] Signing in works end to end (the API fetches signing keys through the sign-in host).

Adding a public route later: add it to `@public_read` in `Caddyfile.nepal` and to the test list in
`tests/unit/deploy/test_compose_nepal_cloud.py` in the same PR; otherwise it stays private.
