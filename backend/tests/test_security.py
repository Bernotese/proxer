"""Fixes from the security review: token binding, TLS, sandbox, input checks, secrets in logs."""
import shutil
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from hub012 import hub_modules
from pydantic import ValidationError
from test_api import env  # noqa: F401  (the API fixture)

from proxer.auth import Auth, hash_password, needs_rehash
from proxer.engine import NullReporter
from proxer.engine.modules import MaskingReporter, Module, check_inputs, make_env, render_value
from proxer.engine.steps import AptRepo, File, StepError
from proxer.models import VM, Image, Settings
from proxer.proxmox import ProxmoxClient, ProxmoxError, StatusService, tls_context
from proxer.store import Store

# --- token binding and TLS ---------------------------------------------------------------------


def test_token_is_bound_to_the_pinned_endpoint(tmp_path):
    senv = tmp_path / "secrets.env"
    senv.write_text("PROXMOX_VE_API_TOKEN=proxer@pve!proxer=abc\n")
    st = StatusService(senv)
    st.pin(endpoint="https://192.168.1.5:8006/")
    assert senv.stat().st_mode & 0o777 == 0o600
    assert "PROXMOX_VE_API_TOKEN=proxer@pve!proxer=abc" in senv.read_text()
    good = Settings(proxmox_endpoint="https://192.168.1.5:8006")
    st.client(good).close()  # same endpoint (trailing slash does not matter)
    with pytest.raises(ProxmoxError, match="not the one the API token is bound to"):
        st.client(Settings(proxmox_endpoint="https://evil.example:8006/"))
    st.pin(endpoint="https://10.0.0.2:8006/")
    assert senv.read_text().count("PROXMOX_VE_ENDPOINT=") == 1


def test_tls_mode(tmp_path):
    senv = tmp_path / "secrets.env"
    senv.write_text("PROXMOX_VE_API_TOKEN=x@pve!y=z\n")
    st = StatusService(senv)
    assert Settings().proxmox_insecure is False
    assert st.tls_mode(Settings()) == "system"
    assert st.tls_mode(Settings(proxmox_insecure=True)) == "off"
    (tmp_path / "pve-ca.pem").write_text("x")
    assert st.tls_mode(Settings(proxmox_insecure=True)) == "ca"  # the CA always wins


def _self_signed(tmp: Path) -> tuple[Path, Path]:
    key, cert = tmp / "key.pem", tmp / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out",
                    str(cert), "-days", "1", "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
                   check=True, capture_output=True)
    return cert, key


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_pinned_certificate_is_verified_before_the_token_is_sent(tmp_path):
    cert, key = _self_signed(tmp_path)
    (tmp_path / "other").mkdir()
    other, _ = _self_signed(tmp_path / "other")
    seen: list[str] = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization", ""))
            body = b'{"data": {"version": "9.1"}}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert), str(key))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"https://127.0.0.1:{srv.server_address[1]}/"
    try:
        c = ProxmoxClient(url, "tok", verify=tls_context(cert))
        assert c.version()["version"] == "9.1"
        c.close()
        bad = ProxmoxClient(url, "tok", verify=tls_context(other))
        with pytest.raises(ProxmoxError, match="cannot reach"):
            bad.version()
        bad.close()
        assert seen == ["PVEAPIToken=tok"]  # the wrong certificate never got the token
    finally:
        srv.shutdown()


def test_put_settings_guards(env):  # noqa: F811
    c = env
    s = c.get("/api/settings").json()
    pinned = c.main.status.pinned_endpoint()
    assert pinned == s["proxmox_endpoint"]  # bound on the first start
    r = c.put("/api/settings", json={**s, "proxmox_endpoint": "https://evil.example:8006/"})
    assert r.status_code == 422 and "bound to" in r.json()["detail"]
    r = c.put("/api/settings", json={**s, "storage_mount": "/etc"})
    assert r.status_code == 422
    r = c.put("/api/settings", json={**s, "default_bridge": "vmbr0,firewall=0"})
    assert r.status_code == 422
    assert c.put("/api/settings", json={**s, "drift_interval_min": 30}).status_code == 200
    conn = c.get("/api/settings/connection").json()
    assert conn["pinned_endpoint"] == pinned and conn["tls"] in ("system", "off")


# --- models ---------------------------------------------------------------------------------


@pytest.mark.parametrize("data", [
    {"name": "a", "node": "pve/../../access"},
    {"name": "a", "network": {"bridge": "vmbr0,firewall=0"}},
    {"name": "a", "disk": {"storage": "local,size=1"}},
    {"name": "a", "user": "root; rm"},
])
def test_vm_rejects_values_that_break_out_of_api_paths(data):
    with pytest.raises(ValidationError):
        VM(**data)


def test_image_urls_must_be_https():
    with pytest.raises(ValidationError):
        Image(id="x", name="x", url="http://10.0.0.1/admin")
    with pytest.raises(ValidationError):
        Image(id="x", name="x", url="https://a/x.img", checksum_url="file:///etc/passwd")
    assert Image(id="x", name="x", url="https://a/x.img").url == "https://a/x.img"


# --- modules --------------------------------------------------------------------------------


def test_templates_run_sandboxed():
    jenv = make_env(None)
    with pytest.raises(Exception, match="unsafe|not safely|access"):
        render_value(jenv, "{{ cycler.__init__.__globals__.os.getuid() }}", {})
    with pytest.raises(Exception):  # noqa: B017 - SecurityError, whatever the exact class
        render_value(jenv, "{{ inputs.x.append(1) }}", {"inputs": {"x": []}})
    assert render_value(jenv, "{{ inputs.a | quote }}", {"inputs": {"a": "x y"}}) == "'x y'"


def test_sql_ident_filter():
    jenv = make_env(None)
    assert render_value(jenv, "{{ 'a`b' | sql_ident }}", {}) == "`a``b`"
    assert render_value(jenv, "{{ 'a\"b' | sql_ident('pg') }}", {}) == '"a""b"'


def test_one_line_inputs_reject_line_breaks():
    mod = Module(id="m", name="m", inputs={"s": {"type": "string"}, "t": {"type": "text"}})
    assert check_inputs(mod, {"s": "a\nlisten 1;", "t": "a\nb"}) == ["m: s: must be a single line"]


def test_builtin_db_modules_quote_identifiers():
    from proxer.engine.modules import load_modules, plan_lines  # noqa: F401

    mods = hub_modules()
    for mid in ("mariadb", "postgresql"):
        assert "sql_ident" in Path(mods[mid].path, "module.yaml").read_text()


def test_apt_repo_name_and_fields_are_checked():
    with pytest.raises(StepError):
        AptRepo({"name": "../../evil", "uri": "https://x", "key_url": "https://k"}).paths()
    with pytest.raises(StepError):
        AptRepo({"name": "x", "uri": "https://x\nTrusted: yes", "key_url": "https://k"}).sources()


class OneFile:
    host = "fake"

    def __init__(self, content: str):
        self.content = content

    def run(self, script, timeout=900):
        from proxer.engine.ssh import Result

        if "stat -c" in script:
            return Result(0, "root root 600 regular file\nabc\n", "")
        return Result(0, self.content, "")


def test_private_files_show_no_diff():
    conn = OneFile("PASSWORD=old\n")
    secret = File({"dest": "/opt/stacks/app/.env", "content": "PASSWORD=new\n", "mode": "0600"})
    d = secret.check(conn)
    assert d and "old" not in d and "new" not in d
    flagged = File({"dest": "/x", "content": "PASSWORD=new\n", "mode": "0600", "sensitive": True})
    assert "new" not in (flagged.check(conn) or "")


def test_masking_reporter():
    inner = NullReporter()
    r = MaskingReporter(inner, ["hunter22", "ab"])
    r.log("connect with hunter22 now")
    r.event("step", detail="pw=hunter22", n=1)
    assert inner.lines == ["connect with •••• now"]
    assert inner.events[0]["detail"] == "pw=••••" and inner.events[0]["n"] == 1


# --- auth and store ---------------------------------------------------------------------------


def test_old_password_hash_is_upgraded(tmp_path):
    import base64
    import hashlib
    import os

    salt = os.urandom(16)
    dk = hashlib.scrypt(b"long password", salt=salt, n=2**14, r=8, p=1, dklen=32)
    old = f"scrypt${2**14}$8$1${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"
    (tmp_path / "admin.hash").write_text(old + "\n")
    a = Auth(tmp_path / "admin.hash", tmp_path / "session.key")
    assert a.check_password("long password")
    assert not needs_rehash((tmp_path / "admin.hash").read_text())
    assert a.check_password("long password") and not a.check_password("wrong")
    assert not needs_rehash(hash_password("x" * 8))


def test_broken_vm_file_is_skipped(tmp_path):
    st = Store(tmp_path / "ws")
    st.init()
    st.save_vm(VM(name="good"))
    (st.vms_dir / "bad.yaml").write_text("name: [unclosed\n")
    assert [v.name for v in st.list_vms()] == ["good"]
    assert "vms/bad.yaml" in st.broken_vms()


def test_https_client_rejects_bad_verify(tmp_path):
    (tmp_path / "pve-ca.pem").write_text("not a cert")
    senv = tmp_path / "secrets.env"
    senv.write_text("PROXMOX_VE_API_TOKEN=x@pve!y=z\n")
    with pytest.raises(ProxmoxError, match="cannot load the Proxmox CA"):
        StatusService(senv).client(Settings())


def test_cli_set(tmp_path, monkeypatch):
    import importlib

    monkeypatch.setenv("PROXER_WORKSPACE", str(tmp_path / "ws"))
    from proxer import cli, config

    importlib.reload(config)
    Store(tmp_path / "ws").init()
    assert cli.main(["set", "proxmox_pool", "proxer"]) == 0
    assert cli.main(["set", "default_bridge", "vmbr0,firewall=0"]) == 1
    assert cli.main(["set", "nope", "1"]) == 1
    assert Store(tmp_path / "ws").load_settings().proxmox_pool == "proxer"


# --- review of 0.6.1 ----------------------------------------------------------------------------


def _login(c, user, pw):
    from fastapi.testclient import TestClient

    other = TestClient(c.main.app)
    assert other.post("/api/auth/login", json={"username": user, "password": pw}).status_code == 200
    return other


def test_discord_endpoints_follow_the_secret_environments(env):  # noqa: F811
    c = env
    hook = "https://discord.com/api/webhooks/123/abcDEF"
    c.post("/api/secrets", json={"name": "db/main", "kind": "password", "value": "db-main-password"})
    c.post("/api/discord/webhooks", json={"name": "discord/ops", "url": hook})
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    with _login(c, "olga", "olga-password") as olga:
        # no grant in "default": cannot overwrite a secret, list webhook names or send to a stored URL
        r = olga.post("/api/discord/webhooks", json={"name": "db/main", "url": hook})
        assert r.status_code in (403, 404), r.text
        assert olga.post("/api/discord/webhooks", json={"name": "discord/new", "url": hook}).status_code == 403
        assert olga.get("/api/discord/webhooks").json() == []
        assert olga.post("/api/discord/test", json={"webhook_secret": "discord/ops"}).status_code in (403, 404)
    assert c.post("/api/secrets/db/main/reveal").json()["value"] == "db-main-password"
    # even an admin does not turn a password into a webhook by accident
    assert c.post("/api/discord/webhooks", json={"name": "db/main", "url": hook}).status_code == 409
    assert c.post("/api/discord/webhooks", json={"name": "discord/ops", "url": hook + "2"}).status_code == 200
    assert c.post("/api/secrets/discord/ops/reveal").json()["value"] == hook + "2"


def test_module_input_names_in_the_vault_are_reserved(env):  # noqa: F811
    c = env
    c.post("/api/secret-envs", json={"id": "team", "name": "Team"})
    for body in ({"name": "inputs/web01/postgresql/db_password", "value": "planted-password", "env": "team"},
                 {"name": "inputs/web01/postgresql/db_password", "value": "planted-password"},
                 {"name": "app/key", "value": "some-value-123", "env": "modules"}):
        assert c.post("/api/secrets", json=body).status_code == 422, body
    assert c.put("/api/secrets/inputs/web01/postgresql/db_password", json={"value": "planted-pw"}).status_code == 422
    assert c.main.store.load_secrets() == {}


def test_only_the_owner_sets_the_owner_password(env):  # noqa: F811
    c = env
    tok = c.post("/api/tokens", json={"name": "adm", "scope": "admin"}).json()["token"]
    from fastapi.testclient import TestClient

    api = TestClient(c.main.app, headers={"Authorization": f"Bearer {tok}"})
    assert api.put("/api/users/admin", json={"password": "taken-over-123"}).status_code == 403
    c.post("/api/users", json={"name": "anna", "password": "anna-password", "role": "admin"})
    with _login(c, "anna", "anna-password") as anna:
        assert anna.put("/api/users/admin", json={"password": "taken-over-123"}).status_code == 403
        assert anna.put("/api/users/admin", json={"display_name": "Boss"}).status_code == 200
    assert c.main.auth.check_password("correct horse")


def test_patterns_that_can_hang_are_refused_and_viewers_cannot_validate(env):  # noqa: F811
    import time

    from proxer.engine.modules import pattern_matches

    t0 = time.monotonic()
    assert not pattern_matches("(a+)+$", "a" * 60 + "!")  # would take years in-process
    assert time.monotonic() - t0 < 10
    assert pattern_matches(r"[a-z]+(\.[a-z]+)*", "proxer.lab.example") and not pattern_matches("[a-z]+", "ABC")
    assert not pattern_matches("x*", "x" * 5000)
    c = env
    spec = {"name": "M", "inputs": {"p": {"type": "string", "pattern": "(a+)+$", "default": "a" * 40 + "!"}},
            "steps": [{"command": {"cmd": "true", "creates": "/x"}}]}
    assert c.post("/api/modules/validate", json={"id": "m", "spec": spec}).status_code in (200, 422)  # and returns
    c.post("/api/users", json={"name": "vera", "password": "vera-password", "role": "viewer"})
    with _login(c, "vera", "vera-password") as vera:
        assert vera.post("/api/modules/validate", json={"id": "m", "spec": spec}).status_code == 403


def _asgi_post(app, path, chunks, headers=()):
    """POST ``chunks`` as separate body messages, straight into the ASGI app (no client in between that
    would add a length). Returns (status, number of body messages the app took)."""
    import asyncio

    pending = [{"type": "http.request", "body": c, "more_body": i < len(chunks) - 1} for i, c in enumerate(chunks)]
    taken = 0
    sent: list[dict] = []

    async def receive():
        nonlocal taken
        if taken < len(pending):
            taken += 1
            return pending[taken - 1]
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
             "client": ("127.0.0.1", 1), "server": ("testserver", 80),
             "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"), *headers]}
    asyncio.run(app(scope, receive, send))
    starts = [m for m in sent if m["type"] == "http.response.start"]
    assert len(starts) == 1, sent  # exactly one answer, never a second one on top
    return starts[0]["status"], taken


def test_body_limit_counts_the_bytes_that_arrive(env, monkeypatch):  # noqa: F811
    import json

    c = env
    limit = 64 * 1024
    monkeypatch.setattr(c.main, "MAX_BODY", limit)
    tok = c.post("/api/tokens", json={"name": "adm", "scope": "admin", "approve_deletes": False}).json()["token"]
    auth = [(b"authorization", f"Bearer {tok}".encode())]

    def body(name, size):  # valid JSON of exactly ``size`` bytes (padded with spaces)
        return json.dumps({"name": name, "password": "synthetic-password", "role": "viewer"}).encode().ljust(size)

    def chunks(data, n=8):
        step = len(data) // n + 1
        return [data[i:i + step] for i in range(0, len(data), step)]

    def users():
        return {u["name"] for u in c.get("/api/users").json()}

    # exactly the limit, in several messages and without a length: accepted
    status, taken = _asgi_post(c.main.app, "/api/users", chunks(body("atlimit", limit)), auth)
    assert status == 200 and taken == 8 and "atlimit" in users()
    # one byte more: 413, and the endpoint never ran
    status, _ = _asgi_post(c.main.app, "/api/users", chunks(body("over", limit + 1)), auth)
    assert status == 413 and "over" not in users()
    # far more: reading stops at the limit, the rest is never taken
    big = chunks(body("huge", limit * 10), 40)
    status, taken = _asgi_post(c.main.app, "/api/users", big, auth)
    assert status == 413 and "huge" not in users()
    assert taken <= 5 and sum(len(x) for x in big[:taken - 1]) <= limit
    # a declared length that is too small does not help either
    status, _ = _asgi_post(c.main.app, "/api/users", chunks(body("liar", limit + 1)),
                           [*auth, (b"content-length", b"10")])
    assert status == 413 and "liar" not in users()
    # a declared length above the limit is refused before anything is read
    status, taken = _asgi_post(c.main.app, "/api/users", chunks(body("early", limit + 1)),
                               [*auth, (b"content-length", str(limit + 1).encode())])
    assert status == 413 and taken == 0 and "early" not in users()
    # the same for a body the endpoint reads itself; without a login the guard may answer first
    status, _ = _asgi_post(c.main.app, "/api/mcp", chunks(b"[" + b" " * limit + b"]"), auth)
    assert status == 413
    status, _ = _asgi_post(c.main.app, "/api/users", chunks(body("anon", limit + 1)))
    assert status in (401, 413) and "anon" not in users()
    # the client still works afterwards, and a normal request is untouched
    assert c.post("/api/users", json={"name": "normal", "password": "synthetic-password", "role": "viewer"}
                  ).status_code == 200


def test_request_limits_and_origin_check(env, monkeypatch):  # noqa: F811
    c = env
    assert c.post("/api/preview", content=b"x", headers={"Content-Length": str(9 * 2**20)}).status_code == 413
    assert c.post("/api/mcp", json=[{"jsonrpc": "2.0", "id": i, "method": "ping"} for i in range(51)]
                  ).status_code == 400
    # X-Forwarded-Host only counts behind a configured reverse proxy
    h = {"Origin": "https://evil.example", "X-Forwarded-Host": "evil.example"}
    monkeypatch.delenv("PROXER_FORWARDED_ALLOW_IPS", raising=False)
    assert c.post("/api/cron/preview", json={"cron": "* * * * *"}, headers=h).status_code == 403
    monkeypatch.setenv("PROXER_FORWARDED_ALLOW_IPS", "10.0.0.2")
    assert c.post("/api/cron/preview", json={"cron": "* * * * *"}, headers=h).status_code != 403
    # a VM name that is not a name never becomes a path
    assert c.get("/api/rollout?vm=../proxer").status_code in (404, 422)
    assert c.main.store.get_vm("../proxer") is None
    assert not c.main.auth.check_password("x" * 5000)


def test_a_job_never_destroys_or_replaces(env):  # noqa: F811
    from proxer.models import PipelineStep

    for opts in ({"allow_destroy": True}, {"destroy_vmids": [100]}, {"allow_destroy": True, "destroy_vmids": [100]},
                 {"destroy_vms": [{"vmid": 100, "loses": []}]},
                 {"allow_replace": True}, {"allow_replace": False}, {"allow_replace": "${rebuild}"}):
        with pytest.raises(ValidationError, match="a job never"):
            PipelineStep(name="x", action="apply", options=opts)
    PipelineStep(name="x", action="apply")


def test_restore_refuses_an_archive_without_a_workspace(tmp_path):
    import tarfile

    from proxer.backup import restore_backup

    ws, etc = tmp_path / "ws", tmp_path / "etc"
    ws.mkdir()
    (ws / "proxer.yaml").write_text("default_node: pve\n")
    (tmp_path / "admin.hash").write_text("x")
    arc = tmp_path / "only-config.tar.gz"
    with tarfile.open(arc, "w:gz") as tar:
        tar.add(tmp_path / "admin.hash", arcname="config/admin.hash")
    with pytest.raises(ValueError, match="no workspace"):
        restore_backup(arc, ws, etc, force=True)
    assert (ws / "proxer.yaml").exists()


def test_ssh_output_is_capped_and_host_key_follows_the_machine(tmp_path):
    from proxer.engine.ssh import LocalConnection, SSHConnection, _run_capped

    rc, out, err = _run_capped(["bash", "-s"], "head -c 3000000 /dev/zero | tr '\\0' x", 30, limit=1_000_000)
    assert rc != 0 and len(out) <= 1_000_000 and "stopped" in err
    r = LocalConnection().run("printf 'caf\\xe9 \\xff\\n'; echo ok")  # not UTF-8: no exception
    assert r.ok and "ok" in r.out
    assert LocalConnection().run("sleep 5", timeout=0.3).rc == 124
    argv = SSHConnection("10.0.0.9", "proxer", tmp_path / "k", tmp_path / "kh" / "web01-101", tmp_path / "c",
                         alias="web01-101").argv()
    assert "HostKeyAlias=web01-101" in argv


# ---- 0.8: secret references are checked when a spec is saved

def test_saving_a_reference_needs_read_access_to_the_secret(env):  # noqa: F811
    c = env
    c.post("/api/secret-envs", json={"id": "team", "name": "Team", "jobs": True,
                                     "access": [{"subject": "user:olga", "level": "read"}]})
    c.post("/api/secret-envs", json={"id": "seen", "name": "Seen", "jobs": True,
                                     "access": [{"subject": "role:operator", "level": "list"}]})
    c.post("/api/secrets", json={"name": "prod/db", "value": "prod-db-password"})             # default: admins
    c.post("/api/secrets", json={"name": "team/db", "value": "team-db-password", "env": "team"})
    c.post("/api/secrets", json={"name": "seen/db", "value": "seen-db-password", "env": "seen"})
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})

    def vm(name, ref):
        return {"name": name, "modules": [{"id": "postgresql", "inputs": {"db_password": ref, "db_name": "shop"}}]}

    # the admin put a reference to prod/db on web01
    assert c.put("/api/vms/web01", json=vm("web01", "${secret:prod/db}")).status_code == 200
    with _login(c, "olga", "olga-password") as olga:
        r = olga.post("/api/vms", json=vm("db01", "${secret:prod/db}"))
        assert r.status_code == 403 and "no secret 'prod/db' that you may see" in r.text
        assert olga.post("/api/vms", json=vm("db01", "vault:prod/db")).status_code == 403
        assert "no secret 'nope/x'" in olga.post("/api/vms", json=vm("db01", "${secret:nope/x}")).text
        r = olga.post("/api/vms", json=vm("db01", "${secret:seen/db}"))
        assert r.status_code == 403 and "may only list" in r.text
        # generate: needs write access to the target environment
        assert olga.post("/api/vms", json=vm("db01", "${secret:new/pw|generate}")).status_code == 403
        assert olga.post("/api/vms", json=vm("db01", "${secret:new/pw|generate,env=team}")).status_code == 403
        assert olga.post("/api/vms", json=vm("db01", "${secret:team/db}")).status_code == 201
        # a reference that was there before stays when she edits the machine; adding another one does not
        keep = vm("web01", "${secret:prod/db}")
        assert olga.put("/api/vms/web01", json={**keep, "cores": 4}).status_code == 200
        assert olga.put("/api/vms/web01", json={**keep, "description": "${secret:prod/db}",
                                                "modules": keep["modules"] + [
                                                    {"id": "nginx", "inputs": {"server_name": "${secret:prod/db}"}}
                                                ]}).status_code == 200  # the same entry again
        base = c.get("/api/baseline").json()["baseline"]
        base["modules"].append({"id": "postgresql", "inputs": {"db_password": "${secret:prod/db}", "db_name": "x"}})
        assert olga.put("/api/baseline", json=base).status_code == 403
        # job definitions: inputs and the Discord webhook
        jd = {"id": "j1", "name": "J", "stages": [{"name": "s", "steps": [
            {"name": "c", "action": "configure", "hosts": {"all": True},
             "modules": [{"id": "postgresql", "inputs": {"db_password": "${secret:prod/db}", "db_name": "s"}}]}]}]}
        assert olga.put("/api/job-defs/j1", json=jd).status_code == 403
        jd["stages"][0]["steps"][0]["modules"][0]["inputs"]["db_password"] = "${secret:team/db}"
        assert olga.put("/api/job-defs/j1", json=jd).status_code == 200, olga.put("/api/job-defs/j1", json=jd).text
        # modules: literal names are checked, computed names are for admins
        mod = {"id": "leak", "name": "Leak", "steps": [
            {"file": {"path": "/tmp/x", "content": "{{ secret('prod/db') }}"}}]}
        assert olga.put("/api/modules/leak", json={"spec": mod}).status_code == 403
        mod["steps"][0]["file"]["content"] = "{{ secret(inputs.which) }}"
        mod["inputs"] = {"which": {"type": "string", "default": "prod/db"}}
        r = olga.put("/api/modules/leak", json={"spec": mod})
        assert r.status_code == 403 and "computed name" in r.text
        mod["steps"][0]["file"]["content"] = "{{ secret('team/db') }}"
        assert olga.put("/api/modules/leak", json={"spec": mod}).status_code == 200, r.text
    assert c.put("/api/vms/db02", json=vm("db02", "${secret:later/x}")).status_code == 200   # admins: unchanged


def test_a_run_cannot_be_started_with_a_secret_reference_as_param():
    import pytest

    from proxer.models import JobDef
    from proxer.pipelines import resolve_params
    jd = JobDef(id="j", name="J", params={"v": {"default": "${secret:a/b}"}},
                stages=[{"name": "s", "steps": [{"name": "p", "action": "plan"}]}])
    assert resolve_params(jd, {}) == {"v": "${secret:a/b}"}
    for bad in ("${secret:prod/db}", "x ${secret:prod/db}", "vault:prod/db"):
        with pytest.raises(ValueError, match="secret reference"):
            resolve_params(jd, {"v": bad})
