"""The reports of the restore tests, and the thread that clears up their copies.

One file per test, ``.proxer/restore-tests/<id>.json``. It is written before anything is made on Proxmox and says
which VM ID the copy has, so a copy is found and removed again whatever happened to the run: a crash, a restart,
or somebody who never came back to a copy that was kept for a look.

The test itself is in engine/restoretest.py.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

ID_RE = re.compile(r"^[0-9a-f]{12}$")
KEEP = 20  # reports per machine
TICK = 30.0
RETRY = 300.0  # seconds until a copy that could not be removed is tried again
MAX_NOTES = 20
WORDS = {"passed": "Passed", "partial": "Passed, not everything could be checked", "failed": "Failed",
         "error": "Not carried out"}


class RestoreTests:
    def __init__(self, folder: Path):
        self.folder = folder
        self._lock = threading.RLock()
        self._clearing = threading.Lock()  # removing a copy takes minutes; reports must stay writable
        self.active: set[str] = set()  # tests a run of this process works on right now
        self.remove: Callable[[dict], None] = lambda rep: None  # removes the copy; set by the engine
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- reports ------------------------------------------------------------------------------------
    def new(self, **data: Any) -> dict[str, Any]:
        rep = {"id": secrets.token_hex(6), "state": "running", "result": None, "summary": "", "started": time.time(),
               "finished": None, "backup": None, "copy": None, "missing_disks": [], "steps": [], "checks": [],
               "ready_seconds": None, "hold_until": None, "leftover": None, "notes": [], **data}
        self.active.add(rep["id"])  # before it can be read: `tidy` leaves active ones alone
        self.save(rep)
        return rep

    def save(self, rep: dict[str, Any]) -> None:
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self.folder / f".{rep['id']}.tmp"
            tmp.write_text(json.dumps(rep))
            tmp.replace(self.folder / f"{rep['id']}.json")

    def get(self, test_id: str) -> dict[str, Any] | None:
        return self._read(self.folder / f"{test_id}.json") if ID_RE.match(test_id) else None

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text())
            return data if isinstance(data, dict) and data.get("id") == path.stem else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            log.warning("restore test %s cannot be read: %s", path.name, type(e).__name__)
            return None

    def all(self) -> list[dict[str, Any]]:
        """Newest first."""
        found = [r for p in self.folder.glob("*.json") if (r := self._read(p))] if self.folder.is_dir() else []
        return sorted(found, key=lambda r: -r["started"])

    def last(self, machine: str) -> dict[str, Any] | None:
        return next((r for r in self.all() if r["machine"] == machine), None)

    def open(self) -> list[dict[str, Any]]:
        """Tests that still have, or may have, a copy on Proxmox."""
        return [r for r in self.all() if r["state"] != "done"]

    def note(self, test_id: str, text: str, author: str) -> dict[str, Any] | None:
        """What somebody who looked at the copy has to say. It stands next to the result and never changes it."""
        with self._lock:
            rep = self.get(test_id)
            if rep is None:
                return None
            rep["notes"] = [*rep["notes"], {"time": time.time(), "author": author, "text": text}][-MAX_NOTES:]
            self.save(rep)
            return rep

    def rename(self, old: str, new: str) -> None:
        with self._lock:
            for p in self.folder.glob("*.json"):
                p.read_text()  # raises, where the list only leaves out what it cannot read
            for rep in [r for r in self.all() if r["machine"] == old]:
                self.save({**rep, "machine": new})

    def prune(self) -> None:
        seen: dict[str, int] = {}
        for r in self.all():
            seen[r["machine"]] = seen.get(r["machine"], 0) + 1
            if seen[r["machine"]] > KEEP and r["state"] == "done":
                (self.folder / f"{r['id']}.json").unlink(missing_ok=True)

    # --- clearing up --------------------------------------------------------------------------------
    def finish(self, test_id: str) -> dict[str, Any] | None:
        """Remove the copy and close the test. A copy that cannot be removed now stays noted, with the reason,
        and is tried again."""
        with self._clearing:
            rep = self.get(test_id)
            if rep is None or rep["state"] == "done":
                return rep
            if test_id in self.active:
                raise ValueError("the test is still running: cancel its run to stop it")
            leftover, again = None, True
            try:
                self.remove(rep)
            except Exception as e:  # noqa: BLE001 - whatever it was, the copy must be tried again
                log.warning("restore test %s: the copy is still there: %s", test_id, e)
                leftover, again = str(e)[:300] or type(e).__name__, not getattr(e, "final", False)
            with self._lock:
                rep = self.get(test_id) or rep  # a note may have come in meanwhile
                rep.update(state="cleanup" if leftover and again else "done", leftover=leftover, tried=time.time(),
                           hold_until=None)
                if rep["result"] is None:
                    rep["result"], rep["summary"] = "error", "interrupted: Proxer stopped during the test"
                    for s in rep["steps"]:
                        if s["status"] == "running":
                            s["status"], s["detail"] = "failed", "interrupted"
                rep["finished"] = rep["finished"] or time.time()
                self.save(rep)
        self.prune()
        return rep

    def tidy(self) -> None:
        now = time.time()
        for rep in self.open():
            wait = float(rep["hold_until"] or 0) if rep["state"] == "held" else \
                float(rep.get("tried") or 0) + RETRY if rep["leftover"] else 0
            if rep["id"] not in self.active and now >= wait:
                self.finish(rep["id"])

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="restore-tests", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while True:
            try:
                self.tidy()
            except Exception:  # noqa: BLE001 - this thread is what removes forgotten copies: it must not end
                log.exception("clearing up restore tests failed")
            if self._stop.wait(TICK):
                return


# --- the report as text ---------------------------------------------------------------------------------
def _when(t: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "-"


def _cell(v: Any) -> str:
    return " ".join(str(v or "").split()).replace("|", "\\|")


def markdown(rep: dict[str, Any]) -> str:
    b = rep["backup"] or {}
    out = [f"# Restore test of {rep['machine']}, {_when(rep['started'])}", "",
           f"**{WORDS.get(rep['result'] or '', 'Running')}.** {rep['summary']}", ""]
    if b:
        age = (rep["started"] - b["time"]) / 3600
        out.append(f"- Backup: {_when(b['time'])} on {b['storage']} ({age:.0f} hours old at the test)")
    if rep["ready_seconds"] is not None:
        out.append(f"- From the start of the restore until the machine could be used: {rep['ready_seconds']} seconds")
    out += [f"- Not in the backup: {_cell(d)}" for d in rep["missing_disks"]]
    out.append(f"- Started by: {rep.get('actor') or '-'}")
    for title, rows in (("Steps", rep["steps"]), ("Checks", rep["checks"])):
        if rows:
            out += ["", f"## {title}", "", "| Name | Result | Detail |", "|---|---|---|"]
            out += [f"| {_cell(r['name'])} | {r['status']} | {_cell(r['detail'])} |" for r in rows]
    if rep["notes"]:
        out += ["", "## Notes", ""]
        out += [f"- {_when(n['time'])}, {n['author']}: {_cell(n['text'])}" for n in rep["notes"]]
    return "\n".join(out) + "\n"
