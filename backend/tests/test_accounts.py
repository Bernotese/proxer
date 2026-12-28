"""Users with roles, secret environments with access rules, the secrets token scope, and
${secret:...} references in module inputs (generated when missing)."""
import base64
import json

import pytest
from fastapi.testclient import TestClient
from hub012 import hub_modules
from test_api import PW, env, run  # noqa: F401  (fixture)

from proxer.auth import Auth
from proxer.engine.modules import check_inputs, check_secret_refs, resolve_inputs, secret_refs
from proxer.vault import Principal, Vault, access_level


def _login(c, user, pw):
    other = TestClient(c.main.app)
    r = other.post("/api/auth/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return other


def test_users_roles_and_sessions(env):  # noqa: F811
    c = env
    me = c.get("/api/auth/me").json()
    assert (me["kind"], me["name"], me["role"], me["owner"]) == ("user", "admin", "admin", True)
    r = c.post("/api/users", json={"name": "alice", "password": "alice-password", "role": "operator"})
    assert r.status_code == 200 and r.json()["role"] == "operator" and "hash" not in r.json()
    assert c.post("/api/users", json={"name": "alice", "password": "x" * 10}).status_code == 422
    assert c.post("/api/users", json={"name": "Bad-Name", "password": "x" * 10}).status_code == 422
    c.post("/api/users", json={"name": "bob", "password": "bob-password", "role": "viewer"})
    assert "alice-password" not in (c.tmp / "etc" / "users.json").read_text()

    alice, bob = _login(c, "alice", "alice-password"), _login(c, "bob", "bob-password")
    with alice, bob:
        assert alice.get("/api/auth/me").json()["role"] == "operator"
        assert alice.put("/api/vms/web09", json={"name": "web09"}).status_code == 200  # operator writes
        assert bob.get("/api/vms").status_code == 200
        assert bob.put("/api/vms/web10", json={"name": "web10"}).status_code == 403  # viewer reads only
        assert alice.get("/api/users").status_code == 403 and alice.get("/api/tokens").status_code == 403
        assert alice.post("/api/secret-envs", json={"id": "x", "name": "X"}).status_code == 403
        # secrets: nothing without a grant, then by role
        c.post("/api/secrets", json={"name": "app/db", "kind": "password", "value": "app-db-password"})
        assert alice.get("/api/secrets").json() == []
        c.put("/api/secret-envs/default", json={"name": "General", "access": [{"subject": "role:operator",
                                                                               "level": "read"}]})
        assert [m["name"] for m in alice.get("/api/secrets").json()] == ["app/db"]
        assert alice.post("/api/secrets/app/db/reveal").json()["value"] == "app-db-password"
        assert bob.get("/api/secrets").json() == []
        # own password: logs out own other sessions only
        assert alice.post("/api/auth/password", json={"current": "alice-password", "new": "alice-new-pw"}
                          ).status_code == 200
        assert alice.get("/api/vms").status_code == 200 and bob.get("/api/vms").status_code == 200
        # a new role or disabling logs the user out
        assert c.put("/api/users/bob", json={"role": "operator"}).json()["role"] == "operator"
        assert bob.get("/api/vms").status_code == 401
        assert c.put("/api/users/alice", json={"disabled": True}).status_code == 200
        assert alice.get("/api/vms").status_code == 401
        assert TestClient(c.main.app).post("/api/auth/login", json={"username": "alice", "password": "alice-new-pw"}
                                           ).status_code == 401
    # a viewer can log out (POST with read scope), and the session is gone on the server
    c.post("/api/users", json={"name": "vera", "password": "vera-password", "role": "viewer"})
    vera = _login(c, "vera", "vera-password")
    with vera:
        cookie = vera.cookies.get("proxer_session")
        assert vera.post("/api/auth/logout").status_code == 200
        assert TestClient(c.main.app).get("/api/vms", cookies={"proxer_session": cookie}).status_code == 401
    assert c.delete("/api/users/vera").status_code == 200
    # the owner cannot be removed or demoted; you cannot remove yourself
    assert c.delete("/api/users/admin").status_code == 422
    assert c.put("/api/users/admin", json={"role": "viewer"}).status_code == 422
    assert c.delete("/api/users/bob").json()["ok"]
    assert [u["name"] for u in c.get("/api/users").json()] == ["admin", "alice"]
    audit = json.dumps(c.get("/api/secrets/audit").json())
    assert "user-create" in audit and "alice-password" not in audit


def test_owner_password_still_works_as_before(tmp_path):
    a = Auth(tmp_path / "admin.hash", tmp_path / "session.key")
    a.set_password("owner password")
    tok = a.issue()
    assert a.session_user(tok) == "admin"
    legacy = f"admin-0123456789abcdef.{int(__import__('time').time()) + 60}"
    assert a.session_user(f"{legacy}.{a._sign(legacy)}") == "admin"  # cookies from before users
    a.create_user("carol", "carol password", "viewer")
    t2 = a.issue("carol")
    assert a.session_user(t2) == "carol" and a.role("carol") == "viewer"
    a.set_password("carol new pw", "carol")
    assert a.session_user(t2) is None and a.check_password("carol new pw", "carol")
    t3 = a.issue("carol")
    a.delete_user("carol")
    assert a.session_user(t3) is None
    with pytest.raises(KeyError):  # no cookie for an account that does not exist
        a.issue("carol")


def test_secrets_scope_token_for_agents(env):  # noqa: F811
    c = env
    tok = c.post("/api/tokens", json={"name": "claude", "scope": "secrets"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    c.post("/api/secret-envs", json={"id": "agents", "name": "AI agents", "color": "purple",
                                     "access": [{"subject": "token:claude", "level": "write"}]})
    c.post("/api/secrets", json={"name": "admin/root", "kind": "password", "value": "only-for-admins"})
    assert c.get("/api/vms", headers=h).status_code == 403  # nothing outside the secret store
    assert c.get("/api/auth/me", headers=h).json()["scope"] == "secrets"
    assert c.get("/api/secrets", headers=h).json() == []
    r = c.post("/api/secrets", headers=h, json={"name": "agents/api-key", "kind": "token", "generate": True,
                                                "env": "agents"})
    assert r.status_code == 200, r.text
    assert c.post("/api/secrets/agents/api-key/reveal", headers=h).status_code == 200
    assert c.get("/api/secrets/admin/root", headers=h).status_code == 404
    assert c.post("/api/secrets", headers=h, json={"name": "admin/root", "value": "x" * 8}).status_code == 403
    assert c.put("/api/secret-envs/agents", headers=h, json={"name": "mine", "access": []}).status_code == 403
    assert [e["id"] for e in c.get("/api/secret-envs", headers=h).json()] == ["agents"]
    assert c.get("/api/secret-envs/subjects", headers=h).status_code == 403
    assert "claude" in json.dumps(c.get("/api/secret-envs/subjects").json())
    assert c.get("/api/secrets/audit", headers=h).json()[0]["name"] == "agents/api-key"


def test_secret_refs_parse_and_check():
    v = "ROOT=${secret:apps/db-root|generate,length=24,charset=symbols,env=apps}\nKEY=${secret:certs/x#private_key}"
    refs = secret_refs(v)
    assert [(r["name"], r["field"], r["generate"], r["env"]) for r in refs] == [
        ("apps/db-root", None, True, "apps"), ("certs/x", "private_key", False, None)]
    assert check_secret_refs(v) == []
    assert check_secret_refs("${secret:Bad}") and check_secret_refs("${secret:a|length=3}")
    assert check_secret_refs("${secret:a|nope}") and check_secret_refs("${secret:a")
    mod = hub_modules()["container"]
    # pattern checks are skipped for a reference, the value is checked once read
    assert check_inputs(mod, {"image": "${secret:img/name}", "env": v}) == []
    out = resolve_inputs(mod, {"env": v}, {}, refs=lambda n, f, o: f"<{n}:{f}:{o.get('length')}>")
    assert out["env"] == "ROOT=<apps/db-root:None:24>\nKEY=<certs/x:private_key:None>"


def test_access_levels(tmp_path):
    v = Vault(tmp_path / "v.enc", tmp_path / "v.key")
    v.init()
    v.save_env("lab", name="Lab", jobs=False, access=[{"subject": "role:viewer", "level": "list"},
                                                      {"subject": "user:dave", "level": "write"}], create=True)
    lab = v.env("lab")
    assert access_level(lab, Principal("user", "dave", "viewer")) == "write"
    assert access_level(lab, Principal("user", "erin", "viewer")) == "list"
    assert access_level(lab, Principal("user", "erin", "operator")) == "none"
    assert access_level(lab, Principal("user", "x", "admin")) == "write"
    assert access_level(lab, Principal("token", "t", "write")) == "none"
    assert access_level(lab, Principal("job", "j1")) == "none"  # jobs: false
    assert access_level(v.env("default"), Principal("job", "j1")) == "write"
    v.put("old/entry", "value-123456", "password")
    v.put("inputs/web/pg/pw", "value-123456", "password")
    assert v.env_of("old/entry") == "default" and v.env_of("inputs/web/pg/pw") == "modules"
    assert v.move("old/entry", "lab") and v.env_of("old/entry") == "lab"
    assert [e["id"] for e in v.envs()] == ["default", "modules", "lab"]


def test_pipeline_generates_container_password_from_ref(env):  # noqa: F811
    """A container's admin password through its environment: generated on the first run, kept after."""
    c = env
    body = (
        "id: ctr\nname: Container\ninputs:\n  env: {type: text, label: Environment}\n"
        "steps:\n  - file: {dest: /etc/ctr.env, mode: '0600', content: '{{ inputs.env }}'}\n")
    assert c.put("/api/modules/ctr", json={"yaml": body}).status_code == 200
    c.post("/api/secret-envs", json={"id": "apps", "name": "Apps"})
    c.post("/api/secret-envs", json={"id": "locked", "name": "Locked", "jobs": False})
    c.post("/api/secrets", json={"name": "locked/pw", "kind": "password", "value": "locked-password", "env": "locked"})
    vm = {"name": "app01", "network": {"mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"},
          "modules": [{"id": "ctr", "inputs": {
              "env": "MARIADB_ROOT_PASSWORD=${secret:apps/mariadb-root|generate,length=28,env=apps}\n"}}]}
    assert c.put("/api/vms/app01", json=vm).status_code == 200
    assert "${secret:apps/mariadb-root" in (c.ws / "vms" / "app01.yaml").read_text()
    job = run(c, "configure", "app01")
    assert job["status"] == "succeeded", "\n".join(x for x in job["log"] if x[:1] in "✘!")
    pw = c.main.vault.get("apps/mariadb-root")
    meta = c.main.vault.meta("apps/mariadb-root")
    assert pw and len(pw) == 28 and meta["env"] == "apps" and meta["created_by"] == f"job:{job['id']}"
    assert pw not in json.dumps(job)
    sent = base64.b64encode(f"MARIADB_ROOT_PASSWORD={pw}\n".encode()).decode()
    assert any(sent in x for x in c.guests["app01"].scripts)
    used = c.get("/api/secrets/apps/mariadb-root").json()["used_by"]
    assert {"kind": "vm", "id": "app01", "generate": True} in used
    run(c, "configure", "app01")
    assert c.main.vault.get("apps/mariadb-root") == pw  # not generated again
    # an environment jobs may not use fails the module, without the value
    vm["modules"][0]["inputs"]["env"] = "PW=${secret:locked/pw}\n"
    c.put("/api/vms/app01", json=vm)
    job = run(c, "configure", "app01")
    assert "jobs may not use" in json.dumps(job) and "locked-password" not in json.dumps(job)


def test_cli_user(env, monkeypatch):  # noqa: F811
    import io

    from proxer import cli
    monkeypatch.setattr("sys.stdin", io.StringIO("dana password\n"))
    assert cli.main(["user", "add", "dana", "--role", "operator", "--stdin"]) == 0
    assert env.main.auth.role("dana") == "operator" and env.main.auth.check_password("dana password", "dana")
    monkeypatch.setattr("sys.stdin", io.StringIO("dana other pw\n"))
    assert cli.main(["passwd", "--user", "dana", "--stdin"]) == 0
    assert env.main.auth.check_password("dana other pw", "dana")
    assert cli.main(["user", "remove", "dana"]) == 0 and env.main.auth.role("dana") is None


def test_what_still_names_an_environment(env):  # noqa: F811
    """Before an empty environment is removed: the machines, jobs and modules that would generate a secret there."""
    c = env
    c.post("/api/secret-envs", json={"id": "apps", "name": "Apps"})
    c.post("/api/secret-envs", json={"id": "spare", "name": "Spare"})
    assert c.get("/api/secret-envs/apps/uses").json() == {"uses": []}
    assert c.get("/api/secret-envs/nope/uses").status_code == 404
    body = ("id: ctr\nname: Container\ninputs:\n  env: {type: text, label: Environment}\n"
            "steps:\n  - file: {dest: /etc/ctr.env, mode: '0600', content: '{{ inputs.env }}'}\n")
    assert c.put("/api/modules/ctr", json={"yaml": body}).status_code == 200
    made = ("id: maker\nname: Maker\nsteps:\n  - file: {dest: /etc/maker, mode: '0600', "
            "content: \"{{ secret('apps/maker', generate=true, env='apps') }}\"}\n")
    assert c.put("/api/modules/maker", json={"yaml": made}).status_code == 200
    vm = {"name": "app01", "network": {"mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"},
          "modules": [{"id": "ctr", "inputs": {"env": "PW=${secret:apps/root|generate,length=28,env=apps}\n"}}]}
    assert c.put("/api/vms/app01", json=vm).status_code == 200
    other = {**vm, "name": "app02", "network": {**vm["network"], "address": "10.0.0.6/24"},
             "modules": [{"id": "ctr", "inputs": {"env": "PW=${secret:apps/x|generate}\n"}}]}
    assert c.put("/api/vms/app02", json=other).status_code == 200  # no environment named: the default one
    job = {"id": "seed", "name": "Seed", "stages": [{"name": "s", "steps": [
        {"name": "seed", "action": "configure", "hosts": {"names": ["app02"]}, "modules": [
            {"id": "ctr", "inputs": {"env": "T=${secret:apps/t|generate,kind=token,env=apps}"}}]}]}]}
    assert c.put("/api/job-defs/seed", json=job).status_code == 200
    uses = c.get("/api/secret-envs/apps/uses").json()["uses"]
    assert uses == [{"kind": "vm", "id": "app01"}, {"kind": "job", "id": "seed"}, {"kind": "module", "id": "maker"}]
    assert c.get("/api/secret-envs/spare/uses").json() == {"uses": []}
    # it says nothing a non-admin may not see, and it stops nothing
    c.post("/api/users", json={"name": "alice", "password": "alice-password", "role": "operator"})
    with _login(c, "alice", "alice-password") as alice:
        assert alice.get("/api/secret-envs/apps/uses").status_code == 403
    assert c.delete("/api/secret-envs/apps").status_code == 200
