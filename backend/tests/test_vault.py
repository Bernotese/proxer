"""The secret store: encryption at rest, migration from secrets.yml, API scopes, use in module runs."""
import base64
import datetime
import json
import textwrap

import hub012
import pytest
import yaml
from hub012 import hub_modules
from test_api import WEB, env, run  # noqa: F401  (fixture)
from test_modules import ME, MYGROUP, LocalWithFacts, write_module

from proxer.engine import NullReporter
from proxer.engine.modules import check_inputs, load_modules, make_env, render_value, run_modules
from proxer.models import VM, Baseline, ModuleSelection
from proxer.store import Store, input_secret_name
from proxer.vault import Vault, VaultError, certificate_info, generate_password


def make_vault(tmp_path):
    v = Vault(tmp_path / "ws" / ".proxer" / "vault.enc", tmp_path / "etc" / "vault.key")
    v.init()
    return v


def test_round_trip_and_not_plaintext(tmp_path):
    v = make_vault(tmp_path)
    v.put("db/main", "hunter2-very-secret", "password", "main db", fields={"user": "app-user-name"},
          tags=["db"])
    assert v.get("db/main") == "hunter2-very-secret"
    assert v.get_entry("db/main")["fields"] == {"user": "app-user-name"}
    raw = v.path.read_bytes()
    assert b"hunter2" not in raw and b"app-user-name" not in raw and b"main db" not in raw
    assert v.path.stat().st_mode & 0o777 == 0o600 and v.key_file.stat().st_mode & 0o777 == 0o600
    meta = v.list()
    assert meta[0]["name"] == "db/main" and "value" not in meta[0] and meta[0]["fields"] == ["user"]
    assert meta[0]["created_by"] == "user" and meta[0]["version"] == 1 and meta[0]["tags"] == ["db"]
    # a second instance (another process) reads the same file
    assert Vault(v.path, v.key_file).get("db/main") == "hunter2-very-secret"

    v.put("db/main", "changed-value", "password", source="token:ci")
    m = v.meta("db/main")
    assert m["version"] == 2 and m["created_by"] == "user" and m["updated_by"] == "token:ci"
    assert m["description"] == "main db" and m["tags"] == ["db"]
    v.put("db/main", "changed-value", "password")
    assert v.meta("db/main")["version"] == 2  # same value: no new version
    assert v.delete("db/main") and v.get("db/main") is None and not v.delete("db/main")

    for bad in ("Upper", "/abs", "a//b", "a/../b", "x" * 200, "a/"):
        with pytest.raises(ValueError):
            v.put(bad, "x")
    with pytest.raises(ValueError):
        v.put("ok", "x", kind="nope")


def test_wrong_or_missing_key_fails(tmp_path):
    v = make_vault(tmp_path)
    v.put("a", "secret-value-1")
    other = tmp_path / "other.key"
    other.write_text(base64.b64encode(b"\x01" * 32).decode())
    with pytest.raises(VaultError, match="wrong key") as e:
        Vault(v.path, other).get("a")
    assert "secret-value-1" not in str(e.value)
    assert "wrong key" in Vault(v.path, other).check()
    # a missing key is an error, never a new empty vault
    with pytest.raises(VaultError, match="missing"):
        Vault(v.path, tmp_path / "nokey").init()
    with pytest.raises(VaultError):
        Vault(v.path, tmp_path / "nokey").put("b", "x")
    assert not (tmp_path / "nokey").exists()
    v.key_file.write_text("short")
    with pytest.raises(VaultError, match="256-bit"):
        v.get("a")


def test_ensure_generate_and_audit(tmp_path):
    v = make_vault(tmp_path)
    pw = v.ensure("app/db", length=24, source="job:abc")
    assert len(pw) == 24 and v.ensure("app/db", length=50) == pw
    assert v.meta("app/db")["created_by"] == "job:abc"
    priv = v.ensure("ssh/deploy", kind="ssh-key")
    assert "OPENSSH PRIVATE KEY" in priv and v.meta("ssh/deploy")["info"]["public_key"].startswith("ssh-ed25519 ")
    log = v.audit_log()
    assert [r["action"] for r in log][:3] == ["generate", "read", "generate"]
    assert pw not in v.audit_file.read_text() and v.audit_file.stat().st_mode & 0o777 == 0o600
    assert len(generate_password(64, "hex")) == 64
    with pytest.raises(ValueError):
        generate_password(4)


def _self_signed() -> tuple[str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test.example")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("test.example")]), critical=False)
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode())


def test_certificate_info(tmp_path):
    cert, key = _self_signed()
    v = make_vault(tmp_path)
    v.put("certs/test", cert, "certificate", fields={"private_key": key})
    info = v.meta("certs/test")["info"]
    assert info["subject"] == "CN=test.example" and info["dns_names"] == ["test.example"]
    assert info["not_after"] > info["not_before"]
    assert certificate_info("garbage") == {}


def test_migration_from_secrets_yml(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".proxer").mkdir(parents=True)
    hub012.install_modules(ws, "postgresql")
    (ws / ".proxer" / "secrets.yml").write_text(yaml.safe_dump(
        {"web01": {"postgresql_db_password": "pw-web01"}, "_baseline": {"base_x": "pw-base"}}))
    st = Store(ws, vault=Vault(ws / ".proxer" / "vault.enc", tmp_path / "etc" / "vault.key"))
    st.init()
    assert not (ws / ".proxer" / "secrets.yml").exists()
    # flat <module>_<key> names become <module id>/<key>; one no module has stays as it was
    assert st.vault.get("inputs/web01/postgresql/db_password") == "pw-web01"
    assert st.vault.get("inputs/web01/postgresql_db_password") is None
    assert st.vault.meta("inputs/_baseline/base_x")["created_by"] == "migration"
    assert st.secret_keys("web01") == ["postgresql/db_password", "postgresql_db_password"]
    st.save_vm(VM(name="web01", image="debian-13", modules=[ModuleSelection(id="postgresql")]))
    assert st.run_secrets("web01") == {"postgresql": {"db_password": "pw-web01"}}
    st.init()  # again: nothing to do
    assert st.vault.meta("inputs/web01/postgresql/db_password")["version"] == 1


def test_baseline_secrets_only_reach_modules_from_the_baseline(tmp_path):
    ws = tmp_path / "ws"
    st = Store(ws, vault=Vault(ws / ".proxer" / "vault.enc", tmp_path / "etc" / "vault.key"))
    st.init()
    st.save_baseline(Baseline(enabled=True, modules=[ModuleSelection(id="postgresql",
                                                                   inputs={"db_password": "baseline-pw"})]))
    st.save_vm(VM(name="inherits"))
    st.save_vm(VM(name="optout", baseline=False, modules=[ModuleSelection(id="postgresql")]))
    st.save_vm(VM(name="override", modules=[ModuleSelection(id="postgresql")]))
    st.save_vm(VM(name="own", modules=[ModuleSelection(id="postgresql", inputs={"db_password": "own-password"})]))
    assert st.run_secrets("inherits") == {"postgresql": {"db_password": "baseline-pw"}}
    assert st.run_secrets("optout") == {}
    assert st.run_secrets("override") == {}  # the VM's own postgresql has no password of its own
    assert st.run_secrets("own") == {"postgresql": {"db_password": "own-password"}}
    b = st.load_baseline()
    b.exclude = ["inherits"]
    st.save_baseline(b)
    assert st.run_secrets("inherits") == {}
    b.exclude, b.enabled = [], False
    st.save_baseline(b)
    assert st.run_secrets("inherits") == {}

    # module "a-b" key "c" and module "a" key "b_c" no longer share a name
    assert input_secret_name("x", "a-b", "c") != input_secret_name("x", "a", "b_c")
    # values for inputs a module does not (or no longer) have are not written to git
    st.save_vm(VM(name="stale", modules=[ModuleSelection(id="postgresql", inputs={"old_password": "leak-me-not"})]))
    assert "leak-me-not" not in (ws / "vms" / "stale.yaml").read_text()


def test_secret_in_templates_is_generated_and_masked(tmp_path):
    mods_dir = tmp_path / "modules"
    root = tmp_path / "root"
    root.mkdir()
    write_module(mods_dir, "app", f"""
        id: app
        name: App
        inputs:
          db_password: {{type: secret}}
        steps:
          - file: {{dest: "{root}/app.env", content: "PW={{{{ secret('app/db', generate=True, length=20) }}}}\\n",
                      owner: {ME}, group: {MYGROUP}}}
          - file: {{dest: "{root}/ref.env", content: "REF={{{{ inputs.db_password }}}}\\n",
                      owner: {ME}, group: {MYGROUP}}}
          - name: leaks
            command: {{cmd: "echo {{{{ secret('app/db') }}}} {{{{ inputs.db_password }}}}; exit 3",
                       creates: "{root}/never"}}
    """)
    v = make_vault(tmp_path)
    v.put("shared/db", "referenced-secret-value", "password")
    mods = load_modules(mods_dir)
    assert mods["app"].errors == []
    assert check_inputs(mods["app"], {"db_password": "vault:shared/db"}) == []
    assert check_inputs(mods["app"], {"db_password": "vault:Bad Name"}) != []
    r = NullReporter()
    res = run_modules(LocalWithFacts(), {"name": "web01"}, [("app", {"db_password": "vault:shared/db"})], mods, {},
                      r, vault=v, actor="job:j1")
    pw = v.get("app/db")
    assert len(pw) == 20 and v.meta("app/db")["created_by"] == "job:j1"
    assert (root / "app.env").read_text() == f"PW={pw}\n"
    assert (root / "ref.env").read_text() == "REF=referenced-secret-value\n"
    assert res.failed  # the command exits 3 and prints both values
    dump = json.dumps({"lines": r.lines, "events": r.events, "res": [x.to_dict() for x in res.results]},
                      ensure_ascii=False)
    assert pw not in dump and "referenced-secret-value" not in dump and "••••" in dump
    assert {"read", "generate"} <= {x["action"] for x in v.audit_log()}

    # a missing reference fails the module, naming the entry only
    r = NullReporter()
    res = run_modules(LocalWithFacts(), {"name": "web01"}, [("app", {"db_password": "vault:nope"})], mods, {},
                      r, vault=v)
    assert res.failed and "vault entry 'nope' does not exist" in res.results[0].detail

    # outside a run (preview, lint) secret() is not available, and the sandbox still holds
    jenv = make_env(None)
    with pytest.raises(Exception, match="only available"):
        render_value(jenv, "{{ secret('app/db') }}", {})


def _token(c, scope):
    r = c.post("/api/tokens", json={"name": f"t-{scope}", "scope": scope, "approve_deletes": False})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_a_read_token_never_changes_a_secret(env):  # noqa: F811
    c = env
    tokens = {s: _token(c, s) for s in ("read", "write", "secrets")}
    c.post("/api/users", json={"name": "vera", "password": "a long password", "role": "viewer"})
    grants = [{"subject": s, "level": "write"} for s in (*(f"token:t-{s}" for s in tokens), "user:vera")]
    assert c.put("/api/secret-envs/default", json={"name": "General", "access": grants}).status_code == 200
    assert c.post("/api/secrets", json={"name": "app/db", "value": "the-value"}).status_code == 200
    levels = {t["name"]: t["envs"][0]["level"] for t in c.get("/api/tokens").json()}
    assert levels == {"t-read": "read", "t-write": "write", "t-secrets": "write"}

    read = tokens["read"]
    for r in (c.post("/api/secrets", headers=read, json={"name": "new", "value": "yyyyyy"}),
              c.put("/api/secrets/new", headers=read, json={"value": "yyyyyy"}),
              c.put("/api/secrets/app/db", headers=read, json={"value": "yyyyyy"}),
              c.put("/api/secrets/app/db", headers=read, json={"description": "only the words"}),
              c.put("/api/secrets/x/reveal", headers=read, json={"value": "yyyyyy"}),
              c.delete("/api/secrets/app/db", headers=read)):
        assert r.status_code == 403 and "has scope 'read', which does not allow" in r.json()["detail"]
    # reading stays as it was
    assert [m["name"] for m in c.get("/api/secrets", headers=read).json()] == ["app/db"]
    assert c.get("/api/secrets/app/db", headers=read).status_code == 200
    assert c.post("/api/secrets/app/db/reveal", headers=read).json()["value"] == "the-value"
    assert c.post("/api/secrets/generate", headers=read, json={"length": 16}).status_code == 200
    assert c.get("/api/secret-envs", headers=read).json()[0]["level"] == "read"
    # the other scopes still write
    for s in ("write", "secrets"):
        new = {"name": f"by/{s}", "value": "yyyyyy"}
        assert c.post("/api/secrets", headers=tokens[s], json=new).status_code == 200
        assert c.delete(f"/api/secrets/by/{s}", headers=tokens[s]).status_code == 200
    # and so does a person who only looks at everything else: an admin granted it by name
    c.cookies.clear()
    assert c.post("/api/auth/login", json={"username": "vera", "password": "a long password"}).status_code == 200
    assert c.put("/api/secrets/app/db", json={"value": "zzzzzz"}).status_code == 200


def test_secrets_api_and_scopes(env):  # noqa: F811
    c = env
    r = c.post("/api/secrets", json={"name": "db/main", "kind": "password", "value": "api-secret-1",
                                     "description": "main", "tags": ["db"]})
    assert r.status_code == 200, r.text
    assert r.json()["created_by"] == "user:admin" and "value" not in r.json()
    assert c.post("/api/secrets", json={"name": "db/main", "value": "x"}).status_code == 409
    assert c.post("/api/secrets", json={"name": "audit", "value": "x"}).status_code == 422
    assert c.post("/api/secrets", json={"name": "Bad", "value": "x"}).status_code == 422
    r = c.post("/api/secrets", json={"name": "gen/pw", "kind": "password", "generate": True, "length": 40})
    assert r.status_code == 200
    r = c.post("/api/secrets", json={"name": "gen/key", "kind": "ssh-key", "generate": True})
    assert r.json()["info"]["public_key"].startswith("ssh-ed25519")

    listing = c.get("/api/secrets").json()
    assert [m["name"] for m in listing] == ["db/main", "gen/key", "gen/pw"]
    assert "api-secret-1" not in json.dumps(listing)
    assert [m["name"] for m in c.get("/api/secrets", params={"prefix": "gen/", "kind": "password"}).json()] == \
        ["gen/pw"]
    assert c.get("/api/secrets/db/main").json()["description"] == "main"
    rev = c.post("/api/secrets/db/main/reveal").json()
    assert rev["value"] == "api-secret-1"
    assert len(c.post("/api/secrets/gen/pw/reveal").json()["value"]) == 40

    # metadata-only PUT keeps the value; PUT with a value bumps the version
    assert c.put("/api/secrets/db/main", json={"kind": "password", "description": "new"}).json()["version"] == 1
    assert c.post("/api/secrets/db/main/reveal").json()["value"] == "api-secret-1"
    assert c.put("/api/secrets/db/main", json={"kind": "password", "value": "api-secret-2"}).json()["version"] == 2

    read, write, admin = _token(c, "read"), _token(c, "write"), _token(c, "admin")
    # Without a grant, tokens that are not admin see no secret at all.
    assert c.get("/api/secrets", headers=read).json() == []
    assert c.get("/api/secrets/db/main", headers=read).status_code == 404
    assert c.post("/api/secrets/db/main/reveal", headers=read).status_code == 404
    assert c.post("/api/secrets", headers=write, json={"name": "x/y", "value": "yyyyyy"}).status_code == 403
    assert c.post("/api/secrets/generate", headers=read, json={"length": 16}).status_code == 200
    # Grants per environment: t-read may read in default, t-write may write in a new "ci" environment.
    r = c.put("/api/secret-envs/default", json={"name": "General", "access": [
        {"subject": "token:t-read", "level": "read"}, {"subject": "token:t-write", "level": "list"}]})
    assert r.status_code == 200, r.text
    assert c.post("/api/secret-envs", headers=write, json={"id": "ci", "name": "CI"}).status_code == 403
    ci = {"id": "ci", "name": "CI", "jobs": False, "access": [{"subject": "token:t-write", "level": "write"}]}
    assert c.post("/api/secret-envs", json=ci).status_code == 200
    assert c.get("/api/secrets/db/main", headers=read).status_code == 200
    assert c.post("/api/secrets/db/main/reveal", headers=read).json()["value"] == "api-secret-2"
    assert c.post("/api/secrets", headers=read, json={"name": "x", "value": "yyyyyy"}).status_code == 403
    assert c.delete("/api/secrets/db/main", headers=read).status_code == 403
    assert c.post("/api/secrets/db/main/reveal", headers=write).status_code == 403  # list only
    assert c.post("/api/secrets", headers=write, json={"name": "ci/token", "kind": "token", "value": "x" * 8}
                  ).status_code == 403  # default env: list only
    r = c.post("/api/secrets", headers=write, json={"name": "ci/token", "kind": "token", "value": "ci-token-value",
                                                    "env": "ci"})
    assert r.status_code == 200 and r.json()["created_by"] == "token:t-write" and r.json()["env"] == "ci"
    assert c.post("/api/secrets/ci/token/reveal", headers=write).json()["value"] == "ci-token-value"
    assert c.get("/api/secrets/ci/token", headers=read).status_code == 404  # t-read has no grant in ci
    assert [e["id"] for e in c.get("/api/secret-envs", headers=read).json()] == ["default"]
    assert "access" not in c.get("/api/secret-envs", headers=read).json()[0]
    # moving into an environment needs write there too
    assert c.put("/api/secrets/ci/token", headers=write, json={"kind": "token", "env": "default"}).status_code == 403
    assert c.post("/api/secrets/ci/token/reveal", headers=admin).json()["value"] == "ci-token-value"
    assert c.delete("/api/secret-envs/ci").status_code == 422  # not empty
    toks = {t["name"]: t for t in c.get("/api/tokens").json()}
    assert toks["t-write"]["envs"] == [{"env": "default", "name": "General", "level": "list"},
                                       {"env": "ci", "name": "CI", "level": "write"}]

    audit = c.get("/api/secrets/audit").json()
    assert {"actor": "token:t-admin", "action": "reveal", "name": "ci/token"}.items() <= audit[0].items()
    text = (c.ws / ".proxer" / "vault-audit.jsonl").read_text()
    assert "api-secret" not in text and "ci-token-value" not in text
    assert c.delete("/api/secrets/ci/token", headers=write).json()["ok"]
    assert c.get("/api/secrets/ci/token").status_code == 404
    assert c.delete("/api/secret-envs/ci").json()["ok"]
    assert c.delete("/api/tokens/t-read").json()["ok"]  # its grants go with it
    assert c.get("/api/secret-envs").json()[0]["access"] == [{"subject": "token:t-write", "level": "list"}]
    assert c.get("/api/files/content", params={"path": ".proxer/vault.enc"}).status_code == 404
    assert any(x["id"] == "vault" and x["ok"] for x in c.get("/api/doctor").json())


def test_job_generates_secret_and_masks_it(env):  # noqa: F811
    c = env
    body = textwrap.dedent("""\
        id: app
        name: App
        inputs:
          db_password: {type: secret}
        steps:
          - file:
              dest: /etc/app.env
              content: "PW={{ secret('app/db', generate=True) }} REF={{ inputs.db_password }}\\n"
    """)
    assert c.put("/api/modules/app", json={"yaml": body}).status_code == 200
    c.post("/api/secrets", json={"name": "shared/db", "kind": "password", "value": "shared-db-password"})
    vm = {"name": "app01", "network": {"mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"},
          "modules": [{"id": "app", "inputs": {"db_password": "vault:shared/db"}}]}
    r = c.put("/api/vms/app01", json=vm)
    assert r.status_code == 200, r.text
    assert "vault:shared/db" in (c.ws / "vms" / "app01.yaml").read_text()  # a reference is not a secret
    job = run(c, "configure", "app01")
    pw = c.main.vault.get("app/db")
    assert pw and c.main.vault.meta("app/db")["created_by"] == f"job:{job['id']}"
    sent = "\n".join(c.guests["app01"].scripts)
    assert pw in sent or base64.b64encode(f"PW={pw}".encode()).decode()[:8] in sent
    stored = (c.ws / ".proxer" / "jobs" / f"{job['id']}.json").read_text()
    assert pw not in json.dumps(job) and pw not in stored and "shared-db-password" not in stored

    # a plain secret input saved through the API ends up in the vault, recorded with the actor
    r = c.put("/api/vms/web01", json=WEB)
    assert c.get("/api/secrets/inputs/web01/postgresql/db_password").json()["created_by"] == "user:admin"


def test_secret_rules_lint_and_short_values(tmp_path):
    mods_dir = tmp_path / "modules"
    write_module(mods_dir, "bad", """
        id: bad
        name: Bad
        inputs:
          pw: {type: secret, default: "in-git-forever"}
        steps: []
    """)
    assert any("cannot have a default" in e for e in load_modules(mods_dir)["bad"].errors)
    pg = hub_modules()["postgresql"]
    assert any("at least 6" in e for e in check_inputs(pg, {"db_password": "abc"}))
    assert check_inputs(pg, {"db_password": "long-enough"}) == []
    v = make_vault(tmp_path)
    with pytest.raises(ValueError, match="at least 6"):
        v.put("short", "abc", "password")
    v.put("short-text", "abc", "text")  # other kinds may be short


class _Down:
    host = "10.0.0.9"

    def __init__(self, leak):
        self.leak = leak

    def run(self, script, timeout=900):
        from proxer.engine.ssh import Result
        return Result(255, "", f"permission denied for {self.leak}")


def test_results_are_masked_too(tmp_path):
    """Errors, step labels (loop items) and details are masked in the result, which drift.json stores."""
    r = NullReporter()
    res = run_modules(_Down("stored-secret-1"), {"name": "a"}, [("postgresql", {})], hub_modules(),
                      {"postgresql": {"db_password": "stored-secret-1"}}, r)
    assert res.error and "stored-secret-1" not in res.error and "stored-secret-1" not in json.dumps(r.lines)

    mods_dir = tmp_path / "modules"
    root = tmp_path / "root"
    root.mkdir()
    write_module(mods_dir, "loopy", f"""
        id: loopy
        name: Loopy
        inputs:
          pw: {{type: secret}}
        steps:
          - name: write
            loop: "{{{{ [inputs.pw] }}}}"
            command: {{cmd: "false", creates: "{root}/never"}}
    """)
    r = NullReporter()
    res = run_modules(LocalWithFacts(), {"name": "a"}, [("loopy", {"pw": "loop-secret-9"})], load_modules(mods_dir),
                      {}, r)
    dump = json.dumps([x.to_dict() for x in res.results]) + json.dumps(r.events) + json.dumps(r.lines)
    assert res.failed and "loop-secret-9" not in dump


def test_compose_env_from_vault(tmp_path):
    v = make_vault(tmp_path)
    v.put("stacks/app/env", "DB_PASSWORD=compose-secret-1\n", "text")
    mods = hub_modules()
    r = NullReporter()

    class Guest(LocalWithFacts):
        def run(self, script, timeout=900):
            self.scripts.append(script)
            from proxer.engine.ssh import Result
            if "/etc/os-release" in script:
                return Result(0, "ubuntu\n24.04\nnoble\namd64\ntesthost\n2\n2048\n", "")
            return Result(0, "", "")

    g = Guest()
    res = run_modules(g, {"name": "a"}, [("compose-app", {"env_secret": "stacks/app/env"})],
                      {"compose-app": mods["compose-app"]}, {}, r, vault=v, actor="job:x")
    assert not res.error
    assert "compose-secret-1" not in json.dumps(r.lines + [json.dumps(r.events)])
    assert any(base64.b64encode(b"DB_PASSWORD=compose-secret-1\n").decode() in s or "compose-secret-1" in s
               for s in g.scripts)
