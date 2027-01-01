"""What the model sees of the homelab: the inventory in front of every question, and the answers of the reading tools,
in the shapes it was trained with. What the page shows next to the answer (``Shown``) is made from the same data here,
so a number in a table never went through the model.

Everything comes from Proxer's API, asked as the person who is logged in: a machine they may not see is not there.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlsplit

from . import hubsearch, manual

log = logging.getLogger(__name__)
ROWS = 30  # of a list the model gets; the page shows more
LARGEST_MEMORY = 128  # GB, while no node says what it has
# Modules that are a service somebody asks for, not a setting of a machine
SERVICES = {"AI", "Backup", "Containers", "Databases", "Development", "Monitoring", "Network", "Storage", "Web"}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _reason(data: Any) -> str:
    detail = data.get("detail") if isinstance(data, dict) else None
    if isinstance(detail, list):  # a field that does not fit: what FastAPI says about it
        return "; ".join(f"{'.'.join(str(x) for x in d.get('loc', [])[1:])}: {d.get('msg', '')}".strip(": ")
                         for d in detail if isinstance(d, dict))
    return str(detail or "it did not work")


class Api:
    """Proxer's own API, as the person who asked."""

    def __init__(self, call: Callable[[str, str, dict | None, Any], Awaitable[tuple[int, Any]]]):
        self._call = call

    async def send(self, method: str, path: str, body: Any = None, **query: Any) -> Any:
        status, data = await self._call(method, path, query or None, body)
        if status >= 400:
            raise ApiError(status, _reason(data))
        return data

    async def get(self, path: str, **query: Any) -> Any:
        return await self.send("GET", path, **query)

    async def maybe(self, path: str, **query: Any) -> Any:
        """For what an answer can do without: {} when it cannot be read."""
        try:
            return await self.get(path, **query)
        except ApiError as e:
            log.debug("chat: %s: %d", path, e.status)
            return {}


def table(title: str, columns: list[str], rows: list[list[Any]], href: str = "", note: str = "") -> dict[str, Any]:
    """Something the page shows under an answer. A cell is a text, a number, None, or {text, href}."""
    return {"title": title, "columns": columns, "rows": rows, "href": href, "note": note}


def link(text: str, href: str) -> dict[str, str]:
    return {"text": text, "href": href}


def machine_href(name: str, kind: str) -> str:
    return f"#/{'hosts' if kind == 'host' else 'vms'}/{quote(name)}"


def gb(mb: float) -> float | int:
    v = round(mb / 1024, 1)
    return int(v) if v == int(v) else v


def when(t: float | None) -> str | None:
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") if t else None


class View:
    def __init__(self, machines: list[dict[str, Any]], nodes: list[str], *, devices: list[str] | None = None,
                 services: list[tuple[str, str]] | None = None, problems: list[dict] | None = None,
                 updates: list[dict] | None = None, largest_memory: int = LARGEST_MEMORY):
        self.machines, self.nodes = machines, nodes
        self.by = {m["name"]: m for m in machines}
        self.devices = devices or []
        self.services = services or []  # (id, name) of what the hub offers as a service
        self.problems, self.updates = problems or [], updates or []
        self.largest_memory = largest_memory
        self.currency = "EUR"  # of the energy costs, once they were read


def service_name(name: str) -> str:
    return re.sub(r"\s*\(.*\)$", "", name)


async def look(api: Api) -> tuple[View, list[dict[str, Any]]]:
    """The homelab as it is now, and what the hub offers."""
    runs, status, nodes, specs, energy, hub = await asyncio.gather(
        api.get("/api/what-runs"), api.maybe("/api/status"), api.maybe("/api/nodes"), api.get("/api/vms"),
        api.maybe("/api/energy"), api.maybe("/api/hub"))
    settings = await api.maybe("/api/settings")
    live, spec = status.get("vms") or {}, {v["vm"]["name"]: v["vm"] for v in specs}
    default = settings.get("default_node") or "pve"
    machines = []
    for r in runs["machines"]:
        now, vm = live.get(r["name"]) or {}, spec.get(r["name"]) or {}
        apps = [a["id"] for a in r["apps"] if a.get("part") != "database"]
        sets = {m["id"].partition("@")[2] for m in r["modules"]}
        apps += [m["id"].partition("@")[0] if "@" not in m["id"] else m["id"].partition("@")[2] for m in r["modules"]
                 if (m.get("by") or {}).get("kind") in ("machine", "job")
                 and not m["id"].startswith("proxer-") and m["id"] not in apps and m["id"] not in sets]
        machines.append({
            "name": r["name"], "type": r["kind"], "node": now.get("node") or vm.get("node") or (
                "-" if r["kind"] == "host" else default),
            "ip": r["address"] or next(iter(now.get("ipv4") or []), None) or "no address",
            # a physical host is not asked here; a machine nobody could ask about is as the spec wants it
            "on": now["status"] == "running" if now.get("status") else bool(r.get("started", True)),
            "apps": list(dict.fromkeys(apps))})
    there = [n["node"] for n in nodes.get("nodes") or []]
    memory = [int(n["maxmem"] / 2**30) for n in nodes.get("nodes") or [] if n.get("maxmem")]
    offers = hubsearch.entries(hub)
    return View(machines, sorted(there) or sorted({m["node"] for m in machines if m["type"] != "host"}) or [default],
                devices=[m["name"] for m in energy.get("meters") or []],
                services=[(e["id"], service_name(e["name"])) for e in offers
                          if e["kind"] == "app" or e["kind"] == "module" and e["category"] in SERVICES],
                largest_memory=max(memory, default=LARGEST_MEMORY)), offers


class Reader:
    """The reading tools. ``call`` answers the model; what the page shows is collected in ``shown``."""

    def __init__(self, api: Api, view: View, offers: list[dict[str, Any]]):
        self.api, self.view, self.offers = api, view, offers
        self.shown: dict[str, dict[str, Any]] = {}
        self.docs: list[dict[str, str]] = []  # the sections of the user guide that were found

    async def call(self, name: str, args: dict[str, Any]) -> Any:
        tool = getattr(self, f"_{name}", None)
        if tool is None:
            return {"error": "unknown tool"}
        who = args.get("name")
        if who is not None and who not in self.view.by:
            return {"error": "no such machine"}
        try:
            return await tool(args)
        except ApiError as e:
            return {"error": str(e)[:200]}

    def _show(self, key: str, *args: Any, **kw: Any) -> None:
        self.shown[key] = table(*args, **kw)

    def _machine(self, name: str | None) -> Any:
        m = self.view.by.get(name or "")
        return link(m["name"], machine_href(m["name"], m["type"])) if m else name

    async def _get_machine(self, a: dict) -> Any:
        m = self.view.by.get(a.get("name") or "")
        if m is None:
            return {"error": "no such machine"}
        backups = await self.api.maybe("/api/backups")
        last = next((b["last"] for b in backups.get("machines") or [] if b["name"] == m["name"]), None)
        out = {"name": m["name"], "type": m["type"], "node": m["node"], "ip": m["ip"]}
        if m["type"] != "host":
            vm = (await self.api.get(f"/api/vms/{quote(m['name'])}"))["vm"]
            out |= {"cores": vm["cores"], "memory_gb": gb(vm["memory_mb"]), "disk_gb": vm["disk"]["size_gb"]}
            if more := [d["size_gb"] for d in vm.get("disks") or []]:
                out["more_disks_gb"] = more
        out |= {"apps": m["apps"], "state": "on" if m["on"] else "off",
                "last_backup": when((last or {}).get("time")) or "never"}
        labels = {"type": "Type", "node": "Node", "ip": "Address", "cores": "Cores", "memory_gb": "Memory (GB)",
                  "disk_gb": "Disk (GB)", "more_disks_gb": "More disks (GB)", "apps": "Software", "state": "State",
                  "last_backup": "Last backup"}
        self._show(f"machine {m['name']}", m["name"], [], [
            [labels[k], ", ".join(map(str, v)) if isinstance(v, list) else v] for k, v in out.items() if k in labels],
            href=machine_href(m["name"], m["type"]))
        return out

    async def _list_backups(self, a: dict) -> Any:
        report = await self.api.get("/api/backups")
        mine = next((b for b in report["machines"] if b["name"] == a.get("name")), None)
        rows = [{"time": when(b["time"]), "size_gb": round((b.get("size") or 0) / 2**30, 1)}
                for b in (mine or {}).get("backups") or []]
        if report.get("error"):
            return {"error": "Proxmox could not be asked for the backups"}
        self._show(f"backups {a.get('name')}", f"Backups of {a.get('name')}", ["Time", "Size (GB)"],
                   [[r["time"], r["size_gb"]] for r in rows[:20]], href="#/backups", note="" if rows else "None.")
        return rows[:10]

    async def _get_updates(self, a: dict) -> Any:
        report = await self.api.get("/api/updates")
        all_rows = [{"name": n, "packages": v["summary"]["packages"], "security": v["summary"]["security"]}
                    for n, v in sorted((report.get("vms") or {}).items())
                    if n in self.view.by and v.get("ok") and v["summary"]["packages"]]
        self.view.updates = all_rows
        rows = [r for r in all_rows if a.get("name") in (None, r["name"])]
        asked = [a["name"]] if a.get("name") else [m["name"] for m in self.view.machines]
        unread = [n for n in asked if not (report.get("vms") or {}).get(n, {}).get("ok")]
        self._show("updates", "Open updates", ["Machine", "Packages", "Security"],
                   [[self._machine(r["name"]), r["packages"], r["security"]] for r in rows], href="#/updates",
                   note=" ".join(x for x in ("" if rows else "None known.",
                                             f"Not checked: {', '.join(unread)}." if unread else "") if x))
        return rows[:ROWS]

    async def _get_problems(self, a: dict) -> Any:
        report = await self.api.get("/api/summary", language="en")
        facts = [f for f in report["facts"] if f["level"] in ("bad", "soon") and f["kind"] != "update"]
        gap = next((f["text"] for f in report["facts"] if f["kind"] == "unchecked"), "")
        self.view.problems = rows = [{"machine": f["machine"], "problem": f["text"]} for f in facts]
        self._show("problems", "Current problems", ["Problem", "Urgency"],
                   [[link(f["text"], f["href"]), "urgent" if f["level"] == "bad" else "soon"] for f in facts],
                   href="#/", note=" ".join(x for x in ("" if rows else "None known.", gap) if x))
        return rows[:ROWS] + ([{"machine": None, "problem": gap}] if gap else [])

    async def proxy_hosts(self) -> list[dict[str, Any]]:
        return [{"domain": d, "machine": n, "port": int(p["target"].rpartition(":")[2])}
                for n, entries in await self._proxied() for p in entries for d in p["domains"]]

    async def _proxied(self) -> list[tuple[str, list[dict]]]:
        runs = await self.api.get("/api/what-runs")
        return [*((r["name"], r["proxy"]) for r in runs["machines"]),
                *((p["target"].rpartition(":")[0], [p]) for p in runs["elsewhere"]["proxy"])]

    async def _list_proxy_hosts(self, a: dict) -> Any:
        rows = await self.proxy_hosts()
        self._show("proxy", "Proxy hosts", ["Domain", "Leads to", "Port"],
                   [[r["domain"], self._machine(r["machine"]), r["port"]] for r in rows], href="#/proxy",
                   note="" if rows else "None.")
        return rows[:ROWS]

    async def _get_energy(self, a: dict) -> Any:
        report = await self.api.get("/api/energy")
        period, meters = a.get("period") or "now", report["meters"]
        self.view.currency = report["currency"]
        if not meters:
            return {"error": "no smart plug is set up, so nothing is measured"}
        if period == "now":
            self._show("energy", "Power now", ["Device", "Watts"], [[m["name"], m["watts"]] for m in meters],
                       href="#/energy")
            return {m["name"]: {"watt": m["watts"]} for m in meters}
        key, name = ("today", "today") if period == "day" else ("month", "this month")
        self._show("energy", f"Energy {name}", ["Device", "kWh", report["currency"]], [
            [m["name"], m[key]["kwh"], m[key]["cost"]] for m in meters], href="#/energy",
            note="" if report["price"] is not None else "No price is set, so there are no costs.")
        return {m["name"]: {"kwh": None if m[key]["kwh"] is None else round(m[key]["kwh"], 1),
                            "eur": None if m[key]["cost"] is None else round(m[key]["cost"], 2)} for m in meters}

    async def _list_energy_measures(self, a: dict) -> Any:
        return []  # Proxer finds none yet

    async def _get_jobs(self, a: dict) -> Any:
        jobs = [j for j in await self.api.get("/api/jobs") if j["status"] in ("succeeded", "failed")]
        if a.get("only_failed"):
            jobs = [j for j in jobs if j["status"] == "failed"]
        rows = []
        for j in jobs[:8]:
            row = {"id": j["id"], "action": j["action"], "machine": j["target"] or "all", "status": j["status"]}
            if j["status"] == "failed":
                row["reason"] = await self._why(j["id"])
            rows.append(row)
        self._show("jobs", "Last failed runs" if a.get("only_failed") else "Last runs",
                   ["Run", "Target", "Result", "When"],
                   [[link(r["action"], f"#/jobs/{r['id']}"), self._machine(r["machine"]),
                     r.get("reason") or r["status"], when(j["finished"])] for r, j in zip(rows, jobs, strict=False)],
                   href="#/jobs", note="" if rows else "None.")
        return rows

    async def _why(self, run: str) -> str:
        """The first line of a run's log that says what failed. The log is masked already."""
        log_ = (await self.api.maybe(f"/api/jobs/{run}")).get("log") or []
        lines = [str(x.get("text") if isinstance(x, dict) else x) for x in log_]
        return next((ln.strip().lstrip("✘ ")[:160] for ln in lines if "✘" in ln), "not known, see the run")

    async def questions(self, entry: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """What an app or a module asks: key -> {label, type, default, required, options}."""
        if entry["kind"] == "image":
            return {}
        where = ("app-sets", "ask") if entry["kind"] == "app" else ("modules", "inputs")
        for path in (f"/api/{where[0]}/{entry['id']}", f"/api/hub/{where[0]}/{entry['id']}"):
            data = await self.api.maybe(path)
            asks = data.get(where[1])
            if asks is None:  # the routes wrap it under different names
                asks = next((v[where[1]] for v in data.values() if isinstance(v, dict) and where[1] in v), None)
            if isinstance(asks, dict):
                return asks
        return {}

    async def _search_hub(self, a: dict) -> Any:
        hits = hubsearch.search(self.offers, str(a.get("query") or ""))
        self._show("hub", "From the hub", ["Name", "Kind", "What it is"],
                   [[link(e["name"], "#/apps/new" if e["kind"] == "app" else "#/images" if e["kind"] == "image"
                          else "#/modules"), e["kind"], e["about"]] for e in hits],
                   note="" if hits else "Nothing that fits.")
        asks = await asyncio.gather(*(self.questions(e) for e in hits))
        return [{**{k: e[k] for k in ("id", "kind", "name", "about")}, "questions": {
            k: str(q.get("label") or k) for k, q in list(ask.items())[:8]}} for e, ask in zip(hits, asks, strict=True)]

    async def _search_docs(self, a: dict) -> Any:
        found = await asyncio.to_thread(manual.search, str(a.get("query") or ""))
        self.docs += [s for s in found if s not in self.docs]
        return found


def port_of(url: str | None) -> int | None:
    """The port in a web address such as http://{address}:8123, None when it names none."""
    try:
        return urlsplit((url or "").replace("{address}", "192.0.2.1")).port
    except ValueError:
        return None
