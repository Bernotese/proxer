#!/usr/bin/env bash
# Proxer cloud-init templates, the legacy host-side way. Run on the Proxmox VE host as root.
# Normally Proxer builds versioned templates itself (web UI > Images); use this script only on
# hosts without the 'import' storage content (Proxmox VE < 8.4) or when you prefer it. Register
# the result in Settings as a static template (key -> VM ID), e.g. ubuntu-24.04 -> 9001.
#
#   bash proxer-template.sh                  # debian-12 and ubuntu-24.04
#   bash proxer-template.sh debian-12        # just one
#   bash proxer-template.sh --id 9100 --storage local-zfs ubuntu-24.04
#
# Downloads the official cloud image, checks its checksum, installs the QEMU guest agent into
# it (needed so Proxer learns the address of DHCP machines), and turns it into a template
# VM that Proxer clones. Template keys and default VM IDs:
#   debian-12     -> 9000     ubuntu-24.04 -> 9001     debian-13 -> 9002
#
# Options / environment:
#   --id N            VM ID (only with a single template)          PROXER_TEMPLATE_ID
#   --storage NAME    storage for the disk (default: first with 'images')  PROXER_VM_STORAGE
#   --bridge NAME     bridge for the NIC (default vmbr0)          PROXER_BRIDGE
#   --no-agent        do not install qemu-guest-agent into the image
#   --replace         destroy an existing template with the same ID first
#   -y, --yes         do not ask
set -Eeuo pipefail

STORAGE="${PROXER_VM_STORAGE:-}"
BRIDGE="${PROXER_BRIDGE:-vmbr0}"
ONE_ID="${PROXER_TEMPLATE_ID:-}"
AGENT=yes
REPLACE=no
YES="${PROXER_UNATTENDED:-no}"
CACHE=/var/lib/vz/template/proxer-images

if [[ -t 1 ]]; then
  GN=$'\e[1;92m' RD=$'\e[01;31m' YW=$'\e[33m' CL=$'\e[m'
else
  GN="" RD="" YW="" CL=""
fi
msg_info() { printf ' %s…%s %s\n' "$YW" "$CL" "$1"; }
msg_ok() { printf ' %s✔%s %s\n' "$GN" "$CL" "$1"; }
msg_warn() { printf ' %s!%s %s\n' "$YW" "$CL" "$1"; }
die() { printf ' %s✘%s %s\n' "$RD" "$CL" "$1" >&2; exit 1; }
trap 'printf " %s✘%s line %s: \"%s\" failed\n" "$RD" "$CL" "$LINENO" "$BASH_COMMAND" >&2' ERR

arch() {
  case "$(dpkg --print-architecture)" in
    amd64) echo amd64 ;;
    arm64) echo arm64 ;;
    *) die "unsupported architecture $(dpkg --print-architecture)" ;;
  esac
}

# key -> "default-id|label|image URL|checksum file URL|checksum type"
image_info() {
  local a
  a="$(arch)"
  case "$1" in
    debian-12) echo "9000|Debian 12 (cloud-init)|https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-genericcloud-$a.qcow2|https://cloud.debian.org/images/cloud/bookworm/latest/SHA512SUMS|sha512" ;;
    debian-13) echo "9002|Debian 13 (cloud-init)|https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-$a.qcow2|https://cloud.debian.org/images/cloud/trixie/latest/SHA512SUMS|sha512" ;;
    ubuntu-24.04) echo "9001|Ubuntu 24.04 (cloud-init)|https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-$a.img|https://cloud-images.ubuntu.com/noble/current/SHA256SUMS|sha256" ;;
    *) return 1 ;;
  esac
}

usage() { sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0; }

KEYS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --id) ONE_ID="${2:?--id needs a number}"; shift ;;
    --storage) STORAGE="${2:?--storage needs a name}"; shift ;;
    --bridge) BRIDGE="${2:?--bridge needs a name}"; shift ;;
    --no-agent) AGENT=no ;;
    --replace) REPLACE=yes ;;
    -y | --yes) YES=yes ;;
    -h | --help) usage ;;
    -*) die "Unknown option $1 (see --help)" ;;
    *) KEYS+=("$1") ;;
  esac
  shift
done
[[ ${#KEYS[@]} -gt 0 ]] || KEYS=(debian-12 ubuntu-24.04)
[[ -z "$ONE_ID" || ${#KEYS[@]} -eq 1 ]] || die "--id only works with a single template"

[[ $(id -u) -eq 0 ]] || die "Run this as root on the Proxmox VE host."
command -v qm >/dev/null || die "This is not a Proxmox VE host (qm not found)."
if [[ -z "$STORAGE" ]]; then
  STORAGE="$(pvesm status -content images 2>/dev/null | awk 'NR>1 && $3=="active" {print $1; exit}')"
fi
[[ -n "$STORAGE" ]] || die "No storage for VM disks found; pass --storage."
ip link show "$BRIDGE" >/dev/null 2>&1 || die "Bridge '$BRIDGE' does not exist; pass --bridge."

ensure_virt_customize() {
  [[ "$AGENT" == yes ]] || return 0
  command -v virt-customize >/dev/null && return 0
  if [[ "$YES" != yes ]]; then
    read -r -p " Install libguestfs-tools (about 200 MB) to put the guest agent into the images? [Y/n] " a
    if [[ "$a" =~ ^[Nn] ]]; then
      AGENT=no
      msg_warn "Without the guest agent, DHCP machines get no address in Proxer until the 'base' app installs it."
      return 0
    fi
  fi
  msg_info "Installing libguestfs-tools"
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq libguestfs-tools >/dev/null
  msg_ok "Installed libguestfs-tools"
}

download() { # key url sums type -> path of a verified image
  local key=$1 url=$2 sums=$3 type=$4 file
  file="$CACHE/$(basename "$url")"
  mkdir -p "$CACHE"
  msg_info "Downloading $(basename "$url")" >&2
  curl -fsSL -o "$CACHE/$key.sums" "$sums"
  # -z: only re-download when the remote file is newer than the cached one
  if [[ -f "$file" ]]; then curl -fsSL -z "$file" -o "$file" "$url"; else curl -fsSL -o "$file" "$url"; fi
  local want
  want="$(awk -v f="$(basename "$url")" '{n=$2; sub(/^\*/, "", n)} n==f {print $1; exit}' "$CACHE/$key.sums")"
  [[ -n "$want" ]] || die "No checksum for $(basename "$url") in $sums"
  echo "$want  $file" | "${type}sum" -c --quiet - || die "Checksum mismatch for $file (delete it and retry)"
  msg_ok "Verified $(basename "$url")" >&2
  echo "$file"
}

make_template() {
  local key=$1 info id label url sums type img work
  info="$(image_info "$key")" || die "Unknown template '$key' (known: debian-12, debian-13, ubuntu-24.04)"
  IFS='|' read -r id label url sums type <<<"$info"
  [[ -n "$ONE_ID" ]] && id="$ONE_ID"

  if qm status "$id" >/dev/null 2>&1 || pct status "$id" >/dev/null 2>&1; then
    if [[ "$REPLACE" == yes ]] && grep -q '^template: 1' <<<"$(qm config "$id" 2>/dev/null)"; then
      msg_info "Removing the old template $id"
      qm destroy "$id" --purge >/dev/null
    else
      msg_warn "ID $id is already in use; skipping $key (use --replace for an old template, or --id)"
      return 0
    fi
  fi

  img="$(download "$key" "$url" "$sums" "$type" | tail -1)"
  work="$(mktemp -d)/$(basename "$img")"
  cp "$img" "$work"
  if [[ "$AGENT" == yes ]]; then
    msg_info "Installing qemu-guest-agent into the image"
    virt-customize -q -a "$work" --install qemu-guest-agent --truncate /etc/machine-id >/dev/null
    msg_ok "Guest agent added"
  fi

  msg_info "Creating template $id ($label) on $STORAGE"
  qm create "$id" --name "$key" --description "$label. Created by proxer-template.sh; cloned by Proxer." \
    --ostype l26 --memory 1024 --cores 1 \
    --net0 "virtio,bridge=$BRIDGE" --scsihw virtio-scsi-single \
    --agent enabled=1 --serial0 socket --vga serial0 --tags proxer-template >/dev/null
  qm set "$id" --scsi0 "$STORAGE:0,import-from=$work,discard=on" >/dev/null
  qm set "$id" --ide2 "$STORAGE:cloudinit" --boot order=scsi0 >/dev/null
  qm template "$id" >/dev/null
  rm -rf "$(dirname "$work")"
  msg_ok "Template $id ($key) is ready"
}

ensure_virt_customize
for k in "${KEYS[@]}"; do make_template "$k"; done
echo
msg_ok "Done. In Proxer, Settings -> Templates should list these VM IDs; 'Ready to roll out?' checks them."
