#!/bin/bash
# The network of Proxer's restore tests: the bridge vmbrtest, which leads nowhere (no port, no address),
# and a second network card on it for Proxer's container. Nothing else on this host changes. Run as root.
set -eu
CT="${CT:-$(grep -lE '^tags:.*[ ;,]proxer($|[ ;,])' /etc/pve/lxc/*.conf | xargs grep -LE '^tags:.*proxer-(ct|restore)' | sed 's/.*\///;s/\.conf//')}"
case "$CT" in '' | *[!0-9]*) echo "Which container is Proxer? Run this again with CT=<its ID>: ${CT:-none found}"; exit 1 ;; esac
F=/etc/network/interfaces
if ! grep -q '^iface vmbrtest ' "$F"; then
  if [ -e "$F.new" ]; then echo "There are network changes waiting in Proxmox: apply or revert them first."; exit 1; fi
  cp -p "$F" "$F.before-proxer"
  cat >>"$F" <<'IFACE'

auto vmbrtest
iface vmbrtest inet manual
    bridge-ports none
    bridge-stp off
    bridge-fd 0
    post-up echo 1 > /proc/sys/net/ipv6/conf/vmbrtest/disable_ipv6
    post-up echo 1 > /proc/sys/net/ipv4/conf/vmbrtest/arp_ignore
    post-up echo 1 > /proc/sys/net/ipv4/conf/vmbrtest/rp_filter
    post-up echo 0 > /proc/sys/net/ipv4/conf/vmbrtest/forwarding
#Restore tests of Proxer. Leads nowhere on purpose: no port, no address
IFACE
fi
[ -d /sys/class/net/vmbrtest ] || ifup vmbrtest </dev/null
C="$(pct config "$CT")"
if ! echo "$C" | grep -qE '^net[0-9]+:.*name=restore0'; then
  N=1
  while echo "$C" | grep -q "^net$N:"; do N=$((N + 1)); done
  pct set "$CT" "--net$N" name=restore0,bridge=vmbrtest </dev/null
fi
echo "The network for restore tests is ready: vmbrtest, container $CT"
