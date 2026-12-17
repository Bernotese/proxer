#!/usr/bin/env bash
# Proxer LXC installer. Run on the Proxmox VE host as root:
#
#   bash -c "$(curl -fsSL https://github.com/Bernotese/proxer/-/raw/main/install/proxer.sh)"
#
# Creates an unprivileged Debian LXC, a Proxmox API token for Proxer, and the directory storage
# "proxer" (snippets + import, bind-mounted into the container for image builds), then installs
# Proxer inside the container (install/proxer-install.sh). Proxmox VE 8.4+ or 9.
#
# Least privilege: the token (privilege separated) gets the role "Proxer" only on the pool
# "proxer" (every VM and template Proxer creates goes there), the VM storages, the Proxer storage,
# the node (Sys.Audit) and the local SDN zone (bridges). Not on /, so it cannot see or touch other
# VMs, and it has no Sys.Modify and no guest-agent exec.
#
# Options:
#   -y, --yes                use the defaults without asking (unattended)
#   --advanced               go straight to the advanced settings
#   --source DIR             install from a local Proxer checkout instead of git (DIR = repo root)
#   --fix-permissions CTID   for an existing Proxer container: narrow the role, pool and ACLs to the
#                            above, pin the Proxmox CA and move Proxer's VMs and templates into the pool
#   -h, --help               show this help
#
# Every setting can also be given as an environment variable, e.g.
#   PROXER_CTID=150 PROXER_IP=192.168.1.20/24 PROXER_GW=192.168.1.1 bash proxer.sh -y
# PROXER_CTID PROXER_HOSTNAME PROXER_CORES PROXER_RAM (MiB) PROXER_DISK (GiB) PROXER_STORAGE
# PROXER_TEMPLATE_STORAGE PROXER_BRIDGE PROXER_VLAN PROXER_IP (dhcp or CIDR) PROXER_GW
# PROXER_PORT (HTTP, redirects to HTTPS) PROXER_HTTPS_PORT PROXER_TLS (yes/no) PROXER_POOL (default proxer)
# PROXER_TOKEN (yes/no) PROXER_VM_STORAGE PROXER_TEMPLATES (yes/no, legacy templates)
# PROXER_STORAGE_ID (default proxer) PROXER_STORAGE_PATH (default /var/lib/proxer-storage)
# PROXER_REPO PROXER_RAW
# PROXER_VERSION           release to install: latest (default, the newest tag vX.Y.Z) or e.g. 0.10.0
# PROXER_REF               development only: a branch instead of a release
# PROXER_BACKUP_ENCRYPT    yes (default): backups are encrypted, the passphrase is shown once at the end
set -Eeuo pipefail

APP="Proxer"
PROXER_REPO="${PROXER_REPO:-https://github.com/Bernotese/proxer.git}"
PROXER_VERSION="${PROXER_VERSION:-}"
PROXER_REF="${PROXER_REF:-}"
PROXER_BACKUP_ENCRYPT="${PROXER_BACKUP_ENCRYPT:-yes}"
# Where the in-container installer is downloaded from when this script does not run from a checkout:
# the tag of a pinned version, else main. That copy only fetches the release; the installer inside
# the release then takes over (see use_release_installer in proxer-install.sh).
if [[ "$PROXER_VERSION" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  RAW_REF="v${PROXER_VERSION#v}"
else
  RAW_REF="${PROXER_REF:-main}"
fi
PROXER_RAW="${PROXER_RAW:-https://github.com/Bernotese/proxer/-/raw/${RAW_REF}}"
PROXER_SOURCE="${PROXER_SOURCE:-}"
# Set when this script runs from a file (a checkout) rather than `bash -c "$(curl …)"`.
SCRIPT_DIR=""
[[ -f "${BASH_SOURCE[0]:-}" ]] && SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNATTENDED="${PROXER_UNATTENDED:-no}"
# Directory storage on this host for cloud-init snippets and image imports, shared with the LXC.
STORAGE_ID="${PROXER_STORAGE_ID:-proxer}"
STORAGE_PATH="${PROXER_STORAGE_PATH:-/var/lib/proxer-storage}"
STORAGE_MOUNT=/mnt/proxer-storage
ADVANCED=no
FIX_CTID=""
# Set when an existing Proxer container is updated instead of creating a new one.
UPDATE_CTID=""
FORCE_NEW=no
PROXER_SNAPSHOT="${PROXER_SNAPSHOT:-yes}"
SNAPSHOT_PREFIX="proxer-pre-update-"
SNAPSHOT_KEEP=2

TOKEN_USER="proxer@pve"
TOKEN_NAME="proxer"
ROLE="Proxer"
POOL="${PROXER_POOL:-proxer}"
# What Proxer's engine needs: clone, configure and power VMs in its pool, read guest-agent IPs
# (VM.GuestAgent.Audit on PVE 9, VM.Monitor on PVE 8, which has nothing narrower), allocate disks
# on its storages and use the bridges. Proxer downloads cloud images into the shared storage
# itself, so it needs no Sys.Modify. Privileges this PVE version does not know are dropped.
ROLE_PRIVS=(
  Datastore.AllocateSpace Datastore.Audit Pool.Audit SDN.Use Sys.Audit
  VM.Allocate VM.Audit VM.Clone VM.Config.CDROM VM.Config.Cloudinit VM.Config.CPU
  VM.Config.Disk VM.Config.HWType VM.Config.Memory VM.Config.Network VM.Config.Options
  VM.PowerMgmt VM.Monitor VM.GuestAgent.Audit
)

# --- output helpers -------------------------------------------------------------
if [[ -t 1 ]]; then
  BL=$'\e[36m' GN=$'\e[1;92m' RD=$'\e[01;31m' YW=$'\e[33m' BD=$'\e[1m' CL=$'\e[m'
else
  BL="" GN="" RD="" YW="" BD="" CL=""
fi
msg_info() { printf ' %s…%s %s\n' "$YW" "$CL" "$1"; }
msg_ok() { printf ' %s✔%s %s\n' "$GN" "$CL" "$1"; }
msg_warn() { printf ' %s!%s %s\n' "$YW" "$CL" "$1"; }
msg_error() { printf ' %s✘%s %s\n' "$RD" "$CL" "$1" >&2; }
CT_CREATED=no
die() {
  msg_error "$1"
  [[ "$CT_CREATED" == yes ]] && leftover_hint
  exit 1
}
leftover_hint() { msg_warn "Container $CTID was left in place for debugging. Remove it with: pct stop $CTID; pct destroy $CTID"; }
on_error() {
  local code=$? line=$1
  msg_error "line $line: \"$BASH_COMMAND\" failed (exit $code)"
  if [[ "$CT_CREATED" == yes ]]; then leftover_hint; fi
}
trap 'on_error $LINENO' ERR
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

header() {
  clear 2>/dev/null || true
  cat <<EOF
${BL}
   ___
  | _ \\_ _ _____ _____ _ _
  |  _/ '_/ _ \\ \\ / -_) '_|
  |_| |_| \\___/_\\_\\___|_|
${CL}
  ${BD}The brain of your Proxmox homelab: VMs, images and apps from one UI and git repo.${CL}

EOF
}

usage() {
  cat <<'EOF'
Usage: proxer.sh [-y|--yes] [--advanced] [--source DIR] [--new]
       proxer.sh --fix-permissions CTID

Installs Proxer in a new container. When this host already has a Proxer container, the script
updates that one instead: it takes a snapshot of the container (where the storage can), saves a
rollback point inside it and installs the new version. A failed update is put back automatically;
`pct exec CTID -- proxer-rollback` goes back by hand.

  -y, --yes                use the defaults (or PROXER_* variables) without asking
  --advanced               go straight to the advanced settings
  --source DIR             install from a local Proxer checkout instead of git
  --new                    create a new container even when a Proxer container exists
  --fix-permissions CTID   narrow the Proxmox role of an existing Proxer container to its pool,
                           pin the Proxmox CA and move its VMs and templates into the pool

Settings as environment variables: PROXER_CTID PROXER_HOSTNAME PROXER_CORES
PROXER_RAM (MiB) PROXER_DISK (GiB) PROXER_STORAGE PROXER_TEMPLATE_STORAGE
PROXER_BRIDGE PROXER_VLAN PROXER_IP (dhcp or CIDR) PROXER_GW PROXER_PORT (HTTP,
redirects) PROXER_HTTPS_PORT PROXER_TLS (yes/no) PROXER_POOL PROXER_TOKEN (yes/no) PROXER_VM_STORAGE PROXER_TEMPLATES (yes/no: also build the
legacy templates 9000/9001 with install/proxer-template.sh; images are normally built
in the web UI) PROXER_STORAGE_ID PROXER_STORAGE_PATH PROXER_REPO PROXER_RAW
PROXER_VERSION (latest (default) or a release such as 0.10.0) PROXER_REF (development: a
branch instead of a release) PROXER_BACKUP_ENCRYPT (yes/no: encrypted backups, default yes)
PROXER_SNAPSHOT (yes/no: snapshot of the container before an update, default yes). For an update,
PROXER_CTID names the container and PROXER_VERSION the release (default: the latest).
EOF
  exit 0
}

# --- checks & detection -----------------------------------------------------------
preflight() {
  [[ $(id -u) -eq 0 ]] || die "Run this script as root on the Proxmox VE host."
  if ! command -v pct >/dev/null || ! command -v pveversion >/dev/null; then die "This is not a Proxmox VE host (pct not found)."; fi
  local major
  major="$(pveversion | sed -n 's|^pve-manager/\([0-9]*\).*|\1|p')"
  [[ -n "$major" && "$major" -ge 8 ]] || die "Proxmox VE 8.4 or newer is required (found: $(pveversion))."
  PVE_VERSION="$(pveversion | sed -n 's|^pve-manager/\([0-9.]*\).*|\1|p')"
  if [[ "$major" -eq 8 ]] && [[ "$(printf '%s\n8.4\n' "$PVE_VERSION" | sort -V | head -1)" != 8.4 ]]; then
    msg_warn "Proxmox VE $PVE_VERSION: image builds need 8.4+ (disk import); VMs from existing templates still work."
  fi
  case "$(dpkg --print-architecture)" in
    amd64 | arm64) ;;
    *) die "Unsupported architecture $(dpkg --print-architecture)." ;;
  esac
  if [[ "$UNATTENDED" != yes ]] && ! command -v whiptail >/dev/null; then
    die "whiptail is missing; install it (apt install whiptail) or use --yes."
  fi
}

# First storage (in `pvesm status` order) that is active and supports the given content type.
storage_for() {
  pvesm status -content "$1" 2>/dev/null | awk 'NR>1 && $3=="active" {print $1; exit}'
}

storages_for() {
  pvesm status -content "$1" 2>/dev/null | awk 'NR>1 && $3=="active" {print $1}'
}

host_ip() {
  local ip
  ip="$(ip -4 -o addr show dev "$1" 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -1)"
  [[ -n "$ip" ]] || ip="$(hostname -I | awk '{print $1}')"
  echo "$ip"
}

defaults() {
  CTID="${PROXER_CTID:-$(pvesh get /cluster/nextid)}"
  CT_HOSTNAME="${PROXER_HOSTNAME:-proxer}"
  CORES="${PROXER_CORES:-2}"
  RAM="${PROXER_RAM:-2048}"
  DISK="${PROXER_DISK:-8}"
  STORAGE="${PROXER_STORAGE:-$(storage_for rootdir)}"
  TEMPLATE_STORAGE="${PROXER_TEMPLATE_STORAGE:-$(storage_for vztmpl)}"
  VM_STORAGE="${PROXER_VM_STORAGE:-$(storage_for images)}"
  BRIDGE="${PROXER_BRIDGE:-vmbr0}"
  VLAN="${PROXER_VLAN:-}"
  IP="${PROXER_IP:-dhcp}"
  GW="${PROXER_GW:-}"
  PORT="${PROXER_PORT:-8080}"
  HTTPS_PORT="${PROXER_HTTPS_PORT:-8443}"
  TLS="${PROXER_TLS:-yes}"
  TOKEN="${PROXER_TOKEN:-yes}"
  TEMPLATES="${PROXER_TEMPLATES:-}"
  NODE="$(hostname)"
}

validate() {
  [[ "$CTID" =~ ^[0-9]+$ && "$CTID" -ge 100 ]] || die "Container ID must be a number >= 100 (got '$CTID')."
  if pct status "$CTID" >/dev/null 2>&1 || qm status "$CTID" >/dev/null 2>&1; then
    die "ID $CTID is already in use."
  fi
  [[ "$CT_HOSTNAME" =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?$ ]] || die "Invalid hostname '$CT_HOSTNAME'."
  [[ "$CORES" =~ ^[0-9]+$ && "$CORES" -ge 1 ]] || die "Cores must be a positive number."
  [[ "$RAM" =~ ^[0-9]+$ && "$RAM" -ge 1024 ]] || die "RAM must be at least 1024 MiB (the UI build needs it)."
  [[ "$DISK" =~ ^[0-9]+$ && "$DISK" -ge 4 ]] || die "Disk must be at least 4 GiB."
  [[ -n "$STORAGE" ]] || die "No storage for containers (content 'rootdir') found."
  [[ -n "$TEMPLATE_STORAGE" ]] || die "No storage for templates (content 'vztmpl') found."
  ip link show "$BRIDGE" >/dev/null 2>&1 || die "Bridge '$BRIDGE' does not exist."
  [[ -z "$VLAN" || "$VLAN" =~ ^[0-9]+$ ]] || die "VLAN must be a number."
  if [[ "$IP" != dhcp ]]; then
    [[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+/[0-9]+$ ]] || die "IP must be 'dhcp' or CIDR like 192.168.1.20/24."
    [[ -n "$GW" ]] || die "A static IP needs a gateway (PROXER_GW)."
  fi
  [[ "$PORT" =~ ^[0-9]+$ && "$PORT" -ge 1 && "$PORT" -le 65535 ]] || die "Invalid port '$PORT'."
  [[ "$HTTPS_PORT" =~ ^[0-9]+$ && "$HTTPS_PORT" -ge 1 && "$HTTPS_PORT" -le 65535 ]] || die "Invalid port '$HTTPS_PORT'."
  [[ "$POOL" =~ ^[A-Za-z][A-Za-z0-9._-]*$ ]] || die "Invalid pool name '$POOL'."
}

# --- interactive settings -----------------------------------------------------------
wt() { whiptail --backtitle "Proxer installer" "$@" 3>&1 1>&2 2>&3; }
ask() { # ask VAR "Title" "Question"
  local v
  v="$(wt --title "$2" --inputbox "$3" 10 64 "${!1}")" || die "Cancelled."
  printf -v "$1" '%s' "$v"
}
pick() { # pick VAR "Title" "Question" option...
  local var=$1 title=$2 text=$3 v
  shift 3
  local items=() o
  for o in "$@"; do items+=("$o" ""); done
  v="$(wt --title "$title" --default-item "${!var}" --menu "$text" 16 64 6 "${items[@]}")" || die "Cancelled."
  printf -v "$var" '%s' "$v"
}

advanced_settings() {
  ask CTID "Container ID" "Container ID:"
  ask CT_HOSTNAME "Hostname" "Hostname of the container:"
  ask CORES "CPU" "CPU cores:"
  ask RAM "Memory" "RAM in MiB (at least 1024):"
  ask DISK "Disk" "Disk size in GiB:"
  # shellcheck disable=SC2046
  pick STORAGE "Storage" "Storage for the container disk:" $(storages_for rootdir)
  # shellcheck disable=SC2046
  pick BRIDGE "Network" "Bridge:" $(ip -o link show type bridge | awk -F': ' '{print $2}' | cut -d@ -f1)
  ask VLAN "Network" "VLAN tag (empty for none):"
  ask IP "Network" "IPv4 address in CIDR (e.g. 192.168.1.20/24) or 'dhcp':"
  if [[ "$IP" != dhcp ]]; then ask GW "Network" "Gateway:"; fi
  ask HTTPS_PORT "Web UI" "HTTPS port of the Proxer web UI:"
  ask PORT "Web UI" "HTTP port (only redirects to HTTPS):"
  # shellcheck disable=SC2046
  [[ -z "$VM_STORAGE" ]] || pick VM_STORAGE "VM defaults" "Default storage for the VMs Proxer creates:" $(storages_for images)
  if wt --title "API token" --yesno "Create the Proxmox user $TOKEN_USER with an API token for Proxer and store it in the container?\n\nWithout it you add a token by hand later." 12 64; then
    TOKEN=yes
  else
    TOKEN=no
  fi
}

choose_settings() {
  if [[ "$UNATTENDED" == yes ]]; then return; fi
  if [[ "$ADVANCED" != yes ]]; then
    local mode
    mode="$(wt --title "$APP" --menu "How do you want to set up the $APP container?" 12 64 2 \
      "1" "Default settings" "2" "Advanced settings")" || die "Cancelled."
    [[ "$mode" == 2 ]] && ADVANCED=yes
  fi
  [[ "$ADVANCED" == yes ]] && advanced_settings
  validate
  wt --title "Create $APP container?" --yesno "$(summary)" 20 64 || die "Cancelled."
}

source_label() {
  if [[ -z "$PROXER_VERSION" && -n "$PROXER_REF" ]]; then
    echo "branch $PROXER_REF"
  else
    echo "release ${PROXER_VERSION:-latest}"
  fi
}

summary() {
  cat <<EOF
Container ID:   $CTID
Hostname:       $CT_HOSTNAME
CPU / RAM:      $CORES cores / $RAM MiB
Disk:           $DISK GiB on $STORAGE
Network:        $BRIDGE${VLAN:+ (VLAN $VLAN)}, $IP${GW:+ via $GW}
Web UI:         $(if [[ "$TLS" == yes ]]; then echo "https port $HTTPS_PORT (http $PORT redirects)"; else echo "http port $PORT"; fi)
API token:      $TOKEN ($TOKEN_USER!$TOKEN_NAME, role $ROLE on pool $POOL)
Shared storage: $STORAGE_ID ($STORAGE_PATH -> $STORAGE_MOUNT in the container)
VM defaults:    node $NODE, storage ${VM_STORAGE:-?}, bridge $BRIDGE
Source:         ${PROXER_SOURCE:-$PROXER_REPO ($(source_label))}
EOF
}

# --- container ------------------------------------------------------------------------
download_template() {
  msg_info "Updating the LXC template list"
  pveam update >/dev/null 2>&1 || msg_warn "pveam update failed; using the cached list"
  # Only this host's architecture: the list holds amd64 and arm64 builds of the same release, and
  # `sort -V` would put arm64 last.
  local arch
  arch="$(dpkg --print-architecture)"
  TEMPLATE="$(pveam available --section system | awk '{print $2}' | grep -E "^debian-1[23]-standard_.*_${arch}\.tar\.(zst|gz|xz)\$" | sort -V | tail -1)"
  [[ -n "$TEMPLATE" ]] || die "No Debian 12/13 template found in 'pveam available'."
  if ! grep -qF "$TEMPLATE" <<<"$(pveam list "$TEMPLATE_STORAGE")"; then
    msg_info "Downloading $TEMPLATE"
    pveam download "$TEMPLATE_STORAGE" "$TEMPLATE" >/dev/null
  fi
  msg_ok "Template $TEMPLATE ready on $TEMPLATE_STORAGE"
}

create_container() {
  local net="name=eth0,bridge=$BRIDGE,ip=$IP"
  [[ -n "$GW" ]] && net+=",gw=$GW"
  [[ -n "$VLAN" ]] && net+=",tag=$VLAN"
  msg_info "Creating LXC $CTID ($CT_HOSTNAME)"
  pct create "$CTID" "$TEMPLATE_STORAGE:vztmpl/$TEMPLATE" \
    --hostname "$CT_HOSTNAME" \
    --cores "$CORES" --memory "$RAM" --swap 512 \
    --rootfs "$STORAGE:$DISK" \
    --net0 "$net" \
    --unprivileged 1 --features nesting=1 \
    --mp0 "$STORAGE_PATH,mp=$STORAGE_MOUNT" \
    --onboot 1 --tags proxer \
    --ostype debian \
    --description "Proxer — the homelab brain for this Proxmox. Update with: pct exec $CTID -- proxer-update" \
    >/dev/null
  CT_CREATED=yes
  pct start "$CTID"
  msg_ok "Created and started LXC $CTID"

  msg_info "Waiting for the container network"

  for _ in $(seq 1 60); do
    if pct exec "$CTID" -- getent hosts deb.debian.org >/dev/null 2>&1; then
      msg_ok "Container network is up ($(ct_ip))"
      return
    fi
    sleep 1
  done
  die "The container has no network/DNS after 60s (check bridge '$BRIDGE' and IP '$IP')."
}

ct_ip() { pct exec "$CTID" -- hostname -I 2>/dev/null | awk '{print $1}'; }

# --- shared storage (snippets + import) ------------------------------------------------
# Proxmox cannot upload cloud-init snippets through the API, so the container writes them
# into a directory storage that is bind-mounted from this host. Image builds download the
# cloud images into the same storage (content "import").
setup_storage() {
  local cfg path content want=() c
  if cfg="$(pvesh get "/storage/$STORAGE_ID" --output-format json 2>/dev/null)"; then
    [[ "$(jq -r .type <<<"$cfg")" == dir ]] || die "Storage '$STORAGE_ID' exists but is not a directory storage; set PROXER_STORAGE_ID."
    path="$(jq -r .path <<<"$cfg")"
    content="$(jq -r '.content // ""' <<<"$cfg")"
    if [[ "$path" != "$STORAGE_PATH" ]]; then
      msg_warn "Storage '$STORAGE_ID' already exists at $path; using that path"
      STORAGE_PATH="$path"
    fi
    IFS=, read -r -a want <<<"$content"
    for c in snippets import; do
      [[ ",$content," == *",$c,"* ]] || want+=("$c")
    done
    local list
    list="$(IFS=,; echo "${want[*]}")"
    if [[ "$list" != "$content" ]]; then
      pvesm set "$STORAGE_ID" --content "$list" ||
        die "Could not add snippets/import content to storage '$STORAGE_ID' (import needs Proxmox VE 8.4+)."
    fi
    msg_ok "Storage '$STORAGE_ID' ($STORAGE_PATH) has snippets and import content"
  else
    mkdir -p "$STORAGE_PATH"
    if ! pvesm add dir "$STORAGE_ID" --path "$STORAGE_PATH" --content snippets,import \
      --nodes "$NODE" >/dev/null 2>&1; then
      msg_warn "Proxmox VE $PVE_VERSION does not know the 'import' content; adding snippets only (no image builds)"
      pvesm add dir "$STORAGE_ID" --path "$STORAGE_PATH" --content snippets --nodes "$NODE" >/dev/null
    fi
    msg_ok "Created directory storage '$STORAGE_ID' at $STORAGE_PATH (snippets, import)"
  fi
  mkdir -p "$STORAGE_PATH/snippets" "$STORAGE_PATH/import"
  chmod 0755 "$STORAGE_PATH" "$STORAGE_PATH/import"
}

# The container is unprivileged: its uid N is uid 100000+N on this host (default idmap).
share_storage() {
  local uid gid
  uid="$(pct exec "$CTID" -- id -u proxer 2>/dev/null || true)"
  gid="$(pct exec "$CTID" -- id -g proxer 2>/dev/null || true)"
  if [[ ! "$uid" =~ ^[0-9]+$ ]]; then
    msg_warn "No 'proxer' user in the container yet; $STORAGE_PATH/snippets stays root-owned"
    return
  fi
  if grep -q '^lxc.idmap' "/etc/pve/lxc/$CTID.conf" 2>/dev/null; then
    msg_warn "Container $CTID has a custom idmap; give its proxer user write access to $STORAGE_PATH/snippets yourself"
    return
  fi
  # snippets: cloud-init vendor data; import: Proxer downloads and verifies the cloud images itself.
  chown "$((100000 + uid)):$((100000 + gid))" "$STORAGE_PATH/snippets" "$STORAGE_PATH/import"
  chmod 0775 "$STORAGE_PATH/snippets" "$STORAGE_PATH/import"
  if pct exec "$CTID" -- runuser -u proxer -- test -w "$STORAGE_MOUNT/snippets"; then
    msg_ok "The container can write cloud-init snippets to $STORAGE_MOUNT/snippets"
  else
    msg_warn "The container cannot write to $STORAGE_MOUNT/snippets; check the mount (pct config $CTID)"
  fi
}

# --- Proxmox user, role, pool and ACLs (least privilege) ---------------------------------
# Paths the role is granted on. Everything Proxer creates lands in the pool; the storages are those
# that can hold VM disks plus the Proxer storage; the node only for Sys.Audit (bridges, storage
# list); the local SDN zone for SDN.Use on the bridges.
acl_paths() {
  printf '%s\n' "/pool/$POOL" "/nodes/$NODE" "/sdn/zones/localnetwork" "/storage/$STORAGE_ID"
  storages_for images | sed 's|^|/storage/|'
}

token_exists() {
  pveum user token list "$TOKEN_USER" --output-format json 2>/dev/null |
    jq -e --arg t "$TOKEN_NAME" '.[] | select(.tokenid==$t)' >/dev/null
}

setup_access() {
  msg_info "Setting up user $TOKEN_USER, role $ROLE and pool $POOL"
  local known privs=() p path
  known="$(pvesh get /access/roles/Administrator --output-format json | jq -r '.privs // . | if type=="object" then keys[] else (. | tostring | split(",")[]) end' 2>/dev/null || true)"
  for p in "${ROLE_PRIVS[@]}"; do
    if [[ -z "$known" ]] || grep -qx "$p" <<<"$known"; then privs+=("$p"); fi
  done
  local privlist
  privlist="$(IFS=,; echo "${privs[*]}")"
  if pveum role list --output-format json | jq -e --arg r "$ROLE" '.[] | select(.roleid==$r)' >/dev/null; then
    pveum role modify "$ROLE" --privs "$privlist"
  else
    pveum role add "$ROLE" --privs "$privlist"
  fi
  pveum pool list --output-format json | jq -e --arg p "$POOL" '.[] | select(.poolid==$p)' >/dev/null ||
    pveum pool add "$POOL" --comment "VMs and templates managed by Proxer"
  pveum user list --output-format json | jq -e --arg u "$TOKEN_USER" '.[] | select(.userid==$u)' >/dev/null ||
    pveum user add "$TOKEN_USER" --comment "Proxer (LXC $CTID)"
  # Proxer before 0.3 granted the role on / (every VM of the cluster).
  pveum acl delete / --users "$TOKEN_USER" --roles "$ROLE" >/dev/null 2>&1 || true
  pveum acl delete / --tokens "$TOKEN_USER!$TOKEN_NAME" --roles "$ROLE" >/dev/null 2>&1 || true
  while read -r path; do
    [[ -n "$path" ]] || continue
    pveum acl modify "$path" --users "$TOKEN_USER" --roles "$ROLE" ||
      msg_warn "Could not grant $ROLE on $path"
  done < <(acl_paths | sort -u)
  msg_ok "Role $ROLE ($(wc -w <<<"${privs[*]}") privileges) on $(acl_paths | sort -u | paste -sd' ')"
}

# A privilege-separated token only has what is granted to the token itself (and the user).
grant_token() {
  local path
  while read -r path; do
    [[ -n "$path" ]] || continue
    pveum acl modify "$path" --tokens "$TOKEN_USER!$TOKEN_NAME" --roles "$ROLE" ||
      msg_warn "Could not grant $ROLE on $path to the token"
  done < <(acl_paths | sort -u)
}

# The container verifies the Proxmox certificate against the cluster CA.
push_ca() {
  if [[ -r /etc/pve/pve-root-ca.pem ]]; then
    pct exec "$CTID" -- install -d -m 0750 /etc/proxer
    # rm first and chown -h: the file sits in a directory the service user owns (never follow a link)
    pct exec "$CTID" -- rm -f /etc/proxer/pve-ca.pem
    pct push "$CTID" /etc/pve/pve-root-ca.pem /etc/proxer/pve-ca.pem --perms 0644
    pct exec "$CTID" -- sh -c 'id proxer >/dev/null 2>&1 && chown -h proxer:proxer /etc/proxer/pve-ca.pem || true'
    msg_ok "Copied the Proxmox cluster CA to /etc/proxer/pve-ca.pem (TLS to Proxmox is verified)"
  else
    msg_warn "No /etc/pve/pve-root-ca.pem; run 'proxer trust' in the container to pin the certificate"
  fi
}

create_token() {
  setup_access
  if [[ "$TOKEN" != yes ]]; then
    msg_warn "Skipped the API token; put PROXMOX_VE_API_TOKEN into /etc/proxer/secrets.env in the container."
    return
  fi
  msg_info "Creating the API token $TOKEN_USER!$TOKEN_NAME"
  if token_exists; then
    msg_warn "Token $TOKEN_USER!$TOKEN_NAME existed; replacing it (an older Proxer using it stops working)"
    pveum user token remove "$TOKEN_USER" "$TOKEN_NAME"
  fi
  local secret
  secret="$(pveum user token add "$TOKEN_USER" "$TOKEN_NAME" --privsep 1 --comment "Proxer LXC $CTID" --output-format json | jq -r .value)"
  [[ -n "$secret" && "$secret" != null ]] || die "Could not read the new token secret."
  grant_token
  (
    umask 077
    printf '# Proxmox API token for Proxer, created by the Proxer installer. It is only sent to the endpoint below.\nPROXMOX_VE_API_TOKEN=%s!%s=%s\nPROXMOX_VE_ENDPOINT=%s\n' \
      "$TOKEN_USER" "$TOKEN_NAME" "$secret" "https://$(host_ip "$BRIDGE"):8006/" >"$TMP/secrets.env"
  )
  pct exec "$CTID" -- install -d -m 0750 /etc/proxer
  pct exec "$CTID" -- rm -f /etc/proxer/secrets.env
  pct push "$CTID" "$TMP/secrets.env" /etc/proxer/secrets.env --perms 0600
  push_ca
  rm -f "$TMP/secrets.env"
  msg_ok "Stored the API token $TOKEN_USER!$TOKEN_NAME in the container"
}

# --- --fix-permissions: bring an existing install to the least-privilege setup -----------------
pool_vms() {
  pvesh get /cluster/resources --type vm --output-format json |
    jq -r '.[] | select((.tags // "") | split(";") | (index("proxer") or index("proxer-image"))) | .vmid'
}

fix_permissions() {
  pct status "$CTID" >/dev/null 2>&1 || die "Container $CTID does not exist."
  pct exec "$CTID" -- test -x /usr/local/bin/proxer || die "Container $CTID has no Proxer (no /usr/local/bin/proxer)."
  NODE="$(hostname)"
  setup_access
  if token_exists; then
    pveum user token modify "$TOKEN_USER" "$TOKEN_NAME" --privsep 1
    grant_token
    msg_ok "Token $TOKEN_USER!$TOKEN_NAME is privilege separated, granted on the same paths"
  else
    msg_warn "No token $TOKEN_USER!$TOKEN_NAME; grant $ROLE to your own token on: $(acl_paths | sort -u | paste -sd' ')"
  fi
  local ids
  ids="$(pool_vms | paste -sd,)"
  if [[ -n "$ids" ]]; then
    pveum pool modify "$POOL" --vms "$ids" --allow-move 1 >/dev/null ||
      pveum pool modify "$POOL" --vms "$ids" >/dev/null ||
      msg_warn "Could not move VMs $ids into pool $POOL; do it under Datacenter > Pools"
    msg_ok "VMs and templates managed by Proxer are in pool $POOL: $ids"
  fi
  push_ca
  share_storage
  pct exec "$CTID" -- /usr/local/bin/proxer set proxmox_pool "$POOL"
  pct exec "$CTID" -- /usr/local/bin/proxer set proxmox_insecure false
  pct exec "$CTID" -- systemctl restart proxer
  msg_ok "Restarted Proxer. Check with: pct exec $CTID -- proxer doctor"
  exit 0
}

# --- legacy cloud-init templates (optional) --------------------------------------------------
# Proxer builds versioned templates itself (Images page). This older host-side script is only
# run when asked for with PROXER_TEMPLATES=yes, e.g. for hosts without the 'import' content.
missing_templates() {
  local id
  for id in 9000 9001; do qm status "$id" >/dev/null 2>&1 || echo "$id"; done
}

build_templates() {
  [[ "$TEMPLATES" == yes ]] || return 0
  [[ -n "$(missing_templates)" ]] || return 0
  local script="$TMP/proxer-template.sh"
  if [[ -n "$PROXER_SOURCE" ]]; then
    cp "$PROXER_SOURCE/install/proxer-template.sh" "$script"
  elif [[ -n "$SCRIPT_DIR" && -f "$SCRIPT_DIR/proxer-template.sh" ]]; then
    cp "$SCRIPT_DIR/proxer-template.sh" "$script"
  else
    curl -fsSL -o "$script" "$PROXER_RAW/install/proxer-template.sh" || {
      msg_warn "Could not download proxer-template.sh; create the templates later"
      return 0
    }
  fi
  echo
  PROXER_VM_STORAGE="${VM_STORAGE:-}" PROXER_BRIDGE="$BRIDGE" bash "$script" -y ||
    msg_warn "Creating the templates failed; re-run install/proxer-template.sh later"
  local ids
  ids="$(for id in 9000 9001; do qm status "$id" >/dev/null 2>&1 && echo "$id"; done | paste -sd,)"
  [[ -z "$ids" ]] || pveum pool modify "$POOL" --vms "$ids" >/dev/null ||
    msg_warn "Could not add the templates $ids to pool $POOL"
}

# --- update of an existing Proxer container ---------------------------------------------------
# Containers that look like a Proxer install: the installer tags them `proxer`.
proxer_containers() {
  local id
  for id in $(pct list 2>/dev/null | awk 'NR>1 {print $1}'); do
    if grep -qE '^tags:.*[ ;,]proxer($|[ ;,])' <<<"$(pct config "$id" 2>/dev/null)"; then echo "$id"; fi
  done
}

# Sets UPDATE_CTID when this run updates an existing container instead of creating one.
detect_existing() {
  [[ "$FORCE_NEW" != yes ]] || return 0
  local found=() id
  mapfile -t found < <(proxer_containers)
  if [[ -n "${PROXER_CTID:-}" ]]; then
    for id in "${found[@]}"; do
      if [[ "$id" == "$PROXER_CTID" ]]; then UPDATE_CTID="$id"; fi
    done
    return 0 # another ID: a new container (validate refuses an ID that is in use)
  fi
  [[ ${#found[@]} -gt 0 ]] || return 0
  if [[ "$UNATTENDED" == yes ]]; then
    [[ ${#found[@]} -eq 1 ]] ||
      die "Several Proxer containers (${found[*]}): name one with PROXER_CTID, or use --new for another install."
    UPDATE_CTID="${found[0]}"
    return 0
  fi
  local items=() choice
  for id in "${found[@]}"; do
    items+=("$id" "Update the Proxer container $id ($(pct config "$id" | sed -n 's/^hostname: //p'))")
  done
  items+=("new" "Install another Proxer in a new container")
  choice="$(wt --title "$APP is already installed" --menu \
    "This host already has a Proxer container. Updating keeps the workspace, settings and secrets, and saves a rollback point first." \
    16 76 4 "${items[@]}")" || die "Cancelled."
  if [[ "$choice" != new ]]; then UPDATE_CTID="$choice"; fi
}

ct_proxer_version() {
  local v
  v="$(pct exec "$CTID" -- /usr/local/bin/proxer version 2>/dev/null | tr -d '\r' | tail -n 1 || true)"
  if [[ "$v" =~ ^[0-9]+\.[0-9]+ ]]; then echo "$v"; else echo unknown; fi
}

# A snapshot of the whole container: the rollback for everything, also outside Proxer (system
# packages). Not every storage can do it, so it is tried and the update goes on without it.
snapshot_container() {
  [[ "$PROXER_SNAPSHOT" == yes ]] || return 0
  local name old
  name="${SNAPSHOT_PREFIX}$(date +%Y%m%d-%H%M%S)"
  msg_info "Taking the snapshot $name of container $CTID"
  if pct snapshot "$CTID" "$name" --description "Proxer $1 before the update by proxer.sh" >/dev/null 2>&1; then
    SNAPSHOT="$name"
    msg_ok "Snapshot $name (back to it with: pct rollback $CTID $name)"
  else
    msg_warn "No snapshot (the container's storage cannot do it); the rollback point inside the container is still saved"
    return 0
  fi
  # Only this script's own snapshots, and only the older ones.
  while IFS= read -r old; do
    [[ -n "$old" ]] || continue
    pct delsnapshot "$CTID" "$old" >/dev/null 2>&1 || msg_warn "Could not remove the old snapshot $old"
  done < <(pct listsnapshot "$CTID" 2>/dev/null | grep -oE "${SNAPSHOT_PREFIX}[0-9]{8}-[0-9]{6}" | sort -u | head -n "-$SNAPSHOT_KEEP")
}

update_existing() {
  CTID="$UPDATE_CTID"
  SNAPSHOT=""
  local before after target envs=() rc=0
  if [[ "$(pct status "$CTID" 2>/dev/null)" != *running* ]]; then
    msg_info "Starting container $CTID"
    pct start "$CTID"
    sleep 5
  fi
  pct exec "$CTID" -- test -x /opt/proxer/venv/bin/proxer ||
    die "Container $CTID is tagged 'proxer' but holds no Proxer install. Use --new, or PROXER_CTID for another container."
  before="$(ct_proxer_version)"
  # Like a new install: the latest release unless another one is named. (Inside the container,
  # a plain `proxer-update` stays on a pinned release instead.)
  target="the latest release"
  if [[ -n "$PROXER_SOURCE" ]]; then
    [[ -f "$PROXER_SOURCE/install/proxer-install.sh" ]] || die "--source $PROXER_SOURCE is not a Proxer checkout."
    target="the local source $PROXER_SOURCE"
  elif [[ -n "$PROXER_VERSION" ]]; then
    target="release $PROXER_VERSION"
    envs+=("PROXER_VERSION=$PROXER_VERSION")
  elif [[ -n "$PROXER_REF" ]]; then
    target="branch $PROXER_REF"
    envs+=("PROXER_REF=$PROXER_REF")
  else
    envs+=("PROXER_VERSION=latest")
  fi
  if [[ -z "$PROXER_SOURCE" ]] && ! pct exec "$CTID" -- test -d /opt/proxer/src/.git; then
    die "Container $CTID was installed from a local checkout (--source), so it cannot fetch a release itself. Update it the same way: bash proxer.sh --source <checkout of the new version>"
  fi
  if [[ "$UNATTENDED" != yes ]]; then
    wt --title "Update $APP?" --yesno "Container:   $CTID\nInstalled:   Proxer $before\nUpdate to:   $target\n\nBefore anything changes, a snapshot of the container is taken (where the storage can) and a rollback point is saved inside it. Proxer is offline for about a minute. If the update fails, the old version is put back automatically." 16 76 || die "Cancelled."
  else
    printf '   Updating the Proxer container %s (Proxer %s) to %s\n' "$CTID" "$before" "$target"
  fi
  snapshot_container "$before"

  echo
  msg_info "Updating Proxer inside the container (this takes a few minutes)"
  envs+=("PROXER_HOST_INSTALL=yes")
  if [[ -n "$PROXER_SOURCE" ]]; then
    tar -czf "$TMP/src.tar.gz" -C "$PROXER_SOURCE" \
      --exclude=.git --exclude=node_modules --exclude=.venv --exclude=workspace \
      --exclude=backend/proxer/static --exclude='__pycache__' .
    pct push "$CTID" "$TMP/src.tar.gz" /root/proxer-src.tar.gz
    pct push "$CTID" "$PROXER_SOURCE/install/proxer-install.sh" /root/proxer-install.sh --perms 0755
    pct exec "$CTID" -- env "${envs[@]}" PROXER_SOURCE_TARBALL=/root/proxer-src.tar.gz bash /root/proxer-install.sh || rc=$?
    pct exec "$CTID" -- rm -f /root/proxer-install.sh /root/proxer-src.tar.gz || true
  else
    pct exec "$CTID" -- env "${envs[@]}" /usr/local/bin/proxer-update || rc=$?
  fi
  after="$(ct_proxer_version)"
  echo
  if [[ $rc -ne 0 ]]; then
    msg_error "The update failed. Container $CTID runs Proxer $after (the installer puts the old version back; see its output above)."
    [[ -z "$SNAPSHOT" ]] || printf '   Snapshot:   pct rollback %s %s   (the whole container as it was before)\n' "$CTID" "$SNAPSHOT"
    exit 1
  fi
  if [[ "$before" == "$after" ]]; then
    msg_ok "${BD}$APP $after is installed again${CL} (container $CTID was already on this version)"
  else
    msg_ok "${BD}$APP is updated from $before to $after${CL} (container $CTID)"
  fi
  printf '\n   Web UI:     as before (workspace, settings, secrets and login are kept)\n'
  if pct exec "$CTID" -- test -x /usr/local/bin/proxer-rollback 2>/dev/null; then
    printf '   Rollback:   pct exec %s -- proxer-rollback   (Proxer as it was before this update)\n' "$CTID"
  else
    msg_warn "Proxer $after has no proxer-rollback yet (it comes with 0.10.1)"
  fi
  [[ -z "$SNAPSHOT" ]] || printf '   Snapshot:   pct rollback %s %s   (the whole container)\n' "$CTID" "$SNAPSHOT"
  echo
  pct exec "$CTID" -- /usr/local/bin/proxer doctor 2>/dev/null | sed 's/^/  /' || true
  echo
}

# --- Proxer inside the container ----------------------------------------------------------
install_proxer() {
  local script="$TMP/proxer-install.sh" envs=()
  if [[ -n "$PROXER_SOURCE" ]]; then
    [[ -f "$PROXER_SOURCE/install/proxer-install.sh" ]] || die "--source $PROXER_SOURCE is not a Proxer checkout."
    cp "$PROXER_SOURCE/install/proxer-install.sh" "$script"
    msg_info "Packing the local source $PROXER_SOURCE"
    tar -czf "$TMP/src.tar.gz" -C "$PROXER_SOURCE" \
      --exclude=.git --exclude=node_modules --exclude=.venv --exclude=workspace \
      --exclude=backend/proxer/static --exclude='__pycache__' .
    pct push "$CTID" "$TMP/src.tar.gz" /root/proxer-src.tar.gz
    envs+=("PROXER_SOURCE_TARBALL=/root/proxer-src.tar.gz")
    msg_ok "Copied the local source into the container"
  elif [[ -n "$SCRIPT_DIR" && -f "$SCRIPT_DIR/proxer-install.sh" ]]; then
    cp "$SCRIPT_DIR/proxer-install.sh" "$script" # the container still clones PROXER_REPO
  else
    curl -fsSL -o "$script" "$PROXER_RAW/install/proxer-install.sh" ||
      die "Could not download $PROXER_RAW/install/proxer-install.sh (is the repository public?)"
  fi
  pct push "$CTID" "$script" /root/proxer-install.sh --perms 0755
  envs+=(
    "PROXER_REPO=$PROXER_REPO" "PROXER_VERSION=$PROXER_VERSION" "PROXER_REF=$PROXER_REF" "PROXER_PORT=$PORT"
    "PROXER_BACKUP_ENCRYPT=$PROXER_BACKUP_ENCRYPT" "PROXER_HOST_INSTALL=yes"
    "PROXER_HTTPS_PORT=$HTTPS_PORT" "PROXER_TLS=$TLS" "PROXER_SEED_POOL=$POOL"
    "PROXER_SEED_ENDPOINT=https://$(host_ip "$BRIDGE"):8006/" "PROXER_SEED_NODE=$NODE"
    "PROXER_SEED_STORAGE=${VM_STORAGE:-local-lvm}" "PROXER_SEED_BRIDGE=$BRIDGE"
  )
  envs+=("PROXER_STORAGE_MOUNT=$STORAGE_MOUNT")
  echo
  msg_info "Installing Proxer inside the container (this takes a few minutes)"
  pct exec "$CTID" -- env "${envs[@]}" bash /root/proxer-install.sh
  pct exec "$CTID" -- rm -f /root/proxer-install.sh /root/proxer-src.tar.gz
}

finish() {
  local ip url
  ip="$(ct_ip)"
  url="http://${ip}:${PORT}"
  [[ "$TLS" == yes ]] && url="https://${ip}:${HTTPS_PORT}"
  pct set "$CTID" --description "Proxer: $url — the homelab brain for this Proxmox. Update with: pct exec $CTID -- proxer-update" >/dev/null
  echo
  msg_ok "${BD}$APP is ready${CL}"
  printf '\n   Web UI:     %s%s%s\n' "$BL" "$url" "$CL"
  if pct exec "$CTID" -- test -s /root/proxer.creds 2>/dev/null; then
    printf '   Login:      %s\n' "$(pct exec "$CTID" -- cat /root/proxer.creds | sed 's/^Proxer admin password: /admin password /')"
    printf '               (shown once and not kept; set a new one with: pct exec %s -- proxer passwd)\n' "$CTID"
    pct exec "$CTID" -- shred -u /root/proxer.creds 2>/dev/null || pct exec "$CTID" -- rm -f /root/proxer.creds
  fi
  # As the service user (it owns /etc/proxer): root does not read from there.
  local backup_pass=""
  backup_pass="$(pct exec "$CTID" -- runuser -u proxer -- head -n 1 /etc/proxer/backup.pass 2>/dev/null || true)"
  if [[ -n "$backup_pass" ]]; then
    printf '   Backups:    encrypted with the passphrase %s\n' "$backup_pass"
    printf '               Store it somewhere else now (password manager): it is in no backup, and without it a\n'
    printf '               backup cannot be restored. In the container it is in /etc/proxer/backup.pass.\n'
  else
    printf '   Backups:    NOT encrypted. To encrypt them: pct exec %s -- proxer backup --set-passphrase\n' "$CTID"
  fi
  [[ "$TLS" == yes ]] && printf '   Certificate: self-signed; your browser warns once. Replace /etc/proxer/tls/proxer.{crt,key} with your own.\n' 
  printf '   Shell:      pct enter %s\n' "$CTID"
  printf '   Update:     run this script again (it finds this container, saves a rollback point and updates),\n'
  printf '               or: pct exec %s -- proxer-update   (a fixed release: env PROXER_VERSION=X.Y.Z proxer-update)\n' "$CTID"
  printf '   Workspace:  /var/lib/proxer/workspace (git repo: vms/, images/, modules/, schedules.yaml)\n'
  printf '   API token:  pct exec %s -- proxer token create my-laptop\n' "$CTID"
  echo
  pct exec "$CTID" -- /usr/local/bin/proxer doctor 2>/dev/null | sed 's/^/  /' || true
  printf '\n   Next: open the web UI, check Settings > "Ready to deploy?", build the ubuntu-24.04\n'
  printf '   image under Images, then click together your first VM (Plan, then Deploy).\n\n'
}

main() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -y | --yes) UNATTENDED=yes ;;
      --advanced) ADVANCED=yes ;;
      --source)
        PROXER_SOURCE="$(cd "${2:?--source needs a directory}" && pwd)"
        shift
        ;;
      --new) FORCE_NEW=yes ;;
      --fix-permissions)
        FIX_CTID="${2:?--fix-permissions needs the container ID}"
        shift
        ;;
      -h | --help) usage ;;
      *) die "Unknown option: $1 (see --help)" ;;
    esac
    shift
  done
  [[ "$UNATTENDED" == yes || -n "$FIX_CTID" ]] || header
  if [[ -n "$FIX_CTID" ]]; then UNATTENDED=yes; fi
  preflight
  command -v jq >/dev/null || { msg_info "Installing jq"; apt-get install -y -qq jq >/dev/null; }
  if [[ -n "$FIX_CTID" ]]; then
    CTID="$FIX_CTID"
    BRIDGE="${PROXER_BRIDGE:-vmbr0}"
    STORAGE_PATH="$(pvesh get "/storage/$STORAGE_ID" --output-format json 2>/dev/null | jq -r '.path // empty')"
    [[ -n "$STORAGE_PATH" ]] || STORAGE_PATH="${PROXER_STORAGE_PATH:-/var/lib/proxer-storage}"
    fix_permissions
  fi
  detect_existing
  if [[ -n "$UPDATE_CTID" ]]; then
    update_existing
    exit 0
  fi
  defaults
  choose_settings
  validate
  [[ "$UNATTENDED" == yes ]] && summary | sed 's/^/   /'
  setup_storage
  download_template
  create_container
  create_token
  install_proxer
  share_storage
  build_templates
  finish
}

main "$@"
