"""A draft of an app set from a compose file (docs/app-sets.md, "Make a set of your own").

The compose file comes from a person or from a machine where the application runs already (``SCRIPT``, which only
reads). What differs from one installation to the next becomes a question, a generated secret, the app's database or
its address; the rest stays as it is. It is a draft: ``variables`` says what became of each variable and ``notes`` what
to look at, and nothing is saved.

A password in the compose file never gets into the draft, and no error or note repeats one.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from ipaddress import ip_address
from pathlib import PurePosixPath
from typing import Any

import yaml

from .appsets import SYSTEM_PATHS
from .ssh import Connection
from .updates import sections

MAX_TEXT = 256 * 1024
VAR = re.compile(r"\$\$|\$\{([A-Za-z_]\w*)(?:(:?[-?+])([^{}]*))?\}|\$([A-Za-z_]\w*)")
TOKEN = re.compile(r"PXR(\d+)PXR")
IF_BUNDLED = "{% if needs.database.use == 'bundled' %}"
SECRET_KEY = re.compile(r"(PASS(WORD|WD|PHRASE)?|PWD|SECRET|TOKEN|SALT|JWT|CREDENTIALS?|(API|ACCESS|PRIVATE|ENCRYPTION|"
                        r"MASTER|SIGNING|APP|AUTH|LICENSE|SECRET)_?KEY(_BASE)?)S?(_|$)")
NOT_SECRET = re.compile(r"(_FILE|_PATH|_DIR|_LENGTH|_EXPIR\w*|_TTL|_ENABLED?|_USER(NAME)?|_ID|_ALGORITHM|_URL|_URI)$")
# Issued by another service: only a person knows it.
GIVEN = re.compile(r"API_?KEY|ACCESS_?KEY|SMTP|MAIL|OAUTH|OIDC|OPENID|CLIENT|LICENSE|WEBHOOK|AWS|S3|LDAP|BOT|"
                   r"CLOUDFLARE|TUNNEL|PRIVATE_KEY|VAPID")
OWN_ADDRESS = re.compile(r"(^|_)(APP|BASE|PUBLIC|EXTERNAL|SITE|ROOT|SERVER|FRONTEND|CSRF|TRUSTED|OVERWRITE\w*|VIRTUAL|"
                         r"DOMAINS?|HOSTNAME|ORIGINS?|FQDN)(_|$)|^URL$|[^_]URL$")
DB_IMAGES = {"postgres": "postgresql", "mariadb": "mariadb", "mysql": "mysql"}
DB_KEY = re.compile(r"DB|DATABASE|POSTGRES|PG|MYSQL|MARIADB|SQL")
DB_PORT = {"postgresql": "5432", "mariadb": "3306", "mysql": "3306"}
WEB_PORTS = ("80", "8080", "3000", "8000", "5000", "8081", "8096", "9000", "443", "8443")
HOST_NAME = r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]*"
ADDRESS = re.compile(rf"(?:(https?)://)?((?:\d{{1,3}}\.){{3}}\d{{1,3}}|{HOST_NAME})(?::\d+)?")
LOGIN_URL = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*)://(?P<user>[^:/@\s]*):(?P<pw>[^@/\s]+)@"
                       r"(?P<host>[^:/?\s]+)(?P<port>:\d+)?(?P<name>/[^?\s]*)?")
FLAG = re.compile(r"(--?[a-z-]*(?:pass(?:word)?|token|secret))(=|\s+)(\S+)", re.I)
PLAIN_TEXT = r"[^\"\\$\r\n]*"  # what fits between the double quotes of the compose file
KEPT_MOUNTS = ("/etc/", "/dev/", "/run/", "/var/run/", "/proc/", "/sys/", "/lib/", "/usr/")


class DraftError(ValueError):
    """The compose file cannot become a set. The message repeats no value of it."""


@dataclass
class Draft:
    spec: dict[str, Any]
    files: dict[str, str]
    variables: list[dict[str, str]]
    notes: list[str]


@dataclass
class _Work:
    env: dict[str, str]
    asked: set[str]
    kept: set[str]
    tokens: list[str] = field(default_factory=list)
    known: dict[str, str] = field(default_factory=dict)  # a secret's value -> its token
    missing: dict[str, str] = field(default_factory=dict)  # a variable without a value -> its token
    questions: dict[str, dict] = field(default_factory=dict)
    secrets: dict[str, dict] = field(default_factory=dict)
    dotenv: dict[str, str] = field(default_factory=dict)
    hosts: set[str] = field(default_factory=set)  # DNS names of this installation
    variables: list[dict[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def token(self, template: str) -> str:
        """A stand-in that survives the YAML writer; ``template`` takes its place at the very end."""
        self.tokens.append(template)
        return f"PXR{len(self.tokens) - 1}PXR"

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def name(self, wanted: str) -> str:
        """A free name for a question or secret."""
        base = re.sub(r"[^a-z0-9_]+", "_", wanted.lower()).strip("_") or "value"
        base = base if base[0].isalpha() else f"v_{base}"
        out, n = base, 2
        while out in self.questions or out in self.secrets or out == "database_password":
            out, n = f"{base}_{n}", n + 1
        return out

    def ask(self, wanted: str, **spec: Any) -> str:
        key = self.name(wanted)
        self.questions[key] = {**spec, "label": spec.get("label") or key.replace("_", " ").capitalize()}
        return key

    def secret(self, wanted: str, value: str) -> str:
        """The token of a secret: generated for each app, or asked when another service issued it."""
        if value and value in self.known:
            return self.known[value]
        upper = wanted.upper()
        if GIVEN.search(upper) or value.startswith("base64:"):
            key = self.ask(wanted, type="secret", required=True, pattern=r"[^'\r\n]*")
            template = f"'{{{{ values.{key} }}}}'"
            if value.startswith("base64:"):
                self.note(f"{key}: the application wants this value in a form of its own (base64:...), so it is asked")
        else:
            key = self.name(wanted)
            self.secrets[key] = {"length": min(max(len(value), 24), 64)}
            if len(value) >= 32 and re.fullmatch(r"[0-9a-f]+", value):
                self.secrets[key]["charset"] = "hex"
            template = f"{{{{ secrets.{key} }}}}"
        self.dotenv[key.upper()] = template
        tok = self.token(f"${{{key.upper()}}}")
        if value:
            self.known[value] = tok
        return tok


# --- reading the compose file ------------------------------------------------------------------------------
def dotenv(text: str) -> dict[str, str]:
    """The variables of a .env file."""
    out = {}
    for ln in text.splitlines():
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][\w.-]*)\s*=\s*(.*?)\s*$", ln)
        if not m:
            continue
        v = m[2]
        if len(v) > 1 and v[0] in "'\"" and v[0] in v[1:]:
            v = v[1:v.index(v[0], 1)]
        else:
            v = re.split(r"\s+#", v)[0]
        out[m[1]] = v
    return out


def _filled(v: Any, w: _Work) -> Any:
    """The compose file with its variables filled in, the way compose does it. One without a value is a token."""
    if isinstance(v, dict):
        return {str(k): _filled(x, w) for k, x in v.items()}
    if isinstance(v, list):
        return [_filled(x, w) for x in v]
    if not isinstance(v, str):
        return v

    def one(m: re.Match[str]) -> str:
        if m[0] == "$$":
            return "$"
        name, op, other = m[1] or m[4], m[2] or "", m[3] or ""
        value = w.env.get(name)
        there = value is not None and (value != "" or not op.startswith(":"))
        if op.endswith("+"):
            return other if there else ""
        if there:
            return str(value)
        if op.endswith("-"):
            return other
        return w.missing.setdefault(name, "") or _missing(name, w)

    return VAR.sub(one, v)


def _missing(name: str, w: _Work) -> str:
    if is_secret(name):
        w.missing[name] = w.secret(name, "")
    else:
        key = w.ask(name, type="string", required=True, pattern=PLAIN_TEXT)
        w.missing[name] = w.token(f"{{{{ values.{key} }}}}")
        w.note(f"{name} has no value in the compose file, so it is a question")
    return w.missing[name]


def is_secret(key: str) -> bool:
    up = key.upper()
    return bool(SECRET_KEY.search(up)) and not NOT_SECRET.search(up)


def _environment(svc: dict) -> dict[str, Any]:
    env = svc.get("environment") or {}
    if isinstance(env, list):
        env = {k: v if eq else None for k, eq, v in (str(x).partition("=") for x in env)}
    return {str(k): ("true" if v is True else "false" if v is False else None if v is None else str(v))
            for k, v in env.items()} if isinstance(env, dict) else {}


def _services(text: str, w: _Work) -> tuple[dict[str, dict], dict[str, Any]]:
    if len(text.encode()) > MAX_TEXT:
        raise DraftError(f"the compose file is larger than {MAX_TEXT // 1024} KiB")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)  # not the message: it quotes the line
        raise DraftError("the compose file is not valid YAML" + (f" (line {mark.line + 1})" if mark else "")) from None
    except RecursionError:
        raise DraftError("the compose file is nested too deeply") from None
    services = data.get("services") if isinstance(data, dict) else None
    if not isinstance(services, dict) or not services or not all(isinstance(s, dict) for s in services.values()):
        raise DraftError("the compose file has no `services`")
    if data.get("include") or any("extends" in s for s in services.values()):
        raise DraftError("`include` and `extends` need other files: give the output of `docker compose config`")
    if any(not s.get("image") for s in services.values()):
        raise DraftError("a service has no `image`. An app cannot build one: publish the image first")
    for s in services.values():
        s["environment"] = _environment(s)
        files = s.pop("env_file", None)
        if files:
            if w.env:
                s["environment"] = {**w.env, **s["environment"]}
            else:
                w.note("env_file: its variables are missing here. Give them as `env` too")
        for key, value in s["environment"].items():
            if value is None:  # taken from the shell or the .env file
                s["environment"][key] = "${" + key + "}"
    top = {k: v for k, v in data.items() if k in ("volumes", "networks", "secrets", "configs")}
    return {str(k): _filled(s, w) for k, s in services.items()}, _filled(top, w)


# --- the parts of an application -----------------------------------------------------------------------------
@dataclass
class _Database:
    service: str
    engine: str
    plain: bool  # the official image: any server of this kind will do
    user: str = ""
    name: str = ""


def _find_database(services: dict[str, dict], w: _Work) -> _Database | None:
    found = []
    for name, s in services.items():
        repo = str(s["image"]).partition("@")[0].rsplit("/", 1)[-1].partition(":")[0].lower()
        engine = DB_IMAGES.get(repo) or next((e for k, e in DB_IMAGES.items() if k in repo), None)
        if engine is None and re.search(r"pgvecto|timescale|postgis", repo):
            engine = "postgresql"
        # an exporter, an admin page or a backup job is no server: only a server has these variables
        if engine and any(re.match(r"(POSTGRES|MYSQL|MARIADB)_(PASSWORD|ROOT_PASSWORD|DB|DATABASE|USER)", k)
                          for k in s["environment"]) and not re.search(r"backup|exporter|admin", repo):
            host = str(s["image"]).partition("/")[0] if "/" in str(s["image"]) else ""
            official = repo in DB_IMAGES and (host in ("", "library", "docker.io"))
            found.append(_Database(name, engine, official))
    if len(found) > 1:
        w.note("There are several databases: they stay plain containers, without the choice of another server")
        return None
    if not found:
        return None
    db = found[0]
    if db.service != "database" and "database" in services:
        w.note("A service that is no database is named `database`: rename it to let Proxer handle the database")
        return None
    return db


def _database(services: dict[str, dict], db: _Database, w: _Work) -> dict[str, Any]:
    """The database's service gets the values of `needs.database`, and so does whoever talks to it."""
    host, port = w.token("{{ needs.database.host }}"), w.token("{{ needs.database.port }}")
    user, name = w.token("{{ needs.database.user }}"), w.token("{{ needs.database.name }}")
    s, env = services[db.service], services[db.service]["environment"]
    w.dotenv["DB_PASSWORD"] = "{{ needs.database.password }}"
    password = w.token("${DB_PASSWORD}")
    pg = db.engine == "postgresql"
    prefix = "POSTGRES" if pg else "MARIADB" if any(k.startswith("MARIADB_") for k in env) else "MYSQL"
    keys = {"user": f"{prefix}_USER", "name": f"{prefix}_{'DB' if pg else 'DATABASE'}", "pw": f"{prefix}_PASSWORD"}
    root = f"{prefix}_ROOT_PASSWORD"
    db.user = env.get(keys["user"]) or ("postgres" if pg else "root")
    db.name = env.get(keys["name"]) or (db.user if pg else "")
    old = env.get(keys["pw"]) or (env.get(root) if db.user == "root" else "") or ""
    if old and not TOKEN.search(old):
        w.known[old] = password
    before = dict(env)
    env |= {keys["user"]: user, keys["name"]: name, keys["pw"]: password}
    if not pg:
        rootpw = before.get(root) or ""
        env[root] = w.secret("db_root_password", "" if rootpw == old else rootpw)
    for key in before:
        if key in (keys["user"], keys["name"], keys["pw"], root):
            became = "database" if key != root else "secret"
            w.variables.append({"service": "database", "variable": key, "became": became, "name": ""})

    def words(v: Any) -> Any:
        """User and database name in the health check and the command of the server."""
        if isinstance(v, list):
            return [name if i and v[i - 1] in ("-d", "--dbname") and x == db.name else words(x)
                    for i, x in enumerate(v)]
        if isinstance(v, dict):
            return {k: words(x) for k, x in v.items()}
        if not isinstance(v, str):
            return v
        if db.user == db.name:
            v = re.sub(rf"(-d\s*|--dbname=){re.escape(db.name)}\b", rf"\g<1>{name}", v)
        parts = {db.name: name, db.user: user} if db.name != db.user else {db.user: user}
        for word, tok in parts.items():
            if word and word not in ("postgres", "mysql", "mariadb", "root"):
                v = re.sub(rf"(?<![\w-]){re.escape(word)}(?![\w-])", tok, v)
        return v

    if isinstance(s.get("healthcheck"), dict):
        s["healthcheck"] = words(s["healthcheck"])
    if s.pop("ports", None):
        w.note("The database is not open to the network any more, only to the application")

    linked = False
    for svc, other in services.items():
        if svc == db.service:
            continue
        for key, value in list(other["environment"].items()):
            if not isinstance(value, str):
                continue
            new = value

            def url(m: re.Match[str]) -> str:
                if m["host"] != db.service:
                    return m[0]
                return f"{m['scheme']}://{user}:{password}@{host}:{port}" + (f"/{name}" if (m["name"] or "/") != "/"
                                                                            else m["name"] or "")

            new = LOGIN_URL.sub(url, new)
            if new == value and value == db.service:
                new = host
            elif new == value and value == f"{db.service}:{DB_PORT[db.engine]}":
                new = f"{host}:{port}"
            elif new == value and re.search(rf"//{re.escape(db.service)}:\d+", value):  # jdbc:postgresql://db:5432/app
                new = re.sub(rf"//{re.escape(db.service)}:\d+(/{re.escape(db.name)}\b)?",
                             lambda m: f"//{host}:{port}" + (f"/{name}" if m[1] else ""), value)
            linked = linked or new != value
            up = key.upper()
            if new == value and DB_KEY.search(up):
                if "PORT" in up and value == DB_PORT[db.engine]:
                    new = port
                elif value == db.user and ("USER" in up or value != db.name):
                    new = user
                elif value == db.name and value:
                    new = name
            if new != value:
                other["environment"][key] = new
                w.variables.append({"service": svc, "variable": key, "became": "database", "name": ""})

    need: dict[str, Any] = {"engine": db.engine, "options": ["bundled"], "default": "bundled"}
    if db.plain and linked:
        need["options"] = ["bundled", "existing", "new"]
    elif db.plain:
        w.note("No variable names the server of the database, so only the bundled one is offered")
    else:
        w.note(f"The database runs from an image of its own kind ({s['image']}): only the bundled one is offered")
    if db.service != "database":
        del services[db.service]
        for other in services.values():
            deps = other.get("depends_on")
            if isinstance(deps, list):
                other["depends_on"] = ["database" if d == db.service else d for d in deps]
            elif isinstance(deps, dict) and db.service in deps:
                other["depends_on"] = {"database" if k == db.service else k: v for k, v in deps.items()}
        # whoever knows it by its old name still finds it
        nets = s.get("networks")
        if nets is None:
            s["networks"] = {"default": {"aliases": [db.service]}}
        else:
            s["networks"] = {n: {**((nets[n] if isinstance(nets, dict) else None) or {}), "aliases": [db.service]}
                             for n in nets}
    else:
        del services["database"]
    services["database"] = s  # last, so that its condition stands in one place
    return need


def _networks(services: dict[str, dict], top: dict[str, Any], w: _Work) -> None:
    nets = top.get("networks") or {}
    if any(isinstance(n, dict) and n.get("external") for n in nets.values()):
        top.pop("networks")
        for s in services.values():
            s.pop("networks", None)
        w.note("The external network is gone: all containers share the network of the app")


def _ports(services: dict[str, dict], w: _Work) -> tuple[str, str]:
    """(question of the web port, scheme). Every published port is a question."""
    rows = []  # [service, index, host, container, protocol]
    for name, s in services.items():
        for i, p in enumerate(s.get("ports") or []):
            if isinstance(p, dict):
                rows.append([name, i, str(p.get("published") or p.get("target")), str(p.get("target")),
                             str(p.get("protocol") or "tcp")])
                continue
            text, _, proto = str(p).partition("/")
            ip, _, rest = text.rpartition(":")[0].rpartition(":") if text.count(":") > 1 else ("", "", "")
            parts = [rest, text.rpartition(":")[2]] if text.count(":") > 1 else text.split(":")
            if ip.strip("[]") in ("127.0.0.1", "::1"):
                w.note(f"Port {parts[0]} was open to the machine itself only. It is open to the network now, so that a "
                       "proxy reaches it")
            rows.append([name, i, parts[0], parts[-1], proto or "tcp"])
        if s.get("network_mode") == "host":
            w.note(f"{name} uses the network of the machine: its ports are not visible here, set `publish` by hand")
    single = [r for r in rows if r[2].isdigit() and r[3].isdigit()]
    if len(single) < len(rows):
        w.note("A range of ports stays as it is")
    tcp = [r for r in single if r[4] == "tcp"]
    web = min(tcp, key=lambda r: WEB_PORTS.index(r[3]) if r[3] in WEB_PORTS else 99, default=None)
    asked: dict[str, str] = {}
    for r in [*([web] if web else []), *[r for r in single if r is not web]]:
        name, i, host, container, proto = r
        if host not in asked:
            label = "Port" if r is web else f"Port for {name} ({container}/{proto})"
            asked[host] = w.ask("port" if r is web else f"port_{container}", type="int", default=int(host), min=1,
                                max=65535, label=label)
        services[name]["ports"][i] = w.token(f"{{{{ values.{asked[host]} }}}}") + f":{container}" \
            + ("" if proto == "tcp" else f"/{proto}")
    return (asked[web[2]], "https" if web[3] in ("443", "8443") else "http") if web else ("", "")


def _volumes(services: dict[str, dict], w: _Work) -> None:
    asked: dict[str, str] = {}
    for name, s in services.items():
        for i, v in enumerate(s.get("volumes") or []):
            if isinstance(v, dict):
                src, dest = str(v.get("source") or ""), str(v.get("target") or "")
                if v.get("type") not in (None, "bind"):
                    continue
            else:
                src, _, rest = str(v).partition(":")
                dest = rest.partition(":")[0]
                if not rest:
                    continue
            if src.startswith("./") or src == ".":
                if PurePosixPath(src).suffix:
                    w.note(f"{name} mounts the file {src}, which an app cannot bring along: Docker makes an empty "
                           "folder of that name")
                continue
            if not src.startswith(("/", "~", "../")) or src.rstrip("/") in SYSTEM_PATHS or src.startswith(KEPT_MOUNTS):
                continue
            if name == "database":
                new = "./database" if len([x for x in s["volumes"] if str(x).startswith("./database")]) == 0 \
                    else f"./database-{i}"
            else:
                key = src.rstrip("/")
                if key not in asked:
                    asked[key] = w.ask(PurePosixPath(dest).name or "data", type="storage",
                                       help=f"Mounted in {name} as {dest}. Empty: a folder next to the app")
                new = w.token(f"{{{{ values.{asked[key]} }}}}")
            if isinstance(v, dict):
                v["source"] = new
            else:
                s["volumes"][i] = f"{new}:{rest}"


def _own_address(key: str, value: str, services: dict[str, dict], w: _Work, public: bool) -> tuple[str, str]:
    """(new value, what it became) for a value that holds the name or address of an installation."""
    became = ""
    parts = re.split(r"[\s,;]+", value.strip())
    if public and len(parts) > 1 and OWN_ADDRESS.search(key.upper()) and all(ADDRESS.fullmatch(x) for x in parts):
        w.hosts |= {ADDRESS.fullmatch(x)[2] for x in parts}  # type: ignore[index]
        return w.token("{{ address.url }}" if "://" in value else "{{ address.host }}"), "address"

    def one(m: re.Match[str]) -> str:
        nonlocal became
        host = m[2]
        try:
            private = ip_address(host).is_private and host not in ("0.0.0.0", "127.0.0.1")
            if not private:
                return m[0]
        except ValueError:
            private = host.lower().endswith((".local", ".lan", ".home", ".internal", ".home.arpa", ".fritz.box"))
        if host in services:
            return m[0]
        whole = m[0] == value or m[1]
        if public and whole and OWN_ADDRESS.search(key.upper()):
            became = "address"
            w.hosts.add(host)
            return w.token("{{ address.url }}" if m[1] else "{{ address.host }}")
        if private:
            became = "question"
            tok = w.token(f"{{{{ values.{w.ask(key, type='string', required=True, pattern=PLAIN_TEXT)} }}}}")
            return m[0].replace(host, tok, 1)  # http:// and the port stay
        return m[0]

    return ADDRESS.sub(one, value), became


def _variables(services: dict[str, dict], w: _Work, public: bool) -> None:
    for name, s in services.items():
        done = {v["variable"] for v in w.variables if v["service"] == name}
        for key, value in s["environment"].items():
            if key in done:
                continue
            became, up, label = "", key.upper(), key.replace("_", " ").capitalize()
            row = {"service": name, "variable": key}
            if whole := TOKEN.fullmatch(value):  # it had no value
                m = re.search(r"values\.(\w+)", w.tokens[int(whole[1])])
                w.variables.append({**row, "became": "question" if m else "secret", "name": m[1] if m else ""})
                continue
            if (value in w.known and not _word(value)) or (is_secret(key) and value and key not in w.kept
                                    and value.lower() not in ("true", "false", "yes", "no", "none")
                                    and not value.startswith(("/", "http://", "https://"))):
                new = w.secret(key, value)
                became = "database" if w.tokens[int(TOKEN.findall(new)[0])] == "${DB_PASSWORD}" else "secret"
            else:
                def login(m: re.Match[str], key: str = key) -> str:
                    if TOKEN.search(m["pw"]):
                        return m[0]
                    tok = w.secret(f"{key}_password", m["pw"])
                    return m[0].replace(f":{m['pw']}@", f":{tok}@", 1)

                new = LOGIN_URL.sub(login, value)
                became = "secret" if new != value else ""
                if not became and key not in w.kept:
                    new, became = _own_address(key, value, services, w, public)
                if not became and key not in w.kept and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
                    new = w.token(f"{{{{ values.{w.ask(key, type='string', required=True, pattern=PLAIN_TEXT)} }}}}")
                    became = "question"
                zone = re.search(r"(^|_)(TZ|TIME_?ZONE)$", up)
                ids = re.search(r"(^|_)(PUID|PGID|UID|GID)$", up) if value.isdigit() else None
                if not became and (key in w.asked or (key not in w.kept and (zone or ids))):
                    wanted = "timezone" if zone else ids[2].lower().removeprefix("p") if ids else key  # type: ignore[index]
                    kind: dict[str, Any] = {"type": "string", "default": value, "pattern": PLAIN_TEXT}
                    if zone:
                        kind = {"type": "string", "default": "Etc/UTC", "pattern": "[A-Za-z0-9_+/-]+"}
                        label = "Time zone"
                    elif value.isdigit() and len(value) < 10 and str(int(value)) == value:
                        kind = {"type": "int", "default": int(value)}
                    elif value in ("true", "false"):
                        kind = {"type": "choice", "options": ["true", "false"], "default": value}
                    if (zone or ids) and wanted in w.questions:
                        q = wanted  # one answer for all containers
                    else:
                        q = w.ask(wanted, label=label, **kind)
                    new, became = w.token(f"{{{{ values.{q} }}}}"), "question"
            s["environment"][key] = new
            named = [re.search(r"values\.(\w+)", w.tokens[int(t)]) for t in TOKEN.findall(new)]
            w.variables.append({**row, "became": became or "fixed", "name": next((m[1] for m in named if m), "")})


def _word(value: str) -> bool:
    """A password like `paperless` or `changeme`: the same text elsewhere is most likely no password."""
    return len(value) < 6 or bool(re.fullmatch(r"[a-z_-]+", value))


def _rest(v: Any, w: _Work) -> Any:
    """Commands, labels and the like: no known password, and none behind --password."""
    if isinstance(v, dict):
        return {k: x if k in ("image", "depends_on", "networks") else _rest(x, w) for k, x in v.items()}
    if isinstance(v, list):
        out: list[Any] = []
        for i, x in enumerate(v):
            before = v[i - 1] if i else None
            if isinstance(x, str) and isinstance(before, str) and not TOKEN.search(x) \
                    and re.fullmatch(r"--?[a-z-]*(pass(word)?|token|secret)", before, re.I):
                x = w.secret(before.strip("-"), x)
            out.append(_rest(x, w))
        return out
    if not isinstance(v, str):
        return v
    for value in sorted(w.known, key=len, reverse=True):
        if not _word(value):
            v = v.replace(value, w.known[value])
    for host in sorted(w.hosts, key=len, reverse=True):
        v = re.sub(rf"(?<![\w.-]){re.escape(host)}(?![\w-])", lambda _: w.token("{{ address.host }}"), v)
    v = LOGIN_URL.sub(lambda m: m[0] if TOKEN.search(m["pw"]) else
                      m[0].replace(f":{m['pw']}@", f":{w.secret('password', m['pw'])}@", 1), v)
    return FLAG.sub(lambda m: m[0] if TOKEN.search(m[3]) or m[3].startswith("$") else
                    f"{m[1]}{m[2]}{w.secret(m[1].strip('-'), m[3])}", v)


# --- writing it down -----------------------------------------------------------------------------------------
class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data: Any) -> bool:
        return True

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        return super().increase_indent(flow, False)


def _string(dumper: yaml.SafeDumper, v: str) -> yaml.Node:
    return dumper.represent_scalar("tag:yaml.org,2002:str", v, style='"' if TOKEN.search(v) else None)


_Dumper.add_representer(str, _string)


def _marked(d: dict, keys: list[str], n: int) -> dict:
    """The mapping with a marker before and after these entries, which become {% if %} and {% endif %}."""
    rest = {k: v for k, v in d.items() if k not in keys}
    return {**rest, f"PXRIF{n}": None, **{k: d[k] for k in keys if k in d}, f"PXREND{n}": None}


def _text(services: dict[str, dict], top: dict[str, Any], optional: bool, w: _Work) -> str:
    out: dict[str, Any] = {"services": services, **{k: v for k, v in top.items() if v}}
    if optional:
        for name, s in services.items():
            deps = s.get("depends_on")
            if isinstance(deps, list):
                deps = s["depends_on"] = {d: {"condition": "service_started"} for d in deps}
            if name != "database" and isinstance(deps, dict) and "database" in deps:
                if len(deps) == 1:
                    services[name] = _marked(s, ["depends_on"], 1)
                else:
                    s["depends_on"] = _marked(deps, ["database"], 1)
        mine = {str(v).partition(":")[0] if isinstance(v, str) else str(v.get("source"))
                for v in services["database"].get("volumes") or []}
        others = {str(v).partition(":")[0] if isinstance(v, str) else str(v.get("source"))
                  for n, s in services.items() if n != "database" for v in s.get("volumes") or []}
        out["services"] = _marked(services, ["database"], 1)
        volumes = top.get("volumes") or {}
        if only := [v for v in volumes if v in mine - others]:
            out = _marked(out, ["volumes"], 1) if len(only) == len(volumes) else \
                {**out, "volumes": _marked(volumes, only, 1)}
    text = yaml.dump(out, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1000)
    text = text.replace("$", "$$")
    text = re.sub(r"\{[{%#]", lambda m: "{{ '" + m[0] + "' }}", text)
    text = re.sub(r"(?m)^ *PXRIF\d+: null$", IF_BUNDLED, text)
    text = re.sub(r"(?m)^ *PXREND\d+: null$", "{% endif %}", text)
    return TOKEN.sub(lambda m: w.tokens[int(m[1])], text)


def draft(compose: str, *, set_id: str, name: str, env: str = "", ask: list[str] | None = None,
          keep: list[str] | None = None, min_proxer: str = "") -> Draft:
    """``ask``: variables that become questions, ``keep``: variables that stay as they are."""
    w = _Work(dotenv(env), set(ask or []), set(keep or []))
    services, top = _services(compose, w)
    if any(top.pop(k, None) for k in ("secrets", "configs")):
        w.note("`secrets` and `configs` of the compose file need files an app cannot bring along: remove them or use "
               "variables")
        for s in services.values():
            s.pop("secrets", None)
            s.pop("configs", None)
    for svc, s in services.items():
        s.pop("container_name", None)  # two apps of a set would collide
        s.pop("build", None)
        labels = s.get("labels")
        items = [str(x) for x in labels] if isinstance(labels, list | dict) else []
        if any(x.startswith("traefik.") for x in items):
            left = [x for x in labels if not str(x).startswith("traefik.")] if isinstance(labels, list) else \
                {k: v for k, v in labels.items() if not k.startswith("traefik.")}
            s["labels"] = left
            w.note("The labels for Traefik are gone: Proxer gives the app its address")
        for key in ("labels", "environment"):
            if key != "environment" and not s.get(key):
                s.pop(key, None)
        tag = str(s["image"]).partition("@")[0].rsplit("/", 1)[-1].partition(":")[2]
        if "@sha256:" not in str(s["image"]) and not re.search(r"\d", tag):
            w.note(f"{svc}: give the image a fixed version, {s['image']} can become another one any day")
    _networks(services, top, w)
    db = _find_database(services, w)
    need = _database(services, db, w) if db else None
    port, scheme = _ports(services, w)
    _volumes(services, w)
    _variables(services, w, bool(port))
    services = {k: _rest(s, w) for k, s in services.items()}
    for s in services.values():
        if not s["environment"]:
            del s["environment"]
    if unknown := (w.asked | w.kept) - {v["variable"] for v in w.variables}:
        raise DraftError(f"no service has the variable {', '.join(sorted(unknown)[:5])}")
    text = _text(services, top, bool(need and len(need["options"]) > 1), w)
    inputs: dict[str, Any] = {"compose": {"template": "compose.yaml"}}
    if w.dotenv:
        inputs["env"] = "".join(f"{k}={v}\n" for k, v in w.dotenv.items())
    if port:
        inputs["check_url"] = f"{scheme}://127.0.0.1:{{{{ values.{port} }}}}/"
    spec: dict[str, Any] = {
        "id": set_id, "name": name, "version": "1.0.0", **({"min_proxer": min_proxer} if min_proxer else {}),
        "description": "", "category": "Other", "ask": w.questions,
        **({"needs": {"database": need}} if need else {}),
        **({"publish": {"port": f"{{{{ values.{port} }}}}", **({"scheme": "https"} if scheme == "https" else {})}}
           if port else {}),
        **({"secrets": w.secrets} if w.secrets else {}),
        "modules": [{"id": "docker", "shared": True}, {"id": "compose-app", "inputs": inputs}]}
    return Draft(spec, {"compose.yaml": text}, w.variables, w.notes)


# --- an application that runs already --------------------------------------------------------------------------
SCRIPT = r'''
export LC_ALL=C
command -v docker >/dev/null 2>&1 || { echo "@@none"; exit 0; }
ids=$(docker ps -q | head -n 200)
echo "@@list"
[ -z "$ids" ] || docker inspect --format '{{json .Name}} {{json .Config.Image}} {{json .Config.Labels}}' $ids
'''
_READ = r'''
export LC_ALL=C
for f in __FILES__; do
  echo "@@file"
  [ -f "$f" ] && head -c 262144 "$f" | base64 -w0; echo
done
'''
_INSPECT = r'''
export LC_ALL=C
echo "@@container"; docker inspect __NAME__ | base64 -w0; echo
echo "@@image"; docker image inspect "$(docker inspect --format '{{.Image}}' __NAME__)" | base64 -w0; echo
'''
_LABEL = "com.docker.compose."
_CONTAINER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")


def _quote(v: str) -> str:
    return "'" + v.replace("'", "'\\''") + "'"


def running(conn: Connection) -> list[dict[str, Any]]:
    """What runs in Docker on a machine: [{name, kind: compose | container, containers: [{name, image}], files}]."""
    r = conn.run(SCRIPT, timeout=60)
    if not r.ok:
        raise DraftError("Docker did not answer on the machine")
    out: dict[tuple[str, str], dict[str, Any]] = {}
    dec = json.JSONDecoder()
    for ln in sections(r.out).get("list", []):
        try:
            name, pos = dec.raw_decode(ln)
            image, pos = dec.raw_decode(ln, pos + 1)
            labels = dec.raw_decode(ln, pos + 1)[0] or {}
        except ValueError:
            continue
        name = str(name).lstrip("/")
        project = str(labels.get(f"{_LABEL}project") or "")
        kind = "compose" if project else "container"
        folder = str(labels.get(f"{_LABEL}project.working_dir") or "")
        files = [f if f.startswith("/") else f"{folder}/{f}"
                 for f in str(labels.get(f"{_LABEL}project.config_files") or "").split(",") if f]
        row = out.setdefault((kind, project or name), {"name": project or name, "kind": kind, "containers": [],
                                                       "files": files, "folder": folder})
        row["containers"].append({"name": name[:128], "image": str(image)[:200]})
    return sorted(out.values(), key=lambda x: (x["kind"] == "container", x["name"]))


def read_running(conn: Connection, name: str) -> tuple[str, str]:
    """(compose file, .env) of what runs under this name. Both can hold passwords: they go into ``draft`` only."""
    import base64

    app = next((a for a in running(conn) if a["name"] == name), None)
    if app is None:
        raise DraftError(f"nothing named '{name}' runs in Docker there")

    def decoded(lines: list[str]) -> str:
        try:
            return base64.b64decode("".join(lines)).decode()
        except (ValueError, UnicodeDecodeError):
            return ""

    if app["kind"] == "compose":
        if len(app["files"]) != 1:
            raise DraftError("the project has several compose files: give the output of `docker compose config`")
        script = _READ.replace("__FILES__", f"{_quote(app['files'][0])} {_quote(app['folder'] + '/.env')}")
        r = conn.run(script, timeout=60)
        texts = [decoded(part.split("\n")) for part in r.out.split("@@file\n")[1:]] if r.ok else []
        if len(texts) != 2 or not texts[0]:
            raise DraftError("the compose file of the project is not on the machine any more")
        return texts[0], texts[1]
    if not _CONTAINER.match(name):
        raise DraftError("not a container name")
    r = conn.run(_INSPECT.replace("__NAME__", _quote(name)), timeout=60)
    sec = sections(r.out) if r.ok else {}
    try:
        found = json.loads(decoded(sec.get("container", [])))[0]
        image = json.loads(decoded(sec.get("image", [])))[0]
    except (ValueError, IndexError, KeyError):
        raise DraftError("the container could not be read") from None
    return _from_container(name, found, image), ""


def _from_container(name: str, c: dict, image: dict) -> str:
    """The compose file of a container somebody started with `docker run`."""
    conf, host, base = c.get("Config") or {}, c.get("HostConfig") or {}, image.get("Config") or {}
    svc: dict[str, Any] = {"image": conf.get("Image")}
    restart = (host.get("RestartPolicy") or {}).get("Name")
    svc["restart"] = restart if restart in ("always", "unless-stopped", "on-failure") else "unless-stopped"
    preset = set(base.get("Env") or [])
    env = dict(e.partition("=")[::2] for e in conf.get("Env") or [] if e not in preset)
    for key, theirs, default in (("command", conf.get("Cmd"), base.get("Cmd")),
                                 ("entrypoint", conf.get("Entrypoint"), base.get("Entrypoint")),
                                 ("user", conf.get("User"), base.get("User"))):
        if theirs and theirs != default:
            svc[key] = theirs
    ports = []
    for port, binds in (host.get("PortBindings") or {}).items():
        for b in (binds or [])[:1]:
            ip = b.get("HostIp") or ""
            ports.append((f"{ip}:" if ip in ("127.0.0.1", "::1") else "") + f"{b.get('HostPort')}:{port}")
    volumes, named = [], {}
    for m in c.get("Mounts") or []:
        src = m.get("Source") if m.get("Type") == "bind" else m.get("Name")
        if m.get("Type") == "volume":
            if re.fullmatch(r"[0-9a-f]{64}", str(src)):  # it had no name
                src = PurePosixPath(str(m.get("Destination"))).name or "data"
            named[str(src)] = None
        if m.get("Type") in ("bind", "volume"):
            volumes.append(f"{src}:{m.get('Destination')}" + ("" if m.get("RW", True) else ":ro"))
    if host.get("NetworkMode") == "host":
        svc["network_mode"] = "host"
    for key, value in (("ports", ports), ("volumes", volumes), ("environment", env), ("cap_add", host.get("CapAdd")),
                       ("privileged", host.get("Privileged")),
                       ("devices", [f"{d.get('PathOnHost')}:{d.get('PathInContainer')}"
                                    for d in host.get("Devices") or []])):
        if value:
            svc[key] = value

    def literal(v: Any) -> Any:  # what docker shows is final: no variables in it
        return v.replace("$", "$$") if isinstance(v, str) else [literal(x) for x in v] if isinstance(v, list) else \
            {k: literal(x) for k, x in v.items()} if isinstance(v, dict) else v

    key = re.sub(r"[^a-zA-Z0-9_-]", "-", name).strip("-") or "app"
    return yaml.safe_dump({"services": {key: literal(svc)}, **({"volumes": named} if named else {})}, sort_keys=False)
