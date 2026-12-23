"""Routes of the subnets (/api/subnets): networks, their address ranges and who uses which address.
Registered by main.py. A machine gets an address by naming the subnet on its network card when it is saved."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from ipaddress import IPv4Address

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import auditlog
from .ipam import MAX_NEXT, Ipam, IpamError
from .models import AddressRange, Subnet
from .store import Change, Store


class ReserveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(min_length=1, max_length=200)  # what it is for
    address: str | None = None  # an address or a range; left out: the next free one


def register(app: FastAPI, *, store: Store, ipam: Ipam,
             commit: Callable[[Request, str], AbstractContextManager[Change]]) -> None:
    @app.get("/api/subnets")
    def list_subnets() -> dict:
        """Every subnet with the addresses in use, who uses them (``uses``: gateway, reserved, machine, host, proxmox =
        a guest that is not in the spec, node, seen = DHCP address of a machine, service, answers = an unknown
        device the last scan found), what is wrong (``problem``) and how full its ranges are (``usage``).
        ``outside``: static addresses of machines in no subnet; ``suggestions``: networks without a subnet."""
        return ipam.overview()

    @app.get("/api/subnets/{subnet_id}")
    def get_subnet(subnet_id: str) -> dict:
        return ipam.describe(ipam.subnet(subnet_id), ipam.uses())

    @app.put("/api/subnets/{subnet_id}")
    def put_subnet(subnet_id: str, subnet: Subnet, request: Request, create: bool = False) -> dict:
        """Create or change a subnet (one commit). No machine changes: each keeps the address in its file.
        ``?create=true`` answers 409 when the id exists."""
        if subnet.id != subnet_id:
            raise HTTPException(400, "id in path and body differ")
        with ipam.lock:
            exists = (store.subnets_dir / f"{subnet_id}.yaml").exists()
            if create and exists:
                raise HTTPException(409, f"a subnet '{subnet_id}' already exists")
            for other in store.list_subnets():
                if other.id != subnet_id and other.network.overlaps(subnet.network):
                    raise HTTPException(422, f"cidr: {subnet.cidr} overlaps the subnet {other.id} ({other.cidr})")
            with commit(request, f"proxer: {'update' if exists else 'add'} subnet {subnet_id}"):
                store.save_subnet(subnet)
        return get_subnet(subnet_id)

    @app.delete("/api/subnets/{subnet_id}")
    def delete_subnet(subnet_id: str, request: Request) -> dict:
        """Remove a subnet with its ranges and reservations. Machines keep their addresses."""
        with ipam.lock:
            with commit(request, f"proxer: remove subnet {subnet_id}"):
                if not store.delete_subnet(subnet_id):
                    raise HTTPException(404, "subnet not found")
            store.save_subnet_scan(subnet_id, None)
        return {"ok": True}

    @app.get("/api/subnets/{subnet_id}/next")
    def next_address(subnet_id: str, count: int = 1, exclude: str = "") -> dict:
        """The next free addresses of the subnet's ranges, with what a network card needs. Each was asked whether
        something answers on it; ``answered`` lists the ones left out for that. Nothing is kept for the
        caller: a machine or a reservation has to be saved. ``exclude``: addresses to leave out, comma-separated."""
        if not 1 <= count <= MAX_NEXT:
            raise HTTPException(422, f"count: 1 to {MAX_NEXT}")
        subnet = ipam.subnet(subnet_id)
        try:
            skip = [IPv4Address(x.strip()) for x in exclude.split(",") if x.strip()]
        except ValueError:
            raise HTTPException(422, "exclude: IPv4 addresses, comma-separated") from None
        found, busy = ipam.next_free(subnet, count, skip)
        return {"addresses": [f"{ip}/{subnet.network.prefixlen}" for ip in found], "gateway": subnet.gateway,
                "bridge": subnet.bridge, "vlan": subnet.vlan, "answered": [str(ip) for ip in busy]}

    @app.post("/api/subnets/{subnet_id}/reservations", status_code=201)
    def reserve(subnet_id: str, body: ReserveIn, request: Request) -> dict:
        """Reserve an address or a range for something Proxer does not manage (one commit). Without ``address``
        the next free one is taken; the answer names it."""
        with ipam.lock:
            subnet = ipam.subnet(subnet_id)
            try:
                address = ipam.reserve(subnet, body.note, body.address)
            except ValueError as e:  # not an address, or outside the network
                raise HTTPException(422, _reason(e)) from None
            auditlog.note(f"{subnet_id}: {address}")
            with commit(request, f"proxer: reserve {address} in subnet {subnet_id}"):
                store.save_subnet(subnet)
        return {"address": address, "note": body.note, "netmask": str(subnet.network.netmask),
                "prefix": subnet.network.prefixlen, "gateway": subnet.gateway}

    @app.delete("/api/subnets/{subnet_id}/reservations/{address}")
    def release(subnet_id: str, address: str, request: Request) -> dict:
        """Remove a reservation, named by its address or range as it is listed."""
        with ipam.lock:
            subnet = ipam.subnet(subnet_id)
            try:
                wanted = str(AddressRange.parse(address))
            except ValueError as e:
                raise HTTPException(422, str(e)) from None
            kept = [r for r in subnet.reserved if r.address != wanted]
            if len(kept) == len(subnet.reserved):
                raise IpamError(f"{wanted} is not reserved in the subnet {subnet_id}", 404)
            subnet.reserved = kept
            with commit(request, f"proxer: release {wanted} in subnet {subnet_id}"):
                store.save_subnet(subnet)
        return {"ok": True}

    @app.post("/api/subnets/{subnet_id}/scan")
    def scan_subnet(subnet_id: str) -> dict:
        """Ask every address of the subnet once (ping, ARP, TCP 22/80/443; a few seconds) and remember what
        answered: unknown devices show up in ``addresses`` and are not assigned. Private networks up to 1024
        addresses."""
        ipam.scan(ipam.subnet(subnet_id))
        return get_subnet(subnet_id)


def _reason(e: ValueError) -> str:
    errors = getattr(e, "errors", None)
    return "; ".join(str(x["msg"]) for x in errors()) if errors else str(e)
