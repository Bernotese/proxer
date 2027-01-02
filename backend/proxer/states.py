"""The one state of every machine and every app, the same on every page (GET /api/states).

A machine is in exactly one of these, the first that holds:

    unmanaged    imported, but not handed over: runs leave it alone
    new          saved, not on Proxmox yet
    no_access    it runs, and Proxer could not log in the last time
    incomplete   a run did not get to its end: something failed, was cancelled or interrupted. A rollout goes on there
    changes      something is saved that is not rolled out
    restart      rolled out, but it takes a change over with its next start
    ready        nothing to do
    leftover     only on Proxmox: it has Proxer's tag, and no spec any more

``restart`` is a field as well, beside every state: a machine with open changes may wait for a restart too. It is the
one answer to "must it be rebooted" for every page, from three sources: a change of the spec, the last check for
updates and the last vulnerability scan (``_restart``). The pages show such a machine as ready, and the reboot as
something to do.

Whether it is switched on stands beside it (``power``), and so does the run that works on it right now (``busy``). An
app has the same states, without ``unmanaged``, ``restart`` and ``leftover``. ``next`` is what a person can do about it.

Nothing is asked for this: it reads what runs left behind (openchanges.py) and the list of machines Proxmox gave last.
"""
from __future__ import annotations

import time
from collections.abc import Collection
from typing import Any

from .engine.modules import base_id
from .engine.service import Engine
from .models import VM, App, Host, Machine
from .proxmox import ClusterView, match_vm
from .store import Store

NEXT = {"unmanaged": "manage", "new": "rollout", "no_access": "access", "incomplete": "continue", "changes": "rollout",
        "restart": "restart", "leftover": "remove"}
# runs that change something on the machines they name
WORKS = {"apply", "deploy", "configure", "app-install", "app-remove", "module-remove", "service-user", "upgrade",
         "power", "pipeline", "vm-restore", "vm-rename", "destroy"}
_FIELDS = {"cores": "cores", "memory": "memory", "ciuser": "login", "sshkeys": "SSH keys", "name": "host name",
           "nesting": "nesting"}


class States:
    """``runs``: the runs the account may see. ``only``: the machines it may see, None = all of them."""

    def __init__(self, store: Store, engine: Engine, live: ClusterView, runs: list[Any],
                 only: Collection[str] | None = None):
        self.store, self.engine, self.live, self.only = store, engine, live, only
        self.notes = engine.open.notes()
        self.open = {m["name"]: m for m in engine.open.report(only)["machines"]}
        self.machines: dict[str, Machine] = {m.name: m for m in store.list_machines()}
        self.ended = {j.id: j.status for j in runs}
        self.active = {j.id for j in runs if j.status in ("queued", "running") and not j.waiting}
        self.busy: dict[str, dict[str, Any]] = {}
        for j in runs:
            if j.id in self.active and j.action in WORKS:
                for name in j.machines or ():
                    self.busy[name] = {"run": j.id, "action": j.action}
        s, known = store.load_settings(), store.load_outputs()
        rows = live.guests if live.ok else live.last
        self.rows = {n: match_vm(m, (known.get(n) or {}).get("vm_id"), rows, s.default_node)
                     for n, m in self.machines.items() if isinstance(m, VM)}
        self.updates, self.scans = store.load_updates(), store.load_vulns()
        self.baseline = store.load_baseline()
        self._done: dict[str, dict[str, Any]] = {}

    def machine(self, name: str) -> dict[str, Any]:
        if name not in self._done:
            self._done[name] = self._machine(self.machines[name])
        return self._done[name]

    def _machine(self, m: Machine) -> dict[str, Any]:
        note, row = self.notes.get(m.name) or {}, self.rows.get(m.name)
        kind = "host" if isinstance(m, Host) else m.type
        power = None if isinstance(m, Host) or not self.live.ok or not row else str(row.get("status") or "unknown")
        out: dict[str, Any] = {"name": m.name, "kind": kind, "appliance": bool(m.appliance), "power": power,
                               "busy": self.busy.get(m.name), "run": None, "module": None, "step": None}
        state, reason, more = self._state(m, note, row, power)
        restart = None if state in ("new", "unmanaged") else self._restart(m, note, row)
        if state == "ready" and restart:
            state, reason = "restart", restart["reason"]
        return {**out, "state": state, "reason": reason, "next": NEXT.get(state), "restart": restart, **more}

    def _state(self, m: Machine, note: dict, row: dict | None, power: str | None) -> tuple[str, str, dict[str, Any]]:
        if isinstance(m, Host):
            if not self.store.host_connected(m):
                st = self.store.load_host_states().get(m.name) or {}
                failed = st.get("ok") is False and st.get("endpoint") == m.endpoint
                return ("no_access", str(st.get("error") or "the connection check failed")[:500], {}) if failed else \
                    ("new", "not connected yet: run its bootstrap package, then the connection check", {})
        else:
            if note.get("unmanaged"):
                return "unmanaged", "imported, Proxer does not touch it until you hand it over", {}
            if self.live.ok and not row and (m.vmid or note.get("vmid")) and not note.get("making"):
                return "new", "Proxmox has no machine with this ID", {}
            if m.vmid is None or note.get("exists") is False:
                return "new", "", self._failed_before(note)
        work = self.unfinished(m, note)
        lost = note.get("access")
        if lost and (power in (None, "running")) and not m.appliance:
            return "no_access", lost["error"], {"since": lost["at"]}
        if work:
            return "incomplete", work.pop("reason"), work
        if m.name in self.open:
            n = len(self.open[m.name]["changes"])
            return "changes", f"{n} {'change' if n == 1 else 'changes'} not rolled out", {"changes": n}
        return "ready", "", {}

    @staticmethod
    def _failed_before(note: dict) -> dict[str, Any]:
        work = note.get("work") or {}
        return {"run": work.get("run")} if work else {}

    def unfinished(self, m: Machine, note: dict) -> dict[str, Any] | None:
        """What the last run left undone on the machine, None when it did all of it (or is at it)."""
        work = note.get("work")
        if not work or (work["state"] == "running" and work.get("run") in self.active):
            return None
        if work.get("modules") is None and self.ended.get(work.get("run")) == "succeeded":
            return None  # made by a run that was to do the infrastructure only: its software is what is still open
        mine = [i for i, _, _ in self.store.selections(m, self.baseline)]
        left = [i for i in work.get("modules", mine) if i in mine]
        if not left and not (work.get("modules") is None and not isinstance(m, Host) and "infra" not in note):
            return None
        if work.get("checks"):
            asked = {(c["module"], c["status"]) for c in self.engine.service_state.view(m.name)["checks"]}
            if not any(mod in left and st != "ok" for mod, st in asked):
                return None  # the services answer by now
        what = f"{work['module']}" + (f", {work['step']}" if work.get("step") else "") if work.get("module") else ""
        why = {"running": "the run was interrupted" if work.get("modules") is not None
               else "its software was not set up yet", "cancelled": "the run was cancelled",
               "failed": f"{what} failed" if what else "the run failed"}[work["state"]]
        if work["state"] == "cancelled" and what:
            why += f" before {work['module']} was done"
        if first := (work.get("reason") or "").splitlines()[:1]:
            why += f": {first[0][:300]}"
        return {"reason": why, "run": work.get("run"), "module": work.get("module"), "step": work.get("step"),
                "modules": left, "since": work.get("at")}

    def _restart(self, m: Machine, note: dict, row: dict | None) -> dict[str, Any] | None:
        """Why the machine has to be restarted, as far as it has not been since. ``updates``: the part of it that comes
        from installed updates, None when only a change of the spec waits."""
        up = int(row.get("uptime") or 0) if row and row.get("status") == "running" else None
        since = time.time() - up if up is not None else None
        if isinstance(m, VM) and since is None:
            return None  # it is off, or nobody knows: it takes everything over when it starts
        spec = None
        due = note.get("reboot")
        if due and since is not None and since < due["at"]:
            words = sorted({_FIELDS.get(f, "network" if f.startswith("ipconfig") else f) for f in due["fields"]})
            spec = f"{', '.join(words)}: taken over with the next start"
        updates = self._restart_for_updates(m.name, since)
        if not (spec or updates):
            return None
        return {"reason": "; ".join(x for x in (spec, updates) if x), "updates": updates}

    def _restart_for_updates(self, name: str, since: float | None) -> str | None:
        """What the checks found since the machine started (``since``, None for a host: nobody knows it there)."""
        rep, scan = self.updates.get(name) or {}, self.scans.get(name) or {}
        looked, scanned = float(rep.get("checked") or 0), float(scan.get("checked") or 0)
        if (rep.get("summary") or {}).get("reboot") and (since is None or since < looked):
            by = rep.get("reboot_packages") or []
            return f"asked for by {', '.join(by[:4])}" + (f" and {len(by) - 4} more" if len(by) > 4 else "") if by \
                else "installed updates ask for it"
        # A kernel that waits is found by the scan as well. The newer look counts: a guest that restarted itself keeps
        # its uptime on Proxmox, and a scan that failed after it keeps the older result. A failed check says nothing.
        kernel = scan.get("kernel") or {}
        if kernel.get("reboot") and (rep.get("error") or scanned >= looked) and (since is None or since < scanned):
            return f"kernel {kernel.get('newest')} is installed, " \
                   f"{kernel.get('version') or kernel.get('running')} is still running"
        return None

    def app(self, app: App, told: dict[str, Any]) -> dict[str, Any]:
        """``told``: the app as GET /api/apps describes it (``problem``, ``modules``, ``running``, ``last_run``, and
        ``outdated``: whether an app-install would bring other versions)."""
        run = told.get("last_run") or {}
        going = run if run.get("status") in ("queued", "running") else None
        out = {"id": app.id, "machine": app.machine, "busy": going and {"run": run["id"], "action": run["action"]}}
        state, reason, more = self._app(app, told, run)
        return {**out, "state": state, "reason": reason, "next": NEXT.get(state), "run": None, **more}

    def _app(self, app: App, told: dict[str, Any], run: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        record = self.store.app_running(app.id) or {}
        ended = run.get("status") in ("failed", "cancelled")
        broke = ended and run.get("created", 0) >= float(record.get("installed") or 0)
        host = self.machine(app.machine) if app.machine in self.machines else None
        if not told["running"]:
            if ended or (record and not record.get("removed") and run.get("status") not in ("queued", "running")):
                word = "was cancelled" if run.get("status") == "cancelled" else "did not finish"
                return "incomplete", f"the installation {word}", {"run": run.get("id")}
            return "new", "", {}
        if host and host["state"] in ("no_access", "new"):
            return host["state"], f"{app.machine}: {host['reason']}" if host["reason"] else \
                f"{app.machine} is not on Proxmox", {}
        mine = set(told["modules"])
        work = self.unfinished(self.machines[app.machine], self.notes.get(app.machine) or {}) if host else None
        if work and mine & set(work["modules"]):
            return "incomplete", work["reason"], {"run": work["run"]}
        if broke:
            word = "removal" if run["action"] == "app-remove" else "installation"
            return "incomplete", f"the last {word} {'was cancelled' if run['status'] == 'cancelled' else 'failed'}", \
                {"run": run["id"]}
        changed = [c for c in (self.open.get(app.machine) or {}).get("changes", [])
                   if c.get("module") and (c["module"] in mine or base_id(c["module"]) in mine)]
        if told.get("outdated") or changed or told.get("switched_off"):
            return "changes", "", {}
        return "ready", "", {}

    def leftovers(self) -> list[dict[str, Any]]:
        """Machines with Proxer's tag that no spec stands for, as far as the note and Proxmox know them."""
        out = []
        for name, m in self.open.items():
            if m["kind"] == "removed":
                note = self.notes.get(name) or {}
                row = next((r for r in self.live.guests if r.get("vmid") == note.get("vmid")), None)
                if self.live.ok and row is None:
                    continue
                out.append({"name": name, "kind": "container" if (row or {}).get("type") == "lxc" else "vm",
                            "state": "leftover", "reason": "not in the spec any more", "next": "remove",
                            "vmid": note.get("vmid"), "power": (row or {}).get("status"), "busy": None, "run": None,
                            "module": None, "step": None, "appliance": False, "restart": None})
        return out

    def report(self) -> list[dict[str, Any]]:
        names = [n for n in self.machines if self.only is None or n in self.only]
        return [*(self.machine(n) for n in names), *self.leftovers()]
