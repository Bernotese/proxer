"""The run vm-restore: a machine goes back to one of its backups, and nothing is lost that no backup holds."""
from __future__ import annotations

import time

import pytest
from test_access import group
from test_access import vm as machine
from test_api import env, run_any  # noqa: F401 - env is a pytest fixture
from test_security import _login

from proxer.engine import restoretest
from proxer.engine.servicechecks import MARK, normalize
from proxer.engine.ssh import Result


class Guest:
    host = "10.0.0.21"
    port = 22

    def __init__(self, world):
        self.world = world

    def run(self, script, timeout=900):
        if not self.world.login:
            return Result(255, "", "Permission denied (publickey)")
        return Result(0, f"{MARK} {self.world.service}\n" if MARK in script else "", "")


class World:
    login = True
    service = "ok 3 "


@pytest.fixture
def c(env, monkeypatch):  # noqa: F811
    env.world = World()
    env.main.engine.connect = lambda vm, host: Guest(env.world)
    env.main.engine.health_sleep = lambda s: None
    monkeypatch.setattr(restoretest, "POLL", 0.01)
    assert env.put("/api/vms/web01", json=machine("web01", 21, vmid=101)).status_code == 200
    env.pve.add_vm(101, "web01", tags="proxer;web", status="running", cores=4)
    env.old = env.pve.add_backup(101, time.time() - 7200)["volid"]
    env.pve.vms[101]["config"]["cores"] = 8
    return env


def container(c, **config):
    assert c.put("/api/vms/ct01", json={**machine("ct01", 31, vmid=131), "type": "container"}).status_code == 200
    c.pve.add_ct(131, "ct01", tags="proxer;proxer-ct", status="running", unprivileged=1,
                 rootfs="local-lvm:vm-131-disk-0,size=8G", **config)
    return c.pve.add_backup(131, time.time() - 7200)["volid"]


def restore(c, name="web01", backup=None, **options):
    return run_any(c, "vm-restore", name, backup=backup or c.old, allow_overwrite=True, **options)


def text(j):
    return "\n".join(j["log"])


def restored(c):
    return [d for d in c.pve.data_for("POST", r"/(qemu|lxc)$")]


def result(j):
    return [e for e in j["events"] if e["type"] == "vm-restore"][-1]


def test_back_to_the_old_state(c):
    j = restore(c)
    assert j["status"] == "succeeded", text(j)
    vm = c.pve.vms[101]
    assert vm["status"] == "running" and str(vm["config"]["cores"]) == "4"
    order = [p.rsplit("/", 1)[-1] for p in c.pve.paths("POST")]
    assert order == ["shutdown", "vzdump", "qemu", "start"]
    # the state from before is a backup of its own, and it holds what the machine was then
    assert c.pve.archives[result(j)["saved"]]["config"]["cores"] == 8
    assert "open changes" in result(j)["note"]


def test_without_saving_and_on_another_storage(c):
    j = restore(c, save=False, storage="local-lvm")
    assert j["status"] == "succeeded", text(j)
    assert not c.pve.data_for("POST", "/vzdump$") and "not saved" in text(j)


def test_a_machine_that_was_off_stays_off(c):
    c.pve.vms[101]["status"] = "stopped"
    spec = {**machine("web01", 21, vmid=101), "started": False}
    assert c.put("/api/vms/web01", json=spec).status_code == 200
    j = restore(c)
    assert j["status"] == "succeeded" and c.pve.vms[101]["status"] == "stopped", text(j)


def test_a_machine_that_is_gone(c):
    c.pve.vms.pop(101)
    j = restore(c)
    assert j["status"] == "succeeded", text(j)
    assert c.pve.vms[101]["status"] == "running" and "nothing to save" in text(j)


def test_a_disk_without_a_backup_stays(c):
    c.pve.vms[101]["config"]["scsi10"] = "local-lvm:vm-101-disk-5,backup=0,size=50G"
    j = restore(c)
    assert j["status"] == "succeeded", text(j)
    assert c.pve.vms[101]["config"]["scsi10"].startswith("local-lvm:vm-101-disk-5,backup=0")


def test_disks_left_out_do_not_end_up_in_the_description(c):
    c.pve.vms[101]["config"].update(scsi10="local-lvm:vm-101-disk-5,backup=0,size=50G", description="Web\nscsi: x\n")
    old = c.pve.add_backup(101, time.time() - 60)["volid"]
    assert restore(c, backup=old)["status"] == "succeeded"
    assert c.pve.vms[101]["config"]["description"] == "Web\nscsi: x"
    assert c.pve.vms[101]["config"]["scsi10"].startswith("local-lvm:vm-101-disk-5")


def test_proxers_tags_come_back(c):
    c.pve.archives[c.old]["config"]["tags"] = "old"
    assert restore(c)["status"] == "succeeded"
    assert c.pve.vms[101]["config"]["tags"] == "old;proxer"


@pytest.mark.parametrize("change,words", [
    (lambda p: p["config"].update(tags="web"), "not a VM managed by Proxer"),
    (lambda p: p["config"].update(protection=1), "protected"),
    (lambda p: p["config"].update(lock="backup"), "qm unlock 101"),
    (lambda p: p["config"].update(hostpci0="0000:01:00.0"), "only root"),
    # its place in the backup is taken by a disk that was backed up then: Proxmox would delete this one
    (lambda p: p["config"].update(scsi0="local-lvm:vm-101-disk-9,backup=0,size=4G"), "no backup holds that"),
])
def test_refused_while_the_machine_still_runs(c, change, words):
    change(c.pve.vms[101])
    j = restore(c)
    assert j["status"] == "failed" and words in text(j), text(j)
    assert c.pve.vms[101]["status"] == "running" and not c.pve.paths("POST")


def test_refused_backups(c):
    for backup, words in (("backups:backup/vm/101/1", "no such backup"), ("backups:backup/vm/102/1", "no such backup")):
        j = restore(c, backup=backup)
        assert j["status"] == "failed" and words in text(j)
    bad = c.pve.add_backup(101, time.time() - 60, verification={"state": "failed"})["volid"]
    assert "verification" in text(restore(c, backup=bad))
    c.pve.archives[c.old]["config"]["scsi0"] = "gone:vm-101-disk-0,size=4G"
    assert "the storage gone is not available" in text(restore(c))
    assert not c.pve.paths("POST")


def test_nothing_is_overwritten_when_the_current_state_cannot_be_saved(c):
    c.pve.backup_errors[101] = ("job errors", ["ERROR: Backup of VM 101 failed - no space left"])
    j = restore(c)
    assert j["status"] == "failed" and "Nothing was overwritten" in text(j)
    assert not restored(c) and c.pve.vms[101]["status"] == "running"
    assert c.pve.vms[101]["config"]["cores"] == 8


def test_a_refused_restore_leaves_the_machine_running(c):
    c.pve.forbid_restore = True
    j = restore(c)
    assert j["status"] == "failed" and "Nothing was overwritten" in text(j), text(j)
    assert c.pve.vms[101]["status"] == "running" and c.pve.vms[101]["config"]["cores"] == 8


def test_a_restore_that_fails_names_the_way_back(c):
    c.pve.fail_tasks.add("qmrestore")
    c.pve.vms[101]["config"]["scsi10"] = "local-lvm:vm-101-disk-5,backup=0,size=50G"
    j = restore(c)
    saved = c.pve.storage_content["backups"][-1]["volid"]
    assert j["status"] == "failed" and f"is in the backup {saved}" in text(j)
    # what is left is still Proxer's, with the disk no backup holds: the next try works
    left = c.pve.vms[101]["config"]
    assert left["tags"] == "proxer" and left["name"] == "web01" and "vm-101-disk-5" in left["scsi10"]
    c.pve.fail_tasks.clear()
    j = restore(c, backup=saved, save=False)
    assert j["status"] == "succeeded", text(j)
    assert c.pve.vms[101]["config"]["cores"] == "8" and "vm-101-disk-5" in c.pve.vms[101]["config"]["scsi10"]


def test_a_container_after_a_restore_that_failed(c):
    old = container(c)
    c.pve.fail_tasks.add("vzrestore")
    assert restore(c, "ct01", old)["status"] == "failed" and 131 not in c.pve.vms
    c.pve.fail_tasks.clear()
    j = restore(c, "ct01", old)
    assert j["status"] == "succeeded" and c.pve.vms[131]["status"] == "running", text(j)


def test_cancel_before_anything_is_overwritten(c):
    c.pve.hold_backups = True
    jid = c.post("/api/jobs", json={"action": "vm-restore", "target": "web01",
                                    "options": {"backup": c.old, "allow_overwrite": True}}).json()["id"]
    for _ in range(200):
        if c.pve.data_for("POST", "/vzdump$"):
            break
        time.sleep(0.02)
    c.post(f"/api/jobs/{jid}/cancel")
    for _ in range(200):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert j["status"] == "cancelled" and not restored(c) and c.pve.vms[101]["status"] == "running", text(j)


def test_nobody_can_log_in(c):
    c.world.login = False
    j = restore(c)
    assert j["status"] == "failed" and "restored and started, but Proxer cannot log in" in text(j)


def test_services_that_do_not_answer_are_named(c):
    c.main.engine.service_state.applied("web01", "", {"web": [
        {**normalize({"name": "Web", "tcp": "80"}), "status": "ok", "reason": "", "ms": 1, "checked": 1.0}]})
    c.world.service = "failed 3 connection refused"
    j = restore(c)
    assert j["status"] == "succeeded" and "1 of 1 service checks do not answer" in result(j)["note"], text(j)


def test_a_container(c):
    old = container(c, mp0="local-lvm:vm-131-disk-1,mp=/srv,backup=1,size=8G")
    j = restore(c, "ct01", old)
    assert j["status"] == "succeeded", text(j)
    sent = restored(c)[-1]
    assert sent["ostemplate"] == old and sent["force"] == "1"
    # each volume by itself: without them Proxmox wants rights on the storage `local`
    assert sent["rootfs"] == "local-lvm:8" and sent["mp0"] == "local-lvm:8,mp=/srv,backup=1"


def test_a_volume_of_a_container_without_a_backup_is_not_deleted(c):
    old = container(c, mp0="local-lvm:vm-131-disk-1,mp=/srv,size=8G")
    j = restore(c, "ct01", old)
    assert j["status"] == "failed" and "the volume at /srv (mp0)" in text(j) and not c.pve.paths("POST")
    config = c.pve.vms[131]["config"]
    config["unused0"] = config.pop("mp0").split(",")[0]
    j = restore(c, "ct01", old)
    assert j["status"] == "failed" and "detached volume local-lvm:vm-131-disk-1" in text(j) and not c.pve.paths("POST")


def test_a_volume_newer_than_the_backup(c):
    old = container(c)
    c.pve.vms[131]["config"]["mp0"] = "local-lvm:vm-131-disk-1,mp=/srv,backup=1,size=8G"
    assert "option save" in text(restore(c, "ct01", old, save=False))
    j = restore(c, "ct01", old)
    assert j["status"] == "succeeded" and "gone afterwards" in text(j)


def test_it_has_to_be_asked_for(c):
    def post(target="web01", **o):
        return c.post("/api/jobs", json={"action": "vm-restore", "target": target, "options": o})

    assert post(backup=c.old).status_code == 422
    assert post(backup=c.old, allow_overwrite=False).status_code == 422
    assert post(allow_overwrite=True).status_code == 422
    j = restore(c)
    assert c.post(f"/api/jobs/{j['id']}/rerun").status_code == 422
    job = {"id": "x", "stages": [{"name": "s", "steps": [
        {"name": "r", "action": "vm-restore", "options": {"backup": c.old, "allow_overwrite": True}}]}]}
    assert c.put("/api/job-defs/x", json=job).status_code == 422


def test_a_limited_account_needs_the_right_to_delete(c):
    body = {"action": "vm-restore", "target": "web01", "options": {"backup": c.old, "allow_overwrite": True}}
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    group(c, ["web01"], "read", "run")
    with _login(c, "olga", "olga-password") as olga:
        assert olga.post("/api/jobs", json=body).status_code == 403
        group(c, ["web01"], "read", "run", "delete")
        assert olga.post("/api/jobs", json=body).status_code == 200
