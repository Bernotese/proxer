#!/usr/bin/env bash
# A complete fresh install in a Debian 13 container with systemd, from this checkout, with the web
# UI on the ports 443 and 80. It runs install/proxer-install.sh the way install/proxer.sh does and
# then checks that the service is up as its own user and answers over HTTPS.
#
#   .github/scripts/install-test.sh        needs docker; about five minutes
#
# Docker lets every user of a container bind low ports (ip_unprivileged_port_start=0); an LXC does
# not, so the test puts the kernel default (1024) back.
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
NAME="proxer-install-test-$$"
IMAGE=proxer-install-test:debian13
TMP="$(mktemp -d)"
cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  rm -rf "$TMP"
}
trap cleanup EXIT

docker build -q -t "$IMAGE" - <<'DOCKERFILE'
FROM debian:13
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
      systemd systemd-sysv dbus ca-certificates curl iproute2 procps >/dev/null \
    && rm -f /etc/systemd/system/*.wants/*
STOPSIGNAL SIGRTMIN+3
CMD ["/lib/systemd/systemd"]
DOCKERFILE

docker run -d --name "$NAME" --hostname proxer --privileged --cgroupns=private \
  --tmpfs /run --tmpfs /run/lock --sysctl net.ipv4.ip_unprivileged_port_start=1024 "$IMAGE" >/dev/null
for _ in $(seq 1 30); do
  state="$(docker exec "$NAME" systemctl is-system-running 2>/dev/null || true)"
  [[ "$state" == running || "$state" == degraded ]] && break
  sleep 1
done

tar -czf "$TMP/src.tar.gz" -C "$ROOT" --exclude=.git --exclude=node_modules --exclude=.venv \
  --exclude=workspace --exclude=backend/proxer/static --exclude='__pycache__' .
docker cp "$TMP/src.tar.gz" "$NAME:/root/proxer-src.tar.gz"
docker cp "$ROOT/install/proxer-install.sh" "$NAME:/root/proxer-install.sh"

docker exec -e PROXER_SOURCE_TARBALL=/root/proxer-src.tar.gz -e PROXER_HOST_INSTALL=yes \
  -e PROXER_TLS=yes -e PROXER_HTTPS_PORT=443 -e PROXER_PORT=80 -e PROXER_BACKUP_ENCRYPT=yes \
  -e PROXER_SEED_ENDPOINT=https://192.0.2.1:8006/ -e PROXER_SEED_NODE=pve -e PROXER_SEED_POOL=proxer \
  -e PROXER_SEED_STORAGE=local-lvm -e PROXER_SEED_BRIDGE=vmbr0 \
  "$NAME" bash /root/proxer-install.sh

check() {
  local what="$1" want="$2" got="$3"
  if [[ "$got" == "$want" ]]; then
    echo " ok    $what: $got"
  else
    echo " FAIL  $what: '$got', expected '$want'" >&2
    exit 1
  fi
}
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
echo "Fresh install with HTTPS on port 443: fine"
