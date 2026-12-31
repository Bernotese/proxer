"""What the widgets of the dashboard say about Proxer: failed runs, drift, updates, backups, and so on.

Everything comes from results that are there already (runs, state files, the list of machines Proxmox gave last), so a
dashboard that asks every few seconds starts no check. Each kind answers with the same few fields:

    state     ok, busy, warn, bad, off or none (nothing known yet)
    label     what ``value`` counts, or how it is, without a name of anything
    value, of a number, and how many there are in all
    unit      behind the value: %, days
    checked   when it was found out
    bars      [{label, percent}]
    history   the service checks of the last 24 hours: [[start, ok, failed, unknown], ...]
    text, href, items: the names. They stay behind the login: ``open_part`` is all the lasting link shows
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Collection
from typing import Any

from .checks import CHECKS
from .energy import Energy
from .energy_api import load as load_energy
from .engine import certs
from .engine.service import Engine
from .jobs import DONE, Job
from .notifications import NOT_COMPARED
from .proxmox import ClusterView
from .store import Store

log = logging.getLogger(__name__)

DAY = 86400
SHOWN = 12  # items of one widget; ``value`` counts them all
OPEN = ("state", "label", "value", "of", "unit", "checked", "bars", "history")
ORDER = {"bad": 0, "warn": 1, "busy": 2, "none": 3, "off": 4, "ok": 5}
FULL, TIGHT = 95, 85  # percent of memory or storage


def open_part(data: dict[str, Any]) -> dict[str, Any]:
    """What a widget says without a login: numbers and lamps. Fields are named, so a new one stays inside."""
    return {k: data[k] for k in OPEN if k in data}


def _s(count: int, one: str, many: str = "") -> str:
    return one if count == 1 else many or one + "s"


def _percent(used: Any, total: Any) -> int | None:
    try:
        return round(100 * float(used) / float(total)) if total else None
    except (TypeError, ValueError):
        return None


def failed_runs(runs: list[Job], now: float) -> list[Job]:
    """Failed in the last 24 hours, and no later run of the same thing succeeded (failedRuns() in dashboardUtils.ts)."""
    latest: dict[tuple, Job] = {}
    for j in runs:
        if j.status not in ("failed", "succeeded"):
            continue
        key, at = (j.action, j.job_def, j.target), j.finished or j.created
        if key not in latest or at > (latest[key].finished or latest[key].created):
            latest[key] = j
    return sorted((j for j in latest.values() if j.status == "failed" and now - (j.finished or j.created) <= DAY),
                  key=lambda j: -(j.finished or j.created))


class Widgets:
    """``checks``: the rows of GET /api/checks. ``machines``: the machines of the map with their state."""

    def __init__(self, store: Store, engine: Engine, live: ClusterView, runs: list[Job],
                 checks: Callable[[], list[dict[str, Any]]], machines: list[dict[str, Any]],
                 states: Callable[[], list[dict[str, Any]]], energy: Energy):
        self.store, self.engine, self.live, self.runs = store, engine, live, runs
        self._checks, self._machines, self._states = checks, machines, states
        self.energy = energy
        self._rows: dict[str, dict[str, Any]] | None = None
        self.names = {m.name for m in store.list_machines()}
        self.now = time.time()

    def report(self, kinds: Collection[str]) -> dict[str, dict[str, Any]]:
        out = {}
        for kind in kinds:
            if (make := getattr(self, "_w_" + kind, None)) is None:
                continue  # the clock and the notes need nothing from here
            try:
                data = make()
            except Exception as e:  # one file that does not load must not take the dashboard away
                log.warning("the widget %s could not be worked out: %s", kind, type(e).__name__, exc_info=True)
                data = {"state": "none", "label": "not known"}
            if "items" in data:
                data["items"] = data["items"][:SHOWN]
            out[kind] = {k: v for k, v in data.items() if v is not None}
        return out

    @property
    def rows(self) -> dict[str, dict[str, Any]]:
        if self._rows is None:
            self._rows = {r["id"]: r for r in self._checks()}
        return self._rows

    def _check(self, ident: str) -> dict[str, Any]:
        """The state, the words and the time a check left behind."""
        row = self.rows[ident]
        result = row["result"] or {}
        return {"state": result.get("state", "none"), "text": result.get("text"), "href": row["href"],
                "checked": (row["last"] or {}).get("at")}

    # --- one per kind --------------------------------------------------------------------------------------
    def _w_attention(self) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        if not self.live.ok:
            items.append({"text": "Proxmox does not answer", "state": "bad", "href": "#/settings/proxmox"})
        told = set()
        for m in self._states():
            if m["state"] in ("incomplete", "no_access") and not m["busy"]:
                told.add(m.get("run"))
                items.append({"text": f"{m['name']} is incomplete" if m["state"] == "incomplete" else
                              f"No access to {m['name']}", "state": "bad", "sub": m["reason"] or None,
                              "href": f"#/{'hosts' if m['kind'] == 'host' else 'vms'}/{m['name']}"})
        covered = {a for ident, c in CHECKS.items() for a in c.actions if self.rows[ident]["result"]}
        items += [{"run": self._titled(j), "state": "bad", "href": f"#/jobs/{j.id}"}
                  for j in failed_runs(self.runs, self.now) if j.id not in told and j.action not in covered]
        for row in self.rows.values():
            if row["result"] and row["result"]["state"] != "ok":
                items.append({"text": row["title"], "sub": row["result"]["text"], "state": row["result"]["state"],
                              "href": row["href"]})
        items.sort(key=lambda i: ORDER[i["state"]])
        n = len(items)
        return {"state": items[0]["state"] if items else "ok", "value": n, "items": items, "href": "#/",
                "label": f"{_s(n, 'thing')} to look at" if n else "Everything is as it should be"}

    @staticmethod
    def _titled(j: Job) -> dict[str, Any]:
        """What the UI needs to name a run (runTitle() in runWords.ts)."""
        return {"action": j.action, "target": j.target, "job_def": j.job_def, "options": j.options}

    def _w_runs(self) -> dict[str, Any]:
        failed = failed_runs(self.runs, self.now)
        going = [j for j in self.runs if j.status in ("queued", "running")]
        bad = {j.id for j in failed}
        ended = sorted((j for j in self.runs if j.status in DONE and j.id not in bad),
                       key=lambda j: -(j.finished or j.created))
        lamps = {"succeeded": "ok", "failed": "none", "cancelled": "off", "running": "busy", "queued": "busy"}
        items = [{"run": self._titled(j), "state": "bad" if j.id in bad else lamps.get(j.status, "none"),
                  "at": j.finished or j.created, "href": f"#/jobs/{j.id}"} for j in (*failed, *going, *ended)[:SHOWN]]
        n = len(failed)
        return {"state": "bad" if n else "busy" if going else "ok", "value": n, "items": items,
                "label": f"failed {_s(n, 'run')}" + (f", {len(going)} going" if going else ""),
                "href": "#/runs/failed" if n else "#/runs"}

    def _w_drift(self) -> dict[str, Any]:
        base, d = self._check("drift"), self.store.load_drift()
        per: dict[str, int] = {}
        for i in d.get("items") or []:
            if i.get("kind") not in NOT_COMPARED:
                per[str(i.get("vm"))] = per.get(str(i.get("vm")), 0) + 1
        n = sum(per.values())
        unsure = base["state"] in ("bad", "warn") and not n
        return {**base, "value": None if base["state"] == "none" or unsure else n,
                "label": "not checked yet" if base["state"] == "none" else "could not be compared" if unsure else
                _s(n, "difference") if n else "No drift",
                "items": [{"text": k, "state": "warn", "count": v, "href": f"#/rollout/~drift/{k}"}
                          for k, v in sorted(per.items(), key=lambda x: (-x[1], x[0]))]}

    def _w_changes(self) -> dict[str, Any]:
        rows = self.engine.open.report(None)["machines"]
        n = sum(len(m["changes"]) or 1 for m in rows)
        return {"state": "warn" if n else "ok", "value": n, "href": "#/rollout",
                "label": f"{_s(n, 'change')} to roll out" if n else "Everything is rolled out",
                "items": [{"text": m["name"], "state": "warn", "count": len(m["changes"]) or 1, "href": "#/rollout"}
                          for m in rows]}

    def _w_updates(self) -> dict[str, Any]:
        base, items, n, security = self._check("updates"), [], 0, 0
        for name, rep in sorted(self.store.load_updates().items()):
            s = rep.get("summary") or {}
            count = sum(s.get(k) or 0 for k in ("packages", "images_outdated", "images_newer"))
            if name in self.names and count and not rep.get("error"):
                n, security = n + count, security + (s.get("security") or 0)
                items.append({"text": name, "state": "bad" if s.get("security") else "warn", "count": count,
                              "href": "#/updates"})
        items.sort(key=lambda i: (ORDER[i["state"]], -i["count"]))
        never = base["state"] == "none"
        return {**base, "state": "bad" if security else base["state"], "value": None if never else n, "items": items,
                "label": "not checked yet" if never else _s(n, "update") if n else "No updates"}

    def _w_backups(self) -> dict[str, Any]:
        base, test = self._check("backups"), self._check("restore-tests")
        label = {"ok": "Backed up", "none": "No backup yet"}.get(base["state"], "The last backup failed")
        items = [{"text": title, "sub": c["text"] or "not done yet", "state": c["state"], "at": c["checked"],
                  "href": c["href"]} for title, c in (("Last backup", base), ("Restore test", test))]
        worst = test["state"] if test["state"] in ("bad", "warn") and base["state"] == "ok" else base["state"]
        return {**base, "state": worst, "items": items,
                "label": "The restore test failed" if worst != base["state"] and worst == "bad" else label}

    def _w_certificates(self) -> dict[str, Any]:
        state = self.store.load_certificate_state()
        rows = [(c, certs.status(c, state.get(c.id) or {}, self.now)) for c in self.store.list_certificates()
                if c.enabled]
        lamp = {"valid": "ok", "expiring": "warn", "never": "warn"}
        items = [{"text": c.id, "state": lamp.get(s["state"], "bad"), "days": s["days_left"],
                  "href": f"#/certificates/{c.id}"} for c, s in rows]
        items.sort(key=lambda i: (ORDER[i["state"]], i["days"] if i["days"] is not None else -1))
        left = [i["days"] for i in items if i["days"] is not None]
        if not items:
            return {"state": "none", "label": "No certificates", "href": "#/certificates"}
        return {"state": items[0]["state"], "value": max(min(left), 0) if left else None, "items": items,
                "unit": _s(max(min(left), 0), "day") if left else None,
                "label": "until the next one expires" if left else "not issued yet", "href": "#/certificates"}

    def _w_services(self) -> dict[str, Any]:
        base, merged, down, states = self._check("services"), {}, [], []
        for name in sorted(self.names):
            for c in self.engine.service_state.view(name, history=True)["checks"]:
                states.append(c["status"])
                if c["status"] == "failed":
                    down.append({"text": c["name"], "sub": name, "state": "bad", "at": c["since"], "href": "#/"})
                for start, ok, bad, unknown, _ in c["history"]:
                    s = merged.setdefault(start, [start, 0, 0, 0])
                    s[1], s[2], s[3] = s[1] + ok, s[2] + bad, s[3] + unknown
        if not states:
            return {"state": "none", "label": "No service checks", "href": base["href"]}
        ok = states.count("ok")
        return {**base, "value": ok, "of": len(states), "label": f"{_s(len(states), 'service')} "
                f"{'answers' if len(states) == 1 else 'answer'}", "items": down,
                "history": [merged[k] for k in sorted(merged)]}

    def _w_machines(self) -> dict[str, Any]:
        if not self._machines:
            return {"state": "none", "label": "No machines", "href": "#/machines"}
        items = [{"text": m["name"], "state": m["state"]["state"], "sub": m["state"]["text"],
                  "href": f"#/{'hosts' if m['type'] == 'host' else 'vms'}/{m['name']}"} for m in self._machines]
        items.sort(key=lambda i: (ORDER[i["state"]], i["text"]))
        worst = items[0]["state"] if items[0]["state"] in ("bad", "warn") else "ok"
        if not self.live.ok:
            return {"state": "bad", "label": "Proxmox does not answer", "items": items, "href": "#/machines"}
        guests = [m for m in self._machines if m["type"] != "host"]
        run = sum(1 for m in guests if m["state"]["text"].startswith("running"))  # the words of labmap.States.vm()
        return {"state": worst, "value": run, "of": len(guests), "items": items, "href": "#/machines",
                "label": f"{_s(len(guests), 'machine')} running"}

    def _w_nodes(self) -> dict[str, Any]:
        nodes = [r for r in self.live.usage if r.get("type") == "node"]
        if not self.live.ok or not nodes:
            return {"state": "none" if self.live.ok else "bad", "href": "#/storage",
                    "label": "not known" if self.live.ok else "Proxmox does not answer"}
        up = [r for r in nodes if r.get("status") == "online"]

        def share(key: str) -> int | None:
            return _percent(sum(r.get(key) or 0 for r in up), sum(r.get("max" + key) or 0 for r in up))

        cores = sum(r.get("maxcpu") or 0 for r in up)
        cpu = _percent(sum((r.get("cpu") or 0) * (r.get("maxcpu") or 0) for r in up), cores)
        # a storage every node sees is listed once for each of them
        stores = {r.get("storage") if r.get("shared") else (r.get("node"), r.get("storage")): r
                  for r in self.live.usage if r.get("type") == "storage" and r.get("maxdisk")}
        disk = _percent(sum(r.get("disk") or 0 for r in stores.values()), sum(r["maxdisk"] for r in stores.values()))
        bars = [{"label": n, "percent": min(p, 100)} for n, p in
                (("CPU", cpu), ("Memory", share("mem")), ("Storage", disk)) if p is not None]
        top = max((b["percent"] for b in bars if b["label"] != "CPU"), default=0)
        away = len(nodes) - len(up)
        items = [{"text": str(r.get("node")), "state": "ok" if r in up else "bad",
                  "percent": _percent(r.get("mem"), r.get("maxmem")), "sub": "memory" if r in up else "offline",
                  "href": "#/storage"} for r in sorted(nodes, key=lambda r: str(r.get("node")))]
        return {"state": "bad" if away or top >= FULL else "warn" if top >= TIGHT else "ok", "bars": bars,
                "items": items, "href": "#/storage",
                "label": f"{away} of {len(nodes)} nodes offline" if away else f"{_s(len(nodes), 'Node')} online"}

    def _w_space(self) -> dict[str, Any]:
        base, data, items = self._check("space"), self.engine.space_state.load(), []
        rows = [(n, r) for n, r in data["machines"].items() if n in self.names]
        rows += [("Proxmox", data["storages"])] if data["storages"] else []
        for name, r in rows:
            items += [{"text": f"{name} {d['name']}", "state": "warn" if d.get("low") else "ok",
                       "percent": d["percent"], "href": base["href"]}
                      for d in r["disks"] if d.get("percent") is not None]
        if not items:
            return {**base, "label": "not checked yet"}
        items.sort(key=lambda i: -i["percent"])
        return {**base, "value": round(items[0]["percent"]), "unit": "%", "label": "on the fullest disk",
                "items": items}

    def _w_checks(self) -> dict[str, Any]:
        items = [{"text": r["title"], "state": (r["result"] or {}).get("state", "none"),
                  "sub": (r["result"] or {}).get("text") or "nothing found out yet", "at": (r["last"] or {}).get("at"),
                  "href": r["href"]} for r in self.rows.values() if r["on"] or r["result"]]
        known = [i for i in items if i["state"] != "none"]
        fine = sum(1 for i in known if i["state"] == "ok")
        items.sort(key=lambda i: ORDER[i["state"]])
        return {"state": items[0]["state"] if known else "none", "value": fine, "of": len(known), "items": items,
                "label": f"{_s(len(known), 'check')} passed" if known else "No check has run yet", "href": "#/checks"}

    def _w_energy(self) -> dict[str, Any]:
        conf, error = load_energy(self.store)
        if error or not conf.meters:
            return {"state": "bad" if error else "none", "href": "#/energy",
                    "label": "energy.yaml does not load" if error else "No plug is assigned yet"}
        r = self.energy.latest(conf)
        if r is None:
            return {"state": "none", "label": "is being read", "href": "#/energy"}
        total, month, n = r["total"], r["total"]["month"], len(r["meters"])
        parts = [] if month["kwh"] is None else [
            f"{month['kwh']:.1f} kWh" if month["cost"] is None else f"{month['cost']:.2f} {conf.currency}"]
        some = 0 < total["measured"] < n
        words = [f"{total['measured']} of {n} devices" if some else "now" if total["measured"] else
                 "The power now is not known", *(f"{p} this month" for p in parts)]
        away = any(c["error"] for c in r["connections"])
        return {"state": "bad" if away else "warn" if total["measured"] < n and any(m["problem"] for m in r["meters"])
                else "ok", "value": None if total["watts"] is None else round(total["watts"]),
                "unit": None if total["watts"] is None else "W", "label": ", ".join(words), "checked": r["checked"],
                "href": "#/energy", "items": sorted((
                    {"text": m["name"], "state": "ok" if m["watts"] is not None else "none",
                     "sub": f"{round(m['watts'])} W" if m["watts"] is not None else "not known", "href": "#/energy"}
                    for m in r["meters"]), key=lambda i: i["text"].lower())}
