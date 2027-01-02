"""1Password as the secret store: the entries live in a vault there, as items people can read and edit in their app.

Once it is switched on, ``vault.enc`` is the encrypted copy Proxer works with. It stays because every run, every command
in the shell and every restart needs secrets at once, 1Password can be down, and a service account may only send so many
requests (1,000 a day for all service accounts of a personal or family account). So a change is made in the copy and
written to 1Password right after it, and what changed in 1Password is fetched every few minutes:

* **Which side wins.** What Proxer changed and has not written yet wins over what is there; otherwise the item in
  1Password is the truth. 1Password keeps the older versions of an item.
* **Names.** The title of an item is for people: what the secret belongs to and what it is (onepassword_looks.py). Which
  entry an item is says ``op`` of the entry (the item's id) and, for an installation that starts anew, the field
  ``name`` in the item's section "Proxer". So an item can be renamed there, and a title somebody gave it stays.
* **Types.** An item gets the type that fits, with user name, address and database in the fields that type has for them.
  They are filled in for people: what Proxer filled in (listed in the field ``filled in``) is never taken in as
  part of the entry, and a value somebody changed there is left alone.
* **Items from before that** (title = name, no ``look`` in ``op``) stay as they are until a person has them changed
  (``preview``, ``tidy``). 1Password cannot change the type of an item, so such an item is made anew, read back and
  compared, then the entry points to it, and only then the old one goes to the archive. Each step is noted, so a pass
  that was cut off goes on where it was.
* **Gone there.** An item that is not in its vault any more takes nothing away here: it is listed, and a person puts it
  back or deletes it here as well.
* **One item never stops the others.** A request about several items that 1Password refuses as a whole is halved until
  it is clear which one it is about. Before something is deleted there, the list says whether it is still there.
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
from itertools import chain
from pathlib import Path
from typing import Any

from . import __version__
from .engine.masking import MIN_MASKED, Masks
from .onepassword_looks import (
    LOGIN,
    NOTE,
    PASSWORD,
    SSH_KEY,
    STANDARD,
    TOKEN,
    Look,
    by_name,
    openssh,
    plain,
    same_key,
)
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
MAIN = {TOKEN: "credential", NOTE: ""}  # the built-in field of the item's type that holds the value; else password
VALUE = "value"
REFUSED = "1Password does not take it in this form"
COPIED = ("Text", "Concealed", "Url", "Email", "Phone", "Date", "MonthYear", "Totp")  # what can move to another item
ALTERED = "1Password does not keep the value exactly as it is, so Proxer goes on using its own copy"
RESERVED = {"audit", "generate", "usage"}  # routes of /api/secrets, no names


class OnePasswordError(Exception):
    """``kind``: token | limit | vault | network | error (may be about one item only). Never carries a secret value."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind, self.message = kind, message


TEXTS = {
    "token": "1Password does not accept the token of the service account (wrong, expired or revoked)",
    "limit": "the service account has used up its requests for now; Proxer goes on by itself later",
    "network": "1Password cannot be reached",
}


QUOTED = re.compile(r"""(["`])[^"`]*(?:\1|$)|'[^'\s]+'""")
IDENT = re.compile(r"[a-z0-9]{26}|[\w.+-]+@[\w-]+\.[\w.]+|https?://\S+|ops_\S+|(?=\S*\d)[\w+/=-]{20,}", re.IGNORECASE)


def told(text: str, secrets: list[str] | None) -> str:
    """What the SDK said, without anything that may be a value, an id, an address or an account. Empty when nobody can
    say that: the ``secrets`` are not known, or one that is too short to be hidden is in it."""
    if secrets is None or any(s.strip() and len(s.strip()) < MIN_MASKED and s.strip() in text for s in secrets):
        return ""
    line = next((ln.strip() for ln in Masks(secrets).text(text).splitlines() if ln.strip()), "")
    line = re.sub(r"\s+", " ", IDENT.sub("…", QUOTED.sub("…", line)))
    return line if len(line) <= 200 else f"{line[:200]}…"


def explain(e: BaseException, login: bool = False, doing: str = "",
            secrets: list[str] | None = None) -> OnePasswordError:
    """An error of the SDK in Proxer's words. ``login``: while it logged in, where a token it cannot parse is one.
    ``doing``: what it was asked to do. Its own text is kept only as ``told`` leaves it."""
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
    said = told(text, secrets) or name
    return OnePasswordError("error", f"1Password answered with an error when it was asked to {doing}: {said}" if doing
                            else f"1Password answered with an error ({said})")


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


def _filled(item: Any, meta: dict[str, str]) -> set[int]:
    """Positions of the fields Proxer filled in for people."""
    ids = {x.strip() for x in meta.get("filled_in", "").split(",")} - {""}
    titles = {t for std in STANDARD.values() for i, t in std.items() if i in ids}
    return {n for n, f in enumerate(item.fields) if f.section_id not in (META_SECTION, SECRET_SECTION)
            and (f.id in ids or f.title in titles)}


def _meta(item: Any) -> dict[str, str]:
    return {_norm(f.title): f.value for f in item.fields if f.section_id == META_SECTION}


def read_item(item: Any) -> dict[str, Any]:
    """What an item says: value, fields, description, tags, and name, kind and env when Proxer wrote it (else the title,
    a guess, and None). ``value`` None: it has nothing that could be one."""
    meta, main = _meta(item), _main_field(item)
    filled = _filled(item, meta)
    fields: dict[str, str] = {}
    for n, f in enumerate(item.fields):
        key = _norm(f.title)
        if f is not main and f.section_id != META_SECTION and n not in filled and f.value != "" \
                and FIELD_RE.match(key) and f.field_type.value in ("Text", "Concealed", "Url", "Email"):
            fields.setdefault(key, f.value)
    value, notes, category = main.value if main is not None else None, item.notes or "", item.category.value
    if main is not None and main.field_type.value == "SshKey":
        value = openssh(main.value)
        public = getattr(main.details.content, "public_key", "") if main.details is not None else ""
        if public and public.split()[:2] != fields.get("public_key", "").split()[:2]:
            fields["public_key"] = public
    if value is None and not meta and category == "SecureNote" and notes:
        value, notes = notes, ""
    guess = {"Login": "password", "Password": "password", "Database": "password", "ApiCredentials": "token",
             "SshKey": "ssh-key"}.get(category, "text")
    kind, name = meta.get("kind"), meta.get("name", "")
    return {"name": name if valid_name(name) else item.title, "value": "" if value is None and meta else value,
            "fields": fields, "description": notes, "tags": list(item.tags or []), "env": meta.get("environment"),
            "ours": bool(meta), "kind": kind if kind in KINDS else guess, "styled": valid_name(name),
            "replaces": meta.get("replaces", "")}


def said_about(e: dict[str, Any], item: Any) -> dict[str, Any]:
    """``read_item`` for the item of an entry: an SSH key 1Password only wrote in another form is the same value."""
    said = read_item(item)
    if said["value"] and said["value"] != e["value"] and same_key(said["value"], e["value"]):
        said["value"] = e["value"]
    return said


def _field(title: str, value: str, section: str | None, secret: bool, ident: str | None = None) -> Any:
    from onepassword.types import ItemField, ItemFieldType

    return ItemField(id=ident or f"{section}_{title}".replace(" ", "_"), title=title, section_id=section, value=value,
                     field_type=ItemFieldType.CONCEALED if secret else ItemFieldType.TEXT)


def _entry_fields(e: dict[str, Any]) -> dict[str, str]:
    return {k: v for k, v in sorted((e.get("fields") or {}).items()) if v != ""}


def _filled_in(e: dict[str, Any], look: Look) -> list[str]:
    """The standard fields that say something about the entry that is no part of it."""
    return [k for k in look.fields if k != "username" or not _entry_fields(e).get("user")]


def _meta_fields(e: dict[str, Any], look: Look | None, replaces: str = "") -> dict[str, str]:
    out = {"name": e["name"], "kind": e["kind"], "environment": e["env"]}
    if look and (filled := _filled_in(e, look)):
        out["filled in"] = ", ".join(filled)
    return out | ({"replaces": replaces} if replaces else {})


def _sections() -> list[Any]:
    from onepassword.types import ItemSection

    return [ItemSection(id=SECRET_SECTION, title="Secret"), ItemSection(id=META_SECTION, title="Proxer")]


def _website(url: str) -> Any:
    from onepassword.types import AutofillBehavior, Website

    # the exact host and port: in a homelab many services share one address or one domain
    return Website(url=url, label="website", autofill_behavior=AutofillBehavior.EXACTDOMAIN)


def new_item(e: dict[str, Any], vault_id: str, look: Look, replaces: str = "") -> Any:
    from onepassword.types import ItemCategory, ItemCreateParams, ItemField, ItemFieldType, ItemSection

    sections, want = _sections(), _entry_fields(e)
    if look.category == SSH_KEY:
        fields = [ItemField(id="private_key", title="private key", section_id="", value=e["value"],
                            field_type=ItemFieldType.SSHKEY)]
        sections.insert(0, ItemSection(id="", title=""))
    else:
        main = MAIN.get(look.category, "password")
        fields = [_field(main, e["value"], None, True, main) if main else
                  _field(VALUE, e["value"], SECRET_SECTION, True)]
    fields += [_field(STANDARD[look.category][k], v, None, False, k) for k, v in look.fields.items()]
    if "username" in look.fields:
        want.pop("user", None)
    fields += [_field(k, v, SECRET_SECTION, k not in ("public_key", "user")) for k, v in want.items()]
    fields += [_field(k, v, META_SECTION, False) for k, v in _meta_fields(e, look, replaces).items()]
    return ItemCreateParams(
        category=ItemCategory(look.category), vault_id=vault_id, title=look.title, notes=e.get("description") or "",
        tags=list(e.get("tags") or []), fields=fields, sections=sections,
        websites=[_website(look.website)] if look.website else None)


def carry_over(old: Any, new: Any, e: dict[str, Any], op: dict[str, Any]) -> str:
    """Into ``new``, which takes the place of ``old``: what somebody added there, and the title they gave it. Returns
    what cannot be taken along."""
    last, main, want = op.get("look") or {}, _main_field(old), _entry_fields(e)
    if "title" in op and old.title != op["title"]:
        new.title = old.title
    lost = "a file" if old.files or old.document else ""
    for f in old.fields:
        key = _norm(f.title)
        mine = f is main or f.section_id in (META_SECTION, SECRET_SECTION) or (key == "user" and key in want) \
            or (f.id in (last.get("fields") or {}) and f.value == last["fields"][f.id])
        if mine or f.value == "":
            continue
        if f.field_type.value not in COPIED or f.id in ("password", "credential", "private_key"):
            lost = lost or f"the field {f.title}"
            continue
        # a field of theirs that is part of the entry since then stays where they put it
        new.fields = [x for x in new.fields if x.id != f.id and not (x.section_id == SECRET_SECTION and x.title == key)]
        new.fields.append(f.model_copy(update={"details": None, "value": want.get(key, f.value)}))
        if f.section_id is not None and f.section_id not in {s.id for s in new.sections}:
            new.sections += [s for s in old.sections if s.id == f.section_id]
    sites = [w for w in old.websites if w.url != last.get("website")]
    if sites:
        new.websites = [*(w for w in new.websites or [] if w.url not in {s.url for s in sites}), *sites]
    return lost


def changed_item(item: Any, e: dict[str, Any], look: Look | None, op: dict[str, Any]) -> Any:
    """The item with what the entry says now. What somebody added to it or changed about its title, user name and so on
    in 1Password stays. ``look`` None: an item from before there were titles for people, left as it is."""
    item = item.model_copy(deep=True)
    last, known = op.get("look") or {}, STANDARD.get(item.category.value, {})
    std = {k: v for k, v in (look.fields if look else {}).items() if k in known}
    shown, main, want = last.get("fields") or {}, _main_field(item), _entry_fields(e)
    if look:
        look = look._replace(fields=dict(std))
    if main is None:
        if e["value"] != "":  # an empty field is not kept there
            item.fields.append(_field(VALUE, e["value"], SECRET_SECTION, True))
    elif not (main.field_type.value == "SshKey" and same_key(main.value, e["value"])):
        main.value = e["value"]
    keep = []
    for f in item.fields:
        key, own = _norm(f.title), f.section_id == SECRET_SECTION
        ident = f.id if f.id in known and not own and f.section_id != META_SECTION else ""
        if f is main or f.section_id == META_SECTION or not FIELD_RE.match(key):
            keep.append(f)
        elif own and key == "user" and "username" in std:
            continue  # it has a field of its own now
        elif key in want and (own or key == "user" or ident not in (last.get("filled") or [])):
            f.value = want.pop(key)
            std.pop(ident, None)
            keep.append(f)
        elif ident and look:
            wanted = std.pop(ident, None)
            if f.value in ("", shown.get(ident)):
                if wanted is None:
                    continue
                f.value = wanted
            keep.append(f)
        elif not own or (main is None and key == VALUE):
            keep.append(f)  # not one of Proxer's
    if "username" in std:
        want.pop("user", None)
    item.fields = keep + [_field(known[k], v, None, False, k) for k, v in std.items()
                          if shown.get(k) != v or k not in (last.get("filled") or [])] + \
        [_field(k, v, SECRET_SECTION, k not in ("public_key", "user")) for k, v in want.items()]
    meta = _meta_fields(e, look, _meta(item).get("replaces", ""))
    item.fields = [f for f in item.fields if f.section_id != META_SECTION or _norm(f.title) != "filled_in"
                   or "filled in" in meta or not look]
    for k, v in meta.items():
        there = next((f for f in item.fields if f.section_id == META_SECTION and _norm(f.title) == _norm(k)), None)
        if there:
            there.value = v
        else:
            item.fields.append(_field(k, v, META_SECTION, False))
    have = {s.id for s in item.sections}
    item.sections += [s for s in _sections() if s.id not in have]
    if look and item.category.value in (LOGIN, PASSWORD) and look.website != last.get("website", ""):
        item.websites = [w for w in item.websites if w.url != last.get("website")]
        if look.website and look.website not in {w.url for w in item.websites}:
            item.websites.append(_website(look.website))
    if item.title == op.get("title", item.title):
        item.title = look.title if look else e["name"]
    item.notes, item.tags = e.get("description") or "", list(e.get("tags") or [])
    return item


def better_type(have: str, want: str) -> bool:
    """Whether an item should become one of another type. Never a less specific one: what made it specific may only be
    gone for the moment."""
    return want != have and want != NOTE and (want != PASSWORD or have == NOTE)


# --- the SDK, one call at a time ----------------------------------------------------------------------
class Client:
    """The official SDK, used from threads. Every call may raise OnePasswordError."""

    def __init__(self, token: str):
        self.token = token
        self._sdk: Any = None
        self.values: Callable[[], list[str]] | None = None  # every secret there is, to take it out of an error

    def _secrets(self, sent: list[Any]) -> list[str] | None:
        """``sent``: items of this request. They may hold what somebody added in 1Password."""
        if self.values is None:
            return None
        return [self.token, *self.values(), *(i.notes for i in sent if i.notes),
                *(f.value for i in sent for f in i.fields if f.field_type.value != "Text" and f.value)]

    def _run(self, call: Callable[[Any], Any], doing: str, sent: list[Any] | None = None) -> Any:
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
            err = explain(e, login, doing, self._secrets(sent or []))
            if err.kind == "token" and self._sdk is not None:  # a login that has run out: once more, from the start
                self._sdk = None
                return self._run(call, doing, sent)
            self._sdk = None
            log.debug("1Password (%s, %s): %s", err.kind, type(e).__name__, err.message)
            raise err from None  # the SDK's text may repeat what was sent

    def _each(self, ids: list[str], call: Callable[[list[str]], Any], stop: bool) -> Iterator[Any]:
        """``call`` for all of them, or for halves when 1Password refuses it as a whole: one item that is not there is
        no reason to leave out the others. The answers, and (id, error) for those it is about. ``stop``: nothing
        works, so raise instead of asking for every single one."""
        bad, good = 0, False

        def go(part: list[str]) -> Iterator[Any]:
            nonlocal bad, good
            try:
                out = call(part)
            except OnePasswordError as err:
                if err.kind not in ("error", "vault") or (err.kind == "vault" and stop):
                    raise
                if len(part) == 1:
                    bad += 1
                    if stop and bad > MANY and not good:
                        raise
                    yield part[0], err
                elif not stop and bad > MANY and not good:
                    yield from ((i, err) for i in part)
                else:
                    half = len(part) // 2
                    yield from go(part[:half])
                    yield from go(part[half:])
                return
            good = True
            yield out

        for i in range(0, len(ids), READ_BATCH):
            yield from go(ids[i:i + READ_BATCH])

    def vaults(self) -> dict[str, dict[str, Any]]:
        found = self._run(lambda c: c.vaults.list(), "list the vaults")
        return {v.id: {"id": v.id, "title": v.title, "items": v.active_item_count, "version": v.content_version}
                for v in found}

    def overviews(self, vault: str) -> dict[str, dict[str, str]]:
        return {i.id: {"title": i.title, "at": i.updated_at.isoformat()}
                for i in self._run(lambda c: c.items.list(vault), "list the items") if i.state.value == "active"}

    def get(self, vault: str, ids: list[str], unread: set[str] | None = None) -> dict[str, Any]:
        """Those that are there. ``unread`` gets the ones 1Password could not read; without it that is an error."""
        out = {}

        def read(part: list[str]) -> list[tuple[str, Any]]:
            answer = self._run(lambda c: c.items.get_all(vault, part), "read items")
            return list(zip(part, answer.individual_responses, strict=True))

        for got in self._each(ids, read, stop=True):
            for i, r in got if isinstance(got, list) else [got]:
                if isinstance(r, OnePasswordError):
                    if unread is None:
                        raise r
                    unread.add(i)
                elif r.content is not None:
                    out[r.content.id] = r.content
                elif getattr(r.error, "type", "") != "itemNotFound":
                    if unread is None:
                        raise OnePasswordError("error", "1Password could not read an item")
                    unread.add(i)
        return out

    def create(self, vault: str, items: list[Any]) -> list[tuple[Any | None, str]]:
        """(the item, why not) for each."""
        answer = self._run(lambda c: c.items.create_all(vault, items), "create items", items)
        return [(r.content, "" if r.content is not None else _reason(r.error)) for r in answer.individual_responses]

    def put(self, item: Any) -> Any:
        return self._run(lambda c: c.items.put(item), "change an item", [item])

    def delete(self, vault: str, ids: list[str]) -> dict[str, str]:
        """For each why it is still there; empty when it is gone now."""
        out = dict.fromkeys(ids, "1Password did not say whether it is deleted")

        def remove(part: list[str]) -> dict[str, str]:
            answer = self._run(lambda c: c.items.delete_all(vault, part), "delete items")
            return {i: "" if r.error is None or getattr(r.error, "type", "") == "itemNotFound" else
                    _reason(r.error, "1Password did not delete it") for i, r in answer.individual_responses.items()}

        for got in self._each(ids, remove, stop=False):
            out |= got if isinstance(got, dict) else {got[0]: got[1].message}
        return out

    def archive(self, vault: str, item: str) -> None:
        self._run(lambda c: c.items.archive(vault, item), "archive an item")


def _reason(error: Any, otherwise: str = "1Password did not take it") -> str:
    return {"itemStatusTooBig": "it is too big for an item in 1Password",
            "itemStatusPermissionError": "the service account may not write in this vault",
            "itemValidationError": REFUSED}.get(
        getattr(error, "type", ""), otherwise)


def probe(client: Client, vault: dict[str, Any]) -> None:
    """Can the service account create, read and delete in this vault, and does a value come back as it was sent?"""
    value = f"first line\n{generate_password(24)}\n  last line: \"quotes\" \\ $ ü\n"
    entry = {"name": PROBE, "kind": "text", "env": DEFAULT_ENV, "value": value, "fields": {}, "tags": [],
             "description": "Proxer checks that it can write here. This item can be deleted."}
    where = f"the vault {vault['title']}"
    try:
        (item, why), = client.create(vault["id"], [new_item(entry, vault["id"], Look(PROBE, NOTE))])
        if item is None:
            raise OnePasswordError("vault", f"{where}: {why}")
        try:
            back = client.get(vault["id"], [item.id]).get(item.id)
            if back is None or read_item(back)["value"] != value:
                raise OnePasswordError("vault", f"{where}: a value did not come back the way it was written")
        finally:
            kept = client.delete(vault["id"], [item.id])[item.id]
        if kept:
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
        self.looks: Callable[[dict[str, dict]], dict[str, Look]] = by_name  # title and type of every entry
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
        self._client.values = self._values
        return self._client

    def _values(self) -> list[str]:
        """Every secret there is, to take it out of an error."""
        return [v for e in self.vault.entries()
                for v in (e["value"], *(f for k, f in (e.get("fields") or {}).items() if k != "user")) if v]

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
        failed, left = notes.get("failed") or {}, notes.get("leftover") or {}
        trash = cfg.get("trash") or []
        return {
            "on": True, "mode": "two" if cfg.get("shared") else "one", "vault": cfg["vault"],
            "shared": cfg.get("shared"), "since": cfg.get("since"), "by": cfg.get("by"),
            "entries": len(state["entries"]), "pending": len(pending),
            "waiting_deletes": sum(1 for t in trash if t["item"] not in left),
            "syncing": self._busy, "last_sync": notes.get("last_sync"), "last_error": notes.get("last_error"),
            "missing": [n for n, e in sorted(state["entries"].items()) if (e.get("op") or {}).get("missing")],
            "failed": [{"name": n, "why": ALTERED if (e.get("op") or {}).get("altered") else failed[n]["why"]}
                       for n, e in sorted(state["entries"].items())
                       if n in failed or (e.get("op") or {}).get("altered")],
            "tidy": {"old": sum(1 for e in state["entries"].values() if self._old_style(e)),
                     "waiting": sum(1 for e in state["entries"].values() if (e.get("op") or {}).get("tidy")),
                     "failed": [{"name": n, "why": why} for n, why in sorted((notes.get("tidy_failed") or {}).items())
                                if n in state["entries"]]},
            "leftover": sorted(({"title": left[t["item"]]["title"], "vault": left[t["item"]]["vault"],
                                 "why": left[t["item"]]["why"]} for t in trash if t["item"] in left),
                               key=lambda i: i["title"]),
            "ignored": sorted(({"title": i["title"], "vault": i["vault"], "why": i["why"]}
                               for i in (notes.get("ignored") or {}).values()), key=lambda i: i["title"]),
        }

    def report(self, may_list: Callable[[str], bool]) -> dict[str, Any]:
        """``status`` for everybody who may read: how it goes, without the vaults and the account. Entries by name only
        when ``may_list`` says so; the numbers count all of them."""
        st = self.status()
        if not st["on"]:
            return {"on": False}
        vaults = [v[k] for v in (st["vault"], st["shared"]) if v for k in ("title", "id")]

        def clean(text: str) -> str:
            for v in sorted(vaults, key=len, reverse=True):
                text = re.sub(rf"(?<!\w){re.escape(v)}(?!\w)", "…", text)
            return text

        error = st["last_error"]
        return {"on": True, "syncing": st["syncing"], "last_sync": st["last_sync"],
                "last_error": {**error, "message": clean(error["message"])} if error else None,
                "entries": st["entries"], "pending": st["pending"], "missing": len(st["missing"]),
                "failed": len(st["failed"]), "waiting_deletes": st["waiting_deletes"], "leftover": len(st["leftover"]),
                "unused_items": len(st["ignored"]),
                "missing_names": [n for n in st["missing"] if may_list(n)],
                "failed_names": [{"name": f["name"], "why": clean(f["why"])} for f in st["failed"]
                                 if may_list(f["name"])]}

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
                left = {i: v if isinstance(v, dict) else {"vault": v} for i, v in (state.get("op_trash") or {}).items()}
                trash += [{**t, "item": i} for i, t in left.items() if t["vault"] in ids]  # before it was switched off
                state["op_trash"] = {i: t for i, t in left.items() if t["vault"] not in ids}
                for e in state["entries"].values():
                    if e.get("op") and e["op"]["vault"] not in ids:  # the other vault keeps what it has
                        del e["op"]
                        e["op_drop"] = True
                state["onepassword"] = {"token": token, "vault": chosen[0],
                                        "shared": chosen[1] if len(chosen) > 1 else None,
                                        "since": (old or {}).get("since") or time.time(), "by": actor, "trash": trash}
            self._client = client
            self._note(versions={}, listed=0, ignored={}, failed={}, leftover={}, last_error=None, retry=0,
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
                state.setdefault("op_trash", {}).update(
                    {t["item"]: {k: v for k, v in t.items() if k != "item"} for t in was.get("trash") or []})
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
            with self.vault.edit_state(quiet=True) as state:
                if e := state["entries"].get(name):
                    e.pop("op", None)
                    e["op_drop"] = True
            self._note(failed={n: f for n, f in (self._notes().get("failed") or {}).items() if n != name})
        self.notify()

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
                self._note(last_error={"at": time.time(), "kind": e.kind, "message": e.message}, by=__version__,
                           retry=int(notes.get("retry") or 0) + 1)
                log.warning("The secrets are not in step with 1Password (%s). %s", e.kind, e.message)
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
        self._tidy(client)
        self._empty_trash(client, cfg, ids, force)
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
        follow: dict[str, str] = {}  # item -> name of the entry whose item it was made to replace (_tidy)
        making = {e["op"]["next"] for e in entries.values() if (e.get("op") or {}).get("next")}

        def leave(item: str, why: str, name: str = "") -> None:
            """``name``: of the entry it would be. It was read, and is not read again while it is the same."""
            ignored[item] = {**found[item], "vault": self._title(cfg, vid), "vault_id": vid, "why": why, "read": True,
                             "name": name}

        def homeless(name: str) -> bool:
            e = entries.get(name)
            return bool(e) and (not e.get("op") or e["op"]["vault"] != vid) and self._wanted(cfg, state, e) == vid

        def replacement(name: str, item: Any) -> bool:
            """The entry's own item is gone, and this one is Proxer's and holds the same: nothing gets lost."""
            e = entries.get(name)
            return bool(e) and name not in adopt.values() and (e.get("op") or {}).get("vault") == vid \
                and (e["op"].get("missing") or name in gone) and self._wanted(cfg, state, e) == vid \
                and (said := said_about(e, item))["ours"] and said["value"] == e["value"]

        unknown: list[str] = []
        for item, o in sorted(found.items(), key=lambda x: (x[1]["title"], x[0])):
            if item in mine:
                if entries[mine[item]]["op"]["at"] != o["at"]:
                    changed.append(item)
            elif item in trash or item in making or o["title"] == PROBE:
                continue
            elif not ((known := ignored.get(item) or {}).get("read") and known["at"] == o["at"]
                      and not homeless(known.get("name", ""))):
                unknown.append(item)
        # one that cannot be read is listed, and tried again with the next look at the list
        unread: set[str] = set()
        items = client.get(vid, [*changed, *unknown], unread) if changed or unknown else {}
        for i in unread:
            leave(i, "1Password could not read it. Proxer tries again by itself", mine.get(i, ""))
            ignored[i]["read"] = False
        new: list[str] = []
        taken = {entries[n]["name"] for n in mine.values()}
        for item in unknown:
            if item not in items:
                continue
            said = read_item(items[item])
            name = said["name"]
            if not valid_name(name) or name in RESERVED:
                leave(item, "its title cannot be a name in Proxer (lowercase letters, digits and . _ / -)")
            elif said["replaces"] and said["replaces"] == ((entries.get(name) or {}).get("op") or {}).get("item") \
                    and name not in follow.values():
                follow[item] = name
            elif name.startswith(INPUTS_PREFIX) and not private and name not in entries:
                leave(item, f"names under {INPUTS_PREFIX} belong to machines, apps and jobs", name)
            elif replacement(name, items[item]):
                adopt[item] = name
            elif name in taken or name in adopt.values() or (name in entries and not homeless(name)):
                leave(item, "another item has this name", name)
            elif name in entries:
                adopt[item] = name
            else:
                new.append(item)
                taken.add(name)
                ignored.pop(item, None)
        looks: dict[str, Look] = self._looks(entries) if adopt else {}
        pulled: list[tuple[str, str]] = []
        with self.vault.edit_state(quiet=True) as now:
            here = now["entries"]
            for i, n in mine.items():  # from a version that did not note the title: it was the name
                if (e := here.get(n)) and (op := e.get("op")) and op["item"] == i and "title" not in op and i in found:
                    op["title"] = n if op["digest"] == digest(e) else found[i]["title"]
            for i, n in follow.items():
                if (op := (here.get(n) or {}).get("op")) and op["item"] in mine:
                    op.update(next=i, tidy=True)
                    ignored.pop(i, None)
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
                        leave(i, why, e["name"])
                    else:
                        ignored.pop(i, None)
                        if e["op"].pop("took", None):
                            pulled.append(("update", e["name"]))
            for i, n in adopt.items():
                e = here.get(n)
                if i in items and e and (not e.get("op") or e["op"]["vault"] != vid or e["op"].get("missing")):
                    if e.get("op"):
                        now["onepassword"].setdefault("trash", []).append(
                            {"vault": e["op"]["vault"], "item": e["op"]["item"]})
                    said = read_item(items[i])  # what somebody noted there stays, unless there is something here
                    e["description"] = e.get("description") or said["description"]
                    e["tags"] = e.get("tags") or said["tags"]
                    # a digest that differs: what is here is written there
                    e["op"] = self._op_of(e, items[i], vid, found[i]["at"], looks.get(n))
                    ignored.pop(i, None)
            for i in new:
                if i not in items or read_item(items[i])["name"] in here:
                    continue
                e, why = self._make_entry(items[i], now, private)
                if e is None:
                    leave(i, why, read_item(items[i])["name"])
                    continue
                e["op"] = self._op_of(e, items[i], vid, found[i]["at"], self._looks({e["name"]: e}).get(e["name"]))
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

    def _op_of(self, e: dict, item: Any, vid: str, at: str, look: Look | None) -> dict[str, Any]:
        """What is known about an item that was there before its entry knew of it."""
        said = said_about(e, item)
        op = {"vault": vid, "item": item.id, "at": at, "digest": self._digest_said(e, said)}
        # the title is Proxer's own when it would give it today, or when it is the name
        op["title"] = item.title if item.title == e["name"] or (said["styled"] and look and item.title == look.title) \
            else e["name"]
        if said["styled"]:
            fields = {f.id: f.value for n, f in enumerate(item.fields) if n in _filled(item, _meta(item))}
            op["look"] = {"category": item.category.value, "fields": fields, "filled": list(fields),
                          "website": look.website if look else ""}
        if not said["ours"]:
            op["foreign"] = True  # somebody made it: its type is theirs
        return op

    def _looks(self, entries: dict[str, dict]) -> dict[str, Look]:
        try:
            return self.looks(entries)
        except Exception as e:  # noqa: BLE001 - a title is no reason to keep a secret from being written
            log.warning("1Password: titles from the names alone (%s)", type(e).__name__)
            return by_name(entries)

    @staticmethod
    def _value_there(said: dict) -> str:
        """Of the value and the fields of an item, to notice that only something else about it changed."""
        return hashlib.sha256(json.dumps([said["value"], said["fields"]], sort_keys=True).encode()).hexdigest()

    def _take(self, e: dict, item: Any, at: str) -> str:
        """What an item says now, into its entry. Returns why it cannot be taken; the entry stays as it is then."""
        said, op = said_about(e, item), e["op"]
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
        if (look := op.get("look")) and "username" in look["fields"] and "username" not in look["filled"]:
            look["fields"]["username"] = said["fields"].get("user", "")  # so that it is still known as the entry's own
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
            whether it is the entry. Many in a row, or a reason that is not about one: the pass ends. The next one goes
            on with the others."""
            nonlocal broken
            broken += 1
            if err.kind != "error":
                raise err
            fail(e, err.message, again=time.time() + RETRY[-1])
            if broken > MANY:
                raise err

        looks = self._looks(state["entries"]) if waiting else {}
        before: dict[str, Any] = {}  # by name: the item in the other vault, for what somebody added to it
        moved = [e for part in creates.values() for e in part if e.get("op") and not e["op"].get("missing")]
        for vid in {e["op"]["vault"] for e in moved}:
            try:
                there = client.get(vid, [e["op"]["item"] for e in moved if e["op"]["vault"] == vid], set())
            except OnePasswordError as err:
                if err.kind != "error":
                    raise
                continue
            before |= {e["name"]: there[e["op"]["item"]] for e in moved if e["op"]["item"] in there}

        def build(e: dict, vid: str) -> Any:
            out = new_item(e, vid, looks[e["name"]])
            if old := before.get(e["name"]):
                carry_over(old, out, e, e["op"])
            return out

        for vid, todo in creates.items():
            again: list[dict] = []
            for part in chain(_batches(todo), _batches(again)):  # again: as an item of the neutral type
                for e, item, why in self._create(client, vid, part, build):
                    look = looks[e["name"]]
                    if item is not None:
                        broken = 0
                        self._written(e, item, vid, look, plain=e in again)
                    elif e not in again and look != plain(look, e["kind"]) and \
                            (isinstance(why, OnePasswordError) or why == REFUSED):
                        looks[e["name"]] = plain(look, e["kind"])
                        again.append(e)
                    elif isinstance(why, OnePasswordError):
                        wrong(e, why)
                    else:
                        fail(e, why)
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
                    look = looks[e["name"]] if e["op"].get("look") else None  # an old one waits for a person (tidy)
                    item = client.put(changed_item(item, e, look, e["op"]))
                except OnePasswordError as err:
                    wrong(e, err)
                    continue
                broken = 0
                self._written(e, item, vid, look)
        self._note(failed=failed)

    def _create(self, client: Client, vid: str, part: list[dict], build: Callable[[dict, str], Any]
                ) -> Iterator[tuple[dict, Any, str | OnePasswordError]]:
        """(entry, its new item or None, why not). A request that fails as a whole is halved to find the one it
        is about."""
        if not part:
            return
        params = [build(e, vid) for e in part]
        try:
            answer = client.create(vid, params)
        except OnePasswordError as err:
            if err.kind != "error":
                raise
            if there := self._landed(client, vid, part, params):  # an error, and written all the same
                yield from ((e, there[e["name"]], "") for e in part if e["name"] in there)
                yield from self._create(client, vid, [e for e in part if e["name"] not in there], build)
                return
            if len(part) == 1:
                yield part[0], None, err
                return
            half = len(part) // 2
            yield from self._create(client, vid, part[:half], build)
            yield from self._create(client, vid, part[half:], build)
            return
        for e, (item, why) in zip(part, answer, strict=True):
            yield e, item, why

    def _landed(self, client: Client, vid: str, part: list[dict], params: list[Any]) -> dict[str, Any]:
        """By name: the items that are there although the request to create them failed. Made again, they would be
        there twice."""
        state = self.vault.state()
        known = {i for e in state["entries"].values() if (op := e.get("op")) for i in (op["item"], op.get("next"))}
        known |= {t["item"] for t in (state.get("onepassword") or {}).get("trash") or []}
        asked = {e["name"]: (e, _meta(p).get("replaces", "")) for e, p in zip(part, params, strict=True)}
        titles = {p.title for p in params}
        try:
            new = [i for i, o in client.overviews(vid).items() if i not in known and o["title"] in titles]
            items = client.get(vid, new, set()) if new else {}
        except OnePasswordError as err:
            if err.kind != "error":
                raise
            return {}
        out = {}
        for item in items.values():
            e, replaces = asked.get(_meta(item).get("name", ""), (None, ""))
            if e and (said := said_about(e, item))["value"] == e["value"] and said["replaces"] == replaces:
                out[e["name"]] = item
        return out

    def _refused(self, known: dict, cfg: dict, state: dict, e: dict, now: float | None = None) -> bool:
        """This was tried the way it is and did not work, and it is not time to try it again."""
        f = known.get(e["name"]) or {}
        return f.get("digest") == self._tried(cfg, state, e) and (now or time.time()) < f.get("again", float("inf"))

    def _tried(self, cfg: dict, state: dict, e: dict) -> str:
        """What a refused attempt was about: tried again when the entry or its vault is another one. The notes are
        no place for something made from the value alone."""
        return hashlib.sha256(f"{cfg['token']}|{self._wanted(cfg, state, e)}|{digest(e)}".encode()).hexdigest()

    def _op_for(self, e: dict, item: Any, vid: str, look: Look | None) -> dict[str, Any]:
        """The note about an item that was just written. Its value is compared with what was sent."""
        said, want = said_about(e, item), _entry_fields(e)
        op: dict[str, Any] = {"vault": vid, "item": item.id, "at": item.updated_at.isoformat(), "digest": digest(e),
                              "title": look.title if look else e["name"]}
        if look:
            known = {k: v for k, v in look.fields.items() if k in STANDARD.get(item.category.value, {})}
            op["look"] = {"category": item.category.value, "fields": known, "website": look.website,
                          "filled": _filled_in(e, look._replace(fields=known))}
        if (said["value"] or "") != e["value"] or {k: said["fields"].get(k) for k in want} != want:
            op.update(altered=True, there=self._value_there(said))
        return op

    def _written(self, e: dict, item: Any, vid: str, look: Look | None, plain: bool = False) -> None:
        """Remember the item of an entry."""
        op = self._op_for(e, item, vid, look)
        if plain:
            op["plain"] = True
        with self.vault.edit_state(quiet=True) as state:
            now = state["entries"].get(e["name"])
            trash = state["onepassword"].setdefault("trash", []) if state.get("onepassword") else []
            if now is None or now.get("created") != e.get("created"):  # deleted meanwhile
                trash.append({"vault": vid, "item": item.id})
                return
            was = now.get("op")
            if was and was["item"] != item.id:  # it was in the other vault
                trash.append({"vault": was["vault"], "item": was["item"]})
            elif was:
                op.update({k: was[k] for k in ("foreign", "plain", "tidy", "next") if k in was})
            now["op"] = op
        if item.id in (ignored := self._notes().get("ignored") or {}):  # what was wrong with it is overwritten
            self._note(ignored={i: v for i, v in ignored.items() if i != item.id})

    # --- titles and types of items from before there were any ---------------------------------------------------
    @staticmethod
    def _old_style(e: dict) -> bool:
        op = e.get("op")
        return bool(op) and not op.get("look") and not op.get("missing") and not Sync._foreign(e)

    @staticmethod
    def _foreign(e: dict) -> bool:
        """Somebody made the item in 1Password: Proxer does not change what it looks like."""
        return bool(e["op"].get("foreign")) or (not e["op"].get("look") and e.get("created_by") == ACTOR)

    def _plan(self, e: dict, item: Any, look: Look) -> tuple[Any, bool, str]:
        """(the item as it should be, is it a new one, a remark) for an entry. One that is fine comes back the same."""
        op, have, note = e["op"], item.category.value, ""
        if better_type(have, look.category) and not op.get("plain") and not op.get("altered"):
            new = new_item(e, op["vault"], look, op["item"])
            if not (lost := carry_over(item, new, e, op)):
                return new, True, ""
            note = f"The type stays: {lost} cannot be copied to a new item."
        return changed_item(item, e, look, op), False, note

    def _candidates(self, state: dict, names: set[str] | None = None) -> dict[str, list[dict]]:
        """By vault: the entries whose item could be changed now, because both sides are in step."""
        out: dict[str, list[dict]] = {}
        for n, e in sorted(state["entries"].items()):
            op = e.get("op")
            if op and (names is None or n in names) and not op.get("missing") and not self._foreign(e) \
                    and op["digest"] == digest(e):
                out.setdefault(op["vault"], []).append(e)
        return out

    def preview(self) -> dict[str, Any]:
        """What ``tidy`` would change, from the items as they are now. Changes nothing, and carries no values."""
        with self._lock:
            cfg = self.vault.onepassword()
            if not cfg:
                raise OnePasswordError("error", "1Password is not switched on")
            client, state = self.client(cfg["token"]), self.vault.state()
            looks, rows = self._looks(state["entries"]), []
            for vid, entries in self._candidates(state).items():
                items = client.get(vid, [e["op"]["item"] for e in entries], set())
                for e in entries:
                    item, look = items.get(e["op"]["item"]), looks[e["name"]]
                    if item is None:
                        continue
                    after, new, note = self._plan(e, item, look)
                    if not new and e["op"].get("look") and after == item:
                        continue
                    if item.title != e["op"].get("title", e["name"]):
                        note = f"{note} The title is yours and stays.".strip()
                    was = {(f.id, f.value) for f in item.fields}
                    known = STANDARD.get(after.category.value, {})
                    fields = [{"label": known[f.id], "value": f.value} for f in after.fields
                              if f.id in known and f.section_id != SECRET_SECTION and (f.id, f.value) not in was]
                    fields += [{"label": "website", "value": w.url} for w in after.websites or []
                               if w.url not in {x.url for x in item.websites}]
                    rows.append({"name": e["name"], "title": item.title, "new_title": after.title,
                                 "type": item.category.value, "new_type": after.category.value, "fields": fields,
                                 "new_item": new, "note": note})
        return {"items": rows}

    def tidy(self, names: list[str], actor: str) -> dict[str, Any]:
        """Have these items changed. It happens in the next passes, and goes on after a restart."""
        known = {e["name"] for part in self._candidates(self.vault.state()).values() for e in part}
        if unknown := sorted(set(names) - known):
            raise ValueError(f"cannot be changed now: {', '.join(unknown[:5])}. Look at the list again")
        with self.vault.edit_state(quiet=True) as state:
            for n in names:
                if op := (state["entries"].get(n) or {}).get("op"):
                    op["tidy"] = True
        self._note(tidy_failed={})
        self.vault.audit("1password-tidy", "vault:", actor, items=len(names))
        self.notify()
        return self.status()

    def _tidying(self, state: dict) -> dict[str, list[dict]]:
        return self._candidates(state, {n for n, e in state["entries"].items() if (e.get("op") or {}).get("tidy")})

    def _change_op(self, e: dict, **values: Any) -> bool:
        """Note something about the item of an entry (None removes it), unless it has another one by now."""
        with self.vault.edit_state(quiet=True) as state:
            op = (state["entries"].get(e["name"]) or {}).get("op")
            if not op or op["item"] != e["op"]["item"]:
                return False
            for k, v in values.items():
                op.pop(k, None) if v is None else op.update({k: v})
            e["op"] = dict(op)
        return True

    def _tidy(self, client: Client) -> None:
        todo = self._tidying(self.vault.state())
        if not todo:
            return
        looks = self._looks(self.vault.state()["entries"])
        failed = dict(self._notes().get("tidy_failed") or {})

        def fail(e: dict, why: str) -> None:
            failed[e["name"]] = why
            self._note(tidy_failed=failed)
            self._change_op(e, tidy=None)

        for vid, entries in todo.items():
            unread: set[str] = set()
            items = client.get(vid, [i for e in entries for i in (e["op"]["item"], e["op"].get("next")) if i], unread)
            replace: list[dict] = []
            for e in entries:
                item = items.get(e["op"]["item"])
                if item is None:
                    if e["op"]["item"] in unread:
                        fail(e, "1Password could not read its item")
                    continue
                if not e["op"].get("altered") and self._digest_said(e, said_about(e, item)) != e["op"]["digest"]:
                    fail(e, "it was changed in 1Password just now, so look at the list again")
                    continue
                if e["op"].get("next"):  # made by a pass that was cut off
                    if (made := items.get(e["op"]["next"])) is None:
                        self._change_op(e, next=None)
                    elif self._switch(e, made, looks[e["name"]]):
                        continue
                if self._plan(e, item, looks[e["name"]])[1]:
                    replace.append(e)
                else:
                    self._edit(client, e, item, looks[e["name"]], fail)
            for part in _batches(replace):
                made_now: dict[str, dict] = {}

                def build(e: dict, _vid: str, items: dict[str, Any] = items) -> Any:
                    return self._plan(e, items[e["op"]["item"]], looks[e["name"]])[0]

                for e, new, _why in self._create(client, vid, part, build):
                    if new is None:  # not in this type: the rest can still be changed
                        self._change_op(e, plain=True)
                        self._edit(client, e, items[e["op"]["item"]], looks[e["name"]], fail)
                    elif self._change_op(e, next=new.id):
                        made_now[new.id] = e
                    else:
                        self._trash(vid, new.id)
                back = client.get(vid, list(made_now), set()) if made_now else {}
                for i, e in made_now.items():
                    if i in back and not self._switch(e, back[i], looks[e["name"]]):
                        self._edit(client, e, items[e["op"]["item"]], looks[e["name"]], fail)

    def _edit(self, client: Client, e: dict, item: Any, look: Look, fail: Callable[[dict, str], None]) -> None:
        after = self._plan(e, item, look)[0]
        try:
            self._written(e, client.put(after) if after != item else item, e["op"]["vault"], look)
        except OnePasswordError as err:
            if err.kind != "error":
                raise
            fail(e, err.message)
            return
        self._change_op(e, tidy=None)

    def _trash(self, vid: str, item: str) -> None:
        with self.vault.edit_state(quiet=True) as state:
            if state.get("onepassword"):
                state["onepassword"].setdefault("trash", []).append({"vault": vid, "item": item})

    def _switch(self, e: dict, new: Any, look: Look) -> bool:
        """Point the entry to the item that was made for it, when that one holds everything. The old one goes to the
        archive after that (_empty_trash). Otherwise the new one goes and the old one stays."""
        vid, old = e["op"]["vault"], e["op"]["item"]
        op = self._op_for(e, new, vid, look)
        if op.get("altered"):
            self._change_op(e, next=None, plain=True)  # what was `next` and is not used goes to the trash (vault.py)
            return False
        with self.vault.edit_state(quiet=True) as state:
            now = state["entries"].get(e["name"])
            if not now or (now.get("op") or {}).get("item") != old:  # deleted or moved meanwhile
                state["onepassword"].setdefault("trash", []).append({"vault": vid, "item": new.id})
                return True
            now["op"] = op
            state["onepassword"].setdefault("trash", []).append({"vault": vid, "item": old, "archive": True})
        return True

    def _empty_trash(self, client: Client, cfg: dict, ids: list[str], force: bool) -> None:
        """Delete (or archive) what is not used any more. What is gone there already is done; one 1Password does not
        let go is listed and tried again later, and holds up nothing."""
        trash = (self.vault.onepassword() or {}).get("trash") or []
        notes = self._notes().get("leftover") or {}
        if not trash and not notes:
            return
        left = {t["item"]: notes[t["item"]] for t in trash if t["item"] in notes}
        done: set[str] = {t["item"] for t in trash if t["vault"] not in ids}

        def kept(item: str, title: str, vid: str, why: str) -> None:
            left[item] = {"title": title, "vault": self._title(cfg, vid), "why": why, "again": time.time() + RETRY[-1]}

        try:
            for vid in ids:
                todo = [t for t in trash if t["vault"] == vid
                        and (force or time.time() >= left.get(t["item"], {}).get("again", 0))]
                if not todo:
                    continue
                there = client.overviews(vid)  # a request about one that is not there fails as a whole
                done |= {t["item"] for t in todo if t["item"] not in there}
                todo = [t for t in todo if t["item"] in there]
                if away := [t["item"] for t in todo if not t.get("archive")]:
                    for i, why in client.delete(vid, away).items():
                        if why:
                            kept(i, there[i]["title"], vid, why)
                        else:
                            done.add(i)
                for i in [t["item"] for t in todo if t.get("archive") and t["item"] not in done]:
                    try:
                        client.archive(vid, i)
                        done.add(i)
                    except OnePasswordError as err:
                        if err.kind not in ("error", "vault"):
                            raise
                        kept(i, there[i]["title"], vid, err.message)
        finally:
            if new := [i for i in left if i not in done and i not in notes]:
                log.warning("%d item(s) in 1Password could not be removed. %s", len(new), left[new[0]]["why"])
            self._note(leftover={i: v for i, v in left.items() if i not in done})
            with self.vault.edit_state(quiet=True) as state:
                if state.get("onepassword"):
                    rest = state["onepassword"].get("trash") or []
                    state["onepassword"]["trash"] = [t for t in rest if t["item"] not in done]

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
        if error and (error["kind"] == "limit" or notes.get("by") == __version__):  # a new version: try at once
            wait = RETRY[-1] if error["kind"] == "limit" else RETRY[min(max(tries, 1), len(RETRY)) - 1]
            return now - float(error["at"]) >= wait
        left = notes.get("leftover") or {}
        if error or now - float(notes.get("last_sync") or 0) >= POLL or \
                (woken and any(t["item"] not in left for t in cfg.get("trash") or [])):
            return True
        if self._tidying(state):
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
