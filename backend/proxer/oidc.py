"""Login through an OpenID Connect provider (Authelia, Authentik, Keycloak, ...). Optional: without a
configuration nothing of it exists, and the owner account ``admin`` always keeps its own password.

Authorization code flow with PKCE, state and nonce; the ID token is checked with Authlib. What counts:

- An account belongs to an issuer and a subject. User name and e-mail can change at the provider, they never
  decide who somebody is, and a login never takes over an account that was made in Proxer.
- The role comes from the provider's groups at every login, through an explicit mapping. No mapped group: no
  login, and the sessions the account still has end.
- A session lasts ``session_hours``. So a group taken away at the provider ends the access at the next login,
  at the latest when the session runs out; disabling or deleting the user in Proxer ends it at once.
- Logging out ends the session in Proxer, not the one at the provider.

The configuration is CONFIG_DIR/oidc.json (mode 0600, it holds the client secret). It is not part of the
workspace: whoever may edit the workspace must not be able to change who becomes an admin.
"""
from __future__ import annotations

import base64
import hmac
import json
import logging
import secrets
import ssl
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from authlib.common.urls import add_params_to_uri
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from authlib.oidc.core import CodeIDToken
from joserfc import jwt
from joserfc.errors import InvalidKeyIdError, JoseError
from joserfc.jwk import KeySet
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .auth import ROLES, _write_private
from .integrations.http import ca_context, connect_error

log = logging.getLogger(__name__)

STATE_COOKIE = "proxer_oidc"
STATE_TTL = 10 * 60  # to sign in at the provider
CACHE_TTL = 3600  # its metadata and keys
KEYS_AGAIN = 60  # an unknown key id fetches the keys again, at most this often
LEEWAY = 60  # seconds the clocks may differ
# Signatures made with a private key only: never "none", never one made with the client secret.
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA", "Ed25519"]
CALLBACK = "/api/auth/oidc/callback"
Role = Literal["admin", "operator", "viewer"]


class LoginFailed(Exception):
    """``code`` goes to the login page (frontend/src/login.ts has the text), the message to the log."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class OidcConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    name: str = Field("single sign-on", min_length=1, max_length=40)  # "Sign in with <name>"
    issuer: str
    client_id: str = Field(min_length=1, max_length=256)
    client_secret: str = Field("", max_length=1024)  # empty: a public client, PKCE alone protects the code
    public_url: str  # how browsers reach Proxer; <public_url>/api/auth/oidc/callback is the redirect URI
    scopes: list[str] = Field(default_factory=lambda: ["openid", "profile", "email", "groups"], max_length=20)
    groups_claim: str = Field("groups", min_length=1, max_length=128)  # a dot reaches into objects
    roles: dict[Role, list[str]]  # role -> groups at the provider that get it; the highest one counts
    session_hours: int = Field(12, ge=1, le=12)
    ca: str | None = Field(None, max_length=65536)  # PEM of the CA that signed the provider's certificate

    @field_validator("issuer", "public_url")
    @classmethod
    def _url(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        u = urlsplit(v)
        if u.scheme not in ("https", "http") or not u.hostname or u.query or u.fragment or u.username or u.password:
            raise ValueError("an address like https://auth.example.com")
        return v

    @field_validator("issuer")
    @classmethod
    def _issuer(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("the provider must be reached over https")
        return v

    @field_validator("public_url")
    @classmethod
    def _origin(cls, v: str) -> str:
        if urlsplit(v).path:
            raise ValueError("only scheme, host and port, like https://proxer.example.com")
        return v

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, v: list[str]) -> list[str]:
        if any(not s or any(c.isspace() for c in s) for s in v):
            raise ValueError("one word per scope")
        return list(dict.fromkeys(["openid", *v]))

    @field_validator("ca")
    @classmethod
    def _ca(cls, v: str | None) -> str | None:
        v = (v or "").strip() or None
        if v:
            try:
                ssl.create_default_context(cadata=v)
            except (ssl.SSLError, ValueError) as e:
                raise ValueError("not a PEM certificate") from e
        return v

    @model_validator(mode="after")
    def _mapping(self) -> OidcConfig:
        self.roles = {r: g for r in ROLES if (g := [x.strip() for x in self.roles.get(r, []) if x.strip()])}
        if self.enabled and not self.roles:
            raise ValueError("roles: name at least one group that gets a role, otherwise nobody can log in")
        return self

    def role(self, groups: list[str]) -> str | None:
        """The highest role one of the groups has; None when none is mapped. ROLES starts with the highest."""
        return next((r for r in ROLES if set(self.roles.get(r, [])) & set(groups)), None)


class Identity(BaseModel):
    issuer: str
    subject: str
    username: str = ""
    display_name: str = ""
    groups: list[str] = []


def _claim(claims: dict[str, Any], name: str) -> Any:
    """``groups``, or ``realm_access.roles`` for a list inside an object."""
    if name in claims:
        return claims[name]
    value: Any = claims
    for part in name.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


class Oidc:
    def __init__(self, path: Path, sign: Callable[[str], str], transport: httpx.BaseTransport | None = None):
        """``sign``: makes the signature of the short-lived cookie that carries a login to its callback."""
        self.path = path
        self.transport = transport  # tests: a simulated provider
        self._sign = sign
        self._lock = threading.RLock()
        self._cache: dict[str, Any] = {}

    # --- configuration --------------------------------------------------------------------------
    def config(self) -> OidcConfig | None:
        try:
            return OidcConfig.model_validate_json(self.path.read_text())
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:  # ValidationError is a ValueError; its text could quote the secret
            log.error("%s cannot be used (%s): login through the provider is off", self.path, type(e).__name__)
            return None

    def active(self) -> OidcConfig | None:
        c = self.config()
        return c if c and c.enabled else None

    def issuer(self) -> str | None:
        """Accounts of any other issuer are locked out (auth.Auth)."""
        c = self.active()
        return c.issuer if c else None

    def public(self) -> dict[str, Any]:
        """The configuration without the client secret."""
        c = self.config()
        if c is None:
            return {"config": None, "secret_set": False}
        return {"config": c.model_dump(exclude={"client_secret"}), "secret_set": bool(c.client_secret),
                "redirect_uri": c.public_url + CALLBACK}

    def merged(self, data: dict[str, Any]) -> OidcConfig:
        """A configuration as sent by the UI: without ``client_secret`` the stored one stays, but only for the
        same provider and client. It must never go to another address than the one it was entered for."""
        data = dict(data)
        if data.get("client_secret") is None:
            data.pop("client_secret", None)
        new = OidcConfig.model_validate(data)
        old = self.config()
        if "client_secret" not in data and old and old.client_secret:
            if (old.issuer, old.client_id) != (new.issuer, new.client_id):
                raise ValueError("enter the client secret again: it belongs to the previous provider or client")
            new.client_secret = old.client_secret
        return new

    def save(self, config: OidcConfig) -> None:
        with self._lock:
            _write_private(self.path, config.model_dump_json(indent=2))
            self._cache = {}

    def delete(self) -> bool:
        with self._lock:
            self._cache = {}
            try:
                self.path.unlink()
            except FileNotFoundError:
                return False
        return True

    # --- the provider ----------------------------------------------------------------------------
    def _client(self, c: OidcConfig) -> httpx.Client:
        verify = ca_context(c.ca) if c.ca else True
        return httpx.Client(timeout=10, follow_redirects=False, verify=verify, transport=self.transport)

    @staticmethod
    def _why(url: str, e: httpx.HTTPError) -> str:
        """Why the provider could not be asked, in words. The address only as far as the port."""
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
        if isinstance(e, httpx.TimeoutException):
            return f"{origin} did not answer in time"
        return str(connect_error(origin, e, can_skip=False)) if isinstance(e, httpx.ConnectError) else type(e).__name__

    @staticmethod
    def _json(r: httpx.Response, what: str) -> dict[str, Any]:
        if r.status_code != 200:
            raise LoginFailed("provider", f"{what}: HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise LoginFailed("provider", f"{what}: not a JSON object")
        return data

    def _get(self, c: OidcConfig, url: str, what: str, token: str | None = None) -> dict[str, Any]:
        try:
            with self._client(c) as http:
                r = http.get(url, headers={"Authorization": f"Bearer {token}"} if token else {})
        except httpx.HTTPError as e:
            raise LoginFailed("provider", f"{what}: {self._why(url, e)}") from None
        return self._json(r, what)

    def metadata(self, c: OidcConfig) -> dict[str, Any]:
        with self._lock:
            if self._cache.get("issuer") == c.issuer and time.monotonic() - self._cache["at"] < CACHE_TTL:
                return self._cache["metadata"]
        m = self._get(c, f"{c.issuer}/.well-known/openid-configuration", "the provider's configuration")
        if str(m.get("issuer", "")).rstrip("/") != c.issuer:
            raise LoginFailed("provider", "the provider's configuration names another issuer than the one entered")
        for key in ("authorization_endpoint", "token_endpoint", "jwks_uri", "userinfo_endpoint"):
            if not str(m.get(key, "")).startswith("https://") and (key != "userinfo_endpoint" or m.get(key)):
                raise LoginFailed("provider", f"the provider's configuration has no https address as {key}")
        with self._lock:
            self._cache = {"issuer": c.issuer, "at": time.monotonic(), "metadata": m}
        return m

    def _keys(self, c: OidcConfig, again: bool = False) -> KeySet:
        url = self.metadata(c)["jwks_uri"]
        with self._lock:
            keys, at = self._cache.get("keys"), self._cache.get("keys_at", 0.0)
            if keys is not None and not (again and time.monotonic() - at > KEYS_AGAIN):
                return keys
        data = self._get(c, url, "the provider's keys")
        usable = []
        for k in data.get("keys") or []:  # one Proxer cannot use must not lose the others
            if not isinstance(k, dict) or k.get("use", "sig") != "sig" or k.get("kty") == "oct":
                continue
            try:
                usable += KeySet.import_key_set({"keys": [k]}).keys
            except (JoseError, ValueError, KeyError, TypeError) as e:
                log.debug("a key of the login provider is not usable: %s", type(e).__name__)
        with self._lock:
            keys = self._cache["keys"] = KeySet(usable)
            self._cache["keys_at"] = time.monotonic()
        return keys

    def test(self, c: OidcConfig) -> str:
        """Reads the provider's configuration and keys; raises LoginFailed. Nobody is logged in."""
        with self._lock:
            self._cache = {}
        m = self.metadata(c)
        if not self._keys(c).keys:
            raise LoginFailed("provider", "the provider publishes no key Proxer can check a login with")
        known = m.get("scopes_supported")
        missing = [s for s in c.scopes if isinstance(known, list) and s not in known]
        return f"The provider does not list the scope {', '.join(missing)}." if missing else ""

    # --- a login ------------------------------------------------------------------------------------
    def start(self) -> tuple[str, str]:
        """(address at the provider to send the browser to, content of the state cookie)"""
        c = self._need()
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        url = add_params_to_uri(self.metadata(c)["authorization_endpoint"], [
            ("response_type", "code"), ("client_id", c.client_id), ("redirect_uri", c.public_url + CALLBACK),
            ("scope", " ".join(c.scopes)), ("state", state), ("nonce", nonce),
            ("code_challenge", create_s256_code_challenge(verifier)), ("code_challenge_method", "S256")])
        saved = {"state": state, "nonce": nonce, "verifier": verifier, "exp": int(time.time()) + STATE_TTL}
        payload = base64.urlsafe_b64encode(json.dumps(saved).encode()).decode().rstrip("=")
        return url, f"{payload}.{self._sign('oidc:' + payload)}"

    def finish(self, cookie: str | None, params: dict[str, str]) -> Identity:
        """Who came back from the provider. Raises LoginFailed."""
        c = self._need()
        saved = self._state(cookie)
        if not hmac.compare_digest(saved["state"].encode(), params.get("state", "").encode()):
            raise LoginFailed("expired", "the answer does not belong to the login this browser started")
        if params.get("iss", c.issuer).rstrip("/") != c.issuer:
            raise LoginFailed("failed", "the answer names another issuer")
        if params.get("error") or not params.get("code"):
            raise LoginFailed("cancelled" if params.get("error") == "access_denied" else "failed",
                              f"the provider refused: {params.get('error', 'no code')[:64]!r}")
        tokens = self._exchange(c, params["code"], saved["verifier"])
        claims = self._id_token(c, str(tokens.get("id_token") or ""), saved["nonce"], tokens.get("access_token"))
        info: dict[str, Any] = {}
        url, access = self.metadata(c).get("userinfo_endpoint"), tokens.get("access_token")
        if url and access and (_claim(claims, c.groups_claim) is None or not claims.get("preferred_username")):
            # not every provider puts them into the ID token
            info = self._get(c, url, "the provider's user information", str(access))
            if info.get("sub") != claims["sub"]:
                raise LoginFailed("failed", "the user information is about somebody else")
        everything = {**info, **claims}
        groups = _claim(claims, c.groups_claim)
        groups = _claim(info, c.groups_claim) if groups is None else groups
        return Identity(
            issuer=c.issuer, subject=claims["sub"], username=str(everything.get("preferred_username") or ""),
            display_name=str(everything.get("name") or everything.get("preferred_username") or ""),
            groups=[groups] if isinstance(groups, str) else [g for g in groups if isinstance(g, str)]
            if isinstance(groups, list) else [])

    def _need(self) -> OidcConfig:
        c = self.active()
        if c is None:
            raise LoginFailed("off", "login through a provider is not set up")
        return c

    def _state(self, cookie: str | None) -> dict[str, Any]:
        payload, _, sig = (cookie or "").partition(".")
        if not payload or not hmac.compare_digest(sig.encode(), self._sign("oidc:" + payload).encode()):
            raise LoginFailed("expired", "no login was started in this browser")
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if data["exp"] < time.time():
            raise LoginFailed("expired", "the login took too long")
        return data

    def _exchange(self, c: OidcConfig, code: str, verifier: str) -> dict[str, Any]:
        m = self.metadata(c)
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": c.public_url + CALLBACK,
                "code_verifier": verifier}
        auth = None
        methods = m.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        if c.client_secret and "client_secret_basic" in methods:
            auth = (quote(c.client_id, safe=""), quote(c.client_secret, safe=""))
        else:
            form |= {"client_id": c.client_id} | ({"client_secret": c.client_secret} if c.client_secret else {})
        try:
            with self._client(c) as http:
                r = http.post(m["token_endpoint"], data=form, auth=auth, headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            raise LoginFailed("provider", f"the provider's token endpoint: {self._why(m['token_endpoint'], e)}") \
                from None
        return self._json(r, "the provider's token endpoint")

    def _id_token(self, c: OidcConfig, token: str, nonce: str, access_token: Any) -> dict[str, Any]:
        try:
            try:
                decoded = jwt.decode(token, self._keys(c), algorithms=ALGORITHMS)
            except InvalidKeyIdError:  # the provider changed its keys
                decoded = jwt.decode(token, self._keys(c, again=True), algorithms=ALGORITHMS)
            claims = CodeIDToken(
                decoded.claims, decoded.header, params={"nonce": nonce, "client_id": c.client_id,
                                                        "access_token": access_token},
                options={"iss": {"essential": True, "values": [c.issuer, c.issuer + "/"]},
                         "aud": {"essential": True, "value": c.client_id}})
            claims.validate(leeway=LEEWAY)
        except (JoseError, ValueError, TypeError, KeyError) as e:  # its text never holds the token
            raise LoginFailed("failed", f"the ID token is not valid: {type(e).__name__} {e}"[:200]) from None
        if not isinstance(claims["sub"], str) or not claims["sub"]:
            raise LoginFailed("failed", "the ID token names no user")
        return dict(claims)


def explain(e: ValidationError) -> str:
    """The first problem of a configuration, without the values (one is the client secret)."""
    err = e.errors(include_input=False, include_url=False)[0]
    where = ".".join(map(str, err["loc"]))
    return f"{where}: {err['msg']}" if where else err["msg"]
