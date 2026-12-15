#!/bin/bash
# ensure-docker-desktop.sh — LaunchAgent wrapper that starts Docker Desktop
# when the app is not running (after a login, a crash, or an app update).
#
# Why: the stack only survives a reboot or crash if Docker Desktop itself is
# running. Its own "start at login" setting is not reliable (an update can
# reset it), and start-sapphire.sh only WAITS for Docker, it never starts it.
# Containers have `restart: unless-stopped`, so once the engine is back they
# return by themselves.
#
# Behaviour, one tick every 5 minutes (plus once at load):
#   - engine answers `docker info`        -> nothing to do
#   - engine silent, app NOT running       -> open Docker.app in the background
#   - engine silent, app running           -> log only. Do not kill or restart a
#                                             starting or hung engine; the
#                                             watchdog's health alert (Slack)
#                                             is the channel for that.
# Alerting is NOT done here: watchdog.py already posts "health check FAILED ...
# unreachable" to Slack when the API stops answering.
set -uo pipefail
export PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH}"

# shellcheck source=scripts/launchd/docker-endpoint.sh
source "$(dirname "${BASH_SOURCE[0]}")/docker-endpoint.sh"
DOCKER="${DOCKER_CMD:-${DOCKER_BIN}}"
OPEN="${OPEN_CMD:-/usr/bin/open}"
PGREP="${PGREP_CMD:-/usr/bin/pgrep}"
APP_NAME="${DOCKER_APP_NAME:-Docker}"
APP_PROCESS_PATTERN="${DOCKER_APP_PROCESS_PATTERN:-/Docker.app/Contents/MacOS/Docker Desktop}"

log() { printf '%s ensure-docker-desktop: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1"; }

if "${DOCKER}" info >/dev/null 2>&1; then
    exit 0
fi

if "${PGREP}" -f "${APP_PROCESS_PATTERN}" >/dev/null 2>&1; then
    log "engine not answering but Docker Desktop is running (starting or hung); not touching it"
    exit 0
fi

log "Docker Desktop is not running; starting it"
if "${OPEN}" -g -a "${APP_NAME}"; then
    log "start requested"
else
    log "ERROR: could not start Docker Desktop"
    exit 1
fi
