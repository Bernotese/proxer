"""LXC containers: what differs from a VM. Plan, apply and all safety rules are those of :mod:`.vms`.

* **Config.** One ``net<i>`` string holds card and address, volumes are ``mp<i>``, the root disk is
  ``rootfs``. The plan compares the same fields as for a VM, so ``net<i>`` and ``ipconfig<i>`` are taken
  apart here and put together again on a write.
* **Templates.** A container is made from a system template of Proxmox (``debian-13-standard``), not from an
  image Proxer built. The list comes from Proxmox's own signed index (``aplinfo``), and so does the SHA-512
  the download is checked with. Proxer loads the file into the shared storage itself, like a cloud image,
  so its token needs no right to change what is on a storage.
* **Volumes** are known by their mount point, not by their number: they are added and grown, never removed
  or moved.
* **Login.** There is no cloud-init. Proxmox puts the SSH keys into root's account when it creates the
  container; :func:`ensure_login` then sets up the user of the spec, with the script physical hosts use.

New containers are always unprivileged. ``nesting`` is the only feature Proxmox lets an API token set.
"""
from __future__ import annotations

import logging
import os
import re
import shlex
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..models import VM, Host, Settings, Volume
from ..proxmox import ProxmoxClient, ProxmoxError
from . import EngineError, Reporter
from .download import fetch
from .hosts import SUPPORTED_OS, bootstrap_script
from .pveconf import nic_mac, normalize_ipconfig, parse_kv, size_gb
from .ssh import Connection

if TYPE_CHECKING:
    from .vms import Change

log = logging.getLogger(__name__)

CONTAINER_TAG = "proxer-ct"  # next to `proxer` on every container Proxer manages (vms.is_managed)
VOLUME_SLOT = re.compile(r"^mp(\d+)$")
REBOOT_FIELDS = {"name", "nesting"}  # the rest Proxmox changes on a running container
TEMPLATE_RE = re.compile(r"^(?P<id>(?P<os>[a-z]+)-(?P<os_version>[0-9.]+)-standard)_(?P<version>[0-9][0-9A-Za-z.+~-]*)"
                         r"_amd64\.tar\.(zst|gz|xz)$")
TEMPLATE_ID_RE = re.compile(rf"^({'|'.join(SUPPORTED_OS)})-[0-9.]+-standard\Z")
# The parts of net<i> Proxer writes; everything else in it (rate, mtu, ip6, ...) stays.
_NET_OWN = {"name", "bridge", "hwaddr", "ip", "gw", "tag", "firewall", "type"}


# --- config --------------------------------------------------------------------------------------
def volume_mount(key: str | None) -> str | None:
    """'/srv' for the plan field ``volume:/srv``, else None."""
    return key[len("volume:"):] if (key or "").startswith("volume:") else None  # type: ignore[index]


def _volumes(config: dict) -> dict[str, str]:
    """Mount point -> slot of every volume on a storage. A bind mount of a host folder is none."""
    out = {}
    for key in sorted(k for k in config if VOLUME_SLOT.match(k)):
        value = str(config[key])
        if not value.startswith("/") and (mount := parse_kv(value).get("mp")):
            out[mount.rstrip("/")] = key
    return out


def volume_slot(config: dict, mount: str) -> str | None:
    return _volumes(config).get(mount)


def _features(config: dict) -> dict[str, str]:
    return parse_kv(config.get("features", ""))


def desired(vm: VM) -> dict[str, Any]:
    assert vm.container
    return {"swap": vm.container.swap_mb, "nesting": vm.container.nesting,
            **{f"volume:{v.mount}": v.size_gb for v in vm.container.volumes}}


def actual(config: dict) -> dict[str, Any]:
    return {"name": config.get("hostname"),
            "cores": int(config.get("cores") or 0),  # 0: no limit
            "memory": int(config.get("memory") or 512), "swap": int(config.get("swap") or 0),
            "nesting": _features(config).get("nesting") == "1",
            **{f"volume:{mount}": size_gb(config[key]) for mount, key in _volumes(config).items()}}


def net_address(value: str) -> str:
    """The address part of net<i>, in the form a VM has as ipconfig<i>."""
    kv = parse_kv(value)
    return normalize_ipconfig(f"ip={kv.get('ip') or 'manual'}" + (f",gw={kv['gw']}" if kv.get("gw") else ""))


def net_value(current: str, net: str, address: str, index: int) -> str:
    have, want, ip = parse_kv(current), parse_kv(net), parse_kv(address)
    parts = {"name": have.get("name") or f"eth{index}", "bridge": want["bridge"],
             "hwaddr": want.get("macaddr") or nic_mac(current), "ip": ip.get("ip"), "gw": ip.get("gw"),
             "tag": want.get("tag"), "firewall": want.get("firewall", have.get("firewall")), "type": "veth"}
    keep = [p for p in str(current or "").split(",") if p and p.split("=", 1)[0] not in _NET_OWN]
    return ",".join([*(f"{k}={v}" for k, v in parts.items() if v), *keep])


def volume_value(v: Volume, s: Settings) -> str:
    return f"{v.storage or s.default_storage}:{v.size_gb},mp={v.mount},backup={int(v.backup)}"


def config_payload(changes: list[Change], config: dict, want: dict, vm: VM, s: Settings) -> dict[str, Any]:
    """Proxmox config fields for the 'update' changes of one container."""
    assert vm.container
    data: dict[str, Any] = {}
    delete: list[str] = []
    for c in changes:
        if c.kind != "update" or c.field is None:
            continue
        k = c.field
        if m := re.match(r"^(net|ipconfig)(\d+)$", k):
            i = int(m.group(2))
            if c.desired is None:
                delete.append(f"net{i}")
            else:
                data[f"net{i}"] = net_value(config.get(f"net{i}", ""), want[f"net{i}"], want[f"ipconfig{i}"], i)
        elif (mount := volume_mount(k)) is not None:
            used = {*config, *data}
            slot = next((f"mp{n}" for n in range(256) if f"mp{n}" not in used), None)
            volume = next((v for v in vm.container.volumes if v.mount == mount), None)
            if slot and volume:
                data[slot] = volume_value(volume, s)
        elif k == "name":
            data["hostname"] = want["name"]
        elif k in ("tags", "image"):
            data["tags"] = ";".join(want["tags"])
        elif k == "nesting":
            rest = {f: v for f, v in _features(config).items() if f != "nesting"}
            data["features"] = ",".join(f"{f}={v}" for f, v in {"nesting": int(want["nesting"]), **rest}.items())
        elif k == "description" and not want["description"]:
            delete.append("description")
        else:  # cores, memory, swap, onboot, description
            data[k] = want[k]
    if delete:
        data["delete"] = ",".join(dict.fromkeys(delete))
    return data


def create_payload(vm: VM, s: Settings, vmid: int, template: SystemTemplate, want: dict,
                   ssh_keys: list[str]) -> dict[str, Any]:
    assert vm.container and template.volid
    data = {
        "vmid": vmid, "ostemplate": template.volid, "hostname": vm.name, "cores": want["cores"],
        "memory": want["memory"], "swap": want["swap"], "unprivileged": True,
        "features": f"nesting={int(want['nesting'])}",
        "rootfs": f"{vm.disk.storage or s.default_storage}:{vm.disk.size_gb}",
        "onboot": want["onboot"], "description": want["description"] or None,
        "pool": s.proxmox_pool or None, "ssh-public-keys": "\n".join(ssh_keys) or None,
    }
    for i in range(len(vm.networks)):
        data[f"net{i}"] = net_value("", want[f"net{i}"], want[f"ipconfig{i}"], i)
    for i, v in enumerate(vm.container.volumes):
        data[f"mp{i}"] = volume_value(v, s)
    return data


# --- templates -------------------------------------------------------------------------------------
@dataclass(frozen=True)
class SystemTemplate:
    """One system template: the newest version of it that Proxmox offers or has."""
    id: str  # debian-13-standard: what the spec names
    os: str
    os_version: str
    version: str  # 13.1-2
    file: str
    volid: str | None = None  # set once the file is on a storage of the node
    url: str = ""
    sha512: str = ""


def _parse(file: str, **extra: str) -> SystemTemplate | None:
    m = TEMPLATE_RE.match(file)
    if not m or m["os_version"] not in SUPPORTED_OS.get(m["os"], {}).get("versions", []):
        return None  # another distribution: the modules and the login setup need Debian or Ubuntu
    return SystemTemplate(m["id"], m["os"], m["os_version"], m["version"], file, **extra)


def _newer(t: SystemTemplate) -> list[int]:
    return [int(x) for x in re.findall(r"\d+", t.version)]


def _template_storages(client: ProxmoxClient, node: str) -> list[str]:
    # In a cluster Proxmox also lists storages that are limited to other nodes, as not enabled.
    return sorted(str(x["storage"]) for x in client.get(f"/nodes/{node}/storage") or []
                  if x.get("storage") and "vztmpl" in str(x.get("content") or "").split(",")
                  and x.get("enabled", 1) not in (0, "0"))


def system_templates(client: ProxmoxClient, node: str) -> list[SystemTemplate]:
    """The Debian and Ubuntu system templates a container can be made from, by name. A newer version in the
    index wins over an older file on a storage."""
    found: list[SystemTemplate] = []
    try:
        for a in client.get(f"/nodes/{node}/aplinfo") or []:
            if a.get("section") == "system" and (t := _parse(str(a.get("template") or ""),
                                                             url=str(a.get("location") or ""),
                                                             sha512=str(a.get("sha512sum") or "").lower())):
                found.append(t)
    except ProxmoxError as e:
        log.warning("the template index of node %s is not readable: %s", node, e)
    for st in _template_storages(client, node):
        try:
            files = client.get(f"/nodes/{node}/storage/{st}/content", content="vztmpl") or []
        except ProxmoxError as e:
            log.debug("container templates on %s not readable: %s", st, e)
            continue
        for f in files:
            volid = str(f.get("volid") or "")
            t = _parse(volid.rsplit("/", 1)[-1], volid=volid)
            if t and "/" in volid:
                found = [x for x in found if x.file != t.file] + [t]
    best: dict[str, SystemTemplate] = {}
    for t in found:
        if t.id not in best or _newer(t) > _newer(best[t.id]):
            best[t.id] = t
    return [best[k] for k in sorted(best)]


def resolve_template(client: ProxmoxClient, name: str, node: str) -> SystemTemplate | str:
    """The template ``name`` stands for, or why there is none."""
    known = system_templates(client, node)
    if t := next((t for t in known if t.id == name), None):
        return t
    return (f"no container template '{name}' on {node} (there are: {', '.join(t.id for t in known)})" if known else
            f"no container template '{name}': Proxmox shows none on {node}. Run 'pveam update' on the host once")


_LOADING = threading.Lock()  # two runs that need the same template would write the same file


def fetch_template(client: ProxmoxClient, s: Settings, node: str, t: SystemTemplate, r: Reporter,
                   http: Any = None) -> SystemTemplate:
    """The template with its file on a storage of the node; downloads and verifies it when it is not."""
    if t.volid:
        return t
    waited = False
    if not _LOADING.acquire(blocking=False):
        r.log(f"… {t.id}: another run is downloading a container template, waiting for it")
        _LOADING.acquire()
        waited = True
    try:
        if waited:
            t = next((x for x in system_templates(client, node) if x.file == t.file and x.volid), t)
        return t if t.volid else _load_template(client, s, node, t, r, http)
    finally:
        _LOADING.release()


def _load_template(client: ProxmoxClient, s: Settings, node: str, t: SystemTemplate, r: Reporter,
                   http: Any) -> SystemTemplate:
    storages = _template_storages(client, node)
    folder = Path(s.storage_mount) / "template" / "cache"
    if s.proxer_storage in storages and folder.is_dir() and os.access(folder, os.W_OK):
        # The index names http:// addresses. What counts is the checksum, which came from Proxmox over TLS.
        if not t.url or not re.fullmatch(r"[0-9a-f]{128}", t.sha512):
            raise EngineError(f"{t.file}: Proxmox names no address and SHA-512 for it")
        url = re.sub(r"^http://download\.proxmox\.com/", "https://download.proxmox.com/", t.url)
        fetch(url, folder / t.file, "sha512", t.sha512, t.id, r, http, https_only=False)
        return replace(t, volid=f"{s.proxer_storage}:vztmpl/{t.file}")
    refused = ""
    for st in storages:  # only a token with Datastore.AllocateTemplate may do this
        try:
            r.log(f"… {t.id}: Proxmox is downloading {t.file} to {st}")
            client.wait_task(node, client.post(f"/nodes/{node}/aplinfo", storage=st, template=t.file), timeout=1800)
            return replace(t, volid=f"{st}:vztmpl/{t.file}")
        except ProxmoxError as e:
            refused = f" ({st}: {e})"
            log.info("container template %s not downloaded to %s by Proxmox: %s", t.file, st, e)
    if node != s.default_node:  # another node of a cluster: Proxer's own storage is on its own node only
        raise EngineError(f"container template {t.file} is not on node {node}. Load it once by hand there: pveam "
                          f"download <storage> {t.file}, on a storage Proxer may read. Proxer could not load it "
                          f"itself{refused}")
    raise EngineError(f"container template {t.file} is not on this node and Proxer has no place to put it{refused}. "
                      f"Run the host installer (proxer.sh) again: it lets the storage '{s.proxer_storage}' hold "
                      f"container templates. Or load it by hand on the host: pveam download <storage> {t.file}, on a "
                      f"storage Proxer may read")


# --- login --------------------------------------------------------------------------------------------
_ADD_KEYS = r"""
home="$(getent passwd {user} | cut -d: -f6)"
keys="$home/.ssh/authorized_keys"
if [ -L "$home/.ssh" ] || [ -L "$keys" ]; then echo "$keys is a link" >&2; exit 1; fi
while IFS= read -r k; do
  [ -n "$k" ] || continue
  grep -qxF -- "$k" "$keys" || printf '%s\n' "$k" >> "$keys"
done <<'PROXER_KEYS'
{keys}
PROXER_KEYS
"""


KEY_LINE = re.compile(r"^\S+ \S[^\r\n]*\Z")  # one line, so it cannot end the here-document below


# Proxmox's Debian 13 template enables both ssh.service and ssh.socket. They share port 22 until sshd is
# reloaded: then it cannot bind the port again and stays down. Where both are on, the service alone remains
# (Ubuntu enables only the socket, which works).
_ONE_SSHD = """if systemctl is-enabled --quiet ssh.service 2>/dev/null && systemctl is-enabled --quiet ssh.socket \\
    2>/dev/null; then
  systemctl disable --now ssh.socket && systemctl restart ssh.service
fi
"""


def ensure_login(conn: Connection, as_root: Callable[[], Connection], vm: VM, host: str, proxer_key: str | None,
                 ssh_keys: list[str], r: Reporter, wait: float = 0) -> bool:
    """Whether Proxer can log in as the user of the spec; sets that user up as root when it cannot yet.
    Asked before every run on a container, so a first attempt that failed is made up for later. ``wait``:
    seconds to keep trying while the container is still starting."""
    if conn.run("true", timeout=60).ok:
        if vm.user == "root":  # never set up below
            conn.run(_ONE_SSHD, timeout=60)
        return True
    if not proxer_key:
        r.log(f"! {vm.name}: Proxer has no SSH key, the login on the container cannot be set up")
        return False
    root = as_root()
    deadline = time.monotonic() + wait
    while True:
        res = root.run("true", timeout=60)
        # Refused is an answer; anything else can be a container that is not up yet.
        if res.ok or "permission denied" in res.err.lower() or time.monotonic() > deadline:
            break
        time.sleep(3)
    if not res.ok:
        why = (res.err.strip().splitlines() or ["no answer"])[-1][:200]
        r.log(f"! {vm.name}: no login as {vm.user} or root ({why}). Add Proxer's public key to root's "
              f"authorized_keys in the container")
        return False
    r.log(f"… {vm.name}: setting up the login '{vm.user}'")
    who = Host(name=vm.name, address=host, user=vm.user, ssh_port=vm.ssh_port)
    res = root.run(bootstrap_script(who, proxer_key), timeout=900)
    if res.ok and (more := [k for k in ssh_keys if KEY_LINE.match(k) and k.strip() != proxer_key.strip()]):
        res = root.run(_ADD_KEYS.format(user=shlex.quote(vm.user), keys="\n".join(more)), timeout=60)
    if res.ok:
        res = root.run(_ONE_SSHD, timeout=60)
    if res.ok and (again := conn.run("true", timeout=60)).ok:
        r.log(f"✔ {vm.name}: login '{vm.user}' is ready")
        return True
    last = ((res.err if not res.ok else again.err).strip().splitlines() or ["no message"])[-1][:200]
    r.log(f"✘ {vm.name}: the login '{vm.user}' could not be set up: {last}")
    return False


