"""The checks of a module in few SSH calls instead of one per question.

A step's ``check`` asks the guest with small scripts and draws its own conclusions. That stays as it is: the
steps get a connection (``Bundle``) that, when a script is asked for whose answer it does not have, also sends the
scripts the next steps are about to ask for. Every script runs in a bash of its own, so a cd, an export, an exit or
``set -e`` stays inside it, and the answer is what the script alone would have given: exit code, stdout, stderr.

What keeps the result the same as with single calls:

* An answer counts only until something is changed on the guest (``changed``). After that it is asked again.
* In a run that changes things, a guard somebody wrote (``unless``, ``onlyif``) is asked only when every step before it
  is known to be fine: it may rely on them, or wait for a service they set up.
* The answer to such a guard is for one step. Another step with the same one asks again.
* An answer that is missing (cut off, too slow, no answer at all) is asked for by itself, as before.
"""
from __future__ import annotations

import base64
import binascii
import logging
import secrets
from collections.abc import Callable, Iterable

from .ssh import Connection, Result
from .steps import Step

log = logging.getLogger(__name__)

MAX_BYTES = 256 * 1024  # of the scripts in one call
MAX_SCRIPTS = 200
SLOW = 60  # seconds: a script that takes longer is cut and then asked by itself, with the usual timeout
BUDGET = 300  # seconds after which a call starts no further script

# $1 = number, $2 = the script in base64, $3 = the outcome (ok, fail) after which the rest is not asked any more.
# One line per answer: mark, number, stdout + "\n" + exit code, stderr (both base64), a dot. Nothing touches the disk.
ASK = r"""
exec 4>&1
ask() {
  [ "$SECONDS" -lt @BUDGET@ ] || exit 0
  printf '%s %s ' '@MARK@' "$1"
  local err rc
  err=$(set -o pipefail; { {
    printf '%s' "$2" | base64 -d | timeout -k 5 @SLOW@ bash -s 2>&3 3>&- 4>&-
    rc=${PIPESTATUS[2]}; printf '\n%s' "$rc"; exit "$rc"; } | base64 -w0 >&4; } 3>&1 | base64 -w0)
  rc=$?
  printf ' %s .\n' "${err:--}"
  case "$3:$rc" in ?*:124|?*:137|ok:0) exit 0;; ok:*|fail:0|:*) ;; *) exit 0;; esac
}
"""
CUT = (124, 137)  # exit codes of `timeout`


class _Unknown(Exception):
    """The check needs an answer that is not there yet."""


class _Known:
    """A connection that has only the answers so far."""

    def __init__(self, host: str, answers: dict[str, Result]):
        self.host, self.answers = host, answers
        self.missing = self.last = ""
        self.used = False

    def run(self, script: str, timeout: float = 900) -> Result:
        self.last = script
        if script not in self.answers:
            self.missing = script
            raise _Unknown
        self.used = True
        return self.answers[script]


def pack(scripts: Iterable[tuple[str, str]], mark: str) -> str:
    """One script that runs these ones; each comes with the outcome that ends the call ("" = none)."""
    head = ASK.replace("@MARK@", mark).replace("@SLOW@", str(SLOW)).replace("@BUDGET@", str(BUDGET))
    return head + "".join(f"ask {n} {base64.b64encode(s.encode()).decode()} '{stop}'\n"
                          for n, (s, stop) in enumerate(scripts)) + "exit 0\n"


def unpack(out: str, mark: str) -> dict[int, Result]:
    """The complete answers in what the guest printed."""
    found: dict[int, Result] = {}
    for line in out.split("\n"):
        parts = line.split(" ")
        if len(parts) != 5 or parts[0] != mark or parts[4] != "." or not parts[1].isdigit():
            continue
        try:
            text = base64.b64decode(parts[2], validate=True)
            err = b"" if parts[3] == "-" else base64.b64decode(parts[3], validate=True)
            body, end, rc = text.rpartition(b"\n")
            if not end or not rc.isdigit() or int(rc) > 255:
                continue
            found[int(parts[1])] = Result(int(rc), body.decode(errors="replace"), err.decode(errors="replace"))
        except (binascii.Error, ValueError):
            continue
    return found


class Bundle:
    """The connection the checks of one module use. ``ahead``: the step that is being checked and the ones after it,
    as far as they can be told now; None stands for one that cannot."""

    def __init__(self, conn: Connection, ahead: Callable[[], Iterable[Step | None]], check_only: bool):
        self.conn, self.host = conn, conn.host
        self.ahead, self.check_only = ahead, check_only
        self.answers: dict[str, Result] = {}
        self.once: set[str] = set()  # answers of guards: each is for one step
        self.single: set[str] = set()  # too slow to be asked with others
        self.off = False
        self.room = MAX_SCRIPTS

    def changed(self) -> None:
        """Something was changed on the guest: no answer counts any more. The next step may well change something
        too, so the calls start small again."""
        self.answers.clear()
        self.room = 1

    def run(self, script: str, timeout: float = 900) -> Result:
        if script not in self.answers and script not in self.single and not self.off:
            self._ask(script)
        if script not in self.answers:
            return self.conn.run(script, timeout)
        return self.answers.pop(script) if script in self.once else self.answers[script]

    def _ask(self, script: str) -> None:
        room, self.room = self.room, min(self.room * 4, MAX_SCRIPTS)
        wanted = self._wanted(script, room) if room > 1 else {}
        if len(wanted) < 2:
            return
        mark = secrets.token_hex(8)
        r = self.conn.run(pack(wanted.items(), mark))
        got = unpack(r.out, mark)
        if not got:
            log.debug("%s: no answer to %d checks in one call (exit %d), asking one by one", self.host, len(wanted),
                      r.rc)
            self.off = True
        for n, s in enumerate(wanted):
            if n in got and got[n].rc in CUT:
                self.single.add(s)
            elif n in got:
                self.answers[s] = got[n]

    def _wanted(self, script: str, room: int) -> dict[str, str]:
        """``script`` and what can be asked with it, in order, with the outcome that makes the rest useless."""
        wanted: dict[str, str] = {}
        size = 0
        guards: set[str] = set()
        sure = True  # every step so far is fine, or the call ends where one is not
        for n, step in enumerate(self.ahead()):
            if step is None:
                sure = False
                continue
            known, diff, open_ = _Known(self.host, self.answers), None, False
            try:
                diff = step.check(known)
            except _Unknown:
                open_ = True
            except Exception:  # noqa: BLE001 - the step will fail when it is its turn, and nothing follows
                break
            if step.changes_on:
                if known.last in guards:
                    break  # the same guard once more ("is it up now?"): the second step gets an answer of its own
                guards.add(known.last)
            if not open_:
                if diff is not None and not self.check_only:
                    break  # it will be changed: what comes after it is asked then
                continue
            stop = "" if self.check_only else step.changes_on
            if stop and not sure and n:
                continue
            sure = sure and bool(stop)
            for s in (known.missing, *step.more()):
                if s in wanted or s in self.answers or s in self.single:
                    continue
                size += len(s.encode())
                if wanted and (size > MAX_BYTES or len(wanted) >= room):
                    return wanted
                wanted[s] = stop
                if step.changes_on:
                    self.once.add(s)
            if known.used and not self.check_only:
                break  # it differs, this only asks how: it will be changed
        return wanted if script in wanted else {}
