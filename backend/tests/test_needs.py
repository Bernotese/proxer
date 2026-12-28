"""What each function needs, and what is missing (needs.py, GET /api/needs)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest
from fakepbs import FakePBS
from test_access import group, team, vm  # noqa: F401
from test_api import env  # noqa: F401

from proxer.config import DOCS_SITE
from proxer.engine import restoretest
from proxer.models import App
from proxer.needs import FEATURES, LIMITED, Checker, need, state_of
from proxer.proxmox import ProxmoxError

GUIDE = Path(__file__).parents[2] / "docs" / "user-guide.md"
CHANNEL = {"type": "ntfy", "name": "Phone", "url": "https://ntfy.example", "topic": "proxer"}


def features(c) -> dict[str, dict]:
    r = c.get("/api/needs?fresh=true")
    assert r.status_code == 200, r.text
    return {f["id"]: f for f in r.json()["features"]}


def one(f: dict, start: str) -> dict:
    return next(n for n in f["needs"] if n["text"].startswith(start))


def connection(c, ident: str, kind: str, enabled: bool = True, **config) -> None:
    name = f"conn/{ident}"
    if not c.main.vault.exists(name):
        c.post("/api/secrets", json={"name": name, "value": "example-value", "kind": "password"})
    r = c.put(f"/api/integrations/{ident}", json={
        "id": ident, "type": kind, "config": config, "endpoint": "https://192.0.2.1:8007", "enabled": enabled,
        "credentials": {"secret": name, "username": FakePBS.USER}})
    assert r.status_code == 200, r.text


def job(c, ident: str, action: str, *schedules: str, target: str | None = None, **options) -> None:
    step = {"name": "step", "action": action, "options": options, "target": target}
    if not target:
        step["hosts"] = {"all": True}
    r = c.put(f"/api/job-defs/{ident}", json={"id": ident, "stages": [{"name": "main", "steps": [step]}],
                                              "triggers": {"schedules": list(schedules)}})
    assert r.status_code == 200, r.text


def settings(c, **values) -> None:
    r = c.put("/api/settings", json={**c.get("/api/settings").json(), **values})
    assert r.status_code == 200, r.text


def on_proxmox(c, storage: str = "pbs", **more) -> None:
    c.pve.storages.append({"storage": storage, "type": "pbs", "content": "backup", **more})


@pytest.fixture
def lab(env):  # noqa: F811
    assert env.put("/api/vms/web01", json=vm("web01", 21, vmid=101)).status_code == 200
    env.pve.permissions = {"/": {"VM.Backup": 1}}
    return env


def notes_app(c) -> None:
    c.main.store.save_app(App.model_validate({"id": "notes", "set": "notes", "version": "1.0.0", "machine": "web01"}))


def test_every_function_is_answered_and_leads_somewhere(lab):
    found = features(lab)
    assert list(found) == list(FEATURES)
    for f in found.values():
        assert f["needs"] and f["notes"] and f["href"].startswith("#/")
        for n in f["needs"]:
            assert n["state"] in ("ok", "missing", "unknown")
            assert n["state"] != "missing" or (n["href"] and n["action"]), (f["id"], n)


def test_the_guide_has_every_function():
    text = GUIDE.read_text()
    anchors = {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in re.findall(r"^#+ (.+)$", text, re.M)}
    table = text.split("### What needs what", 1)[1].split("\n### ", 1)[0]
    rows = dict(re.findall(r"^\| \[([^\]]+)\]\(#([^)]+)\) \|", table, re.M))
    assert set(rows) == {f.title for f in FEATURES.values()}
    for title, anchor in rows.items():
        assert anchor in anchors, f"{title}: no heading for #{anchor}"


def test_every_function_links_to_a_page_of_the_documentation():
    """Whether the page and its heading exist is what `npm run docs:check` (frontend/) looks up."""
    targets = json.loads((GUIDE.parents[1] / "frontend" / "src" / "docTargets.json").read_text())
    assert targets["base"] == DOCS_SITE
    for ident, f in FEATURES.items():
        assert re.fullmatch(r"([a-z0-9-]+/)+(#[a-z0-9-]+)?", f.doc), f"{ident}: {f.doc}"


def test_state():
    ok, gone, unsure = need(True, "a"), need(False, "b"), need(None, "c")
    extra = need(False, "d", optional=True)
    assert [state_of(n, used) for n, used in (([ok], False), ([ok, extra], True), ([gone], False), ([gone], True),
                                              ([unsure], True), ([unsure, gone], True))] == [
        "ready", "partly", "unused", "missing", "unknown", "missing"]


def test_an_app_update_needs_a_backup_place(lab):
    def update():
        f = features(lab)["app_updates"]
        return f["state"], f["needs"][0]["detail"]

    assert update()[0] == "unused"  # nobody waits for it
    notes_app(lab)
    assert update() == ("missing", "")
    on_proxmox(lab)
    assert update() == ("missing", "Proxmox has the storage pbs, but no connection here belongs to it")
    assert one(features(lab)["restore_tests"], "A storage")["state"] == "ok"  # a test only reads
    lab.pve.storages.pop()
    connection(lab, "pbs", "pbs", datastore="backup", storage="pbs")
    assert update() == ("missing", "the storage pbs is not in Proxmox yet")
    on_proxmox(lab, active=0)
    assert update() == ("missing", "Proxmox cannot use the storage pbs right now")
    lab.pve.storages[-1]["active"] = 1
    assert update() == ("ready", "pbs")
    lab.pve.permissions = {"/": {}}
    assert "may not back up" in update()[1]
    lab.pve.permissions = {"/": {"VM.Backup": 1}}
    connection(lab, "pbs2", "pbs", datastore="backup", storage="other")
    assert "several (other, pbs)" in update()[1]
    connection(lab, "pbs2", "pbs", enabled=False, datastore="backup", storage="other")
    assert update()[0] == "ready"
    connection(lab, "pbs", "pbs", enabled=False, datastore="backup", storage="pbs")
    assert update() == ("missing", "pbs, pbs2 is switched off")


def test_without_proxmox_nothing_is_called_missing(lab):
    connection(lab, "pbs", "pbs", datastore="backup", storage="pbs")
    lab.main.status.transport = httpx.MockTransport(lambda request: httpx.Response(503))
    found = features(lab)
    assert found["app_updates"]["state"] == "unknown"
    assert one(found["restore_tests"], "The isolated")["state"] == "unknown"
    assert one(found["machines"], "Proxmox answers")["state"] == "missing"


def test_a_known_gap_stays_when_a_later_question_fails(lab, monkeypatch):
    def broken():
        raise ProxmoxError("timeout")

    connection(lab, "pbs", "pbs", datastore="backup", storage="pbs")
    monkeypatch.setattr(lab.main.engine, "image_versions", broken)
    found = features(lab)
    assert found["app_updates"]["needs"][0]["detail"] == "the storage pbs is not in Proxmox yet"
    assert one(found["machines"], "Proxmox")["state"] == "missing"


def test_backups_of_the_machines(lab):
    f = features(lab)["machine_backups"]
    assert f["state"] == "missing" and f["used"]
    on_proxmox(lab, "tank")
    job(lab, "nightly", "vm-backup", "0 2 * * *", storage="tank")  # names its storage: no connection needed
    f = features(lab)["machine_backups"]
    assert f["state"] == "partly" and [n["state"] for n in f["needs"]] == ["ok", "ok", "missing"]
    settings(lab, notifications=[CHANNEL])
    assert features(lab)["machine_backups"]["state"] == "ready"
    step = {"name": "step", "action": "vm-backup", "hosts": {"names": ["web01"]}, "options": {"storage": "tank"}}
    lab.put("/api/job-defs/nightly", json={"id": "nightly", "stages": [{"name": "main", "steps": [step]}],
                                           "triggers": {"schedules": ["0 2 * * *"]}})
    lab.put("/api/vms/web02", json=vm("web02", 22, vmid=102))
    plan = features(lab)["machine_backups"]["needs"][1]
    assert plan["detail"] == "not in any: web02" and not plan["required"]


def test_connections_count_when_they_work(lab):
    assert features(lab)["dns"]["state"] == "unused"
    connection(lab, "home", "pihole", zone="lab.example")
    found = features(lab)
    assert found["dns"]["state"] == "ready" and found["certificates"]["state"] == "unused"  # Pi-hole has no TXT
    lab.main.store.update_integration_state("home", status={"ok": False, "message": "refused", "checked": 1})
    f = features(lab)["dns"]
    assert f["state"] == "missing" and f["needs"][0]["detail"] == "home: refused"
    connection(lab, "cf", "cloudflare", zone="example.org")
    found = features(lab)
    assert found["dns"]["state"] == "ready"  # one that works is enough
    assert one(found["certificates"], "A DNS connection")["state"] == "ok"


def test_schedules_channels_and_the_test_network(lab, tmp_path, monkeypatch):
    found = features(lab)
    assert found["space"]["state"] == "unused" and found["notifications"]["state"] == "unused"
    assert one(found["restore_tests"], "The isolated")["state"] == "missing"
    job(lab, "disks", "space-check", "0 * * * *")
    job(lab, "look", "updates", "0 5 * * *")
    lab.pve.add_restore_net()
    monkeypatch.setattr(restoretest, "CARD_PATH", tmp_path)
    settings(lab, notifications=[{**CHANNEL, "events": ["space_low"]}], public_url="https://proxer.example",
             drift_interval_min=0)
    found = features(lab)
    assert found["space"]["state"] == found["notifications"]["state"] == "ready"
    assert one(found["updates"], "A check")["detail"] == "look"
    assert one(found["updates"], "A notification")["state"] == "missing"  # that channel hears of full disks only
    assert one(found["restore_tests"], "The isolated")["state"] == "ok"
    assert found["drift"]["state"] == "unused"


def test_what_waits_for_an_image(env):  # noqa: F811
    f = features(env)["machines"]
    assert f["state"] == "ready"  # the fake Proxmox has a template
    env.pve.vms.clear()
    assert features(env)["machines"]["state"] == "unused"
    env.put("/api/vms/new01", json=vm("new01", 31))
    f = features(env)["machines"]
    assert f["state"] == "missing" and f["needs"][1]["detail"] == "no image is built yet"


def test_a_limited_account_reads_no_names(team):  # noqa: F811
    c, olga = team
    on_proxmox(c, "tank")
    job(c, "secret-plan", "vm-backup", "0 2 * * *", storage="tank")
    group(c, ["test01"], "read")
    r = olga.get("/api/needs")
    assert [f["id"] for f in r.json()["features"]] == [i for i in FEATURES if i in LIMITED]
    assert not any(word in r.text for word in ("secret-plan", "tank", "prod01"))


def test_every_function_has_its_check():
    assert {n.removeprefix("needs_") for n in vars(Checker) if n.startswith("needs_")} == set(FEATURES)
