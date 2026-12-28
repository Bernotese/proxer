"""A run about one part of the machines' software: the baseline, a machine's own modules, certain modules or one app."""
import pytest
from test_api import env, run  # noqa: F401 - pytest fixture

from proxer.models import PipelineStep

NGINX = {"id": "nginx"}


def configured(j) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for e in j["events"]:
        if e["type"] == "task":
            out.setdefault(e["vm"], set()).add(e["module"])
    return out


def changes(c, name):
    return [(x["module"], x["part"]) for m in c.get("/api/open-changes").json()["machines"] if m["name"] == name
            for x in m["changes"] if x["area"] == "guest"]


@pytest.fixture
def two(env):  # noqa: F811
    """web01 and web02 with the baseline {timezone}, set up; web03 without the baseline. Then the baseline changes."""
    c = env
    base = c.get("/api/baseline").json()["baseline"]
    c.base = {**base, "enabled": True, "modules": [{"id": "timezone"}]}
    assert c.put("/api/baseline", json=c.base).status_code == 200
    for n in ("web01", "web02"):
        assert c.put(f"/api/vms/{n}", json={"name": n, "modules": [NGINX]}).status_code == 200
    assert c.put("/api/vms/web03", json={"name": "web03", "baseline": False, "modules": [NGINX]}).status_code == 200
    assert run(c, "deploy")["status"] == "succeeded"
    assert c.get("/api/open-changes").json()["count"] == 0
    return c


def test_a_baseline_change_reaches_every_machine_and_nothing_else(two):
    c = two
    c.put("/api/baseline", json={**c.base, "modules": [{"id": "timezone", "inputs": {"timezone": "UTC"}}]})
    vm = c.get("/api/vms/web01").json()["vm"]
    c.put("/api/vms/web01", json={**vm, "modules": [{"id": "nginx", "inputs": {}}, {"id": "motd"}]})
    got = c.get("/api/open-changes").json()
    assert got["baseline"] == {"machines": ["web01", "web02"], "outdated": ["web01", "web02"]}
    assert changes(c, "web01") == [("timezone", "baseline"), ("motd", "own")]
    j = run(c, "configure", part="baseline")
    assert j["status"] == "succeeded" and configured(j) == {"web01": {"timezone"}, "web02": {"timezone"}}
    assert c.get("/api/open-changes").json()["baseline"] == {"machines": ["web01", "web02"], "outdated": []}
    assert changes(c, "web01") == [("motd", "own")] and not changes(c, "web02")  # its own change still waits
    assert configured(run(c, "check", part="baseline", machines=["web02"])) == {"web02": {"timezone"}}
    j = run(c, "deploy", machines=["web01"], part="own")
    assert j["status"] == "succeeded" and configured(j) == {"web01": {"nginx", "motd"}} and not changes(c, "web01")


def test_only_certain_modules_and_picked_machines(two):
    j = run(two, "configure", only=["nginx"], machines=["web02", "web03"])
    assert configured(j) == {"web02": {"nginx"}, "web03": {"nginx"}}
    assert configured(run(two, "configure", part="baseline", machines=["web03"])) == {}  # it has no baseline
    for bad, why in (({"part": "baseline", "only": ["nginx"]}, "one of them"), ({"part": "all"}, "part"),
                     ({"only": []}, "only"), ({"only": ["../x"]}, "module"), ({"machines": ["nope"]}, "nope")):
        r = two.post("/api/jobs", json={"action": "configure", "options": bad})
        assert r.status_code == 422 and why in r.text, bad
    assert run(two, "configure", only=["nope"])["status"] == "failed"
    assert run(two, "configure", app="nope")["status"] == "failed"
    r = two.post("/api/jobs", json={"action": "apply", "options": {"part": "baseline"}})
    assert r.status_code == 422  # it has no software part


def test_a_picked_module_brings_what_it_needs(two):
    engine, store = two.main.engine, two.main.store
    vm = store.get_vm("web01")
    vm.modules = [type(vm.modules[0])(id=i) for i in ("docker", "docker-update", "nginx") if i in store.modules()]
    needs = {k: v.requires for k, v in store.modules().items() if v.requires}
    mod, dep = next((k, v[0]) for k, v in needs.items() if v[0] in store.modules())
    vm.modules = [type(vm.modules[0])(id=i) for i in (dep, mod, "nginx")]
    assert engine.part_of(vm, {"only": [mod]}) >= {mod, dep}
    assert "nginx" not in engine.part_of(vm, {"only": [mod]})
    assert engine.part_of(vm, {"part": "baseline"}) == {"timezone"}
    assert engine.part_of(vm, {"app": "x"}) == set()


def test_a_job_step_has_a_part(two):
    c = two
    step = {"name": "Baseline", "action": "configure", "hosts": {"all": True}, "options": {"part": "baseline"}}
    job = {"id": "base", "name": "Roll out the baseline", "stages": [{"name": "Go", "steps": [step]}]}
    assert c.put("/api/job-defs/base", json=job).status_code == 200
    j = c.post("/api/job-defs/base/run", json={}).json()
    import time
    for _ in range(200):
        j = c.get(f"/api/jobs/{j['id']}").json()
        if j["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert j["status"] == "succeeded" and configured(j) == {"web01": {"timezone"}, "web02": {"timezone"}}
    # a list of modules with values of its own is something else
    with pytest.raises(ValueError, match="this step has a list"):
        PipelineStep(name="x", action="configure", modules=[NGINX], options={"part": "baseline"})
    only = {**job, "stages": [{"name": "Go", "steps": [{**step, "options": {"only": ["nginx"]}}]}]}
    assert c.put("/api/job-defs/base", json=only).status_code == 200
    assert "base" in str(c.get("/api/usage/module/nginx").json())
