"""Parts of an app its answers switch on and off (`when` of a module): what is switched off leaves the machine."""
import json
import threading

import pytest
import yaml
from test_access import vm as machine
from test_api import env  # noqa: F401
from test_apps import _job, _write
from test_deletions import approve, client, ended, start, waits
from test_modules import LocalWithFacts

from proxer.engine.appsets import AppSet, derive, example, lint_set
from proxer.models import App

SET = """\
id: router
name: Router
version: 1.0.0
category: Network
ask:
  dhcp: {type: bool, default: true, label: Addresses}
  dns: {type: bool, default: true, label: Names}
  range: {type: string, default: ten, label: Range}
  key: {type: secret, label: Key}
modules:
  - {id: core, once: true}
  - {id: dhcp, once: true, when: values.dhcp, inputs: {range: "{{ values.range }}", key: "{{ values.key }}"}}
  - {id: dns, once: true, when: values.dns}
"""
APP = {"id": "net", "set": "router", "machine": "web", "values": {}}


def module(c, mid, **kw):
    f = f"{c.dir}/{mid}"
    spec = {"id": mid, "name": mid.upper(),
            "inputs": {"range": {"type": "string", "default": ""}, "key": {"type": "secret"}},
            "steps": [{"command": {"cmd": f"echo {mid} >> {c.dir}/log; touch {f}", "creates": f}}],
            "remove": [{"name": f"Take {mid} off", "command": {
                "cmd": f"echo no-{mid}-{{{{ inputs.range }}}} >> {c.dir}/log; test ! -e {c.dir}/stuck && rm {f}",
                "onlyif": f"test -e {f}"}}]} | kw
    r = c.put(f"/api/modules/{mid}", json={"spec": {k: v for k, v in spec.items() if v is not None}})
    assert r.status_code == 200, r.text


@pytest.fixture
def c(env, tmp_path):  # noqa: F811
    c, c.dir = env, tmp_path / "machine"
    c.dir.mkdir()
    c.store = c.main.store
    c.main.engine.connect = lambda vm, host: LocalWithFacts()
    c.main.engine.health_sleep = lambda s: None
    c.main.engine._client_or_none = lambda: None
    for mid in ("core", "dhcp", "dns"):
        module(c, mid)
    assert c.put("/api/app-sets/router", json={"yaml": SET}).status_code == 200
    assert c.put("/api/vms/web", json=machine("web", 5, modules=[])).status_code == 200
    return c


def save(c, status=200, version="", **values):
    known = (c.ws / "apps/net.yaml").exists()
    body = {"app": APP | {"values": values, "version": version}}
    r = c.put("/api/apps/net", json=body) if known else c.post("/api/apps", json=body)
    assert r.status_code == (status if known or status != 200 else 201), r.text
    return r.json()


def preview(c, **values):
    return c.post("/api/apps/preview", json=APP | {"values": values}).json()


def install(c, status="succeeded", **options):
    j = _job(c, "app-install", "net", **options)
    assert j["status"] == status, j["log"]
    return "\n".join(j["log"])


def there(c):
    return {f.name for f in c.dir.iterdir()} - {"log", "stuck"}


def off(c):
    return c.get("/api/apps/net").json()["switched_off"]


# --- the format ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("when, error", [
    ("values.nope", "there is no values.nope"),
    ("values.dhcp and", "not a valid template"),
    ("values.key", "cannot depend on a secret"),
])
def test_lint(tmp_path, when, error):
    data = yaml.safe_load(SET)
    data["modules"][1]["when"] = when
    assert any(error in e for e in lint_set(AppSet(**data), _write(tmp_path / "s", ""))), when


def test_something_is_always_there(tmp_path):
    data = yaml.safe_load(SET)
    assert lint_set(AppSet(**data), folder := _write(tmp_path / "s", "")) == []
    data["modules"][0]["when"] = "values.dns"
    assert any("has to be there always" in e for e in lint_set(AppSet(**data), folder))


def test_derive(tmp_path):
    data = yaml.safe_load(SET)
    data["modules"].append({"id": "tool", "shared": True, "when": "values.dhcp"})
    spec, folder = AppSet(**data), _write(tmp_path / "s", "")

    def got(**values):
        d = derive(spec, folder, App(**APP | {"values": values, "version": "1.0.0"}), set())
        return [m.id for m in d.modules], [p.module.id for p in d.off], [p.module.id for p in d.shared]

    assert got() == (["core", "dhcp", "dns"], [], ["tool"])
    assert got(dhcp=False) == (["core", "dns"], ["dhcp"], [])  # a shared one belongs to the machine: never taken off
    assert [m.id for m in example(spec, folder).modules] == ["core", "dhcp", "dns"]


# --- switching off and on --------------------------------------------------------------------------------------
def test_switch_off_and_on(c):
    save(c)
    install(c)
    assert there(c) == {"core", "dhcp", "dns"} and off(c) == []

    p = preview(c, dhcp=False)
    assert p["ok"] and "app-install takes dhcp off web, because it is switched off now" in p["warnings"]
    row = next(m for m in p["modules"] if m["module"] == "dhcp")
    assert row["state"] == "remove" and "Take dhcp off" in row["steps"][0]
    assert there(c) == {"core", "dhcp", "dns"} and off(c) == []  # a preview changes nothing

    save(c, dhcp=False, range="twenty")
    assert off(c) == ["dhcp"] and c.get("/api/apps/net").json()["modules"] == ["core", "dns"]
    log = "\n".join(_job(c, "configure", "web")["log"])  # a run of the machine leaves it, and says so
    assert "has dhcp switched off" in log and "dhcp" in there(c) and off(c) == ["dhcp"]
    install(c)
    assert there(c) == {"core", "dns"} and off(c) == []
    assert "no-dhcp-ten" in (c.dir / "log").read_text()  # with the inputs it was set up with
    assert not any("dhcp" in w for w in preview(c, dhcp=False)["warnings"])
    assert "takes off" not in install(c)

    save(c)
    install(c)
    assert there(c) == {"core", "dhcp", "dns"}


def test_never_set_up_is_never_taken_off(c):
    save(c, dhcp=False)
    assert "takes off" not in install(c) and there(c) == {"core", "dns"}
    save(c)  # switched on and off again without a run in between
    save(c, dhcp=False)
    assert off(c) == [] and "takes off" not in install(c)


def test_the_inputs_of_the_last_run_count(c):
    save(c)
    install(c)
    save(c, range="twenty")
    assert _job(c, "configure", "web")["status"] == "succeeded"  # that run gave the module its new input
    save(c, range="thirty", dhcp=False)
    install(c)
    assert "no-dhcp-twenty" in (c.dir / "log").read_text()


def test_a_removal_that_fails_is_done_again(c):
    save(c)
    install(c)
    (c.dir / "stuck").touch()
    save(c, dhcp=False)
    assert "tries again" in install(c, "failed") and off(c) == ["dhcp"]
    save(c, dhcp=False, range="other")  # another change in between does not lose it
    (c.dir / "stuck").unlink()
    install(c)
    assert there(c) == {"core", "dns"} and off(c) == []


def test_a_run_that_broke_off_counts_as_set_up(c):
    """The first installation fails after the part: it is on the machine all the same."""
    module(c, "dns", steps=[{"command": {"cmd": "exit 1", "creates": f"{c.dir}/dns"}}])
    save(c)
    install(c, "failed")
    assert "dhcp" in there(c)
    save(c, dhcp=False, dns=False)
    assert off(c) == ["dhcp", "dns"]
    install(c)
    assert there(c) == {"core"}


def test_without_remove_steps_it_stays(c):
    module(c, "dhcp", remove=None)
    save(c)
    install(c)
    p = preview(c, dhcp=False)
    assert p["ok"] and any("what it set up stays on web" in w for w in p["warnings"])
    assert next(m for m in p["modules"] if m["module"] == "dhcp")["state"] == "stays"
    save(c, dhcp=False)
    assert "no `remove` steps" in install(c) and there(c) == {"core", "dhcp", "dns"} and off(c) == []


def test_what_another_module_needs_stays(c):
    module(c, "dns", requires=["dhcp"])
    save(c)
    install(c)
    p = preview(c, dhcp=False)
    assert not p["ok"] and any("dns on web needs it" in e for e in p["errors"])
    save(c, 422, dhcp=False)
    # past the API, straight into the workspace: the run refuses too
    app = c.store.get_app("net")
    app.values = {"dhcp": False}
    c.store.save_app(app)
    j = _job(c, "app-install", "net")
    assert j["status"] == "failed" and "dns on web needs it" in str(j) and "dhcp" in there(c)
    save(c, dhcp=False, dns=False)  # both at once: the one that needs it goes first
    install(c)
    said = (c.dir / "log").read_text().split()
    assert there(c) == {"core"} and said.index("no-dns-") < said.index("no-dhcp-ten")


def test_what_the_machine_has_itself_stays(c):
    save(c)
    install(c)
    save(c, dhcp=False)
    r = c.put("/api/vms/web", json=machine("web", 5, modules=[{"id": "dhcp"}]))
    assert r.status_code == 200 and off(c) == []
    install(c)
    assert "dhcp" in there(c)


def test_a_new_version_without_the_part(c):
    save(c)
    install(c)
    save(c, dhcp=False)
    data = yaml.safe_load(SET) | {"version": "2.0.0"}
    data["modules"].pop(1)
    assert c.put("/api/app-sets/router", json={"yaml": yaml.safe_dump(data)}).status_code == 200
    save(c, version="2.0.0")
    assert off(c) == ["dhcp"]
    install(c, backup=False)
    assert there(c) == {"core", "dns"} and off(c) == []


def test_a_record_from_before_there_were_parts(c):
    save(c)
    install(c)
    path = c.store.state_dir / "apps-running.json"
    every = json.loads(path.read_text())
    del every["net"]["parts"]
    path.write_text(json.dumps(every))
    save(c, dhcp=False)
    assert off(c) == ["dhcp"]
    install(c)
    assert there(c) == {"core", "dns"}

    # a part the version that runs did not have was never set up
    every["net"]["version"] = "0.9.0"
    path.write_text(json.dumps(every))
    data = yaml.safe_load(SET) | {"version": "0.9.0"}
    data["modules"].pop(1)
    assert c.put("/api/app-sets/router", json={"yaml": yaml.safe_dump(data)}).status_code == 200
    assert off(c) == []


def test_removing_the_app_takes_it_too(c):
    save(c)
    install(c)
    save(c, dhcp=False)
    assert _job(c, "app-remove", "net")["status"] == "succeeded" and there(c) == set()
    save(c, dhcp=False)
    assert off(c) == []


def test_its_secret_stays_approved_until_it_is_gone(c):
    module(c, "dhcp", remove=[{"command": {"cmd": f"echo {{{{ inputs.key }}}} > {c.dir}/key; rm {c.dir}/dhcp",
                                           "onlyif": f"test -e {c.dir}/dhcp"}}])
    save(c, key="a-long-secret")
    install(c)
    save(c, dhcp=False)

    def places():
        return {(a["module"], a["state"]) for a in c.get("/api/secret-approvals").json() if a["place"] == "_app.net"}

    assert places() == {("dhcp", "approved")}
    assert c.request("DELETE", "/api/modules/dhcp").status_code == 409  # its `remove` steps are still to run
    assert "a-long-secret" not in install(c) and (c.dir / "key").read_text().strip() == "a-long-secret"
    assert places() == set()
    assert c.request("DELETE", "/api/modules/dhcp").status_code == 200


def test_a_token_waits_for_a_person(c):
    save(c)
    api = client(c, "agent")
    assert ended(c, start(api, "app-install", "net").json()["id"])["status"] == "succeeded"  # nothing goes
    save(c, dhcp=False)
    r = start(api, "app-install", "net", delete=False)  # removes nothing, so nobody is asked
    assert ended(c, r.json()["id"])["status"] == "succeeded" and "dhcp" in there(c) and off(c) == ["dhcp"]
    i = waits(start(api, "app-install", "net"))
    asked = next(d for d in c.get("/api/deletions").json() if d["id"] == i)
    assert "switched off" in asked["title"] and any("Take dhcp off" in x for x in asked["lines"])
    assert "dhcp" in there(c)
    assert ended(c, approve(c, i)["run"])["status"] == "succeeded"
    assert there(c) == {"core", "dns"}


def test_a_run_that_waited_removes_nothing_new(c):
    """The part is switched off after the token has started its run, while that waits for another one."""
    save(c)
    install(c)
    go = threading.Event()
    c.main.engine.connect = lambda vm, host: go.wait(10) and LocalWithFacts()
    first = start(c, "configure", "web").json()["id"]
    api = client(c, "agent")
    r = api.post("/api/jobs", json={"action": "app-install", "target": "net", "queue": True})
    assert r.json()["waiting"], r.text
    save(c, dhcp=False)
    go.set()
    assert ended(c, first)["status"] == ended(c, r.json()["id"])["status"] == "succeeded"
    assert "dhcp" in there(c) and off(c) == ["dhcp"]


# --- a machine that has the modules in its own list ------------------------------------------------------------
def test_take_over_switches_on_what_is_there(c):
    data = yaml.safe_load(SET)
    data["ask"]["dhcp"]["default"] = data["ask"]["dns"]["default"] = False
    assert c.put("/api/app-sets/router", json={"yaml": yaml.safe_dump(data)}).status_code == 200
    own = [{"id": "core"}, {"id": "dhcp", "inputs": {"range": "mine"}}]
    assert c.put("/api/vms/web", json=machine("web", 5, modules=own)).status_code == 200
    p = preview(c)
    assert p["app"]["values"] == {"dhcp": True, "range": "mine"}
    assert [m["module"] for m in p["takes_over"]["modules"]] == ["core", "dhcp"]
    # who says no keeps it in the machine's own list
    p = preview(c, dhcp=False)
    assert p["ok"] and [m["module"] for m in p["takes_over"]["modules"]] == ["core"]
    assert "range" not in p["app"]["values"]


def test_the_preview_shows_a_module_next_to_the_others_of_the_app(c):
    who = "{{ 'both' if 'dns' in vm.machine_modules and 'dns' in vm.all_modules else 'alone' }}"
    module(c, "core", checks=[{"name": "Who", "command": f"echo {who}"}])

    def core(**values):
        r = c.post("/api/apps/preview", json=APP | {"values": values})
        return next(m["steps"][-1] for m in r.json()["modules"] if m["module"] == "core")

    assert "echo both" in core() and "echo alone" in core(dns=False)
    assert c.post("/api/apps", json={"app": APP}).status_code == 201
    assert "echo alone" in core(dns=False)  # saved with it, but not installed yet
    _job(c, "app-install", "net")
    assert "echo alone" in core(dns=False)  # on the machine now, and about to leave it
