"""Fixes from a review of the whole application: a deploy with one machine that fails, the runs that are kept,
and the plan of a machine that names no image."""
import time

from test_api import WEB, env, run  # noqa: F401 - pytest fixture

from proxer.jobs import Job

BROKEN = {"name": "broken01", "image": "debian-12"}  # an image without a template: its plan is an error


def test_deploy_configures_the_machines_its_proxmox_part_worked_for(env):  # noqa: F811
    c = env
    assert c.put("/api/vms/web01", json=WEB).status_code == 200
    assert c.put("/api/vms/broken01", json=BROKEN).status_code == 200

    j = run(c, "deploy")

    assert j["status"] == "failed", "\n".join(j["log"])  # one machine was not created: the run says so
    assert c.get("/api/vms/web01").json()["vm"]["vmid"] == 100
    assert any("apt-get $APT_OPTS install" in s for s in c.guests["web01"].scripts)  # ... and web01 has its software
    assert "broken01" not in c.guests
    assert any(line.startswith("! not configured in this run") and "broken01" in line for line in j["log"])


def test_deploy_of_one_machine_that_fails_configures_nothing(env):  # noqa: F811
    c = env
    assert c.put("/api/vms/broken01", json=BROKEN).status_code == 200

    j = run(c, "deploy", "broken01")

    assert j["status"] == "failed" and not c.guests
    assert not any("no modules to configure" in line for line in j["log"])


def test_deploy_step_of_a_job_configures_the_machines_its_proxmox_part_worked_for(env):  # noqa: F811
    c = env
    assert c.put("/api/vms/web01", json=WEB).status_code == 200
    assert c.put("/api/vms/broken01", json=BROKEN).status_code == 200
    jd = {"id": "roll", "stages": [{"name": "roll", "steps": [
        {"name": "all", "action": "deploy", "hosts": {"all": True}}]}]}
    assert c.put("/api/job-defs/roll?create=true", json=jd).status_code == 200

    jid = c.post("/api/job-defs/roll/run", json={}).json()["id"]
    for _ in range(400):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.05)

    assert j["status"] == "failed", "\n".join(j["log"])
    assert any("apt-get $APT_OPTS install" in s for s in c.guests["web01"].scripts)
    assert "broken01" not in c.guests
    hosts = {e["host"]: e["status"] for e in j["events"] if e["type"] == "step_host"}
    assert hosts == {"broken01": "failed", "web01": "succeeded"}


def test_scheduled_checks_do_not_push_other_runs_out(env, monkeypatch):  # noqa: F811
    from proxer import jobs

    c = env
    monkeypatch.setattr(jobs, "KEEP_ROUTINE", 2)
    runner = c.main.runner
    mine = run(c, "plan")["id"]
    for n in range(5):  # what a drift check every 15 minutes leaves behind
        job = Job(id=f"drift{n}", action="drift", source="schedule", status="succeeded", created=time.time() + n)
        runner.jobs[job.id] = job
        runner._save(job)
    failed = Job(id="driftfailed", action="drift", source="schedule", status="failed", created=time.time() - 60)
    runner.jobs[failed.id] = failed
    runner._save(failed)

    kept = {j.id for j in runner.all()}
    assert kept == {mine, "drift3", "drift4", "driftfailed"}
    assert {p.stem for p in runner.jobs_dir.glob("*.json")} == kept


def test_plan_preview_of_a_machine_without_image_uses_the_default_image(env):  # noqa: F811
    c = env
    r = c.post("/api/plan/preview", json={"name": "new01"})
    assert r.status_code == 200, r.text
    assert [ch["kind"] for ch in r.json()["changes"]] == ["create"], r.json()
