#!/usr/bin/env bash
# The update of Proxer from the web UI, for real: a Debian 13 container with systemd in which Proxer is
# installed from a release, and then updated through the REST API by the service itself. github.com and
# api.github.com are a small server in the container with a test repository, whose releases are made from
# this checkout and signed with a key of this run. Everything else is what an install does.
#
#   .github/scripts/update-test.sh        needs docker; about fifteen minutes. KEEP=1 leaves the container
#
# It checks: requests a broken-in service could make are refused; an update that is cut off by a power
# loss, or finds no room for its rollback point, changes nothing and does not start again; no rollback starts
# meanwhile; an update that works, with breaking changes to confirm; one that does not start
# is rolled back and says so.
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
NAME="proxer-update-test-$$"
WORK="$(mktemp -d)"
cleanup() {
  local code=$?
  if [[ $code -ne 0 ]]; then
    docker exec "$NAME" sh -c 'cat /var/lib/proxer-update/status.json; echo; tail -n 40 /var/lib/proxer-update/update.log
      journalctl -u proxer-self-update -u proxer-self-update.path -n 30 --no-pager' 2>&1 | sed 's/^/   /' || true
  fi
  [[ -n "${KEEP:-}" ]] || docker rm -f "$NAME" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT
# shellcheck source=.github/scripts/systemd-container.sh
source "$ROOT/.github/scripts/systemd-container.sh"
in_ct() { docker exec "$NAME" "$@"; }

# --- the releases: BASE is installed, GOOD works, BAD does not start, UNSIGNED has no signature ---------
REPO="$WORK/www/test/proxer"
FILES="$WORK/www/test/proxer-files"
mkdir -p "$REPO" "$FILES"
(cd "$ROOT" && git ls-files -co --exclude-standard -z | tar -c --null --ignore-failed-read -T - 2>/dev/null) | tar -x -C "$REPO"
ssh-keygen -q -t ed25519 -N '' -C test-release -f "$WORK/key"
{
  echo "# signed-since: 0.0.1"
  echo "release@proxer namespaces=\"proxer-release,git\" $(cut -d ' ' -f 1,2 "$WORK/key.pub")"
} >"$REPO/install/release-signers"
PROXER_ROOT="$REPO" "$ROOT/.github/scripts/release-signers.sh" sync
g() { git -C "$REPO" -c user.name=test -c user.email=test@example.org "$@"; }
git init -q -b main "$REPO"
BASE="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$REPO/backend/proxer/__init__.py")"
GOOD="${BASE%.*}.$((${BASE##*.} + 1))"
BAD="${BASE%.*}.$((${BASE##*.} + 2))"
UNSIGNED="${BASE%.*}.$((${BASE##*.} + 9))"

release() { # release VERSION: commit, tag, manifest and signature
  local v="$1" dist="$FILES/v$1"
  sed -i "s/^__version__ = .*/__version__ = \"$v\"/" "$REPO/backend/proxer/__init__.py"
  sed -i "0,/^version = .*/s//version = \"$v\"/" "$REPO/backend/pyproject.toml"
  g add -A
  g commit -qm "Release $v" --allow-empty
  g update-ref refs/remotes/origin/main HEAD
  (cd "$REPO" && PROXER_ROOT="$REPO" RELEASE_SIGNING_KEY="$(cat "$WORK/key")" "$ROOT/.github/scripts/release-tag.sh" "$v" HEAD >/dev/null)
  mkdir -p "$dist"
  echo wheel >"$dist/proxer-$v-py3-none-any.whl"
  (cd "$REPO" && "$ROOT/.github/scripts/release-manifest.sh" "$dist" >/dev/null)
  PROXER_ROOT="$REPO" RELEASE_SIGNING_KEY="$(cat "$WORK/key")" "$ROOT/.github/scripts/release-sign.sh" "$dist" >/dev/null
}
release "$BASE"
release "$GOOD"
echo 'raise RuntimeError("this release does not start")' >>"$REPO/backend/proxer/main.py"
release "$BAD"
g revert --no-edit HEAD >/dev/null
release "$UNSIGNED"
rm "$FILES/v$UNSIGNED/SHA256SUMS.sig"
# published one after the other: a tag that is not there yet is kept aside
for v in "$GOOD" "$BAD" "$UNSIGNED"; do g update-ref "refs/hidden/v$v" "refs/tags/v$v"; g tag -d "v$v" >/dev/null; done
echo '[]' >"$FILES/releases.json"

# --- github.com in the container --------------------------------------------------------------------------
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2 -subj "/CN=test CA" \
  -addext "subjectAltName=DNS:github.com,DNS:api.github.com" -keyout "$WORK/www/tls.key" -out "$WORK/www/tls.crt" 2>/dev/null
cat >"$WORK/www/server.py" <<'PY'
import http.server, os, ssl, subprocess
WWW = "/srv/www"
class Handler(http.server.BaseHTTPRequestHandler):
    def answer(self, code, body=b"", kind="application/octet-stream", more=()):
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), *more): self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)
    def handle_any(self):
        path, _, query = self.path.partition("?")
        if self.headers.get("Host", "").startswith("api."):
            return self.answer(200, open(f"{WWW}/test/proxer-files/releases.json", "rb").read(), "application/json")
        files = "/test/proxer/releases/download/"
        if path.startswith(files) and ".." not in path:
            try: return self.answer(200, open(f"{WWW}/test/proxer-files/{path[len(files):]}", "rb").read())
            except OSError: return self.answer(404)
        if not path.startswith("/test/proxer.git/"): return self.answer(404)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        env = {**os.environ, "GIT_PROJECT_ROOT": f"{WWW}/test/proxer/.git", "GIT_HTTP_EXPORT_ALL": "1", "QUERY_STRING": query,
               "PATH_INFO": path[len("/test/proxer.git"):], "REQUEST_METHOD": self.command, "CONTENT_LENGTH": str(len(body)),
               "CONTENT_TYPE": self.headers.get("Content-Type", ""), "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
               "GIT_PROTOCOL": self.headers.get("Git-Protocol", "")}
        out = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True).stdout
        head, _, rest = out.partition(b"\r\n\r\n")
        more = [tuple(h.split(": ", 1)) for h in head.decode().split("\r\n") if h]
        code = next((int(v[:3]) for k, v in more if k == "Status"), 200)
        kind = next((v for k, v in more if k == "Content-Type"), "text/plain")
        self.answer(code, rest, kind)
    do_GET = do_POST = handle_any
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 443), Handler)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(f"{WWW}/tls.crt", f"{WWW}/tls.key")
srv.socket = ctx.wrap_socket(srv.socket, server_side=True); srv.serve_forever()
PY
start_container "$NAME" --add-host github.com:127.0.0.1 --add-host api.github.com:127.0.0.1
in_ct mkdir -p /srv/www
docker cp -q "$WORK/www/." "$NAME:/srv/www/"
in_ct bash -c 'set -e; apt-get install -y -qq --no-install-recommends git python3 >/dev/null 2>&1 ||
    { apt-get update -qq; apt-get install -y -qq --no-install-recommends git python3 >/dev/null; }
  chown -R root:root /srv/www; git config --system --add safe.directory /srv/www/test/proxer/.git
  git -C /srv/www/test/proxer config transfer.hideRefs refs/hidden
  cp /srv/www/tls.crt /usr/local/share/ca-certificates/test.crt; update-ca-certificates >/dev/null 2>&1
  printf "[Service]\nExecStart=/usr/bin/python3 /srv/www/server.py\n[Install]\nWantedBy=multi-user.target\n" >/etc/systemd/system/fake-github.service
  systemctl daemon-reload; systemctl enable -q --now fake-github; sleep 1
  git ls-remote -q https://github.com/test/proxer.git'

publish() { # publish VERSION [NOTES]: the tag, and the release with its notes
  in_ct git -C /srv/www/test/proxer update-ref "refs/tags/v$1" "refs/hidden/v$1"
  docker exec -i "$NAME" python3 - "$1" "${2:-}" <<'PY'
import json, sys
p = "/srv/www/test/proxer-files/releases.json"; v, notes = sys.argv[1:]
rows = json.load(open(p)); rows.insert(0, {"tag_name": f"v{v}", "name": f"Proxer {v}", "published_at": "2026-01-01T00:00:00Z", "body": notes,
    "html_url": f"https://github.com/test/proxer/releases/tag/v{v}"}); json.dump(rows, open(p, "w"))
PY
}

# --- install ---------------------------------------------------------------------------------------------
docker cp -q "$REPO/install/proxer-install.sh" "$NAME:/root/proxer-install.sh"
in_ct env PROXER_REPO=https://github.com/test/proxer.git PROXER_SEED_NODE=pve bash /root/proxer-install.sh
# Python brings its own list of CAs
in_ct runuser -u proxer -- sh -c 'echo SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt >>/etc/proxer/proxer.env'
in_ct systemctl restart proxer.service

api() { # api METHOD PATH [BODY]: the answer, "" while Proxer is away
  in_ct curl -sk -m 20 -b /root/jar -c /root/jar -X "$1" ${3:+-H "Content-Type: application/json" -d "$3"} "https://127.0.0.1:8443$2" || true
}
up() { for _ in $(seq 1 60); do [[ "$(api GET /api/health)" == *true* ]] && return 0; sleep 1; done; return 1; }
get() { jq -r "$1" <<<"$2"; }
version() { in_ct /opt/proxer/venv/bin/python -c 'import proxer; print(proxer.__version__)'; }
follows() { in_ct sed -n 's/.*then export \(.*\); fi$/\1/p' /usr/local/bin/proxer-update; }
settled() { # the state once nothing is going on any more
  local st="" s
  for _ in $(seq 1 900); do
    # a request that is still there: the state is the one of the update before
    in_ct test -e /run/proxer/update-request -o -L /run/proxer/update-request && { sleep 1; continue; }
    st="$(in_ct cat /var/lib/proxer-update/status.json 2>/dev/null || true)"
    s="$(jq -r .state <<<"$st" 2>/dev/null || true)"
    [[ -n "$s" && "$s" != running && "$(in_ct systemctl is-active proxer-self-update.service || true)" != activating ]] &&
      { echo "$st"; return 0; }
    sleep 1
  done
  return 1
}
up
# Every release has the same web UI: a file in it tells whether the installed one was replaced.
STATIC=/opt/proxer/src/backend/proxer/static
mark_ui() { in_ct sh -c "echo '$1' >$STATIC/marked"; }
ui() { in_ct sh -c "[ -s $STATIC/index.html ] || echo broken; cat $STATIC/marked 2>/dev/null || echo new"; }
source_at() { in_ct git -C /opt/proxer/src show -s --format=%s HEAD; }
login() {
  local pw
  pw="$(in_ct sed -n 's/^Proxer admin password: //p' /root/proxer.creds)"
  api POST /api/auth/login "$(jq -cn --arg p "$pw" '{username: "admin", password: $p}')" >/dev/null
}
login
updates() { in_ct journalctl -u proxer-self-update.service -o cat --no-pager | grep -c '^updating Proxer' || true; }
start() { # start VERSION ORDER: the request is accepted, and a second one is not
  local got
  UPDATES="$(updates)"
  got="$(api POST /api/update/start "$2")"
  # root takes the request at once: the answer can be from before that or from after it
  check "started" "yes $1" "$(get '(if .state == "requested" or .state == "running" then "yes" else .state // .detail end) + " " + (.to // "")' "$got")"
  check "a second time is refused" null "$(get .state "$(api POST /api/update/start "$2")")"
}
ran_once() { check "exactly one update ran" $((UPDATES + 1)) "$(updates)"; }

echo
echo "After the install"
check "version" "$BASE" "$(version)"
check "waits for requests" active "$(in_ct systemctl is-active proxer-self-update.path || true)"
check "nothing was updated yet" idle "$(get .state "$(api GET /api/update/run)")"
st="$(api GET '/api/update?lookup=true')"
check "the newest release is installed" current "$(get .target.state "$st")"
check "and only that keeps it from an update" current "$(get '[.start.blockers[].id] | join(",")' "$st")"
check "the service cannot write the state" 1 "$(in_ct runuser -u proxer -- sh -c 'touch /var/lib/proxer-update/x 2>/dev/null; echo $?')"

echo "Requests of a service that somebody broke into"
ask() { # ask "what" SHELL-COMMAND EXPECTED-REASON: as the service user, with the request in $R
  in_ct rm -f /var/lib/proxer-update/status.json
  in_ct runuser -u proxer -- env R=/run/proxer/update-request sh -c "$2"
  local got
  sleep 1
  got="$(settled)"
  check "$1" "refused" "$(get .state "$got")"
  [[ "$(get .error "$got")" == *"$3"* ]] || check "$1: why" "$3" "$(get .error "$got")"
}
# shellcheck disable=SC2016  # $R is for the shell in the container
{
  ask "a link to a file of root's" 'ln -s /etc/shadow "$R"' "not a plain file"
  ask "a named pipe" 'mkfifo "$R"' "not a plain file"
  ask "a folder" 'mkdir "$R"' "not a plain file"
  ask "a command" 'echo "99.0.0; touch /root/broken-in" >"$R.n"; mv "$R.n" "$R"' "does not name a version"
  ask "a setting" 'printf "99.0.0\nPROXER_VERIFY=no\n" >"$R.n"; mv "$R.n" "$R"' "does not name a version"
  ask "much text" 'head -c 100000 /dev/zero >"$R.n"; mv "$R.n" "$R"' "too long"
  ask "an older version" 'echo 0.1.0 >"$R.n"; mv "$R.n" "$R"' "not older"
}
check "nothing was run" no "$(in_ct sh -c '[ -e /root/broken-in ] && echo yes || echo no')"
check "the service was not stopped" 0 "$(in_ct systemctl show proxer.service -p NRestarts --value)"
publish "$UNSIGNED"
in_ct runuser -u proxer -- sh -c "echo $UNSIGNED >/run/proxer/n; mv /run/proxer/n /run/proxer/update-request"
sleep 2
got="$(settled)"
check "a release without a signature" failed "$(get .state "$got")"
[[ "$(get .error "$got")" == *"has no signature"* ]] || check "why" "has no signature" "$(get .error "$got")"
check "nothing changed" "$BASE none" "$(version) $(get .rollback "$got")"
in_ct git -C /srv/www/test/proxer update-ref -d "refs/tags/v$UNSIGNED"

echo "An update that is cut off by a power loss"
mark_ui "of $BASE"
publish "$GOOD" "## Breaking changes
- The first thing <b>works</b> differently

## Changes
- A new page"
in_ct systemctl restart proxer.service # it keeps the last answer of the repository for a while
up
st="$(api GET '/api/update?lookup=true')"
check "the release is found" "$GOOD true" "$(get '.target.version + " " + (.start.possible | tostring)' "$st")"
check "its breaking changes" "some The first thing works differently" "$(get '.changes.breaking.state + " " + .changes.breaking.items[0].text' "$st")"
order="$(jq -c '{version: .target.version, seen: .changes.breaking.mark}' <<<"$st")"
[[ "$(api POST /api/update/start "$order")" == *"Confirm the breaking changes"* ]] || check "without the confirmation" refused started
order="$(jq -c '. + {accept_breaking: true}' <<<"$order")"
start "$GOOD" "$order"
sleep 3
check "no run starts meanwhile" 409 "$(in_ct curl -sk -o /dev/null -w '%{http_code}' -b /root/jar -X POST -H 'Content-Type: application/json' -d '{"action":"plan"}' https://127.0.0.1:8443/api/jobs)"
for _ in $(seq 1 120); do [[ "$(get .step "$(api GET /api/update/run)")" == Building* ]] && break; sleep 1; done
# the program itself comes with the first rollback point
got="$(in_ct bash /opt/proxer/src/install/proxer-rollback.sh --yes 2>&1 || true)"
[[ "$got" == *"is running already"* ]] || check "no rollback starts meanwhile" "is running already" "$got"
docker kill -s KILL "$NAME" >/dev/null
docker start "$NAME" >/dev/null
wait_for_systemd "$NAME"
up
login
got="$(api GET /api/update/run)"
check "it is reported" interrupted "$(get .state "$got")"
check "and does not start again" inactive "$(in_ct systemctl is-active proxer-self-update.service || true)"
check "the old version runs" "$BASE" "$(get .installed "$got")"
check "with its web UI" "of $BASE" "$(ui)"
[[ "$(get .error "$got")" == *"before it changed anything"* ]] || check "it says that nothing was changed" yes "$(get .error "$got")"
ran_once

echo "One that is cut off while it saves the rollback point"
in_ct runuser -u proxer -- sh -c 'head -c 400M /dev/urandom >/var/lib/proxer/large' # that takes a while then
start "$GOOD" "$order"
# shellcheck disable=SC2016  # for the shell in the container
in_ct sh -c 'for _ in $(seq 1 6000); do ls -d /var/lib/proxer-rollback/.new-*/files.tar.gz >/dev/null 2>&1 && exit; sleep 0.1; done; exit 1'
docker kill -s KILL "$NAME" >/dev/null
docker start "$NAME" >/dev/null
wait_for_systemd "$NAME"
up
login
check "it is reported" interrupted "$(get .state "$(api GET /api/update/run)")"
check "the old version runs with its web UI" "$BASE of $BASE" "$(version) $(ui)"
check "half a rollback point is none" "No rollback points" "$(in_ct bash /opt/proxer/src/install/proxer-rollback.sh --list | cut -d ' ' -f 1-3)"
ran_once

echo "One without room for the rollback point"
in_ct mount -t tmpfs -o size=20m tmpfs /var/lib/proxer-rollback
start "$GOOD" "$order"
got="$(settled)"
up
check "it says that nothing was changed" "failed none" "$(get '.state + " " + .rollback' "$got")"
[[ "$(get .error "$got")" == *"could not save the rollback point"* ]] || check "why" "could not save" "$(get .error "$got")"
check "the old version runs with its web UI" "$BASE of $BASE" "$(version) $(ui)"
check "and its source" "Release $BASE" "$(source_at)"
ran_once
in_ct umount /var/lib/proxer-rollback
in_ct rm -f /var/lib/proxer/large
in_ct systemctl restart proxer.service # it started with that file system and would keep seeing it
up

echo "One that is cut off after its rollback point"
start "$GOOD" "$order"
# shellcheck disable=SC2016  # for the shell in the container
in_ct sh -c 'for _ in $(seq 1 6000); do [ -s /var/lib/proxer-update/point ] && exit; sleep 0.1; done; exit 1'
docker kill -s KILL "$NAME" >/dev/null
docker start "$NAME" >/dev/null
wait_for_systemd "$NAME"
point="$(in_ct cut -d ' ' -f 2 /var/lib/proxer-update/point)"
in_ct test -d "/var/lib/proxer-rollback/$point"
in_ct proxer-rollback --yes --no-backup "$point"
up
login
got="$(api GET /api/update/run)"
check "gone back by hand" "interrupted $BASE of $BASE" "$(get .state "$got") $(version) $(ui)"
[[ "$(get .error "$got")" == *"was put back"* ]] || check "it says so" yes "$(get .error "$got")"
ran_once

echo "An update that works"
before="$(get .instance "$(api GET /api/health)")"
start "$GOOD" "$order"
settled >/dev/null
up
got="$(api GET /api/update/run)"
check "the page reads" "succeeded $GOOD $GOOD" "$(get '.state + " " + .to + " " + .installed' "$got")"
[[ "$before" != "$(get .instance "$(api GET /api/health)")" ]] || check "another process answers" yes no
[[ "$(get .log "$got")" == *"signed by a release key"* ]] || check "the log says that it is signed" yes no
check "its web UI" new "$(ui)"
check "it still follows the latest release" PROXER_VERSION=latest "$(follows)"
check "the service" active "$(in_ct systemctl is-active proxer.service || true)"
check "waits for the next request" active "$(in_ct systemctl is-active proxer-self-update.path || true)"
check "a rollback point" "$BASE" "$(get '.rollback.points[0].version' "$(api GET /api/update)")"
sleep 25 # the scheduler writes it with its next tick
check "in the audit log" "Updated Proxer" "$(get '[.entries[] | select(.via == "system")][0].what' "$(api GET /api/audit)")"
ran_once

echo "An update that does not start"
mark_ui "of $GOOD"
publish "$BAD" "Nothing special"
in_ct systemctl restart proxer.service
up
st="$(api GET '/api/update?lookup=true')"
check "the release is found" "$BAD none" "$(get '.target.version + " " + .changes.breaking.state' "$st")"
start "$BAD" "$(jq -c '{version: .target.version, seen: .changes.breaking.mark}' <<<"$st")"
settled >/dev/null
up
got="$(api GET /api/update/run)"
check "the page reads" "failed done $GOOD" "$(get '.state + " " + .rollback + " " + .installed' "$got")"
echo "       it says: $(get .error "$got")"
ran_once
check "the version before runs" "$GOOD active" "$(version) $(in_ct systemctl is-active proxer.service || true)"
check "with its web UI" "of $GOOD" "$(ui)"
check "and still follows the latest release" PROXER_VERSION=latest "$(follows)"
check "a run starts again" 200 "$(in_ct curl -sk -o /dev/null -w '%{http_code}' -b /root/jar -X POST -H 'Content-Type: application/json' -d '{"action":"plan"}' https://127.0.0.1:8443/api/jobs)"
echo "Update from the web UI: fine"
