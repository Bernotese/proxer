"""Drafts of new machines and apps: kept outside of git, without passwords, and gone once they are discarded."""
import subprocess

import test_apps
from test_api import env  # noqa: F401 (pytest fixture)

with_app_set = test_apps.c

ID = "a1b2c3d4e5f6"


def keep(c, data, kind="machine", ident=ID):
    return c.put(f"/api/drafts/{ident}", json={"kind": kind, "data": data})


def on_disk(c):
    return (c.main.store.state_dir / "drafts.json").read_text()


def test_a_machine_that_is_not_finished(env):  # noqa: F811
    c = env
    before = subprocess.run(["git", "rev-parse", "HEAD"], cwd=c.ws, capture_output=True, text=True).stdout
    r = keep(c, {"name": "", "cores": 4, "networks": [{"mode": "static", "address": "10.0."}], "surprise": 1})
    assert r.status_code == 200, r.text  # nothing is checked: that is what a draft is for
    assert "surprise" not in r.json()["data"] and r.json()["left_out"] == []
    keep(c, {"name": "web01", "cores": 8})
    (d,) = c.get("/api/drafts").json()["drafts"]
    assert (d["id"], d["kind"], d["data"], d["by"]) == (ID, "machine", {"name": "web01", "cores": 8, "modules": []},
                                                        "user:admin")
    assert c.get(f"/api/drafts/{ID}").json()["data"]["cores"] == 8
    # no plan, list or commit knows it
    assert c.get("/api/vms").json() == [] and c.get("/api/plan").json()["changes"] == []
    git = ["git", "status", "--porcelain"]
    assert subprocess.run(git, cwd=c.ws, capture_output=True, text=True).stdout == ""
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=c.ws, capture_output=True, text=True).stdout == before
    assert c.delete(f"/api/drafts/{ID}").status_code == 200 and c.delete(f"/api/drafts/{ID}").status_code == 200
    assert c.get("/api/drafts").json()["drafts"] == [] and c.get(f"/api/drafts/{ID}").status_code == 404


def test_no_password_of_a_module(env):  # noqa: F811
    c = env
    r = keep(c, {"name": "db01", "modules": [
        {"id": "postgresql", "inputs": {"db_password": "hunter2", "db_name": "shop"}},
        {"id": "postgresql", "instance": "b", "inputs": {"db_password": "vault:db/shop"}},
        {"id": "not-there", "inputs": {"anything": "hunter3", "empty": ""}}, "nonsense"]}).json()
    assert "hunter" not in on_disk(c)
    assert [m["inputs"] for m in r["data"]["modules"]] == [{"db_name": "shop"}, {"db_password": "vault:db/shop"},
                                                           {"empty": ""}]
    assert [x.split(": ")[1] for x in r["left_out"]] == ["db_password", "anything"]


def test_no_password_of_an_app(with_app_set):
    c = with_app_set
    ask = c.main.store.get_set("notes").spec.ask
    secret = next(k for k, q in ask.items() if q.type == "secret")
    r = keep(c, {"id": "notes", "set": "notes", "version": "1.0.0", "machine": "db01",
                 "values": {secret: "hunter2", "unknown": "hunter3", "admin_password": "hunter4"},
                 "new_machine": {"name": "app01", "modules": [{"id": "postgresql",
                                                               "inputs": {"db_password": "hunter5"}}]}},
             kind="app").json()
    assert "hunter" not in on_disk(c) and r["data"]["values"] == {}
    assert r["data"]["new_machine"]["name"] == "app01" and len(r["left_out"]) == 4
    assert c.get("/api/apps").json()["apps"] == []


def test_limits(env, monkeypatch):  # noqa: F811
    from proxer import drafts

    c = env
    assert keep(c, {}, ident="../../etc").status_code in (404, 405, 422)
    assert keep(c, {}, ident="UPPERCASE1").status_code == 422
    assert keep(c, {}, kind="job").status_code == 422
    assert keep(c, {"description": "x" * drafts.MAX_BYTES}).status_code == 413
    monkeypatch.setattr(drafts, "MAX_DRAFTS", 1)
    assert keep(c, {}).status_code == 200 and keep(c, {}).status_code == 200
    assert keep(c, {}, ident="b" * 12).status_code == 409


def test_a_renamed_machine_keeps_its_drafts(env):  # noqa: F811
    c = env
    assert c.post("/api/vms", json={"name": "web01"}).status_code in (200, 201)
    keep(c, {"set": "x", "machine": "web01"}, kind="app")
    assert c.post("/api/machines/web01/rename", json={"name": "web02", "run": False}).status_code == 200
    assert c.get(f"/api/drafts/{ID}").json()["data"]["machine"] == "web02"
