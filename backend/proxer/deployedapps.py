"""The apps another system deploys (a connection with the capability "apps", like deployz): what is kept of the last
look, how each app is, and which of it is an alert.

The look itself is made by the ConnectionMonitor (connectionchecks.py), once a minute. What it found is in
``.proxer/integrations.json``::

    "deployed": {"checked": ..., "endpoint": "...", "version": "0.2.0", "message": null, "items": [...]}

with the items of integrations/apps.py and ``bad_since`` for one that has a problem. Nothing of it is in the workspace:
the other system says what there is.
"""
from __future__ import annotations

from typing import Any

from .models import Integration

# status -> the lamp and the word of a tile
WORDS = {"running": ("ok", "running"), "deploying": ("busy", "being deployed"), "degraded": ("bad", "does not answer"),
         "failed": ("bad", "does not run"), "stopped": ("off", "stopped"), "unknown": ("none", "not known")}
BAD = ("degraded", "failed")
DEV = "dev"  # the environment where things may break: shown, but no alert


def _kept(integ: Integration, state: dict[str, Any]) -> dict[str, Any]:
    """The last look, unless it was at another address."""
    d = state.get("deployed") or {}
    return d if d.get("endpoint") == integ.endpoint else {}


def looked(integ: Integration, state: dict[str, Any], seen: dict[str, Any], now: float) -> dict[str, Any]:
    """A new look, in the form it is kept."""
    before = {a["id"]: a.get("bad_since") for a in _kept(integ, state).get("items") or []}
    items = [{**a, "bad_since": (before.get(a["id"]) or now) if a["status"] in BAD else None} for a in seen["items"]]
    return {"checked": now, "endpoint": integ.endpoint, "version": seen["version"], "message": seen["message"],
            "items": items}


def alerts(deployed: dict[str, Any], confirm: float) -> list[dict[str, Any]]:
    """What a person should see: the system's own problem, and the apps that had one for ``confirm`` seconds or more.
    An app is away for a moment with every restart."""
    out = [{"id": "system", "level": "warning", "text": deployed["message"], "since": None}] \
        if deployed["message"] else []
    for a in deployed["items"]:
        if a["bad_since"] and a["group"] != DEV and deployed["checked"] - a["bad_since"] >= confirm:
            text = f"{a['name']} {WORDS[a['status']][1]}"
            out.append({"id": f"app:{a['id']}", "level": "error", "since": a["bad_since"],
                        "text": f"{text}: {a['message']}" if a["message"] else text})
    return out


def unsettled(integ: Integration, state: dict[str, Any], gone: set[str]) -> set[str]:
    """Which of these alerts have not ended yet: the app is being deployed, or nobody knows how it is."""
    return {k for a in _kept(integ, state).get("items") or []
            if (k := f"app:{a['id']}") in gone and a["status"] in ("deploying", "unknown")}


def runs_again(integ: Integration, state: dict[str, Any], gone: set[str]) -> list[str]:
    """The names of the apps whose alert (``gone``: ids of alerts) ended because they run."""
    return [a["name"] for a in _kept(integ, state).get("items") or []
            if f"app:{a['id']}" in gone and a["status"] == "running"]


def _detail(a: dict[str, Any]) -> str:
    if a["status"] in BAD:
        return a["message"]
    last = a["deployment"] or {}
    if a["status"] == "running" and last.get("status") == "failed":
        return f"the deployment of {last['version'] or 'a newer version'} failed, the version before still runs"
    return ""


def view(integ: Integration, state: dict[str, Any], health: dict[str, Any] | None) -> dict[str, Any] | None:
    """The last look as the API shows it, None while there was none: ``checked``, ``version``, ``message`` and
    ``items``, each with its ``state`` {state, text, detail, checked}. ``health``: of the connection
    (connectionchecks.view); while the system does not answer, nobody knows how its apps are."""
    kept = _kept(integ, state)
    if not kept:
        return None
    current = bool(integ.enabled and health and health["state"] != "down" and not health["stale"])

    def shown(a: dict[str, Any]) -> dict[str, Any]:
        lamp, word = WORDS[a["status"]] if current else WORDS["unknown"]
        detail = _detail(a) if current else f"{integ.name or integ.id} was not reached lately"
        return {**{k: v for k, v in a.items() if k != "bad_since"},
                "state": {"state": lamp, "text": word, "checked": kept["checked"],
                          **({"detail": detail} if detail else {})}}

    return {"checked": kept["checked"], "version": kept["version"], "message": kept["message"],
            "items": [shown(a) for a in kept["items"]]}
