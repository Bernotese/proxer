"""The update of Proxer itself from the web UI: the daily look for a new release, and the request that starts one.

The service has no way to become root and gets none here. ``SelfUpdate.request`` writes a version into
``/run/proxer/update-request``; systemd then starts a program of root's (install/proxer-self-update.py) that checks
the request again, on its own, and runs ``proxer-update``. How that goes is read from ``/var/lib/proxer-update``,
which only root writes. ``GET /api/update/run`` is asked by the page of the OLD version while the NEW one runs:
keep the names in its answer.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .notifications import Message
from .updatecheck import UpdateCheck, _key, _origin, read_rollback

log = logging.getLogger(__name__)

# As in install/proxer-self-update.py, which has the last word.
GITHUB = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/?")
ANSWER_SECONDS = 60  # systemd starts the program at once; after this the request is taken back
LOG_TAIL = 64 * 1024
RETRY_SECONDS = 3600  # after a look that failed
POINT = re.compile(r"[A-Za-z0-9._+-]+")
ENDED = ("succeeded", "failed", "refused", "interrupted")
HELD = "Proxer is being updated: nothing is started until that is done"


@dataclass
class Spots:
    """Where the installer puts the parts of the update (install/proxer-install.sh). Tests name their own."""
    requests: Path = Path("/run/proxer")
    state: Path = Path("/var/lib/proxer-update")
    unit: Path = Path("/etc/systemd/system/multi-user.target.wants/proxer-self-update.path")
    proc: Path = Path("/proc")


class CannotUpdate(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


@dataclass
class SelfUpdate:
    check: UpdateCheck
    runner: Any
    spots: Spots = field(default_factory=Spots)
    now: Callable[[], float] = time.time
    before: Callable[[], None] = lambda: None  # right before a request: note how the update before ended
    _unanswered: dict[str, Any] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # --- how it goes --------------------------------------------------------------------------
    @property
    def _request(self) -> Path:
        return self.spots.requests / "update-request"

    def _status(self) -> dict[str, Any]:
        try:
            data = json.loads((self.spots.state / "status.json").read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _alive(self, st: dict[str, Any]) -> bool:
        """Whether the program that wrote this still runs: this very process, since this start of the container."""
        try:
            boot = (self.spots.proc / "sys/kernel/random/boot_id").read_text().strip()
            stat = (self.spots.proc / str(int(st["pid"])) / "stat").read_text()
            return st["boot"] == boot and int(stat.rpartition(")")[2].split()[19]) == st["ticks"]
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return False

    def _waiting(self) -> str | None:
        """The version of a request nobody took yet. One that stays is taken back: it must not start much later."""
        try:
            asked = self._request.lstat().st_mtime
            version = self._request.read_text().strip()
        except (OSError, ValueError):
            return None
        if self.now() - asked < ANSWER_SECONDS:
            return version
        try:
            self._request.unlink()
        except OSError:
            return None
        log.warning("the update to %s was not started: proxer-self-update.path does not answer", version)
        self._unanswered = {
            "state": "failed", "from": self.check.installed, "to": version, "started": asked, "finished": self.now(),
            "step": "", "rollback": "none", "point": "",
            "error": "The update service of the container did not answer, so nothing was changed "
                     "(systemctl status proxer-self-update.path)."}
        return None

    def state(self) -> dict[str, Any]:
        """Where the update is: ``idle`` (there was none), ``requested``, ``running``, ``succeeded``, ``failed``,
        ``refused`` or ``interrupted`` (the container stopped in the middle)."""
        # The request first: root writes the state before it takes the request away, so one of the two is always seen.
        version, st = self._waiting(), self._status()
        out = {"state": "idle", "from": None, "to": None, "started": None, "finished": None, "step": "", "error": "",
               "rollback": "none", "point": ""}
        if st.get("state") == "running" and self._alive(st):
            return {**out, **{k: st.get(k, v) for k, v in out.items()}}
        if version:
            return {**out, "state": "requested", "from": self.check.installed, "to": version}
        if self._unanswered and self._unanswered["finished"] > (st.get("started") or 0):
            return dict(self._unanswered)
        if st.get("state") not in ("running", *ENDED):
            return out
        got = {**out, **{k: st.get(k, v) for k, v in out.items()}}
        if got["state"] == "running":
            got.update(state="interrupted", step="", error=self._cut_off(st, got))
        point, undone = self._point(st)
        if got["state"] == "interrupted" and self._went_through():
            point = ""
        return {**got, "point": "" if undone else point or ""}

    def _point(self, st: dict[str, Any]) -> tuple[str | None, bool]:
        """The rollback point of the update ``st`` ("": it had none yet, None: not known), and whether proxer-rollback
        has put it back. The installer writes it down before it replaces anything (UPDATE_POINT there)."""
        run = st.get("run")
        if not isinstance(run, str) or not run:
            return None, False  # started by a version that does not write it down
        try:
            note = (self.spots.state / "point").read_text().split()
        except FileNotFoundError:
            return "", False
        except (OSError, ValueError):
            return None, False
        if len(note) >= 2 and note[0] != run and note[2:] == ["undone"]:
            return None, True  # another one since, which was undone
        if len(note) < 2 or note[0] != run or not POINT.fullmatch(note[1]):
            return None, False  # there was another update since, in a terminal
        return note[1], note[2:] == ["undone"]

    def _went_through(self) -> bool:
        """Whether the last update there was got to its end, whoever started it: then the cut off one is history."""
        try:
            return (self.spots.state / "point").read_text().split()[2:] == ["done"]
        except (OSError, ValueError):
            return False

    def _cut_off(self, st: dict[str, Any], got: dict[str, Any]) -> str:
        """What to do after an update that was cut off. A rollback is only advised to its own rollback point."""
        why, before = "for example because the container stopped", got["from"]
        point, undone = self._point(st)
        if self._went_through():
            return (f"The update was cut off, {why}. Since then Proxer {self.check.installed} was installed "
                    "completely: there is nothing left to do.")
        if undone and point is None:
            return f"The update was cut off, {why}. Since then proxer-rollback put back Proxer {self.check.installed}."
        if undone:
            return (f"The update was cut off, {why}. Since then Proxer {before} was put back as it was before the "
                    "update.")
        if point == "":
            return (f"The update was cut off before it changed anything, {why}. Proxer {before} is installed as "
                    "before: start the update again. Do not run proxer-rollback, it would go back to an older state.")
        if point:
            return (f"The update was cut off while it replaced Proxer, {why}. In the container, as root, repeat it "
                    f"with proxer-update, or go back to Proxer {before} as it was right before the update with "
                    f"proxer-rollback {point}. Going back replaces everything saved in Proxer since then.")
        points = read_rollback(self.check.paths)["points"]
        newest = ""
        if points:
            newest = f" (Proxer {points[0]['version']}, saved {points[0]['created'][:16].replace('T', ' ')})"
        return (f"The update was cut off, {why}. It is not known whether it had changed anything already. Repeat it "
                "with proxer-update in the container, as root. proxer-rollback goes back to the newest rollback "
                f"point{newest}. That one can be from an earlier update, and everything saved in Proxer since then is "
                "replaced.")

    def log_text(self) -> str:
        """The end of the installer's output."""
        try:
            with open(self.spots.state / "update.log", "rb") as f:
                size = f.seek(0, os.SEEK_END)
                f.seek(max(0, size - LOG_TAIL))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            return ""
        return text if size <= LOG_TAIL else text.partition("\n")[2]

    def report(self) -> dict[str, Any]:
        """GET /api/update/run."""
        st = self.state()
        # the log is the one of the last update that ran: not of a request that never became one
        ran = st["state"] in ("running", "succeeded", "failed", "interrupted") and st != self._unanswered
        return {**st, "installed": self.check.installed, "log": self.log_text() if ran else ""}

    def held(self) -> str | None:
        """Why no run may start now (JobRunner.held): it would be cut off when the service stops."""
        return HELD if self.state()["state"] in ("requested", "running") else None

    # --- whether it can start -----------------------------------------------------------------
    def helper(self) -> bool:
        return self.spots.unit.is_symlink() and os.access(self.spots.requests, os.W_OK)

    def blockers(self, status: dict[str, Any]) -> list[dict[str, str]]:
        """Why the update cannot be started from the UI now, in words. ``status``: UpdateCheck.status."""
        out: list[dict[str, str]] = []

        def no(ident: str, text: str) -> None:
            out.append({"id": ident, "text": text})

        kind, follows, target = status["source"]["kind"], status["follows"], status["target"]
        if kind == "local":
            no("local", "This Proxer was installed from a local source checkout. Update it with proxer.sh --source.")
        elif kind != "git":
            no("unknown", "This Proxer was not set up by the installer. Update it the way it was installed.")
        elif follows["kind"] == "release":
            no("pinned", f"This install is pinned to release {follows['value']}. PROXER_VERSION=latest proxer-update "
                         "in the container follows the releases again.")
        elif follows["kind"] == "branch":
            no("branch", f"This install follows the branch {follows['value']}, not the releases. "
                         "PROXER_VERSION=latest proxer-update in the container switches.")
        elif follows["kind"] != "latest":
            no("unknown", "What this install follows could not be read from proxer-update.")
        else:
            url = _origin(self.check.paths.src) or ""
            if not GITHUB.fullmatch(url):
                no("repository", "The releases of this repository cannot be checked without a terminal, so an update "
                                 "runs only there.")
            if not self.helper():
                no("helper", "The part that runs an update from here is not installed yet. Update once in a terminal "
                             "(below); from then on it works here.")
        if out:
            return out
        if self.held():
            no("running", "An update is running.")
        if target["state"] == "current":
            no("current", "The newest release is installed.")
        elif target["state"] != "update":
            no("target", target["detail"])
        elif status["changes"]["available"] and not status["changes"]["reason"] \
                and target["version"] in status["changes"]["breaking"]["unread"]:
            no("unpublished", f"Release {target['version']} is being published. Try again in a few minutes.")
        low = [v for v in status["disk"]["volumes"] if v["low"]]
        if low:
            no("disk", f"Too little free disk space: {low[0]['free'] / 1024 ** 3:.1f} GiB, an update needs about "
                       f"{status['disk']['needed'] / 1024 ** 3:.1f} GiB.")
        if (n := sum(1 for j in self.runner.all() if j.status in ("queued", "running"))):
            no("runs", f"{n} {'run is' if n == 1 else 'runs are'} going or waiting. The update stops Proxer, so wait "
                       "until they have ended.")
        return out

    # --- starting it --------------------------------------------------------------------------
    def request(self, version: str, seen: str, accept_breaking: bool) -> str:
        """Ask root for the update to ``version``. ``seen``: the mark of the breaking changes the person was shown.
        JobBusy when a run is going. Returns the installed version."""
        with self._lock:
            status = self.check.status(lookup=True)
            if why := self.blockers(status):
                raise CannotUpdate(why[0]["text"])
            target, breaking = status["target"]["version"], status["changes"]["breaking"]
            if version != target:
                raise CannotUpdate(f"The newest release is {target} by now. Look at its changes first.")
            if seen != breaking["mark"]:
                raise CannotUpdate("The release notes have changed meanwhile. Look at the changes again.")
            if breaking["state"] != "none" and not accept_breaking:
                raise CannotUpdate("Confirm the breaking changes first." if breaking["state"] == "some" else
                                   "Whether there are breaking changes is not known. Confirm that first.", 422)
            with self.runner.quiet():  # no run is going, and none starts from here on (held)
                self.before()
                self._unanswered = None
                self._write(version)
            log.info("update of Proxer %s to %s requested", self.check.installed, version)
            return self.check.installed

    def _write(self, version: str) -> None:
        # Named ".new" first: root never sees half of it.
        tmp = self.spots.requests / "update-request.new"
        try:
            tmp.unlink(missing_ok=True)
            with open(tmp, "x", encoding="ascii") as f:
                f.write(version + "\n")
            os.replace(tmp, self._request)
        except OSError as e:
            raise CannotUpdate(f"The request could not be written ({type(e).__name__}).", 500) from e


@dataclass
class ReleaseWatch:
    """Looks for a new release every ``release_check_hours`` hours, tells the channels once per version, and writes
    into the audit log how an update ended. Called on every tick of the scheduler."""
    update: SelfUpdate
    store: Any
    emit: Callable[[str, Message], Any]
    audit: Any
    now: Callable[[], float] = time.time
    _busy: threading.Lock = field(default_factory=threading.Lock)
    _file: threading.Lock = field(default_factory=threading.Lock)

    def _load(self) -> dict[str, Any]:
        return self.store._json("self-update.json", {})

    @contextmanager
    def _changing(self) -> Iterator[dict[str, Any]]:
        with self._file:
            data = self._load()
            before = json.dumps(data)
            yield data
            if json.dumps(data) != before:
                self.store._save_json("self-update.json", data)

    def asked(self, version: str, actor: str) -> None:
        """An update was requested: kept over the restart, for the audit log."""
        with self._changing() as data:
            data["asked"] = {"to": version, "by": actor, "at": self.now()}

    def tick(self, wait: bool = False) -> None:
        self.ended()
        if not self.due() or self._busy.locked():
            return
        if wait:
            self.look()
        else:  # a slow repository never holds the schedules up
            threading.Thread(target=self.look, daemon=True, name="proxer-release-check").start()

    def next(self) -> float | None:
        hours = self.store.load_settings().release_check_hours
        if not hours or not self.update.check.can_look():
            return None
        data = self._load()
        if self._stale(data):
            return self.now()
        last = float(data.get("looked") or 0)
        return last + (hours * 3600 if data.get("ok") else min(RETRY_SECONDS, hours * 3600))

    def _stale(self, data: dict[str, Any]) -> bool:
        """Proxer was updated since the last look, so what is known is about the version before."""
        return bool(data.get("looked")) and data.get("installed") != self.update.check.installed

    def due(self) -> bool:
        at = self.next()
        return at is not None and at <= self.now()

    def look(self) -> None:
        with self._busy:
            try:
                status = self.update.check.status(lookup=True)
                with self._changing() as data:
                    data.update(looked=self.now(), ok=status["remote"]["ok"], installed=self.update.check.installed)
                self.tell(status)
            except Exception:  # a background look must never take the service down
                log.exception("the look for a new release failed")

    def tell(self, status: dict[str, Any]) -> None:
        """One message per version. A release that is still being published waits for the next look."""
        version, changes = status["target"]["version"], status["changes"]
        if status["target"]["state"] != "update" or \
                not changes["reason"] and version in changes["breaking"]["unread"]:
            return
        with self._changing() as data:
            if (_key(str(data.get("told") or "")) or (0, 0, 0)) >= (_key(version) or (0, 0, 0)):
                return
            data["told"] = version
        breaking = changes["breaking"]
        lines = [f"Installed: {status['installed']['version']}",
                 {"none": "The release notes name no breaking changes.",
                  "some": f"Breaking changes: {len(breaking['items'])}. Read them before the update.",
                  "unknown": "Whether there are breaking changes is not known."}[breaking["state"]]]
        self.emit("proxer_release", Message(f"Proxer {version} is available", lines, "proxer-update", "info", data={
            "installed": status["installed"]["version"], "version": version, "breaking": breaking["state"]}))

    def ended(self) -> None:
        """The end of an update that was started here, once."""
        if not isinstance(self._load().get("asked"), dict):
            return
        with self._changing() as data:  # read again: only what is noted here is taken away
            asked, st = data.get("asked"), self.update.state()
            if not isinstance(asked, dict) or st["state"] not in ENDED or \
                    (st["finished"] or st["started"] or 0) < asked["at"] - 5:
                return
            del data["asked"]
        ok = st["state"] == "succeeded"
        self.audit.write("Updated Proxer" if ok else "The update of Proxer failed", "settings",
                         f"{st['from'] or self.update.check.installed} to {asked['to']}", actor=str(asked["by"]),
                         via="system", outcome="ok" if ok else "failed", detail=st["error"])

    def newer(self) -> str | None:
        """The version of a newer release, as the last look found it."""
        data = self._load()
        if not data.get("looked") or self._stale(data):
            return None
        target = self.update.check.status()["target"]
        return str(target["version"]) if target["state"] == "update" else None

    def result(self) -> tuple[float | None, dict[str, str] | None]:
        """For the page Checks."""
        data = self._load()
        at = data.get("looked")
        if not at or self._stale(data):
            return None, None
        status = self.update.check.status()
        target = status["target"]
        if target["state"] == "update":
            return at, {"state": "warn", "text": f"Proxer {target['version']} is available"}
        if not status["remote"]["ok"]:
            return at, {"state": "warn", "text": "The releases could not be read"}
        return at, {"state": "ok", "text": f"Proxer {status['installed']['version']} is up to date"
                    if target["state"] == "current" else target["detail"]}
