"""Proxer's own login user on a machine that is set up cannot be changed in the spec: it would only lock Proxer out."""
from test_api import WEB, env, run  # noqa: F401 - the fixture is used by name
from test_hosts import FACTS, Guest, add

from proxer.engine.ssh import Result


def user(c, name="web01", **change):
    vm = c.get(f"/api/vms/{name}").json()["vm"]
    return c.put(f"/api/vms/{name}", json={**vm, **change})


def test_the_user_is_no_choice(env):  # noqa: F811
    assert env.put("/api/vms/web01", json={**WEB, "user": "ops"}).status_code == 422
    assert env.put("/api/vms/web01", json={**WEB, "vmid": 140}).json()["login_fixed"] is False
    assert user(env, user="ops").status_code == 422
    assert run(env, "deploy")["status"] == "succeeded"
    assert env.get("/api/vms/web01").json()["login_fixed"] is True
    r = user(env, user="ops")
    assert r.status_code == 422 and "service-user" in r.json()["detail"] and "'users'" in r.json()["detail"]
    assert env.get("/api/vms/web01").json()["vm"]["user"] == "proxer"
    assert user(env, cores=6).status_code == 200


def test_a_wrong_user_from_before_can_go_back(env):  # noqa: F811
    env.put("/api/vms/web01", json=WEB)
    run(env, "deploy")
    # the note of a version before 0.26, and a name such a version saved
    env.main.engine.open._edit(lambda d: d["web01"]["infra"].__setitem__("ciuser", "proxer"))
    store = env.main.store
    store.save_vm(store.get_vm("web01").model_copy(update={"user": "ops"}))  # saved by an older version
    assert user(env, user="someone").status_code == 422
    assert user(env, user="proxer").status_code == 200


def test_an_older_version_does_not_bring_another_user_back(env):  # noqa: F811
    env.put("/api/vms/web01", json=WEB)
    store = env.main.store
    store.save_vm(store.get_vm("web01").model_copy(update={"user": "ops"}))
    store.commit("an older version")
    first = env.get("/api/history").json()[0]
    user(env, user="proxer")
    run(env, "deploy")
    commit = first.get("commit") or first["hash"]
    r = env.post(f"/api/history/{commit}/restore", json={"path": "vms/web01.yaml"})
    assert r.status_code in (409, 422) and "user" in r.text
    assert env.get("/api/vms/web01").json()["vm"]["user"] == "proxer"


def test_an_imported_machine_until_a_run_worked_on_it(env):  # noqa: F811
    store = env.main.store
    env.put("/api/vms/old01", json={"name": "old01", "vmid": 150, "imported": True, "user": "debian"})
    env.main.engine.open.imported(["old01"])
    assert user(env, "old01", user="admin").status_code == 200
    env.main.engine.open._edit(lambda d: d.__setitem__("old01", {"vmid": 150, "guest": {"timezone": {}}}))
    assert user(env, "old01", user="root").status_code == 422
    assert store.get_vm("old01").user == "admin"


def test_a_connected_host(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(env.main.engine, "connect", lambda vm, host: Guest(Result(0, FACTS, "")))
    host = add(env)["host"]
    assert env.put("/api/hosts/pi", json={**host, "user": "admin"}).status_code == 422
    host["user"] = "admin"  # saved by an older version
    store = env.main.store
    store.save_host(store.get_host("pi").model_copy(update={"user": "admin"}))
    assert env.put("/api/hosts/pi", json=host).json()["login_fixed"] is False
    assert env.post("/api/hosts/pi/check").json()["connection"]["connected"]
    assert env.get("/api/hosts/pi").json()["login_fixed"] is True
    assert env.put("/api/hosts/pi", json={**host, "user": "proxer"}).status_code == 422
    assert env.put("/api/hosts/pi", json={**host, "user": "proxer", "address": "192.168.1.61"}).status_code == 200
