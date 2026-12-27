"""The configuration of the service itself: proxer.env, the web UI's certificate, the restart."""
from __future__ import annotations

import os
import re
import ssl
import subprocess
import sys
import textwrap
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path

import pytest
from test_auth import PW, client, mod  # noqa: F401 - pytest fixtures

from proxer import ownconfig, restart, webcert
from proxer.jobs import Job, JobBusy
from proxer.ownconfig import ENTRIES, INSTALLER, ConfigError, OwnConfig, parse

INSTALL = Path(__file__).resolve().parents[2] / "install" / "proxer-install.sh"
FILE = """# Managed by the Proxer installer
PROXER_WORKSPACE=/var/lib/proxer/workspace
PROXER_PORT=8443
  # my own notes; keep them
PROXER_LOG_FORMAT=json
MY_TOKEN='a b$c'

PROXER_LOG_FORMAT=text
"""
P, F, N, E = "PROXER_FORWARDED_ALLOW_IPS", "PROXER_LOG_FORMAT", "PROXER_GIT_NAME", "PROXER_GIT_EMAIL"


@pytest.fixture
def own(tmp_path):
    f = tmp_path / "proxer.env"
    f.write_text(FILE)
    f.chmod(0o640)
    return OwnConfig(f, environ={"PROXER_LOG_FORMAT": "text", "PROXER_PORT": "8443"})


# --- the file -----------------------------------------------------------------------------------------
def test_only_the_named_lines_change(own):
    assert own.save({P: "192.168.1.5, 10.0.0.0/24,192.168.1.5", N: "Proxer Lab", F: "json"}) == [P, N, F]
    assert own.path.read_text() == FILE.replace("PROXER_LOG_FORMAT=json\n", "").replace(
        "PROXER_LOG_FORMAT=text", "PROXER_LOG_FORMAT=json") + f'{P}=192.168.1.5,10.0.0.0/24\n{N}="Proxer Lab"\n'
    assert own.path.stat().st_mode & 0o777 == 0o640
    assert own.save({F: "json"}) == [] and [p.name for p in own.path.parent.iterdir()] == ["proxer.env"]
    own.save({P: None, F: "", N: None})
    assert "PROXER_LOG_FORMAT" not in own.path.read_text() and "MY_TOKEN='a b$c'" in own.path.read_text()


BAD = ["$(id)", "`id`", "a;id",
       "a\nPROXER_AUTH=off", "a\rb", "a\0b", 'a"b', "a\\", "a|b", "a&b", "a>b", "a#b", "${HOME}",
       "a b", "a‮b", "!x", "-n x"]


@pytest.mark.parametrize("name", ENTRIES)
@pytest.mark.parametrize("value", BAD)
def test_nothing_that_means_something_to_a_shell_gets_in(own, name, value):
    with pytest.raises(ConfigError, match=name):
        own.save({name: value})
    assert own.path.read_text() == FILE


@pytest.mark.parametrize(("name", "value"), [
    (P, "*"), (P, "0.0.0.0/0"), (P, "::/0"), (P, "proxy.lab"), (P, "10.0.0.1/24"),
    (P, "fe80::1%eth0"), (P, ","),
    (F, "JSON"), (F, "xml"),
    (N, "x" * 61), (E, "nobody"), (E, "a@b..c"), (E, "a b@c"), (E, "a@-b"),
    ("PROXER_AUTH", "off"), ("PROXER_PORT", "1"), ("PATH", "/tmp"), ("LD_PRELOAD", "/x"),
    ("PROXER_LOG_FILE", "/etc/x")])
def test_other_names_and_formats_are_refused(own, name, value):
    with pytest.raises(ConfigError):
        own.save({name: value})
    assert own.path.read_text() == FILE


@pytest.mark.parametrize("values", [{N: "O'Neil Müller-Lab 2.0", E: "lab+proxer@example.org", P: "::1,fd00::/8"}])
def test_a_shell_reads_what_was_meant(own, values):
    own.save(values)
    script = 'set -a; . "$1"; for n in "${@:2}"; do printf "%s\\n" "${!n}"; done'
    said = subprocess.run(["bash", "-eu", "-c", script, "bash", str(own.path), *values],
                          capture_output=True, text=True, check=True,
                          env={"PATH": os.environ["PATH"], "c": "", "LC_ALL": "C.UTF-8"}).stdout.splitlines()
    assert said == list(values.values())


@pytest.mark.parametrize("text", ["", "A=1", "A=1\n", "A=1\n \t\n\n", "\n\n"])
def test_a_new_line_goes_below_what_is_there(own, text):
    own.path.write_text(text)
    own.save({F: "json"})
    assert own.path.read_text() == text + ("\n" if text and text[-1] != "\n" else "") + "PROXER_LOG_FORMAT=json\n"


def test_the_file_never_gets_too_large_to_be_read_again(own):
    text = "#" * (ownconfig.MAX_SIZE - 1) + "\n"
    own.path.write_text(text)
    with pytest.raises(ConfigError, match="too large"):
        own.save({F: "json"})
    assert own.path.read_text() == text


def test_a_link_and_a_strange_file_are_left_alone(own, tmp_path):
    target = tmp_path / "elsewhere"
    own.path.rename(target)
    own.path.symlink_to(target)
    with pytest.raises(ConfigError, match="link"):
        own.save({F: "json"})
    assert target.read_text() == FILE and not own.report()["writable"]
    for text in ('A="one\ntwo"\n', "A=one\\\ntwo\n", "# note \\\nA=1\n"):
        own.path.unlink()
        own.path.write_text(text)
        with pytest.raises(ConfigError, match="by hand"):
            own.save({F: "json"})
        assert own.path.read_text() == text
    own.path.unlink()
    with pytest.raises(ConfigError, match="not set up by the installer"):
        own.save({F: "json"})


def test_what_is_in_effect_and_what_waits(own):
    by = {e["name"]: e for e in own.report()["entries"]}
    assert (by[F]["value"], by[F]["source"], by[F]["pending"]) == ("text", "file", False)
    assert (by[P]["value"], by[P]["source"]) == ("127.0.0.1", "default")
    assert own.report()["others"] == ["MY_TOKEN"] and "a b" not in str(own.report())
    own.save({F: "json", N: "Lab"})
    by = {e["name"]: e for e in own.report()["entries"]}
    assert (by[F]["value"], by[F]["saved"], by[F]["pending"]) == ("text", "json", True)
    assert (by[N]["value"], by[N]["pending"]) == ("Lab", False)  # counts at once
    assert own.pending() == [F]
    own.save({F: "text"})
    assert own.pending() == []
    own.path.write_text(own.path.read_text().replace("PORT=8443", "PORT=443"))  # by hand
    assert own.pending() == ["PROXER_PORT"]


def test_a_value_from_a_drop_in_of_systemd(own):
    own.environ[P] = "10.0.0.9"
    by = {e["name"]: e for e in own.report()["entries"]}
    assert [by[P][k] for k in ("value", "saved", "source", "pending")] == ["10.0.0.9", "10.0.0.9", "environment", False]


def test_values_survive_the_installer(own, tmp_path):
    """With the real `configure()` of the installer, which writes the file anew on every update."""
    text = INSTALL.read_text()
    managed = "".join(re.findall(r"managed\+?='([^']*)'", text))
    assert set(managed.split("|")) == INSTALLER and not INSTALLER & set(ENTRIES)
    own.save({N: "O'Neil Müller", E: "lab@example.org", P: "192.168.1.5", F: "json"})
    want = {n: parse(own.path.read_text())[n] for n in ENTRIES}
    body = re.search(r"^configure\(\) \{\n(.*?)^  # Proxmox API token\.", text, re.M | re.S)
    assert body
    script = "\n".join(["set -Eeuo pipefail", "make_cert() { :; }", 'as_proxer() { "$@"; }',
                        "serve_port() { echo 443; }", "PROXER_TLS=yes PROXER_PORT=80",
                        'CONF_DIR="$1" WORKSPACE=/w SSH_KEY=/k SRC_DIR=/s DATA_DIR=/d TLS_DIR=/t',
                        "configure() {", body[1], "}", "configure", "configure"])
    for locale in ("C", "C.UTF-8"):
        subprocess.run(["bash", "-c", script, "bash", str(tmp_path)], check=True,
                       env={"PATH": os.environ["PATH"], "LC_ALL": locale})
        now = parse(own.path.read_text())
        assert {n: now[n] for n in ENTRIES} == want and now["PROXER_PORT"] == "443" and now["MY_TOKEN"] == "a b$c"


# --- the certificate ------------------------------------------------------------------------------------
def pair(names=("proxer.lab", "127.0.0.1"), days=90, key=None, start=-1, usage=None, password=None):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = key or ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "proxer")])
    now = datetime.now(UTC)
    b = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()) \
        .serial_number(x509.random_serial_number()).not_valid_before(now + timedelta(days=start)) \
        .not_valid_after(now + timedelta(days=days))
    if names:
        b = b.add_extension(x509.SubjectAlternativeName(
            [x509.IPAddress(ip_address(n)) if n[0].isdigit() else x509.DNSName(n) for n in names]), False)
    if usage:
        b = b.add_extension(x509.ExtendedKeyUsage([usage]), False)
    lock = serialization.BestAvailableEncryption(password) if password else serialization.NoEncryption()
    return (b.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, lock).decode())


@pytest.fixture
def tls(tmp_path):
    d = tmp_path / "tls"
    d.mkdir()
    crt, key = pair()
    (d / "proxer.crt").write_text(crt)
    (d / "proxer.key").write_text(key)
    return d


def web(tls):
    return webcert.WebCert(str(tls / "proxer.crt"), str(tls / "proxer.key"), tls.parent)


def test_a_new_pair_takes_the_place_and_the_old_one_stays(tls):
    w, old = web(tls), (tls / "proxer.crt").read_text()
    crt, key = pair(["*.home.lab"])
    chain = pair(["ca.lab"])[0]
    w.replace("some text\n" + chain + crt + key, key)  # the chain first, and the key pasted along
    text = (tls / "proxer.crt").read_text()
    assert text.startswith(crt[:200]) and chain[:200] in text and "PRIVATE" not in text
    assert (tls / "proxer.key").stat().st_mode & 0o777 == 0o600 and (tls / "proxer.crt").stat().st_mode & 0o777 == 0o644
    assert w.pending and w.report()["info"]["names"] == ["*.home.lab"]
    assert (tls / "proxer.crt.previous").read_text() == old
    assert {p.name for p in tls.iterdir()} == {"proxer.crt", "proxer.crt.previous", "proxer.key", "proxer.key.previous"}


def test_other_intermediate_certificates_wait_for_a_restart_too(tls):
    crt, key = (tls / "proxer.crt").read_text(), (tls / "proxer.key").read_text()
    w = web(tls)
    w.replace(crt.replace("\n", "\r\n"), key)
    assert not w.pending  # the same one, only written differently
    w.replace(crt + pair(["ca.lab"])[0], key)
    assert w.pending
    w.replace(*pair())
    assert (tls / "proxer.crt.previous").read_text() == crt  # still the one in use


def test_pairs_that_would_not_work_are_refused(tls):
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    from cryptography.x509 import ExtendedKeyUsageOID

    good, key = pair()
    before = {p.name: p.read_bytes() for p in tls.iterdir()}
    for (c, k), why in [((good, pair()[1]), "does not belong"), (("x", key), "must be PEM"),
                        ((good, "x"), "cannot be read"),
                        (pair(days=0), "expired"), (pair(start=1), "only valid from"),
                        (pair(names=()), "names no address"),
                        (pair(key=ec.generate_private_key(ec.SECP521R1())), "browsers accept"),
                        ((good, key.replace("M", "?")), "cannot be read"),
                        (pair(key=rsa.generate_private_key(65537, 1024)), "2048"), (pair(password=b"x"), "password"),
                        (pair(usage=ExtendedKeyUsageOID.CLIENT_AUTH), "web server"), ((good * 400, key), "too long")]:
        with pytest.raises(webcert.CertError, match=why) as e:
            web(tls).replace(c, k)
        assert "PRIVATE" not in str(e.value).replace("BEGIN PRIVATE KEY", "")
    assert {p.name: p.read_bytes() for p in tls.iterdir()} == before


def test_files_of_somebody_else_are_not_replaced(tls, tmp_path):
    real = tmp_path / "real.key"
    (tls / "proxer.key").rename(real)
    (tls / "proxer.key").symlink_to(real)
    with pytest.raises(webcert.CertError, match="link"):
        web(tls).replace(*pair())
    other = webcert.WebCert(str(tls / "proxer.crt"), str(real), tmp_path / "etc")
    assert "outside" in other.problem()
    assert webcert.WebCert(None, None, tmp_path).report() is None


def test_what_to_think_about():
    def said(host, **k):
        return webcert.checked(*pair(**k), host)[3]
    assert not any("not valid for" in w for w in said("127.0.0.1") + said("Proxer.lab"))
    assert "not valid for a.b.lab" in said("a.b.lab", names=["*.lab"])[0]
    assert not any("not valid for" in w for w in said("b.lab", names=["*.lab"]))
    assert any("30 days" in w for w in said("", days=10)) and any("self-signed" in w for w in said(""))


@pytest.mark.parametrize("broken", ["proxer.key", "proxer.crt"])
def test_a_replacement_that_was_cut_off_does_not_stop_the_start(tls, broken):
    old = {n: (tls / n).read_text() for n in ("proxer.crt", "proxer.key")}
    web(tls).replace(*pair())
    (tls / broken).write_text(old[broken])  # as if only one of the two had been written
    files = str(tls / "proxer.crt"), str(tls / "proxer.key")
    webcert.settle(*files)
    assert {n: (tls / n).read_text() for n in old} == old and (tls / "proxer.key.refused").exists()
    assert webcert._loads(*map(Path, files)) is None
    webcert.settle(*files)  # nothing to do


@pytest.mark.parametrize("gone", [["proxer.key"], ["proxer.crt"], ["proxer.crt", "proxer.key"]])
def test_a_file_that_is_gone_comes_back_and_https_with_it(tls, monkeypatch, gone):
    from proxer import cli

    old = {n: (tls / n).read_text() for n in ("proxer.crt", "proxer.key")}
    web(tls).replace(*pair())
    for n in gone:
        (tls / n).unlink()
    monkeypatch.setenv("PROXER_TLS_CERT", str(tls / "proxer.crt"))
    monkeypatch.setenv("PROXER_TLS_KEY", str(tls / "proxer.key"))
    monkeypatch.delenv("PROXER_HTTP_REDIRECT_PORT", raising=False)
    monkeypatch.setattr("proxer.logs.setup", lambda: None)
    seen = []
    monkeypatch.setattr(restart, "serve", lambda config: seen.append(config.ssl_certfile) or 0)
    assert cli.main(["serve"]) == 0 and seen == [str(tls / "proxer.crt")]
    assert {n: (tls / n).read_text() for n in old} == old


def test_a_bad_pair_without_an_earlier_one_stays_as_it_is(tls, caplog):
    (tls / "proxer.key").write_text("nonsense")
    webcert.settle(str(tls / "proxer.crt"), str(tls / "proxer.key"))
    assert (tls / "proxer.key").read_text() == "nonsense" and len(list(tls.iterdir())) == 2


def handshake(server: ssl.SSLContext, cl: ssl.SSLContext) -> None:
    a, b = ssl.MemoryBIO(), ssl.MemoryBIO()
    s, c = server.wrap_bio(a, b, server_side=True), cl.wrap_bio(b, a, server_hostname="127.0.0.1")
    for _ in range(4):
        for side in (c, s):
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                pass
    c.do_handshake()


def test_the_cli_trusts_this_certificate_and_no_other(tls):
    def server(cert, key):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        return ctx
    crt, key = tls / "proxer.crt", tls / "proxer.key"
    running = server(crt, key)
    w = web(tls)
    w.replace(*pair())
    w.replace(*pair(["only-this-name.lab"]))  # twice before the restart: the one in use is still the one that is kept
    handshake(running, webcert.local_trust(str(crt)))  # not restarted yet
    handshake(server(crt, key), webcert.local_trust(str(crt)))
    c, k = pair()
    (tls / "o.crt").write_text(c)
    (tls / "o.key").write_text(k)
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(server(tls / "o.crt", tls / "o.key"), webcert.local_trust(str(crt)))


# --- the restart ----------------------------------------------------------------------------------------
def systemctl(monkeypatch, text=None):
    def run(cmd, **_):
        if text is None:
            raise FileNotFoundError(cmd[0])
        return subprocess.CompletedProcess(cmd, 0, stdout=text)
    monkeypatch.setattr(restart.subprocess, "run", run)


def test_who_would_start_it_again(monkeypatch):
    assert "proxer serve" in restart.supervised()
    monkeypatch.setattr(restart, "_server", object())
    me = f"MainPID={os.getpid()}\nRestart="
    for text, want in ((None, "does not run as a systemd service"),
                       ("MainPID=0\nRestart=no\n", "is not proxer.service"), (me + "no\n", "Restart=no"),
                       (me + "on-abort\n", "Restart=on-abort"), (me + "on-failure\n", None), (me + "always\n", None)):
        systemctl(monkeypatch, text)
        why = restart.supervised()
        assert why is None if want is None else want in why


def test_the_server_ends_with_an_exit_code_systemd_acts_on(tmp_path):
    """The real server in a process of its own, with a request that never ends."""
    script = tmp_path / "serve.py"
    script.write_text(textwrap.dedent("""
        import asyncio, sys, threading, time, urllib.request, uvicorn
        from proxer import restart
        restart.OPEN_REQUESTS = 1
        async def app(scope, receive, send):
            if scope["type"] == "lifespan":
                while True:
                    m = await receive()
                    await send({"type": m["type"] + ".complete"})
                    if m["type"] == "lifespan.shutdown":
                        print("clean", flush=True)
                        return
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"x", "more_body": True})
            await asyncio.sleep(3600)
        def ask():
            while not (restart._server and restart._server.started):
                time.sleep(0.05)
            port = restart._server.servers[0].sockets[0].getsockname()[1]
            urllib.request.urlopen(f"http://127.0.0.1:{port}/").read(1)
            if sys.argv[1] == "restart":
                restart._stop()
            else:
                restart._server.config.timeout_graceful_shutdown = 1
                restart._server.should_exit = True
        threading.Thread(target=ask, daemon=True).start()
        sys.exit(restart.serve(uvicorn.Config(app, port=0, log_config=None)))
    """))
    for how, code in (("restart", restart.EXIT_CODE), ("stop", 0)):
        done = subprocess.run([sys.executable, str(script), how], capture_output=True, text=True, timeout=30)
        assert (done.returncode, done.stdout) == (code, "clean\n"), done.stderr


# --- the API ----------------------------------------------------------------------------------------------
@pytest.fixture
def admin(client, mod, tmp_path, monkeypatch):  # noqa: F811
    f = tmp_path / "etc" / "proxer.env"
    f.write_text(FILE)
    monkeypatch.setattr(mod.own_config, "environ", {"PROXER_PORT": "8443"})
    mod.own_config._started = parse(FILE)
    assert client.post("/api/auth/login", json={"password": PW}).status_code == 200
    return client


def test_an_admin_reads_and_changes_it(admin, mod, tmp_path):  # noqa: F811
    r = admin.get("/api/own-config").json()
    assert {e["name"] for e in r["entries"]} == set(ENTRIES) and r["certificate"] is None and r["pending"] == []
    facts = {f["label"]: f["value"] for f in r["facts"]}
    assert facts["Login"] == "on" and facts["HTTPS"] == "off" and facts["Key of the secret store"] == "set"
    assert "a b$c" not in str(r)
    r = admin.put("/api/own-config", json={"values": {F: "json", P: "10.9.8.7"}})
    assert r.status_code == 200 and r.json()["pending"] == [P, F]
    line = admin.get("/api/audit").json()["entries"][0]
    assert F in str(line) and "10.9.8.7" not in str(line) and "json" not in str(line)
    for values in ({"PROXER_AUTH": "off"}, {F: "xml"}, {N: "$(id)"}):
        assert admin.put("/api/own-config", json={"values": values}).status_code == 422
    assert admin.put("/api/own-config", json={"values": {F: 1}}).status_code == 422


def test_whoever_uses_the_proxy_does_not_cut_it_off(admin, mod, monkeypatch):  # noqa: F811
    monkeypatch.setenv(P, "10.0.0.9")
    through = {"Origin": "https://proxer.example.org", "X-Forwarded-Host": "proxer.example.org"}
    r = admin.put("/api/own-config", json={"values": {P: None}}, headers=through)
    assert r.status_code == 409 and "reverse proxy" in r.json()["detail"]
    assert admin.put("/api/own-config", json={"values": {P: "10.0.0.8"}}, headers=through).status_code == 200


ROUTES = [("GET", "/api/own-config", None), ("PUT", "/api/own-config", {"values": {F: "json"}}),
          ("POST", "/api/own-config/certificate/check", {"certificate": "x", "key": "y"}),
          ("POST", "/api/own-config/certificate", {"certificate": "x", "key": "y"}),
          ("POST", "/api/own-config/restart", None)]


def test_nobody_else_gets_at_it(admin, mod, tmp_path):  # noqa: F811
    from fastapi.testclient import TestClient

    for name, role in (("oskar", "operator"), ("vera", "viewer")):
        mod.auth.create_user(name, PW, role)
        with TestClient(mod.app) as c:
            for method, url, body in ROUTES:
                assert c.request(method, url, json=body).status_code == 401
            c.post("/api/auth/login", json={"username": name, "password": PW})
            for method, url, body in ROUTES:
                assert c.request(method, url, json=body).status_code == 403, (role, url)
            for scope in ("admin", "write", "read", "secrets"):
                h = {"Authorization": f"Bearer {mod.tokens.create(f'{name}-{scope}', scope)}"}
                for method, url, body in ROUTES:
                    assert c.request(method, url, json=body, headers=h).status_code == 403, (scope, url)
    assert (tmp_path / "etc" / "proxer.env").read_text() == FILE


def test_the_certificate_over_the_api(admin, mod, tls, monkeypatch):  # noqa: F811
    crt, key = pair(["other.lab"])
    body = {"certificate": crt, "key": key}
    assert "without HTTPS" in admin.post("/api/own-config/certificate/check", json=body).json()["detail"]
    # the routes hold the object: give it files
    w = next(c.cell_contents for r in mod.app.routes if getattr(r, "name", "") == "put_certificate"
             for c in r.endpoint.__closure__ if isinstance(c.cell_contents, webcert.WebCert))
    w.__init__(str(tls / "proxer.crt"), str(tls / "proxer.key"), tls.parent)
    r = admin.post("/api/own-config/certificate/check", json=body).json()
    assert r["info"]["names"] == ["other.lab"] and "testserver" in r["warnings"][0] and not w.pending
    r = admin.post("/api/own-config/certificate", json=body)
    assert r.json()["pending"] == ["certificate"] and "PRIVATE" not in r.text
    assert "PRIVATE" not in admin.get("/api/audit").text
    r = admin.post("/api/own-config/certificate", json={"certificate": crt, "key": pair()[1]})
    assert r.status_code == 422 and "PRIVATE" not in r.text


def test_restart_waits_for_runs_and_updates(admin, mod, monkeypatch):  # noqa: F811
    stops = []
    monkeypatch.setattr(restart, "_stop", lambda: stops.append(1))
    r = admin.post("/api/own-config/restart")
    assert r.status_code == 409 and "proxer serve" in r.json()["detail"]
    monkeypatch.setattr(restart, "supervised", lambda: None)
    mod.runner.jobs["r1"] = Job(id="r1", action="plan", status="running")
    assert admin.get("/api/own-config").json()["restart"]["runs"] == 1
    r = admin.post("/api/own-config/restart")
    assert r.status_code == 409 and r.json()["job"]["id"] == "r1"
    mod.runner.jobs["r1"].status = "succeeded"
    updating = ["Proxer is being updated"]
    mod.restarter.holds.append(lambda: updating[0] if updating else None)
    assert "being updated" in admin.post("/api/own-config/restart").json()["detail"] and not stops
    updating.clear()
    assert admin.post("/api/own-config/restart").json() == {"restarting": True} and stops == [1]
    with pytest.raises(JobBusy, match="about to restart"):  # nothing starts any more
        mod.runner.submit("plan")
    assert admin.post("/api/own-config/restart").status_code == 409 and stops == [1]
