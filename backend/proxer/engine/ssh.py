"""How commands reach a guest. Every step sends a small bash script to ``bash -s`` over SSH."""
from __future__ import annotations

import hashlib
import logging
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)
# A guest is not trusted: what it prints is kept up to this size, then the run is stopped.
MAX_OUTPUT = 32 * 2**20


def _run_capped(argv: list[str], script: str, timeout: float, limit: int = MAX_OUTPUT) -> tuple[int, str, str]:
    """Like subprocess.run(capture_output=True), but stdout and stderr together never grow past
    ``limit`` bytes in memory (the process is killed), and undecodable bytes never raise."""
    import threading

    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    bufs: dict[str, bytearray] = {"out": bytearray(), "err": bytearray()}
    state = {"size": 0, "over": False}
    lock = threading.Lock()

    def pump(stream, key: str) -> None:
        for chunk in iter(lambda: stream.read(65536), b""):
            with lock:
                state["size"] += len(chunk)
                if state["size"] > limit:
                    state["over"] = True
                else:
                    bufs[key] += chunk
            if state["over"]:
                p.kill()
                break
        stream.close()

    def feed() -> None:
        try:
            p.stdin.write(script.encode())
            p.stdin.close()
        except OSError:
            pass  # the process ended before it read everything; its exit code tells why

    threads = [threading.Thread(target=pump, args=(p.stdout, "out"), daemon=True),
               threading.Thread(target=pump, args=(p.stderr, "err"), daemon=True),
               threading.Thread(target=feed, daemon=True)]
    for t in threads:
        t.start()
    try:
        rc = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        raise
    finally:
        for t in threads:
            t.join(timeout=5)
    out, err = bufs["out"].decode(errors="replace"), bufs["err"].decode(errors="replace")
    if state["over"]:
        return 1, out, err + f"\noutput larger than {limit // 2**20} MiB: stopped"
    return rc, out, err


@dataclass
class Result:
    rc: int
    out: str
    err: str

    @property
    def ok(self) -> bool:
        return self.rc == 0


class Connection(Protocol):
    host: str

    def run(self, script: str, timeout: float = 900) -> Result: ...


class SSHConnection:
    """OpenSSH with connection sharing, so a module run is one TCP connection per guest."""

    def __init__(self, host: str, user: str, key: Path, known_hosts: Path, control_dir: Path, port: int = 22,
                 alias: str | None = None, rekey: Path | None = None):
        self.host, self.user, self.key, self.port = host, user, key, port
        # This file exists while a new host key is expected (Engine.expect_new_host_key): one changed key
        # is then accepted, and the file is gone.
        self.rekey = rekey
        # The host key is remembered per machine (alias), not per address: a guest that reports another
        # machine's IP presents the wrong key and is refused instead of silently trusted.
        self.alias = alias
        self.known_hosts, self.control_dir = known_hosts, control_dir

    def control_path(self) -> Path:
        """One socket per machine, not per address: two VM entries with the same user, host and port
        must not share an open connection (the alias is the machine's identity)."""
        ident = f"{self.alias or ''}|{self.user}|{self.host}|{self.port}|{self.key}"
        return self.control_dir / hashlib.sha256(ident.encode()).hexdigest()[:32]

    def unshare(self, how: str = "stop") -> None:
        """The next command logs in anew instead of using the shared connection. ``stop`` lets commands that
        are running on it finish, ``exit`` ends them."""
        if not self.control_path().exists():
            return
        try:
            subprocess.run(["ssh", "-O", how, "-o", f"ControlPath={self.control_path()}", "proxer-guest"],
                           capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.debug("%s: shared ssh connection not closed: %s", self.host, type(e).__name__)
        self.control_path().unlink(missing_ok=True)

    def argv(self) -> list[str]:
        self.control_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.known_hosts.parent.mkdir(parents=True, exist_ok=True)
        remote = "bash -s" if self.user == "root" else "sudo -n bash -s"
        return [
            "ssh", "-i", str(self.key), "-p", str(self.port),
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30",
            "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={self.known_hosts}",
            *(["-o", f"HostKeyAlias={self.alias}", "-o", "CheckHostIP=no"] if self.alias else []),
            "-o", "ControlMaster=auto", "-o", f"ControlPath={self.control_path()}", "-o", "ControlPersist=120",
            f"{self.user}@{self.host}", remote,
        ]

    def run(self, script: str, timeout: float = 900) -> Result:
        # Never log the script or its output: both can carry secret module inputs.
        t0 = time.monotonic()
        try:
            rc, out, err = _run_capped(self.argv(), script, timeout)
        except subprocess.TimeoutExpired:
            log.warning("ssh %s@%s: timed out after %ds", self.user, self.host, int(timeout))
            return Result(124, "", f"timed out after {int(timeout)}s")
        except OSError as e:
            log.error("ssh %s@%s: cannot run ssh: %s", self.user, self.host, e)
            return Result(127, "", f"cannot run ssh: {e}")
        if rc == 255 and self.rekey and self.rekey.exists() and "host key verification failed" in err.lower():
            log.info("%s: new SSH host key accepted, it was expected after the cloud-init change", self.alias)
            self.known_hosts.unlink(missing_ok=True)
            self.rekey.unlink(missing_ok=True)
            return self.run(script, timeout)
        if rc == 255:  # OpenSSH's own failure (unreachable, host key, auth), not the script's
            log.warning("ssh %s@%s: connection failed: %s", self.user, self.host,
                        (err.strip().splitlines() or ["no message"])[-1][:200])
        else:
            log.debug("ssh %s@%s: rc=%d in %.1fs (%d bytes sent)", self.user, self.host, rc,
                      time.monotonic() - t0, len(script))
        return Result(rc, out, err)


class LocalConnection:
    """Runs the scripts on this machine. For tests and for `proxer module test --local`."""

    host = "localhost"

    def run(self, script: str, timeout: float = 900) -> Result:
        try:
            return Result(*_run_capped(["bash", "-s"], script, timeout))
        except subprocess.TimeoutExpired:
            return Result(124, "", f"timed out after {int(timeout)}s")
