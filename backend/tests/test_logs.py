"""The service log: levels, redaction, the in-memory buffer behind GET /api/logs, and what gets logged."""
import json
import logging
import time

from fastapi.testclient import TestClient
from test_api import PW, env, run  # noqa: F401  (fixture)

from proxer import logs


def _msgs(level="debug"):
    return [(r["level"], r["msg"]) for r in logs.buffer.tail(limit=2000, level=level)]


def test_redact_masks_credentials():
    cases = {
        "Authorization: PVEAPIToken=proxer@pve!proxer=12345678-aaaa-bbbb-cccc-1234567890ab": "12345678-aaaa",
        "header Bearer pxr_abcdefghijklmnopqrstuvwxyz012345": "abcdefghijklmnop",
        "hook token pxj_abcdefghijklmnopqrstuvwxyz012345 used": "abcdefghijklmnop",
        "POST https://discord.com/api/webhooks/123456/SeCrEtToKeN failed": "SeCrEtToKeN",
        "clone https://user:hunter2pw@git.example.org/repo.git": "hunter2pw",
        "apply with password=hunter2pw and more": "hunter2pw",
        'input {"db_password": "hunter2pw"}': "hunter2pw",
        "yaml admin_password: hunter2pw": "hunter2pw",
        "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n-----END OPENSSH PRIVATE KEY-----": "b3BlbnNzaC1rZXk",
    }
    for text, secret in cases.items():
        out = logs.redact(text)
        assert secret not in out and "***" in out, out
    for plain in ("GET /api/vms -> 200 in 3 ms (user:admin)", "POST /api/jobs -> 200 in 9 ms (token:ci, 10.0.0.1)",
                  "no Proxmox API token: set PROXMOX_VE_API_TOKEN in /etc/proxer/secrets.env"):
        assert logs.redact(plain) == plain


def test_redact_takes_time_in_proportion_to_the_text():
    """A path of 60 kB from somebody without a login is logged too: it once held up the whole service for minutes."""
    start = time.perf_counter()
    for pump in ("a", "a.", "a-", "token", "token=", "password ", "://a", "a:", "-----BEGIN ", " "):
        logs.redact("GET /" + pump * (60_000 // len(pump)))
    assert time.perf_counter() - start < 5


def test_levels_filter_and_one_line_per_record():
    logs.setup(level="warning", fmt="text")
    lg = logging.getLogger("proxer.test")
    assert logs.current_level() == "warning"
    before = max((r["seq"] for r in logs.buffer.tail(limit=1)), default=0)  # the buffer may be full already
    lg.info("not kept")
    lg.warning("first line\nFAKE     proxer.auth: login: user admin token=abc123456789")
    rows = logs.buffer.tail(limit=2000, after=before)
    assert len(rows) == 1 and rows[0]["level"] == "warning"
    assert "\n" not in rows[0]["msg"] and "abc123456789" not in rows[0]["msg"]  # no forged line, no secret
    assert logs.set_level("debug") == "debug" and logs.current_level() == "debug"
    assert logs.set_level(None) == "warning"  # back to the environment's level
    assert logs.normalise("WARN") == "warning" and logs.normalise("nonsense") == "info"
    try:
        raise RuntimeError("boom password=hunter2pw")
    except RuntimeError:
        lg.exception("it failed")
    row = logs.buffer.tail(limit=1)[0]
    assert "RuntimeError" in row["trace"] and "hunter2pw" not in row["trace"]
    assert json.loads(logs.JsonFormatter().format(logging.LogRecord("proxer.x", logging.INFO, "", 0, "hi", None, None))
                      )["msg"] == "hi"
    logs.setup(level="info")


def test_api_logs_requests_logins_and_jobs(env):  # noqa: F811
    c = env
    logs.set_level("debug")
    assert TestClient(c.main.app).post("/api/auth/login", json={"password": "wrong-password"}).status_code == 401
    assert c.put("/api/vms/web01", json={"name": "web01", "image": "ubuntu-24.04"}).status_code == 200
    assert c.get("/api/vms?secret_query=hunter2pw").status_code == 200
    job = run(c, "plan")
    assert job["status"] == "succeeded"
    msgs = _msgs()
    text = "\n".join(m for _, m in msgs)
    assert ("warning", "failed login for user 'admin' from testclient") in msgs
    assert any(lv == "info" and m.startswith("login: user admin") for lv, m in msgs)
    assert any(lv == "info" and m.startswith("PUT /api/vms/web01 -> 200") and "user:admin" in m for lv, m in msgs)
    assert any(lv == "debug" and m.startswith("GET /api/vms -> 200") for lv, m in msgs)  # reads are debug
    assert any(m.startswith(f"job {job['id']} started: plan") for _, m in msgs)
    assert any(lv == "info" and m.startswith(f"job {job['id']} succeeded") for lv, m in msgs)
    assert any(lv == "debug" and "GET /cluster/resources" in m for lv, m in msgs)  # Proxmox calls are debug
    for secret in (PW, "wrong-password", "hunter2pw", "proxer=abc", c.session):
        assert secret not in text

    r = c.get("/api/logs?level=warning").json()
    assert r["level"] == "debug" and r["lines"] and all(x["level"] in ("warning", "error") for x in r["lines"])
    last = r["lines"][-1]["seq"]
    assert c.get(f"/api/logs?level=warning&after={last}").json()["lines"] == []
    assert all("login" in x["msg"].lower() for x in c.get("/api/logs?level=debug&q=LOGIN").json()["lines"])

    # the level is a setting, applies at once, and null falls back to the environment's level
    s = c.get("/api/settings").json()
    assert s["log_level"] is None
    assert c.put("/api/settings", json={**s, "log_level": "error"}).status_code == 200
    assert logs.current_level() == "error"
    assert c.put("/api/settings", json={**s, "log_level": "loud"}).status_code == 422
    assert c.put("/api/settings", json={**s, "log_level": None}).status_code == 200
    assert logs.current_level() == "info"

    # admins only
    c.post("/api/users", json={"name": "vera", "password": "vera-password", "role": "operator"})
    other = TestClient(c.main.app)
    assert other.post("/api/auth/login", json={"username": "vera", "password": "vera-password"}).status_code == 200
    assert other.get("/api/logs").status_code == 403


def test_unhandled_error_is_logged_and_answered_cleanly(env, monkeypatch):  # noqa: F811
    c = env

    def boom():
        raise RuntimeError("kaputt token=abc123456789")

    monkeypatch.setattr(c.main.store, "history", lambda *a, **k: boom())
    r = c.get("/api/history")
    assert r.status_code == 500 and "kaputt" not in r.text and "log" in r.json()["detail"].lower()
    row = [x for x in logs.buffer.tail(limit=50, level="error") if "GET /api/history failed" in x["msg"]][-1]
    assert "RuntimeError: kaputt" in row["trace"] and "abc123456789" not in row["trace"]
