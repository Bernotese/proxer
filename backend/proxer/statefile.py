"""Small JSON state files (users, tokens, outputs, ...) that Proxer rewrites as a whole.

A file that does not parse must not be read as "empty": the next write would replace it and every
other entry would be gone for good. It is moved aside as ``<name>.corrupt-<timestamp>`` and a
warning is logged, so the content can still be recovered by hand.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def set_aside(path: Path, reason: str) -> Path | None:
    """Rename an unreadable state file to ``<name>.corrupt-<timestamp>``. Never logs its content."""
    dest = path.with_name(f"{path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
    try:
        path.replace(dest)
    except OSError as e:
        log.warning("state file %s is corrupt (%s) and could not be moved aside: %s", path, reason, e)
        return None
    log.warning("state file %s is corrupt (%s): moved aside as %s, starting empty", path, reason, dest.name)
    return dest


def load_json(path: Path, default: Any, kind: type = dict) -> Any:
    """The parsed file, or ``default`` when it is missing. Corrupt content (not JSON, or not a
    ``kind``) is moved aside; a file that cannot be read at all (permissions) is only logged."""
    try:
        if not path.exists():
            return default
        text = path.read_text()
    except OSError as e:
        log.warning("state file %s cannot be read: %s", path, e)
        return default
    except ValueError:  # not UTF-8
        set_aside(path, "not UTF-8 text")
        return default
    try:
        data = json.loads(text)
    except ValueError as e:
        set_aside(path, f"invalid JSON at line {getattr(e, 'lineno', '?')}")
        return default
    if not isinstance(data, kind):
        set_aside(path, f"expected a JSON {kind.__name__}")
        return default
    return data
