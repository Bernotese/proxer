"""Job definitions (pipelines): model, migration, host scopes, runs, triggers, hooks and Discord."""
import base64
import json
import time
from datetime import datetime

import httpx
import pytest
import yaml
from pydantic import ValidationError
from test_api import env  # noqa: F401 - pytest fixture

from proxer.models import VM, HostScope, JobDef
from proxer.notify import NotifyError, check_webhook, discord_payload, should_notify
from proxer.pipelines import HookLimiter, TriggerTokens, resolve_hosts, resolve_params, substitute

HOOK = "https://discord.com/api/webhooks/123/abcdef"

SECRET_MOD = """\
id: secretmod
name: Secret module
inputs:
  password: {type: secret, required: true, label: Password}
  greeting: {type: string, default: hello}
steps:
  - name: write the file
    file: {path: /etc/proxer-test.conf, content: "{{ inputs.greeting }} {{ inputs.password }}"}
"""


def jobdef(**kw):
    base = {"id": "nightly", "name": "Nightly", "stages": [
        {"name": "configure", "steps": [{"name": "web", "action": "configure", "hosts": {"tags": ["web"]}}]}]}
    return {**base, **kw}


def wait(c, jid):
    for _ in range(400):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            time.sleep(0.05)
            return c.get(f"/api/jobs/{jid}").json()
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def start(c, jid="nightly", **params):
    r = c.post(f"/api/job-defs/{jid}/run", json={"params": params})
    assert r.status_code == 200, r.text
    return wait(c, r.json()["id"])


def vms(c):
    for n, (name, tags) in enumerate((("web01", ["web"]), ("web02", ["web"]), ("db01", ["db"]))):
        net = {"mode": "static", "address": f"10.0.0.{10 + n}/24"}
        r = c.put(f"/api/vms/{name}",
                  json={"name": name, "tags": tags, "modules": [{"id": "timezone"}], "network": net})
        assert r.status_code == 200, r.text


# --- model --------------------------------------------------------------------------------------
def test_jobdef_model():
    jd = JobDef(**jobdef())
    assert jd.stages[0].steps[0].modules is None and jd.triggers.api is False
    assert jd.stages[0].steps[0].hosts.tags == ["web"]
    for bad in ({"id": "Bad Id"}, {"stages": []},
                {"notify": {"discord": {"webhook_secret": "../x"}}},
                {"notify": {"discord": {"webhook_secret": "hook", "mention": "<script>"}}},
                {"params": {"Bad-Name": {}}}):
        with pytest.raises(ValidationError):
            JobDef(**jobdef(**bad))
    with pytest.raises(ValidationError):
        HostScope(names=["Not A Name"])
    ok = JobDef(**jobdef(notify={"discord": {"webhook_secret": "discord/ops", "mention": "<@&123456789>"}}))
    assert ok.notify.discord.on == ["failure"]


def test_resolve_hosts_and_params():
    vs = [VM(name="web01", tags=["web"]), VM(name="web02", tags=["web", "prod"]), VM(name="db01", tags=["db"])]
    assert resolve_hosts(HostScope(all=True), vs) == ["web01", "web02", "db01"]
    assert resolve_hosts(HostScope(tags=["web"], exclude=["web02"]), vs) == ["web01"]
    assert resolve_hosts(HostScope(names=["db01"], tags=["prod"]), vs) == ["web02", "db01"]
    assert resolve_hosts(HostScope(), vs) == []

    jd = JobDef(**jobdef(params={"version": {"default": "1.0"}, "force": {"default": False}}))
    assert resolve_params(jd, {}) == {"version": "1.0", "force": False}
    assert resolve_params(jd, {"version": "2.1"})["version"] == "2.1"
    with pytest.raises(ValueError, match="unknown param"):
        resolve_params(jd, {"evil": "x"})
    with pytest.raises(ValueError):
        resolve_params(jd, {"version": {"nested": 1}})
    assert substitute({"a": "v${version}", "b": ["${force}"], "c": "${force}"}, {"version": "2", "force": True}) == \
        {"a": "v2", "b": [True], "c": True}


# --- migration and scheduler ----------------------------------------------------------------------
def test_schedules_migrate_once(tmp_path):
    from proxer.store import Store

    st = Store(tmp_path / "ws")
    st.init()
    assert not (st.root / "schedules.yaml").exists()  # a new workspace has none
    (st.root / "schedules.yaml").write_text(yaml.safe_dump({"schedules": [
        {"id": "Weekly Upgrade", "cron": "0 4 * * 0", "action": "upgrade", "options": {"reboot": True}},
        {"id": "build", "cron": "0 5 * * 1", "action": "image-build", "target": "debian-12", "enabled": False},
        {"id": "one-vm", "cron": "0 2 * * *", "action": "configure", "target": "web01"},
    ]}))
    st.commit("old workspace")
    st.save_schedule_state({"one-vm": {"due": 1.0, "status": "started"}})
    assert st.migrate_schedules() == ["weekly-upgrade", "build", "one-vm"]
    up = st.get_jobdef("weekly-upgrade")
    step = up.stages[0].steps[0]
    assert up.triggers.schedules == ["0 4 * * 0"] and step.action == "upgrade" and step.hosts.all
    assert step.options == {"reboot": True}
    b = st.get_jobdef("build")
    assert not b.enabled and b.stages[0].steps[0].target == "debian-12"
    assert st.get_jobdef("one-vm").stages[0].steps[0].hosts.names == ["web01"]
    assert st.load_schedule_state() == {"job:one-vm:0": {"due": 1.0, "status": "started"}}
    # the file is gone, in a commit, and stays gone
    assert not (st.root / "schedules.yaml").exists()
    assert "schedules.yaml" not in st._git("ls-files") and not st._git("status", "--porcelain").strip()
    assert st.history(1)[0]["subject"] == "proxer: move schedules.yaml entries into jobs/"
    assert st.migrate_schedules() == []  # once
    st.init()
    assert len(st.list_jobdefs()) == 3 and not (st.root / "schedules.yaml").exists()


def test_old_schedules_file_is_removed_on_start(tmp_path):
    from proxer.store import Store

    # a 0.4-0.7 workspace: the entries were moved long ago, the empty file is still there
    st = Store(tmp_path / "ws")
    st.init()
    (st.root / "schedules.yaml").write_text("# Managed by Proxer.\nschedules: []\n")
    st.commit("0.7 workspace")
    Store(tmp_path / "ws").init()
    assert not (st.root / "schedules.yaml").exists() and "schedules.yaml" not in st._git("ls-files")
    assert st.history(1)[0]["subject"] == "proxer: remove the empty schedules.yaml"
    assert st.list_jobdefs() == []
    # a 0.3 workspace that is started for the first time: the entries become jobs on start
    (st.root / "schedules.yaml").write_text(yaml.safe_dump({"schedules": [
        {"id": "nightly", "cron": "0 3 * * *", "action": "drift"}]}))
    Store(tmp_path / "ws").init()
    assert st.get_jobdef("nightly").triggers.schedules == ["0 3 * * *"]
    assert not (st.root / "schedules.yaml").exists()
    # a file that does not load is kept (nothing is lost) and the start goes on
    (st.root / "schedules.yaml").write_text("schedules: [{id: x, cron: '* * * * *', action: nope}]\n")
    Store(tmp_path / "ws").init()
    assert (st.root / "schedules.yaml").exists() and len(st.list_jobdefs()) == 1


def test_scheduler_starts_job_definitions(env):  # noqa: F811
    c = env
    vms(c)
    s = c.get("/api/settings").json()
    c.put("/api/settings", json={**s, "drift_interval_min": 0})
    jd = jobdef(triggers={"schedules": ["0 3 * * *", "30 3 * * *"]})
    assert c.put("/api/job-defs/nightly", json=jd).status_code == 200
    rows = {r["id"]: r for r in c.get("/api/schedules").json()}
    assert rows["job:nightly:0"]["job_def"] == "nightly" and rows["job:nightly:1"]["cron"] == "30 3 * * *"
    assert c.get("/api/job-defs").json()["jobs"][0]["next"]
    started = c.main.scheduler.run_due(datetime(2026, 12, 13, 3, 0))
    assert started == ["job:nightly:0"]
    job_id = c.main.store.load_schedule_state()["job:nightly:0"]["job"]
    j = wait(c, job_id)
    assert j["source"] == "schedule" and j["job_def"] == "nightly" and j["status"] == "succeeded", j["log"]
    # disabled: never due
    c.put("/api/job-defs/nightly", json={**jd, "enabled": False})
    assert c.main.scheduler.run_due(datetime(2026, 12, 13, 3, 30)) == []


# --- runs -------------------------------------------------------------------------------------------
def test_pipeline_run_events_and_host_boxes(env):  # noqa: F811
    c = env
    vms(c)
    jd = jobdef(stages=[
        {"name": "configure", "steps": [{"name": "web", "action": "configure", "hosts": {"tags": ["web"]}}]},
        {"name": "verify", "steps": [{"name": "check all", "action": "check",
                                      "hosts": {"all": True, "exclude": ["db01"]}},
                                     {"name": "plan", "action": "plan"}]},
    ])
    r = c.put("/api/job-defs/nightly", json=jd)
    assert r.status_code == 200, r.text
    assert (c.ws / "jobs" / "nightly.yaml").exists()
    j = start(c)
    assert j["status"] == "succeeded", j["log"]
    p = j["pipeline"]
    assert [s["status"] for s in p["stages"]] == ["succeeded", "succeeded"]
    web = p["stages"][0]["steps"][0]
    assert web["hosts"] == ["web01", "web02"] and web["host_status"] == {"web01": "succeeded", "web02": "succeeded"}
    assert p["stages"][1]["steps"][0]["hosts"] == ["web01", "web02"]
    secs = [e for e in j["events"] if e["type"] == "section"]
    assert {(e["stage"], e["step"], e["host"]) for e in secs} >= {(0, 0, "web01"), (0, 0, "web02")}
    tasks = [e for e in j["events"] if e["type"] == "task"]
    assert tasks and all(e["ctx"]["stage"] in (0, 1) for e in tasks)
    assert "db01" not in c.guests  # excluded / not matched
    assert j["stages"] == [{"name": "configure", "status": "succeeded"},
                                                      {"name": "verify", "status": "succeeded"}]
    runs = c.get("/api/job-defs/nightly").json()["runs"]
    assert runs[0]["id"] == j["id"] and runs[0]["actor"] == "user:admin" and runs[0]["source"] == "ui"

    # rerun
    r = c.post(f"/api/jobs/{j['id']}/rerun")
    assert r.status_code == 200, r.text
    again = wait(c, r.json()["id"])
    assert again["rerun_of"] == j["id"] and again["source"] == "rerun" and again["status"] == "succeeded"


def test_failure_halts_unless_continue_on_error(env):  # noqa: F811
    c = env
    vms(c)
    # dhcp, never created: no address, so configure fails on it
    assert c.put("/api/vms/ghost", json={"name": "ghost", "modules": [{"id": "timezone"}]}).status_code == 200
    stages = [{"name": "one", "steps": [{"name": "ghost", "action": "configure", "hosts": {"names": ["ghost"]}}]},
              {"name": "two", "steps": [{"name": "web", "action": "configure", "hosts": {"names": ["web01"]}}]}]
    c.put("/api/job-defs/nightly", json=jobdef(stages=stages))
    j = start(c)
    assert j["status"] == "failed"
    p = j["pipeline"]["stages"]
    assert p[0]["status"] == "failed" and p[0]["steps"][0]["host_status"]["ghost"] == "failed"
    assert p[1]["status"] == "skipped" and p[1]["steps"][0]["status"] == "skipped"

    stages[0]["steps"][0]["continue_on_error"] = True
    c.put("/api/job-defs/nightly", json=jobdef(stages=stages))
    j = start(c)
    assert j["status"] == "succeeded", j["log"]
    p = j["pipeline"]["stages"]
    assert p[0]["steps"][0]["status"] == "failed" and p[0]["steps"][0]["allowed_failure"] is True
    assert p[1]["steps"][0]["status"] == "succeeded"


def test_adhoc_module_list_and_secret_inputs(env):  # noqa: F811
    c = env
    vms(c)
    mod = c.ws / "modules" / "secretmod"
    mod.mkdir(parents=True)
    (mod / "module.yaml").write_text(SECRET_MOD)
    step = {"name": "secret", "action": "configure", "hosts": {"names": ["web01"]},
            "modules": [{"id": "secretmod", "inputs": {"password": "s3cr3t-value", "greeting": "${hello}"}}]}
    body = jobdef(stages=[{"name": "s", "steps": [step]}], params={"hello": {"default": "hi"}})
    bad = json.loads(json.dumps(body))
    bad["stages"][0]["steps"][0]["modules"].append({"id": "nope"})
    assert "unknown module 'nope'" in c.put("/api/job-defs/nightly", json=bad).json()["detail"]
    bad["stages"][0]["steps"][0]["modules"].pop()
    bad["stages"][0]["steps"][0]["modules"][0]["inputs"] = {"greeting": "${hello}"}
    r = c.put("/api/job-defs/nightly", json=body)
    assert r.status_code == 200, r.text
    assert "secretmod/password" in r.json()["secrets_set"]
    assert "s3cr3t-value" not in (c.ws / "jobs" / "nightly.yaml").read_text()
    assert "s3cr3t-value" not in r.text
    # saving again without the secret keeps it
    assert c.put("/api/job-defs/nightly", json=bad).status_code == 200

    j = start(c, hello="moin")
    assert j["status"] == "succeeded", j["log"]
    tasks = [e for e in j["events"] if e["type"] == "task"]
    assert {e["module"] for e in tasks} == {"secretmod"}  # only the list, not the VM's own base module
    scripts = "\n".join(c.guests["web01"].scripts)
    assert base64.b64encode(b"moin s3cr3t-value").decode() in scripts  # file content goes over base64
    assert "s3cr3t-value" not in json.dumps(j)
    assert resolve_params(c.main.store.get_jobdef("nightly"), {}) == {"hello": "hi"}
    assert c.post("/api/job-defs/nightly/run", json={"params": {"nope": 1}}).status_code == 422


def test_cancel_between_hosts(env):  # noqa: F811
    from proxer.jobs import Job
    from proxer.pipelines import run_pipeline

    c = env
    vms(c)
    c.put("/api/job-defs/nightly", json=jobdef())
    jd = c.main.store.get_jobdef("nightly")
    job = Job(id="x", action="pipeline")
    real = c.main.engine.configure

    def configure(r, names, **kw):
        out = real(r, names, **kw)
        job.cancel_requested = True  # cancel while the first host runs
        return out

    c.main.engine.configure = configure
    try:
        assert run_pipeline(job, c.main.engine, jd, {}) is False
    finally:
        c.main.engine.configure = real
    st = job.pipeline["stages"][0]["steps"][0]
    assert st["host_status"] == {"web01": "succeeded", "web02": "cancelled"} and st["status"] == "cancelled"
    assert c.post("/api/jobs/nope/cancel").status_code == 409


def test_preview_hosts_and_schema(env):  # noqa: F811
    c = env
    vms(c)
    r = c.post("/api/job-defs/preview-hosts", json={"tags": ["web"], "names": ["nope"], "exclude": ["web02"]})
    assert r.json() == {"hosts": ["web01"], "unknown": ["nope"], "not_started": [], "not_connected": []}
    assert "stages" in c.get("/api/schema/job").json()["properties"]
    assert len(c.post("/api/cron/preview", json={"cron": "@daily"}).json()["next"]) == 3
    assert c.post("/api/cron/preview", json={"cron": "nope"}).json()["error"]
    c.put("/api/job-defs/nightly", json=jobdef())
    assert c.put("/api/job-defs/other", json=jobdef()).status_code == 422  # id mismatch
    bad = jobdef(triggers={"schedules": ["61 * * * *"]})
    assert c.put("/api/job-defs/nightly", json=bad).status_code == 422
    assert c.delete("/api/job-defs/nightly").json()["ok"]
    assert c.get("/api/job-defs/nightly").status_code == 404


# --- API trigger ----------------------------------------------------------------------------------
def test_hook_auth_and_rate_limit(env):  # noqa: F811
    c = env
    vms(c)
    c.put("/api/job-defs/nightly", json=jobdef(triggers={"api": True}))
    tok = c.post("/api/job-defs/nightly/token").json()["token"]
    assert tok.startswith("pxj_")
    assert tok not in (c.ws / ".proxer" / "job-tokens.json").read_text()
    assert c.get("/api/job-defs/nightly").json()["token"]["created"]

    c.cookies.clear()  # hooks need no session
    try:
        assert c.post("/api/hooks/jobs/nightly").status_code == 401
        assert c.post("/api/hooks/jobs/nightly", headers={"X-Proxer-Token": "pxj_wrong"}).status_code == 401
        assert c.post("/api/hooks/jobs/other", headers={"X-Proxer-Token": tok}).status_code == 401
        assert c.post("/api/job-defs/nightly/run").status_code == 401  # the normal API still needs a login
        r = c.post("/api/hooks/jobs/nightly", headers={"X-Proxer-Token": tok})
        assert r.status_code == 200, r.text
        job = c.main.runner.jobs[r.json()["id"]]
        for _ in range(400):
            if job.status in ("succeeded", "failed"):
                break
            time.sleep(0.05)
        assert job.source == "hook" and job.status == "succeeded", job.lines
        r = c.post(f"/api/hooks/jobs/nightly?token={tok}", json={"params": {"x": 1}})
        assert r.status_code == 422  # params limited to declared ones
    finally:
        c.cookies.set("proxer_session", c.session)

    # api trigger off: the token no longer works
    c.put("/api/job-defs/nightly", json=jobdef(triggers={"api": False}))
    assert c.post("/api/hooks/jobs/nightly", headers={"X-Proxer-Token": tok}).status_code == 401
    c.put("/api/job-defs/nightly", json=jobdef(triggers={"api": True}))
    new = c.post("/api/job-defs/nightly/token").json()["token"]  # rotate
    assert c.post("/api/hooks/jobs/nightly", headers={"X-Proxer-Token": tok}).status_code == 401
    assert c.delete("/api/job-defs/nightly/token").json()["ok"]
    assert c.post("/api/hooks/jobs/nightly", headers={"X-Proxer-Token": new}).status_code == 401

    c.main.hook_limiter = HookLimiter(per_minute=100, max_failures=3)
    for _ in range(3):
        assert c.post("/api/hooks/jobs/nightly", headers={"X-Proxer-Token": "bad"}).status_code == 401
    r = c.post("/api/hooks/jobs/nightly", headers={"X-Proxer-Token": "bad"})
    assert r.status_code == 429 and r.headers["Retry-After"]
    c.main.hook_limiter = HookLimiter(per_minute=2)
    for _ in range(2):
        c.post("/api/hooks/jobs/nightly")
    assert c.post("/api/hooks/jobs/nightly").status_code == 429


def test_trigger_tokens_unit(tmp_path):
    t = TriggerTokens(tmp_path / "t.json")
    assert not t.check("a", None) and not t.check("a", "")
    tok = t.rotate("a")
    assert t.check("a", tok) and not t.check("b", tok) and not t.check("a", tok + "x")
    assert (tmp_path / "t.json").stat().st_mode & 0o777 == 0o600


def test_run_endpoint_scopes(env):  # noqa: F811
    c = env
    c.put("/api/job-defs/nightly", json=jobdef(stages=[{"name": "p", "steps": [{"name": "plan", "action": "plan"}]}]))
    read = c.post("/api/tokens", json={"name": "ro", "scope": "read"}).json()["token"]
    write = c.post("/api/tokens", json={"name": "rw", "scope": "write"}).json()["token"]
    c.cookies.clear()
    try:
        assert c.post("/api/job-defs/nightly/run", headers={"Authorization": f"Bearer {read}"}).status_code == 403
        assert c.post("/api/job-defs/preview-hosts", json={"all": True},
                      headers={"Authorization": f"Bearer {read}"}).status_code == 200
        r = c.post("/api/job-defs/nightly/run", headers={"Authorization": f"Bearer {write}"})
        assert r.status_code == 200 and r.json()["actor"] == "token:rw" and r.json()["source"] == "api"
    finally:
        c.cookies.set("proxer_session", c.session)
    wait(c, r.json()["id"])


# --- Discord ----------------------------------------------------------------------------------------
def test_webhook_url_check():
    assert check_webhook(HOOK) == HOOK
    check_webhook("https://discordapp.com/api/webhooks/1/x")
    for bad in ("http://discord.com/api/webhooks/1/x", "https://evil.com/api/webhooks/1/x",
                "https://discord.com.evil.com/api/webhooks/1/x", "https://user@discord.com/api/webhooks/1/x",
                "https://discord.com:8443/api/webhooks/1/x", "https://discord.com/other", "https://10.0.0.1/api/webhooks/1",
                "file:///etc/passwd", ""):
        with pytest.raises(NotifyError):
            check_webhook(bad)
    assert should_notify(["failure"], "failed") and not should_notify(["failure"], "succeeded")
    assert should_notify(["always"], "succeeded") and should_notify(["success"], "succeeded")


def test_discord_payload():
    from proxer.jobs import Job

    jd = JobDef(**jobdef(description="nightly config"))
    job = Job(id="abc123", action="pipeline", source="hook", actor="hook", created=100.0, started=100.0,
              finished=165.0)
    job.event("pipeline", job="nightly", name="Nightly", stages=[
        {"name": "configure", "steps": [{"name": "web", "action": "configure", "hosts": ["web01", "web02"]}]}])
    job.event("step_host", stage=0, step=0, host="web02", status="failed")
    job.event("step", stage=0, step=0, status="failed")
    p = discord_payload(job, jd, "failed", "https://proxer.lab", "<@&1234567>")
    e = p["embeds"][0]
    assert e["title"] == "Nightly: failed" and e["url"] == "https://proxer.lab/#/jobs/abc123"
    fields = {f["name"]: f["value"] for f in e["fields"]}
    assert fields["Duration"] == "1m 5s" and fields["Failed steps"] == "configure › web"
    assert fields["Failed hosts"] == "web02" and fields["Trigger"] == "hook (hook)"
    assert p["content"] == "<@&1234567>" and p["allowed_mentions"] == {"roles": ["1234567"]}
    assert "url" not in discord_payload(job, jd, "failed", None, None)["embeds"][0]


def test_discord_notification_on_run_end(env):  # noqa: F811
    c = env
    vms(c)
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(500 if sent and sent[-1]["embeds"][0]["title"].startswith("boom") else 204)

    c.main.DISCORD_TRANSPORT = httpx.MockTransport(handler)
    s = c.get("/api/settings").json()
    c.put("/api/settings", json={**s, "public_url": "https://proxer.lab/"})
    assert c.get("/api/settings").json()["public_url"] == "https://proxer.lab"

    assert c.post("/api/discord/webhooks", json={"name": "discord/ops", "url": "https://evil.com/x"}).status_code == 422
    assert c.post("/api/discord/webhooks", json={"name": "discord/ops", "url": HOOK}).status_code == 200
    assert c.get("/api/discord/webhooks").json() == [{"name": "discord/ops", "description": "Discord webhook"}]
    assert HOOK not in json.dumps(c.get("/api/discord/webhooks").json())

    missing = jobdef(notify={"discord": {"webhook_secret": "discord/nope"}})
    assert "no secret named" in c.put("/api/job-defs/nightly", json=missing).json()["detail"]

    assert c.put("/api/vms/ghost", json={"name": "ghost", "modules": [{"id": "timezone"}]}).status_code == 200
    failing = jobdef(stages=[{"name": "one", "steps": [{"name": "g", "action": "configure",
                                                        "hosts": {"names": ["ghost"]}}]}],
                     notify={"discord": {"webhook_secret": "discord/ops", "on": ["failure"]}})
    assert c.put("/api/job-defs/nightly", json=failing).status_code == 200
    j = start(c)
    assert j["status"] == "failed" and len(sent) == 1
    e = sent[0]["embeds"][0]
    assert e["title"] == "Nightly: failed" and e["url"] == f"https://proxer.lab/#/jobs/{j['id']}"
    assert "✔ Discord notified" in j["log"]
    saved = (c.ws / ".proxer" / "jobs" / f"{j['id']}.json").read_text()
    assert HOOK not in saved and "abcdef" not in saved

    ok = jobdef(notify={"discord": {"webhook_secret": "discord/ops", "on": ["failure"]}})
    c.put("/api/job-defs/nightly", json=ok)
    assert start(c)["status"] == "succeeded" and len(sent) == 1  # success, on: failure -> nothing

    # Discord fails: logged without the URL, the run's status stays
    boom = jobdef(name="boom", notify={"discord": {"webhook_secret": "discord/ops", "on": ["always"]}})
    c.put("/api/job-defs/nightly", json=boom)
    j = start(c)
    assert j["status"] == "succeeded" and len(sent) == 2
    assert "! Discord notification failed: Discord answered HTTP 500" in j["log"]
    assert HOOK not in json.dumps(j)

    # unreachable: the error names no URL either
    def down(request):
        raise httpx.ConnectError(f"cannot connect to {request.url}")

    c.main.DISCORD_TRANSPORT = httpx.MockTransport(down)
    j = start(c)
    assert j["status"] == "succeeded" and "cannot reach Discord (ConnectError)" in "\n".join(j["log"])
    assert HOOK not in json.dumps(j)

    c.main.DISCORD_TRANSPORT = httpx.MockTransport(handler)
    assert c.post("/api/discord/test", json={"webhook_secret": "discord/ops"}).status_code == 200
    assert sent[-1]["embeds"][0]["title"] == "Proxer test notification: succeeded"
    assert c.post("/api/discord/test", json={"webhook_secret": "discord/none"}).status_code == 404


def test_old_job_files_still_load(env):  # noqa: F811
    c = env
    d = c.ws / ".proxer" / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    (d / "old1.json").write_text(json.dumps({"id": "old1", "action": "plan", "status": "succeeded", "created": 1.0,
                                             "finished": 2.0, "lines": 1, "log": ["x"], "events": []}))
    c.main.runner.jobs.clear()
    c.main.runner.load()
    j = c.get("/api/jobs/old1").json()
    assert j["job_def"] is None and j["pipeline"] is None and j["stages"] == []


# --- review fixes -----------------------------------------------------------------------------------
def test_options_are_strict(env):  # noqa: F811
    from proxer.models import check_options

    c = env
    for opts in ({"allow_destroy": "false"}, {"allow_replace": 1}, {"alow_destroy": True}):
        r = c.post("/api/jobs", json={"action": "apply", "options": opts})
        assert r.status_code == 422, (opts, r.text)
    for body in ({"action": "upgrade", "target": "x", "options": {"reboot": "no"}},
                 {"action": "image-build", "target": "x", "options": {"guests": True}}):
        assert c.post("/api/jobs", json=body).status_code == 422
    assert check_options("upgrade", {"reboot": True}) == {"reboot": True}
    with pytest.raises(ValueError, match="reboot"):
        check_options("upgrade", {"reboot": "false"})
    step = {"name": "u", "action": "upgrade", "hosts": {"all": True}, "options": {"reboot": "false"}}
    r = c.put("/api/job-defs/nightly", json=jobdef(stages=[{"name": "s", "steps": [step]}]))
    assert r.status_code == 422
    step["options"] = {"reboot": "${reboot}"}  # filled in (and checked) at run time
    jd = jobdef(stages=[{"name": "s", "steps": [step]}], params={"reboot": {"default": "yes"}})
    assert c.put("/api/job-defs/nightly", json=jd).status_code == 200
    vms(c)
    j = start(c)
    assert j["status"] == "failed" and any("options for upgrade" in x for x in j["log"])


def test_migration_drops_loose_options(tmp_path):
    from proxer.store import Store

    st = Store(tmp_path / "ws")
    st.init()
    (st.root / "schedules.yaml").write_text(yaml.safe_dump({"schedules": [
        {"id": "up", "cron": "0 4 * * 0", "action": "upgrade", "options": {"reboot": "false"}}]}))
    st.migrate_schedules()
    jd = st.get_jobdef("up")
    assert not jd.enabled and jd.stages[0].steps[0].options == {} and "dropped" in jd.description


def test_failed_commit_and_drift_errors_fail_the_run(env):  # noqa: F811
    c = env

    def broken(job):
        raise OSError("index.lock exists")

    c.main.runner.after = broken
    from test_api import run

    j = run(c, "plan")
    assert j["status"] == "failed" and any("git commit" in x for x in j["log"])
    c.main.runner.after = c.main.after_job

    c.main.status.transport = httpx.MockTransport(lambda r: httpx.Response(500, json={"errors": "down"}))
    c.main.status.clear()
    j = run(c, "drift", guests=False)
    assert j["status"] == "failed", j["log"]


class _Runner:
    def __init__(self):
        self.jobs, self.is_busy, self.n = {}, False, 0

    def busy(self):
        return self.is_busy

    def submit_pipeline(self, jd, source="ui", actor=None, params=None):
        from proxer.jobs import Job

        self.n += 1
        j = Job(id=f"j{self.n}", action="pipeline", job_def=jd.id, source=source)
        self.jobs[j.id] = j
        return j

    def submit(self, action, target=None, options=None, source="ui", actor=None):
        from proxer.jobs import Job

        self.n += 1
        j = Job(id=f"j{self.n}", action=action, target=target, options=options or {}, source=source)
        self.jobs[j.id] = j
        return j


def test_scheduler_pending_survives_restart_and_records_results(tmp_path):
    from proxer.scheduler import Scheduler, all_schedules
    from proxer.store import Store

    st = Store(tmp_path / "ws")
    st.init()
    s = st.load_settings()
    s.drift_interval_min = 0
    st.save_settings(s, commit=False)
    st.save_jobdef(JobDef(**jobdef(triggers={"schedules": ["0 3 * * *"]})))
    r = _Runner()
    r.is_busy = True
    assert Scheduler(st, r).run_due(datetime(2026, 12, 13, 3, 0)) == []
    assert st.load_schedule_state()["job:nightly:0"]["status"] == "pending"

    r.is_busy = False
    sch = Scheduler(st, r)  # a restart: the waiting run is not lost
    assert sch.run_due(datetime(2026, 12, 13, 3, 5)) == ["job:nightly:0"]
    job = r.jobs["j1"]
    job.status, job.finished = "failed", 1.0
    sch.run_due(datetime(2026, 12, 13, 3, 6))
    assert st.load_schedule_state()["job:nightly:0"]["status"] == "failed"

    # disabled while waiting: dropped, not run
    r.is_busy = True
    sch.run_due(datetime(2026, 12, 14, 3, 0))
    jd = st.get_jobdef("nightly")
    st.save_jobdef(jd.model_copy(update={"enabled": False}))
    r.is_busy = False
    assert sch.run_due(datetime(2026, 12, 14, 3, 1)) == []
    assert st.load_schedule_state()["job:nightly:0"]["status"] == "dropped"

    s.drift_interval_min = 90
    st.save_settings(s, commit=False)
    drift = next(x for x in all_schedules(st) if x.id == "drift")
    assert drift.cron == "@every 90m"
    rows = {x["id"]: x for x in Scheduler(st, r).overview(datetime(2026, 12, 13, 0, 0))}
    assert rows["drift"]["next"] and not rows["drift"]["error"]


def test_cron_rejects_empty_fields():
    from proxer.engine.cron import validate

    assert validate("1,,2 * * * *") and validate("/5 * * * *") and not validate("*/5 * * * *")


def test_sse_multiline_framing(env):  # noqa: F811
    from proxer.jobs import Job

    c = env
    j = Job(id="multi", action="plan", status="succeeded", finished=1.0)
    j.log("first\nsecond\r\nthird")
    c.main.runner.jobs["multi"] = j
    with c.stream("GET", "/api/jobs/multi/stream") as s:
        body = "".join(s.iter_text())
    assert "data: first\ndata: second\ndata: third\n\n" in body and "event: done" in body
