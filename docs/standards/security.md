# Security Standards

> This document extends `docs/architecture-context.md`. It adds implementation detail for security concerns. For foundational decisions, see: access roles (architecture-context.md § Access management), DB service users (conventions.md § Database connection patterns), API routes (conventions.md § API conventions). This document does not redefine roles, DB permissions, or API route patterns.

## Authentication (v1)

v0 defers auth — single-user, no access control. Everything below applies from v1.

### CHWRR named-human foundation (Plan 341 T1)

Plan 341 T1 adds the `users`, `user_external_identities` and
`human_station_grants` tables without enabling forecast publication. These
are the first columns of the planned local `users` model; password/TOTP
sessions and user-management HTTP routes remain deferred. One local user UUID
belongs to one tenant and may be linked to one or more exact `(issuer, sub)`
OIDC identities. A signed access token (`typ` claim `Bearer`; ID and refresh tokens are refused) must pass the configured HTTPS JWKS,
issuer, API audience, RS256 or ES256 algorithm, required `iat`/`nbf`/`exp`,
30-minute maximum lifetime, 60-second maximum clock skew and, while
`SAPPHIRE_HUMAN_REQUIRE_MFA` is true (the default), a configured MFA `amr` or
`acr` assurance value. An unlisted or disabled local user is denied.
Service access tokens remain GET-only and cannot act as named humans.

Station permissions are local `review` and `publish` grants. Publish requires
an existing review grant; revoking review also removes publish. The database
binds each grant to a user and station in the same tenant. The API loads grants
for every request, so disabling a user or revoking a grant takes effect on the
next request. Operator-only CLI actions run inside the API container through
`python -m sapphire_flow.cli.hydrologists --operator <handle> ...` and commit
their user/grant change with a system-actor audit row; the handle is recorded
in audit detail, not presented as a verified human UUID. T2's publication
store records the verified hydrologist UUID in its decision and audit row;
T3 will expose the human write route.

Administrator (plan 2026-12-16, A1): a tenant-level marker, `users.role =
'org_admin'`, given or removed only by the host CLI (`grant-admin` /
`revoke-admin`, audited with the operator handle; the last active
Administrator cannot be removed or disabled, checked under `SELECT ... FOR
UPDATE`). It carries no station grants. Enforced by code, not by the database
(`sapphire_api` already holds the needed rights). In-app, an Administrator may
only reduce access: `change_hydrologist_grant` (revoke only) and
`disable_hydrologist` take a verified `actor` plus a mandatory reason, re-check
the actor's marker and active status in the database, refuse self, another
Administrator and another tenant, and write an audit row whose actor is the
verified person. Withdrawing a forecast has a second authorization path in
`PgForecastPublicationStore._authorize` (withdraw only): an active
Administrator of the forecast's tenant, with the actor's `users` row locked
`FOR SHARE`; publish still needs the station grants. A2 routes (`api/routes/api_administrator.py`,
`/api/v1/admin/*`, private on the Nepal proxy): list users and grants, open corrections and publications;
revoke and disable through the A1 actor path (403 for self, another Administrator, other tenant; reason
mandatory). `_correcting_station` takes `allow_administrator`, set only by the end route, so a tenant
Administrator may end any open correction through the same writer pool and store `end()`; add, change and
preview refuse it, and the writer login is not widened. The withdraw route passes the same flag to
`_human_forecast`; the store's second path still decides. Two host commands that remove two different
Administrators at the same moment may deadlock; Postgres aborts one, and the
last-Administrator invariant still holds (rerun the aborted command).
The admin publications list and its cursor use the global publication sequence (as the existing
publication routes do; single tenant at MVP), filtered to the Administrator's tenant.

Audit export (A3): `scripts/export-admin-audit.sh` runs hourly and copies `python -m
sapphire_flow.cli.export_admin_audit` output off the host (rsync to `AUDIT_EXPORT_DEST`, held in the host
environment, never the repo). It runs in `prefect-worker-backup`, the only container whose login
(`sapphire_backup`, read-only) holds a read-only login; `sapphire_api` and `sapphire_worker` can also SELECT
`audit_log` (INSERT+SELECT, never UPDATE/DELETE; verified in the A4 rehearsal), no grant changes. Content: grant changes, disables, ended corrections (with the paired ADDED half) and withdrawals,
with user and station ids and reason text, no secrets: the destination must be access-restricted and encrypted.
Recovery point: up to one hour of in-app changes. Replay (runbook section 6): disables, then revokes; ended
corrections and withdrawals are listed for an Administrator, since no host command can redo them. Not undoable:
a withdrawn forecast cannot be republished; data read or published while a correction was active stays as it
was.

If all `SAPPHIRE_HUMAN_OIDC_*` values are absent, human authentication is off;
a partial configuration fails API startup. Required values are `ISSUER`,
`AUDIENCE`, `JWKS_URL`, `ALGORITHM`, and, while `SAPPHIRE_HUMAN_REQUIRE_MFA` is
true, at least one of `MFA_AMR` or `MFA_ACR` (comma-separated accepted claim
values).
`SAPPHIRE_HUMAN_REQUIRE_MFA` accepts exactly `true`, `false`, or unset/empty
(meaning true; Compose passes it through empty). Any other value, including
`FALSE`, ` false ` and `0`, fails API startup. Owner decision 2026-12-09: the
MVP runs on an internal network not reachable from the internet, so the API's
assurance check may be switched off explicitly. The switch controls ONLY the API's
`amr`/`acr` validation; whether the identity provider enforces TOTP is IdP
configuration and is not changed by it. `false` bypasses only that check:
issuer, audience, signature, algorithm, `kid`, access-token `typ`,
`nbf`/`exp`/`iat`, lifetime and clock skew stay enforced, and API startup logs
a warning (`human_oidc_mfa_check_disabled`). Set it back to `true` before the
service is exposed beyond the internal network. The actual CHWRR provider, its MFA
assurance policy and signing-key rollover must be verified before activation.
`SAPPHIRE_HUMAN_DASHBOARD_ORIGIN` is an exact origin: only that origin gets
GET/POST CORS permission under `/api/v1/review/forecasts`, for the named-human
dashboard contract; other configured consumer origins retain GET only.
No human review or publish route is mounted by T1. **Plan 404 T3** extends
this origin to a SEPARATE, GET-only CORS policy scoped to exactly
`/api/v1/stations/{id}/rejected-forecasts` (`api/cors.py::ScopedCorsMiddleware`)
— that route never needs POST, unlike the review-forecasts policy above; with
`SAPPHIRE_HUMAN_DASHBOARD_ORIGIN` unset the path gets no CORS at all, same as
the review prefix today.

Plan 341 T2 adds a host-only `sapphire_publication_health` database role. It
starts `NOLOGIN`; an operator enables a separate credential on the protected
backup host only when the DHM target and retention policy are ready. It may
write the derived backup-health/proof projection and read publication decisions
to calculate the backlog, but cannot publish forecasts.
The API can read that projection and insert publication decisions, selections,
audit and feed events, but cannot forge health/proof rows. Forecast workers
cannot write either publication decisions or health. The backup host reads its
database URL from an owner-only file; the credential is never mounted into API
or worker containers. Missing, stale or unhealthy health fails closed for new
publication; a reasoned withdrawal is still allowed. T2 implements no API
publication route or CHWRR activation switch.
Plan 341 T2b records exact per-forecast attestations and decision-linked proof
checks for all pending published IDs in a consistent dump; `sapphire_api` and
`sapphire_worker` cannot forge either proof or global health. Pending manifests
on the protected target are excluded from healthy status until reconciliation
finishes their attestations.
Two scoped `SECURITY DEFINER` functions lock current human grants and the
candidate forecast row inside a decision transaction. Execute rights go to
`sapphire_api` only; it receives no UPDATE grant on `forecasts` or
`human_station_grants`. The functions use fixed schema names and search path.
A revocation waits for an in-flight decision to commit, or wins before its
grant check.

### v1.0 headless subset (implemented, Plan 147 Slices A-E)

Plan 147 (v1.0-headless, per `docs/plans/106-v1-critical-path-roadmap.md` D6) implements a
**deliberately narrowed** subset of the full v1 authentication/authorization design below, ahead of
the human-session/dashboard stack. Everything in this subsection is REALIZED code; the rest of
§Authentication (v1) — OAuth2 sessions, TOTP MFA, JWT/refresh tokens, dashboard user management, the
5-role human matrix — remains the **v1.x target** and is not yet built.

- **Three HTTP roles**: `consumer` (read, station-scoped — the scope resolved in one of two
  `scope_mode`s, below), `reviewer` (read, scoped exactly like a consumer, plus the REVIEW routes —
  § Reviewer tokens below) and `admin` (read, unscoped + CLI token/tenant management). Plan 147 G4
  had *two* roles; Plan 401 D1 (owner, 2026-09-26) amends G4's **role list only** — GET-only (next
  bullet) stands for every token. No session roles, no `operator`/`forecaster` role.
- **Restricted DHM history**: `GET /api/v1/stations/{station_id}/observations`
  withholds Plan 268's delivery-tagged discharge rows from consumer tokens.
  The owner authorized private dashboard review on 2026-10-31: reviewer tokens
  can read these rows only for stations in their existing tenant-bound scope.
  Internal admin access is unchanged. This is not public-release permission;
  never replace a dashboard reviewer token with an admin token.
- **Access tokens are strictly GET-only** — no bearer key of any role may POST/PATCH/DELETE. The
  sole state-changing v0/v1.0 route, `POST /alerts/{id}/acknowledge`, is removed from the v1.0 surface
  (returns `501`); it returns with the Flow 3 dashboard + session tokens in v1.x.
- **Key hash: HMAC-SHA-256 + a server-side pepper** (see the § API key lifecycle correction below —
  this supersedes the bcrypt line in the general design).
- **Health exemption**: `GET /api/v1/health` is the ONLY unauthenticated route (shallow liveness —
  the Caddy/Compose healthcheck and startup ordering depend on it staying reachable pre-auth).
  `GET /api/v1/health/detail` is `admin`-only. There is no separate "health-reader" capability — an
  admin-scoped token is required, matching the existing trust model (prod shell access already implies
  this privilege level, § Bootstrap below). The host-level watchdog (`ops/watchdog.py`) presents an
  admin-scoped bearer token read from a **HOST secret file**, `./secrets/health_probe_token` (chmod
  600, NOT a Docker/Compose mount — the watchdog is a launchd host process, same convention as
  `./secrets/slack_webhook_url`). Missing/unreadable/empty falls back to the pre-existing unauthenticated
  probe-failure path (`found=False`), never a crash.
- **Dead-man's-switch ping URL (Plan 163)**: same HOST-secret-file convention as the two secrets
  above — `./secrets/deadman_url` (chmod 600, git-ignored). It is a **bearer capability**: anyone
  holding the URL can ping the external check and thereby *mask* an outage, so it is handled with the
  same care as the Slack webhook (never logged, never committed). Missing/empty/unreadable/undecodable
  ⇒ the watchdog emits no heartbeat and raises no error (feature-off by default in dev/CI, where the
  file is absent). All outbound HTTP call sites in `ops/watchdog.py` (health probe, BAFU-detail probe,
  Slack POST, dead-man POST) catch `httpx.HTTPError`, `httpx.InvalidURL` (verified NOT a subclass of
  `HTTPError`), `OSError` (covers `ssl.SSLError`/socket errors) and `UnicodeError` (malformed IDNA), plus
  a final defensive `except Exception` — never `BaseException` — so a malformed hand-pasted URL cannot
  kill a watchdog tick.
- **Every other endpoint requires a valid, non-expired, non-disabled key** — the JSON `/api/v1/...`
  API, the legacy `.json` exports, and every HTML router (`/tables/`, `/stations/`, `/forecasts/`,
  `/models/`, the dashboard). The legacy HTML/browser routers and the `.json` exports that share a
  router module with them are **admin-gated in full** (R3) rather than individually scope-filtered —
  the modern `/api/v1/stations|forecasts|alerts` JSON API is the one surface a `consumer` token
  reaches, with per-endpoint station-scope filtering. A `reviewer` token reaches that same surface,
  identically scoped, plus the REVIEW routes; never an admin-gated route.
- **Scope contract narrowed to the station axis only for v1.0.** § API key lifecycle below documents
  a 3-axis scope (station + parameter + geographic boundary) as the full v1 design; v1.0 implements
  **only** the station axis, resolved in one of two `scope_mode`s (Plan 215 D2.1): `'stations'` (the
  default) is a normalized `access_token_stations` join, not JSONB; `'tenant'` derives the scope from
  `stations.tenant_id` at load time instead — no materialised rows, so a station added to the tenant
  after the token is in scope immediately, at the cost of being unfiltered by network/station kind
  (`cicd.md` § access-token runbook). Parameter and geographic scoping are **deferred to v1.x**.
  The same rules apply to consumer and reviewer tokens: empty scope = the token sees nothing
  (fail-closed); out-of-scope station ids return 404 (not 403 — do not reveal existence), and so does
  an out-of-scope forecast id, with the same body as an absent one; a null (stationless)
  `station_id` (e.g. some `alerts` rows) is never in their scope either.
- **CORS**: `SAPPHIRE_CORS_ORIGINS="*"` is rejected at API startup once auth is enforced (a wildcard
  origin would let any site's JS ride a browser-held bearer token). Unset = no CORS middleware
  (same-origin only); set an explicit comma-separated origin list for a browser-based consumer.
- **`create-admin` / `create` / `create-reviewer` / `list` / `revoke` / `show` / `grant` /
  `revoke-station` / `set-scope-mode` CLI** — see § Initial deployment bootstrap below and `cicd.md`
  § access-token runbook. `show`/`grant`/`revoke-station`/`set-scope-mode` are Plan 215 (T1/T2/T6): a
  token's station scope now has a supported edit path, so scope-edit is **no longer** deferred to
  v1.x; they act on consumer and reviewer tokens alike. `create-reviewer` is Plan 401. In-place key
  **rotation** is still deferred; v1.0 rotation = `revoke` + `create`/`create-reviewer`
  (re-materializing the token's scope rows, or re-running `set-scope-mode` for a `'tenant'`-mode
  token).
- **Least-privilege DB roles are REALIZED** (Plan 147 Slice D — see § Least-privilege DB roles below):
  the app runs as scoped `sapphire_api`/`sapphire_worker` roles (never the owner/migration superuser),
  each with its own credential, per-table grants (not blanket `UPDATE`/`DELETE`), and no
  `CREATE`/`DROP`/cross-database access. `sapphire_prefect` remains the owner credential — a documented
  residual, not built by this slice.
- **Tenant write-isolation is REALIZED** (Plan 147 Slice E — see § Tenant write-isolation below): the
  flow/CLI write paths (station onboarding, group/model assignment, model promotion, incl. the
  scheduled `train_models_flow`) reject a cross-tenant write via a config-declared `WritePrincipal` —
  never a read-only access token, never the target row itself.
- **Deferred to v1.x** (not built by Plan 147): OAuth2 human sessions, TOTP MFA, JWT/refresh tokens,
  dashboard user management, the `forecaster`/`model-admin` session roles, `POST
  /forecasts/{id}/adjust`, `PATCH /forecasts/{id}/status`, `POST /alerts/{id}/acknowledge`, concurrent-
  session limits, account lockout, per-request `api_key_request` audit logging, parameter/geographic
  scope axes, in-place token rotation, and a distinct scoped `sapphire_prefect` role.

### Reviewer tokens (v1.0, Plan 401)

A `reviewer` token is the identity of one review dashboard (the Swiss/BAFU dashboard, the Nepal
dashboard) — one token per dashboard deployment, **held server-side by that dashboard**, never shipped
to a browser.

- **A consumer plus the REVIEW routes** (Plan 401 D2). A reviewer token is GET-only and tenant-bound,
  uses the consumer's scope rules unchanged (both `scope_mode`s, 404 for an out-of-scope station),
  reaches every PRINCIPAL route exactly as a consumer does, and additionally reaches routes gated
  **REVIEW** (`api/security.py::require_reviewer`, which admits `reviewer` and `admin` and refuses a
  `consumer` with 403). It never reaches an ADMIN route. No existing route was reclassified; the first
  two REVIEW routes arrive with Plan 402 (`GET /api/v1/qc/rules`, `GET /api/v1/stations/{id}/skill`).
- **The REVIEW class.** `require_reviewer` checks the role only. Every REVIEW route serving station
  data applies the principal's station scope itself — 404 on detail routes, filtering on collections.
  A REVIEW route serving forecast values withholds those values and the flag `detail` from reviewer
  tokens where Plan 341's publication gate is active, still returning the rule fields (Plan 404 D4);
  admins keep full access there (Plan 341). `GET /api/v1/qc/rules` without `station_id` is
  deployment-global and station-agnostic (no scope check applies — it carries no station data); with
  `station_id` it is station-scoped exactly like any other detail route: 404 for an out-of-scope or
  unknown station (D15). `GET /api/v1/stations/{id}/skill` is station-scoped the same way.
- **No unpublished forecasts, no writes.** Where Plan 341's gate is active a reviewer token is gated
  exactly like a consumer on the forecast routes; only Plan 341 may change that default. Publishing
  and withdrawal are a named, signed-in person's act (Plan 341), never a token's (Plan 401 D3).
- **Tenant binding (Plan 401 D4, confirming Plan 268 D11).** A token is bound to one tenant for life
  and cannot span or change tenants — `grant` refuses a station from another tenant. A dashboard token
  may use `scope_mode = tenant` **only when every station in its tenant belongs to that dashboard's
  client**; until then it uses `scope_mode = stations` with an explicit station list. The Swiss
  dashboard's token (tenant `sapphire`) therefore stays in `stations` mode while any non-Swiss station
  remains in `sapphire`. The Nepal dashboard's token binds to the DHM tenant only. Admin tokens stay
  global (no tenant, no station scope).
- **Rollback.** An image older than Plan 401 cannot parse the role: `cicd.md` § Rollback deletes every
  reviewer token before such an image starts; migration `0061`'s downgrade refuses while one exists.

### Tenant write-isolation (v1.0, Plan 147 Slice E)

Write authority on the flow/CLI write paths (onboarding, group creation and group/model assignment, model promotion) is
**config-declared, never derived from the target row and never from a read-only access token** (G3/G6).
A separate principal kind — distinct from the three HTTP read roles above.

- **`[deployment]` config block** (`config.toml`): `writable_tenants = ["<code>", ...]` (one or more
  tenant codes this host may write to) OR `global_admin = true` (an unscoped host — mutually exclusive
  with `writable_tenants`), plus an optional `operator = "<handle>"` label. Parsed by
  `config/deployment_identity.py`; every declared code is resolved against the `tenants` table at
  principal-resolution time — an unknown code is a hard `ConfigurationError`, not a silent skip.
- **Tenants are declared, not seeded (Plan 513).** Migration `0041` seeds only `sapphire`; every other tenant
  is declared per host as `[tenants.<code>]` (`name`, never an id) in the host's overlay and created by the
  `init` step `cli/provision_tenants.py` (idempotent, one transaction, name conflict aborts). Declaring a tenant
  is provisioning: it never widens or narrows `writable_tenants` (a different setting). The import CLI
  has no tenant-creating command (Plan 510 removed `bootstrap-tenant`): the tenant exists before any
  operator job runs, and the `stations`/`replace`/`qc` commands only look it up by code.
- **`WritePrincipal`** (`types/write_principal.py`): `WritePrincipal(id: PrincipalId | None, tenant_id:
  TenantId | None)`. `PrincipalId = NewType("PrincipalId", str)` is the config operator handle — never a
  `UserId`/UUID, never an `AccessTokenId`. `tenant_id=None` = unscoped/global-admin (may write to any
  tenant); a set `tenant_id` binds every write to that one tenant.
  - **Interactive CLI / flow param**: an explicit `--tenant <code>` (or `tenant_code=` flow parameter)
    is validated against the host's `writable_tenants` (bypassed for `global_admin`) and resolved to a
    `TenantId`. Absent, a single-writable-tenant host binds its sole tenant; a `global_admin` host is
    unscoped; a host declaring more than one writable tenant with no explicit code is ambiguous and
    raises.
  - **Scheduled `train_models_flow`**: builds exactly ONE run principal from config **before**
    `_determine_scope_task` selects any training unit — never from `unit.station_id`/`unit.group_id`.
    `scope.units` is then filtered to that principal's tenant; a foreign-tenant unit already in scope is
    **skipped-with-audit**, never trained/promoted. One scheduled deployment per tenant (or an
    explicitly-declared `global_admin` run that trains across tenants).
- **Enforcement** (`services/write_principal.py::enforce_tenant_isolation`, called at every write
  chokepoint — `services/training.py::promote_artifact`/`store_and_promote_artifact`,
  `services/model_onboarding.py::create_station_assignment`/`create_group_assignment`,
  `services/onboarding.py::onboard_from_camelsch`, and
  `scripts/create_station_group.py::apply_station_group` plus its CLI pre-check): a target whose `tenant_id` differs from the
  principal's raises `TenantIsolationError` **before** any domain-state write, and persists a
  `system`-actor `audit_log` rejection row (operator handle + both tenant ids in `detail` — `actor_id`
  stays `NULL`, a config operator is not a `UserId`/`AccessTokenId`). An unscoped (`global_admin`)
  principal bypasses the check.
- **Promotion provenance**: a successful promotion writes a `MODEL_PROMOTED` `audit_log` row
  (`actor_type='system'`, `detail.operator`/`detail.tenant_id`). `model_artifacts.promoted_by` (the
  legacy nullable UUID column) stays `NULL` in v1.0 headless — a config-string `PrincipalId` does not
  fit a UUID column; it is reserved for the v1.x human-session `UserId`.
- **Read isolation is explicitly OUT of scope** (D4): Slice C's per-key station-scope filtering already
  bounds what a `consumer` token can read; this slice is write-isolation only.

### Session-based authentication (human users)

Human sign-in is NOT implemented inside the API: there are no in-API passwords, TOTP
seeds, HS256 session tokens, refresh cookies or `refresh_tokens` table (the earlier draft
of this section described them; it was removed 2026-12-14 because it contradicted the
shipped verifier). The API only verifies IdP-issued RS256/ES256 bearer tokens (see
"CHWRR named-human foundation" above); passwords, lockout, refresh and logout belong to
the identity provider. The MVP provider is Keycloak (§ Local human sign-in below). The
second-factor policy is the `SAPPHIRE_HUMAN_REQUIRE_MFA` switch above: keep it `true`
before any external exposure.

### Local human sign-in (Keycloak overlay, plan 2026-12-09-local-human-sign-in, M2)

Opt-in overlay `docker-compose.keycloak.yml`: a digest-pinned Keycloak 26.8.2-5 container (rehearsed 2026-12-15; updated through Dependabot, each bump needs a rehearsal; 26.4.7 was dropped: CVE-2026-7507, login-restart session fixation, is fixed upstream only from 26.6.2; the 26.4.12 fix is a Red Hat build, no upstream 26.4.x tag exists past 26.4.7) on
`backend` + `frontend` (it needs postgres and Caddy), `cap_drop: ALL`, `no-new-privileges`,
1 GB memory ceiling, DB and bootstrap-admin passwords as Docker secrets read by a shell
wrapper (never `environment:`). Hardening deferred by the plan: `read_only` filesystem,
own network segment. Internal network only; second factor off (owner decision 2026-12-14).

- **HTTPS on its own host name.** The Caddyfile has a separate site block
  `{$KEYCLOAK_HOST}:{$KEYCLOAK_PORT:443}` with `tls internal` (Caddy's built-in local CA),
  gzip, and no CSP of the default site (Keycloak sets its own). The default host is the
  inert `keycloak.internal.invalid`, so with the overlay off nothing can reach it. Port 80
  only redirects. Cookies are `Secure` and `HttpOnly`; Keycloak issues `SameSite=None`.
- **Allowlist, then 404 (R2).** Only `/realms/sapphire/protocol/openid-connect/*`,
  `/realms/sapphire/login-actions/*`, `/realms/sapphire/.well-known/*` and `/resources/*`
  are proxied. The admin console, master realm, account console, client registration,
  health and metrics are never routed. Health/metrics are on Keycloak's management port
  9000 (not published). Administration uses a loopback-only published port over an SSH
  tunnel (`KC_HOSTNAME_ADMIN=http://localhost:<KEYCLOAK_ADMIN_PORT>`). The browser admin
  console does NOT work there (tried in headless Chrome: its login and 3p-cookie check go
  to the public login host, where the proxy answers 404 for `master`), so admin tasks use
  the admin REST API through `scripts/idp_admin.py` (list-users, create-user,
  set-password, disable-user, create-admin, delete-user, enable-admin-events, key rotation
  actions, `scratch-diff`; passwords never in argv). The realm FILE is linted by
  `scripts/idp_realm_lint.py` (R6, in the unit suite: only the dashboard client enabled,
  no wildcard redirect, no direct-access/implicit flow, no `offline_access`, mapper set,
  events on). Operations, offboarding order, key rotation, upgrade diff and the R4 restore
  order with its rehearsal record: `docs/runbooks/sign-in-operations.md`.
  `tests/integration/test_idp_proxy_allowlist.py` runs the real Caddyfile against an echo
  upstream and asserts allowed paths reach it and 20 unwanted or traversal paths get 404.
- **One host name, one issuer (R1).** `KEYCLOAK_HOST` (and optional `KEYCLOAK_PORT`) feed
  `KC_HOSTNAME`, `SAPPHIRE_HUMAN_OIDC_ISSUER`, the JWKS URL and the Caddy network alias,
  so `iss` cannot drift. Keycloak drops `:443` from `iss`; any other port is part of it.
  `KC_HTTP_ENABLED=true`, `KC_PROXY_HEADERS=xforwarded`, `KC_HOSTNAME_STRICT=true`.
- **API trusts the proxy CA through one file (R1).** The verifier fetches the JWKS with
  `PyJWKClient` over urllib, so only `SSL_CERT_FILE` works, and it REPLACES the system
  bundle. `scripts/idp_ca_bundle.sh` copies only the public `root.crt` out of the
  `caddy_data` volume (which holds the CA and TLS private keys and is never mounted
  anywhere else) and writes `./certs/idp-ca-bundle.pem` = system CAs + root. The overlay
  bind-mounts that single file with `create_host_path: false` (a missing file fails
  loudly instead of becoming a directory). If `caddy_data` is lost the root changes:
  re-run the script and re-trust it on every viewing computer.
- **First run order.** (1) start the base stack: Caddy creates its CA on first load (its
  "failed to install root certificate" log line is expected inside a container); (2) run
  `scripts/idp_ca_bundle.sh`; (3) create `./secrets/keycloak_db_password` and
  `./secrets/keycloak_admin_password`, set `KEYCLOAK_HOST` and
  `SAPPHIRE_HUMAN_DASHBOARD_ORIGIN`, and start with
  `-f docker-compose.yml -f docker-compose.keycloak.yml`; `init` provisions the database
  role, the API gets the human-auth settings; (4) trust the root on the viewing computer.
  Dev Mac (trust once, system-wide, needs an administrator password; the owner runs it):
  `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain certs/idp-ca-bundle-root.crt`.
  `*.localhost` names resolve to the local machine in browsers; use `idp.localhost`.
- **Board and its API over HTTPS (2026-12-15).** Browser sign-in needs `crypto.subtle`
  (https or localhost only), so the data-quality board is served at
  `https://<DQ_BOARD_HOST>[:<DQ_BOARD_PORT>]/` from the same local CA as the login host (same
  `root.crt`; a leaf per host name). The Caddy block keeps the old controls: private source IPs
  only, `GET /` and `GET /board` only, 404 for the rest; the plain-http block is replaced (port
  80 for that name now 308-redirects to https). The board page calls the API from the browser, and
  an https page may not call a plain-http API (mixed content), so an optional second block
  `DQ_API_HOST` proxies `/api/v1/*` (private IPs only; same bearer auth as the default site) and
  nothing else; skip it if the base site is already https (`SAPPHIRE_DOMAIN`). The realm takes
  the board origin only through the import placeholder `${SAPPHIRE_HUMAN_DASHBOARD_ORIGIN}`
  (redirect URI `<origin>/`, web origin, post-logout URI): no wildcard in the file, the lint
  still passes, and the value is substituted by Keycloak when the realm is FIRST imported.
  Each viewing computer trusts the proxy root once (needs the root file, e.g.
  `certs/idp-ca-bundle-root.crt` after `scripts/idp_ca_bundle.sh`): macOS
  `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain certs/idp-ca-bundle-root.crt`;
  Debian/Ubuntu `sudo cp root.crt /usr/local/share/ca-certificates/sapphire-proxy-root.crt && sudo update-ca-certificates`
  (Chrome on Linux additionally: `certutil -d sql:$HOME/.pki/nssdb -A -t C,, -n sapphire-proxy -i root.crt`);
  Windows (administrator shell) `certutil -addstore -f Root root.crt`; Firefox: Settings, Certificates,
  Authorities, Import (or enterprise roots on). The root must be handed to staff over a trusted
  channel; whoever holds the root private key (inside `caddy_data`) can mint certificates for any
  name that computer visits, so never trust a root from a download link.
- **Own database role (R3).** `bootstrap-roles.sql` (run by `init` on every deploy, also on
  existing volumes) creates a non-superuser `keycloak` role owning only the `keycloak`
  database, only when the overlay supplies `SAPPHIRE_KEYCLOAK_DB_PASSWORD_FILE`; without
  it nothing is provisioned and nothing fails. PUBLIC `CONNECT` is revoked on `keycloak`
  and, **unconditionally on every host**, on `sapphire` (it already was on `prefect`), with
  explicit `GRANT CONNECT` to `sapphire_api`, `sapphire_worker`, `sapphire_backup`,
  `sapphire_operator`, `sapphire_publication_health` and `sapphire_bafu_maintenance`
  (the owner is a superuser). A new role that must reach `sapphire` needs its own grant;
  `tests/integration/db/test_sapphire_connect_matrix.py` walks every non-system role and
  fails on an unknown one.
- **Backup and restore order (R4).** The `keycloak` database holds password hashes, TOTP
  seeds and the realm signing key. The backup job (`flows/backup.py`) dumps it in the same
  run as `sapphire`, when the overlay sets `SAPPHIRE_BACKUP_KEYCLOAK_PGDATABASE`, to
  `keycloak_<timestamp>_<id>.dump` on the same (encrypted, separately mounted) backup
  volume with its own retention, using its OWN read-only login `sapphire_keycloak_backup`
  (`pg_read_all_data`, `CONNECT` on `keycloak` only, own secret `keycloak_backup_db_password`,
  provisioned only when the overlay supplies it). `sapphire_backup` cannot connect to
  `keycloak`, and the new role cannot connect to `sapphire` (connect-matrix test). A restored `sapphire` database can reactivate someone disabled since the dump,
  so `docs/runbooks/sign-in-offboarding-list.txt` records every offboarding (person, time,
  operator) outside the database. Restore: restore both databases, start the API with
  `SAPPHIRE_HUMAN_OIDC_*` unset (human sign-in answers 503), replay the list through the
  CLI `disable`, only then reopen. A restore rolls the signing key back. The rehearsal is M3.
- **Realm.** `config/keycloak/sapphire-realm.json` is imported only when the realm does not
  exist yet (`--import-realm`, IGNORE_EXISTING): the dashboard client only (public, code +
  PKCE S256, exact redirect and web origin from `SAPPHIRE_HUMAN_DASHBOARD_ORIGIN`, no
  direct-access grants), audience mapper, static `nbf` mapper (Keycloak emits none; the
  `iat`/`exp` window still binds), 300 s access tokens, brute-force lockout, 12-character
  password policy. `VERIFY_PROFILE` is disabled because hydrologists have no email (no
  email reset in the MVP). The TOTP flow arrives with M3.
- **First admin.** `./secrets/keycloak_admin_password` bootstraps `bootstrap-admin` once;
  with `scripts/idp_admin.py` run `create-admin` twice for two named administrators,
  `delete-user --realm master bootstrap-admin`, then the secret file is inert (M3 runbook: `docs/runbooks/sign-in-operations.md`; removing the mount is the M5 wrapper item).
  Create a hydrologist with `create-user`; its printed id is the `sub` for
  `hydrologists create --subject`. Offboarding: the CLI `disable <local user UUID>` first,
  then `disable-user`; record both ids in the offboarding list.
- **Realm back doors closed.** The built-in `admin-cli` client (password grants on the
  public token endpoint) is disabled in the `sapphire` realm, and the dashboard's default
  and optional scopes exclude `offline_access` (no offline tokens that outlive the 12 h
  session). The M3 lint must therefore allow disabled built-in clients.
- **Nightly dump failure mode.** With the overlay on but the `keycloak` database not yet
  initialised (init has not run with the secret), the Keycloak dump validation fails loudly
  AFTER the `sapphire` dump is published; the Prefect run fails, the sapphire dump stays.
- **Deploy note: PUBLIC CONNECT revoke.** The unconditional `REVOKE CONNECT ON DATABASE
  sapphire FROM PUBLIC` locks out any hand-created role on any host, and any role merged
  before this change needs its own `GRANT CONNECT` in `bootstrap-roles.sql` (this PR's
  matrix test fails on an unknown role). Check hosts for hand-made roles before deploying.

#### Known limits of the Keycloak overlay (MVP, internal network only)

- **Host disk encryption is REQUIRED** on any host running the overlay (FileVault on the
  Mac mini, LUKS on Linux). The Keycloak dump is a raw `pg_dump` archive on the ordinary
  backups volume: it holds password hashes, TOTP seeds and the realm signing key, and
  nothing else encrypts it.
- The `keycloak` role keeps the default `CONNECT` on the stock `postgres` and `template1`
  databases (catalog metadata only, no application data). The DB password appears in the
  psql argument list and statement logs inside the short-lived `init` container (existing
  pattern for every role). Generate it alphanumeric only (`openssl rand -hex 24`):
  verified, Keycloak expands `${...}` inside config values (`KC_*=a${HOME}b` became
  `a/opt/keycloakb`), so a password containing `${` would be corrupted.
- The watchdog only checks `sapphire_*.dump`; a failing Keycloak dump is visible in Prefect
  only. With a retention of two, two failed IdP nights can prune the last good pair.
- After rebuilding `certs/idp-ca-bundle.pem` the API container must be recreated
  (`docker compose up -d --force-recreate api`): the single-file bind mount keeps the old
  inode.
- Keycloak 26.8.2-5 (digest-pinned, rehearsed 2026-12-15) replaces 26.4.7, which is affected by CVE-2026-7507; Dependabot bumps it and each bump needs a rehearsal.
- The Keycloak backup login (`sapphire_keycloak_backup`) uses `pg_read_all_data`, which in
  PostgreSQL also covers the cluster-wide `pg_authid` (password verifiers of every login) from
  its one allowed database; `sapphire_backup` has the same exposure. Accepted for the MVP
  (internal network, secrets in files); before any exposure replace it with explicit SELECT
  grants on the Keycloak tables. Smaller, same status: an already-open session survives a
  CONNECT revoke, the login can create large objects in `keycloak` (default PUBLIC rights),
  and the connect matrix does not seed the pre-change grant or a password rotation.

### API key authentication (external consumers)

- Long-lived bearer tokens, scoped to read-only endpoints.
- Stored hashed — **HMAC-SHA-256 over the raw key with a server-side pepper** (`access_token_pepper`,
  a dedicated Docker secret; corrects an earlier bcrypt draft — bcrypt buys no margin over a fast
  keyed hash for a high-entropy random secret but adds real per-request CPU on the hot auth path at
  project scale). Matches the `refresh_tokens` SHA-256 precedent above. A `pepper_version` column is
  the forward hook for v1.x zero-downtime dual-pepper rotation; v1.0 rotation is documented in
  `cicd.md` (all-token-reissue). Plain-text token shown once at creation, never stored.
- Scoped per consumer: station list, parameter list, geographic boundary (the full v1 design — v1.0
  implements the station axis only, see § v1.0 headless subset above).
- API keys cannot trigger flows, modify forecasts, or access audit logs.
- Rotation: org admin can regenerate; old key invalidated immediately. v1.0: `revoke` + `create`
  (CLI) re-materializing scope; in-place rotation is v1.x.

### Endpoint classification

All state-changing routes (POST, PATCH, DELETE) require a session token — never an API key. API keys are GET-only.

## Initial deployment bootstrap

The authorization matrix requires an org admin to create users (`POST /api/v1/users`), but someone must create the first org admin. This section defines that bootstrap process.

### Prerequisites

The hydromet IT team deploys the stack independently, following the deployment guide. No involvement from the SAPPHIRE development team is required. The IT team must:

1. Provision a VM (Ubuntu, Docker, Caddy)
2. Create the `./secrets/` directory and generate all required secrets (see § Secrets management)
3. Run `docker compose up` and verify `GET /api/v1/health` returns OK

At this point the system is running with zero users.

### Seeding the first org admin

A one-time CLI command, run directly on the server via `docker compose exec`. This is the only path that bypasses the authentication system.

```
docker compose exec api /entrypoint.sh python -m sapphire_flow.cli.access_tokens create-admin \
    --name "<display name>"
# `/entrypoint.sh` supplies DATABASE_URL (docker compose exec bypasses the ENTRYPOINT);
# create-admin takes only --name (+ optional --expires-days), no --username.
```

The command:
1. Creates a user record with role `org_admin`
2. Generates a temporary password (printed to stdout, single use)
3. Generates a TOTP secret (displayed as QR code or base32 string for authenticator app)
4. Records the creation event in `audit_log`

On first login, the org admin must change the temporary password.

This command requires shell access to the production VM — equivalent to reading `/run/secrets/` directly. It is not a backdoor; it is a structured bootstrap that demands the same privilege level as direct database access.

**v1.0 headless implementation (Plan 147 Slice C):** at that stage there was no `users` table (§ v1.0 headless
subset above) — the ACTUAL bootstrap command mints an **unscoped admin ACCESS TOKEN**, not a
user+password+TOTP record:

```
docker compose exec api python -m sapphire_flow.cli.access_tokens create-admin \
    --name "<operator/purpose label>"
```

Prints the raw bearer key once (never persisted/logged) and writes exactly one `API_KEY_CREATED`
`audit_log` row (`actor_type='system'`) in the same transaction as the token insert. Same trust
model as above: requires shell access to the production VM (`docker compose exec`), which already
implies reading `/run/secrets/` directly (including `access_token_pepper`). Ongoing token management
(`create` for scoped consumer tokens, `create-reviewer` for review-dashboard tokens, `list`,
`revoke`, and the scope verbs) uses the same module — see § API key lifecycle management below.

### User onboarding (post-bootstrap)

After the first org admin exists, all subsequent user management goes through the API/dashboard:

| Action | Who | How |
|---|---|---|
| Create IT admin, model admin, forecaster accounts | Org admin | `POST /api/v1/users` via dashboard |
| Create API keys for external consumers | Org admin | `POST /api/v1/access-tokens` via dashboard |
| Unlock locked accounts | Org admin | Dashboard or API |
| Disable/remove users | Org admin | Dashboard or API |

Each new user receives a temporary password and TOTP setup instructions. The org admin never sees or sets the user's permanent password.

### VM hardening (IT team responsibility)

The following are infrastructure-level security measures — the IT team's responsibility, not the application's. The deployment guide documents them as recommendations. SAPPHIRE Flow does not implement, enforce, or verify any of these — they are outside the application boundary.

| Recommendation | Purpose | Priority |
|---|---|---|
| **SSH key-only authentication** | Disable password-based SSH. Primary attack surface for an on-prem VM. | Critical |
| **SSH IP allowlisting** | Restrict SSH access to known IP ranges (office network, VPN gateway). Example: `ufw allow from 192.168.x.0/24 to any port 22; ufw deny 22`. Ideally, SSH only via VPN — no direct SSH from the internet. | Critical |
| **fail2ban** | Blocks IPs after repeated failed SSH attempts. Complements IP allowlisting. | High |
| **`auditd`** | OS-level audit logging of SSH sessions, `sudo` usage, file access. Feeds into SIEM if available. | High |
| **Full disk encryption (LUKS)** | Protects against physical disk theft. Requires manual unlock or TPM on reboot. | High |
| **`./secrets/` file permissions** | `chmod 600`, owned by root. Prevents other OS users from reading secrets on the host. **Linux cloud hosts (Plan 511):** bind-mounted secrets keep host ownership and the containers drop capabilities, so the directory is `750 root:docker` and the files `644` root-owned — the directory, not the file mode, excludes other users (`docs/deployment/nepal-cloud-host.md` § 2; to be confirmed at first boot). | High |
| **Firewall** | Only port 443 (HTTPS) and SSH open. All other ports blocked at the OS level (in addition to Docker network isolation). | Critical |
| **Unattended upgrades** | Automatic OS security patches. | High |
| **`pgaudit` extension** | PostgreSQL audit logging of all SQL queries. Detects direct database access that bypasses the application API. See "Threat model" section below. | Recommended |

Application-level encryption of secrets files (e.g., SOPS, age) is not used — the decryption key would need to be co-located on the same machine, adding complexity without meaningful security gain. Docker secrets (tmpfs, never on disk inside containers) is the application's security boundary.

### Operational independence

The hydromet IT team operates the system without the SAPPHIRE development team. The deployment guide covers:
- Stack deployment and upgrades
- VM hardening (see above)
- First admin creation (CLI)
- Backup verification and restore procedures
- Secret rotation
- Monitoring and alerting setup

The org admin (a hydromet staff member) manages all user accounts through the dashboard. No CLI access is needed after the initial bootstrap.

## Authorization matrix

> **v1-only**: The entire authorization matrix applies from v1. v0 has no authentication or authorization.
>
> **v1.0 headless REALIZED status (Plan 147 Slice C, Plan 401):** only the **API consumer** column
> (renamed `consumer` in code) and the **Reviewer token** column (`reviewer`, Plan 401) are
> implemented, plus an unscoped `admin` role not shown as a separate column below. Every `Org admin`/`IT admin`/`Model admin`/`Forecaster` column, and every row that is
> exclusively a human-session route (`POST /forecasts/{id}/adjust`, `PATCH /forecasts/{id}/status`,
> the flow-trigger/model-artifact-status routes, all `/users`/`/access-tokens` HTTP management routes),
> is the **v1.x target** — v1.0 access-token CLI (`create`/`create-reviewer`/`list`/`revoke`/
> `create-admin`) replaces the `/access-tokens` HTTP surface for now. `POST /alerts/{id}/acknowledge` is unreachable in v1.0 (501)
> regardless of role. `GET /api/v1/health/detail` is `admin`-only in v1.0 (not IT-admin-only as drawn
> below — there is no IT-admin role yet).

Role-to-endpoint mapping. Enforced via FastAPI dependency injection (`Depends(require_role(...))`), not frontend visibility.

| Endpoint pattern | Org admin | IT admin | Model admin | Forecaster | API consumer | Reviewer token |
|---|---|---|---|---|---|---|
| `GET /api/v1/stations` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `GET /api/v1/stations/{id}/forecasts` (published) | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `GET /api/v1/stations/{id}/forecasts` (all statuses) | ✓ | ✓ | ✓ | ✓ | — | — |
| `GET /api/v1/stations/{id}/observations` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `GET /api/v1/alerts` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| REVIEW routes (Plan 402: `GET /api/v1/qc/rules`, `GET /api/v1/stations/{id}/skill`; Plan 545 M3: `GET /api/v1/stations/{id}/level-correction/diagnosis`; Plan 808: `GET /api/v1/stations/{id}/bafu-forecast-runs` and `/closest`) | v1.x | v1.x | v1.x | v1.x | — | ✓ |
| `POST /api/v1/forecasts/{id}/adjust` | — | — | — | ✓ | — | — |
| `PATCH /api/v1/forecasts/{id}/status` | — | — | — | ✓ | — | — |
| `POST /api/v1/alerts/{id}/acknowledge` | — | — | ✓ | ✓ | — | — |
| `POST /api/v1/flows/ingest/trigger` | — | ✓ | ✓ | — | — | — |
| `POST /api/v1/flows/train/trigger` | — | — | ✓ | — | — | — |
| `PATCH /api/v1/model-artifacts/{id}/status` | — | — | ✓ | — | — | — |
| `GET /api/v1/health` (public) | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `GET /api/v1/health/detail` | ✓ | ✓ | — | — | — | — |
| `POST /api/v1/users` | ✓ | — | — | — | — | — |
| `GET /api/v1/users` | ✓ | — | — | — | — | — |
| `PATCH /api/v1/users/{id}` | ✓ | — | — | — | — | — |
| `POST /api/v1/access-tokens` | ✓ | — | — | — | — | — |
| `GET /api/v1/access-tokens` | ✓ | — | — | — | — | — |
| `DELETE /api/v1/access-tokens/{id}` | ✓ | — | — | — | — | — |
| `POST /api/v1/access-tokens/{id}/regenerate` | ✓ | — | — | — | — | — |
| `PATCH /api/v1/users/me/password` | ✓ | ✓ | ✓ | ✓ | — | — |

**Reviewer token column (Plan 401):** a reviewer gets consumer access plus the REVIEW class and the scoped restricted-DHM-history permission described above; an admin token also reaches REVIEW routes; human-role access to them (`v1.x`) is decided with the session stack. "All statuses" stays `—` for a reviewer where Plan 341's publication gate is active (§ Reviewer tokens).

**API consumer scope filtering**: A `✓` for an API consumer (or a reviewer token, scoped identically) means the endpoint is accessible, not that the consumer sees all data. Responses are filtered server-side by the token's `scope` (see `access_tokens.scope` in architecture-context.md § Authentication schemas). A consumer scoped to specific stations receives only those stations from `GET /api/v1/stations`, only their forecasts, observations, and alerts. Requests for out-of-scope station IDs return 404. Human roles (org admin through forecaster) are unscoped — they see all data.

### Input-quality visibility (Plan 253 OD-2 — supersedes Plan 023:128-143)

Plan 023 required the threshold-bearing `input_quality`/`input_quality_flags` detail to be
role-filtered once authorization existed, on the assumption a `forecaster`/`operator` role would
exist to filter *to*. Only the HTTP token roles `consumer`, `reviewer` (Plan 401) and `admin` were
built (v1.0 headless subset above), and there is no forecaster/operator role. The owner decided (2026-09-04) the thresholds are not
sensitive and that a forecaster looking at a degraded forecast needs to see why: `input_quality` and
`input_quality_flags` are visible, unfiltered, to **every authenticated role** —
`GET /api/v1/stations/{id}/forecasts` and `GET /api/v1/forecasts/{id}` both expose them to
`consumer`, `reviewer` and `admin` alike. This knowingly supersedes 023:128-143 — record it here so the next
reader does not mistake the dropped prerequisite for an oversight.

**Plan 402 D13 (2026-09-26):** the same reasoning extends to QC. `ForecastSummary.qc_flags` /
`ForecastDetail.qc_flags` (added to routes consumers already read) and `ObservationResponse.qc_rule_version`
are visible, unfiltered, to **every authenticated role** — `consumer`, `reviewer` and `admin` alike. This
is the **one** change Plan 402 makes to what a `consumer` token can read; every other new field/route in
that plan is either REVIEW-gated (`/qc/rules`, `/skill`) or additive-and-already-visible.

**Plan 402 D6 — carried forward, not decided here.** The Nepal region-bundle draft forbids copying QC
flag `detail` verbatim for restricted DHM data. Under Plan 401 D12 the Swiss dashboard cannot see Nepal
stations, and the Nepal dashboard sees only its own client's data — so the exposure left is to a
**Nepal consumer token** (a third party): observation flag `detail` today, and forecast flag `detail`
after Plan 402 T3 (the latter includes observation-derived baseline statistics for
`climatology_outlier`). **Before DHM observations are readable by a Nepal consumer token, the owner
must decide whether observation and forecast flag `detail` is stripped for consumers on that network**
(recorded in Plan 143, DHM onboarding).

**Plan 404 D4 (2026-09-26) — a new route-matrix class, REVIEW_OR_HUMAN.**
`GET /api/v1/stations/{id}/rejected-forecasts` admits a reviewer or admin
service token (the same two roles as REVIEW) OR a named human with a
current station `review` grant (Plan 341). One route-level dependency,
`api/review_auth.py::require_reviewer_or_human`, decides which verifier to
call from the bearer's SHAPE alone — exactly one `.` (a service token,
`prefix.secret`, both `secrets.token_urlsafe` output, which never contains
a dot itself) calls `require_principal`/`require_reviewer`; exactly two
`.` (three JWT segments) calls `require_human_principal`; any other shape,
or either verifier's own failure (including human auth being disabled —
`require_human_principal`'s 503 never reaches the caller), is the SAME
`401` body — no fallback from one verifier to the other. Registered on its
own router, deliberately OUTSIDE Plan 402's `require_reviewer` router
(`api/__init__.py`), since it admits a principal kind that dependency does
not. Where Plan 341's tenant publication gate is active
(`services/publication_gate.py::publication_gate_active`), a **reviewer**
service token's items are withheld (`withheld: true`, `values: null`,
every flag's `detail: null`) — **admin** tokens and a **granted human**
always see the full record; a **consumer** token gets `403`, a revoked
grant or out-of-scope/unknown station `404`. `tests/unit/api/test_security.py`'s
route-matrix (`_classify_routes`, `TestRouteAuthMatrixExhaustive`) carries
this class and pins the route's classification.

## Secrets management

Email and SMS notifications are out of scope through v1 (see `docs/handover/data-flows.md`). Alert consumers can poll the API; outbound delivery on the SAPPHIRE side is webhook-only.

The [profile rehearsal preview](../deployment/profile-rehearsal.md) reads only
selected nonsecret inputs, rejects `.env` and declared credential-delivery aliases,
and emits no executable recipe or daemon calls. Explicit runtime generates five
independent test deliveries in a private workspace, without reading real deliveries.
It starts only fresh owned resources on a dedicated local daemon, with no published
ports or external networks. The tenant-scoped temporary consumer token stays inside
one guarded API process. Recovery rechecks daemon and project/run labels per
removal; private generated inputs are erased even when Docker cleanup fails.
Original credentials, unrelated resources and images are never removed.

### Production (Docker Compose)

All secrets use Docker secrets (`secrets:` block in `docker-compose.yml`). Mounted as files at `/run/secrets/` and read at startup. Application code reads secrets from file paths, never from environment variables in production.

Required secrets:
- `db_password` — PostgreSQL password for application users
- `sapphire_api_db_password`, `sapphire_worker_db_password`, `sapphire_backup_db_password` — the distinct passwords of the least-privilege `sapphire_api`, `sapphire_worker` and `sapphire_backup` database roles (Plan 147 Slice D; Plan 162 T1). All three are declared in the base `docker-compose.yml` and mounted into `init`, which bootstraps the roles, so a stack cannot start without them. Generate each independently of `db_password`.
- Build-time secrets (environment-sourced, never on disk): `recap_dg_client_token` and `aquacast_token`, needed to build the images (`docs/deployment/nepal-cloud-host.md`).
- `access_token_pepper` — server-side pepper for `access_tokens.token_hash` (Plan 147 Slice C, REALIZED). Mounted only into the `api` service (auth verification + the token-management CLI, run via `docker compose exec api`). The API refuses to boot without it (fail-closed, no unpeppered fallback).
- `secret_key` — JWT signing key (read from `/run/secrets/secret_key`, referenced as `SECRET_KEY` in application config) *(v1)*
- `totp_encryption_key` — Fernet key for encrypting TOTP seeds at rest (see § TOTP secret encryption) *(v1)*
- `sapphire_dg_api_key` — recap Data Gateway API key (**Nepal v1 only**). Declared NOT in the base `docker-compose.yml` but in the Nepal overlay `docker-compose.recap.yml` (Plan 082 Task 2A): it adds the top-level `secrets.sapphire_dg_api_key.file: ./secrets/sapphire_dg_api_key` and the secret ref on both `prefect-worker` and `prefect-worker-ingest` (Compose merges service `secrets` additively). Nepal deploys start with `docker compose -f docker-compose.yml -f docker-compose.recap.yml up`. **Swiss deployments omit the overlay** (plain `docker compose up`) and therefore need **no `./secrets/sapphire_dg_api_key` file at all** — the Recap adapters are never constructed on Swiss (Task 2C/2D `type` selector), and the base compose declares no such secret to resolve. Read at runtime via `config.recap_gateway.load_recap_api_key()`, which then reads the file named by `RECAP_API_KEY_FILE` (empty/unreadable is an error) and finally the `RECAP_API_KEY` env var for local dev (same pattern as `db_password`/`DB_PASSWORD` in `docker/entrypoint.sh`).
- `backup_repo_password` — restic repository password *(v1)*

### Development

Keep credentials outside the repository, for example under
`~/.config/sapphire-flow/secrets/`. The maintained
[delivery instructions](../secrets-bootstrap.md) describe all five current
runtime files, independent password generation, supported characters and reader
permissions. Existing Compose runbooks can use a gitignored `secrets` symlink;
external profiles select delivery paths explicitly. Neither approach stores
credential values in the repository.

Some existing readers have environment fallbacks for local development. Those do
not replace the new installation's explicit file-delivery contract. Its
[preview](../deployment/profile-installation.md) does not read secrets or verify
runtime permissions. Explicit install checks consumer readability and read-only
mounts before entrypoints run. Protected salted fingerprints gate explicit restart;
missing files cannot fall back to ambient secret values. Installation API probes
use a temporary scoped token with verified revocation; read-only verify never
mints one. Secret-manager server automation remains separate work.

### Rotation

- `secret_key`: rotated annually and after any suspected compromise. Rotation procedure: generate new key, deploy, old JWTs expire naturally (30 min).
- API keys: rotated per consumer's request or when compromise is suspected. Org admin regenerates via dashboard (v1.x); v1.0 = `revoke` + `create` (or `create-reviewer`) CLI, re-materializing scope.
- `access_token_pepper` (Plan 147 Slice C, REALIZED): v1.0 rotation is **all-token-reissue** — the key set is tiny (a handful of Nepal/Swiss consumer, reviewer and admin keys). Deploy the new pepper, then `revoke` + `create`/`create-reviewer`/`create-admin` every existing key, by its role (re-materializing each key's station scope). The `pepper_version` column is the forward hook for v1.x zero-downtime dual-pepper rotation (validate against `{current, previous}`, then lazily re-hash) — not implemented in v0/v1.0. Runbook: `cicd.md` § Access-token pepper + probe-token rotation.
- `db_password`: rotated annually. Requires coordinated restart of all application containers.
- `totp_encryption_key`: rotated rarely (requires re-encrypting all `users.totp_secret` values). Rotation procedure: generate new key, run migration script to decrypt-with-old / encrypt-with-new, deploy new key, verify TOTP login works.
- External API keys (`sapphire_dg_api_key`): rotated per provider schedule.

> **v1-only**: TOTP/MFA is deferred to v1. This section applies from v1 onwards.

### TOTP secret encryption at rest

TOTP seeds (`users.totp_secret`) are encrypted at rest using Fernet symmetric encryption (`cryptography` library, AES-128-CBC + HMAC-SHA256). The encryption key is a dedicated Docker secret (`totp_encryption_key`), separate from the JWT signing key (`secret_key`).

**Why a dedicated key**: Compromising `secret_key` (e.g., via a leaked JWT or log exposure) allows JWT forgery but does not expose TOTP seeds. An attacker with SQL-level access (SQL injection, compromised read-only DB user) can read `totp_secret` column values but cannot decrypt them without filesystem access to `/run/secrets/totp_encryption_key`. This preserves MFA as a second factor even when the database is partially compromised.

**Encryption flow**:
- On user creation: generate TOTP seed → display to user (QR code / base32) → encrypt with `totp_encryption_key` → store ciphertext in `users.totp_secret`.
- On login TOTP verification: read ciphertext from DB → decrypt with `totp_encryption_key` → verify TOTP code → discard plaintext.

**Key generation**: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Store the output in `./secrets/totp_encryption_key`.

**Limitation**: An attacker with root access to the host VM can read both the DB and `/run/secrets/totp_encryption_key`, defeating this protection. This is consistent with the threat model (§ Threat model: host compromise) — application-level encryption protects against DB-level compromise, not host-level compromise.

> **v1-only**: API key management is deferred to v1 (no auth in v0).

## API key lifecycle management

### Dashboard view

The org admin dashboard includes an API key management page showing all tokens (active and revoked). Columns:

| Column | Source |
|---|---|
| Consumer name | `access_tokens.consumer_name` |
| Created | `access_tokens.created_at` |
| Last used | `access_tokens.last_used_at` |
| Requests (30d) | Count from `audit_log` WHERE `event_type = 'api_key_request'` AND `target_id = token.id` AND `created_at > now() - 30d` |
| Scope summary | `access_tokens.scope` (stations, parameters, boundary) |
| Status | Active / Revoked / Inactive (never used or unused >90 days) |

Available actions: revoke, regenerate (rotate), edit scope.

### Usage tracking

`access_tokens.last_used_at` is updated by the API middleware on each authenticated request. This is a single-column UPDATE — lightweight and sufficient for the dashboard view. Historical usage counts are derived from `audit_log` (event type `api_key_request`), which already records every authenticated request.

### Automated alerts

A scheduled Prefect task (daily, low priority) checks API key health and records administrative alerts for the org admin via the webhook notification channel and/or `pipeline_health`. Alert triggers:

| Trigger | Condition | Action |
|---|---|---|
| Unused key | `last_used_at` is NULL or >90 days ago | Webhook / pipeline_health: "API key for *{consumer}* has not been used in 90 days. Review?" |
| Key age | `created_at` >1 year ago AND not regenerated | Webhook / pipeline_health: "API key for *{consumer}* is over 1 year old. Consider rotation." |
| Usage spike | Requests in last 24h >10x the 30-day daily average | Webhook / pipeline_health: "API key for *{consumer}* made {n} requests today (normal: ~{avg}/day)." |

These use the existing notification infrastructure (webhook channel, notification adapters). See architecture-context.md § Notification channels → Alert categories.

> **v1-only** (v0-scope.md §A10): v0 uses simple pg_dump backups. restic encryption is deferred to v1.

Plan 340 T2's interim CHWRR evidence bundle is a host-side operation. It does
not mount the Docker socket or the broad-read backup credential into a model
worker. The backup worker reads the database; the forecast worker has only
INSERT on the append-only attestation table. The host operator exports Docker
images and must place the bundle on a separately mounted, access-restricted,
encrypted backup volume before publication is enabled. Dumps and manifests are
created with owner-only file permissions. The Mac mini has no such volume, so
its CHWRR publication gate remains closed. The DHM target and encryption setup
must be verified during deployment; this interim bundle does not claim restic
encryption.
The host `assess` read path uses the backup role and validates hashes on the
protected volume. That volume is not mounted into the API; Plan 341 may expose
only the derived status through an authenticated route.
Plan 340 records no hydrologist publish decision and grants no forecast-evidence
API write path. Treat evidence snapshots, artifact bytes, dumps and image
archives as operationally sensitive: keep the protected target encrypted and
access-restricted, and return only status, attestation identity and reasons in
future review responses. A valid capture or attestation is not a substitute for
the live protected-backup health check before CHWRR publication is activated.

## Backup encryption

Handled by `restic` — encrypts all backup data at rest with AES-256-CTR. The repository password (`backup_repo_password`) is available on the VM at runtime as a Docker secret (mounted in-memory via tmpfs, never on disk inside containers) — restic needs it for every backup and restore operation.

A **recovery copy** of the password must be stored separately from the VM, so that backups can be decrypted if the VM is lost:
- Stored in the IT admin's password manager or printed and stored offline
- For Nepal: two copies — one with DHM IT admin, one with project team

See architecture-context.md § Backup and disaster recovery for backup contents and schedule.

## Rate limiting and brute-force protection

Implemented in Caddy (reverse proxy), not in FastAPI — blocks at the network edge before Python is involved.

### Rate limits

| Endpoint pattern | Limit | Scope |
|---|---|---|
| `POST /api/v1/auth/*` | 5 requests / 15 min | Per IP |
| `GET /api/v1/health` (public, unauthenticated) | 60 requests / min | Per IP |
| `GET /api/v1/*/export` (CSV) | 10 requests / min | Per API key |
| All other authenticated `GET` | 120 requests / min | Per API key or session |
| All `POST/PATCH` | 30 requests / min | Per session |

Exceeded requests receive HTTP 429 with `Retry-After` header. Unauthenticated requests to non-public endpoints are rejected with 401 before rate limit evaluation. Rate limits are documented in the API reference (see API documentation) so consumers can implement backoff.

### Account lockout

- 5 consecutive failed login attempts → account locked for 15 minutes
- 10 consecutive failures → account locked until org admin unlocks
- All failed login attempts logged to `audit_log` with IP address and timestamp

## CORS policy

`allow_origins` is an explicit list — never `*`. Configured via the `SAPPHIRE_CORS_ORIGINS` env var
(comma-separated origins; `config.toml`'s `[api.cors]` block is the forward-looking config-file carrier,
not yet wired).

> **Plan 147 Slice C (REALIZED, supersedes the v0 exception below):** now that auth is enforced,
> `SAPPHIRE_CORS_ORIGINS="*"` is **rejected at API startup** — a wildcard origin would let any site's
> JS ride a browser-held bearer token. `docker-compose.yml` defaults to an EMPTY value (no CORS
> middleware — same-origin only), not `*`. Set an explicit comma-separated origin list for a
> browser-based consumer.
>
> **Historical v0 exception** (v0-scope.md §J, no longer in effect): v0 had no auth, no dashboard, and
> no sensitive consumers, so a wildcard default was acceptable. That precondition ended with Plan 147.

Production `allow_origins` should include:
- Dashboard origin (same host) — once the v1.x dashboard exists
- Registered origins of known API consumers (Bipad portal, DHM dashboard)

### CSRF protection

Explicit CSRF tokens are not used. The combination of existing controls is sufficient:

1. **SameSite=Strict cookies**: refresh tokens are never sent on cross-origin requests, so a malicious site cannot trigger authenticated state-changing requests.
2. **CORS policy**: explicit `allow_origins` list prevents cross-origin `XMLHttpRequest` / `fetch` (which HTMX uses internally).
3. **JWT in Authorization header**: access tokens are sent as `Authorization: Bearer <token>`, not as cookies. Cross-origin requests cannot attach this header without CORS preflight approval.

The HTMX dashboard is same-origin — all `hx-post`/`hx-patch` requests go to the same host. A cross-origin attacker cannot forge these requests because the browser blocks both cookie attachment (SameSite) and header attachment (CORS).

## Container privilege model

All service containers:
- Use the Dockerfile's digest-pinned minimal base image (`python:3.14.11-slim`).
- Create a named non-root user in the Dockerfile (`RUN groupadd -g 1000 app && useradd -u 1000 -g 1000 -m app`)
- Use an entrypoint script that starts as root, fixes permissions on mounted volumes and secrets, then drops to the `app` user via `gosu` before executing the application (see "Entrypoint pattern" below)
- Drop all capabilities (`cap_drop: [ALL]` in `docker-compose.yml`)
- Read-only root filesystem where possible (`read_only: true`), with explicit `tmpfs` for writable paths. Code that resolves paths under the data root must tolerate this — see the `resolve_data_dir` invariant in `docs/conventions.md` § Invariants.
- Docker socket is never mounted in application containers

### Capabilities

All service containers start from `cap_drop: [ALL]` and add back only the narrow capabilities each service needs. The entrypoint pattern (see below) starts as root, fixes permissions on mounted volumes / secrets, then `gosu app`-drops to UID 1000 — the few `cap_add` entries below are what keeps that boot sequence functional while preserving the least-privilege invariant.

Accepted per-service `cap_add` set (see `docker-compose.yml`):

| Capability | Services | Justification |
|---|---|---|
| `SETUID` | postgres, prefect-worker, api, init | Required for the entrypoint's `gosu app` user drop. Without SETUID the process cannot change UID even from root. |
| `SETGID` | postgres, prefect-worker, api, init | Same rationale — `gosu` sets both UID and GID. |
| `CHOWN` | postgres, prefect-worker, api, init | Required to `chown app:app` named-volume mount points at first boot. Named volumes are root-owned by Docker; without CHOWN the entrypoint cannot transfer ownership to the non-root `app` user. `init` technically mounts only `config.toml` today, but keeps CHOWN for service-set parity and forward-proofing. |
| `FOWNER` | postgres, prefect-worker, api, init | Once volumes accumulate state, the entrypoint's `chown` must succeed over files with arbitrary non-root owners — FOWNER lets root perform chmod/chown irrespective of file UID. Pairs with CHOWN. |
| `DAC_OVERRIDE` | postgres | Postgres-specific: allows bypassing file read/write/execute permission checks during init-db bootstrapping (pre-existing, inherited from the upstream `postgres` image). |
| `NET_BIND_SERVICE` | caddy | Lets a non-root caddy process bind ports 80/443 (privileged ports < 1024). |

All other capabilities remain dropped. Any new `cap_add` entry requires a justification row here plus a corresponding cross-reference from the service's `docker-compose.yml` block.

Documentation landed via Plan 060 (`docs/plans/archive/060-a3-prefect-deployment-compat-sweep.md`). The `CHOWN` + `FOWNER` additions themselves landed via commit `289c5f8` (Plan 058 scope-creep into infra).

### Entrypoint pattern

Containers start as root only during the entrypoint, then drop privileges before running the application. This is necessary because Docker Compose secrets `uid`/`gid`/`mode` options only work in Swarm mode — they are silently ignored in standalone Compose ([compose#9648](https://github.com/docker/compose/issues/9648), [compose#13287](https://github.com/docker/compose/issues/13287)). The actual mount mode may be `0400` (root-only) instead of the documented `0444`, breaking non-root access.

```dockerfile
# Dockerfile
FROM python:3.14.11-slim
RUN groupadd -g 1000 app && useradd -u 1000 -g 1000 -m app
RUN apt-get update && apt-get install -y --no-install-recommends gosu && rm -rf /var/lib/apt/lists/*
COPY --chown=app:app . /app
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "sapphire_flow"]
```

```bash
#!/bin/sh
# entrypoint.sh — runs as root, then drops to app user
set -e
chown -R app:app /run/secrets 2>/dev/null || true
chown app:app /data/nwp_grids 2>/dev/null || true
mkdir -p /tmp/sapphire_nwp && chown app:app /tmp/sapphire_nwp
exec gosu app "$@"
```

The application process never runs as root. The `gosu` exec replaces the entrypoint process entirely — no root process remains.

### Cross-platform UID/GID compatibility (Mac development, Linux deployment)

Docker Desktop for Mac runs containers in a Linux VM with a VirtioFS translation layer that automatically remaps file ownership. This masks UID/GID mismatch problems that will surface on Linux deployment. Known issues: [docker/for-mac#6243](https://github.com/docker/for-mac/issues/6243), [#6812](https://github.com/docker/for-mac/issues/6812), [#7415](https://github.com/docker/for-mac/issues/7415).

Rules to ensure Mac/Linux consistency:
- **Hardcode UID 1000:1000 in the Dockerfile** — do not use runtime `user:` overrides in `docker-compose.yml`
- **Create a named user** (`app`), not just a numeric UID — some tools require an entry in `/etc/passwd`
- **Use named volumes** (not bind mounts) for persistent data to avoid host UID conflicts. Exception: dev-only overlays may bind-mount read-only static reference datasets (e.g. CAMELS-CH via `CAMELS_CH_HOST_DIR`) — the `:ro` mode sidesteps UID-write collisions. Production and staging overlays use named volumes or controlled host paths per the Mac-mini runbook.
- **Use the entrypoint pattern** above to fix permissions at startup, regardless of how Docker mounted them
- **Do not use** `uid`/`gid`/`mode` in Docker Compose secrets definitions — they only work in Swarm mode
- **Test in Linux CI** (GitHub Actions) — Mac development will hide permission bugs

### Docker secrets access

Read-only secret mounts cannot be repaired by the entrypoint's attempted `chown`.
Deliver files readable by their actual consumers before starting services; see
[delivery permissions](../secrets-bootstrap.md#delivery-and-access). Do not rely
on Compose secret `uid`/`gid` declarations to rewrite host-file ownership or grant
write access so that the entrypoint can change administrator-owned deliveries.

### Volume permissions

- `/data/artifacts/` — read-only for `api` container, read-write for `prefect-worker-training` only; read-only for `prefect-worker-ops` and `prefect-worker-hindcast`
- `/data/nwp_grids/` — read-write for `prefect-worker` (v0); not mounted in `api` container (no direct NWP grid access via API)
- `/data/cold/` — read-only for `api` container, read-write for `prefect-worker-ops` (archival task) *(v1, §A2)*; read-only for `prefect-worker-hindcast`

### Upstream images running as root

`prefect-server` uses `prefecthq/prefect:3-python3.11`, which has no `USER` directive (verified 2026-04-20 via `docker run --rm prefecthq/prefect:3-python3.11 id` → `uid=0(root)`). The Prefect project ships no non-root image tag.

Compensating controls already in place: `cap_drop: [ALL]`, no host port binding in the base compose file, `backend`-only network after Plan 049 C1.

Do **not** add a `user:` override in `docker-compose.yml` — this is forbidden by the rule above. The write-path footprint is now known and settled by **Plan 103**: `PREFECT_HOME=/tmp/prefect` on the three Prefect-client services (`prefect-worker`, `prefect-worker-ingest`, `init` — **not** `api`, which is HTTP-only and imports no Prefect client), landing on the writable `/tmp` tmpfs each already has. This is CLI-profile / local result-persistence scratch only — durable orchestration state stays in Postgres (`prefect-server`). Re-evaluate this `user:`-override prohibition only if a `-nonroot` upstream tag or community non-root image appears.

## Supply chain

This section is the **canonical policy source** for supply-chain controls across third-party inputs that ship into the built image or run in CI. `docs/standards/cicd.md` summarises the operational workflow and points back here rather than duplicating the policy surface.

The goal is *attributable* risk — when a CVE lands or a build breaks, `git log` should answer "what changed and when?" for every high-leverage external input. The controls below pin what we can pin by immutable identifier, scan what we cannot, and document the residual risk where live feeds remain unavoidable.

### Root build backend provenance

The root package uses exact pinned isolated build backend inputs in `[build-system].requires`.
`setuptools`, `setuptools-scm`, `packaging`, and `vcs-versioning` are the only root build-backend pins.
Changing `[build-system]` or future `[tool.uv].build-constraint-dependencies` is a dependency-safety REVIEW event because build backends execute during package construction.
Do not duplicate these pins in a second build-constraint list unless a future plan makes that list the single source of truth.

Release-version metadata is generated by `setuptools-scm` into `src/sapphire_flow/_version.py`.
That file is ignored by Git and Docker context filtering.
Docker and CI builds that do not have authoritative tag history must set `SETUPTOOLS_SCM_PRETEND_VERSION_FOR_SAPPHIRE_FLOW` from the verified full source SHA or release version.
Credential values remain BuildKit secrets or existing Git credentials; they are not build args, labels, cache keys, or receipt fields.
Image proof commands inspect a mutable local tag only to capture the immutable image ID, then run label, runtime, resource, and optional-dependency capability probes against that image ID with the non-root app user and the package Python entrypoint. The Aquacast proof must import `aquacast` and `torch`, then verify the supported SAP3 shim registration classes (`CmalPoolPT`/`CmalSmall`) rather than a nonexistent discovery module. They must not require database credentials, host mounts, or `PYTHONPATH` shortcuts.

Release identity trust model: release tags and the `release-state` ref are intentionally unsigned (`commit.gpgsign=false`, `tag.gpgSign=false`) so deterministic helper objects can be reproduced. Authenticity therefore rests on GitHub repository access control for pushing `refs/tags/v*`, `refs/heads/release-state`, and `main`; this document does not claim or verify any specific ref-protection rule. The helper's destination checks protect against local URL rewrite or credential-redirection mistakes before publication, but they are not a substitute for repository access control or owner review.


The Plan521 bump wrapper runs with an existing Python interpreter and `-I`, using only
stdlib code and this checkout's fixed tools directory. Its child environment retains
only `PATH`, `HOME`, `TMPDIR`, `TEMP`, `TMP`, `SYSTEMROOT`, `WINDIR`, `LANG`, and `LC_ALL`,
plus explicit Git no-user-config/no-replace/no-grafts/no-prompt settings. `HOME` supports
normal tool/cache discovery; it is not `PYTHONHOME`, which is not forwarded. All other
keys, including uppercase/lowercase BUMPVERSION, UV, CA-file and proxy overrides, are
omitted. Native `--no-config --no-env-file --isolated`, explicit interpreter with no
Python downloads, public PyPI and disabled keyring bound tool resolution. No project
sync or dependency installation occurs inside the wrapper. The top-level developer
tool is pinned to 1.6.0; its recorded transitive dependency set may resolve differently
later. This bounded developer-tool risk is not a release-artifact reproducibility claim.

Raw working target/config must be regular files. The exact config schema permits only
the target rule and disabled commit/tag flags; no hooks, extra file rules or stored
current version. Validation occurs before no-op or execution. Git target reads require
regular blobs and exact canonical ASCII/LF bytes, without trimming or symlink following.
This assumes an owner-reviewed checkout and trusted interpreter/PATH/HOME; it does not
sandbox a malicious host or concurrent privileged writer. Owner base/CI freshness
checks before merge remain mandatory; no server-enforced protection is asserted.

### Python dependency policy

- Application/worker Prefect is pinned to `3.6.25` for CVE-2026-5366. Keep the
  existing FastAPI bound and Rich compatibility override. This application
  dependency change does not alter the separately pinned Prefect server image;
  the read-only server check reported `3.6.29`, above this finding's fixed-version
  threshold, not a general security-scan result. Both CI vulnerability gates must
  pass on the final lock and rebuilt application image; no exemption is added.
- `uv.lock` is committed. Resolver output is reproducible; `uv sync --frozen` is used in every CI workflow step that installs dependencies.
- The 2026-10-01 security update locks transitive `urllib3` to 2.8.0, addressing
  CVE-2026-97687 (HTTPS proxy TLS configuration override) and CVE-2026-97689
  (unbounded chunk-parser memory allocation). No scanner exemption is added;
  future dependency resolutions must continue to pass the vulnerability gates.
- `pyproject.toml` declares `[tool.uv] required-version = "==0.11.7"` so local `uv` binaries that drift from the repo-standard version fail fast rather than silently re-resolving.
- `pyproject.toml` declares PyPI as the default `[[tool.uv.index]]` and a second `pytorch-cpu` index (`https://download.pytorch.org/whl/cpu`, `explicit = true`), bound only to `torch` and `torchvision` on Linux through `[tool.uv.sources]`. Linux installs therefore take CPU-only wheels (no CUDA stack); macOS and Windows keep PyPI wheels. `explicit` means unrelated packages do not resolve from this index in normal uv project resolution (not a guarantee under pip or source-disabled resolution). Every wheel is hash-pinned in `uv.lock` and `uv sync --frozen` verifies it: this is integrity against the reviewed lock, not publisher authenticity. The lock's file URLs name a second host, `download-r2.pytorch.org`. The owner accepted both hosts on 2026-11-25 with the availability risk (if PyTorch moves or removes files, frozen installs fail) and no mirror. The dependency-safety gate reports REVIEW (never BLOCK) for any added, removed or changed package index (all of its keys, including `explicit` and `default`), package-to-index binding (including its `marker`), locked-package source kind or registry URL, or file host (sdist and wheel URL host), and for a lock or `pyproject.toml` that does not parse (`tools/dependency_safety.py`). It reports changes; it does not enforce an allow-list. Expected file hosts: `files.pythonhosted.org` for PyPI packages; `download.pytorch.org` and `download-r2.pytorch.org` only for the `+cpu` `torch` and `torchvision` entries. Linux GPU use needs a separate decision (see `docs/plans/2026-11-25-cpu-only-torch-linux.md`).
- Dependabot raises reviewed upgrade PRs across four ecosystems: `uv` (Python deps), `docker` (Dockerfile base images and `COPY --from=` stages), `docker-compose` (compose services), and `github-actions` (workflow `uses:` entries). Configuration lives at `.github/dependabot.yml`.

### Wheel-only dependency-update guard

A dedicated CI job runs a two-step install sequence. Step 1 = "the wheel-only guard": `uv sync --frozen --no-build --no-cache --no-install-project --no-install-package forecastinterface --no-install-package recap-dg-client`. This makes GitHub-hosted CI the first execution environment for dependency-update installs and fails if any non-excepted package version requires Python build-backend / sdist execution on the CI platform.

Step 2 = "post-guard temporary exception install": `uv sync --frozen --no-cache --no-install-project --reinstall-package forecastinterface --reinstall-package recap-dg-client`. This step is allowed to build only the two excepted packages, after the wheel-only guard has already checked every other locked dependency.

`--no-install-project` is required because the SAPPHIRE Flow root package is editable-only and has no published wheel — the project itself is never installed from an index. This does **not** weaken the guard: the third-party dependencies (the real concern for install-time code execution) are still exercised end-to-end.

**Documented source-build exceptions**: Plan 079 allows the temporary `forecastinterface` source build because it is first-party, public, pure Python, git-pinned to `v0.1.17` / `303aa422...`, and outside Plan 064's untrusted native-build threat model. The removal trigger is exact: remove this exception once ForecastInterface is published as a versioned wheel to a hydrosolutions package index and SAPPHIRE Flow migrates from the git pin to `forecastinterface==0.1.x`. `exactextract` may require a source build on `linux/arm64` in the Dockerfile builder stage. GitHub-hosted amd64 CI stays wheel-only except for the post-guard temporary `forecastinterface`/`recap-dg-client` installs. Any new source-build exception must be recorded in the implementation PR and in this section before merge.

**`recap-dg-client` distribution — LANDED (Plan 082 Task 2H)**: the `hydrosolutions/recap-dg-client` Data Gateway client is distributed by **git pin plus a scoped exception to the wheel-only guard** (`pyproject.toml` `[tool.uv.sources]`, rev `60e5d736dec663d013ce2c05a6f067b82254cd7f`), the same Plan 079-style bridge used for `forecastinterface`. Unlike `forecastinterface`, `recap-dg-client` is a **private** repository, so both GitHub-hosted CI (`lint`, `unit`, `integration-shard`, `wheel-only-guard` jobs) and the Docker builder stage need clone auth. This is provided by a single repo secret, **`RECAP_DG_CLIENT_TOKEN`**. **As of 2026-07-21 (Plan 137) this is a fine-grained PAT scoped to `hydrosolutions/recap-dg-client` ONLY with Contents:Read-only (+ Metadata:Read-only), expiring 2027-07-17** — replacing an earlier broad `gho_` gh-CLI OAuth token that had write access to all repos. **It must be set in BOTH the Actions secret store AND the Dependabot secret store** (Settings → Secrets and variables → Actions *and* → Dependabot): GitHub does NOT share Actions secrets with Dependabot-triggered workflow runs, so a Dependabot-store copy is required or every Dependabot PR's fresh-clone jobs (`wheel-only-guard`, `build-image-and-scan`) fail closed. Renewal: the PAT expires 2027-07-17 — re-mint + update both stores + the mac-mini `secrets/recap_dg_client_token` before then (or migrate to the removal trigger below). CI jobs rewrite `https://github.com/hydrosolutions/recap-dg-client.git` to an authenticated URL via `git config --global url.<...>.insteadOf`, scoped to that one repository URL — never a blanket github.com credential rewrite. The Docker builder stage uses a BuildKit `--mount=type=secret` instead (`docker build --secret id=recap_dg_client_token,env=RECAP_DG_CLIENT_TOKEN`), writing then deleting `/root/.gitconfig` within the same `RUN` so the token never lands in a committed image layer. **Removal trigger**: migrate off the git pin to a versioned **private-index wheel** (a Plan 080-style hydrosolutions package index) and drop both the source-build exception and the `RECAP_DG_CLIENT_TOKEN` secret once that wheel is published — tracked as an IT-specialist follow-up.

### Hosted-runner capacity exception

Only the disposable GitHub-hosted `aquacast-release-image-proof` job may prepare host
capacity. Its exact allowlist is `/usr/local/lib/android/sdk` and `/usr/share/dotnet`.
When cleanup is needed, the step rejects symlinks, canonical mismatches, unexpected
objects, and every mount at or below either root before either removal, then uses GNU
`rm --one-file-system`. At or above the 20 GB minimum it is a no-op and does not access
those roots. It is forbidden to touch the
checkout/workspace, `/opt/hostedtoolcache`, Docker data or caches, credentials, private
files, package-manager caches, or any discovered/arbitrary path. It is also forbidden on
self-hosted, local, staging, and production systems. A 20 GB free-space result is only a
minimum precondition; it does not establish image fit or replace build, scan, and identity
proof.

### Image pinning

Every externally-pulled image is pinned by **manifest-list digest** (not per-platform digest — the manifest-list resolves per-arch on pull, so the same pin works for both amd64 CI and arm64 Mac mini):

- `Dockerfile` (builder + runtime stages): `python:3.14.11-slim@sha256:...` and `ghcr.io/astral-sh/uv:0.11.7@sha256:...`
- `docker-compose.yml`: digest-pinned PostGIS, Prefect server and Caddy (`2.11.7`); the Compose file is authoritative for their exact versions and digests.
- `.github/workflows/ci.yml` integration-shard job `services.image`: `postgis/postgis:16-3.4@sha256:...` (must match the compose postgis digest to avoid silent integration/prod drift)
- `scripts/restore-rehearsal.sh` (`RESTORE_IMAGE`, Plan 162 T5): `postgis/postgis:16-3.4@sha256:44126d872...` — same pin, same vendor as the bullet above (see caveat + owner decision below).

⚠️ **Caveat found 2026-08-18 (Plan 162 T5 restore-path fix):**
`docker buildx imagetools inspect` on the `postgis/postgis:16-3.4@sha256:44126d872...` digest pinned in
`docker-compose.yml` / `ci.yml` (and, since, `restore-rehearsal.sh`) shows a **single-platform `linux/amd64`
manifest, not a manifest list** — and Docker Hub confirms `postgis/postgis` has never published an arm64 image
for **any** `16-3.4*` tag. So "the same pin works for both amd64 CI and arm64 Mac mini" does **not** hold for
that pin today; the mac-mini's Postgres container runs it under emulation. *(⛔ Terminology
corrected 2026-09-23: this said "production Postgres container". **There is no production
deployment** — the mini is a test/staging host, see the README. The emulation fact is unchanged.)*

**Owner decision (2026-08-18, same day, superseding an intermediate round of this fix):** an earlier round of
`restore-rehearsal.sh` re-pinned to `imresamu/postgis:16-3.4@sha256:6da75969...` instead — verified
(`imagetools inspect`) to be a genuine `linux/amd64` + `linux/arm64` manifest list, published by the same
maintainer who publishes the official `postgis/postgis` images. The owner reverted that: **keep the
already-vetted, compose-pinned vendor and accept the emulation** rather than move this container onto a second,
less-audited vendor namespace. Rationale: emulation costs speed only, not correctness; the two real deployment
targets (DHM, AWS) are x86 where `postgis/postgis` runs native, so this is a staging-only (arm64 mac-mini) cost;
and this container's whole job is to hold a fully-restored production dump, including every tenant's
access-token hashes, which is exactly the kind of container where introducing an additional, independently-less-
audited vendor is not worth it just to buy native arm64 on the mini. `restore-rehearsal.sh` keeps the
`RESTORE_IMAGE` override so anyone who wants a native-arm64 image locally can still opt in. Reconciling the
`docker-compose.yml` / `ci.yml` pin itself (same emulation trade-off, already accepted on the
staging host — ⛔ *this said "in production"; there is none*) is out of
scope here — that pin was never changed by T5.

Because this container holds a fully-restored, decrypted dump (including `access_tokens` — token hashes,
tenant_id, scopes across every tenant), `restore-rehearsal.sh` runs it with **`docker run --network none`**
regardless of which image pin is in effect. Nothing needs container-initiated network access — every
interaction is `docker exec` / `docker cp` from the host — so this closes the exfiltration path as
belt-and-braces alongside the already-vetted image pin, independent of the digest pin above.

The locally-built `sapphire-flow:${VERSION}` image used by the `worker`, `api`, and `init` services is **not** digest-pinned — it is built in this repo, not pulled.

Dependabot's Docker-related ecosystems raise digest-update PRs under review.

The final application image removes global pip and ensurepip completely, including
vendor libraries, metadata, launchers and bootstrap wheels. The builder and
application venv are unchanged. Runtime pip installation and default pip-seeded
venv creation are unsupported; rebuild the image to change dependencies. See
[October dependency maintenance](../deployment/dependency-maintenance-2026-10.md).

### CI action pinning

Every `uses:` entry in `.github/workflows/*.yml` is pinned by commit SHA with the version tag preserved as a trailing comment:

```yaml
uses: actions/checkout@<sha>  # v4.2.2
```

This closes the `tj-actions/changed-files` (Mar 2025) class of attack: action tags are mutable, SHAs are not. Dependabot's `github-actions` ecosystem keeps these current.

### uv toolchain pin

The repo-standard `uv` version is `0.11.7`. It is declared in **three places that must stay synchronised**:

1. `[tool.uv] required-version = "==0.11.7"` in `pyproject.toml` (local guardrail).
2. `COPY --from=ghcr.io/astral-sh/uv:0.11.7@sha256:... /uv /usr/local/bin/uv` in `Dockerfile` (both build stages).
3. `with: version: "0.11.7"` in every `astral-sh/setup-uv` step across `ci.yml` and `live-lindas-weekly.yml`.

Any `uv` bump must flow through all three; Dependabot's `docker` ecosystem raises the digest-update PR and the project-level `required-version` is updated in the same PR.

### CVE scanning layers

Two Trivy scans run in CI. Both fail the build on `HIGH,CRITICAL` with `--ignore-unfixed`:

- **`trivy fs`** in the lint tier — scans `uv.lock` and `pyproject.toml` without building the image. Fast feedback on dep-only PRs.
- **`trivy image`** post-build — scans the `sapphire-flow:ci-${{ github.sha }}` image produced by the CI build job. Catches OS-level CVEs (Debian + PGDG package layers) that `fs` mode cannot see.

Known-accepted CVEs live in `.trivyignore`. Every entry must carry a dated comment explaining why it is ignored and when to re-review — no undated entries.

The image scan (Plan 180) runs as scan-once/derive-many: `trivy image` writes one JSON
report (`ignore-unfixed: true`, all severities, non-gating); `trivy convert` then derives
the printed table (the gate — `--exit-code 1 --severity HIGH,CRITICAL`), the SARIF, and
uploads the SARIF to the GitHub Security tab via `github/codeql-action/upload-sarif`, on
both the pass and the fail path. Deriving every output from the same report is what makes
the printed table and the uploaded SARIF provably the same data as what failed the gate.
`upload-sarif` requires `security-events: write` on the job's `GITHUB_TOKEN`; the
`build-image-and-scan` job declares `permissions: {contents: read, security-events:
write}` explicitly rather than relying on the repository's ambient
default-workflow-permissions setting.

**Policy for a CVE with a fix we cannot adopt (Plan 180 D2/D3).** `ignore-unfixed: true`
already drops every CVE with no published fix before either scan can even report it, so
`.trivyignore` is never the right place for a "not fixed yet" case — that describes a
finding Trivy structurally cannot produce here. `.trivyignore` exists for the opposite
situation: a fix **is** published, but we cannot take it (the fix lives in a package
suite we do not track, or in a Python dependency we cannot move yet). Add a dated entry
with a re-review date. That re-review date is a dated **comment**, not an enforced
check — nothing currently re-checks it automatically or fails CI when it passes; a
comment does not expire by itself. Building an enforcement mechanism for it is a
deliberate scope decision to defer, not an oversight.

### Dependency-bump safety gate (Plan 119)

Green CI is not a merge criterion for dependency bumps that change stateful
or environment-coupled behaviour. Dependabot PR #78
(`postgis/postgis:16-3.4 → 17-3.4`) passed every CI check and was one click
from merge — yet merging it would have taken staging down, because a
PostgreSQL **major** version bump cannot boot against an existing PG16 data
directory without a migration (see Plan 118). CI is structurally blind to
this class: it always starts from an empty database and never sees a
persistent volume.

**Layered controls:**

1. **Prevention — Dependabot `ignore:` rules.** `.github/dependabot.yml`
   carries per-package `version-update:semver-major` (and, for the Python
   base image, `semver-minor` too — see below) `ignore:` rules for every
   image in `docker-compose.yml` that holds a persistent named volume:
   `postgis/postgis`, `prefecthq/prefect`, `caddy`. The dangerous PR simply
   never opens. Re-enabling an ignore rule is a deliberate, auditable
   commit (documented inline in `dependabot.yml`), not silent drift —
   e.g. the postgis rule is re-enabled together with the Plan 118 migration.
2. **Classifier — the `dependency-safety` job** (`.github/workflows/dependency-safety.yml`,
   logic in `tools/dependency_safety.py`). Prevention only binds
   Dependabot; a human hand-editing `docker-compose.yml`, `Dockerfile`, or
   `pyproject.toml` bypasses it entirely. The classifier is the
   defense-in-depth backstop for exactly those manual edits, plus the
   residual field (`requires-python`) Dependabot never touches at all. It
   triggers **unconditionally** on every `pull_request` (no `paths:`
   filter — see `cicd.md` § `dependency-safety.yml` for why) and diffs a
   fixed watched-file set against the PR base SHA:
   `docker-compose.yml`, `Dockerfile`, `pyproject.toml`, `uv.lock`,
   `.github/workflows/ci.yml`, **plus the gate's own self-policy files**
   (`tools/dependency_safety.py`, `.github/workflows/dependency-safety.yml`,
   `.github/dependabot.yml`, `.dependency-safety-allowlist`) — added in the
   2026-07-15 hardening so a PR cannot weaken the classifier, its trigger,
   Dependabot's ignore rules, or the override allowlist silently.

   **BLOCK** (job fails, with an actionable message pointing at the fix —
   e.g. Plan 118 for a postgis bump):
   - a **stateful-service image** major bump in `docker-compose.yml` —
     detected generically as any `image:` with a `volumes:` mount whose
     parsed version increased (no hardcoded per-image list);
   - a **Dockerfile base-image** change — for CPython's `X.Y.Z` tag scheme
     the risk axis is the **minor** (`Y`), not semver-major: `3.14 → 3.15`
     is major `3` on both sides yet is exactly the "CI may not even run
     3.15 yet" threat, so a generic "semver-major increased" test would
     miss it;
   - any **`requires-python`** change in `pyproject.toml`.

   **REVIEW** (job passes, writes an advisory notice to
   `$GITHUB_STEP_SUMMARY` — never a PR comment):
   - a change to **any of the gate's own self-policy files** (the classifier,
     its workflow, `dependabot.yml`, or `.dependency-safety-allowlist`) — so
     self-modification and allowlist edits are surfaced, never silent;
   - a change to the FI/recap git-pin or the `wheel-only-guard` machinery;
   - a **major** bump of a native/compiled-extension runtime dependency
     (`cfgrib`, `rioxarray`, `exactextract`, `forecastinterface`) — ABI/GDAL/
     wheel risk a fresh-env CI run may not surface. Ordinary pure-Python
     library majors (pandas, pydantic, …) are **not** flagged: the
     `unit`/`integration-shard` jobs already exercise them, and flagging every
     library major would reintroduce rubber-stamp fatigue for a risk PR #78
     did not demonstrate;
   - a postgis-major confined to `ci.yml`'s **ephemeral** `integration-shard`
     service container (`ci.yml:108`, no volume mount) — advisory only,
     with a "keep in lockstep with `docker-compose.yml`" note, since the
     data-directory break that motivates BLOCK cannot occur there.

   **ALLOW** (silent): patch/minor of a normal library, action patch bumps,
   dev-dependency patches.

   The version comparison always parses the machine-readable `image:`
   field value (before `@sha256:...`), **never** the trailing
   `# name:tag` comment — Dependabot does not keep that comment in sync
   (PR #78's branch left the comment reading the pre-bump tag), and a
   comment-reading classifier would have silently passed the one PR this
   gate exists to catch.

   **Override — committed allowlist, not a PR label.** `ci.yml`/
   `dependency-safety.yml` trigger only on `[opened, synchronize, reopened]`
   (no `types: [labeled]`), so a label applied to an already-open PR would
   not re-run the check — a BLOCK could never be cleared that way. Instead,
   clearing a BLOCK requires a committed, code-reviewed entry in
   `.dependency-safety-allowlist` (mirrors the `.trivyignore` precedent
   above): one finding key per line, with a dated justification comment.
   Pushing that commit re-runs the check via `synchronize` and leaves a
   durable audit trail in git history.

   **Enforcement status: advisory today.** `main` has no branch protection
   or rulesets (`gh api repos/hydrosolutions/SAPPHIRE_flow/branches/main/protection`
   → 404; `.../rulesets` → `[]`), so a BLOCK is a red check a human can
   still bypass. Making `dependency-safety` a required check needs
   repo-admin access and is an **owner-only manual action** — either full
   required-checks branch protection, or (recommended, narrower) a ruleset
   scoped to just this check:
   ```bash
   gh api --method POST repos/hydrosolutions/SAPPHIRE_flow/rulesets \
     -f name="dependency-safety required" \
     -f target="branch" \
     -f enforcement="active" \
     -f 'conditions[ref_name][include][]=refs/heads/main' \
     -f 'rules[][type]=required_status_checks' \
     -f 'rules[][parameters][required_status_checks][][context]=dependency-safety'
   ```
   (or Settings → Branches → Branch protection rules / Rulesets in the
   GitHub UI). Until that lands, treat a `dependency-safety` BLOCK the same
   as a manual policy gate: do not merge past it without the allowlist
   override.

3. **Out of scope (no Trivy duplication).** The gate does not diff
   `uv.lock` for transitive CVEs — the existing Trivy fs scan (below)
   already gates `HIGH`/`CRITICAL` fixable vulnerabilities on every PR. The
   residual gap (yanked-but-not-CVE releases) is mitigated by the 48 h
   Dependabot cooldown (`dependabot.yml`).

See `docs/plans/archive/119-dependency-bump-safety-gate.md` for the full design and
`docs/standards/cicd.md` § `dependency-safety.yml` for the workflow's
operational shape.

### SBOM generation

`syft` runs after the CI image build and emits a CycloneDX JSON SBOM (`sbom.cdx.json`) uploaded as a workflow artifact on every run. SBOM gives the repo immediate recoverability value: when a future CVE lands, the artifact answers "which historical image contains the affected library?".

Release attachment and registry attestation are future controls — deliberately deferred until an image-publish workflow exists. The SBOM artifact on every CI run is the v0 baseline.

**SBOM and `model_artifacts.sha256_hash` are complementary, not substitutes.** The per-image CycloneDX SBOM answers "which image ships library X?" when a CVE lands; the per-artifact `sha256_hash` (see §Model code trust boundary) protects the runtime integrity of a specific model artifact at load time. Different mechanisms, different purposes — neither replaces the other.

### Vendored PGDG signing key

The PostgreSQL Global Development Group signing key is vendored in the repo at `docker/keys/apt.postgresql.org.asc` (fingerprint `B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8`). The runtime stage of `Dockerfile` `COPY`s this file instead of fetching the key over the network at build time. Rotations are a deliberate reviewed change, not a trust-on-first-use fetch.

### Accepted residual risk — live OS-package feeds

`apt-get install` in the runtime stage still pulls from the live Debian and PGDG apt indexes. No snapshot pinning or internal mirror is attempted in v0 — the maintenance cost would be disproportionate to the marginal benefit at current scale. This residual drift is explicit and monitored via the post-build `trivy image` scan, which catches OS-level CVEs in whatever package set the build happens to pull.

If staging or Nepal deployment surfaces concrete drift-driven breakage, snapshot mirroring can be revisited as a follow-up plan.

## Model code trust boundary

Forecast models — including FI-wrapped ML models via `ForecastInterfaceAdapter` — execute
in the same worker process as DB connections and Docker secrets.

**Trust model:** Model packages are vetted by the IT team and installed at Docker image
build time via Python entry-point registry. No user-supplied or runtime-loaded model code
is permitted. Only registered entry points are discoverable by the model loading mechanism.

**In-process exposure:** The container privilege model (non-root, dropped capabilities)
limits host-level impact but does not isolate model code from in-process state. This is
an accepted risk given the trust model above.

**Artifact serialization preference hierarchy:** Model implementors must use safe serialization formats in priority order:

1. **Format-native serialization** — `numpy.savez_compressed` (linear/statistical models), XGBoost/LightGBM `save_model()`, TF SavedModel / `.keras`, PyTorch `safetensors` for `state_dict()`. Always preferred — these formats cannot execute arbitrary Python code on deserialization.
2. **`skops`** — for sklearn estimators. Preferred over joblib/pickle. Requires an explicit `trusted=[...]` type list in `deserialize_artifact()` to prevent type confusion attacks.
3. **Pickle** — permitted only when no safe alternative covers the use case. Requires explicit justification in the `deserialize_artifact()` docstring and IT review of the model package. Note: `joblib` is not a safe alternative — it uses pickle internally for Python objects.

SHA-256 hash verification (stored in `model_artifacts.sha256_hash`) is the primary artifact integrity control regardless of format. The preference hierarchy is defense-in-depth against deserialization attacks — it reduces but does not eliminate risk for formats lower in the hierarchy.

**Output validation:** Model outputs pass through `SanityCheckFailure` validation
(conventions.md §Custom exceptions) before DB insertion. This is a data integrity check,
not a security boundary — it rejects implausible values but does not sandbox model execution.

## Network policy

### Exposed ports (via Caddy)
- 443 (HTTPS) — the only externally reachable port
- **v0 exception**: Without `SAPPHIRE_DOMAIN`, Caddy serves plain HTTP on port 80. Set `SAPPHIRE_DOMAIN` to enable auto-TLS and restrict to 443-only.

### Internal only (Docker network, not exposed to host)
- PostgreSQL: 5432
- PgBouncer: 6432 *(v1, §A3)*
- Prefect server: 4200
- FastAPI: 8000

Prefect UI (port 4200) is accessible only via SSH tunnel: `ssh -L 4200:localhost:4200 user@vm`. Documented in operational runbook.

## Security headers

Configured in Caddy as global `header` directives. Applied to all responses.

| Header | Value | Purpose |
|---|---|---|
| `Strict-Transport-Security` | `max-age=63072000; includeSubDomains` | HSTS — forces HTTPS for 2 years. Caddy sets this automatically with auto-HTTPS; documented here for explicit confirmation. |
| `X-Content-Type-Options` | `nosniff` | Prevents MIME-type sniffing attacks. |
| `X-Frame-Options` | `DENY` | Prevents clickjacking via iframes. Redundant with CSP `frame-ancestors` but provides fallback for older browsers. |
| `Content-Security-Policy` | `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'` | Controls resource loading for the HTMX dashboard. `'unsafe-inline'` for styles only (HTMX swap operations may inject inline styles); scripts are strictly same-origin. |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | Limits referrer leakage to origin-only for cross-origin requests. |

API-only responses (JSON) benefit from `X-Content-Type-Options` and `Strict-Transport-Security`. The CSP is primarily relevant for the HTMX dashboard.

## Audit logging **(v1)**

> The `audit_log` table is created in v1; v0 relies on structured application logs for traceability.

**Implemented (Plan 147 Slice B, 2026-07-24):** the `audit_log` table (migration `0045`), its
role-independent append-only guard (migration `0046` — a `BEFORE UPDATE OR DELETE` trigger that
RAISEs for every role, including the table owner), and the `PgAuditLogStore` writer
(`store/audit_log_store.py`). **Append-only is now ALSO enforced by per-role grants (Plan 147 Slice
D, REALIZED):** `sapphire_api` and `sapphire_worker` both exist (`docker/bootstrap-roles.sql`) with
`INSERT`+`SELECT`-only on `audit_log` — defense-in-depth atop the role-independent trigger, not the
primary guarantee (the trigger alone already rejects `UPDATE`/`DELETE`/`TRUNCATE` for every role,
including the table owner). Access-token create/revoke (Slice C) stamp rows through this writer.
**Also REALIZED (Plan 147 Slice E):** the onboard/promote/assign write chokepoints
(`services/onboarding.py::onboard_from_camelsch`,
`services/training.py::promote_artifact`/`store_and_promote_artifact`,
`services/model_onboarding.py::create_station_assignment`/`create_group_assignment`) and the scheduled
`train_models_flow`'s foreign-tenant-unit skip all stamp `audit_log` rows through this writer — both
the success path (`STATION_ONBOARDED`/`MODEL_ASSIGNED`/`MODEL_PROMOTED`) and the tenant-mismatch
rejection path (`detail.outcome = "rejected_tenant_mismatch"` / `"skipped_foreign_tenant"`).

Records (`AuditEventType`, `types/enums.py`):
- All authentication events (login, logout, failed attempts, password changes) — v1.x, session auth
- All forecast status transitions (raw → reviewed → published) — v1.x
- All forecast adjustments (with forecaster ID and rationale) — v1.x
- All model promotion/rejection decisions (`MODEL_PROMOTED`/`MODEL_REJECTED`) — Slice E
- All API key creation/revocation (`API_KEY_CREATED`/`API_KEY_REVOKED`) — Slice C
- Station onboarding / model assignment (`STATION_ONBOARDED`/`MODEL_ASSIGNED`, additive members) — Slice E

Atomicity: each DISCRETE audited write — model promotion (`promote_artifact` /
`store_and_promote_artifact`) and station/group-model assignment (`create_station_assignment` /
`create_group_assignment`) — runs its domain mutation and its `audit_log` INSERT in ONE real
(non-AUTOCOMMIT) transaction, so a failed audit insert rolls the domain write back. The production
flow/service call sites own that transaction via the `AuditedWriter` seam (`store/audited_writer.py`),
which builds the mutation store(s) + `PgAuditLogStore` on ONE `engine.begin()` connection — no
repo-wide connection refactor (the Slice C token CLI does the same with its own `engine.begin()`
block). Non-audited flow work stays on the shared AUTOCOMMIT connection (`flows/_db.py`). Covered:
`train_models_flow` (store-and-promote), `onboard_model_flow` (promote, assignment), and the CAMELS-CH
batch's per-station STATION_ONBOARDED (the station-row `store_station`/`update_station` + its audit
row), per-station model assignment, and per-unit promotion/assignment (`onboard_from_camelsch` →
`_run_onboarding` / `onboard_model`). Each per-station / per-unit write is its OWN transaction — the
CAMELS-CH batch is deliberately NOT wrapped in a single transaction (a mid-batch failure must keep
already-onboarded stations), so partial-progress-on-failure is preserved. `STATION_ONBOARDED` is
therefore emitted PER STATION, atomically with that station's row write (there is no longer a single,
non-atomic, post-batch batch-summary audit row); observations/forcing/baselines/QC stay on AUTOCOMMIT
to preserve per-station resilience.

Rejection: Slice E's tenant-isolation check runs BEFORE any domain-state write is attempted, so a
rejection needs no rollback — it persists its rejection event (`detail.outcome =
"rejected_tenant_mismatch"` for onboard/promote/assign, `detail.outcome = "skipped_foreign_tenant"`
for the scheduled flow's unit filter) on the DURABLE (AUTOCOMMIT) connection — a separate,
independently-committed event that never rolls back with a write txn — and raises
`TenantIsolationError` fail-loud (never swallowed into a per-unit "failed" outcome), with no domain
change either way. `train_models_flow` pre-filters foreign-tenant units before the atomic write;
`onboard_model_flow` and the service `onboard_model` pre-authorize EACH unit on the durable connection
at the TOP of its iteration — before compatibility/training and before the FIRST store write — so a
foreign-tenant unit never leaves a durable TRAINING artifact/lineage row (and a skill-gate early-return
can never skip the check); `onboard_from_camelsch`/`_run_onboarding` additionally reject a cross-tenant
`(code, network)` collision (a batch that would otherwise flip an existing station's tenant) on the
durable connection before the update. A station update never changes a row's tenant.

Retention: permanent. Included in database backup.

## Least-privilege DB roles **(REALIZED, Plan 147 Slice D)**

The app no longer runs as the Postgres bootstrap superuser. `docker/bootstrap-roles.sql` (run
idempotently by the `init` service, as the DB owner, immediately after `alembic upgrade head`)
creates two scoped, non-superuser roles and grants them per-table:

- **`sapphire_api`** — connects as itself (`docker-compose.yml` `DATABASE_URL_TEMPLATE`), its own
  Docker secret (`sapphire_api_db_password`, distinct from the owner's `db_password`). Ordinary
  table SELECT excludes protected inputs; `forecasts` and `rejected_forecasts` use explicit
  safe-column SELECT without `input_lineage` (see the raw-lineage boundary below).
  `INSERT`/`UPDATE` on `access_tokens`; `INSERT`, `DELETE` on `access_token_stations`
  (`DELETE` added Plan 215 T7 — `revoke-station` and the `set-scope-mode ... tenant` cleanup both
  delete grant rows, running as this role); `INSERT`-only on `audit_log`. No write grant on any other
  domain table — matches the GET-only HTTP surface (G4).
- **`sapphire_worker`** — connects as itself (`prefect-worker`/`prefect-worker-ingest`), its own
  secret (`sapphire_worker_db_password`). Ordinary table SELECT excludes protected inputs and
  auth/identity tables; forecast parents use the same explicit safe-column SELECT, not raw
  lineage. Per-table `INSERT`/`UPDATE`/`DELETE` on the
  domain tables the flow/CLI write paths actually write (see `conventions.md` § Service users for the
  exact matrix); `INSERT`-only on `audit_log`. Plan 340 T1 also grants `INSERT` only on
  `forecast_evidence` and `forecast_evidence_blobs`. Migration 0057 rejects `UPDATE`, `DELETE` and
  `TRUNCATE` on both evidence tables for every role, including the owner. The API role has no
  evidence write grant; this slice adds no evidence endpoint.
- **Neither role** has `CREATE`/`DROP`/`CREATEDB`/`CREATEROLE`/superuser, and neither can `CONNECT` to
  the separate `prefect` database (`REVOKE CONNECT ... FROM PUBLIC` — revoking from the named role
  alone is insufficient, since every role implicitly inherits PUBLIC's ACL).
- **Migrations run as the owner** (`init`'s own `DATABASE_URL_TEMPLATE`, unchanged) — `sapphire_api`/
  `sapphire_worker` cannot run DDL, so a migration accidentally invoked under a scoped role fails
  closed rather than silently degrading privilege checking.
- **Credential separation**: the owner/migration secret (`db_password`) is mounted ONLY into `init`
  (which also needs the two scoped secrets, to bootstrap/rotate their passwords) and `postgres`/
  `prefect-server` (unchanged — `sapphire_prefect` is a documented residual, still the owner
  credential). `api`/`prefect-worker`/`prefect-worker-ingest` mount only their OWN role's secret —
  none can reconstruct the owner password.
- **Idempotent, converges fresh-volume AND in-place-upgrade deployments**: role creation is
  create-if-not-exists / else `ALTER ROLE ... PASSWORD`, and every `GRANT`/`REVOKE` is a no-op when
  already applied. Re-running `init` on an existing database (the standard upgrade procedure,
  `cicd.md`) re-applies the same bootstrap harmlessly and picks up a rotated password.
- **`sapphire_prefect` is UNCHANGED by this slice** — `prefect-server` still connects with the owner
  credential against the separate `prefect` database (`docker/init-db.sh`). Realizing a distinct
  scoped `sapphire_prefect` role is a documented residual, not built here.

### Three levels of database identity (Plan 510)

Migration 0099 additionally admits October delivered discharge at fifteen existing
CHWRR/DHM gauges. Only observation INSERT and QC-only UPDATE are allowed for that
delivery; its original values, identity and provenance are immutable to the operator.
October DELETE and rating writes remain refused. September behavior is unchanged.
All restricted observation reader exclusions cover both delivery IDs. See
[October discharge onboarding](../operations/nepal-discharge-onboarding.md).

No routine job runs on the owner (superuser) credential.

1. **The owner** — deploy time only: migrations, `docker/bootstrap-roles.sql`, and the declared tenants
   (Plan 513). Mounted only into `init`, `postgres` and `prefect-server` (the documented Prefect residual
   is not closed by this plan).
2. **The runtime roles** — `sapphire_api`, `sapphire_worker`. Grants unchanged by Plan 510.
3. **`sapphire_operator`** — a narrow, database-limited role for the rare DHM delivery replacement
   (`cli/import_dhm_delivery.py`: `stations`, `replace`, `qc`). It is always created `NOLOGIN`; a password
   exists only when the host deploys the `docker-compose.operator.yml` overlay (secret
   `./secrets/sapphire_operator_db_password`, consumed by `init` and the `operator` service only). The base
   compose file is unchanged and needs no such file.

**What the operator may do** (measured against a real Postgres by
`tests/integration/db/test_operator_grant_matrix.py` and compared with the real role in
`tests/integration/db/test_operator_role.py`; the matrix is `SELECT` on `tenants`; `SELECT`/`INSERT` on
`stations`; `SELECT`/`INSERT`/`DELETE` on `rating_curves`; `SELECT`/`INSERT`/`UPDATE`/`DELETE` on
`observations`; `INSERT` only on `audit_log` plus `USAGE` on `audit_log_id_seq`). `SELECT` on `tenants` and
`stations` is what the guard's own lookups need. The operator holds **no** `UPDATE`, `DELETE` or `TRUNCATE`
on `stations` or `tenants` and no `UPDATE` on `rating_curves`, no access to `observation_versions` (the
import writes none) and no `SELECT` on `audit_log`: the store drops the implicit `RETURNING` so an
`INSERT`-only role can append. Its `SELECT` reaches every tenant's rows; the guard limits integrity, not
confidentiality or availability (a role holding `DELETE`/`UPDATE` can still `LOCK TABLE` or
`SELECT ... FOR UPDATE` and block ingest, and advisory locks are open to any role).

**Manual staff-gauge stage (Plan 545 M0, migration `0103`).** `manual_stage_readings` is restricted DHM data
held outside `observations`. It is excluded from the blanket runtime `SELECT` in `bootstrap-roles.sql` and from
the admin table browser (`_PROTECTED_INPUT_TABLES`); `sapphire_api` gets one explicit `SELECT` (the later
diagnose endpoint) and `sapphire_worker` has none. The operator holds `SELECT`/`INSERT` on it plus
`UPDATE (superseded_at, superseded_by_delivery_id)` only (inside the `operator_guard_ok` block; the two
column ACL entries are the single permitted column grants in `test_operator_role.py`), no `DELETE`, and no
`UPDATE` of any stage or identity column. Tenant isolation is the database's, as for `observations`:
migration `0103` adds row triggers `trg_manual_stage_readings_operator_guard_insert`/`_update`
(`SECURITY INVOKER`, `WHEN (session_user = 'sapphire_operator')`, pinned `search_path`, function
`operator_guard_manual_stage_row`) refusing any row whose station is outside tenant `chwrr` and any UPDATE that
moves a row between stations, plus the shared `operator_guard_truncate` statement trigger. The bootstrap
counts these three with the 0067 triggers (13 in all) and grants the operator nothing if one is missing or
disabled; the update trigger also makes the supersede markers immutable (a set marker can never be cleared or
retargeted, and an UPDATE must set one); the command's `enforce_tenant_isolation` check remains in front. The import takes a station-keyed
advisory lock (`PgManualStageStore.lock_station`), never
`lock_tenant`, so live capture commits are not blocked.

Known limits (accepted for M0): (a) a direct-SQL partial supersede `UPDATE` by the operator role can surface the
failing row in PostgreSQL's server error detail (the operator already holds `SELECT` on the table, so no new
exposure); (b) the dry-run test does not check audit rollback through the CLI argument wiring; (c) the
changed-stage-reference rejection is tested with the fake store only.

**Level-correction diagnosis route (Plan 545 M3).** `GET /api/v1/stations/{id}/level-correction/diagnosis` is a REVIEW route
(`require_reviewer`: reviewer or admin; a consumer token gets 403) with station scope (404 out of scope) and a tenant check (a
tenant-bound token whose tenant differs from the station's gets 404; admin tokens are global, as elsewhere). It is the ONLY reader
of `manual_stage_readings` and `reference_daily_discharge`, as `sapphire_api` with its named `SELECT`s;
`tests/unit/test_restricted_reference_readers.py` fails when another module names either table. It writes no data (no audit row); the only write of the request is the usual
`last_used_at` stamp of authentication (`require_principal`), whose token-row lock lasts until the request ends. That
lock cannot be released early (the request connection is one `engine.begin()` transaction by design), so the analysis is
bounded: `SET LOCAL statement_timeout = '20s'`, a window and row caps, a candidate-pair cap and a Theil-Sen subsample. The
integration test asserts the request issues only SELECT, SET LOCAL and that one UPDATE. Every result that depends on the
unreadable feed offset carries `provisional: true` and the response lists `assumptions: ["feed_offset_assumed_zero"]`. Its discharge values are
restricted DHM data derived from rating tables, so the route is not part of the consumer or map contract.

**CHWRR daily-discharge reference (Plan 545 M0b, migration `0105`).** `reference_daily_discharge` holds delivered
CHWRR daily discharge (restricted DHM data) as a read-only reference for the diagnose comparison. It is the training
truth's copy, so it must never become an input by accident: it is not in `observations`, it is excluded from the blanket
runtime `SELECT` and from the admin table browser (`_PROTECTED_INPUT_TABLES`), `sapphire_worker` has no grant (so
training, QC, forecasting and polling cannot read it), and `sapphire_api` has one named `SELECT` used only by the
diagnose path. The operator holds `SELECT` and `INSERT` only (inside the `operator_guard_ok` block): no `UPDATE`, no
`DELETE`, no sequence. Migration `0105` adds `trg_reference_daily_discharge_operator_guard_insert` (function
`operator_guard_reference_discharge_row`, `SECURITY INVOKER`, `WHEN (session_user = 'sapphire_operator')`, pinned
`search_path`; refuses a station outside tenant `chwrr`) and the shared `operator_guard_truncate` trigger; the bootstrap
counts them (20 in all). The import takes the station-keyed advisory lock (`PgReferenceDischargeStore.lock_station`,
namespace `0x52454644`), never `lock_tenant`. The audit row carries the file digest, never values. A second table, `reference_discharge_deliveries` (same exclusions,
operator `SELECT, INSERT`, same tenant guard function), binds each delivery id to its file digest even when every day was
already stored. A cross-tenant refusal writes no audit row: the import is one transaction that the refusal rolls back, so a
row written there would vanish (the same reason `import_manual_stage` passes no audit store to the isolation check).

**Gauge zero points (gauge-link plan M2a, migration `0111`).** `gauge_locations` and `gauge_zero_points` are not
protected storage (elevations, status and a short note; the runtime logins read them through the blanket SELECT and
cannot write). The operator holds `SELECT, INSERT` on both and table `UPDATE` on `gauge_zero_points` only (no DELETE,
no TRUNCATE, no sequence), inside the `operator_guard_ok` block. Row triggers (`SECURITY INVOKER`, `WHEN (session_user =
'sapphire_operator')`, pinned `search_path`; functions `operator_guard_gauge_location_row` and
`operator_guard_gauge_zero_point_row`) refuse a station outside tenant `chwrr` on INSERT and UPDATE of either table and
an UPDATE that changes `id`, `location_id` or `gauge_kind` (zero points) or `id`, `station_id`, `tenant_id` (locations);
`BEFORE TRUNCATE` uses the shared `operator_guard_truncate`. The bootstrap counts the six triggers (26 in all). Values
are set on the hydrologist's written instruction (the `--note`); `updated_by` is the free-text operator handle, not a
verified person. Roles outside the operator (superuser, migrator) are not limited by the guards. No route writes these
tables.

Known limits of the gauge-zero-point guards (MVP, accepted): the bootstrap guard count can in theory be offset by a
reference-table guard set that is absent together with a surviving trigger (not a reachable state); the bootstrap's
check-then-grant is not atomic (it is operator-run during maintenance); the station advisory lock used by the command
assumes the default READ COMMITTED isolation.

**Correction writer (Stage 2 M2-write, migration `0112`, sign-in plan R5).** The API's level-correction write routes
connect as a separate LOGIN role, `sapphire_correction_writer`, never with `SET ROLE` or `SET SESSION AUTHORIZATION`
(the guards test `session_user`; a unit test greps the pool code and an integration test shows a `SET ROLE` write is
not guarded). The role is created `NOLOGIN` with no password on every bootstrap and gets `LOGIN` and a password only when
`docker-compose.correction-writer.yml` mounts `sapphire_correction_writer_db_password` (that overlay mounts it into
`init` and `api` only, never the base file). Every bootstrap first sets the role NOLOGIN and ends its sessions. With it
NOLOGIN the API has no writer pool and the write routes answer 404; there is no separate application switch. Its grants
are exactly: `SELECT` on `tenants`, `stations` (the guard's tenant lookup) and `manual_stage_readings`; `INSERT` on
`audit_log` and `USAGE` on `audit_log_id_seq`; `SELECT`, `INSERT` and `UPDATE (valid_to, ended_by, ended_at, end_reason)`
on `level_corrections`; and are issued only while `operator_guard_ok` holds, where the two `level_corrections` row
guards must carry the operator-or-writer predicate (a tampered trigger leaves the writer with no table privilege). The
writer pool sets `statement_timeout` 5 s and `lock_timeout` 2 s (a stuck station lock answers 503). The writer cannot read
`observations`, so the preview digest is recomputed on the API connection in an earlier transaction; inputs may change
between that read and the write (accepted for the MVP). Once enabled the API process is the trust boundary: the database
cannot tell which person wrote, so `requested_by` and the audit actor come from the verified OIDC person and the audit row
says `attribution: application_asserted`. Every write route requires a signed-in person (`require_human_principal`) plus the
`correct` station grant (and `review`); per-station grants are application-level, the database enforces tenant `chwrr`
only. `acknowledge_offset_zero` is required on add and change; it is honoured only where no confirmed feed offset is
recorded, and the audit row records it. Add and change take `confirm_mode` (only `confirmed_now`, the default; the preview refuses the field and its digest does not cover it): the record is inserted already confirmed (`confirmed_by` = the signed-in person, `confirmed_at` = server clock), which the existing INSERT grant and guards already admit; no second-person rule is enforced in the MVP, and the audit row names both the author (`requested_by`) and the confirmer (`confirmed_by`). The bootstrap ends writer sessions first, then (under `lock_timeout` 2 s) sets
NOLOGIN and clears the password, then sweeps again, and unlinks any large object the role owns (as for the operator); it
also revokes any role that holds membership in the writer. The pool waits at most 5 s for a connection, and a pool timeout
or a database connection failure answers 503. The downgrade of `0112` also sets the writer NOLOGIN, clears its password
and revokes its table and sequence privileges before the guards revert.

Known limits (MVP, accepted): (1) the writer password is passed to `psql` as a command-line variable at bootstrap, so it is
visible in the process list of the `init` container for the duration of the run, the same accepted limit as the operator
role; (2) the `check_human_publish_grant` replacement reads grants after taking a row lock on the user, which is sound under
the default READ COMMITTED isolation that every grant writer here uses (no grant path sets REPEATABLE READ); a caller that
opened its own REPEATABLE READ transaction could see a stale snapshot, so do not change grants that way.

**Level corrections (Plan 545 M1, migration `0104`).** `level_corrections` follows the manual-stage pattern. The forecast detail `level_forecast` block (Phase 1 M5-lite) reads `level_corrections` and the rating curves with the API role's existing SELECT grants; it adds no grant or migration.
The operator holds `SELECT`/`INSERT` plus `UPDATE (valid_to, ended_by, ended_at, end_reason)` only (inside the
`operator_guard_ok` block), no `DELETE`, no sequence (uuid key). Migration `0104` adds row triggers
`trg_level_corrections_operator_guard_insert`/`_update` (`SECURITY INVOKER`, `WHEN (session_user =
'sapphire_operator')`, pinned `search_path`, function `operator_guard_level_correction_row`) that refuse a station
outside tenant `chwrr`, an INSERT that is pre-ended, an INSERT whose half-open interval overlaps any other record of
the station (taken under the station advisory lock the store uses), and any UPDATE that is not the end of an open
record, plus the shared `operator_guard_truncate` trigger; the bootstrap counts them (16 in all). The insert guard
raises unless the transaction isolation is `read committed`: only then does the overlap check see the row a
concurrent insert just committed once the advisory lock is granted. Lock order is the station advisory lock first,
then the row (store and CLI); a direct session that locks the row first can deadlock with them and PostgreSQL
aborts one transaction (40P01), never producing an overlap. Roles outside the operator (superuser, migrator) are
guarded only by the partial unique index (one open record per station). `stacks_on_proof_offset` is record-only
in the table: nothing checks it at write time. The pure activation check
(`services/level_correction_apply.py::check_stacks_on_proof_offset`, Stage 2 M6a) exists but no route calls it
yet (M6b). Migration 0108 lets three protected functions (the derived-evidence insert guard, the SECURITY DEFINER
frozen rating-history reader and the 0073 provisional insert trigger) accept an optional `level_correction` evidence
key through one shared validation function; they are patched in place, so SECURITY DEFINER, `search_path`, owner and
existing grants are untouched. It adds two helper functions (`level_correction_validate`, `level_correction_apply`)
with no PUBLIC EXECUTE, granted to `sapphire_worker` only (the guard runs as the inserting role).
Migration 0110 (time-linear method) replaces `level_correction_apply(float8, jsonb)` by the STABLE
`level_correction_apply(float8, jsonb, timestamptz)` (a new object, so it revokes PUBLIC EXECUTE and
grants `sapphire_worker` again), patches the two callers, widens `level_correction_validate` in place
and adds the column `offset_end_m` to `level_corrections`; `level_correction_apply` can still raise on a hand-edited non-leap 29 February (the store path refuses it), and the stricter timestamp check could in theory reject legacy 24:00 or year-0000 evidence (none exists: no writer role yet);
Migration 0114 (Stage 2 M2d) replaces `level_correction_apply(float8, jsonb, timestamptz)` in place (clamp 1 -> 4 m), converges its ACL (REVOKE PUBLIC, GRANT EXECUTE to `sapphire_worker`, no assertion) and refuses in both directions while captured evidence carries an offset above 1 m. `docker/bootstrap-roles.sql` re-narrows them after a restore. Migration 0108 itself changed no table, column or trigger. The table is not
restricted DHM data, but it carries free-text reasons and names (`requested_by`, `surveyed_by`), so it follows the
manual-stage pattern: excluded from the blanket runtime `SELECT` and from the admin table browser
(`_PROTECTED_INPUT_TABLES`); `sapphire_api` has one named `SELECT` and `sapphire_worker` none (Stage 2 grants a
reader when it needs one). The CLI actor is the SYSTEM (operator handle in the audit detail); `requested_by` is free text and is not a
verified person.

**The row limit is the database's, not Python's** (migration `0067`). A `SECURITY INVOKER` row trigger with
`WHEN (session_user = 'sapphire_operator')` on `observations` and `rating_curves` (INSERT, UPDATE, DELETE),
a matching `BEFORE INSERT` trigger on `stations`, and `BEFORE TRUNCATE` statement triggers refuse every
write whose row is not (a) tagged with the delivery id (`DELIVERY_ID`) **and** (b) at a station of tenant
`chwrr`, looked up by code (never by id). It checks `NEW` on INSERT, `OLD` on DELETE and both on UPDATE, and
an UPDATE may not change `station_id`, `delivery_id` or a curve's validity dates. It is a positive allow:
if `chwrr` does not exist the guard refuses. `session_user` (the login) is tested, not `current_user`, so a
`SECURITY DEFINER` function owned by the owner cannot slip past it. Relations are schema-qualified and the
function's `search_path` is pinned to `pg_catalog, public, pg_temp` (`pg_temp` last), so a temporary table
named `stations` or `tenants` cannot influence it; **temporary tables themselves are not prevented** (`TEMP`
is granted to `PUBLIC` by default and revoking it from the operator alone would not remove it). A second
delivery later is a deliberate migration that extends the allow-list.

**Bypasses and the preconditions they rest on** (none is granted): `DISABLE TRIGGER` needs table ownership;
`session_replication_role` needs superuser or an explicit `GRANT SET`; `TRUNCATE` needs the grant (and is
guarded); `SET ROLE` needs a role membership (the bootstrap revokes every membership and resets role-level
settings on every run). No function in `public` that writes the three tables is `SECURITY DEFINER`
(asserted by a test).

**The bootstrap converges to the safe state.** It grants the operator table privileges only while every
guard trigger exists and is enabled (`pg_trigger.tgenabled` `'O'` or `'A'`; `DISABLE TRIGGER` leaves the row
present with `'D'`). If any is missing or disabled it grants nothing, revokes what the role holds, logs a
warning, and lets `init` continue (an aborted `init` would leave the whole stack down). The guard
migration's downgrade revokes the operator's DML **before** dropping the triggers, so the migration-only
path leaves no unguarded interval.

**Residual: forged audit rows.** `INSERT`-only on `audit_log` still lets the operator write rows with any `event_type` and `actor_type`; the append-only trigger stops edits, not forgeries. Attribution of who ran a job is deferred to v1.x.

**Overhead of the guard triggers (measured, not conclusive).** 20,000-row `store_raw_observations` batches into `observations` through a real non-owner login, 7 runs per configuration and phase, seconds as min / median / max. With the guard triggers (two phases): insert 3.45 / 6.20 / 10.07 and 6.28 / 6.50 / 6.65; upsert 6.39 / 6.98 / 12.96 and 6.52 / 6.60 / 6.75. With them disabled (two phases): insert 5.83 / 6.22 / 6.47 and 5.94 / 6.31 / 6.63; upsert 6.07 / 6.36 / 6.66 and 6.01 / 6.53 / 7.31. Median differences were between about 0 and 10 %, inside the spread of the runs (one phase had a 3.45 s and a 12.96 s outlier). Measured once on a laptop container, single station, no concurrent load; this shows no large cost, not that the cost is zero.

**Temporary objects, large objects and session termination.** The operator may create temp objects and large objects (`TEMP` and `lo_creat` are granted to `PUBLIC`). The bootstrap's FIRST step puts the role in its safe state before any preflight that could abort: its backends are terminated first (an operator transaction can hold locks that block the restriction itself, e.g. `ALTER ROLE ... PASSWORD` on its own pg_authid tuple), then `NOLOGIN`, memberships and every table/sequence/schema/database privilege are revoked as autocommitted statements under a short lock timeout with up to three retry rounds (if the role still cannot be neutralised, `init` aborts loudly; every other operator-controlled condition is survived). This stage is bounded per statement by `lock_timeout` (2 s), not by a round deadline: the worst case is about (number of blocked statements) x 2 s x 3 rounds, measured at about 8 s wall time for a single blocked `ALTER ROLE`, and it grows with the number of blocked membership revokes. Membership and database revoke errors are covered by the re-check only through the resulting no-login / no-ACL state, whose scope is exactly what the block revokes (relations and schema `public`); a stale grant in another schema is removed later by `DROP OWNED`, not treated as a failure, so the restriction is committed before the sweep and a reconnect is refused; then the backends are terminated twice with a short bounded wait that clears the statistics snapshot (a survivor only raises a WARNING; its privileges are already revoked), and large objects it owns are unlinked. This happens when the bootstrap SQL runs, i.e. after the wrapper's checks and the migrations. Every bootstrap therefore ends operator sessions; that is intended (deploys stop workers first, and an in-flight import rolls back atomically). The backup role's RLS preflight and the operator ownership preflight ignore objects of ANY class in a temporary namespace (the schema is resolved with `pg_identify_object`) but still refuse persistent ones; `DROP OWNED` runs under `lock_timeout = 10s`. The guard check compares each trigger's `WHEN` expression, case-sensitively, with PostgreSQL 16's canonical `(SESSION_USER = 'sapphire_operator'::name)`, so a missing, `false`, wrong-role, differently-cased or spaced condition counts as a broken guard (a PostgreSQL major upgrade that changes the canonical text would make the check refuse safely, not grant).

**Attribution.** Audit rows are written as the system actor (`AuditEventType.DELIVERY_IMPORTED`, counts
only, in the mutation's own transaction; a failed audit write rolls the mutation back). They carry no
operator identity; per-person attribution is deferred to v1.x. Rejections stay log-only.

**Tenant lock.** `lock_tenant` is a plain `SELECT` plus `pg_advisory_xact_lock(namespace, key)` for every
caller and role (`FOR UPDATE`/`FOR SHARE` need `UPDATE` on `tenants`, which no routine role holds).
Advisory locks coordinate cooperating callers only; an older image still using `FOR UPDATE` does not
exclude a newer one. `cicd.md` § DB role bootstrap has the operator's activation, rotation, revocation and
rollback procedures.

See `docker/bootstrap-roles.sql` (the grants), `docker/bootstrap-roles.sh` (the psql wrapper, reads
`$DATABASE_URL` + the two scoped-password secret files), `docker/entrypoint.sh`
(`$DB_PASSWORD_SECRET` — which secret file a given service reads), `cicd.md` § DB role bootstrap
(deploy/rotation runbook), and `conventions.md` § Service users (the full grant matrix).

## OWASP top 10 mitigations

| Risk | Mitigation |
|---|---|
| A01 Broken Access Control | Role-based authorization matrix enforced server-side. API keys are read-only. |
| A02 Cryptographic Failures | Secrets in Docker secrets, not env vars. JWT signed with HS256. Passwords hashed with bcrypt. TOTP seeds encrypted at rest with dedicated key (§ TOTP secret encryption). |
| A03 Injection | All DB queries use parameterized queries via SQLAlchemy/asyncpg. `StationCode` NewType at Protocol boundary. |
| A04 Insecure Design | Protocol-based store interfaces prevent direct SQL. Layering rule enforces separation. |
| A05 Security Misconfiguration | Caddy auto-HTTPS. Container non-root. Capability drop. Read-only filesystems. |
| A06 Vulnerable Components | Python deps: `uv.lock` commits resolver output; Dependabot raises reviewed updates across `uv`, `docker`, `docker-compose`, and `github-actions` ecosystems. Images and CI actions digest/SHA-pinned; CI scans with `trivy fs` (lint) and `trivy image` (post-build) on HIGH/CRITICAL. See §Supply chain. |
| A07 Auth Failures | MFA mandatory. Account lockout. Short-lived JWTs. Refresh token rotation. |
| A08 Data Integrity Failures | Append-only audit log. Forecast adjustments are immutable records. Model artifacts verified by SHA-256 hash. |
| A09 Logging Failures | All auth events logged. Structured JSON logging. Audit log is permanent. |
| A10 SSRF | No user-supplied URLs in adapter calls. All adapter endpoint URLs (NWP sources, BAFU LINDAS, MeteoSwiss STAC) are deployment config only — read from `config.toml` at startup, never from user input or request parameters. |

## Threat model: host compromise

Docker secrets, container isolation, and application-level auth protect against application-layer attacks. They do **not** protect against an attacker with root access to the host VM. This section documents what is and is not within the application's ability to detect or prevent.

### What root access gives an attacker

- Read all Docker secrets (`/run/secrets/`, `./secrets/` on host)
- Connect directly to PostgreSQL (bypassing API auth)
- Modify forecasts, observations, alerts, and model artifacts
- Read and delete audit logs
- Exfiltrate all data

### What SAPPHIRE Flow implements (our scope)

These are application-level mitigations that provide **detection after the fact**, not prevention:

| Mitigation | What it detects | Implemented by |
|---|---|---|
| **Append-only audit log** | Forecast changes, auth events, model promotions without matching audit trail entries indicate unauthorized access. `sapphire_api` has INSERT-only permission — no UPDATE/DELETE. | Application (FastAPI) |
| **Immutable forecast adjustments** | Every manual adjustment is an immutable record. Direct DB modifications leave no adjustment record — visible in audit review. | Application (store layer) |
| **Model artifact SHA-256 hashes** | Tampered model files won't match their stored hash. Detected on next model load. | Application (model registry) |
| **Backup integrity verification** | Monthly automated restore rehearsal (architecture-context.md § Backup and DR). A compromised DB can be compared against a clean backup. | Application (Prefect task) |

### What the hydromet IT team implements (their scope)

These are infrastructure-level mitigations that provide **prevention and real-time detection**:

| Mitigation | What it prevents/detects | Implemented by |
|---|---|---|
| **SSH IP allowlisting + VPN** | Unauthorized SSH access from unknown networks | Firewall (UFW/iptables) |
| **SSH key-only auth + fail2ban** | Brute-force SSH attacks | OS configuration |
| **`auditd`** | All SSH sessions, `sudo` usage, file access on the host — real-time detection of unauthorized activity | OS audit framework |
| **`pgaudit` extension** | All SQL queries logged at the PostgreSQL level — detects direct DB access that bypasses the API | PostgreSQL configuration |
| **Log forwarding to off-host SIEM** | Prevents an attacker from deleting logs after compromise | IT infrastructure |
| **Network segmentation** | Limits lateral movement if VM is compromised | Network infrastructure |

### Responsibility boundary

SAPPHIRE Flow's security boundary ends at the container. The application assumes the host VM is trustworthy. If this assumption is violated, the application provides after-the-fact detection (audit log gaps, hash mismatches) but cannot prevent data modification.

The deployment guide clearly documents this boundary and the IT team's responsibilities. The SAPPHIRE development team does not implement, monitor, or maintain host-level security.

### Protected provisional-discharge storage (dormant)

Migration `0068` adds physically separate `provisional_discharges`,
`measurement_feed_evidence`, `rating_reference_proofs` and
`provisional_discharge_permissions`. Ordinary observations, their sources, readers,
training inputs and QC semantics are unchanged. These relations contain restricted
copied measurement/QC/curve evidence. Do not publish their content or diagnostics.

The API, worker, delivery-only `sapphire_operator` and publication-health roles have
no proof, feed-evidence or provisional-data privileges. Runtime SELECT enumeration excludes these relations entirely, including during
a failed bootstrap. Stale table and column grants (including PUBLIC grants) are
removed before runtime re-grants and later backup preflights. Successful bootstrap
grants API/worker only SELECT on the gate's
`tenant_id` and `state`. The migration also strips inherited default relation grants.
Migration `0073` adds an explicit reference basis with no INSERT default. The
owner-only `PgProtectedReferenceWriter.append_reference_evidence` appends verified
or owner-assumed-zero records on an injected transaction; it never commits or
enables permissions. Assumptions retain separate owner authority, root mapping and
unit evidence. They are not verified datum proof. There is no feed writer,
activation command, credential change, new role or role membership. Backup retains its existing protected full-database
read capability; this is not consumer access or new publication authority.

Role-independent `SECURITY INVOKER` triggers refuse evidence UPDATE, DELETE and
TRUNCATE, including owner DML. Gate deletion/TRUNCATE is also refused. The sole gate
UPDATE exception is the actual table-owner session changing enabled to disabled
without changing any other field. Re-enable and metadata rewriting remain refused;
runtime roles have no gate write grants. Tenant advisory transaction locks serialize
this fail-closed disable with append without adding UPDATE privileges for row locks.
Provisional INSERT fails without an explicit enabled tenant permission. Invoker functions pin their search path and schema-qualify their reads.
Composite FKs bind tenant/station/measurement/curve/proof identities. The store and
SQL guard compare persisted measurement, exact QC generation/flags, current curve
content and persisted proofs under locks. Content hashes include all copied facts,
not run/capture times. Changed facts append; original evidence is never upserted.
A curve-table SHARE lock excludes concurrent new candidates as well as curve edits;
this is deliberately conservative and unsuitable for unreviewed high-volume wiring.

`MeasurementFeedEvidence` is a narrow explicit attestation, not inferred from
`ObservationSource.MEASURED` or today's adapter config. It pins the measured-value
snapshot to a sanitized endpoint/API station identity and evidence reference,
actor and time. Restated values need new evidence; QC-only changes reuse the feed
attestation but create new conversion lineage. Reference proofs pin exact curve
content, confirmed reference labels, metre units and an explicit finite metre offset,
including evidenced zero offsets. Missing or incompatible evidence holds conversion.

**Still held:** authorized feed/proof recording, applicable-rule configuration
verification, complete deployment/rollback inventory and activation capability,
forecast-class isolation and downstream invalidity/exclusion/read contracts. The
permission relation is guard scaffolding, not a usable activation protocol; no
production role can write it. Disposable owner fixture seeds are tests, not operator
instructions. Do not enable this path or deploy a conversion writer from this slice.

The SQL insert guard establishes snapshot, identity, QC and domain consistency; it
**does not recompute discharge**. Owner-only direct SQL can submit a different finite
Q with matching content and SHA. The typed append store re-converts and refuses that
mismatch. No runtime role can INSERT this data. Numerical authority and this database
boundary must be explicitly reviewed before any later writer grant or activation;
do not describe the current SQL trigger as proof of numerical conversion.

The generic admin table browser excludes all four protected provisional relations
from inventory/COUNT and both detail/rows-by-name paths. Admin authentication is not
permission to expose protected snapshots; excluded names return 404 without granting
DB reads. Ordinary authorized table browsing remains available.

Persisted capture times cannot exceed PostgreSQL `clock_timestamp()`, enforced by
both the append store and INSERT trigger. A caller cannot expire a current curve by
supplying a future capture time. The pure converter keeps its injected time for
isolated tests; original curve validity and measured timestamps are not rewritten.
Reference labels and offsets are evidenced assertions: equal labels do not imply zero
offset, and different labels do not imply a nonzero offset. No datum is inferred.

Protected parent FKs intentionally hold delivery replacement that would delete a
referenced measurement or curve. There is no delete cascade or evidence cleanup to
bypass that hold. Operator replacement must stop and seek an authorized retention
resolution. Raw owner SQL/driver exceptions can echo restricted bound content; no
claim is made that owner SQL errors are redacted. These stores are unwired, have no
public error route, and no runtime SQL writer is granted. Any future wiring must
project safe errors rather than expose exception text or database parameters.

**Supported write isolation is READ COMMITTED only.** The typed append store and
SQL guards reject REPEATABLE READ, SERIALIZABLE and other isolation settings before
protected insertion. This covers feed/reference attestations, provisional values,
permission insertion and owner disable. Advisory/table locks do not refresh a fixed
MVCC snapshot: without this refusal, a transaction could miss a committed disable or
newer curve. READ COMMITTED wait-path tests observe actual database blocking before
committing the other session, then prove gate/candidate rechecking refuses the append.
Immutable historical reads and the pure converter are not restricted to this isolation.

Conversion retains the original lower validity bound: measured time must be at or
after the newest curve's `valid_from`. There is no older-curve fallback or timestamp
shift. Once that curve is expired at actual capture time, readings within its original
valid interval are allowed only as provisional test-purpose inputs, as are readings
at/after expiry. This does not certify each input as temporally expired and never
upgrades any result into the ordinary observation/valid-forecast path.

Future nonowner writers must have a separately reviewed source-lock privilege matrix:
TABLE SHARE and FOR SHARE may require underlying table privileges beyond SELECT.
No such grants are added here. Authoring must resolve contradictory feed attestations
rather than infer source from today's config; there is currently no authoring/selection
workflow. Pydantic boundary ValidationError text can include protected payloads too.
Future public or scheduled wiring must project safe errors instead of logging/returning
raw validation/driver exceptions. These remain explicit holds, not completed safeguards.


### Dormant rejection and publication guards

Migration `0070` adds normal-publication exclusion and dormant rejection classification.
Publication guards reject current/replaced TEST references and reviewed/published TEST
states even through direct SQL. Typed rejection capture validates the whole batch before
encoding or writing; rejection payload construction gains no throwing validation.
TEST rejection INSERT/COPY
unconditionally refuses, independently of unchanged `0069`. Existing append-only guards
protect rejection class and lineage. API/workers cannot activate anything; the delivery-only
operator gains no authority or privileges. No new private relation or catalog grant is added.

Ordinary review listing checks the store's public read-only purpose after station and
tenant authorization, before any count or forecast read. Unknown/non-STANDARD purpose
returns a safe 503 without metadata/counts, even beyond the last page. No-grant and
foreign-tenant refusals keep their existing 404 ordering. Review serialization also
refuses TEST payloads. Publication readers filter the primary forecast's class;
replaced/event-reference safety relies on database guards and migration preflight,
not reader sanitization of arbitrary states created after disabling those guards.

Rejection lineage SQL checks only top-level shape, not source/tenant linkage or actual
consumption. These remain explicit preactivation holds. Revision `0071` protects both
`rejected_forecasts.input_lineage` and `forecasts.input_lineage` as described below.
This partial reader boundary does not authorize scheduled/public TEST wiring.

### Dormant forecast data-use partition

Migration `0069` refuses every `expired_rating_test` forecast INSERT at PostgreSQL,
including owner SQL and COPY under normal execution (not deliberate DBA guard
disabling). `data_use` and consumed lineage cannot be changed by
UPDATE. No output enable flag, session override or runtime/operator grant is added.
The provisional-input permission does not attest output deployment compatibility.
A separate reviewed rollout must replace the unconditional guard, close ordinary
raw-SQL/alert/state readers and authorize the required narrow join writes.
Normal publication exclusion is separately enforced by `0070`.
Revision `0071` removes runtime/PUBLIC table-wide SELECT and protected-column SELECT
on both forecast parent tables. API/worker grants list allowed columns explicitly;
STANDARD stores request a NULL lineage projection, not the protected column. Bootstrap
excludes both parents from automatic catalog grants. Owner and approved backup access
remain unchanged. Downgrade retains these ACL restrictions.

Bootstrap commits early revokes before later preflights. A failed transactional migration
instead rolls its changes back: failure is not proof that the old ACL was repaired.
Inherited/SET ROLE authority, catalog-dependent owner views (including whole-row reads),
and unknown executable permanent application SECURITY DEFINER functions refuse
preflight rather than silently changing unrelated objects. All three object scans exclude
actual PostgreSQL temporary namespaces, including parsed-body functions and views held
by live runtime sessions; permanent unsafe controls still refuse. Existing managed
publication-health restrictive attributes/membership normalization runs before bootstrap
preflight, after operator safe-state, without changing LOGIN/credentials or later ownership
checks and narrow grants. The two maintained publication-lock functions
and extension-owned functions remain trusted infrastructure. Catalog inspection cannot
certify arbitrary owner-created copies or future owner DDL; review those separately.

Legacy forecast list/detail/data readers, dashboard counts/latest/status, and generic
browser parent/child/evidence/blob reads filter STANDARD before pagination. Superseded
STANDARD history remains readable. Shared blobs remain visible through a STANDARD
reference. The browser never projects either raw lineage column. This is partial T1d:
Remaining evaluation/state/health paths remain held. Synthetic full-dump/restore
and narrow publication-health evidence is scoped [below](#mixed-backup-restore-canaries). The bounded factory/training/observation-alert canaries are scoped
[below](#ordinary-input-isolation-canaries). The named operator tools follow the contract below. Publication consumer pre-query boundaries are described below.
Modern forecast detail/station/rejection routes and Forecast Lab require explicit
STANDARD store purpose before forecast counts/pages/detail or scalar cycle reads.
Unknown/TEST dependencies return safe 503; wrong-class detail returns the same 404 as
absence, while mixed pages/snapshots fail wholly without exposing counts or values.
Known station/tenant/human authorization precedes these checks. By-ID misconfiguration
returns uniform 503 before lookup: station-specific scope is not yet knowable.
Shared detail serialization is a backstop for other callers, not their pre-query gate.
Synthetic disposable structural tests may remove only the refusal trigger transactionally;
this is test setup, never an operator activation procedure.

Role bootstrap excludes `forecast_input_stations` from catalog runtime SELECT and
revokes its stale table/column ACLs in the existing early safe-state block, including
on later preflight failure. Backup SELECT is preserved. Generic table-browser inventory,
detail and rows never admit this relation. Combined contributor evidence checks use
the store's purpose; other-class evidence is unavailable, not implicitly trusted.
SQL snapshot checks are bounded structure/identity checks; strict canonical parsing
remains a type/store obligation. Review any future direct writer before activation.

Snapshot/decode validation errors suppress raw Pydantic details and exception chains.
Purpose-bound TEST store SQLAlchemy failures raise a safe `StoreError` for that store
operation, without raw statement/parameters in conventional rendered tracebacks. This is
not guaranteed flow termination: existing best-effort rejected capture catches and logs
storage failures. Renderers must honor suppressed context; trusted inspection of Python
`__context__` is outside this rendered-output boundary. STANDARD storage errors retain their existing
raw exception contract; retry/conflict decisions are not translated. This is not a global
SQL logging sanitizer: PostgreSQL statement/error logs, psycopg/debug parameter logging,
SQL echo and direct owner SQL remain privileged tooling, not authorized TEST wiring.

Future nonowner TEST contributors also require separately reviewed read/write authority:
the `0069` SECURITY INVOKER lineage trigger reads contributor raw lineage, denied by
`0071`. Do not grant that column or add a SECURITY DEFINER escape to enable output.
The operator tooling boundary is documented below. `scripts/restore-rehearsal.sh`
retains its narrower checks; expanded mixed-content inspection belongs to the
[separate local canaries](#mixed-backup-restore-canaries).
Beyond the [bounded input canaries](#ordinary-input-isolation-canaries),
beyond the [bounded hindcast canaries](#hindcast-input-isolation-canaries),
skills/components/onboarding/calibration, state/health and T1c/T3 consumption
remain held. See the [separate mixed restore canaries](#mixed-backup-restore-canaries)
for bounded local preservation/publication-health proof, not deployment readiness.

### Bounded publication consumer isolation

The canonical [publication consumer contract](../spec/types-and-protocols.md#bounded-publication-consumer-isolation)
requires purpose refusal before lookup/selection and whole-batch class validation
before metadata. Authentication and known station/tenant/publication policy gates
retain their order. By-ID misconfiguration yields uniform 503 before station scope
is knowable; healthy STANDARD missing/foreign/wrong-class details remain 404.
This adds no grants, publication permission or TEST writer authority.

The publication slice alone does not close ordinary-input/evaluation canaries;
see the later [bounded input evidence](#ordinary-input-isolation-canaries). Mixed
backup/restore proof is scoped by the [local canaries](#mixed-backup-restore-canaries);
T3 state/health/alert/actual-consumption work and activation remain held.
The named operator tooling projections follow the contract below.
Full backups must continue to preserve both forecast classes and protected lineage.


### Bounded build-report upload (not installed)

`tools/receive_build_report.py` is a stdlib-only loose POSIX helper, not an
application CLI or release receiver. It accepts only the fixed SSH command
`upload-build-report`, no CLI options, and a root-selected inbox from the fixed
`/etc/sapphire-flow/build-report-upload.json`. The opaque length-framed report
has no filename, command, extraction or client-selected identity authority.

A later installation requires a dedicated non-root report-only principal and key,
root-controlled authorized keys, a root-owned reviewed script/interpreter invoked
with isolated Python (`-I`), and SSH `restrict` or verified equivalents disabling
port/agent/X11 forwarding, PTY and user RC. No shell/SFTP alternative, sudo,
Docker/DB/runtime/release access or general deployment key is permitted. The
helper does not install or prove those SSH restrictions. No such deployment is
approved by the local implementation.

The fixed config is at most 4 KiB, regular, single-link, root-owned and not
writable by group/others. Its path and the configured inbox path must be canonical
absolute paths, without empty, dot or parent components or symlinks. Opened ancestor
directories must be root-owned and not group/world-writable; deployment must also
exclude ACLs or other access grants that defeat those permissions. The inbox is
owned by the configured non-root effective UID with mode 0700 under a stable
root-owned parent. The helper locks the inbox directory itself nonblockingly;
unsupported directory flock fails closed. The internal test-only trusted-owner
argument is fixed to zero at the production entrypoint; it has no CLI/env override.

One received report per inbox is allowed until operator clearance. Clean failures
may retry; any pre-existing `report.bin` or stale `report.partial`, including
symlinks, causes refusal without deletion. Exclusive no-follow creation, bounded
streaming, read-only completion, file fsync and no-clobber hard-link publication
precede directory fsync and success. Late failure can leave an uncertain final
file, which must be reconciled rather than overwritten. Cleanup only concerns the
current partial. HUP/INT/TERM use a one-shot interrupt; short signal-masked
sections protect create/ownership and cleanup bookkeeping. Terminal CLI teardown
blocks/ignores these signals to avoid exception leakage; in-process tests restore
their original handlers and mask. Hard kill/cleanup failure can leave a bounded
stale file and require operator clearance.

The maximum configured report is 64 MiB and input deadline 120 seconds, both
operator-lowerable. Memory uses fixed chunks, lock losers do not queue, and status
output has a separate one-second best-effort bound. These are not a whole-host
quota, connection-rate limit or hard kernel-I/O deadline. Later SSH process/session
limits and an independent wall-clock supervisor are required. Same-UID hostile
processes, administrator changes, malicious filesystems and writable/ACL-defeated
trusted ancestors are outside the supported boundary. Read-only mode alone does
not defeat a same-UID chmod or an already-open writer.

`REPORT_RECEIVED` is local closed-file receipt, **not accepted evidence**. An
independently authorised administrator must revoke/quiesce upload, copy completed
regular bytes into administrator-owned new inodes outside uploader access, verify
size/hash, and bind the report to independent approved run/candidate metadata.
This separate handoff is not implemented here. The upload capability cannot reach
accepted storage. No release ledger/authority, new service, backup prerequisite,
protected data permission or CI credential admission is created.

### Operator forecast tooling isolation

`scripts/forecast_feed_resilience.py` is the loose domain implementation;
`scripts/plan100_forecast_feed_resilience.py` remains its direct-CLI compatibility
wrapper. Neither is packaged as a runtime CLI or copied into the runtime image.
All five subcommands, flags/defaults, priority reconciliation safeguards and the
`plan100_step0_snapshot.json` filename/top-level JSON keys are retained. The wrapper
delegates to its sibling loose file: both files must travel together, preferably in
a repository checkout. Standalone copying of only the legacy file is not supported.

These queries require a compatible migrated database. `data_use` starts at `0069`:
the new standing counter query is incompatible with pre-`0069` schemas, whereas the
former query did not require that column. The safe projection and runtime role
contract require `0071` and corresponding role
bootstrap. The supported rollout requires schema `0071` and its roles. The last
root-observed host schema `0067` is not compatible; this code grants no live invocation
or upgrade authority. Standing snapshot retains its existing empty-counter behavior
when the counter query fails. Empty counters are not compatibility or successful-read
proof. No pre-`0069` fallback may silently drop the class filter.

`blackout_forecasts` selects an explicit reviewed safe forecast-header projection
for `STANDARD` only. It never selects or emits `input_lineage`, forecast values or
linked evidence. All other existing header fields remain. The issue-time window
is lower-inclusive/upper-exclusive; ordering remains issue time, station and model.
No status/QC/current predicate is added: superseded STANDARD history stays present.
Both blackout windows retain fixed parameterized PostgreSQL timestamp binding from
CLI strings. The alert window's prior VARCHAR/timestamptz binding failure is repaired
without a new timestamp parser, defaults or timezone policy; boundaries/order stay
unchanged for default ISO and explicit offset inputs.
This operator export is not authorized consumer/publication output. Future columns
require explicit projection review rather than automatic inclusion.

Standing snapshot has an intentional operator JSON key change. The old ambiguous
`forecasts` and `forecasts_latest` keys are removed. `live.counters` now contains:

- `forecasts_standard_count` and `forecasts_standard_latest_issued_at`;
- `forecasts_expired_rating_test_count` and
  `forecasts_expired_rating_test_latest_issued_at`;
- `forecasts_all_classes_audit_count` and
  `forecasts_all_classes_audit_latest_issued_at`.

Values remain strings; an empty-class latest timestamp is `-`. Both class histories
include superseded rows. All-class fields and their rendering are audit-only, never
ordinary freshness. None of these issue-time aggregates establishes freshness, QC,
validity or model coverage. Other counters, health/findings and read-only transport
are unchanged. No in-repository keyed consumer of the removed names was found;
external snapshot consumers may need an explicit update. This is not a claim that
the operator JSON schema stayed unchanged.

Disposable role-backed tests prove safe projection under actual API/worker grants,
class-disjoint history and raw-lineage denial. The full standing counter query is
exercised as an operator aggregate; forecast-only branches are also tested under
runtime safe-column grants. No role privileges are expanded. Structural TEST seeds
remove only the dormant forecast writer guard inside a rolled-back test transaction;
this is not activation authority.

This closes only the named tooling readers. Beyond the later
[bounded input canaries](#ordinary-input-isolation-canaries), remaining evaluation,
T1c/T3 actual-consumption/state/health/alert work remains held. Separate
[mixed restore canaries](#mixed-backup-restore-canaries) cover local preservation/proof only. Full backups must retain both classes and protected lineage.

### Ordinary input isolation canaries

`tests/integration/services/test_forecast_data_use_isolation.py` exercises actual
factory-created PostgreSQL observation stores. API and worker roles cover ordinary
fetch/batch/latest plus protected-read denial. Only the worker role executes
station/group training target assembly and observation-alert service canaries.
Nonempty typed `QC_PASSED` ordinary `MANUAL_IMPORT` and historically valid
`RATING_CURVE_DERIVED` discharge remain readable. Same-time and newer extreme
provisional discharge, with exact typed measurement/feed/curve/reference evidence,
cannot alter these ordinary results. Ordinary control changes alter targets and
alerts; provisional-only history neither raises an alert nor resolves an existing one.

Training evidence covers two hourly-aligned discharge targets within a four-hour
window, not complete input coverage. Requirements exclude forcing/static features;
no forcing data is fetched, and the real basin store is passed but not read. Existing
SAP3 test doubles supply requirements only: no model training, prediction or FI
execution runs. Ordinary history is seeded with valid typed QC state; this is not
Stage1 QC execution evidence or a new requirement for optional QC flags/rule metadata.
No ordinary-QC negative control or additional unit-test cases are claimed here.

This is evidence for existing physical storage/factory separation, not a runtime
filter or provisional-reader injection contract. Synthetic owner permission exists
only in disposable rollback transactions; runtime protected reads remain denied.
No TEST forecast writer, publication guard or role grant is bypassed.

This bounded slice does **not** close evaluation or onboarding. Separate
[hindcast canaries](#hindcast-input-isolation-canaries) cover their named input boundary;
skills, components, onboarding and calibration remain held. The [mixed backup/restore canaries](#mixed-backup-restore-canaries)
separately cover local preservation and narrow-principal publication-health proof. T1c consumption linkage/activation and T3 complete-lookback
lineage, state, freshness and forecast/combined-alert isolation remain held. Observation
alert evidence is not forecast-alert evidence or authority for operational use.

### Mixed backup restore canaries

`tests/integration/ops/test_mixed_forecast_backup_restore.py` and its scoped fixture
exercise the actual exported-snapshot dump worker using `sapphire_backup` over TCP.
The test injects the child environment and relocates `pg_dump` through `docker exec`
into its owned source container. It proves snapshot/principal behavior, not secret-file
loading or password validation on that dump leg; its authentication policy is not inferred.
A full custom-format dump preserves nonempty STANDARD and TEST forecasts/rejections,
values, raw lineage, protected provisional measurements/feed/reference/curve snapshots,
content fingerprints and evidence. Exact as-stored row manifests survive restore into
a separate fresh disposable database. Shared blobs remain deduplicated and TEST-only
blobs remain present. Exact compared relations are `forecasts`, `forecast_input_stations`,
`forecast_values`, `forecast_evidence`, `forecast_evidence_blobs`, `rejected_forecasts`,
`observations`, `rating_curves`, `measurement_feed_evidence`, `rating_reference_proofs`,
`provisional_discharges`, `provisional_discharge_permissions`, and the three
`forecast_publication_decisions`/`forecast_publication_selections`/`forecast_publication_events`
relations. The nonempty input-station association is also checked against fixture IDs,
station and tenant. Other relations are not claimed as exact-manifest assertions;
parent foreign keys and post-restore health checks are distinct evidence.

A late ordinary publication decision is absent at the dump cutoff. The selected-history
fixture uses an owner status update, matching the stored superseded-selection contract,
not executing a retry/supersession workflow. Real publication-store reads for that
publication station retain the selected superseded STANDARD result.

Only the two exact dormant TEST refusal triggers are temporarily removed during
synthetic seeding, then their exact definitions are restored before source commit/dump.
Negative writes prove refusal remains active. Synthetic provisional permission is
disabled before dumping. Publication guards remain enabled throughout. Created source
and target container IDs are recorded before dump/recreate/restore, and cleanup checks
only those owned handles. They are registered before startup so known partial-start
handles can be cleaned up. Absence requires explicit Docker object-not-found for that ID;
daemon/authentication/CLI errors cannot pass. Cleanup attempts every known handle and
preserves an original failure if cleanup also fails. Resource-record write errors are
collected and reported after cleanup, never allowed to skip stop/dispose/absence checks.
Deterministic fake-handle tests inject readiness, record-write and stop failures without
Docker. Testcontainers' framework-managed
reaper is not adopted or stopped by this fixture. No development deployment or existing
database is involved. This fixture is a disposable committed restore seed, unlike the
rollback-only ordinary-input fixture; exact refusal guards are back before commit.

Restore uses the rehearsal's single-transaction, exit-on-error, no-owner/no-ACL flags.
Unmodified role bootstrap then establishes runtime ACLs. Actual API/worker readers
retain ordinary positives, exclude TEST, and deny raw-lineage/wildcard/provisional,
input-station/feed/proof and protected permission-column reads. Permitted `tenant_id`/
`state` permission projections remain readable; not every permission column is denied.
The actual backup principal retains full reads. Owner and permitted API attempts to
create TEST publication references fail under unchanged guards.

The actual worker preservation writer appends validated STANDARD and TEST attestations.
The dedicated publication-health principal still cannot SELECT forecasts. Only exact
legitimate ordinary publication attestations/decisions advance proof counts; TEST
preservation alone does not. Persisted TEST attestation, invalid/verified health states,
identity/target/retention fields and proof counts are checked. A TEST forecast paired
with a legitimate ordinary decision fails without inventing a TEST publication decision.
Missing attestations and mismatched decisions fail closed; ordinary proof writes are
idempotent. This is supported guarded composition, not a new
class join, broader grant or universal defense against guard-disabled corruption.

The negative content comparison changes an expected manifest in memory, not a dump.
It proves comparator sensitivity, not corrupted-dump detection. Expanded mixed-content
inspection belongs to these tests; the unchanged restore-rehearsal CLI still verifies
its existing representative evidence chain and pending-publication guarantees. Health
image-archive descriptors are synthetic: this is not actual image archival, off-box
replication, retention, real-data recovery or deployment-readiness evidence. Remaining
skills/components/onboarding/calibration, T1c and T3 state/freshness/forecast-alert/
actual-consumption holds remain; [hindcast canaries](#hindcast-input-isolation-canaries)
cover only their named ordinary-input boundary. These are baseline-green regression canaries for
existing behavior, not runtime fixes or manufactured failing-source evidence. Permission
refusals and expected-manifest negatives prove only their named boundaries. No activation
or overall T1d closure is authorized.


### Hindcast input isolation canaries

`tests/integration/services/test_hindcast_data_use_isolation.py` exercises station and
group hindcast services with real factory observation/station/basin/group readers under
`sapphire_worker`. The real `PgHindcastStore` uses its public transaction factory to
write through savepoints on that **same worker-role connection**. Each write asserts
`current_user`. The default independent committed writer transaction and production
factory writer composition are **not** exercised; an owner engine must not silently
stand in for that role across a new transaction.

The existing deterministic ReferenceFI model is called through the real FI adapter.
Only its public `predict` call is recorded; model behavior and requirements are unchanged.
The fixture covers four hourly issues, three lookback buckets and three horizon steps,
one station or two group members. Expected FI target/forcing frames, units, grids and
keys are asserted independently. STATION uses FI's fixed `station` key; GROUP uses the
actual station-code resolver. Nonempty offline forcing satisfies the reference model's
`precipitation_forecast` declaration, using the existing mean fallback for that synthetic
parameter name. This is not a real-provider, meteorological aggregation or forcing-store
validation. No static input is declared; the basin store is passed but not read.

Dense 15-minute ordinary discharge includes valid historical rating-derived Q before
curve expiry and manual history in later buckets. Typed measured-level/feed/reference
and provisional content, links and fingerprints are checked as owner. Same-time, older
and newer extreme provisional Q falls inside consumed lookback buckets at every issue.
For each issue, a protected point at issue minus 7m30s is strictly newer than the latest
ACTUAL stored ordinary row in that consumed window and remains before the issue.
The converter accepts those timestamps; typed content and valid curve chronology remain
checked, alongside the older and same-time controls.
The worker's protected provisional SELECT remains denied. Provisional additions leave
exact FI inputs and stored hindcast semantics unchanged; a legitimate ordinary change
alters the expected target bucket by the expected amount and leaves other buckets and
members unchanged. Reference predictions ignore Q numerically: equal outputs alone are
not the sensitivity evidence. Fresh output UUIDs alone are excluded from cross-scenario
comparison; run, artifact, QC, time/grid, values and multiplicity remain compared.

Provisional-only station history produces explicit insufficient-data outcomes with no
FI call or stored result. A group retains its ordinary healthy member while reporting
the provisional-only member's missing input. This is the existing hindcast contract,
not proof of operational T3 group fan-out. All data is synthetic and rolled back;
ordinary typed QC state is not a Stage1 QC execution claim. Only the fixture's newly
owned disposable container is cleaned up, using the reviewed strict cleanup helpers.
No TEST forecast/publication guard or grant is bypassed.

These canaries exposed a real clean-baseline group temporal defect: legacy stacking
moved the first aligned future bucket into past forcing. The group-only repair now
preserves the assembler's partitions. The eight-case public-FI matrix in
`tests/unit/services/test_hindcast_group_partitions.py` covers hourly/daily cadences,
aligned/off-boundary issues and H1/H3: four aligned cases failed before the repair,
while four off-boundary controls passed. Both forcing partitions and target history
are compared against independent values and grids. The matrix uses the existing mean
fallback for forcing, not the declared-aggregation path or a new scientific policy.
H1 previously failed before public
`predict`; the contract-consistent test recorder returns typed input failure for short
inputs that reach it. Recorder-only mixed result tests do not certify adapter/service
handling of omitted members or add an adapter row-count gate.

This preserves the CURRENT shipped Plan239 left-label convention, not Plan267 or held
phase-policy work. The helper itself is label-agnostic. Public same-worker hindcast-store
writes also accept an aligned first valid time equal to issue time. This synthetic test
output convention is separate from the unchanged ReferenceFI model's output convention.
The corrected group inputs can change predictions; material historical output/score
impact has not been measured. Short input does not imply short output. No historical
rows or scores are recomputed, deleted, superseded or backfilled here. Owner assessment
and a separate decision are required before relying on potentially affected historical
results; this does not authorize host queries or remediation.

They do not prove skills/POOLED/BMA, component derivation, onboarding callbacks/history,
calibration/baselines, actual model training, artifact discovery/promotion, scheduled
flows, real weather, state, freshness or forecast/combined alerts. T1c/T3 activation and
all remaining consumer/coverage holds stay in force; no full T1d closure is claimed.

### Clean skill acceptance before isolation

The earlier PR380 checkpoint passed six clean SINGLE/POOLED/BMA task cases with
synthetic stored hindcasts and generation writes OFF/ON. It established real
worker persistence/readback of complete scalar/diagram outputs, including FLOAT
NaNs and supported JSONB rate nulls. It did not include protected intrusions or
ordinary-input perturbations. The later measured scope is recorded below.

### Stored-hindcast skill isolation canaries

P2a passed six clean/mixed pairs (twelve task calls). P2b passed twelve first-half
or second-half sensitivity cases (thirty-six task calls). Each sensitivity case
used an independent clean baseline and two separately rolled-back perturbed
scenarios. These were real factory-store worker calls, not model executions.

Owner setup checked all 13 fields of 64 ordinary discharge records and the full
lineage, QC, tenant, content and fingerprints of 48 protected conversions. Every
consumed bucket in both chronological halves contained same-time, older and
strictly newer provisional extremes, checked against ACTUAL stored ordinary
rows. Measured water-level parents remained worker-readable but were excluded
by the discharge parameter; SELECT denial applied separately to the protected
provisional relation. The scoped database fixture did not leak its URL.

One named ordinary raw quarter increased by 24 in each sensitivity scenario.
Forecasts and protected lineage stayed fixed. The expected discriminating score
and ON generation changed at the same invocation and clock. Protected additions
left complete paired outputs and generation references unchanged. Only newly
minted output primary UUIDs were excluded across scenarios; ordinary provenance
and same-source readback remained exact.

See the [oracle and metadata contract](../spec/types-and-protocols.md#paired-stored-hindcast-skill-isolation-contract)
and [runnable regression route](../touchpoint-maps.md#stored-hindcast-skill-isolation-regression).
This proves only the named rollback-local paired/sensitivity cases. The subsequent
sequential replay evidence is below. P3 negatives, durable AUTOCOMMIT atomicity,
historical impact, scientific calibration and activation remain unproved. It does not close whole T1d, T1c/T3
or Effort 354, or authorize deployment or historical remediation.

### Sequential skill replay acceptance status

The six-case replay gate passed all thirty calls, including identical-ID replay,
new-invocation selection, old-ID non-promotion and changed-content publication. Its
[contract](../spec/types-and-protocols.md#sequential-skill-replay-acceptance-contract)
and [route](../touchpoint-maps.md#sequential-skill-replay-regression) preserve real
worker stores, protected-present lineage and the same rollback connection. No new
privilege, durable recovery claim, P3 evidence or activation authority follows.

### Protected-only skill-input acceptance status

The bounded P3a gate passed six pairs/twelve task calls across SINGLE/POOLED/BMA
and generation OFF/ON. Each unchanged positive was rolled back before its
protected-only negative. See the [contract](../spec/types-and-protocols.md#protected-only-skill-input-acceptance-contract)
and [regression route](../touchpoint-maps.md#protected-only-skill-input-regression).

Owner `session_user` and `current_user` were both `test` before the exact64-row
ordinary-discharge fixture deletion. This matters because migration0067 checks
`session_user`, not a role switch. The 64 Q IDs were disjoint from 48 measured
parents and had no referencing rows in the three observation-FK relations.
Protected conversion/feed/proof/permission/curve content was checked as owner
before handoff only. Worker parameter-scoped inventories independently retained
48 water levels and all requested hindcasts while exposing zero ordinary Q.
The denial probe targeted `provisional_discharges`; it does not claim that every
permission-table SELECT is denied. No privileged read was used during computation.

Real factory stores and both public readers ran as worker on the same rollback
connection. All negative results, skill INSERT events and persisted/public scopes
were empty. Positive INSERT controls and listener removal passed. Expected
empty-input structlog diagnostics are distinct from pytest warnings; the focused
gate reported no pytest warnings or skips. Only newly owned disposable resources
were cleaned, with independent exact-ID absence evidence outside Git.

QC-excluded/None/join/time cases, missing CV half/prior selection, absent requested
run and incomplete trailing buckets remain held. RAW hindcasts are not new QC
certification; FI/models were not invoked. There is no new minimum-N rule,
scientific endorsement, durable-history proof, historical remediation, deployment
or activation authority. P3, T1d, T1c/T3 and Effort354 remain incomplete.

### First-bucket skill boundary status

The bounded first-bucket gate passed six cases/fourteen calls. See the
[contract](../spec/types-and-protocols.md#first-completed-skill-bucket-acceptance)
and [route](../touchpoint-maps.md#first-bucket-skill-regression).
Owner setup preserved full64Q/48protected lineage; worker real stores and readers
ran on independently rolled-back scenarios with14 observer removals. BEFORE
returned/wrote/published nothing in allthree strategies. Only SINGLE brackets E
with an AT positive; POOLED AT was not run and BMA's16-step empty-fold result is
not its fewer-than-two guard or a measured first usable BMA boundary.

Completed means time elapsed, not density. Future rows and created_at=C were
preloaded; E outputs retained full T..T+30h evaluation bounds. This is not
historical as-of evidence. One-sample CURRENT/full future bounds remain an open
owner scientific-policy question, not approval or activation authority. Evidence
NaN tags affect property copies only; source/raw/public assertions are unchanged.
No owner protected read is claimed after worker handoff, and no general permission-
table denial is inferred. RAW hindcasts/FI-not-executed and Plan234 limits remain.
Other P3 cases, wholeT1d/T1c/T3/Effort354, durable history and activation remain held.

Earlier held-case lists are historical checkpoints. The later absent-requested-run
and trailing-bucket sections below supersede those two named holds only; they do
not close whole P3 or the other remaining work.

### BMA missing-half retention boundary

Four cases/eight calls verified worker retention of prior 104 scores/24 diagrams
(ON: one ledger; OFF: none) after owner-only fixture rehydration and deletion of
exactly 32 ordinary Q rows. Protected snapshots precede worker handoff; worker
protected-table denial, both new-run input paths and full retained manifests pass.
Live catalog column-name checks use the same connection, not a separate engine.
This is not full-schema validation, live workflow or durable-history proof.

See the [canonical contract](../spec/types-and-protocols.md#bma-missing-half-retention-acceptance)
and [test route](../touchpoint-maps.md#bma-missing-half-retention-regression).
Other P3 cases, scientific-policy approval and activation remain held.

### Absent requested-run retention boundary

Four combined-strategy cases/eight calls retained actual prior fixture results
under the worker after owner rehydration and decoy setup. Owner protected-content
proof precedes handoff; worker denial is specifically provisional_discharges SELECT,
not a general protected-table ACL audit. No model/FI or durable-history proof follows.

See the [canonical contract](../spec/types-and-protocols.md#absent-requested-run-retention-acceptance)
and [focused test route](../touchpoint-maps.md#absent-requested-run-retention-regression).
Other consumer, scientific-policy, deployment-readiness and activation holds remain.

### Trailing-bucket SINGLE boundary

Historical checkpoint: its surviving-half/mixed-OFF hold is resolved only by the
named surviving-half checkpoint below. Other listed holds remain open.

Two cases/four calls verified fresh full and trailing SINGLE outputs under the
worker. Owner protected proof preceded handoff; cross-scenario identity covered
fixed input/lineage, not assumed default clocks. Worker denial was specifically
provisional_discharges SELECT. No historical-as-of, model/FI or live authority follows.

See the [canonical contract](../spec/types-and-protocols.md#trailing-bucket-single-acceptance)
and [focused test route](../touchpoint-maps.md#trailing-bucket-single-regression).
Remaining consumer, scientific-policy, readiness and activation holds are unchanged.

### Surviving-half persistence boundary

Eight cases/sixteen calls checked the SINGLE/POOLED surviving-half companion under
the worker, with owner protected proof before handoff. The denial claim is only
provisional_discharges SELECT. Mixed OFF persistence is not replacement; passive
same-connection visibility is not durable/concurrent or historical-as-of proof.

See the [canonical contract](../spec/types-and-protocols.md#surviving-half-singlepooled-acceptance)
and [focused test route](../touchpoint-maps.md#surviving-half-persistence-regression).
No model/FI, broader consumer closure, host/cloud action or activation authority follows.


### Direct component-bootstrap boundary

The [canonical component acceptance](../spec/types-and-protocols.md#direct-component-bootstrap-ordinary-input-acceptance)
requires owner-only protected setup before a worker-role direct bootstrap call on
one READ COMMITTED rollback connection. No grants, triggers or production writers
change. Protected-only refusal must precede every application write attempt;
clean/mixed and ordinary sensitivity use exact per-layer records. The bounded
3-test/4-call local acceptance and exact owned-container cleanup passed, with
3 disclosed JUnit compatibility warnings. This is not proof of deployed login/access,
durable crash safety, recurring-ingest isolation, complete T1d or Nepal activation
readiness. The eight related Prefect-dependent unit cases remain mandatory in CI;
no local server authority or coverage waiver was granted.

### Bounded Nepal qualification test boundary

The [canonical qualification contract](../spec/types-and-protocols.md#bounded-nepal-qualification-input-isolation)
uses an owner connection only in disposable, rolled-back TEST infrastructure.
It does not authorize owner credentials for routine qualification jobs or prove
protected SELECT denial. Production principal/login, full transitive read/lock/
UPDATE authority and durable CLI commit/reconnect remain essential Plan 519 T0/O15
holds. The focused candidate's three passing tests, setup-envelope observation and
independently verified owned cleanup do not discharge these production duties.
No grants, roles, activation policy or protected-writer boundaries change.

### A1 private verification boundary (local implementation)

The new `private-verification.yml` workflow gates its credential-consuming job with
`private-verification`; legacy CI remains unchanged and must be contained before
any bootstrap event. Required scopes, exact ref/reviewer settings, fresh attempt
approval and narrow credential migration are operational holds, not YAML guarantees.
See [the retained-gate/admission contract](cicd.md#a1-private-verification-implementation-not-operationally-qualified).

`tools/private_verification.py` captures command stdout/stderr and substitutes private
workflow-command files. It publishes no raw reports, SARIF, SBOM, JUnit, coverage,
build record or cache. The same-user reviewed candidate is trusted: redirects and
removed runtime tokens are not a sandbox, an egress firewall or proof against code
that deliberately discovers another output channel. Fixed public status is separate
from private diagnostics. Pinned tool bootstrap occurs before private fetches;
post-job/private-output qualification still needs actual provider evidence.

The SSH sender uses only a separately scoped report-upload key and pinned known
hosts, with fixed command `upload-build-report`. No deployment key reuse, remote
path/command selection, agent/proxy/PTY/forwarding, runtime credentials or publication
rights are granted. The existing receiver stays unchanged. Its server confinement,
per-attempt inbox binding, byte limits, retention and separate administrator-owned
accepted custody remain mandatory; local synthetic transport tests do not prove them.


### Manual staging release: explicit administrator-key exception

The 2026-10-22 owner direction replaces the above A1 bootstrap for the bounded
staging delivery, without claiming its credential migration/confinement complete.
Existing package secrets and their locations/consumers remain unchanged; no CI pause
is inferred. Only the existing staging ADMIN SSH key may be copied into the protected
`staging-release` environment. Its fixed final command does not limit administrator
authority, and root-owned server custody is not independent of CI holding that key.
The owner retains the digest-only accepted identity record outside server control.

Trust includes all executed actions, dependencies/base images, Docker/build services
and privileged hosted-runner processes, not merely our Python code. Late step-level
SSH injection reduces exposure, not hostile-code access on the same runner. The
protected environment gates the SSH copy only; it does not repair existing source-key
or legacy output/cache exposure. No new restricted account/key or old migration/
deletion packet follows. See [the exact route and live holds](../deployment/actions-staging-release.md).

Full private reports stay private; only a validated fixed digest projection reaches
the owner summary. Public controller progress uses only closed phase/checkpoint/outcome
codes, never error text or input-derived values. Payload-internal checks remain silent
to avoid disclosing gate cadence or readiness branches; aggregate phase timing remains
observable. Private descriptor capture and all delivery gates are unchanged.
Release binding is rechecked before either release or failed-run
diagnostic SSH. Deliver-only is default; source failure cannot use SSH, failed gates
cannot deliver images, and image load requires separately bound target approval.
Runtime activation, protected-original access and release publication are not granted.

The fixed root-only `load-accepted` operation reuses sealed bytes without another
CI run/build/transfer. Its separate server approval binds the original accepted
binding **and receipt hash**. It cannot rewrite accepted bytes or activate runtime.

The manual staging workflow's `exporter-smoke-only` route never enters secret-
bearing or transfer steps. Case-sensitive event parsing must succeed in addition
to Actions' positive private-route expressions (Actions string equality itself
is case-insensitive). Existing release binding values and exact event comparison
remain unchanged. Stock hosted Docker 28.0.4 is configured before private inputs,
with zero-container/default-socket/configuration checks and a narrow root-owned
atomic feature merge; no existing staging daemon is changed. This privileged
setup remains inside the trusted hosted-runner boundary.

Do not replace this setup with `docker/setup-docker-action` without a new review:
the audited v5.6.0 implementation inherits public daemon output and prints daemon
logs in post. No post-hook/log suppression workaround is authorized. The pinned
BuildKit OCI index is checked against the running builder's approved amd64
manifest/config identity graph. No public daemon journal/cache/history dump is
added after private work.

There is no new Docker **engine** installer. The existing SHA-pinned
`docker/setup-buildx-action`, with `version: v0.38.0` and `cache-binary: false`,
may acquire a public Buildx executable. That executable is later trusted with
the existing BuildKit package-secret inputs. Its version selector and runtime
version check are not a binary content digest; this patch makes no checksum or
signature verification claim. The action, its artifact distribution and the
acquired executable are part of the reviewed trusted-runner/supply-chain boundary.
The action SHA and BuildKit OCI-index pin meet the explicit action/image pin rules;
the executable's byte-integrity guarantee is a residual, not an inferred proof.

### Daily scheduled ledger permissions (migration 0072)

`daily_forecast_attempts` is readable by API and worker roles. The API has no
ledger writes. The worker can insert claim columns and update only `state`,
`finished_at`, `failure_reason` and `summary`. Neither runtime role can delete
rows or write `recovery`; bootstrap removes stale column ACLs as well as table
ACLs. The terminal-state constraint requires recovery evidence for `abandoned`,
so ordinary worker finalization cannot authorize abandonment. The delivery-only
operator gains no daily ledger authority. Protected scientific input and forecast
lineage grants remain unchanged.

Recovery still requires a separately authorized owner operation and positive
confirmation that the run and every writer stopped. No recovery credential, CLI
activation or delegated recovery role is introduced here. Worker credentials are
shared across runs: SQL column grants do not enforce per-run ownership; the store's
exact claim checks remain the application boundary for normal finalization.

### Evaluation forecast reads

The exact `/api/v1/stations/{id}/evaluation-forecasts` route shares the rejected
route's reviewer-or-human authorization and GET-only credentialed human-dashboard
CORS policy. Station scope/review grants are checked before data reads. The route
accepts STANDARD only and restricts the ledger to configured tenant/deployment/groups.
Publication-gated reviewer tokens receive no values, QC/input-quality flag detail,
or detailed provenance from either accepted or rejected records. No alternate
value URLs are returned. Admin and granted humans retain full review access.
Success, errors and preflight responses are no-store. The ledger dependency borrows
the authenticated request transaction and exposes only reads, not write methods
or write grants. Read activation is independent of schedule activation.

### OAuthLib device-code dependency fix

The frozen lock uses OAuthLib 4.0.0 to fix CVE-2026-49272
(GHSA-3jp2-3mrg-2vxc), which affects OAuth2 device-code grant validation.
It is transitive through Prefect, Apprise and requests-oauthlib. Apprise's
OAuth1 signer is checked offline; this update adds no application OAuth endpoint
and changes no application authentication, grants or scanner exceptions.


### BAFU discharge-unit integrity (D1 build only)

Migration 0076 uses invoker-rights mutation-boundary and deferred guards, not
privileged write functions.
The empty approved scopes bind exact source/station/time and registry identities.
Bootstrap creates a separate NOLOGIN `sapphire_bafu_maintenance` role for immutable
scope/hold/release approvals; `sapphire_operator` keeps only DHM delivery authority.
Normal workers append ingest records through column grants and read safe owner-rights
security-barrier projections. They cannot read raw captures/before-images or release
holds. API grants are limited to the nonnumeric hold/release predicate columns.
Generated identity/audit/transaction fields are excluded from caller INSERT grants.
Admission INSERT and effect guards enforce READ COMMITTED and station serialization
in the database, not only in the Python caller. Event/receipt eligibility is
rechecked by deferred checks even without a numeric mutation. PostgreSQL permits
early execution with SET CONSTRAINTS; therefore admission INSERT also rejects
supersession of current-transaction effects, and an immediate OLD/NEW observation
AFTER ROW guard prevents invalidating current-transaction receipt snapshots,
including later BEFORE-trigger rewrites. Any admitted or rejected journal identity
pins its station network/code/kind, even without an approved scope; metadata
edits remain legal. BAFU binding changes and scope approvals require READ COMMITTED
before private binding reads. The station pin runs AFTER UPDATE to see final tuples.
Admission retains its station row share lock. Final event/receipt observation reads
retain share locks until commit; concurrent QC may wait without entering proof hashes.
Scope approval keeps its plain station SELECT and existing advisory lock; no
maintenance station UPDATE grant is required. Journal-row
transaction IDs survive early checks and roll back with their effects; caller
correlation settings are not finality authority. Historical receipts are not
frozen across transactions. Native float8 row proofs are
independent of caller output precision; signed-zero equivalence is deliberate.
Direct SQL may invert row/advisory lock order: deadlocks fail closed, not silently
bypass guards. Concurrent scope activation remains unsupported; pause writers.
No repair/rollback write operation, credential, live scope or activation is added.
The migration owner is trusted to own the safe views; runtime schema CREATE remains
denied. See [database guards and recovery constraints](../spec/database-schema.md#approved-scope-database-guards-d1-build-dormant-until-explicit-approval).


The D1 safe `bafu_unit_observation_read_state` view is SELECT-only for API, worker
and the existing delivery operator. It contains no raw source values. The
invoker-rights conditional QC function confers no UPDATE privilege: API remains
read-only. It accepts only a current snapshot token and never releases a hold.


Migration 0078 adds invoker-rights bounded QC read/batch-CAS functions, worker-only
safe boundary-marker SELECT, and EXECUTE-only `observation_qc_lock` for worker,
delivery operator and maintenance. It adds no private read or station UPDATE grant.
Actual observation and unit-context mutations join this transaction lock through
immediate final-row triggers; resets and deferred-constraint drains cannot release it.
Maintenance remains NOLOGIN. Unit journal UPDATE/DELETE/TRUNCATE stays forbidden;
runtime observation TRUNCATE is ungranted. Direct lock-order inversions can deadlock;
five-second lock timeouts and database aborts fail closed. See the 0078 database
serialization contract. Scope activation stays paused; these builds are not approval.

### Scoped latest-observation projection

`GET /api/v1/observations/latest` uses the PRINCIPAL bearer gate. Consumer and
reviewer scope filtering precedes station counts, UUID pagination and data reads;
admin retains the existing unscoped observation semantics. Consumer/reviewer
DHM delivery exclusion and trusted-unit predicates apply inside latest selection,
not after it. No human-session or forecast-publication authority is implied.
The window is explicit (default168h, maximum720h), page size<=200, and absent
visible data is null without revealing held/restricted history. All response
paths, including401/422/500, are no-store. This route does not change frontend
admission or permit fleet requests under the existing private-use agreement.


### Swiss overview read boundary

`GET /api/v1/swiss/overview` is bearer REVIEW-gated (reviewer/admin only), not a
human-session route. The packaged digest-pinned Swiss roster and configured
evaluation tenant constrain every role, including admin. Reviewer station grants
further narrow scope. Missing configuration or metadata drift fails closed before
data reads. All responses and preflights are no-store. The active publication gate
withholds reviewer CMAL values/details and BAFU for every role. Protected Nepal
observation deliveries are never included, including for admins. No display
thresholds, new grants, migrations, or ingestion activation are introduced in
Phase B. Phase C unavailable components do not imply safe levels.

### Shared NHS provider identity file

Forecast configuration may share the approved non-secret provider identity file
with native ingest through a read-only, existing-file bind. Keep operational
contents outside Git and CI. Verify effective container hashes and worker-UID
readability, including after any approved atomic replacement; a host hash alone
is insufficient. Other default-worker jobs can read the mapping but must not
select it implicitly. Diagnostics expose only approved paths, booleans and hashes,
never arbitrary Compose/Prefect environment or provider contents. The [NHS
procedure](../deployment/nhs-forecast-configuration.md) preserves exact source
authority and documents activation and rollback order.

### Swiss observation-history disabled read

The separate default-off reviewer/admin bearer route `/api/v1/swiss/observation-history` uses the same pinned roster and evaluation tenant authority as overview. Admin is not exempt from roster/trusted-unit/protected-delivery exclusions. Auth precedes strict query parsing. Scope, finite QC-passed measured discharge and current holds/exclusions precede counts, cap decisions and response metadata; no audit fallback is allowed. All responses and consumer-origin GET-only preflights are no-store; human/review POST CORS is not extended. Bound/timeout failures return generic 503; only eligible bounded diagnostics reach structured server logs. Feature admission is held pending cost, independent review and browser qualification. See the [wire and config contract](../spec/api-v1-review.md#swiss-observation-history-map-contract-27-disabled-build).


### Selected operational-weather storage boundary

`operational_weather_cache` permits `sapphire_worker` SELECT/INSERT/UPDATE only.
Neither runtime role may DELETE/TRUNCATE it; `sapphire_api` and PUBLIC receive no
cache privileges. Generic table browsing excludes the cache before COUNT/read.
The forecast-parent `weather_evidence_version` is a safe readable discriminator,
not raw lineage: NULL remains legacy, 1 requires selected immutable evidence, and
the database trigger refuses changing either value on an existing parent. Existing
authentication, purpose, station and publication checks still precede weather reads.
See the configured operational daily weather section of
[`types-and-protocols.md`](../spec/types-and-protocols.md) and migrations 0081/0082.

### Explicit provisional forecast service-token reads

The shared forecast list/detail's explicit `data_use=provisional_rating` branch is
a narrow reviewer/admin exception to STANDARD publication selection, not a global
publication bypass. Consumer tokens receive403. Existing reviewer tenant/station
scope is enforced by a safe-column header read BEFORE native_rating_lineage or
forecast values/weather; only materialized authorized IDs reach the existing
SECURITY DEFINER function with rejected=false. That function itself does not
authorize a bearer scope. Existing immutable native parent/linkage guards remain.

No grants/migration are added: raw input_lineage, rating-derived/capture/reference
reads and derivation writes remain denied. sapphire_api retains existing publication
write privileges for the verified-human STANDARD path; these GET branches perform
no publication writes/selection locks and service tokens gain no write authority.
Nonstandard publication insertion/status remains DB-rejected. Provisional410 is
unsupported; missing404/evidence503 do not imply withdrawal.

Station availability is a bounded page-only existence query gated by can_review;
consumer null requires no forecast-presence query, and out-of-scope stations stay
absent. Both station paths and shared forecast paths are no-store including outer
500, slash redirect and configured preflight responses. Existing CORS policy and
unrelated classifications are preserved. A frontend Worker may attach its existing
scoped reviewer key only after its own authorization; never expose it to browsers
or replace it with an admin key. Exact rating/derived-Q access remains deferred.

### Forecast-specific frozen rating-input history

`GET /api/v1/forecasts/{forecast_id}/rating-input-history` is reviewer/admin only.
The request's safe parent header is tenant/station/purpose scoped before invoking
`forecast_rating_input_history(uuid)`; returned parent identity must agree. The
shared API database role cannot enforce bearer scope by itself. Direct EXECUTE by
that role can select another provisional forecast ID: this is not bearer-level RLS.

Migration0083 grants only API EXECUTE on the bounded definer, owned by the trusted
migration principal with fixed `pg_catalog,pg_temp` search path. Its private JSON
shape helper is not executable by runtime roles. No raw table/column grants change.
Bootstrap resets both entrypoint ACLs before preflight and restores only projection
EXECUTE; downgrade removes only these new functions. The existing lineage function
and provisional list/detail `not_exposed` contract remain unchanged.

The projection checks original UTF-8 bytes against retained fingerprints, rejects
duplicate JSON keys, and validates frozen identity/QC/capture facts. This is byte
integrity plus semantic validation, not a new SQL canonical serializer. Frozen curve
identity hashes the preserving `json` lexical subtree, proven by golden PostgreSQL
tests; `jsonb` serialization is never hashed. Only typed Q/support and minimal curve
identity/validity leave the boundary. Unknown warnings/rejections fail closed; raw
exception text, feed/reference bodies and source levels are not returned or logged.

Reads are bounded and have a5s transaction-local timeout. Oversized or inconsistent
evidence returns503, never truncation or current-curve fallback. Every response,
including outer500, redirect and supported preflight, is no-store. This source
contract does not authorize any live migration or deployment.

History refusal ceilings:2MiB parent,256KiB per derived/capture body,16MiB cumulative
parent+derived+capture bodies,500000 JSON nodes,depth32,10000 linked samples,64 frozen
curve identities,2MiB projection and5s statement timeout. Repository2016-sample v1/v2
fixtures required increasing provisional8MiB/100000-node ceilings; this is not a
qualification of all real21-station curve/reference shapes. Larger shapes fail
unavailable until separately qualified. Native sample bodies include nested reference
copies; ancillary capture bytes are charged before hash/parse as well.

The frozen projection pins `extra_float_digits=3` as well as UTC so caller session
settings cannot round stored float8 discharge while constructing JSON. Regression
tests exercise the actual JSON projection under caller0/-15 settings. An empty
parent consumed-day list is corrupt evidence503; valid retained support exclusively
outside the seven-day display window still yields honest null slots.

Frozen reference checks bind the embedded curve copy semantically after bounded
strict parsing, while retaining the primary curve's exact lexical digest. Legacy
feed endpoints match literally; capture-backed references use producer-equivalent
HTTPS host/default-port/trailing-slash normalization. Provider text stays private.
Discharge is JSON number/null; QC rule version is required string/null. Native
JSON/UUID/time/number data exceptions become a fixed database error before leaving
the projection; cancellation, bounds and integrity failures remain failures.

Legacy custody requires typed UTC start/end, a nonempty evidence reference and
`start <= sample < end`. Capacity fixtures bind the full synthetic period before
hashing; earlier short-custody fixture timings are not final qualification. Sample
assertions use timestamp identity, not the projection's arbitrary fingerprint order.

Known first-cut availability limit: valid owner-assumed reference JSON can contain
high-precision decimal spellings that the producer rounds to float64. PostgreSQL's
exact numeric comparison can reject that representation even when the producer
accepts it. This returns503, never empty success or altered Q. It is a representation
compatibility limit, not corrupt input. Follow-up must align this narrow comparison
without weakening primary frozen-curve byte identity or parse budgets. Qualified
fixtures do not establish full21-station or all-history availability.

The integration security inventory explicitly includes the reviewed read-only
history definer. Current-head downgrade-refusal and readiness-isolation fixtures
pin revision 0083. Their exact ACL/schema rollback and scientific-oracle checks remain intact.


### Private network overview conditional read

The new `GET /api/v1/networks/{network}/overview` is PRINCIPAL-gated. For this
explicit contract, the owner/root accepted scoped reviewer fleet aggregation
equivalent to already-authorized station detail history. Consumers exclude
protected deliveries inside latest/hourly/failed-marker cohorts; reviewers/admin
retain detail-equivalent access. This is private review, not public redistribution.
The older latest-observation and Swiss exclusions remain unchanged.

STANDARD publication selection applies before values on both daily and ordinary
paths, including admin. Daily REJECTED references never load numeric evidence.
Provisional requires explicit opt-in and reviewer/admin scope before native lineage.
All stores and publication locks share the authenticated request connection.
Configured thresholds are batched only for the already-scoped roster. Datum
metadata preserves the QC-route reviewer/admin restriction: consumers receive
`water_level_datum.availability=not_disclosed`, without a value. A disclosed null
means no configured datum, never nondisclosure. Both metadata projections are
covered by the role-bound representation validator; read failures fail closed.

Only this route permits private conditional200/304 and route-local negotiated gzip.
Auth, persisted grants, purpose and the complete authorized projection are rechecked
before304; no shared body cache exists. Weak ETags bind token identity/scope and
semantic data but do not refresh generated_at. Vary includes Authorization, Origin
and Accept-Encoding. Errors, redirects and preflights remain no-store. Existing
consumer origins gain If-None-Match and ETag/Date exposure for this route only,
without additional credentials, origins or methods. See the
[network contract](../spec/network-overview.md).

# Shared discharge-history projection

The station observation-history route scopes the principal to tenant/station before
reading protected candidates. Provisional requests also require reviewer/admin
permission; ordinary consumer requests exclude protected DHM delivery rows.
Migration0085 exposes only `station_rating_history(uuid,uuid,timestamptz,timestamptz,boolean)`
to `sapphire_api` through EXECUTE. PUBLIC and other runtime roles have no EXECUTE;
raw rating/capture/reference SELECT remains denied. Bootstrap resets and restores
this optional ACL alongside the existing forecast-history projection.

The bounded STABLE SECURITY DEFINER function uses fixed `pg_catalog,pg_temp` search
path and UTC, checks parent tenant/station agreement, and emits only safe scalars.
The route remains responsible for bearer scope: the shared database role cannot
infer token entitlements. Ordinary results and the derived projection share one
statement snapshot. Newest stored evidence is chosen before source/QC comparison;
no older fallback or read-time conversion is permitted. Errors are generic 503
with no protected values in logs, and success/error/CORS responses are no-store.
See [the maintainer reference](../spec/api-v1-review.md#shared-station-discharge-history-map-contract-213) for resource limits.

Conversion warnings are retained worker assertions. This projection validates frozen
evidence identity and current source/QC agreement, but does not independently
recompute or certify conversion warnings, current rating policy or discharge science.

The new station-history projection permits at most 32 MiB aggregate parsed
evidence to cover measured valid seven-day histories above the initial 16 MiB
budget. Per-document, parsing-node, curve-count, response and candidate caps are
unchanged; existing forecast-input history keeps its separate limits.

Selected operational-weather evidence has a 384 MiB absolute decoded JSON ceiling;
its capture default remains 32 MiB, with explicit deployment opt-in for larger groups.
Store, API, retry and selected replay readers share bounded decompression and reject
truncated/trailing streams. This is separate from the station-history projection
32 MiB aggregate budget above; legacy unselected evidence behavior is unchanged.
Larger capture qualification must include reader memory/concurrency and preserve
read compatibility after configuration rollback.

The 21-station Nepal opt-in is capped at 288 MiB capture after qualification, below
the absolute reader ceiling. Worker capture/validation is qualified below 3 GiB;
fresh readers remain below 2 GiB each, paired reads below 4 GiB. Retain a compatible
reader after rollback; pre-increase images cannot read evidence above 128 MiB.

### Forecast weather summary projections

Migration 0094 adds `forecast_weather_summaries`: API SELECT only, worker
SELECT/INSERT only, with UPDATE/DELETE/TRUNCATE guards even for the owner. An
INSERT trigger binds parent identity, final manifest/snapshot digests and summary
identity/digest. The validating worker derives the summary from canonical weather;
the API verifies original blob integrity and these bindings before use. The
projection is not proof against a malicious worker/DB owner. Store and generic
table-browser reads preserve purpose isolation. Backfill requires a configured
tenant write principal and scoped explicit forecast IDs; GET never writes.


Migration 0095 records rating-derived availability with a database clock INSERT
trigger and the existing immutable-row guard. Existing rows use migration-time
upper bounds. The native forecast-lineage guard validates v2 daily grids and
requires each consumed fingerprint to be recorded by issue time. Forecast rating
history retains its fixed search path, tenant/station checks, resource bounds and
API-only EXECUTE grants; v1 evidence remains readable. No raw-source grants change.

Recording-time semantics: `recorded_at` is the database INSERT timestamp, not the
transaction commit time. A later rerun with an issue inside the original write
transaction can therefore admit evidence committed just after that issue. This
path does not promise exact historical transaction visibility or reconstruct
superseded versions; changed unreconciled/current-only evidence stays missing.
Migration 0095 locks the table before assigning one stable statement timestamp to
old rows, avoiding a full table rewrite, then restores the clock default for new
inserts. Quiesce writers during the normal migration rollout.
