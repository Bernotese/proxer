"""Global notifications: the channels of proxer.yaml (``notifications``: Discord, ntfy, e-mail) and the
events they subscribe to.

- A message holds names, a status, counts and a link. Never log output, values or a secret.
- Sending happens on one worker thread with short timeouts: a run only queues its message, so a slow or
  dead mail server neither holds up the next run nor changes a status. A failure is a line in the system
  log and the channel's last result (GET /api/notifications/status). There is no retry.
- Credentials are read from the secret store when a message is sent. An error never contains them, nor
  anything the other side answered.
- Discord stays limited to Discord's hosts (notify.check_webhook). ntfy and SMTP servers may be private
  addresses: only admins can set a channel (main._admin_only). Redirects are not followed.
"""
from __future__ import annotations

import json
import logging
import queue
import smtplib
import ssl
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Any

import httpx

from .models import NTFY_TOPIC_RE, DiscordChannel, IntegrationTLS, JobDef, NotifyChannel, NtfyChannel, SmtpChannel
from .notify import TIMEOUT, NotifyError, _duration, _message, findings_summary, send_discord, should_notify
from .store import Store
from .vault import Vault, VaultError

log = logging.getLogger(__name__)

# level -> (Discord colour, ntfy priority 1-5, ntfy tag)
LEVELS = {"bad": (0xD1242F, 4, "rotating_light"), "warn": (0xBF8700, 3, "warning"), "info": (0x2EA043, 3, "bell")}
# Built-in checks that run every few minutes or hours: a run that fails like the one before says nothing new.
REPEATING = ("drift", "updates")
# Drift items that say "could not be compared" instead of naming a difference.
NOT_COMPARED = ("unreachable", "error")
MAX_BODY = 3500  # bytes; ntfy turns a message over 4096 bytes into an attachment


@dataclass
class Message:
    title: str
    lines: list[str] = field(default_factory=list)
    path: str = ""  # UI route for the link, without "#/"
    level: str = "bad"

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
    return [n for n in (ch.secret, getattr(ch, "topic_secret", None)) if n]


# --- senders -------------------------------------------------------------------------------------
def _ssl_context(tls: IntegrationTLS) -> ssl.SSLContext:
    if tls.ca:
        try:
            return ssl.create_default_context(cadata=tls.ca)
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
    when the job allows that step to fail (the run itself then succeeds)."""
    out: dict[str, list[str]] = {}
    if final == "cancelled":
        return out
    if final == "failed":
        out["run_failed"] = []
    by_action = {"image-build": "image_failed", "certificate": "certificate_failed", "backup": "backup_failed"}
    for stage in (job.pipeline or {}).get("stages", []):
        for st in stage.get("steps", []):
            hosts = [h for h, s in (st.get("host_status") or {}).items() if s == "failed"]
            if st.get("action") in by_action and (hosts or st.get("status") == "failed"):
                out.setdefault(by_action[st["action"]], []).extend(hosts or [st["name"]])
    if job.action in by_action and final == "failed":
        certs = [e["id"] for e in list(job.events) if e.get("type") == "certificate" and e.get("status") == "failed"]
        out[by_action[job.action]] = certs or ([job.target] if job.target else [])
    return {k: list(dict.fromkeys(v)) for k, v in out.items()}


EVENT_TITLES = {"image_failed": "Image build failed", "certificate_failed": "Certificate renewal failed",
                "backup_failed": "Backup failed"}


def run_message(job: Any, jd: JobDef | None, final: str, events: dict[str, list[str]]) -> Message:
    from .pipelines import describe_run

    run = (jd.name or jd.id) if jd else job.job_def or (job.action + (f" {job.target}" if job.target else ""))
    special = [e for e in EVENT_TITLES if e in events]
    lines = [EVENT_TITLES[e] + (f": {_names(events[e])}" if events[e] else "") for e in special]
    title = lines[0] if special else f"Run failed: {run}"
    info = describe_run(job)
    lines += [f"Run: {run}",
              f"Status: {final}" + (" (the job allows this step to fail)" if final == "succeeded" else ""),
              f"Trigger: {job.source}" + (f" ({job.actor})" if job.actor else ""),
              f"Duration: {_duration((job.finished or time.time()) - (job.started or job.created))}"]
    if info["failed_steps"]:
        lines.append(f"Failed steps: {_names(info['failed_steps'])}")
    if info["failed_hosts"]:
        lines.append(f"Failed hosts: {_names(info['failed_hosts'])}")
    return Message(title, lines, f"jobs/{job.id}")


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


def drift_message(fresh: list[dict], total: int, hosts: Iterable[str] = ()) -> Message:
    """``hosts``: the names of the physical hosts. Drift on hosts alone links to the host (or to Hosts);
    everything else links to Machines, where the drift card is."""
    by_vm: dict[str, list[str]] = {}
    for i in fresh:
        what = f"{i.get('module')}: {i.get('step')}" if i.get("level") == "guest" else \
            i.get("spec_field") or {"missing": "not on Proxmox", "destroy": "not in the spec"}.get(
                i.get("kind", ""), i.get("kind"))
        by_vm.setdefault(str(i.get("vm")), []).append(str(what))
    lines = [f"{vm}: {_names(dict.fromkeys(w), 6)}" for vm, w in sorted(by_vm.items())]
    lines = lines[:20] + ([f"+{len(lines) - 20} more machines"] if len(lines) > 20 else [])
    n = len(by_vm)
    path = "machines" if by_vm.keys() - set(hosts) else f"hosts/{next(iter(by_vm))}" if n == 1 else "hosts"
    return Message(f"New drift on {n} machine{'' if n == 1 else 's'}",
                   [*lines, f"{len(fresh)} new, {total} in all"], path, "warn")


# --- the notifier ----------------------------------------------------------------------------------
class Notifier:
    def __init__(self, store: Store, vault: Vault, runs: Callable[[], list[Any]] = list,
                 discord_transport: Callable[[], httpx.BaseTransport | None] = lambda: None):
        self.store, self.vault, self.runs = store, vault, runs
        self.discord_transport = discord_transport
        self.ntfy_transport: httpx.BaseTransport | None = None  # tests put an httpx.MockTransport here
        self.last: dict[str, dict] = {}  # channel name -> {at, ok, error}: since the start of Proxer
        self._queue: queue.Queue[tuple[NotifyChannel, Message]] = queue.Queue(maxsize=200)
        self._worker: threading.Thread | None = None
        self._lock = threading.Lock()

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
            else:
                send_smtp(ch, secret, msg, link)
        except NotifyError:
            raise
        except VaultError as e:
            raise NotifyError("the secret store cannot be read") from e
        except Exception as e:  # noqa: BLE001 - the text of an unexpected error could hold anything
            raise NotifyError(f"internal error ({type(e).__name__})") from e

    def _secret(self, name: str, actor: str) -> str:
        value = (self.vault.get(name, actor=actor) or "").strip()
        if not value:
            raise NotifyError(f"no secret named '{name}' in the secret store")
        return value

    def _enqueue(self, ch: NotifyChannel, msg: Message) -> None:
        try:
            self._queue.put_nowait((ch, msg))
        except queue.Full:
            log.warning("notification dropped, too many are waiting: channel %r", ch.name)
            return
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._work, daemon=True, name="proxer-notify")
                self._worker.start()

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
    def run_ended(self, job: Any, jd: JobDef | None, final: str) -> None:
        """Every run ends here (JobRunner.notify). One message per channel, whatever else went wrong in it."""
        try:
            events = run_events(job, final)
            if not events or self._repeats(job):
                return
            s = self.store.load_settings()
            own = jd.notify.discord if jd and jd.notify.discord and should_notify(jd.notify.discord.on, final) else None
            told = []
            for ch in s.notifications:
                if not set(ch.events) & events.keys() or (own and self._same_webhook(ch, own.webhook_secret)):
                    continue
                self._enqueue(ch, run_message(job, jd, final, events))
                told.append(ch.name)
            if told:
                job.log(f"… notifying {', '.join(told)}")
        except Exception as e:  # noqa: BLE001 - a notification never touches the run
            log.warning("job %s: notification not prepared: %s", getattr(job, "id", "-"), type(e).__name__)

    def _repeats(self, job: Any) -> bool:
        if job.source != "schedule" or job.action not in REPEATING:
            return False
        before = [j for j in self.runs() if j.action == job.action and j.id != job.id and j.created <= job.created
                  and j.status in ("succeeded", "failed")]
        return bool(before) and max(before, key=lambda j: j.created).status == "failed"

    def _same_webhook(self, ch: NotifyChannel, secret: str) -> bool:
        """Whether a message to the webhook in ``secret`` already reaches this channel."""
        if not isinstance(ch, DiscordChannel):
            return False
        return ch.secret == secret or (self.vault.get(ch.secret) or "-") == self.vault.get(secret)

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
        msg = drift_message(fresh, total, [h.name for h in self.store.list_hosts()])
        told = []
        for ch in self.store.load_settings().notifications:
            if "drift" in ch.events:
                self._enqueue(ch, msg)
                told.append(ch.name)
        if told:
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
        for ch in s.notifications:
            if "vulns" not in ch.events or (s.alerts.discord_webhook_secret
                                            and self._same_webhook(ch, s.alerts.discord_webhook_secret)):
                continue
            self._enqueue(ch, Message(title, lines, "updates", "bad" if worst in ("critical", "high") else "warn"))
            told.append(ch.name)
        return f"… new findings, notifying {', '.join(told)}" if told else None
