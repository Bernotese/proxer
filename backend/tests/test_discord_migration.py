"""One way to Discord: the webhook of a job (``notify.discord``) and the one for new vulnerabilities (``alerts``)
become notification channels at a start (Store.migrate_discord), and are read until then."""
from __future__ import annotations

import json
import queue
import subprocess

import httpx
import pytest
import yaml
from test_api import env  # noqa: F401 - pytest fixture
from test_pipelines import HOOK, jobdef, start
from test_security import _login

from proxer.models import Settings
from proxer.store import Store
from proxer.vault import Vault

FAILING = [{"name": "one", "steps": [{"name": "g", "action": "configure", "hosts": {"names": ["ghost"]}}]}]
QUIET = [{"name": "one", "steps": [{"name": "p", "action": "plan"}]}]
FINDING = {"id": "CVE-1", "cve": "CVE-1", "package": "openssl", "severity": "critical", "fix": "fixable"}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "ws", Vault(tmp_path / "ws" / ".proxer" / "vault.enc", tmp_path / "vault.key"))
    s.init()
    return s


def settings(store, **kw):
    p = store.root / "proxer.yaml"
    p.write_text(yaml.safe_dump({**yaml.safe_load(p.read_text()), **kw}))


def job(store, job_id, **notify):
    (store.jobs_dir / f"{job_id}.yaml").write_text(yaml.safe_dump(
        {"id": job_id, "stages": QUIET, "triggers": {"api": True}, "notify": notify}))


def discord(name, secret="discord/ops", events=(), mention=None):
    return {"type": "discord", "name": name, "secret": secret, "events": [*events], "mention": mention}


def channels(store):
    return [(c.name, c.secret, c.mention, c.events) for c in store.load_settings().notifications]


def told(store, job_id):
    n = store.get_jobdef(job_id).notify
    assert n.discord is None
    return [(c.channel, c.on) for c in n.channels]


def commits(store):
    return subprocess.run(["git", "log", "--format=%s"], cwd=store.root, capture_output=True, text=True,
                          check=True).stdout.splitlines()


# --- the migration ------------------------------------------------------------------------------------
def test_jobs_with_the_same_webhook_and_mention_share_a_channel(store):
    job(store, "a", discord={"webhook_secret": "discord/ops", "on": ["success"], "mention": "@here"})
    job(store, "b", discord={"webhook_secret": "discord/ops", "mention": "@here"})
    job(store, "c", discord={"webhook_secret": "discord/ops", "on": ["always"]})
    job(store, "d", channels=[])
    assert store.migrate_discord() == ["a", "b", "c"]
    # no events: a channel of a job hears of nothing but the jobs that name it
    assert channels(store) == [("discord-ops", "discord/ops", "@here", []), ("discord-ops-2", "discord/ops", None, [])]
    assert told(store, "a") == [("discord-ops", ["success"])]
    assert told(store, "b") == [("discord-ops", ["failure"])]
    assert told(store, "c") == [("discord-ops-2", ["always"])]
    assert store.get_jobdef("a").triggers.api
    assert commits(store)[0] == "proxer: Discord webhooks as notification channels (a, b, c)"
    assert not subprocess.run(["git", "status", "--porcelain"], cwd=store.root, capture_output=True, text=True,
                              check=True).stdout


def test_a_second_start_changes_nothing(store):
    job(store, "a", discord={"webhook_secret": "discord/ops"})
    settings(store, alerts={"discord_webhook_secret": "discord/ops", "min_severity": "medium"})
    store.init()
    before, log = (store.root / "proxer.yaml").read_text(), commits(store)
    assert channels(store) == [("discord-ops", "discord/ops", None, ["vulns"])]
    store.init()
    assert store.migrate_discord() == [] and commits(store) == log
    assert (store.root / "proxer.yaml").read_text() == before


def test_alert_becomes_a_channel_for_vulnerabilities_only(store):
    settings(store, alerts={"discord_webhook_secret": "discord/sec", "mention": "<@&1234567>", "min_severity": "low"})
    store.migrate_discord()
    assert channels(store) == [("discord-sec", "discord/sec", "<@&1234567>", ["vulns"])]
    a = store.load_settings().alerts
    assert (a.discord_webhook_secret, a.mention, a.min_severity) == (None, None, "low")


def test_an_existing_channel_is_used(store):
    settings(store, notifications=[discord("ops", events=["run_failed"])],
             alerts={"discord_webhook_secret": "discord/ops"})
    job(store, "a", discord={"webhook_secret": "discord/ops", "on": ["success"]},
        channels=[{"channel": "ops", "on": ["failure"]}])
    store.migrate_discord()
    assert channels(store) == [("ops", "discord/ops", None, ["run_failed", "vulns"])]
    assert told(store, "a") == [("ops", ["always"])]


def test_another_secret_with_the_same_url_keeps_its_own_channel(store):
    """Whoever may change one entry must not get to say where the messages of the other one go."""
    store.vault.put("discord/ops", HOOK, "url", "", "t")
    store.vault.put("discord/copy", HOOK, "url", "", "t")
    settings(store, notifications=[discord("ops", events=["vulns", "run_failed"])],
             alerts={"discord_webhook_secret": "discord/copy"})
    job(store, "a", discord={"webhook_secret": "discord/copy"})
    store.migrate_discord()
    # and the other channel keeps its events: it is another webhook as soon as one of the two changes
    assert channels(store) == [("ops", "discord/ops", None, ["vulns", "run_failed"]),
                               ("discord-copy", "discord/copy", None, ["vulns"])]
    assert told(store, "a") == [("discord-copy", ["failure"])]
    assert HOOK not in subprocess.run(["git", "log", "-p"], cwd=store.root, capture_output=True, text=True,
                                      check=True).stdout


def test_other_channels_with_the_secret_keep_the_results_the_webhook_had_not(store):
    settings(store, notifications=[discord("all", mention="@everyone"), discord("here", mention="@here"),
                                   discord("fail", mention="<@1234567>")],
             alerts={"min_severity": "high"})
    job(store, "a", discord={"webhook_secret": "discord/ops", "mention": "@here"},
        channels=[{"channel": "all", "on": ["always"]}, {"channel": "here", "on": ["success"]},
                  {"channel": "fail", "on": ["failure"]}])
    store.migrate_discord()
    assert told(store, "a") == [("here", ["always"]), ("all", ["success"])]


def test_a_job_that_cannot_move_leaves_no_channel_behind(store):
    settings(store, notifications=[discord(f"c{n}", f"discord/{n}") for n in range(19)])
    job(store, "a", discord={"webhook_secret": "discord/ops"},
        channels=[{"channel": f"c{n}"} for n in range(19)] + [{"channel": "gone"}])
    job(store, "b", discord={"webhook_secret": "discord/new"})
    assert store.migrate_discord() == ["b"]
    assert channels(store)[19:] == [("discord-new", "discord/new", None, [])]
    assert store.get_jobdef("a").notify.discord


def test_broken_files_stay_as_they_are(store):
    bad = {"x": "{ not yaml", "y": "- a list", "z": "id: z\nnotify: text\n",
           "w": yaml.safe_dump({"id": "w", "stages": QUIET, "notify": {"discord": {"webhook_secret": "../x"}}})}
    for k, v in bad.items():
        (store.jobs_dir / f"{k}.yaml").write_text(v)
    job(store, "a", discord={"webhook_secret": "discord/ops"})
    assert store.migrate_discord() == ["a"]
    assert {k: (store.jobs_dir / f"{k}.yaml").read_text() for k in bad} == bad

    job(store, "b", discord={"webhook_secret": "discord/ops"})
    (store.root / "proxer.yaml").write_text("notifications: [{type: nope}]\n")
    assert store.migrate_discord() == [] and store.get_jobdef("b").notify.discord
    assert (store.root / "proxer.yaml").read_text() == "notifications: [{type: nope}]\n"


def test_no_room_for_another_channel(store, caplog):
    settings(store, notifications=[discord(f"c{n}", f"discord/{n}") for n in range(20)],
             alerts={"discord_webhook_secret": "discord/ops"})
    job(store, "a", discord={"webhook_secret": "discord/ops"})
    job(store, "b", discord={"webhook_secret": "discord/3"})
    log = len(commits(store))
    assert store.migrate_discord() == ["b"]
    assert told(store, "b") == [("c3", ["failure"])]
    assert store.get_jobdef("a").notify.discord and store.load_settings().alerts.discord_webhook_secret
    assert "alerts, a not moved" in caplog.text
    assert store.migrate_discord() == [] and len(commits(store)) == log + 1
    # without an alert, a job that has to wait changes nothing either
    settings(store, alerts={"min_severity": "high"})
    text = (store.root / "proxer.yaml").read_text()
    assert store.migrate_discord() == [] and (store.root / "proxer.yaml").read_text() == text
    assert len(commits(store)) == log + 1


# --- what is sent: before the migration and after it, each message once -------------------------------
@pytest.fixture
def sink(env):  # noqa: F811
    c = env
    sent = []

    def handler(req):
        body = json.loads(req.content)
        sent.append((str(req.url)[-1], body["embeds"][0]["title"], body.get("content")))
        return httpx.Response(204)

    c.main.DISCORD_TRANSPORT = httpx.MockTransport(handler)
    for name, end in (("discord/ops", "1"), ("discord/copy", "1"), ("discord/other", "2")):
        c.post("/api/discord/webhooks", json={"name": name, "url": HOOK + end})
    c.put("/api/vms/ghost", json={"name": "ghost", "modules": [{"id": "timezone"}]})

    def take():
        assert c.main.notifier.flush()
        out = sorted(sent, key=str)
        sent.clear()
        return out

    c.take = take
    return c


def put(c, *chans, **kw):
    r = c.put("/api/settings", json={**c.get("/api/settings").json(), "notifications": [*chans], **kw})
    assert r.status_code == 200, r.text


def run_of(c, stages, notify, job_id="nightly"):
    r = c.put(f"/api/job-defs/{job_id}", json=jobdef(id=job_id, stages=stages, notify=notify))
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("migrated", [False, True])
@pytest.mark.parametrize(("on", "failing", "expected"), [
    (["failure"], True, True), (["failure"], False, False), (["success"], True, False), (["success"], False, True),
    (["always"], True, True), (["always"], False, True)])
def test_the_webhook_of_a_job(sink, migrated, on, failing, expected):
    c = sink
    # another job on nothing: its runs stay silent, the channel is only for the job that names it
    run_of(c, FAILING, {}, "other")
    run_of(c, FAILING if failing else QUIET, {"discord": {"webhook_secret": "discord/ops", "on": on,
                                                         "mention": "@here"}})
    if migrated:
        assert c.main.store.migrate_discord() == ["nightly"]
    word = "failed" if failing else "succeeded"
    start(c)
    assert c.take() == ([("1", f"Run {word}: Nightly", "@here")] if expected else [])
    start(c, "other")
    assert c.take() == []


@pytest.mark.parametrize("migrated", [False, True])
@pytest.mark.parametrize("mention", [None, "@here"])
def test_a_channel_on_the_same_webhook_says_nothing_more(sink, migrated, mention):
    c = sink
    put(c, {**discord("same", "discord/copy"), "events": ["run_failed"]},
        {**discord("other", "discord/other"), "events": ["run_failed"]})
    run_of(c, FAILING, {"discord": {"webhook_secret": "discord/ops", "mention": mention}})
    if migrated:
        c.main.store.migrate_discord()
    start(c)
    assert c.take() == [("1", "Run failed: Nightly", mention), ("2", "Run failed: Nightly", None)]


@pytest.mark.parametrize("migrated", [False, True])
def test_the_webhook_for_vulnerabilities(sink, migrated):
    c = sink
    put(c, {**discord("same", "discord/ops"), "events": ["vulns", "run_failed"]},
        alerts={"discord_webhook_secret": "discord/ops", "mention": "@here", "min_severity": "high"})
    if migrated:
        c.main.store.migrate_discord()
    assert c.main.notifier.new_findings({"web01": [{**FINDING, "severity": "medium"}]}) is None
    c.main.notifier.new_findings({"web01": [FINDING]})
    assert c.take() == [("1", "1 new known vulnerability on 1 machine", "@here")]
    # and nothing else: a failed run reaches the other channel only
    run_of(c, FAILING, {})
    start(c)
    assert c.take() == [("1", "Run failed: Nightly", None)]


def test_two_channels_a_job_names_both_get_their_message(sink):
    c = sink
    put(c, discord("a", mention="@here"), discord("b", mention="@everyone"),
        {**discord("c"), "events": ["run_failed"]})
    run_of(c, FAILING, {"channels": [{"channel": "a"}, {"channel": "b"}]})
    start(c)
    assert c.take() == [("1", "Run failed: Nightly", "@everyone"), ("1", "Run failed: Nightly", "@here")]


def test_a_dropped_message_is_not_called_sent(sink, monkeypatch):
    c = sink
    put(c, {**discord("ops"), "events": ["vulns"]})
    n = c.main.notifier
    monkeypatch.setattr(n, "_queue", queue.Queue(maxsize=1))
    n._queue.put_nowait(None)
    assert n.new_findings({"web01": [FINDING]}) is None
    assert n.last["ops"]["ok"] is False and "waiting" in n.last["ops"]["error"]


def test_a_migrated_channel_cannot_lose_its_job_silently(sink):
    c = sink
    run_of(c, QUIET, {"discord": {"webhook_secret": "discord/ops", "on": ["always"]}})
    c.main.store.migrate_discord()
    s = c.get("/api/settings").json()
    r = c.put("/api/settings", json={**s, "notifications": [{**s["notifications"][0], "name": "renamed"}]})
    assert r.status_code == 422 and "nightly" in r.text
    # the job goes: the channel is still there and tells nobody about other jobs
    assert c.delete("/api/job-defs/nightly").status_code == 200
    run_of(c, FAILING, {}, "other")
    start(c, "other")
    assert c.take() == [] and c.get("/api/settings").json()["notifications"][0]["events"] == []


def test_the_channel_of_a_job_is_not_open_to_everybody(sink):
    """Before, a job took read access to the webhook's secret; its channel (no events) still does."""
    c = sink
    run_of(c, QUIET, {"discord": {"webhook_secret": "discord/ops", "on": ["always"]}})
    c.main.store.migrate_discord()
    s = c.get("/api/settings").json()
    put(c, *s["notifications"], {**discord("all"), "events": ["run_failed"]})
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    with _login(c, "olga", "olga-password") as olga:
        r = olga.put("/api/job-defs/mine", json=jobdef(id="mine", notify={"channels": [{"channel": "discord-ops"}]}))
        assert r.status_code == 403 and "discord/ops" in r.text
        for body in (jobdef(id="mine", notify={"channels": [{"channel": "all"}]}),
                     {**c.get("/api/job-defs/nightly").json()["job"], "description": "changed"}):
            r = olga.put(f"/api/job-defs/{body['id']}", json=body)  # what the job had stays
            assert r.status_code == 200, r.text


def test_old_fields_are_marked_in_the_schema():
    alerts = Settings.model_json_schema()["$defs"]["Alerts"]["properties"]
    assert alerts["discord_webhook_secret"]["deprecated"] and "deprecated" not in alerts["min_severity"]
