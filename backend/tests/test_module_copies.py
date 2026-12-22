"""Several copies of a module on one machine, and taking a module off a machine again."""
import time
from types import SimpleNamespace

import pytest
from test_api import env  # noqa: F401
from test_modules import LocalWithFacts

from proxer.engine import NullReporter
from proxer.engine.modules import Module, ModuleMap, dump_module, lint, load_module, order_modules, run_modules
from proxer.engine.ssh import Result
from proxer.models import ModuleSelection, check_options


def _app(tmp_path):
    """Like compose-app: one file per copy, a folder of data that stays."""
    d = tmp_path / "machine"
    return {"id": "app", "name": "App", "instances": "name",
            "inputs": {"name": {"type": "string", "default": "app", "pattern": "[a-z-]+"},
                       "text": {"type": "string", "default": "hello"}, "password": {"type": "secret"}},
            "steps": [{"directory": {"path": f"{d}/data-{{{{ inputs.name }}}}", "owner": "", "group": ""}},
                      {"command": {"cmd": f"echo {{{{ inputs.text }}}} > {d}/{{{{ inputs.name }}}}",
                                   "unless": f"grep -qx {{{{ inputs.text }}}} {d}/{{{{ inputs.name }}}}"}}],
            "checks": [{"name": "Up", "command": f"test -f {d}/{{{{ inputs.name }}}}"}],
            "remove": [{"name": "Settings", "command": {"cmd": f"rm {d}/{{{{ inputs.name }}}}",
                                                        "onlyif": f"test -e {d}/{{{{ inputs.name }}}}"}}]}


# --- the format ----------------------------------------------------------------------------------------
def test_selection_key():
    s = ModuleSelection(id="app", instance="one")
    assert s.key == "app@one" and ModuleSelection(id="app@one") == s and ModuleSelection(id="app").key == "app"
    assert "instance" not in ModuleSelection(id="app").model_dump(exclude_none=True)
    for bad in ({"id": "app", "instance": "One"}, {"id": "app@a/b"}, {"id": "app@one", "instance": "two"}):
        with pytest.raises(ValueError):
            ModuleSelection(**bad)
    assert check_options("module-remove", {"module": "app@one"}) == {"module": "app@one"}
    with pytest.raises(ValueError):
        check_options("module-remove", {})


def test_lint_and_round_trip(tmp_path):
    spec = _app(tmp_path)
    (tmp_path / "app").mkdir()
    (tmp_path / "app/module.yaml").write_text(dump_module(spec))
    mod = load_module(tmp_path / "app", "workspace")
    assert mod.errors == [] and mod.instances == "name" and mod.remove == spec["remove"]
    assert mod.public()["remove"] == ["Settings"] and "remove:\n- name: Settings\n" in dump_module(spec)
    assert "remove" not in dump_module({"id": "x", "name": "x", "remove": []})
    bad = Module(id="x", name="x", instances="port", inputs={"port": {"type": "int"}}, remove=[{"nope": {}}])
    errors = lint(bad, tmp_path)
    assert any("'port' is not a string input" in e for e in errors) and any("remove step 1" in e for e in errors)


def test_the_map_knows_copies():
    app = Module(id="app", name="App", instances="name", inputs={"name": {"default": "app"}})
    mods = ModuleMap(app=app, one=Module(id="one", name="One"), top=Module(id="top", name="Top", requires=["app"]))
    copy = mods.get("app@web")
    assert copy.id == "app@web" and copy.inputs["name"].default == "web" and app.inputs["name"].default == "app"
    assert list(mods) == ["app", "one", "top"] and "app@x" in mods and "no@x" not in mods and mods.get("no@x") is None
    assert "only once" in mods["one@x"].errors[0]
    order, warnings = order_modules(["top", "app@a", "app@b"], mods)
    assert order == ["app@a", "app@b", "top"] and warnings == []
    assert order_modules(["top"], mods)[1] == ["'top' expects 'app' on the same VM"]


# --- a run -----------------------------------------------------------------------------------------------
def test_copies_run_side_by_side(tmp_path):
    (tmp_path / "machine").mkdir()
    seen = {"steps": [{"command": {"cmd": "true", "unless": f"echo {{{{ vm.all_modules | join(',') }}}} "
                                                            f"> {tmp_path}/all"}}]}
    mods = ModuleMap(app=Module(**_app(tmp_path)), zz=Module(id="zz", name="z", order=90, **seen))
    sels = [("app@one", {}), ("app@two", {"text": "bye"}), ("zz", {})]
    run = lambda s, **kw: run_modules(LocalWithFacts(), {"name": "m"}, s, mods, {}, NullReporter(), **kw)  # noqa: E731
    res = run(sels)
    assert not res.failed, [r.to_dict() for r in res.results]
    assert (tmp_path / "machine/one").read_text() == "hello\n" and (tmp_path / "machine/two").read_text() == "bye\n"
    assert set(res.service_checks) == {"app@one", "app@two", "zz"}
    assert (tmp_path / "all").read_text().strip() == "app,zz"
    # two copies with one name would write over each other
    res = run([("app@one", {}), ("app@two", {"name": "one"})])
    assert [(r.module, r.status) for r in res.results if r.status == "failed"] == [("app@two", "failed")]
    # removal: only its own steps, and no service checks
    res = run([("app@one", {})], remove=True)
    assert not res.failed and res.service_checks == {} and [r.step for r in res.results] == ["Settings"]
    assert not (tmp_path / "machine/one").exists() and (tmp_path / "machine/data-one").is_dir()
    assert run([("app@one", {})], remove=True).counts() == {"ok": 1}


# --- the API --------------------------------------------------------------------------------------------
@pytest.fixture
def app(env, tmp_path):  # noqa: F811
    c, main = env, env.main
    (tmp_path / "machine").mkdir()
    main.engine.connect = lambda vm, host: LocalWithFacts()
    main.engine.health_sleep = lambda s: None
    main.engine._client_or_none = lambda: None
    assert c.put("/api/modules/app", json={"spec": _app(tmp_path)}).status_code == 200
    top = {"id": "top", "name": "Top", "requires": ["app"], "steps": []}
    assert c.put("/api/modules/top", json={"spec": top}).status_code == 200
    vm = {"name": "web", "vmid": 120, "baseline": False, "modules": [
              {"id": "app", "instance": "one", "inputs": {"password": "secret-one"}},
              {"id": "app", "instance": "two", "inputs": {"password": "secret-two"}}, {"id": "top"}],
          "networks": [{"bridge": "vmbr0", "mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"}]}
    assert c.post("/api/vms", json=vm).status_code == 201
    c.vm, c.dir = vm, tmp_path / "machine"
    return c


def _job(c, action, target="web", **options):
    r = c.post("/api/jobs", json={"action": action, "target": target, "options": options})
    assert r.status_code == 200, r.text
    while (j := c.get(f"/api/jobs/{r.json()['id']}").json())["status"] in ("queued", "running"):
        time.sleep(0.02)
    return j


def _modules(c):
    return [ModuleSelection(**m).key for m in c.get("/api/vms/web").json()["vm"]["modules"]]


def test_each_copy_has_its_own_secret(app):
    c, store = app, app.main.store
    out = c.get("/api/vms/web").json()
    assert {"app@one/password", "app@two/password"} <= set(out["secrets_set"])
    assert [m["id"] for m in out["modules_effective"]] == ["app@one", "app@two", "top"] and not out["module_warnings"]
    assert store.run_secrets("web") == {"app@one": {"password": "secret-one"}, "app@two": {"password": "secret-two"}}
    assert "secret-" not in (c.ws / "vms/web.yaml").read_text()
    uses = {(a["module"], a["secret"], a["state"]) for a in c.get("/api/secret-approvals").json()}
    assert ("app@one", "inputs/web/app/one/password", "approved") in uses
    j = _job(c, "configure")
    assert j["status"] == "succeeded", j["log"]
    assert (c.dir / "one").exists() and (c.dir / "two").exists()
    checks = c.get("/api/service-checks").json()["machines"][0]
    assert [x["module"] for x in checks["checks"]] == ["app@one", "app@two"] and checks["waiting"] == []
    used = {m["id"]: m["used_by"] for m in c.get("/api/modules").json()}
    assert used["app"] == ["web"]
    assert any(r["id"] == "web" for r in c.get("/api/usage/module/app").json()["used_by"])
    assert c.get("/api/rollout?vm=web").json()["guests"]["vms"][0]["modules"][1]["id"] == "app@two"
    assert "App (app@two)" in c.post("/api/preview", json=c.vm).json()["modules (run order)"]


def test_what_cannot_be_saved(app):
    c = app

    def put(*mods):
        r = c.put("/api/vms/web", json={**c.vm, "modules": list(mods)})
        return r.status_code, r.text

    one = {"id": "app", "instance": "one"}
    assert put(one, one)[0] == 422
    status, text = put(one, {"id": "app", "inputs": {"name": "one"}})
    assert status == 422 and "are the same copy" in text
    status, text = put({"id": "top", "instance": "x"})
    assert status == 422 and "only once" in text
    assert put({"id": "app"}, one)[0] == 200
    jd = {"id": "j", "stages": [{"name": "s", "steps": [
        {"name": "x", "action": "configure", "hosts": {"names": ["web"]}, "modules": [one, one]}]}]}
    assert c.put("/api/job-defs/j", json=jd).status_code == 422
    jd["stages"][0]["steps"][0]["modules"][1] = {"id": "app", "instance": "two"}
    assert c.put("/api/job-defs/j", json=jd).status_code == 200
    jd["stages"][0]["steps"][0] = {"name": "x", "action": "module-remove", "hosts": {"names": ["web"]}}
    assert c.put("/api/job-defs/j", json=jd).status_code == 422


def test_remove_a_module(app):
    c, store = app, app.main.store
    _job(c, "configure")
    store.save_drift({"checked": 1, "items": [{"level": "guest", "vm": "web", "module": m} for m in
                                              ("app@one", "app@two")]})
    j = _job(c, "module-remove", module="app@one")
    assert j["status"] == "succeeded", j["log"]
    assert not (c.dir / "one").exists() and (c.dir / "two").exists() and (c.dir / "data-one").is_dir()
    assert _modules(c) == ["app@two", "top"]
    assert store.run_secrets("web") == {"app@two": {"password": "secret-two"}}
    assert not store.vault.exists("inputs/web/app/one/password")
    assert [a["module"] for a in c.get("/api/secret-approvals").json()] == ["app@two"]
    assert "app@one" not in (store.vault.grants() or {}).get("web", {})
    assert [x["module"] for x in c.get("/api/service-checks").json()["machines"][0]["checks"]] == ["app@two"]
    assert [i["module"] for i in store.load_drift()["items"]] == ["app@two"]
    assert "remove module app@one from web" in c.get("/api/history").text
    # the last copy is still needed
    j = _job(c, "module-remove", module="app@two")
    assert j["status"] == "failed" and any("top on web needs 'app'" in x for x in j["log"])
    j = _job(c, "module-remove", module="top")
    assert j["status"] == "failed" and any("no `remove` steps" in x for x in j["log"])
    assert _modules(c) == ["app@two", "top"] and (c.dir / "two").exists()


def test_a_failed_removal_leaves_the_spec(app):
    c = app
    _job(c, "configure")
    c.main.engine.connect = lambda vm, host: SimpleNamespace(host="x", run=lambda s, timeout=0: Result(255, "", "gone"))
    j = _job(c, "module-remove", module="app@one")
    assert j["status"] == "failed" and any("stays in the spec" in x for x in j["log"])
    assert _modules(c) == ["app@one", "app@two", "top"]
    assert c.main.store.vault.exists("inputs/web/app/one/password")


def test_a_baseline_module_is_not_removed_from_one_machine(app):
    c = app
    base = {"enabled": True, "modules": [{"id": "app", "instance": "base"}], "exclude": []}
    assert c.put("/api/baseline", json=base).status_code == 200
    c.vm["baseline"] = True
    assert c.put("/api/vms/web", json=c.vm).status_code == 200
    j = _job(c, "module-remove", module="app@base")
    assert j["status"] == "failed" and any("comes from the baseline" in x for x in j["log"])
    assert _job(c, "module-remove", module="nope")["status"] == "failed"
    c.vm["modules"].append({"id": "app", "instance": "base", "inputs": {"text": "mine"}})
    assert c.put("/api/vms/web", json=c.vm).status_code == 200
    assert any("in the baseline too" in x for x in _job(c, "module-remove", module="app@base")["log"])
