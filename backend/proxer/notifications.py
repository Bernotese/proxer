"""Global notifications: the channels of proxer.yaml (``notifications``: Discord, Telegram, ntfy, e-mail, webhook)
and the events they subscribe to.

A new event: an entry in models.NOTIFY_EVENTS and, where it happens, ``notifier.emit("<event>", Message(...))``.
What a run ended with is found in ``run_events`` instead, so that a run sends one message, not several.

- A message holds names, a status, counts and a link. Never log output, values or a secret.
- Sending happens on one worker thread with short timeouts: a run only queues its message, so a slow or
  dead mail server neither holds up the next run nor changes a status. A failure is a line in the system
  log and the channel's last result (GET /api/notifications/status). There is no retry.
- Credentials are read from the secret store when a message is sent. An error never contains them, nor
  anything the other side answered.
- Discord stays limited to Discord's hosts (notify.check_webhook), Telegram to its own API. ntfy and
  SMTP servers and webhooks may be private addresses: only admins can set a channel (main._admin_only).
  Redirects are not followed.
"""
from __future__ import annotations

import html
import json
import logging
import queue
import re
import smtplib
import ssl
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Any
from urllib.parse import urlsplit

import httpx

from .connectionchecks import problem_word
from .integrations.http import ca_context
from .models import (
    NTFY_TOPIC_RE,
    TELEGRAM_CHAT_RE,
    DiscordChannel,
    IntegrationTLS,
    JobDef,
    NotifyChannel,
    NtfyChannel,
    SmtpChannel,
    TelegramChannel,
    WebhookChannel,
)
from .notify import MAX_WAIT, TIMEOUT, NotifyError, _duration, _message, findings_summary, send_discord, should_notify
from .store import Store
from .vault import Vault, VaultError

log = logging.getLogger(__name__)

# level -> (Discord colour, ntfy priority 1-5, ntfy tag)
LEVELS = {"bad": (0xD1242F, 4, "rotating_light"), "warn": (0xBF8700, 3, "warning"), "info": (0x2EA043, 3, "bell")}
# Built-in checks that run every few minutes or hours: a run that fails like the one before says nothing new.
REPEATING = ("drift", "updates")
# Runs by hand that only look: their success is no news (a job is always reported).
LOOKING = ("plan", "check", "drift", "updates", "dns-check", "proxy-check", "nas-check", "pbs-check",
           "service-check", "space-check")
# The same schedule problem is told again after this long, the lock of another address after LOGIN_QUIET.
SCHEDULE_QUIET = 12 * 3600
LOGIN_QUIET = 15 * 60
# Drift items that say "could not be compared" instead of naming a difference.
NOT_COMPARED = ("unreachable", "error")
MAX_BODY = 3500  # bytes; ntfy turns a message over 4096 bytes into an attachment


@dataclass
class Message:
    title: str
    lines: list[str] = field(default_factory=list)
    path: str = ""  # UI route for the link, without "#/"
    level: str = "bad"
    event: str = ""  # set by Notifier.emit
    data: dict[str, Any] = field(default_factory=dict)  # details for a webhook: names, statuses and counts only

    def body(self) -> str:
        text = "\n".join(_line(x) for x in self.lines)
        raw = text.encode()
        return text if len(raw) <= MAX_BODY else raw[:MAX_BODY].decode(errors="ignore") + "\n…"


def _line(text: str) -> str:
    """One line without control characters: names come from files people edit by hand."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())[:500]


def _names(names: Iterable[str], limit: int = 15) -> str:
    lst = list(names)
    return ", ".join(lst[:limit]) + (f" +{len(lst) - limit} more" if len(lst) > limit else "")


def channel_secrets(ch: NotifyChannel) -> list[str]:
    """The secret-store entries a channel names."""
    return [n for n in (ch.secret, getattr(ch, "topic_secret", None), getattr(ch, "token_secret", None)) if n]


# --- senders -------------------------------------------------------------------------------------
def _ssl_context(tls: IntegrationTLS) -> ssl.SSLContext:
    if tls.ca:
        try:
            return ca_context(tls.ca)
        except ssl.SSLError as e:
            raise NotifyError("the CA certificate of the channel is not a valid PEM certificate") from e
    ctx = httpx.create_ssl_context()
    if not tls.verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def send_ntfy(ch: NtfyChannel, topic: str, token: str | None, msg: Message, link: str | None,
              transport: httpx.BaseTransport | None = None) -> None:
    """Publish as JSON to the server's root URL (https://docs.ntfy.sh/publish/#publish-as-json)."""
    if not NTFY_TOPIC_RE.match(topic):
        raise NotifyError("the topic in the secret store is not valid (up to 64 letters, digits, - and _)")
    _, priority, tag = LEVELS[msg.level]
    body: dict[str, Any] = {"topic": topic, "title": _line(msg.title)[:200], "message": msg.body(),
                            "priority": priority, "tags": [tag]}
    if link:
        body["click"] = link
    kwargs: dict[str, Any] = {"transport": transport} if transport is not None else \
        {"verify": _ssl_context(ch.tls)} if ch.url.lower().startswith("https://") else {}
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False, trust_env=False, **kwargs) as c:
            # streamed and never read: the status is all that counts
            with c.stream("POST", ch.url + "/", json=body,
                          headers={"Authorization": f"Bearer {token}"} if token else {}) as r:
                status = r.status_code
    except httpx.TimeoutException as e:
        raise NotifyError(f"the ntfy server did not answer within {TIMEOUT:.0f} s") from e
    except httpx.HTTPError as e:
        raise NotifyError(f"cannot reach the ntfy server ({type(e).__name__})") from e
    except (ValueError, httpx.InvalidURL) as e:
        raise NotifyError("the ntfy URL or the access token has characters that cannot be sent") from e
    if status in (401, 403):
        raise NotifyError(f"the ntfy server refused the access token or the topic (HTTP {status})")
    if not 200 <= status < 300:
        raise NotifyError(f"the ntfy server answered HTTP {status}")


TELEGRAM = "https://api.telegram.org"
BOT_TOKEN_RE = re.compile(r"^[0-9]{3,20}:[A-Za-z0-9_-]{20,100}\Z")


def _telegram(token: str, method: str, body: dict[str, Any], transport: httpx.BaseTransport | None = None,
              sleep: Callable[[float], None] = time.sleep) -> Any:
    """One call of the Bot API (https://core.telegram.org/bots/api). The token is part of the address: no error names
    it, nor what Telegram answered."""
    if not BOT_TOKEN_RE.match(token):
        raise NotifyError("the token in the secret store does not look like one of a Telegram bot (123456:ABC...)")
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False, trust_env=False, transport=transport) as c:
            for again in (True, False):
                r = c.post(f"{TELEGRAM}/bot{token}/{method}", json=body)
                if r.status_code != 429 or not again:
                    break
                try:
                    wait = float(r.json()["parameters"]["retry_after"])
                except (ValueError, TypeError, KeyError):
                    wait = 2.0
                if not 0 <= wait <= MAX_WAIT:
                    break
                sleep(wait + 0.1)
    except httpx.TimeoutException as e:
        raise NotifyError(f"Telegram did not answer within {TIMEOUT:.0f} s") from e
    except httpx.HTTPError as e:
        raise NotifyError(f"cannot reach Telegram ({type(e).__name__})") from e
    if r.status_code >= 300:
        why = {400: "the chat ID is wrong, or nobody has written to the bot in this chat yet",
               401: "the token of the bot is wrong or was revoked", 404: "the token of the bot is wrong",
               403: "the bot was blocked, or it is not a member of the chat", 429: "too many messages",
               409: "something else is receiving the messages of this bot"}.get(r.status_code, "")
        raise NotifyError(f"Telegram answered HTTP {r.status_code}" + (f": {why}" if why else ""))
    try:
        return r.json()["result"]
    except (ValueError, TypeError, KeyError) as e:
        raise NotifyError("the answer of Telegram was not understood") from e


def send_telegram(ch: TelegramChannel, token: str, msg: Message, link: str | None,
                  transport: httpx.BaseTransport | None = None) -> None:
    def esc(text: str) -> str:
        return html.escape(text, quote=False)

    text = f"<b>{esc(_line(msg.title)[:250])}</b>\n{esc(msg.body())}"  # MAX_BODY keeps it below Telegram's 4096
    if link:
        text += f'\n\n<a href="{html.escape(link)}">Proxer</a>'
    _telegram(token, "sendMessage", {"chat_id": ch.chat_id, "text": text, "parse_mode": "HTML",
                                     "link_preview_options": {"is_disabled": True}}, transport)


def telegram_chats(token: str, transport: httpx.BaseTransport | None = None) -> list[dict[str, str]]:
    """The chats that wrote to the bot in the last 24 hours, or that it was added to: [{id, name, type}], the newest
    first. Only looks: the messages stay for whoever else reads them."""
    found: dict[str, dict[str, str]] = {}
    updates = _telegram(token, "getUpdates", {"timeout": 0}, transport)
    for u in reversed(updates if isinstance(updates, list) else []):
        for part in (u.values() if isinstance(u, dict) else ()):
            chat = part.get("chat") if isinstance(part, dict) else None
            if isinstance(chat, dict) and TELEGRAM_CHAT_RE.match(str(chat.get("id"))):
                name = chat.get("title") or " ".join(str(chat[k]) for k in ("first_name", "last_name") if chat.get(k)) \
                    or chat.get("username") or ""
                found.setdefault(str(chat["id"]), {"id": str(chat["id"]), "name": _line(name)[:100],
                                                   "type": _line(chat.get("type") or "")[:20]})
    return list(found.values())[:30]


def webhook_payload(msg: Message, link: str | None) -> dict[str, Any]:
    """What a webhook receives (documented in docs/reference.md). Fields are only ever added."""
    title, body = _line(msg.title)[:250], msg.body()
    return {"version": 1, "source": "proxer", "event": msg.event, "level": {"bad": "error", "warn": "warning"}.get(
                msg.level, "info"),
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "title": title, "message": body,
            "text": "\n".join(x for x in (title, body, link) if x), "link": link, "data": msg.data}


def send_webhook(ch: WebhookChannel, url: str, token: str | None, msg: Message, link: str | None,
                 transport: httpx.BaseTransport | None = None) -> None:
    """POST the message as JSON. The URL is a credential: no error names it."""
    try:
        u = urlsplit(url)
        ok = u.scheme in ("http", "https") and u.hostname and not u.username and not u.password
        _ = u.port
    except ValueError:
        ok = False
    if not ok or any(c.isspace() for c in url):
        raise NotifyError("the webhook in the secret store is not a valid http(s) URL without a login in it")
    headers = {ch.token_header: f"Bearer {token}" if ch.token_header.lower() == "authorization" else token} \
        if token else {}
    kwargs: dict[str, Any] = {"transport": transport} if transport is not None else \
        {"verify": _ssl_context(ch.tls)} if u.scheme == "https" else {}
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False, trust_env=False, **kwargs) as c:
            # streamed and never read: the status is all that counts
            with c.stream("POST", url, json=webhook_payload(msg, link), headers=headers) as r:
                status = r.status_code
    except httpx.TimeoutException as e:
        raise NotifyError(f"the webhook did not answer within {TIMEOUT:.0f} s") from e
    except httpx.HTTPError as e:
        raise NotifyError(f"cannot reach the webhook ({type(e).__name__})") from e
    except (ValueError, httpx.InvalidURL) as e:
        raise NotifyError("the webhook URL or the token has characters that cannot be sent") from e
    if not 200 <= status < 300:
        raise NotifyError(f"the webhook answered HTTP {status}")


def send_smtp(ch: SmtpChannel, password: str | None, msg: Message, link: str | None) -> None:
    mail = EmailMessage()
    mail["Subject"] = f"[Proxer] {_line(msg.title)[:200]}"
    mail["From"] = formataddr(("Proxer", ch.sender))
    mail["To"] = ", ".join(ch.to)
    mail["Date"] = formatdate(localtime=True)
    mail["Message-ID"] = make_msgid("proxer", domain=ch.sender.rsplit("@", 1)[1])
    mail["Auto-Submitted"] = "auto-generated"  # no out-of-office replies
    mail.set_content(msg.body() + (f"\n\n{link}" if link else "") + "\n", cte="quoted-printable")
    step = "reach"
    try:
        if ch.security == "tls":
            smtp: smtplib.SMTP = smtplib.SMTP_SSL(ch.host, ch.port, timeout=TIMEOUT, context=_ssl_context(ch.tls))
        else:
            smtp = smtplib.SMTP(ch.host, ch.port, timeout=TIMEOUT)
        with smtp:
            if ch.security == "starttls":
                step = "starttls"
                smtp.starttls(context=_ssl_context(ch.tls))  # raises when the server does not offer it
            if ch.username and password:
                step = "login"
                smtp.login(ch.username, password)
            step = "send"
            refused = smtp.send_message(mail)
    except ssl.SSLCertVerificationError as e:
        raise NotifyError("the mail server's TLS certificate could not be verified") from e
    except ssl.SSLError as e:
        raise NotifyError("the TLS connection to the mail server failed (wrong port or security setting?)") from e
    except TimeoutError as e:
        raise NotifyError(f"the mail server did not answer within {TIMEOUT:.0f} s") from e
    except (smtplib.SMTPException, OSError, ValueError) as e:
        # the server's own text stays out: it can quote the login
        code = getattr(e, "smtp_code", None)
        what = {"reach": "cannot reach the mail server", "starttls": "the mail server does not offer STARTTLS",
                "login": "the mail server refused the login",
                "send": "the mail server did not accept the message"}[step]
        if isinstance(e, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError)):
            what = "the mail server closed the connection"
        raise NotifyError(f"{what} ({f'SMTP {code}' if isinstance(code, int) else type(e).__name__})") from e
    if refused:
        raise NotifyError(f"the mail server refused {len(refused)} of {len(ch.to)} recipients")


# --- what happened -------------------------------------------------------------------------------
def run_events(job: Any, final: str) -> dict[str, list[str]]:
    """The events of a run that ended: {event: [names]}. A failed build, certificate or backup counts also
    when the job allows that step to fail (the run itself then succeeds). Machines and certificates count
    whatever the run ended with: they were changed."""
    out: dict[str, list[str]] = {}
    if changed := machine_changes(job):
        out["machine_changed"] = [f"{vm} ({what})" for vm, what in changed.items()]
    if issued := [e["id"] for e in list(job.events)
                  if e.get("type") == "certificate" and e.get("status") in ("issued", "renewed")]:
        out["certificate_issued"] = list(dict.fromkeys(issued))
    if final == "succeeded" and (job.action == "pipeline" or job.action not in LOOKING):
        out["run_succeeded"] = []
    # also of a cancelled run: the next check knows these disks already and does not report them again
    if low := [f"{e.get('vm') or 'storage'} {e['disk']} ({e.get('percent')}%)" for e in list(job.events)
               if e.get("type") == "space" and e.get("status") == "full" and e.get("new")]:
        out["space_low"] = low
    if final == "cancelled":
        return out
    if final == "failed":
        out["run_failed"] = []
    by_action = {"image-build": "image_failed", "certificate": "certificate_failed", "backup": "backup_failed",
                 "vm-backup": "backup_failed", "restore-test": "restore_failed"}
    for stage in (job.pipeline or {}).get("stages", []):
        for st in stage.get("steps", []):
            hosts = [h for h, s in (st.get("host_status") or {}).items() if s == "failed"]
            if st.get("action") in by_action and (hosts or st.get("status") == "failed"):
                out.setdefault(by_action[st["action"]], []).extend(hosts or [st["name"]])
    if job.action in by_action and final == "failed":
        certs = [e["id"] for e in list(job.events) if e.get("type") == "certificate" and e.get("status") == "failed"]
        certs += [e["vm"] for e in list(job.events) if e.get("type") == "vm-backup" and e.get("status") == "failed"]
        certs += [e["vm"] for e in list(job.events) if e.get("type") == "restore-test"
                  and e.get("status") in ("failed", "error")]
        out[by_action[job.action]] = certs or ([job.target] if job.target else [])
    return {k: list(dict.fromkeys(v)) for k, v in out.items()}


def machine_changes(job: Any) -> dict[str, str]:
    """{machine: created | replaced | deleted} as the run did it on Proxmox."""
    words = {"create": "created", "destroy": "deleted", "replace": "replaced"}
    out: dict[str, str] = {}
    for e in list(job.events):
        if e.get("type") == "change" and e.get("status") == "applied" and e.get("kind") in words:
            vm, what = str(e.get("vm")), words[e["kind"]]
            # a replace reports destroy, create and then replace
            out[vm] = "replaced" if what == "created" and out.get(vm) == "deleted" else what
    return out


EVENT_TITLES = {"image_failed": "Image build failed", "certificate_failed": "Certificate renewal failed",
                "backup_failed": "Backup failed", "restore_failed": "Restore test failed",
                "space_low": "Disk almost full"}
NEWS_TITLES = {"machine_changed": "Machines", "certificate_issued": "Certificate issued"}


def run_message(job: Any, jd: JobDef | None, final: str, events: dict[str, list[str]]) -> Message:
    """The one message about a run. ``events``: what it reports; the most important one names it."""
    from .pipelines import describe_run

    run = (jd.name or jd.id) if jd else job.job_def or (job.action + (f" {job.target}" if job.target else ""))
    special = [e for e in EVENT_TITLES if e in events]
    lines = [EVENT_TITLES[e] + (f": {_names(events[e])}" if events[e] else "") for e in special]
    news = [f"{t}: {_names(events[e])}" for e, t in NEWS_TITLES.items() if e in events]
    lines += news
    if special:
        event, title = special[0], lines[0]
    elif final == "failed" or not news:
        event, title = f"run_{final}", f"Run {final}: {run}"
    else:
        event, title = next(e for e in NEWS_TITLES if e in events), news[0]
    info = describe_run(job)
    lines += [f"Run: {run}",
              f"Status: {final}" + (" (the job allows this step to fail)" if special and final == "succeeded"
                                   else ""),
              f"Trigger: {job.source}" + (f" ({job.actor})" if job.actor else ""),
              f"Duration: {_duration((job.finished or time.time()) - (job.started or job.created))}"]
    if special and final == "succeeded":
        level = "warn"
    else:
        level = {"failed": "bad", "succeeded": "info"}.get(final, "warn")
    if info["failed_steps"]:
        lines.append(f"Failed steps: {_names(info['failed_steps'])}")
    if info["failed_hosts"]:
        lines.append(f"Failed hosts: {_names(info['failed_hosts'])}")
    data = {"run": {"id": job.id, "action": job.action, "target": job.target, "job": job.job_def, "name": run,
                    "status": final, "trigger": job.source, "actor": job.actor, "started": job.started,
                    "finished": job.finished, **info},
            "events": sorted(events)}
    if "machine_changed" in events:
        data["machines"] = [{"name": n, "change": what} for n, what in machine_changes(job).items()]
    if "certificate_issued" in events:
        data["certificates"] = events["certificate_issued"]
    return Message(title, lines, f"jobs/{job.id}", level, event, data)


def drift_key(it: dict) -> str:
    """What makes a drift item the same one at the next check. Infrastructure items include the value on
    Proxmox (a second change is news); the text of a guest item can differ from check to check."""
    guest = it.get("level") == "guest"
    return json.dumps([it.get("level"), it.get("vm"), it.get("module") if guest else it.get("kind"),
                       it.get("step") if guest else it.get("field"), None if guest else it.get("current")],
                      sort_keys=True, default=str)


def new_drift(known: set[str], report: dict, guests: bool, partial: bool) -> tuple[list[dict], set[str]]:
    """(items the checks before did not have, what is known from now on). What this check could not compare
    (Proxmox or a machine not reachable, guests left out, a cancelled run) stays known, so it is not news
    when it can be compared again."""
    items = [i for i in report.get("items") or []]
    now = {drift_key(i): i for i in items if i.get("kind") not in NOT_COMPARED}
    # a step that fails ends the check of its machine: the steps after it were not compared
    halted = {i.get("vm") for i in items if i.get("level") == "guest" and i.get("kind") in ("unreachable", "failed")}
    keep = set()
    for k in known - now.keys():
        level, vm = json.loads(k)[:2]
        if partial or (level == "infra" and report.get("error")) or \
                (level == "guest" and (not guests or vm in halted)):
            keep.add(k)
    return [i for k, i in now.items() if k not in known], now.keys() | keep


def drift_message(fresh: list[dict], total: int) -> Message:
    """Links to the drift, for one machine to its part of it."""
    by_vm: dict[str, list[str]] = {}
    for i in fresh:
        what = f"{i.get('module')}: {i.get('step')}" if i.get("level") == "guest" else \
            i.get("spec_field") or {"missing": "not on Proxmox", "destroy": "not in the spec"}.get(
                i.get("kind", ""), i.get("kind"))
        by_vm.setdefault(str(i.get("vm")), []).append(str(what))
    lines = [f"{vm}: {_names(dict.fromkeys(w), 6)}" for vm, w in sorted(by_vm.items())]
    lines = lines[:20] + ([f"+{len(lines) - 20} more machines"] if len(lines) > 20 else [])
    n = len(by_vm)
    path = f"rollout/~drift/{next(iter(by_vm))}" if n == 1 else "rollout/~drift"
    return Message(f"New drift on {n} machine{'' if n == 1 else 's'}",
                   [*lines, f"{len(fresh)} new, {total} in all"], path, "warn",
                   data={"machines": sorted(by_vm), "new": len(fresh), "total": total})


def _space_as_before(job: Any) -> bool:
    """A scheduled run in which nothing failed but space checks, and those found only what they found before."""
    if job.source != "schedule" or job.action != "pipeline":
        return False
    found = [e for e in list(job.events) if e.get("type") == "space"]
    if any(e.get("new") for e in found):
        return False
    bad = {e.get("vm") for e in found if e.get("status") in ("full", "error")}  # None: the storages of Proxmox
    failed = [st for stage in (job.pipeline or {}).get("stages", []) for st in stage.get("steps", [])
              if st.get("status") == "failed"]
    for st in failed:
        # a failure no finding explains, such as a machine that is gone, is news
        hosts = {h for h, s in (st.get("host_status") or {}).items() if s == "failed"}
        if st.get("action") != "space-check" or not (hosts <= bad if hosts else None in bad):
            return False
    return bool(failed)


# --- the notifier ----------------------------------------------------------------------------------
class Notifier:
    def __init__(self, store: Store, vault: Vault, runs: Callable[[], list[Any]] = list,
                 discord_transport: Callable[[], httpx.BaseTransport | None] = lambda: None):
        self.store, self.vault, self.runs = store, vault, runs
        self.discord_transport = discord_transport
        self.ntfy_transport: httpx.BaseTransport | None = None  # tests put an httpx.MockTransport here
        self.webhook_transport: httpx.BaseTransport | None = None  # here too
        self.telegram_transport: httpx.BaseTransport | None = None  # and here
        self.last: dict[str, dict] = {}  # channel name -> {at, ok, error}: since the start of Proxer
        self._queue: queue.Queue[tuple[NotifyChannel, Message]] = queue.Queue(maxsize=200)
        self._worker: threading.Thread | None = None
        self._lock = threading.Lock()
        self._told: dict[str, tuple[str, float]] = {}  # schedule or "login" -> (what was told, when)

    # --- sending ---
    def send(self, ch: NotifyChannel, msg: Message, actor: str = "notifications") -> None:
        """Send now. NotifyError with a text that is safe to show."""
        try:
            public_url = self.store.load_settings().public_url
            secret = self._secret(ch.secret, actor) if ch.secret else None
            link = f"{public_url}/#/{msg.path}" if public_url else None
            if isinstance(ch, DiscordChannel):
                embed: dict[str, Any] = {"title": _line(msg.title)[:250], "description": msg.body(),
                                         "color": LEVELS[msg.level][0], "footer": {"text": "Proxer"},
                                         "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                if link:
                    embed["url"] = link
                send_discord(secret or "", _message(embed, ch.mention), transport=self.discord_transport())
            elif isinstance(ch, NtfyChannel):
                topic = self._secret(ch.topic_secret, actor) if ch.topic_secret else ch.topic
                send_ntfy(ch, topic or "", secret, msg, link, self.ntfy_transport)
            elif isinstance(ch, TelegramChannel):
                send_telegram(ch, secret or "", msg, link, self.telegram_transport)
            elif isinstance(ch, WebhookChannel):
                token = self._secret(ch.token_secret, actor) if ch.token_secret else None
                send_webhook(ch, secret or "", token, msg, link, self.webhook_transport)
            else:
                send_smtp(ch, secret, msg, link)
        except NotifyError:
            raise
        except VaultError as e:
            raise NotifyError("the secret store cannot be read") from e
        except Exception as e:  # the text of an unexpected error could hold anything
            raise NotifyError(f"internal error ({type(e).__name__})") from e

    def _secret(self, name: str, actor: str) -> str:
        value = (self.vault.get(name, actor=actor) or "").strip()
        if not value:
            raise NotifyError(f"no secret named '{name}' in the secret store")
        return value

    def _enqueue(self, ch: NotifyChannel, msg: Message) -> bool:
        """Hand over to the worker. False when too many wait: the channel then shows it as a failed delivery."""
        try:
            self._queue.put_nowait((ch, msg))
        except queue.Full:
            log.warning("notification dropped, too many are waiting: channel %r", ch.name)
            self.last[ch.name] = {"at": time.time(), "ok": False, "error": "too many notifications are waiting"}
            return False
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._work, daemon=True, name="proxer-notify")
                self._worker.start()
        return True

    def _work(self) -> None:
        while True:
            ch, msg = self._queue.get()
            error = None
            try:
                self.send(ch, msg)
                log.info("notification sent to channel %r", ch.name)
            except NotifyError as e:
                error = str(e)
                log.warning("notification to channel %r failed: %s", ch.name, e)
            finally:
                self.last[ch.name] = {"at": time.time(), "ok": error is None, "error": error}
                self._queue.task_done()

    def flush(self, timeout: float = 10.0) -> bool:
        """Wait until everything queued is sent (or has failed). False after ``timeout`` seconds."""
        end = time.monotonic() + timeout
        while self._queue.unfinished_tasks:
            if time.monotonic() > end:
                log.warning("%d notification(s) not sent yet", self._queue.unfinished_tasks)
                return False
            time.sleep(0.02)
        return True

    # --- events ---
    def emit(self, event: str, msg: Message) -> list[str]:
        """Tell every channel that subscribed to ``event`` (a key of models.NOTIFY_EVENTS) and return their
        names. Only queues; never raises, so it can stand anywhere. The message holds names, statuses and
        counts, never output or a secret."""
        told = []
        try:
            msg.event = event
            for ch in self.store.load_settings().notifications:
                if event in ch.events and self._enqueue(ch, msg):
                    told.append(ch.name)
        except Exception as e:  # noqa: BLE001 - a notification never touches what it reports
            log.warning("notification about %s not prepared: %s", event, type(e).__name__)
        return told

    def _quiet(self, key: str, what: str, seconds: float) -> bool:
        """Whether the same was told less than ``seconds`` ago; if not, remember that it is told now."""
        before, now = self._told.get(key), time.monotonic()
        if before and before[0] == what and now - before[1] < seconds:
            return True
        self._told[key] = (what, now)
        return False

    def schedule_missed(self, schedule: str, name: str, action: str, status: str, reason: str) -> None:
        """A due trigger did not become a run (scheduler.on_missed). A drift check that had to wait for a long
        run is no news: the next one is due in minutes."""
        if (action == "drift" and status == "missed") or self._quiet(schedule, status, SCHEDULE_QUIET):
            return
        title = f"Schedule {'missed' if status == 'missed' else 'failed to start'}: {name}"
        self.emit("schedule_missed", Message(title, [reason], "schedules", "warn" if status == "missed" else "bad",
                                             data={"schedule": schedule, "name": name, "status": status}))

    def telegram_chats(self, secret: str, actor: str) -> list[dict[str, str]]:
        """Which chats the bot knows, for the form of a channel. NotifyError with a text that is safe to show."""
        try:
            return telegram_chats(self._secret(secret, actor), self.telegram_transport)
        except VaultError as e:
            raise NotifyError("the secret store cannot be read") from e

    def git_failed(self, kind: str) -> None:
        """The first failed push of the workspace's mirror (GitSync.on_failure)."""
        self.emit("git_failed", Message("Git mirror: push failed", [
            f"Reason: {kind.replace('_', ' ')}", "The workspace is not mirrored until a push works again."],
            "settings", "bad", data={"reason": kind}))

    def onepassword_failed(self, reason: str) -> None:
        """The first time 1Password cannot be read or written (onepassword.Sync.on_failure)."""
        self.emit("onepassword_failed", Message("1Password: the secrets are not in step", [
            f"Reason: {reason}", "Proxer works with its copy and tries again by itself."],
            "secrets", "bad", data={"reason": reason}))

    def documentation_failed(self, machine: str, reason: str) -> None:
        """The first time the documentation cannot be written to its folder (NotesFolderWriter.on_failure).
        ``machine``: or the address of the git repository."""
        self.emit("documentation_failed", Message(f"Documentation: not written to {machine}", [
            f"Reason: {reason}", "Proxer tries again by itself."],
            "documentation", "bad", data={"machine": machine, "reason": reason}))

    def services_changed(self, changes: list[dict]) -> None:
        """Service checks whose answer changed (Engine.on_services, ServiceMonitor.on_changes): one message for
        what does not answer any more, one for what is back. A machine that cannot be asked counts as one."""
        for status, title, level in (("failed", "does not answer", "bad"), ("ok", "answers again", "info")):
            rows = [c for c in changes if c["status"] == status]
            if not rows:
                continue
            what = [f"{c['vm']} · {c['name']}" if c["name"] else c["vm"] for c in rows]
            lines = [w + (f": {c['reason']}" if status == "failed" and c["reason"] else "")
                     for w, c in zip(what, rows, strict=True)]
            vms = sorted({c["vm"] for c in rows})
            hosts = {h.name for h in self.store.list_hosts()}
            path = "machines" if len(vms) > 1 else f"hosts/{vms[0]}" if vms[0] in hosts else f"vms/{vms[0]}"
            head = f"{what[0]} {title}" if len(rows) == 1 else \
                f"{len(rows)} services {'do not answer' if status == 'failed' else 'answer again'}"
            self.emit("service", Message(head, lines[:20] + ([f"+{len(lines) - 20} more"] if len(lines) > 20 else []),
                                         path, level, data={"status": status, "services": [
                                             {"machine": c["vm"], "module": c["module"], "name": c["name"]}
                                             for c in rows[:50]]}))

    def connections_changed(self, changes: list[dict]) -> None:
        """What is new about the connections (ConnectionMonitor.on_changes): one message per kind of news."""
        for what in ("down", "up", "conflict", "alert", "again"):
            rows = [c for c in changes if c["what"] == what]
            if not rows:
                continue
            ids = dict.fromkeys((c["name"], c["id"]) for c in rows)
            several = len(ids) > 1
            twice = {n for n, _ in ids if sum(n == x for x, _ in ids) > 1}  # two services may have the same name
            rows = [{**c, "name": f"{c['name']} ({c['id']})"} if c["name"] in twice else c for c in rows]
            first, names = rows[0], list(dict.fromkeys(c["name"] for c in rows))
            if what == "down":
                head = f"{len(names)} external services cannot be used" if several else \
                    f"{first['name']} {problem_word(first.get('kind'))}"
            elif what == "up":
                head = f"{len(names)} external services answer again" if several else f"{first['name']} answers again"
            elif what == "again":
                head = first["text"] if len(rows) == 1 else f"{len(rows)} apps on {_names(names, 3)} run again"
            else:
                word = "new conflict" if what == "conflict" else "new alert"
                head = f"{len(rows)} {word}s" if len(rows) > 1 else word.capitalize()
                head += f" on {_names(names, 3)}"
            lines = [": ".join(x for x in (c["name"] if several else "", c["text"]) if x) for c in rows]
            if what == "conflict":
                lines.append("Something that is not Proxer's is there with other values. Proxer leaves it alone until "
                             "you take it over.")
            lines = [x for x in lines if x]
            path = first["page"] if len({c["page"] for c in rows}) == 1 else "integrations"
            level = "bad" if any(c["level"] == "bad" for c in rows) else first["level"]
            more = [f"+{len(lines) - 20} more"] if len(lines) > 20 else []
            self.emit("connection", Message(head, lines[:20] + more, path, level, data={"status": what, "connections": [
                {"id": c["id"], "name": c["name"]} for c in rows[:50]]}))

    def login_locked(self, client: str, failures: int, seconds: float) -> None:
        if self._quiet("login", "locked", LOGIN_QUIET):  # guesses from many addresses are one message
            return
        self.emit("login_locked", Message(f"Login locked for {client}", [
            f"{failures} failed logins, locked for {seconds // 60:.0f} min",
            "Further addresses in the next minutes are only in the system log."], "logs", "warn",
            data={"address": client, "failures": failures}))

    def updates_checked(self, reports: list[dict]) -> str | None:
        """Pending updates an update check saw for the first time (Engine.on_updates)."""
        state = self.store.load_notify_state()
        machines = {m.name for m in self.store.list_machines()}
        known = {k: v for k, v in (state.get("updates_known") or {}).items() if k in machines}
        lines, data = [], []
        for rep in reports:
            if rep.get("error"):
                continue
            packages = {f"{p['name']} {p['candidate']}": p for p in rep.get("packages") or []}
            images = {f"image {c['image']}" for c in rep.get("containers") or [] if c.get("status") == "outdated"}
            images |= {f"version {c['image']} {n['tag']}" for c in rep.get("containers") or []
                       for n in (c.get("newer") or [])[:1]}
            before = set(known.get(rep["vm"]) or [])
            # a registry that does not answer today: what it said before is still known
            images |= {k for k in before for c in rep.get("containers") or []
                       if c.get("version_note") and k.startswith(f"version {c['image']} ")}
            fresh = [p for k, p in packages.items() if k not in before]
            new_images = images - before
            known[rep["vm"]] = sorted(packages.keys() | images)
            if fresh or new_images:
                security = sum(1 for p in fresh if p.get("security"))
                parts = [f"{len(fresh)} package{'' if len(fresh) == 1 else 's'}"
                         + (f" ({security} security)" if security else "")] if fresh else []
                if new_images:
                    parts.append(f"{len(new_images)} container image{'' if len(new_images) == 1 else 's'}")
                lines.append(f"{rep['vm']}: {', '.join(parts)}")
                data.append({"name": rep["vm"], "packages": len(fresh), "security": security,
                             "images": len(new_images)})
        if known != state.get("updates_known"):
            self.store.save_notify_state({**state, "updates_known": known})
        if not lines:
            return None
        more = [f"+{len(lines) - 20} more machines"] if len(lines) > 20 else []
        told = self.emit("updates", Message(f"New updates on {len(lines)} machine{'' if len(lines) == 1 else 's'}",
                                            lines[:20] + more, "updates", "info", data={"machines": data}))
        return f"… new updates, notifying {', '.join(told)}" if told else None

    def run_ended(self, job: Any, jd: JobDef | None, final: str) -> None:
        """Every run ends here (JobRunner.notify). One message per channel, whatever else went wrong in it:
        to the channels that subscribed to one of its events, and to those the job itself names."""
        try:
            events = {} if final == "failed" and self._repeats(job) else run_events(job, final)
            failures = {e: v for e, v in events.items() if e.endswith("_failed") or e == "space_low"}
            s = self.store.load_settings()
            there = {ch.name: ch for ch in s.notifications}
            named: list[NotifyChannel] = []
            for c in jd.notify.channels if jd else []:
                if not should_notify(c.on, final):
                    continue
                if c.channel in there:
                    named.append(there[c.channel])
                else:
                    job.log(f"! no notification channel named '{c.channel}' in the settings")
            told: list[str] = []
            for ch in [*named, *(c for c in s.notifications if c not in named)]:
                wanted = {e: v for e, v in events.items() if e in ch.events}
                mine = ch in named
                # what the job names comes first: another channel on the same webhook stays silent. Two that the job
                # names both get their message (each has its mention).
                if not (wanted or mine) or (not mine and self._reached(ch, named)):
                    continue
                if self._enqueue(ch, run_message(job, jd, final, failures | wanted)):
                    told.append(ch.name)
            if told:
                job.log(f"… notifying {', '.join(told)}")
        except Exception as e:  # noqa: BLE001 - a notification never touches the run
            log.warning("job %s: notification not prepared: %s", getattr(job, "id", "-"), type(e).__name__)

    def _repeats(self, job: Any) -> bool:
        if _space_as_before(job):
            return True
        if job.source != "schedule" or job.action not in REPEATING:
            return False
        before = [j for j in self.runs() if j.action == job.action and j.id != job.id and j.created <= job.created
                  and j.status in ("succeeded", "failed")]
        return bool(before) and max(before, key=lambda j: j.created).status == "failed"

    def _reached(self, ch: NotifyChannel, sent: list[NotifyChannel]) -> bool:
        """Whether a message to one of ``sent`` already arrives at this channel's Discord webhook."""
        return isinstance(ch, DiscordChannel) and any(
            isinstance(x, DiscordChannel) and self.store.same_webhook(ch.secret, x.secret) for x in sent)

    def drift_checked(self, r: Any, before: dict, report: dict, guests: bool, partial: bool) -> None:
        state = self.store.load_notify_state()
        if "drift_known" in state:
            known = set(state["drift_known"])
        else:  # the first check since this exists: what the report before had is not new
            known = {drift_key(i) for i in before.get("items") or [] if i.get("kind") not in NOT_COMPARED}
        fresh, now_known = new_drift(known, report, guests, partial)
        if sorted(now_known) != state.get("drift_known"):
            self.store.save_notify_state({**state, "drift_known": sorted(now_known)})
        if not fresh:
            return
        total = sum(1 for i in report["items"] if i.get("kind") not in NOT_COMPARED)
        msg = drift_message(fresh, total)
        if told := self.emit("drift", msg):
            r.log(f"… {len(fresh)} new drift item(s), notifying {', '.join(told)}")

    def new_findings(self, fresh: dict[str, list[dict]]) -> str | None:
        """Vulnerabilities an update check saw for the first time, from the severity set in ``alerts``."""
        s = self.store.load_settings()
        found = findings_summary(fresh, s.alerts.min_severity)
        if found is None:
            return None
        title, machines, worst = found
        lines = [f"{m['name']}: " + m["value"].replace("\n", "; ") for m in machines]
        told = []
        for ch in [c for c in s.notifications if "vulns" in c.events]:
            if self._enqueue(ch, Message(title, lines, "updates", "bad" if worst in ("critical", "high") else "warn",
                                         "vulns", {"machines": [m["name"] for m in machines], "worst": worst})):
                told.append(ch.name)
        return f"… new findings, notifying {', '.join(told)}" if told else None
