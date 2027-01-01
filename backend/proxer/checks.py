"""What Proxer looks at again and again, in one list (GET /api/checks, the page Checks): switched on or not, how
often, what the last one found, and which channel is told.

It stores nothing. Where a check is switched on stays where it was: a setting (``setting``), a job with a step for it
(``jobs``), or nothing at all (``automatic``: it works while there is something to check). Neither Proxmox nor a
machine is asked. Not here: runs that change something, image rebuilds and other jobs (GET /api/schedules).
"""
from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any, NamedTuple

from . import connectionchecks
from .engine import certs
from .engine.service import Engine
from .jobs import DONE
from .models import Host, Integration, JobDef, Machine
from .notifications import NOT_COMPARED
from .selfupdate import ReleaseWatch
from .store import Store


class Info(NamedTuple):
    title: str
    text: str
    href: str  # the page that shows what it found
    actions: tuple[str, ...]  # a job with one of these steps does it too
    events: tuple[str, ...]  # of a channel (models.NOTIFY_EVENTS): those that tell of a finding
    setting: tuple[str, str, int] | None = None  # (key in proxer.yaml, unit, highest value); 0 = off


CHECKS: dict[str, Info] = {
    "drift": Info("Drift", "Do Proxmox and the machines still match the workspace?", "#/rollout/~drift",
                  ("drift",), ("drift",), ("drift_interval_min", "minutes", 10080)),
    "updates": Info("Updates and vulnerabilities", "Pending packages and container images on every running machine, "
                    "and known vulnerabilities", "#/updates", ("updates",), ("updates", "vulns"),
                    ("updates_interval_hours", "hours", 720)),
    "services": Info("Service checks", "Do the services of the modules answer?", "#/machines", ("service-check",),
                     ("service",), ("service_check_interval_min", "minutes", 1440)),
    "connections": Info("External services", "Do the DNS servers, proxies, NAS and backup servers behind the "
                        "connections answer, has the NAS an alert? Once an hour: is there what Proxer wants on them?",
                        "#/integrations", ("dns-check", "proxy-check", "nas-check", "pbs-check"), ("connection",),
                        ("connection_check_interval_min", "minutes", 1440)),
    "space": Info("Disk space", "How full the disks of the machines and the storages of Proxmox are", "#/storage",
                  ("space-check",), ("space_low", "run_failed")),
    "sizing": Info("Load of the machines", "How much memory does every VM and container really need? For the "
                   "suggestions of the page Optimization", "#/sizing", (), (),
                   ("sizing_interval_min", "minutes", 1440)),
    "certificates": Info("Certificates", "Renews certificates in time", "#/certificates", ("certificate",),
                         ("certificate_failed", "run_failed")),
    "backups": Info("Backups", "Backs up the machines and says when one fails", "#/backups", ("vm-backup",),
                    ("backup_failed", "run_failed")),
    "restore-tests": Info("Restore tests", "Does a backup really work? Restores one as an isolated copy, checks it "
                          "and deletes it", "#/backups", ("restore-test",), ("restore_failed", "run_failed")),
    "proxer": Info("Proxer itself", "Is there a newer release? It is never installed by itself", "#/proxer-update", (),
                   ("proxer_release",), ("release_check_hours", "hours", 720)),
}


def _n(count: int, one: str, many: str = "") -> str:
    return f"{count} {one if count == 1 else many or one + 's'}"


def _result(state: str, text: str) -> dict[str, str]:
    """``state``: ok, warn or bad, like the lamps of the UI."""
    return {"state": state, "text": text}


def _newest(times: Iterable[float | None]) -> float | None:
    return max((t for t in times if t), default=None)


class Checks:
    def __init__(self, store: Store, engine: Engine, schedules: list[dict], runs: list[Any],
                 releases: ReleaseWatch | None = None):
        self.releases = releases
        self.store, self.engine, self.schedules = store, engine, schedules
        self.settings = store.load_settings()
        self.jobs = store.list_jobdefs()
        self.runs = sorted((r for r in runs if r.status in DONE), key=lambda r: -r.created)
        self.specs = store.list_machines()
        self.machines = {m.name for m in self.specs}

    def report(self) -> list[dict[str, Any]]:
        return [self._row(ident, info) for ident, info in CHECKS.items()]

    def _row(self, ident: str, info: Info) -> dict[str, Any]:
        jobs = [j for j in self.jobs if self._steps(j) & {*info.actions}]
        timed = [j for j in jobs if j.enabled and j.triggers.schedules]
        every = getattr(self.settings, info.setting[0]) if info.setting else 0
        automatic = ident == "certificates"
        on = bool(every or timed) or (automatic and any(s["id"] == ident for s in self.schedules))
        checked, result = getattr(self, "_" + ident.replace("-", "_"))()
        run, status = next(((r, s) for r in self.runs if (s := self._status(r, info.actions))), (None, None))
        due = {j.id for j in timed}
        own = self.releases.next() if ident == "proxer" and self.releases else None  # it is no run either
        nxt = [s["next"] for s in self.schedules
               if s["next"] and (s["job_def"] in due if s["job_def"] else s["id"] == ident)]
        ended = (run.finished or run.created) if run else 0
        # a result can be newer than the last run: service checks are asked without one
        last = {"at": ended, "run": run.id, "status": status} if run and ended >= (checked or 0) else \
            {"at": checked, "run": None, "status": None} if checked else None
        if ident == "services" and every:  # each machine has its own time (ServiceMonitor.run_due)
            views = [self.engine.service_state.view(n) for n in self.machines]
            nxt += [max((v["checked"] or 0) + every * 60, time.time()) for v in views if v["checks"]]
        if ident == "connections" and every:  # and so has each connection
            nxt += [max(h["next"], time.time()) for _, h, _ in self._health() if h and h["next"]]
        nxt += [max(own, time.time())] if own is not None else []
        if ident == "sizing" and every and checked:
            nxt += [max(checked + every * 60, time.time())]
        # nobody but the monitor sends its event: switched off, only the runs of a job tell somebody
        events = () if ident == "connections" and not every else info.events
        return {
            "id": ident, "title": info.title, "text": info.text, "href": info.href, "on": on, "automatic": automatic,
            "setting": {"key": info.setting[0], "value": every, "unit": info.setting[1], "max": info.setting[2]}
            if info.setting else None,
            "jobs": [{"id": j.id, "name": j.name or j.id, "enabled": j.enabled, "schedules": j.triggers.schedules,
                      "also": sorted(self._steps(j) - {*info.actions})} for j in jobs],
            "actions": [*info.actions],
            "next": min(nxt) if nxt else None,
            "last": last,
            "result": result, "events": [*info.events], "channels": self._told(events, timed),
        }

    @staticmethod
    def _status(run: Any, actions: tuple[str, ...]) -> str | None:
        """How the check went in this run, None when it was not part of it: the steps the run had count, not those its
        job has today, and not what else the job did."""
        if run.action in actions:
            return run.status
        got = [st.get("status") for stage in (run.pipeline or {}).get("stages", []) for st in stage.get("steps", [])
               if st.get("action") in actions and (st.get("status") in ("succeeded", "failed") or st.get("started"))]
        return next((s for s in ("failed", "cancelled") if s in got), "succeeded") if got else None

    def _checkable(self, m: Machine) -> bool:
        """Whether an update check logs in to the machine at all, as far as the workspace knows."""
        if isinstance(m, Host):
            return m.enabled and self.store.host_connected(m)
        return bool(m.vmid and m.started and not m.appliance)

    @staticmethod
    def _steps(jd: JobDef) -> set[str]:
        return {st.action for stage in jd.stages for st in stage.steps}

    def _told(self, events: tuple[str, ...], jobs: list[JobDef]) -> list[str]:
        """The channels that hear of a finding: through their events, or because a job of the check names them
        for a run that failed (one named for success alone says nothing of a finding)."""
        def fails(on: list[str]) -> bool:
            return "failure" in on or "always" in on

        named = {c.channel for j in jobs for c in j.notify.channels if fails(c.on)}
        return [c.name for c in self.settings.notifications if {*events} & {*c.events} or c.name in named]

    # --- what the last one found: (when, result) -----------------------------------------------------
    def _drift(self) -> tuple[float | None, dict | None]:
        d = self.store.load_drift()
        if not d.get("checked"):
            return None, None
        items = d.get("items") or []
        found = [i for i in items if i.get("kind") not in NOT_COMPARED]
        silent = {i.get("vm") for i in items if i.get("kind") in NOT_COMPARED}
        on = {i.get("vm") for i in found}
        text = [f"{_n(len(found), 'difference')} on {_n(len(on), 'machine')}"] if found else []
        if silent:
            text.append(f"{_n(len(silent), 'machine')} not compared")
        if d.get("error"):
            return d["checked"], _result("bad", "Proxmox could not be compared")
        return d["checked"], _result("warn", ", ".join(text)) if text else _result("ok", "No drift")

    def _updates(self) -> tuple[float | None, dict | None]:
        reports = {n: r for n, r in self.store.load_updates().items() if n in self.machines}
        reps = [*reports.values()]
        scans = {n: r for n, r in self.store.load_vulns().items() if n in self.machines}
        vulns = [r.get("summary") or {} for r in scans.values()]
        when = _newest(r.get("checked") for r in reps)
        if not when:
            return None, None
        sums = [r.get("summary") or {} for r in reps if not r.get("error")]
        waiting = [s.get("packages", 0) + s.get("images_outdated", 0) + s.get("images_newer", 0) for s in sums]
        # not checked at all, or only in part: neither may read "up to date"
        failed = {n for n, r in reports.items() if r.get("error") or r.get("apt_error") or r.get("docker_error")
                  or (r.get("summary") or {}).get("images_unknown") or n not in scans}
        failed |= {n for n, r in scans.items() if r.get("error") or any(i.get("error") for i in r.get("images") or [])}
        never = [m.name for m in self.specs if m.name not in reports and self._checkable(m)]
        severe = sum(v.get("critical", 0) + v.get("high", 0) for v in vulns)
        text = []
        if sum(waiting):
            text.append(f"{_n(sum(waiting), 'update')} on {_n(sum(1 for w in waiting if w), 'machine')}")
        if total := sum(v.get("total", 0) for v in vulns):
            text.append(_n(total, "known vulnerability", "known vulnerabilities")
                        + (f" ({severe} high or critical)" if severe else ""))
        if failed:
            text.append(f"{_n(len(failed), 'machine')} not fully checked")
        if never:
            text.append(f"{_n(len(never), 'machine')} not checked yet")
        return when, _result("warn", ", ".join(text)) if text else _result("ok", "Everything is up to date")

    def _services(self) -> tuple[float | None, dict | None]:
        views = [self.engine.service_state.view(n) for n in self.machines]
        states = [c["status"] for v in views for c in v["checks"]]
        if not states:
            return None, None
        bad, unknown = states.count("failed"), states.count("unknown")
        text = [f"{bad} of {_n(len(states), 'service')} {'does' if bad == 1 else 'do'} not answer"] if bad else []
        if unknown:
            text.append(f"{unknown} unknown")
        return _newest(v["checked"] for v in views), \
            _result("bad" if bad else "warn", ", ".join(text)) if text else \
            _result("ok", f"{_n(len(states), 'service')} {'answers' if len(states) == 1 else 'answer'}")

    def _health(self) -> list[tuple[Integration, dict | None, dict]]:
        """The enabled connections, each with its health and its state."""
        states, every = self.store.load_integration_state(), self.settings.connection_check_interval_min
        return [(i, connectionchecks.view(self.store, i, st := states.get(i.id) or {}, every), st)
                for i in self.store.list_integrations() if i.enabled]

    def _connections(self) -> tuple[float | None, dict | None]:
        rows = self._health()
        known = [(i, h) for i, h, _ in rows if h]
        if not known:
            return None, None
        when = _newest(h["checked"] for _, h in known)
        down = [i.name or i.id for i, h in known if h["state"] == "down"]
        once = [i.name or i.id for i, h in known if h["state"] == "failing" and not h["stale"]]
        old = [h for _, h in known if h["state"] == "unknown" or h["stale"] and h["state"] != "down"]
        counts = [connectionchecks.report_of(i, st).get("counts") or {} for i, _, st in rows]
        conflicts = sum(c.get("conflict", 0) for c in counts)
        open_ = sum(c.get(k, 0) for c in counts for k in ("create", "update", "delete", "error"))
        nas = [(i.name or i.id, connectionchecks.nas_alerts(self.store, i, st)) for i, _, st in rows]
        alerts = sum(len(a["items"]) for _, a in nas)
        text = [f"Cannot be used: {', '.join(down)}"] if down else []
        text += [_n(conflicts, "conflict")] if conflicts else []
        text += [_n(alerts, 'alert')] if alerts else []
        text += [f"The alerts of {name} could not be read" for name, a in nas if a["error"]]
        text += [f"{_n(open_, 'difference')} to apply"] if open_ else []
        text += [f"Failed once, asked again: {', '.join(once)}"] if once else []
        if missing := len(rows) - len(known) + len(old):
            text.append(f"{missing} not checked lately")
        if text:
            return when, _result("bad" if down else "warn", ", ".join(text))
        return when, _result("ok", f"{_n(len(known), 'external service')} "
                                   f"{'answers' if len(known) == 1 else 'answer'}")

    def _space(self) -> tuple[float | None, dict | None]:
        data = self.engine.space_state.load()
        rows = [r for n, r in data["machines"].items() if n in self.machines]
        where = " and ".join([*([_n(len(rows), "machine")] if rows else []),
                              *(["the storages of Proxmox"] if data["storages"] else [])])
        rows += [data["storages"]] if data["storages"] else []
        if not rows:
            return None, None
        low = sum(1 for r in rows for d in r["disks"] if d.get("low"))
        failed = sum(1 for r in rows if r.get("error"))
        text = [f"{_n(low, 'disk')} almost full"] if low else []
        if failed:
            text.append(f"{failed} not read")
        return _newest(r.get("checked") for r in rows), \
            _result("warn", ", ".join(text)) if text else _result("ok", f"Enough space on {where}")

    def _sizing(self) -> tuple[float | None, dict | None]:
        data = {n: r for n, r in self.engine.sizing_state.load().items() if n in self.machines}
        if not data:
            return None, None
        failed = sum(1 for r in data.values() if r.get("error"))
        text = f"Memory of {_n(len(data) - failed, 'machine')} read"
        return _newest(r.get("checked") for r in data.values()), \
            _result("warn", f"{text}, {failed} not reached") if failed else _result("ok", text)

    def _certificates(self) -> tuple[float | None, dict | None]:
        state = self.store.load_certificate_state()
        got = {c.id: certs.status(c, state.get(c.id) or {}) for c in self.store.list_certificates() if c.enabled}
        if not got:
            return None, None
        bad = [i for i, s in got.items() if s["state"] in ("failed", "expired")]
        never = [i for i, s in got.items() if s["state"] == "never"]
        when = _newest(s["last_attempt"] for s in got.values())
        if bad:
            return when, _result("bad", f"Failed or expired: {', '.join(bad)}")
        if never:
            return when, _result("warn", f"Not issued yet: {', '.join(never)}")
        return when, _result("ok", f"{_n(len(got), 'certificate')} valid")

    def _backups(self) -> tuple[float | None, dict | None]:
        for r in self.runs:
            status = self._status(r, CHECKS["backups"].actions)
            if not status:
                continue
            ends = {e["vm"]: e["status"] for e in list(r.events)
                    if e.get("type") == "vm-backup" and e.get("status") in ("succeeded", "failed")}
            failed = sorted(n for n, s in ends.items() if s == "failed")
            when = r.finished or r.created
            if failed:
                return when, _result("bad", f"Failed: {', '.join(failed)}")
            if status == "failed":  # before the first machine, e.g. Proxmox did not answer
                return when, _result("bad", "The last backup failed")
            if ends:
                return when, _result("ok", f"{_n(len(ends), 'machine')} backed up")
        return None, None

    def _proxer(self) -> tuple[float | None, dict | None]:
        return self.releases.result() if self.releases else (None, None)

    def _restore_tests(self) -> tuple[float | None, dict | None]:
        last: dict[str, dict] = {}
        for rep in self.engine.restores.all():  # newest first
            if rep.get("result") and rep["machine"] in self.machines:
                last.setdefault(rep["machine"], rep)
        if not last:
            return None, None
        by = {s: sorted(n for n, r in last.items() if r["result"] == s) for s in ("failed", "error")}
        when = _newest(r.get("finished") or r.get("started") for r in last.values())
        if by["failed"]:
            return when, _result("bad", f"Failed: {', '.join(by['failed'])}")
        if by["error"]:
            return when, _result("warn", f"Could not be tested: {', '.join(by['error'])}")
        return when, _result("ok", f"{_n(len(last), 'machine')} tested")
