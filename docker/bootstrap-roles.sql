-- Plan 147 Slice D — idempotent least-privilege DB role bootstrap.
--
-- Run as the DB OWNER (the Postgres bootstrap superuser, `${DB_USER:-sapphire}`)
-- from the `init` service, AFTER `alembic upgrade head` so grants cover every
-- migrated table, on EVERY deploy (fresh volume AND in-place upgrade both
-- converge here — docs/standards/cicd.md § DB role bootstrap).
--
-- Idempotent by construction:
--   * role creation is CREATE-IF-NOT-EXISTS, else ALTER ROLE ... PASSWORD
--     (so a password-secret rotation + re-run picks up the new password);
--   * every GRANT/REVOKE is a no-op when already in the target state.
--
-- Scope (conventions.md § Service users): `sapphire_api` and `sapphire_worker`
-- only. `sapphire_prefect` is UNCHANGED by this slice — the prefect-server
-- container keeps using the owner credential against the separate `prefect`
-- database (docker/init-db.sh), which is a documented residual, not an
-- omission (Plan 147 §Slice D).
--
-- ── Plan 510: the operator's SAFE STATE comes FIRST ────────────────────────
-- Before any preflight or block below that can abort under ON_ERROR_STOP, the
-- operator role (if it exists) loses login, memberships and every table,
-- sequence, schema and database privilege, and its open sessions are ended.
-- Otherwise an operator-controllable object (the role may create TEMP objects
-- and large objects) could abort `init` first and leave a surviving session
-- holding its DML.
--
-- ORDER MATTERS. (1) The role's backends are terminated FIRST: an operator
-- transaction can hold locks that block the restriction itself (its own
-- `ALTER ROLE ... PASSWORD` locks the same pg_authid tuple; `LOCK TABLE` and row
-- locks block the REVOKEs), and locks live only as long as their sessions.
-- (2) The restriction is plain AUTOCOMMITTED statements under a short
-- lock_timeout with ON_ERROR_STOP off (a timeout must not abort the script),
-- retried for three unrolled rounds (psql has no loop) until a `\gset` check
-- shows the role neutralised: no login, no explicit ACL entry on public's
-- relations or on schema public — exactly the scope the REVOKEs below cover. A
-- stale grant in another schema is not a reason to abort (it is not a lock
-- problem); `DROP OWNED` further down removes it before login returns.
-- Committed before the sweep below, a reconnecting session is refused.
-- (3) If the role still cannot be neutralised the safe state could not be
-- established, and aborting `init` with a clear error is then the right thing.
-- Every bootstrap ends operator sessions: deploys stop the workers first, and an
-- in-flight import rolls back atomically. This runs when this SQL runs, i.e.
-- after the wrapper's variable/secret checks and the preceding migrations.
SELECT EXISTS (
    SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_operator'
) AS operator_exists
\gset
\set operator_neutral t
\if :operator_exists
    \set operator_neutral f
    \set ON_ERROR_STOP off
    SET lock_timeout = '2s';
    -- round 1
    \if :operator_neutral
    \else
        SELECT count(pg_catalog.pg_terminate_backend(pid)) AS terminated
        FROM pg_catalog.pg_stat_activity
        WHERE usename = 'sapphire_operator' AND pid <> pg_catalog.pg_backend_pid()
        \gset
        SELECT format('REVOKE %I FROM sapphire_operator', granted.rolname)
        FROM pg_catalog.pg_auth_members am
        JOIN pg_catalog.pg_roles granted ON granted.oid = am.roleid
        JOIN pg_catalog.pg_roles member ON member.oid = am.member
        WHERE member.rolname = 'sapphire_operator'
        \gexec
        ALTER ROLE sapphire_operator NOLOGIN;
        REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON SCHEMA public FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON DATABASE sapphire FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON DATABASE prefect FROM sapphire_operator;
        SELECT NOT r.rolcanlogin
           AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_class c
                CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) a
                WHERE a.grantee = r.oid
                  AND c.relnamespace = 'public'::regnamespace)
           AND NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_namespace n
            CROSS JOIN LATERAL pg_catalog.aclexplode(n.nspacl) a
            WHERE n.nspname = 'public' AND a.grantee = r.oid) AS operator_neutral
        FROM pg_catalog.pg_roles r WHERE r.rolname = 'sapphire_operator'
        \gset
    \endif
    -- round 2
    \if :operator_neutral
    \else
        SELECT count(pg_catalog.pg_terminate_backend(pid)) AS terminated
        FROM pg_catalog.pg_stat_activity
        WHERE usename = 'sapphire_operator' AND pid <> pg_catalog.pg_backend_pid()
        \gset
        SELECT format('REVOKE %I FROM sapphire_operator', granted.rolname)
        FROM pg_catalog.pg_auth_members am
        JOIN pg_catalog.pg_roles granted ON granted.oid = am.roleid
        JOIN pg_catalog.pg_roles member ON member.oid = am.member
        WHERE member.rolname = 'sapphire_operator'
        \gexec
        ALTER ROLE sapphire_operator NOLOGIN;
        REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON SCHEMA public FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON DATABASE sapphire FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON DATABASE prefect FROM sapphire_operator;
        SELECT NOT r.rolcanlogin
           AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_class c
                CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) a
                WHERE a.grantee = r.oid
                  AND c.relnamespace = 'public'::regnamespace)
           AND NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_namespace n
            CROSS JOIN LATERAL pg_catalog.aclexplode(n.nspacl) a
            WHERE n.nspname = 'public' AND a.grantee = r.oid) AS operator_neutral
        FROM pg_catalog.pg_roles r WHERE r.rolname = 'sapphire_operator'
        \gset
    \endif
    -- round 3
    \if :operator_neutral
    \else
        SELECT count(pg_catalog.pg_terminate_backend(pid)) AS terminated
        FROM pg_catalog.pg_stat_activity
        WHERE usename = 'sapphire_operator' AND pid <> pg_catalog.pg_backend_pid()
        \gset
        SELECT format('REVOKE %I FROM sapphire_operator', granted.rolname)
        FROM pg_catalog.pg_auth_members am
        JOIN pg_catalog.pg_roles granted ON granted.oid = am.roleid
        JOIN pg_catalog.pg_roles member ON member.oid = am.member
        WHERE member.rolname = 'sapphire_operator'
        \gexec
        ALTER ROLE sapphire_operator NOLOGIN;
        REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON SCHEMA public FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON DATABASE sapphire FROM sapphire_operator;
        REVOKE ALL PRIVILEGES ON DATABASE prefect FROM sapphire_operator;
        SELECT NOT r.rolcanlogin
           AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_class c
                CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) a
                WHERE a.grantee = r.oid
                  AND c.relnamespace = 'public'::regnamespace)
           AND NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_namespace n
            CROSS JOIN LATERAL pg_catalog.aclexplode(n.nspacl) a
            WHERE n.nspname = 'public' AND a.grantee = r.oid) AS operator_neutral
        FROM pg_catalog.pg_roles r WHERE r.rolname = 'sapphire_operator'
        \gset
    \endif
    RESET lock_timeout;
    \set ON_ERROR_STOP on
    \if :operator_neutral
    \else
        DO $$
        BEGIN
            RAISE EXCEPTION 'sapphire_operator could not be neutralised after 3 '
                'rounds (its sessions were terminated; something else holds a '
                'conflicting lock) -- refusing to continue without the safe state';
        END $$;
    \endif
    -- Sweep: terminate, wait (pg_stat_activity is snapshotted once per
    -- transaction, so the snapshot is cleared inside the loop), terminate again,
    -- wait again. A survivor only raises a WARNING: its privileges are already
    -- revoked and committed, so it cannot write, and `init` must not abort here.
    DO $$
    DECLARE
        remaining integer;
        deadline timestamptz;
        started timestamptz := pg_catalog.clock_timestamp();
    BEGIN
        FOR round IN 1..2 LOOP
            PERFORM pg_catalog.pg_terminate_backend(pid)
            FROM pg_catalog.pg_stat_activity
            WHERE usename = 'sapphire_operator'
              AND pid <> pg_catalog.pg_backend_pid();
            deadline := pg_catalog.clock_timestamp() + interval '3 seconds';
            LOOP
                PERFORM pg_catalog.pg_stat_clear_snapshot();
                SELECT count(*) INTO remaining
                FROM pg_catalog.pg_stat_activity
                WHERE usename = 'sapphire_operator'
                  AND pid <> pg_catalog.pg_backend_pid();
                EXIT WHEN remaining = 0
                    OR pg_catalog.clock_timestamp() > deadline;
                PERFORM pg_catalog.pg_sleep(0.05);
            END LOOP;
        END LOOP;
        -- Test scaffolding kept in production SQL: the sweep-timing test parses
        -- this line. It prints a duration only, never a secret.
        RAISE NOTICE 'operator sweep took % ms',
            round(extract(epoch FROM pg_catalog.clock_timestamp() - started) * 1000);
        IF remaining > 0 THEN
            RAISE WARNING 'sapphire_operator: % session(s) survived termination; '
                'their privileges are revoked and committed', remaining;
        END IF;
        -- A persistent LARGE OBJECT is creatable by any login (lo_creat is
        -- PUBLIC) and would abort the preflights below. lo_* stays PUBLIC:
        -- revoking it would change other roles.
        PERFORM pg_catalog.lo_unlink(oid)
        FROM pg_catalog.pg_largeobject_metadata
        WHERE lomowner = 'sapphire_operator'::regrole;
    END $$;
\endif

-- ── sapphire_correction_writer: safe state (Stage 2 M2-write, sign-in plan R5) ──
-- The writer login is OFF by default. Every bootstrap first ends the role's open
-- sessions, then (bounded by a lock timeout) disables login and clears the
-- password, then sweeps for sessions opened in between; the convergence block
-- below turns login back on only when the writer overlay supplied a password.
-- Unlike the operator, the writer holds no privilege that could abort a
-- preflight, so no retry rounds are needed.
SELECT EXISTS (
    SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_correction_writer'
) AS writer_exists
\gset
\if :writer_exists
    SELECT count(pg_catalog.pg_terminate_backend(pid)) AS writer_terminated
    FROM pg_catalog.pg_stat_activity
    WHERE usename = 'sapphire_correction_writer'
      AND pid <> pg_catalog.pg_backend_pid();
    SET lock_timeout = '2s';
    ALTER ROLE sapphire_correction_writer NOLOGIN PASSWORD NULL;
    RESET lock_timeout;
    SELECT count(pg_catalog.pg_terminate_backend(pid)) AS writer_terminated
    FROM pg_catalog.pg_stat_activity
    WHERE usename = 'sapphire_correction_writer'
      AND pid <> pg_catalog.pg_backend_pid();
    -- A persistent large object (lo_creat is PUBLIC) would abort the ownership
    -- preflight below, as for the operator above.
    SELECT pg_catalog.lo_unlink(oid) FROM pg_catalog.pg_largeobject_metadata
    WHERE lomowner = 'sapphire_correction_writer'::regrole;
\endif

-- psql client-side variables `:'api_password'` / `:'worker_password'` are
-- substituted (and SQL-literal-quoted) by psql BEFORE the query is sent.
-- NOTE: this substitution does NOT happen inside a dollar-quoted ($$...$$)
-- string, so role create/alter is generated with `format(..., %L)` + `\gexec`
-- below instead of a `DO $$ ... $$` block (which silently passed the raw
-- `:'var'` token through to the server — caught by this slice's own
-- integration test before it ever reached a real deploy).
--
-- Postgres has no `CREATE ROLE IF NOT EXISTS`; each pair of SELECTs below
-- produces exactly one row (the ALTER branch when the role exists, the
-- CREATE branch when it does not), and `\gexec` executes whatever row(s)
-- the preceding query returned.
SELECT format('ALTER ROLE sapphire_api PASSWORD %L', :'api_password')
WHERE EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_api')
UNION ALL
SELECT format(
    'CREATE ROLE sapphire_api LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
    'NOINHERIT NOREPLICATION PASSWORD %L',
    :'api_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_api')
\gexec

SELECT format('ALTER ROLE sapphire_worker PASSWORD %L', :'worker_password')
WHERE EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_worker')
UNION ALL
SELECT format(
    'CREATE ROLE sapphire_worker LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
    'NOINHERIT NOREPLICATION PASSWORD %L',
    :'worker_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_worker')
\gexec

-- Plan 162 T1 — the backup identity. Deliberately INHERIT (unlike
-- sapphire_api/sapphire_worker above): its entire purpose is unconditional
-- broad SELECT via `pg_read_all_data`, and `pg_dump` never issues `SET ROLE`
-- — a NOINHERIT role here would hold the membership and still be denied at
-- dump time (D1). Kept OUT of the api/worker blanket-revoke block below;
-- converged in its OWN block further down this file.
SELECT format('ALTER ROLE sapphire_backup PASSWORD %L', :'backup_password')
WHERE EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_backup')
UNION ALL
SELECT format(
    'CREATE ROLE sapphire_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
    'INHERIT NOREPLICATION PASSWORD %L',
    :'backup_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_backup')
\gexec

-- ── CONVERGE PRE-EXISTING ROLES TO LEAST PRIVILEGE ─────────────────────────
-- The CREATE branch above sets NOSUPERUSER/... on a FRESH role, but a role
-- that ALREADY EXISTS (an in-place upgrade on an existing volume) took the
-- ALTER-PASSWORD branch and had ONLY its password reset. Without the block
-- below it would RETAIN any SUPERUSER/CREATEDB/CREATEROLE/REPLICATION/
-- BYPASSRLS attributes, role memberships, and stale table/schema/DB grants
-- (including UPDATE/DELETE on audit_log) left by an earlier, over-broad
-- deploy — so an in-place upgrade would NOT converge to least privilege,
-- contradicting Plan 147 Slice D's "a fresh volume AND an in-place existing-
-- volume upgrade converge to the same roles/grants" requirement. These
-- statements run UNCONDITIONALLY on the SAME path for fresh and pre-existing
-- roles, so both reach the identical least-privilege state; every one is
-- idempotent (a re-run on already-correct roles is a no-op).

-- (1) Normalize attributes: strip every attribute that grants escalation. A
--     fresh role is already in this state (no-op); a pre-existing SUPERUSER
--     role is demoted here.
ALTER ROLE sapphire_api NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
ALTER ROLE sapphire_worker NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;

-- (2) Revoke every role membership either app role currently holds — a stale
--     membership in a privileged group (e.g. an owner/admin role) would
--     otherwise keep re-conferring privileges the per-table matrix never
--     grants. One row per (granted_role, app_role) held; `\gexec` runs each
--     REVOKE (no rows -> no-op when the roles hold no memberships).
SELECT format('REVOKE %I FROM %I', granted.rolname, member.rolname)
FROM pg_catalog.pg_auth_members am
JOIN pg_catalog.pg_roles granted ON granted.oid = am.roleid
JOIN pg_catalog.pg_roles member ON member.oid = am.member
WHERE member.rolname IN ('sapphire_api', 'sapphire_worker')
\gexec

-- Plan 341 T2: host backup-health writer. Created without login so existing
-- staging deployments need no new credential. During activation the operator
-- enables LOGIN with a separate host-only password; bootstrap retains LOGIN
-- on subsequent deploys while re-converging the narrow grants below.
SELECT 'CREATE ROLE sapphire_publication_health NOLOGIN NOSUPERUSER NOCREATEDB '
       'NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS'
WHERE NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_publication_health'
)
\gexec
ALTER ROLE sapphire_publication_health NOSUPERUSER NOCREATEDB NOCREATEROLE
    NOINHERIT NOREPLICATION NOBYPASSRLS;
SELECT format('REVOKE %I FROM sapphire_publication_health', granted.rolname)
FROM pg_catalog.pg_auth_members am
JOIN pg_catalog.pg_roles granted ON granted.oid = am.roleid
JOIN pg_catalog.pg_roles member ON member.oid = am.member
WHERE member.rolname = 'sapphire_publication_health'
\gexec

-- (3) Revoke all prior object privileges before the GRANTs below re-apply the
--     intended least-privilege set, so a stale grant from an earlier over-
--     broad deploy (e.g. UPDATE/DELETE on audit_log) cannot linger past this
--     run. REVOKE of a privilege not held is a no-op, so this is safe on a
--     freshly created role too. The intended grants are re-applied by the
--     unchanged, Codex-approved per-table matrix that follows.
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM sapphire_api, sapphire_worker;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM sapphire_api, sapphire_worker;
REVOKE ALL PRIVILEGES ON SCHEMA public FROM sapphire_api, sapphire_worker;
REVOKE ALL PRIVILEGES ON DATABASE sapphire FROM sapphire_api, sapphire_worker;
REVOKE ALL PRIVILEGES ON DATABASE prefect FROM sapphire_api, sapphire_worker;

-- Daily claims use column writes so runtime cannot supply recovery evidence.
-- Table REVOKE above does not remove stale column ACLs; converge those too.
DO $$
DECLARE cols text;
BEGIN
    SELECT string_agg(quote_ident(attname), ', ') INTO cols FROM pg_attribute
    WHERE attrelid = 'public.daily_forecast_attempts'::regclass
      AND attnum > 0 AND NOT attisdropped;
    EXECUTE format('REVOKE SELECT (%s), INSERT (%s), UPDATE (%s), REFERENCES (%s) '
        'ON public.daily_forecast_attempts FROM PUBLIC, sapphire_api, sapphire_worker',
        cols, cols, cols, cols);
END $$;
REVOKE ALL ON public.daily_forecast_attempts FROM PUBLIC;

-- Restore --no-acl resets function PUBLIC EXECUTE. Revoke native entrypoints
-- before the unknown-definer preflight, including trigger-only guards.
DO $$
DECLARE f text; r text;
BEGIN
    FOREACH f IN ARRAY ARRAY['native_rating_curve_guard()',
        'native_rating_lineage_guard()', 'native_rating_lineage(uuid,boolean)'] LOOP
        FOREACH r IN ARRAY ARRAY['PUBLIC', 'sapphire_api', 'sapphire_worker',
            'sapphire_operator', 'sapphire_correction_writer', 'sapphire_publication_health'] LOOP
            IF r = 'PUBLIC' OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                EXECUTE format('REVOKE ALL ON FUNCTION public.%s FROM %s', f,
                    CASE WHEN r = 'PUBLIC' THEN r ELSE quote_ident(r) END);
            END IF;
        END LOOP;
    END LOOP;
END $$;

-- Optional bounded history entrypoints: reset restored ACLs before preflight.
DO $$
DECLARE f text; r text;
BEGIN
    FOREACH f IN ARRAY ARRAY['forecast_rating_input_history(uuid)',
        'station_rating_history(uuid,uuid,timestamptz,timestamptz,boolean)',
        'rating_history_json_nodes(text,integer)',
        'rating_history_sample_json_nodes(text,integer,text)'] LOOP
        IF to_regprocedure('public.' || f) IS NOT NULL THEN
            FOREACH r IN ARRAY ARRAY['PUBLIC','sapphire_api','sapphire_worker',
                'sapphire_operator', 'sapphire_correction_writer','sapphire_publication_health'] LOOP
                IF r = 'PUBLIC' OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname=r) THEN
                    EXECUTE format('REVOKE ALL ON FUNCTION public.%s FROM %s',f,
                        CASE WHEN r='PUBLIC' THEN r ELSE quote_ident(r) END);
                END IF;
            END LOOP;
        END IF;
    END LOOP;
END $$;

-- Protected input/provenance tables never join the runtime grant set. Strip stale
-- table AND column ACLs before any grants or later backup preflight can fail.
-- Keep the operator safe-state block first; do not move work ahead of it.
DO $$
DECLARE t text; r text; cols text;
BEGIN
    FOREACH t IN ARRAY ARRAY['provisional_discharge_permissions', 'measurement_feed_evidence',
                            'rating_reference_proofs', 'provisional_discharges',
                            'forecast_input_stations', 'rating_delivery_files',
                            'rating_delivery_curves', 'rating_derived_discharge',
                            'rating_selections',
                            'native_measurement_captures', 'native_capture_batches',
                            'native_capture_sightings', 'provisional_evaluation_grants',
                            'provisional_evaluation_active_grants',
                            'bafu_unit_batch_admissions',
                            'bafu_unit_batch_receipts', 'bafu_unit_events',
                            'bafu_unit_read_holds', 'bafu_unit_hold_releases',
                       'bafu_unit_write_scopes', 'bafu_unit_event_reconciliation',
                       'bafu_unit_receipt_reconciliation'] LOOP
        -- Dated rating selection was added after the historical bootstrap fixtures.
        IF t = 'rating_selections' AND to_regclass('public.' || t) IS NULL THEN
            CONTINUE;
        END IF;
        SELECT string_agg(quote_ident(attname), ', ') INTO cols FROM pg_attribute
        WHERE attrelid = to_regclass('public.' || t) AND attnum > 0 AND NOT attisdropped;
        FOREACH r IN ARRAY ARRAY['PUBLIC', 'sapphire_api', 'sapphire_worker',
                                'sapphire_operator', 'sapphire_correction_writer', 'sapphire_publication_health'] LOOP
            IF r = 'PUBLIC' OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                EXECUTE format('REVOKE ALL ON public.%I FROM %s', t,
                               CASE WHEN r = 'PUBLIC' THEN r ELSE quote_ident(r) END);
                EXECUTE format('REVOKE SELECT (%s), INSERT (%s), UPDATE (%s), REFERENCES (%s) ON public.%I FROM %s',
                               cols, cols, cols, cols, t, CASE WHEN r = 'PUBLIC' THEN r ELSE quote_ident(r) END);
            END IF;
        END LOOP;
    END LOOP;
END $$;

-- Protected forecast lineage: table grants override column revokes.
-- This block commits before later bootstrap preflights; migration execution is atomic.
DO $$
DECLARE t text; r text;
BEGIN
    FOREACH t IN ARRAY ARRAY['forecasts', 'rejected_forecasts'] LOOP
        FOREACH r IN ARRAY ARRAY['PUBLIC', 'sapphire_api', 'sapphire_worker',
                                'sapphire_operator', 'sapphire_correction_writer', 'sapphire_publication_health'] LOOP
            IF r = 'PUBLIC' OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                EXECUTE format('REVOKE SELECT ON public.%I FROM %s', t,
                    CASE WHEN r = 'PUBLIC' THEN r ELSE quote_ident(r) END);
                EXECUTE format('REVOKE SELECT (input_lineage) ON public.%I FROM %s', t,
                    CASE WHEN r = 'PUBLIC' THEN r ELSE quote_ident(r) END);
            END IF;
        END LOOP;
    END LOOP;
END $$;

-- Refuse catalog-visible indirect exposure; never mutate unrelated custom objects.
DO $$
DECLARE checked_role record;
BEGIN
    FOR checked_role IN SELECT rolname FROM pg_roles WHERE rolname IN
        ('sapphire_api', 'sapphire_worker', 'sapphire_operator', 'sapphire_correction_writer',
            'sapphire_publication_health') LOOP
        IF has_column_privilege(checked_role.rolname, 'public.forecasts',
            'input_lineage', 'SELECT')
           OR has_column_privilege(checked_role.rolname, 'public.rejected_forecasts',
               'input_lineage', 'SELECT') THEN
            RAISE EXCEPTION
                'protected forecast lineage: unexpected inherited read authority';
        END IF;
    END LOOP;
    IF EXISTS (
        WITH RECURSIVE exposed(classid, objid) AS (
            SELECT 'pg_class'::regclass::oid, d.ev_class
            FROM pg_rewrite d JOIN pg_depend p
              ON p.classid = 'pg_rewrite'::regclass AND p.objid = d.oid
            JOIN pg_attribute a ON a.attrelid = p.refobjid
              AND a.attname = 'input_lineage'
            WHERE p.refclassid = 'pg_class'::regclass
              AND p.refobjid IN ('public.forecasts'::regclass,
                  'public.rejected_forecasts'::regclass)
              AND p.refobjsubid IN (0, a.attnum)
            UNION
            SELECT 'pg_class'::regclass::oid, w.ev_class
            FROM exposed e JOIN pg_depend p
              ON p.refclassid = e.classid AND p.refobjid = e.objid
            JOIN pg_rewrite w ON p.classid = 'pg_rewrite'::regclass AND p.objid = w.oid
        )
        SELECT 1 FROM exposed e JOIN pg_class c ON c.oid = e.objid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.oid <> pg_my_temp_schema()
          AND NOT pg_is_other_temp_schema(n.oid)
          AND (n.nspname = 'public' OR EXISTS (
            SELECT 1 FROM pg_roles r CROSS JOIN pg_roles runtime_role
            WHERE runtime_role.rolname IN
                ('sapphire_api', 'sapphire_worker', 'sapphire_operator', 'sapphire_correction_writer',
                    'sapphire_publication_health')
              AND pg_has_role(runtime_role.oid, r.oid, 'SET')
              AND has_any_column_privilege(r.oid, c.oid, 'SELECT')
        ))
    ) THEN
        RAISE EXCEPTION
            'protected forecast lineage: review dependent views before runtime grants';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_proc f
        JOIN pg_namespace n ON n.oid = f.pronamespace
        JOIN pg_depend d
          ON d.classid = 'pg_proc'::regclass AND d.objid = f.oid
        JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attname = 'input_lineage'
        WHERE n.oid <> pg_my_temp_schema()
          AND NOT pg_is_other_temp_schema(n.oid)
          AND d.refclassid = 'pg_class'::regclass
          AND d.refobjid IN ('public.forecasts'::regclass,
              'public.rejected_forecasts'::regclass)
          AND d.refobjsubid IN (0, a.attnum)
          AND f.prosecdef AND EXISTS (
              SELECT 1 FROM pg_roles r WHERE r.rolname IN
                ('sapphire_api', 'sapphire_worker', 'sapphire_operator', 'sapphire_correction_writer',
                    'sapphire_publication_health')
                AND has_function_privilege(r.oid, f.oid, 'EXECUTE')
          )
    ) THEN
        RAISE EXCEPTION
            'protected forecast lineage: review dependent definer functions';
    END IF;
    -- NOINHERIT does not prevent SET ROLE. Check every reachable principal.
    IF EXISTS (
        SELECT 1 FROM pg_roles runtime_role CROSS JOIN pg_roles granted_role
        WHERE runtime_role.rolname IN (
            'sapphire_api', 'sapphire_worker',
            'sapphire_operator', 'sapphire_correction_writer', 'sapphire_publication_health')
          AND pg_has_role(runtime_role.oid, granted_role.oid, 'SET')
          AND (has_column_privilege(granted_role.oid,
                'public.forecasts', 'input_lineage', 'SELECT')
            OR has_column_privilege(granted_role.oid,
                'public.rejected_forecasts', 'input_lineage', 'SELECT'))
    ) THEN
        RAISE EXCEPTION 'protected forecast lineage: reachable read authority';
    END IF;
    -- Body-string/dynamic SQL has no reliable pg_depend graph. Refuse unknown
    -- executable application definers rather than claiming a catalog proof.
    IF EXISTS (
        SELECT 1 FROM pg_proc f JOIN pg_namespace n ON n.oid = f.pronamespace
        WHERE f.prosecdef AND n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND n.oid <> pg_my_temp_schema()
          AND NOT pg_is_other_temp_schema(n.oid)
          AND f.oid NOT IN (
              'public.lock_publication_grants(uuid,uuid,uuid)'::regprocedure,
              'public.lock_publication_candidate(uuid)'::regprocedure,
              'public.native_rating_lineage(uuid,boolean)'::regprocedure)
          AND f.oid IS DISTINCT FROM
              to_regprocedure('public.forecast_rating_input_history(uuid)')
          AND f.oid IS DISTINCT FROM
              to_regprocedure('public.station_rating_history(uuid,uuid,timestamptz,timestamptz,boolean)')
          AND NOT EXISTS (SELECT 1 FROM pg_depend extension_dependency
              WHERE extension_dependency.classid = 'pg_proc'::regclass
                AND extension_dependency.objid = f.oid
                AND extension_dependency.deptype = 'e')
          AND EXISTS (SELECT 1 FROM pg_roles runtime_role
              CROSS JOIN pg_roles granted_role
              WHERE runtime_role.rolname IN (
                  'sapphire_api', 'sapphire_worker',
                  'sapphire_operator', 'sapphire_correction_writer', 'sapphire_publication_health')
                AND pg_has_role(runtime_role.oid, granted_role.oid, 'SET')
                AND has_function_privilege(granted_role.oid, f.oid, 'EXECUTE'))
    ) THEN
        RAISE EXCEPTION 'protected forecast lineage: unknown definer authority';
    END IF;
END $$;

-- Neither app role may create objects in `public` (PG16 already denies
-- CREATE on `public` to PUBLIC by default since PG15 — explicit here so the
-- invariant holds regardless of the cluster's default, and is documented).
REVOKE CREATE ON SCHEMA public FROM sapphire_api, sapphire_worker;
GRANT USAGE ON SCHEMA public TO sapphire_api, sapphire_worker;
GRANT CONNECT ON DATABASE sapphire TO sapphire_api, sapphire_worker;

-- Neither app role may read the separate Prefect database (F3(b): "read
-- another DB"). Both connect to `sapphire` only. Revoking CONNECT from a
-- named role alone is not enough — every role implicitly inherits PUBLIC's
-- ACL, so PUBLIC's default CONNECT grant must be revoked too, else
-- sapphire_api/sapphire_worker would still connect via PUBLIC (caught by
-- this slice's own integration test). The owner/`sapphire_prefect` path is
-- unaffected: the bootstrap superuser bypasses ACL checks entirely, and
-- prefect-server connects as the owner (unchanged by this slice).
REVOKE CONNECT ON DATABASE prefect FROM PUBLIC;

-- Runtime reads cover ordinary domain tables, but NEVER protected input/provenance
-- content. Do not grant everything and revoke later: psql autocommits, and a
-- later preflight failure would leave protected measurements readable.
-- r/p/v/m/f matches ALL TABLES: ordinary/partitioned tables, views, materialized
-- views and foreign tables. Never sequences/indexes or another schema.
SELECT format('GRANT SELECT ON TABLE %I.%I TO sapphire_api, sapphire_worker',
              n.nspname, c.relname)
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND c.relname NOT IN ('provisional_discharge_permissions', 'measurement_feed_evidence',
                       'rating_reference_proofs', 'provisional_discharges',
                       'forecast_input_stations', 'forecasts', 'rejected_forecasts',
                       'rating_delivery_files', 'rating_delivery_curves',
                       'rating_derived_discharge', 'rating_selections',
                       'native_measurement_captures', 'native_capture_batches',
                       'native_capture_sightings', 'provisional_evaluation_grants',
                       'provisional_evaluation_active_grants',
                       'bafu_unit_batch_admissions', 'bafu_unit_batch_receipts',
                       'bafu_unit_events', 'bafu_unit_read_holds', 'bafu_unit_hold_releases',
                       'bafu_unit_write_scopes', 'bafu_unit_event_reconciliation',
                       'bafu_unit_receipt_reconciliation', 'observation_qc_boundaries',
                       'operational_weather_cache', 'manual_stage_readings',
                       'level_corrections', 'reference_daily_discharge',
                       'reference_discharge_deliveries')
ORDER BY c.relname
\gexec

GRANT SELECT (
    "data_use", "id", "station_id", "model_id", "model_artifact_id",
        "combination_strategy", "source_model_ids", "issued_at", "time_step_seconds",
        "nwp_cycle_reference_time", "nwp_cycle_source", "representation", "status",
        "version", "warm_up_source", "warm_up_state_age_hours",
        "observation_staleness_hours", "created_at", "updated_at", "parameter",
        "units", "qc_status", "qc_flags", "input_quality", "input_quality_flags",
        "rating_curve_id", "weather_evidence_version"
) ON public.forecasts TO sapphire_api, sapphire_worker;
DO $$ BEGIN
 IF EXISTS (
  SELECT 1 FROM information_schema.columns
  WHERE table_schema = 'public' AND table_name = 'forecasts'
    AND column_name = 'period_definition'
 ) THEN
  GRANT SELECT (period_definition) ON public.forecasts TO sapphire_api, sapphire_worker;
 END IF;
END $$;

GRANT SELECT (
    "data_use", "id", "attempt_id", "station_id", "model_id", "model_artifact_id",
        "group_id", "issued_at", "parameter", "units", "representation",
        "time_step_seconds", "values", "qc_status", "qc_flags", "recorded_at"
) ON public.rejected_forecasts TO sapphire_api, sapphire_worker;

-- Both roles INSERT into BIGSERIAL-keyed tables (audit_log, pipeline_health);
-- USAGE (+SELECT, for currval()) on sequences is required for that INSERT to
-- succeed. Sequences carry no data of their own — broad grant is low-risk.
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO sapphire_api, sapphire_worker;
REVOKE ALL ON SEQUENCE rating_derived_discharge_stored_order_seq
    FROM PUBLIC, sapphire_api, sapphire_worker;
GRANT USAGE ON SEQUENCE rating_derived_discharge_stored_order_seq TO sapphire_worker;
-- Unit-journal admission ordering is private; runtime authority is not enabled yet.
REVOKE ALL ON SEQUENCE bafu_unit_batch_admissions_sequence_seq, bafu_unit_events_event_id_seq
    FROM PUBLIC, sapphire_api, sapphire_worker;

-- sapphire_api (conventions.md § Service users): the access-token lifecycle
-- (CLI create/revoke via `docker compose exec api ...`, `last_used_at` write
-- on every successful auth) plus append-only `audit_log` INSERT. NEVER
-- UPDATE/DELETE on audit_log — defense-in-depth atop the role-independent
-- append-only trigger (migration 0046), not the primary guarantee.
GRANT INSERT, UPDATE ON access_tokens TO sapphire_api;
-- Plan 215 T7: DELETE added alongside the pre-existing INSERT — the
-- `revoke-station` verb and the `set-scope-mode ... tenant` cleanup both
-- delete now-obsolete grant rows, and ran as sapphire_api (the role the CLI
-- connects as inside the `api` container) they need it.
GRANT INSERT, DELETE ON access_token_stations TO sapphire_api;
-- Plan 341 T1: the API container also hosts the audited hydrologist operator
-- CLI. Runtime auth only SELECTs these tables; grant/revoke writes are scoped
-- to this role and never to a worker or service token.
GRANT INSERT, UPDATE ON users TO sapphire_api;
GRANT INSERT ON user_external_identities TO sapphire_api;
GRANT INSERT, DELETE ON human_station_grants TO sapphire_api;
GRANT INSERT ON audit_log TO sapphire_api;
-- Plan 341 T2: only the API's verified-human path writes publication decisions.
GRANT INSERT, UPDATE ON forecast_publication_selections TO sapphire_api;
GRANT INSERT ON forecast_publication_decisions, forecast_publication_events TO sapphire_api;
GRANT UPDATE ON forecast_publication_sequence TO sapphire_api;
GRANT INSERT ON pipeline_health TO sapphire_api;
GRANT EXECUTE ON FUNCTION public.lock_publication_grants(uuid,uuid,uuid)
    TO sapphire_api;
GRANT EXECUTE ON FUNCTION public.lock_publication_candidate(uuid)
    TO sapphire_api;

-- sapphire_worker (conventions.md § Service users): the flow/CLI write paths
-- (onboarding, ingest, training, promotion, assignment) plus append-only
-- `audit_log` INSERT (Slice E's write-isolation rejection events run as the
-- worker too). NEVER UPDATE/DELETE on audit_log.
-- Daily scheduled ledger: no DELETE, recovery write, or identity UPDATE.
-- SELECT comes from the ordinary-table read grant above (API is read-only).
GRANT INSERT (
    id, tenant_id, deployment, group_id, model_id, data_use, issued_at,
    trigger_kind, scheduled_tick, ordinal, parent_id, owner_id, started_at, state,
    artifact_id, configuration_sha256, roster, output_contracts
) ON daily_forecast_attempts TO sapphire_worker;
GRANT UPDATE (state, finished_at, failure_reason, summary)
    ON daily_forecast_attempts TO sapphire_worker;
GRANT INSERT, UPDATE ON stations TO sapphire_worker;
GRANT INSERT, UPDATE ON station_groups TO sapphire_worker;
GRANT INSERT, DELETE ON station_group_members TO sapphire_worker;
GRANT INSERT, UPDATE ON station_thresholds TO sapphire_worker;
GRANT INSERT, UPDATE ON station_weather_sources TO sapphire_worker;
GRANT INSERT, UPDATE ON model_assignments TO sapphire_worker;
GRANT INSERT, UPDATE ON group_model_assignments TO sapphire_worker;
GRANT INSERT, UPDATE ON observations TO sapphire_worker;
GRANT INSERT ON observation_versions TO sapphire_worker;
GRANT INSERT, UPDATE ON forecasts TO sapphire_worker;
GRANT INSERT ON forecast_values TO sapphire_worker;
GRANT INSERT ON forecast_evidence_blobs, forecast_evidence TO sapphire_worker;
DO $$ BEGIN
 IF to_regclass('public.forecast_weather_summaries') IS NOT NULL THEN
  GRANT INSERT ON public.forecast_weather_summaries TO sapphire_worker;
 END IF;
END $$;
GRANT INSERT ON forecast_preservation_attestations TO sapphire_worker;
GRANT INSERT, UPDATE ON alerts TO sapphire_worker;
GRANT INSERT ON weather_forecasts TO sapphire_worker;
GRANT INSERT, UPDATE ON model_artifacts TO sapphire_worker;
GRANT INSERT ON model_artifact_basin_versions TO sapphire_worker;
GRANT INSERT ON model_states TO sapphire_worker;
GRANT INSERT ON models TO sapphire_worker;
GRANT INSERT, UPDATE ON hindcast_forecasts TO sapphire_worker;
GRANT INSERT, DELETE ON hindcast_values TO sapphire_worker;
GRANT INSERT ON skill_scores TO sapphire_worker;
GRANT INSERT ON skill_diagrams TO sapphire_worker;
-- Plan 235 D2c/D3: the append-only publication ledger. INSERT-only, same as
-- the two tables above — publishing (including "marking stale" via an
-- empty-count generation) never needs UPDATE.
GRANT INSERT ON skill_generations TO sapphire_worker;
GRANT INSERT ON pipeline_health TO sapphire_worker;
GRANT INSERT, UPDATE ON basins TO sapphire_worker;
GRANT INSERT, UPDATE ON basin_versions TO sapphire_worker;
GRANT INSERT ON basin_static_packages TO sapphire_worker;
GRANT INSERT, UPDATE ON rating_curves TO sapphire_worker;
-- Native rating provenance is immutable and never part of generic API reads.
GRANT SELECT, INSERT ON rating_delivery_files, rating_delivery_curves TO sapphire_worker;
DO $$ BEGIN
    IF to_regclass('public.rating_selections') IS NOT NULL THEN
        GRANT SELECT ON public.rating_selections TO sapphire_worker;
    END IF;
END $$;
GRANT SELECT ON rating_derived_discharge TO sapphire_worker;
GRANT INSERT (fingerprint,tenant_id,station_id,observation_id,rating_curve_id,file_id,
    timestamp,discharge,rejection,content,captured_at,capture_id,evidence_version)
    ON rating_derived_discharge TO sapphire_worker;
GRANT SELECT, INSERT ON native_measurement_captures, native_capture_batches,
    native_capture_sightings TO sapphire_worker;
GRANT SELECT ON provisional_evaluation_active_grants TO sapphire_api;
GRANT EXECUTE ON FUNCTION public.native_rating_lineage(uuid,boolean)
    TO sapphire_api, sapphire_worker;
DO $$ BEGIN
    IF to_regprocedure('public.station_rating_history(uuid,uuid,timestamptz,timestamptz,boolean)') IS NOT NULL THEN
        GRANT EXECUTE ON FUNCTION public.station_rating_history(uuid,uuid,timestamptz,timestamptz,boolean) TO sapphire_api;
    END IF;
    IF to_regprocedure('public.forecast_rating_input_history(uuid)') IS NOT NULL THEN
        GRANT EXECUTE ON FUNCTION public.forecast_rating_input_history(uuid) TO sapphire_api;
    END IF;
END $$;
-- Plan 545 M6a (migrations 0108, 0110): the level-correction helpers run inside the capture
-- guard as the inserting role, so only the worker needs EXECUTE. A restore with
-- --no-acl resets them to the default PUBLIC EXECUTE; this re-narrows them.
DO $$ BEGIN
    IF to_regprocedure('public.level_correction_apply(float8,jsonb,timestamptz)') IS NOT NULL THEN
        REVOKE ALL ON FUNCTION public.level_correction_apply(float8,jsonb,timestamptz),
            public.level_correction_validate(jsonb,text,uuid,timestamptz,jsonb,uuid)
            FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.level_correction_apply(float8,jsonb,timestamptz),
            public.level_correction_validate(jsonb,text,uuid,timestamptz,jsonb,uuid)
            TO sapphire_worker;
    END IF;
END $$;
GRANT INSERT ON historical_forcing TO sapphire_worker;
GRANT INSERT, UPDATE, DELETE ON clim_baselines TO sapphire_worker;
GRANT INSERT ON flow_regime_configs TO sapphire_worker;
GRANT INSERT, UPDATE ON recap_gateway_polygon_bindings TO sapphire_worker;
GRANT INSERT, UPDATE ON calculated_station_formulas TO sapphire_worker;
GRANT INSERT ON audit_log TO sapphire_worker;
-- Plan 157 T3: model_artifact_provenance is a NEW table (migration 0048) —
-- its blanket SELECT above already covers reads, but writes need this
-- explicit line (conventions.md § Service users). INSERT-only, mirroring
-- model_artifact_basin_versions: a provenance row is never UPDATEd.
GRANT INSERT ON model_artifact_provenance TO sapphire_worker;
-- Plan 399 T4 / 405: model_artifact_warm_start (migration 0060) is the fine-tune
-- provenance row `train_models_flow` writes right after storing a retrained
-- artifact. INSERT-only, like model_artifact_provenance: the store never
-- UPDATEs or DELETEs it (reads are covered by the blanket SELECT above). Without
-- this line a warm-start retrain trains, stores the artifact, then dies on
-- `permission denied for table model_artifact_warm_start`.
GRANT INSERT ON model_artifact_warm_start TO sapphire_worker;
-- Plan 404 T1: the append-only rejected-forecast record. INSERT-only — the
-- role-independent append-only trigger (migration 0065) already refuses
-- UPDATE/DELETE/TRUNCATE even for the table owner; the safe-column SELECT
-- above covers the read route, and sapphire_api gets no write grant here.
GRANT INSERT ON rejected_forecasts TO sapphire_worker;

-- sapphire_worker must NOT be able to read the auth tables. The blanket
-- The ordinary-table SELECT grant above intentionally includes
-- access_tokens/access_token_stations (a schema-wide convenience grant —
-- see the comment above that GRANT), but a Prefect worker running flows has
-- no business reading token hashes/scopes; only sapphire_api's auth path
-- needs that table. Revoke it back off for sapphire_worker specifically,
-- leaving sapphire_api's SELECT (and its INSERT/UPDATE grants above)
-- untouched. Runs unconditionally on every bootstrap (fresh volume AND
-- in-place upgrade converge here, same as the rest of this file); REVOKE of
-- a privilege not held is a no-op, so a second run is a no-op too.
-- Caught by a live docker-compose deploy rehearsal, not static review.
REVOKE SELECT ON access_tokens, access_token_stations,
    users, user_external_identities, human_station_grants FROM sapphire_worker;

-- DROP OWNED removes stale column grants and default ACLs as well as table
-- grants. Refuse to run it if this role unexpectedly owns an object.
DO $$
DECLARE
    owned_objects integer;
BEGIN
    SELECT count(*) INTO owned_objects
    FROM pg_catalog.pg_shdepend sd
    JOIN pg_catalog.pg_roles r ON r.oid = sd.refobjid
    WHERE r.rolname = 'sapphire_publication_health' AND sd.deptype = 'o';
    IF owned_objects > 0 THEN
        RAISE EXCEPTION 'sapphire_publication_health owns % object(s)', owned_objects;
    END IF;
END $$;
DROP OWNED BY sapphire_publication_health;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM sapphire_publication_health;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM sapphire_publication_health;
REVOKE ALL PRIVILEGES ON SCHEMA public FROM sapphire_publication_health;
REVOKE ALL PRIVILEGES ON DATABASE sapphire FROM sapphire_publication_health;
REVOKE ALL PRIVILEGES ON DATABASE prefect FROM sapphire_publication_health;
GRANT CONNECT ON DATABASE sapphire TO sapphire_publication_health;
GRANT USAGE ON SCHEMA public TO sapphire_publication_health;
GRANT SELECT, INSERT, UPDATE ON protected_backup_health TO sapphire_publication_health;
GRANT SELECT ON forecast_preservation_attestations,
    forecast_evidence, forecast_publication_decisions TO sapphire_publication_health;
GRANT SELECT, INSERT ON protected_backup_forecast_proofs TO sapphire_publication_health;

-- ── sapphire_backup: OWN CONVERGENCE BLOCK (Plan 162 T1) ────────────────────
-- Deliberately NOT folded into the api/worker blanket-revoke block above —
-- sapphire_backup is an INHERIT role (D1) with a single, unconditional
-- membership (`pg_read_all_data`), never a per-table matrix. Runs
-- unconditionally on every bootstrap (fresh volume AND in-place upgrade
-- converge here, same as the rest of this file); every statement below is
-- idempotent — a re-run against an already-correct role is a no-op.

-- (1) Fail loudly if sapphire_backup ALREADY owns any object. Direct ACL
--     REVOKE (below) cannot strip owner-intrinsic privileges — only
--     `REASSIGN OWNED` / `DROP OWNED` can — so a role that already owns
--     something is a signal this bootstrap must not silently paper over.
--     Runs first, before any grants change, so the operator sees this
--     specific failure rather than a confusing downstream symptom.
--
--     `pg_shdepend` (a SHARED catalog, spanning every database in the
--     cluster) is the same mechanism Postgres itself uses to refuse
--     `DROP ROLE` while a role still owns something -- deptype = 'o'
--     records EVERY kind of ownership (tables, schemas, functions/
--     procedures, standalone types/domains, sequences, and DATABASES
--     themselves), including ownership in a DATABASE OTHER than the one
--     this script is connected to. A hand-enumerated per-catalog check
--     (pg_class + pg_namespace alone, as an earlier revision of this
--     block did) misses functions, types/domains, databases, and
--     anything owned in another database entirely -- this query does not.
DO $$
DECLARE
    owned_objects integer;
BEGIN
    SELECT count(*) INTO owned_objects
    FROM pg_catalog.pg_shdepend sd
    JOIN pg_catalog.pg_roles r ON r.oid = sd.refobjid
    WHERE r.rolname = 'sapphire_backup'
      AND sd.deptype = 'o';

    IF owned_objects > 0 THEN
        RAISE EXCEPTION
            'sapphire_backup owns % object(s) across the cluster (tables, '
            'schemas, functions, sequences, types/domains, or databases -- '
            'in this database or another one) -- direct ACL revocation '
            'cannot strip owner-intrinsic privileges. Resolve manually '
            '(REASSIGN OWNED BY sapphire_backup TO ... or DROP OWNED BY '
            'sapphire_backup, run in EVERY database it owns something in) '
            'before re-running the role bootstrap.',
            owned_objects;
    END IF;
END $$;

-- (2) Preflight, fail loudly: `pg_read_all_data` does NOT confer BYPASSRLS,
--     so a row-level-security-enabled table would silently hand
--     sapphire_backup a POLICY-FILTERED (i.e. partial) view instead of a
--     denial pg_dump could at least report. It also does NOT cover large
--     objects (ACL'd individually), so any large object would be silently
--     skipped by pg_dump. Neither condition holds today (measured
--     2026-08-14: both counts 0) -- fail the instant either becomes true
--     rather than let a future migration make the nightly dump quietly
--     partial.
DO $$
DECLARE
    rls_tables integer;
    large_objects integer;
BEGIN
    -- Temporary relations (any session's pg_temp_N / pg_toast_temp_N) are
    -- skipped: a role allowed TEMP must not be able to abort this bootstrap
    -- with a scratch table; PERSISTENT RLS tables are still refused.
    SELECT count(*) INTO rls_tables
    FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relrowsecurity
      AND c.relpersistence <> 't'
      AND n.nspname !~ '^pg_(toast_)?temp_';

    SELECT count(*) INTO large_objects FROM pg_catalog.pg_largeobject_metadata;

    IF rls_tables > 0 THEN
        RAISE EXCEPTION
            '% table(s) have row-level security enabled -- sapphire_backup '
            '(pg_read_all_data, NOBYPASSRLS) would see a policy-filtered, '
            'silently PARTIAL view of that data. Grant BYPASSRLS to '
            'sapphire_backup or exempt it from the policy explicitly before '
            're-running the role bootstrap.',
            rls_tables;
    END IF;

    IF large_objects > 0 THEN
        RAISE EXCEPTION
            '% large object(s) exist -- pg_read_all_data does not cover '
            'large objects, so pg_dump under sapphire_backup would silently '
            'skip them. Grant explicit large-object read access before '
            're-running the role bootstrap.',
            large_objects;
    END IF;
END $$;

-- (3) Normalize attributes -- INCLUDING `LOGIN` and connection properties,
--     not merely the escalation-capable ones. A fresh role from the CREATE
--     branch above is already in this state (no-op); a pre-existing role
--     left over from an earlier deploy might be NOLOGIN (unusable for
--     pg_dump), might carry a CONNECTION LIMIT that silently throttles it,
--     or might carry a VALID UNTIL expiry that silently locks it out on
--     some future date -- none of which a prior revision of this block
--     touched, so a pre-existing role could pass this bootstrap and still
--     be unusable or its password-reset step (above) still expire.
ALTER ROLE sapphire_backup
    LOGIN
    NOSUPERUSER NOCREATEDB NOCREATEROLE
    INHERIT
    NOREPLICATION NOBYPASSRLS
    CONNECTION LIMIT -1
    VALID UNTIL 'infinity';

-- (4) Revoke EVERY role membership sapphire_backup currently holds --
--     INCLUDING a pre-existing `pg_read_all_data` membership -- then grant
--     the intended membership back with its options EXPLICITLY normalized.
--     A prior revision of this block excluded `pg_read_all_data` from the
--     revoke sweep (on the theory the immediately-following GRANT would
--     re-apply it anyway) and then issued a bare `GRANT pg_read_all_data TO
--     sapphire_backup` with no options. PostgreSQL's GRANT-role-membership
--     statement only ever ADDS/overrides the options it names -- omitted
--     options are RETAINED from the existing membership row, they are never
--     reset to a default. So a pre-existing membership carrying `WITH ADMIN
--     TRUE` (however it got there -- a stale manual grant, a downgraded
--     admin script) survived every re-run of this bootstrap indefinitely,
--     letting sapphire_backup itself GRANT pg_read_all_data membership
--     (hence cluster-wide SELECT) to arbitrary other roles -- a privilege
--     escalation path a read-only backup identity must never have.
--     Revoking unconditionally (dropping the `<> 'pg_read_all_data'`
--     exclusion) and re-granting WITH ADMIN FALSE, INHERIT TRUE, SET FALSE
--     makes every membership option explicit on every run, so no prior
--     state can survive convergence.
SELECT format('REVOKE %I FROM sapphire_backup', granted.rolname)
FROM pg_catalog.pg_auth_members am
JOIN pg_catalog.pg_roles granted ON granted.oid = am.roleid
JOIN pg_catalog.pg_roles member ON member.oid = am.member
WHERE member.rolname = 'sapphire_backup'
\gexec

-- (5) Revoke every DIRECT privilege sapphire_backup currently holds -- as
--     opposed to one conferred via role membership, handled by (4) above --
--     BEFORE the GRANTs below re-apply the intended read-only set. Without
--     this, a pre-existing role with a directly-granted INSERT/UPDATE/
--     DELETE on a table, or EXECUTE on a function OR PROCEDURE, would keep
--     that grant forever -- `pg_read_all_data` only ADDS broad SELECT, it
--     never REMOVES an unrelated direct write grant, so this role could
--     converge to "can read everything AND can still write/execute
--     whatever it was granted before" instead of read-only.
--
--     A per-object-kind enumeration (`REVOKE ... ON ALL TABLES/SEQUENCES/
--     ROUTINES IN SCHEMA public`, as an earlier revision of this block did)
--     is fundamentally incomplete, in THREE separate ways a real
--     pre-existing role can defeat it:
--       * COLUMN-level grants (`GRANT UPDATE (some_col) ON t TO
--         sapphire_backup`) survive a table-level `REVOKE ALL PRIVILEGES ON
--         ALL TABLES` -- Postgres tracks column ACLs as a SEPARATE catalog
--         entry (`pg_attribute.attacl`) that a table-level REVOKE does not
--         touch.
--       * Anything outside schema `public` survives entirely -- the
--         enumeration is scoped to `IN SCHEMA public` by construction, so a
--         grant on an object in any OTHER schema (or a grant on a
--         standalone type/domain, which has no `ALL <kind> IN SCHEMA`
--         REVOKE form at all) is never reached.
--       * `ALTER DEFAULT PRIVILEGES ... GRANT ... TO sapphire_backup` (set
--         by some other role, for objects THAT role creates in the
--         future) is never touched by any REVOKE against existing objects
--         -- it lives in `pg_default_acl`, a template applied at object
--         CREATE time, not an ACL on any object that exists yet. Left in
--         place, the very next object a future migration or manual
--         `CREATE` creates would silently re-grant sapphire_backup a
--         privilege this bootstrap just spent five steps revoking.
--
--     `DROP OWNED BY sapphire_backup` replaces the enumeration and closes
--     all three gaps in one statement: PostgreSQL implements it via
--     `pg_shdepend` (the SAME shared-catalog mechanism preflight (1) above
--     already queries for ownership), walking every ACL-type dependency
--     (`deptype = 'a'`) that names sapphire_backup as grantee -- table,
--     column, sequence, routine, schema, type/domain, AND default-privilege
--     ACLs alike -- in the current database plus shared objects (DATABASE/
--     TABLESPACE grants), and strips the role from every one. It also
--     drops any object the role OWNS, which is exactly why this line runs
--     only after preflight (1) has already failed loudly if that count is
--     nonzero: with zero owned objects there is nothing to CASCADE, so
--     plain `DROP OWNED BY` (no CASCADE) is safe and sufficient here -- the
--     ownership branch is provably never exercised at this point in the
--     script. Idempotent: a role holding none of this is a no-op.
--
--     Residual scope note: this script connects to the `sapphire` database
--     ONLY (`bootstrap-roles.sh`), so `DROP OWNED BY` here reaches
--     `sapphire`'s own objects/schemas plus shared (DATABASE/TABLESPACE)
--     grants -- it does NOT reach schema/table/column ACLs that live
--     inside the separate `prefect` database. sapphire_backup is not
--     intended to hold privilege there at all (backing up `prefect` is a
--     named non-goal, `docs/plans/162-robust-database-backup.md`); the
--     `REVOKE ... ON DATABASE prefect` and `REVOKE CONNECT ... FROM
--     PUBLIC` lines below close the reachable (shared-object) part of that
--     boundary.
DROP OWNED BY sapphire_backup;
REVOKE ALL PRIVILEGES ON DATABASE sapphire FROM sapphire_backup;
REVOKE ALL PRIVILEGES ON DATABASE prefect FROM sapphire_backup;

GRANT pg_read_all_data TO sapphire_backup WITH ADMIN FALSE, INHERIT TRUE, SET FALSE;
GRANT CONNECT ON DATABASE sapphire TO sapphire_backup;
GRANT USAGE ON SCHEMA public TO sapphire_backup;

-- Neither PUBLIC nor sapphire_backup itself may CREATE in schema public.
-- `REVOKE CREATE ... FROM sapphire_backup` ALONE is NOT sufficient: every
-- role implicitly inherits PUBLIC's ACL, so if PUBLIC ever holds CREATE (a
-- pre-PG15 cluster, or a manual re-grant), sapphire_backup would still be
-- able to create objects through PUBLIC's grant regardless of its own
-- REVOKE. Revoke from PUBLIC too -- idempotent regardless of the cluster's
-- default -- keep the named-role revoke for documentation/defense-in-depth,
-- and assert the resulting state directly rather than trusting either
-- REVOKE alone.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM sapphire_backup;

DO $$
BEGIN
    IF has_schema_privilege('sapphire_backup', 'public', 'CREATE') THEN
        RAISE EXCEPTION
            'sapphire_backup still holds CREATE on schema public after '
            'REVOKE -- PUBLIC or some other role membership is still '
            'conferring it';
    END IF;
END $$;

-- sapphire_backup must not read the separate Prefect database either --
-- same cross-database boundary as sapphire_api/sapphire_worker above.
REVOKE CONNECT ON DATABASE prefect FROM sapphire_backup;

-- ── sapphire_operator: OWN CONVERGENCE BLOCK (Plan 510) ────────────────────
-- The database-limited identity for the DHM delivery import commands. Three
-- levels of database identity: the owner (deploy: migrations, this script,
-- tenants), the runtime roles above, and this one. It is ALWAYS created
-- NOLOGIN; login is enabled only when the operator overlay supplies a password
-- (`-v operator_password`, set by bootstrap-roles.sh from
-- SAPPHIRE_OPERATOR_DB_PASSWORD_FILE). A deploy without the overlay sets NOLOGIN
-- again; every bootstrap also ends the role's open sessions (first block of
-- this file); docs/standards/cicd.md has the manual equivalent for
-- when `init` itself cannot run.
--
-- Its rows are limited by the database, not by the Python: migration 0067's
-- guard triggers refuse any write outside the delivery. The grants below are
-- given ONLY while every guard trigger exists and is enabled; otherwise this
-- block grants nothing, revokes what the role holds, warns, and lets `init`
-- continue (an aborted `init` would leave the whole stack down).
--
-- Bypass preconditions this design rests on (none is granted here):
--   * DISABLE TRIGGER needs table ownership;
--   * session_replication_role needs superuser or an explicit GRANT SET;
--   * TRUNCATE needs the TRUNCATE privilege (never granted, and guarded);
--   * SET ROLE needs a role membership (all are revoked below);
--   * TEMP is granted to PUBLIC by default and is NOT prevented — the guard
--     schema-qualifies its relations and pins its search_path, so a temporary
--     table cannot influence it.
SELECT 'CREATE ROLE sapphire_operator NOLOGIN NOSUPERUSER NOCREATEDB '
       'NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS'
WHERE NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_operator'
)
\gexec
ALTER ROLE sapphire_operator NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
    NOINHERIT NOREPLICATION NOBYPASSRLS CONNECTION LIMIT -1 VALID UNTIL 'infinity';
ALTER ROLE sapphire_operator RESET ALL;
ALTER ROLE sapphire_operator IN DATABASE sapphire RESET ALL;
SELECT format('REVOKE %I FROM sapphire_operator', granted.rolname)
FROM pg_catalog.pg_auth_members am
JOIN pg_catalog.pg_roles granted ON granted.oid = am.roleid
JOIN pg_catalog.pg_roles member ON member.oid = am.member
WHERE member.rolname = 'sapphire_operator'
\gexec
-- (The revocations already ran at the top of this file.) Ownership preflight:
-- objects of ANY class in a temporary namespace (resolved generically with
-- pg_identify_object: relations, functions, types, collations, domains, ...) vanish with
-- their (already terminated) session and must never abort `init`; PERSISTENT
-- objects are still refused. pg_shdepend spans the cluster, so the object
-- lookups only apply to rows of THIS database; foreign-database ownerships and
-- shared objects stay countable.
DO $$
DECLARE
    owned_objects integer;
BEGIN
    SELECT count(*) INTO owned_objects
    FROM pg_catalog.pg_shdepend sd
    JOIN pg_catalog.pg_roles r ON r.oid = sd.refobjid
    LEFT JOIN pg_catalog.pg_database d
        ON d.datname = pg_catalog.current_database() AND d.oid = sd.dbid
    LEFT JOIN LATERAL (
        SELECT i.schema
        FROM pg_catalog.pg_identify_object(sd.classid, sd.objid, sd.objsubid) i
        WHERE d.oid IS NOT NULL
    ) o ON true
    WHERE r.rolname = 'sapphire_operator' AND sd.deptype = 'o'
      AND NOT COALESCE(o.schema ~ '^pg_(toast_)?temp_', false);
    IF owned_objects > 0 THEN
        RAISE EXCEPTION 'sapphire_operator owns % object(s)', owned_objects;
    END IF;
END $$;
-- Bounded, so a lock held by anything that survived cannot hang the deploy.
SET lock_timeout = '10s';
DROP OWNED BY sapphire_operator;
RESET lock_timeout;
GRANT CONNECT ON DATABASE sapphire TO sapphire_operator;
GRANT USAGE ON SCHEMA public TO sapphire_operator;

-- Every guard trigger of migrations 0067, 0103, 0104, 0105 and 0111, by table, name, function and
-- pg_trigger.tgtype (BEFORE=2, ROW=1, INSERT=4, DELETE=8, UPDATE=16,
-- TRUNCATE=32), present AND enabled ('O' origin, 'A' always; a DISABLE
-- TRIGGER leaves the row present with 'D'), and carrying EXACTLY the WHEN
-- predicate in the last column (a missing, `false` or wrong-role condition is a
-- broken guard): `session_user = 'sapphire_operator'` for all but the two
-- level_corrections INSERT/UPDATE guards, which admit the correction writer too.
-- The three manual_stage_readings guards (migration 0103) and the three
-- level_corrections guards (migration 0104) and the two reference_daily_discharge
-- guards (migration 0105) are expected only while their table exists, so a
-- downgrade past any of those migrations leaves the check meaningful. The six
-- gauge-link guards (migration 0111, three on each of gauge_locations and
-- gauge_zero_points) are expected while their guard function exists: the tables
-- outlive a downgrade of 0111 (they belong to 0109), so keying on the table would
-- leave the unguarded tables expected to carry guards.
-- The catalog's rendering of the WHEN predicates. The two 0104 level_corrections
-- row guards (INSERT, UPDATE) also admit the correction writer (migration 0112);
-- every other guard stays operator-only.
\set operator_when '((SESSION_USER = ''sapphire_operator''::name))'
\set writer_when '((SESSION_USER = ANY (ARRAY[''sapphire_operator''::name, ''sapphire_correction_writer''::name])))'
SELECT count(*) = 10
    + CASE WHEN to_regclass('public.manual_stage_readings') IS NULL
           THEN 0 ELSE 3 END
    + CASE WHEN to_regclass('public.level_corrections') IS NULL
           THEN 0 ELSE 3 END
    + CASE WHEN to_regclass('public.reference_daily_discharge') IS NULL
           THEN 0 ELSE 4 END
    + CASE WHEN to_regprocedure('public.operator_guard_gauge_zero_point_row()') IS NULL
           THEN 0 ELSE 6 END AS operator_guard_ok
FROM (VALUES
    ('observations', 'trg_observations_operator_guard_insert',
        'operator_guard_delivery_row', 7, :'operator_when'),
    ('observations', 'trg_observations_operator_guard_update',
        'operator_guard_delivery_row', 19, :'operator_when'),
    ('observations', 'trg_observations_operator_guard_delete',
        'operator_guard_delivery_row', 11, :'operator_when'),
    ('rating_curves', 'trg_rating_curves_operator_guard_insert',
        'operator_guard_delivery_row', 7, :'operator_when'),
    ('rating_curves', 'trg_rating_curves_operator_guard_update',
        'operator_guard_delivery_row', 19, :'operator_when'),
    ('rating_curves', 'trg_rating_curves_operator_guard_delete',
        'operator_guard_delivery_row', 11, :'operator_when'),
    ('stations', 'trg_stations_operator_guard_insert',
        'operator_guard_station_insert', 7, :'operator_when'),
    ('observations', 'trg_observations_operator_guard_truncate',
        'operator_guard_truncate', 34, :'operator_when'),
    ('rating_curves', 'trg_rating_curves_operator_guard_truncate',
        'operator_guard_truncate', 34, :'operator_when'),
    ('stations', 'trg_stations_operator_guard_truncate',
        'operator_guard_truncate', 34, :'operator_when'),
    ('manual_stage_readings', 'trg_manual_stage_readings_operator_guard_insert',
        'operator_guard_manual_stage_row', 7, :'operator_when'),
    ('manual_stage_readings', 'trg_manual_stage_readings_operator_guard_update',
        'operator_guard_manual_stage_row', 19, :'operator_when'),
    ('manual_stage_readings', 'trg_manual_stage_readings_operator_guard_truncate',
        'operator_guard_truncate', 34, :'operator_when'),
    ('level_corrections', 'trg_level_corrections_operator_guard_insert',
        'operator_guard_level_correction_row', 7, :'writer_when'),
    ('level_corrections', 'trg_level_corrections_operator_guard_update',
        'operator_guard_level_correction_row', 19, :'writer_when'),
    ('level_corrections', 'trg_level_corrections_operator_guard_truncate',
        'operator_guard_truncate', 34, :'operator_when'),
    ('reference_daily_discharge',
        'trg_reference_daily_discharge_operator_guard_insert',
        'operator_guard_reference_discharge_row', 7, :'operator_when'),
    ('reference_daily_discharge',
        'trg_reference_daily_discharge_operator_guard_truncate',
        'operator_guard_truncate', 34, :'operator_when'),
    ('reference_discharge_deliveries',
        'trg_reference_discharge_deliveries_operator_guard_insert',
        'operator_guard_reference_discharge_row', 7, :'operator_when'),
    ('reference_discharge_deliveries',
        'trg_reference_discharge_deliveries_operator_guard_truncate',
        'operator_guard_truncate', 34, :'operator_when'),
    ('gauge_locations', 'trg_gauge_locations_operator_guard_insert',
        'operator_guard_gauge_location_row', 7, :'operator_when'),
    ('gauge_locations', 'trg_gauge_locations_operator_guard_update',
        'operator_guard_gauge_location_row', 19, :'operator_when'),
    ('gauge_locations', 'trg_gauge_locations_operator_guard_truncate',
        'operator_guard_truncate', 34, :'operator_when'),
    ('gauge_zero_points', 'trg_gauge_zero_points_operator_guard_insert',
        'operator_guard_gauge_zero_point_row', 7, :'operator_when'),
    ('gauge_zero_points', 'trg_gauge_zero_points_operator_guard_update',
        'operator_guard_gauge_zero_point_row', 19, :'operator_when'),
    ('gauge_zero_points', 'trg_gauge_zero_points_operator_guard_truncate',
        'operator_guard_truncate', 34, :'operator_when')
) AS expected(rel, trigger_name, function_name, trigger_type, predicate)
JOIN pg_catalog.pg_trigger t
    ON t.tgname = expected.trigger_name
   AND t.tgrelid = to_regclass('public.' || expected.rel)
   AND NOT t.tgisinternal
   AND t.tgenabled IN ('O', 'A')
   AND substring(pg_catalog.pg_get_triggerdef(t.oid)
       FROM ' WHEN (.*) EXECUTE FUNCTION ')
       = expected.predicate
   AND t.tgtype = expected.trigger_type
JOIN pg_catalog.pg_proc p
    ON p.oid = t.tgfoid
   AND p.pronamespace = 'public'::regnamespace
   AND p.proname = expected.function_name
   AND NOT p.prosecdef
-- The gauge rows count only while their guard function exists, so a surviving
-- gauge TRUNCATE trigger (it uses the shared function) cannot offset a missing
-- older guard.
WHERE expected.rel NOT IN ('gauge_locations', 'gauge_zero_points')
   OR to_regprocedure('public.operator_guard_gauge_zero_point_row()') IS NOT NULL
\gset

\if :operator_guard_ok
    -- SELECT on `tenants` and `stations` is what the guard's own lookups need
    -- (it runs as the invoker); the operator's reads reach every tenant's
    -- rows — the guard limits integrity, not availability or confidentiality.
    GRANT SELECT ON tenants, stations, rating_curves, observations
        TO sapphire_operator;
    GRANT INSERT ON stations TO sapphire_operator;
    GRANT INSERT, DELETE ON rating_curves TO sapphire_operator;
    GRANT INSERT, UPDATE, DELETE ON observations TO sapphire_operator;
    -- INSERT only: no SELECT, no UPDATE/DELETE (the append-only trigger of
    -- migration 0046 applies). The sequence privilege is what the INSERT needs
    -- to draw its key; the store drops the implicit RETURNING.
    GRANT INSERT ON audit_log TO sapphire_operator;
    GRANT USAGE ON SEQUENCE audit_log_id_seq TO sapphire_operator;
    -- Plan 545 M0: manual staff-gauge stage import. The column UPDATE is the
    -- supersede marker only; stage values and identity columns are immutable.
    DO $$ BEGIN
        IF to_regclass('public.manual_stage_readings') IS NOT NULL THEN
            GRANT SELECT, INSERT ON public.manual_stage_readings TO sapphire_operator;
            GRANT UPDATE (superseded_at, superseded_by_delivery_id)
                ON public.manual_stage_readings TO sapphire_operator;
        END IF;
    END $$;
    -- Plan 545 M1: level-correction records (add and end only). The column UPDATE
    -- is the end marker; every other column is immutable. The overlap check and
    -- the station lock need only the SELECT and the trigger; the table has no
    -- sequence (uuid key).
    DO $$ BEGIN
        IF to_regclass('public.level_corrections') IS NOT NULL THEN
            GRANT SELECT, INSERT ON public.level_corrections TO sapphire_operator;
            GRANT UPDATE (valid_to, ended_by, ended_at, end_reason)
                ON public.level_corrections TO sapphire_operator;
        END IF;
    END $$;
    -- Plan 545 M0b: CHWRR daily discharge reference. INSERT and the SELECT the
    -- importer's comparison needs; no UPDATE or DELETE (insert-only table).
    DO $$ BEGIN
        IF to_regclass('public.reference_daily_discharge') IS NOT NULL THEN
            GRANT SELECT, INSERT ON public.reference_daily_discharge
                TO sapphire_operator;
            GRANT SELECT, INSERT ON public.reference_discharge_deliveries
                TO sapphire_operator;
        END IF;
    END $$;
    -- Gauge-link plan M2a: zero points and the location row they hang on (insert
    -- and update of zero points only; no DELETE, TRUNCATE, or UPDATE on locations).
    -- Guarded by the migration 0111 guard function, as the count above.
    DO $$ BEGIN
        IF to_regclass('public.gauge_zero_points') IS NOT NULL
           AND to_regprocedure('public.operator_guard_gauge_zero_point_row()')
               IS NOT NULL THEN
            GRANT SELECT, INSERT ON public.gauge_locations TO sapphire_operator;
            GRANT SELECT, INSERT, UPDATE ON public.gauge_zero_points
                TO sapphire_operator;
        END IF;
    END $$;
\else
    DO $$
    BEGIN
        RAISE WARNING 'sapphire_operator: a guard trigger from migration 0067 is '
            'missing or not enabled — the role is granted NO table privileges';
    END $$;
\endif

\if :{?operator_password}
    ALTER ROLE sapphire_operator LOGIN PASSWORD :'operator_password';
\else
    ALTER ROLE sapphire_operator NOLOGIN;
\endif

-- ── sapphire_correction_writer: OWN CONVERGENCE BLOCK (Stage 2 M2-write) ────
-- The login the API's level-correction write routes use. It is a LOGIN role
-- (not SET ROLE) because migration 0104/0112's guards test session_user. It is
-- ALWAYS NOLOGIN with no password unless `-v correction_writer_password` is
-- passed (bootstrap-roles.sh sets it only when the opt-in overlay
-- docker-compose.correction-writer.yml mounts the secret; sign-in plan R5). With
-- the role NOLOGIN the API has no writer pool and the write routes answer 404.
-- Its grants are issued only while `operator_guard_ok` holds, so a drifted guard
-- leaves it with no table privilege. `DROP OWNED` is the REVOKE-all baseline.
SELECT 'CREATE ROLE sapphire_correction_writer NOLOGIN NOSUPERUSER NOCREATEDB '
       'NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS'
WHERE NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_correction_writer'
)
\gexec
ALTER ROLE sapphire_correction_writer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
    NOINHERIT NOREPLICATION NOBYPASSRLS CONNECTION LIMIT -1 VALID UNTIL 'infinity';
ALTER ROLE sapphire_correction_writer RESET ALL;
ALTER ROLE sapphire_correction_writer IN DATABASE sapphire RESET ALL;
SELECT format('REVOKE %I FROM sapphire_correction_writer', granted.rolname)
FROM pg_catalog.pg_auth_members am
JOIN pg_catalog.pg_roles granted ON granted.oid = am.roleid
JOIN pg_catalog.pg_roles member ON member.oid = am.member
WHERE member.rolname = 'sapphire_correction_writer'
\gexec
DO $$
DECLARE
    owned_objects integer;
BEGIN
    SELECT count(*) INTO owned_objects
    FROM pg_catalog.pg_shdepend sd
    JOIN pg_catalog.pg_roles r ON r.oid = sd.refobjid
    LEFT JOIN pg_catalog.pg_database d
        ON d.datname = pg_catalog.current_database() AND d.oid = sd.dbid
    LEFT JOIN LATERAL (
        SELECT i.schema
        FROM pg_catalog.pg_identify_object(sd.classid, sd.objid, sd.objsubid) i
        WHERE d.oid IS NOT NULL
    ) o ON true
    WHERE r.rolname = 'sapphire_correction_writer' AND sd.deptype = 'o'
      AND NOT COALESCE(o.schema ~ '^pg_(toast_)?temp_', false);
    IF owned_objects > 0 THEN
        RAISE EXCEPTION 'sapphire_correction_writer owns % object(s)', owned_objects;
    END IF;
END $$;
SET lock_timeout = '10s';
DROP OWNED BY sapphire_correction_writer;
RESET lock_timeout;
SELECT format('REVOKE sapphire_correction_writer FROM %I', member.rolname)
FROM pg_catalog.pg_auth_members am
JOIN pg_catalog.pg_roles granted ON granted.oid = am.roleid
JOIN pg_catalog.pg_roles member ON member.oid = am.member
WHERE granted.rolname = 'sapphire_correction_writer'
\gexec
GRANT CONNECT ON DATABASE sapphire TO sapphire_correction_writer;
GRANT USAGE ON SCHEMA public TO sapphire_correction_writer;

\if :operator_guard_ok
    -- SELECT on tenants and stations is what the guard's own tenant lookup needs
    -- (it runs as the invoker). The audit append needs INSERT and the sequence.
    GRANT SELECT ON tenants, stations TO sapphire_correction_writer;
    GRANT INSERT ON audit_log TO sapphire_correction_writer;
    GRANT USAGE ON SEQUENCE audit_log_id_seq TO sapphire_correction_writer;
    DO $$ BEGIN
        IF to_regclass('public.level_corrections') IS NOT NULL THEN
            -- SELECT on manual_stage_readings is the conflict check; add and
            -- end only on level_corrections (the column UPDATE is the end marker).
            GRANT SELECT ON public.manual_stage_readings
                TO sapphire_correction_writer;
            GRANT SELECT, INSERT ON public.level_corrections
                TO sapphire_correction_writer;
            GRANT UPDATE (valid_to, ended_by, ended_at, end_reason)
                ON public.level_corrections TO sapphire_correction_writer;
        END IF;
    END $$;
\else
    DO $$
    BEGIN
        RAISE WARNING 'sapphire_correction_writer: a guard trigger is missing, not '
            'enabled or carries the wrong predicate: the role is granted NO table '
            'privileges';
    END $$;
\endif

\if :{?correction_writer_password}
    ALTER ROLE sapphire_correction_writer LOGIN PASSWORD :'correction_writer_password';
\else
    ALTER ROLE sapphire_correction_writer NOLOGIN PASSWORD NULL;
\endif

-- Plan 545 M0: restricted manual stage is excluded from the blanket SELECT above;
-- only the API (the M3 diagnose path) reads it. The worker role has no access.
DO $$ BEGIN
    IF to_regclass('public.manual_stage_readings') IS NOT NULL THEN
        GRANT SELECT ON public.manual_stage_readings TO sapphire_api;
    END IF;
END $$;

-- Plan 545 M1: level corrections carry free-text reasons and names, so they are
-- excluded from the blanket SELECT too; only the API reads them (the worker has no
-- reader until Stage 2 grants one).
DO $$ BEGIN
    IF to_regclass('public.level_corrections') IS NOT NULL THEN
        GRANT SELECT ON public.level_corrections TO sapphire_api;
    END IF;
END $$;

-- Plan 545 M0b: the CHWRR daily-discharge reference is restricted DHM data and is
-- excluded from the blanket SELECT. Only the API (the M3 diagnose path) reads it;
-- the worker role, and so training, QC and forecasting, has no access.
DO $$ BEGIN
    IF to_regclass('public.reference_daily_discharge') IS NOT NULL THEN
        GRANT SELECT ON public.reference_daily_discharge TO sapphire_api;
        GRANT SELECT ON public.reference_discharge_deliveries TO sapphire_api;
    END IF;
END $$;

-- Minimal invoker guard reads only; no activation or protected-content grants.
GRANT SELECT (tenant_id, state) ON provisional_discharge_permissions
    TO sapphire_api, sapphire_worker;


-- BAFU D1 build only. No LOGIN/credential/activation is provisioned for maintenance.
SELECT 'CREATE ROLE sapphire_bafu_maintenance NOLOGIN NOSUPERUSER NOCREATEDB '
       'NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles
                  WHERE rolname = 'sapphire_bafu_maintenance')
\gexec
ALTER ROLE sapphire_bafu_maintenance NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
    NOINHERIT NOREPLICATION NOBYPASSRLS;
ALTER ROLE sapphire_bafu_maintenance RESET ALL;
ALTER ROLE sapphire_bafu_maintenance IN DATABASE sapphire RESET ALL;
SELECT format('REVOKE %I FROM sapphire_bafu_maintenance', granted.rolname)
FROM pg_catalog.pg_auth_members am
JOIN pg_catalog.pg_roles granted ON granted.oid = am.roleid
JOIN pg_catalog.pg_roles member ON member.oid = am.member
WHERE member.rolname = 'sapphire_bafu_maintenance'
\gexec
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_shdepend d JOIN pg_catalog.pg_roles r
        ON r.oid = d.refobjid WHERE r.rolname = 'sapphire_bafu_maintenance'
        AND d.deptype = 'o') THEN
        RAISE EXCEPTION 'sapphire_bafu_maintenance owns objects';
    END IF;
END $$;
DROP OWNED BY sapphire_bafu_maintenance;
GRANT CONNECT ON DATABASE sapphire TO sapphire_bafu_maintenance;
GRANT USAGE ON SCHEMA public TO sapphire_bafu_maintenance;
GRANT SELECT ON stations, bafu_unit_write_scopes, bafu_unit_read_holds,
    bafu_unit_hold_releases TO sapphire_bafu_maintenance;
GRANT INSERT (id, tenant_id, station_id, network, gauge_code, lindas_kind,
    parameter, source, starts_at, ends_at, registry_sha256, approval_sha256)
    ON bafu_unit_write_scopes TO sapphire_bafu_maintenance;
GRANT INSERT (id, tenant_id, station_id, parameter, source, starts_at, ends_at,
    reason, origin, approval_sha256, registry_sha256)
    ON bafu_unit_read_holds TO sapphire_bafu_maintenance;
GRANT INSERT (id, hold_id, starts_at, ends_at, approval_sha256)
    ON bafu_unit_hold_releases TO sapphire_bafu_maintenance;

-- Default owner-rights security-barrier views, owned by the migration principal.
-- Runtime roles cannot CREATE/replace views or read the underlying private JSON.
GRANT SELECT ON bafu_unit_batch_admissions, bafu_unit_event_reconciliation,
    bafu_unit_receipt_reconciliation, bafu_unit_write_scopes TO sapphire_worker;
GRANT INSERT (batch_id, disposition, tenant_id, station_id, gauge_code,
    lindas_kind, received_at, registry_version, registry_sha256, input_digest)
    ON bafu_unit_batch_admissions TO sapphire_worker;
GRANT INSERT (batch_id, input_digest, result_digest, result)
    ON bafu_unit_batch_receipts TO sapphire_worker;
GRANT INSERT (batch_id, tenant_id, station_id, measurement_time, parameter, source,
    outcome, fingerprint, observation_id, canonical_value, value_state_sha256,
    capture, before_state, after_state, reason) ON bafu_unit_events TO sapphire_worker;
GRANT SELECT (event_id) ON bafu_unit_events TO sapphire_worker;
GRANT USAGE ON SEQUENCE bafu_unit_batch_admissions_sequence_seq,
    bafu_unit_events_event_id_seq TO sapphire_worker;
GRANT INSERT (id, tenant_id, station_id, starts_at, ends_at, reason, origin,
    event_id, registry_sha256) ON bafu_unit_read_holds TO sapphire_worker;
GRANT SELECT (id, station_id, parameter, source, starts_at, ends_at)
    ON bafu_unit_read_holds TO sapphire_api, sapphire_worker;
GRANT SELECT (id, hold_id, starts_at, ends_at)
    ON bafu_unit_hold_releases TO sapphire_api, sapphire_worker;

-- Safe current disposition only; no raw unit journal access.
GRANT EXECUTE ON FUNCTION public.observation_qc_compare_and_set
    (uuid, text, text, text, jsonb, text) TO sapphire_worker;
GRANT SELECT ON bafu_unit_observation_read_state
    TO sapphire_api, sapphire_worker;
\if :operator_guard_ok
    GRANT SELECT ON bafu_unit_observation_read_state TO sapphire_operator;
    GRANT EXECUTE ON FUNCTION public.observation_qc_lock(uuid, text)
        TO sapphire_operator;
\endif

-- Bounded QC: safe markers only, and invoker-rights execution. No raw reads.
GRANT SELECT ON observation_qc_boundaries TO sapphire_worker;
GRANT EXECUTE ON FUNCTION public.observation_qc_window
    (uuid, text, timestamptz, timestamptz, text) TO sapphire_worker;
GRANT EXECUTE ON FUNCTION public.observation_qc_batch_compare_and_set
    (uuid, text, timestamptz, timestamptz, text, text, jsonb) TO sapphire_worker;
GRANT EXECUTE ON FUNCTION public.observation_qc_lock(uuid, text)
    TO sapphire_worker, sapphire_bafu_maintenance;

-- Mutable operational weather is worker-only; repeat bootstrap removes old grants.
REVOKE ALL ON public.operational_weather_cache FROM PUBLIC, sapphire_api;
REVOKE DELETE, TRUNCATE, REFERENCES, TRIGGER ON public.operational_weather_cache
    FROM sapphire_worker;
GRANT SELECT, INSERT, UPDATE ON public.operational_weather_cache TO sapphire_worker;

-- ── Local human sign-in M2 (R3): Keycloak role + database, PUBLIC CONNECT ─────
-- Optional: provisioned only when bootstrap-roles.sh passes -v keycloak_password
-- (the overlay docker-compose.keycloak.yml mounts the secret). A host without the
-- overlay provisions nothing and never fails here.
\if :{?keycloak_password}
    SELECT format('ALTER ROLE keycloak PASSWORD %L', :'keycloak_password')
    WHERE EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'keycloak')
    UNION ALL
    SELECT format(
        'CREATE ROLE keycloak LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
        'NOINHERIT NOREPLICATION PASSWORD %L',
        :'keycloak_password'
    )
    WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'keycloak')
    \gexec
    -- Converge a pre-existing role (in-place upgrade) to the same attributes.
    ALTER ROLE keycloak LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
        NOREPLICATION NOBYPASSRLS;
    -- CREATE DATABASE cannot run in a DO block or a transaction: \gexec.
    SELECT 'CREATE DATABASE keycloak OWNER keycloak'
    WHERE NOT EXISTS (SELECT 1 FROM pg_catalog.pg_database WHERE datname = 'keycloak')
    \gexec
    ALTER DATABASE keycloak OWNER TO keycloak;
    REVOKE CONNECT ON DATABASE keycloak FROM PUBLIC;
    GRANT CONNECT ON DATABASE keycloak TO keycloak;
    -- The general backup role must NOT reach it (owner 2026-12-14): converge an in-place upgrade.
    REVOKE CONNECT ON DATABASE keycloak FROM sapphire_backup;
\endif

-- Dedicated read-only login for the keycloak dump (own secret, optional, overlay-only).
-- It needs the keycloak database (above), so it is provisioned only when both secrets exist.
\if :{?keycloak_password}
\if :{?keycloak_backup_password}
    SELECT format('ALTER ROLE sapphire_keycloak_backup PASSWORD %L', :'keycloak_backup_password')
    WHERE EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_keycloak_backup')
    UNION ALL
    SELECT format(
        'CREATE ROLE sapphire_keycloak_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
        'INHERIT NOREPLICATION PASSWORD %L',
        :'keycloak_backup_password'
    )
    WHERE NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_keycloak_backup'
    )
    \gexec
    ALTER ROLE sapphire_keycloak_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT
        NOREPLICATION NOBYPASSRLS;
    GRANT pg_read_all_data TO sapphire_keycloak_backup;
    GRANT CONNECT ON DATABASE keycloak TO sapphire_keycloak_backup;
\endif
\endif

-- PUBLIC keeps CONNECT by default, so `REVOKE ... FROM keycloak` alone would do nothing:
-- revoke it from PUBLIC and keep explicit grants for every role that uses `sapphire`
-- (the owner is a superuser and needs none). UNCONDITIONAL, on every host. Kept at the
-- END of the file so each role's own `GRANT CONNECT` above has already run (no window
-- in which a role loses access mid-bootstrap). The all-roles matrix test
-- (tests/integration/db/test_sapphire_connect_matrix.py) is the safety net.
REVOKE CONNECT ON DATABASE sapphire FROM PUBLIC;
GRANT CONNECT ON DATABASE sapphire TO sapphire_api, sapphire_worker, sapphire_backup,
    sapphire_operator, sapphire_correction_writer, sapphire_publication_health,
    sapphire_bafu_maintenance;
