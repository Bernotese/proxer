#!/usr/bin/env bash
# Proxer bootstrap: sets up the login Proxer manages this machine with.
#
#   sudo bash bootstrap.sh            create the login (running it again is safe)
#   sudo bash bootstrap.sh --check    only show what it would do
#   sudo bash bootstrap.sh --remove   take the login away again
#   --force                           go on although the system is not supported
#
# What it does: installs openssh-server and sudo if they are missing, creates the user below with a
# home directory and no password, puts Proxer's public key into its authorized_keys and allows it to
# use sudo without a password. It does not touch the SSH server's configuration, other users, other
# keys or any application, and it sends nothing anywhere. There is no secret in this file.
set -Eeuo pipefail

HOST_NAME='example'
HOST_USER='proxer'
HOST_PORT='22'
PROXER_KEY='ssh-ed25519 AAAA proxer'
SUPPORTED_OS='debian:12'
SUPPORTED_ARCH='amd64'

# Testing only: a directory to work in instead of / (no packages, users or services are touched then).
ROOT="${PROXER_BOOTSTRAP_ROOT:-}"
STATE="$ROOT/var/lib/proxer-bootstrap"   # what this script created, so that --remove undoes only that
SUDOERS="$ROOT/etc/sudoers.d/90-proxer-$HOST_USER"
MODE=apply FORCE=no

say() { printf ' %s %s\n' "$1" "$2"; }
die() {
  say '✘' "$1" >&2
  exit 1
}
trap 'say "✘" "line $LINENO failed (exit $?)" >&2' ERR

for arg in "$@"; do
  case "$arg" in
  --check) MODE=check ;;
  --remove) MODE=remove ;;
  --force) FORCE=yes ;;
  -h | --help)
    sed -n '2,13s/^# \{0,1\}//p' "$0"
    exit 0
    ;;
  *) die "unknown option $arg (--check, --remove, --force)" ;;
  esac
done
[[ -n "$ROOT" || "$(id -u)" -eq 0 ]] || die "run this as root: sudo bash $0"

# run "what it does" command...: prints, and runs it unless --check was given.
run() {
  local what="$1"
  shift
  if [[ "$MODE" == check ]]; then
    say '·' "would: $what"
  else
    "$@"
    say '✔' "$what"
  fi
}

home_of() {
  if [[ -n "$ROOT" ]]; then
    printf '%s/home/%s' "$ROOT" "$HOST_USER"
  else
    getent passwd "$HOST_USER" | cut -d: -f6
  fi
}
have_user() { if [[ -n "$ROOT" ]]; then [[ -d "$ROOT/home/$HOST_USER" ]]; else id -u "$HOST_USER" >/dev/null 2>&1; fi; }
own() { [[ -n "$ROOT" ]] || chown "$HOST_USER:" "$@"; }

# The key without its comment: that is what identifies a line in authorized_keys.
KEY_BODY="$(cut -d' ' -f1,2 <<<"$PROXER_KEY")"

# --- system ------------------------------------------------------------------------
OS_ID='' OS_VERSION='' OS_NAME=''
if [[ -r "$ROOT/etc/os-release" ]]; then
  # shellcheck disable=SC1091
  OS_ID="$(. "$ROOT/etc/os-release" && printf '%s' "${ID:-}")"
  # shellcheck disable=SC1091
  OS_VERSION="$(. "$ROOT/etc/os-release" && printf '%s' "${VERSION_ID:-}")"
  # shellcheck disable=SC1091
  OS_NAME="$(. "$ROOT/etc/os-release" && printf '%s' "${PRETTY_NAME:-}")"
fi
ARCH="${PROXER_BOOTSTRAP_ARCH:-$(dpkg --print-architecture 2>/dev/null || uname -m)}"
printf '\nProxer bootstrap for %s: %s, %s\n\n' "$HOST_NAME" "${OS_NAME:-unknown system}" "$ARCH"

if [[ "$MODE" != remove ]]; then
  problem=''
  if [[ " $SUPPORTED_OS " != *" $OS_ID:$OS_VERSION "* ]]; then
    problem="${OS_NAME:-this distribution} is not supported (supported: ${SUPPORTED_OS//:/ })"
  elif [[ " $SUPPORTED_ARCH " != *" $ARCH "* ]]; then
    problem="the architecture $ARCH is not supported (supported: $SUPPORTED_ARCH)"
  fi
  if [[ -n "$problem" && "$FORCE" == no ]]; then
    die "$problem. Nothing was changed. --force goes on anyway; modules may not work."
  elif [[ -n "$problem" ]]; then
    say '!' "$problem; going on because of --force"
  else
    say '✔' "supported system"
  fi
fi

# --- remove ------------------------------------------------------------------------
drop_key() {
  local f="$1" tmp
  tmp="$(mktemp "$f.XXXXXX")"
  grep -vF -- "$KEY_BODY" "$f" >"$tmp" || true
  chmod --reference="$f" "$tmp"
  chown --reference="$f" "$tmp"
  mv "$tmp" "$f"
}
if [[ "$MODE" == remove ]]; then
  if have_user; then
    keys="$(home_of)/.ssh/authorized_keys"
    if [[ -f "$keys" ]] && grep -qF -- "$KEY_BODY" "$keys"; then
      drop_key "$keys"
      say '✔' "removed Proxer's key from $keys"
    fi
  fi
  if [[ -f "$SUDOERS" ]]; then
    rm -f "$SUDOERS"
    say '✔' "removed $SUDOERS"
  fi
  if [[ -f "$STATE/created-user-$HOST_USER" ]]; then
    home="$(home_of)"
    if [[ -z "$ROOT" ]]; then userdel "$HOST_USER"; fi
    say '✔' "removed the user $HOST_USER (its files in $home stay)"
    rm -f "$STATE/created-user-$HOST_USER"
  elif have_user; then
    say '·' "the user $HOST_USER existed before and stays"
  fi
  rmdir "$STATE" 2>/dev/null || true
  say '✔' "Proxer can no longer log in. Packages (openssh-server, sudo) stay installed."
  exit 0
fi

# --- packages ----------------------------------------------------------------------
missing=()
if [[ -z "$ROOT" ]]; then
  [[ -x /usr/sbin/sshd ]] || missing+=(openssh-server)
  command -v sudo >/dev/null 2>&1 || missing+=(sudo)
fi
install_packages() {
  export DEBIAN_FRONTEND=noninteractive
  apt-get -q -o DPkg::Lock::Timeout=300 update
  apt-get -y -q -o DPkg::Lock::Timeout=300 install --no-install-recommends "${missing[@]}"
}
if ((${#missing[@]})); then
  command -v apt-get >/dev/null 2>&1 || die "missing: ${missing[*]}, and there is no apt-get to install them"
  run "install ${missing[*]}" install_packages
fi

# --- user --------------------------------------------------------------------------
create_user() {
  if [[ -n "$ROOT" ]]; then
    mkdir -p "$ROOT/home/$HOST_USER"
  else
    # '*' is no valid password hash: no password login, but (unlike a locked account) keys work everywhere.
    useradd --create-home --shell /bin/bash --comment "Proxer" --password '*' "$HOST_USER"
  fi
  mkdir -p "$STATE"
  : >"$STATE/created-user-$HOST_USER"
}
if have_user; then
  say '✔' "the user $HOST_USER exists"
else
  run "create the user $HOST_USER (no password)" create_user
fi

# --- key ---------------------------------------------------------------------------
add_key() {
  local home keys
  home="$(home_of)"
  [[ -n "$home" && -d "$home" ]] || die "the user $HOST_USER has no home directory"
  keys="$home/.ssh/authorized_keys"
  # A link here could point anywhere; root must not write through it.
  [[ ! -L "$home/.ssh" && ! -L "$keys" ]] || die "$home/.ssh is a symbolic link: add the key by hand"
  install -d -m 0700 "$home/.ssh"
  own "$home/.ssh"
  touch "$keys"
  if [[ -s "$keys" && -n "$(tail -c1 "$keys")" ]]; then echo >>"$keys"; fi # no newline at the end
  printf '%s\n' "$PROXER_KEY" >>"$keys"
  chmod 0600 "$keys"
  own "$keys"
}
have_key() { have_user && grep -qsF -- "$KEY_BODY" "$(home_of)/.ssh/authorized_keys"; }
if have_key; then
  say '✔' "Proxer's key is in place"
else
  run "allow Proxer's key for $HOST_USER" add_key
fi

# --- sudo --------------------------------------------------------------------------
RULE="$HOST_USER ALL=(ALL) NOPASSWD: ALL"
add_sudo() {
  local tmp
  mkdir -p "$(dirname "$SUDOERS")"
  tmp="$(mktemp)"
  printf '# Proxer (bootstrap.sh --remove deletes this file)\n%s\n' "$RULE" >"$tmp"
  # A broken file in sudoers.d disables sudo for everyone: check it before it goes there.
  if [[ -z "$ROOT" ]] && ! visudo -cqf "$tmp"; then
    rm -f "$tmp"
    die "the sudo rule was refused by visudo; nothing was installed"
  fi
  install -m 0440 "$tmp" "$SUDOERS"
  rm -f "$tmp"
}
if [[ "$HOST_USER" != root ]]; then
  if grep -qsxF -- "$RULE" "$SUDOERS"; then
    say '✔' "sudo without a password is allowed"
  else
    run "allow $HOST_USER to use sudo without a password" add_sudo
  fi
fi

# --- SSH server ----------------------------------------------------------------------
if [[ -z "$ROOT" ]]; then
  if [[ "$MODE" == apply ]] && command -v systemctl >/dev/null 2>&1; then
    # Socket activation (Ubuntu) starts sshd on demand; then the service itself need not run.
    if ! systemctl is-active -q ssh.socket && ! systemctl is-active -q ssh; then
      systemctl enable --now ssh >/dev/null 2>&1 || say '!' "the SSH server does not start: systemctl status ssh"
    fi
  fi
  if [[ -x /usr/sbin/sshd ]]; then
    mkdir -p /run/sshd
    conf="$(/usr/sbin/sshd -T -C "user=$HOST_USER,host=proxer,addr=127.0.0.1" 2>/dev/null || true)"
    if grep -qi '^pubkeyauthentication no' <<<"$conf"; then
      say '!' "the SSH server does not accept keys (PubkeyAuthentication no): Proxer cannot log in until it does"
    fi
    if grep -qiE '^(allowusers|allowgroups|denyusers|denygroups) ' <<<"$conf"; then
      say '!' "the SSH server limits who may log in (AllowUsers/AllowGroups/Deny...): make sure $HOST_USER may"
    fi
    if [[ "$HOST_USER" == root ]] && grep -qi '^permitrootlogin no' <<<"$conf"; then
      say '!' "the SSH server does not let root log in (PermitRootLogin no)"
    fi
    if [[ -n "$conf" ]] && ! grep -qix "port $HOST_PORT" <<<"$conf"; then
      say '!' "the SSH server listens on port $(awk 'tolower($1) == "port" {print $2; exit}' <<<"$conf"), Proxer uses $HOST_PORT: change it in Proxer"
    fi
  fi
fi

if [[ "$MODE" == check ]]; then
  printf '\nNothing was changed.\n'
  exit 0
fi
printf '\nDone. Now press "Check connection" for %s in Proxer.\n' "$HOST_NAME"
if [[ -z "$ROOT" ]] && compgen -G '/etc/ssh/ssh_host_*_key.pub' >/dev/null; then
  printf 'Host key fingerprints of this machine, to compare with what Proxer shows:\n'
  for f in /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -lf "$f" | awk '{print "  " $2 " " $NF}'; done
fi
