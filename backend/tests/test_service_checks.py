"""Service checks: the format, asking (on this machine), what a run stores, the periodic check, API, messages."""
import http.server
import json
import shutil
import socket
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
from test_api import env  # noqa: F401
from test_modules import LocalWithFacts

from proxer.engine import NullReporter
from proxer.engine.modules import Module, check_lines, dump_module, load_module, render_checks, run_modules
from proxer.engine.servicechecks import ask, ask_all, lint_checks, normalize
from proxer.engine.ssh import LocalConnection, Result
from proxer.servicechecks import BUCKET, ServiceChecks, ServiceMonitor


# --- a web server to ask -------------------------------------------------------------------------
class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        code = {"/": 200, "/login": 401, "/broken": 502, "/moved": 302}.get(self.path.split("?")[0], 404)
        if self.path == "/slow":
            time.sleep(3)
        self.send_response(code)
        self.end_headers()
        self.wfile.write(f"hello from {self.headers.get('Host')} it's {self.path}".encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def web():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def closed():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return port


class NoCurl(LocalConnection):
    """A machine without curl: checks fall back to bash."""

    def run(self, script, timeout=900):
        return super().run(script.replace("command -v curl", "command -v no-such-curl"), timeout)


def q(conn=None, **raw):
    return ask(conn or LocalConnection(), normalize(raw))


# --- format ------------------------------------------------------------------------------------------
def test_lint():
    ok = [{"name": "Web", "http": "http://127.0.0.1:{{ inputs.port }}/", "expect": [200, 401], "contains": "x"},
          {"tcp": 5432}, {"service": "nginx", "when": "inputs.on"}, {"command": "pg_isready -q", "timeout": 10}]
    assert lint_checks(ok, {"password"}) == []
    bad = {
        "exactly one of": {"name": "x"}, "found http, tcp": {"http": "http://a/", "tcp": 1},
        "unknown key expect": {"tcp": 80, "expect": 200}, "needs a value": {"service": ""},
        "is not a port": {"tcp": 70000}, "is not a URL": {"http": "ftp://a/"},
        "without a login": {"http": "http://u:p@a/"}, "a status code": {"http": "http://a/", "expect": 99},
        "timeout must be": {"tcp": 80, "timeout": 600}, "secret input password": {"command": "x {{ inputs.password }}"},
        "secrets are not": {"command": "x {{ secret('a') }}"}, "systemd unit": {"service": "a b"},
        "must be a mapping": "tcp",
    }
    for text, raw in bad.items():
        errors = lint_checks([raw], {"password"})
        assert errors and text in errors[0], (text, errors)


def test_a_module_keeps_its_checks_when_it_is_written(tmp_path):
    spec = {"id": "web", "name": "Web", "steps": [], "checks": [{"http": "http://a/", "name": "Page"}]}
    d = tmp_path / "web"
    d.mkdir()
    (d / "module.yaml").write_text(dump_module(spec))
    mod = load_module(d, "workspace")
    assert mod.errors == [] and mod.checks == spec["checks"] and mod.public()["checks"] == spec["checks"]
    assert "checks:\n- name: Page\n" in dump_module(spec)


# --- asking ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("conn", [LocalConnection, NoCurl])
def test_http(web, closed, conn):
    if conn is LocalConnection and not shutil.which("curl"):
        pytest.skip("no curl here")
    c, base = conn(), f"http://127.0.0.1:{web}"
    r = q(c, http=f"{base}/")
    assert r["status"] == "ok" and r["reason"] == "HTTP 200" and r["ms"] >= 0
    assert q(c, http=f"{base}/moved")["status"] == "ok"
    assert q(c, http=f"{base}/login")["reason"] == "HTTP 401, expected below 400"
    assert q(c, http=f"{base}/login", expect=[200, 401])["status"] == "ok"
    assert q(c, http=f"{base}/login", expect=["2xx", "4XX"])["status"] == "ok"
    assert q(c, http=f"{base}/broken", expect=["2xx", "4xx"])["reason"] == "HTTP 502, expected 2xx, 4xx"
    assert q(c, http=f"{base}/broken", expect="any")["status"] == "ok"
    assert q(c, http=f"{base}/", expect=204)["reason"] == "HTTP 200, expected 204"
    assert q(c, http=f"{base}/a?b=1", expect=404, contains="it's /a?b=1")["status"] == "ok"
    assert "does not contain 'bye'" in q(c, http=f"{base}/", contains="bye")["reason"]
    assert q(c, http=f"{base}/slow", timeout=1)["reason"] == "no answer within 1 s"
    r = q(c, http=f"http://127.0.0.1:{closed}/")
    assert r["status"] == "failed" and ("refused" in r["reason"] or "cannot connect" in r["reason"])
    # the name of the site, asked at the machine itself
    r = q(c, http=f"http://site.example:{web}/", address="127.0.0.1", contains=f"hello from site.example:{web}")
    assert r["status"] == "ok", r


def test_https_without_curl_cannot_be_asked():
    assert q(NoCurl(), http="https://127.0.0.1/")["status"] == "unknown"


def test_tcp_and_command(web, closed):
    assert q(tcp=web)["status"] == "ok"
    assert q(tcp=closed) | {"ms": 0} == {"status": "failed", "reason": "connection refused", "ms": 0}
    assert q(command="true")["status"] == "ok"
    assert q(command="echo one; echo 'two  words'; echo; exit 3")["reason"] == "two  words"
    assert q(command="exit 3")["reason"] == "the command ended with 3"
    assert q(command="sleep 5", timeout=1)["reason"] == "no answer within 1 s"


def test_service_and_a_machine_that_is_gone():
    class Fake:
        host = "x"

        def __init__(self, res):
            self.res, self.n = res, 0

        def run(self, script, timeout=900):
            self.n += 1
            return self.res

    assert q(Fake(Result(0, "noise\n@@check ok 4 \n", "")), service="nginx") == {"status": "ok", "reason": "", "ms": 4}
    gone = Fake(Result(255, "", "ssh: connect to host x port 22: No route to host\n"))
    checks = [normalize({"tcp": 1}), normalize({"tcp": 2})]
    res = ask_all(gone, checks, wait=0)
    assert [r["status"] for r in res] == ["unknown"] * 2 and gone.n == 1 and "No route" in res[1]["reason"]
    assert "lost" not in res[0] and "lost" not in res[1]


def test_a_check_is_asked_again_until_it_succeeds(tmp_path):
    slept = []
    flag = tmp_path / "up"

    def sleep(s):
        slept.append(s)
        if len(slept) == 2:
            flag.touch()

    told = []
    res = ask_all(LocalConnection(), [normalize({"command": f"test -e {flag}"}), normalize({"command": "true"})],
                  sleep=sleep, waiting=lambda c, r: told.append(c["name"]))
    assert [r["status"] for r in res] == ["ok", "ok"] and slept == [2.0, 3.0] and len(told) == 1
    slept.clear()
    res = ask_all(LocalConnection(), [normalize({"command": "false", "wait": 6})], sleep=slept.append)
    assert res[0]["status"] == "failed" and slept == [2.0, 3.0, 4.0]


# --- in a run ----------------------------------------------------------------------------------------
def _mod(tmp_path, mid="app", **kw):
    d = tmp_path / mid
    d.mkdir(exist_ok=True)
    return Module(id=mid, name=mid, path=str(d), **kw)


def _run(mods, sels, **kw):
    r = NullReporter()
    return run_modules(LocalWithFacts(), {"name": "t1"}, sels, mods, {}, r, sleep=lambda s: None, **kw), r


def test_a_run_ends_with_the_checks(tmp_path, web):
    mods = {"app": _mod(tmp_path, inputs={"port": {"type": "int", "default": web}, "key": {"type": "secret"},
                                          "names": {"type": "list", "default": ["a", "b"]}},
                        checks=[{"name": "Web page", "http": "http://127.0.0.1:{{ inputs.port }}/"},
                                {"name": "off", "tcp": 1, "when": "inputs.port == 1"},
                                {"name": "Each", "command": "test {{ item | quote }} != c",
                                 "loop": "{{ inputs.names }}"},
                                ])}
    res, r = _run(mods, [("app", {})])
    assert not res.failed, res.results
    assert [(c["name"], c["status"]) for c in res.service_checks["app"]] == [
        ("Web page", "ok"), ("Each (a)", "ok"), ("Each (b)", "ok")]
    assert [x.step for x in res.results] == ["check: Web page", "check: Each (a)", "check: Each (b)"]
    # not in check mode
    res, _ = _run(mods, [("app", {})], check_only=True)
    assert res.service_checks == {} and res.results == []
    # one that does not answer fails the run
    res, r = _run(mods, [("app", {"names": ["c"]})])
    assert res.failed and res.results[-1].status == "failed" and res.service_checks["app"][-1]["status"] == "failed"
    assert any("asking again" in x for x in r.lines)


def test_a_module_that_failed_is_not_asked(tmp_path):
    mods = {"app": _mod(tmp_path, steps=[{"command": {"cmd": "false"}}], checks=[{"command": "true"}])}
    res, _ = _run(mods, [("app", {})])
    assert res.failed and res.service_checks == {}


def test_a_secret_never_becomes_part_of_a_check(tmp_path):
    mods = {"app": _mod(tmp_path, inputs={"port": {"type": "string"}}, checks=[{"command": "x {{ inputs.port }}"}])}
    checks, bad = render_checks(mods["app"], {"port": "${secret:db/main}"}, {"name": "t1"}, {})
    assert checks == [] and "a secret" in bad[0][1]


def test_preview_lists_the_checks(tmp_path):
    mod = _mod(tmp_path, inputs={"port": {"type": "int", "default": 80}},
               checks=[{"name": "Port", "tcp": "{{ inputs.port }}"}])
    assert check_lines(mod, {"port": 81}, {"name": "x"}) == ["  ? Port  (tcp 127.0.0.1:81)"]


# --- what is stored ------------------------------------------------------------------------------------
def _c(name, status="ok", reason="", ms=5, **kw):
    return {**normalize({"name": name, "command": "true", **kw}), "status": status, "reason": reason, "ms": ms,
            "checked": time.time()}


def test_stored_checks_follow_the_runs(tmp_path):
    s = ServiceChecks(tmp_path / "s")
    names = lambda: [(c["source"], c["module"], c["name"], c["status"]) for c in s.view("web")["checks"]]  # noqa: E731
    assert s.applied("web", "", {"a": [_c("A")], "b": [_c("B")], "none": []}) == []
    assert names() == [("", "a", "A", "ok"), ("", "b", "B", "ok")]
    # b failed before its checks: what was known stays. A module that is gone loses them.
    changes = s.applied("web", "", {"a": [_c("A", "failed", "refused")]}, keep=["b"])
    assert changes == [{"vm": "web", "module": "a", "name": "A", "status": "failed", "reason": "refused"}]
    assert names() == [("", "b", "B", "ok"), ("", "a", "A", "failed")]
    # still down: no news; back: news
    assert s.record("web", {"/a/A": {k: _c("A", "failed")[k] for k in ("status", "reason", "ms", "checked")}}) == []
    up = {k: _c("A")[k] for k in ("status", "reason", "ms", "checked")}
    assert s.record("web", {"/a/A": up})[0]["status"] == "ok"
    # a job's own modules stay next to the machine's, as long as the job names them
    s.applied("web", "job:x", {"c": [_c("C")]}, jobs={"x": {"c", "d"}})
    s.applied("web", "job:x", {"d": [_c("D")], "a": [_c("A")]}, jobs={"x": {"c", "d", "a"}})
    assert {n[:3] for n in names()} == {("", "a", "A"), ("", "b", "B"), ("job:x", "c", "C"), ("job:x", "d", "D")}
    s.applied("web", "", {"a": [_c("A")]}, jobs={"x": {"c"}})
    assert {n[:3] for n in names()} == {("", "a", "A"), ("job:x", "c", "C")}
    s.applied("web", "", {})
    assert not (tmp_path / "s" / "web.json").exists()


def test_a_machine_that_is_away_is_one_piece_of_news(tmp_path):
    s = ServiceChecks(tmp_path / "s")
    s.applied("web", "", {"a": [_c("A"), _c("B")]})
    ok = {k: _c("x")[k] for k in ("status", "reason", "ms", "checked")}
    assert s.record("web", {}, "not running") == [
        {"vm": "web", "module": None, "name": None, "status": "failed", "reason": "not running"}]
    assert s.record("web", {}, "not running") == []
    v = s.view("web")
    assert v["error"] == "not running" and {c["status"] for c in v["checks"]} == {"unknown"}
    assert s.record("web", {"/a/A": ok, "/a/B": ok}) == [
        {"vm": "web", "module": None, "name": None, "status": "ok", "reason": ""}]
    s.record("web", {}, "away")
    down = {**ok, "status": "failed", "reason": "refused"}
    assert [c["name"] for c in s.record("web", {"/a/A": down, "/a/B": ok})] == ["A", None]


def test_history_keeps_24_hours(tmp_path, monkeypatch):
    s = ServiceChecks(tmp_path / "s")
    now = [1_800_000_000 // BUCKET * BUCKET]
    monkeypatch.setattr("proxer.servicechecks.time.time", lambda: now[0])
    s.applied("web", "", {"a": [_c("A", ms=10)]})
    now[0] += 60
    s.record("web", {"/a/A": {"status": "ok", "reason": "", "ms": 20, "checked": now[0]}})
    s.record("web", {"/a/A": {"status": "failed", "reason": "", "ms": 900, "checked": now[0]}})
    assert s.view("web", history=True)["checks"][0]["history"] == [[now[0] - 60, 2, 1, 0, 15]]
    assert "history" not in s.view("web")["checks"][0]
    for _ in range(200):
        now[0] += BUCKET
        s.record("web", {}, "away")
    rows = s.view("web", history=True)["checks"][0]["history"]
    assert len(rows) == 97 and rows[-1] == [now[0] - 60, 0, 0, 1, None]


# --- the service -----------------------------------------------------------------------------------------
@pytest.fixture
def app(env, web):  # noqa: F811
    """The API with one machine `web` that this computer stands in for, and a module with one check."""
    c, main = env, env.main
    main.engine.connect = lambda vm, host: LocalWithFacts()
    main.engine.health_sleep = lambda s: None
    main.engine._client_or_none = lambda: None
    mod = {"id": "page", "name": "Page", "inputs": {"path": {"type": "string", "default": "/"}},
           "checks": [{"name": "Web page", "http": f"http://127.0.0.1:{web}" + "{{ inputs.path }}"}]}
    assert c.put("/api/modules/page", json={"spec": mod}).status_code == 200
    vm = {"name": "web", "vmid": 120, "baseline": False, "modules": [{"id": "page", "inputs": {}}],
          "networks": [{"bridge": "vmbr0", "mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"}]}
    assert c.post("/api/vms", json=vm).status_code == 201
    c.vm = vm
    return c


def _job(c, action, target=None):
    r = c.post("/api/jobs", json={"action": action, "target": target})
    assert r.status_code == 200, r.text
    while (j := c.get(f"/api/jobs/{r.json()['id']}").json())["status"] in ("queued", "running"):
        time.sleep(0.02)
    return j


def test_from_the_run_to_the_api(app):
    c = app
    got = c.get("/api/service-checks").json()
    assert got["interval_min"] == 5 and got["machines"][0]["waiting"] == ["page"] and not got["machines"][0]["checks"]
    assert "Web page  (http http://127.0.0.1" in c.post("/api/preview", json=c.vm).json()["modules (run order)"]
    j = _job(c, "configure", "web")
    assert j["status"] == "succeeded", j["log"]
    row = c.get("/api/service-checks?history=true").json()["machines"][0]
    check = row["checks"][0]
    assert row["waiting"] == [] and check["status"] == "ok" and check["module"] == "page" and check["ms"] is not None
    assert len(check["history"]) == 1 and check["since"] <= time.time()
    # a change in the workspace changes nothing until it is rolled out
    c.vm["modules"][0]["inputs"]["path"] = "/broken"
    assert c.put("/api/vms/web", json=c.vm).status_code == 200
    assert _job(c, "service-check", "web")["status"] == "succeeded"
    told = []
    c.main.engine.on_services = told.extend
    j = _job(c, "configure", "web")
    assert j["status"] == "failed" and any("HTTP 502, expected below 400" in x for x in j["log"])
    assert [t["status"] for t in told] == ["failed"]
    assert _job(c, "service-check")["status"] == "failed"
    assert c.get("/api/service-checks").json()["summary"] == {"ok": 0, "failed": 1, "unknown": 0}
    assert c.delete("/api/vms/web").status_code == 200
    assert not (c.ws / ".proxer/service-checks/web.json").exists()


def test_the_monitor(app):
    c, main = app, app.main
    _job(c, "configure", "web")
    m = ServiceMonitor(main.store, main.engine, main.runner)
    told = []
    m.on_changes = told.extend
    assert m.run_due() == []  # just asked by the run
    later = time.time() + 400
    main.engine.connect = lambda vm, host: SimpleNamespace(host="x", run=lambda s, timeout=0: Result(255, "", "gone"))
    # a run is working on the machine
    busy = SimpleNamespace(status="running", action="upgrade", machines=["web"])
    m.runner = SimpleNamespace(all=lambda: [busy])
    assert m.run_due(later) == [] and m.worked_on("web") and not m.worked_on("db")
    busy.action = "image-build"
    assert m.run_due(later) == ["web"]
    assert [(t["status"], t["name"]) for t in told] == [("failed", None)] and "gone" in told[0]["reason"]
    assert m.run_due(later + 60) == []
    s = main.store.load_settings()
    s.service_check_interval_min = 0
    main.store.save_settings(s)
    assert m.run_due(later + 9999) == []


def test_answers_during_a_run_are_thrown_away(app):
    main = app.main
    _job(app, "configure", "web")
    main.engine.connect = lambda vm, host: SimpleNamespace(host="x", run=lambda s, timeout=0: Result(255, "", "gone"))
    assert main.engine.ask_services(NullReporter(), "web", keep=lambda: False) is None
    assert main.engine.service_state.view("web")["checks"][0]["status"] == "ok"


def test_a_machine_switched_off_on_purpose_is_no_news(app):
    c = app
    _job(c, "configure", "web")
    c.vm["started"] = False
    assert c.put("/api/vms/web", json=c.vm).status_code == 200
    assert _job(c, "service-check", "web")["status"] == "succeeded"
    assert c.get("/api/service-checks").json()["machines"][0]["checks"][0]["status"] == "ok"


def test_staged_update_asks_the_services(app):
    from proxer.engine.updates import wait_healthy

    healthy = "@@state\nrunning\n@@failed\n@@docker\n"

    class Conn(LocalConnection):
        def run(self, script, timeout=900):
            return Result(0, healthy, "") if "@@state" in script else super().run(script, timeout)

    good, bad = normalize({"name": "Fine", "command": "true"}), normalize({"name": "Page", "command": "false"})
    r = NullReporter()
    assert wait_healthy(Conn(), "web", r, None, 20, sleep=lambda s: None, checks=[good]) == []
    assert wait_healthy(Conn(), "web", r, None, 20, sleep=lambda s: None, checks=[good, bad]) == [
        "Page: the command ended with 1"]


def test_messages(app):
    n = app.main.notifier
    sent = []
    n.emit = lambda event, msg: sent.append((event, msg)) or []
    down = {"vm": "web", "module": "page", "name": "Web page", "status": "failed", "reason": "HTTP 502"}
    n.services_changed([down])
    n.services_changed([{**down, "status": "ok"}, {**down, "vm": "db", "module": None, "name": None,
                                                   "reason": "not running"}])
    (e, a), (_, b), (_, d) = sent
    assert e == "service" and a.title == "web · Web page does not answer" and a.lines == ["web · Web page: HTTP 502"]
    assert a.path == "vms/web" and a.level == "bad" and a.data["services"][0]["machine"] == "web"
    assert b.title == "db does not answer" and d.title == "web · Web page answers again" and d.level == "info"


def test_a_job_with_its_own_modules_and_a_check_step(app):
    c = app
    jd = {"id": "deploy", "name": "Deploy", "stages": [{"name": "s", "steps": [
        {"name": "run", "action": "configure", "hosts": {"names": ["web"]},
         "modules": [{"id": "page", "inputs": {"path": "/moved"}}]},
        {"name": "ask", "action": "service-check", "hosts": {"names": ["web"]}}]}]}
    r = c.put("/api/job-defs/deploy", json=jd)
    assert r.status_code == 200, r.text
    r = c.post("/api/job-defs/deploy/run", json={})
    while (j := c.get(f"/api/jobs/{r.json()['id']}").json())["status"] in ("queued", "running"):
        time.sleep(0.02)
    assert j["status"] == "succeeded", j["log"]
    row = c.get("/api/service-checks").json()["machines"][0]
    assert [(x["source"], x["target"][-6:]) for x in row["checks"]] == [("job:deploy", "/moved")]
    assert row["waiting"] == ["page"]


def test_shell_is_valid():
    from proxer.engine.servicechecks import script

    for raw in ({"tcp": 1}, {"service": "a"}, {"command": "echo 'x'"}, {"http": "http://a/", "contains": "it's"},
                {"http": "https://[::1]/", "address": "::1", "verify": False}):
        r = subprocess.run(["bash", "-n"], input=script(normalize(raw)), text=True, capture_output=True)
        assert r.returncode == 0, r.stderr


def test_unreadable_file(tmp_path):
    s = ServiceChecks(tmp_path)
    (tmp_path / "web.json").write_text("{")
    assert s.view("web")["checks"] == [] and json.dumps(s.load("web"))
