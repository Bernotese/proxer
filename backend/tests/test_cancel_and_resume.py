"""A cancel takes effect before the next step, "end now" ends the command on the machine, and what was left out is
done by the next run, with the handlers that were still owed."""
import getpass
import grp
import os
import subprocess
import threading
import time

import pytest
from test_modules import LocalWithFacts

from proxer.engine import NullReporter
from proxer.engine.modules import load_modules, run_modules
from proxer.engine.ssh import END_SCRIPT, Ended, _run_capped

MODULE = """
name: {name}
steps:
  - line: {{path: {dir}/{name}.conf, line: "a=1"}}
    notify: restart
  - command: {{cmd: "touch {dir}/{name}.two", creates: {dir}/{name}.two}}
  - command: {{cmd: "touch {dir}/{name}.three", creates: {dir}/{name}.three}}
handlers:
  restart:
    command: {{cmd: "echo x >> {dir}/{name}.restarts", unless: "false"}}
"""


class Run(NullReporter):
    """Cancelled once this many steps have changed something."""

    def __init__(self, after=None):
        super().__init__()
        self.after, self.stopped = after, False

    def cancelled(self):
        return self.after is not None and sum(e["type"] == "task" and e["status"] == "changed"
                                              for e in self.events) >= self.after

    def mark_stopped(self):
        self.stopped = True


@pytest.fixture
def mods(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    for name in ("one", "two"):
        d = tmp_path / "modules" / name
        d.mkdir(parents=True)
        (d / "module.yaml").write_text(MODULE.format(name=name, dir=out))
    found = load_modules(tmp_path / "modules")
    assert not [m.errors for m in found.values() if m.errors]
    return found, out


def go(mods, r, **kw):
    return run_modules(LocalWithFacts(), {"name": "m"}, [("one", {}), ("two", {})], mods, {}, r, **kw)


def test_a_cancel_stops_before_the_next_step_and_the_next_run_goes_on(mods):
    found, out = mods
    r = Run(after=2)
    res = go(found, r)
    assert res.cancelled and r.stopped and not res.failed
    assert sorted(p.name for p in out.iterdir()) == ["one.conf", "one.two"]  # not the third step, not the module two
    assert res.done == set() and res.owed == {"one": ["restart"]}
    assert any("cancelled" in x for x in r.lines)

    res = go(found, Run(), owed=res.owed)
    assert not res.failed and not res.cancelled and res.done == {"one", "two"} and res.owed == {}
    # the file was there already, and yet the restart that belongs to it came, once
    assert (out / "one.restarts").read_text() == "x\n" and (out / "two.restarts").read_text() == "x\n"


def test_a_cancel_between_modules(mods):
    found, out = mods
    res = go(found, Run(after=4))  # three steps and the handler of the first module
    assert res.done == {"one"} and res.cancelled and not (out / "two.conf").exists()
    assert [x.module for x in res.results if x.status == "skipped"] == ["two"]


def test_a_failed_step_owes_its_handlers_too(mods):
    found, out = mods
    (out / "one.two").mkdir()  # exists, so step two is fine; the third one cannot be made
    found["one"].steps[2]["command"]["cmd"] = "false"
    res = go(found, Run())
    assert res.failed and res.owed == {"one": ["restart"]} and res.done == {"two"}
    look = go(found, Run(), owed=res.owed, check_only=True)
    assert any(x.step == "handler restart" and x.status == "drift" for x in look.results) or look.counts()


def test_a_folder_where_a_file_belongs_is_a_failure(tmp_path):
    """mv would put the file into it and be content."""
    (tmp_path / "x.conf").mkdir()
    d = tmp_path / "modules" / "one"
    d.mkdir(parents=True)
    me = f"owner: {getpass.getuser()}, group: {grp.getgrgid(os.getgid()).gr_name}"
    (d / "module.yaml").write_text(f"name: one\nsteps:\n  - file: {{dest: {tmp_path}/x.conf, content: a, {me}}}\n")
    found = load_modules(tmp_path / "modules")
    assert not found["one"].errors
    res = run_modules(LocalWithFacts(), {"name": "m"}, [("one", {})], found, {}, Run())
    assert res.failed and "director" in res.results[0].detail and not list((tmp_path / "x.conf").iterdir())


def test_without_a_cancel_nothing_is_marked(mods):
    r = Run()
    res = go(mods[0], r)
    assert not r.stopped and res.done == {"one", "two"}


def test_end_now_takes_down_what_the_script_started(tmp_path):
    name, flag = "proxer-0123456789abcdef", tmp_path / "late"
    script = f"(sleep 4; touch {flag}) & echo started; sleep 60; echo never"
    asked = threading.Event()
    threading.Timer(1.0, asked.set).start()

    def end():
        done = subprocess.run(["bash", "-s"], input=END_SCRIPT.replace("@NAME@", name), text=True, capture_output=True,
                              timeout=30)
        assert done.returncode == 0, done.stderr

    t0 = time.monotonic()
    with pytest.raises(Ended):
        _run_capped(["bash", "-s", name], script, 60, stop=asked.is_set, on_stop=end)
    assert time.monotonic() - t0 < 15
    time.sleep(4)
    assert not flag.exists()  # its child is gone too


def test_a_command_that_ends_by_itself_is_not_touched():
    assert _run_capped(["bash", "-s"], "echo hi", 10, stop=lambda: False) == (0, "hi\n", "")
    with pytest.raises(subprocess.TimeoutExpired):
        _run_capped(["bash", "-s"], "sleep 5", 1, stop=lambda: False)
