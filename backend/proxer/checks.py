"""What Proxer looks at again and again, in one list (GET /api/checks, the page Checks): switched on or not, how
often, what the last one found, and which channel is told.

It stores nothing. Where a check is switched on stays where it was: a setting (``setting``), a job with a step for it
(``jobs``), or nothing at all (``automatic``: it works while there is something to check). Neither Proxmox nor a
machine is asked. Not here: runs that change something, image rebuilds and other jobs (GET /api/schedules).
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

from .engine import certs
from .engine.service import Engine
from .jobs import DONE
from .models import JobDef
from .notifications import NOT_COMPARED
from .store import Store


class Info(NamedTuple):
    title: str
    text: str
    href: str  # the page that shows what it found
    actions: tuple[str, ...]  # a job with one of these steps does it too
    events: tuple[str, ...]  # of a channel (models.NOTIFY_EVENTS)
    setting: tuple[str, str, int] | None = None  # (key in proxer.yaml, unit, highest value); 0 = off


CHECKS: dict[str, Info] = {
    "drift": Info("Drift", "Do Proxmox and the machines still match the workspace?", "#/drift", ("drift",), ("drift",),
                  ("drift_interval_min", "minutes", 10080)),
    "updates": Info("Updates and vulnerabilities", "Pending packages and container images on every running machine, "
                    "and known vulnerabilities", "#/updates", ("updates",), ("updates", "vulns"),
                    ("updates_interval_hours", "hours", 720)),
    "services": Info("Service checks", "Do the services of the modules answer?", "#/machines", ("service-check",),
                     ("service",), ("service_check_interval_min", "minutes", 1440)),
    "space": Info("Disk space", "How full the disks of the machines and the storages of Proxmox are", "#/storage",
                  ("space-check",), ("space_low", "run_failed")),
    "certificates": Info("Certificates", "Renews certificates in time", "#/certificates", ("certificate",),
                         ("certificate_failed", "certificate_issued", "run_failed")),
    "backups": Info("Backups", "Backs up the machines and says when one fails", "#/backups", ("vm-backup",),
                    ("backup_failed", "run_failed")),
    "restore-tests": Info("Restore tests", "Does a backup really work? Restores one as an isolated copy, checks it "
                          "and deletes it", "#/backups", ("restore-test",), ("restore_failed", "run_failed")),
}


def _n(count: int, one: str, many: str = "") -> str:
    return f"{count} {one if count == 1 else many or one + 's'}"


def _result(state: str, text: str) -> dict[str, str]:
    """``state``: ok, warn or bad, like the lamps of the UI."""
    return {"state": state, "text": text}


def _newest(times: Iterable[float | None]) -> float | None:
    return max((t for t in times if t), default=None)


class Checks:
    def __init__(self, store: Store, engine: Engine, schedules: list[dict], runs: list[Any]):
        self.store, self.engine, self.schedules = store, engine, schedules
        self.settings = store.load_settings()
        self.jobs = store.list_jobdefs()
        self.runs = sorted((r for r in runs if r.status in DONE), key=lambda r: -r.created)
        self.machines = {m.name for m in store.list_machines()}

    def report(self) -> list[dict[str, Any]]:
        return [self._row(ident, info) for ident, info in CHECKS.items()]

    def _row(self, ident: str, info: Info) -> dict[str, Any]:
        jobs = [j for j in self.jobs if self._steps(j) & {*info.actions}]
        timed = [j for j in jobs if j.enabled and j.triggers.schedules]
        every = getattr(self.settings, info.setting[0]) if info.setting else 0
        automatic = ident == "certificates"
        on = bool(every or timed) or (automatic and any(s["id"] == ident for s in self.schedules))
        checked, result = getattr(self, "_" + ident.replace("-", "_"))()
        run = next((r for r in self.runs if r.action in info.actions or r.job_def in {j.id for j in jobs}), None)
        due = {j.id for j in timed}
        nxt = [s["next"] for s in self.schedules
               if s["next"] and (s["job_def"] in due if s["job_def"] else s["id"] == ident)]
        ended = (run.finished or run.created) if run else 0
        # a result can be newer than the last run: service checks are asked without one
        last = {"at": ended, "run": run.id, "status": run.status} if run and ended >= (checked or 0) else \
            {"at": checked, "run": None, "status": None} if checked else None
        if ident == "services" and every and checked:
            nxt.append(checked + every * 60)
        return {
            "id": ident, "title": info.title, "text": info.text, "href": info.href, "on": on, "automatic": automatic,
            "setting": {"key": info.setting[0], "value": every, "unit": info.setting[1], "max": info.setting[2]}
            if info.setting else None,
            "jobs": [{"id": j.id, "name": j.name or j.id, "enabled": j.enabled, "schedules": j.triggers.schedules,
                      "also": sorted(self._steps(j) - {*info.actions})} for j in jobs],
            "next": min(nxt) if nxt else None,
            "last": last,
            "result": result, "events": [*info.events], "channels": self._told(info.events, timed),
        }

    @staticmethod
    def _steps(jd: JobDef) -> set[str]:
        return {st.action for stage in jd.stages for st in stage.steps}

    def _told(self, events: tuple[str, ...], jobs: list[JobDef]) -> list[str]:
        """The channels that hear of a finding: through their events, or because a job of the check names them. The
        webhooks of before 0.21 count until the next start makes channels of them."""
        named = {c.channel for j in jobs for c in j.notify.channels if c.on}
        out = [c.name for c in self.settings.notifications if {*events} & {*c.events} or c.name in named]
        old = any(j.notify.discord for j in jobs) or ("vulns" in events and self.settings.alerts.discord_webhook_secret)
        return [*out, *(["Discord"] if old else [])]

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
        failed = {n for n, r in reports.items() if r.get("error") or r.get("apt_error") or r.get("docker_error")} | \
            {n for n, r in scans.items() if r.get("error")}
        severe = sum(v.get("critical", 0) + v.get("high", 0) for v in vulns)
        text = []
        if sum(waiting):
            text.append(f"{_n(sum(waiting), 'update')} on {_n(sum(1 for w in waiting if w), 'machine')}")
        if total := sum(v.get("total", 0) for v in vulns):
            text.append(_n(total, "known vulnerability", "known vulnerabilities")
                        + (f" ({severe} high or critical)" if severe else ""))
        if failed:
            text.append(f"{_n(len(failed), 'machine')} not fully checked")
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

    def _space(self) -> tuple[float | None, dict | None]:
        data = self.engine.space_state.load()
        rows = [r for n, r in data["machines"].items() if n in self.machines]
        rows += [data["storages"]] if data["storages"] else []
        if not rows:
            return None, None
        low = sum(1 for r in rows for d in r["disks"] if d.get("low"))
        failed = sum(1 for r in rows if r.get("error"))
        text = [f"{_n(low, 'disk')} almost full"] if low else []
        if failed:
            text.append(f"{failed} not read")
        return _newest(r.get("checked") for r in rows), \
            _result("warn", ", ".join(text)) if text else _result("ok", "Enough space")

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
            ends = {e["vm"]: e["status"] for e in list(r.events)
                    if e.get("type") == "vm-backup" and e.get("status") in ("succeeded", "failed")}
            if ends:
                failed = sorted(n for n, s in ends.items() if s == "failed")
                return r.finished or r.created, _result("bad", f"Failed: {', '.join(failed)}") if failed else \
                    _result("ok", f"{_n(len(ends), 'machine')} backed up")
        return None, None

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
