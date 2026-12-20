#!/usr/bin/env bash
# Tests of the release manifest and of its check in the installers, without a network: a small
# git repository stands in for Proxer, .github/scripts/release-manifest.sh writes the release
# files of its tag into a directory, and the installers read them from there (file://).
#
#   .github/scripts/release-test.sh
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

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

# --- a repository with one release ------------------------------------------------------
REPO="$WORK/repo"
REL="$WORK/releases"
g() { git -C "$REPO" -c user.name=test -c user.email=test@example.org "$@"; }
mkdir -p "$REPO/install" "$REPO/backend/proxer" "$REL/v9.9.9"
git init -q "$REPO"
printf '#!/usr/bin/env bash\necho host\n' >"$REPO/install/proxer.sh"
printf '#!/usr/bin/env bash\necho container\n' >"$REPO/install/proxer-install.sh"
echo 'httpx==1.0 --hash=sha256:00' >"$REPO/backend/requirements.lock"
echo '__version__ = "9.9.9"' >"$REPO/backend/proxer/__init__.py"
g add -A
g commit -qm release
GOOD="$(g rev-parse HEAD)"
echo wheel >"$REL/v9.9.9/proxer-9.9.9-py3-none-any.whl"
(cd "$REPO" && "$ROOT/.github/scripts/release-manifest.sh" "$REL/v9.9.9" >/dev/null)

echo "The manifest of a release"
check "five files are listed" 5 "$(wc -l <"$REL/v9.9.9/SHA256SUMS")"
check "it checks out" 0 "$(cd "$REL/v9.9.9" && sha256sum -c --strict --status SHA256SUMS; echo $?)"
check "the source list holds every file of the commit" "$(g ls-files | wc -l)" "$(wc -l <"$REL/v9.9.9/proxer-9.9.9-source.sha256")"
check "the installer is the one of the commit" "$(g show HEAD:install/proxer-install.sh)" "$(cat "$REL/v9.9.9/proxer-install.sh")"

# The same tag with other content: one file changed, and one file more.
echo 'echo "something else"' >>"$REPO/install/proxer-install.sh"
g commit -qam changed
CHANGED="$(g rev-parse HEAD)"
g reset -q --hard "$GOOD"
echo extra >"$REPO/backend/proxer/extra.py"
g add -A
g commit -qm added
ADDED="$(g rev-parse HEAD)"
g reset -q --hard "$GOOD"

# A release from before the manifest listed the source and the installers.
mkdir "$REL/v9.9.8"
(cd "$REL/v9.9.9" && sha256sum proxer-9.9.9-py3-none-any.whl requirements.lock) >"$REL/v9.9.8/SHA256SUMS"
# A source list that is not the one the manifest names.
mkdir "$REL/v9.9.7"
cp "$REL/v9.9.9/SHA256SUMS" "$REL/v9.9.7/SHA256SUMS"
sed 's/9\.9\.9/9.9.7/' -i "$REL/v9.9.7/SHA256SUMS"
sed '$d' "$REL/v9.9.9/proxer-9.9.9-source.sha256" >"$REL/v9.9.7/proxer-9.9.7-source.sha256"

# run VAR=value... -- command: the command in a subshell (the installers exit when they refuse),
# its output in OUT and its exit code in RC.
run() {
  local sets=()
  while [[ "$1" != -- ]]; do
    sets+=("$1")
    shift
  done
  shift
  RC=0
  OUT="$(
    for s in "${sets[@]}"; do declare "$s"; done
    "$@" 2>&1
  )" || RC=$?
}

# --- the installer inside the container --------------------------------------------------
container_tests() {
  # shellcheck source=install/proxer-install.sh
  PROXER_INSTALL_LIB=1 source "$ROOT/install/proxer-install.sh"
  trap - ERR EXIT
  set +e
  SRC_DIR="$REPO"
  PROXER_REPO="https://github.com/example/proxer.git"
  PROXER_RELEASE_URL="file://$REL"

  echo "proxer-install.sh: a release that matches its manifest"
  run -- verify_release v9.9.9 "$GOOD"
  check "accepted" 0 "$RC"
  has "says so" "v9.9.9 is the source its release manifest names (4 files" "$OUT"

  echo "proxer-install.sh: a tag with other content than the manifest"
  run -- verify_release v9.9.9 "$CHANGED"
  check "a changed file is refused" 1 "$RC"
  has "names the file" "install/proxer-install.sh: FAILED" "$OUT"
  has "says why" "The source of v9.9.9 differs from its release manifest" "$OUT"
  has "and that nothing was used" "Nothing of this release was used" "$OUT"
  run -- verify_release v9.9.9 "$ADDED"
  check "a file more is refused" 1 "$RC"
  has "names the file" "backend/proxer/extra.py" "$OUT"
  has "says why" "holds files its release manifest does not list" "$OUT"

  echo "proxer-install.sh: release files that do not fit"
  run -- verify_release v9.9.7 "$GOOD"
  check "a source list the manifest does not name is refused" 1 "$RC"
  has "says why" "proxer-9.9.7-source.sha256 is not the file the manifest of v9.9.7 names" "$OUT"
  run -- verify_release v9.9.6 "$GOOD"
  check "no manifest is refused" 1 "$RC"
  has "says why" "Could not download the manifest" "$OUT"
  run -- verify_release v9.9.8 "$GOOD"
  check "a release from before the check passes" 0 "$RC"
  has "with a warning" "does not list the source (a release from before this check): installing it unverified" "$OUT"
  run PROXER_VERIFY=require -- verify_release v9.9.8 "$GOOD"
  check "but not with PROXER_VERIFY=require" 1 "$RC"

  echo "proxer-install.sh: fetching a release"
  SRC_DIR="$WORK/src"
  PROXER_REPO="file://$REPO"
  SRC_REF=refs/tags/v9.9.9
  g tag v9.9.9 "$GOOD"
  run -- fetch_source
  check "a release that matches is fetched" 0 "$RC"
  check "and checked out" "$GOOD" "$(git -C "$SRC_DIR" rev-parse HEAD)"
  has "after the check" "v9.9.9 is the source its release manifest names" "$OUT"
  g tag -f v9.9.9 "$CHANGED" >/dev/null
  run -- fetch_source
  check "the tag moved to other content is refused" 1 "$RC"
  check "and the installed source stays as it was" "$GOOD" "$(git -C "$SRC_DIR" rev-parse HEAD)"
  check "with its files" "$(g show "$GOOD:install/proxer-install.sh")" "$(cat "$SRC_DIR/install/proxer-install.sh")"
  SRC_DIR="$REPO"
  PROXER_REPO="https://github.com/example/proxer.git"

  echo "proxer-install.sh: the signature of the manifest"
  # shellcheck disable=SC2329  # called through run
  unsigned() {
    verify_manifest_signature() { return 1; }
    "$@"
  }
  run -- unsigned verify_release v9.9.9 "$GOOD"
  check "a manifest whose signature fails is refused" 1 "$RC"
  has "says why" "The signature of the manifest of v9.9.9 is not valid" "$OUT"

  echo "proxer-install.sh: settings"
  run PROXER_VERIFY=no -- verify_release v9.9.9 "$CHANGED"
  check "PROXER_VERIFY=no skips the check" 0 "$RC"
  has "and says so" "Not checking v9.9.9" "$OUT"
  run PROXER_VERIFY=maybe -- verify_release v9.9.9 "$GOOD"
  check "an unknown value is refused" 1 "$RC"
  run PROXER_RELEASE_URL= -- release_base
  check "the release files of a repository on GitHub" "https://github.com/example/proxer/releases/download" "$OUT"
  run PROXER_RELEASE_URL= PROXER_REPO=https://git.example.org/x/proxer.git -- verify_release v9.9.9 "$GOOD"
  check "another host has none: a warning" 0 "$RC"
  has "which names the setting" "PROXER_RELEASE_URL names them" "$OUT"
  run PROXER_RELEASE_URL= PROXER_REPO=https://x:token@github.com/example/proxer.git -- verify_release v9.9.9 "$GOOD"
  check "a repository with credentials has none" 0 "$RC"
  if grep -qF token <<<"$OUT"; then fail "the credentials are shown: $OUT"; else ok "the credentials are not shown"; fi
  return "$FAILED"
}

# --- the installer on the host -----------------------------------------------------------
host_tests() {
  # shellcheck source=install/proxer.sh
  PROXER_SH_LIB=1 source "$ROOT/install/proxer.sh"
  trap 'rm -rf "$TMP"' EXIT
  trap - ERR
  set +e
  REPO_URL="https://github.com/example/proxer.git"
  PROXER_RELEASE_URL="file://$REL"
  RAW_REF=v9.9.9
  local good="$REL/v9.9.9/proxer-install.sh" changed="$WORK/changed.sh"
  g show "$CHANGED:install/proxer-install.sh" >"$changed"

  echo "proxer.sh: the downloaded in-container installer"
  run -- verify_installer "$good"
  check "the one of the manifest is accepted" 0 "$RC"
  has "says so" "The installer of v9.9.9 is the one its release manifest names" "$OUT"
  run -- verify_installer "$changed"
  check "a changed one is refused" 1 "$RC"
  has "says why" "differs from its release manifest" "$OUT"
  run RAW_REF=v9.9.6 -- verify_installer "$good"
  check "no manifest is refused" 1 "$RC"
  run RAW_REF=v9.9.8 -- verify_installer "$good"
  check "a release from before the check passes" 0 "$RC"
  has "with a warning" "does not list the installer" "$OUT"
  run RAW_REF=v9.9.8 PROXER_VERIFY=require -- verify_installer "$good"
  check "but not with PROXER_VERIFY=require" 1 "$RC"
  run RAW_REF=main -- verify_installer "$good"
  check "an installer from a branch passes" 0 "$RC"
  has "with a warning" "comes from the branch main, not from a release: running it unverified" "$OUT"
  run RAW_REF=main PROXER_VERIFY=require -- verify_installer "$good"
  check "but not with PROXER_VERIFY=require" 1 "$RC"
  # shellcheck disable=SC2329  # called through run
  unsigned() {
    verify_manifest_signature() { return 1; }
    "$@"
  }
  run -- unsigned verify_installer "$good"
  check "a manifest whose signature fails is refused" 1 "$RC"
  run PROXER_VERIFY=no -- verify_installer "$changed"
  check "PROXER_VERIFY=no skips the check" 0 "$RC"

  echo "proxer.sh: 'latest' takes the installer of the newest release"
  RAW_REF=main
  RAW_GIVEN=""
  release_tags() { printf '9.9.9\n9.9.8\n'; }
  use_release_raw
  check "the tag" v9.9.9 "$RAW_REF"
  check "the address" "https://raw.githubusercontent.com/example/proxer/v9.9.9" "$PROXER_RAW"
  RAW_REF=main
  PROXER_RAW=unchanged
  release_tags() { return 1; }
  use_release_raw
  check "main when the tags cannot be read" "main unchanged" "$RAW_REF $PROXER_RAW"
  return "$FAILED"
}

(container_tests) || FAILED=1
(host_tests) || FAILED=1

echo
if [[ $FAILED -ne 0 ]]; then
  echo "release manifest: tests failed"
  exit 1
fi
echo "release manifest and its check in the installers: fine"
