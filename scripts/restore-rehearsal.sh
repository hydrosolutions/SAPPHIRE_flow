#!/bin/bash
# scripts/restore-rehearsal.sh — Plan 162 T5. Restores a pg_dump into a
# disposable, EPHEMERAL Postgres container (no named volume — a mistaken
# argument can never point this at a real volume on the host) and asserts
# on CONTENT, not merely on pg_restore's exit code. See
# docs/plans/162-robust-database-backup.md "T5 — rehearse the restore".
#
# Usage: scripts/restore-rehearsal.sh <dump-path>
set -uo pipefail

DUMP_PATH="${1:?usage: restore-rehearsal.sh <dump-path>}"
if [[ ! -f "${DUMP_PATH}" ]]; then
    echo "FAIL: dump not found: ${DUMP_PATH}" >&2
    exit 1
fi

DOCKER="${DOCKER_CMD:-docker}"
# Same pin as docker-compose.yml/ci.yml — the owner's decision (2026-08-18,
# Plan 162 T5 restore-path fix, item 1), NOT the vendor swap an earlier round
# of this fix made. That round moved this to `imresamu/postgis` because
# `postgis/postgis:16-3.4` is linux/amd64 ONLY (verified via `docker buildx
# imagetools inspect`: postgis/postgis has never published an arm64 build for
# ANY 16-3.4 tag), so every rehearsal run on the arm64 mac-mini fell back to
# emulation. The owner chose to keep the already-vetted, compose-pinned
# vendor and accept that emulation instead: it costs speed only, DHM/AWS are
# x86 where this image is native, and this container's whole job is to hold
# a fully-restored production dump — every tenant's access-token hashes
# included — so a second, less-audited vendor namespace is not worth it just
# to buy native arm64 here. `RESTORE_IMAGE` still overrides for anyone who
# wants a native-arm64 image locally. Still digest-pinned per repo policy
# (docs/standards/security.md:554).
IMAGE="${RESTORE_IMAGE:-postgis/postgis:16-3.4@sha256:44126d872ac91993766c341e369c539e8196614321765d36a6f1bab0419a5fa5}"
CONTAINER="${RESTORE_CONTAINER_NAME:-sapphire-restore-rehearsal-$$}"
# Never the image's default 'postgres' database: the PostGIS image
# pre-initialises tiger/tiger_data/topology there, so a restore into it dies
# on `ERROR: schema "tiger" already exists`. Always createdb a fresh one.
DB_NAME="${RESTORE_DB_NAME:-rehearsal}"
WAIT_ATTEMPTS="${RESTORE_WAIT_ATTEMPTS:-60}"
WAIT_INTERVAL="${RESTORE_WAIT_INTERVAL:-1}"

# Docker writes the newly created ID before starting it. A private cidfile
# also lets the EXIT trap recover ownership if run is interrupted.
CID_DIR="$(mktemp -d "${TMPDIR:-/tmp}/sapphire-restore.XXXXXXXX")" || exit 1
CID_FILE="${CID_DIR}/container.cid"
CONTAINER_ID=""
PASS=0
CHECKS_DONE=""

read_owned_container() {
    [[ -f "${CID_FILE}" ]] || return 1
    CONTAINER_ID="$(cat "${CID_FILE}")" || return 1
    [[ "${CONTAINER_ID}" =~ ^[0-9a-f]{64}$ ]]
}

cleanup() {
    local status=$?
    if ! read_owned_container; then
        echo "FAIL: container ownership uncertain; no resource removed; inspect ${CID_FILE}" >&2
        exit 1
    fi
    # -v removes this container's anonymous volumes, never named volumes.
    if ! "${DOCKER}" rm -f -v "${CONTAINER_ID}" >/dev/null 2>&1; then
        echo "FAIL: teardown failed — owned container ${CONTAINER_ID} or its anonymous volumes may remain; ownership record: ${CID_FILE}" >&2
        exit 1
    fi
    rm -f "${CID_FILE}"
    rmdir "${CID_DIR}"
    if [[ "${PASS}" -eq 1 && "${status}" -eq 0 ]]; then
        echo "PASS: restore rehearsal succeeded (${CHECKS_DONE})"
    fi
    return "${status}"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

fail() {
    echo "FAIL: $1" >&2
    exit 1
}

psql_exec() {
    # $2, if given, is the target database; defaults to postgres (used only
    # by the readiness probe below, before DB_NAME exists).
    "${DOCKER}" exec "${CONTAINER_ID}" psql -U postgres -d "${2:-postgres}" \
        -v ON_ERROR_STOP=1 -tAc "$1"
}

# --- launch: ephemeral container, no named volume, no network. This
# container's whole job is to hold a fully-restored, decrypted dump,
# including access_tokens (token hashes, tenant_id, scopes) across every
# tenant. --network none closes any container-initiated exfiltration path
# regardless of how much the image is trusted — belt-and-braces alongside the
# already-vetted `postgis/postgis` pin above, not a substitute for it: nothing
# needs container-initiated network access, since every interaction below is
# `docker exec`/`docker cp` from the host. ---------------------------------
"${DOCKER}" run -d --network none --name "${CONTAINER}" --cidfile "${CID_FILE}" \
    -e POSTGRES_PASSWORD=rehearsal \
    "${IMAGE}" >/dev/null || fail "docker run failed"
read_owned_container || fail "container ownership could not be established"

# --- wait for the FINAL server, not the temp init server. The official
# entrypoint starts a temp server, runs init scripts, stops it, then starts
# the real one — pg_isready alone can succeed against the temp server. -----
ready=0
for ((i = 0; i < WAIT_ATTEMPTS; i++)); do
    if "${DOCKER}" logs "${CONTAINER_ID}" 2>&1 | grep -q "PostgreSQL init process complete" \
        && "${DOCKER}" exec "${CONTAINER_ID}" pg_isready -U postgres >/dev/null 2>&1 \
        && psql_exec "SELECT 1" >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep "${WAIT_INTERVAL}"
done
[[ "${ready}" -eq 1 ]] || fail "final Postgres server never became ready"

# --- copy only the selected dump file in; never bind-mount its directory. --
"${DOCKER}" cp "${DUMP_PATH}" "${CONTAINER_ID}:/tmp/restore.dump" >/dev/null 2>&1 \
    || fail "docker cp failed"

# --- createdb: a FRESH database, never the image's pre-populated default.
# `--` unambiguously ends option parsing so DB_NAME can never be swallowed
# as an option value or an option can never masquerade as the db name —
# the same defence-in-depth reasoning as pg_restore's explicit -d below.
# Stderr is captured (not discarded) for the same reason as pg_restore's
# below: a swallowed diagnostic hides the real failure reason. -------------
createdb_err="$("${DOCKER}" exec "${CONTAINER_ID}" createdb -U postgres -- "${DB_NAME}" 2>&1 1>/dev/null)"
createdb_status=$?
if [[ "${createdb_status}" -ne 0 ]]; then
    fail "createdb '${DB_NAME}' failed (exit ${createdb_status}): $(printf '%s' "${createdb_err}" | head -n 20)"
fi

# --- restore into that fresh database. --no-owner --no-acl because pg_dump
# does NOT back up cluster roles, but the dump is full of OWNER TO / ACL
# statements referencing them — without these flags a fresh cluster dies on
# `ERROR: role "sapphire" does not exist`. Roles are recreated afterwards by
# bootstrap-roles.sh, not by this rehearsal. -------------------------------
pg_restore_err="$("${DOCKER}" exec "${CONTAINER_ID}" pg_restore --single-transaction \
    --exit-on-error --no-owner --no-acl -U postgres -d "${DB_NAME}" \
    /tmp/restore.dump 2>&1 1>/dev/null)"
pg_restore_status=$?
if [[ "${pg_restore_status}" -ne 0 ]]; then
    fail "pg_restore failed (exit ${pg_restore_status}): $(printf '%s' "${pg_restore_err}" | head -n 20)"
fi

# --- content assertions: pg_restore exit 0 alone proves nothing. -----------
# The sequence check below deliberately targets pipeline_health, NOT
# access_tokens: migration 0047 gives access_tokens.id a UUID primary key
# (no sequence at all), so `access_tokens_id_seq` never exists — an earlier
# version of this check would have failed after every genuinely successful
# restore, and a vacuous test fake (inventing the sequence in the mock)
# hid that for a full review round. Exactly two tables in this schema use
# `BIGINT ... autoincrement=True` — audit_log (migration 0045) and
# pipeline_health (migration 0001) — and pipeline_health is the pair
# checked here because it is guaranteed non-empty in any real dump (the
# forecast/BAFU flows write health records continuously; audit_log may be
# sparse). ------------------------------------------------------------------
CHECKS_DONE="access_tokens row count, alembic_version, pipeline_health_id_seq"

count="$(psql_exec "SELECT count(*) FROM access_tokens" "${DB_NAME}")" \
    || fail "access_tokens query failed (table missing from restore?)"
[[ "${count}" =~ ^[0-9]+$ ]] || fail "access_tokens row count unreadable: '${count}'"
# Before Plan 341's human/API-key publication path, a Nepal test database may
# have no access tokens yet. In Plan 340's evidence mode, the content chain
# checked below is the non-empty restore proof instead.
if [[ -z "${SAPPHIRE_EVIDENCE_FORECAST_ID:-}" ]]; then
    [[ "${count}" -gt 0 ]] || fail "access_tokens has zero rows after restore"
fi

version="$(psql_exec "SELECT version_num FROM alembic_version" "${DB_NAME}")" \
    || fail "alembic_version query failed"
[[ -n "${version}" ]] || fail "alembic_version is empty"

# Guard: verify the relation exists BEFORE querying it. This is the fix for
# the exact class of bug that shipped once already (access_tokens_id_seq
# was queried directly for a full review round despite never existing) — a
# missing relation must fail loudly and name itself, never masquerade as
# some other query error.
seq_regclass="$(psql_exec "SELECT to_regclass('pipeline_health_id_seq')" "${DB_NAME}")" \
    || fail "pipeline_health_id_seq existence check query failed"
[[ -n "${seq_regclass}" ]] || fail "pipeline_health_id_seq does not exist (to_regclass returned null) — cannot run the sequence-collision check"

# SQL computes the next value, and every field is emitted as an INTEGER.
#
# This is deliberate. An earlier revision selected `last_value || '|' ||
# is_called` and branched in bash on `is_called == "t"` — which is wrong
# against a real database, and the live run on the mac-mini proved it:
# Postgres renders a boolean as `t` only when psql DISPLAYS a boolean
# column; casting it to text (which `||` does implicitly) yields `true`.
# Verified on the production database:
#
#     SELECT true          ->  t        (psql display form)
#     SELECT true::text    ->  true     (what `||` actually produces)
#     the script's query   ->  1362|true
#
# So the bash comparison never matched, next_val was computed as last_value
# instead of last_value + 1, and a perfectly healthy sequence (last_value ==
# max_id after the `setval(max, true)` every good dump restores) was
# reported as a collision. That is a FALSE POSITIVE on every healthy
# backup — a rehearsal that always fails is worse than no rehearsal.
#
# The unit-test fakes emitted `t`/`f`, copying psql's display form rather
# than what the real query returns, so the suite stayed green throughout.
# Emitting integers removes the rendering question from the shell entirely:
# there is no display-vs-cast ambiguity for `1` and `0`.
#
# next_val semantics: when is_called is true, nextval() already handed out
# last_value, so the next call emits last_value + 1; when false, the next
# call emits last_value verbatim.
seq="$(psql_exec "SELECT (CASE WHEN is_called THEN last_value + 1 ELSE last_value END) || '|' || last_value || '|' || is_called::int FROM pipeline_health_id_seq" "${DB_NAME}")" \
    || fail "pipeline_health_id_seq query failed"
IFS='|' read -r next_val last_value is_called_int <<< "${seq}"
[[ "${next_val}" =~ ^[0-9]+$ && "${last_value}" =~ ^[0-9]+$ && "${is_called_int}" =~ ^[01]$ ]] \
    || fail "pipeline_health_id_seq returned an unparseable row: '${seq}' (expected next|last|0-or-1)"
max_id="$(psql_exec "SELECT coalesce(max(id), 0) FROM pipeline_health" "${DB_NAME}")" \
    || fail "pipeline_health max(id) query failed"
[[ "${max_id}" =~ ^[0-9]+$ ]] || fail "pipeline_health max(id) unreadable: '${max_id}'"
# `-le`, not `-eq`. A sequence that was never advanced is the single most
# common real restore defect, and an equality-only predicate exempts it
# entirely: with the sequence at 1 and rows up to 5, next_val=1 != 5 passes,
# yet the first insert after recovery emits id=1 and dies on a duplicate
# key. Any next_val at or below MAX(id) means the sequence will hand out
# already-taken ids, so the restore is not usable. Legitimate cases are
# unaffected: a healthy dump restores `setval(max_id, true)` -> next_val =
# max_id + 1, and an empty table has max_id = 0 (coalesce) < next_val = 1.
if [[ "${next_val}" -le "${max_id}" ]]; then
    fail "pipeline_health_id_seq: next nextval() (${next_val}) is at or below MAX(pipeline_health.id) == ${max_id} — the next insert would collide on the primary key (last_value=${last_value}, is_called=${is_called_int})"
fi

# Plausibility only — the restore container cannot reach production
# Postgres (backend-only), and comparing against a live source that has
# moved on is semantically wrong for a historical dump anyway.
echo "note: no source-database comparison — content assertions plus alembic_version only" >&2

verify_evidence_chain() {
    local evidence_id="$1" expected_manifest="$2" expected_snapshot="$3"
    local expected_artifact="$4" expected_values="$5" expected_image="$6"
    local evidence_row got_manifest got_snapshot got_snapshot_bytes
    local got_artifact got_artifact_bytes got_image output_count got_values
    [[ "${evidence_id}" =~ ^[0-9a-f-]{36}$ \
        && "${expected_manifest}" =~ ^[0-9a-f]{64}$ \
        && "${expected_snapshot}" =~ ^[0-9a-f]{64}$ \
        && ( "${expected_artifact}" == "-" || "${expected_artifact}" =~ ^[0-9a-f]{64}$ ) \
        && "${expected_values}" =~ ^[0-9a-f]{64}$ \
        && "${expected_image}" =~ ^sha256:[0-9a-f]{64}$ ]] \
        || fail "invalid evidence restore-check identifier or digest for ${evidence_id}"
    evidence_row="$(psql_exec "
        SELECT encode(sha256(convert_to(e.manifest_json, 'UTF8')), 'hex')
            || '|' || e.snapshot_sha256
            || '|' || encode(sha256(s.payload), 'hex')
            || '|' || coalesce(e.artifact_sha256, '-')
            || '|' || coalesce(encode(sha256(a.payload), 'hex'), '-')
        || '|' || (e.manifest_json::jsonb ->> 'runtime_image_digest')
        || '|' || (SELECT count(*) FROM forecast_values v
                        WHERE v.forecast_id = e.forecast_id)
        || '|' || (SELECT encode(sha256(convert_to(
                         COALESCE(jsonb_agg(jsonb_build_array(v.id, v.issued_at,
                           v.valid_time, v.lead_time_hours, v.member_id,
                           v.quantile, v.value) ORDER BY v.id)::text, '[]'),
                         'UTF8')), 'hex')
                   FROM forecast_values v WHERE v.forecast_id = e.forecast_id)
        FROM forecast_evidence e
        JOIN forecast_evidence_blobs s ON s.sha256 = e.snapshot_sha256
        LEFT JOIN forecast_evidence_blobs a ON a.sha256 = e.artifact_sha256
        JOIN forecasts f ON f.id = e.forecast_id
        WHERE e.forecast_id = '${evidence_id}'
    " "${DB_NAME}")" || fail "restored evidence chain query failed for ${evidence_id}"
    IFS='|' read -r got_manifest got_snapshot got_snapshot_bytes \
        got_artifact got_artifact_bytes got_image output_count got_values <<< "${evidence_row}"
    [[ "${got_manifest}" == "${expected_manifest}" \
        && "${got_snapshot}" == "${expected_snapshot}" \
        && "${got_snapshot_bytes}" == "${expected_snapshot}" \
        && "${got_artifact}" == "${expected_artifact}" \
        && "${got_artifact_bytes}" == "${expected_artifact}" \
        && "${got_image}" == "${expected_image}" \
        && "${output_count}" =~ ^[1-9][0-9]*$ \
        && "${got_values}" == "${expected_values}" ]] \
        || fail "restored forecast evidence/output chain does not match capture for ${evidence_id}"
}

# The nightly backup-database dump is SLIM: it carries no weather_forecasts
# and no forecast-evidence data (config/backup.py DEFAULT_EXCLUDE_TABLE_DATA).
# The restore above is still proven by the content checks, but the evidence
# chain cannot be verified on it. A slim dump is recognised by its table of
# contents having no `TABLE DATA public forecast_evidence_blobs` entry; the
# protected backup-<UUID>.dump is a full dump and always has one, so it is
# verified exactly as before. Asking for evidence verification on a slim dump
# is a loud failure, never a silent skip.
toc="$("${DOCKER}" exec "${CONTAINER_ID}" pg_restore --list /tmp/restore.dump 2>&1)" \
    || fail "pg_restore --list failed on the restored dump: $(printf '%s' "${toc}" | head -n 5)"
if ! grep -Eq '^[0-9]+; [0-9]+ [0-9]+ TABLE DATA public forecast_evidence_blobs ' <<< "${toc}"; then
    if [[ -n "${SAPPHIRE_EVIDENCE_FORECAST_ID:-}" || -n "${SAPPHIRE_PUBLICATION_EXPECTATIONS_FILE:-}" ]]; then
        fail "evidence verification was requested but this is a slim dump (no forecast_evidence_blobs data); use the protected backup-<UUID>.dump"
    fi
    echo "note: slim dump (no weather_forecasts or evidence data) — evidence chain not checked" >&2
    CHECKS_DONE="${CHECKS_DONE}, slim dump: evidence chain not applicable"
fi

# Plan 340 T2 keeps the representative sample; Plan 341 T2b checks every
# pending published ID from the exact exported snapshot used by pg_dump.
if [[ -n "${SAPPHIRE_EVIDENCE_FORECAST_ID:-}" ]]; then
    verify_evidence_chain \
        "${SAPPHIRE_EVIDENCE_FORECAST_ID}" \
        "${SAPPHIRE_EVIDENCE_CAPTURE_MANIFEST_SHA256:?}" \
        "${SAPPHIRE_EVIDENCE_SNAPSHOT_SHA256:?}" \
        "${SAPPHIRE_EVIDENCE_ARTIFACT_SHA256:?}" \
        "${SAPPHIRE_EVIDENCE_FORECAST_VALUES_SHA256:?}" \
        "${SAPPHIRE_EVIDENCE_RUNTIME_IMAGE_DIGEST:?}"
    CHECKS_DONE="${CHECKS_DONE}, forecast evidence/output/artifact/image identity"
fi

if [[ -n "${SAPPHIRE_PUBLICATION_EXPECTATIONS_FILE:-}" ]]; then
    expectations="${SAPPHIRE_PUBLICATION_EXPECTATIONS_FILE}"
    [[ -f "${expectations}" && ! -L "${expectations}" ]] \
        || fail "publication expectations file is missing or unsafe"
    expected_ids=""
    expected_decisions=""
    while IFS='|' read -r evidence_id expected_manifest expected_snapshot \
        expected_artifact expected_values expected_image decision_ids; do
        verify_evidence_chain "${evidence_id}" "${expected_manifest}" \
            "${expected_snapshot}" "${expected_artifact}" "${expected_values}" \
            "${expected_image}"
        expected_ids="${expected_ids:+${expected_ids},}${evidence_id}"
        [[ "${decision_ids}" =~ ^[0-9a-f-]{36}(,[0-9a-f-]{36})*$ ]] \
            || fail "invalid publication decision IDs for ${evidence_id}"
        expected_decisions="${expected_decisions:+${expected_decisions},}${decision_ids}"
    done < "${expectations}"
    restored_ids="$(psql_exec "
        SELECT coalesce(string_agg(id::text, ',' ORDER BY id::text), '')
        FROM (
            SELECT DISTINCT d.forecast_id AS id
            FROM forecast_publication_decisions d
            WHERE d.action = 'publish'
              AND d.preservation_at_publish = 'backup_pending'
              AND NOT EXISTS (
                  SELECT 1 FROM protected_backup_forecast_proofs p
                  WHERE p.publication_decision_id = d.id
              )
        ) pending
    " "${DB_NAME}")" || fail "restored pending-publication query failed"
    [[ "${expected_ids}" == "${restored_ids}" ]] \
        || fail "restored pending-publication IDs differ from dump snapshot"
    restored_decisions="$(psql_exec "
        SELECT coalesce(string_agg(d.id::text, ',' ORDER BY d.forecast_id::text, d.id::text), '')
        FROM forecast_publication_decisions d
        WHERE d.action = 'publish'
          AND d.preservation_at_publish = 'backup_pending'
          AND NOT EXISTS (
              SELECT 1 FROM protected_backup_forecast_proofs p
              WHERE p.publication_decision_id = d.id
          )
    " "${DB_NAME}")" || fail "restored pending-decision query failed"
    [[ "${expected_decisions}" == "${restored_decisions}" ]] \
        || fail "restored pending-publication decisions differ from dump snapshot"
    CHECKS_DONE="${CHECKS_DONE}, all pending published forecasts"
fi

PASS=1
