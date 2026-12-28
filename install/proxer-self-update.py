#!/usr/bin/python3 -I
"""Runs an update of Proxer that was asked for in the web UI (as root, in the container).

The web service runs as its own user and has no way to become root. It writes the version it wants into
/run/proxer/update-request; systemd sees the file (proxer-self-update.path) and starts this program
(proxer-self-update.service), which decides on its own whether that is an update at all and then runs
`proxer-update`, the same command an admin types. What happened is in /var/lib/proxer-update, which only root
writes, outside of everything a rollback puts back.

The request comes from a service that talks to the network, so it is not trusted. It holds a version and nothing
else: no setting, no address, no option. It is dropped unless it is a small plain file of the service user with a
plain X.Y.Z that is newer than the installed version, and this install follows the releases. The release itself is
checked by the installer with PROXER_VERIFY=require: signed by a release key, or nothing happens.

Only the standard library of the system's Python (the one in /opt/proxer/venv is replaced by the update).
"""
from __future__ import annotations

import grp
import json
import os
import pwd
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

REQUEST_DIR = "/run/proxer"
REQUEST = "update-request"
STATE_DIR = Path("/var/lib/proxer-update")
WRAPPER = Path("/usr/local/bin/proxer-update")
GIT_CONFIG = Path("/opt/proxer/src/.git/config")
VENV = Path("/opt/proxer/venv")
SERVICE_USER = "proxer"

MAX_REQUEST = 32  # bytes: "X.Y.Z" and a newline
MAX_AGE = 600  # seconds: an older request was made for a moment that has passed
TIMEOUT = 60 * 60  # an update takes minutes; one that hangs is ended and rolled back
ROLLBACK_TIMEOUT = 15 * 60
MAX_LOG = 1024 * 1024
MAX_LINE = 600

VERSION = re.compile(r"(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})")
FOLLOWS_LATEST = re.compile(r"then export PROXER_VERSION=latest; fi$", re.M)
# As in backend/proxer/updatecheck.py: a repository whose releases can be checked, without credentials.
ORIGIN = re.compile(r'^\[remote "origin"\][^\[]*?^\s*url\s*=\s*(\S+)', re.M | re.S)
GITHUB = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/?")
# Lines of install/proxer-install.sh (backend/tests/test_selfupdate.py compares them).
ROLLING_BACK = "going back to the rollback point"
ROLLBACK_FAILED = "The rollback failed too"
REFUSAL_PAUSE = 1  # seconds

ESCAPES = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
SECRETS = (
    (re.compile(r"(://)[^/@\s]+@"), r"\1***@"),
    (re.compile(r"\bpxr_[A-Za-z0-9_-]+"), "pxr_***"),
    (re.compile(r"((?:TOKEN|SECRET|PASSWORD|PASSPHRASE|API_KEY)[A-Z_]*\s*[=:]\s*)\S+", re.I), r"\1***"),
    (re.compile(r"(Authorization:\s*).*", re.I), r"\1***"),
)


class Refused(Exception):
    """The request is not carried out; the text says why."""


# --- the request ---------------------------------------------------------------------------------
def read_request(directory: str, uid: int, now: float) -> str:
    """The version asked for. Nothing is followed, waited for or read beyond a few bytes."""
    folder = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        # O_NONBLOCK: opening a named pipe would wait for a writer
        fd = os.open(REQUEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=folder)
    except OSError as e:
        raise Refused("the request is not a plain file") from e
    finally:
        os.close(folder)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise Refused("the request is not a plain file")
        if st.st_uid != uid:
            raise Refused("the request does not come from the service user")
        if not 0 <= now - st.st_mtime + 5 <= MAX_AGE:
            raise Refused("the request is too old")
        raw = os.read(fd, MAX_REQUEST + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_REQUEST:
        raise Refused("the request is too long")
    text = raw.decode("ascii", "replace").removesuffix("\n")
    if not VERSION.fullmatch(text):
        raise Refused("the request does not name a version X.Y.Z")
    return text


def drop_request(directory: str) -> None:
    """Whatever lies there goes, also a folder; links in it are not followed."""
    path = os.path.join(directory, REQUEST)
    try:
        os.unlink(path)
    except IsADirectoryError:
        shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


# --- what is installed ---------------------------------------------------------------------------
def key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in version.split("."))


def installed_version() -> str:
    """Read from the installed package, which belongs to root; nothing of it is run."""
    for path in sorted(VENV.glob("lib/python3*/site-packages/proxer/__init__.py")):
        m = re.search(r'^__version__ = "([0-9.]+)"', path.read_text(), re.M)
        if m and VERSION.fullmatch(m[1]):
            return m[1]
    raise Refused("the installed version could not be read")


def check_install() -> None:
    """Only an install that follows the releases of a repository on github.com."""
    try:
        follows = bool(FOLLOWS_LATEST.search(WRAPPER.read_text()))
        origin = ORIGIN.search(GIT_CONFIG.read_text())
    except OSError as e:
        raise Refused("this install was not made from a git repository") from e
    if not follows:
        raise Refused("this install is pinned to a version or a branch: update it in a terminal")
    if not origin or not GITHUB.fullmatch(origin[1]):
        raise Refused("the releases of this repository cannot be checked: update in a terminal")


def service_runs() -> bool:
    return subprocess.run(["systemctl", "is-active", "-q", "proxer.service"], check=False).returncode == 0


def shuts_down() -> bool:
    """The container stops: systemd starts no service any more, the next start of the container does."""
    said = subprocess.run(["systemctl", "is-system-running"], check=False, capture_output=True, text=True).stdout
    return said.strip() == "stopping"


# --- state and log -------------------------------------------------------------------------------
def started_ticks(pid: int) -> int:
    """When a process started, in ticks since boot: with the pid it names one process, not a later one."""
    return int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19])


def boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


class State:
    """status.json: what the page shows. The web service reads it (backend/proxer/selfupdate.py)."""

    def __init__(self, directory: Path, gid: int):
        self.dir, self.gid = directory, gid
        directory.mkdir(mode=0o755, exist_ok=True)
        os.chmod(directory, 0o755)
        self.data: dict = {"pid": os.getpid(), "ticks": started_ticks(os.getpid()), "boot": boot_id()}

    def save(self, **values: object) -> None:
        self.data.update(values)
        tmp = self.dir / "status.json.tmp"
        tmp.unlink(missing_ok=True)
        with open(tmp, "x", encoding="utf-8") as f:
            json.dump(self.data, f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, self.dir / "status.json")

    def note(self, **values: object) -> None:
        """Like save(), but a full disk is no reason to stop: the installer needs somebody who reads its output."""
        try:
            self.save(**values)
        except OSError as e:
            print(f"the state could not be written ({type(e).__name__})", flush=True)

    def open_log(self):
        """A new log for each update. The service may read it, other users of the container may not."""
        path = self.dir / "update.log"
        path.unlink(missing_ok=True)
        f = open(path, "xb", buffering=0)  # noqa: SIM115 - the caller closes it
        os.chown(path, 0 if os.geteuid() == 0 else -1, self.gid)
        os.chmod(path, 0o640)
        return f


def clean(line: str) -> str:
    """A line of the installer as plain text, without what looks like a credential."""
    line = CONTROL.sub("", ESCAPES.sub("", line)).rstrip()
    for pattern, by in SECRETS:
        line = pattern.sub(by, line)
    return line[:MAX_LINE]


# --- the update ----------------------------------------------------------------------------------
def run_update(version: str, state: State, run: str) -> tuple[int, dict]:
    """`proxer-update` for this version, with an environment of its own. PROXER_TRACK: the install keeps
    following the latest release. ``run``: the installer writes it next to the name of its rollback point
    (STATE_DIR/point) before it replaces anything. Returns its exit code and what its output said."""
    env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LC_ALL": "C.UTF-8",
           "PROXER_VERSION": version, "PROXER_TRACK": "latest", "PROXER_VERIFY": "require",
           "PROXER_UPDATE_RUN": run}
    seen = {"error": "", "rollback": "none", "timeout": False, "stopped": False}
    log = state.open_log()  # before anything is changed; from here on no write may end this program
    proc: subprocess.Popen | None = None

    def end(sig: int) -> None:
        if proc:
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                pass

    def stopped(*_: object) -> None:
        seen["stopped"] = True
        end(signal.SIGTERM)

    # the container shuts down: the installer rolls back or is ended with this service
    signal.signal(signal.SIGTERM, stopped)
    proc = subprocess.Popen([str(WRAPPER)], env=env, cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, start_new_session=True)

    if seen["stopped"]:  # in the moment before there was a process to end
        end(signal.SIGTERM)

    def too_long() -> None:
        seen["timeout"] = True
        end(signal.SIGTERM)  # the installer rolls back

    timers = [threading.Timer(TIMEOUT, too_long), threading.Timer(TIMEOUT + ROLLBACK_TIMEOUT, end, [signal.SIGKILL])]
    for t in timers:
        t.daemon = True
        t.start()
    written = 0
    with log as out:
        assert proc.stdout is not None
        # a chunk at a time: a line without an end does not fill the memory
        for raw in iter(lambda: proc.stdout.readline(64 * 1024), b""):
            line = clean(raw.decode("utf-8", "replace"))
            text = line.strip()
            if text[:1] in ("…", "✔") and text[1:].strip():
                state.note(step=text[1:].strip())
            if text[:1] == "✘" and not seen["error"]:
                seen["error"] = text[1:].strip()
            if ROLLING_BACK in text:
                seen["rollback"] = "done"
                state.note(step="Going back to the version before")
            if ROLLBACK_FAILED in text:
                seen["rollback"] = "failed"
            if written < MAX_LOG:
                data = (line + "\n").encode()
                written += len(data)
                if written >= MAX_LOG:
                    data += b"(the log ends here: it is too long)\n"
                try:
                    out.write(data)
                except OSError:  # a full disk: read on, or a broken pipe ends the installer while it rolls back
                    pass
    code = proc.wait()
    for t in timers:
        t.cancel()
    return code, seen


def outcome(before: str, version: str, code: int, seen: dict) -> dict:
    """What is true afterwards: looked at, not taken from the exit code alone."""
    try:
        now = installed_version()
    except (Refused, OSError):
        now = ""
    runs = service_runs()
    if code == 0 and now == version and runs:
        return {"state": "succeeded", "installed": now, "error": "", "rollback": "none"}
    # "... The last log lines:" announces what is in the log only
    error = re.sub(r"(?<=\.)\s+[^.]*(\.\w+[^.]*)*:$", "", seen["error"].strip()) or \
        f"proxer-update ended with exit code {code}"
    if seen["timeout"]:
        error = f"the update took longer than {TIMEOUT // 60} minutes and was ended"
    elif seen["stopped"] and code != 0:
        error = "the update was stopped from outside, for example because the container was shut down"
    elif code == 0:
        error = f"the update went through, but Proxer {now or '(unknown)'} is installed" if now != version else \
            "the update went through, but proxer.service does not run"
    rollback = seen["rollback"]
    if rollback == "done" and (now != before or not (runs or shuts_down())):
        rollback = "failed"
    return {"state": "failed", "installed": now, "error": error, "rollback": rollback}


def main() -> int:
    if not os.path.lexists(os.path.join(REQUEST_DIR, REQUEST)):
        return 0
    try:
        user = pwd.getpwnam(SERVICE_USER)
        state = State(STATE_DIR, grp.getgrgid(user.pw_gid).gr_gid)
        before = version = ""
        try:
            version = read_request(REQUEST_DIR, user.pw_uid, time.time())
            before = installed_version()
            if key(version) <= key(before):
                raise Refused(f"Proxer {before} is installed, which is not older than {version}")
            check_install()
        except (Refused, OSError) as e:
            why = str(e) if isinstance(e, Refused) else f"it could not be checked ({type(e).__name__})"
            print(f"update request refused: {why}", flush=True)
            state.save(state="refused", **{"from": before, "to": version}, started=time.time(), finished=time.time(),
                       step="", error=why, rollback="none", installed=before)
            time.sleep(REFUSAL_PAUSE)  # the unit has no limit of its own on how often it starts
            return 0
        print(f"updating Proxer {before} to {version}", flush=True)
        # first the state, then the request goes: in between nobody sees "nothing is going on"
        run = str(time.time_ns())
        (STATE_DIR / "point").unlink(missing_ok=True)  # from here on: no note, no rollback point of this update
        state.save(state="running", run=run, **{"from": before, "to": version}, started=time.time(), finished=None,
                   step="Starting", error="", rollback="none", installed=before)
    finally:
        drop_request(REQUEST_DIR)
    code, seen = run_update(version, state, run)
    result = outcome(before, version, code, seen)
    for _ in range(5):  # the rollback has just made room, or somebody does
        try:
            state.save(finished=time.time(), step="", **result)
            break
        except OSError:
            time.sleep(REFUSAL_PAUSE)
    print(f"update {result['state']}" + (f": {result['error']}" if result["error"] else ""), flush=True)
    return 0 if result["state"] == "succeeded" else 1


if __name__ == "__main__":
    sys.exit(main())
