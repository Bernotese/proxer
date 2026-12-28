"""Machines on Proxmox that are not Proxer's: listed to look at, linked as appliances, and never touched."""
import re

import pytest
from fakepve import FakePVE
from test_api import env, git, run  # noqa: F401 - the fixture is used by name

from proxer.engine import NullReporter
from proxer.engine.images import ImageBuilder
from proxer.engine.vms import plan
from proxer.models import VM, Settings
from proxer.proxmox import ProxmoxClient, match_vm


@pytest.fixture
def pve(env):  # noqa: F811
    f = env.pve
    f.add_vm(101, "Cloud.lan", status="running")
    f.add_ct(102, "dns", status="running")
    f.add_ct(103, "proxer", tags="proxer", status="running")
    f.permissions = {"/pool/proxer": {"VM.Audit": 1}}
    return f


@pytest.fixture
def c(env, pve):  # noqa: F811
    return env


def changed(pve):
    return [x for x in pve.calls if x[0] not in ("GET", "HEAD")]


def test_foreign_machines_are_listed_and_the_missing_right_is_named(c, pve):
    got = c.get("/api/guests").json()
    assert {g["vmid"]: (g["name"], g["type"], g["suggested_name"], g["linkable"]) for g in got["guests"]} == {
        101: ("Cloud.lan", "qemu", "cloud-lan", True), 102: ("dns", "lxc", "dns", True),
        103: ("proxer", "lxc", "proxer", False)}
    assert "marks the one Proxer runs in" in got["guests"][2]["reason"]
    assert got["sees_all"] is False
    # a role of its own that can only read, for the user and for the token, and no secret in it
    assert got["command"].splitlines() == [
        "pveum role add ProxerRead --privs VM.Audit,Pool.Audit 2>/dev/null || "
        "pveum role modify ProxerRead --privs VM.Audit,Pool.Audit",
        "pveum acl modify /vms --users proxer@pve --roles ProxerRead",
        "pveum acl modify /vms --tokens 'proxer@pve!proxer' --roles ProxerRead",
        "pveum acl modify /pool --users proxer@pve --roles ProxerRead",
        "pveum acl modify /pool --tokens 'proxer@pve!proxer' --roles ProxerRead"]
    assert changed(pve) == []


def test_with_the_right_there_is_nothing_to_run(c, pve):
    pve.permissions["/vms"] = {"VM.Audit": 1}
    got = c.get("/api/guests").json()
    assert (got["sees_all"], got["command"]) == (True, "")


def test_no_answer_from_proxmox_is_not_an_error_of_the_page(c, pve):
    pve.status_code = 500
    got = c.get("/api/guests").json()
    assert (got["ok"], got["guests"], got["sees_all"]) == (False, [], None)


def test_link_as_an_appliance(c, pve):
    r = c.post("/api/guests/101/appliance", json={"name": "cloud", "address": "10.0.0.5",
                                                  "web": "https://cloud.lab.example/login"})
    assert r.status_code == 201, r.text
    vm = c.main.store.get_vm("cloud")
    assert (vm.vmid, vm.imported, vm.appliance, vm.baseline, vm.modules) == (101, True, True, False, [])
    assert (vm.network.mode, vm.network.address, vm.web) == ("static", "10.0.0.5/24", "https://cloud.lab.example/login")
    assert c.get("/api/vms/cloud").json()["address"] == "10.0.0.5"
    assert 101 not in [g["vmid"] for g in c.get("/api/guests").json()["guests"]]
    state = next(m for m in c.get("/api/states").json()["machines"] if m["name"] == "cloud")
    assert (state["state"], state["appliance"]) == ("unmanaged", True)
    assert git(c.ws, "log", "-1", "--format=%s").strip() == \
        "proxer: link cloud (VM 101 on Proxmox) as an appliance"
    assert changed(pve) == []
    # again, or under the name of another machine: refused, nothing written
    assert c.post("/api/guests/101/appliance", json={"name": "cloud2"}).status_code == 409
    assert c.post("/api/guests/102/appliance", json={"name": "cloud"}).status_code == 409


@pytest.mark.parametrize("body", [
    {"name": "x", "address": "10.0.0.5/24"}, {"name": "x", "web": "javascript:alert(1)"},
    {"name": "x", "web": "https://user:pw@cloud.lab.example"}, {"name": "x", "web": "https://a.example/?token=1"}])
def test_what_is_no_address_and_no_link_is_refused(c, body):
    assert c.post("/api/guests/101/appliance", json=body).status_code == 422
    assert c.main.store.list_vms() == []


def test_a_container_can_be_one_and_keeps_its_network(c, pve):
    assert c.post("/api/guests/102/appliance", json={"name": "dns", "address": "10.0.0.7"}).status_code == 201
    vm = c.main.store.get_vm("dns")
    assert (vm.appliance, vm.network.mode) == (True, "dhcp")
    assert c.get("/api/vms/dns").json()["address"] == "10.0.0.7"
    assert VM(name="own", type="container", appliance=True).appliance is None  # one that Proxer makes is none


def test_nothing_reaches_a_machine_that_was_not_handed_over(c, pve):
    """Whatever is started, for the linked one by its name and for all: no request that changes something."""
    assert c.post("/api/guests/101/appliance", json={"name": "cloud", "address": "10.0.0.5"}).status_code == 201
    for action, target, options in (
            ("apply", None, {}), ("deploy", "cloud", {}), ("configure", "cloud", {}), ("updates", None, {}),
            ("power", "cloud", {"action": "shutdown"}), ("power", "cloud", {"action": "reboot"}),
            ("vm-backup", None, {"storage": "local-lvm", "hosts": {"names": ["cloud"]}}),
            ("destroy", None, {"vmids": [101, 102, 103]}), ("drift", None, {})):
        r = c.post("/api/jobs", json={"action": action, "target": target, "options": options})
        if r.status_code < 300:
            run_ended(c, r.json()["id"])
    assert changed(pve) == []
    assert {101, 102, 103} <= set(pve.vms)
    assert pve.vms[101]["status"] == "running"


def run_ended(c, job):
    import time
    for _ in range(200):
        if c.get(f"/api/jobs/{job}").json()["status"] not in ("queued", "running"):
            return
        time.sleep(.05)
    raise AssertionError("the run does not end")


# --- another Proxer on the same cluster, seen since the token may read everything ------------------------------
def client_of(pve):
    return ProxmoxClient("https://pve:8006", "a@pve!b=c", transport=pve.transport())


def test_the_tag_of_another_proxer_is_not_a_word_to_this_one():
    pve, s = FakePVE(), Settings(proxmox_pool="proxer")
    pve.add_vm(110, "theirs", tags="proxer")["pool"] = "other"
    pve.add_vm(111, "web", tags="proxer")["pool"] = "other"
    pve.add_vm(112, "loose", tags="proxer")
    pve.add_vm(113, "mine", tags="proxer")["pool"] = "proxer"
    pve.add_vm(114, "nested", tags="proxer")["pool"] = "proxer/lab"
    pve.add_image_template()["pool"] = "other"
    web = VM(name="web", image="ubuntu-24.04")
    p = plan(client_of(pve), s, [web], None, images={"ubuntu-24.04"})
    assert sorted(o.vmid for o in p.orphans) == [113, 114]
    assert (p.vms[0].exists, p.vms[0].build) == (False, "ubuntu-24.04")  # not their machine, not their template
    # one Proxer remembers is still its own, wherever somebody has moved it, and so is all without a pool
    assert sorted(o.vmid for o in plan(client_of(pve), s, [web], None, noted={112}).orphans) == [112, 113, 114]
    assert len(plan(client_of(pve), Settings(), [], None).orphans) == 5


def test_a_build_leaves_the_templates_of_another_proxer():
    pve, s = FakePVE(), Settings(proxmox_pool="proxer")
    pve.add_image_template()["pool"] = "other"
    b = ImageBuilder(client_of(pve), s, NullReporter())
    assert b.versions("ubuntu-24.04") == []
    from proxer.models import Image
    img = Image(id="ubuntu-24.04", name="U", url="https://example.org/u.img", checksum="sha256:" + "0" * 64)
    b.retire(img, 9001)
    b.prune(img, 9001)
    assert 9000 in pve.vms and changed(pve) == []


def test_a_name_alone_does_not_make_a_machine_proxers():
    rows = [{"vmid": 105, "name": "web", "node": "pve", "type": "qemu", "tags": ""}]
    assert match_vm(VM(name="web"), None, rows, "pve") is None
    assert match_vm(VM(name="web", vmid=105), None, rows, "pve") == rows[0]
    assert match_vm(VM(name="web"), None, [{**rows[0], "tags": "a;proxer"}], "pve")["vmid"] == 105


def test_the_installer_and_the_page_grant_the_same():
    from pathlib import Path

    from proxer.engine.importer import READ_ROLE, read_command
    text = (Path(__file__).parents[2] / "install" / "proxer.sh").read_text()
    assert f'READ_ROLE="{READ_ROLE}"' in text
    assert re.search(r'role (add|modify) "\$READ_ROLE" --privs VM\.Audit', text)
    assert "--tokens" not in read_command("root@pam=x")


def test_the_machine_of_another_proxer_is_not_taken_in(c, pve):
    """Its tag would make it managed at once: linking and importing it are both refused."""
    c.main.store.save_settings(c.main.store.load_settings().model_copy(update={"proxmox_pool": "proxer"}))
    pve.add_vm(110, "theirs", tags="proxer")["pool"] = "other"
    row = next(g for g in c.get("/api/guests").json()["guests"] if g["vmid"] == 110)
    assert row["linkable"] is False and "another Proxer" in row["reason"]
    assert c.post("/api/guests/110/appliance", json={"name": "theirs"}).status_code == 409
    assert c.post("/api/import/vms", json={"vmids": [110], "confirm": True}).status_code == 409
    assert c.main.store.try_vm("theirs") is None
