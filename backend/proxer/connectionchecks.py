"""Whether the external services behind the connections answer, asked again every few minutes (ConnectionMonitor).

Two looks, both read only and neither a run:

* **Does it answer?** Every ``connection_check_interval_min`` minutes, the provider's own ``test()``: log in, read
  something cheap. From a NAS the alerts come along, from a system that deploys apps the apps: it is asked every
  minute, because people look at them on the dashboard.
* **Is it as wanted?** Once an hour, the same comparison a dns-, proxy-, nas- or pbs-check makes, so that a conflict is
  seen without somebody asking for it.

What was found is in ``.proxer/integrations.json``, next to what the runs keep there::

    "health": {"state": "ok" | "failing" | "down" | "unknown", "kind": null, "message": "...", "checked": ...,
               "since": ..., "failures": 0, "failed_since": null, "last_ok": ..., "target": "..."}
    "nas_alerts": {"checked": ..., "items": [{"id", "level", "text", "since"}], "error": null, "target": "..."}
    "deployed": the apps behind the connection, see deployedapps.py
    "told": {"down": false, "conflicts": ["..."], "alerts": ["..."]}

``failing`` is one failure. It becomes ``down`` when the next one, at least CONFIRM seconds later, fails as well: one
dropped answer is no outage. ``target`` stands for the connection and the version of its secret; when one of them
changes, what was known is about something else and the service is asked at once.

A refused login is not tried again every few minutes: AdGuard Home and others lock out an address that keeps failing.
Connection tests and runs report what they saw as well (``heard``), and nobody is told but by the monitor, so a run that
finds the service away and the next look do not tell it twice.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from . import deployedapps
from .integrations import IntegrationError, open_provider, provider_class
from .integrations.apps import AppsProvider
from .integrations.nas import NasProvider
from .models import INTEGRATION_ACTIONS, Integration
from .vault import VaultError

if TYPE_CHECKING:
    from .engine.service import Engine
    from .store import Store

log = logging.getLogger(__name__)

COMPARE_EVERY = 3600.0  # seconds between two comparisons of the same connection
CONFIRM = 45.0  # seconds a failure has to last before it counts as an outage
RETRY = 60.0  # after the first failure, so that an outage is known soon
# The credentials were refused: the second try, and every one after it. No product locks out at this pace.
REFUSED_RETRY, REFUSED_WAIT = 15 * 60.0, 3600.0
LIMITED_WAIT = 15 * 60.0  # the service limits requests: that is an answer, but it wants to be left alone
# What a run knows about the service itself; its other errors are about what it wanted there.
CONTACT = {"connect", "timeout", "tls", "auth", "redirect", "rate"}
# The capability, the key of its report in the state, and the page that shows it.
REPORTS = {"dns": ("dns", "dns"), "proxy": ("proxy", "proxy"), "nas": ("nas", "storage"), "backup": ("pbs", "backups")}
APPS_MIN = 1  # minutes between two looks at a system that deploys apps
QUIET_LEVELS = {"info", "notice"}  # alerts of a NAS that need nobody
BAD_LEVELS = {"error", "critical", "alert", "emergency"}


# --- what is known about one connection -------------------------------------------------------------
def target_of(store: Store, integ: Integration) -> str:
    """Stands for the connection as it is and the version of its secret. Holds nothing of either."""
    try:
        meta = store.vault.meta(integ.credentials.secret) if integ.credentials.secret else None
    except VaultError:  # the store cannot be read right now: whoever uses the connection says so
        meta = None
    text = f"{integ.model_dump_json()}|{(meta or {}).get('updated')}"
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def heard(store: Store, integ: Integration, error: IntegrationError | None, message: str = "",
          alerts: dict[str, Any] | None = None, now: float | None = None, target: str | None = None,
          apps: dict[str, Any] | None = None) -> None:
    """Somebody talked to the service: ``error`` is why it failed, None when it answered. ``alerts``: ``items`` of a
    NAS, or the ``error`` that kept them from being read: then the last ones stay. ``apps``: what AppsProvider.look()
    said. ``target``: target_of() before the service was asked. Thrown away when the connection or its secret was
    changed meanwhile, or somebody looked later."""
    now = now or time.time()
    with store.lock:
        try:
            if store.get_integration(integ.id) != integ:
                return
        except Exception:  # noqa: BLE001 - edited by hand into something that does not load
            return
        state = store.integration_state(integ.id)
        seen, target = target, target_of(store, integ)
        if seen is not None and seen != target:
            return
        old = state.get("health") or {}
        if old.get("target") != target:
            old = {}
        # a time ahead of the clock is no later look, the clock was set back
        if now < (old.get("checked") or 0) <= time.time():
            return
        new = {"state": "ok", "kind": None, "message": message or old.get("message") or "answers", "checked": now,
               "since": old.get("since") if old.get("state") == "ok" else now, "failures": 0, "failed_since": None,
               "last_ok": now, "target": target}
        if error is not None and error.kind == "rate":
            new = {"state": "unknown", "since": now, "failures": 0, "failed_since": None, "last_ok": None, **old,
                   "kind": "rate", "message": str(error), "checked": now, "target": target}
        elif error is not None:
            since = old.get("failed_since") or now
            down = old.get("state") == "down" or bool(old.get("failures")) and now - since >= CONFIRM
            word = "down" if down else "failing"
            new = {"state": word, "kind": error.kind, "message": str(error), "checked": now,
                   "since": old.get("since") if old.get("state") == word else now,
                   "failures": (old.get("failures") or 0) + 1, "failed_since": since, "last_ok": old.get("last_ok"),
                   "target": target}
        elif old.get("state") != "ok":
            new["message"] = message or "answers"  # not the old reason
        values: dict[str, Any] = {"health": new}
        if apps is not None:
            values["deployed"] = deployedapps.looked(integ, state, apps, now)
            alerts = {"items": deployedapps.alerts(values["deployed"], CONFIRM)}
        if alerts is not None:
            was = state.get("nas_alerts") or {}
            values["nas_alerts"] = {"checked": now, "error": None, "target": target,
                                    "items": was.get("items") or [] if was.get("target") == target else [], **alerts}
        store.update_integration_state(integ.id, **values)


def heard_by_run(store: Store, integ: Integration, error: IntegrationError | None, target: str) -> None:
    """What a check or an apply learned about the service. An error about what it wanted there says nothing."""
    if error is None or error.kind in CONTACT:
        heard(store, integ, error, target=target)


def wait(health: dict[str, Any], minutes: int) -> float:
    """Seconds until the service is asked again."""
    every = minutes * 60.0
    if health.get("kind") == "auth":
        return max(every, REFUSED_RETRY if (health.get("failures") or 0) < 2 else REFUSED_WAIT)
    if health.get("kind") == "rate":
        return max(every, LIMITED_WAIT)
    return min(every, RETRY) if health.get("state") == "failing" else every


def _pace(integ: Integration, minutes: int) -> int:
    """Minutes between two looks at this connection; 0 = never."""
    return min(minutes, APPS_MIN) if "apps" in _abilities(integ) else minutes


def view(store: Store, integ: Integration, state: dict[str, Any], minutes: int) -> dict[str, Any] | None:
    """The health as the API shows it, None while nothing is known about the connection as it is now. ``stale``:
    older than it should be, so it says nothing about the service now. ``next``: when it is asked again."""
    h = state.get("health")
    if not h or h.get("target") != target_of(store, integ):
        return None
    minutes = _pace(integ, minutes)
    due = h["checked"] + wait(h, minutes) if minutes else None
    late = due + 2 * minutes * 60 + 600 if due else h["checked"] + 3600
    return {k: h.get(k) for k in ("state", "kind", "message", "checked", "since", "last_ok")} | {
        "stale": time.time() > late, "next": due if integ.enabled else None}


def capability(integ: Integration) -> str | None:
    """What Proxer compares on this connection."""
    return next((c for c in REPORTS if c in _abilities(integ)), None)


def _abilities(integ: Integration) -> frozenset[str]:
    try:
        return provider_class(integ).capabilities
    except IntegrationError:
        return frozenset()


def report_of(integ: Integration, state: dict[str, Any]) -> dict[str, Any]:
    """The last comparison, whoever made it: a run or the monitor."""
    kind = capability(integ)
    return (state.get(REPORTS[kind][0]) or {}) if kind else {}


def _conflicts(report: dict[str, Any]) -> dict[str, str]:
    """key -> what a person reads, for every conflict of a report."""
    out = {}
    for it in report.get("items") or []:
        if it.get("status") == "conflict":
            name = str(it.get("key") or it.get("name"))
            out[f"{it.get('kind') or it.get('type') or 'host'} {name}"] = name
    return out


def nas_alerts(store: Store, integ: Integration, state: dict[str, Any]) -> dict[str, Any]:
    """The alerts of the NAS, or about the apps of a connection, as it is connected now: ``items`` a
    person should see, and why they could not be read last time (``error``; the items are then from before)."""
    kept = state.get("nas_alerts") or {}
    if not kept or not {"nas", "apps"} & _abilities(integ) or kept.get("target") != target_of(store, integ):
        return {"items": [], "error": None}
    return {"items": [a for a in kept.get("items") or [] if a.get("level") not in QUIET_LEVELS],
            "error": kept.get("error")}


def problem_word(kind: str | None) -> str:
    """What is wrong with a service, in the words of a message."""
    return {"auth": "refuses the credentials", "permission": "refuses access", "connect": "does not answer",
            "timeout": "does not answer", "tls": "has a certificate that is not trusted",
            "config": "cannot be asked"}.get(kind or "", "answers with an error")


# --- the thread ---------------------------------------------------------------------------------------
class ConnectionMonitor:
    """Asks every enabled connection again, in its own thread: no run, so it neither waits for a long one nor fills
    the list of runs. A connection that a run is working on is left alone until the run has ended."""

    def __init__(self, store: Store, engine: Engine, runner: Any, tick: float = 20.0):
        self.store, self.engine, self.runner, self.tick = store, engine, runner, tick
        self.on_changes: Callable[[list[dict]], None] = lambda changes: None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._read: dict[str, str] = {}  # connection -> the target whose secret was read since the start
        self._tried: dict[str, float] = {}  # connection -> when it was compared last, also without a result

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="proxer-connections")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.tick):
            try:
                self.run_due()
            except Exception as e:  # the monitor must keep going
                log.warning("the checks of the connections failed: %s", type(e).__name__, exc_info=True)

    # --- who is in the way ---
    def worked_on(self, integ: Integration, behind: set[str], since: float | None = None) -> bool:
        """Whether a run is using this connection or changing the machine behind it (``behind``), or may be. With
        ``since`` also whether one did that has ended after this time."""
        from .servicechecks import READ_ONLY

        for j in self.runner.all():
            ended = since is not None and (getattr(j, "finished", None) or 0) >= since \
                and not getattr(j, "never_started", False)
            if not ended and (j.status not in ("queued", "running") or getattr(j, "waiting", False)):
                continue
            if j.action in INTEGRATION_ACTIONS and j.target in (None, "", integ.id):
                return True
            if j.action.startswith("app-") or j.action == "certificate":  # an address, a DNS challenge
                return True
            steps = [st for stage in (getattr(j, "pipeline", None) or {}).get("stages") or []
                     for st in stage.get("steps") or []]
            if any(st.get("action") in INTEGRATION_ACTIONS for st in steps):
                return True
            if j.action not in READ_ONLY and (j.machines is None or behind & {*j.machines}):
                return True
        return False

    # --- one round ---
    def run_due(self, now: float | None = None) -> list[str]:
        """Ask every connection that is due, compare those that are, and tell what is new. Returns the ids asked."""
        from .claims import behind

        minutes = self.store.load_settings().connection_check_interval_min
        if not minutes:
            return []
        now = now or time.time()
        machines = self.store.list_machines()
        rows = [(i, behind(self.store, i, machines)) for i in self.store.list_integrations() if i.enabled]
        states = self.store.load_integration_state()
        due = [r for r in rows if self._due(r[0], states.get(r[0].id) or {}, minutes, now) and not self.worked_on(*r)]
        if due:
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="proxer-connection") as pool:
                list(pool.map(lambda r: self._ask(*r, now), due))
        states = self.store.load_integration_state()
        for row in rows:  # one after the other: there is no hurry
            if self._stop.is_set():
                break
            if self._compare_due(row[0], states.get(row[0].id) or {}, now) and not self.worked_on(*row):
                self._compare(*row, now)
        if news := self._news([i for i, _ in rows]):
            self.on_changes(news)
        return [i.id for i, _ in due]

    def _due(self, integ: Integration, state: dict, minutes: int, now: float) -> bool:
        h = state.get("health")
        if not h or h.get("target") != target_of(self.store, integ):
            return True
        last = h["checked"]
        if h["state"] == "ok" and capability(integ) == "nas":  # a run says that it answers, not what it warns about
            last = min(last, (state.get("nas_alerts") or {}).get("checked") or 0)
        if h["state"] == "ok" and "apps" in _abilities(integ):  # a connection test does not note the apps
            last = min(last, (state.get("deployed") or {}).get("checked") or 0)
        return now - last >= wait(h, _pace(integ, minutes)) - self.tick / 2

    def _ask(self, integ: Integration, behind: set[str], now: float) -> None:
        error, message, alerts, apps, provider = None, "", None, None, None
        target, begun = target_of(self.store, integ), time.time()
        # One line in the secret store's trail says that the monitor uses it; 288 a day would bury the others.
        actor = "connection check" if self._read.get(integ.id) != target else None
        try:
            provider = open_provider(self.store, self.store.vault, integ.id, actor)
            self._read[integ.id] = target
            message = provider.test()
            if isinstance(provider, AppsProvider):
                apps = provider.seen
            if isinstance(provider, NasProvider):
                try:
                    alerts = {"items": provider.alerts()}
                except IntegrationError as e:  # it answers, only the alerts may not be read
                    alerts = {"error": str(e)}
                    log.debug("connection %s: no alerts: %s", integ.id, e)
        except IntegrationError as e:
            error = e
        except Exception as e:  # one service must not end the round for the others
            log.warning("connection %s: the check failed: %s", integ.id, type(e).__name__, exc_info=True)
            error = IntegrationError(f"the answer was not understood ({type(e).__name__})")
        finally:
            if provider is not None:
                try:
                    provider.close()
                except Exception as e:  # noqa: BLE001 - closing must not change the result
                    log.debug("connection %s: close failed: %s", integ.id, type(e).__name__)
        # A run that worked there meanwhile may have restarted the service: such an answer says nothing.
        if not self.worked_on(integ, behind, begun):
            heard(self.store, integ, error, message, alerts, now, target, apps)

    # --- as wanted? ---
    def _compare_due(self, integ: Integration, state: dict, now: float) -> bool:
        last = max(report_of(integ, state).get("checked") or 0, self._tried.get(integ.id, 0))
        return capability(integ) is not None and (state.get("health") or {}).get("state") == "ok" and \
            now - last >= COMPARE_EVERY

    def _compare(self, integ: Integration, behind: set[str], now: float) -> None:
        """The check of the runs, without a run. Nothing but the report is written, and that only when nobody else
        looked or changed something meanwhile."""
        from .engine import NullReporter
        from .engine.backups import PbsRunner
        from .engine.dns import DnsRunner
        from .engine.nas import NasRunner
        from .engine.proxy import ProxyRunner

        self._tried[integ.id] = now
        target, begun = target_of(self.store, integ), time.time()
        kind = capability(integ)
        assert kind is not None
        before = report_of(integ, self.store.integration_state(integ.id)).get("checked")
        try:
            runner: Any = PbsRunner(self.engine, None) if kind == "backup" else \
                {"dns": DnsRunner, "proxy": ProxyRunner, "nas": NasRunner}[kind](self.store, self.engine.address, None)
            if kind == "proxy":  # it reads the certificates with their keys: each time a line in the trail
                runner.cert_actor = "connection check"
            report = runner.one(NullReporter(), integ, apply=False, save=False)
        except Exception as e:  # one service must not end the round for the others
            log.warning("connection %s: the comparison failed: %s", integ.id, type(e).__name__, exc_info=True)
            return
        if report["error"] and not report["items"]:
            log.info("connection %s could not be compared: %s", integ.id, report["error"])
            return
        if self.worked_on(integ, behind, begun):
            return
        with self.store.lock:
            try:
                same = self.store.get_integration(integ.id) == integ and target_of(self.store, integ) == target
            except Exception:  # noqa: BLE001 - edited by hand into something that does not load
                same = False
            state = self.store.integration_state(integ.id)
            if same and report_of(integ, state).get("checked") == before:
                self.store.update_integration_state(integ.id, **{REPORTS[kind][0]: report})

    # --- news ---
    def _news(self, integs: list[Integration]) -> list[dict]:
        """What nobody was told yet: [{id, name, what, text, page, level}], ``what`` = down, up, conflict, alert or
        again (an app that had an alert runs again)."""
        out = []
        for integ in integs:
            with self.store.lock:
                state = self.store.integration_state(integ.id)
                if not state.get("health"):
                    continue  # removed, or not asked yet
                old = {"down": False, "conflicts": [], "alerts": [], **(state.get("told") or {})}
                new = dict(old)
                row = {"id": integ.id, "name": integ.name or integ.id}
                h = state["health"]
                if h["state"] == "down" and not old["down"]:
                    new["down"] = True
                    out.append({**row, "what": "down", "text": h["message"], "kind": h["kind"], "level": "bad",
                                "page": f"integrations/{integ.id}"})
                elif h["state"] == "ok" and old["down"]:
                    new["down"] = False
                    out.append({**row, "what": "up", "text": "", "level": "info", "page": f"integrations/{integ.id}"})
                report, kind = report_of(integ, state), capability(integ)
                if kind and not (report.get("error") and not report.get("items")):  # else nothing was compared
                    found = _conflicts(report)
                    new["conflicts"] = sorted(found)
                    page = REPORTS[kind][1]
                    out += [{**row, "what": "conflict", "text": text, "level": "warn",
                             "page": page if kind == "backup" else f"{page}/{integ.id}"}
                            for key, text in found.items() if key not in old["conflicts"]]
                nas = nas_alerts(self.store, integ, state)
                alerts = {str(a.get("id") or a["text"]): a for a in nas["items"]}
                if not nas["error"]:  # else they were not read
                    gone = {*old["alerts"]} - alerts.keys()
                    new["alerts"] = sorted({*alerts} | deployedapps.unsettled(integ, state, gone))
                    out += [{**row, "what": "again", "text": f"{name} runs again", "level": "info",
                             "page": f"integrations/{integ.id}"}
                            for name in deployedapps.runs_again(integ, state, gone)]
                page = f"{'storage' if kind == 'nas' else 'integrations'}/{integ.id}"
                out += [{**row, "what": "alert", "text": a["text"], "page": page,
                         "level": "bad" if a["level"] in BAD_LEVELS else "warn"}
                        for key, a in alerts.items() if key not in old["alerts"]]
                if new != old:
                    self.store.update_integration_state(integ.id, told=new)
        return out
