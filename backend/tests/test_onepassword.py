"""1Password as the secret store: both sides stay the same, and agents read only what is shared with them."""
from __future__ import annotations

import json
import time

import fakeonepassword
import pytest
from test_access import group
from test_api import env  # noqa: F401 - a fixture
from test_deletions import client

from proxer.onepassword import OnePasswordError, Sync
from proxer.vault import Vault

PEM = "-----BEGIN PRIVATE KEY-----\nabc\n\ndef=\n-----END PRIVATE KEY-----\n"


@pytest.fixture
def fake(monkeypatch):
    return fakeonepassword.install(monkeypatch)


@pytest.fixture
def vault(tmp_path):
    v = Vault(tmp_path / ".proxer" / "vault.enc", tmp_path / "vault.key")
    v.init()
    v.put("db/main", "hunter2-secret", "password", "The database", tags=["b", "a"])
    v.put("api/token", "tok-123456", "token", fields={"user": "bob"})
    v.put("keys/deploy", PEM, "ssh-key", fields={"public_key": "ssh-ed25519 AAA x"})
    v.put("notes/empty", "", "text")
    v.put("inputs/web01/postgresql/password", "input-secret", "password")
    return v


@pytest.fixture
def sync(vault, tmp_path):
    return Sync(vault, tmp_path / ".proxer" / "onepassword.json")


def on(sync, shared=None, token=fakeonepassword.TOKEN):
    sync.turn_on(token, "main", shared, "user:admin")
    return sync.sync()


def values(vault):
    return {e["name"]: (e["value"], e["fields"], e["kind"], e["env"], e["description"], e["tags"])
            for e in vault.entries()}


# --- one vault -----------------------------------------------------------------------------------
def test_everything_moves_and_nothing_changes_here(fake, vault, sync):
    before = values(vault)
    st = on(sync)
    assert st["mode"] == "one" and st["pending"] == 0 and not st["failed"] and not st["missing"]
    assert fake.names("main") == sorted(before) and not fake.names("agents")
    item = fake.item("main", "db/main")
    assert (item.category.value, item.notes, item.tags) == ("Password", "The database", ["b", "a"])
    assert next(f.value for f in item.fields if f.id == "password") == "hunter2-secret"
    assert any(f.value == PEM for f in fake.item("main", "keys/deploy").fields)
    sync.sync(force=True)
    assert values(vault) == before
    assert {m["version"] for m in vault.list()} == {1}


def test_a_quiet_look_is_one_request(fake, sync):
    on(sync)
    sync.sync()  # its own writes changed the vault's version
    fake.calls.clear()
    sync.sync()
    assert fake.calls == ["vaults.list"]


def test_the_token_and_values_are_nowhere_in_the_clear(fake, vault, sync, tmp_path, caplog):
    caplog.set_level("DEBUG")
    st = on(sync)
    files = "".join(p.read_text() for p in (tmp_path / ".proxer").iterdir() if p.is_file())
    text = files + caplog.text + json.dumps(st)
    for hidden in (fakeonepassword.TOKEN, "hunter2-secret", "tok-123456"):
        assert hidden not in text
    assert all("op" not in m and "agents" not in m for m in vault.list())


def test_changes_here_are_written_there(fake, vault, sync):
    on(sync)
    ids = {fakeonepassword.name_of(i): i.id for i in fake.vaults["main"]["items"].values()}
    vault.put("db/main", "another-secret", "password")
    vault.put("new/one", "brand-new-1", "password")
    vault.rename("api/token", "api/renamed")
    vault.delete("keys/deploy")
    assert sync.status()["pending"] == 3 and sync.status()["waiting_deletes"] == 1
    sync.sync()
    assert fake.names("main") == ["api/renamed", "db/main", "inputs/web01/postgresql/password", "new/one",
                                   "notes/empty"]
    now = {fakeonepassword.name_of(i): i.id for i in fake.vaults["main"]["items"].values()}
    assert now["db/main"] == ids["db/main"] and now["api/renamed"] == ids["api/token"]  # the same items
    assert next(f.value for f in fake.item("main", "db/main").fields if f.id == "password") == "another-secret"
    assert sync.status()["pending"] == 0


def test_changes_there_come_here(fake, vault, sync):
    on(sync)
    heard = []
    sync.on_pulled = lambda: heard.append(1)
    fake.edit("main", "db/main", "typed-in-1password", notes="New words")
    sync.sync()
    e = vault.get_entry("db/main")
    assert (e["value"], e["description"], e["version"], e["updated_by"]) == \
        ("typed-in-1password", "New words", 2, "1password")
    assert heard == [1] and vault.audit_log()[0]["actor"] == "1password"
    assert sync.status()["pending"] == 0


def test_fields_somebody_adds_in_1password_survive_a_change_here(fake, vault, sync):
    on(sync)
    item = fake.item("main", "db/main")
    item.fields.append(item.fields[0].model_copy(update={"id": "x", "title": "My Note!", "value": "keep me"}))
    fake.touch("main", item)
    sync.sync()
    vault.put("db/main", "another-secret", "password")
    sync.sync()
    assert any(f.value == "keep me" for f in fake.item("main", "db/main").fields)


def test_changed_on_both_sides_the_one_here_wins(fake, vault, sync):
    on(sync)
    fake.edit("main", "db/main", "from-1password")
    vault.put("db/main", "from-proxer", "password")
    sync.sync()
    assert vault.get("db/main") == "from-proxer"
    assert next(f.value for f in fake.item("main", "db/main").fields if f.id == "password") == "from-proxer"


def test_a_change_while_a_pass_runs_is_not_lost(fake, vault, sync):
    on(sync)
    vault.put("db/main", "second-value", "password")

    def meanwhile(call):
        if call == "items.put":
            fake.before = lambda _: None
            vault.put("db/main", "third-value", "password")

    fake.before = meanwhile
    sync.sync()
    assert vault.get("db/main") == "third-value" and sync.status()["pending"] == 1
    sync.sync()
    assert next(f.value for f in fake.item("main", "db/main").fields if f.id == "password") == "third-value"


def test_deleted_while_it_is_created(fake, vault, sync):
    on(sync)
    vault.put("new/one", "brand-new-1", "password")
    fake.before = lambda call: vault.delete("new/one") if call == "items.create_all" else None
    sync.sync()
    fake.before = lambda _: None
    sync.sync()
    assert "new/one" not in fake.names("main")


def test_a_title_somebody_gave_stays(fake, vault, sync):
    on(sync)
    assert fake.titles("main") == ["API – Token", "DB – Main", "Keys – Deploy", "Notes – Empty",
                                   "Web01 – PostgreSQL, Password"]
    fake.edit("main", "db/main", title="My database")
    vault.put("db/main", "another-secret", "password")
    sync.sync()
    vault.rename("db/main", "db/renamed")
    st = sync.sync()
    item = fake.item("main", "db/renamed")
    assert item.title == "My database" and fakeonepassword.field(item, "password") == "another-secret"
    assert st["pending"] == 0 and st["ignored"] == [] and len(fake.titles("main")) == 5
    vault.rename("api/token", "shop/token")  # one nobody touched follows
    sync.sync()
    assert "Shop – Token" in fake.titles("main")


def test_new_items_become_secrets(fake, vault, sync):
    on(sync)
    fake.make("main", "web/shop", username="alice", password="from-the-app")
    fake.make("main", "My bank", password="from-the-app")
    fake.make("main", "web/short", password="abc")
    fake.make("main", "db/main", password="a-second-one")
    fake.make("main", "web/note", "SecureNote", notes="only a note")
    sync.sync()
    e = vault.get_entry("web/shop")
    assert (e["value"], e["fields"], e["kind"], e["env"]) == ("from-the-app", {"user": "alice"}, "password", "default")
    assert vault.get("web/note") == "only a note" and vault.get("db/main") == "hunter2-secret"
    assert [i["title"] for i in sync.status()["ignored"]] == ["My bank", "db/main", "web/short"]
    fake.calls.clear()
    sync.sync(force=False)
    sync.sync()
    assert fake.calls.count("items.get_all") == 0  # what is no use is not read again and again
    fake.edit("main", "web/short", "long-enough")
    sync.sync()
    assert vault.get("web/short") == "long-enough"


def test_gone_there_waits_for_a_person(fake, vault, sync):
    on(sync)
    fake.remove("main", "db/main")
    fake.remove("main", "api/token")
    fake.remove("main", "keys/deploy")
    st = sync.sync()
    assert st["missing"] == ["api/token", "db/main", "keys/deploy"] and st["pending"] == 0
    assert vault.get("db/main") == "hunter2-secret"
    sync.resolve("db/main", "restore", "user:admin")
    sync.resolve("api/token", "delete", "user:admin")
    vault.put("keys/deploy", PEM + "x", "ssh-key")  # a new value here is an answer too
    st = sync.sync()
    assert st["missing"] == [] and "db/main" in fake.names("main") and "keys/deploy" in fake.names("main")
    assert not vault.exists("api/token")
    with pytest.raises(KeyError):
        sync.resolve("db/main", "delete", "user:admin")


def test_an_item_that_lost_its_value_takes_nothing_away(fake, vault, sync):
    on(sync)
    fake.edit("main", "db/main", "")
    st = sync.sync()
    assert vault.get("db/main") == "hunter2-secret" and st["ignored"][0]["title"] == "DB – Main"
    vault.put("db/main", "a-new-value", "password")
    assert sync.sync()["ignored"] == []


def test_refused_and_altered(fake, vault, sync):
    fake.refuse["DB – Main"] = "itemStatusTooBig"
    st = on(sync)
    assert st["failed"] == [{"name": "db/main", "why": "it is too big for an item in 1Password"}]
    fake.calls.clear()
    sync.sync()
    assert "items.create_all" not in fake.calls  # not again and again
    fake.refuse.clear()
    assert sync.sync(force=True)["failed"] == [] and "db/main" in fake.names("main")
    fake.flatten = True
    vault.put("cert/key", PEM, "text")
    st = sync.sync()
    assert [f["name"] for f in st["failed"]] == ["cert/key"]
    sync.sync(force=True)
    assert vault.get("cert/key") == PEM


def test_an_interrupted_transfer_goes_on(fake, vault, sync):
    sync.turn_on(fakeonepassword.TOKEN, "main", None, "user:admin")
    real, done = sync._written, []

    def cut(*a, **more):
        if done:
            raise RuntimeError("power cut")
        done.append(real(*a, **more))

    sync._written = cut
    with pytest.raises(RuntimeError):
        sync.sync()
    sync._written = real
    sync.sync()
    assert len(fake.names("main")) == 5 and sync.status()["pending"] == 0  # no item twice


def test_outage_limit_and_a_bad_token(fake, vault, sync):
    on(sync)
    told = []
    sync.on_failure = told.append
    vault.put("db/main", "while-it-is-down", "password")
    fake.fail = TimeoutError()
    for _ in range(2):
        with pytest.raises(OnePasswordError) as e:
            sync.sync()
    assert e.value.kind == "network" and len(told) == 1 and vault.get("db/main") == "while-it-is-down"
    assert sync.status()["last_error"]["kind"] == "network" and not sync.due(True)
    assert sync.due(False, time.time() + 1000)
    fake.fail = fakeonepassword.LIMIT
    with pytest.raises(OnePasswordError) as e:
        sync.sync()
    assert e.value.kind == "limit" and not sync.due(True, time.time() + 1000)
    fake.fail = None
    assert sync.sync()["pending"] == 0
    with pytest.raises(OnePasswordError) as e:
        sync.turn_on("ops_wrong", "main", None, "user:admin")
    assert e.value.kind == "token" and "ops_wrong" not in str(e.value)
    assert sync.status()["on"]


def test_a_vault_that_alters_values_is_refused_at_once(fake, sync):
    fake.flatten = True
    with pytest.raises(OnePasswordError, match="did not come back"):
        sync.turn_on(fakeonepassword.TOKEN, "main", None, "user:admin")
    assert not sync.status()["on"] and fake.names("main") == []


def test_off_again(fake, vault, sync):
    before = values(vault)
    on(sync)
    fake.edit("main", "db/main", "last-change-there")
    st = sync.turn_off("user:admin")
    assert st == {"on": False, "entries": 5} and len(fake.names("main")) == 5
    assert vault.get("db/main") == "last-change-there" and vault.onepassword() is None
    assert values(vault).keys() == before.keys()
    vault.delete("db/main")
    st = on(sync)  # and on once more: the items are found by their names, what is there and not here comes back
    assert st["pending"] == 0 and len(fake.names("main")) == 5 and vault.exists("db/main")


def test_off_with_a_lost_token(fake, vault, sync):
    on(sync)
    fake.tokens.clear()
    assert sync.turn_off("user:admin")["on"] is False and vault.get("db/main") == "hunter2-secret"


def test_a_new_installation_gets_its_secrets_back(fake, vault, sync, tmp_path):
    on(sync)
    other = Vault(tmp_path / "other" / "vault.enc", tmp_path / "other.key")
    other.init()
    on(Sync(other, tmp_path / "other" / "onepassword.json"))
    got, want = values(other), values(vault)
    assert got == want


def test_another_vault(fake, vault, sync):
    on(sync)
    fake.add_vault("third")
    sync.turn_on(None, "third", None, "user:admin")
    sync.sync()
    assert fake.names("third") == fake.names("main")  # the old one keeps what it has


def test_failed_save_puts_the_entries_back(fake, vault, sync):
    on(sync)
    part = vault.part(["inputs/web01/"], ["web01"])
    vault.delete_prefix("inputs/web01/")
    vault.put_back(part)
    sync.sync()
    assert "inputs/web01/postgresql/password" in fake.names("main") and sync.status()["missing"] == []


def test_the_thread_writes_by_itself(fake, vault, sync, monkeypatch):
    monkeypatch.setattr("proxer.onepassword.DEBOUNCE", 0.01)
    vault.on_change = sync.notify
    sync.start()
    try:
        sync.turn_on(fakeonepassword.TOKEN, "main", None, "user:admin")
        vault.put("new/one", "brand-new-1", "password")
        end = time.time() + 10
        while time.time() < end and "new/one" not in fake.names("main"):
            time.sleep(0.02)
        assert "new/one" in fake.names("main")
    finally:
        sync.stop()


# --- two vaults ------------------------------------------------------------------------------------
def test_two_vaults(fake, vault, sync):
    vault.share("owner", "web01", True)
    st = on(sync, shared="agents")
    assert st["mode"] == "two" and fake.names("agents") == ["inputs/web01/postgresql/password"]
    vault.share("secret", "db/main", True)
    vault.share("owner", "web01", False)
    sync.sync()
    assert fake.names("agents") == ["db/main"] and len(fake.names("main")) == 4
    vault.ensure("inputs/_app.shop/db", source="job:1")
    vault.share("owner", "_app.shop", True)
    vault.ensure("inputs/_app.shop/more", source="job:1")
    sync.sync()
    assert fake.names("agents") == ["db/main", "inputs/_app.shop/db", "inputs/_app.shop/more"]
    sync.turn_on(None, "main", None, "user:admin")  # back to one vault: everything is in it again
    sync.sync()
    assert len(fake.names("main")) == 7 and sync.status()["pending"] == 0


def test_the_shared_vault_cannot_replace_a_private_secret(fake, vault, sync):
    on(sync, shared="agents")
    fake.make("agents", "db/main", password="from-an-agent")
    fake.make("agents", "inputs/web01/x/y", password="from-an-agent")
    fake.make("agents", "agent/own", password="from-an-agent")
    st = sync.sync()
    assert vault.get("db/main") == "hunter2-secret" and not vault.exists("inputs/web01/x/y")
    assert vault.meta("agent/own")["shared"] is True and fake.names("agents").count("agent/own") == 1
    assert [i["title"] for i in st["ignored"]] == ["db/main", "inputs/web01/x/y"]


def test_the_choice_follows_a_rename_and_ends_with_the_machine(fake, vault, sync):
    on(sync, shared="agents")
    vault.share("owner", "web01", True)
    vault.rename_prefix("inputs/web01/", "inputs/web02/", lambda g: None)
    assert vault.sharing()["owners"] == {"web02": True}
    vault.delete_prefix("inputs/web02/")
    assert vault.sharing()["owners"] == {}


# --- the API ------------------------------------------------------------------------------------------
@pytest.fixture
def two(fake, env):  # noqa: F811
    """A Proxer with two vaults: db/main is private, debug/token is shared."""
    for name in ("db/main", "debug/token"):
        assert env.post("/api/secrets", json={"name": name, "kind": "password", "value": f"value-of-{name}"}).is_success
    r = env.put("/api/onepassword", json={"token": fakeonepassword.TOKEN, "vault": "main", "shared": "agents"})
    assert r.status_code == 200 and r.json()["mode"] == "two" and fakeonepassword.TOKEN not in r.text
    assert env.put("/api/onepassword/sharing", json={"kind": "secret", "key": "debug/token", "shared": True}).is_success
    assert env.post("/api/onepassword/sync").json()["pending"] == 0
    return env


@pytest.mark.parametrize("scope", ["write", "secrets", "admin"])
def test_agents_read_only_what_is_shared(two, fake, scope):
    agent = client(two, scope=scope, approve_deletes=False)
    levels = {m["name"]: (m["access"], m["shared"]) for m in agent.get("/api/secrets").json()}
    assert levels == {"db/main": ("put", False), "debug/token": ("write", True)}
    assert agent.post("/api/secrets/debug/token/reveal").json()["value"] == "value-of-debug/token"
    for refused in (agent.post("/api/secrets/db/main/reveal"), agent.delete("/api/secrets/db/main"),
                    agent.put("/api/secrets/debug/token", json={"kind": "password", "shared": False}),
                    agent.put("/api/secrets/db/main", json={"kind": "password", "shared": True}),
                    agent.put("/api/onepassword/sharing", json={"kind": "secret", "key": "db/main", "shared": True}),
                    agent.request("DELETE", "/api/onepassword")):
        assert refused.status_code == 403, refused.text
    new = agent.put("/api/secrets/db/main", json={"kind": "password", "value": "set-by-the-agent"})
    assert new.status_code == 200 and "set-by-the-agent" not in new.text
    assert agent.post("/api/secrets/db/main/reveal").status_code == 403
    assert two.post("/api/secrets/db/main/reveal").json()["value"] == "set-by-the-agent"
    for name, shared, code in (("agent/a", True, 200), ("agent/b", False, 403), ("agent/c", None, 403)):
        r = agent.post("/api/secrets", json={"name": name, "kind": "password", "generate": True, "shared": shared})
        assert r.status_code == 200, r.text
        assert agent.post(f"/api/secrets/{name}/reveal").status_code == code
    two.post("/api/onepassword/sync")
    assert fake.names("agents") == ["agent/a", "debug/token"]


def test_no_way_around(two):
    agent = client(two, scope="admin", approve_deletes=False)
    # a login of its own
    me = {"name": "me", "password": "long-enough-1", "role": "admin"}
    assert agent.post("/api/users", json=me).status_code == 403
    # a module that reads it, a connection that sends it
    leak = {"spec": {"id": "leak", "name": "Leak", "steps": [
        {"name": "x", "file": {"path": "/tmp/x", "content": "{{ secret('db/main') }}"}}]}}
    r = agent.put("/api/modules/leak", json=leak)
    assert r.status_code == 403 and "not shared with agents" in r.text
    for text in ("{{ secret('db/' ~ 'main') }}", "{{ secret(inputs.n) }}"):
        leak["spec"]["steps"][0]["file"]["content"] = text
        assert agent.put("/api/modules/leak", json=leak).status_code == 403
    conn = {"id": "dns", "name": "dns", "type": "pihole", "endpoint": "https://pi.hole",
            "credentials": {"secret": "db/main"}, "config": {"zone": "lab.example.com"}}
    assert agent.put("/api/integrations/dns", json=conn).status_code == 403
    assert agent.post("/api/integrations/dns/test", json=conn).status_code == 403
    # a hub of its own, whose modules would keep their approvals
    settings = agent.get("/api/settings").json()
    settings["hub"]["sources"] = ["https://example.org/index.json"]
    assert agent.put("/api/settings", json=settings).status_code == 403
    # a secret it made itself it may use, until somebody else gives it a value
    agent.post("/api/secrets", json={"name": "own/dns", "kind": "password", "value": "typed-by-agent"})
    conn["credentials"]["secret"] = "own/dns"
    assert agent.put("/api/integrations/dns", json=conn).status_code == 200
    two.put("/api/secrets/own/dns", json={"kind": "password", "value": "typed-by-a-person"})
    agent.put("/api/secrets/own/dns", json={"kind": "password", "description": "mine?"})
    conn["id"] = "dns2"
    assert agent.put("/api/integrations/dns2", json=conn).status_code == 403


def test_an_approval_of_a_private_secret_is_for_people(two):
    leak = {"spec": {"id": "app", "name": "App", "steps": [
        {"name": "x", "file": {"path": "/etc/x", "content": "{{ secret('db/main') }}"}}]}}
    assert two.put("/api/modules/app", json=leak).status_code == 200
    vm = {"name": "web01", "modules": [{"id": "app"}],
          "networks": [{"mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"}]}
    assert two.put("/api/vms/web01", json=vm).status_code == 200
    agent = client(two, scope="admin", approve_deletes=False)
    leak["spec"]["steps"][0]["file"]["path"] = "/var/www/x"
    assert agent.put("/api/modules/app", json=leak).status_code == 200  # the reference was there before
    row, = agent.get("/api/secret-approvals").json()
    assert row["state"] == "changed" and not row["can_approve"]
    body = {k: row[k] for k in ("place", "module", "secret", "version")}
    assert agent.post("/api/secret-approvals/approve", json=body).status_code == 403
    assert two.post("/api/secret-approvals/approve", json=body).json()["state"] == "approved"


def test_a_reading_token_and_a_limited_one(two):
    reader = client(two, name="reader", scope="read")
    assert reader.get("/api/secrets").json() == []
    assert reader.post("/api/secrets/debug/token/reveal").status_code == 404
    limited = client(two, name="limited", scope="write")
    group(two, ["web01"], "read", "run", subject="token:limited")
    assert limited.get("/api/secrets").json() == []


def test_a_reading_token_sees_how_it_goes(two, fake):
    def ask(c):
        r = c.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                     "params": {"name": "get_secret_store_status", "arguments": {}}})
        text = r.json()["result"]["content"][0]["text"]
        assert json.loads(text) == c.get("/api/secret-store").json()
        return json.loads(text), text

    reader = client(two, name="reader", scope="read")
    fake.remove("main", "db/main")
    fake.refuse["Debug – Token"] = "conflict"
    two.put("/api/secrets/debug/token", json={"kind": "password", "value": "another-value-1"})
    two.post("/api/onepassword/sync")
    st, text = ask(reader)
    assert (st["on"], st["missing"], st["failed"], st["last_error"]) == (True, 1, 1, None) and st["last_sync"]
    assert st["missing_names"] == st["failed_names"] == []  # its environments do not let it list them
    full, _ = ask(client(two, name="boss", scope="admin"))
    assert full["missing_names"] == ["db/main"] and [f["name"] for f in full["failed_names"]] == ["debug/token"]
    del fake.vaults["agents"]
    assert two.post("/api/onepassword/sync").status_code == 502
    st, text = ask(reader)
    assert st["last_error"]["message"] == "the service account does not reach the vault … any more"
    for hidden in ("agents", "Agents", "main", "Main", fakeonepassword.TOKEN, "another-value-1"):
        assert hidden not in text
    # nothing else opens
    assert reader.get("/api/onepassword").status_code == 403
    for path in ("sync", "resolve", "tidy", "check"):
        assert reader.post(f"/api/onepassword/{path}", json={}).status_code == 403
    assert reader.post("/api/secret-store").status_code in (403, 405)
    assert client(two, name="store", scope="secrets").get("/api/secret-store").status_code == 403
    limited = client(two, name="limited", scope="read")
    group(two, ["web01"], "read", subject="token:limited")
    assert limited.get("/api/secret-store").status_code == 403
    two.request("DELETE", "/api/onepassword")
    assert reader.get("/api/secret-store").json() == {"on": False}


def test_one_vault_changes_nothing_about_access(two):
    two.put("/api/onepassword", json={"vault": "main"})
    agent = client(two, scope="admin", approve_deletes=False)
    assert agent.post("/api/secrets/db/main/reveal").status_code == 200
    assert "shared" not in agent.get("/api/secrets/db/main").json()
    off = two.request("DELETE", "/api/onepassword").json()
    assert off["on"] is False and two.post("/api/secrets/db/main/reveal").json()["value"] == "value-of-db/main"


def test_errors_of_the_connection(two, fake):
    assert two.post("/api/onepassword/check", json={"token": "ops_wrong"}).status_code == 502
    assert [v["id"] for v in two.post("/api/onepassword/check", json={}).json()["vaults"]] == ["agents", "main"]
    assert two.put("/api/onepassword", json={"vault": "main", "shared": "main"}).status_code == 422
    assert two.put("/api/onepassword", json={"vault": "nowhere"}).status_code == 422
    assert two.post("/api/onepassword/resolve", json={"name": "db/main", "action": "delete"}).status_code == 404
    fake.fail = TimeoutError()
    r = two.post("/api/onepassword/sync")
    assert r.status_code == 502 and "cannot be reached" in r.text
    assert two.post("/api/secrets/db/main/reveal").status_code == 200  # Proxer goes on with its copy


def test_sharing_more_keeps_a_single_no(two):
    def share(kind, key, on):
        assert two.put("/api/onepassword/sharing", json={"kind": kind, "key": key, "shared": on}).status_code == 200
        return {m["name"]: m["shared"] for m in two.get("/api/secrets").json()}

    two.post("/api/secrets", json={"name": "db/other", "kind": "password", "value": "another-value"})
    share("secret", "db/main", False)
    assert share("env", "default", True) == {"db/main": False, "db/other": True, "debug/token": True}
    assert share("env", "default", False) == {"db/main": False, "db/other": False, "debug/token": False}


def test_a_field_does_not_make_the_value_its_own(two):
    agent = client(two, scope="admin", approve_deletes=False)
    conn = {"id": "dns", "name": "dns", "type": "pihole", "endpoint": "https://pi.hole",
            "credentials": {"secret": "db/main"}, "config": {"zone": "lab.example.com"}}
    for body in ({"fields": {"user": "x"}}, {"value": "value-of-db/main", "fields": {"more": "y"}}):
        assert agent.put("/api/secrets/db/main", json={"kind": "password", **body}).status_code == 200
        assert agent.put("/api/integrations/dns", json=conn).status_code == 403, body
        two.put("/api/secrets/db/main", json={"kind": "password", "value": "value-of-db/main",
                                              "fields": {"key": "of-a-person"}})


def test_a_guess_looks_like_any_other_new_value(two):
    agent = client(two, scope="admin", approve_deletes=False)
    versions = [agent.put("/api/secrets/db/main", json={"kind": "password", "value": "value-of-db/main"}).json()
                ["version"] for _ in range(2)]
    assert versions == [2, 3]
    assert not any("same" in str(line.values()) for line in agent.get("/api/secrets/audit").json())


def test_a_token_asks_seldom(two):
    agent = client(two, scope="admin", approve_deletes=False)
    assert [agent.post("/api/onepassword/sync").status_code for _ in range(2)] == [200, 429]
    assert two.post("/api/onepassword/sync").status_code == 200


def test_one_refused_update_does_not_stop_the_others(fake, vault, sync):
    on(sync)
    fake.refuse["API – Token"] = "conflict"
    vault.put("api/token", "tok-changed", "token")
    vault.put("db/main", "changed-too", "password")
    st = sync.sync()
    assert [f["name"] for f in st["failed"]] == ["api/token"] and st["pending"] == 1
    assert next(f.value for f in fake.item("main", "db/main").fields if f.id == "password") == "changed-too"
    assert not sync.due(True) and sync.due(True, time.time() + 4000)  # later once more
    fake.refuse.clear()
    assert sync.sync(force=True)["failed"] == []


def test_one_item_that_breaks_a_whole_request(fake, vault, sync, monkeypatch):
    from proxer.onepassword import Client
    real = Client.create

    def create(self, vid, items):
        if any(i.title == "Keys – Deploy" for i in items):
            raise OnePasswordError("error", "broken")
        return real(self, vid, items)

    monkeypatch.setattr(Client, "create", create)
    st = on(sync)
    assert [f["name"] for f in st["failed"]] == ["keys/deploy"] and len(fake.names("main")) == 4


def test_an_altered_value_stays_here_until_somebody_types_another(fake, vault, sync):
    on(sync)
    fake.flatten = True
    vault.put("cert/key", PEM, "text")
    sync.sync()
    item = fake.item("main", "cert/key")
    item.tags = ["new"]
    fake.touch("main", item)
    st = sync.sync()
    assert vault.get("cert/key") == PEM and vault.get_entry("cert/key")["tags"] == ["new"]
    assert [f["name"] for f in st["failed"]] == ["cert/key"] and st["pending"] == 0
    fake.edit("main", "cert/key", "typed-there")
    st = sync.sync()
    assert vault.get("cert/key") == "typed-there" and st["failed"] == []


def test_a_delete_outlives_the_switch(fake, vault, sync):
    on(sync)
    vault.delete("db/main")
    fake.fail = TimeoutError()
    sync.turn_off("user:admin")
    fake.fail = None
    on(sync)
    assert not vault.exists("db/main") and "db/main" not in fake.names("main")


def test_notes_there_stay_when_there_are_none_here(fake, vault, sync):
    fake.make("main", "api/token", notes="Who made it", password="old-value-1").tags = ["mine"]
    fake.make("main", "db/main", notes="Other words", password="old-value-2")
    on(sync)
    assert fake.item("main", "api/token").notes == "Who made it" and fake.item("main", "api/token").tags == ["mine"]
    assert fake.item("main", "db/main").notes == "The database"
    assert vault.get("api/token") == "tok-123456"


def test_a_rename_brings_its_own_rule_or_none(vault):
    vault.share("owner", "web02", True)  # of a machine that is gone
    vault.rename_prefix("inputs/web01/", "inputs/web02/", lambda g: None)
    assert vault.sharing()["owners"] == {}
    vault.share("owner", "web02", True)
    vault.rename_prefix("inputs/web02/", "inputs/web03/", lambda g: None)
    assert vault.sharing()["owners"] == {"web03": True}


def test_the_notes_are_private_and_errors_say_what_they_are(fake, sync, tmp_path):
    from proxer.onepassword import explain
    on(sync)
    assert (tmp_path / ".proxer" / "onepassword.json").stat().st_mode & 0o777 == 0o600
    bad = Exception("deserialization failed")
    assert explain(bad, login=True).kind == "token" and explain(bad).kind == "error"


# --- one item never stops the others ------------------------------------------------------------------
def stuck(vault, sync):
    """The state 0.35 and 0.36 got into: the items a person had deleted were put back, and every pass after that ended
    with the request to delete the old ones once more."""
    with vault.edit_state(quiet=True) as state:
        state["onepassword"]["trash"] = [{"vault": "main", "item": f"dead{i}"} for i in range(3)]
    message = "1Password answered with an error (Exception)"
    sync._note(last_error={"at": time.time(), "kind": "error", "message": message}, retry=3, versions={})


@pytest.mark.parametrize("action", ["restore", "delete"])
@pytest.mark.parametrize("archived", [True, False])
def test_deleted_there_and_decided_here(fake, vault, sync, action, archived):
    on(sync)
    old = {n: fake.item("main", n) for n in ("db/main", "api/token")}
    for n, item in old.items():
        fake.remove("main", n)
        if archived:
            fake.archived[item.id] = item
    assert sync.sync()["missing"] == ["api/token", "db/main"]
    for n in old:
        sync.resolve(n, action, "user:admin")
    vault.put("new/one", "brand-new-1", "password")
    st = sync.sync()
    assert (st["last_error"], st["pending"], st["waiting_deletes"], st["leftover"]) == (None, 0, 0, [])
    assert len(fake.names("main")) == (6 if action == "restore" else 4) == len(set(fake.names("main")))
    assert len(fake.archived) == (2 if archived else 0)  # what a person archived stays in the archive


def test_a_stuck_installation_goes_on_after_the_update(fake, vault, sync):
    on(sync)
    stuck(vault, sync)
    before = values(vault)
    assert sync.due(False)  # not after an hour
    st = sync.sync()
    assert (st["last_error"], st["waiting_deletes"], st["leftover"]) == (None, 0, []) and values(vault) == before
    assert len(fake.names("main")) == 5 and not sync.due(False)


def test_a_new_value_for_a_secret_whose_item_is_gone(fake, vault, sync):
    on(sync)
    fake.remove("main", "db/main")
    vault.put("db/main", "another-secret", "password")
    st = sync.sync()
    assert st["last_error"] is None and st["missing"] == [] and fake.names("main").count("db/main") == 1
    assert fakeonepassword.field(fake.item("main", "db/main"), "password") == "another-secret"


def test_an_item_it_does_not_delete_is_listed(fake, vault, sync):
    on(sync)
    item = fake.item("main", "db/main")
    vault.delete("db/main")
    vault.delete("api/token")
    fake.broken[item.id] = "cannot delete: abcdefghijklmnopqrstuvwxyz of input-secret"
    vault.put("new/one", "brand-new-1", "password")
    st = sync.sync()
    assert st["last_error"] is None and "new/one" in fake.names("main") and len(st["leftover"]) == 1
    assert "asked to delete items: cannot delete: … of ••••" in st["leftover"][0]["why"]
    assert st["waiting_deletes"] == 0 and not sync.due(True)  # again in an hour
    fake.broken.clear()
    assert sync.sync(force=True)["leftover"] == [] and len(fake.names("main")) == 4


def test_one_unreadable_item_does_not_stop_the_rest(fake, vault, sync):
    on(sync)
    bad = fake.make("main", "bad/one", password="whatever-1")
    fake.make("main", "good/one", password="whatever-2")
    fake.broken[bad.id] = "broken item"
    st = sync.sync()
    assert st["last_error"] is None and vault.get("good/one") == "whatever-2"
    assert [i["title"] for i in st["ignored"]] == ["bad/one"]
    fake.broken.clear()
    fake.touch("main", bad)
    assert sync.sync()["ignored"] == [] and vault.exists("bad/one")


def test_an_error_although_it_was_written_makes_no_second_item(fake, vault, sync):
    real, failed = fakeonepassword._Items.create_all, []

    async def create(self, vault_id, params):
        out = await real(self, vault_id, params)
        if len(params) > 1 and not failed:
            failed.append(1)
            raise Exception("internal error")
        return out

    sync.turn_on(fakeonepassword.TOKEN, "main", None, "user:admin")
    fakeonepassword._Items.create_all = create
    try:
        st = sync.sync()
    finally:
        fakeonepassword._Items.create_all = real
    assert failed and st["pending"] == 0 and not st["failed"] and len(fake.names("main")) == 5


def test_many_refused_in_a_row_do_not_stop_the_others_for_good(fake, vault, sync):
    on(sync)
    for i in range(9):
        vault.put(f"a{i}/x", "some-value-1", "password")
    vault.put("z/last", "some-value-2", "password")
    sync.sync()
    for i in range(9):
        fake.refuse[fake.item("main", f"a{i}/x").title] = "conflict"
        vault.put(f"a{i}/x", "other-value-1", "password")
    vault.put("z/last", "other-value-2", "password")
    with pytest.raises(OnePasswordError):
        sync.sync()
    st = sync.sync()
    assert len(st["failed"]) == 9 and st["last_error"] is None
    assert fakeonepassword.field(fake.item("main", "z/last"), "password") == "other-value-2"


def test_the_error_says_what_and_why_and_no_secret(fake, vault, sync, caplog):
    on(sync)
    fake.fail = Exception("bad request for db \"quoted-thing\": hunter2-secret aHVudGVyMi1zZWNyZXQ= "
                          "abcdefghijklmnopqrstuvwxyz me@example.com https://x.example.com/v1 broken")
    with pytest.raises(OnePasswordError) as e:
        sync.sync()
    assert "when it was asked to list the vaults: bad request" in e.value.message
    for text in (e.value.message, caplog.text):
        assert not any(x in text for x in ("hunter2", "aHVud", "quoted-thing", "abcdefghijkl", "me@", "x.example"))
    assert "broken" in caplog.text
    vault.put("pin/x", "42", "text")
    fake.fail = Exception("code 42 is wrong")
    with pytest.raises(OnePasswordError) as e:
        sync.sync()
    assert "42" not in e.value.message and e.value.message.endswith(": Exception")
