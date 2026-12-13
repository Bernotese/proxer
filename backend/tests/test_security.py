"""Fixes from the security review: token binding, TLS, sandbox, input checks, secrets in logs."""
import shutil
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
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

    mods = load_modules()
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
    assert (st.state_dir / "secrets.yml").stat().st_mode & 0o777 == 0o600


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
