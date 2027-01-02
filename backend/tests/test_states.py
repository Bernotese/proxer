"""One state per machine and app (GET /api/states), and what an interrupted run leaves for the next one."""
import time

import pytest
from test_api import WEB, env, run  # noqa: F401 - the fixture is used by name

from proxer.engine.modules import RunResult, StepResult
from proxer.engine.ssh import Result


def states(c, kind="machines"):
    r = c.get("/api/states")
    assert r.status_code == 200, r.text
    return {m.get("name") or m["id"]: m for m in r.json()[kind]}


def state(c, name="web01"):
    return states(c)[name]


class Guest:
    """Every script works, but for one with this text in it."""

    def __init__(self, bad=None, lost=False):
        self.host, self.bad, self.lost, self.scripts = "guest", bad, lost, []

    def run(self, script, timeout=900):
        self.scripts.append(script)
        if self.lost:
            return Result(255, "", "Permission denied (publickey).")
        if "/etc/os-release" in script:
            return Result(0, "ubuntu\n24.04\nnoble\namd64\nweb01\n2\n2048\n", "")
        if self.bad and self.bad in script:
            return Result(1, "", "E: it does not work")
        return Result(0, "", "")


@pytest.fixture
def c(env, monkeypatch):  # noqa: F811
    env.guest = Guest()
    monkeypatch.setattr(env.main.engine, "connect", lambda vm, host: env.guest)
    assert env.put("/api/vms/web01", json=WEB).status_code == 200
    return env


def fresh(c):
    c.main.status._cluster = None  # the list of machines is kept for some seconds


def test_from_new_to_ready_and_back_to_changes(c):
    assert (state(c)["state"], state(c)["next"]) == ("new", "rollout")
    assert run(c, "deploy", "web01")["status"] == "succeeded"
    fresh(c)
    assert (state(c)["state"], state(c)["power"], state(c)["next"]) == ("ready", "running", None)
    vm = c.get("/api/vms/web01").json()["vm"]
    c.put("/api/vms/web01", json={**vm, "cores": 6})
    assert state(c)["state"] == "changes" and state(c)["changes"] == 1
    run(c, "apply", "web01")
    fresh(c)
    assert state(c)["state"] == "restart" and "cores" in state(c)["reason"]
    c.main.engine.open._edit(lambda d: d["web01"]["reboot"].update(at=time.time() - 500))
    assert state(c)["state"] == "ready"  # it was started after the change


def test_a_failed_installation_is_incomplete_until_a_run_finishes_it(c):
    c.guest = Guest(bad="timedatectl")
    job = run(c, "deploy", "web01")
    fresh(c)
    s = state(c)
    assert s["state"] == "incomplete" and s["next"] == "continue" and s["run"] == job["id"]
    assert s["module"] == "timezone" and "timezone" in s["reason"]
    assert c.get("/api/jobs/" + job["id"]).json()["outcome"] == "failed"
    clones = sum("/clone" in str(x) for x in c.pve.calls)
    c.guest = Guest()
    again = run(c, "deploy", "web01")
    assert again["status"] == "succeeded" and sum("/clone" in str(x) for x in c.pve.calls) == clones
    assert state(c)["state"] == "ready"


def test_after_a_cancel_the_state_names_the_module_it_stopped_at(c):
    notes = c.main.engine.open
    notes.begins("web01", "r1", ["docker", "apt", "timezone"])  # kept in the order of the alphabet
    res = RunResult("web01", cancelled=True, done={"timezone"})
    res.results = [StepResult("timezone", "Zone", "ok"), StepResult("apt", "Packages", "changed"),
                   StepResult("docker", "module", "skipped", "cancelled before it")]
    notes.ended("web01", "r1", res)
    assert notes._load()["web01"]["work"]["module"] == "apt"
    res.results.pop(1)
    notes.begins("web01", "r2", [])
    notes.ended("web01", "r2", res)
    assert notes._load()["web01"]["work"]["module"] == "docker"


def test_infrastructure_only_leaves_the_software_open(c):
    run(c, "apply", "web01")
    fresh(c)
    s = state(c)
    assert s["state"] == "changes" and s["next"] == "rollout"
    # the same machine, but the run that made it is not known to have ended well: Proxer stopped in between
    c.main.engine.open._edit(lambda d: d["web01"]["work"].update(run="gone"))
    s = state(c)
    assert s["state"] == "incomplete" and "not set up yet" in s["reason"] and s["next"] == "continue"


def test_what_an_older_version_left_behind_still_reads(c):
    """A note and a run written by 0.25: no work, no outcome. Nothing becomes incomplete by the update."""
    import json

    from proxer.jobs import JobRunner
    job = run(c, "deploy", "web01")
    fresh(c)
    note = c.ws / ".proxer" / "rolled-out.json"
    data = json.loads(note.read_text())
    for e in data.values():
        assert not {"work", "owed", "access", "making"} & set(e)  # a run that did everything leaves none of it
        e.pop("reboot", None)
    note.write_text(json.dumps(data))
    assert state(c)["state"] == "ready"
    f = next((c.ws / ".proxer" / "jobs").glob(f"{job['id']}*.json"))
    old = json.loads(f.read_text())
    assert old.pop("outcome")
    old.pop("end_now", None)
    f.write_text(json.dumps(old))
    again = JobRunner(c.main.runner.root, c.main.engine)
    again.load()
    assert again.jobs[job["id"]].summary()["outcome"] == "succeeded"


def test_no_access(c):
    run(c, "deploy", "web01")
    c.guest = Guest(lost=True)
    assert run(c, "configure", "web01")["status"] == "failed"
    fresh(c)
    s = state(c)
    assert s["state"] == "no_access" and "Permission denied" in s["reason"]
    c.guest = Guest()
    run(c, "check", "web01")
    assert state(c)["state"] == "incomplete"  # the run that did not get in still has to be made up for
    run(c, "configure", "web01")
    assert state(c)["state"] == "ready"


def test_an_interrupted_run(c):
    run(c, "deploy", "web01")
    c.main.engine.open.begins("web01", "gone", ["timezone"])  # and then Proxer stopped
    s = state(c)
    assert s["state"] == "incomplete" and "interrupted" in s["reason"]


def test_a_removed_machine(c):
    run(c, "deploy", "web01")
    c.delete("/api/vms/web01")
    fresh(c)
    assert (state(c)["state"], state(c)["next"]) == ("leftover", "remove")
    for action in ("deploy", "configure", "check", "power"):
        r = c.post("/api/jobs", json={"action": action, "target": "web01", "options": {}})
        assert r.status_code == 422 and "not in the spec" in r.text, action


def test_the_outcome_of_a_run(c):
    first = run(c, "deploy", "web01")
    assert first["outcome"] == "succeeded"
    c.guest = type("Fine", (Guest,), {"run": lambda self, script, timeout=900: Result(
        0, "ubuntu\n24.04\nnoble\namd64\nweb01\n2\n2048\n" if "/etc/os-release" in script else "", "")})()
    assert run(c, "apply", "web01")["outcome"] == "nothing"
    c.put("/api/vms/other", json={**WEB, "name": "other"})
    run(c, "deploy", "other")
    c.delete("/api/vms/other")
    assert run(c, "apply")["outcome"] == "notes"  # other is on Proxmox and not in the spec: a note, not a clean end


def test_an_interruption_while_proxmox_clones(c):
    """Proxer stops between the clone and its tag: the next run finishes that VM instead of leaving it behind."""
    engine = c.main.engine
    real = engine.open.created

    def stop(*a):
        raise RuntimeError("Proxer stopped")
    engine.open.created = stop
    engine.forget_host_key, keep = lambda *a: None, engine.forget_host_key
    assert run(c, "deploy", "web01")["status"] == "failed"
    engine.open.created, engine.forget_host_key = real, keep
    made = [v for v in c.pve.vms.values() if v["config"].get("name") == "web01"]
    assert len(made) == 1 and "proxer" not in (made[0]["config"].get("tags") or "").split(";")
    fresh(c)
    plan = c.get("/api/plan").json()
    assert "finishes" in str(plan)
    assert run(c, "deploy", "web01")["status"] == "succeeded"
    made = [v for v in c.pve.vms.values() if v["config"].get("name") == "web01"]
    assert len(made) == 1 and "proxer" in made[0]["config"]["tags"] and "making" not in made[0]["config"].get(
        "description", "")
    assert engine.open.half_made() == {}


def test_a_half_made_machine_without_a_spec_gets_its_tag(c):
    engine = c.main.engine
    c.pve.add_vm(177, "web09", status="stopped", description="Proxer is making this machine (abc)")
    c.pve.add_vm(178, "web10", status="stopped", description="somebody else's")
    engine.open.making("web09", 177, "Proxer is making this machine (abc)")
    engine.open.making("web10", 178, "Proxer is making this machine (def)")
    engine.tidy_half_made()
    assert c.pve.vms[177]["config"]["tags"] == "proxer" and not c.pve.vms[178]["config"].get("tags")
    assert engine.open.half_made() == {}


# --- the reboot a machine waits for: one answer for every page ---------------------------------
KERNEL = {"newest": "6.12.9", "version": "6.12.8", "running": "6.12.8-amd64", "reboot": True}


@pytest.fixture
def ready(c):
    assert run(c, "deploy", "web01")["status"] == "succeeded"
    fresh(c)
    c.store = c.main.store
    return c


def looked(c, name="web01", *, reboot=False, kernel=None, at=0.0, scanned=0.0, **more):
    """What the last check for updates and the last scan said, seconds from now."""
    now = time.time()
    c.store.save_update(name, {"vm": name, "checked": now + at, "error": None, "summary": {"reboot": reboot}, **more})
    c.store.save_vulns(name, {"vm": name, "checked": now + scanned, "kernel": kernel})


def test_a_kernel_that_only_the_scan_saw_needs_a_reboot_too(ready):
    looked(ready, reboot=True, reboot_packages=["a", "b", "c", "d", "e"])
    s = state(ready)
    assert (s["state"], s["next"]) == ("restart", "restart")
    assert s["restart"] == {"reason": "asked for by a, b, c, d and 1 more", "updates": "asked for by a, b, c, d and 1 more"}
    looked(ready, kernel=KERNEL, scanned=1)  # Debian without reboot-required, found by the scan of the same run
    s = state(ready)
    assert s["state"] == "restart" and s["reason"] == "kernel 6.12.9 is installed, 6.12.8 is still running"
    assert s["restart"]["updates"] == s["reason"]
    looked(ready, kernel=KERNEL, at=5)  # a later check says that it is done
    assert state(ready)["restart"] is None and state(ready)["state"] == "ready"
    looked(ready, kernel=KERNEL, at=5, error="no route to host")  # a failed one says nothing
    assert state(ready)["state"] == "restart"


def test_nothing_waits_once_the_machine_was_started_again(ready):
    looked(ready, reboot=True, kernel=KERNEL, at=-5000, scanned=-4999)
    assert state(ready)["restart"] is None  # the fake VM runs for less than that
    looked(ready, reboot=True)
    for vm in ready.pve.vms.values():
        vm["status"] = "stopped"
    fresh(ready)
    assert state(ready)["restart"] is None  # off: it takes everything over when it starts


def test_a_reboot_stands_beside_other_states_and_names_both_reasons(ready):
    vm = ready.get("/api/vms/web01").json()["vm"]
    ready.put("/api/vms/web01", json={**vm, "cores": 6})
    run(ready, "apply", "web01")
    fresh(ready)
    s = state(ready)
    assert s["restart"] == {"reason": "cores: taken over with the next start", "updates": None}
    looked(ready, reboot=True)
    assert state(ready)["restart"] == {"reason": "cores: taken over with the next start; installed updates ask for it",
                                       "updates": "installed updates ask for it"}
    ready.put("/api/vms/web01", json={**vm, "cores": 6, "memory_mb": 8192})
    s = state(ready)
    assert s["state"] == "changes" and s["next"] == "rollout" and s["restart"]
