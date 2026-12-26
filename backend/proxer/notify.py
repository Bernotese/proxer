"""Discord: which addresses are webhooks, sending to one, and what the channels (notifications.py) share.

The webhook URL is a credential (anyone with it can post), so it lives in the secret store and is
never logged or returned by the API. Only Discord's own webhook URLs are accepted, so nothing in the
workspace can make Proxer send requests to internal services through it (SSRF).
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

DISCORD_HOSTS = {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}
TIMEOUT = 10.0
MAX_WAIT = 30.0  # seconds a message waits for Discord's rate limit


class NotifyError(Exception):
    """Carries a message that is safe to log (never the URL)."""


def check_webhook(url: str) -> str:
    """The URL if it is a Discord webhook URL, else NotifyError."""
    url = (url or "").strip()
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError as e:
        raise NotifyError("not a valid URL") from e
    if u.scheme != "https" or (u.hostname or "").lower() not in DISCORD_HOSTS or u.username or u.password \
            or port not in (None, 443) or not u.path.startswith("/api/webhooks/") or any(c.isspace() for c in url):
        raise NotifyError("only Discord webhook URLs (https://discord.com/api/webhooks/...) are allowed")
    return url


def should_notify(on: list[str], status: str) -> bool:
    return "always" in on or (status == "succeeded" and "success" in on) or \
        (status in ("failed", "cancelled") and "failure" in on)


def _duration(sec: float | None) -> str:
    if sec is None:
        return "–"
    sec = int(sec)
    return f"{sec // 3600}h {sec % 3600 // 60}m" if sec >= 3600 else f"{sec // 60}m {sec % 60}s" if sec >= 60 \
        else f"{sec}s"


def _message(embed: dict[str, Any], mention: str | None) -> dict:
    body: dict[str, Any] = {"username": "Proxer", "embeds": [embed], "allowed_mentions": {"parse": []}}
    if mention:
        body["content"] = mention
        if mention in ("@here", "@everyone"):
            body["allowed_mentions"] = {"parse": ["everyone"]}
        elif mention.startswith("<@&"):
            body["allowed_mentions"] = {"roles": [mention.strip("<@&>")]}
        else:
            body["allowed_mentions"] = {"users": [mention.strip("<@!>")]}
    return body


SEV_ORDER = ("critical", "high", "medium", "low", "negligible", "unknown")


def findings_summary(fresh: dict[str, list[dict]], min_severity: str) -> tuple[str, list[dict], str] | None:
    """(title, one {name, value} per machine, worst severity) of the findings at ``min_severity`` or worse
    (kernel advisories only when a fix exists). None when nothing reaches the level."""
    cut = SEV_ORDER.index(min_severity)
    fields, total, worst = [], 0, len(SEV_ORDER)
    for vm in sorted(fresh):
        # kernel advisories without a fix come by the hundred and nothing can be done about them: left out
        fs = sorted((f for f in fresh[vm] if SEV_ORDER.index(f.get("severity", "unknown")) <= cut
                     and not (f.get("kernel") and f.get("fix") == "none")),
                    key=lambda f: (SEV_ORDER.index(f["severity"]), -(f.get("score") or 0)))
        if not fs:
            continue
        total += len(fs)
        worst = min(worst, SEV_ORDER.index(fs[0]["severity"]))
        counts = ", ".join(f"{n} {s}" for s in SEV_ORDER if (n := sum(1 for f in fs if f["severity"] == s)))
        fixable = sum(1 for f in fs if f.get("fix") in ("fixable", "image-update"))
        top = ", ".join(f"{f.get('cve') or f['id']} ({f['package']})" for f in fs[:4])
        value = f"{counts}; {fixable} fixable by an update\n{top}" + (f" +{len(fs) - 4} more" if len(fs) > 4 else "")
        if len(fields) < 20:
            fields.append({"name": vm, "value": value[:1000], "inline": False})
    if not total:
        return None
    title = (f"{total} new known vulnerabilit{'y' if total == 1 else 'ies'} on {len(fields)} "
             f"machine{'' if len(fields) == 1 else 's'}")
    return title, fields, SEV_ORDER[worst]


def _retry_after(r: httpx.Response) -> float | None:
    """How long Discord wants to be left alone after a 429, None for anything else or for longer than MAX_WAIT."""
    if r.status_code != 429:
        return None
    try:
        body = r.json()
        wait = float(body["retry_after"] if isinstance(body, dict) and "retry_after" in body
                     else r.headers["retry-after"])
    except (ValueError, TypeError, KeyError):
        wait = 2.0
    return max(wait, 0.0) + 0.1 if wait <= MAX_WAIT else None


def send_discord(url: str, payload: dict, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
    """POST the payload. Errors become NotifyError with a message that does not contain the URL. A webhook takes
    five messages in two seconds; one too many is sent again when Discord says so."""
    url = check_webhook(url)
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False, transport=transport) as c:
            r = c.post(url, json=payload)
            for _ in range(3):
                if (wait := _retry_after(r)) is None:
                    break
                sleep(wait)
                r = c.post(url, json=payload)
    except httpx.TimeoutException as e:
        raise NotifyError("Discord did not answer within 10 s") from e
    except httpx.HTTPError as e:
        raise NotifyError(f"cannot reach Discord ({type(e).__name__})") from e
    if r.status_code >= 300:
        why = {404: " (the webhook was deleted)", 429: " (too many messages)"}.get(r.status_code, "")
        raise NotifyError(f"Discord answered HTTP {r.status_code}{why}")
