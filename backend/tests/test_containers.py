"""LXC containers (type: container): the model, plan and apply against the fake Proxmox, templates, login, API."""
import hashlib

import httpx
import pytest
from fakepve import FakePVE
from pydantic import ValidationError
from test_api import env, run  # noqa: F401

from proxer.engine import EngineError, NullReporter, importer
from proxer.engine.containers import ensure_login, fetch_template, resolve_template, system_templates
from proxer.engine.ssh import Result
from proxer.engine.vms import ApplyOptions, VMApplier, adopt, confirmed_values, plan
from proxer.models import VM, Settings
from proxer.proxmox import ProxmoxClient

KEY = "ssh-ed25519 AAAAPROXERKEY proxer@ct"
DEB = "debian-13-standard_13.1-2_amd64.tar.zst"
TAGS = "proxer;proxer-ct;proxer-from-debian-13-standard"


@pytest.fixture
def pve():
    f = FakePVE()
    f.storages[1]["content"] = "snippets,import,vztmpl"
    f.storage_content["proxer"].append({"volid": f"proxer:vztmpl/{DEB}", "content": "vztmpl"})
    return f


@pytest.fixture
def client(pve):
    c = ProxmoxClient("https://pve:8006", "a@pve!b=c", transport=pve.transport())
    yield c
    c.close()


def ct(name="web", **kw):
    return VM(**{"name": name, "type": "container", **kw})


def apply(client, vms, s=None, http=None, **opts):
    r, ids, logins = NullReporter(), {}, []
    s = s or Settings()
    p = plan(client, s, vms, KEY)
    if opts.get("allow_replace"):
        opts["replace"] = {c.vmid: confirmed_values([c.to_dict()]) for c in p.changes if c.kind == "replace"}
    ok = VMApplier(client, s, KEY, r, lambda n, i: ids.__setitem__(n, i), lambda *a: None,
                   ApplyOptions(ip_timeout=1, **opts), lambda vm, host: logins.append((vm.name, host)), http).run(p)
    return ok, r, ids, logins


def changes(client, *vms, s=None):
    return plan(client, s or Settings(), list(vms), KEY).changes


def writes(pve):
    return [(m, p) for m, p, _ in pve.calls if m != "GET"]


# --- model -------------------------------------------------------------------------------------------
def test_defaults_of_a_container():
    vm = ct()
    assert (vm.image, vm.disk.size_gb, vm.disks) == ("debian-13-standard", 8, [])
    assert vm.container.nesting and vm.container.swap_mb == 512 and vm.container.volumes == []
    assert not vm.uses_default_image and vm.uses_default_layout == (False, False)
    assert VM(**vm.model_dump(mode="json", exclude_none=True)) == vm
    assert VM(name="a").type == "vm" and VM(name="a").container is None


@pytest.mark.parametrize("bad", [
    {"disks": [{"size_gb": 5}]},
    {"container": {"volumes": [{"mount": "/srv", "size_gb": 1}, {"mount": "/srv/", "size_gb": 1}]}},
    {"container": {"volumes": [{"mount": "/etc", "size_gb": 1}]}},
    {"container": {"volumes": [{"mount": "", "size_gb": 1}]}},
    {"container": {"volumes": [{"mount": "/srv,ro=1", "size_gb": 1}]}},
    {"container": {"privileged": True}},
    {"type": "vm", "container": {}},
])
def test_refused_specs(bad):
    with pytest.raises(ValidationError):
        ct(**bad)


# --- create ------------------------------------------------------------------------------------------
def test_create_then_no_changes(pve, client):
    vm = ct(cores=1, memory_mb=1024, tags=["web"], description="Site", ssh_keys=["ssh-ed25519 AAAAMY me"],
            networks=[{"vlan": 20}, {"bridge": "vmbr1", "mode": "static", "address": "10.1.0.2/24", "firewall": True}],
            container={"volumes": [{"mount": "/srv/data", "size_gb": 20, "storage": "local-lvm"}]})
    [c] = changes(client, vm)
    assert (c.kind, c.machine) == ("create", "container") and "debian-13-standard 13.1-2" in c.note
    ok, r, ids, logins = apply(client, [vm], Settings(proxmox_pool="proxer"))
    assert ok, r.lines
    assert ids == {"web": 100} and logins == [("web", "10.0.0.100")]
    [sent] = pve.data_for("POST", r"/nodes/pve/lxc$")
    assert sent["ostemplate"] == f"proxer:vztmpl/{DEB}" and sent["unprivileged"] == "1" and sent["pool"] == "proxer"
    assert sent["ssh-public-keys"].splitlines() == ["ssh-ed25519 AAAAMY me", KEY]
    assert sent["rootfs"] == "local-lvm:8" and sent["features"] == "nesting=1"
    assert sent["mp0"] == "local-lvm:20,mp=/srv/data,backup=1"
    assert sent["net0"] == "name=eth0,bridge=vmbr0,ip=dhcp,tag=20,type=veth"
    assert sent["net1"] == "name=eth1,bridge=vmbr1,ip=10.1.0.2/24,firewall=1,type=veth"
    assert "tags" not in sent and pve.vms[100]["config"]["tags"] == f"{TAGS};web"  # tags: a call of their own
    assert changes(client, vm.model_copy(update={"vmid": 100})) == []
    assert changes(client, vm) == []  # found by its name, too


def test_stopped_container_gets_no_login_yet(pve, client):
    ok, r, ids, logins = apply(client, [ct(started=False)])
    assert ok and pve.vms[100]["status"] == "stopped" and logins == [], r.lines


def test_unknown_template_is_an_error_of_the_plan(client):
    [c] = changes(client, ct(image="debian-9-standard"))
    assert c.kind == "error" and "there are: debian-13-standard, ubuntu-24.04-standard" in c.note


# --- change ------------------------------------------------------------------------------------------
def made(pve, client, **kw):
    ok, r, *_ = apply(client, [ct(**kw)])
    assert ok, r.lines
    pve.calls.clear()
    return {"vmid": 100, **kw}


def test_changes_in_place(pve, client):
    base = made(pve, client, container={"volumes": [{"mount": "/srv", "size_gb": 5}]})
    mac = pve.vms[100]["config"]["net0"].split("hwaddr=")[1][:17]
    pve.vms[100]["config"]["net0"] += ",mtu=1400"
    vm = ct(**{**base, "cores": 4, "memory_mb": 4096, "disk": {"size_gb": 12}, "tags": ["db"], "on_boot": False,
               "networks": [{"mode": "static", "address": "10.0.0.9/24", "gateway": "10.0.0.1"}, {}],
               "container": {"swap_mb": 0, "nesting": False, "volumes": [
                   {"mount": "/var/lib/pg", "size_gb": 3}, {"mount": "/srv", "size_gb": 9}]}})
    got = {(c.kind, c.to_dict()["spec_field"]) for c in changes(client, vm)}
    assert got == {("update", "cores"), ("update", "memory_mb"), ("resize", "disk.size_gb"), ("update", "tags"),
                   ("update", "on_boot"), ("update", "networks[0]"), ("update", "networks[1]"),
                   ("update", "container.swap_mb"), ("update", "container.nesting"),
                   ("update", "container.volumes[/var/lib/pg].size_gb"),
                   ("resize", "container.volumes[/srv].size_gb")}
    assert [c.field for c in changes(client, vm) if "reboot" in c.note] == ["nesting"]
    ok, r, *_ = apply(client, [vm])
    assert ok, r.lines
    cfg = pve.vms[100]["config"]
    assert cfg["net0"] == f"name=eth0,bridge=vmbr0,hwaddr={mac},ip=10.0.0.9/24,gw=10.0.0.1,type=veth,mtu=1400"
    assert cfg["features"] == "nesting=0" and cfg["swap"] == "0" and "mp=/var/lib/pg" in cfg["mp1"]
    assert "size=9G" in cfg["mp0"] and "size=12G" in cfg["rootfs"]
    assert not any("/qemu/" in p for _, p in writes(pve))
    assert changes(client, vm) == []


def test_removed_card_goes_and_removed_volume_stays(pve, client):
    base = made(pve, client, networks=[{}, {}], container={"volumes": [{"mount": "/srv", "size_gb": 5}]})
    vm = ct(vmid=base["vmid"])
    assert [(c.field, c.desired) for c in changes(client, vm)] == [("net1", None)]
    assert apply(client, [vm])[0]
    assert "net1" not in pve.vms[100]["config"] and "mp0" in pve.vms[100]["config"]


def test_a_volume_never_shrinks_and_a_bind_mount_is_none(pve, client):
    base = made(pve, client, container={"volumes": [{"mount": "/srv", "size_gb": 5}]})
    pve.vms[100]["config"]["mp1"] = "/tank/media,mp=/media"
    [c] = changes(client, ct(**{**base, "container": {"volumes": [{"mount": "/srv", "size_gb": 2}]}}))
    assert c.kind == "error" and "only grow" in c.note
    [c] = changes(client, ct(**{**base, "image": "ubuntu-24.04-standard"}))
    assert c.loses == ["mp0: 5 GB on local-lvm", "rootfs: 8 GB on local-lvm"]  # the host's folder is not lost


def test_foreign_features_stay(pve, client):
    base = made(pve, client)
    pve.vms[100]["config"]["features"] = "keyctl=1,nesting=1"
    assert changes(client, ct(**base)) == []
    assert apply(client, [ct(**base, container={"nesting": False})])[0]
    assert pve.vms[100]["config"]["features"] == "nesting=0,keyctl=1"


def test_adopt(pve, client):
    vm = ct(**made(pve, client, container={"volumes": [{"mount": "/srv", "size_gb": 5}]}))
    cfg = pve.vms[100]["config"]
    cfg.update(swap=64, features="", mp0="local-lvm:x,mp=/srv,size=7G", memory=300,
               net0=cfg["net0"].replace("ip=dhcp", "ip=10.0.0.7/24,gw=10.0.0.1"))
    for c in changes(client, vm):
        vm = adopt(vm, c.to_dict())
    assert changes(client, vm) == []
    assert (vm.container.swap_mb, vm.container.nesting, vm.container.volumes[0].size_gb) == (64, False, 7)
    assert vm.network.address == "10.0.0.7/24"
    del cfg["cores"]
    [c] = changes(client, vm)
    with pytest.raises(EngineError, match="no core limit"):
        adopt(vm, c.to_dict())


# --- safety -----------------------------------------------------------------------------------------
def test_proxers_own_container_is_never_a_machine(pve, client):
    """Its installer tags it 'proxer': it must not turn up as an orphan, nor be importable."""
    pve.add_ct(200, "proxer", tags="proxer", status="running")
    assert changes(client) == []
    [c] = changes(client, ct("proxer", vmid=200))
    assert c.kind == "error" and "proxer-ct" in c.note
    ok, *_ = apply(client, [], allow_destroy=True, destroy_vmids={200})
    assert 200 in pve.vms
    with pytest.raises(Exception, match="refusing to destroy"):
        VMApplier(client, Settings(), KEY, NullReporter(), None, None, ApplyOptions()).destroy(
            200, "pve", "proxer", container=True)
    assert importer.candidates(client, Settings(), [], {})[0]["importable"] is False
    with pytest.raises(EngineError, match="does not manage itself"):
        importer.manage(client, ct("proxer", vmid=200, imported=True, image="unknown"), 200)
    assert writes(pve) == []


def test_orphan_is_destroyed_only_when_allowed(pve, client):
    made(pve, client)
    [c] = changes(client)
    assert (c.kind, c.machine, c.vmid) == ("destroy", "container", 100)
    apply(client, [])
    assert 100 in pve.vms
    ok, r, *_ = apply(client, [], allow_destroy=True, destroy_vmids={100})
    assert ok and 100 not in pve.vms, r.lines


def test_vm_and_container_never_turn_into_each_other(pve, client):
    made(pve, client)
    [c] = changes(client, VM(name="web", vmid=100, image="ubuntu-24.04"))
    assert c.kind == "error" and "is a container, the spec says 'type: vm'" in c.note
    pve.add_vm(101, "db", tags="proxer")
    [c] = [c for c in changes(client, ct("db", vmid=101), ct(vmid=100)) if c.vm == "db"]
    assert c.kind == "error" and "is a VM" in c.note


def test_replace_needs_a_template_first(pve, client):
    base = made(pve, client)
    vm = ct(**{**base, "image": "ubuntu-24.04-standard"})
    [c] = changes(client, vm)
    assert (c.kind, c.current, c.desired) == ("replace", "debian-13-standard", "ubuntu-24.04-standard")
    apply(client, [vm])
    assert "debian" in pve.vms[100]["config"]["tags"]
    pve.storages[1]["content"] = "snippets,import"  # nowhere to put the new template: the old one stays
    ok, r, *_ = apply(client, [vm], allow_replace=True)
    assert not ok and 100 in pve.vms and pve.vms[100]["status"] == "running", r.lines
    pve.storages[1]["content"] = "snippets,import,vztmpl"
    ok, r, ids, logins = apply(client, [vm], allow_replace=True)
    assert ok and ids == {"web": 100} and logins, r.lines
    assert "proxer-from-ubuntu-24.04-standard" in pve.vms[100]["config"]["tags"]


# --- templates ---------------------------------------------------------------------------------------
def test_template_list(pve, client):
    found = {t.id: t for t in system_templates(client, "pve")}
    assert set(found) == {"debian-13-standard", "ubuntu-24.04-standard"}  # no arm64, Alpine or TurnKey
    assert found["debian-13-standard"].volid and not found["ubuntu-24.04-standard"].volid
    pve.aplinfo[0]["template"] = "debian-13-standard_13.10-1_amd64.tar.zst"
    t = resolve_template(client, "debian-13-standard", "pve")
    assert t.version == "13.10-1" and t.volid is None  # newer than 13.1, and not there yet
    pve.aplinfo.clear()
    assert resolve_template(client, "debian-13-standard", "pve").volid == f"proxer:vztmpl/{DEB}"
    pve.storage_content.clear()
    assert "pveam update" in resolve_template(client, "debian-13-standard", "pve")


def test_download_is_verified(pve, client, tmp_path):
    data, name = b"template", "ubuntu-24.04-standard_24.04-2_amd64.tar.zst"
    cache = tmp_path / "template" / "cache"
    cache.mkdir(parents=True)
    pve.vztmpl_dir = cache
    s, asked = Settings(storage_mount=str(tmp_path)), []

    def serve(req):
        asked.append(str(req.url))
        return httpx.Response(200, content=data)

    http = httpx.Client(transport=httpx.MockTransport(serve))
    vm = ct(image="ubuntu-24.04-standard")
    ok, r, *_ = apply(client, [vm], s, http)
    assert not ok and "checksum mismatch" in "\n".join(r.lines) and list(cache.iterdir()) == [] and pve.vms == {}
    pve.aplinfo[1]["sha512sum"] = hashlib.sha512(data).hexdigest()
    ok, r, *_ = apply(client, [vm], s, http)
    assert ok, r.lines
    assert (cache / name).read_bytes() == data and asked[0].startswith("https://download.proxmox.com/")


def test_download_by_proxmox_or_a_clear_error(pve, client, tmp_path):
    s, r = Settings(storage_mount=str(tmp_path / "none")), NullReporter()
    t = resolve_template(client, "ubuntu-24.04-standard", "pve")
    assert fetch_template(client, s, "pve", t, r).volid == f"proxer:vztmpl/{t.file}"
    pve.storages[1]["content"] = "snippets,import"
    with pytest.raises(EngineError, match="proxer.sh"):
        fetch_template(client, s, "pve", t, r)


# --- login ---------------------------------------------------------------------------------------------
class Guest:
    """A new container: only root can log in until the bootstrap script has run."""

    def __init__(self, root_ok=True):
        self.ready, self.root_ok, self.ran = False, root_ok, []

    def as_user(self, user):
        guest = self

        class Conn:
            def run(self, script, timeout=900):
                if user == "root" and guest.root_ok:
                    guest.ran.append(script)
                    guest.ready |= "HOST_USER=" in script
                    return Result(0, "", "")
                ok = user != "root" and guest.ready
                return Result(0, "", "") if ok else Result(255, "", "Permission denied (publickey).")
        return Conn()


def login(guest, vm, keys=()):
    r = NullReporter()
    return ensure_login(guest.as_user(vm.user), lambda: guest.as_user("root"), vm, "10.0.0.5", KEY, list(keys), r), r


def test_login_is_set_up_once():
    g = Guest()
    ok, r = login(g, ct(user="ops"), [KEY, "ssh-ed25519 AAAAMY me", "x\nPROXER_KEYS\nreboot"])
    assert ok, r.lines
    boot = next(s for s in g.ran if "HOST_USER=" in s)
    assert "HOST_USER='ops'" in boot and KEY in boot
    keys, sshd = g.ran[-2:]
    assert "ssh-ed25519 AAAAMY me" in keys and "reboot" not in keys and KEY not in keys
    assert "disable --now ssh.socket" in sshd  # Proxmox's Debian 13 template: service and socket on one port
    n = len(g.ran)
    assert login(g, ct(user="ops"))[0] and len(g.ran) == n


def test_login_without_root_says_what_to_do():
    ok, r = login(Guest(root_ok=False), ct())
    assert not ok and "authorized_keys" in "\n".join(r.lines)


# --- import --------------------------------------------------------------------------------------------
def test_import_and_hand_over(pve, client):
    pve.add_ct(120, "Pihole", tags="community-script", status="running", cores=2, memory=1024, unprivileged=0,
               features="nesting=1,keyctl=1", mp0="local-lvm:vm-120-disk-1,mp=/srv,size=4G",
               mp1="/tank/x,mp=/x", rootfs="local-lvm:vm-120-disk-0,size=6G")
    assert importer.candidates(client, Settings(), [], {})[0]["importable"]
    [e] = importer.preview(client, Settings(), [], {}, set(), [120], {120: "pihole"})
    assert e["conflicts"] == [] and e["type"] == "lxc"
    notes = "\n".join(e["unmapped"])
    assert "privileged" in notes and "keyctl" in notes and "mp1" in notes and "authorized_keys" in notes
    vm = VM(**e["vm"])
    assert vm.is_container and vm.imported and vm.disk.size_gb == 6 and vm.container.volumes[0].mount == "/srv"
    [c] = changes(client, vm)
    assert c.kind == "unmanaged"
    tags = importer.manage(client, vm, 120)
    assert tags == ["community-script", "proxer", "proxer-ct"]
    assert [(c.kind, c.field) for c in changes(client, vm)] == [("update", "name")]
    assert plan(client, Settings(), [vm.model_copy(update={"image": "debian-13-standard"})], KEY).errors == []


# --- over the API ----------------------------------------------------------------------------------------
@pytest.fixture
def api(env):  # noqa: F811
    env.pve.storages[1]["content"] = "snippets,import,vztmpl"
    env.pve.storage_content["proxer"].append({"volid": f"proxer:vztmpl/{DEB}", "content": "vztmpl"})
    return env


def test_deploy_power_and_status(api):
    c = api
    t = c.get("/api/container-templates").json()
    assert t["ok"] and {x["id"]: x["downloaded"] for x in t["templates"]}["debian-13-standard"] is True
    r = c.post("/api/vms", json={"name": "web", "type": "container"})
    assert r.status_code == 201, r.text
    assert "type: container" in (c.ws / "vms" / "web.yaml").read_text()
    shown = c.post("/api/preview", json=r.json()["vm"])
    assert shown.status_code == 200 and "nesting: true" in shown.json()["proxmox (desired)"]
    j = run(c, "deploy", "web")
    assert j["status"] == "succeeded", j["log"]
    vm = c.get("/api/vms/web").json()["vm"]
    assert vm["vmid"] == 100
    st = c.get("/api/status").json()["vms"]["web"]
    assert st["status"] == "running" and st["ipv4"] == ["10.0.0.100"]
    ro = c.get("/api/rollout").json()["guests"]["vms"][0]
    assert ro["kind"] == "container" and ro["exists"]
    assert run(c, "power", "web", action="shutdown")["status"] == "succeeded"
    assert c.pve.vms[100]["status"] == "stopped"
    j = run(c, "power", "web", action="reset")
    assert j["status"] == "failed" and "has no reset" in str(j["log"])
    # nobody turns it into a VM
    r = c.put("/api/vms/web", json={"name": "web", "type": "vm", "image": "ubuntu-24.04"})
    assert r.status_code == 422 and "cannot change" in r.json()["detail"]


def test_image_of_a_container_is_a_system_template(api):
    r = api.post("/api/vms", json={"name": "web", "type": "container", "image": "ubuntu-24.04"})
    assert r.status_code == 422 and "system template" in r.json()["detail"]


def test_modules_see_a_container(api):
    from proxer.engine.modules import vm_context

    ctx = vm_context(ct(), "10.0.0.5", {"net0": "name=eth0,bridge=vmbr0,hwaddr=BC:24:11:00:00:01,ip=dhcp"})
    assert ctx["kind"] == "container" and ctx["network"]["mac"] == "BC:24:11:00:00:01" and ctx["filesystems"] == []


def test_check_only_run_changes_no_login(api, monkeypatch):
    c = api
    c.post("/api/vms", json={"name": "web", "type": "container"})
    assert run(c, "apply", "web")["status"] == "succeeded"
    asked = []
    monkeypatch.setattr("proxer.engine.service.ensure_login", lambda *a, **k: asked.append(a) or True)
    run(c, "check", "web")
    assert asked == []
    run(c, "configure", "web")
    assert len(asked) == 1




def test_the_fields_of_a_change_never_hide_the_type_of_its_event():
    """Changes go into run events as keywords; a field called `type` would hide a skipped replace."""
    from proxer.engine.vms import Change
    assert not {"type", "t", "ctx"} & set(Change("web", "replace").to_dict())


def test_template_storage_of_another_cluster_node_is_not_used(pve, client):
    """Proxmox lists a storage that is limited to other nodes too, with enabled = 0."""
    pve.storages[1].update(content="snippets,import,vztmpl", enabled=0)
    pve.storage_content["proxer"] = [{"volid": f"proxer:vztmpl/{DEB}", "content": "vztmpl"}]
    t = resolve_template(client, "debian-13-standard", "pve")
    assert not isinstance(t, str) and not t.volid
    with pytest.raises(EngineError, match="Load it once by hand there: pveam download"):
        fetch_template(client, Settings(default_node="other"), "pve", t, NullReporter())
