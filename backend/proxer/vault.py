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

Metadata (``list``, ``meta``) never carries values. Values never go into logs, exceptions or the
audit log (``.proxer/vault-audit.jsonl``), which records who did what to which entry, and when.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import os
import re
import secrets
import string
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .auth import _write_private

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}$")
FIELD_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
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
_FORMAT = "proxer-vault"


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
        return json.loads(plain).get("entries", {})

    def _save(self, entries: dict[str, dict]) -> None:
        key = self._key(create=True)
        nonce = os.urandom(12)
        plain = json.dumps({"entries": entries}, separators=(",", ":")).encode()
        data = AESGCM(key).encrypt(nonce, plain, _AAD)
        _write_private(self.path, json.dumps({
            "format": _FORMAT, "version": 1, "cipher": "AES-256-GCM",
            "nonce": base64.b64encode(nonce).decode(), "data": base64.b64encode(data).decode()}) + "\n")

    @contextlib.contextmanager
    def _edit(self) -> Iterator[dict[str, dict]]:
        with self._lock, self._file_lock():
            entries = self._load()
            yield entries
            self._save(entries)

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
            except OSError:
                pass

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
    def _meta(e: dict) -> dict:
        return {k: v for k, v in e.items() if k not in ("value", "fields")} | {"fields": sorted(e.get("fields") or {})}

    def list(self, prefix: str = "") -> list[dict]:
        """Metadata of every entry (sorted by name), never values."""
        with self._lock:
            entries = self._load()
        return [self._meta(e) for n, e in sorted(entries.items()) if n.startswith(prefix)]

    def meta(self, name: str) -> dict | None:
        with self._lock:
            e = self._load().get(name)
        return self._meta(e) if e else None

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
            fields: dict[str, str] | None = None, tags: list[str] | None = None) -> None:
        """Create or replace an entry. ``fields``/``tags`` None keep the stored ones."""
        self._validate(name, value, kind, fields)
        if kind in ("password", "token") and len(value) < MIN_PASSWORD:
            # Shorter values cannot be masked in job logs without masking ordinary words too.
            raise ValueError(f"a {kind} needs at least {MIN_PASSWORD} characters")
        now = time.time()
        with self._edit() as entries:
            old = entries.get(name)
            new_fields = dict(old.get("fields") or {}) if old and fields is None else dict(fields or {})
            changed = not old or old["value"] != value or (old.get("fields") or {}) != new_fields
            entries[name] = {
                "name": name, "kind": kind, "value": value, "fields": new_fields,
                "description": description if description or not old else old.get("description", ""),
                "tags": list(tags) if tags is not None else list(old.get("tags", []) if old else []),
                "created": old["created"] if old else now, "updated": now if changed or not old else old["updated"],
                "created_by": old["created_by"] if old else source, "updated_by": source,
                "version": (old.get("version", 1) + (1 if changed else 0)) if old else 1,
                "info": _derive_info(kind, value, new_fields),
            }
        self.audit("update" if old else "create", name, source, kind=kind, **({} if changed else {"value": "same"}))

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
               description: str = "", charset: str = "alnum") -> str:
        """The entry's value; generated (and stored) first if it does not exist yet."""
        if not valid_name(name):
            raise ValueError("name: lowercase letters, digits and . _ / -")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        with self._edit() as entries:
            e = entries.get(name)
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
                entries[name] = {"name": name, "kind": kind, "value": value, "fields": fields,
                                 "description": description or "generated", "tags": [], "created": now,
                                 "updated": now, "created_by": source, "updated_by": source, "version": 1,
                                 "info": _derive_info(kind, value, fields)}
                created = True
        if created:
            self.audit("generate", name, source, kind=kind)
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

    def delete_prefix(self, prefix: str, source: str = "user") -> int:
        with self._edit() as entries:
            gone = [n for n in entries if n.startswith(prefix)]
            for n in gone:
                del entries[n]
        for n in gone:
            self.audit("delete", n, source)
        return len(gone)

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
                              "fields": dict(old.get("fields") or {}) if old else {},
                              "description": (old or {}).get("description") or description,
                              "tags": (old or {}).get("tags", []), "created": old["created"] if old else now,
                              "updated": now, "created_by": old["created_by"] if old else source,
                              "updated_by": source, "version": old.get("version", 1) + 1 if old else 1, "info": {}}
        for n in changed:
            self.audit("import", n, source)
