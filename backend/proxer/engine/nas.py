"""Datasets, volumes and shares on a NAS (TrueNAS): what a nas connection should hold, how that differs
from what it holds, the apply, and taking over what is there already.

The desired state has two places: job steps ``nas-share`` (``jobs/<id>.yaml``, one folder and its shares each), and
the connection (``integrations/<id>.yaml``: ``config.datasets``, ``config.nfs``, ``config.smb``), where volumes are and
where everything was before there were such steps. ``wanted`` joins the two; a step wins. A share that only a job
wanted is not removed when the job goes: whoever deletes a finished setup job must not lose the share it made.

An NFS share names its clients as addresses, networks or machines; a machine's address is looked up like the DNS
records do (static address, else the address Proxer last saw; unknown = an error of that share, never a guess).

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

from ..integrations import IntegrationError, open_provider, parse_config, provider_class
from ..integrations.nas import (
    GIB,
    Dataset,
    DatasetSpec,
    NasConfig,
    NasProvider,
    NasShareOpts,
    NfsShare,
    NfsShareSpec,
    NfsWrite,
    Service,
    SmbShare,
    SmbShareSpec,
)
from ..models import Integration, JobDef, Machine, PipelineStep, Stage
from . import NullReporter, Reporter

log = logging.getLogger(__name__)
MAX_FOREIGN = 500  # foreign items kept in a report, per kind
STATUSES = ("ok", "create", "update", "conflict", "error", "delete", "foreign")
SHARE_STEP = "nas-share"
SHARES_JOB = "nas-shares"  # where a share goes that is made on a page or in the form of a module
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


@dataclass(frozen=True)
class JobShare:
    """A step ``nas-share`` of a job definition."""
    job: str
    step: str
    opts: NasShareOpts

    @property
    def keys(self) -> set[tuple[str, str]]:
        """The items of a report this step is about."""
        smb = self.opts.smb_spec()
        parts = self.opts.name.split("/")
        return {*(("dataset", "/".join(parts[:n])) for n in range(2, len(parts) + 1) if self.opts.dataset),
                *([("nfs", self.opts.path), ("service", "nfs")] if self.opts.nfs is not None else []),
                *([("smb", smb.key), ("service", "smb")] if smb else [])}

    def changes(self, kind: str, key: str, action: str) -> bool:
        """Is this change part of the step? The datasets above its folder are only created, never changed."""
        k = (kind, key.lower() if kind == "smb" else key)
        return k in self.keys and (kind != "dataset" or key == self.opts.name or action == "create")

    @property
    def settings(self) -> tuple[Any, ...] | None:
        """What the step says about its dataset, None when it only wants it to be there."""
        said = (self.opts.quota_gib, self.opts.compression)
        return said if self.opts.dataset and said != (None, "inherit") else None

    @property
    def shares(self) -> set[tuple[str, str]]:
        return {k for k in self.keys if k[0] in ("nfs", "smb")}


def shares_of(jd: JobDef, connection: str) -> list[JobShare]:
    return [JobShare(jd.id, st.name, NasShareOpts.model_validate(st.options)) for stage in jd.stages
            for st in stage.steps if st.action == SHARE_STEP and st.target == connection]


def job_shares(store: Any, connection: str) -> list[JobShare]:
    """The steps of every job that want something on this NAS."""
    return [s for jd in sorted(store.list_jobdefs(), key=lambda j: j.id) for s in shares_of(jd, connection)]


def share_clashes(store: Any, jd: JobDef) -> list[str]:
    """Why the ``nas-share`` steps of a job to save cannot stand next to what is wanted already: two places that
    describe one share would undo each other."""
    out = []
    for conn in sorted({st.target for stage in jd.stages for st in stage.steps
                        if st.action == SHARE_STEP and st.target}):
        integ = store.get_integration(conn)
        try:
            if integ is None or "nas" not in provider_class(integ).capabilities:
                if integ is not None:
                    out.append(f"connection '{conn}' is not a NAS connection")
                continue
            cfg = parse_config(provider_class(integ), integ.config)
        except IntegrationError as e:
            out.append(str(e))
            continue
        seen = {("nfs", s.key): f"the connection {conn}" for s in cfg.nfs}
        seen |= {("smb", s.key): f"the connection {conn}" for s in cfg.smb}
        seen |= {k: f"the job {s.job}" for s in job_shares(store, conn) if s.job != jd.id for k in s.shares}
        sets = {d.name: ((d.quota_gib, d.compression), f"the connection {conn}") for d in cfg.datasets}
        for s in job_shares(store, conn):
            if s.job != jd.id and s.settings:
                sets.setdefault(s.opts.name, (s.settings, f"the job {s.job}"))
        for s in shares_of(jd, conn):
            if s.settings:
                there, where = sets.setdefault(s.opts.name, (s.settings, f"the step {s.step}"))
                if there != s.settings:
                    out.append(f"{s.step}: the dataset {s.opts.name} has another quota or compression in {where}")
            for k in sorted(s.shares):
                if k in seen:
                    out.append(f"{s.step}: the {KINDS[k[0]]} {k[1]} is in {seen[k]} already")
                seen[k] = f"the step {s.step}"
    return out


def config_clashes(store: Any, connection: str, cfg: NasConfig) -> list[str]:
    """The same for a connection to save: what of it a job wants already."""
    out = []
    for s in job_shares(store, connection):
        out += [f"the {KINDS[kind]} {x.key} is in the job {s.job} already" for kind, specs in
                (("nfs", cfg.nfs), ("smb", cfg.smb)) for x in specs if (kind, x.key) in s.shares]
        out += [f"the dataset {d.name} has another quota or compression in the job {s.job}" for d in cfg.datasets
                if s.settings and d.name == s.opts.name and s.settings != (d.quota_gib, d.compression)]
    return out


@dataclass
class Wanted:
    """What Proxer wants on a NAS, from the connection and the jobs."""
    config: NasConfig
    steps: list[JobShare] = field(default_factory=list)
    jobs: dict[tuple[str, str], str] = field(default_factory=dict)  # (kind, key) of a share -> the job it is from

    def with_datasets(self, have: Actual, owned: Owned) -> tuple[NasConfig, dict[tuple[str, str], str]]:
        """The config with the datasets the steps need: those that are missing, and Proxer's own. A dataset that is
        there and not Proxer's stays as it is: a step wants a place for its share, not other settings on it."""
        cfg, jobs = self.config.model_copy(deep=True), dict(self.jobs)
        there = {d.name: d for d in have.datasets}
        listed = {d.name for d in cfg.datasets}
        shared = {s.path.rstrip("/") for s in [*have.nfs, *have.smb]}
        for st in sorted(self.steps, key=lambda s: s.settings is None):  # one that says more about a dataset wins
            o = st.opts
            if not o.dataset or (o.name not in there and o.path in shared):  # a plain folder that is shared already
                continue
            parts = o.name.split("/")
            for n in range(2, len(parts) + 1):
                name, leaf = "/".join(parts[:n]), n == len(parts)
                have_it = there.get(name)
                if name in listed or (have_it and not (leaf and owned.has(have_it))):
                    continue
                cfg.datasets.append(o.dataset_spec() if leaf else DatasetSpec(name=name))
                listed.add(name)
                jobs[("dataset", name)] = st.job
        return cfg, jobs


def wanted(store: Any, connection: str, cfg: NasConfig) -> Wanted:
    """The connection's config with the shares of the job steps in it. A step wins over an entry of the connection,
    the first step over a later one; saving a job refuses both, but a file can be written by hand."""
    steps, jobs = job_shares(store, connection), {}
    nfs, smb = {}, {}
    for st in steps:
        for kind, spec, into in (("nfs", st.opts.nfs_spec(), nfs), ("smb", st.opts.smb_spec(), smb)):
            if spec is not None and spec.key not in into:
                into[spec.key] = spec
                jobs[(kind, spec.key)] = st.job
    if not steps:
        return Wanted(cfg)
    return Wanted(cfg.model_copy(update={
        "nfs": [*(s for s in cfg.nfs if s.key not in nfs), *nfs.values()],
        "smb": [*(s for s in cfg.smb if s.key not in smb), *smb.values()]}), steps, jobs)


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
    jobs: dict[str, JobDef] = field(default_factory=dict)  # by id: those with shares on this NAS, and SHARES_JOB


def share_source(integ: Integration, path: str) -> str:
    """An NFS share of a NAS connection as a machine names it: ``server:/path``."""
    host = urlsplit(integ.endpoint).hostname or ""
    return f"{f'[{host}]' if ':' in host else host}:{path.rstrip('/')}"


@dataclass
class Placed:
    """Where a share was written: the changed connection config or the changed job."""
    config: dict[str, Any] | None = None
    job: JobDef | None = None


def with_share(look: Look, connection: str, path: str, *, machines: list[str] | None = None,
               clients: list[str] | None = None, comment: str = "", access: str = "root", only: bool = False) -> Placed:
    """Let these machines and clients mount an NFS share of ``path``. A share that is wanted already, by a job or by
    the connection, gets them added where it stands and stays as it is otherwise; a new one becomes a step of the
    job ``nas-shares``. ``access``: root of a new share's clients, root by default: a new dataset belongs to root,
    so with ``squash`` nobody could write to it. ``only``: the share is for these clients alone; one that lets
    others in is refused, a single other address counts as the client's former one."""
    cfg = look.config.model_copy(deep=True)
    path = path.rstrip("/")
    who = {"machines": machines or [], "clients": clients or []}
    there = [s for s in look.nfs if s.path.rstrip("/") == path]
    if there and not any(s.id in look.owned for s in there):
        raise ShareError(f"the share {path} is on the NAS already and not managed by Proxer: take it over on the page "
                         "Storage first")

    def let_in(spec: NfsShareSpec) -> None:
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

    for found in look.jobs.values():
        jd = found.model_copy(deep=True)
        for st in (x for stage in jd.stages for x in stage.steps):
            if st.action != SHARE_STEP or st.target != connection:
                continue
            opts = NasShareOpts.model_validate(st.options)
            spec = opts.nfs_spec()
            if opts.path == path and spec is not None:
                let_in(spec)
                st.options["nfs"] = spec.model_dump(mode="json", exclude_defaults=True, exclude={"path", "comment"})
                return Placed(job=jd)
    spec = next((s for s in cfg.nfs if s.path == path), None)
    if spec is not None:
        let_in(spec)
        return Placed(config=cfg.model_dump(mode="json", exclude_defaults=True))
    pool = path.removeprefix("/mnt/").split("/")[0]
    there = any(d.mountpoint == path for d in look.datasets)
    if not there and pool not in look.pools:
        raise ShareError(f"the NAS has no pool '{pool}' (it has {', '.join(look.pools) or 'none'})")
    spec = NfsShareSpec(path=path, comment=comment, access=access, **who)
    nfs = spec.model_dump(mode="json", exclude_defaults=True, exclude={"path", "comment"})
    return Placed(job=add_step(look.jobs.get(SHARES_JOB), connection, {
        "path": path, **({"comment": comment} if comment else {}), "nfs": nfs,
        **({"dataset": False} if there else {})}))  # it keeps its quota and the rest


def share_step(connection: str, options: dict[str, Any]) -> PipelineStep:
    """A ``nas-share`` step for these options."""
    opts = NasShareOpts.model_validate(options)
    return PipelineStep(name=opts.path[-80:], action=SHARE_STEP, target=connection,
                        options=opts.model_dump(mode="json", exclude_defaults=True))


def add_step(jd: JobDef | None, connection: str, options: dict[str, Any]) -> JobDef:
    """The job ``nas-shares`` (new when ``jd`` is None) with one more step: at the end of its last stage of shares."""
    step = share_step(connection, options)
    if jd is None:
        return JobDef(id=SHARES_JOB, name="Shares on the NAS", description="One step per folder: its dataset and its "
                      "shares. Can run again at any time.", stages=[Stage(name="Shares", steps=[step])])
    jd = jd.model_copy(deep=True)
    if (stage := next((s for s in reversed(jd.stages) if all(x.action == SHARE_STEP for x in s.steps)), None)):
        stage.steps.append(step)
    else:
        jd.stages.append(Stage(name="Shares", steps=[step]))
    return jd


def move_to_job(cfg: NasConfig, jd: JobDef | None, connection: str) -> tuple[NasConfig, JobDef | None, int]:
    """The datasets and shares of a connection as steps of the job ``nas-shares``: (what stays in the connection, the
    job, how many entries moved). Volumes stay. A folder with one NFS and one SMB share becomes one step."""
    sets = {f"/mnt/{d.name}": d for d in cfg.datasets if d.kind == "filesystem"}
    rows: dict[str, dict[str, Any]] = {p: {} for p in sets}
    extra: list[tuple[str, dict[str, Any]]] = []
    for kind, specs in (("nfs", cfg.nfs), ("smb", cfg.smb)):
        for s in specs:
            share = s.model_dump(mode="json", exclude_defaults=True, exclude={"path", "comment"})
            if kind == "smb":
                share["purpose"] = s.purpose  # next to an NFS share it would default to another one
            row = rows.setdefault(s.path, {})
            comment = row.get("comment", s.comment)
            if kind in row or (row and comment != s.comment):  # a step has one of each, and one comment
                extra.append((s.path, {kind: share, "comment": s.comment}))
            else:
                row.update({kind: share, "comment": s.comment})
    moved = len(sets) + len(cfg.nfs) + len(cfg.smb)
    for path, row in sorted([*rows.items(), *extra], key=lambda r: (r[0], "nfs" not in r[1])):
        d = sets.pop(path, None)
        if d is not None and row and row["comment"] != d.comment:  # moving changes nothing on the NAS
            jd = add_step(jd, connection, {"path": path, "comment": d.comment, "compression": d.compression,
                                           "quota_gib": d.quota_gib, "preset": d.preset})
            d = None
        if d is not None:
            row = {**row, "comment": d.comment, "compression": d.compression,
                   "quota_gib": d.quota_gib, "preset": d.preset}
        else:
            row = {**row, "dataset": False}
        jd = add_step(jd, connection, {"path": path, **row})
    return cfg.model_copy(update={"datasets": [d for d in cfg.datasets if d.kind == "volume"], "nfs": [],
                                  "smb": []}), jd, moved


# --- ownership ---------------------------------------------------------------------------------------
@dataclass
class Owned:
    """What Proxer owns on one NAS."""
    host: str = ""
    datasets: set[str] = field(default_factory=set)
    nfs: dict[int, str] = field(default_factory=dict)  # id -> path
    smb: dict[int, str] = field(default_factory=dict)  # id -> name in lower case
    from_job: set[tuple[str, int]] = field(default_factory=set)  # (kind, id) of the shares a job wanted last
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

        jobs = {(kind, e["id"]) for kind in ("nfs", "smb") for e in raw.get(kind) or []
                if isinstance(e, dict) and e.get("job") and isinstance(e.get("id"), int)}
        return cls(host=host, datasets={str(d) for d in raw.get("datasets") or []},
                   nfs=ids(raw.get("nfs"), "path"), smb=ids(raw.get("smb"), "name"), from_job=jobs)

    def to_json(self) -> dict:
        def job(kind: str, i: int) -> dict:
            return {"job": True} if (kind, i) in self.from_job else {}

        return {"host": self.host, "datasets": sorted(self.datasets),
                "nfs": [{"id": i, "path": p, **job("nfs", i)} for i, p in sorted(self.nfs.items())],
                "smb": [{"id": i, "name": n, **job("smb", i)} for i, n in sorted(self.smb.items())]}

    def note_jobs(self, items: list[dict]) -> None:
        """Remember which of the shares are there because a job wants them; one nobody wants keeps its mark."""
        for it in items:
            if it["kind"] in ("nfs", "smb") and it["id"] is not None and it["status"] not in ("foreign", "delete"):
                (self.from_job.add if it["job"] else self.from_job.discard)((it["kind"], it["id"]))

    def note_shares(self, shares: set[tuple[str, str]]) -> None:
        """Mark the shares with these (kind, key): a job wants or wanted them."""
        self.from_job |= {("nfs", i) for i, p in self.nfs.items() if ("nfs", p.rstrip("/")) in shares}
        self.from_job |= {("smb", i) for i, n in self.smb.items() if ("smb", n) in shares}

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

    def __init__(self, cfg: NasConfig, nfs: list[WantedNfs], have: Actual, owned: Owned,
                 jobs: dict[tuple[str, str], str] | None = None):
        self.cfg, self.have, self.owned, self.jobs = cfg, have, owned, jobs or {}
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
        job = None if status in ("foreign", "delete") else self.jobs.get((kind, key.lower() if kind == "smb" else key))
        self.items.append({"kind": kind, "key": key, "status": status, "id": getattr(have, "id", None), "job": job,
                           "owned": have is not None and not isinstance(have, Service) and self.owned.has(have),
                           "changes": changes or [], "note": note,
                           "unmapped": list(getattr(have, "unmapped", [])), **(info or {})})

    def _foreign(self, kind: str, rest: list[Any], info: Callable[[Any], dict], key: Callable[[Any], str]) -> None:
        for h in rest[:MAX_FOREIGN]:
            mine = self.owned.has(h)
            if mine and (kind, getattr(h, "id", None)) in self.owned.from_job:
                self._item(kind, key(h), "foreign", h, info=info(h),
                           note="made by a job that no longer wants it. It stays until you remove it on the NAS")
            elif mine and kind != "dataset":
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
            return Look(p.config, p.list_pools(), p.list_datasets(), p.list_nfs(), set(owned.nfs),
                        self.jobs_of(integ.id))
        finally:
            p.close()

    def jobs_of(self, connection: str) -> dict[str, JobDef]:
        """The jobs with shares on this NAS, and the one new shares go to."""
        return {jd.id: jd for jd in self.store.list_jobdefs() if jd.id == SHARES_JOB or shares_of(jd, connection)}

    def share(self, r: Reporter, connection: str, options: dict[str, Any]) -> bool:
        """The job step ``nas-share``: this folder and its shares, nothing else on the NAS. Unlike ``nas-apply`` it
        fails when something is in the way (a conflict): what comes after it in the job needs the share."""
        opts = NasShareOpts.model_validate(options)
        step = JobShare("", opts.path, opts)
        try:
            integ = self.targets([connection])[0]
        except IntegrationError as e:
            r.log(f"✘ {e}")
            return False
        have = {k for s in job_shares(self.store, connection) if s.opts == opts for k in s.keys}
        if not step.keys <= have:
            r.log(f"✘ {opts.path}: the job was changed while it was started; start it again")
            return False
        return self.one(r, integ, apply=True, delete=False, only=step)["ok"]

    @staticmethod
    def read(p: NasProvider) -> Actual:
        return Actual(p.list_pools(), p.list_datasets(), p.list_nfs(), p.list_smb(), p.services())

    def _save(self, integration_id: str, owned: Owned) -> None:
        self.store.update_integration_state(integration_id, nas_owned=owned.to_json())

    def one(self, r: Reporter, integ: Integration, apply: bool, delete: bool = True,
            only: JobShare | None = None) -> dict:
        """Check (and apply) one connection; the report is saved and returned. Never raises for a
        problem of the connection: that is the report's ``error``. ``only``: change what this step is about and
        judge that alone (``ok`` of the answer); the saved report is about the whole NAS all the same."""
        report: dict[str, Any] = {"checked": time.time(), "mode": "apply" if apply else "check", "ok": False,
                                  "error": None, "items": [], "counts": _counts([]), "changed": 0, "failed": 0}
        provider, mine = None, None

        def about(kind: str, key: str, action: str) -> bool:
            return only is None or only.changes(kind, key, action)

        try:
            r.log(f"── NAS {integ.id} ({provider_class(integ).label})")
            provider = self.open(integ)
            want = wanted(self.store, integ.id, provider.config)
            nfs = desired_nfs(want.config, self.store.list_machines(), self.address)
            owned = Owned.load(self.store.integration_state(integ.id), provider.nas_id())
            if owned.moved:
                r.log("  ! this is another NAS than the one Proxer managed under this connection: nothing on it "
                      "counts as Proxer's")
            have = self.read(provider)
            cfg, jobs = want.with_datasets(have, owned)
            diff = Diff(cfg, nfs, have, owned, jobs)
            if apply:
                owned.note_jobs(diff.items)
                self._apply(r, provider, [s for s in diff.steps if about(s.kind, s.key, s.action)], owned, delete,
                            report, set(want.jobs))
                have = self.read(provider)  # the report shows what is there now
                names = {d.name for d in have.datasets}
                # a dataset of a pool that is not there (exported, offline) is still Proxer's
                owned.datasets = {n for n in owned.datasets if n in names or n.split("/")[0] not in have.pools}
                owned.nfs = {h.id: h.path for h in have.nfs if owned.has(h)}
                owned.smb = {h.id: h.name.lower() for h in have.smb if owned.has(h)}
                cfg, jobs = want.with_datasets(have, owned)
                diff = Diff(cfg, nfs, have, owned, jobs)
            before = set(owned.from_job)
            owned.note_jobs(diff.items)
            if apply or owned.from_job != before:
                self._save(integ.id, owned)
            report["items"] = diff.items
            report["counts"] = counts = _counts(diff.items)
            mine = [it for it in diff.items if about(it["kind"], it["key"], it["status"])]
            self._log_items(r, mine, apply)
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
        if only is not None:
            open_ = [it for it in mine or [] if it["status"] not in ("ok", "foreign")]
            return {**report, "ok": mine is not None and not report["failed"] and not open_}
        return report

    def _apply(self, r: Reporter, p: NasProvider, steps: list[Step], owned: Owned, delete: bool,
               report: dict, jobs: set[tuple[str, str]]) -> None:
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
                owned.note_shares(jobs)  # at once: the job may be gone before the next look at the NAS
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
    """Take over a dataset or share that Proxer does not own. One that is wanted already (a conflict) only becomes
    Proxer's; any other is also written into the desired state as it is: a step of the job ``nas-shares``, a volume
    into the connection. Nothing changes on the NAS; the next apply may."""

    def __init__(self, store: Any, address: Callable[[Machine], str | None], integration_id: str, kind: str,
                 key: str, share_id: int | None, actor: str):
        self.store, self.runner, self.actor = store, NasRunner(store, address, actor), actor
        self.integ = self.runner.targets([integration_id])[0]
        self.job: JobDef | None = None  # the job to save, when the desired state changes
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
        want = wanted(store, integration_id, cfg)
        full, self.jobs = want.config, set(want.jobs)
        there = {s.key.rstrip("/") for s in {"dataset": full.datasets, "nfs": full.nfs, "smb": full.smb}[kind]}
        ident = self.have.name if kind == "dataset" else self.have.path.rstrip("/") if kind == "nfs" \
            else self.have.name.lower()
        if ident not in there:
            spec = to_spec(self.have)
            if isinstance(spec, DatasetSpec) and spec.kind == "volume":
                specs.append(spec)
                self.new = self.integ.model_copy(update={"config": cfg.model_dump(mode="json", exclude_none=True)})
                return
            # as it is: with every setting in the step, so that no default of a new share changes it
            one = NasConfig(**{{"dataset": "datasets"}.get(kind, kind): [spec]})
            try:
                self.job = move_to_job(one, store.get_jobdef(SHARES_JOB), integration_id)[1]
            except ValidationError as e:
                raise IntegrationError("the job nas-shares does not load: " + "; ".join(
                    x["msg"] for x in e.errors()), kind="config") from None

    def save(self) -> None:
        """Save the job or the connection (the caller commits) and record the ownership."""
        with self.store.lock:
            if self.job is not None:
                self.store.save_jobdef(self.job, actor=self.actor)
            if self.new is not None:
                self.store.save_integration(self.new)
            owned = Owned.load(self.store.integration_state(self.integ.id), self.host)
            owned.add(self.have)
            owned.note_shares(self.jobs)
            if self.job is not None and self.kind != "dataset":
                owned.from_job.add((self.kind, self.have.id))
            self.runner._save(self.integ.id, owned)
        log.info("connection %s: %s took over the %s %s", self.integ.id, self.actor, KINDS[self.kind],
                 getattr(self.have, "name", None) or self.have.path)

    def check(self) -> dict:
        """The new report."""
        return self.runner.one(NullReporter(), self.new or self.integ, apply=False)
