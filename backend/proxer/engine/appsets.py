"""App sets: what turns modules into a finished application (docs/app-sets.md).

A set is a folder ``sets/<id>/<version>/`` with ``set.yaml`` and the files of the application, usually a compose file.
It asks a few questions (``ask``), names the secrets to generate (``secrets``) and says which modules set the
application up with which inputs. It holds no commands: those are in modules only.

An app (``apps/<id>.yaml``, models.App) is one installation of a set on a machine: the set, its version, the machine
and the answers. Its modules are worked out from both on every read (``derive``) and written nowhere, the way
the baseline is. Each belongs to the app alone and runs as the copy ``<module>@<app id>`` (``once``: under its id).
A module marked ``shared`` (docker) belongs to the machine: installing the app adds it to the machine's own list
when it is not there, and nothing of the app changes or removes it later.

A set can need a database (``needs``). Where it is, the app says: bundled with it, on a server that is there
already, or on a new one. On a server the app gets its own database and user through a module of its own
(``postgresql-database``, ``mysql-database``), which can be on another machine than the app.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol

import yaml
from jinja2 import TemplateError, nodes
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .. import yamlcache
from ..models import ID_RE, INSTANCE_RE, RESERVED_NAMES, App, AppNeeds, DatabaseChoice, DatabaseEngine, ModuleSelection
from ..vault import CHARSETS
from .imageversions import raise_tags, resolve_in
from .modules import (
    SECRET_REF,
    SEMVER_RE,
    VAULT_REF,
    Input,
    Module,
    base_id,
    check_inputs,
    input_warnings,
    lint,
    make_env,
    render_value,
    resolve_inputs,
)
from .servicechecks import check_label, lint_checks, normalize

SET_FILE = "set.yaml"
APP_SECRETS = "_app."  # scope of an app's secrets, and the place of its approvals: inputs/_app.<id>/<key>
FILE_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}\Z")
MAX_FILE = 256 * 1024
MAX_FILES = 50
KEY_RE = re.compile(r"^[a-z_][a-z0-9_]*\Z")
DB_PASSWORD = "database_password"  # the generated secret of an app with a database
DB_PORTS = {"postgresql": 5432, "mariadb": 3306, "mysql": 3306}
# The module that gives an app its own database and user on a server.
DB_MODULES = {"postgresql": "postgresql-database", "mariadb": "mysql-database", "mysql": "mysql-database"}


def helper_info(module_id: str) -> dict[str, Any]:
    """Proxer adds the modules above by itself, so nobody picks one. ``helper_for``: this is such a module, for these
    servers. ``helper``: the one that belongs to this server."""
    return {"helper_for": [server for server, mid in DB_MODULES.items() if mid == module_id],
            "helper": DB_MODULES.get(module_id)}

# A folder of the machine, or an NFS share of a NAS connection: nas:<connection>:<path on the NAS>
STORAGE_PATTERN = r"/[A-Za-z0-9._/-]*|nas:[a-z0-9][a-z0-9.-]*:/[A-Za-z0-9._/-]+"


class AppSetError(ValueError):
    """The set and the answers of an app do not give modules. The message says why."""


class Question(Input):
    """An input of a module, or ``storage``: a place for data on the machine or on a NAS."""
    type: Literal["string", "text", "bool", "int", "list", "secret", "choice", "storage"] = "string"  # type: ignore[assignment]


class DatabaseNeed(BaseModel):
    """The database of an application, and where it may be."""
    model_config = ConfigDict(extra="forbid")
    engine: list[DatabaseEngine] = Field(min_length=1)  # one, or a list; the first is what a new one becomes
    options: list[Literal["bundled", "existing", "new"]] = Field(min_length=1)
    default: Literal["bundled", "new"] | None = None
    # {engine: version}, or just the version when there is one engine
    min_version: dict[DatabaseEngine, str] = Field(default_factory=dict)
    max_version: dict[DatabaseEngine, str] = Field(default_factory=dict)  # 17 allows 17.x
    extensions: list[str] = Field(default_factory=list)  # PostgreSQL extensions the application uses

    @model_validator(mode="before")
    @classmethod
    def _short_forms(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if isinstance(out.get("engine"), str):
            out["engine"] = [out["engine"]]
        for key in ("min_version", "max_version"):
            v = out.get(key)
            if v in (None, ""):
                out.pop(key, None)
            elif not isinstance(v, dict):
                if not isinstance(out.get("engine"), list) or len(out["engine"]) != 1:
                    raise ValueError(f"{key}: with several engines say it for each, like {{postgresql: 14}}")
                out[key] = {out["engine"][0]: str(v)}
            else:
                out[key] = {k: str(x) for k, x in v.items()}
        return out

    @field_validator("min_version", "max_version")
    @classmethod
    def _versions(cls, v: dict[str, str]) -> dict[str, str]:
        if any(not re.match(r"^\d+(\.\d+){0,2}\Z", x) for x in v.values()):
            raise ValueError("a version like 14 or 10.5")
        return v

    @field_validator("extensions")
    @classmethod
    def _extensions(cls, v: list[str]) -> list[str]:
        if any(not re.match(r"^[a-z][a-z0-9_-]{0,62}\Z", x) for x in v):
            raise ValueError("extensions: names like pg_trgm")
        return v

    @model_validator(mode="after")
    def _check(self) -> DatabaseNeed:
        if self.default and self.default not in self.options:
            raise ValueError(f"default '{self.default}' is not one of the options")
        return self

    def choice(self) -> DatabaseChoice | None:
        """What an app gets that does not say."""
        first = self.default or next((o for o in self.options if o != "existing"), None)
        return DatabaseChoice(use=first) if first else None

    def misfit(self, engine: str, version: str, extensions: list[str] | None = None) -> str:
        """Why a server does not fit ("" when it does)."""
        if engine not in self.engine:
            return f"the app works with {' or '.join(self.engine)}"
        have = _version_of(version)
        low, high = self.min_version.get(engine, ""), self.max_version.get(engine, "")  # type: ignore[call-overload]
        if low and have < _version_of(low):
            return f"the app needs {engine} {low} or newer"
        if high and have[:len(top := _version_of(high))] > top:
            return f"the app works with {engine} up to {high}"
        if extensions is not None and (lack := [x for x in self.extensions if x not in extensions]):
            return f"the server does not have the extension {', '.join(lack)}"
        return ""


def _version_of(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", text)[:3])


class SetNeeds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    database: DatabaseNeed | None = None


class SetPublish(BaseModel):
    """What the application offers over HTTP, for its address (publish.py)."""
    model_config = ConfigDict(extra="forbid")
    port: int | str  # on the machine; a template with `values` when the port is a question
    scheme: Literal["http", "https"] = "http"
    websockets: bool = False
    max_upload_mb: int | None = Field(None, ge=0, le=1_000_000)  # largest upload through a proxy; 0 = no limit
    timeout_seconds: int | None = Field(None, ge=1, le=86400)  # how long a proxy waits for an answer


class SetSecret(BaseModel):
    """A secret Proxer generates for each app of the set, once; it is never asked for."""
    model_config = ConfigDict(extra="forbid")
    length: int = Field(32, ge=8, le=256)
    charset: str = "alnum"


class SetMachine(BaseModel):
    """What a new machine for this app should have."""
    model_config = ConfigDict(extra="forbid")
    cores: int = Field(2, ge=1, le=512)
    memory_mb: int = Field(2048, ge=128)
    root_gb: int = Field(20, ge=1)


class SetModule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    shared: bool = False  # belongs to the machine: added to it when it is missing, never changed or removed
    once: bool = False  # a module without `instances` (router): the app is the only one that can have it there
    # Whether the app has it: an expression over the answers, like `when` of a check. Off: the next app-install runs its
    # `remove` steps (see Derived.off).
    when: bool | str = True
    # Strings are templates with `app`, `values` and `secrets`. {template: <file>} is a file of the set rendered the
    # same way, {file: <file>} one as it is.
    inputs: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError(f"not a module id: {v!r}")
        return v


class AppSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str = Field(min_length=1, max_length=80)
    version: str
    min_proxer: str = ""
    description: str = Field("", max_length=500)
    notes: str = ""
    category: str = "Other"
    icon: str = ""
    homepage: str = ""
    machine: SetMachine | None = None
    ask: dict[str, Question] = Field(default_factory=dict)
    needs: SetNeeds = Field(default_factory=SetNeeds)
    publish: SetPublish | None = None
    secrets: dict[str, SetSecret] = Field(default_factory=dict)
    modules: list[SetModule] = Field(min_length=1)
    # What proves that the application answers, written like the service checks of a module; asked on the app's machine.
    checks: list[dict[str, Any]] = Field(default_factory=list, max_length=20)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not INSTANCE_RE.match(v) or v in RESERVED_NAMES:
            raise ValueError("id: up to 32 lowercase letters, digits and dashes")
        return v

    @field_validator("version", "min_proxer", mode="before")
    @classmethod
    def _version(cls, v: Any, info: Any) -> str:
        if info.field_name == "min_proxer" and v in (None, ""):
            return ""
        if not isinstance(v, str) or not SEMVER_RE.match(v.strip()):
            raise ValueError(f"{info.field_name} must be MAJOR.MINOR.PATCH like 1.2.0")
        return v.strip()

    @property
    def questions(self) -> Module:
        """The questions as the inputs of a module, so both are checked and filled in by the same code."""
        place = {"type": "string", "pattern": STORAGE_PATTERN}
        return Module(id=self.id, name=self.name, inputs={
            k: Input(**(q.model_dump() | (place if q.type == "storage" else {}))) for k, q in self.ask.items()})

    @property
    def secret_keys(self) -> list[str]:
        """The keys of an app's own secrets: generated and asked."""
        return [*self.secrets, *self.ask, *([DB_PASSWORD] if self.needs.database else [])]


class LoadedSet(BaseModel):
    """A set as it is on disk. ``spec`` is None when set.yaml does not load; ``errors`` says what is wrong."""
    id: str
    version: str
    path: str
    spec: AppSet | None = None
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)  # keys of a question that nothing reads


def secret_name(app_id: str, key: str) -> str:
    return f"inputs/{APP_SECRETS}{app_id}/{key}"


# --- reading and checking ------------------------------------------------------------------------------
def load_set(folder: Path) -> LoadedSet:
    """The set in ``sets/<id>/<version>/``. Never raises for what is written there."""
    out = LoadedSet(id=folder.parent.name, version=folder.name, path=str(folder))
    before = _content(folder)
    try:
        data = yamlcache.load((folder / SET_FILE).read_text())
        out.spec = AppSet(**(data if isinstance(data, dict) else {}))
    except ValidationError as e:
        out.errors = [f"{'.'.join(map(str, x['loc'])) or SET_FILE}: {x['msg'].removeprefix('Value error, ')}"
                      for x in e.errors()]
        return out
    except (yaml.YAMLError, TypeError, ValueError, OSError) as e:
        out.errors = [f"{SET_FILE}: {' '.join(str(e).split())[:300]}"]
        return out
    if (out.spec.id, out.spec.version) != (out.id, out.version):
        out.errors.append(f"{SET_FILE} says {out.spec.id} {out.spec.version}, but the folder is {out.id}/{out.version}")
    out.errors += _lint_once(out.spec, folder, before)
    out.warnings = input_warnings(data.get("ask"), "question", Question)
    return out


_linted: dict[bytes, list[str]] = {}


def _content(folder: Path) -> bytes | None:
    """A hash of all files of a set; None when it is not plain readable files, so nothing is kept for it."""
    h = hashlib.sha256(str(folder).encode())
    try:
        for p in sorted(folder.iterdir()):
            if p.is_symlink() or not p.is_file():
                return None
            data = p.read_bytes()
            h.update(f"\0{p.name}\0{len(data)}\0".encode("utf-8", "surrogateescape") + data)
    except OSError:
        return None
    return h.digest()


def _lint_once(aset: AppSet, folder: Path, before: bytes | None) -> list[str]:
    """``lint_set``, once per content of the folder: every page that shows machines or apps loads their sets.
    ``before``: the content before set.yaml was read. A save in between belongs to neither and is not kept."""
    if before is not None and (known := _linted.get(before)) is not None:
        return list(known)
    found = lint_set(aset, folder)
    if before is not None and _content(folder) == before:
        if len(_linted) >= 500:
            _linted.clear()
        _linted[before] = found
    return list(found)


def set_files(folder: Path) -> dict[str, str]:
    """The files of a set next to set.yaml, as text."""
    out = {}
    for p in sorted(folder.iterdir()) if folder.is_dir() else []:
        if p.is_file() and not p.is_symlink() and p.name != SET_FILE and FILE_NAME_RE.match(p.name):
            try:
                out[p.name] = p.read_text()
            except (OSError, UnicodeDecodeError):
                continue
    return out


def _file_of(value: Any) -> tuple[str, str] | None:
    """('template' | 'file', name) for an input that is a file of the set."""
    if isinstance(value, dict) and len(value) == 1:
        kind, name = next(iter(value.items()))
        if kind in ("template", "file"):
            return kind, str(name)
    return None


def _read(folder: Path, name: str) -> str:
    if not FILE_NAME_RE.match(name) or name == SET_FILE:
        raise AppSetError(f"'{name}' is not a file of the app (plain names only)")
    p = folder / name
    if p.is_symlink() or not p.is_file():
        raise AppSetError(f"the app has no file '{name}'")
    if p.stat().st_size > MAX_FILE:
        raise AppSetError(f"{name} is larger than {MAX_FILE // 1024} KiB")
    try:
        return p.read_text()
    except (OSError, UnicodeDecodeError):
        raise AppSetError(f"{name} is not a text file") from None


def _texts(aset: AppSet, folder: Path) -> tuple[list[tuple[str, str]], list[str]]:
    """Every template of the set with where it stands, and what is wrong with its file references."""
    out: list[tuple[str, str]] = []
    errors: list[str] = []

    def walk(v: Any, where: str) -> None:
        if isinstance(v, str):
            out.append((where, v))
        elif isinstance(v, list | dict):
            for x in v.values() if isinstance(v, dict) else v:
                walk(x, where)

    for m in aset.modules:
        for key, value in m.inputs.items():
            where = f"module '{m.id}', input '{key}'"
            if ref := _file_of(value):
                try:
                    text = _read(folder, ref[1])
                    if ref[0] == "template":
                        out.append((ref[1], text))
                except AppSetError as e:
                    errors.append(f"{where}: {e}")
            else:
                walk(value, where)
    return out, errors


def lint_set(aset: AppSet, folder: Path) -> list[str]:
    errors = [e for e in lint(aset.questions, folder)]
    for key, how in aset.secrets.items():
        if not KEY_RE.match(key):
            errors.append(f"secret '{key}': use lowercase letters, digits and _")
        if how.charset not in CHARSETS:
            errors.append(f"secret '{key}': charset must be one of {', '.join(CHARSETS)}")
        if key in aset.ask:
            errors.append(f"'{key}' is a question and a generated secret: pick two names")
    if aset.needs.database and DB_PASSWORD in [*aset.secrets, *aset.ask]:
        errors.append(f"'{DB_PASSWORD}' is the name of the secret `needs.database` generates: pick another one")
    ids = [m.id for m in aset.modules]
    errors += [f"module '{i}' is in the app more than once" for i in dict.fromkeys(ids) if ids.count(i) > 1]
    if all(m.shared for m in aset.modules):
        errors.append("modules: at least one has to belong to the app (not `shared`)")
    if all(m.shared or m.when is not True for m in aset.modules):
        errors.append("modules: at least one that belongs to the app has to be there always (without `when`)")
    texts, bad = _texts(aset, folder)
    errors += bad
    for m in aset.modules:
        if isinstance(m.when, str):
            texts.append((f"module '{m.id}', when", f"{{{{ {m.when} }}}}"))
            if _names_secret(aset, m.when):
                errors.append(f"module '{m.id}', when: what an app has cannot depend on a secret")
    if any("loop" in c or "command" in c for c in aset.checks):
        errors.append("checks: `loop` and `command` are for modules, an app asks with http, tcp or service")
    errors += lint_checks(aset.checks, set())
    if _names_secret(aset, str(aset.checks)):
        errors.append("checks: a check is stored and shown, so it works without secrets")
    for c in aset.checks:
        texts += [(f"check '{check_label(c)}'", f"{{{{ {v} }}}}" if k == "when" else v)
                  for k, v in c.items() if isinstance(v, str)]
    if aset.publish:
        texts.append(("publish.port", str(aset.publish.port)))
    env = make_env(None)
    known: dict[str, set[str]] = {"app": {"id", "name", "machine"}, "values": set(aset.ask),
                                  "secrets": set(aset.secrets), "needs": {k for k, v in aset.needs if v},
                                  "address": {"name", "host", "url"} if aset.publish else set()}
    for where, text in texts:
        if SECRET_REF in text or text.startswith(VAULT_REF):
            errors.append(f"{where}: an app cannot name a secret of the store. Generate one under `secrets` or ask "
                          "for it with a question of type secret")
        try:
            tree = env.parse(text)
        except TemplateError as e:
            errors.append(f"{where}: not a valid template ({e})")
            continue
        if any(n.name == "secret" for n in tree.find_all(nodes.Name) if n.ctx == "load"):
            errors.append(f"{where}: secret() works in modules only, an app uses secrets.<name>")
        for n in tree.find_all((nodes.Getattr, nodes.Getitem)):
            if not isinstance(n.node, nodes.Name) or n.node.name not in known:
                continue
            key = n.attr if isinstance(n, nodes.Getattr) else n.arg.value if isinstance(n.arg, nodes.Const) else None
            if key is not None and key not in known[n.node.name]:
                errors.append(f"{where}: there is no {n.node.name}.{key}")
    return errors


def _names_secret(aset: AppSet, text: str) -> bool:
    return bool(re.search(r"\bsecrets\b|needs\.database\.password", text)) or any(
        q.type == "secret" and re.search(rf"\bvalues\.{k}\b", text) for k, q in aset.ask.items())


# --- from an app to its modules ---------------------------------------------------------------------------
def answers(aset: AppSet, app: App) -> dict[str, Any]:
    """The app's answers with defaults and types applied. A secret answer is a reference to where it is stored."""
    given = {k: v for k, v in app.values.items() if k in aset.ask and aset.ask[k].type != "secret"}
    try:
        out = resolve_inputs(aset.questions, given, {})
    except (TypeError, ValueError) as e:
        raise AppSetError(f"answers: {e}") from None
    for key, spec in aset.ask.items():
        if spec.type != "secret":
            continue
        v = app.values.get(key)
        if isinstance(v, str) and v.startswith(VAULT_REF):
            out[key] = f"{SECRET_REF}{v[len(VAULT_REF):]}}}"
        elif isinstance(v, str) and v.startswith(SECRET_REF):
            out[key] = v
        else:
            out[key] = f"{SECRET_REF}{secret_name(app.id, key)}}}"
    return out


def check_answers(aset: AppSet, app: App, stored: set[str]) -> list[str]:
    """What is wrong with the answers. ``stored``: keys of the secret answers the store has already."""
    out = [f"the app has no question '{k}'" for k in app.values if k not in aset.ask]
    prefix = f"{aset.id}: "
    out += [e.removeprefix(prefix) for e in check_inputs(aset.questions, app.values)]
    out += [f"{s.label or k} is required" for k, s in aset.ask.items()
            if s.type == "secret" and s.required and app.values.get(k) in (None, "") and k not in stored]
    return out


class Site(Protocol):
    """What an app has to know about the workspace around it."""

    def address_of(self, machine: str) -> str | None:
        """Where a machine is reached."""

    def nas_address(self, connection: str) -> str | None:
        """The host of a NAS connection; None when there is no such connection."""


class Placed(NamedTuple):
    machine: str
    module: ModuleSelection


class Derived(NamedTuple):
    """The modules an app comes down to: its own, and the shared ones it needs on a machine."""
    own: list[Placed]
    shared: list[Placed]
    checks: list[dict[str, Any]] = []  # the set's own ones; they belong to its last module (see ``last``)
    off: list[Placed] = []  # own modules the answers switch off (``when``)

    def on(self, machine: str) -> list[ModuleSelection]:
        return [p.module for p in self.own if p.machine == machine]

    @property
    def modules(self) -> list[ModuleSelection]:
        return [p.module for p in self.own]

    @property
    def last(self) -> str:
        """The module that has the application running when it is done: the set's own last one that is on."""
        return self.own[-1].module.key


def _database(need: DatabaseNeed, app: App, site: Site | None) -> tuple[dict[str, Any], list[Placed], list[Placed]]:
    """(what the templates see as ``needs.database``, own modules, shared modules)."""
    c = app.needs.database or need.choice()
    if c is None:
        raise AppSetError("the app needs a database: say where it is (needs.database)")
    if c.use not in need.options:
        raise AppSetError(f"needs.database: this app offers {', '.join(need.options)}, not '{c.use}'")
    engine = c.engine or need.engine[0]
    if engine not in need.engine:
        raise AppSetError(f"needs.database: the app works with {' or '.join(need.engine)}, not {engine}")
    name = app.id.replace("-", "_")
    password = f"{SECRET_REF}{secret_name(app.id, DB_PASSWORD)}|generate,length=32,charset=alnum}}"
    seen = {"use": c.use, "engine": engine, "host": "database", "port": DB_PORTS[engine], "name": name, "user": name,
            "password": password}
    if c.use == "bundled":
        return seen, [], []
    machine = c.machine or app.machine
    host = site.address_of(machine) if site else machine
    if not host:
        raise AppSetError(f"needs.database: Proxer does not know the address of {machine} yet")
    # From the same machine the app comes with the address of a Docker network, which nobody knows before
    client = "local" if machine == app.machine else (site.address_of(app.machine) if site else app.machine)
    if not client:
        raise AppSetError(f"needs.database: Proxer does not know the address of {app.machine} yet, and only that "
                          "address may use the database")
    port = c.port or DB_PORTS[engine]
    inputs = {"name": app.id, "password": password, "client": client, "container": c.container, "port": port}
    if engine == "postgresql":
        inputs["extensions"] = list(need.extensions)
    if engine in need.min_version:
        inputs["min_version"] = need.min_version[engine]
    own = [Placed(machine, ModuleSelection(id=DB_MODULES[engine], instance=app.id, inputs=inputs))]
    shared = [Placed(machine, ModuleSelection(id=engine, inputs={"db_name": ""}))] if c.use == "new" else []
    return seen | {"host": host, "port": port}, own, shared


def _storage(aset: AppSet, app: App, values: dict[str, Any], site: Site | None) -> list[Placed]:
    """Turns the storage answers into folders of the machine (in ``values``); a share of a NAS gives a module that
    mounts it."""
    mounts = []
    for key, q in aset.ask.items():
        if q.type != "storage":
            continue
        v = str(values.get(key) or "")
        if v.startswith("nas:"):
            _, conn, path = v.split(":", 2)
            host = site.nas_address(conn) if site else conn
            if not host:
                raise AppSetError(f"{q.label or key}: there is no NAS connection '{conn}'")
            v = f"/mnt/{app.id}/{key}"
            mounts.append(f"{host}:{path} {v}")
        values[key] = v.rstrip("/") or f"/opt/stacks/{app.id}/{key}"
    if not mounts:
        return []
    return [Placed(app.machine, ModuleSelection(id="nfs", instance=app.id, inputs={"mounts": "\n".join(mounts)}))]


def port_of(aset: AppSet, values: dict[str, Any]) -> int:
    """The port of the machine the application answers on."""
    assert aset.publish is not None
    try:
        port = int(str(render_value(make_env(None), str(aset.publish.port), {"values": values})).strip())
    except (TemplateError, TypeError, ValueError, KeyError) as e:
        raise AppSetError(f"publish.port: {e}") from None
    if not 0 < port < 65536:
        raise AppSetError(f"publish.port: {port} is not a port")
    return port


def address_of(aset: AppSet, app: App, site: Site | None) -> dict[str, str]:
    """The address of an app (see _address); all empty for a set that publishes nothing."""
    if aset.publish is None:
        return {"name": "", "host": "", "url": ""}
    return _address(aset, app, answers(aset, app), site)


def _address(aset: AppSet, app: App, values: dict[str, Any], site: Site | None) -> dict[str, str]:
    """What the templates see as ``address``: the name (empty without one), the host and the URL people use."""
    a, publish = app.address, aset.publish
    assert publish is not None
    if a.name and a.proxy:
        return {"name": a.name, "host": a.name, "url": f"{'https' if a.certificate else 'http'}://{a.name}"}
    port = port_of(aset, values)
    host = a.name or (site.address_of(app.machine) if site else None) or app.machine
    shown = f"[{host}]" if ":" in host else host
    usual = {"http": 80, "https": 443}[publish.scheme]
    return {"name": a.name, "host": host, "url": f"{publish.scheme}://{shown}" + ("" if port == usual else f":{port}")}


def _holds(env: Any, when: bool | str, ctx: dict[str, Any]) -> bool:
    return when if isinstance(when, bool) else bool(env.compile_expression(when)(**ctx))


def is_on(aset: AppSet, app: App, m: SetModule) -> bool:
    """Whether the answers have this module, before all of them are known: in doubt they do, ``derive`` settles it."""
    try:
        return _holds(make_env(None), m.when, {"values": answers(aset, app), "app": {"id": app.id}})
    except (TemplateError, TypeError, ValueError, KeyError, ArithmeticError):
        return True


def derive(aset: AppSet, folder: Path, app: App, stored: set[str] | None = None, site: Site | None = None,
           every: bool = False) -> Derived:
    """The modules of an app with their inputs filled in. Secrets stay references. ``stored``: secret answers
    that have a value; an optional one without is empty. ``site``: for addresses (without it, names stand there).
    ``every``: with the modules the answers switch off."""
    values = answers(aset, app)
    if stored is not None:
        for k, s in aset.ask.items():
            if s.type == "secret" and app.values.get(k) in (None, "") and k not in stored:
                values[k] = ""
    ctx = {"app": {"id": app.id, "name": app.name or aset.name, "machine": app.machine}, "values": values,
           "secrets": {k: f"{SECRET_REF}{secret_name(app.id, k)}|generate,length={s.length},charset={s.charset}}}"
                       for k, s in aset.secrets.items()}, "needs": {}}
    if aset.publish:
        ctx["address"] = _address(aset, app, values, site)
    elif app.address.name:
        raise AppSetError("address: this app has none, it does not say what to publish")
    own, shared = _storage(aset, app, values, site), []
    if aset.needs.database:
        ctx["needs"]["database"], db_own, db_shared = _database(aset.needs.database, app, site)
        own, shared = own + db_own, shared + db_shared
    elif app.needs.database:
        raise AppSetError("needs.database: this app does not ask for a database")
    env, off = make_env(None), []
    for m in aset.modules:
        try:
            on = every or _holds(env, m.when, ctx)
        except (TemplateError, TypeError, ValueError, KeyError, ArithmeticError) as e:
            raise AppSetError(f"module '{m.id}', when: {e}") from None
        if m.shared and not on:
            continue  # it belongs to the machine: when it is there, it stays
        inputs = {}
        for key, value in m.inputs.items():
            try:
                ref = _file_of(value)
                if ref is None:
                    inputs[key] = render_value(env, value, ctx)
                elif ref[0] == "file":
                    inputs[key] = _read(folder, ref[1])
                else:
                    inputs[key] = env.from_string(_read(folder, ref[1])).render(**ctx)
            except TemplateError as e:
                raise AppSetError(f"module '{m.id}', input '{key}': {e}") from None
            except (TypeError, ValueError, KeyError, ArithmeticError) as e:
                raise AppSetError(f"module '{m.id}', input '{key}': {e}") from None
        inputs = raise_tags(inputs, app.images)
        if m.shared:
            shared.append(Placed(app.machine, ModuleSelection(id=m.id, inputs=inputs)))
        else:
            (own if on else off).append(Placed(app.machine, ModuleSelection(
                id=m.id, instance=None if m.once else app.id, inputs=inputs)))
    return Derived(own, shared, _checks(aset, env, ctx), off)


def _checks(aset: AppSet, env: Any, ctx: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for raw in aset.checks:
        try:
            if not _holds(env, raw.get("when", True), ctx):
                continue
            check = render_value(env, {k: v for k, v in raw.items() if k != "when"}, ctx)
            normalize(check)
        except (TemplateError, TypeError, ValueError, KeyError) as e:
            raise AppSetError(f"check '{check_label(raw)}': {e}") from None
        out.append(check)
    return out


class _Nowhere:
    """The workspace around an example: addresses from the range for documentation."""

    def address_of(self, machine: str) -> str | None:
        return "192.0.2.20" if machine == "database" else "192.0.2.10"

    def nas_address(self, connection: str) -> str | None:
        return "192.0.2.30"


def example(aset: AppSet, folder: Path, use: str | None = None) -> Derived:
    """What an app of the set comes down to with the default answers, to show or check a set that has no app
    yet, with every module it can have. ``use``: another place for the database than the default one."""
    values: dict[str, Any] = {}
    for key, q in aset.ask.items():
        if q.required and q.type != "secret" and q.default in (None, "", []):
            values[key] = q.options[0] if q.options else {"int": q.min or 1, "list": ["example"]}.get(q.type, "example")
    needs = AppNeeds()
    if need := aset.needs.database:
        choice = need.choice()
        use = use or (choice.use if choice else "existing")
        needs.database = DatabaseChoice(use="existing", machine="database", engine=need.engine[0],
                                        port=DB_PORTS[need.engine[0]]) if use == "existing" else DatabaseChoice(use=use)
    return derive(aset, folder, App(id=aset.id, set=aset.id, version=aset.version, machine="machine", values=values,
                                    needs=needs), set(), _Nowhere(), every=True)


# --- what a compose file starts --------------------------------------------------------------------------
# Folders of the machine that give a container control over it when they are mounted.
SYSTEM_PATHS = ("/", "/etc", "/root", "/boot", "/dev", "/proc", "/sys", "/usr", "/bin", "/lib", "/sbin", "/var",
                "/var/lib", "/var/lib/docker", "/home", "/run", "/var/run")
SAFE_CAPS = {"NET_BIND_SERVICE", "CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER", "KILL"}


def _mounts(service: dict) -> list[str]:
    out = []
    for v in service.get("volumes") or []:
        src = v.get("source") if isinstance(v, dict) else str(v).split(":", 1)[0] if ":" in str(v) else None
        if src and str(src).startswith("/"):
            out.append("/" + str(src).strip("/"))
    return out


def compose_services(selections: list[ModuleSelection]) -> list[dict[str, Any]]:
    """What the compose files among these inputs start: [{module, service, image, ports, risks}]. ``risks`` names
    what gives a container more than its own files, and an image version that can change by itself."""
    out = []
    for sel in selections:
        for value in sel.inputs.values():
            if not isinstance(value, str) or "services:" not in value:
                continue
            try:
                data = yamlcache.parse(value)
            except yaml.YAMLError:
                continue
            services = data.get("services") if isinstance(data, dict) else None
            for name, s in services.items() if isinstance(services, dict) else []:
                if not isinstance(s, dict):
                    continue
                image = resolve_in(str(s.get("image") or ""), sel.inputs)
                risks = []
                if s.get("privileged") is True:
                    risks.append("runs with full rights on the machine (privileged)")
                risks += [f"shares the machine's {k.split('_')[0]} ({k}: host)"
                          for k in ("network_mode", "pid", "ipc", "userns_mode") if s.get(k) == "host"]
                caps = {str(c).upper().removeprefix("CAP_") for c in s.get("cap_add") or []}
                if caps - SAFE_CAPS:
                    risks.append(f"extra rights: {', '.join(sorted(caps - SAFE_CAPS))}")
                for src in dict.fromkeys(_mounts(s)):
                    if src.endswith("docker.sock"):
                        risks.append("controls Docker itself (docker.sock), and with it the machine")
                    elif src in SYSTEM_PATHS:
                        risks.append(f"reaches {src} of the machine")
                tag = image.partition("@")[0].rsplit("/", 1)[-1].partition(":")[2]
                if image and "@sha256:" not in image and tag in ("", "latest"):
                    risks.append("no fixed image version")
                out.append({"module": sel.key, "service": str(name), "image": image,
                            "ports": [str(p.get("published", p.get("target"))) if isinstance(p, dict) else str(p)
                                      for p in s.get("ports") or []], "risks": risks})
    return out


def with_requires(ids: list[str], have: list[str], mods: dict[str, Module]) -> set[str]:
    """Those of ``have`` (selection keys) that ``ids`` need: themselves and, step by step, what they require."""
    want, queue = set(ids), [r for i in ids if i in mods for r in mods[i].requires]
    while queue:
        base = queue.pop()
        for key in have:
            if base_id(key) == base and key not in want:
                want.add(key)
                queue += mods[key].requires if key in mods else []
    return want
