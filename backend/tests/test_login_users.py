"""The area Users of the baseline and of a machine, and the run that moves Proxer's own login to `proxer`."""
import pytest
from pydantic import ValidationError
from test_api import WEB, env, run  # noqa: F401 - pytest fixture

from proxer.engine.modules import OWN_USERS, USERS_MODULE, ModuleMap, builtin_module, plan_lines
from proxer.engine.ssh import Result
from proxer.models import Host, LoginUser

ALICE = {"name": "alice", "ssh_keys": ["ssh-ed25519 AAAAalice alice@laptop"], "sudo": True}
BOB = {"name": "bob", "ssh_keys": ["ssh-ed25519 AAAAbob"], "sudo": False}


def names(store, vm):
    return {k: ([u["name"] for u in i["users"]], i["keep"]) for k, i, _ in store.selections(store.get_vm(vm))
            if k.startswith(USERS_MODULE)}


def test_what_a_user_may_be():
    assert LoginUser(**ALICE).ssh_keys == ALICE["ssh_keys"]
    two = LoginUser(name="a", ssh_keys=["ssh-ed25519 AAAA x\nssh-ed25519 AAAA y"])
    assert two.ssh_keys == ["ssh-ed25519 AAAA x ssh-ed25519 AAAA y"]  # white space is one blank: no second line
    for bad in ({"name": "root"}, {"name": "proxer"}, {"name": "Alice"}, {"name": "a", "ssh_keys": ["AAAA"]},
                {"name": "a", "password": "x"}):
        with pytest.raises(ValidationError):
            LoginUser(**bad)
    with pytest.raises(ValidationError, match="listed twice"):
        Host(name="pi", address="10.0.0.1", users=[ALICE, ALICE])


def test_the_module_is_part_of_proxer_and_in_no_list():
    mod = builtin_module(USERS_MODULE)
    assert mod.errors == [] and mod.warnings == []
    mods = ModuleMap()
    assert OWN_USERS in mods and mods[OWN_USERS].name == "Users" and list(mods) == [] and "nginx" not in mods
    text = "\n".join(plan_lines(mods[OWN_USERS], {"users": [ALICE], "keep": []}, {"name": "web01", "user": "proxer"}))
    assert "sudo" in text


def test_who_is_on_a_machine(env):  # noqa: F811
    store = env.main.store
    env.put("/api/vms/web01", json=WEB)
    env.put("/api/vms/web02", json={**WEB, "name": "web02", "users": [BOB]})
    assert names(store, "web01") == {}  # nobody has used the area
    r = env.put("/api/baseline", json={"enabled": True, "modules": [], "users": [ALICE, BOB]})
    assert r.status_code == 200, r.text
    assert names(store, "web01") == {USERS_MODULE: (["alice", "bob"], [])}
    # the machine's own bob wins, and neither list takes the other's accounts away
    assert names(store, "web02") == {USERS_MODULE: (["alice"], ["bob"]), OWN_USERS: (["bob"], ["alice"])}
    # an empty list is not none: what was on it has to go
    env.put("/api/baseline", json={"enabled": True, "modules": [], "users": []})
    assert names(store, "web01") == {USERS_MODULE: ([], [])}
    env.put("/api/baseline", json={"enabled": True, "modules": [], "users": [ALICE], "exclude": ["web02"]})
    assert names(store, "web02") == {OWN_USERS: (["bob"], [])}


def test_a_change_is_open_until_it_is_rolled_out(env):  # noqa: F811
    env.put("/api/vms/web01", json=WEB)
    assert run(env, "deploy")["status"] == "succeeded"
    env.put("/api/baseline", json={"enabled": True, "modules": [], "users": [ALICE]})
    rep = env.get("/api/open-changes").json()
    assert rep["baseline"]["outdated"] == ["web01"]
    assert rep["machines"][0]["changes"] == [
        {"area": "guest", "module": USERS_MODULE, "what": "added", "part": "baseline"}]
    assert USERS_MODULE not in {m["id"] for m in env.get("/api/modules").json()}


class Guest:
    """A machine where these accounts can log in with sudo."""
    def __init__(self, box, user):
        self.box, self.user, self.host = box, user, "guest"

    def run(self, script, timeout=900):
        if self.user not in self.box["logins"]:
            return Result(255, "", "Permission denied (publickey).")
        self.box["scripts"].append((self.user, script))
        if "Proxer bootstrap" in script and self.box["works"]:
            self.box["logins"].add("proxer")
        return Result(0, "0\n" if script == "id -u" else "", "")


@pytest.fixture
def old(env, monkeypatch):  # noqa: F811
    """web01 as a version before 0.26 set it up: with the user debian."""
    env.put("/api/vms/web01", json=WEB)
    assert run(env, "deploy")["status"] == "succeeded"
    store = env.main.store
    store.save_vm(store.get_vm("web01").model_copy(update={"user": "debian"}))
    env.main.engine.open._edit(lambda d: d["web01"]["infra"].__setitem__("ciuser", "debian"))
    env.box = {"logins": {"debian"}, "works": True, "scripts": []}
    monkeypatch.setattr(env.main.engine, "connect", lambda vm, host: Guest(env.box, vm.user))
    return env


def test_the_login_moves_only_when_the_new_one_works(old):
    assert old.get("/api/plan").json()["changes"] == []  # another user on Proxmox is no difference
    old.box["works"] = False
    job = run(old, "service-user", "web01")
    assert job["status"] == "failed" and any("Proxer stays with 'debian'" in x for x in job["log"])
    assert old.main.store.get_vm("web01").user == "debian"
    old.box["works"] = True
    job = run(old, "service-user", "web01")
    assert job["status"] == "succeeded", job["log"]
    assert old.main.store.get_vm("web01").user == "proxer"
    assert old.get("/api/vms/web01").json()["login_fixed"] is True
    assert old.main.engine.open.login_fixed(old.main.store.get_vm("web01")) == (True, "proxer")
    assert old.get("/api/open-changes").json()["count"] == 0
    old.box["scripts"].clear()
    assert run(old, "service-user", "web01")["status"] == "succeeded" and not old.box["scripts"]


def test_a_name_that_locked_proxer_out_is_no_dead_end(old):
    store = old.main.store
    store.save_vm(store.get_vm("web01").model_copy(update={"user": "jane"}))  # nobody made that account
    assert run(old, "service-user", "web01")["status"] == "succeeded"
    assert store.get_vm("web01").user == "proxer"


def test_a_host_stays_connected(old):
    store = old.main.store
    store.save_host(Host(name="pi", address="10.0.0.9", user="debian"))
    store.save_host_state("pi", {"connected": True, "endpoint": store.get_host("pi").endpoint})
    assert run(old, "service-user", "pi")["status"] == "succeeded"
    assert store.get_host("pi").user == "proxer" and store.host_connected(store.get_host("pi"))


def test_the_script_for_a_machine_proxer_did_not_make(env):  # noqa: F811
    env.put("/api/vms/web01", json=WEB)
    r = env.get("/api/vms/web01/login-script")
    assert r.status_code == 200 and "HOST_USER='proxer'" in r.text and "PRIVATE" not in r.text
    assert env.get("/api/vms/nope/login-script").status_code == 404


def test_the_users_are_no_missing_module_on_the_other_pages(env):  # noqa: F811
    client = env
    client.put("/api/baseline", json={**client.get("/api/baseline").json(), "users": [ALICE]})
    assert client.put("/api/vms/web01", json=WEB).status_code < 300
    row = next(m for m in client.get("/api/what-runs").json()["machines"] if m["name"] == "web01")
    assert [m["name"] for m in row["modules"] if m["id"] == "proxer-users"] == ["Users"]
    uses = client.get("/api/usage/machine/web01").json()
    assert "image" in str(uses) and "proxer-users" not in str(uses)
