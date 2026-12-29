#!/usr/bin/env bash
# Creates the signed tag of a release, vVERSION on COMMIT, in the local repository, with the private
# key in the environment variable RELEASE_SIGNING_KEY (the one that signs the manifest, see
# release-sign.sh), and checks it against install/release-signers. It does not push.
#
#   RELEASE_SIGNING_KEY="$(cat key)" .github/scripts/release-tag.sh VERSION COMMIT
#
# COMMIT must be on origin/main. A tag that is there already is never moved: it has to be the
# signed tag of the same commit (a job that is run again), anything else is refused.
set -Eeuo pipefail

VERSION="${1:?usage: release-tag.sh VERSION COMMIT}"
COMMIT="${2:?usage: release-tag.sh VERSION COMMIT}"
ROOT="${PROXER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
TAG="v$VERSION"
fail() {
  if [[ -n "${GITHUB_ACTIONS:-}" ]]; then echo "::error::$1"; else echo "error: $1" >&2; fi
  exit 1
}

[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "'$VERSION' is not a version like 1.2.3"
COMMIT="$(git rev-parse -q --verify "$COMMIT^{commit}")" || fail "No such commit: $2"
git merge-base --is-ancestor "$COMMIT" refs/remotes/origin/main ||
  fail "$COMMIT is not on main: only what was merged is released"

umask 077
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
grep -vE '^[[:space:]]*(#|$)' "$ROOT/install/release-signers" >"$WORK/signers" || true
[[ -s "$WORK/signers" ]] || fail "install/release-signers holds no key to check the tag against"

# The signature covers the name and the commit in the tag object, so both are read from there:
# the ref alone could point to the signed tag of another release.
is_release_tag() {
  [[ "$(git cat-file -t "refs/tags/$TAG")" == tag ]] &&
    [[ "$(git for-each-ref --format='%(tag) %(objecttype) %(*objectname)' "refs/tags/$TAG")" == "$TAG tag $COMMIT" ]] &&
    git -c gpg.format=ssh -c gpg.ssh.allowedSignersFile="$WORK/signers" verify-tag "refs/tags/$TAG" >/dev/null 2>&1
}

if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
  is_release_tag || fail "$TAG exists and is not the signed tag of $COMMIT. A tag is never moved: release a new version."
  echo "$TAG is there already, signed, on $COMMIT"
  exit 0
fi

[[ -n "${RELEASE_SIGNING_KEY:-}" ]] ||
  fail "The secret RELEASE_SIGNING_KEY is not set: the release gets no tag. docs/ci.md (Signing key) says how to create the key."
printf '%s\n' "$RELEASE_SIGNING_KEY" >"$WORK/key"
unset RELEASE_SIGNING_KEY
# No terminal and no askpass: a key with a passphrase fails here instead of waiting for input.
if ! SSH_ASKPASS=/bin/false SSH_ASKPASS_REQUIRE=never \
  git -c gpg.format=ssh -c gpg.ssh.program=ssh-keygen -c user.signingkey="$WORK/key" \
  -c user.name="github-actions[bot]" -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
  tag -s -m "Proxer $VERSION" "$TAG" "$COMMIT" </dev/null >/dev/null 2>&1; then
  rm -f "$WORK/key"
  fail "git could not sign $TAG: RELEASE_SIGNING_KEY must be an OpenSSH private key without a passphrase"
fi
rm -f "$WORK/key"
if ! is_release_tag; then
  git tag -d "$TAG" >/dev/null
  fail "The signature of $TAG does not verify against install/release-signers: RELEASE_SIGNING_KEY is not the private key of a key listed there"
fi
echo "$TAG is signed and verifies against install/release-signers (commit $COMMIT)"
