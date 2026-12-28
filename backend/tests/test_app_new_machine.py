"""An app together with the machine it runs on: previewed and saved at once, and app-install makes the machine first."""
import subprocess

import pytest
import test_apps
from test_api import env  # noqa: F401 (pytest fixture)
from test_app_address import ADDRESS, NAME, _records, px  # noqa: F401 (pytest fixture)
from test_apps import APP, c  # noqa: F401 (pytest fixture)

NEW = {"name": "app01", "cores": 2, "memory_mb": 2048, "modules": [{"id": "other"}], "baseline": False}
SPEC = APP | {"machine": "app01"}


@pytest.fixture(autouse=True)
def real_proxmox(c):  # noqa: F811
    """The fake one: the tests of the apps alone do without."""
    c.main.engine._client_or_none = type(c.main.engine)._client_or_none.__get__(c.main.engine)


def head(c):  # noqa: F811
    return subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=c.ws, capture_output=True, text=True).stdout


def test_one_save_and_one_run(c):  # noqa: F811
    before = head(c)
    p = c.post("/api/apps/preview", json=SPEC | {"new_machine": NEW}).json()
    assert p["ok"], p["errors"]
    assert (p["new_machine"]["name"], p["new_machine"]["image"]) == ("app01", "ubuntu-24.04")
    assert {(m["module"], m["machine"], m["state"]) for m in p["modules"]} == {
        ("app@one", "app01", "app"), ("base-tool", "app01", "add")}
    assert head(c) == before and not (c.ws / "vms/app01.yaml").exists() and not (c.ws / "apps/one.yaml").exists()
    # without it the machine is not known
    assert "no machine 'app01'" in c.post("/api/apps/preview", json=SPEC).text

    r = c.post("/api/apps", json={"app": SPEC, "new_machine": NEW})
    assert r.status_code == 201, r.text
    assert int(head(c)) == int(before) + 1
    vm = c.get("/api/vms/app01").json()["vm"]
    assert [m["id"] for m in vm["modules"]] == ["other", "base-tool"]
    assert "mail-secret" not in (c.ws / "apps/one.yaml").read_text() + (c.ws / "vms/app01.yaml").read_text()

    j = test_apps._job(c, "app-install", "one")
    text = "\n".join(j["log"])
    assert j["status"] == "succeeded", text
    assert text.index("app01: not on Proxmox yet, made first") < text.index("created as VM")
    assert (c.dir / "other").exists() and (c.dir / "tool").exists() and (c.dir / "one.pw").exists()
    assert c.main.store.get_vm("app01").vmid in c.pve.vms
    assert c.get("/api/apps/one").json()["running"] == "1.0.0"
    # the second time there is nothing to make
    assert "made first" not in "\n".join(test_apps._job(c, "app-install", "one")["log"])


def test_a_refused_app_leaves_no_machine(c):  # noqa: F811
    for app, machine, code in ((SPEC | {"values": {}}, NEW, 422), (SPEC, NEW | {"name": "web"}, 422),
                               (SPEC | {"machine": "web"}, NEW, 422), (SPEC, NEW | {"image": "nope"}, 422),
                               (APP, NEW | {"name": "web"}, 409)):
        r = c.post("/api/apps", json={"app": app, "new_machine": machine})
        assert r.status_code == code, r.text
    assert not (c.ws / "vms/app01.yaml").exists() and c.get("/api/apps").json()["apps"] == []


def test_a_save_that_fails_halfway_takes_the_machine_back(c, monkeypatch):  # noqa: F811
    def fail(*_, **__):
        raise OSError("disk full")

    monkeypatch.setattr(c.main.store, "save_app", fail)
    secret = NEW | {"modules": [{"id": "postgresql", "inputs": {"db_password": "x" * 12, "db_name": "a"}}]}
    assert c.post("/api/apps", json={"app": SPEC, "new_machine": secret}).status_code == 500
    assert not (c.ws / "vms/app01.yaml").exists() and not c.main.store.secret_keys("app01")


def test_a_machine_that_cannot_be_made(c, monkeypatch):  # noqa: F811
    c.post("/api/apps", json={"app": SPEC, "new_machine": NEW})
    vm = c.get("/api/vms/app01").json()["vm"]
    (c.ws / "vms/app01.yaml").write_text((c.ws / "vms/app01.yaml").read_text().replace(vm["image"], "gone"))
    j = test_apps._job(c, "app-install", "one")
    assert j["status"] == "failed" and "its machine is not there" in "\n".join(j["log"])
    assert not (c.dir / "one.pw").exists() and c.get("/api/apps/one").json()["running"] is None


def test_offers_for_a_new_machine(c):  # noqa: F811
    o = c.post("/api/apps/offers", json={"set": "notes", "machine": "app01", "new_machine": NEW})
    assert o.status_code == 200, o.text
    assert o.json()["machine"] == "app01" and "app01" not in [m["machine"] for m in o.json()["machines"]]
    assert c.post("/api/apps/offers", json={"set": "notes", "machine": "app01"}).status_code == 404


def test_its_name_waits_for_its_address(px, c):  # noqa: F811
    spec = SPEC | {"address": ADDRESS}
    p = c.post("/api/apps/preview", json=spec | {"new_machine": NEW}).json()
    assert p["ok"], p["errors"]
    assert p["warnings"] == [f"app01 gets its address when it is made; {NAME} is set up after that"]
    assert c.post("/api/apps", json={"app": spec, "new_machine": NEW}).status_code == 201
    j = test_apps._job(c, "app-install", "one")
    assert j["status"] == "succeeded", "\n".join(j["log"])
    address = c.main.store.load_outputs()["app01"]["ipv4"]
    assert address and [h["forward_host"] for h in c.npm.hosts.values()] == [address] and _records(c)
