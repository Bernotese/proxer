#!/usr/bin/env bash
# A complete fresh install in a Debian 13 container with systemd, from this checkout, with the web
# UI on the ports 443 and 80. It runs install/proxer-install.sh the way install/proxer.sh does and
# then checks that the service is up as its own user and answers over HTTPS.
#
#   .github/scripts/install-test.sh        needs docker; about five minutes
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
NAME="proxer-install-test-$$"
TMP="$(mktemp -d)"
cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  rm -rf "$TMP"
}
trap cleanup EXIT
# shellcheck source=.github/scripts/systemd-container.sh
source "$ROOT/.github/scripts/systemd-container.sh"

start_container "$NAME"

tar -czf "$TMP/src.tar.gz" -C "$ROOT" --exclude=.git --exclude=node_modules --exclude=.venv \
  --exclude=workspace --exclude=backend/proxer/static --exclude='__pycache__' .
docker cp "$TMP/src.tar.gz" "$NAME:/root/proxer-src.tar.gz"
docker cp "$ROOT/install/proxer-install.sh" "$NAME:/root/proxer-install.sh"

docker exec -e PROXER_SOURCE_TARBALL=/root/proxer-src.tar.gz -e PROXER_HOST_INSTALL=yes \
  -e PROXER_TLS=yes -e PROXER_HTTPS_PORT=443 -e PROXER_PORT=80 -e PROXER_BACKUP_ENCRYPT=yes \
  -e PROXER_SEED_ENDPOINT=https://192.0.2.1:8006/ -e PROXER_SEED_NODE=pve -e PROXER_SEED_POOL=proxer \
  -e PROXER_SEED_STORAGE=local-lvm -e PROXER_SEED_BRIDGE=vmbr0 \
  "$NAME" bash /root/proxer-install.sh

in_ct() { docker exec "$NAME" "$@"; }

echo
check "service state" active "$(in_ct systemctl is-active proxer.service || true)"
check "service user" proxer "$(in_ct systemctl show proxer.service -p User --value)"
check "restarts" 0 "$(in_ct systemctl show proxer.service -p NRestarts --value)"
check "capabilities" cap_net_bind_service "$(in_ct systemctl show proxer.service -p CapabilityBoundingSet --value)"
check "https://127.0.0.1/" 200 "$(in_ct curl -sk -o /dev/null -w '%{http_code}' https://127.0.0.1/)"
check "login needed for the API" 401 "$(in_ct curl -sk -o /dev/null -w '%{http_code}' https://127.0.0.1/api/me)"
check "http://127.0.0.1/ redirects" "308 https://127.0.0.1:443/" \
  "$(in_ct curl -s -o /dev/null -w '%{http_code} %{redirect_url}' http://127.0.0.1/)"
check "no update from the web UI for a source tarball" inactive \
  "$(in_ct systemctl is-active proxer-self-update.path || true)"
check "backup timer" active "$(in_ct systemctl is-active proxer-backup.timer || true)"

# Settings > Proxer service: a value is saved, and the restart button gets the service started again by systemd
# (Restart=on-failure), which then reads proxer.env anew. The script stays inside the container with its password.
docker exec -i "$NAME" bash -s <<'INSIDE'
set -Eeuo pipefail
jar="$(mktemp)" base=https://127.0.0.1
password="$(sed -n 's/^Proxer admin password: //p' /root/proxer.creds)"
api() { curl -sk --fail-with-body -b "$jar" -c "$jar" -X "$1" -H 'Content-Type: application/json' ${3:+-d "$3"} "$base$2"; }
api POST /api/auth/login "{\"username\": \"admin\", \"password\": \"$password\"}" >/dev/null
api PUT /api/own-config '{"values": {"PROXER_LOG_FORMAT": "json"}}' >/dev/null
before="$(api GET /api/health)"
api POST /api/own-config/restart >/dev/null
for _ in $(seq 1 40); do
  sleep 1
  after="$(api GET /api/health 2>/dev/null || true)"
  [[ -z "$after" || "$after" == "$before" ]] || break
done
[[ -n "$after" && "$after" != "$before" ]] || { echo "Proxer did not come back" >&2; exit 1; }
api GET /api/own-config | jq -e '.pending == [] and any(.entries[]; .name == "PROXER_LOG_FORMAT" and .value == "json")' >/dev/null
INSIDE
check "restart from the web UI" active "$(in_ct systemctl is-active proxer.service || true)"
check "log format after it" json "$(in_ct journalctl -u proxer.service -n 1 -o cat | jq -r 'if .msg then "json" else "text" end')"

# The AI mode: the service asks with a file, systemd starts the program of the model as its own user, and switched off
# nothing of it stays. The download itself (1.3 GB) is not waited for.
check "no model before it is wanted" inactive "$(in_ct systemctl is-active proxer-ai.service || true)"
docker exec -i "$NAME" bash -s <<'INSIDE'
set -Eeuo pipefail
jar="$(mktemp)" base=https://127.0.0.1
password="$(sed -n 's/^Proxer admin password: //p' /root/proxer.creds)"
api() { curl -sk --fail-with-body -b "$jar" -c "$jar" -X "$1" -H 'Content-Type: application/json' ${3:+-d "$3"} "$base$2"; }
wait_for() { for _ in $(seq 1 60); do ! "$@" || return 0; sleep 0.5; done; echo "not reached: $*" >&2; exit 1; }
api POST /api/auth/login "{\"username\": \"admin\", \"password\": \"$password\"}" >/dev/null
api POST /api/ai/on | jq -e '.enabled and .state == "starting"' >/dev/null
loads() { api GET /api/ai | jq -e '.step | startswith("Downloading")' >/dev/null; }
wait_for loads
[[ "$(ps -o user= -p "$(systemctl show proxer-ai.service -p MainPID --value)")" == proxer-ai ]]
! runuser -u proxer-ai -- ls /etc/proxer >/dev/null 2>&1 || { echo "the model's user can read /etc/proxer" >&2; exit 1; }
api POST /api/ai/off | jq -e '.state == "off"' >/dev/null
gone() { ! systemctl is-active -q proxer-ai.service && [[ -z "$(ls -A /var/lib/proxer-ai)" ]]; }
wait_for gone
INSIDE
check "waits for the AI mode" active "$(in_ct systemctl is-active proxer-ai.path || true)"
echo "Fresh install with HTTPS on port 443: fine"
