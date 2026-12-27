# shellcheck shell=bash
# For the tests of the installers: a Debian 13 container with systemd, like the LXC on Proxmox.
#
#   source systemd-container.sh; start_container NAME [docker run options]
#
# Docker lets every user of a container bind low ports (ip_unprivileged_port_start=0); an LXC does
# not, so the kernel default (1024) is put back.

start_container() {
  local name="$1" image=proxer-install-test:debian13
  shift
  docker build -q -t "$image" - <<'DOCKERFILE'
FROM debian:13
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
      systemd systemd-sysv dbus ca-certificates curl iproute2 procps >/dev/null \
    && rm -f /etc/systemd/system/*.wants/*
STOPSIGNAL SIGRTMIN+3
CMD ["/lib/systemd/systemd"]
DOCKERFILE
  docker run -d --name "$name" --hostname proxer --privileged --cgroupns=private \
    --tmpfs /run --tmpfs /run/lock --sysctl net.ipv4.ip_unprivileged_port_start=1024 "$@" "$image" >/dev/null
  wait_for_systemd "$name"
}

wait_for_systemd() {
  local state
  for _ in $(seq 1 30); do
    state="$(docker exec "$1" systemctl is-system-running 2>/dev/null || true)"
    [[ "$state" == running || "$state" == degraded ]] && return 0
    sleep 1
  done
}

check() { # check "what" expected actual
  if [[ "$3" == "$2" ]]; then
    echo " ok    $1: $3"
  else
    echo " FAIL  $1: '$3', expected '$2'" >&2
    exit 1
  fi
}
