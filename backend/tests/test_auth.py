import importlib
import stat

import pytest
from fastapi.testclient import TestClient

PW = "correct horse"


@pytest.fixture
def mod(tmp_path, monkeypatch):
    monkeypatch.setenv("PROXER_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("PROXER_SECRETS", str(tmp_path / "secrets.env"))
    monkeypatch.setenv("PROXER_CONFIG_DIR", str(tmp_path / "etc"))
    monkeypatch.delenv("PROXER_AUTH", raising=False)
    from proxer import config, main
    importlib.reload(config)
    importlib.reload(main)
    main.limiter.window = 60
    return main


@pytest.fixture
def client(mod):
    mod.auth.set_password(PW)
    with TestClient(mod.app) as c:
        yield c


def test_api_requires_login(client):
    assert client.get("/api/vms").status_code == 401
    assert client.get("/api/info").status_code == 401
    assert client.get("/api/jobs/x/stream").status_code == 401
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/proxmox/check").status_code == 401
    assert client.get("/api/health").json() == {"ok": True}
    st = client.get("/api/auth/status").json()
    assert st["configured"] and not st["logged_in"]


def test_login_logout(client):
    assert client.post("/api/auth/login", json={"password": "wrong-password"}).status_code == 401
    r = client.post("/api/auth/login", json={"password": PW})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.get("/api/vms").status_code == 200
    assert client.get("/api/auth/status").json()["logged_in"]
    client.post("/api/auth/logout")
    assert client.get("/api/vms").status_code == 401


def test_tampered_or_expired_cookie_is_rejected(client, mod):
    client.post("/api/auth/login", json={"password": PW})
    token = client.cookies.get(mod.COOKIE)
    user, exp, sig = token.split(".")
    client.cookies.set(mod.COOKIE, f"{user}.{int(exp) + 9999}.{sig}")
    assert client.get("/api/vms").status_code == 401
    past = "admin.1"
    client.cookies.set(mod.COOKIE, f"{past}.{mod.auth._sign(past)}")
    assert client.get("/api/vms").status_code == 401


def test_lockout_after_repeated_failures(client):
    for _ in range(5):
        assert client.post("/api/auth/login", json={"password": "nope-nope"}).status_code == 401
    r = client.post("/api/auth/login", json={"password": PW})
    assert r.status_code == 429 and "Retry-After" in r.headers


def test_change_password_logs_out_other_sessions(client, mod):
    client.post("/api/auth/login", json={"password": PW})
    with TestClient(mod.app) as other:
        other.post("/api/auth/login", json={"password": PW})
        assert other.get("/api/vms").status_code == 200
        assert client.post("/api/auth/password", json={"current": "bad-guess", "new": "x" * 12}).status_code == 403
        assert client.post("/api/auth/password", json={"current": PW, "new": "short"}).status_code == 422
        assert client.post("/api/auth/password", json={"current": PW, "new": "new password!"}).status_code == 200
        assert client.get("/api/vms").status_code == 200  # this session got a fresh cookie
        assert other.get("/api/vms").status_code == 401
    assert client.post("/api/auth/logout").status_code == 200
    assert client.post("/api/auth/login", json={"password": "new password!"}).status_code == 200


def test_cross_origin_writes_refused(client):
    client.post("/api/auth/login", json={"password": PW})
    r = client.put("/api/vms/web01", json={"name": "web01"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.put("/api/vms/web01", json={"name": "web01"}, headers={"Origin": "http://testserver"})
    assert r.status_code == 200


def test_not_configured(mod):
    with TestClient(mod.app) as c:
        assert c.get("/api/auth/status").json()["configured"] is False
        assert c.post("/api/auth/login", json={"password": "anything1"}).status_code == 409


def test_password_files_are_private(mod, tmp_path):
    mod.auth.set_password(PW)
    for f in (mod.auth.password_file, mod.auth.key_file):
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert PW not in mod.auth.password_file.read_text()


def test_auth_can_be_disabled(tmp_path, monkeypatch, mod):
    monkeypatch.setenv("PROXER_AUTH", "off")
    from proxer import config
    importlib.reload(config)
    importlib.reload(mod)
    with TestClient(mod.app) as c:
        assert c.get("/api/vms").status_code == 200


def test_cli_passwd(tmp_path, monkeypatch, mod):
    import io

    from proxer import cli
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin pw\n"))
    assert cli.main(["passwd", "--stdin"]) == 0
    assert mod.auth.check_password("from stdin pw")
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert cli.main(["passwd", "--stdin"]) == 1
