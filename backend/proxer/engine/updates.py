"""Pending updates on a guest, and applying them. Agentless: everything goes over SSH.

Two sources:

* **apt**: ``apt-get update``, then a simulated ``apt-get upgrade --with-new-pkgs`` (the stable
  apt interface, and exactly what an upgrade would do). Packages from a ``*-security`` pocket
  are flagged. ``/var/run/reboot-required`` (and ``.pkgs``) tells whether a reboot is due, and so does a kernel
  that is newer than the running one: Debian writes that file only with extra packages.
* **docker** (only when docker is installed and running): the running containers, grouped by
  compose project, and for each image tag whether the registry has a newer image. Nothing is
  pulled: the local ``RepoDigests`` are compared with the registry digest from
  ``docker buildx imagetools inspect`` (the buildx plugin ships with the docker module).
  A fixed tag (``app:v4.0.1``) never gets a new digest: imageversions.py looks for higher tags.
  Registry errors (rate limits, private registries) make that one image "unknown".

``upgrade`` runs ``apt-get upgrade --with-new-pkgs`` (installs new dependencies, e.g. a new
kernel, but never removes packages the way ``dist-upgrade`` can), then ``docker compose pull``
and ``up -d`` per compose stack, an optional ``docker image prune`` and an optional reboot: with ``reboot`` when the
machine asks for it, with ``force_reboot`` (one named machine only) in any case. It counts as done once the machine
answers with another boot ID than before.

A staged update (``pilot`` in the options, see ``Engine.update``) asks every machine after its update
whether its services are up (``wait_healthy``): the system has finished starting, no unit failed that
was fine before, and every container that ran before runs again. It asks until that holds, at most
``health_timeout`` seconds.
"""
from __future__ import annotations

import json
import re
import shlex
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from . import Reporter
from .imageversions import has_version, newer, parse_ref
from .masking import Masks
from .servicechecks import ask_all
from .ssh import Connection, Result
from .steplog import recorded
from .steps import APT_ENV

UNREACHABLE_RC = 255  # what ssh returns when it cannot connect
BACK_WITHIN = 300.0  # seconds a machine may take to come back after a reboot
HOST_BACK_WITHIN = 900.0  # the same for a physical host: its firmware is slow, and a Proxmox host ends its guests first
BOOT_ID = "cat /proc/sys/kernel/random/boot_id 2>/dev/null || true"  # another one after every start, in a container too
SECTION = re.compile(r"^@@(\S+)(?: (.*))?$")
INST = re.compile(r"^Inst (\S+) (?:\[([^\]]*)\] )?\((\S+)(.*?)\)(?: \[.*\])?\s*$")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass
class AptPackage:
    name: str
    current: str | None  # None: a new package (a dependency, e.g. a new kernel)
    candidate: str
    origin: str = ""
    security: bool = False


@dataclass
class Container:
    name: str
    image: str  # the reference the container was started from, e.g. traefik/whoami:latest
    image_id: str = ""
    project: str | None = None
    service: str | None = None
    state: str = ""
    # current | outdated (registry has a newer image) | recreate (a newer image is already
    # pulled, the container still runs the old one) | pinned (by digest) | local (built here,
    # no registry digest) | unknown (registry not reachable, rate limit, ...)
    status: str = "unknown"
    note: str = ""
    # higher versions than a fixed tag, [{tag, major}] (engine/imageversions.py), and why there is no answer
    newer: list[dict[str, Any]] = field(default_factory=list)
    version_note: str = ""


@dataclass
class Stack:
    name: str
    status: str = ""
    working_dir: str | None = None
    config_files: list[str] = field(default_factory=list)
    containers: list[str] = field(default_factory=list)
    outdated: int = 0


@dataclass
class UpdateReport:
    vm: str
    host: str | None = None
    checked: float = field(default_factory=time.time)
    ok: bool = True
    error: str | None = None
    os: str = ""
    apt_supported: bool = False
    apt_error: str | None = None
    packages: list[AptPackage] = field(default_factory=list)
    held: list[str] = field(default_factory=list)  # kept back or deferred (phased) by apt
    reboot_required: bool = False
    reboot_packages: list[str] = field(default_factory=list)
    docker: bool = False
    docker_error: str | None = None
    stacks: list[Stack] = field(default_factory=list)
    containers: list[Container] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {"packages": len(self.packages), "security": sum(p.security for p in self.packages),
                "reboot": self.reboot_required,
                "images_outdated": sum(c.status in ("outdated", "recreate") for c in self.containers),
                "images_newer": sum(bool(c.newer) for c in self.containers),
                "images_unknown": sum(c.status == "unknown" for c in self.containers)}

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "summary": self.summary()}


# --- scripts ---------------------------------------------------------------------------------
# Prints the package of an installed kernel that is newer than the running one, if there is one. A kernel that is no
# package of this system (in a container: the one of its host) has no answer.
NEWER_KERNEL = r"""newer_kernel() {
  command -v dpkg-query >/dev/null 2>&1 || return 0
  local best pkg st ver
  best=$(dpkg-query -W -f='${db:Status-Abbrev} ${Version}' "linux-image-$(uname -r)" 2>/dev/null) || return 0
  case "$best" in ii*) best=${best##* } ;; *) return 0 ;; esac
  local found=""
  while read -r st pkg ver; do
    case "$st $pkg" in *-dbg) ;; "ii linux-image-"[0-9]*.*)
      if dpkg --compare-versions "$ver" gt "$best"; then best=$ver; found=$pkg; fi ;;
    esac
  done < <(dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' 'linux-image-*' 2>/dev/null)
  [ -z "$found" ] || echo "$found"
}
"""
CHECK_SCRIPT = NEWER_KERNEL + """\
set -uo pipefail
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
echo "@@os"
( . /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-}" ) || true
if command -v apt-get >/dev/null 2>&1; then
  echo "@@apt-update"
  # without an answer from a mirror apt-get only warns, exits with 0 and goes on with the old lists
  if out=$(apt-get update -q -o DPkg::Lock::Timeout=300 2>&1) &&
    ! printf '%s\\n' "$out" | grep -q '^W: \\(Failed to fetch\\|Some index files failed\\)'; then echo ok
  else echo failed; printf '%s\\n' "$out" | grep '^[EW]: ' | tail -n 5; fi
  echo "@@apt-sim"
  apt-get -s -o Debug::NoLocking=1 -o APT::Get::Show-User-Simulation-Note=false upgrade --with-new-pkgs 2>&1 || true
fi
echo "@@reboot"
kernel=$(newer_kernel)
if [ -f /var/run/reboot-required ]; then echo yes; cat /var/run/reboot-required.pkgs 2>/dev/null || true
elif [ -n "$kernel" ]; then echo yes; echo "$kernel"
else echo no; fi
echo "@@docker"
if command -v docker >/dev/null 2>&1; then
  if ! docker info >/dev/null 2>&1; then echo down; exit 0; fi
  echo yes
  echo "@@containers"
  ids=$(docker ps -q)
  if [ -n "$ids" ]; then docker inspect $ids; else echo '[]'; fi
  echo "@@images"
  imgs=$(docker ps --format '{{.ID}}' | xargs -r docker inspect --format '{{.Image}}' | sort -u)
  if [ -n "$imgs" ]; then docker image inspect $imgs; else echo '[]'; fi
  echo "@@compose"
  docker compose ls --all --format json 2>/dev/null || echo '[]'
else
  echo no
fi
"""
REBOOT_DUE = NEWER_KERNEL + '[ -f /var/run/reboot-required ] || [ -n "$(newer_kernel)" ] && echo yes || echo no\n'


def registry_script(refs: list[str]) -> str:
    """One registry lookup per image reference, each in its own section; never pulls."""
    out = ["set -uo pipefail", "export LC_ALL=C",
           "if ! docker buildx version >/dev/null 2>&1; then echo '@@nobuildx'; exit 0; fi"]
    for i, ref in enumerate(refs):
        out.append("o=$(timeout 45 docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "
                   f"{shlex.quote(ref)} 2>&1); rc=$?; echo \"@@ref {i} $rc\"; "
                   # buildx 0.13 (Debian's package) ignores this --format and prints the whole index: the
                   # first digest is the index's own, the later ones belong to single platforms
                   "if [ $rc = 0 ]; then printf '%s\\n' \"$o\" | grep -m1 -oE 'sha256:[0-9a-f]{64}'; "
                   "else printf '%s\\n' \"$o\" | tail -n 5; fi")
    return "\n".join(out) + "\n"


def sections(out: str) -> dict[str, list[str]]:
    """Split ``@@name`` marked output into {name: lines}. ``@@ref 3 0`` becomes ``ref 3 0``."""
    res: dict[str, list[str]] = {}
    cur = "_"
    for line in out.splitlines():
        m = SECTION.match(line)
        if m:
            cur = m.group(1) + (f" {m.group(2)}" if m.group(2) else "")
            res.setdefault(cur, [])
        else:
            res.setdefault(cur, []).append(line)
    return res


# --- parsers -----------------------------------------------------------------------------------
def parse_apt_sim(lines: list[str]) -> tuple[list[AptPackage], list[str], str | None]:
    """Parse ``apt-get -s upgrade`` output: packages to install, packages held back, error."""
    pkgs: list[AptPackage] = []
    held: list[str] = []
    errors: list[str] = []
    collecting = False
    for line in lines:
        m = INST.match(line)
        if m:
            name, cur, cand, rest = m.groups()
            origin = re.sub(r"\s*\[[^\]]*\]\s*$", "", rest).strip()
            pkgs.append(AptPackage(name=name, current=cur or None, candidate=cand, origin=origin,
                                   security="security" in origin.lower()))
            collecting = False
            continue
        if line.startswith("The following packages have been kept back") or \
                line.startswith("The following upgrades have been deferred due to phasing"):
            collecting = True
            continue
        if collecting and line.startswith(" "):
            held += line.split()
            continue
        collecting = False
        if line.startswith("E: "):
            errors.append(line[3:].strip())
    return pkgs, sorted(set(held)), "; ".join(errors) or None


def _json(lines: list[str]) -> Any:
    text = "\n".join(lines).strip()
    if not text:
        return []
    try:
        return json.loads(text)
    except ValueError:
        # `docker compose ls --format json` on old versions prints one object per line
        try:
            return [json.loads(x) for x in text.splitlines() if x.strip().startswith("{")]
        except ValueError:
            return []


def normalize_ref(ref: str) -> str:
    """``nginx`` and ``docker.io/library/nginx:latest`` are the same image tag."""
    if "@" in ref:
        return ref
    for prefix in ("docker.io/", "index.docker.io/", "registry-1.docker.io/"):
        if ref.startswith(prefix):
            ref = ref[len(prefix):]
    if ref.startswith("library/"):
        ref = ref[len("library/"):]
    last = ref.rsplit("/", 1)[-1]
    return ref if ":" in last else ref + ":latest"


def parse_docker(containers: Any, images: Any, compose: Any) -> tuple[list[Container], list[Stack]]:
    imgs = {i.get("Id"): i for i in images if isinstance(i, dict)} if isinstance(images, list) else {}
    out: list[Container] = []
    for c in containers if isinstance(containers, list) else []:
        if not isinstance(c, dict):
            continue
        cfg = c.get("Config") or {}
        labels = cfg.get("Labels") or {}
        ref = cfg.get("Image") or ""
        out.append(Container(name=(c.get("Name") or "").lstrip("/"), image=ref, image_id=c.get("Image") or "",
                             project=labels.get("com.docker.compose.project"),
                             service=labels.get("com.docker.compose.service"),
                             state=(c.get("State") or {}).get("Status", "")))
        img = imgs.get(c.get("Image"), {})
        cur = out[-1]
        tags = {normalize_ref(t) for t in img.get("RepoTags") or []}
        if "@" in ref:
            cur.status, cur.note = "pinned", "pinned by digest"
        elif not img.get("RepoDigests"):
            cur.status, cur.note = "local", "built locally, no registry digest"
        elif normalize_ref(ref) not in tags:  # the tag moved to a newer, already pulled image
            cur.status, cur.note = "recreate", "a newer image is already pulled; the container runs the old one"
    stacks: dict[str, Stack] = {}
    for row in compose if isinstance(compose, list) else []:
        if isinstance(row, dict) and row.get("Name"):
            files = [f for f in str(row.get("ConfigFiles") or "").split(",") if f]
            stacks[row["Name"]] = Stack(name=row["Name"], status=str(row.get("Status") or ""), config_files=files)
    for c in out:
        if not c.project:
            continue
        st = stacks.setdefault(c.project, Stack(name=c.project))
        st.containers.append(c.name)
    for c in containers if isinstance(containers, list) else []:
        labels = ((c.get("Config") or {}).get("Labels") or {}) if isinstance(c, dict) else {}
        p, wd = labels.get("com.docker.compose.project"), labels.get("com.docker.compose.project.working_dir")
        if p in stacks and wd and not stacks[p].working_dir:
            stacks[p].working_dir = wd
    for st in stacks.values():
        if not st.working_dir and st.config_files:
            st.working_dir = st.config_files[0].rsplit("/", 1)[0] or "/"
    return out, sorted(stacks.values(), key=lambda s: s.name)


def registry_error(text: str) -> str:
    low = text.lower()
    if "toomanyrequests" in low or "rate limit" in low:
        return "registry rate limit reached"
    if "unauthorized" in low or "denied" in low or "authentication required" in low:
        return "no access to the registry (private image?)"
    if "not found" in low or "manifest unknown" in low:
        return "tag not found in the registry"
    if "timeout" in low or "timed out" in low or "deadline" in low:
        return "registry did not answer in time"
    last = [x for x in text.strip().splitlines() if x.strip()]
    return (last[-1] if last else "registry lookup failed")[:200]


def apply_registry(containers: list[Container], refs: list[str], out: str,
                   local: dict[str, list[str]]) -> None:
    """Set each container's status from the registry digests in ``out`` (see registry_script).

    ``local`` maps an image ID to the digests it has in its registry (from RepoDigests).
    """
    sec = sections(out)
    if "nobuildx" in sec:
        for c in containers:
            if c.status == "unknown":
                c.note = "docker buildx is not installed, cannot ask the registry"
        return
    remote: dict[str, tuple[str | None, str]] = {}
    for key, lines in sec.items():
        if not key.startswith("ref "):
            continue
        parts = key.split()
        idx, rc = int(parts[1]), int(parts[2]) if len(parts) > 2 else 1
        text = "\n".join(lines)
        m = DIGEST.search(text) if rc == 0 else None
        digest = m.group(0) if m else None
        remote[refs[idx]] = (digest, "" if digest else registry_error(text))
    for c in containers:
        if c.status != "unknown" or c.image not in remote:
            continue
        digest, err = remote[c.image]
        if not digest:
            c.note = err
            continue
        if digest in local.get(c.image_id, []):
            c.status, c.note = "current", ""
        else:
            c.status, c.note = "outdated", f"registry has {digest[:19]}…"


# --- check ---------------------------------------------------------------------------------------
def _fail(r: Result) -> str:
    tail = (r.err or r.out).strip().splitlines()[-3:]
    return " ".join(tail) or f"exit {r.rc}"


def collect(conn: Connection, vm: str, registry: bool = True) -> UpdateReport:
    """Read the update status of one guest. Never changes anything except the apt lists."""
    rep = UpdateReport(vm=vm, host=getattr(conn, "host", None))
    r = conn.run(CHECK_SCRIPT, timeout=900)
    if r.rc == UNREACHABLE_RC or (not r.ok and "@@os" not in r.out):
        rep.ok, rep.error = False, f"unreachable: {_fail(r)}" if r.rc == UNREACHABLE_RC else _fail(r)
        return rep
    sec = sections(r.out)
    rep.os = next((x for x in sec.get("os", []) if x.strip()), "")
    if "apt-update" in sec:
        rep.apt_supported = True
        upd = sec["apt-update"]
        if upd and upd[0] != "ok":
            rep.apt_error = "apt-get update failed: " + " ".join(x.strip() for x in upd[1:] if x.strip())[-300:]
        rep.packages, rep.held, err = parse_apt_sim(sec.get("apt-sim", []))
        if err:
            rep.apt_error = f"{rep.apt_error}; {err}" if rep.apt_error else err
    reboot = sec.get("reboot", [])
    rep.reboot_required = bool(reboot) and reboot[0].strip() == "yes"
    rep.reboot_packages = sorted({x.strip() for x in reboot[1:] if x.strip()})
    dock = (sec.get("docker") or ["no"])[0].strip()
    if dock == "down":
        rep.docker, rep.docker_error = True, "docker is installed but the daemon is not running"
    elif dock == "yes":
        rep.docker = True
        images = _json(sec.get("images", []))
        rep.containers, rep.stacks = parse_docker(_json(sec.get("containers", [])), images,
                                                  _json(sec.get("compose", [])))
        digests = {i.get("Id"): [d.split("@", 1)[-1] for d in i.get("RepoDigests") or []]
                   for i in images if isinstance(i, dict)} if isinstance(images, list) else {}
        todo = [c for c in rep.containers if c.status == "unknown"]
        refs = sorted({c.image for c in todo})
        if refs and registry:
            rr = conn.run(registry_script(refs), timeout=60 + 50 * len(refs))
            if rr.ok:
                apply_registry(todo, refs, rr.out, digests)
            else:
                for c in todo:
                    c.note = f"registry lookup failed: {_fail(rr)}"
        for c in todo:
            if c.status == "unknown" and not c.note:
                c.note = "registry not asked" if not registry else "no answer from the registry"
        for st in rep.stacks:
            st.outdated = sum(1 for c in rep.containers if c.project == st.name
                              and c.status in ("outdated", "recreate"))
    return rep


# --- upgrade -------------------------------------------------------------------------------------
@dataclass
class UpgradeOptions:
    apt: bool = True
    packages: list[str] | None = None  # only these apt packages
    docker: bool = True
    stacks: list[str] | None = None  # None = every compose stack
    prune: bool = True  # docker image prune -f after the stacks
    reboot: bool = False  # reboot when /var/run/reboot-required exists afterwards
    force_reboot: bool = False  # reboot in any case
    pilot: str | None = None  # staged: this machine first, the rest only after its health check
    health_timeout: int = 120  # staged: how long a machine may take to report its services as up

    @classmethod
    def from_dict(cls, o: dict[str, Any]) -> UpgradeOptions:
        """From job options; strict (see models.check_options): "false" as a string is an error."""
        from ..models import check_options

        v = check_options("upgrade", o)
        # "Upgrade these packages" (a vulnerability fix) must not also pull and restart every compose
        # stack: with ``packages`` the docker part runs only when ``docker`` or ``stacks`` asks for it.
        targeted = bool(v.get("packages")) and "docker" not in v and not v.get("stacks")
        return cls(apt=v.get("apt", True), packages=v.get("packages"), docker=v.get("docker", not targeted),
                   stacks=v.get("stacks"), prune=v.get("prune", True), reboot=v.get("reboot", False),
                   force_reboot=v.get("force_reboot", False),
                   pilot=v.get("pilot") or None, health_timeout=v.get("health_timeout", 120))


APT_UPGRADE = APT_ENV + """\
export LC_ALL=C
apt-get -q -o DPkg::Lock::Timeout=600 update
apt-get $APT_OPTS upgrade --with-new-pkgs
"""


def apt_only_upgrade(packages: list[str]) -> str:
    """Upgrade just these packages (a vulnerability fix), never install new ones."""
    names = " ".join(shlex.quote(p) for p in packages)
    return APT_ENV + f"""\
export LC_ALL=C
apt-get -q -o DPkg::Lock::Timeout=600 update
apt-get $APT_OPTS install --only-upgrade {names}
"""


def stack_script(st: Stack) -> str:
    base = ["docker", "compose", "-p", st.name] + [a for f in st.config_files for a in ("-f", f)]
    cmd = " ".join(shlex.quote(x) for x in base)
    cd = f"cd {shlex.quote(st.working_dir)}\n" if st.working_dir else ""
    return f"set -euo pipefail\n{cd}{cmd} pull -q\n{cmd} up -d --remove-orphans\n"


def _tail(r: Result, n: int = 8) -> str:
    return "\n".join((r.out + "\n" + r.err).strip().splitlines()[-n:])


def upgrade(conn: Connection, vm: str, r: Reporter, opts: UpgradeOptions,
            before: UpdateReport | None = None, sleep: Callable[[float], None] = time.sleep,
            back_within: float = BACK_WITHIN) -> bool:
    """Apply updates on one guest. Returns False when a part failed (the rest still runs)."""
    ok = True
    masks = Masks()  # no secret of Proxer's goes into these commands

    def run(script: str, timeout: float, command: str, **what: Any) -> tuple[Result, dict[str, Any]]:
        """The answer, and what the event says about where the whole output is."""
        t0 = time.time()
        with recorded(conn, r, masks, command, lambda n: r.event("doing", vm=vm, module="upgrade", n=n, **what)) \
                as (wire, seen):
            res = wire.run(script, timeout=timeout)
        return res, {**seen, "seconds": round(time.time() - t0, 1)}

    if opts.apt:
        if opts.packages:
            r.log(f"… {vm}: apt-get install --only-upgrade {' '.join(opts.packages)}")
            res, seen = run(apt_only_upgrade(opts.packages), 3600,
                            f"apt-get install --only-upgrade {' '.join(opts.packages)}", step="apt")
        else:
            r.log(f"… {vm}: apt-get upgrade --with-new-pkgs")
            res, seen = run(APT_UPGRADE, 3600, "apt-get upgrade --with-new-pkgs", step="apt")
        if res.rc == UNREACHABLE_RC:
            r.log(f"✘ {vm}: unreachable: {_fail(res)}")
            r.event("upgrade", vm=vm, part="apt", status="failed", error=_fail(res), **seen)
            return False
        summary = next((x for x in res.out.splitlines() if re.match(r"^\d+ upgraded,", x)), "")
        if res.ok:
            r.log(f"✔ {vm}: apt {summary or 'done'}")
            r.event("upgrade", vm=vm, part="apt", status="changed" if summary and not
                    summary.startswith("0 upgraded, 0 newly") else "ok", note=summary, **seen)
        else:
            ok = False
            r.log(f"✘ {vm}: apt-get upgrade failed (exit {res.rc}):\n{_tail(res)}")
            r.event("upgrade", vm=vm, part="apt", status="failed", error=_tail(res, 4), **seen)
    if opts.docker:
        stacks = (before.stacks if before else None)
        if stacks is None:
            fresh = collect(conn, vm, registry=False)
            stacks = fresh.stacks
        chosen = [s for s in stacks if opts.stacks is None or s.name in opts.stacks]
        if opts.stacks:
            for missing in sorted(set(opts.stacks) - {s.name for s in stacks}):
                ok = False  # asked for by name and not updated: not a success
                r.log(f"✘ {vm}: no compose stack '{missing}' on the guest")
                r.event("upgrade", vm=vm, part="stack", stack=missing, status="failed",
                        error="no such compose stack on the guest")
        for st in chosen:
            if not st.working_dir and not st.config_files:
                ok = False
                r.log(f"✘ {vm}: stack {st.name}: working directory unknown, not updated")
                r.event("upgrade", vm=vm, part="stack", stack=st.name, status="failed",
                        error="working directory unknown")
                continue
            r.log(f"… {vm}: stack {st.name}: docker compose pull && up -d")
            res, seen = run(stack_script(st), 1800, "docker compose pull && docker compose up -d --remove-orphans",
                            step=f"stack {st.name}")
            if res.ok:
                r.log(f"✔ {vm}: stack {st.name} is up to date")
                r.event("upgrade", vm=vm, part="stack", stack=st.name, status="ok", **seen)
            else:
                ok = False
                r.log(f"✘ {vm}: stack {st.name} failed (exit {res.rc}):\n{_tail(res)}")
                r.event("upgrade", vm=vm, part="stack", stack=st.name, status="failed", error=_tail(res, 4), **seen)
        if chosen and opts.prune:
            res = conn.run("docker image prune -f 2>&1 | tail -n 1", timeout=600)
            r.log(f"  {vm}: docker image prune: {res.out.strip() or 'done'}")
    if opts.reboot or opts.force_reboot:
        why = ""
        if conn.run(REBOOT_DUE, timeout=60).out.strip() == "yes":
            why = "reboot required"
        elif opts.force_reboot:
            why = "the machine does not ask for it, but this run was started to reboot it"
        if not why:
            r.log(f"  {vm}: no reboot required")
            return ok
        return _reboot(conn, vm, r, why, sleep, back_within) and ok
    return ok


def _reboot(conn: Connection, vm: str, r: Reporter, why: str, sleep: Callable[[float], None], limit: float) -> bool:
    boot = conn.run(BOOT_ID, timeout=60).out.strip()
    r.log(f"… {vm}: {why}, rebooting")
    res = conn.run("nohup sh -c 'sleep 2; systemctl reboot' >/dev/null 2>&1 &", timeout=60)
    if not res.ok:
        r.log(f"✘ {vm}: the reboot could not be started: {_fail(res)}")
        r.event("upgrade", vm=vm, part="reboot", status="failed", error=_fail(res))
        return False
    r.event("upgrade", vm=vm, part="reboot", status="changed")
    if problem := wait_back(conn, sleep, limit, boot):
        r.log(f"✘ {vm}: {problem} within {int(limit / 60)} minutes after the reboot was started")
        r.event("upgrade", vm=vm, part="reboot", status="failed", error=problem)
        return False
    r.log(f"✔ {vm}: back after the reboot")
    return True


def wait_back(conn: Connection, sleep: Callable[[float], None] = time.sleep, limit: float = BACK_WITHIN,
              boot: str = "") -> str:
    """Wait until the machine answers again. Returns "" then, otherwise what is wrong. ``boot``: its boot ID from before
    the reboot; the same one again is the old system that is still shutting down."""
    sleep(20)
    waited, problem = 20.0, "did not come back"
    while waited < limit:
        res = conn.run(BOOT_ID, timeout=20)
        if res.ok:
            if not boot or res.out.strip() != boot:
                return ""
            problem = "did not restart"
        else:
            problem = "did not come back"
        sleep(10)
        waited += 10
    return problem


# --- after a run that took over a newer version ----------------------------------------------------
RUNNING_IMAGES = "docker ps --format '{{.Names}}|{{.Image}}' 2>/dev/null"


def images_moved(report: dict[str, Any], out: str) -> bool:
    """Bring the containers of the last check up to date with the images that run now (``RUNNING_IMAGES``): of the newer
    versions stay those that are newer still. The registries are not asked again. True when something is different."""
    now = dict(line.split("|", 1) for line in out.splitlines() if "|" in line)
    moved = False
    for c in report.get("containers") or []:
        image = now.get(c["name"], c["image"])
        old, new = parse_ref(c["image"]), parse_ref(image)
        if image == c["image"] or not old or not new or new.name != old.name or not has_version(image):
            continue
        c.update(image=image, status="current", note="", newer=newer(image, [n["tag"] for n in c.get("newer") or []]))
        moved = True
    if moved and report.get("summary"):
        states = [c["status"] for c in report["containers"]]
        report["summary"] |= {"images_newer": sum(bool(c.get("newer")) for c in report["containers"]),
                              "images_outdated": sum(s in ("outdated", "recreate") for s in states)}
    return moved


# --- health check (staged updates) ---------------------------------------------------------------
HEALTH_SCRIPT = """\
set -u
export LC_ALL=C
echo "@@state"
systemctl is-system-running 2>/dev/null || true
echo "@@failed"
systemctl list-units --state=failed,auto-restart --no-legend --plain 2>/dev/null | awk '{print $1}'
echo "@@docker"
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  docker ps -a --format '{{.Names}}|{{.State}}|{{.Status}}'
fi
"""
HEALTH_INTERVAL = 5.0
# systemd states that mean "not there yet" or "not usable"; running and degraded are judged by the units
NOT_READY = {"initializing": "the system is still starting", "starting": "the system is still starting",
             "stopping": "the system is shutting down", "maintenance": "the system is in rescue or emergency mode",
             "offline": "the system manager is not running"}


@dataclass
class Health:
    """What a guest says about its services at one moment."""
    reachable: bool = True
    error: str = ""
    state: str = ""  # systemctl is-system-running; "" without systemd
    failed: set[str] = field(default_factory=set)  # units that failed or keep restarting
    containers: dict[str, str] = field(default_factory=dict)  # name -> running | exited | unhealthy | ...


def health(conn: Connection) -> Health:
    """Read the service state of one guest. Changes nothing."""
    res = conn.run(HEALTH_SCRIPT, timeout=30)
    if res.rc == UNREACHABLE_RC or "@@state" not in res.out:
        return Health(reachable=False, error=_fail(res))
    sec = sections(res.out)
    h = Health(state=next((x.strip() for x in sec.get("state", []) if x.strip()), ""),
               failed={x.strip() for x in sec.get("failed", []) if x.strip()})
    for line in sec.get("docker", []):
        name, _, rest = line.partition("|")
        state, _, status = rest.partition("|")
        if not name.strip():
            continue
        if "(unhealthy)" in status:
            state = "unhealthy"
        elif "(health: starting)" in status:
            state = "starting"
        h.containers[name.strip()] = state.strip()
    return h


def health_problems(before: Health | None, now: Health) -> list[str]:
    """Why a guest does not count as healthy after its update; empty = healthy. Only what got worse
    counts: a unit that had failed before the update, or a container that was stopped, is not held
    against the update."""
    if not now.reachable:
        return [f"not reachable over SSH ({now.error})" if now.error else "not reachable over SSH"]
    out = []
    if now.state in NOT_READY:
        out.append(NOT_READY[now.state])
    known = before.failed if before and before.reachable else set()
    out += [f"unit {u} failed" for u in sorted(now.failed - known)]
    ran = {n for n, st in before.containers.items() if st == "running"} if before and before.reachable else set()
    out += [f"container {n} is {now.containers[n]}" for n in sorted(ran)
            if n in now.containers and now.containers[n] != "running"]
    return out


def wait_healthy(conn: Connection, vm: str, r: Reporter, before: Health | None, timeout: float,
                 sleep: Callable[[float], None] = time.sleep, checks: list[dict] | None = None) -> list[str]:
    """Ask the guest until its services are up, at most ``timeout`` seconds. ``checks``: service checks
    (engine/servicechecks.py) that have to succeed too. Two answers in a row have
    to be clean, so a service that starts and dies again is seen. Returns [] when healthy, otherwise
    what was still wrong when the time ran out. A cancelled run stops asking."""
    from . import cancelled

    start = time.monotonic()
    slept = 0.0
    clean = 0
    while True:
        problems = health_problems(before, health(conn))
        if checks and not problems:
            problems = [f"{ch['name']}: {res['reason']}" for ch, res in
                        zip(checks, ask_all(conn, checks, wait=0), strict=True) if res["status"] != "ok"]
        clean = 0 if problems else clean + 1
        if clean >= 2:
            return []
        waited = max(slept, time.monotonic() - start)
        if waited >= timeout:
            return problems or ["no second clean answer before the time ran out"]
        if cancelled(r):
            return ["cancelled during the health check"]
        if problems and slept == 0:
            r.log(f"… {vm}: not healthy yet ({'; '.join(problems)}), asking again for up to {int(timeout)} s")
        sleep(HEALTH_INTERVAL)
        slept += HEALTH_INTERVAL
