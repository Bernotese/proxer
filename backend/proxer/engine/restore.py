"""Restore: put a machine back to the state of one of its backups, in its own place.

The machine keeps its VM ID. Name, network cards and hardware are those of the backup, because the settings inside the
guest go by them; where the workspace says something else, the open changes show it. What the machine was until now is
overwritten, and that shapes the order here:

1. Look first (``_prepare``): whatever can be known to go wrong is refused while the machine still runs. That includes
   a disk or volume that no backup holds and that Proxmox would delete on the way.
2. Shut the machine down, and back up what is about to be overwritten (``save``). It is shut down first, so that
   nothing it writes gets lost between that backup and the restore. If this backup fails, nothing is overwritten.
3. Restore. A cancel counts until here and not after: half a restore is no machine at all.
4. Attach the disks again that the backup does not hold, start the machine, log in, ask its services.
5. Compare it with the workspace. The spec stays what it is: where the backup is older, the open changes say so.

Proxmox restores on by itself when Proxer stops or loses contact. So a note of each restore lies in
``.proxer/restores`` while it runs, and ``_resume`` finishes it when Proxer starts again.

Proxmox replaces a VM's disk only when the backup holds one in the same place, and detaches the others. Of a container
it deletes every volume, after the new ones are there. Snapshots of the machine are gone afterwards in both cases.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..models import VM
from ..proxmox import ProxmoxClient, ProxmoxError
from ..statefile import load_json
from . import EngineError, Reporter, appupdate, cancelled
from .backups import VmBackup, connections
from .pveconf import nic_mac, size_gb, tags_of
from .restoretest import MIN_FREE, THICK, LostSight, disks, find_backup, follow_restore, left_out, parse_config, refusal
from .vms import api_of, needed_tags, row_managed

if TYPE_CHECKING:
    from .service import Engine

log = logging.getLogger(__name__)
LOGIN_WAIT = 600  # seconds a restored machine gets until somebody can log in
LEFT_OUT = re.compile(r"^(scsi|virtio|sata|ide)\d+: \S+,(.*,)?backup=(0|no|off)\b")
NOTE = "{{guestname}}: before a restore"


RESUME = "resume"  # the source of a run that finishes an interrupted restore


def notes_dir(state_dir: Path) -> Path:
    return state_dir / "restores"


def interrupted(state_dir: Path) -> list[dict[str, Any]]:
    """The restores that were under way when Proxer stopped."""
    folder = notes_dir(state_dir)
    return [n for p in (sorted(folder.glob("*.json")) if folder.is_dir() else ())
            if (n := load_json(p, {}, kind=dict)) and n.get("machine") == p.stem]


def _macs(cfg: dict[str, str]) -> set[str]:
    return {m for k, v in cfg.items() if re.match(r"net\d+$", k) and (m := nic_mac(v))}


def _source(kv: dict[str, str]) -> str:
    return kv.get("_0") or kv.get("file") or kv.get("volume") or ""


def _gib(size: str) -> str:
    """'512M' -> '0.5': the size of a new volume, in the unit Proxmox wants there."""
    m = re.match(r"(\d+(?:\.\d+)?)([KMGT]?)$", size)
    if not m:
        raise EngineError("the backup does not say how large its volumes are")
    return f"{float(m[1]) * {'K': 2 ** -20, 'M': 2 ** -10, 'G': 1, 'T': 1024, '': 2 ** -30}[m[2]]:.10g}"


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


class Restore:
    def __init__(self, engine: Engine, r: Reporter, vm: VM, opts: dict[str, Any]):
        self.engine, self.r, self.vm, self.opts = engine, r, vm, opts
        self.vmbackup = VmBackup(engine)
        self.settings = engine.store.load_settings()
        self.node = vm.node or self.settings.default_node
        self.api = api_of(vm)
        self.kind = "container" if vm.is_container else "VM"
        self.c: ProxmoxClient = None  # type: ignore[assignment]
        self.row: dict | None = None  # the machine on Proxmox; None: it is gone there
        self.now: dict[str, str] = {}  # its configuration before the restore
        self.note: dict[str, Any] | None = None  # what is on disk about this restore while it runs
        self.began = 0.0
        self.apps_back: dict[str, str] = {}  # app -> the version it runs in again

    @property
    def base(self) -> str:
        return f"/nodes/{self.node}/{self.api}/{self.vm.vmid}"

    def run(self) -> bool:
        r, vm = self.r, self.vm
        r.event("vm-restore", vm=vm.name, status="running")
        self.began = time.time()
        self.c = self.engine.client()
        keep = False
        try:
            left = self._read_note()
            if getattr(r, "source", "") == RESUME:
                if left is None:
                    raise EngineError("there is no interrupted restore of it")
                self._resume(left)
                return True
            if left:
                self._clear_up(left)
            backup, cfg = self._prepare()
            ran = bool(self.row and self.row.get("status") == "running") or bool(left and left["ran"])
            self.note = {"machine": vm.name, "vmid": vm.vmid, "node": self.node, "began": self.began, "phase": "save",
                         "upid": None, "ran": ran, "saved": None, "backup": backup, "cfg": cfg, "now": self.now}
            self._write_note()
            saved = self._save(ran, backup)
            self._overwrite(backup, cfg, ran, saved)
            self._finish(backup, cfg, ran, saved)
            return True
        except (EngineError, ProxmoxError) as e:
            # what Proxmox does by itself now is finished later (``_resume``)
            keep = isinstance(e, LostSight) or "cannot reach Proxmox" in str(e)
            r.log(f"✘ {vm.name}: {e}")
            r.event("vm-restore", vm=vm.name, status="failed", error=str(e))
            return False
        finally:
            if self.note and not keep:
                self._path.unlink(missing_ok=True)
            self.engine.status.clear()
            self.c.close()

    def _finish(self, backup: dict[str, Any], cfg: dict[str, str], ran: bool, saved: str | None) -> None:
        """Everything after Proxmox's part: until here the machine is off."""
        r, vm = self.r, self.vm
        self.engine.forget_host_key(vm.name, vm.vmid)  # the backup may hold an older one
        self.engine.open.restored(vm.name, vm.vmid or 0)
        self._tidy(cfg)
        self._apps_then(float(backup["time"]))
        on = ran or vm.started
        if on:
            self._start()
        else:
            r.log(f"– {vm.name}: it was off, so it stays off")
        # A machine the spec wants off is one no check goes to, so there is nothing to ask in it.
        note = ", ".join(x for x in (self._services() if vm.started else "", self._compare(on)) if x)
        r.log(f"✔ {vm.name}: back to the state of {_day(backup['time'])}{f'. {note}' if note else ''}")
        if saved:
            r.log(f"  what it was before is in the backup {saved} and can be restored the same way")
        r.event("vm-restore", vm=vm.name, status="succeeded", seconds=round(time.time() - self.began), note=note,
                backup=backup["volid"], saved=saved)

    def _apps_then(self, when: float) -> None:
        """The apps of the machine run in the version of that time again. Without this the next run would not see an
        update in going back to the version of the workspace, and make no backup before it."""
        store = self.engine.store
        for app in store.list_apps():
            now = store.app_running(app.id) or {}
            if app.machine == self.vm.name and (was := appupdate.at(now, when)):
                store.save_app_running(app.id, was)
                if not appupdate.same_version(was, now):  # else only parts that were switched on or off
                    self.apps_back[app.id] = str(was["version"])

    # --- interrupted ------------------------------------------------------------------------------------
    @property
    def _path(self) -> Path:
        return notes_dir(self.engine.store.state_dir) / f"{self.vm.name}.json"

    def _write_note(self, **change: Any) -> None:
        """What is needed to finish this without the process that began it: Proxmox restores on by itself when Proxer
        stops."""
        assert self.note is not None
        self.note.update(change)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.touch(mode=0o600)
        tmp.write_text(json.dumps(self.note))
        tmp.replace(self._path)

    def _read_note(self) -> dict[str, Any] | None:
        note = load_json(self._path, {}, kind=dict)
        if not note or note.get("vmid") != self.vm.vmid:
            return None
        return note

    def _task(self, kind: str, since: float) -> str | None:
        """The newest task of this kind for the machine. Waits while Proxmox does not answer."""
        told = False
        while True:
            try:
                rows = self.c.get(f"/nodes/{self.node}/tasks", vmid=self.vm.vmid, typefilter=kind, source="all",
                                  since=int(since) - 60) or []
                return max(rows, key=lambda x: x.get("starttime") or 0)["upid"] if rows else None
            except ProxmoxError as e:
                if cancelled(self.r) or not str(e).startswith("cannot reach"):
                    raise LostSight(f"{e}. {self._later()}") from None
                if not told:
                    self.r.log(f"! {e}: waiting")
                    told = True
                self.engine.health_sleep(5)

    @staticmethod
    def _later() -> str:
        return "Proxmox may still be at work on the machine. Proxer finishes this when it starts the next time, or " \
               "with the next restore of this machine"

    def _pick_up(self, left: dict[str, Any]) -> bool:
        """Wait for what Proxmox still does for an interrupted restore. True: it did overwrite the machine."""
        self.note, self.node = left, left["node"]
        self.now = left["now"]
        if left["phase"] == "restore":
            upid = left["upid"] or self._task("vzrestore" if self.vm.is_container else "qmrestore", left["began"])
            if upid:
                self._follow(upid, left["cfg"], left["saved"])
                if not self._is_it(left["cfg"]):
                    raise EngineError(f"the VM ID {self.vm.vmid} is another machine by now: it is left alone")
                return True
        elif upid := self._task("vzdump", left["began"]):
            try:
                follow_restore(self.c, self.node, upid, self.r, None)
            except LostSight:
                raise
            except EngineError as e:
                self.r.log(f"! {self.vm.name}: the backup of the current state did not work: {e}")
        return False

    def _resume(self, left: dict[str, Any]) -> None:
        r, vm = self.r, self.vm
        r.log(f"… {vm.name}: Proxer was stopped during the restore of {_day(left['began'])}, going on with it")
        if self._pick_up(left):
            self._finish(left["backup"], left["cfg"], left["ran"], left["saved"])
            return
        if left["ran"]:
            self._again()
        raise EngineError("Proxer was stopped before the restore began. Nothing was overwritten")

    def _clear_up(self, left: dict[str, Any]) -> None:
        """Before another restore: what the interrupted one left has to be Proxer's again, with all its disks."""
        self.r.log(f"… {self.vm.name}: the restore of {_day(left['began'])} was interrupted, clearing up first")
        try:
            if self._pick_up(left):
                self._tidy(left["cfg"])
        except LostSight:
            raise
        except (EngineError, ProxmoxError) as e:
            if "cannot reach Proxmox" in str(e):
                raise
            self.r.log(f"! {self.vm.name}: {e}")
        self._path.unlink(missing_ok=True)
        self.note = None

    def _is_it(self, cfg: dict[str, str]) -> bool:
        """Whether the machine with this VM ID is the one that came out of the backup, and no later one."""
        new = {k: str(v) for k, v in (self.c.get(f"{self.base}/config") or {}).items()}
        if old := _macs(cfg):
            return bool(old & _macs(new))
        key = "hostname" if self.vm.is_container else "name"
        return new.get(key) == cfg.get(key)

    # --- look -------------------------------------------------------------------------------------------
    def _prepare(self) -> tuple[dict[str, Any], dict[str, str]]:
        c, vm = self.c, self.vm
        if not vm.vmid:
            raise EngineError("not on Proxmox yet, so there is no backup of it")
        if any(cfg.machine == vm.name for _, cfg in connections(self.engine.store)):
            raise EngineError("the backup server cannot restore itself")
        self.row = next((x for x in c.get("/cluster/resources", type="vm") or []
                         if str(x.get("vmid")) == str(vm.vmid)), None)
        if self.row is not None:
            if self.row.get("type", "qemu") != self.api or self.row.get("template") or not row_managed(self.row):
                raise EngineError(f"the VM ID {vm.vmid} '{self.row.get('name')}' is not a {self.kind} managed by "
                                  f"Proxer (no '{needed_tags(vm)}' tag): it is left alone")
            self.node = str(self.row.get("node") or self.node)
            self.now = {k: str(v) for k, v in (c.get(f"{self.base}/config") or {}).items()}
            if self.now.get("protection") == "1":
                raise EngineError("the machine is protected in Proxmox: take its protection away first")
            if lock := self.now.get("lock"):
                raise EngineError(f"Proxmox holds the machine locked ({lock}): something else works on it, or was cut "
                                  f"off. In that case remove the lock on the Proxmox host with "
                                  f"{'pct' if vm.is_container else 'qm'} unlock {vm.vmid}")
        storages = {str(s["storage"]): s for s in c.get(f"/nodes/{self.node}/storage") or []}
        try:
            backup = find_backup(c, self.node, vm, self.opts.get("backup"), storages)
        except EngineError as e:
            if self.row is not None:
                raise
            raise EngineError(f"{e}. The machine does not exist on Proxmox any more, and Proxmox shows the backups of "
                              f"a deleted one to root only: restore it there with the VM ID {vm.vmid}") from None
        if backup["verified"] == "failed":
            raise EngineError("this backup did not pass the verification on the backup server: take another one")
        cfg = parse_config(c.get(f"/nodes/{self.node}/vzdump/extractconfig", volume=backup["volid"]))
        if not cfg:
            raise EngineError("the backup holds no configuration of a machine")
        for what in (cfg, self.now):
            if what and (why := refusal(what, vm.is_container)):
                raise EngineError(f"only root on the Proxmox host can restore this machine: {why}")
        self._losses(cfg)
        self._room(storages, cfg)
        if vm.is_container:
            self._volumes(cfg)  # refuses a backup that does not say how large they are
        self.r.log(f"… {vm.name}: the backup is from {_day(backup['time'])} ({backup['volid']})")
        return backup, cfg

    def _held(self, cfg: dict[str, str]) -> set[str]:
        """The disks the backup holds."""
        ct = self.vm.is_container
        return set(disks(cfg, ct)) - set(left_out(cfg, ct, keys=True))

    def _losses(self, cfg: dict[str, str]) -> None:
        """Refuse to delete data of which no backup would be left; name what is not in the chosen one."""
        ct, save = self.vm.is_container, self.opts.get("save", True)
        have = disks(self.now, ct)
        never = left_out(self.now, ct, keys=True)  # disks no backup holds, neither the old nor the new one
        held = self._held(cfg)
        lost = [k for k in have if k in never and (ct or k in held)]
        names = [d for k, d in zip(never, left_out(self.now, ct), strict=True) if k in lost]
        if ct:  # Proxmox deletes these too; of a VM it keeps them
            names += [f"the detached volume {v} ({k})" for k, v in self.now.items() if re.match(r"unused\d+$", k)]
        if names:
            raise EngineError(f"the restore would delete {' and '.join(names)}, and no backup holds that. Include it "
                              "in the backups first (machine page), or move the data away")
        if newer := [k for k in have if k not in held and ct]:
            if not save:
                raise EngineError(f"the restore would delete {', '.join(newer)}, which this backup does not hold yet: "
                                  "back up the current state first (option save)")
            self.r.log(f"! {self.vm.name}: {', '.join(newer)} is newer than the backup and gone afterwards")
        for d in left_out(cfg, ct):
            self.r.log(f"! {self.vm.name}: not in the backup: {d}")

    def _room(self, storages: dict[str, dict], cfg: dict[str, str]) -> None:
        ct = self.vm.is_container
        need: dict[str, int] = {}
        held = self._held(cfg)
        # Of a VM the old disks the backup replaces go first, of a container only when the new volumes are there.
        for rows, sign in ((disks(cfg, ct), 1), *([] if ct else [(disks(self.now, ct), -1)])):
            for key, kv in rows.items():
                if key not in held:
                    continue
                name = (self.opts.get("storage") if sign > 0 else None) or _source(kv).partition(":")[0]
                need[name] = need.get(name, 0) + sign * (size_gb("x,size=" + kv.get("size", "0G")) << 30)
        for name, size in need.items():
            if size <= 0 and name in storages:
                continue
            s = storages.get(name)
            if s is None or s.get("active", 1) in (0, "0"):
                raise EngineError(f"the storage {name} is not available on {self.node}: name another one with the "
                                  "option storage")
            free, total = s.get("avail"), s.get("total")
            if free is not None and (size > int(free) if s.get("type") in THICK
                                     else total and int(free) < MIN_FREE * int(total)):
                raise EngineError(f"not enough space on {name}: {int(free) >> 30} GiB are free")

    # --- stop and save ----------------------------------------------------------------------------------
    def _stop_asked(self) -> None:
        if cancelled(self.r):
            raise EngineError("cancelled, nothing was overwritten")

    def _save(self, ran: bool, backup: dict[str, Any]) -> str | None:
        """Shut the machine down and back it up; the volume ID of that backup. When it does not work, the machine
        runs again as it was."""
        r, vm, c = self.r, self.vm, self.c
        if self.row is None:
            # after a restore of a container that failed; of one deleted by hand Proxer sees no backups
            r.log(f"… {vm.name}: it does not exist on Proxmox any more, so there is nothing to save")
            return None
        self._stop_asked()
        try:
            if ran:
                r.log(f"… {vm.name}: shutting down")
                c.wait_task(self.node, c.post(f"{self.base}/status/shutdown", timeout=120, forceStop=True), timeout=300)
            if (c.get(f"{self.base}/status/current") or {}).get("status") == "running":
                raise EngineError("the machine does not shut down")
            saved = None
            if self.opts.get("save", True):
                began = time.time()
                self.vmbackup.one(r, c, vm, self.row, backup["storage"], "stop", NOTE)
                storages = {str(s["storage"]): s for s in c.get(f"/nodes/{self.node}/storage") or []}
                new = find_backup(c, self.node, vm, None, {backup["storage"]: storages[backup["storage"]]})
                if new["time"] < began - 300 or new["volid"] == backup["volid"]:
                    raise EngineError("the backup of the current state is not on the storage")
                saved = new["volid"]
            else:
                r.log(f"! {vm.name}: the current state is not saved, as asked")
            self._same_disks()
            self._stop_asked()
            return saved
        except (EngineError, ProxmoxError) as e:
            if ran:
                self._again()
            text = str(e).removesuffix(", nothing was overwritten")
            raise EngineError(f"{text}. Nothing was overwritten") from None

    def _same_disks(self) -> None:
        """The backup took its time. A disk that came in meanwhile is one nobody looked at (``_losses``)."""
        def of(cfg: dict[str, Any]) -> dict[str, Any]:
            cfg = {k: str(v) for k, v in cfg.items()}
            return {**disks(cfg, self.vm.is_container), **{k: v for k, v in cfg.items() if k.startswith("unused")}}

        old, new = of(self.now), of(self.c.get(f"{self.base}/config") or {})
        if changed := sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k)):
            raise EngineError(f"somebody changed {', '.join(changed)} of the machine in the meantime: start again")

    # --- overwrite --------------------------------------------------------------------------------------
    def _again(self) -> None:
        self.r.log(f"… {self.vm.name}: starting it again as it was")
        try:
            self.c.wait_task(self.node, self.c.post(f"{self.base}/status/start"), timeout=300)
        except ProxmoxError as e:
            self.r.log(f"! {self.vm.name}: it does not start: {e}")

    def _overwrite(self, backup: dict[str, Any], cfg: dict[str, str], ran: bool, saved: str | None) -> None:
        vm, c = self.vm, self.c
        self.r.log(f"… {vm.name}: restoring (from here on a cancel has to wait)")
        data: dict[str, Any] = {"vmid": vm.vmid}
        if self.row is not None:
            data["force"] = 1
        else:
            data["pool"] = self.settings.proxmox_pool or None
        if vm.is_container:
            data |= {"ostemplate": backup["volid"], "restore": 1, **self._volumes(cfg)}
        else:
            data |= {"archive": backup["volid"], "storage": self.opts.get("storage")}
        self._write_note(phase="restore", saved=saved)
        asked, upid = time.time(), None
        try:
            upid = str(c.post(f"/nodes/{self.node}/{self.api}", **data))
        except ProxmoxError as e:
            if str(e).startswith("cannot reach"):  # nobody knows whether it got there
                self.r.log(f"! {vm.name}: {e}: looking whether the restore began")
                self.engine.health_sleep(5)
                upid = self._task("vzrestore" if vm.is_container else "qmrestore", asked)
            if not upid:
                if ran:
                    self._again()
                raise EngineError(f"{e}. Nothing was overwritten") from None
        self._write_note(upid=upid)
        self._follow(upid, cfg, saved)

    def _follow(self, upid: str, cfg: dict[str, str], saved: str | None) -> None:
        try:
            follow_restore(self.c, self.node, upid, self.r, None)
        except LostSight as e:
            raise LostSight(f"{e}. {self._later()}. {self._way_back(saved)}") from None
        except (EngineError, ProxmoxError) as e:
            self._mark(cfg)
            raise EngineError(f"{e}. The machine is off and may be incomplete. {self._way_back(saved)}") from None

    def _mark(self, cfg: dict[str, str]) -> None:
        """What a failed restore leaves of a VM has neither tags nor name, and forgets the disks no backup holds. With
        them it is Proxer's again, and the next restore can put it right. Of a container nothing is left."""
        if self.vm.is_container:
            return
        try:
            if (self.c.get(f"{self.base}/config") or {}).get("name"):
                return  # Proxmox gave up before it touched the machine, or this is another one by now
            self._tidy(cfg)
            self.c.put(f"{self.base}/config", name=self.vm.name)
        except (EngineError, ProxmoxError) as e:
            self.r.log(f"! {self.vm.name}: what is left of it could not be marked as Proxer's: {e}")

    @staticmethod
    def _way_back(saved: str | None) -> str:
        return f"What it was before is in the backup {saved}. Restore that one or try again, without saving the " \
               "current state" if saved else "Restore another backup, or try again"

    def _volumes(self, cfg: dict[str, str]) -> dict[str, str]:
        """The volumes of a container, each on the storage it was on. Without them Proxmox asks for rights on the
        storage ``local``, whatever the backup says."""
        out = {}
        for key, kv in disks(cfg, True).items():
            storage = self.opts.get("storage") or _source(kv).partition(":")[0]
            rest = [f"{k}={v}" for k, v in kv.items() if k not in ("_0", "volume", "size")]
            out[key] = ",".join([f"{storage}:{_gib(kv.get('size', ''))}", *rest])
        return out

    def _tidy(self, cfg: dict[str, str]) -> None:
        """Bring back what belongs to the machine and not to its backup: Proxer's tags, and the disks the backup does
        not hold."""
        vm, c = self.vm, self.c
        new = {k: str(v) for k, v in (c.get(f"{self.base}/config") or {}).items()}
        tags = tags_of(new.get("tags"))
        wanted = sorted({*tags, *re.findall(r"[a-z-]+", needed_tags(vm))} - {"and"})
        # Proxmox writes the disks it left out into the restored configuration as comments: they become the description.
        text = str(new.get("description") or "")
        kept = "\n".join(x for x in text.splitlines() if not LEFT_OUT.match(x))
        change = {**({"tags": ";".join(wanted)} if wanted != tags else {}),
                  **({"description": kept} if kept != text.rstrip("\n") else {})}
        if change:
            c.put(f"{self.base}/config", **change)
        if vm.is_container:
            return
        held = self._held(cfg)  # their old disks are deleted
        for key, kv in disks(self.now, False).items():
            volume = _source(kv)
            if key in held or key in new:
                continue
            try:
                self.c.wait_task(self.node, c.post(f"{self.base}/config", **{key: self.now[key]}), timeout=120)
                self.r.log(f"… {vm.name}: the disk {key} is not in the backup and stays as it is")
            except ProxmoxError as e:
                raise EngineError(f"the disk {key} ({volume}), which is not in the backup, could not be attached "
                                  f"again, so the machine was not started: {e}") from None

    # --- run again --------------------------------------------------------------------------------------
    def _start(self) -> None:
        """Start, and wait until somebody can log in to the machine that was restored and to no other one."""
        r, vm, c, engine = self.r, self.vm, self.c, self.engine
        r.log(f"… {vm.name}: starting")
        try:
            if (c.get(f"{self.base}/status/current") or {}).get("status") != "running":
                c.wait_task(self.node, c.post(f"{self.base}/status/start"), timeout=300)
        except ProxmoxError as e:
            raise EngineError(f"the machine is restored, but does not start: {e}") from None
        macs = _macs({k: str(v) for k, v in (c.get(f"{self.base}/config") or {}).items()})
        waited, began, why = 0.0, time.time(), "no address"
        while vm.appliance:  # nobody logs in to it: that its guest agent answers is all there is to see
            for mac in sorted(macs) or [None]:
                if ips := c.guest_ipv4(self.node, vm.vmid or 0, mac):
                    engine.store.record_address(vm.name, vm.vmid or 0, ips)
                    return
            if cancelled(r):
                raise EngineError("the machine is restored and started; cancelled before it reported its address")
            if max(waited, time.time() - began) > LOGIN_WAIT:
                r.log(f"! {vm.name}: it is started, but has not reported an address: look at its console in Proxmox")
                return
            engine.health_sleep(5)
            waited += 5
        while True:
            if host := engine.address(vm, c):
                res = engine.connect(vm, host).run("cat /sys/class/net/*/address 2>/dev/null; true", timeout=30)
                if res.ok and (not macs or macs & set(res.out.upper().split())):
                    break
                if res.ok:
                    # the old machine may have had another address, which is somebody else's by now
                    why = f"another machine answers at {host}"
                    engine.forget_host_key(vm.name, vm.vmid)
                else:
                    why = (res.err.strip().splitlines() or ["no answer"])[-1][:200]
            if cancelled(r):
                raise EngineError("the machine is restored and started; cancelled before anybody could log in")
            if max(waited, time.time() - began) > LOGIN_WAIT:
                raise EngineError(f"the machine is restored and started, but Proxer cannot log in to it: {why}")
            engine.health_sleep(5)
            waited += 5

    def _services(self) -> str:
        engine, name = self.engine, self.vm.name
        if not engine.service_state.checks(name):
            return ""
        self.r.log(f"… {name}: asking its service checks")
        engine._services_changed(engine.ask_services(self.r, name, wait=None) or [])
        view = engine.service_state.view(name)
        bad = [x for x in view["checks"] if x["status"] != "ok"]
        return f"{len(bad)} of {len(view['checks'])} service checks do not answer" if bad else ""

    def _compare(self, on: bool) -> str:
        """What the workspace says and the older state does not: it is for a person to decide what to do about it."""
        engine, r, name = self.engine, self.r, self.vm.name
        r.log(f"… {name}: comparing it with the workspace")
        missing = ""
        for _ in range(15 if on else 0):  # the list of the machines, which a plan reads, is a few seconds behind
            row = next((x for x in self.c.get("/cluster/resources", type="vm") or []
                        if str(x.get("vmid")) == str(self.vm.vmid)), {})
            if row.get("status") == "running":
                break
            engine.health_sleep(2)
        try:
            bad = [x.note for x in engine.plan(self.c).errors if x.vm == name]
            if self.vm.started:
                bad += [x.error or "a check failed" for x in
                        engine.configure(r, [name], check_only=True, addresses=False) if x.failed]
        except (EngineError, ProxmoxError) as e:
            bad = [str(e)]
        if bad:
            r.log(f"! {name}: not completely compared: {bad[0]}")
            missing = "not completely compared with the workspace"
        entry = next((m for m in engine.open.report({name})["machines"] if m["name"] == name), None)
        for app in engine.store.list_apps():
            if name in app.machines and app.id in self.apps_back:
                r.log(f"! the app '{app.id}' runs in version {self.apps_back[app.id]} again, as in the backup. The "
                      f"workspace says {app.version}: save it with version {self.apps_back[app.id]} to stay there, or "
                      "run app-install to update it again")
            elif name in app.machines:
                r.log(f"! the data of the app '{app.id}' is as old as the backup. If the app was updated since then, "
                      "save it with the version of that time before the next run")
        if not entry:
            return missing
        n = len(entry["changes"])
        text = f"{n} setting{' of the workspace is' if n == 1 else 's of the workspace are'} not on it (open changes)"
        return f"{missing}, {text}" if missing else text
