"""Modules: lightweight, role-like units of guest configuration.

A module is a folder with ``module.yaml`` and optional ``templates/`` and ``files/``::

    id: nginx
    name: Nginx
    inputs:
      server_name: {type: string, default: "_"}
    steps:
      - name: Install nginx
        package: {name: nginx}
      - template: {src: site.conf.j2, dest: /etc/nginx/sites-available/default}
        notify: reload
    handlers:
      reload: {service: {name: nginx, state: reloaded}}

Built-in modules ship in ``proxer/modules``; a folder with the same id in the workspace's
``modules/`` replaces it. See docs/modules.md for the full reference.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateError, UndefinedError
from pydantic import BaseModel, Field, ValidationError

from . import Reporter
from .ssh import Connection
from .steps import COMMON_KEYS, STEP_TYPES, Step, StepError, q

BUILTIN_DIR = Path(__file__).resolve().parent.parent / "modules"

InputType = Literal["string", "text", "bool", "int", "list", "secret", "choice"]


class Input(BaseModel):
    type: InputType = "string"
    label: str = ""
    help: str = ""
    default: Any = None
    options: list[str] = Field(default_factory=list)  # for type: choice
    required: bool = False


class Module(BaseModel):
    id: str
    name: str
    description: str = ""
    category: str = "Other"
    version: int = 1
    os: list[str] = Field(default_factory=lambda: ["ubuntu", "debian"])
    requires: list[str] = Field(default_factory=list)
    order: int = 50  # lower runs first, after `requires`
    inputs: dict[str, Input] = Field(default_factory=dict)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    handlers: dict[str, dict[str, Any]] = Field(default_factory=dict)
    source: str = "builtin"  # builtin | workspace
    path: str = ""
    errors: list[str] = Field(default_factory=list)

    @property
    def role(self) -> str:
        return self.id.replace("-", "_")

    def secret_key(self, key: str) -> str:
        """Key under which a secret input is stored in .proxer/secrets.yml (compatible with 0.1)."""
        return f"{self.role}_{key}"

    def public(self) -> dict:
        d = self.model_dump(exclude={"steps", "handlers", "path"})
        d["steps"] = [describe_step(s) for s in self.steps]
        return d


def describe_step(raw: dict) -> str:
    kind = step_kind(raw)
    if raw.get("name"):
        return str(raw["name"])
    body = raw.get(kind) or {}
    main = next((body.get(k) for k in ("name", "dest", "path", "cmd", "url") if body.get(k)), "")
    return f"{kind} {main}".strip()


def step_kind(raw: dict) -> str:
    kinds = [k for k in raw if k in STEP_TYPES]
    return kinds[0] if len(kinds) == 1 else ""


def lint(mod: Module, folder: Path) -> list[str]:
    errors = []
    for i, raw in enumerate([*mod.steps, *mod.handlers.values()]):
        label = f"step {i + 1}" if i < len(mod.steps) else f"handler '{list(mod.handlers)[i - len(mod.steps)]}'"
        if not isinstance(raw, dict):
            errors.append(f"{label}: must be a mapping")
            continue
        kinds = [k for k in raw if k in STEP_TYPES]
        unknown = [k for k in raw if k not in STEP_TYPES and k not in COMMON_KEYS]
        if len(kinds) != 1:
            errors.append(f"{label}: needs exactly one step type ({', '.join(sorted(STEP_TYPES))})"
                          + (f", found {', '.join(kinds)}" if kinds else ""))
            continue
        if unknown:
            errors.append(f"{label}: unknown keys {', '.join(unknown)}")
        body = raw[kinds[0]]
        if not isinstance(body, dict):
            errors.append(f"{label}: '{kinds[0]}' needs a mapping of parameters")
            continue
        for req in STEP_TYPES[kinds[0]].required:
            if req not in body and not (kinds[0] == "file" and req == "dest" and "path" in body):
                errors.append(f"{label}: {kinds[0]} needs '{req}'")
        if kinds[0] == "template" and body.get("src") and not (folder / "templates" / str(body["src"])).exists():
            errors.append(f"{label}: template {body['src']} not found in templates/")
        n = raw.get("notify")
        for h in ([n] if isinstance(n, str) else n or []):
            if h not in mod.handlers:
                errors.append(f"{label}: notifies unknown handler '{h}'")
    return errors


def load_module(folder: Path, source: str) -> Module:
    meta = folder / "module.yaml"
    try:
        data = yaml.safe_load(meta.read_text()) or {}
        data.setdefault("id", folder.name)
        data.setdefault("name", folder.name)
        mod = Module(**data, source=source, path=str(folder))
    except (yaml.YAMLError, ValidationError, TypeError, OSError) as e:
        return Module(id=folder.name, name=folder.name, source=source, path=str(folder), errors=[str(e)])
    if mod.id != folder.name:
        mod.errors.append(f"id '{mod.id}' must match the folder name '{folder.name}'")
    mod.errors.extend(lint(mod, folder))
    return mod


def load_modules(workspace_dir: Path | None = None) -> dict[str, Module]:
    mods: dict[str, Module] = {}
    for base, source in ((BUILTIN_DIR, "builtin"), (workspace_dir, "workspace")):
        if base and base.is_dir():
            for d in sorted(base.iterdir()):
                if d.is_dir() and (d / "module.yaml").exists():
                    mods[d.name] = load_module(d, source)
    return mods


def order_modules(ids: list[str], mods: dict[str, Module]) -> tuple[list[str], list[str]]:
    """Run order: `requires` first, then `order`, then the order on the VM. Returns (order, warnings)."""
    warnings: list[str] = []
    chosen = [i for i in ids if i in mods]
    for i in ids:
        if i not in mods:
            warnings.append(f"module '{i}' does not exist")
    for i in chosen:
        for r in mods[i].requires:
            if r not in chosen:
                warnings.append(f"'{i}' expects '{r}' on the same VM")
    pos = {m: n for n, m in enumerate(chosen)}
    out: list[str] = []
    visiting: set[str] = set()

    def visit(m: str) -> None:
        if m in out or m not in pos:
            return
        if m in visiting:
            warnings.append(f"dependency cycle at '{m}'")
            return
        visiting.add(m)
        for r in sorted(mods[m].requires, key=lambda x: (mods[x].order if x in mods else 0, pos.get(x, 0))):
            visit(r)
        visiting.discard(m)
        out.append(m)

    for m in sorted(chosen, key=lambda x: (mods[x].order, pos[x])):
        visit(m)
    return out, warnings


def resolve_inputs(mod: Module, given: dict[str, Any], secrets: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, spec in mod.inputs.items():
        if spec.type == "secret":
            v = secrets.get(mod.secret_key(key), given.get(key, spec.default))
        else:
            v = given.get(key, spec.default)
        if v is None:
            v = {"bool": False, "int": 0, "list": []}.get(spec.type, "")
        if spec.type == "bool" and isinstance(v, str):
            v = v.lower() in ("1", "true", "yes", "on")
        elif spec.type == "int" and v != "":
            v = int(v)
        elif spec.type == "list" and isinstance(v, str):
            v = [x.strip() for x in v.replace("\n", ",").split(",") if x.strip()]
        out[key] = v
    return out


# --- rendering -------------------------------------------------------------------------------
def _sql(v: Any) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def make_env(folder: Path | None) -> Environment:
    env = Environment(loader=FileSystemLoader(str(folder / "templates")) if folder else None,
                      undefined=StrictUndefined, keep_trailing_newline=True, autoescape=False)
    env.filters.update(quote=q, sql=_sql, to_json=json.dumps,
                       to_yaml=lambda v: yaml.safe_dump(v, sort_keys=False).rstrip("\n"))
    return env


def render_value(env: Environment, value: Any, ctx: dict) -> Any:
    if isinstance(value, str):
        if "{{" not in value and "{%" not in value:
            return value
        # A value that is exactly one expression keeps its type (lists, bools).
        s = value.strip()
        if s.startswith("{{") and s.endswith("}}") and s.count("{{") == 1:
            return env.compile_expression(s[2:-2].strip(), undefined_to_none=False)(**ctx)
        return env.from_string(value).render(**ctx)
    if isinstance(value, list):
        return [render_value(env, v, ctx) for v in value]
    if isinstance(value, dict):
        return {k: render_value(env, v, ctx) for k, v in value.items()}
    return value


def build_step(raw: dict, env: Environment, ctx: dict, folder: Path) -> Step:
    kind = step_kind(raw)
    params = render_value(env, dict(raw[kind]), ctx)
    if kind == "template":
        params["content"] = env.get_template(str(params["src"])).render(**ctx)
    elif kind == "file" and params.get("src") and "content" not in params:
        params["content"] = (folder / "files" / str(params["src"])).read_bytes()
    if kind == "file" and "dest" not in params and "path" in params:
        params["dest"] = params["path"]
    return STEP_TYPES[kind](params)


# --- facts -------------------------------------------------------------------------------------
FACTS_SCRIPT = r'''
if command -v cloud-init >/dev/null 2>&1; then timeout 900 cloud-init status --wait >/dev/null 2>&1 || true; fi
. /etc/os-release
printf '%s\n' "${ID:-}" "${VERSION_ID:-}" "${VERSION_CODENAME:-}" \
  "$(dpkg --print-architecture 2>/dev/null || uname -m)" "$(hostname)" "$(nproc)" \
  "$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)"
'''


def gather_facts(conn: Connection) -> dict[str, Any]:
    r = conn.run(FACTS_SCRIPT, timeout=960)
    if not r.ok:
        raise StepError(f"cannot reach {conn.host}: {(r.err or r.out).strip()[-300:]}")
    keys = ["os_id", "os_version", "codename", "arch", "hostname", "cpus", "memory_mb"]
    vals = (r.out.strip().splitlines() + [""] * len(keys))[:len(keys)]
    facts: dict[str, Any] = dict(zip(keys, vals, strict=True))
    for k in ("cpus", "memory_mb"):
        facts[k] = int(facts[k]) if str(facts[k]).isdigit() else 0
    return facts


# --- runner ----------------------------------------------------------------------------------
@dataclass
class StepResult:
    module: str
    step: str
    status: str  # ok | changed | drift | failed | skipped
    detail: str = ""

    def to_dict(self) -> dict:
        return {"module": self.module, "step": self.step, "status": self.status, "detail": self.detail}


@dataclass
class RunResult:
    vm: str
    facts: dict = field(default_factory=dict)
    results: list[StepResult] = field(default_factory=list)
    error: str = ""

    @property
    def failed(self) -> bool:
        return bool(self.error) or any(r.status == "failed" for r in self.results)

    def counts(self) -> dict[str, int]:
        c: dict[str, int] = {}
        for r in self.results:
            c[r.status] = c.get(r.status, 0) + 1
        return c


def run_modules(conn: Connection, vm: dict, selections: list[tuple[str, dict]], mods: dict[str, Module],
                secrets: dict[str, Any], report: Reporter, check_only: bool = False) -> RunResult:
    """Apply (or with ``check_only`` just check) the modules on one guest."""
    name = vm.get("name", conn.host)
    res = RunResult(vm=name)
    given = dict(selections)
    order, warnings = order_modules([s[0] for s in selections], mods)
    for w in warnings:
        report.log(f"! {name}: {w}")
    try:
        res.facts = gather_facts(conn)
    except StepError as e:
        res.error = str(e)
        report.log(f"✘ {name}: {e}")
        report.event("host", vm=name, status="unreachable", error=str(e))
        return res
    f = res.facts
    report.log(f"… {name}: {f['os_id']} {f['os_version']} ({f['arch']}), {len(order)} module(s)"
               + (" [check only]" if check_only else ""))
    for mid in order:
        mod = mods[mid]
        if mod.errors:
            res.results.append(StepResult(mid, "module", "failed", "; ".join(mod.errors)))
            report.log(f"✘ {name} · {mid}: invalid module: {'; '.join(mod.errors)}")
            continue
        if mod.os and f["os_id"] not in mod.os:
            res.results.append(StepResult(mid, "module", "skipped", f"not for {f['os_id']}"))
            report.log(f"! {name} · {mid}: skipped, supports {', '.join(mod.os)} only")
            continue
        _run_module(conn, vm, mod, resolve_inputs(mod, given.get(mid, {}), secrets), f, res, report, check_only)
    return res


def _run_module(conn: Connection, vm: dict, mod: Module, inputs: dict, facts: dict, res: RunResult,
                report: Reporter, check_only: bool) -> None:
    folder = Path(mod.path)
    env = make_env(folder)
    ctx: dict[str, Any] = {"inputs": inputs, "vm": vm, "facts": facts, "registered": {}}
    notified: list[str] = []
    name = vm.get("name", conn.host)

    def one(raw: dict, label: str, item: Any = None) -> bool:
        local = {**ctx, "item": item}
        try:
            if "when" in raw:
                cond = raw["when"]
                ok = cond if isinstance(cond, bool) else env.compile_expression(str(cond))(**local)
                if not ok:
                    return True
            step = build_step(raw, env, local, folder)
        except (TemplateError, UndefinedError, KeyError, OSError, TypeError, ValueError) as e:
            _record(res, report, name, mod.id, label, "failed", f"cannot render: {e}")
            return False
        try:
            diff = step.check(conn)
            if diff is None:
                _record(res, report, name, mod.id, label, "ok")
                return True
            if check_only:
                if not step.unguarded:
                    _record(res, report, name, mod.id, label, "drift", diff)
                return True
            detail = step.fix(conn)
            _record(res, report, name, mod.id, label, "changed", detail if diff == "runs every time" else
                    f"{diff.splitlines()[0]} → {detail}")
            n = raw.get("notify")
            for h in ([n] if isinstance(n, str) else n or []):
                if h not in notified:
                    notified.append(h)
            if raw.get("register"):
                ctx["registered"][raw["register"]] = True
            return True
        except StepError as e:
            _record(res, report, name, mod.id, label, "failed", str(e))
            return False

    for raw in mod.steps:
        label = describe_step(raw)
        loop = raw.get("loop")
        if loop is not None:
            items = render_value(env, loop, ctx) if isinstance(loop, str) else loop
            ok = all(one(raw, f"{label} ({it})", it) for it in (items or []))
        else:
            ok = one(raw, label)
        if not ok:
            report.log(f"✘ {name} · {mod.id}: stopped after a failed step")
            return
    for h in notified:
        one(mod.handlers[h], f"handler {h}")


def _record(res: RunResult, report: Reporter, vm: str, module: str, step: str, status: str, detail: str = "") -> None:
    res.results.append(StepResult(module, step, status, detail))
    mark = {"ok": "✔", "changed": "↻", "drift": "≠", "failed": "✘", "skipped": "-"}[status]
    if status != "ok":
        first = detail.splitlines()[0] if detail else ""
        report.log(f"{mark} {vm} · {module} · {step}" + (f": {first}" if first else ""))
    report.event("task", vm=vm, module=module, step=step, status=status, detail=detail)


def plan_lines(mod: Module, inputs: dict, vm: dict) -> list[str]:
    """Steps as they would run, for the preview in the VM editor (no guest needed)."""
    env = make_env(Path(mod.path))
    facts = {"os_id": "ubuntu", "os_version": "24.04", "codename": "noble", "arch": "amd64",
             "hostname": vm.get("name", ""), "cpus": 0, "memory_mb": 0}
    ctx = {"inputs": inputs, "vm": vm, "facts": facts, "registered": {}, "item": None}
    out = []
    for raw in mod.steps:
        label = describe_step(raw)
        try:
            if "when" in raw and not (raw["when"] if isinstance(raw["when"], bool)
                                      else env.compile_expression(str(raw["when"]))(**ctx)):
                out.append(f"  - {label}  (skipped: when)")
                continue
        except (TemplateError, UndefinedError):
            pass
        out.append(f"  - {label}")
    return out
