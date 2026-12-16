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
A tenant-level capability, separate from station grants: a new one-row-per-person table (or a `human_admin` marker; the implementer picks the smaller) that says "this active person administers this tenant". It gives NO station powers by itself.

It gates, and only gates:
1. **List** grants and users of the tenant (read route; also shows last audit rows per person).
2. **Revoke** a station grant (any of review, correct, publish), with the existing review cascade.
3. **Disable** a user (also refuses their next request).
4. **End** any person's still-open level correction (see 2) and **withdraw** a published forecast on any station of the tenant (the existing withdraw route today needs publish on that station; the Administrator gets an override so an absent Lead cannot block it).
5. A reason text is mandatory on each; each writes an audit row with the verified Administrator id (not the host handle).

Deliberately NOT gated: granting any permission, creating users, linking identities, granting Administrator. Those stay with the host CLI (owner or a named host operator). Reason: revoke/disable are the safe direction (they only reduce access); granting is the dangerous direction and should keep the two-key path.

Guards in the same function: an Administrator cannot revoke or disable themselves, cannot act on another tenant, and the last active Administrator cannot be removed through the app. The in-app write path is one narrow database function (see Protected changes); the API does not get a broad write role on the grant tables.

The host CLI stays as the break-glass path and remains the only way to grant and to give or remove Administrator.

## 2. What "undo" means per kind of change
| Change | Undo today | What this plan adds | Not undoable |
|---|---|---|---|
| Level correction (add-and-end records) | Yes: ending a record sets its end time and reason; the series computes without it from then on. Add and change are already audited. No record is ever deleted. | Administrator may end anyone's open correction. Ending is enough for the live effect. | Data already read or published while it was active stays as published (the forecast issued with it is not recomputed). A correction cannot be ended in the past (existing rule); recompute of history is a separate, later step (alignment plan) and not part of undo here. |
| Published review (forecast publication) | Yes: withdraw exists (reason code, attributed, a withdrawn forecast cannot be republished). | Administrator override of the station-publish requirement (item 4). | Consumers who already fetched the published value; the withdrawal is the record, not a recall. |
| Grant changes | Yes: grant and revoke are inverse. | Administrator can revoke in-app (item 2). | Nothing else needed. Re-granting stays CLI. |
| User disable | Yes via CLI (new user row linked again; there is no "enable" today, so an accidental disable means create and link again). | None. Do not add enable in the MVP. | A disabled user's earlier work stays attributed to them. |
| Imports (manual stage, discharge, rating, DHM deliveries) | Imports are host-operator actions with a dry run by default; some support supersede. | Nothing in-app. Undo of an import is a host operator step: re-import with supersede where the importer supports it, otherwise restore (section 3). | In-app undo of imports: not offered. |
| Observation and forecast data written by the pipeline | Not an in-app concept. | None. | Recovery only by backup (section 3). |

Rule of thumb for the Administrator screen text: "end, withdraw, revoke, disable" are reversible in effect or safe in direction; anything else is a host operator job.

## 3. Backup recovery
**What an in-app permission may do: nothing destructive.** No restore, no delete, no truncate, no role changes, no download of a dump from the web. The Administrator may only (a) see that the nightly dump is fresh (the watchdog freshness already exists; show it read-only if cheap, otherwise leave it) and (b) request recovery from the host operator. Reason: a restore replaces the whole database, including other people's work and the `--no-acl` function-grant trap; it needs the host, the two database dumps and a fresh volume.

**What stays a host operator runbook** (`docs/runbooks/sign-in-operations.md` section 6 and `docs/standards/cicd.md` restore steps): restore both databases, run `init`, the `--no-acl` note (dumps at schema 0110-0112 need the REVOKE before `init`, else 0113 refuses), keep sign-in off until the offboarding replay is done.

**Smallest runbook addition (one item, no code):** today the offboarding list only records disabled people, so a restore silently brings back every grant that was revoked after the dump. Extend the list format by one line type (`REVOKE | <local uuid> | <station uuid> | <permission> | <operator or admin handle>`) written at the time of each in-app or CLI revoke, and add one step to section 6 (replay revokes with `cli revoke` after the disable replay, before sign-in is reopened). Also record in section 6 that corrections ended after the dump are restored as open: the restore step lists them from the audit export kept with the list. (Where the audit export is not kept, the Administrator re-ends them by hand; say so.) The audit rows themselves are in the database and are also lost back to the dump time, so the list must live off the database host (already the rule).

## 4. Separation of duties
- Can an Administrator also be a Hydrologist? Technically yes (separate tables). **Recommendation: no by default.** A named Administrator holds no correct or publish grant, so the person who can take rights away is not the person editing data. Exception: with only a few staff, the owner may allow one dual role knowingly; it is audited either way. The two named IdP administrators (R6) and the two SAPPHIRE Administrators may be the same two people.
- Who can grant Administrator: only the host CLI (`cli grant-admin`, new, `--operator` handle, audited) run by the owner or a named host operator. First Administrator: created once with the host CLI by the owner. Second named Administrator: the first one cannot grant (grant is CLI-only), so the owner adds the second by CLI. Two named Administrators before real use, matching the R6 two named IdP admins; the IdP bootstrap admin is deleted in the same pass (runbook section 1, checklist step 7).
- Removing an Administrator: host CLI only; the app refuses it for the last one.
- R6 stays as written: it covers the IdP side (sign-in accounts, realm). This plan covers the SAPPHIRE side. They do not share a secret or a role.

## 5. Milestones
- **A1 (code, protected):** migration for the Administrator marker and one SECURITY DEFINER function that does revoke / disable / end-correction attribution with the actor check, tenant check, last-admin check and audit row in one transaction; `HumanPrincipal.is_administrator`; `cli grant-admin` / `revoke-admin`. Tests: admin cannot self-revoke or act across tenants; non-admin refused; cascade; audit row has actor; grant tables unwritable by `sapphire_api` directly.
- **A2 (code):** routes for list, revoke, disable, end correction, withdraw override, with reasons, rate limit and 404-for-no-permission like the other human routes. Extend `docs/spec/api-v1-review.md`, `docs/standards/security.md`, `touchpoint-maps.md`.
- **A3 (docs):** runbook additions (section 6 revoke replay; section 2 and section 8 step 10 define the Administrator bundle; offboarding list gains the REVOKE line). Update the sign-in plan text: "Manage" is dropped as a separate bundle (Lead = Hydrologist + publish; Administrator is the tenant-level capability above).
- **A4 (rehearsal):** on the throwaway stack: revoke, disable, end, withdraw, a restore with the replay. Record in section 7 style.
Each milestone is its own PR; owner approves and merges.

**Protected-change flags.** A1 touches a SECURITY DEFINER function, a guard path on grant tables, and possibly a database privilege (EXECUTE for `sapphire_api`): it needs independent Claude AND Codex patch reviews and owner approval. If A1 adds or changes a LOGIN role it is protected the same way (the recommendation avoids this by reusing `sapphire_api` plus the one function). A2 is an ordinary reviewed PR (auth routes: one independent reviewer with security expertise).

**Must be true before M5 activation (sign-in checklist, section 8):**
1. A1 and A2 merged and the Administrator smoke test (revoke and end on a test user) passed in the rehearsal.
2. Two named SAPPHIRE Administrators exist, neither holding correct or publish grants (or the owner recorded the exception).
3. The offboarding list includes the REVOKE line type and the section 6 replay step is merged; the list is stored off the host.
4. The dump-copy rehearsal (checklist step 3) has run once on real data, including the `--no-acl` REVOKE.
5. Correction writer (R5) is enabled only after items 1-4 (step 9 stays last).
If A1/A2 are not ready, activation can still go ahead with the writer OFF (read-only), because the CLI revoke path already exists; correction writes are what needs the Administrator.

## Decisions for the owner
1. **In-app revoke now, or host-command only for the first deployment?** Recommended: in-app revoke, disable, end and withdraw (this plan). It is the only way a named non-owner can take access away quickly without host access. Fallback if you want the smallest change: a named host operator uses the existing commands (no code), and the Administrator permission is only added in A1 as a marker.
2. **May an Administrator also be a Hydrologist?** Recommended: no, except one knowingly allowed exception recorded in the audit log.
3. **Who are the two named Administrators, and are they the same two people as the sign-in (IdP) administrators?** Recommended: the same two; neither edits data.
4. **Granting Administrator and creating users stay host-command only (owner or named operator), not in the app.** Recommended: yes for the MVP.
