"""Machine groups (access.py): who may see, run and delete which machines."""
from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient
from test_api import env, run  # noqa: F401
from test_pipelines import wait as wait_job
from test_security import _login

from proxer.access import Access, AccessDenied, check_request, check_run

ALL = ["read", "run", "delete"]


def vm(name: str, ip: int, **kw) -> dict:
    return {"name": name, "networks": [{"mode": "static", "address": f"10.0.0.{ip}/24", "gateway": "10.0.0.1"}],
            "baseline": False, "modules": [{"id": "timezone"}], **kw}


def group(c, machines: list[str], *rights: str, subject: str = "user:olga", gid: str = "test") -> None:
    r = c.put(f"/api/machine-groups/{gid}", json={"name": "Test", "machines": machines,
                                                  "access": [{"subject": subject, "rights": list(rights)}]})
    assert r.status_code == 200, r.text


@pytest.fixture
def team(env):  # noqa: F811
    c = env
    for body in (vm("test01", 11, tags=["web"]), vm("test02", 12), vm("prod01", 21, tags=["web"])):
        assert c.put(f"/api/vms/{body['name']}", json=body).status_code == 200
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    with _login(c, "olga", "olga-password") as olga:
        yield c, olga


def start(c, act: str, target: str | None = None, **options):
    return c.post("/api/jobs", json={"action": act, "target": target, "options": options})


def done(c, r) -> dict:
    assert r.status_code == 200, r.text
    return wait_job(c, r.json()["id"])


def test_without_a_group_nothing_changes(team):
    c, olga = team
    assert olga.get("/api/auth/me").json()["machines"] is None
    assert len(olga.get("/api/vms").json()) == 3
    assert olga.put("/api/vms/new01", json=vm("new01", 31)).status_code == 200
    done(c, start(olga, "plan"))


def test_a_limited_account_sees_its_machines_only(team):
    c, olga = team
    c.main.store.save_drift({"checked": 1, "ok": False, "items": [
        {"vm": n, "level": "guest", "module": "timezone"} for n in ("test01", "prod01")]})
    for n in ("test01", "prod01"):
        c.main.store.save_update(n, {"vm": n})
        c.main.engine.space_state.record(n, [{"name": "/", "percent": 90}], None)
    step = {"name": "space", "action": "space-check"}
    jd = {"id": "watch", "name": "about prod01", "stages": [{"name": "s", "steps": [step]}]}
    assert c.put("/api/job-defs/watch", json=jd).status_code == 200
    hidden = done(c, start(c, "deploy", "prod01"))
    c.post("/api/secrets", json={"name": "prod/key", "value": "example"})
    group(c, ["test01"], "read")
    assert olga.get("/api/auth/me").json()["machines"] == {"test01": ["read"]}
    for path in ("vms", "hosts", "status", "plan", "rollout", "open-changes", "drift", "updates", "vulns", "jobs",
                 "job-defs", "service-checks", "space", "sizing", "modules", "modules/timezone",
                 "images", "settings", "baseline",
                 "secrets", "secrets/usage", "secret-approvals", "nodes"):
        r = olga.get(f"/api/{path}")
        assert r.status_code == 200, (path, r.text)
        assert "prod01" not in r.text, path
    assert [m["name"] for m in olga.get("/api/space").json()["machines"]] == ["test01"]
    assert "test01" in olga.get("/api/plan").text and "test01" in olga.get("/api/modules/timezone").text
    # what lists every machine, or what happened to them, is closed
    for path in ("vms/prod01", "vms/prod01/status", "vms/prod01/updates", "files", "files/content?path=vms/prod01.yaml",
                 "history", "variables", "schedules", "import/vms", "guests", "logs", "machine-groups", "certificates",
                 "integrations", "hub", "rollout?vm=prod01"):
        assert olga.get(f"/api/{path}").status_code == 403, path
    for path in (f"jobs/{hidden['id']}", f"jobs/{hidden['id']}/stream"):
        assert olga.get(f"/api/{path}").status_code == 404
    # a machine she may not see and one that is not there look the same
    assert olga.get("/api/vms/prod01").json()["detail"].replace("prod01", "x") == \
        olga.get("/api/vms/x").json()["detail"]


def test_an_environment_grant_does_not_reach_other_machines(team):
    c, olga = team
    c.post("/api/secrets", json={"name": "shared", "value": "example"})
    c.put("/api/vms/prod01", json=vm("prod01", 21, modules=[{"id": "timezone", "inputs": {
        "timezone": "${secret:shared}"}}]))
    for n in ("test01", "prod01"):
        c.main.vault.put(f"inputs/{n}/docker/key", "example", "password", "", "test", env="modules")
    everywhere = [{"subject": "user:olga", "level": "write"}]
    for e, name in (("default", "General"), ("modules", "Modules")):
        assert c.put(f"/api/secret-envs/{e}", json={"name": name, "access": everywhere}).status_code == 200
    assert "inputs/prod01/docker/key" in olga.get("/api/secrets").text
    group(c, ["test01"], "read")
    for path in ("secrets", "secrets/usage", "secrets/audit", "secrets/shared"):
        r = olga.get(f"/api/{path}")
        assert r.status_code == 200 and "prod01" not in r.text, path
        assert path == "secrets/usage" or "shared" in r.text  # only prod01 uses it
    other, own = "/api/secrets/inputs/prod01/docker/key", "/api/secrets/inputs/test01/docker/key"
    assert [olga.get(other).status_code, olga.post(f"{other}/reveal").status_code,
            olga.put(other, json={"value": "x"}).status_code, olga.delete(other).status_code] == [404] * 4
    assert olga.get(own).status_code == 200
    assert olga.put(own, json={"value": "x"}).status_code == 403  # read only
    group(c, ["test01"], "run")
    assert olga.put(own, json={"value": "x"}).status_code == 200
    stolen = vm("test01", 11, tags=["web"], modules=[{"id": "timezone", "inputs": {
        "timezone": "${secret:inputs/prod01/docker/key}"}}])
    r = olga.put("/api/vms/test01", json=stolen)
    assert r.status_code == 403 and "no secret" in r.json()["detail"]


def test_read_run_and_delete_are_separate(team):
    c, olga = team
    body = vm("test01", 11, tags=["web"], cores=4)
    group(c, ["test01"], "read")
    assert olga.put("/api/vms/test01", json=body).status_code == 403
    assert start(olga, "check", "test01").status_code == 403
    size = {"machines": {"test01": {"cores": 2}}}
    assert [m["name"] for m in olga.get("/api/sizing").json()["machines"]] == ["test01"]
    assert olga.post("/api/sizing", json=size).status_code == 403
    assert olga.post("/api/sizing", json={"machines": {"prod01": {"cores": 2}}}).status_code == 403
    group(c, ["test01"], "run")
    assert olga.put("/api/vms/test01", json=body).status_code == 200
    j = done(olga, start(olga, "deploy", "test01"))
    assert j["status"] == "succeeded" and j["machines"] == ["test01"]
    assert "prod01" not in json.dumps(j)  # the plan in the log is about this machine only
    for r in (start(olga, "destroy", "test01"), start(olga, "deploy", "test01", allow_replace=True),
              olga.delete("/api/vms/test01")):
        assert r.status_code == 403 and "'delete'" in r.json()["detail"]
    group(c, ["test01"], "delete")  # and not run
    assert start(olga, "deploy", "test01").status_code == 403
    group(c, ["test01"], *ALL)
    assert done(olga, start(olga, "destroy", "test01"))["status"] == "succeeded"
    assert olga.delete("/api/vms/test01").status_code == 200
    # the name is free again and opens nothing
    assert c.put("/api/vms/test01", json=vm("test01", 41)).status_code == 200
    assert olga.get("/api/vms/test01").status_code == 403


def test_runs_check_every_machine_first(team):
    c, olga = team
    group(c, ["test01", "test02"], *ALL)
    for action, target, options in (("deploy", None, {}), ("deploy", "prod01", {}), ("plan", None, {}),
                                    ("drift", None, {}), ("destroy", None, {"all": True}),
                                    ("upgrade", None, {"all": True, "pilot": "test01"}), ("updates", None, {}),
                                    ("power", "prod01", {"action": "stop"}), ("image-build", "ubuntu-24.04", {}),
                                    ("dns-apply", None, {}), ("proxy-apply", None, {}), ("certificate", None, {})):
        assert start(olga, action, target, **options).status_code == 403, action
    assert not c.main.runner.all()
    # running somebody else's run again is starting it
    old = done(c, start(c, "deploy", "prod01"))
    assert olga.post(f"/api/jobs/{old['id']}/rerun").status_code == 404
    mine = done(c, start(c, "check", "test01"))
    assert done(olga, olga.post(f"/api/jobs/{mine['id']}/rerun"))["actor"] == "user:olga"
    group(c, ["test01"], "read")
    assert olga.post(f"/api/jobs/{mine['id']}/rerun").status_code == 403


def job(jid: str, **hosts) -> dict:
    return {"id": jid, "stages": [{"name": "s", "steps": [
        {"name": "x", "action": "configure", "hosts": hosts}]}], "triggers": {"schedules": ["0 3 * * *"]}}


def test_job_definitions_and_schedules(team):
    c, olga = team
    for jid, hosts in (("mine", {"names": ["test01", "test02"]}), ("mixed", {"tags": ["web"]}), ("all", {"all": True})):
        assert c.put(f"/api/job-defs/{jid}", json=job(jid, **hosts)).status_code == 200
    drift = job("infra", names=["test01"])
    drift["stages"][0]["steps"].append({"name": "d", "action": "drift"})
    assert c.put("/api/job-defs/infra", json=drift).status_code == 200
    group(c, ["test01", "test02"], "run")
    assert [j["job"]["id"] for j in olga.get("/api/job-defs").json()["jobs"]] == ["mine"]
    for jid in ("mixed", "all", "infra"):
        assert olga.get(f"/api/job-defs/{jid}").status_code == 404
        assert olga.post(f"/api/job-defs/{jid}/run").status_code == 404
    assert done(olga, olga.post("/api/job-defs/mine/run"))["machines"] == ["test01", "test02"]
    # a schedule runs what somebody with every machine set up; she can set up, change or trigger none
    assert olga.put("/api/job-defs/mine", json=job("mine", names=["prod01"])).status_code == 403
    assert olga.put("/api/job-defs/own", json=job("own", names=["test01"])).status_code == 403
    assert olga.post("/api/job-defs/mine/token").status_code == 403
    assert olga.delete("/api/job-defs/mine").status_code == 403
    # nor pull a machine into one through its tags
    r = olga.put("/api/vms/test02", json=vm("test02", 12, tags=["web"]))
    assert r.status_code == 403 and r.json()["detail"].startswith("tags:")
    # the start of a run is the gate, whoever asks for it
    mixed = c.main.store.get_jobdef("mixed")
    with pytest.raises(AccessDenied):
        c.main.runner.submit_pipeline(mixed, source="schedule", actor="user:olga")
    j = c.main.runner.submit_pipeline(mixed, source="schedule", actor="scheduler")
    assert wait_job(c, j.id)["machines"] == ["prod01", "test01"]
    assert olga.get(f"/api/jobs/{j.id}").status_code == 404


def test_a_job_that_reaches_more_machines_when_it_runs_stops(team):
    c, _ = team
    from proxer.engine import EngineError
    from proxer.jobs import Job
    from proxer.pipelines import run_pipeline

    assert c.put("/api/job-defs/web", json=job("web", tags=["web"])).status_code == 200
    j = Job(id="x", action="pipeline", job_def="web", limited_to={"test01"})
    with pytest.raises(EngineError, match="changed"):
        run_pipeline(j, c.main.engine, c.main.store.get_jobdef("web"), {})
    assert not c.guests


def test_a_machine_stays_the_machine_it_is(team):
    c, olga = team
    group(c, ["test01", "ghost"], *ALL)
    for change in ({"networks": [{"mode": "static", "address": "10.0.0.21/24"}]}, {"vmid": 4242}, {"user": "root"},
                   {"ssh_port": 2222}, {"node": "pve2"}, {"dns_names": ["shop"]}, {"tags": []}, {"imported": True}):
        r = olga.put("/api/vms/test01", json={**vm("test01", 11, tags=["web"]), **change})
        assert r.status_code == 403 and r.json()["detail"].startswith(next(iter(change))), (change, r.text)
    # nor does a preview read somebody else's VM through it
    mine = vm("test01", 11, tags=["web"])
    assert olga.post("/api/plan/preview", json=mine).status_code == 200
    for body in ({**mine, "vmid": 4242}, vm("prod01", 21), vm("ghost", 51)):
        assert olga.post("/api/plan/preview", json=body).status_code == 403
    for r in (olga.post("/api/vms", json=vm("ghost", 51)), olga.put("/api/vms/ghost", json=vm("ghost", 51)),
              olga.put("/api/modules/mine", json={"spec": {"id": "mine", "name": "M", "steps": []}}),
              olga.put("/api/baseline", json={"enabled": False, "modules": []}),
              olga.delete("/api/images/ubuntu-24.04"),
              olga.put("/api/machine-groups/test", json={"machines": ["prod01"]}),
              olga.post("/api/machine-groups/limit", json={"subject": "user:olga", "limited": False})):
        assert r.status_code == 403, r.text
    assert "prod01" not in c.get("/api/machine-groups").text


def test_apps_follow_their_machine(team):
    c, olga = team
    spec = {"id": "note", "name": "Note", "instances": "name", "inputs": {"name": {}, "text": {}},
            "steps": [{"command": {"cmd": "true", "creates": "/"}}],
            "remove": [{"command": {"cmd": "true", "creates": "/"}}]}
    assert c.put("/api/modules/note", json={"spec": spec}).status_code == 200
    aset = {"id": "note", "name": "Note", "version": "1.0.0", "secrets": {"key": {}},
            "ask": {"text": {"type": "string"}},
            "modules": [{"id": "note", "inputs": {"text": "{{ values.text }}{{ secrets.key }}"}}]}
    assert c.put("/api/app-sets/note", json={"spec": aset}).status_code == 200
    c.post("/api/secrets", json={"name": "prod/key", "value": "example-value"})
    app = lambda i, machine, **values: {"app": {"id": i, "set": "note", "machine": machine, "values": values}}  # noqa: E731
    assert c.post("/api/apps", json=app("shop", "prod01")).status_code == 201
    group(c, ["test01"], "read")
    assert olga.post("/api/apps/preview", json=app("mine", "test01")["app"]).json()["ok"]
    assert olga.post("/api/apps", json=app("mine", "test01")).status_code == 403
    group(c, ["test01"], "run")
    assert olga.post("/api/apps", json=app("mine", "test01")).status_code == 201
    # an address reaches connections and names that are not the machine's
    named = app("mine", "test01")
    named["app"]["address"] = {"name": "mine.example.com"}
    assert olga.put("/api/apps/mine", json=named).status_code == 403
    assert olga.post("/api/apps/preview", json=named["app"]).status_code == 403
    # its own generated secret may be used, others not
    uses = [a for a in c.get("/api/secret-approvals").json() if a["place"] == "_app.mine"]
    assert [(a["secret"], a["state"]) for a in uses] == [("inputs/_app.mine/key", "approved")]
    r = olga.put("/api/apps/mine", json=app("mine", "test01", text="${secret:prod/key}"))
    assert r.status_code == 403 and "prod/key" in r.text
    r = olga.put("/api/apps/mine", json=app("mine", "test01", text="${secret:inputs/_app.shop/key}"))
    assert r.status_code == 403
    assert [a["app"]["id"] for a in olga.get("/api/apps").json()["apps"]] == ["mine"]
    for path in ("apps", "app-sets", "app-sets/note", "modules/note", "secrets", "secret-approvals",
                 "usage/machine/test01", "usage/module/note"):
        r = olga.get(f"/api/{path}")
        assert r.status_code == 200 and "shop" not in r.text and "prod01" not in r.text, (path, r.text)
    assert olga.get("/api/apps/shop").status_code == 404 and olga.delete("/api/apps/shop").status_code == 404
    assert olga.post("/api/apps", json=app("other", "prod01")).status_code == 403
    for action in ("app-install", "app-remove"):
        assert start(olga, action, "shop").status_code == 403 and start(olga, action, "ghost").status_code == 403
    assert olga.put("/api/app-sets/note", json={"spec": aset}).status_code == 403
    assert done(olga, start(olga, "app-install", "mine"))["machines"] == ["test01"]


def test_tokens_and_mcp_follow_the_same_rules(team):
    c, _ = team
    tok = c.post("/api/tokens", json={"name": "agent", "scope": "write"}).json()["token"]
    group(c, ["test01"], "run", subject="token:agent")
    with TestClient(c.main.app, headers={"Authorization": f"Bearer {tok}"}) as agent:
        def tool(tool_: str, **args) -> tuple[bool, str]:
            r = agent.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": tool_, "arguments": args}}).json()["result"]
            return bool(r.get("isError")), json.dumps(r)

        err, text = tool("list_vms")
        assert not err and "test01" in text and "prod01" not in text
        assert tool("get_vm", name="prod01")[0]
        assert tool("start_job", action="deploy", target="prod01")[0] and tool("start_job", action="deploy")[0]
        assert start(agent, "deploy").status_code == 403
        done(agent, start(agent, "check", "test01"))
    # a new token with the name of a revoked one inherits nothing
    c.delete("/api/tokens/agent")
    assert "token:agent" not in c.get("/api/machine-groups").text


def test_a_running_job_of_others_is_not_named(team, monkeypatch):
    c, olga = team
    group(c, ["test01"], "run")
    busy = c.main.JobBusy(c.main.Job(id="secretrun", action="deploy", target="prod01", machines=["prod01"]))
    monkeypatch.setattr(c.main.runner, "submit", lambda *a, **kw: (_ for _ in ()).throw(busy))
    r = start(olga, "deploy", "test01")
    assert r.status_code == 409 and r.json()["job"] is None
    assert start(c, "deploy", "test01").json()["job"]["target"] == "prod01"


def test_groups_and_limits(team):
    c, olga = team
    group(c, ["test01"], "read")
    bad = [{"machines": ["../x"]}, {"access": [{"subject": "user:olga", "rights": ["fly"]}]},
           {"access": [{"subject": "user:nobody", "rights": ["read"]}]},
           {"access": [{"subject": "user:admin", "rights": ["read"]}]}, {"access": [{"subject": "user:olga"}]}]
    for body in bad:
        assert c.put("/api/machine-groups/bad", json=body).status_code == 422, body
    # losing the last group never opens the rest
    assert c.delete("/api/machine-groups/test").status_code == 200
    assert olga.get("/api/vms").json() == []
    r = c.post("/api/machine-groups/limit", json={"subject": "user:olga", "limited": False})
    assert r.json() == {"limited": [], "groups": []}
    assert len(olga.get("/api/vms").json()) == 3
    # an admin is never limited, also one who became it later
    group(c, ["test01"], "read")
    c.put("/api/users/olga", json={"role": "admin"})
    with _login(c, "olga", "olga-password") as boss:
        assert len(boss.get("/api/vms").json()) == 3
    c.delete("/api/users/olga")
    assert "olga" not in c.get("/api/machine-groups").text


def test_an_unreadable_file_opens_nothing(tmp_path):
    f = tmp_path / "machine-groups.json"
    a = Access(f, lambda s: s == "user:admin")
    assert a.machines("user:olga") is None  # no file: nobody is limited
    for text in ("{", "[]", '{"limited": ["user:olga"], "groups": {"x": {}}}', '{"limited": 1, "groups": {}}'):
        f.write_text(text)
        assert a.machines("user:olga") == {} and a.machines("user:admin") is None
        assert a.machines("scheduler") is None
    f.write_text("{")
    with pytest.raises(ValueError):
        a.save_group("x", "", [], [])
    a.forget(subject="user:olga")
    assert f.read_text() == "{"


def test_every_route_is_open_filtered_or_closed_on_purpose(env):  # noqa: F811
    """The routes a limited account reaches, spelled out: a new one is closed until it is added here."""
    routes = {(m, r.path) for r in env.main.app.routes for m in getattr(r, "methods", None) or []
              if r.path.startswith("/api/") and m not in ("HEAD", "OPTIONS")}
    mine = {"x": {"read", "run", "delete"}}
    open_ = set()
    for method, path in routes:
        try:
            check_request(mine, method, re.sub(r"\{[^}]+\}", "x", path))
            open_.add(f"{method} {path.removeprefix('/api/')}")
        except AccessDenied:
            pass
    assert open_ == set("""
        GET auth/me|GET auth/status|POST auth/login|POST auth/logout|POST auth/password|GET health|GET info|GET docs
        GET openapi.json|GET step-types|GET schema/{kind}|GET modules|GET modules/{module_id}|GET images
        GET images/catalog|GET baseline|GET settings|GET settings/connection|GET nodes|GET proxmox/check
        GET container-templates
        GET vms
        GET vms/{name}|PUT vms/{name}|DELETE vms/{name}|GET vms/{name}/status|GET vms/{name}/updates
        GET vms/{name}/login-script|GET hosts
        GET hosts/{name}|PUT hosts/{name}|DELETE hosts/{name}|GET hosts/{name}/analysis|POST hosts/{name}/preview
        POST hosts/{name}/check|POST hosts/{name}/analyze|GET status|GET plan|GET rollout|GET open-changes|GET drift
        GET states|GET updates|GET vulns|GET service-checks|GET space|GET sizing|POST sizing
        GET what-runs|GET map|GET dashboard|GET needs
        GET dashboard/logos/{name}
        GET backups
        GET restore-tests|GET restore-tests/{test_id}
        POST restore-tests/{test_id}/finish|POST restore-tests/{test_id}/notes|POST restore-tests/{test_id}/look
        POST image-updates|POST image-updates/preview|POST preview|POST plan/preview|POST images/preview
        POST cron/preview|POST drift/adopt|GET jobs|GET jobs/{job_id}
        GET jobs/{job_id}/stream
        GET jobs/{job_id}/output/{n}|POST jobs|POST jobs/{job_id}/cancel|POST jobs/{job_id}/rerun|GET job-defs
        GET job-defs/{job_id}|POST job-defs/{job_id}/run|GET secret-envs|GET secret-approvals
        POST secret-approvals/approve|POST secret-approvals/revoke|GET secrets|POST secrets|GET secrets/audit
        GET deletions|GET deletions/{deletion_id}
        GET usage/{kind}/{ident}|GET apps|POST apps|POST apps/preview|POST apps/offers|GET survey
        POST survey|GET apps/{app_id}|PUT apps/{app_id}
        DELETE apps/{app_id}|GET app-sets|GET app-sets/{set_id}
        POST secrets/generate|GET secrets/usage|GET secrets/{name:path}|PUT secrets/{name:path}
        DELETE secrets/{name:path}|POST secrets/{name:path}/reveal|POST mcp|GET mcp
        GET ai|GET ai/chat|POST ai/chat|POST ai/chat/new|POST ai/chat/warm
        POST ai/chat/cards/{card_id}/confirm
        POST ai/chat/cards/{card_id}/form|POST ai/chat/cards/{card_id}/dismiss
        """.strip().replace("\n        ", "|").strip().split("|"))


def test_check_run_needs_a_machine():
    with pytest.raises(AccessDenied):
        check_run({"a": {"run"}}, "pipeline", {}, [])
    check_run(None, "destroy", {"all": True}, None)
