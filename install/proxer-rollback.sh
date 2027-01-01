#!/usr/bin/env bash
# Proxer rollback (installed as /usr/local/bin/proxer-rollback inside the Proxer container)
#
# Puts back a rollback point: the state the in-container installer (install/proxer-install.sh)
# saved right before an update. That is the installed program (venv and web UI), settings and secrets
# (/etc/proxer), the data (/var/lib/proxer without the backup archives), the systemd units and the
# wrappers. The installer calls this itself when an update fails.
#
#   proxer-rollback               go back to the newest rollback point (asks first)
#   proxer-rollback NAME          go back to that one
#   proxer-rollback --list        show the rollback points
#   -y, --yes                     do not ask
#   --no-backup                   do not run `proxer backup` on the current state first
#
# Everything written after the rollback point (spec changes, secrets, settings, run history) is
# replaced by the saved state. The backup archives in /var/lib/proxer/backups are never touched,
# and unless --no-backup is given the current state is added there first (`proxer restore` reads it).
set -Eeuo pipefail

APP_DIR=/opt/proxer
SRC_DIR="$APP_DIR/src"
VENV="$APP_DIR/venv"
CONF_DIR=/etc/proxer
DATA_DIR=/var/lib/proxer
ROLLBACK_DIR=/var/lib/proxer-rollback
STATIC_DIR="$SRC_DIR/backend/proxer/static"
LOCK=/run/proxer-install.lock  # the installer's

if [[ -t 1 ]]; then
  GN=$'\e[1;92m' RD=$'\e[01;31m' YW=$'\e[33m' CL=$'\e[m'
else
  GN="" RD="" YW="" CL=""
fi
# A terminal that is gone does not end a rollback.
msg_info() { printf ' %s…%s %s\n' "$YW" "$CL" "$1" || true; }
msg_ok() { printf ' %s✔%s %s\n' "$GN" "$CL" "$1" || true; }
msg_warn() { printf ' %s!%s %s\n' "$YW" "$CL" "$1" || true; }
msg_error() { printf ' %s✘%s %s\n' "$RD" "$CL" "$1" >&2 || true; }
die() {
  msg_error "$1"
  exit 1
}
trap 'msg_error "line $LINENO: \"$BASH_COMMAND\" failed (exit $?)"' ERR

usage() {
  sed -n '2,/^set -Eeuo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
  exit 0
}

# Not while an update runs, and no update while this one does: they would replace each other's files. The installer
# calls this script when an update fails and holds the lock then: file descriptor 9 is inherited, and with it the lock.
one_at_a_time() {
  [[ "/proc/$$/fd/9" -ef "$LOCK" ]] || exec 9>"$LOCK"
  flock -n 9 || die "An installation, update or rollback of Proxer is running already: nothing was changed."
}

points() {
  [[ -d "$ROLLBACK_DIR" ]] || return 0
  local d
  while IFS= read -r d; do
    [[ -s "$ROLLBACK_DIR/$d/files.tar.gz" && -f "$ROLLBACK_DIR/$d/meta" ]] && echo "$d"
  done < <(find "$ROLLBACK_DIR" -mindepth 1 -maxdepth 1 -type d ! -name '.*' -printf '%f\n' | sort)
  return 0
}

meta() { sed -n "s/^$2=//p" "$ROLLBACK_DIR/$1/meta" | head -n 1; }

# An update that has no rollback point yet leaves these (proxer-install.sh, BEFORE_REF and SRC_OLD).
before_its_point() {
  [[ -d "$SRC_DIR.old" ]] || git -C "$SRC_DIR" rev-parse -q --verify refs/proxer/before-update >/dev/null 2>&1
}

installed_version() {
  "$VENV/bin/python" -c 'import proxer; print(proxer.__version__)' 2>/dev/null || echo unknown
}

# The newest point that is worth going back to: not one of a half installed Proxer, unless there is no other.
default_point() {
  local p newest="" good=""
  while IFS= read -r p; do
    [[ -n "$p" ]] || continue
    newest="$p"
    [[ -n "$(meta "$p" half_of)" ]] || good="$p"
  done < <(points)
  echo "${good:-$newest}"
}

list_points() {
  local p found=no
  while IFS= read -r p; do
    [[ -n "$p" ]] || continue
    found=yes
    printf '%-28s Proxer %-10s saved %s, %s%s\n' "$p" "$(meta "$p" version)" "$(meta "$p" created)" \
      "$(du -sh --apparent-size "$ROLLBACK_DIR/$p" | cut -f1)" \
      "$([[ -z "$(meta "$p" half_of)" ]] || echo " (half installed: an update was cut off)")"
  done < <(points)
  [[ "$found" == yes ]] || echo "No rollback points in $ROLLBACK_DIR (an update saves one)."
}

restore() {
  local name=$1 dir="$ROLLBACK_DIR/$1" commit
  msg_info "Checking the rollback point $name: Proxer $(meta "$name" version), saved $(meta "$name" created)"
  tar -tzf "$dir/files.tar.gz" >/dev/null || die "The archive of $name is damaged: nothing was changed."

  trap '' HUP INT TERM PIPE # not interrupted halfway
  msg_info "Stopping Proxer"
  systemctl stop proxer.service proxer-backup.timer 2>/dev/null || true
  # the model of the AI mode: the Proxer that comes back says anew whether it wants it
  systemctl stop proxer-ai.path proxer-ai.service 2>/dev/null || true
  rm -f /run/proxer-ai/on

  msg_info "Putting back Proxer $(meta "$name" version)"
  rm -rf "$VENV"
  # an update that replaced the whole source folder keeps the installed one until it is through
  local kept
  for kept in "$SRC_DIR.saved" "$SRC_DIR.old"; do
    if [[ -d "$kept" ]]; then rm -rf "$SRC_DIR" && mv "$kept" "$SRC_DIR"; fi
  done
  # The web UI is served from the source directory; the rollback point holds the build that was installed.
  if tar -tzf "$dir/files.tar.gz" "${STATIC_DIR#/}/index.html" >/dev/null 2>&1; then rm -rf "$STATIC_DIR"; fi
  local d
  for d in "$CONF_DIR" "$DATA_DIR"; do
    [[ -d "$d" && ! -L "$d" ]] || continue
    find "$d" -mindepth 1 -maxdepth 1 ! -path "$DATA_DIR/backups" -exec rm -rf {} +
  done
  tar -xzpf "$dir/files.tar.gz" --numeric-owner -C /

  # The source only matters for the next `proxer-update` (its installer and git remote).
  commit="$(meta "$name" commit)"
  if [[ "$commit" =~ ^[0-9a-f]{7,64}$ && -d "$SRC_DIR/.git" ]]; then
    # the installer's note about the installed commit: only needed while the source is at another one
    if git -C "$SRC_DIR" reset -q --hard "$commit" 2>/dev/null; then
      git -C "$SRC_DIR" update-ref -d refs/proxer/before-update 2>/dev/null || true
    else
      msg_warn "Could not move $SRC_DIR back to $commit (the next proxer-update fetches it anyway)"
      git -C "$SRC_DIR" update-ref refs/proxer/before-update "$commit" 2>/dev/null ||
        git -C "$SRC_DIR" update-ref -d refs/proxer/before-update 2>/dev/null || true
    fi
  fi
  # that update is undone, and with it every one after it; the second note is for the web UI (UPDATE_POINT in proxer-install.sh)
  local note=/var/lib/proxer-update/point
  if [[ "$(cat "$note" 2>/dev/null)" =~ ^(([0-9]+|-)\ ([^ ]+))(\ done)?$ && ( -n "${BASH_REMATCH[4]}" || "${BASH_REMATCH[3]}" == "$name" ) ]]; then
    echo "${BASH_REMATCH[1]} undone" >"$note" || true
  fi
  if [[ "$(cat "$ROLLBACK_DIR/.unfinished" 2>/dev/null)" == "$name" ]]; then rm -f "$ROLLBACK_DIR/.unfinished"; fi

  systemctl daemon-reload
  # The container shuts down: systemd starts nothing any more. The files are back, the service comes with the next start.
  if [[ "$(systemctl is-system-running 2>/dev/null || true)" == stopping ]]; then
    msg_ok "Proxer $(meta "$name" version) is back and starts with the container (rollback point $name)"
    return 0
  fi
  systemctl start proxer.service
  [[ ! -f /etc/systemd/system/proxer-ai.path ]] || systemctl start proxer-ai.path 2>/dev/null || true
  [[ ! -f /etc/systemd/system/proxer-backup.timer ]] || systemctl start proxer-backup.timer 2>/dev/null || true
  # Running for a few seconds in a row: a service that crashes on start is restarted by systemd
  # and looks active in between.
  local up=0
  for _ in $(seq 1 30); do
    if systemctl is-active -q proxer.service; then up=$((up + 1)); else up=0; fi
    if [[ $up -ge 5 ]]; then
      msg_ok "Proxer $(installed_version) is running again (rollback point $name)"
      return 0
    fi
    sleep 1
  done
  die "Proxer did not start after the rollback; see: journalctl -u proxer -n 50"
}

main() {
  local yes=no backup=yes list=no name=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -y | --yes) yes=yes ;;
      --no-backup) backup=no ;;
      --list) list=yes ;;
      -h | --help) usage ;;
      -*) die "Unknown option: $1 (see --help)" ;;
      *) name=$1 ;;
    esac
    shift
  done
  [[ $(id -u) -eq 0 ]] || die "run as root"
  if [[ "$list" == yes ]]; then
    list_points
    return
  fi
  one_at_a_time
  if [[ -z "$name" ]]; then
    name="$(default_point)"
    [[ -n "$name" ]] || die "No rollback point in $ROLLBACK_DIR (an update saves one)."
  fi
  [[ "$name" =~ ^[A-Za-z0-9._+-]+$ && -s "$ROLLBACK_DIR/$name/files.tar.gz" && -f "$ROLLBACK_DIR/$name/meta" ]] ||
    die "No rollback point '$name' (see: proxer-rollback --list)."

  if [[ "$yes" != yes ]]; then
    printf '\n   Go back from Proxer %s to Proxer %s, as saved %s?\n' \
      "$(installed_version)" "$(meta "$name" version)" "$(meta "$name" created)"
    printf '   Spec changes, secrets, settings and run history from after that moment are replaced by the\n'
    printf '   saved state. VMs on Proxmox are not touched.\n\n'
    if before_its_point; then
      msg_warn "The last update was cut off before it changed anything, so Proxer $(installed_version) is still what was"
      msg_warn "installed. This rollback point is from an earlier update. To go on, run proxer-update instead."
      echo
    fi
    local answer=""
    read -r -p "   Roll back? [y/N] " answer || true
    [[ "$answer" =~ ^[yYjJ] ]] || die "Cancelled: nothing was changed."
  fi

  if [[ "$backup" == yes && -x /usr/local/bin/proxer ]]; then
    msg_info "Backing up the current state first"
    if /usr/local/bin/proxer backup >/dev/null 2>&1; then
      msg_ok "Current state saved in $DATA_DIR/backups"
    else
      msg_warn "proxer backup failed; continuing without a copy of the current state"
    fi
  fi
  restore "$name"
}

main "$@"
