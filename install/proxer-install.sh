#!/usr/bin/env bash
# Proxer in-container installer (Debian 12/13).
#
# Installs Proxer (native engine: Proxmox API + SSH) and a systemd service inside the LXC. The host
# script (install/proxer.sh) pushes this file into a fresh container and runs it, but it
# is safe to run again: every step is idempotent, so `proxer-update` simply re-runs it.
#
# On an existing install it first saves a rollback point (the installed program, its settings,
# secrets and data) in /var/lib/proxer-rollback. When a later step fails, that state is put back
# automatically; `proxer-rollback` does the same by hand after an update that went through.
#
# An update asked for in the web UI runs it too, through install/proxer-self-update.py.
#
# Settings (environment variables, all optional):
#   PROXER_REPO              git URL of the Proxer source (default: the main repository on GitHub)
#   PROXER_VERSION           release to install: "latest" (default: the newest tag vX.Y.Z) or a
#                            version such as 0.10.0; `proxer-update` then stays on that version
#   PROXER_REF               development only: a branch instead of a release (PROXER_VERSION wins)
#   PROXER_SOURCE_TARBALL    install from this .tar.gz instead of cloning PROXER_REPO
#   PROXER_VERIFY            how a release is checked before it is used, against its manifest
#                            (SHA256SUMS of the GitHub release) and the manifest's signature:
#                            auto (default; a release from before releases were signed passes
#                            with a warning), require (only a signed release) or no (no check)
#   PROXER_RELEASE_URL       where the release files are: <this>/vX.Y.Z/SHA256SUMS (default: the
#                            release downloads of a PROXER_REPO on github.com)
#   PROXER_BACKUP_ENCRYPT    yes (default): a new install gets a backup passphrase
#                            (/etc/proxer/backup.pass, shown once at the end); no: plain backups
#
# Python dependencies are installed exactly as recorded in backend/requirements.lock of the source
# (pip --require-hashes), the UI's from frontend/package-lock.json (npm ci).
#   PROXER_TLS               yes (default): HTTPS with a self-signed certificate; no: plain HTTP
#   PROXER_HTTPS_PORT        HTTPS port of the web UI (default: 8443)
#   PROXER_PORT              plain HTTP port (default: 8080); with TLS it only redirects to HTTPS
#                            (for a port below 1024, e.g. 443 and 80, the service gets
#                            CAP_NET_BIND_SERVICE and nothing else)
#                            (an existing install keeps its ports and TLS setting unless named here)
#   PROXER_NODE_MAJOR        Node.js major used to build the UI (default: 26)
#   PROXER_ROLLBACK_KEEP     how many rollback points to keep (default: 2)
#   PROXER_SEED_ENDPOINT, PROXER_SEED_NODE, PROXER_SEED_STORAGE, PROXER_SEED_BRIDGE, PROXER_SEED_POOL
#                            first-run settings written to proxer.yaml (only on a new workspace)
set -Eeuo pipefail

PROXER_REPO="${PROXER_REPO:-https://github.com/Bernotese/proxer.git}"
PROXER_VERSION="${PROXER_VERSION:-}"
PROXER_REF="${PROXER_REF:-}"
PROXER_SOURCE_TARBALL="${PROXER_SOURCE_TARBALL:-}"
PROXER_VERIFY="${PROXER_VERIFY:-auto}"
PROXER_RELEASE_URL="${PROXER_RELEASE_URL:-}"
PROXER_BACKUP_ENCRYPT="${PROXER_BACKUP_ENCRYPT:-yes}"
# Set by install/proxer.sh on the host, which shows the backup passphrase itself at its end.
PROXER_HOST_INSTALL="${PROXER_HOST_INSTALL:-no}"
# What `proxer-update` follows: "latest" (the newest release) or "pinned" (this version or branch).
# Internal: handed on when the installer of the fetched release takes over.
PROXER_TRACK="${PROXER_TRACK:-}"
# Empty = not named by the caller: an existing install keeps its value (see keep_settings).
PROXER_PORT="${PROXER_PORT:-}"
PROXER_HTTPS_PORT="${PROXER_HTTPS_PORT:-}"
PROXER_TLS="${PROXER_TLS:-}"
PROXER_ROLLBACK_KEEP="${PROXER_ROLLBACK_KEEP:-2}"
# Internal: the source commit before this update, handed on when the fetched installer takes over.
PREV_COMMIT="${PROXER_PREV_COMMIT:-}"
# Only a choice of the caller is handed on (use_release_installer), never the default: the fetched installer knows
# better what its UI needs. One from before 0.24 hands its default on, 22, and does not say that nobody chose it.
if [[ -n "${PROXER_INSTALLER_REEXEC:-}" && -z "${PROXER_NODE_CHOSEN:-}" && "${PROXER_NODE_MAJOR:-}" == 22 ]]; then
  unset PROXER_NODE_MAJOR
fi
PROXER_NODE_CHOSEN="${PROXER_NODE_MAJOR:+yes}"
NODE_MAJOR="${PROXER_NODE_MAJOR:-26}"

APP_DIR=/opt/proxer
SRC_DIR="$APP_DIR/src"
VENV="$APP_DIR/venv"
CONF_DIR=/etc/proxer
DATA_DIR=/var/lib/proxer
# The host's "proxer" directory storage (snippets, import), bind-mounted by install/proxer.sh.
STORAGE_MOUNT="${PROXER_STORAGE_MOUNT:-/mnt/proxer-storage}"
WORKSPACE="$DATA_DIR/workspace"
SSH_KEY="$CONF_DIR/ssh/id_ed25519"
TLS_DIR="$CONF_DIR/tls"
CREDS=/root/proxer.creds
SVC_USER=proxer
SRC_REF=""     # what fetch_source checks out: refs/tags/vX.Y.Z or a branch
FRESH=no       # yes on the first install into this container
BACKUP_PASS="" # the generated backup passphrase, until it has been shown
# Root only, outside the directories the service user owns: a rollback point holds the secrets.
ROLLBACK_DIR=/var/lib/proxer-rollback
ROLLBACK_POINT=""   # name of this run's rollback point, once it exists
HALF_OF=""          # the rollback point before an update that was cut off and left a half installed Proxer
SERVICE_STOPPED=no  # yes while this run holds proxer.service stopped
STATIC_DIR="$SRC_DIR/backend/proxer/static"  # the web UI that is served
UI_BUILD="$APP_DIR/ui-build"                 # the new one, until the rollback point exists
BUILD_TMP=""        # Node.js, while the web UI is built
SOURCE_MOVED=no     # yes once the source is the new one: for the fetched installer from its start
# The installed source, while an update that replaces the whole folder is under way (replace_source).
SRC_OLD="$SRC_DIR.old"
SRC_SAVED="$SRC_DIR.saved"   # the same once the rollback point exists: only proxer-rollback puts it back then
# Name of the rollback point of an update that did not get to its end: no later one removes it to make room.
UNFINISHED="$ROLLBACK_DIR/.unfinished"
# The installed commit while an update is under way. After a power loss HEAD is the new one already, this is not.
BEFORE_REF=refs/proxer/before-update
# Which rollback point which update has, for the web UI after one that was cut off: "<update> <point>", with
# " done" once that update is through and " undone" once proxer-rollback has gone back. <update> is PROXER_UPDATE_RUN from proxer-self-update.py, or "-".
UPDATE_POINT=/var/lib/proxer-update/point
# Shared with proxer-rollback: only one of the two runs at a time.
LOCK=/run/proxer-install.lock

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

# The notes about the source before the update go. They count only up to the rollback point.
forget_before() {
  git -C "$SRC_DIR" update-ref -d "$BEFORE_REF" 2>/dev/null || true
  [[ ! -d "$SRC_OLD" ]] || { rm -rf "$SRC_SAVED" && mv "$SRC_OLD" "$SRC_SAVED"; } || true
}

# Put the installed source back, from the folder replace_source kept.
restore_source() { [[ ! -d "$SRC_OLD" ]] || { rm -rf "$SRC_DIR" && mv "$SRC_OLD" "$SRC_DIR"; }; }

# A failed update does not leave a half-installed Proxer behind: once the rollback point exists,
# any failure puts it back. Before that point only the source has moved, which the running Proxer does not
# use: it goes back to the installed commit, and the service is started again.
on_exit() {
  local code=$?
  trap - EXIT ERR
  # Going back is not interrupted halfway: a signal is ignored from here on, by proxer-rollback as well, and
  # neither does it end when there is no terminal any more to write to.
  trap '' HUP INT TERM PIPE
  set +e
  [[ $code -ne 0 ]] || return 0
  [[ -z "$BUILD_TMP" ]] || rm -rf "$BUILD_TMP" "$UI_BUILD" "$SRC_DIR/frontend/node_modules"
  if [[ -n "$ROLLBACK_POINT" ]]; then
    msg_warn "The update failed: going back to the rollback point $ROLLBACK_POINT"
    if /usr/local/bin/proxer-rollback --yes --no-backup "$ROLLBACK_POINT"; then
      msg_warn "Proxer runs as before the update. Nothing was changed."
    elif [[ -z "$HALF_OF" ]]; then
      msg_error "The rollback failed too. Try again with: proxer-rollback $ROLLBACK_POINT"
    fi
    [[ -z "$HALF_OF" ]] ||
      msg_warn "The update before this one was cut off. To go back to the state before that: proxer-rollback $HALF_OF"
  else
    if [[ "$SOURCE_MOVED" == yes && -d "$SRC_OLD" ]]; then
      restore_source || msg_warn "Could not put back $SRC_DIR (it is in $SRC_OLD)"
    elif [[ "$SOURCE_MOVED" == yes && -n "$PREV_COMMIT" ]]; then
      if git -C "$SRC_DIR" reset -q --hard "$PREV_COMMIT" 2>/dev/null; then
        forget_before
      else
        msg_warn "Could not move $SRC_DIR back to $PREV_COMMIT (the next update fetches it anyway)"
      fi
    fi
    [[ "$SERVICE_STOPPED" != yes ]] || systemctl start proxer.service || true
  fi
  [[ ! -f /etc/systemd/system/proxer-ai.path ]] || systemctl start proxer-ai.path || true
  exit "$code"
}
trap on_exit EXIT
# Ended from outside (Ctrl+C, a closed terminal, a shutdown) is a failure too. Without these the EXIT trap
# would see exit code 0 and leave a half-installed Proxer behind.
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# One installer at a time: an update from the web UI, one in a terminal and a rollback would replace each other's
# files. File descriptor 9 holds the lock. The fetched installer and proxer-rollback, when they are started from
# here, inherit it and go on with it.
one_at_a_time() {
  [[ "/proc/$$/fd/9" -ef "$LOCK" ]] || exec 9>"$LOCK"
  flock -n 9 || { msg_error "An installation, update or rollback of Proxer is running already"; exit 1; }
  if [[ -n "${PROXER_INSTALLER_REEXEC:-}" ]]; then
    SOURCE_MOVED=yes
  else
    # An update was cut off. Before its rollback point the source goes back. After it, what is there now is what the
    # new rollback point saves, and the one of that update is kept as well.
    rm -rf "$SRC_SAVED"
    restore_source
  fi
}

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
  # libatomic1: the official builds of Node.js 26, which builds the web UI, need it. libgomp1: the AI mode's program
  quiet apt-get install -y --no-install-recommends \
    ca-certificates curl git gnupg jq libatomic1 libgomp1 nftables openssh-client openssl python3 python3-venv rsync \
    sudo tar unzip xz-utils
  msg_ok "Installed system packages"
}

create_user() {
  if ! id "$SVC_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$DATA_DIR" --create-home --shell /bin/bash "$SVC_USER"
  fi
  install -d -o "$SVC_USER" -g "$SVC_USER" -m 0750 "$DATA_DIR" "$CONF_DIR"
  # $CONF_DIR belongs to the service user (it rotates its own password hash, tokens and keys there).
  # So root never writes, chowns or sources anything inside it: whatever is in there is created and
  # changed as $SVC_USER (as_proxer), which keeps a compromised service from becoming root.
  as_proxer install -d -m 0750 "$CONF_DIR/ssh"
  install -d -m 0755 "$APP_DIR"
  msg_ok "Service user '$SVC_USER' ready"
}

# The newest release tag (vX.Y.Z) of PROXER_REPO.
latest_release() {
  git ls-remote --tags --refs "$PROXER_REPO" 'v*' |
    sed -n 's|^.*refs/tags/\(v[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)$|\1|p' | sort -V | tail -n 1
}

# Decide what to install: a release (PROXER_VERSION, default the latest) or, for development, a
# branch (PROXER_REF). Sets SRC_REF and PROXER_TRACK.
resolve_version() {
  [[ -z "$PROXER_SOURCE_TARBALL" ]] || return 0
  if [[ -z "$PROXER_VERSION" && -n "$PROXER_REF" ]]; then
    SRC_REF="$PROXER_REF"
    PROXER_TRACK=pinned
    msg_warn "Installing the branch '$PROXER_REF', not a release (PROXER_VERSION=latest switches to releases)"
    return
  fi
  local tag
  if [[ -z "$PROXER_VERSION" || "$PROXER_VERSION" == latest ]]; then
    msg_info "Looking up the latest release of $(repo_label)"
    tag="$(latest_release)" || { msg_error "could not read the tags of $(repo_label)"; exit 1; }
    [[ -n "$tag" ]] || { msg_error "found no release tag (vX.Y.Z) in $(repo_label)"; exit 1; }
    PROXER_TRACK=latest
  elif [[ "$PROXER_VERSION" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    tag="v${PROXER_VERSION#v}"
    PROXER_TRACK="${PROXER_TRACK:-pinned}"
  else
    msg_error "PROXER_VERSION must be 'latest' or a version like 0.10.0 (got '$PROXER_VERSION')"
    exit 1
  fi
  PROXER_VERSION="${tag#v}"
  SRC_REF="refs/tags/$tag"
}

# The repository URL without the access token it may carry (https://user:token@host/...).
repo_label() { sed -E 's#^([a-z+]+://)[^/@]*@#\1#' <<<"$PROXER_REPO"; }

# --- release verification ---------------------------------------------------------
# A release is published with a manifest, SHA256SUMS, which names (among others) the list
# proxer-X.Y.Z-source.sha256 with the sha256 of every file of the tag, and with SHA256SUMS.sig,
# the signature of the manifest. The fetched tag is compared with it before it replaces the
# installed source and before its installer runs.

# Where the files of the releases are downloaded from; fails when that is not known.
release_base() {
  if [[ -n "$PROXER_RELEASE_URL" ]]; then
    echo "${PROXER_RELEASE_URL%/}"
    return
  fi
  # A repository that needs credentials does not serve its release files to a plain download.
  [[ "$PROXER_REPO" == "$(repo_label)" ]] || return 1
  local base="${PROXER_REPO%/}"
  base="${base%.git}"
  [[ "$base" =~ ^https://(www\.)?github\.com/[^/]+/[^/]+$ ]] || return 1
  echo "$base/releases/download"
}

release_get() { # release_get URL DEST
  curl -fsSL --proto '=https,file' --max-time 60 -o "$2" "$1" 2>/dev/null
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

VERIFY_TMP=""
verify_refused() {
  [[ -z "$VERIFY_TMP" ]] || rm -rf "$VERIFY_TMP"
  msg_error "$1"
  msg_error "Nothing of this release was used. (PROXER_VERIFY=no skips the check.)"
  exit 1
}

# A release without what the check needs: a warning, or the end with PROXER_VERIFY=require.
verify_unavailable() {
  [[ "$PROXER_VERIFY" != require ]] || verify_refused "$1 (PROXER_VERIFY=require)"
  msg_warn "$1: installing it unverified"
}

verify_release() { # verify_release TAG COMMIT: the commit as it was fetched into $SRC_DIR
  local tag="$1" rev="$2" list="proxer-${1#v}-source.sha256" base tmp names count signed
  case "$PROXER_VERIFY" in
    auto | require) ;;
    no)
      msg_warn "Not checking $tag against its release manifest (PROXER_VERIFY=no)"
      return 0
      ;;
    *) verify_refused "PROXER_VERIFY must be auto, require or no (got '$PROXER_VERIFY')" ;;
  esac
  if ! base="$(release_base)"; then
    verify_unavailable "No release files are known for $(repo_label) (PROXER_RELEASE_URL names them)"
    return 0
  fi
  msg_info "Checking $tag against its release manifest"
  tmp="$(mktemp -d)"
  VERIFY_TMP="$tmp"
  release_get "$base/$tag/SHA256SUMS" "$tmp/SHA256SUMS" ||
    verify_refused "Could not download the manifest $base/$tag/SHA256SUMS (a release is published a few minutes after its tag)"
  verify_manifest_signature "$tmp/SHA256SUMS" "$base/$tag" "$tag" "$tmp" || verify_refused "$SIGNATURE_ERROR"
  if [[ "$SIGNATURE_STATE" == signed ]]; then
    signed="signed by a release key"
  else
    signed="not signed: $SIGNATURE_NOTE"
    verify_unavailable "The manifest of $tag is not signed ($SIGNATURE_NOTE)"
  fi
  if ! grep -qE "^[0-9a-f]{64}  $list\$" "$tmp/SHA256SUMS"; then
    verify_unavailable "The manifest of $tag does not list the source (a release from before this check)"
    rm -rf "$tmp"
    return 0
  fi
  release_get "$base/$tag/$list" "$tmp/$list" || verify_refused "Could not download $base/$tag/$list"
  (cd "$tmp" && grep -E "^[0-9a-f]{64}  $list\$" SHA256SUMS | sha256sum -c --strict --status -) ||
    verify_refused "$list is not the file the manifest of $tag names"
  # Every line is "<sha256>  <plain path>": nothing sha256sum would skip or read from elsewhere.
  if grep -qvE '^[0-9a-f]{64}  [A-Za-z0-9._@+-]+(/[A-Za-z0-9._@+-]+)*$' "$tmp/$list" || grep -qE '(^|/)\.\.?(/|$)' "$tmp/$list"; then
    verify_refused "$list of $tag is not a list of checksums"
  fi
  mkdir "$tmp/src"
  git -C "$SRC_DIR" archive --format=tar "$rev" | tar -x -C "$tmp/src" ||
    verify_refused "Could not unpack the fetched $tag to check it"
  if ! (cd "$tmp/src" && sha256sum -c --strict --quiet "$tmp/$list") >"$tmp/out" 2>&1; then
    head -n 20 "$tmp/out" >&2
    verify_refused "The source of $tag differs from its release manifest"
  fi
  # ... and the tag holds no file the manifest does not know.
  names="$(git -C "$SRC_DIR" -c core.quotePath=false ls-tree -r --name-only "$rev" | LC_ALL=C sort)"
  if ! diff <(echo "$names") <(sed -E 's/^[0-9a-f]{64}  //' "$tmp/$list" | LC_ALL=C sort) >"$tmp/out" 2>&1; then
    head -n 20 "$tmp/out" >&2
    verify_refused "The tag $tag holds files its release manifest does not list"
  fi
  count="$(wc -l <"$tmp/$list")"
  rm -rf "$tmp"
  VERIFY_TMP=""
  msg_ok "$tag is the source its release manifest names ($count files; the manifest is $signed)"
}

# $SRC_DIR.new takes the place of the source, with the web UI that is served: that one stays until the new one is
# built and the rollback point exists. The installed source is kept until the update is through.
replace_source() {
  local static="$SRC_DIR.new${STATIC_DIR#"$SRC_DIR"}"
  if [[ -d "$STATIC_DIR" ]]; then
    rm -rf "$static"
    mkdir -p "${static%/*}"
    cp -a "$STATIC_DIR" "$static"
  fi
  SOURCE_MOVED=yes
  [[ ! -d "$SRC_DIR" ]] || mv "$SRC_DIR" "$SRC_OLD"
  mv "$SRC_DIR.new" "$SRC_DIR"
}

fetch_source() {
  if [[ -n "$PROXER_SOURCE_TARBALL" ]]; then
    msg_info "Unpacking Proxer source from $PROXER_SOURCE_TARBALL"
    rm -rf "$SRC_DIR.new"
    mkdir -p "$SRC_DIR.new"
    tar -xzf "$PROXER_SOURCE_TARBALL" -C "$SRC_DIR.new"
    replace_source
    msg_ok "Unpacked Proxer source"
    return
  fi
  msg_info "Fetching Proxer (${SRC_REF#refs/tags/}) from $(repo_label)"
  if [[ ! -d "$SRC_DIR/.git" ]]; then
    rm -rf "$SRC_DIR.new"
    mkdir -p "$SRC_DIR.new"
    replace_source
    quiet git init -q "$SRC_DIR"
    git -C "$SRC_DIR" remote add origin "$PROXER_REPO"
  fi
  git -C "$SRC_DIR" remote set-url origin "$PROXER_REPO"
  local before
  before="$(git -C "$SRC_DIR" rev-parse -q --verify "$BEFORE_REF" 2>/dev/null || true)"
  PREV_COMMIT="${before:-$PREV_COMMIT}"
  [[ -n "$PREV_COMMIT" ]] || PREV_COMMIT="$(git -C "$SRC_DIR" rev-parse -q --verify HEAD 2>/dev/null || true)"
  quiet git -C "$SRC_DIR" fetch --depth 1 origin "$SRC_REF"
  # Before the fetched release replaces the installed source and before its installer takes over.
  [[ "$SRC_REF" != refs/tags/v* ]] || verify_release "${SRC_REF#refs/tags/}" FETCH_HEAD
  SOURCE_MOVED=yes
  [[ -z "$PREV_COMMIT" ]] || git -C "$SRC_DIR" update-ref "$BEFORE_REF" "$PREV_COMMIT"
  git -C "$SRC_DIR" reset -q --hard FETCH_HEAD
  # Taken over from an installer that does not hand the previous commit on (before 0.10.1): that
  # one has already moved the source, so the commit before it is the newest other one in the reflog.
  if [[ -n "${PROXER_INSTALLER_REEXEC:-}" && -z "${PROXER_PREV_COMMIT:-}" ]]; then
    PREV_COMMIT="$(git -C "$SRC_DIR" reflog --format=%H 2>/dev/null |
      grep -vxF "$(git -C "$SRC_DIR" rev-parse HEAD)" | head -n 1 || true)"
  fi
  msg_ok "Fetched Proxer ${SRC_REF#refs/tags/} (commit $(git -C "$SRC_DIR" rev-parse --short HEAD))"
}

# Installer and source belong together: when this script is not the one of the fetched source
# (it came from another branch, or `proxer-update` runs the previous release's copy), the fetched
# one takes over. An installer from before 0.8 only knows PROXER_REF, so that is set as well.
use_release_installer() {
  [[ -z "$PROXER_SOURCE_TARBALL" && -z "${PROXER_INSTALLER_REEXEC:-}" ]] || return 0
  local own="${BASH_SOURCE[0]:-}" theirs="$SRC_DIR/install/proxer-install.sh"
  [[ -f "$own" && -f "$theirs" ]] || return 0
  ! cmp -s "$own" "$theirs" || return 0
  # an older one would leave these notes behind
  grep -qF "$BEFORE_REF" "$theirs" || { forget_before; rm -rf "$SRC_SAVED"; }
  msg_ok "Continuing with the installer of ${SRC_REF#refs/tags/}"
  export PROXER_INSTALLER_REEXEC=1 PROXER_REPO PROXER_VERSION PROXER_TRACK PROXER_PORT PROXER_HTTPS_PORT \
    PROXER_VERIFY PROXER_RELEASE_URL \
    PROXER_TLS PROXER_NODE_CHOSEN PROXER_BACKUP_ENCRYPT PROXER_HOST_INSTALL PROXER_ROLLBACK_KEEP
  [[ -z "$PROXER_NODE_CHOSEN" ]] || export PROXER_NODE_MAJOR
  export PROXER_PREV_COMMIT="$PREV_COMMIT"
  export PROXER_REF="${SRC_REF#refs/tags/}"
  exec bash "$theirs"
}

# Ports and TLS of an existing install stay as they are unless the caller names others. They are
# read from the root-owned `proxer-update` wrapper, never from the service user's proxer.env.
keep_settings() {
  local wrapper=/usr/local/bin/proxer-update port="" https="" tls=""
  if [[ "$FRESH" != yes && -f "$wrapper" && ! -L "$wrapper" ]]; then
    port="$(sed -n 's/^export PROXER_REPO PROXER_PORT="\([0-9]\{1,5\}\)" PROXER_HTTPS_PORT="[0-9]*".*/\1/p' "$wrapper" | head -n 1)"
    https="$(sed -n 's/^export PROXER_REPO PROXER_PORT="[0-9]*" PROXER_HTTPS_PORT="\([0-9]\{1,5\}\)".*/\1/p' "$wrapper" | head -n 1)"
    # shellcheck disable=SC2016  # the literal text of the wrapper
    tls="$(sed -n 's/^export PROXER_TLS="\${PROXER_TLS:-\(yes\|no\)}".*/\1/p' "$wrapper" | head -n 1)"
  fi
  PROXER_PORT="${PROXER_PORT:-${port:-8080}}"
  PROXER_HTTPS_PORT="${PROXER_HTTPS_PORT:-${https:-8443}}"
  PROXER_TLS="${PROXER_TLS:-${tls:-yes}}"
}

install_rollback_tool() {
  local tool="$SRC_DIR/install/proxer-rollback.sh"
  [[ -f "$tool" ]] || return 0
  install -m 0755 "$tool" /usr/local/bin/proxer-rollback
  [[ -e /usr/bin/proxer-rollback && ! -L /usr/bin/proxer-rollback ]] ||
    ln -sfn /usr/local/bin/proxer-rollback /usr/bin/proxer-rollback
}

note_update_point() {
  local run="${PROXER_UPDATE_RUN:-}" dir="${UPDATE_POINT%/*}"
  [[ "$run" =~ ^[0-9]+$ ]] || run=-
  install -d -m 0755 "$dir" && echo "$run $1" >"$UPDATE_POINT.tmp" && chmod 0644 "$UPDATE_POINT.tmp" &&
    sync "$UPDATE_POINT.tmp" && mv "$UPDATE_POINT.tmp" "$UPDATE_POINT" && sync "$dir"
}

# Does the installed Proxer run? Asked for some seconds: it may just have been started.
answers() {
  local scheme=http code
  [[ "$PROXER_TLS" == yes ]] && scheme=https
  for _ in $(seq 1 10); do
    code="$(curl -sk -m 5 -o /dev/null -w '%{http_code}' "$scheme://127.0.0.1:$(serve_port)/" 2>/dev/null || true)"
    [[ ! "$code" =~ ^[1-9] ]] || return 0
    sleep 1
  done
  return 1
}

# Everything an update changes, saved before it changes: the installed program (venv and web UI),
# settings and secrets ($CONF_DIR), the data ($DATA_DIR without the backup archives), the systemd
# units and the wrappers. The service is stopped from here until the new version starts, so the copy is
# consistent and nothing is written to it afterwards.
create_rollback_point() {
  [[ "$FRESH" != yes && -x "$VENV/bin/python" ]] || return 0
  local tool="$SRC_DIR/install/proxer-rollback.sh" version name dir paths=() p
  if [[ ! -f "$tool" ]]; then
    msg_warn "This source has no install/proxer-rollback.sh (before 0.10.1): updating without a rollback point"
    return 0
  fi
  # What a run that was cut off left behind (.staging: from an installer before 0.24).
  rm -rf "$ROLLBACK_DIR/.staging" "$ROLLBACK_DIR"/.new-*
  version="$("$VENV/bin/python" -c 'import proxer; print(proxer.__version__)' 2>/dev/null || echo unknown)"
  [[ "$version" =~ ^[A-Za-z0-9._+-]+$ ]] || version=unknown
  name="$(date +%Y%m%d-%H%M%S)-v$version"
  dir="$ROLLBACK_DIR/.new-$name" # its real name only once it is complete: a power loss leaves no half one
  # After an update that was cut off, the installed Proxer is a half one unless it is the version that update installed
  # and runs. Its point keeps the data, but proxer-rollback takes the one from before that update.
  local kept=""
  [[ ! -f "$UNFINISHED" ]] || kept="$(<"$UNFINISHED")"
  [[ -n "$kept" && -d "$ROLLBACK_DIR/$kept" ]] || kept=""
  if [[ -n "$kept" ]] && { ! grep -qx "target=v$version" "$ROLLBACK_DIR/$kept/meta" || ! answers; }; then
    HALF_OF="$kept"
  fi
  msg_info "Saving a rollback point of Proxer $version (the service stops until the update is done)"
  install_rollback_tool
  SERVICE_STOPPED=yes
  systemctl stop proxer.service 2>/dev/null || true
  install -d -m 0700 "$ROLLBACK_DIR" "$dir"
  for p in "$VENV" "$STATIC_DIR" "$CONF_DIR" "$DATA_DIR" /etc/systemd/system/proxer.service \
    /etc/systemd/system/proxer-backup.service /etc/systemd/system/proxer-backup.timer \
    /usr/local/bin/proxer /usr/local/bin/proxer-update /etc/motd \
    /etc/systemd/system/proxer-self-update.path /etc/systemd/system/proxer-self-update.service \
    /usr/local/lib/proxer-self-update.py /usr/local/lib/proxer-ai.py \
    /etc/systemd/system/proxer-ai.path /etc/systemd/system/proxer-ai.service; do
    [[ -e "$p" ]] && paths+=("${p#/}")
  done
  (
    umask 077
    {
      echo "version=$version"
      echo "commit=$PREV_COMMIT"
      echo "created=$(date -Is)"
      echo "target=${SRC_REF#refs/tags/}"
      [[ -z "$HALF_OF" ]] || echo "half_of=$HALF_OF"
    } >"$dir/meta"
    tar -czpf "$dir/files.tar.gz" --numeric-owner -C / --exclude="${DATA_DIR#/}/backups" "${paths[@]}" &&
      sync "$dir/meta" "$dir/files.tar.gz"
  ) || { rm -rf "$dir"; msg_error "could not save the rollback point (disk full?): nothing was changed"; exit 1; }
  mv "$dir" "$ROLLBACK_DIR/$name"
  dir="$ROLLBACK_DIR/$name"
  # On the disk before anything is replaced: without this note the update changed nothing.
  note_update_point "$name" ||
    { rm -rf "$dir"; msg_error "could not save the rollback point (disk full?): nothing was changed"; exit 1; }
  ROLLBACK_POINT="$name"
  forget_before
  # Keep the newest ones (the names sort by date), and the one from before an update that was cut off.
  local old
  [[ -n "$kept" ]] || echo "$name" >"$UNFINISHED"
  while IFS= read -r old; do
    [[ -n "$old" && "$old" != "$kept" && -d "$ROLLBACK_DIR/$old" ]] && rm -rf "${ROLLBACK_DIR:?}/$old"
  done < <(find "$ROLLBACK_DIR" -mindepth 1 -maxdepth 1 -type d ! -name '.*' -printf '%f\n' | sort | head -n "-$PROXER_ROLLBACK_KEEP")
  publish_rollback_points || msg_warn "Could not write the list of rollback points for the web UI"
  msg_ok "Saved the rollback point $name ($(du -sh --apparent-size "$dir" | cut -f1) in $ROLLBACK_DIR)"
}

# Names, versions, dates and sizes of the rollback points, for the update check of the web UI
# (GET /api/update): the service user cannot read $ROLLBACK_DIR, and this list holds nothing secret.
publish_rollback_points() {
  local d list="$APP_DIR/rollback-points"
  while IFS= read -r d; do
    [[ -f "$ROLLBACK_DIR/$d/meta" ]] || continue
    ! grep -q '^half_of=' "$ROLLBACK_DIR/$d/meta" || continue # not one to go back to
    printf '%s\t%s\t%s\t%s\n' "$d" "$(sed -n 's/^version=//p' "$ROLLBACK_DIR/$d/meta" | head -n 1)" \
      "$(sed -n 's/^created=//p' "$ROLLBACK_DIR/$d/meta" | head -n 1)" "$(du -sb "$ROLLBACK_DIR/$d" | cut -f1)"
  done < <(find "$ROLLBACK_DIR" -mindepth 1 -maxdepth 1 -type d ! -name '.*' -printf '%f\n' | sort) >"$list.tmp"
  chmod 0644 "$list.tmp"
  mv "$list.tmp" "$list"
}

build_ui() {
  local a node_arch tarball tmp
  a="$(arch)"
  node_arch=$([[ "$a" == amd64 ]] && echo x64 || echo arm64)
  msg_info "Building the web UI (Node.js $NODE_MAJOR, temporary)"
  tmp="$(mktemp -d)"
  BUILD_TMP="$tmp"
  rm -rf "$UI_BUILD"
  local base="https://nodejs.org/dist/latest-v${NODE_MAJOR}.x"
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
    # beside the one that is served: until the rollback point exists, the old backend needs the old one
    quiet npm run build -- --outDir "$UI_BUILD" --emptyOutDir
  )
  [[ -f "$UI_BUILD/index.html" ]] || { msg_error "UI build produced no index.html"; exit 1; }
  rm -rf "$tmp" "$SRC_DIR/frontend/node_modules"
  msg_ok "Built the web UI"
}

install_ui() {
  rm -rf "$UI_BUILD.old"
  [[ ! -d "$STATIC_DIR" ]] || mv "$STATIC_DIR" "$UI_BUILD.old"
  mv "$UI_BUILD" "$STATIC_DIR"
  rm -rf "$UI_BUILD.old"
  BUILD_TMP=""
}

install_app() {
  msg_info "Installing the Proxer backend"
  [[ -x "$VENV/bin/python" ]] || python3 -m venv "$VENV"
  local lock="$SRC_DIR/backend/requirements.lock" installed
  if [[ -f "$lock" ]]; then
    # Exactly the versions recorded for this release, each file checked against its hash; wheels
    # only, so nothing is built from source with build tools fetched on the side. The lock also
    # holds setuptools, which then builds Proxer itself without fetching anything.
    quiet "$VENV/bin/pip" install --disable-pip-version-check --require-hashes --only-binary :all: -r "$lock"
    quiet "$VENV/bin/pip" install --disable-pip-version-check --no-deps --no-build-isolation --no-index \
      --force-reinstall "$SRC_DIR/backend"
  else
    msg_warn "This source has no backend/requirements.lock (before 0.8): dependencies are not pinned"
    quiet "$VENV/bin/pip" install --upgrade pip
    quiet "$VENV/bin/pip" install --upgrade "$SRC_DIR/backend"
  fi
  installed="$("$VENV/bin/python" -c 'import proxer; print(proxer.__version__)')"
  if [[ "$SRC_REF" == refs/tags/v* && "$installed" != "${SRC_REF#refs/tags/v}" ]]; then
    msg_warn "The tag ${SRC_REF#refs/tags/} holds Proxer $installed"
  fi
  msg_ok "Installed Proxer $installed"
}

# Self-signed certificate for the web UI (replace tls/proxer.crt and .key with your own any time).
make_cert() {
  [[ "$PROXER_TLS" == yes ]] || return 0
  as_proxer install -d -m 0750 "$TLS_DIR"
  if [[ -s "$TLS_DIR/proxer.crt" && -s "$TLS_DIR/proxer.key" ]]; then
    msg_ok "Web UI certificate exists ($TLS_DIR/proxer.crt)"
    return
  fi
  local san ip fqdn
  san="DNS:localhost,IP:127.0.0.1,DNS:$(hostname)"
  fqdn="$(hostname -f 2>/dev/null || true)"
  [[ -n "$fqdn" && "$fqdn" != "$(hostname)" ]] && san+=",DNS:$fqdn"
  for ip in $(hostname -I 2>/dev/null); do
    [[ "$ip" == *:* ]] && continue
    san+=",IP:$ip"
  done
  # shellcheck disable=SC2016  # $@ is for the inner sh
  quiet as_proxer sh -c 'umask 077 && exec "$@"' sh openssl req -x509 -newkey ec \
    -pkeyopt ec_paramgen_curve:P-256 -nodes -days 825 -subj "/CN=$(hostname)" -addext "subjectAltName=$san" \
    -keyout "$TLS_DIR/proxer.key" -out "$TLS_DIR/proxer.crt"
  as_proxer chmod 0644 "$TLS_DIR/proxer.crt"
  msg_ok "Created a self-signed certificate for the web UI ($san)"
}

serve_port() { if [[ "$PROXER_TLS" == yes ]]; then echo "$PROXER_HTTPS_PORT"; else echo "$PROXER_PORT"; fi; }
ui_url() {
  local ip
  ip="$(hostname -I | awk '{print $1}')"
  if [[ "$PROXER_TLS" == yes ]]; then echo "https://$ip:$PROXER_HTTPS_PORT"; else echo "http://$ip:$PROXER_PORT"; fi
}

configure() {
  make_cert
  # Environment for the service and the `proxer` wrapper. Written as the service user (see create_user);
  # an older install has it root-owned, so remove it first (the service user owns the directory).
  # Lines the admin added (PROXER_LOG_LEVEL, PROXER_FORWARDED_ALLOW_IPS, PROXER_AUTH, ...) survive an update.
  local own="" managed='PROXER_WORKSPACE|PROXER_SECRETS|PROXER_CONFIG_DIR|PROXER_SSH_KEY|PROXER_STATIC|PROXER_HOST'
  managed+='|PROXER_PORT|HOME|PATH|PROXER_BACKUP_DIR|PROXER_TLS_CERT|PROXER_TLS_KEY|PROXER_HTTP_REDIRECT_PORT'
  if [[ -r "$CONF_DIR/proxer.env" ]]; then
    own="$(grep -E '^[A-Za-z_][A-Za-z0-9_]*=' "$CONF_DIR/proxer.env" | grep -Ev "^($managed)=" || true)"
  fi
  as_proxer rm -f "$CONF_DIR/proxer.env"
  as_proxer tee "$CONF_DIR/proxer.env" >/dev/null <<EOF
# Managed by the Proxer installer; re-written on every update. Variables you add yourself
# (e.g. PROXER_LOG_LEVEL=debug) are kept.
PROXER_WORKSPACE=$WORKSPACE
PROXER_SECRETS=$CONF_DIR/secrets.env
PROXER_CONFIG_DIR=$CONF_DIR
PROXER_SSH_KEY=$SSH_KEY
PROXER_STATIC=$SRC_DIR/backend/proxer/static
PROXER_HOST=0.0.0.0
PROXER_PORT=$(serve_port)
HOME=$DATA_DIR
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
PROXER_BACKUP_DIR=$DATA_DIR/backups
EOF
  if [[ "$PROXER_TLS" == yes ]]; then
    as_proxer tee -a "$CONF_DIR/proxer.env" >/dev/null <<EOF
PROXER_TLS_CERT=$TLS_DIR/proxer.crt
PROXER_TLS_KEY=$TLS_DIR/proxer.key
PROXER_HTTP_REDIRECT_PORT=$PROXER_PORT
EOF
  fi
  if [[ -n "$own" ]]; then
    printf '%s\n' "$own" | as_proxer tee -a "$CONF_DIR/proxer.env" >/dev/null
  fi
  as_proxer chmod 0644 "$CONF_DIR/proxer.env"

  # Proxmox API token. The host script fills it in; otherwise leave a template.
  if ! as_proxer test -s "$CONF_DIR/secrets.env"; then
    # shellcheck disable=SC2016  # $1 is for the inner sh
    as_proxer sh -c 'umask 077 && cat >"$1"' sh "$CONF_DIR/secrets.env" <<'EOF'
# Proxmox API token for Proxer. Format:
# PROXMOX_VE_API_TOKEN=proxer@pve!proxer=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
EOF
    msg_warn "No Proxmox API token yet: add it to $CONF_DIR/secrets.env"
  fi
  # Pushed by the host installer as root: hand a plain root-owned file over, never through a link.
  local f
  for f in "$CONF_DIR/secrets.env" "$CONF_DIR/pve-ca.pem"; do
    if [[ -f "$f" && ! -L "$f" && "$(stat -c '%u %h' "$f")" == "0 1" ]]; then
      chown -h "$SVC_USER:$SVC_USER" "$f"
    fi
  done
  as_proxer chmod 0600 "$CONF_DIR/secrets.env"

  # SSH key Proxer uses to log in to the VMs; its public half goes into every VM via cloud-init.
  if [[ ! -f "$SSH_KEY" ]]; then
    as_proxer ssh-keygen -q -t ed25519 -N "" -C "proxer@$(hostname)" -f "$SSH_KEY"
    msg_ok "Generated the Proxer SSH key"
  fi

  seed_workspace

  # `proxer ...` from a root shell runs as the service user, so files stay readable by the service.
  # Root drops to the service user *before* reading proxer.env: the file lives in a directory the
  # service user owns, so sourcing it as root would let a compromised service run code as root.
  # It keeps the right to open a port below 1024, like the service: NFS servers want that of a client
  # (`proxer backup` and `proxer restore` with a share). Without setpriv it goes without.
  cat >/usr/local/bin/proxer <<EOF
#!/usr/bin/env bash
if [[ \$(id -u) -eq 0 ]]; then
  drop=(setpriv --reuid $SVC_USER --regid $SVC_USER --init-groups --bounding-set=-all,+net_bind_service
    --inh-caps=-all,+net_bind_service --ambient-caps=-all,+net_bind_service --)
  "\${drop[@]}" true 2>/dev/null || drop=(runuser -u $SVC_USER --)
  exec "\${drop[@]}" "\$0" "\$@"
fi
set -a; . $CONF_DIR/proxer.env; set +a
exec $VENV/bin/proxer "\$@"
EOF
  # proxer-update follows what was installed: the latest release, one pinned version, or a branch.
  local follow="PROXER_VERSION=latest" follows="the latest release"
  if [[ "$PROXER_TRACK" != latest && "$SRC_REF" == refs/tags/v* ]]; then
    follow="PROXER_VERSION=$PROXER_VERSION" follows="pinned to release $PROXER_VERSION"
  elif [[ "$PROXER_TRACK" != latest && -n "$SRC_REF" ]]; then
    follow="PROXER_REF=$SRC_REF" follows="the branch $SRC_REF (development)"
  fi
  cat >/usr/local/bin/proxer-update <<EOF
#!/usr/bin/env bash
# Update Proxer (workspace, settings and secrets are kept). This install follows: $follows.
#   proxer-update                          update to what this install follows
#   PROXER_VERSION=X.Y.Z proxer-update     install that release and stay on it
#   PROXER_VERSION=latest proxer-update    install the newest release and follow releases again
set -euo pipefail
src=$SRC_DIR
if [[ ! -d \$src/.git ]]; then
  echo "This install was made from a tarball; re-run install/proxer-install.sh with a new one." >&2
  exit 1
fi
if [[ -z "\${PROXER_VERSION:-}" && -z "\${PROXER_REF:-}" ]]; then export $follow; fi
PROXER_REPO="\$(git -C "\$src" remote get-url origin)"
export PROXER_REPO PROXER_PORT="$PROXER_PORT" PROXER_HTTPS_PORT="$PROXER_HTTPS_PORT"
export PROXER_TLS="\${PROXER_TLS:-$PROXER_TLS}"
# A copy: the installer replaces the source it would otherwise be running from.
install -m 0700 "\$src/install/proxer-install.sh" /run/proxer-update.sh
exec bash /run/proxer-update.sh
EOF
  chmod 0755 /usr/local/bin/proxer /usr/local/bin/proxer-update
  # `pct enter` and `pct exec` start with a PATH without /usr/local/bin: link the commands into
  # /usr/bin as well, where both find them. A real file with that name (a package) is left alone.
  local cmd
  for cmd in proxer proxer-update; do
    [[ -e "/usr/bin/$cmd" && ! -L "/usr/bin/$cmd" ]] || ln -sfn "/usr/local/bin/$cmd" "/usr/bin/$cmd"
  done
  msg_ok "Wrote configuration to $CONF_DIR"
}

seed_workspace() {
  as_proxer test -e "$WORKSPACE/proxer.yaml" && return
  as_proxer mkdir -p "$WORKSPACE"
  local pub
  pub="$(as_proxer cat "$SSH_KEY.pub")"  # as the service user: root must not follow a link it planted
  {
    echo "# Managed by Proxer. Safe to edit by hand; the UI reads this file."
    [[ -n "${PROXER_SEED_ENDPOINT:-}" ]] && echo "proxmox_endpoint: '${PROXER_SEED_ENDPOINT}'"
    # TLS to Proxmox is verified against /etc/proxer/pve-ca.pem (the host installer copies the
    # cluster CA); without it, against the system CAs. `proxer trust` pins it later.
    echo "proxmox_insecure: false"
    [[ -n "${PROXER_SEED_POOL:-}" ]] && echo "proxmox_pool: '${PROXER_SEED_POOL}'"
    [[ -n "${PROXER_SEED_NODE:-}" ]] && echo "default_node: '${PROXER_SEED_NODE}'"
    [[ -n "${PROXER_SEED_STORAGE:-}" ]] && echo "default_storage: '${PROXER_SEED_STORAGE}'"
    [[ -n "${PROXER_SEED_BRIDGE:-}" ]] && echo "default_bridge: '${PROXER_SEED_BRIDGE}'"
    echo "updates_interval_hours: 6"  # a new installation looks for updates every 6 hours (Checks switches it off)
    echo "default_ssh_keys:"
    echo "- '${pub}'"
  } | as_proxer tee "$WORKSPACE/proxer.yaml" >/dev/null
  msg_ok "Seeded first-run settings in $WORKSPACE/proxer.yaml"
}

install_service() {
  cat >/etc/systemd/system/proxer.service <<EOF
[Unit]
Description=Proxer (web UI, API and engine for Proxmox)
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
# Hardening: the service only writes its data, config and the shared storage.
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
# /run/proxer-ai: where it says whether the model of the AI mode is wanted (proxer-ai.path).
ReadWritePaths=$DATA_DIR $CONF_DIR -$STORAGE_MOUNT -/run/proxer-ai
# /run/proxer: where the service asks for an update of Proxer (proxer-self-update.path). It is empty after
# every start, so a request never outlives the service that made it.
RuntimeDirectory=proxer
RuntimeDirectoryMode=0750
ProtectHome=yes
ProtectControlGroups=yes
ProtectKernelModules=yes
ProtectKernelTunables=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
LockPersonality=yes
SystemCallArchitectures=native
# To open a port below 1024, and nothing else: HTTPS on 443, and as a client of NFS servers, which take
# requests from such a port only (copies of Proxer's own backups on the NAS).
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
AmbientCapabilities=CAP_NET_BIND_SERVICE
UMask=0027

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

# A new install encrypts its backups: the passphrase file is created like `proxer backup
# --set-passphrase` does by hand. An existing install is left alone (its backups stay as they
# are; `proxer doctor` says so), and so is a release from before 0.8.
setup_backup_passphrase() {
  [[ "$FRESH" == yes && "$PROXER_BACKUP_ENCRYPT" == yes ]] || return 0
  ! as_proxer test -e "$CONF_DIR/backup.pass" || return 0
  "$VENV/bin/python" -c 'from proxer.backup import set_passphrase' 2>/dev/null || return 0
  BACKUP_PASS="$(/usr/local/bin/proxer backup --set-passphrase 2>/dev/null)"
  msg_ok "Backups are encrypted (passphrase file $CONF_DIR/backup.pass)"
}

# Once, at the very end. Under install/proxer.sh the host script shows it instead (after its own steps).
show_backup_passphrase() {
  [[ -n "$BACKUP_PASS" && "$PROXER_HOST_INSTALL" != yes ]] || return 0
  printf '\n   Backup passphrase: %s\n' "$BACKUP_PASS"
  printf '   Backups are encrypted with it. It is in %s and in no backup: store it\n' "$CONF_DIR/backup.pass"
  printf '   somewhere else now (password manager). Without it a backup cannot be restored.\n\n'
  BACKUP_PASS=""
}

install_backup_timer() {
  cat >/etc/systemd/system/proxer-backup.service <<EOF
[Unit]
Description=Proxer backup (workspace and $CONF_DIR; encrypted when $CONF_DIR/backup.pass exists)

[Service]
Type=oneshot
User=$SVC_USER
Group=$SVC_USER
EnvironmentFile=$CONF_DIR/proxer.env
WorkingDirectory=$DATA_DIR
ExecStart=$VENV/bin/proxer backup --keep 14
NoNewPrivileges=yes
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
AmbientCapabilities=CAP_NET_BIND_SERVICE
UMask=0077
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
  # Written under umask 077: systemd warns about unit files that are not world-readable.
  chmod 0644 /etc/systemd/system/proxer-backup.service /etc/systemd/system/proxer-backup.timer
  systemctl daemon-reload
  systemctl enable -q --now proxer-backup.timer
  if as_proxer test -s "$CONF_DIR/backup.pass"; then
    msg_ok "Daily encrypted backups to $DATA_DIR/backups (proxer-backup.timer, 14 kept)"
  else
    msg_ok "Daily backups to $DATA_DIR/backups (proxer-backup.timer, 14 kept)"
    msg_warn "Backups are NOT encrypted. To encrypt them: proxer backup --set-passphrase"
  fi
}

# The update button of the web UI. The service gets no rights for it: it writes a version into a file, and
# systemd starts a program of root's that checks the request and runs proxer-update. In a service of its own,
# because proxer.service is stopped while it works.
install_self_update() {
  local tool="$SRC_DIR/install/proxer-self-update.py"
  if [[ ! -f "$tool" || ! -d "$SRC_DIR/.git" ]]; then
    # a source tarball has no releases to update to
    systemctl disable -q --now proxer-self-update.path 2>/dev/null || true
    rm -f /etc/systemd/system/proxer-self-update.path
    return 0
  fi
  install -m 0755 -o root -g root "$tool" /usr/local/lib/proxer-self-update.py
  cat >/etc/systemd/system/proxer-self-update.service <<'EOF'
[Unit]
Description=Update of Proxer asked for in the web UI
# Several refused requests in a row must not end in "start-limit-hit": the path unit would stay off. The program
# waits a second after each refusal instead.
StartLimitIntervalSec=0

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I /usr/local/lib/proxer-self-update.py
# Whatever happened to the program: a request is never carried out twice.
ExecStopPost=/bin/rm -rf /run/proxer/update-request
# At a shutdown the program itself is told first, and has time to go back to the version before.
KillMode=mixed
TimeoutStopSec=5min
UMask=0022
EOF
  cat >/etc/systemd/system/proxer-self-update.path <<'EOF'
[Unit]
Description=Waits for an update of Proxer asked for in the web UI

[Path]
PathExists=/run/proxer/update-request

[Install]
WantedBy=multi-user.target
EOF
  chmod 0644 /etc/systemd/system/proxer-self-update.service /etc/systemd/system/proxer-self-update.path
  systemctl daemon-reload
  systemctl enable -q proxer-self-update.path
  # Not "restart": this may be running because of that very unit.
  systemctl start proxer-self-update.path 2>/dev/null ||
    msg_warn "Updates from the web UI are not available (systemctl status proxer-self-update.path)"
}

# While the web UI is built, the memory belongs to the build. on_exit or install_ai start it again.
pause_ai() {
  [[ -f /etc/systemd/system/proxer-ai.path ]] || return 0
  systemctl stop proxer-ai.path proxer-ai.service 2>/dev/null || true
}

# The language model of the AI mode. Until somebody switches it on, nothing runs and nothing is downloaded: the
# service writes a file, and systemd starts the model as a user of its own, who can read nothing of Proxer's.
# Before proxer.service starts: that gets the right to write in /run/proxer-ai only when the folder is there.
prepare_ai() {
  id proxer-ai >/dev/null 2>&1 ||
    useradd --system --user-group --no-create-home --home-dir /var/lib/proxer-ai --shell /usr/sbin/nologin proxer-ai
  echo "d /run/proxer-ai 0755 $SVC_USER $SVC_USER -" >/etc/tmpfiles.d/proxer-ai.conf
  chmod 0644 /etc/tmpfiles.d/proxer-ai.conf
  systemd-tmpfiles --create /etc/tmpfiles.d/proxer-ai.conf
  install -m 0755 -o root -g root "$SRC_DIR/install/proxer-ai.py" /usr/local/lib/proxer-ai.py
  cat >/etc/systemd/system/proxer-ai.service <<'EOF'
[Unit]
Description=Language model of the AI mode of Proxer
After=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=proxer-ai
Group=proxer-ai
StateDirectory=proxer-ai
ExecStart=/usr/bin/python3 -I /usr/local/lib/proxer-ai.py
Restart=on-failure
RestartSec=10
TimeoutStopSec=30
# Proxer itself goes first: with the processor, and when the memory of the container runs out. Then the model ends
# and is started again, and nothing else.
Nice=10
CPUWeight=20
IOWeight=20
OOMScoreAdjust=900
OOMPolicy=continue
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ProtectControlGroups=yes
ProtectKernelModules=yes
ProtectKernelTunables=yes
InaccessiblePaths=-/etc/proxer -/var/lib/proxer -/mnt
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
LockPersonality=yes
SystemCallArchitectures=native
CapabilityBoundingSet=
UMask=0022
EOF
  cat >/etc/systemd/system/proxer-ai.path <<'EOF'
[Unit]
Description=Waits for the AI mode of Proxer to be switched on

[Path]
PathExists=/run/proxer-ai/on

[Install]
WantedBy=multi-user.target
EOF
  chmod 0644 /etc/systemd/system/proxer-ai.service /etc/systemd/system/proxer-ai.path
}

install_ai() {
  systemctl daemon-reload
  systemctl enable -q proxer-ai.path
  systemctl start proxer-ai.path 2>/dev/null ||
    msg_warn "The AI mode is not available (systemctl status proxer-ai.path)"
}

# A copy that a restore test started may answer Proxer, and nothing more: it must not open a
# connection to this container. The rules also hold when the card restore0 is added later.
protect_restore_net() {
  cat >/usr/local/lib/proxer-restore-net.nft <<'EOF'
table inet proxer_restore
delete table inet proxer_restore
table inet proxer_restore {
  chain input {
    type filter hook input priority -10; policy accept;
    iifname "restore0" ct state established,related accept
    iifname "restore0" icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert } accept
    iifname "restore0" drop
  }
  chain forward {
    type filter hook forward priority -10; policy accept;
    iifname "restore0" drop
    oifname "restore0" drop
  }
  chain output {
    type filter hook output priority -10; policy accept;
    oifname "restore0" meta nfproto ipv4 drop
  }
}
table arp proxer_restore
delete table arp proxer_restore
table arp proxer_restore {
  chain input {
    type filter hook input priority 0; policy accept;
    iifname "restore0" drop
  }
}
EOF
  cat >/etc/systemd/system/proxer-restore-net.service <<'EOF'
[Unit]
Description=Firewall of the network for Proxer's restore tests
Before=network-pre.target
Wants=network-pre.target
DefaultDependencies=no
After=local-fs.target
Conflicts=shutdown.target
Before=shutdown.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /usr/local/lib/proxer-restore-net.nft

[Install]
WantedBy=multi-user.target
EOF
  chmod 0644 /usr/local/lib/proxer-restore-net.nft /etc/systemd/system/proxer-restore-net.service
  systemctl daemon-reload
  systemctl enable -q proxer-restore-net.service
  systemctl restart proxer-restore-net.service 2>/dev/null ||
    msg_warn "The firewall for restore tests did not start (systemctl status proxer-restore-net)"
}

check_storage_mount() {
  if [[ -d "$STORAGE_MOUNT" ]] && runuser -u "$SVC_USER" -- test -w "$STORAGE_MOUNT/snippets" 2>/dev/null; then
    msg_ok "Shared storage at $STORAGE_MOUNT is writable"
  elif [[ -d "$STORAGE_MOUNT" ]]; then
    msg_warn "$STORAGE_MOUNT is mounted but $SVC_USER cannot write to snippets/ yet (the host installer fixes the owner)"
  else
    msg_warn "$STORAGE_MOUNT is not mounted; image builds need it (re-run install/proxer.sh or see docs/first-deploy.md)"
  fi
  if [[ -d "$STORAGE_MOUNT/import" ]] && ! runuser -u "$SVC_USER" -- test -w "$STORAGE_MOUNT/import" 2>/dev/null; then
    msg_warn "$SVC_USER cannot write $STORAGE_MOUNT/import: Proxmox downloads images instead (needs Sys.Modify)"
  fi
}

wait_healthy() {
  local code
  local scheme=http
  [[ "$PROXER_TLS" == yes ]] && scheme=https
  for _ in $(seq 1 30); do
    code="$(curl -sk -o /dev/null -w '%{http_code}' "$scheme://127.0.0.1:$(serve_port)/" || true)"
    if [[ "$code" != "000" ]]; then
      msg_ok "Proxer is answering on $scheme port $(serve_port)"
      return
    fi
    sleep 1
  done
  msg_error "Proxer did not come up on $scheme port $(serve_port). The state of proxer.service and its last log lines:"
  {
    systemctl status proxer.service --no-pager --lines=0 || true
    journalctl -u proxer.service -n 50 --no-pager || true
  } 2>&1 | sed 's/^/   /' >&2
  exit 1
}

motd() {
  cat >/etc/motd <<EOF

  Proxer: $(ui_url)
  Service:  systemctl status proxer   Logs: journalctl -u proxer -f
  Update:   proxer-update             Proxmox token: $CONF_DIR/secrets.env
  Undo it:  proxer-rollback           (the state before the last update)
  Check:    proxer doctor             Backup: proxer backup (daily timer, $DATA_DIR/backups)
  Version:  PROXER_VERSION=X.Y.Z proxer-update pins a release
  API:      proxer token create NAME  (then: curl -H "Authorization: Bearer pxr_..." .../api/vms)
  Workspace (git: vms/, images/, modules/, jobs/): $WORKSPACE

EOF
}

main() {
  [[ $(id -u) -eq 0 ]] || { msg_error "run as root"; exit 1; }
  one_at_a_time
  [[ -e "$CONF_DIR/proxer.env" || -e "$WORKSPACE/proxer.yaml" ]] || FRESH=yes
  [[ "$PROXER_ROLLBACK_KEEP" =~ ^[1-9][0-9]*$ ]] || PROXER_ROLLBACK_KEEP=2
  keep_settings
  install_packages
  create_user
  resolve_version
  fetch_source
  use_release_installer
  # from here on, not only from the rollback point: the one of 0.23 and before does not know the lock
  [[ ! -x /usr/local/bin/proxer-rollback ]] || install_rollback_tool
  pause_ai
  build_ui
  create_rollback_point
  install_ui
  install_app
  configure
  set_admin_password
  prepare_ai
  install_service
  wait_healthy
  setup_backup_passphrase
  install_backup_timer
  install_self_update
  install_ai
  protect_restore_net
  check_storage_mount
  motd
  forget_before
  rm -rf "$SRC_SAVED" "$UNFINISHED" || true
  if [[ -n "$ROLLBACK_POINT" ]]; then
    note_update_point "$ROLLBACK_POINT done" || true
    msg_ok "Proxer is updated. To go back to the state before: proxer-rollback"
    ROLLBACK_POINT=""
  else
    msg_ok "Proxer is installed"
  fi
  show_backup_passphrase
}

# PROXER_INSTALL_LIB: the tests load the functions without running anything.
[[ -n "${PROXER_INSTALL_LIB:-}" ]] || main "$@"
