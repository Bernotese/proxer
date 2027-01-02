"""1Password in memory: what the SDK's client offers of it, with the SDK's own types. ``install(monkeypatch)`` puts it
in the place of ``onepassword.Client``."""
from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta

import onepassword
from cryptography.hazmat.primitives import serialization as ser
from onepassword.errors import RateLimitExceededException
from onepassword.types import (
    Item,
    ItemField,
    ItemFieldDetailsSshKey,
    ItemFieldType,
    ItemOverview,
    ItemsDeleteAllResponse,
    ItemsGetAllResponse,
    ItemState,
    ItemsUpdateAllResponse,
    SshKeyAttributes,
    VaultOverview,
    VaultType,
)

TOKEN = "ops_fake"
START = datetime(2027, 1, 1, tzinfo=UTC)


def text(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def name_of(item: Item) -> str:
    return next((f.value for f in item.fields if f.section_id == "proxer" and f.title == "name"), item.title)


def field(item: Item, ident: str) -> str | None:
    return next((f.value for f in item.fields if f.id == ident), None)


def kept(f: ItemField, category: str) -> ItemField:
    """A field the way 1Password keeps it: an SSH key in PKCS#8, with what it computes from it."""
    f = f.model_copy()
    if f.field_type == ItemFieldType.SSHKEY:
        if category != "SshKey":
            raise Exception("invalid item: ssh key fields need the category")
        key = (ser.load_ssh_private_key if "OPENSSH" in f.value else ser.load_pem_private_key)(f.value.encode(), None)
        f.value = key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()).decode()
        public = key.public_key().public_bytes(ser.Encoding.OpenSSH, ser.PublicFormat.OpenSSH).decode()
        f.details = ItemFieldDetailsSshKey(content=SshKeyAttributes(public_key=public, fingerprint="x", key_type="x"))
    return f


class FakeOnePassword:
    def __init__(self):
        self.vaults: dict[str, dict] = {}
        self.tokens: dict[str, set[str]] = {TOKEN: set()}
        self.calls: list[str] = []
        self.clock = itertools.count(1)
        self.fail: Exception | None = None
        self.refuse: dict[str, str] = {}  # title -> type of the error
        self.refuse_types: set[str] = set()
        self.archived: dict[str, Item] = {}
        self.flatten = False  # line breaks get lost
        self.before = lambda call: None
        # requests that fail as a whole when one of their items is not there (1Password says nothing about it)
        self.whole = {"items.delete_all"}
        self.broken: dict[str, str] = {}  # an item no request can be about: id -> what 1Password says then
        for v in ("main", "agents"):
            self.add_vault(v)

    # what a test does in the 1Password app
    def add_vault(self, vid: str, token: str = TOKEN) -> None:
        self.vaults[vid] = {"title": vid.capitalize(), "version": 1, "items": {}}
        self.tokens[token].add(vid)

    def now(self) -> datetime:
        return START + timedelta(seconds=next(self.clock))

    def titles(self, vid: str) -> list[str]:
        return sorted(i.title for i in self.vaults[vid]["items"].values())

    def names(self, vid: str) -> list[str]:
        """The entries whose items these are; the title of one Proxer did not write."""
        return sorted(name_of(i) for i in self.vaults[vid]["items"].values())

    def item(self, vid: str, name: str) -> Item:
        return next(i for i in self.vaults[vid]["items"].values() if name in (i.title, name_of(i)))

    def touch(self, vid: str, item: Item) -> None:
        item.updated_at, item.version = self.now(), item.version + 1
        self.vaults[vid]["version"] += 1

    def edit(self, vid: str, title: str, value: str | None = None, /, **change: str) -> None:
        item = self.item(vid, title)
        for f in item.fields:
            if value is not None and f.title in ("password", "credential", "value"):
                f.value = value
        for k, v in change.items():
            setattr(item, k, v)
        self.touch(vid, item)

    def make(self, vid: str, title: str, category: str = "Login", notes: str = "", **fields: str) -> Item:
        item = Item(id=f"i{next(self.clock)}", title=title, category=category, vault_id=vid, sections=[], notes=notes,
                    tags=[], websites=[], version=1, files=[], created_at=text(self.now()),
                    updated_at=text(self.now()),
                    fields=[ItemField(id=k, title=k, value=v, field_type=ItemFieldType.CONCEALED if k != "username"
                                      else ItemFieldType.TEXT) for k, v in fields.items()])
        self.vaults[vid]["items"][item.id] = item
        self.vaults[vid]["version"] += 1
        return item

    def remove(self, vid: str, title: str) -> None:
        del self.vaults[vid]["items"][self.item(vid, title).id]
        self.vaults[vid]["version"] += 1


class _Api:
    def __init__(self, fake: FakeOnePassword, token: str):
        self.fake, self.token = fake, token

    def _call(self, name: str, vid: str | None = None, ids: list[str] | tuple = ()) -> dict:
        self.fake.calls.append(name)
        self.fake.before(name)
        if self.fake.fail:
            raise self.fake.fail
        if self.token not in self.fake.tokens:
            raise Exception("authentication error: you are not authenticated")
        if vid is not None and vid not in self.fake.tokens[self.token]:
            raise Exception("vault not found")
        v = self.fake.vaults[vid] if vid else {}
        for i in ids:
            if i in self.fake.broken:
                raise Exception(self.fake.broken[i])
        if name in self.fake.whole and any(i not in v["items"] for i in ids):
            raise Exception("item not found")
        return v


class _Vaults(_Api):
    async def list(self, params=None):
        self._call("vaults.list")
        at = text(START)
        return [VaultOverview(id=i, title=v["title"], description="", vault_type=VaultType.USERCREATED,
                              active_item_count=len(v["items"]), content_version=v["version"], attribute_version=1,
                              created_at=at, updated_at=at)
                for i, v in self.fake.vaults.items() if i in self.fake.tokens[self.token]]


class _Items(_Api):
    async def list(self, vault_id, *filters):
        v = self._call("items.list", vault_id)
        return [ItemOverview(id=i.id, title=i.title, category=i.category, vault_id=vault_id, websites=[], tags=i.tags,
                             created_at=text(i.created_at), updated_at=text(i.updated_at),
                             state=ItemState.ACTIVE) for i in v["items"].values()]

    async def get_all(self, vault_id, item_ids):
        v = self._call("items.get_all", vault_id, item_ids)
        assert len(item_ids) <= 50
        return ItemsGetAllResponse.model_validate({"individual_responses": [
            {"content": v["items"][i].model_dump(by_alias=True)} if i in v["items"]
            else {"error": {"type": "itemNotFound"}} for i in item_ids]})

    async def create_all(self, vault_id, params):
        v = self._call("items.create_all", vault_id)
        assert len(params) <= 100
        out = []
        for p in params:
            if why := self.fake.refuse.get(p.title) or (
                    "itemValidationError" if p.category.value in self.fake.refuse_types else ""):
                out.append({"error": {"type": why, "message": "no"}})
                continue
            item = self.fake.make(vault_id, p.title, p.category.value, p.notes or "")
            item.fields = [kept(f, p.category.value) for f in p.fields if f.value != ""]  # an empty one is not kept
            item.websites = list(p.websites or [])
            item.sections, item.tags = list(p.sections), list(p.tags)
            if self.fake.flatten:
                for f in item.fields:
                    f.value = f.value.replace("\n", " ")
            out.append({"content": item.model_dump(by_alias=True)})
        assert v is self.fake.vaults[vault_id]
        return ItemsUpdateAllResponse.model_validate({"individual_responses": out})

    async def put(self, item):
        v = self._call("items.put", item.vault_id)
        if item.title in self.fake.refuse:
            raise Exception("item version conflict")
        assert v["items"][item.id].version == item.version
        v["items"][item.id] = item = item.model_copy(deep=True)
        self.fake.touch(item.vault_id, item)
        return item.model_copy(deep=True)

    async def archive(self, vault_id, item_id):
        v = self._call("items.archive", vault_id)
        if item_id not in v["items"]:
            raise Exception("item not found")
        self.fake.archived[item_id] = v["items"].pop(item_id)
        v["version"] += 1

    async def delete_all(self, vault_id, item_ids):
        v = self._call("items.delete_all", vault_id, item_ids)
        v["version"] += 1
        return ItemsDeleteAllResponse.model_validate({"individual_responses": {
            i: {} if v["items"].pop(i, None) else {"error": {"type": "itemNotFound"}} for i in item_ids}})


def install(monkeypatch) -> FakeOnePassword:
    fake = FakeOnePassword()

    class Sdk:
        @classmethod
        async def authenticate(cls, auth, integration_name, integration_version):
            fake.calls.append("authenticate")
            if fake.fail:
                raise fake.fail
            if auth not in fake.tokens:
                raise Exception(f"invalid service account token {auth}")
            out = cls()
            out.vaults, out.items = _Vaults(fake, auth), _Items(fake, auth)
            return out

    monkeypatch.setattr(onepassword, "Client", Sdk)
    return fake


LIMIT = RateLimitExceededException("rate limit exceeded")
