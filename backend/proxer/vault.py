"""The secret store: passwords, tokens, certificates, SSH keys and other secret values.

Everything lives in one file, ``<workspace>/.proxer/vault.enc``, encrypted with AES-256-GCM. The key
is 32 random bytes in ``CONFIG_DIR/vault.key`` (0600, created on first start), so the workspace and
its backups of ``.proxer`` alone reveal nothing. Each write re-encrypts the whole file with a fresh
nonce and replaces it atomically; a file lock keeps the API and the CLI from writing at the same time.

An entry::

    name         db/main, inputs/web01/postgresql_db_password, certs/example.org
    kind         password | token | certificate | ssh-key | text | url
    value        the secret (for a certificate: the PEM certificate)
    fields       further named secret parts, e.g. private_key and chain of a certificate
    description, tags
    created, updated, created_by, updated_by   (user | token:<name> | job:<id> | migration)
    version      counts every change of the value
    info         derived, non-secret facts (certificate subject, issuer, expiry)

Every entry belongs to one **environment** (``env``): a group of secrets with its own access rules,
kept in the same encrypted file so nobody can change them behind the API's back. An environment says
whether jobs (pipelines, modules) may use its secrets and which users, roles and API tokens may list,
read or write them; admins (role admin, admin-scoped tokens) may do everything everywhere. Two exist
from the start: ``default`` (General) and ``modules`` (secret module inputs, managed by Proxer).

With 1Password as the secret store (onepassword.py) the entries live in a vault there and this file is the encrypted
copy Proxer works with: runs, restarts and an outage of 1Password need it. ``op`` of an entry says which item it is
there. With two vaults there an entry is either *shared* with agents or not: ``is_shared`` and ``entry_level``.

Metadata (``list``, ``meta``) never carries values. Values never go into logs, exceptions or the
audit log (``.proxer/vault-audit.jsonl``), which records who did what to which entry, and when.
"""
from __future__ import annotations

import base64
import contextlib
import copy
import fcntl
import json
import logging
import os
import re
import secrets
import string
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .auth import _write_private

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}\Z")
FIELD_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z")
KINDS = ("password", "token", "certificate", "ssh-key", "text", "url")
CHARSETS = {
    "alnum": string.ascii_letters + string.digits,
    # No quotes, backslash, $ or backtick: safe inside most config formats and shell double quotes.
    "symbols": string.ascii_letters + string.digits + "!#%+,-./:=?@^_~",
    "hex": "0123456789abcdef",
}
MAX_VALUE = 256 * 1024
MIN_PASSWORD = 6
AUDIT_MAX_BYTES = 4 * 1024 * 1024
_AAD = b"proxer-vault-v1"
_SEALED = b"proxer-sealed"
_FORMAT = "proxer-vault"


ENV_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")
LEVELS = ("none", "list", "read", "write")  # list: names and metadata; read: also values; write: also change
SUBJECT_RE = re.compile(r"^(user:[a-z][a-z0-9_]{1,31}|role:(admin|operator|viewer)|token:[A-Za-z0-9._-]{1,64})\Z")
DEFAULT_ENV = "default"
MODULES_ENV = "modules"
INPUTS_PREFIX = "inputs/"


def _default_envs() -> dict[str, dict]:
    return {
        DEFAULT_ENV: {"id": DEFAULT_ENV, "name": "General", "color": "blue", "jobs": True, "access": [],
                      "description": "Shared secrets. Only admins see them unless you grant access.",
                      "system": True, "created": time.time()},
        MODULES_ENV: {"id": MODULES_ENV, "name": "Module inputs", "color": "gray", "jobs": True, "access": [],
                      "description": "Secret module inputs of machines, jobs and the baseline. Proxer manages "
                                     "these when you save a machine.", "system": True, "created": time.time()},
    }


def env_for_name(name: str) -> str:
    """The environment an entry without one belongs to (entries from before environments)."""
    return MODULES_ENV if name.startswith(INPUTS_PREFIX) else DEFAULT_ENV


class Principal:
    """Who asks: a user session (with its role), an API token (with its scope) or a job."""

    def __init__(self, kind: str, name: str, role: str = "viewer"):
        self.kind, self.name, self.role = kind, name, role  # role: user role, or token scope

    @property
    def admin(self) -> bool:
        return self.role == "admin" and self.kind in ("user", "token")

    @property
    def actor(self) -> str:
        return f"{self.kind}:{self.name}"

    def subjects(self) -> set[str]:
        if self.kind == "user":
            return {f"user:{self.name}", f"role:{self.role}"}
        if self.kind == "token":
            return {f"token:{self.name}"}
        return set()


# Scopes of the API tokens that may write to the store when two vaults are in use (see entry_level).
AGENT_SCOPES = ("write", "secrets", "admin")
# What a state of the store has besides "entries" and "envs": the approvals, the connection to 1Password, and what is
# shared with agents.
# "op_trash": items in 1Password whose entries were deleted here before it was switched off (item -> vault).
EXTRAS = ("grants", "onepassword", "sharing", "op_trash")


def access_level(env: dict | None, who: Principal) -> str:
    """What ``who`` may do in ``env``: none, list, read or write."""
    if env is None:
        return "none"
    if who.admin:
        return "write"
    if who.kind == "job":
        return "write" if env.get("jobs") else "none"  # jobs read and generate
    subjects = who.subjects()
    best = 0
    for g in env.get("access") or []:
        if g.get("subject") in subjects and g.get("level") in LEVELS:
            best = max(best, LEVELS.index(g["level"]))
    if who.kind == "token" and who.role == "read":  # its scope: it changes nothing, whatever it was granted
        best = min(best, LEVELS.index("read"))
    return LEVELS[best]


def allows(level: str, needed: str) -> bool:
    """Besides LEVELS there is ``put``: sees names, creates and replaces values, and reads none of them."""
    if needed == "put":
        return level in ("put", "write")
    if level == "put":
        return needed in ("none", "list")
    return LEVELS.index(level) >= LEVELS.index(needed)


def entry_level(env: dict | None, who: Principal, shared: bool, automatic: bool = True) -> str:
    """What ``who`` may do with an entry while two vaults are in use. For people and jobs the environment decides, as
    always. For an API token the vault does: a shared entry it reads and writes, any other it can only create and
    replace, whatever its scope is. ``automatic`` False: only as far as the environment lets it in at all."""
    level = access_level(env, who)
    if who.kind != "token" or env is None:
        return level
    writes = who.role in AGENT_SCOPES and (automatic or allows(level, "write"))
    if shared:
        return "write" if writes else level
    return "put" if writes else "list" if allows(level, "list") else "none"


def owner_of(name: str) -> str | None:
    """Whose stored input this is: a machine, ``_baseline``, ``_job.<id>`` or ``_app.<id>``."""
    return name[len(INPUTS_PREFIX):].split("/")[0] if name.startswith(INPUTS_PREFIX) else None


def is_shared(name: str, env: str, sharing: dict | None, own: bool | None = None) -> bool:
    """Whether agents may read an entry: its own choice, else that of the deployment it belongs to, else that of its
    environment, else no."""
    if own is not None:
        return own
    sharing = sharing or {}
    owners = sharing.get("owners") or {}
    owner = owner_of(name)
    if owner in owners:
        return bool(owners[owner])
    return bool((sharing.get("envs") or {}).get(env))


class VaultError(Exception):
    """A problem with the vault itself (key, file). Never carries a secret value."""


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name)) and "//" not in name and not name.endswith("/") and ".." not in name


def generate_password(length: int = 32, charset: str = "alnum") -> str:
    if not 8 <= length <= 256:
        raise ValueError("length must be between 8 and 256")
    chars = CHARSETS.get(charset)
    if chars is None:
        raise ValueError(f"charset must be one of {', '.join(CHARSETS)}")
    while True:
        pw = "".join(secrets.choice(chars) for _ in range(length))
        # alnum/symbols: at least one lower, upper and digit (some services insist on it)
        if charset == "hex" or (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                                and any(c.isdigit() for c in pw)):
            return pw


def generate_ssh_key(comment: str = "proxer") -> tuple[str, str]:
    """A new ed25519 key pair: (private key in OpenSSH format, public key line)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    priv = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
                             serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()
    return priv, f"{pub} {comment}"


def certificate_info(pem: str) -> dict[str, Any]:
    """Subject, issuer, validity and SANs of the first PEM certificate; {} if it is not one."""
    if "-----BEGIN CERTIFICATE-----" not in pem:
        return {}
    try:
        from cryptography import x509

        cert = x509.load_pem_x509_certificate(pem.encode())
        info: dict[str, Any] = {
            "subject": cert.subject.rfc4514_string(), "issuer": cert.issuer.rfc4514_string(),
            "not_before": cert.not_valid_before_utc.timestamp(), "not_after": cert.not_valid_after_utc.timestamp(),
            "serial": format(cert.serial_number, "x"),
        }
        try:
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            info["dns_names"] = san.get_values_for_type(x509.DNSName)
        except x509.ExtensionNotFound:
            pass
        return info
    except (ValueError, TypeError):
        return {}


def _derive_info(kind: str, value: str, fields: dict[str, str]) -> dict[str, Any]:
    if kind == "certificate":
        return certificate_info(value)
    if kind == "ssh-key" and fields.get("public_key"):
        return {"public_key": fields["public_key"]}  # the public half is not secret
    return {}


class Vault:
    def __init__(self, path: Path, key_file: Path):
        self.path = path
        self.key_file = key_file
        self.audit_file = path.with_name("vault-audit.jsonl")
        self._lock = threading.RLock()
        self.on_change: Callable[[], None] = lambda: None  # an entry was written or removed

    # --- key and file ---------------------------------------------------------------------------
    def init(self) -> None:
        """Create the key on first start. A vault without its key is an error, never a new empty vault."""
        with self._lock:
            self._key(create=True)

    def _key(self, create: bool = False) -> bytes:
        try:
            raw = self.key_file.read_text().strip()
        except FileNotFoundError:
            if self.path.exists():
                raise VaultError(f"the vault {self.path} exists but its key {self.key_file} is missing "
                                 "(restore it from the backup)") from None
            if not create:
                raise VaultError(f"no vault key at {self.key_file}") from None
            key = AESGCM.generate_key(bit_length=256)
            _write_private(self.key_file, base64.b64encode(key).decode() + "\n")
            return key
        except OSError as e:
            raise VaultError(f"cannot read the vault key {self.key_file}: {e.strerror}") from None
        except UnicodeDecodeError:
            raw = ""
        try:
            key = base64.b64decode(raw, validate=True)
        except ValueError:
            key = b""
        if len(key) != 32:
            raise VaultError(f"the vault key {self.key_file} is not a 256-bit key")
        return key

    @contextlib.contextmanager
    def _file_lock(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path.with_name(".vault.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _load(self) -> dict[str, dict]:
        return self._load_state()["entries"]

    def _load_state(self) -> dict[str, dict]:
        """{"entries": {...}, "envs": {...}}; entries and files from before environments are migrated."""
        state = self._read_state()
        envs = state.get("envs")
        if not isinstance(envs, dict) or not envs:
            envs = _default_envs()
        for k, v in _default_envs().items():
            envs.setdefault(k, v)
        entries = state.get("entries") or {}
        for n, e in entries.items():
            if e.get("env") not in envs:
                e["env"] = env_for_name(n) if e.get("env") is None else DEFAULT_ENV
        return {"entries": entries, "envs": envs, **{k: state[k] for k in EXTRAS if isinstance(state.get(k), dict)}}

    def _read_state(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            env = json.loads(self.path.read_text())
            if env.get("format") != _FORMAT or env.get("version") != 1:
                raise VaultError(f"{self.path} is not a Proxer vault (version 1)")
            nonce, data = base64.b64decode(env["nonce"]), base64.b64decode(env["data"])
        except (ValueError, KeyError, TypeError, AttributeError):
            raise VaultError(f"{self.path} is damaged") from None
        try:
            plain = AESGCM(self._key()).decrypt(nonce, data, _AAD)
        except InvalidTag:
            raise VaultError(f"cannot decrypt {self.path}: wrong key or damaged file") from None
        data = json.loads(plain)
        return data if isinstance(data, dict) else {}

    def _save(self, state: dict[str, dict]) -> None:
        key = self._key(create=True)
        nonce = os.urandom(12)
        # "grants" is missing until the first list of approvals is made (grants.py)
        plain = json.dumps({k: state[k] for k in ("entries", "envs", *EXTRAS) if k in state},
                           separators=(",", ":")).encode()
        data = AESGCM(key).encrypt(nonce, plain, _AAD)
        _write_private(self.path, json.dumps({
            "format": _FORMAT, "version": 1, "cipher": "AES-256-GCM",
            "nonce": base64.b64encode(nonce).decode(), "data": base64.b64encode(data).decode()}) + "\n")

    @contextlib.contextmanager
    def _edit(self) -> Iterator[dict[str, dict]]:
        with self._edit_state() as state:
            yield state["entries"]

    @contextlib.contextmanager
    def _edit_state(self, quiet: bool = False) -> Iterator[dict[str, dict]]:
        """``quiet``: a note of onepassword.py about an entry, no change of one: nobody has to hear of it."""
        with self._lock, self._file_lock():
            state = self._load_state()
            items = {n: (dict(e["op"]), e.get("created")) for n, e in state["entries"].items() if e.get("op")} \
                if state.get("onepassword") else {}
            yield state
            if state.get("onepassword"):
                self._keep_items(state, items)
            self._save(state)
        if not quiet:
            self.on_change()

    @staticmethod
    def _keep_items(state: dict[str, dict], before: dict[str, tuple[dict, Any]]) -> None:
        """After a change: an entry that was written anew keeps its item in 1Password, and the item of an entry that is
        gone goes to the trash of onepassword.py, which deletes it there."""
        for name, e in state["entries"].items():
            if not e.get("op") and name in before and before[name][1] == e.get("created") \
                    and not e.pop("op_drop", None):
                e["op"] = before[name][0]
            e.pop("op_drop", None)
        used = {i for e in state["entries"].values() if (op := e.get("op")) for i in (op["item"], op.get("next")) if i}
        trash = {t["item"]: t for t in state["onepassword"].get("trash") or []}
        for op, _ in before.values():
            for item in filter(None, (op["item"], op.get("next"))):  # next: made to replace it (Sync._tidy)
                trash.setdefault(item, {"vault": op["vault"], "item": item})
        state["onepassword"]["trash"] = [t for i, t in trash.items() if i not in used]

    # --- 1Password (onepassword.py owns what is in it) and what agents may read ------------------------
    def onepassword(self) -> dict[str, Any] | None:
        """The connection to 1Password with its token, or None. Not for the API."""
        with self._lock:
            return self._load_state().get("onepassword")

    @property
    def split(self) -> bool:
        """Two vaults are in use: API tokens read only what is shared with them."""
        return bool((self.onepassword() or {}).get("shared"))

    def state(self) -> dict[str, Any]:
        """Everything with its values, read in one go (onepassword.py; not for the API)."""
        with self._lock:
            return self._load_state()

    def edit_state(self, quiet: bool = False) -> contextlib.AbstractContextManager[dict[str, Any]]:
        return self._edit_state(quiet)

    def sharing(self) -> dict[str, dict[str, bool]]:
        with self._lock:
            found = self._load_state().get("sharing") or {}
        return {"owners": dict(found.get("owners") or {}), "envs": dict(found.get("envs") or {})}

    def share(self, kind: str, key: str, on: bool | None, source: str = "user") -> None:
        """``kind``: secret | owner (a deployment) | env. ``on`` None: no choice of its own any more. Taking a
        deployment or an environment away from agents takes its single shared entries along. Sharing it leaves alone
        what somebody kept from agents one by one."""
        with self._edit_state() as state:
            entries = state["entries"]
            if kind == "secret":
                if key not in entries:
                    raise KeyError(key)
                entries[key]["agents"] = on
            else:
                if kind == "env" and key not in state["envs"]:
                    raise KeyError(key)
                rules = state.setdefault("sharing", {}).setdefault("owners" if kind == "owner" else "envs", {})
                rules.pop(key, None)
                if on is not None:
                    rules[key] = on
                for n, e in entries.items():
                    if not on and e.get("agents") and (owner_of(n) == key if kind == "owner" else e["env"] == key):
                        e.pop("agents")
        self.audit("share" if on else "unshare", key if kind == "secret" else f"{kind}:{key}", source)

    # --- something of Proxer's own that may hold a secret and is kept outside the store -----------------
    def seal(self, data: bytes) -> str:
        nonce = os.urandom(12)
        return base64.b64encode(nonce + AESGCM(self._key(create=True)).encrypt(nonce, data, _SEALED)).decode()

    def unseal(self, text: str) -> bytes:
        """Raises VaultError for something this key did not seal."""
        try:
            raw = base64.b64decode(text, validate=True)
            return AESGCM(self._key()).decrypt(raw[:12], raw[12:], _SEALED)
        except (ValueError, InvalidTag):
            raise VaultError("cannot decrypt: another key or damaged") from None

    # --- approvals (grants.py owns what is in them) -----------------------------------------------
    def grants(self) -> dict[str, Any] | None:
        """Which module may use which secret where; None when this vault has no such list yet."""
        with self._lock:
            return self._load_state().get("grants")

    @contextlib.contextmanager
    def edit_grants(self) -> Iterator[dict[str, Any]]:
        """Change the approvals. Without a list yet, the block gets ``{"": {}}`` and must remove that key."""
        with self._edit_state() as state:
            table = state.setdefault("grants", {"": {}})
            yield table
            table.pop("", None)

    def check(self) -> str:
        """'' if the vault opens, else the reason (for `proxer doctor`)."""
        try:
            with self._lock:
                self._load()
            return ""
        except VaultError as e:
            return str(e)

    # --- audit ------------------------------------------------------------------------------------
    def audit(self, action: str, name: str, actor: str, **extra: Any) -> None:
        """One line per action: who, what, when. Never a value."""
        line = json.dumps({"t": time.time(), "action": action, "name": name, "actor": actor, **extra})
        with self._lock:
            try:
                self.audit_file.parent.mkdir(parents=True, exist_ok=True)
                if self.audit_file.exists() and self.audit_file.stat().st_size > AUDIT_MAX_BYTES:
                    self.audit_file.replace(self.audit_file.with_name(self.audit_file.name + ".1"))
                fd = os.open(self.audit_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a") as f:
                    f.write(line + "\n")
            except OSError as e:  # the action itself went through; the hole in the trail must be visible
                log.warning("vault audit line not written (%s %s by %s): %s", action, name, actor, e)

    def audit_log(self, limit: int = 500, name: str | None = None) -> list[dict]:
        """Newest first."""
        rows: list[dict] = []
        for p in (self.audit_file, self.audit_file.with_name(self.audit_file.name + ".1")):
            try:
                lines = p.read_text().splitlines()
            except OSError:
                continue
            for line in reversed(lines):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if name is None or row.get("name") == name or str(row.get("name", "")).startswith(name + "/"):
                    rows.append(row)
                if len(rows) >= limit:
                    return rows
        return rows

    # --- reading --------------------------------------------------------------------------------------
    @staticmethod
    def _meta(e: dict, state: dict | None = None) -> dict:
        """``state`` of a store with two vaults: then it says whether agents may read the entry (``shared``)."""
        out = {k: v for k, v in e.items() if k not in ("value", "fields", "op", "agents")} \
            | {"fields": sorted(e.get("fields") or {})}
        if state and (state.get("onepassword") or {}).get("shared"):
            out["shared"] = is_shared(e["name"], e["env"], state.get("sharing"), e.get("agents"))
        return out

    def list(self, prefix: str = "", env: str | None = None) -> list[dict]:
        """Metadata of every entry (sorted by name), never values."""
        with self._lock:
            state = self._load_state()
        return [self._meta(e, state) for n, e in sorted(state["entries"].items())
                if n.startswith(prefix) and (env is None or e.get("env") == env)]

    def env_of(self, name: str) -> str | None:
        with self._lock:
            e = self._load().get(name)
        return e.get("env") if e else None

    # --- environments ------------------------------------------------------------------------------
    def envs(self) -> list[dict]:
        """Every environment with its entry count, in the order system first, then by name."""
        with self._lock:
            state = self._load_state()
        counts: dict[str, int] = {}
        for e in state["entries"].values():
            counts[e["env"]] = counts.get(e["env"], 0) + 1
        out = [dict(v, count=counts.get(k, 0)) for k, v in state["envs"].items()]
        return sorted(out, key=lambda v: (not v.get("system"), v["id"] != DEFAULT_ENV, v.get("name", v["id"]).lower()))

    def env(self, env_id: str) -> dict | None:
        with self._lock:
            return self._load_state()["envs"].get(env_id)

    def save_env(self, env_id: str, *, name: str, description: str = "", color: str = "blue", jobs: bool = True,
                 access: list[dict] | None = None, source: str = "user", create: bool = False) -> dict:
        """Create or change an environment (id, name, colour, whether jobs may use it, who has access)."""
        if not ENV_RE.match(env_id):
            raise ValueError("environment id: lowercase letters, digits and -, up to 32, starting with a letter "
                             "or digit")
        if not name.strip() or len(name) > 64:
            raise ValueError("environment name: 1 to 64 characters")
        grants: list[dict] = []
        seen: set[str] = set()
        for g in access or []:
            subj, level = str(g.get("subject", "")), str(g.get("level", ""))
            if not SUBJECT_RE.match(subj):
                raise ValueError(f"access: '{subj}' is not user:<name>, role:<admin|operator|viewer> or "
                                 "token:<name>")
            if level not in LEVELS[1:]:
                raise ValueError(f"access for {subj}: level must be list, read or write")
            if subj in seen:
                raise ValueError(f"access: {subj} is listed twice")
            seen.add(subj)
            grants.append({"subject": subj, "level": level})
        with self._edit_state() as state:
            old = state["envs"].get(env_id)
            if create and old:
                raise ValueError(f"an environment '{env_id}' exists already")
            if not create and not old:
                raise KeyError(env_id)
            state["envs"][env_id] = {
                "id": env_id, "name": name.strip(), "description": description[:500], "color": color[:16] or "blue",
                "jobs": bool(jobs), "access": grants, "system": bool(old and old.get("system")),
                "created": old["created"] if old else time.time(), "updated": time.time(), "updated_by": source}
            out = dict(state["envs"][env_id])
        self.audit("env-create" if create else "env-update", f"env:{env_id}", source,
                   access=[f"{g['subject']}={g['level']}" for g in grants], jobs=bool(jobs))
        return out

    def delete_env(self, env_id: str, source: str = "user") -> None:
        """Remove an empty environment. The two built-in ones stay."""
        with self._edit_state() as state:
            env = state["envs"].get(env_id)
            if env is None:
                raise KeyError(env_id)
            if env.get("system"):
                raise ValueError(f"'{env_id}' is built in and cannot be removed")
            used = [n for n, e in state["entries"].items() if e.get("env") == env_id]
            if used:
                raise ValueError(f"'{env_id}' still holds {len(used)} secret(s); move or delete them first")
            del state["envs"][env_id]
            ((state.get("sharing") or {}).get("envs") or {}).pop(env_id, None)
        self.audit("env-delete", f"env:{env_id}", source)

    def move(self, name: str, env_id: str, source: str = "user") -> bool:
        with self._edit_state() as state:
            e = state["entries"].get(name)
            if e is None:
                return False
            if env_id not in state["envs"]:
                raise ValueError(f"no environment '{env_id}'")
            old = e.get("env")
            e["env"], e["updated"], e["updated_by"] = env_id, time.time(), source
        self.audit("move", name, source, env=env_id, old_env=old)
        return True

    def meta(self, name: str) -> dict | None:
        with self._lock:
            state = self._load_state()
        e = state["entries"].get(name)
        return self._meta(e, state) if e else None

    def exists(self, name: str) -> bool:
        with self._lock:
            return name in self._load()

    def get(self, name: str, actor: str | None = None) -> str | None:
        e = self.get_entry(name, actor)
        return e["value"] if e else None

    def get_entry(self, name: str, actor: str | None = None) -> dict | None:
        """The whole entry with value and fields. With ``actor`` the read is audited."""
        with self._lock:
            e = self._load().get(name)
        if e and actor:
            self.audit("read", name, actor)
        return dict(e, fields=dict(e.get("fields") or {})) if e else None

    def values(self, prefix: str = "") -> dict[str, str]:
        """name -> value for every entry under ``prefix`` (for the engine; not for the API)."""
        with self._lock:
            return {n: e["value"] for n, e in self._load().items() if n.startswith(prefix)}

    def entries(self) -> list[dict]:
        """Every entry with its values (documentation.py looks for them in its pages; not for the API)."""
        with self._lock:
            return [dict(e) for _, e in sorted(self._load().items())]

    # --- writing -------------------------------------------------------------------------------------
    @staticmethod
    def _validate(name: str, value: str, kind: str, fields: dict[str, str] | None) -> None:
        if not valid_name(name):
            raise ValueError("name: lowercase letters, digits and . _ / - (up to 128, starting with a letter "
                             "or digit, no empty or '..' parts)")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if not isinstance(value, str) or len(value) > MAX_VALUE:
            raise ValueError(f"the value must be text of at most {MAX_VALUE // 1024} KiB")
        for k, v in (fields or {}).items():
            if not FIELD_RE.match(k):
                raise ValueError(f"field '{k}': lowercase letters, digits and _")
            if not isinstance(v, str) or len(v) > MAX_VALUE:
                raise ValueError(f"field '{k}' must be text of at most {MAX_VALUE // 1024} KiB")

    def put(self, name: str, value: str, kind: str = "text", description: str = "", source: str = "user", *,
            fields: dict[str, str] | None = None, tags: list[str] | None = None, env: str | None = None,
            agents: bool | None = None, whole: bool = True, blind: bool = False) -> None:
        """Create or replace an entry. ``fields``/``tags``/``env`` None keep the stored ones (a new entry
        without ``env`` goes to modules for inputs/..., else to default). ``agents``: whether a new entry is shared.
        ``whole`` False: a part of it is what was stored, so nobody is the one who gave it its value. ``blind``: written
        by somebody who may not read it, and nothing may tell them whether the value was this one already."""
        self._validate(name, value, kind, fields)
        if kind in ("password", "token") and len(value) < MIN_PASSWORD:
            # Shorter values cannot be masked in job logs without masking ordinary words too.
            raise ValueError(f"a {kind} needs at least {MIN_PASSWORD} characters")
        now = time.time()
        with self._edit_state() as state:
            entries = state["entries"]
            old = entries.get(name)
            target = env or (old or {}).get("env") or env_for_name(name)
            if target not in state["envs"]:
                raise ValueError(f"no environment '{target}'")
            new_fields = dict(old.get("fields") or {}) if old and fields is None else dict(fields or {})
            changed = not old or old["value"] != value or (old.get("fields") or {}) != new_fields or blind
            entries[name] = {
                "name": name, "kind": kind, "value": value, "fields": new_fields, "env": target,
                "description": description if description or not old else old.get("description", ""),
                "tags": list(tags) if tags is not None else list(old.get("tags", []) if old else []),
                "created": old["created"] if old else now, "updated": now if changed or not old else old["updated"],
                "created_by": old["created_by"] if old else source, "updated_by": source,
                "version": (old.get("version", 1) + (1 if changed else 0)) if old else 1,
                "info": _derive_info(kind, value, new_fields),
                "value_by": "" if old and not whole else source if changed else old.get("value_by", ""),
            }
            if (own := old.get("agents") if old else agents) is not None:
                entries[name]["agents"] = own
        self.audit("update" if old else "create", name, source, kind=kind, env=target,
                   **({} if changed else {"value": "same"}))

    def update_meta(self, name: str, source: str = "user", *, description: str | None = None,
                    tags: list[str] | None = None, kind: str | None = None) -> bool:
        """Change description, tags or kind without touching the value."""
        if kind is not None and kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        with self._edit() as entries:
            e = entries.get(name)
            if not e:
                return False
            if description is not None:
                e["description"] = description
            if tags is not None:
                e["tags"] = list(tags)
            if kind is not None and kind != e["kind"]:
                e["kind"] = kind
                e["info"] = _derive_info(kind, e["value"], e.get("fields") or {})
            e["updated"], e["updated_by"] = time.time(), source
        self.audit("update", name, source, value="same")
        return True

    def ensure(self, name: str, *, length: int = 32, kind: str = "password", source: str = "job",
               description: str = "", charset: str = "alnum", env: str | None = None) -> str:
        """The entry's value; generated (and stored, in ``env`` or default) first if it does not exist yet."""
        if not valid_name(name):
            raise ValueError("name: lowercase letters, digits and . _ / -")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        target = env or env_for_name(name)
        with self._edit_state() as state:
            entries = state["entries"]
            e = entries.get(name)
            if e is None and target not in state["envs"]:
                raise ValueError(f"no environment '{target}'")
            if e:
                value = e["value"]
                created = False
            else:
                fields: dict[str, str] = {}
                if kind == "ssh-key":
                    value, fields["public_key"] = generate_ssh_key(name.rsplit("/", 1)[-1])
                else:
                    value = generate_password(length, charset)
                now = time.time()
                entries[name] = {"name": name, "kind": kind, "value": value, "fields": fields, "env": target,
                                 "description": description or "generated", "tags": [], "created": now,
                                 "updated": now, "created_by": source, "updated_by": source, "version": 1,
                                 "info": _derive_info(kind, value, fields), "value_by": source}
                created = True
        if created:
            self.audit("generate", name, source, kind=kind, env=target)
        else:
            self.audit("read", name, source)
        return value

    def delete(self, name: str, source: str = "user") -> bool:
        with self._edit() as entries:
            found = entries.pop(name, None) is not None
        if found:
            self.audit("delete", name, source)
        return found

    def rename(self, old: str, new: str, source: str = "user") -> bool:
        """Move an entry to a new name (keeps value, history and metadata). False if ``old`` is missing
        or ``new`` exists."""
        if not valid_name(new):
            raise ValueError("name: lowercase letters, digits and . _ / -")
        with self._edit() as entries:
            if old not in entries or new in entries:
                return False
            entries[new] = dict(entries.pop(old), name=new, updated_by=source)
        self.audit("rename", new, source, old=old)
        return True

    def rename_prefix(self, old: str, new: str, grants: Callable[[dict[str, Any]], None],
                      source: str = "user") -> int:
        """Move every entry below ``old`` to ``new`` and let ``grants`` change the approvals, in one write. Entries
        that are there already under the new name stay (a move that was cut off is finished)."""
        moved = []
        with self._edit_state() as state:
            entries = state["entries"]
            for name in [n for n in entries if n.startswith(old)]:
                target = new + name[len(old):]
                entry = entries.pop(name)
                entries.setdefault(target, dict(entry, name=target, updated_by=source))
                moved.append((name, target))
            if isinstance(state.get("grants"), dict):
                grants(state["grants"])
            owners = (state.get("sharing") or {}).get("owners") or {}
            rule = owners.pop(owner_of(old), None)
            owners.pop(owner_of(new), None)  # left over from another one of that name
            if rule is not None and owner_of(new):
                owners[owner_of(new)] = rule
        for name, target in moved:
            self.audit("rename", target, source, old=name)
        return len(moved)

    def delete_prefix(self, prefix: str, source: str = "user") -> int:
        with self._edit_state() as state:
            entries = state["entries"]
            gone = [n for n in entries if n.startswith(prefix)]
            for n in gone:
                del entries[n]
            if prefix.endswith("/") and prefix.count("/") == 2:  # a new one of that name starts without the choice
                ((state.get("sharing") or {}).get("owners") or {}).pop(owner_of(prefix), None)
        for n in gone:
            self.audit("delete", n, source)
        return len(gone)

    def part(self, prefixes: list[str], places: list[str]) -> dict[str, Any]:
        """The entries below these prefixes and the approvals of these places, for ``put_back``."""
        with self._lock:
            state = self._load_state()
        grants, heads = state.get("grants"), tuple(prefixes)
        return copy.deepcopy({
            "prefixes": heads, "entries": {n: e for n, e in state["entries"].items() if n.startswith(heads)},
            "places": places,
            "grants": {p: grants[p] for p in places if p in grants} if isinstance(grants, dict) else None})

    def put_back(self, part: dict[str, Any]) -> None:
        """Undo what happened to a ``part`` since then (a save that failed halfway)."""
        now = self.part(list(part["prefixes"]), part["places"])
        if now == part:
            return
        with self._edit_state() as state:
            for name in now["entries"]:
                del state["entries"][name]
            state["entries"].update(part["entries"])
            if part["grants"] is not None and isinstance(state.get("grants"), dict):
                for place in part["places"]:
                    state["grants"].pop(place, None)
                state["grants"].update(part["grants"])
        self.audit("restore", part["prefixes"][0], "proxer")

    def put_many(self, items: dict[str, str], kind: str = "password", source: str = "user",
                 description: str = "") -> None:
        """Several values in one write (migration)."""
        for n, v in items.items():
            self._validate(n, v, kind, None)
        now = time.time()
        changed: list[str] = []
        with self._edit() as entries:
            for n, v in items.items():
                old = entries.get(n)
                if old and old["value"] == v:
                    continue
                changed.append(n)
                entries[n] = {"name": n, "kind": old["kind"] if old else kind, "value": v,
                              "env": (old or {}).get("env") or env_for_name(n),
                              "fields": dict(old.get("fields") or {}) if old else {},
                              "description": (old or {}).get("description") or description,
                              "tags": (old or {}).get("tags", []), "created": old["created"] if old else now,
                              "updated": now, "created_by": old["created_by"] if old else source,
                              "updated_by": source, "version": old.get("version", 1) + 1 if old else 1, "info": {},
                              "value_by": source, **({"agents": old["agents"]} if old and "agents" in old else {})}
        for n in changed:
            self.audit("import", n, source)
