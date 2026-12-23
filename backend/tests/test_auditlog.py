"""The audit log: who changed or started what, whichever way it came in."""
import json
import tarfile
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_accounts import _login
from test_api import env, run  # noqa: F401  (fixture)

from proxer import auditlog
from proxer.auditlog import AuditLog

VM = {"name": "web01", "networks": [{"mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"}]}


def entries(c, **params):
    r = c.get("/api/audit", params=params)
    assert r.status_code == 200, r.text
    return r.json()["entries"]


def token(c, name, scope):
    t = c.post("/api/tokens", json={"name": name, "scope": scope}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def test_every_writing_route_is_named(env):  # noqa: F811
    from fastapi.routing import APIRoute
    routes = {f"{m} {r.path}" for r in env.main.app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/")
              for m in r.methods - {"HEAD", "OPTIONS"}}
    writing = {r for r in routes if not r.startswith("GET ")}
    known = set(auditlog.ACTIONS) | set(auditlog.NOT_RECORDED)
    assert not (missing := sorted(writing - known)), (
        "routes the audit log does not know: add them to ACTIONS or, when they change nothing, to NOT_RECORDED: "
        f"{missing}")
    assert not (gone := known - routes), f"the audit log names routes that do not exist: {gone}"
    assert not set(auditlog.ACTIONS) & set(auditlog.NOT_RECORDED)
    assert {a for a, _ in auditlog.ACTIONS.values()} == set(auditlog.AREAS)
    # what a read-only token may send changes nothing, so nothing of it is recorded
    assert {f"POST {p}" for p in env.main.READ_ONLY_POSTS} <= set(auditlog.NOT_RECORDED)
    for route in writing:  # and each is found again by its path
        assert auditlog.match(*route.replace("{name:path}", "a/b").split(" ", 1))[0] == route


def test_a_save_names_person_target_and_commit(env):  # noqa: F811
    c = env
    assert c.post("/api/vms", json=VM).status_code == 201
    assert c.put("/api/vms/web01", json={**VM, "cores": 4}).status_code == 200
    assert c.post("/api/vms", json=VM).status_code == 409  # nothing happened: no entry
    assert c.post("/api/preview", json=VM).status_code == 200
    saved, added, login = entries(c)
    assert (login["what"], login["actor"], login["area"]) == ("Logged in", "user:admin", "login")
    assert (added["what"], added["target"], added["actor"], added["via"], added["outcome"]) == \
        ("Added machine", "web01", "user:admin", "ui", "ok")
    assert (saved["what"], saved["target"], saved["area"]) == ("Saved machine", "web01", "machine")
    assert saved["commits"] == [c.main.store.head()[:12]] and saved["client"]
    assert c.get(f"/api/history/{saved['commits'][0]}").json()["subject"] == "proxer: update vm web01"
    f = c.ws / ".proxer" / "audit.jsonl"
    assert f.stat().st_mode & 0o777 == 0o600
    assert "10.0.0.5" not in f.read_text()  # names, not what was typed


def test_token_mcp_and_refusals(env):  # noqa: F811
    c = env
    write, read = token(c, "agent", "write"), token(c, "reader", "read")
    api = TestClient(c.main.app)
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "save_vm", "arguments": {"vm": VM, "create": True}}}
    assert not api.post("/api/mcp", json=call, headers=write).json()["result"]["isError"]
    assert api.put("/api/vms/web01", json=VM, headers=write).status_code == 200
    for _ in range(3):
        assert api.delete("/api/vms/web01", headers=read).status_code == 403
    assert api.delete("/api/vms/web01").status_code == 401  # nobody: only in the system log
    rows = entries(c, area="machine")
    assert [(r["what"].split()[0], r["actor"], r["via"], r["outcome"]) for r in rows] == [
        ("Removed", "token:reader", "api", "refused"), ("Saved", "token:agent", "api", "ok"),
        ("Added", "token:agent", "mcp", "ok")]
    # only admins read it
    assert api.get("/api/audit", headers=write).status_code == 403


def test_accounts_and_secrets_leave_no_values(env):  # noqa: F811
    c = env
    c.post("/api/users", json={"name": "alice", "password": "alice-password", "role": "operator"})
    c.put("/api/users/alice", json={"password": "another-password", "disabled": False})
    c.post("/api/secrets", json={"name": "app/db", "kind": "password", "value": "hunter2-value"})
    c.post("/api/secrets/app/db/reveal")
    other = TestClient(c.main.app)
    assert other.post("/api/auth/login", json={"username": "alice", "password": "wrong"}).status_code == 401
    assert other.post("/api/auth/login", json={"username": "typed-pw-here", "password": "x"}).status_code == 401
    _login(c, "alice", "another-password")
    assert [(r["actor"], r["what"], r["target"], r.get("detail"), r["outcome"]) for r in entries(c)][:-1] == [
        ("user:alice", "Logged in", "", None, "ok"),
        ("unknown", "Logged in", "", "wrong user name or password", "refused"),
        ("user:alice", "Logged in", "", "wrong user name or password", "refused"),
        ("user:admin", "Revealed secret", "app/db", None, "ok"),
        ("user:admin", "Created secret", "app/db", None, "ok"),
        ("user:admin", "Changed user", "alice", "new password, enabled", "ok"),
        ("user:admin", "Created user", "alice", "role operator", "ok")]
    text = (c.ws / ".proxer" / "audit.jsonl").read_text()
    for secret in ("alice-password", "another-password", "hunter2-value", "typed-pw-here"):
        assert secret not in text


def test_runs_with_their_result(env):  # noqa: F811
    c = env
    c.post("/api/vms", json=VM)
    job = run(c, "plan")
    assert run(c, "power", "web01", action="stop")["status"] == "failed"  # it was never created
    stop, plan = entries(c, area="run")
    assert (plan["what"], plan["actor"], plan["via"], plan["run"], plan["outcome"]) == \
        ("Started plan", "user:admin", "ui", job["id"], "ok")
    assert (stop["target"], stop["detail"], stop["outcome"]) == ("web01", "stop", "failed")
    # the scheduler: what changes something is recorded, a check that comes all day is not
    c.main.runner.submit("drift", None, {}, source="schedule", actor="scheduler", wait=True)
    c.main.runner.submit("apply", "web01", {}, source="schedule", actor="scheduler", wait=True)
    assert [(r["what"], r["via"]) for r in entries(c, actor="scheduler")] == [("Started apply", "schedule")]
    # a trigger token
    jd = {"id": "nightly", "name": "Nightly", "triggers": {"api": True},
          "stages": [{"name": "s", "steps": [{"name": "d", "action": "drift"}]}]}
    assert c.put("/api/job-defs/nightly", json=jd).status_code == 200
    trigger = c.post("/api/job-defs/nightly/token").json()["token"]
    r = TestClient(c.main.app).post("/api/hooks/jobs/nightly", headers={"X-Proxer-Token": trigger})
    assert r.status_code == 200, r.text
    hook = entries(c, area="run")[0]
    assert (hook["what"], hook["target"], hook["actor"], hook["via"]) == ("Started job", "nightly", "hook", "hook")
    assert trigger not in (c.ws / ".proxer" / "audit.jsonl").read_text()


def test_filters_and_pages(tmp_path):
    a = AuditLog(tmp_path / "x" / "audit.jsonl")
    for i in range(7):
        a.write("Saved machine", "machine", f"web0{i}", actor="user:admin" if i % 2 else "token:bot", via="ui")
    a.write("Saved module", "module", "nginx", actor="token:cli", via="api")
    first = a.read(limit=3)
    assert [r["target"] for r in first["entries"]] == ["nginx", "web06", "web05"] and first["more"]
    assert first["actors"] == ["cli", "token:bot", "user:admin"]
    assert first["entries"][0]["via"] == "cli"
    a.write("Saved machine", "machine", "new", actor="user:admin", via="ui")  # does not shift the next page
    rest = a.read(limit=10, before=first["entries"][-1]["id"])
    assert [r["target"] for r in rest["entries"]] == [f"web0{i}" for i in (4, 3, 2, 1, 0)] and not rest["more"]
    assert [r["target"] for r in a.read(actor="token:bot", q="saved WEB04")["entries"]] == ["web04"]
    assert a.read(before="gone")["entries"] == []


def test_rotation_broken_lines_and_open_runs(tmp_path, monkeypatch):
    a = AuditLog(tmp_path / "audit.jsonl")
    job = SimpleNamespace(id="r1", source="ui", action="deploy", target="web01", options={"allow_replace": True},
                          actor="user:admin")
    a.run_started(job)
    assert a.read()["entries"][0]["outcome"] == "running"
    monkeypatch.setattr(auditlog, "MAX_BYTES", 10)
    a.run_ended(job, "cancelled")  # in the next file
    assert (tmp_path / "audit.jsonl.1").exists()
    with a.path.open("a") as f:
        f.write('{"id": "cut\n[1]\n{"id": "x"}\n')
    row, = a.read()["entries"]
    assert (row["outcome"], row["detail"]) == ("cancelled", "allow_replace")


def test_a_restore_names_its_backup(tmp_path):
    a = AuditLog(tmp_path / "audit.jsonl")
    a.run_started(SimpleNamespace(id="r1", source="resume", action="vm-restore", target="web01", actor="user:admin",
                                  options={"backup": "pbs:backup/vm/100/x", "allow_overwrite": True}))
    row, = a.read()["entries"]
    assert (row["what"], row["detail"], row["via"]) == ("Started vm-restore", "pbs:backup/vm/100/x", "system")


def test_a_full_disk_never_fails_the_action(tmp_path, caplog):
    (tmp_path / "file").write_text("")
    AuditLog(tmp_path / "file" / "audit.jsonl").write("Saved machine", "machine", "web01", actor="user:admin", via="ui")
    assert "an entry was not written" in caplog.text


def test_commands_on_the_files_are_recorded(env, monkeypatch, capsys):  # noqa: F811
    from proxer import cli
    assert cli.main(["token", "create", "ci", "--scope", "read"]) == 0
    assert cli.main(["token", "list"]) == 0
    assert cli.main(["token", "revoke", "nope"]) == 1
    assert cli.main(["set", "log_level", "debug"]) == 0
    made = capsys.readouterr().out.splitlines()[0]
    assert [(r["what"], r["target"], r["actor"], r["via"]) for r in entries(env, via="cli")] == [
        ("Changed the setting", "log_level", "cli", "cli"), ("Created API token", "ci", "cli", "cli")]
    assert made not in (env.ws / ".proxer" / "audit.jsonl").read_text()


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 501}, {"area": "nope"}, {"via": "nope"}])
def test_bad_filters_are_refused(env, params):  # noqa: F811
    assert env.get("/api/audit", params=params).status_code == 422


def test_an_entry_is_one_line_of_json(tmp_path):
    a = AuditLog(tmp_path / "audit.jsonl")
    a.write("Saved machine", "machine", "a\nb " + "x" * 500, actor="user:admin", via="ui", detail="d" * 900)
    line, = a.path.read_text().splitlines()
    assert len(json.loads(line)["target"]) == 200 and len(json.loads(line)["detail"]) == 300


def test_a_cut_off_entry_takes_no_other_with_it(tmp_path):
    a = AuditLog(tmp_path / "audit.jsonl")
    a.write("Saved machine", "machine", "one", actor="user:admin", via="ui")
    with a.path.open("a") as f:
        f.write('{"id": "cut')
    a.write("Saved machine", "machine", "two", actor="user:admin", via="ui")
    assert [r["target"] for r in a.read()["entries"]] == ["two", "one"]


def test_service_and_command_rotate_one_at_a_time(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setattr(auditlog, "MAX_BYTES", 2500)  # one rotation is enough for all entries: none may be lost

    def write(log, who):
        for i in range(12):
            log.write("Saved machine", "machine", f"{who}{i}", actor="cli", via="cli")
    both = [threading.Thread(target=write, args=(AuditLog(path), w)) for w in "ab"]
    seen = []
    for t in both:
        t.start()
    while any(t.is_alive() for t in both):
        seen.append([r["id"] for r in AuditLog(path).read()["entries"]])
    for t in both:
        t.join()
    assert len(AuditLog(path).read()["entries"]) == 24 and (tmp_path / "audit.jsonl.1").exists()
    assert all(len(ids) == len(set(ids)) for ids in seen)


def test_an_error_after_something_was_saved_is_an_entry(env, monkeypatch):  # noqa: F811
    c = env
    c.main.auth.sso_login("https://id.example.com", "1", "viewer", "bob", "Bob")
    r = c.put("/api/users/bob", json={"password": "long-enough-password", "disabled": True})
    assert r.status_code == 422
    row = entries(c)[0]
    assert (row["what"], row["target"], row["outcome"]) == ("Changed user", "bob", "failed")
    n = len(entries(c))
    assert c.put("/api/users/bob", json={"password": "long-enough-password"}).status_code == 422
    assert len(entries(c)) == n  # nothing was saved this time


def test_a_commit_that_was_late_is_not_the_next_ones(env, monkeypatch):  # noqa: F811
    import subprocess
    c, store = env, env.main.store
    real = store._git

    def broken(*a, **kw):
        if a and a[0] == "commit":
            raise subprocess.CalledProcessError(1, "git")
        return real(*a, **kw)
    monkeypatch.setattr(store, "_git", broken)
    assert c.post("/api/vms", json=VM).status_code == 201
    monkeypatch.setattr(store, "_git", real)
    other = {"name": "web02", "networks": [{**VM["networks"][0], "address": "10.0.0.6/24"}]}
    assert c.post("/api/vms", json=other).status_code == 201
    second, first = entries(c, area="machine")
    assert second["commits"] == [store.head()[:12]] and "commits" not in first


def test_open_runs_get_their_end_at_the_next_start(tmp_path):
    a = AuditLog(tmp_path / "audit.jsonl")
    states = {"done": "succeeded", "cut": "failed", "going": "running", "gone": "", "told": "failed"}
    runs = {i: SimpleNamespace(id=i, source="ui", action="deploy", target=i, options={}, actor="user:admin", status=s)
            for i, s in states.items()}
    for r in runs.values():
        a.run_started(r)
    a.run_ended(runs["told"], "cancelled")
    del runs["gone"]
    for _ in range(2):  # a second start adds nothing
        a.close_open(runs)
    assert {r["target"]: r["outcome"] for r in a.read()["entries"]} == {
        "done": "ok", "cut": "failed", "going": "running", "gone": "unknown", "told": "cancelled"}
    assert len(a.path.read_text().splitlines()) == 9


def test_a_long_list_keeps_every_name(tmp_path):
    a = AuditLog(tmp_path / "audit.jsonl")
    o = auditlog.Origin("ui")
    reset = auditlog.origin.set(o)
    auditlog.note(names=[f"machine-{i:03}" for i in range(200)])
    auditlog.origin.reset(reset)
    a.request(o, "POST", "/api/import/vms", 200, "user:admin")
    row, = a.read(q="machine-199")["entries"]
    assert row["target"] == "machine-000, machine-001, machine-002, and 197 more" and len(row["names"]) == 200


def test_the_backup_holds_both_files(tmp_path, monkeypatch):
    from proxer.backup import create_backup
    ws, cfg = tmp_path / "ws", tmp_path / "cfg"
    (ws / ".proxer" / "jobs").mkdir(parents=True)
    (ws / ".proxer" / "jobs" / "a.json").write_text("{}")
    (ws / "proxer.yaml").write_text("")
    cfg.mkdir()
    monkeypatch.setattr(auditlog, "MAX_BYTES", 10)
    a = AuditLog(ws / ".proxer" / "audit.jsonl")
    for t in ("old", "new"):
        a.write("Saved machine", "machine", t, actor="user:admin", via="ui")
    with tarfile.open(create_backup(ws, cfg, tmp_path / "out")) as tar:
        names = tar.getnames()
        assert sorted(names) == sorted(set(names)) and "workspace/.proxer/jobs/a.json" in names
        for name, target in (("audit.jsonl", b"new"), ("audit.jsonl.1", b"old")):
            assert target in tar.extractfile(f"workspace/.proxer/{name}").read()


def test_a_command_keeps_its_result_without_access_to_the_log(monkeypatch):
    from pathlib import Path

    from proxer import cli

    def denied(self):
        raise PermissionError(13, "denied")
    monkeypatch.setattr(Path, "is_dir", denied)
    assert cli._recorded(0, "settings", "Changed the setting") == 0
