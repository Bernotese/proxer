"""The model in Proxer's own container: the switch (proxer/ai/here.py), and the program that loads and runs it
(install/proxer-ai.py), with a small web server for the downloads and a script for the model. With systemd:
.github/scripts/install-test.sh."""
from __future__ import annotations

import hashlib
import http.server
import importlib.util
import io
import json
import os
import tarfile
import threading
import time
from pathlib import Path

import pytest
from test_ai import AiGuest, ai  # noqa: F401 - pytest fixture
from test_api import env, run  # noqa: F401 - pytest fixture

from proxer.ai import here as here_mod
from proxer.ai.here import Here, Spots
from proxer.engine.modules import AI_MODULE, builtin_module

ROOT = Path(__file__).resolve().parents[2]
SERVER = """#!/usr/bin/env python3
import http.server, sys
port = int(sys.argv[sys.argv.index("--port") + 1])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self): self.send_response(200); self.end_headers()
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
"""


def until(what, seconds: float = 20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if got := what():
            return got
        time.sleep(0.02)
    raise AssertionError("it did not happen")


# --- the program --------------------------------------------------------------------------------
def load_program():
    spec = importlib.util.spec_from_file_location("proxer_ai_program", ROOT / "install" / "proxer-ai.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Box:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch):
        self.p = load_program()
        self.home, self.on = tmp / "home", tmp / "run" / "on"
        self.home.mkdir()
        self.on.parent.mkdir()
        self.files: dict[str, bytes] = {"/model": os.urandom(5 << 20), "/program": self.archive(SERVER)}
        self.cut, self.asked = 0, []  # so many answers break off in the middle
        box = self

        class Web(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                data, start = box.files[self.path], 0
                box.asked.append((self.path, self.headers.get("Range")))
                if r := self.headers.get("Range"):
                    start = int(r.removeprefix("bytes=").removesuffix("-"))
                    if start >= len(data):
                        self.send_error(416)
                        return
                self.send_response(206 if start else 200)
                self.send_header("Content-Length", str(len(data) - start))
                self.end_headers()
                body = data[start:]
                if box.cut and self.path == "/model":
                    box.cut -= 1
                    body = body[:len(body) // 2]
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Web)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{self.web.server_port}"
        with http.server.HTTPServer(("127.0.0.1", 0), Web) as free:
            port = free.server_port
        options = ["--port", str(port)]
        for name, value in {"WANTED": self.on, "HOME": self.home, "MODEL_URL": url + "/model", "PORT": port,
                            "PROGRAM_URL": url + "/program", "OPTIONS": options, "PAUSE": 0.01, "LOOK": 0.02}.items():
            monkeypatch.setattr(self.p, name, value)
        monkeypatch.setattr(self.p.platform, "machine", lambda: "x86_64")
        self.monkeypatch = monkeypatch
        self.sums()

    def sums(self) -> None:
        self.monkeypatch.setattr(self.p, "MODEL_SHA256", hashlib.sha256(self.files["/model"]).hexdigest())
        self.monkeypatch.setattr(self.p, "PROGRAM_SHA256", hashlib.sha256(self.files["/program"]).hexdigest())

    def archive(self, script: str) -> bytes:
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as t:
            m = tarfile.TarInfo(f"{self.p.PROGRAM}/llama-server")
            m.size, m.mode = len(script), 0o755
            t.addfile(m, io.BytesIO(script.encode()))
        return out.getvalue()

    def start(self, mark: str = "one") -> threading.Thread:
        self.on.write_text(mark + "\n")
        t = threading.Thread(target=self.p.Runner().main, daemon=True)
        t.start()
        return t

    def said(self) -> dict:
        try:
            return json.loads((self.home / "status.json").read_text())
        except OSError:
            return {}


@pytest.fixture
def box(tmp_path, monkeypatch):
    b = Box(tmp_path, monkeypatch)
    yield b
    b.on.unlink(missing_ok=True)
    b.web.shutdown()


def test_it_loads_runs_and_deletes_the_model(box):
    box.cut = 2
    t = box.start()
    assert until(lambda: box.said().get("state") == "running")
    assert (box.home / box.p.MODEL).read_bytes() == box.files["/model"]
    ranges = [r for path, r in box.asked if path == "/model"]
    assert len(ranges) == 3 and ranges[0] is None and ranges[1] and ranges[2]  # it went on where the line broke
    assert sorted(p.name for p in box.home.iterdir()) == sorted([box.p.PROGRAM, box.p.MODEL, "status.json"])
    box.on.unlink()
    t.join(20)
    assert not t.is_alive() and not list(box.home.iterdir()) and not box.p.answers()


def test_a_wrong_file_is_not_run_and_a_new_mark_tries_again(box):
    box.monkeypatch.setattr(box.p, "MODEL_SHA256", "0" * 64)
    t = box.start()
    assert "not the one Proxer expects" in until(
        lambda: box.said().get("text") if box.said().get("state") == "failed" else "")
    assert not (box.home / box.p.MODEL).exists()
    box.sums()
    box.on.write_text("two\n")
    assert until(lambda: box.said() if box.said().get("state") == "running" else None)["mark"] == "two"
    box.on.unlink()
    t.join(20)


def test_switched_off_during_the_download(box):
    box.files["/model"] = os.urandom(64 << 20)
    box.sums()
    t = box.start()
    until(lambda: "model" in box.said().get("text", ""))
    box.on.unlink()
    t.join(20)
    assert not t.is_alive() and not list(box.home.iterdir())


def test_a_server_that_ends_at_once(box, monkeypatch):
    box.files["/program"] = box.archive("#!/bin/sh\nkill -9 $$\n")
    box.sums()
    rest = box.p.Runner.rest
    monkeypatch.setattr(box.p.Runner, "rest", lambda self, s: rest(self, min(s, 0.05)) if s == 5 else rest(self, s))
    t = box.start()
    assert "not enough memory" in until(
        lambda: box.said().get("text") if box.said().get("state") == "failed" else "")
    box.on.unlink()
    t.join(20)


ARGS = SERVER.replace("import http.server, sys", """import http.server, pathlib, sys
log = pathlib.Path(__file__).parents[1] / "args"
log.open("a").write(" ".join(sys.argv[1:]) + "\\n")""").replace(
    "self.end_headers()", "self.end_headers(); self.wfile.write(log.with_name('slots').read_bytes())")


def test_it_stays_in_memory_and_takes_more_cores(box, monkeypatch):
    def args() -> list[str]:
        return (box.home / "args").read_text().splitlines() if (box.home / "args").exists() else []
    box.files["/program"] = box.archive(ARGS)
    box.sums()
    clear = box.p.clear
    monkeypatch.setattr(box.p, "clear", lambda keep: clear(keep | {"args", "slots"} if keep else keep))
    monkeypatch.setattr(box.p.os, "sched_getaffinity", lambda _: {0, 1})
    (box.home / "slots").write_text('[{"is_processing": true}]')
    t = box.start("one")
    until(lambda: box.said().get("state") == "running")
    assert "--sleep-idle-seconds 300" in args()[-1] and args()[-1].endswith("-t 2")
    monkeypatch.setattr(box.p.os, "sched_getaffinity", lambda _: set(range(8)))
    time.sleep(0.3)
    assert len(args()) == 1  # not in the middle of an answer
    (box.home / "slots").write_text('[{"is_processing": false}]')
    until(lambda: len(args()) == 2)
    assert args()[-1].endswith("-t 4")
    box.on.write_text("two-keep\n")
    until(lambda: box.said().get("mark") == "two-keep" and box.said().get("state") == "running")
    assert len(args()) == 3 and "--sleep-idle-seconds" not in args()[-1]
    box.on.unlink()
    t.join(20)
    assert not list(box.home.iterdir())


def test_another_processor(box, monkeypatch):
    monkeypatch.setattr(box.p.platform, "machine", lambda: "aarch64")
    t = box.start()
    assert "aarch64" in until(lambda: box.said().get("text", ""))
    assert not box.asked
    box.on.unlink()
    t.join(20)


def test_program_and_module_have_the_same_versions():
    p, module = load_program(), (Path(builtin_module(AI_MODULE).path) / "module.yaml").read_text()
    for value in (p.PROGRAM_URL, p.PROGRAM_SHA256, p.MODEL_URL, p.MODEL_SHA256, p.PROGRAM, p.MODEL):
        assert value in module
    command = next(line for line in module.splitlines() if "ExecStart=" in line)
    options = " ".join([*p.OPTIONS, *p.IDLE])
    for part in ("--jinja", "-c 8192", "-np 1", "--no-ui", "--offline", "--host 127.0.0.1", "--sleep-idle-seconds 300"):
        assert part in command and part in options
    from proxer.ai.model import PORT
    assert p.PORT == PORT and p.KEEP == here_mod.KEEP


# --- the switch ---------------------------------------------------------------------------------
def spots(tmp: Path, free_mb: int = 2500, total_mb: int = 3072) -> Spots:
    s = Spots(run=tmp / "ai-run", state=tmp / "ai-state", unit=tmp / "proxer-ai.path", meminfo=tmp / "meminfo")
    s.run.mkdir()
    s.state.mkdir()
    s.unit.symlink_to("/dev/null")
    s.meminfo.write_text(f"MemTotal: {total_mb * 1024} kB\nMemAvailable: {free_mb * 1024} kB\n")
    return s


@pytest.fixture(autouse=True)
def _amd64(monkeypatch):
    monkeypatch.setattr(here_mod.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(here_mod.shutil, "disk_usage", lambda p: type("U", (), {"free": 5 * here_mod.GIB})())


def say(h: Here, state: str, text: str = "") -> None:
    (h.spots.state / "status.json").write_text(json.dumps({"mark": h._mark(), "state": state, "text": text}))


def test_too_small(tmp_path, monkeypatch):
    h = Here(lambda: 120, spots(tmp_path, free_mb=1500, total_mb=2048))
    assert h.blocked()["command"] == "pct set 120 --memory 3072" and "1.5 GB" in h.blocked()["text"]
    h.spots.meminfo.write_text(f"MemTotal: {4096 * 1024} kB\nMemAvailable: {1000 * 1024} kB\n")
    assert h.blocked()["command"] == "pct set 120 --memory 5120"
    h.spots.meminfo.write_text(f"MemTotal: {3072 * 1024} kB\nMemAvailable: {2500 * 1024} kB\n")
    assert h.blocked() is None
    monkeypatch.setattr(here_mod.shutil, "disk_usage", lambda p: type("U", (), {"free": here_mod.GIB})())
    assert h.blocked()["command"] == "pct resize 120 rootfs +4G"
    (h.spots.state / "x.gguf").touch()  # it is there already
    assert h.blocked() is None
    h.spots.unit.unlink()
    assert "not installed" in h.blocked()["text"]
    assert Here(lambda: None, h.spots)._pct("set ID --memory 1") == "pct set ID --memory 1"


def test_states(tmp_path):
    h = Here(spots=spots(tmp_path))
    h.start(False)
    assert h.status()[0] == "failed"  # wanted in the settings, but not asked for
    h.start(True)
    first = h._mark()
    assert first and h.status()[0] == "starting"
    h.start(True)  # Proxer restarts: the model is not
    assert h._mark() == first
    say(h, "loading", "Downloading the model, 3 %")
    assert h.status() == ("starting", "Downloading the model, 3 %")
    say(h, "running")
    assert h.status()[0] == "running"
    h.on()
    assert h.status()[0] == "starting"  # what was said belongs to the mark before
    os.utime(h._file, (time.time() - 100,) * 2)
    assert h.status()[0] == "failed" and "systemctl status" in h.status()[1]
    h.start(False)
    assert not h._file.exists()


def test_the_mark_says_that_it_stays_in_memory(tmp_path):
    h = Here(spots=spots(tmp_path))
    h.start(True, True)
    first = h._mark()
    assert first.endswith("-keep")
    h.start(True, True)
    assert h._mark() == first
    h.start(True, False)
    assert h._mark() and not h._mark().endswith("-keep")


def test_slow(tmp_path, monkeypatch):
    asked = []
    h = Here(lambda: asked.append(1), spots(tmp_path))  # Proxmox does not say which container it is
    monkeypatch.setattr(here_mod.os, "sched_getaffinity", lambda _: {0, 1})
    assert "2 cores" in h.slow()["text"] and h.slow()["command"] == "pct set ID --cores 4"
    assert len(asked) == 1  # and is not asked with every look
    h._id = 120
    assert h.slow()["command"] == "pct set 120 --cores 4"
    monkeypatch.setattr(here_mod.os, "sched_getaffinity", lambda _: set(range(4)))
    assert h.slow() is None


class Direct:
    """The model on 127.0.0.1."""
    def __init__(self, c, monkeypatch):
        self.ok, self.asked = True, []
        monkeypatch.setattr(c.main.ask_model, "_here", self)

    def __call__(self, method, path, body, timeout):
        if method == "GET":
            return "{}\n" + ("200" if self.ok else "503")
        self.asked.append(json.loads(body))
        return json.dumps({"choices": [{"message": {"content": "Hello."}}]}) + "\n200"


def test_on_and_off(env, tmp_path, monkeypatch):  # noqa: F811
    c, h = env, env.main.ai_switch.here
    monkeypatch.setattr(h, "spots", spots(tmp_path, free_mb=900, total_mb=2048))
    monkeypatch.setattr(h, "container", lambda: 120)
    monkeypatch.setattr(h, "_id", None)
    model = Direct(c, monkeypatch)
    got = c.get("/api/ai").json()
    assert got["state"] == "off" and got["blocked"]["command"] == "pct set 120 --memory 3072"
    r = c.post("/api/ai/on")
    assert r.status_code == 409 and "pct set 120" in r.json()["detail"]
    assert c.get("/api/ai?check=false").json()["enabled"] is False
    h.spots.meminfo.write_text(f"MemTotal: {3072 * 1024} kB\nMemAvailable: {2500 * 1024} kB\n")
    r = c.post("/api/ai/on")
    assert r.status_code == 200 and r.json()["state"] == "starting", r.text
    assert c.get("/api/vms").json() == []  # no machine is made
    assert not c.main.runner.jobs
    say(h, "running")
    assert c.get("/api/ai").json()["state"] == "ready"
    c.post("/api/ai/chat", json={"text": "hi"})
    until(lambda: not c.get("/api/ai/chat").json()["busy"])
    assert c.get("/api/ai/chat").json()["entries"][-1]["text"] == "Hello." and model.asked
    monkeypatch.setattr(here_mod.os, "sched_getaffinity", lambda _: {0, 1})
    assert c.get("/api/ai").json()["slow"]["command"] == "pct set 120 --cores 4"
    before = h._mark()
    got = c.post("/api/ai/keep", json={"keep": True}).json()
    assert got["keep_loaded"] and got["state"] == "starting" and h._mark() != before and h._mark().endswith("-keep")
    before = h._mark()
    c.post("/api/ai/keep", json={"keep": True})
    assert h._mark() == before  # nothing new: the model is not started anew
    c.post("/api/ai/off")
    assert c.post("/api/ai/keep", json={"keep": False}).status_code == 409
    assert c.post("/api/ai/on").json()["keep_loaded"] and h._mark().endswith("-keep")  # it is remembered
    say(h, "running")
    assert c.post("/api/ai/off").json()["state"] == "off" and not h._file.exists()
    assert c.post("/api/ai/chat", json={"text": "hi"}).status_code == 409


def test_move_from_the_machine_of_033(ai, tmp_path, monkeypatch):  # noqa: F811
    c, h = ai, ai.main.ai_switch.here
    monkeypatch.setattr(h, "spots", spots(tmp_path, free_mb=900, total_mb=2048))
    monkeypatch.setattr(h, "container", lambda: 120)
    Direct(c, monkeypatch)
    assert c.get("/api/ai").json()["state"] == "ready"  # goes on over SSH after the update
    assert c.post("/api/ai/on").status_code == 409
    assert c.get("/api/ai").json()["machine"] == "proxer-ai"  # no room: nothing has changed
    h.spots.meminfo.write_text(f"MemTotal: {3072 * 1024} kB\nMemAvailable: {2500 * 1024} kB\n")
    got = c.post("/api/ai/on").json()
    assert (got["enabled"], got["machine"], got["old_machine"]) == (True, None, "proxer-ai")
    until(lambda: c.get("/api/ai").json()["run"] is None)  # the run that stops it
    assert c.get("/api/vms/proxer-ai").json()["vm"]["started"] is False  # stopped, and still there
    store = c.main.store
    assert AI_MODULE not in [x[0] for x in store.selections(store.try_vm("proxer-ai"))]
    say(h, "running")
    assert c.get("/api/ai").json()["state"] == "ready"
    assert c.post("/api/machines/proxer-ai/rename", json={"name": "brain"}).status_code == 200
    assert c.get("/api/ai").json()["old_machine"] == "brain"
    assert c.delete("/api/vms/brain").status_code == 200
    got = c.get("/api/ai").json()
    assert got["old_machine"] is None and got["enabled"]


def test_switch_off_the_machine_of_033(ai, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai.main.ai_switch.here, "spots", spots(tmp_path))
    assert ai.post("/api/ai/off").json()["state"] in ("stopping", "off")
    until(lambda: ai.get("/api/ai").json()["state"] == "off")
    got = ai.get("/api/ai").json()
    assert got["machine"] == "proxer-ai"
    assert ai.get("/api/vms/proxer-ai").json()["vm"]["started"] is False


def test_the_own_container(env, monkeypatch):  # noqa: F811
    m = env.main
    rows = [{"type": "lxc", "vmid": 120, "name": "px", "tags": "proxer"},
            {"type": "lxc", "vmid": 121, "name": "px", "tags": "proxer-ct;web"},
            {"type": "qemu", "vmid": 122, "name": "px", "tags": "proxer"}]

    class C:
        def get(self, *a, **k):
            return rows

        def close(self):
            pass
    monkeypatch.setattr(m.status, "client", lambda *a, **k: C())
    monkeypatch.setattr(m.socket, "gethostname", lambda: "px")
    assert m._own_container() == 120
    rows.append({"type": "lxc", "vmid": 123, "name": "px", "tags": "a;proxer"})
    assert m._own_container() is None
