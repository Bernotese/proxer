"""The HTTP API end to end, with the fake Proxmox VE 9 and a fake guest behind SSH."""
import importlib
import json
import shutil
import subprocess
import time

import pytest
import yaml
from fakepve import FakePVE
from fastapi.testclient import TestClient

from proxer.engine.ssh import Result

PW = "correct horse"


class FakeGuest:
    """Looks like a fresh Ubuntu 24.04 guest: nothing installed, every command succeeds."""

    def __init__(self, host):
        self.host = host
        self.scripts: list[str] = []

    def run(self, script, timeout=900):
        self.scripts.append(script)
        if "/etc/os-release" in script:
            return Result(0, "ubuntu\n24.04\nnoble\namd64\nweb01\n2\n2048\n", "")
        return Result(0, "", "")


@pytest.fixture
def env(tmp_path, monkeypatch):
    etc = tmp_path / "etc"
    (etc / "ssh").mkdir(parents=True)
    (etc / "ssh" / "id_ed25519").write_text("private")
    (etc / "ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAAPROXERKEY proxer@ct\n")
    (tmp_path / "secrets.env").write_text("PROXMOX_VE_API_TOKEN=proxer@pve!proxer=abc\n")
    monkeypatch.setenv("PROXER_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("PROXER_SECRETS", str(tmp_path / "secrets.env"))
    monkeypatch.setenv("PROXER_CONFIG_DIR", str(etc))
    monkeypatch.delenv("PROXER_SSH_KEY", raising=False)
    monkeypatch.delenv("PROXER_AUTH", raising=False)
    from proxer import config, main
    importlib.reload(config)
    importlib.reload(main)
    pve = FakePVE()
    pve.add_image_template()
    main.status.transport = pve.transport()
    guests: dict[str, FakeGuest] = {}

    def connect(vm, host):
        guests[vm.name] = FakeGuest(host)
        return guests[vm.name]

    main.engine.connect = connect
    main.scheduler.tick = 3600
    main.auth.set_password(PW)
    with TestClient(main.app) as c:
        st = main.store.load_settings()
        st.storage_mount = str(tmp_path / "mnt")
        main.store.save_settings(st)
        assert c.post("/api/auth/login", json={"password": PW}).status_code == 200
        c.ws, c.pve, c.main, c.guests, c.tmp = tmp_path / "ws", pve, main, guests, tmp_path
        c.session = c.cookies.get("proxer_session")
        yield c


def run(c, act, target=None, **options):
    r = c.post("/api/jobs", json={"action": act, "target": target, "options": options})
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    for _ in range(400):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("succeeded", "failed"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def git(ws, *args):
    return subprocess.run(["git", *args], cwd=ws, capture_output=True, text=True, check=True).stdout


WEB = {"name": "web01", "cores": 2, "tags": ["web"],
       "modules": [{"id": "timezone"}, {"id": "postgresql", "inputs": {"db_password": "s3cret", "db_name": "shop"}}]}


def test_workspace_layout(env):
    ws = env.ws
    assert (ws / "proxer.yaml").exists() and not (ws / "schedules.yaml").exists()
    assert {p.stem for p in (ws / "images").glob("*.yaml")} == {"ubuntu-26.04", "ubuntu-24.04", "ubuntu-22.04",
                                                                 "debian-12", "debian-13"}
    assert (ws / "baseline.yaml").exists()
    assert ".proxer/" in (ws / ".gitignore").read_text()


def test_vm_crud_and_secrets(env):
    c = env
    r = c.put("/api/vms/web01", json=WEB)
    assert r.status_code == 200, r.text
    assert r.json()["secrets_set"] == ["postgresql/db_password", "postgresql_db_password"]
    spec = (c.ws / "vms" / "web01.yaml").read_text()
    assert "s3cret" not in spec and "shop" in spec and "image: ubuntu-24.04" in spec
    assert c.main.vault.get("inputs/web01/postgresql/db_password") == "s3cret"
    assert b"s3cret" not in (c.ws / ".proxer" / "vault.enc").read_bytes()
    assert not (c.ws / ".proxer" / "secrets.yml").exists()
    assert "proxer: add vm web01" in git(c.ws, "log", "--oneline")
    assert "s3cret" not in git(c.ws, "log", "-p")

    # saving again without the password keeps it
    r = c.put("/api/vms/web01", json={**WEB, "modules": [{"id": "postgresql", "inputs": {"db_password": ""}}]})
    assert r.json()["secrets_set"] == ["postgresql/db_password", "postgresql_db_password"]

    assert c.put("/api/vms/x", json={"name": "x", "image": "nope"}).status_code == 422
    assert c.put("/api/vms/x", json={"name": "x", "modules": [{"id": "nope"}]}).status_code == 422
    assert c.put("/api/vms/x", json={"name": "y"}).status_code == 400
    assert c.put("/api/vms/x", json={"name": "x", "tags": ["Bad Tag!"]}).status_code == 422
    assert c.delete("/api/vms/web01").json()["ok"]
    assert c.get("/api/vms/web01").status_code == 404
    assert not c.main.vault.list("inputs/web01/")


def test_create_vm_refuses_to_overwrite(env):
    c = env
    r = c.post("/api/vms", json={"name": "new01"})
    assert r.status_code == 201, r.text
    assert c.post("/api/vms", json={"name": "new01", "cores": 8}).status_code == 409
    assert c.get("/api/vms/new01").json()["vm"]["cores"] == 2


def test_vm_networks_validation_and_legacy_file(env):
    c = env
    two = {"name": "r1", "networks": [{"mode": "static", "address": "10.0.0.2/24", "gateway": "10.0.0.1"},
                                      {"bridge": "vmbr1", "mode": "static", "address": "10.10.0.1/24"}]}
    assert c.put("/api/vms/r1", json=two).status_code == 200
    spec = yaml.safe_load((c.ws / "vms" / "r1.yaml").read_text())
    assert len(spec["networks"]) == 2 and "network" not in spec
    clash = {"name": "r2", "networks": [{}, {"mode": "static", "address": "10.10.0.1/24"}]}
    r = c.put("/api/vms/r2", json=clash)
    assert r.status_code == 422 and "already used by r1" in r.text
    assert c.put("/api/vms/r2", json={"name": "r2", "networks": [{}, {"mode": "static"}]}).status_code == 422
    same = {"name": "r3", "networks": [{"mode": "static", "address": "10.9.0.1/24"},
                                       {"mode": "static", "address": "10.9.0.1/16"}]}
    assert c.put("/api/vms/r3", json=same).status_code == 422
    (c.ws / "vms" / "old1.yaml").write_text(yaml.safe_dump({"name": "old1", "network": {"bridge": "vmbr1"}}))
    vm = c.get("/api/vms/old1").json()["vm"]
    assert vm["networks"][0]["bridge"] == "vmbr1" and vm["ssh_port"] == 22
    prev = c.post("/api/preview", json=two).json()
    assert "net1" in prev["proxmox (desired)"] and "ipconfig1" in prev["proxmox (desired)"]


def test_preview_and_modules(env):
    c = env
    p = c.post("/api/preview", json=WEB).json()
    assert "s3cret" not in p["vms/web01.yaml"] and "shop" in p["vms/web01.yaml"]
    assert 'cores: 2' in p["proxmox (desired)"]
    assert "Timezone (timezone)" in p["modules (run order)"] and "PostgreSQL" in p["modules (run order)"]
    assert "(skipped: when)" in p["modules (run order)"]  # listen_all is off
    mods = {m["id"]: m for m in c.get("/api/modules").json()}
    assert mods["nginx"]["inputs"]["server_name"]["default"] == "_" and mods["nginx"]["steps"]
    one = c.get("/api/modules/nginx").json()
    assert "templates/site.conf.j2" in one["files"] and "id: nginx" in one["yaml"]
    assert c.get("/api/modules/nope").status_code == 404


def test_deploy_drift_adopt(env):
    c = env
    assert c.put("/api/vms/web01", json=WEB).status_code == 200
    plan = c.get("/api/plan").json()
    assert plan["summary"] == {"create": 1}

    j = run(c, "deploy")
    assert j["status"] == "succeeded", "\n".join(j["log"])
    assert c.get("/api/vms/web01").json()["vm"]["vmid"] == 100
    assert c.get("/api/vms/web01").json()["address"] == "10.0.0.100"
    assert "proxer: web01 is VM 100" in git(c.ws, "log", "--oneline")
    guest = c.guests["web01"]
    assert guest.host == "10.0.0.100"
    assert any("apt-get $APT_OPTS install" in s for s in guest.scripts)
    types = {e["type"] for e in j["events"]}
    assert {"plan", "change", "task"} <= types
    assert any(e["type"] == "change" and e.get("kind") == "create" for e in j["events"])

    assert c.get("/api/plan").json()["changes"] == []
    c.pve.vms[100]["config"]["cores"] = "6"
    j = run(c, "drift")
    assert j["status"] == "succeeded", j["log"]
    d = c.get("/api/drift").json()
    assert [(i["vm"], i["field"], i["current"], i["desired"]) for i in d["items"]] == [("web01", "cores", 6, 2)]
    assert c.get("/api/vms").json()[0]["drift"] == 1

    assert c.post("/api/drift/adopt", json={"vm": "web01", "field": "cores"}).status_code == 422  # no expected
    # Proxmox changed again after the user looked: nothing is adopted, the answer says what it is now
    c.pve.vms[100]["config"]["cores"] = "8"
    r = c.post("/api/drift/adopt", json={"vm": "web01", "field": "cores", "expected": 6})
    assert r.status_code == 409 and r.json()["current"] == 8 and r.json()["drifted"] is True
    assert c.get("/api/vms/web01").json()["vm"]["cores"] == 2
    c.pve.vms[100]["config"]["cores"] = "6"
    r = c.post("/api/drift/adopt", json={"vm": "web01", "field": "cores", "expected": 6})
    assert r.status_code == 200 and r.json()["vm"]["cores"] == 6 and r.json()["drift"] == 0
    assert "adopt cores of web01" in git(c.ws, "log", "--oneline")
    r = c.post("/api/drift/adopt", json={"vm": "web01", "field": "cores", "expected": 6})
    assert r.status_code == 409 and r.json()["drifted"] is False and r.json()["current"] == 6

    # revert instead: drift again, then apply the spec
    c.pve.vms[100]["config"]["memory"] = "512"
    run(c, "drift")
    assert run(c, "apply")["status"] == "succeeded"
    assert c.pve.vms[100]["config"]["memory"] == "2048"

    # guest drift (check only) reports module differences
    vm = c.get("/api/vms/web01").json()["vm"]
    c.put("/api/vms/web01", json={**vm, "guest_drift": True})
    run(c, "drift")
    items = c.get("/api/drift").json()["items"]
    assert any(i["level"] == "guest" and i["module"] == "apt" for i in items)  # apt comes from the baseline

    j = run(c, "power", "web01", action="shutdown")
    assert j["status"] == "succeeded" and c.pve.vms[100]["status"] == "stopped"

    j = run(c, "destroy", "web01")
    assert j["status"] == "succeeded", j["log"]
    assert 100 not in c.pve.vms and 9000 in c.pve.vms
    assert c.get("/api/vms/web01").json()["address"] is None


def test_deleted_vm_needs_allow_destroy(env):
    c = env
    c.put("/api/vms/a", json={"name": "a"})
    assert run(c, "apply")["status"] == "succeeded"
    c.delete("/api/vms/a")
    j = run(c, "apply")
    assert j["status"] == "succeeded" and 100 in c.pve.vms
    assert any("no longer in the spec" in line for line in j["log"])
    assert run(c, "apply", allow_destroy=True)["status"] == "failed"  # empty spec: name the VM IDs
    assert 100 in c.pve.vms
    kh = c.main.store.state_dir / "ssh" / "known_hosts" / "a-100"
    kh.parent.mkdir(parents=True, exist_ok=True)
    kh.write_text("a-100 ssh-ed25519 AAAA\n")
    assert "a" in c.main.store.load_outputs()
    assert run(c, "apply", allow_destroy=True, destroy_vmids=[100])["status"] == "succeeded"
    assert 100 not in c.pve.vms
    # its recorded address and host key go with it
    assert "a" not in c.main.store.load_outputs() and not kh.exists()


def test_failed_job_reports(env):
    c = env
    (c.ws / "vms" / "a.yaml").write_text("name: a\nimage: nope\n")  # nothing says how that one is built
    j = run(c, "apply")
    assert j["status"] == "failed" and any("no template for image 'nope'" in line for line in j["log"])
    j = run(c, "image-build")
    assert j["status"] == "failed" and "needs a target" in j["log"][-1]
    assert c.post("/api/jobs", json={"action": "bogus"}).status_code == 422


def test_images_and_schedules(env):
    c = env
    imgs = {i["id"]: i for i in c.get("/api/images").json()["images"]}
    assert [v["vmid"] for v in imgs["ubuntu-24.04"]["versions"]] == [9000] and imgs["debian-12"]["versions"] == []
    body = {**imgs["debian-12"], "schedule": "nope"}
    body.pop("versions")
    assert c.put("/api/images/debian-12", json=body).status_code == 422
    body["schedule"] = "0 4 * * 0"
    assert c.put("/api/images/debian-12", json=body).status_code == 200
    assert c.put("/api/images/other", json=body).status_code == 400
    ids = {s["id"] for s in c.get("/api/schedules").json()}
    assert {"drift", "image:debian-12"} <= ids

    # Schedules are triggers of job definitions; /api/schedules only lists them.
    good = {"schedules": [{"id": "nightly", "cron": "0 3 * * *", "action": "configure"}]}
    assert c.put("/api/schedules", json=good).status_code == 405
    assert c.get("/api/schema/schedules").status_code == 404
    jd = {"id": "nightly", "name": "Nightly", "triggers": {"schedules": ["0 3 * * *"]},
          "stages": [{"name": "run", "steps": [{"name": "configure", "action": "configure", "hosts": {"all": True}}]}]}
    assert c.put("/api/job-defs/nightly", json=jd).status_code == 200
    rows = {s["id"]: s for s in c.get("/api/schedules").json()}
    assert rows["job:nightly:0"]["next"] and not rows["job:nightly:0"]["builtin"]
    assert not (c.ws / "schedules.yaml").exists()
    assert c.delete("/api/images/debian-12").json()["ok"]
    assert c.delete("/api/images/debian-12").status_code == 404


def test_tokens(env):
    c = env
    r = c.post("/api/tokens", json={"name": "ai-agent"})
    assert r.status_code == 200
    token = r.json()["token"]
    assert token.startswith("pxr_")
    assert c.post("/api/tokens", json={"name": "ai-agent"}).status_code == 422
    assert token not in (c.tmp / "etc" / "api-tokens.json").read_text()
    c.cookies.clear()
    assert c.get("/api/vms").status_code == 401
    h = {"Authorization": f"Bearer {token}", "Origin": "https://evil.example"}
    assert c.get("/api/vms", headers=h).status_code == 200
    r = c.put("/api/vms/t1", json={"name": "t1"}, headers=h)
    assert r.status_code == 200
    assert "token-ai-agent" in git(c.ws, "log", "-1", "--format=%an")
    j = c.post("/api/jobs", json={"action": "plan"}, headers=h).json()
    assert j["source"] == "api"
    assert c.get("/api/vms", headers={"Authorization": "Bearer pxr_wrong"}).status_code == 401
    # A write token cannot manage tokens or change settings (it could mint itself a successor or point
    # the Proxmox token somewhere else).
    assert c.get("/api/tokens", headers=h).status_code == 403
    assert c.post("/api/tokens", json={"name": "x"}, headers=h).status_code == 403
    assert c.put("/api/settings", json={}, headers=h).status_code == 403
    assert c.get("/api/settings", headers=h).status_code == 200
    admin = c.post("/api/tokens", json={"name": "admin", "scope": "admin", "approve_deletes": False},
                   cookies={"proxer_session": c.session}).json()["token"]
    ha = {"Authorization": f"Bearer {admin}"}
    assert [t["name"] for t in c.get("/api/tokens", headers=ha).json()] == ["admin", "ai-agent"]
    assert c.delete("/api/tokens/ai-agent", headers=ha).json()["ok"]
    assert c.get("/api/vms", headers=h).status_code == 401


def test_token_scopes_and_expiry(env):
    c = env
    read = c.post("/api/tokens", json={"name": "dash", "scope": "read"}).json()["token"]
    h = {"Authorization": f"Bearer {read}"}
    c.cookies.clear()
    assert c.get("/api/vms", headers=h).status_code == 200
    assert c.post("/api/preview", json={"name": "t1"}, headers=h).status_code == 200
    assert c.put("/api/vms/t1", json={"name": "t1"}, headers=h).status_code == 403
    assert c.post("/api/jobs", json={"action": "plan"}, headers=h).status_code == 403
    assert c.post("/api/tokens", json={"name": "bad", "scope": "root"},
                  cookies={"proxer_session": c.session}).status_code == 422
    import json as _json
    import time as _time
    f = c.tmp / "etc" / "api-tokens.json"
    data = _json.loads(f.read_text())
    data["dash"]["expires"] = _time.time() - 1
    f.write_text(_json.dumps(data))
    assert c.get("/api/vms", headers=h).status_code == 401


def test_logout_revokes_session_and_headers(env):
    c = env
    cookie = c.session
    r = c.get("/api/vms", cookies={"proxer_session": cookie})
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    c.post("/api/auth/logout", cookies={"proxer_session": cookie})
    c.cookies.clear()
    assert c.get("/api/vms", cookies={"proxer_session": cookie}).status_code == 401
    assert c.get("/docs").status_code in (401, 404) or "swagger" not in c.get("/docs").text.lower()
    assert c.get("/api/openapi.json").status_code == 401


def test_destroy_needs_target(env):
    c = env
    r = c.post("/api/jobs", json={"action": "destroy"})
    assert r.status_code == 422 and "target" in r.json()["detail"]


def test_schemas_and_files(env):
    c = env
    assert "image" in c.get("/api/schema/vm").json()["properties"]
    assert "steps" in c.get("/api/schema/module").json()["properties"]
    assert c.get("/api/schema/nope").status_code == 404
    files = c.get("/api/files").json()
    assert "proxer.yaml" in files and not any(f.startswith(".proxer") for f in files)
    for odd in ("vms/\x00", "x" * 5000):
        assert c.get("/api/files/content", params={"path": odd}).status_code == 404
    assert c.get("/api/files/content", params={"path": ".proxer/secrets.yml"}).status_code == 404
    assert c.get("/api/files/content", params={"path": "../etc/x"}).status_code == 404


def test_doctor_and_nodes(env):
    c = env
    (c.tmp / "mnt").mkdir()
    checks = {x["id"]: x for x in c.get("/api/doctor").json()}
    assert not checks["mount"]["ok"] and "snippets/ is missing" in checks["mount"]["detail"]
    # Only snippets/ must be writable: on the host the mount itself is root-owned.
    (c.tmp / "mnt" / "snippets").mkdir()
    (c.tmp / "mnt").chmod(0o555)
    checks = {x["id"]: x for x in c.get("/api/doctor").json()}
    (c.tmp / "mnt").chmod(0o755)
    for k in ("ssh_key", "password", "mount", "token", "api", "node", "storage", "proxer_storage", "bridge",
              "images"):
        assert checks[k]["ok"], checks[k]
    assert "ubuntu-24.04" in checks["images"]["detail"]
    c.pve.storages = c.pve.storages[:1]
    checks = {x["id"]: x for x in c.get("/api/doctor").json()}
    assert not checks["proxer_storage"]["ok"] and checks["proxer_storage"]["warn_only"]
    n = c.get("/api/nodes").json()
    assert n["ok"] and n["bridges"] == ["vmbr0", "vmbr1"] and n["nodes"][0]["node"] == "pve"
    assert n["storages"][0]["content"] == "images,rootdir" and n["storages"][0]["maxdisk"] == 100 << 30
    assert c.get("/api/proxmox/check").json() == {"ok": True, "version": "9.1.2", "release": "9.1"}


def test_jobs_persist_and_interrupted(env):
    c = env
    assert run(c, "plan")["status"] == "succeeded"
    ids = {x["id"] for x in c.get("/api/jobs").json()}
    c.main.runner.jobs.clear()
    c.main.runner.load()
    assert {x["id"] for x in c.get("/api/jobs").json()} == ids
    d = c.ws / ".proxer" / "jobs"
    (d / "abc.json").write_text(json.dumps({"id": "abc", "action": "apply", "status": "running",
                                            "created": 1.0, "finished": None, "lines": 1, "log": ["x"]}))
    c.main.runner.jobs.clear()
    c.main.runner.load()
    j = c.get("/api/jobs/abc").json()
    assert j["status"] == "failed" and "interrupted" in j["log"][-1] and j["events"] == []
    with c.stream("GET", f"/api/jobs/{next(iter(ids))}/stream") as s:
        body = "".join(s.iter_text())
    assert "event: ev" in body and "event: done" in body


def test_busy_runner_names_the_running_job(env):
    """409 "another job is still running" carries the id of that job (the UI links to it)."""
    c = env
    from proxer.jobs import Job
    c.main.runner.jobs["busy00000001"] = Job(id="busy00000001", action="drift", target=None, status="running")
    try:
        r = c.post("/api/jobs", json={"action": "plan", "target": None, "options": {}})
        assert r.status_code == 409
        assert r.json() == {"detail": "another job is still running",
                            "job": {"id": "busy00000001", "action": "drift", "target": None}}
    finally:
        c.main.runner.jobs.pop("busy00000001")
    assert run(c, "plan")["status"] == "succeeded"


def test_backup_and_restore(env):
    from proxer.backup import WorkspaceInUse, create_backup, restore_backup
    c = env
    ws, etc = c.ws, c.tmp / "etc"
    c.put("/api/vms/web01", json=WEB)
    out = create_backup(ws, etc, c.tmp / "backups", keep=14)
    ws2, etc2 = c.tmp / "restore" / "ws", c.tmp / "restore" / "etc"
    restore_backup(out, ws2, etc2)
    assert (ws2 / "vms" / "web01.yaml").exists() and (ws2 / ".proxer" / "vault.enc").exists()
    assert (etc2 / "ssh" / "id_ed25519").exists() and (etc2 / "vault.key").exists()
    from proxer.vault import Vault
    assert Vault(ws2 / ".proxer" / "vault.enc", etc2 / "vault.key").get("inputs/web01/postgresql/db_password") \
        == "s3cret"

    # --force over a live workspace: read-only git objects, files added after the backup
    c.put("/api/vms/db01", json={**WEB, "name": "db01"})
    (etc2 / "proxer.env").write_text("KEEP=1\n")
    with pytest.raises(FileExistsError):
        restore_backup(out, ws, etc2)
    with pytest.raises(WorkspaceInUse, match="systemctl stop proxer"):
        restore_backup(out, ws, etc2, force=True)  # the app of this test is running
    assert (ws / "vms" / "db01.yaml").exists()
    ws = shutil.copytree(ws, c.tmp / "stopped" / "ws")
    restore_backup(out, ws, etc2, force=True)
    assert (ws / "vms" / "web01.yaml").exists() and not (ws / "vms" / "db01.yaml").exists()
    assert (etc2 / "proxer.env").read_text() == "KEEP=1\n"
    assert not list(ws.parent.glob(".restore-*"))
    assert subprocess.run(["git", "-C", str(ws), "fsck"], capture_output=True).returncode == 0


def test_cli_tokens_and_jobs(env, monkeypatch, capsys):
    from proxer import cli
    c = env
    assert cli.main(["token", "create", "laptop"]) == 0
    token = capsys.readouterr().out.strip()
    assert token.startswith("pxr_") and c.main.tokens.check(token) == "laptop"
    assert cli.main(["token", "create", "laptop"]) == 1
    assert cli.main(["token", "list"]) == 0
    assert "laptop" in capsys.readouterr().out
    assert cli.main(["token", "revoke", "laptop"]) == 0 and c.main.tokens.check(token) is None
    assert cli.main(["token", "revoke", "laptop"]) == 1

    monkeypatch.setattr(cli, "_http_client", lambda url, token: TestClient(
        c.main.app, headers={"Authorization": f"Bearer {token}"}))
    monkeypatch.delenv("PROXER_TOKEN", raising=False)
    c.put("/api/vms/a", json={"name": "a"})
    capsys.readouterr()
    assert cli.main(["plan"]) == 0
    out = capsys.readouterr().out
    assert "create   a" in out and "✔ plan finished" in out
    assert (c.tmp / "etc" / "cli.token").exists()
    assert cli.main(["apply", "a"]) == 0 and 100 in c.pve.vms
    assert cli.main(["image", "build", "nope"]) == 1
    assert "no image 'nope'" in capsys.readouterr().out


@pytest.mark.empty_workspace
def test_a_new_workspace_is_empty(env):
    """Proxer ships no modules and no images: a new workspace has none, an empty baseline and no default
    image. They come from the hub. Starting again adds nothing either."""
    c = env
    for _ in range(2):
        assert c.get("/api/modules").json() == [] and c.get("/api/images").json()["images"] == []
        assert c.get("/api/baseline").json()["baseline"]["modules"] == []
        assert c.get("/api/settings").json()["default_image"] == ""
        assert not list((c.ws / "images").glob("*.yaml"))
        assert [p.name for p in (c.ws / "modules").iterdir()] == [".gitkeep"]
        c.main.store.init()
    # a machine without an image is refused with a clear message, one with an unknown module gets a warning
    r = c.put("/api/vms/a1", json={"name": "a1"})
    assert r.status_code == 422, r.text


MOD = {
    "id": "hello", "name": "Hello", "description": "Writes a greeting.", "category": "Demo",
    "ports": [{"port": 8080, "label": "Web"}],
    "inputs": {"greeting": {"type": "string", "default": "hi", "label": "Greeting", "pattern": "[a-z ]+"},
               "port": {"type": "int", "default": 8080, "min": 1024, "max": 65535}},
    "steps": [
        {"name": "Folder", "directory": {"path": "/opt/hello"}},
        {"name": "Greeting", "template": {"src": "hello.txt.j2", "dest": "/opt/hello/hello.txt"}, "notify": "show"},
    ],
    "handlers": {"show": {"command": {"cmd": "cat /opt/hello/hello.txt"}}},
}


def test_a_key_of_a_module_that_nothing_reads_is_a_warning(env):
    c = env
    text = """id: odd
name: Odd
require: [docker]
warnings: 5
"on": true
ports: [{port: 80, lable: Web}]
inputs:
  greeting: {type: string, helpp: What it says}
steps:
  - directory: {path: /opt/odd}
"""
    said = ["unknown key 'require' is ignored: is 'requires' meant?", "unknown key 'warnings' is ignored",
            "unknown key 'on' is ignored", "input 'greeting': unknown key 'helpp' is ignored: is 'help' meant?",
            "port 1: unknown key 'lable' is ignored: is 'label' meant?"]
    r = c.post("/api/modules/validate", json={"yaml": text}).json()
    assert r["ok"] and r["parsed"] and r["errors"] == [] and r["warnings"] == said
    r = c.put("/api/modules/odd", json={"yaml": text})  # valid as before: saved, listed and usable
    assert r.status_code == 200 and r.json()["warnings"] == said and "warnings" not in r.json()["spec"]
    assert next(m for m in c.get("/api/modules").json() if m["id"] == "odd")["warnings"] == said
    clean = c.post("/api/modules/validate", json={"spec": {**MOD, "steps": []}}).json()
    assert clean["warnings"] == []


def test_every_key_of_a_module_is_a_known_one():
    from proxer.engine.modules import SPEC_ORDER, Module

    assert set(Module(id="a", name="a").spec()) == set(SPEC_ORDER)


def test_deleting_a_module_another_one_needs_warns(env):
    c = env
    top = {"id": "top", "name": "Top", "requires": ["base"]}
    for spec in ({"id": "base", "name": "Base"}, top):
        assert c.put(f"/api/modules/{spec['id']}", json={"spec": spec}).status_code == 200
    assert c.delete("/api/modules/top").json()["warnings"] == []
    assert c.put("/api/modules/top", json={"spec": top}).status_code == 200
    r = c.delete("/api/modules/base")
    assert r.status_code == 200 and len(r.json()["warnings"]) == 1 and "'top' needs 'base'" in r.json()["warnings"][0]


def test_module_crud_from_the_ui(env):
    c = env
    types = c.get("/api/step-types").json()
    assert {"package", "file", "command"} <= set(types) and types["file"]["params"][0]["key"] == "dest"

    r = c.post("/api/modules/validate", json={"spec": MOD})
    assert not r.json()["ok"] and any("hello.txt.j2 not found" in e for e in r.json()["errors"])
    tpl = {"hello.txt.j2": "{{ inputs.greeting }} on {{ inputs.port }}\n"}
    r = c.post("/api/modules/validate", json={"spec": MOD, "templates": tpl}).json()
    assert r["ok"], r["errors"]
    assert "id: hello" in r["yaml"] and "source" not in r["yaml"] and "required: false" not in r["yaml"]
    assert [s["kind"] for s in r["module"]["step_info"]] == ["directory", "template"]

    bad = {**MOD, "steps": [{"package": {"nmae": "x", "name": "y"}}]}
    errs = c.post("/api/modules/validate", json={"spec": bad}).json()["errors"]
    assert any("unknown parameter nmae" in e for e in errs)

    r = c.put("/api/modules/hello", json={"spec": MOD, "templates": tpl})
    assert r.status_code == 200, r.text
    one = r.json()
    assert one["source"] == "workspace" and one["templates"] == tpl and one["spec"]["ports"][0]["port"] == 8080
    assert (c.ws / "modules" / "hello" / "templates" / "hello.txt.j2").exists()
    assert "proxer: add module hello" in git(c.ws, "log", "--oneline")
    assert c.put("/api/modules/other", json={"spec": MOD, "templates": tpl}).status_code == 400
    assert c.put("/api/modules/hello", json={"spec": MOD, "templates": {}}).status_code == 422

    # raw YAML is saved as written (comments kept)
    text = "# my module\n" + one["yaml"]
    assert c.put("/api/modules/hello", json={"yaml": text}).status_code == 200
    assert (c.ws / "modules" / "hello" / "module.yaml").read_text().startswith("# my module")

    # input values are checked when a VM is saved
    vm = {"name": "h1", "modules": [{"id": "hello", "inputs": {"port": 80}}]}
    r = c.put("/api/vms/h1", json=vm)
    assert r.status_code == 422 and "below the minimum" in r.text
    vm["modules"][0]["inputs"] = {"port": 8081, "greeting": "hello there"}
    assert c.put("/api/vms/h1", json=vm).status_code == 200
    mods = {m["id"]: m for m in c.get("/api/modules").json()}
    assert "h1" in mods["hello"]["used_by"] and "h1" in mods["timezone"]["used_by"] and mods["timezone"]["in_baseline"]

    assert c.delete("/api/modules/hello").status_code == 409  # used by h1
    assert c.delete("/api/modules/timezone").status_code == 409  # in the baseline: used by every machine
    assert c.delete("/api/modules/no-such").status_code == 404
    c.delete("/api/vms/h1")
    assert c.delete("/api/modules/hello").json()["ok"]
    assert not (c.ws / "modules" / "hello").exists()

    # a module from the hub is a module of the workspace like any other: changed in place, gone when deleted
    base = c.get("/api/modules/zsh").json()
    assert base["source"] == "workspace" and not base["overrides"]
    spec = {**base["spec"], "description": "My shell"}
    assert c.put("/api/modules/zsh", json={"spec": spec}).status_code == 200
    assert c.get("/api/modules/zsh").json()["description"] == "My shell"
    assert c.delete("/api/modules/zsh").json()["ok"]
    assert c.get("/api/modules/zsh").status_code == 404


def test_baseline_runs_on_every_machine(env):
    c = env
    b = c.get("/api/baseline").json()
    assert b["baseline"]["enabled"] and [m["id"] for m in b["baseline"]["modules"]] == [
        "disks", "qemu-guest-agent", "timezone", "apt", "unattended-upgrades", "ssh-hardening", "journald"]
    r = c.put("/api/baseline", json={"enabled": True, "modules": [
        {"id": "timezone", "inputs": {"timezone": "UTC"}}, {"id": "node-exporter"}]})
    assert r.status_code == 200, r.text
    assert c.put("/api/baseline", json={"modules": [{"id": "timezone"}, {"id": "timezone"}]}).status_code == 422
    bad = {"modules": [{"id": "timezone", "inputs": {"timezone": "a b"}}]}
    assert c.put("/api/baseline", json=bad).status_code == 422
    assert "proxer: update baseline" in git(c.ws, "log", "--oneline")

    c.put("/api/vms/plain", json={"name": "plain"})  # no modules of its own
    c.put("/api/vms/own", json={"name": "own", "modules": [{"id": "timezone", "inputs": {"timezone": "Europe/Paris"}}]})
    c.put("/api/vms/out", json={"name": "out", "baseline": False})
    p = c.post("/api/preview", json={"name": "plain"}).json()["modules (run order)"]
    assert "Timezone (timezone)  [baseline]" in p and "Node exporter" in p

    j = run(c, "deploy")
    assert j["status"] == "succeeded", "\n".join(j["log"])
    plain = "\n".join(c.guests["plain"].scripts)
    assert "= UTC ]" in plain and "prometheus-node-exporter" in plain
    own = "\n".join(c.guests["own"].scripts)
    assert "= Europe/Paris ]" in own and "prometheus-node-exporter" in own
    assert "out" not in c.guests  # no modules at all: not configured


def test_ui_guards_image_in_use_reserved_names_token_flag(env):
    """Review B-22/B-29/B-33: an image in use cannot be removed, 'new' is not a valid name, info reports the token."""
    c = env
    vm = {"name": "imgtest", "image": "debian-12"}
    assert c.put("/api/vms/imgtest", json=vm).status_code == 200
    r = c.delete("/api/images/debian-12")
    assert r.status_code == 409 and "imgtest" in r.json()["detail"]
    assert c.delete("/api/vms/imgtest").status_code == 200
    assert c.delete("/api/images/debian-12").json()["ok"]

    assert c.put("/api/vms/new", json={"name": "new"}).status_code == 422
    spec = {"id": "new", "name": "New", "steps": []}
    assert c.put("/api/modules/new", json={"spec": spec}).status_code == 422

    info = c.get("/api/info").json()
    assert info["token_present"] is True and info["secrets_present"] is True


def test_power_and_destroy_only_touch_proxer_vms(env):
    c = env
    c.pve.add_vm(500, "infra", status="running")  # not tagged proxer, e.g. an infrastructure VM
    r = c.put("/api/vms/web01", json={"name": "web01", "vmid": 500})
    assert r.status_code == 200, r.text
    j = run(c, "power", "web01", action="stop")
    assert j["status"] == "failed" and "not a VM managed by Proxer" in "\n".join(j["log"])
    assert c.pve.vms[500]["status"] == "running"
    j = run(c, "destroy", "web01")
    assert j["status"] == "failed" and 500 in c.pve.vms


def test_broken_spec_file_blocks_destroy(env):
    c = env
    c.pve.add_vm(130, "db", tags="proxer", status="running")
    (c.ws / "vms").mkdir(exist_ok=True)
    (c.ws / "vms" / "db.yaml").write_text("name: db\nvmid: 130\ncores: [\n")
    j = run(c, "apply", allow_destroy=True, destroy_vmids=[130])
    assert j["status"] == "failed" and 130 in c.pve.vms
    assert any("do not load" in line for line in j["log"])
    j = run(c, "destroy", None, all=True)
    assert j["status"] == "failed" and 130 in c.pve.vms


def test_cached_address_must_belong_to_the_same_vmid(env):
    c = env
    from proxer.models import VM
    c.main.store.record_address("cached", 101, ["10.0.0.9"])
    eng = c.main.engine
    assert eng.address(VM(name="cached", vmid=101)) == "10.0.0.9"
    assert eng.address(VM(name="cached", vmid=202)) is None  # recreated VM, old address
    static = VM(name="cached", vmid=202, networks=[{"mode": "static", "address": "10.0.0.7/24"}])
    assert eng.address(static) == "10.0.0.7"


# --- disk layout ---------------------------------------------------------------------------------------------------
def test_api_layout_roundtrip(env):
    c = env
    docker = {"size_gb": 50, "partitions": [{"mount": "/var/lib/docker"}]}
    s = c.get("/api/settings").json()
    assert s["default_layout"] == {"root_gb": 32, "disks": []}
    bad = {**s, "default_layout": {"root_gb": 32, "disks": [{"size_gb": 5, "partitions": [{"mount": "/etc"}]}]}}
    r = c.put("/api/settings", json=bad)
    assert r.status_code == 422 and "belongs to the system" in r.text
    s["default_layout"] = {"root_gb": 20, "disks": [docker]}
    assert c.put("/api/settings", json=s).status_code == 200

    # a new machine that names no layout starts with the default, written into its file
    r = c.put("/api/vms/web01", json={"name": "web01"})
    assert r.status_code == 200, r.text
    vm = c.get("/api/vms/web01").json()
    assert vm["vm"]["disk"]["size_gb"] == 20
    assert vm["vm"]["disks"][0]["partitions"][0] == {"mount": "/var/lib/docker", "fs": "ext4", "size_gb": None,
                                                     "options": "defaults", "label": None}
    assert vm["module_warnings"] == []  # `disks` comes with the baseline
    # its own layout, validated as a whole
    r = c.put("/api/vms/db01", json={"name": "db01", "disks": [docker, docker]})
    assert r.status_code == 422 and "mounted twice" in r.text
    r = c.put("/api/vms/db01", json={"name": "db01", "disk": {"size_gb": 64}, "disks": []})
    assert r.status_code == 200 and c.get("/api/vms/db01").json()["vm"]["disks"] == []
    # changing the default later leaves both alone
    s["default_layout"] = {"root_gb": 8, "disks": []}
    assert c.put("/api/settings", json=s).status_code == 200
    assert c.get("/api/vms/web01").json()["vm"]["disk"]["size_gb"] == 20

    plan_ = c.get("/api/plan").json()
    assert any(ch["kind"] == "create" for ch in plan_["changes"])
    preview = c.post("/api/preview", json=vm["vm"])
    assert preview.status_code == 200 and "Disks and file systems (disks)  [baseline]" in preview.text
    assert "- Partition table" in preview.text and "- File system" in preview.text

    # without the module the partitions would never be made: the machine says so
    b = c.get("/api/baseline").json()["baseline"]
    b["modules"] = [m for m in b["modules"] if m["id"] != "disks"]
    assert c.put("/api/baseline", json=b).status_code == 200
    assert "module 'disks'" in c.get("/api/vms/web01").json()["module_warnings"][0]
    assert "is not assigned" in c.get("/api/vms/web01").json()["module_warnings"][0]
    assert c.get("/api/vms/db01").json()["module_warnings"] == []
    shutil.rmtree(c.ws / "modules" / "disks")  # not in the workspace at all: it comes from the hub
    assert "is not installed (install it from the hub" in c.get("/api/vms/web01").json()["module_warnings"][0]


def test_schema_describes_the_layout(env):
    c = env
    vm = c.get("/api/schema/vm").json()
    assert "DataDisk" in str(vm) and "Partition" in str(vm)


def run_any(c, act, target=None, **options):
    """Like run(), for a run that may also end as cancelled."""
    r = c.post("/api/jobs", json={"action": act, "target": target, "options": options})
    assert r.status_code == 200, r.text
    for _ in range(400):
        j = c.get(f"/api/jobs/{r.json()['id']}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def cancel_running(c):
    for j in c.main.runner.all():
        if j.status == "running":
            c.main.runner.cancel(j.id)


@pytest.fixture
def cancel_after_destroy(env, monkeypatch):
    """The cancel request arrives while the first VM is being destroyed."""
    from proxer.engine.vms import VMApplier
    real = VMApplier.destroy

    def destroy(self, vmid, node, name, **kw):
        real(self, vmid, node, name, **kw)
        cancel_running(env)

    monkeypatch.setattr(VMApplier, "destroy", destroy)


def two_vms(c):
    for n in ("a01", "b01"):
        assert c.put(f"/api/vms/{n}", json={"name": n}).status_code == 200
    assert run(c, "apply")["status"] == "succeeded"
    assert {100, 101} <= set(c.pve.vms) and {"a01", "b01"} <= set(c.main.store.load_outputs())


def test_cancel_stops_destroy_before_the_next_vm(env, cancel_after_destroy):
    c = env
    two_vms(c)
    j = run_any(c, "destroy", None, all=True)
    assert j["status"] == "cancelled", j["log"]
    # a01 was already being destroyed and is finished, address data included; b01 is untouched
    assert 100 not in c.pve.vms and c.pve.vms[101]["status"] == "running"
    assert not c.pve.data_for("DELETE", r"/qemu/101$")
    out = c.main.store.load_outputs()
    assert "a01" not in out and out["b01"]["vm_id"] == 101


def test_cancel_stops_apply_before_the_next_orphan(env, cancel_after_destroy):
    c = env
    two_vms(c)
    assert c.put("/api/vms/keep", json={"name": "keep"}).status_code == 200
    assert run(c, "apply")["status"] == "succeeded"
    for n in ("a01", "b01"):
        assert c.delete(f"/api/vms/{n}").status_code == 200
    j = run_any(c, "apply", allow_destroy=True, destroy_vmids=[100, 101])
    assert j["status"] == "cancelled", j["log"]
    assert 100 not in c.pve.vms and c.pve.vms[101]["status"] == "running"
    assert not c.pve.data_for("DELETE", r"/qemu/101$")
    out = c.main.store.load_outputs()
    assert "a01" not in out and out["b01"]["vm_id"] == 101


def test_cancel_before_the_first_destroy_deletes_nothing(env):
    c = env
    two_vms(c)
    real = c.main.engine.plan

    def plan_and_cancel(*a, **kw):  # the cancel arrives before any VM is touched
        cancel_running(c)
        return real(*a, **kw)

    c.main.engine.plan = plan_and_cancel
    try:
        j = run_any(c, "destroy", None, all=True)
    finally:
        c.main.engine.__dict__.pop("plan", None)
    assert j["status"] == "cancelled", j["log"]
    assert {100, 101} <= set(c.pve.vms) and not c.pve.paths("DELETE")
    assert {"a01", "b01"} <= set(c.main.store.load_outputs())


def test_destroy_that_finished_keeps_its_real_status(env, cancel_after_destroy):
    c = env
    assert c.put("/api/vms/a01", json={"name": "a01"}).status_code == 200
    assert run(c, "apply")["status"] == "succeeded"
    j = run_any(c, "destroy", "a01")  # one target: nothing is left to skip when the cancel arrives
    assert j["status"] == "succeeded" and j["cancel_requested"], j["log"]
    assert 100 not in c.pve.vms


def test_two_spec_files_for_one_vm_block_apply_and_destroy(env):
    c = env
    assert c.put("/api/vms/web01", json={"name": "web01"}).status_code == 200
    assert run(c, "apply")["status"] == "succeeded" and 100 in c.pve.vms
    # a hand edit in git: a second file with another name inside and the same VM ID
    spec = yaml.safe_load((c.ws / "vms" / "web01.yaml").read_text())
    (c.ws / "vms" / "copy.yaml").write_text(yaml.safe_dump({**spec, "name": "web02", "cores": 8}))
    c.pve.calls.clear()
    j = run(c, "plan")
    notes = [e for e in j["events"] if e["type"] == "plan"][0]["changes"]
    assert [n["kind"] for n in notes] == ["error", "error"]
    assert all("vms/copy.yaml, vms/web01.yaml" in n["note"] for n in notes)
    for act, target, opts in (("apply", None, {"allow_destroy": True, "allow_replace": True}),
                              ("destroy", None, {"all": True}), ("destroy", "web02", {})):
        j = run(c, act, target, **opts)
        assert j["status"] == "failed", j["log"]
        assert any("vms/copy.yaml, vms/web01.yaml" in line for line in j["log"])
    assert not any(c.pve.paths(m) for m in ("POST", "PUT", "DELETE"))
    assert c.pve.vms[100]["config"]["cores"] != "8"
    (c.ws / "vms" / "copy.yaml").unlink()
    assert run(c, "apply")["status"] == "succeeded"


def test_a_module_is_explained(env):
    c = env
    listed = next(m for m in c.get("/api/modules").json() if m["id"] == "docker")
    assert any(e["name"] == "docker-ce" for e in listed["effects"]) and "text" not in listed["step_info"][0]
    one = c.get("/api/modules/docker").json()
    assert one["effects"] == listed["effects"] and one["step_info"][0]["text"].startswith("Installs")
    draft = c.post("/api/modules/validate", json={
        "spec": {"id": "draft", "name": "Draft", "steps": [{"template": {"src": "a.j2", "dest": "/a"}}]},
        "templates": {"a.j2": "hello"}}).json()
    assert draft["module"]["step_info"][0]["source"] == "hello"


def test_a_draft_does_not_show_what_a_link_out_of_the_module_points_to(env, tmp_path):
    from proxer import main
    (tmp_path / "outside").write_text("top-secret")
    spec = {"id": "linked", "name": "Linked", "steps": [{"file": {"src": "x", "dest": "/a"}}]}
    folder = main.store.modules_dir / "linked"
    (folder / "files").mkdir(parents=True)
    (folder / "module.yaml").write_text(yaml.safe_dump(spec))
    (folder / "files/x").symlink_to(tmp_path / "outside")
    r = env.post("/api/modules/validate", json={"spec": spec})
    assert r.status_code == 200 and r.json()["module"]["step_info"] and "top-secret" not in r.text


def test_a_name_ends_where_it_ends(env):
    """`$` in a pattern also stands before a last line break: a file "web01<line break>.yaml" was saved."""
    assert env.post("/api/vms", json={"name": "web01\n"}).status_code == 422
    assert not list((env.ws / "vms").glob("web01*"))


def test_history_of_one_file(env):
    c = env
    vm = {"name": "web01", "networks": [{"mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"}]}
    assert c.post("/api/vms", json=vm).status_code == 201
    other = {"name": "web02", "networks": [{"mode": "static", "address": "10.0.0.6/24", "gateway": "10.0.0.1"}]}
    assert c.post("/api/vms", json=other).status_code == 201
    assert c.put("/api/vms/web01", json={**vm, "cores": 4}).status_code == 200
    subjects = [h["subject"] for h in c.get("/api/history", params={"path": "vms/web01.yaml"}).json()]
    assert subjects == ["proxer: update vm web01", "proxer: add vm web01"]
    assert len(c.get("/api/history").json()) > 2
    assert c.get("/api/history", params={"path": "vms/none.yaml"}).json() == []
    for hidden in (".proxer/audit.jsonl", "../outside", "/etc/passwd", "--all", "vms/a\0.yaml"):
        assert c.get("/api/history", params={"path": hidden}).status_code == 404
