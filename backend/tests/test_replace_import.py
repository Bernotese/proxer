"""0.8: image/storage change = replace, adopt with the expected value, first import of Proxmox VMs."""
import time

import pytest
import yaml
from fakepve import FakePVE
from test_api import env, git, run  # noqa: F401 - the fixture is used by name
from test_mcp import call, token

from proxer.engine import NullReporter
from proxer.engine.vms import ApplyOptions, VMApplier, adopt, confirmed_values, plan
from proxer.models import VM, Disk, Network, Settings
from proxer.proxmox import ProxmoxClient

KEY = "ssh-ed25519 AAAAPROXERKEY proxer@ct"
IMG = "ubuntu-24.04"  # a VM built in code names its image: there is no default image without a workspace


@pytest.fixture
def pve():
    f = FakePVE()
    f.add_image_template()
    f.add_image_template(9001, image="debian-13", name="debian-13-20261201-0400")
    f.storages.append({"storage": "fast", "content": "images", "type": "lvmthin"})
    return f


@pytest.fixture
def client(pve):
    c = ProxmoxClient("https://pve:8006", "a@pve!b=c", transport=pve.transport())
    yield c
    c.close()


def seen(p):
    """The replacements of a plan as a person confirms them on the Rollout page."""
    by_vm: dict = {}
    for c in p.changes:
        if c.kind == "replace":
            by_vm.setdefault(c.vmid, []).append(c.to_dict())
    return {vmid: confirmed_values(changes) for vmid, changes in by_vm.items()}


def apply(client, vms, s=None, **opts):
    r, ids = NullReporter(), {}
    s = s or Settings()
    p = plan(client, s, vms, KEY)
    if opts.get("allow_replace"):
        opts.setdefault("replace", seen(p))
    ok = VMApplier(client, s, KEY, r, lambda n, i: ids.__setitem__(n, i), lambda *a: None,
                   ApplyOptions(ip_timeout=1, **opts)).run(p)
    return ok, r, ids


def seen_replaces(c):
    """options.replace_vms for the plan the API shows now."""
    by_vm: dict = {}
    for ch in c.get("/api/plan").json()["changes"]:
        if ch["kind"] == "replace":
            by_vm.setdefault(ch["vmid"], []).append({k: ch[k] for k in ("field", "current", "desired", "loses")})
    return [{"vmid": vmid, "changes": changes} for vmid, changes in by_vm.items()]


def kinds(p):
    return sorted((c.kind, c.field) for c in p.changes)


# --- replace ----------------------------------------------------------------------------------
def test_image_change_is_a_replace_only_with_allow_replace(pve, client):
    s = Settings()
    vm = VM(name="web01", image=IMG, network=Network(mac="BC:24:11:12:34:56"))
    ok, r, ids = apply(client, [vm])
    assert ok and ids == {"web01": 100}, r.lines
    vm = vm.model_copy(update={"vmid": 100})
    assert "proxer-from-ubuntu-24.04" in pve.vms[100]["config"]["tags"]
    assert plan(client, s, [vm], KEY).changes == []
    pve.vms[100]["config"]["marker"] = "old disk"

    new = vm.model_copy(update={"image": "debian-13"})
    p = plan(client, s, [new], KEY)
    assert kinds(p) == [("replace", "image")]
    ch = p.changes[0]
    assert (ch.current, ch.desired, ch.destructive) == ("ubuntu-24.04", "debian-13", True)
    assert "image ubuntu-24.04 → debian-13" in ch.note and "data on its disk is lost" in ch.note

    ok, r, ids = apply(client, [new])  # no allow_replace: nothing happens to the VM
    assert ok and ids == {} and pve.vms[100]["config"]["marker"] == "old disk"
    assert any("needs 'allow replace'" in line for line in r.lines)
    assert not pve.paths("DELETE")
    ok, r, ids = apply(client, [new], allow_destroy=True)  # allow_destroy is not allow_replace
    assert not pve.paths("DELETE")

    ok, r, ids = apply(client, [new], allow_replace=True)
    assert ok and ids == {"web01": 100}, r.lines
    cfg = pve.vms[100]["config"]
    assert "marker" not in cfg and cfg["name"] == "web01"
    assert "proxer-from-debian-13" in cfg["tags"] and "proxer-from-ubuntu-24.04" not in cfg["tags"]
    assert cfg["net0"].startswith("virtio=BC:24:11:12:34:56")  # the MAC the spec fixes
    assert pve.data_for("POST", r"/qemu/9001/clone$")[0]["newid"] == "100"
    assert pve.paths("DELETE") == ["/nodes/pve/qemu/100"]
    assert plan(client, s, [new], KEY).changes == []


def test_storage_change_is_a_replace_only_when_the_spec_names_a_storage(pve, client):
    s = Settings()
    ok, _, _ = apply(client, [VM(name="db01", image=IMG)])
    vm = VM(name="db01", image=IMG, vmid=100)
    # another default storage in the settings moves nothing: the VM has no storage of its own in the spec
    assert plan(client, Settings(default_storage="fast"), [vm], KEY).changes == []
    assert plan(client, s, [vm.model_copy(update={"disk": Disk(storage="local-lvm")})], KEY).changes == []

    moved = vm.model_copy(update={"disk": Disk(storage="fast")})
    p = plan(client, s, [moved], KEY)
    assert kinds(p) == [("replace", "storage")]
    assert (p.changes[0].current, p.changes[0].desired) == ("local-lvm", "fast")
    assert adopt(moved, p.changes[0].to_dict()).disk.storage == "local-lvm"  # the way out without a rebuild
    ok, r, _ = apply(client, [moved], allow_replace=True)
    assert ok, r.lines
    assert pve.data_for("POST", r"/qemu/9000/clone$")[-1]["storage"] == "fast"


def test_replace_keeps_the_old_vm_when_the_new_image_has_no_template(pve, client):
    apply(client, [VM(name="web01", image=IMG)])
    new = VM(name="web01", vmid=100, image="debian-12")
    p = plan(client, Settings(), [new], KEY)
    assert kinds(p) == [("error", None), ("replace", "image")]
    assert "cannot replace: no template for image 'debian-12'" in p.errors[0].note
    ok, _, _ = apply(client, [new], allow_replace=True)
    assert not ok and 100 in pve.vms and not pve.paths("DELETE")


def test_vm_from_before_0_8_gets_its_image_recorded_not_replaced(pve, client):
    s = Settings()
    pve.add_vm(100, "old01", tags="proxer", status="running", ciuser="proxer", scsi0="local-lvm:vm-100-disk-0,size=32G")
    vm = VM(name="old01", vmid=100, image="debian-13")  # whatever the spec says: the image is not known
    p = plan(client, s, [vm], KEY)
    assert ("replace", "image") not in kinds(p) and ("update", "image") in kinds(p)
    assert ("update", "tags") not in kinds(p)  # Proxer's own tags are not tag drift
    ok, r, _ = apply(client, [vm], wait_for_ip=False)
    assert ok, r.lines
    assert pve.vms[100]["config"]["tags"] == "proxer;proxer-from-debian-13" and not pve.paths("DELETE")
    assert plan(client, s, [vm], KEY).changes == []
    # tags drift is about the user's tags only, and adopt never writes Proxer's own into the spec
    pve.vms[100]["config"]["tags"] = "proxer;proxer-from-debian-13;extra"
    ch = plan(client, s, [vm], KEY).changes[0]
    assert (ch.field, ch.current, ch.desired) == ("tags", ["extra"], [])
    assert adopt(vm, {"field": "tags", "current": ["extra", "proxer", "proxer-from-debian-13"]}).tags == ["extra"]


def test_replace_from_the_api_forgets_the_host_key_and_runs_the_modules_again(env):  # noqa: F811
    c = env
    c.pve.add_image_template(9001, image="debian-13", name="debian-13-20261201-0400")
    web = {"name": "web01", "modules": [{"id": "timezone"}]}
    assert c.put("/api/vms/web01", json=web).status_code == 200
    assert run(c, "deploy")["status"] == "succeeded"
    kh = c.main.store.state_dir / "ssh" / "known_hosts" / "web01-100"
    kh.parent.mkdir(parents=True, exist_ok=True)
    kh.write_text("web01-100 ssh-ed25519 AAAAOLD\n")
    first_guest = c.guests["web01"]

    body = {**c.get("/api/vms/web01").json()["vm"], "image": "debian-13"}
    pre = c.post("/api/plan/preview", json=body).json()  # what the editor asks before saving
    assert [x["field"] for x in pre["replace"]] == ["image"] and pre["exists"] and not pre["unmanaged"]
    assert c.post("/api/plan/preview", json={**body, "image": "ubuntu-24.04", "cores": 4}).json()["replace"] == []
    assert c.put("/api/vms/web01", json=body).status_code == 200
    assert c.get("/api/plan").json()["summary"] == {"replace": 1}

    j = run(c, "deploy")  # without allow_replace: failed, old VM untouched, old guest not configured
    assert j["status"] == "failed" and kh.exists() and c.guests["web01"] is first_guest
    assert any("not replaced (needs 'allow replace')" in line for line in j["log"])

    j = run(c, "deploy", allow_replace=True, replace_vms=seen_replaces(c))
    assert j["status"] == "succeeded", "\n".join(j["log"])
    assert not kh.exists()  # the rebuilt guest's new host key is accepted
    assert c.guests["web01"] is not first_guest and c.guests["web01"].scripts  # modules ran on the new guest
    assert c.get("/api/vms/web01").json()["vm"]["vmid"] == 100
    assert "proxer-from-debian-13" in c.pve.vms[100]["config"]["tags"]
    assert c.get("/api/plan").json()["changes"] == []
    kindstat = [(e.get("kind"), e.get("status")) for e in j["events"] if e["type"] == "change"]
    assert {("destroy", "applied"), ("create", "applied"), ("replace", "applied")} <= set(kindstat)


def test_adopt_image_instead_of_replacing(env):  # noqa: F811
    c = env
    c.pve.add_image_template(9001, image="debian-13", name="debian-13-20261201-0400")
    assert c.put("/api/vms/web01", json={"name": "web01"}).status_code == 200
    assert run(c, "apply")["status"] == "succeeded"
    assert c.put("/api/vms/web01", json={"name": "web01", "image": "debian-13"}).status_code == 200
    assert run(c, "drift")["status"] == "succeeded"
    item = c.get("/api/drift").json()["items"][0]
    assert (item["kind"], item["field"], item["current"]) == ("replace", "image", "ubuntu-24.04")
    r = c.post("/api/drift/adopt", json={"vm": "web01", "field": "image", "expected": "debian-12"})
    assert r.status_code == 409 and r.json()["current"] == "ubuntu-24.04"
    r = c.post("/api/drift/adopt", json={"vm": "web01", "field": "image", "expected": "ubuntu-24.04"})
    assert r.status_code == 200 and r.json()["vm"]["image"] == "ubuntu-24.04"
    assert c.get("/api/plan").json()["changes"] == []


def test_missing_image_record_is_no_drift(env):  # noqa: F811
    c = env
    assert c.put("/api/vms/web01", json={"name": "web01"}).status_code == 200
    assert run(c, "apply")["status"] == "succeeded"
    c.pve.vms[100]["config"]["tags"] = "proxer"  # as created by 0.7
    assert [(x["kind"], x["field"]) for x in c.get("/api/plan").json()["changes"]] == [("update", "image")]
    assert run(c, "drift")["status"] == "succeeded" and c.get("/api/drift").json()["items"] == []
    assert run(c, "apply")["status"] == "succeeded"
    assert c.pve.vms[100]["config"]["tags"] == "proxer;proxer-from-ubuntu-24.04"


# --- import -----------------------------------------------------------------------------------
def foreign(pve):
    """VMs somebody made by hand on Proxmox."""
    pve.add_vm(200, "nas", status="running", cores=4, sockets=2, memory="8192", tags="storage;Prod",
               scsi0="tank:vm-200-disk-0,size=64G", scsi1="tank:vm-200-disk-1,size=500G", onboot=1,
               net0="virtio=AA:BB:CC:00:00:01,bridge=vmbr1,tag=30,firewall=1",
               ipconfig0="ip=192.168.30.5/24,gw=192.168.30.1",
               ciuser="admin", description="the NAS", hostpci0="0000:01:00.0")
    cfg = pve.add_vm(201, "Win_Server.lan", status="stopped", ostype="win11")["config"]
    del cfg["ide2"]  # no cloud-init drive
    cfg.pop("ipconfig0")
    pve.vms[202] = {"vmid": 202, "node": "pve", "status": "running", "polls": 0, "type": "lxc",
                    "config": {"name": "ct"}}


def test_import_list_preview_commit_and_manage(env):  # noqa: F811
    c = env
    assert c.put("/api/vms/web01", json={"name": "web01"}).status_code == 200
    assert run(c, "apply")["status"] == "succeeded"
    foreign(c.pve)
    before = {i: dict(v["config"]) for i, v in c.pve.vms.items()}
    writes = len([m for m, _, _ in c.pve.calls if m != "GET"])

    rows = {r["vmid"]: r for r in c.get("/api/import/vms").json()["vms"]}
    assert set(rows) == {100, 200, 201, 202}  # the template 9000 is left out
    assert rows[100]["managed_by"] == "web01" and not rows[100]["importable"]
    assert rows[200]["importable"] and rows[200]["managed_by"] is None and not rows[200]["tagged"]

    pv = {e["vmid"]: e for e in c.post("/api/import/vms/preview", json={"vmids": [200, 201, 100, 999]}).json()["vms"]}
    nas = pv[200]["vm"]
    assert pv[200]["conflicts"] == []
    assert (nas["name"], nas["vmid"], nas["cores"], nas["memory_mb"], nas["node"]) == ("nas", 200, 8, 8192, "pve")
    assert nas["disk"] == {"size_gb": 64, "storage": "tank"} and nas["user"] == "admin" and nas["on_boot"] is True
    assert nas["networks"] == [{"bridge": "vmbr1", "vlan": 30, "mode": "static", "address": "192.168.30.5/24",
                                "gateway": "192.168.30.1", "mac": "AA:BB:CC:00:00:01", "firewall": True}]
    assert nas["tags"] == ["storage"] and nas["imported"] is True and nas["baseline"] is False and nas["started"]
    notes = " | ".join(pv[200]["unmapped"])
    assert "scsi1: extra disk" in notes and "hostpci0" in notes and "image unknown" in notes
    assert "tags the spec does not accept: Prod" in notes and "2 CPU sockets" in notes
    assert "not a valid machine name" in pv[201]["conflicts"][0] and pv[201]["suggested_name"] == "win-server-lan"
    assert "already in the spec as web01" in pv[100]["conflicts"][0]
    assert "does not exist" in pv[999]["conflicts"][0]

    # all or nothing, and only with confirm
    assert c.post("/api/import/vms", json={"vmids": [200]}).status_code == 400
    r = c.post("/api/import/vms", json={"vmids": [200, 201], "confirm": True})
    assert r.status_code == 409 and not (c.ws / "vms" / "nas.yaml").exists()
    r = c.post("/api/import/vms", json={"vmids": [200, 201], "names": {"201": "win01"}, "confirm": True})
    assert r.status_code == 200 and r.json()["imported"] == ["nas", "win01"], r.text
    win = yaml.safe_load((c.ws / "vms" / "win01.yaml").read_text())
    assert win["vmid"] == 201 and win["imported"] is True and win["image"] == "unknown"
    assert "import nas, win01 from Proxmox" in git(c.ws, "log", "--oneline")
    # the import did not change anything on Proxmox
    assert {i: v["config"] for i, v in c.pve.vms.items()} == before
    assert len([m for m, _, _ in c.pve.calls if m != "GET"]) == writes

    # re-import: no duplicates
    rows = {r["vmid"]: r for r in c.get("/api/import/vms").json()["vms"]}
    assert rows[200]["managed_by"] == "nas" and not rows[200]["importable"]
    assert c.post("/api/import/vms", json={"vmids": [200], "confirm": True}).status_code == 409
    c.pve.add_vm(203, "nas")  # another VM with a name that is taken
    assert "already exists in the spec" in \
        c.post("/api/import/vms/preview", json={"vmids": [203]}).json()["vms"][0]["conflicts"][0]

    # the plan right after: read-only, nothing proposed; jobs leave the VMs alone and do not fail
    plan_ = c.get("/api/plan").json()
    assert plan_["summary"] == {"unmanaged": 2}
    assert all("not managed: tag missing" in ch["note"] for ch in plan_["changes"])
    j = run(c, "deploy", allow_destroy=True, allow_replace=True)
    assert j["status"] == "succeeded", "\n".join(j["log"])
    assert run(c, "drift")["status"] == "succeeded" and c.get("/api/drift").json()["items"] == []
    assert run(c, "power", "nas", action="stop")["status"] == "failed" and c.pve.vms[200]["status"] == "running"
    c.put("/api/vms/nas", json={**c.get("/api/vms/nas").json()["vm"], "modules": [{"id": "timezone"}]})
    j = run(c, "configure", "nas")
    assert "nas" not in c.guests and any("imported and not managed yet" in line for line in j["log"])
    assert run(c, "destroy", "nas")["status"] == "failed" and 200 in c.pve.vms
    assert {i: c.pve.vms[i]["config"] for i in (200, 201)} == {i: before[i] for i in (200, 201)}

    # the explicit hand-over adds the tag and nothing else
    assert c.post("/api/vms/nas/manage", json={"vmid": 200}).status_code == 400
    assert c.post("/api/vms/nas/manage", json={"vmid": 201, "confirm": True}).status_code == 409
    assert c.post("/api/vms/web01/manage", json={"vmid": 100, "confirm": True}).status_code == 409
    r = c.post("/api/vms/nas/manage", json={"vmid": 200, "confirm": True})
    assert r.status_code == 200 and r.json()["tags"] == ["Prod", "proxer", "storage"]
    after = dict(c.pve.vms[200]["config"])
    assert after.pop("tags") == "Prod;proxer;storage" and after == {k: v for k, v in before[200].items() if k != "tags"}

    # now managed: the plan never proposes replace, destroy or a smaller disk for it
    changes = [ch for ch in c.get("/api/plan").json()["changes"] if ch["vm"] == "nas"]
    assert changes and {ch["kind"] for ch in changes} == {"update"}
    assert {ch["field"] for ch in changes} <= {"sshkeys", "tags"}
    # not even when the spec changes image, storage or node
    spec = c.get("/api/vms/nas").json()["vm"]
    c.put("/api/vms/nas", json={**spec, "image": "ubuntu-24.04", "disk": {"size_gb": 64, "storage": "local-lvm"}})
    assert "replace" not in {ch["kind"] for ch in c.get("/api/plan").json()["changes"]}
    j = run(c, "apply", "nas", allow_replace=True)
    assert j["status"] == "succeeded" and c.pve.vms[200]["config"]["scsi0"] == before[200]["scsi0"]
    assert "proxer-from-" not in c.pve.vms[200]["config"]["tags"]


def test_import_needs_write_access(env):  # noqa: F811
    c = env
    foreign(c.pve)
    ro, rw, admin = token(c, "reader", "read"), token(c, "writer", "write"), token(c, "boss", "admin")
    c.cookies.clear()
    assert c.get("/api/import/vms", headers=ro).status_code == 403
    assert c.post("/api/import/vms/preview", headers=ro, json={"vmids": [200]}).status_code == 403
    assert c.post("/api/import/vms", headers=ro, json={"vmids": [200], "confirm": True}).status_code == 403
    assert c.post("/api/vms/nas/manage", headers=ro, json={"vmid": 200, "confirm": True}).status_code == 403
    # an operator can import (files only), but only an admin widens what Proxer may change or destroy
    assert c.post("/api/import/vms", headers=rw, json={"vmids": [200], "confirm": True}).status_code == 200
    assert c.post("/api/vms/nas/manage", headers=rw, json={"vmid": 200, "confirm": True}).status_code == 403
    assert "proxer" not in c.pve.vms[200]["config"]["tags"].split(";")
    assert c.post("/api/vms/nas/manage", headers=admin, json={"vmid": 200, "confirm": True}).status_code == 200
    assert c.post("/api/plan/preview", headers=ro, json={"name": "x"}).status_code == 200
    assert c.get("/api/import/vms", headers=rw).status_code == 200


def test_import_and_adopt_over_mcp(env):  # noqa: F811
    c = env
    foreign(c.pve)
    h = token(c, "agent", "write")
    rows = call(c, h, "import_candidates")["structuredContent"]["vms"]
    assert {r["vmid"] for r in rows if r["importable"]} == {200, 201, 202}
    assert call(c, h, "import_preview", vmids=[200])["structuredContent"]["vms"][0]["vm"]["name"] == "nas"
    assert call(c, h, "import_vms", vmids=[200], confirm=False)["isError"]
    assert not call(c, h, "import_vms", vmids=[200], confirm=True)["isError"]
    assert call(c, h, "manage_imported_vm", name="nas", vmid=200, confirm=True)["isError"]  # admins only
    boss = token(c, "boss", "admin")
    assert not call(c, boss, "manage_imported_vm", name="nas", vmid=200, confirm=True)["isError"]
    assert "proxer" in c.pve.vms[200]["config"]["tags"]
    c.pve.vms[200]["config"]["cores"] = 2  # 2 sockets x 2 cores now, the spec says 8
    stale = call(c, h, "adopt_drift", vm="nas", field="cores", expected=6)
    assert stale["isError"] and "409" in stale["content"][0]["text"]
    assert not call(c, h, "adopt_drift", vm="nas", field="cores", expected=4)["isError"]
    assert c.get("/api/vms/nas").json()["vm"]["cores"] == 4


def test_imported_vm_that_is_gone_or_on_another_node(pve, client):
    s = Settings()
    gone = VM(name="gone", vmid=300, image="unknown", imported=True)
    p = plan(client, s, [gone], KEY)
    assert kinds(p) == [("error", None)] and "no longer exists" in p.changes[0].note
    pve.add_vm(301, "far", tags="proxer", node="pve2")
    far = VM(name="far", vmid=301, image="unknown", imported=True, node="pve")
    p = plan(client, s, [far], KEY)
    assert kinds(p) == [("error", "node")]
    assert adopt(far, p.changes[0].to_dict()).node == "pve2"
    ok, _, _ = apply(client, [far], allow_replace=True)
    assert not ok and 301 in pve.vms


def test_a_job_never_replaces_a_vm(env):  # noqa: F811
    from test_pipelines import start

    c = env
    c.pve.add_image_template(9001, image="debian-13", name="debian-13-20261201-0400")
    assert c.put("/api/vms/web01", json={"name": "web01", "modules": [{"id": "timezone"}]}).status_code == 200
    assert run(c, "deploy")["status"] == "succeeded"
    body = {**c.get("/api/vms/web01").json()["vm"], "image": "debian-13"}
    assert c.put("/api/vms/web01", json=body).status_code == 200

    step = {"name": "roll", "action": "deploy", "hosts": {"all": True}}
    jd = {"id": "nightly", "stages": [{"name": "s", "steps": [step]}]}
    locked = {**jd, "stages": [{"name": "s", "steps": [{**step, "options": {"allow_replace": True}}]}]}
    r = c.put("/api/job-defs/nightly", json=locked)  # refused at save
    assert r.status_code == 422 and "a job never replaces VMs" in r.text and "Rollout page" in r.text

    def not_replaced(j):
        assert j["status"] == "failed" and c.get("/api/plan").json()["summary"] == {"replace": 1}
        assert any("not replaced (a job never replaces VMs; confirm it on the Rollout page): web01" in line
                   for line in j["log"])

    assert c.put("/api/job-defs/nightly", json=jd).status_code == 200
    not_replaced(start(c))

    # refused at run: even a definition that got past the model never passes the option on
    from proxer.models import JobDef

    loose = JobDef(**jd)
    for action in ("deploy", "apply"):
        loose.stages[0].steps[0].action = action
        loose.stages[0].steps[0].options = {"allow_replace": True}
        not_replaced(c.get(f"/api/jobs/{c.main.runner.submit_pipeline(loose, wait=True).id}").json())

    # a file edited by hand: listed with the reason, and it does not start
    f = c.main.store.jobs_dir / "nightly.yaml"
    f.write_text(yaml.safe_dump(locked))
    assert "a job never replaces VMs" in c.get("/api/job-defs").json()["broken"]["jobs/nightly.yaml"]
    r = c.post("/api/job-defs/nightly/run", json={})
    assert r.status_code == 422 and "a job never replaces VMs" in r.json()["detail"]

    j = run(c, "apply", allow_replace=True, replace_vms=seen_replaces(c))  # the Rollout page still can
    assert j["status"] == "succeeded", j["log"]
    assert c.get("/api/plan").json()["summary"] == {}


def test_allow_replace_is_removed_from_existing_jobs(tmp_path, caplog):
    from proxer.store import Store

    st = Store(tmp_path / "ws")
    st.init()
    old = {"id": "nightly", "triggers": {"schedules": ["0 3 * * *"]}, "stages": [{"name": "s", "steps": [
        {"name": "a", "action": "apply", "options": {"allow_replace": True}},
        {"name": "d", "action": "deploy", "options": {"allow_replace": "${rebuild}"}},
        {"name": "u", "action": "upgrade", "options": {"reboot": True}}]}]}
    (st.jobs_dir / "nightly.yaml").write_text(yaml.safe_dump(old))
    (st.jobs_dir / "broken.yaml").write_text("stages: [1, {steps: 3}]\n")
    (st.root / "schedules.yaml").write_text(yaml.safe_dump({"schedules": [  # a 0.3 workspace
        {"id": "roll", "cron": "0 4 * * 0", "action": "apply", "options": {"allow_replace": True}}]}))
    st.commit("old workspace")
    assert st.list_jobdefs() == []

    st.init()
    jd = st.get_jobdef("nightly")
    assert [s.options for s in jd.stages[0].steps] == [{}, {}, {"reboot": True}]
    assert jd.enabled and jd.triggers.schedules == ["0 3 * * *"]
    roll = st.get_jobdef("roll")
    assert roll.enabled and roll.stages[0].steps[0].options == {} and "allow_replace" in roll.description
    assert st.history(1)[0]["subject"] == "proxer: remove allow_replace from jobs (nightly)"
    assert "allow_replace removed from the job(s) nightly" in caplog.text
    assert not st._git("status", "--porcelain").strip() and list(st.broken_jobdefs()) == ["jobs/broken.yaml"]
    assert st.migrate_job_replace() == []  # once


# --- a replace is bound to what was confirmed ----------------------------------------------------
def two_built(client, pve):
    """web01 (VM 100) and db01 (VM 101, with a data disk), both built from ubuntu-24.04."""
    ok, r, ids = apply(client, [VM(name="web01", image=IMG), VM(name="db01", image=IMG, disks=[{"size_gb": 50}])])
    assert ok and ids == {"web01": 100, "db01": 101}, r.lines
    pve.calls.clear()
    return VM(name="web01", image=IMG, vmid=100), VM(name="db01", image=IMG, vmid=101, disks=[{"size_gb": 50}])


WRITES = ("POST", "PUT", "DELETE")


def test_replace_change_names_every_disk_that_is_lost(pve, client):
    web, db = two_built(client, pve)
    p = plan(client, Settings(), [web, db.model_copy(update={"image": "debian-13"})], KEY)
    ch, = [c for c in p.changes if c.kind == "replace"]
    assert ch.vmid == 101 and len(ch.loses) == 2 and ch.loses[0].startswith("scsi0: ")
    assert ch.loses[1] == "scsi10: 50 GB on local-lvm" and ch.to_dict()["loses"] == ch.loses


def test_another_vm_in_the_replace_stops_the_run_before_any_write(pve, client):
    web, db = two_built(client, pve)
    new_web = web.model_copy(update={"image": "debian-13"})
    confirmed = seen(plan(client, Settings(), [new_web, db], KEY))  # the person saw: web01 only
    assert list(confirmed) == [100]
    new_db = db.model_copy(update={"image": "debian-13"})  # the spec moved on before the run started
    ok, r, _ = apply(client, [new_web, new_db], allow_replace=True, replace=confirmed)
    assert not ok and not any(pve.paths(m) for m in WRITES)
    assert any("db01 (VM 101) would be replaced, but it was not confirmed" in line for line in r.lines)
    assert any(e["type"] == "replace-changed" for e in r.events)
    # the identical plan runs, and only what was confirmed is replaced
    ok, r, _ = apply(client, [new_web, db], allow_replace=True, replace=confirmed)
    assert ok and len(pve.data_for("DELETE", r"/qemu/100$")) == 1 and not pve.data_for("DELETE", r"/qemu/101$")


def test_another_reason_or_another_disk_stops_the_run(pve, client):
    web, db = two_built(client, pve)
    new_db = db.model_copy(update={"image": "debian-13"})
    confirmed = seen(plan(client, Settings(), [web, new_db], KEY))
    # Proxmox changes between the preview and the run: one more disk on the VM
    pve.vms[101]["config"]["scsi11"] = "local-lvm:vm-101-disk-2,size=200G"
    ok, r, _ = apply(client, [web, new_db], allow_replace=True, replace=confirmed)
    assert not ok and not any(pve.paths(m) for m in WRITES)
    assert any("scsi11: 200 GB on local-lvm" in line and "not what was confirmed" in line for line in r.lines)
    del pve.vms[101]["config"]["scsi11"]
    # another reason for the same VM: it was confirmed for the image, now the storage differs too
    moved = new_db.model_copy(update={"disk": Disk(size_gb=new_db.disk.size_gb, storage="fast")})
    ok, r, _ = apply(client, [web, moved], allow_replace=True, replace=confirmed)
    assert not ok and not any(pve.paths(m) for m in WRITES)
    assert any("storage local-lvm → fast" in line for line in r.lines)
    # and the image it was built from is another one than the person saw
    pve.vms[101]["config"]["tags"] = "proxer;proxer-from-debian-12"
    ok, r, _ = apply(client, [web, new_db], allow_replace=True, replace=confirmed)
    assert not ok and not any(pve.paths(m) for m in WRITES)


def test_replace_without_confirmed_vms_needs_one_named_machine(pve, client):
    web, db = two_built(client, pve)
    new = [web.model_copy(update={"image": "debian-13"}), db.model_copy(update={"image": "debian-13"})]
    ok, r, _ = apply(client, new, allow_replace=True, replace=None)
    assert not ok and not any(pve.paths(m) for m in WRITES)
    assert sum("names no VM" in line for line in r.lines) == 2
    ok, r, _ = apply(client, new, allow_replace=True, replace=None, only={"web01"})  # one machine, by name
    assert ok and pve.data_for("DELETE", r"/qemu/100$") and not pve.data_for("DELETE", r"/qemu/101$")
    # the VM ID alone (the CLI): bound to the VM, not to the values
    ok, r, _ = apply(client, new, allow_replace=True, replace={101: None})
    assert ok and pve.data_for("DELETE", r"/qemu/101$"), r.lines


def test_confirmed_replace_over_the_api_and_again(env):  # noqa: F811
    c = env
    c.pve.add_image_template(9001, image="debian-13", name="debian-13")
    for n in ("web01", "db01"):
        assert c.put(f"/api/vms/{n}", json={"name": n}).status_code == 200
    assert run(c, "apply")["status"] == "succeeded"
    web = {**c.get("/api/vms/web01").json()["vm"], "image": "debian-13"}
    assert c.put("/api/vms/web01", json=web).status_code == 200
    confirmed = seen_replaces(c)
    assert [x["vmid"] for x in confirmed] == [101] and confirmed[0]["changes"][0]["loses"]
    # options are strict: a misspelt key or a string for the ID is refused, nothing starts
    for bad in ([{"vmid": "101"}], [{"vmid": 101, "why": "x"}], [{"vmid": 101, "changes": [{"current": "a"}]}], "101"):
        r = c.post("/api/jobs", json={"action": "apply", "options": {"allow_replace": True, "replace_vms": bad}})
        assert r.status_code == 422, r.text
    # no list and no target: refused by the run, before anything changes
    c.pve.calls.clear()
    j = run(c, "apply", allow_replace=True)
    assert j["status"] == "failed" and any("names no VM" in line for line in j["log"])
    # the spec changes after the confirmation: a second VM would be replaced
    db = {**c.get("/api/vms/db01").json()["vm"], "image": "debian-13"}
    assert c.put("/api/vms/db01", json=db).status_code == 200
    j = run(c, "deploy", allow_replace=True, replace_vms=confirmed)
    assert j["status"] == "failed", j["log"]
    assert any("db01 (VM 100) would be replaced, but it was not confirmed" in line for line in j["log"])
    assert any("nothing was changed" in line for line in j["log"])
    assert not any(c.pve.paths(m) for m in WRITES)
    # confirmed again with the plan as it is now: both are replaced
    j = run(c, "apply", allow_replace=True, replace_vms=seen_replaces(c))
    assert j["status"] == "succeeded", j["log"]
    assert len(c.pve.paths("DELETE")) == 2 and c.get("/api/plan").json()["summary"] == {}
    # the same run again: the confirmation is still in its options, and nothing is left to replace
    c.pve.calls.clear()
    r = c.post(f"/api/jobs/{j['id']}/rerun")
    assert r.status_code == 200, r.text
    for _ in range(400):
        again = c.get(f"/api/jobs/{r.json()['id']}").json()
        if again["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.05)
    assert again["status"] == "succeeded" and not c.pve.paths("DELETE"), again["log"]
    # a target machine without a list is one named VM
    web = {**c.get("/api/vms/web01").json()["vm"], "image": "ubuntu-24.04"}
    assert c.put("/api/vms/web01", json=web).status_code == 200
    j = run(c, "apply", "web01", allow_replace=True)
    assert j["status"] == "succeeded" and c.pve.data_for("DELETE", r"/qemu/101$"), j["log"]


def test_cli_replace_needs_the_vm_ids_or_a_name(env, monkeypatch, capsys):  # noqa: F811
    c = env
    c.pve.add_image_template(9001, image="debian-13", name="debian-13")
    for n in ("web01", "db01"):
        assert c.put(f"/api/vms/{n}", json={"name": n}).status_code == 200
    assert run(c, "apply")["status"] == "succeeded"  # db01 = VM 100, web01 = VM 101
    for n in ("web01", "db01"):
        vm = {**c.get(f"/api/vms/{n}").json()["vm"], "image": "debian-13"}
        assert c.put(f"/api/vms/{n}", json=vm).status_code == 200
    from proxer import cli

    class Same:  # the CLI closes its client; the test keeps using this one
        def __enter__(self):
            return c

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(cli, "_cli_token", lambda: "t")
    monkeypatch.setattr(cli, "_http_client", lambda url, token: Same())
    c.pve.calls.clear()
    assert cli.main(["apply", "--allow-replace"]) == 1
    assert "names no VM" in capsys.readouterr().out and not c.pve.paths("DELETE")
    assert cli.main(["apply", "--allow-replace", "--replace-vmid", "100"]) == 1  # web01 was not named
    assert "web01 (VM 101) would be replaced, but it was not confirmed" in capsys.readouterr().out
    assert not c.pve.paths("DELETE")
    assert cli.main(["apply", "--allow-replace", "--replace-vmid", "100", "--replace-vmid", "101"]) == 0
    assert len(c.pve.paths("DELETE")) == 2
    vm = {**c.get("/api/vms/web01").json()["vm"], "image": "ubuntu-24.04"}
    assert c.put("/api/vms/web01", json=vm).status_code == 200
    assert cli.main(["apply", "web01", "--allow-replace"]) == 0 and len(c.pve.paths("DELETE")) == 3


# --- the last backup before a replace ---------------------------------------------------------
HOUR = 3600


def replace_plan(client, pve, s):
    """web01 = VM 100 with a data disk, and a spec that replaces it."""
    ok, r, ids = apply(client, [VM(name="web01", image=IMG, disks=[{"size_gb": 50}])], s)
    assert ok and ids == {"web01": 100}, r.lines
    pve.calls.clear()
    return VM(name="web01", vmid=100, image="debian-13", disks=[{"size_gb": 50}])


def backup_of_plan(client, s, new):
    ch, = [c for c in plan(client, s, [new], KEY).changes if c.kind == "replace"]
    return ch.backup


def test_plan_names_time_and_place_of_the_last_backup(pve, client):
    s = Settings()
    new = replace_plan(client, pve, s)
    assert backup_of_plan(client, s, new)["state"] == "unknown"  # no backup storage is visible at all
    now = time.time()
    pve.add_backup(100, now - 30 * HOUR, "nas")
    pve.add_backup(100, now - 2 * HOUR, "pbs")
    pve.add_backup(100, now - 1 * HOUR, "pbs", verification={"state": "failed"})  # no proof
    pve.add_backup(101, now, "pbs")  # another VM
    b = backup_of_plan(client, s, new)
    assert b["state"] == "current" and b["storage"] == "pbs" and abs(b["time"] - (now - 2 * HOUR)) < 2
    assert b["volid"].startswith("pbs:backup/vm/100/") and "on pbs (2 h old)" in b["text"]
    # stale: older than the configured age
    b = backup_of_plan(client, s.model_copy(update={"replace_backup_max_age_hours": 1}), new)
    assert b["state"] == "stale" and "older than 1 h" in b["text"]
    # missing: the storages are readable and hold nothing for this VM
    pve.storage_content["pbs"] = pve.storage_content["nas"] = []
    b = backup_of_plan(client, s, new)
    assert b["state"] == "missing" and b["text"] == "none found on nas, pbs" and b["time"] is None
    # not readable: unknown, never "missing"
    pve.forbidden_storages.add("pbs")
    b = backup_of_plan(client, s, new)
    assert b["state"] == "unknown" and "pbs" in b["text"]
    # switched off: nothing is asked
    pve.calls.clear()
    assert backup_of_plan(client, s.model_copy(update={"replace_backup": "off"}), new) is None
    assert not [p for p in pve.paths("GET") if "/storage" in p]
    assert not any(pve.paths(m) for m in WRITES)  # the check itself only reads


@pytest.mark.parametrize("case", ["stale", "missing", "unreadable"])
def test_block_rule_keeps_the_vm_before_it_is_stopped(pve, client, case):
    s = Settings(replace_backup="block")
    new = replace_plan(client, pve, s)
    pve.add_backup(100, time.time() - 30 * HOUR, "pbs")
    if case == "missing":
        pve.storage_content["pbs"] = []
    elif case == "unreadable":
        pve.forbidden_storages.add("pbs")
    ok, r, _ = apply(client, [new], s, allow_replace=True)
    assert not ok and any("not replacing: no current backup of VM 100" in line for line in r.lines), r.lines
    assert not any(pve.paths(m) for m in WRITES) and pve.vms[100]["status"] == "running"
    assert "scsi10" in pve.vms[100]["config"]


def test_a_machine_has_a_rule_of_its_own(pve, client):
    """VM.replace_backup holds instead of the setting, in the plan and right before the VM is stopped."""
    new = replace_plan(client, pve, Settings()).model_copy(update={"replace_backup": "block"})
    pve.storage_content["pbs"] = []
    assert backup_of_plan(client, Settings(), new)["rule"] == "block"
    ok, r, _ = apply(client, [new], Settings(), allow_replace=True)  # the setting only warns
    assert not ok and any("not replacing: no current backup of VM 100" in line and "the rule of this machine" in line
                          for line in r.lines), r.lines
    assert not any(pve.paths(m) for m in WRITES) and pve.vms[100]["status"] == "running"
    # the other way round: the setting blocks, this machine is let through, and one is not asked at all
    strict = Settings(replace_backup="block")
    assert backup_of_plan(client, strict, new.model_copy(update={"replace_backup": None}))["rule"] == "block"
    pve.calls.clear()
    assert backup_of_plan(client, strict, new.model_copy(update={"replace_backup": "off"})) is None
    assert not [p for p in pve.paths("GET") if "/storage" in p]
    ok, r, _ = apply(client, [new.model_copy(update={"replace_backup": "warn"})], strict, allow_replace=True)
    assert ok and pve.data_for("DELETE", r"/qemu/100$"), r.lines
    assert any(line.startswith("! web01: last backup of VM 100") for line in r.lines)
    with pytest.raises(ValueError):
        VM(name="x", image=IMG, replace_backup="sometimes")
    assert "replace_backup" not in VM(name="x", image=IMG).model_dump(exclude_none=True)


def test_block_rule_lets_a_current_backup_through_and_warn_only_says_it(pve, client):
    s = Settings(replace_backup="block")
    new = replace_plan(client, pve, s)
    pve.add_backup(100, time.time() - 3 * HOUR, "pbs")
    ok, r, _ = apply(client, [new], s, allow_replace=True)
    assert ok and pve.data_for("DELETE", r"/qemu/100$"), r.lines
    said = next(i for i, line in enumerate(r.lines) if "last backup of VM 100" in line and "on pbs (3 h old)" in line)
    assert said < next(i for i, line in enumerate(r.lines) if "stopping VM 100" in line)
    # warn (the default): a missing backup is said, the confirmed replace still happens
    s = Settings()
    pve.storage_content["pbs"] = []
    back = VM(name="web01", image=IMG, vmid=100, disks=[{"size_gb": 50}])
    ok, r, _ = apply(client, [back], s, allow_replace=True)
    assert ok and any(line.startswith("! web01: last backup of VM 100: none found on pbs") for line in r.lines)


def test_backup_rule_is_a_validated_setting(env):  # noqa: F811
    c = env
    st = c.get("/api/settings").json()
    st = st.get("settings", st)
    assert st["replace_backup"] == "warn" and st["replace_backup_max_age_hours"] == 24
    assert c.put("/api/settings", json={**st, "replace_backup": "sometimes"}).status_code == 422
    assert c.put("/api/settings", json={**st, "replace_backup_max_age_hours": 0}).status_code == 422
    assert c.put("/api/settings", json={**st, "replace_backup": "block"}).status_code == 200
    # over the API: the plan carries the proof, the blocked run changes nothing
    c.pve.add_image_template(9001, image="debian-13", name="debian-13")
    assert c.put("/api/vms/web01", json={"name": "web01"}).status_code == 200
    assert run(c, "apply")["status"] == "succeeded"
    vm = {**c.get("/api/vms/web01").json()["vm"], "image": "debian-13"}
    assert c.put("/api/vms/web01", json=vm).status_code == 200
    c.pve.add_backup(100, time.time() - 100 * HOUR, "pbs")
    ch, = [x for x in c.get("/api/plan").json()["changes"] if x["kind"] == "replace"]
    assert ch["backup"]["state"] == "stale" and ch["backup"]["storage"] == "pbs"
    c.pve.calls.clear()
    j = run(c, "apply", allow_replace=True, replace_vms=seen_replaces(c))
    assert j["status"] == "failed" and any("no current backup of VM 100" in line for line in j["log"])
    assert not any(c.pve.paths(m) for m in WRITES)
    c.pve.add_backup(100, time.time() - HOUR, "pbs")
    j = run(c, "apply", allow_replace=True, replace_vms=seen_replaces(c))
    assert j["status"] == "succeeded", j["log"]
