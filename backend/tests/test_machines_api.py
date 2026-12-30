"""Rename a machine, a draft for a copy, tags and runs of several machines (machines_api.py, rename.py)."""
from __future__ import annotations

import json
import subprocess

import pytest
import yaml
from test_access import done, group, start, vm
from test_api import FakeGuest, env, run  # noqa: F401
from test_grants import leak
from test_name_jobs import both, dns, machines, put, records  # noqa: F401
from test_security import _login

from proxer.rename import mentions, rewrite


def rename(c, old: str, new: str, status: int = 200, **more) -> dict:
    r = c.post(f"/api/machines/{old}/rename", json={"name": new, **more})
    assert r.status_code == status, r.text
    return r.json()


def finished(c, out: dict) -> dict:
    from test_pipelines import wait
    return wait(c, out["run"]["id"])


def git(c, *args: str) -> str:
    return subprocess.run(["git", "-C", str(c.ws), *args], capture_output=True, text=True, check=True).stdout


def add(c, body: dict) -> None:
    r = c.put(f"/api/vms/{body['name']}", json=body)
    assert r.status_code == 200, r.text


def read(c, rel: str) -> dict:
    return yaml.safe_load((c.ws / rel).read_text())


# --- rename: the texts ------------------------------------------------------------------------------------
def test_every_place_that_names_a_machine_is_rewritten():
    scope = {"names": ["web01", "db01"], "exclude": ["web01"], "tags": ["web01"]}
    job = {"id": "x", "params": {"host": {"default": "web01"}}, "stages": [{"name": "web01", "steps": [
        {"name": "a", "action": "upgrade", "hosts": scope, "options": {"pilot": "web01"}},
        {"name": "b", "action": "nas-share", "options": {"nfs": {"machines": ["db01", "web01"]}}},
        {"name": "c", "action": "proxy-host", "options": {"vm": "web01", "forward_host": "web01.lan"}},
        {"name": "d", "action": "wait", "options": {"host": "web01", "port": 1}},
        {"name": "e", "action": "command", "options": {"run": "x ${secret:inputs/web01/app/pw}"}}]}]}
    out = rewrite("jobs/x.yaml", job, "web01", "shop01")
    a, b, c, d, e = out["stages"][0]["steps"]
    assert a["hosts"] == {"names": ["shop01", "db01"], "exclude": ["shop01"], "tags": ["web01"]}
    assert a["options"]["pilot"] == "shop01" and b["options"]["nfs"]["machines"] == ["db01", "shop01"]
    assert c["options"]["vm"] == d["options"]["host"] == "shop01"
    assert e["options"]["run"] == "x ${secret:inputs/shop01/app/pw}"
    assert mentions("jobs/x.yaml", out, "web01") == [
        "jobs/x.yaml: params.host.default", "jobs/x.yaml: stages[0].steps[2].options.forward_host"]
    assert rewrite("jobs/x.yaml", json.loads(json.dumps(out)), "web01", "shop01") == out

    conn = {"id": "c", "config": {"proxy_hosts": [{"vm": "web01"}], "nfs": [{"machines": ["web01"]}],
                                  "machine": "web01", "machines": {"enabled": True, "hosts": {"names": ["web01"]}}}}
    assert "web01" not in json.dumps(rewrite("integrations/c.yaml", conn, "web01", "shop01"))
    app = {"id": "a", "machine": "web01", "needs": {"database": {"machine": "web01"}}, "values": {"url": "http://web01"}}
    new = rewrite("apps/a.yaml", app, "web01", "shop01")
    assert new["machine"] == new["needs"]["database"]["machine"] == "shop01" and new["values"]["url"] == "http://web01"
    assert rewrite("baseline.yaml", {"exclude": ["web01"]}, "web01", "shop01") == {"exclude": ["shop01"]}
    # a name that only begins like it, and somebody else's secret, are another machine's
    other = {"modules": [{"id": "m", "inputs": {"a": "vault:inputs/web012/x/y", "b": "x/inputs/web01/y"}}]}
    assert rewrite("vms/db01.yaml", json.loads(json.dumps(other)), "web01", "shop01") == other
    assert mentions("vms/db01.yaml", {"modules": [{"inputs": {"a": "web012", "b": "my-web01"}}]}, "web01") == []


# --- rename: the whole way --------------------------------------------------------------------------------
@pytest.fixture
def shop(both):  # noqa: F811
    """web01 runs, has a DNS record, a secret input, a job and a group."""
    c = both
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    assert c.put("/api/modules/app", json=leak("{{ secret('shared/db') }}")).status_code == 200
    c.post("/api/secrets", json={"name": "shared/db", "value": "example"})
    add(c, vm("db01", 12))
    add(c, vm("web01", 11, tags=["web"], modules=[{"id": "app", "inputs": {"pw": "stored-here"}}]))
    put(c, dns(machines={"enabled": True}))
    assert run(c, "deploy")["status"] == "succeeded"
    assert run(c, "dns-apply")["status"] == "succeeded"
    job = {"id": "check-web", "stages": [{"name": "s", "steps": [
        {"name": "look", "action": "command", "hosts": {"names": ["web01"]},
         "options": {"run": "true", "env": {"A": "${secret:inputs/web01/app/pw}", "B": "${secret:shared/db}"}}},
        {"name": "check", "action": "check", "hosts": {"names": ["web01"]}}]}]}
    r = c.put("/api/job-defs/check-web", json=job)
    assert r.status_code == 200, r.text
    return c


def approvals(c) -> dict:
    return {(r["place"], r["module"], r["secret"]): r["state"] for r in c.get("/api/secret-approvals").json()}


def test_rename_of_a_name_no_file_can_have(shop):
    assert shop.post(f"/api/machines/{'x' * 300}/rename", json={"name": "shop01"}).status_code == 404


def test_rename_takes_everything_along(shop):
    c = shop
    m = c.main
    vmid = m.store.get_vm("web01").vmid
    group(c, ["web01"], "read")
    before = approvals(c)
    assert before["web01", "app", "inputs/web01/app/pw"] == before["_job.check-web", "step:look", "shared/db"] == \
        "approved"
    m.store.save_update("web01", {"vm": "web01", "apt": []})
    m.store.save_drift({"items": [{"vm": "web01", "level": "guest", "module": "app", "step": "s"}]})
    m.store.save_notify_state({"updates_known": {"web01": ["x"]},
                               "drift_known": [json.dumps(["guest", "web01", "app", "s", None])]})
    known = c.ws / ".proxer/ssh/known_hosts"
    known.mkdir(parents=True, exist_ok=True)
    (known / f"web01-{vmid}").write_text(f"web01-{vmid} ssh-ed25519 AAAA\n|1|abc|def= ssh-rsa BBBB\n")
    m.engine.restores.save({"id": "a" * 12, "machine": "web01", "state": "done", "started": 1.0})
    head = git(c, "rev-parse", "HEAD").strip()

    out = rename(c, "web01", "shop01")
    assert out["mentions"] == [] and "vms/shop01.yaml" in out["files"] and "jobs/check-web.yaml" in out["files"]
    assert git(c, "rev-list", "--count", f"{head}..HEAD").strip() == "1"  # one commit, before the run
    assert git(c, "log", "-1", "--format=%s %an").strip() == "proxer: rename vm web01 to shop01 user-admin"
    job = finished(c, out)
    assert job["status"] == "succeeded", job["log"]
    assert not git(c, "status", "--porcelain").strip()

    # Proxmox and DNS
    assert c.pve.vms[vmid]["config"]["name"] == "shop01"
    assert records(c) == {("shop01.example.com", "A", "10.0.0.11"), ("db01.example.com", "A", "10.0.0.12")}
    assert run(c, "plan")["events"][-1]["changes"] == []
    assert c.get("/api/open-changes").json()["machines"] == []  # nothing else looks new
    # the workspace
    assert not (c.ws / "vms/web01.yaml").exists() and read(c, "vms/shop01.yaml")["vmid"] == vmid
    steps = read(c, "jobs/check-web.yaml")["stages"][0]["steps"]
    assert [s["hosts"]["names"] for s in steps] == [["shop01"], ["shop01"]]
    # secrets: moved, and approved for what they were approved for
    assert m.vault.get("inputs/shop01/app/pw") == "stored-here" and m.vault.get("inputs/web01/app/pw") is None
    after = approvals(c)
    assert after == {(p.replace("web01", "shop01"), k, s.replace("web01", "shop01")): v
                     for (p, k, s), v in before.items()}
    # what Proxer remembers
    assert m.store.load_outputs().keys() >= {"shop01"} and "web01" not in m.store.load_outputs()
    assert m.store.load_updates()["shop01"]["vm"] == "shop01" and m.store.load_drift()["items"][0]["vm"] == "shop01"
    state = m.store.load_notify_state()
    assert state["updates_known"] == {"shop01": ["x"]} and json.loads(state["drift_known"][0])[1] == "shop01"
    assert not (known / f"web01-{vmid}").exists()
    assert (known / f"shop01-{vmid}").read_text() == \
        f"shop01-{vmid} ssh-ed25519 AAAA\nshop01-{vmid} ssh-rsa BBBB\n"
    assert (c.ws / f".proxer/ssh/rekey/shop01-{vmid}").exists()  # new cloud-init data: one new key is expected
    assert m.engine.restores.last("shop01") and not m.engine.restores.last("web01")
    assert c.get("/api/machine-groups").json()["groups"][0]["machines"] == ["shop01"]
    assert all("web01" not in (j.machines or []) for j in m.runner.all())
    assert not (c.ws / ".proxer/rename.json").exists()


def test_a_rename_rolls_out_nothing_but_the_name(shop):
    c = shop
    spec = c.get("/api/vms/web01").json()["vm"]
    add(c, {**{k: spec[k] for k in ("name", "vmid", "networks", "modules", "tags", "image", "disk")}, "cores": 7,
            "baseline": False})
    vmid = spec["vmid"]
    assert finished(c, rename(c, "web01", "shop01"))["status"] == "succeeded"
    assert c.pve.vms[vmid]["config"]["name"] == "shop01" and str(c.pve.vms[vmid]["config"]["cores"]) != "7"
    changes = c.get("/api/open-changes").json()["machines"]
    assert [(m["name"], [x.get("field") for x in m["changes"]]) for m in changes] == [("shop01", ["cores"])]


@pytest.mark.parametrize("broken", ["_secrets", "_workspace", "commit", "groups", "runs"])
def test_a_rename_that_was_cut_off_is_finished(shop, monkeypatch, broken):
    """Wherever it stops: the same request, or the next start, brings it to the end."""
    c = shop
    m = c.main
    group(c, ["web01"], "read")
    vmid = m.store.get_vm("web01").vmid
    place = {"_secrets": (m.renamer, "_secrets"), "_workspace": (m.renamer, "_workspace"),
             "commit": (m.store, "_commit_paths"), "groups": (m.access, "rename"),
             "runs": (m.runner, "renamed")}[broken]
    real = getattr(*place)

    def stop(*a, **k):
        if broken == "_workspace":  # half of the files are written
            from proxer import rename as mod
            write, count = mod._write_yaml, []
            monkeypatch.setattr(mod, "_write_yaml", lambda *x: write(*x) if not count and not count.append(1)
                                else (_ for _ in ()).throw(OSError("disk full")))
            return real(*a, **k)
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(*place, stop)
        if broken == "commit":  # git is not a reason to stop: the files are there, the commit comes later
            rename(c, "web01", "shop01", run=False)
        else:
            assert "send it again" in rename(c, "web01", "shop01", 500)["detail"]
            assert (c.ws / ".proxer/rename.json").exists()
    monkeypatch.undo()
    if broken == "_secrets":
        m._resume_rename()
    elif broken != "commit":
        assert finished(c, rename(c, "web01", "shop01"))["status"] == "succeeded"
    m.store.commit("later")
    assert not (c.ws / ".proxer/rename.json").exists() and not (c.ws / "vms/web01.yaml").exists()
    assert read(c, "vms/shop01.yaml")["vmid"] == vmid and "web01" not in (c.ws / "jobs/check-web.yaml").read_text()
    assert m.vault.get("inputs/shop01/app/pw") == "stored-here"
    assert set(approvals(c).values()) == {"approved"}
    assert c.get("/api/machine-groups").json()["groups"][0]["machines"] == ["shop01"]
    assert not git(c, "status", "--porcelain").strip()


def test_nothing_else_happens_while_a_rename_is_cut_off(shop, monkeypatch):
    """A new machine could take one of the two names, and going on would write over its file."""
    c = shop
    m = c.main
    with monkeypatch.context() as patch:
        patch.setattr(m.renamer, "_workspace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
        rename(c, "web01", "shop01", 500)
        m._resume_rename()  # the next start fails as well
    monkeypatch.undo()
    for r in (c.put("/api/vms/shop01", json=vm("shop01", 60)), c.delete("/api/vms/db01"), start(c, "plan"),
              c.post("/api/hooks/jobs/check-web")):
        assert r.status_code == 409 and "web01 to shop01 once more" in r.json()["detail"], r.text
    with pytest.raises(ValueError, match="was cut off"):
        m.runner.submit("plan", source="schedule")
    assert c.get("/api/vms").status_code == 200
    assert finished(c, rename(c, "web01", "shop01"))["status"] == "succeeded"
    assert start(c, "plan").status_code == 200


def test_the_run_of_a_rename_is_not_lost(shop, monkeypatch):
    c = shop
    m = c.main

    class Stop(BaseException):
        """Proxer is killed between the commit and the run."""

    def kill(*a, **k):
        raise Stop

    with monkeypatch.context() as patch:
        patch.setattr(m.runner, "submit", kill)
        with pytest.raises(Stop):
            m.renamer.rename("web01", "shop01", "user:admin", lambda msg: m._commit(None, msg))
    monkeypatch.undo()
    assert (c.ws / ".proxer/rename.json").exists()
    m._resume_rename()
    job = next(j for j in m.runner.all() if j.action == "vm-rename")
    assert finished(c, {"run": {"id": job.id}})["status"] == "succeeded"
    assert ("shop01.example.com", "A", "10.0.0.11") in records(c) and not (c.ws / ".proxer/rename.json").exists()


def test_an_unreadable_state_file_stops_a_rename_before_it_begins(shop):
    c = shop
    group(c, ["web01"], "read")
    path = c.main.access.path
    good = path.read_text()
    path.write_text("{")
    assert "nothing was renamed" in rename(c, "web01", "shop01", 500)["detail"]
    assert (c.ws / "vms/web01.yaml").exists() and not (c.ws / ".proxer/rename.json").exists()
    path.write_text(good)
    rename(c, "web01", "shop01", run=False)


def test_a_foreign_record_keeps_the_old_name_alive(shop):
    c = shop
    c.cf.records.append({"id": "f1", "name": "shop01.example.com", "type": "A", "content": "10.0.0.99", "ttl": 1,
                         "comment": "by hand"})
    job = finished(c, rename(c, "web01", "shop01"))
    assert job["status"] == "failed" and "not Proxer's is in the way" in "\n".join(job["log"])
    assert {("web01.example.com", "A", "10.0.0.11"), ("shop01.example.com", "A", "10.0.0.99")} <= records(c)
    c.cf.records = [r for r in c.cf.records if r["id"] != "f1"]
    again = c.post(f"/api/jobs/{job['id']}/rerun").json()
    assert finished(c, {"run": again})["status"] == "succeeded"
    assert "web01.example.com" not in {n for n, _, _ in records(c)}


def test_a_failed_cloud_init_drive_is_made_by_the_next_run(shop, monkeypatch):
    c = shop
    m = c.main
    vmid = m.store.get_vm("web01").vmid
    from proxer.proxmox import ProxmoxClient, ProxmoxError
    real, seen = ProxmoxClient.put, []

    def put_(self, path, **kw):
        if path.endswith("/cloudinit"):
            seen.append(path)
            if len(seen) == 1:
                raise ProxmoxError("storage is full")
        return real(self, path, **kw)

    monkeypatch.setattr(ProxmoxClient, "put", put_)
    job = finished(c, rename(c, "web01", "shop01"))
    assert job["status"] == "failed" and c.pve.vms[vmid]["config"]["name"] == "shop01"
    again = finished(c, {"run": c.post(f"/api/jobs/{job['id']}/rerun").json()})
    assert again["status"] == "succeeded" and len(seen) == 2, again["log"]
    third = finished(c, {"run": c.post(f"/api/jobs/{job['id']}/rerun").json()})
    assert "has its name on Proxmox" in "\n".join(third["log"]) and len(seen) == 2


def test_an_old_run_once_more_means_the_same_machine(shop):
    c = shop
    one = run(c, "check", "web01")
    two = run(c, "power", action="start", machines=["db01", "web01"])
    rename(c, "web01", "tmp01", run=False)
    rename(c, "tmp01", "shop01", run=False)
    add(c, vm("web01", 61))  # another machine has the name now
    c.main.runner.jobs.clear()
    c.main.runner.load()  # and it survives a restart
    r = c.post(f"/api/jobs/{one['id']}/rerun").json()
    assert r["target"] == "shop01"
    finished(c, {"run": r})
    assert c.post(f"/api/jobs/{two['id']}/rerun").json()["options"]["machines"] == ["db01", "shop01"]


def test_what_a_rename_refuses(shop):
    c = shop
    head = git(c, "rev-parse", "HEAD")
    rename(c, "nope", "x", 404)
    rename(c, "web01", "db01", 409)
    for bad in ("Web", "new", "web01", "", "a b", "../x"):
        rename(c, "web01", bad, 422)
    c.main.vault.put("inputs/shop01/app/pw", "left-over", "password", "", "test", env="modules")
    assert "secret store has entries" in rename(c, "web01", "shop01", 409)["detail"]
    c.main.vault.delete("inputs/shop01/app/pw")
    (c.ws / "jobs/broken.yaml").write_text("stages: [web01\n")
    assert "jobs/broken.yaml" in rename(c, "web01", "shop01", 422)["detail"]
    (c.ws / "jobs/broken.yaml").unlink()
    (c.ws / ".proxer/restores").mkdir()
    (c.ws / ".proxer/restores/web01.json").write_text("{}")
    assert "restore" in rename(c, "web01", "shop01", 409)["detail"]
    (c.ws / ".proxer/restores/web01.json").unlink()
    with c.main.runner._lock:
        c.main.runner.jobs["busy"] = busy = type(next(iter(c.main.runner.jobs.values())))(
            id="busy", action="plan", status="running")
    rename(c, "web01", "shop01", 409)
    busy.status = "succeeded"
    assert git(c, "rev-parse", "HEAD") == head and (c.ws / "vms/web01.yaml").exists()


def test_a_new_name_brings_no_rights_of_an_older_machine(shop):
    """A group that lists a name no machine has does not get the machine that takes it."""
    c = shop
    group(c, ["shop01"], "read", "run")
    rename(c, "web01", "shop01", run=False)
    assert c.get("/api/machine-groups").json()["groups"][0]["machines"] == []


def test_a_machine_nobody_can_look_up_keeps_its_name(env, monkeypatch):  # noqa: F811
    add(env, vm("web01", 11))
    monkeypatch.setattr(env.main.engine, "_client_or_none", lambda: None)
    assert "Repair the connection first" in rename(env, "web01", "shop01", 409)["detail"]


def test_a_machine_known_by_its_name_only_is_not_built_twice(env):  # noqa: F811
    c = env
    add(c, vm("web01", 11))
    assert run(c, "apply")["status"] == "succeeded"
    vmid = c.main.store.get_vm("web01").vmid
    spec = read(c, "vms/web01.yaml")
    spec.pop("vmid")
    (c.ws / "vms/web01.yaml").write_text(yaml.safe_dump(spec))
    c.main.store.save_outputs({})
    assert finished(c, rename(c, "web01", "shop01"))["status"] == "succeeded"
    assert read(c, "vms/shop01.yaml")["vmid"] == vmid and c.pve.vms[vmid]["config"]["name"] == "shop01"


def test_rename_a_container_a_host_and_a_machine_that_is_not_built(env):  # noqa: F811
    c = env
    r = c.put("/api/hosts/pi", json={"name": "pi", "address": "10.0.0.40"})
    assert r.status_code == 200, r.text
    c.main.store.save_host_state("pi", {"connected": True, "endpoint": c.main.store.get_host("pi").endpoint})
    assert finished(c, rename(c, "pi", "pi-attic"))["status"] == "succeeded"
    assert c.main.store.host_connected(c.main.store.get_host("pi-attic")) and not (c.ws / "hosts/pi.yaml").exists()
    rename(c, "pi-attic", "pi2", run=False)
    add(c, vm("plan01", 41))
    out = finished(c, rename(c, "plan01", "plan02"))
    assert out["status"] == "succeeded" and "not on Proxmox yet" in "\n".join(out["log"])


def test_a_limited_account_renames_copies_and_tags_nothing(env):  # noqa: F811
    c = env
    add(c, vm("test01", 11))
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    group(c, ["test01"], "read", "run", "delete")
    with _login(c, "olga", "olga-password") as olga:
        for r in (olga.post("/api/machines/test01/rename", json={"name": "x1"}), olga.get("/api/vms/test01/copy"),
                  olga.post("/api/machines/tags", json={"machines": ["test01"], "add": ["web"]}),
                  start(olga, "vm-rename", "test01", old="prod01")):
            assert r.status_code == 403, r.text


# --- a copy ------------------------------------------------------------------------------------------------
def test_a_copy_has_nothing_that_only_one_machine_can_have(shop):
    c = shop
    c.put("/api/subnets/lan", json={"id": "lan", "cidr": "10.0.0.0/24", "gateway": "10.0.0.1",
                                    "ranges": ["10.0.0.100-10.0.0.150"]})
    spec = c.get("/api/vms/web01").json()["vm"]
    body = {k: spec[k] for k in ("name", "vmid", "networks", "tags", "image", "disk", "baseline")}
    body["networks"][0]["mac"] = "BC:24:11:00:00:01"
    add(c, {**body, "dns_names": ["www"], "modules": [
        {"id": "app", "inputs": {}}, {"id": "compose-app", "inputs": {"env_secret": "shared/db"}}]})
    out = c.get("/api/vms/web01/copy").json()
    draft, notes = out["vm"], "\n".join(out["notes"])
    assert draft["name"] == "web02" and draft["tags"] == ["web"] and draft["dns_names"] == []
    assert not {"vmid"} & draft.keys() and "mac" not in draft["networks"][0] and "address" not in draft["networks"][0]
    assert draft["networks"][0]["subnet"] == "lan"
    assert "stored-here" not in json.dumps(out) and "app/pw" in notes and "shared/db" in notes and "www" in notes
    assert "check-web" in notes  # it names web01, so it leaves the copy out
    r = c.post("/api/vms", json=draft)
    assert r.status_code == 201, r.text
    assert r.json()["vm"]["networks"][0]["address"] == "10.0.0.100/24"
    assert c.main.vault.get("inputs/web02/app/pw") is None
    assert c.get("/api/vms/web01/copy").json()["vm"]["name"] == "web03"
    assert c.get("/api/vms/nope/copy").status_code == 404


def test_a_copy_inherits_no_right_to_a_secret(shop):
    """Whoever saves the copy needs the rights themselves; nobody else's approval is taken over."""
    c = shop
    c.post("/api/secret-envs", json={"id": "prod", "name": "Prod", "jobs": True, "access": []})
    c.post("/api/secrets", json={"name": "prod/db", "value": "example", "env": "prod"})
    add(c, vm("one", 31, modules=[{"id": "compose-app", "inputs": {"env_secret": "prod/db"}}]))
    add(c, vm("two", 32, modules=[{"id": "app", "inputs": {}}]))
    assert c.put("/api/modules/app", json=leak("{{ secret('prod/db') }}")).status_code == 200
    with _login(c, "olga", "olga-password") as olga:
        draft = olga.get("/api/vms/one/copy").json()["vm"]
        draft["networks"] = [{"mode": "dhcp"}]
        assert olga.post("/api/vms", json=draft).status_code == 403
        draft = olga.get("/api/vms/two/copy").json()["vm"]
        draft["networks"] = [{"mode": "dhcp"}]
        assert olga.post("/api/vms", json=draft).status_code == 201
        assert approvals(c)[draft["name"], "app", "prod/db"] == "missing"


# --- several at once -----------------------------------------------------------------------------------------
@pytest.fixture
def three(env):  # noqa: F811
    c = env
    for i, n in enumerate(("test01", "test02", "prod01")):
        add(c, vm(n, 11 + i))
    assert run(c, "deploy")["status"] == "succeeded"
    c.guests.clear()
    return c


def state(c, name: str) -> str:
    return c.pve.vms[c.main.store.get_vm(name).vmid]["status"]


def test_one_run_for_several_machines(three):
    c = three
    j = run(c, "power", action="stop", machines=["test01", "test02", "test01"])
    assert j["status"] == "succeeded" and j["machines"] == ["test01", "test02"], j["log"]
    assert [state(c, n) for n in ("test01", "test02", "prod01")] == ["stopped", "stopped", "running"]
    # one that cannot do it does not stop the others, and the run says so
    c.pve.vms.pop(c.main.store.get_vm("test01").vmid)
    j = run(c, "power", action="start", machines=["test01", "test02"])
    assert j["status"] == "failed" and state(c, "test02") == "running"
    j = run(c, "configure", machines=["test02", "prod01"])
    assert j["status"] == "succeeded" and set(c.guests) == {"test02", "prod01"}
    c.guests.clear()
    run(c, "updates", machines=["prod01"], vulns=False)
    assert set(c.guests) == {"prod01"}
    entry = next(e for e in c.get("/api/audit").json()["entries"] if e.get("run") == j["id"])
    assert "test02, prod01" in entry["detail"] and entry["names"] == ["test02", "prod01"]


def test_what_several_machines_refuse(three):
    c = three
    assert start(c, "power", None, action="stop", machines=["test01", "gone"]).status_code == 422
    assert start(c, "power", "test01", action="stop", machines=["test02"]).status_code == 422
    assert start(c, "configure", None, machines=[]).status_code == 422
    assert start(c, "drift", None, machines=["test01"]).status_code == 422
    assert state(c, "test01") == "running"
    step = {"name": "s", "action": "power", "hosts": {"all": True}, "options": {"machines": ["test01"]}}
    r = c.put("/api/job-defs/x", json={"id": "x", "stages": [{"name": "s", "steps": [step]}]})
    assert r.status_code == 422 and "host scope" in r.text


def test_rights_hold_for_every_one_of_several(three):
    c = three
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    group(c, ["test01"], "read", "run")
    group(c, ["test02"], "read", gid="look")
    with _login(c, "olga", "olga-password") as olga:
        for names in (["test01", "prod01"], ["test01", "test02"]):  # not hers, only to look at
            assert start(olga, "power", None, action="stop", machines=names).status_code == 403
        assert state(c, "test01") == "running"
        assert start(olga, "configure").status_code == 403
        assert done(olga, start(olga, "power", None, action="stop", machines=["test01"]))["status"] == "succeeded"
        assert start(olga, "power", None, action="stop", machines=["gone"]).status_code == 403  # not: is it there?
    assert state(c, "test01") == "stopped" and state(c, "prod01") == "running"


def test_tags_of_several_machines_are_one_commit(three):
    c = three
    assert c.put("/api/hosts/pi", json={"name": "pi", "address": "10.0.0.40", "tags": ["old"]}).status_code == 200
    head = git(c, "rev-parse", "HEAD").strip()
    r = c.post("/api/machines/tags", json={"machines": ["test01", "pi"], "add": ["Web"], "remove": ["old"]})
    assert r.status_code == 200 and r.json()["changed"] == ["test01", "pi"], r.text
    assert read(c, "vms/test01.yaml")["tags"] == ["web"] and read(c, "hosts/pi.yaml")["tags"] == ["web"]
    assert git(c, "rev-list", "--count", f"{head}..HEAD").strip() == "1"
    assert c.post("/api/machines/tags", json={"machines": ["test01"], "add": ["web"]}).json()["changed"] == []
    for bad, status in (({"machines": ["test01", "gone"], "add": ["x"]}, 404), ({"machines": ["test01"]}, 422),
                        ({"machines": ["test01"], "add": ["x"], "remove": ["x"]}, 422),
                        ({"machines": ["test01"], "add": ["a b"]}, 422), ({"machines": [], "add": ["x"]}, 422)):
        assert c.post("/api/machines/tags", json=bad).status_code == status, bad
    assert read(c, "vms/test01.yaml")["tags"] == ["web"]


def test_a_copy_does_not_link_to_the_page_of_the_first(shop):
    for web, kept in (("https://cloud.lab.example", None), ("https://{address}:8443", "https://{address}:8443")):
        store = shop.main.store
        store.save_vm(store.get_vm("web01").model_copy(update={"web": web}))
        assert shop.get("/api/vms/web01/copy").json()["vm"].get("web") == kept
