"""Disk layout: data disks and their partitions in the VM spec, the default layout of new machines,
the data disks on Proxmox (fake API) and the module `disks` that sets them up on the guest."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from fakepve import FakePVE
from pydantic import ValidationError
from test_module_split import Guest, ctx
from test_vms import KEY, apply, kinds
from testhub import hub_modules

from proxer.engine import NullReporter
from proxer.engine.modules import disk_context, plan_lines, resolve_inputs, run_modules, vm_context
from proxer.engine.ssh import Result
from proxer.engine.vms import adopt, plan
from proxer.models import VM, DataDisk, DiskLayout, Partition, Settings
from proxer.proxmox import ProxmoxClient
from proxer.store import Store

IMG = "ubuntu-24.04"  # a VM built in code names its image: there is no default image without a workspace
DOCKER = {"size_gb": 50, "partitions": [{"mount": "/var/lib/docker"}]}
TWO = [{"size_gb": 100, "partitions": [{"mount": "/var/log", "size_gb": 20}, {"fs": "swap", "size_gb": 4},
                                       {"mount": "/data", "fs": "xfs", "options": "defaults,noatime"}]},
       {"size_gb": 20, "storage": "tank", "partitions": [{"mount": "/srv/backup", "size_gb": 20, "label": "backup"}]}]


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


# --- the models ---------------------------------------------------------------------------------------
def test_a_layout_loads_with_its_defaults():
    vm = VM(name="db01", image=IMG, disks=TWO)
    log, swap, data = vm.disks[0].partitions
    assert (log.fs, log.options, log.size_gb) == ("ext4", "defaults", 20)
    assert (swap.mount, swap.options) == (None, "sw")
    assert (data.fs, data.size_gb, data.options) == ("xfs", None, "defaults,noatime")
    assert vm.disks[1].storage == "tank" and vm.disks[1].partitions[0].label == "backup"
    assert Partition(mount="/var/lib/docker/").mount == "/var/lib/docker"  # written the one way
    assert DataDisk(size_gb=10).partitions == []  # a disk without partitions is attached and left raw


@pytest.mark.parametrize("part, msg", [
    ({"mount": "/"}, "boot disk"),
    ({"mount": "/etc"}, "belongs to the system"),
    ({"mount": "/usr/local"}, "belongs to the system"),
    ({"mount": "/boot/efi"}, "belongs to the system"),
    ({"mount": "var/log"}, "absolute path"),
    ({"mount": "/var/../etc"}, "absolute path"),
    ({"mount": "/data; rm -rf /"}, "absolute path"),
    ({}, "mount point is needed"),
    ({"fs": "swap", "mount": "/swap"}, "swap has no mount point"),
    ({"mount": "/data", "fs": "btrfs"}, "ext4"),
    ({"mount": "/data", "size_gb": 0}, "greater than or equal to 1"),
    ({"mount": "/data", "options": "defaults noatime"}, "mount options"),
    ({"mount": "/data", "options": "x;reboot"}, "mount options"),
    ({"mount": "/data", "label": "much-too-long-label"}, "12 letters"),
    ({"mount": "/data", "bootable": True}, "Extra inputs"),
])
def test_a_partition_that_cannot_work_is_refused(part, msg):
    with pytest.raises(ValidationError) as e:
        Partition(**part)
    assert msg in str(e.value)


@pytest.mark.parametrize("disk, msg", [
    ({"size_gb": 10, "partitions": [{"mount": "/a", "size_gb": 6}, {"mount": "/b", "size_gb": 6}]},
     "the partitions need 12 GB, the disk has 10 GB"),
    ({"size_gb": 10, "partitions": [{"mount": "/a", "size_gb": 10}, {"mount": "/b"}]}, "plus the rest"),
    ({"size_gb": 10, "partitions": [{"mount": "/a"}, {"mount": "/b", "size_gb": 2}]}, "only the last partition"),
    ({"size_gb": 0}, "greater than or equal to 1"),
    ({"size_gb": 10, "storage": "bad storage"}, "storage"),
    ({"size_gb": 90, "partitions": [{"mount": f"/p{i}", "size_gb": 1} for i in range(9)]}, "at most 8"),
])
def test_a_disk_that_cannot_work_is_refused(disk, msg):
    with pytest.raises(ValidationError) as e:
        DataDisk(**disk)
    assert msg in str(e.value)


def test_a_mount_point_can_be_used_once():
    a = {"size_gb": 10, "partitions": [{"mount": "/data"}]}
    for make in (lambda: VM(name="x", image=IMG, disks=[a, a]), lambda: DiskLayout(disks=[a, a]),
                 lambda: Settings(default_layout={"disks": [a, a]})):
        with pytest.raises(ValidationError) as e:
            make()
        assert "/data is mounted twice (disk 1 and disk 2)" in str(e.value)
    with pytest.raises(ValidationError) as e:
        VM(name="x", image=IMG, disks=[{"size_gb": 10, "partitions": [{"mount": "/d", "size_gb": 1}, {"mount": "/d"}]}])
    assert "/d is mounted twice on disk 1" in str(e.value)
    two_swaps = [{"size_gb": 10, "partitions": [{"fs": "swap", "size_gb": 1}, {"fs": "swap", "size_gb": 1}]}]
    assert len(VM(name="x", image=IMG, disks=two_swaps).disks[0].partitions) == 2
    with pytest.raises(ValidationError):
        VM(name="x", image=IMG, disks=[{"size_gb": 1}] * 9)  # scsi10 to scsi17


# --- the default layout ---------------------------------------------------------------------------------
def test_default_layout_fills_in_what_a_machine_does_not_name():
    layout = DiskLayout(root_gb=20, disks=[DOCKER])
    vm = VM(name="a", image=IMG).with_layout(layout)
    assert vm.disk.size_gb == 20 and vm.disks[0].partitions[0].mount == "/var/lib/docker"
    vm.disks[0].size_gb = 99
    assert layout.disks[0].size_gb == 50  # a copy: the machine's own from now on

    own = VM(name="b", image=IMG, disk={"size_gb": 64}, disks=[]).with_layout(layout)
    assert own.disk.size_gb == 64 and own.disks == []
    half = VM(name="c", image=IMG, disks=[{"size_gb": 5}]).with_layout(layout)
    assert half.disk.size_gb == 20 and [d.size_gb for d in half.disks] == [5]
    # an imported VM was not built by Proxer: it never gets disks from a default
    imp = VM(name="d", image=IMG, imported=True).with_layout(layout)
    assert imp.disk.size_gb == 32 and imp.disks == []


def test_store_applies_the_default_layout_to_a_file_without_one(tmp_path):
    st = Store(tmp_path / "ws")
    st.init()
    s = st.load_settings()
    assert s.default_layout == DiskLayout()
    assert "default_layout" in yaml.safe_load((tmp_path / "ws/proxer.yaml").read_text())
    s.default_layout = DiskLayout(root_gb=16, disks=[DOCKER])
    st.save_settings(s)
    (tmp_path / "ws/vms/hand.yaml").write_text("name: hand\nimage: debian-13\n")
    (tmp_path / "ws/vms/own.yaml").write_text("name: own\nimage: debian-13\ndisk: {size_gb: 40}\ndisks: []\n")
    hand, own = st.get_vm("hand"), st.get_vm("own")
    assert hand.disk.size_gb == 16 and hand.disks[0].size_gb == 50
    assert own.disk.size_gb == 40 and own.disks == []
    st.save_vm(hand)  # saved once, the layout is the machine's own
    data = yaml.safe_load((tmp_path / "ws/vms/hand.yaml").read_text())
    assert data["disk"] == {"size_gb": 16} and data["disks"][0]["partitions"][0]["mount"] == "/var/lib/docker"


def test_migration_writes_the_old_layout_into_existing_machines(tmp_path):
    root = tmp_path / "ws"
    st = Store(root)
    st.init()
    raw = yaml.safe_load((root / "proxer.yaml").read_text())
    del raw["default_layout"]  # a workspace from 0.11
    shutil.rmtree(root / "modules" / "disks")  # which had no module `disks` of its own: it was built in
    (root / "proxer.yaml").write_text(yaml.safe_dump(raw))
    (root / "baseline.yaml").write_text(yaml.safe_dump({"enabled": True, "modules": [{"id": "timezone"}]}))
    (root / "vms/old.yaml").write_text("name: old\nimage: debian-13\n")
    (root / "vms/big.yaml").write_text("name: big\nimage: debian-13\ndisk:\n  size_gb: 100\n")
    (root / "vms/broken.yaml").write_text("name: [broken\n")
    st.commit("a workspace from 0.11")

    assert st.migrate_default_layout() == ["big", "old"]
    assert "default disk layout" in st.history(1)[0]["subject"]
    assert yaml.safe_load((root / "vms/old.yaml").read_text())["disk"] == {"size_gb": 32}
    big = yaml.safe_load((root / "vms/big.yaml").read_text())
    assert big["disk"] == {"size_gb": 100} and big["disks"] == []
    assert (root / "vms/broken.yaml").read_text() == "name: [broken\n"
    assert yaml.safe_load((root / "proxer.yaml").read_text())["default_layout"] == {"root_gb": 32, "disks": []}
    # the module that sets data disks up joins the baseline that was written before it existed
    assert [m.id for m in st.load_baseline().modules] == ["disks", "timezone"]
    assert st.migrate_default_layout() == []  # once

    # whatever the default becomes later, the machines that existed keep what they had
    s = st.load_settings()
    s.default_layout = DiskLayout(root_gb=8, disks=[DOCKER])
    st.save_settings(s)
    assert st.get_vm("old").disk.size_gb == 32 and st.get_vm("old").disks == []
    assert st.migrate_default_layout() == []
    assert [m.id for m in st.load_baseline().modules] == ["disks", "timezone"]


# --- Proxmox ----------------------------------------------------------------------------------------------
def test_data_disks_are_created_with_the_vm(pve, client):
    s = Settings()
    vm = VM(name="db01", image=IMG, disks=TWO)
    p = plan(client, s, [vm], KEY)
    assert kinds(p) == [("create", None)]
    ok, r, ids, _, _ = apply(client, s, [vm])
    assert ok, r.lines
    cfg = pve.vms[ids["db01"]]["config"]
    assert cfg["scsi10"].startswith("local-lvm:vm-100-disk-10") and "size=100G" in cfg["scsi10"]
    assert "discard=on" in cfg["scsi10"]
    assert cfg["scsi11"].startswith("tank:") and "size=20G" in cfg["scsi11"]
    assert "size=32G" in cfg["scsi0"] and "scsi12" not in cfg
    assert plan(client, s, [vm.model_copy(update={"vmid": 100})], KEY).changes == []


def test_a_disk_is_added_and_grows_but_never_shrinks_or_goes(pve, client):
    s = Settings()
    vm = VM(name="web01", image=IMG, disks=[])
    ok, _, ids, _, _ = apply(client, s, [vm])
    vm = vm.model_copy(update={"vmid": ids["web01"]})
    assert "scsi10" not in pve.vms[100]["config"]

    one = VM(**{**vm.model_dump(), "disks": [DOCKER]})
    p = plan(client, s, [one], KEY)
    assert kinds(p) == [("update", "disk1_gb")]
    assert "adds a 50 GB disk (scsi10)" in p.changes[0].note
    ok, r, *_ = apply(client, s, [one])
    assert ok, r.lines
    assert "size=50G" in pve.vms[100]["config"]["scsi10"] and pve.vms[100]["status"] == "running"
    assert plan(client, s, [one], KEY).changes == []

    bigger = VM(**{**vm.model_dump(), "disk": {"size_gb": 40}, "disks": [{**DOCKER, "size_gb": 80}, {"size_gb": 5}]})
    p = plan(client, s, [bigger], KEY)
    assert kinds(p) == sorted([("resize", "disk_gb"), ("resize", "disk1_gb"), ("update", "disk2_gb")])
    ok, r, *_ = apply(client, s, [bigger])
    assert ok, r.lines
    cfg = pve.vms[100]["config"]
    assert "size=40G" in cfg["scsi0"] and "size=80G" in cfg["scsi10"] and "size=5G" in cfg["scsi11"]
    resized = {d["disk"]: d["size"] for d in pve.data_for("PUT", r"/qemu/100/resize$")}
    assert resized["scsi10"] == "80G" and resized["scsi0"] == "40G"
    assert plan(client, s, [bigger], KEY).changes == []

    smaller = VM(**{**vm.model_dump(), "disk": {"size_gb": 40}, "disks": [{**DOCKER, "size_gb": 60}, {"size_gb": 5}]})
    p = plan(client, s, [smaller], KEY)
    errs = [c for c in p.changes if c.kind == "error"]
    assert [c.field for c in errs] == ["disk1_gb"] and "only grow" in errs[0].note

    # taken out of the spec: the disk stays on Proxmox, with everything on it
    gone = VM(**{**vm.model_dump(), "disk": {"size_gb": 40}, "disks": [{**DOCKER, "size_gb": 80}]})
    assert plan(client, s, [gone], KEY).changes == []
    assert "scsi11" in pve.vms[100]["config"]


def test_adopt_takes_the_size_of_a_data_disk_over():
    vm = VM(name="a", image=IMG, disks=[DOCKER, {"size_gb": 5}])
    got = adopt(vm, {"field": "disk2_gb", "current": 9})
    assert [d.size_gb for d in got.disks] == [50, 9] and got.disks[0].partitions[0].mount == "/var/lib/docker"


# --- the guest -----------------------------------------------------------------------------------------------
def test_disk_context_names_devices_and_partitions():
    disks, fss = disk_context(VM(name="db01", image=IMG, disks=TWO).model_dump(mode="json")["disks"])
    assert [(d["slot"], d["device"], d["partitions"]) for d in disks] == [
        ("scsi10", "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi10", 3),
        ("scsi11", "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi11", 1)]
    assert [(f["disk"], f["number"], f["fs"], f["mount"], f["rest"]) for f in fss] == [
        (0, 1, "ext4", "/var/log", False), (0, 2, "swap", None, False), (0, 3, "xfs", "/data", True),
        (1, 1, "ext4", "/srv/backup", True)]  # sizes that fill the disk: the last one takes what is there
    assert fss[2]["options"] == "defaults,noatime" and fss[3]["label"] == "backup"
    assert disk_context(None) == ([], []) == disk_context([])
    c = vm_context(VM(name="db01", image=IMG, disks=TWO), "10.0.0.5")
    assert len(c["data_disks"]) == 2 and len(c["filesystems"]) == 4
    assert vm_context(VM(name="plain", image=IMG), "10.0.0.5")["filesystems"] == []


def test_disks_module_does_nothing_without_data_disks():
    mod, c = ctx("disks")
    assert mod.errors == [] and mod.order == 0 and not mod.inputs
    conn = Guest()
    res = run_modules(conn, vm_context(VM(name="web01", image=IMG), "10.0.0.5"), [("disks", {})], hub_modules(), {},
                      NullReporter())
    assert not res.failed and res.results == []
    assert "proxer-disks" not in "\n".join(conn.scripts)
    # a disk without partitions is attached on Proxmox and left alone on the guest
    conn = Guest()
    raw = VM(name="web01", image=IMG, disks=[{"size_gb": 10}])
    res = run_modules(conn, vm_context(raw, "10.0.0.5"), [("disks", {})], hub_modules(), {}, NullReporter())
    assert res.results == [] and "proxer-disks" not in "\n".join(conn.scripts)


def test_disks_module_sets_up_every_partition_in_order():
    vm = VM(name="db01", image=IMG, disks=TWO)
    mod = hub_modules()["disks"]
    lines = plan_lines(mod, resolve_inputs(mod, {}, {}), vm_context(vm, None, {}, ["disks"]))
    assert lines and not any("!" in x for x in lines), lines

    class Fresh(Guest):
        """A guest with new, empty disks: every "is it there already" question of the helper says no."""
        def run(self, script, timeout=900):
            r = super().run(script, timeout)
            return Result(1, "", "") if "proxer-disks is-" in script and "os-release" not in script else r

    conn = Fresh()
    res = run_modules(conn, vm_context(vm, "10.0.0.5"), [("disks", {})], hub_modules(), {}, NullReporter())
    assert not res.failed, [r.to_dict() for r in res.results if r.status == "failed"]
    joined = "\n".join(conn.scripts)
    dev = "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1"
    order = [joined.index(x) for x in (
        f"proxer-disks is-table {dev}0", f"proxer-disks is-part {dev}0 1", f"proxer-disks is-part {dev}0 3",
        f"proxer-disks is-part {dev}1 1", f"proxer-disks is-fs {dev}0 1 ext4", f"proxer-disks is-fs {dev}0 2 swap",
        f"proxer-disks is-fs {dev}0 3 xfs", f"proxer-disks is-mounted {dev}0 1 ext4 /var/log defaults",
        f"proxer-disks is-mounted {dev}0 2 swap none sw",
        f"proxer-disks is-mounted {dev}0 3 xfs /data defaults,noatime")]
    assert order == sorted(order)
    for cmd in (f"proxer-disks part {dev}0 1 20 linux", f"proxer-disks part {dev}0 2 4 swap",
                f"proxer-disks part {dev}0 3 rest linux", f"proxer-disks part {dev}1 1 rest linux",
                f"proxer-disks mkfs {dev}1 1 ext4 backup", f"proxer-disks grow {dev}0 3"):
        assert cmd in joined, cmd
    assert "xfsprogs" in joined and "/usr/local/sbin/proxer-disks" in joined


def test_helper_script_is_valid_shell_and_never_formats_twice():
    script = Path(hub_modules()["disks"].path) / "files" / "proxer-disks.sh"
    assert subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode == 0
    text = script.read_text()
    assert "set -Eeuo pipefail" in text or "set -euo pipefail" in text
    assert "wipefs -a" not in text and "mkfs" in text and "blkid" in text  # asks first, never wipes
