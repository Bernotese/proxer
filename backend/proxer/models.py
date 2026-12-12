"""Desired-state models. These are what the UI edits and what lives in spec/*.yaml."""
from __future__ import annotations

import ipaddress
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

NAME_RE = re.compile(r"^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$")


class Disk(BaseModel):
    size_gb: int = Field(32, ge=1, le=65536)
    storage: str | None = None  # falls back to settings.default_storage


class Network(BaseModel):
    bridge: str | None = None  # falls back to settings.default_bridge
    vlan: int | None = Field(None, ge=1, le=4094)
    mode: Literal["dhcp", "static"] = "dhcp"
    address: str | None = None  # CIDR, e.g. 192.168.1.50/24
    gateway: str | None = None

    @field_validator("address")
    @classmethod
    def _address(cls, v: str | None) -> str | None:
        if not v:
            return None
        v = v.strip()
        if "/" not in v:
            raise ValueError("needs a prefix length, e.g. 192.168.1.50/24")
        try:
            ipaddress.IPv4Interface(v)
        except ValueError as e:
            raise ValueError(f"not an IPv4 address in CIDR form: {v}") from e
        return v

    @field_validator("gateway")
    @classmethod
    def _gateway(cls, v: str | None) -> str | None:
        if not v:
            return None
        try:
            ipaddress.IPv4Address(v.strip())
        except ValueError as e:
            raise ValueError(f"not an IPv4 address: {v}") from e
        return v.strip()


class AppSelection(BaseModel):
    """An app from the catalog, turned into an Ansible role on the VM."""
    id: str
    vars: dict[str, Any] = Field(default_factory=dict)


class VM(BaseModel):
    name: str
    description: str = ""
    node: str | None = None  # falls back to settings.default_node
    vmid: int | None = Field(None, ge=100, le=999999999)
    template: str = "debian-12"  # key into settings.templates
    cores: int = Field(2, ge=1, le=512)
    memory_mb: int = Field(2048, ge=128)
    disk: Disk = Field(default_factory=Disk)
    network: Network = Field(default_factory=Network)
    user: str = "proxer"
    ssh_keys: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    started: bool = True
    apps: list[AppSelection] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError("must start with a letter; lowercase letters, digits and dashes; max 63 chars")
        return v

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        return [t.strip().lower() for t in v if t.strip()]


class Template(BaseModel):
    """A cloud-init ready template VM on Proxmox that new VMs are cloned from."""
    label: str
    vmid: int
    node: str | None = None


class Settings(BaseModel):
    proxmox_endpoint: str = "https://proxmox.local:8006/"
    proxmox_insecure: bool = True
    default_node: str = "pve"
    default_storage: str = "local-lvm"
    default_bridge: str = "vmbr0"
    ansible_user: str = "proxer"
    default_ssh_keys: list[str] = Field(default_factory=list)
    templates: dict[str, Template] = Field(
        default_factory=lambda: {
            "debian-12": Template(label="Debian 12 (cloud-init)", vmid=9000),
            "ubuntu-24.04": Template(label="Ubuntu 24.04 (cloud-init)", vmid=9001),
        }
    )
