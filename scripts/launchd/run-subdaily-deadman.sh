#!/bin/bash
# run-subdaily-deadman.sh — hourly launchd wrapper for the Plan 805 B2 dead-man
# check of the sub-daily shadow runner. Runs on the HOST python (uv ad-hoc
# httpx + polars), not in docker. Pings the off-box Healthchecks URL from
# ~/SAPPHIRE_flow/secrets/subdaily_deadman_url when healthy, `<url>/fail` when
# not; no URL file = log only. The URL is never logged.
# The script is copied to ~/shadow_work (never `git` in ~/SAPPHIRE_flow).
# Runbook: docs/operations/subdaily-shadow-runbook.md
set -uo pipefail
export PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH}"

HOME_DIR="${SHADOW_HOME:-/Users/sapphire}"
WORK="${SHADOW_WORK:-${HOME_DIR}/shadow_work}"
OUT="${SHADOW_OUT:-${HOME_DIR}/subdaily_shadow}"
URL_FILE="${SHADOW_DEADMAN_URL_FILE:-${HOME_DIR}/SAPPHIRE_flow/secrets/subdaily_deadman_url}"
UV="${UV_CMD:-${HOME_DIR}/.local/bin/uv}"

"${UV}" run --no-project --with httpx --with polars \
    python "${WORK}/subdaily_shadow_deadman.py" --out "${OUT}" --url-file "${URL_FILE}"
