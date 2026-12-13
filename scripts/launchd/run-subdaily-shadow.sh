#!/bin/bash
# run-subdaily-shadow.sh — launchd wrapper for the Plan 805 Track B jobs on the
# mac mini. One argument selects the job:
#   refresh  daily download of the current month's open BAFU hourly file into
#            ~/bafu_hourly_live (never ~/bafu_hourly)
#   shadow   the sub-daily shadow runner in scheduled mode (--auto): acts only
#            on the newest nominal cycle that is at least 7 h old and has no
#            heartbeat yet, so it is safe to start every 15 minutes
#
# Both run in the worker image through `docker compose run` (both overlays),
# as the operator dry runs did. The scripts are NOT in the image: the
# orchestrator copies these six files into ~/shadow_work (never `git` in
# ~/SAPPHIRE_flow): m3_core.py m3_extract_inputs.py m3_run_model.py
# subdaily_shadow_core.py subdaily_shadow_run.py bafu_hourly_live_refresh.py
#
# Deliberately NOT `-e`: the wrapper reports the job's exit code.
set -uo pipefail
export PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH}"

# shellcheck source=scripts/launchd/docker-endpoint.sh
source "$(dirname "${BASH_SOURCE[0]}")/docker-endpoint.sh"
DOCKER="${DOCKER_CMD:-${DOCKER_BIN}}"

REPO="${SHADOW_REPO:-/Users/sapphire/SAPPHIRE_flow}"
WORK="${SHADOW_WORK:-/Users/sapphire/shadow_work}"
HOME_DIR="${SHADOW_HOME:-/Users/sapphire}"

log() { printf '[run-subdaily-shadow] %s\n' "$1" >&2; }

compose_run() {
    (cd "${REPO}" && "${DOCKER}" compose -f docker-compose.yml \
        -f docker-compose.macmini.yml run --rm --no-deps -T "$@")
}

case "${1:-}" in
    refresh)
        mkdir -p "${HOME_DIR}/bafu_hourly_live"
        compose_run \
            -v "${WORK}:/m3:ro" \
            -v "${HOME_DIR}/bafu_hourly_live:/bafu_hourly_live" \
            prefect-worker python /m3/bafu_hourly_live_refresh.py \
            --out-dir /bafu_hourly_live
        ;;
    shadow)
        mkdir -p "${HOME_DIR}/subdaily_shadow"
        compose_run \
            -v "${WORK}:/m3:ro" \
            -v "${HOME_DIR}/bafu_hourly:/bafu_hourly:ro" \
            -v "${HOME_DIR}/bafu_hourly_live:/bafu_hourly_live:ro" \
            -v "${HOME_DIR}/subdaily_shadow/model:/model:ro" \
            -v "${HOME_DIR}/subdaily_shadow:/out" \
            prefect-worker python /m3/subdaily_shadow_run.py --auto \
            --out /out --hourly-dir /bafu_hourly --live-dir /bafu_hourly_live \
            --model-dir /model --wait-icon-minutes 45
        ;;
    *)
        log "usage: run-subdaily-shadow.sh refresh|shadow"
        exit 2
        ;;
esac
