"""1Password as the secret store: the entries live in a vault there, as items people can read and edit in their app.

Once it is switched on, ``vault.enc`` is the encrypted copy Proxer works with. It stays because every run, every command
in the shell and every restart needs secrets at once, 1Password can be down, and a service account may only send so many
requests (1,000 a day for all service accounts of a personal or family account). So a change is made in the copy and
written to 1Password right after it, and what changed in 1Password is fetched every few minutes:

* **Which side wins.** What Proxer changed and has not written yet wins over what is there; otherwise the item in
  1Password is the truth. 1Password keeps the older versions of an item.
* **Names.** The title of an item is the name of the entry. Renamed there, it gets its name back, because specs refer to
  it. An item with a title that cannot be a name is left alone and listed.
* **Gone there.** An item that is not in its vault any more takes nothing away here: it is listed, and a person puts it
  back or deletes it here as well.
* **New there.** An item somebody makes in the vault becomes an entry.

With **two vaults** one holds what agents may read (``shared``), the other what they may only create and replace. That
rule is kept by ``vault.entry_level`` for every API token, whatever its scope; the service account of Proxer itself can
read both, because 1Password has no right to write without the right to read.

The token of the service account, the vaults and the item of every entry are in ``vault.enc``. What is no secret (last
look, errors) is in ``.proxer/onepassword.json``. Values are never logged.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import __version__
from .statefile import load_json
from .vault import (
    DEFAULT_ENV,
    FIELD_RE,
    INPUTS_PREFIX,
    KINDS,
    MIN_PASSWORD,
    Vault,
    VaultError,
    _derive_info,
    generate_password,
    is_shared,
    valid_name,
)

log = logging.getLogger(__name__)

ACTOR = "1password"  # who changed an entry that was changed there
POLL = 600.0  # one request: has anything changed in the vaults
FULL_LOOK = 3600.0  # the lists of items, whatever the vaults say about themselves
TICK = 30.0  # a change made by another process (`proxer set`) is noticed after this long
DEBOUNCE = 2.0
RETRY = (300.0, 900.0, 3600.0)
TIMEOUT = 120.0
MANY = 5  # so many requests in a row that fail are not about the entries
CREATE_BATCH, READ_BATCH = 50, 50
BATCH_BYTES = 4 * 2**20
SECRET_SECTION, META_SECTION = "secret", "proxer"
PROBE = "proxer-connection-test"
MAIN = {"password": "password", "token": "credential"}  # the built-in field of the item's category
VALUE = "value"
ALTERED = "1Password does not keep the value exactly as it is, so Proxer goes on using its own copy"
RESERVED = {"audit", "generate", "usage"}  # routes of /api/secrets, no names


class OnePasswordError(Exception):
    """``kind``: token | limit | vault | network | error. Never carries a secret value."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind, self.message = kind, message


TEXTS = {
    "token": "1Password does not accept the token of the service account (wrong, expired or revoked)",
    "limit": "the service account has used up its requests for now; Proxer goes on by itself later",
    "network": "1Password cannot be reached",
}


def explain(e: BaseException, login: bool = False) -> OnePasswordError:
    """An error of the SDK in Proxer's words. ``login``: while it logged in, where a token it cannot parse is one.
    Its own text is kept only where it cannot hold a value."""
    if isinstance(e, OnePasswordError):
        return e
    name, text = type(e).__name__, str(e)
    low = text.lower()
    if name == "RateLimitExceededException" or "rate limit" in low or "too many requests" in low:
        return OnePasswordError("limit", TEXTS["limit"])
    if name == "AuthExpiredException" or "service account token" in low or "authenticat" in low \
            or (login and "deserialization failed" in low):
        return OnePasswordError("token", TEXTS["token"])
    if isinstance(e, TimeoutError) or any(w in low for w in ("network", "connect", "dns", "timed out", "timeout",
                                                              "sending request")):
        return OnePasswordError("network", TEXTS["network"])
    if any(w in low for w in ("permission", "forbidden", "not allowed", "unauthorized")):
        return OnePasswordError("vault", "the service account may not do this: it needs to read and write items in "
                                         "every vault Proxer uses")
    if isinstance(e, ImportError):
        return OnePasswordError("error", "the 1Password SDK does not run on this machine")
    return OnePasswordError("error", f"1Password answered with an error ({name})")


# --- an entry as an item -----------------------------------------------------------------------------
def digest(e: dict[str, Any]) -> str:
    """Of everything about an entry that is in its item. Kept in vault.enc only: it is made from the value."""
    return hashlib.sha256(json.dumps(
        [e["name"], e["kind"], e["env"], e["value"], {k: v for k, v in (e.get("fields") or {}).items() if v != ""},
         (e.get("description") or "").strip(), sorted(set(e.get("tags") or []))], sort_keys=True).encode()).hexdigest()


def _norm(title: str) -> str:
    key = re.sub(r"[^a-z0-9_]+", "_", title.strip().lower()).strip("_")
    return "user" if key == "username" else key


def _main_field(item: Any) -> Any | None:
    """The field that holds the value: Proxer's own, the built-in one, else the only thing it can be."""
    own = [f for f in item.fields if f.section_id != META_SECTION]
    for wanted in (lambda f: f.section_id == SECRET_SECTION and _norm(f.title) == VALUE,
                   lambda f: f.id in ("password", "credential"),
                   lambda f: f.field_type.value == "SshKey",
                   lambda f: _norm(f.title) in ("password", "credential", VALUE),
                   lambda f: f.field_type.value == "Concealed"):
        if found := next((f for f in own if wanted(f)), None):
            return found
    return None


def read_item(item: Any) -> dict[str, Any]:
    """What an item says: value, fields, description, tags, and kind and env when Proxer wrote it (else a guess, and
    None). ``value`` None: it has nothing that could be one."""
    meta = {_norm(f.title): f.value for f in item.fields if f.section_id == META_SECTION}
    main = _main_field(item)
    fields: dict[str, str] = {}
    for f in item.fields:
        key = _norm(f.title)
        if f is not main and f.section_id != META_SECTION and f.value != "" and FIELD_RE.match(key) \
                and f.field_type.value in ("Text", "Concealed", "Url", "Email"):
            fields.setdefault(key, f.value)
    value, notes, category = main.value if main is not None else None, item.notes or "", item.category.value
    if main is not None and main.field_type.value == "SshKey" and main.details is not None:
        if public := getattr(main.details.content, "public_key", ""):
            fields.setdefault("public_key", public)
    if value is None and not meta and category == "SecureNote" and notes:
        value, notes = notes, ""
    guess = {"Login": "password", "Password": "password", "Database": "password", "ApiCredentials": "token",
             "SshKey": "ssh-key"}.get(category, "text")
    kind = meta.get("kind")
    return {"name": item.title, "value": "" if value is None and meta else value, "fields": fields,
            "description": notes, "tags": list(item.tags or []), "env": meta.get("environment"), "ours": bool(meta),
            "kind": kind if kind in KINDS else guess}


def _field(title: str, value: str, section: str | None, secret: bool, ident: str | None = None) -> Any:
    from onepassword.types import ItemField, ItemFieldType

    return ItemField(id=ident or f"{section}_{title}", title=title, section_id=section, value=value,
                     field_type=ItemFieldType.CONCEALED if secret else ItemFieldType.TEXT)


def _meta_fields(e: dict[str, Any]) -> dict[str, str]:
    return {"kind": e["kind"], "environment": e["env"]}


def new_item(e: dict[str, Any], vault_id: str) -> Any:
    from onepassword.types import ItemCategory, ItemCreateParams, ItemSection

    builtin = MAIN.get(e["kind"])
    fields = [_field(builtin, e["value"], None, True, builtin) if builtin else
              _field(VALUE, e["value"], SECRET_SECTION, True)]
    fields += [_field(k, v, SECRET_SECTION, k not in ("public_key", "user"))
               for k, v in sorted((e.get("fields") or {}).items()) if v != ""]
    fields += [_field(k, v, META_SECTION, False) for k, v in _meta_fields(e).items()]
    return ItemCreateParams(
        category={"password": ItemCategory.PASSWORD, "token": ItemCategory.APICREDENTIALS}.get(
            e["kind"], ItemCategory.SECURENOTE),
        vault_id=vault_id, title=e["name"], notes=e.get("description") or "", tags=list(e.get("tags") or []),
        fields=fields, sections=[ItemSection(id=SECRET_SECTION, title="Secret"),
                                 ItemSection(id=META_SECTION, title="Proxer")])


def changed_item(item: Any, e: dict[str, Any]) -> Any:
    """The item with what the entry says now. What somebody added to it in 1Password stays."""
    from onepassword.types import ItemSection

    item = item.model_copy(deep=True)
    main = _main_field(item)
    want = {k: v for k, v in (e.get("fields") or {}).items() if v != ""}
    if main is None:
        item.fields.append(_field(VALUE, e["value"], SECRET_SECTION, True))
    else:
        main.value = e["value"]
    keep = []
    for f in item.fields:
        key = _norm(f.title)
        if f is main or f.section_id == META_SECTION or not FIELD_RE.match(key):
            keep.append(f)
        elif key in want:
            f.value = want.pop(key)
            keep.append(f)
        elif f.section_id != SECRET_SECTION or (main is None and key == VALUE):
            keep.append(f)  # not one of Proxer's
    item.fields = keep + [_field(k, v, SECRET_SECTION, k not in ("public_key", "user")) for k, v in want.items()]
    for k, v in _meta_fields(e).items():
        known = next((f for f in item.fields if f.section_id == META_SECTION and _norm(f.title) == k), None)
        if known:
            known.value = v
        else:
            item.fields.append(_field(k, v, META_SECTION, False))
    have = {s.id for s in item.sections}
    item.sections += [ItemSection(id=i, title=t) for i, t in ((SECRET_SECTION, "Secret"), (META_SECTION, "Proxer"))
                      if i not in have]
    item.title, item.notes, item.tags = e["name"], e.get("description") or "", list(e.get("tags") or [])
    return item


# --- the SDK, one call at a time ----------------------------------------------------------------------
class Client:
    """The official SDK, used from threads. Every call may raise OnePasswordError."""

    def __init__(self, token: str):
        self.token = token
        self._sdk: Any = None

    def _run(self, call: Callable[[Any], Any]) -> Any:
        login = self._sdk is None

        async def go() -> Any:
            nonlocal login
            if self._sdk is None:
                from onepassword import Client as Sdk

                self._sdk = await Sdk.authenticate(auth=self.token, integration_name="Proxer",
                                                   integration_version=f"v{__version__}")
                login = False
            return await call(self._sdk)

        async def limited() -> Any:
            return await asyncio.wait_for(go(), TIMEOUT)

        try:
            return asyncio.run(limited())
        except Exception as e:  # noqa: BLE001 - the SDK raises plain Exception
            err = explain(e, login)
            if err.kind == "token" and self._sdk is not None:  # a login that has run out: once more, from the start
                self._sdk = None
                return self._run(call)
            self._sdk = None
            log.debug("1Password: %s (%s)", err.kind, type(e).__name__)
            raise err from None  # the SDK's text may repeat what was sent

    def vaults(self) -> dict[str, dict[str, Any]]:
        found = self._run(lambda c: c.vaults.list())
        return {v.id: {"id": v.id, "title": v.title, "items": v.active_item_count, "version": v.content_version}
                for v in found}

    def overviews(self, vault: str) -> dict[str, dict[str, str]]:
        return {i.id: {"title": i.title, "at": i.updated_at.isoformat()}
                for i in self._run(lambda c: c.items.list(vault)) if i.state.value == "active"}

    def get(self, vault: str, ids: list[str], unread: set[str] | None = None) -> dict[str, Any]:
        """Those that are there. ``unread`` gets the ones 1Password could not read; without it that is an error."""
        out = {}
        for i in range(0, len(ids), READ_BATCH):
            part = ids[i:i + READ_BATCH]
            answer = self._run(lambda c, part=part: c.items.get_all(vault, part))
            for i, r in zip(part, answer.individual_responses, strict=True):
                if r.content is not None:
                    out[r.content.id] = r.content
                elif getattr(r.error, "type", "") != "itemNotFound":
                    if unread is not None:
                        unread.add(i)
                        continue
                    raise OnePasswordError("error", "1Password could not read an item")
        return out

    def create(self, vault: str, items: list[Any]) -> list[tuple[Any | None, str]]:
        """(the item, why not) for each."""
        answer = self._run(lambda c: c.items.create_all(vault, items))
        return [(r.content, "" if r.content is not None else _reason(r.error)) for r in answer.individual_responses]

    def put(self, item: Any) -> Any:
        return self._run(lambda c: c.items.put(item))

    def delete(self, vault: str, ids: list[str]) -> list[str]:
        """Returns those that are gone now."""
        answer = self._run(lambda c: c.items.delete_all(vault, ids))
        return [i for i, r in answer.individual_responses.items()
                if r.error is None or getattr(r.error, "type", "") == "itemNotFound"]


def _reason(error: Any) -> str:
    return {"itemStatusTooBig": "it is too big for an item in 1Password",
            "itemStatusPermissionError": "the service account may not write in this vault",
            "itemValidationError": "1Password does not take it in this form"}.get(
        getattr(error, "type", ""), "1Password did not take it")


def probe(client: Client, vault: dict[str, Any]) -> None:
    """Can the service account create, read and delete in this vault, and does a value come back as it was sent?"""
    value = f"first line\n{generate_password(24)}\n  last line: \"quotes\" \\ $ ü\n"
    entry = {"name": PROBE, "kind": "text", "env": DEFAULT_ENV, "value": value, "fields": {}, "tags": [],
             "description": "Proxer checks that it can write here. This item can be deleted."}
    where = f"the vault {vault['title']}"
    try:
        (item, why), = client.create(vault["id"], [new_item(entry, vault["id"])])
        if item is None:
            raise OnePasswordError("vault", f"{where}: {why}")
        try:
            back = client.get(vault["id"], [item.id]).get(item.id)
            if back is None or read_item(back)["value"] != value:
                raise OnePasswordError("vault", f"{where}: a value did not come back the way it was written")
        finally:
            gone = client.delete(vault["id"], [item.id])
        if not gone:
            raise OnePasswordError("vault", f"{where}: the service account may not delete items there")
    except OnePasswordError as e:
        raise OnePasswordError(e.kind, e.message if where in e.message else f"{where}: {e.message}") from None


# --- keeping both sides the same -------------------------------------------------------------------------
class Sync:
    def __init__(self, vault: Vault, state_file: Path, client: Callable[[str], Client] = Client):
        self.vault, self.state_file = vault, state_file
        self._make = client
        self._client: Client | None = None
        self._lock = threading.RLock()  # one pass at a time
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        self._busy = False
        self.on_pulled: Callable[[], None] = lambda: None  # entries changed because they changed there
        self.on_failure: Callable[[str], None] = lambda message: None  # the first pass that fails after one that worked

    # what is no secret
    def _notes(self) -> dict[str, Any]:
        return load_json(self.state_file, {})

    def _note(self, **values: Any) -> None:
        data = {**self._notes(), **values}
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_name(f".{self.state_file.name}.tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:  # it names secrets
            f.write(json.dumps(data, indent=2))
        tmp.replace(self.state_file)

    def client(self, token: str) -> Client:
        if self._client is None or self._client.token != token:
            self._client = self._make(token)
        return self._client

    # --- which vault --------------------------------------------------------------------------------------
    @staticmethod
    def _wanted(cfg: dict, state: dict, e: dict) -> str:
        shared = cfg.get("shared")
        return (shared if shared and is_shared(e["name"], e["env"], state.get("sharing"), e.get("agents"))
                else cfg["vault"])["id"]

    def _pending(self, cfg: dict, state: dict) -> list[dict]:
        """What is not in 1Password yet the way it is here. An item that is gone there waits for a person,
        unless the entry was changed here since."""
        return [e for _, e in sorted(state["entries"].items())
                if not (op := e.get("op")) or op["digest"] != digest(e)
                or (not op.get("missing") and op["vault"] != self._wanted(cfg, state, e))]

    def status(self) -> dict[str, Any]:
        """For the API: never the token."""
        state = self.vault.state()
        cfg, notes = state.get("onepassword"), self._notes()
        if not cfg:
            return {"on": False, "entries": len(state["entries"])}
        pending = self._pending(cfg, state)
        failed = notes.get("failed") or {}
        return {
            "on": True, "mode": "two" if cfg.get("shared") else "one", "vault": cfg["vault"],
            "shared": cfg.get("shared"), "since": cfg.get("since"), "by": cfg.get("by"),
            "entries": len(state["entries"]), "pending": len(pending), "waiting_deletes": len(cfg.get("trash") or []),
            "syncing": self._busy, "last_sync": notes.get("last_sync"), "last_error": notes.get("last_error"),
            "missing": [n for n, e in sorted(state["entries"].items()) if (e.get("op") or {}).get("missing")],
            "failed": [{"name": n, "why": ALTERED if (e.get("op") or {}).get("altered") else failed[n]["why"]}
                       for n, e in sorted(state["entries"].items())
                       if n in failed or (e.get("op") or {}).get("altered")],
            "ignored": sorted(({"title": i["title"], "vault": i["vault"], "why": i["why"]}
                               for i in (notes.get("ignored") or {}).values()), key=lambda i: i["title"]),
        }

    # --- on and off ------------------------------------------------------------------------------------------
    def check(self, token: str | None) -> dict[str, Any]:
        """The vaults a token reaches. Changes nothing."""
        token = token or (self.vault.onepassword() or {}).get("token")
        if not token:
            raise OnePasswordError("token", "no token")
        return {"vaults": sorted((({k: v[k] for k in ("id", "title", "items")})
                                  for v in self._make(token).vaults().values()), key=lambda v: v["title"].lower())}

    def turn_on(self, token: str | None, vault_id: str, shared_id: str | None, actor: str) -> dict[str, Any]:
        """Connect, or change the connection. The entries follow in the background: nothing is taken away here."""
        with self._lock:
            old = self.vault.onepassword()
            token = (token or "").strip() or (old or {}).get("token")
            if not token:
                raise ValueError("a token of a service account is needed")
            if shared_id and shared_id == vault_id:
                raise ValueError("two vaults are needed: this is the same one twice")
            client = self._make(token)
            there = client.vaults()
            chosen = []
            for i in filter(None, (vault_id, shared_id)):
                if i not in there:
                    raise ValueError("the service account does not reach this vault")
                chosen.append({"id": i, "title": there[i]["title"]})
            known = {v["id"] for v in (old.get("vault"), old.get("shared")) if v} if old else set()
            for v in chosen:
                if v["id"] not in known or token != (old or {}).get("token"):
                    probe(client, v)
            ids = {v["id"] for v in chosen}
            with self.vault.edit_state(quiet=True) as state:
                trash = [t for t in (state.get("onepassword") or {}).get("trash") or [] if t["vault"] in ids]
                left = state.get("op_trash") or {}  # from before it was switched off
                trash += [{"vault": v, "item": i} for i, v in left.items() if v in ids]
                state["op_trash"] = {i: v for i, v in left.items() if v not in ids}
                for e in state["entries"].values():
                    if e.get("op") and e["op"]["vault"] not in ids:  # the other vault keeps what it has
                        del e["op"]
                        e["op_drop"] = True
                state["onepassword"] = {"token": token, "vault": chosen[0],
                                        "shared": chosen[1] if len(chosen) > 1 else None,
                                        "since": (old or {}).get("since") or time.time(), "by": actor, "trash": trash}
            self._client = client
            self._note(versions={}, listed=0, ignored={}, failed={}, last_error=None, retry=0,
                       **({} if old else {"last_sync": None}))
        self.vault.audit("1password-on", f"vault:{chosen[0]['title']}", actor,
                         shared=chosen[1]["title"] if len(chosen) > 1 else "")
        log.info("1Password is the secret store: %d vault(s), by %s", len(chosen), actor)
        self.notify()
        return self.status()

    def turn_off(self, actor: str) -> dict[str, Any]:
        """Back to the store of Proxer's own. It has every entry; the items in 1Password stay as they are."""
        with self._lock:
            if self.vault.onepassword() is None:
                return self.status()
            try:
                self.sync(force=True)
            except OnePasswordError as e:  # a lost token must not keep anybody here
                log.warning("1Password: switched off without a last look (%s)", e.kind)
            with self.vault.edit_state(quiet=True) as state:
                was = state.pop("onepassword", None) or {}
                # not deleted there yet: they must not come back as new ones when it is switched on again
                state.setdefault("op_trash", {}).update({t["item"]: t["vault"] for t in was.get("trash") or []})
                for e in state["entries"].values():
                    e.pop("op", None)
            self._client = None
            self.state_file.unlink(missing_ok=True)
        self.vault.audit("1password-off", "vault:", actor)
        log.info("1Password is not the secret store any more, by %s", actor)
        return self.status()

    def resolve(self, name: str, action: str, actor: str) -> None:
        """An entry whose item is gone in 1Password: ``restore`` (write it again) or ``delete`` (here as well)."""
        if not ((self.vault.state()["entries"].get(name) or {}).get("op") or {}).get("missing"):
            raise KeyError(name)
        if action == "delete":
            self.vault.delete(name, actor)
        else:
            self._relink(name, None)
        self.notify()

    def _relink(self, name: str, op: dict | None) -> None:
        with self.vault.edit_state(quiet=True) as state:
            if e := state["entries"].get(name):
                e.pop("op", None)
                if op is None:
                    e["op_drop"] = True
                else:
                    e["op"] = op

    # --- a pass -------------------------------------------------------------------------------------------------
    def sync(self, force: bool = False) -> dict[str, Any]:
        """Fetch what changed there, write what changed here. ``force``: look at every list and try again what was
        refused. Raises OnePasswordError."""
        with self._lock:
            cfg = self.vault.onepassword()
            if not cfg:
                raise OnePasswordError("error", "1Password is not switched on")
            self._busy = True
            try:
                self._pass(cfg, force)
            except OnePasswordError as e:
                notes = self._notes()
                self._note(last_error={"at": time.time(), "kind": e.kind, "message": e.message},
                           retry=int(notes.get("retry") or 0) + 1)
                log.warning("1Password: the secrets are not in step (%s)", e.kind)
                if not notes.get("last_error") and not force and e.kind != "limit":
                    self.on_failure(e.message)
                raise
            finally:
                self._busy = False
            self._note(last_sync=time.time(), last_error=None, retry=0)
        return self.status()

    def _pass(self, cfg: dict, force: bool) -> None:
        client, notes = self.client(cfg["token"]), self._notes()
        ids = [v["id"] for v in (cfg["vault"], cfg.get("shared")) if v]
        there = client.vaults()
        for v in (cfg["vault"], cfg.get("shared")):
            if v and v["id"] not in there:
                raise OnePasswordError("vault", f"the service account does not reach the vault {v['title']} any more")
        if force:
            self._note(failed={})
        full = force or time.time() - float(notes.get("listed") or 0) > FULL_LOOK
        versions = notes.get("versions") or {}
        lists: dict[str, dict[str, dict[str, str]]] = {}
        # an entry without an item may have one of its name there: from a pass that was cut off, or from a person
        unknown = any(not e.get("op") or e["op"]["vault"] not in ids for e in self.vault.state()["entries"].values())
        for vid in ids:
            if full or unknown or versions.get(vid) != there[vid]["version"]:
                lists[vid] = client.overviews(vid)
        for vid, found in lists.items():
            self._pull(client, cfg, vid, found, force)
        self._push(client)
        self._empty_trash(client, ids)
        self._note(versions={v: there[v]["version"] for v in ids}, **({"listed": time.time()} if full else {}))

    def _pull(self, client: Client, cfg: dict, vid: str, found: dict[str, dict[str, str]], force: bool) -> None:
        state = self.vault.state()
        entries, private = state["entries"], vid == cfg["vault"]["id"]
        trash = {t["item"] for t in (state["onepassword"].get("trash") or [])}
        mine = {e["op"]["item"]: n for n, e in entries.items() if e.get("op") and e["op"]["vault"] == vid}
        ignored = {i: v for i, v in (self._notes().get("ignored") or {}).items()
                   if v["vault_id"] != vid or (i in found and not force)}
        changed: list[str] = []
        gone = [n for i, n in mine.items() if i not in found and not entries[n]["op"].get("missing")]
        back = [n for i, n in mine.items() if i in found and entries[n]["op"].get("missing")]
        adopt: dict[str, str] = {}  # item -> name of an entry that belongs here and has no item here yet

        def leave(item: str, why: str, read: bool = False) -> None:
            ignored[item] = {**found[item], "vault": self._title(cfg, vid), "vault_id": vid, "why": why, "read": read}

        new: list[str] = []
        taken = {entries[n]["name"] for n in mine.values()}
        for item, o in sorted(found.items(), key=lambda x: (x[1]["title"], x[0])):
            title = o["title"]
            if item in mine:
                if entries[mine[item]]["op"]["at"] != o["at"]:
                    changed.append(item)
            elif item in trash or title == PROBE:
                continue
            elif (ignored.get(item) or {}).get("read") and ignored[item]["at"] == o["at"] and title not in entries:
                continue  # it was read and is no use, and it is still the same
            elif not valid_name(title) or title in RESERVED:
                leave(item, "its title cannot be a name in Proxer (lowercase letters, digits and . _ / -)")
            elif title.startswith(INPUTS_PREFIX) and not private and title not in entries:
                leave(item, f"names under {INPUTS_PREFIX} belong to machines, apps and jobs")
            elif title in taken or title in adopt.values():
                leave(item, "another item has this name")
            elif title in entries:
                e = entries[title]
                if self._wanted(cfg, state, e) == vid and (not e.get("op") or e["op"]["vault"] != vid):
                    adopt[item] = title
                else:
                    leave(item, "another item has this name")
            else:
                new.append(item)
                taken.add(title)
                ignored.pop(item, None)
        # one that cannot be read is left for the next full look
        items = client.get(vid, [*changed, *adopt, *new], set()) if changed or adopt or new else {}
        pulled: list[tuple[str, str]] = []
        with self.vault.edit_state(quiet=True) as now:
            here = now["entries"]
            for n in gone:
                if (op := (here.get(n) or {}).get("op")) and op["item"] in mine:
                    op["missing"] = True
            for n in back:
                if op := (here.get(n) or {}).get("op"):
                    op.pop("missing", None)
            for i in changed:
                e = here.get(mine[i])
                if i in items and e and e.get("op") and e["op"]["item"] == i:
                    if why := self._take(e, items[i], found[i]["at"]):
                        leave(i, why, read=True)
                    else:
                        ignored.pop(i, None)
                        if e["op"].pop("took", None):
                            pulled.append(("update", e["name"]))
            for i, n in adopt.items():
                e = here.get(n)
                if i in items and e and (not e.get("op") or e["op"]["vault"] != vid):
                    if e.get("op"):
                        now["onepassword"].setdefault("trash", []).append(
                            {"vault": e["op"]["vault"], "item": e["op"]["item"]})
                    said = read_item(items[i])  # what somebody noted there stays, unless there is something here
                    e["description"] = e.get("description") or said["description"]
                    e["tags"] = e.get("tags") or said["tags"]
                    e["op"] = {"vault": vid, "item": i, "at": found[i]["at"],
                               "digest": self._digest_there(e, items[i])}  # differs: what is here is written there
                    ignored.pop(i, None)
            for i in new:
                if i not in items or found[i]["title"] in here:
                    continue
                e, why = self._make_entry(items[i], now, private)
                if e is None:
                    leave(i, why, read=True)
                    continue
                e["op"] = {"vault": vid, "item": i, "at": found[i]["at"], "digest": self._digest_there(e, items[i])}
                here[e["name"]] = e
                if cfg.get("shared") and is_shared(e["name"], e["env"], now.get("sharing")) == private:
                    e["agents"] = not private  # it stays in the vault somebody put it in
                pulled.append(("create", e["name"]))
        self._note(ignored=ignored)
        for action, name in pulled:
            self.vault.audit(action, name, ACTOR)
        if pulled:
            log.info("1Password: %d secret(s) changed there", len(pulled))
            self.on_pulled()

    @staticmethod
    def _title(cfg: dict, vid: str) -> str:
        return next(v["title"] for v in (cfg["vault"], cfg.get("shared")) if v and v["id"] == vid)

    @staticmethod
    def _digest_said(e: dict, said: dict) -> str:
        return digest({**said, "value": said["value"] or "", "env": said["env"] or e["env"],
                       "kind": said["kind"] if said["ours"] else e["kind"]})

    def _digest_there(self, e: dict, item: Any) -> str:
        return self._digest_said(e, read_item(item))

    @staticmethod
    def _value_there(said: dict) -> str:
        """Of the value and the fields of an item, to notice that only something else about it changed."""
        return hashlib.sha256(json.dumps([said["value"], said["fields"]], sort_keys=True).encode()).hexdigest()

    def _take(self, e: dict, item: Any, at: str) -> str:
        """What an item says now, into its entry. Returns why it cannot be taken; the entry stays as it is then."""
        said, op = read_item(item), e["op"]
        op["at"] = at
        if op["digest"] != digest(e):
            return ""  # changed here as well and not written yet: that wins
        if op.get("altered"):
            if op.get("there") == self._value_there(said):  # still what 1Password made of it, not what somebody typed
                said.update(value=e["value"], fields=dict(e.get("fields") or {}))
            else:
                op.pop("altered")
                op.pop("there", None)
        if said["value"] is None or (said["value"] == "" and e["value"] != ""):
            return "it has no value any more, so Proxer keeps the last one"
        if e["kind"] in ("password", "token") and len(said["value"]) < MIN_PASSWORD:
            return f"a {e['kind']} needs at least {MIN_PASSWORD} characters, so Proxer keeps the last one"
        try:
            Vault._validate(e["name"], said["value"], e["kind"], said["fields"])
        except ValueError:
            return "its value does not fit in Proxer, so the last one stays"
        there, now = self._digest_said(e, said), time.time()
        if said["value"] != e["value"] or said["fields"] != (e.get("fields") or {}):
            e.update(value=said["value"], fields=said["fields"], version=e.get("version", 1) + 1, value_by=ACTOR,
                     info=_derive_info(e["kind"], said["value"], said["fields"]))
        e.update(description=said["description"], tags=said["tags"])
        if there != op["digest"]:
            e.update(updated=now, updated_by=ACTOR)
            op["took"] = True
        op["digest"] = there  # another title, kind or environment there: differs from the entry and is set right
        return ""

    def _make_entry(self, item: Any, state: dict, private: bool) -> tuple[dict | None, str]:
        said, now = read_item(item), time.time()
        if said["value"] is None or (said["value"] == "" and not said["ours"]):
            return None, "it has no value"
        kind = said["kind"]
        if kind in ("password", "token") and len(said["value"]) < MIN_PASSWORD:
            return None, f"a {kind} needs at least {MIN_PASSWORD} characters"
        name = said["name"]
        env = "modules" if name.startswith(INPUTS_PREFIX) else \
            said["env"] if said["env"] in state["envs"] and said["env"] != "modules" else DEFAULT_ENV
        try:
            Vault._validate(name, said["value"], kind, said["fields"])
        except ValueError:
            return None, "its value does not fit in Proxer"
        return {"name": name, "kind": kind, "value": said["value"], "fields": said["fields"], "env": env,
                "description": said["description"], "tags": said["tags"], "created": now, "updated": now,
                "created_by": ACTOR, "updated_by": ACTOR, "version": 1, "value_by": ACTOR,
                "info": _derive_info(kind, said["value"], said["fields"])}, ""

    def _push(self, client: Client) -> None:
        state = self.vault.state()
        cfg = state.get("onepassword")
        if not cfg:
            return
        known = self._notes().get("failed") or {}
        waiting = [e for e in self._pending(cfg, state) if not self._refused(known, cfg, state, e)]
        failed = {n: f for n, f in known.items() if n in state["entries"] and n not in {e["name"] for e in waiting}}
        creates: dict[str, list[dict]] = {}
        updates: dict[str, list[dict]] = {}
        for e in waiting:
            want = self._wanted(cfg, state, e)
            same = e.get("op") and e["op"]["vault"] == want and not e["op"].get("missing")
            (updates if same else creates).setdefault(want, []).append(e)

        def fail(e: dict, why: str, **more: float) -> None:
            failed[e["name"]] = {"digest": self._tried(cfg, state, e), "why": why, **more}
            self._note(failed=failed)

        broken = 0

        def wrong(e: dict, err: OnePasswordError) -> None:
            """A request about this one entry failed. The others go on, and it is tried again later: nobody knows
            whether it is the entry. Many in a row, or a reason that is not about one: the pass ends."""
            nonlocal broken
            broken += 1
            if err.kind != "error" or broken > MANY:
                raise err
            fail(e, err.message, again=time.time() + RETRY[-1])

        def create(vid: str, part: list[dict]) -> Iterator[tuple[dict, Any, str]]:
            nonlocal broken
            try:
                answer = client.create(vid, [new_item(e, vid) for e in part])
            except OnePasswordError as err:
                if err.kind != "error" or len(part) == 1:
                    wrong(part[0], err)
                    return
                half = len(part) // 2  # find the one it is about
                yield from create(vid, part[:half])
                yield from create(vid, part[half:])
                return
            broken = 0
            for e, (item, why) in zip(part, answer, strict=True):
                yield e, item, why

        for vid, todo in creates.items():
            for part in _batches(todo):
                for e, item, why in create(vid, part):
                    if item is None:
                        fail(e, why)
                    else:
                        self._written(e, item, vid)
        for vid, todo in updates.items():
            unread: set[str] = set()
            items = client.get(vid, [e["op"]["item"] for e in todo], unread)
            for e in todo:
                if e["op"]["item"] in unread:
                    fail(e, "1Password could not read its item", again=time.time() + RETRY[-1])
                    continue
                if (item := items.get(e["op"]["item"])) is None:
                    with self.vault.edit_state(quiet=True) as now:
                        if (op := (now["entries"].get(e["name"]) or {}).get("op")) and op == e["op"]:
                            op["missing"] = True
                    continue
                try:
                    item = client.put(changed_item(item, e))
                except OnePasswordError as err:
                    wrong(e, err)
                    continue
                broken = 0
                self._written(e, item, vid)
        self._note(failed=failed)

    def _refused(self, known: dict, cfg: dict, state: dict, e: dict, now: float | None = None) -> bool:
        """This was tried the way it is and did not work, and it is not time to try it again."""
        f = known.get(e["name"]) or {}
        return f.get("digest") == self._tried(cfg, state, e) and (now or time.time()) < f.get("again", float("inf"))

    def _tried(self, cfg: dict, state: dict, e: dict) -> str:
        """What a refused attempt was about: tried again when the entry or its vault is another one. The notes are
        no place for something made from the value alone."""
        return hashlib.sha256(f"{cfg['token']}|{self._wanted(cfg, state, e)}|{digest(e)}".encode()).hexdigest()

    def _written(self, e: dict, item: Any, vid: str) -> None:
        """Remember the item of an entry. Its value is compared with what was sent."""
        said = read_item(item)
        want = {k: v for k, v in (e.get("fields") or {}).items() if v != ""}
        op: dict[str, Any] = {"vault": vid, "item": item.id, "at": item.updated_at.isoformat(), "digest": digest(e)}
        if (said["value"] or "") != e["value"] or {k: said["fields"].get(k) for k in want} != want:
            op.update(altered=True, there=self._value_there(said))
        with self.vault.edit_state(quiet=True) as state:
            now = state["entries"].get(e["name"])
            trash = state["onepassword"].setdefault("trash", []) if state.get("onepassword") else []
            if now is None or now.get("created") != e.get("created"):  # deleted meanwhile
                trash.append({"vault": vid, "item": item.id})
                return
            was = now.get("op")
            if was and was["item"] != item.id:  # it was in the other vault
                trash.append({"vault": was["vault"], "item": was["item"]})
            now["op"] = op
        if item.id in (ignored := self._notes().get("ignored") or {}):  # what was wrong with it is overwritten
            self._note(ignored={i: v for i, v in ignored.items() if i != item.id})

    def _empty_trash(self, client: Client, ids: list[str]) -> None:
        trash = (self.vault.onepassword() or {}).get("trash") or []
        done: set[str] = {t["item"] for t in trash if t["vault"] not in ids}
        for vid in ids:
            todo = [t["item"] for t in trash if t["vault"] == vid]
            for i in range(0, len(todo), READ_BATCH):
                done |= set(client.delete(vid, todo[i:i + READ_BATCH]))
        if not trash:
            return
        with self.vault.edit_state(quiet=True) as state:
            if state.get("onepassword"):
                left = state["onepassword"].get("trash") or []
                state["onepassword"]["trash"] = [t for t in left if t["item"] not in done]

    # --- in the background ------------------------------------------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="onepassword", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None

    def notify(self) -> None:
        """An entry changed: write it soon. Never blocks, never raises."""
        self._wake.set()

    def due(self, woken: bool, now: float | None = None) -> bool:
        """Whether a pass is worth its requests."""
        now = now or time.time()
        state = self.vault.state()
        cfg, notes = state.get("onepassword"), self._notes()
        if not cfg:
            return False
        error, tries = notes.get("last_error"), int(notes.get("retry") or 0)
        if error:
            wait = RETRY[-1] if error["kind"] == "limit" else RETRY[min(max(tries, 1), len(RETRY)) - 1]
            return now - float(error["at"]) >= wait
        if now - float(notes.get("last_sync") or 0) >= POLL or (cfg.get("trash") and woken):
            return True
        known = notes.get("failed") or {}
        return any(not self._refused(known, cfg, state, e, now) for e in self._pending(cfg, state))

    def _loop(self) -> None:
        while not self._stop.is_set():
            woken = self._wake.wait(TICK)
            while self._wake.is_set() and not self._stop.is_set():  # several changes in a row become one pass
                self._wake.clear()
                self._stop.wait(DEBOUNCE)
            if self._stop.is_set():
                return
            try:
                if self.due(woken):
                    self.sync()
            except OnePasswordError:
                pass  # noted and logged by sync()
            except (VaultError, OSError) as e:
                log.warning("1Password: the secret store cannot be read: %s", type(e).__name__)
            except Exception:  # the thread must survive
                log.exception("1Password: a pass stopped")


def _batches(entries: list[dict]) -> Iterator[list[dict]]:
    part: list[dict] = []
    size = 0
    for e in entries:
        mine = len(e["value"]) + sum(len(v) for v in (e.get("fields") or {}).values()) + 500
        if part and (len(part) >= CREATE_BATCH or size + mine > BATCH_BYTES):
            yield part
            part, size = [], 0
        part.append(e)
        size += mine
    if part:
        yield part
