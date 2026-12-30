"""Logins: the owner account ``admin`` and further users with roles.

The owner's password hash (scrypt) lives in CONFIG_DIR/admin.hash and is set with `proxer passwd`
(the installer does this) or changed from the UI. Further users (CONFIG_DIR/users.json) are created
by an admin in the UI or with `proxer user`; each has a role:

    admin     everything: users, API tokens, settings, every secret environment
    operator  changes the spec and runs jobs; secrets only in environments that grant it access
    viewer    reads the spec, the jobs and the logs; secrets only where an environment grants it

Sessions are HMAC-signed cookies, so they survive restarts and need no database. The owner's is
``admin-0-<random>.<expiry>.<sig>``; a further user's is
``<user>-<account id>-<epoch>-<random>.<expiry>.<sig>``. The account id is made once when the
account is created and never reused, so a session belongs to one account for its whole life: it
ends with the account, also when a new account gets the same name later. Changing the owner's
password rotates the signing key, which logs out every session; changing another user's password,
role or disabling them bumps their epoch, which logs out that user's sessions only.

Accounts from before account ids get theirs at the next login. Cookies of further users from
before (``<user>-<epoch>-<random>``) are not accepted any more: those users log in once again.
The owner's cookies keep working.

An account of the login provider (oidc.py) has ``sso`` (issuer and subject) instead of a password hash. Its
role is set at every login from the provider's groups, and it only works while that provider is configured.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path

from .statefile import load_json, set_aside

COOKIE = "proxer_session"
SESSION_TTL = 12 * 3600
MIN_PASSWORD = 8
# OWASP's current minimum for scrypt is N=2^17, r=8, p=1 (128 MiB). Older hashes (N=2^14) still
# verify and are re-hashed with these parameters on the next successful login.
_N, _R, _P = 2**17, 8, 1


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=dklen, maxmem=256 * n * r + 2**20)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = _scrypt(password, salt, _N, _R, _P, 32)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


MAX_PASSWORD = 1024


def validate_password(password: str) -> None:
    """The one length rule for every new password (account creation, password change, CLI and API).
    Raises ValueError, before anything is hashed or written."""
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password must be at least {MIN_PASSWORD} characters")
    if len(password) > MAX_PASSWORD:
        raise ValueError(f"password must be at most {MAX_PASSWORD} characters")


_VERIFY_LOCK = threading.Lock()
_dummy: list[str] = []


def _dummy_hash() -> str:
    """A hash nobody's password matches, made once: verifying against it costs what a real check costs."""
    if not _dummy:
        _dummy.append(hash_password(secrets.token_hex(16)))
    return _dummy[0]


def needs_rehash(stored: str) -> bool:
    try:
        _, n, r, p, _, _ = stored.strip().split("$")
        return (int(n), int(r), int(p)) != (_N, _R, _P)
    except ValueError:
        return True


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.strip().split("$")
        if algo != "scrypt":
            return False
        expected = base64.b64decode(dk)
        calc = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p), len(expected))
        return hmac.compare_digest(calc, expected)
    except (ValueError, TypeError):
        return False


def _write_private(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(content)
    os.replace(tmp, path)


def _new_account_id() -> str:
    return secrets.token_hex(8)


OWNER = "admin"
ROLES = ("admin", "operator", "viewer")
# What a role may do with the API, in token scopes (see main._scope_allows).
ROLE_SCOPE = {"admin": "admin", "operator": "write", "viewer": "read"}
USER_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}\Z")


class Auth:
    def __init__(self, password_file: Path, key_file: Path, revoked_file: Path | None = None,
                 users_file: Path | None = None):
        self.password_file = password_file
        self.key_file = key_file
        # Sessions ended with "log out" (session id -> expiry), so a copied cookie stops working too.
        self.revoked_file = revoked_file or key_file.with_name("sessions-revoked.json")
        self.users_file = users_file or password_file.with_name("users.json")
        self._lock = threading.RLock()
        self.sso_issuer: Callable[[], str | None] = lambda: None  # the login provider in use (oidc.py)

    @property
    def configured(self) -> bool:
        return self.password_file.exists() and self.password_file.read_text().strip() != ""

    # --- the owner (admin.hash) -----------------------------------------------------------------
    def set_password(self, password: str, user: str = OWNER) -> None:
        """Set a user's password. For the owner this rotates the session key (everyone is logged out)."""
        validate_password(password)
        if user != OWNER:
            if self._users().get(user, {}).get("sso"):
                # a password of its own would still work after the provider withdrew the access
                raise ValueError(f"{user} logs in through the login provider and has no password in Proxer")
            self._set_user(user, hash=hash_password(password), bump=True)
            return
        _write_private(self.password_file, hash_password(password) + "\n")
        _write_private(self.key_file, secrets.token_hex(32) + "\n")  # invalidates all sessions

    def password_mark(self) -> str:
        """Changes when the owner's password is set, also by `proxer passwd` in another process (and not when a
        login only re-hashes it): a digest of the session key, which set_password makes anew."""
        try:
            return hashlib.sha256(self.key_file.read_bytes()).hexdigest()
        except OSError:
            return ""

    def check_password(self, password: str, user: str = OWNER) -> bool:
        """One scrypt at a time: each takes 128 MiB, so parallel logins from anyone on the network could
        otherwise exhaust the container's memory. Passwords longer than any that can be set (see
        validate_password) are refused first."""
        if len(password) > MAX_PASSWORD:
            return False
        with _VERIFY_LOCK:
            return self._check_password(password, user)

    def _check_password(self, password: str, user: str) -> bool:
        if user != OWNER:
            if not self._users().get(user, {}).get("hash"):  # unknown, or an account of the login provider
                verify_password(password, _dummy_hash())  # same work as for a real user: no name oracle
                return False
            return self._check_user(user, password)
        if not self.configured:
            return False
        stored = self.password_file.read_text()
        ok = verify_password(password, stored)
        if ok and needs_rehash(stored):
            try:
                _write_private(self.password_file, hash_password(password) + "\n")
            except OSError:
                pass
        return ok

    # --- further users (users.json) ---------------------------------------------------------------
    def _account_id(self, name: str, create: bool = False) -> str:
        """The id the account was created with ("" if there is no such account). An account from
        before account ids gets one when `create` is set."""
        u = self._users().get(name)
        if u is None:
            return ""
        if not u.get("id") and create:
            try:
                self._set_user(name)
            except KeyError:
                return ""
            u = self._users().get(name) or {}
        return str(u.get("id") or "")

    def _users(self) -> dict[str, dict]:
        data = load_json(self.users_file, {})  # a corrupt file is moved aside, never overwritten
        return {k: v for k, v in data.items() if isinstance(v, dict) and k != OWNER}

    def _save_users(self, data: dict[str, dict]) -> None:
        _write_private(self.users_file, json.dumps(data, indent=2))

    def _set_user(self, name: str, bump: bool = False, **changes: object) -> None:
        with self._lock:
            data = self._users()
            if name not in data:
                raise KeyError(name)
            data[name].update(changes)
            if not data[name].get("id"):  # an account from before account ids
                data[name]["id"] = _new_account_id()
            if bump:
                data[name]["epoch"] = int(data[name].get("epoch", 0)) + 1
            self._save_users(data)

    def _check_user(self, name: str, password: str) -> bool:
        u = self._users().get(name)
        if not u or u.get("disabled") or not u.get("hash"):
            return False
        ok = verify_password(password, u["hash"])
        if ok:
            changes: dict[str, object] = {"last_login": time.time()}
            if needs_rehash(u["hash"]):
                changes["hash"] = hash_password(password)
            try:
                self._set_user(name, **changes)
            except (OSError, KeyError):
                pass
        return ok

    def users(self) -> list[dict]:
        """Every account (the owner first), without password hashes."""
        out = [{"name": OWNER, "role": "admin", "display_name": "Owner", "disabled": False, "owner": True,
                "created": None, "last_login": None, "sso": False}]
        for name, u in sorted(self._users().items()):
            out.append({"name": name, "role": u.get("role", "viewer"), "display_name": u.get("display_name", ""),
                        "disabled": bool(u.get("disabled")), "owner": False, "created": u.get("created"),
                        "last_login": u.get("last_login"), "sso": bool(u.get("sso"))})
        return out

    def user(self, name: str) -> dict | None:
        return next((u for u in self.users() if u["name"] == name), None)

    def role(self, name: str | None) -> str | None:
        """The role of an active account, None if it does not exist or is disabled."""
        if name == OWNER:
            return "admin"
        u = self._users().get(name or "")
        if not u or u.get("disabled") or (u.get("sso") and u["sso"].get("issuer") != self.sso_issuer()):
            return None
        return u.get("role", "viewer")

    def sso_login(self, issuer: str, subject: str, role: str | None, username: str = "",
                  display_name: str = "") -> tuple[str, str]:
        """The account of somebody the login provider vouches for: (name, "created" | "role" | ""), the second
        says what changed. Found by issuer and subject only; a first login makes one with a name of its own.
        PermissionError: no ``role`` (their sessions end), or disabled in Proxer."""
        with self._lock:
            data = self._users()
            name = next((n for n, u in data.items()
                         if u.get("sso") == {"issuer": issuer, "subject": subject}), None)
            if role is None:
                if name is not None:
                    self._set_user(name, bump=True)
                raise PermissionError("no_role")
            if name is not None:
                if data[name].get("disabled"):
                    raise PermissionError("disabled")
                changed = role != data[name].get("role")
                self._set_user(name, bump=changed, role=role, display_name=display_name[:64], last_login=time.time())
                return name, "role" if changed else ""
            base = re.sub(r"[^a-z0-9_]+", "_", username.lower().split("@")[0]).strip("_")[:28]
            base = base if USER_RE.match(base) else f"u_{base}".rstrip("_") if base else "user"
            name = next(n for i in range(1, len(data) + 3)
                        if (n := base if i == 1 else f"{base}_{i}") != OWNER and n not in data)
            now = time.time()
            data[name] = {"role": role, "display_name": display_name[:64], "disabled": False, "created": now,
                          "last_login": now, "epoch": 0, "id": _new_account_id(),
                          "sso": {"issuer": issuer, "subject": subject}}
            self._save_users(data)
            return name, "created"

    def create_user(self, name: str, password: str, role: str = "viewer", display_name: str = "") -> None:
        if not USER_RE.match(name):
            raise ValueError("user name: 2 to 32 lowercase letters, digits and _, starting with a letter")
        if role not in ROLES:
            raise ValueError(f"role: one of {', '.join(ROLES)}")
        validate_password(password)
        with self._lock:
            data = self._users()
            if name == OWNER or name in data:
                raise ValueError(f"a user named '{name}' exists already")
            data[name] = {"hash": hash_password(password), "role": role, "display_name": display_name[:64],
                          "disabled": False, "created": time.time(), "epoch": 0, "id": _new_account_id()}
            self._save_users(data)

    def update_user(self, name: str, *, role: str | None = None, disabled: bool | None = None,
                    display_name: str | None = None) -> None:
        """Change role, display name or disabled. A new role or disabling logs the user out."""
        if name == OWNER:
            raise ValueError("the owner account 'admin' is always an admin and cannot be disabled")
        if role is not None and role not in ROLES:
            raise ValueError(f"role: one of {', '.join(ROLES)}")
        changes: dict[str, object] = {}
        if role is not None:
            changes["role"] = role
        if disabled is not None:
            changes["disabled"] = disabled
        if display_name is not None:
            changes["display_name"] = display_name[:64]
        old = self._users().get(name)
        if old is None:
            raise KeyError(name)
        if old.get("sso") and role not in (None, old.get("role")):
            raise ValueError(f"the role of {name} comes from their groups at the login provider")
        bump = (role is not None and role != old.get("role")) or (disabled is True and not old.get("disabled"))
        self._set_user(name, bump=bump, **changes)

    def delete_user(self, name: str) -> bool:
        if name == OWNER:
            raise ValueError("the owner account 'admin' cannot be deleted")
        with self._lock:
            data = self._users()
            if data.pop(name, None) is None:
                return False
            self._save_users(data)
        return True

    def _key(self) -> bytes:
        if not self.key_file.exists():
            _write_private(self.key_file, secrets.token_hex(32) + "\n")
        return self.key_file.read_text().strip().encode()

    def _sign(self, payload: str) -> str:
        return hmac.new(self._key(), payload.encode(), hashlib.sha256).hexdigest()

    def _epoch(self, name: str) -> int:
        return 0 if name == OWNER else int(self._users().get(name, {}).get("epoch", 0))

    def issue(self, user: str = OWNER, ttl: int = SESSION_TTL) -> str:
        """A session cookie for the user. Raises KeyError when there is no such account."""
        who = user
        if user != OWNER:
            account = self._account_id(user, create=True)
            if not account:
                raise KeyError(user)
            who = f"{user}-{account}"
        payload = f"{who}-{self._epoch(user)}-{secrets.token_hex(8)}.{int(time.time()) + ttl}"
        return f"{payload}.{self._sign(payload)}"

    def _revoked(self) -> dict[str, float]:
        data = load_json(self.revoked_file, {})
        try:
            return {k: float(v) for k, v in data.items()}
        except (ValueError, TypeError):
            set_aside(self.revoked_file, "expiry times are not numbers")
            return {}

    def session_user(self, token: str | None) -> str | None:
        """The user a valid session cookie belongs to (None: invalid, expired, logged out, the account
        it was issued for is gone or disabled, or its password/role changed since)."""
        if not token or token.count(".") != 2:
            return None
        sid, exp, sig = token.split(".")
        if not hmac.compare_digest(sig, self._sign(f"{sid}.{exp}")):
            return None
        if not (exp.isdigit() and int(exp) > time.time()):
            return None
        if sid in self._revoked():
            return None
        parts = sid.split("-")
        if len(parts) == 2 and parts[0] == OWNER:  # sessions from before 0.5
            return OWNER
        if len(parts) == 3 and parts[0] == OWNER:
            return OWNER if parts[1] == "0" else None
        # A further user's session names the account it was issued for. The three-part form from
        # before account ids names none and is refused.
        if len(parts) != 4 or parts[0] == OWNER or not parts[2].isdigit():
            return None
        user, account, epoch = parts[0], parts[1], int(parts[2])
        stored = self._account_id(user)
        if not stored or not hmac.compare_digest(account.encode(), stored.encode()):
            return None
        if self.role(user) is None or epoch != self._epoch(user):
            return None
        return user

    def valid(self, token: str | None) -> bool:
        return self.session_user(token) is not None

    def revoke(self, token: str | None) -> None:
        """Log out one session: its id is remembered until the cookie would have expired anyway."""
        if not token or token.count(".") != 2 or not self.valid(token):
            return
        user, exp, _ = token.split(".")
        with self._lock:
            now = time.time()
            data = {k: v for k, v in self._revoked().items() if v > now}
            data[user] = float(exp)
            _write_private(self.revoked_file, json.dumps(data))


class LoginRefused(Exception):
    """No password check for this client now. wait: seconds until it is worth trying again."""

    def __init__(self, wait: int, locked: bool):
        super().__init__(f"login refused for {wait} s")
        self.wait = wait
        self.locked = locked  # too many failed logins (else: too many checks at the same time)


class LoginLimiter:
    """Locks out a client after too many failed logins in a time window, and bounds the password
    checks that run at the same time.

    A login first reserves a slot (`reserve`) and gives it back with its result (`release`); both are
    atomic. A reserved slot counts like a failure until its result is known, so requests sent in
    parallel get no more tries than requests sent one after another. A client holds at most
    `max_pending_client` slots and all clients together `max_pending`, which keeps the number of
    threads waiting for the one scrypt at a time (see Auth.check_password) small.
    """

    def __init__(self, max_failures: int = 5, window: float = 15 * 60, max_pending: int = 8,
                 max_pending_client: int = 2, pending_ttl: float = 60):
        self.max_failures = max_failures
        self.window = window
        self.max_pending = max_pending
        self.max_pending_client = max_pending_client
        # A slot that was never given back (its request died before the check started) ends after this.
        self.pending_ttl = pending_ttl
        self._lock = threading.Lock()
        self._fails: dict[str, deque[float]] = {}
        self._pending: dict[int, tuple[str, float]] = {}  # slot -> (client, reserved at)
        self._next = 0
        self._mark = ""

    def new_password(self, mark: str) -> None:
        """Forget every failure when the owner's password was set since the last call (Auth.password_mark):
        whoever just reset it with `proxer passwd` is not kept out by the tries with the old one."""
        with self._lock:
            if mark != self._mark:
                self._mark = mark
                self._fails.clear()

    def _clean(self, now: float) -> None:
        """Drop what has run out: old failures, clients without any, slots nobody gave back."""
        for client in list(self._fails):
            q = self._fails[client]
            while q and q[0] <= now - self.window:
                q.popleft()
            if not q:
                del self._fails[client]
        for slot in [s for s, (_, at) in self._pending.items() if at <= now - self.pending_ttl]:
            del self._pending[slot]

    def _lock_left(self, client: str, now: float) -> int:
        q = self._fails.get(client)
        if not q or len(q) < self.max_failures:
            return 0
        return max(1, math.ceil(q[0] + self.window - now))

    def reserve(self, client: str) -> int:
        """A slot for one password check; it must go back with `release`. Raises LoginRefused when the
        client is locked out or too many checks are running."""
        with self._lock:
            now = time.monotonic()
            self._clean(now)
            wait = self._lock_left(client, now)
            if wait:
                raise LoginRefused(wait, locked=True)
            mine = sum(1 for c, _ in self._pending.values() if c == client)
            fails = len(self._fails.get(client, ()))
            if (mine >= self.max_pending_client or fails + mine >= self.max_failures
                    or len(self._pending) >= self.max_pending):
                raise LoginRefused(1, locked=False)  # a running check takes about a second
            self._next += 1
            self._pending[self._next] = (client, now)
            return self._next

    def release(self, slot: int, ok: bool | None) -> bool:
        """Give a slot back. ok: the password was right (forget the failures), wrong (count one), or
        None when the check did not finish (nothing is counted). True when this failure locks the client out."""
        with self._lock:
            client, _ = self._pending.pop(slot, (None, 0.0))
            if client is None:
                return False  # given back already, or run out
            if ok:
                self._fails.pop(client, None)
            elif ok is False:
                self._fails.setdefault(client, deque()).append(time.monotonic())
                return len(self._fails[client]) == self.max_failures
            return False


class TokenStore:
    """API tokens for scripts, the CLI and AI agents: ``Authorization: Bearer pxr_...``.

    Only a SHA-256 of each token is stored (CONFIG_DIR/api-tokens.json); the token itself is
    shown once when it is created.
    """

    PREFIX = "pxr_"
    # read: GET (and the read-only POSTs preview/validate). write: everything a deploy needs.
    # admin: also tokens, users, settings and the password. secrets: only the secret store, limited
    # to the environments that grant the token access (for AI agents and CI). Tokens from before
    # scopes count as write.
    SCOPES = ("read", "write", "admin", "secrets")

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()

    @contextlib.contextmanager
    def _changing(self) -> Iterator[None]:
        """From reading the file to writing it: the service and the command line both do that, and what one of them
        read before the other wrote must not be put back. The lock is on the folder, so there is no file to own."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path.parent, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)

    def _load(self) -> dict[str, dict]:
        return load_json(self.path, {})  # a corrupt file is moved aside, never overwritten

    def _save(self, data: dict) -> None:
        _write_private(self.path, json.dumps(data, indent=2))

    def create(self, name: str, scope: str = "write", expires_days: float | None = None,
               approve_deletes: bool = False) -> str:
        """``approve_deletes``: what deletes waits for a person's approval (deletions.py)."""
        if not name or len(name) > 64 or not all(c.isalnum() or c in "-_." for c in name):
            raise ValueError("token name: letters, digits, - _ . (max 64)")
        if scope not in self.SCOPES:
            raise ValueError(f"scope: one of {', '.join(self.SCOPES)}")
        if expires_days is not None and not 0 < expires_days <= 3650:
            raise ValueError("expires_days: between 1 and 3650 (or empty for no expiry)")
        with self._changing():
            data = self._load()
            if name in data:
                raise ValueError(f"a token named '{name}' already exists")
            token = self.PREFIX + secrets.token_urlsafe(32)
            now = time.time()
            data[name] = {"sha256": hashlib.sha256(token.encode()).hexdigest(), "created": now, "last_used": None,
                          "scope": scope, "expires": now + expires_days * 86400 if expires_days else None,
                          "approve_deletes": approve_deletes}
            self._save(data)
        return token

    def list(self) -> list[dict]:
        return [{"name": k, "created": v.get("created"), "last_used": v.get("last_used"),
                 "scope": v.get("scope") or "write", "expires": v.get("expires"),
                 "approve_deletes": bool(v.get("approve_deletes"))}
                for k, v in sorted(self._load().items())]

    def get(self, name: str) -> dict | None:
        """The entry of ``list``, None when there is none or it has expired."""
        t = next((t for t in self.list() if t["name"] == name), None)
        return None if t is None or (t["expires"] and float(t["expires"]) < time.time()) else t

    def set_approve_deletes(self, name: str, on: bool) -> bool:
        with self._changing():
            data = self._load()
            if name not in data:
                return False
            data[name]["approve_deletes"] = on
            self._save(data)
        return True

    def revoke(self, name: str) -> bool:
        with self._changing():
            data = self._load()
            if data.pop(name, None) is None:
                return False
            self._save(data)
        return True

    def revoke_all(self, keep: set[str] | None = None) -> int:
        with self._changing():
            data = self._load()
            kept = {k: v for k, v in data.items() if keep and k in keep}
            self._save(kept)
        return len(data) - len(kept)

    def lookup(self, token: str | None) -> tuple[str, str] | None:
        """(name, scope) if the token is valid and not expired."""
        if not token or not token.startswith(self.PREFIX):
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        for name, v in self._load().items():
            if hmac.compare_digest(v.get("sha256", ""), digest):
                if v.get("expires") and float(v["expires"]) < time.time():
                    return None
                if not v.get("last_used") or time.time() - v["last_used"] > 60:
                    self._used(name, digest)
                return name, v.get("scope") or "write"
        return None

    def _used(self, name: str, digest: str) -> None:
        try:
            with self._changing():
                data = self._load()
                if name in data and data[name].get("sha256") == digest:
                    data[name]["last_used"] = time.time()
                    self._save(data)
        except OSError:
            pass  # only the time of the last use is missing then

    def check(self, token: str | None) -> str | None:
        """The token's name if it is valid."""
        found = self.lookup(token)
        return found[0] if found else None
