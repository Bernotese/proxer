"""Up to 0.23 a Discord webhook could be named outside of the channels: ``notify.discord`` of a job and
``alerts.discord_webhook_secret``. A workspace that still has them must load (workspace020/ was written by
Proxer 0.20.0), nothing is sent there, the log says so, and the API refuses them. Below that: what the channels send."""
from __future__ import annotations

import json
import queue
import shutil
from pathlib import Path

import httpx
import pytest
import yaml
from test_api import env  # noqa: F401 - pytest fixture
from test_pipelines import HOOK, jobdef, start
from test_security import _login

from proxer.models import JobDef, Settings
from proxer.store import Store
from proxer.vault import Vault

FIXTURE = Path(__file__).parent / "workspace020"
FAILING = [{"name": "one", "steps": [{"name": "g", "action": "configure", "hosts": {"names": ["ghost"]}}]}]
QUIET = [{"name": "one", "steps": [{"name": "p", "action": "plan"}]}]
FINDING = {"id": "CVE-1", "cve": "CVE-1", "package": "openssl", "severity": "critical", "fix": "fixable"}


def discord(name, secret="discord/ops", events=(), mention=None):
    return {"type": "discord", "name": name, "secret": secret, "events": [*events], "mention": mention}


# --- a workspace of 0.20.0 ------------------------------------------------------------------------------
@pytest.fixture
def old(tmp_path):
    root = tmp_path / "ws"
    shutil.copytree(FIXTURE, root)
    return Store(root, Vault(root / ".proxer" / "vault.enc", tmp_path / "vault.key"))


def edit(p, change):
    data = yaml.safe_load(p.read_text())
    change(data)
    p.write_text(yaml.safe_dump(data))


def warnings(caplog):
    return [r.getMessage() for r in caplog.records if "no longer used" in r.getMessage()]


def test_a_workspace_of_0_20_loads_and_the_log_names_what_is_not_read(old, caplog):
    old.vault.put("discord/ops", HOOK, "url", "", "t")
    files = {f: (old.root / f).read_text() for f in ("proxer.yaml", "jobs/nightly.yaml")}
    old.init()
    s, jd = old.load_settings(), old.get_jobdef("nightly")
    assert (s.alerts.min_severity, s.drift_interval_min, s.notifications) == ("low", 15, [])
    assert jd.name == "Nightly" and jd.triggers.schedules == ["0 3 * * *"] and jd.notify.channels == []
    assert {j.id for j in old.list_jobdefs()} == {"nightly", "quiet"} and not old.broken_jobdefs()
    said = warnings(caplog)
    assert [w.split(" is no longer")[0] for w in said] == [
        "proxer.yaml: alerts.discord_webhook_secret", "proxer.yaml: alerts.mention",
        "jobs/nightly.yaml: notify.discord"]
    assert all("Notifications" in w for w in said)
    assert "discord/ops" not in caplog.text and HOOK not in caplog.text and "@here" not in caplog.text
    # the files keep the values for whoever looks them up, and so does the secret store
    assert {f: (old.root / f).read_text() for f in files} == files
    assert old.vault.get("discord/ops") == HOOK
    caplog.clear()
    old.init()
    assert warnings(caplog) == said  # at every start, until the fields are gone
    old.save_settings(s)
    old.save_jobdef(jd)
    caplog.clear()
    old.init()
    assert warnings(caplog) == []


@pytest.mark.parametrize("value", [None, "", {}, "absent"])
def test_empty_old_fields_load_without_a_word(old, caplog, value):
    def settings(d):
        d["alerts"] = {"min_severity": "low"} if value == "absent" else \
            {"discord_webhook_secret": value, "mention": value, "min_severity": "low"}

    edit(old.root / "proxer.yaml", settings)
    edit(old.jobs_dir / "nightly.yaml", lambda d: d.update(notify={} if value == "absent" else {"discord": value}))
    old.init()
    assert old.load_settings().alerts.min_severity == "low" and old.get_jobdef("nightly").enabled
    assert warnings(caplog) == []


def test_values_that_were_never_valid_do_not_stop_the_start(old, caplog):
    edit(old.root / "proxer.yaml", lambda d: d["alerts"].update(discord_webhook_secret=["../x"], mention="<script>"))
    edit(old.jobs_dir / "nightly.yaml", lambda d: d.update(notify={"discord": "text"}))
    (old.jobs_dir / "broken.yaml").write_text("{ not yaml")
    (old.jobs_dir / "text.yaml").write_text("id: text\nnotify: text\n")
    old.init()
    assert old.load_settings() and old.get_jobdef("nightly") and len(warnings(caplog)) == 3
    assert set(old.broken_jobdefs()) == {"jobs/broken.yaml", "jobs/text.yaml"}


def test_a_broken_proxer_yaml_is_left_to_whoever_reads_it(old, caplog):
    (old.root / "proxer.yaml").write_text("{ not yaml")
    old.warn_old_discord()
    assert len(warnings(caplog)) == 1  # the job's


# --- the API ----------------------------------------------------------------------------------------------
def test_the_api_refuses_a_value_in_the_old_fields(env):  # noqa: F811
    c = env
    before = c.get("/api/settings").json()
    assert set(before["alerts"]) == {"min_severity"}
    for alerts in ({"discord_webhook_secret": "discord/ops"}, {"mention": "@here"}):
        r = c.put("/api/settings", json={**before, "alerts": {**alerts, "min_severity": "low"}})
        assert r.status_code == 422 and f"alerts.{[*alerts][0]} is no longer used" in r.json()["detail"], r.text
        assert "discord/ops" not in r.text
    assert c.get("/api/settings").json() == before
    r = c.put("/api/job-defs/nightly", json=jobdef(notify={"discord": {"webhook_secret": "discord/ops"}}))
    assert r.status_code == 422 and "notify.channels" in r.json()["detail"] and "discord/ops" not in r.text
    assert c.get("/api/job-defs/nightly").status_code == 404
    # a client that sends the whole object back as an older version gave it, with nothing in the fields
    empty = {"discord_webhook_secret": None, "mention": None, "min_severity": "low"}
    assert c.put("/api/settings", json={**before, "alerts": empty}).status_code == 200
    assert c.get("/api/settings").json()["alerts"] == {"min_severity": "low"}
    r = c.put("/api/job-defs/nightly", json=jobdef(notify={"discord": None, "channels": []}))
    assert r.status_code == 200 and r.json()["job"]["notify"] == {"channels": []}
    # not JSON, not an object: the answer of before
    for body in ("{ no", "[]", '"text"'):
        r = c.put("/api/settings", content=body, headers={"Content-Type": "application/json"})
        assert r.status_code == 422 and isinstance(r.json()["detail"], list)
        for kind in ("text/plain", None):
            r = c.put("/api/settings", content=body, headers={"Content-Type": kind} if kind else {})
            assert r.status_code == 422, r.text


def test_the_cli_refuses_them_too(old, monkeypatch, capsys):
    from proxer import cli, config

    monkeypatch.setattr(config, "WORKSPACE", old.root)
    text = (old.root / "proxer.yaml").read_text()
    assert cli._set("alerts", "{discord_webhook_secret: discord/ops}") == 1
    assert "no longer used" in capsys.readouterr().err and (old.root / "proxer.yaml").read_text() == text


def test_the_schemas_do_not_name_them():
    assert set(Settings.model_json_schema()["$defs"]["Alerts"]["properties"]) == {"min_severity"}
    assert set(JobDef.model_json_schema()["$defs"]["Notify"]["properties"]) == {"channels"}


# --- what the channels send ------------------------------------------------------------------------------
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


def test_a_channel_on_the_same_webhook_says_nothing_more(sink):
    c = sink
    put(c, {**discord("same", "discord/copy"), "events": ["run_failed"]},
        {**discord("other", "discord/other"), "events": ["run_failed"]}, discord("mine", mention="@here"))
    run_of(c, FAILING, {"channels": [{"channel": "mine"}]})
    start(c)
    assert c.take() == [("1", "Run failed: Nightly", "@here"), ("2", "Run failed: Nightly", None)]


@pytest.mark.parametrize(("on", "failing", "expected"), [
    (["failure"], True, True), (["failure"], False, False), (["success"], True, False), (["success"], False, True),
    (["always"], True, True), (["always"], False, True)])
def test_the_channel_of_a_job(sink, on, failing, expected):
    c = sink
    put(c, discord("mine", mention="@here"))
    # another job on nothing: its runs stay silent, the channel is only for the job that names it
    run_of(c, FAILING, {}, "other")
    run_of(c, FAILING if failing else QUIET, {"channels": [{"channel": "mine", "on": on}]})
    word = "failed" if failing else "succeeded"
    start(c)
    assert c.take() == ([("1", f"Run {word}: Nightly", "@here")] if expected else [])
    start(c, "other")
    assert c.take() == []


def test_the_channel_for_vulnerabilities(sink):
    c = sink
    put(c, discord("vulns", events=["vulns"], mention="@here"), discord("runs", events=["run_failed"]),
        alerts={"min_severity": "high"})
    assert c.main.notifier.new_findings({"web01": [{**FINDING, "severity": "medium"}]}) is None
    c.main.notifier.new_findings({"web01": [FINDING]})
    assert c.take() == [("1", "1 new known vulnerability on 1 machine", "@here")]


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


def test_the_channel_of_a_job_cannot_lose_its_job_silently(sink):
    c = sink
    put(c, discord("mine"))
    run_of(c, QUIET, {"channels": [{"channel": "mine", "on": ["always"]}]})
    s = c.get("/api/settings").json()
    r = c.put("/api/settings", json={**s, "notifications": [{**s["notifications"][0], "name": "renamed"}]})
    assert r.status_code == 422 and "nightly" in r.text
    # the job goes: the channel is still there and tells nobody about other jobs
    assert c.delete("/api/job-defs/nightly").status_code == 200
    run_of(c, FAILING, {}, "other")
    start(c, "other")
    assert c.take() == [] and c.get("/api/settings").json()["notifications"][0]["events"] == []


def test_the_channel_of_a_job_is_not_open_to_everybody(sink):
    """A channel without events is there for the jobs that name it: naming it takes read access to its secret."""
    c = sink
    put(c, discord("discord-ops"), {**discord("all"), "events": ["run_failed"]})
    run_of(c, QUIET, {"channels": [{"channel": "discord-ops", "on": ["always"]}]})
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    with _login(c, "olga", "olga-password") as olga:
        r = olga.put("/api/job-defs/mine", json=jobdef(id="mine", notify={"channels": [{"channel": "discord-ops"}]}))
        assert r.status_code == 403 and "discord/ops" in r.text
        for body in (jobdef(id="mine", notify={"channels": [{"channel": "all"}]}),
                     {**c.get("/api/job-defs/nightly").json()["job"], "description": "changed"}):
            r = olga.put(f"/api/job-defs/{body['id']}", json=body)  # what the job had stays
            assert r.status_code == 200, r.text
