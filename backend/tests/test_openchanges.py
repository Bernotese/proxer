"""What is saved but not rolled out (GET /api/open-changes): per machine, without asking Proxmox."""
import json

import pytest
from test_api import WEB, env, run  # noqa: F401 - the fixture is used by name


def open_changes(c):
    r = c.get("/api/open-changes")
    assert r.status_code == 200, r.text
    return r.json()


def of(c, name):
    return next((m for m in open_changes(c)["machines"] if m["name"] == name), None)


def deploy(c, target=None):
    j = run(c, "deploy", target)
    assert j["status"] == "succeeded", j


@pytest.fixture
def web(env):  # noqa: F811
    assert env.put("/api/vms/web01", json=WEB).status_code == 200
    deploy(env)
    return env


def spec(c, name="web01"):
    return c.get(f"/api/vms/{name}").json()["vm"]


def save(c, name="web01", **change):
    r = c.put(f"/api/vms/{name}", json={**spec(c, name), **change})
    assert r.status_code == 200, r.text


def test_new_machine_until_it_is_deployed(env):  # noqa: F811
    assert open_changes(env) == {"count": 0, "machines": [], "baseline": {"machines": [], "outdated": []}}
    env.put("/api/vms/web01", json=WEB)
    assert open_changes(env) == {"count": 1, "machines": [
        {"name": "web01", "kind": "new", "type": "vm", "changes": []}], "baseline": {"machines": [], "outdated": []}}
    deploy(env)
    assert open_changes(env)["count"] == 0


def test_a_changed_field_and_an_apply(web):
    save(web, cores=6)
    asked = len(web.pve.calls)
    assert of(web, "web01")["changes"] == [{"area": "proxmox", "field": "cores", "from": 2, "to": 6}]
    assert len(web.pve.calls) == asked  # Proxmox is not asked
    save(web, cores=2)
    assert open_changes(web)["count"] == 0  # taken back: nothing to roll out
    save(web, cores=6)
    assert run(web, "apply")["status"] == "succeeded"
    assert open_changes(web)["count"] == 0


def test_an_apply_leaves_the_modules_open(web):
    save(web, cores=6, modules=[{**m, "inputs": {"timezone": "Europe/Paris"}} if m["id"] == "timezone" else m
                                for m in spec(web)["modules"]])
    got = of(web, "web01")["changes"]
    assert {(x["area"], x.get("module"), x.get("what")) for x in got} == {
        ("proxmox", None, None), ("guest", "timezone", "inputs")}
    run(web, "apply")
    assert [x["area"] for x in of(web, "web01")["changes"]] == ["guest"]
    assert run(web, "configure")["status"] == "succeeded"
    assert open_changes(web)["count"] == 0


def test_a_run_on_one_machine_settles_only_that_one(web):
    assert web.put("/api/vms/db01", json={**WEB, "name": "db01"}).status_code == 200
    deploy(web)
    for name in ("web01", "db01"):
        save(web, name, cores=6)
    assert open_changes(web)["count"] == 2
    deploy(web, "db01")
    assert [m["name"] for m in open_changes(web)["machines"]] == ["web01"]


def test_a_new_module_version_and_a_new_secret(web):
    f = web.ws / "modules" / "timezone" / "module.yaml"
    f.write_text(f.read_text() + "\n# changed\n")
    assert {(x["module"], x["what"]) for x in of(web, "web01")["changes"]} == {("timezone", "module")}
    assert run(web, "configure")["status"] == "succeeded"
    assert open_changes(web)["count"] == 0
    (stored,) = [e["name"] for e in web.main.store.vault.list("inputs/web01/")]
    web.main.store.vault.put(stored, "another-value-1", "password", "", "user")
    assert [x["what"] for x in of(web, "web01")["changes"]] == ["secret"]
    assert "another-value-1" not in (web.ws / ".proxer" / "rolled-out.json").read_text()


def test_a_removed_machine_until_it_is_destroyed(web):
    vmid = spec(web)["vmid"]
    assert web.delete("/api/vms/web01").status_code == 200
    assert [(m["name"], m["kind"]) for m in open_changes(web)["machines"]] == [("web01", "removed")]
    run(web, "apply")  # leaves it on Proxmox
    assert open_changes(web)["count"] == 1
    assert run(web, "apply", allow_destroy=True, destroy_vmids=[vmid])["status"] == "succeeded"
    assert open_changes(web)["count"] == 0


def test_a_destroyed_machine_that_stays_in_the_spec_is_new_again(web):
    assert run(web, "destroy", "web01")["status"] == "succeeded"
    assert of(web, "web01")["kind"] == "new"


def test_a_replacement_that_was_left_out_stays_open(web):
    save(web, disk={**spec(web)["disk"], "storage": "other-storage"})
    before = of(web, "web01")
    assert [x["field"] for x in before["changes"]] == ["storage"]
    run(web, "apply")
    assert of(web, "web01") == before


def test_a_failed_module_stays_open(web):
    bad = web.ws / "modules" / "broken-one"
    bad.mkdir()
    (bad / "module.yaml").write_text("id: broken-one\nname: Broken\nsteps:\n- command:\n    cmd: 'false {{ nope.x }}'\n"
                                     "    creates: /x\n")
    save(web, modules=[*spec(web)["modules"], {"id": "broken-one"}])
    assert run(web, "configure")["status"] == "failed"
    assert [(x["module"], x["what"]) for x in of(web, "web01")["changes"]] == [("broken-one", "added")]


def test_a_plan_without_changes_settles(web):
    """Made by hand on both sides, or adopted from Proxmox: nothing is left to roll out."""
    save(web, cores=6)
    assert open_changes(web)["count"] == 1
    web.pve.vms[spec(web)["vmid"]]["config"]["cores"] = 6
    assert web.get("/api/plan").json()["changes"] == []
    assert open_changes(web)["count"] == 0


def test_after_an_update_from_an_older_version(web):
    """No note yet: the modules count as rolled out, and the next plan finds what Proxmox does not have."""
    save(web, cores=6)
    (web.ws / ".proxer" / "rolled-out.json").unlink()
    assert open_changes(web)["count"] == 0
    web.get("/api/plan")
    assert [x["field"] for x in of(web, "web01")["changes"]] == ["cores"]


def test_a_machine_the_spec_wants_stopped_has_no_open_modules(web):
    save(web, started=False)
    deploy(web)
    f = web.ws / "modules" / "timezone" / "module.yaml"
    f.write_text(f.read_text() + "\n# changed\n")
    assert open_changes(web)["count"] == 0


def test_a_broken_note_does_not_break_the_bar(web):
    (web.ws / ".proxer" / "rolled-out.json").write_text("{")
    assert open_changes(web)["count"] == 0
    assert json.loads((web.ws / ".proxer" / "rolled-out.json").read_text())["web01"]["guest"]


def test_hosts_an_import_and_a_limited_account(web):
    engine, store = web.main.engine, web.main.store
    from proxer.models import Host
    store.save_host(Host(name="pi", address="10.0.0.9", modules=[{"id": "timezone"}]))
    assert of(web, "pi") is None  # runs leave it alone until it is connected
    store.save_host_state("pi", {"connected": 1.0, "endpoint": store.get_host("pi").endpoint})
    assert of(web, "pi")["changes"] == [{"area": "guest", "module": "timezone", "what": "added", "part": "own"}]
    assert run(web, "configure", "pi")["status"] == "succeeded"
    assert of(web, "pi") is None

    save(web, cores=6)
    engine.open.imported(["web01"])
    assert of(web, "web01") is None  # not handed over: no run touches it
    engine.open.managed("web01")
    assert {x["what"] for x in of(web, "web01")["changes"]} == {"added"}
    assert engine.open.report({"other": {"read"}}) == {
        "count": 0, "machines": [], "baseline": {"machines": [], "outdated": []}}
    assert engine.open.report({"web01": {"read"}})["machines"][0]["name"] == "web01"


def test_a_check_settles_the_modules_it_finds_right(web):
    from proxer.engine.modules import RunResult, StepResult
    engine = web.main.engine
    engine.open.forget_modules("web01", ["timezone", "postgresql"])
    now = engine.open.guest_of(web.main.store.get_vm("web01"))
    res = RunResult("web01", results=[StepResult("timezone", "zone", "ok"), StepResult("postgresql", "db", "drift")],
                    done={"timezone", "postgresql"})
    engine.open.configured("web01", now, now, res, check_only=True)
    assert [x["module"] for x in of(web, "web01")["changes"]] == ["postgresql"]
    engine.open.configured("web01", now, now, RunResult("web01", error="unreachable"), check_only=False)
    assert [x["module"] for x in of(web, "web01")["changes"]] == ["postgresql"]
