"""A machine whose image is not built yet: the plan says so, and the run builds it before it makes the machine."""
import functools
import threading

import pytest
from fakepve import UBUNTU_TEMPLATE
from test_api import env, run  # noqa: F401 (pytest fixture)

from proxer.engine import EngineError, images, service

IMAGE = {"id": "small", "name": "Small", "url": "https://example.org/small.img", "checksum": "sha256:" + "a" * 64}


@pytest.fixture
def lab(env, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(service, "ImageBuilder", functools.partial(images.ImageBuilder, poll=0))
    s = env.main.store.load_settings()
    s.storage_mount = str(tmp_path / "mnt")
    env.main.store.save_settings(s)
    assert env.put("/api/images/small", json=IMAGE).status_code == 200
    return env


def machine(c, name, image="small", **more):
    r = c.put(f"/api/vms/{name}", json={"name": name, "image": image, **more})
    assert r.status_code == 200, r.text


def lines(j):
    return "\n".join(j["log"])


def built(c):
    return len(c.pve.data_for("POST", r"/download-url$"))


def test_the_image_is_built_first(lab):
    c = lab
    machine(c, "web01")
    machine(c, "web02")
    machine(c, "other", image="ubuntu-24.04")
    preview = c.post("/api/plan/preview", json={"name": "new01", "image": "small"}).json()
    assert [(x["kind"], "builds the image small first" in x["note"]) for x in preview["changes"]] == [("create", True)]
    # a run that does not make such a machine builds nothing
    assert run(c, "apply", "other")["status"] == "succeeded" and built(c) == 0
    j = run(c, "apply")
    assert j["status"] == "succeeded", lines(j)
    assert built(c) == 1 and lines(j).count("building it first") == 1
    assert {v["config"]["name"] for v in c.pve.vms.values()} >= {"web01", "web02", "small"}
    machine(c, "web03")
    assert run(c, "apply", "web03")["status"] == "succeeded" and built(c) == 1  # it is there now


def test_a_failed_build_costs_only_its_machines(lab, monkeypatch):
    c = lab
    machine(c, "web01")
    machine(c, "other", image="ubuntu-24.04")

    def fail(*_):
        raise EngineError("the download broke off")

    monkeypatch.setattr(images.ImageBuilder, "build", fail)
    j = run(c, "apply")
    assert j["status"] == "failed"
    assert "✘ small: the download broke off" in lines(j)
    assert "✘ web01: not created: the image small is not built" in lines(j)
    names = {v["config"]["name"] for v in c.pve.vms.values()}
    assert "other" in names and "web01" not in names


def test_replace_builds_only_when_it_is_allowed(lab):
    c = lab
    machine(c, "web01", image="ubuntu-24.04")
    assert run(c, "apply")["status"] == "succeeded"
    vmid = c.main.store.get_vm("web01").vmid
    machine(c, "web01", vmid=vmid)
    assert run(c, "apply", "web01")["status"] == "failed" and built(c) == 0 and vmid in c.pve.vms
    # another VM than the one that was confirmed: nothing at all happens
    j = run(c, "apply", "web01", allow_replace=True, replace_vms=[{"vmid": UBUNTU_TEMPLATE, "changes": []}])
    assert j["status"] == "failed" and built(c) == 0
    j = run(c, "apply", "web01", allow_replace=True)
    assert j["status"] == "succeeded", lines(j)
    assert built(c) == 1 and "proxer-from-small" in c.pve.vms[vmid]["config"]["tags"]


def test_two_runs_build_it_once(lab):
    c = lab
    machine(c, "web01")
    machine(c, "web02")
    out = {}
    threads = [threading.Thread(target=lambda n=n: out.update({n: run(c, "apply", n)})) for n in ("web01", "web02")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert {j["status"] for j in out.values()} == {"succeeded"}, out
    assert built(c) == 1


def test_a_static_template_that_is_gone_stays_an_error(lab):
    c = lab
    s = c.main.store.load_settings()
    s.templates = {"small": {"vmid": 4711, "label": "Small"}}
    c.main.store.save_settings(type(s).model_validate(s.model_dump()))
    machine(c, "web01")
    assert "does not exist" in lines(run(c, "apply")) and built(c) == 0


def test_a_template_of_a_node_that_has_just_started_is_not_built_again(lab):
    """For some seconds, and as long as a node is away, Proxmox lists it without a name, a state or "template"."""
    c = lab
    machine(c, "web01")
    c.pve.add_image_template(image="small")
    row = c.pve._row
    c.pve._row = lambda vm: {**row(vm), "status": "unknown", "template": 0, "name": None}
    [change] = c.post("/api/plan/preview", json={"name": "new01", "image": "small"}).json()["changes"]
    assert change["kind"] == "error" and "Try again in a minute" in change["note"]
    assert run(c, "apply", "web01")["status"] == "failed" and built(c) == 0
    assert c.get("/api/guests").json()["guests"] == []
    c.pve._row = row
    assert run(c, "apply", "web01")["status"] == "succeeded" and built(c) == 0
