"""What the steps of a run did in full: the command, everything it printed, how it ended.

The log of a run has one line per step and its events the reason of a failure. This is the rest, in a file of its own
per run (``.proxer/run-output/<run>.jsonl``, one line per step), read only when somebody opens a step. While a step
goes, what it has printed so far can be read too. Nothing is written or shown that did not go through the masks of the
run, and a text is cut only after that, so a cut never leaves half a secret behind.
"""
from __future__ import annotations

import codecs
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import Reporter
from .masking import Masks
from .ssh import Connection, Result

log = logging.getLogger(__name__)

STEP_LIMIT = 256 * 1024  # characters kept of one step: its beginning and its end
RUN_LIMIT = 8 * 2**20  # of one run; the steps after that are listed without their output
WINDOW = 2**20  # characters held at each end before masking and cutting
COMMAND_LIMIT = 16 * 1024
LIVE = 64 * 1024  # of a step that is going, its end
_CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b.|"
                      r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
END = "@@proxer-rc"  # the line in which the commands of a job step say how they ended (freesteps.py)
NOT_KEPT = "not kept: a secret of this step is too short to be hidden in it"


def _clean(text: str) -> str:
    """Without colours, and of a line that was written over itself (a progress bar) only what stood there last."""
    text = _CONTROL.sub("", text.replace("\r\n", "\n"))
    if END in text:
        text = re.sub(rf"\n?^{END} \d*\n?", "", text, flags=re.M)
    return "\n".join(ln.rstrip("\r").rpartition("\r")[2] for ln in text.split("\n")) if "\r" in text else text


class Tape:
    """What a step prints, in the order it came, line by line. In the middle of a very long output lines are dropped."""

    def __init__(self, masks: Masks):
        self.masks = masks
        self.command = ""
        self._lock = threading.Lock()
        self._head: list[str] = []
        self._tail: list[str] = []
        self._size = [0, 0]
        self.dropped = 0  # characters
        self._open = {"out": "", "err": ""}  # the line each stream is in the middle of
        self._decoders = {k: codecs.getincrementaldecoder("utf-8")("replace") for k in self._open}

    def feed(self, stream: str, data: bytes) -> None:
        with self._lock:
            text = self._open[stream] + self._decoders[stream].decode(data)
            whole, sep, self._open[stream] = text.rpartition("\n")
            if sep:
                self._add(whole + "\n")
            if len(self._open[stream]) > WINDOW // 4:  # a line without an end
                self._add(self._open[stream])
                self._open[stream] = ""

    def close(self) -> None:
        with self._lock:
            for k, text in self._open.items():
                if text:
                    self._add(text + "\n")
                self._open[k] = ""

    def _add(self, text: str) -> None:
        if not self._tail and self._size[0] < WINDOW:
            self._head.append(text)
            self._size[0] += len(text)
            return
        self._tail.append(text)
        self._size[1] += len(text)
        while len(self._tail) > 1 and self._size[1] - len(self._tail[0]) > WINDOW:
            gone = len(self._tail.pop(0))
            self._size[1] -= gone
            self.dropped += gone

    def text(self, limit: int = STEP_LIMIT, end_only: bool = False) -> tuple[str, bool]:
        """(the output, whether something was left out). ``end_only``: of a step that is still going, whose last line
        may be half there."""
        with self._lock:
            head, tail, dropped = "".join(self._head), "".join(self._tail), self.dropped
        if self.masks.weak:
            return (NOT_KEPT if head else ""), False
        if end_only:
            if dropped:
                tail = self.masks.unfinished(tail[:tail.rfind("\n") + 1])
            else:
                whole = head + tail
                head, tail = self.masks.unfinished(whole[:whole.rfind("\n") + 1]), ""
        if not dropped:
            whole = self.masks.text(_clean(head + tail)).rstrip("\n")
            if len(whole) <= limit:
                return whole, False
            head = tail = whole
        else:
            head, tail = self.masks.text(_clean(head)), self.masks.text(_clean(tail)).rstrip("\n")
        if end_only:
            return _from_line(tail[-limit:]), True
        half = limit // 2
        first = head[:half]
        first = first[:first.rfind("\n") + 1] or first
        return f"{first}… left out here: the output is longer than Proxer keeps …\n{_from_line(tail[-half:])}", True


def _from_line(text: str) -> str:
    at = text.find("\n")
    return text[at + 1:] if 0 <= at < len(text) - 1 else text


class Recorded:
    """The connection a step works with, which keeps what comes back."""

    def __init__(self, conn: Connection, tape: Tape):
        self._conn, self._tape = conn, tape
        self.rc: int | None = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def run(self, script: str, timeout: float = 900) -> Result:
        live = hasattr(self._conn, "on_output")
        if live:
            self._conn.on_output = self._tape.feed
        try:
            r = self._conn.run(script, timeout)
        finally:
            if live:
                self._conn.on_output = None
        if not live:
            self._tape.feed("out", r.out.encode(errors="replace"))
            self._tape.close()
            self._tape.feed("err", r.err.encode(errors="replace"))
        self._tape.close()
        self.rc = r.rc
        return r


class StepLogs:
    """The outputs of one run. ``keep`` = False: they can be read while the step goes and are not written."""

    def __init__(self, path: Path, keep: bool = True):
        self.path, self.keep = path, keep
        self._lock = threading.Lock()
        self._n = 0
        self._size = 0
        self._live: dict[int, tuple[Tape, float]] = {}

    def begin(self, tape: Tape) -> int:
        with self._lock:
            self._n += 1
            self._live[self._n] = tape, time.time()
            return self._n

    def end(self, n: int, rc: int | None) -> bool:
        """Write it down. Whether there is something to read."""
        with self._lock:
            tape, began = self._live[n]
        text, cut = tape.text()
        command = NOT_KEPT if tape.masks.weak and tape.command else tape.masks.text(tape.command)[:COMMAND_LIMIT]
        entry = {"n": n, "command": command, "output": text, "exit": rc, "cut": cut,
                 "seconds": round(time.time() - began, 1)}
        there = bool(text or command)
        with self._lock:
            if self._size + len(text) > RUN_LIMIT:
                entry |= {"output": "", "cut": True}
            self._size += len(entry["output"]) + len(command)
            try:
                if self.keep and there:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                    with os.fdopen(fd, "a", encoding="utf-8") as f:
                        f.write(json.dumps(entry) + "\n")
            except OSError as e:  # a full disk must not fail the step
                log.warning("the output of a step was not saved to %s: %s", self.path, e)
                there = False
            del self._live[n]
        return there and self.keep

    def read(self, n: int) -> dict[str, Any] | None:
        with self._lock:
            going = self._live.get(n)
        if going:
            tape, began = going
            text, cut = tape.text(LIVE, end_only=True)
            return {"n": n, "command": NOT_KEPT if tape.masks.weak and tape.command else
                    tape.masks.text(tape.command)[:COMMAND_LIMIT], "output": text, "exit": None, "cut": cut,
                    "seconds": round(time.time() - began, 1), "running": True}
        return read(self.path, n)


def read(path: Path, n: int) -> dict[str, Any] | None:
    """One step of a run that is over, or of one from before a restart."""
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                if line.startswith(f'{{"n": {n},'):
                    return {**json.loads(line), "running": False}
    except (OSError, ValueError) as e:
        log.debug("no output of step %d in %s: %s", n, path, type(e).__name__)
    return None


@contextmanager
def recorded(conn: Connection, r: Reporter, masks: Masks, command: str = "",
             begins: Callable[[int], None] = lambda n: None) -> Iterator[tuple[Any, dict[str, Any]]]:
    """The connection for one step, and what to add to its event when it is over: ``n``, where its output is.
    ``begins`` gets that number at once. A reporter that keeps no outputs leaves everything as it is."""
    logs: StepLogs | None = getattr(r, "outputs", None)
    seen: dict[str, Any] = {}
    if logs is None:
        yield conn, seen
        return
    tape = Tape(masks)
    tape.command = command
    n = logs.begin(tape)
    begins(n)
    wire = Recorded(conn, tape)
    try:
        yield wire, seen
    finally:
        if logs.end(n, wire.rc):
            seen["output"] = True
        seen["n"] = n
