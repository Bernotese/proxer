import importlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

TOKEN = "proxer@pve!proxer=00000000-1111-2222-3333-444444444444"

RESOURCES = [
    {
        "id": "qemu/101",
        "type": "qemu",
        "vmid": 101,
        "name": "web01",
        "tags": "proxer",
        "node": "pve",
        "status": "running",
        "uptime": 3600,
        "cpu": 0.25,
        "maxcpu": 4,
        "mem": 1073741824,
        "maxmem": 4294967296,
        "maxdisk": 34359738368,
        "netin": 1000,
        "netout": 2000,
        "template": 0,
    },
    {
        "id": "qemu/102",
        "type": "qemu",
        "vmid": 102,
        "name": "db01",
        "tags": "prod;proxer",
        "node": "pve2",
        "status": "stopped",
        "uptime": 0,
        "cpu": 0,
        "maxcpu": 2,
        "mem": 0,
        "maxmem": 2147483648,
        "template": 0,
    },
    {
        "id": "qemu/9000",
        "type": "qemu",
        "vmid": 9000,
        "name": "debian-12",
        "node": "pve",
        "status": "stopped",
        "template": 1,
    },
    {
        "id": "lxc/200",
        "type": "lxc",
        "vmid": 200,
        "name": "proxer",
        "node": "pve",
        "status": "running",
    },
]

AGENT = {
    "result": [
        {
            "name": "lo",
            "ip-addresses": [{"ip-address-type": "ipv4", "ip-address": "127.0.0.1"}],
        },
        {
            "name": "eth0",
            "ip-addresses": [
                {"ip-address-type": "ipv4", "ip-address": "192.168.1.77"},
                {"ip-address-type": "ipv6", "ip-address": "fe80::1"},
            ],
        },
    ]
}


class FakeProxmox:
    def __init__(self):
        self.calls: list[str] = []
        self.status_code = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        if request.headers.get("authorization") != f"PVEAPIToken={TOKEN}":
            return httpx.Response(401)
        if self.status_code != 200:
            return httpx.Response(self.status_code)
        path = request.url.path
        if path == "/api2/json/cluster/resources":
            assert request.url.params["type"] == "vm"
            return httpx.Response(200, json={"data": RESOURCES})
        if path == "/api2/json/nodes/pve/qemu/101/agent/network-get-interfaces":
            return httpx.Response(200, json={"data": AGENT})
        if path == "/api2/json/version":
            return httpx.Response(
                200, json={"data": {"version": "9.1.2", "release": "9.1"}}
            )
        return httpx.Response(500)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("PROXMOX_VE_API_TOKEN", raising=False)
    monkeypatch.setenv("PROXER_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("PROXER_SECRETS", str(tmp_path / "secrets.env"))
    monkeypatch.setenv("PROXER_CONFIG_DIR", str(tmp_path / "etc"))
    from proxer import config, main

    importlib.reload(config)
    importlib.reload(main)
    main.auth.set_password("correct horse")
    fake = FakeProxmox()
    main.status.transport = httpx.MockTransport(fake)
    with TestClient(main.app) as c:
        assert c.post("/api/auth/login", json={"password": "correct horse"}).status_code == 200
        c.put("/api/vms/web01", json={"name": "web01"})
        c.put("/api/vms/db01", json={"name": "db01", "vmid": 102})
        c.put("/api/vms/app01", json={"name": "app01"})
        yield c, fake, tmp_path, main


def with_token(tmp_path):
    (tmp_path / "secrets.env").write_text(f'PROXMOX_VE_API_TOKEN="{TOKEN}"\n')


def test_no_token_is_reported_not_raised(env):
    c, fake, _, _ = env
    r = c.get("/api/status").json()
    assert (
        r["configured"] is False
        and r["ok"] is False
        and "PROXMOX_VE_API_TOKEN" in r["error"]
    )
    assert fake.calls == []


def test_status_matches_spec_by_name_and_vmid(env):
    c, fake, tmp_path, _ = env
    with_token(tmp_path)
    r = c.get("/api/status").json()
    assert r["ok"] is True, r
    web = r["vms"]["web01"]
    assert web["found"] and web["status"] == "running" and web["vmid"] == 101
    assert web["cpu"] == 0.25 and web["cpus"] == 4 and web["mem"] == 1073741824
    assert web["ipv4"] == ["192.168.1.77"]  # loopback and IPv6 link-local filtered
    db = r["vms"]["db01"]
    assert (
        db["found"]
        and db["status"] == "stopped"
        and db["node"] == "pve2"
        and db["ipv4"] == []
    )
    assert r["vms"]["app01"] == {**r["vms"]["app01"], "found": False}
    # the agent is only asked for running VMs
    assert not any("/102/agent" in p for p in fake.calls)


def test_vmid_from_outputs_wins_over_name(env):
    c, _, tmp_path, main = env
    with_token(tmp_path)
    # app01 was created as VM 102 (recorded in outputs.json); Proxmox lists it under another name.
    (tmp_path / "ws/.proxer/outputs.json").write_text(
        json.dumps({"app01": {"vm_id": 102, "ipv4": None}})
    )
    main.status.clear()
    r = c.get("/api/status").json()
    assert r["vms"]["app01"]["found"] and r["vms"]["app01"]["vmid"] == 102


def test_explicit_vmid_does_not_fall_back_to_name(env):
    c, _, tmp_path, _ = env
    with_token(tmp_path)
    c.put("/api/vms/web01", json={"name": "web01", "vmid": 555})
    assert c.get("/api/status").json()["vms"]["web01"]["found"] is False


def test_single_vm_status_and_cache(env):
    c, fake, tmp_path, _ = env
    with_token(tmp_path)
    r = c.get("/api/vms/web01/status").json()
    assert list(r["vms"]) == ["web01"] and r["vms"]["web01"]["status"] == "running"
    n = len(fake.calls)
    c.get("/api/status")
    c.get("/api/vms/web01/status")
    assert len(fake.calls) == n  # served from cache within the TTL
    assert c.get("/api/vms/nope/status").status_code == 404


def test_errors_are_reported(env):
    c, fake, tmp_path, _ = env
    (tmp_path / "secrets.env").write_text("PROXMOX_VE_API_TOKEN=wrong@pve!x=y\n")
    r = c.get("/api/status").json()
    assert r["configured"] and not r["ok"] and "401" in r["error"]
    with_token(tmp_path)
    fake.status_code = 403
    assert "VM.Audit" in c.get("/api/status").json()["error"]


def test_connection_check(env):
    c, _, tmp_path, _ = env
    assert c.get("/api/proxmox/check").json()["ok"] is False
    with_token(tmp_path)
    assert c.get("/api/proxmox/check").json() == {
        "ok": True,
        "version": "9.1.2",
        "release": "9.1",
    }


def test_unreachable_endpoint(env):
    c, _, tmp_path, main = env
    with_token(tmp_path)

    def boom(request):
        raise httpx.ConnectError("connection refused", request=request)

    main.status.transport = httpx.MockTransport(boom)
    r = c.get("/api/status").json()
    assert not r["ok"] and "cannot reach Proxmox" in r["error"]
