"""Does a machine fit where it goes? Warnings of a plan, before a run fails in Proxmox or a node is overcommitted.

Four questions, each only about what the plan changes (a machine that runs as it is gives no warning):

* ``memory``  the machines that run on the node, with this one, have more memory than the node;
* ``disk``    what the machine needs more on a storage is larger than what is free there;
* ``cores``   the machine has more cores than the node;
* ``address`` a new static address belongs to another machine, or something answers on it. Also, whether it is new or
  not, a gateway that leads nowhere: saving refuses it, but a file can have it (`Network.gateway_problem`).

A machine that exists counts once: with what its spec says instead of what it has now, and a disk with what it grows
by. Everything is read live and nothing here stops a run. What Proxmox does not say is a warning with ``unknown``
true: no answer is not the same as "it fits". Guests outside Proxer's pool are invisible to its token, so the memory
of a node can be fuller than the sum here.
"""
from __future__ import annotations

import logging
import math
from collections import defaultdict
from collections.abc import Callable, Container, Iterable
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
    resolve_source,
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


def warning(vm: str, kind: str, text: str, unknown: bool = False, together: str | None = None) -> dict[str, Any]:
    """``together``: the same without what is only about this machine, when it holds for several of them. A list of
    many machines says it once."""
    return {"vm": vm, "kind": kind, "unknown": unknown, "text": text, "together": together}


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

    def growth(self, s: Settings, template_gb: int, shared: Container[str]) -> dict[str, int]:
        """storage -> GB the machine needs more there. A rebuild gives the space of the old disks back, on another
        node only what is on a ``shared`` storage. A clone is never smaller than its template."""
        vm, config = self.vm, self.vp.config
        out: dict[str, int] = defaultdict(int)
        for key, size in desired_state(vm, s, None).items():
            if key == "disk_gb":
                slot, named = boot_disk(config), vm.disk.storage
                size = max(size, template_gb)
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
        if self.rebuilt:
            for key, value in config.items():
                disk = str(value)
                if (DISK_KEYS.match(key) or key == "rootfs" or ct.VOLUME_SLOT.match(key)) and ":" in disk \
                        and "media=cdrom" not in disk and not disk.startswith("/"):
                    storage = disk.split(":", 1)[0]
                    if self.vp.node == self.node or storage in shared:
                        out[storage] -= size_gb(disk)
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
        try:
            return self._check(machines, s, names) if machines else []
        except Exception:  # advice must not take the plan away
            log.exception("capacity: the check failed")
            return [warning(m.vm.name, "memory", "the check failed (see the log): whether the machine fits is unknown",
                            True) for m in machines]

    def _check(self, machines: list[_Machine], s: Settings, names: Callable[[str | None], bool]) -> list[dict]:
        try:
            c = self.engine.client()
            try:
                resources = c.get("/cluster/resources") or []
            finally:
                c.close()
        except ProxmoxError as e:
            log.warning("capacity: the resources of Proxmox cannot be read: %s", e)
            resources = []
        out = self._nodes(machines, resources, s, names(None)) + self._disks(machines, resources, s) \
            + self._addresses(machines, s, names) + self._gateways(machines)
        order = {m.vm.name: i for i, m in enumerate(machines)}
        return sorted(out, key=lambda w: order[w["vm"]])

    # --- memory and cores -----------------------------------------------------------------------------
    def _memory(self, machines: list[_Machine], resources: list[dict], s: Settings) -> dict[str, int]:
        """node -> memory of all machines that run there once this plan is rolled out. A machine outside of it
        counts with what it has now, or with its spec when it is yet to be created."""
        rows = [r for r in resources if r.get("type") in ("qemu", "lxc") and not r.get("template")
                and r.get("vmid") not in COPY_IDS]
        specs: dict[str, VM] = {vm.name: vm for vm in self.store.list_vms()}
        planned = {m.vm.name: m.vm for m in machines}  # as edited
        specs.update(planned)
        known, claimed = self.engine.known_vmids(), set()
        total: dict[str, int] = defaultdict(int)
        for vm in specs.values():
            row = find_row(vm, rows, known.get(vm.name))
            if row is not None and vm.name not in planned or row is None and vm.imported:
                continue  # this plan does not change it: it counts with what it has, if it is there
            if row is not None:
                claimed.add(row.get("vmid"))
            if vm.started:
                total[vm.node or s.default_node] += vm.memory_mb << 20
        for r in rows:
            if r.get("vmid") not in claimed and r.get("status") == "running":
                total[str(r.get("node"))] += int(r.get("maxmem") or 0)
        return total

    def _nodes(self, machines: list[_Machine], resources: list[dict], s: Settings,
               everything: bool) -> list[dict]:
        """``everything``: the caller sees every machine, so also what all of them have together."""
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
            if (more or starts) and not memory:
                said = f"Proxmox does not say how much memory the node {m.node} has: whether "
                out.append(warning(vm.name, "memory", said + "the machine fits is unknown", True,
                                   said + "it is enough is unknown"))
            elif more and need > memory:
                out.append(warning(vm.name, "memory", f"it gets {_needs(need)} of memory, the node {m.node} has "
                                                      f"{_has(memory)}"))
            elif vm.started and (more or starts) and total[m.node] > memory:
                have = f"{_needs(total[m.node])} of memory together" if everything \
                    else "more memory together than there is"
                own = f", {_needs(need)} of it this one" if everything else ""
                said, there = f"the machines that run on {m.node} would have {have}", f"; the node has {_has(memory)}"
                out.append(warning(vm.name, "memory", said + own + there, together=said + there))
            if cores and not cpus:
                said = f"Proxmox does not say how many cores the node {m.node} has: whether "
                out.append(warning(vm.name, "cores", said + f"{vm.cores} are too many is unknown", True,
                                   said + "they are enough is unknown"))
            elif cores and vm.cores > cpus:
                out.append(warning(vm.name, "cores", f"it gets {vm.cores} cores, the node {m.node} has {cpus}"
                                   + ("" if vm.is_container else ": Proxmox does not start such a VM")))
        return out

    # --- disks -------------------------------------------------------------------------------------------
    @staticmethod
    def _disks(machines: list[_Machine], resources: list[dict], s: Settings) -> list[dict]:
        rows = {(r.get("storage"), r.get("node")): r for r in resources if r.get("type") == "storage"}
        needs: dict[tuple, list[tuple[_Machine, int]]] = defaultdict(list)
        anywhere = {str(name) for (name, _), r in rows.items() if r.get("shared")}
        guests = {r.get("vmid"): r for r in resources if r.get("type") == "qemu"}
        for m in machines:
            clone = (m.rebuilt or not m.vp.exists) and not m.vm.is_container
            source = resolve_source(m.vm, s, list(guests.values())) if clone else ""
            template = guests.get(source[0], {}) if isinstance(source, tuple) else {}
            for storage, gb in m.growth(s, math.ceil(int(template.get("maxdisk") or 0) / GB), anywhere).items():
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
                    said = f"Proxmox does not say how much is free on {where}: whether "
                    out.append(warning(m.vm.name, "disk", said + f"the {gb} GB more fit is unknown", True,
                                       said + f"{together} GB more fit is unknown"))
                    continue
                free = max(0, size - int(row.get("disk") or 0))
                if gb * GB > free:
                    out.append(warning(m.vm.name, "disk", f"it needs {gb} GB more on {where}, {_has(free)} are free"))
                elif together * GB > free:
                    said = f"the machines of this plan together need {together} GB more on {where}"
                    there = f"; {_has(free)} are free"
                    out.append(warning(m.vm.name, "disk", said + f", {gb} GB of it this one" + there,
                                       together=said + there))
        return out

    # --- gateways -----------------------------------------------------------------------------------------
    @staticmethod
    def _gateways(machines: list[_Machine]) -> list[dict]:
        return [warning(m.vm.name, "address", f"network card {i}: {problem}") for m in machines
                for i, n in enumerate(m.vm.networks) if (problem := n.gateway_problem())]

    # --- addresses ----------------------------------------------------------------------------------------
    def _addresses(self, machines: list[_Machine], s: Settings,
                   names: Callable[[str | None], bool]) -> list[dict]:
        wanted = {m.vm.name: ips for m in machines if (ips := m.new_addresses())}
        if not wanted:
            return []
        report = self.engine.status.report(s, self.store.list_vms(), self.store.load_outputs())
        # machine -> the addresses it has right now, as the guest agent or Proxmox reports them
        live = {name: {ip for text in st.ipv4 if (ip := ip_of(text))} for name, st in report.vms.items()}
        vmids = {m.vm.name: m.vp.vmid for m in machines if m.vp.exists}
        proxmox = self.ipam.proxmox()
        uses = self.ipam.uses(proxmox)
        out, ask = [], []
        for name, ips in wanted.items():
            for ip in ips:
                owner = self._owner(name, vmids.get(name), ip, live, uses.get(ip, []), names)
                if owner:
                    out.append(warning(name, "address", f"{ip} belongs to {owner}"))
                elif ip not in live.get(name, set()):  # its own address of today, from DHCP, may stay
                    ask.append((name, ip))
                    if not (proxmox["ok"] and report.ok):
                        out.append(warning(name, "address", f"Proxmox does not say which addresses its guests have: "
                                                            f"whether {ip} is free is unknown", True))
        # Only the own networks are asked, like a scan: whoever may read a plan must not reach the internet with it.
        near = {ip for _, ip in ask if ip.is_private and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified)}
        alive = ipam_module.answering(near) if near else set()
        for name, ip in ask:
            if ip in alive:
                out.append(warning(name, "address", f"something answers on {ip} already"))
        return out

    @staticmethod
    def _owner(name: str, vmid: int | None, ip: IPv4Address, live: dict[str, set[IPv4Address]],
               uses: Iterable[dict], names: Callable[[str | None], bool]) -> str | None:
        for u in uses:
            if u["kind"] not in OWNERS or u["kind"] == "machine" and u["name"] == name \
                    or u["kind"] == "proxmox" and vmid and u["note"] == f"VM ID {vmid}":  # itself, found by its name
                continue
            if u["kind"] == "node":
                return f"the Proxmox node {u['name']}"
            if not names(u["name"] if u["kind"] in ("machine", "host") else None):
                return "another machine"
            return f"{u['name']} ({u['note']}, not in the spec)" if u["kind"] == "proxmox" else u["name"]
        other = next((n for n, ips in live.items() if n != name and ip in ips), None)
        return None if other is None else other + " right now" if names(other) else "another machine"
