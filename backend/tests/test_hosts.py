"""Physical hosts: inventory, bootstrap package, connection check, and runs that include them."""
import io
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml
from test_api import env, git, run  # noqa: F401 - pytest fixture

from proxer.engine.hosts import SCRIPT, bootstrap_script, explain, support_note
from proxer.engine.ssh import Result
from proxer.models import Host

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEexampleexampleexampleexampleexampleexample proxer"
FACTS = ("uid=0\nos_id=debian\nos_version=13\nos_name=Debian GNU/Linux 13 (trixie)\narch=arm64\nkernel=6.12.1\n"
         "hostname=pi\ncpus=4\nmemory_mb=7900\nmodel=Raspberry Pi 5\nvirt=none\n")


class Guest:
    """Answers the connection check; every other script succeeds and is recorded."""

    def __init__(self, check=None):
        self.host, self.check, self.scripts = "guest", check or Result(0, FACTS, ""), []

    def run(self, script, timeout=900):
        self.scripts.append(script)
        return self.check if "one uid" in script else Result(1, "", "nothing here")


@pytest.fixture
def c(env, monkeypatch):  # noqa: F811
    client = env
    client.guest = Guest()
    monkeypatch.setattr(client.main.engine, "connect", lambda vm, host: client.guest)
    return client


def add(c, **kw):
    body = {"name": "pi", "address": "192.168.1.60", **kw}
    r = c.post("/api/hosts", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_inventory_crud(c):
    out = add(c, tags=["Edge"], dns_names=["pi"])
    assert out["host"]["baseline"] is False and out["host"]["tags"] == ["edge"]
    assert out["connection"]["connected"] is False and out["modules_effective"] == []
    f = c.main.store.root / "hosts" / "pi.yaml"
    assert yaml.safe_load(f.read_text())["address"] == "192.168.1.60"
    assert "proxer: add host pi" in git(c.ws, "log", "--oneline")
    assert c.post("/api/hosts", json={"name": "pi", "address": "1.2.3.4"}).status_code == 409
    assert c.post("/api/hosts", json={"name": "pi2", "address": "192.168.1.60"}).status_code == 422
    assert c.post("/api/hosts", json={"name": "pi2", "address": "host:22"}).status_code == 422
    assert c.post("/api/hosts", json={"name": "pi2", "address": "10.0.0.300"}).status_code == 422
    assert c.post("/api/hosts", json={"name": "pi2", "address": "10.0.0.3", "vmid": 5}).status_code == 422
    assert c.delete("/api/hosts/pi").status_code == 200
    assert c.get("/api/hosts").json()["hosts"] == [] and c.get("/api/hosts/pi").status_code == 404


def test_one_name_for_one_machine(c):
    add(c)
    r = c.post("/api/vms", json={"name": "pi"})
    assert r.status_code == 409
    assert c.put("/api/vms/pi", json={"name": "pi"}).status_code == 422
    assert c.post("/api/vms", json={"name": "web"}).status_code == 201
    assert c.put("/api/hosts/web", json={"name": "web", "address": "10.0.0.9"}).status_code == 422
    # by hand: the VM wins, the host file is reported
    (c.main.store.hosts_dir / "web.yaml").write_text("name: web\naddress: 10.0.0.9\n")
    assert "hosts/web.yaml" in c.get("/api/hosts").json()["broken"]
    assert [m.name for m in c.main.store.list_machines()] == ["web", "pi"]


def test_runs_leave_a_host_alone_until_it_is_connected(c):
    add(c, modules=[{"id": "motd"}])
    job = run(c, "configure")
    assert job["status"] == "succeeded" and any("not connected yet" in x for x in job["log"])
    job = run(c, "updates")
    assert any("not connected yet" in x for x in job["log"]) and c.guest.scripts == []

    out = c.post("/api/hosts/pi/check").json()["connection"]
    assert out["connected"] and out["ok"] and out["facts"]["model"] == "Raspberry Pi 5" and out["note"] is None
    assert len(c.guest.scripts) == 1  # only the check: no analysis, no module
    run(c, "configure")
    assert len(c.guest.scripts) > 1

    # another address is another machine until it is checked
    c.put("/api/hosts/pi", json={"name": "pi", "address": "192.168.1.61", "modules": [{"id": "motd"}]})
    assert c.get("/api/hosts/pi").json()["connection"]["connected"] is False


def test_a_failed_check_keeps_the_host_connected_and_says_why(c):
    add(c)
    c.guest.check = Result(255, "", "proxer@192.168.1.60: Permission denied (publickey).")
    out = c.post("/api/hosts/pi/check").json()["connection"]
    assert not out["connected"] and "bootstrap package" in out["error"]
    c.guest.check = Result(0, FACTS, "")
    c.post("/api/hosts/pi/check")
    c.guest.check = Result(255, "", "Host key verification failed.")
    out = c.post("/api/hosts/pi/check").json()["connection"]
    assert out["connected"] and not out["ok"] and "host key" in out["error"] and out["facts"]["cpus"] == 4
    assert c.post("/api/hosts/pi/forget-key", json={}).status_code == 400
    assert c.post("/api/hosts/pi/forget-key", json={"confirm": True}).json()["connection"]["connected"] is False


def test_no_proxmox_actions_on_a_host(c):
    add(c)
    c.post("/api/hosts/pi/check")
    for action, opts in (("apply", {}), ("destroy", {}), ("power", {"action": "reboot"})):
        got = run(c, action, "pi", **opts)
        assert got["status"] == "failed" and any("physical host" in x for x in got["log"]), got["log"]


def test_host_scopes_dns_and_rollout(c):
    from proxer.engine.dns import desired_records
    from proxer.integrations.dns import DnsConfig
    from proxer.models import HostScope
    from proxer.pipelines import resolve_hosts

    add(c, tags=["edge"])
    add(c, name="nas", address="nas.lan", enabled=False)
    ms = c.main.store.list_machines()
    assert resolve_hosts(HostScope(tags=["edge"]), ms) == ["pi"]
    prev = c.post("/api/job-defs/preview-hosts", json={"all": True}).json()
    assert prev == {"hosts": ["nas", "pi"], "unknown": [], "not_started": ["nas"], "not_connected": ["nas", "pi"]}
    cfg = DnsConfig(zone="lab.test", machines={"enabled": True, "hosts": {"all": True}})
    wanted, notes = desired_records(cfg, ms, c.main.engine.address)
    assert [(w.record.name, w.record.value) for w in wanted] == [("pi.lab.test", "192.168.1.60")]
    assert notes[0]["vm"] == "nas"
    guests = {g["vm"]: g for g in c.get("/api/rollout").json()["guests"]["vms"]}
    assert guests["pi"]["kind"] == "host" and not guests["pi"]["runs"] and "not connected" in guests["pi"]["reason"]


def test_guest_agent_module_does_nothing_on_a_host(c):
    add(c, modules=[{"id": "qemu-guest-agent"}])
    text = c.post("/api/hosts/pi/preview", json=c.get("/api/hosts/pi").json()["host"]).json()
    assert "hosts/pi.yaml" in text
    from proxer.engine.modules import build_step, make_env, resolve_inputs, vm_context

    mod = c.main.store.modules()["qemu-guest-agent"]
    for m, has in ((Host(name="pi", address="10.0.0.1"), False), (c.main.VM(name="web"), True)):
        ctx = {"inputs": resolve_inputs(mod, {}, {}), "vm": vm_context(m, None), "facts": {}}
        jinja = make_env(None)
        assert all(bool(jinja.compile_expression(s["when"])(**ctx)) is has for s in mod.steps)
        assert build_step(mod.steps[0], jinja, ctx, Path(".")).p("name") == "qemu-guest-agent"


# --- bootstrap package ---------------------------------------------------------------------------
def test_bootstrap_download(c):
    add(c, user="admin", ssh_port=2222)
    r = c.get("/api/hosts/pi/bootstrap")
    assert r.status_code == 200 and "proxer-bootstrap-pi.tar.gz" in r.headers["content-disposition"]
    with tarfile.open(fileobj=io.BytesIO(r.content)) as t:
        text = t.extractfile("proxer-bootstrap-pi/bootstrap.sh").read().decode()
    assert "HOST_USER='admin'" in text and "AAAAPROXERKEY" in text
    (c.tmp / "etc/ssh/id_ed25519.pub").unlink()
    assert c.get("/api/hosts/pi/bootstrap").status_code == 503


def test_bootstrap_archive_content():
    from proxer.engine.hosts import bootstrap_archive

    with tarfile.open(fileobj=io.BytesIO(bootstrap_archive(Host(name="pi", address="10.0.0.1", ssh_port=2222),
                                                           KEY))) as t:
        assert [(m.name, oct(m.mode)) for m in t.getmembers()] == [
            ("proxer-bootstrap-pi/bootstrap.sh", "0o755"), ("proxer-bootstrap-pi/README.txt", "0o644")]
        text = t.extractfile("proxer-bootstrap-pi/bootstrap.sh").read().decode()
    assert f"PROXER_KEY='{KEY}'" in text and "HOST_PORT='2222'" in text and "PRIVATE" not in text
    with pytest.raises(Exception, match="public key"):
        bootstrap_script(Host(name="pi", address="10.0.0.1"), "ssh-ed25519 AAAA'; rm -rf / #")


@pytest.fixture
def boot(tmp_path):
    """Runs the generated script against a directory instead of a machine."""
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    (root / "etc/os-release").write_text('ID=debian\nVERSION_ID="13"\nPRETTY_NAME="Debian 13"\n')
    script = tmp_path / "bootstrap.sh"
    script.write_text(bootstrap_script(Host(name="pi", address="10.0.0.1"), KEY))

    def go(*args, arch="arm64"):
        return subprocess.run(["bash", str(script), *args], capture_output=True, text=True,
                              env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "PROXER_BOOTSTRAP_ROOT": str(root),
                                   "PROXER_BOOTSTRAP_ARCH": arch})
    go.root = root
    return go


def test_bootstrap_apply_twice_check_and_remove(boot):
    keys, sudoers = boot.root / "home/proxer/.ssh/authorized_keys", boot.root / "etc/sudoers.d/90-proxer-proxer"
    r = boot("--check")
    assert r.returncode == 0 and "would: create the user" in r.stdout and not keys.exists(), r.stdout + r.stderr
    for _ in range(2):
        r = boot()
        assert r.returncode == 0, r.stdout + r.stderr
        assert keys.read_text() == KEY + "\n" and "NOPASSWD: ALL" in sudoers.read_text()
    assert oct(keys.stat().st_mode)[-3:] == "600" and oct(sudoers.stat().st_mode)[-3:] == "440"
    r = boot("--remove")
    assert r.returncode == 0 and not sudoers.exists() and KEY not in keys.read_text(), r.stdout + r.stderr
    assert "removed the user" in r.stdout


def test_bootstrap_keeps_other_keys_and_an_existing_user(boot):
    ssh = boot.root / "home/proxer/.ssh"
    ssh.mkdir(parents=True)
    (ssh / "authorized_keys").write_text("ssh-ed25519 OTHER me@laptop")  # no newline at the end
    assert boot().returncode == 0
    assert (ssh / "authorized_keys").read_text() == f"ssh-ed25519 OTHER me@laptop\n{KEY}\n"
    r = boot("--remove")
    assert (ssh / "authorized_keys").read_text() == "ssh-ed25519 OTHER me@laptop\n" and "existed before" in r.stdout


def test_bootstrap_refuses_unsupported_systems(boot):
    r = boot(arch="riscv64")
    assert r.returncode == 1 and "riscv64 is not supported" in r.stderr and not (boot.root / "home").exists()
    (boot.root / "etc/os-release").write_text("ID=fedora\nVERSION_ID=43\nPRETTY_NAME='Fedora 43'\n")
    assert boot().returncode == 1
    assert boot("--force").returncode == 0


def test_script_template_and_texts():
    assert SCRIPT.exists() and support_note("debian", "13", "arm64") is None
    assert "not supported" in support_note("fedora", "43", "amd64")
    h = Host(name="pi", address="10.0.0.1")
    assert "sudo" in explain("sudo: a password is required", h) and explain("", h) == "no answer"


def test_the_connection_check_logs_in_anew(tmp_path, monkeypatch):
    """A shared connection that is still open would hide a changed host key or a removed login."""
    from proxer.engine import ssh
    from proxer.engine.hosts import check_connection
    from proxer.models import Host

    conn = ssh.SSHConnection("192.168.1.60", "proxer", tmp_path / "k", tmp_path / "kh", tmp_path, alias="pi-0")
    conn.control_path().touch()
    calls = []
    monkeypatch.setattr(ssh.subprocess, "run", lambda argv, **kw: calls.append(argv))
    monkeypatch.setattr(conn, "run", lambda script, timeout=0: calls.append("login") or ssh.Result(255, "", "refused"))
    assert not check_connection(conn, Host(name="pi", address="192.168.1.60"))["ok"]
    assert calls[0][:3] == ["ssh", "-O", "stop"] and calls[1:] == ["login"]
    assert not conn.control_path().exists()
