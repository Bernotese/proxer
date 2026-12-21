#!/usr/bin/env bash
# Signs the manifest of a release: DIST/SHA256SUMS -> DIST/SHA256SUMS.sig, with the private key
# in the environment variable RELEASE_SIGNING_KEY (in CI: the Actions secret of that name), then
# checks the signature against install/release-signers, which is what the installers trust. A
# release that would not pass there is not published.
#
#   RELEASE_SIGNING_KEY="$(cat key)" .github/scripts/release-sign.sh DIST
#
# The key is an unencrypted OpenSSH private key (ssh-keygen -t ed25519 -N ''). It is written to a
# file only this user can read, for the one ssh-keygen call, and is never printed.
set -Eeuo pipefail

DIST="${1:?usage: release-sign.sh DIST}"
ROOT="${PROXER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
SIGNERS="$ROOT/install/release-signers"
fail() {
  if [[ -n "${GITHUB_ACTIONS:-}" ]]; then echo "::error::$1"; else echo "error: $1" >&2; fi
  exit 1
}

[[ -f "$DIST/SHA256SUMS" ]] || fail "No manifest $DIST/SHA256SUMS to sign"
[[ -n "${RELEASE_SIGNING_KEY:-}" ]] ||
  fail "The secret RELEASE_SIGNING_KEY is not set: the release is not published, because it would be unsigned. docs/ci.md (Signing key) says how to create the key."

umask 077
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
printf '%s\n' "$RELEASE_SIGNING_KEY" >"$WORK/key"
unset RELEASE_SIGNING_KEY
rm -f "$DIST/SHA256SUMS.sig"
# No terminal and no askpass: a key with a passphrase fails here instead of waiting for input.
if ! SSH_ASKPASS=/bin/false SSH_ASKPASS_REQUIRE=never ssh-keygen -Y sign -f "$WORK/key" -n proxer-release \
  "$DIST/SHA256SUMS" </dev/null >/dev/null 2>"$WORK/err"; then
  rm -f "$WORK/key"
  fail "ssh-keygen could not sign the manifest: RELEASE_SIGNING_KEY must be an OpenSSH private key without a passphrase"
fi
rm -f "$WORK/key"

grep -vE '^[[:space:]]*(#|$)' "$SIGNERS" >"$WORK/signers" || true
[[ -s "$WORK/signers" ]] || { rm -f "$DIST/SHA256SUMS.sig"; fail "install/release-signers holds no key to check the signature against"; }
if ! ssh-keygen -Y verify -f "$WORK/signers" -I release@proxer -n proxer-release \
  -s "$DIST/SHA256SUMS.sig" <"$DIST/SHA256SUMS" >/dev/null 2>&1; then
  rm -f "$DIST/SHA256SUMS.sig"
  fail "The signature does not verify against install/release-signers: RELEASE_SIGNING_KEY is not the private key of a key listed there. Nothing is published."
fi
chmod 0644 "$DIST/SHA256SUMS.sig"
echo "Signed the manifest: SHA256SUMS.sig verifies against install/release-signers ($(ssh-keygen -Y find-principals -f "$WORK/signers" -s "$DIST/SHA256SUMS.sig" 2>/dev/null | head -n 1))"
