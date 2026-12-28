"""Modules of a machine's own list become part of a new app (engine/takeover.py), without installing anything again."""
import pytest
from test_access import group
from test_access import vm as machine
from test_api import env  # noqa: F401
from test_apps import _job
from test_modules import LocalWithFacts
from test_security import _login

SET = """\
id: git
name: Git
version: 1.0.0
category: Development
ask:
  email: {type: string, default: "", label: Mail address}
  port: {type: int, default: 80, label: Port}
  mail_password: {type: secret, label: Mail password}
publish: {port: "{{ values.port }}"}
secrets:
  root_password: {length: 40}
modules:
  - {id: tool, shared: true}
  - id: git
    once: true
    inputs:
      email: "{{ values.email }}"
      port: "{{ values.port }}"
      url: "{{ address.url if address.name else '' }}"
      root_password: "{{ secrets.root_password }}"
      mail_password: "{{ values.mail_password }}"
  - {id: runner, once: true, inputs: {jobs: 2}}
"""
APP = {"id": "code", "set": "git", "machine": "web", "values": {}}
OLD, NEW = "inputs/web/git/root_password", "inputs/_app.code/root_password"
PW = "the-real-password"


@pytest.fixture
def c(env, tmp_path):  # noqa: F811
    c, d = env, tmp_path / "machine"
    d.mkdir()
    c.dir = d
    c.main.engine.connect = lambda vm, host: LocalWithFacts()
    c.main.engine.health_sleep = lambda s: None
    c.main.engine._client_or_none = lambda: None
    c.store = c.main.store
    text = {"type": "string", "default": ""}
    git = {"id": "git", "name": "Git", "inputs": {
        "email": text, "port": {"type": "int", "default": 80}, "url": text,
        "registry_url": text | {"label": "Registry"},
        "root_password": {"type": "secret"}, "mail_password": {"type": "secret"}, "api_key": {"type": "secret"}},
        "steps": [{"file": {"dest": f"{d}/git", "content": "{{ inputs.email }} {{ inputs.root_password }}",
                            "owner": d.owner(), "group": d.group(), "sensitive": True}}],
        "remove": [{"file": {"dest": f"{d}/git", "state": "absent"}}]}
    runner = {"id": "runner", "name": "Runner", "inputs": {"jobs": {"type": "int", "default": 1}},
              "steps": [{"file": {"dest": f"{d}/runner", "content": "{{ inputs.jobs }}", "owner": "", "group": ""}}],
              "remove": [{"file": {"dest": f"{d}/runner", "state": "absent"}}]}
    tool = {"id": "tool", "name": "Tool", "steps": [{"command": {"cmd": f"touch {d}/tool", "creates": f"{d}/tool"}}]}
    for m in (git, runner, tool):
        assert c.put(f"/api/modules/{m['id']}", json={"spec": m}).status_code == 200
    assert c.put("/api/app-sets/git", json={"yaml": SET}).status_code == 200
    assert c.put("/api/vms/web", json=machine("web", 5, modules=[])).status_code == 200
    return c


def has(c, *modules, name="web", **kw):
    """The machine gets these modules in its own list."""
    r = c.put(f"/api/vms/{name}", json=machine(name, 5, modules=list(modules), **kw))
    assert r.status_code == 200, r.text


def git(**inputs):
    return {"id": "git", "inputs": {"email": "me@example.org", "root_password": PW, **inputs}}


def preview(c, **kw):
    r = c.post("/api/apps/preview", json=APP | kw)
    assert r.status_code == 200, r.text
    return r.json()


def take(c, *drop, **kw):
    return c.post("/api/apps", json={"app": APP | kw, "take_over_modules": True, "drop_values": list(drop)})


def own(c, name="web"):
    return [m.key for m in c.store.get_machine(name).modules]


def test_the_module_moves_with_its_values_and_its_password(c):
    has(c, {"id": "tool"}, git())
    _job(c, "configure", "web")
    before = (c.dir / "git").read_text()
    assert before == f"me@example.org {PW}"

    p = preview(c)
    t = p["takes_over"]
    assert p["ok"] and t["modules"] == [{"module": "git", "machine": "web"}] and t["confirm"] == t["changes"] == []
    assert t["values"] == {"email": "me@example.org"} and p["app"]["values"] == {"email": "me@example.org"}
    assert t["secrets"] == [{"name": NEW, "module": "git", "input": "root_password", "state": "kept"}]
    assert PW not in str(p)
    r = c.post("/api/apps", json={"app": APP})
    assert r.status_code == 409 and "take_over_modules" in r.json()["detail"] and own(c) == ["tool", "git"]

    r = take(c)
    assert r.status_code == 201 and r.json()["taken_over"] == ["git"] and r.json()["added"] == [], r.text
    assert own(c) == ["tool"]  # what several use stays with the machine
    assert c.store.vault.get(NEW) == PW and not c.store.vault.exists(OLD)
    head = c.store.commit_detail(c.store.head())
    assert {f["path"] for f in head["files"]} == {"apps/code.yaml", "vms/web.yaml"}
    assert "with git of web" in head["subject"]
    assert PW not in (c.ws / "apps/code.yaml").read_text()
    assert "took over git" in str(c.get("/api/audit").json())
    assert (c.dir / "git").read_text() == before and not (c.dir / "runner").exists()  # nothing ran

    j = _job(c, "app-install", "code")
    assert j["status"] == "succeeded", j["log"]
    assert (c.dir / "git").read_text() == before and not [
        x for x in j["log"] if "· git ·" in x and "wrote" in x]  # the same settings, the same password
    assert (c.dir / "runner").read_text() == "2"
    assert all(a["state"] == "approved" for a in c.get("/api/secret-approvals").json() if a["place"] == "_app.code")


def test_the_machine_that_runs_it_is_suggested(c):
    assert c.put("/api/vms/other", json=machine("other", 6, modules=[])).status_code == 200
    c.store.save_survey({"other": {"asked": 1.0, "storage": [], "docker": None}})
    offers = lambda: c.post("/api/apps/offers", json={"set": "git"}).json()  # noqa: E731
    assert offers()["machine"] == "other"
    has(c, git())
    o = offers()
    assert o["machine"] == "web" and o["machines"][0]["runs"] and not o["machines"][1]["runs"]
    assert o["machines"][0]["notes"][0] == "Has git already, the app can take that over"


def test_a_value_the_app_does_not_know_needs_a_yes(c):
    has(c, git(registry_url="https://registry.lab", url="http://git.lab", api_key="an-api-key"), {"id": "runner"})
    t = preview(c)["takes_over"]
    rows = {x["name"]: x for x in t["changes"]}
    assert (rows["git/registry_url"]["old"], rows["git/registry_url"]["new"]) == ("https://registry.lab", "")
    assert rows["git/registry_url"]["label"] == "Registry"
    assert rows["git/api_key"]["secret"] and rows["git/api_key"]["old"] is None and "an-api-key" not in str(t)
    # a default nobody chose changes too: shown, no yes needed
    assert (rows["runner/jobs"]["old"], rows["runner/jobs"]["new"], rows["runner/jobs"]["confirm"]) == (1, 2, False)
    assert sorted(t["confirm"]) == ["git/api_key", "git/registry_url", "git/url"]
    r = take(c, "git/registry_url", "git/url")
    assert r.status_code == 409 and "git/api_key" in r.json()["detail"] and own(c) == ["git", "runner"]
    assert take(c, *t["confirm"]).status_code == 201 and own(c) == ["tool"]
    assert c.store.vault.get("inputs/web/git/api_key") == "an-api-key"  # a secret without a place is not thrown away


def test_an_answer_counts_more_than_what_the_machine_has(c):
    has(c, git(mail_password="the-old-mail-password"))
    p = preview(c, values={"email": "you@example.org", "mail_password": "another-password"})
    assert p["ok"] and p["app"]["values"]["email"] == "you@example.org" and p["takes_over"]["confirm"] == []
    assert {x["name"]: x["new"] for x in p["takes_over"]["changes"]} == {
        "git/email": "you@example.org", "git/mail_password": None}
    assert take(c, values={"mail_password": "another-password"}).status_code == 201
    assert c.store.vault.get("inputs/_app.code/mail_password") == "another-password"
    assert c.store.get_app("code").values == {"email": "me@example.org"}


def test_a_question_for_a_secret_gets_the_stored_one(c):
    has(c, git(mail_password="the-mail-password"))
    assert take(c).status_code == 201
    assert c.store.vault.get("inputs/_app.code/mail_password") == "the-mail-password"


def test_a_password_from_an_entry_of_the_store(c):
    for name, value in (("git/root", PW), ("git/mail", "mail-pass")):
        assert c.post("/api/secrets", json={"name": name, "value": value}).status_code == 200
    has(c, {"id": "git", "inputs": {"root_password": "vault:git/root", "mail_password": "vault:git/mail"}})
    p = preview(c)
    assert p["ok"] and p["takes_over"]["confirm"] == [] and PW not in str(p)
    assert take(c).status_code == 201
    assert c.store.vault.get(NEW) == PW and c.store.vault.exists("git/root")  # others may use it
    assert c.store.get_app("code").values["mail_password"] == "vault:git/mail"


def test_without_a_stored_password_a_new_one_is_said(c):
    has(c, {"id": "git", "inputs": {}})
    assert [(s["name"], s["state"]) for s in preview(c)["takes_over"]["secrets"]] == [(NEW, "new")]
    c.store.vault.put(NEW, "of-an-earlier-app", "password", "", "user:admin")
    assert [s["state"] for s in preview(c)["takes_over"]["secrets"]] == ["earlier"]
    has(c, git())
    p = preview(c)
    assert not p["ok"] and "an earlier app 'code'" in p["errors"][0] and PW not in str(p)
    assert take(c).status_code == 422 and c.store.vault.get(NEW) == "of-an-earlier-app" and own(c) == ["git"]


def test_only_the_machines_own_list_is_taken_over(c):
    # the baseline: the app's entry counts, as before, and nothing has to move
    everywhere = [{"id": "git", "inputs": {"email": "all@example.org"}}]
    assert c.put("/api/baseline", json={"modules": everywhere}).status_code == 200
    has(c, baseline=True)
    assert preview(c)["takes_over"] is None
    assert c.post("/api/apps", json={"app": APP}).status_code == 201
    assert [m.id for m in c.store.load_baseline().modules] == ["git"]
    # the module of another app stays with that one
    p = preview(c, id="two")
    assert not p["ok"] and p["takes_over"] is None and "(app code)" in p["errors"][0]
    assert take(c, id="two").status_code == 422
    # an app that exists takes nothing over: the machine's entry is a mistake somebody has to see
    has(c, git())
    assert preview(c)["takes_over"] is None


@pytest.mark.parametrize("broken", ["save_app", "save_vm"])
def test_a_failure_in_the_middle_leaves_everything_as_it_was(c, monkeypatch, broken):
    has(c, git())
    files = {p: p.read_bytes() for p in c.ws.rglob("*.yaml")}
    head, secrets = c.store.head(), {e["name"] for e in c.store.vault.list("inputs/")}
    approvals = c.get("/api/secret-approvals").json()
    real = getattr(c.store, broken)

    def fail(*a, **kw):
        real(*a, **kw)
        raise OSError("no space left on device")

    monkeypatch.setattr(c.store, broken, fail)
    assert take(c).status_code >= 400
    monkeypatch.undo()
    assert {p: p.read_bytes() for p in c.ws.rglob("*.yaml")} == files and c.store.head() == head
    assert {e["name"] for e in c.store.vault.list("inputs/")} == secrets and c.store.vault.get(OLD) == PW
    assert c.get("/api/secret-approvals").json() == approvals
    assert take(c).status_code == 201  # and it works afterwards


def test_a_physical_host(c):
    r = c.post("/api/hosts", json={"name": "box", "address": "10.0.0.9", "modules": [git()]})
    assert r.status_code == 201, r.text
    assert take(c, machine="box").status_code == 201 and own(c, "box") == ["tool"]
    assert c.store.vault.get(NEW) == PW and not c.store.vault.exists("inputs/box/git/root_password")


def test_who_may(c):
    has(c, git())
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    c.post("/api/users", json={"name": "vera", "password": "vera-password", "role": "viewer"})
    group(c, ["other"], "read", "run")
    c.post("/api/machine-groups/limit", json={"subject": "user:olga", "limited": True})
    with _login(c, "olga", "olga-password") as olga, _login(c, "vera", "vera-password") as vera:
        assert vera.post("/api/apps", json={"app": APP, "take_over_modules": True}).status_code == 403
        for r in (olga.post("/api/apps/preview", json=APP), take(olga)):
            assert r.status_code in (403, 404) and "example.org" not in r.text
        assert own(c) == ["git"]
        # the machine is theirs now, its stored password is not: nothing moves, nothing is told about it
        group(c, ["web"], "read", "run")
        p = olga.post("/api/apps/preview", json=APP).json()
        assert not p["ok"] and "root_password" in p["errors"][0] and PW not in str(p)
        assert take(olga).status_code == 422 and own(c) == ["git"] and not c.store.vault.exists(NEW)
        access = {"name": "Modules", "access": [{"subject": "user:olga", "level": "read"}]}
        assert c.put("/api/secret-envs/modules", json=access).status_code == 200
        assert take(olga).status_code == 201 and c.store.vault.get(NEW) == PW


def test_a_token_that_asks_before_deleting(c):
    """Nothing is deleted when an app takes a module over, so it does not wait for a person."""
    has(c, {"id": "git", "inputs": {"email": "me@example.org"}})
    token = c.post("/api/tokens", json={"name": "bot", "scope": "write", "approve_deletes": True}).json()["token"]
    r = c.post("/api/apps", json={"app": APP, "take_over_modules": True}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 201 and own(c) == ["tool"], r.text
