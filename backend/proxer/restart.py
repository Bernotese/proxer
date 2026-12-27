"""Restart Proxer's own service without any right to do so: the server ends in an orderly way with an exit code that
says "failed", and systemd (``Restart=on-failure`` in proxer.service) starts it again. It reads proxer.env anew then.

``serve()`` is what ``proxer serve`` runs; ``Restarter`` is what the API asks.
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
from collections.abc import Callable, Sequence
from typing import Any

log = logging.getLogger(__name__)

UNIT = "proxer.service"
EXIT_CODE = 75  # EX_TEMPFAIL: "try again"
OPEN_REQUESTS = 10  # seconds for requests that are under way (a live log never ends by itself)
LAST_RESORT = 60  # seconds after which a stop that hangs is cut off
GOING = "Proxer is about to restart: nothing is started until that is done"

_server: Any = None
_asked = False


def serve(config: Any) -> int:
    """Run the web server until it is told to stop. The exit code of the process."""
    global _server
    import uvicorn

    server = uvicorn.Server(config)
    _server = server
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    finally:
        _server = None
    if not server.started:
        return 3  # as uvicorn.run() does
    return EXIT_CODE if _asked else 0


def _stop() -> None:
    global _asked
    _asked = True
    timer = threading.Timer(LAST_RESORT, os._exit, (EXIT_CODE,))
    timer.daemon = True
    timer.start()
    _server.config.timeout_graceful_shutdown = OPEN_REQUESTS
    _server.should_exit = True


def supervised() -> str | None:
    """Why nothing would start this process again; None: systemd does."""
    if _server is None:
        return "This Proxer was not started with `proxer serve`."
    try:
        out = subprocess.run(["systemctl", "show", UNIT, "-p", "MainPID", "-p", "Restart"], capture_output=True,
                             text=True, timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return "This Proxer does not run as a systemd service, so nothing would start it again."
    said = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if said.get("MainPID") != str(os.getpid()):
        return f"This process is not {UNIT}, so nothing would start it again."
    if said.get("Restart") not in ("on-failure", "always"):
        return f"{UNIT} has Restart={said.get('Restart')}, so systemd would not start it again."
    return None


class CannotRestart(Exception):
    pass


class Restarter:
    """``holds``: other reasons not to restart now, each a call that gives the reason or None (an update of Proxer)."""

    def __init__(self, runner: Any, holds: Sequence[Callable[[], str | None]] = ()):
        self.runner = runner
        self.holds = list(holds)
        self._going = False

    def held(self) -> str | None:
        """For JobRunner.held: no run starts between the yes and the end of this process."""
        return GOING if self._going else None

    def _held_up(self) -> str | None:
        return self.held() or next((why for hold in self.holds if (why := hold())), None)

    def problem(self) -> str | None:
        """Why it cannot be restarted now, runs aside."""
        return self._held_up() or supervised()

    def request(self, actor: str) -> None:
        """JobBusy while a run is going or waits, CannotRestart with any other reason."""
        if why := self.problem():
            raise CannotRestart(why)
        with self.runner.quiet():
            if why := self._held_up():  # asked again: under the lock nothing can come in between
                raise CannotRestart(why)
            self._going = True
        log.warning("restarting Proxer: asked for by %s", actor)
        _stop()
