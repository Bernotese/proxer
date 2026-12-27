"""Certificates: definitions, the Certbot run (a fake Certbot; no ACME server is ever contacted), the
DNS-01 hooks with a fake TXT provider, renewal timing, the secret store entry, the deploy hook and
the ssl module."""
import datetime as dt
import grp
import json
import os
import pwd
import stat
import sys
import time
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from hub012 import hub_modules
from pydantic import ValidationError
from test_api import PW, env, run  # noqa: F401 - pytest fixture
from test_modules import LocalWithFacts
from test_vault import make_vault

from proxer import integrations
from proxer.engine import NullReporter, certs, dnscheck
from proxer.engine.modules import run_modules
from proxer.models import Certificate, JobDef

ME = pwd.getpwuid(os.getuid()).pw_name
MYGROUP = grp.getgrgid(os.getgid()).gr_name
DAY = 86400


# --- helpers ------------------------------------------------------------------------------------
def _pem_key(key) -> str:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


def _pem(cert) -> str:
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def make_cert(domains, days=90, age=0):
    """(certificate PEM, key PEM, chain PEM) from a throw-away CA; valid from ``age`` days ago for ``days``."""
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "(TEST) Fake Intermediate")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=400))
          .not_valid_after(now + dt.timedelta(days=400))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(ca_key, hashes.SHA256()))
    key = ec.generate_private_key(ec.SECP256R1())
    start = now - dt.timedelta(days=age)
    leaf = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, domains[0])])).issuer_name(ca_name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(start).not_valid_after(start + dt.timedelta(days=days))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(d) for d in domains]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    return _pem(leaf), _pem_key(key), _pem(ca)


class FakeTxt:
    """The TXT records of a fake DNS provider: {fqdn: {values}} plus everything that was ever set."""

    def __init__(self):
        self.records: dict[str, set[str]] = {}
        self.log: list[tuple[str, str, str]] = []
        self.opened = self.closed = 0

    def set_txt(self, fqdn, value):
        self.records.setdefault(fqdn, set()).add(value)
        self.log.append(("set", fqdn, value))

    def delete_txt(self, fqdn, value):
        self.records.get(fqdn, set()).discard(value)
        self.log.append(("delete", fqdn, value))

    def close(self):
        self.closed += 1


@pytest.fixture
def dns(monkeypatch):
    """A connection ``cf`` that can set TXT records and ``plain`` that cannot."""
    fake = FakeTxt()

    def capabilities_of(store, integration_id):
        if integration_id not in ("cf", "plain"):
            raise integrations.IntegrationError(f"no connection '{integration_id}'")
        return frozenset({"dns", "txt"} if integration_id == "cf" else {"dns"})

    def txt_provider(store, vault, integration_id, actor):
        if "txt" not in capabilities_of(store, integration_id):
            raise integrations.IntegrationError(f"'{integration_id}' cannot set TXT records")
        fake.opened += 1
        return fake

    monkeypatch.setattr(integrations, "capabilities_of", capabilities_of)
    monkeypatch.setattr(integrations, "txt_provider", txt_provider)
    return fake


class FakeCertbot:
    """Stands in for the Certbot process: reads the same command line, calls the hooks like Certbot does
    (auth for every name first, clean-up afterwards) and writes live/<name>/*.pem."""

    def __init__(self, store, days=90, age=0):
        self.store, self.days, self.age = store, days, age
        self.calls: list[list[str]] = []
        self.envs: list[dict] = []
        self.fail: str | None = None
        self.max_records = 0
        self.txt: FakeTxt | None = None

    def __call__(self, argv, environ, on_line):
        self.calls.append(argv)
        self.envs.append(dict(environ))
        opt = lambda name: argv[argv.index(name) + 1]  # noqa: E731
        domains = [argv[i + 1] for i, a in enumerate(argv) if a == "-d"]
        live = Path(opt("--config-dir")) / "live" / opt("--cert-name")
        if "--keep-until-expiring" in argv and (live / "cert.pem").exists():
            have = x509.load_pem_x509_certificate((live / "cert.pem").read_bytes())
            names = have.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            if set(names.get_values_for_type(x509.DNSName)) == set(domains):
                on_line("Certificate not yet due for renewal; no action taken.")
                return 0
        if self.fail:
            on_line("Certbot failed to authenticate some domains (authenticator: manual).")
            on_line(self.fail)
            on_line("Ask for help or search for solutions at https://community.letsencrypt.org.")
            return 1
        challenges = [(d.removeprefix("*."), f"validation-{n}-{len(self.calls)}") for n, d in enumerate(domains)]
        for name, value in challenges:
            rc = certs.hook("auth", {**environ, "CERTBOT_DOMAIN": name, "CERTBOT_VALIDATION": value},
                            store=self.store, wait=lambda *a, **k: (True, "visible on 2 name server(s) after 1 s"))
            if rc != 0:
                on_line(f"Hook '--manual-auth-hook' reported error code {rc}")
        if self.txt is not None:
            self.max_records = max([self.max_records, *(len(v) for v in self.txt.records.values())])
        for name, value in challenges:
            certs.hook("cleanup", {**environ, "CERTBOT_DOMAIN": name, "CERTBOT_VALIDATION": value}, store=self.store)
        pem, key, chain = make_cert(domains, self.days, self.age)
        live.mkdir(parents=True, exist_ok=True)
        for fname, text in (("cert.pem", pem), ("privkey.pem", key), ("chain.pem", chain),
                            ("fullchain.pem", pem + chain)):
            (live / fname).write_text(text)
        on_line("Successfully received certificate.")
        return 0


def definition(**kw):
    return {"id": "web", "domains": ["example.org", "*.example.org"], "dns": "cf", **kw}


def save(c, **kw):
    body = definition(**kw)
    r = c.put(f"/api/certificates/{body['id']}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def cenv(env, dns):  # noqa: F811
    env.dns = dns
    env.certbot = FakeCertbot(env.main.store)
    env.certbot.txt = dns
    env.main.engine.certbot = env.certbot
    return env


# --- model --------------------------------------------------------------------------------------
def test_certificate_model():
    c = Certificate(id="web", domains=[" Example.ORG. ", "*.example.org", "example.org"], dns="cf")
    assert c.domains == ["example.org", "*.example.org"] and c.secret_name == "certs/web"
    assert c.key_type == "ecdsa" and c.renew_days_before == 30 and not c.staging and c.enabled
    assert Certificate(id="web", domains=["a.example.org"], dns="cf", secret="tls/a").secret_name == "tls/a"
    for bad in ({"domains": []}, {"domains": ["*.*.example.org"]}, {"domains": ["exa mple.org"]},
                {"domains": ["localhost"]}, {"domains": ["foo.*.example.org"]}, {"id": "new"}, {"id": "Web"},
                {"email": "nobody"}, {"secret": "inputs/web01/x/y"}, {"secret": "../x"}, {"secret_env": "modules"},
                {"key_type": "dsa"}, {"renew_days_before": 0}, {"deploy": "No Job"}, {"unknown": 1}):
        with pytest.raises(ValidationError):
            Certificate(**{**definition(), **bad})


# --- API: CRUD, validation and who may point a certificate at a secret ------------------------------
def test_crud_commit_and_validation(cenv):
    c = cenv
    assert c.get("/api/certificates").json() == {"certificates": [], "broken": {}}
    out = save(c, email="ops@example.org", staging=True)
    assert out["secret_name"] == "certs/web" and out["status"]["state"] == "never"
    text = (c.ws / "certificates" / "web.yaml").read_text()
    assert "example.org" in text and "staging: true" in text and "renew_days_before" not in text  # defaults stay out
    assert "add certificate web" in c.get("/api/history").json()[0]["subject"]
    assert c.put("/api/certificates/web?create=true", json=definition()).status_code == 409
    assert c.put("/api/certificates/other", json=definition()).status_code == 400
    assert c.get("/api/certificates/web").json()["email"] == "ops@example.org"
    assert c.get("/api/certificates/nope").status_code == 404
    assert "certificate" in c.get("/api/schema/certificate").json()["title"].lower()

    assert "cannot set TXT records" in c.put("/api/certificates/web", json=definition(dns="plain")).json()["detail"]
    assert "no connection" in c.put("/api/certificates/web", json=definition(dns="gone")).json()["detail"]
    assert "no job 'rollout'" in c.put("/api/certificates/web", json=definition(deploy="rollout")).json()["detail"]
    assert "no secret environment" in c.put("/api/certificates/web",
                                            json=definition(secret_env="nope")).json()["detail"]
    r = c.put("/api/certificates/two", json=definition(id="two", secret="certs/web"))
    assert r.status_code == 422 and "already the target" in r.json()["detail"]
    c.main.vault.put("db/main", "password-value", "password")
    r = c.put("/api/certificates/web", json=definition(secret="db/main"))
    assert r.status_code == 422 and "not a certificate" in r.json()["detail"]
    c.main.vault.save_env("locked", name="Locked", jobs=False, create=True)
    r = c.put("/api/certificates/web", json=definition(secret="tls/web", secret_env="locked"))
    assert r.status_code == 422 and "jobs may not use" in r.json()["detail"]

    (c.ws / "certificates" / "broken.yaml").write_text("domains: nope\n")
    assert list(c.get("/api/certificates").json()["broken"]) == ["certificates/broken.yaml"]
    assert c.delete("/api/certificates/broken").status_code == 200
    r = c.delete("/api/certificates/web")
    assert r.status_code == 200 and "certs/web" in r.json()["note"]
    assert not (c.ws / "certificates" / "web.yaml").exists() and c.delete("/api/certificates/web").status_code == 404


def test_target_secret_needs_write_access(cenv):
    c = cenv
    c.main.vault.save_env("tls", name="TLS", jobs=True, create=True,
                          access=[{"subject": "user:olga", "level": "read"}])
    for name, role in (("olga", "operator"), ("vera", "viewer")):
        r = c.post("/api/users", json={"name": name, "role": role, "password": f"{name}-password-1"})
        assert r.status_code == 200, r.text
    save(c, id="admins", secret="tls/admins", secret_env="tls")  # the admin may
    c.post("/api/auth/logout")
    assert c.post("/api/auth/login", json={"username": "olga", "password": "olga-password-1"}).status_code == 200
    r = c.put("/api/certificates/web", json=definition())  # default environment: admins only
    assert r.status_code == 403 and "may not write" in r.json()["detail"]
    r = c.put("/api/certificates/web", json=definition(secret="tls/web", secret_env="tls"))  # read is not enough
    assert r.status_code == 403
    c.main.vault.save_env("tls", name="TLS", jobs=True, access=[{"subject": "user:olga", "level": "write"}])
    assert c.put("/api/certificates/web", json=definition(secret="tls/web", secret_env="tls")).status_code == 200
    # a definition that already points there can be edited without the right (the reference was there)
    c.main.vault.save_env("tls", name="TLS", jobs=True, access=[])
    assert c.put("/api/certificates/web", json=definition(secret="tls/web", secret_env="tls",
                                                          renew_days_before=20)).status_code == 200
    assert c.put("/api/certificates/web", json=definition(secret="tls/other", secret_env="tls")).status_code == 403
    assert c.post("/api/jobs", json={"action": "certificate", "target": "web"}).status_code == 200  # operators run
    c.post("/api/auth/logout")
    assert c.post("/api/auth/login", json={"username": "vera", "password": "vera-password-1"}).status_code == 200
    assert c.get("/api/certificates").status_code == 200
    assert c.put("/api/certificates/web", json=definition()).status_code == 403
    assert c.post("/api/jobs", json={"action": "certificate", "target": "web"}).status_code == 403


# --- issue: Certbot's command line, the hooks, one write to the vault -------------------------------
def test_issue_stores_certificate_key_and_chain_together(cenv, monkeypatch):
    c = cenv
    save(c, email="ops@example.org", staging=True)
    puts = []
    real_put = c.main.vault.put
    monkeypatch.setattr(c.main.vault, "put", lambda *a, **k: (puts.append((a, k)), real_put(*a, **k))[1])
    j = run(c, "certificate", "web")
    assert j["status"] == "succeeded", j["log"]

    argv = c.certbot.calls[0]
    acme = c.tmp / "acme" / "staging"
    assert argv[1:8] == ["certonly", "--non-interactive", "--agree-tos", "--manual", "--preferred-challenges", "dns",
                         "--manual-auth-hook"]
    assert argv[8] == f"{sys.executable} -m proxer.cli acme-hook auth"
    assert argv[argv.index("--manual-cleanup-hook") + 1].endswith("acme-hook cleanup")
    assert argv[argv.index("--config-dir") + 1] == str(acme / "config") and "/etc/letsencrypt" not in " ".join(argv)
    assert argv[argv.index("--work-dir") + 1] == str(acme / "work")
    assert argv[argv.index("--logs-dir") + 1] == str(acme / "logs")
    assert argv[argv.index("--cert-name") + 1] == "web" and "--staging" in argv
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "-d"] == ["example.org", "*.example.org"]
    assert argv[argv.index("--key-type") + 1] == "ecdsa" and argv[argv.index("--email") + 1] == "ops@example.org"
    assert "--force-renewal" in argv and "--keep-until-expiring" not in argv  # nothing in the vault yet
    for d in (c.tmp / "acme", acme, acme / "config", acme / "work", acme / "logs"):
        assert stat.S_IMODE(d.stat().st_mode) == 0o700, d
    # the hook learns the certificate from the environment; nothing secret is on the command line or in it
    e = c.certbot.envs[0]
    assert e["PROXER_ACME_CERT"] == "web" and e["PROXER_ACME_ACTOR"] == f"job:{j['id']}"
    assert e["PROXER_WORKSPACE"] == str(c.ws) and e["PROXER_VAULT_KEY_FILE"] == str(c.main.vault.key_file)
    key_text = c.main.vault.key_file.read_text().strip()
    assert key_text not in json.dumps(e) and "abc" not in [e.get("PROXMOX_VE_API_TOKEN")]

    # wildcard and apex share _acme-challenge.example.org: both values were there at once, and are gone now
    assert c.certbot.max_records == 2 and c.dns.records == {"_acme-challenge.example.org": set()}
    assert [x[0] for x in c.dns.log] == ["set", "set", "delete", "delete"]
    assert c.dns.closed == c.dns.opened == 5  # the check before Certbot starts, then one per hook call

    # one put: certificate, key and chain arrive together
    assert len(puts) == 1 and set(puts[0][1]["fields"]) == {"private_key", "chain"}
    entry = c.main.vault.get_entry("certs/web")
    live = acme / "config" / "live" / "web"
    assert entry["value"] == (live / "cert.pem").read_text() and entry["kind"] == "certificate"
    assert entry["fields"] == {"private_key": (live / "privkey.pem").read_text(),
                               "chain": (live / "chain.pem").read_text()}
    assert entry["env"] == "default" and entry["updated_by"] == f"job:{j['id']}" and entry["version"] == 1
    assert entry["info"]["dns_names"] == ["example.org", "*.example.org"] and "example.org" in entry["description"]
    st = c.get("/api/certificates/web").json()["status"]
    assert st["state"] == "valid" and st["result"] == "issued" and st["days_left"] in (89, 90) and st["job"] == j["id"]
    assert st["next_renewal"] == pytest.approx(st["not_after"] - 30 * DAY)
    assert entry["fields"]["private_key"] not in json.dumps(j) and "BEGIN PRIVATE KEY" not in json.dumps(j)
    log = "\n".join(j["log"])
    assert "$ " in log and "certonly" in log and "dns: ✔ _acme-challenge.example.org: TXT record set" in log
    assert [e["status"] for e in j["events"] if e["type"] == "certificate"] == ["running", "issued"]

    # again, not due: Certbot is asked with --keep-until-expiring, nothing changes, no new version
    j = run(c, "certificate", "web")
    assert j["status"] == "succeeded" and "--keep-until-expiring" in c.certbot.calls[1]
    assert len(puts) == 1 and c.main.vault.meta("certs/web")["version"] == 1
    assert c.get("/api/certificates/web").json()["status"]["result"] == "unchanged"
    # forced: a new certificate replaces the entry, same name, next version
    j = run(c, "certificate", "web", force=True)
    assert "--force-renewal" in c.certbot.calls[2] and c.main.vault.meta("certs/web")["version"] == 2
    assert c.get("/api/certificates/web").json()["status"]["result"] == "renewed"
    assert c.main.vault.get_entry("certs/web")["value"] != entry["value"]
    assert c.post("/api/jobs", json={"action": "certificate", "target": "web",
                                     "options": {"force": "yes"}}).status_code == 422


def test_failure_keeps_the_last_valid_version(cenv):
    c = cenv
    save(c)
    assert run(c, "certificate", "web")["status"] == "succeeded"
    before = c.main.vault.get_entry("certs/web")
    c.certbot.fail = "Detail: DNS problem: NXDOMAIN looking up TXT for _acme-challenge.example.org"
    j = run(c, "certificate", "web", force=True)
    assert j["status"] == "failed" and "NXDOMAIN" in "\n".join(j["log"])
    assert "stays in use" in "\n".join(j["log"])
    # the event carries the reason too: the run page shows it without the log
    failed = [e for e in j["events"] if e["type"] == "certificate" and e["status"] == "failed"]
    assert len(failed) == 1 and "NXDOMAIN" in failed[0]["error"]
    after = c.main.vault.get_entry("certs/web")
    assert (after["value"], after["fields"], after["version"]) == (before["value"], before["fields"], 1)
    st = c.get("/api/certificates/web").json()["status"]
    assert st["state"] == "failed" and st["result"] == "failed" and "NXDOMAIN" in st["error"]
    assert st["not_after"] == before["info"]["not_after"] and st["days_left"] >= 89  # still the old one's dates
    assert "Ask for help" not in st["error"]
    assert certs.problems(c.main.store) and "web: last attempt failed" in certs.problems(c.main.store)[0]
    checks = {x["id"]: x for x in c.get("/api/doctor").json()}
    assert checks["certificates"]["ok"] is False and "NXDOMAIN" in checks["certificates"]["detail"]
    assert checks["certbot"]["ok"] and checks["certbot"]["detail"].startswith("certbot ")

    # a certificate that is not what was asked for, or a key that does not fit, is never stored
    c.certbot.fail = None
    real = c.certbot.__call__

    def wrong_key(argv, environ, on_line):
        rc = FakeCertbot.__call__(c.certbot, argv, environ, on_line)
        live = Path(argv[argv.index("--config-dir") + 1]) / "live" / "web"
        (live / "privkey.pem").write_text(make_cert(["x.example.org"])[1])
        return rc

    c.main.engine.certbot = wrong_key
    j = run(c, "certificate", "web", force=True)
    assert j["status"] == "failed" and "does not belong" in "\n".join(j["log"])
    assert c.main.vault.get_entry("certs/web")["value"] == before["value"]
    c.main.engine.certbot = real

    # an unusable DNS connection stops the run before Certbot (and the CA) is involved
    calls = len(c.certbot.calls)
    cert = c.main.store.get_certificate("web")
    c.main.store.save_certificate(cert.model_copy(update={"dns": "plain"}))
    j = run(c, "certificate", "web", force=True)
    assert j["status"] == "failed" and "DNS connection 'plain'" in "\n".join(j["log"])
    assert len(c.certbot.calls) == calls
    assert run(c, "certificate", "nope")["status"] == "failed"


def test_one_failing_certificate_does_not_stop_the_others(cenv):
    c = cenv
    save(c, id="a", domains=["a.example.org"])
    save(c, id="b", domains=["b.example.org"], dns="cf", secret="tls/b")
    save(c, id="off", domains=["off.example.org"], enabled=False)
    c.main.store.save_certificate(c.main.store.get_certificate("a").model_copy(update={"dns": "plain"}))
    j = run(c, "certificate")
    assert j["status"] == "failed"
    state = {x["id"]: x["status"]["state"] for x in c.get("/api/certificates").json()["certificates"]}
    assert state == {"a": "failed", "b": "valid", "off": "never"}
    assert c.main.vault.exists("tls/b") and not c.main.vault.exists("certs/a")


# --- when is a renewal due --------------------------------------------------------------------------
def test_renewal_window_and_reasons():
    cert = Certificate(**definition())
    now = 1_800_000_000.0
    info = {"not_before": now - 30 * DAY, "not_after": now + 60 * DAY, "dns_names": ["*.example.org", "example.org"]}
    st = {"staging": False, "key_type": "ecdsa", "profile": None}
    assert certs.renew_reason(cert, info, st, now) is None
    assert certs.renew_reason(cert, {}, st, now) == "no certificate in the secret store yet"
    assert "expires in 30 day" in certs.renew_reason(cert, info, st, now + 30 * DAY)
    assert certs.renew_reason(cert, info, st, now + 29 * DAY) is None
    assert "expired" in certs.renew_reason(cert, info, st, now + 61 * DAY)
    assert "domains changed" in certs.renew_reason(cert, {**info, "dns_names": ["example.org"]}, st, now)
    assert "key type" in certs.renew_reason(cert.model_copy(update={"key_type": "rsa"}), info, st, now)
    assert "staging" in certs.renew_reason(cert.model_copy(update={"staging": True}), info, st, now)
    assert "profile" in certs.renew_reason(cert.model_copy(update={"profile": "tlsserver"}), info, st, now)
    # never more than half the lifetime: a 45-day certificate with "30 days before" renews with 22.5 days left,
    # a 160-hour one with 80 hours left, not on every check
    assert certs.window_seconds(cert, now, now + 90 * DAY) == 30 * DAY
    assert certs.window_seconds(cert, now, now + 45 * DAY) == 22.5 * DAY
    short = {"not_before": now, "not_after": now + 160 * 3600, "dns_names": cert.domains}
    assert certs.renew_reason(cert, short, st, now + 3600) is None
    assert certs.renew_reason(cert, short, st, now + 81 * 3600)

    s = certs.status(cert, {**info, "result": "renewed"}, now)
    assert (s["state"], s["days_left"], s["next_renewal"]) == ("valid", 60, now + 30 * DAY)
    assert certs.status(cert, {**info, "result": "renewed"}, now + 40 * DAY)["state"] == "expiring"
    assert certs.status(cert, {**info, "result": "failed"}, now)["state"] == "failed"
    assert certs.status(cert, info, now + 70 * DAY)["state"] == "expired"
    assert certs.status(cert, {}, now)["state"] == "never"
    assert certs.status(cert, {"result": "failed", "error": "x"}, now)["state"] == "failed"


def test_own_acme_server_with_its_ca(cenv):
    """Another ACME CA: --server instead of --staging, its own folder, its CA through REQUESTS_CA_BUNDLE."""
    c = cenv
    ca_pem, _, _ = make_cert(["ca.lab.example"])
    url = "https://ca.lab.example:14000/dir"
    for bad in ({"server": "http://ca.lab.example/dir"}, {"server": "https://u:p@ca.lab.example/dir"},
                {"server": url, "staging": True}, {"server_ca": ca_pem},
                {"server": url, "server_ca": "-----BEGIN PRIVATE KEY-----"}):
        assert c.put("/api/certificates/web", json=definition(**bad)).status_code == 422, bad
    save(c, server=url, server_ca=ca_pem)
    j = run(c, "certificate", "web")
    assert j["status"] == "succeeded", j["log"]
    argv, cenv_ = c.certbot.calls[0], c.certbot.envs[0]
    assert argv[argv.index("--server") + 1] == url and "--staging" not in argv
    base = Path(argv[argv.index("--config-dir") + 1]).parent
    assert base.parent == c.tmp / "acme" and base.name.startswith("server-ca.lab.example-")
    bundle = Path(cenv_["REQUESTS_CA_BUNDLE"])
    assert bundle == base / "server-ca.pem" and bundle.read_text() == ca_pem.strip() + "\n"
    assert url in "\n".join(j["log"])
    # without server_ca nothing of the service's own environment leaks into the choice of trust anchors
    save(c, server=url)
    run(c, "certificate", "web")
    assert "REQUESTS_CA_BUNDLE" not in c.certbot.envs[-1]
    # another server is another CA: a new certificate, from another folder
    save(c, server="https://other.lab.example/acme/directory")
    j = run(c, "certificate", "web")
    assert "the ACME server changed" in "\n".join(j["log"]) and "--force-renewal" in c.certbot.calls[-1]
    assert Path(c.certbot.calls[-1][c.certbot.calls[-1].index("--config-dir") + 1]).parent != base


def test_hook_only_waits_when_the_check_is_off(tmp_path, dns, monkeypatch):
    from proxer.store import Store

    store = Store(tmp_path / "ws", vault=make_vault(tmp_path))
    store.init()
    store.save_certificate(Certificate(**definition(propagation_seconds=7, propagation_check=False)))
    slept = []
    monkeypatch.setattr(certs.time, "sleep", slept.append)
    out = tmp_path / "hook.log"
    e = {"PROXER_ACME_CERT": "web", "PROXER_ACME_HOOK_LOG": str(out), "CERTBOT_DOMAIN": "example.org",
         "CERTBOT_VALIDATION": "tok"}

    def never(*a, **k):
        raise AssertionError("the name servers must not be asked")

    assert certs.hook("auth", e, store=store, wait=never) == 0
    assert slept == [7] and "waited 7 s" in out.read_text() and dns.records["_acme-challenge.example.org"] == {"tok"}


def test_private_zone_falls_back_to_waiting():
    """A zone no resolver knows (or no resolver at all): not an error, only ``min_wait`` is waited."""
    from proxer.engine import dnscheck

    slept = []

    def refused(server, name, rtype, recurse):
        raise dnscheck.DnsError("timed out")

    seen, detail = dnscheck.wait_for_txt("_acme-challenge.web.lab.internal", "v", min_wait=10, ask=refused,
                                         sleep=slept.append, clock=lambda: 0.0)
    assert seen is None and "could not be determined" in detail and slept == [10]


def test_command_line_variants(tmp_path):
    from proxer.models import Settings

    dirs = {k: tmp_path / k for k in ("config", "work", "logs")}
    cert = Certificate(**definition(key_type="rsa", profile="tlsserver"))
    cmd = certs.build_command(cert, Settings(acme_email="lab@example.org"), dirs, renew_now=False)
    assert cmd[cmd.index("--key-type") + 1] == "rsa" and cmd[cmd.index("--rsa-key-size") + 1] == "2048"
    assert cmd[cmd.index("--preferred-profile") + 1] == "tlsserver" and "--staging" not in cmd
    assert cmd[cmd.index("--email") + 1] == "lab@example.org" and "--keep-until-expiring" in cmd
    assert "--renew-with-new-domains" in cmd
    cmd = certs.build_command(Certificate(**definition()), Settings(), dirs, renew_now=True)
    assert "--email" not in cmd and cmd[cmd.index("--elliptic-curve") + 1] == "secp256r1"


def test_due_certificate_is_renewed_and_a_restored_one_is_left_alone(cenv):
    c = cenv
    save(c)
    c.certbot.days, c.certbot.age = 90, 70  # 20 days left: inside the 30-day window
    assert run(c, "certificate", "web")["status"] == "succeeded"
    assert c.get("/api/certificates/web").json()["status"]["state"] == "expiring"
    c.certbot.age = 0
    j = run(c, "certificate")  # what the schedule starts: no target, no force
    assert j["status"] == "succeeded" and "--force-renewal" in c.certbot.calls[-1]
    assert "expires in 20 day" in "\n".join(j["log"])
    st = c.get("/api/certificates/web").json()["status"]
    assert st["state"] == "valid" and st["result"] == "renewed" and c.main.vault.meta("certs/web")["version"] == 2

    # Certbot's folder is gone (a restore): a valid entry is not replaced, Certbot is not even started
    import shutil

    shutil.rmtree(c.tmp / "acme")
    calls = len(c.certbot.calls)
    j = run(c, "certificate")
    assert j["status"] == "succeeded" and len(c.certbot.calls) == calls and "not due" in "\n".join(j["log"])
    assert c.main.vault.meta("certs/web")["version"] == 2

    # the entry was deleted but Certbot still has the certificate: it is stored again, not issued again
    run(c, "certificate", "web", force=True)
    serial = c.main.vault.meta("certs/web")["info"]["serial"]
    c.main.vault.delete("certs/web")
    j = run(c, "certificate", "web")
    assert "--keep-until-expiring" in c.certbot.calls[-1]
    assert c.main.vault.meta("certs/web")["info"]["serial"] == serial


def test_daily_schedule_exists_only_with_enabled_certificates(cenv):
    from datetime import datetime

    from proxer.scheduler import all_schedules

    c = cenv
    assert not [t for t in all_schedules(c.main.store) if t.id == "certificates"]
    save(c, enabled=False)
    assert not [t for t in all_schedules(c.main.store) if t.id == "certificates"]
    save(c)
    t = next(t for t in all_schedules(c.main.store) if t.id == "certificates")
    assert (t.action, t.target, t.builtin, t.options) == ("certificate", None, True, {})
    assert c.main.scheduler.run_due(datetime(2026, 12, 15, 3, 43, 5)) == ["certificates"]
    for _ in range(200):
        if not c.main.runner.busy():
            break
        time.sleep(0.05)
    job = next(j for j in c.get("/api/jobs").json() if j["action"] == "certificate")
    assert job["source"] == "schedule" and job["status"] == "succeeded"
    assert c.main.vault.exists("certs/web")
    assert any(s["id"] == "certificates" for s in c.get("/api/schedules").json())


# --- the rollout hook -------------------------------------------------------------------------------
def _wait_idle(c):
    for _ in range(400):
        if not c.main.runner.busy():
            time.sleep(0.05)
            if not c.main.runner.busy():
                return
        time.sleep(0.05)
    raise AssertionError("runner did not get idle")


def _wait_deployed(c, cert="web"):
    """Idle, and the follow-up of the last run is through: it starts a moment after that run counts as finished."""
    for _ in range(400):
        if not c.get(f"/api/certificates/{cert}").json()["status"]["deploy_pending"]:
            return _wait_idle(c)
        time.sleep(0.05)
    raise AssertionError("the follow-up of the certificate run did not start")


def test_deploy_job_starts_after_a_change_and_only_then(cenv):
    c = cenv
    net = {"mode": "static", "address": "10.0.0.10/24"}
    assert c.put("/api/vms/web01", json={"name": "web01", "tags": ["web"], "modules": [{"id": "timezone"}],
                                         "network": net}).status_code == 200
    jd = {"id": "rollout", "name": "Roll out certificates", "stages": [{"name": "configure", "steps": [
        {"name": "web", "action": "check", "hosts": {"tags": ["web"]}}]}]}
    assert c.put("/api/job-defs/rollout", json=jd).status_code == 200
    save(c, deploy="rollout")
    j = run(c, "certificate", "web")
    assert j["status"] == "succeeded" and "the job 'rollout' starts after this run" in "\n".join(j["log"])
    _wait_deployed(c)
    runs = [x for x in c.get("/api/jobs").json() if x["job_def"] == "rollout"]
    assert len(runs) == 1 and runs[0]["source"] == "certificate" and runs[0]["actor"] == "certificate:web"
    assert runs[0]["created"] >= j["finished"]  # queued behind the run, not inside it
    full = c.get(f"/api/jobs/{runs[0]['id']}").json()
    assert full["pipeline"]["stages"][0]["steps"][0]["host_status"] == {"web01": "succeeded"}  # per target host
    st = c.get("/api/certificates/web").json()["status"]
    assert st["deploy_job"] == runs[0]["id"] and not st["deploy_pending"]

    # nothing changed: no run
    assert run(c, "certificate", "web")["status"] == "succeeded"
    _wait_deployed(c)
    assert len([x for x in c.get("/api/jobs").json() if x["job_def"] == "rollout"]) == 1
    # a failed renewal: no run either
    c.certbot.fail = "boom"
    assert run(c, "certificate", "web", force=True)["status"] == "failed"
    _wait_deployed(c)
    assert len([x for x in c.get("/api/jobs").json() if x["job_def"] == "rollout"]) == 1
    # renewed: one more
    c.certbot.fail = None
    assert run(c, "certificate", "web", force=True)["status"] == "succeeded"
    _wait_deployed(c)
    assert len([x for x in c.get("/api/jobs").json() if x["job_def"] == "rollout"]) == 2

    # the job was removed meanwhile: recorded on the certificate, not retried for ever
    (c.ws / "jobs" / "rollout.yaml").unlink()
    assert run(c, "certificate", "web", force=True)["status"] == "succeeded"
    _wait_deployed(c)
    st = c.get("/api/certificates/web").json()["status"]
    assert "does not exist" in st["deploy_error"] and not st["deploy_pending"]


def test_pending_deploy_waits_for_a_busy_runner(tmp_path):
    from test_pipelines import _Runner

    from proxer.store import Store

    store = Store(tmp_path / "ws", vault=make_vault(tmp_path))
    store.init()
    store.save_jobdef(JobDef(id="rollout", stages=[{"name": "s", "steps": [{"name": "x", "action": "plan"}]}]))
    store.save_certificate_state({"a": {"deploy_pending": "rollout"}, "b": {"deploy_pending": "rollout"},
                                  "c": {"result": "unchanged"}})
    runner = _Runner()
    runner.is_busy = True
    assert certs.start_pending_deploys(store, runner) is None and runner.n == 0
    assert store.load_certificate_state()["a"]["deploy_pending"] == "rollout"  # survives until the runner is free
    runner.is_busy = False
    assert certs.start_pending_deploys(store, runner) == "j1"  # one run for both certificates
    assert runner.jobs["j1"].source == "certificate" and runner.n == 1
    state = store.load_certificate_state()
    assert state["a"]["deploy_job"] == state["b"]["deploy_job"] == "j1" and not state["a"]["deploy_pending"]
    assert certs.start_pending_deploys(store, runner) is None and runner.n == 1


def test_certificate_step_in_a_job_definition(cenv):
    c = cenv
    save(c)
    jd = {"id": "certs", "stages": [{"name": "renew", "steps": [
        {"name": "web certificate", "action": "certificate", "target": "web", "options": {"force": True}}]}]}
    assert c.put("/api/job-defs/certs", json=jd).status_code == 200
    bad = json.loads(json.dumps(jd))
    bad["stages"][0]["steps"][0]["options"] = {"force": "yes"}
    assert c.put("/api/job-defs/certs", json=bad).status_code == 422
    r = c.post("/api/job-defs/certs/run", json={})
    assert r.status_code == 200
    _wait_idle(c)
    j = c.get(f"/api/jobs/{r.json()['id']}").json()
    assert j["status"] == "succeeded", j["log"]
    step = j["pipeline"]["stages"][0]["steps"][0]
    assert step["hosts"] == ["web"] and step["host_status"] == {"web": "succeeded"}
    assert c.main.vault.exists("certs/web")


# --- the hooks --------------------------------------------------------------------------------------
def test_hook_sets_waits_and_cleans_up(tmp_path, dns):
    from proxer.store import Store

    store = Store(tmp_path / "ws", vault=make_vault(tmp_path))
    store.init()
    store.save_certificate(Certificate(**definition(propagation_seconds=25)))
    out = tmp_path / "hook.log"
    base = {"PROXER_ACME_CERT": "web", "PROXER_ACME_HOOK_LOG": str(out), "PROXER_ACME_ACTOR": "job:j1"}
    waits = []

    def wait(fqdn, value, min_wait, timeout):
        waits.append((fqdn, value, min_wait, timeout))
        return True, "visible on 2 name server(s) after 26 s"

    e = {**base, "CERTBOT_IDENTIFIER": "example.org", "CERTBOT_DOMAIN": "example.org", "CERTBOT_VALIDATION": "tok-1"}
    assert certs.hook("auth", e, store=store, wait=wait) == 0
    assert dns.records == {"_acme-challenge.example.org": {"tok-1"}}
    assert waits == [("_acme-challenge.example.org", "tok-1", 25, certs.PROPAGATION_TIMEOUT)]
    assert certs.hook("cleanup", e, store=store) == 0 and dns.records["_acme-challenge.example.org"] == set()
    text = out.read_text()
    assert "TXT record set through 'cf'; visible on 2 name server(s)" in text and "TXT record removed" in text
    assert "tok-1" not in text and stat.S_IMODE(out.stat().st_mode) == 0o600

    # not visible in time: the hook says so and fails; not checkable: it waited and goes on
    late = lambda *a, **k: (False, "still missing on 192.0.2.1 after 180 s")  # noqa: E731
    assert certs.hook("auth", e, store=store, wait=late) == 1
    assert "still missing on 192.0.2.1" in out.read_text()
    assert certs.hook("auth", e, store=store, wait=lambda *a, **k: (None, "no name server found")) == 0
    assert "waited 25 s (no name server found)" in out.read_text()

    # only this certificate's names; never without Certbot's variables; never an unknown certificate
    other = {**e, "CERTBOT_IDENTIFIER": "evil.example.com", "CERTBOT_DOMAIN": "evil.example.com"}
    assert certs.hook("auth", other, store=store, wait=wait) == 1
    assert "_acme-challenge.evil.example.com" not in dns.records
    assert certs.hook("auth", {**e, "PROXER_ACME_CERT": "nope"}, store=store, wait=wait) == 1
    assert certs.hook("auth", {k: v for k, v in e.items() if k != "CERTBOT_VALIDATION"}, store=store) == 2
    assert certs.hook("auth", {"CERTBOT_DOMAIN": "example.org", "CERTBOT_VALIDATION": "x"}, store=store) == 2
    # a provider error is reported without a traceback and fails the hook
    store.save_certificate(Certificate(**definition(dns="plain")))
    assert certs.hook("auth", e, store=store, wait=wait) == 1 and "cannot set TXT records" in out.read_text()


FAKE_CERTBOT = r'''#!/usr/bin/env python3
"""A stand-in for the certbot executable: calls the hooks through the shell like Certbot, then "issues"."""
import os, shutil, subprocess, sys
a = sys.argv[1:]
if a == ["--version"]:
    print("certbot 0.0-fake"); sys.exit(0)
opt = lambda n: a[a.index(n) + 1]
print("Requesting a certificate for " + " and ".join(a[i + 1] for i, x in enumerate(a) if x == "-d"))
for d in [a[i + 1] for i, x in enumerate(a) if x == "-d"]:
    env = {**os.environ, "CERTBOT_DOMAIN": d.removeprefix("*."), "CERTBOT_VALIDATION": "validation-value"}
    rc = subprocess.run(opt("--manual-auth-hook"), shell=True, env=env).returncode
    if rc:
        print(f"Hook '--manual-auth-hook' for {d} reported error code {rc}")
if os.environ.get("FAKE_FAIL"):
    print("Certbot failed to authenticate some domains (authenticator: manual).")
    sys.exit(1)
live = os.path.join(opt("--config-dir"), "live", opt("--cert-name"))
os.makedirs(live, exist_ok=True)
for f in ("cert.pem", "privkey.pem", "chain.pem"):
    shutil.copy(os.path.join(os.environ["FAKE_PEMS"], f), os.path.join(live, f))
print("Successfully received certificate.")
'''


def test_real_subprocess_with_a_fake_certbot_executable(env, dns, monkeypatch):  # noqa: F811
    """The default runner: a real process, the hooks started by it through the shell as ``proxer acme-hook``."""
    c = env
    exe = c.tmp / "fake-certbot"
    exe.write_text(FAKE_CERTBOT.replace("#!/usr/bin/env python3", f"#!{sys.executable}"))
    exe.chmod(0o755)
    pems = c.tmp / "pems"
    pems.mkdir()
    for name, text in zip(("cert.pem", "privkey.pem", "chain.pem"), make_cert(["example.org", "*.example.org"]),
                          strict=True):
        (pems / name).write_text(text)
    monkeypatch.setenv("PROXER_CERTBOT", str(exe))
    monkeypatch.setenv("FAKE_PEMS", str(pems))
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent.parent))
    assert certs.certbot_argv() == [str(exe)] and certs.certbot_version() == "certbot 0.0-fake"
    save(c)
    j = run(c, "certificate", "web")
    log = "\n".join(j["log"])
    assert j["status"] == "succeeded", log
    assert "Requesting a certificate for example.org and *.example.org" in log
    # the hook ran as its own process (2 names -> 2 calls) with the certificate id from the environment. In that
    # process nothing is patched: it reaches the real integrations package and reports what that says.
    assert log.count("dns: ") == 2 and "auth for example.org" in log
    assert c.main.vault.get_entry("certs/web")["fields"]["private_key"] == (pems / "privkey.pem").read_text()
    assert stat.S_IMODE((c.tmp / "acme" / "production" / "work" / "hook-web.log").stat().st_mode) == 0o600

    monkeypatch.setenv("FAKE_FAIL", "1")
    j = run(c, "certificate", "web", force=True)
    assert j["status"] == "failed"
    assert "failed to authenticate" in c.get("/api/certificates/web").json()["status"]["error"]
    assert c.main.vault.meta("certs/web")["version"] == 1

    monkeypatch.setenv("PROXER_CERTBOT", str(c.tmp / "missing"))
    j = run(c, "certificate", "web", force=True)
    assert j["status"] == "failed" and "cannot start Certbot" in "\n".join(j["log"])
    assert certs.run_certbot([sys.executable, "-c", "import time; time.sleep(30)"], dict(os.environ), print,
                             timeout=0.3) == 124


def test_cli_hook_and_list(env, capsys, monkeypatch):  # noqa: F811
    from proxer import cli

    for k in ("PROXER_ACME_CERT", "CERTBOT_DOMAIN", "CERTBOT_IDENTIFIER", "CERTBOT_VALIDATION"):
        monkeypatch.delenv(k, raising=False)
    assert cli.main(["acme-hook", "auth"]) == 2  # by hand: nothing happens
    env.main.store.save_certificate(Certificate(**definition()))
    assert cli.main(["cert", "list"]) == 0
    out = capsys.readouterr().out
    assert "web" in out and "never" in out and "example.org, *.example.org" in out


def test_mcp_tools(env):  # noqa: F811
    from proxer.mcp import TOOLS

    names = {t.name for t in TOOLS}
    assert {"list_certificates", "get_certificate", "save_certificate", "delete_certificate"} <= names


# --- the propagation check --------------------------------------------------------------------------
def _answer(qid, name, records):
    """A DNS response with the given answer records [(type, value)] for ``name``."""
    import struct

    q = dnscheck.build_query(name, dnscheck.TXT, False, qid)
    out = struct.pack(">HHHHHH", qid, 0x8400, 1, len(records), 0, 0) + q[12:]
    for rtype, value in records:
        if rtype == dnscheck.TXT:
            raw = value.encode()
            rdata = b"".join(bytes([len(raw[i:i + 255])]) + raw[i:i + 255] for i in range(0, len(raw), 255))
        else:
            rdata = dnscheck._encode_name(value)
        out += b"\xc0\x0c" + struct.pack(">HHIH", rtype, 1, 60, len(rdata)) + rdata
    return out


def test_dns_messages_and_wait():
    ans, truncated = dnscheck.parse_response(
        _answer(7, "_acme-challenge.example.org", [(dnscheck.TXT, "tok-1"), (dnscheck.TXT, "x" * 300)]), 7)
    assert not truncated and ans.values("_ACME-challenge.example.org.", dnscheck.TXT) == ["tok-1", "x" * 300]
    ans, _ = dnscheck.parse_response(_answer(9, "example.org", [(dnscheck.NS, "ns1.example.net")]), 9)
    assert ans.values("example.org", dnscheck.NS) == ["ns1.example.net"]
    with pytest.raises(dnscheck.DnsError):
        dnscheck.parse_response(_answer(9, "example.org", []), 10)  # not the answer to this query
    with pytest.raises(dnscheck.DnsError):
        dnscheck.parse_response(b"\x00\x01", 1)

    zone = {"example.org": ["ns1.example.net", "ns2.example.net"]}

    def ask_ns(server, name, rtype, recurse):
        assert server == "192.0.2.53" and recurse
        return dnscheck.Answer(0, [(name, dnscheck.NS, h) for h in zone.get(name, [])])

    servers = dnscheck.authoritative_servers("_acme-challenge.www.example.org", ask_ns, ["192.0.2.53"],
                                             resolve=lambda h: [{"ns1.example.net": "192.0.2.1"}.get(h, "192.0.2.2")])
    assert servers == ["192.0.2.1", "192.0.2.2"]
    assert dnscheck.authoritative_servers("_acme-challenge.other.test", ask_ns, ["192.0.2.53"]) == []
    assert dnscheck.authoritative_servers("x.example.org", ask_ns, []) == []

    clock = {"t": 0.0, "slept": []}

    def sleep(s):
        clock["slept"].append(s)
        clock["t"] += s

    seen = {"192.0.2.1": 0, "192.0.2.2": 20}  # the second server gets the record 20 s later

    def ask(server, name, rtype, recurse):
        assert not recurse
        if server == "2001:db8::1":
            raise dnscheck.DnsError("no route")
        vals = ["old", "tok-1"] if clock["t"] >= seen[server] else ["old"]
        return dnscheck.Answer(0, [(name, dnscheck.TXT, v) for v in vals])

    kw = {"ask": ask, "sleep": sleep, "clock": lambda: clock["t"], "interval": 5}
    ok, detail = dnscheck.wait_for_txt("_acme-challenge.example.org", "tok-1", min_wait=10, timeout=60,
                                       servers=["192.0.2.1", "192.0.2.2", "2001:db8::1"], **kw)
    assert ok is True and clock["slept"][0] == 10 and clock["t"] == 20 and "2 name server(s)" in detail
    clock.update(t=0.0, slept=[])
    ok, detail = dnscheck.wait_for_txt("_acme-challenge.example.org", "tok-2", min_wait=0, timeout=12,
                                       servers=["192.0.2.1"], **kw)
    assert ok is False and "192.0.2.1" in detail and clock["t"] >= 12
    assert dnscheck.wait_for_txt("x.example.org", "v", servers=["2001:db8::1"], **kw)[0] is None  # nobody answers
    assert dnscheck.wait_for_txt("x.example.org", "v", min_wait=3, servers=[], **kw)[0] is None
    cname = lambda s, n, t, r: dnscheck.Answer(0, [(n, dnscheck.CNAME, "x.acme.example.net")])  # noqa: E731
    assert dnscheck.wait_for_txt("x.example.org", "v", servers=["192.0.2.1"], **{**kw, "ask": cname})[0] is None


# --- the ssl module ---------------------------------------------------------------------------------
def test_ssl_module_distributes_reloads_once_and_hides_the_key(tmp_path):
    v = make_vault(tmp_path)
    pem, key, chain = make_cert(["example.org"])
    v.put("certs/web", pem, "certificate", fields={"private_key": key, "chain": chain})
    mods = hub_modules()
    assert mods["ssl"].errors == []
    root = tmp_path / "guest"
    marker = root / "reloads"
    inputs = {"certificate": "${secret:certs/web}", "private_key": "${secret:certs/web#private_key}",
              "chain": "${secret:certs/web#chain}", "fullchain_path": f"{root}/tls/fullchain.pem",
              "key_path": f"{root}/private/privkey.pem", "cert_path": f"{root}/tls/cert.pem",
              "chain_path": f"{root}/tls/chain.pem", "owner": ME, "group": MYGROUP, "key_mode": "0640",
              "command": f"echo reloaded >> {marker}"}

    def go(check_only=False, **over):
        r = NullReporter()
        res = run_modules(LocalWithFacts(), {"name": "web01"}, [("ssl", {**inputs, **over})], mods, {}, r, vault=v,
                          actor="job:j1", check_only=check_only)
        dump = json.dumps({"lines": r.lines, "events": r.events, "res": [x.to_dict() for x in res.results]},
                          ensure_ascii=False)
        return res, dump

    res, dump = go()
    assert not res.failed, dump
    assert (root / "tls" / "fullchain.pem").read_text() == pem + chain
    assert (root / "tls" / "cert.pem").read_text() == pem and (root / "tls" / "chain.pem").read_text() == chain
    assert (root / "private" / "privkey.pem").read_text() == key
    assert stat.S_IMODE((root / "private" / "privkey.pem").stat().st_mode) == 0o640
    assert stat.S_IMODE((root / "tls" / "fullchain.pem").stat().st_mode) == 0o644
    assert marker.read_text() == "reloaded\n"  # four files changed, one reload
    # the private key never shows up: not as a whole, not line by line, not as a diff
    body = [ln for ln in key.splitlines() if "-----" not in ln]
    assert key not in dump and not any(ln in dump for ln in body) and "BEGIN PRIVATE KEY" not in dump
    assert not any(ln in dump for ln in pem.splitlines() if "-----" not in ln)

    # again: nothing to do, no reload
    res, dump = go()
    assert not res.failed and {x.status for x in res.results} == {"ok"}, dump
    assert marker.read_text() == "reloaded\n"

    # renewed in the secret store: check mode reports drift without the content, a run replaces and reloads once
    pem2, key2, chain2 = make_cert(["example.org"])
    v.put("certs/web", pem2, "certificate", fields={"private_key": key2, "chain": chain})
    res, dump = go(check_only=True)
    drift = [x for x in res.results if x.status == "drift"]
    assert len(drift) == 3 and all("content differs" in x.detail for x in drift)  # key, full chain, certificate
    assert not any(ln in dump for ln in key2.splitlines() + key.splitlines() if "-----" not in ln)
    assert (root / "private" / "privkey.pem").read_text() == key and marker.read_text() == "reloaded\n"
    res, dump = go()
    assert not res.failed and (root / "private" / "privkey.pem").read_text() == key2
    assert (root / "tls" / "fullchain.pem").read_text() == pem2 + chain
    assert marker.read_text() == "reloaded\nreloaded\n"
    assert not any(ln in dump for ln in key2.splitlines() if "-----" not in ln)

    # defaults: key 0600, only the full chain and the key; services are reloaded with systemctl
    res, dump = go(key_mode="0600", key_path=f"{root}/d/key.pem", fullchain_path=f"{root}/d/full.pem", cert_path="",
                   chain_path="", command="", reload=["nginx", "haproxy"], restart=["postfix"])
    assert stat.S_IMODE((root / "d" / "key.pem").stat().st_mode) == 0o600 and (root / "d" / "full.pem").exists()
    handler = next(x for x in res.results if "handler" in x.step.lower() or "reload" in x.step.lower())
    assert handler is not None
    spec = mods["ssl"].spec()
    cmd = spec["handlers"]["reload"]["command"]["cmd"]
    assert "systemctl try-reload-or-restart {{ s | quote }}" in cmd and "systemctl try-restart {{ s | quote }}" in cmd
    assert spec["inputs"]["key_mode"]["default"] == "0600" and spec["inputs"]["private_key"]["type"] == "secret"
    # a missing entry or field fails the module with the entry's name, nothing is written
    res, dump = go(private_key="${secret:certs/web#nope}", key_path=f"{root}/x/key.pem")
    assert res.failed and "nope" in dump and not (root / "x" / "key.pem").exists()
