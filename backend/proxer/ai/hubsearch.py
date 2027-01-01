"""Finds what the hub offers by the words people use. The search of the page Hub wants every word to match; the model
asks with one or two words of a sentence, in German as often as in English, so this one counts points instead."""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

KINDS = {"app_sets": "app", "modules": "module", "images": "image"}
# What people call a thing. Entries that are not listed are found by their id, name and description.
SYNONYMS = {
    "router": "gateway netz netzwerk network nat subnet",
    "monitoring": "überwachung metriken metrics logs dashboard grafana prometheus loki",
    "grafana": "dashboard metriken metrics", "prometheus": "metriken metrics",
    "proxmox-backup-server": "pbs sicherung datensicherung", "restic-backup": "sicherung datensicherung",
    "database-dumps": "datenbank sicherung", "adguard-home": "werbung werbeblocker ads adblocker blocker dns pihole",
    "immich": "foto fotos photo photos bilder pictures videos", "syncthing": "synchronisieren ordner folders sync",
    "paperless-ngx": "dokumente documents dms scan scans archiv archive",
    "home-assistant-os": "haos homeassistant smart smarthome", "ai-host": "ki agent agenten agents",
    "ollama": "llm sprachmodell sprachmodelle language model models ki", "nginx-proxy-manager": "npm proxy reverse",
    "postgresql": "postgres datenbank database", "mysql": "datenbank database", "mariadb": "datenbank database",
    "firewall": "ufw ports", "dhcp-server": "adressen addresses", "dns-forwarder": "namen names",
    "nginx": "webserver", "apache": "webserver", "caddy": "webserver", "gitlab": "git ci",
    "chrony": "ntp zeitserver uhrzeit", "proton-mail-relay": "mail mails smtp", "deployz": "deploy",
}
STOP = {"server", "app", "ein", "eine", "einen", "a", "an", "for", "für", "mit", "with", "und", "and", "mein", "my",
        "the", "of", "in", "to", "auf", "on"}


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-zäöüß0-9]+", text.lower())) - STOP


def entries(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """What can be proposed, from the catalog of the hub: each id once, an app before a module of the same name. Modules
    that only work inside an app, and entries this Proxer is too old for, are left out."""
    out: dict[str, dict] = {}
    for key, kind in KINDS.items():
        for e in catalog.get(key) or []:
            if e["id"] in out or e.get("helper_for") or not e.get("compatible", True):
                continue
            out[e["id"]] = {"id": e["id"], "kind": kind, "name": str(e.get("name") or e["id"]),
                            "about": str(e.get("description") or ""), "category": str(e.get("category") or ""),
                            "latest": str(e.get("latest") or e.get("version") or ""), "installed": e.get("installed")}
    return list(out.values())


def score(entry: dict[str, Any], wanted: set[str]) -> int:
    return 3 * len(wanted & words(entry["id"].replace("-", " ") + " " + entry["name"])) \
        + 2 * len(wanted & words(SYNONYMS.get(entry["id"], ""))) + len(wanted & words(entry["about"]))


def search(found: Iterable[dict[str, Any]], query: str, limit: int = 3, least: int = 1) -> list[dict[str, Any]]:
    wanted = words(query)
    hits = [(score(e, wanted), e) for e in found]
    order = ("app", "module", "image")
    return [e for _, e in sorted(((s, e) for s, e in hits if s >= least),
                                 key=lambda x: (-x[0], order.index(x[1]["kind"]), x[1]["id"]))[:limit]]


def named(found: Iterable[dict[str, Any]], text: str) -> dict[str, Any] | None:
    """The one entry somebody means with a name such as "postgres" or "Home Assistant"; None when it is not clear."""
    found, text = list(found), text.strip().lower()
    for e in found:
        if text in (e["id"], e["name"].lower()):
            return e
    hits = search(found, text, 1, 2)
    if not hits:
        return None
    known = words(hits[0]["id"].replace("-", " ") + " " + hits[0]["name"] + " " + SYNONYMS.get(hits[0]["id"], ""))
    return hits[0] if words(text) <= known else None  # every word has to be about it: "redis cluster" is not "redis"
