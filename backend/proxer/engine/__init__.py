"""Proxer's native engine: Proxmox API for VMs and images, SSH + modules for guests.

    vms.py      desired VM spec vs. what Proxmox has -> plan -> apply; drift and adopt
    images.py   cloud image -> verified download -> baked, versioned template
    modules.py  module format (module.yaml) and the runner (check, fix, handlers)
    steps.py    the step types a module can use (package, file, template, service, ...)
    ssh.py      how commands reach a guest
    cron.py     cron expressions for schedules
"""
from __future__ import annotations

from typing import Any, Protocol


class Reporter(Protocol):
    def log(self, line: str) -> None: ...
    def event(self, etype: str, **data: Any) -> None: ...


class NullReporter:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.events: list[dict] = []

    def log(self, line: str) -> None:
        self.lines.append(line)

    def event(self, etype: str, **data: Any) -> None:
        self.events.append({"type": etype, **data})


class EngineError(Exception):
    pass
