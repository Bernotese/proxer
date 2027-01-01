"""Backups of several machines in one task, and the backup jobs in Proxmox (engine/backupjobs.py)."""
from __future__ import annotations

import time
from datetime import datetime

import pytest
from test_api import env, run  # noqa: F401 - env is a pytest fixture
from test_backups import add_vm, c, fleet, pbs, text  # noqa: F401 - fixtures

from proxer.engine import backupjobs, backups
from proxer.engine.backupjobs import calendar, differs, load, may_manage, rights_command, zone_suffix

RIGHTS = {"/": {"VM.Backup": 1, "Sys.Audit": 0, "Sys.Modify": 0}, "/storage/pbs": {"Datastore.Allocate": 1}}


@pytest.fixture
def lab(fleet, monkeypatch):  # noqa: F811
    add_vm(fleet, "web02", 13, 102)
    monkeypatch.setattr(backupjobs, "zone_suffix", lambda now: "")
    monkeypatch.setattr(backups, "WAIT_FOR_PROXMOX", -3600.0)
    return fleet


def job(c, job_id="nightly", schedules=("0 2 * * *",), hosts=None, more=(), **extra):  # noqa: F811
    r = c.put(f"/api/job-defs/{job_id}", json={
        "id": job_id, "name": job_id, "triggers": {"schedules": list(schedules)}, "stages": [{"name": "s", "steps": [
            {"name": "b", "action": "vm-backup", "hosts": hosts or {"all": True}}, *more]}], **extra})
    assert r.status_code == 200, r.text


def sync(c, **body):  # noqa: F811
    r = c.post("/api/backups/proxmox-jobs", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def due(c, job_id="nightly"):  # noqa: F811
    """What the scheduler does when the time has come."""
    jd = c.main.store.get_jobdef(job_id)
    started = c.main.runner.submit_pipeline(jd, source="schedule", actor="scheduler", params={})
    for _ in range(600):
        j = c.get(f"/api/jobs/{started.id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.02)
    raise AssertionError(text(j))


def every_minute(c):  # noqa: F811
    c.pve.permissions = RIGHTS
    job(c, schedules=["* * * * *"])
    assert sync(c)["state"] == "ok"


# --- one task for several machines ---------------------------------------------------------------------------------
def test_one_task_for_all_machines(lab):
    j = run(lab, "vm-backup")
    assert j["status"] == "succeeded", text(j)
    sent, = lab.pve.data_for("POST", "/vzdump")
    assert sent["vmid"] == "101,102"
    assert "✔ web01: backed up in 9 s" in text(j) and "✔ web02: backed up in 9 s" in text(j)


def test_a_missing_right_on_one_machine_leaves_the_others(lab):
    lab.pve.backup_errors[101] = ("Permission check failed (/vms/101, VM.Backup)", [])
    j = run(lab, "vm-backup")
    assert j["status"] == "failed" and "✘ web01: Proxer may not back up this machine" in text(j)
    assert "✔ web02" in text(j)
    assert [x["vmid"] for x in lab.pve.data_for("POST", "/vzdump")] == ["101,102", "102"]


def test_a_job_step_shows_every_machine(lab):
    lab.pve.backup_errors[102] = ("job errors", ["ERROR: Backup of VM 102 failed - no space left"])
    job(lab)
    j = due(lab)
    step = j["pipeline"]["stages"][0]["steps"][0]
    assert step["host_status"] == {"web01": "succeeded", "web02": "failed", "pbs": "skipped", "new01": "skipped"}
    assert len(lab.pve.data_for("POST", "/vzdump")) == 1


# --- cron in the words of Proxmox ----------------------------------------------------------------------------------
@pytest.mark.parametrize("cron,event", [
    ("0 2 * * *", "02:00"), ("*/15 * * * *", "*:0/15"), ("30 */6 * * *", "0/6:30"), ("30 3 * * 1-5", "mon..fri 03:30"),
    ("0 4 * * 0", "sun 04:00"), ("0 4 * * 7,6", "sat,sun 04:00"), ("0 2 1,15 * *", "*-01,15 02:00"),
    ("0 2 1 1,7 *", "01,07-01 02:00"), ("@daily", "03:00"), ("* * * * *", "*:*"), ("0 1,2,3 * * *", "01,02,03:00")])
def test_calendar(cron, event):
    assert calendar(cron) == event


@pytest.mark.parametrize("cron", ["0 2 1 * 1", ",".join(str(m) for m in range(60) if m % 4) + " 2 * * *"])
def test_a_schedule_proxmox_has_no_words_for(cron):
    with pytest.raises(ValueError):
        calendar(cron)


def test_clocks(monkeypatch):
    berlin = {"timezone": "Europe/Berlin", "time": 1000, "localtime": 1000 + 3600}
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        assert zone_suffix(berlin) == " UTC"
        assert zone_suffix({"timezone": "Etc/UTC", "time": 5, "localtime": 5}) == ""
        monkeypatch.setenv("TZ", "CET-1")
        time.tzset()
        assert zone_suffix(berlin) == ""
        assert zone_suffix({"timezone": "Asia/Tokyo", "time": 0, "localtime": 9 * 3600}) is None
    finally:
        monkeypatch.undo()
        time.tzset()


# --- rights --------------------------------------------------------------------------------------------------------
def test_rights():
    assert may_manage(RIGHTS, ["pbs"]) and not may_manage(RIGHTS, ["other"])
    assert may_manage({"/": dict.fromkeys(("Sys.Audit", "Sys.Modify", "Datastore.Allocate"), 1)}, ["pbs"])
    # on / but not handed down: that is no right on a storage
    assert not may_manage({"/": dict.fromkeys(("Sys.Audit", "Sys.Modify", "Datastore.Allocate"), 0)}, ["pbs"])
    cmd = rights_command("proxer@pve!proxer=secret", ["pbs"])
    assert "secret" not in cmd and "pveum acl modify / --tokens 'proxer@pve!proxer' --roles ProxerBackupJobs " \
                                   "--propagate 0" in cmd
    assert all("--propagate 0" in x for x in cmd.splitlines() if " modify / " in x)


def test_without_the_rights_nothing_changes(lab):
    job(lab)
    d = sync(lab)
    assert d["state"] == "rights" and d["jobs"] == [] and "/storage/pbs" in d["command"]
    assert not [x for x in lab.pve.calls if x[0] != "GET" and "/cluster/backup" in x[1]]
    assert due(lab)["status"] == "succeeded"  # Proxer starts it, as before
    assert len(lab.pve.data_for("POST", "/vzdump")) == 1


# --- the job in Proxmox --------------------------------------------------------------------------------------------
def test_the_job_follows_the_definition(lab):
    c = lab  # noqa: F811
    c.pve.permissions = RIGHTS
    c.pve.backup_jobs["mine"] = {"vmid": "900", "storage": "pbs", "schedule": "05:00"}
    job(c)
    d = sync(c)
    assert d["state"] == "ok", d
    row, = d["jobs"]
    assert row["id"] == "proxer-nightly" and row["machines"] == ["web01", "web02"] and row["schedule"] == "02:00"
    made = c.pve.backup_jobs["proxer-nightly"]
    assert made["vmid"] == "101,102" and made["remove"] == "0" and made["enabled"] == "1"
    # what somebody set in Proxmox stays, what Proxer keeps comes back
    made.update(mailto="me@example.org", schedule="09:00")
    job(c, schedules=["30 4 * * *"], hosts={"names": ["web01"]})
    sync(c)
    assert made["vmid"] == "101" and made["schedule"] == "04:30" and made["mailto"] == "me@example.org"
    writes = len([x for x in c.pve.calls if x[0] in ("POST", "PUT") and "/cluster/backup" in x[1]])
    sync(c)
    assert writes == len([x for x in c.pve.calls if x[0] in ("POST", "PUT") and "/cluster/backup" in x[1]])
    job(c, enabled=False)
    sync(c)
    assert made["enabled"] == "0"
    assert c.delete("/api/job-defs/nightly").status_code == 200
    assert sync(c)["state"] == "none" and list(c.pve.backup_jobs) == ["mine"]


def test_switched_off(lab):
    c = lab  # noqa: F811
    c.pve.permissions = RIGHTS
    job(c)
    sync(c)
    assert c.pve.backup_jobs
    d = sync(c, enabled=False)
    assert d["state"] == "off" and not c.pve.backup_jobs and not c.get("/api/settings").json()["proxmox_backup_jobs"]
    # a settings form that does not know the switch leaves it
    st = {k: v for k, v in c.get("/api/settings").json().items() if k != "proxmox_backup_jobs"}
    assert c.put("/api/settings", json=st).status_code == 200
    assert c.get("/api/backups").json()["proxmox_jobs"]["enabled"] is False
    assert sync(c, enabled=True)["state"] == "ok" and c.pve.backup_jobs


def test_a_foreign_job_with_the_same_id_is_left_alone(lab):
    c = lab  # noqa: F811
    c.pve.permissions = RIGHTS
    c.pve.backup_jobs["proxer-nightly"] = {"vmid": "900", "storage": "pbs", "schedule": "05:00"}
    job(c)
    d = sync(c)
    assert d["state"] == "error" and "not Proxer's" in d["error"] and d["jobs"] == []
    assert c.pve.backup_jobs["proxer-nightly"]["vmid"] == "900"


def test_what_proxer_starts_itself(lab):
    c = lab  # noqa: F811
    c.pve.permissions = RIGHTS
    job(c, "mixed", more=[{"name": "p", "action": "pbs-check"}])
    job(c, "both", schedules=["0 2 1 * 1"])
    job(c, "new", hosts={"names": ["new01"]})
    job(c, "hand", schedules=[])
    d = sync(c)
    assert d["state"] == "ok" and d["jobs"] == [] and {x["job"] for x in d["own"]} == {"mixed", "both", "new"}


def test_proxmox_is_down(lab):
    c = lab  # noqa: F811
    c.pve.permissions = RIGHTS
    job(c)
    sync(c)
    c.pve.status_code = 500
    d = sync(c)
    assert d["state"] == "error" and len(d["jobs"]) == 1  # it is still there


def test_differs_reads_what_proxmox_leaves_out():
    want = {"vmid": "101,102", "storage": "pbs", "mode": "snapshot", "schedule": "02:00", "enabled": "1",
            "remove": "0", "comment": "x"}
    have = {"vmid": "102,101", "storage": "pbs", "schedule": "02:00", "remove": 0, "comment": "x"}
    assert differs(want, have) == {} and differs(want, {**have, "enabled": 0}) == {"enabled": "1"}


# --- the scheduled run of Proxer -----------------------------------------------------------------------------------
def test_a_scheduled_run_follows_the_task_of_proxmox(lab):
    c = lab  # noqa: F811
    every_minute(c)
    c.pve.backup_errors[102] = ("job errors", ["ERROR: Backup of VM 102 failed - no space left"])
    c.pve.run_backup_job("proxer-nightly")
    j = due(c)
    assert j["status"] == "failed", text(j)
    assert "Proxmox runs the backup job on pve: web01, web02" in text(j)
    assert "✔ web01: backed up" in text(j) and "✘ web02: the backup failed" in text(j)
    assert c.pve.data_for("POST", "/vzdump") == []
    assert j["pipeline"]["stages"][0]["steps"][0]["host_status"]["web02"] == "failed"
    # started by hand it is Proxer's own task
    c.pve.backup_errors.clear()
    assert run(c, "vm-backup")["status"] == "succeeded" and len(c.pve.data_for("POST", "/vzdump")) == 1


def test_a_machine_the_job_does_not_hold_yet(lab):
    c = lab  # noqa: F811
    every_minute(c)
    c.pve.run_backup_job("proxer-nightly")
    add_vm(c, "web03", 14, 103)
    j = due(c)
    assert j["status"] == "succeeded" and "not in the backup job of Proxmox yet: web03" in text(j), text(j)
    assert [x["vmid"] for x in c.pve.data_for("POST", "/vzdump")] == ["103"]


def test_proxmox_did_not_start_it(lab):
    c = lab  # noqa: F811
    every_minute(c)
    c.pve._vzdump({"vmid": "101", "storage": "pbs"}, user="root@pam")  # somebody's own backup of one of them
    j = due(c)
    assert j["status"] == "succeeded" and "Proxmox did not start its backup job, so Proxer does it" in text(j)
    assert [x["vmid"] for x in c.pve.data_for("POST", "/vzdump")] == ["101,102"]


def test_when_it_was_due(lab):
    c = lab  # noqa: F811
    c.pve.permissions = RIGHTS
    job(c, schedules=["10 2 * * *"])
    sync(c)

    class Run:
        source, job_def = "schedule", "nightly"
        created = datetime(2026, 5, 4, 2, 31, 7).timestamp()

    found = backupjobs.scheduled(c.main.store, Run)
    assert found.due == datetime(2026, 5, 4, 2, 10).timestamp() and found.vmids == {101, 102}
    Run.source = "manual"
    assert backupjobs.scheduled(c.main.store, Run) is None


def test_the_tick_syncs_after_a_change(lab, monkeypatch):
    c, jobs, done = lab, lab.main.backup_jobs, []  # noqa: F811
    monkeypatch.setattr(jobs, "sync", lambda: done.append(1))

    def tick():
        jobs.tick()
        time.sleep(0.1)
        return len(done)

    assert tick() == 1 and tick() == 1
    job(c)
    assert tick() == 2
    assert load(c.main.store) == {}


def test_only_admins_write(lab):
    c = lab  # noqa: F811
    from test_security import _login
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    with _login(c, "olga", "olga-password") as olga:
        assert olga.post("/api/backups/proxmox-jobs", json={}).status_code == 403
        assert olga.get("/api/backups").json()["proxmox_jobs"]["state"] == "none"


def test_the_kind_of_a_storage_only_the_second_node_has():
    class Cluster:
        def get(self, path, **_):
            return {"/nodes": [{"node": "a", "status": "online"}, {"node": "b", "status": "online"},
                               {"node": "c", "status": "offline"}],
                    "/nodes/a/storage": [{"storage": "local", "type": "dir"}],
                    "/nodes/b/storage": [{"storage": "big", "type": "nfs"}, {"storage": "pbs", "type": "pbs"}]}[path]
    packed = backupjobs.BackupJobs._packed
    assert packed(Cluster(), "big") == {"compress": "zstd"} and packed(Cluster(), "pbs") == {}
