"""Known vulnerabilities in what runs on a guest: OS packages and the images of running containers.

How it works, agentless like the update check:

1. **Inventory over SSH** (``INVENTORY_SCRIPT``): ``/etc/os-release`` and the installed packages
   (``dpkg-query`` with their *source* package and version, or ``apk list -I`` on Alpine). For every
   image a running container uses, the same inventory is read inside one of its containers
   (``docker exec``); images without a shell or package database (distroless, scratch) are listed
   as "not scannable".
2. **Matching against OSV.dev** (``https://api.osv.dev``, the open vulnerability database that
   aggregates the Debian, Ubuntu and Alpine security trackers): one ``querybatch`` per guest/image
   with (ecosystem, source package, version); OSV answers which advisories affect exactly that
   version. Advisory details (severity, fixed version) are cached in ``.proxer/osv/`` for a day.
3. **Fix status**, Renovate style: ``fixable`` when the distribution has a fixed version and apt
   already offers it as an upgrade (it is in the update check's package list), ``pending`` when a
   fix exists but is not installable yet (mirror not synced, phased update), ``none`` when there is
   no fix yet. For images: ``image-update`` when the registry has a newer image for the tag,
   ``rebuild`` when a fix exists but the image is current (the publisher must rebuild).

Nothing is installed on the guest and nothing is changed. Fixing is the ``upgrade`` job (with
``packages`` for single packages, or ``stacks`` for compose stacks), started only after the user
confirms it.
"""
from __future__ import annotations

import json
import logging
import math
import re
import shlex
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from .ssh import Connection
from .updates import UNREACHABLE_RC, sections

OSV_API = "https://api.osv.dev/v1"
log = logging.getLogger(__name__)
MAX_PAGES = 20  # of one querybatch chunk
CACHE_TTL = 24 * 3600
SEVERITIES = ("critical", "high", "medium", "low", "negligible", "unknown")
SUMMARY_LEN = 200
MAX_IMAGES = 20  # images scanned per guest

# Runs on the guest and inside containers (POSIX sh: alpine has no bash).
INVENTORY = r"""cat /etc/os-release 2>/dev/null | sed 's/^/os|/'
if command -v dpkg-query >/dev/null 2>&1; then
  dpkg-query -W -f='${db:Status-Abbrev}\t${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n' \
    2>/dev/null | sed 's/^/dpkg|/'
elif command -v apk >/dev/null 2>&1; then apk list -I 2>/dev/null | sed 's/^/apk|/'; fi
"""
INVENTORY_SCRIPT = f"""\
export LC_ALL=C
echo "@@host"
echo "kernel|$(uname -r 2>/dev/null)"
sh -c {shlex.quote(INVENTORY)}
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  for img in $(docker ps --format '{{{{.Image}}}}' | sort -u | head -n {MAX_IMAGES}); do
    names=$(docker ps --filter "ancestor=$img" --format '{{{{.Names}}}}' | tr '\n' ' ')
    c=${{names%% *}}
    id=$(docker inspect --format '{{{{.Image}}}}' "$c" 2>/dev/null)
    echo "@@image $img $id $names"
    timeout 60 docker exec "$c" sh -c {shlex.quote(INVENTORY)} 2>/dev/null \
      || echo "error|no shell or package database in the image"
  done
fi
"""
APK_LINE = re.compile(r"^(\S+)\s+\S+\s+\{([^}]+)\}")
APK_NAME = re.compile(r"^(.+)-([^-]+-r\d+)$")


# --- inventory ---------------------------------------------------------------------------------
def parse_inventory(lines: list[str]) -> dict[str, Any]:
    """{os: {...}, ecosystem, packages: [{name, version, source, source_version}], error}"""
    os: dict[str, str] = {}
    pkgs: list[dict[str, str]] = []
    error = None
    kernel = ""
    for line in lines:
        kind, _, rest = line.partition("|")
        if kind == "os" and "=" in rest:
            k, v = rest.split("=", 1)
            os[k.strip()] = v.strip().strip('"')
        elif kind == "dpkg":
            parts = rest.split("\t")
            if len(parts) >= 3 and parts[0].startswith("ii"):
                name = parts[1].split(":")[0]
                ver = parts[2]
                src = (parts[3] if len(parts) > 3 else "").split(" ")[0] or name
                sver = (parts[4] if len(parts) > 4 else "") or ver
                pkgs.append({"name": name, "version": ver, "source": src, "source_version": sver})
        elif kind == "apk":
            m = APK_LINE.match(rest)
            n = APK_NAME.match(m.group(1)) if m else None
            if m and n:
                pkgs.append({"name": n.group(1), "version": n.group(2), "source": m.group(2),
                             "source_version": n.group(2)})
        elif kind == "error":
            error = rest.strip()
        elif kind == "kernel":
            kernel = rest.strip()
    eco = ecosystem(os)
    if not pkgs and not error:
        error = "no package database found"
    return {"os": os.get("PRETTY_NAME", ""), "ecosystem": eco, "packages": pkgs, "kernel": kernel,
            "error": error if not pkgs else None}


def ecosystem(os: dict[str, str]) -> str | None:
    """The OSV ecosystem of a distribution release, or None when OSV does not cover it."""
    dist, ver = os.get("ID", ""), os.get("VERSION_ID", "")
    if dist == "debian" and ver.isdigit():
        return f"Debian:{ver}"
    if dist == "ubuntu" and re.fullmatch(r"\d+\.\d+", ver):
        return f"Ubuntu:{ver}:LTS" if "LTS" in os.get("VERSION", "") else f"Ubuntu:{ver}"
    if dist == "alpine" and re.match(r"\d+\.\d+", ver):
        return "Alpine:v" + ".".join(ver.split(".")[:2])
    return None


def parse_scan(out: str) -> dict[str, Any]:
    """INVENTORY_SCRIPT output → {host: inventory, images: [{image, image_id, containers, ...inventory}]}"""
    sec = sections(out)
    res: dict[str, Any] = {"host": parse_inventory(sec.get("host", [])), "images": []}
    for key, lines in sec.items():
        if key.startswith("image "):
            parts = key.split()
            res["images"].append({"image": parts[1], "image_id": parts[2] if len(parts) > 2 else "",
                                  "containers": parts[3:], **parse_inventory(lines)})
    return res


# --- Debian version comparison (dpkg's algorithm) -------------------------------------------------
def _order(c: str) -> int:
    if c == "~":
        return -1
    if c.isdigit():
        return 0
    if c.isalpha():
        return ord(c)
    return ord(c) + 256


def _cmp_part(a: str, b: str) -> int:
    i = j = 0
    while i < len(a) or j < len(b):
        diff = 0
        while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
            ac = _order(a[i]) if i < len(a) and not a[i].isdigit() else 0
            bc = _order(b[j]) if j < len(b) and not b[j].isdigit() else 0
            if ac != bc:
                return -1 if ac < bc else 1
            i += 1
            j += 1
        si = i
        while i < len(a) and a[i].isdigit():
            i += 1
        sj = j
        while j < len(b) and b[j].isdigit():
            j += 1
        diff = int(a[si:i] or 0) - int(b[sj:j] or 0)
        if diff:
            return -1 if diff < 0 else 1
    return 0


def deb_cmp(a: str, b: str) -> int:
    """-1, 0 or 1 like ``dpkg --compare-versions`` (epoch:upstream-revision)."""
    def split(v: str) -> tuple[int, str, str]:
        ep, _, rest = v.rpartition(":") if ":" in v else ("0", "", v)
        up, _, rev = rest.rpartition("-") if "-" in rest else (rest, "", "0")
        return int(ep or 0) if ep.isdigit() else 0, up, rev
    ea, ua, ra = split(a)
    eb, ub, rb = split(b)
    if ea != eb:
        return -1 if ea < eb else 1
    return _cmp_part(ua, ub) or _cmp_part(ra, rb)


def apk_cmp(a: str, b: str) -> int:
    """Good enough for Alpine's x.y.z-rN: numeric parts first, then the -rN revision."""
    def key(v: str) -> list:
        up, _, rev = v.partition("-r")
        return [int(x) if x.isdigit() else x for x in re.split(r"[._]", up)] + [int(rev or 0) if rev.isdigit() else 0]
    try:
        ka, kb = key(a), key(b)
        return (ka > kb) - (ka < kb)
    except TypeError:
        return (a > b) - (a < b)


# --- CVSS v3 base score ---------------------------------------------------------------------------
_W = {"AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}, "AC": {"L": 0.77, "H": 0.44},
      "UI": {"N": 0.85, "R": 0.62}, "C": {"H": 0.56, "L": 0.22, "N": 0}}


def _roundup(x: float) -> float:
    i = round(x * 100000)
    return i / 100000.0 if i % 10000 == 0 else (math.floor(i / 10000) + 1) / 10.0


def cvss3_score(vector: str) -> float | None:
    try:
        m = dict(p.split(":", 1) for p in vector.split("/")[1:])
        changed = m["S"] == "C"
        pr = {"N": 0.85, "L": 0.68 if changed else 0.62, "H": 0.5 if changed else 0.27}[m["PR"]]
        iss = 1 - (1 - _W["C"][m["C"]]) * (1 - _W["C"][m["I"]]) * (1 - _W["C"][m["A"]])
        impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if changed else 6.42 * iss
        expl = 8.22 * _W["AV"][m["AV"]] * _W["AC"][m["AC"]] * pr * _W["UI"][m["UI"]]
        if impact <= 0:
            return 0.0
        return _roundup(min(1.08 * (impact + expl), 10)) if changed else _roundup(min(impact + expl, 10))
    except (KeyError, ValueError):
        return None


def score_severity(score: float) -> str:
    return "critical" if score >= 9 else "high" if score >= 7 else "medium" if score >= 4 else "low" if score > 0 \
        else "negligible"


def severity_of(vuln: dict, affected: dict | None) -> tuple[str, float | None]:
    """(severity word, CVSS score). The distribution's own word wins (Ubuntu's priority, Debian's "unimportant"), then
    CVSS v3, then the rest of Debian's urgencies."""
    score = None
    for s in vuln.get("severity") or []:
        if s.get("type") == "CVSS_V3":
            score = cvss3_score(str(s.get("score", "")))
    for s in vuln.get("severity") or []:
        if s.get("type") == "Ubuntu":
            word = str(s.get("score", "")).lower()
            return ("negligible" if word == "negligible" else word if word in SEVERITIES else "unknown"), score
    urg = str(((affected or {}).get("ecosystem_specific") or {}).get("urgency", "")).lower()
    if "unimportant" in urg:
        return "negligible", score
    if score is not None:
        return score_severity(score), score
    for w in ("high", "medium", "low"):
        if w in urg:
            return w, None
    return "unknown", None


def fixed_version(affected: dict | None) -> str | None:
    for r in (affected or {}).get("ranges") or []:
        for e in r.get("events") or []:
            if e.get("fixed"):
                return str(e["fixed"])
    return None


def slim(v: dict, eco: str | None = None) -> dict:
    """The part of an OSV advisory the scan uses. Kernel advisories list every binary and version
    of every release (megabytes each); keeping them whole made a scan of one guest use gigabytes.
    With ``eco`` only that ecosystem's ``affected`` entries are kept: a kernel advisory names every
    kernel flavour of every release, and a guest has thousands of them (20 kB each even without the
    version lists, which was 900 MB in memory for one Ubuntu guest)."""
    aff = []
    for a in v.get("affected") or []:
        if eco and (a.get("package") or {}).get("ecosystem") != eco:
            continue
        ranges = [{"events": [e for e in r.get("events") or [] if "fixed" in e or "introduced" in e]}
                  for r in a.get("ranges") or [] if r.get("type") in ("ECOSYSTEM", None)]
        urg = (a.get("ecosystem_specific") or {}).get("urgency")
        aff.append({"package": {k: (a.get("package") or {}).get(k) for k in ("name", "ecosystem")}, "ranges": ranges,
                    **({"ecosystem_specific": {"urgency": urg}} if urg else {})})
    text = (v.get("summary") or v.get("details") or "").strip()[:SUMMARY_LEN * 2]
    return {"id": v.get("id"), "summary": text, "aliases": v.get("aliases") or [], "upstream": v.get("upstream") or [],
            "severity": v.get("severity") or [], "published": v.get("published"), "affected": aff}


# --- OSV client -------------------------------------------------------------------------------------
class Osv:
    # For all scans together: several machines can be scanned at once, and OSV.dev is one service. An advisory is
    # also large (megabytes) while it is parsed.
    _asking = threading.BoundedSemaphore(6)

    def __init__(self, cache_dir: Path, transport: httpx.BaseTransport | None = None, timeout: float = 30):
        self.cache = cache_dir
        for old in cache_dir.glob("*.json") if cache_dir.is_dir() else []:
            if not old.name.endswith(".v3.json"):  # older formats: whole advisories, or every ecosystem
                old.unlink(missing_ok=True)
        self.client = httpx.Client(base_url=OSV_API, transport=transport, timeout=timeout,
                                   headers={"User-Agent": "proxer-vulnerability-scan"})

    def close(self) -> None:
        self.client.close()

    def query(self, eco: str, pkgs: list[tuple[str, str]]) -> dict[tuple[str, str], list[str]]:
        """{(source, version): [vuln ids]} for every package in ``eco``."""
        out: dict[tuple[str, str], list[str]] = {}
        for i in range(0, len(pkgs), 1000):
            # A large answer comes in pages: a result with ``next_page_token`` is asked again with that
            # token as ``page_token`` until none is left (bounded, in case the API keeps handing out tokens).
            pending: list[tuple[str, str, str | None]] = [(n, v, None) for n, v in pkgs[i:i + 1000]]
            for _ in range(MAX_PAGES):
                if not pending:
                    break
                body = {"queries": [{"package": {"name": n, "ecosystem": eco}, "version": v,
                                     **({"page_token": t} if t else {})} for n, v, t in pending]}
                with self._asking:
                    r = self.client.post("/querybatch", json=body)
                r.raise_for_status()
                more: list[tuple[str, str, str | None]] = []
                for (n, v, _t), res in zip(pending, r.json().get("results") or [], strict=False):
                    res = res or {}
                    have = out.setdefault((n, v), [])
                    have += [x["id"] for x in res.get("vulns") or [] if x.get("id") and x["id"] not in have]
                    if res.get("next_page_token"):
                        more.append((n, v, str(res["next_page_token"])))
                pending = more
            if pending:
                log.warning("OSV.dev: %d package(s) of %s still had more results after %d pages; their findings "
                            "may be incomplete", len(pending), eco, MAX_PAGES)
        return {k: ids for k, ids in out.items() if ids}

    def get(self, vid: str, eco: str | None = None) -> dict | None:
        """The advisory, reduced to what the scan needs for ``eco`` (cached per advisory and ecosystem)."""
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", f"{vid}@{eco or 'all'}")
        p = self.cache / f"{safe}.v3.json"
        if (kept := self._cached(p)) is not None:
            return kept
        with self._asking:
            if (kept := self._cached(p)) is not None:  # another machine has it as well and was faster
                return kept
            r = self.client.get(f"/vulns/{vid}")
            if r.status_code == 404:
                return None
            r.raise_for_status()
            data = slim(r.json(), eco)
            try:
                self.cache.mkdir(parents=True, exist_ok=True)
                tmp = p.with_name(f".{p.name}.{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(data))
                tmp.replace(p)
            except OSError as e:
                log.warning("cannot write the OSV cache in %s: %s", self.cache, e)
        return data

    @staticmethod
    def _cached(p: Path) -> dict | None:
        try:
            if p.exists() and time.time() - p.stat().st_mtime < CACHE_TTL:
                return json.loads(p.read_text())
        except (OSError, ValueError) as e:
            log.debug("OSV cache entry %s not usable (%s): fetching it again", p.name, type(e).__name__)
        return None

    def details(self, ids: set[str], eco: str | None = None, sources: set[str] | None = None) -> dict[str, dict]:
        """Advisories by id. ``sources``: keep only the ``affected`` entries of these source packages in
        memory (what ``match`` looks at), so thousands of kernel advisories stay small."""
        def one(vid: str) -> dict | None:
            v = self.get(vid, eco)
            if v and sources is not None:
                v = {**v, "affected": [a for a in v.get("affected") or []
                                       if (a.get("package") or {}).get("name") in sources]}
            return v

        order = sorted(ids)
        with ThreadPoolExecutor(max_workers=6) as pool:
            got = dict(zip(order, pool.map(one, order), strict=True))
        return {k: v for k, v in got.items() if v}


# --- matching -----------------------------------------------------------------------------------------
def advised_as(p: dict[str, str], eco: str) -> tuple[str, str]:
    """(source package, version) under which the advisories name this package. Debian builds its signed kernels from a
    source package of their own (linux-signed-amd64 6.12.124+1), which no advisory mentions: they are about ``linux``,
    and the version of the binary package is the one of that source (6.12.124-1)."""
    if eco.startswith("Debian") and p["source"].startswith("linux-signed-"):
        return "linux", p["version"]
    return p["source"], p["source_version"]


def match(inv: dict, osv: Osv) -> list[dict]:
    """Findings for one inventory: one per (advisory, source package)."""
    eco = inv.get("ecosystem")
    if not eco or not inv.get("packages"):
        return []
    bins: dict[tuple[str, str], list[str]] = {}
    for p in inv["packages"]:
        bins.setdefault(advised_as(p, eco), []).append(p["name"])
    hits = osv.query(eco, sorted(bins))
    vulns = osv.details({i for ids in hits.values() for i in ids}, eco, {src for src, _ in hits})
    out = []
    for (src, ver), ids in hits.items():
        for vid in ids:
            v = vulns.get(vid)
            if not v:
                continue
            aff = next((a for a in v.get("affected") or [] if (a.get("package") or {}).get("ecosystem") == eco
                        and (a.get("package") or {}).get("name") == src), None)
            sev, score = severity_of(v, aff)
            cves = [x for x in [*(v.get("upstream") or []), *(v.get("aliases") or [])] if x.startswith("CVE-")]
            text = (v.get("summary") or v.get("details") or "").strip().replace("\n", " ")
            out.append({"id": vid, "cve": cves[0] if cves else None, "severity": sev, "score": score,
                        "summary": text[:SUMMARY_LEN], "package": src, "binaries": sorted(set(bins[(src, ver)])),
                        "version": ver, "fixed": fixed_version(aff), "published": v.get("published")})
    return out


def fix_host(findings: list[dict], upgradable: dict[str, str], eco: str | None) -> None:
    """Set ``fix`` and ``candidate`` on host findings from the apt upgrade list {binary: candidate}."""
    cmp = apk_cmp if (eco or "").startswith("Alpine") else deb_cmp
    for f in findings:
        cands = [upgradable[b] for b in f["binaries"] if b in upgradable]
        cand = max(cands, key=_cmp_key(cmp)) if cands else None
        f["candidate"] = cand
        if not f["fixed"]:
            f["fix"] = "none"
        elif cand and cmp(cand, f["fixed"]) >= 0:
            f["fix"] = "fixable"
        else:
            f["fix"] = "pending"


# --- the kernel -----------------------------------------------------------------------------------
# A kernel is not upgraded in place: a fix arrives as a *new* package (linux-image-6.8.0-50-generic) that
# the kernel meta package (linux-image-generic, linux-image-amd64, ...) pulls in, and it only counts after
# a reboot. Old kernels stay installed next to the running one. So kernel findings are judged on their own:
# only the running kernel counts, "fixable" means the meta package brings a kernel with the fix.
KERNEL_BIN_RE = re.compile(r"^linux-(?:image|modules)(?:-unsigned|-extra)?-(\d+\.\d[\w.+~-]*)$")
# amd64, cloud-amd64, rt-arm64, 686-pae, generic-hwe-24.04, ...: a flavour instead of a version
KERNEL_META_RE = re.compile(r"^linux-image-(?!\d+\.\d)[a-z0-9][a-z0-9.-]*(?<!-dbg)(?<!-template)$")
NOT_META = {"linux-base", "linux-firmware", "linux-libc-dev", "linux-tools-common", "linux-doc", "linux-source",
            "linux-sound-base", "linux-image-extra-virtual"}
# built from the kernel's source, but nothing of it runs: what to compile against
KERNEL_DEV_RE = re.compile(r"^linux-(?:libc-dev|headers|kbuild|compiler|config|source|doc)(?:-|$)")
PROXMOX_KERNEL_RE = re.compile(r"^(?:proxmox|pve)-kernel-\d")


def _releases(binaries: list[str]) -> list[str]:
    """The kernel releases (as in ``uname -r``) kernel packages belong to, from their names. One source version can be
    installed in several flavours (6.12.124+deb13-amd64 and 6.12.124+deb13-cloud-amd64)."""
    return [m.group(1) for b in binaries if (m := KERNEL_BIN_RE.match(b)) and not b.endswith("-dbg")]


def kernel_meta(packages: list[dict[str, str]]) -> list[str]:
    """Installed kernel meta packages: the ones that depend on "the current kernel" of a flavour."""
    out = set()
    for p in packages:
        name = p["name"]
        if name in NOT_META or KERNEL_BIN_RE.match(name) or not name.startswith("linux-"):
            continue
        if p.get("source", "").startswith("linux-meta") or KERNEL_META_RE.match(name):
            out.add(name)
    return sorted(out)


def judge_kernel(findings: list[dict], inv: dict, upgradable: dict[str, str], eco: str | None) -> tuple[
        list[dict], dict[str, Any] | None]:
    """Reduce the kernel findings to the running kernel and set their ``fix`` (see above).
    Returns (all findings, the ``kernel`` part of the report or None when no kernel package is installed).
    ``assessed`` there is False when the running kernel is none of the distribution's packages (Proxmox's own, one
    built by hand): no findings then means "not known", not "none"."""
    cmp = apk_cmp if (eco or "").startswith("Alpine") else deb_cmp
    key = _cmp_key(cmp)
    packages = inv.get("packages") or []
    kernels: dict[str, str] = {}  # release -> package version
    for p in packages:
        if p["name"].startswith("linux-image") and (rel := _releases([p["name"]])):
            kernels[rel[0]] = p["version"]
    running = inv.get("kernel") or ""
    findings = [f for f in findings if not all(KERNEL_DEV_RE.match(b) for b in f["binaries"])]
    if not kernels:
        if running and any(PROXMOX_KERNEL_RE.match(p["name"]) for p in packages):
            return findings, {"running": running, "version": None, "installed": [], "newest": None, "candidate": None,
                              "meta": [], "reboot": False, "assessed": False}
        return findings, None
    if not running:  # no uname
        running = max(kernels, key=lambda r: key(kernels[r]))
    version = kernels.get(running)
    newest = max(kernels.values(), key=key)
    meta = kernel_meta(packages)
    new = [v for n, v in upgradable.items() if n.startswith("linux-image") and _releases([n])]
    candidate = max(new, key=key) if new else None
    meta_up = [m for m in meta if m in upgradable]
    out, seen = [], set()
    for f in findings:
        rels = _releases(f["binaries"])
        if not rels:
            out.append(f)
            continue
        if running not in rels or f["id"] in seen:  # another installed kernel, or the same advisory per source package
            continue
        seen.add(f["id"])
        f["kernel"] = running
        f["candidate"] = candidate
        if not f["fixed"]:
            f["fix"] = "none"
        elif version and newest != version and cmp(newest, f["fixed"]) >= 0:
            f["fix"] = "reboot"  # the fixed kernel is installed, the old one still runs
        elif candidate and meta_up and cmp(candidate, f["fixed"]) >= 0:
            f["fix"] = "fixable"
            f["upgrade"] = meta_up  # what to upgrade: the meta package brings the new kernel
        else:
            f["fix"] = "pending"
        out.append(f)
    info = {"running": running, "version": version, "installed": sorted(kernels.values(), key=key),
            "newest": newest, "candidate": candidate, "meta": meta,
            "reboot": bool(version and newest != version), "assessed": version is not None}
    return out, info


def _cmp_key(cmp: Callable[[str, str], int]):
    import functools

    return functools.cmp_to_key(cmp)


def fix_image(findings: list[dict], image_status: str) -> None:
    for f in findings:
        f["candidate"] = None
        if image_status in ("outdated", "recreate"):
            f["fix"] = "image-update"
        elif f["fixed"]:
            f["fix"] = "rebuild"
        else:
            f["fix"] = "none"


def finding_key(f: dict) -> str:
    return f"{f.get('image') or 'host'}|{f.get('package')}|{f.get('id')}"


def new_findings(old: dict | None, rep: dict) -> list[str]:
    """Keys of the findings ``rep`` has and the last scan of that machine did not (all on a first scan)."""
    had = {finding_key(f) for f in (old or {}).get("findings") or []}
    return sorted(finding_key(f) for f in rep.get("findings") or [] if finding_key(f) not in had)


def summarize(findings: list[dict]) -> dict[str, int]:
    s = {k: 0 for k in SEVERITIES}
    for f in findings:
        s[f["severity"]] = s.get(f["severity"], 0) + 1
    s["total"] = len(findings)
    s["fixable"] = sum(1 for f in findings if f.get("fix") in ("fixable", "image-update"))
    s["kernel"] = sum(1 for f in findings if f.get("kernel"))
    return s


def scan(conn: Connection, vm: str, osv: Osv, update_report: dict | None,
         pkg_modules: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """The vulnerability report of one guest (host packages and running images)."""
    rep: dict[str, Any] = {"vm": vm, "checked": time.time(), "error": None, "os": "", "ecosystem": None,
                           "packages_scanned": 0, "findings": [], "images": [],
                           "kernel": None}
    r = conn.run(INVENTORY_SCRIPT, timeout=900)
    if r.rc == UNREACHABLE_RC or "@@host" not in r.out:
        rep["error"] = "unreachable" if r.rc == UNREACHABLE_RC else f"inventory failed (exit {r.rc})"
        rep["incomplete"] = True  # says nothing about the guest: the caller keeps the last findings
        log.warning("vulnerability scan of %s: %s", vm, rep["error"])
        return rep
    inv = parse_scan(r.out)
    host = inv["host"]
    rep.update(os=host["os"], ecosystem=host["ecosystem"], packages_scanned=len(host["packages"]))
    upd = update_report or {}
    upgradable = {p["name"]: p["candidate"] for p in upd.get("packages") or []}
    try:
        if host["ecosystem"]:
            found = match(host, osv)
            fix_host(found, upgradable, host["ecosystem"])
            found, rep["kernel"] = judge_kernel(found, host, upgradable, host["ecosystem"])
            for f in found:
                f["target"] = "host"
                mods = sorted({m for b in f["binaries"] for m in (pkg_modules or {}).get(b, [])})
                if mods:
                    f["modules"] = mods
            rep["findings"] += found
        else:
            rep["error"] = f"{host['os'] or 'this OS'} is not covered (Debian, Ubuntu and Alpine are)"
        status = {c.get("image_id"): c.get("status") for c in upd.get("containers") or []}
        stacks = {c.get("name"): c.get("project") for c in upd.get("containers") or []}
        for img in inv["images"]:
            entry = {"image": img["image"], "image_id": img["image_id"], "containers": img["containers"],
                     "stacks": sorted({s for c in img["containers"] if (s := stacks.get(c))}),
                     "os": img["os"], "ecosystem": img["ecosystem"], "packages_scanned": len(img["packages"]),
                     "status": status.get(img["image_id"], "unknown"), "error": img["error"]}
            if img["ecosystem"] and not img["error"]:
                found = match(img, osv)
                fix_image(found, entry["status"])
                for f in found:
                    f["target"] = "image"
                    f["image"] = img["image"]
                rep["findings"] += found
            elif not entry["error"]:
                entry["error"] = f"{img['os'] or 'its OS'} is not covered"
            rep["images"].append(entry)
    except httpx.HTTPError as e:
        rep["error"] = f"OSV.dev not reachable: {type(e).__name__}: {e}"[:300]
        rep["incomplete"] = True
        log.warning("vulnerability scan of %s: %s", vm, rep["error"])
    except (ValueError, TypeError, AttributeError, KeyError) as e:  # not JSON, or not the documented shape
        rep["error"] = f"OSV.dev sent an answer Proxer cannot read ({type(e).__name__})"
        rep["incomplete"] = True
        log.warning("vulnerability scan of %s: %s", vm, rep["error"])
    order = {k: i for i, k in enumerate(SEVERITIES)}
    rep["findings"].sort(key=lambda f: (order.get(f["severity"], 9), -(f["score"] or 0), f["package"], f["id"]))
    for img in rep["images"]:
        img["summary"] = summarize([f for f in rep["findings"] if f.get("image") == img["image"]])
    rep["summary"] = summarize(rep["findings"])
    return rep
