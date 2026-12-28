"""App sets and the apps made from them: the format, the modules they give, install, change and removal."""
import time

import pytest
import yaml
from test_api import env  # noqa: F401
from test_module_copies import _app
from test_modules import LocalWithFacts

from proxer.engine import appsets
from proxer.engine.appsets import AppSet, compose_services, derive, lint_set
from proxer.models import App, ModuleSelection

SET = """\
id: notes
name: Notes
version: 1.0.0
category: Documents
ask:
  port: {type: int, default: 8000, label: Port}
  title: {type: string, required: true, label: Title}
  mail_password: {type: secret, label: Mail password}
secrets:
  db_password: {length: 40}
modules:
  - {id: base-tool, shared: true, inputs: {text: from the set}}
  - id: app
    inputs:
      text: "{{ values.title | upper }}"
      password: "{{ secrets.db_password }}"
"""


def _write(folder, text, **files):
    folder.mkdir(parents=True)
    (folder / "set.yaml").write_text(text)
    for name, content in files.items():
        (folder / name.replace("__", ".")).write_text(content)
    return folder


# --- the format ------------------------------------------------------------------------------------------
def test_derive_and_files(tmp_path):
    folder = _write(tmp_path / "x/1.0.0", "", compose__yaml="ports: ['{{ values.port }}:80'] # {{ app.id }}",
                    raw__txt="{{.Name}}")
    spec = AppSet(**(yaml.safe_load(SET) | {"id": "x", "modules": [
        {"id": "compose-app", "inputs": {"compose": {"template": "compose.yaml"}, "note": {"file": "raw.txt"},
                                         "port": "{{ values.port }}", "env": "A={{ secrets.db_password }}\n"
                                         "B={{ values.mail_password }}"}},
        {"id": "router", "once": True}, {"id": "docker", "shared": True}]}))
    assert lint_set(spec, folder) == []
    app = App(id="one", set="x", version="1.0.0", machine="web", values={"title": "t", "port": "81"})
    got = derive(spec, folder, app, set())
    assert [m.key for m in got.on("web")] == ["compose-app@one", "router"]
    assert [(p.machine, p.module.id) for p in got.shared] == [("web", "docker")] and got.on("other") == []
    inp = got.modules[0].inputs
    assert inp["compose"] == "ports: ['81:80'] # one" and inp["note"] == "{{.Name}}" and inp["port"] == 81
    assert inp["env"] == "A=${secret:inputs/_app.one/db_password|generate,length=40,charset=alnum}\nB="
    app.values["mail_password"] = "vault:mail/smtp"
    assert derive(spec, folder, app, set()).modules[0].inputs["env"].endswith("B=${secret:mail/smtp}")
    del app.values["mail_password"]
    assert derive(spec, folder, app, {"mail_password"}).modules[0].inputs["env"].endswith(
        "B=${secret:inputs/_app.one/mail_password}")


@pytest.mark.parametrize("change, error", [
    ({"modules": [{"id": "app", "inputs": {"text": "{{ values.nope }}"}}]}, "there is no values.nope"),
    ({"modules": [{"id": "app", "inputs": {"text": "{{ secrets['no'] }}"}}]}, "there is no secrets.no"),
    ({"modules": [{"id": "app", "inputs": {"text": "{{ secret('x') }}"}}]}, "secret() works in modules only"),
    ({"modules": [{"id": "app", "inputs": {"text": "${secret:other}"}}]}, "cannot name a secret of the store"),
    ({"modules": [{"id": "app", "inputs": {"password": "vault:other"}}]}, "cannot name a secret of the store"),
    ({"modules": [{"id": "app", "inputs": {"text": {"file": "../set.yaml"}}}]}, "not a file of the app"),
    ({"modules": [{"id": "app", "inputs": {"text": {"template": "no.txt"}}}]}, "has no file 'no.txt'"),
    ({"modules": [{"id": "app", "inputs": {"text": "{{ oops"}}]}, "not a valid template"),
    ({"modules": [{"id": "docker", "shared": True}]}, "at least one has to belong to the app"),
    ({"secrets": {"title": {}}}, "a question and a generated secret"),
    ({"secrets": {"key": {"charset": "bogus"}}, "modules": [{"id": "app"}]},
     "secret 'key': charset must be one of alnum, symbols, hex"),
    ({"needs": {"database": {"engine": "postgresql", "options": ["new"]}}, "secrets": {"database_password": {}},
      "modules": [{"id": "app"}]}, "`needs.database` generates"),
    ({"modules": [{"id": "app", "inputs": {"text": "{{ needs.database.host }}"}}]}, "there is no needs.database"),
    ({"ask": {"Bad": {"type": "string"}}, "modules": [{"id": "app"}]}, "input 'Bad'"),
])
def test_lint(tmp_path, change, error):
    spec = AppSet(**(yaml.safe_load(SET) | change))
    assert any(error in e for e in lint_set(spec, _write(tmp_path / "s", ""))), lint_set(spec, tmp_path / "s")


def test_a_set_that_does_not_load(tmp_path):
    bad = appsets.load_set(_write(tmp_path / "notes/1.0.0", SET + "commands: [rm -rf /]\n"))
    assert bad.spec is None and "commands" in bad.errors[0]
    other = appsets.load_set(_write(tmp_path / "notes/2.0.0", SET))
    assert "the folder is notes/2.0.0" in other.errors[0]


def test_what_a_compose_file_starts():
    text = yaml.safe_dump({"services": {
        "web": {"image": "nginx:1.29", "ports": ["80:80"], "volumes": ["./data:/data", "db:/var"]},
        "agent": {"image": "agent", "privileged": True, "network_mode": "host", "cap_add": ["SYS_ADMIN"],
                  "volumes": ["/var/run/docker.sock:/var/run/docker.sock:ro", "/:/host"]}}}, sort_keys=False)
    web, agent = compose_services([ModuleSelection(id="compose-app@x", inputs={"compose": text, "name": "x"})])
    assert web == {"module": "compose-app@x", "service": "web", "image": "nginx:1.29", "ports": ["80:80"], "risks": []}
    risks = " ".join(agent["risks"])
    for word in ("privileged", "network_mode", "SYS_ADMIN", "docker.sock", "reaches / of", "no fixed image version"):
        assert word in risks


# --- the API ----------------------------------------------------------------------------------------------
@pytest.fixture
def c(env, tmp_path):  # noqa: F811
    c, main = env, env.main
    c.dir = tmp_path / "machine"
    c.dir.mkdir()
    main.engine.connect = lambda vm, host: LocalWithFacts()
    main.engine.health_sleep = lambda s: None
    main.engine._client_or_none = lambda: None
    spec = _app(tmp_path)
    # the password ends up on the machine, so a test can see which one it was
    spec["steps"].append({"file": {"dest": f"{c.dir}/{{{{ inputs.name }}}}.pw", "content": "{{ inputs.password }}",
                                   "owner": "", "group": "", "sensitive": True}})
    assert c.put("/api/modules/app", json={"spec": spec | {"requires": ["base-tool"]}}).status_code == 200
    tool = {"id": "base-tool", "name": "Tool", "inputs": {"text": {"type": "string", "default": "x"}},
            "steps": [{"command": {"cmd": f"echo {{{{ inputs.text }}}} > {c.dir}/tool", "creates": f"{c.dir}/tool"}}]}
    other = {"id": "other", "name": "Other", "steps": [{"command": {"cmd": f"touch {c.dir}/other",
                                                                    "creates": f"{c.dir}/other"}}],
             "checks": [{"name": "There", "command": f"test -f {c.dir}/other"}]}
    for m in (tool, other):
        assert c.put(f"/api/modules/{m['id']}", json={"spec": m}).status_code == 200
    vm = {"name": "web", "vmid": 120, "baseline": False, "modules": [{"id": "other"}],
          "networks": [{"bridge": "vmbr0", "mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"}]}
    assert c.post("/api/vms", json=vm).status_code == 201
    assert c.put("/api/app-sets/notes", json={"yaml": SET}).status_code == 200
    return c


def _job(c, action, target, **options):
    r = c.post("/api/jobs", json={"action": action, "target": target, "options": options})
    assert r.status_code == 200, r.text
    while (j := c.get(f"/api/jobs/{r.json()['id']}").json())["status"] in ("queued", "running"):
        time.sleep(0.02)
    return j


APP = {"id": "one", "set": "notes", "machine": "web", "values": {"title": "hello", "mail_password": "mail-secret"}}


def test_preview_save_install_remove(c):
    store = c.main.store
    p = c.post("/api/apps/preview", json=APP).json()
    assert p["ok"] and p["set"]["version"] == "1.0.0" and "mail-secret" not in str(p)
    assert [(m["module"], m["state"]) for m in p["modules"]] == [("base-tool", "add"), ("app@one", "app")]
    assert p["secrets"] == [{"name": "inputs/_app.one/db_password", "generate": True, "exists": False}]
    assert store.list_apps() == []

    r = c.post("/api/apps", json={"app": APP})
    assert r.status_code == 201, r.text
    assert r.json()["added"] == ["base-tool"] and r.json()["status"] == "none"
    text = (c.ws / "apps/one.yaml").read_text()
    assert yaml.safe_load(text) == {"id": "one", "set": "notes", "version": "1.0.0", "machine": "web",
                                    "values": {"title": "hello"}}
    head = store.commit_detail(store.head())
    assert {f["path"] for f in head["files"]} == {"apps/one.yaml", "vms/web.yaml"}  # one commit for both
    vm = c.get("/api/vms/web").json()
    assert [m["id"] for m in vm["vm"]["modules"]] == ["other", "base-tool"]
    assert {"id": "app@one", "source": "app:one"} in vm["modules_effective"]
    assert c.post("/api/apps", json={"app": APP}).status_code == 409
    assert store.vault.get("inputs/_app.one/mail_password") == "mail-secret"
    uses = {(a["place"], a["module"], a["secret"], a["state"]) for a in c.get("/api/secret-approvals").json()}
    assert ("_app.one", "app@one", "inputs/_app.one/db_password", "approved") in uses

    _job(c, "service-check", "web")
    j = _job(c, "app-install", "one")
    assert j["status"] == "succeeded", j["log"]
    assert j["machines"] == ["web"]
    assert (c.dir / "one").read_text() == "HELLO\n" and (c.dir / "tool").read_text() == "from the set\n"
    assert not (c.dir / "other").exists()  # not a module of the app
    password = store.vault.get("inputs/_app.one/db_password")
    assert len(password) == 40 and (c.dir / "one.pw").read_text().strip() == password and password not in str(j)
    out = c.get("/api/apps/one").json()
    assert out["status"] == "ok" and out["last_run"]["action"] == "app-install" and out["problem"] == ""

    # a run of the whole machine covers the app; a run of the app leaves the checks of the others alone
    assert _job(c, "configure", "web")["status"] == "succeeded"
    assert _job(c, "app-install", "one")["status"] == "succeeded"
    assert {x["module"] for m in c.get("/api/service-checks").json()["machines"] for x in m["checks"]} == \
        {"app@one", "other"}
    # everything that shows a machine's modules knows it
    machine = next(m for m in c.get("/api/variables").json()["machines"] if m["name"] == "web")
    assert next(m for m in machine["modules"] if m["module"] == "app@one")["origin"] == "app:one"
    used = c.get("/api/usage/machine/web").json()["used_by"]
    assert any((u["kind"], u["id"]) == ("app", "one") for u in used)
    assert "app one" in c.post("/api/preview", json=vm["vm"]).json()["modules (run order)"]
    assert _job(c, "module-remove", "web", module="app@one")["status"] == "failed"

    j = _job(c, "app-remove", "one")
    assert j["status"] == "succeeded", j["log"]
    assert not (c.dir / "one").exists() and (c.dir / "data-one").is_dir() and not (c.ws / "apps/one.yaml").exists()
    assert [m["id"] for m in c.get("/api/vms/web").json()["vm"]["modules"]] == ["other", "base-tool"]
    # what the data may need stays, what a person typed in goes
    assert store.vault.exists("inputs/_app.one/db_password") and not store.vault.exists("inputs/_app.one/mail_password")
    assert not any(a["place"] == "_app.one" for a in c.get("/api/secret-approvals").json())
    assert c.post("/api/apps", json={"app": APP}).status_code == 201
    assert _job(c, "app-install", "one")["status"] == "succeeded"
    assert store.vault.get("inputs/_app.one/db_password") == password


def test_a_failed_module_stops_the_app(c):
    """The modules of an app build on each other: nothing runs after one that failed, and the log has the reason."""
    tool = {"id": "base-tool", "name": "Tool", "inputs": {"text": {"type": "string", "default": "x"}},
            "steps": [{"name": "Try", "command": {"cmd": "echo first; echo the name is taken >&2; exit 1",
                                                  "creates": f"{c.dir}/tool"}}]}
    assert c.put("/api/modules/base-tool", json={"spec": tool}).status_code == 200
    assert c.post("/api/apps", json={"app": APP}).status_code == 201
    j = _job(c, "app-install", "one")
    assert j["status"] == "failed" and not (c.dir / "one").exists()
    log = "\n".join(j["log"])
    assert "Try: command failed (exit 1): the name is taken" in log
    assert "app@one: skipped, a module before it failed" in log


def test_two_apps_change_and_new_version(c):
    for i in ("one", "two"):
        assert c.post("/api/apps", json={"app": APP | {"id": i, "values": {"title": i}}}).status_code == 201
        assert _job(c, "app-install", i)["status"] == "succeeded"
    assert (c.dir / "one").read_text() == "ONE\n" and (c.dir / "two").read_text() == "TWO\n"
    body = {"app": APP | {"values": {"title": "new"}}}
    assert c.put("/api/apps/two", json=body).status_code == 400
    assert c.put("/api/apps/one", json={"app": APP | {"machine": "elsewhere"}}).status_code == 422
    # a new version changes nothing until the app is moved to it
    v2 = SET.replace("1.0.0", "1.1.0").replace("| upper", "| lower")
    assert c.put("/api/app-sets/notes?create=true", json={"yaml": SET}).status_code == 409
    assert c.put("/api/app-sets/notes?create=true", json={"yaml": v2}).status_code == 200
    assert c.get("/api/app-sets/notes").json()["versions"] == ["1.1.0", "1.0.0"]
    assert c.get("/api/apps/one").json()["update"] == "1.1.0"
    assert _job(c, "app-install", "one")["status"] == "succeeded" and (c.dir / "one").read_text() == "ONE\n"
    r = c.put("/api/apps/one", json={"app": APP | {"version": "1.1.0", "values": {"title": "New"}}})
    assert r.status_code == 200 and r.json()["update"] is None
    assert _job(c, "app-install", "one", backup=False)["status"] == "succeeded"
    assert (c.dir / "one").read_text() == "new\n"
    assert c.delete("/api/app-sets/notes?version=1.0.0").status_code == 409  # two uses it
    assert c.request("DELETE", "/api/modules/app").status_code == 409
    # taking it out of the workspace only: it keeps running
    assert "still there" in c.delete("/api/apps/two").json()["note"] and (c.dir / "two").exists()
    assert c.delete("/api/app-sets/notes?version=1.0.0").json() == {"ok": True}


def test_what_is_refused(c):
    def errors(**kw):
        p = c.post("/api/apps/preview", json=APP | kw).json()
        assert c.post("/api/apps", json={"app": APP | kw}).status_code == 422
        return " ".join(p["errors"])

    assert "Title is required" in errors(values={})
    assert "Port" in errors(values={"title": "x", "port": "many"}) and "no question 'x'" in errors(values={"x": 1})
    assert "no machine 'nope'" in errors(machine="nope")
    assert c.post("/api/apps/preview", json=APP | {"set": "nope"}).status_code == 422
    vm = c.get("/api/vms/web").json()["vm"]
    vm["modules"].append({"id": "app", "instance": "one"})
    assert c.put("/api/vms/web", json=vm).status_code == 200
    # it could become part of the app (test_takeover.py), but only when that is asked for
    assert c.post("/api/apps/preview", json=APP).json()["takes_over"]["modules"] == [
        {"module": "app@one", "machine": "web"}]
    r = c.post("/api/apps", json={"app": APP})
    assert r.status_code == 409 and "has 'app@one' already" in r.json()["detail"]
    vm["modules"][-1] = {"id": "app", "instance": "mine", "inputs": {"name": "one"}}
    assert c.put("/api/vms/web", json=vm).status_code == 200
    assert "the same copy" in errors()
    # a set that needs a module nobody has
    text = SET.replace("notes", "bad").replace("id: base-tool", "id: missing-tool")
    assert c.put("/api/app-sets/bad", json={"yaml": text}).status_code == 200
    assert "neither in the workspace nor in the hub" in errors(set="bad")
    assert c.put("/api/app-sets/bad", json={"yaml": SET}).status_code == 400
    assert c.put("/api/app-sets/bad", json={"yaml": text, "files": {"../x": ""}}).status_code == 422
    r = c.post("/api/app-sets/check", json={"yaml": SET.replace("values.title", "values.titel")}).json()
    assert not r["ok"] and "values.titel" in r["errors"][0]


def test_a_key_of_a_question_that_nothing_reads_is_a_warning(c):
    text = yaml.safe_load(SET)
    text["ask"]["title"]["requird"] = text["ask"]["title"].pop("required")
    said = ["question 'title': unknown key 'requird' is ignored: is 'required' meant?"]
    r = c.post("/api/app-sets/check", json={"spec": text}).json()
    assert r["ok"] and r["warnings"] == said
    assert c.post("/api/app-sets/check", json={"yaml": SET}).json()["warnings"] == []
    r = c.put("/api/app-sets/notes", json={"spec": text})  # it can still be saved, and used
    assert r.status_code == 200 and r.json()["warnings"] == said and r.json()["errors"] == []
    assert c.post("/api/apps", json={"app": APP}).status_code == 201


def test_broken_files_do_not_stop_the_machine(c):
    assert c.post("/api/apps", json={"app": APP}).status_code == 201
    (c.ws / "apps/bad.yaml").write_text("set: [")
    (c.ws / "sets/notes/1.0.0/set.yaml").write_text(SET.replace("| upper", "| nofilter"))
    out = c.get("/api/apps").json()
    assert "apps/bad.yaml" in out["broken"] and "nofilter" in out["apps"][0]["problem"]
    assert any("app 'one'" in w for w in c.get("/api/vms/web").json()["module_warnings"])
    j = _job(c, "configure", "web")
    assert j["status"] == "succeeded" and any("app 'one'" in x for x in j["log"])
    assert _job(c, "app-install", "one")["status"] == "failed" and _job(c, "app-remove", "no")["status"] == "failed"


def test_missing_modules_come_from_the_hub(c, monkeypatch):
    hub = c.main.hub
    offered = {"id": "helper", "compatible": True}
    monkeypatch.setattr(hub, "catalog", lambda: {"modules": [offered]})

    def install(mid, author=None):
        spec = {"id": mid, "name": "Helper", "steps": []}
        with c.main.store.change("hub", author):
            c.main.store.save_module(mid, yaml.safe_dump(spec), None, None)

    monkeypatch.setattr(hub, "install", install)
    assert c.put("/api/app-sets/notes", json={"yaml": SET.replace("{id: base-tool, shared: true, inputs: {text: "
                                                                 "from the set}}", "{id: helper, shared: true}")
                                             }).status_code == 200
    assert c.post("/api/apps/preview", json=APP).json()["install_from_hub"] == ["helper"]
    assert c.post("/api/apps", json={"app": APP, "install_modules": False}).status_code == 409
    r = c.post("/api/apps", json={"app": APP})
    assert r.status_code == 201 and r.json()["installed"] == ["helper"] == r.json()["added"], r.text


# --- the checks a set brings ---------------------------------------------------------------------------------
def test_checks_of_a_set(c, tmp_path, monkeypatch):
    from proxer.engine import servicechecks

    data = yaml.safe_load(SET)
    for check, why in (({"command": "true"}, "are for modules"), ({"tcp": 80, "loop": [1]}, "are for modules"),
                       ({"tcp": "{{ values.nope }}"}, "values.nope"),
                       ({"tcp": 80, "when": "values.nope"}, "values.nope"),
                       ({"http": "http://x/{{ secrets.db_password }}"}, "without secrets"),
                       ({"http": "http://x/{{ values.mail_password }}"}, "without secrets"),
                       ({"tcp": 80, "odd": 1}, "unknown key")):
        folder = _write(tmp_path / f"s{abs(hash(str(check)))}", yaml.safe_dump(data | {"checks": [check]}))
        assert any(why in e for e in lint_set(AppSet(**(data | {"checks": [check]})), folder)), check

    asked = []
    real = servicechecks.ask
    monkeypatch.setattr(servicechecks, "ask", lambda conn, k: real(conn, k) if k["type"] == "command" else
                        asked.append(k["target"]) or {"status": "ok", "reason": "", "ms": 1})
    checks = [{"name": "Page", "http": "http://127.0.0.1:{{ values.port }}/{{ app.id }}"},
              {"name": "Never", "tcp": 1, "when": "values.port == 1"}]
    assert c.put("/api/app-sets/notes", json={"yaml": yaml.safe_dump(data | {"version": "3.0.0", "checks": checks})}
                 ).status_code == 200
    app = APP | {"version": "3.0.0"}
    p = c.post("/api/apps/preview", json=app).json()
    assert any("? Page" in s for m in p["modules"] for s in m["steps"]), p
    assert c.post("/api/apps", json={"app": app}).status_code == 201
    assert _job(c, "app-install", "one")["status"] == "succeeded"
    assert asked == ["http://127.0.0.1:8000/one"]
    assert {(k["name"], k["status"]) for k in c.get("/api/apps/one").json()["checks"]} == {("Up", "ok"), ("Page", "ok")}


# --- updates -------------------------------------------------------------------------------------------------
def _with_images(version, db="postgres:17.6", app="notes:1.0"):
    compose = f"services: {{app: {{image: '{app}'}}, database: {{image: '{db}'}}}}"
    data = yaml.safe_load(SET) | {"version": version}
    data["modules"][1]["inputs"] = {"text": "v" + version[0], "password": {"template": "compose.yaml"}}
    return {"yaml": yaml.safe_dump(data), "files": {"compose.yaml": compose}}


def test_update_backs_up_first_and_keeps_the_database_version(c, monkeypatch):
    from proxer.engine import EngineError

    e, backups, works = c.main.engine, [], [True]

    def backup(r, names=None, opts=None, picked=True):
        backups.append(list(names))
        if works[0] is None:
            raise EngineError("no backup storage")
        return works[0]

    monkeypatch.setattr(e, "vm_backup", backup)
    for v, kw in (("4.0.0", {}), ("5.0.0", {"app": "notes:2.0"}), ("6.0.0", {"db": "ghcr.io/x/postgres:18-vector"})):
        r = c.put("/api/app-sets/notes", json=_with_images(v, **kw))
        assert r.status_code == 200, r.text

    def save(version):
        return c.put("/api/apps/one", json={"app": APP | {"version": version}})

    assert c.post("/api/apps", json={"app": APP | {"version": "4.0.0"}}).status_code == 201
    for _ in range(2):  # neither the first installation nor the same again is an update
        assert _job(c, "app-install", "one")["status"] == "succeeded" and backups == []
    assert c.get("/api/apps/one").json()["running"] == "4.0.0"

    p = c.post("/api/apps/preview", json=APP | {"version": "5.0.0"}).json()
    told = "from 4.0.0 (app: notes:1.0 -> notes:2.0) and backs up web first"
    assert p["ok"] and any(told in w for w in p["warnings"])
    assert save("5.0.0").status_code == 200
    j = _job(c, "configure", "web")  # a run of the whole machine does not update it: it would make no backup
    assert j["status"] == "succeeded" and "run app-install" in "\n".join(j["log"]) and backups == []
    assert (c.dir / "one").read_text().strip() == "v4" and c.get("/api/apps/one").json()["running"] == "4.0.0"
    for bad in (None, False):  # no storage, or the backup failed
        works[0] = bad
        j = _job(c, "app-install", "one")
        assert j["status"] == "failed" and "no update without a backup" in "\n".join(j["log"])
        assert (c.dir / "one").read_text().strip() == "v4" and c.get("/api/apps/one").json()["running"] == "4.0.0"

    # an update that fails after its backup: the next try keeps that one
    works[0], backups[:] = True, []
    assert c.get("/api/apps/one").json()["backed_up"] is False
    real = e._app_run
    monkeypatch.setattr(e, "_app_run", lambda *a, **k: False)
    j = _job(c, "app-install", "one")
    assert j["status"] == "failed" and "save the app with version 4.0.0 again" in "\n".join(j["log"])
    monkeypatch.setattr(e, "_app_run", real)
    assert c.get("/api/apps/one").json()["backed_up"] is True
    assert _job(c, "app-install", "one")["status"] == "succeeded" and backups == [["web"]]
    assert (c.dir / "one").read_text().strip() == "v5" and c.get("/api/apps/one").json()["running"] == "5.0.0"
    assert c.get("/api/apps/one").json()["backed_up"] is False

    # another major version of the database is refused when it is saved, and by the run
    r = save("6.0.0")
    assert r.status_code == 422 and "PostgreSQL 17 -> 18" in r.text
    app = c.main.store.get_app("one")
    app.version = "6.0.0"
    c.main.store.save_app(app)
    j = _job(c, "app-install", "one", backup=False)
    assert j["status"] == "failed" and "PostgreSQL 17 -> 18" in str(j) and backups == [["web"]]

    # back without a backup, then removed: the data is still that of 17
    app.version = "4.0.0"
    c.main.store.save_app(app)
    assert _job(c, "app-install", "one", backup=False)["status"] == "succeeded" and backups == [["web"]]
    assert _job(c, "app-remove", "one")["status"] == "succeeded"
    p = c.post("/api/apps/preview", json=APP | {"version": "6.0.0"}).json()
    assert p["ok"] and any("may still be there" in w for w in p["warnings"])


def test_a_restored_machine_brings_the_version_of_that_time_back(monkeypatch):
    from proxer.engine import appupdate

    clock = iter((1000.0, 2000.0))
    monkeypatch.setattr(appupdate.time, "time", lambda: next(clock))

    def rec(v, **k):
        return {"set": "notes", "version": v, "images": {"app": v}, "installed": 1.0, **k}

    now = appupdate.replaced(rec("1"), rec("2"))
    assert [e["version"] for e in now["earlier"]] == ["1"]
    assert appupdate.replaced(now, rec("2", installed=9.0))["earlier"] == now["earlier"]  # the same again
    was = appupdate.at(now, 990)
    assert was == rec("1") and appupdate.at(now, 1010) is None and appupdate.at(rec("1"), 0) is None
    # after the restore, the state from before it can come back the same way
    back = appupdate.replaced(now, was)
    assert back["version"] == "1" and appupdate.at(back, 1990)["version"] == "2"


def test_modules_proxer_adds_for_a_database():
    assert appsets.helper_info("mysql-database") == {"helper_for": ["mariadb", "mysql"], "helper": None}
    assert appsets.helper_info("postgresql") == {"helper_for": [], "helper": "postgresql-database"}


def test_the_first_run_is_remembered_whoever_does_it(c, monkeypatch):
    e = c.main.engine
    for v, db in (("4.0.0", "postgres:17"), ("6.0.0", "postgres:18")):
        assert c.put("/api/app-sets/notes", json=_with_images(v, db=db)).status_code == 200
    assert c.post("/api/apps", json={"app": APP | {"version": "4.0.0"}}).status_code == 201
    # an installation that fails halfway may have left a database: it counts, but nothing runs yet
    real = e._app_run
    monkeypatch.setattr(e, "_app_run", lambda *a, **k: False)
    assert _job(c, "app-install", "one")["status"] == "failed"
    monkeypatch.setattr(e, "_app_run", real)
    assert c.get("/api/apps/one").json()["running"] is None
    p = c.post("/api/apps/preview", json=APP | {"version": "6.0.0"}).json()
    assert not p["ok"] and "PostgreSQL 17 -> 18" in str(p["errors"])
    # a run of the machine sets the app up too
    assert _job(c, "configure", "web")["status"] == "succeeded"
    assert c.get("/api/apps/one").json()["running"] == "4.0.0"


@pytest.mark.parametrize("image, kind, major", [
    ("postgres:17.6-alpine", "postgres", 17), ("ghcr.io/immich/postgres:14-vectorchord0.4@sha256:ab", "postgres", 14),
    ("pgvector/pgvector:pg17", "postgres", 17), ("timescale/timescaledb:2.1-pg16", "postgres", 16),
    ("mariadb:latest", "mariadb", None), ("localhost:5000/mysql:8", "mysql", 8),
    ("prodrigestivill/postgres-backup-local:16", "", None), ("redis:8", "", 8), ("", "", None)])
def test_database_version_of_an_image(image, kind, major):
    from proxer.engine.appupdate import _database

    assert _database(image) == (kind, major)


def test_an_update_never_names_an_option_it_does_not_have(c):
    from proxer.engine import EngineError
    from proxer.engine.backups import VmBackup

    b = VmBackup(c.main.engine)
    with pytest.raises(EngineError, match="option storage"):
        b.storage({})
    with pytest.raises(EngineError) as e:
        b.storage({"for_app": True})
    assert "page Backups" in str(e.value) and "option" not in str(e.value)


def test_an_older_version_says_which_module_an_app_has_now(c):
    web = c.get("/api/vms/web").json()["vm"]
    assert c.post("/api/apps", json={"app": APP}).status_code == 201
    mod = c.get("/api/apps/one").json()["modules"][0]
    path = "vms/web.yaml"
    own = {"id": mod.split("@")[0], "instance": mod.partition("@")[2] or None, "inputs": {"text": "mine"}}
    assert c.put("/api/vms/web", json=web | {"modules": [own]}).status_code == 200
    then = c.get("/api/history", params={"path": path}).json()[0]["hash"]
    assert c.put("/api/vms/web", json=web).status_code == 200
    p = c.get(f"/api/history/{then}/restore", params={"path": path}).json()
    assert any(f"{mod} belongs to the app" in w for w in p["warnings"]), p
