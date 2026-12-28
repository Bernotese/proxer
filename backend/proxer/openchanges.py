"""What is saved in the workspace but not rolled out yet, without asking Proxmox or a guest.

The bar at the top of every page reads this, so it must be cheap: the spec as it is now is compared with a note of
what was rolled out last, kept per machine in ``.proxer/rolled-out.json``. The note is a cache like
``outputs.json``, not a second truth: losing it loses nothing but the bar's memory. It is written

* after an apply, for the machines the run finished, and after a configure, for the modules it finished;
* by every live plan and every guest check that finds nothing to change: then the spec *is* rolled out, whoever
  did it (a value adopted from Proxmox, a change made by hand on both sides, a note that was lost).

Beside it stands what a run left behind on a machine, for the one state every page shows (states.py): ``work`` (which
modules did not run to their end, and why), ``owed`` (handlers that still have to run), ``access`` (could Proxer log in
the last time), ``reboot`` (a change that waits for a restart) and ``making`` (a clone that has no tag of Proxer yet).

A run on one machine therefore settles that machine only. No secret goes into the note, only the version numbers of
the secrets a module uses, so that a new value counts as a change too.

Not covered: what other runs roll out (DNS records, proxy hosts, shares, certificates, images).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable, Collection, Iterable
from pathlib import Path
from typing import Any

from .engine.appsets import APP_SECRETS
from .engine.modules import Module, ModuleMap, RunResult
from .engine.vms import Plan, VMPlan, desired_state, nic_index, spec_field
from .grants import names_in_inputs, version_of
from .models import VM, Host, Machine, Settings
from .store import BASELINE_SECRETS, INPUTS_PREFIX, Store, input_secret_name

log = logging.getLogger(__name__)
FILE = "rolled-out.json"
REASON = 500  # characters of a reason that are kept
# Fields whose old and new value the bar may show: short, and never a key or a free text.
SHOWN = {"cores", "memory", "disk_gb", "image", "node", "storage", "started", "onboot", "swap", "nesting"}


def _note_infra(e: dict[str, Any], want: dict[str, Any]) -> None:
    """A note from before 0.26 has the login user among the fields; it stays known (login_fixed)."""
    if old := (e.get("infra") or {}).get("ciuser"):
        e.setdefault("login", old)
    e["infra"] = want


def infra_of(vm: VM, s: Settings, key: str | None) -> dict[str, Any]:
    """Everything of a machine that an apply brings to Proxmox, in the words of the plan."""
    out = {**desired_state(vm, s, key), "node": vm.node or s.default_node}
    if not vm.imported:
        out["image"] = vm.image
        if vm.disk.storage:
            out["storage"] = vm.disk.storage
    return json.loads(json.dumps(out))


class OpenChanges:
    def __init__(self, store: Store, proxer_key: Callable[[], str | None]):
        self.store, self.proxer_key = store, proxer_key
        self._lock = threading.RLock()
        self._modules: tuple[tuple, ModuleMap, dict[str, str]] | None = None

    # --- the note -------------------------------------------------------------------------------
    def _load(self) -> dict[str, dict]:
        """{machine: {vmid, exists, unmanaged, infra: {...}, guest: {module key: {...}}}}. Without a file (an update
        from an older version) the modules of every machine that exists count as rolled out: nobody can tell."""
        file = self.store.state_dir / FILE
        if file.exists():
            data: dict[str, dict] = self.store._json(FILE, {})  # type: ignore[assignment]
            if file.exists():  # a broken one was moved aside: start over
                return data
        out: dict[str, dict] = {}
        for m in self.store.list_machines():
            if self.store.host_connected(m) if isinstance(m, Host) else m.vmid:
                out[m.name] = {"vmid": m.vmid, "guest": self.guest_of(m)}
        self._save(out)
        return out

    def _save(self, data: dict[str, dict]) -> None:
        self.store._save_json(FILE, data)

    def _edit(self, change: Callable[[dict[str, dict]], None]) -> None:
        """Never fails the run or the request it belongs to."""
        try:
            with self._lock:
                data = self._load()
                before = json.dumps(data, sort_keys=True)
                change(data)
                if json.dumps(data, sort_keys=True) != before:
                    self._save(data)
        except (OSError, ValueError) as e:
            log.warning("what is rolled out was not noted: %s", type(e).__name__)

    # --- the guest's side -------------------------------------------------------------------------
    def _workspace_modules(self) -> tuple[ModuleMap, dict[str, str]]:
        """The modules and the version of each folder, read again only when a file changed: the bar asks every few
        seconds, and reading all of them takes longer than everything else here together."""
        files = [p for p in self.store.modules_dir.rglob("*") if p.is_file()]
        stamp = tuple(sorted((str(p), st.st_mtime_ns, st.st_ctime_ns, st.st_size) for p in files for st in [p.stat()]))
        with self._lock:
            if self._modules is None or self._modules[0] != stamp:
                self._modules = (stamp, ModuleMap(self.store.modules()), {})
            return self._modules[1:]

    def guest_of(self, vm: Machine, mods: dict[str, Module] | None = None, baseline: Any = None) -> dict[str, dict]:
        """The modules of a machine as a configure would run them now: inputs, module version, secret versions.
        ``mods``: the copies a run works with, instead of the workspace's."""
        versions: dict[str, str] = {}
        if mods is None:
            mods, versions = self._workspace_modules()
        out: dict[str, dict] = {}
        for key, inputs, origin in self.store.selections(vm, baseline):
            mod = mods.get(key)
            if mod is None:
                continue  # a run leaves it out as well
            place = BASELINE_SECRETS if origin == "baseline" else \
                APP_SECRETS + origin[4:] if origin.startswith("app:") else vm.name
            names = {input_secret_name(place, key, k) for k, i in mod.inputs.items() if i.type == "secret"}
            names |= set(names_in_inputs(mod, inputs))
            secrets = {n: meta.get("version", 1) for n in sorted(names) if (meta := self.store.vault.meta(n))}
            if mod.path not in versions:
                versions[mod.path] = version_of(mod)
            out[key] = json.loads(json.dumps({"inputs": inputs, "module": versions[mod.path], "secrets": secrets},
                                             default=str))
        return out

    # --- written by runs, plans and routes ----------------------------------------------------------
    def created(self, name: str, vmid: int, run: str | None = None) -> None:
        """A new or rebuilt machine: nothing of the guest's software is there, and the apply is still going."""
        def change(d: dict[str, dict]) -> None:
            making = (d.get(name) or {}).get("making")
            d[name] = {"vmid": vmid, "guest": {}, "work": {"state": "running", "run": run, "at": time.time()}} | (
                {"making": making} if making and making.get("vmid") == vmid else {})
        self._edit(change)

    def making(self, name: str, vmid: int, mark: str) -> None:
        """Written before Proxmox is asked to make the machine: until it has Proxer's tag, ``mark`` in its description
        is what tells that it is ours (Engine.half_made). Raises when it cannot be written: then nothing is made."""
        with self._lock:
            data = self._load()
            data[name] = {**(data.get(name) or {}), "making": {"vmid": vmid, "mark": mark}}
            self._save(data)

    def tagged(self, name: str) -> None:
        self._edit(lambda d: d.get(name, {}).pop("making", None))

    def half_made(self) -> dict[str, dict]:
        """{machine: {vmid, mark}} of the machines that may have been made without getting their tag."""
        with self._lock:
            return {n: dict(e["making"]) for n, e in self._load().items() if e.get("making")}

    # --- what a run left behind on a machine -------------------------------------------------------
    def begins(self, name: str, run: str | None, keys: Iterable[str]) -> None:
        """A run is about to set these modules up. When nobody says how it ended, it was interrupted."""
        def change(d: dict[str, dict]) -> None:
            e = d.setdefault(name, {"guest": {}})
            old = (e.get("work") or {}).get("modules") or []
            e["work"] = {"state": "running", "run": run, "at": time.time(), "modules": sorted({*old, *keys})}
        self._edit(change)

    def owed(self, name: str) -> dict[str, list[str]]:
        with self._lock:
            return dict((self._load().get(name) or {}).get("owed") or {})

    def ended(self, name: str, run: str | None, res: RunResult) -> None:
        """How that went. What is not done stays noted until a run has done it."""
        def change(d: dict[str, dict]) -> None:
            e = d.setdefault(name, {"guest": {}})
            work = e.pop("work", None) or {}
            bad = next((r for r in res.results if r.status == "failed"), None)
            broken = {r.module for r in res.results if r.status == "failed"}
            left = [m for m in work.get("modules") or [] if m not in res.done or m in broken]
            if left or res.error:
                # the first of them in the order of the run, which is not the one of the note
                first = next((r.module for r in res.results if r.module in left), left[0] if left else None)
                e["work"] = {"state": "cancelled" if res.cancelled else "failed", "run": run, "at": time.time(),
                             "modules": left, "module": bad.module if bad else first,
                             "step": bad.step if bad else None,
                             "reason": (res.error or (bad.detail if bad else "")).strip()[:REASON]}
                if left and not res.error and all(r.step.startswith("check: ") for r in res.results
                                                  if r.status == "failed") and broken.issuperset(left):
                    e["work"]["checks"] = True  # everything is set up, only a service did not answer
            owed = {k: v for k, v in (e.pop("owed", None) or {}).items() if k not in res.done} | res.owed
            if owed:
                e["owed"] = owed
        self._edit(change)

    def access(self, name: str, ok: bool, why: str = "") -> None:
        """Whether Proxer could log in just now. Written when it changes, and only for a machine that has a note."""
        def change(d: dict[str, dict]) -> None:
            if (e := d.get(name)) is None:
                return
            if ok:
                e.pop("access", None)
            elif (e.get("access") or {}).get("error") != why[:REASON]:
                e["access"] = {"error": why[:REASON], "at": time.time()}
        self._edit(change)

    def login(self, name: str, user: str) -> None:
        """Proxer logs in with this account from now on (service_user)."""
        self._edit(lambda d: d.setdefault(name, {"guest": {}}).__setitem__("login", user))

    def reboot_due(self, name: str, fields: Iterable[str]) -> None:
        """A change a running machine takes over with its next start."""
        def change(d: dict[str, dict]) -> None:
            e = d.setdefault(name, {"guest": {}})
            old = (e.get("reboot") or {}).get("fields") or []
            e["reboot"] = {"at": time.time(), "fields": sorted({*old, *fields})}
        self._edit(change)

    def vmids(self) -> set[int]:
        """The VM IDs of the machines Proxer has or had, until they are gone."""
        with self._lock:
            return {int(e["vmid"]) for e in self._load().values() if e.get("vmid")}

    def notes(self) -> dict[str, dict]:
        """The whole note, to read (states.py)."""
        with self._lock:
            return self._load()

    def restored(self, name: str, vmid: int) -> None:
        """A machine that came out of a backup: nobody knows what of the workspace was in it until it is compared."""
        self.created(name, vmid)

    def destroyed(self, name: str) -> None:
        self._edit(lambda d: d.__setitem__(name, {"exists": False, "guest": {}}))

    def renamed(self, old: str, new: str | None) -> None:
        """The note goes with the machine (None: away), and so do the names of its secret inputs in every note."""
        def change(d: dict[str, dict]) -> None:
            if old in d:
                e = d.pop(old)
                if new:
                    d[new] = e
            if new:
                notes = re.sub(rf"(?<![A-Za-z0-9_./-]){INPUTS_PREFIX}{re.escape(old)}/", f"{INPUTS_PREFIX}{new}/",
                               json.dumps(d))
                d.clear()
                d.update(json.loads(notes))
        with self._lock:  # unlike the notes of a run, this one has to be written
            data = self._load()
            before = json.dumps(data, sort_keys=True)
            change(data)
            if json.dumps(data, sort_keys=True) != before:
                self._save(data)

    def drive_due(self, name: str) -> bool:
        """Whether Proxmox has the new name of the machine, but not its cloud-init drive."""
        with self._lock:
            return bool((self._load().get(name) or {}).get("drive_due"))

    def drive_failed(self, name: str) -> None:
        self._edit(lambda d: d.setdefault(name, {"guest": {}}).__setitem__("drive_due", True))

    def name_applied(self, name: str, s: Settings) -> None:
        """Proxmox has the machine's name now; whatever else is open stays open."""
        vm = self.store.try_vm(name)

        def change(d: dict[str, dict]) -> None:
            d.get(name, {}).pop("drive_due", None)
            if vm and "infra" in d.get(name, {}):
                d[name]["infra"]["name"] = infra_of(vm, s, self.proxer_key())["name"]
        self._edit(change)

    def orphan_gone(self, name: str, vmid: int) -> None:
        """The VM of a machine that had left the spec is destroyed. A new machine may have the name by now."""
        self._edit(lambda d: d.pop(name, None) if (d.get(name) or {}).get("vmid") == vmid else None)

    def imported(self, names: Iterable[str]) -> None:
        """Taken into the spec, not handed over: runs leave it alone, and none has set anything up there."""
        self._edit(lambda d: d.update({n: {"guest": {}, "unmanaged": True} for n in names}))

    def managed(self, name: str) -> None:
        self._edit(lambda d: d.get(name, {}).pop("unmanaged", None))

    def applied(self, vps: Iterable[VMPlan], s: Settings) -> None:
        """An apply brought these machines to the spec it had read."""
        def change(d: dict[str, dict]) -> None:
            for vp in vps:
                e = d.setdefault(vp.vm.name, {"guest": {}})
                e.pop("exists", None)  # the plan of a run beside this one may have looked before it was created
                e.pop("failed", None)
                _note_infra(e, infra_of(vp.vm, s, self.proxer_key()))
        self._edit(change)

    def configured(self, name: str, was: dict[str, dict], now: dict[str, dict], res: RunResult,
                   check_only: bool) -> None:
        """A run went through these modules. ``was``: as it read them; ``now``: afterwards, for the secrets the run
        itself generated. A module with a failed step stays open, and so does one a check found a difference in."""
        # also what a cancel or a failure before it kept from running: it is not on the machine
        bad = {r.module for r in res.results if r.status == "failed" or (check_only and r.status == "drift")} | \
            (was.keys() - res.done)
        if res.error:
            return

        def change(d: dict[str, dict]) -> None:
            guest = d.setdefault(name, {}).setdefault("guest", {})
            for key, m in was.items():
                if key not in bad:
                    guest[key] = {**m, "secrets": {**(now.get(key) or m)["secrets"], **m["secrets"]}}
        self._edit(change)

    def forget_modules(self, name: str, keys: Iterable[str]) -> None:
        def change(d: dict[str, dict]) -> None:
            for key in keys:
                (d.get(name) or {}).get("guest", {}).pop(key, None)
        self._edit(change)

    def planned(self, p: Plan, s: Settings) -> None:
        """What a live plan says about every machine: nothing to change means rolled out."""
        def change(d: dict[str, dict]) -> None:
            for vp in p.vms:
                self._planned(d, vp, s)
            if p.broken:
                return  # the machine of a file that does not load is not gone
            hosts = {h.name for h in self.store.list_hosts()} | {Path(f).stem for f in self.store.broken_hosts()}
            kept = {vp.vm.name for vp in p.vms} | hosts
            there = {c.vmid for c in p.orphans}
            for name in [n for n, e in d.items() if n not in kept and e.get("vmid") not in there]:
                del d[name]
        self._edit(change)

    def _planned(self, d: dict[str, dict], vp: VMPlan, s: Settings) -> None:
        kinds = {c.kind for c in vp.changes}
        if not vp.exists:
            if "create" in kinds:
                # The VM ID stays: the plan of a run beside another one may have looked before that one created it.
                old = {k: v for k, v in (d.get(vp.vm.name) or {}).items() if k in ("vmid", "making")}
                d[vp.vm.name] = {**old, "exists": False, "guest": {}}
            return
        e = d.setdefault(vp.vm.name, {"guest": {}})
        e.pop("exists", None)
        e["vmid"] = vp.vmid
        e.pop("unmanaged", None)
        if "unmanaged" in kinds:
            e["unmanaged"] = True
            return
        # the image record of a machine from before 0.8 is a tag Proxer writes, not somebody's change
        changes = [c for c in vp.changes if not (c.kind == "update" and c.field == "image")]
        want = infra_of(vp.vm, s, self.proxer_key())
        if not changes:
            _note_infra(e, want)
        elif "infra" not in e and "error" not in kinds:
            # Not known yet, and Proxmox differs: what it has now is what was rolled out.
            e["infra"] = json.loads(json.dumps({**want, **{c.field: c.current for c in changes if c.field}}))

    def login_fixed(self, m: Machine) -> tuple[bool, str | None]:
        """Whether Proxer's login on this machine is settled, and the user name it was rolled out with where that is
        known. Settled = the account is there and Proxer works through it: another name in the spec makes no account,
        it only locks Proxer out. Not settled: a machine that does not exist yet, an imported one no run has worked on
        (its user may simply be the wrong one), a host that is not connected, and an appliance, which has no login."""
        if isinstance(m, Host):
            return self.store.host_connected(m), None
        with self._lock:
            e = self._load().get(m.name) or {}
        if m.appliance or not m.vmid or e.get("exists") is False or e.get("unmanaged"):
            return False, None
        if not e.get("guest") and (m.imported or not e.get("infra")):
            return False, None
        return True, e.get("login") or (e.get("infra") or {}).get("ciuser")

    # --- read by the API --------------------------------------------------------------------------
    def report(self, only: Collection[str] | None = None) -> dict[str, Any]:
        """{count, machines: [{name, kind: new|changed|removed, type, changes: [...]}], baseline}. A change is
        ``{area: "proxmox", field}`` (with ``from`` and ``to`` for short values) or ``{area: "guest", module, what,
        part}``, what = added | inputs | module | secret and part = baseline | own | app:<id>, whose module it is. A new
        or removed machine counts as one change. ``only``: the machines the caller may see. ``baseline``: {machines:
        those a run of the baseline reaches, outdated: those of them where something of it is not rolled out}."""
        with self._lock:
            known = self._load()
        s, key = self.store.load_settings(), self.proxer_key()
        baseline = self.store.load_baseline()
        machines = self.store.list_machines()
        out: list[dict[str, Any]] = []
        reached: list[str] = []
        outdated: list[str] = []
        for m in machines:
            if only is not None and m.name not in only:
                continue
            e = known.get(m.name) or {}
            changes: list[dict] = []
            if isinstance(m, Host):
                if not self.store.host_connected(m):
                    continue  # runs leave it alone
            elif e.get("unmanaged"):
                continue
            elif m.vmid is None or e.get("exists") is False:
                if not m.imported:
                    out.append({"name": m.name, "kind": "new", "type": m.type, "changes": []})
                continue
            elif "infra" in e:
                changes = _infra_changes(e["infra"], infra_of(m, s, key))
            if m.started:  # a run configures no machine that the spec wants stopped
                origins = {key: origin for key, _, origin in self.store.selections(m, baseline)}
                guest = _guest_changes(e.get("guest") or {}, self.guest_of(m, baseline=baseline))
                for c in guest:
                    origin = origins.get(c["module"], "vm")
                    c["part"] = "own" if origin == "vm" else origin
                changes += guest
                if "baseline" in origins.values():
                    reached.append(m.name)
                    if any(c["part"] == "baseline" for c in guest):
                        outdated.append(m.name)
            if changes:
                out.append({"name": m.name, "kind": "changed",
                            "type": "host" if isinstance(m, Host) else m.type, "changes": changes})
        names = {m.name for m in machines}
        vmids = {m.vmid for m in machines if m.vmid}
        broken = {Path(f).stem for f in (*self.store.broken_vms(), *self.store.broken_hosts())}
        for name, e in sorted(known.items()):
            if e.get("vmid") and e.get("exists") is not False and name not in names | broken and \
                    e["vmid"] not in vmids and not e.get("unmanaged") and (only is None or name in only):
                out.append({"name": name, "kind": "removed", "type": "vm", "changes": []})
        return {"count": sum(len(m["changes"]) or 1 for m in out), "machines": out,
                "baseline": {"machines": reached, "outdated": outdated}}


def _infra_changes(old: dict[str, Any], new: dict[str, Any]) -> list[dict]:
    # A disk that left the spec stays on Proxmox, so a run does nothing about it; a network card is taken out.
    keys = [k for k in new if old.get(k) != new[k]] + [k for k in old if k not in new and nic_index(k) is not None
                                                      and old[k] is not None]
    out: dict[str, dict] = {}
    for k in keys:
        field = spec_field(k) or k
        out.setdefault(field, {"area": "proxmox", "field": field} | (
            {"from": old.get(k), "to": new.get(k)} if k in SHOWN else {}))
    return list(out.values())


def _guest_changes(old: dict[str, dict], new: dict[str, dict]) -> list[dict]:
    """A module that left the list is no change: what it set up stays, a run does nothing about it."""
    out = []
    for key, now in new.items():
        was = old.get(key)
        what = "added" if was is None else next(
            (w for w, k in (("inputs", "inputs"), ("module", "module"), ("secret", "secrets")) if was[k] != now[k]), "")
        if what:
            out.append({"area": "guest", "module": key, "what": what})
    return out
