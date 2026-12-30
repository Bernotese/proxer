"""Logging for the service: one place that sets it up, levels, redaction and a small in-memory buffer.

Everything logs through the standard ``logging`` module under the ``proxer`` logger
(``log = logging.getLogger(__name__)`` in each module). ``setup()`` is called once by ``proxer serve``:

- level: ``PROXER_LOG_LEVEL`` (debug, info, warning, error; default info). The workspace setting
  ``log_level`` wins when it is set, and changing it in the UI applies at once (``set_level``).
- format: ``PROXER_LOG_FORMAT=text`` (default, one line for journald) or ``json`` (one object per line).
- ``PROXER_LOG_FILE``: additionally write to this file (rotated at 5 MB, 5 files kept).

What the levels mean here:

- error:   something failed that should not: unhandled exceptions (with traceback), internal job errors
- warning: refused or failed things an admin should see: failed logins, 401/403/5xx, failed jobs,
           missed schedules, unreadable workspace files, failed notifications
- info:    what happened: start/stop, logins, jobs started and finished, every changing API request
- debug:   how it happened: every request, every Proxmox API call, every SSH run (never its script)

Secrets never belong in a log line. As a second line of defence every record passes ``redact()``,
which masks API tokens, bearer headers, webhook URLs, URL passwords and ``password=``-like pairs.
"""
from __future__ import annotations

import collections
import json
import logging
import logging.handlers
import os
import re
import sys
import threading
import time
from typing import Any

LEVELS = ("debug", "info", "warning", "error")
DEFAULT_LEVEL = "info"
BUFFER_SIZE = 2000
ROOT = "proxer"

# Every line passes these, also one with a path or a name somebody sent without a login: each has to take time in
# proportion to the length of the text. So nothing that can match anywhere starts with a repetition.
_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    # Proxmox API token header value: PVEAPIToken=user@realm!name=uuid
    (re.compile(r"(PVEAPIToken=[^=\s]+=)[0-9a-fA-F-]{8,}"), r"\1***"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1***"),
    # Proxer's own tokens (API tokens and job trigger tokens)
    (re.compile(r"\b(px[rj]_)[A-Za-z0-9_-]{8,}"), r"\1***"),
    (re.compile(r"(?i)(https://[a-z.]*discord(?:app)?\.com/api/webhooks/)\S+"), r"\1***"),
    (re.compile(r"(://[^/\s:@]+):[^@\s/]+@"), r"\1:***@"),
    # key=value and "key": "value" pairs, and `password: value`. Plain prose such as "API token: set
    # it in ..." and a bare `token:name` (an actor) stay readable. The word is looked at once, from its start.
    (re.compile(r"(?i)((?<![\w-])(?=[\w-]*?(?:password|passwd|secret|token|api[_-]?key|authorization))[\w-]++"
                r"(?:[\"']?\s*=\s*|[\"']\s*:\s*))(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"), r"\1***"),
    (re.compile(r"(?i)((?<![\w-])(?=[\w-]*?(?:password|passwd|secret))[\w-]++:\s+)"
                r"(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"), r"\1***"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
     "***private key***"),
]


def redact(text: str) -> str:
    """Mask everything in ``text`` that looks like a credential."""
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text


class RedactFilter(logging.Filter):
    """Formats the record early and masks credentials in the message and in the traceback."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string must not lose the line
            msg = str(record.msg)
        # One record is one line: user-supplied text (names, paths) cannot forge further log lines.
        record.msg, record.args = redact(msg).replace("\r", "\\r").replace("\n", "\\n"), None
        if record.exc_info and not record.exc_text:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


class TextFormatter(logging.Formatter):
    """``LEVEL logger: message key=value ...``. journald adds the time, a log file gets it from here."""

    def __init__(self, with_time: bool = False):
        super().__init__()
        self.with_time = with_time

    def format(self, record: logging.LogRecord) -> str:
        name = record.name.removeprefix(ROOT + ".")
        line = f"{record.levelname:<7} {name}: {record.getMessage()}"
        if self.with_time:
            line = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(record.created)) + " " + line
        if record.exc_text:
            line += "\n" + record.exc_text
        return line


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(entry(record), ensure_ascii=False)


def entry(record: logging.LogRecord) -> dict[str, Any]:
    out: dict[str, Any] = {"t": round(record.created, 3), "level": record.levelname.lower(),
                           "logger": record.name, "msg": record.getMessage()}
    if record.exc_text:
        out["trace"] = record.exc_text
    return out


class BufferHandler(logging.Handler):
    """The last BUFFER_SIZE records, for ``GET /api/logs`` (the System log in the UI)."""

    def __init__(self, size: int = BUFFER_SIZE):
        super().__init__(level=logging.DEBUG)
        self.records: collections.deque[dict[str, Any]] = collections.deque(maxlen=size)
        self._seq = 0
        self._seq_lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        e = entry(record)
        with self._seq_lock:
            self._seq += 1
            e["seq"] = self._seq
            self.records.append(e)

    def tail(self, limit: int = 200, level: str = "debug", after: int = 0, query: str = "") -> list[dict[str, Any]]:
        floor = logging.getLevelName(normalise(level).upper())
        q = query.lower()
        with self._seq_lock:
            rows = [r for r in self.records
                    if r["seq"] > after and logging.getLevelName(r["level"].upper()) >= floor
                    and (not q or q in r["msg"].lower() or q in r["logger"].lower())]
        return rows[-max(1, min(limit, BUFFER_SIZE)):]


buffer = BufferHandler()
_env_level = DEFAULT_LEVEL


def normalise(level: str | None) -> str:
    """A valid level name; anything else falls back to the default."""
    lv = (level or "").strip().lower()
    lv = {"warn": "warning", "err": "error", "critical": "error"}.get(lv, lv)
    return lv if lv in LEVELS else DEFAULT_LEVEL


def setup(level: str | None = None, fmt: str | None = None, file: str | None = None) -> str:
    """Configure the ``proxer`` logger (idempotent). Returns the level in effect."""
    global _env_level
    _env_level = normalise(level or os.environ.get("PROXER_LOG_LEVEL"))
    fmt = (fmt or os.environ.get("PROXER_LOG_FORMAT") or "text").strip().lower()
    file = file if file is not None else os.environ.get("PROXER_LOG_FILE")

    root = logging.getLogger(ROOT)
    for h in list(root.handlers):
        root.removeHandler(h)
    root.propagate = False
    redactor = RedactFilter()

    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    handlers: list[logging.Handler] = [stream, buffer]
    if file:
        try:
            fh = logging.handlers.RotatingFileHandler(file, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
            fh.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter(with_time=True))
            handlers.append(fh)
        except OSError as e:
            print(f"cannot open the log file {file}: {e}", file=sys.stderr)
    for h in handlers:
        h.filters = [f for f in h.filters if not isinstance(f, RedactFilter)] + [redactor]
        root.addHandler(h)

    # uvicorn's own messages (startup, shutdown, protocol errors) go through the same handlers. Its
    # access log is switched off by `proxer serve`; the request middleware logs requests instead.
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers = list(handlers)
        lg.propagate = False
        lg.setLevel(logging.INFO)
    set_level(_env_level)
    return _env_level


def configured() -> bool:
    return buffer in logging.getLogger(ROOT).handlers


def set_level(level: str | None) -> str:
    """Apply a level now. ``None`` or an empty value means: back to PROXER_LOG_LEVEL / the default."""
    lv = normalise(level) if level else _env_level
    logging.getLogger(ROOT).setLevel(lv.upper())
    return lv


def current_level() -> str:
    return logging.getLevelName(logging.getLogger(ROOT).getEffectiveLevel()).lower()
