"""Nginx Proxy Manager: the provider (login, token expiry, error mapping), proxy hosts as desired state
(diff, ownership, conflicts, take-over, idempotent apply), certificates from the secret store (upload,
renewal, cleanup, no key in any log) and the import of existing proxy hosts."""
import json
import logging
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fakenpm import FakeNPM
from fastapi.testclient import TestClient
from test_api import env, git, run  # noqa: F401 - env is a pytest fixture

from proxer import integrations
from proxer.integrations import IntegrationError, capabilities_of, instantiate
from proxer.integrations.proxy import MARKER, ProxyConfig, ProxyHostSpec
from proxer.models import Integration, JobDef

PW = "npm-password-1"


def npm(cid="npm", hosts=None, **over):
    return {"id": cid, "name": "Proxy", "type": "npm", "endpoint": "http://npm.lab.example:81",
            "credentials": {"secret": "npm/password", "username": "proxer@lab.example"},
            "config": {"proxy_hosts": hosts or []}, **over}


def host(*domains, **fields):
    out = {"domains": list(domains), "forward_port": 8080, **fields}
    if "vm" not in out and "forward_host" not in out:
        out["forward_host"] = "10.0.0.20"
    return out


def make_cert(cn="web.example.com", days=90, serial=None):
    """A self-signed certificate with its key: (certificate PEM, key PEM)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = datetime.now(UTC).replace(microsecond=0)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(serial or x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=days))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(cn)]), critical=False)
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode())


def put_cert(c, name, pem, key, **extra):
    body = {"kind": "certificate", "value": pem, "fields": {"private_key": key}, **extra}
    r = c.put(f"/api/secrets/{name}", json=body) if c.main.vault.exists(name) else \
        c.post("/api/secrets", json={"name": name, **body})
    assert r.status_code == 200, r.text


@pytest.fixture
def px(env):  # noqa: F811
    """A logged-in client with a fake Nginx Proxy Manager behind every connection."""
    fake = FakeNPM(password=PW)
    integrations.TEST_TRANSPORT = fake.transport()
    r = env.post("/api/secrets", json={"name": "npm/password", "kind": "password", "value": PW})
    assert r.status_code == 200, r.text
    env.fake = fake
    yield env
    integrations.TEST_TRANSPORT = None


def _vm(c, name, ip):
    r = c.put(f"/api/vms/{name}", json={"name": name, "networks": [{"mode": "static", "address": f"{ip}/24",
                                                                 "gateway": "10.0.0.1"}]})
    assert r.status_code == 200, r.text


def save(c, *hosts, cid="npm"):
    r = c.put(f"/api/integrations/{cid}", json=npm(cid, list(hosts)))
    assert r.status_code == 200, r.text
    return r.json()


def in_job(c, job="proxy-hosts"):
    """The proxy hosts the steps of a job want."""
    return [s["options"] for st in c.get(f"/api/job-defs/{job}").json()["job"]["stages"] for s in st["steps"]]


def items(c, cid="npm"):
    return {i["key"]: i for i in c.get(f"/api/integrations/{cid}/proxy").json()["report"]["items"]}


def writes(fake):
    return [r for r in fake.requests if r[0] != "GET" and r[1] != "/api/tokens"]


def provider(fake, **over):
    return instantiate(Integration(**npm(**over)), fake.password, transport=fake.transport())


# --- the provider ---------------------------------------------------------------------------------------
def test_type_and_connection_test(px):
    c = px
    types = {t["type"]: t for t in c.get("/api/integrations/types").json()}
    t = types["npm"]
    assert t["capabilities"] == ["proxy"] and t["needs_username"] and "2.9" in t["products"]
    assert "proxy_hosts" in t["config_schema"]["properties"]
    out = save(c)
    assert out["capabilities"] == ["proxy"] and out["label"] == "Nginx Proxy Manager"
    assert capabilities_of(c.main.store, "npm") == frozenset({"proxy"})
    r = c.post("/api/integrations/npm/test").json()
    assert r == {"ok": True, "message": "Nginx Proxy Manager 2.17.1 reachable, 0 proxy host(s)", "kind": None,
                 "checked": r["checked"]}
    # NPM logs in with an e-mail address: a connection without one is refused when it is saved
    bad = npm()
    bad["credentials"] = {"secret": "npm/password"}
    assert c.put("/api/integrations/npm", json=bad).status_code == 422
    # wrong password: a readable auth error without the password
    c.fake.password = "another-password"
    r = c.post("/api/integrations/npm/test").json()
    assert r["ok"] is False and r["kind"] == "auth" and "refused" in r["message"] and PW not in r["message"]
    c.fake.password = PW
    c.fake.two_factor = True
    r = c.post("/api/integrations/npm/test").json()
    assert r["kind"] == "auth" and "two-factor" in r["message"]
    c.fake.two_factor = False
    c.fake.permissions["proxy_hosts"] = "hidden"
    r = c.post("/api/integrations/npm/test").json()
    assert r["kind"] == "permission" and "reading the proxy hosts" in r["message"]


def test_login_once_and_again_when_the_token_expires():
    fake = FakeNPM()
    with provider(fake) as p:
        assert p.list_hosts() == [] and p.list_certificates() == [] and fake.logins == 1
        # NPM forgets the token (restart, new keys): one new login, then the call succeeds
        fake.tokens.clear()
        assert p.list_hosts() == [] and fake.logins == 2
        # a token that is about to run out is renewed before the call
        p._token_expires = time.time() + 5
        p.list_hosts()
        assert fake.logins == 3
    # a token that keeps being refused is an auth error, not a loop
    fake2 = FakeNPM()
    fake2.token_ttl = -10
    with provider(fake2) as p, pytest.raises(IntegrationError) as e:
        p.list_hosts()
    assert e.value.kind == "auth" and fake2.logins == 2


def test_error_mapping():
    fake = FakeNPM()
    with provider(fake) as p:
        fake.fail[("GET", "/api/nginx/proxy-hosts")] = httpx.Response(500, json={"error": {
            "code": 500, "message": "Internal Error"}})
        with pytest.raises(IntegrationError) as e:
            p.list_hosts()
        assert e.value.kind == "http" and "Internal Error" in str(e.value) and "HTTP 500" in str(e.value)
        fake.fail[("GET", "/api/nginx/proxy-hosts")] = httpx.Response(200, text="<html>login</html>")
        with pytest.raises(IntegrationError) as e:
            p.list_hosts()
        assert "not JSON" in str(e.value)
        fake.fail[("GET", "/api/nginx/proxy-hosts")] = httpx.Response(302, headers={"location": "https://x.example/"})
        with pytest.raises(IntegrationError) as e:
            p.list_hosts()
        assert e.value.kind == "redirect"
        # something else answers at the address
        fake.fail[("GET", "/api/")] = httpx.Response(200, json={"hello": "world"})
        with pytest.raises(IntegrationError) as e:
            p.test()
        assert "not like the Nginx Proxy Manager API" in str(e.value)
    with instantiate(Integration(**npm()), None, transport=fake.transport()) as p, \
            pytest.raises(IntegrationError) as e:
        p.list_hosts()
    assert e.value.kind == "config"
    fake.raise_error = httpx.ConnectError("[Errno 111] Connection refused")
    with provider(fake) as p, pytest.raises(IntegrationError) as e:
        p.test()
    assert e.value.kind == "connect"


def test_host_spec_rules():
    ok = ProxyHostSpec(domains=["Git.Example.com.", "git.example.com"], forward_host="10.0.0.5", forward_port=3000)
    assert ok.domains == ["git.example.com"] and ok.key == "git.example.com" and ok.scheme == "http"
    assert ProxyHostSpec(domains=["*.example.com"], vm="web01", forward_port=80).vm == "web01"
    for bad in ({"forward_host": "10.0.0.5", "vm": "web01"}, {}, {"forward_host": "http://x"},
                {"forward_host": "x", "ssl_forced": True}, {"forward_host": "x", "certificate": "npm:"},
                {"forward_host": "x", "certificate": "Bad Name"},
                {"forward_host": "x", "certificate": "certs/web", "hsts": True},
                {"forward_host": "x", "unknown": 1}):
        with pytest.raises(ValueError):
            ProxyHostSpec(domains=["a.example.com"], forward_port=80, **bad)
    with pytest.raises(ValueError):
        ProxyHostSpec(domains=["not a domain"], forward_host="x", forward_port=80)
    spec = ProxyHostSpec(domains=["a.example.com"], forward_host="x", forward_port=80, certificate="certs/web",
                         ssl_forced=True, hsts=True, hsts_subdomains=True)
    assert spec.store_certificate == "certs/web"
    assert ProxyHostSpec(domains=["a.example.com"], forward_host="x", forward_port=80,
                         certificate="npm:12").store_certificate is None
    # a domain belongs to one proxy host
    with pytest.raises(ValueError, match="more than one"):
        ProxyConfig(proxy_hosts=[host("a.example.com", "b.example.com"), host("b.example.com")])
    with pytest.raises(ValueError, match="twice"):
        ProxyConfig(proxy_hosts=[host("a.example.com"), host("a.example.com")])


# --- check and apply --------------------------------------------------------------------------------------
def test_check_then_apply_is_idempotent(px):
    c = px
    _vm(c, "web01", "10.0.0.5")
    save(c, host("git.example.com", "www.git.example.com", vm="web01", forward_port=3000, websockets=True),
         host("nas.example.com", forward_host="nas.lab.example", scheme="https", forward_port=5001,
              block_exploits=True))
    got = c.get("/api/integrations/npm/proxy").json()
    assert [(d["key"], d["address"]) for d in got["desired"]] == [
        ("git.example.com,www.git.example.com", "10.0.0.5"), ("nas.example.com", "nas.lab.example")]
    assert got["report"] is None
    # the check shows what is missing, changes nothing, and succeeds
    j = run(c, "proxy-check")
    assert j["status"] == "succeeded", j["log"]
    assert c.fake.hosts == {} and writes(c.fake) == []
    assert any("git.example.com,www.git.example.com → http://10.0.0.5:3000: missing" in line for line in j["log"])
    ev = next(e for e in j["events"] if e["type"] == "proxy")
    assert ev["integration"] == "npm" and ev["counts"]["create"] == 2 and ev["ok"]
    assert {i["status"] for i in items(c).values()} == {"create"}
    # the apply creates them, marks them and remembers that they are Proxer's
    j = run(c, "proxy-apply", "npm")
    assert j["status"] == "succeeded", j["log"]
    git_host = c.fake.host_by_domain("git.example.com")
    assert git_host["forward_host"] == "10.0.0.5" and git_host["forward_port"] == 3000
    assert git_host["allow_websocket_upgrade"] is True and git_host["meta"]["proxer"] == MARKER
    nas = c.fake.host_by_domain("nas.example.com")
    assert (nas["forward_scheme"], nas["forward_host"], nas["block_exploits"]) == ("https", "nas.lab.example", True)
    got = c.get("/api/integrations/npm/proxy").json()
    assert got["report"]["counts"]["ok"] == 2 and got["report"]["changed"] == 2
    assert [o["domains"] for o in got["owned"]] == [["git.example.com", "www.git.example.com"], ["nas.example.com"]]
    listed = c.get("/api/integrations").json()["integrations"][0]
    assert listed["proxy_counts"]["ok"] == 2 and listed["status"]["ok"]
    # again: nothing is written, nothing is duplicated
    before = len(writes(c.fake))
    j = run(c, "proxy-apply")
    assert j["status"] == "succeeded" and len(writes(c.fake)) == before and len(c.fake.hosts) == 2
    assert "integrations.json" not in git(c.ws, "ls-files")


def test_update_rename_disable_delete_and_foreign_hosts_stay(px):
    c = px
    c.fake.add_host(["printer.example.com"], "10.0.0.99", 631, locations=[{"path": "/x", "forward_scheme": "http",
                                                                           "forward_host": "a", "forward_port": 1}])
    save(c, host("a.example.com"), host("b.example.com"))
    assert run(c, "proxy-apply")["status"] == "succeeded"
    a_id = c.fake.host_by_domain("a.example.com")["id"]
    # another port, another domain on the same host (a rename, not delete + create), disabled; b is dropped
    save(c, host("a.example.com", "www.a.example.com", forward_port=9000, enabled=False))
    j = run(c, "proxy-check")
    it = items(c)
    a = it["a.example.com,www.a.example.com"]
    assert a["status"] == "update" and a["id"] == a_id and a["owned"]
    assert {ch["field"] for ch in a["changes"]} == {"domains", "forward_port", "enabled"}
    assert it["b.example.com"]["status"] == "delete" and it["printer.example.com"]["status"] == "foreign"
    assert it["printer.example.com"]["unmapped"] == ["custom locations (/x)"]
    assert j["status"] == "succeeded" and len(c.fake.hosts) == 3
    mark = len(c.fake.requests)
    assert run(c, "proxy-apply")["status"] == "succeeded"
    h = c.fake.hosts[a_id]
    assert sorted(h["domain_names"]) == ["a.example.com", "www.a.example.com"] and h["forward_port"] == 9000
    assert h["enabled"] is False and ("POST", f"/api/nginx/proxy-hosts/{a_id}/disable") in c.fake.requests[mark:]
    assert c.fake.host_by_domain("b.example.com") is None
    printer = c.fake.host_by_domain("printer.example.com")
    assert printer["forward_port"] == 631 and len(printer["locations"]) == 1 and "proxer" not in printer["meta"]
    # --keep (delete = false) leaves what is no longer wanted
    save(c)
    assert run(c, "proxy-apply", "npm", delete=False)["status"] == "succeeded"
    assert a_id in c.fake.hosts
    assert run(c, "proxy-apply", "npm")["status"] == "succeeded"
    assert list(c.fake.hosts.values()) == [printer]


def test_conflict_is_left_alone_and_can_be_taken_over(px):
    c = px
    theirs = c.fake.add_host(["app.example.com"], "10.0.0.50", 80)
    same = c.fake.add_host(["same.example.com"], "10.0.0.20", 8080)
    c.fake.add_host(["old.example.com", "legacy.example.com"], "10.0.0.51", 80)
    save(c, host("app.example.com"), host("same.example.com"), host("old.example.com", "new.example.com"))
    j = run(c, "proxy-apply")
    assert j["status"] == "succeeded", j["log"]
    it = items(c)
    assert it["app.example.com"]["status"] == "conflict" and not it["app.example.com"]["owned"]
    assert {ch["field"]: (ch["have"], ch["want"]) for ch in it["app.example.com"]["changes"]} == {
        "forward_host": ("10.0.0.50", "10.0.0.20"), "forward_port": (80, 8080)}
    # identical and foreign: fine as it is, and it stays foreign
    assert it["same.example.com"]["status"] == "ok" and not it["same.example.com"]["owned"]
    assert "proxer" not in same["meta"]
    # a foreign host holds one of the wanted domains
    part = it["new.example.com,old.example.com"]
    assert part["status"] == "conflict" and "old.example.com belongs to the proxy host" in part["note"]
    assert theirs["forward_host"] == "10.0.0.50" and len(c.fake.hosts) == 3 and writes(c.fake) == []
    assert any("conflict" in line and "app.example.com" in line for line in j["log"])
    # take-over: only with the domains the host has now
    r = c.post("/api/integrations/npm/proxy/adopt", json={"host_id": theirs["id"], "domains": ["other.example.com"]})
    assert r.status_code == 409
    r = c.post("/api/integrations/npm/proxy/adopt", json={"host_id": same["id"] + 50, "domains": ["x.example.com"]})
    assert r.status_code == 409
    r = c.post("/api/integrations/npm/proxy/adopt", json={"host_id": theirs["id"], "domains": ["app.example.com"]})
    assert r.status_code == 200, r.text
    assert {i["key"]: i["status"] for i in r.json()["report"]["items"]}["app.example.com"] == "update"
    assert theirs["forward_host"] == "10.0.0.50"  # nothing changed yet
    assert run(c, "proxy-apply")["status"] == "succeeded"
    assert (theirs["forward_host"], theirs["forward_port"], theirs["meta"]["proxer"]) == ("10.0.0.20", 8080, MARKER)
    # a host nobody wants cannot be taken over
    c.fake.add_host(["stray.example.com"])
    stray = c.fake.host_by_domain("stray.example.com")
    r = c.post("/api/integrations/npm/proxy/adopt", json={"host_id": stray["id"], "domains": ["stray.example.com"]})
    assert r.status_code == 422


def test_marker_restores_ownership_and_ids_alone_do_not(px):
    c = px
    save(c, host("a.example.com"))
    run(c, "proxy-apply")
    hid = c.fake.host_by_domain("a.example.com")["id"]
    # the state is lost: the marker still says the host is Proxer's
    c.main.store.update_integration_state("npm", proxy_hosts=[])
    save(c, host("a.example.com", forward_port=9001))
    assert run(c, "proxy-apply")["status"] == "succeeded" and c.fake.hosts[hid]["forward_port"] == 9001
    # NPM was set up anew: the id from the state now is somebody else's host. It is not Proxer's.
    c.fake.hosts[hid] = {**c.fake.hosts[hid], "domain_names": ["someone.example.com"], "meta": {}}
    save(c)
    assert run(c, "proxy-apply")["status"] == "succeeded"
    assert c.fake.hosts[hid]["domain_names"] == ["someone.example.com"]


def test_errors_stay_per_host(px):
    c = px
    c.fake.access_lists = {3: "staff"}
    c.fake.add_cert("*.example.com", domains=["*.example.com"])
    save(c, host("ok.example.com", access_list="staff", certificate="npm:*.example.com", ssl_forced=True),
         host("novm.example.com", vm="ghost"), host("noacl.example.com", access_list="nobody"),
         host("nocert.example.com", certificate="npm:99"), host("taken.example.com"))
    # the proxy refuses one create: the others still happen
    real = c.fake.handle

    def handle(request):
        if request.method == "POST" and request.url.path == "/api/nginx/proxy-hosts" \
                and b"taken.example.com" in request.content:
            return httpx.Response(400, json={"error": {"code": 400, "message": "taken.example.com is already in use"}})
        return real(request)
    c.fake.handle = handle
    j = run(c, "proxy-apply")
    assert j["status"] == "failed"
    ok = c.fake.host_by_domain("ok.example.com")
    assert (ok["access_list_id"], ok["certificate_id"], ok["ssl_forced"]) == (3, 1, True)
    it = items(c)
    assert it["ok.example.com"]["status"] == "ok"
    assert it["novm.example.com"]["status"] == "error" and "no machine 'ghost'" in it["novm.example.com"]["note"]
    assert "no access list named 'nobody'" in it["noacl.example.com"]["note"]
    assert "no certificate with the id 99" in it["nocert.example.com"]["note"]
    assert it["taken.example.com"]["status"] == "create"
    assert any("taken.example.com is already in use" in line for line in j["log"])
    got = c.get("/api/integrations/npm").json()
    assert got["status"]["ok"] is False and got["proxy_counts"]["error"] == 3
    # an unreachable proxy is the connection's error, and the run fails
    c.fake.raise_error = httpx.ConnectError("[Errno 111] Connection refused")
    j = run(c, "proxy-check")
    assert j["status"] == "failed" and "refused the connection" in c.get("/api/integrations/npm/proxy").json()[
        "report"]["error"]
    c.fake.raise_error = None
    # a wanted host that cannot be worked out is never removed as "no longer wanted"
    c.fake.handle = real
    _vm(c, "web01", "10.0.0.5")
    save(c, host("ok.example.com", vm="web01"))
    assert run(c, "proxy-apply")["status"] == "succeeded"
    save(c, host("ok.example.com", vm="ghost"))
    assert run(c, "proxy-apply")["status"] == "failed" and c.fake.host_by_domain("ok.example.com") is not None
    assert run(c, "proxy-check", "nope")["status"] == "failed"


# --- certificates from the secret store ---------------------------------------------------------------
def test_store_certificate_upload_renewal_and_cleanup(px, caplog):
    c = px
    caplog.set_level(logging.DEBUG)
    pem, key = make_cert()
    put_cert(c, "certs/web", pem, key)
    tls = {"certificate": "certs/web", "ssl_forced": True, "http2": True, "hsts": True}
    save(c, host("web.example.com", **tls), host("shop.example.com", **tls), host("plain.example.com"))
    assert {"kind": "integration", "id": "npm", "generate": False} in c.get("/api/secrets/usage").json()["certs/web"]
    # check: announces the upload, uploads nothing
    j = run(c, "proxy-check")
    assert j["status"] == "succeeded" and c.fake.certs == {}
    report = c.get("/api/integrations/npm/proxy").json()["report"]
    assert [(x["secret"], x["status"]) for x in report["certificates"]] == [("certs/web", "upload")]
    # apply: one custom certificate named after the secret, both hosts use it
    j1 = run(c, "proxy-apply")
    assert j1["status"] == "succeeded", j1["log"]
    assert [(x["id"], x["provider"], x["nice_name"]) for x in c.fake.certs.values()] == [
        (1, "other", "proxer:certs/web")]
    assert c.fake.files[1]["certificate"].strip() == pem.strip()
    assert c.fake.files[1]["certificate_key"].strip() == key.strip()
    web = c.fake.host_by_domain("web.example.com")
    assert (web["certificate_id"], web["ssl_forced"], web["http2_support"], web["hsts_enabled"]) == (
        1, True, True, True)
    assert c.fake.host_by_domain("shop.example.com")["certificate_id"] == 1
    assert c.fake.host_by_domain("plain.example.com")["certificate_id"] == 0
    known = c.get("/api/integrations/npm/proxy").json()["certificates"]["certs/web"]
    assert known["id"] == 1 and len(known["fingerprint"]) == 64
    # again: no second upload
    n = len(writes(c.fake))
    assert run(c, "proxy-apply")["status"] == "succeeded" and len(writes(c.fake)) == n and len(c.fake.certs) == 1
    # the store gets a renewed certificate: the check sees it, the apply replaces it everywhere
    pem2, key2 = make_cert(days=180)
    put_cert(c, "certs/web", pem2, key2)
    j = run(c, "proxy-check")
    report = c.get("/api/integrations/npm/proxy").json()["report"]
    assert report["certificates"][0]["status"] == "replace" and report["counts"]["update"] == 2
    assert any("newer one" in line for line in j["log"]) and len(c.fake.certs) == 1
    j2 = run(c, "proxy-apply")
    assert j2["status"] == "succeeded", j2["log"]
    assert list(c.fake.certs) == [2] and c.fake.certs[2]["nice_name"] == "proxer:certs/web"
    assert c.fake.files[2]["certificate_key"].strip() == key2.strip()
    assert {h["certificate_id"] for h in c.fake.hosts.values()} == {0, 2}
    assert any("removed: superseded" in line for line in j2["log"])
    assert c.get("/api/integrations/npm/proxy").json()["certificates"]["certs/web"]["id"] == 2
    n = len(writes(c.fake))
    assert run(c, "proxy-apply")["status"] == "succeeded" and len(writes(c.fake)) == n
    # the private keys are in no log, no run, no event, no state and no report
    everything = caplog.text + json.dumps([j1, j2]) + (c.ws / ".proxer" / "integrations.json").read_text() \
        + json.dumps(c.get("/api/integrations/npm/proxy").json()) + git(c.ws, "log", "-p")
    for secret in (key, key2):
        body = "".join(secret.strip().splitlines()[1:-1])
        assert body[:40] not in everything.replace("\\n", "").replace("\n", "")
    assert "PRIVATE KEY" not in everything and PW not in everything
    # no host wants the certificate any more: Proxer's upload goes, others stay
    c.fake.add_cert("manual", provider="other")
    save(c, host("web.example.com"), host("shop.example.com"), host("plain.example.com"))
    assert run(c, "proxy-apply")["status"] == "succeeded"
    assert [x["nice_name"] for x in c.fake.certs.values()] == ["manual"]
    assert c.get("/api/integrations/npm/proxy").json()["certificates"] == {}


def test_certificate_recognised_without_state_and_kept_while_in_use(px):
    c = px
    pem, key = make_cert()
    put_cert(c, "certs/web", pem, key)
    save(c, host("web.example.com", certificate="certs/web"))
    assert run(c, "proxy-apply")["status"] == "succeeded"
    # the state is lost: the upload is recognised by its name and expiry, not uploaded again
    c.main.store.update_integration_state("npm", proxy_certs={})
    assert run(c, "proxy-apply")["status"] == "succeeded" and list(c.fake.certs) == [1]
    assert c.get("/api/integrations/npm/proxy").json()["certificates"]["certs/web"]["id"] == 1
    # a foreign host uses Proxer's upload too: after a renewal the old one stays for it
    other = c.fake.add_host(["other.example.com"], certificate_id=1)
    pem2, key2 = make_cert(days=30)
    put_cert(c, "certs/web", pem2, key2)
    j = run(c, "proxy-apply")
    assert j["status"] == "succeeded", j["log"]
    assert sorted(c.fake.certs) == [1, 2] and other["certificate_id"] == 1
    assert c.fake.host_by_domain("web.example.com")["certificate_id"] == 2
    # once nothing uses it, the next apply removes it
    other["certificate_id"] = 0
    j = run(c, "proxy-check")
    certs = c.get("/api/integrations/npm/proxy").json()["report"]["certificates"]
    assert [(x["status"], x["id"]) for x in certs] == [("ok", 2), ("remove", 1)]
    assert run(c, "proxy-apply")["status"] == "succeeded" and list(c.fake.certs) == [2]


def test_certificate_problems_are_errors_of_their_hosts(px, caplog):
    c = px
    caplog.set_level(logging.DEBUG)
    pem, key = make_cert()
    _, other_key = make_cert()
    put_cert(c, "certs/web", pem, key)
    c.post("/api/secrets", json={"name": "certs/nokey", "kind": "certificate", "value": pem})
    c.post("/api/secrets", json={"name": "certs/mismatch", "kind": "certificate", "value": pem,
                                 "fields": {"private_key": other_key}})
    # references are checked when the connection is saved
    r = c.put("/api/integrations/npm", json=npm(hosts=[host("a.example.com", certificate="certs/none")]))
    assert r.status_code == 422 and "no certificate named 'certs/none'" in r.json()["detail"]
    r = c.put("/api/integrations/npm", json=npm(hosts=[host("a.example.com", certificate="npm/password")]))
    assert r.status_code == 422 and "not a certificate" in r.json()["detail"]
    save(c, host("good.example.com", certificate="certs/web"), host("nokey.example.com", certificate="certs/nokey"),
         host("mismatch.example.com", certificate="certs/mismatch"))
    j = run(c, "proxy-apply")
    assert j["status"] == "failed"
    it = items(c)
    assert it["good.example.com"]["status"] == "ok"
    assert "no private key" in it["nokey.example.com"]["note"]
    assert "does not belong to its certificate" in it["mismatch.example.com"]["note"]
    assert len(c.fake.certs) == 1 and len(c.fake.hosts) == 1
    # NPM refuses an upload: no empty certificate is left behind, the host is not created without it
    pem2, key2 = make_cert()
    put_cert(c, "certs/new", pem2, key2)
    save(c, host("good.example.com", certificate="certs/web"), host("new.example.com", certificate="certs/new"))
    c.fake.fail[("POST", "/api/nginx/certificates/2/upload")] = httpx.Response(400, json={
        "error": {"code": 400, "message": "Certificate is not valid"},
        "debug": {"stack": [f"leaked {key2}"]}})
    j = run(c, "proxy-apply")
    assert j["status"] == "failed" and list(c.fake.certs) == [1] and len(c.fake.hosts) == 1
    assert any("Certificate is not valid" in line for line in j["log"])
    assert "PRIVATE KEY" not in json.dumps(j) + caplog.text
    # a certificate in an environment jobs may not use
    assert c.post("/api/secret-envs", json={"id": "people", "name": "People", "jobs": False}).status_code == 200
    c.post("/api/secrets", json={"name": "people/cert", "kind": "certificate", "value": pem,
                                 "fields": {"private_key": key}, "env": "people"})
    r = c.put("/api/integrations/npm", json=npm(hosts=[host("a.example.com", certificate="people/cert")]))
    assert r.status_code == 422 and "jobs may not use" in r.json()["detail"]


def test_certificate_rights(px):
    c = px
    pem, key = make_cert()
    put_cert(c, "certs/web", pem, key)
    save(c, host("a.example.com"))
    c.post("/api/users", json={"name": "alice", "password": "alice-password", "role": "operator"})
    with TestClient(c.main.app) as alice:
        login = {"username": "alice", "password": "alice-password"}
        assert alice.post("/api/auth/login", json=login).status_code == 200
        # no read access to the certificate: she cannot make the proxy connection upload it
        r = alice.put("/api/integrations/npm", json=npm(hosts=[host("a.example.com", certificate="certs/web")]))
        assert r.status_code == 403
        assert alice.put("/api/integrations/npm", json=npm(hosts=[host("a.example.com", forward_port=81)])
                         ).status_code == 200
        # a certificate the connection already uses stays, as long as the TLS rules of the connection do
        tls = {"endpoint": "https://npm.lab.example"}
        hosts = [host("a.example.com", certificate="certs/web")]
        assert c.put("/api/integrations/npm", json=npm(hosts=hosts, **tls)).status_code == 200
        path = c.ws / "integrations" / "npm.yaml"
        before = path.read_text()
        other_ca, _ = make_cert("ca.example.com")
        for change in ({"tls": {"verify": False}}, {"tls": {"ca": other_ca}}):
            r = alice.put("/api/integrations/npm", json=npm(hosts=hosts, **tls, **change))
            assert r.status_code == 403 and path.read_text() == before
        assert alice.put("/api/integrations/npm", json=npm(hosts=hosts, **tls, name="Edge proxy")).status_code == 200
        assert "Edge proxy" in path.read_text()
    # read-only accounts see the saved check, but cannot make Proxer log in at the proxy
    tok = c.main.tokens.create("ro", scope="read")
    h = {"Authorization": f"Bearer {tok}"}
    anon = TestClient(c.main.app)
    assert anon.get("/api/integrations/npm/proxy", headers=h).status_code == 200
    assert anon.get("/api/integrations/npm/proxy/options", headers=h).status_code == 403
    assert anon.get("/api/integrations/npm/proxy/import", headers=h).status_code == 403
    assert anon.post("/api/integrations/npm/proxy/adopt", headers=h,
                     json={"host_id": 1, "domains": ["a.example.com"]}).status_code == 403


def test_options_for_the_editor(px):
    c = px
    c.fake.access_lists = {1: "staff", 2: "family"}
    c.fake.add_cert("*.example.com", domains=["*.example.com"])
    pem, key = make_cert()
    put_cert(c, "certs/web", pem, key)
    save(c, host("web.example.com", certificate="certs/web"))
    run(c, "proxy-apply")
    got = c.get("/api/integrations/npm/proxy/options").json()
    assert got["access_lists"] == ["family", "staff"]
    assert [(x["name"], x["custom"], x["ref"], x["secret"]) for x in got["certificates"]] == [
        ("*.example.com", False, "npm:1", None), ("proxer:certs/web", True, "npm:2", "certs/web")]
    assert "key" not in json.dumps(got).lower()
    # not for connections of another kind, and a broken proxy is a 502 with the reason
    assert c.get("/api/integrations/nope/proxy").status_code == 404
    c.fake.raise_error = httpx.ConnectError("[Errno 111] Connection refused")
    r = c.get("/api/integrations/npm/proxy/options")
    assert r.status_code == 502 and "refused the connection" in r.json()["detail"]


# --- import ---------------------------------------------------------------------------------------------
def test_import_preview_confirm_and_reimport(px):
    c = px
    f = c.fake
    f.access_lists = {4: "staff"}
    le = f.add_cert("git.example.com", domains=["git.example.com"])
    git_host = f.add_host(["git.example.com"], "10.0.0.5", 3000, certificate_id=le["id"], ssl_forced=True,
                          http2_support=True, hsts_enabled=True, allow_websocket_upgrade=True, access_list_id=4,
                          advanced_config="client_max_body_size 1g;")
    wiki = f.add_host(["wiki.example.com", "docs.example.com"], "wiki.lab.example", 8080, enabled=False,
                      block_exploits=True, trust_forwarded_proto=True,
                      locations=[{"path": "/api", "forward_scheme": "http", "forward_host": "x", "forward_port": 1}])
    hidden = f.add_host(["hidden.example.com"], "10.0.0.7", 80, access_list_id=9, certificate_id=77)
    odd = f.add_host(["odd.example.com"], "10.0.0.8/path", 80)
    f.others["redirection-hosts"] = [{"id": 1, "domain_names": ["old.example.com"]}]
    f.others["streams"] = [{"id": 1, "incoming_port": 2222}]
    save(c, host("docs.example.com", "manual.example.com"))
    # candidates: every proxy host and what an import would do; other host kinds are named as left out
    got = c.get("/api/integrations/npm/proxy/import").json()
    assert {h["key"]: h["action"] for h in got["hosts"]} == {
        "git.example.com": "add", "docs.example.com,wiki.example.com": "conflict",
        "hidden.example.com": "conflict", "odd.example.com": "conflict"}
    assert got["not_imported"] == [{"kind": "redirection host", "id": 1, "domains": ["old.example.com"]},
                                   {"kind": "stream", "id": 1, "domains": ["port 2222"]}]
    # preview: the mapped entry, what cannot be mapped, conflicts
    ids = [git_host["id"], wiki["id"], hidden["id"], odd["id"]]
    pre = {h["id"]: h for h in c.post("/api/integrations/npm/proxy/import/preview", json={"host_ids": ids + [999]}
                                      ).json()["hosts"]}
    assert pre[git_host["id"]]["host"] == {
        "domains": ["git.example.com"], "scheme": "http", "forward_host": "10.0.0.5", "forward_port": 3000,
        "certificate": f"npm:{le['id']}", "ssl_forced": True, "http2": True, "hsts": True, "hsts_subdomains": False,
        "block_exploits": False, "websockets": True, "caching": False, "access_list": "staff",
        "advanced_config": "client_max_body_size 1g;", "enabled": True}
    assert pre[git_host["id"]]["conflicts"] == [] and pre[git_host["id"]]["unmapped"] == []
    assert pre[wiki["id"]]["unmapped"] == ["custom locations (/api)", "trust forwarded proto"]
    assert pre[wiki["id"]]["conflicts"] == ["docs.example.com is already in the proxy host "
                                            "docs.example.com,manual.example.com of the desired state"]
    assert len(pre[hidden["id"]]["conflicts"]) == 2 and "not visible" in pre[hidden["id"]]["conflicts"][0]
    assert "cannot be written" in pre[odd["id"]]["conflicts"][0]
    assert "no proxy host with the id 999" in pre[999]["conflicts"][0]
    assert writes(f) == []
    # confirm: all or nothing
    assert c.post("/api/integrations/npm/proxy/import", json={"host_ids": ids}).status_code == 400
    r = c.post("/api/integrations/npm/proxy/import", json={"host_ids": ids, "confirm": True})
    assert r.status_code == 409 and len(r.json()["hosts"]) == 4
    assert len(c.get("/api/integrations/npm").json()["config"]["proxy_hosts"]) == 1
    # without the conflicting entry in the desired state the wiki host can come too
    save(c)
    r = c.post("/api/integrations/npm/proxy/import", json={"host_ids": [git_host["id"], wiki["id"]], "confirm": True})
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == ["git.example.com", "docs.example.com,wiki.example.com"]
    assert not c.get("/api/integrations/npm").json()["config"]["proxy_hosts"]
    cfg = in_job(c)
    assert [h["domains"] for h in cfg] == [["git.example.com"], ["wiki.example.com", "docs.example.com"]]
    assert cfg[1]["enabled"] is False and cfg[1]["block_exploits"] is True
    assert "import 2 proxy host(s) of connection npm" in git(c.ws, "log", "--oneline", "-1")
    assert "wiki.lab.example" in (c.ws / "jobs" / "proxy-hosts.yaml").read_text()
    owned = c.get("/api/integrations/npm/proxy").json()["owned"]
    assert [o["id"] for o in owned] == [git_host["id"], wiki["id"]]
    assert writes(f) == []  # nothing changed on the proxy
    # an apply after the import finds everything as wanted and writes nothing; what was not mapped stays
    j = run(c, "proxy-apply")
    assert j["status"] == "succeeded", j["log"]
    assert writes(f) == [] and len(wiki["locations"]) == 1 and wiki["trust_forwarded_proto"] is True
    it = items(c)
    assert it["git.example.com"]["status"] == "ok" and it["git.example.com"]["owned"]
    assert it["hidden.example.com"]["status"] == "foreign"
    # import again: mapped onto the same entries, no duplicates; a change on the proxy is shown and taken
    commits = git(c.ws, "rev-list", "--count", "HEAD")
    r = c.post("/api/integrations/npm/proxy/import", json={"host_ids": [git_host["id"], wiki["id"]], "confirm": True})
    assert r.status_code == 200 and [h["action"] for h in r.json()["hosts"]] == ["same", "same"]
    assert git(c.ws, "rev-list", "--count", "HEAD") == commits
    git_host["forward_port"] = 3001
    got = {h["key"]: h for h in c.get("/api/integrations/npm/proxy/import").json()["hosts"]}
    assert got["git.example.com"]["action"] == "update" and got["git.example.com"]["owned"]
    assert got["git.example.com"]["current"]["forward_port"] == 3000
    r = c.post("/api/integrations/npm/proxy/import", json={"host_ids": [git_host["id"]], "confirm": True})
    cfg = in_job(c)
    assert len(cfg) == 2 and cfg[0]["forward_port"] == 3001
    # imported hosts are Proxer's now: a change in the desired state is applied to them
    cfg[0]["forward_port"] = 3002
    jd = c.get("/api/job-defs/proxy-hosts").json()["job"]
    jd["stages"][0]["steps"][0]["options"] = cfg[0]
    assert c.put("/api/job-defs/proxy-hosts", json=jd).status_code == 200
    assert run(c, "proxy-apply")["status"] == "succeeded" and git_host["forward_port"] == 3002
    assert git_host["meta"]["proxer"] == MARKER and git_host["certificate_id"] == le["id"]


def test_import_keeps_machine_links_and_store_certificates(px):
    c = px
    _vm(c, "web01", "10.0.0.5")
    pem, key = make_cert()
    put_cert(c, "certs/web", pem, key)
    save(c, host("web.example.com", vm="web01", certificate="certs/web", ssl_forced=True))
    assert run(c, "proxy-apply")["status"] == "succeeded"
    hid = c.fake.host_by_domain("web.example.com")["id"]
    pre = c.post("/api/integrations/npm/proxy/import/preview", json={"host_ids": [hid]}).json()["hosts"][0]
    # the target still is the machine and the certificate still is the store's: the entry stays as it is
    assert pre["action"] == "same" and pre["host"]["vm"] == "web01" and pre["host"]["certificate"] == "certs/web"
    assert "forward_host" not in pre["host"]
    # somebody pointed the host elsewhere in NPM: the import shows a literal target
    c.fake.hosts[hid]["forward_host"] = "10.0.0.77"
    pre = c.post("/api/integrations/npm/proxy/import/preview", json={"host_ids": [hid]}).json()["hosts"][0]
    assert pre["action"] == "update" and pre["host"]["forward_host"] == "10.0.0.77" and "vm" not in pre["host"]


# --- jobs, CLI, MCP ---------------------------------------------------------------------------------------
def test_job_definition_cli_and_mcp(px, monkeypatch, capsys):
    c = px
    pem, key = make_cert()
    put_cert(c, "certs/web", pem, key)
    save(c, host("web.example.com", certificate="certs/web"))
    jd = {"id": "proxy", "stages": [{"name": "proxy", "steps": [
        {"name": "check", "action": "proxy-check"},
        {"name": "apply", "action": "proxy-apply", "target": "npm", "options": {"delete": False}}]}]}
    assert c.put("/api/job-defs/proxy", json=jd).status_code == 200
    bad = json.loads(json.dumps(jd))
    bad["stages"][0]["steps"][1]["target"] = "nope"
    assert c.put("/api/job-defs/proxy", json=bad).status_code == 422
    with pytest.raises(ValueError):
        JobDef(id="x", stages=[{"name": "s", "steps": [{"name": "a", "action": "proxy-apply",
                                                        "options": {"force": True}}]}])

    def run_def():
        jid = c.post("/api/job-defs/proxy/run").json()["id"]
        for _ in range(400):
            j = c.get(f"/api/jobs/{jid}").json()
            if j["status"] in ("succeeded", "failed"):
                return j
            time.sleep(0.05)
        raise AssertionError("run did not finish")

    j = run_def()
    assert j["status"] == "succeeded", j["log"]
    assert c.fake.host_by_domain("web.example.com")["certificate_id"] == 1
    assert j["pipeline"]["stages"][0]["steps"][1]["hosts"] == ["npm"]
    # what a rollout hook of a renewed certificate starts: the same job definition picks the new one up
    pem2, key2 = make_cert(days=200)
    put_cert(c, "certs/web", pem2, key2)
    j = run_def()
    assert j["status"] == "succeeded", j["log"]
    assert c.fake.host_by_domain("web.example.com")["certificate_id"] == 2
    assert c.fake.files[2]["certificate"].strip() == pem2.strip()
    assert sorted(c.fake.certs) == [1, 2]  # delete: false keeps the superseded upload
    # a connection a job uses cannot be removed
    assert c.delete("/api/integrations/npm").status_code == 409
    # CLI
    from proxer import cli
    monkeypatch.setattr(cli, "_cli_token", lambda: "t")
    monkeypatch.setattr(cli, "_http_client", lambda url, token: c)
    assert cli.main(["proxy", "check", "npm"]) == 0
    assert "1 as wanted" in capsys.readouterr().out
    assert cli.main(["proxy", "apply"]) == 0 and sorted(c.fake.certs) == [2]
    # MCP
    tok = c.main.tokens.create("mcp", scope="write")
    h = {"Authorization": f"Bearer {tok}"}

    def call(name, **args):
        r = TestClient(c.main.app).post("/api/mcp", headers=h, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
        return r.json()["result"]

    assert '"owned"' in call("get_proxy", id="npm")["content"][0]["text"]
    hid = c.fake.host_by_domain("web.example.com")["id"]
    assert '"same"' in call("preview_proxy_import", id="npm", host_ids=[hid])["content"][0]["text"]
    assert "web.example.com" in call("import_proxy_hosts", id="npm", host_ids=[hid])["content"][0]["text"]
    # dns actions do not run on a proxy connection and the other way round
    assert run(c, "dns-check", "npm")["status"] == "failed"
