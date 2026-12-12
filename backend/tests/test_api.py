import importlib
import subprocess

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PROXER_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("PROXER_SECRETS", str(tmp_path / "secrets.env"))
    monkeypatch.setenv("PROXER_CONFIG_DIR", str(tmp_path / "etc"))
    from proxer import config, main
    importlib.reload(config)
    importlib.reload(main)
    main.auth.set_password("correct horse")
    with TestClient(main.app) as c:
        assert c.post("/api/auth/login", json={"password": "correct horse"}).status_code == 200
        c.ws = tmp_path / "ws"
        yield c


VM = {
    "name": "web01", "cores": 4, "memory_mb": 4096, "tags": ["web"],
    "network": {"mode": "static", "address": "192.168.1.50/24", "gateway": "192.168.1.1"},
    "apps": [{"id": "docker"}, {"id": "postgresql", "vars": {"db_password": "s3cret", "db_name": "shop"}}],
}


def git(ws, *args):
    return subprocess.run(["git", *args], cwd=ws, capture_output=True, text=True, check=True).stdout


def test_create_vm_renders_iac_and_commits(client):
    r = client.put("/api/vms/web01", json=VM)
    assert r.status_code == 200, r.text
    assert r.json()["address"] == "192.168.1.50"
    assert r.json()["secrets_set"] == ["postgresql_db_password"]

    tf = (client.ws / "terraform/vm_web01.tf").read_text()
    assert 'resource "proxmox_virtual_environment_vm" "web01"' in tf
    assert "cores = 4" in tf and 'address = "192.168.1.50/24"' in tf

    hv = (client.ws / "ansible/host_vars/web01.yml").read_text()
    assert "postgresql_db_name: shop" in hv and "s3cret" not in hv
    assert "s3cret" in (client.ws / "ansible/host_vars/web01/secrets.yml").read_text()
    assert "s3cret" not in (client.ws / "vms/web01.yaml").read_text()
    assert (client.ws / "ansible/roles/docker/tasks/main.yml").exists()
    assert "192.168.1.50" in (client.ws / "ansible/inventory.yml").read_text()

    assert "add vm web01" in git(client.ws, "log", "--oneline")
    tracked = git(client.ws, "ls-files")
    assert "secrets.yml" not in tracked and "vms/web01.yaml" in tracked
    assert git(client.ws, "status", "--porcelain") == ""


def test_delete_vm_removes_generated_files(client):
    client.put("/api/vms/web01", json=VM)
    assert client.delete("/api/vms/web01").status_code == 200
    assert not (client.ws / "terraform/vm_web01.tf").exists()
    assert not (client.ws / "ansible/roles/docker").exists()
    assert not (client.ws / "ansible/host_vars/web01").exists()


def test_validation(client):
    bad = {**VM, "name": "Web_01"}
    assert client.put("/api/vms/Web_01", json=bad).status_code == 422
    static_no_ip = {**VM, "network": {"mode": "static"}}
    assert client.put("/api/vms/web01", json=static_no_ip).status_code == 422
    assert client.put("/api/vms/web01", json={**VM, "template": "nope"}).status_code == 422


def test_preview_and_files(client):
    r = client.post("/api/preview", json={"name": "db01"})
    assert r.status_code == 200 and "terraform/vm_db01.tf" in r.json()
    assert not (client.ws / "terraform/vm_db01.tf").exists()  # preview does not write
    files = client.get("/api/files").json()
    assert "terraform/versions.tf" in files and "proxer.yaml" in files
    assert client.get("/api/files/content", params={"path": "../../etc/passwd"}).status_code == 404


def test_catalog_and_jobs(client):
    ids = [a["id"] for a in client.get("/api/catalog").json()]
    assert {"base", "docker", "nginx", "postgresql", "node-exporter"} <= set(ids)
    job = client.post("/api/jobs", json={"action": "plan"}).json()
    import time
    for _ in range(50):
        j = client.get(f"/api/jobs/{job['id']}").json()
        if j["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.1)
    assert j["status"] in ("succeeded", "failed")  # fails cleanly when terraform is missing
