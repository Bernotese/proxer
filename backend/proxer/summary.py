"""The daily summary: once a day a message to the channels with the event ``summary`` about what is urgent, what comes
up soon and what is news. ``GET /api/summary`` has the same at any time.

``Collector`` works the facts out by fixed rules, from what the checks and runs left behind. It starts no check; only
Proxmox is asked, for the backups and how full its storages are. A fact is a level, a kind, the machine it is about
(None: none, or several) and one finished sentence with every number in it. There is nothing in it that a message may
not hold: names, counts and dates, no log lines and no error texts.

    bad     somebody has to do something: a failed run or backup, a full disk, a service that does not answer, a
            critical vulnerability with a fix
    soon    it can wait for days: security updates, a restart that is due, a disk that will be full, drift
    info    good to know: other updates, new major versions, what is not checked at all

``brief`` is the short form for a language model (docs/reference.md, "Facts of the daily summary"): the most urgent
facts first, with the count of the rest. A model may put a sentence or two in front of the list (``message``,
``intro``), never in its place, and only when every number and name in them is in the facts.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import connectionchecks
from .engine import certs
from .engine.backups import overview
from .engine.space import storages
from .models import SPACE_LIMIT
from .notifications import NOT_COMPARED, Message, _line
from .widgets import failed_runs

if TYPE_CHECKING:
    from .engine.service import Engine
    from .jobs import Job
    from .notifications import Notifier
    from .proxmox import ClusterView
    from .store import Store

log = logging.getLogger(__name__)

DAY = 86400
LEVELS = ("bad", "soon", "info")
MARKS = {"bad": "🔴", "soon": "🟡", "info": "⚪"}
# Also the order within a level.
KINDS = ("proxmox", "machine", "service", "connection", "backup", "disk", "job", "vulnerability", "certificate",
         "restore_test", "update", "restart", "drift", "version", "release", "unchecked")
BRIEF = 10  # facts a model gets
SHOWN = 25  # lines of a message
EACH = 3  # more machines than this with the same share one line
OLD = 8 * DAY  # what was found out before is not told any more
TREND_DAYS = 30
LATE = 6 * 3600  # Proxer was off at the time: later than this the summary of the day is left out
# These say themselves how it is, better than their run does.
OWN_WORDS = {"space-check", "service-check", "restore-test", "certificate"}

# "<key>_1" is the same for one of them.
TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "title": "Daily summary", "calm": "all quiet", "n_bad": "{n} urgent", "n_soon": "{n} soon",
        "nothing": "Nothing to report.", "more": "+{n} more",
        "proxmox": "Proxmox does not answer.", "node": "The node {name} is offline.",
        "access": "{m}: Proxer cannot log in.", "accesses": "Proxer cannot log in to {n} machines: {names}.",
        "incomplete": "{m} is not completely set up, the last run did not finish.",
        "incompletes": "{n} machines are not completely set up: {names}.",
        "service": "{m}: {names} does not answer.", "services": "{n} services on {k} machines do not answer: {names}.",
        "connection": "The external service {name} cannot be used.",
        "conflict_1": "{name}: 1 conflict with an entry that is not Proxer's.",
        "conflict": "{name}: {n} conflicts with entries that are not Proxer's.",
        "alert_1": "{name}: 1 alert of the NAS.", "alert": "{name}: {n} alerts of the NAS.",
        "apps_1": "{name}: 1 app does not run as it should: {names}.",
        "apps": "{name}: {n} apps do not run as they should: {names}.",
        "system": "{name} reports a problem of its own.",
        "disk": "{m}: disk {disk} is {p}% full, {free} GB free.",
        "storage": "Proxmox storage {disk} is {p}% full, {free} GB free.",
        "disk_trend_1": "{m}: disk {disk} will be full in about 1 day, {p}% now.",
        "disk_trend": "{m}: disk {disk} will be full in about {n} days, {p}% now.",
        "storage_trend_1": "Proxmox storage {disk} will be full in about 1 day, {p}% now.",
        "storage_trend": "Proxmox storage {disk} will be full in about {n} days, {p}% now.",
        "unread": "{m}: how full the disks are could not be read.",
        "unreads": "How full the disks are could not be read on {n} machines: {names}.",
        "unread_storage": "How full the storages of Proxmox are could not be read.",
        "backup_run": "The backup “{name}” failed.", "backup_run_on": "The backup “{name}” failed for {names}.",
        "backup_bad": "{m}: the newest backup did not pass its verification.",
        "backup_bads": "The newest backup of {n} machines did not pass its verification: {names}.",
        "overdue_1": "{m}: the last backup is 1 day old.", "overdue": "{m}: the last backup is {n} days old.",
        "overdue_h": "{m}: the last backup is less than a day old, but older than it should be.",
        "overdues": "The backups of {n} machines are too old: {names}.",
        "missing": "{m} has no backup yet.", "missings": "{n} machines have no backup yet: {names}.",
        "no_backup": "{m} is not backed up.", "no_backups": "{n} machines are not backed up: {names}.",
        "job": "The job “{name}” failed.", "job_on": "The job “{name}” failed on {names}.",
        "run": "The run “{name}” failed.",
        "vuln_bad_1": "{m}: 1 critical vulnerability with a fix.",
        "vuln_bad": "{m}: {n} critical vulnerabilities with a fix.",
        "vuln_bads": "{n} critical vulnerabilities with a fix on {k} machines: {names}.",
        "vuln_soon_1": "{m}: 1 vulnerability of high severity with a fix.",
        "vuln_soon": "{m}: {n} vulnerabilities of high severity with a fix.",
        "vuln_soons": "{n} vulnerabilities of high severity with a fix on {k} machines: {names}.",
        "security_1": "{m}: 1 security update.", "security": "{m}: {n} security updates.",
        "securitys": "{n} security updates on {k} machines: {names}.",
        "update_1": "{m}: 1 update.", "update": "{m}: {n} updates.", "updates": "{n} updates on {k} machines: {names}.",
        "restart": "{m} needs a restart after an update.",
        "restarts": "{n} machines need a restart after an update: {names}.",
        "restart_change": "{m} needs a restart to take over a change.",
        "restart_changes": "{n} machines need a restart to take over a change: {names}.",
        "version": "{m}: new major version {tag} of {image}, read its release notes before you update.",
        "versions": "{n} new major versions on {k} machines, read their release notes before you update: {names}.",
        "drift_1": "{m}: 1 difference from the workspace.", "drift": "{m}: {n} differences from the workspace.",
        "drifts": "{n} differences from the workspace on {k} machines: {names}.",
        "cert_failed": "The certificate {name} could not be renewed.", "cert_expired": "The certificate {name} has "
        "expired.", "cert_left_1": "The certificate {name} could not be renewed, it is valid for 1 more day.",
        "cert_left": "The certificate {name} could not be renewed, it is valid for {n} more days.",
        "restore": "{m}: the last restore test failed.", "restores": "The last restore test of {n} machines failed: "
        "{names}.", "release": "A new release of Proxer is available: {version}.",
        "unchecked": "Not checked: {names}.", "u_drift": "drift", "u_updates": "updates", "u_space": "disk space",
        "u_services": "services", "u_connections": "external services", "u_backups": "backups",
        "u_certificates": "certificates", "u_restore_tests": "restore tests", "u_machines": "machines",
        "u_runs": "runs", "u_release": "new releases of Proxer", "and": " and ", "decimal": ".",
    },
    "de": {
        "title": "Tägliche Zusammenfassung", "calm": "alles ruhig", "n_bad": "{n} dringend", "n_soon": "{n} bald",
        "nothing": "Nichts zu berichten.", "more": "+{n} weitere",
        "proxmox": "Proxmox antwortet nicht.", "node": "Der Node {name} ist offline.",
        "access": "{m}: Proxer kann sich nicht anmelden.",
        "accesses": "Proxer kann sich auf {n} Maschinen nicht anmelden: {names}.",
        "incomplete": "{m} ist nicht fertig eingerichtet, der letzte Lauf kam nicht bis zum Ende.",
        "incompletes": "{n} Maschinen sind nicht fertig eingerichtet: {names}.",
        "service": "{m}: {names} antwortet nicht.",
        "services": "{n} Dienste auf {k} Maschinen antworten nicht: {names}.",
        "connection": "Der externe Dienst {name} ist nicht nutzbar.",
        "conflict_1": "{name}: 1 Konflikt mit einem Eintrag, der nicht von Proxer ist.",
        "conflict": "{name}: {n} Konflikte mit Einträgen, die nicht von Proxer sind.",
        "alert_1": "{name}: 1 Warnung des NAS.", "alert": "{name}: {n} Warnungen des NAS.",
        "apps_1": "{name}: 1 App läuft nicht richtig: {names}.",
        "apps": "{name}: {n} Apps laufen nicht richtig: {names}.",
        "system": "{name} meldet ein eigenes Problem.",
        "disk": "{m}: Disk {disk} ist zu {p} % voll, noch {free} GB frei.",
        "storage": "Proxmox-Speicher {disk} ist zu {p} % voll, noch {free} GB frei.",
        "disk_trend_1": "{m}: Disk {disk} ist in etwa 1 Tag voll, jetzt {p} %.",
        "disk_trend": "{m}: Disk {disk} ist in etwa {n} Tagen voll, jetzt {p} %.",
        "storage_trend_1": "Proxmox-Speicher {disk} ist in etwa 1 Tag voll, jetzt {p} %.",
        "storage_trend": "Proxmox-Speicher {disk} ist in etwa {n} Tagen voll, jetzt {p} %.",
        "unread": "{m}: Der Füllstand der Disks war nicht lesbar.",
        "unreads": "Der Füllstand der Disks war auf {n} Maschinen nicht lesbar: {names}.",
        "unread_storage": "Der Füllstand der Proxmox-Speicher war nicht lesbar.",
        "backup_run": "Das Backup „{name}“ ist fehlgeschlagen.",
        "backup_run_on": "Das Backup „{name}“ ist für {names} fehlgeschlagen.",
        "backup_bad": "{m}: Das neueste Backup hat die Prüfung nicht bestanden.",
        "backup_bads": "Das neueste Backup von {n} Maschinen hat die Prüfung nicht bestanden: {names}.",
        "overdue_1": "{m}: Das letzte Backup ist 1 Tag alt.", "overdue": "{m}: Das letzte Backup ist {n} Tage alt.",
        "overdue_h": "{m}: Das letzte Backup ist keinen Tag alt, aber älter als vorgesehen.",
        "overdues": "Die Backups von {n} Maschinen sind zu alt: {names}.",
        "missing": "{m} hat noch kein Backup.", "missings": "{n} Maschinen haben noch kein Backup: {names}.",
        "no_backup": "{m} wird nicht gesichert.", "no_backups": "{n} Maschinen werden nicht gesichert: {names}.",
        "job": "Der Job „{name}“ ist fehlgeschlagen.", "job_on": "Der Job „{name}“ ist auf {names} fehlgeschlagen.",
        "run": "Der Lauf „{name}“ ist fehlgeschlagen.",
        "vuln_bad_1": "{m}: 1 kritische Sicherheitslücke, die ein Update behebt.",
        "vuln_bad": "{m}: {n} kritische Sicherheitslücken, die ein Update behebt.",
        "vuln_bads": "{n} kritische Sicherheitslücken auf {k} Maschinen, die ein Update behebt: {names}.",
        "vuln_soon_1": "{m}: 1 schwere Sicherheitslücke, die ein Update behebt.",
        "vuln_soon": "{m}: {n} schwere Sicherheitslücken, die ein Update behebt.",
        "vuln_soons": "{n} schwere Sicherheitslücken auf {k} Maschinen, die ein Update behebt: {names}.",
        "security_1": "{m}: 1 Sicherheitsupdate.", "security": "{m}: {n} Sicherheitsupdates.",
        "securitys": "{n} Sicherheitsupdates auf {k} Maschinen: {names}.",
        "update_1": "{m}: 1 Update.", "update": "{m}: {n} Updates.",
        "updates": "{n} Updates auf {k} Maschinen: {names}.",
        "restart": "{m} braucht nach einem Update einen Neustart.",
        "restarts": "{n} Maschinen brauchen nach einem Update einen Neustart: {names}.",
        "restart_change": "{m} braucht einen Neustart, um eine Änderung zu übernehmen.",
        "restart_changes": "{n} Maschinen brauchen einen Neustart, um eine Änderung zu übernehmen: {names}.",
        "version": "{m}: neue Hauptversion {tag} von {image}, vor dem Update die Release Notes lesen.",
        "versions": "{n} neue Hauptversionen auf {k} Maschinen, vor dem Update die Release Notes lesen: {names}.",
        "drift_1": "{m}: 1 Abweichung vom Workspace.", "drift": "{m}: {n} Abweichungen vom Workspace.",
        "drifts": "{n} Abweichungen vom Workspace auf {k} Maschinen: {names}.",
        "cert_failed": "Das Zertifikat {name} konnte nicht erneuert werden.",
        "cert_expired": "Das Zertifikat {name} ist abgelaufen.",
        "cert_left_1": "Das Zertifikat {name} konnte nicht erneuert werden, es gilt noch 1 Tag.",
        "cert_left": "Das Zertifikat {name} konnte nicht erneuert werden, es gilt noch {n} Tage.",
        "restore": "{m}: Der letzte Restore-Test ist fehlgeschlagen.",
        "restores": "Der letzte Restore-Test von {n} Maschinen ist fehlgeschlagen: {names}.",
        "release": "Eine neue Version von Proxer ist verfügbar: {version}.",
        "unchecked": "Nicht geprüft: {names}.", "u_drift": "Drift", "u_updates": "Updates",
        "u_space": "Speicherplatz", "u_services": "Dienste", "u_connections": "externe Dienste",
        "u_backups": "Backups", "u_certificates": "Zertifikate", "u_restore_tests": "Restore-Tests",
        "u_machines": "Maschinen", "u_runs": "Läufe", "u_release": "neue Versionen von Proxer", "and": " und ",
        "decimal": ",",
    },
}
# The parts, each with the word for "not checked" when it cannot be worked out.
PARTS = (("machines", "u_machines"), ("services", "u_services"), ("connections", "u_connections"),
         ("backups", "u_backups"), ("space", "u_space"), ("runs", "u_runs"), ("vulns", "u_updates"),
         ("updates", "u_updates"), ("drift", "u_drift"), ("certificates", "u_certificates"),
         ("restore_tests", "u_restore_tests"), ("release", "u_release"))


class Collector:
    """``states``: the rows of GET /api/states. ``release``: the version of a newer release of Proxer, or
    None."""

    def __init__(self, store: Store, engine: Engine, live: ClusterView, runs: list[Job],
                 states: Callable[[], list[dict[str, Any]]],
                 release: Callable[[], str | None], language: str = "en", now: float | None = None):
        self.store, self.engine, self.live, self.runs = store, engine, live, runs
        self.states, self.release = states, release
        self.language, self.texts = language, TEXTS[language]
        self.now = now or time.time()
        self.machines = {m.name for m in store.list_machines()}
        self.facts: list[dict[str, Any]] = []
        self.told_runs: set[str | None] = set()
        self.unchecked: list[str] = []

    # --- words ---
    def say(self, key: str, n: int | None = None, **kw: Any) -> str:
        text = self.texts.get(f"{key}_1") if n == 1 else None
        return _line((text or self.texts[key]).format(n=n, **kw))

    def names(self, names: Iterable[str], limit: int = 10) -> str:
        found = list(names)
        more = [self.texts["more"].format(n=len(found) - limit)] if len(found) > limit else []
        return ", ".join([*found[:limit], *more])

    def add(self, level: str, kind: str, machine: str | None, text: str, href: str) -> None:
        self.facts.append({"level": level, "kind": kind, "machine": machine, "text": text, "href": href})

    def each(self, level: str, kind: str, key: str, rows: dict[str, int | None], href: str) -> None:
        """A fact per machine ({machine: how many}), one for all when they are many: then the key gets an s."""
        rows = dict(sorted(rows.items()))
        if len(rows) <= EACH:
            for m, n in rows.items():
                self.add(level, kind, m, self.say(key, n, m=m), href)
            return
        counts = [n for n in rows.values() if n is not None]
        text = self.say(key + ("es" if key == "access" else "s"), sum(counts) if counts else len(rows), k=len(rows),
                        names=self.names(rows))
        self.add(level, kind, None, text, href)

    def skip(self, word: str) -> None:
        if self.texts[word] not in self.unchecked:
            self.unchecked.append(self.texts[word])

    def fresh(self, at: float | None) -> bool:
        return bool(at) and self.now - float(at or 0) < OLD

    # --- all of it ---
    def report(self) -> dict[str, Any]:
        for part, word in PARTS:
            before = len(self.facts)
            try:
                getattr(self, "_" + part)()
            except Exception as e:  # one file that does not load must not take the rest away
                log.warning("daily summary: without %s: %s", part, type(e).__name__, exc_info=True)
                del self.facts[before:]
                self.skip(word)
        if self.unchecked:
            *first, last = self.unchecked
            self.add("info", "unchecked", None, self.say("unchecked", names=self.texts["and"].join(
                x for x in (", ".join(first), last) if x)), "#/checks")
        self.facts.sort(key=lambda f: (LEVELS.index(f["level"]), KINDS.index(f["kind"]), f["machine"] or ""))
        counts = {lv: sum(f["level"] == lv for f in self.facts) for lv in LEVELS}
        return {"version": 1, "language": self.language, "at": self.now,
                "date": datetime.fromtimestamp(self.now).strftime("%Y-%m-%d"),
                "quiet": not counts["bad"] and not counts["soon"], "counts": counts, "facts": self.facts}

    # --- one per part ---
    def _machines(self) -> None:
        if not self.live.ok:
            self.add("bad", "proxmox", None, self.say("proxmox"), "#/settings/proxmox")
        for node, state in sorted(self.live.nodes.items()):
            if state == "offline":
                self.add("bad", "proxmox", None, self.say("node", name=node), "#/storage")
        rows = [m for m in self.states() if not m["busy"]]
        self.told_runs = {m.get("run") for m in rows if m["state"] == "incomplete"} - {None}
        for state, key in (("no_access", "access"), ("incomplete", "incomplete")):
            self.each("bad", "machine", key, {m["name"]: None for m in rows if m["state"] == state}, "#/machines")

    def _services(self) -> None:
        down: dict[str, list[str]] = {}
        known = False
        for name in sorted(self.machines):
            for c in self.engine.service_state.view(name)["checks"]:
                known = True
                if c["status"] == "failed":
                    down.setdefault(name, []).append(c["name"])
        if known and not self.store.load_settings().service_check_interval_min:
            self.skip("u_services")
        if len(down) <= EACH:
            for m, names in down.items():
                self.add("bad", "service", m, self.say("service", m=m, names=self.names(names, 5)), "#/machines")
        else:
            self.add("bad", "service", None, self.say("services", sum(map(len, down.values())), k=len(down),
                                                      names=self.names(down)), "#/machines")

    def _connections(self) -> None:
        every, states = self.store.load_settings().connection_check_interval_min, self.store.load_integration_state()
        for i in self.store.list_integrations():
            if not i.enabled:
                continue
            state, name, href = states.get(i.id) or {}, i.name or i.id, f"#/integrations/{i.id}"
            if (connectionchecks.view(self.store, i, state, every) or {}).get("state") == "down":
                self.add("bad", "connection", None, self.say("connection", name=name), href)
            if n := (connectionchecks.report_of(i, state).get("counts") or {}).get("conflict"):
                self.add("soon", "connection", None, self.say("conflict", n, name=name), href)
            alerts = connectionchecks.nas_alerts(self.store, i, state)["items"]
            if alerts and connectionchecks.capability(i) != "nas":  # they are about the apps behind it
                named = {f"app:{a['id']}": a["name"] for a in (state.get("deployed") or {}).get("items") or []}
                if away := sorted(named[a["id"]] for a in alerts if a["id"] in named):
                    self.add("bad", "connection", None, self.say("apps", len(away), name=name,
                                                                 names=self.names(away, 5)), href)
                if any(a["id"] == "system" for a in alerts):
                    self.add("soon", "connection", None, self.say("system", name=name), href)
            elif alerts:
                level = "bad" if any(a.get("level") in connectionchecks.BAD_LEVELS for a in alerts) else "soon"
                self.add(level, "connection", None, self.say("alert", len(alerts), name=name), f"#/storage/{i.id}")

    def _backups(self) -> None:
        if not self.live.ok:
            self.skip("u_backups")
            return
        got = overview(self.engine, lambda _: True, self.now)
        rows = got["machines"]
        if got["error"] or any(m["state"] == "unknown" for m in rows):
            self.skip("u_backups")

        def those(state: str, covered: bool | None = None) -> list[dict[str, Any]]:
            return [m for m in rows if m["state"] == state and covered in (None, bool(m["jobs"]))]

        self.each("bad", "backup", "backup_bad", {m["name"]: None for m in those("failed")}, "#/backups")
        late = {m["name"]: int((self.now - m["last"]["time"]) // DAY) for m in those("overdue")}
        if len(late) <= EACH:
            for m, days in sorted(late.items()):
                self.add("soon", "backup", m, self.say("overdue" if days else "overdue_h", days, m=m), "#/backups")
        else:  # the sum of their days says nothing
            self.each("soon", "backup", "overdue", dict.fromkeys(late), "#/backups")
        self.each("soon", "backup", "missing", {m["name"]: None for m in those("missing", True)}, "#/backups")
        self.each("info", "backup", "no_backup", {m["name"]: None for m in those("missing", False)}, "#/backups")

    def _space(self) -> None:
        space = self.engine.space_state
        data = space.load()
        now_there, _ = storages(self.live.usage) if self.live.ok else ([], [])
        if now_there:  # they are known without a check, so their trend is as well
            space.sample(now_there, self.now)
        kept = data["storages"] or {}
        limits = {d["name"]: d.get("limit", SPACE_LIMIT) for d in kept.get("disks") or []}
        trends = space.trends(self.now)
        rows: list[tuple[str | None, dict[str, Any], bool]] = [
            (None, d, d["percent"] >= limits.get(d["name"], SPACE_LIMIT)) for d in now_there]
        seen, unread = False, {}
        for name, r in sorted(data["machines"].items()):
            if name not in self.machines or not self.fresh(r.get("checked")):
                continue
            seen = True
            if r.get("error"):
                unread[name] = None
            if self.fresh(r.get("read", r.get("checked"))):
                rows += [(name, d, bool(d.get("low"))) for d in r["disks"]]
        if not seen and self.machines:
            self.skip("u_space")
        for machine, d, low in rows:
            what, days = "storage" if machine is None else "disk", trends.get(machine, {}).get(d.get("id", d["name"]))
            if low:
                free = f"{d['free'] / 1e9:.1f}".replace(".", self.texts["decimal"])
                self.add("bad", "disk", machine, self.say(what, m=machine, disk=d["name"], p=d["percent"], free=free),
                         "#/storage")
            elif days is not None and days <= TREND_DAYS:
                n = max(1, round(days))
                self.add("bad" if n <= 2 else "soon", "disk", machine,
                         self.say(f"{what}_trend", n, m=machine, disk=d["name"], p=d["percent"]), "#/storage")
        self.each("info", "disk", "unread", unread, "#/storage")

    def _runs(self) -> None:
        for j in failed_runs(self.runs, self.now):
            steps = [st for stage in (j.pipeline or {}).get("stages", []) for st in stage.get("steps", [])
                     if st.get("status") == "failed"]
            actions = {str(st.get("action")) for st in steps} or {j.action}
            if j.id in self.told_runs or actions <= OWN_WORDS:
                continue
            hosts = {h for st in steps for h, s in (st.get("host_status") or {}).items() if s == "failed"}
            hosts |= {str(e["vm"]) for e in list(j.events) if e.get("type") == "vm-backup"
                      and e.get("status") == "failed" and e.get("vm")}
            jd = self.store.get_jobdef(j.job_def) if j.job_def else None
            name = (jd.name or jd.id) if jd else j.job_def or " ".join(x for x in (j.action, j.target) if x)
            backup = actions <= {"vm-backup"}
            key = "backup_run" if backup else "job" if j.job_def else "run"
            on = bool(hosts) and key != "run"
            text = self.say(key + ("_on" if on else ""), name=name, names=self.names(sorted(hosts), 5))
            self.add("bad", "backup" if backup else "job", next(iter(hosts)) if len(hosts) == 1 else None, text,
                     f"#/jobs/{j.id}")

    def _vulns(self) -> None:
        worst: dict[str, dict[str, int | None]] = {"bad": {}, "soon": {}}
        for name, rep in self.store.load_vulns().items():
            if name not in self.machines or not self.fresh(rep.get("checked")):
                continue
            for level, severity in (("bad", "critical"), ("soon", "high")):
                n = len({f.get("cve") or f["id"] for f in rep.get("findings") or [] if f.get("severity") == severity
                         and f.get("fix") in ("fixable", "image-update")})
                if n:
                    worst[level][name] = n
        for level, rows in worst.items():
            self.each(level, "vulnerability", f"vuln_{level}", rows, "#/updates")

    def _updates(self) -> None:
        security: dict[str, int | None] = {}
        other: dict[str, int | None] = {}
        restart: dict[str, int | None] = {}
        taken: dict[str, int | None] = {}  # it takes a change of the spec over with its next start
        major: dict[str, list[tuple[str, str]]] = {}
        seen = False
        for name, rep in self.store.load_updates().items():
            if name not in self.machines or rep.get("error") or not self.fresh(rep.get("checked")):
                continue
            seen, s = True, rep.get("summary") or {}
            new = {str(c.get("image")): v["tag"] for c in rep.get("containers") or [] for v in c.get("newer") or []
                   if v.get("major")}
            same = {str(c.get("image")) for c in rep.get("containers") or []
                    if any(not v.get("major") for v in c.get("newer") or [])}
            if new:
                major[name] = sorted(new.items())
            if n := s.get("security") or 0:
                security[name] = n
            if n := (s.get("packages") or 0) - n + (s.get("images_outdated") or 0) + len(same):
                other[name] = n
        for m in self.states():
            if m["restart"]:
                (restart if m["restart"]["updates"] else taken)[m["name"]] = None
        self.each("soon", "update", "security", security, "#/updates")
        self.each("info", "update", "update", other, "#/updates")
        self.each("soon", "restart", "restart", restart, "#/machines")
        self.each("soon", "restart", "restart_change", taken, "#/machines")
        found = [(m, image, tag) for m, rows in sorted(major.items()) for image, tag in rows]
        if len(found) <= EACH:
            for m, image, tag in found:
                text = self.say("version", m=m, image=image.rpartition(":")[0] or image, tag=tag)
                self.add("info", "version", m, text, "#/updates")
        else:
            text = self.say("versions", len(found), k=len(major), names=self.names(sorted(major)))
            self.add("info", "version", None, text, "#/updates")
        if not seen and self.machines:
            self.skip("u_updates")

    def _drift(self) -> None:
        d = self.store.load_drift()
        if not self.fresh(d.get("checked")) or d.get("error"):
            if self.machines:
                self.skip("u_drift")
            return
        per: dict[str, int | None] = {}
        for i in d.get("items") or []:
            if i.get("kind") not in NOT_COMPARED:
                per[str(i.get("vm"))] = (per.get(str(i.get("vm"))) or 0) + 1
        self.each("soon", "drift", "drift", per, "#/rollout/~drift")

    def _certificates(self) -> None:
        state = self.store.load_certificate_state()
        for c in self.store.list_certificates():
            st = certs.status(c, state.get(c.id) or {}, self.now)
            if not c.enabled or st["state"] not in ("failed", "expired"):
                continue
            left = st["days_left"]
            key = "cert_expired" if st["state"] == "expired" else "cert_failed" if left is None else "cert_left"
            self.add("bad", "certificate", None, self.say(key, left, name=c.id), f"#/certificates/{c.id}")

    def _restore_tests(self) -> None:
        last: dict[str, dict[str, Any]] = {}
        for rep in self.engine.restores.all():  # newest first
            if rep.get("result") and rep["machine"] in self.machines:
                last.setdefault(rep["machine"], rep)
        self.each("bad", "restore_test", "restore",
                  {m: None for m, r in last.items() if r["result"] == "failed"}, "#/backups")

    def _release(self) -> None:
        if version := self.release():
            self.add("info", "release", None, self.say("release", version=version), "#/proxer-update")


# --- what is made of it ---------------------------------------------------------------------------------
def brief(report: dict[str, Any], limit: int = BRIEF) -> dict[str, Any]:
    """The facts for a language model: no links, the most urgent ones, and how many more there are."""
    facts = [{k: f[k] for k in ("level", "kind", "machine", "text")} for f in report["facts"]]
    return {**{k: report[k] for k in ("version", "language", "date", "quiet", "counts")}, "facts": facts[:limit],
            "more": max(0, len(facts) - limit)}


def title(report: dict[str, Any]) -> str:
    t, n = TEXTS[report["language"]], report["counts"]
    parts = [t[f"n_{lv}"].format(n=n[lv]) for lv in ("bad", "soon") if n[lv]]
    return f"{t['title']}: {', '.join(parts) or t['calm']}"


def message(report: dict[str, Any], intro: str = "") -> Message:
    """``intro``: a sentence or two in front of the list, from the language model of the AI mode (ai/intro.py)."""
    t, facts = TEXTS[report["language"]], report["facts"]
    lines = [f"{MARKS[f['level']]} {f['text']}" for f in facts[:SHOWN]] or [t["nothing"]]
    if len(facts) > SHOWN:
        lines.append(t["more"].format(n=len(facts) - SHOWN))
    n = report["counts"]
    return Message(title(report), [*([intro] if intro else []), *lines], "", "bad" if n["bad"] else "warn" if n["soon"]
                   else "info", data=brief(report, SHOWN))


# --- once a day -----------------------------------------------------------------------------------------
class DailySummaries:
    """Sends it when it is time. Called on every tick of the scheduler; what it works out, it does in a thread of its
    own. ``build(language)`` is the report of a Collector, ``opening(brief)`` a sentence or two in front of it or ""."""

    def __init__(self, store: Store, notifier: Notifier, build: Callable[[str], dict[str, Any]],
                 clock: Callable[[], datetime] = datetime.now, opening: Callable[[dict[str, Any]], str] | None = None):
        self.opening = opening
        self.store, self.notifier, self.build, self.clock = store, notifier, build, clock
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        return self.store._json("summary.json", {})

    def _note(self, **values: Any) -> None:
        self.store._save_json("summary.json", {**self._load(), **values})

    @staticmethod
    def _at(day: datetime, when: str) -> datetime:
        hour, minute = when.split(":")
        return day.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)

    def next(self) -> float | None:
        conf, now = self.store.load_settings().summary, self.clock()
        if not conf.enabled:
            return None
        at = self._at(now, conf.time)
        return (at if at > now else at + timedelta(days=1)).timestamp()

    def due(self) -> str | None:
        """The day a summary is missing for (YYYY-MM-DD), None while there is none."""
        conf, now = self.store.load_settings().summary, self.clock()
        state = self._load()
        plan = state.get("plan") or {}
        if not conf.enabled:
            if plan:
                self._note(plan=None)
            return None
        if plan.get("time") != conf.time:  # switched on, or another time: not for a time that is over
            plan = {"time": conf.time, "since": now.timestamp()}
            self._note(plan=plan)
        # of today, or the one of yesterday evening when Proxer was off around midnight
        for at in (self._at(now, conf.time), self._at(now - timedelta(days=1), conf.time)):
            day = at.strftime("%Y-%m-%d")
            if state.get("day") != day and at <= now and (now - at).total_seconds() < LATE and \
                    plan["since"] <= at.timestamp() + 60:
                return day
        return None

    def tick(self, wait: bool = False) -> None:
        if self._lock.locked() or not (day := self.due()):
            return
        self._note(day=day)  # first: one that fails is not tried every few seconds
        if wait:
            self._run()
        else:
            threading.Thread(target=self._run, daemon=True, name="proxer-summary").start()

    def _run(self) -> None:
        try:
            self.send(self.store.load_settings().summary.only_problems)
        except Exception:  # a background job must never take the service down
            log.exception("the daily summary could not be made")

    def send(self, only_problems: bool = False) -> list[str]:
        """Now, to every channel with the event. Returns their names."""
        with self._lock:
            report = self.build(self.store.load_settings().summary.language)
            if only_problems and report["quiet"]:
                log.info("daily summary: all quiet, nothing sent")
                return []
            intro = ""
            if self.opening is not None and "summary" in {e for c in self.store.load_settings().notifications
                                                          for e in c.events}:
                try:
                    intro = self.opening(brief(report))
                except Exception as e:  # noqa: BLE001 - the facts are the summary, this is only its opening
                    log.warning("daily summary without an opening: %s", type(e).__name__)
            told = self.notifier.emit("summary", message(report, intro))
            self._note(last={"at": time.time(), "channels": told, "counts": report["counts"]})
            if not told:
                log.warning("daily summary: no channel has the event, nothing sent")
            return told


# --- routes ---------------------------------------------------------------------------------------------
MESSAGES_PER_HOUR = 20
NO_CHANNEL = "no notification channel has the event '{0}': tick it on the page Notifications"


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=3000)
    level: Literal["info", "warn", "bad"] = "info"


def register(app: FastAPI, *, daily: DailySummaries, notifier: Notifier, actor: Callable[[Request], str],
             holds_secret: Callable[[str], bool]) -> None:
    sent: deque[float] = deque()
    guard = threading.Lock()

    @app.get("/api/summary")
    def get_summary(language: Literal["en", "de"] | None = None) -> dict[str, Any]:
        """What the daily summary would say now: ``facts``, the most urgent first ({level: bad, soon or info, kind,
        machine (null: none, or several), text, href}), ``counts`` per level, ``quiet`` (nothing is bad or soon) and
        ``title``. ``language``: other than the one in the settings. Also ``next``, when it is sent, ``last`` ({at,
        channels, counts}) and ``channels``, those with the event. Starts no check: it tells what the last
        ones found."""
        s = daily.store.load_settings()
        report = daily.build(language or s.summary.language)
        return {**report, "title": title(report), "next": daily.next(), "last": daily._load().get("last"),
                "channels": [c.name for c in s.notifications if "summary" in c.events]}

    @app.post("/api/summary/send")
    def send_summary() -> dict[str, Any]:
        """Send the summary now, to every channel with the event ``summary``."""
        if not any("summary" in c.events for c in daily.store.load_settings().notifications):
            raise HTTPException(409, NO_CHANNEL.format("Daily summary"))
        return {"channels": daily.send()}

    @app.post("/api/messages")
    def send_message(body: MessageIn, request: Request) -> dict[str, Any]:
        """Send a text of one's own to every channel with the event ``message``: for an agent that looked at the facts
        itself. It says who sent it. Refused when it holds a value of the secret store, and after 20 in an hour."""
        if not any("message" in c.events for c in notifier.store.load_settings().notifications):
            raise HTTPException(409, NO_CHANNEL.format("Message of an assistant"))
        if holds_secret(f"{body.title}\n{body.text}"):
            raise HTTPException(422, "the text holds a value of the secret store and is not sent")
        with guard:
            now = time.monotonic()
            while sent and now - sent[0] > 3600:
                sent.popleft()
            if len(sent) >= MESSAGES_PER_HOUR:
                raise HTTPException(429, f"at most {MESSAGES_PER_HOUR} messages in an hour")
            sent.append(now)
        who = actor(request)
        lines = [ln for ln in body.text.splitlines() if ln.strip()]
        told = notifier.emit("message", Message(body.title, [*lines, f"– {who.partition(':')[2] or who}"], "",
                                                body.level, data={"from": who}))
        return {"channels": told}
