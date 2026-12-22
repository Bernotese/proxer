"""App sets: what turns modules into a finished application (docs/app-sets.md).

A set is a folder ``sets/<id>/<version>/`` with ``set.yaml`` and the files of the application, usually a compose file.
It asks a few questions (``ask``), names the secrets to generate (``secrets``) and says which modules set the
application up with which inputs. It holds no commands: those are in modules only.

An app (``apps/<id>.yaml``, models.App) is one installation of a set on a machine: the set, its version, the machine
and the answers. Its modules are worked out from both on every read (``derive``) and written nowhere, the way
the baseline is. Each belongs to the app alone and runs as the copy ``<module>@<app id>`` (``once``: under its id).
A module marked ``shared`` (docker) belongs to the machine: installing the app adds it to the machine's own list
when it is not there, and nothing of the app changes or removes it later.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from jinja2 import TemplateError, nodes
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..models import ID_RE, INSTANCE_RE, RESERVED_NAMES, App, ModuleSelection
from .modules import (
    SECRET_REF,
    SEMVER_RE,
    VAULT_REF,
    Input,
    Module,
    base_id,
    check_inputs,
    lint,
    make_env,
    render_value,
    resolve_inputs,
)

SET_FILE = "set.yaml"
APP_SECRETS = "_app."  # scope of an app's secrets, and the place of its approvals: inputs/_app.<id>/<key>
FILE_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$")
MAX_FILE = 256 * 1024
MAX_FILES = 50
KEY_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


class AppSetError(ValueError):
    """The set and the answers of an app do not give modules. The message says why."""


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
    ask: dict[str, Input] = Field(default_factory=dict)
    secrets: dict[str, SetSecret] = Field(default_factory=dict)
    modules: list[SetModule] = Field(min_length=1)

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
        return Module(id=self.id, name=self.name, inputs=self.ask)


class LoadedSet(BaseModel):
    """A set as it is on disk. ``spec`` is None when set.yaml does not load; ``errors`` says what is wrong."""
    id: str
    version: str
    path: str
    spec: AppSet | None = None
    errors: list[str] = Field(default_factory=list)


def secret_name(app_id: str, key: str) -> str:
    return f"inputs/{APP_SECRETS}{app_id}/{key}"


# --- reading and checking ------------------------------------------------------------------------------
def load_set(folder: Path) -> LoadedSet:
    """The set in ``sets/<id>/<version>/``. Never raises for what is written there."""
    out = LoadedSet(id=folder.parent.name, version=folder.name, path=str(folder))
    try:
        data = yaml.safe_load((folder / SET_FILE).read_text())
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
    out.errors += lint_set(out.spec, folder)
    return out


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
        raise AppSetError(f"'{name}' is not a file of the set (plain names only)")
    p = folder / name
    if p.is_symlink() or not p.is_file():
        raise AppSetError(f"the set has no file '{name}'")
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
    for key in aset.secrets:
        if not KEY_RE.match(key):
            errors.append(f"secret '{key}': use lowercase letters, digits and _")
        if key in aset.ask:
            errors.append(f"'{key}' is a question and a generated secret: pick two names")
    ids = [m.id for m in aset.modules]
    errors += [f"module '{i}' is in the set more than once" for i in dict.fromkeys(ids) if ids.count(i) > 1]
    if all(m.shared for m in aset.modules):
        errors.append("modules: at least one has to belong to the app (not `shared`)")
    texts, bad = _texts(aset, folder)
    errors += bad
    env = make_env(None)
    known: dict[str, set[str]] = {"app": {"id", "name", "machine"}, "values": set(aset.ask),
                                  "secrets": set(aset.secrets)}
    for where, text in texts:
        if SECRET_REF in text or text.startswith(VAULT_REF):
            errors.append(f"{where}: a set cannot name a secret of the store. Generate one under `secrets` or ask "
                          "for it with a question of type secret")
        try:
            tree = env.parse(text)
        except TemplateError as e:
            errors.append(f"{where}: not a valid template ({e})")
            continue
        if any(n.name == "secret" for n in tree.find_all(nodes.Name) if n.ctx == "load"):
            errors.append(f"{where}: secret() works in modules only, a set uses secrets.<name>")
        for n in tree.find_all((nodes.Getattr, nodes.Getitem)):
            if not isinstance(n.node, nodes.Name) or n.node.name not in known:
                continue
            key = n.attr if isinstance(n, nodes.Getattr) else n.arg.value if isinstance(n.arg, nodes.Const) else None
            if key is not None and key not in known[n.node.name]:
                errors.append(f"{where}: there is no {n.node.name}.{key}")
    return errors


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
    out = [f"the set has no question '{k}'" for k in app.values if k not in aset.ask]
    prefix = f"{aset.id}: "
    out += [e.removeprefix(prefix) for e in check_inputs(aset.questions, app.values)]
    out += [f"{s.label or k} is required" for k, s in aset.ask.items()
            if s.type == "secret" and s.required and app.values.get(k) in (None, "") and k not in stored]
    return out


def derive(aset: AppSet, folder: Path, app: App, stored: set[str] | None = None
           ) -> tuple[list[ModuleSelection], list[ModuleSelection]]:
    """(the app's own modules, the shared ones it needs on the machine), with their inputs filled in. Secrets
    stay references. ``stored``: secret answers that have a value; an optional one without is empty."""
    values = answers(aset, app)
    if stored is not None:
        for k, s in aset.ask.items():
            if s.type == "secret" and app.values.get(k) in (None, "") and k not in stored:
                values[k] = ""
    ctx = {"app": {"id": app.id, "name": app.name or aset.name, "machine": app.machine}, "values": values,
           "secrets": {k: f"{SECRET_REF}{secret_name(app.id, k)}|generate,length={s.length},charset={s.charset}}}"
                       for k, s in aset.secrets.items()}}
    env = make_env(None)
    own, shared = [], []
    for m in aset.modules:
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
        if m.shared:
            shared.append(ModuleSelection(id=m.id, inputs=inputs))
        else:
            own.append(ModuleSelection(id=m.id, instance=None if m.once else app.id, inputs=inputs))
    return own, shared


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
                data = yaml.safe_load(value)
            except yaml.YAMLError:
                continue
            services = data.get("services") if isinstance(data, dict) else None
            for name, s in services.items() if isinstance(services, dict) else []:
                if not isinstance(s, dict):
                    continue
                image = str(s.get("image") or "")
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
