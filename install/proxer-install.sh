#!/usr/bin/env bash
# Proxer in-container installer (Debian 12/13).
#
# Installs Proxer, Terraform, Ansible and a systemd service inside the LXC. The host
# script (install/proxer.sh) pushes this file into a fresh container and runs it, but it
# is safe to run again: every step is idempotent, so `proxer-update` simply re-runs it.
#
# Settings (environment variables, all optional):
#   PROXER_REPO              git URL of the Proxer source (default: GitLab main repo)
#   PROXER_REF               branch or tag to install (default: main)
#   PROXER_SOURCE_TARBALL    install from this .tar.gz instead of cloning PROXER_REPO
#   PROXER_PORT              web UI port (default: 8080)
#   PROXER_TERRAFORM_VERSION pin Terraform (default: latest release)
#   PROXER_NODE_MAJOR        Node.js major used to build the UI (default: 22)
#   PROXER_SEED_ENDPOINT, PROXER_SEED_NODE, PROXER_SEED_STORAGE, PROXER_SEED_BRIDGE
#                            first-run settings written to proxer.yaml (only on a new workspace)
set -Eeuo pipefail

PROXER_REPO="${PROXER_REPO:-https://github.com/Bernotese/proxer.git}"
PROXER_REF="${PROXER_REF:-main}"
PROXER_SOURCE_TARBALL="${PROXER_SOURCE_TARBALL:-}"
PROXER_PORT="${PROXER_PORT:-8080}"
PROXER_TERRAFORM_VERSION="${PROXER_TERRAFORM_VERSION:-}"
PROXER_NODE_MAJOR="${PROXER_NODE_MAJOR:-22}"

APP_DIR=/opt/proxer
SRC_DIR="$APP_DIR/src"
VENV="$APP_DIR/venv"
ANSIBLE_VENV="$APP_DIR/ansible"
CONF_DIR=/etc/proxer
DATA_DIR=/var/lib/proxer
WORKSPACE="$DATA_DIR/workspace"
SSH_KEY="$CONF_DIR/ssh/id_ed25519"
CREDS=/root/proxer.creds
SVC_USER=proxer

export DEBIAN_FRONTEND=noninteractive

# --- output helpers -------------------------------------------------------------
if [[ -t 1 ]]; then
  GN=$'\e[1;92m' RD=$'\e[01;31m' YW=$'\e[33m' CL=$'\e[m'
else
  GN="" RD="" YW="" CL=""
fi
msg_info() { printf ' %s…%s %s\n' "$YW" "$CL" "$1"; }
msg_ok() { printf ' %s✔%s %s\n' "$GN" "$CL" "$1"; }
msg_warn() { printf ' %s!%s %s\n' "$YW" "$CL" "$1"; }
msg_error() { printf ' %s✘%s %s\n' "$RD" "$CL" "$1" >&2; }
trap 'msg_error "line $LINENO: \"$BASH_COMMAND\" failed (exit $?)"' ERR

# Run a command quietly; show its output only when it fails.
quiet() {
  local log
  log="$(mktemp)"
  if ! "$@" >"$log" 2>&1; then
    cat "$log" >&2
    rm -f "$log"
    msg_error "command failed: $*"
    return 1
  fi
  rm -f "$log"
}

as_proxer() { runuser -u "$SVC_USER" -- env HOME="$DATA_DIR" "$@"; }

arch() {
  case "$(dpkg --print-architecture)" in
    amd64) echo amd64 ;;
    arm64) echo arm64 ;;
    *) msg_error "unsupported architecture $(dpkg --print-architecture)"; exit 1 ;;
  esac
}

# --- steps ----------------------------------------------------------------------
install_packages() {
  msg_info "Installing system packages"
  quiet apt-get update
  quiet apt-get install -y --no-install-recommends \
    ca-certificates curl git gnupg jq openssh-client python3 python3-venv rsync \
    sudo tar unzip xz-utils
  msg_ok "Installed system packages"
}

create_user() {
  if ! id "$SVC_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$DATA_DIR" --create-home --shell /bin/bash "$SVC_USER"
  fi
  install -d -o "$SVC_USER" -g "$SVC_USER" -m 0750 "$DATA_DIR" "$CONF_DIR" "$CONF_DIR/ssh"
  install -d -m 0755 "$APP_DIR"
  msg_ok "Service user '$SVC_USER' ready"
}

install_terraform() {
  local version="$PROXER_TERRAFORM_VERSION" a current="" tmp
  a="$(arch)"
  if [[ -z "$version" ]]; then
    version="$(curl -fsSL https://checkpoint-api.hashicorp.com/v1/check/terraform 2>/dev/null | jq -r .current_version || true)"
    if [[ -z "$version" || "$version" == null ]]; then # fall back to the release listing
      version="$(curl -fsSL https://releases.hashicorp.com/terraform/ | grep -oE 'terraform_[0-9]+\.[0-9]+\.[0-9]+<' |
        tr -d '<' | cut -d_ -f2 | sort -V | tail -1)"
    fi
    [[ -n "$version" ]] || { msg_error "could not find the latest Terraform version; set PROXER_TERRAFORM_VERSION"; exit 1; }
  fi
  if command -v terraform >/dev/null 2>&1; then
    current="$(terraform version -json 2>/dev/null | jq -r .terraform_version || true)"
  fi
  if [[ "$current" == "$version" ]]; then
    msg_ok "Terraform $version already installed"
    return
  fi
  msg_info "Installing Terraform $version"
  tmp="$(mktemp -d)"
  local base="https://releases.hashicorp.com/terraform/$version"
  local zip="terraform_${version}_linux_${a}.zip"
  curl -fsSL -o "$tmp/$zip" "$base/$zip"
  curl -fsSL -o "$tmp/SHA256SUMS" "$base/terraform_${version}_SHA256SUMS"
  (cd "$tmp" && grep " $zip\$" SHA256SUMS | sha256sum -c --quiet -)
  unzip -qo "$tmp/$zip" terraform -d "$tmp"
  install -m 0755 "$tmp/terraform" /usr/local/bin/terraform
  rm -rf "$tmp"
  msg_ok "Installed Terraform $version"
}

install_ansible() {
  msg_info "Installing Ansible"
  [[ -x "$ANSIBLE_VENV/bin/python" ]] || python3 -m venv "$ANSIBLE_VENV"
  quiet "$ANSIBLE_VENV/bin/pip" install --upgrade pip
  quiet "$ANSIBLE_VENV/bin/pip" install --upgrade ansible-core
  local b
  for b in ansible ansible-playbook ansible-galaxy ansible-inventory ansible-config ansible-doc ansible-vault; do
    ln -sf "$ANSIBLE_VENV/bin/$b" "/usr/local/bin/$b"
  done
  # The collections the generated playbooks need, so the first run works offline-ish and fast.
  if ! as_proxer ansible-galaxy collection install --upgrade community.general community.postgresql ansible.posix \
    >/dev/null 2>&1; then
    msg_warn "Could not pre-install the Ansible collections (Galaxy unreachable?); runs will retry"
  fi
  msg_ok "Installed $(ansible --version | head -1)"
}

fetch_source() {
  if [[ -n "$PROXER_SOURCE_TARBALL" ]]; then
    msg_info "Unpacking Proxer source from $PROXER_SOURCE_TARBALL"
    rm -rf "$SRC_DIR"
    mkdir -p "$SRC_DIR"
    tar -xzf "$PROXER_SOURCE_TARBALL" -C "$SRC_DIR"
    msg_ok "Unpacked Proxer source"
    return
  fi
  msg_info "Fetching Proxer ($PROXER_REF) from $PROXER_REPO"
  if [[ -d "$SRC_DIR/.git" ]]; then
    git -C "$SRC_DIR" remote set-url origin "$PROXER_REPO"
    quiet git -C "$SRC_DIR" fetch --depth 1 origin "$PROXER_REF"
    git -C "$SRC_DIR" reset -q --hard FETCH_HEAD
  else
    rm -rf "$SRC_DIR"
    quiet git clone -q --depth 1 --branch "$PROXER_REF" "$PROXER_REPO" "$SRC_DIR"
  fi
  msg_ok "Fetched Proxer $(git -C "$SRC_DIR" rev-parse --short HEAD)"
}

build_ui() {
  local a node_arch tarball tmp
  a="$(arch)"
  node_arch=$([[ "$a" == amd64 ]] && echo x64 || echo arm64)
  msg_info "Building the web UI (Node.js $PROXER_NODE_MAJOR, temporary)"
  tmp="$(mktemp -d)"
  local base="https://nodejs.org/dist/latest-v${PROXER_NODE_MAJOR}.x"
  curl -fsSL -o "$tmp/SHASUMS256.txt" "$base/SHASUMS256.txt"
  tarball="$(awk -v s="linux-${node_arch}.tar.xz" '$2 ~ s"$" {print $2; exit}' "$tmp/SHASUMS256.txt")"
  [[ -n "$tarball" ]] || { msg_error "no Node.js tarball for linux-$node_arch"; exit 1; }
  curl -fsSL -o "$tmp/$tarball" "$base/$tarball"
  (cd "$tmp" && grep " $tarball\$" SHASUMS256.txt | sha256sum -c --quiet -)
  mkdir -p "$tmp/node"
  tar -xJf "$tmp/$tarball" -C "$tmp/node" --strip-components=1
  (
    export PATH="$tmp/node/bin:$PATH" npm_config_cache="$tmp/npm-cache" npm_config_update_notifier=false
    cd "$SRC_DIR/frontend"
    quiet npm ci --no-audit --no-fund
    quiet npm run build
  )
  rm -rf "$tmp" "$SRC_DIR/frontend/node_modules"
  [[ -f "$SRC_DIR/backend/proxer/static/index.html" ]] || { msg_error "UI build produced no index.html"; exit 1; }
  msg_ok "Built the web UI"
}

install_app() {
  msg_info "Installing the Proxer backend"
  [[ -x "$VENV/bin/python" ]] || python3 -m venv "$VENV"
  quiet "$VENV/bin/pip" install --upgrade pip
  quiet "$VENV/bin/pip" install --upgrade "$SRC_DIR/backend"
  msg_ok "Installed Proxer $("$VENV/bin/python" -c 'import proxer; print(proxer.__version__)')"
}

configure() {
  # Environment for the service and the `proxer` wrapper.
  cat >"$CONF_DIR/proxer.env" <<EOF
# Managed by the Proxer installer; re-written on every update.
PROXER_WORKSPACE=$WORKSPACE
PROXER_SECRETS=$CONF_DIR/secrets.env
PROXER_CONFIG_DIR=$CONF_DIR
PROXER_SSH_KEY=$SSH_KEY
PROXER_STATIC=$SRC_DIR/backend/proxer/static
PROXER_HOST=0.0.0.0
PROXER_PORT=$PROXER_PORT
HOME=$DATA_DIR
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
ANSIBLE_PRIVATE_KEY_FILE=$SSH_KEY
ANSIBLE_HOST_KEY_CHECKING=False
TF_PLUGIN_CACHE_DIR=$DATA_DIR/.terraform.d/plugin-cache
PROXER_BACKUP_DIR=$DATA_DIR/backups
EOF
  install -d -o "$SVC_USER" -g "$SVC_USER" -m 0750 "$DATA_DIR/.terraform.d" "$DATA_DIR/.terraform.d/plugin-cache"
  chmod 0644 "$CONF_DIR/proxer.env"

  # Proxmox API token. The host script fills it in; otherwise leave a template.
  if [[ ! -s "$CONF_DIR/secrets.env" ]]; then
    cat >"$CONF_DIR/secrets.env" <<'EOF'
# Proxmox API token for Terraform (bpg/proxmox). Format:
# PROXMOX_VE_API_TOKEN=proxer@pve!proxer=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
EOF
    msg_warn "No Proxmox API token yet: add it to $CONF_DIR/secrets.env"
  fi
  chown "$SVC_USER:$SVC_USER" "$CONF_DIR/secrets.env"
  chmod 0600 "$CONF_DIR/secrets.env"

  # SSH key Ansible uses to log in to the VMs; its public half goes into every VM via cloud-init.
  if [[ ! -f "$SSH_KEY" ]]; then
    as_proxer ssh-keygen -q -t ed25519 -N "" -C "proxer@$(hostname)" -f "$SSH_KEY"
    msg_ok "Generated the Ansible SSH key"
  fi

  seed_workspace

  # `proxer ...` from a root shell runs as the service user, so files stay readable by the service.
  cat >/usr/local/bin/proxer <<EOF
#!/usr/bin/env bash
set -a; . $CONF_DIR/proxer.env; set +a
if [[ \$(id -u) -eq 0 ]]; then exec runuser -u $SVC_USER -- $VENV/bin/proxer "\$@"; fi
exec $VENV/bin/proxer "\$@"
EOF
  cat >/usr/local/bin/proxer-update <<EOF
#!/usr/bin/env bash
# Update Proxer to the latest $PROXER_REF (workspace, settings and secrets are kept).
set -euo pipefail
src=$SRC_DIR
if [[ ! -d \$src/.git ]]; then
  echo "This install was made from a tarball; re-run install/proxer-install.sh with a new one." >&2
  exit 1
fi
git -C "\$src" fetch -q --depth 1 origin "\${PROXER_REF:-$PROXER_REF}"
git -C "\$src" reset -q --hard FETCH_HEAD
PROXER_REPO="\$(git -C "\$src" remote get-url origin)" PROXER_REF="\${PROXER_REF:-$PROXER_REF}" \\
  PROXER_PORT="$PROXER_PORT" exec bash "\$src/install/proxer-install.sh"
EOF
  chmod 0755 /usr/local/bin/proxer /usr/local/bin/proxer-update
  msg_ok "Wrote configuration to $CONF_DIR"
}

seed_workspace() {
  [[ -e "$WORKSPACE/proxer.yaml" ]] && return
  install -d -o "$SVC_USER" -g "$SVC_USER" "$WORKSPACE"
  local pub
  pub="$(cat "$SSH_KEY.pub")"
  {
    echo "# Managed by Proxer. Safe to edit by hand; the UI reads this file."
    [[ -n "${PROXER_SEED_ENDPOINT:-}" ]] && echo "proxmox_endpoint: '${PROXER_SEED_ENDPOINT}'"
    echo "proxmox_insecure: true"
    [[ -n "${PROXER_SEED_NODE:-}" ]] && echo "default_node: '${PROXER_SEED_NODE}'"
    [[ -n "${PROXER_SEED_STORAGE:-}" ]] && echo "default_storage: '${PROXER_SEED_STORAGE}'"
    [[ -n "${PROXER_SEED_BRIDGE:-}" ]] && echo "default_bridge: '${PROXER_SEED_BRIDGE}'"
    echo "default_ssh_keys:"
    echo "- '${pub}'"
  } >"$WORKSPACE/proxer.yaml"
  chown "$SVC_USER:$SVC_USER" "$WORKSPACE/proxer.yaml"
  msg_ok "Seeded first-run settings in $WORKSPACE/proxer.yaml"
}

install_service() {
  cat >/etc/systemd/system/proxer.service <<EOF
[Unit]
Description=Proxer web UI (Terraform + Ansible for Proxmox)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$SVC_USER
Group=$SVC_USER
EnvironmentFile=$CONF_DIR/proxer.env
WorkingDirectory=$DATA_DIR
ExecStart=$VENV/bin/proxer
Restart=on-failure
RestartSec=3
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable -q proxer.service
  systemctl restart proxer.service
  msg_ok "Started proxer.service"
}

set_admin_password() {
  # Only when this Proxer version has a login (`proxer passwd`) and no password is set yet.
  [[ -s "$CONF_DIR/admin.hash" ]] && return
  # (Older builds have no CLI and would start the server on any argument, so check the module.)
  "$VENV/bin/python" -c 'import proxer.cli, proxer.auth' 2>/dev/null || return 0
  local pw
  pw="$(head -c 18 /dev/urandom | base64 | tr -d '/+=' | cut -c1-20)"
  printf '%s\n' "$pw" | /usr/local/bin/proxer passwd --stdin >/dev/null
  umask 077
  printf 'Proxer admin password: %s\n' "$pw" >"$CREDS"
  msg_ok "Generated an admin password (saved in $CREDS)"
}

install_backup_timer() {
  cat >/etc/systemd/system/proxer-backup.service <<EOF
[Unit]
Description=Proxer backup (workspace incl. Terraform state, and $CONF_DIR)

[Service]
Type=oneshot
ExecStart=/usr/local/bin/proxer backup --keep 14
EOF
  cat >/etc/systemd/system/proxer-backup.timer <<EOF
[Unit]
Description=Daily Proxer backup

[Timer]
OnCalendar=daily
RandomizedDelaySec=30min
Persistent=true

[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  systemctl enable -q --now proxer-backup.timer
  msg_ok "Daily backups to $DATA_DIR/backups (proxer-backup.timer, 14 kept)"
}

# Download the Terraform provider now, so the first plan in the UI is quick and works
# even if registry.terraform.io is slow. The service has rendered the workspace by now.
prefetch_provider() {
  [[ -f "$WORKSPACE/terraform/versions.tf" ]] || return 0
  msg_info "Downloading the Terraform provider (bpg/proxmox)"
  if as_proxer env TF_PLUGIN_CACHE_DIR="$DATA_DIR/.terraform.d/plugin-cache" TF_IN_AUTOMATION=1 \
    terraform -chdir="$WORKSPACE/terraform" init -input=false -no-color >/dev/null 2>&1; then
    msg_ok "Terraform provider ready"
  else
    msg_warn "Could not download the Terraform provider now; the first run will try again"
  fi
}

wait_healthy() {
  local code
  for _ in $(seq 1 30); do
    code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PROXER_PORT/" || true)"
    if [[ "$code" != "000" ]]; then
      msg_ok "Proxer is answering on port $PROXER_PORT"
      return
    fi
    sleep 1
  done
  msg_error "Proxer did not come up; see: journalctl -u proxer -n 50"
  exit 1
}

motd() {
  cat >/etc/motd <<EOF

  Proxer: http://$(hostname -I | awk '{print $1}'):$PROXER_PORT
  Service:  systemctl status proxer   Logs: journalctl -u proxer -f
  Update:   proxer-update             Token: $CONF_DIR/secrets.env
  Check:    proxer doctor             Backup: proxer backup (daily timer, $DATA_DIR/backups)
  Workspace (git, Terraform + Ansible): $WORKSPACE

EOF
}

main() {
  [[ $(id -u) -eq 0 ]] || { msg_error "run as root"; exit 1; }
  install_packages
  create_user
  install_terraform
  install_ansible
  fetch_source
  build_ui
  install_app
  configure
  set_admin_password
  install_service
  wait_healthy
  install_backup_timer
  prefetch_provider
  motd
  msg_ok "Proxer is installed"
}

main "$@"
