"""Global notifications: channel models, the three senders (no real service), and which event reaches
which channel: failed runs, image builds, certificates and backups, new drift, new findings."""
import email
import email.policy
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fakesmtp import self_signed, serve
from pydantic import ValidationError
from test_api import WEB, env, run  # noqa: F401 - pytest fixture
from test_pipelines import HOOK, jobdef, start

from proxer.jobs import Job
from proxer.models import NOTIFY_EVENTS, Settings
from proxer.notifications import Message, Notifier, drift_key, drift_message, new_drift, run_events
from proxer.notify import NotifyError

TOKEN = "tk_verysecrettoken123"
NTFY = {"type": "ntfy", "name": "phone", "url": "http://10.0.0.5:8090/", "topic": "proxer-lab", "secret": "ntfy/token"}
MAIL = {"type": "smtp", "name": "mail", "host": "127.0.0.1", "sender": "proxer@lab.example", "to": ["me@lab.example"]}


HOOKED = {"type": "webhook", "name": "n8n", "secret": "hooks/n8n"}
HOOK_URL = "http://10.0.0.9:5678/webhook/very-secret-path"


def channel(**kw):
    return Settings(notifications=[kw]).notifications[0]


def save(c, *channels, **kw):
    r = c.put("/api/settings", json={**c.get("/api/settings").json(), "notifications": list(channels), **kw})
    assert r.status_code == 200, r.text
    return r.json()


def ntfy_sink(c, status=200):
    """An ntfy server: collects (URL, Authorization, JSON)."""
    got = []

    def handler(req):
        got.append((str(req.url), req.headers.get("authorization"), json.loads(req.content)))
        return httpx.Response(status, text="the server's own words", headers={"location": "http://evil/"})

    c.main.notifier.ntfy_transport = httpx.MockTransport(handler)
    return got


def secret(c, name="ntfy/token", value=TOKEN, kind="token"):
    r = c.post("/api/secrets", json={"name": name, "value": value, "kind": kind})
    assert r.status_code == 200, r.text


# --- models -----------------------------------------------------------------------------------------
def test_channel_models():
    assert Settings().notifications == []
    ch = channel(**NTFY)
    assert ch.url == "http://10.0.0.5:8090" and "run_failed" in ch.events
    assert set(ch.events) == {k for k, e in NOTIFY_EVENTS.items() if e.default}
    assert channel(**MAIL).port == 587 and channel(**MAIL).security == "starttls"
    assert channel(type="discord", name="ops", secret="discord/ops").mention is None
    for bad in (
            {**NTFY, "url": "ftp://x"}, {**NTFY, "url": "https://user:pw@ntfy.lab"}, {**NTFY, "topic": "a/b"},
            {**NTFY, "topic": None}, {**NTFY, "topic_secret": "ntfy/topic"}, {**NTFY, "token": TOKEN},
            {**NTFY, "events": ["nope"]}, {**NTFY, "name": "a\nb"}, {**NTFY, "type": "webhook"},
            {**HOOKED, "token_header": "Host"}, {**HOOKED, "token_header": "X: y"}, {**HOOKED, "secret": ""},
            {**MAIL, "host": "mail lab"}, {**MAIL, "to": []}, {**MAIL, "to": ["a@b\nBcc: x@y"]},
            {**MAIL, "sender": "x"}, {**MAIL, "username": "me"}, {**MAIL, "password": "pw"},
            {**MAIL, "username": "me", "secret": "mail/pw", "security": "none"},
            {"type": "discord", "name": "ops"}, {"type": "discord", "name": "ops", "secret": "d", "mention": "<b>"}):
        with pytest.raises(ValidationError):
            channel(**bad)
    with pytest.raises(ValidationError, match="same name"):
        Settings(notifications=[NTFY, {**MAIL, "name": "Phone"}])


# --- settings, rights, test message -------------------------------------------------------------------
def test_settings_check_secrets_and_test_message(env):  # noqa: F811
    c = env
    s = c.get("/api/settings").json()
    assert s["notifications"] == []
    r = c.put("/api/settings", json={**s, "notifications": [NTFY]})
    assert r.status_code == 404 and "phone" in r.text and "ntfy/token" in r.text
    secret(c, kind="url", value="https://x.example")
    r = c.put("/api/settings", json={**s, "notifications": [NTFY]})
    assert r.status_code == 422 and "kind url" in r.text
    c.delete("/api/secrets/ntfy/token")
    secret(c)
    save(c, NTFY, public_url="https://proxer.lab")
    text = (c.ws / "proxer.yaml").read_text()
    assert "ntfy/token" in text and TOKEN not in text
    assert {"kind": "settings", "id": "phone", "generate": False} in c.get("/api/secrets/usage").json()["ntfy/token"]

    got = ntfy_sink(c)
    assert c.post("/api/notifications/test", json={"channel": NTFY}).json() == {"ok": True}
    url, auth, body = got[0]
    assert url == "http://10.0.0.5:8090/" and auth == f"Bearer {TOKEN}"
    assert body["topic"] == "proxer-lab" and body["title"] == "Proxer test notification"
    assert body["click"] == "https://proxer.lab/#/settings" and body["priority"] == 3

    # what the server says is never passed on, a redirect is not followed
    for code in (302, 401, 500):
        got = ntfy_sink(c, code)
        r = c.post("/api/notifications/test", json={"channel": NTFY})
        assert r.status_code == 502 and str(code) in r.text and "own words" not in r.text and len(got) == 1
        assert TOKEN not in r.text

    # a deleted secret does not block unrelated settings, but a changed channel is checked again
    c.delete("/api/secrets/ntfy/token")
    save(c, NTFY, drift_interval_min=30)
    assert c.post("/api/notifications/test", json={"channel": NTFY}).status_code == 404
    s = c.get("/api/settings").json()
    assert c.put("/api/settings", json={**s, "notifications": [{**NTFY, "topic": "other"}]}).status_code == 404


def test_only_admins(env):  # noqa: F811
    c = env
    for scope in ("read", "write", "secrets"):
        tok = c.post("/api/tokens", json={"name": f"t-{scope}", "scope": scope}).json()["token"]
        h = {"Authorization": f"Bearer {tok}"}
        assert c.post("/api/notifications/test", json={"channel": NTFY}, headers=h).status_code == 403
        assert c.get("/api/notifications/status", headers=h).status_code == 403
        assert c.put("/api/settings", json=c.get("/api/settings").json(), headers=h).status_code == 403


def test_topic_from_the_secret_store(env):  # noqa: F811
    c = env
    secret(c, "ntfy/topic", "my-hidden-topic", "text")
    got = ntfy_sink(c)
    ch = {"type": "ntfy", "name": "public", "topic_secret": "ntfy/topic"}
    assert c.post("/api/notifications/test", json={"channel": ch}).status_code == 200
    assert got[0][0] == "https://ntfy.sh/" and got[0][1] is None and got[0][2]["topic"] == "my-hidden-topic"
    secret(c, "ntfy/bad", "not a topic", "text")
    r = c.post("/api/notifications/test", json={"channel": {**ch, "topic_secret": "ntfy/bad"}})
    assert r.status_code == 502 and "not a topic" not in r.text


def test_discord_channel_stays_on_discord(env):  # noqa: F811
    c = env
    secret(c, "web/url", "https://10.0.0.1/api/webhooks/1/x", "url")
    c.main.DISCORD_TRANSPORT = httpx.MockTransport(lambda r: pytest.fail("sent"))
    r = c.post("/api/notifications/test", json={"channel": {"type": "discord", "name": "ops", "secret": "web/url"}})
    assert r.status_code == 502 and "only Discord webhook URLs" in r.text and "10.0.0.1" not in r.text


# --- e-mail ---------------------------------------------------------------------------------------
def mailer(tmp_path, password="mail-password-1"):
    store = SimpleNamespace(load_settings=lambda: Settings(public_url="https://proxer.lab"))
    return Notifier(store, SimpleNamespace(get=lambda name, actor=None: password))


def test_smtp_starttls_login_and_content(tmp_path):
    ctx, pem = self_signed(tmp_path)
    n = mailer(tmp_path)
    login = {"username": "proxer", "secret": "mail/pw"}
    msg = Message("Run failed: Nächtlich\nBcc: x@evil", ["Run: Nächtlich", "web01\r\nX: y"], "jobs/abc")
    with serve(ctx=ctx, login=("proxer", "mail-password-1")) as srv:
        n.send(channel(**MAIL | login, port=srv.port, tls={"ca": pem}), msg)
        m = srv.mails[0]
        mail = email.message_from_string(m["data"], policy=email.policy.default)
        assert m["tls"] and m["user"] == "proxer" and m["rcpt"] == ["<me@lab.example>"]
        assert mail["Subject"] == "[Proxer] Run failed: Nächtlich Bcc: x@evil" and mail["Bcc"] is None
        assert mail["From"] == "Proxer <proxer@lab.example>" and mail["Auto-Submitted"] == "auto-generated"
        assert mail.get_content().splitlines() == ["Run: Nächtlich", "web01 X: y", "",
                                                   "https://proxer.lab/#/jobs/abc"]
        # the certificate is verified unless that is switched off
        with pytest.raises(NotifyError, match="certificate could not be verified"):
            n.send(channel(**MAIL | login, port=srv.port), msg)
        n.send(channel(**MAIL | login, port=srv.port, tls={"verify": False}), msg)
        assert len(srv.mails) == 2
        # a server that quotes the password in its answer: nothing of it in the error
        with pytest.raises(NotifyError, match=r"refused the login \(SMTP 535\)") as e:
            mailer(tmp_path, "another-password").send(channel(**MAIL | login, port=srv.port, tls={"ca": pem}), msg)
        assert "another-password" not in str(e.value)
    with serve(ctx=ctx, implicit=True) as srv:
        n.send(channel(**MAIL, port=srv.port, security="tls", tls={"ca": pem}), msg)
        assert srv.mails[0]["tls"]


def test_smtp_failures(tmp_path):
    n, msg = mailer(tmp_path), Message("x")
    with serve() as srv:
        with pytest.raises(NotifyError, match="does not offer STARTTLS"):  # never falls back to clear text
            n.send(channel(**MAIL, port=srv.port), msg)
        assert not srv.mails
        n.send(channel(**MAIL, port=srv.port, security="none"), msg)
        assert len(srv.mails) == 1 and not srv.mails[0]["tls"]
    with pytest.raises(NotifyError, match="cannot reach the mail server"):
        n.send(channel(**MAIL, port=srv.port), msg)
    with serve(refuse=True) as srv, pytest.raises(NotifyError, match="did not accept the message"):
        n.send(channel(**MAIL, port=srv.port, security="none"), msg)


# --- events of runs -----------------------------------------------------------------------------------
FAILING = [{"name": "one", "steps": [{"name": "g", "action": "configure", "hosts": {"names": ["ghost"]}}]}]


def test_failed_runs(env):  # noqa: F811
    c = env
    secret(c)
    got = ntfy_sink(c)
    save(c, {**NTFY, "events": ["run_failed"]}, public_url="https://proxer.lab")
    assert run(c, "plan")["status"] == "succeeded"
    c.main.notifier.flush()
    assert not got

    # ad-hoc run; the message has names and a status, nothing from the log
    c.put("/api/vms/ghost", json={"name": "ghost", "modules": [{"id": "timezone"}]})
    j = run(c, "configure", "ghost")
    assert j["status"] == "failed" and "… notifying phone" in j["log"]
    assert c.main.notifier.flush()
    body = got[0][2]
    assert body["title"] == "Run failed: configure ghost" and body["click"] == f"https://proxer.lab/#/jobs/{j['id']}"
    assert "Status: failed" in body["message"] and body["priority"] == 4
    reasons = [x[2:] for x in j["log"] if x.startswith("✘")]
    assert reasons and not any(x in body["message"] for x in reasons)
    assert c.get("/api/notifications/status").json()["phone"]["ok"] is True

    # a job definition; a dead server changes nothing about the run
    ntfy_sink(c, 500)
    c.put("/api/job-defs/nightly", json=jobdef(stages=FAILING))
    assert start(c)["status"] == "failed"
    c.main.notifier.flush()
    st = c.get("/api/notifications/status").json()["phone"]
    assert st["ok"] is False and st["error"] == "the ntfy server answered HTTP 500"


def test_sending_does_not_hold_up_the_run(env):  # noqa: F811
    c = env
    secret(c)

    def slow(req):
        time.sleep(1.5)
        return httpx.Response(200)

    c.main.notifier.ntfy_transport = httpx.MockTransport(slow)
    save(c, NTFY)
    c.put("/api/vms/ghost", json={"name": "ghost", "modules": [{"id": "timezone"}]})
    run(c, "configure", "ghost")
    assert c.main.notifier._queue.unfinished_tasks == 1 and not c.main.runner.busy()
    assert c.main.notifier.flush()


def test_not_twice_to_the_jobs_own_webhook(env):  # noqa: F811
    c = env
    sent = []

    def discord(req):
        sent.append(json.loads(req.content)["embeds"][0]["title"])
        return httpx.Response(204)

    c.main.DISCORD_TRANSPORT = httpx.MockTransport(discord)
    for name in ("discord/ops", "discord/same"):
        c.post("/api/discord/webhooks", json={"name": name, "url": HOOK})
    c.post("/api/discord/webhooks", json={"name": "discord/other", "url": HOOK + "2"})
    c.put("/api/vms/ghost", json={"name": "ghost", "modules": [{"id": "timezone"}]})
    save(c, {"type": "discord", "name": "same", "secret": "discord/same"},
         {"type": "discord", "name": "other", "secret": "discord/other"})

    def runs(**notify):
        sent.clear()
        c.put("/api/job-defs/nightly", json=jobdef(stages=FAILING, notify={"discord": {
            "webhook_secret": "discord/ops", **notify}}))
        start(c)
        c.main.notifier.flush()
        return sorted(sent)

    assert runs(on=["failure"]) == ["Nightly: failed", "Run failed: Nightly"]  # its own, and the other channel
    assert runs(on=["success"]) == ["Run failed: Nightly", "Run failed: Nightly"]  # the job itself says nothing


def test_run_events():
    job = Job(id="a", action="pipeline", target="x")
    job.event("pipeline", job="x", name="X", stages=[{"name": "s", "steps": [
        {"name": "build", "action": "image-build", "hosts": []},
        {"name": "certs", "action": "certificate", "hosts": []},
        {"name": "save", "action": "backup", "hosts": []}]}])
    for step, host in ((0, "debian-13"), (1, "wildcard"), (2, None)):
        if host:
            job.event("step_host", stage=0, step=step, host=host, status="failed")
        job.event("step", stage=0, step=step, status="failed")
    want = {"image_failed": ["debian-13"], "certificate_failed": ["wildcard"], "backup_failed": ["save"]}
    assert run_events(job, "failed") == {"run_failed": [], **want}
    # continue_on_error: the failure is still reported
    assert run_events(job, "succeeded") == {"run_succeeded": [], **want}
    assert run_events(Job(id="b", action="plan"), "succeeded") == {}
    assert run_events(Job(id="b", action="plan"), "cancelled") == {}
    assert run_events(Job(id="b", action="image-build", target="u"), "failed")["image_failed"] == ["u"]
    job = Job(id="c", action="certificate")
    job.event("certificate", id="lab", status="failed")
    job.event("certificate", id="ok", status="issued")
    assert run_events(job, "failed")["certificate_failed"] == ["lab"]


def test_failed_image_build(env):  # noqa: F811
    c = env
    secret(c)
    got = ntfy_sink(c)
    save(c, {**NTFY, "events": ["image_failed"]})
    assert run(c, "image-build", "nope")["status"] == "failed"
    c.put("/api/vms/ghost", json={"name": "ghost", "modules": [{"id": "timezone"}]})
    run(c, "configure", "ghost")  # a failed run, but not one this channel wants
    c.main.notifier.flush()
    assert [b["title"] for _, _, b in got] == ["Image build failed: nope"] and "click" not in got[0][2]


def test_repeating_checks_report_the_first_failure(env):  # noqa: F811
    c = env
    secret(c)
    got = ntfy_sink(c)
    save(c, NTFY)

    def check(source="schedule"):
        c.main.runner.submit("drift", None, {"guests": False}, source=source, wait=True)
        c.main.notifier.flush()
        return len(got)

    def down(req):
        raise httpx.ConnectError("down")

    up = c.main.status.transport
    c.main.status.transport = httpx.MockTransport(down)
    assert check() == 1 and got[0][2]["title"] == "Run failed: drift"
    assert check() == 1  # every 15 minutes the same news
    assert check("ui") == 2  # somebody started it
    c.main.status.transport = up
    assert check() == 2
    c.main.status.transport = httpx.MockTransport(down)
    assert check() == 3


def test_interrupted_run_is_reported_after_the_restart(env):  # noqa: F811
    c = env
    d = c.ws / ".proxer" / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    (d / "cut.json").write_text(json.dumps({"id": "cut", "action": "apply", "status": "running", "created": 1.0}))
    c.main.runner.load()
    assert [j.id for j in c.main.runner.interrupted] == ["cut"]
    c.main.runner.load()
    assert len(c.main.runner.interrupted) == 1  # only once


# --- drift ------------------------------------------------------------------------------------------
def infra(vm, field, current=1, kind="update"):
    return {"level": "infra", "vm": vm, "kind": kind, "field": field, "spec_field": field, "current": current}


def guest(vm, step, kind="drift", note=""):
    return {"level": "guest", "vm": vm, "kind": kind, "module": "nginx", "step": step, "note": note}


def test_new_drift_compares_with_what_was_known():
    def check(known, *items, error=None, guests=True, partial=False):
        fresh, known = new_drift(known, {"items": list(items), "error": error}, guests, partial)
        return [(i["vm"], i.get("field") or i.get("step")) for i in fresh], known

    a, g = infra("web", "cores", 2), guest("web", "conf")
    fresh, known = check(set(), a, g)
    assert fresh == [("web", "cores"), ("web", "conf")]
    assert check(known, a, {**g, "note": "another text"})[0] == []
    assert check(known, infra("web", "cores", 8), g)[0] == [("web", "cores")]  # changed once more
    # gone and back is new
    _, k = check(known, g)
    assert check(k, a, g)[0] == [("web", "cores")]
    # what could not be compared stays known
    for kw, items in (({"error": "down"}, [g]), ({"guests": False}, [a]), ({"partial": True}, []),
                      ({}, [a, {"level": "guest", "vm": "web", "kind": "unreachable", "note": "no route"}])):
        fresh, k = check(known, *items, **kw)
        assert fresh == [] and k == known, kw


def test_drift_message_only_when_new(env):  # noqa: F811
    c = env
    secret(c)
    got = ntfy_sink(c)
    assert c.put("/api/vms/web01", json=WEB).status_code == 200
    assert run(c, "deploy")["status"] == "succeeded"
    save(c, {**NTFY, "events": ["drift"]}, public_url="https://proxer.lab")

    def check():
        j = run(c, "drift", guests=False)
        assert j["status"] == "succeeded", j["log"]
        c.main.notifier.flush()
        return len(got)

    assert check() == 0
    vmid = c.main.store.get_vm("web01").vmid
    c.pve.vms[vmid]["config"]["cores"] = 7
    assert check() == 1
    assert got[0][2]["title"] == "New drift on 1 machine" and "web01: cores" in got[0][2]["message"]
    assert "7" not in got[0][2]["message"]  # names and counts, no values
    assert got[0][2]["click"] == "https://proxer.lab/#/drift/web01"
    assert check() == 1
    c.pve.vms[vmid]["config"]["cores"] = 2
    assert check() == 1
    c.pve.vms[vmid]["config"]["cores"] = 7
    assert check() == 2


def test_first_check_after_the_update_knows_the_old_report(env):  # noqa: F811
    c = env
    r = SimpleNamespace(log=lambda line: pytest.fail(line))
    save(c, {"type": "ntfy", "name": "phone", "topic": "x"})
    old = {"items": [infra("web", "cores")]}
    c.main.notifier.drift_checked(r, old, old, True, False)
    assert c.main.store.load_notify_state() == {"drift_known": [drift_key(old["items"][0])]}


# --- findings ---------------------------------------------------------------------------------------
def test_new_findings_and_the_existing_alert(env):  # noqa: F811
    c = env
    secret(c)
    got = ntfy_sink(c)
    sent = []
    c.main.DISCORD_TRANSPORT = httpx.MockTransport(lambda r: sent.append(json.loads(r.content)) or httpx.Response(204))
    c.post("/api/discord/webhooks", json={"name": "discord/ops", "url": HOOK})
    save(c, NTFY, {"type": "discord", "name": "ops", "secret": "discord/ops"},
         alerts={"discord_webhook_secret": "discord/ops", "min_severity": "high"})
    f = {"id": "CVE-1", "cve": "CVE-1", "package": "openssl", "severity": "critical", "fix": "fixable"}
    note = c.main.on_new_findings({"web01": [f]})
    c.main.notifier.flush()
    assert note == "✔ Discord notified about new findings · … new findings, notifying phone"
    assert len(sent) == 1 and got[0][2]["title"] == "1 new known vulnerability on 1 machine"
    assert "web01: 1 critical" in got[0][2]["message"]
    assert c.main.on_new_findings({"web01": [{**f, "severity": "low"}]}) is None


# --- physical hosts are machines too ------------------------------------------------------------------
def test_physical_hosts(env, monkeypatch):  # noqa: F811
    from test_api import FakeGuest
    from test_hosts import FACTS

    from proxer.engine.ssh import Result

    class Pi(FakeGuest):
        def run(self, script, timeout=900):
            return Result(0, FACTS, "") if "one uid" in script else super().run(script, timeout)

    c = env
    secret(c)
    got = ntfy_sink(c)
    guest_conn = Pi("pi")
    monkeypatch.setattr(c.main.engine, "connect", lambda vm, host: guest_conn)
    body = {"name": "pi", "address": "192.168.1.60", "modules": [{"id": "motd"}], "guest_drift": True}
    assert c.post("/api/hosts", json=body).status_code == 201
    save(c, NTFY, public_url="https://proxer.lab")
    run(c, "drift")
    c.main.notifier.flush()
    assert not [b for _, _, b in got if "drift" in b["title"]]  # not connected yet: nothing was compared

    assert c.post("/api/hosts/pi/check").json()["connection"]["connected"]
    got.clear()
    run(c, "drift")
    run(c, "drift")
    c.main.notifier.flush()
    news = [b for _, _, b in got if b["title"] == "New drift on 1 machine"]
    assert len(news) == 1 and news[0]["message"].startswith("pi: motd") and \
        news[0]["click"] == "https://proxer.lab/#/drift/pi"

    got.clear()
    guest_conn.run = lambda script, timeout=900: Result(255, "", "No route to host")
    assert run(c, "updates")["status"] == "failed"
    c.main.notifier.flush()
    assert [b["title"] for _, _, b in got] == ["Run failed: updates"]


def test_drift_links():
    def path(*vms):
        return drift_message([guest(v, "x") for v in vms], 1).path

    assert path("pi") == "drift/pi" and path("pi", "web") == "drift"


# --- webhook ------------------------------------------------------------------------------------------
def hook_sink(c, status=200):
    got = []

    def handler(req):
        got.append((str(req.url), dict(req.headers), json.loads(req.content)))
        return httpx.Response(status, text="the server's own words", headers={"location": "http://evil/"})

    c.main.notifier.webhook_transport = httpx.MockTransport(handler)
    return got


def test_webhook_channel(env):  # noqa: F811
    c = env
    got = hook_sink(c)
    s = c.get("/api/settings").json()
    assert c.put("/api/settings", json={**s, "notifications": [HOOKED]}).status_code == 404
    secret(c, "hooks/n8n", HOOK_URL, "url")
    secret(c, "hooks/token", TOKEN)
    # the URL must be a URL entry, the token must not be one
    secret(c, "hooks/other", HOOK_URL, "url")
    for bad in ({**HOOKED, "secret": "hooks/token"}, {**HOOKED, "token_secret": "hooks/other"}):
        r = c.put("/api/settings", json={**s, "notifications": [bad]})
        assert r.status_code == 422 and "is of kind" in r.text
    save(c, {**HOOKED, "events": ["run_failed"], "token_secret": "hooks/token"}, public_url="https://proxer.lab")
    assert "very-secret-path" not in (c.ws / "proxer.yaml").read_text()

    c.put("/api/vms/ghost", json={"name": "ghost", "modules": [{"id": "timezone"}]})
    c.put("/api/job-defs/nightly", json=jobdef(stages=FAILING))
    j = start(c)
    c.main.notifier.flush()
    (url, headers, body), = got
    assert url == HOOK_URL and headers["authorization"] == f"Bearer {TOKEN}"
    assert body["version"] == 1 and body["event"] == "run_failed" and body["level"] == "error"
    assert body["title"] == "Run failed: Nightly" and body["link"] == f"https://proxer.lab/#/jobs/{j['id']}"
    assert body["text"].startswith("Run failed: Nightly\n") and body["text"].endswith(body["link"])
    run_ = body["data"]["run"]
    assert run_["id"] == j["id"] and run_["job"] == "nightly" and run_["status"] == "failed"
    assert run_["failed_steps"] == ["one › g"] and run_["failed_hosts"] == ["ghost"]

    # another header gets the bare token
    r = c.post("/api/notifications/test", json={"channel": {**HOOKED, "token_secret": "hooks/token",
                                                            "token_header": "X-Gotify-Key"}})
    assert r.status_code == 200 and got[1][1]["x-gotify-key"] == TOKEN and got[1][2]["event"] == "test"
    # no redirect, nothing of the answer, the URL or the token in the error
    for code in (302, 500):
        got = hook_sink(c, code)
        r = c.post("/api/notifications/test", json={"channel": HOOKED})
        assert r.status_code == 502 and str(code) in r.text and len(got) == 1
        assert "own words" not in r.text and "very-secret" not in r.text
    for n, url in enumerate(("ftp://x/y", "http://user:pw@10.0.0.9/", "no url", "http://x:port/")):
        secret(c, f"hooks/bad{n}", url, "url")
        r = c.post("/api/notifications/test", json={"channel": {**HOOKED, "secret": f"hooks/bad{n}"}})
        assert r.status_code == 502 and "not a valid" in r.text and url not in r.text


# --- jobs that name a channel ---------------------------------------------------------------------------
def test_job_on_a_channel(env):  # noqa: F811
    c = env
    secret(c)
    got = ntfy_sink(c)
    job = jobdef(notify={"channels": [{"channel": "phone", "on": ["success"]}]})
    assert "no channel named 'phone'" in c.put("/api/job-defs/nightly", json=job).text
    save(c, {**NTFY, "events": []})
    assert c.put("/api/job-defs/nightly", json=job).status_code == 200

    def titles():
        got.clear()
        start(c)
        c.main.notifier.flush()
        return [b["title"] for _, _, b in got]

    quiet = [{"name": "one", "steps": [{"name": "p", "action": "plan"}]}]
    c.put("/api/vms/ghost", json={"name": "ghost", "modules": [{"id": "timezone"}]})
    c.put("/api/job-defs/nightly", json={**job, "stages": quiet})
    assert titles() == ["Run succeeded: Nightly"]
    assert "Status: succeeded\n" in got[0][2]["message"]
    c.put("/api/job-defs/nightly", json={**job, "stages": FAILING})
    assert titles() == []
    failing = {**job, "stages": FAILING, "notify": {"channels": [{"channel": "phone", "on": ["always"]}]}}
    c.put("/api/job-defs/nightly", json=failing)
    assert titles() == ["Run failed: Nightly"]
    save(c, {**NTFY, "events": ["run_failed"]})
    assert titles() == ["Run failed: Nightly"]  # subscribed and named: one message

    # a channel in use is not taken away
    s = c.get("/api/settings").json()
    r = c.put("/api/settings", json={**s, "notifications": []})
    assert r.status_code == 422 and "nightly" in r.text
    two = {**job, "notify": {"channels": [{"channel": "phone"}, {"channel": "phone"}]}}
    assert c.put("/api/job-defs/nightly", json=two).status_code == 422


# --- the other events -------------------------------------------------------------------------------------
def test_events_are_listed_for_the_ui(env):  # noqa: F811
    rows = env.get("/api/notifications/events").json()
    assert [r["id"] for r in rows] == list(NOTIFY_EVENTS) and all(r["label"] and r["hint"] for r in rows)


def test_machine_changes_and_success(env):  # noqa: F811
    c = env
    secret(c)
    got = ntfy_sink(c)
    save(c, {**NTFY, "events": ["machine_changed"]}, {**NTFY, "name": "all-good", "events": ["run_succeeded"]})
    c.put("/api/vms/web01", json=WEB)
    assert run(c, "deploy")["status"] == "succeeded"
    assert run(c, "plan")["status"] == "succeeded"  # only looks: no news
    c.main.notifier.flush()
    assert sorted(b["title"] for _, _, b in got) == ["Machines: web01 (created)", "Run succeeded: deploy"]
    assert all(b["priority"] == 3 for _, _, b in got)

    job = Job(id="r", action="apply")
    for kind in ("destroy", "create", "replace"):
        job.event("change", vm="web", kind=kind, status="applied")
    job.event("change", vm="old", kind="destroy", status="applied")
    job.event("change", vm="new", kind="create", status="failed")
    # what was changed is told even when the run was cancelled afterwards
    assert run_events(job, "cancelled") == {"machine_changed": ["web (replaced)", "old (deleted)"]}


def test_missed_schedule(env):  # noqa: F811
    from datetime import datetime, timedelta

    from proxer.scheduler import LATE_LIMIT

    c = env
    secret(c)
    got = ntfy_sink(c)
    save(c, NTFY)
    c.put("/api/job-defs/nightly", json=jobdef(triggers={"schedules": ["0 3 * * *"]}))
    sched, busy = c.main.scheduler, c.main.runner.busy
    c.main.runner.busy = lambda: True
    try:
        for day in (4, 5):  # the drift check is missed as well, every time: not told
            due = datetime(2026, 5, day, 3, 0)
            sched.run_due(due)
            sched.run_due(due + timedelta(seconds=LATE_LIMIT + 60))
    finally:
        c.main.runner.busy = busy
    c.main.notifier.flush()
    assert [b["title"] for _, _, b in got] == ["Schedule missed: Nightly"]  # within SCHEDULE_QUIET: once
    c.main.notifier._told.clear()
    c.main.notifier.schedule_missed("job:nightly:0", "Nightly", "pipeline", "failed", "refused")
    c.main.notifier.flush()
    assert got[-1][2]["title"] == "Schedule failed to start: Nightly"


def test_locked_login(env):  # noqa: F811
    from proxer.auth import LoginLimiter

    lim = LoginLimiter(max_failures=3)
    assert [lim.release(lim.reserve("10.0.0.7"), False) for _ in range(3)] == [False, False, True]
    c = env
    secret(c)
    got = ntfy_sink(c)
    save(c, NTFY)
    for ip in ("10.0.0.7", "10.0.0.8"):
        c.main.notifier.login_locked(ip, 5, 900)
    c.main.notifier.flush()
    assert [b["title"] for _, _, b in got] == ["Login locked for 10.0.0.7"]


def test_git_mirror_failure_is_told_once(env, monkeypatch):  # noqa: F811
    from proxer.gitsync import GitSyncError

    c = env
    secret(c)
    got = ntfy_sink(c)
    save(c, NTFY)
    sync = c.main.gitsync
    monkeypatch.setattr(sync, "_remote", lambda: SimpleNamespace(url="git@git.lab:me/ws.git", branch="main"))
    works = [False]

    def push(*a, **kw):
        if not works[0]:
            raise GitSyncError("auth", "")

    monkeypatch.setattr(sync, "_push", push)

    def attempt():
        c.main.store._git("commit", "-q", "--allow-empty", "-m", "x")
        try:
            sync.sync(background=True)
        except GitSyncError:
            pass
        c.main.notifier.flush()
        return len(got)

    assert attempt() == 1 and got[0][2]["title"] == "Git mirror: push failed"
    assert attempt() == 1
    works[0] = True
    assert attempt() == 1
    works[0] = False
    assert attempt() == 2


def test_new_updates(env):  # noqa: F811
    c = env
    secret(c)
    got = ntfy_sink(c)
    save(c, {**NTFY, "events": ["updates"]})
    c.put("/api/vms/web01", json=WEB)
    n = c.main.notifier

    def check(*packages, error=None, images=()):
        got.clear()
        n.updates_checked([{"vm": "web01", "error": error, "packages": [
            {"name": p, "candidate": v, "security": p == "openssl"} for p, v in packages],
            "containers": [{"image": i, "status": "outdated"} for i in images]}])
        n.flush()
        return [b["message"] for _, _, b in got]

    assert check(("curl", "1"), ("openssl", "1")) == ["web01: 2 packages (1 security)"]
    assert check(("curl", "1"), ("openssl", "1")) == []
    assert check(error="no route") == [] and check(("curl", "1"), ("openssl", "1")) == []
    assert check(("curl", "2"), images=["nginx:latest"]) == ["web01: 1 package, 1 container image"]
    assert c.main.store.load_notify_state()["updates_known"] == {"web01": ["curl 2", "image nginx:latest"]}

    def versions(*tags, note=""):
        got.clear()
        n.updates_checked([{"vm": "web01", "error": None, "packages": [], "containers": [
            {"image": "a/b:1", "status": "current", "version_note": note, "newer": [{"tag": t} for t in tags]}]}])
        n.flush()
        return [b["message"] for _, _, b in got]

    assert versions("2") == ["web01: 1 container image"]
    # a registry that does not answer once is no reason to tell it again
    assert versions(note="registry did not answer in time") == [] and versions("2") == []
    assert versions("3") == ["web01: 1 container image"]


def test_failed_nightly_backup(env, monkeypatch, capsys):  # noqa: F811
    from proxer import cli, nasbackup, notifications

    c = env
    secret(c)
    save(c, {**NTFY, "events": ["backup_failed"]})
    sent = []
    monkeypatch.setattr(notifications, "send_ntfy", lambda ch, topic, token, msg, *a: sent.append((token, msg)))

    def full(*a, **kw):
        raise OSError(28, "No space left on device", "/var/lib/proxer/x")

    monkeypatch.setattr(nasbackup, "create_backup", full)
    assert cli._backup(None, 3) == 1
    token, msg = sent[0]
    assert token == TOKEN and msg.title == "Backup failed: Proxer itself"
    assert msg.lines[0] == "Reason: No space left on device" and len(sent) == 1


def test_a_message_waits_for_discords_rate_limit():
    from proxer.notify import send_discord

    url = "https://discord.com/api/webhooks/1/abc"
    answers = [httpx.Response(429, json={"message": "You are being rate limited.", "retry_after": 0.5}),
               httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(204)]
    naps: list[float] = []
    send_discord(url, {}, httpx.MockTransport(lambda r: answers.pop(0)), sleep=naps.append)
    assert not answers and naps == [0.6, 2.1]
    # it gives up in the end, and at once when Discord wants a long pause
    naps.clear()
    with pytest.raises(NotifyError, match=r"HTTP 429 \(too many messages\)"):
        send_discord(url, {}, httpx.MockTransport(lambda r: httpx.Response(429, json={"retry_after": 1})),
                     sleep=naps.append)
    assert len(naps) == 3
    naps.clear()
    with pytest.raises(NotifyError, match="429"):
        send_discord(url, {}, httpx.MockTransport(lambda r: httpx.Response(429, json={"retry_after": 900})),
                     sleep=naps.append)
    assert not naps
    with pytest.raises(NotifyError, match="the webhook was deleted"):
        send_discord(url, {}, httpx.MockTransport(lambda r: httpx.Response(404)))
