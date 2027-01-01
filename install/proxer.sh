#!/usr/bin/env bash
# Proxer LXC installer. Run on the Proxmox VE host as root:
#
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/Bernotese/proxer/main/install/proxer.sh)"
#
# Creates an unprivileged Debian LXC, a Proxmox API token for Proxer, and the directory storage
# "proxer" (snippets + import, bind-mounted into the container for image builds), then installs
# Proxer inside the container (install/proxer-install.sh). Proxmox VE 8.4+ or 9.
#
# Least privilege: the token (privilege separated) gets the role "Proxer" only on the pool
# "proxer" (every VM and template Proxer creates goes there), the VM storages, the Proxer storage,
# the node (Sys.Audit) and the local SDN zone (bridges). Not on /, so it cannot touch other VMs, and
# it has no Sys.Modify and no guest-agent exec. A second role, "ProxerRead" on /vms and /pool, can only read
# what other VMs are and whose pool they are in (VM.Audit, Pool.Audit), so that Proxer lists them; PROXER_READ_ALL=no leaves it out.
#
# Options:
#   -y, --yes                use the defaults (or PROXER_* variables) without asking (unattended)
#   --source DIR             install from a local Proxer checkout instead of git (DIR = repo root)
#   --fix-permissions CTID   for an existing Proxer container: narrow the role, pool and ACLs to the
#                            above, pin the Proxmox CA and move Proxer's VMs and templates into the pool
#   -h, --help               show this help
#
# Without -y the script shows one settings form in the terminal (whiptail): every setting below
# with its value, changed by selecting it. Every setting can also be given as an environment
# variable; the form then starts with that value, and with -y nothing is asked at all, e.g.
#   PROXER_CTID=150 PROXER_IP=192.168.1.20/24 PROXER_GW=192.168.1.1 bash proxer.sh -y
# PROXER_CTID PROXER_HOSTNAME PROXER_CORES PROXER_RAM (MiB) PROXER_DISK (GiB) PROXER_STORAGE
# PROXER_TEMPLATE_STORAGE PROXER_BRIDGE PROXER_VLAN PROXER_IP (dhcp or CIDR) PROXER_GW
# PROXER_PORT (HTTP, redirects to HTTPS) PROXER_HTTPS_PORT PROXER_TLS (yes/no) PROXER_POOL (default proxer)
# PROXER_TOKEN (yes/no) PROXER_VM_STORAGE PROXER_TEMPLATES (yes/no, legacy templates)
# PROXER_STORAGE_ID (default proxer) PROXER_STORAGE_PATH (default /var/lib/proxer-storage)
# PROXER_REPO (git URL; default: the origin of the checkout this script runs from, else the main
# repository) PROXER_REPO_TOKEN (access token, only for a private repository) PROXER_RAW
# PROXER_VERSION           release to install: latest (default, the newest tag vX.Y.Z) or e.g. 0.10.0
# PROXER_REF               development only: a branch instead of a release
# PROXER_BACKUP_ENCRYPT    yes (default): backups are encrypted, the passphrase is shown once at the end
# PROXER_RESTORE_NET       yes (default): also make the network of the restore tests, a bridge vmbrtest without
#                          a port and without an address, and a card on it for the container
# PROXER_READ_ALL          yes (default): Proxer sees every VM and container of the cluster and lists those that are
#                          not its own, read only. With --fix-permissions only when it is given as yes
# PROXER_VERIFY            how what is downloaded is checked before it runs, against the manifest
#                          (SHA256SUMS) of its release and the manifest's signature: auto (default;
#                          a release from before releases were signed passes with a warning),
#                          require (only what a signed release names) or no (no check)
# PROXER_RELEASE_URL       where the release files are: <this>/vX.Y.Z/SHA256SUMS (default: the
#                          release downloads of a repository on github.com)
set -Eeuo pipefail

APP="Proxer"
DEFAULT_REPO="https://github.com/Bernotese/proxer.git"
PROXER_REPO="${PROXER_REPO:-}"
PROXER_REPO_TOKEN="${PROXER_REPO_TOKEN:-}"
PROXER_VERSION="${PROXER_VERSION:-}"
PROXER_REF="${PROXER_REF:-}"
PROXER_BACKUP_ENCRYPT="${PROXER_BACKUP_ENCRYPT:-yes}"
PROXER_VERIFY="${PROXER_VERIFY:-auto}"
PROXER_RESTORE_NET="${PROXER_RESTORE_NET:-yes}"
READ_ALL_GIVEN="${PROXER_READ_ALL:-}"
PROXER_READ_ALL="${PROXER_READ_ALL:-yes}"
PROXER_RELEASE_URL="${PROXER_RELEASE_URL:-}"
# Where the in-container installer is downloaded from when this script does not run from a
# checkout; set_raw fills in the default once the version is known.
PROXER_RAW="${PROXER_RAW:-}"
RAW_GIVEN="$PROXER_RAW"
RAW_REF=main
PROXER_SOURCE="${PROXER_SOURCE:-}"
# Set when this script runs from a file (a checkout) rather than `bash -c "$(curl …)"`.
SCRIPT_DIR=""
[[ -f "${BASH_SOURCE[0]:-}" ]] && SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The repository without credentials, and the credentials (user:password) for it; see split_repo.
REPO_URL=""
REPO_CRED=""
UNATTENDED="${PROXER_UNATTENDED:-no}"
# Directory storage on this host for cloud-init snippets and image imports, shared with the LXC.
STORAGE_ID="${PROXER_STORAGE_ID:-proxer}"
STORAGE_PATH="${PROXER_STORAGE_PATH:-/var/lib/proxer-storage}"
STORAGE_MOUNT=/mnt/proxer-storage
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
READ_ROLE="ProxerRead"  # the same name as in proxer/engine/importer.py, a test compares them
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
Usage: proxer.sh [-y|--yes] [--source DIR] [--new]
       proxer.sh --fix-permissions CTID

Installs Proxer in a new container. Without -y it shows a settings form in the terminal: every
setting with its value (container, network, web UI, version, repository and access token), which
you change by selecting it; "Install" starts. When this host already has a Proxer container, the script
updates that one instead: it takes a snapshot of the container (where Proxmox can), saves a
rollback point inside it and installs the new version. A failed update is put back automatically;
`pct exec CTID -- proxer-rollback` goes back by hand.

  -y, --yes                use the defaults (or PROXER_* variables) without asking
  --source DIR             install from a local Proxer checkout instead of git
  --new                    create a new container even when a Proxer container exists
  --fix-permissions CTID   narrow the Proxmox role of an existing Proxer container to its pool,
                           pin the Proxmox CA and move its VMs and templates into the pool

Settings as environment variables (they prefill the form; with -y nothing is asked): PROXER_CTID PROXER_HOSTNAME PROXER_CORES
PROXER_RAM (MiB) PROXER_DISK (GiB) PROXER_STORAGE PROXER_TEMPLATE_STORAGE
PROXER_BRIDGE PROXER_VLAN PROXER_IP (dhcp or CIDR) PROXER_GW PROXER_PORT (HTTP,
redirects) PROXER_HTTPS_PORT PROXER_TLS (yes/no) PROXER_POOL PROXER_TOKEN (yes/no) PROXER_VM_STORAGE PROXER_TEMPLATES (yes/no: also build the
legacy templates 9000/9001 with install/proxer-template.sh; images are normally built
in the web UI) PROXER_STORAGE_ID PROXER_STORAGE_PATH PROXER_REPO (git URL; default: the origin of the
checkout this script runs from) PROXER_REPO_TOKEN (access token for a private repository) PROXER_RAW
PROXER_VERSION (latest (default) or a release such as 0.10.0) PROXER_REF (development: a
branch instead of a release) PROXER_BACKUP_ENCRYPT (yes/no: encrypted backups, default yes)
PROXER_RESTORE_NET (yes/no: the bridge vmbrtest for restore tests, which leads nowhere, default yes)
PROXER_READ_ALL (yes/no: Proxer lists the VMs and containers that are not its own, read only, default yes)
PROXER_VERIFY (auto/require/no: the check of what is downloaded against the manifest of its release)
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
  if [[ "$UNATTENDED" != yes ]] && ! [[ -t 0 && -t 1 ]]; then
    die "The settings form needs a terminal. For a run without one use --yes with PROXER_* variables (see --help)."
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
  RAM="${PROXER_RAM:-3072}"  # a limit, not a reservation; the model of the AI mode needs 1.7 GB of it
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

# Prints what is wrong with the settings (the first problem) and returns 1, or returns 0.
check_settings() {
  local problem=""
  if ! [[ "$CTID" =~ ^[0-9]+$ && "$CTID" -ge 100 ]]; then
    problem="Container ID must be a number >= 100 (got '$CTID')."
  elif pct status "$CTID" >/dev/null 2>&1 || qm status "$CTID" >/dev/null 2>&1; then
    problem="ID $CTID is already in use."
  elif ! [[ "$CT_HOSTNAME" =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?$ ]]; then
    problem="Invalid hostname '$CT_HOSTNAME'."
  elif ! [[ "$CORES" =~ ^[0-9]+$ && "$CORES" -ge 1 ]]; then
    problem="Cores must be a positive number."
  elif ! [[ "$RAM" =~ ^[0-9]+$ && "$RAM" -ge 1024 ]]; then
    problem="RAM must be at least 1024 MiB (the UI build needs it)."
  elif ! [[ "$DISK" =~ ^[0-9]+$ && "$DISK" -ge 4 ]]; then
    problem="Disk must be at least 4 GiB."
  elif [[ -z "$STORAGE" ]]; then
    problem="No storage for containers (content 'rootdir') found."
  elif [[ -z "$TEMPLATE_STORAGE" ]]; then
    problem="No storage for templates (content 'vztmpl') found."
  elif ! ip link show "$BRIDGE" >/dev/null 2>&1; then
    problem="Bridge '$BRIDGE' does not exist."
  elif ! [[ -z "$VLAN" || "$VLAN" =~ ^[0-9]+$ ]]; then
    problem="VLAN must be a number."
  elif [[ "$IP" != dhcp ]] && ! [[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+/[0-9]+$ ]]; then
    problem="IP must be 'dhcp' or CIDR like 192.168.1.20/24."
  elif [[ "$IP" != dhcp && -z "$GW" ]]; then
    problem="A static IP needs a gateway (PROXER_GW)."
  elif [[ -n "$GW" ]] && ! [[ "$GW" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    problem="Gateway must be an IPv4 address (got '$GW')."
  elif ! [[ "$PORT" =~ ^[0-9]+$ && "$PORT" -ge 1 && "$PORT" -le 65535 ]]; then
    problem="Invalid port '$PORT'."
  elif ! [[ "$HTTPS_PORT" =~ ^[0-9]+$ && "$HTTPS_PORT" -ge 1 && "$HTTPS_PORT" -le 65535 ]]; then
    problem="Invalid port '$HTTPS_PORT'."
  elif [[ "$TLS" == yes && "$PORT" == "$HTTPS_PORT" ]]; then
    problem="The HTTP and the HTTPS port must differ."
  elif ! [[ "$POOL" =~ ^[A-Za-z][A-Za-z0-9._-]*$ ]]; then
    problem="Invalid pool name '$POOL'."
  elif [[ -n "$PROXER_VERSION" && "$PROXER_VERSION" != latest ]] && ! [[ "$PROXER_VERSION" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    problem="Version must be 'latest' or a release like 0.10.2 (got '$PROXER_VERSION')."
  elif [[ -z "$PROXER_SOURCE" && -z "$REPO_URL" ]]; then
    problem="The repository URL is empty."
  elif [[ "$REPO_CRED" == *[[:space:]/@]* ]]; then
    problem="The access token must not contain spaces, '/' or '@'."
  fi
  [[ -z "$problem" ]] && return 0
  echo "$problem"
  return 1
}

validate() {
  local problem
  problem="$(check_settings)" || die "$problem"
}

# --- repository, access token, version ------------------------------------------------
# PROXER_REPO may carry credentials (https://user:token@host/path). They are kept apart, so that
# the form, the summary and the log never show them.
split_repo() {
  if [[ "$PROXER_REPO" =~ ^(https?://)([^/@]+)@(.*)$ ]]; then
    REPO_URL="${BASH_REMATCH[1]}${BASH_REMATCH[3]}"
    REPO_CRED="${BASH_REMATCH[2]}"
  else
    REPO_URL="$PROXER_REPO"
  fi
}

join_repo() {
  if [[ -n "$REPO_CRED" && "$REPO_URL" =~ ^(https?://)(.*)$ ]]; then
    PROXER_REPO="${BASH_REMATCH[1]}${REPO_CRED}@${BASH_REMATCH[2]}"
  else
    PROXER_REPO="$REPO_URL"
  fi
}

# Without PROXER_REPO: the origin of the checkout this script runs from (with the credentials it
# was cloned with, so a private repository needs no second token), else the main repository.
init_repo() {
  local origin=""
  if [[ -z "$PROXER_REPO" && -n "$SCRIPT_DIR" ]] && command -v git >/dev/null; then
    origin="$(git -C "$SCRIPT_DIR" remote get-url origin 2>/dev/null || true)"
    [[ "$origin" =~ ^https?:// ]] && PROXER_REPO="$origin"
  fi
  PROXER_REPO="${PROXER_REPO:-$DEFAULT_REPO}"
  split_repo
  if [[ -n "$PROXER_REPO_TOKEN" ]]; then REPO_CRED="x-access-token:$PROXER_REPO_TOKEN"; fi
  join_repo
}

# The tag of a pinned version, else main (or the development branch). The installer downloaded
# from there only fetches the release; the installer inside the release then takes over (see
# use_release_installer in proxer-install.sh).
set_raw() {
  if [[ "$PROXER_VERSION" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    RAW_REF="v${PROXER_VERSION#v}"
  else
    RAW_REF="${PROXER_REF:-main}"
  fi
  PROXER_RAW="${RAW_GIVEN:-$(raw_base)/${RAW_REF}}"
}

# Where single files of the repository are served: raw.githubusercontent.com for a repository on
# github.com, <repository>/raw for other hosts. PROXER_RAW overrides the whole address.
raw_base() {
  local base="${REPO_URL%/}"
  [[ "$base" =~ ^https?:// ]] || base="${DEFAULT_REPO}"
  base="${base%.git}"
  if [[ "$base" =~ ^https?://(www\.)?github\.com/(.+)$ ]]; then
    echo "https://raw.githubusercontent.com/${BASH_REMATCH[2]}"
  else
    echo "$base/raw"
  fi
}

# curl with the repository's credentials, given on stdin so that they are in no process list.
curl_repo() { # curl_repo user|token curl-args...
  local how=$1
  shift
  if [[ -z "$REPO_CRED" ]]; then
    curl -fsSL --max-time 30 "$@"
  elif [[ "$how" == token ]]; then
    printf 'header = "Authorization: Bearer %s"\n' "${REPO_CRED#*:}" | curl -fsSL --max-time 30 -K - "$@"
  else
    printf 'user = "%s"\n' "$REPO_CRED" | curl -fsSL --max-time 30 -K - "$@"
  fi
}

# What the repository offers over git's smart HTTP: fails when it cannot be read (wrong URL,
# private without a valid token). Only for http(s) URLs.
repo_refs() {
  [[ "$REPO_URL" =~ ^https?:// ]] || return 1
  curl_repo user "${REPO_URL%/}/info/refs?service=git-upload-pack" 2>/dev/null | tr -d '\0' | grep -a 'refs/'
}

# The releases of the repository, newest first (without the leading v).
release_tags() {
  repo_refs | grep -aoE 'refs/tags/v[0-9]+\.[0-9]+\.[0-9]+' | sed 's|refs/tags/v||' | sort -urV | head -n 8
}

# One file of the repository at RAW_REF from the raw URL: without credentials (public repositories),
# else with the access token. A login page instead of the script does not count.
fetch_repo_file() { # fetch_repo_file install/x.sh DEST
  if curl -fsSL --max-time 30 -o "$2" "$PROXER_RAW/$1" 2>/dev/null && [[ "$(head -c 2 "$2")" == '#!' ]]; then
    return 0
  fi
  [[ -n "$REPO_CRED" ]] || return 1
  curl_repo token -o "$2" "$PROXER_RAW/$1" 2>/dev/null && [[ "$(head -c 2 "$2")" == '#!' ]]
}

# --- release verification -------------------------------------------------------------
# A release is published with a manifest, SHA256SUMS, that names the sha256 of the installers,
# and with SHA256SUMS.sig, the signature of the manifest.
# The in-container installer is compared with it before it is pushed into the container; that
# one then checks the whole source of the release the same way (see proxer-install.sh).

# For "latest" the in-container installer is the one of the newest release, not the one on main:
# only a release has a manifest. When the tags cannot be read it stays with main.
use_release_raw() {
  [[ -z "$RAW_GIVEN" && "$RAW_REF" == main ]] || return 0
  local newest
  newest="$(release_tags 2>/dev/null | head -n 1 || true)"
  [[ -n "$newest" ]] || return 0
  RAW_REF="v$newest"
  PROXER_RAW="$(raw_base)/$RAW_REF"
}

# Where the files of the releases are downloaded from; fails when that is not known.
release_base() {
  if [[ -n "$PROXER_RELEASE_URL" ]]; then
    echo "${PROXER_RELEASE_URL%/}"
    return
  fi
  # A repository that needs credentials does not serve its release files to a plain download.
  [[ -z "$REPO_CRED" ]] || return 1
  local base="${REPO_URL%/}"
  base="${base%.git}"
  [[ "$base" =~ ^https://(www\.)?github\.com/[^/]+/[^/]+$ ]] || return 1
  echo "$base/releases/download"
}

# >>> release-signers: a copy of install/release-signers, written by .github/scripts/release-signers.sh sync
release_signers() {
  cat <<'SIGNERS'
# The keys that sign Proxer's releases (ssh-keygen allowed_signers format).
#
# A release's manifest, SHA256SUMS, is signed with `ssh-keygen -Y sign -n proxer-release`; the
# signature is SHA256SUMS.sig. Both installers carry a copy of this file and accept a release
# only when one of these keys signed its manifest. The git tag of a release is signed with the same
# key (namespace "git", from 0.28.0 on), for people who check a clone with `git verify-tag`; the
# installers go by the manifest, which covers every file of the tag. After a change here run
#   .github/scripts/release-signers.sh sync
# which writes the copies into install/proxer.sh and install/proxer-install.sh.
#
# One line per key, always with this principal and namespace:
#   release@proxer namespaces="proxer-release,git" ssh-ed25519 AAAA...
#
# The first signed release. From this version on a release without a valid signature is refused;
# older ones pass with a warning (PROXER_VERIFY=auto).
# signed-since: 0.13.0
release@proxer namespaces="proxer-release,git" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEYqL1EUdnfzHC5UXr8YeAGdt3vD1tZ4CK3F0u0iGEJ3
SIGNERS
}
# <<< release-signers

# The one place that decides whether a manifest is authentic: SHA256SUMS.sig must be a signature
# of it by one of the keys this installer carries (release_signers above; nothing that was
# downloaded says which keys count). Returns non-zero, with the reason in SIGNATURE_ERROR, when
# nothing of the release may be used. Otherwise SIGNATURE_STATE is "signed", or "unsigned" with
# the reason in SIGNATURE_NOTE: this installer has no key yet, or the release is from before
# signing began. From the first signed version on, a missing signature is a refusal.
SIGNATURE_STATE=""
SIGNATURE_NOTE=""
SIGNATURE_ERROR=""
verify_manifest_signature() { # verify_manifest_signature MANIFEST BASE-URL TAG WORKDIR
  local manifest="$1" url="$2" tag="$3" dir="$4" since
  SIGNATURE_STATE=unsigned SIGNATURE_NOTE="" SIGNATURE_ERROR=""
  release_signers | grep -vE '^[[:space:]]*(#|$)' >"$dir/signers" || true
  if [[ ! -s "$dir/signers" ]]; then
    SIGNATURE_NOTE="this installer carries no release key yet"
    return 0
  fi
  since="$(release_signers | sed -nE 's/^# signed-since:[[:space:]]*([0-9]+\.[0-9]+\.[0-9]+)[[:space:]]*$/\1/p' | head -n 1)"
  if ! curl -fsSL --proto '=https,file' --max-time 60 -o "$dir/SHA256SUMS.sig" "$url/SHA256SUMS.sig" 2>/dev/null; then
    if [[ -n "$since" && "$(printf '%s\n%s\n' "$since" "${tag#v}" | sort -V | head -n 1)" != "$since" ]]; then
      SIGNATURE_NOTE="a release from before $since, the first signed one"
      return 0
    fi
    SIGNATURE_ERROR="The manifest of $tag has no signature ($url/SHA256SUMS.sig)${since:+; releases are signed from $since on}"
    return 1
  fi
  if ! command -v ssh-keygen >/dev/null; then
    SIGNATURE_ERROR="ssh-keygen (package openssh-client) is needed to check the signature of $tag"
    return 1
  fi
  if ! ssh-keygen -Y verify -f "$dir/signers" -I release@proxer -n proxer-release \
    -s "$dir/SHA256SUMS.sig" <"$manifest" >/dev/null 2>&1; then
    SIGNATURE_ERROR="The signature of the manifest of $tag is not valid: it is not signed by a release key of this installer"
    return 1
  fi
  SIGNATURE_STATE=signed
}

# Something the check has nothing for: a warning, or the end with PROXER_VERIFY=require.
verify_unavailable() {
  [[ "$PROXER_VERIFY" != require ]] || die "$1 (PROXER_VERIFY=require)"
  msg_warn "$1: running it unverified"
}

verify_installer() { # verify_installer FILE: the downloaded install/proxer-install.sh of RAW_REF
  local file="$1" base want got signed
  case "$PROXER_VERIFY" in
    auto | require) ;;
    no)
      msg_warn "Not checking the downloaded installer against its release manifest (PROXER_VERIFY=no)"
      return 0
      ;;
    *) die "PROXER_VERIFY must be auto, require or no (got '$PROXER_VERIFY')" ;;
  esac
  if [[ -n "$RAW_GIVEN" || ! "$RAW_REF" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    verify_unavailable "The in-container installer comes from ${RAW_GIVEN:-the branch $RAW_REF}, not from a release"
    return 0
  fi
  if ! base="$(release_base)"; then
    verify_unavailable "No release files are known for $REPO_URL (PROXER_RELEASE_URL names them)"
    return 0
  fi
  curl -fsSL --proto '=https,file' --max-time 60 -o "$TMP/SHA256SUMS" "$base/$RAW_REF/SHA256SUMS" 2>/dev/null ||
    die "Could not download the manifest $base/$RAW_REF/SHA256SUMS (a release is published a few minutes after its tag; PROXER_VERIFY=no skips the check)"
  verify_manifest_signature "$TMP/SHA256SUMS" "$base/$RAW_REF" "$RAW_REF" "$TMP" ||
    die "$SIGNATURE_ERROR. Nothing was run. (PROXER_VERIFY=no skips the check.)"
  if [[ "$SIGNATURE_STATE" == signed ]]; then
    signed="signed by a release key"
  else
    signed="not signed: $SIGNATURE_NOTE"
    verify_unavailable "The manifest of $RAW_REF is not signed ($SIGNATURE_NOTE)"
  fi
  want="$(sed -nE 's/^([0-9a-f]{64})  proxer-install\.sh$/\1/p' "$TMP/SHA256SUMS" | head -n 1)"
  if [[ -z "$want" ]]; then
    verify_unavailable "The manifest of $RAW_REF does not list the installer (a release from before this check)"
    return 0
  fi
  got="$(sha256sum "$file" | cut -d ' ' -f 1)"
  [[ "$got" == "$want" ]] ||
    die "The downloaded installer of $RAW_REF differs from its release manifest (sha256 $got, expected $want). Nothing was run."
  msg_ok "The installer of $RAW_REF is the one its release manifest names (the manifest is $signed)"
}

# --- settings form ------------------------------------------------------------------
wt() { whiptail --backtitle "Proxer installer" "$@" 3>&1 1>&2 2>&3; }
note() { wt --title "$1" --msgbox "$2" 12 70 || true; }
ask() { # ask VAR "Title" "Question": Cancel keeps the value
  local v
  v="$(wt --title "$2" --inputbox "$3" 11 70 "${!1}")" || return 0
  v="${v#"${v%%[![:space:]]*}"}"
  printf -v "$1" '%s' "${v%"${v##*[![:space:]]}"}"
}
pick() { # pick VAR "Title" "Question" option...
  local var=$1 title=$2 text=$3 v
  shift 3
  if [[ $# -eq 0 ]]; then
    note "$title" "There is nothing to choose from on this host."
    return 0
  fi
  local items=() o
  for o in "$@"; do items+=("$o" ""); done
  v="$(wt --title "$title" --default-item "${!var}" --menu "$text" 16 70 6 "${items[@]}")" || return 0
  printf -v "$var" '%s' "$v"
}
yesno() { # yesno VAR "Title" "Question"
  local def=()
  [[ "${!1}" == yes ]] || def=(--defaultno)
  if wt --title "$2" "${def[@]}" --yesno "$3" 12 70; then printf -v "$1" yes; else printf -v "$1" no; fi
}

edit_ip() {
  local mode
  mode="$(wt --title "IPv4 address" --default-item "$([[ "$IP" == dhcp ]] && echo dhcp || echo static)" \
    --menu "How does the container get its address?" 12 70 2 \
    dhcp "from the DHCP server of the network" static "a fixed address")" || return 0
  if [[ "$mode" == dhcp ]]; then
    IP=dhcp GW=""
    return 0
  fi
  local hostnet
  hostnet="$(ip -4 -o addr show dev "$BRIDGE" 2>/dev/null | awk '{print $4}' | head -1)"
  [[ "$IP" != dhcp ]] || IP=""
  ask IP "IPv4 address" "Address of the container with its prefix length, e.g. 192.168.1.20/24.${hostnet:+\n\nThis host has $hostnet on $BRIDGE.}"
  if [[ -z "$IP" ]]; then
    IP=dhcp GW=""
    return 0
  fi
  [[ -n "$GW" ]] || GW="$(ip -4 route show default 2>/dev/null | awk '/default/ {print $3; exit}')"
  ask GW "Gateway" "Gateway of the container:"
}

edit_token() {
  local t
  t="$(wt --title "Access token" --passwordbox "Access token for the repository (GitHub: a personal access token that can read the repository's contents). Only a private repository needs one.\n\nIt is stored in the container's git remote (root only), so that updates can fetch new releases. Leave it empty to keep what is set now." 15 70)" || return 0
  if [[ -n "$t" ]]; then
    REPO_CRED="x-access-token:$t"
  elif [[ -n "$REPO_CRED" ]] && wt --title "Access token" --defaultno --yesno "Remove the access token that is set?" 8 70; then
    REPO_CRED=""
  fi
}

choose_version() {
  local tags=() items=() t v
  mapfile -t tags < <(release_tags 2>/dev/null || true)
  if [[ ${#tags[@]} -eq 0 ]]; then
    v="$(wt --title "Version" --inputbox "Release to install: 'latest' or a version such as 0.10.2.\n\n(The list of releases could not be read from the repository. Is it private? Then set the access token.)" 13 70 "${PROXER_VERSION:-latest}")" || return 0
  else
    items=(latest "the newest release (now ${tags[0]})")
    for t in "${tags[@]}"; do items+=("$t" ""); done
    items+=(other "type another version")
    v="$(wt --title "Version" --default-item "${PROXER_VERSION:-latest}" --menu "Release to install:" 20 70 10 "${items[@]}")" || return 0
    if [[ "$v" == other ]]; then
      v="$(wt --title "Version" --inputbox "Release to install, e.g. 0.10.2:" 10 70 "")" || return 0
    fi
  fi
  v="${v//[[:space:]]/}"
  v="${v#v}"
  if [[ "$v" != latest ]] && ! [[ "$v" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    note "Version" "'$v' is not a version. Use 'latest' or a release such as 0.10.2."
    return 0
  fi
  PROXER_VERSION="$v"
  PROXER_REF=""
}

# One form with every setting: selecting a line changes it, the cursor then moves on to the next
# line, and "Install" starts. Nothing on the host changes before that.
settings_form() {
  local order=("Container ID" "Hostname" "CPU cores" "Memory (MiB)" "Disk (GiB)" "Disk storage"
    "Template storage" "Bridge" "VLAN tag" "IPv4 address" "Gateway" "HTTPS port" "HTTP port"
    "VM pool" "VM storage" "API token")
  [[ -n "$PROXER_SOURCE" ]] || order+=("Version" "Repository" "Access token")
  order+=("Backups" "Restore tests" "Other machines" "Install")
  local sel="Install" problem items opts key i rows height text
  while true; do
    problem="$(check_settings)" || true
    items=()
    for key in "${order[@]}"; do
      case "$key" in
        "Container ID") items+=("$key" "$CTID") ;;
        "Hostname") items+=("$key" "$CT_HOSTNAME") ;;
        "CPU cores") items+=("$key" "$CORES") ;;
        "Memory (MiB)") items+=("$key" "$RAM") ;;
        "Disk (GiB)") items+=("$key" "$DISK") ;;
        "Disk storage") items+=("$key" "${STORAGE:-none found}") ;;
        "Template storage") items+=("$key" "${TEMPLATE_STORAGE:-none found}") ;;
        "Bridge") items+=("$key" "$BRIDGE") ;;
        "VLAN tag") items+=("$key" "${VLAN:-none}") ;;
        "IPv4 address") items+=("$key" "$IP") ;;
        "Gateway") items+=("$key" "$(if [[ "$IP" == dhcp ]]; then echo "from DHCP"; else echo "${GW:-not set}"; fi)") ;;
        "HTTPS port") items+=("$key" "$(if [[ "$TLS" == yes ]]; then echo "$HTTPS_PORT"; else echo "off (PROXER_TLS=no)"; fi)") ;;
        "HTTP port") items+=("$key" "$PORT$([[ "$TLS" != yes ]] || echo " (redirects to HTTPS)")") ;;
        "VM pool") items+=("$key" "$POOL") ;;
        "VM storage") items+=("$key" "${VM_STORAGE:-none found}") ;;
        "API token") items+=("$key" "$(if [[ "$TOKEN" == yes ]]; then echo "create $TOKEN_USER!$TOKEN_NAME"; else echo "do not create"; fi)") ;;
        "Version") items+=("$key" "$(source_label)") ;;
        "Repository") items+=("$key" "$REPO_URL") ;;
        "Access token") items+=("$key" "$(if [[ -n "$REPO_CRED" ]]; then echo "set"; else echo "none (public repository)"; fi)") ;;
        "Backups") items+=("$key" "$(if [[ "$PROXER_BACKUP_ENCRYPT" == yes ]]; then echo "encrypted"; else echo "not encrypted"; fi)") ;;
        "Restore tests") items+=("$key" "$(if [[ "$PROXER_RESTORE_NET" == yes ]]; then echo "add the bridge vmbrtest for them"; else echo "no network for them"; fi)") ;;
        "Other machines") items+=("$key" "$(if [[ "$PROXER_READ_ALL" == yes ]]; then echo "listed, read only"; else echo "not visible to Proxer"; fi)") ;;
        "Install") items+=("$key" "create the container with these settings") ;;
      esac
    done
    rows="$(tput lines 2>/dev/null || echo 24)"
    [[ "$rows" =~ ^[0-9]+$ && "$rows" -ge 16 ]] || rows=24
    height=$((${#order[@]} + 10))
    [[ "$height" -le $((rows - 2)) ]] || height=$((rows - 2))
    text="Select a setting to change it. \"Install\" creates the container."
    [[ -z "$problem" ]] || text="Fix this first: $problem"
    sel="$(wt --title "$APP: settings of the new container" --ok-button "Select" --cancel-button "Quit" \
      --default-item "$sel" --menu "$text" "$height" 76 $((height - 10)) "${items[@]}")" || die "Cancelled."
    case "$sel" in
      "Container ID") ask CTID "$sel" "ID of the new container (100 or higher, not in use):" ;;
      "Hostname") ask CT_HOSTNAME "$sel" "Hostname of the container:" ;;
      "CPU cores") ask CORES "$sel" "CPU cores:" ;;
      "Memory (MiB)") ask RAM "$sel" "RAM in MiB (at least 1024):" ;;
      "Disk (GiB)") ask DISK "$sel" "Disk size in GiB (at least 4):" ;;
      "Disk storage")
        mapfile -t opts < <(storages_for rootdir)
        pick STORAGE "$sel" "Storage for the container disk:" "${opts[@]}"
        ;;
      "Template storage")
        mapfile -t opts < <(storages_for vztmpl)
        pick TEMPLATE_STORAGE "$sel" "Storage for the Debian container template:" "${opts[@]}"
        ;;
      "Bridge")
        mapfile -t opts < <(ip -o link show type bridge | awk -F': ' '{print $2}' | cut -d@ -f1)
        pick BRIDGE "$sel" "Bridge the container is attached to:" "${opts[@]}"
        ;;
      "VLAN tag") ask VLAN "$sel" "VLAN tag (empty for none):" ;;
      "IPv4 address") edit_ip ;;
      "Gateway")
        if [[ "$IP" == dhcp ]]; then
          note "$sel" "With DHCP the gateway comes from the DHCP server. Set a fixed IPv4 address first."
        else
          ask GW "$sel" "Gateway of the container:"
        fi
        ;;
      "HTTPS port")
        if [[ "$TLS" == yes ]]; then
          ask HTTPS_PORT "$sel" "HTTPS port of the Proxer web UI:"
        else
          note "$sel" "HTTPS is turned off with PROXER_TLS=no; the web UI is served on the HTTP port."
        fi
        ;;
      "HTTP port") ask PORT "$sel" "HTTP port$([[ "$TLS" != yes ]] || echo " (it only redirects to HTTPS)"):" ;;
      "VM pool") ask POOL "$sel" "Proxmox pool for the VMs and templates Proxer creates. Its API token only has rights there:" ;;
      "VM storage")
        mapfile -t opts < <(storages_for images)
        pick VM_STORAGE "$sel" "Default storage for the disks of the VMs Proxer creates:" "${opts[@]}"
        ;;
      "API token") yesno TOKEN "$sel" "Create the Proxmox user $TOKEN_USER with an API token for Proxer and store it in the container?\n\nWithout it you add a token by hand later." ;;
      "Version") choose_version ;;
      "Repository")
        ask REPO_URL "$sel" "Git URL of the Proxer repository (https). The container fetches releases from it:"
        if [[ "$REPO_URL" =~ ^https?://[^/@]+@ ]]; then
          PROXER_REPO="$REPO_URL"
          split_repo
        fi
        ;;
      "Access token") edit_token ;;
      "Backups") yesno PROXER_BACKUP_ENCRYPT "$sel" "Encrypt the daily backups?\n\nThe passphrase is created in the container and shown once at the end. Without it a backup cannot be restored." ;;
      "Other machines") yesno PROXER_READ_ALL "$sel" "May Proxer see the VMs and containers that are not its own?\n\nIt lists them and can link to them. The role $READ_ROLE only reads their configuration and state: Proxer cannot change, start or delete them." ;;
      "Restore tests") yesno PROXER_RESTORE_NET "$sel" "Prepare this host for restore tests?\n\nA test starts a copy of a machine from its backup, on a network of its own. This adds the bridge vmbrtest to /etc/network/interfaces, without a port and without an address, and a second network card on it for the container. Tests only run when you start or schedule them." ;;
      "Install")
        if problem="$(check_settings)"; then
          repo_ok && return 0
        else
          note "Not yet" "$problem"
        fi
        continue
        ;;
    esac
    # A fixed address asks for the gateway right away.
    if [[ "$sel" == "IPv4 address" ]]; then sel="Gateway"; fi
    for i in "${!order[@]}"; do
      if [[ "${order[$i]}" == "$sel" ]]; then sel="${order[$((i + 1))]}"; break; fi
    done
  done
}

# Is the repository readable with what was entered? Found out now and not after the container exists.
repo_ok() {
  [[ -z "$PROXER_SOURCE" && "$REPO_URL" =~ ^https?:// ]] || return 0
  repo_refs >/dev/null 2>&1 && return 0
  local why="$REPO_URL cannot be read from this host"
  if [[ -n "$REPO_CRED" ]]; then why+=" with the access token that is set."; else why+=". A private repository needs an access token."; fi
  if [[ "$UNATTENDED" == yes ]]; then
    msg_warn "$why The install inside the container will probably fail."
    return 0
  fi
  if wt --title "Repository" --yes-button "Back" --no-button "Install anyway" --yesno "$why\n\nGo back and change the repository or the access token?" 12 70; then
    return 1
  fi
  return 0
}

choose_settings() {
  if [[ "$UNATTENDED" == yes ]]; then
    validate
    repo_ok
  else
    settings_form
  fi
  join_repo
  set_raw
}

source_label() {
  if [[ -z "$PROXER_VERSION" && -n "$PROXER_REF" ]]; then
    echo "branch $PROXER_REF"
  elif [[ -z "$PROXER_VERSION" || "$PROXER_VERSION" == latest ]]; then
    echo "latest release"
  else
    echo "release $PROXER_VERSION"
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
Source:         ${PROXER_SOURCE:-$REPO_URL ($(source_label)$([[ -z "$REPO_CRED" ]] || echo ", with access token"))}
Backups:        $(if [[ "$PROXER_BACKUP_ENCRYPT" == yes ]]; then echo encrypted; else echo "not encrypted"; fi)
Restore tests:  $(if [[ "$PROXER_RESTORE_NET" == yes ]]; then echo "bridge vmbrtest, which leads nowhere"; else echo "no network for them"; fi)
Other machines: $(if [[ "$PROXER_READ_ALL" == yes ]]; then echo "listed, read only (role $READ_ROLE)"; else echo "not visible to Proxer"; fi)
EOF
}

# --- the shared storage inside the container ---------------------------------------------
# The host directory is bind-mounted with a raw `lxc.mount.entry` line, not as a mount point
# (mpN): Proxmox takes no snapshot of a container that has a bind mount as mount point ("snapshot
# feature is not available", whatever the storage of its root disk can do), and an update starts
# with a snapshot. Raw lxc.* lines are part of a snapshot's config, so a rollback keeps the mount.
# `pct set` refuses lxc.* keys, so the line goes into the container's config file, the way
# Proxmox writes that file itself: under its lock, into a temporary file, then renamed.
PVE_LXC_DIR=/etc/pve/lxc
PVE_LOCK_DIR=/run/lock/lxc
ct_conf() { echo "$PVE_LXC_DIR/$CTID.conf"; }
# The current config: everything before the first section ([pve:pending], [snapshot name]).
conf_main() { awk '/^\[/ { exit } { print }' "$(ct_conf)"; }
conf_pending() { awk '/^\[/ { p = (tolower($0) ~ /^\[pve:pending\]/); next } p { print }' "$(ct_conf)"; }

storage_entry() { printf 'lxc.mount.entry: %s %s none bind,create=dir 0 0' "$1" "${STORAGE_MOUNT#/}"; }
has_storage_entry() {
  grep -Eq "^lxc\.mount\.entry[:=[:space:]].*[[:space:]]${STORAGE_MOUNT#/}[[:space:]]" <<<"$(conf_main)"
}

# Mount points of the current config whose volume is a path on this host (a bind mount or a
# device), one per line: key, volume, target and the other options, separated by tabs.
host_mounts() {
  local line vol target rest part parts
  while IFS= read -r line; do
    vol="" target="" rest=""
    IFS=, read -r -a parts <<<"$(sed -E 's/^mp[0-9]+:[[:space:]]*//' <<<"$line")"
    for part in "${parts[@]}"; do
      case "$part" in
        volume=*) vol="${part#volume=}" ;;
        mp=*) target="${part#mp=}" ;;
        *=*) rest+="${rest:+,}$part" ;;
        *) vol="$part" ;;
      esac
    done
    [[ "$vol" != /* ]] || printf '%s\t%s\t%s\t%s\n' "${line%%:*}" "$vol" "$target" "$rest"
  done < <(conf_main | grep -E '^mp[0-9]+:' || true)
}

# rewrite_ct_conf KEY LINE: in the current config, drop the option KEY and add LINE (either may
# be empty). Sections after it (pending changes, snapshots) stay as they are. When Proxmox cannot
# read the result, the file is put back.
rewrite_ct_conf() {
  local drop="$1" add="$2" conf new lock
  conf="$(ct_conf)"
  new="$conf.tmp.$$"
  lock="$PVE_LOCK_DIR/pve-config-$CTID.lock"
  [[ -d "$PVE_LOCK_DIR" ]] || lock="$TMP/ct-$CTID.lock"
  (
    flock -w 30 9 || exit 1
    cp "$conf" "$TMP/ct-$CTID.conf" || exit 1
    awk -v drop="$drop" -v add="$add" '
      !insec && /^\[/ { insec = 1; if (add != "") print add; for (; blanks > 0; blanks--) print "" }
      insec { print; next }
      /^[ \t]*$/ { blanks++; next }
      drop != "" && index($0, drop ":") == 1 { next }
      { for (; blanks > 0; blanks--) print ""; print }
      END { if (!insec && add != "") print add }
    ' "$TMP/ct-$CTID.conf" >"$new" || exit 1
    mv "$new" "$conf" || exit 1
    if ! pct config "$CTID" >/dev/null 2>&1; then
      cat "$TMP/ct-$CTID.conf" >"$conf"
      exit 1
    fi
  ) 9>"$lock"
}

# A new container: the mount is in place before the first start.
attach_storage() {
  if [[ ! "$STORAGE_PATH" =~ [[:space:]] ]] && rewrite_ct_conf "" "$(storage_entry "$STORAGE_PATH")"; then
    return 0
  fi
  msg_warn "Could not write the mount of $STORAGE_PATH as lxc.mount.entry; using the mount point mp0 (Proxmox takes no snapshots of this container then)"
  pct set "$CTID" --mp0 "$STORAGE_PATH,mp=$STORAGE_MOUNT" >/dev/null
}

# An existing container (until 0.12.0 the storage was the mount point mp0): the same mount as an
# lxc.mount.entry line. The running container keeps the mount it has, the changed config is what
# its next start reads, so nothing restarts and nothing is unmounted here.
migrate_storage_mount() {
  local key vol target rest add path plain='^((backup|replicate|shared|size)=[^,]*,?)*$'
  [[ -f "$(ct_conf)" ]] || return 0
  while IFS=$'\t' read -r key vol target rest; do
    [[ "$target" == "$STORAGE_MOUNT" && "$vol" != /dev/* ]] || continue
    if [[ "$vol" =~ [[:space:]] || ! "$rest" =~ $plain ]]; then
      msg_warn "The mount point $key ($vol) has options or a path this script does not rewrite; it stays as it is"
      return 0
    fi
    if grep -Eq "^($key:|delete:(.*[ ,])?$key([ ,]|\$))" <<<"$(conf_pending)"; then
      msg_warn "The mount point $key has a pending change in Proxmox; it stays as it is"
      return 0
    fi
    add="$(storage_entry "$vol")"
    if has_storage_entry; then add=""; fi
    if rewrite_ct_conf "$key" "$add"; then
      msg_ok "The shared storage $vol is now mounted by an lxc.mount.entry line instead of $key (Proxmox takes no snapshot of a container with a bind mount as mount point); no restart needed"
    else
      msg_warn "Could not rewrite the mount point $key in $(ct_conf); it stays as it is"
    fi
    return 0
  done < <(host_mounts)
  has_storage_entry && return 0
  # No mount at all in the config (removed by hand, or a rollback to a very old snapshot).
  pct exec "$CTID" -- mountpoint -q "$STORAGE_MOUNT" 2>/dev/null && return 0
  path="$(pvesh get "/storage/$STORAGE_ID" --output-format json 2>/dev/null | jq -r '.path // empty' 2>/dev/null || true)"
  [[ -n "$path" && -d "$path" && ! "$path" =~ [[:space:]] ]] || return 0
  if rewrite_ct_conf "" "$(storage_entry "$path")"; then
    msg_warn "The container had no mount of the shared storage $path; it is in its config again and mounted from the next start (pct reboot $CTID)"
  fi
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
  local out
  if ! out="$(pct create "$CTID" "$TEMPLATE_STORAGE:vztmpl/$TEMPLATE" \
    --hostname "$CT_HOSTNAME" \
    --cores "$CORES" --memory "$RAM" --swap 512 \
    --rootfs "$STORAGE:$DISK" \
    --net0 "$net" \
    --unprivileged 1 --features nesting=1 \
    --onboot 1 --tags proxer \
    --ostype debian \
    --description "Proxer — the homelab brain for this Proxmox. Update with: pct exec $CTID -- proxer-update" \
    2>&1 >/dev/null)"; then
    # Proxmox VE 8.4 as it is on the installation medium knows Debian up to 13.0 only
    [[ "$out" != *"unsupported debian version"* ]] ||
      die "This Proxmox VE (${PVE_VERSION:-unknown}) is too old for containers with a current Debian. Update the host (apt update && apt full-upgrade, with a package source of Proxmox set up), then run this again."
    die "Could not create the container: $out"
  fi
  [[ -z "$out" ]] || echo "$out" >&2
  CT_CREATED=yes
  attach_storage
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

# --- the network of the restore tests ----------------------------------------------------------
# A copy of backend/proxer/engine/restore-net.sh, which the web UI shows for existing installs
# (a test compares the two).
restore_net_script() {
  cat <<'RESTORE_NET'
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
RESTORE_NET
}

setup_restore_net() {
  [[ "$PROXER_RESTORE_NET" == yes ]] || return 0
  local out
  if out="$(restore_net_script | CT="$CTID" bash 2>&1)"; then
    msg_ok "Network for restore tests: bridge vmbrtest, without a port and without an address"
  else
    msg_warn "The network for restore tests was not set up: $(tail -n 1 <<<"$out")"
    printf '   Everything else works without it. The page Backups shows the command to do it later.\n'
  fi
}

ct_ip() { pct exec "$CTID" -- hostname -I 2>/dev/null | awk '{print $1}'; }

# --- shared storage (snippets, import, vztmpl) ------------------------------------------------
# Proxmox cannot upload cloud-init snippets through the API, so the container writes them
# into a directory storage that is bind-mounted from this host. Image builds download the
# cloud images into the same storage (content "import"), containers the system templates ("vztmpl").
setup_storage() {
  local cfg path content want=() c had_import=yes
  if cfg="$(pvesh get "/storage/$STORAGE_ID" --output-format json 2>/dev/null)"; then
    [[ "$(jq -r .type <<<"$cfg")" == dir ]] || die "Storage '$STORAGE_ID' exists but is not a directory storage; set PROXER_STORAGE_ID."
    path="$(jq -r .path <<<"$cfg")"
    content="$(jq -r '.content // ""' <<<"$cfg")"
    if [[ "$path" != "$STORAGE_PATH" ]]; then
      msg_warn "Storage '$STORAGE_ID' already exists at $path; using that path"
      STORAGE_PATH="$path"
    fi
    IFS=, read -r -a want <<<"$content"
    [[ ",$content," == *",import,"* ]] || had_import=no
    for c in snippets import vztmpl; do
      [[ ",$content," == *",$c,"* ]] || want+=("$c")
    done
    local list
    list="$(IFS=,; echo "${want[*]}")"
    if [[ "$list" != "$content" ]]; then
      pvesm set "$STORAGE_ID" --content "$list" ||
        die "Could not add snippets/import/vztmpl content to storage '$STORAGE_ID'$([[ "$had_import" == yes ]] || echo ' (import needs Proxmox VE 8.4+)')."
    fi
    msg_ok "Storage '$STORAGE_ID' ($STORAGE_PATH) holds snippets, cloud images and container templates"
  else
    mkdir -p "$STORAGE_PATH"
    if ! pvesm add dir "$STORAGE_ID" --path "$STORAGE_PATH" --content snippets,import,vztmpl \
      --nodes "$NODE" >/dev/null 2>&1; then
      msg_warn "Proxmox VE $PVE_VERSION does not know the 'import' content; adding snippets and container templates only (no image builds)"
      pvesm add dir "$STORAGE_ID" --path "$STORAGE_PATH" --content snippets,vztmpl --nodes "$NODE" >/dev/null
    fi
    msg_ok "Created directory storage '$STORAGE_ID' at $STORAGE_PATH (snippets, import, vztmpl)"
  fi
  mkdir -p "$STORAGE_PATH/snippets" "$STORAGE_PATH/import" "$STORAGE_PATH/template/cache"
  chmod 0755 "$STORAGE_PATH" "$STORAGE_PATH/import" "$STORAGE_PATH/template" "$STORAGE_PATH/template/cache"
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
  # snippets: cloud-init vendor data; import and template/cache: Proxer downloads and verifies the cloud
  # images and the container templates itself.
  local dir
  for dir in snippets import template/cache; do
    [[ -d "$STORAGE_PATH/$dir" ]] || continue
    chown "$((100000 + uid)):$((100000 + gid))" "$STORAGE_PATH/$dir"
    chmod 0775 "$STORAGE_PATH/$dir"
  done
  if pct exec "$CTID" -- runuser -u proxer -- test -w "$STORAGE_MOUNT/snippets"; then
    msg_ok "The container can write cloud-init snippets to $STORAGE_MOUNT/snippets"
  else
    msg_warn "The container cannot write to $STORAGE_MOUNT/snippets; check the mount (pct config $CTID)"
  fi
}

# --- Proxmox user, role, pool and ACLs (least privilege) ---------------------------------
# Paths the role is granted on. Everything Proxer creates lands in the pool; the storages are those
# that can hold VM disks or container volumes plus the Proxer storage; the node only for Sys.Audit (bridges, storage
# list); the local SDN zone for SDN.Use on the bridges.
acl_paths() {
  printf '%s\n' "/pool/$POOL" "/nodes/$NODE" "/sdn/zones/localnetwork" "/storage/$STORAGE_ID"
  { storages_for images; storages_for rootdir; } | sed 's|^|/storage/|'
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

# Lets Proxer see the VMs and containers that are not its own: their configuration and state, nothing else.
# What it may change stays with the pool.
setup_read_all() {
  [[ "$PROXER_READ_ALL" == yes ]] || return 0
  local path
  if pveum role list --output-format json | jq -e --arg r "$READ_ROLE" '.[] | select(.roleid==$r)' >/dev/null; then
    pveum role modify "$READ_ROLE" --privs VM.Audit,Pool.Audit
  else
    pveum role add "$READ_ROLE" --privs VM.Audit,Pool.Audit
  fi
  # /pool: without it Proxmox hides whose pool a machine is in. The role on Proxer's own pool stays as it is.
  for path in /vms /pool; do
    if ! { pveum acl modify "$path" --users "$TOKEN_USER" --roles "$READ_ROLE" &&
      pveum acl modify "$path" --tokens "$TOKEN_USER!$TOKEN_NAME" --roles "$READ_ROLE"; }; then
      msg_warn "Could not grant $READ_ROLE on $path: Proxer may not list machines that are not its own"
      return 0
    fi
  done
  msg_ok "Proxer can read every VM and container (role $READ_ROLE on /vms and /pool), and change only those in pool $POOL"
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
  setup_read_all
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
  template_storage
  setup_access
  if token_exists; then
    pveum user token modify "$TOKEN_USER" "$TOKEN_NAME" --privsep 1
    grant_token
    [[ -z "$READ_ALL_GIVEN" ]] || setup_read_all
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
    fetch_repo_file install/proxer-template.sh "$script" || {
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
# Containers that look like a Proxer install: the installer tags them `proxer`. The containers Proxer
# manages have that tag too, and `proxer-ct`; the copies of a restore test have `proxer-restore-test`.
proxer_containers() {
  local id tags
  for id in $(pct list 2>/dev/null | awk 'NR>1 {print $1}'); do
    tags="$(pct config "$id" 2>/dev/null | grep '^tags:' || true)"
    if grep -qE '[ ;,]proxer($|[ ;,])' <<<"$tags" && ! grep -qE 'proxer-(ct|restore)' <<<"$tags"; then echo "$id"; fi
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

# After an update that was cut off the program can be missing. proxer-update is there then, and an update repairs it.
holds_proxer() {
  pct exec "$CTID" -- sh -c 'test -x /opt/proxer/venv/bin/proxer || test -x /usr/local/bin/proxer-update'
}

ct_proxer_version() {
  local v
  v="$(pct exec "$CTID" -- /usr/local/bin/proxer version 2>/dev/null | tr -d '\r' | tail -n 1 || true)"
  if [[ "$v" =~ ^[0-9]+\.[0-9]+ ]]; then echo "$v"; else echo unknown; fi
}

# Why `pct snapshot` refused, from its output and the container's config. Proxmox answers
# "snapshot feature is not available" for two different things: a mount point that is a path on
# the host, and a volume on a storage without snapshots.
snapshot_failure() {
  local out="$1" mounts volumes
  if grep -qi 'snapshot feature is not available' <<<"$out"; then
    mounts="$(host_mounts | awk -F'\t' '{ printf "%s%s (%s)", sep, $1, $2; sep = ", " }')"
    if [[ -n "$mounts" ]]; then
      echo "Proxmox takes no snapshot of a container with a bind or device mount as mount point: $mounts"
      return 0
    fi
    volumes="$(conf_main | sed -nE 's/^(rootfs|mp[0-9]+):[[:space:]]*(volume=)?([^:,/]+):.*/\1 on \3/p' | paste -sd, - | sed 's/,/, /g')"
    echo "a storage of the container cannot take snapshots${volumes:+ ($volumes)}"
    return 0
  fi
  echo "pct snapshot failed"
}

# A snapshot of the whole container: the rollback for everything, also outside Proxer (system
# packages). It is tried, and the update goes on without it; the reason is said, with pct's own words.
snapshot_container() {
  [[ "$PROXER_SNAPSHOT" == yes ]] || return 0
  local name old out
  name="${SNAPSHOT_PREFIX}$(date +%Y%m%d-%H%M%S)"
  msg_info "Taking the snapshot $name of container $CTID"
  if out="$(pct snapshot "$CTID" "$name" --description "Proxer $1 before the update by proxer.sh" 2>&1)"; then
    SNAPSHOT="$name"
    msg_ok "Snapshot $name (back to it with: pct rollback $CTID $name)"
  else
    msg_warn "No snapshot: $(snapshot_failure "$out"). The rollback point inside the container is still saved"
    [[ -z "${out//[[:space:]]/}" ]] || tail -n 5 <<<"$out" | sed 's/^/   pct snapshot: /'
    return 0
  fi
  # Only this script's own snapshots, and only the older ones.
  while IFS= read -r old; do
    [[ -n "$old" ]] || continue
    pct delsnapshot "$CTID" "$old" >/dev/null 2>&1 || msg_warn "Could not remove the old snapshot $old"
  done < <(pct listsnapshot "$CTID" 2>/dev/null | grep -oE "${SNAPSHOT_PREFIX}[0-9]{8}-[0-9]{6}" | sort -u | head -n "-$SNAPSHOT_KEEP" || true)
}

# Sets target (for people) and envs (for the installer in the container). Like a new install: the
# latest release unless another one is named. (Inside the container, a plain `proxer-update` stays
# on a pinned release instead.)
update_target() {
  envs=("PROXER_VERIFY=$PROXER_VERIFY" "PROXER_RELEASE_URL=$PROXER_RELEASE_URL")
  if [[ -n "$PROXER_SOURCE" ]]; then
    target="the local source $PROXER_SOURCE"
  elif [[ -n "$PROXER_VERSION" && "$PROXER_VERSION" != latest ]]; then
    target="release $PROXER_VERSION"
    envs+=("PROXER_VERSION=$PROXER_VERSION")
  elif [[ -z "$PROXER_VERSION" && -n "$PROXER_REF" ]]; then
    target="branch $PROXER_REF"
    envs+=("PROXER_REF=$PROXER_REF")
  else
    target="the latest release"
    envs+=("PROXER_VERSION=latest")
  fi
}

# Containers from before 0.14 have a Proxer storage that holds no container templates.
template_storage() {
  local cfg
  cfg="$(pvesh get "/storage/$STORAGE_ID" --output-format json 2>/dev/null)" || return 0
  [[ "$(jq -r .type <<<"$cfg")" == dir ]] || return 0
  [[ ",$(jq -r '.content // ""' <<<"$cfg")," == *,vztmpl,* ]] && return 0
  NODE="$(hostname)"
  setup_storage
  share_storage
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
  holds_proxer || die "Container $CTID is tagged 'proxer' but holds no Proxer install. Use --new, or PROXER_CTID for another container."
  before="$(ct_proxer_version)"
  if [[ -z "$PROXER_SOURCE" ]] && ! pct exec "$CTID" -- test -d /opt/proxer/src/.git; then
    die "Container $CTID was installed from a local checkout (--source), so it cannot fetch a release itself. Update it the same way: bash proxer.sh --source <checkout of the new version>"
  fi
  if [[ -n "$PROXER_SOURCE" ]]; then
    [[ -f "$PROXER_SOURCE/install/proxer-install.sh" ]] || die "--source $PROXER_SOURCE is not a Proxer checkout."
  fi
  update_target
  if [[ "$UNATTENDED" != yes ]]; then
    local choice items
    while true; do
      items=(update "Update to $target now")
      [[ -n "$PROXER_SOURCE" ]] || items+=(version "Choose another release")
      choice="$(wt --title "Update $APP?" --menu "Container:   $CTID\nInstalled:   Proxer $before\nUpdate to:   $target\n\nBefore anything changes, a snapshot of the container is taken (where Proxmox can) and a rollback point is saved inside it. Proxer is offline for about a minute. If the update fails, the old version is put back automatically." \
        20 76 2 "${items[@]}")" || die "Cancelled."
      [[ "$choice" == version ]] || break
      # The releases are listed from the repository the container fetches from.
      PROXER_REPO="$(pct exec "$CTID" -- git -C /opt/proxer/src remote get-url origin 2>/dev/null | tr -d '\r' || true)"
      split_repo
      choose_version
      update_target
    done
  else
    printf '   Updating the Proxer container %s (Proxer %s) to %s\n' "$CTID" "$before" "$target"
  fi
  migrate_storage_mount
  snapshot_container "$before"
  template_storage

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
# The in-container installer, fetched before anything is created on the host: a repository that
# cannot be read stops the run here.
prepare_installer() {
  INSTALL_SCRIPT="$TMP/proxer-install.sh"
  if [[ -n "$PROXER_SOURCE" ]]; then
    [[ -f "$PROXER_SOURCE/install/proxer-install.sh" ]] || die "--source $PROXER_SOURCE is not a Proxer checkout."
    cp "$PROXER_SOURCE/install/proxer-install.sh" "$INSTALL_SCRIPT"
  elif [[ -n "$SCRIPT_DIR" && -f "$SCRIPT_DIR/proxer-install.sh" ]]; then
    cp "$SCRIPT_DIR/proxer-install.sh" "$INSTALL_SCRIPT" # the container still clones PROXER_REPO
  else
    use_release_raw
    fetch_repo_file install/proxer-install.sh "$INSTALL_SCRIPT" ||
      die "Could not download $PROXER_RAW/install/proxer-install.sh (a private repository needs an access token: PROXER_REPO_TOKEN or the settings form)"
    verify_installer "$INSTALL_SCRIPT"
  fi
}

install_proxer() {
  local script="$INSTALL_SCRIPT" envs=()
  if [[ -n "$PROXER_SOURCE" ]]; then
    msg_info "Packing the local source $PROXER_SOURCE"
    tar -czf "$TMP/src.tar.gz" -C "$PROXER_SOURCE" \
      --exclude=.git --exclude=node_modules --exclude=.venv --exclude=workspace \
      --exclude=backend/proxer/static --exclude='__pycache__' .
    pct push "$CTID" "$TMP/src.tar.gz" /root/proxer-src.tar.gz
    envs+=("PROXER_SOURCE_TARBALL=/root/proxer-src.tar.gz")
    msg_ok "Copied the local source into the container"
  fi
  pct push "$CTID" "$script" /root/proxer-install.sh --perms 0755
  envs+=(
    "PROXER_REPO=$PROXER_REPO" "PROXER_VERSION=$PROXER_VERSION" "PROXER_REF=$PROXER_REF" "PROXER_PORT=$PORT"
    "PROXER_BACKUP_ENCRYPT=$PROXER_BACKUP_ENCRYPT" "PROXER_HOST_INSTALL=yes"
    "PROXER_VERIFY=$PROXER_VERIFY" "PROXER_RELEASE_URL=$PROXER_RELEASE_URL"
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
  printf '   Workspace:  /var/lib/proxer/workspace (git repo: vms/, images/, modules/, jobs/)\n'
  printf '   API token:  pct exec %s -- proxer token create my-laptop\n' "$CTID"
  echo
  pct exec "$CTID" -- /usr/local/bin/proxer doctor 2>/dev/null | sed 's/^/  /' || true
  printf '\n   Next: open the web UI, check Settings > "Ready to roll out?", build the ubuntu-24.04\n'
  printf '   image under Images, then click together your first VM and roll it out.\n\n'
}

# A host that was just installed has no package lists yet. Without a subscription `apt-get update` fails for the
# enterprise repositories, but still fetches the lists of Debian, where jq is.
install_jq() {
  msg_info "Installing jq"
  apt-get install -y -qq jq >/dev/null 2>&1 && return 0
  apt-get update -qq >/dev/null 2>&1 || true
  apt-get install -y -qq jq >/dev/null ||
    die "Could not install jq. Check the package sources of this host (apt-get update), then run this again."
}

main() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -y | --yes) UNATTENDED=yes ;;
      --advanced) ;; # until 0.10.2: a second set of dialogs; the form now shows every setting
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
  command -v jq >/dev/null || install_jq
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
  init_repo
  choose_settings
  summary | sed 's/^/   /'
  echo
  prepare_installer
  setup_storage
  download_template
  create_container
  create_token
  install_proxer
  share_storage
  setup_restore_net
  build_templates
  finish
}

# PROXER_SH_LIB: the tests load the functions without running anything.
[[ -n "${PROXER_SH_LIB:-}" ]] || main "$@"
