"""The map of the lab (labmap.py, GET /api/map): what depends on what, and how each part is."""
from __future__ import annotations

import time

import httpx
import pytest
from test_access import group, team  # noqa: F401 - team is a pytest fixture
from test_api import env, run  # noqa: F401 - env is a pytest fixture
from test_app_needs import c  # noqa: F401 - pytest fixture
from test_what_runs import connection, job, save

from proxer import labmap, proxmox
from proxer.connectionchecks import heard, target_of
from proxer.integrations import IntegrationError
from proxer.whatruns import WhatRuns


def get(c) -> dict:  # noqa: F811
    r = c.get("/api/map")
    assert r.status_code == 200, r.text
    return r.json()


def links(got: dict) -> set[tuple[str, str, str, str]]:
    return {(x["kind"], x["from"], x["to"], x["reason"]) for x in got["connections"]}


def endpoint(c, ident: str, url: str, **more) -> None:  # noqa: F811
    """The same connection at another address."""
    path = c.main.store.root / "integrations" / f"{ident}.yaml"
    path.write_text(path.read_text().replace("https://192.0.2.1", url))
    assert url in path.read_text()


def answered(c, ident: str, error: IntegrationError | None = None, ago: float = 0) -> None:  # noqa: F811
    store = c.main.store
    integ = store.get_integration(ident)
    now = time.time() - ago
    heard(store, integ, error, now=now, target=target_of(store, integ))


@pytest.fixture
def lab(team):  # noqa: F811
    """Three machines; test01 is behind the proxy, may mount a folder and is backed up."""
    admin, _ = team
    connection(admin, "dns", "pihole", {"zone": "lab.example", "records": [
        {"name": "npm", "type": "A", "value": "10.0.0.12"}, {"name": "printer", "type": "A", "value": "10.0.0.99"}]})
    connection(admin, "npm", "npm", {"proxy_hosts": []})
    connection(admin, "nas", "truenas", {})
    connection(admin, "pbs", "pbs", {})
    job(admin, "names", {"action": "dns-record", "target": "dns", "options": {"name": "www", "vm": "test01"}},
        {"action": "proxy-host", "target": "npm",
         "options": {"domains": ["www.lab.example"], "vm": "test01", "forward_port": 8080}},
        {"action": "nas-share", "target": "nas", "options": {"path": "/mnt/tank/media", "nfs": {
            "machines": ["test01"]}}})
    job(admin, "nightly", {"action": "vm-backup", "hosts": {"tags": ["web"]}}, triggers={"schedules": ["0 3 * * *"]})
    return admin


# --- what depends on what -----------------------------------------------------------------------------
def test_machines_and_the_services_they_use(lab):
    got = links(get(lab))
    assert ("proxy", "machine:test01", "service:npm", "www.lab.example") in got
    assert ("dns", "machine:test01", "service:dns", "DNS record www.lab.example") in got
    assert ("nas", "machine:test01", "service:nas", "folder /mnt/tank/media") in got
    assert {x for x in got if x[0] == "backup"} == {
        ("backup", f"machine:{n}", "service:pbs", "job Nightly") for n in ("test01", "prod01")}
    parts = {p["id"]: p for p in get(lab)["parts"]}
    assert [parts[f"service:{i}"]["role"] for i in ("npm", "dns", "nas", "pbs")] == ["proxy", "dns", "nas", "backup"]
    assert parts["machine:test01"]["type"] == "vm" and parts["machine:test01"]["node"] == "pve"
    assert parts["node:pve"]["kind"] == "node"


def test_a_backup_that_goes_elsewhere_or_not_at_all_is_no_connection(lab):
    job(lab, "nightly", {"action": "vm-backup", "hosts": {"tags": ["web"]}, "options": {"storage": "local"}})
    assert not [x for x in links(get(lab)) if x[0] == "backup"]
    # a storage that is a param of the job: what a scheduled run takes
    step = {"action": "vm-backup", "hosts": {"tags": ["web"]}, "options": {"storage": "${dest}"}}
    for default, there in (("pbs", True), ("local", False)):
        job(lab, "nightly", step, params={"dest": {"default": default}})
        assert bool([x for x in links(get(lab)) if x[0] == "backup"]) is there
    job(lab, "nightly", {"action": "vm-backup", "hosts": {"tags": ["web"]}}, enabled=False)
    assert not [x for x in links(get(lab)) if x[0] == "backup"]


def test_a_service_on_one_of_the_machines(lab):
    def on(ident: str) -> list[str]:
        return [x[2] for x in links(get(lab)) if x[:2] == ("runs-on", f"service:{ident}")]

    assert on("npm") == on("nas") == on("pbs") == []  # 192.0.2.1 is no machine
    endpoint(lab, "nas", "https://10.0.0.21")
    assert on("nas") == ["machine:prod01"]
    endpoint(lab, "npm", "http://npm.lab.example:81")  # a record that leads to test02
    assert on("npm") == ["machine:test02"]
    # its own records on itself are no dependency of the machine
    assert not [x for x in links(get(lab)) if x[1:3] == ("machine:test02", "service:npm")]
    # a name on the proxy leads to what is behind the proxy: the record of `box` points at the proxy, and
    # the backup server is elsewhere
    job(lab, "box", {"action": "dns-record", "target": "dns", "options": {"name": "box", "value": "10.0.0.12"}},
        {"action": "proxy-host", "target": "npm",
         "options": {"domains": ["box.lab.example"], "forward_host": "192.0.2.77", "forward_port": 443}})
    endpoint(lab, "pbs", "https://box.lab.example")
    assert on("pbs") == []
    # an address left over on a card that takes one from DHCP is not the machine's
    path = lab.main.store.root / "vms" / "prod01.yaml"
    before = path.read_text()
    path.write_text(before.replace("mode: static", "mode: dhcp"))
    assert before != path.read_text() and "10.0.0.21" in path.read_text() and on("nas") == []
    path.write_text(before)
    # two machines with one address: nobody knows which
    path = lab.main.store.root / "vms" / "test02.yaml"
    path.write_text(path.read_text().replace("10.0.0.12", "10.0.0.21"))
    assert on("nas") == []


def test_apps_databases_and_addresses(c):  # noqa: F811
    c.post("/api/survey", json={})
    put = lambda i, **over: c.post("/api/apps", json={"app": {  # noqa: E731
        "id": i, "set": "notes", "machine": "web", **over}})
    for i, db in (("away", {"use": "existing", "machine": "db"}), ("mine", {"use": "bundled"}),
                  ("near", {"use": "existing", "machine": "web", "container": "shared-pg"}), ("fresh", {"use": "new"})):
        r = put(i, needs={"database": db})
        assert r.status_code == 201, r.text
    connection(c, "npm", "npm", {"proxy_hosts": []})
    connection(c, "dns", "pihole", {"zone": "lab.example"})
    connection(c, "nas", "truenas", {})
    app = c.main.store.get_app("away")
    app.address.name, app.address.proxy, app.address.dns = "docs.lab.example", "npm", "dns"
    app.values["files"] = "nas:nas:/mnt/tank/docs"
    c.main.store.save_app(app)
    got = links(get(c))
    assert {x for x in got if x[0] == "database"} == {
        ("database", "app:away", "database:db:postgresql", "its database"),
        ("database", "app:near", "database:web:postgresql:shared-pg", "its database"),
        ("database", "app:fresh", "database:web:postgresql", "its database")}  # and none for the bundled one
    assert {x for x in got if x[1] == "app:away"} == {
        ("runs-on", "app:away", "machine:web", "runs on it"),
        ("database", "app:away", "database:db:postgresql", "its database"),
        ("proxy", "app:away", "service:npm", "docs.lab.example"),
        ("dns", "app:away", "service:dns", "DNS record docs.lab.example")}
    # the address is the app's own, not one of its machine; the folder is the machine's
    assert {x for x in got if x[1] == "machine:web"} == {
        ("nas", "machine:web", "service:nas", "folder /mnt/tank/docs")}
    assert ("runs-on", "database:db:postgresql", "machine:db", "runs on it") in got
    parts = {p["id"]: p for p in get(c)["parts"]}
    assert parts["database:db:postgresql"]["name"] == "PostgreSQL" and parts["app:away"]["machine"] == "web"
    assert parts["app:away"]["name"] == "Notes"


def test_the_connections_ask_nobody_and_keep_their_order(lab, monkeypatch):
    store = lab.main.store
    first = labmap.connections(store)
    assert first

    def refuse(*a, **kw):
        raise AssertionError("asked somebody")

    monkeypatch.setattr(httpx.Client, "send", refuse)
    monkeypatch.setattr(lab.main.engine, "connect", refuse)
    monkeypatch.setattr(type(lab.main.engine), "client", refuse)
    for live in ("load_integration_state", "integration_state", "load_host_states", "app_running"):
        monkeypatch.setattr(type(store), live, refuse)
    monkeypatch.setattr(type(lab.main.engine.service_state), "load", refuse)
    # the files read in another order give the same list
    for name in ("list_machines", "list_jobdefs", "list_apps", "list_integrations"):
        real = getattr(type(store), name)
        monkeypatch.setattr(type(store), name, lambda self, *a, _r=real: list(reversed(_r(self, *a))))
    assert labmap.connections(store) == first == labmap.connections(store, WhatRuns(store))
    kinds = [labmap.KINDS.index(x["kind"]) for x in first]
    assert kinds == sorted(kinds) and len({(x["kind"], x["from"], x["to"]) for x in first}) == len(first)
    assert all(set(x) == {"from", "to", "kind", "reason"} for x in first)
    ids = {p["id"] for p in labmap.parts(store)}
    assert {x[e] for x in first for e in ("from", "to")} <= ids


def test_many_names_are_shortened(lab):
    job(lab, "more", *({"action": "dns-record", "target": "dns", "options": {"name": n, "vm": "test01"}}
                       for n in ("a", "b", "c")))
    assert ("dns", "machine:test01", "service:dns", "DNS record a.lab.example, b.lab.example and 2 more") \
        in links(get(lab))


# --- how it is now --------------------------------------------------------------------------------------
def state(c, ident: str) -> tuple[str, str]:  # noqa: F811
    s = get(c)["states"][ident]
    return s["state"], s["text"]


def fresh(c) -> None:  # noqa: F811
    c.main.status.clear()


def test_states_of_machines_and_nodes(lab):
    assert state(lab, "machine:test01") == ("none", "not created") and state(lab, "node:pve") == ("ok", "online")
    assert run(lab, "apply", "test01")["status"] == "succeeded"
    fresh(lab)
    # only the infrastructure was rolled out: its software is still open
    assert state(lab, "machine:test01") == ("warn", "running, changes open")
    now = time.time()
    lab.main.store.save_update("test01", {"vm": "test01", "checked": now, "summary": {"reboot": True}})
    assert state(lab, "machine:test01") == ("warn", "running, changes open, reboot needed")
    lab.main.store.save_update("test01", {"vm": "test01", "checked": now, "summary": {"reboot": False}})
    assert run(lab, "configure", "test01")["status"] == "succeeded"
    assert state(lab, "machine:test01") == ("ok", "running")
    guest = next(v for v in lab.pve.vms.values() if v["config"]["name"] == "test01")
    guest["status"] = "stopped"
    fresh(lab)
    assert state(lab, "machine:test01") == ("warn", "stopped, should be running")
    guest["status"] = "unknown"  # its node is away
    fresh(lab)
    assert state(lab, "machine:test01") == ("none", "not known")


def test_proxmox_does_not_answer(lab):
    assert run(lab, "apply", "test01")["status"] == "succeeded"
    guest = next(v for v in lab.pve.vms.values() if v["config"]["name"] == "test01")
    guest["node"] = "pve2"  # it was moved: the map keeps it there while Proxmox is away
    fresh(lab)
    assert {p["name"]: p.get("node") for p in get(lab)["parts"]}["test01"] == "pve2"
    asked = []

    def away(request):
        asked.append(request)
        raise httpx.ConnectError("refused")

    lab.main.status.transport = httpx.MockTransport(away)
    fresh(lab)
    got = get(lab)
    assert not got["proxmox"]["ok"] and got["proxmox"]["error"]
    assert {got["states"][i]["state"] for i in ("machine:test01", "node:pve2", "node:pve")} == {"none"}
    assert {p["name"]: p.get("node") for p in got["parts"]}["test01"] == "pve2"
    assert links(got) and len(asked) == 1
    get(lab)
    assert len(asked) == 1  # who asks every few seconds does not wait each time
    lab.main.status.transport = lab.pve.transport()
    lab.main.status._cluster = (time.time() - proxmox.FAILED_TTL, *lab.main.status._cluster[1:])
    assert get(lab)["proxmox"]["ok"]


def test_states_of_the_services(lab):
    assert state(lab, "service:npm") == ("none", "not checked yet")
    answered(lab, "npm")
    assert state(lab, "service:npm") == ("ok", "reachable")
    refused = IntegrationError("refused", kind="connect")
    answered(lab, "dns", refused, ago=120)
    assert state(lab, "service:dns") == ("warn", "does not answer, is asked again")
    answered(lab, "dns", refused)
    assert state(lab, "service:dns") == ("bad", "does not answer")
    answered(lab, "nas", ago=86400)  # good news of yesterday
    assert state(lab, "service:nas") == ("none", "not asked lately")
    lab.main.store.update_integration_state("npm", nas_alerts=None)
    path = lab.main.store.root / "integrations" / "npm.yaml"
    path.write_text(path.read_text().replace("enabled: true", "enabled: false"))
    assert state(lab, "service:npm") == ("off", "disabled")


def test_alerts_of_the_nas(lab):
    store = lab.main.store
    integ = store.get_integration("nas")
    heard(store, integ, None, alerts={"items": [{"id": "1", "level": "critical", "text": "Pool degraded"}]})
    s = get(lab)["states"]["service:nas"]
    assert (s["state"], s["text"], s["detail"]) == ("warn", "reachable, 1 alert", "Pool degraded")


def test_states_of_apps_and_databases(c, monkeypatch):  # noqa: F811
    c.post("/api/survey", json={})
    r = c.post("/api/apps", json={"app": {"id": "one", "set": "notes", "machine": "web", "needs": {
        "database": {"use": "existing", "machine": "db"}}}})
    assert r.status_code == 201, r.text
    assert state(c, "app:one") == ("warn", "not installed yet")
    assert state(c, "database:db:postgresql") == ("none", "nothing checks it")
    assert run(c, "app-install", "one")["status"] == "succeeded"
    assert state(c, "app:one") == ("ok", "answers")
    checks = c.main.engine.service_state
    known = checks.load("web")
    key = next(iter(known["results"]))
    checks.record("web", {key: {"status": "failed", "reason": "refused", "ms": None, "checked": time.time()}})
    s = get(c)["states"]["app:one"]
    assert (s["state"], s["text"]) == ("bad", "does not answer") and "refused" in s["detail"] and s["since"]
    checks.record("web", {}, error="no route")
    assert state(c, "app:one") == ("none", "could not be asked")
    # an old answer is no answer
    checks.record("web", {key: {"status": "ok", "reason": "", "ms": 3, "checked": time.time() - 86400}})
    assert state(c, "app:one") == ("none", "not asked lately")
    checks.applied("db", "", {"postgresql": [{"name": "Server", "type": "tcp", "target": "127.0.0.1:5432",
                                              "status": "ok", "reason": "", "ms": 1, "checked": time.time()}]})
    assert state(c, "database:db:postgresql") == ("ok", "answers")

    # a run that is going says more than what was found before it
    class Going:
        id, action, target, status, waiting, machines, created = "r1", "app-install", "one", "running", False, [], 9e9

    monkeypatch.setattr(c.main.runner, "all", lambda: [Going])
    monkeypatch.setattr(labmap.States, "answers", lambda self, checks: pytest.fail("not asked"))
    store, there = c.main.store, WhatRuns(c.main.store)
    describe = lambda app: {"last_run": {"id": "r1", "action": "app-install", "status": "running",  # noqa: E731
                                         "waiting": False}}
    states = labmap.States(store, c.main.engine, there, proxmox.ClusterView(False), describe, [])
    assert states.app(there.apps["one"]) == {"state": "busy", "text": "being installed", "run": "r1"}


def test_states_of_a_physical_host(lab):
    save(lab, "hosts/pi", {"name": "pi", "address": "192.0.2.60"})
    store = lab.main.store
    host = store.get_host("pi")

    def seen(ago: float, **more) -> tuple[str, str]:
        at = time.time() - ago
        store.save_host_state("pi", {"endpoint": host.endpoint, "connected": True, "ok": True, "checked": at,
                                     "last_ok": at, **more})
        return state(lab, "machine:pi")

    assert state(lab, "machine:pi") == ("none", "not connected")
    assert seen(60) == ("ok", "connected") and seen(3 * 86400) == ("none", "not asked lately")
    assert seen(60, ok=False) == ("bad", "last check failed")
    assert seen(60, endpoint="other") == ("none", "not connected")
    assert next(p for p in get(lab)["parts"] if p["id"] == "machine:pi")["node"] is None


# --- who sees what, and what does not load -----------------------------------------------------------------
def test_a_limited_account_gets_its_machines_only(lab, team):  # noqa: F811
    _, olga = team
    endpoint(lab, "nas", "https://10.0.0.11")
    group(lab, ["test01"], "read")
    got = get(olga)
    assert {p["id"] for p in got["parts"]} == {"node:pve", "machine:test01"} == set(got["states"])
    assert got["connections"] == [] and got["unread"] == []
    text = olga.get("/api/map").text.lower()
    assert not [w for w in ("prod01", "test02", "npm", "nightly", "www", "tank") if w in text]


def test_a_limited_account_learns_nothing_of_runs_it_may_not_see(lab, team):  # noqa: F811
    _, olga = team
    group(lab, ["test01"], "read")
    going = lab.main.runner.all
    from types import SimpleNamespace

    def seen(machines) -> list[str]:
        j = SimpleNamespace(status="running", waiting=False, action="apply", machines=machines)
        lab.main.runner.all = lambda: [j]
        try:
            return [state(who, "machine:test01")[0] for who in (lab, olga)]
        finally:
            lab.main.runner.all = going

    assert seen(["test01", "prod01"]) == ["busy", "none"] and seen(["test01"]) == ["busy", "busy"]


def test_a_limited_account_and_apps_over_two_machines(c):  # noqa: F811
    from test_security import _login

    c.post("/api/survey", json={})
    for i, m, db in (("one", "web", {"use": "existing", "machine": "db"}), ("hidden", "db", {
            "use": "existing", "machine": "web", "container": "shared-pg"})):
        r = c.post("/api/apps", json={"app": {"id": i, "set": "notes", "machine": m, "needs": {"database": db}}})
        assert r.status_code == 201, r.text
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    group(c, ["web"], "read")
    with _login(c, "olga", "olga-password") as olga:
        got = get(olga)
    assert {p["id"] for p in got["parts"]} == {"node:pve", "machine:web", "app:one"}
    assert links(got) == {("runs-on", "app:one", "machine:web", "runs on it")}


def test_files_that_do_not_load_are_named(lab):
    root = lab.main.store.root
    for path in ("integrations/npm.yaml", "jobs/nightly.yaml", "vms/prod01.yaml", "apps/x.yaml"):
        (root / path).parent.mkdir(exist_ok=True)
        (root / path).write_text("id: [broken\n")
    got = get(lab)
    assert {(u["kind"], u["id"]) for u in got["unread"]} == {
        ("service", "npm"), ("job", "nightly"), ("machine", "prod01"), ("app", "x")}
    assert ("nas", "machine:test01", "service:nas", "folder /mnt/tank/media") in links(got)
    # a state file that is broken costs the states, not the map
    (root / ".proxer" / "integrations.json").write_text("{")
    assert state(lab, "service:nas") == ("none", "not checked yet")


def test_a_broken_baseline_or_nas_does_not_take_the_map_away(c):  # noqa: F811
    c.post("/api/survey", json={})
    connection(c, "nas", "truenas", {})
    r = c.post("/api/apps", json={"app": {"id": "notes", "set": "notes", "machine": "web", "needs": {
        "database": {"use": "bundled"}}}})
    assert r.status_code == 201, r.text
    app = c.main.store.get_app("notes")
    app.values["files"] = "nas:nas:/mnt/tank/docs"
    c.main.store.save_app(app)
    root = c.main.store.root
    (root / "baseline.yaml").write_text("modules: [broken\n")
    (root / "integrations" / "nas.yaml").write_text("id: [broken\n")
    got = get(c)
    assert {(u["kind"], u["id"]) for u in got["unread"]} == {("baseline", "baseline"), ("service", "nas")}
    assert ("runs-on", "app:notes", "machine:web", "runs on it") in links(got)


def test_an_app_that_names_no_engine_uses_the_one_of_the_others(c):  # noqa: F811
    c.post("/api/survey", json={})
    for i in ("a", "b"):
        r = c.post("/api/apps", json={"app": {"id": i, "set": "notes", "machine": "web", "needs": {
            "database": {"use": "existing", "machine": "db"}}}})
        assert r.status_code == 201, r.text
    store = c.main.store
    for m in ("web", "db"):  # no module sets the server up
        vm = store.get_vm(m)
        vm.modules = []
        store.save_vm(vm)
    for first, second in (("", "mysql"), ("mysql", "")):
        for i, engine in (("a", first), ("b", second)):
            app = store.get_app(i)
            app.needs.database.engine = engine or None
            store.save_app(app)
        found = [(x["from"], x["to"]) for x in labmap.connections(store) if x["kind"] == "database"]
        assert found == [("app:a", "database:db:mysql"), ("app:b", "database:db:mysql")]


def test_an_answer_is_not_replaced_by_a_failure_that_began_before_it(lab, monkeypatch):
    status, settings = lab.main.status, lab.main.store.load_settings()
    fresh(lab)
    real, turn = status.client, []

    def client(s):
        if not turn:  # while this one is on its way, another request gets its answer
            turn.append(1)
            assert status.cluster(settings).ok
            raise proxmox.ProxmoxError("timeout")
        return real(s)

    monkeypatch.setattr(status, "client", client)
    assert status.cluster(settings).ok and status._cluster[2].ok


def test_a_part_whose_state_cannot_be_worked_out(lab, monkeypatch):
    monkeypatch.setattr(labmap.States, "vm", lambda self, m: 1 / 0)
    assert state(lab, "machine:test01") == ("none", "not known") and state(lab, "node:pve")[0] == "ok"
