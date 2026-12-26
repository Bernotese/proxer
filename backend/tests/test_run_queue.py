"""The queue: a run that cannot start waits for the ones before it, when whoever starts it asks for that."""
import threading
import time
from datetime import datetime

import pytest
from test_api import env, run  # noqa: F401 - pytest fixture

from proxer import jobs
from proxer.access import AccessDenied
from proxer.jobs import DONE, JobBusy, JobRunner


@pytest.fixture
def held(env, monkeypatch):  # noqa: F811
    """The API with a plan that takes until ``c.go`` is set; ``c.order``: what started, in this order."""
    c = env
    c.go, c.order = threading.Event(), []
    e = c.main.engine
    real_plan = e.plan

    def plan(*a, **kw):
        c.order.append("plan")
        assert c.go.wait(20)
        return real_plan(*a, **kw)

    def configure(r, names=None, check_only=False, **kw):
        c.order.append(names[0] if names else "all")
        return []

    monkeypatch.setattr(e, "plan", plan)
    monkeypatch.setattr(e, "configure", configure)
    yield c
    c.go.set()
    until(lambda: not c.main.runner.busy())


def until(what, seconds=20):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def post(c, act, target=None, queue=True, **options):
    return c.post("/api/jobs", json={"action": act, "target": target, "options": options, "queue": queue})


def start(c, *a, **kw):
    r = post(c, *a, **kw)
    assert r.status_code == 200, r.text
    return r.json()


def job(c, jid):
    return c.get(f"/api/jobs/{jid}").json()


def test_runs_wait_and_start_in_order(held):
    c = held
    first = start(c, "plan")
    assert not first["waiting"] and first["position"] is None and first["waits_for"] is None
    a, b = start(c, "check", "web01"), start(c, "check", "web02")
    assert a["status"] == "queued" and a["waiting"] and a["position"] == 1 and a["started"] is None
    assert a["waits_for"] == {"id": first["id"], "action": "plan", "target": None}
    assert b["position"] == 2 and b["waits_for"] == {"id": a["id"], "action": "check", "target": "web01"}
    listed = {j["id"]: j for j in c.get("/api/jobs").json()}
    assert (listed[b["id"]]["position"], listed[b["id"]]["waits_for"]["id"]) == (2, a["id"])
    assert job(c, b["id"])["position"] == 2
    until(lambda: c.order == ["plan"])

    c.go.set()

    until(lambda: job(c, b["id"])["status"] in DONE)
    assert c.order == ["plan", "web01", "web02"]
    one, two = job(c, a["id"]), job(c, b["id"])
    assert one["status"] == two["status"] == "succeeded" and one["finished"] <= two["started"]
    assert not one["waiting"] and one["position"] is None and one["waits_for"] is None


def test_without_queue_a_busy_runner_still_refuses(held):
    c = held
    first = start(c, "plan", queue=False)
    r = post(c, "check", "web01", queue=False)
    assert r.status_code == 409
    assert r.json() == {"detail": "another job is still running",
                        "job": {"id": first["id"], "action": "plan", "target": None}}
    assert c.post("/api/jobs", json={"action": "check", "target": "web01"}).status_code == 409
    with pytest.raises(JobBusy):  # the scheduler and the certificates
        c.main.runner.submit("check", "web01")
    assert c.main.runner.waiting() == []


def test_a_waiting_run_is_taken_back(held):
    c = held
    start(c, "plan")
    a, b = start(c, "check", "web01"), start(c, "check", "web02")
    assert c.post(f"/api/jobs/{a['id']}/cancel").json() == {"ok": True}
    gone = job(c, a["id"])
    assert gone["status"] == "cancelled" and gone["started"] is None and gone["finished"] and not gone["waiting"]
    assert any("had not started" in line for line in gone["log"])
    assert job(c, b["id"])["position"] == 1  # the others move up
    assert c.post(f"/api/jobs/{a['id']}/cancel").status_code == 409
    c.go.set()
    until(lambda: job(c, b["id"])["status"] in DONE)
    assert c.order == ["plan", "web02"]
    rows = [e for e in c.get("/api/audit").json()["entries"] if e.get("run") == a["id"]]
    assert "cancelled" in {e["outcome"] for e in rows}, rows


def test_the_queue_has_an_end(held, monkeypatch):
    c = held
    monkeypatch.setattr(jobs, "MAX_WAITING", 2)
    first = start(c, "plan")
    start(c, "check", "web01")
    start(c, "check", "web02")
    r = post(c, "check", "web03")
    assert r.status_code == 409 and r.json()["job"]["id"] == first["id"]
    assert len(c.main.runner.waiting()) == 2


def test_the_same_run_does_not_wait_twice(held):
    c = held
    start(c, "plan")
    a = start(c, "check", "web01")
    assert start(c, "check", "web01")["id"] == a["id"]
    assert start(c, "configure", "web02")["id"] != a["id"]
    assert start(c, "plan")["id"] == start(c, "plan")["id"]
    on = start(c, "power", "web03", action="start")
    off = start(c, "power", "web03", action="shutdown")
    again = start(c, "power", "web03", action="start")  # not the first one: it would end switched off
    assert len({on["id"], off["id"], again["id"]}) == 3
    for j in c.main.runner.waiting():
        c.post(f"/api/jobs/{j.id}/cancel")


def test_jobs_and_reruns_wait_and_a_deleted_job_does_not_start(held):
    c = held
    for name in ("one", "two"):
        jd = {"id": name, "stages": [{"name": "s", "steps": [{"name": "p", "action": "plan"}]}]}
        assert c.put(f"/api/job-defs/{name}?create=true", json=jd).status_code == 200
    first = start(c, "plan")
    assert c.post("/api/job-defs/one/run", json={}).status_code == 409
    one = c.post("/api/job-defs/one/run", json={"queue": True}).json()
    two = c.post("/api/job-defs/two/run", json={"queue": True}).json()
    assert (one["position"], two["position"]) == (1, 2)
    assert c.post(f"/api/jobs/{first['id']}/rerun").status_code == 409
    again = c.post(f"/api/jobs/{first['id']}/rerun", json={"queue": True}).json()
    assert again["position"] == 3 and again["rerun_of"] == first["id"]
    assert c.delete("/api/job-defs/two").status_code == 200
    c.go.set()
    until(lambda: job(c, again["id"])["status"] in DONE)
    assert job(c, one["id"])["status"] == "succeeded"
    gone = job(c, two["id"])
    assert gone["status"] == "failed" and "was deleted while this run waited" in "\n".join(gone["log"])


def test_rights_are_asked_again_when_a_waiting_run_starts(held, monkeypatch):
    c = held
    start(c, "plan")
    a = start(c, "check", "web01")

    def check(*_):
        raise AccessDenied("no longer yours")

    monkeypatch.setattr(jobs, "check_run", check)
    c.go.set()
    until(lambda: job(c, a["id"])["status"] in DONE)
    assert job(c, a["id"])["status"] == "failed" and "web01" not in c.order


def test_a_restart_ends_what_waited(held):
    c = held
    first = start(c, "plan")
    a = start(c, "check", "web01")
    fresh = JobRunner(c.main.runner.root, c.main.engine)
    fresh.load()
    assert {j.id for j in fresh.interrupted} == {first["id"], a["id"]}
    assert fresh.jobs[a["id"]].status == "failed" and "had not started" in fresh.jobs[a["id"]].lines[-1]
    assert "while this job was running" in fresh.jobs[first["id"]].lines[-1]
    assert not fresh.busy() and fresh.waiting() == []


def test_a_schedule_that_was_due_first_goes_first(held):
    c = held
    s = c.get("/api/settings").json()
    assert c.put("/api/settings", json={**s, "drift_interval_min": 0}).status_code == 200
    jd = {"id": "nightly", "stages": [{"name": "s", "steps": [
        {"name": "c", "action": "check", "hosts": {"names": ["web09"]}}]}], "triggers": {"schedules": ["0 3 1 1 *"]}}
    assert c.put("/api/vms/web09", json={"name": "web09"}).status_code == 200
    assert c.put("/api/job-defs/nightly?create=true", json=jd).status_code == 200
    sched, runner = c.main.scheduler, c.main.runner
    start(c, "plan")
    sched.pending["job:nightly:0"] = datetime.now().timestamp() - 60
    assert sched.run_due(datetime.now()) == []  # busy: it waits for the runner, as always
    a = start(c, "check", "web01")
    c.go.set()
    until(lambda: job(c, a["id"])["status"] in DONE)
    assert c.order == ["plan", "web09", "web01"] and sched.pending == {}
    assert [j.source for j in runner.all() if j.job_def == "nightly"] == ["schedule"]


def test_many_starts_at_once_never_run_together(env, monkeypatch):  # noqa: F811
    c = env
    going, most, lock = 0, 0, threading.Lock()

    def configure(r, names=None, **kw):
        nonlocal going, most
        with lock:
            going += 1
            most = max(most, going)
        time.sleep(0.01)
        with lock:
            going -= 1
        return []

    monkeypatch.setattr(c.main.engine, "configure", configure)
    runner, out = c.main.runner, []
    threads = [threading.Thread(target=lambda n=n: out.append(runner.submit("check", f"m{n}", queue=True)))
               for n in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    until(lambda: all(j.status in DONE for j in out))
    assert most == 1 and {j.status for j in out} == {"succeeded"} and len({j.id for j in out}) == 12
