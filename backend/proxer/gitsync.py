"""Mirror of the workspace repo in a private git repository (proxer.yaml ``git_remote``).

After every commit of the workspace one background thread pushes the history to the remote over SSH,
with a key pair that Proxer creates for this and nothing else. The request that made the commit never
waits for it. Rules:

- **Push only, never forced.** When the remote branch has commits the workspace does not have, the push
  is refused and shown as an error; nothing on the remote is overwritten and nothing is pulled.
- **Own key, own known_hosts**, both in ``CONFIG_DIR/git-sync`` (outside the workspace, part of
  ``proxer backup``). The private key is read by ssh from its file and by nobody else: it is in no API
  answer, log line or error text.
- **Host keys: trust on first use.** The first contact stores the host key
  (``StrictHostKeyChecking=accept-new``), the status shows its fingerprint to compare. A host key that
  changed later is an error until an admin forgets the stored one.
- git and ssh see only an SSH address that the settings model checked, ``GIT_ALLOW_PROTOCOL=ssh`` and
  no user or system ssh configuration.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shlex
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .models import GitRemote, git_remote_host
from .vault import generate_ssh_key

log = logging.getLogger(__name__)

KEY_NAME = "id_ed25519"
KEY_COMMENT = "proxer-git-sync"

# kind -> what the UI shows. The detail from git/ssh is appended in brackets, cleaned and cut.
MESSAGES = {
    "rejected": "The remote branch has commits that this workspace does not have. Proxer never overwrites them: "
                "use an empty repository or another branch, or bring the two histories together by hand.",
    "remote_rejected": "The remote refused the push (a protected branch or a rule of the server).",
    "host_key": "The host key of the remote is not the one Proxer stored at the first contact. If the server was "
                "set up again, forget the stored host key and try again; otherwise somebody may be in between.",
    "read_only": "Proxer's key may only read this repository. Give the deploy key write access.",
    "auth": "The remote did not accept Proxer's key, or the repository does not exist. Add the public key to the "
            "repository as a deploy key with write access and check the address.",
    "network": "The remote cannot be reached.",
    "timeout": "The remote did not answer in time.",
    "error": "The push failed.",
}
RETRY_KINDS = {"network", "timeout"}
# git's and ssh's boilerplate around the one line that says what happened
_NOISE = ("hint:", "To ", "Done", "@@@", "fatal: Could not read from remote repository", "Please make sure you have",
          "and the repository exists", "error: failed to push some refs", "!")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


class GitSyncError(Exception):
    def __init__(self, kind: str, detail: str = ""):
        self.kind, self.detail = kind, detail
        self.message = MESSAGES.get(kind, MESSAGES["error"]) + (f" ({detail})" if detail else "")
        super().__init__(self.message)


def classify(output: str) -> str:
    """Which kind of failure git's and ssh's output (stdout + stderr, C locale) describes."""
    low = output.lower()
    if "[remote rejected]" in low:
        return "remote_rejected"
    if "[rejected]" in low or "non-fast-forward" in low or "(fetch first)" in low:
        return "rejected"
    if "host identification has changed" in low or "host key verification failed" in low:
        return "host_key"
    if "marked as read only" in low or "read-only" in low or "write access" in low:
        return "read_only"
    if "permission denied" in low or "repository not found" in low or "does not appear to be a git repository" in low \
            or "access denied" in low or "not authorized" in low:
        return "auth"
    if any(t in low for t in ("could not resolve hostname", "connection refused", "connection timed out",
                              "network is unreachable", "no route to host", "connection reset",
                              "connection closed", "operation timed out", "temporary failure in name resolution")):
        return "network"
    return "error"


class GitSsh:
    """git over SSH with a key pair of its own and its own known_hosts, both in ``home``. ``repo``: where git runs."""
    ssh = "ssh"  # tests put a stand-in here
    comment = KEY_COMMENT

    def __init__(self, repo: Path, home: Path):
        self.repo = repo
        self.home = home
        self.key = home / KEY_NAME
        self.known_hosts = home / "known_hosts"
        self._lock = threading.Lock()  # one git push / dry run at a time
        self._files = threading.Lock()  # key files and state file

    # --- key and host keys ---------------------------------------------------
    def public_key(self) -> str:
        """The public half of the key; the pair is created on first use."""
        with self._files:
            pub = self.key.with_name(KEY_NAME + ".pub")
            try:
                if self.key.exists():
                    text = pub.read_text().strip()
                    if text:
                        return text
            except OSError as e:
                log.warning("git remote: cannot read the public key (%s); creating a new pair", type(e).__name__)
            return self._write_key()

    def new_key(self) -> str:
        """Replace the key pair. The old public key stops working as soon as it is removed at the remote."""
        with self._lock, self._files:
            return self._write_key()

    def _write_key(self) -> str:
        private, public = generate_ssh_key(self.comment)
        self.home.mkdir(parents=True, exist_ok=True)
        os.chmod(self.home, 0o700)
        for path, text, mode in ((self.key, private, 0o600), (self.key.with_name(KEY_NAME + ".pub"), public + "\n",
                                                             0o644)):
            tmp = path.with_name(f".{path.name}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.chmod(tmp, mode)
            tmp.replace(path)
        log.info("git remote: new SSH key pair created")
        return public

    def host_keys(self) -> list[dict]:
        """The host keys stored at first contact: host, key type and SHA256 fingerprint."""
        if not self.known_hosts.exists():
            return []
        try:
            res = subprocess.run(["ssh-keygen", "-l", "-E", "sha256", "-f", str(self.known_hosts)],
                                 capture_output=True, text=True, timeout=10, env={**os.environ, "LC_ALL": "C"})
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("git remote: cannot list the stored host keys (%s)", type(e).__name__)
            return []
        rows = []
        for line in res.stdout.splitlines():
            m = re.match(r"^\d+ (SHA256:\S+) (\S+) \((\S+)\)$", line.strip())
            if m:
                rows.append({"host": m[2].split(",")[0], "type": m[3], "fingerprint": m[1]})
        return rows

    def forget_host_keys(self) -> None:
        with self._lock:
            self.known_hosts.unlink(missing_ok=True)
        log.info("git remote: stored host keys removed")

    def _env(self) -> dict[str, str]:
        ssh = [self.ssh, "-F", "/dev/null", "-i", str(self.key),
               "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "BatchMode=yes",
               "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
               "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={self.known_hosts}",
               "-o", "GlobalKnownHostsFile=/dev/null", "-o", "HashKnownHosts=no", "-o", "UpdateHostKeys=no",
               "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=15",
               "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "-o", "LogLevel=ERROR"]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "SSH_"))}
        env.update({
            "GIT_SSH_COMMAND": " ".join(shlex.quote(a) for a in ssh), "GIT_SSH_VARIANT": "ssh",
            "GIT_ALLOW_PROTOCOL": "ssh", "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
            "LC_ALL": "C", "LANGUAGE": "C",
        })
        return env

    def _clean(self, text: str) -> str:
        """git's/ssh's own words for the UI: one line, no control characters, no local paths, cut."""
        text = text.replace(str(self.home), "…").replace(str(self.repo), "…")
        lines = [" ".join(_CONTROL.sub(" ", line).split()) for line in text.splitlines()]
        lines = [line for line in lines if line and not line.startswith(_NOISE)]
        return " · ".join(lines)[:300]


class GitSync(GitSsh):
    debounce = 2.0  # seconds without a new commit before the push starts
    retry = 900.0  # a push that failed on the network is tried again after this long
    push_timeout = 120
    test_timeout = 40

    def __init__(self, repo: Path, home: Path, state_file: Path, remote: Callable[[], GitRemote]):
        super().__init__(repo, home)
        self.state_file = state_file
        self._remote = remote
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._retry = False
        self._busy = False
        self.on_failure: Callable[[str], None] = lambda kind: None  # the first failed push after one that worked

    # --- state -----------------------------------------------------------------
    def _state(self) -> dict:
        try:
            data = json.loads(self.state_file.read_text())
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            log.warning("git remote: unreadable state file (%s)", type(e).__name__)
            return {}

    def _save_state(self, **values: object) -> None:
        with self._files:
            data = {**self._state(), **values}
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_name(f".{self.state_file.name}.tmp")
            tmp.write_text(json.dumps(data, indent=2))
            tmp.replace(self.state_file)

    def status(self) -> dict:
        remote = self._remote()
        state = self._state()
        last = state.get("last_sync")
        head = self._rev("HEAD")
        pending = None
        if remote.url and head:
            same = bool(last) and last.get("url") == remote.url and last.get("branch") == remote.branch
            base = last.get("commit") if same else None
            pending = self._count(f"{base}..HEAD") if base and self._rev(base) else None
            if pending is None:
                pending = self._count("HEAD") or 0
        return {
            "configured": bool(remote.url), "url": remote.url, "branch": remote.branch,
            "host": git_remote_host(remote.url) if remote.url else None,
            "public_key": self.public_key(), "host_keys": self.host_keys(),
            "head": head, "pending": pending, "syncing": self._busy,
            "last_sync": last, "last_error": state.get("last_error"),
        }

    # --- pushing ---------------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="git-sync", daemon=True)
        self._thread.start()
        self._wake.set()  # whatever was committed while Proxer was down

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None

    def notify(self) -> None:
        """A commit happened (or the settings changed): push soon. Never blocks, never raises."""
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            fired = self._wake.wait(self.retry if self._retry else None)
            if self._stop.is_set():
                return
            if fired:  # several commits in a row (a job, an import) become one push
                for _ in range(15):
                    self._wake.clear()
                    if self._stop.wait(self.debounce):
                        return
                    if not self._wake.is_set():
                        break
            try:
                if self._remote().url:
                    self.sync(background=True)
                else:
                    self._retry = False
            except GitSyncError:
                pass  # recorded and logged by sync()
            except Exception as e:  # noqa: BLE001 - the thread must survive a broken proxer.yaml
                log.warning("git remote: the background push failed: %s", type(e).__name__)

    def sync(self, background: bool = False) -> dict:
        """Push the workspace's history now. Returns the status; raises GitSyncError with what went wrong."""
        remote = self._remote()
        if not remote.url:
            raise GitSyncError("error", "no git remote is set")
        with self._lock:
            self._busy = True
            try:
                head = self._rev("HEAD")
                if not head:
                    raise GitSyncError("error", "the workspace has no commit yet")
                last = self._state().get("last_sync") or {}
                if background and (last.get("commit"), last.get("url"), last.get("branch")) == \
                        (head, remote.url, remote.branch):
                    self._retry = False
                    return self.status()  # nothing new since the last push
                self._push(remote, f"{head}:refs/heads/{remote.branch}", self.push_timeout)
            except GitSyncError as e:
                self._retry = e.kind in RETRY_KINDS
                first = background and not self._state().get("last_error")  # by hand: whoever pushes sees it
                self._save_state(last_error={"at": time.time(), "kind": e.kind, "message": e.message})
                log.warning("git remote: push failed (%s)", e.kind)
                if first:
                    self.on_failure(e.kind)
                raise
            finally:
                self._busy = False
            self._retry = False
            self._save_state(last_sync={"at": time.time(), "commit": head, "url": remote.url, "branch": remote.branch},
                             last_error=None)
            log.info("git remote: workspace pushed up to %s", head[:10])
        return self.status()

    def test(self) -> dict:
        """Connection test: a push that sends nothing. Says whether the remote can be reached, takes
        Proxer's key and could take the workspace's history. Changes nothing but the stored host key."""
        remote = self._remote()
        if not remote.url:
            return {"ok": False, "kind": "error", "message": "Save an address first."}
        with self._lock:
            try:
                head = self._rev("HEAD") or "HEAD"
                self._push(remote, f"{head}:refs/heads/{remote.branch}", self.test_timeout, dry_run=True)
            except GitSyncError as e:
                return {"ok": False, "kind": e.kind, "message": e.message}
        return {"ok": True, "kind": None,
                "message": f"Connected: the remote takes Proxer's key and the branch {remote.branch} can take "
                           "this workspace's history."}

    def _push(self, remote: GitRemote, refspec: str, timeout: int, dry_run: bool = False) -> None:
        self.public_key()  # makes sure the pair exists
        args = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.ext.allow=never", "push", "--porcelain"]
        if dry_run:
            args.append("--dry-run")
        args += ["--", str(remote.url), refspec]
        try:
            res = subprocess.run(args, cwd=self.repo, env=self._env(), capture_output=True, text=True,
                                 timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as e:
            raise GitSyncError("timeout", f"no answer within {timeout} s") from e
        except OSError as e:
            raise GitSyncError("error", f"git cannot be started: {type(e).__name__}") from e
        if res.returncode != 0:
            output = f"{res.stdout}\n{res.stderr}"
            kind = classify(output)
            # ssh's long warning about a changed host key adds nothing to Proxer's own sentence
            raise GitSyncError(kind, "" if kind == "host_key" else self._clean(res.stderr or res.stdout))

    def _rev(self, rev: str) -> str | None:
        if not re.fullmatch(r"HEAD|[0-9a-f]{7,64}", rev):
            return None
        return self._git("rev-parse", "-q", "--verify", f"{rev}^{{commit}}")

    def _count(self, rng: str) -> int | None:
        out = self._git("rev-list", "--count", rng)
        return int(out) if out and out.isdigit() else None

    def _git(self, *args: str) -> str | None:
        try:
            res = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.debug("git remote: git %s did not run (%s)", args[0], type(e).__name__)
            return None
        return res.stdout.strip() if res.returncode == 0 else None
