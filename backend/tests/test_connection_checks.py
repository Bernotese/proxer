"""The connections are asked by themselves: outage and return, refused credentials, the hourly comparison, alerts of a
NAS, what is told, and what the API, the checks and the requirements say about it."""
import time
from types import SimpleNamespace

import httpx
import pytest
from fakedns import FakeAdGuard
from faketruenas import RpcError
from test_api import env  # noqa: F401 - pytest fixture
from test_npm_proxy import host, make_cert, put_cert, px, save  # noqa: F401 - px is a pytest fixture
from test_truenas import conn as nas_conn
from test_truenas import nas, tls  # noqa: F401 - pytest fixtures

from proxer import integrations
from proxer.connectionchecks import ConnectionMonitor, heard, target_of, view
from proxer.integrations import IntegrationError

ADGUARD = {"id": "home", "name": "AdGuard", "type": "adguard", "endpoint": "http://adguard.lab.example:3000",
           "credentials": {"secret": "dns/adguard", "username": "admin"},
           "config": {"zone": "lab.example", "records": [{"name": "nas", "value": "10.0.0.9"}]}}
DOWN = httpx.ConnectError("[Errno 111] Connection refused")


@pytest.fixture
def lab(env):  # noqa: F811
    c = env
    c.fake = FakeAdGuard("admin", "adguard-pass-1")
    integrations.TEST_TRANSPORT = c.fake.transport()
    c.post("/api/secrets", json={"name": "dns/adguard", "kind": "password", "value": "adguard-pass-1"})
    assert c.put("/api/integrations/home", json=ADGUARD).status_code == 200
    c.monitor = ConnectionMonitor(c.main.store, c.main.engine, SimpleNamespace(all=lambda: []))
    c.told = []
    c.monitor.on_changes = c.told.extend
    yield c
    integrations.TEST_TRANSPORT = None


def row(c, ident="home"):
    return next(i for i in c.get("/api/integrations").json()["integrations"] if i["id"] == ident)


def told(c):
    out = [(t["what"], t["name"]) for t in c.told]
    c.told.clear()
    return out


def test_an_outage_is_told_once_and_so_is_its_end(lab):
    c, now = lab, time.time()
    assert row(c)["health"] is None
    assert c.monitor.run_due(now) == ["home"]
    h = row(c)["health"]
    assert (h["state"], h["stale"]) == ("ok", False) and "AdGuard Home" in h["message"] and h["next"] > now
    assert c.monitor.run_due(now + 60) == []  # not due
    c.fake.raise_error = DOWN
    assert c.monitor.run_due(now + 300) == ["home"]
    h = row(c)["health"]
    assert h["state"] == "failing" and "refused" in h["message"] and h["last_ok"] == now
    assert told(c) == []  # one failure is no outage
    assert c.monitor.run_due(now + 360) == ["home"]  # asked again after a minute
    assert row(c)["health"]["state"] == "down" and told(c) == [("down", "AdGuard")]
    c.monitor.run_due(now + 660)
    assert told(c) == [] and row(c)["health"]["since"] == now + 360
    c.fake.raise_error = None
    c.monitor.run_due(now + 960)
    h = row(c)["health"]
    assert h["state"] == "ok" and "AdGuard Home" in h["message"] and told(c) == [("up", "AdGuard")]


def test_one_dropped_answer_is_no_news(lab):
    c, now = lab, time.time()
    c.monitor.run_due(now)
    c.fake.raise_error = DOWN
    c.monitor.run_due(now + 300)
    c.fake.raise_error = None
    c.monitor.run_due(now + 360)
    assert row(c)["health"]["state"] == "ok" and told(c) == []
    # two tests by hand within a moment are one failure
    c.fake.raise_error = DOWN
    for _ in range(2):
        assert c.post("/api/integrations/home/test").json()["ok"] is False
    assert row(c)["health"]["state"] == "failing"


def test_refused_credentials_are_not_tried_every_few_minutes(lab):
    c, now = lab, time.time()
    c.post("/api/secrets", json={"name": "dns/wrong", "kind": "password", "value": "not-this-one"})
    c.put("/api/integrations/home", json={**ADGUARD, "credentials": {"secret": "dns/wrong", "username": "admin"}})
    asked = [t for t in range(0, 4 * 3600, 60) if c.monitor.run_due(now + t)]
    assert len(asked) == 5 and asked[1] >= 14 * 60  # at once, after 15 minutes, then every hour
    assert told(c) == [("down", "AdGuard")] and row(c)["health"]["kind"] == "auth"
    # the right secret: asked at once
    assert c.put("/api/integrations/home", json=ADGUARD).status_code == 200
    assert row(c)["health"] is None  # what was known is about another connection
    assert c.monitor.run_due(now + 4 * 3600 + 20) == ["home"] and told(c) == [("up", "AdGuard")]


def test_a_new_value_of_the_secret_is_tried_at_once(lab):
    c, now = lab, time.time()
    c.put("/api/secrets/dns/adguard", json={"value": "wrong-pass-22"})
    c.monitor.run_due(now)
    assert row(c)["health"]["kind"] == "auth" and c.monitor.run_due(now + 60) == []
    r = c.put("/api/secrets/dns/adguard", json={"value": "adguard-pass-1"})
    assert r.status_code == 200, r.text
    assert c.monitor.run_due(now + 80) == ["home"] and row(c)["health"]["state"] == "ok"


def test_the_comparison_finds_a_conflict_and_changes_nothing(lab):
    c, now = lab, time.time()
    c.fake.rewrites.append({"domain": "nas.lab.example", "answer": "10.0.0.77"})
    c.monitor.run_due(now)
    got = row(c)
    assert got["dns_counts"]["conflict"] == 1 and got["dns_checked"]
    assert [(t["what"], t["text"], t["page"]) for t in c.told] == [("conflict", "nas.lab.example", "dns/home")]
    assert not c.fake.writes() and c.get("/api/jobs").json() == []
    told(c)
    asked = c.fake.requests.count(("GET", "/control/rewrite/list"))
    c.monitor.run_due(now + 300)
    assert c.fake.requests.count(("GET", "/control/rewrite/list")) == asked + 1  # the test alone, no comparison
    # settled, and there again later
    c.fake.rewrites[:] = [{"domain": "nas.lab.example", "answer": "10.0.0.9"}]
    c.monitor.run_due(now + 3700)
    assert row(c)["dns_counts"]["ok"] == 1 and told(c) == []
    c.fake.rewrites[0]["answer"] = "10.0.0.77"
    c.monitor.run_due(now + 7400)
    assert told(c) == [("conflict", "AdGuard")]


def test_a_run_comes_first(lab):
    c, now = lab, time.time()
    run = SimpleNamespace(status="running", action="dns-apply", target="home", machines=None, pipeline=None)
    c.monitor.runner = SimpleNamespace(all=lambda: [run])
    assert c.monitor.run_due(now) == [] and row(c)["health"] is None
    run.target = "other"
    integ = c.main.store.get_integration("home")
    assert not c.monitor.worked_on(integ, set())
    run.action, run.machines = "upgrade", ["dns-vm"]
    assert c.monitor.worked_on(integ, {"dns-vm"}) and not c.monitor.worked_on(integ, {"web"})
    run.action, run.pipeline = "pipeline", {"stages": [{"steps": [{"action": "dns-record"}]}]}
    assert c.monitor.worked_on(integ, set())
    run.waiting = True
    assert not c.monitor.worked_on(integ, set())
    # a run that starts while the service is asked: the answer is thrown away
    run.waiting, looks = False, iter([True, False])
    c.monitor.worked_on = lambda *a: not next(looks, False)
    c.monitor.run_due(now)
    assert row(c)["health"] is None


def test_a_report_made_meanwhile_is_kept(lab):
    c, now = lab, time.time()
    store = c.main.store
    list_records = integrations.adguard.AdGuardHome.list_records

    def slow(self, zone):  # a run ends while the monitor compares
        store.update_integration_state("home", dns={"checked": now + 1, "items": [], "error": None, "counts": {}})
        return list_records(self, zone)

    integrations.adguard.AdGuardHome.list_records = slow
    try:
        c.monitor.run_due(now)
    finally:
        integrations.adguard.AdGuardHome.list_records = list_records
    assert store.integration_state("home")["dns"]["checked"] == now + 1


def test_runs_report_what_they_saw(lab):
    c = lab
    store = c.main.store
    integ = store.get_integration("home")
    c.fake.raise_error = DOWN
    from proxer.engine import NullReporter
    from proxer.engine.dns import DnsRunner

    DnsRunner(store, lambda m: None, "t").one(NullReporter(), integ, apply=False)
    assert row(c)["health"]["state"] == "failing"
    c.fake.raise_error = None
    DnsRunner(store, lambda m: None, "t").one(NullReporter(), integ, apply=False)
    assert row(c)["health"]["state"] == "ok"


def test_too_many_requests_is_an_answer(lab):
    store, now = lab.main.store, time.time()
    integ = store.get_integration("home")
    heard(store, integ, None, "fine", now=now - 60)
    heard(store, integ, IntegrationError("slow down", kind="rate"), now=now)
    h = view(store, integ, store.integration_state("home"), 5)
    assert h["state"] == "ok" and h["kind"] == "rate" and h["next"] == now + 900


def test_an_old_answer_is_not_a_current_one(lab):
    store, now = lab.main.store, time.time()
    integ = store.get_integration("home")
    heard(store, integ, None, "fine", now=now - 3 * 3600)
    assert row(lab)["health"]["stale"] is True
    assert view(store, integ, store.integration_state("home"), 0)["next"] is None
    gone = integ.model_copy(update={"name": "Changed meanwhile"})
    heard(store, gone, None, "x", now=now)
    assert store.integration_state("home")["health"]["checked"] == now - 3 * 3600
    lab.delete("/api/integrations/home")
    heard(store, integ, None, "x", now=now)
    assert "home" not in store.load_integration_state()


def test_switched_off(lab):
    c = lab
    s = c.get("/api/settings").json()
    assert s["connection_check_interval_min"] == 5
    c.put("/api/settings", json={**s, "connection_check_interval_min": 0})
    assert c.monitor.run_due() == [] and not c.fake.requests
    c.put("/api/settings", json=s)
    c.put("/api/integrations/home", json={**ADGUARD, "enabled": False})
    assert c.monitor.run_due() == [] and not c.fake.requests


def test_alerts_of_a_nas(env, nas):  # noqa: F811
    c, now = env, time.time()
    c.post("/api/secrets", json={"name": "truenas/key", "kind": "token", "value": nas.KEY})
    assert c.put("/api/integrations/nas", json=nas_conn(nas, name="NAS")).status_code == 200
    m = ConnectionMonitor(c.main.store, c.main.engine, SimpleNamespace(all=lambda: []))
    c.told = []
    m.on_changes = c.told.extend
    m.run_due(now)
    assert [a["text"] for a in row(c, "nas")["alerts"]] == ["Pool tank is > 80% full."]
    assert [(t["what"], t["level"], t["page"]) for t in c.told] == [("alert", "warn", "storage/nas")]
    c.told.clear()
    m.run_due(now + 300)
    assert c.told == []
    # a run has just talked to the NAS: its alerts are read all the same
    state = c.main.store.integration_state("nas")
    c.main.store.update_integration_state("nas", nas_alerts={"checked": now, "items": state["nas_alerts"]["items"]})
    assert m.run_due(now + 400) == ["nas"]
    # they cannot be read for once: the last ones stay, it is said, and the next look tells nothing twice
    nas.answers["alert.list"] = RpcError("not today")
    assert m.run_due(now + 700) == ["nas"]
    got = row(c, "nas")
    assert got["health"]["state"] == "ok" and got["alerts"] and "alerts" in got["alerts_error"]
    check = next(x for x in c.get("/api/checks").json()["checks"] if x["id"] == "connections")
    assert "The alerts of NAS could not be read" in check["result"]["text"]
    del nas.answers["alert.list"]
    assert m.run_due(now + 1000) == ["nas"] and row(c, "nas")["alerts"] and c.told == []
    assert row(c, "nas")["alerts_error"] is None
    check = next(x for x in c.get("/api/checks").json()["checks"] if x["id"] == "connections")
    assert check["on"] and check["result"] == {"state": "warn", "text": "1 alert of the NAS"} and check["next"]
    # another address: the alerts are about another NAS
    c.put("/api/integrations/nas", json={**nas_conn(nas, name="NAS"), "endpoint": "https://192.0.2.9"})
    assert row(c, "nas")["alerts"] == []


def test_messages(lab):
    n, sent = lab.main.notifier, []
    n.emit = lambda event, msg: sent.append((event, msg)) or []
    base = {"id": "home", "name": "AdGuard", "text": "refused", "kind": "connect", "level": "bad",
            "page": "integrations/home"}
    npm = {**base, "id": "npm", "name": "NPM", "page": "integrations/npm"}
    n.connections_changed([{**base, "what": "down"}])
    n.connections_changed([{**base, "what": "down"}, {**npm, "what": "down"},
                           {**npm, "what": "up", "text": "", "level": "info"}])
    n.connections_changed([{**base, "what": "conflict", "text": "nas.lab.example", "level": "warn",
                            "page": "dns/home"}])
    (e, a), (_, b), (_, up), (_, d) = sent
    assert e == "connection" and a.title == "AdGuard does not answer" and a.lines == ["refused"]
    assert a.path == "integrations/home" and a.level == "bad"
    assert b.title == "2 external services cannot be used" and b.path == "integrations"
    assert up.title == "NPM answers again" and up.lines == [] and up.level == "info"
    assert d.title == "New conflict on AdGuard" and d.path == "dns/home" and d.level == "warn"
    n.connections_changed([{**base, "what": "down"}, {**npm, "name": "AdGuard", "what": "down"}])  # the same name twice
    assert sent[-1][1].title == "2 external services cannot be used"
    assert sent[-1][1].lines == ["AdGuard (home): refused", "AdGuard (npm): refused"]


def test_checks_and_requirements(lab):
    c = lab
    c.monitor.run_due()
    checks = {x["id"]: x for x in c.get("/api/checks").json()["checks"]}
    # the record is wanted and not there yet
    assert checks["connections"]["result"] == {"state": "warn", "text": "1 difference to apply"}
    dns = {f["id"]: f for f in c.get("/api/needs").json()["features"]}
    assert dns["dns"]["state"] == "ready" and dns["connection_checks"]["used"]
    integ = c.main.store.get_integration("home")
    c.main.store.update_integration_state("home", health=None)
    for ago in (100, 1):
        heard(c.main.store, integ, IntegrationError("gone", kind="connect"), now=time.time() - ago)
    checks = {x["id"]: x for x in c.get("/api/checks").json()["checks"]}
    assert checks["connections"]["result"]["state"] == "bad" and "AdGuard" in checks["connections"]["result"]["text"]
    assert {f["id"]: f for f in c.get("/api/needs").json()["features"]}["dns"]["state"] == "missing"


def test_what_is_ready_after_one_failure(lab):
    c, now = lab, time.time()

    def dns():
        return {f["id"]: f for f in c.get("/api/needs").json()["features"]}["dns"]

    # the first try ever is refused: nothing says that this connection works
    c.put("/api/secrets/dns/adguard", json={"value": "wrong-pass-22"})
    assert c.post("/api/integrations/home/test").json()["ok"] is False
    assert row(c)["health"]["state"] == "failing" and dns()["state"] == "missing"
    c.put("/api/secrets/dns/adguard", json={"value": "adguard-pass-1"})
    c.monitor.run_due(now)
    c.fake.raise_error = DOWN
    c.monitor.run_due(now + 300)
    assert row(c)["health"]["state"] == "failing" and dns()["state"] == "ready"  # one dropped answer


def test_an_answer_about_what_was_before_is_thrown_away(lab):
    c, now, store = lab, time.time(), lab.main.store
    integ = store.get_integration("home")
    old = target_of(store, integ)
    c.put("/api/secrets/dns/adguard", json={"value": "adguard-pass-2"})
    heard(store, integ, None, "with the old secret", now=now, target=old)
    assert row(c)["health"] is None
    heard(store, integ, None, "later", now=now)
    heard(store, integ, IntegrationError("earlier", kind="connect"), now=now - 5)
    assert row(c)["health"]["message"] == "later"
    heard(store, integ, None, "clock ahead", now=now + 9000)
    heard(store, integ, None, "clock set back", now=now + 1)
    assert row(c)["health"]["message"] == "clock set back"


def test_a_run_that_came_and_went_meanwhile(lab):
    c, now = lab, time.time()
    integ = c.main.store.get_integration("home")
    run = SimpleNamespace(status="succeeded", action="upgrade", target=None, machines=["dns-vm"], pipeline=None,
                          finished=now)
    c.monitor.runner = SimpleNamespace(all=lambda: [run])
    assert c.monitor.worked_on(integ, {"dns-vm"}, now - 1)
    assert not c.monitor.worked_on(integ, {"dns-vm"}, now + 1) and not c.monitor.worked_on(integ, {"dns-vm"})
    run.never_started = True
    assert not c.monitor.worked_on(integ, {"dns-vm"}, now - 1)


def test_who_is_told_while_it_is_switched_off(lab):
    c = lab
    s = c.get("/api/settings").json()
    channel = {"name": "phone", "type": "ntfy", "url": "https://ntfy.example", "topic": "lab",
               "events": ["connection"]}
    for minutes, told_ in ((5, ["phone"]), (0, [])):
        r = c.put("/api/settings", json={**s, "notifications": [channel], "connection_check_interval_min": minutes})
        assert r.status_code == 200, r.text
        assert next(x for x in c.get("/api/checks").json()["checks"] if x["id"] == "connections")["channels"] == told_


def test_the_secret_trail_is_not_flooded(lab):
    c, now = lab, time.time()
    before = len(c.get("/api/secrets/audit?name=dns/adguard").json())
    for i in range(4):
        c.monitor.run_due(now + i * 300)
    lines = c.get("/api/secrets/audit?name=dns/adguard").json()
    assert len(lines) == before + 1 and any(x["actor"] == "connection check" for x in lines)


def test_the_comparison_leaves_a_trail_of_the_certificates_it_reads(px):  # noqa: F811
    c = px
    put_cert(c, "certs/web", *make_cert())
    save(c, host("web.example.com", certificate="certs/web"))
    m = ConnectionMonitor(c.main.store, c.main.engine, SimpleNamespace(all=lambda: []))
    assert m.run_due(time.time()) == ["npm"]
    reads = [a for a in c.main.vault.audit_log(name="certs/web") if a["action"] == "read"]
    assert [a["actor"] for a in reads] == ["connection check"]
