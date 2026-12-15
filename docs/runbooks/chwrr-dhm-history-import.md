# CHWRR historical discharge import

This procedure loads the six restricted DHM daily-discharge records into the
`chwrr` tenant of the staging database. It does not publish data, set forecast
targets, or promote stations. Keep the delivered `DFL_*.txt` and `RT_*.txt`
files outside the checkout. Never put individual discharge or rating-point
values in logs, tickets, or commits.

The station observations API withholds this delivery from consumer tokens.
The owner authorized private dashboard review on 2026-10-31: reviewer tokens
can read individual values only at stations in their existing tenant-bound scope.
Internal admin access is unchanged. This does not authorize public release or
issuing an admin token to a dashboard.

Run this only after the Plan 268 migration and Plan 510's guard migration (`0067`)
are deployed. The `chwrr` tenant must already exist: the host's overlay declares
`[tenants.chwrr]` with `name = "CHWRR Nepal"` (the Mac-mini's
`config/overlays/mac-mini.toml`) and `init` creates it at deploy time (Plan 513).
No command here creates tenants; if the tenant already exists under another name,
`init` fails and an owner fixes the row with SQL.

Run the commands as the database-limited `sapphire_operator`, not with the owner
credential. It is created without login; an owner activates it once by creating
`./secrets/sapphire_operator_db_password` and deploying with
`docker-compose.operator.yml` (`docs/standards/cicd.md` § Operator role for
delivery replacement, which also has rotation and the emergency revoke). A deploy
without that overlay puts the role back to no login, so a forgotten overlay looks
like a revoke. The database itself limits the role: it can only write rows tagged
with this delivery at stations of the `chwrr` tenant (the rule is tenant-based by design: the credential could also create further `chwrr` stations and write delivery-tagged rows there, but nothing outside that tenant and delivery), and each successful command
appends one audit row (counts only, no values). Set the delivery directory once
per shell, then every command below is:

```sh
export SAPPHIRE_DHM_DELIVERY_DIR=/absolute/path/to/restricted-delivery   # outside the checkout
OP="docker compose -f docker-compose.yml -f docker-compose.macmini.yml -f docker-compose.operator.yml run --rm operator"
```

`--dry-run` parses and writes inside a transaction that rolls back (audit row
included); it does not verify a later commit will succeed against concurrently
changed data.

1. Register the approved station metadata:

   ```sh
   $OP stations --tenant chwrr --dry-run
   $OP stations --tenant chwrr
   ```

   The six rows remain `onboarding`, with no forecast target. Rerunning this
   step reuses matching rows and refuses conflicting tenant ownership or
   changed metadata.

2. Check the restricted delivery outside the checkout, then import it (the
   service mounts the directory read-only at `/data/dhm-delivery`):

   ```sh
   uv run python scripts/dhm_delivery/remeasure.py --input-dir "$SAPPHIRE_DHM_DELIVERY_DIR" --check
   $OP replace --tenant chwrr --input-dir /data/dhm-delivery --dry-run
   $OP replace --tenant chwrr --input-dir /data/dhm-delivery
   ```

   The aggregate check compares counts and gap totals with the reviewed
   delivery. The import replaces only this delivery's tagged rows and curves
   in one transaction. A dependent forecast or archive reference blocks the
   replacement and leaves the previous delivery intact. Resolve that
   reference before retrying. Ended level corrections block a delivery
   replacement too: once any correction (open or ended) is paired to one of
   the delivery's rating tables, that delivery cannot be replaced (the pairing
   is immutable, so ending the record does not release the table). Deliver a
   new table version instead of replacing, or ask the owner for a reviewed
   migration that removes the correction rows. If DHM later clarifies the local-day boundary,
   run the replacement under the revised boundary and repeat QC.

3. Run QC after every successful import or replacement:

   ```sh
   $OP qc --tenant chwrr --dry-run
   $OP qc --tenant chwrr
   ```

   The command checks only rows tagged `dhm-barkhk-2026-09-08`. It refuses
   absent or changed DHM rule/ceiling configuration and reports status counts.
   `gross_outlier` is deliberately skipped; one-day segments with no runnable
   cadence remain `QC_UNCHECKED`. Keep those counts in the operator record.

`replace` and `qc` serialise on the tenant with an advisory lock, so the two never
run at the same time whichever role runs them.

The DHM date interpretation is the start of each Nepal local calendar day
under `Asia/Kathmandu`, including the historical 1986 offset transition. It
is a working assumption pending CHWRR confirmation. The old rating tables all
expire before current operations, so this import does not enable a live
level-to-discharge conversion.


### Isolation from BAFU unit maintenance

The DHM delivery operator has no BAFU unit scope, hold-release or raw-evidence
privileges. The BAFU deferred write guard returns before private unit reads for
DHM, manual-import and non-discharge changes. Do not grant unit maintenance rights
to resolve an operator import error. BAFU unit approvals use the separate dormant
NOLOGIN maintenance principal described in the
[database contract](../spec/database-schema.md#approved-scope-database-guards-d1-build-dormant-until-explicit-approval).
No BAFU scope, hold or registry is activated by the DHM procedure.

After the D1 reader/QC migrations, the operator also needs SELECT on the safe
current disposition view and EXECUTE on `observation_qc_lock(uuid, text)`.
Bootstrap supplies these only while the existing operator guard check passes;
the diagnostic minimal-grant matrix tests both. Neither
grant exposes private unit journals. Observation mutations join the shared
station/parameter transaction lock; a deadlock or five-second lock timeout aborts
the command. Retry only after a fresh read and the normal operator checks.
