"""The update of Proxer itself from the web UI: the request of the service (proxer/selfupdate.py) and the program of
root's that checks it (install/proxer-self-update.py). The real thing, with systemd: .github/scripts/update-test.sh."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path

import pytest
from test_api import env, run  # noqa: F401 - pytest fixture
from test_updatecheck import Install

from proxer.jobs import Job, JobHeld
from proxer.selfupdate import ReleaseWatch, SelfUpdate, Spots

INSTALL = Path(__file__).resolve().parents[2] / "install"
INSTALLER = (INSTALL / "proxer-install.sh").read_text()


def load_helper():
    spec = importlib.util.spec_from_file_location("proxer_self_update", INSTALL / "proxer-self-update.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Box:
    """A container: the install, the folders of the update, and root's program in it."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch, **install):
        self.i = Install(tmp / "install", installed="0.12.0", **install)
        self.spots = Spots(requests=tmp / "run", state=tmp / "state", unit=tmp / "wants" / "proxer-self-update.path")
        self.spots.requests.mkdir()
        self.spots.unit.parent.mkdir()
        self.spots.unit.symlink_to("/dev/null")
        self.request = self.spots.requests / "update-request"
        self.root = load_helper()
        self.root.REFUSAL_PAUSE = 0
        self.venv = tmp / "venv"
        self.install_version("0.12.0")
        user = __import__("pwd").getpwuid(os.getuid()).pw_name
        self.runs, self.stopping = True, False
        for name, value in {"REQUEST_DIR": str(self.spots.requests), "STATE_DIR": self.spots.state,
                            "WRAPPER": self.i.paths.wrapper, "GIT_CONFIG": self.i.paths.src / ".git" / "config",
                            "VENV": self.venv, "SERVICE_USER": user, "service_runs": lambda: self.runs,
                            "shuts_down": lambda: self.stopping}.items():
            monkeypatch.setattr(self.root, name, value)
        self.seen = tmp / "seen"

    def install_version(self, version: str) -> None:
        p = self.venv / "lib" / "python3.13" / "site-packages" / "proxer" / "__init__.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'"""Proxer"""\n__version__ = "{version}"\n')

    def wrapper(self, body: str) -> None:
        """proxer-update, which here does what a test says."""
        self.i.paths.wrapper.write_text(
            "#!/bin/bash\nif [[ -z \"${PROXER_VERSION:-}\" ]]; then export PROXER_VERSION=latest; fi\n"
            f"env >'{self.seen}'\n{body}\n")

    def good(self, version: str = "0.13.0") -> None:
        init = self.venv / "lib" / "python3.13" / "site-packages" / "proxer" / "__init__.py"
        self.wrapper(f"echo ' … Building'\nprintf '__version__ = \"{version}\"\\n' >'{init}'\necho ' ✔ Done'")

    def status(self) -> dict:
        return json.loads((self.spots.state / "status.json").read_text())


@pytest.fixture
def box(tmp_path, monkeypatch):
    return Box(tmp_path, monkeypatch)


# --- root's program: what it accepts -------------------------------------------------------------------
def test_an_update_that_works(box: Box):
    box.good()
    box.request.write_text("0.13.0\n")
    assert box.root.main() == 0
    st = box.status()
    assert (st["state"], st["from"], st["to"], st["installed"], st["error"]) == \
        ("succeeded", "0.12.0", "0.13.0", "0.13.0", "")
    assert not box.request.exists()
    # an environment of its own: the version, "keep following the latest release", and no unsigned release
    got = dict(line.split("=", 1) for line in box.seen.read_text().splitlines())
    assert (got["PROXER_VERSION"], got["PROXER_TRACK"], got["PROXER_VERIFY"]) == ("0.13.0", "latest", "require")
    assert {k for k in got if k.startswith("PROXER_")} == {"PROXER_VERSION", "PROXER_TRACK", "PROXER_VERIFY",
                                                              "PROXER_UPDATE_RUN"}
    assert (box.spots.state / "update.log").stat().st_mode & 0o777 == 0o640
    assert (box.spots.state / "status.json").stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize(("text", "why"), [
    ("0.13.0; id", "version X.Y.Z"), ("$(id)", "version X.Y.Z"), ("latest", "version X.Y.Z"), ("", "version X.Y.Z"),
    ("0.13.0\nPROXER_VERIFY=no\n", "version X.Y.Z"), ("0.13.0\n\n", "version X.Y.Z"), ("v0.13.0", "version X.Y.Z"),
    ("0.13.0\0", "version X.Y.Z"), ("00.13.0", "version X.Y.Z"), ("٠.13.0", "version X.Y.Z"),
    ("0.13.0" + " " * 100, "too long"), ("0.12.0", "not older"), ("0.11.9", "not older"), ("../../x", "version X.Y.Z")])
def test_refused_texts(box: Box, text: str, why: str):
    box.good()
    box.request.write_text(text)
    assert box.root.main() == 0
    st = box.status()
    assert st["state"] == "refused" and why in st["error"]
    assert not box.request.exists() and not box.seen.exists()


def test_refused_files(box: Box, tmp_path: Path):
    box.good()
    secret = tmp_path / "secret"
    secret.write_text("0.13.0\n")

    def refused(why: str) -> None:
        assert box.root.main() == 0
        assert why in box.status()["error"] and box.status()["state"] == "refused", box.status()
        assert not os.path.lexists(box.request) and not box.seen.exists()

    box.request.symlink_to(secret)
    refused("not a plain file")
    os.link(secret, box.request)
    refused("not a plain file")
    os.mkfifo(box.request)          # would wait for ever
    refused("not a plain file")
    box.request.mkdir()
    (box.request / "deep").symlink_to(tmp_path)
    refused("not a plain file")
    assert secret.read_text() == "0.13.0\n"
    box.request.write_text("0.13.0\n")
    os.utime(box.request, (time.time() - 3600,) * 2)
    refused("too old")
    box.request.write_text("0.13.0\n")
    os.utime(box.request, (time.time() + 3600,) * 2)
    refused("too old")


def test_a_request_of_somebody_else(box: Box):
    box.request.write_text("0.13.0\n")
    with pytest.raises(box.root.Refused, match="service user"):
        box.root.read_request(box.root.REQUEST_DIR, os.getuid() + 1, time.time())


@pytest.mark.parametrize(("install", "why"), [
    ({"follow": "PROXER_VERSION=0.12.0"}, "pinned"), ({"follow": "PROXER_REF=main"}, "pinned"),
    ({"git": False}, "git repository"), ({"repo": "https://git.example.org/a/b.git"}, "cannot be checked"),
    ({"repo": "https://user:tok@github.com/a/b.git"}, "cannot be checked"),
    ({"repo": "https://github.com.evil.example/a/b.git"}, "cannot be checked")])
def test_installs_it_leaves_alone(tmp_path, monkeypatch, install: dict, why: str):
    box = Box(tmp_path, monkeypatch, **install)
    box.request.write_text("0.13.0\n")
    assert box.root.main() == 0
    assert box.status()["state"] == "refused" and why in box.status()["error"]
    assert not box.i.marker.exists()


def test_nothing_to_do(box: Box):
    assert box.root.main() == 0 and not box.spots.state.exists()


# --- root's program: what it says afterwards --------------------------------------------------------------
def test_a_failed_update_that_was_rolled_back(box: Box):
    box.wrapper("echo ' … Installing'\n"
                "echo ' ✘ Proxer did not come up on https port 443. The state of proxer.service and its log:' >&2\n"
                "echo ' ✘ line 9' >&2\n"
                "echo ' ! The update failed: going back to the rollback point x'\nexit 1")
    box.request.write_text("0.13.0\n")
    assert box.root.main() == 1
    st = box.status()
    assert (st["state"], st["rollback"], st["installed"]) == ("failed", "done", "0.12.0")
    assert st["error"] == "Proxer did not come up on https port 443."

    box.runs = False                  # it says that it went back, but the service does not run
    box.request.write_text("0.13.0\n")
    box.root.main()
    assert box.status()["rollback"] == "failed"


def test_exit_code_0_alone_is_no_success(box: Box):
    box.wrapper("true")
    box.request.write_text("0.13.0\n")
    assert box.root.main() == 1
    assert "but Proxer 0.12.0 is installed" in box.status()["error"]
    box.good()
    box.runs = False
    box.request.write_text("0.13.0\n")
    assert box.root.main() == 1
    assert "does not run" in box.status()["error"]


def test_a_full_disk_does_not_stop_the_way_back(box: Box, monkeypatch):
    box.wrapper("echo ' … Installing'\nfor i in $(seq 1 3000); do echo \"line $i\"; done\n"
                "echo ' ! going back to the rollback point x'\ntouch \"$0.back\"\nexit 1")
    real, wrapper = box.root.State.save, box.root.WRAPPER

    class Full:
        def write(self, data): raise OSError(28, "No space left on device")
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def save(self, **values):
        if values.get("state") is None:
            raise OSError(28, "No space left on device")
        real(self, **values)

    monkeypatch.setattr(box.root.State, "open_log", lambda self: Full())
    monkeypatch.setattr(box.root.State, "save", save)
    box.request.write_text("0.13.0\n")
    assert box.root.main() == 1
    assert Path(f"{wrapper}.back").exists() and box.status()["rollback"] == "done"


def test_an_update_that_hangs_is_ended(box: Box, monkeypatch):
    monkeypatch.setattr(box.root, "TIMEOUT", 0.5)
    box.wrapper("trap 'exit 143' TERM\ntrap 'echo \" ! going back to the rollback point x\"' EXIT\nsleep 60")
    box.request.write_text("0.13.0\n")
    t0 = time.time()
    assert box.root.main() == 1 and time.time() - t0 < 20
    st = box.status()
    assert "took longer" in st["error"] and st["rollback"] == "done"


def test_the_container_shuts_down_in_the_middle(box: Box):
    """The files are back and the service starts with the container: that is no failed rollback."""
    box.wrapper("trap 'exit 143' TERM\ntrap 'echo \" ! going back to the rollback point x\"' EXIT\n"
                "kill -TERM $PPID\nfor _ in $(seq 100); do sleep 0.1; done")
    box.runs, box.stopping = False, True
    before = signal.getsignal(signal.SIGTERM)
    try:
        box.request.write_text("0.13.0\n")
        assert box.root.main() == 1
    finally:
        signal.signal(signal.SIGTERM, before)
    st = box.status()
    assert "container was shut down" in st["error"] and st["rollback"] == "done"


def test_the_log_holds_no_secrets_and_ends_somewhere(box: Box, monkeypatch):
    monkeypatch.setattr(box.root, "MAX_LOG", 5000)
    box.wrapper("printf '\\033[1;92m ok\\033[m\\n'\necho 'fatal: https://user:s3cret@github.com/x'\n"
                "echo 'PROXMOX_VE_API_TOKEN=s3cret'\necho 'Authorization: Bearer s3cret'\necho 'pxr_s3cret'\n"
                "head -c 200000 /dev/zero | tr '\\0' x\necho\n"
                "for i in $(seq 200); do echo \"line $i of many many\"; done")
    box.request.write_text("0.13.0\n")
    box.root.main()
    text = (box.spots.state / "update.log").read_text()
    assert text.startswith(" ok\n") and "s3cret" not in text and "\x1b" not in text
    assert len(text) < 6000 and "too long" in text


# --- the service -------------------------------------------------------------------------------------------
class Runner:
    def __init__(self):
        self.jobs: list[Job] = []

    def all(self):
        return self.jobs

    def quiet(self):
        import contextlib
        return contextlib.nullcontext()


def service(box: Box) -> SelfUpdate:
    return SelfUpdate(box.i.check, Runner(), box.spots)


def ids(up: SelfUpdate) -> list[str]:
    return [b["id"] for b in up.blockers(up.check.status(lookup=True))]


def test_request_and_answer_fit_together(box: Box):
    up = service(box)
    assert up.state()["state"] == "idle" and up.held() is None and ids(up) == []
    mark = up.check.status()["changes"]["breaking"]["mark"]
    up.request("0.13.0", mark, False)
    assert up.state()["state"] == "requested" and "being updated" in up.held()
    assert ids(up) == ["running"]
    box.good()
    assert box.root.main() == 0
    got = up.report()
    assert got["state"] == "succeeded" and got["to"] == "0.13.0" and "Building" in got["log"]
    assert up.held() is None


def test_running_and_cut_off(box: Box):
    up = service(box)
    state = box.root.State(box.spots.state, os.getgid())
    state.save(state="running", **{"from": "0.12.0", "to": "0.13.0"}, started=time.time(), step="Building", error="")
    assert up.state()["state"] == "running" and up.held() and up.state()["step"] == "Building"
    state.save(ticks=1)                      # that process is gone, another one has its number
    assert up.state()["state"] == "interrupted" and up.held() is None
    state.save(ticks=box.root.started_ticks(os.getpid()), boot="another start")
    assert up.state()["state"] == "interrupted"
    (box.spots.state / "status.json").write_text("[1")
    assert up.state()["state"] == "idle"


@pytest.mark.parametrize(("note", "says", "point"), [
    (None, ["before it changed anything", "Proxer 0.12.0 is installed as before", "Do not run proxer-rollback"], ""),
    ("7 20261228-0100-v0.12.0", ["proxer-rollback 20261228-0100-v0.12.0.", "replaces everything"],
     "20261228-0100-v0.12.0"),
    ("7 20261228-0100-v0.12.0 undone", ["Proxer 0.12.0 was put back"], ""),
    ("- 20261228-0100-v0.12.0", ["It is not known", "(Proxer 0.11.2, saved 2026-12-20 12:20)", "everything saved"], ""),
    ("7 20261228-0100-v0.12.0 done", ["nothing left to do"], ""),
    ("- 20261228-0100-v0.12.0 done", ["Since then Proxer 0.12.0 was installed completely", "nothing left to do"], ""),
    ("- 20261228-0100-v0.12.0 undone", ["Since then proxer-rollback put back Proxer 0.12.0"], ""),
    ("rubbish", ["It is not known"], ""),
])
def test_what_to_do_after_an_update_that_was_cut_off(box: Box, note: str | None, says: list[str], point: str):
    """Only what root wrote down counts: a rollback goes to the newest point, which can be from months ago."""
    up = service(box)
    box.i.paths.rollback_list.write_text("20261220-122006-v0.11.2\t0.11.2\t2026-12-20T12:20:06+01:00\t9\n")
    state = box.root.State(box.spots.state, os.getgid())
    state.save(state="running", run="7", **{"from": "0.12.0", "to": "0.13.0"}, started=time.time(), ticks=1)
    if note:
        (box.spots.state / "point").write_text(note + "\n")
    st = up.state()
    assert st["state"] == "interrupted" and st["point"] == point
    for text in says:
        assert text in st["error"]
    if point == "" and note is None:
        state.data.pop("run")  # an update of a version that wrote nothing down
        state.save()
        assert "It is not known" in up.state()["error"]


def test_the_installer_gets_the_number_of_the_update(box: Box):
    """What it writes next to the name of its rollback point, and the note of an update before is gone by then."""
    box.spots.state.mkdir(exist_ok=True)
    (box.spots.state / "point").write_text("1 old\n")
    box.good()
    up = service(box)
    up.request("0.13.0", up.check.status(lookup=True)["changes"]["breaking"]["mark"], False)
    assert box.root.main() == 0
    assert f"PROXER_UPDATE_RUN={box.status()['run']}\n" in box.seen.read_text()
    assert not (box.spots.state / "point").exists() and up.state()["point"] == ""


def test_a_request_nobody_answers_is_taken_back(box: Box):
    up = service(box)
    up.request("0.13.0", up.check.status(lookup=True)["changes"]["breaking"]["mark"], False)
    up.now = lambda: time.time() + 61
    st = up.report()
    assert st["state"] == "failed" and "did not answer" in st["error"] and st["log"] == ""
    assert not box.request.exists() and up.held() is None and ids(up) == []


def test_what_must_be_confirmed(box: Box):
    from proxer.selfupdate import CannotUpdate
    up = service(box)

    def no(match: str, version: str = "0.13.0", seen: str | None = None, accept: bool = False) -> None:
        mark = up.check.status(lookup=True)["changes"]["breaking"]["mark"]
        with pytest.raises(CannotUpdate, match=match):
            up.request(version, mark if seen is None else seen, accept)
        assert not box.request.exists()

    no("newest release is 0.13.0", version="0.12.1")
    no("have changed meanwhile", seen="x")
    box.i.releases = False
    up.check._cache = None
    no("is not known")
    up.request("0.13.0", up.check.status()["changes"]["breaking"]["mark"], True)
    assert box.request.read_text() == "0.13.0\n"


def test_blockers(tmp_path, monkeypatch):
    def of(name: str, **kw) -> list[str]:
        (tmp_path / name).mkdir()
        return ids(service(Box(tmp_path / name, monkeypatch, **kw)))

    assert of("a", follow="PROXER_VERSION=0.12.0") == ["pinned"]
    assert of("b", follow="PROXER_REF=main") == ["branch"]
    assert of("c", git=False) == ["local"]
    for i, repo in enumerate(("https://user:tok@github.com/Bernotese/proxer.git",  # what root refuses as well
                              "http://github.com/Bernotese/proxer.git", "https://www.github.com/Bernotese/proxer")):
        assert of(f"d{i}", repo=repo) == ["repository"]
    assert of("e", tags=("v0.12.0",)) == ["current"]
    assert of("f", offline=True) == ["target"]
    (tmp_path / "g").mkdir()
    box = Box(tmp_path / "g", monkeypatch)
    up = service(box)
    up.runner.jobs = [Job(id="a", action="plan"), Job(id="b", action="plan", status="succeeded")]
    assert ids(up) == ["runs"]
    up.runner.jobs = []
    monkeypatch.setattr("proxer.updatecheck.BUILD_BYTES", 1 << 60)
    assert ids(up) == ["disk"]
    box.spots.unit.unlink()
    assert ids(up) == ["helper"]


def test_a_tag_without_a_release_waits(box: Box):
    up = service(box)
    http = box.i.http

    def without_the_newest(request):
        import httpx
        return httpx.Response(200, json=[r for r in http(request).json() if r["tag_name"] != "v0.13.0"])

    import httpx
    up.check.transport = httpx.MockTransport(without_the_newest)
    assert ids(up) == ["unpublished"]


# --- the daily look ---------------------------------------------------------------------------------------
def test_the_look_for_a_release(env, box: Box, monkeypatch):  # noqa: F811
    told, audit = [], []

    class Audit:
        def write(self, *a, **kw):
            audit.append((a, kw))

    now = [1000.0 + time.time()]
    w = ReleaseWatch(service(box), env.main.store, lambda e, m: told.append((e, m)), Audit(), lambda: now[0])
    w.tick(wait=True)
    assert [(e, m.title, m.path) for e, m in told] == [
        ("proxer_release", "Proxer 0.13.0 is available", "proxer-update")]
    w.tick(wait=True)
    assert len(box.i.git_calls) == 1 and w.result()[1] == {"state": "warn", "text": "Proxer 0.13.0 is available"}
    now[0] += 24 * 3600
    box.i.clock += 24 * 3600
    w.tick(wait=True)
    assert len(box.i.git_calls) == 2 and len(told) == 1       # once per version
    box.i.tags += ("v0.14.0",)
    now[0] += 24 * 3600
    box.i.clock += 24 * 3600
    w.tick(wait=True)
    assert [m.title for _, m in told][1:] == ["Proxer 0.14.0 is available"]
    # offline: tried again after an hour, not after a day
    box.i.offline = True
    now[0] += 24 * 3600
    box.i.clock += 24 * 3600
    w.tick(wait=True)
    assert w.next() == now[0] + 3600 and "could not be read" in w.result()[1]["text"]
    # updated in a terminal: what was looked up is about the version before, so nothing is said until the next look
    box.i.offline = False
    now[0] += 24 * 3600
    box.i.clock += 24 * 3600
    w.tick(wait=True)
    monkeypatch.setattr(w.update.check, "installed", "0.14.0")
    assert w.result() == (None, None) and w.due()
    w.tick(wait=True)
    assert w.result()[1]["text"] == "Proxer 0.14.0 is up to date" and not w.due()
    # switched off
    st = env.main.store.load_settings()
    st.release_check_hours = 0
    env.main.store.save_settings(st)
    assert w.next() is None and not w.due()

    # how an update ended is in the audit log, once, with who asked for it
    w.asked("0.13.0", "user:ada")
    w.tick()
    assert audit == []
    box.good()
    box.request.write_text("0.13.0\n")
    box.root.main()
    now[0] = time.time()
    w.ended()                                                 # asked "in the future" by the clock of this test
    with w._changing() as data:
        data["asked"]["at"] = time.time() - 60
    w.tick()
    w.tick()
    assert len(audit) == 1 and audit[0][0][0] == "Updated Proxer" and audit[0][1]["actor"] == "user:ada"


def test_a_second_try_does_not_hide_how_the_first_ended(web):
    entries = lambda: [e for e in web.main.audit.read(limit=50)["entries"]  # noqa: E731
                       if e["what"] == "The update of Proxer failed"]
    web.box.wrapper("echo ' ✘ no'\nexit 1")
    assert start(web).status_code == 200
    web.box.root.main()
    assert entries() == []                                    # no tick of the scheduler yet
    assert start(web).status_code == 200
    assert len(entries()) == 1
    web.box.root.main()
    web.main.release_watch.ended()
    assert len(entries()) == 2


# --- the API ----------------------------------------------------------------------------------------------
@pytest.fixture
def web(env, box: Box, monkeypatch):  # noqa: F811
    main = env.main
    monkeypatch.setattr(main, "update_check", box.i.check)
    monkeypatch.setattr(main.self_update, "check", box.i.check)
    monkeypatch.setattr(main.self_update, "spots", box.spots)
    env.box = box
    return env


def start(c, **kw):
    st = c.get("/api/update?lookup=true").json()
    return c.post("/api/update/start", json={"version": "0.13.0", "seen": st["changes"]["breaking"]["mark"], **kw})


def test_an_update_and_a_restart_exclude_each_other(web, monkeypatch):
    from proxer import restart
    stops = []
    monkeypatch.setattr(restart, "_stop", lambda: stops.append(1))
    monkeypatch.setattr(restart, "supervised", lambda: None)
    assert start(web).status_code == 200
    assert "being updated" in web.get("/api/own-config").json()["restart"]["problem"]
    r = web.post("/api/own-config/restart")
    assert r.status_code == 409 and "being updated" in r.json()["detail"] and not stops
    web.box.request.unlink()                                  # over: the restart is free again
    assert web.post("/api/own-config/restart").json() == {"restarting": True} and stops == [1]
    try:
        r = start(web)
        assert r.status_code == 409 and "about to restart" in r.json()["detail"]
        assert not web.box.request.exists()
    finally:
        web.main.restarter._going = False


def test_the_whole_way(web):
    assert web.get("/api/update?lookup=true").json()["start"] == {"possible": True, "blockers": []}
    r = start(web)
    assert r.status_code == 200 and r.json()["state"] == "requested", r.text
    # nothing starts that the stop of the service would cut off; what waits is told why
    r = web.post("/api/jobs", json={"action": "plan"})
    assert r.status_code == 409 and "being updated" in r.json()["detail"] and r.json()["job"] is None
    r = web.post("/api/jobs", json={"action": "plan", "queue": True})
    assert r.status_code == 409
    assert start(web).status_code == 409
    with pytest.raises(JobHeld):
        web.main.runner.submit("plan")
    web.box.good()
    web.box.root.main()
    got = web.get("/api/update/run").json()
    assert got["state"] == "succeeded" and "Done" in got["log"]
    assert run(web, "plan")["status"] == "succeeded"
    rows = web.main.audit.read(limit=20)["entries"]
    assert any(e["what"] == "Started an update of Proxer" and e["target"].endswith("to 0.13.0") for e in rows)


def test_a_schedule_that_is_due_meanwhile_starts_afterwards(web):
    sch, now = web.main.scheduler, datetime.now().replace(second=5)
    assert start(web).status_code == 200
    web.main.store.load_settings()
    st = web.main.store.load_settings()
    st.drift_interval_min = 1
    web.main.store.save_settings(st)
    assert sch.run_due(now) == [] and "drift" in sch.pending
    web.box.request.unlink()
    assert sch.run_due(now) == ["drift"]


def test_only_an_admin_and_only_a_person(web):
    c = web
    token = c.post("/api/tokens", json={"name": "bot", "scope": "admin"}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    c.post("/api/users", json={"name": "otto", "password": "otto-password-1", "role": "operator"})
    with type(c)(c.main.app) as other:
        seen = other.get("/api/update?lookup=true", headers=h).json()["changes"]["breaking"]["mark"]
        body = {"version": "0.13.0", "seen": seen}
        r = other.post("/api/update/start", json=body, headers=h)
        assert r.status_code == 403 and "by a person" in r.json()["detail"]
        assert other.post("/api/update/start", json=body).status_code == 401
        other.post("/api/auth/login", json={"username": "otto", "password": "otto-password-1"})
        assert other.get("/api/update").status_code == 200
        assert other.post("/api/update/start", json=body).status_code == 403
        assert other.get("/api/update/run").status_code == 403
        assert other.get("/api/updates").status_code == 200      # not the machines' updates
    assert c.post("/api/update/start", json=body, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/update/start", json={**body, "verify": "no"}).status_code == 422
    assert not web.box.request.exists()


def test_not_while_a_run_is_going(web):
    web.main.runner.jobs["x"] = Job(id="x", action="plan", status="running")
    try:
        r = start(web)
        assert r.status_code == 409 and "1 run is going" in r.json()["detail"]
    finally:
        web.main.runner.jobs.pop("x")
    assert not web.box.request.exists()


# --- the installer ----------------------------------------------------------------------------------------
def test_installer_and_program_agree():
    root, spots = load_helper(), Spots()
    assert root.ROLLING_BACK in INSTALLER and root.ROLLBACK_FAILED in INSTALLER
    assert f"PathExists={root.REQUEST_DIR}/{root.REQUEST}\n" in INSTALLER
    assert f"rm -rf {root.REQUEST_DIR}/{root.REQUEST}\n" in INSTALLER
    assert f"RuntimeDirectory={Path(root.REQUEST_DIR).name}\n" in INSTALLER
    assert spots.requests == Path(root.REQUEST_DIR) and spots.state == root.STATE_DIR
    assert spots.unit.name in INSTALLER and "WantedBy=multi-user.target" in INSTALLER
    # outside of what a rollback replaces
    for var in ("CONF_DIR", "DATA_DIR", "ROLLBACK_DIR"):
        folder = re.search(rf"^{var}=(\S+)", INSTALLER, re.M)[1]
        assert not root.STATE_DIR.is_relative_to(folder)
    # the service itself gets no way to root
    unit = INSTALLER[INSTALLER.index("cat >/etc/systemd/system/proxer.service"):]
    unit = unit[:unit.index("\nEOF")]
    assert "NoNewPrivileges=yes" in unit and "sudo" not in unit


@pytest.mark.parametrize("sig", ["TERM", "HUP", "INT"])
def test_an_installer_that_is_ended_goes_back(tmp_path: Path, sig: str):
    """bash runs the EXIT trap with exit code 0 when a signal ends it: that is still a failure."""
    tool = tmp_path / "proxer-rollback"
    tool.write_text(f"#!/bin/bash\necho \"$@\" >'{tmp_path}/called'\n")
    tool.chmod(0o755)
    text = INSTALLER.replace("/usr/local/bin/proxer-rollback --yes", f"{tool} --yes")
    (tmp_path / "i.sh").write_text(text)
    done = subprocess.run(["bash", "-c", f"PROXER_INSTALL_LIB=1 source '{tmp_path}/i.sh'; ROLLBACK_POINT=p1; "
                                         f"kill -{sig} $$; sleep 5"], capture_output=True, text=True, timeout=30)
    assert done.returncode > 128, done
    assert (tmp_path / "called").read_text() == "--yes --no-backup p1\n"


@pytest.mark.parametrize(("system", "starts"), [("stopping", False), ("running", True)])
def test_a_rollback_while_the_container_shuts_down(tmp_path: Path, system: str, starts: bool):
    """systemd starts nothing any more then: the files go back, and the service comes with the next start."""
    text = (INSTALL / "proxer-rollback.sh").read_text().replace('\nmain "$@"', "")
    for folder in ("/opt/proxer", "/etc/proxer", "/var/lib/proxer-rollback", "/var/lib/proxer"):
        text = text.replace(f"={folder}\n", f"={tmp_path}{folder}\n")
    text = text.replace(" -C /\n", f" -C '{tmp_path}/empty'\n").replace("LOCK=/run", f"LOCK={tmp_path}")
    # it deletes folders: only those of this test
    assert not re.search(rf"^\w+=(?!{re.escape(str(tmp_path))})/|-C /$", text, re.M)
    point = tmp_path / "var/lib/proxer-rollback/p1"
    point.mkdir(parents=True)
    (point / "meta").write_text("version=0.12.0\n")
    (tmp_path / "empty").mkdir()
    subprocess.run(["tar", "-czf", point / "files.tar.gz", "-C", tmp_path / "empty", "."], check=True)
    (tmp_path / "r.sh").write_text(
        text + f"\nsystemctl() {{ echo \"$*\" >>'{tmp_path}/calls'\n"
        f"  [[ $1 != is-system-running ]] || echo {system}; }}\n"
        "sleep() { :; }\nrestore p1\n")
    done = subprocess.run(["bash", tmp_path / "r.sh"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done
    assert ("start proxer.service" in (tmp_path / "calls").read_text().splitlines()) is starts
    assert ("starts with the container" in done.stdout) is not starts


@pytest.mark.parametrize(("given", "node"), [
    ({}, "26"), ({"PROXER_NODE_MAJOR": "24"}, "24"), ({"PROXER_NODE_MAJOR": "22"}, "22"),
    # taken over from an installer before 0.24, which hands its own default on; and from one that says who chose it
    ({"PROXER_INSTALLER_REEXEC": "1", "PROXER_NODE_MAJOR": "22"}, "26"),
    ({"PROXER_INSTALLER_REEXEC": "1", "PROXER_NODE_MAJOR": "24"}, "24"),
    ({"PROXER_INSTALLER_REEXEC": "1", "PROXER_NODE_MAJOR": "22", "PROXER_NODE_CHOSEN": "yes"}, "22")])
def test_the_node_version_of_the_fetched_installer_counts(tmp_path: Path, given: dict, node: str):
    environ = {k: v for k, v in os.environ.items() if not k.startswith("PROXER_")} | given | {"PROXER_INSTALL_LIB": "1"}
    script = f"source '{INSTALL}/proxer-install.sh'; echo \"node $NODE_MAJOR\"; "
    if "PROXER_INSTALLER_REEXEC" not in given:  # what the next installer gets: the choice, never the default
        (tmp_path / "src" / "install").mkdir(parents=True)
        (tmp_path / "src" / "install" / "proxer-install.sh").write_text(
            'echo "next ${PROXER_NODE_MAJOR:-none} ${PROXER_NODE_CHOSEN:-no}"\n')
        script += f"SRC_DIR='{tmp_path}/src'; SRC_REF=main; use_release_installer"
    done = subprocess.run(["bash", "-c", script], env=environ, capture_output=True, text=True, timeout=30)
    assert f"node {node}\n" in done.stdout, done
    if "PROXER_INSTALLER_REEXEC" not in given:
        assert (f"next {node} yes" if given else "next none no") in done.stdout, done
