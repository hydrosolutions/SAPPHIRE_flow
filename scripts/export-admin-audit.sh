#!/bin/bash
# scripts/export-admin-audit.sh — hourly off-host export of the Administrator
# audit rows (plan 2026-12-16-administrator-permission, A3). Recovery point:
# up to ONE HOUR of in-app revokes, disables, ended corrections and withdrawals
# can be lost. Run from cron on the host, from the compose directory:
#   7 * * * * cd /path/to/SAPPHIRE_flow && AUDIT_EXPORT_DEST=user@backuphost:/path scripts/export-admin-audit.sh
# AUDIT_EXPORT_DEST (required) is an rsync destination on ANOTHER machine; keep it
# in the host environment, never in the repo. COMPOSE_ARGS adds the host's -f files.
# Runs in the backup worker container: the only one whose login (sapphire_backup)
# can READ audit_log. Exits non-zero (cron mails it) if the export or the copy fails.
set -euo pipefail

DEST="${AUDIT_EXPORT_DEST:?AUDIT_EXPORT_DEST is required (rsync destination off this host)}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT
FILE="${WORK}/admin_audit_${STAMP}.jsonl"

# shellcheck disable=SC2086
docker compose ${COMPOSE_ARGS:-} exec -T prefect-worker-backup \
    python -m sapphire_flow.cli.export_admin_audit > "${FILE}"
chmod 600 "${FILE}"
rsync -a "${FILE}" "${DEST%/}/"
echo "exported $(wc -l < "${FILE}") audit rows to ${DEST%/}/admin_audit_${STAMP}.jsonl"
