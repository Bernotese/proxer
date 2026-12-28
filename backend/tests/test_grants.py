"""Approvals (grants.py): which module may use which secret, where, and in which version of the module."""
from __future__ import annotations

import json

import pytest
from test_api import env  # noqa: F401
from test_pipelines import wait as wait_job
from test_security import _login

from proxer.engine.modules import load_module
from proxer.grants import secret_calls


def leak(content: str = "{{ secret('prod/db') }}", mid: str = "app", **extra) -> dict:
    return {"spec": {"id": mid, "name": "App", "inputs": {"pw": {"type": "secret"}, "which": {"type": "string"}},
                     "steps": [{"file": {"path": "/tmp/app", "content": content}}], **extra}}


def vm(name: str, *mods: dict) -> dict:
    return {"name": name, "networks": [{"mode": "static", "address": f"10.0.0.{len(name) + 10}/24"}],
            "modules": list(mods)}


def states(c) -> dict:
    return {(r["place"], r["module"], r["secret"]): r["state"] for r in c.get("/api/secret-approvals").json()}


def ask(place: str, module: str, secret: str) -> str | None:
    """What a run would be told, from the store the API works on."""
    from proxer import main

    mods = main.store.modules()
    return main.store.grants.checker({module: place}, mods)(module, secret)


@pytest.mark.parametrize(("text", "want"), [
    ("{{ secret('a/b') }}", ({"a/b"}, set(), False)),
    ("{{ secret ( \"a/b\", generate=True) | quote }}", ({"a/b"}, set(), False)),
    ("{{ secret(name='a/b') }}", ({"a/b"}, set(), False)),
    ("{{ secret(inputs.which) if inputs.which else '' }}", (set(), {"which"}, False)),
    ("{{ secret(inputs['which']) }}", (set(), {"which"}, False)),
    ("{% set s = secret %}{{ s('a/b') }}", (set(), set(), True)),
    ("{{ secret('a/' ~ vm.name) }}", (set(), set(), True)),
    ("the secret is not a call", (set(), set(), False)),
])
def test_what_a_module_reads(tmp_path, text, want):
    folder = tmp_path / "m"
    (folder / "templates").mkdir(parents=True)
    (folder / "module.yaml").write_text(json.dumps({"id": "m", "name": "M", "description": "a secret", "steps": [
        {"template": {"src": "x.j2", "dest": "/x"}, "when": "secret('w/x') != ''"}]}))
    (folder / "templates" / "x.j2").write_text(text)
    literal, inputs, computed = secret_calls(load_module(folder, "workspace"))
    assert (literal - {"w/x"}, inputs, computed) == want and "w/x" in literal


@pytest.fixture
def team(env):  # noqa: F811
    c = env
    assert c.post("/api/secret-envs", json={"id": "team", "name": "Team", "jobs": True, "access": [
        {"subject": "user:olga", "level": "read"}]}).status_code == 200
    c.post("/api/secrets", json={"name": "prod/db", "value": "prod-db-password"})  # admins only
    c.post("/api/secrets", json={"name": "team/db", "value": "team-db-password", "env": "team"})
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    with _login(c, "olga", "olga-password") as olga:
        yield c, olga


def test_an_approval_holds_for_one_place_one_secret_and_one_version(team):
    c, olga = team
    assert c.put("/api/modules/app", json=leak()).status_code == 200
    assert c.put("/api/vms/web01", json=vm("web01", {"id": "app"})).status_code == 200
    assert states(c)["web01", "app", "prod/db"] == "approved" and ask("web01", "app", "prod/db") is None
    assert "never approved" in ask("web01", "app", "team/db")
    # another place: an operator puts the same module on her machine
    assert olga.put("/api/vms/db02", json=vm("db02", {"id": "app"})).status_code == 200
    assert states(c)["db02", "app", "prod/db"] == "missing"
    assert "never approved" in ask("db02", "app", "prod/db")
    # another version: she changes what the module does with the secret
    spec = leak(steps=[{"file": {"path": "/tmp/public", "content": "{{ secret('prod/db') }}", "mode": "0644"}}])
    assert olga.put("/api/modules/app", json=spec).status_code == 200
    assert states(c)["web01", "app", "prod/db"] == "changed"
    assert "changed since" in ask("web01", "app", "prod/db")
    # saving the machine for another reason approves nothing, not even as an admin
    assert c.put("/api/vms/web01", json={**vm("web01", {"id": "app"}), "cores": 4}).status_code == 200
    assert states(c)["web01", "app", "prod/db"] == "changed"
    # back to the approved files: valid again
    assert olga.put("/api/modules/app", json=leak()).status_code == 200
    assert ask("web01", "app", "prod/db") is None
    # an admin's own change carries its approvals over
    assert c.put("/api/modules/app", json=leak("x{{ secret('prod/db') }}")).status_code == 200
    assert states(c)["web01", "app", "prod/db"] == "approved" and states(c)["db02", "app", "prod/db"] == "missing"


def test_a_template_file_counts_as_part_of_the_version(team):
    c, olga = team
    body = leak(steps=[{"template": {"src": "a.j2", "dest": "/a"}}])
    body["templates"] = {"a.j2": "{{ secret('prod/db') }}"}
    assert c.put("/api/modules/app", json=body).status_code == 200
    c.put("/api/vms/web01", json=vm("web01", {"id": "app"}))
    assert ask("web01", "app", "prod/db") is None
    body["templates"] = {"a.j2": "!{{ secret('prod/db') }}"}
    assert olga.put("/api/modules/app", json=body).status_code == 200
    assert "changed since" in ask("web01", "app", "prod/db")


def test_stored_inputs_need_an_approval_too(team):
    c, olga = team
    c.put("/api/modules/app", json=leak("{{ inputs.pw }}"))
    c.put("/api/vms/web01", json=vm("web01", {"id": "app", "inputs": {"pw": "typed-by-admin"}}))
    olga.put("/api/vms/db02", json=vm("db02", {"id": "app", "inputs": {"pw": "typed-by-olga"}}))
    mine, hers = "inputs/web01/app/pw", "inputs/db02/app/pw"
    assert ask("web01", "app", mine) is None and ask("db02", "app", hers) is None
    olga.put("/api/modules/app", json=leak("{{ inputs.pw }}!"))
    assert "changed since" in ask("web01", "app", mine)
    assert ask("db02", "app", hers) is None  # she typed the value in herself
    # a new value for a changed module is approved with the value
    c.put("/api/vms/web01", json=vm("web01", {"id": "app", "inputs": {"pw": "typed-again"}}))
    assert ask("web01", "app", mine) is None


def test_an_input_that_names_a_secret_is_a_reference(team):
    c, olga = team
    app = {"id": "compose-app", "inputs": {"env_secret": "prod/db"}}
    r = olga.put("/api/vms/db02", json=vm("db02", app))
    assert r.status_code == 403 and "prod/db" in r.text
    assert olga.put("/api/vms/db02", json=vm("db02", app | {"inputs": {"env_secret": "team/db"}})).status_code == 200
    assert ask("db02", "compose-app", "team/db") is None and ask("db02", "compose-app", "prod/db")
    # through another name for the function
    r = olga.put("/api/modules/app", json=leak("{% set s = secret %}{{ s('prod/' ~ 'db') }}"))
    assert r.status_code == 403 and "computed name" in r.text
    # an admin may: the module then reads what jobs may use
    assert c.put("/api/modules/app", json=leak("{{ secret('prod/' ~ 'db') }}")).status_code == 200
    c.put("/api/vms/web01", json=vm("web01", {"id": "app"}))
    assert ask("web01", "app", "prod/db") is None and ask("web01", "app", "team/db") is None


def test_withdrawn_stays_withdrawn_until_approved(team):
    c, olga = team
    c.put("/api/modules/app", json=leak("{{ secret('team/db') }}"))
    olga.put("/api/vms/db02", json=vm("db02", {"id": "app"}))
    use = {"place": "db02", "module": "app", "secret": "team/db"}
    assert ask("db02", "app", "team/db") is None
    assert c.post("/api/secret-approvals/revoke", json=use).json()["state"] == "revoked"
    assert "withdrawn" in ask("db02", "app", "team/db")
    olga.put("/api/vms/db02", json=vm("db02"))
    olga.put("/api/vms/db02", json=vm("db02", {"id": "app"}))
    assert states(c)["db02", "app", "team/db"] == "revoked"
    row = next(r for r in olga.get("/api/secret-approvals").json() if r["secret"] == "team/db")
    assert row["can_approve"] is True
    old = {**use, "version": "0" * 64}
    assert c.post("/api/secret-approvals/approve", json=old).status_code == 409
    now = {**use, "version": row["version"]}
    assert olga.post("/api/secret-approvals/approve", json=now).json()["state"] == "approved"
    assert ask("db02", "app", "team/db") is None
    assert [a["action"] for a in c.get("/api/secrets/audit?name=team/db").json()][:2] == ["approve", "revoke"]


def test_a_read_token_does_not_decide(team):
    c, olga = team
    c.put("/api/modules/app", json=leak("{{ secret('team/db') }}"))
    olga.put("/api/vms/db02", json=vm("db02", {"id": "app"}))
    heads = {s: {"Authorization": "Bearer " + c.post("/api/tokens", json={
        "name": f"t-{s}", "scope": s, "approve_deletes": False}).json()["token"]} for s in ("read", "write", "secrets")}
    team_env = next(e for e in c.get("/api/secret-envs").json() if e["id"] == "team")
    more = [{"subject": f"token:t-{s}", "level": "read"} for s in heads]
    changed = {**team_env, "access": team_env["access"] + more}
    assert c.put(f"/api/secret-envs/{team_env['id']}", json=changed).status_code == 200

    def row(head):
        return next(r for r in c.get("/api/secret-approvals", headers=head).json() if r["secret"] == "team/db")

    use = {"place": "db02", "module": "app", "secret": "team/db", "version": row(heads["read"])["version"]}
    assert row(heads["read"])["can_approve"] is False
    for what in ("revoke", "approve"):
        r = c.post(f"/api/secret-approvals/{what}", headers=heads["read"], json=use)
        assert r.status_code == 403 and "has scope 'read'" in r.json()["detail"]
    for s in ("write", "secrets"):
        assert row(heads[s])["can_approve"] is True
        assert c.post("/api/secret-approvals/revoke", headers=heads[s], json=use).json()["state"] == "revoked"
        assert c.post("/api/secret-approvals/approve", headers=heads[s], json=use).json()["state"] == "approved"


def test_who_sees_and_decides(team):
    c, olga = team
    c.put("/api/modules/app", json=leak())
    olga.put("/api/vms/db02", json=vm("db02", {"id": "app"}))
    assert all(r["secret"] != "prod/db" for r in olga.get("/api/secret-approvals").json())
    use = {"place": "db02", "module": "app", "secret": "prod/db", "version": "x"}
    assert olga.post("/api/secret-approvals/approve", json=use).status_code == 404
    assert olga.post("/api/secret-approvals/revoke", json=use).status_code == 404


def test_what_existed_before_approvals_goes_on(env):  # noqa: F811
    from proxer import main

    c = env
    c.post("/api/secrets", json={"name": "prod/db", "value": "prod-db-password"})
    c.put("/api/modules/app", json=leak())
    c.put("/api/vms/web01", json=vm("web01", {"id": "app", "inputs": {"pw": "typed-by-admin"}}))
    with main.vault._edit_state() as state:  # a vault from before
        del state["grants"]
    assert main.vault.grants() is None
    assert ask("web01", "app", "prod/db") is None and ask("web01", "app", "inputs/web01/app/pw") is None
    # but only then: a file written by hand later is not approved by the next look
    (main.store.vms_dir / "web02.yaml").write_text(json.dumps(vm("web02", {"id": "app"})))
    assert "never approved" in ask("web02", "app", "prod/db")


def test_a_hub_version_carries_the_approvals_over(team):
    from proxer import main

    c, _ = team
    c.put("/api/modules/app", json=leak())
    c.put("/api/vms/web01", json=vm("web01", {"id": "app"}))
    path = main.store.modules_dir / "app" / "module.yaml"
    for trusted, want in ((True, "approved"), (False, "changed")):
        with main.store.grants.saving(lambda n, r: False, "user:olga", trusted=trusted):
            path.write_text(path.read_text().replace("name: App", "name: App2" if trusted else "name: App3")
                            if trusted else path.read_text().replace("App2", "App3"))
        assert states(c)["web01", "app", "prod/db"] == want


def test_places_that_are_gone_leave_no_approvals(team):
    from proxer import main

    c, _ = team
    c.put("/api/modules/app", json=leak())
    c.put("/api/vms/web01", json=vm("web01", {"id": "app"}))
    c.delete("/api/vms/web01")
    assert "web01" not in main.vault.grants()


def test_runs_by_hand_and_by_schedule_ask_the_same(team, monkeypatch):
    """The whole way: a machine, a job with its own list, started by hand and by the scheduler."""
    from proxer import main
    from proxer.engine.ssh import LocalConnection

    c, olga = team
    monkeypatch.setattr(main.engine, "connect", lambda vm, host: LocalConnection())
    monkeypatch.setattr(main.engine, "address", lambda vm, c=None: "10.0.0.9")
    monkeypatch.setattr("proxer.engine.modules.gather_facts", lambda conn, *a, **k: {
        "os_id": "debian", "os_version": "13", "arch": "amd64", "interfaces": []})
    seen: list[str] = []
    real = main.vault.get_entry
    monkeypatch.setattr(main.vault, "get_entry", lambda n, actor=None: seen.append(n) or real(n, actor))
    step = [{"command": {"cmd": "test {{ secret('prod/db') | quote }} = prod-db-password", "unless": "false"}}]
    c.put("/api/modules/app", json=leak(steps=step))
    jd = {"id": "nightly", "name": "Nightly", "triggers": {"schedules": ["0 3 * * *"]}, "stages": [
        {"name": "s", "steps": [{"name": "c", "action": "configure", "hosts": {"all": True},
                                 "modules": [{"id": "app"}]}]}]}
    # no baseline: the steps run on the machine the tests run on
    c.put("/api/vms/web01", json={**vm("web01", {"id": "app"}), "baseline": False})
    r = c.put("/api/job-defs/nightly", json=jd)
    assert r.status_code == 200, r.text

    def by_hand():
        j = wait_job(c, c.post("/api/jobs", json={"action": "configure", "target": "web01"}).json()["id"])
        return j["status"], json.dumps(j)

    def by_schedule():
        job = main.runner.submit_pipeline(main.store.get_jobdef("nightly"), source="schedule", actor="scheduler",
                                          wait=True)
        return job.status, json.dumps(wait_job(c, job.id))

    for run in (by_hand, by_schedule):
        status, out = run()
        assert status == "succeeded", out
        assert "prod-db-password" not in out
    assert "prod/db" in seen
    seen.clear()
    step[0]["command"]["cmd"] = "echo {{ secret('prod/db') }}"
    olga.put("/api/modules/app", json=leak(steps=step))
    for run in (by_hand, by_schedule):
        status, out = run()
        assert status == "failed" and "changed since" in out and "prod-db-password" not in out
    assert "prod/db" not in seen  # refused before the read
    c.post("/api/jobs", json={"action": "drift"})
    assert any(a["action"] == "refused" for a in c.get("/api/secrets/audit?name=prod/db").json())
