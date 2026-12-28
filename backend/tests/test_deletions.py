"""Deletions of a token that wait for a person: what counts as one, who decides, and that exactly that happens."""
from __future__ import annotations

import json
import time
from typing import get_args

import pytest
from fastapi.testclient import TestClient
from test_access import group
from test_api import env, run  # noqa: F401 - env is a pytest fixture
from test_backups import SETUP, pbs, ready  # noqa: F401
from test_name_jobs import both, dns, job_with, put, rec  # noqa: F401
from test_security import _login

from proxer import auditlog, deletions
from proxer.models import JobDefAction

VM = {"name": "web01", "networks": [{"mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"}]}


def client(c, name="agent", scope="write", **more):
    r = c.post("/api/tokens", json={"name": name, "scope": scope, **more})
    assert r.status_code == 200, r.text
    api = TestClient(c.main.app)
    api.headers["Authorization"] = f"Bearer {r.json()['token']}"
    return api


def start(c, act, target=None, **options):
    return c.post("/api/jobs", json={"action": act, "target": target, "options": options})


def waits(r) -> str:
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "waiting_for_approval"
    return r.json()["id"]


def approve(c, i):
    r = c.post(f"/api/deletions/{i}/approve")
    assert r.status_code == 200, r.text
    return r.json()


def ended(c, run_id):
    for _ in range(400):
        j = c.get(f"/api/jobs/{run_id}").json()
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.02)
    raise AssertionError("the run did not end")


@pytest.fixture
def built(env):  # noqa: F811
    assert env.put("/api/vms/web01", json=VM).status_code == 200
    assert run(env, "apply")["status"] == "succeeded"
    assert 100 in env.pve.vms
    return env


# --- the tables ------------------------------------------------------------------------------------
def test_every_writing_route_and_action_is_sorted(env):  # noqa: F811
    from fastapi.routing import APIRoute
    writing = {f"{m} {r.path}" for r in env.main.app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/")
               for m in r.methods - {"GET", "HEAD", "OPTIONS"}}
    tables = {"DELETES": set(deletions.DELETES), "MAY_DELETE": set(deletions.MAY_DELETE), "KEEPS": deletions.KEEPS,
              "ACCOUNTS": deletions.ACCOUNTS, "NOT_RECORDED": set(auditlog.NOT_RECORDED)}
    known = [r for t in tables.values() for r in t]
    assert not (missing := sorted(writing - set(known))), (
        "does this route delete something? Add it to DELETES, MAY_DELETE or KEEPS in proxer/deletions.py (and to the "
        f"rules in docs/hermes.md when it does): {missing}")
    assert not (gone := set(known) - writing), f"deletions.py names routes that do not exist: {gone}"
    assert not [r for r in known if known.count(r) > 1]
    assert not [r for r in writing if r.startswith("DELETE ") and r in deletions.KEEPS]

    actions = {*get_args(env.main.runner.submit.__globals__["Action"]), *get_args(JobDefAction)} - {"pipeline"}
    sorted_ = [*deletions.RUN_DELETES, *deletions.RUN_MAY_DELETE, *deletions.RUN_KEEPS]
    assert actions == set(sorted_), "does this action delete something? Sort it into RUN_* in proxer/deletions.py"
    assert len(sorted_) == len(set(sorted_))
    # what nobody sorted counts as deleting
    assert deletions.run_deletes("something-new", {})


def test_the_hermes_rules_ask_for_the_same(env):  # noqa: F811
    """docs/hermes.md asks for the tools of what is in DELETES, so both lists stay one definition."""
    from test_docs_hermes import verdict

    from proxer import mcp
    for t in mcp.TOOLS:
        route, _ = auditlog.find(t.method, t.sample)
        if route in deletions.DELETES:
            assert verdict(t.name) == "ask", t.name
    for action in deletions.RUN_DELETES | deletions.RUN_MAY_DELETE - {"apply", "deploy"}:
        assert verdict("start_job", action=action) == "ask", action


# --- who is asked ----------------------------------------------------------------------------------
def test_only_tokens_that_say_so(built):
    c = built
    old = client(c, "ci", approve_deletes=False)
    f = c.main.tokens.path
    data = json.loads(f.read_text())
    del data["ci"]["approve_deletes"]  # a token from before this existed
    f.write_text(json.dumps(data))
    assert {t["name"]: t["approve_deletes"] for t in c.get("/api/tokens").json()} == {"ci": False}
    assert old.get("/api/auth/me").json()["approve_deletes"] is False
    assert old.delete("/api/vms/web01").status_code == 200
    # a new one asks, unless it only reads or somebody decided otherwise
    client(c, "agent"), client(c, "reader", "read"), client(c, "boss", "admin")
    assert {t["name"]: t["approve_deletes"] for t in c.get("/api/tokens").json()} == {
        "ci": False, "agent": True, "reader": False, "boss": True}
    assert c.put("/api/tokens/ci", json={"approve_deletes": True}).status_code == 200
    assert c.put("/api/tokens/nobody", json={"approve_deletes": True}).status_code == 404
    c.put("/api/vms/web01", json=VM)
    waits(old.delete("/api/vms/web01"))
    assert c.delete("/api/vms/web01").status_code == 200  # a person deletes at once


def test_create_and_change_need_nobody(env):  # noqa: F811
    c = env
    api = client(c)
    assert api.put("/api/vms/web01", json=VM).status_code == 200
    assert api.put("/api/vms/web01", json={**VM, "cores": 4}).status_code == 200
    j = start(api, "deploy", "web01")
    assert j.status_code == 200 and ended(c, j.json()["id"])["status"] == "succeeded"
    ended(c, start(api, "power", "web01", action="stop").json()["id"])
    assert c.get("/api/deletions").json() == []


# --- the way of a deletion -------------------------------------------------------------------------
def test_approved_once_exactly_that_runs(built):
    c, api = built, client(built)
    i = waits(start(api, "destroy", "web01"))
    assert waits(start(api, "destroy", "web01")) == i  # asked again: the same one
    d = c.get("/api/deletions").json()
    assert [x["id"] for x in d] == [i] and d[0]["can_decide"] and d[0]["title"] == "Destroy web01 on Proxmox"
    assert "VM 100" in d[0]["lines"][0] and "GB on" in d[0]["lines"][0]
    assert 100 in c.pve.vms and not [r for r in c.get("/api/jobs").json() if r["action"] == "destroy"]
    done = approve(c, i)
    assert done["status"] == "done" and done["decided_by"] == "user:admin"
    j = ended(c, done["run"])
    assert (j["action"], j["target"], j["actor"], j["status"]) == ("destroy", "web01", "token:agent", "succeeded")
    assert 100 not in c.pve.vms
    assert c.post(f"/api/deletions/{i}/approve").status_code == 409  # not a second time
    assert api.get(f"/api/deletions/{i}").json()["run"] == done["run"]
    kept = json.loads((c.ws / ".proxer" / deletions.FILE_NAME).read_text())
    assert "body" not in kept[0]
    assert (c.ws / ".proxer" / deletions.FILE_NAME).stat().st_mode & 0o777 == 0o600


def test_rejected_and_expired_do_nothing(built, monkeypatch):
    c, api = built, client(built)
    i = waits(api.delete("/api/vms/web01"))
    assert c.post(f"/api/deletions/{i}/reject").json()["status"] == "rejected"
    assert c.post(f"/api/deletions/{i}/approve").status_code == 409
    again = waits(api.delete("/api/vms/web01"))
    assert again != i
    now = time.time()
    monkeypatch.setattr(deletions.time, "time", lambda: now + deletions.WAIT_HOURS * 3600 + 60)
    assert c.main.deletions.get(again)["status"] == "expired"
    assert c.main.deletions.move(again, "waiting", status="running") is None
    monkeypatch.undo()
    assert c.get("/api/vms/web01").status_code == 200


def test_another_machine_by_then_is_not_destroyed(built):
    c, api = built, client(built)
    i = waits(start(api, "destroy", "web01"))
    c.pve.vms[100]["config"]["scsi10"] = "local-lvm:vm-100-disk-9,size=50G"  # it has another disk now
    assert approve(c, i)["status"] == "changed"
    assert 100 in c.pve.vms
    gone = waits(api.delete("/api/vms/web01"))
    assert c.put("/api/vms/web01", json={**VM, "cores": 8}).status_code == 200
    assert approve(c, gone)["status"] == "changed" and c.get("/api/vms/web01").status_code == 200


def test_replacements_of_the_plan(built):
    c, api = built, client(built)
    r = start(api, "deploy", "web01", allow_replace=True)
    assert r.status_code == 409 and "needs no approval" in r.json()["detail"]  # nobody is asked for nothing
    c.put("/api/vms/web01", json={**VM, "disk": {"storage": "tank"}})
    i = waits(start(api, "apply", "web01", allow_replace=True))
    lines = c.get(f"/api/deletions/{i}").json()["lines"]
    assert "destroyed and built again" in lines[0] and "Lost disks: scsi0" in lines[0]
    c.put("/api/vms/web01", json={**VM, "disk": {"storage": "other"}})
    assert approve(c, i)["status"] == "changed"


def test_another_run_in_the_way_keeps_it_waiting(built, monkeypatch):
    from proxer.jobs import JobBusy
    c, api = built, client(built)
    i = waits(start(api, "destroy", "web01"))
    with monkeypatch.context() as m:
        m.setattr(c.main.runner, "submit", lambda *a, **k: (_ for _ in ()).throw(JobBusy()))
        assert c.post(f"/api/deletions/{i}/approve").status_code == 409
    assert c.get(f"/api/deletions/{i}").json()["status"] == "waiting"
    assert approve(c, i)["status"] == "done"


def test_an_approved_run_does_not_queue(built, monkeypatch):
    """Behind other runs it could meet another machine than the one that was shown."""
    c = built
    i = waits(client(c).post("/api/jobs", json={"action": "destroy", "target": "web01", "options": {}, "queue": True}))
    with monkeypatch.context() as m:
        m.setattr(c.main.runner, "_ready", lambda new=None: [])
        assert c.post(f"/api/deletions/{i}/approve").status_code == 409
    assert c.main.runner.waiting() == [] and 100 in c.pve.vms
    assert c.get(f"/api/deletions/{i}").json()["status"] == "waiting"
    assert ended(c, approve(c, i)["run"])["status"] == "succeeded"


def test_proxmox_away_means_no_question(built, monkeypatch):
    from proxer.proxmox import ProxmoxError
    c, api = built, client(built)

    def broken(*_):
        raise ProxmoxError("no route")
    monkeypatch.setattr(c.main.engine, "plan", broken)
    assert start(api, "destroy", "web01").status_code == 503
    assert c.get("/api/deletions").json() == []


def test_a_restart_does_not_send_it_again(built):
    c, api = built, client(built)
    i = waits(api.delete("/api/vms/web01"))
    c.main.deletions.move(i, "waiting", status="running")
    c.main.deletions.start()
    d = c.get(f"/api/deletions/{i}").json()
    assert d["status"] == "failed" and "stopped" in d["error"]


# --- who decides -----------------------------------------------------------------------------------
def test_only_a_person_with_the_right_decides(built):
    c, api = built, client(built)
    boss = client(c, "boss", "admin", approve_deletes=False)
    i = waits(api.delete("/api/vms/web01"))
    for t in (api, boss):
        for what in ("approve", "reject"):
            assert t.post(f"/api/deletions/{i}/{what}").status_code in (403, 404)
    assert boss.get("/api/deletions").json() == []  # a token sees its own only
    for name, role in (("vera", "viewer"), ("olga", "operator")):
        c.post("/api/users", json={"name": name, "password": "long-password", "role": role})
    with _login(c, "vera", "long-password") as vera:
        assert not vera.get("/api/deletions").json()[0]["can_decide"]
        assert vera.post(f"/api/deletions/{i}/approve").status_code == 403
    group(c, ["web01"], "read", "run", "delete", subject="user:olga")
    with _login(c, "olga", "long-password") as olga:  # limited to some machines
        assert olga.get("/api/deletions").json() == []
        assert olga.post(f"/api/deletions/{i}/approve").status_code == 403
        c.post("/api/machine-groups/limit", json={"subject": "user:olga", "limited": False})
        assert olga.post(f"/api/deletions/{i}/approve").json()["status"] == "done"


def test_who_decides_about_a_secret(env):  # noqa: F811
    """Whoever could delete it: the role does not count, the access to its environment does."""
    c = env
    api = client(c, "keeper", "secrets")
    c.put("/api/secret-envs/default", json={"name": "General", "access": [
        {"subject": "token:keeper", "level": "write"}, {"subject": "user:vera", "level": "write"},
        {"subject": "user:lisa", "level": "list"}]})
    for name, role in (("vera", "viewer"), ("lisa", "operator"), ("olga", "operator")):
        c.post("/api/users", json={"name": name, "password": "long-password", "role": role})
    c.post("/api/secrets", json={"name": "db", "value": "synthetic-1", "env": "default"})
    i = waits(api.delete("/api/secrets/db"))
    with _login(c, "olga", "long-password") as olga:
        assert olga.get("/api/deletions").json() == []
        assert olga.get(f"/api/deletions/{i}").status_code == 404
        assert olga.post(f"/api/deletions/{i}/approve").status_code == 404
    with _login(c, "lisa", "long-password") as lisa:
        assert lisa.get(f"/api/deletions/{i}").json()["can_decide"] is False
        assert lisa.post(f"/api/deletions/{i}/reject").status_code == 403
    # another value within the same second is another secret
    c.put("/api/secrets/db", json={"value": "synthetic-2"})
    with _login(c, "vera", "long-password") as vera:
        assert vera.post(f"/api/deletions/{i}/approve").json()["status"] == "changed"
        assert c.get("/api/secrets/db").status_code == 200
        i = waits(api.delete("/api/secrets/db"))
        assert vera.post(f"/api/deletions/{i}/approve").json()["status"] == "done"
    assert c.get("/api/secrets/db").status_code == 404


def test_a_secret_that_moved_is_decided_again(env):  # noqa: F811
    """Who may decide depends on its environment, so another one makes the request stale."""
    c = env
    api = client(c, "boss", "admin")
    c.post("/api/secret-envs", json={"id": "ci", "name": "CI"})
    c.post("/api/secrets", json={"name": "db", "value": "synthetic-1", "env": "default"})
    i = waits(api.post("/api/secret-approvals/revoke", json={"place": "_baseline", "module": "x", "secret": "db"}))
    assert c.put("/api/secrets/db", json={"env": "ci"}).status_code == 200
    assert approve(c, i)["status"] == "changed"


def test_a_token_cannot_free_itself(env):  # noqa: F811
    boss = client(env, "boss", "admin")
    for method, path, body in (
            ("PUT", "/api/tokens/boss", {"approve_deletes": False}), ("POST", "/api/tokens", {"name": "x"}),
            ("POST", "/api/users", {"name": "eve", "password": "long-password", "role": "admin"}),
            ("DELETE", "/api/tokens/boss", None)):
        r = boss.request(method, path, json=body)
        assert r.status_code == 403 and "logged in" in r.json()["detail"], path


def test_a_revoked_token_takes_its_requests_along(built):
    c, api = built, client(built)
    i = waits(api.delete("/api/vms/web01"))
    c.delete("/api/tokens/agent")
    client(c)  # another one with its name
    assert approve(c, i)["status"] == "changed" and c.get("/api/vms/web01").status_code == 200


def test_a_new_token_of_the_same_name_is_another_one(built, monkeypatch):
    c, api = built, client(built)
    i = waits(api.delete("/api/vms/web01"))
    c.delete("/api/tokens/agent")
    again = client(c)
    assert again.get("/api/deletions").json() == []
    assert waits(again.delete("/api/vms/web01")) != i
    real = deletions.send

    async def swapped(app, d, body, by):  # revoked and made again after the last look
        return await real(app, {**d, "token_created": 1.0}, body, by)
    monkeypatch.setattr("proxer.deletions_api.send", swapped)
    j = waits(again.delete("/api/vms/web01"))
    assert approve(c, j)["status"] == "failed" and c.get("/api/vms/web01").status_code == 200


def test_a_lookup_puts_no_old_setting_back(tmp_path, monkeypatch):
    """The command line changes a token while the service is writing down when it was used."""
    from proxer.auth import TokenStore
    service, cli = TokenStore(tmp_path / "t.json"), TokenStore(tmp_path / "t.json")
    tok = service.create("agent")
    used = service._used
    monkeypatch.setattr(service, "_used", lambda *a: (cli.set_approve_deletes("agent", True), used(*a)))
    assert service.lookup(tok) and cli.get("agent")["approve_deletes"] and cli.get("agent")["last_used"]


def test_a_new_disk_of_a_forgotten_machine_counts(built):
    c, api = built, client(built)
    c.delete("/api/vms/web01")
    i = waits(start(api, "apply", allow_destroy=True))
    assert any("Disks: scsi0" in x for x in c.get(f"/api/deletions/{i}").json()["lines"])
    c.pve.vms[100]["config"]["scsi11"] = "local-lvm:vm-100-disk-9,size=50G"
    assert approve(c, i)["status"] == "changed" and 100 in c.pve.vms


def test_a_limited_token_learns_nothing_about_other_machines(built):
    c = built
    c.put("/api/vms/other", json={**VM, "name": "other", "networks": [{"mode": "dhcp"}]})
    api = client(c)
    group(c, ["other"], "read", "run", subject="token:agent")
    r = start(api, "destroy", "web01")
    assert r.status_code == 403 and "disk" not in r.text.lower()
    assert start(api, "destroy", "other").status_code == 403  # not without the right to delete
    assert c.get("/api/deletions").json() == []


# --- ways around it --------------------------------------------------------------------------------
def test_repeating_a_destroy_run(built):
    c, api = built, client(built)
    first = run(c, "destroy", "web01")
    assert run(c, "apply")["status"] == "succeeded"
    i = waits(api.post(f"/api/jobs/{first['id']}/rerun"))
    done = approve(c, i)
    assert ended(c, done["run"])["action"] == "destroy" and 100 not in c.pve.vms
    plan = run(c, "plan")
    assert api.post(f"/api/jobs/{plan['id']}/rerun").status_code == 200


def test_a_job_that_removes(both):  # noqa: F811
    c, api = both, client(both)
    put(c, dns())
    job_with(c, rec("a", "10.0.0.1"), rec("b", "10.0.0.2"))
    assert run(c, "dns-apply", "cf")["status"] == "succeeded"
    r = start(api, "dns-apply", "cf")
    assert r.status_code == 409 and "delete = false" in r.json()["detail"]
    ended(c, start(api, "dns-apply", "cf", delete=False).json()["id"])
    # a step that goes takes its record with it
    jd = c.get("/api/job-defs/names").json()["job"]
    fewer = json.loads(json.dumps(jd))
    dropped = fewer["stages"][0]["steps"].pop()
    waits(api.put("/api/job-defs/names", json=fewer))
    waits(api.post("/api/job-defs/names/step", json={"step": dropped, "options": None}))
    assert c.put("/api/job-defs/names", json=fewer).status_code == 200
    i = waits(start(api, "dns-apply", "cf"))
    assert ["b.example.com" in x for x in c.get(f"/api/deletions/{i}").json()["lines"]] == [True]
    # a job with such a step: running it asks, saving it asks once it would start by itself
    tidy = {"name": "tidy", "action": "dns-apply", "target": "cf"}
    clean = {"id": "clean", "stages": [{"name": "x", "steps": [tidy]}]}
    assert api.put("/api/job-defs/clean", json=clean).status_code == 200
    waits(api.post("/api/job-defs/clean/run"))
    assert api.post("/api/job-defs/clean/token").status_code == 403
    nightly = {**clean, "triggers": {"schedules": ["0 3 * * *"]}}
    s = waits(api.put("/api/job-defs/clean", json=nightly))
    assert "schedule 0 3 * * *" in c.get(f"/api/deletions/{s}").json()["lines"][0]
    assert approve(c, s)["status"] == "done"
    assert c.get("/api/job-defs/clean").json()["job"]["triggers"]["schedules"] == ["0 3 * * *"]
    assert api.put("/api/job-defs/clean", json={**nightly, "description": "x"}).status_code == 200  # as approved
    done = approve(c, i)
    assert ended(c, done["run"])["status"] == "succeeded"
    assert {r["name"] for r in c.cf.records} == {"a.example.com"}


def test_another_name_in_a_step_is_asked_about(both):  # noqa: F811
    """The record or host of the old name is not wanted any more; other values for the same name are a change."""
    c, api = both, client(both)
    put(c, dns())
    jd = job_with(c, rec("a", "10.0.0.1"))["job"]
    step = jd["stages"][0]["steps"][0]
    assert api.post("/api/job-defs/names/step", json={
        "step": step, "options": {"name": "a", "value": "10.0.0.9"}}).status_code == 200
    step["options"] = {"name": "a", "value": "10.0.0.9"}
    i = waits(api.post("/api/job-defs/names/step", json={"step": step, "options": {"name": "c", "value": "10.0.0.9"}}))
    assert any("DNS record a" in x for x in c.get(f"/api/deletions/{i}").json()["lines"])
    other = json.loads(json.dumps(jd))
    other["stages"][0]["steps"][0]["options"] = {"name": "c", "value": "10.0.0.9"}
    waits(api.put("/api/job-defs/names", json=other))
    more = json.loads(json.dumps(jd))
    more["stages"][0]["steps"].append({**step, "name": "new", "options": {"name": "c", "value": "10.0.0.1"}})
    assert api.put("/api/job-defs/names", json=more).status_code == 200  # one more takes nothing away


def test_other_retention_in_a_job_is_asked_about(ready):  # noqa: F811
    """Even without a schedule of its own: any other pbs-apply takes the rules over."""
    c, api = ready, client(ready)
    assert c.post("/api/backups/setup", json=SETUP).status_code == 201
    assert c.delete("/api/job-defs/backup-setup").status_code == 200  # its rules are in the connection now
    keep = c.main.store.get_integration("pbs").config["keep"]

    def rules(**k):
        return {"id": "rules", "stages": [{"name": "s", "steps": [
            {"name": "rules", "action": "pbs-apply", "target": "pbs", "options": {"keep": k}}]}]}
    i = waits(api.put("/api/job-defs/rules", json=rules(daily=1)))
    assert any(x.startswith("New rules: 1 daily") for x in c.get(f"/api/deletions/{i}").json()["lines"])
    assert api.put("/api/job-defs/rules", json=rules(**keep)).status_code == 200


def test_loose_values_do_not_slip_through(env):  # noqa: F811
    api = client(env)
    for v in ("true", "1", "yes", "on"):
        waits(api.post(f"/api/hub/upload?replace={v}", content=b"x" + v.encode()))
        waits(api.post("/api/hub/app-sets/x/install", json={"version": v, "replace": v}))
    assert api.post("/api/hub/upload?replace=false", content=b"x").status_code != 202
    assert api.post("/api/hub/upload?replace=1", content=b"x" * (deletions.MAX_BODY + 1)).status_code == 413
    assert api.delete("/api/vms/nobody").status_code == 404


def test_there_is_an_end_to_asking(env, monkeypatch):  # noqa: F811
    api = client(env)
    monkeypatch.setattr(deletions, "MAX_WAITING", 2)
    codes = [api.post("/api/hub/app-sets/x/install", json={"version": str(n), "replace": True}).status_code
             for n in range(3)]
    assert codes == [202, 202, 429]


# --- what is told ----------------------------------------------------------------------------------
def test_mcp_says_that_it_waits(built):
    c, api = built, client(built)

    def call(tool, **args):
        r = api.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": tool, "arguments": args}})
        return r.json()["result"]
    out = call("start_job", action="destroy", target="web01")
    assert not out["isError"] and out["structuredContent"]["status"] == "waiting_for_approval"
    i = out["structuredContent"]["id"]
    assert out["structuredContent"]["page"] == "Machines > Rollout > Deletions"  # no address, no link
    s = c.get("/api/settings").json()
    assert c.put("/api/settings", json={**s, "public_url": "https://proxer.lab:8443"}).status_code == 200
    assert call("start_job", action="destroy", target="web01")["structuredContent"]["page"] == \
        "https://proxer.lab:8443/#/rollout/~deletions"
    assert call("get_deletion", id=i)["structuredContent"]["status"] == "waiting"
    assert "Destroy web01" in call("list_deletions")["content"][0]["text"]
    done = approve(c, i)
    ended(c, done["run"])
    assert call("get_deletion", id=i, wait=5)["structuredContent"]["status"] == "done"
    assert not any("deletions/" in t.sample and t.method != "GET" for t in __import__("proxer.mcp").mcp.TOOLS)


def test_audit_and_notification(built, monkeypatch):
    c, api = built, client(built)
    told = []
    monkeypatch.setattr(c.main.notifier, "emit", lambda event, msg: told.append((event, msg)) or [])
    i = waits(start(api, "destroy", "web01"))
    waits(start(api, "destroy", "web01"))
    assert [e for e, _ in told if e == "deletion_waiting"] == ["deletion_waiting"]
    assert "Destroy web01" in told[0][1].title and told[0][1].path == "rollout/~deletions"
    done = approve(c, i)
    ended(c, done["run"])
    gone = waits(api.delete("/api/vms/web01"))
    c.post(f"/api/deletions/{gone}/reject")
    rows = [(e["what"], e["target"], e["actor"], e["outcome"], e.get("detail", ""))
            for e in reversed(c.get("/api/audit").json()["entries"])][-5:]
    assert rows == [
        ("Asked for approval:", "Destroy web01 on Proxmox", "token:agent", "waiting", "waits for approval"),
        ("Started destroy", "web01", "token:agent", "ok", "approved by user:admin"),
        ("Approved:", "Destroy web01 on Proxmox", "user:admin", "ok", "asked for by the token agent"),
        ("Asked for approval:", "Take the machine web01 out of the spec", "token:agent", "waiting",
         "waits for approval"),
        ("Rejected:", "Take the machine web01 out of the spec", "user:admin", "ok", "asked for by the token agent")]


def test_the_command_line(env, capsys, monkeypatch):  # noqa: F811
    from proxer import cli
    assert cli.main(["token", "create", "bot"]) == 0
    assert "waits for a person's approval" in capsys.readouterr().err
    assert cli.main(["token", "create", "nightly", "--deletes", "alone"]) == 0
    assert cli.main(["token", "set", "bot", "--deletes", "alone"]) == 0
    assert cli.main(["token", "set", "nobody", "--deletes", "ask"]) == 1
    assert {t["name"]: t["approve_deletes"] for t in env.main.tokens.list()} == {"bot": False, "nightly": False}


def test_a_rename_between_the_question_and_the_answer(built):
    """What waits names the machine as it was then: it must not hit another one, and a run started again says which
    machine it means now."""
    c, api = built, client(built)
    old = start(c, "destroy", "web01").json()["id"]
    assert ended(c, old)["status"] == "succeeded"
    assert ended(c, start(c, "apply").json()["id"])["status"] == "succeeded"
    i = waits(api.delete("/api/vms/web01"))
    r = api.post("/api/machines/web01/rename", json={"name": "web02"})  # a rename deletes nothing
    assert r.status_code == 200, r.text
    ended(c, r.json()["run"]["id"])
    c.put("/api/vms/web01", json={"name": "web01", "networks": [{"mode": "dhcp"}]})  # another machine with that name
    assert c.post(f"/api/deletions/{i}/approve").json()["status"] == "changed"
    assert {v["vm"]["name"] for v in c.get("/api/vms").json()} == {"web01", "web02"}
    j = waits(api.post(f"/api/jobs/{old}/rerun"))
    d = next(x for x in c.get("/api/deletions").json() if x["id"] == j)
    assert d["title"] == "Destroy web02 on Proxmox" and "VM " in d["lines"][0]
