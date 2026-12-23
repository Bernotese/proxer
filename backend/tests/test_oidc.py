"""Login through an OpenID Connect provider (oidc.py), against a simulated one."""
from __future__ import annotations

import base64
import json
import ssl
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import RSAKey
from test_api import PW, env  # noqa: F401
from test_backups import certificate

from proxer.integrations.http import ca_context
from proxer.oidc import LoginFailed

ISSUER = "https://auth.example.com/realms/home"
SECRET = "client-secret-for-tests"
CONFIG = {"issuer": ISSUER, "client_id": "proxer", "client_secret": SECRET, "public_url": "http://testserver",
          "name": "Example", "roles": {"admin": ["infra"], "operator": ["ops"], "viewer": ["staff"]}}


class Provider:
    """What it says about the user is in ``claims``; ``token`` / ``info`` replace parts of its answers."""

    def __init__(self):
        self.key = RSAKey.generate_key(2048, {"kid": "one", "use": "sig"})
        self.claims = {"sub": "id-1", "preferred_username": "Olga.K", "name": "Olga K", "email": "olga@example.com",
                       "groups": ["ops", "other"]}
        self.token: dict = {}
        self.info: dict | None = None
        self.header: dict = {}
        self.metadata: dict = {}
        self.sent: dict = {}  # the authorization request
        self.requests: list[httpx.Request] = []
        self.down = False

    def __call__(self, r: httpx.Request) -> httpx.Response:
        self.requests.append(r)
        if self.down:
            raise httpx.ConnectError("no route")
        path = str(r.url).removeprefix(ISSUER)
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/auth", "token_endpoint": f"{ISSUER}/token",
                "jwks_uri": f"{ISSUER}/keys", "userinfo_endpoint": f"{ISSUER}/me", **self.metadata})
        if path == "/keys":
            return httpx.Response(200, json={"keys": [{"kty": "nonsense"}, self.key.as_dict(private=False)]})
        if path == "/me":
            assert r.headers["authorization"] == "Bearer access"
            return httpx.Response(200, json=self.info or self.claims)
        assert path == "/token", path
        form = {k: v[0] for k, v in parse_qs(r.content.decode()).items()}
        assert base64.b64decode(r.headers["authorization"].split()[1]).decode() == f"proxer:{SECRET}"
        assert form["redirect_uri"] == self.sent["redirect_uri"]
        if form["code"] != "good" or create_s256_code_challenge(form["code_verifier"]) != self.sent["code_challenge"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": "proxer", "iat": now, "exp": now + 300, "nonce": self.sent["nonce"],
                  **self.claims, **self.token}
        token = jwt.encode({"alg": "RS256", "kid": self.key.kid, **self.header},
                           {k: v for k, v in claims.items() if v is not None}, self.key)
        return httpx.Response(200, json={"access_token": "access", "token_type": "Bearer", "id_token": token})


@pytest.fixture
def sso(env):  # noqa: F811
    p = Provider()
    env.main.oidc.transport = httpx.MockTransport(p)
    r = env.put("/api/oidc", json=CONFIG)
    assert r.status_code == 200, r.text
    return env, p


def browser(c) -> TestClient:
    return TestClient(c.main.app, follow_redirects=False)


def login(b: TestClient, p: Provider, **answer) -> str:
    """One round trip; where the browser ends up ("/" when logged in)."""
    r = b.get("/api/auth/oidc/login")
    assert r.status_code == 303, r.text
    p.sent = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    r = b.get("/api/auth/oidc/callback", params={"code": "good", "state": p.sent["state"], **answer})
    assert r.status_code == 303, r.text
    return r.headers["location"]


def me(b: TestClient) -> dict:
    r = b.get("/api/auth/me")
    return r.json() if r.status_code == 200 else {}


def test_without_a_provider_the_login_is_what_it_was(env):  # noqa: F811
    assert env.get("/api/auth/status").json()["sso"] is None
    assert env.get("/api/oidc").json() == {"config": None, "secret_set": False}
    b = browser(env)
    for path in ("login", "callback?code=x&state=y"):
        assert b.get(f"/api/auth/oidc/{path}").status_code == 404
    assert b.post("/api/auth/login", json={"password": PW}).status_code == 200
    assert me(b)["name"] == "admin" and me(b)["sso"] is False


def test_a_login_creates_an_account_with_the_role_of_the_group(sso):
    c, p = sso
    b = browser(c)
    assert b.get("/api/auth/status").json() | {"sso": "Example", "user": None} == b.get("/api/auth/status").json()
    assert login(b, p) == "/"
    assert p.sent["redirect_uri"] == "http://testserver/api/auth/oidc/callback"
    assert p.sent["scope"].startswith("openid ")
    assert me(b) == {"kind": "user", "name": "olga_k", "role": "operator", "scope": "write", "admin": False,
                     "display_name": "Olga K", "owner": False, "sso": True, "machines": None}
    assert b.get("/api/users").status_code == 403
    assert [(u["name"], u["sso"]) for u in c.get("/api/users").json()] == [("admin", False), ("olga_k", True)]
    # logging out ends the session in Proxer
    cookie = b.cookies["proxer_session"]
    b.post("/api/auth/logout")
    assert c.main.auth.session_user(cookie) is None


def test_the_identity_is_issuer_and_subject(sso):
    c, p = sso
    c.post("/api/users", json={"name": "mallory", "password": "mallory-password", "role": "admin"})
    b = browser(c)
    login(b, p)
    p.claims |= {"email": "new@example.com", "preferred_username": "olga.new", "name": "Olga New"}
    assert login(b, p) == "/" and me(b)["name"] == "olga_k" and me(b)["display_name"] == "Olga New"
    # somebody else with the name of a local account, of the owner, or of another one of the provider's
    names = {"mallory": "mallory_2", "admin": "admin_2", "olga.k": "olga_k_2", "": "user", "123": "u_123"}
    for i, (username, name) in enumerate(names.items()):
        p.claims |= {"sub": f"other-{i}", "preferred_username": username}
        other = browser(c)
        assert login(other, p) == "/" and me(other)["name"] == name and me(other)["role"] == "operator"
    assert c.main.auth.user("mallory")["role"] == "admin"


def test_roles_follow_the_groups_and_their_withdrawal(sso):
    c, p = sso
    b, second = browser(c), browser(c)
    login(b, p)
    p.claims["groups"] = ["staff", "infra"]  # the highest one counts
    login(second, p)
    assert me(second)["role"] == "admin" and me(b) == {}  # a new role ends the older sessions
    p.claims["groups"] = ["unknown"]
    assert login(browser(c), p) == "/?login=no_role"
    assert me(second) == {}
    p.claims["groups"] = []
    p.claims["sub"] = "never-seen"
    assert login(browser(c), p) == "/?login=no_role" and len(c.get("/api/users").json()) == 2


def test_logins_are_in_the_audit_log(sso):
    c, p = sso
    login(browser(c), p)
    p.claims |= {"groups": [], "preferred_username": "typed-name"}
    assert login(browser(c), p) == "/?login=no_role"
    browser(c).get("/api/auth/oidc/callback?code=good&state=x")  # nobody started it
    rows = c.get("/api/audit", params={"area": "login"}).json()["entries"]
    got = [(r["actor"], r["outcome"], r.get("detail")) for r in rows if "provider" in r["what"]]
    # refused ones: one line per minute, whoever it was
    assert got == [("unknown", "refused", "no role in Proxer"), ("user:olga_k", "ok", None)]
    assert "typed-name" not in str(rows)


def test_an_admin_locks_an_account_out(sso):
    c, p = sso
    b = browser(c)
    login(b, p)
    assert c.put("/api/users/olga_k", json={"role": "admin"}).status_code == 422
    assert c.put("/api/users/olga_k", json={"password": "a-local-password"}).status_code == 422
    assert b.post("/api/auth/login", json={"username": "olga_k", "password": "a-local-password"}).status_code == 401
    assert c.put("/api/users/olga_k", json={"disabled": True}).status_code == 200
    assert me(b) == {} and login(b, p) == "/?login=disabled"
    first = c.main.auth._account_id("olga_k")
    c.delete("/api/users/olga_k")
    assert login(b, p) == "/" and c.main.auth._account_id("olga_k") != first


@pytest.mark.parametrize("token", [
    {"exp": int(time.time()) - 3600}, {"exp": None}, {"aud": "another"}, {"aud": ["proxer", "x"], "azp": "x"},
    {"iss": "https://evil.example.com"}, {"nonce": "another"}, {"nonce": None}, {"sub": None}, {"sub": ""}])
def test_a_token_that_is_not_valid_logs_nobody_in(sso, token):
    c, p = sso
    p.token = token
    b = browser(c)
    assert login(b, p) == "/?login=failed" and me(b) == {} and len(c.get("/api/users").json()) == 1


def test_signatures(sso):
    c, p = sso
    b = browser(c)
    assert login(b, p) == "/"
    real, p.key = p.key, RSAKey.generate_key(2048, {"kid": "one"})  # the same key id, another key
    assert login(browser(c), p) == "/?login=failed"
    p.key = RSAKey.generate_key(2048, {"kid": "two"})  # the provider rotated its keys
    c.main.oidc._cache["keys_at"] -= 3600
    assert login(browser(c), p) == "/"

    def unsigned(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/token"):
            part = [base64.urlsafe_b64encode(json.dumps(x).encode()).decode().rstrip("=") for x in (
                {"alg": "none"}, {"iss": ISSUER, "aud": "proxer", "sub": "id-1", "nonce": p.sent["nonce"],
                                  "iat": int(time.time()), "exp": int(time.time()) + 300})]
            return httpx.Response(200, json={"id_token": f"{part[0]}.{part[1]}."})
        return p(r)

    c.main.oidc.transport = httpx.MockTransport(unsigned)
    assert login(browser(c), p) == "/?login=failed"
    assert real


def test_the_answer_must_belong_to_this_browser(sso, monkeypatch):
    c, p = sso
    b = browser(c)
    assert login(b, p, state="another") == "/?login=expired"
    assert b.get("/api/auth/oidc/callback?code=good&state=x").headers["location"] == "/?login=expired"  # no cookie
    assert login(b, p, iss="https://evil.example.com") == "/?login=failed"
    assert login(b, p, code="stolen") == "/?login=provider"
    assert login(b, p, error="access_denied") == "/?login=cancelled"
    b.get("/api/auth/oidc/login")
    cookie = b.cookies["proxer_oidc"]
    now = time.time()
    monkeypatch.setattr("proxer.oidc.time.time", lambda: now + 3600)
    with pytest.raises(LoginFailed, match="too long"):
        c.main.oidc.finish(cookie, {"state": "x"})
    assert me(b) == {}


def test_groups_from_the_user_information(sso):
    c, p = sso
    p.token = {"groups": None, "preferred_username": None}
    b = browser(c)
    assert login(b, p) == "/" and me(b)["name"] == "olga_k" and me(b)["role"] == "operator"
    p.info = {**p.claims, "sub": "somebody-else", "groups": ["infra"]}
    assert login(browser(c), p) == "/?login=failed"
    c.put("/api/oidc", json={**CONFIG, "groups_claim": "realm_access.roles"})
    p.token, p.info = {"realm_access": {"roles": ["infra"]}}, None
    login(b, p)
    assert me(b)["role"] == "admin"


def test_the_owner_gets_in_whatever_the_provider_does(sso):
    c, p = sso
    b = browser(c)
    login(b, p)
    p.down = True
    c.main.oidc._cache = {}
    r = browser(c).get("/api/auth/oidc/login")
    assert r.headers["location"] == "/?login=provider"
    owner = browser(c)
    assert owner.post("/api/auth/login", json={"password": PW}).status_code == 200 and me(owner)["owner"]
    # another provider or none: accounts of the old one stay out
    assert me(b)["name"] == "olga_k"
    c.put("/api/oidc", json={**CONFIG, "enabled": False})
    assert me(b) == {} and owner.get("/api/auth/status").json()["sso"] is None
    c.put("/api/oidc", json={**CONFIG, "issuer": "https://new.example.com"})
    assert me(b) == {}
    assert c.delete("/api/oidc").status_code == 200 and me(owner)["owner"]
    c.main.OIDC_FILE.write_text("{broken")
    assert owner.get("/api/auth/status").json()["sso"] is None and me(owner)["owner"]


def test_the_configuration(sso):
    c, p = sso
    r = c.get("/api/oidc")
    assert SECRET not in r.text and r.json()["secret_set"]
    assert r.json()["redirect_uri"] == "http://testserver/api/auth/oidc/callback"
    assert c.main.OIDC_FILE.stat().st_mode & 0o777 == 0o600
    without = {k: v for k, v in CONFIG.items() if k != "client_secret"}
    assert c.put("/api/oidc", json={**without, "name": "New"}).json()["secret_set"]
    r = c.put("/api/oidc", json={**without, "issuer": "https://evil.example.com"})
    assert r.status_code == 422 and "secret again" in r.json()["detail"]
    assert c.post("/api/oidc/test", json={**without, "issuer": "https://evil.example.com"}).status_code == 422
    for bad in ({"issuer": "http://auth.example.com"}, {"roles": {}}, {"roles": {"root": ["x"]}}, {"ca": "x"},
                {"public_url": "https://proxer.example.com/path"}, {"session_hours": 24}, {"unknown": 1}):
        r = c.put("/api/oidc", json={**CONFIG, **bad})
        assert r.status_code == 422 and SECRET not in r.text, bad
    assert c.post("/api/oidc/test", json=without).json() == {"ok": True, "detail": ""}
    p.metadata = {"issuer": "https://other.example.com"}
    assert "another issuer" in c.post("/api/oidc/test", json=without).json()["detail"]
    p.metadata = {"token_endpoint": "http://auth.example.com/token"}
    assert not c.post("/api/oidc/test", json=without).json()["ok"]
    b = browser(c)
    for method, path in (("GET", "/api/oidc"), ("PUT", "/api/oidc"), ("POST", "/api/oidc/test")):
        assert b.request(method, path, json={}).status_code == 401
    token = c.post("/api/tokens", json={"name": "ci", "scope": "write"}).json()["token"]
    assert b.get("/api/oidc", headers={"Authorization": f"Bearer {token}"}).status_code == 403


def test_the_test_says_why_the_provider_cannot_be_asked(sso):
    c, p = sso
    p.down = True
    assert c.post("/api/oidc/test", json=CONFIG).json()["detail"] == \
        "the provider's configuration: cannot reach https://auth.example.com (ConnectError)"

    def untrusted(r):
        raise httpx.ConnectError("x") from ssl.SSLCertVerificationError(1, "certificate verify failed: self-signed")

    c.main.oidc.transport = httpx.MockTransport(untrusted)
    detail = c.post("/api/oidc/test", json=CONFIG).json()["detail"]
    assert "is not trusted: add its CA" in detail and "switch" not in detail


def test_a_homelab_ca_without_key_usage_is_accepted():
    """`openssl req -x509` makes one like that, and Python 3.13 refuses it in its strict mode."""
    pem, _ = certificate(ca=True)
    assert not ca_context(pem).verify_flags & ssl.VERIFY_X509_STRICT
    assert ca_context(pem).check_hostname


def test_another_host_name_goes_to_the_public_one_first(sso):
    c, _ = sso
    c.put("/api/oidc", json={**CONFIG, "public_url": "https://proxer.example.com"})
    r = browser(c).get("/api/auth/oidc/login")
    assert r.headers["location"] == "https://proxer.example.com/api/auth/oidc/login?here=true"
    r = browser(c).get("/api/auth/oidc/login?here=true")  # a reverse proxy may change the host name: once only
    assert r.headers["location"].startswith(f"{ISSUER}/auth?")
