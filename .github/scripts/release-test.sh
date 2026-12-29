#!/usr/bin/env bash
# Tests of the release manifest, its signature, the signed tag and their check in the installers, without a
# network: a small git repository stands in for Proxer, .github/scripts/release-manifest.sh
# writes the release files of its tag into a directory, release-sign.sh signs them with a key
# made for this run, and the installers (copies that carry that key) read them from there (file://).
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
    for s in "${sets[@]}"; do declare -x "$s"; done
    "$@" 2>&1
  )" || RC=$?
}

# --- the signing key and installers that carry it ------------------------------------------
# KEYED is a copy of the installers with a key of this run in install/release-signers.
KEYED="$WORK/keyed"
SIGNERS_SH="$ROOT/.github/scripts/release-signers.sh"
mkdir -p "$KEYED/install"
cp "$ROOT/install/proxer.sh" "$ROOT/install/proxer-install.sh" "$KEYED/install/"
ssh-keygen -q -t ed25519 -N '' -C test-release -f "$WORK/key"
ssh-keygen -q -t ed25519 -N '' -C someone-else -f "$WORK/other"
signers() { # signers SINCE KEYFILE...: an install/release-signers
  local since="$1" k
  shift
  echo "# test keys"
  echo "# signed-since: $since"
  for k in "$@"; do echo "release@proxer namespaces=\"proxer-release,git\" $(cut -d ' ' -f 1,2 "$k")"; done
}

echo "The signing keys of the installers"
run -- "$SIGNERS_SH" check
check "the installers carry install/release-signers" 0 "$RC"
signers "" >"$KEYED/install/release-signers"
run PROXER_ROOT="$KEYED" -- "$SIGNERS_SH" check
check "a changed file is noticed" 1 "$RC"
has "says what to run" "release-signers.sh sync" "$OUT"
run PROXER_ROOT="$KEYED" -- "$SIGNERS_SH" sync
check "sync writes the copies" 0 "$RC"
run PROXER_ROOT="$KEYED" -- "$SIGNERS_SH" release 9.9.9
check "without a key no release" 1 "$RC"
has "says why" "holds no key" "$OUT"
signers "" "$WORK/key.pub" >"$KEYED/install/release-signers"
PROXER_ROOT="$KEYED" "$SIGNERS_SH" sync
run PROXER_ROOT="$KEYED" -- "$SIGNERS_SH" release 9.9.9
check "without the first signed version no release" 1 "$RC"
has "says what to set" "# signed-since: 9.9.9" "$OUT"
signers 10.0.0 "$WORK/key.pub" >"$KEYED/install/release-signers"
PROXER_ROOT="$KEYED" "$SIGNERS_SH" sync
run PROXER_ROOT="$KEYED" -- "$SIGNERS_SH" release 9.9.9
check "no release older than the first signed one" 1 "$RC"
{ signers 9.9.9 "$WORK/key.pub"; echo "someone namespaces=\"git\" $(cut -d ' ' -f 1,2 "$WORK/other.pub")"; } >"$KEYED/install/release-signers"
run PROXER_ROOT="$KEYED" -- "$SIGNERS_SH" check
check "a line for another principal or namespace is refused" 1 "$RC"
{ signers 9.9.9; cat "$WORK/key"; } >"$KEYED/install/release-signers"
run PROXER_ROOT="$KEYED" -- "$SIGNERS_SH" check
check "a private key is refused" 1 "$RC"
signers 9.9.9 "$WORK/key.pub" >"$KEYED/install/release-signers"
PROXER_ROOT="$KEYED" "$SIGNERS_SH" sync
run PROXER_ROOT="$KEYED" -- "$SIGNERS_SH" release 9.9.9
check "with key and version the release goes on" 0 "$RC"
check "the installers hold the key" 2 "$(grep -lF "$(cut -d ' ' -f 2 "$WORK/key.pub")" "$KEYED"/install/*.sh | wc -l)"
if bash -n "$KEYED/install/proxer.sh" && bash -n "$KEYED/install/proxer-install.sh"; then ok "and are still scripts"; else fail "a synced installer has a syntax error"; fi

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
SIGN_SH="$ROOT/.github/scripts/release-sign.sh"

echo "Signing the manifest"
run PROXER_ROOT="$KEYED" -- "$SIGN_SH" "$REL/v9.9.9"
check "without the secret nothing is signed" 1 "$RC"
has "says which secret" "RELEASE_SIGNING_KEY is not set" "$OUT"
run PROXER_ROOT="$KEYED" RELEASE_SIGNING_KEY="$(cat "$WORK/other")" -- "$SIGN_SH" "$REL/v9.9.9"
check "a key the installers do not know is refused" 1 "$RC"
has "says why" "does not verify against install/release-signers" "$OUT"
check "and leaves no signature" no "$([[ -e "$REL/v9.9.9/SHA256SUMS.sig" ]] && echo yes || echo no)"
run PROXER_ROOT="$KEYED" RELEASE_SIGNING_KEY="not a key" -- "$SIGN_SH" "$REL/v9.9.9"
check "something that is no key is refused" 1 "$RC"
run PROXER_ROOT="$KEYED" RELEASE_SIGNING_KEY="$(cat "$WORK/key")" -- "$SIGN_SH" "$REL/v9.9.9"
check "the release key signs" 0 "$RC"
has "and the signature is checked" "SHA256SUMS.sig verifies against install/release-signers" "$OUT"
if grep -qF -- "$(sed -n 2p "$WORK/key")" <<<"$OUT"; then fail "the private key is printed"; else ok "the private key is not printed"; fi
check "the signature is an SSH signature" "-----BEGIN SSH SIGNATURE-----" "$(head -n 1 "$REL/v9.9.9/SHA256SUMS.sig")"

echo "The signed tag"
TAG_SH="$ROOT/.github/scripts/release-tag.sh"
tag_sh() { (cd "$REPO" && "$TAG_SH" "$@"); }
tag_verifies() { # tag_verifies TAG SIGNERS-FILE: the check docs/reference.md describes
  g -c gpg.format=ssh -c gpg.ssh.allowedSignersFile="$2" verify-tag "$1" >/dev/null 2>&1 && echo yes || echo no
}
KEY="$(cat "$WORK/key")"
OTHER="$(cat "$WORK/other")"
run PROXER_ROOT="$KEYED" RELEASE_SIGNING_KEY="$KEY" -- tag_sh 9.9.9 HEAD
check "a commit that is not on main gets no tag" 1 "$RC"
g update-ref refs/remotes/origin/main "$GOOD"
run PROXER_ROOT="$KEYED" -- tag_sh 9.9.9 HEAD
check "without the secret there is no tag" 1 "$RC"
run PROXER_ROOT="$KEYED" RELEASE_SIGNING_KEY="$KEY" -- tag_sh 9.9 HEAD
check "nor for something that is no version" 1 "$RC"
run PROXER_ROOT="$KEYED" RELEASE_SIGNING_KEY="$OTHER" -- tag_sh 9.9.9 HEAD
check "a key the installers do not know is refused" 1 "$RC"
has "says why" "does not verify against install/release-signers" "$OUT"
check "and leaves no tag" "" "$(g tag)"
run PROXER_ROOT="$KEYED" RELEASE_SIGNING_KEY="$KEY" -- tag_sh 9.9.9 HEAD
check "the release key signs the tag" 0 "$RC"
if grep -qF -- "$(sed -n 2p "$WORK/key")" <<<"$OUT"; then fail "the private key is printed"; else ok "the private key is not printed"; fi
check "on the commit" "$GOOD" "$(g rev-parse 'v9.9.9^{commit}')"
grep '^release@proxer' "$KEYED/install/release-signers" >"$WORK/tag-signers"
check "git verify-tag accepts it" yes "$(tag_verifies v9.9.9 "$WORK/tag-signers")"
run PROXER_ROOT="$KEYED" -- tag_sh 9.9.9 HEAD
check "a second run finds it and needs no key" 0 "$RC"
g update-ref refs/tags/v9.9.8 refs/tags/v9.9.9
run PROXER_ROOT="$KEYED" RELEASE_SIGNING_KEY="$KEY" -- tag_sh 9.9.8 HEAD
check "the signed tag of another version is refused" 1 "$RC"
g tag -f v9.9.8 HEAD >/dev/null
run PROXER_ROOT="$KEYED" RELEASE_SIGNING_KEY="$KEY" -- tag_sh 9.9.8 HEAD
check "an unsigned tag is refused, not replaced" 1 "$RC"
check "and stays as it was" commit "$(g cat-file -t v9.9.8)"
g tag -d v9.9.8 >/dev/null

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

# The signed release again, each time with one thing wrong about its signature.
variant() { # variant NAME: a copy of the release files of v9.9.9 under $WORK/NAME
  mkdir -p "$WORK/$1"
  cp -R "$REL/v9.9.9" "$WORK/$1/v9.9.9"
}
variant nosig
rm "$WORK/nosig/v9.9.9/SHA256SUMS.sig"
variant otherkey
rm "$WORK/otherkey/v9.9.9/SHA256SUMS.sig"
ssh-keygen -q -Y sign -f "$WORK/other" -n proxer-release "$WORK/otherkey/v9.9.9/SHA256SUMS" 2>/dev/null
variant namespace
rm "$WORK/namespace/v9.9.9/SHA256SUMS.sig"
ssh-keygen -q -Y sign -f "$WORK/key" -n file "$WORK/namespace/v9.9.9/SHA256SUMS" 2>/dev/null
# The manifest changed after it was signed: it now names the changed installer.
variant manifest
g show "$CHANGED:install/proxer-install.sh" >"$WORK/manifest/v9.9.9/proxer-install.sh"
(cd "$WORK/manifest/v9.9.9" && sha256sum proxer-9.9.9-py3-none-any.whl proxer-9.9.9-source.sha256 proxer.sh proxer-install.sh requirements.lock >SHA256SUMS)

# --- the installer inside the container --------------------------------------------------
container_tests() {
  # shellcheck source=install/proxer-install.sh
  PROXER_INSTALL_LIB=1 source "$KEYED/install/proxer-install.sh"
  trap - ERR EXIT
  set +e
  SRC_DIR="$REPO"
  PROXER_REPO="https://github.com/example/proxer.git"
  PROXER_RELEASE_URL="file://$REL"

  echo "proxer-install.sh: a release that matches its manifest"
  run -- verify_release v9.9.9 "$GOOD"
  check "accepted" 0 "$RC"
  has "says so" "v9.9.9 is the source its release manifest names (4 files; the manifest is signed by a release key)" "$OUT"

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
  has "and one for the signature" "is not signed (a release from before 9.9.9, the first signed one): installing it unverified" "$OUT"
  run PROXER_VERIFY=require -- verify_release v9.9.8 "$GOOD"
  check "but not with PROXER_VERIFY=require" 1 "$RC"

  echo "proxer-install.sh: fetching a release"
  SRC_DIR="$WORK/src"
  PROXER_REPO="file://$REPO"
  SRC_REF=refs/tags/v9.9.9
  run -- fetch_source # the signed tag from above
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
  run PROXER_RELEASE_URL="file://$WORK/manifest" -- verify_release v9.9.9 "$CHANGED"
  check "a manifest changed after signing is refused, with a tag that fits it" 1 "$RC"
  has "says why" "The signature of the manifest of v9.9.9 is not valid" "$OUT"
  has "and that nothing was used" "Nothing of this release was used" "$OUT"
  run PROXER_RELEASE_URL="file://$WORK/otherkey" -- verify_release v9.9.9 "$GOOD"
  check "a signature by another key is refused" 1 "$RC"
  has "says why" "not signed by a release key of this installer" "$OUT"
  run PROXER_RELEASE_URL="file://$WORK/namespace" -- verify_release v9.9.9 "$GOOD"
  check "a signature for another namespace is refused" 1 "$RC"
  run PROXER_RELEASE_URL="file://$WORK/nosig" -- verify_release v9.9.9 "$GOOD"
  check "a release without a signature is refused" 1 "$RC"
  has "says why" "has no signature" "$OUT"
  has "and since when releases are signed" "releases are signed from 9.9.9 on" "$OUT"
  # shellcheck disable=SC2329  # called through run
  no_since() {
    eval "release_signers() { printf '%s\n' $(printf '%q' "$(release_signers | grep -v '^# signed-since')"); }"
    "$@"
  }
  run PROXER_RELEASE_URL="file://$REL" -- no_since verify_release v9.9.8 "$GOOD"
  check "without a first signed version every release needs a signature" 1 "$RC"
  # shellcheck disable=SC2329  # called through run
  no_key() {
    release_signers() { echo "# no key yet"; }
    "$@"
  }
  run PROXER_RELEASE_URL="file://$WORK/nosig" -- no_key verify_release v9.9.9 "$GOOD"
  check "an installer without a key checks the checksums only" 0 "$RC"
  has "and says so" "is not signed (this installer carries no release key yet): installing it unverified" "$OUT"
  run PROXER_RELEASE_URL="file://$WORK/nosig" PROXER_VERIFY=require -- no_key verify_release v9.9.9 "$GOOD"
  check "but not with PROXER_VERIFY=require" 1 "$RC"
  # shellcheck disable=SC2329  # called through run
  no_ssh_keygen() {
    command() { [[ "$*" != "-v ssh-keygen" ]] && builtin command "$@"; }
    "$@"
  }
  run -- no_ssh_keygen verify_release v9.9.9 "$GOOD"
  check "without ssh-keygen nothing passes" 1 "$RC"
  has "says what is missing" "ssh-keygen (package openssh-client) is needed" "$OUT"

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
  PROXER_SH_LIB=1 source "$KEYED/install/proxer.sh"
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
  has "says so" "The installer of v9.9.9 is the one its release manifest names (the manifest is signed by a release key)" "$OUT"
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
  run PROXER_RELEASE_URL="file://$WORK/manifest" -- verify_installer "$changed"
  check "a manifest changed after signing is refused, with an installer that fits it" 1 "$RC"
  has "says why" "The signature of the manifest of v9.9.9 is not valid" "$OUT"
  has "and that nothing ran" "Nothing was run" "$OUT"
  run PROXER_RELEASE_URL="file://$WORK/otherkey" -- verify_installer "$good"
  check "a signature by another key is refused" 1 "$RC"
  run PROXER_RELEASE_URL="file://$WORK/namespace" -- verify_installer "$good"
  check "a signature for another namespace is refused" 1 "$RC"
  run PROXER_RELEASE_URL="file://$WORK/nosig" -- verify_installer "$good"
  check "a release without a signature is refused" 1 "$RC"
  has "says why" "has no signature" "$OUT"
  # shellcheck disable=SC2329  # called through run
  no_key() {
    release_signers() { echo "# no key yet"; }
    "$@"
  }
  run PROXER_RELEASE_URL="file://$WORK/nosig" -- no_key verify_installer "$good"
  check "an installer without a key checks the checksum only" 0 "$RC"
  has "and says so" "this installer carries no release key yet" "$OUT"
  run PROXER_RELEASE_URL="file://$WORK/nosig" PROXER_VERIFY=require -- no_key verify_installer "$good"
  check "but not with PROXER_VERIFY=require" 1 "$RC"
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
echo "release manifest, its signature and their check in the installers: fine"
