"""Restore tests: the copy on Proxmox and its isolation, the checks in it, the report, and clearing up."""
from __future__ import annotations

import time

import pytest
from test_access import group
from test_access import vm as machine
from test_api import env, run, run_any  # noqa: F401 - env is a pytest fixture
from test_security import _login

from proxer.engine import restoretest
from proxer.engine.restoretest import (
    COPY_IDS,
    elsewhere,
    judge,
    left_out,
    link_local,
    moved_card,
    parse_config,
    pick,
    probe,
    refusal,
)
from proxer.engine.servicechecks import MARK, normalize
from proxer.engine.ssh import LocalConnection, Result
from proxer.models import JobDef
from proxer.notifications import run_events
from proxer.restore_api import NET_SCRIPT
from proxer.restoretests import RestoreTests

GOOD = "@@state\nrunning\n@@ips\n10.0.0.21\n@@failed\n@@mounts\next4 yes /\next4 yes /srv\n"


class Guest:
    """A machine, or its copy when ``host`` is on the card of the test network."""

    def __init__(self, vm, host, world):
        self.vm, self.host, self.world = vm, host, world
        self.copy = host.endswith("%restore0")

    def run(self, script, timeout=900):
        self.world.asked.append((self.vm.vmid, self.host))
        if script.startswith("cut -d"):
            return Result(255, "", "No route to host") if self.world.unreachable else Result(0, self.world.uptime, "")
        if "@@failed" in script:
            return Result(0, self.world.copy if self.copy else self.world.original, "")
        if MARK in script:
            return Result(0, f"{MARK} {self.world.service if self.copy else 'ok 3 '}\n", "")
        if "journalctl" in script:
            return Result(0, "db: password=hunter2 refused\n", "")
        return Result(0, "", "")


class World:
    copy = original = GOOD
    service = "answer 3 200 1"
    uptime = "12"
    unreachable = False

    def __init__(self):
        self.asked: list[tuple[int, str]] = []


@pytest.fixture
def c(env, tmp_path, monkeypatch):  # noqa: F811
    env.world = World()
    env.main.engine.connect = lambda vm, host: Guest(vm, host, env.world)
    env.main.engine.health_sleep = lambda s: None
    monkeypatch.setattr(restoretest, "POLL", 0.01)
    card = tmp_path / "restore0"
    card.mkdir()
    monkeypatch.setattr(restoretest, "CARD_PATH", card)
    env.pve.add_restore_net()
    add(env, "web01", 101, 21)
    return env


def add(c, name, vmid, ip, backup_age=3600.0, **config):
    assert c.put(f"/api/vms/{name}", json=machine(name, ip, vmid=vmid)).status_code == 200
    c.pve.add_vm(vmid, name, tags="proxer;web", status="running", **config)
    if backup_age:
        c.pve.add_backup(vmid, time.time() - backup_age)


def checks(c, name, *raw):
    c.main.engine.service_state.applied(name, "", {"web": [
        {**normalize(x), "status": "ok", "reason": "", "ms": 1, "checked": 1.0} for x in raw]})


def last(c, name="web01"):
    t = next(t for t in c.get("/api/restore-tests").json()["tests"] if t["machine"] == name)
    return c.get(f"/api/restore-tests/{t['id']}").json()


def text(j):
    return "\n".join(j["log"])


def copies(c):
    return [i for i in c.pve.vms if i in COPY_IDS]


# --- the parts --------------------------------------------------------------------------------------------
def test_link_local_address():
    assert link_local("BC:24:11:00:00:01") == "fe80::be24:11ff:fe00:1"


def test_cards_move_to_the_test_bridge():
    assert moved_card("virtio=BC:24:11:00:00:01,bridge=vmbr0,tag=5,firewall=1,rate=10", False) == \
        "virtio=BC:24:11:00:00:01,bridge=vmbrtest"
    assert moved_card("name=eth0,bridge=vmbr0,gw=10.0.0.1,hwaddr=BC:24:11:00:00:02,ip=10.0.0.5/24,tag=5,type=veth",
                      True) == "name=eth0,bridge=vmbrtest,hwaddr=BC:24:11:00:00:02,ip=10.0.0.5/24,gw=10.0.0.1"


def test_config_of_a_backup():
    cfg = parse_config("#a note\nname: web01\nscsi0: local-lvm:vm-1-disk-0,size=8G\n[before]\nname: old\n")
    assert cfg == {"name": "web01", "scsi0": "local-lvm:vm-1-disk-0,size=8G"}


@pytest.mark.parametrize("cfg,container", [
    ({"hostpci0": "0000:01:00"}, False), ({"args": "-cpu host"}, False), ({"usb0": "host=1234:5678"}, False),
    ({"scsi1": "/dev/disk/by-id/x,size=1G"}, False), ({"virtiofs0": "dirid=x"}, False),
    ({"serial1": "/dev/ttyS0"}, False),
    ({"hookscript": "local:snippets/x"}, False), ({}, True), ({"unprivileged": "1", "mp0": "/tank,mp=/tank"}, True),
    ({"unprivileged": "1", "dev0": "/dev/dri/card0"}, True), ({"unprivileged": "1", "lxc.idmap": "u 0 1 1"}, True)])
def test_what_reaches_into_the_host_is_not_copied(cfg, container):
    assert refusal(cfg, container)


def test_ordinary_machines_can_be_copied():
    vm = {"scsi0": "a:vm-1-disk-0", "ide2": "none,media=cdrom", "serial0": "socket", "usb0": "spice"}
    assert refusal(vm, False) is None
    assert refusal({"unprivileged": "1", "rootfs": "a:vm-1-disk-0", "mp0": "a:vm-1-disk-1,mp=/srv"}, True) is None


def test_disks_that_are_not_in_the_backup():
    assert left_out({"scsi0": "a:vm-1-disk-0,size=8G", "scsi1": "a:vm-1-disk-1,backup=0,size=50G"}, False) == \
        ["the disk scsi1 (50G)"]
    assert left_out({"rootfs": "a:x", "mp0": "a:y,mp=/srv,backup=1", "mp1": "a:z,mp=/data"}, True) == \
        ["the volume at /data (mp1)"]


def test_a_check_of_another_machine_is_known():
    own = {"10.0.0.21"}
    assert not elsewhere(normalize({"http": "http://127.0.0.1:80/"}), own)
    assert not elsewhere(normalize({"http": "http://10.0.0.21/"}), own)
    assert not elsewhere(normalize({"http": "https://cloud.example.org/", "address": "127.0.0.1"}), own)
    assert elsewhere(normalize({"http": "https://cloud.example.org/"}), own)
    assert elsewhere(normalize({"tcp": 5432, "host": "10.0.0.9"}), own)
    assert not elsewhere(normalize({"service": "nginx"}), own)


def test_the_probe_runs_on_this_machine():
    found = probe(LocalConnection())
    assert found["ips"] is not None and isinstance(found["failed"], dict) and isinstance(found["mounts"], list)


def test_only_what_the_original_has_not_is_a_fault():
    def look(extra):
        return probe(type("C", (), {"run": lambda self, s, timeout=0: Result(0, extra, "")})())

    copy = look("@@state\ndegraded\n@@failed\n0 web.service\n0 old.service\n1 vpn.service\n@@mounts\next4 no /data\n"
                "nfs4 no /nas\n@@docker\nengine up\nrunning always healthy /app\nexited always - /db\n"
                "exited no - /once\n")
    there = look("@@state\ndegraded\n@@failed\n0 old.service\n@@mounts\next4 yes /data\n@@docker\nengine up\n")
    got = {x["name"]: x["status"] for x in judge(copy, lambda: there, [])}
    assert got == {"Unit web.service": "failed", "Unit old.service": "skipped", "Unit vpn.service": "skipped",
                   "Mount /data": "failed", "Mount /nas": "skipped", "Container app": "ok", "Container db": "skipped"}
    assert {x["name"]: x["status"] for x in judge(copy, lambda: there, ["scsi10"])}["Mount /data"] == "skipped"


def test_the_installer_makes_the_same_network():
    script = NET_SCRIPT.read_text()
    installer = (NET_SCRIPT.parents[3] / "install" / "proxer.sh").read_text()
    assert f"cat <<'RESTORE_NET'\n{script}RESTORE_NET\n" in installer
    assert "iface vmbrtest inet manual" in script and "bridge-ports none" in script


# --- a run ------------------------------------------------------------------------------------------------
def test_a_good_backup(c):
    checks(c, "web01", {"name": "Page", "http": "http://127.0.0.1/"})
    before = dict(c.pve.vms[101]["config"])
    j = run(c, "restore-test", "web01")
    assert j["status"] == "succeeded", text(j)
    rep = last(c)
    assert (rep["result"], rep["state"], rep["copy"]["vmid"]) == ("passed", "done", 99000)
    assert {x["name"]: x["status"] for x in rep["checks"]} == {
        "System services": "ok", "Mount /srv": "ok", "web: Page": "ok"}
    assert all(s["status"] == "ok" for s in rep["steps"]) and "**Passed.**" in rep["markdown"]
    # the copy: on the test bridge with its own MAC address, never started before it was marked
    made = c.pve.data_for("POST", r"/qemu$")[-1]
    mac = before["net0"].split("=")[1].split(",")[0]
    assert made["net0"] == f"virtio={mac},bridge=vmbrtest"
    assert made["onboot"] == "0" and rep["id"] in made["description"]
    marked = next(i for i, x in enumerate(c.pve.calls) if x[0] == "PUT" and x[2].get("tags") == "proxer-restore-test")
    started = next(i for i, x in enumerate(c.pve.calls) if x[1].endswith("/99000/status/start"))
    assert marked < started
    # gone again, and the machine itself was only read
    assert copies(c) == [] and c.pve.vms[101]["config"] == before and c.pve.vms[101]["status"] == "running"
    assert not [x for x in c.pve.calls if x[0] != "GET" and "/101" in x[1]]
    assert c.world.asked and all(host == f"{link_local(mac)}%restore0" and i == 99000 for i, host in c.world.asked)


def test_a_container(c):
    r = c.put("/api/vms/ct01", json={**machine("ct01", 31, vmid=201), "type": "container"})
    assert r.status_code == 200, r.text
    c.pve.add_ct(201, "ct01", tags="proxer;proxer-ct", status="running",
                 net0="name=eth0,bridge=vmbr0,hwaddr=BC:24:11:CC:00:31,ip=10.0.0.31/24,gw=10.0.0.1,type=veth")
    c.pve.add_backup(201, time.time() - 60)
    j = run(c, "restore-test", "ct01")
    assert j["status"] == "succeeded", text(j)
    made = c.pve.data_for("POST", r"/lxc$")[-1]
    assert made["restore"] == "1" and made["net0"].startswith("name=eth0,bridge=vmbrtest,hwaddr=BC:24:11:CC:00:31")
    assert copies(c) == []


def test_a_service_that_does_not_answer(c):
    checks(c, "web01", {"name": "Page", "http": "http://127.0.0.1/"}, {"name": "Outside", "http": "https://example.org/"},
           {"name": "Mail", "command": "send", "isolated": False})
    c.world.service = "failed 3 connection refused"
    j = run(c, "restore-test", "web01")
    assert j["status"] == "failed" and "Failed: web: Page" in text(j)
    assert {x["name"]: x["status"] for x in last(c)["checks"] if ":" in x["name"]} == \
        {"web: Page": "failed", "web: Outside": "skipped", "web: Mail": "skipped"}
    job = next(x for x in c.main.runner.all() if x.id == j["id"])
    assert run_events(job, "failed")["restore_failed"] == ["web01"]
    assert copies(c) == []


def test_a_proxy_without_its_backends_is_not_a_fault(c):
    checks(c, "web01", {"name": "Page", "http": "http://127.0.0.1/"})
    c.world.service = "answer 3 502 1"
    assert run(c, "restore-test", "web01")["status"] == "succeeded"
    assert last(c)["result"] == "partial"


@pytest.mark.parametrize("break_it,words", [
    (lambda c: c.pve.bridges.remove("vmbrtest"), "test network is not set up"),
    (lambda c: c.pve.bridge_config["vmbrtest"].update(bridge_ports="eno2"), "connected to a network card"),
    (lambda c: c.pve.bridge_config["vmbrtest"].update(cidr="10.9.0.1/24"), "has an address"),
    (lambda c: restoretest.CARD_PATH.rmdir(), "no network card restore0"),
    (lambda c: c.pve.storage_content.update(backups=[]), "there is no backup"),
    (lambda c: c.pve.archives[c.pve.storage_content["backups"][0]["volid"]]["config"].update(hostpci0="01:00"),
     "hostpci0"),
    (lambda c: c.pve.storages[0].update(avail=5 << 30, total=100 << 30), "almost full"),
    (lambda c: c.pve.storages[0].update(avail=1 << 30, total=4 << 30, type="lvm"), "not enough space"),
    (lambda c: c.pve.archives[c.pve.storage_content["backups"][0]["volid"]]["config"].update(memory="65536"),
     "not enough memory"),
])
def test_not_carried_out(c, break_it, words):
    break_it(c)
    j = run(c, "restore-test", "web01")
    assert j["status"] == "failed" and words in text(j), text(j)
    assert last(c)["result"] == "error" and copies(c) == []
    assert not c.pve.data_for("POST", r"/qemu$")


@pytest.mark.parametrize("change,words", [
    ({"net1": "virtio=BC:24:11:00:00:99,bridge=vmbr0"}, "is not on vmbrtest"),
    ({"scsi1": "local-lvm:vm-101-disk-7,size=1G"}, "is not its own"),
])
def test_a_copy_that_is_not_separate_never_starts(c, change, words):
    c.pve.on_restore = lambda cfg: cfg.update(change)
    j = run(c, "restore-test", "web01")
    assert words in text(j) and last(c)["result"] == "error"
    assert not [p for p in c.pve.paths("POST") if p.endswith("/status/start")] and copies(c) == []


def test_a_backup_that_cannot_be_restored(c):
    c.pve.fail_tasks.add("qmrestore")
    j = run(c, "restore-test", "web01")
    assert j["status"] == "failed" and last(c)["result"] == "failed" and "could not be restored" in text(j)


def test_a_copy_nobody_can_log_in_to(c):
    c.world.unreachable = True
    j = run(c, "restore-test", "web01", boot_min=1)
    assert last(c)["result"] == "failed" and "cannot log in to it: No route to host" in text(j) and copies(c) == []


def test_another_machine_is_never_taken_for_the_copy(c):
    c.world.uptime = "864000"
    run(c, "restore-test", "web01")
    assert last(c)["result"] == "error" and "another machine answered" in last(c)["summary"] and copies(c) == []


def test_cancel_stops_the_restore(c):
    c.pve.hold_restores = True
    r = c.post("/api/jobs", json={"action": "restore-test", "target": "web01"}).json()
    for _ in range(200):
        if any(t["type"] == "qmrestore" for t in c.pve.tasks.values()):
            break
        time.sleep(0.02)
    c.post(f"/api/jobs/{r['id']}/cancel")
    for _ in range(200):
        j = c.get(f"/api/jobs/{r['id']}").json()
        if j["status"] not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert j["status"] == "cancelled" and last(c)["summary"] == "cancelled" and copies(c) == []
    assert next(t for t in c.pve.tasks.values() if t["type"] == "qmrestore")["exitstatus"].startswith("interrupted")


# --- a copy that is kept ----------------------------------------------------------------------------------
def test_look_note_and_finish(c):
    assert run(c, "restore-test", "web01", hold_min=30)["status"] == "succeeded"
    rep = last(c)
    url = f"/api/restore-tests/{rep['id']}"
    assert rep["state"] == "held" and copies(c) == [99000]
    seen = c.post(f"{url}/look", json={"what": "log", "name": "postgresql"}).json()["text"]
    assert "refused" in seen and "hunter2" not in seen
    assert c.post(f"{url}/look", json={"what": "shell"}).status_code == 422
    assert c.post(f"{url}/look", json={"what": "files", "name": "etc"}).status_code == 409
    assert c.post(f"{url}/look", json={"what": "container-log", "name": "-f"}).status_code == 409
    noted = c.post(f"{url}/notes", json={"text": "All tables are there"}).json()
    assert noted["result"] == rep["result"] and "All tables are there" in c.get(url).json()["markdown"]
    # one copy at a time
    assert "still there: finish that one first" in text(run(c, "restore-test", "web01"))
    done = c.post(f"{url}/finish").json()
    assert (done["state"], done["result"], copies(c)) == ("done", "passed", [])
    assert c.post(f"{url}/look", json={"what": "disks"}).status_code == 409


def test_a_kept_copy_goes_when_its_time_is_up(c):
    run(c, "restore-test", "web01", hold_min=30)
    tests = c.main.engine.restores
    tests.tidy()
    assert copies(c) == [99000]
    rep = tests.open()[0]
    tests.save({**rep, "hold_until": time.time() - 1})
    tests.tidy()
    assert copies(c) == [] and last(c)["result"] == "passed"


def test_after_a_crash_the_copy_is_removed(c):
    run(c, "restore-test", "web01", hold_min=30)
    tests = c.main.engine.restores
    tests.save({**tests.open()[0], "state": "running", "result": None})
    RestoreTests.tidy(tests)
    assert copies(c) == [] and "interrupted" in last(c)["summary"]


def test_only_the_copy_is_deleted(c):
    run(c, "restore-test", "web01", hold_min=30)
    tests, rep = c.main.engine.restores, last(c)
    c.pve.vms[99000]["config"]["description"] = "somebody's own"
    assert "left alone" in c.post(f"/api/restore-tests/{rep['id']}/finish").json()["leftover"]
    assert 99000 in c.pve.vms and tests.open() == []
    tests.save({**tests.get(rep["id"]), "state": "held", "copy": {**rep["copy"], "vmid": 101}})
    tests.finish(rep["id"])
    assert 101 in c.pve.vms


def test_a_copy_that_cannot_be_deleted_is_tried_again(c):
    c.pve.undeletable.add(99000)
    j = run(c, "restore-test", "web01")
    assert "is not deleted yet" in text(j) and last(c)["state"] == "cleanup"
    tests = c.main.engine.restores
    c.pve.undeletable.clear()
    tests.tidy()
    assert copies(c) == [99000]  # not again and again
    tests.save({**tests.open()[0], "tried": 0})
    tests.tidy()
    assert copies(c) == [] and last(c)["leftover"] is None


def test_a_copy_is_no_machine_of_proxer(c):
    run(c, "restore-test", "web01", hold_min=30)
    c.pve.vms[99000]["config"]["tags"] = "proxer;web"  # the moment before it is marked
    assert c.get("/api/plan?fresh=1").json().get("orphans", []) == []
    c.pve.vms[99000]["config"]["tags"] = "proxer-restore-test"
    row = next(x for x in c.get("/api/import/vms").json()["vms"] if x["vmid"] == 99000)
    assert not row["importable"]


# --- many machines, jobs, rights --------------------------------------------------------------------------
def test_the_longest_untested_come_first(c):
    add(c, "web02", 102, 22)
    add(c, "new01", None, 23, backup_age=0)
    names = ["web01", "web02", "new01"]
    assert run(c, "restore-test", "web01")["status"] == "succeeded"
    assert pick(c.main.engine, names, 1) == ["web02"] and pick(c.main.engine, names, None) == ["web02", "web01"]
    j = run(c, "restore-test", None, count=1)
    assert j["status"] == "succeeded" and last(c, "web02")["result"] == "passed"
    assert run(c, "restore-test")["status"] == "failed"


def test_as_a_step_of_a_job(c):
    add(c, "web02", 102, 22)
    step = {"name": "Restore", "action": "restore-test", "hosts": {"all": True}, "options": {"count": 1}}
    job = {"id": "restore", "stages": [{"name": "t", "steps": [step]}]}
    assert c.put("/api/job-defs/restore", json=job).status_code == 200
    r = c.post("/api/job-defs/restore/run", json={}).json()
    for _ in range(400):
        j = c.get(f"/api/jobs/{r['id']}").json()
        if j["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.02)
    assert j["status"] == "succeeded", text(j)
    assert sorted(j["pipeline"]["stages"][0]["steps"][0]["host_status"].values()) == ["skipped", "succeeded"]
    with pytest.raises(ValueError, match="started by hand"):
        JobDef.model_validate({"id": "x", "stages": [{"name": "t", "steps": [{**step, "options": {"hold_min": 5}}]}]})


def test_limited_accounts_see_and_test_their_machines_only(c):
    add(c, "web02", 102, 22)
    run(c, "restore-test", "web01")
    run(c, "restore-test", "web02", hold_min=30)
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    group(c, ["web01"], "read")
    with _login(c, "olga", "olga-password") as olga:
        tests = olga.get("/api/restore-tests").json()["tests"]
        assert [t["machine"] for t in tests] == ["web01"]
        other = last(c, "web02")["id"]
        assert olga.get(f"/api/restore-tests/{other}").status_code == 404
        assert olga.post(f"/api/restore-tests/{other}/finish").status_code == 404
        assert olga.post(f"/api/restore-tests/{tests[0]['id']}/notes", json={"text": "x"}).status_code == 403
        assert olga.post("/api/jobs", json={"action": "restore-test", "target": "web02"}).status_code == 403
