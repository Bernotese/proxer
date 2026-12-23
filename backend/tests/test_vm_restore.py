"""The run vm-restore: a machine goes back to one of its backups, and nothing is lost that no backup holds."""
from __future__ import annotations

import re
import time

import pytest
from test_access import group
from test_access import vm as machine
from test_api import env, run_any  # noqa: F401 - env is a pytest fixture
from test_security import _login

from proxer.engine import restore as engine_restore
from proxer.engine import restoretest
from proxer.engine.pveconf import nic_mac
from proxer.engine.servicechecks import MARK, normalize
from proxer.engine.ssh import Result


class Guest:
    host = "10.0.0.21"
    port = 22

    def __init__(self, world, vmid):
        self.world, self.vmid = world, vmid

    def run(self, script, timeout=900):
        if not self.world.login:
            return Result(255, "", "Permission denied (publickey)")
        if "/sys/class/net" in script:
            return Result(0, f"00:00:00:00:00:00\n{self.world.mac(self.vmid)}\n".lower(), "")
        return Result(0, f"{MARK} {self.world.service}\n" if MARK in script else "", "")


class World:
    login = True
    service = "ok 3 "
    pve = None

    def mac(self, vmid):
        return nic_mac(str(self.pve.vms[vmid]["config"].get("net0", ""))) or ""


@pytest.fixture
def c(env, monkeypatch):  # noqa: F811
    env.world = World()
    env.world.pve = env.pve
    env.main.engine.connect = lambda vm, host: Guest(env.world, vm.vmid)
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
    for almost in (1, 1.0, "true"):
        assert post(backup=c.old, allow_overwrite=almost).status_code == 422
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


# --- interrupted, or changed by somebody meanwhile ----------------------------------------------------------
class Stopped(BaseException):
    """The process ends here: no handler of the run gets to do anything."""


def interrupt(c, monkeypatch, where, **options):
    """A restore that Proxer's own end cuts off at the method ``where``; then Proxer starts again."""
    def stop(*a, **k):
        raise Stopped

    notes = engine_restore.notes_dir(c.main.store.state_dir)
    with monkeypatch.context() as m:
        m.setattr(engine_restore.Restore, where, stop)
        m.setattr(engine_restore.Path, "unlink", lambda *a, **k: None)
        with pytest.raises(Stopped):
            c.main.engine.vm_restore(Quiet(), "web01", {"backup": c.old, "save": True, "allow_overwrite": True})
    assert [p.name for p in notes.glob("*.json")] == ["web01.json"]
    return notes


class Quiet:
    def log(self, line):
        pass

    def event(self, kind, **data):
        pass


def started_again(c):
    c.main._resume_restores()
    for _ in range(300):
        j = c.get("/api/jobs").json()[0]
        if j["status"] not in ("queued", "running"):
            break
        time.sleep(0.02)
    return c.get(f"/api/jobs/{j['id']}").json()


@pytest.mark.parametrize("where", ["_follow", "_tidy", "_start"])
def test_proxer_stops_during_the_restore(c, monkeypatch, where):
    c.pve.archives[c.old]["config"]["tags"] = "old"
    c.pve.vms[101]["config"]["scsi10"] = "local-lvm:vm-101-disk-5,backup=0,size=50G"
    notes = interrupt(c, monkeypatch, where)
    assert c.pve.vms[101]["status"] == "stopped"
    j = started_again(c)
    assert j["status"] == "succeeded" and j["source"] == "resume", text(j)
    vm = c.pve.vms[101]
    assert vm["status"] == "running" and "proxer" in vm["config"]["tags"] and "disk-5" in vm["config"]["scsi10"]
    assert result(j)["saved"] in text(j) and result(j)["saved"] != c.old
    assert len(restored(c)) == 1 and not list(notes.iterdir())


def test_proxer_stops_while_the_restore_is_asked_for(c, monkeypatch):
    interrupt(c, monkeypatch, "_follow")
    path = engine_restore.notes_dir(c.main.store.state_dir) / "web01.json"
    path.write_text(re.sub(r'"upid": "[^"]+"', '"upid": null', path.read_text()))
    assert started_again(c)["status"] == "succeeded" and len(restored(c)) == 1


def test_proxer_stops_before_anything_is_overwritten(c, monkeypatch):
    notes = interrupt(c, monkeypatch, "_same_disks")
    assert c.pve.vms[101]["status"] == "stopped"
    j = started_again(c)
    assert j["status"] == "failed" and "Nothing was overwritten" in text(j), text(j)
    assert c.pve.vms[101]["status"] == "running" and not restored(c) and not list(notes.iterdir())


def test_the_vm_id_belongs_to_another_machine_by_now(c, monkeypatch):
    interrupt(c, monkeypatch, "_tidy")
    c.pve.vms[101]["config"] = {"name": "other", "net0": "virtio=AA:BB:CC:00:00:99,bridge=vmbr0"}
    j = started_again(c)
    assert j["status"] == "failed" and "left alone" in text(j), text(j)
    assert "tags" not in c.pve.vms[101]["config"] and c.pve.vms[101]["status"] == "stopped"


def test_another_restore_after_an_interrupted_one(c, monkeypatch):
    c.pve.archives[c.old]["config"]["tags"] = "old"  # without clearing up it would not be Proxer's any more
    interrupt(c, monkeypatch, "_tidy")
    j = restore(c)
    assert j["status"] == "succeeded" and len(restored(c)) == 2 and c.pve.vms[101]["status"] == "running", text(j)


def test_proxmox_does_not_answer_during_the_restore(c, monkeypatch):
    real, gone = engine_restore.ProxmoxClient.get, [40]

    def get(self, path, **params):
        if "qmrestore" in path and gone[0]:
            gone[0] -= 1
            raise engine_restore.ProxmoxError("cannot reach Proxmox: timed out")
        return real(self, path, **params)

    monkeypatch.setattr(engine_restore.ProxmoxClient, "get", get)
    j = restore(c)
    assert j["status"] == "succeeded" and "may still run" in text(j), text(j)


def test_a_disk_that_came_in_during_the_backup(c, monkeypatch):
    real = engine_restore.VmBackup.one

    def one(self, *a, **k):
        real(self, *a, **k)
        c.pve.vms[101]["config"]["scsi1"] = "local-lvm:vm-101-disk-7,size=4G"

    monkeypatch.setattr(engine_restore.VmBackup, "one", one)
    j = restore(c)
    assert j["status"] == "failed" and "changed scsi1" in text(j) and "Nothing was overwritten" in text(j)
    assert not restored(c) and c.pve.vms[101]["status"] == "running"


def test_another_machine_at_the_address(c):
    for vm in (c.pve.vms[101], c.pve.archives[c.old]):
        vm["config"]["net0"] = "virtio=AA:BB:CC:00:00:01,bridge=vmbr0"
    c.world.mac = lambda vmid: "AA:BB:CC:00:00:02"
    j = restore(c)
    assert j["status"] == "failed" and "another machine answers" in text(j), text(j)


def test_a_check_that_fails_is_not_called_the_same(c, monkeypatch):
    monkeypatch.setattr(c.main.engine, "plan", lambda *a: (_ for _ in ()).throw(engine_restore.EngineError("no")))
    j = restore(c)
    assert j["status"] == "succeeded" and "not completely compared" in result(j)["note"], text(j)


def test_a_container_backup_without_sizes_is_refused_before_the_shutdown(c):
    old = container(c)
    c.pve.archives[old]["config"]["rootfs"] = "local-lvm:vm-131-disk-0"
    j = restore(c, "ct01", old)
    assert j["status"] == "failed" and "how large" in text(j) and not c.pve.paths("POST"), text(j)


def test_a_disk_that_stays_makes_no_room(c):
    """What the restore does not delete cannot be counted as free afterwards."""
    c.pve.vms[101]["config"]["scsi1"] = "local-lvm:vm-101-disk-7,size=900G"
    for s in c.pve.storages:
        if s["storage"] == "local-lvm":
            s.update(type="lvm", avail=1 << 20, total=1000 << 30)
    c.pve.archives[c.old]["config"]["scsi0"] = "local-lvm:vm-101-disk-0,size=400G"
    j = restore(c)
    assert j["status"] == "failed" and "not enough space" in text(j) and not c.pve.paths("POST"), text(j)


def test_an_app_updated_since_the_backup_is_in_its_old_version_again(c, monkeypatch):
    from proxer.models import App

    store, rec = c.main.store, {"set": "notes", "images": {}, "installed": 1.0}
    app = App(id="one", set="notes", version="2.0.0", machine="web01")
    monkeypatch.setattr(type(store), "list_apps", lambda self, machine=None: [app])
    store.save_app_running("one", {**rec, "version": "1.0.0"})
    updated = time.time() - 3600  # after the backup
    store.save_app_running("one", {**rec, "version": "2.0.0"})
    data = store.app_running("one")
    data["earlier"][0]["until"] = updated
    store.save_app_running("one", data)
    j = restore(c)
    assert j["status"] == "succeeded" and "runs in version 1.0.0 again" in text(j), text(j)
    assert store.app_running("one")["version"] == "1.0.0"
    j = restore(c, backup=result(j)["saved"], save=False)  # and back to what it was before
    assert j["status"] == "succeeded" and store.app_running("one")["version"] == "2.0.0", text(j)
