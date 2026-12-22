"""Addresses: which ones of a subnet are taken, and the next free one.

A subnet (subnets/<id>.yaml, models.Subnet) names a network and the ranges Proxer assigns from. There is no list
of leases: the address of a machine stands in its own file, and what is taken is worked out every time from
the machines and hosts, the subnet's gateway, DHCP ranges and reservations, the guests and nodes Proxmox shows, the
addresses Proxer last saw on DHCP machines, and the last scan.

Before an address is given out Proxer also asks the network whether something answers on it (``answering``). A
device that is switched off and that nobody wrote down stays invisible: that is what reservations are for.
"""
from __future__ import annotations

import errno
import logging
import selectors
import socket
import struct
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .engine.pveconf import COPY_TAG, parse_kv, tags_of
from .models import VM, AddressRange, Network, Reservation, Subnet
from .proxmox import ProxmoxClient, ProxmoxError
from .store import Store

log = logging.getLogger(__name__)

PROBE_PORTS = (22, 80, 443)
PROBE_SECONDS = 1.0
PROBE_BATCH = 64  # addresses at a time, each with a socket per port
MAX_SCAN = 1024  # addresses of one scan
MAX_NEXT = 16
PROXMOX_TTL = 60  # seconds the addresses read from Proxmox are kept
# Uses that belong to somebody: two of them on one address are a conflict.
CLAIMS = ("machine", "host", "proxmox")


class IpamError(Exception):
    """``status``: the HTTP status it becomes."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def ip_of(value: str | None) -> IPv4Address | None:
    """The IPv4 address in ``192.168.1.5`` or ``192.168.1.5/24``; None for anything else."""
    try:
        return IPv4Address(str(value or "").strip().partition("/")[0])
    except ValueError:
        return None


def static_ips(vm: VM) -> list[IPv4Address]:
    return [ip for n in vm.networks if n.mode == "static" and (ip := ip_of(n.address))]


# --- does something answer? --------------------------------------------------------------------
def answering(addresses: Iterable[IPv4Address]) -> set[IPv4Address]:
    """The addresses on which something answers: a ping, a TCP connection (accepted or refused), or, in a
    network Proxer is part of, the ARP request that comes before both. Needs no privileges."""
    todo, found = list(addresses), set()
    for i in range(0, len(todo), PROBE_BATCH):
        found |= _probe(todo[i:i + PROBE_BATCH])
    return found


def _probe(batch: list[IPv4Address]) -> set[IPv4Address]:
    wanted, found = set(batch), set()
    with selectors.DefaultSelector() as sel:
        open_: list[socket.socket] = []
        try:
            ping = _ping(batch)
            if ping:
                open_.append(ping)
                sel.register(ping, selectors.EVENT_READ, None)
            for ip in batch:
                for port in PROBE_PORTS:
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_NONBLOCK)
                    open_.append(s)
                    code = s.connect_ex((str(ip), port))
                    if code in (0, errno.ECONNREFUSED):
                        found.add(ip)
                    elif code == errno.EINPROGRESS:
                        sel.register(s, selectors.EVENT_WRITE, ip)
            end = time.monotonic() + PROBE_SECONDS
            while found < wanted and (left := end - time.monotonic()) > 0:
                for key, _ in sel.select(left):
                    if key.data is None:
                        try:
                            found.add(IPv4Address(ping.recvfrom(1024)[1][0]))  # type: ignore[union-attr]
                        except OSError:
                            pass  # an ICMP error of another address
                        continue
                    sel.unregister(key.fileobj)
                    if key.fileobj.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) in (0, errno.ECONNREFUSED):
                        found.add(key.data)
        except OSError as e:  # out of sockets, no route: what was found so far still counts
            log.warning("looking for used addresses stopped early: %s", e)
        finally:
            for s in open_:
                s.close()
    return (found | _neighbours()) & wanted


def _ping(batch: list[IPv4Address]) -> socket.socket | None:
    """An unprivileged ICMP socket that sent one echo request to each; None where the system allows none."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK, socket.IPPROTO_ICMP)
    except OSError:
        return None
    head = struct.pack("!BBHHH", 8, 0, 0, 0, 1)
    checksum = ~sum(struct.unpack("!4H", head)) & 0xFFFF
    for ip in batch:
        try:
            s.sendto(struct.pack("!BBHHH", 8, 0, checksum, 0, 1), (str(ip), 0))
        except OSError:
            continue  # no route, or a firewall on this side
    return s


def _neighbours(table: Path = Path("/proc/net/arp")) -> set[IPv4Address]:
    """The addresses that answered ARP. One card that answers for many of them is a router doing proxy ARP,
    which says nothing about the addresses."""
    try:
        rows = [ln.split() for ln in table.read_text().splitlines()[1:]]
    except OSError:
        return set()
    known = [(ip, r[3]) for r in rows if len(r) >= 6 and int(r[2], 16) & 0x2 and (ip := ip_of(r[0]))]
    per_mac = Counter(mac for _, mac in known)
    return {ip for ip, mac in known if per_mac[mac] < 8}


# --- the service -----------------------------------------------------------------------------------
class Ipam:
    """``client`` opens a connection to Proxmox (raises ProxmoxError), ``known_vmids`` maps machine names to
    the VM IDs of the last runs."""

    def __init__(self, store: Store, client: Callable[[], ProxmoxClient], known_vmids: Callable[[], dict[str, int]]):
        self.store, self.client, self.known_vmids = store, client, known_vmids
        # Held from picking an address until the machine or reservation with it is saved. Always taken
        # before the store's own lock.
        self.lock = threading.RLock()
        self._cache_lock = threading.Lock()
        self._proxmox: tuple[float, dict[str, Any]] | None = None

    # --- what is taken ------------------------------------------------------------------------
    def uses(self, proxmox: dict[str, Any] | None = None) -> dict[IPv4Address, list[dict]]:
        """address -> who has it, over all networks: ``kind`` (machine, host, proxmox, node, seen, service),
        ``name`` and ``note``. ``seen``: an address a machine got from DHCP when Proxer last looked."""
        out: dict[IPv4Address, list[dict]] = {}

        def add(ip: IPv4Address | None, kind: str, name: str, note: str = "") -> None:
            entry = {"kind": kind, "name": name, "note": note}
            if ip and entry not in out.setdefault(ip, []):
                out[ip].append(entry)

        outputs = self.store.load_outputs()
        for vm in self.store.list_vms():
            for i, n in enumerate(vm.networks):
                if n.mode == "static":
                    add(ip_of(n.address), "machine", vm.name, f"net{i}")
            if vm.network.mode == "dhcp":
                add(ip_of((outputs.get(vm.name) or {}).get("ipv4")), "seen", vm.name, "from DHCP")
        for host in self.store.list_hosts():
            add(ip_of(host.address), "host", host.name)
        add(_url_ip(self.store.load_settings().proxmox_endpoint), "service", "Proxmox")
        for integ in self.store.list_integrations():
            add(_url_ip(getattr(integ, "endpoint", None)), "service", integ.name or integ.id, "connection")
        for ip, kind, name, note in (proxmox if proxmox is not None else self.proxmox())["uses"]:
            add(ip, kind, name, note)
        return out

    def proxmox(self, fresh: bool = False) -> dict[str, Any]:
        """What Proxmox knows, kept for a minute: ``uses`` of the guests that are not in the spec and of the
        nodes, ``networks`` of the bridges. When it does not answer: ``ok`` false and the last known values."""
        with self._cache_lock:
            if self._proxmox and not fresh and time.monotonic() - self._proxmox[0] < PROXMOX_TTL:
                return self._proxmox[1]
            try:
                data = {"ok": True, "error": None, **self._read_proxmox()}
            except ProxmoxError as e:
                last = self._proxmox[1] if self._proxmox else {"uses": [], "networks": []}
                data = {**last, "ok": False, "error": str(e)}
            self._proxmox = (time.monotonic(), data)
            return data

    def _read_proxmox(self) -> dict[str, Any]:
        known = self.known_vmids()
        ours = {vm.vmid or known.get(vm.name) for vm in self.store.list_vms()}
        node = self.store.load_settings().default_node
        uses: list[tuple[IPv4Address, str, str, str]] = []
        networks: list[dict] = []
        c = self.client()
        try:
            guests = [g for g in c.cluster_vms() if g.get("vmid") not in ours
                      and COPY_TAG not in tags_of(g.get("tags"))]  # a copy has its original's address, unseen
            try:
                interfaces = c.get(f"/nodes/{node}/network") or []
            except ProxmoxError as e:
                log.debug("the network cards of %s cannot be read: %s", node, e)
                interfaces = []
            for card in interfaces:
                text = card.get("cidr") or (f"{card['address']}/{card['netmask']}"
                                            if card.get("address") and card.get("netmask") else "")
                try:
                    own = IPv4Interface(text)
                except ValueError:
                    continue
                uses.append((own.ip, "node", str(node), str(card.get("iface") or "")))
                if card.get("type") in ("bridge", "OVSBridge") and 8 <= own.network.prefixlen <= 30:
                    networks.append({"cidr": str(own.network), "gateway": card.get("gateway") or None,
                                     "bridge": card.get("iface"), "vlan": None})
            if guests:
                with ThreadPoolExecutor(max_workers=min(8, len(guests))) as pool:
                    for g, ips in zip(guests, pool.map(lambda g: _guest_ips(c, g), guests), strict=True):
                        uses += [(ip, "proxmox", str(g.get("name") or g["vmid"]), f"VM ID {g['vmid']}") for ip in ips]
        finally:
            c.close()
        return {"uses": uses, "networks": networks}

    # --- one subnet ---------------------------------------------------------------------------------
    def _scan_of(self, subnet: Subnet) -> dict | None:
        scan = self.store.load_subnet_scans().get(subnet.id)
        return scan if scan and scan.get("cidr") == subnet.cidr else None

    def describe(self, subnet: Subnet, uses: dict[IPv4Address, list[dict]]) -> dict:
        """The subnet with every address in use (``addresses``), how full its ranges are (``usage``) and the
        next free address as far as Proxer knows without asking the network."""
        net, scan = subnet.network, self._scan_of(subnet)
        ranges, dhcp = _parsed(subnet.ranges), _parsed(subnet.dhcp)
        rows: dict[IPv4Address, list[dict]] = {ip: list(u) for ip, u in uses.items() if ip in net}
        if subnet.gateway:
            rows.setdefault(IPv4Address(subnet.gateway), []).insert(
                0, {"kind": "gateway", "name": "Router", "note": ""})
        spans = _parsed([r.address for r in subnet.reserved])
        for r, span in zip(subnet.reserved, spans, strict=True):
            if span.first == span.last:  # a reserved range stays in `reserved`: it can be long
                rows.setdefault(span.first, []).append({"kind": "reserved", "name": r.note or "reserved", "note": ""})
        for text in (scan or {}).get("found", []):
            if (ip := ip_of(text)) and not rows.get(ip) and not any(ip in s for s in dhcp):
                rows[ip] = [{"kind": "answers", "name": "unknown device", "note": ""}]
        blocked = set(rows) | {net.network_address, net.broadcast_address}
        size = free = 0
        for r in ranges:
            n = int(r.last) - int(r.first) + 1
            reserved = sum(min(int(x.last), int(r.last)) - max(int(x.first), int(r.first)) + 1
                           for x in spans if x.overlaps(r))
            size += n
            free += n - reserved - sum(1 for ip in blocked if ip in r and not any(ip in x for x in spans))
        first = next(self._free(subnet, blocked), None)
        return {**subnet.model_dump(mode="json"), "netmask": str(net.netmask),
                "usage": {"size": size, "used": size - free, "free": free, "next": str(first) if first else None},
                "scan": scan, "addresses": [
                    {"address": str(ip), "uses": rows[ip], "in_range": any(ip in r for r in ranges),
                     "in_dhcp": any(ip in r for r in dhcp), "problem": _problem(ip, rows[ip], dhcp)}
                    for ip in sorted(rows)]}

    def _free(self, subnet: Subnet, taken: set[IPv4Address]) -> Iterator[IPv4Address]:
        spans = _parsed([r.address for r in subnet.reserved])
        for r in _parsed(subnet.ranges):
            for n in range(int(r.first), int(r.last) + 1):
                ip = IPv4Address(n)
                if ip not in taken and subnet.is_host(ip) and not any(ip in s for s in spans):
                    yield ip

    def next_free(self, subnet: Subnet, count: int = 1, exclude: Iterable[IPv4Address] = ()
                  ) -> tuple[list[IPv4Address], list[IPv4Address]]:
        """(the next free addresses, the ones left out because something answered on them)."""
        if not subnet.ranges:
            raise IpamError(f"subnet {subnet.id} has no range to assign from: add one, or give the address yourself")
        taken = set(self.uses(self.proxmox(fresh=True))) | set(exclude)
        if subnet.gateway:
            taken.add(IPv4Address(subnet.gateway))
        taken |= {ip for t in (self._scan_of(subnet) or {}).get("found", []) if (ip := ip_of(t))}
        free, got, busy = self._free(subnet, taken), [], []
        while len(got) < count:
            batch = [ip for _, ip in zip(range(max(8, count)), free, strict=False)]
            if not batch:
                why = f"; on {len(busy)} more something answers although nothing in Proxer uses them" if busy else ""
                raise IpamError(f"subnet {subnet.id} has no free address left in {', '.join(subnet.ranges)}{why}", 409)
            alive = answering(batch)
            busy += [ip for ip in batch if ip in alive]
            got += [ip for ip in batch if ip not in alive]
        got = got[:count]
        return got, [ip for ip in busy if ip < got[-1]]

    def scan(self, subnet: Subnet) -> dict:
        """Ask every address of the subnet once and keep what answered. Those are not assigned."""
        net = subnet.network
        if net.is_global:
            raise IpamError(f"{net} is a public network: Proxer scans private ones only")
        if net.num_addresses > MAX_SCAN:
            raise IpamError(f"{net} is too large for a scan (at most {MAX_SCAN} addresses)")
        found = answering(net.hosts())
        scan = {"cidr": subnet.cidr, "at": time.time(), "found": [str(ip) for ip in sorted(found)]}
        self.store.save_subnet_scan(subnet.id, scan)
        return scan

    # --- a machine's cards ----------------------------------------------------------------------------
    def subnet(self, subnet_id: str) -> Subnet:
        try:
            s = self.store.get_subnet(subnet_id)
        except Exception as e:  # noqa: BLE001 - a hand-edited file
            raise IpamError(f"subnets/{subnet_id}.yaml does not load: {' '.join(str(e).split())[:300]}") from None
        if s is None:
            raise IpamError(f"no subnet '{subnet_id}'", 404)
        return s

    def fill(self, vm: VM, old: VM | None = None) -> None:
        """Turn ``subnet`` of the machine's cards into address, gateway, bridge and VLAN (in place). A card
        that already has an address in the subnet, in ``vm`` or in ``old``, keeps it."""
        given = set(static_ips(vm))
        for i, n in enumerate(vm.networks):
            if not n.subnet:
                continue
            try:
                s = self.subnet(n.subnet)
            except IpamError as e:
                raise IpamError(f"network card {i}: {e}") from None  # 422: it is the request that is wrong
            n.subnet, n.bridge, n.vlan = None, s.bridge, s.vlan
            if n.mode == "dhcp" and "mode" in n.model_fields_set and not n.address:
                n.gateway = None
                continue  # DHCP in this network was asked for
            n.mode = "static"
            before = old.networks[i] if old and i < len(old.networks) else None
            if not n.address and before and before.mode == "static" and (ip := ip_of(before.address)) \
                    and ip in s.network and ip not in given:
                n.address = before.address
            if n.address:
                if not s.is_host(IPv4Interface(n.address).ip):
                    raise IpamError(f"network card {i}: {n.address} is not an address of the subnet {s.id} "
                                    f"({s.cidr}); leave the address out to get a free one")
            else:
                found, busy = self.next_free(s, exclude=given)
                n.address = f"{found[0]}/{s.network.prefixlen}"
                log.info("ipam: %s gets %s from the subnet %s%s", vm.name, found[0], s.id,
                         f" (something answers on {', '.join(map(str, busy))})" if busy else "")
            given.add(IPv4Interface(n.address).ip)
            gw = ip_of(n.gateway)
            if gw is None or gw not in s.network:
                own = str(IPv4Interface(n.address).ip) == s.gateway
                n.gateway = s.gateway if i == 0 and not own else None

    def check(self, vm: VM, old: VM | None) -> None:
        """Refuse an address the machine did not have before and that is a host's or reserved."""
        new = set(static_ips(vm)) - set(static_ips(old) if old else [])
        if not new:
            return
        for h in self.store.list_hosts():
            if ip_of(h.address) in new:
                raise IpamError(f"address {h.address} belongs to the physical host {h.name}")
        for s in self.store.list_subnets():
            for r in s.reserved:
                if hit := next((ip for ip in new if ip in AddressRange.parse(r.address)), None):
                    note = f" ({r.note})" if r.note else ""
                    raise IpamError(f"address {hit} is reserved in the subnet {s.id}{note}: release the reservation "
                                    f"first")

    # --- overview -----------------------------------------------------------------------------------------
    def overview(self) -> dict:
        proxmox = self.proxmox()
        uses, subnets = self.uses(proxmox), self.store.list_subnets()
        nets = [s.network for s in subnets]
        cards = [(vm, i, n) for vm in self.store.list_vms() for i, n in enumerate(vm.networks)
                 if n.mode == "static" and (ip := ip_of(n.address)) and not any(ip in net for net in nets)]
        return {"subnets": [self.describe(s, uses) for s in subnets], "broken": self.store.broken_subnets(),
                "outside": [{"machine": vm.name, "card": i, "address": n.address} for vm, i, n in cards],
                "suggestions": _suggestions(proxmox["networks"], [n for _, _, n in cards], nets),
                "proxmox": {"ok": proxmox["ok"], "error": proxmox["error"]}}

    def reserve(self, subnet: Subnet, note: str, address: str | None) -> str:
        """Add a reservation to ``subnet`` (in place, the caller saves it): the given address or range, or the next
        free address."""
        if address:
            span = AddressRange.parse(address)
            if clash := next((r for r in subnet.reserved if AddressRange.parse(r.address).overlaps(span)), None):
                raise IpamError(f"{clash.address} is already reserved{f' ({clash.note})' if clash.note else ''}", 409)
            for ip, who in self.uses().items():
                if ip in span and (u := next((u for u in who if u["kind"] in CLAIMS), None)):
                    raise IpamError(f"{ip} is already used by {u['name']}", 409)
        else:
            address = str(self.next_free(subnet)[0][0])
        subnet.reserved = [*subnet.reserved, Reservation(address=address, note=note)]
        Subnet(**subnet.model_dump())  # inside the network?
        return subnet.reserved[-1].address


def _parsed(texts: Iterable[str]) -> list[AddressRange]:
    return [AddressRange.parse(t) for t in texts]


def _url_ip(url: str | None) -> IPv4Address | None:
    try:
        return ip_of(urlsplit(url or "").hostname)
    except ValueError:
        return None


def _guest_ips(c: ProxmoxClient, row: dict) -> list[IPv4Address]:
    """The static addresses in a guest's configuration, and the ones it has now when it runs."""
    kind, node, vmid = row.get("type") or "qemu", row["node"], row["vmid"]
    ips: list[IPv4Address | None] = []
    try:
        config = c.get(f"/nodes/{node}/{kind}/{vmid}/config") or {}
        prefix = "net" if kind == "lxc" else "ipconfig"
        ips += [ip_of(parse_kv(str(v)).get("ip")) for k, v in config.items()
                if k.startswith(prefix) and k[len(prefix):].isdigit()]
    except ProxmoxError as e:
        log.debug("the configuration of %s cannot be read: %s", vmid, e)
    if row.get("status") == "running":
        # Addresses of Docker's own networks inside a guest are nobody's business here, but harmless: they
        # lie in no subnet.
        ips += [ip_of(ip) for ip in c.guest_ipv4(node, vmid, api=kind)]
    return list(dict.fromkeys(ip for ip in ips if ip))


def _problem(ip: IPv4Address, uses: list[dict], dhcp: list[AddressRange]) -> str | None:
    owners = {(u["kind"], u["name"]) for u in uses if u["kind"] in CLAIMS}
    if len(owners) > 1:
        return "used twice: " + ", ".join(sorted(name for _, name in owners))
    if any(ip in r for r in dhcp) and any(u["kind"] == "machine" for u in uses):
        return "a static address inside the DHCP range: the DHCP server could give it to another device"
    return None


def _suggestions(bridges: list[dict], cards: list[Network], known: list[IPv4Network]) -> list[dict]:
    """Networks that have no subnet yet: those of the node's bridges, then those of static cards."""
    out: list[dict] = []
    for s in [*bridges, *({"cidr": str(IPv4Interface(n.address).network), "gateway": n.gateway, "bridge": n.bridge,
                           "vlan": n.vlan} for n in cards if n.address)]:
        net = IPv4Network(s["cidr"])
        if 8 <= net.prefixlen <= 30 and not any(net.overlaps(k) for k in known):
            known = [*known, net]
            out.append(s)
    return out
