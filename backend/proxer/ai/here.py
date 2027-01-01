"""The model in the container of Proxer itself. This service only says whether it is wanted: a file with a random mark,
which systemd waits for (proxer-ai.path). Everything else, from the download to the running model, is done by
install/proxer-ai.py as a user of its own, and read from the status it writes."""
from __future__ import annotations

import json
import logging
import os
import platform
import secrets
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
MIB, GIB = 1 << 20, 1 << 30
# Measured: with 1.7 GB for itself the model is as fast as with more; with 1.4 GB it reads itself from the disk over and
# over, and slows the whole container down.
MEMORY_MB = 1750
MEMORY_FOR_ALL_MB = 3072  # what the container should have with the model in it
DISK = 2 * GIB  # the model and the program take 1.3 GB, and an update of Proxer needs room as well
CORES = 4  # the model uses no more (install/proxer-ai.py)
KEEP = "-keep"  # the end of a mark: the model stays in memory (install/proxer-ai.py)
LOOK_AGAIN = 60.0  # seconds until Proxmox is asked again for the own container, when it did not say
ANSWER_SECONDS = 60  # systemd starts the program at once


@dataclass
class Spots:
    """Where install/proxer-install.sh puts the parts. Tests name their own."""
    run: Path = Path("/run/proxer-ai")
    state: Path = Path("/var/lib/proxer-ai")
    unit: Path = Path("/etc/systemd/system/multi-user.target.wants/proxer-ai.path")
    meminfo: Path = Path("/proc/meminfo")


@dataclass
class Here:
    container: Callable[[], int | None] = lambda: None  # the ID of Proxer's own container, when Proxmox says it
    spots: Spots = field(default_factory=Spots)
    _id: int | None = None
    _asked: float | None = None

    @property
    def _file(self) -> Path:
        return self.spots.run / "on"

    def _mark(self) -> str:
        try:
            return self._file.read_text().strip()
        except (OSError, ValueError):
            return ""

    def _said(self) -> dict[str, Any]:
        try:
            data = json.loads((self.spots.state / "status.json").read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    # --- can it run here ----------------------------------------------------------------------
    def _memory(self) -> tuple[int, int]:
        """All of the container's memory and what is free of it, in MiB. (0, 0): not known."""
        try:
            rows = dict(line.split(":", 1) for line in self.spots.meminfo.read_text().splitlines() if ":" in line)
            return int(rows["MemTotal"].split()[0]) // 1024, int(rows["MemAvailable"].split()[0]) // 1024
        except (OSError, ValueError, KeyError, IndexError):
            return 0, 0

    def _pct(self, command: str) -> str:
        now = time.monotonic()
        if self._id is None and (self._asked is None or now - self._asked > LOOK_AGAIN):
            self._asked = now
            self._id = self.container()
        return f"pct {command}".replace("ID", str(self._id or "ID"), 1)

    def blocked(self) -> dict[str, str] | None:
        """Why the model cannot run here: ``text``, and the ``command`` on the Proxmox host that helps, or ""."""
        if platform.machine() != "x86_64":
            return {"text": "The model needs a 64-bit Intel or AMD processor.", "command": ""}
        if not self.spots.unit.is_symlink() or not os.access(self.spots.run, os.W_OK):
            return {"text": "The part that runs the model is not installed. Update Proxer once more.", "command": ""}
        total, free = self._memory()
        if total and free < MEMORY_MB:
            wanted = max(MEMORY_FOR_ALL_MB, -(-(total + MEMORY_MB - free) // 512) * 512)
            return {"text": f"Proxer's container has {total / 1024:.1f} GB of memory, and {free / 1024:.1f} GB of it "
                            f"are free. The model needs {MEMORY_MB / 1024:.1f} GB. Give the container more on the "
                            "Proxmox host; it counts at once, without a restart:",
                    "command": self._pct(f"set ID --memory {wanted}")}
        try:
            room = shutil.disk_usage(self.spots.state.parent).free
            there = any(self.spots.state.glob("*.gguf"))
        except OSError:
            return None
        if not there and room < DISK:
            return {"text": f"Proxer's container has {room / GIB:.1f} GB of free disk space, the model needs "
                            f"{DISK / GIB:.0f} GB. Make its disk larger on the Proxmox host:",
                    "command": self._pct("resize ID rootfs +4G")}
        return None

    def slow(self) -> dict[str, str] | None:
        """With more cores it would answer faster: ``text`` and the ``command``, or None."""
        cores = len(os.sched_getaffinity(0))
        if cores >= CORES:
            return None
        return {"text": f"Proxer's container has {cores} core{'' if cores == 1 else 's'}. The model can use {CORES} "
                        "and then answers faster. Run this on the Proxmox host; it counts at once, without a restart:",
                "command": self._pct(f"set ID --cores {CORES}")}

    # --- the switch ---------------------------------------------------------------------------
    def on(self, keep: bool = False) -> None:
        """Wanted, or wanted anew after it failed. ``keep``: it stays in memory, also when nobody asks."""
        new = self.spots.run / "on.new"
        new.write_text(secrets.token_hex(8) + (KEEP if keep else "") + "\n")
        new.chmod(0o644)  # read by another user
        os.replace(new, self._file)

    def off(self) -> None:
        self._file.unlink(missing_ok=True)

    def start(self, wanted: bool, keep: bool = False) -> None:
        """When Proxer starts: after a restart of the container the file is gone."""
        try:
            if not wanted:
                self.off()
            elif not self._mark():
                if why := self.blocked():
                    log.warning("the model of the AI mode is not started: %s", why["text"])
                else:
                    self.on(keep)
            elif self._mark().endswith(KEEP) != keep:  # proxer.yaml was changed, or put back
                self.on(keep)
        except OSError as e:
            log.warning("the model of the AI mode could not be started or stopped: %s", e)

    def status(self) -> tuple[str, str]:
        """(starting, what it does), (running, "") or (failed, why)."""
        mark, said = self._mark(), self._said()
        if not mark:
            why = self.blocked()
            return "failed", why["text"] if why else "The model is not started. Try again."
        if said.get("mark") != mark:
            try:
                waits = time.time() - self._file.stat().st_mtime
            except OSError:
                waits = 0.0
            if waits < ANSWER_SECONDS:
                return "starting", "Starting"
            return "failed", "The service of the model does not answer (systemctl status proxer-ai in the container)."
        text = str(said.get("text") or "")
        return {"loading": "starting", "running": "running"}.get(str(said.get("state")), "failed"), text
