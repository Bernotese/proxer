#!/usr/bin/env bash
# Tests of install/proxer.sh (the installer on the Proxmox host) without a Proxmox host: the
# script's functions are loaded and `pct`/`pvesh` are stand-ins that behave like Proxmox VE where
# it matters here. A snapshot is refused with "snapshot feature is not available" while the
# container has a mount point that is a path on the host, and a snapshot keeps the config of the
# moment, raw lxc.* lines included.
#
#   .github/scripts/host-test.sh
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)"

# shellcheck source=install/proxer.sh
PROXER_SH_LIB=1 source "$ROOT/install/proxer.sh"
trap 'rm -rf "$WORK" "$TMP"' EXIT
trap - ERR
set +e

PVE_LXC_DIR="$WORK/lxc"
PVE_LOCK_DIR="$WORK/lock"
mkdir -p "$PVE_LXC_DIR" "$PVE_LOCK_DIR" "$WORK/storage"
CTID=200
CONF="$PVE_LXC_DIR/$CTID.conf"
# What the stand-ins answer; a test changes them.
PCT_CONFIG_OK=yes     # does Proxmox read the config file
PCT_SNAPSHOT_ERROR="" # another reason to refuse a snapshot
CT_MOUNTED=yes        # is the storage mounted in the running container
STORAGE_JSON=""       # answer of pvesh for the storage

pct() {
  local cmd="$1" name
  shift
  case "$cmd" in
    config) [[ "$PCT_CONFIG_OK" == yes ]] ;;
    snapshot)
      name="$2"
      if [[ -n "$PCT_SNAPSHOT_ERROR" ]]; then
        echo "$PCT_SNAPSHOT_ERROR" >&2
        return 255
      fi
      if grep -Eq '^(mp[0-9]+:[[:space:]]*(volume=)?/|rootfs: nosnap:)' <<<"$(conf_main)"; then
        echo "snapshot feature is not available" >&2
        return 255
      fi
      { printf '\n[%s]\n' "$name"; conf_main | grep -v '^#'; echo "snaptime: 1"; } >"$WORK/snap"
      cat "$WORK/snap" >>"$CONF"
      ;;
    listsnapshot) grep -oE '^\[proxer-pre-update-[0-9-]+\]' "$CONF" | tr -d '[]' | sed 's/^/`-> /' ;;
    delsnapshot) sed -i "/^\[$2\]\$/,/^snaptime/d" "$CONF" ;;
    exec)
      if [[ "$*" == *"test -x"* ]]; then # sh -c '...' in the container, whose files are in $WORK/ct
        bash -c "${5//-x \//-x $WORK/ct/}"
        return
      fi
      [[ "$*" == *mountpoint* && "$CT_MOUNTED" == yes ]]
      ;;
    *) return 1 ;;
  esac
}
pvesh() { [[ -n "$STORAGE_JSON" ]] && echo "$STORAGE_JSON"; }

FAILED=0
ok() { printf '  ok    %s\n' "$1"; }
fail() {
  printf '  FAIL  %s\n' "$1"
  FAILED=1
}
check() { # check "what" expected actual
  if [[ "$2" == "$3" ]]; then ok "$1"; else fail "$1: expected '$2', got '$3'"; fi
}
has() { # has "what" needle text
  if grep -qF -- "$2" <<<"$3"; then ok "$1"; else fail "$1: no '$2' in: $3"; fi
}
hasnt() {
  if grep -qF -- "$2" <<<"$3"; then fail "$1: '$2' in: $3"; else ok "$1"; fi
}
conf() { # conf LINE...: a container as the installer made it until 0.12.0, plus the lines given
  {
    printf '#Proxer\narch: amd64\ncores: 2\nhostname: proxer\nrootfs: local-zfs:subvol-200-disk-0,size=8G\ntags: proxer\nunprivileged: 1\n'
    [[ $# -eq 0 ]] || printf '%s\n' "$@"
  } >"$CONF"
}
ENTRY="lxc.mount.entry: /var/lib/proxer-storage mnt/proxer-storage none bind,create=dir 0 0"
MP0="mp0: /var/lib/proxer-storage,mp=/mnt/proxer-storage"

echo "Which container is Proxer's own"
out="$(
  pct() {
    case "$1 ${2:-}" in
      "list ") printf 'VMID Status Lock Name\n101 running web\n150 running proxer\n160 running other\n99000 running copy\n' ;;
      "config 101") echo "tags: proxer;proxer-ct;proxer-from-debian-13-standard" ;;
      "config 150") echo "tags: proxer" ;;
      "config 99000") echo "tags: proxer-ct;proxer-restore-test" ;;
      *) echo "hostname: other" ;;
    esac
  }
  proxer_containers
)"
check "not the containers it manages" 150 "$out"

echo "A container whose update was cut off still holds Proxer"
mkdir -p "$WORK/ct/usr/local/bin" "$WORK/ct/opt/proxer/venv/bin"
holds_proxer; check "an empty one does not" 1 $?
touch "$WORK/ct/usr/local/bin/proxer-update" && chmod +x "$WORK/ct/usr/local/bin/proxer-update"
holds_proxer; check "the program is missing" 0 $?
rm "$WORK/ct/usr/local/bin/proxer-update"
touch "$WORK/ct/opt/proxer/venv/bin/proxer" && chmod +x "$WORK/ct/opt/proxer/venv/bin/proxer"
holds_proxer; check "the program is there" 0 $?

echo "A new container: the storage is an lxc.mount.entry line"
conf
STORAGE_PATH=/var/lib/proxer-storage
out="$(attach_storage 2>&1)"
check "nothing to report" "" "$out"
check "the line is the last one" "$ENTRY" "$(tail -n 1 "$CONF")"
hasnt "no mount point" "mp0:" "$(cat "$CONF")"
PROXER_SNAPSHOT=yes
SNAPSHOT=""
out="$(snapshot_container 0.12.0 2>&1)"
has "a snapshot is taken" "✔ Snapshot proxer-pre-update-" "$out"
check "the snapshot's config holds the mount" 2 "$(grep -cF "$ENTRY" "$CONF")"

echo "A new container, the config cannot be written: mp0 as before"
conf
PCT_CONFIG_OK=no
out="$(
  pct() { if [[ "$1" == set ]]; then echo "set $*"; else return 1; fi; }
  attach_storage 2>&1
)"
PCT_CONFIG_OK=yes
has "says so" "using the mount point mp0" "$out"
hasnt "the config is put back" "lxc.mount.entry" "$(cat "$CONF")"

echo "An update of a container with mp0: no snapshot before, one after the rewrite"
conf "$MP0"
out="$(snapshot_container 0.11.0 2>&1)"
has "refused" "! No snapshot: Proxmox takes no snapshot of a container with a bind or device mount as mount point: mp0 (/var/lib/proxer-storage)" "$out"
has "with pct's own words" "pct snapshot: snapshot feature is not available" "$out"
hasnt "the storage is not blamed" "storage of the container cannot" "$out"
# A snapshot from before the mount point, and a pending change of something else, stay as they are.
printf '\n[pve:pending]\ncores: 4\n\n[old]\n%s\ncores: 1\n' "$MP0" >>"$CONF"
tail -n 7 "$CONF" >"$WORK/rest"
out="$(migrate_storage_mount 2>&1)"
has "says what changed" "mounted by an lxc.mount.entry line instead of mp0" "$out"
hasnt "the current config has no mount point" "mp0:" "$(conf_main)"
check "the line ends the current config" "$ENTRY" "$(conf_main | grep -v "^$" | tail -n 1)"
check "the sections after it are untouched" "$(cat "$WORK/rest")" "$(tail -n 7 "$CONF")"
check "nothing else changed" "8" "$(conf_main | grep -vc "^$")"
before="$(cat "$CONF")"
out="$(migrate_storage_mount 2>&1)"
check "a second run changes nothing" "$before" "$(cat "$CONF")"
check "and says nothing" "" "$out"
out="$(snapshot_container 0.11.0 2>&1)"
has "the snapshot is taken" "✔ Snapshot proxer-pre-update-" "$out"

echo "A custom path of the storage is kept"
conf "mp3: volume=/tank/px,mp=/mnt/proxer-storage,backup=0"
migrate_storage_mount >/dev/null 2>&1
check "the line" "lxc.mount.entry: /tank/px mnt/proxer-storage none bind,create=dir 0 0" "$(tail -n 1 "$CONF")"

echo "Mount points the script leaves alone"
conf "mp0: /var/lib/proxer-storage,mp=/mnt/proxer-storage,ro=1"
before="$(cat "$CONF")"
out="$(migrate_storage_mount 2>&1)"
has "options it does not know" "it stays as it is" "$out"
check "the config is the same" "$before" "$(cat "$CONF")"
conf "$MP0"
printf '\n[pve:pending]\ndelete: mp0\n' >>"$CONF"
before="$(cat "$CONF")"
out="$(migrate_storage_mount 2>&1)"
has "a pending change" "pending change in Proxmox" "$out"
check "the config is the same" "$before" "$(cat "$CONF")"
conf "$MP0"
before="$(cat "$CONF")"
PCT_CONFIG_OK=no
out="$(migrate_storage_mount 2>&1)"
PCT_CONFIG_OK=yes
has "a result Proxmox cannot read" "Could not rewrite the mount point mp0" "$out"
check "the config is put back" "$before" "$(cat "$CONF")"

echo "Somebody's own bind mount: the reason names it"
conf "$MP0" "mp1: /srv/media,mp=/media" "mp2: local-zfs:subvol-200-disk-1,mp=/data,size=4G"
migrate_storage_mount >/dev/null 2>&1
has "it is kept" "mp1: /srv/media,mp=/media" "$(conf_main)"
out="$(snapshot_container 0.12.0 2>&1)"
has "named" "mount point: mp1 (/srv/media). The rollback point inside the container is still saved" "$out"
hasnt "the volume is not" "mp2" "$out"

echo "The Proxer storage of an older install learns to hold container templates"
STORAGE_PATH="$WORK/storage"
storage_set=""
pvesm() { [[ "$1" == set ]] && echo "$*" >>"$WORK/pvesm"; }
share_storage() { :; }
STORAGE_JSON="{\"type\":\"dir\",\"path\":\"$STORAGE_PATH\",\"content\":\"import,snippets\"}"
template_storage >/dev/null 2>&1
storage_set="$(cat "$WORK/pvesm" 2>/dev/null)"
check "the content is added, nothing is taken away" "set proxer --content import,snippets,vztmpl" "$storage_set"
check "the folder for the files is there" yes "$([[ -d "$STORAGE_PATH/template/cache" ]] && echo yes)"
STORAGE_JSON="${STORAGE_JSON/snippets/snippets,vztmpl}"
template_storage >/dev/null 2>&1
check "a second run changes nothing" "$storage_set" "$(cat "$WORK/pvesm")"
STORAGE_JSON=""

echo "A storage without snapshots: the reason names the storage"
conf
sed -i 's/^rootfs: .*/rootfs: nosnap:200\/vm-200-disk-0.raw,size=8G/' "$CONF"
echo "mp0: local-zfs:subvol-200-disk-1,mp=/data,size=4G" >>"$CONF"
out="$(snapshot_container 0.12.0 2>&1)"
has "named" "! No snapshot: a storage of the container cannot take snapshots (rootfs on nosnap, mp0 on local-zfs)." "$out"
has "with pct's own words" "pct snapshot: snapshot feature is not available" "$out"

echo "Another failure: pct's message, no guess"
conf "$ENTRY"
PCT_SNAPSHOT_ERROR="CT is locked (backup)"
out="$(snapshot_container 0.12.0 2>&1)"
PCT_SNAPSHOT_ERROR=""
has "the failure" "! No snapshot: pct snapshot failed." "$out"
has "the message" "pct snapshot: CT is locked (backup)" "$out"
hasnt "no storage" "storage" "$out"
hasnt "no mount" "mount point" "$out"

echo "PROXER_SNAPSHOT=no"
PROXER_SNAPSHOT=no
check "nothing happens" "" "$(snapshot_container 0.12.0 2>&1)"
PROXER_SNAPSHOT=yes

echo "Only the two newest snapshots of the script are kept"
conf "$ENTRY"
printf '\n[proxer-pre-update-20260101-000000]\ncores: 2\nsnaptime: 1\n\n[proxer-pre-update-20260102-000000]\ncores: 2\nsnaptime: 1\n\n[mine]\ncores: 2\nsnaptime: 1\n' >>"$CONF"
snapshot_container 0.12.0 >/dev/null 2>&1
check "two of them" 2 "$(grep -c '^\[proxer-pre-update-' "$CONF")"
hasnt "the oldest is gone" "20260101" "$(cat "$CONF")"
has "another snapshot stays" "[mine]" "$(cat "$CONF")"

echo "A container without the mount gets it back"
conf
CT_MOUNTED=no
STORAGE_JSON="{\"path\": \"$WORK/storage\", \"type\": \"dir\"}"
out="$(migrate_storage_mount 2>&1)"
has "says that a restart mounts it" "pct reboot 200" "$out"
check "the line" "lxc.mount.entry: $WORK/storage mnt/proxer-storage none bind,create=dir 0 0" "$(tail -n 1 "$CONF")"
conf
CT_MOUNTED=yes
before="$(cat "$CONF")"
migrate_storage_mount >/dev/null 2>&1
check "not when the container has the mount" "$before" "$(cat "$CONF")"

echo "Proxer may read the machines that are not its own"
pveum() { if [[ "$1 $2" == "role list" ]]; then echo "${ROLES_JSON:-[]}"; else echo "$*" >>"$WORK/pveum"; fi; }
setup_read_all >/dev/null 2>&1
check "a role that only reads, for the user and the token" "role add ProxerRead --privs VM.Audit,Pool.Audit
acl modify /vms --users proxer@pve --roles ProxerRead
acl modify /vms --tokens proxer@pve!proxer --roles ProxerRead
acl modify /pool --users proxer@pve --roles ProxerRead
acl modify /pool --tokens proxer@pve!proxer --roles ProxerRead" "$(cat "$WORK/pveum")"
rm "$WORK/pveum"
ROLES_JSON='[{"roleid":"ProxerRead"}]' setup_read_all >/dev/null 2>&1
check "a second run sets the same role" "role modify ProxerRead --privs VM.Audit,Pool.Audit" "$(head -n 1 "$WORK/pveum")"
rm "$WORK/pveum"
PROXER_READ_ALL=no
setup_read_all
check "PROXER_READ_ALL=no: nothing is granted" "" "$(cat "$WORK/pveum" 2>/dev/null)"
PROXER_READ_ALL=yes
unset -f pveum

echo
if [[ $FAILED -ne 0 ]]; then
  echo "install/proxer.sh: tests failed"
  exit 1
fi
echo "install/proxer.sh: storage mount and update snapshot fine"
