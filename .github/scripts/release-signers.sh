#!/usr/bin/env bash
# install/release-signers holds the keys that sign releases. Both installers carry a copy of it,
# because they must know the keys before they download anything.
#
#   .github/scripts/release-signers.sh sync              write the copies into the installers
#   .github/scripts/release-signers.sh check             fail when a copy differs from the file
#   .github/scripts/release-signers.sh release VERSION   also fail when VERSION cannot be released
#                                                        signed: no key, no "signed-since", or
#                                                        VERSION is older than "signed-since"
set -Eeuo pipefail

ROOT="${PROXER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
FILE="$ROOT/install/release-signers"
SCRIPTS=("$ROOT/install/proxer.sh" "$ROOT/install/proxer-install.sh")
BEGIN="# >>> release-signers: a copy of install/release-signers, written by .github/scripts/release-signers.sh sync"
END="# <<< release-signers"

block() {
  echo "$BEGIN"
  echo "release_signers() {"
  echo "  cat <<'SIGNERS'"
  cat "$FILE"
  echo "SIGNERS"
  echo "}"
  echo "$END"
}

# The script with its block replaced by the current one.
with_block() { # with_block SCRIPT
  local line inside=no found=no
  while IFS= read -r line || [[ -n "$line" ]]; do
    if [[ "$line" == "# >>> release-signers"* ]]; then
      block
      inside=yes found=yes
    elif [[ "$line" == "$END" ]]; then
      inside=no
    elif [[ "$inside" == no ]]; then
      printf '%s\n' "$line"
    fi
  done <"$1"
  [[ "$found" == yes && "$inside" == no ]] || { echo "$1 has no release-signers block" >&2; return 1; }
}

keys() { grep -vE '^[[:space:]]*(#|$)' "$FILE" || true; }
signed_since() { sed -nE 's/^# signed-since:[[:space:]]*([0-9]+\.[0-9]+\.[0-9]+)[[:space:]]*$/\1/p' "$FILE" | head -n 1; }

check() {
  local s bad=0 tmp
  if grep -qx 'SIGNERS' "$FILE"; then
    echo "install/release-signers must not hold a line 'SIGNERS'" >&2
    return 1
  fi
  # Every key line: the one principal, the namespaces of manifest and tag, a public key (never a private one).
  if keys | grep -vE '^release@proxer namespaces="proxer-release,git" (ssh-ed25519|sk-ssh-ed25519@openssh\.com) [A-Za-z0-9+/=]+( .*)?$' >&2; then
    echo "install/release-signers: the line(s) above are not 'release@proxer namespaces=\"proxer-release,git\" ssh-ed25519 <key>'" >&2
    return 1
  fi
  tmp="$(mktemp)"
  for s in "${SCRIPTS[@]}"; do
    with_block "$s" >"$tmp" || bad=1
    cmp -s "$tmp" "$s" || {
      echo "${s#"$ROOT"/} does not carry the current install/release-signers: run .github/scripts/release-signers.sh sync" >&2
      bad=1
    }
  done
  rm -f "$tmp"
  return "$bad"
}

case "${1:-}" in
  sync)
    for s in "${SCRIPTS[@]}"; do
      tmp="$(mktemp)"
      with_block "$s" >"$tmp"
      cmp -s "$tmp" "$s" || cat "$tmp" >"$s" # keeps the mode of the script
      rm -f "$tmp"
    done
    check
    ;;
  check) check ;;
  release)
    version="${2:?usage: release-signers.sh release VERSION}"
    check
    [[ -n "$(keys)" ]] ||
      { echo "install/release-signers holds no key: a release cannot be signed. Enter the public key and 'signed-since' (docs/ci.md, Signing key)." >&2; exit 1; }
    since="$(signed_since)"
    [[ -n "$since" ]] ||
      { echo "install/release-signers names no first signed release: set '# signed-since: $version'" >&2; exit 1; }
    [[ "$(printf '%s\n%s\n' "$since" "$version" | sort -V | head -n 1)" == "$since" ]] ||
      { echo "Release $version is older than the first signed release $since (signed-since in install/release-signers)" >&2; exit 1; }
    echo "Release $version: $(keys | wc -l) signing key(s), signed releases since $since"
    ;;
  *)
    echo "usage: release-signers.sh sync|check|release VERSION" >&2
    exit 2
    ;;
esac
