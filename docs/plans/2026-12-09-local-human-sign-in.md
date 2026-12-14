---
status: DRAFT
ready_scope: M1 (spike) and M1b (MFA switch) are done (merged, #762). M2-M5 are NOT READY: the security review is folded in (see Security requirements) but needs an independent review of this revision before the orchestrator may set READY.
created: 2026-12-09
---

# Local human sign-in for CHWRR hydrologists

Give each named CHWRR hydrologist an individual browser login that yields the
named-human principal the API already accepts. The CHWRR identity provider is
unknown; the owner decided (2026-12-09) to run our own sign-in now. Institutional
SSO stays a later wish and must remain possible.

**Deployment context (owner, 2026-12-09).** The system runs on an internal
network, not reachable from the public internet. Individual accounts stay
(they are what makes "who corrected this" auditable and lets access end per
person). Hardening that only matters for an exposed service is reduced to a
"required if exposure ever changes" list, marked (EXPOSED) below. The owner's
choice of identity server: Keycloak first, Zitadel as a fully equal candidate in
the same spike; if both pass, prefer the lighter one only after its claims, key
rotation, lockout, audit and config-as-code have been verified the same way.

**Review status.** Independent Claude review 2026-12-09: READY WITH CHANGES
(folded in below). Codex review 2026-12-09: NOT READY (four blockers, five
should-fix; all folded in "Codex review additions"). Final Claude review
2026-12-09: ACCEPT WITH LISTED EDITS (applied). The owner-commissioned security
review (2026-12-14) is folded in as requirements R1-R6 below; owner decisions of 2026-12-14: MVP mode,
internal network only, second factor off, hardening later, login page on HTTPS under its own host name.

**Review gate.** Implementers MUST NOT implement M2-M5. Independent Claude and Codex reviews are done (three rounds,
all folded). READY scope is M1 (spike, throwaway profile, no live effect) and M1b
(the MFA switch, default true) only. M2-M5 stay NOT READY until the spike result
is recorded and the owner-commissioned security review (authentication, secrets,
a new container) clears; its required changes are R1-R6 below. No author approves their own output, and only the
orchestrator sets READY.

First consumers: lead-hydrologist corrections (level-correction plan M4b,
`2026-12-09-level-correction-alignment.md:317`) and forecast publication
(Plan 341 T3, `341-chwrr-forecast-publication-api.md:57`).

## Verified starting point

| Fact | Evidence |
|---|---|
| The API verifies a Bearer JWT: header `alg` must equal the configured RS256/ES256 and carry a `kid`; JWKS fetch; `iss`, `aud`, `sub`, `iat`, `exp`, `nbf` required | `api/human_auth.py:105-131` |
| Lifetime <= 30 min, skew 60 s, and an `amr` list or `acr` string from the configured accepted values | `human_auth.py:133-164` (limits, `_MAX_LIFETIME_SECONDS`/`_CLOCK_SKEW_SECONDS`) |
| Configuration is ONE issuer, one JWKS URL, one audience. Issuer AND JWKS URL must be HTTPS | `human_auth.py:36-55`, `:63-75` |
| The returned identity takes `issuer` from config, not from the token | `human_auth.py:131` |
| `(issuer, sub)` resolves to a local user each request, so a disabled user or revoked grant bites on the next request | `human_auth.py:200-210`; `security.md:20-25` |
| Tables exist: `users` (tenant, `username`, `display_name`, `role`, `is_active`), `user_external_identities` PK `(issuer, subject)`, `human_station_grants` with same-tenant composite FKs. No password or TOTP columns | `db/metadata.py:2690-2758` |
| Operator CLI exists: `create`, `link-identity`, `disable`, `grant`, `revoke`, each with a system-actor audit row carrying the operator handle | `cli/hydrologists.py:25-45`, `:160-186` |
| `security.md` §Session-based authentication (`:239-251`) specifies in-API passwords, TOTP, HS256 JWTs and refresh cookies. It is marked deferred (`:77`, `:153`) and conflicts with the shipped RS256/ES256-only verifier | `security.md:239-251` |
| Only `/api/v1/review/forecasts` (GET/POST) and one GET route get dashboard-origin CORS | `security.md:39-47`; `ScopedCorsMiddleware` |
| The dashboard is a separate repository (`sapphire-flow-map`) | Plan 341 `:26`, `:59` |
| Compose has `postgres` (also hosts a separate `prefect` database), `api` (on `backend`+`frontend`), `caddy` (80/443, `frontend`) | `docker-compose.yml:25-33`, `:61`, `:352`, `:368-397` |

Unverified: the claim set a stock Keycloak token carries (M1 spike).

## Options

Owner decision (2026-12-09): simple, robust, open source, and swappable or
connectable to institutional login later. Pick: **Keycloak; Zitadel is the named
fallback if the M1 spike fails; our own issuer (a) is a last resort only.**

| Option | For | Against |
|---|---|---|
| (a) Own issuer in SAPPHIRE | `human_auth.py` unchanged; no new container | We write and maintain passwords, TOTP, lockout, PKCE, redirects, key rotation: most custom security code. Last resort, needs a new security review |
| **Keycloak** (pick) | Mature; local users, enforced TOTP (when required), brute-force lockout, admin console, identity brokering (SAML/OIDC), realm export as code | Java, heavy (about 0.5-1 GB RAM, unverified); large admin surface; `amr`/`nbf` need configuration (unverified) |
| Zitadel (fallback) | Lighter Go binary; local users, TOTP, OIDC and SAML federation; event audit trail | Younger; own Postgres schema; instance config as code less established (unverified) |
| Authentik | Local users, MFA, federation, friendly UI | Python app plus worker; needs checking for Redis and token-claim control (unverified) |
| Dex | Tiny; good broker | No local users or TOTP: it forwards to another IdP, so cannot be the first login. Rejected |
| Authelia | Light; TOTP | A forward-auth proxy for web apps, not a general API token issuer. Rejected |
| (c) Session cookie in API | None over (a) | Same custom code as (a), CSRF exposure, bypasses the bearer-only verifier (`security.md:645`). Rejected |

**Why a broker.** SAPPHIRE trusts exactly ONE issuer, the IdP. Institutional
login (a CHWRR or national SAML/OIDC provider) is later added INSIDE the IdP as
a brokered identity provider; users still receive tokens issued by our IdP.
So SAPPHIRE never needs a second issuer, which removes the single-issuer
limit of `human_auth.py` (one issuer from config, `:36-55`, `:131`) as a
problem: no code change for SSO, only IdP configuration.

**The `sub` rule that keeps swap cheap.** A SAPPHIRE user is linked by
`(issuer, sub)` in `user_external_identities` (`metadata.py:2720-2734`), where
`issuer` is always the IdP's and `sub` is the IdP's stable user id. When a
person with a local account later signs in through their institution, the IdP
links the federated login to the SAME IdP user (account linking), so `sub` and
the SAPPHIRE `users` row do not change and audit rows keyed by user UUID stay
continuous. Never key on email or username. If we ever replace the IdP itself
(Keycloak to Zitadel), the issuer string changes: add the new
`(issuer, sub)` with `hydrologists link-identity` (`cli/hydrologists.py:171`),
which already supports several identities per user, then retire the old one;
the config switches issuer once, in one maintenance window. Unverified: that
Keycloak's account-linking flow keeps `sub` stable for an existing local user
(M1 checks it).

### Cost of (b), stated honestly

- One new long-running container (Java, order of 0.5-1 GB RAM) on the `backend`
  and `frontend` networks, digest-pinned, `cap_drop: ALL`, non-root. Unverified:
  fits the current staging host's memory headroom; measure in M1.
- One new database (`keycloak`) in the existing postgres with its OWN non-superuser
  role (R3; do NOT copy the `prefect` precedent, which connects as the owner at
  `docker-compose.yml:61`). It joins the existing backup
  and restore rehearsal scope (`security.md` restore rehearsal section); an IdP
  restored out of step with `users` rows is the main new failure mode, so the
  rehearsal must restore both together and sign in afterwards.
- A Caddy route, a new image to patch (Dependabot covers compose), admin credential and signing keys to protect, an upgrade runbook.
- The admin console must NOT be routed by Caddy at all, even on an internal
  network: the proxy is an allowlist that answers 404 to everything else (R2),
  and an exit test proves it.
  Console access is by SSH tunnel, like the Prefect UI. Decide whether users get
  the realm account page (`/account`); default no. (EXPOSED) A rate limit on the
  login endpoint at Caddy, on top of the IdP's own lockout.

**First admin.** The bootstrap admin comes from a Docker secret read by a shell
wrapper (R6), is used once to create a named administrator (with the second factor
if it is on), and is then deleted. A second named administrator is created in M3
(it is needed to approve resets; today none exists).

**Offboarding.** The authoritative cut-off is the CLI `disable`
(`hydrologists.py:122`, flips `users.is_active`, seen on the next API request).
The IdP disable only ends renewal and is hygiene. The runbook says so and a
test shows a token still valid at the IdP gets 401 after the CLI disable.

**Upgrades.** A pinned image, a pre-upgrade realm export and database backup,
and a documented rollback. This is the main ongoing work for one IT person.

**Broker linking.** When institutional sign-in is added later, the first-login
flow is link-only (never auto-create), so `sub` for existing people is kept.

## Design (option b)

**Realm and client.** One realm `sapphire`. One public client for the dashboard:
Authorization Code with PKCE only; exact redirect URI(s) and web origin equal to
`SAPPHIRE_HUMAN_DASHBOARD_ORIGIN`; implicit and password grants off. Access
token: RS256 (or ES256), lifetime at most 5-10 minutes (the verifier allows 30;
shorter limits the window after a disable), audience mapper set to the API
audience, `nbf` present. Required for the existing verifier: `nbf`, `aud`, and (when
`SAPPHIRE_HUMAN_REQUIRE_MFA` is true) an MFA assurance value (see below).

**Accounts.** An administrator creates each user in the admin console; there is
no self-registration and no social login. A required-actions set forces a
password change and, when the second factor is required, TOTP enrolment at first login. Realm login is brute-force
protected (temporary lockout after N failures, then a wait; N and the wait are
owner inputs).

**Password policy.** Minimum 12 characters, no username, not in a bundled
breached/blacklist, no forced periodic rotation. Hashing is the IdP's built-in
(PBKDF2 or Argon2 per version; unverified which default is used; pin the
algorithm and iteration count in the realm export and have the security review
confirm it).

**Second factor (owner decision pending; recommendation below).** The system is
internal-only, so we recommend an explicit setting: second factor OFF for the
internal MVP, ON automatically required if the service is ever reachable from
outside. Today the verifier always demands the assurance claim, so this needs a
small separate code change: a `SAPPHIRE_HUMAN_REQUIRE_MFA` setting (default
true), a test for both values, and an update of `security.md:242`. The spike
still proves the claim so switching it on later is a configuration change, not
a project. Everything below about TOTP applies when the setting is on.

**MFA when required (`security.md:242`).** TOTP is a required action and the
browser flow has a conditional OTP step that cannot be skipped. The token must
carry the assurance the verifier demands. Keycloak does not emit `amr` by
default and `acr` needs level-of-assurance mapping (unverified for the pinned
version), so M1 must prove which of `amr` or `acr` is produced for a
password-plus-TOTP login and not produced for a password-only login. Set
`SAPPHIRE_HUMAN_OIDC_MFA_AMR` or `_ACR` to exactly that value. If neither can be
produced without custom code, stop and escalate rather than relaxing
`_check_claims`. TOTP seeds live in the IdP database; MFA reset (lost phone) is
an administrator action with a second administrator or an out-of-band identity
check (owner decision).

**Token renewal (blocker from review).** An iframe silent renewal breaks when
the browser blocks third-party cookies, and a full-page redirect loses unsaved
state such as a correction preview. M1 picks one: rotating refresh tokens held
in memory by the client library (preferred), or an IdP hostname on the same
site as the dashboard. A reload, and a token expiry in the middle of an edit,
must not lose a preview or force a surprise sign-in; both are spike criteria.

**Session, refresh, logout.** The IdP browser session cookie is `Secure`,
`HttpOnly`, `SameSite`. The dashboard keeps the access token in memory only (not
localStorage, per `security.md:243-244` intent) and renews it through the
authorization-code flow with the IdP session (silent redirect), or through
rotating refresh tokens if the dashboard library requires them. Idle session
about 30 minutes, maximum about 12 hours (owner inputs), so a lead signs in once
per working day. Logout calls the IdP end-session endpoint. Disabling a user
takes effect (i) at the API on the next request via `users.is_active` (existing
behaviour), and (ii) at the IdP by ending sessions and blocking refresh; the
CLI `disable` comes first and is the authoritative cut-off; the IdP disable follows (see Offboarding and M3).

**Mapping to SAPPHIRE.** The IdP user id is the stable `sub`. The local user is
created by `hydrologists create --issuer <realm issuer URL> --subject <sub>`
(`cli/hydrologists.py:166-170`), which sets tenant and display name. Grants stay
in `human_station_grants`, managed only by the CLI. Tenant isolation is local:
a user belongs to one tenant (`users.tenant_id`) and grants are bound to
same-tenant stations by composite FK (`metadata.py:2750-2758`). The IdP carries
no tenant or role claims and nothing in the token is trusted for authorization
beyond `(iss, sub)`. Because one realm could contain users of several tenants,
the realm is per deployment (one deployment = one tenant today); if a deployment
becomes multi-tenant, open a separate decision.

**API configuration.** The verifier needs an HTTPS issuer AND an HTTPS JWKS URL
(`human_auth.py:44-49`) and the issuer string must equal the token `iss`
exactly. The API container fetches the JWKS through Caddy at the HTTPS login host
and trusts its CA (R1); plain `http://keycloak:8080` is rejected by `OidcConfig`.
Never weaken the HTTPS check. Set Keycloak's frontend/hostname URL so `iss` is stable and equals
the configured issuer.

**Dashboard.** `sapphire-flow-map` (separate repo) uses an OIDC code+PKCE
client library, holds the token in memory, and sends
`Authorization: Bearer <token>`. CORS stays as today: exact dashboard origin,
GET/POST only on the review prefix, GET on the named GET route, no wildcard, the
header is explicit and credentials are not used (the middleware permits them, `cors.py:54,68`) (`security.md:133`,
`:645`). Plans 341 T3 and the correction plan add their routes to the scoped CORS
list when they ship; this plan adds none. The IdP's own web-origin list is
the same single origin.

**CLI.** `python -m sapphire_flow.cli.hydrologists` keeps working unchanged. It
stays the only way to create the local user, link identities and change grants;
the IdP only proves who someone is. The runbook gives the exact three-step order:
create IdP user (console), run `create`, run `grant`.

**Audit.** IdP event log (login, failed login, lockout, MFA, admin changes;
retention is set explicitly in the realm export, not left to the default) is
exported with backups. SAPPHIRE `audit_log` keeps grant,
link and disable rows (`hydrologists.py:25`) and, from T2/T3, decisions by user
UUID; join by `sub`. The API sees only tokens, so no SAPPHIRE login rows; if the
security review needs them, an IdP event webhook is a follow-up.

**Secrets and keys.** New Docker secrets: Keycloak admin password, Keycloak DB
password. The realm signing keys live in the IdP database; the verifier needs no
secret (public JWKS). Rotation: add a new key in the IdP, keep the old for the
token lifetime plus the JWKS cache (`lifespan=300`, `human_auth.py:166-176`),
then remove it; rehearse once in M1. Secrets follow `security.md` Docker-secrets
rules; none in env files or logs.

**Lost password.** No email reset in the MVP: an administrator sets a temporary password and re-arms the required actions.

## Security requirements (independent security review 2026-12-14, folded)

Verdict: go, with the changes below. The API verifier was checked and is sound
(pinned algorithm, single issuer from config, audience, lifetime, `typ`; nothing in
the token grants rights beyond `(iss, sub)`; the local `users` row is the cut-off,
so CLI `disable` bites on the next request). MVP mode: proportionate, hardening
later. Milestone gate: R1-R4 before M2 is accepted; R5 before corrections are
enabled (level-correction Stage 2 write routes); R6 may follow M2.

**HTTPS source per environment (owner, 2026-12-14).** The login page has its own
host name and is HTTPS-only (port 80 only redirects). Dev machine: the proxy's
built-in local CA, trusted on the Mac once, and the API container trusts the same CA.
Cloud server: a Tailscale-issued certificate (assumed reachable over Tailscale only;
see Open questions 9). CHWRR later: a local CA installed once on staff computers, or
Tailscale.

- **R1 (M2). HTTPS login host, API trusts the CA.** Own host-name block served over
  TLS (today's default site is plain `:80`, `Caddyfile:5`); API container (read-only)
  gets the CA file mounted and `SSL_CERT_FILE` (or `REQUESTS_CA_BUNDLE`) set; Caddy
  carries a network alias for the host name on `frontend` so the API resolves it
  inside Docker. Exit test: the API verifies a real token against the HTTPS JWKS
  from inside compose. Cookies must be `Secure` (spike finding 2: `SameSite=None`);
  verify with the final proxy headers.
- **R2 (M2). Allowlist, then 404, on its own host.** Modelled on the DQ-board block
  (`Caddyfile:26-37`): a matcher of the realm paths a real login needs (OIDC
  protocol, login actions, discovery, static resources; verify the exact set against
  a real login including the update-password action), `reverse_proxy` for those,
  `respond 404` for everything else. The admin console and master realm are never
  routed (set `KC_HOSTNAME_STRICT=true` and an admin host name that is not routed).
  Negative CI test over a list of reachable-but-unwanted paths (account console,
  client registration, master realm, admin API, metrics, health). Not a sub-path
  of the API origin (shared cookies and CSP). Confirm in M2 that health and metrics
  sit on Keycloak's separate management port, which is not proxied.
- **R3 (M2). Own database role.** A non-superuser `keycloak` role owning only the
  `keycloak` database, own Docker secret, `REVOKE CONNECT ON DATABASE keycloak FROM
  PUBLIC`, and `REVOKE CONNECT ON DATABASE sapphire FROM keycloak`
  (mirror `docker/bootstrap-roles.sql:545-554`, which does this for `prefect`);
  idempotent on existing volumes. Grant-matrix test: keycloak cannot connect to
  `sapphire`, app roles cannot connect to `keycloak`.
- **R4 (M2/M3). Backup and restore order.** The Keycloak database holds password
  hashes, TOTP seeds and the signing key, so: (1) a separate encrypted dump of it in
  the same backup job as the `sapphire` dump (same encryption as Plan 162), own
  read-only backup role; (2) a dated offboarding list (person, time, operator)
  kept outside the database, e.g. a text file in the runbook folder, because a
  restored `sapphire` database would otherwise reactivate someone disabled since
  the dump; (3) restore order: restore both databases, start the API with
  `SAPPHIRE_HUMAN_OIDC_*` unset (human sign-in answers 503), replay the list through
  the CLI `disable`, only then reopen. A restore also rolls the signing key back.
  Rehearse once (the M3 rehearsal).
- **R5 (before corrections are enabled; level-correction plan). Writer login off by
  default.** The `sapphire_correction_writer` login role is created with no login and
  no password until the owner enables it; its secret is mounted only by an opt-in
  overlay (like `docker-compose.dq-board.yml`), never by the base `api` service;
  grant-matrix test asserts "login disabled by default". Once enabled the API process
  is the trust boundary (the database cannot tell which person wrote), so a
  route-matrix test must prove every write route requires a signed-in person plus the
  per-station grant. This must land before corrections are enabled; coordinate with
  `2026-12-10-level-correction-stage2.md`.
- **R6 (may follow M2; before M5). Admin secret, realm drift, admin hygiene.** The
  bootstrap-admin secret is read by the wrapper pattern in
  `docker-compose.dq-board.yml:19-23` (exported for the process only, never via
  `environment:`), the container recreated after bootstrap, no second bootstrap
  admin on restart. Realm import applies only to a realm that does not exist yet, so
  add a drift check (live token lifetime, lockout, redirect URIs, clients, mappers vs
  the file) and a lint that fails on any client other than the dashboard client, any
  wildcard redirect URI, or direct-access grants (the spike's test-only password-only
  client must never be committed). Two named administrators, bootstrap admin deleted,
  admin events on (an IdP administrator could create a user with a chosen id, so admin
  events are the only verified record of account changes).

**Smaller, not blocking.** Give Keycloak its own network shared with postgres and
Caddy only (not `backend`); container hardening (`read_only` with tmpfs, `cap_drop:
ALL`, `no-new-privileges`, the 1 GB memory ceiling, digest pin); the CLI audit
records a typed operator handle, not a verified person (say so in the runbook);
key rotation order from the spike (passive key, wait over 300 s, activate, retire
later) goes verbatim in the runbook; the realm lint asserts the access-token mapper
set (including `typ: Bearer`) so an upgrade cannot change it silently.

### Required if exposure changes (not required for the internal MVP)

Second factor on (`SAPPHIRE_HUMAN_REQUIRE_MFA=true`, TOTP required, `MFA_AMR=otp`,
second administrator for resets); rate limit login and token endpoints at the proxy,
HSTS, public certificate, abuse monitoring; replace source-IP gates with real
authentication (the DQ-board `remote_ip private_ranges` gate does not cover
Tailscale's 100.64.0.0/10 and sees NAT addresses on some hosts); breached-password
list, shorter lifetimes, reviewed email reset, WebAuthn; own network segment, WAF,
external penetration test of the login flow; a post-login TOTP step for brokered
institutional SSO (spike: `amr []`); patch cadence of days for the IdP.

## Codex review additions (2026-12-09, folded)

Binding on the milestones below; where they conflict, this section wins.

- **MFA switch has its own milestone (M1b, small code PR after the M1 spike).**
  `SAPPHIRE_HUMAN_REQUIRE_MFA` is wired through Compose, default true, invalid
  values rejected. Explicit false bypasses only the assurance check; every other
  `_check_claims` rule stays. With true, the assurance configuration is required.
  The existing token rejection tests run in both modes; both security sections
  (`security.md:16-37`, `:239-249`) are updated. The M3/M4 TOTP exit checks apply
  only when the setting is true; with it false they check password sign-in.
- **M2 needs the realm import (from M3) before acceptance**, and the IdP database
  and role must also be provisioned on existing volumes (`init-db.sh` runs only
  at database initialization): add an idempotent provisioning step. Acceptance is
  a real browser login including assets and JWKS through the internal ingress,
  not only the discovery document; the admin console is reachable only through
  a tested SSH tunnel.
- **Browser contract, explicit:** transaction-bound S256 PKCE, `state` checked,
  callback rejection tested; the API verifier has no token-type check, so a test
  proves ID and refresh tokens are refused at the API (also with MFA off).
- **Offboarding and restore order:** disable locally first (CLI), assert 401 with
  an unexpired bearer, then disable at the IdP. Back up the IdP database
  explicitly with the application database. After any restore, reconcile
  revocations made since the backup before reopening access.
- **M1 runs both candidates against identical criteria** (including lockout
  thresholds, unlock and audit evidence), with the footprint ceiling agreed
  before testing, benchmarked locally until staging is authorized.
- **Reload and refresh:** in-memory tokens do not survive reload; specify session
  recovery and draft preservation, and test logout, idle expiry and refresh-token
  reuse when rotation is chosen.
- **Bootstrap cleanup exit check:** named admin can sign in, the temporary
  admin's sessions are revoked and the account deleted, the bootstrap secret mount
  is removed.
- **Issuer retirement procedure (written before institutional SSO):** verified
  subject mapping, coordinated issuer/JWKS/client cutover, rollback, and explicit
  retirement of the old `(issuer, sub)` links.
- **CORS inventory:** the M4 test lists both GET routes, naming `rejected-forecasts` and `evaluation-forecasts` exactly
  (`api/cors.py:18-24,48-69`) and asserts a wrong origin receives no
  `Access-Control-Allow-Origin`.

## Milestones

Each milestone is a separate PR with a patch bump and a green full suite.

### M1. Spike and decision record (HIGH RISK: security, authentication)

Run Keycloak first on a throwaway profile (not in the default compose) and
record numbers in this plan. **Pass requires all of:**

1. Tokens verify through the UNMODIFIED `HumanTokenVerifier`: RS256 or ES256,
   `iss`, `aud` (audience mapper), `iat`, `nbf` (may need a mapper, unverified),
   `exp - iat` at most 30 min (target 5-10), clock skew at most 60 s.
2. An `amr` or `acr` claim that is accepted for password+TOTP and absent or
   rejected for password-only. State the needed mapper or authentication-flow
   level mapping; `SAPPHIRE_HUMAN_OIDC_MFA_AMR/_ACR` is set to that value. This still runs even though
   the MVP runs with the second factor off: it proves the switch-on path.
   Proof is a negative integration test: take a real password-only token and a
   real TOTP token and assert `_check_claims` (`human_auth.py:153-163`) rejects
   the first and accepts the second. The mapper or level setting lives in the
   realm export, not in prose.
3. The HTTPS JWKS URL is reachable from the API container inside the
   deployment (via Caddy or internal TLS), with `iss` equal to the configured
   issuer.
4. Memory measured on the staging host AND the Nepal cloud host after one
   login burst; record the numbers and set a ceiling (proposal: 1 GB resident;
   owner confirms).
5. Realm configuration exports as code with no secrets.
5a. Renewal: a page reload and a token expiry during an edit lose nothing and
   do not rely on third-party cookies (see Token renewal).
5b. Footprint and usability: login page payload on a slow link; whether the
   login pages support Nepali (unverified); upgrade and rollback rehearsed once.
6. `sub` is stable across logins; a CLI-created user resolves; a disabled user
   gets 401 on the next request; key rotation rehearsal passes; account linking
   keeps `sub` (see the `sub` rule).

**Decision rule.** Run Keycloak first. If it passes all, Keycloak. If it fails
on footprint or claims, or if the owner prefers the lighter option, run the same
spike on Zitadel and choose by the same criteria. Both fail: option (a), with a new plan revision
and a new independent security review before any code.
Tests: an integration test (marked, existing container pattern) for the
verifier against the real IdP, covering 1, 2 and 6.

#### M1 result and decision record (spike run 2026-12-09, local Docker only)

**Recommendation (PROVISIONAL, pending the security review, staging/Nepal-host memory measurements and a real-browser check): Keycloak 26.4.7. Zitadel v4.4.0 fails criterion 2.** Both
ran against identical criteria with the unmodified `HumanTokenVerifier` and the
real `PyJWKClient` over HTTPS (Caddy internal CA, issuer URL equal to the JWKS
host). Images: `quay.io/keycloak/keycloak:26.4.7` (tag 26.4 digest
`sha256:9409c59b...`), `ghcr.io/zitadel/zitadel:v4.4.0`
(`sha256:3e5191e7...`), `postgres:17`, `caddy:2`. Scripts were throwaway and are
not committed (no spike convention in the repo); the evidence below is the
record. Staging and the Nepal cloud host were NOT touched.

| # | Criterion | Keycloak | Zitadel |
|---|---|---|---|
| 1 | Verifier accepts a real token: RS256, `iss`, `aud`, `iat`, `nbf`, lifetime 300 s | PARTIAL (rests on a static `nbf`): Keycloak emits no `nbf`; a hardcoded-claim mapper `nbf: 0` (config only) satisfies the verifier. It carries no meaning; the `iat`/`exp` window still binds. Security review should accept or reject this | PASS: native `nbf`, `iat`, 300 s; `aud` is a list of project and client ids, so `SAPPHIRE_HUMAN_OIDC_AUDIENCE` would be the numeric project id (cannot be a chosen name) |
| 2 | `amr`/`acr` present for password+TOTP, absent for password-only (real tokens) | PASS: native `oidc-amr-mapper` + per-step reference config: TOTP token `amr [pwd, otp]`, `acr mfa`; password-only `amr [pwd]`, `acr pwd`. Verifier with `MFA_AMR=otp` (or `MFA_ACR=mfa`) accepts the first and rejects the second. A client asking `acr_values=pwd` gets a token the verifier rejects | FAIL: access token has NO `amr`/`acr` (only the ID token has `amr [pwd, otp, mfa]`, which the API must not accept). Actions v1 `pre access token` sees only org, application, claims, user: not the login methods. A static action claim makes the verifier accept a REAL password-only token (reproduced: user without TOTP under relaxed policy was accepted). Only custom code outside the IdP could fix it: the plan says escalate, not relax |
| 3 | HTTPS JWKS reachable from a container on the deployment network, `iss` equals config | PASS (container verify ACCEPT; issuer `https://idp.localhost:8443/realms/sapphire`; port is part of `iss`) | PASS (same method, issuer `https://idp.localhost:8444`; needs `h2c` upstream in Caddy and the external port set to match) |
| 4 | Memory (ceiling 1 GB resident, agreed up front), local only | PARTIAL (local Docker only, ceiling met there): 575 MiB idle, 584 MiB after 108 logins (12 parallel TOTP + 96), cgroup anon 594 -> 607 MB, peak incl. file cache 832 MB at a 1 GiB limit; plus about 80 MiB Postgres share. Start 10 s, upgrade restart-to-ready 16 s. Staging and Nepal-host numbers NOT measured | PASS: 170 MiB idle, 200 MiB after 108 logins (3.4 s for 12 parallel; 25 s for 96). Postgres 118-160 MiB. Not measured on staging or Nepal host |
| 5 | Config as code, no secrets | PASS: realm JSON imported by `--import-realm` on every fresh stack (flow, clients, mappers, lifetimes, lockout, password policy, events retention, locales); `partial-export` has 0 users, 0 secret keys; no secret in the file | PARTIAL: no declarative export; the same settings were applied by about ten Management API calls (scriptable, a Terraform provider exists but was not tried) |
| 5a | Reload and mid-edit expiry without third-party cookies | PARTIAL (protocol evidence only, no real browser): refresh-token grant is a plain POST with CORS (no cookie); refresh tokens rotate; reuse of a rotated token returns `invalid_grant` and kills the chain; refreshed token keeps `amr`/`acr`/`sub`; `prompt=none` as a TOP-LEVEL redirect restores a code from the session cookie with MFA claims intact; idle limit enforced (6 s test: refresh after 10 s refused). NOT tested in a real browser with third-party cookies blocked; draft preservation across reload is a dashboard contract item (M4) | refresh rotation works and CORS is allowed, but reuse of an old token does NOT revoke the newest one |
| 5b | Footprint, Nepali, upgrade/rollback | Login page about 1.78 MB uncompressed first load (patternfly css 1.57 MB), about 182 KB when Caddy adds `encode gzip zstd` (6 s at 256 kbit/s), assets cached 30 days. Nepali is NOT built in (37 locales, no `ne`/`hi`), but realm localisation overrides for `ne` work and render (4 keys proven; a full translation is owed). Upgrade 26.3.5 -> 26.4.7 on a populated DB: ok, same `sub`, old refresh token still valid, 16 s. Rollback = restore the pre-upgrade `pg_dump` (older image on the migrated DB only warns and is unsafe): ok, same `sub`, 29 s | Login page 14 KB. Nepali impossible: `ne` is rejected even for custom login text ("Language is not supported"). Upgrade/rollback NOT tested |
| 6 | `sub` stable; CLI-created user resolves; disabled gets 401; key rotation; lockout; audit | PASS: `sub` identical across logins (and after upgrade/rollback); `hydrologists create` user resolves through `require_human_principal` against the real migrated DB; password-only token refused with MFA required; after CLI `disable` the same unexpired bearer gets 401. Key rotation: adding a new ACTIVE key at once makes the long-lived API verifier reject new tokens (cooldown 60 s, cache 300 s); the safe order is passive key first, wait more than 300 s, activate, retire the old key later (rehearsed: new token accepted immediately after activation; old token still accepted until the cache refreshes). Lockout: 5 wrong passwords then the correct password+TOTP refused, the response does not reveal the lock, admin unlock works, auto-unlock after the wait works (15 s test; 900 s configured). IdP disable: refresh and login refused. Audit: 51 LOGIN_ERROR / 142 LOGIN events with error codes, USER_DISABLED_BY_TEMPORARY_LOCKOUT, admin events for user/realm/key changes; retention 90 days set in the export. Account linking: an existing user linked by the admin API to a second realm keeps the same `sub`; a brokered login carries NO MFA claim (`amr []`, `acr pwd`), so the verifier rejects it while MFA is required: institutional SSO later needs a post-login TOTP step or the institution's MFA mapped to `otp` | `sub` stable; the container verifier accepts; lockout after 5 attempts works (user state LOCKED, admin unlock 200); event store has password/OTP check events. Key rotation not tested (no manual rotation API used). Real password-only token cannot be rejected (see 2) |

Assurance policy per mode: with `SAPPHIRE_HUMAN_REQUIRE_MFA=true` the realm
requires TOTP (flow above) and the API demands `amr` containing `otp`. With
`false` the API ignores `amr`/`acr` (a token without them is accepted); the realm
may then allow password-only login, but it must still issue an access token with
`typ: Bearer`, `aud`, `nbf`, `iat` and `exp` within the lifetime limit. The API
now also refuses any token whose `typ` is not `Bearer` (ID `ID`, refresh
`Refresh`) in both modes; Keycloak access tokens carry `typ: Bearer`. Zitadel
access tokens carry no `typ` claim, so choosing Zitadel would need a change to
that check (a constant today, no config knob).

Settings the M3 realm export must contain (all proven above): browser flow
"cookie OR (level 1: password) + (level 2: OTP)" via
`conditional-level-of-authentication`; `acr.loa.map {pwd:1, mfa:2}` and client
`default.acr.values mfa`; authenticator references `pwd` on the password form
and `otp` on the OTP form with `oidc-amr-mapper` on the access token;
audience mapper `sapphire-flow-api` (access token only); static `nbf`
mapper (see criterion 1); public client, PKCE S256, no direct-access grants,
exact redirect and web origin; `accessTokenLifespan 300`, SSO idle 1800 /
max 43200; `revokeRefreshToken true`; brute force 5 failures, 900 s;
password policy `length(12) and notUsername`, PBKDF2-SHA512 210000 iterations
(Keycloak's own default; a bundled breach blacklist needs a file on the server and
was not set); events and admin events on, 90 days; `hostname`
set to the HTTPS issuer with `proxy-headers xforwarded`.

Findings for later milestones: (1) TOTP codes are replay-protected, so
two logins in the same 30 s step fail (the M3 test must wait). (2) The login
cookies are `Secure`, `HttpOnly`, but `SameSite=None`. (3) Token-endpoint
preflight answered `Access-Control-Allow-Origin` for an unregistered origin
(Keycloak validates the web origin on the real request); not an API CORS issue.
(4) Add `encode gzip zstd` to the Caddy route for the IdP, and keep the
admin console unrouted (not exercised here). (5) A test-only second client
with `default.acr.values pwd` produced the real password-only token; it must not
exist in the committed realm.

Not verified: staging and Nepal cloud host memory; third-party-cookie-blocked
browser behaviour; Zitadel upgrade, rollback and key rotation; a committed
integration test (the harness needs a running IdP and has no repository
convention; M3 should add the realm-import-based test); full Nepali strings.

### M2. Compose service and Caddy route (HIGH RISK: container/compose, network exposure)

First replace the stale in-API session text in `security.md:239-251` (HS256
passwords) so the two documents do not contradict during review (moved up from
M4). Add the pinned IdP service, `keycloak` database and role created by an idempotent provisioning step (`docker/init-db.sh` runs only at first database initialisation and today creates only `prefect`), Docker secrets, healthcheck, resource limits, logging,
and a Caddy route on its own HTTPS host name that is an allowlist answering 404 to everything else.
Acceptance additionally requires R1-R4 (Security requirements). Acceptance depends on the M3 realm import and a real browser login (see Codex review additions); order M3's realm export and lint before M2 acceptance. Read `docs/standards/cicd.md` and `security.md` before.
Exit check: `docker compose config` passes the existing compose lint/trivy
gates; from outside the host the admin console returns 404/403 and the realm
discovery document returns 200 over HTTPS; API starts with `SAPPHIRE_HUMAN_OIDC_*` set to
this realm. Tests: compose structural tests following existing compose test
patterns; a CI check that the admin path is not routed.

### M3. Realm-as-code and operator runbook (HIGH RISK: security configuration)

Commit a realm export (no secrets): client, redirect URIs, token lifetimes,
mappers, MFA flow, password policy, brute-force settings, session limits. Add
a runbook: create user, force TOTP (when `SAPPHIRE_HUMAN_REQUIRE_MFA` is true), `hydrologists create/grant`, disable (CLI
`disable` first, verify 401 with an unexpired bearer, then IdP disable), reset MFA, rotate keys, restore (R4 order, with the offboarding list).
Exit check: a fresh stack
imports the realm and an administrator following only the runbook onboards a
test hydrologist end to end; the backup/restore rehearsal restores IdP DB and
`users` together and the test user can still sign in. Tests: realm-export lint
(required settings present: MFA required action when `SAPPHIRE_HUMAN_REQUIRE_MFA` is true, PKCE, lifetime, no wildcard
redirect URI, only the dashboard client, no direct-access grants; R6 drift check).

### M4. Dashboard sign-in contract (HIGH RISK: authentication, CORS)

Hand the dashboard repository the contract: issuer, client id, PKCE, redirect
URI, audience, token-in-memory rule, renewal method. Exit check: the dashboard
(or a minimal test page on the exact origin) signs in (with TOTP when required) and calls one
named-human-protected route cross-origin from the exact origin; a request from
another origin gets no CORS headers. Tests: existing CORS tests extended for the
chosen origin; negative test for a different origin; token expired/unlinked user
returns 401.

### M5. Activation on staging (HIGH RISK: deployment)

Owner-triggered, on the staging host only, after the security review clears.
Create the real leads, verify end to end, record who tested. Not production
(owner: MVP, no production deployment anywhere).

## Dependencies

Stage 1 of the level-correction plan (developer CLI only) does not need this
plan. The Stage 2 steps where hydrologists write from the browser (level plan
M2/M4a) depend on M1 to M4 here, and M4a also needs a rewrite of the
`users.role` CHECK and `HumanPermission` (that is the level plan's work).

## Out of scope

Institutional SSO (later, configured inside the IdP as a broker; no SAPPHIRE change); self-service registration; email password reset;
a user-management UI (the IdP console and CLI suffice for a few leads);
per-user SAPPHIRE login-event rows; WebAuthn; service tokens (unchanged);
read isolation changes; production deployment.

## Open questions for the owner

1. **Which sign-in server?** We recommend running a well-known open-source one
   (Keycloak) next to the API rather than writing password and one-time-code
   handling ourselves. Cost: one more container to run, back up and patch. DECIDED (owner, 2026-12-09): Keycloak first, Zitadel an equal candidate.
2. **Who creates accounts and resets lost phones or passwords?** Recommend one
   named SAPPHIRE administrator plus a second person for approving MFA resets.
3. **How long a working session?** Recommend a sign-in lasts at most 12 hours and
   ends after 30 minutes idle; access is cut within about 10 minutes of removal.
4. **Lockout settings.** Recommend 5 wrong attempts, then a 15-minute wait.
5. **Is email available** for later password resets? MVP: administrator resets.
6. **Sign-in page address:** its own name (needs a DNS entry; recommended) or a sub-path. One tenant per deployment is assumed.
7. **Second factor on an internal network?** DECIDED (owner, 2026-12-09): off for the MVP via the explicit setting; required if exposure changes. Original recommendation: off for the internal
   MVP via an explicit setting, automatically required if exposure changes.
8. **Zitadel from the start?** The spike runs both; the lighter one wins only if
   it passes the same checks.
9. **Owner questions open after the 2026-12-14 review (not decisions).** (a) Is the
   cloud server reachable only over Tailscale, or does it also have a public address?
   If public, the "Required if exposure changes" list applies. (b) Who installs the
   local certificate authority on staff computers at CHWRR (or do they use
   Tailscale)? (c) Who are the two named administrators of sign-in accounts, and who
   deletes the temporary first admin? (d) How long must "who changed an account" be
   kept beyond the 90-day default? (e) Does the owner accept that, with the second
   factor off, a guessed or stolen password is enough to apply corrections within
   that person's stations (mitigation chosen: internal network only)?
