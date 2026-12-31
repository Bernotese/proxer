"""The widgets of the dashboard (widgets.py): what they say, and what of it leaves the login."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from test_access import group, team  # noqa: F401 - team is a pytest fixture
from test_api import env  # noqa: F401 - pytest fixture
from test_kiosk import look, make
from test_labmap import lab  # noqa: F401 - pytest fixture

from proxer.jobs import Job
from proxer.models import WIDGET_KINDS, Dashboard
from proxer.widgets import OPEN, Widgets, failed_runs

KINDS = [k for k in WIDGET_KINDS if k not in ("clock", "note")]


def data(c, *kinds: str) -> dict:
    c.put("/api/dashboard", json={"widgets": [{"id": f"widget:{k}", "kind": k} for k in kinds]})
    return c.get("/api/dashboard").json()["data"]


def ran(c, ident: str, status: str, ago: float = 60, action: str = "deploy", target: str | None = "test01") -> None:
    t = time.time() - ago
    c.main.runner.jobs[ident] = Job(id=ident, action=action, target=target, status=status, created=t, finished=t,
                                    machines=[target] if target else None)


def test_every_kind_says_something(lab):  # noqa: F811
    assert all(hasattr(Widgets, f"_w_{k}") for k in KINDS)
    got = lab.get("/api/dashboard", params={"all_widgets": True}).json()
    assert set(got["data"]) == set(KINDS) and got["widgets"] == []
    for kind, d in got["data"].items():
        assert d["state"] in ("ok", "busy", "warn", "bad", "off", "none") and d["label"], kind
        assert d["label"] != "not known", kind
    assert lab.get("/api/dashboard").json()["data"] == {}  # nobody asked: nothing is worked out


def test_failed_runs_until_one_succeeds(lab):  # noqa: F811
    ran(lab, "a", "failed")
    ran(lab, "b", "failed", action="upgrade")
    ran(lab, "c", "failed", ago=3 * 86400, action="power")
    d = data(lab, "runs", "attention")
    assert (d["runs"]["value"], d["runs"]["state"], d["runs"]["label"]) == (2, "bad", "failed runs")
    assert {i["href"] for i in d["runs"]["items"] if i["state"] == "bad"} == {"#/jobs/a", "#/jobs/b"}
    assert d["attention"]["state"] == "bad" and "#/jobs/a" in {i["href"] for i in d["attention"]["items"]}
    ran(lab, "d", "succeeded", ago=1)
    assert [j.id for j in failed_runs([*lab.main.runner.jobs.values()], time.time())] == ["b"]


def test_drift_and_updates_are_counted(lab):  # noqa: F811
    store = lab.main.store
    assert data(lab, "drift")["drift"]["label"] == "not checked yet"
    now = time.time()
    store.save_drift({"checked": now, "ok": True, "items": [
        {"vm": "test01", "kind": "cores"}, {"vm": "test01", "kind": "memory"},
        {"vm": "prod01", "kind": "unreachable"}]})
    store.save_update("test01", {"vm": "test01", "checked": now, "summary": {"packages": 4, "security": 1}})
    store.save_update("gone", {"vm": "gone", "checked": 1, "summary": {"packages": 9}})
    d = data(lab, "drift", "updates")
    assert d["drift"]["value"] >= 2 and d["drift"]["items"][0]["text"] == "test01"
    assert (d["updates"]["value"], d["updates"]["state"]) == (4, "bad")


def test_the_lasting_link_gives_no_names(lab):  # noqa: F811
    ran(lab, "a", "failed")
    lab.put("/api/dashboard", json={
        "theme": "rack", "accent": "teal",
        "widgets": [*({"id": f"widget:{k}", "kind": k} for k in KINDS if k != "drift"),
                    {"id": "widget:drift", "kind": "drift", "signed_in_only": True},
                    {"id": "widget:n1", "kind": "note", "text": "Welcome"},
                    {"id": "widget:n2", "kind": "note", "text": "Hidden words", "signed_in_only": True}],
        "tiles": [{"id": "service:nas", "signed_in_only": True, "name": "Vault"}],
        "layout": [{"id": i, "x": x, "y": 0, "w": 3, "h": 2} for x, i in (
            (0, "widget:n2"), (3, "service:nas"), (6, "widget:runs"))]})
    key = make(lab)
    with TestClient(lab.main.app) as wall:
        r = look(wall, key)
        got = r.json()
        assert wall.get("/api/kiosk/logos/jellyfin").status_code == 401
        assert wall.get("/api/kiosk/logos/jellyfin", headers={"X-Proxer-Kiosk": key}).status_code == 404
    assert (got["theme"], got["accent"]) == ("rack", "teal") and got["data"]["runs"]["value"] == 1
    assert [p["id"] for p in got["layout"]] == ["widget:runs"] and "drift" not in got["data"]
    assert all(set(d) <= {*OPEN} for d in got["data"].values())
    for word in ("test01", "prod01", "Hidden words", "Vault", "service:nas", "#/", "signed_in_only"):
        assert word not in r.text, word
    assert "Welcome" in r.text


def test_a_limited_account_gets_the_clock_only(lab, team):  # noqa: F811
    _, olga = team
    lab.put("/api/dashboard", json={"widgets": [
        {"id": "widget:c", "kind": "clock"}, {"id": "widget:r", "kind": "runs"},
        {"id": "widget:n", "kind": "note", "text": "prod01"}],
        "layout": [{"id": f"widget:{i}", "x": 0, "y": n, "w": 3, "h": 1} for n, i in enumerate("crn")]})
    group(lab, ["test01"], "read")
    got = olga.get("/api/dashboard", params={"all_widgets": True}).json()
    assert [w["kind"] for w in got["widgets"]] == ["clock"] and got["data"] == {}
    assert [p["id"] for p in got["layout"]] == ["widget:c"]


@pytest.mark.parametrize("bad", [
    {"theme": "neon"}, {"accent": "#fff"}, {"widgets": [{"id": "widget:a", "kind": "weather"}]},
    {"widgets": [{"id": "a", "kind": "clock"}]}, {"widgets": [{"id": "widget:a", "kind": "clock"}] * 2},
    {"layout": [{"id": "proxmox", "x": 10, "y": 0, "w": 3, "h": 1}]},
    {"layout": [{"id": "proxmox", "x": 0, "y": -1, "w": 3, "h": 1}]},
    {"layout": [{"id": "proxmox", "x": 0, "y": 0, "w": 3, "h": 1}] * 2},
    {"tiles": [{"id": "proxmox", "icon": "logo:../x"}]}])
def test_what_is_refused(bad):
    with pytest.raises(ValueError):
        Dashboard(**bad)
