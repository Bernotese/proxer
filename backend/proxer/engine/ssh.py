"""How commands reach a guest. Every step sends a small bash script to ``bash -s`` over SSH."""
from __future__ import annotations

import logging
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)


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

    def __init__(self, host: str, user: str, key: Path, known_hosts: Path, control_dir: Path, port: int = 22):
        self.host, self.user, self.key, self.port = host, user, key, port
        self.known_hosts, self.control_dir = known_hosts, control_dir

    def argv(self) -> list[str]:
        self.control_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.known_hosts.parent.mkdir(parents=True, exist_ok=True)
        remote = "bash -s" if self.user == "root" else "sudo -n bash -s"
        return [
            "ssh", "-i", str(self.key), "-p", str(self.port),
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30",
            "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={self.known_hosts}",
            "-o", "ControlMaster=auto", "-o", f"ControlPath={self.control_dir}/%C", "-o", "ControlPersist=120",
            f"{self.user}@{self.host}", remote,
        ]

    def run(self, script: str, timeout: float = 900) -> Result:
        # Never log the script or its output: both can carry secret module inputs.
        t0 = time.monotonic()
        try:
            p = subprocess.run(self.argv(), input=script, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            log.warning("ssh %s@%s: timed out after %ds", self.user, self.host, int(timeout))
            return Result(124, "", f"timed out after {int(timeout)}s")
        except OSError as e:
            log.error("ssh %s@%s: cannot run ssh: %s", self.user, self.host, e)
            return Result(127, "", f"cannot run ssh: {e}")
        if p.returncode == 255:  # OpenSSH's own failure (unreachable, host key, auth), not the script's
            log.warning("ssh %s@%s: connection failed: %s", self.user, self.host,
                        (p.stderr.strip().splitlines() or ["no message"])[-1][:200])
        else:
            log.debug("ssh %s@%s: rc=%d in %.1fs (%d bytes sent)", self.user, self.host, p.returncode,
                      time.monotonic() - t0, len(script))
        return Result(p.returncode, p.stdout, p.stderr)


class LocalConnection:
    """Runs the scripts on this machine. For tests and for `proxer module test --local`."""

    host = "localhost"

    def run(self, script: str, timeout: float = 900) -> Result:
        p = subprocess.run(["bash", "-s"], input=script, capture_output=True, text=True, timeout=timeout)
        return Result(p.returncode, p.stdout, p.stderr)
