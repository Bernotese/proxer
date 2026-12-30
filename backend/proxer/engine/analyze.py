"""Application analysis of a physical host: what already runs there, and what of it Proxer could manage.

Only ever started by a person (POST /api/hosts/{name}/analyze); no job, schedule, connection check or
update run calls it. It reads and changes nothing. An import then writes the spec only: a module found on
the machine is added with its default inputs, a Docker Compose stack becomes a workspace module with its
compose file, and its .env goes to the secret store. The machine changes with the next configure run.

What the host prints is untrusted: values are cut, names are checked, and anything that could hold a
credential (compose files, .env) is read for the import only and never kept in the analysis.
"""
from __future__ import annotations

import base64
import json
import re
import shlex
from pathlib import Path
from typing import Any

import yaml

from .. import yamlcache
from ..models import Host
from .modules import Module
from .ssh import Connection
from .updates import sections

MAX_FILE = 256 * 1024
MAX_ITEMS = 200
# Package that shows the software of a module of the hub is there (the first one found counts). A module
# counts when it is installed in the workspace; one that is not is reported with ``installed: false``.
MODULE_PACKAGES: dict[str, tuple[str, ...]] = {
    "docker": ("docker-ce", "docker.io"), "nginx": ("nginx",), "apache": ("apache2",), "caddy": ("caddy",),
    "mariadb": ("mariadb-server",), "mysql": ("mysql-community-server",), "postgresql": ("postgresql",),
    "node-exporter": ("prometheus-node-exporter",), "firewall": ("ufw",), "zsh": ("zsh",),
    "postgres-exporter": ("prometheus-postgres-exporter",), "mysql-exporter": ("prometheus-mysqld-exporter",),
    "prometheus": ("prometheus",), "grafana": ("grafana", "grafana-enterprise"),
}
# The module an imported Docker Compose stack is made from. It is not part of Proxer: it comes from the hub.
STACK_MODULE = "compose-app"
STACK_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}\Z")
SECRET_WORD_RE = re.compile(r"pass|secret|token|api_?key|private_?key|credential", re.I)
# Enabled services every Debian or Ubuntu has: not worth listing.
SYSTEM_SERVICES = re.compile(r"^(systemd-|dbus|getty|apt-|e2scrub|cron|ssh|sshd|rsyslog|networking|keyboard-setup|"
                             r"console-setup|apparmor|udisks2|ufw|unattended-upgrades|cloud-|snapd|grub-|lvm2-|"
                             r"multipathd|open-vm-tools|pollinate|secureboot-db|ua-|ubuntu-|vgauth|finalrd|setvtrgb|"
                             r"blk-availability|open-iscsi|ModemManager|NetworkManager|wpa_supplicant|avahi|"
                             r"rpi-|raspi|sshswitch|hciuart|bluetooth|triggerhappy|dphys|fake-hwclock|containerd)")

SCRIPT = r'''
export LC_ALL=C
echo "@@packages"
dpkg-query -W -f '${db:Status-Status} ${Package}\n' %s 2>/dev/null | awk '$1 == "installed" {print $2}'
echo "@@services"
systemctl list-unit-files --type=service --state=enabled --no-legend --plain 2>/dev/null |
  awk '{print $1}' | head -n 400
echo "@@ports"
ss -H -tulnp 2>/dev/null | head -n 400
echo "@@docker"
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  echo yes
  echo "@@containers"
  ids=$(docker ps -aq | head -n 200)
  fmt='{{json .Name}} {{json .Config.Image}} {{json .State.Status}} {{json .Config.Labels}}'
  [ -z "$ids" ] || docker inspect --format "$fmt" $ids
fi
true
'''


def analyze(conn: Connection, host: Host, modules: dict[str, Module]) -> dict[str, Any]:
    """{error, modules, stacks, containers, ports, services}: see the module text."""
    r = conn.run(SCRIPT % " ".join(sorted(p for ps in MODULE_PACKAGES.values() for p in ps)), timeout=90)
    empty: dict[str, Any] = {"error": None, "modules": [], "stacks": [], "containers": [], "ports": [], "services": []}
    if not r.ok:
        return {**empty, "error": (r.err.strip().splitlines() or ["the host did not answer"])[-1][:200]}
    sec = sections(r.out)
    installed = set(sec.get("packages", []))
    have = {m.id for m in host.modules}
    found = []
    for mid, names in MODULE_PACKAGES.items():
        hit = [p for p in names if p in installed]
        if hit:  # ``installed``: the module is in the workspace; without it, it has to come from the hub first
            found.append({"id": mid, "name": modules[mid].name if mid in modules else mid, "packages": hit,
                          "in_spec": mid in have, "installed": mid in modules})
    stacks, single = _containers(sec.get("containers", []))
    out_stacks = [_stack(conn, host, name, s, modules) for name, s in sorted(stacks.items())[:MAX_ITEMS]]
    services = [s.removesuffix(".service") for s in sec.get("services", []) if not SYSTEM_SERVICES.match(s)]
    return {**empty, "modules": found, "stacks": out_stacks, "containers": single[:MAX_ITEMS],
            "ports": _ports(sec.get("ports", []))[:MAX_ITEMS], "services": [s[:80] for s in services][:MAX_ITEMS]}


def _containers(lines: list[str]) -> tuple[dict[str, dict], list[dict]]:
    stacks: dict[str, dict] = {}
    single = []
    dec = json.JSONDecoder()
    for ln in lines:
        vals, pos = [], 0
        try:
            while len(vals) < 4:
                v, pos = dec.raw_decode(ln, pos)
                vals.append(v)
                pos += 1
        except ValueError:
            continue
        name, image, state = (str(x)[:200] for x in vals[:3])
        labels = vals[3] if isinstance(vals[3], dict) else {}
        project = str(labels.get("com.docker.compose.project") or "")
        if not project:
            single.append({"name": name.lstrip("/"), "image": image, "state": state})
            continue
        s = stacks.setdefault(project[:80], {"services": [], "folder": "", "files": []})
        s["services"].append({"name": str(labels.get("com.docker.compose.service") or name)[:80], "image": image,
                              "state": state})
        s["folder"] = str(labels.get("com.docker.compose.project.working_dir") or "")[:400]
        files = str(labels.get("com.docker.compose.project.config_files") or "")[:2000]
        s["files"] = [f for f in files.split(",") if f]
    return stacks, sorted(single, key=lambda c: c["name"])


def _ports(lines: list[str]) -> list[dict]:
    out: dict[tuple, dict] = {}
    for ln in lines:
        f = ln.split()
        if len(f) < 5 or ":" not in f[4]:
            continue
        addr, _, port = f[4].rpartition(":")
        addr = addr.strip("[]").split("%")[0]
        if not port.isdigit() or addr.startswith("127.") or addr == "::1":
            continue
        m = re.search(r'\(\("([^"]{1,60})"', ln)
        proc = m.group(1) if m else ""
        row = out.setdefault((f[0], int(port), proc), {"port": int(port), "proto": f[0], "address": addr,
                                                        "process": proc})
        if addr in ("*", "0.0.0.0", "::"):
            row["address"] = "*"
    return sorted(out.values(), key=lambda p: (p["port"], p["proto"]))


# --- compose stacks ------------------------------------------------------------------------------
def read_file(conn: Connection, path: str) -> str | None:
    """A text file of the host (through base64, so nothing in it can look like our output), or None."""
    p = shlex.quote(path)
    r = conn.run(f"[ -f {p} ] && [ \"$(stat -Lc %s {p})\" -le {MAX_FILE} ] && base64 -w0 -- {p}", timeout=30)
    if not r.ok:
        return None
    try:
        return base64.b64decode(r.out.strip(), validate=True).decode()
    except ValueError:  # also UnicodeDecodeError
        return None


def module_id(host: str, stack: str) -> str:
    """The workspace module a stack becomes: its name on the host, shortened to a valid id."""
    return f"{host}-{stack}".replace("_", "-")[:42].strip("-.")


def _stack(conn: Connection, host: Host, name: str, s: dict, modules: dict[str, Module]) -> dict:
    conflicts, _, env = inspect_stack(conn, name, s)
    mid = module_id(host.name, name)
    in_spec = mid in {m.id for m in host.modules}
    if mid in modules and not in_spec:
        conflicts.append(f"there is already a module '{mid}'")
    if stack_module_missing(modules) and not in_spec:
        conflicts.append(stack_module_missing(modules))
    return {"name": name, **s, "env_file": env is not None, "module": mid, "in_spec": in_spec,
            "importable": not conflicts and not in_spec, "conflicts": conflicts}


def inspect_stack(conn: Connection, name: str, s: dict) -> tuple[list[str], str | None, str | None]:
    """(reasons against an import, compose file, .env) of a stack as it is on the host now."""
    if not STACK_NAME_RE.match(name):
        return [f"the project name {name!r} cannot be used"], None, None
    if len(s["files"]) != 1 or not s["files"][0].startswith("/"):
        return ["it uses more than one compose file" if len(s["files"]) > 1 else "its compose file is not known"], \
            None, None
    text = read_file(conn, s["files"][0])
    if text is None:
        return [f"{s['files'][0]} is missing, too large or not a text file"], None, None
    env = read_file(conn, f"{s['folder'].rstrip('/')}/.env") if s["folder"].startswith("/") else None
    return compose_conflicts(text, name, in_place=s["folder"].rstrip("/") == f"/opt/stacks/{name}"), text, env


def compose_conflicts(text: str, name: str, in_place: bool = False) -> list[str]:
    """Why a compose file cannot move to /opt/stacks/<name> and into git as it is. ``in_place``: it is
    there already, so relative paths keep their meaning."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return ["the compose file is not valid YAML"]
    if not isinstance(data, dict) or not isinstance(data.get("services"), dict):
        return ["the compose file has no services"]
    out: list[str] = []
    if "include" in data:
        out.append("it includes other compose files")
    if data.get("name") not in (None, name):
        out.append(f"it sets another project name ({str(data['name'])[:60]})")
    if "${secret:" in text:
        out.append("it contains '${secret:', which Proxer would replace")
    rel: set[str] = set()
    for svc, d in data["services"].items():
        if not isinstance(d, dict):
            continue
        for key in ("build", "extends"):
            if key in d:
                out.append(f"{svc}: uses '{key}', which needs more files than the compose file")
        for v in d.get("volumes") or []:
            src = v.get("source") if isinstance(v, dict) else str(v).split(":")[0] if ":" in str(v) else ""
            if isinstance(src, str) and src.startswith((".", "~")):
                rel.add(src)
        env_files = d.get("env_file") or []
        for f in env_files if isinstance(env_files, list) else [env_files]:
            f = f.get("path") if isinstance(f, dict) else f
            if f and str(f).removeprefix("./") != ".env" and not str(f).startswith("/"):
                rel.add(str(f))
        envs = d.get("environment") or {}
        pairs = envs.items() if isinstance(envs, dict) else (str(e).partition("=")[::2] for e in envs)
        for k, v in pairs:
            if SECRET_WORD_RE.search(str(k)) and not str(k).endswith("_FILE") and v not in (None, "") \
                    and not str(v).startswith("$"):
                out.append(f"{svc}: the value of {str(k)[:60]} is written in the compose file and would go into git; "
                           f"move it to the .env file next to it first")
    for kind in ("secrets", "configs"):
        for d in (data.get(kind) or {}).values():
            f = d.get("file") if isinstance(d, dict) else None
            if f and not str(f).startswith("/"):
                rel.add(str(f))
    if rel and not in_place:
        out.append(f"it uses paths relative to its folder ({', '.join(sorted(rel))[:200]}): make them absolute first")
    return out


def needs_module(module_id: str, what: str) -> str:
    """The sentence for a feature that needs a module the workspace does not have."""
    return f"{what} needs the module '{module_id}', which is not installed: install it from the hub first"


def stack_module_missing(modules: dict[str, Module]) -> str:
    """Why no stack can be imported ("" when one can): the module the import builds on has to be installed."""
    mod = modules.get(STACK_MODULE)
    if mod is None:
        return needs_module(STACK_MODULE, "the import of a Docker Compose stack")
    if mod.errors:
        return f"the module '{STACK_MODULE}' has errors: fix them or install it from the hub again"
    return ""


def stack_module(base: Module, mid: str, host: str, name: str, compose: str, env_secret: str | None) -> dict:
    """The workspace module of an imported stack: the workspace's compose-app (``base``, installed from the
    hub) with this stack as defaults."""
    spec = yamlcache.parse((Path(base.path) / "module.yaml").read_text())
    spec.update(id=mid, name=f"{name} (from {host})",
                description=f"Docker Compose stack {name}, imported from {host}.")
    spec.pop("requires", None)  # Docker is there already, maybe the distribution's: not ours to replace
    spec["inputs"]["name"]["default"] = name
    spec["inputs"]["compose"]["default"] = compose
    del spec["inputs"]["env_secret"]
    if env_secret:  # by its literal name: a computed one could read any secret
        del spec["inputs"]["env"]
    content = f"{{{{ secret('{env_secret}') }}}}" if env_secret else "{{ inputs.env }}"
    next(s for s in spec["steps"] if s["name"] == ".env")["file"]["content"] = content
    return spec
