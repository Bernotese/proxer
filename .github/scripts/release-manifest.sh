#!/usr/bin/env bash
# Writes the manifest of a release into DIST, next to the wheel that `package` built there:
#
#   proxer-X.Y.Z-source.sha256   sha256 of every file of the commit (what the installer fetches as
#                                the git tag and builds from)
#   proxer.sh, proxer-install.sh the two installers, so that they can be checked before they run
#   requirements.lock            the dependency versions of this build
#   SHA256SUMS                   the manifest: sha256 of every file above and of the wheel
#
# SHA256SUMS is the one file a signature has to cover: everything else is reached from it. The
# version is in the names of the wheel and of the source list, so a manifest of another release
# does not pass for this one.
#
#   .github/scripts/release-manifest.sh DIST [COMMIT]     COMMIT defaults to HEAD
set -Eeuo pipefail

DIST="${1:?usage: release-manifest.sh DIST [COMMIT]}"
COMMIT="${2:-HEAD}"
ROOT="$(git rev-parse --show-toplevel)"
DIST="$(cd "$DIST" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

shopt -s nullglob
wheels=("$DIST"/proxer-*.whl)
[[ ${#wheels[@]} -eq 1 ]] || { echo "expected exactly one proxer-*.whl in $DIST, found ${#wheels[@]}" >&2; exit 1; }
version="$(basename "${wheels[0]}")"
version="${version#proxer-}"
version="${version%%-*}"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "no release version in the name of ${wheels[0]}" >&2; exit 1; }

# The files of the commit itself, not of the working tree (which holds the built UI by now).
mkdir "$TMP/src"
git -C "$ROOT" archive --format=tar "$COMMIT" | tar -x -C "$TMP/src"
names="$(git -C "$ROOT" -c core.quotePath=false ls-tree -r --name-only "$COMMIT")"
# A name sha256sum would have to escape cannot be checked line by line later.
if bad="$(grep -vE '^[A-Za-z0-9._/@+-]+$' <<<"$names")"; then
  echo "file names the source list cannot hold:" >&2
  echo "$bad" >&2
  exit 1
fi
list="proxer-$version-source.sha256"
(cd "$TMP/src" && LC_ALL=C sort <<<"$names" | xargs -d '\n' sha256sum --) >"$DIST/$list"

git -C "$ROOT" show "$COMMIT:install/proxer.sh" >"$DIST/proxer.sh"
git -C "$ROOT" show "$COMMIT:install/proxer-install.sh" >"$DIST/proxer-install.sh"
git -C "$ROOT" show "$COMMIT:backend/requirements.lock" >"$DIST/requirements.lock"

(cd "$DIST" && sha256sum -- "$(basename "${wheels[0]}")" "$list" proxer.sh proxer-install.sh requirements.lock >SHA256SUMS)
echo "Release manifest of Proxer $version ($(git -C "$ROOT" rev-parse --short "$COMMIT"), $(wc -l <"$DIST/$list") source files):"
cat "$DIST/SHA256SUMS"
