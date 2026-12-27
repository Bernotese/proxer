"""The space check: reading df and the storages of Proxmox, what is new, the job step, its messages and the API."""
import time

import pytest
from test_api import env  # noqa: F401

from proxer.engine import space
from proxer.engine.ssh import LocalConnection, Result
from proxer.models import JobDef, check_options
from proxer.notifications import _space_as_before, run_events

DF = """Filesystem                1024-blocks      Used Available Capacity Mounted on
/dev/sda1                    10000000   {used}   {free}      91% /
tmpfs                          500000    500000         0     100% /run
/dev/loop0                      60000     60000         0     100% /snap/core/1
overlay                      10000000   9000000    900000      91% /var/lib/docker/overlay2/x/merged
/dev/sdb1                    20000000   1000000  19000000       5% /srv/my data
/dev/sdb1                    20000000   1000000  19000000       5% /srv/my data/again
rpool/ROOT/pve-1             zfs-is-in-the-next-lines
"""
ROWS = {"/dev/sda1": "ext4", "tmpfs": "tmpfs", "/dev/loop0": "squashfs", "overlay": "overlay", "/dev/sdb1": "xfs"}


def df(used=9_100_000, free=900_000):
    out = []
    for line in DF.format(used=used, free=free).splitlines():
        device, rest = line.split(None, 1)
        out.append(f"{device} {ROWS[device]} {rest}" if device in ROWS else line)
    return "\n".join(out)


class Guest:
    host = "10.0.0.5"

    def __init__(self, res):
        self.res = res

    def run(self, script, timeout=0):
        assert "df -PkT" in script
        return self.res


def test_df():
    got = space.parse_df(df())
    assert [(d["name"], d["type"], d["percent"]) for d in got] == [("/", "ext4", 91), ("/srv/my data", "xfs", 5)]
    assert got[0]["size"] == 10_000_000 * 1024 and got[0]["free"] == 900_000 * 1024
    # datasets of one pool share its space: the one that uses most stands for it
    zfs = "rpool/a zfs 1000 100 900 10% /a\nrpool/b zfs 1900 1000 900 53% /b\ntank/x zfs 1000 500 500 50% /x"
    assert [d["name"] for d in space.parse_df(zfs)] == ["/b", "/x"]
    assert [d["id"] for d in space.parse_df(zfs)] == ["zfs:rpool", "zfs:tank"]
    quota = space.parse_df(zfs + "\nrpool/q zfs 100 90 10 90% /q")
    assert {d["name"]: d["id"] for d in quota} == {"/b": "zfs:rpool", "/q": "zfs:rpool:/q", "/x": "zfs:tank"}
    # reserved blocks: full for everybody but root
    assert space.parse_df("/dev/sda1 ext4 1000 950 -50 100% /")[0]["percent"] == 100
    assert space.percent(849, 151) == 84 and space.percent(0, 0) == 0


def test_ask_this_machine_and_one_that_is_gone():
    disks, error = space.ask(LocalConnection())
    assert error is None or not disks  # a container may have nothing but an overlay
    assert space.ask(Guest(Result(255, "", "gone"))) == ([], "not reachable over SSH")
    assert space.ask(Guest(Result(0, "", ""))) == ([], "df shows no disk")


def test_storages():
    def st(name, node="pve", **kw):
        return {"type": "storage", "storage": name, "node": node, "status": "available", "disk": 90, "maxdisk": 100,
                **kw}

    rows, silent = space.storages([st("local"), st("nas", status="unknown"), {"type": "node", "node": "pve"}])
    assert [(r["name"], r["percent"]) for r in rows] == [("local", 90)] and silent == ["nas"]
    rows, silent = space.storages([st("local"), st("local", "pve2"), st("nas", shared=1, status="unknown"),
                                   st("nas", "pve2", shared=1)])
    assert [r["name"] for r in rows] == ["nas", "pve/local", "pve2/local"] and silent == []


def test_a_problem_is_new_once(tmp_path):
    s = space.SpaceState(tmp_path / "space.json")

    def at(percent, limit=85):
        d = s.record("web", [{"name": "/", "percent": percent}], None, limit)["disks"][0]
        return d["full"], d["new"], d["low"]

    assert at(84) == (False, False, False)
    assert at(85) == (True, True, True)
    assert at(90) == (True, False, True)
    assert at(84) == (False, False, True)  # around the limit is not solved yet
    assert at(86) == (True, False, True)
    assert at(83) == (False, False, False)
    assert at(86) == (True, True, True)
    assert s.record("web", [], "gone")["new_error"] and not s.record("web", [], "gone")["new_error"]
    assert s.load()["machines"]["web"]["disks"][0]["percent"] == 86  # what was read last stays
    assert at(86) == (True, False, True)
    s.forget("web")
    assert s.load()["machines"] == {}


def test_two_limits_and_a_pool_with_another_dataset_in_front(tmp_path):
    s = space.SpaceState(tmp_path / "space.json")

    def at(limit, percent=90, name="/a"):
        d = s.record("web", [{"id": "zfs:rpool", "name": name, "percent": percent}], None, limit)["disks"][0]
        return d["new"], d["low"], d["limit"]

    assert at(85) == (True, True, 85)
    assert at(95) == (False, True, 85)  # the other job does not take the alarm back
    assert at(85, name="/b") == (False, True, 85)
    assert at(95, 84) == (False, True, 85) and at(95, 83) == (False, False, 95)
    assert at(85) == (True, True, 85)


def test_options():
    assert check_options("space-check", {"max_used": 90, "storages": False}) == {"max_used": 90, "storages": False}
    for bad in ({"max_used": 100}, {"max_used": "90"}, {"limit": 3}):
        with pytest.raises(ValueError):
            check_options("space-check", bad)


@pytest.fixture
def app(env):  # noqa: F811
    c, main = env, env.main
    c.guest = Guest(Result(0, df(), ""))
    main.engine.connect = lambda vm, host: c.guest
    # what a run does with the power state of a VM is not the subject here
    main.engine._not_now = lambda vm, client: (None, None) if vm.started else ("not started in the spec", None)
    for name, last, on in (("web", 5, True), ("db", 6, True), ("old", 7, False)):
        vm = {"name": name, "vmid": 120 + last, "started": on, "baseline": False, "networks": [
            {"bridge": "vmbr0", "mode": "static", "address": f"10.0.0.{last}/24", "gateway": "10.0.0.1"}]}
        assert c.post("/api/vms", json=vm).status_code == 201
    return c


def wait(c, r):
    assert r.status_code == 200, r.text
    while (j := c.get(f"/api/jobs/{r.json()['id']}").json())["status"] in ("queued", "running"):
        time.sleep(0.02)
    return j


def save_job(c, options, hosts=None):
    r = c.put("/api/job-defs/disk-space", json={"id": "disk-space", "stages": [{"name": "s", "steps": [
        {"name": "space", "action": "space-check", "hosts": hosts or {"all": True}, "options": options}]}],
        "triggers": {"schedules": ["0 * * * *"]}})
    assert r.status_code == 200, r.text


def test_create_only(app):
    save_job(app, {})
    jd = app.get("/api/job-defs/disk-space").json()["job"]
    r = app.put("/api/job-defs/disk-space?create=true", json=jd | {"name": "other"})
    assert r.status_code == 409 and app.get("/api/job-defs/disk-space").json()["job"]["name"] != "other"
    assert app.put("/api/job-defs/two?create=true", json=jd | {"id": "two"}).status_code == 200


def test_run_by_hand(app):
    c = app
    assert c.get("/api/space").json() == {"machines": [], "storages": None, "jobs": []}
    j = wait(c, c.post("/api/jobs", json={"action": "space-check", "target": "web"}))
    assert j["status"] == "failed" and any("web · /: 91% used" in x for x in j["log"])
    got = c.get("/api/space").json()
    assert [m["name"] for m in got["machines"]] == ["web"] and got["storages"] is None
    assert got["machines"][0]["disks"][0]["low"] and not got["machines"][0]["disks"][1]["low"]
    j = wait(c, c.post("/api/jobs", json={"action": "space-check", "options": {"max_used": 95}}))
    assert j["status"] == "succeeded", j["log"]
    got = c.get("/api/space").json()
    assert sorted(m["name"] for m in got["machines"]) == ["db", "web"]
    assert got["storages"]["disks"] and all(d["percent"] == 40 for d in got["storages"]["disks"])
    assert c.delete("/api/vms/web").status_code == 200
    assert [m["name"] for m in c.get("/api/space").json()["machines"]] == ["db"]


def test_a_machine_that_cannot_be_asked_says_why_in_its_event(app):
    """The run page reads the reason of a failed run from its events, not from the log."""
    c = app
    c.guest.res = Result(1, "", "df: cannot read table of mounted file systems")
    j = wait(c, c.post("/api/jobs", json={"action": "space-check", "target": "web", "options": {"storages": False}}))
    errors = [e for e in j["events"] if e["type"] == "space" and e["status"] == "error"]
    assert j["status"] == "failed" and len(errors) == 1 and errors[0]["vm"] == "web" and errors[0]["error"]
    assert any(errors[0]["error"] in x for x in j["log"])


def test_the_step_in_a_job(app):
    c = app
    save_job(c, {"max_used": 95})
    assert c.get("/api/space").json()["jobs"] == [
        {"id": "disk-space", "name": "disk-space", "enabled": True, "schedules": ["0 * * * *"]}]
    j = wait(c, c.post("/api/job-defs/disk-space/run", json={}))
    step = j["pipeline"]["stages"][0]["steps"][0]
    assert j["status"] == "succeeded" and step["host_status"]["web"] == "succeeded" and step["skipped_hosts"] == ["old"]
    assert any("Proxmox storages" in x for x in j["log"])
    # only the storages are over the limit
    c.guest.res = Result(0, df(1_000_000, 9_000_000), "")
    save_job(c, {"max_used": 30})
    j = wait(c, c.post("/api/job-defs/disk-space/run", json={}))
    step = j["pipeline"]["stages"][0]["steps"][0]
    assert j["status"] == "failed" and set(step["host_status"].values()) == {"succeeded", "skipped"}
    save_job(c, {"max_used": 30, "storages": False})
    assert wait(c, c.post("/api/job-defs/disk-space/run", json={}))["status"] == "succeeded"
    # a step for the storages alone matches no machine
    save_job(c, {"max_used": 30}, {"all": False})
    assert wait(c, c.post("/api/job-defs/disk-space/run", json={}))["status"] == "failed"


def test_one_message_until_there_is_space_again(app):
    c, main = app, app.main
    s = c.get("/api/settings").json()
    s["notifications"] = [
        {"type": "ntfy", "name": "new", "url": "https://ntfy.sh", "topic": "a", "events": ["run_failed", "space_low"]},
        {"type": "ntfy", "name": "old", "url": "https://ntfy.sh", "topic": "b", "events": ["run_failed"]}]
    assert c.put("/api/settings", json=s).status_code == 200
    told = []
    main.notifier._enqueue = lambda ch, msg: told.append((ch.name, msg))
    save_job(c, {})
    jd = JobDef.model_validate(c.get("/api/job-defs/disk-space").json()["job"])

    def scheduled():
        told.clear()
        run = main.runner.submit_pipeline(jd, source="schedule")
        while run.status in ("queued", "running"):
            time.sleep(0.02)
        return run

    run = scheduled()
    assert run.status == "failed" and len(run_events(run, "failed")["space_low"]) == 2
    assert list(run_events(run, "cancelled")) == ["space_low"]
    assert [n for n, _ in told] == ["new", "old"]
    assert told[0][1].title.startswith("Disk almost full: ") and "web / (91%)" in told[0][1].title
    assert scheduled().status == "failed" and told == []
    c.guest.res = Result(255, "", "gone")
    assert scheduled().status == "failed" and [n for n, _ in told] == ["new", "old"]
    assert scheduled().status == "failed" and told == []
    # a failure that no finding explains is told
    run = scheduled()
    run.pipeline["stages"][0]["steps"][0]["host_status"]["gone"] = "failed"
    assert not _space_as_before(run)
    c.guest.res = Result(0, df(1_000_000, 9_000_000), "")
    assert scheduled().status == "succeeded" and told == []
    c.guest.res = Result(0, df(), "")
    assert scheduled().status == "failed" and len(told) == 2
