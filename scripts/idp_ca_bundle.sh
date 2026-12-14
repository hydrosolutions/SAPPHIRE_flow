#!/bin/sh
# Local human sign-in (R1): build the API's combined CA bundle.
#
# The API fetches the IdP's JWKS over HTTPS through Caddy, whose certificate comes from Caddy's
# local CA. SSL_CERT_FILE REPLACES the system bundle, so the file must hold the system CAs AND
# the proxy root. Only the public root.crt is copied out of the caddy_data volume (one file);
# the volume itself (CA and TLS private keys) is never mounted anywhere else.
#
# Run AFTER the base stack has started once (Caddy creates its CA on first load) and BEFORE
# starting the stack with docker-compose.keycloak.yml. Re-run if caddy_data is ever lost (the
# root changes; then re-trust it on the viewing computers too).
#
# Usage: scripts/idp_ca_bundle.sh [output-file]   (default ./certs/idp-ca-bundle.pem)
set -eu

OUT="${1:-certs/idp-ca-bundle.pem}"
ROOT_IN_CADDY=/data/caddy/pki/authorities/local/root.crt
WORK="${OUT}.work"

mkdir -p "$(dirname "${OUT}")"
trap 'rm -f "${WORK}.root" "${WORK}.system" "${WORK}.bundle"' EXIT

docker compose cp "caddy:${ROOT_IN_CADDY}" "${WORK}.root"
if ! openssl x509 -in "${WORK}.root" -noout -subject >/dev/null 2>&1; then
    echo "idp_ca_bundle.sh: ${ROOT_IN_CADDY} is not a certificate; has Caddy started?" >&2
    exit 1
fi
# System CAs come from the api container's own image (not `compose run`, which would need the
# bundle this script is building once the overlay is enabled).
API_CONTAINER=$(docker compose ps -a -q api | head -n 1)
if [ -z "${API_CONTAINER}" ]; then
    echo "idp_ca_bundle.sh: no api container yet; start the base stack first" >&2
    exit 1
fi
API_IMAGE=$(docker inspect --format '{{.Image}}' "${API_CONTAINER}")
docker run --rm --entrypoint cat "${API_IMAGE}" /etc/ssl/certs/ca-certificates.crt > "${WORK}.system"
cat "${WORK}.system" "${WORK}.root" > "${WORK}.bundle"
chmod 644 "${WORK}.bundle"
mv "${WORK}.bundle" "${OUT}"
cp "${WORK}.root" "${OUT%.pem}-root.crt"
echo "NOTE: the API bind-mounts this single file, so after a REBUILD recreate the api container (docker compose up -d --force-recreate api); a running container keeps the old inode."
echo "wrote ${OUT} (system CAs + proxy root) and ${OUT%.pem}-root.crt (trust this one on the viewing computer)"
echo "root fingerprint: $(openssl x509 -in "${WORK}.root" -noout -fingerprint -sha256)"
