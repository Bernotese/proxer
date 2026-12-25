"""Appliances: a finished system (Home Assistant OS) that Proxer creates and runs, but does not configure."""
import hashlib
import json
import lzma
from types import SimpleNamespace

import httpx
import pytest
import yaml
from fakepve import FakePVE
from fastapi.testclient import TestClient
from pydantic import ValidationError

from proxer.engine import EngineError, NullReporter
from proxer.engine.images import ImageBuilder, is_packed
from proxer.engine.offers import databases, places
from proxer.engine.restoretest import pick
from proxer.engine.vms import ApplyOptions, VMApplier, desired_state, plan
from proxer.hub import definition_hash
from proxer.models import VM, Host, Image, Settings
from proxer.pipelines import _structure
from proxer.proxmox import ProxmoxClient

KEY = "ssh-ed25519 AAAAPROXERKEY proxer@ct"
DISK = b"QFI\xfb" + b"home assistant" * 1000
URL = "https://example.org/haos_ova-18.4.qcow2.xz"
HAOS = {"id": "haos", "name": "Home Assistant OS", "url": URL, "checksum_url": "https://example.org/SHA256SUMS",
        "appliance": True, "bios": "ovmf", "web": "http://{address}:8123",
        "vm_defaults": {"cores": 2, "memory_mb": 4096, "disk_gb": 32}}


def web(packed: bytes, digest: str | None = None) -> httpx.Client:
    sums = f"{digest or hashlib.sha256(packed).hexdigest()}  haos_ova-18.4.qcow2.xz\n"
    return httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, text=sums) if req.url.path == "/SHA256SUMS" else
        httpx.Response(200, content=packed)))


@pytest.fixture
def pve():
    return FakePVE()


@pytest.fixture
def client(pve):
    c = ProxmoxClient("https://pve:8006", "a@pve!b=c", transport=pve.transport())
    yield c
    c.close()


# --- the image -------------------------------------------------------------------------------------
def test_build_takes_the_disk_as_it_is(pve, client, tmp_path):
    folder = tmp_path / "import"
    folder.mkdir()
    (folder / ".proxer-haos-0123456789ab.qcow2.part").write_text("half a download")
    (folder / ".proxer-haos-0123456789ab.qcow2.raw.part").write_text("half unpacked")
    (folder / ".proxer-other-0123456789ab.qcow2.part").write_text("of another image")
    packed = lzma.compress(DISK)
    r = NullReporter()
    vmid = ImageBuilder(client, Settings(storage_mount=str(tmp_path)), r, http=web(packed), poll=0).build(Image(**HAOS))

    name = f"proxer-haos-{hashlib.sha256(packed).hexdigest()[:12]}.qcow2"
    assert sorted(p.name for p in folder.iterdir()) == [".proxer-other-0123456789ab.qcow2.part", name], r.lines
    assert (folder / name).read_bytes() == DISK
    create, = pve.data_for("POST", r"/nodes/pve/qemu$")
    assert create["scsi0"] == f"local-lvm:0,import-from=proxer:import/{name},discard=on,ssd=1"
    assert create["bios"] == "ovmf" and create["efidisk0"] == "local-lvm:1,efitype=4m,pre-enrolled-keys=0"
    assert create["machine"] == "q35" and create["agent"] == "enabled=1"
    # nothing of a cloud image: no cloud-init drive or data, no first boot, and the screen stays
    assert not {"scsi1", "cicustom", "ciuser", "ipconfig0", "vga"} & create.keys()
    assert not pve.data_for("POST", r"/status/start$") and not (tmp_path / "snippets").exists()
    cfg = pve.vms[vmid]["config"]
    assert cfg["template"] == 1 and cfg["name"] == "haos" and cfg["tags"] == "proxer-image;img-haos"


@pytest.mark.parametrize("packed, digest, why", [
    (lzma.compress(DISK), "0" * 64, "checksum mismatch"),
    (lzma.compress(b"a tar archive"), None, "holds no qcow2 disk"),
    (lzma.compress(DISK)[:-20], None, "cannot unpack"),
    (b"not xz at all", None, "cannot unpack"),
])
def test_a_bad_download_leaves_nothing_behind(pve, client, tmp_path, packed, digest, why):
    (tmp_path / "import").mkdir()
    b = ImageBuilder(client, Settings(storage_mount=str(tmp_path)), NullReporter(), http=web(packed, digest), poll=0)
    with pytest.raises(EngineError, match=why):
        b.build(Image(**HAOS))
    assert not list((tmp_path / "import").iterdir()) and not pve.vms


def test_a_packed_image_needs_the_mount(pve, client, tmp_path):
    b = ImageBuilder(client, Settings(storage_mount=str(tmp_path)), NullReporter(), http=web(b""), poll=0)
    with pytest.raises(EngineError, match="has to unpack it"):
        b.build(Image(**HAOS))
    assert not pve.data_for("POST", r"/download-url$")


def test_image_model():
    assert is_packed(URL) and is_packed(URL + "?download=1") and not is_packed("https://e.org/x.qcow2?f=.xz")
    img = Image(**HAOS)
    assert img.packages == [] and img.upgrade is False
    for extra in ({"commands": ["true"]}, {"timezone": "Europe/Berlin"}, {"vm_defaults": {"modules": ["docker"]}}):
        with pytest.raises(ValidationError, match="appliance"):
            Image(**HAOS | extra)
    for bad in ("javascript:alert(1)//{address}", "http://example.org", "http://{address}:8123/<b>"):
        with pytest.raises(ValidationError, match="web interface"):
            Image(**HAOS | {"web": bad})


def test_the_hash_of_other_images_is_the_old_one():
    """Otherwise every image installed from the hub would count as modified after the update."""
    img = Image(id="x", name="x", url="https://e/x.img")
    old = {k: v for k, v in img.model_dump(mode="json").items() if k not in ("appliance", "web")}
    assert definition_hash(img) == hashlib.sha256(
        json.dumps(old, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert definition_hash(Image(**HAOS)) != definition_hash(Image(**HAOS | {"web": None}))


# --- the machine ---------------------------------------------------------------------------------------
def test_create_without_cloud_init_then_no_changes(pve, client):
    pve.add_image_template(9000, "haos", "haos")
    for k in ("ide2", "ipconfig0"):  # the template of an appliance has neither
        pve.vms[9000]["config"].pop(k, None)
    s, vm = Settings(), VM(name="home", image="haos", appliance=True, disks=[])
    assert not {"ciuser", "sshkeys", "ipconfig0"} & desired_state(vm, s, KEY).keys()
    ids = {}
    r = NullReporter()
    ok = VMApplier(client, s, KEY, r, ids.__setitem__, lambda *_: None, ApplyOptions(ip_timeout=1)).run(
        plan(client, s, [vm], KEY))
    assert ok, r.lines
    cfg = pve.vms[ids["home"]]["config"]
    assert not {"ciuser", "sshkeys", "ipconfig0", "scsi1"} & cfg.keys() and cfg["agent"] == "enabled=1"
    assert pve.vms[ids["home"]]["status"] == "running"
    vm.vmid = ids["home"]
    assert plan(client, s, [vm], KEY).changes == []


def test_only_steps_that_log_in_leave_it_out():
    from proxer.models import JobDef

    vms = [VM(name="web", image="x"), VM(name="home", image="haos", appliance=True),
           Host(name="pi", address="10.0.0.9")]

    def hosts(action, scope):
        jd = JobDef(id="j", stages=[{"name": "s", "steps": [{"name": "x", "action": action, "hosts": scope}]}])
        return _structure(jd, vms)[0]["steps"][0]["hosts"]

    for action in ("updates", "upgrade", "configure", "space-check"):
        assert hosts(action, {"all": True}) == ["web", "pi"], action
    assert hosts("restore-test", {"all": True}) == ["web"]
    assert hosts("vm-backup", {"all": True}) == ["web", "home"]
    assert hosts("apply", {"all": True}) == ["web", "home", "pi"]
    assert hosts("updates", {"names": ["home"]}) == ["home"]  # named by hand: the run says why it does nothing


# --- the API ----------------------------------------------------------------------------------------------
@pytest.fixture
def api(tmp_path, monkeypatch):
    import importlib

    from proxer import config, main

    monkeypatch.setenv("PROXER_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("PROXER_CONFIG_DIR", str(tmp_path / "etc"))
    monkeypatch.setenv("PROXER_AUTH", "off")
    importlib.reload(config)
    importlib.reload(main)
    main.store.init()
    c = TestClient(main.app)
    assert c.put("/api/images/haos", json=HAOS).status_code == 200
    c.main = main
    yield c
    monkeypatch.undo()
    importlib.reload(config)


def test_the_image_makes_the_machine_an_appliance(api):
    store = api.main.store
    store.save_baseline(store.load_baseline().model_copy(update={"enabled": True}))
    out = api.post("/api/vms", json={"name": "home", "image": "haos"})
    assert out.status_code == 201, out.text
    vm = out.json()["vm"]
    # the size comes from the image, and the default data disks of other machines are left out
    assert vm["appliance"] is True and vm["disks"] == []
    assert (vm["cores"], vm["memory_mb"], vm["disk"]["size_gb"]) == (2, 4096, 32)
    assert out.json()["modules_effective"] == [] and out.json()["module_warnings"] == []
    assert yaml.safe_load((store.vms_dir / "home.yaml").read_text())["appliance"] is True
    assert store.get_vm("home").appliance
    # other machines have no such key in their file
    assert api.post("/api/vms", json={"name": "web", "image": "ubuntu-24.04", "appliance": True}).status_code == 201
    assert "appliance" not in yaml.safe_load((store.vms_dir / "web.yaml").read_text())

    for extra, what in (({"modules": [{"id": "docker"}]}, "modules"),
                        ({"disks": [{"size_gb": 10}]}, "disks"),
                        ({"networks": [{"mode": "static", "address": "10.0.0.9/24"}]}, "networks")):
        r = api.put("/api/vms/home", json=vm | extra)
        assert r.status_code == 422 and r.json()["detail"].startswith(f"{what}: home is an appliance"), r.text
    shown = api.post("/api/preview", json={"name": "home2", "image": "haos"}).json()
    assert "sshkeys" not in shown["proxmox (desired)"] and "ipconfig" not in shown["proxmox (desired)"]
    assert api.post("/api/images/preview", json=HAOS).json() == {"vendor_data": ""}


def test_runs_do_not_log_in_to_it(api, monkeypatch):
    engine, store = api.main.engine, api.main.store
    api.post("/api/vms", json={"name": "home", "image": "haos", "vmid": 120})

    def no_ssh(*_):
        raise AssertionError("connected to an appliance")

    monkeypatch.setattr(engine, "connect", no_ssh)
    monkeypatch.setattr(engine, "_client_or_none", lambda: None)
    r = NullReporter()
    assert engine.configure(r, ["home"]) == []
    from proxer.models import ModuleSelection

    assert engine.configure(r, ["home"], modules=[ModuleSelection(id="docker")]) == []
    assert engine.updates_check(r, ["home"]) == [] and engine.space(r, ["home"]) is True
    assert "an appliance" in store.load_updates()["home"]["skipped"]
    assert engine.survey(["home"])["home"]["error"].startswith("an appliance")
    assert pick(engine, ["home"], None) == []
    assert places(type("Set", (), {"modules": [], "machine": None}), store.list_machines(), {}) == []
    from proxer.engine.appsets import DatabaseNeed

    need = DatabaseNeed(engine=["postgresql"], options=["new"])
    assert databases(need, "home", store.list_machines(), {}, []) == []


def test_a_backup_server_that_is_one_is_not_asked_for_its_certificate(api, monkeypatch):
    from proxer.engine.backups import PbsRunner

    engine = api.main.engine
    api.post("/api/vms", json={"name": "home", "image": "haos", "vmid": 120})
    monkeypatch.setattr(engine, "connect", lambda *_: pytest.fail("connected to an appliance"))
    r, integ = NullReporter(), object()
    assert PbsRunner(engine, "test").learn_certificate(r, integ, SimpleNamespace(machine="home")) is integ
    assert "appliance" in r.lines[-1]


def test_a_hand_written_image_counts_as_the_model_reads_it(api):
    store = api.main.store
    path = store.images_dir / "haos.yaml"
    raw = yaml.safe_load(path.read_text())
    raw |= {"appliance": "true", "vm_defaults": {"cores": "3", "memory_mb": "8192", "disk_gb": "64"}}
    path.write_text(yaml.safe_dump(raw))
    vm = store.settle_appliance(VM(name="home", image="haos"))
    assert (vm.appliance, vm.cores, vm.memory_mb, vm.disk.size_gb) == (True, 3, 8192, 64)


def test_the_live_address_follows_dhcp(api, pve, client, monkeypatch):
    api.post("/api/vms", json={"name": "home", "image": "haos", "vmid": 120})
    monkeypatch.setattr(api.main.engine, "_client_or_none", lambda: client)
    monkeypatch.setattr(client, "guest_ipv4", lambda *_a, **_k: ["10.0.0.8", "172.30.32.1"])
    assert api.get("/api/vms/home").json()["address"] is None
    assert api.get("/api/vms/home?live=true").json()["address"] == "10.0.0.8"
    assert api.get("/api/vms/home").json()["address"] == "10.0.0.8"


def test_an_imported_machine_can_be_one(api):
    store = api.main.store
    old = VM(name="old", imported=True, vmid=130, image="", appliance=True)
    store.save_vm(old)
    assert store.get_vm("old").appliance is True
    assert api.main.engine.hands_off(store.get_vm("old"), None).startswith("imported")  # not handed over yet
