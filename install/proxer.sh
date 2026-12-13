#!/usr/bin/env bash
# Proxer LXC installer. Run on the Proxmox VE host as root:
#
#   bash -c "$(curl -fsSL https://github.com/Bernotese/proxer/-/raw/main/install/proxer.sh)"
#
# Creates an unprivileged Debian LXC, creates a Proxmox API token for Terraform, and installs
# Proxer, Terraform and Ansible inside the container (install/proxer-install.sh).
#
# Options:
#   -y, --yes        use the defaults without asking (unattended)
#   --advanced       go straight to the advanced settings
#   --source DIR     install from a local Proxer checkout instead of git (DIR = repo root)
#   -h, --help       show this help
#
# Every setting can also be given as an environment variable, e.g.
#   PROXER_CTID=150 PROXER_IP=192.168.1.20/24 PROXER_GW=192.168.1.1 bash proxer.sh -y
# PROXER_CTID PROXER_HOSTNAME PROXER_CORES PROXER_RAM (MiB) PROXER_DISK (GiB) PROXER_STORAGE
# PROXER_TEMPLATE_STORAGE PROXER_BRIDGE PROXER_VLAN PROXER_IP (dhcp or CIDR) PROXER_GW
# PROXER_PORT PROXER_TOKEN (yes/no) PROXER_VM_STORAGE PROXER_TEMPLATES (yes/no) PROXER_REPO
# PROXER_REF PROXER_RAW
set -Eeuo pipefail

APP="Proxer"
PROXER_REPO="${PROXER_REPO:-https://github.com/Bernotese/proxer.git}"
PROXER_REF="${PROXER_REF:-main}"
PROXER_RAW="${PROXER_RAW:-https://github.com/Bernotese/proxer/-/raw/${PROXER_REF}}"
PROXER_SOURCE="${PROXER_SOURCE:-}"
# Set when this script runs from a file (a checkout) rather than `bash -c "$(curl …)"`.
SCRIPT_DIR=""
[[ -f "${BASH_SOURCE[0]:-}" ]] && SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNATTENDED="${PROXER_UNATTENDED:-no}"
ADVANCED=no

TOKEN_USER="proxer@pve"
TOKEN_NAME="proxer"
ROLE="Proxer"
# What the bpg/proxmox provider needs to clone and configure VMs. Privileges this PVE
# version does not know (they differ between 8 and 9) are dropped automatically.
ROLE_PRIVS=(
  Datastore.Allocate Datastore.AllocateSpace Datastore.AllocateTemplate Datastore.Audit
  Pool.Allocate Pool.Audit SDN.Use Sys.Audit Sys.Console Sys.Modify
  VM.Allocate VM.Audit VM.Clone VM.Config.CDROM VM.Config.Cloudinit VM.Config.CPU
  VM.Config.Disk VM.Config.HWType VM.Config.Memory VM.Config.Network VM.Config.Options
  VM.Console VM.Migrate VM.Monitor VM.PowerMgmt VM.GuestAgent.Audit VM.GuestAgent.Unrestricted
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
  ${BD}Click together VMs on Proxmox, get Terraform + Ansible.${CL}

EOF
}

usage() {
  cat <<'EOF'
Usage: proxer.sh [-y|--yes] [--advanced] [--source DIR]

  -y, --yes      use the defaults (or PROXER_* variables) without asking
  --advanced     go straight to the advanced settings
  --source DIR   install from a local Proxer checkout instead of git

Settings as environment variables: PROXER_CTID PROXER_HOSTNAME PROXER_CORES
PROXER_RAM (MiB) PROXER_DISK (GiB) PROXER_STORAGE PROXER_TEMPLATE_STORAGE
PROXER_BRIDGE PROXER_VLAN PROXER_IP (dhcp or CIDR) PROXER_GW PROXER_PORT
PROXER_TOKEN (yes/no) PROXER_VM_STORAGE PROXER_TEMPLATES (yes/no: build the
cloud-init templates 9000/9001) PROXER_REPO PROXER_REF PROXER_RAW
EOF
  exit 0
}

# --- checks & detection -----------------------------------------------------------
preflight() {
  [[ $(id -u) -eq 0 ]] || die "Run this script as root on the Proxmox VE host."
  if ! command -v pct >/dev/null || ! command -v pveversion >/dev/null; then die "This is not a Proxmox VE host (pct not found)."; fi
  local major
  major="$(pveversion | sed -n 's|^pve-manager/\([0-9]*\).*|\1|p')"
  [[ -n "$major" && "$major" -ge 8 ]] || die "Proxmox VE 8 or newer is required (found: $(pveversion))."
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
  ask PORT "Web UI" "Port of the Proxer web UI:"
  # shellcheck disable=SC2046
  [[ -z "$VM_STORAGE" ]] || pick VM_STORAGE "VM defaults" "Default storage for the VMs Proxer creates:" $(storages_for images)
  if wt --title "API token" --yesno "Create the Proxmox user $TOKEN_USER with an API token for Terraform and store it in the container?\n\nWithout it you add a token by hand later." 12 64; then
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

summary() {
  cat <<EOF
Container ID:   $CTID
Hostname:       $CT_HOSTNAME
CPU / RAM:      $CORES cores / $RAM MiB
Disk:           $DISK GiB on $STORAGE
Network:        $BRIDGE${VLAN:+ (VLAN $VLAN)}, $IP${GW:+ via $GW}
Web UI port:    $PORT
API token:      $TOKEN ($TOKEN_USER!$TOKEN_NAME)
VM defaults:    node $NODE, storage ${VM_STORAGE:-?}, bridge $BRIDGE
Source:         ${PROXER_SOURCE:-$PROXER_REPO ($PROXER_REF)}
EOF
}

# --- container ------------------------------------------------------------------------
download_template() {
  msg_info "Updating the LXC template list"
  pveam update >/dev/null 2>&1 || msg_warn "pveam update failed; using the cached list"
  TEMPLATE="$(pveam available --section system | awk '{print $2}' | grep -E '^debian-1[23]-standard_.*_(amd64|arm64)\.tar\.(zst|gz|xz)$' | sort -V | tail -1)"
  [[ -n "$TEMPLATE" ]] || die "No Debian 12/13 template found in 'pveam available'."
  if ! pveam list "$TEMPLATE_STORAGE" | grep -q "$TEMPLATE"; then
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
    --onboot 1 --tags proxer \
    --ostype debian \
    --description "Proxer: http://<ip>:$PORT — Terraform + Ansible for this Proxmox. Update with: pct exec $CTID -- proxer-update" \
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

# --- Proxmox API token ----------------------------------------------------------------
create_token() {
  if [[ "$TOKEN" != yes ]]; then
    msg_warn "Skipped the API token; put PROXMOX_VE_API_TOKEN into /etc/proxer/secrets.env in the container."
    return
  fi
  msg_info "Creating Proxmox user $TOKEN_USER, role $ROLE and API token"
  local known privs=() p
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
  pveum user list --output-format json | jq -e --arg u "$TOKEN_USER" '.[] | select(.userid==$u)' >/dev/null ||
    pveum user add "$TOKEN_USER" --comment "Proxer (Terraform + Ansible LXC $CTID)"
  pveum acl modify / --users "$TOKEN_USER" --roles "$ROLE"
  if pveum user token list "$TOKEN_USER" --output-format json | jq -e --arg t "$TOKEN_NAME" '.[] | select(.tokenid==$t)' >/dev/null; then
    msg_warn "Token $TOKEN_USER!$TOKEN_NAME existed; replacing it (an older Proxer using it stops working)"
    pveum user token remove "$TOKEN_USER" "$TOKEN_NAME"
  fi
  local secret
  secret="$(pveum user token add "$TOKEN_USER" "$TOKEN_NAME" --privsep 0 --comment "Proxer LXC $CTID" --output-format json | jq -r .value)"
  [[ -n "$secret" && "$secret" != null ]] || die "Could not read the new token secret."
  (
    umask 077
    printf '# Proxmox API token for Terraform, created by the Proxer installer.\nPROXMOX_VE_API_TOKEN=%s!%s=%s\n' \
      "$TOKEN_USER" "$TOKEN_NAME" "$secret" >"$TMP/secrets.env"
  )
  pct exec "$CTID" -- install -d -m 0750 /etc/proxer
  pct push "$CTID" "$TMP/secrets.env" /etc/proxer/secrets.env --perms 0600
  rm -f "$TMP/secrets.env"
  msg_ok "Stored the API token $TOKEN_USER!$TOKEN_NAME in the container"
}

# --- cloud-init templates -------------------------------------------------------------------
missing_templates() {
  local id
  for id in 9000 9001; do qm status "$id" >/dev/null 2>&1 || echo "$id"; done
}

build_templates() {
  [[ -n "$(missing_templates)" ]] || return 0
  if [[ -z "$TEMPLATES" ]]; then
    if [[ "$UNATTENDED" == yes ]]; then
      TEMPLATES=no
    elif wt --title "Templates" --yesno "Proxer clones new VMs from cloud-init templates (VM 9000 Debian 12, 9001 Ubuntu 24.04).\n\nDownload the official images, add the QEMU guest agent and create the templates now?" 13 64; then
      TEMPLATES=yes
    else
      TEMPLATES=no
    fi
  fi
  [[ "$TEMPLATES" == yes ]] || { msg_warn "Skipped the templates; create them later with install/proxer-template.sh"; return 0; }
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
    "PROXER_REPO=$PROXER_REPO" "PROXER_REF=$PROXER_REF" "PROXER_PORT=$PORT"
    "PROXER_SEED_ENDPOINT=https://$(host_ip "$BRIDGE"):8006/" "PROXER_SEED_NODE=$NODE"
    "PROXER_SEED_STORAGE=${VM_STORAGE:-local-lvm}" "PROXER_SEED_BRIDGE=$BRIDGE"
  )
  [[ -n "${PROXER_TERRAFORM_VERSION:-}" ]] && envs+=("PROXER_TERRAFORM_VERSION=$PROXER_TERRAFORM_VERSION")
  echo
  msg_info "Installing Proxer inside the container (this takes a few minutes)"
  pct exec "$CTID" -- env "${envs[@]}" bash /root/proxer-install.sh
  pct exec "$CTID" -- rm -f /root/proxer-install.sh /root/proxer-src.tar.gz
}

finish() {
  local ip url
  ip="$(ct_ip)"
  url="http://${ip}:${PORT}"
  pct set "$CTID" --description "Proxer: $url — Terraform + Ansible for this Proxmox. Update with: pct exec $CTID -- proxer-update" >/dev/null
  echo
  msg_ok "${BD}$APP is ready${CL}"
  printf '\n   Web UI:     %s%s%s\n' "$BL" "$url" "$CL"
  if pct exec "$CTID" -- test -s /root/proxer.creds 2>/dev/null; then
    printf '   Login:      %s\n' "$(pct exec "$CTID" -- cat /root/proxer.creds | sed 's/^Proxer admin password: /admin password /')"
    printf '               (also in /root/proxer.creds inside the container; change it with: pct exec %s -- proxer passwd)\n' "$CTID"
  fi
  printf '   Shell:      pct enter %s\n' "$CTID"
  printf '   Update:     pct exec %s -- proxer-update\n' "$CTID"
  printf '   Workspace:  /var/lib/proxer/workspace (git repo with the Terraform + Ansible)\n'
  echo
  pct exec "$CTID" -- /usr/local/bin/proxer doctor 2>/dev/null | sed 's/^/  /' || true
  if [[ -n "$(missing_templates)" ]]; then
    printf '\n   Next: create the cloud-init templates (bash install/proxer-template.sh on this host)\n'
    printf '   or point the templates in Settings at your own, then click together your first VM.\n\n'
  else
    printf '\n   Next: open the web UI, check Settings > "Ready to deploy?", and add your first VM.\n\n'
  fi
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
      -h | --help) usage ;;
      *) die "Unknown option: $1 (see --help)" ;;
    esac
    shift
  done
  [[ "$UNATTENDED" == yes ]] || header
  preflight
  command -v jq >/dev/null || { msg_info "Installing jq"; apt-get install -y -qq jq >/dev/null; }
  defaults
  choose_settings
  validate
  [[ "$UNATTENDED" == yes ]] && summary | sed 's/^/   /'
  download_template
  create_container
  create_token
  install_proxer
  build_templates
  finish
}

main "$@"
