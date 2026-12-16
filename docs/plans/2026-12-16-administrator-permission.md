---
status: DRAFT
created: 2026-12-16
related: docs/plans/2026-12-09-local-human-sign-in.md, docs/plans/2026-12-10-level-correction-stage2.md, docs/runbooks/sign-in-operations.md, docs/standards/security.md, docs/standards/cicd.md
scope: An Administrator permission for people who are not the owner (in-app revoke and undo, host runbook for backup recovery). Needed before sign-in M5 activation on the Nepal cloud host (Infomaniak). Plan only; nothing here is implemented.
---

# Administrator permission (undo, revoke, recover)

## Why
Owner decision 2026-12-16: people other than the owner will change data (hydrologists correct levels, leads publish and grant). So an Administrator permission is needed NOW, not after the MVP. It must be able to (a) take permissions away, (b) undo changes where that is possible, (c) help recover from backups. 2FA stays off for the sign-in MVP; the forecast dashboard on Cloudflare uses a key plus one-time password (its own earlier MFA attempt failed).

## What exists today (code facts, checked 2026-12-16)
- Capabilities are per-station grants only: `HumanPermission` = review, correct, publish (`types/human_auth.py`). Hydrologist = review + correct; Lead = plus publish. "Manage" and "Administrator" are in the sign-in plan text only; no code.
- Grants, users and identity links are changed ONLY by the host-operator CLI (`cli/hydrologists.py`: create, link-identity, disable, grant, revoke). It needs database access on the host and a mandatory `--operator` handle. No API route changes grants.
- Audit trail is already present: every CLI change writes an `audit_log` row (USER_CREATED, USER_DEACTIVATED, HUMAN_IDENTITY_LINKED, HUMAN_GRANT_CHANGED with action, station, permission and the operator handle). The log is append-only (guard 0046). Corrections write LEVEL_CORRECTION_ADDED / _ENDED with the verified person. Publication decisions are stored with the verified person and audited.
- Revoking `review` already removes `publish` and `correct` on that station; disabling a user takes effect on the next request (runbook section 3).
- Sign-in accounts (passwords, disabling a login) live in Keycloak and are managed by the two named IdP administrators (R6), not by SAPPHIRE.

## 1. What "Administrator" is in code
A tenant-level capability, separate from station grants. It gives NO station powers by itself (no review grant, so it cannot read forecasts or reviews through the station routes). Stored either as a value of the existing `users.role` (code checks the capability, not the role name) or as a small marker table; the implementer picks the smaller.

It gates, and only gates:
1. **List** the tenant's users and grants, **open corrections** and **publications** (read routes of its own: the Administrator holds no review grant, so the normal station routes would answer 404).
2. **Revoke** a station grant (any permission, existing review cascade) and **disable** a user.
3. **End** anyone's open level correction: the existing end route's check (`_correcting_station`) is widened so a tenant Administrator may also end, through the same writer pool, the same store `end()` and the same guards. The correction-writer login is not widened.
4. **Withdraw** a published forecast on any station of the tenant, without the station publish grant.
Each needs a reason and writes an audit row with the verified Administrator as actor.

**Design (a): plain transactional code in the API.** Reuse `change_hydrologist_grant` and `disable_hydrologist` (`cli/hydrologists.py`) with an Administrator-principal check, a mandatory reason, the audit entry carrying the verified person, and the last-administrator check done under `SELECT ... FOR UPDATE`. Stated honestly: **the database is not the boundary here.** `sapphire_api` already holds INSERT/UPDATE on `users`, INSERT on `user_external_identities`, INSERT/DELETE on `human_station_grants` and INSERT on `audit_log` (`docker/bootstrap-roles.sql` ~663-666), and the correction guard triggers fire only for the operator and writer sessions. A SECURITY DEFINER function would not add a boundary for grants, so none is built. Consequence: "Administrator can only revoke, never grant" and "Administrator is granted only on the host" are enforced by code (no in-app route calls grant; `grant-admin` exists only in the CLI), not by database privileges. If a definer function is ever added after all, it needs a fixed `search_path`, REVOKE from PUBLIC with EXECUTE to `sapphire_api` only, and a line in the `--no-acl` restore note.

Guards: no action on yourself; an Administrator cannot disable or revoke another holder of the marker in the app (host command only); no cross-tenant action; the last active Administrator cannot be removed.

Not in the app: granting any permission, creating users, linking identities, giving or removing Administrator. These stay with the host CLI (break-glass). In-app disable cuts SAPPHIRE access only; the person's sign-in at the identity provider is still active until an IdP administrator disables it (runbook section 3 step 3).

## 2. What "undo" means per kind of change
| Change | Undo today | What this plan adds | Not undoable |
|---|---|---|---|
| Level correction (add-and-end records) | Yes: ending a record sets its end time and reason; the series computes without it from then on. Add and change are already audited. No record is ever deleted. | Administrator may end anyone's open correction. Ending is enough for the live effect. | Data already read or published while it was active stays as published (the forecast issued with it is not recomputed). A correction cannot be ended in the past (existing rule); recompute of history is a separate, later step (alignment plan) and not part of undo here. |
| Published review (forecast publication) | Withdraw exists (reason code, attributed); a withdrawn forecast cannot be republished. | Administrator may withdraw without the station publish grant (item 4); this changes the protected publication-grant lock path. | Republishing; consumers who already fetched the value. |
| Grant changes | Yes: grant and revoke are inverse. | Administrator can revoke in-app (item 2). | Nothing else needed. Re-granting stays CLI. |
| User disable | Yes via CLI (new user row linked again; there is no "enable" today, so an accidental disable means create and link again). | None. Do not add enable in the MVP. | A disabled user's earlier work stays attributed to them. |
| Imports (manual stage, discharge, rating, DHM deliveries) | Imports are host-operator actions with a dry run by default; some support supersede. | Nothing in-app. Undo of an import is a host operator step: re-import with supersede where the importer supports it, otherwise restore (section 3). | In-app undo of imports: not offered. |
| Observation and forecast data written by the pipeline | Not an in-app concept. | None. | Recovery only by backup (section 3). |

Wording for the Administrator screen: revoke, disable and end are the safe direction (they only reduce access or stop an effect). Withdraw is also the safe direction but is NOT reversible: a withdrawn forecast cannot be republished. Anything else is a host operator job.

## 3. Backup recovery
**What an in-app permission may do: nothing destructive.** No restore, no delete, no truncate, no role changes, no download of a dump from the web. The Administrator may only (a) see that the nightly dump is fresh (the watchdog freshness already exists; show it read-only if cheap, otherwise leave it) and (b) request recovery from the host operator. Reason: a restore replaces the whole database, including other people's work and the `--no-acl` function-grant trap; it needs the host, the two database dumps and a fresh volume.

**What stays a host operator runbook** (`docs/runbooks/sign-in-operations.md` section 6 and `docs/standards/cicd.md` restore steps): restore both databases, run `init`, the `--no-acl` note (dumps at schema 0110-0112 need the REVOKE before `init`, else 0113 refuses), keep sign-in off until the offboarding replay is done.

**Smallest addition (revised): export the audit rows, replay from the export.** In-app revokes, disables and ended corrections cannot be written to a host-side list by hand, so a list file would miss them. Instead the nightly dump job also exports the audit rows of HUMAN_GRANT_CHANGED, USER_DEACTIVATED, LEVEL_CORRECTION_ENDED and publication withdrawals to the same off-host location as the dumps. Runbook section 6 gains a replay step from that export, in this order and before sign-in reopens: (1) disables, (2) revokes, (3) re-end the corrections that were ended after the dump, (4) re-withdraw forecasts withdrawn after the dump. The existing offboarding list stays for host-side disables. The export must have run, and been restore-tested once, before activation. **Alternative (owner option):** accept the gap, and the Administrator tells the host operator what changed since the last dump after any restore; simpler, but depends on memory in an emergency.

## 4. Separation of duties
- Can an Administrator also be a Hydrologist? Technically yes (separate tables). **Recommendation: no by default.** A named Administrator holds no correct or publish grant, so the person who can take rights away is not the person editing data. Exception: with only a few staff, the owner may allow one dual role knowingly; it is audited either way. The two named IdP administrators (R6) and the two SAPPHIRE Administrators may be the same two people.
- Who can grant Administrator: only the host CLI (`cli grant-admin`, new, `--operator` handle, audited) run by the owner or a named host operator. First Administrator: created once with the host CLI by the owner. Second named Administrator: the first one cannot grant (grant is CLI-only), so the owner adds the second by CLI. Two named Administrators before real use, matching the R6 two named IdP admins; the IdP bootstrap admin is deleted in the same pass (runbook section 1, checklist step 7).
- Removing an Administrator: host CLI only; an Administrator cannot disable or revoke another Administrator in the app, and cannot act on themselves.
- R6 stays as written: it covers the IdP side (sign-in accounts, realm). This plan covers the SAPPHIRE side. They do not share a secret or a role.

## 5. Milestones
- **A1 (code, protected):** the Administrator marker (migration if a table is used; none if `users.role` is reused), `HumanPrincipal` Administrator check, `cli grant-admin` / `revoke-admin` (audited, host only), the withdraw override, and the last-admin check under `FOR UPDATE`. Protected parts: the withdraw override changes the `lock_publication_grants` path used by `forecast_publication_store._authorize` (or adds a second path), and any marker migration or privilege change.
- **A2 (code):** routes: list users/grants, list open corrections, list publications, revoke, disable, end correction (widened `_correcting_station`, same writer pool; the audit attribution to the verified Administrator lives here), withdraw. Reasons mandatory, 404-for-no-permission like the other human routes. Tests: no self-action, no action on another Administrator, no cross-tenant, non-admin refused, cascade, audit actor, writer login unchanged. Extend `docs/spec/api-v1-review.md`, `docs/standards/security.md`, `touchpoint-maps.md`.
- **A3 (docs and export):** nightly audit export and runbook section 6 replay; sign-in runbook section 2 and section 8 step 10 and the "Unknown" item (~lines 235-239 currently say the Administrator is the IdP admin tool: correct it to the tenant capability, with the IdP admins separate); sign-in plan text: "Manage" dropped as a bundle (Lead = Hydrologist + publish).
- **A4 (rehearsal):** on a throwaway stack: revoke, disable, end, withdraw, then a restore with the export replay. Record in section 7 style.
Each milestone is its own PR; owner approves and merges.

**Protected-change flags.** A1's withdraw override (publication-grant lock path) and any marker migration or privilege change need independent Claude and Codex patch reviews and owner approval. The repository default is one independent reviewer; the second reviewer is the owner's decision (question 5). No definer function, guard, or LOGIN role is added by this design. A2 is an ordinary reviewed PR with a security-focused reviewer.

**Must be true before M5 activation (sign-in checklist, section 8):**
1. A1 and A2 merged; the Administrator smoke test (revoke, disable, end a correction, withdraw, on test data) passed in the rehearsal, and the Administrator can find what to end or withdraw through its own list routes.
2. Two named SAPPHIRE Administrators exist, neither holding correct or publish grants (or the owner recorded the exception).
3. The nightly audit export runs, lands off the host, and a restore with the replay was tested once (or the owner chose the "accept the gap" option).
4. The dump-copy rehearsal (checklist step 3) has run once on real data, including the `--no-acl` REVOKE.
5. Runbook section 8 step 10 and the "Unknown" item are corrected (A3).
6. The correction writer (R5) is enabled last. If A1/A2 are not ready, activation can still go ahead with the writer OFF, because the host CLI already revokes and disables.

## Decisions for the owner
1. **In-app revoke, disable, end and withdraw now, or host commands only for the first deployment?** Recommended: in-app (this plan), so a named non-owner can cut access without host access. Fallback: host commands only and just the marker.
2. **May an Administrator also be a Hydrologist?** Recommended: no, except one recorded exception.
3. **Who are the two named Administrators, and the same two as the sign-in (IdP) administrators?** Recommended: the same two; neither edits data.
4. **Granting Administrator and creating users host-command only?** Recommended: yes for the MVP. (Enforced by code, not by the database.)
5. **Second independent reviewer (Codex) for A1's withdraw-path change?** Recommended: yes, since it touches the publication grant lock; otherwise one reviewer per repository default.
6. **After a restore, replay from a nightly audit export, or accept the gap and have the Administrator report changes by hand?** Recommended: the export (small job, removes dependence on memory).
