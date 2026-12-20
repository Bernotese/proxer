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


def test_password_length_limits_are_the_same_everywhere(client, mod, monkeypatch):
    import io

    from proxer import cli
    longest, too_long = "p" * mod.MAX_PASSWORD, "p" * (mod.MAX_PASSWORD + 1)
    st = client.get("/api/auth/status").json()
    assert (st["min_password"], st["max_password"]) == (8, 1024)
    client.post("/api/auth/login", json={"password": PW})

    # account creation: refused before anything is written, the longest allowed one works
    for bad in ("short", too_long):
        r = client.post("/api/users", json={"name": "erin", "password": bad})
        assert r.status_code == 422 and "password must be at" in r.json()["detail"]
    assert mod.auth.role("erin") is None
    assert client.post("/api/users", json={"name": "erin", "password": longest, "role": "operator"}).status_code == 200
    with TestClient(mod.app) as erin:
        assert erin.post("/api/auth/login", json={"username": "erin", "password": longest}).status_code == 200

        # an admin sets a user's password: a refused one changes nothing, not even the role sent with it
        r = client.put("/api/users/erin", json={"password": too_long, "role": "viewer"})
        assert r.status_code == 422 and mod.auth.role("erin") == "operator"
        assert erin.get("/api/vms").status_code == 200  # still logged in
        # the user's own change
        for bad in ("short", too_long):
            assert erin.post("/api/auth/password", json={"current": longest, "new": bad}).status_code == 422
        assert erin.get("/api/vms").status_code == 200 and mod.auth.check_password(longest, "erin")

    # the owner: API and CLI refuse the same lengths, password and session stay as they were
    assert client.post("/api/auth/password", json={"current": PW, "new": too_long}).status_code == 422
    for bad in ("short", too_long):
        monkeypatch.setattr("sys.stdin", io.StringIO(bad + "\n"))
        assert cli.main(["passwd", "--stdin"]) == 1
        monkeypatch.setattr("sys.stdin", io.StringIO(bad + "\n"))
        assert cli.main(["passwd", "--user", "erin", "--stdin"]) == 1
        monkeypatch.setattr("sys.stdin", io.StringIO(bad + "\n"))
        assert cli.main(["user", "add", "frank", "--stdin"]) == 1
    assert mod.auth.role("frank") is None and mod.auth.check_password(longest, "erin")
    assert client.get("/api/vms").status_code == 200 and mod.auth.check_password(PW)
    assert not mod.auth.check_password(too_long)
    assert client.post("/api/auth/password", json={"current": PW, "new": longest}).status_code == 200
    assert client.get("/api/vms").status_code == 200 and mod.auth.check_password(longest)


# --- the login limiter: slots for running checks ------------------------------------------------
def test_limiter_counts_running_checks_like_failures():
    from proxer.auth import LoginLimiter, LoginRefused
    lim = LoginLimiter(max_failures=5, window=60, max_pending=8, max_pending_client=2)
    for _ in range(4):
        lim.release(lim.reserve("a"), False)
    one = lim.reserve("a")  # 4 failures + 1 running
    with pytest.raises(LoginRefused) as e:  # a second one could be the sixth try
        lim.reserve("a")
    assert not e.value.locked and e.value.wait == 1
    lim.release(one, False)
    lim.release(one, False)  # given back twice: counted once
    assert len(lim._fails["a"]) == 5
    with pytest.raises(LoginRefused) as e:
        lim.reserve("a")
    assert e.value.locked and 55 <= e.value.wait <= 60 and lim.retry_after("a") == e.value.wait
    lim.release(lim.reserve("b"), False)  # another client is not touched


def test_limiter_success_cancel_and_end_of_the_lock(monkeypatch):
    from proxer import auth as auth_mod
    from proxer.auth import LoginLimiter, LoginRefused
    now = [1000.0]
    monkeypatch.setattr(auth_mod.time, "monotonic", lambda: now[0])
    lim = LoginLimiter(max_failures=3, window=60, pending_ttl=30)
    lim.release(lim.reserve("a"), False)
    lim.release(lim.reserve("a"), None)  # a check that did not finish counts nothing
    lim.release(lim.reserve("a"), False)
    lim.release(lim.reserve("a"), True)  # a right password forgets the failures
    assert lim._fails == {}
    for _ in range(3):
        lim.release(lim.reserve("a"), False)
    with pytest.raises(LoginRefused) as e:
        lim.reserve("a")
    assert e.value.locked and e.value.wait == 60
    now[0] += 59.5
    assert lim.retry_after("a") == 1  # never 0 while it is still locked
    now[0] += 0.5
    assert lim.retry_after("a") == 0
    lim.release(lim.reserve("a"), True)
    # a slot nobody gave back runs out, and nothing is kept for clients without failures
    lim.reserve("lost")
    lim.reserve("lost")
    with pytest.raises(LoginRefused):
        lim.reserve("lost")
    now[0] += 31
    lim.release(lim.reserve("lost"), None)
    assert lim._pending == {} and lim._fails == {}
    for i in range(50):
        assert lim.retry_after(f"client-{i}") == 0
    assert lim._fails == {}


def test_parallel_logins_are_bounded_per_client_and_in_total(client, mod, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    mod.limiter.max_pending, mod.limiter.max_pending_client = 3, 2
    started, go = threading.Semaphore(0), threading.Event()
    calls = []

    def stub(password, user="admin"):  # stands in for the scrypt check: waits until the test lets it go
        calls.append(password)
        started.release()
        assert go.wait(20)
        return password == PW

    monkeypatch.setattr(mod.auth, "check_password", stub)

    def login(addr, password):
        with TestClient(mod.app, client=(addr, 50000)) as c:
            return c.post("/api/auth/login", json={"password": password})

    with ThreadPoolExecutor(8) as pool:
        try:
            held = [pool.submit(login, "10.0.0.1", "wrong-one"), pool.submit(login, "10.0.0.1", "wrong-two")]
            for _ in held:
                assert started.acquire(timeout=20)
            # the same client: no third check while two run; nothing reached the password check
            r = login("10.0.0.1", PW)
            assert r.status_code == 429 and r.headers["Retry-After"] == "1" and "same time" in r.json()["detail"]
            # another client still gets in, up to the total; then everyone waits a moment
            held.append(pool.submit(login, "10.0.0.2", PW))
            assert started.acquire(timeout=20)
            assert login("10.0.0.3", PW).status_code == 429
            assert len(calls) == 3
        finally:
            go.set()
        assert [f.result().status_code for f in held] == [401, 401, 200]
    assert mod.limiter._pending == {}
    assert len(mod.limiter._fails["10.0.0.1"]) == 2 and "10.0.0.2" not in mod.limiter._fails
    assert login("10.0.0.3", PW).status_code == 200  # nobody stays locked out by the busy client


def test_a_failing_check_gives_its_slot_back(client, mod, monkeypatch):
    def boom(password, user="admin"):
        raise OSError("disk gone")

    monkeypatch.setattr(mod.auth, "check_password", boom)
    with TestClient(mod.app, raise_server_exceptions=False) as c:
        for _ in range(4):
            assert c.post("/api/auth/login", json={"password": PW}).status_code == 500
    assert mod.limiter._pending == {} and mod.limiter._fails == {}
