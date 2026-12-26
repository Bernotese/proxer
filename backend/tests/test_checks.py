"""GET /api/checks: every check that repeats in one list, with its switch, its last result and who is told."""
import time

from test_api import WEB, env, run  # noqa: F401 - pytest fixture

from proxer.checks import CHECKS
from proxer.models import NOTIFY_EVENTS, Settings


def rows(c):
    r = c.get("/api/checks")
    assert r.status_code == 200, r.text
    return {x["id"]: x for x in r.json()["checks"]}


def settings(c, **kw):
    r = c.put("/api/settings", json={**c.get("/api/settings").json(), **kw})
    assert r.status_code == 200, r.text


def job(c, ident, action, on=True, cron="0 2 * * *", more=(), **kw):
    hosts = {"all": True}
    steps = [{"name": a, "action": a, "hosts": hosts} for a in (action, *more)]
    r = c.put(f"/api/job-defs/{ident}", json={"id": ident, "name": ident.title(), "enabled": on, "stages": [
        {"name": "s", "steps": steps}], "triggers": {"schedules": [cron] if cron else []}, **kw})
    assert r.status_code == 200, r.text


def test_every_check_names_real_settings_and_events():
    for info in CHECKS.values():
        assert {*info.events} <= {*NOTIFY_EVENTS}
        if info.setting:
            assert info.setting[0] in Settings.model_fields


def test_a_new_workspace(env):  # noqa: F811
    got = rows(env)
    assert list(got) == list(CHECKS)
    assert {k for k, r in got.items() if r["on"]} == {"drift", "services"}
    assert got["drift"]["setting"] == {"key": "drift_interval_min", "value": 15, "unit": "minutes", "max": 10080}
    assert got["drift"]["next"] > time.time() and got["updates"]["next"] is None
    assert got["certificates"]["automatic"] and got["certificates"]["setting"] is None
    assert all(r["last"] is None and r["result"] is None and r["channels"] == [] for r in got.values())


def test_switches_stay_where_they_are(env):  # noqa: F811
    c = env
    settings(c, drift_interval_min=0, updates_interval_hours=24, service_check_interval_min=0)
    got = rows(c)
    assert {k for k, r in got.items() if r["on"]} == {"updates"} and got["updates"]["next"]
    job(c, "disk", "space-check")
    job(c, "nightly", "vm-backup", on=False, more=("upgrade",))
    job(c, "look", "drift", cron=None)
    got = rows(c)
    assert got["space"]["on"] and got["space"]["next"] and got["space"]["jobs"] == [
        {"id": "disk", "name": "Disk", "enabled": True, "schedules": ["0 2 * * *"], "also": []}]
    # switched off, or without a schedule: it is there, and it is not on
    assert not got["backups"]["on"] and got["backups"]["jobs"][0]["also"] == ["upgrade"]
    assert got["backups"]["next"] is None
    assert not got["drift"]["on"] and got["drift"]["jobs"][0]["id"] == "look"


def test_who_is_told(env):  # noqa: F811
    c = env
    c.post("/api/secrets", json={"name": "hooks/a", "value": "http://10.0.0.9/x", "kind": "url"})
    ch = {"type": "webhook", "secret": "hooks/a"}
    settings(c, notifications=[{**ch, "name": "finds", "events": ["drift", "vulns"]},
                               {**ch, "name": "fails", "events": ["run_failed"]}, {**ch, "name": "jobs", "events": []}])
    job(c, "disk", "space-check", notify={"channels": [{"channel": "jobs", "on": ["failure"]}]})
    got = {k: r["channels"] for k, r in rows(c).items()}
    assert got == {"drift": ["finds"], "updates": ["finds"], "services": [], "space": ["fails", "jobs"],
                   "certificates": ["fails"], "backups": ["fails"], "restore-tests": ["fails"]}
    # the job is off: it tells nobody
    job(c, "disk", "space-check", on=False, notify={"channels": [{"channel": "jobs", "on": ["failure"]}]})
    assert rows(c)["space"]["channels"] == ["fails"]


def test_results(env):  # noqa: F811
    c = env
    c.put("/api/vms/web01", json=WEB)
    store, now = c.main.store, time.time()
    store.save_drift({"checked": now, "ok": False, "error": None, "items": [
        {"level": "infra", "vm": "web01", "kind": "update"}, {"level": "guest", "vm": "db", "kind": "unreachable"}]})
    store._save_json("updates.json", {
        "web01": {"checked": now - 60, "error": None, "summary": {"packages": 3, "images_outdated": 1}},
        "gone": {"checked": now, "error": None, "summary": {"packages": 9}}})
    store._save_json("vulns.json", {"web01": {"summary": {"total": 2, "critical": 1, "high": 0}}})
    c.main.engine.space_state.record("web01", [{"name": "/", "percent": 91}], None)
    got = rows(c)
    assert got["drift"]["result"] == {"state": "warn", "text": "1 difference on 1 machine, 1 machine not compared"}
    assert got["drift"]["last"] == {"at": now, "run": None, "status": None}
    assert got["updates"]["result"]["text"] == \
        "4 updates on 1 machine, 2 known vulnerabilities (1 high or critical)"  # a machine that is gone is left out
    assert got["updates"]["last"]["at"] == now - 60
    assert got["space"]["result"] == {"state": "warn", "text": "1 disk almost full"}

    store.save_drift({"checked": now, "ok": False, "error": "no route to 10.0.0.1", "items": []})
    assert rows(c)["drift"]["result"] == {"state": "bad", "text": "Proxmox could not be compared"}


def test_the_last_run_is_linked(env):  # noqa: F811
    c = env
    done = run(c, "drift")
    last = rows(c)["drift"]["last"]
    assert last["run"] == done["id"] and last["status"] == done["status"]


def test_only_for_accounts_that_see_everything(env):  # noqa: F811
    from proxer.access import AccessDenied, check_request
    try:
        check_request({"web01": {"read"}}, "GET", "/api/checks")
    except AccessDenied:
        return
    raise AssertionError("open to a limited account")


def test_a_check_that_saw_only_a_part_is_not_up_to_date(env):  # noqa: F811
    c, store = env, env.main.store
    c.put("/api/vms/web01", json=WEB)
    now, clean = time.time(), {"packages": 0}
    for update, scan, state in (({}, {}, "ok"), ({"apt_error": "no network"}, {}, "warn"),
                                ({"docker_error": "not running"}, {}, "warn"), ({}, {"error": "failed"}, "warn")):
        store._save_json("updates.json", {"web01": {"checked": now, "summary": clean, **update}})
        store._save_json("vulns.json", {"web01": {"checked": now, **scan}})
        got = rows(c)["updates"]["result"]
        assert got["state"] == state
        assert got["text"] == ("Everything is up to date" if state == "ok" else "1 machine not fully checked")
