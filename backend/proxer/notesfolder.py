"""The documentation in a folder on a machine (proxer.yaml ``documentation``): the vault of Obsidian, or the folder
Syncthing or Obsidian Headless keeps in step with it. With the address of a git repository (notesgit.py) the folder is
a checkout of it for a moment, and nothing counts as written before it was pushed.

One background thread writes after every commit and after every run; no request and no run waits for it. What it
writes, and what it leaves alone:

- Only ``Homelab/`` below the folder, over SSH, as the owner of the folder (notesfolder_remote.py does it there).
- ``.proxer/documentation.json`` keeps the hash of every page as it was written, per machine and folder. A file with
  another content belongs to somebody else: it stays, and a person decides (``waiting``). The same holds for a page
  that was deleted there. ``mine``: pages a person keeps, until they are given back.
- A page that is not part of the documentation any more goes to ``Homelab/Archive``. Nothing is deleted, and with
  "Use Proxer's version" the other version goes to the archive as well.
- A page that is held back (pagesecrets.py) is not written. One that lies there from before stays, and is reported.
- None of the known pages is there: probably something is not mounted. Nothing is written until somebody looks.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import shlex
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .documentation import Built
from .engine.service import Engine
from .engine.ssh import Connection, LocalConnection
from .gitsync import MESSAGES as GIT
from .gitsync import GitSyncError
from .models import Host, NotesFolder
from .notesgit import NotesRepo
from .store import Store
from .vault import VaultError

log = logging.getLogger(__name__)
FILE = "documentation.json"
REMOTE = Path(__file__).with_name("notesfolder_remote.py")
OLDER = 10  # hashes of a page kept besides the last one, see `_known`

MESSAGES = {
    "machine": "The machine is not in Proxer any more. Choose another one.",
    "off": "Proxer leaves this machine alone",
    "unreachable": "The machine cannot be reached",
    "timeout": "The machine did not answer in time.",
    "no_python": "The machine has no python3. Install it (apt install python3).",
    "missing": "The folder does not exist. Is something not mounted?",
    "gone": "None of the pages written before is there. Is something not mounted? Nothing was written.",
    "link": "The path leads through a link. Enter the real path.",
    "no_folder": "This is not a folder.",
    "owner": "Proxer's account on the machine cannot write as the owner of the folder.",
    "shared_root": "The folder belongs to root, but other accounts can change it or a folder above it. Give it to the "
                   "account that uses the notes (chown).",
    "denied": "The owner of the folder may not write there.",
    "read_only": "The folder can only be read.",
    "full": "The disk is full.",
    "secrets": "The pages cannot be checked for secrets, so none was written.",
    "pages": "Some pages could not be written.",
    "failed": "The pages could not be written.",
}
# With a git repository, before the ones above and those of gitsync.py
GIT_MESSAGES = {
    "gone": "None of the pages written before is in the repository. Nothing was written.",
    "rejected": "The repository changed several times while Proxer was writing. Try again in a moment.",
    "no_folder": "There is no such folder in the repository.",
    "no_branch": "The repository has no such branch",
    "local": "Git could not prepare the pages.",
    "error": "Git could not reach the repository or push to it.",
}
WHY = {"link": "a link is in its place", "no_folder": "something else is in its place",
       "name": "a name that cannot be used", "shared_root": "other accounts can change the folder"}


class FolderError(Exception):
    def __init__(self, kind: str, detail: str = "", git: bool = False):
        self.kind = kind
        said = (GIT_MESSAGES.get(kind) or GIT.get(kind)) if git else None
        self.message = (said or MESSAGES[kind]) + (f" ({detail})" if detail else "")
        super().__init__(self.message)


class Busy(Exception):
    """A run is working on the machine, or Proxer is writing already."""


def script(job: dict[str, Any]) -> str:
    """The program and what it has to do. Both travel in base64: no path or text of a page is ever shell."""
    def b64(text: str) -> str:
        return base64.b64encode(text.encode()).decode()

    start = "import base64,sys; exec(compile(base64.b64decode(sys.argv[1]), 'proxer', 'exec'))"
    return (f"command -v python3 >/dev/null || {{ echo 'PROXER {{\"stop\": \"no_python\"}}'; exit 0; }}\n"
            f"cd /\nbase64 -d <<'END' | python3 -I -c {shlex.quote(start)} {b64(REMOTE.read_text())}\n"
            f"{b64(json.dumps(job))}\nEND\n")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class NotesFolderWriter:
    debounce = 5.0  # seconds without a change before it writes
    patience = 60.0  # but no longer than this after the first change
    busy_pause = 20.0  # a run works on the machine
    pauses = (60.0, 300.0, 900.0, 3600.0)  # until the next attempt after a failure; the last one repeats
    timeout = 180
    tries = 3  # when somebody else pushes to the repository in between

    def __init__(self, store: Store, engine: Engine, pages: Callable[[], Built], repo: NotesRepo,
                 busy: Callable[[str], bool] = lambda name: False):
        self.store, self.engine, self.pages, self.repo, self.busy = store, engine, pages, repo, busy
        # the first one: the machine or the repository, and why
        self.on_failure: Callable[[str, str], None] = lambda place, reason: None
        self._lock = threading.Lock()  # one writer at a time
        self._file = threading.RLock()  # the state file
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        self._failures = 0
        self._next: float | None = None  # when it tries again by itself (time.time())
        self._writing = self._due = False

    # --- state ------------------------------------------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        data = self.store._json(FILE, {})
        assert isinstance(data, dict)
        for key in ("targets", "last"):
            if not isinstance(data.get(key), dict):
                data[key] = {}
        return data

    def _edit(self, change: Callable[[dict[str, Any]], None]) -> None:
        with self._file:
            data = self._load()
            change(data)
            self.store._save_json(FILE, data)

    @staticmethod
    def _target(data: dict[str, Any], conf: NotesFolder) -> dict[str, Any]:
        """What is known about this folder on this machine; another machine or path starts afresh."""
        t = data["targets"].setdefault(conf.place[0], {}).setdefault(conf.place[1], {})
        for key in ("files", "waiting", "mine", "left"):
            t.setdefault(key, {})
        t.setdefault("take", [])
        return t

    def forget(self, machine: str) -> None:
        """The machine was deleted: a later one with this name is another one."""
        def change(data: dict[str, Any]) -> None:
            data["targets"].pop(machine, None)

        with self._file:
            if machine in self._load()["targets"]:
                self._edit(change)

    def renamed(self, old: str, new: str) -> None:
        def change(data: dict[str, Any]) -> None:
            if old in data["targets"]:
                data["targets"][new] = data["targets"].pop(old)
            if data["last"].get("machine") == old:
                data["last"]["machine"] = new

        with self._file:
            data = self._load()
            if old in data["targets"] or data["last"].get("machine") == old:
                self._edit(change)

    # --- what a person sees and decides -------------------------------------------------------------------
    def conf(self) -> NotesFolder:
        return self.store.load_settings().documentation

    def status(self) -> dict[str, Any]:
        """The setting, how the last attempt went, and the pages that are not written as they should be."""
        conf = self.conf()
        data = self._load()
        t = self._target(data, conf)
        last = {} if self._elsewhere(data, conf) else data["last"]
        return {
            **conf.model_dump(),
            "writing": self._writing, "pending": conf.enabled and (self._due or bool(t["take"])),
            "last": {k: last.get(k) for k in ("at", "ok", "kind", "message", "written", "archived", "errors")}
            if last else None,
            "next": self._next if conf.enabled else None,
            "waiting": [{"path": p, "why": w["why"], "since": w["since"]} for p, w in sorted(t["waiting"].items())
                        if p not in t["take"]],
            "mine": sorted(t["mine"]),
            "left": sorted(set(t["left"].values())),
        }

    def choose(self, paths: list[str], keep: bool) -> None:
        """``keep``: these pages belong to the user until they are given back. Otherwise Proxer's version is written
        next, and what is there now goes to the archive. Raises KeyError for a page that is not up for a choice."""
        conf = self.conf()

        def change(data: dict[str, Any]) -> None:
            t = self._target(data, conf)
            for p in paths:
                if p not in t["waiting"] and p not in t["mine"]:
                    raise KeyError(p)
            for p in paths:
                t["take"] = [x for x in t["take"] if x != p]
                if keep:
                    t["waiting"].pop(p, None)
                    t["mine"].setdefault(p, time.time())
                else:
                    t["mine"].pop(p, None)
                    t["waiting"].setdefault(p, {"why": "changed", "wanted": None, "since": time.time()})
                    t["take"].append(p)

        self._edit(change)
        if not keep:
            self.notify()

    def again(self) -> None:
        """Somebody looked: the folder is the right one and its pages are gone for good, so all are written again. A
        file that is there after all and is one of Proxer's is still known."""
        def change(data: dict[str, Any]) -> None:
            t = self._target(data, self.conf())
            for f in t["files"].values():
                f["older"], f["sha"] = self._older(f), None
            t["waiting"] = {}

        self._edit(change)

    def test(self, conf: NotesFolder) -> dict[str, Any]:
        """Look at a folder without writing: who owns it, is it a vault, is it empty, is ``Homelab/`` there."""
        if conf.url:
            try:
                with self.repo.open(conf) as vault:
                    return {"owner": None, **vault.test()}
            except GitSyncError as e:
                raise FolderError(e.kind, e.detail, git=True) from e
        answer = self._ask(self._reach(conf), {"path": conf.path, "test": True})
        if answer.get("stop"):
            raise FolderError(self._kind(answer), str(answer.get("detail") or ""))
        return {k: answer.get(k) for k in ("owner", "obsidian", "empty", "homelab")}

    # --- the thread ---------------------------------------------------------------------------------------
    def start(self) -> None:
        if self._thread is None:
            self._wake.set()  # what changed while Proxer was stopped
            self._thread = threading.Thread(target=self._loop, daemon=True, name="proxer-documentation")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def notify(self) -> None:
        """Something may have changed, the machine as well: the pauses after a failure begin with the short one."""
        self._failures = 0
        self._due = True
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(None if self._next is None else max(0.0, self._next - time.time()))
            until = time.monotonic() + self.patience
            while not self._stop.is_set() and self._wake.is_set() and time.monotonic() < until:
                self._wake.clear()
                self._wake.wait(self.debounce)
            if self._stop.is_set():
                return
            self._wake.clear()
            try:
                self.write(background=True)
            except Busy:
                self._next = time.time() + self.busy_pause
            except FolderError:
                pass  # kept, and told
            except Exception as e:  # the thread must keep going
                log.warning("documentation folder: %s", type(e).__name__, exc_info=True)
                self._next = time.time() + self.pauses[-1]

    # --- writing ------------------------------------------------------------------------------------------
    def write(self, background: bool = False) -> None:
        """Bring the folder up to date. In the background nothing is asked of the machine when nothing changed;
        otherwise every page is compared. Raises FolderError, or Busy."""
        if not self._lock.acquire(blocking=background):
            raise Busy("the documentation is being written already")
        self._writing = True
        try:
            conf = self.conf()
            if not conf.enabled or not conf.place[0]:
                self._next, self._due = None, False
                return
            if conf.machine and self.busy(conf.machine):
                raise Busy(f"a run is working on {conf.machine}")
            self._due = False
            try:
                self._write(conf, background)
            except FolderError as e:
                self._failed(conf, e, background)
                raise
        finally:
            self._writing = False
            self._lock.release()

    def _write(self, conf: NotesFolder, background: bool) -> None:
        try:
            built = self.pages()
        except VaultError as e:
            raise FolderError("secrets") from e
        data = self._load()
        t = self._target(data, conf)
        job = self._job(t, built, every=not background or not data["last"].get("ok") or self._elsewhere(data, conf))
        asked = bool(job["files"] or job["gone"] or not background)
        if not asked:
            self._next, self._failures = None, 0
            self._hold(conf, built)
            return
        hashes = {f["path"]: f["new"] for f in job["files"]}

        def trying(data: dict[str, Any]) -> None:  # an answer can get lost, a page that was written must not
            files = self._target(data, conf)["files"]
            for path, new in hashes.items():
                f = files.setdefault(path, {"sha": None, "older": []})
                if new != f["sha"]:
                    f["older"] = [*(x for x in f.get("older", []) if x != new), new][-OLDER:]

        self._hold(conf, built)
        if conf.url:
            answer = self._in_repository(conf, job, lambda: self._edit(trying))
        else:
            conn = self._reach(conf)
            self._edit(trying)
            answer = self._ask(conn, {**job, "path": conf.path, "test": False})
        done = self._result(conf, hashes, {g["path"] for g in job["gone"]}, answer.get("results") or {})
        if answer.get("stop"):
            raise FolderError(self._kind(answer), str(answer.get("detail") or ""), git=bool(conf.url))
        if done["errors"]:
            raise FolderError("pages", "; ".join(f"{e['path']}: {e['reason']}" for e in done["errors"][:3]))
        self._failures, self._next = 0, None
        self._last(conf, ok=True, kind=None, message="", told=False, **done)
        log.info("documentation folder on %s: %d written, %d archived", conf.place[0], done["written"],
                 done["archived"])

    def _in_repository(self, conf: NotesFolder, job: dict[str, Any], trying: Callable[[], None]) -> dict[str, Any]:
        """The same program, on a checkout of the repository. What it did counts once it is pushed."""
        for left in reversed(range(self.tries)):
            try:
                with self.repo.open(conf) as vault:
                    trying()
                    answer = self._ask(LocalConnection(), {**job, "path": str(vault.folder), "test": False})
                    if answer.get("stop"):  # the paths in it are those of the checkout
                        return {"stop": answer["stop"]}
                    vault.send()
                    return answer
            except GitSyncError as e:
                if e.kind != "rejected" or not left:
                    raise FolderError(e.kind, e.detail, git=True) from e
        raise AssertionError

    @staticmethod
    def _elsewhere(data: dict[str, Any], conf: NotesFolder) -> bool:
        return (data["last"].get("machine"), data["last"].get("path")) != conf.place

    def _job(self, t: dict[str, Any], built: Built, every: bool) -> dict[str, Any]:
        """``every``: also the pages that are as they were written, to see what became of them."""
        files, gone = [], []
        for path, text in built.files.items():
            f, new, over = t["files"].get(path) or {}, sha(text), path in t["take"]
            asked = (t["waiting"].get(path) or {}).get("wanted") == new
            if path in t["mine"] or not (every or over or (f.get("sha") != new and not asked)):
                continue
            files.append({"path": path, "sha": f.get("sha"), "new": new, "known": self._known(f), "over": over,
                          "data": base64.b64encode(text.encode()).decode()})
        # A page is not gone because the file behind it does not load at the moment
        for path in [] if built.unread else [*t["files"]]:
            f, over = t["files"][path], path in t["take"]
            if path in built.files or path in built.withheld or path in t["mine"]:
                continue
            if every or over or path not in t["waiting"] or t["waiting"][path]["why"] != "gone":
                gone.append({"path": path, "sha": f.get("sha"), "known": self._known(f), "over": over})
        held = [p for p in built.withheld if p in t["files"]]
        named = {i["path"] for i in files + gone}
        return {"files": files, "gone": gone, "held": held,
                "others": [p for p, f in t["files"].items() if f.get("sha") and p not in named]}

    @staticmethod
    def _older(f: dict[str, Any], without: str | None = None) -> list[str]:
        every = [*f.get("older", []), *([f["sha"]] if f.get("sha") else [])]
        return [x for x in every if x != without][-OLDER:]

    @staticmethod
    def _known(f: dict[str, Any]) -> list[str]:
        """Every version that is Proxer's own. An older one can be back: after a power cut, with a backup of the
        machine. And one can be there although no answer came."""
        return [*([f["sha"]] if f.get("sha") else []), *f.get("older", [])]

    def _hold(self, conf: NotesFolder, built: Built) -> None:
        """Pages that are held back now but lie there from before (``left``), and choices about pages that are not
        there to choose any more."""
        def change(data: dict[str, Any]) -> None:
            t = self._target(data, conf)
            t["left"] = {p: shown for p, shown in built.withheld.items() if p in t["files"]}
            t["waiting"] = {p: w for p, w in t["waiting"].items()
                            if p in built.files or (p in t["files"] and p not in built.withheld)}
            t["take"] = [p for p in t["take"] if p in t["waiting"]]

        self._edit(change)

    def _result(self, conf: NotesFolder, hashes: dict[str, str], gone: set[str], results: dict[str, Any]
                ) -> dict[str, Any]:
        out: dict[str, Any] = {"written": 0, "archived": 0, "errors": []}

        def change(data: dict[str, Any]) -> None:
            t = self._target(data, conf)
            for path, how in results.items():
                if path in hashes and how in ("written", "same"):
                    f = t["files"].get(path) or {}
                    t["files"][path] = {"sha": hashes[path], "older": self._older(f, without=hashes[path])}
                    out["written"] += how == "written"
                elif path not in hashes and how in ("archived", "missing"):
                    t["files"].pop(path, None)
                    t["left"].pop(path, None)
                    out["archived"] += how == "archived"
                elif how in ("changed", "there", "deleted"):
                    f = t["files"].get(path)
                    if f and not f.get("sha") and path in hashes:  # never written: what is there is somebody else's
                        f["older"] = [x for x in f["older"] if x != hashes[path]]
                        if not f["older"]:
                            t["files"].pop(path)
                    if path not in t["mine"]:
                        t["waiting"][path] = {"why": "gone" if path in gone else how, "wanted": hashes.get(path),
                                              "since": (t["waiting"].get(path) or {}).get("since") or time.time()}
                        t["take"] = [p for p in t["take"] if p != path]
                    continue
                elif isinstance(how, str) and how.startswith("error: "):
                    why = how.removeprefix("error: ")
                    out["errors"].append({"path": path, "reason": WHY.get(why, why)})
                    continue
                else:
                    continue
                t["waiting"].pop(path, None)
                t["take"] = [p for p in t["take"] if p != path]

        self._edit(change)
        return out

    def _failed(self, conf: NotesFolder, e: FolderError, background: bool) -> None:
        self._next = time.time() + self.pauses[min(self._failures, len(self.pauses) - 1)]
        self._failures += 1
        data = self._load()
        told = bool(data["last"].get("told")) and not self._elsewhere(data, conf)
        tell = background and not told and e.kind != "off"
        self._last(conf, ok=False, kind=e.kind, message=e.message, told=told or tell)
        log.warning("documentation folder on %s: %s", conf.place[0], e.kind)
        if tell:
            self.on_failure(conf.place[0], e.message)

    def _last(self, conf: NotesFolder, **values: Any) -> None:
        def change(data: dict[str, Any]) -> None:
            data["last"] = {"machine": conf.place[0], "path": conf.place[1], "at": time.time(), **values}

        self._edit(change)

    @staticmethod
    def _kind(answer: dict[str, Any]) -> str:
        return answer["stop"] if answer["stop"] in MESSAGES else "failed"

    def refused(self, conf: NotesFolder) -> str | None:
        """Why this machine cannot be chosen, None when it can."""
        if conf.url:
            return None
        machine = self.store.try_machine(conf.machine or "")
        if machine is None:
            return f"there is no machine {conf.machine}"
        c = self.engine._client_or_none()
        try:
            return self.engine.hands_off(machine, c)
        finally:
            if c:
                c.close()

    def choices(self) -> list[dict[str, str]]:
        """The machines whose folder can be used, as far as the workspace knows."""
        return [{"name": m.name, "kind": "host" if isinstance(m, Host) else "container" if m.is_container else "vm"}
                for m in self.store.list_machines()
                if (self.store.host_connected(m) if isinstance(m, Host) else not m.appliance)]

    def _reach(self, conf: NotesFolder) -> Connection:
        machine = self.store.try_machine(conf.machine or "")
        if machine is None:
            raise FolderError("machine")
        conn, off, down = self.engine.reach(machine)
        if conn is None:
            raise FolderError("off" if off else "unreachable", off or down or "")
        return conn

    def _ask(self, conn: Connection, job: dict[str, Any]) -> dict[str, Any]:
        res = conn.run(script(job), timeout=self.timeout)
        line = next((x for x in reversed(res.out.splitlines()) if x.startswith("PROXER ")), None)
        if line is None:  # what the machine said stays out of the message and the log
            raise FolderError("timeout" if res.rc == 124 else "unreachable" if res.rc == 255 else "failed")
        try:
            answer = json.loads(line.removeprefix("PROXER "))
        except ValueError:
            raise FolderError("failed") from None
        return answer if isinstance(answer, dict) else {"stop": "failed"}
