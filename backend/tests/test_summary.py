"""The daily summary (summary.py): the facts and their levels, the message, when it is sent, messages of agents."""
from __future__ import annotations

import json
import string
import time
from datetime import datetime

import httpx
import pytest
from pydantic import ValidationError
from test_api import env  # noqa: F401 - pytest fixture
from test_labmap import (
    lab,  # noqa: F401 - pytest fixture
    team,  # noqa: F401 - pytest fixture
)
from test_notifications import NTFY, TOKEN, channel, ntfy_sink, save, secret
from test_widgets import ran

from proxer import summary
from proxer.engine.space import DAY, SpaceState, days_left
from proxer.models import DailySummary
from proxer.summary import KINDS, LEVELS, TEXTS, DailySummaries, brief, message, title

GB = 10**9


def facts(c, **params) -> list[dict]:
    r = c.get("/api/summary", params=params)
    assert r.status_code == 200, r.text
    return r.json()["facts"]


def of(rows: list[dict], kind: str) -> list[tuple[str, str | None, str]]:
    return [(f["level"], f["machine"], f["text"]) for f in rows if f["kind"] == kind]


def report(*rows: tuple[str, str, str | None, str], language: str = "en") -> dict:
    found = [{"level": lv, "kind": k, "machine": m, "text": t, "href": "#/"} for lv, k, m, t in rows]
    counts = {lv: sum(f["level"] == lv for f in found) for lv in LEVELS}
    return {"version": 1, "language": language, "at": 0.0, "date": "2026-12-31", "counts": counts, "facts": found,
            "quiet": not counts["bad"] and not counts["soon"]}


# --- words --------------------------------------------------------------------------------------------
def test_both_languages_say_the_same():
    def holes(text: str) -> set:
        return {f for _, f, _, _ in string.Formatter().parse(text) if f}

    assert TEXTS["en"].keys() == TEXTS["de"].keys()
    for key, text in TEXTS["en"].items():
        assert holes(text) == holes(TEXTS["de"][key]), key
        if key.endswith("_1"):
            assert holes(text) == holes(TEXTS["en"][key[:-2]]) - {"n"}, key


# --- trends -------------------------------------------------------------------------------------------
def test_days_until_a_disk_is_full():
    now = 1_800_000_000.0

    def line(use, days=12, step=6.0, total=100 * GB):
        n = int(days * 24 / step)
        return [[now - (n - i) * step * 3600, use(i / n), total] for i in range(n + 1)]

    assert days_left(line(lambda x: (50 + 24 * x) * GB), now) == pytest.approx(13, abs=0.1)
    noisy = [[t, u + (i % 3) * GB / 5, c] for i, (t, u, c) in enumerate(line(lambda x: (50 + 24 * x) * GB))]
    assert days_left(noisy, now) == pytest.approx(13, abs=0.7)
    assert days_left(line(lambda x: 50 * GB), now) is None
    assert days_left(line(lambda x: (74 - 24 * x) * GB), now) is None
    for at in (0.1, 0.4, 0.5, 0.75, 0.95):  # one big download is no trend
        assert days_left(line(lambda x, at=at: (80 if x > at else 50) * GB), now) is None, at
    assert days_left(line(lambda x: (50 + 24 * min(x, 0.6)) * GB), now) is None  # it has stopped
    assert days_left(line(lambda x: (50 + 8 * x) * GB, days=4), now) is None  # too short to say
    assert days_left(line(lambda x: (50 + 24 * x) * GB), now + 4 * DAY) is None  # nobody looked for days
    grown = [[t, u, c if i > 5 else c / 2] for i, (t, u, c) in enumerate(line(lambda x: (50 + 24 * x) * GB))]
    assert days_left(grown, now) == pytest.approx(13, abs=0.1)  # only what was measured since the resize
    assert days_left(line(lambda x: (50 + 24 * x) * GB, days=9, step=24), now) is not None
    assert days_left([], now) is None


def test_the_history_follows_a_machine(tmp_path, monkeypatch):
    s, start = SpaceState(tmp_path / "space.json"), time.time() - 10 * DAY
    for i in range(0, 241, 2):  # every two hours: not every look is kept
        monkeypatch.setattr("proxer.engine.space.time.time", lambda i=i: start + i * 3600)
        used = (500 + i) * GB
        s.record("web", [{"name": "/", "type": "ext4", "size": 1000 * GB, "used": used, "free": 1000 * GB - used,
                          "percent": used // (10 * GB)}], None)
    kept = json.loads((tmp_path / "space-history.json").read_text())["machines"]["web"]["/"]
    assert 38 <= len(kept) <= 42
    assert s.trends()["web"]["/"] == pytest.approx(260 / 24, abs=0.2)
    s.record("web", [], "not reachable over SSH")
    assert "/" in s.trends()["web"]
    s.rename("web", "www")
    assert set(s.trends()) == {"www"}
    s.forget("www")
    assert s.trends() == {}


# --- the facts ----------------------------------------------------------------------------------------
def test_levels_of_updates_and_vulnerabilities(lab):  # noqa: F811
    store, now = lab.main.store, time.time()
    assert of(facts(lab), "unchecked")[0][2].startswith("Not checked: ")
    store.save_update("test01", {"vm": "test01", "checked": now, "summary": {"packages": 5, "security": 2},
                                 "containers": [
        {"image": "postgres:16.1", "newer": [{"tag": "16.4", "major": False}, {"tag": "17.0", "major": True}]}]})
    store.save_update("prod01", {"vm": "prod01", "checked": now - 9 * DAY, "summary": {"packages": 50}})
    store.save_vulns("test01", {"vm": "test01", "checked": now, "findings": [
        {"id": "a", "severity": "critical", "fix": "fixable"}, {"id": "b", "severity": "critical", "fix": "none"},
        {"id": "c", "severity": "high", "fix": "fixable"}, {"id": "d", "severity": "high", "fix": "image-update"},
        {"id": "e", "severity": "low", "fix": "fixable"}]})
    got = facts(lab)
    assert of(got, "vulnerability") == [("bad", "test01", "test01: 1 critical vulnerability with a fix."),
                                        ("soon", "test01", "test01: 2 vulnerabilities of high severity with a fix.")]
    # what is older than a week is not told any more
    assert of(got, "update") == [("soon", "test01", "test01: 2 security updates."),
                                 ("info", "test01", "test01: 4 updates.")]
    assert of(got, "version") == [("info", "test01", "test01: new major version 17.0 of postgres, read its release "
                                                     "notes before you update.")]
    assert "updates" not in of(got, "unchecked")[0][2]
    order = [(LEVELS.index(f["level"]), KINDS.index(f["kind"])) for f in got]
    assert order == sorted(order) and all(f["href"].startswith("#/") for f in got)
    assert of(facts(lab, language="de"), "update")[0][2] == "test01: 2 Sicherheitsupdates."


def test_many_machines_share_a_line(lab):  # noqa: F811
    c = summary.Collector(lab.main.store, lab.main.engine, lab.main.status.cluster(lab.main.store.load_settings()), [],
                          list, lambda: None)
    c.each("soon", "update", "security", dict.fromkeys("edcba", 2), "#/updates")
    c.each("bad", "machine", "access", dict.fromkeys("abcd"), "#/machines")
    assert [(f["machine"], f["text"]) for f in c.facts] == [
        (None, "10 security updates on 5 machines: a, b, c, d, e."),
        (None, "Proxer cannot log in to 4 machines: a, b, c, d.")]


def test_a_restart_says_what_it_is_for(lab):  # noqa: F811
    def rows():
        return [{"name": "a", "state": "changes", "restart": {"reason": "x", "updates": "x"}},
                {"name": "b", "state": "restart", "restart": {"reason": "cores", "updates": None}},
                {"name": "c", "state": "ready", "restart": None}]

    c = summary.Collector(lab.main.store, lab.main.engine, lab.main.status.cluster(lab.main.store.load_settings()), [],
                          rows, lambda: None)
    assert of(c.report()["facts"], "restart") == [("soon", "a", "a needs a restart after an update."),
                                                  ("soon", "b", "b needs a restart to take over a change.")]


def test_runs_drift_and_a_newer_release(lab, monkeypatch):  # noqa: F811
    ran(lab, "a", "failed", action="upgrade")
    ran(lab, "b", "failed", action="space-check", target=None)  # the disks say it themselves
    ran(lab, "c", "failed", ago=3 * DAY, action="power")
    ran(lab, "d", "failed", action="pipeline", target="nightly")
    job = lab.main.runner.jobs["d"]
    job.job_def, job.pipeline = "nightly", {"stages": [{"name": "s", "steps": [
        {"name": "x", "action": "vm-backup", "status": "failed",
         "host_status": {"test01": "failed", "prod01": "ok"}}]}]}
    lab.main.store.save_drift({"checked": time.time(), "items": [
        {"vm": "test01", "kind": "cores"}, {"vm": "test01", "kind": "memory"},
        {"vm": "prod01", "kind": "unreachable"}]})
    monkeypatch.setattr(lab.main.release_watch, "newer", lambda: "9.9.9")
    got = facts(lab)
    assert of(got, "job") == [("bad", None, "The run “upgrade test01” failed.")]
    assert ("bad", "test01", "The backup “Nightly” failed for test01.") in of(got, "backup")
    assert of(got, "drift") == [("soon", "test01", "test01: 2 differences from the workspace.")]
    assert of(got, "release") == [("info", None, "A new release of Proxer is available: 9.9.9.")]


def test_disks(lab):  # noqa: F811
    space, now = lab.main.engine.space_state, time.time()
    disk = {"name": "/", "type": "ext4", "size": 100 * GB, "used": 91 * GB, "free": 9 * GB, "percent": 91}
    space.record("test01", [disk], None)
    slow = {**disk, "used": 60 * GB, "free": 40 * GB, "percent": 60}
    space.record("prod01", [slow], None)
    points = [[now - (40 - i) * 6 * 3600, (40 + i / 2) * GB, 100 * GB] for i in range(41)]
    space.history.write_text(json.dumps({"machines": {"prod01": {"/": points}}, "storages": {}}))
    got = of(facts(lab, language="de"), "disk")
    assert got[0] == ("bad", "test01", "test01: Disk / ist zu 91 % voll, noch 9,0 GB frei.")
    assert got[1] == ("soon", "prod01", "prod01: Disk / ist in etwa 20 Tagen voll, jetzt 60 %.")
    space.record("test01", [], "not reachable over SSH")
    assert ("info", "test01", "test01: how full the disks are could not be read.") in of(facts(lab), "disk")


def test_proxmox_away_and_a_part_that_breaks(lab, monkeypatch):  # noqa: F811
    monkeypatch.setattr(lab.main.store, "load_drift", lambda: 1 / 0)
    got = facts(lab)
    assert "drift" in of(got, "unchecked")[0][2]
    monkeypatch.setattr(lab.main.status, "cluster", lambda s: _away())
    got = facts(lab)
    assert got[0]["kind"] == "proxmox" and got[0]["level"] == "bad" and "backups" in of(got, "unchecked")[0][2]


def _away():
    from proxer.proxmox import ClusterView
    return ClusterView(False, "no answer")


# --- what is made of them ------------------------------------------------------------------------------
def test_the_message_and_the_short_form():
    calm = report(("info", "update", "a", "a: 1 Update."), language="de")
    assert title(calm) == "Tägliche Zusammenfassung: alles ruhig" and calm["quiet"]
    assert message(calm).level == "info" and message(report()).lines == ["Nothing to report."]
    full = report(*[("bad", "job", None, f"job {i}") for i in range(3)], *[("soon", "update", "b", "b")] * 40)
    m = message(full, "Hello.")
    assert title(full) == "Daily summary: 3 urgent, 40 soon" and m.level == "bad"
    assert m.lines[:2] == ["Hello.", "🔴 job 0"] and m.lines[-1] == "+18 more" and len(m.body().encode()) < 3500
    short = brief(full)
    assert len(short["facts"]) == 10 and short["more"] == 33 and set(short["facts"][0]) == {
        "level", "kind", "machine", "text"}


# --- once a day ---------------------------------------------------------------------------------------
def test_when_it_is_sent(lab):  # noqa: F811
    c, sink = lab, ntfy_sink(lab)
    secret(c)
    clock = [datetime(2026, 12, 31, 12, 0)]
    d = DailySummaries(c.main.store, c.main.notifier, lambda lang: report(language=lang), clock=lambda: clock[0])

    def at(day: int, hour: int, minute: int = 0) -> int:
        clock[0] = datetime(2027, 1, day, hour, minute)
        d.tick(wait=True)
        assert c.main.notifier.flush()
        return len(sink)

    save(c, {**NTFY, "events": ["summary"]})
    assert at(1, 8) == 0 and d.next() is None  # off
    save(c, {**NTFY, "events": ["summary"]}, summary={"enabled": True, "time": "07:30", "language": "de"})
    assert at(1, 9) == 0  # switched on after the time of today
    assert d.next() == datetime(2027, 1, 2, 7, 30).timestamp()
    assert at(2, 7, 29) == 0 and at(2, 7, 30) == 1 and at(2, 7, 31) == 1
    assert sink[0][2]["title"] == "Tägliche Zusammenfassung: alles ruhig"
    assert at(3, 9) == 2  # Proxer was off at 07:30
    assert at(4, 20) == 2  # for too long
    save(c, {**NTFY, "events": ["summary"]}, summary={"enabled": True, "time": "22:00"})
    assert at(4, 21) == 2 and at(4, 22) == 3
    assert at(5, 1) == 3  # the one of yesterday evening is out
    assert at(6, 0, 30) == 4 and at(6, 1) == 4  # Proxer was off around midnight
    assert at(6, 22) == 5
    clock[0] = datetime(2027, 1, 4, 20)
    d._note(day="2027-01-04")
    del sink[2:]
    save(c, {**NTFY, "events": ["summary"]}, summary={"enabled": True, "time": "07:30", "only_problems": True})
    assert at(5, 8) == 2
    d.build = lambda lang: report(("soon", "drift", "a", "a"))
    assert at(6, 8) == 3 and at(7, 7) == 3
    d.build = lambda lang: 1 / 0
    assert at(7, 8) == 3 and at(7, 9) == 3


def test_settings_of_the_summary():
    assert DailySummary(time=750).time == "12:30" and DailySummary().enabled is False
    for bad in ({"time": "24:00"}, {"time": "7:30"}, {"time": "07:30\n"}, {"language": "fr"}, {"time": True}, {"x": 1}):
        with pytest.raises(ValidationError):
            DailySummary(**bad)


def test_an_older_client_keeps_the_summary(env):  # noqa: F811
    save(env, summary={"enabled": True, "time": "06:00"})
    old = {k: v for k, v in env.get("/api/settings").json().items() if k != "summary"}
    assert env.put("/api/settings", json=old).json()["summary"]["time"] == "06:00"


# --- the routes ---------------------------------------------------------------------------------------
def test_send_now_and_messages_of_an_agent(env):  # noqa: F811
    c, sink = env, ntfy_sink(env)
    secret(c)
    body = {"title": "Updates", "text": "First the database.\n\nThen the rest.", "level": "warn"}
    assert c.post("/api/summary/send").status_code == 409 and c.post("/api/messages", json=body).status_code == 409
    save(c, {**NTFY, "events": ["summary", "message"]})
    assert c.post("/api/summary/send").json() == {"channels": ["phone"]}
    assert c.get("/api/summary").json()["last"]["channels"] == ["phone"]
    assert c.post("/api/messages", json=body).json() == {"channels": ["phone"]}
    assert c.main.notifier.flush()
    assert sink[1][2]["title"] == "Updates"
    assert sink[1][2]["message"].startswith("First the database.\nThen the rest.\n–")
    r = c.post("/api/messages", json={**body, "text": f"the token is {TOKEN}"})
    assert r.status_code == 422 and TOKEN not in r.text
    assert c.post("/api/messages", json={**body, "text": "x" * 3001}).status_code == 422
    codes = [c.post("/api/messages", json=body).status_code for _ in range(summary.MESSAGES_PER_HOUR)]
    assert codes[:-1] == [200] * (len(codes) - 1) and codes[-1] == 429


def test_who_may(env):  # noqa: F811
    c = env
    save(c, {**NTFY, "secret": None, "events": ["summary", "message"]})
    ntfy_sink(c)

    def token(scope):
        return {"Authorization": "Bearer " + c.post("/api/tokens", json={
            "name": scope, "scope": scope}).json()["token"]}

    read, write = token("read"), token("write")
    c.cookies.clear()
    body = {"title": "a", "text": "b"}
    assert c.get("/api/summary", headers=read).status_code == 200
    assert c.post("/api/messages", json=body, headers=read).status_code == 403
    assert c.post("/api/messages", json=body, headers=write).status_code == 200
    assert c.post("/api/summary/send", headers=write).status_code == 403
    assert c.post("/api/notifications/telegram/chats", json={"secret": "x"}, headers=write).status_code == 403


# --- Telegram -----------------------------------------------------------------------------------------
BOT = "123456789:AAFakeFakeFakeFakeFakeFakeFakeFakeFake"
TG = {"type": "telegram", "name": "tg", "secret": "telegram/bot", "chat_id": "-1001234567890"}


def telegram(c, *answers):
    got, left = [], list(answers)

    def handler(req):
        got.append((str(req.url), json.loads(req.content)))
        status, body = left.pop(0) if left else (200, {"ok": True, "result": {}})
        return httpx.Response(status, json=body)

    c.main.notifier.telegram_transport = httpx.MockTransport(handler)
    return got


def test_telegram_channel():
    assert channel(**TG).chat_id == "-1001234567890" and channel(**{**TG, "chat_id": 42}).chat_id == "42"
    assert channel(**{**TG, "chat_id": "@my_channel"}).chat_id == "@my_channel"
    for bad in ("", "me", "https://t.me/x", "1 2", None):
        with pytest.raises(ValidationError):
            channel(**{**TG, "chat_id": bad})


def test_telegram_messages(env):  # noqa: F811
    c = env
    got = telegram(c)
    assert c.post("/api/notifications/test", json={"channel": TG}).status_code == 404
    secret(c, "telegram/bot", BOT)
    assert c.post("/api/notifications/test", json={"channel": TG}).json() == {"ok": True}
    url, body = got[0]
    assert url == f"https://api.telegram.org/bot{BOT}/sendMessage"
    assert body["chat_id"] == TG["chat_id"] and body["parse_mode"] == "HTML"
    assert body["text"] == "<b>Proxer test notification</b>\nThe channel tg works."
    save(c, {**TG, "events": ["message"]}, public_url="https://proxer.lab")
    assert c.post("/api/messages", json={"title": "a <b> & c", "text": "x < y"}).status_code == 200
    assert c.main.notifier.flush()
    assert got[1][1]["text"].startswith("<b>a &lt;b&gt; &amp; c</b>\nx &lt; y\n")
    assert got[1][1]["text"].endswith('<a href="https://proxer.lab/#/">Proxer</a>')


def test_telegram_errors_never_name_the_token(env, monkeypatch, caplog):  # noqa: F811
    c = env
    secret(c, "telegram/bot", BOT)
    monkeypatch.setattr("proxer.notifications.time.sleep", lambda s: None)
    for status, word in ((400, "chat ID"), (401, "revoked"), (403, "blocked"), (500, "HTTP 500")):
        telegram(c, (status, {"ok": False, "description": "the server's own words"}))
        r = c.post("/api/notifications/test", json={"channel": TG})
        assert r.status_code == 502 and word in r.text and BOT not in r.text and "own words" not in r.text
    secret(c, "telegram/odd", "not a token")
    got = telegram(c)
    r = c.post("/api/notifications/test", json={"channel": {**TG, "secret": "telegram/odd"}})
    assert r.status_code == 502 and got == []
    assert BOT not in caplog.text


def test_telegram_waits_once_when_told_to(env):  # noqa: F811
    from proxer.notifications import _telegram

    busy = (429, {"ok": False, "parameters": {"retry_after": 3}})
    got, slept = telegram(env, busy), []
    _telegram(BOT, "sendMessage", {}, env.main.notifier.telegram_transport, slept.append)
    assert len(got) == 2 and slept == [pytest.approx(3.1)]


def test_the_chats_of_a_bot(env):  # noqa: F811
    c = env
    secret(c, "telegram/bot", BOT)
    telegram(c, (200, {"ok": True, "result": [
        {"update_id": 1, "message": {"text": "hi", "chat": {"id": 42, "type": "private", "first_name": "Kim"}}},
        {"update_id": 2, "my_chat_member": {"chat": {"id": -100123, "type": "supergroup", "title": "Home\nlab"}}},
        {"update_id": 3, "message": {"text": "again", "chat": {"id": 42, "type": "private", "first_name": "Kim"}}}]}))
    r = c.post("/api/notifications/telegram/chats", json={"secret": "telegram/bot"})
    assert r.json() == {"chats": [{"id": "42", "name": "Kim", "type": "private"},
                                  {"id": "-100123", "name": "Home lab", "type": "supergroup"}]}
    telegram(c, (409, {"ok": False}))
    assert c.post("/api/notifications/telegram/chats", json={"secret": "telegram/bot"}).status_code == 502
    assert c.post("/api/notifications/telegram/chats", json={"secret": "../x"}).status_code == 422
