"""deployz as an external service: what is read, what is refused, the tiles on the dashboard, and what is told."""
from __future__ import annotations

import time
from types import SimpleNamespace

import httpx
import pytest
from fakedeployz import TOKEN, UID, FakeDeployz, app
from fastapi.testclient import TestClient
from test_api import env  # noqa: F401 - pytest fixture

from proxer import claims, integrations
from proxer.connectionchecks import ConnectionMonitor
from proxer.integrations import IntegrationError, check_integration, instantiate
from proxer.models import Integration

CONN = {"id": "deployz", "name": "", "type": "deployz", "endpoint": "https://deployz.apps.example",
        "credentials": {"secret": "deployz/token"}}
PROD, DEV = f"deployed:deployz:{UID}:prod", f"deployed:deployz:{UID}:dev"


@pytest.fixture
def lab(env, monkeypatch):  # noqa: F811
    c = env
    c.fake = FakeDeployz()
    monkeypatch.setattr(integrations, "TEST_TRANSPORT", httpx.MockTransport(c.fake))
    c.post("/api/secrets", json={"name": "deployz/token", "kind": "token", "value": TOKEN})
    r = c.put("/api/integrations/deployz", json=CONN)
    assert r.status_code == 200, r.text
    c.monitor = ConnectionMonitor(c.main.store, c.main.engine, SimpleNamespace(all=lambda: []))
    c.news = []
    c.monitor.on_changes = c.news.extend
    return c


def told(c) -> list[tuple[str, str]]:
    out = [(n["what"], n["text"]) for n in c.news]
    c.news.clear()
    return out


def row(c) -> dict:
    return c.get("/api/integrations").json()["integrations"][0]


def tiles(c) -> dict[str, dict]:
    return {t["id"]: t for t in c.get("/api/dashboard").json()["tiles"]}


def look(fake: FakeDeployz, secret: str | None = TOKEN):
    with instantiate(Integration(**CONN), secret, transport=httpx.MockTransport(fake)) as p:
        return p.test(), p.seen


# --- the provider -----------------------------------------------------------------------------------------
def test_what_is_read():
    fake = FakeDeployz()
    text, seen = look(fake)
    assert text == "deployz 0.2.0, 2 apps" and seen["message"] is None
    assert fake.requests == [("GET", "/api/v1/status/system"), ("GET", "/api/v1/status/apps")]
    demo = seen["items"][1]
    assert (demo["id"], demo["status"], demo["version"], demo["update"]) == (f"{UID}:prod", "running", "v1.1.0", None)
    assert demo["deployment"]["finished"] - demo["deployment"]["started"] == 6
    fake.apps = [app(update={"available": True, "version": "v2"}), app("dev", update={"available": True})]
    assert [a["update"] for a in look(fake)[1]["items"]] == ["v2", True]


def test_nothing_it_says_becomes_a_dangerous_link():
    fake = FakeDeployz()
    fake.apps = [app(url="javascript:alert(1)", manage_url="https://me:pw@x.example", status="exploded", name=None,
                     health=None, last_deployment="?", icon=7, version=["x"]), app(), {"id": "a b"}, {"id": 1}, "x"]
    (a,) = look(fake)[1]["items"]  # the second one has the same id
    assert (a["url"], a["manage_url"], a["status"], a["name"]) == ("", "", "unknown", f"{UID}:prod")
    assert (a["icon"], a["version"], a["deployment"], a["message"]) == ("", "", None, "")


@pytest.mark.parametrize("answer, kind, words", [
    (FakeDeployz.error(401, "unauthorized", "no"), "auth", "credentials were refused"),
    (FakeDeployz.error(403, "forbidden", "wrong role"), "permission", "wrong role"),
    (httpx.Response(403, text="Forbidden"), "permission", "allow the network of Proxer"),
    (httpx.Response(404, text="404 page not found"), "not_found", "0.2.0 or newer"),
    (httpx.Response(502, text="Bad Gateway"), "http", "does deployz run there"),
    (httpx.Response(302, headers={"location": "https://login.example"}), "redirect", "redirects to"),
    (httpx.Response(200, text="<html>"), "api", "not JSON"), (httpx.Response(200, json=[]), "api", "does not know"),
    (httpx.Response(200, json={}), "api", "not like deployz")])
def test_answers_that_are_none(answer, kind, words):
    fake = FakeDeployz()
    fake.answer = answer
    with pytest.raises(IntegrationError, match=words) as e:
        look(fake)
    assert e.value.kind == kind and TOKEN not in str(e.value)


def test_the_token_needs_https_and_has_to_be_there():
    with pytest.raises(IntegrationError, match="https://"):
        check_integration(Integration(**{**CONN, "endpoint": "http://deployz.apps.example"}))
    with pytest.raises(IntegrationError, match="needs a token"):
        look(FakeDeployz(), None)


# --- the dashboard and the pages ---------------------------------------------------------------------------
def test_every_app_gets_a_tile(lab):
    assert PROD not in tiles(lab) and row(lab)["deployed"] is None  # not asked yet
    lab.monitor.run_due()
    t = tiles(lab)
    demo = t[PROD]
    assert (demo["kind"], demo["name"], demo["url"], demo["group"], demo["version"], demo["description"]) == \
        ("deployed", "demo", "https://demo.apps.example", "Apps", "v1.1.0", "A small list")
    assert (demo["state"]["state"], demo["state"]["text"], demo["hidden"]) == ("ok", "running", False)
    assert t[DEV]["group"] == "Apps (dev)"
    assert (t["service:deployz"]["version"], t["service:deployz"]["state"]["state"]) == ("0.2.0", "ok")
    got = row(lab)
    assert got["label"] == "deployz" and got["deployed"]["version"] == "0.2.0" and got["alerts"] == []
    assert [a["state"]["state"] for a in got["deployed"]["items"]] == ["ok", "ok"]
    # arranged like every other tile
    r = lab.put("/api/dashboard", json={"tiles": [{"id": PROD, "name": "List", "signed_in_only": True},
                                                  {"id": DEV, "hidden": True}]})
    assert r.status_code == 200, r.text
    assert tiles(lab)[PROD]["name"] == "List" and tiles(lab)[DEV]["hidden"]


def test_the_lasting_link_has_no_version(lab):
    lab.monitor.run_due()
    key = lab.post("/api/dashboard/link").json()["key"]
    with TestClient(lab.main.app) as wall:
        r = wall.get("/api/kiosk", headers={"X-Proxer-Kiosk": key})
    assert PROD in r.text and "v1.1.0" not in r.text and "0.2.0" not in r.text


@pytest.mark.parametrize("status, lamp", [("deploying", "busy"), ("degraded", "bad"), ("failed", "bad"),
                                          ("stopped", "off"), ("unknown", "none")])
def test_the_lamp_of_a_tile(lab, status, lamp):
    lab.fake.apps = [app(status=status, url=None)]
    lab.monitor.run_due()
    t = tiles(lab)[PROD]
    assert t["state"]["state"] == lamp and t["hidden"] and t["own_hidden"]  # no address, no tile


def test_a_failed_update_of_an_app_that_runs(lab):
    lab.fake.apps = [app(last_deployment={"status": "failed", "version": "v2"})]
    lab.monitor.run_due()
    s = tiles(lab)[PROD]["state"]
    assert s["state"] == "ok" and "v2 failed" in s["detail"]


def test_while_deployz_is_away_nobody_knows(lab):
    now = time.time()
    lab.monitor.run_due(now)
    lab.fake.answer = httpx.ConnectError("[Errno 111] Connection refused")
    lab.monitor.run_due(now + 60)
    assert tiles(lab)[PROD]["state"]["state"] == "ok"  # one failure is no outage
    lab.monitor.run_due(now + 120)
    t = tiles(lab)
    assert t["service:deployz"]["state"]["state"] == "bad"
    assert t[PROD]["state"]["state"] == "none" and "not reached" in t[PROD]["state"]["detail"]
    assert [w for w, _ in told(lab)] == ["down"]
    # another name keeps the tiles, another address does not
    lab.put("/api/integrations/deployz", json={**CONN, "name": "Platform"})
    assert tiles(lab)[PROD]["state"]["state"] == "none"
    lab.put("/api/integrations/deployz", json={**CONN, "endpoint": "https://other.apps.example"})
    assert PROD not in tiles(lab)


def test_switched_off_there_are_no_tiles(lab):
    lab.monitor.run_due()
    lab.put("/api/integrations/deployz", json={**CONN, "enabled": False})
    assert PROD not in tiles(lab)


# --- how often, and what is told ----------------------------------------------------------------------------
def test_it_is_asked_every_minute_unless_nothing_is(lab):
    now = time.time()
    assert lab.monitor.run_due(now) == ["deployz"]
    assert lab.monitor.run_due(now + 30) == [] and lab.monitor.run_due(now + 60) == ["deployz"]
    s = lab.get("/api/settings").json()
    lab.put("/api/settings", json={**s, "connection_check_interval_min": 0})
    assert lab.monitor.run_due(now + 600) == []


def test_an_app_that_does_not_run_is_told_once_and_so_is_its_end(lab):
    now = time.time()
    at = iter(range(0, 10_000, 60))

    def step(**over) -> list[tuple[str, str]]:
        lab.fake.apps = [app(**over), app("dev", status="failed")]  # dev may break: nobody is told
        lab.monitor.run_due(now + next(at))
        return told(lab)

    broken = {"status": "degraded", "health": {"status": "unhealthy", "message": "HTTP 500"}}
    assert step() == [] and step(**broken) == []  # for a moment: a restart
    assert step(**broken) == [("alert", "demo does not answer: HTTP 500")]
    assert row(lab)["alerts"][0]["level"] == "error" and step(**broken) == []
    assert step(status="deploying") == [] and step() == [("again", "demo runs again")] and step() == []
    # stopped on purpose is no good news
    step(**broken)
    assert len(step(**broken)) == 1 and step(status="stopped") == [] and step() == []


def test_a_problem_of_deployz_itself_is_an_alert(lab):
    lab.fake.system["health"] = {"status": "degraded", "message": "The test runner is not ready."}
    lab.monitor.run_due()
    assert told(lab) == [("alert", "The test runner is not ready.")]
    assert tiles(lab)["service:deployz"]["state"]["state"] == "warn"
    assert lab.news == [] and row(lab)["deployed"]["message"] == "The test runner is not ready."


def test_the_daily_summary_names_the_apps(lab):
    def facts(language: str) -> list[tuple[str, str, str]]:
        rows = lab.get("/api/summary", params={"language": language}).json()["facts"]
        return [(f["level"], f["text"], f["href"]) for f in rows if f["kind"] == "connection"]

    now = time.time()
    lab.monitor.run_due(now - 120)
    assert facts("en") == []
    lab.fake.apps = [app(status="failed", name="Shop"), app("dev", status="failed")]
    lab.fake.system["health"] = {"status": "degraded", "message": "The test runner is not ready."}
    lab.monitor.run_due(now - 60)
    lab.monitor.run_due(now)
    href = "#/integrations/deployz"
    assert facts("en") == [("bad", "deployz: 1 app does not run as it should: Shop.", href),
                           ("soon", "deployz reports a problem of its own.", href)]
    assert facts("de") == [("bad", "deployz: 1 App läuft nicht richtig: Shop.", href),
                           ("soon", "deployz meldet ein eigenes Problem.", href)]


def test_the_messages(lab):
    said = []
    lab.main.notifier.emit = lambda event, message: said.append((event, message.title, message.path))
    page = {"id": "deployz", "name": "deployz", "page": "integrations/deployz", "level": "info", "what": "again"}
    lab.main.notifier.connections_changed([{**page, "text": "demo runs again"}])
    lab.main.notifier.connections_changed([{**page, "text": "a runs again"}, {**page, "text": "b runs again"}])
    assert [t for _, t, _ in said] == ["demo runs again", "2 apps on deployz run again"]
    assert {(e, p) for e, _, p in said} == {("connection", "integrations/deployz")}


def test_no_run_waits_because_of_it(lab, monkeypatch):
    store = lab.main.store
    monkeypatch.setattr(claims, "_addresses", lambda *_: {"deployz.apps.example"})
    machine = SimpleNamespace(name="apps")
    assert claims._relied_on(store, [machine]) == set()
    lab.put("/api/integrations/photos", json={"id": "photos", "type": "npm", "endpoint": CONN["endpoint"],
                                              "credentials": {"secret": "deployz/token", "username": "a@b.example"}})
    assert claims._relied_on(store, [machine]) == {"apps"}
