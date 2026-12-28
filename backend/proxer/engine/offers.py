"""What of the things that are there already an app could use: a machine, a database server, a place for its data.
Works with what the last look at the machines (survey.py) found and with the NAS connections; asks nobody itself.

Every offer says whether it is possible (``ok``) and what speaks for or against it (``notes``), so a person or an
agent sees why something is missing instead of not seeing it."""
from __future__ import annotations

import ipaddress
from typing import Any

from ..models import App, DatabaseChoice, Host, Machine
from .appsets import DB_MODULES, AppSet, DatabaseNeed
from .survey import ENGINES

Survey = dict[str, dict]  # machine -> what survey() found


def database_problem(need: DatabaseNeed, db: dict[str, Any], apps: set[str]) -> str:
    """Why an app cannot use this server ("" when it can). ``apps``: ids of the apps on that machine."""
    if db.get("error"):
        return str(db["error"])
    if db["container"] and db["project"] in apps:
        return f"it belongs to the app '{db['project']}'"
    if why := need.misfit(db["engine"], db["version"], db["extensions"] if db["engine"] == "postgresql" else None):
        return why
    if db["container"]:
        if db["reach"] == "closed":
            return "its container publishes no port, so nothing outside its own network reaches it"
        if db["reach"] == "local":
            return "its container publishes the port on 127.0.0.1 only"
    return ""


def find_database(survey: Survey, choice: DatabaseChoice, need: DatabaseNeed) -> dict[str, Any] | None:
    """The server an app means with ``existing``, as the last look at that machine saw it."""
    found = [d for d in survey.get(choice.machine, {}).get("databases", [])
             if (d["container"] or "") == choice.container and choice.engine in (None, d["engine"])
             and choice.port in (None, d["port"])]
    return next((d for d in found if d["engine"] in need.engine), found[0] if found else None)


def database_notes(db: dict[str, Any], machine: str, app_machine: str) -> list[str]:
    """What using this server changes on it."""
    name = ENGINES[db["engine"]]
    out = [f"{name} on {machine} gets a database and a user for the app; its other databases are not touched"]
    if not db["container"] and db["reach"] == "local":
        who = "programs on this machine" if machine == app_machine else f"{app_machine}"
        out.append(f"{name} answers on {machine} itself only. It will listen on the network and restart once; the "
                   f"app's database is open to {who}, with its password")
    return out


def databases(need: DatabaseNeed, app_machine: str, machines: list[Machine], survey: Survey,
              apps: list[App]) -> list[dict[str, Any]]:
    """The choices for ``needs.database``, the suggested one first."""
    out = []
    first = need.choice()
    if "bundled" in need.options:
        out.append({"choice": {"use": "bundled"}, "label": f"{ENGINES[need.engine[0]]} in a container of the app",
                    "ok": True, "notes": ["Comes and goes with the app; nothing else uses it"]})
    if "existing" in need.options:
        for m in machines:
            here = {a.id for a in apps if a.machine == m.name}
            for db in survey.get(m.name, {}).get("databases", []):
                why = database_problem(need, db, here)
                where = f"{m.name}, container {db['container']}" if db["container"] else m.name
                choice = {"use": "existing", "machine": m.name, "engine": db["engine"], "port": db["port"]}
                out.append({"choice": choice | ({"container": db["container"]} if db["container"] else {}),
                            "label": f"{ENGINES[db['engine']]} {db['version']} on {where}".replace("  ", " "),
                            "ok": not why, "notes": [why] if why else database_notes(db, m.name, app_machine)})
    if "new" in need.options:
        for m in machines:
            if m.appliance:
                continue
            # MariaDB and MySQL use the same port and files, so one of them keeps the other away
            family = {DB_MODULES[d["engine"]] for d in survey.get(m.name, {}).get("databases", [])
                      if not d["container"]}
            engine = next((e for e in need.engine if DB_MODULES[e] not in family), None)
            if engine is None:
                continue
            notes = [f"Installs {ENGINES[engine]} from the module '{engine}'"]
            if m.name not in survey:
                notes.append("Proxer has not looked at this machine yet")
            out.append({"choice": {"use": "new", "machine": m.name, "engine": engine},
                        "label": f"New {ENGINES[engine]} on {m.name}", "ok": True, "notes": notes})
    use = first.use if first else "existing"
    return sorted(out, key=lambda o: (not o["ok"], o["choice"]["use"] != use,
                                      o["choice"].get("machine") not in (None, app_machine)))


def docker_note(found: dict[str, Any]) -> str:
    """What the module `docker` does to a Docker that is there already ("" when nothing)."""
    have = found.get("docker")
    if not have or have.get("official"):
        return ""
    return "Its Docker is not from Docker's own packages: the module 'docker' replaces it, and " \
           "its containers restart (one without a restart policy stays stopped)"


def places(aset: AppSet, machines: list[Machine], survey: Survey) -> list[dict[str, Any]]:
    """Machines for the app, the best first: one that runs it already (a new app can take that over), those
    that fit, then VMs before containers when it needs Docker."""
    own = {m.id for m in aset.modules if m.once and not m.shared}
    docker = any(m.id in ("docker", "compose-app", "container") for m in aset.modules)
    want = aset.machine
    # The set names the size of a new machine. On one of exactly that size a part is taken by the system and Docker.
    room = 0.75
    out = []
    for m in machines:
        if m.appliance:
            continue
        s = survey.get(m.name, {})
        kind = "host" if isinstance(m, Host) else "container" if m.is_container else "vm"
        have, notes, fits = s.get("docker"), [], True
        if not s.get("asked"):
            notes.append("Proxer has not looked at this machine yet")
        root = next((d for d in s.get("storage", []) if d["mount"] == "/"), None)
        free = have["free_gb"] if docker and have else root["free_gb"] if root else None
        if docker and s.get("asked") and not have:
            notes.append("Docker will be installed")
        if docker and (why := docker_note(s)):
            notes.append(why)
        have_own = sorted(own & {x.id for x in m.modules})
        runs = bool(own) and len(have_own) * 2 >= len(own)  # one small part of it does not make it the place
        if have_own:
            notes.insert(0, f"Has {', '.join(have_own)} already, the app can take that over")
        if want and not runs and free is not None and free < want.root_gb * room:
            fits = False
            notes.append(f"{free} GB free, the app should have {want.root_gb}")
        if want and not runs and s.get("memory_free_mb") is not None and s["memory_free_mb"] < want.memory_mb * room:
            fits = False
            notes.append(f"{s['memory_free_mb']} MB of memory free, the app should have {want.memory_mb}")
        if docker and kind == "container":
            notes.append("An LXC container: for Docker, Proxmox recommends a VM")
        out.append({"machine": m.name, "kind": kind, "docker": have["version"] if have else None, "free_gb": free,
                    "memory_free_mb": s.get("memory_free_mb"), "asked": s.get("asked"), "fits": fits,
                    "runs": runs, "notes": notes})
    return sorted(out, key=lambda p: (not p["runs"], not p["fits"], not p["asked"], docker and not p["docker"],
                                      docker and p["kind"] == "container", -(p["free_gb"] or 0), p["machine"]))


def storage(app_machine: str, address: str | None, survey: Survey,
            shares: list[dict[str, Any]], container: bool = False) -> list[dict[str, Any]]:
    """Answers for a question of type ``storage``. ``shares``: NFS shares of the NAS connections, each
    {connection, path, clients, readonly, enabled}. ``container``: an unprivileged one, which cannot mount them."""
    out: list[dict[str, Any]] = [{"value": "", "label": "A folder of the app on the machine's disk", "ok": True,
                                  "notes": ["/opt/stacks/<app>/<question>"]}]
    for s in survey.get(app_machine, {}).get("storage", []):
        if s["mount"] == "/":
            out[0]["notes"].append(f"{s['free_gb']} GB free")
            continue
        free = f", {s['free_gb']} GB free" if s["free_gb"] is not None else ""
        what = "Mounted share" if s["kind"] == "share" else "Disk"
        out.append({"value": s["mount"], "label": f"{what} {s['mount']}{free}", "ok": True,
                    "notes": [f"{s['source']}. Name a folder below it, for example {s['mount'].rstrip('/')}/app"]})
    for s in shares:
        notes, ok = [], True
        if container:
            ok = False
            notes.append("An LXC container cannot mount a share")
        elif not s["enabled"] or s["readonly"]:
            ok = False
            notes.append("The share is read-only" if s["enabled"] else "The share is switched off")
        elif not may_mount(address, s["clients"]):
            ok = False
            notes.append(f"The share is not open to {app_machine}: add the machine to it in the connection "
                         f"'{s['connection']}', then apply that")
        else:
            notes.append("The user the app runs as needs write access to it on the NAS")
        out.append({"value": f"nas:{s['connection']}:{s['path']}", "label": f"Share {s['path']} on {s['connection']}",
                    "ok": ok, "notes": notes})
    return sorted(out, key=lambda o: not o["ok"])


def may_mount(address: str | None, clients: list[str]) -> bool:
    """NFS: no list = everybody. A host name on the list cannot be judged here and counts as a no."""
    if not clients:
        return True
    for c in clients:
        try:
            if address and ipaddress.ip_address(address) in ipaddress.ip_network(c, strict=False):
                return True
        except ValueError:
            continue
    return False


def nas_shares(state: dict[str, dict]) -> list[dict[str, Any]]:
    """The NFS shares the last check of each NAS connection saw (``Store.load_integration_state``)."""
    out = []
    for conn, st in sorted(state.items()):
        for i in ((st or {}).get("nas") or {}).get("items") or []:
            if i.get("kind") == "nfs" and i.get("status") in ("ok", "foreign", "conflict", "update"):
                now = i.get("there") or i  # how it is on the NAS, not how it is wanted
                out.append({"connection": conn, "path": str(i.get("path") or i.get("key")),
                            "clients": [str(c) for c in now.get("clients") or []],
                            "readonly": bool(now.get("readonly")), "enabled": now.get("enabled", True) is not False})
    return out
