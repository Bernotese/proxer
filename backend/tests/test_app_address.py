"""The address of an app: DNS record, proxy host and certificate, new or taken over, and their removal."""
from pathlib import Path

import httpx
import pytest
import yaml
from fakedns import FakeCloudflare
from fakenpm import FakeNPM
from test_api import env  # noqa: F401
from test_apps import APP, SET, _job, _write, c  # noqa: F401
from test_certificates import make_cert

from proxer import integrations
from proxer.engine import publish, servicechecks
from proxer.engine.appsets import load_set

NAME = "notes.example.com"
PUBLISH = yaml.safe_dump(yaml.safe_load(SET) | {"version": "2.0.0", "publish": {
    "port": "{{ values.port }}", "websockets": True, "max_upload_mb": 0, "timeout_seconds": 600}}).replace(
    "values.title | upper", "address.url")
ADDRESS = {"name": NAME, "dns": "cf", "proxy": "npm"}


@pytest.fixture
def px(c, monkeypatch):  # noqa: F811
    """The machine of test_apps with a DNS and a proxy connection, both fakes. ``c.answer``: what the app's name
    answers through the proxy, ``c.asked``: the checks of it."""
    c.answer, c.asked = {"status": "ok", "reason": "HTTP 200", "ms": 3}, []
    real = servicechecks.ask

    def ask(conn, check):
        if check["name"] != publish.ADDRESS_CHECK:
            return real(conn, check)
        c.asked.append(check)
        return dict(c.answer)

    monkeypatch.setattr(servicechecks, "ask", ask)
    c.npm, c.cf = FakeNPM(), FakeCloudflare()
    ways = {True: c.npm.transport(), False: c.cf.transport()}
    integrations.TEST_TRANSPORT = httpx.MockTransport(
        lambda r: ways[r.url.host == "10.0.0.2"].handle_request(r))
    for name, value in (("npm/password", c.npm.password), ("cf/token", c.cf.token)):
        assert c.post("/api/secrets", json={"name": name, "kind": "password", "value": value}).status_code == 200
    npm = {"id": "npm", "type": "npm", "endpoint": "http://10.0.0.2:81",
           "credentials": {"secret": "npm/password", "username": "proxer@lab.example"}}
    cf = {"id": "cf", "type": "cloudflare", "endpoint": "https://api.cloudflare.com/client/v4",
          "credentials": {"secret": "cf/token"}, "config": {"zone": "example.com"}}
    for x in (npm, cf):
        r = c.put(f"/api/integrations/{x['id']}", json=x)
        assert r.status_code == 200, r.text
    assert c.put("/api/app-sets/notes", json={"yaml": PUBLISH}).status_code == 200
    yield c
    integrations.TEST_TRANSPORT = None


def _app(**address):
    return APP | {"address": ADDRESS | address}


def _put(c, spec, new=False, **extra):  # noqa: F811
    r = c.request("POST" if new else "PUT", "/api/apps" if new else f"/api/apps/{spec['id']}",
                  json={"app": spec, **extra})
    assert r.status_code in (200, 201), r.text
    return r.json()


def _records(c):  # noqa: F811
    return {(r["name"], r["type"], r["content"]) for r in c.cf.records}


def test_format(tmp_path):
    bad = PUBLISH.replace("values.port", "values.nothing")
    assert any("values.nothing" in e for e in load_set(_write(tmp_path / "a/notes/2.0.0", bad)).errors)
    # without `publish` there is no address to speak of
    assert any("address.url" in e for e in load_set(_write(tmp_path / "b/notes/1.0.0", SET.replace(
        "values.title | upper", "address.url"))).errors)
    assert publish.covers(["*.example.com"], NAME) and publish.covers([NAME], NAME)
    assert not any(publish.covers(["*.example.com"], n) for n in ("a.b.example.com", "example.com"))


def test_set_up_change_and_remove(px):
    c = px  # noqa: F811
    p = c.post("/api/apps/preview", json=_app()).json()
    assert p["ok"], p["errors"]
    assert p["address"]["url"] == f"http://{NAME}" and p["address"]["conflicts"] == []
    assert (p["address"]["dns"]["status"], p["address"]["dns"]["want"]) == ("create", "10.0.0.2")
    assert (p["address"]["proxy"]["status"], p["address"]["proxy"]["target"]) == ("create", "http://10.0.0.5:8000")
    assert not c.cf.writes() and not c.npm.hosts

    # what others have on the connections, and what they still lack, is none of the app's business
    c.cf.records.append({"id": "1", "name": "old.example.com", "type": "A", "content": "10.0.0.77", "ttl": 1})
    c.npm.add_host(["old.example.com"])
    cf = c.get("/api/integrations/cf").json()
    keep = {k: cf[k] for k in ("id", "type", "endpoint", "credentials")}
    records = {"zone": "example.com", "records": [{"name": "later", "type": "A", "value": "10.0.0.8"}]}
    assert c.put("/api/integrations/cf", json=keep | {"config": records}).status_code == 200
    out = _put(c, _app(), new=True)
    assert out["url"] == f"http://{NAME}"
    j = _job(c, "app-install", "one")
    assert j["status"] == "succeeded", j["log"]
    assert _records(c) == {("old.example.com", "A", "10.0.0.77"), (NAME, "A", "10.0.0.2")}
    host = c.npm.host_by_domain(NAME)
    assert (host["forward_host"], host["forward_port"]) == ("10.0.0.5", 8000) and host["allow_websocket_upgrade"]
    assert "client_max_body_size 0m;" in host["advanced_config"] and "600s" in host["advanced_config"]
    assert (c.dir / "one").read_text().strip() == f"http://{NAME}"
    # it is a wanted entry of both connections now, so their own runs leave it
    assert ("app:one", NAME) in {(d["source"], d["name"]) for d in c.get("/api/integrations/cf").json()["desired"]}
    assert [d["app"] for d in c.get("/api/integrations/npm/proxy").json()["desired"]] == ["one"]

    def npm_writes():
        return [w for w in c.npm.writes() if w[1] != "/api/tokens"]

    before = c.cf.writes(), npm_writes()
    assert _job(c, "app-install", "one")["status"] == "succeeded"
    assert _job(c, "proxy-apply", "npm")["status"] == "succeeded"
    assert c.cf.writes() == before[0] and npm_writes() == before[1]
    assert c.delete("/api/integrations/cf").status_code == 409

    # another name: the old one goes, and only that
    p = c.put("/api/apps/one", json={"app": _app(name="n2.example.com")}).json()
    assert any(NAME in w for w in p["warnings"])
    assert _job(c, "app-install", "one")["status"] == "succeeded"
    assert _records(c) == {("old.example.com", "A", "10.0.0.77"), ("n2.example.com", "A", "10.0.0.2")}
    assert c.npm.host_by_domain(NAME) is None and c.npm.host_by_domain("n2.example.com")

    # a new address that cannot be set up leaves the old one in place
    c.npm.add_host(["taken.example.com"])
    _put(c, _app(name="taken.example.com"))
    j = _job(c, "app-install", "one")
    assert j["status"] == "failed" and c.npm.host_by_domain("n2.example.com"), j["log"]
    assert ("n2.example.com", "A", "10.0.0.2") in _records(c)
    _put(c, _app(name="n2.example.com"))
    assert _job(c, "app-install", "one")["status"] == "succeeded"
    assert "taken.example.com" not in {r[0] for r in _records(c)}
    del c.npm.hosts[max(c.npm.hosts)]

    # an app that does not work out keeps what it has
    app_file = c.ws / "apps/one.yaml"
    text = app_file.read_text()
    app_file.write_text("id: [")
    for action, conn in (("dns-apply", "cf"), ("proxy-apply", "npm")):
        _job(c, action, conn)
    assert c.npm.host_by_domain("n2.example.com") and ("n2.example.com", "A", "10.0.0.2") in _records(c)
    app_file.write_text(text)

    j = _job(c, "app-remove", "one")
    assert j["status"] == "succeeded", j["log"]
    assert {r[0] for r in _records(c)} == {"old.example.com", "later.example.com"}
    assert [h["domain_names"] for h in c.npm.hosts.values()] == [["old.example.com"]]
    assert c.main.store.app_places("one") == [] and not app_file.exists()


def test_without_a_proxy(px):
    c = px  # noqa: F811
    _put(c, _app(proxy=""), new=True)
    assert c.get("/api/apps/one").json()["url"] == f"http://{NAME}:8000"
    assert _job(c, "app-install", "one")["status"] == "succeeded"
    assert _records(c) == {(NAME, "A", "10.0.0.5")} and not c.npm.hosts
    _put(c, _app(target="home.example.net"))
    assert _job(c, "app-install", "one")["status"] == "succeeded"
    assert _records(c) == {(NAME, "CNAME", "home.example.net")}
    # no address at all
    _put(c, APP)
    assert c.get("/api/apps/one").json()["url"] == "http://10.0.0.5:8000"
    assert _job(c, "app-install", "one")["status"] == "succeeded"
    assert _records(c) == set() and c.main.store.app_places("one") == []


def test_take_over(px):
    c = px  # noqa: F811
    c.npm.access_lists = {3: "family"}
    c.npm.add_host([NAME], "10.0.0.5", 9999, access_list_id=3)
    c.cf.records.append({"id": "1", "name": NAME, "type": "A", "content": "10.0.0.99", "ttl": 1})
    found = c.post("/api/apps/offers", json={"set": "notes", "name": NAME}).json()["address"]
    assert found["dns"][0]["have"] == [{"name": NAME, "type": "A", "value": "10.0.0.99"}]
    assert found["proxy"][0]["host"]["target"] == "http://10.0.0.5:9999"
    p = c.post("/api/apps/preview", json=_app()).json()
    assert p["ok"] and len(p["address"]["conflicts"]) == 2

    _put(c, _app(), new=True)
    j = _job(c, "app-install", "one")
    assert j["status"] == "failed" and c.npm.host_by_domain(NAME)["forward_port"] == 9999
    assert _records(c) == {(NAME, "A", "10.0.0.99")}
    out = _put(c, _app(), take_over=True)
    assert out["app"]["address"]["access_list"] == "family"  # who could not get in before cannot now
    assert c.npm.host_by_domain(NAME)["forward_port"] == 9999  # nothing changes before the run
    j = _job(c, "app-install", "one")
    assert j["status"] == "succeeded", j["log"]
    host = c.npm.host_by_domain(NAME)
    assert host["forward_port"] == 8000 and host["access_list_id"] == 3 and _records(c) == {(NAME, "A", "10.0.0.2")}

    # a host that serves other names too would lose them
    c.npm.add_host(["b.example.com", "shop.example.com"])
    r = c.post("/api/apps", json={"app": _app(name="b.example.com") | {"id": "two"}, "take_over": True})
    assert r.status_code == 409 and "shop.example.com" in r.text


def test_certificates(px):
    c = px  # noqa: F811
    pem, key, _ = make_cert(["*.example.com"])
    body = {"name": "certs/wild", "kind": "certificate", "value": pem, "fields": {"private_key": key}}
    assert c.post("/api/secrets", json=body).status_code == 200
    c.npm.add_cert("its own", domains=[NAME])
    offers = c.post("/api/apps/offers", json={"set": "notes", "name": NAME}).json()["address"]
    assert [x["certificate"] for x in offers["certificates"]] == ["certs/wild", "npm:1"]
    assert offers["new_certificate"] == [{"dns": "cf", "zone": "example.com"}]
    r = c.post("/api/apps/preview", json=_app(name="a.b.example.com", certificate="certs/wild")).json()
    assert not r["ok"] and "is for *.example.com" in str(r["errors"])
    assert "no certificate" in str(c.post("/api/apps/preview", json=_app(certificate="certs/no")).json()["errors"])

    _put(c, _app(certificate="certs/wild"), new=True)
    j = _job(c, "app-install", "one")
    assert j["status"] == "succeeded" and "PRIVATE" not in str(j), j["log"]
    host = c.npm.host_by_domain(NAME)
    assert host["ssl_forced"] and c.npm.certs[host["certificate_id"]]["nice_name"] == "proxer:certs/wild"
    assert (c.dir / "one").read_text().strip() == f"https://{NAME}"
    assert any(u["id"] == "one" for u in c.main.secret_usage()["certs/wild"])

    # a new one: its definition comes with the app, the run issues it, and a renewal reaches the proxy
    serials = []

    def certbot(argv, environ, on_line):
        pem, key, chain = make_cert([argv[i + 1] for i, a in enumerate(argv) if a == "-d"])
        live = Path(argv[argv.index("--config-dir") + 1]) / "live" / argv[argv.index("--cert-name") + 1]
        live.mkdir(parents=True, exist_ok=True)
        for name, text in (("cert", pem), ("privkey", key), ("chain", chain), ("fullchain", pem + chain)):
            (live / f"{name}.pem").write_text(text)
        serials.append(argv)
        return 0

    c.main.engine.certbot = certbot
    p = c.post("/api/apps/preview", json=_app(certificate="new")).json()
    assert p["ok"] and p["certificate"]["domains"] == [NAME] and p["app"]["address"]["certificate"] == "certs/one"
    _put(c, _app(certificate="new"))
    assert c.get("/api/certificates/one").json()["dns"] == "cf" and not serials
    j = _job(c, "app-install", "one")
    assert j["status"] == "succeeded", j["log"]
    first = c.npm.host_by_domain(NAME)["certificate_id"]
    assert c.npm.certs[first]["nice_name"] == "proxer:certs/one" and len(serials) == 1
    assert _job(c, "certificate", "one", force=True)["status"] == "succeeded"
    assert c.npm.host_by_domain(NAME)["certificate_id"] != first and len(serials) == 2


def test_what_is_refused(px):
    c = px  # noqa: F811
    for address, why in (({"name": "short"}, "full DNS name"), ({"dns": "cf"}, "need the name"),
                         ({"name": NAME, "certificate": "certs/x"}, "need `proxy`"),
                         ({"name": NAME, "target": "1.2.3.4"}, "needs `dns`")):
        r = c.post("/api/apps/preview", json=APP | {"address": address})
        assert r.status_code == 422 and why in r.text, r.text
    for address, why in (({"name": "a.example.org"}, "not in the zone"), ({"dns": "npm"}, "no enabled DNS"),
                         ({"proxy": "cf"}, "no enabled proxy")):
        assert why in str(c.post("/api/apps/preview", json=_app(**address)).json()["errors"])
    old = APP | {"version": "1.0.0", "address": ADDRESS}
    assert "what to publish" in str(c.post("/api/apps/preview", json=old).json()["errors"])
    _put(c, _app(), new=True)
    assert "is the address of the app 'one'" in str(c.post("/api/apps/preview", json=_app() | {"id": "two"}).json())
    c.cf.token = "changed"  # the connection fails: the app says so, and can be repeated
    j = _job(c, "app-install", "one")
    assert j["status"] == "failed" and any("cf" in x and "✘" in x for x in j["log"])
    c.cf.token = "cf-token"
    assert _job(c, "app-install", "one")["status"] == "succeeded"


def test_an_address_and_the_steps_of_jobs(px):
    """The address of an app belongs to the app: no job can want the same name, and the other way round."""
    c = px  # noqa: F811

    def job(domain, status):
        host = {"domains": [domain], "forward_host": "10.0.0.9", "forward_port": 80}
        steps = [{"name": "h", "action": "proxy-host", "target": "npm", "options": host},
                 {"name": "r", "action": "dns-record", "target": "cf",
                  "options": {"name": domain, "value": "10.0.0.9"}}]
        r = c.put("/api/job-defs/names", json={"id": "names", "stages": [{"name": "s", "steps": steps}]})
        assert r.status_code == status, r.text
        return r.json()

    name = ADDRESS["name"]
    job(name, 200)
    r = c.post("/api/apps", json={"app": _app()})
    assert r.status_code == 422 and "the job 'names' has a proxy host" in r.text and "has a DNS record" in r.text
    job("other.example.com", 200)
    _put(c, _app(), new=True)
    assert "the app one has a" in job(name, 422)["detail"]


def test_an_address_and_the_names_of_machines(px):
    c = px  # noqa: F811

    def rule(status, **hosts):
        step = {"name": "m", "action": "dns-machines", "target": "cf", "hosts": hosts, "options": {}}
        r = c.put("/api/job-defs/machines", json={"id": "machines", "stages": [{"name": "s", "steps": [step]}]})
        assert r.status_code == status, r.text
        return r.text

    app = _app(name="web.example.com")  # its machine is web, but the name points to the proxy
    rule(200, all=True)
    r = c.post("/api/apps", json={"app": app})
    assert r.status_code == 422 and "gives web.example.com to the machine web" in r.text
    rule(200, all=True, exclude=["web"])
    _put(c, app, new=True)
    assert "leave that machine out" in rule(422, all=True)


def test_the_address_is_asked_through_the_proxy(px):
    c = px  # noqa: F811
    _put(c, _app(), new=True)
    c.answer = {"status": "failed", "reason": "HTTP 502", "ms": 3}
    j = _job(c, "app-install", "one")
    said = "\n".join(j["log"])
    assert j["status"] == "failed" and f"http://{NAME}/: HTTP 502" in said and "look at the proxy" in said
    assert {(k["name"], k["address"], k["verify"] if "verify" in k else True) for k in c.asked} == \
        {("Address", "10.0.0.2", False)}
    app = c.get("/api/apps/one").json()
    assert app["status"] == "failed"
    assert {x["name"]: x["status"] for x in app["checks"]} == {"Up": "ok", "Address": "failed"}
    c.answer = {"status": "ok", "reason": "HTTP 200", "ms": 3}
    assert _job(c, "app-install", "one")["status"] == "succeeded"
    assert c.get("/api/apps/one").json()["status"] == "ok"
    # the machine's own runs and the periodic check ask it too
    for action in ("configure", "service-check"):
        c.asked.clear()
        assert _job(c, action, "web")["status"] == "succeeded" and c.asked, action
    assert {x["name"] for x in c.get("/api/apps/one").json()["checks"]} == {"Up", "Address"}
    # without the proxy there is nothing more to ask than the modules do
    _put(c, APP | {"version": "2.0.0"})
    c.asked.clear()
    assert _job(c, "app-install", "one")["status"] == "succeeded" and not c.asked
    assert {x["name"] for x in c.get("/api/apps/one").json()["checks"]} == {"Up"}
