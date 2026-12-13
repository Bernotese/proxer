"""Single admin login.

The password hash (scrypt) lives in CONFIG_DIR/admin.hash and is set with `proxer passwd`
(the installer does this) or changed from the UI. Sessions are HMAC-signed cookies, so they
survive restarts and need no database. Changing the password rotates the signing key, which
logs out every session.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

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


class Auth:
    def __init__(self, password_file: Path, key_file: Path, revoked_file: Path | None = None):
        self.password_file = password_file
        self.key_file = key_file
        # Sessions ended with "log out" (session id -> expiry), so a copied cookie stops working too.
        self.revoked_file = revoked_file or key_file.with_name("sessions-revoked.json")
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return self.password_file.exists() and self.password_file.read_text().strip() != ""

    def set_password(self, password: str) -> None:
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"password must be at least {MIN_PASSWORD} characters")
        _write_private(self.password_file, hash_password(password) + "\n")
        _write_private(self.key_file, secrets.token_hex(32) + "\n")  # invalidates all sessions

    def check_password(self, password: str) -> bool:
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

    def _key(self) -> bytes:
        if not self.key_file.exists():
            _write_private(self.key_file, secrets.token_hex(32) + "\n")
        return self.key_file.read_text().strip().encode()

    def _sign(self, payload: str) -> str:
        return hmac.new(self._key(), payload.encode(), hashlib.sha256).hexdigest()

    def issue(self) -> str:
        payload = f"admin-{secrets.token_hex(8)}.{int(time.time()) + SESSION_TTL}"
        return f"{payload}.{self._sign(payload)}"

    def _revoked(self) -> dict[str, float]:
        try:
            data = json.loads(self.revoked_file.read_text()) if self.revoked_file.exists() else {}
            return {k: float(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except (ValueError, OSError, TypeError):
            return {}

    def valid(self, token: str | None) -> bool:
        if not token or token.count(".") != 2:
            return False
        user, exp, sig = token.split(".")
        if not hmac.compare_digest(sig, self._sign(f"{user}.{exp}")):
            return False
        if not (exp.isdigit() and int(exp) > time.time()):
            return False
        return user not in self._revoked()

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


class LoginLimiter:
    """Locks out a client after too many failed logins in a time window."""

    def __init__(self, max_failures: int = 5, window: float = 15 * 60):
        self.max_failures = max_failures
        self.window = window
        self._fails: dict[str, deque[float]] = defaultdict(deque)

    def _recent(self, client: str) -> deque[float]:
        q = self._fails[client]
        cutoff = time.monotonic() - self.window
        while q and q[0] < cutoff:
            q.popleft()
        return q

    def retry_after(self, client: str) -> int:
        """Seconds until the client may try again, 0 if not locked out."""
        q = self._recent(client)
        if len(q) < self.max_failures:
            return 0
        return max(1, int(q[0] + self.window - time.monotonic()))

    def failed(self, client: str) -> None:
        self._recent(client).append(time.monotonic())

    def succeeded(self, client: str) -> None:
        self._fails.pop(client, None)


class TokenStore:
    """API tokens for scripts, the CLI and AI agents: ``Authorization: Bearer pxr_...``.

    Only a SHA-256 of each token is stored (CONFIG_DIR/api-tokens.json); the token itself is
    shown once when it is created.
    """

    PREFIX = "pxr_"
    # read: GET (and the read-only POSTs preview/validate). write: everything a deploy needs.
    # admin: also tokens, settings and the password. Tokens from before scopes count as write.
    SCOPES = ("read", "write", "admin")

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()

    def _load(self) -> dict[str, dict]:
        try:
            return json.loads(self.path.read_text()) if self.path.exists() else {}
        except (ValueError, OSError):
            return {}

    def _save(self, data: dict) -> None:
        _write_private(self.path, json.dumps(data, indent=2))

    def create(self, name: str, scope: str = "write", expires_days: float | None = None) -> str:
        if not name or len(name) > 64 or not all(c.isalnum() or c in "-_." for c in name):
            raise ValueError("token name: letters, digits, - _ . (max 64)")
        if scope not in self.SCOPES:
            raise ValueError(f"scope: one of {', '.join(self.SCOPES)}")
        if expires_days is not None and not 0 < expires_days <= 3650:
            raise ValueError("expires_days: between 1 and 3650 (or empty for no expiry)")
        with self._lock:
            data = self._load()
            if name in data:
                raise ValueError(f"a token named '{name}' already exists")
            token = self.PREFIX + secrets.token_urlsafe(32)
            now = time.time()
            data[name] = {"sha256": hashlib.sha256(token.encode()).hexdigest(), "created": now, "last_used": None,
                          "scope": scope, "expires": now + expires_days * 86400 if expires_days else None}
            self._save(data)
        return token

    def list(self) -> list[dict]:
        return [{"name": k, "created": v.get("created"), "last_used": v.get("last_used"),
                 "scope": v.get("scope") or "write", "expires": v.get("expires")}
                for k, v in sorted(self._load().items())]

    def revoke(self, name: str) -> bool:
        with self._lock:
            data = self._load()
            if data.pop(name, None) is None:
                return False
            self._save(data)
        return True

    def revoke_all(self, keep: set[str] | None = None) -> int:
        with self._lock:
            data = self._load()
            kept = {k: v for k, v in data.items() if keep and k in keep}
            self._save(kept)
        return len(data) - len(kept)

    def lookup(self, token: str | None) -> tuple[str, str] | None:
        """(name, scope) if the token is valid and not expired."""
        if not token or not token.startswith(self.PREFIX):
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._lock:
            data = self._load()
            for name, v in data.items():
                if hmac.compare_digest(v.get("sha256", ""), digest):
                    if v.get("expires") and float(v["expires"]) < time.time():
                        return None
                    if not v.get("last_used") or time.time() - v["last_used"] > 60:
                        v["last_used"] = time.time()
                        try:
                            self._save(data)
                        except OSError:
                            pass
                    return name, v.get("scope") or "write"
        return None

    def check(self, token: str | None) -> str | None:
        """The token's name if it is valid."""
        found = self.lookup(token)
        return found[0] if found else None
