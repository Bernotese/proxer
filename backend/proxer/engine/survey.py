"""What is on a machine that an app could use: Docker, database servers (installed or in a container) and
storage. It only reads. Somebody asks for it (POST /api/survey); no schedule or run does.

What a machine prints is untrusted: values are cut and checked, and nothing that could hold a credential is
printed at all. From a container's environment only the names of the variables are looked at; a login a
database container needs is used inside that container and never leaves it.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .ssh import Connection
from .updates import sections

ENGINES = {"postgresql": "PostgreSQL", "mariadb": "MariaDB", "mysql": "MySQL"}
PORTS = {"postgresql": 5432, "mariadb": 3306, "mysql": 3306}
MAX_ITEMS = 100
GIB = 1024 ** 3

# One line per question, `key value`; the same for a server on the machine and one in a container.
_PG = ("select 'version '||current_setting('server_version') union all "
       "select 'listen '||current_setting('listen_addresses') union all "
       "select 'databases '||count(*) from pg_database where not datistemplate union all "
       "select 'extension '||name from pg_available_extensions order by 1")
_MY = ("select concat('version ',version()) union all select concat('listen ',@@bind_address) union all "
       "select concat('port ',@@port) union all select concat('databases ',count(*)) from "
       "information_schema.schemata where schema_name not in "
       "('mysql','sys','information_schema','performance_schema')")

SCRIPT = r'''
export LC_ALL=C
echo "@@system"
nproc 2>/dev/null | sed 's/^/cpus /'
awk '/^MemTotal|^MemAvailable/ {print $1, $2}' /proc/meminfo
echo "@@df"
timeout 10 df -PTlB1 2>/dev/null | tail -n +2 | head -n 200
echo "@@nfs"
awk '$3 ~ /^(nfs4?|cifs)$/ {print $1, $2}' /proc/mounts | head -n 100
if command -v pg_lsclusters >/dev/null 2>&1; then
  pg_lsclusters -h 2>/dev/null | awk '$4 ~ /^online/ {print $3}' | head -n 5 | while read -r port; do
    echo "@@db postgresql host $port"
    runuser -u postgres -- timeout 15 psql -X -p "$port" -d postgres -tAc "__PG__" 2>/dev/null </dev/null
  done
fi
for c in mariadb mysql; do
  command -v "$c" >/dev/null 2>&1 || continue
  if out=$(timeout 15 "$c" -N -B -e "__MY__" 2>/dev/null </dev/null); then
    echo "@@db mysql host 0"; printf '%s\n' "$out"
  fi
  break
done
if command -v docker >/dev/null 2>&1 && v=$(timeout 15 docker version --format '{{.Server.Version}}' 2>/dev/null); then
  echo "@@docker"
  echo "version $v"
  dpkg-query -W -f 'package ${db:Status-Status}\n' docker-ce 2>/dev/null
  root=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null)
  df -PB1 "${root:-/var/lib/docker}" 2>/dev/null | awk 'NR == 2 {print "free", $4}'
  echo "@@containers"
  ids=$(docker ps -q | head -n 200)
  fmt='{{json .Name}} {{json .Config.Image}} {{json (index .Config.Labels "com.docker.compose.project")}}'
  fmt="$fmt {{json .NetworkSettings.Ports}}"
  [ -z "$ids" ] || docker inspect --format "$fmt" $ids
  for id in $ids; do
    env=$(docker inspect --format '{{range .Config.Env}}{{println (index (split . "=") 0)}}{{end}}' "$id")
    name=$(docker inspect --format '{{.Name}}' "$id")
    case $'\n'"$env"$'\n' in
      *$'\nPGDATA\n'*)
        echo "@@db postgresql ${name#/} 5432"
        timeout 20 docker exec "$id" sh -c 'exec psql -X -U "${POSTGRES_USER:-postgres}" -d postgres -tAc "$1"' - \
          "__PG__" 2>/dev/null </dev/null ;;
      *$'\nMARIADB_VERSION\n'*|*$'\nMYSQL_VERSION\n'*)
        echo "@@db mysql ${name#/} 3306"
        timeout 20 docker exec "$id" sh -c 'f="${MARIADB_ROOT_PASSWORD_FILE:-$MYSQL_ROOT_PASSWORD_FILE}"
          export MYSQL_PWD="${MARIADB_ROOT_PASSWORD:-$MYSQL_ROOT_PASSWORD}"; [ -z "$f" ] || MYSQL_PWD=$(cat "$f")
          c=mariadb; command -v $c >/dev/null 2>&1 || c=mysql; exec $c -uroot -N -B -e "$1"' - \
          "__MY__" 2>/dev/null </dev/null ;;
    esac
  done
fi
true
'''.replace("__PG__", _PG).replace("__MY__", _MY)
_SKIP_FS = {"tmpfs", "devtmpfs", "overlay", "squashfs", "efivarfs", "vfat", "iso9660", "ramfs", "fuse.lxcfs"}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")


def survey(conn: Connection) -> dict[str, Any]:
    """{error, cpus, memory_mb, memory_free_mb, docker: {version, free_gb} | None, storage, databases}."""
    out: dict[str, Any] = {"error": None, "cpus": None, "memory_mb": None, "memory_free_mb": None, "docker": None,
                           "storage": [], "databases": []}
    r = conn.run(SCRIPT, timeout=180)
    if not r.ok:
        return {**out, "error": (r.err.strip().splitlines() or ["the machine did not answer"])[-1][:200]}
    sec = sections(r.out)
    system = _pairs(sec.get("system", []))
    out["cpus"] = _int(system.get("cpus"))
    out["memory_mb"] = (_int(system.get("MemTotal:")) or 0) // 1024 or None
    out["memory_free_mb"] = (_int(system.get("MemAvailable:")) or 0) // 1024 or None
    out["storage"] = _storage(sec.get("df", []), sec.get("nfs", []))
    containers = _containers(sec.get("containers", []))
    if "docker" in sec:
        d = _pairs(sec["docker"])
        free = _int(d.get("free"))
        # official: Docker's own packages, which the module `docker` installs, not the distribution's
        out["docker"] = {"version": d.get("version", "")[:40], "official": d.get("package") == "installed",
                         "free_gb": round(free / GIB, 1) if free else None,
                         "containers": len(containers)}
    for key, lines in sec.items():
        if key.startswith("db ") and len(out["databases"]) < MAX_ITEMS and (db := _database(key, lines, containers)):
            out["databases"].append(db)
    return out


def _pairs(lines: list[str]) -> dict[str, str]:
    return dict((a, b.strip()) for a, _, b in (ln.partition(" ") for ln in lines) if a)


def _int(v: Any) -> int | None:
    m = re.match(r"\d{1,18}", str(v or "").strip())
    return int(m.group()) if m else None


def _storage(df: list[str], nfs: list[str]) -> list[dict]:
    """File systems of the machine with their free space, then what is mounted from elsewhere (not asked for
    its size: a server that is off would block)."""
    out: dict[str, dict] = {}
    for ln in df:
        f = ln.split(None, 6)
        if len(f) == 7 and f[1] not in _SKIP_FS and f[6].startswith("/") \
                and not f[6].startswith(("/boot", "/snap", "/etc/")):
            size, free = _int(f[2]) or 0, _int(f[4]) or 0
            out.setdefault(f[6], {"mount": f[6][:400], "kind": "disk", "source": f[0][:200],
                                  "size_gb": round(size / GIB, 1), "free_gb": round(free / GIB, 1)})
    for ln in nfs:
        src, _, mount = ln.partition(" ")
        if mount.startswith("/"):
            out[mount] = {"mount": mount[:400], "kind": "share", "source": src[:400], "size_gb": None, "free_gb": None}
    return sorted(out.values(), key=lambda s: s["mount"])[:MAX_ITEMS]


def _containers(lines: list[str]) -> dict[str, dict]:
    """{name: {image, project, ports: {container port: [host ip, host port]}}}."""
    out, dec = {}, json.JSONDecoder()
    for ln in lines:
        vals, pos = [], 0
        try:
            while len(vals) < 4:
                v, pos = dec.raw_decode(ln, pos)
                vals.append(v)
                pos += 1
        except ValueError:
            continue
        ports = {}
        for port, binds in (vals[3] if isinstance(vals[3], dict) else {}).items():
            if binds and isinstance(binds, list) and isinstance(binds[0], dict):
                open_to = [b for b in binds if b.get("HostIp") not in ("127.0.0.1", "::1")]
                b = (open_to or binds)[0]
                ports[str(port)] = [str(b.get("HostIp") or "0.0.0.0"), _int(b.get("HostPort"))]
        out[str(vals[0]).lstrip("/")] = {"image": str(vals[1])[:200], "project": str(vals[2] or "")[:80],
                                         "ports": ports}
    return out


def _database(key: str, lines: list[str], containers: dict[str, dict]) -> dict | None:
    _, engine, where, port_text = (key.split() + [""] * 4)[:4]
    facts = _pairs([ln for ln in lines if not ln.startswith("extension ")])
    version = facts.get("version", "")[:80]
    if engine == "mysql" and "mariadb" in version.lower():
        engine = "mariadb"
    number = re.match(r"\d+(\.\d+)*", version)
    db: dict[str, Any] = {
        "engine": engine, "version": number.group() if number else "", "container": None, "image": "", "project": "",
        "port": _int(facts.get("port")) or _int(port_text), "databases": _int(facts.get("databases")),
        "extensions": sorted({ln[10:].strip()[:80] for ln in lines if ln.startswith("extension ")})[:300],
        # local: answers on the machine itself only; closed: a container without a published port
        "reach": "network", "error": None if number else "it did not answer; is it still starting?"}
    if engine not in ENGINES:
        return None
    if where == "host":
        listen = {x.strip() for x in facts.get("listen", "").split(",")}
        if listen <= {"localhost", "127.0.0.1", "::1", ""}:
            db["reach"] = "local"
        return db
    c = containers.get(where)
    if c is None or not _NAME.match(where):
        return None
    bound = c["ports"].get(f"{PORTS[engine]}/tcp")
    db |= {"container": where, "image": c["image"], "project": c["project"], "port": bound[1] if bound else None,
           "reach": "closed" if not bound else "local" if bound[0] in ("127.0.0.1", "::1") else "network"}
    return db
