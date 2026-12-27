"""VM reconciler against the fake Proxmox VE 9 API."""
import time
from urllib.parse import unquote

import pytest
from fakepve import FakePVE

from proxer.engine import NullReporter
from proxer.engine.vms import ApplyOptions, VMApplier, adopt, plan
from proxer.models import VM, Network, Settings, Template
from proxer.proxmox import ProxmoxClient

KEY = "ssh-ed25519 AAAAPROXERKEY proxer@ct"
IMG = "ubuntu-24.04"  # a VM built in code names its image: there is no default image without a workspace


@pytest.fixture
def pve():
    f = FakePVE()
    f.add_image_template()
    return f


@pytest.fixture
def client(pve):
    c = ProxmoxClient("https://pve:8006", "a@pve!b=c", transport=pve.transport())
    yield c
    c.close()


def apply(client, s, vms, opts=None, known=None):
    r = NullReporter()
    ids: dict[str, int] = {}
    addrs: dict[str, list[str]] = {}
    p = plan(client, s, vms, KEY, known)
    ok = VMApplier(client, s, KEY, r, lambda n, i: ids.__setitem__(n, i),
                   lambda n, i, ips: addrs.__setitem__(n, ips),
                   opts or ApplyOptions(ip_timeout=1)).run(p)
    return ok, r, ids, addrs, p


def kinds(p):
    return sorted((c.kind, c.field) for c in p.changes)


def test_create_from_built_image_then_no_changes(pve, client):
    s = Settings()
    vm = VM(name="web01", image=IMG, cores=4, memory_mb=4096, tags=["web"], ssh_keys=["ssh-ed25519 AAAAMY me"],
            network=Network(vlan=20))
    p = plan(client, s, [vm], KEY)
    assert kinds(p) == [("create", None)]
    assert p.vms[0].source == (9000, "pve")

    pve.vms[9000]["config"]["description"] = "Proxer template ubuntu-24.04, built …"  # cloned along
    ok, r, ids, addrs, _ = apply(client, s, [vm])
    assert ok, r.lines
    vmid = ids["web01"]
    assert vmid == 100 and addrs["web01"] == ["10.0.0.100"]
    cfg = pve.vms[vmid]["config"]
    assert cfg["cores"] == "4" and cfg["memory"] == "4096" and cfg["tags"] == "proxer;proxer-from-ubuntu-24.04;web"
    assert "bridge=vmbr0" in cfg["net0"] and "tag=20" in cfg["net0"]
    assert unquote(cfg["sshkeys"]).splitlines() == ["ssh-ed25519 AAAAMY me", KEY]
    assert "size=32G" in cfg["scsi0"] and pve.vms[vmid]["status"] == "running"
    assert cfg["agent"] == "enabled=1"
    clone = pve.data_for("POST", r"/qemu/9000/clone$")[0]
    assert clone["full"] == "1" and clone["storage"] == "local-lvm" and clone["target"] == "pve"
    assert "pool" not in clone

    vm = vm.model_copy(update={"vmid": vmid})
    p = plan(client, s, [vm], KEY)
    assert p.changes == [], [c.to_dict() for c in p.changes]


def test_create_from_static_template(pve, client):
    pve.add_vm(9100, "my-template", template=True)
    s = Settings(templates={"custom": Template(label="Custom", vmid=9100)})
    p = plan(client, s, [VM(name="a", image="custom")], KEY)
    assert p.vms[0].source == (9100, "pve")
    p = plan(client, Settings(templates={"x": Template(label="X", vmid=9555)}), [VM(name="a", image="x")], KEY)
    assert p.errors and "does not exist" in p.errors[0].note
    p = plan(client, s, [VM(name="a", image="nope")], KEY)
    assert "no template for image 'nope'" in p.errors[0].note


def test_newest_image_template_wins(pve, client):
    pve.add_image_template(9001, name="ubuntu-24.04-20261212-0400")
    p = plan(client, Settings(), [VM(name="a", image=IMG)], KEY)
    assert p.vms[0].source == (9001, "pve")


def test_field_diffs_and_update(pve, client):
    s = Settings()
    vm = VM(name="web01", image=IMG)
    ok, _, ids, _, _ = apply(client, s, [vm])
    vm = vm.model_copy(update={"vmid": ids["web01"]})
    mac = pve.vms[100]["config"]["net0"].split(",")[0]
    changed = VM(**{**vm.model_dump(), "cores": 3, "memory_mb": 1024, "disk": {"size_gb": 40},
                    "network": {"bridge": "vmbr1", "vlan": 5, "mode": "static", "address": "192.168.1.5/24",
                                "gateway": "192.168.1.1"},
                    "tags": ["db"], "description": "hi", "on_boot": False, "ssh_keys": ["ssh-rsa NEW x"],
                    "user": "admin"})
    p = plan(client, s, [changed], KEY)
    assert kinds(p) == sorted([("update", "cores"), ("update", "memory"), ("resize", "disk_gb"),
                               ("update", "net0"), ("update", "ipconfig0"),
                               ("update", "ciuser"), ("update", "sshkeys"), ("update", "tags"),
                               ("update", "description"), ("update", "onboot")])
    assert any("after a reboot" in c.note for c in p.changes if c.field == "cores")
    ok, r, *_ = apply(client, s, [changed])
    assert ok, r.lines
    cfg = pve.vms[100]["config"]
    assert cfg["net0"].startswith(mac + ",bridge=vmbr1") and "tag=5" in cfg["net0"]
    assert cfg["ipconfig0"] == "ip=192.168.1.5/24,gw=192.168.1.1" and cfg["onboot"] == "0"
    assert "size=40G" in cfg["scsi0"] and cfg["description"] == "hi" and cfg["ciuser"] == "admin"
    assert plan(client, s, [changed], KEY).changes == []
    assert any(p.endswith("/cloudinit") for p in pve.paths("PUT"))

    smaller = changed.model_copy(update={"disk": changed.disk.model_copy(update={"size_gb": 10}),
                                         "networks": [Network()], "started": False})
    p = plan(client, s, [smaller], KEY)
    errs = [c for c in p.changes if c.kind == "error"]
    assert errs and "only grow" in errs[0].note
    assert ("update", "ipconfig0") in kinds(p) and ("stop", "started") in kinds(p)
    ok, r, *_ = apply(client, s, [smaller])
    assert not ok  # the VM with an error is skipped as a whole
    assert pve.vms[100]["status"] == "running"


def test_stop_and_start(pve, client):
    s = Settings()
    _, _, ids, _, _ = apply(client, s, [VM(name="a", image=IMG)])
    vm = VM(name="a", image=IMG, vmid=ids["a"], started=False)
    ok, r, *_ = apply(client, s, [vm])
    assert ok and pve.vms[ids["a"]]["status"] == "stopped"
    assert any(p.endswith("/status/shutdown") for p in pve.paths("POST"))


def test_unmanaged_vm_with_same_id_is_an_error(pve, client):
    pve.add_vm(150, "someone-else", status="running")
    p = plan(client, Settings(), [VM(name="a", image=IMG, vmid=150)], KEY)
    assert p.errors and "not managed by Proxer" in p.errors[0].note
    ok, r, *_ = apply(client, Settings(), [VM(name="a", image=IMG, vmid=150)])
    assert not ok and pve.vms[150]["config"]["name"] == "someone-else"


def test_found_by_name_when_vmid_unknown(pve, client):
    pve.add_vm(120, "a", tags="proxer", status="running")
    p = plan(client, Settings(), [VM(name="a", image=IMG)], KEY)
    assert p.vms[0].exists and p.vms[0].vmid == 120


def test_node_change_needs_allow_replace(pve, client):
    pve.add_vm(120, "a", tags="proxer", status="running", node="pve")
    vm = VM(name="a", image=IMG, vmid=120, node="pve2")
    p = plan(client, Settings(), [vm], KEY)
    assert kinds(p) == [("replace", "node")] and "adopt the node" in p.vms[0].changes[0].note
    ok, r, *_ = apply(client, Settings(), [vm])
    assert ok and 120 in pve.vms and any("allow replace" in line for line in r.lines)


def test_clone_into_pool(pve, client):
    ok, *_ = apply(client, Settings(proxmox_pool="proxer"), [VM(name="pooled", image=IMG)])
    assert ok and pve.data_for("POST", r"/qemu/9000/clone$")[-1]["pool"] == "proxer"


def test_orphans_destroyed_only_when_allowed(pve, client):
    pve.add_vm(130, "old", tags="proxer", status="running")
    pve.add_vm(131, "theirs", status="running")
    p = plan(client, Settings(), [], KEY)
    assert [(c.kind, c.vmid) for c in p.changes] == [("destroy", 130)]
    ok, r, *_ = apply(client, Settings(), [])
    assert ok and 130 in pve.vms
    # An empty spec never destroys in bulk: the VM IDs have to be named.
    ok, r, *_ = apply(client, Settings(), [], ApplyOptions(allow_destroy=True))
    assert not ok and 130 in pve.vms and any("destroy_vmids = [130]" in line for line in r.lines)
    ok, r, *_ = apply(client, Settings(), [], ApplyOptions(allow_destroy=True, destroy_vmids={130}))
    assert ok and 130 not in pve.vms and 131 in pve.vms and 9000 in pve.vms
    assert pve.data_for("DELETE", r"/qemu/130$")[0]["purge"] == "1"


def test_a_destroy_holds_for_the_disks_that_were_confirmed(pve, client):
    pve.add_vm(130, "old", tags="proxer", status="running")
    seen = set(plan(client, Settings(), [], KEY).changes[0].loses)
    assert seen
    # a disk that was attached after the plan was looked at: the machine is kept, and the run says why
    pve.vms[130]["config"]["scsi10"] = "local-lvm:vm-130-disk-9,size=50G"
    opts = ApplyOptions(allow_destroy=True, destroy_vmids={130}, destroy_disks={130: seen})
    ok, r, *_ = apply(client, Settings(), [], opts)
    assert not ok and 130 in pve.vms and any("scsi10" in line and "not confirmed" in line for line in r.lines)
    now = set(plan(client, Settings(), [], KEY).changes[0].loses)
    opts = ApplyOptions(allow_destroy=True, destroy_vmids={130}, destroy_disks={130: now})
    ok, *_ = apply(client, Settings(), [], opts)
    assert ok and 130 not in pve.vms


def test_plan_says_what_a_destroy_takes_and_the_last_backup(pve, client):
    pve.add_vm(130, "old", tags="proxer", status="running")
    c = plan(client, Settings(), [], KEY).orphans[0]
    assert c.loses and c.loses[0].startswith("scsi0: ") and c.backup["state"] == "unknown"  # no backup storage
    pve.add_backup(130, time.time() - 3600, "pbs")
    c = plan(client, Settings(), [], KEY).orphans[0]
    assert c.backup["state"] == "current" and c.backup["storage"] == "pbs"
    assert plan(client, Settings(replace_backup="off"), [], KEY).orphans[0].backup is None


def test_many_orphans_need_an_explicit_list(pve, client):
    for i in range(4):
        pve.add_vm(140 + i, f"old{i}", tags="proxer")
    keep = VM(name="keep", image=IMG, vmid=150)
    pve.add_vm(150, "keep", tags="proxer")
    ok, r, *_ = apply(client, Settings(), [keep], ApplyOptions(allow_destroy=True))
    assert not ok and all(140 + i in pve.vms for i in range(4))
    ok, r, *_ = apply(client, Settings(), [keep], ApplyOptions(allow_destroy=True, destroy_vmids={141}))
    assert 141 not in pve.vms and 140 in pve.vms and 142 in pve.vms


def test_targeted_apply_destroys_only_its_orphan(pve, client):
    pve.add_vm(130, "old", tags="proxer", status="running")
    pve.add_vm(132, "older", tags="proxer", status="running")
    ok, r, *_ = apply(client, Settings(), [], ApplyOptions(allow_destroy=True, only={"other"}))
    assert ok and 130 in pve.vms and 132 in pve.vms
    ok, r, *_ = apply(client, Settings(), [], ApplyOptions(allow_destroy=True, only={"old"}))
    assert ok and 130 not in pve.vms and 132 in pve.vms


def test_failed_task_is_reported(pve, client):
    pve.fail_tasks.add("qmclone")
    ok, r, *_ = apply(client, Settings(), [VM(name="a", image=IMG)])
    assert not ok and any("failed" in line and "ERROR" in line for line in r.lines)


@pytest.mark.parametrize("field,current,check", [
    ("cores", 6, lambda v: v.cores == 6),
    ("memory", 1024, lambda v: v.memory_mb == 1024),
    ("disk_gb", 64, lambda v: v.disk.size_gb == 64),
    ("bridge", "vmbr9", lambda v: v.network.bridge == "vmbr9"),
    ("vlan", 7, lambda v: v.network.vlan == 7),
    ("net0", "bridge=vmbr9,tag=7,macaddr=BC:24:11:00:00:01",
     lambda v: v.network.bridge == "vmbr9" and v.network.vlan == 7),
    ("net1", "bridge=vmbr1,macaddr=BC:24:11:00:00:02",
     lambda v: len(v.networks) == 2 and v.networks[1].bridge == "vmbr1"),
    ("ipconfig1", "ip=10.9.0.1/24", lambda v: v.networks[1].address == "10.9.0.1/24"),
    ("tags", ["proxer", "x"], lambda v: v.tags == ["x"]),
    ("description", "d", lambda v: v.description == "d"),
    ("onboot", False, lambda v: v.on_boot is False),
    ("started", False, lambda v: v.started is False),
    ("ciuser", "root", lambda v: v.user == "root"),
    ("ipconfig0", "ip=10.1.1.1/24,gw=10.1.1.254",
     lambda v: v.network.mode == "static" and v.network.address == "10.1.1.1/24" and v.network.gateway == "10.1.1.254"),
    ("ipconfig0", "ip=dhcp", lambda v: v.network.mode == "dhcp" and v.network.address is None),
])
def test_adopt(field, current, check):
    vm = VM(name="a", image=IMG, network=Network(mode="static", address="10.0.0.1/24"))
    assert check(adopt(vm, {"field": field, "current": current}))


def test_adopt_refuses_sshkeys():
    from proxer.engine import EngineError
    with pytest.raises(EngineError):
        adopt(VM(name="a", image=IMG), {"field": "sshkeys", "current": []})


def test_clearing_description_deletes_it(pve, client):
    s = Settings()
    _, _, ids, _, _ = apply(client, s, [VM(name="a", image=IMG, description="x")])
    assert pve.vms[ids["a"]]["config"]["description"] == "x"
    ok, *_ = apply(client, s, [VM(name="a", image=IMG, vmid=ids["a"])])
    assert ok and "description" not in pve.vms[ids["a"]]["config"]
    assert pve.data_for("POST", r"/config$")[-1]["delete"] == "description"


def test_broken_spec_file_blocks_every_orphan_destroy(pve, client):
    """A typo in vms/db.yaml makes its VM look like an orphan; it must never be destroyed for that."""
    pve.add_vm(130, "db", tags="proxer", status="running")
    keep = VM(name="keep", image=IMG, vmid=150)
    pve.add_vm(150, "keep", tags="proxer")
    broken = {"vms/db.yaml": "mapping values are not allowed here"}
    p = plan(client, Settings(), [keep], KEY, broken=broken)
    assert ("error", None) in kinds(p) and any(c.vm == "vms/db.yaml" for c in p.errors)
    r = NullReporter()
    ok = VMApplier(client, Settings(), KEY, r, lambda *_: None, lambda *_: None,
                   ApplyOptions(allow_destroy=True, destroy_vmids={130})).run(p)
    assert not ok and 130 in pve.vms
    assert any("do not load" in line for line in r.lines)


def test_replace_keeps_the_old_vm_when_the_new_one_cannot_be_built(pve, client):
    pve.add_vm(120, "a", tags="proxer", status="running", node="pve")
    # target node does not exist on the cluster
    ok, r, *_ = apply(client, Settings(), [VM(name="a", image=IMG, vmid=120, node="pve2")],
                      ApplyOptions(allow_replace=True, replace={120: None}, ip_timeout=1))
    assert not ok and 120 in pve.vms and any("old VM is kept" in line for line in r.lines)
    assert not pve.data_for("DELETE", r"/qemu/120$")
    # no template for the image
    pve.add_vm(121, "b", tags="proxer", status="running", node="pve")
    pve.nodes_extra = ["pve3"]
    del pve.vms[9000]
    ok, r, *_ = apply(client, Settings(), [VM(name="b", image=IMG, vmid=121, node="pve3")],
                      ApplyOptions(allow_replace=True, replace={121: None}, ip_timeout=1))
    assert not ok and 121 in pve.vms and any("old VM is kept" in line for line in r.lines)


def test_destroy_refuses_templates(pve, client):
    pve.add_vm(160, "tpl", template=True, tags="proxer")
    r = NullReporter()
    applier = VMApplier(client, Settings(), KEY, r, lambda *_: None, lambda *_: None, ApplyOptions())
    with pytest.raises(Exception, match="template"):
        applier.destroy(160, "pve", "tpl")
    assert 160 in pve.vms


def test_legacy_network_loads_as_first_card():
    vm = VM(**{"name": "a", "network": {"bridge": "vmbr1", "vlan": 3, "mode": "static", "address": "10.0.0.5/24"}})
    assert len(vm.networks) == 1 and vm.network.bridge == "vmbr1" and vm.networks[0].vlan == 3
    dumped = vm.model_dump(mode="json")
    assert "network" not in dumped and dumped["networks"][0]["address"] == "10.0.0.5/24"
    assert VM(name="b", image=IMG).networks == [Network()]
    with pytest.raises(ValueError):
        VM(name="c", image=IMG, networks=[])
    with pytest.raises(ValueError):
        VM(name="c", image=IMG, networks=[{}] * 9)
    assert VM(name="d", image=IMG, networks=[{"mac": "bc:24:11:00:00:0a"}]).network.mac == "BC:24:11:00:00:0A"


def test_two_cards_create_add_remove(pve, client):
    s = Settings()
    router = VM(name="router", image=IMG, networks=[
        Network(),  # WAN: DHCP on vmbr0, default route
        Network(bridge="vmbr1", mode="static", address="10.10.0.1/24"),  # LAN: no gateway
    ])
    ok, r, ids, _, _ = apply(client, s, [router])
    assert ok, r.lines
    vmid = ids["router"]
    cfg = pve.vms[vmid]["config"]
    assert "bridge=vmbr0" in cfg["net0"] and cfg["ipconfig0"] == "ip=dhcp"
    assert cfg["net1"].startswith("virtio=BC:24:11:BB:") and "bridge=vmbr1" in cfg["net1"]
    assert cfg["ipconfig1"] == "ip=10.10.0.1/24"  # no gw: only the first card gets the default route
    router = router.model_copy(update={"vmid": vmid})
    assert plan(client, s, [router], KEY).changes == []

    # A third card is an update (hot-plugged by Proxmox), not a replace.
    three = VM(**{**router.model_dump(), "networks": [*router.model_dump()["networks"],
                                                       {"bridge": "vmbr1", "vlan": 30, "firewall": True}]})
    p = plan(client, s, [three], KEY)
    assert kinds(p) == [("update", "ipconfig2"), ("update", "net2")]
    assert next(c for c in p.changes if c.field == "net2").note == "adds a network card"
    assert next(c for c in p.changes if c.field == "net2").to_dict()["spec_field"] == "networks[2]"
    mac1 = cfg["net1"].split(",")[0]
    ok, r, *_ = apply(client, s, [three])
    assert ok, r.lines
    assert "tag=30" in cfg["net2"] and "firewall=1" in cfg["net2"] and cfg["ipconfig2"] == "ip=dhcp"
    assert cfg["net1"].split(",")[0] == mac1  # other cards keep their MAC
    assert plan(client, s, [three], KEY).changes == []

    # Back to two cards: net2 and ipconfig2 are deleted, nothing is destroyed.
    p = plan(client, s, [router], KEY)
    assert [(c.kind, c.field, c.desired) for c in p.changes] == [("update", "net2", None)]
    assert not any(c.destructive for c in p.changes)
    ok, r, *_ = apply(client, s, [router])
    assert ok and vmid in pve.vms and "net2" not in cfg and "ipconfig2" not in cfg
    assert pve.data_for("POST", rf"/qemu/{vmid}/config$")[-1]["delete"] == "net2,ipconfig2"
    assert plan(client, s, [router], KEY).changes == []

    # Drift on the second card and adopt it back into the spec.
    cfg["net1"] = cfg["net1"].replace("bridge=vmbr1", "bridge=vmbr0")
    cfg["ipconfig1"] = "ip=10.10.0.2/24"
    p = plan(client, s, [router], KEY)
    assert kinds(p) == [("update", "ipconfig1"), ("update", "net1")]
    vm = router
    for ch in p.changes:
        vm = adopt(vm, ch.to_dict())
    assert vm.networks[1].bridge == "vmbr0" and vm.networks[1].address == "10.10.0.2/24"
    assert plan(client, s, [vm], KEY).changes == []


def test_fixed_mac_and_firewall_flag(pve, client):
    s = Settings()
    vm = VM(name="a", image=IMG, networks=[Network(mac="BC:24:11:12:34:56", firewall=False)])
    ok, r, ids, _, _ = apply(client, s, [vm])
    assert ok, r.lines
    cfg = pve.vms[ids["a"]]["config"]
    assert cfg["net0"].startswith("virtio=BC:24:11:12:34:56,bridge=vmbr0") and "firewall=0" in cfg["net0"]
    vm = vm.model_copy(update={"vmid": ids["a"]})
    assert plan(client, s, [vm], KEY).changes == []
    cfg["net0"] += ",firewall=1"
    cfg["net0"] = cfg["net0"].replace(",firewall=0", "")
    assert kinds(plan(client, s, [vm], KEY)) == [("update", "net0")]
    # Without a firewall setting in the spec, Proxmox's flag is left alone.
    loose = VM(name="a", image=IMG, vmid=ids["a"], networks=[Network(mac="BC:24:11:12:34:56")])
    assert plan(client, s, [loose], KEY).changes == []


def test_template_cards_beyond_the_spec_are_removed(pve, client):
    pve.vms[9000]["config"]["net1"] = "virtio=BC:24:11:00:00:99,bridge=vmbr1"
    ok, r, ids, _, _ = apply(client, Settings(), [VM(name="a", image=IMG)])
    assert ok and "net1" not in pve.vms[ids["a"]]["config"]


def test_guest_address_prefers_the_primary_card(pve, client):
    pve.add_vm(170, "r", tags="proxer", status="running")
    v4 = lambda ip: {"ip-address": ip, "ip-address-type": "ipv4"}  # noqa: E731
    pve.agent_ifaces[170] = [
        {"name": "lo", "ip-addresses": [v4("127.0.0.1")]},
        {"name": "ens19", "hardware-address": "bc:24:11:00:00:02", "ip-addresses": [v4("10.10.0.1")]},
        {"name": "ens18", "hardware-address": "bc:24:11:00:00:01", "ip-addresses": [v4("192.168.1.50")]},
    ]
    assert client.guest_ipv4("pve", 170) == ["10.10.0.1", "192.168.1.50"]
    assert client.guest_ipv4("pve", 170, "BC:24:11:00:00:01") == ["192.168.1.50", "10.10.0.1"]


class Cancelling(NullReporter):
    """A reporter (like a Job) whose run is cancelled once a log line contains ``needle``."""

    def __init__(self, needle="", always=False):
        super().__init__()
        self.needle, self.always, self.stopped = needle, always, False

    def cancelled(self):
        return self.always or any(self.needle in line for line in self.lines)

    def mark_stopped(self):
        self.stopped = True


def test_cancel_keeps_the_remaining_orphans(pve, client):
    pve.add_vm(130, "old1", tags="proxer", status="running")
    pve.add_vm(131, "old2", tags="proxer", status="running")
    pve.add_vm(150, "keep", tags="proxer")
    s, keep = Settings(), VM(name="keep", image=IMG, vmid=150)
    r = Cancelling("VM 130 destroyed")
    applier = VMApplier(client, s, KEY, r, lambda *a: None, lambda *a: None,
                        ApplyOptions(allow_destroy=True, destroy_vmids={130, 131}))
    ok = applier.run(plan(client, s, [keep], KEY))
    # The destroy that had started is finished and recorded; the next one never starts.
    assert not ok and r.stopped and applier.destroyed == [("old1", 130)]
    assert 130 not in pve.vms and pve.vms[131]["status"] == "running"
    assert not pve.data_for("DELETE", r"/qemu/131$") and not pve.data_for("POST", r"/qemu/131/")
    assert [e["status"] for e in r.events if e.get("vmid") == 131] == ["skipped"]


def test_cancel_before_the_first_orphan_destroys_nothing(pve, client):
    pve.add_vm(130, "old1", tags="proxer", status="running")
    pve.add_vm(131, "old2", tags="proxer", status="running")
    r = Cancelling(always=True)
    ok = VMApplier(client, Settings(), KEY, r, lambda *a: None, lambda *a: None,
                   ApplyOptions(allow_destroy=True, destroy_vmids={130, 131})).run(plan(client, Settings(), [], KEY))
    assert not ok and r.stopped and {130, 131} <= set(pve.vms)
    assert not pve.paths("DELETE") and not pve.paths("POST")


def test_cancel_after_the_last_orphan_is_not_a_stop(pve, client):
    pve.add_vm(130, "old1", tags="proxer")
    r = Cancelling("VM 130 destroyed")
    ok = VMApplier(client, Settings(), KEY, r, lambda *a: None, lambda *a: None,
                   ApplyOptions(allow_destroy=True, destroy_vmids={130})).run(plan(client, Settings(), [], KEY))
    assert ok and not r.stopped and 130 not in pve.vms


WRITES = ("POST", "PUT", "DELETE")


def conflict_apply(client, s, vms, files, opts=None, known=None):
    r = NullReporter()
    p = plan(client, s, vms, KEY, known, files=files)
    applier = VMApplier(client, s, KEY, r, lambda *a: None, lambda *a: None, opts or ApplyOptions(ip_timeout=1))
    return applier.run(p), r, p


def test_two_files_with_the_same_vm_id_block_each_other(pve, client):
    pve.add_vm(120, "web", tags="proxer", status="running")
    specs = [VM(name="web", image=IMG, vmid=120, cores=4), VM(name="other", image=IMG, vmid=120, memory_mb=8192)]
    files = ["vms/web.yaml", "vms/copy.yaml"]
    p = plan(client, Settings(), specs, KEY, files=files)
    assert [(c.kind, c.vm, c.vmid) for c in p.changes] == [("error", "web", 120), ("error", "other", 120)]
    assert all("vms/copy.yaml, vms/web.yaml" in c.note and "VM 120" in c.note for c in p.changes)
    assert not p.orphans  # claimed twice is still in the spec
    ok, r, _ = conflict_apply(client, Settings(), specs, files, ApplyOptions(allow_destroy=True, allow_replace=True))
    assert not ok and not any(pve.paths(m) for m in WRITES)
    assert sum("vms/copy.yaml, vms/web.yaml" in line for line in r.lines) == 2


def test_conflict_through_remembered_id_and_through_the_name(pve, client):
    pve.add_vm(120, "web", tags="proxer")
    pve.add_vm(121, "db", tags="proxer")
    # "web" has no ID in its file and is found by name; "app" is remembered as VM 121 from an earlier apply
    specs = [VM(name="web", image=IMG), VM(name="web-new", image=IMG, vmid=120), VM(name="app", image=IMG),
             VM(name="db", image=IMG, vmid=121)]
    files = [f"vms/{n}.yaml" for n in ("web", "web-new", "app", "db")]
    ok, r, p = conflict_apply(client, Settings(), specs, files, known={"app": 121})
    assert not ok and len(p.conflicts) == 4 and not any(pve.paths(m) for m in WRITES)
    notes = {c.vm: c.note for c in p.conflicts}
    assert "vms/web-new.yaml, vms/web.yaml" in notes["web"] and "VM 120" in notes["web-new"]
    assert "vms/app.yaml, vms/db.yaml" in notes["app"] and "VM 121" in notes["db"]


def test_two_files_with_the_same_name_are_not_built_twice(pve, client):
    specs = [VM(name="web", image=IMG), VM(name="web", image=IMG, cores=4)]
    ok, r, p = conflict_apply(client, Settings(), specs, ["vms/web.yaml", "vms/web2.yaml"])
    assert not ok and [c.kind for c in p.changes] == ["error", "error"]
    assert all("'web'" in c.note and "vms/web.yaml, vms/web2.yaml" in c.note for c in p.changes)
    assert not any(pve.paths(m) for m in WRITES)


def test_a_conflict_blocks_destroy_and_replace_but_not_other_machines(pve, client):
    s = Settings()
    assert apply(client, s, [VM(name="keep", image=IMG), VM(name="moved", image=IMG)])[0]
    pve.add_image_template(9001, "debian-13", "debian-13")
    pve.add_vm(130, "old", tags="proxer")
    pve.add_vm(120, "web", tags="proxer")
    pve.calls.clear()
    specs = [VM(name="keep", vmid=100, cores=4), VM(name="moved", vmid=101, image="debian-13"),
             VM(name="web", image=IMG, vmid=120), VM(name="twin", image=IMG, vmid=120)]
    files = [f"vms/{n}.yaml" for n in ("keep", "moved", "web", "twin")]
    ok, r, p = conflict_apply(client, s, specs, files,
                              ApplyOptions(allow_destroy=True, allow_replace=True, destroy_vmids={130},
                                           replace={101: None}, ip_timeout=1))
    assert not ok and not pve.paths("DELETE")
    assert {100, 101, 120, 130} <= set(pve.vms) and pve.vms[100]["config"]["cores"] == "4"
    assert r.lines.index(next(x for x in r.lines if "vms/twin.yaml" in x)) < \
        r.lines.index(next(x for x in r.lines if "keep" in x and "vms/" not in x))
    # without the second file the same plan runs
    ok, r, p = conflict_apply(client, s, specs[:3], files[:3],
                              ApplyOptions(allow_destroy=True, allow_replace=True, destroy_vmids={130},
                                           replace={101: None}, ip_timeout=1))
    assert ok and not p.conflicts and 130 not in pve.vms, r.lines
