"""Restore test: is a backup good enough to get the machine back?

The newest backup of a machine is restored as a copy next to it, on a bridge of its own that leads nowhere
(``BRIDGE``: no port, no address). The copy starts there with the name, addresses and MAC addresses of the
original, so nothing in it notices the move, and nobody else can see it. Proxer reaches it through a second
network card of its own container (``CARD``) by the IPv6 link-local address that follows from the MAC address.
Then it asks what a person would: does it start, are the disks mounted, do the services and databases answer?
At the end the copy is deleted, and a report stays (proxer/restoretests.py).

What keeps this safe:

- The original is not touched, only read. The backup neither.
- A copy gets a VM ID from ``COPY_IDS`` and the test's id as its description from the first moment on, and the tag
  ``proxer-restore-test`` instead of ``proxer``. Only a guest with all of these is ever deleted here (``remove_copy``).
- Before the copy starts its configuration is read back. Every network card has to be on the test bridge and every
  disk has to be one of its own, or it is deleted without having run.
- A backup with a device of the host in it (passthrough, bind mounts, ...) is not restored at all.

What differs in the copy because it has no network is not blamed on the backup: such a check is ``skipped``.
"""
from __future__ import annotations

import ipaddress
import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..models import VM, Host
from ..proxmox import ProxmoxClient, ProxmoxError
from . import EngineError, Reporter, cancelled
from .pveconf import COPY_IDS, NET_MODELS, nic_mac, parse_kv, size_gb, tags_of
from .pveconf import COPY_TAG as TAG
from .servicechecks import ask_all
from .ssh import Connection
from .survey import ENGINES, survey
from .updates import sections
from .vms import DISK_KEYS, api_of

if TYPE_CHECKING:
    from .service import Engine

log = logging.getLogger(__name__)

BRIDGE = "vmbrtest"
CARD = "restore0"
CARD_PATH = Path("/sys/class/net") / CARD  # tests put another path here
RESTORE_TIMEOUT = 24 * 3600
SETTLE = 180  # seconds a started copy gets until its services have to answer
POLL = 2.0
PROGRESS_EVERY = 60.0
SPARE_MEMORY = 512 << 20
MIN_FREE = 0.05  # of the storage; a restore that gets below it is stopped
THICK = {"lvm", "iscsi", "iscsidirect"}  # storages that take the whole size of a disk at once
PROGRESS = re.compile(r"^\s*(?:INFO:\s*)?(progress \d+%.*|\d+% .*)$")
OF_VM = re.compile(r"(?:backup/|vzdump-)(vm|qemu|ct|lxc)[/-]")
CT_DISK = re.compile(r"^(rootfs|mp\d+)$")
# What only root may restore, because it reaches into the host.
HOST_KEYS = re.compile(r"^(args|hookscript|hostpci\d+|virtiofs\d+|ivshmem|dev\d+|lxc\..*)$")


class NotCarriedOut(EngineError):
    """The test could not be done. That says nothing about the backup."""


class LostSight(NotCarriedOut):
    """Proxmox does not answer any more: nobody knows how its task ended."""


class NotTheCopy(EngineError):
    """The guest with the copy's VM ID is another one: Proxer never deletes it, so there is nothing to try again."""
    final = True


# --- the backup and its configuration ---------------------------------------------------------------------
def parse_config(text: str) -> dict[str, str]:
    """The configuration inside a backup, without its snapshots."""
    out: dict[str, str] = {}
    for line in str(text or "").splitlines():
        if line.startswith("["):
            break
        key, sep, value = line.partition(":")
        if sep and not line.startswith("#"):
            out[key.strip()] = value.strip()
    return out


def refusal(cfg: dict[str, str], container: bool) -> str | None:
    """Why a copy of this machine cannot be made without root on the host, or None."""
    for key, value in cfg.items():
        kv = parse_kv(value)
        first = kv.get("_0", "")
        if HOST_KEYS.match(key):
            return f"it uses {key}, which reaches into the Proxmox host"
        if re.match(r"^usb\d+$", key) and first != "spice":
            return "it has a USB device of the host"
        if re.match(r"^(serial|parallel)\d+$", key) and value.startswith("/"):
            return f"it has a port of the host ({key})"
        source = kv.get("file") or kv.get("volume") or first
        if (DISK_KEYS.match(key) or CT_DISK.match(key)) and source.startswith("/"):
            return f"it has a disk or folder of the host ({key})"
    if container and cfg.get("unprivileged") != "1":
        return "it is a privileged container"
    return None


def disks(cfg: dict[str, str], container: bool) -> dict[str, dict[str, str]]:
    """The disks of a machine without CD drives: {key: its parsed value}."""
    out = {}
    for key, value in cfg.items():
        kv = parse_kv(value)
        if (CT_DISK if container else DISK_KEYS).match(key) and kv.get("media") != "cdrom" \
                and kv.get("_0", kv.get("file")) != "none":
            out[key] = kv
    return out


def left_out(cfg: dict[str, str], container: bool, keys: bool = False) -> list[str]:
    """The disks a backup does not hold, because Proxmox leaves them out by their own setting. ``keys``: their names
    in the configuration instead of a text."""
    out = []
    for key, kv in disks(cfg, container).items():
        if container and key != "rootfs" and kv.get("backup") != "1":
            out.append(key if keys else f"the volume at {kv.get('mp', '?')} ({key})")
        elif not container and kv.get("backup") in ("0", "no", "off"):
            out.append(key if keys else f"the disk {key} ({kv.get('size', 'size unknown')})")
    return out


def find_backup(c: ProxmoxClient, node: str, vm: VM, want: str | None, storages: dict[str, dict]) -> dict[str, Any]:
    """The backup ``want`` (a volume ID) of a machine, or its newest one, on the ``storages`` of this node."""
    found, unread = [], []
    for name, s in storages.items():
        if "backup" not in str(s.get("content") or "").split(",") or s.get("enabled", 1) in (0, "0"):
            continue
        try:
            rows = c.get(f"/nodes/{node}/storage/{name}/content", content="backup", vmid=vm.vmid) or []
        except ProxmoxError as e:
            unread.append(f"{name}: {e}")
            continue
        for b in rows:
            kind = OF_VM.search(str(b.get("volid") or ""))
            if b.get("vmid") and int(b["vmid"]) == vm.vmid and b.get("ctime") and kind \
                    and (kind[1] in ("ct", "lxc")) == vm.is_container:
                found.append({"volid": str(b["volid"]), "time": float(b["ctime"]), "storage": name,
                              "size": b.get("size"), "verified": (b.get("verification") or {}).get("state")})
    found = [b for b in found if not want or b["volid"] == want]
    if not found:
        raise NotCarriedOut(("no such backup of this machine" if want else
                             "there is no backup of it that this node can read")
                            + (f" ({'; '.join(unread)})" if unread else ""))
    return max(found, key=lambda b: b["time"])


def follow_restore(c: ProxmoxClient, node: str, upid: str, r: Reporter, stop: Callable[[], str | None] | None) -> None:
    """Wait for the task of a restore, with a progress line now and then. ``stop``: asked every few seconds, a
    reason ends the task. None: the task is never ended, and while Proxmox does not answer this waits on until the run
    is cancelled. Raises when the restore did not work."""
    path = f"/nodes/{node}/tasks/{upid}"
    began = shown = time.monotonic()
    misses = 0
    while True:
        try:
            state = c.get(f"{path}/status") or {}
            misses = 0
        except ProxmoxError as e:
            misses += 1
            if misses >= 30:
                if stop or cancelled(r) or not str(e).startswith("cannot reach"):
                    raise LostSight(f"lost sight of the restore: {e}") from None
                if misses == 30:
                    r.log(f"! {e}. The restore may still run there: waiting (a cancel ends the waiting only)")
            state = {}
        if state.get("status") == "stopped":
            break
        now = time.monotonic()
        why = None if stop is None else "it took more than a day" if now - began > RESTORE_TIMEOUT else stop()
        if why:
            c.delete(path)
            raise NotCarriedOut(f"the restore was stopped: {why}" if why != "cancelled" else why)
        if now - shown >= PROGRESS_EVERY:
            shown = now
            lines = [m[1] for x in c.task_log_tail(node, upid, 5).splitlines() if (m := PROGRESS.match(x))]
            if lines:
                r.log(f"    {lines[-1]}")
        time.sleep(POLL)
    status = str(state.get("exitstatus") or "")
    if status == "OK" or status.startswith("WARNINGS"):
        return
    text = c.task_log_tail(node, upid)
    if "Permission check failed" in status + text:
        raise NotCarriedOut(f"Proxmox refused the restore: {status}. Proxer needs the rights of the backup setup "
                            "(page Backups)")
    errors = [x for x in text.splitlines() if "error" in x.lower()]
    raise EngineError(f"the backup could not be restored: {(errors or [status])[-1][:300]}")


def moved_card(value: str, container: bool) -> str:
    """A network card on the test bridge. MAC address and container addresses stay, because the guest's own
    settings go by them; VLAN, firewall and speed limit do not."""
    kv = parse_kv(value)
    if container:
        keep = {k: kv[k] for k in ("hwaddr", "ip", "gw", "ip6", "gw6") if kv.get(k)}
        return ",".join([f"name={kv.get('name', 'eth0')}", f"bridge={BRIDGE}", *(f"{k}={v}" for k, v in keep.items())])
    model = next((m for m in NET_MODELS if m in kv), kv.get("model") or "virtio")
    mac = nic_mac(value)
    return f"{model}={mac},bridge={BRIDGE}" if mac else f"{model},bridge={BRIDGE}"


def link_local(mac: str) -> str:
    """The IPv6 address a network card gives itself (EUI-64)."""
    b = [int(x, 16) for x in mac.split(":")]
    b = [b[0] ^ 2, *b[1:3], 0xFF, 0xFE, *b[3:]]
    return str(ipaddress.IPv6Address(bytes([0xFE, 0x80, *[0] * 6, *b])))


def memory_mb(cfg: dict[str, str]) -> int:
    kv = parse_kv(cfg.get("memory") or "512")
    m = re.match(r"\d+", kv.get("current") or kv.get("_0") or "512")
    return int(m.group()) if m else 512


def bridge_problem(c: ProxmoxClient, node: str) -> str | None:
    """What is wrong with the test bridge, or None."""
    row = next((x for x in c.get(f"/nodes/{node}/network") or [] if x.get("iface") == BRIDGE), None)
    if row is None:
        return f"the test network is not set up: {node} has no bridge {BRIDGE}"
    if str(row.get("bridge_ports") or "").split() not in ([], ["none"]) or row.get("ovs_ports"):
        return f"the bridge {BRIDGE} is connected to a network card, so a copy would reach the real network"
    if row.get("cidr") or row.get("address") or row.get("cidr6") or row.get("address6"):
        return f"the bridge {BRIDGE} has an address, so a copy would reach the Proxmox host"
    return None


def network_problem(c: ProxmoxClient, node: str) -> str | None:
    if problem := bridge_problem(c, node):
        return problem
    return None if CARD_PATH.exists() else \
        f"the test network is not set up: Proxer's container has no network card {CARD} on {BRIDGE}"


# --- the copy ---------------------------------------------------------------------------------------------
def remove_copy(engine: Engine, rep: dict[str, Any]) -> None:
    """Stop and delete the copy of a test. Refuses whatever is not provably that copy."""
    copy = rep.get("copy")
    if not copy:
        return
    vmid, node, base = int(copy["vmid"]), copy["node"], f"/nodes/{copy['node']}/{copy['api']}/{copy['vmid']}"
    c = engine.client()
    try:
        if copy.get("task"):  # the restore itself may still run
            path = f"/nodes/{node}/tasks/{copy['task']}"
            try:
                if (c.get(f"{path}/status") or {}).get("status") == "running":
                    c.delete(path)
                    _wait_stopped(c, path)
            except ProxmoxError as e:  # Proxmox forgets old tasks
                log.debug("restore test %s: task state unknown: %s", rep["id"], e)
        row = next((x for x in c.get("/cluster/resources", type="vm") or [] if int(x.get("vmid") or 0) == vmid), None)
        if row is None:
            _forget(engine, rep)
            return None
        cfg = c.get(f"{base}/config") or {}
        if vmid not in COPY_IDS or rep["id"] not in str(cfg.get("description") or "") \
                or any(vm.vmid == vmid for vm in engine.store.list_vms()):
            if not copy.get("task"):  # Proxmox refused the restore, because somebody else has this VM ID now
                return None
            raise NotTheCopy(f"the machine with the VM ID {vmid} is not the copy of this test: it is left alone, "
                             "delete it in Proxmox if it is one")
        if (c.get(f"{base}/status/current") or {}).get("status") == "running":
            c.wait_task(node, c.post(f"{base}/status/stop"), timeout=300)
        if cfg.get("protection") in (1, "1"):
            c.put(f"{base}/config", delete="protection")
        c.wait_task(node, c.delete(base, purge=1), timeout=900)
        _forget(engine, rep)
    finally:
        c.close()


def _forget(engine: Engine, rep: dict[str, Any]) -> None:
    """Host key and shared connection of a copy: the next one can have the same VM ID and address."""
    copy, vm = rep["copy"], engine.store.try_vm(rep["machine"])
    if copy.get("address") and vm:
        conn = engine.connect(vm.model_copy(update={"vmid": copy["vmid"]}), copy["address"])
        if unshare := getattr(conn, "unshare", None):
            unshare("exit")
    (engine.store.state_dir / "ssh" / "known_hosts" / f"{rep['machine']}-{rep['copy']['vmid']}").unlink(missing_ok=True)


def _wait_stopped(c: ProxmoxClient, path: str) -> None:
    for _ in range(60):
        if (c.get(f"{path}/status") or {}).get("status") != "running":
            return
        time.sleep(POLL)


# --- what is asked in the copy ----------------------------------------------------------------------------
PROBE = r'''
export LC_ALL=C
echo "@@state"
[ "$1" = 0 ] || timeout "$1" systemctl is-system-running --wait 2>/dev/null </dev/null | head -n1
echo "@@ips"
hostname -I 2>/dev/null | tr ' ' '\n'
echo "@@failed"
systemctl list-units --failed --plain --no-legend --full 2>/dev/null </dev/null | awk '{print $1}' | head -n 50 |
while read -r u; do
  deps=" $(systemctl show -p After -p Requires -p Wants -p TriggeredBy --value -- "$u" </dev/null | tr '\n' ' ') "
  case "$deps" in
    *" network-online.target "*|*" remote-fs-pre.target "*|*.timer\ *) echo "1 $u" ;;
    *) echo "0 $u" ;;
  esac
done
echo "@@mounts"
findmnt --fstab -rn -o FSTYPE,TARGET,OPTIONS 2>/dev/null | head -n 100 | while read -r f t o; do
  t=$(printf '%b' "$t")
  case "$t" in /*) ;; *) continue ;; esac
  case ",$o," in *,noauto,*) continue ;; esac
  if findmnt -rn --mountpoint "$t" >/dev/null 2>&1 </dev/null; then echo "$f yes $t"; else echo "$f no $t"; fi
done
if command -v docker >/dev/null 2>&1; then
  echo "@@docker"
  if timeout 60 docker info >/dev/null 2>&1 </dev/null; then
    echo "engine up"
    fmt='{{.State.Status}} {{or .HostConfig.RestartPolicy.Name "no"}} '
    fmt="$fmt"'{{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}} {{.Name}}'
    ids=$(docker ps -aq </dev/null | head -n 200)
    [ -z "$ids" ] || docker inspect --format "$fmt" $ids </dev/null
  else echo "engine down"; fi
fi
true
'''
REMOTE_FS = re.compile(r"^(nfs4?|cifs|smb3?|ceph|glusterfs|fuse\..*|davfs|9p)$")


def probe(conn: Connection, wait: int = 0) -> dict[str, Any]:
    """The state of a guest: units that failed, mounts of its fstab, Docker containers. Reads only."""
    r = conn.run(f"set -- {int(wait)}\n{PROBE}", timeout=wait + 240)
    if not r.ok:
        raise EngineError((r.err.strip().splitlines() or ["the machine did not answer"])[-1][:200])
    sec = sections(r.out)
    box = []
    for ln in sec.get("docker", [])[1:]:
        if len(f := ln.split(" ", 3)) == 4:
            box.append({"status": f[0], "restart": f[1], "health": f[2], "name": f[3].lstrip("/")[:128]})
    return {
        "state": next(iter(sec.get("state") or []), "").strip(),
        "ips": {x.strip() for x in sec.get("ips", []) if x.strip()},
        "failed": {u: need == "1" for need, _, u in (ln.partition(" ") for ln in sec.get("failed", [])) if u},
        "mounts": [tuple(ln.split(" ", 2)) for ln in sec.get("mounts", []) if ln.count(" ") >= 2],
        "docker": None if "docker" not in sec else "engine up" in sec["docker"], "containers": box}


def container_problem(b: dict[str, str]) -> str | None:
    if b["status"] == "running":
        return {"unhealthy": "its health check fails",
                "starting": "its health check has not answered yet"}.get(b["health"])
    return f"it is {b['status']}" if b["restart"] in ("always", "unless-stopped") else None


def judge(found: dict[str, Any], original: Callable[[], dict[str, Any]], missing: list[str]) -> list[dict[str, str]]:
    """The checks a probe answers. ``original``: a probe of the machine itself, only asked for when something is
    wrong: what fails there as well is not the backup's fault."""
    out: list[dict[str, str]] = []

    def say(name: str, status: str, detail: str = "") -> None:
        out.append({"name": name, "status": status, "detail": detail})

    same = "it is the same on the machine itself"
    bad = found["failed"]
    if not bad:
        slow = found["state"] in ("starting", "initializing", "")
        say("System services", "skipped" if slow else "ok",
            "the copy was still starting" if slow else "no unit failed")
    for u, net in bad.items():
        if u in original()["failed"]:
            say(f"Unit {u}", "skipped", f"failed, but {same}")
        elif net or "wait-online" in u:
            say(f"Unit {u}", "skipped", "failed; it needs the network or runs on a timer, so this says nothing here")
        else:
            say(f"Unit {u}", "failed", "the unit failed")
    for fs, there, target in found["mounts"]:
        if there == "yes":
            if target != "/":
                say(f"Mount {target}", "ok", fs)
        elif REMOTE_FS.match(fs):
            say(f"Mount {target}", "skipped", f"{fs}: it is on another machine")
        elif (fs, "no", target) in original()["mounts"]:
            say(f"Mount {target}", "skipped", f"not mounted, but {same}")
        elif missing:
            say(f"Mount {target}", "skipped", "not mounted; it may be the disk that is not in the backup")
        else:
            say(f"Mount {target}", "failed", "not mounted")
    if found["docker"] is False:
        ok = original()["docker"] is not False
        say("Docker", "failed" if ok else "skipped", "Docker does not run" + ("" if ok else f", but {same}"))
    for b in found["containers"]:
        problem = container_problem(b)
        if problem is None:
            if b["status"] == "running":
                say(f"Container {b['name']}", "ok", "running")
        elif any(o["name"] == b["name"] and container_problem(o) for o in original()["containers"]):
            say(f"Container {b['name']}", "skipped", f"{problem}, but {same}")
        else:  # without a network nobody can tell a broken container from one that waits for another machine
            say(f"Container {b['name']}", "skipped", f"{problem}; it may need something outside the copy")
    return out


def elsewhere(check: dict[str, Any], own: set[str]) -> bool:
    """Whether a service check asks another machine, which a copy without a network cannot reach."""
    if check["type"] == "http":
        host = check.get("address") or urlsplit(check["target"]).hostname or ""
    elif check["type"] == "tcp":
        host = check["host"]
    else:
        return False
    try:
        return not (ipaddress.ip_address(host).is_loopback or host in own)
    except ValueError:
        return host != "localhost"


# --- one test ---------------------------------------------------------------------------------------------
class RestoreTest:
    """One test of one machine. ``run`` gives the finished report; it does not raise for a test that fails."""

    def __init__(self, engine: Engine, r: Reporter, vm: VM, opts: dict[str, Any]):
        self.engine, self.r, self.vm, self.opts = engine, r, vm, opts
        self.settings = engine.store.load_settings()
        self.node = self.settings.default_node
        self.storage = opts.get("storage") or self.settings.default_storage
        self.kind = "container" if vm.is_container else "VM"
        self.rep: dict[str, Any] = {}
        self.c: ProxmoxClient = None  # type: ignore[assignment]
        self.sleep = engine.health_sleep

    def run(self) -> dict[str, Any]:
        tests = self.engine.restores
        self.rep = rep = tests.new(machine=self.vm.name, vmid=self.vm.vmid, kind=self.kind,
                                   actor=getattr(getattr(self.r, "job", self.r), "actor", None),
                                   job=getattr(self.r, "id", None))
        self.r.event("restore-test", vm=self.vm.name, test=rep["id"], status="running")
        result, why = "error", ""
        try:
            self.c = self.engine.client()
            try:
                self._test()
            finally:
                self.c.close()
            result, why = self._verdict()
        except (NotCarriedOut, ProxmoxError) as e:
            why = str(e)
        except EngineError as e:
            result, why = "failed", str(e)
        except Exception as e:  # noqa: BLE001 - the copy has to go whatever happened
            log.exception("restore test %s of %s: internal error", rep["id"], self.vm.name)
            why = f"internal error: {type(e).__name__}"
        rep.update(result=result, summary=why, finished=time.time())
        hold = int(self.opts.get("hold_min") or 0)
        if hold and (rep["copy"] or {}).get("started") and result != "error":
            rep.update(state="held", hold_until=time.time() + hold * 60)
            self.r.log(f"… the copy stays for {hold} minutes (test {rep['id']}), then it is deleted")
        else:
            rep["state"] = "cleanup"
        tests.save(rep)
        tests.active.discard(rep["id"])
        if rep["state"] == "cleanup":
            rep = tests.finish(rep["id"]) or rep
            if rep["leftover"]:
                self.r.log(f"! the copy (VM ID {(rep['copy'] or {}).get('vmid')}) is not deleted yet and is tried "
                           f"again: {rep['leftover']}")
            elif rep["copy"]:
                self.r.log("✔ the copy is deleted")
        mark = {"passed": "✔", "partial": "✔", "failed": "✘", "error": "✘"}[result]
        words = {"passed": "restore test passed", "partial": "restore test passed, not everything could be checked",
                 "failed": "restore test failed", "error": "restore test not carried out"}[result]
        self.r.log(f"{mark} {self.vm.name}: {words}. {why}")
        self.r.event("restore-test", vm=self.vm.name, test=rep["id"], status=result, note=why)
        return rep

    @contextmanager
    def step(self, name: str) -> Iterator[dict[str, Any]]:
        self.r.log(f"… {self.vm.name}: {name[0].lower()}{name[1:]}")
        row = {"name": name, "status": "running", "detail": "", "seconds": 0}
        self.rep["steps"].append(row)
        began = time.time()
        self.engine.restores.save(self.rep)
        try:
            yield row
            row["status"] = "ok"
        except (EngineError, ProxmoxError) as e:
            row["status"], row["detail"] = "failed", str(e)
            raise
        except BaseException:
            row["status"] = "failed"
            raise
        finally:
            row["seconds"] = round(time.time() - began)
            self.engine.restores.save(self.rep)

    def _stop_asked(self) -> None:
        if cancelled(self.r):
            raise NotCarriedOut("cancelled")

    def _test(self) -> None:
        with self.step("Look at the backup") as s:
            cfg = self._prepare()
            b = self.rep["backup"]
            s["detail"] = f"from {time.strftime('%Y-%m-%d %H:%M', time.localtime(b['time']))} on {b['storage']}"
        began = time.time()
        with self.step("Restore it as a copy") as s:
            self._restore(cfg)
            s["detail"] = f"VM ID {self.rep['copy']['vmid']}"
        with self.step("Move the copy to the test network"):
            self._isolate()
        with self.step("Start the copy and log in"):
            conn = self._start(cfg)
        self.rep["ready_seconds"] = round(time.time() - began)
        with self.step("Check the copy") as s:
            self._check(conn)
            s["detail"] = f"{len(self.rep['checks'])} checks"

    # --- before ---------------------------------------------------------------------------------------
    def _prepare(self) -> dict[str, str]:
        vm, c = self.vm, self.c
        if not vm.vmid:
            raise NotCarriedOut("not on Proxmox yet, so there is no backup")
        if note := self.engine.hands_off(vm, c):
            raise NotCarriedOut(note)
        busy = [t for t in self.engine.restores.open() if t["id"] != self.rep["id"]]
        if busy:
            raise NotCarriedOut(f"the copy of another restore test ({busy[0]['machine']}, test {busy[0]['id']}) is "
                                "still there: finish that one first")
        if problem := network_problem(c, self.node):
            raise NotCarriedOut(problem)
        storages = {str(s["storage"]): s for s in c.get(f"/nodes/{self.node}/storage") or []}
        backup = find_backup(c, self.node, vm, self.opts.get("backup"), storages)
        self.rep["backup"] = backup
        cfg = parse_config(c.get(f"/nodes/{self.node}/vzdump/extractconfig", volume=backup["volid"]))
        if not cfg:
            raise EngineError("the backup holds no configuration of a machine")
        if why := refusal(cfg, vm.is_container):
            raise NotCarriedOut(f"this machine cannot be copied: {why}")
        self.rep["missing_disks"] = left_out(cfg, vm.is_container)
        for d in self.rep["missing_disks"]:
            self.r.log(f"! {vm.name}: not in the backup: {d}")
        self._room(storages.get(self.storage), cfg)
        return cfg

    def _room(self, storage: dict | None, cfg: dict[str, str]) -> None:
        if storage is None:
            raise NotCarriedOut(f"the storage {self.storage} is not on {self.node}: name one with the option storage")
        need = sum(size_gb("x,size=" + kv.get("size", "0G")) for kv in disks(cfg, self.vm.is_container).values()) << 30
        free, total = storage.get("avail"), storage.get("total")
        if free is not None and storage.get("type") in THICK and int(free) < need:
            raise NotCarriedOut(f"not enough space on {self.storage}: the copy needs {need >> 30} GiB, "
                                f"{int(free) >> 30} GiB are free")
        if free is not None and total and int(free) < 2 * MIN_FREE * int(total):
            raise NotCarriedOut(f"{self.storage} is almost full: {int(free) >> 30} of {int(total) >> 30} GiB are "
                                "free")
        node = next((x for x in self.c.get("/cluster/resources") or [] if x.get("type") == "node"
                     and x.get("node") == self.node), {})
        mem = (self.opts.get("memory_mb") or memory_mb(cfg)) << 20
        if node.get("maxmem") and node.get("mem") is not None:
            left = int(node["maxmem"]) - int(node["mem"])
            if left < mem + SPARE_MEMORY:
                raise NotCarriedOut(f"not enough memory on {self.node}: the copy needs {mem >> 20} MiB, "
                                    f"{left >> 20} MiB are free, and {SPARE_MEMORY >> 20} of them stay free for the "
                                    "host. The option memory_mb gives the copy less")

    # --- the copy -------------------------------------------------------------------------------------
    def _restore(self, cfg: dict[str, str]) -> None:
        c, vm = self.c, self.vm
        used = {int(x.get("vmid") or 0) for x in c.get("/cluster/resources", type="vm") or []}
        used |= {m.vmid for m in self.engine.store.list_vms() if m.vmid}
        vmid = next((i for i in COPY_IDS if i not in used), None)
        if vmid is None:
            raise NotCarriedOut(f"no free VM ID from {COPY_IDS[0]} to {COPY_IDS[-1]}")
        nets = {k: moved_card(v, vm.is_container) for k, v in cfg.items() if re.match(r"^net\d+$", k)}
        if "net0" not in nets:
            raise NotCarriedOut("it has no network card, so Proxer could not log in to a copy")
        api = api_of(vm)
        self.rep["copy"] = {"vmid": vmid, "node": self.node, "api": api, "task": None, "started": False}
        self.engine.restores.save(self.rep)  # before the call: a copy nobody knows of must not exist
        source = {"ostemplate": self.rep["backup"]["volid"], "restore": 1} if vm.is_container \
            else {"archive": self.rep["backup"]["volid"]}
        upid = c.post(f"/nodes/{self.node}/{api}", vmid=vmid, **source, storage=self.storage,
                      pool=self.settings.proxmox_pool or None, onboot=0,
                      description=f"{TAG} {self.rep['id']}: a copy of {vm.name} that Proxer deletes again", **nets)
        self.rep["copy"]["task"] = str(upid)
        self.engine.restores.save(self.rep)
        self._follow(str(upid))

    def _follow(self, upid: str) -> None:
        """Wait for the restore. It is stopped when the run is cancelled or the storage runs full."""
        looked = time.monotonic()

        def stop() -> str | None:
            nonlocal looked
            if cancelled(self.r):
                return "cancelled"
            if time.monotonic() - looked > 15:
                looked = time.monotonic()
                return self._full()
            return None

        follow_restore(self.c, self.node, upid, self.r, stop)

    def _full(self) -> str | None:
        try:
            s = self.c.get(f"/nodes/{self.node}/storage/{self.storage}/status") or {}
        except ProxmoxError as e:
            log.debug("space on %s unknown: %s", self.storage, e)
            return None
        return f"{self.storage} is almost full" if s.get("total") and s.get("avail") is not None \
            and int(s["avail"]) < MIN_FREE * int(s["total"]) else None

    def _isolate(self) -> None:
        """Mark the copy as one, then read its configuration back: it starts only when all of it is as wanted."""
        copy, c = self.rep["copy"], self.c
        base = f"/nodes/{self.node}/{copy['api']}/{copy['vmid']}"
        now = c.get(f"{base}/config") or {}
        gone = [k for k in ("startup", "protection", *(["balloon"] if self.opts.get("memory_mb") else [])) if k in now]
        c.put(f"{base}/config", tags=TAG, onboot=0, memory=self.opts.get("memory_mb"), delete=",".join(gone) or None)
        cfg = {k: str(v) for k, v in (c.get(f"{base}/config") or {}).items()}
        cards = [v for k, v in cfg.items() if re.match(r"^net\d+$", k)]
        wrong = None
        if not cards or any(parse_kv(v).get("bridge") != BRIDGE for v in cards):
            wrong = f"a network card of the copy is not on {BRIDGE}"
        elif cfg.get("onboot", "0") != "0" or tags_of(cfg.get("tags")) != [TAG]:
            wrong = "the copy is not marked as one"
        elif why := refusal(cfg, self.vm.is_container):
            wrong = f"the copy is not separate: {why}"
        elif bad := [k for k, kv in disks(cfg, self.vm.is_container).items()
                     if f"-{copy['vmid']}-" not in (d := kv.get("_0") or kv.get("file") or kv.get("volume") or "")
                     and f":{copy['vmid']}/" not in d]:
            wrong = f"the disk {bad[0]} of the copy is not its own"
        if wrong:
            raise NotCarriedOut(f"{wrong}; it was not started")

    def _start(self, cfg: dict[str, str]) -> Connection:
        copy, c = self.rep["copy"], self.c
        self._stop_asked()
        _forget(self.engine, self.rep)  # an earlier copy with this VM ID had another host key
        copy["started"] = True
        self.engine.restores.save(self.rep)
        began = time.time()
        try:
            c.wait_task(self.node, c.post(f"/nodes/{self.node}/{copy['api']}/{copy['vmid']}/status/start"), timeout=300)
        except ProxmoxError as e:
            raise EngineError(f"the copy does not start: {e}") from None
        guest = self.vm.model_copy(update={"vmid": copy["vmid"]})
        mac = nic_mac(cfg["net0"])
        first = [link_local(mac)] if mac else []
        limit, waited, last = 60 * int(self.opts.get("boot_min") or 10), 0, "no address"
        while True:
            for ip in dict.fromkeys([*first, *self._addresses(copy)]):
                conn = self.engine.connect(guest, f"{ip}%{CARD}")
                res = conn.run("cut -d' ' -f1 /proc/uptime", timeout=30)
                if res.ok:
                    up = re.match(r"\d+", res.out.strip())
                    if up and int(up.group()) > time.time() - began + 60:
                        raise NotCarriedOut("another machine answered instead of the copy")
                    copy["address"] = conn.host
                    return conn
                last = (res.err.strip().splitlines() or ["no answer"])[-1][:200]
            self._stop_asked()
            if max(waited, time.time() - began) > limit:
                raise EngineError(f"the copy was started, but Proxer cannot log in to it: {last}")
            self.sleep(5)
            waited += 5

    def _addresses(self, copy: dict[str, Any]) -> list[str]:
        """Link-local addresses the copy itself reports, for a guest that does not make them from its MAC."""
        base = f"/nodes/{self.node}/{copy['api']}/{copy['vmid']}"
        try:
            if copy["api"] == "lxc":
                rows = self.c.get(f"{base}/interfaces") or []
                found = [a for x in rows for a in str(x.get("inet6") or "").split()]
            else:
                rows = (self.c.get(f"{base}/agent/network-get-interfaces") or {}).get("result") or []
                found = [str(a.get("ip-address")) for x in rows for a in x.get("ip-addresses") or []]
        except ProxmoxError:
            return []
        out = []
        for a in found:
            try:
                ip = ipaddress.ip_address(a.split("/")[0].split("%")[0])
            except ValueError:
                continue
            if ip.version == 6 and ip.is_link_local:
                out.append(str(ip))
        return out[:5]

    # --- checks ---------------------------------------------------------------------------------------
    def _original(self) -> dict[str, Any]:
        """A look at the machine itself, once and only when something is wrong in the copy."""
        if not hasattr(self, "_orig"):
            nothing = {"failed": {}, "mounts": [], "docker": None, "containers": []}
            try:
                self._orig = self.engine.on_machine(self.vm, probe)
            except (EngineError, ProxmoxError) as e:
                log.debug("restore test: %s itself cannot be compared: %s", self.vm.name, e)
                self._orig = nothing
        return self._orig

    def _check(self, conn: Connection) -> None:
        found = probe(conn, SETTLE)
        self._stop_asked()
        own = found["ips"] | {str(a) for a in [(self.vm.network.address or "").split("/")[0]] if a}
        rows = self._services(conn, own)
        self._stop_asked()
        for _ in range(SETTLE // 10):
            if not any(container_problem(b) for b in found["containers"]):
                break
            self.sleep(10)
            self._stop_asked()
            found = {**probe(conn), "state": found["state"]}
        base = judge(found, self._original, self.rep["missing_disks"])
        for db in survey(conn)["databases"]:
            title = f"{ENGINES[db['engine']]}{' in ' + db['container'] if db['container'] else ''}"
            base.append({"name": title, "status": "skipped" if db["error"] else "ok",
                         "detail": "it does not answer Proxer" if db["error"] else
                         f"version {db['version']}, {db['databases']} database{'' if db['databases'] == 1 else 's'}"})
        self.rep["checks"] = base + rows
        for x in self.rep["checks"]:
            mark = {"ok": "✔", "failed": "✘", "skipped": "–"}[x["status"]]
            self.r.log(f"  {mark} {x['name']}" + (f": {x['detail']}" if x["detail"] else ""))
            self.r.event("task", vm=self.vm.name, module="restore-test", step=x["name"], detail=x["detail"],
                         status=x["status"])

    def _services(self, conn: Connection, own: set[str]) -> list[dict[str, str]]:
        """The service checks of the machine's modules, asked in the copy."""
        state = self.engine.service_state
        checks, out = state.checks(self.vm.name), []
        known = state.load(self.vm.name)["results"]
        ask = [x for x in checks if x[2].get("isolated") is not False and not elsewhere(x[2], own)]
        answers = ask_all(conn, [ch for _, _, ch in ask], wait=SETTLE, sleep=self.sleep, stop=lambda: cancelled(self.r))
        results = {key: res for (key, _, _), res in zip(ask, answers, strict=True)}
        for key, module, ch in checks:
            res = results.get(key)
            if res is None:
                status, detail = "skipped", "it needs the network, which the copy does not have"
            elif res["status"] == "ok":
                status, detail = "ok", res["reason"]
            elif res["status"] == "unknown":
                status, detail = "skipped", res["reason"]
            elif (known.get(key) or {}).get("status") == "failed":
                status, detail = "skipped", f"{res['reason']}, but it is the same on the machine itself"
            elif re.match(r"^HTTP 50[234]\b", res["reason"] or ""):
                status, detail = "skipped", f"{res['reason']}: the service runs, what it forwards to is not in the copy"
            else:
                status, detail = "failed", res["reason"]
            out.append({"name": f"{module}: {ch['name']}", "status": status, "detail": detail or ""})
        return out

    def _verdict(self) -> tuple[str, str]:
        by: dict[str, list[str]] = {"ok": [], "failed": [], "skipped": []}
        for x in self.rep["checks"]:
            by[x["status"]].append(x["name"])
        text = f"The copy started and {len(by['ok'])} of {len(self.rep['checks'])} checks are fine"
        if by["failed"]:
            return "failed", f"{text}. Failed: {', '.join(by['failed'][:5])}{' ...' if len(by['failed']) > 5 else ''}"
        if by["skipped"]:
            return "partial", f"{text}. {len(by['skipped'])} could not be checked in a copy without a network"
        return "passed", text


def pick(engine: Engine, names: list[str], count: int | None) -> list[str]:
    """The machines of a scope to test: those that have waited longest for a test come first."""
    from .backups import connections

    servers = {cfg.machine for _, cfg in connections(engine.store) if cfg.machine}
    machines = [m for m in engine.store.list_machines() if m.name in names and not isinstance(m, Host) and m.vmid
                and m.name not in servers and not m.appliance]
    last: dict[str, float] = {}
    for t in engine.restores.all():
        last.setdefault(t["machine"], t["started"])
    ordered = sorted(machines, key=lambda m: last.get(m.name, 0.0))
    return [m.name for m in ordered[:count or None]]


# --- a look at a copy that was kept -----------------------------------------------------------------------
LOOK_LINES = 200
LOOKS: dict[str, tuple[str, str]] = {  # what -> (what it shows, script; $1 = name, $2 = lines)
    "services": ("systemd units with their state",
                 "systemctl list-units --type=service --all --plain --no-legend --no-pager"),
    "log": ("the log of a unit (name), or all warnings since the start",
            'if [ -n "$1" ]; then journalctl --no-pager -n "$2" -u "$1"; '
            'else journalctl --no-pager -b -p warning -n "$2"; fi'),
    "disks": ("file systems with their use, and the block devices",
              "df -PTh; echo; lsblk -o NAME,SIZE,TYPE,MOUNTPOINTS"),
    "ports": ("listening ports", "ss -tulpnH"),
    "docker": ("Docker containers", "docker ps -a --format 'table {{.Names}}\\t{{.Image}}\\t{{.Status}}'"),
    "container-log": ("the log of a Docker container (name)", 'docker logs --tail "$2" -- "$1" 2>&1'),
    "files": ("the names, sizes and times of the files in a folder (name = its path), not their content",
              'ls -lA --time-style=long-iso -- "$1" | head -n "$2"'),
}


def look(engine: Engine, rep: dict[str, Any], what: str, name: str, lines: int) -> str:
    """Ask a kept copy one of the fixed questions of ``LOOKS``. There is no way to run anything else in it."""
    from ..logs import redact
    from .steps import q

    vm, copy = engine.store.try_vm(rep["machine"]), rep["copy"]
    if rep["state"] != "held" or not copy or vm is None:
        raise EngineError("there is no copy to look at: start the test with hold_min to keep it for a while")
    if what in ("container-log", "files") and not name or name.startswith("-") or what == "files" and name[0] != "/":
        raise EngineError("files needs name = an absolute path, container-log the name of a container")
    c = engine.client()
    try:
        cfg = c.get(f"/nodes/{copy['node']}/{copy['api']}/{copy['vmid']}/config") or {}
    finally:
        c.close()
    if TAG not in tags_of(cfg.get("tags")):
        raise EngineError("the copy is gone")
    if not copy.get("address"):
        raise EngineError("nobody could log in to this copy, so there is nothing to ask it")
    conn = engine.connect(vm.model_copy(update={"vmid": copy["vmid"]}), copy["address"])
    res = conn.run(f"export LC_ALL=C SYSTEMD_COLORS=0\nset -- {q(name)} {int(lines)}\n{LOOKS[what][1]}\n", timeout=60)
    text = redact(res.out if res.out.strip() else res.err)
    return text if len(text) <= 40000 else text[:40000] + "\n... (cut)"
