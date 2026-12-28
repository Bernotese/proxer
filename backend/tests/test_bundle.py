"""The checks of a module in few SSH calls: the same results as one by one, and how many calls it takes."""
from __future__ import annotations

import base64
import getpass
import grp
import os
from pathlib import Path

import pytest

from proxer.engine import bundle
from proxer.engine.bundle import Bundle, pack, unpack
from proxer.engine.modules import load_modules, run_modules
from proxer.engine.ssh import LocalConnection, Result

ME, MINE = getpass.getuser(), grp.getgrgid(os.getgid()).gr_name


class Guest(LocalConnection):
    """This machine; keeps every script. ``broken``: what it does to an answer of several checks."""

    def __init__(self, broken=None):
        self.scripts: list[str] = []
        self.broken = broken

    def run(self, script: str, timeout: float = 900) -> Result:
        if "cloud-init" in script:
            return Result(0, "debian\n13\ntrixie\namd64\nguest\n2\n2048\n[]\n", "")
        self.scripts.append(script)
        if self.broken and "\nask 0 " in script:
            return self.broken(super().run(script, timeout))
        return super().run(script, timeout)


class Log:
    def __init__(self):
        self.lines: list = []

    def log(self, line: str) -> None:
        self.lines.append(line)

    def event(self, etype: str, **data) -> None:
        data.pop("seconds", None)  # never the same twice
        self.lines.append((etype, data))


def run(tmp_path: Path, steps: str, guest: Guest | None = None, check_only: bool = True, handlers: str = "",
        **kw):
    folder = tmp_path / "modules" / "m"
    (folder / "templates").mkdir(parents=True, exist_ok=True)
    text = "id: m\nname: M\nversion: 1.0.0\ndescription: test\nsteps:\n" + steps
    text += handlers and "handlers:\n" + handlers
    (folder / "module.yaml").write_text(text.replace("ROOT", str(tmp_path / "root")).replace("ME", ME)
                                        .replace("MINE", MINE))
    (tmp_path / "root").mkdir(exist_ok=True)
    mods = load_modules(tmp_path / "modules")
    assert not mods["m"].errors, mods["m"].errors
    guest, log = guest or Guest(), Log()
    res = run_modules(guest, {"name": "guest"}, [("m", {})], mods, {}, log, check_only=check_only, **kw)
    assert not res.error
    return [r.to_dict() for r in res.results], guest, log.lines


@pytest.fixture
def system(tmp_path, monkeypatch):
    """systemctl and dpkg-query as small scripts: a.service runs and is enabled, b.service neither; curl is there."""
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "systemctl").write_text('#!/bin/bash\ncase "$*" in *a.service) exit 0;; *) exit 3;; esac\n')
    (folder / "dpkg-query").write_text('#!/bin/bash\n[ "${@: -1}" = curl ] && echo installed || exit 1\n')
    for f in folder.iterdir():
        f.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")


FINE = """
  - package: {name: [curl]}
  - directory: {path: ROOT/etc, owner: ME, group: MINE}
  - file: {dest: ROOT/etc/a, content: "one\\n", owner: ME, group: MINE}
  - line: {path: ROOT/etc/a, line: one, regexp: "^on"}
  - service: {name: a.service, enabled: true}
  - command: {cmd: "false", creates: ROOT/etc/a}
  - command: {cmd: "false", unless: "grep -q one ROOT/etc/a"}
  - command: {cmd: "false", onlyif: "test -e ROOT/none"}
"""
DRIFT = """
  - package: {name: [curl, jq]}
  - directory: {path: ROOT/etc, owner: ME, group: MINE, mode: "0700"}
  - file: {dest: ROOT/etc/a, content: "two\\n", owner: ME, group: MINE}
  - file: {dest: ROOT/etc/b, content: "two\\n", owner: ME, group: MINE}
  - file: {dest: ROOT/etc/none, content: "x"}
  - file: {dest: ROOT/etc/a, state: absent}
  - line: {path: ROOT/etc/a, line: one, regexp: "^."}
  - line: {path: ROOT/etc/b, line: "it's $HOME `id`"}
  - line: {path: ROOT/etc/b, line: b, state: absent}
  - download: {url: "http://127.0.0.1/x", dest: ROOT/etc/a, sha256: abc}
  - service: {name: b.service, enabled: true}
  - service: {name: a.service, state: stopped, enabled: false}
  - service: {name: a.service, state: restarted}
  - user: {name: ME, groups: [nobody-has-this]}
  - user: {name: nobody-has-this}
  - command: {cmd: "true", creates: ROOT/none}
  - command: {cmd: "true", unless: "set -e; cd /; export A=1; false; true"}
  - command: {cmd: "true", unless: 'test -z "${A:-}" && test "$PWD" != / && exit 0'}
  - command: {cmd: "true", unless: "exit 7"}
  - command: {cmd: "true", onlyif: "cat; echo never"}
  - command: {cmd: "true", onlyif: "kill -9 $$"}
  - command: {cmd: "true", onlyif: "echo $X; echo oops >&2", env: {X: "a b"}, chdir: ROOT}
  - command: {cmd: "true"}
  - {when: "'x' in item", loop: [x1, y1, x2], command: {cmd: "true", creates: "ROOT/{{ item }}"}}
  - {when: "registered.nothing is defined", command: {cmd: "true", unless: "false"}}
"""


def etc(tmp_path: Path) -> None:
    (tmp_path / "root/etc").mkdir(parents=True, exist_ok=True)
    (tmp_path / "root/etc").chmod(0o755)
    for name, text in (("a", "one\n"), ("b", "b\nc\n")):
        (tmp_path / "root/etc" / name).write_text(text)
        (tmp_path / "root/etc" / name).chmod(0o644)


@pytest.fixture
def one_by_one(monkeypatch):
    """What a run does without the bundle."""
    def go(*a, **kw):
        with monkeypatch.context() as m:
            m.setattr(Bundle, "run", lambda self, script, timeout=900: self.conn.run(script, timeout))
            return run(*a, **kw)
    return go


@pytest.mark.parametrize("steps", [FINE, DRIFT])
def test_a_check_finds_the_same_as_one_by_one(tmp_path, system, one_by_one, steps):
    etc(tmp_path)
    before = one_by_one(tmp_path, steps)
    after = run(tmp_path, steps)
    assert after[0] == before[0] and after[2] == before[2]
    assert len(after[1].scripts) < len(before[1].scripts)


def test_how_many_calls_a_module_takes(tmp_path, system, one_by_one):
    etc(tmp_path)
    assert len(one_by_one(tmp_path, FINE)[1].scripts) == 10
    assert len(run(tmp_path, FINE)[1].scripts) == 1  # a check, a drift check
    assert len(one_by_one(tmp_path, FINE, check_only=False)[1].scripts) == 10
    assert len(run(tmp_path, FINE, check_only=False)[1].scripts) == 2  # the guards wait for the rest
    assert len(one_by_one(tmp_path, DRIFT)[1].scripts) == 28
    # the second call: how the two files differ; the third: a guard that was killed, as one that is too slow would be
    assert len(run(tmp_path, DRIFT)[1].scripts) == 3


CHANGES = """
  - directory: {path: ROOT/new, owner: ME, group: MINE}
  - {register: made, notify: [tell], file: {dest: ROOT/new/a, content: "one\\n", owner: ME, group: MINE}}
  - {when: registered.made is defined, command: {cmd: "echo made >> ROOT/log", unless: "grep -q made ROOT/log"}}
  - file: {dest: ROOT/new/a, content: "one\\n", owner: ME, group: MINE}
  - command: {cmd: "echo x > ROOT/new/b", creates: ROOT/new/b}
  - command: {cmd: "echo twice >> ROOT/log", creates: ROOT/new/b}
  - line: {path: ROOT/new/b, line: "y", regexp: "^x"}
  - command: {cmd: "echo z > ROOT/new/b", unless: "grep -q z ROOT/new/b"}
  - line: {path: ROOT/new/b, line: "z"}
  - {loop: [1, 2, 1, 3], command: {cmd: "echo {{ item }} >> ROOT/log", unless: "grep -q {{ item }} ROOT/log"}}
  - command: {cmd: "rm ROOT/new/b", onlyif: "test -e ROOT/new/b"}
  - command: {cmd: "echo again > ROOT/new/b", creates: ROOT/new/b}
"""
TELL = '  tell: {command: {cmd: "echo told >> ROOT/log"}}\n'


def test_a_run_that_changes_things_does_the_same(tmp_path, one_by_one):
    """Every step here has another answer than it had at the start, because of a step before it."""
    def state(folder: Path) -> dict:
        return {str(p.relative_to(folder)): p.read_text() for p in sorted((folder / "root").rglob("*")) if p.is_file()}

    out = {}
    for name, go in (("old", one_by_one), ("new", run)):
        folder = tmp_path / name
        folder.mkdir()
        results = [go(folder, CHANGES, check_only=False, handlers=TELL) for _ in range(2)]
        out[name] = state(folder), [[(r["step"].replace(str(folder), ""), r["status"],
                                      r["detail"].replace(str(folder), "")) for r in res[0]] for res in results]
    assert out["new"] == out["old"]
    assert out["new"][0]["root/log"].split()[:4] == ["made", "1", "2", "3"]


def test_a_guard_is_not_asked_before_the_steps_it_may_rely_on(tmp_path):
    seen = tmp_path / "root/seen"
    steps = f"""
  - directory: {{path: ROOT/new, owner: ME, group: MINE}}
  - command: {{cmd: "touch ROOT/new/x", unless: "echo one $(ls ROOT) >> {seen}; test -e ROOT/new/x"}}
  - command: {{cmd: "touch ROOT/new/y", unless: "echo two $(ls ROOT/new) >> {seen}; test -e ROOT/new/y"}}
"""
    run(tmp_path, steps, check_only=False)
    assert seen.read_text() == "one new\ntwo x\n"  # `seen` itself is there from the first redirection on
    seen.write_text("")
    _, guest, _ = run(tmp_path, steps, check_only=False)
    assert seen.read_text().splitlines() == ["one new seen", "two x y"]
    assert len(guest.scripts) == 2


def test_the_first_guard_that_wants_a_change_ends_the_call(tmp_path):
    seen = tmp_path / "root/seen"
    steps = "".join(f'  - command: {{cmd: "true", {how}: "echo {n} >> {seen}; {end}"}}\n'
                    for n, (how, end) in enumerate([("unless", "true"), ("onlyif", "false"), ("unless", "false"),
                                                    ("onlyif", "true"), ("unless", "true")]))
    run(tmp_path, steps, check_only=False)
    assert seen.read_text().split() == ["0", "1", "2", "3", "4"]  # each once, and in order


def test_the_same_guard_twice_gets_two_answers(tmp_path):
    """A guard is asked for the step it belongs to: what it looks at may change by itself."""
    guard = "echo x >> ROOT/n; test $(wc -l < ROOT/n) -lt 2"
    steps = "".join(f'  - command: {{cmd: "true", unless: "{guard}"}}\n' for _ in range(2))
    assert [r["status"] for r in run(tmp_path, steps)[0]] == ["ok", "drift"]
    (tmp_path / "root/n").unlink()
    assert [r["status"] for r in run(tmp_path, steps, check_only=False)[0]] == ["ok", "changed"]


def test_a_repeated_guard_with_the_other_meaning_ends_the_call(tmp_path):
    steps = """
  - command: {cmd: "false", unless: "true"}
  - command: {cmd: "touch ROOT/up", onlyif: "true"}
  - command: {cmd: "false", unless: "echo asked >> ROOT/seen; test -e ROOT/up"}
"""
    results, _, _ = run(tmp_path, steps, check_only=False)
    assert [r["status"] for r in results] == ["ok", "changed", "ok"]
    assert (tmp_path / "root/seen").read_text() == "asked\n"  # not before the service was there


def test_an_answer_needs_its_exit_code():
    def line(text: bytes) -> str:
        return f"mark 0 {base64.b64encode(text).decode()} - .\n"

    assert unpack(line(b"\n0"), "mark") == {0: Result(0, "", "")}
    for bad in (b"0", b"\n", b"\n-1", b"\n256", b"\nx"):
        assert unpack(line(bad), "mark") == {}


@pytest.mark.parametrize("broken", [
    lambda r: Result(255, "", "Connection closed"),
    lambda r: Result(0, "", ""),
    lambda r: Result(1, r.out[:len(r.out) // 2], "output larger than 32 MiB: stopped"),
    lambda r: Result(0, r.out.replace("=", "*"), ""),
])
def test_an_answer_that_is_missing_is_asked_for_by_itself(tmp_path, system, one_by_one, broken):
    etc(tmp_path)
    assert run(tmp_path, DRIFT, Guest(broken))[0] == one_by_one(tmp_path, DRIFT)[0]


def test_without_an_answer_it_does_not_try_again(tmp_path, system):
    etc(tmp_path)
    _, guest, _ = run(tmp_path, FINE, Guest(lambda r: Result(127, "", "bash: base64: command not found")))
    assert sum("\nask 0 " in s for s in guest.scripts) == 1 and len(guest.scripts) == 11


def test_a_slow_check_is_asked_by_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(bundle, "SLOW", 1)
    steps = """
  - command: {cmd: "true", unless: "exec 9<>ROOT/pipe; read -r -t 2 -u 9 _ || true"}
  - command: {cmd: "true", creates: ROOT}
"""
    (tmp_path / "root").mkdir()
    os.mkfifo(tmp_path / "root/pipe")
    results, guest, _ = run(tmp_path, steps)
    assert [r["status"] for r in results] == ["ok", "ok"]
    assert ["\nask 0 " in s for s in guest.scripts] == [True, False]


def test_output_comes_back_as_it_was():
    scripts = ["printf 'a\\n\\n'", "printf 'x' >&2; exit 3", "true", "echo '} \"$3\" .'; echo 'ä ö' >&2",
               "head -c 300000 /dev/zero | tr '\\0' z", "cat"]
    alone = [LocalConnection().run(s) for s in scripts]
    got = unpack(LocalConnection().run(pack([(s, "") for s in scripts], "mark")).out, "mark")
    assert [got[n] for n in range(len(scripts))] == alone


def test_a_long_module_takes_several_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(bundle, "MAX_SCRIPTS", 10)
    steps = "".join(f"  - command: {{cmd: 'true', creates: ROOT/{n}}}\n" for n in range(25))
    results, guest, _ = run(tmp_path, steps)
    assert len(results) == 25 and len(guest.scripts) == 3
    monkeypatch.setattr(bundle, "MAX_BYTES", 1)
    assert len(run(tmp_path, steps)[1].scripts) == 25


def test_looking_ahead_reads_no_secret(tmp_path):
    """A secret that a later step would generate must not be there when the run stops before it."""
    class Vault:
        made: list[str] = []

        def exists(self, name):
            return name in self.made

        def ensure(self, name, **_):
            self.made.append(name)
            return "generated-value"

        def entry(self, name, *_, **__):
            return {"value": "generated-value"}

    steps = """
  - command: {cmd: "exit 1", creates: ROOT/none}
  - file: {dest: ROOT/a, content: "{{ secret('later', generate=true) }}"}
"""
    results, _, _ = run(tmp_path, steps, check_only=False, vault=Vault())
    assert [r["status"] for r in results] == ["failed"] and Vault.made == []
