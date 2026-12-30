"""Physical hosts: the bootstrap package and the connection check.

A host that Proxer did not build has no Proxer login. The **bootstrap package** is a small archive with
one shell script that the operator copies to the machine, unpacks and runs there as root. It creates the
login Proxer uses (Proxer's public key, passwordless sudo, no password) and nothing else: no module runs,
nothing is analysed. It holds no secret, only the public key. ``--check`` shows what it would do,
``--remove`` takes the login away again.

The **connection check** then logs in, reads a few facts (distribution, architecture, hardware) and
remembers that the host is connected. Runs leave a host alone until that has worked once.
"""
from __future__ import annotations

import io
import logging
import re
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Any

from ..models import Host
from . import EngineError
from .ssh import Connection, SSHConnection

log = logging.getLogger(__name__)

# What the bootstrap package and the built-in modules are made for. dpkg architecture names.
SUPPORTED_OS: dict[str, dict[str, Any]] = {
    "debian": {"label": "Debian, Raspberry Pi OS (64-bit)", "versions": ["12", "13"], "note": ""},
    "ubuntu": {"label": "Ubuntu", "versions": ["22.04", "24.04", "26.04"], "note": ""},
    "raspbian": {"label": "Raspberry Pi OS (32-bit)", "versions": ["12", "13"],
                 "note": "no vulnerability scan (OSV.dev does not cover it); some modules have no 32-bit packages"},
}
SUPPORTED_ARCH: dict[str, str] = {"amd64": "64-bit PC (x86-64)", "arm64": "64-bit ARM", "armhf": "32-bit ARM"}
SCRIPT = Path(__file__).with_name("bootstrap.sh")
KEY_RE = re.compile(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)) [A-Za-z0-9+/]+=*( [A-Za-z0-9@._-]+)?\Z")


def support() -> dict:
    return {"os": [{"id": k, **v} for k, v in SUPPORTED_OS.items()],
            "arch": [{"id": k, "label": v} for k, v in SUPPORTED_ARCH.items()]}


def support_note(os_id: str, version: str, arch: str) -> str | None:
    """Why this system is not (fully) supported, or None."""
    entry = SUPPORTED_OS.get(os_id)
    if entry is None:
        return f"{os_id or 'unknown distribution'} is not supported: the modules need Debian, Ubuntu or Raspberry Pi OS"
    if version not in entry["versions"]:
        return f"{entry['label']} {version or '(no version)'} is not tested (supported: {', '.join(entry['versions'])})"
    if arch not in SUPPORTED_ARCH:
        return f"architecture {arch or 'unknown'} is not supported ({', '.join(SUPPORTED_ARCH)})"
    return entry["note"] or None


# --- bootstrap package ---------------------------------------------------------------------------
def bootstrap_script(host: Host, public_key: str) -> str:
    """bootstrap.sh for this host. Every value put into it is checked to be free of shell syntax."""
    key = " ".join(public_key.split())
    if not KEY_RE.match(key):
        raise EngineError("Proxer's SSH public key is missing or not readable")
    values = {"HOST_NAME": host.name, "HOST_USER": host.user, "HOST_PORT": str(host.ssh_port), "PROXER_KEY": key,
              "SUPPORTED_OS": " ".join(f"{o}:{v}" for o, e in SUPPORTED_OS.items() for v in e["versions"]),
              "SUPPORTED_ARCH": " ".join(SUPPORTED_ARCH)}
    text = SCRIPT.read_text()
    for k, v in values.items():
        if "'" in v or "\n" in v:
            raise EngineError(f"bootstrap: {k} has a character that is not allowed")
        text, n = re.subn(rf"^{k}=.*$", lambda _m, k=k, v=v: f"{k}='{v}'", text, count=1, flags=re.M)
        if n != 1:
            raise EngineError(f"bootstrap: the script template has no {k}")
    return text


README = """Proxer bootstrap package for {name}

Sets up the login Proxer manages this machine with: the user "{user}" with Proxer's public
SSH key and passwordless sudo. Nothing else is installed or changed, and the package contains
no secret.

Supported: {supported}
Architectures: {arch}

On {name}, as root (or with sudo), in this folder:

    sudo bash bootstrap.sh --check     show what it would do
    sudo bash bootstrap.sh             set it up (running it again is safe)
    sudo bash bootstrap.sh --remove    take the login away again

Then open the host in Proxer and press "Check connection". Compare the host key fingerprint
shown there with the one the script prints at the end.
"""


def bootstrap_archive(host: Host, public_key: str) -> bytes:
    """proxer-bootstrap-<name>.tar.gz: one folder with bootstrap.sh and README.txt."""
    folder = f"proxer-bootstrap-{host.name}"
    readme = README.format(name=host.name, user=host.user, arch=", ".join(SUPPORTED_ARCH), supported="; ".join(
        f"{e['label']} {', '.join(e['versions'])}" for e in SUPPORTED_OS.values()))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text, mode in (("bootstrap.sh", bootstrap_script(host, public_key), 0o755),
                                 ("README.txt", readme, 0o644)):
            data = text.encode()
            info = tarfile.TarInfo(f"{folder}/{name}")
            info.size, info.mode, info.mtime = len(data), mode, int(time.time())
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# --- connection check ------------------------------------------------------------------------------
CHECK_SCRIPT = r'''
. /etc/os-release 2>/dev/null
one() { printf '%s=%s\n' "$1" "$(printf '%s' "$2" | tr -d '\000' | tr '\n' ' ' | cut -c1-200)"; }
one uid "$(id -u)"
one os_id "${ID:-}"
one os_version "${VERSION_ID:-}"
one os_name "${PRETTY_NAME:-}"
one arch "$(dpkg --print-architecture 2>/dev/null || uname -m)"
one kernel "$(uname -r)"
one hostname "$(hostname)"
one cpus "$(nproc)"
one memory_mb "$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)"
one model "$(cat /proc/device-tree/model 2>/dev/null || cat /sys/class/dmi/id/product_name 2>/dev/null)"
one virt "$(systemd-detect-virt 2>/dev/null)"
'''
FACT_KEYS = ("os_id", "os_version", "os_name", "arch", "kernel", "hostname", "cpus", "memory_mb", "model", "virt")


def explain(err: str, host: Host) -> str:
    """A readable reason for a failed login; ssh's own last line otherwise."""
    low = err.lower()
    if "host key verification failed" in low or "host identification has changed" in low:
        return ("the host key is not the one remembered for this host. After a reinstall, compare the new "
                "fingerprint and forget the old key; otherwise another machine may be answering")
    if "permission denied" in low:
        return (f"{host.address} does not accept Proxer's key for the user {host.user}: run the bootstrap package "
                f"on it first")
    if "sudo" in low and ("password" in low or "not allowed" in low or "not in the sudoers" in low
                          or "command not found" in low):
        return f"the login works, but {host.user} may not use sudo without a password: run the bootstrap package again"
    last = (err.strip().splitlines() or ["no answer"])[-1]
    return re.sub(r"[^\x20-\x7e]", "?", last)[:200]


def check_connection(conn: Connection, host: Host) -> dict[str, Any]:
    """Log in and read the facts: {ok, error, facts, note}. Changes nothing on the host."""
    if isinstance(conn, SSHConnection):
        conn.unshare()  # a login from minutes ago says nothing about the key and the host key of now
    r = conn.run(CHECK_SCRIPT, timeout=60)
    if not r.ok:
        return {"ok": False, "error": explain(r.err or r.out, host), "facts": None, "note": None}
    vals = dict(ln.split("=", 1) for ln in r.out.splitlines() if "=" in ln)
    if vals.get("uid", "").strip() != "0":
        return {"ok": False, "error": f"commands do not run as root on {host.address}", "facts": None, "note": None}
    facts: dict[str, Any] = {k: vals.get(k, "").strip() for k in FACT_KEYS}
    for k in ("cpus", "memory_mb"):
        facts[k] = int(facts[k]) if facts[k].isdigit() else 0
    return {"ok": True, "error": None, "facts": facts,
            "note": support_note(facts["os_id"], facts["os_version"], facts["arch"])}


def fingerprints(known_hosts: Path) -> list[str]:
    """The remembered host key(s) of a machine as ``SHA256:... (ED25519)``."""
    if not known_hosts.exists():
        return []
    try:
        out = subprocess.run(["ssh-keygen", "-l", "-f", str(known_hosts)], capture_output=True, text=True, timeout=10,
                             check=False).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("host key fingerprint not readable: %s", type(e).__name__)
        return []
    found = []
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) >= 3 and parts[1].startswith("SHA256:"):
            found.append(f"{parts[1]} {parts[-1]}")
    return found
