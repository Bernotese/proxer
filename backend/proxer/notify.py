"""Notifications at the end of a pipeline run. For now: Discord webhooks.

The webhook URL is a credential (anyone with it can post), so it lives in the secret store and is
never logged or returned by the API. Only Discord's own webhook URLs are accepted, so a job file
cannot make Proxer send requests to internal services (SSRF). A failed notification is logged on the
run and never changes its status.
"""
from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from .models import JobDef

DISCORD_HOSTS = {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}
TIMEOUT = 10.0
COLORS = {"succeeded": 0x2EA043, "failed": 0xD1242F, "cancelled": 0x8C959F}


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


def discord_payload(job: Any, jd: JobDef, status: str, public_url: str | None, mention: str | None) -> dict:
    from .pipelines import describe_run

    info = describe_run(job)
    start = job.started or job.created
    fields = [
        {"name": "Status", "value": status, "inline": True},
        {"name": "Duration", "value": _duration((job.finished or time.time()) - start), "inline": True},
        {"name": "Trigger", "value": job.source + (f" ({job.actor})" if job.actor else ""), "inline": True},
    ]
    if info["failed_steps"]:
        fields.append({"name": "Failed steps", "value": "\n".join(info["failed_steps"])[:1000], "inline": False})
    if info["failed_hosts"]:
        fields.append({"name": "Failed hosts", "value": ", ".join(info["failed_hosts"])[:1000], "inline": False})
    embed: dict[str, Any] = {
        "title": f"{jd.name or jd.id}: {status}"[:250],
        "color": COLORS.get(status, 0x8C959F),
        "fields": fields,
        "footer": {"text": f"Proxer · run {job.id}"},
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(job.finished or time.time())),
    }
    if jd.description:
        embed["description"] = jd.description[:500]
    if public_url:
        embed["url"] = f"{public_url.rstrip('/')}/#/jobs/{job.id}"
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


def send_discord(url: str, payload: dict, transport: httpx.BaseTransport | None = None) -> None:
    """POST the payload. Errors become NotifyError with a message that does not contain the URL."""
    url = check_webhook(url)
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False, transport=transport) as c:
            r = c.post(url, json=payload)
    except httpx.TimeoutException as e:
        raise NotifyError("Discord did not answer within 10 s") from e
    except httpx.HTTPError as e:
        raise NotifyError(f"cannot reach Discord ({type(e).__name__})") from e
    if r.status_code >= 300:
        raise NotifyError(f"Discord answered HTTP {r.status_code}")
