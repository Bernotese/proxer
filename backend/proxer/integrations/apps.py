"""Applications that another system deploys (capability "apps"): what a provider for one has to do. Read only.

``look()`` returns what is known there right now::

    {"version": "0.2.0", "message": None,  # message: what the system says is wrong with itself
     "items": [{"id", "name", "group", "description", "icon", "url", "manage_url", "status", "message", "version",
                "update", "deployment": {"status", "version", "started", "finished"} | None, "host"}]}

``status`` is one of STATUSES, ``update`` the version that is ready (True: one without a name), else None. Everything
comes from another program: the provider cleans it, so that an address is one a browser may open (``web_url``).
"""
from __future__ import annotations

from typing import Any, ClassVar
from urllib.parse import urlsplit

from . import Provider

STATUSES = ("running", "deploying", "degraded", "stopped", "failed", "unknown")
MAX_APPS = 300


def web_url(value: Any) -> str:
    """The address when it can become a link, else empty: nothing but http and https, and no password in it."""
    if not isinstance(value, str) or len(value) > 2000 or any(c.isspace() for c in value):
        return ""
    try:
        u = urlsplit(value)
        _ = u.port
    except ValueError:
        return ""
    ok = u.scheme.lower() in ("http", "https") and u.hostname and u.username is None and u.password is None
    return value if ok else ""


class AppsProvider(Provider):
    capabilities: ClassVar[frozenset[str]] = frozenset({"apps"})
    seen: dict[str, Any] | None = None  # what test() read: whoever tested need not ask again

    def look(self) -> dict[str, Any]:
        raise NotImplementedError

    def test(self) -> str:
        self.seen = self.look()
        n = len(self.seen["items"])
        return f"{self.label} {self.seen['version']}, {n} {'app' if n == 1 else 'apps'}"
