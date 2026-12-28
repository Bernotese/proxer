"""Warnings of a plan about what does not fit: memory, cores, disks and addresses. They stop nothing.

The fake node has 32 GB of memory and 8 cores, each storage 60 of 100 GB free."""
from ipaddress import IPv4Address

import pytest
import yaml
from test_api import env, run  # noqa: F401 - the fixture is used by name

from proxer.proxmox import ProxmoxError

GB = 1024


def vm(name="web01", **more):
    return {"name": name, "cores": 2, "memory_mb": 2 * GB, "disk": {"size_gb": 10}, "disks": [], **more}


def static(address):
    return [{"mode": "static", "address": address}]


def preview(c, body):
    r = c.post("/api/plan/preview", json=body)
    assert r.status_code == 200, r.text
    return r.json()["warnings"]


def texts(found, kind, unknown=False):
    assert all(w["unknown"] is unknown for w in found if w["kind"] == kind)
    return [w["text"] for w in found if w["kind"] == kind]


def save(c, **body):
    r = c.put(f"/api/vms/{body['name']}", json=body)
    assert r.status_code == 200, r.text


def built(c, **more):
    """web01 on Proxmox as its spec says."""
    save(c, **vm(**more))
    assert run(c, "apply")["status"] == "succeeded"
    c.main.status.clear()


def without(c, monkeypatch, *kinds):
    """Proxmox leaves these kinds of rows out of its resource list, like for a token without the right to see them."""
    client = c.main.engine.client

    def limited(*a, **kw):
        out = client(*a, **kw)
        get = out.get
        out.get = lambda path, **q: [r for r in get(path, **q) if r.get("type") not in kinds] \
            if path == "/cluster/resources" else get(path, **q)
        return out
    monkeypatch.setattr(c.main.engine, "client", limited)


# --- memory and cores ------------------------------------------------------------------------------
def test_a_machine_that_fits_gives_no_warning(env):  # noqa: F811
    assert preview(env, vm()) == []


def test_memory_that_just_fits_and_one_step_more(env):  # noqa: F811
    env.pve.add_vm(300, "other", status="running", memory=str(16 * GB))
    env.pve.add_vm(301, "off", memory=str(64 * GB))  # stopped, and a template: neither uses memory
    assert preview(env, vm(memory_mb=16 * GB)) == []
    (text,) = texts(preview(env, vm(memory_mb=16 * GB + 128)), "memory")
    assert text == ("the machines that run on pve would have 32.2 GB of memory together, 16.2 GB of it this one; "
                    "the node has 32 GB")
    # one that is not started uses none
    assert preview(env, vm(memory_mb=16 * GB + 128, started=False)) == []


def test_memory_counts_the_machines_that_are_not_rolled_out_yet(env):  # noqa: F811
    save(env, **vm("db01", memory_mb=20 * GB))
    save(env, **vm("off01", memory_mb=20 * GB, started=False))
    assert preview(env, vm(memory_mb=12 * GB)) == []
    assert texts(preview(env, vm(memory_mb=13 * GB)), "memory")


def test_more_than_the_node_has_at_all(env):  # noqa: F811
    found = preview(env, vm(memory_mb=512 * GB, cores=16, started=False))
    assert texts(found, "memory") == ["it gets 512 GB of memory, the node pve has 32 GB"]
    assert texts(found, "cores") == ["it gets 16 cores, the node pve has 8: Proxmox does not start such a VM"]
    assert preview(env, vm(cores=8)) == []
    ct = {"name": "ct01", "type": "container", "cores": 9}
    assert texts(preview(env, ct), "cores") == ["it gets 9 cores, the node pve has 8"]


def test_an_existing_machine_counts_once(env):  # noqa: F811
    built(env, memory_mb=20 * GB)
    assert preview(env, vm(memory_mb=20 * GB)) == []
    assert preview(env, vm(memory_mb=32 * GB)) == []  # not 20 + 32
    assert texts(preview(env, vm(memory_mb=33 * GB)), "memory")
    # what it is already is no news, whatever else is on the node
    env.pve.add_vm(300, "other", status="running", memory=str(30 * GB))
    assert preview(env, vm(memory_mb=20 * GB)) == []
    assert preview(env, vm(memory_mb=10 * GB)) == []  # less than before: it only gets better


# --- disks ------------------------------------------------------------------------------------------
def test_a_disk_larger_than_the_free_space(env):  # noqa: F811
    assert preview(env, vm(disk={"size_gb": 60})) == []
    assert texts(preview(env, vm(disk={"size_gb": 61})), "disk") == \
        ["it needs 61 GB more on local-lvm on pve, 60 GB are free"]
    # all disks of a machine on one storage together
    assert texts(preview(env, vm(disk={"size_gb": 30}, disks=[{"size_gb": 31}])), "disk")
    ct = {"name": "ct01", "type": "container", "container": {"volumes": [{"mount": "/srv", "size_gb": 5000}]}}
    assert texts(preview(env, ct), "disk")


def test_an_existing_disk_counts_with_what_it_grows(env):  # noqa: F811
    built(env, disk={"size_gb": 50}, disks=[{"size_gb": 50}])
    assert preview(env, vm(disk={"size_gb": 50}, disks=[{"size_gb": 50}])) == []
    assert preview(env, vm(disk={"size_gb": 80}, disks=[{"size_gb": 80}])) == []
    assert texts(preview(env, vm(disk={"size_gb": 80}, disks=[{"size_gb": 81}])), "disk") == \
        ["it needs 61 GB more on local-lvm on pve, 60 GB are free"]


def test_a_rebuild_gives_the_space_of_the_old_disks_back(env):  # noqa: F811
    built(env, disk={"size_gb": 50})
    env.pve.add_image_template(9001, "debian-13", "debian-13")
    body = vm(disk={"size_gb": 110}, image="debian-13")
    assert env.post("/api/plan/preview", json=body).json()["replace"]
    assert preview(env, body) == []
    assert texts(preview(env, {**body, "disk": {"size_gb": 111}}), "disk")


# --- addresses ----------------------------------------------------------------------------------------
def test_an_address_that_is_taken(env, quiet_network):  # noqa: F811
    built(env)  # by DHCP, the guest agent reports 10.0.0.<VM ID>
    vmid = env.get("/api/vms/web01").json()["vm"]["vmid"]
    env.pve.add_vm(300, "foreign", ipconfig0="ip=10.0.0.30/24")
    save(env, **vm("db01", networks=static("10.0.0.40/24")))
    quiet_network.add(IPv4Address("10.0.0.50"))
    for address, text in ((f"10.0.0.{vmid}", f"10.0.0.{vmid} belongs to web01 right now"),
                          ("10.0.0.30", "10.0.0.30 belongs to foreign (VM ID 300, not in the spec)"),
                          ("10.0.0.40", "10.0.0.40 belongs to db01"),
                          ("10.0.0.50", "something answers on 10.0.0.50 already")):
        assert texts(preview(env, vm("new01", networks=static(f"{address}/24"))), "address") == [text]
    assert preview(env, vm("new01", networks=static("10.0.0.60/24"))) == []


def test_a_file_with_a_gateway_that_leads_nowhere(env, quiet_network):  # noqa: F811
    """Saved by an older Proxer or by hand: it stays readable, the rollout says what is wrong, also when the machine
    is there already and Proxmox has nothing to change."""
    save(env, **vm(networks=static("10.0.0.60/24")))
    path = env.ws / "vms" / "web01.yaml"
    spec = yaml.safe_load(path.read_text())
    spec["networks"][0]["gateway"] = "10.0.0.60"
    path.write_text(yaml.safe_dump(spec))
    assert env.get("/api/vms/web01").json()["vm"]["networks"][0]["gateway"] == "10.0.0.60"
    for _ in range(2):
        warnings = env.get("/api/rollout").json()["proxmox"]["warnings"]
        assert ["own address" in t for t in texts(warnings, "address")] == [True]
        assert run(env, "apply")["status"] == "succeeded"
    # it is in nobody's way: the list loads, other machines are saved and rolled out
    save(env, **vm("db01", networks=static("10.0.0.61/24")))
    assert {m["vm"]["name"] for m in env.get("/api/vms").json()} == {"web01", "db01"}
    assert run(env, "apply")["status"] == "succeeded"
    # the editor opens it, refuses another change with the reason, and takes the correction, which is rolled out
    body = env.get("/api/vms/web01").json()["vm"]
    assert ["own address" in t for t in texts(preview(env, body), "address")] == [True]
    r = env.put("/api/vms/web01", json={**body, "cores": 3})
    assert r.status_code == 422 and "network card 0: gateway 10.0.0.60" in r.json()["detail"]
    body["networks"][0]["gateway"] = "10.0.0.1"
    save(env, **body)
    assert texts(env.get("/api/rollout").json()["proxmox"]["warnings"], "address") == []
    assert run(env, "apply")["status"] == "succeeded"
    assert env.pve.vms[body["vmid"]]["config"]["ipconfig0"] == "ip=10.0.0.60/24,gw=10.0.0.1"


def test_a_machine_does_not_collide_with_itself(env, quiet_network):  # noqa: F811
    built(env)
    own = f"10.0.0.{env.get('/api/vms/web01').json()['vm']['vmid']}"
    quiet_network.add(IPv4Address(own))
    assert preview(env, vm(networks=static(f"{own}/24"))) == []  # the lease becomes its fixed address
    save(env, **vm(networks=static(f"{own}/24")))
    assert run(env, "apply")["status"] == "succeeded"
    assert preview(env, vm(networks=static(f"{own}/24"), cores=3)) == []


# --- what Proxmox does not say ----------------------------------------------------------------------------
def test_missing_data_is_unknown_not_fine(env, monkeypatch):  # noqa: F811
    without(env, monkeypatch, "node", "storage")
    found = preview(env, vm())
    assert "whether the machine fits is unknown" in texts(found, "memory", unknown=True)[0]
    assert "whether the 10 GB more fit is unknown" in texts(found, "disk", unknown=True)[0]
    assert "whether 2 are too many is unknown" in texts(found, "cores", unknown=True)[0]
    assert len(found) == 3


def test_a_storage_nobody_knows(env):  # noqa: F811
    assert texts(preview(env, vm(disk={"size_gb": 10, "storage": "typo"})), "disk", unknown=True)


def test_a_failing_question_does_not_break_the_plan(env, monkeypatch):  # noqa: F811
    from proxer.engine.vms import plan

    c = env.main.engine.client()
    p = plan(c, env.main.store.load_settings(), [env.main.VM(**vm(networks=static("10.0.0.60/24")))], None)

    def down(*a, **kw):
        raise ProxmoxError("not reachable")
    monkeypatch.setattr(env.main.engine, "client", down)
    monkeypatch.setattr(env.main.ipam, "client", down)
    found = env.main.capacity.check(p)
    assert {w["kind"] for w in found} == {"memory", "cores", "disk", "address"} and all(w["unknown"] for w in found)


# --- where they show ------------------------------------------------------------------------------------------
def test_the_rollout_shows_them_and_runs_anyway(env):  # noqa: F811
    save(env, **vm("a01", disk={"size_gb": 35}))
    save(env, **vm("b01", disk={"size_gb": 35}, cores=9))
    out = env.get("/api/rollout").json()["proxmox"]
    assert [(w["vm"], w["kind"]) for w in out["warnings"]] == [("a01", "disk"), ("b01", "cores"), ("b01", "disk")]
    assert out["warnings"][0]["text"] == ("the machines of this plan together need 70 GB more on local-lvm on pve, "
                                          "35 GB of it this one; 60 GB are free")
    # what a list of many machines says once, instead of once per machine
    assert [w["together"] for w in out["warnings"]] == [
        "the machines of this plan together need 70 GB more on local-lvm on pve; 60 GB are free", None,
        "the machines of this plan together need 70 GB more on local-lvm on pve; 60 GB are free"]
    assert out["summary"] == {"create": 2}
    # alone each of them has room
    assert env.get("/api/rollout?vm=a01").json()["proxmox"]["warnings"] == []
    assert run(env, "apply")["status"] == "succeeded"
    assert env.get("/api/rollout").json()["proxmox"]["warnings"] == []  # done: nothing left to warn about


def test_a_vm_that_is_not_managed_is_left_out(env):  # noqa: F811
    env.pve.add_vm(400, "old", status="running", cores=64)
    save(env, **vm("old", vmid=400, imported=True, cores=64, memory_mb=64 * GB))
    assert env.get("/api/rollout").json()["proxmox"]["warnings"] == []


@pytest.mark.parametrize("known", [True, False])
def test_a_limited_account_reads_no_foreign_names(env, known):  # noqa: F811
    save(env, **vm("db01", networks=static("10.0.0.40/24")))
    save(env, **vm(networks=static("10.0.0.41/24")))
    p = env.main.engine.plan()
    p.vms[1].vm.networks[0].address = "10.0.0.40/24"
    (w,) = env.main.capacity.check(p, lambda n: n == "web01", lambda n: known or n == "web01")
    assert w["text"] == f"10.0.0.40 belongs to {'db01' if known else 'another machine'}"


def test_a_limited_account_reads_no_sum_of_all_machines(env):  # noqa: F811
    save(env, **vm("db01", memory_mb=30 * GB))
    save(env, **vm(memory_mb=4 * GB))
    (w,) = env.main.capacity.check(env.main.engine.plan(), lambda n: n == "web01", lambda n: n == "web01")
    assert w["text"] == ("the machines that run on pve would have more memory together than there is; the node has "
                         "32 GB")
    assert w["together"] == w["text"]


# --- found in the review -----------------------------------------------------------------------------------
def test_one_missing_figure_does_not_hide_the_other(env, monkeypatch):  # noqa: F811
    row = env.pve.route

    def route(method, path, data, params):
        out = row(method, path, data, params)
        if path == "/cluster/resources":
            out = [{k: v for k, v in r.items() if r.get("type") != "node" or k != "maxcpu"} for r in out]
        return out
    monkeypatch.setattr(env.pve, "route", route)
    found = preview(env, vm(memory_mb=64 * GB))
    assert texts(found, "memory") and texts(found, "cores", unknown=True)


def test_a_clone_is_as_large_as_its_template(env, monkeypatch):  # noqa: F811
    row = env.pve._row
    monkeypatch.setattr(env.pve, "_row", lambda v: {**row(v), "maxdisk": 70 << 30})
    assert "70 GB more" in texts(preview(env, vm(disk={"size_gb": 10})), "disk")[0]


@pytest.mark.parametrize("shared", [0, 1])
def test_a_move_to_another_node_frees_only_shared_storage(env, shared):  # noqa: F811
    from proxer.capacity import _Machine
    from proxer.engine.vms import Change, VMPlan

    spec = env.main.VM(**vm(disk={"size_gb": 50}, node="pve2"))
    config = {"scsi0": "ceph:vm-100-disk-0,size=40G", "boot": "order=scsi0"}
    vp = VMPlan(spec, 100, "pve", True, [Change("web01", "replace")], config=config)
    spec.disk.storage = "ceph"
    grows = _Machine(vp, env.main.store.load_settings()).growth(env.main.store.load_settings(), 0,
                                                                {"ceph"} if shared else set())
    assert grows == {"ceph": 10 if shared else 50}


def test_a_machine_found_by_its_name_is_not_a_stranger(env):  # noqa: F811
    env.pve.add_vm(300, "web01", tags="proxer", status="running")
    env.pve.agent_ips[300] = ["10.0.0.30"]
    assert texts(preview(env, vm(networks=static("10.0.0.30/24"))), "address") == []


def test_only_private_addresses_are_asked(env, quiet_network):  # noqa: F811
    quiet_network.update(IPv4Address(ip) for ip in ("8.8.8.8", "127.0.0.1"))
    for ip in ("8.8.8.8", "127.0.0.1"):
        assert texts(preview(env, vm(networks=static(f"{ip}/24"))), "address") == []


def test_unreadable_live_addresses_are_unknown(env, monkeypatch):  # noqa: F811
    from proxer.proxmox import StatusReport

    monkeypatch.setattr(env.main.status, "report", lambda *a, **kw: StatusReport(configured=True, ok=False, checked=0))
    assert texts(preview(env, vm(networks=static("10.0.0.60/24"))), "address", unknown=True)


def test_a_broken_check_leaves_the_plan(env):  # noqa: F811
    save(env, **vm("huge", memory_mb=10 ** 320))
    out = env.post("/api/plan/preview", json=vm()).json()
    assert out["changes"][0]["kind"] == "create"
    assert out["warnings"][0]["unknown"] and "the check failed" in out["warnings"][0]["text"]


def test_a_change_of_another_machine_that_is_not_rolled_out_frees_nothing(env):  # noqa: F811
    save(env, **vm("db01", memory_mb=24 * GB))
    assert run(env, "apply")["status"] == "succeeded"
    save(env, **vm("db01", memory_mb=24 * GB, started=False))
    save(env, **vm(memory_mb=16 * GB))
    found = env.get("/api/rollout?vm=web01").json()["proxmox"]["warnings"]
    assert "40 GB of memory together" in texts(found, "memory")[0]
    assert env.get("/api/rollout").json()["proxmox"]["warnings"] == []  # here db01 stops with it
