"""What a secret looks like in 1Password (title, type, user name, address), and how older items are changed."""
from __future__ import annotations

import pytest
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from fakeonepassword import field, name_of
from onepassword.types import ItemCategory, ItemCreateParams, ItemField, ItemFieldType, ItemSection
from test_api import env  # noqa: F401 - a fixture
from test_onepassword import fake, on, sync, vault  # noqa: F401 - fixtures

from proxer.models import VM, App, Baseline, Certificate, Host, Integration, JobDef
from proxer.onepassword import OnePasswordError, digest
from proxer.onepassword_looks import Look, Looks, by_name, openssh, same_key, ssh_key
from proxer.vault import generate_ssh_key

OLD_TYPES = {"password": ItemCategory.PASSWORD, "token": ItemCategory.APICREDENTIALS}


@pytest.fixture
def store(tmp_path, monkeypatch):
    from proxer import config
    from proxer.store import Store
    monkeypatch.setattr(config, "VAULT_KEY_FILE", tmp_path / "vault.key")
    st = Store(tmp_path / "ws")
    st.init()
    return st


def looks(store, *names, kind="password", **more):
    found = Looks(store)({n: {"name": n, "kind": kind, "value": "x", "fields": {}, **more} for n in names})
    return found[names[0]] if len(names) == 1 else [found[n] for n in names]


# --- titles, types and fields ----------------------------------------------------------------------------
def connection(store, cid, type_, secret, username=None, name="", endpoint="https://x.example.com:8443", **config):
    store.save_integration(Integration(id=cid, type=type_, name=name, endpoint=endpoint, config=config,
                                       credentials={"secret": secret, "username": username}))


def test_connections(store):
    connection(store, "npm", "npm", "web/one", "admin@example.com")
    connection(store, "nas", "truenas", "nas/one", "proxer", name="Big NAS")
    connection(store, "pbs", "pbs", "pbs/one", "proxer@pbs", datastore="main")
    connection(store, "pbs2", "pbs", "pbs/two", "proxer@pbs!proxer", datastore="main")
    assert looks(store, "web/one") == Look("Nginx Proxy Manager – Proxer access", "Login",
                                           {"username": "admin@example.com"}, "https://x.example.com:8443")
    assert looks(store, "nas/one") == Look("Big NAS – Proxer API token", "ApiCredentials",
                                           {"username": "proxer", "hostname": "x.example.com"})
    assert looks(store, "pbs/one").category == "Login"  # a password, or a token: the user name says which
    assert looks(store, "pbs/two").category == "ApiCredentials"


def test_two_of_a_kind_are_told_apart(store):
    connection(store, "dns-a", "technitium", "dns/a", zone="a.example.com")
    connection(store, "dns-b", "technitium", "dns/b", zone="b.example.com")
    assert [x.title for x in looks(store, "dns/a", "dns/b")] == [
        "Technitium DNS Server – Proxer API token (dns-a)", "Technitium DNS Server – Proxer API token (dns-b)"]
    a, b = looks(store, "my/thing", "my_/thing")
    assert a.title != b.title


def test_inputs_of_modules(store):
    store.save_vm(VM(name="db01", networks=[{"mode": "static", "address": "192.0.2.5/24", "gateway": "192.0.2.1"}],
                         modules=[{"id": "postgresql", "inputs": {"db_name": "shop", "db_user": "seller",
                                                                  "db_password": "secret-123"}},
                                  {"id": "grafana", "inputs": {"admin_password": "secret-123"}}]))
    store.save_baseline(Baseline(modules=[{"id": "grafana", "inputs": {"admin_password": "secret-456"}}]))
    assert looks(store, "inputs/db01/postgresql/db_password") == Look(
        "PostgreSQL (db01) – Password", "Database",
        {"username": "seller", "hostname": "192.0.2.5", "port": "5432", "database": "shop"})
    mine = looks(store, "inputs/db01/grafana/admin_password")
    assert mine.title.startswith("Grafana (db01) – ") and (mine.category, mine.fields) == \
        ("Login", {"username": "admin"})
    assert looks(store, "inputs/_baseline/grafana/admin_password").title.startswith("Grafana (baseline) – ")


def test_what_is_not_known_stays_neutral(store):
    assert looks(store, "shop/webhook-secret") == Look("Shop – Webhook secret", "Password")
    assert looks(store, "shop/gitlab-token") == Look("Shop – GitLab token", "ApiCredentials")
    assert looks(store, "certs/x", kind="certificate").category == "SecureNote"
    assert looks(store, "hook", kind="url") == Look("Hook", "SecureNote")
    assert looks(store, "inputs/gone01/thing/key") == Look("Gone01 – Thing, Key", "Password")
    # a user name in the entry itself
    assert looks(store, "shop/admin", fields={"user": "bob"}) == Look("Shop – Admin", "Login", {"username": "bob"})


def test_places_that_disagree_say_nothing(store):
    connection(store, "one", "npm", "web/one", "a@example.com")
    connection(store, "two", "npm", "web/one", "b@example.com")
    look = looks(store, "web/one")
    assert look.category == "Login" and look.fields == {} and look.website == "https://x.example.com:8443"


def test_a_name_somebody_chose_stays_the_title_when_a_module_uses_it(store):
    store.save_vm(VM(name="web01", modules=[{"id": "grafana", "inputs": {"admin_user": "boss", "admin_password":
                                                                             "vault:team/graphs"}}]))
    assert looks(store, "team/graphs") == Look("Team – Graphs", "Login", {"username": "boss"})


def test_certificates_and_channels(store):
    store.save_certificate(Certificate(id="lab", domains=["lab.example.com"], email="a@example.com",
                                       dns="cf"))
    settings = store.load_settings().model_dump(mode="json")
    settings["notifications"] = [
        {"type": "smtp", "name": "Mail", "host": "mail.example.com", "username": "proxer", "secret": "mail/one",
         "sender": "a@example.com", "to": ["b@example.com"], "events": []},
        {"type": "telegram", "name": "Phone", "secret": "bot/one", "chat_id": "12", "events": []}]
    store.save_settings(type(store.load_settings())(**settings))
    assert looks(store, "certs/lab", kind="certificate").title == "lab.example.com – Certificate"
    assert looks(store, "mail/one") == Look("Mail – Mail login", "Login", {"username": "proxer"})
    assert looks(store, "bot/one").category == "ApiCredentials"


def test_apps(store):
    store.save_host(Host(name="srv", address="192.0.2.7"))
    store.save_set("docs", "1.0.0", """
id: docs
name: Docs
version: 1.0.0
ask:
  admin_user: {type: string, default: admin}
  api_token: {type: secret, label: Token of the API}
publish: {port: 8000}
needs: {database: {engine: postgresql, options: [bundled, new]}}
secrets: {admin_password: {}, secret_key: {}, root_password: {}}
modules: [{id: compose-app, inputs: {compose: "x: {{ secrets.admin_password }}"}}]
""", {})
    store.save_app(App(id="docs", set="docs", version="1.0.0", machine="srv"))
    got = looks(store, *(f"inputs/_app.docs/{k}" for k in (
        "admin_password", "api_token", "secret_key", "database_password", "root_password")))
    assert got == [
        Look("Docs – Admin password", "Login", {"username": "admin"}, "http://192.0.2.7:8000"),
        Look("Docs – Token of the API", "ApiCredentials"),
        Look("Docs – Secret key", "Password"),
        Look("Docs – Database password", "Database", {"username": "docs", "database": "docs"}),
        Look("Docs – Root password", "Login", {"username": "root"}, "http://192.0.2.7:8000")]


def test_a_broken_workspace_is_no_reason_to_stop(store, monkeypatch):
    monkeypatch.setattr(store, "list_integrations", lambda: 1 / 0)
    assert looks(store, "db/main").title == "DB – Main"


def test_jobs(store):
    store.save_jobdef(JobDef(id="nightly", name="Nightly", stages=[{"name": "s", "steps": [
        {"name": "x", "action": "configure", "modules": [
            {"id": "grafana", "inputs": {"admin_password": "secret-1"}}]}]}]))
    assert looks(store, "inputs/_job.nightly/grafana/admin_password").title.startswith("Grafana (job nightly) – ")


# --- items in the vault -------------------------------------------------------------------------------------
def test_an_ssh_key_is_one_there(fake, vault, sync):  # noqa: F811
    key, public = generate_ssh_key("deploy")
    vault.put("keys/real", key, "ssh-key", fields={"public_key": public})
    curve = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        ser.Encoding.PEM, ser.PrivateFormat.OpenSSH, ser.NoEncryption()).decode()
    vault.put("keys/curve", curve, "ssh-key")
    on(sync)
    item = fake.item("main", "keys/real")
    assert item.category.value == "SshKey" and field(item, "private_key") != key  # another form of the same key
    st = sync.sync(force=True)
    assert vault.get("keys/real") == key and st["failed"] == [] and st["pending"] == 0
    assert vault.get_entry("keys/real")["fields"] == {"public_key": public}
    for odd in ("keys/curve", "keys/deploy"):  # 1Password takes Ed25519 and RSA
        assert fake.item("main", odd).category.value == "SecureNote"
    other, _ = generate_ssh_key("other")
    f = next(f for f in item.fields if f.id == "private_key")
    f.value, f.details = other, None
    fake.touch("main", item)
    sync.sync()
    assert vault.get("keys/real") == other


def test_the_form_of_a_key():
    key, _ = generate_ssh_key()
    pkcs8 = ssh_key(key).private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()).decode()
    assert same_key(key, pkcs8) and "OPENSSH" in openssh(pkcs8) and same_key(openssh(pkcs8), key)
    assert openssh("no key") == "no key" and not same_key("a", "a")


def looked(sync, **by):  # noqa: F811
    """These looks for these entries, the usual ones for the others."""
    names = {k.replace("__", "/"): v for k, v in by.items()}
    sync.looks = lambda entries: by_name(entries) | {k: v for k, v in names.items() if k in entries}


FULL = Look("Shop database", "Database", {"username": "seller", "hostname": "192.0.2.5", "port": "5432"})
WEB = Look("Shop – Admin", "Login", {"username": "admin"}, "https://shop.example.com")


def test_what_is_filled_in_is_no_part_of_the_secret(fake, vault, sync):  # noqa: F811
    looked(sync, db__main=FULL)
    on(sync)
    item = fake.item("main", "db/main")
    assert [field(item, i) for i in ("username", "hostname", "port")] == ["seller", "192.0.2.5", "5432"]
    fake.edit("main", "db/main", "typed-there")
    sync.sync()
    e = vault.get_entry("db/main")
    assert (e["value"], e["fields"]) == ("typed-there", {})
    looked(sync, db__main=FULL._replace(fields={"username": "other", "port": "5432"}))  # the workspace changed
    vault.put("db/main", "from-proxer", "password")
    sync.sync()
    item = fake.item("main", "db/main")
    assert [field(item, i) for i in ("username", "hostname", "port")] == ["other", None, "5432"]


def test_what_somebody_changed_there_is_left_alone(fake, vault, sync):  # noqa: F811
    looked(sync, db__main=WEB)
    on(sync)
    item = fake.item("main", "db/main")
    next(f for f in item.fields if f.id == "username").value = "my-own"
    item.websites[0].url = "https://elsewhere.example.com"
    fake.touch("main", item)
    sync.sync()
    vault.put("db/main", "from-proxer", "password")
    sync.sync()
    item = fake.item("main", "db/main")
    assert field(item, "username") == "my-own" and vault.get_entry("db/main")["fields"] == {}
    assert [w.url for w in item.websites] == ["https://elsewhere.example.com"]


def test_a_user_of_the_entry_itself_goes_both_ways(fake, vault, sync):  # noqa: F811
    on(sync)
    item = fake.item("main", "api/token")
    assert item.category.value == "ApiCredentials" and field(item, "username") == "bob"
    next(f for f in item.fields if f.id == "username").value = "alice"
    fake.touch("main", item)
    sync.sync()
    assert vault.get_entry("api/token")["fields"] == {"user": "alice"}
    vault.put("api/token", "tok-123456", "token", fields={})
    sync.sync()
    assert field(fake.item("main", "api/token"), "username") is None


def test_a_type_that_is_refused_becomes_a_neutral_one(fake, vault, sync):  # noqa: F811
    looked(sync, db__main=FULL)
    fake.refuse_types = {"Database"}
    st = on(sync)
    item = fake.item("main", "db/main")
    assert st["failed"] == [] and (item.title, item.category.value) == ("Shop database", "Password")
    assert [(r, fake.item("main", r["name"]).fields) for r in sync.preview()["items"]] == []  # not offered again


def test_a_new_installation_finds_them_by_the_name_inside(fake, vault, sync, tmp_path):  # noqa: F811
    from proxer.onepassword import Sync
    from proxer.vault import Vault

    looked(sync, db__main=FULL)
    on(sync)
    fake.edit("main", "api/token", title="My token")
    other = Vault(tmp_path / "other" / "vault.enc", tmp_path / "other.key")
    other.init()
    st = on(Sync(other, tmp_path / "other" / "onepassword.json"))
    assert {e["name"]: (e["value"], e["fields"]) for e in other.entries()} == \
        {e["name"]: (e["value"], e["fields"]) for e in vault.entries()}
    assert st["pending"] == 0 and {"My token", "Shop database"} <= set(fake.titles("main"))


def test_moving_to_the_other_vault_keeps_what_somebody_added(fake, vault, sync):  # noqa: F811
    on(sync, shared="agents")
    item = fake.item("main", "db/main")
    item.title = "Mine"
    item.sections.append(ItemSection(id="more", title="More"))
    item.fields.append(ItemField(id="x", title="My Note!", section_id="more", value="keep me",
                                 field_type=ItemFieldType.TEXT))
    fake.touch("main", item)
    sync.sync()
    vault.share("secret", "db/main", True)
    sync.sync()
    item = fake.item("agents", "db/main")
    assert item.title == "Mine" and field(item, "x") == "keep me" and "db/main" not in fake.names("main")


# --- items from before: preview and change -------------------------------------------------------------------
def old_item(e, vid):
    """What 0.33 to 0.35 made of an entry."""
    def f(title, value, section, secret=False, ident=None):
        return ItemField(id=ident or f"{section}_{title}", title=title, section_id=section, value=value,
                         field_type=ItemFieldType.CONCEALED if secret else ItemFieldType.TEXT)

    main = {"password": "password", "token": "credential"}.get(e["kind"])
    fields = [f(main, e["value"], None, True, main) if main else f("value", e["value"], "secret", True)]
    fields += [f(k, v, "secret", k not in ("public_key", "user")) for k, v in sorted(e["fields"].items())]
    fields += [f("kind", e["kind"], "proxer"), f("environment", e["env"], "proxer")]
    return ItemCreateParams(category=OLD_TYPES.get(e["kind"], ItemCategory.SECURENOTE), vault_id=vid, title=e["name"],
                            notes=e["description"], tags=list(e["tags"]), fields=fields,
                            sections=[ItemSection(id=i.lower(), title=i) for i in ("Secret", "Proxer")])


@pytest.fixture
def old(fake, vault, sync):  # noqa: F811
    """A vault as an older version left it, everything in step."""
    sync.turn_on("ops_fake", "main", None, "user:admin")
    client = sync.client("ops_fake")
    with vault.edit_state(quiet=True) as state:
        for e in state["entries"].values():
            (item, _), = client.create("main", [old_item(e, "main")])
            e["op"] = {"vault": "main", "item": item.id, "at": item.updated_at.isoformat(), "digest": digest(e)}
    looked(sync, db__main=WEB)
    return fake


def values(vault):  # noqa: F811
    return {e["name"]: (e["value"], e["fields"], e["version"]) for e in vault.entries()}


def test_an_update_changes_nothing_by_itself(old, vault, sync):  # noqa: F811
    st = sync.sync(force=True)
    assert old.titles("main") == sorted(values(vault)) and st["pending"] == 0
    assert st["tidy"] == {"old": 5, "waiting": 0, "failed": []}
    vault.put("db/main", "another-secret", "password")  # nor does a new value
    vault.rename("keys/deploy", "keys/renamed")
    sync.sync()
    item = old.item("main", "db/main")
    assert (item.title, item.category.value, field(item, "username")) == ("db/main", "Password", None)
    assert "keys/renamed" in old.titles("main") and sync.status()["tidy"]["old"] == 5


def test_preview_and_change(old, vault, sync):  # noqa: F811
    before = values(vault)
    sync.sync()
    ids = {name_of(i): i.id for i in old.vaults["main"]["items"].values()}
    old.calls.clear()
    rows = {r["name"]: r for r in sync.preview()["items"]}
    assert set(old.calls) == {"items.get_all"} and "hunter2" not in str(rows)
    assert rows["db/main"] == {
        "name": "db/main", "title": "db/main", "new_title": "Shop – Admin", "type": "Password", "new_type": "Login",
        "fields": [{"label": "username", "value": "admin"}, {"label": "website", "value": "https://shop.example.com"}],
        "new_item": True, "note": ""}
    assert rows["notes/empty"]["new_title"] == "Notes – Empty" and not rows["notes/empty"]["new_item"]
    st = sync.tidy(list(rows), "user:admin")
    assert st["tidy"]["waiting"] == 5 and sync.due(True)
    st = sync.sync()
    assert st["tidy"] == {"old": 0, "waiting": 0, "failed": []} and st["pending"] == st["waiting_deletes"] == 0
    item = old.item("main", "db/main")
    assert (item.title, item.category.value, field(item, "username")) == ("Shop – Admin", "Login", "admin")
    assert (item.notes, item.tags) == ("The database", ["b", "a"])
    assert field(item, "password") == "hunter2-secret" and item.id != ids["db/main"]
    assert field(old.item("main", "api/token"), "username") == "bob"  # the field of its own, not the one in a section
    assert field(old.item("main", "api/token"), "secret_user") is None
    assert old.item("main", "notes/empty").id == ids["notes/empty"]  # the same type, the same item
    assert [i.title for i in old.archived.values()] == ["db/main"] and "items.delete_all" not in old.calls
    assert values(vault) == before and len(old.titles("main")) == 5
    st = sync.sync(force=True)
    assert values(vault) == before and st["ignored"] == [] and sync.preview()["items"] == []


def test_only_the_chosen_ones(old, vault, sync):  # noqa: F811
    sync.sync()
    sync.tidy(["notes/empty"], "user:admin")
    st = sync.sync()
    assert st["tidy"]["old"] == 4 and old.titles("main").count("db/main") == 1
    with pytest.raises(ValueError, match="cannot be changed now"):
        sync.tidy(["nowhere"], "user:admin")


def test_a_title_and_fields_of_a_person_survive_the_change(old, vault, sync):  # noqa: F811
    item = old.item("main", "db/main")
    item.title = "My shop"
    item.sections.append(ItemSection(id="more", title="More"))
    item.fields.append(ItemField(id="x", title="My Note!", section_id="more", value="keep me",
                                 field_type=ItemFieldType.TEXT))
    old.touch("main", item)
    sync.sync()
    row = next(r for r in sync.preview()["items"] if r["name"] == "db/main")
    assert row["new_title"] == "My shop" and "yours" in row["note"]
    sync.tidy(["db/main"], "user:admin")
    sync.sync()
    item = old.item("main", "db/main")
    assert (item.title, item.category.value, field(item, "x")) == ("My shop", "Login", "keep me")


def test_what_cannot_be_copied_keeps_the_type(old, vault, sync):  # noqa: F811
    item = old.item("main", "db/main")
    item.fields.append(ItemField(id="x", title="Card", section_id="secret2", value="4111",
                                 field_type="CreditCardNumber"))
    old.touch("main", item)
    sync.sync()
    row = next(r for r in sync.preview()["items"] if r["name"] == "db/main")
    assert not row["new_item"] and row["type"] == row["new_type"] == "Password" and "Card" in row["note"]
    sync.tidy(["db/main"], "user:admin")
    sync.sync()
    item = old.item("main", "db/main")
    assert (item.title, field(item, "x"), field(item, "username")) == ("Shop – Admin", "4111", "admin")
    assert not old.archived


def test_items_of_a_person_are_not_offered(old, vault, sync):  # noqa: F811
    old.make("main", "web/shop", "Password", username="alice", password="from-the-app")
    sync.sync()
    assert vault.get("web/shop") == "from-the-app"
    assert "web/shop" not in {r["name"] for r in sync.preview()["items"]}
    vault.put("web/shop", "from-proxer", "password")
    sync.sync()
    assert "web/shop" in old.titles("main") and "web/shop" not in {r["name"] for r in sync.preview()["items"]}


@pytest.mark.parametrize("stop", ["items.create_all", "after create", "items.get_all", "items.archive"])
def test_an_interrupted_change_goes_on(old, vault, sync, monkeypatch, stop):  # noqa: F811
    before = values(vault)
    sync.sync()
    sync.tidy([r["name"] for r in sync.preview()["items"]], "user:admin")
    gone = []

    def cut(call):
        if call == stop and (stop != "items.get_all" or "items.create_all" in old.calls):
            gone.append(call)
            raise TimeoutError

    old.calls.clear()
    if stop == "after create":  # made there, and Proxer never heard of it
        real = sync._change_op
        monkeypatch.setattr(sync, "_change_op", lambda e, **v: 1 / 0 if v.get("next") else real(e, **v))
        with pytest.raises(ZeroDivisionError):
            sync.sync()
        monkeypatch.setattr(sync, "_change_op", real)
    else:
        old.before = cut
        with pytest.raises(OnePasswordError):
            sync.sync()
        assert gone
        old.before = lambda call: None
    assert values(vault) == before
    assert any(field(i, "password") == "hunter2-secret" for i in old.vaults["main"]["items"].values())
    st = sync.sync()
    assert st["tidy"] == {"old": 0, "waiting": 0, "failed": []} and values(vault) == before
    assert len(old.titles("main")) == 5 and [i.title for i in old.archived.values()] == ["db/main"]
    assert old.calls.count("items.create_all") == (2 if stop == "items.create_all" else 1)
    assert sync.sync(force=True)["ignored"] == []


def test_a_new_item_without_the_right_value_does_not_replace_the_old(old, vault, sync, monkeypatch):  # noqa: F811
    from proxer.onepassword import Client

    sync.sync()
    was = old.item("main", "db/main").id
    real = Client.get

    def other(self, vid, ids, unread=None):
        out = real(self, vid, ids, unread)
        for i in out.values():
            if i.category.value == "Login":
                next(f for f in i.fields if f.id == "password").value = "not-the-same"
        return out

    monkeypatch.setattr(Client, "get", other)
    sync.tidy(["db/main"], "user:admin")
    st = sync.sync()
    monkeypatch.setattr(Client, "get", real)
    item = old.item("main", "db/main")
    assert item.id == was and item.title == "Shop – Admin" and item.category.value == "Password"
    assert len(old.titles("main")) == 5 and not old.archived and st["tidy"]["waiting"] == 0
    assert vault.get("db/main") == "hunter2-secret"


def test_a_refused_type_still_gets_the_title(old, vault, sync):  # noqa: F811
    sync.sync()
    old.refuse_types = {"Login"}
    sync.tidy(["db/main"], "user:admin")
    st = sync.sync()
    item = old.item("main", "db/main")
    assert (item.title, item.category.value, field(item, "username")) == ("Shop – Admin", "Password", "admin")
    assert st["tidy"] == {"old": 4, "waiting": 0, "failed": []}


def test_changed_or_deleted_while_it_is_replaced(old, vault, sync):  # noqa: F811
    sync.sync()
    sync.tidy(["db/main", "api/token"], "user:admin")
    old.before = lambda call: call == "items.create_all" and vault.put("db/main", "newest-value", "password")
    sync.sync()
    old.before = lambda call: None
    sync.sync()
    assert field(old.item("main", "db/main"), "password") == "newest-value" == vault.get("db/main")
    looked(sync, notes__empty=Look("x", "Database"))
    sync.tidy(["notes/empty"], "user:admin")
    old.before = lambda call: call == "items.create_all" and vault.delete("notes/empty")
    sync.sync()
    old.before = lambda call: None
    st = sync.sync()
    assert "notes/empty" not in old.names("main") and len(old.titles("main")) == 4 and not vault.exists("notes/empty")
    assert st["tidy"]["waiting"] == 0 and not sync.due(True)


def test_changed_there_since_the_preview(old, vault, sync):  # noqa: F811
    sync.sync()
    sync.tidy(["db/main"], "user:admin")
    old.edit("main", "db/main", "typed-in-between")
    sync.sync()  # fetched first, then changed
    assert vault.get("db/main") == "typed-in-between"
    assert field(old.item("main", "db/main"), "password") == "typed-in-between"
    assert old.item("main", "db/main").category.value == "Login"


def test_the_archive_is_not_allowed(old, vault, sync):  # noqa: F811
    sync.sync()
    sync.tidy(["db/main"], "user:admin")

    def no(call):
        if call == "items.archive":
            raise Exception("permission denied")

    old.before = no
    st = sync.sync()
    assert st["waiting_deletes"] == 0 and st["last_error"] is None
    assert [i["title"] for i in st["leftover"]] == ["db/main"] and "may not do this" in st["leftover"][0]["why"]
    old.before = lambda call: None
    assert sync.sync(force=True)["leftover"] == [] and len(old.archived) == 1


def test_switched_off_before_the_old_one_is_archived(old, vault, sync):  # noqa: F811
    sync.sync()
    sync.tidy(["db/main"], "user:admin")
    old.before = lambda call: (_ for _ in ()).throw(TimeoutError()) if call == "items.archive" else None
    with pytest.raises(OnePasswordError):
        sync.sync()
    sync.turn_off("user:admin")
    old.before = lambda call: None
    st = on(sync)
    assert [i.title for i in old.archived.values()] == ["db/main"] and st["ignored"] == []
    assert len(old.titles("main")) == 5


def test_the_routes(fake, env):  # noqa: F811
    from test_deletions import client as agent

    r = env.post("/api/secrets", json={"name": "web/one", "kind": "password", "value": "value-of-one"})
    assert r.is_success and env.get("/api/onepassword/tidy").status_code == 502
    env.put("/api/integrations/npm", json={"id": "npm", "type": "npm", "endpoint": "https://npm.example.com",
                                           "credentials": {"secret": "web/one", "username": "a@example.com"}})
    env.put("/api/onepassword", json={"token": "ops_fake", "vault": "main"})
    env.post("/api/onepassword/sync")
    assert "Nginx Proxy Manager – Proxer access" in fake.titles("main")
    assert env.get("/api/onepassword/tidy").json() == {"items": []}
    assert env.post("/api/onepassword/tidy", json={"names": ["nope"]}).status_code == 422
    assert env.post("/api/onepassword/tidy", json={"names": []}).status_code == 422
    assert env.post("/api/onepassword/tidy", json={"names": ["web/one"]}).status_code == 200
    assert agent(env, scope="admin", approve_deletes=False).post(
        "/api/onepassword/tidy", json={"names": ["web/one"]}).status_code == 403
