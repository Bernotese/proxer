"""Image builds, cron expressions and the scheduler."""
from datetime import datetime

import httpx
import pytest
import yaml
from fakepve import FakePVE

from proxer.engine import EngineError, NullReporter
from proxer.engine.cron import Cron, CronError, validate
from proxer.engine.images import BUILTIN_IMAGES, ImageBuilder, fetch_checksum, vendor_data
from proxer.models import Image, Schedule, Schedules, Settings
from proxer.proxmox import ProxmoxClient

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
    return next(i for i in BUILTIN_IMAGES if i.id == id_)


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
    assert data["power_state"]["condition"] == ["dpkg", "-s", "qemu-guest-agent"]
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
    assert t["template"] == 1 and "cicustom" not in t and t["name"].startswith("ubuntu-24-04-")
    assert t["tags"] == "proxer-image;img-ubuntu-24.04"
    assert [v["vmid"] for v in b.versions("ubuntu-24.04")] == [9001]

    # a second build reuses the download; keep=2 prunes the oldest of three
    pve.vms[9001]["config"]["name"] = "ubuntu-24-04-20260101-0000"
    b.build(img("ubuntu-24.04"))
    assert len(pve.data_for("POST", r"/download-url$")) == 1
    pve.vms[9002]["config"]["name"] = "ubuntu-24-04-20260201-0000"
    b.build(img("ubuntu-24.04"))
    left = [v["vmid"] for v in b.versions("ubuntu-24.04")]
    assert len(left) == 2 and 9001 not in left and 9000 in pve.vms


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
    store.save_schedules(Schedules(schedules=[
        Schedule(id="nightly", cron="0 3 * * *", action="configure"),
        Schedule(id="off", cron="* * * * *", action="drift", enabled=False),
    ]))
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
