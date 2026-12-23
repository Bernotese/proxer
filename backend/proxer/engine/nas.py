"""Datasets, volumes and shares on a NAS (TrueNAS): what a nas connection should hold, how that differs
from what it holds, the apply, and taking over what is there already.

The desired state is in the connection (``integrations/<id>.yaml``: ``config.datasets``, ``config.nfs``,
``config.smb``). An NFS share names its clients as addresses, networks or machines; a machine's address is
looked up like the DNS records do (static address, else the address Proxer last saw; unknown = an error of
that share, never a guess).

Identity and ownership. A dataset or volume is its full name, an NFS share its path, an SMB share its name.
Proxer changes only what it owns: what it created or took over, kept in ``.proxer/integrations.json``
(``nas_owned``) together with the id of the NAS, so that nothing counts as owned on another machine behind
the same address. The items of a report say:

    ok        it is there with the wanted settings (a foreign one stays foreign)
    create    it is not there
    update    Proxer's own, with other settings; or a service a wanted share needs does not run
    conflict  it is there with other settings and Proxer does not own it; left alone until it is taken over
    error     it cannot be done (unknown address, no such pool, a volume that would shrink, ...)
    delete    a share Proxer owns that is no longer wanted
    foreign   everything else (shown for orientation, never touched)

Data is never deleted: a dataset or volume that is no longer wanted becomes ``foreign`` with a note, and
removing a share leaves its files. A volume only ever grows. A service is started, never stopped.
"""
from __future__ import annotations

import ipaddress
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from ..integrations import IntegrationError, open_provider, provider_class
from ..integrations.nas import (
    GIB,
    Dataset,
    DatasetSpec,
    NasConfig,
    NasProvider,
    NfsShare,
    NfsShareSpec,
    NfsWrite,
    Service,
    SmbShare,
    SmbShareSpec,
)
from ..models import Integration, Machine
from . import NullReporter, Reporter

log = logging.getLogger(__name__)
MAX_FOREIGN = 500  # foreign items kept in a report, per kind
STATUSES = ("ok", "create", "update", "conflict", "error", "delete", "foreign")
KINDS = {"dataset": "dataset", "nfs": "NFS share", "smb": "SMB share", "service": "service"}


# --- wanted ------------------------------------------------------------------------------------------
@dataclass
class WantedNfs:
    spec: NfsShareSpec
    hosts: list[str] = field(default_factory=list)
    error: str | None = None

    def write(self) -> NfsWrite:
        s = self.spec
        return NfsWrite(path=s.path, comment=s.comment, hosts=self.hosts, networks=list(s.networks),
                        readonly=s.readonly, access=s.access, map_user=s.map_user, map_group=s.map_group,
                        enabled=s.enabled)


def desired_nfs(cfg: NasConfig, machines: list[Machine],
                address: Callable[[Machine], str | None]) -> list[WantedNfs]:
    """The wanted NFS shares with their machines resolved to addresses."""
    by_name = {m.name: m for m in machines}
    out = []
    for spec in cfg.nfs:
        w = WantedNfs(spec, list(spec.clients))
        for name in spec.machines:
            m = by_name.get(name)
            ip = address(m) if m is not None else None
            if m is None:
                w.error = f"no machine '{name}' in the workspace"
            elif not ip:
                w.error = (f"machine {name} has no known address yet (no static address in the spec and Proxer has "
                           "not seen one)")
            elif ip not in w.hosts:
                w.hosts.append(ip)
        out.append(w)
    return out


class ShareError(ValueError):
    """An NFS share cannot be added or opened from here."""


@dataclass
class Look:
    """A NAS connection's desired state next to the shares and datasets that are on the NAS now."""
    config: NasConfig
    pools: list[str]
    datasets: list[Dataset]
    nfs: list[NfsShare]
    owned: set[int] = field(default_factory=set)  # ids of the shares that are Proxer's


def share_source(integ: Integration, path: str) -> str:
    """An NFS share of a NAS connection as a machine names it: ``server:/path``."""
    host = urlsplit(integ.endpoint).hostname or ""
    return f"{f'[{host}]' if ':' in host else host}:{path.rstrip('/')}"


def with_share(look: Look, path: str, *, machines: list[str] | None = None, clients: list[str] | None = None,
               comment: str = "", access: str = "root", only: bool = False) -> dict[str, Any]:
    """The connection's config with an NFS share of ``path`` that these machines and clients may mount. A share it
    wants already gets them added and stays as it is otherwise; a new one also brings its dataset, and the ones
    above it, when they are not on the NAS. ``access``: root of a new share's clients, root by default: a new
    dataset belongs to root, so with ``squash`` nobody could write to it. ``only``: the share is for these clients
    alone; one that lets others in is refused, a single other address counts as the client's former one."""
    cfg = look.config.model_copy(deep=True)
    path = path.rstrip("/")
    who = {"machines": machines or [], "clients": clients or []}
    spec = next((s for s in cfg.nfs if s.path == path), None)
    there = [s for s in look.nfs if s.path.rstrip("/") == path]
    if there and not any(s.id in look.owned for s in there):
        raise ShareError(f"the share {path} is on the NAS already and not managed by Proxer: take it over on the page "
                         "Storage first")
    if spec is not None:
        if only:
            if spec.everyone or spec.machines or spec.networks or len(spec.clients) > 1:
                raise ShareError(f"the share {path} is open to others as well: use another dataset, or remove them "
                                 "from the share on the page Storage first")
            spec.clients, spec.access, spec.readonly, spec.enabled = who["clients"], "root", False, True
        elif not spec.enabled:
            raise ShareError(f"the share {path} is switched off: switch it on on the page Storage first")
        elif not spec.everyone:
            spec.machines += [m for m in who["machines"] if m not in spec.machines]
            spec.clients += [c for c in who["clients"] if c not in spec.clients]
        return cfg.model_dump(mode="json", exclude_defaults=True)
    if not any(d.mountpoint == path for d in look.datasets):
        name = path.removeprefix("/mnt/")
        there = {d.name for d in look.datasets} | {d.name for d in cfg.datasets} | set(look.pools)
        if name.split("/")[0] not in look.pools:
            raise ShareError(f"the NAS has no pool '{name.split('/')[0]}' (it has {', '.join(look.pools) or 'none'})")
        parts = name.split("/")
        for n in range(2, len(parts) + 1):
            if (one := "/".join(parts[:n])) not in there:
                cfg.datasets.append(DatasetSpec(name=one, comment=comment if n == len(parts) else ""))
    cfg.nfs.append(NfsShareSpec(path=path, comment=comment, access=access, **who))
    return cfg.model_dump(mode="json", exclude_defaults=True)


# --- ownership ---------------------------------------------------------------------------------------
@dataclass
class Owned:
    """What Proxer owns on one NAS."""
    host: str = ""
    datasets: set[str] = field(default_factory=set)
    nfs: dict[int, str] = field(default_factory=dict)  # id -> path
    smb: dict[int, str] = field(default_factory=dict)  # id -> name in lower case
    moved: bool = False  # the state is about another NAS

    @classmethod
    def load(cls, state: dict, host: str) -> Owned:
        raw = state.get("nas_owned")
        raw = raw if isinstance(raw, dict) else {}
        if raw and raw.get("host") != host:
            return cls(host=host, moved=bool(raw.get("datasets") or raw.get("nfs") or raw.get("smb")))

        def ids(entries: Any, name: str) -> dict[int, str]:
            return {e["id"]: str(e.get(name)) for e in entries or [] if isinstance(e, dict)
                    and isinstance(e.get("id"), int)}

        return cls(host=host, datasets={str(d) for d in raw.get("datasets") or []},
                   nfs=ids(raw.get("nfs"), "path"), smb=ids(raw.get("smb"), "name"))

    def to_json(self) -> dict:
        return {"host": self.host, "datasets": sorted(self.datasets),
                "nfs": [{"id": i, "path": p} for i, p in sorted(self.nfs.items())],
                "smb": [{"id": i, "name": n} for i, n in sorted(self.smb.items())]}

    def has(self, have: Dataset | NfsShare | SmbShare) -> bool:
        """An id alone could be another share after the NAS was set up anew: the identity has to match too."""
        if isinstance(have, Dataset):
            return have.name in self.datasets
        if isinstance(have, NfsShare):
            return self.nfs.get(have.id) == have.path
        return self.smb.get(have.id) == have.name.lower()

    def add(self, have: Dataset | NfsShare | SmbShare) -> None:
        if isinstance(have, Dataset):
            self.datasets.add(have.name)
        elif isinstance(have, NfsShare):
            self.nfs[have.id] = have.path
        else:
            self.smb[have.id] = have.name.lower()


# --- diff --------------------------------------------------------------------------------------------
@dataclass
class Actual:
    """What the NAS holds."""
    pools: list[str]
    datasets: list[Dataset]
    nfs: list[NfsShare]
    smb: list[SmbShare]
    services: dict[str, Service]


@dataclass
class Step:
    """One change an apply makes."""
    kind: str  # dataset | nfs | smb | service
    action: str  # create | update | delete
    key: str
    spec: Any = None  # DatasetSpec, NfsWrite, SmbShareSpec
    old: Any = None
    fields: list[str] = field(default_factory=list)


def _gib(size: int) -> float | int | None:
    if not size:
        return None
    n = round(size / GIB, 2)
    return int(n) if n == int(n) else n


def _change(name: str, have: Any, want: Any) -> dict:
    return {"field": name, "have": have, "want": want}


def dataset_changes(s: DatasetSpec, d: Dataset) -> list[dict]:
    out = []
    if s.comment != d.comment:
        out.append(_change("comment", d.comment or None, s.comment or None))
    if s.compression != d.compression:
        out.append(_change("compression", d.compression, s.compression))
    if s.kind == "volume":
        if (s.size_gib or 0) * GIB != d.size:
            out.append(_change("size_gib", _gib(d.size), s.size_gib))
    elif (s.quota_gib or 0) * GIB != d.quota:
        out.append(_change("quota_gib", _gib(d.quota), s.quota_gib))
    return out


def _nets(networks: list[str]) -> list[str]:
    out = set()
    for n in networks:
        try:
            out.add(str(ipaddress.ip_network(n, strict=False)))
        except ValueError:
            out.add(n)
    return sorted(out)


def nfs_changes(w: NfsWrite, h: NfsShare) -> list[dict]:
    out = []
    for name, have, want in (("hosts", sorted({x.lower() for x in h.hosts}), sorted(set(w.hosts))),
                             ("networks", _nets(h.networks), _nets(w.networks)),
                             ("comment", h.comment or None, w.comment or None),
                             ("readonly", h.readonly, w.readonly), ("access", h.access, w.access),
                             ("map_user", h.map_user, w.map_user), ("map_group", h.map_group, w.map_group),
                             ("enabled", h.enabled, w.enabled)):
        if have != want:
            out.append(_change(name, have, want))
    return out


def smb_changes(s: SmbShareSpec, h: SmbShare) -> list[dict]:
    out = []
    for name, have, want in (("name", h.name, s.name), ("path", h.path.rstrip("/"), s.path),
                             ("comment", h.comment or None, s.comment or None),
                             ("readonly", h.readonly, s.readonly), ("browsable", h.browsable, s.browsable),
                             ("enabled", h.enabled, s.enabled)):
        if have != want:
            out.append(_change(name, have, want))
    return out


def _dataset_info(d: Dataset) -> dict:
    return {"type": d.kind, "comment": d.comment, "size": d.size or None, "quota": d.quota or None, "used": d.used,
            "available": d.available, "path": d.mountpoint, "encrypted": d.encrypted, "locked": d.locked}


def _nfs_info(h: NfsShare | NfsWrite) -> dict:
    return {"path": h.path, "comment": h.comment, "clients": [*h.hosts, *h.networks], "readonly": h.readonly,
            "access": h.access, "enabled": h.enabled}


def _smb_info(h: SmbShare | SmbShareSpec) -> dict:
    return {"path": h.path, "comment": h.comment, "readonly": h.readonly, "enabled": h.enabled}


class Diff:
    """Compares the wanted config with a NAS: ``items`` for the report, ``steps`` for an apply (datasets by
    depth, then shares, then services, then the removal of shares)."""

    def __init__(self, cfg: NasConfig, nfs: list[WantedNfs], have: Actual, owned: Owned):
        self.cfg, self.have, self.owned = cfg, have, owned
        self.items: list[dict] = []
        self.steps: list[Step] = []
        self.deletes: list[Step] = []
        self.needed: dict[str, bool] = {"nfs": False, "smb": False}
        self.paths: dict[str, str | None] = {  # where shares can be: path -> why not
            d.mountpoint: "the dataset is locked: unlock it on the NAS" if d.locked else None
            for d in have.datasets if d.mountpoint and d.kind == "filesystem"}
        self._datasets()
        self._nfs(nfs)
        self._smb()
        self._services()
        self.steps += self.deletes

    def _item(self, kind: str, key: str, status: str, have: Any = None, *, changes: list[dict] | None = None,
              note: str = "", info: dict | None = None) -> None:
        self.items.append({"kind": kind, "key": key, "status": status, "id": getattr(have, "id", None),
                           "owned": have is not None and not isinstance(have, Service) and self.owned.has(have),
                           "changes": changes or [], "note": note,
                           "unmapped": list(getattr(have, "unmapped", [])), **(info or {})})

    def _foreign(self, kind: str, rest: list[Any], info: Callable[[Any], dict], key: Callable[[Any], str]) -> None:
        for h in rest[:MAX_FOREIGN]:
            mine = self.owned.has(h)
            if mine and kind != "dataset":
                self.deletes.append(Step(kind, "delete", key(h), old=h))
                self._item(kind, key(h), "delete", h, note="no longer wanted; its files stay", info=info(h))
            else:
                self._item(kind, key(h), "foreign", h, info=info(h),
                           note="no longer wanted here; Proxer never deletes data: delete it on the NAS" if mine
                           else "")

    # datasets and volumes
    def _dataset_error(self, s: DatasetSpec, by_name: dict[str, Dataset], ok: dict[str, DatasetSpec]) -> str | None:
        pool, parent = s.name.split("/")[0], s.name.rsplit("/", 1)[0]
        if pool not in self.have.pools:
            return f"the NAS has no pool '{pool}'" + (f" (it has {', '.join(self.have.pools)})" if self.have.pools
                                                      else "")
        d = by_name.get(s.name)
        if d is not None:
            if d.kind != s.kind:
                return f"on the NAS this is a {d.kind}, not a {s.kind}"
            if s.kind == "volume" and (s.size_gib or 0) * GIB < d.size:
                return (f"the volume has {_gib(d.size)} GiB, a volume only grows: set size_gib to "
                        f"{math.ceil(d.size / GIB)} or more")
            return None
        up = by_name.get(parent) or ok.get(parent)
        if up is None:
            return f"its parent {parent} does not exist: add it too"
        return f"its parent {parent} is a volume" if up.kind == "volume" else None

    def _datasets(self) -> None:
        by_name = {d.name: d for d in self.have.datasets}
        good: dict[str, DatasetSpec] = {}
        for s in sorted(self.cfg.datasets, key=lambda s: (s.name.count("/"), s.name)):
            d = by_name.get(s.name)
            info = _dataset_info(d) if d else {"type": s.kind, "comment": s.comment, "path": None}
            error = self._dataset_error(s, by_name, good)
            if error:
                self._item("dataset", s.name, "error", d, note=error, info=info)
                continue
            good[s.name] = s
            if d is None:
                if s.kind == "filesystem":
                    self.paths.setdefault(f"/mnt/{s.name}", None)
                self.steps.append(Step("dataset", "create", s.name, s))
                self._item("dataset", s.name, "create", info=info)
                continue
            diffs = dataset_changes(s, d)
            if not diffs:
                self._item("dataset", s.name, "ok", d, info=info)
            elif self.owned.has(d):
                self.steps.append(Step("dataset", "update", s.name, s, d, [c["field"] for c in diffs]))
                self._item("dataset", s.name, "update", d, changes=diffs, info=info)
            else:
                self._item("dataset", s.name, "conflict", d, changes=diffs, info=info,
                           note="it exists with other settings and is not managed by Proxer")
        wanted = {s.name for s in self.cfg.datasets}
        rest = [d for d in self.have.datasets if d.name not in wanted and "/" in d.name]
        self._foreign("dataset", rest, _dataset_info, lambda d: d.name)

    # shares
    def _path_error(self, path: str) -> str | None:
        if any(d.kind == "volume" and f"/mnt/{d.name}" == path for d in self.have.datasets):
            return f"{path.removeprefix('/mnt/')} is a volume: only a filesystem can be shared"
        hits = [p for p in self.paths if path == p or path.startswith(p + "/")]
        if not hits:
            return f"{path} is not in any dataset of the NAS or of this connection"
        return self.paths[max(hits, key=len)]

    def _share(self, kind: str, key: str, same: list[Any], error: str | None, spec: Any, info: dict,
               changes: Callable[[Any], list[dict]]) -> Any:
        """One wanted share against the ones with its identity; returns the one it was matched with."""
        # NFS allows several shares of one path: Proxer's own first, then one that is as wanted already
        have = min(same, key=lambda h: (not self.owned.has(h), len(changes(h)), h.id), default=None)
        if error:
            self._item(kind, key, "error", have, note=error, info=info)
            return have
        if spec.enabled:
            self.needed[kind] = True
        if have is None:
            self.steps.append(Step(kind, "create", key, spec))
            self._item(kind, key, "create", info=info)
            return None
        diffs = changes(have)
        if diffs and kind == "nfs":
            info = {**info, "there": _nfs_info(have)}  # what the machines meet until it is applied
        if not diffs:
            self._item(kind, key, "ok", have, info=info)
        elif self.owned.has(have):
            self.steps.append(Step(kind, "update", key, spec, have))
            self._item(kind, key, "update", have, changes=diffs, info=info)
        else:
            self._item(kind, key, "conflict", have, changes=diffs, info=info,
                       note="it exists with other settings and is not managed by Proxer")
        return have

    def _nfs(self, wanted: list[WantedNfs]) -> None:
        handled = set()
        broken = set()
        for w in wanted:
            write = w.write()
            error = w.error or self._path_error(w.spec.path)
            same = [h for h in self.have.nfs if h.path.rstrip("/") == w.spec.path]
            got = self._share("nfs", w.spec.path, same, error, write, _nfs_info(write),
                              lambda h, write=write: nfs_changes(write, h))
            if got is not None:
                handled.add(got.id)
            if error:  # none of its shares may count as "no longer wanted"
                broken.update(h.id for h in same)
        self._foreign("nfs", [h for h in self.have.nfs if h.id not in handled | broken], _nfs_info, lambda h: h.path)

    def _smb(self) -> None:
        handled = set()
        for s in self.cfg.smb:
            same = [h for h in self.have.smb if h.name.lower() == s.key]
            got = self._share("smb", s.name, same, self._path_error(s.path), s, _smb_info(s),
                              lambda h, s=s: smb_changes(s, h))
            if got is not None:
                handled.add(got.id)
        self._foreign("smb", [h for h in self.have.smb if h.id not in handled], _smb_info, lambda h: h.name)

    def _services(self) -> None:
        for protocol, needed in self.needed.items():
            s = self.have.services.get(protocol)
            if not needed or s is None:
                continue
            diffs = [_change(n, have, True) for n, have in (("running", s.running), ("start at boot", s.enabled))
                     if not have]
            if not diffs:
                self._item("service", protocol, "ok", s)
            elif self.cfg.manage_services:
                self.steps.append(Step("service", "update", protocol))
                self._item("service", protocol, "update", s, changes=diffs)
            else:
                self._item("service", protocol, "foreign", s, changes=diffs,
                           note="the shares need it: start it on the NAS, or let Proxer manage the services")


def _counts(items: list[dict]) -> dict[str, int]:
    out = dict.fromkeys(STATUSES, 0)
    for it in items:
        out[it["status"]] += 1
    return out


def _summary(c: dict[str, int]) -> str:
    parts = [f"{c.get('ok', 0)} as wanted"]
    for key, word in (("create", "missing"), ("update", "different"), ("conflict", "in conflict"),
                      ("error", "with an error"), ("delete", "to remove")):
        if c.get(key):
            parts.append(f"{c[key]} {word}")
    return ", ".join(parts)


# --- check and apply ---------------------------------------------------------------------------------
class NasRunner:
    """Check or apply the datasets and shares of connections. One broken connection does not stop the
    others."""

    def __init__(self, store: Any, address: Callable[[Machine], str | None], actor: str):
        self.store, self.address, self.actor = store, address, actor

    def targets(self, ids: list[str] | None) -> list[Integration]:
        """The connections a run covers: the named ones, else every enabled nas connection."""
        out = []
        for i in ids or []:
            integ = self.store.get_integration(i)
            if integ is None:
                raise IntegrationError(f"no connection '{i}' (integrations/{i}.yaml)", kind="config")
            if "nas" not in provider_class(integ).capabilities:
                raise IntegrationError(f"connection '{i}' is not a NAS connection", kind="config")
            out.append(integ)
        if ids:
            return out
        for integ in self.store.list_integrations():
            try:
                if integ.enabled and "nas" in provider_class(integ).capabilities:
                    out.append(integ)
            except IntegrationError as e:
                log.warning("connection %s skipped: %s", integ.id, e)
        return out

    def run(self, r: Reporter, ids: list[str] | None, apply: bool, delete: bool = True) -> bool:
        try:
            targets = self.targets(ids)
        except IntegrationError as e:
            r.log(f"✘ {e}")
            return False
        if not targets:
            r.log("No enabled NAS connection")
        # a list, not a generator: every connection gets its turn
        return all([self.one(r, integ, apply, delete)["ok"] for integ in targets])

    def open(self, integ: Integration) -> NasProvider:
        provider = open_provider(self.store, self.store.vault, integ.id, self.actor)
        if not isinstance(provider, NasProvider):
            provider.close()
            raise IntegrationError(f"connection '{integ.id}' is not a NAS connection", kind="config")
        return provider

    def look(self, integ: Integration) -> Look:
        """Pools, datasets and NFS shares as they are now."""
        p = self.open(integ)
        try:
            owned = Owned.load(self.store.integration_state(integ.id), p.nas_id())
            return Look(p.config, p.list_pools(), p.list_datasets(), p.list_nfs(), set(owned.nfs))
        finally:
            p.close()

    @staticmethod
    def read(p: NasProvider) -> Actual:
        return Actual(p.list_pools(), p.list_datasets(), p.list_nfs(), p.list_smb(), p.services())

    def _save(self, integration_id: str, owned: Owned) -> None:
        self.store.update_integration_state(integration_id, nas_owned=owned.to_json())

    def one(self, r: Reporter, integ: Integration, apply: bool, delete: bool = True) -> dict:
        """Check (and apply) one connection; the report is saved and returned. Never raises for a
        problem of the connection: that is the report's ``error``."""
        report: dict[str, Any] = {"checked": time.time(), "mode": "apply" if apply else "check", "ok": False,
                                  "error": None, "items": [], "counts": _counts([]), "changed": 0, "failed": 0}
        provider = None
        try:
            r.log(f"── NAS {integ.id} ({provider_class(integ).label})")
            provider = self.open(integ)
            cfg: NasConfig = provider.config
            nfs = desired_nfs(cfg, self.store.list_machines(), self.address)
            owned = Owned.load(self.store.integration_state(integ.id), provider.nas_id())
            if owned.moved:
                r.log("  ! this is another NAS than the one Proxer managed under this connection: nothing on it "
                      "counts as Proxer's")
            have = self.read(provider)
            diff = Diff(cfg, nfs, have, owned)
            if apply:
                self._apply(r, provider, diff.steps, owned, delete, report)
                have = self.read(provider)  # the report shows what is there now
                names = {d.name for d in have.datasets}
                # a dataset of a pool that is not there (exported, offline) is still Proxer's
                owned.datasets = {n for n in owned.datasets if n in names or n.split("/")[0] not in have.pools}
                owned.nfs = {h.id: h.path for h in have.nfs if owned.has(h)}
                owned.smb = {h.id: h.name.lower() for h in have.smb if owned.has(h)}
                self._save(integ.id, owned)
                diff = Diff(cfg, nfs, have, owned)
            report["items"] = diff.items
            report["counts"] = counts = _counts(diff.items)
            self._log_items(r, diff.items, apply)
            if report["failed"]:
                report["error"] = f"{report['failed']} change(s) failed (see the run's log)"
            elif counts["error"]:
                report["error"] = f"{counts['error']} item(s) cannot be done as wanted (see the items)"
            report["ok"] = report["error"] is None
        except IntegrationError as e:
            report["error"] = str(e)
            r.log(f"  ✘ {integ.id}: {e}")
            log.warning("nas %s of connection %s failed: %s", report["mode"], integ.id, e)
        finally:
            if provider is not None:
                try:
                    provider.close()
                except Exception as e:  # noqa: BLE001 - closing must not change the result
                    log.debug("connection %s: close failed: %s", integ.id, type(e).__name__)
        self.store.update_integration_state(
            integ.id, nas=report,
            status={"ok": report["ok"], "checked": report["checked"],
                    "message": report["error"] or _summary(report["counts"])})
        r.event("nas", integration=integ.id, mode=report["mode"], ok=report["ok"], error=report["error"],
                counts=report["counts"], items=[it for it in report["items"] if it["status"] not in ("ok", "foreign")])
        return report

    def _apply(self, r: Reporter, p: NasProvider, steps: list[Step], owned: Owned, delete: bool,
               report: dict) -> None:
        for s in steps:
            what = f"{KINDS[s.kind]} {s.key}"
            if s.action == "delete":
                if not delete:
                    continue
                if report["failed"]:
                    # its replacement may be what failed: people would be left without a share
                    r.log(f"  ! {what} stays for now: something else failed")
                    continue
            try:
                self._step(p, s, owned)
                report["changed"] += 1
                r.log({"create": f"  + {what} created", "delete": f"  - {what} removed, its files stay",
                       "update": f"  ~ {what} " + ("started" if s.kind == "service" else "changed")}[s.action])
            except IntegrationError as e:
                report["failed"] += 1
                r.log(f"  ✘ {what}: {e}")
                if e.kind in ("connect", "timeout"):
                    raise  # the connection is gone: every further step would fail the same way
            finally:
                # after every step: a run that dies half way must not forget what it created
                self._save(p.integration.id, owned)

    @staticmethod
    def _step(p: NasProvider, s: Step, owned: Owned) -> None:
        if s.kind == "service":
            p.start_service(s.key)
        elif s.kind == "dataset":
            if s.action == "create":
                p.create_dataset(s.spec)
                owned.datasets.add(s.key)
            else:
                p.update_dataset(s.spec, s.fields)
        elif s.action == "delete":
            p.delete_share(s.kind, s.old.id)
            (owned.nfs if s.kind == "nfs" else owned.smb).pop(s.old.id, None)
        elif s.kind == "nfs":
            if s.action == "create":
                owned.nfs[p.create_nfs(s.spec)] = s.spec.path
            else:
                p.update_nfs(s.old.id, s.spec)
        elif s.action == "create":
            owned.smb[p.create_smb(s.spec)] = s.spec.key
        else:
            p.update_smb(s.old.id, s.spec)

    @staticmethod
    def _log_items(r: Reporter, items: list[dict], applied: bool) -> None:
        for it in items:
            name = f"{KINDS[it['kind']]} {it['key']}"
            what = ", ".join(c["field"] for c in it["changes"])
            line = {"create": f"  + {name}: missing", "update": f"  ~ {name}: differs ({what})",
                    "conflict": f"  ! {name}: conflict: {it['note']} ({what}) (left alone; take it over on the "
                                "connection's NAS page)",
                    "error": f"  ✘ {name}: {it['note']}",
                    "delete": f"  - {name}: Proxer's, no longer wanted"}.get(it["status"])
            if line is None and it["status"] == "foreign" and it["kind"] == "service":
                line = f"  ! {name}: {it['note']}"
            if line:
                r.log(line)
        r.log(f"  = {_summary(_counts(items))}" + (" after the apply" if applied else ""))


# --- taking over ---------------------------------------------------------------------------------------
def to_spec(have: Dataset | NfsShare | SmbShare) -> DatasetSpec | NfsShareSpec | SmbShareSpec:
    """What is on the NAS as an entry of the desired state. Raises IntegrationError when an entry cannot
    hold it: the next apply would then change it."""
    try:
        if isinstance(have, Dataset):
            return DatasetSpec.model_validate({
                "name": have.name, "kind": have.kind, "comment": have.comment, "compression": have.compression,
                **({"size_gib": math.ceil(have.size / GIB)} if have.kind == "volume"
                   else {"quota_gib": math.ceil(have.quota / GIB) or None})})
        if isinstance(have, NfsShare):
            return NfsShareSpec(path=have.path, comment=have.comment, clients=have.hosts, networks=have.networks,
                                everyone=not (have.hosts or have.networks), readonly=have.readonly,
                                access=have.access, map_user=have.map_user, map_group=have.map_group,
                                enabled=have.enabled)
        return SmbShareSpec(name=have.name, path=have.path, comment=have.comment, readonly=have.readonly,
                            browsable=have.browsable, enabled=have.enabled,
                            purpose=have.purpose if have.purpose in ("multiprotocol", "timemachine") else "default")
    except ValidationError as e:
        msgs = "; ".join(f"{'.'.join(map(str, err['loc'])) or 'entry'}: {err['msg']}" for err in e.errors())
        raise IntegrationError(f"it has settings Proxer cannot manage, so it stays with the NAS: {msgs}",
                               kind="config") from None


class Adopt:
    """Take over a dataset or share that Proxer does not own. One the connection wants already (a conflict)
    only becomes Proxer's; any other is also written into the desired state as it is. Nothing changes on the
    NAS; the next apply may."""

    def __init__(self, store: Any, address: Callable[[Machine], str | None], integration_id: str, kind: str,
                 key: str, share_id: int | None, actor: str):
        self.store, self.runner, self.actor = store, NasRunner(store, address, actor), actor
        self.integ = self.runner.targets([integration_id])[0]
        provider = self.runner.open(self.integ)
        try:
            self.host = provider.nas_id()
            rows = {"dataset": provider.list_datasets, "nfs": provider.list_nfs, "smb": provider.list_smb}[kind]()
            cfg: NasConfig = provider.config
        finally:
            provider.close()
        hits = [h for h in rows if (h.name if kind != "nfs" else h.path).lower() == key.lower()
                and (share_id is None or getattr(h, "id", None) == share_id)]
        if len(hits) != 1:
            raise IntegrationError(f"the NAS has {'no' if not hits else 'several'} {KINDS[kind]}"
                                   f"{'s' if hits else ''} {key} now: check again", kind="conflict")
        self.have = hits[0]
        self.kind = kind
        self.new: Integration | None = None  # the connection to save, when the desired state changes
        specs: list = {"dataset": cfg.datasets, "nfs": cfg.nfs, "smb": cfg.smb}[kind]
        wanted = {s.key.rstrip("/") for s in specs}
        ident = self.have.name if kind == "dataset" else self.have.path.rstrip("/") if kind == "nfs" \
            else self.have.name.lower()
        if ident not in wanted:
            specs.append(to_spec(self.have))
            self.new = self.integ.model_copy(update={"config": cfg.model_dump(mode="json", exclude_none=True)})

    def save(self) -> None:
        """Save the connection (the caller commits) and record the ownership."""
        with self.store.lock:
            if self.new is not None:
                self.store.save_integration(self.new)
            owned = Owned.load(self.store.integration_state(self.integ.id), self.host)
            owned.add(self.have)
            self.runner._save(self.integ.id, owned)
        log.info("connection %s: %s took over the %s %s", self.integ.id, self.actor, KINDS[self.kind],
                 getattr(self.have, "name", None) or self.have.path)

    def check(self) -> dict:
        """The new report."""
        return self.runner.one(NullReporter(), self.new or self.integ, apply=False)
