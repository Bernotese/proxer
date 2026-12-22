"""Reading the strings a Proxmox config is made of: ``key=value`` lists, disk sizes, tags, MAC addresses."""
from __future__ import annotations

import ipaddress
import re
from typing import Any

COPY_TAG = "proxer-restore-test"  # instead of `proxer` on the copy a restore test makes (restoretest.py)
COPY_IDS = range(99000, 99100)  # the VM IDs of these copies


def parse_kv(value: str) -> dict[str, str]:
    """'virtio=AA:BB,bridge=vmbr0,tag=5' -> {'virtio': 'AA:BB', 'bridge': 'vmbr0', 'tag': '5'}"""
    out: dict[str, str] = {}
    for i, part in enumerate(str(value or "").split(",")):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
        elif part:
            out[f"_{i}"] = part.strip()  # e.g. the volume in a disk string
    return out


def size_gb(disk: str) -> int:
    m = re.search(r"(?:^|,)size=(\d+(?:\.\d+)?)([KMGT]?)", disk or "")
    if not m:
        return 0
    n, unit = float(m.group(1)), m.group(2) or "G"
    return int(round(n * {"K": 1 / 1024 ** 2, "M": 1 / 1024, "G": 1, "T": 1024}[unit]))


def tags_of(value: Any) -> list[str]:
    return sorted({t for t in re.split(r"[;, ]+", str(value or "")) if t})


def normalize_ipconfig(value: str) -> str:
    kv = parse_kv(value or "ip=dhcp")
    ip = kv.get("ip", "dhcp")
    if ip not in ("dhcp", "manual"):
        try:
            ip = str(ipaddress.IPv4Interface(ip))
        except ValueError:
            pass
    return f"ip={ip}" + (f",gw={kv['gw']}" if kv.get("gw") else "")


NET_MODELS = ("virtio", "e1000", "e1000e", "rtl8139", "vmxnet3")


def nic_mac(value: str) -> str | None:
    """The MAC address in a net<i> string of a VM (virtio=<mac>) or a container (hwaddr=<mac>)."""
    kv = parse_kv(value)
    mac = kv.get("macaddr") or kv.get("hwaddr") or next((kv[m] for m in NET_MODELS if kv.get(m)), None)
    return mac.upper() if mac else None
