#!/usr/bin/env bash
# Known vulnerabilities in the locked dependencies, one ecosystem per call:
#
#   .github/scripts/deps-audit.sh python    backend/requirements.lock, with pip-audit (PyPI advisories)
#   .github/scripts/deps-audit.sh npm       frontend/package-lock.json, with npm audit (high and critical)
#
# Only the lock files are read; nothing is installed or run from the dependencies. Exit codes:
#   0  nothing known
#   1  vulnerable dependencies (listed)
#   2  the scanner itself failed (no answer from the advisory service, broken lock file): this
#      says nothing about the dependencies; see docs/ci.md, "Dependency audits"
set -Euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT="$(mktemp)"
ERR="$(mktemp)"
trap 'rm -f "$OUT" "$ERR"' EXIT

# In a GitHub Actions log these lines become the annotations of the run.
note() { # note error|notice text
  if [[ -n "${GITHUB_ACTIONS:-}" ]]; then echo "::$1::$2"; else echo "$1: $2"; fi
}
scanner_failed() { # scanner_failed NAME
  echo "--- output of $1 ---"
  cat "$ERR"
  [[ ! -s "$OUT" ]] || head -c 2000 "$OUT"
  echo
  note error "$1 did not finish: this is a failure of the scanner, not a finding. Run the job again; docs/ci.md (Dependency audits) says what to do when it stays down."
  exit 2
}

audit_python() {
  local lock="$ROOT/backend/requirements.lock" count
  command -v pip-audit >/dev/null || { echo "pip-audit is not installed (pip install pip-audit)" >"$ERR"; scanner_failed pip-audit; }
  # --require-hashes with --disable-pip: the lock file is taken as it is, nothing is resolved or installed.
  pip-audit --requirement "$lock" --require-hashes --disable-pip --progress-spinner off \
    --format json --output "$OUT" 2>"$ERR"
  jq -e '.dependencies | type == "array" and length > 0' "$OUT" >/dev/null 2>&1 || scanner_failed pip-audit
  # A package the advisory service could not be asked about is not a clean package.
  if jq -e '[.dependencies[] | select(has("skip_reason"))] | length > 0' "$OUT" >/dev/null; then
    jq -r '.dependencies[] | select(has("skip_reason")) | "  \(.name): \(.skip_reason)"' "$OUT" >>"$ERR"
    scanner_failed pip-audit
  fi
  count="$(jq '[.dependencies[] | select(.vulns | length > 0) | .name] | unique | length' "$OUT")"
  if [[ "$count" -eq 0 ]]; then
    echo "Python: no known vulnerabilities in the $(jq '.dependencies | length' "$OUT") packages of backend/requirements.lock"
    return 0
  fi
  echo "Python: $count vulnerable package(s) in backend/requirements.lock"
  jq -r '[.dependencies[] | select(.vulns | length > 0) | . as $d | .vulns[] |
    "  \($d.name) \($d.version): \(.id)\(if (.aliases | length) > 0 then " (" + (.aliases | sort | join(", ")) + ")" else "" end), fixed in \(if (.fix_versions | length) > 0 then (.fix_versions | join(", ")) else "no release yet" end)"] | unique[]' "$OUT"
  note error "$count Python package(s) in backend/requirements.lock have known vulnerabilities (list above). Raise them in backend/pyproject.toml and run 'make lock'."
  return 1
}

audit_npm() {
  local total high
  (cd "$ROOT/frontend" && npm audit --package-lock-only --json >"$OUT" 2>"$ERR")
  # npm exits 1 for findings and for its own failures alike: the report tells them apart.
  jq -e 'has("metadata") and (has("error") | not)' "$OUT" >/dev/null 2>&1 || scanner_failed "npm audit"
  total="$(jq '.metadata.vulnerabilities.total' "$OUT")"
  high="$(jq '.metadata.vulnerabilities | .high + .critical' "$OUT")"
  if [[ "$total" -gt 0 ]]; then
    echo "npm: $total package(s) with known vulnerabilities in frontend/package-lock.json"
    jq -r '.vulnerabilities | to_entries[] |
      "  \(.key) \(.value.range): \(.value.severity)\(if .value.isDirect then ", direct dependency" else "" end), \(if .value.fixAvailable == false then "no fix yet" else "fix available" end)"' "$OUT"
  fi
  if [[ "$high" -eq 0 ]]; then
    echo "npm: no known high or critical vulnerabilities in the $(jq '.metadata.dependencies.total' "$OUT") packages of frontend/package-lock.json"
    [[ "$total" -eq 0 ]] || note notice "$total npm package(s) have known vulnerabilities below 'high' (list above)."
    return 0
  fi
  note error "$high npm package(s) in frontend/package-lock.json have known high or critical vulnerabilities (list above). Run 'npm audit fix' in frontend/ and commit package-lock.json."
  return 1
}

case "${1:-}" in
  python) audit_python ;;
  npm) audit_npm ;;
  *)
    echo "usage: deps-audit.sh python|npm" >&2
    exit 2
    ;;
esac
