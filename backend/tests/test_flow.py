"""End-to-end flow with stand-ins for terraform and ansible: click a VM together, deploy it,
see the DHCP address land in the inventory, configure it, destroy everything, back up, restore."""
import importlib
import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FAKE_TERRAFORM = r'''#!PYTHON
import glob, json, os, re, sys
cmd = sys.argv[1]
log = os.environ["FAKE_LOG"]
open(log, "a").write("terraform " + " ".join(sys.argv[1:]) + "\n")
if cmd == "init":
    os.makedirs(".terraform/providers", exist_ok=True)
elif cmd == "apply":
    names = sorted(re.search(r"vm_(.+)\.tf$", p).group(1) for p in glob.glob("vm_*.tf"))
    json.dump({"version": 4, "serial": len(names), "vms": names}, open("terraform.tfstate", "w"))
    print(f"Apply complete! Resources: {len(names)} added, 0 changed, 0 destroyed.")
elif cmd == "destroy":
    json.dump({"version": 4, "serial": 99, "vms": []}, open("terraform.tfstate", "w"))
    print("Destroy complete!")
elif cmd == "output":
    names = json.load(open("terraform.tfstate"))["vms"]
    vms = {n: {"vm_id": 100 + i, "ipv4": f"10.0.0.{10 + i}"} for i, n in enumerate(names)}
    print(json.dumps({"vms": {"value": vms}}))
'''

FAKE_ANSIBLE = r'''#!PYTHON
import os, sys
open(os.environ["FAKE_LOG"], "a").write(os.path.basename(sys.argv[0]) + " " + " ".join(sys.argv[1:]) + "\n")
if os.path.basename(sys.argv[0]) == "ansible-galaxy":
    print("ERROR! Galaxy is unreachable")
    sys.exit(1)
print(open("inventory.yml").read())
'''


def _tool(bin_dir: Path, name: str, body: str) -> None:
    p = bin_dir / name
    p.write_text(body.replace("PYTHON", sys.executable, 1))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def env(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _tool(bin_dir, "terraform", FAKE_TERRAFORM)
    for n in ("ansible-playbook", "ansible-galaxy"):
        _tool(bin_dir, n, FAKE_ANSIBLE)
    etc = tmp_path / "etc"
    (etc / "ssh").mkdir(parents=True)
    (etc / "ssh" / "id_ed25519").write_text("private")
    (etc / "ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAAPROXERKEY proxer@ct\n")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "calls.log"))
    monkeypatch.setenv("PROXER_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("PROXER_SECRETS", str(tmp_path / "secrets.env"))
    monkeypatch.setenv("PROXER_CONFIG_DIR", str(etc))
    monkeypatch.delenv("PROXER_SSH_KEY", raising=False)
    monkeypatch.setenv("PROXER_AUTH", "off")
    from proxer import config, main
    importlib.reload(config)
    importlib.reload(main)
    with TestClient(main.app) as c:
        yield c, tmp_path, main


def run(c, action: str) -> dict:
    job = c.post("/api/jobs", json={"action": action}).json()
    for _ in range(200):
        j = c.get(f"/api/jobs/{job['id']}").json()
        if j["status"] in ("succeeded", "failed"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_full_flow(env):
    c, tmp, main = env
    ws = tmp / "ws"
    vm = {"name": "web01", "ssh_keys": ["ssh-ed25519 AAAAMYKEY me@laptop"], "apps": [{"id": "base"}]}
    assert c.put("/api/vms/web01", json=vm).status_code == 200

    tf = (ws / "terraform" / "vm_web01.tf").read_text()
    assert "AAAAMYKEY" in tf and "AAAAPROXERKEY" in tf, "Proxer's own key must always reach the VM"
    assert "cloud-init status --wait" in (ws / "ansible" / "site.yml").read_text()

    j = run(c, "deploy")
    assert j["status"] == "succeeded", "\n".join(j["log"])
    log = "\n".join(j["log"])
    assert "Could not update the Ansible collections" in log  # Galaxy down is not fatal
    assert "10.0.0.10" in log  # the playbook saw the address from terraform output
    assert c.get("/api/vms/web01").json()["address"] == "10.0.0.10"
    assert "ansible_host: 10.0.0.10" in (ws / "ansible" / "inventory.yml").read_text()

    # second apply backs up the state first
    j = run(c, "apply")
    assert j["status"] == "succeeded"
    backups = list((ws / ".proxer" / "state-backups").glob("terraform.tfstate.*"))
    assert len(backups) == 1 and json.loads(backups[0].read_text())["vms"] == ["web01"]

    j = run(c, "destroy")
    assert j["status"] == "succeeded", "\n".join(j["log"])
    assert c.get("/api/vms/web01").json()["address"] is None
    assert "ansible_host" not in (ws / "ansible" / "inventory.yml").read_text()
    subjects = [h["subject"] for h in c.get("/api/history").json()]
    assert "proxer: update inventory after apply" in subjects
    assert "proxer: clear inventory after destroy" in subjects

    calls = (tmp / "calls.log").read_text()
    assert "terraform apply -no-color -auto-approve" in calls
    assert "ansible-playbook site.yml" in calls

    # job logs survive a restart
    ids = {x["id"] for x in c.get("/api/jobs").json()}
    main.runner.jobs.clear()
    main.runner.load()
    assert {x["id"] for x in c.get("/api/jobs").json()} == ids


def test_interrupted_job_is_marked_failed(env):
    c, tmp, main = env
    d = tmp / "ws" / ".proxer" / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    (d / "abc.json").write_text(json.dumps({"id": "abc", "action": "apply", "status": "running",
                                            "created": 1.0, "finished": None, "lines": 1, "log": ["$ x"]}))
    main.runner.jobs.clear()
    main.runner.load()
    j = c.get("/api/jobs/abc").json()
    assert j["status"] == "failed" and "interrupted" in j["log"][-1]
    assert c.post("/api/jobs", json={"action": "plan"}).status_code == 200  # not stuck as busy


def test_missing_tool_fails_cleanly(env, monkeypatch):
    c, tmp, _ = env
    monkeypatch.setenv("PATH", "/nonexistent")
    j = run(c, "plan")
    assert j["status"] == "failed" and "'terraform' is not installed" in j["log"][-1]


def test_validation(env):
    c, _, _ = env
    bad = {"name": "a", "network": {"mode": "static", "address": "10.0.0.5"}}
    assert c.put("/api/vms/a", json=bad).status_code == 422
    bad["network"] = {"mode": "static", "address": "10.0.0.5/24", "gateway": "nope"}
    assert c.put("/api/vms/a", json=bad).status_code == 422
    ok = {"name": "a", "vmid": 200, "network": {"mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"}}
    assert c.put("/api/vms/a", json=ok).status_code == 200
    r = c.put("/api/vms/b", json={"name": "b", "vmid": 200})
    assert r.status_code == 422 and "already used by a" in r.json()["detail"]
    r = c.put("/api/vms/b", json={"name": "b", "network": {"mode": "static", "address": "10.0.0.5/16"}})
    assert r.status_code == 422 and "already used by a" in r.json()["detail"]


def test_doctor_without_token(env):
    c, _, _ = env
    checks = {x["id"]: x for x in c.get("/api/doctor").json()}
    assert checks["terraform"]["ok"] and checks["ansible"]["ok"] and checks["ssh_key"]["ok"]
    assert not checks["token"]["ok"] and "api" not in checks


def test_backup_and_restore(env, tmp_path):
    c, tmp, _ = env
    from proxer.backup import create_backup, restore_backup
    ws, etc = tmp / "ws", tmp / "etc"
    c.put("/api/vms/web01", json={"name": "web01"})
    (ws / "terraform" / "terraform.tfstate").write_text('{"serial": 7}')
    (ws / "terraform" / ".terraform").mkdir(exist_ok=True)
    (ws / "terraform" / ".terraform" / "big-provider").write_text("x" * 1000)
    (etc / "secrets.env").write_text("PROXMOX_VE_API_TOKEN=a@pve!b=c\n")
    (etc / "proxer.env").write_text("managed by installer")
    out = create_backup(ws, etc, tmp / "backups", keep=14)
    assert oct(out.stat().st_mode & 0o777) == "0o600"

    ws2, etc2 = tmp / "restore" / "ws", tmp / "restore" / "etc"
    restore_backup(out, ws2, etc2)
    assert (ws2 / "terraform" / "terraform.tfstate").read_text() == '{"serial": 7}'
    assert (ws2 / "vms" / "web01.yaml").exists() and (ws2 / ".git").is_dir()
    assert not (ws2 / "terraform" / ".terraform").exists()
    assert (etc2 / "secrets.env").exists() and (etc2 / "ssh" / "id_ed25519").exists()
    assert not (etc2 / "proxer.env").exists()
    with pytest.raises(FileExistsError):
        restore_backup(out, ws2, etc2)


def test_doctor_against_proxmox(env):
    import httpx
    c, tmp, main = env
    (tmp / "secrets.env").write_text("PROXMOX_VE_API_TOKEN=a@pve!b=c\n")

    def fake(req: httpx.Request) -> httpx.Response:
        p = req.url.path.removeprefix("/api2/json")
        data = {
            "/version": {"version": "9.1.2"},
            "/nodes": [{"node": "pve"}],
            "/nodes/pve/storage": [{"storage": "local-lvm", "content": "images,rootdir"}],
            "/nodes/pve/network": [{"iface": "vmbr0"}],
            "/cluster/resources": [{"vmid": 9000, "name": "debian-12", "node": "pve", "template": 1},
                                   {"vmid": 9001, "name": "ubuntu", "node": "pve", "template": 0}],
        }.get(p)
        return httpx.Response(200, json={"data": data}) if data is not None else httpx.Response(500)

    main.status.transport = httpx.MockTransport(fake)
    checks = {x["id"]: x for x in c.get("/api/doctor").json()}
    for k in ("token", "api", "node", "storage", "bridge", "template:debian-12"):
        assert checks[k]["ok"], checks[k]
    assert not checks["template:ubuntu-24.04"]["ok"] and "not a template" in checks["template:ubuntu-24.04"]["detail"]
