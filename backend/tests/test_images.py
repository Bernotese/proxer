"""Image builds, cron expressions and the scheduler."""
from datetime import datetime

import httpx
import pytest
import testhub
import yaml
from fakepve import FakePVE
from pydantic import ValidationError

from proxer.engine import EngineError, NullReporter
from proxer.engine.cron import Cron, CronError, validate
from proxer.engine.images import ImageBuilder, fetch_checksum, vendor_data
from proxer.engine.vms import image_templates
from proxer.models import Image, ImageFile, Settings
from proxer.proxmox import ProxmoxClient, ProxmoxError

SHA256 = "a" * 64
SHA512 = "b" * 128
SUMS = {
    "https://cloud-images.ubuntu.com/noble/current/SHA256SUMS":
        f"{'c' * 64} *noble-server-cloudimg-arm64.img\n{SHA256} *noble-server-cloudimg-amd64.img\n",
    "https://cloud.debian.org/images/cloud/trixie/latest/SHA512SUMS":
        f"{SHA512}  debian-13-genericcloud-amd64.qcow2\n",
}


def sums_client():
    def h(req):
        body = SUMS.get(str(req.url))
        return httpx.Response(200, text=body) if body else httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(h))


def img(id_):
    return next(i for i in testhub.images() if i.id == id_)


def test_fetch_checksum():
    c = sums_client()
    assert fetch_checksum(img("ubuntu-24.04"), c) == ("sha256", SHA256)
    assert fetch_checksum(img("debian-13"), c) == ("sha512", SHA512)
    with pytest.raises(EngineError, match="cannot read"):
        fetch_checksum(img("ubuntu-22.04"), c)
    fixed = Image(id="x", name="x", url="https://e/x.img", checksum="sha256:" + "D" * 64)
    assert fetch_checksum(fixed) == ("sha256", "d" * 64)
    with pytest.raises(EngineError, match="no checksum for"):
        fetch_checksum(Image(id="y", name="y", url="https://e/y.img",
                             checksum_url="https://cloud-images.ubuntu.com/noble/current/SHA256SUMS"), c)


def test_vendor_data_installs_agent_and_powers_off():
    data = yaml.safe_load(vendor_data(img("ubuntu-24.04")))
    assert data["packages"] == ["qemu-guest-agent"] and data["package_upgrade"] is True
    assert data["power_state"]["mode"] == "poweroff"
    # no power-off (so the build fails) unless the agent really got installed
    assert data["power_state"]["condition"] == ["sh", "-c", "dpkg -s qemu-guest-agent >/dev/null"]
    assert vendor_data(img("ubuntu-24.04")).startswith("#cloud-config\n")
    other = Image(id="x", name="x", url="https://e/x.img", os="other")
    assert yaml.safe_load(vendor_data(other))["power_state"]["condition"] is True


@pytest.fixture
def pve():
    return FakePVE()


@pytest.fixture
def client(pve):
    c = ProxmoxClient("https://pve:8006", "a@pve!b=c", transport=pve.transport())
    yield c
    c.close()


def test_build_image(pve, client, tmp_path):
    s = Settings(storage_mount=str(tmp_path / "mnt"))
    (tmp_path / "mnt").mkdir()
    pve.add_vm(9000, "something", status="running")  # ID taken by an unrelated VM
    r = NullReporter()
    b = ImageBuilder(client, s, r, http=sums_client(), poll=0)
    vmid = b.build(img("ubuntu-24.04"))
    assert vmid == 9001, r.lines

    dl = pve.data_for("POST", r"/storage/proxer/download-url$")[0]
    assert dl["content"] == "import" and dl["checksum"] == SHA256 and dl["checksum-algorithm"] == "sha256"
    assert dl["filename"] == f"proxer-ubuntu-24.04-{SHA256[:12]}.qcow2"
    assert dl["url"].endswith("noble-server-cloudimg-amd64.img")
    create = pve.data_for("POST", r"/nodes/pve/qemu$")[0]
    assert create["scsi0"] == f"local-lvm:0,import-from=proxer:import/{dl['filename']},discard=on,ssd=1"
    assert create["cicustom"] == "vendor=proxer:snippets/proxer-build-ubuntu-24.04.yaml"
    assert create["serial0"] == "socket" and create["agent"] == "enabled=1" and create["machine"] == "q35"
    # the disk is grown before the first boot, so the upgrade does not fill it
    assert pve.data_for("PUT", r"/qemu/9001/resize$") == [{"disk": "scsi0", "size": "6G"}]
    snippet = tmp_path / "mnt" / "snippets" / "proxer-build-ubuntu-24.04.yaml"
    assert "qemu-guest-agent" in snippet.read_text()

    t = pve.vms[9001]["config"]
    assert t["template"] == 1 and "cicustom" not in t and t["name"] == "ubuntu-24-04"
    assert t["description"].startswith("Proxer template ubuntu-24.04, built ")
    assert t["tags"] == "proxer-image;img-ubuntu-24.04"
    assert [v["vmid"] for v in b.versions("ubuntu-24.04")] == [9001]

    # a rebuild reuses the download and replaces the template: one per image, same short name
    assert b.build(img("ubuntu-24.04")) == 9002
    assert len(pve.data_for("POST", r"/download-url$")) == 1
    assert [(v["vmid"], v["name"]) for v in b.versions("ubuntu-24.04")] == [(9002, "ubuntu-24-04")]
    assert 9001 not in pve.vms and 9000 in pve.vms
    # the free ID is used again; the template is still the only one
    assert b.build(img("ubuntu-24.04")) == 9001
    assert [v["vmid"] for v in b.versions("ubuntu-24.04")] == [9001]


def test_rebuild_removes_templates_of_older_proxer_versions(pve, client, tmp_path):
    """Proxer before 0.11 kept several templates per image, named <image>-<stamp>."""
    s = Settings(storage_mount=str(tmp_path))
    pve.add_image_template(9000, "ubuntu-24.04", "ubuntu-24-04-20261201-0400")
    pve.add_image_template(9005, "ubuntu-24.04", "ubuntu-24-04-20261218-0400")
    pve.add_image_template(9003, "debian-13", "debian-13-20261218-0400")  # another image: untouched
    pve.add_vm(9004, "ubuntu-24-04", template=True)  # same name, not Proxer's: untouched
    b = ImageBuilder(client, s, NullReporter(), http=sums_client(), poll=0)
    assert [v["vmid"] for v in b.versions("ubuntu-24.04")] == [9005, 9000]
    vmid = b.build(img("ubuntu-24.04"))
    assert vmid == 9001
    assert [(v["vmid"], v["name"]) for v in b.versions("ubuntu-24.04")] == [(9001, "ubuntu-24-04")]
    assert set(pve.vms) == {9001, 9003, 9004}


def test_rebuild_keeps_a_template_proxmox_will_not_delete(pve, client, tmp_path):
    """A template with linked clones cannot be destroyed: the build still succeeds, new machines use the
    new template (lower VM ID or not), the old one is named <image>-old and goes with a later build."""
    s = Settings(storage_mount=str(tmp_path))
    r = NullReporter()
    b = ImageBuilder(client, s, r, http=sums_client(), poll=0)
    pve.add_image_template(9005, "ubuntu-24.04", "ubuntu-24-04")
    pve.undeletable.add(9005)
    vmid = b.build(img("ubuntu-24.04"))
    assert vmid == 9000
    assert [(v["vmid"], v["name"]) for v in b.versions("ubuntu-24.04")] == \
        [(9000, "ubuntu-24-04"), (9005, "ubuntu-24-04-old")]
    assert any("could not remove the old template 9005" in line for line in r.lines)
    rows = client.get("/cluster/resources", type="vm")
    assert image_templates(rows, "ubuntu-24.04")[0]["vmid"] == 9000

    pve.undeletable.clear()
    assert b.build(img("ubuntu-24.04")) == 9001
    assert [v["vmid"] for v in b.versions("ubuntu-24.04")] == [9001]


def test_build_that_fails_at_the_template_step_keeps_the_old_template(pve, client, tmp_path):
    """The name comes last: what a failed build leaves is never taken for the image's template."""
    s = Settings(storage_mount=str(tmp_path))
    pve.add_image_template(9005, "ubuntu-24.04", "ubuntu-24-04")
    pve.fail_tasks.add("qmtemplate")
    b = ImageBuilder(client, s, NullReporter(), http=sums_client(), poll=0)
    with pytest.raises(ProxmoxError):
        b.build(img("ubuntu-24.04"))
    assert pve.vms[9000]["config"]["name"] == "build-ubuntu-24-04"
    assert pve.vms[9005]["config"]["name"] == "ubuntu-24-04"  # the old template is still the current one
    assert b.versions("ubuntu-24.04")[0]["vmid"] == 9005
    pve.fail_tasks.clear()
    assert b.build(img("ubuntu-24.04")) == 9001
    assert set(pve.vms) == {9001}


def test_build_waits_until_proxmox_lists_the_template(pve, client, tmp_path):
    """/cluster/resources lags behind a fresh template; a plan right after the build must find it."""
    s = Settings(storage_mount=str(tmp_path / "mnt"))
    (tmp_path / "mnt").mkdir()
    pve.resource_lag = 3
    r = NullReporter()
    vmid = ImageBuilder(client, s, r, http=sums_client(), poll=0).build(img("ubuntu-24.04"))
    assert pve._lagging[vmid] == 0, r.lines
    rows = client.get("/cluster/resources", type="vm")
    assert [x["vmid"] for x in image_templates(rows, "ubuntu-24.04")] == [vmid]
    assert not any("not listed" in line for line in r.lines)


def test_build_needs_the_mount(pve, client, tmp_path):
    s = Settings(storage_mount=str(tmp_path / "file"))
    (tmp_path / "file").write_text("not a dir")
    with pytest.raises(EngineError, match="mounted into the container"):
        ImageBuilder(client, s, NullReporter(), http=sums_client(), poll=0).build(img("ubuntu-24.04"))
    assert not pve.data_for("POST", r"/download-url$")


def test_build_timeout_keeps_vm(pve, client, tmp_path):
    pve.auto_poweroff = False
    s = Settings(storage_mount=str(tmp_path))
    r = NullReporter()
    with pytest.raises(EngineError, match="did not power off"):
        ImageBuilder(client, s, r, http=sums_client(), poll=0, build_timeout=0).build(img("ubuntu-24.04"))
    assert 9000 in pve.vms and any("kept" in line for line in r.lines)


# --- cron ----------------------------------------------------------------------------
def test_cron():
    t = datetime(2026, 12, 12, 22, 7)  # a Saturday
    assert Cron("0 4 * * 0").next_after(t) == datetime(2026, 12, 13, 4, 0)
    assert Cron("*/15 * * * *").next_after(t) == datetime(2026, 12, 12, 22, 15)
    assert Cron("@daily").next_after(t) == datetime(2026, 12, 13, 3, 0)
    assert Cron("30 2 1 * *").next_after(t) == datetime(2027, 1, 1, 2, 30)
    assert Cron("5/20 * * * *").minute == {5, 25, 45}
    assert Cron("0 0 * * 7").matches(datetime(2026, 12, 13, 0, 0))  # 7 = Sunday too
    assert Cron("0 9 1-7 * 1-5").matches(datetime(2026, 12, 14, 9, 0))  # day OR weekday
    for bad in ("* * * *", "61 * * * *", "a * * * *", "*/0 * * * *", "5-1 * * * *"):
        assert validate(bad), bad
        with pytest.raises(CronError):
            Cron(bad)
    assert validate("0 4 * * 0") is None


# --- scheduler ---------------------------------------------------------------------------
class FakeRunner:
    def __init__(self):
        self.submitted = []
        self.is_busy = False

    def busy(self):
        return self.is_busy

    def submit(self, action, target=None, options=None, source="ui", actor=None):
        self.submitted.append((action, target, source))

        class J:
            id = f"job{len(self.submitted)}"
        return J()

    def submit_pipeline(self, jd, source="ui", actor=None, params=None):
        return self.submit("pipeline", jd.id, None, source)


@pytest.fixture
def store(tmp_path):
    from proxer.store import Store
    st = Store(tmp_path / "ws")
    st.init()
    return st


def test_scheduler(store):
    from proxer.scheduler import LATE_LIMIT, Scheduler

    s = store.load_settings()
    s.drift_interval_min = 0
    store.save_settings(s, commit=False)
    (store.root / "schedules.yaml").write_text(yaml.safe_dump({"schedules": [
        {"id": "nightly", "cron": "0 3 * * *", "action": "configure"},
        {"id": "off", "cron": "* * * * *", "action": "drift", "enabled": False},
    ]}))
    assert store.migrate_schedules() == ["nightly", "off"]  # 0.3 schedules become job definitions
    i = store.get_image("ubuntu-24.04")
    store.save_image(i.model_copy(update={"schedule": "0 4 * * 0"}))
    runner = FakeRunner()
    sch = Scheduler(store, runner)

    ids = {r["id"]: r for r in sch.overview(datetime(2026, 12, 12, 22, 0))}
    assert set(ids) == {"job:nightly:0", "job:off:0", "image:ubuntu-24.04"}
    assert ids["image:ubuntu-24.04"]["builtin"] and ids["image:ubuntu-24.04"]["next"] == \
        datetime(2026, 12, 13, 4, 0).timestamp()

    assert sch.run_due(datetime(2026, 12, 13, 3, 0, 5)) == ["job:nightly:0"]
    assert runner.submitted == [("pipeline", "nightly", "schedule")]
    assert sch.run_due(datetime(2026, 12, 13, 3, 0, 40)) == []  # same minute: once

    runner.is_busy = True
    assert sch.run_due(datetime(2026, 12, 13, 4, 0)) == []
    assert "image:ubuntu-24.04" in sch.pending
    runner.is_busy = False
    assert sch.run_due(datetime(2026, 12, 13, 4, 1)) == ["image:ubuntu-24.04"]
    assert runner.submitted[-1] == ("image-build", "ubuntu-24.04", "schedule")

    runner.is_busy = True
    sch.run_due(datetime(2026, 12, 14, 3, 0))
    sch.run_due(datetime.fromtimestamp(datetime(2026, 12, 14, 3, 0).timestamp() + LATE_LIMIT + 60))
    assert store.load_schedule_state()["job:nightly:0"]["status"] == "missed"


def test_drift_interval_schedule(store):
    from proxer.scheduler import all_schedules

    s = store.load_settings()
    assert s.drift_interval_min == 15
    assert next(x for x in all_schedules(store) if x.id == "drift").cron == "*/15 * * * *"
    s.drift_interval_min = 120
    store.save_settings(s, commit=False)
    assert next(x for x in all_schedules(store) if x.id == "drift").cron == "0 */2 * * *"


def test_build_downloads_itself_and_uses_the_pool(pve, client, tmp_path):
    import hashlib

    data = b"qcow2 image bytes" * 1000
    good = hashlib.sha256(data).hexdigest()

    def h(req):
        return httpx.Response(200, content=data) if str(req.url).endswith("x.qcow2") else httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(h))
    (tmp_path / "import").mkdir()
    (tmp_path / "import" / "proxer-x-000000000000.qcow2").write_text("older")
    s = Settings(storage_mount=str(tmp_path), proxmox_pool="proxer")
    image = Image(id="x", name="x", url="https://e/x.qcow2", checksum=f"sha256:{good}", os="debian")
    r = NullReporter()
    vmid = ImageBuilder(client, s, r, http=http, poll=0).build(image)
    assert not pve.data_for("POST", r"/download-url$")  # no Sys.Modify needed
    assert (tmp_path / "import" / f"proxer-x-{good[:12]}.qcow2").read_bytes() == data
    assert not (tmp_path / "import" / "proxer-x-000000000000.qcow2").exists()
    create = pve.data_for("POST", r"/nodes/pve/qemu$")[0]
    assert create["pool"] == "proxer" and vmid == 9000

    bad = Image(id="y", name="y", url="https://e/x.qcow2", checksum="sha256:" + "0" * 64)
    with pytest.raises(EngineError, match="checksum mismatch"):
        ImageBuilder(client, s, NullReporter(), http=http, poll=0).build(bad)
    assert not list((tmp_path / "import").glob("*y*"))


def test_vendor_data_customisation():
    i = img("ubuntu-24.04").model_copy(update={
        "timezone": "Europe/Berlin", "locale": "de_DE.UTF-8", "packages": ["qemu-guest-agent", "htop"],
        "remove_packages": ["snapd"], "commands": ["echo hi > /etc/motd", "curl -fsSL https://x | true"],
        "files": [ImageFile(path="/etc/proxer-image", content="built\n", mode="644")],
        "cloud_config": {"runcmd": [["echo", "first"]], "packages": ["jq"], "ntp": {"enabled": True}}})
    d = yaml.safe_load(vendor_data(i))
    assert d["timezone"] == "Europe/Berlin" and d["locale"] == "de_DE.UTF-8" and d["ntp"] == {"enabled": True}
    assert d["packages"] == ["qemu-guest-agent", "htop", "jq"]
    assert d["write_files"][0] == {"path": "/etc/proxer-image", "content": "built\n", "permissions": "0644",
                                   "owner": "root:root"}
    # Clones keep the locale and timezone: cloud-init would reset the locale on their first boot.
    keep = d["write_files"][1]
    assert keep["path"] == "/etc/cloud/cloud.cfg.d/90-proxer-image.cfg"
    assert yaml.safe_load(keep["content"]) == {"timezone": "Europe/Berlin", "locale": "de_DE.UTF-8"}
    assert not any(f["path"].startswith("/etc/cloud/") for f in yaml.safe_load(vendor_data(img("debian-13")))
                   .get("write_files", []))
    cmds = [" ".join(c) for c in d["runcmd"]]
    assert cmds[0].startswith("systemctl enable") and cmds[1] == "echo first"
    assert "( echo hi > /etc/motd ) ||" in cmds[2] and "touch /run/proxer-build-failed" in cmds[2]
    assert "apt-get purge -y snapd" in cmds[4] and cmds[-1].startswith("sh -c truncate")
    assert d["power_state"]["condition"][2] == "dpkg -s qemu-guest-agent htop >/dev/null && " \
                                               "[ ! -e /run/proxer-build-failed ]"


def test_image_file_with_keep_from_older_versions_still_loads():
    old = Image.model_validate({"id": "x", "name": "x", "url": "https://e/x.img", "keep": 2})
    assert "keep" not in old.model_dump()


def test_image_model_validation():
    base = img("ubuntu-24.04").model_dump()
    for bad in ({"cpu": "host,flags=+x"}, {"timezone": "Europe/Berlin; rm"}, {"packages": ["a b"]},
                {"commands": ["a\nb"]}, {"cloud_config": {"power_state": {}}}, {"tags": ["proxer-image"]},
                {"files": [{"path": "../etc/x"}]}, {"files": [{"path": "/x", "mode": "rwx"}]}, {"bios": "uefi"}):
        with pytest.raises(ValidationError):
            Image(**{**base, **bad})
    ok = Image(**{**base, "bios": "ovmf", "cores": 4, "tags": ["Lab"],
                  "vm_defaults": {"cores": 4, "modules": ["docker"]}})
    assert ok.tags == ["lab"] and ok.vm_defaults.modules == ["docker"]


def test_build_uses_the_image_hardware(pve, client, tmp_path):
    s = Settings(storage_mount=str(tmp_path / "mnt"))
    (tmp_path / "mnt").mkdir()
    custom = img("debian-13").model_copy(update={
        "id": "debian-13-lab", "bios": "ovmf", "machine": "q35", "cores": 4, "memory_mb": 4096, "cpu": "host",
        "tags": ["lab"], "description": "Debian for the lab"})
    b = ImageBuilder(client, s, NullReporter(), http=sums_client(), poll=0)
    vmid = b.build(custom)
    create = pve.data_for("POST", r"/nodes/pve/qemu$")[0]
    assert create["bios"] == "ovmf" and create["efidisk0"].startswith("local-lvm:1,efitype=4m")
    assert (str(create["cores"]), str(create["memory"]), create["cpu"]) == ("4", "4096", "host")
    t = pve.vms[vmid]["config"]
    assert t["tags"] == "proxer-image;img-debian-13-lab;lab" and "Debian for the lab" in t["description"]


def test_image_api_catalog_preview_and_lean_file(tmp_path, monkeypatch):
    import importlib

    from fastapi.testclient import TestClient
    monkeypatch.setenv("PROXER_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("PROXER_CONFIG_DIR", str(tmp_path / "etc"))
    monkeypatch.setenv("PROXER_AUTH", "off")
    from proxer import config, main
    importlib.reload(config)
    importlib.reload(main)
    with TestClient(main.app) as c:
        assert c.get("/api/images/catalog").json() == []  # Proxer knows no images itself: they come from the hub
        cat = c.get("/api/images").json()["images"]
        base = {k: v for k, v in next(i for i in cat if i["id"] == "debian-13").items() if k != "versions"}
        body = {**base, "id": "debian-13-docker", "commands": ["true"],
                "vm_defaults": {"modules": ["docker"]}}
        assert c.put("/api/images/debian-13-docker", json=body).status_code == 200
        text = (tmp_path / "ws" / "images" / "debian-13-docker.yaml").read_text()
        assert "commands:" in text and "bios" not in text and "files" not in text and "url:" in text
        pv = c.post("/api/images/preview", json=body).json()["vendor_data"]
        assert pv.startswith("#cloud-config") and "proxer-build-failed" in pv
        assert c.post("/api/images/preview", json={**body, "cpu": "bad cpu"}).status_code == 422
    monkeypatch.delenv("PROXER_AUTH")
    importlib.reload(config)


def test_vendor_data_keeps_networking_out_of_dracut_initramfs():
    import yaml as _yaml

    from proxer.engine.images import DRACUT_NO_NETWORK_CONF, vendor_data
    from proxer.models import Image

    img = Image(id="ubuntu-26.04", name="Ubuntu 26.04", url="https://example.org/x.img", os="ubuntu")
    cfg = _yaml.safe_load(vendor_data(img).split("\n", 1)[1] if vendor_data(img).startswith("#") else vendor_data(img))
    cmds = [" ".join(c) for c in cfg["runcmd"]]
    i = next(i for i, c in enumerate(cmds) if DRACUT_NO_NETWORK_CONF in c)
    assert "systemd-networkd" in cmds[i] and "dracut --regenerate-all --force" in cmds[i]
    assert "command -v dracut" in cmds[i]  # images without dracut (Debian, Ubuntu 24.04) skip it
    assert i < next(i for i, c in enumerate(cmds) if c.startswith("apt-get clean"))
