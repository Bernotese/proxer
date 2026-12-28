"""The full output of a run's steps: recorded, masked, cut, read while the step goes, thrown away again."""
from __future__ import annotations

import base64
import json
import os
import threading
import time
from pathlib import Path

import pytest
from test_api import env, run  # noqa: F401 - pytest fixture
from test_modules import LocalWithFacts, Scripted, write_module

from proxer.engine import NullReporter, steplog
from proxer.engine.masking import HIDDEN, Masks
from proxer.engine.modules import load_modules, run_modules
from proxer.engine.ssh import Result
from proxer.engine.steplog import NOT_KEPT, StepLogs, Tape, recorded

PASSWORD = "correct-horse-battery"


class Kept(NullReporter):
    def __init__(self, path: Path, keep: bool = True):
        super().__init__()
        self.outputs = StepLogs(path, keep)


def go(tmp_path: Path, steps: str, conn=None, secret: str | None = None, keep: bool = True, **kw):
    write_module(tmp_path / "mods", "m", "id: m\nname: M\ninputs:\n  pw: {type: secret}\nsteps:\n" + steps)
    mods = load_modules(tmp_path / "mods")
    assert not mods["m"].errors, mods["m"].errors
    r = Kept(tmp_path / "out" / "r1.jsonl", keep)
    res = run_modules(conn or LocalWithFacts(), {"name": "web"}, [("m", {})], mods,
                      {"m": {"pw": secret}} if secret else {}, r, **kw)
    return res, r


def tasks(r: Kept) -> list[dict]:
    return [e for e in r.events if e["type"] == "task"]


def test_command_output_exit_and_time(tmp_path):
    marker = tmp_path / "there"
    res, r = go(tmp_path, f"""\
  - command: {{cmd: "true", creates: {tmp_path}}}
  - name: talk
    command: {{cmd: "echo one; echo two >&2; for i in 1 2 3 4 5 6 7 8 9; do echo line $i; done; touch {marker}",
               creates: {marker}}}
  - name: break
    command: {{cmd: "echo reason >&2; exit 3", unless: "false", env: {{TOKEN: "{{{{ inputs.pw }}}}"}}}}
""", secret=PASSWORD)
    fits, talk, broke = tasks(r)
    assert fits["status"] == "ok" and "n" not in fits and fits["seconds"] >= 0
    assert talk["status"] == "changed" and talk["output"] and broke["status"] == "failed" and broke["output"]
    out = r.outputs.read(talk["n"])
    assert "echo one" in out["command"] and out["exit"] == 0 and not out["cut"] and not out["running"]
    assert {"one", "two", "line 1", "line 9"} <= set(out["output"].splitlines())
    out = r.outputs.read(broke["n"])
    assert out["output"] == "reason" and out["exit"] == 3
    assert "# TOKEN is set" in out["command"] and PASSWORD not in json.dumps(out)
    doing = [e for e in r.events if e["type"] == "doing"]
    assert [(e["step"], e["n"]) for e in doing] == [("talk", talk["n"]), ("break", broke["n"])]
    assert os.stat(r.outputs.path).st_mode & 0o77 == 0
    assert res.failed and r.outputs.read(99) is None


def test_the_content_of_a_file_is_not_kept(tmp_path):
    import grp
    import pwd
    me, group = pwd.getpwuid(os.getuid()).pw_name, grp.getgrgid(os.getgid()).gr_name
    _, r = go(tmp_path, f"""\
  - file: {{dest: {tmp_path}/f, content: "pw={{{{ inputs.pw }}}}\\n", owner: {me}, group: {group}, mode: "0600"}}
""", secret=PASSWORD)
    assert tasks(r)[0]["status"] == "changed" and (tmp_path / "f").read_text() == f"pw={PASSWORD}\n"
    kept = r.outputs.path.read_text() if r.outputs.path.exists() else ""
    assert PASSWORD not in kept and base64.b64encode(f"pw={PASSWORD}\n".encode()).decode() not in kept


def test_secrets_never_reach_the_file(tmp_path):
    secret = "\n".join(["-----BEGIN KEY-----", "MIIabcdefghijklmnopqrstuv0123456", "QQzyxwvutsrqponmlkjihgfed987654",
                        "ab==", "-----END-----"])
    _, r = go(tmp_path, """\
  - command:
      cmd: |
        printf '%s' {{ inputs.pw | quote }}; echo
        printf 'x:%s' {{ inputs.pw | quote }} | base64 -w 24
        false
      unless: "false"
""", secret=secret)
    out = r.outputs.read(1)
    assert out["output"].count(HIDDEN) == 2 and HIDDEN in out["command"]
    text = r.outputs.path.read_text() + json.dumps(r.events) + "\n".join(r.lines)
    code = base64.b64encode(b"x:" + secret.encode()).decode()
    for piece in (*secret.splitlines()[1:3], "ab==", code[24:48], code[-len(code) % 24 - 24:]):
        assert piece not in text


def test_a_secret_too_short_to_hide_keeps_nothing(tmp_path):
    r = Kept(tmp_path / "r.jsonl")
    with recorded(LocalWithFacts(), r, Masks(["abc"]), "echo it is abc") as (wire, _):
        wire.run("echo it is abc")
    out = r.outputs.read(1)
    assert out["output"] == out["command"] == NOT_KEPT


def tape(masks: Masks, *parts: tuple[str, bytes]) -> Tape:
    t = Tape(masks)
    for stream, data in parts:
        t.feed(stream, data)
    return t


def test_lines_of_both_streams_stay_whole():
    t = tape(Masks(), ("out", b"gr\xc3"), ("err", b"warn"), ("out", b"\xbcn\n"), ("err", b"ing\n"))
    t.close()
    assert t.text() == ("grün\nwarning", False)
    t = tape(Masks(), ("out", b"\x1b[32mgreen\x1b[0m\r\n10%\r50%\r100%\nend"))
    t.close()
    assert t.text()[0] == "green\n100%\nend"


def test_a_long_output_keeps_both_ends_and_no_part_of_a_secret(monkeypatch):
    monkeypatch.setattr(steplog, "WINDOW", 4000)
    t = Tape(Masks([PASSWORD]))
    t.feed("out", b"first\n")
    for i in range(3000):
        t.feed("out", f"{i} pw={PASSWORD}\n".encode())
    t.feed("out", b"last\n")
    t.close()
    for limit in range(300, 340):  # wherever the cut is
        text, cut = t.text(limit)
        assert cut and text.startswith("first\n") and text.endswith("last") and "left out here" in text
        assert not any(PASSWORD[i:i + 6] in text for i in range(len(PASSWORD) - 6)) and len(text) < limit + 100
    # one line without an end
    t = Tape(Masks([PASSWORD]))
    for _ in range(200):
        t.feed("out", f"x{PASSWORD}".encode() * 7)
    t.close()
    text = t.text(500)[0]
    assert "correct" not in text and "battery" not in text


def test_a_running_step_shows_only_whole_lines():
    key = "first line of the key\nab\nlast line of the key"
    t = tape(Masks([key]), ("out", b"start\nfirst line of the key\nab\n"))
    assert t.text(1000, end_only=True) == ("start", False)
    t.feed("out", b"last line of the key\nnext\nhalf")
    assert t.text(1000, end_only=True) == (f"start\n{HIDDEN}\nnext", False)


def test_read_while_it_goes(tmp_path):
    r = Kept(tmp_path / "r.jsonl")
    go_on = tmp_path / "go"
    numbers: list[int] = []

    def work():
        with recorded(LocalWithFacts(), r, Masks(), "wait", numbers.append) as (wire, _):
            wire.run(f"echo begun; while [ ! -e {go_on} ]; do sleep 0.02; done; echo done")

    t = threading.Thread(target=work)
    t.start()
    try:
        for _ in range(300):
            if numbers and (out := r.outputs.read(numbers[0])) and out["output"]:
                break
            time.sleep(0.02)
        assert out["output"] == "begun" and out["running"] and out["exit"] is None and out["command"] == "wait"
    finally:
        go_on.touch()
        t.join(10)
    out = r.outputs.read(numbers[0])
    assert out["output"] == "begun\ndone" and not out["running"] and out["exit"] == 0


def test_limits_of_a_run_and_nothing_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(steplog, "RUN_LIMIT", 100)
    r = Kept(tmp_path / "r.jsonl")
    conn = Scripted([("x", Result(0, "a" * 80, ""))])
    for _ in range(2):
        with recorded(conn, r, Masks()) as (wire, _seen):
            wire.run("x")
    assert r.outputs.read(1)["output"] == "a" * 80
    assert r.outputs.read(2) == {**r.outputs.read(2), "output": "", "cut": True}
    r = Kept(tmp_path / "none.jsonl", keep=False)
    with recorded(conn, r, Masks()) as (wire, seen):
        wire.run("x")
    assert "output" not in seen and not r.outputs.path.exists()


# --- the API --------------------------------------------------------------------------------------------------
class Talks:
    """A guest on which nothing is as it should be, and whose apt has a lot to say."""
    host = "x"

    def run(self, script, timeout=900):
        if "/etc/os-release" in script:
            return Result(0, "ubuntu\n24.04\nnoble\namd64\nweb01\n2\n2048\n", "")
        return Result(0, "Reading package lists\nSetting up nginx\n" if "apt-get" in script else "", "")


@pytest.fixture
def rolled(env):  # noqa: F811
    env.main.engine.connect = lambda vm, host: Talks()
    vm = {"name": "web01", "image": "ubuntu-24.04", "network": {"mode": "static", "address": "192.0.2.10/24"},
          "modules": [{"id": "nginx"}]}
    assert env.put("/api/vms/web01", json=vm).status_code == 200
    return env, run(env, "deploy", "web01")


def test_output_over_the_api(rolled):
    c, job = rolled
    assert len(job["log_times"]) == len(job["log"]) and job["log_times"] == sorted(job["log_times"])
    apt = next(e for e in job["events"] if e["type"] == "task" and e["module"] == "nginx" and e.get("output"))
    out = c.get(f"/api/jobs/{job['id']}/output/{apt['n']}").json()
    assert "Setting up nginx" in out["output"] and out["command"].startswith("apt-get install") and out["exit"] == 0
    assert c.get(f"/api/jobs/{job['id']}/output/9999").status_code == 404
    assert c.get(f"/api/jobs/nope/output/{apt['n']}").status_code == 404
    text = c.get(f"/api/jobs/{job['id']}/stream").text
    assert f"id: {job['log_times'][0]}\ndata: {job['log'][0]}\n\n" in text


def test_outputs_go_when_they_are_old_or_their_run_is_gone(rolled):
    c, job = rolled
    f = c.main.runner.outputs_dir / f"{job['id']}.jsonl"
    stray = f.with_name("gone.jsonl")
    stray.write_text("")
    assert f.exists()
    run(c, "plan")
    assert f.exists() and not stray.exists()
    st = c.get("/api/settings").json()
    st = st.get("settings", st)
    assert st["keep_output_days"] == 30 and st["keep_runs"] == 200
    os.utime(f, (time.time() - 31 * 86400,) * 2)
    run(c, "plan")
    assert not f.exists() and c.get(f"/api/jobs/{job['id']}").status_code == 200
    s = c.main.store.load_settings()
    s.keep_output_days = 0
    c.main.store.save_settings(s)
    again = run(c, "deploy", "web01")
    assert not (f.with_name(f"{again['id']}.jsonl")).exists()


def test_a_run_from_an_older_version(rolled):
    from proxer.jobs import Job
    c, job = rolled
    old = {k: v for k, v in job.items() if k != "log_times"}
    back = Job.from_json(old)
    assert back.times == [None] * len(job["log"])
    back.log("more")
    data = back.to_json()
    assert data["log_times"][:-1] == back.times[:-1] and len(data["log_times"]) == len(data["log"])
    c.main.runner.jobs[job["id"]] = back
    assert f"id: 0\ndata: {job['log'][0]}\n" in c.get(f"/api/jobs/{job['id']}/stream").text
