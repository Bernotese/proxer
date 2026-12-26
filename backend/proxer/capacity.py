"""Does a machine fit where it goes? Warnings of a plan, before a run fails in Proxmox or a node is overcommitted.

Four questions, each only about what the plan changes (a machine that runs as it is gives no warning):

* ``memory``  the machines that run on the node, with this one, have more memory than the node;
* ``disk``    what the machine needs more on a storage is larger than what is free there;
* ``cores``   the machine has more cores than the node;
* ``address`` a new static address belongs to another machine, or something answers on it.

A machine that exists counts once: with what its spec says instead of what it has now, and a disk with what it grows
by. Everything is read live and nothing here stops a run. What Proxmox does not say is a warning with ``unknown``
true: no answer is not the same as "it fits". Guests outside Proxer's pool are invisible to its token, so the memory
of a node can be fuller than the sum here.
"""
from __future__ import annotations

import logging
import math
from collections import defaultdict
from collections.abc import Callable, Iterable
from ipaddress import IPv4Address
from typing import Any

from . import ipam as ipam_module
from .engine import containers as ct
from .engine.pveconf import COPY_IDS, parse_kv, size_gb
from .engine.service import Engine
from .engine.vms import (
    DISK_KEYS,
    Plan,
    VMPlan,
    actual_state,
    boot_disk,
    data_index,
    data_slot,
    desired_state,
    find_row,
    row_managed,
)
from .ipam import Ipam, ip_of, static_ips
from .models import VM, Settings
from .proxmox import ProxmoxError
from .store import Store

log = logging.getLogger(__name__)

GB = 1 << 30
# Who else can have an address: not "seen" (an old DHCP lease) and not "service" (a connection's address is often
# that of the machine it runs on).
OWNERS = ("machine", "host", "proxmox", "node")


def warning(vm: str, kind: str, text: str, unknown: bool = False) -> dict[str, Any]:
    return {"vm": vm, "kind": kind, "unknown": unknown, "text": text}


def _has(size: float) -> str:
    """A size there is, rounded down: a need that is larger never reads the same."""
    return f"{math.floor(size / GB * 10) / 10:g} GB"


def _needs(size: float) -> str:
    return f"{math.ceil(size / GB * 10) / 10:g} GB"


class _Machine:
    """One machine of the plan: what it is to become, and what of that is there already."""

    def __init__(self, vp: VMPlan, s: Settings):
        self.vm, self.vp = vp.vm, vp
        self.node = vp.vm.node or s.default_node
        self.now = actual_state(vp.config, vp.status, vp.vm.is_container) if vp.exists else {}
        self.rebuilt = any(c.kind == "replace" for c in vp.changes)
        # What the node gives it already: nothing when it is new or comes from another node.
        self.here = self.now if vp.node == self.node else {}

    def growth(self, s: Settings) -> dict[str, int]:
        """storage -> GB the machine needs more there. A rebuild gives the space of the old disks back."""
        vm, config = self.vm, self.vp.config
        out: dict[str, int] = defaultdict(int)
        for key, size in desired_state(vm, s, None).items():
            if key == "disk_gb":
                slot, named = boot_disk(config), vm.disk.storage
            elif (i := data_index(key)) is not None:
                slot, named = data_slot(i), (vm.disks or [])[i].storage
            elif (mount := ct.volume_mount(key)) is not None and vm.container:
                slot = ct.volume_slot(config, mount)
                named = next(v.storage for v in vm.container.volumes if v.mount == mount)
            else:
                continue
            disk = str(config.get(slot) or "") if slot and not self.rebuilt else ""
            storage = disk.split(":", 1)[0] if disk else named or s.default_storage
            out[storage] += max(0, size - (size_gb(disk) if disk else 0))
        if self.rebuilt and self.vp.node == self.node:
            for key, value in config.items():
                disk = str(value)
                if (DISK_KEYS.match(key) or key == "rootfs" or ct.VOLUME_SLOT.match(key)) and ":" in disk \
                        and "media=cdrom" not in disk and not disk.startswith("/"):
                    out[disk.split(":", 1)[0]] -= size_gb(disk)
        return {storage: gb for storage, gb in out.items() if gb > 0}

    def new_addresses(self) -> list[IPv4Address]:
        if self.vm.appliance:
            return []
        have = {ip_of(parse_kv(str(v)).get("ip")) for k, v in self.now.items() if k.startswith("ipconfig")}
        return [ip for ip in static_ips(self.vm) if ip not in have]


class Capacity:
    def __init__(self, store: Store, engine: Engine, ipam: Ipam):
        self.store, self.engine, self.ipam = store, engine, ipam

    def check(self, plan: Plan, shown: Callable[[str | None], bool] = lambda _: True,
              names: Callable[[str | None], bool] = lambda _: True) -> list[dict[str, Any]]:
        """The warnings for the machines of ``plan`` that are ``shown``. ``names``: the machines the caller may
        know by name; another one is "another machine". Never raises for what Proxmox does not answer."""
        s = self.store.load_settings()
        conflicts = {c.vm for c in plan.conflicts}
        # Left out: what Proxer does not touch (not managed, claimed twice, a template; those have no config here)
        # and an imported VM that is gone, which is never built.
        machines = [_Machine(vp, s) for vp in plan.vms if shown(vp.vm.name) and vp.vm.name not in conflicts
                    and (vp.config if vp.exists else not vp.vm.imported)]
        if not machines:
            return []
        try:
            c = self.engine.client()
            try:
                resources = c.get("/cluster/resources") or []
            finally:
                c.close()
        except ProxmoxError as e:
            log.warning("capacity: the resources of Proxmox cannot be read: %s", e)
            resources = []
        out = self._nodes(machines, resources, s) + self._disks(machines, resources, s) \
            + self._addresses(machines, s, names)
        order = {m.vm.name: i for i, m in enumerate(machines)}
        return sorted(out, key=lambda w: order[w["vm"]])

    # --- memory and cores -----------------------------------------------------------------------------
    def _memory(self, machines: list[_Machine], resources: list[dict], s: Settings) -> dict[str, int]:
        """node -> memory of all machines that run there once the spec is rolled out."""
        rows = [r for r in resources if r.get("type") in ("qemu", "lxc") and not r.get("template")
                and r.get("vmid") not in COPY_IDS]
        specs: dict[str, VM] = {vm.name: vm for vm in self.store.list_vms()}
        specs.update({m.vm.name: m.vm for m in machines})  # as edited
        known, claimed = self.engine.known_vmids(), set()
        total: dict[str, int] = defaultdict(int)
        for vm in specs.values():
            row = find_row(vm, rows, known.get(vm.name))
            if row is not None and not row_managed(row) or row is None and vm.imported:
                continue  # Proxer does not change it: it counts with what it has, if it is there
            if row is not None:
                claimed.add(row.get("vmid"))
            if vm.started:
                total[vm.node or s.default_node] += vm.memory_mb << 20
        for r in rows:
            if r.get("vmid") not in claimed and r.get("status") == "running":
                total[str(r.get("node"))] += int(r.get("maxmem") or 0)
        return total

    def _nodes(self, machines: list[_Machine], resources: list[dict], s: Settings) -> list[dict]:
        nodes = {r.get("node"): r for r in resources if r.get("type") == "node"}
        total = self._memory(machines, resources, s)
        out = []
        for m in machines:
            vm, node = m.vm, nodes.get(m.node) or {}
            need = vm.memory_mb << 20
            more = need > int(m.here.get("memory") or 0) << 20
            starts = vm.started and not m.here.get("started")
            cores = vm.cores != m.here.get("cores")
            memory, cpus = int(node.get("maxmem") or 0), int(node.get("maxcpu") or 0)
            if (more or starts) and not memory or cores and not cpus:
                out.append(warning(vm.name, "memory", f"Proxmox does not say how much memory and how many cores the "
                                                      f"node {m.node} has: whether the machine fits is unknown", True))
                continue
            if more and need > memory:
                out.append(warning(vm.name, "memory", f"it gets {_needs(need)} of memory, the node {m.node} has "
                                                      f"{_has(memory)}"))
            elif vm.started and (more or starts) and total[m.node] > memory:
                out.append(warning(vm.name, "memory", f"the machines that run on {m.node} would have "
                                                      f"{_needs(total[m.node])} of memory together, {_needs(need)} of "
                                                      f"it this one; the node has {_has(memory)}"))
            if cores and vm.cores > cpus:
                out.append(warning(vm.name, "cores", f"it gets {vm.cores} cores, the node {m.node} has {cpus}"
                                   + ("" if vm.is_container else ": Proxmox does not start such a VM")))
        return out

    # --- disks -------------------------------------------------------------------------------------------
    @staticmethod
    def _disks(machines: list[_Machine], resources: list[dict], s: Settings) -> list[dict]:
        rows = {(r.get("storage"), r.get("node")): r for r in resources if r.get("type") == "storage"}
        needs: dict[tuple, list[tuple[_Machine, int]]] = defaultdict(list)
        for m in machines:
            for storage, gb in m.growth(s).items():
                shared = (rows.get((storage, m.node)) or {}).get("shared")
                needs[storage, "" if shared else m.node].append((m, gb))
        out = []
        for (storage, node), who in needs.items():
            together = sum(gb for _, gb in who)
            for m, gb in who:
                row = rows.get((storage, m.node)) or {}
                size = int(row.get("maxdisk") or 0)
                where = f"{storage} on {node}" if node else storage
                if not size or row.get("status") != "available":
                    out.append(warning(m.vm.name, "disk", f"Proxmox does not say how much is free on {where}: whether "
                                                          f"the {gb} GB more fit is unknown", True))
                    continue
                free = max(0, size - int(row.get("disk") or 0))
                if gb * GB > free:
                    out.append(warning(m.vm.name, "disk", f"it needs {gb} GB more on {where}, {_has(free)} are free"))
                elif together * GB > free:
                    out.append(warning(m.vm.name, "disk", f"the machines of this plan together need {together} GB more "
                                                          f"on {where}, {gb} GB of it this one; {_has(free)} are free"))
        return out

    # --- addresses ----------------------------------------------------------------------------------------
    def _addresses(self, machines: list[_Machine], s: Settings,
                   names: Callable[[str | None], bool]) -> list[dict]:
        wanted = {m.vm.name: ips for m in machines if (ips := m.new_addresses())}
        if not wanted:
            return []
        live = self._live(s)
        proxmox = self.ipam.proxmox()
        uses = self.ipam.uses(proxmox)
        out, ask = [], []
        for name, ips in wanted.items():
            for ip in ips:
                owner = self._owner(name, ip, live, uses.get(ip, []), names)
                if owner:
                    out.append(warning(name, "address", f"{ip} belongs to {owner}"))
                elif ip not in live.get(name, set()):  # its own address of today, from DHCP, may stay
                    ask.append((name, ip))
                    if not proxmox["ok"]:
                        out.append(warning(name, "address", f"Proxmox does not say which addresses its guests have: "
                                                            f"whether {ip} is free is unknown", True))
        alive = ipam_module.answering({ip for _, ip in ask}) if ask else set()
        for name, ip in ask:
            if ip in alive:
                out.append(warning(name, "address", f"something answers on {ip} already"))
        return out

    def _live(self, s: Settings) -> dict[str, set[IPv4Address]]:
        """machine -> the addresses it has right now, as the guest agent or Proxmox reports them."""
        report = self.engine.status.report(s, self.store.list_vms(), self.store.load_outputs())
        return {name: {ip for text in st.ipv4 if (ip := ip_of(text))} for name, st in report.vms.items()}

    @staticmethod
    def _owner(name: str, ip: IPv4Address, live: dict[str, set[IPv4Address]], uses: Iterable[dict],
               names: Callable[[str | None], bool]) -> str | None:
        for u in uses:
            if u["kind"] not in OWNERS or u["kind"] == "machine" and u["name"] == name:
                continue
            if u["kind"] == "node":
                return f"the Proxmox node {u['name']}"
            if not names(u["name"] if u["kind"] in ("machine", "host") else None):
                return "another machine"
            return f"{u['name']} ({u['note']}, not in the spec)" if u["kind"] == "proxmox" else u["name"]
        other = next((n for n, ips in live.items() if n != name and ip in ips), None)
        return None if other is None else other + " right now" if names(other) else "another machine"
