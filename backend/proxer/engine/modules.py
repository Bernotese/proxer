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

Modules live in the workspace (``modules/<id>/``), installed from a hub or written there. See
docs/modules.md for the full reference.
"""
from __future__ import annotations

import copy
import difflib
import functools
import hashlib
import ipaddress
import json
import logging
import re
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any, Literal

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateError, UndefinedError
from jinja2.sandbox import ImmutableSandboxedEnvironment, SecurityError
from pydantic import BaseModel, Field, PrivateAttr, ValidationError, field_validator

from .. import yamlcache
from ..models import Host
from . import Reporter, cancelled
from .bundle import Bundle
from .servicechecks import CheckError, ask_all, check_label, lint_checks, normalize
from .ssh import Connection, Result
from .steps import COMMON_KEYS, STEP_SCHEMA, STEP_TYPES, Step, StepError, q

log = logging.getLogger(__name__)

COPY_SEP = "@"  # compose-app@paperless: the copy "paperless" of the module compose-app on a machine
MIN_MASKED = 4  # shortest value that is looked for in logs, reports and documentation: a shorter one is everywhere
MIN_SECRET = 6  # shortest secret input value (shorter ones could not be masked in logs)
VAULT_REF = "vault:"  # a secret input given as vault:<name> takes its value from that vault entry
VAULT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}$")
MAX_PATTERN = 300
# A quantified group whose body has an unbounded quantifier or an alternation: (a+)+, (a*)*, (a|aa)+, (.+){2,}
NESTED_QUANTIFIER_RE = re.compile(r"\((?:[^()\\]|\\.)*(?:[+*|]|\{\d*,\})(?:[^()\\]|\\.)*\)(?:[+*]|\{\d*,\})")
MAX_MATCH_CHARS = 4000  # longer values never match a pattern
MATCH_TIMEOUT = 2.0
# Answers of the child process: starting one takes longer than everything else a page asks for. A value can be a secret,
# so only its hash is kept. One that took too long is asked again: the machine may have been busy.
_slow_matches: dict[tuple[str, bytes], bool] = {}


def base_id(key: str) -> str:
    """The module a selection key names: ``compose-app@paperless`` -> ``compose-app``."""
    return str(key).partition(COPY_SEP)[0]


def pattern_matches(pattern: str, text: str) -> bool:
    """``re.fullmatch`` that cannot hang the service. Python's re has no timeout and holds the GIL, so a
    pattern that backtracks exponentially, like ``(a+)+$``, would freeze every thread on one value
    (ReDoS). Patterns with a repeated group that itself repeats or alternates are therefore matched in
    a child process with a time limit; too slow counts as no match."""
    if len(text) > MAX_MATCH_CHARS:
        return False
    if not NESTED_QUANTIFIER_RE.search(pattern):
        return re.fullmatch(pattern, text) is not None
    import subprocess
    import sys

    key = (pattern, hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest())
    if (known := _slow_matches.get(key)) is not None:
        return known
    script = "import re,sys; p,t=sys.stdin.read().split('\\0',1); sys.exit(0 if re.fullmatch(p,t) else 1)"
    try:
        code = subprocess.run([sys.executable, "-I", "-c", script], input=f"{pattern}\0{text}", text=True,
                            capture_output=True, timeout=MATCH_TIMEOUT).returncode
    except (subprocess.TimeoutExpired, OSError, ValueError):
        log.warning("pattern %r took longer than %.0f s on a value of %d characters: counted as no match",
                    pattern[:80], MATCH_TIMEOUT, len(text))
        return False
    if code not in (0, 1):  # killed: no answer about the value, so the next call asks again
        return False
    if len(_slow_matches) >= 2000:
        _slow_matches.clear()
    _slow_matches[key] = code == 0
    return code == 0


# ${secret:NAME}, ${secret:NAME#field}, ${secret:NAME|generate,length=24,charset=symbols,env=apps}: in any
# input value (and so in job params, container environments, ...). Resolved when a job runs; with
# ``generate`` a missing entry is created first (password, token or ssh-key).
SECRET_REF = "${secret:"
SECRET_REF_RE = re.compile(r"\$\{secret:([^}#|\s]*)(?:#([^}|\s]*))?(?:\|([^}]*))?\}")
REF_OPTIONS = {"generate", "length", "charset", "kind", "env", "description"}

SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


def version_tuple(v: Any) -> tuple[int, int, int]:
    """A module or Proxer version as a tuple to compare: ``1.4.2`` -> (1, 4, 2); the whole number older
    modules carry counts as its major version (``3`` -> (3, 0, 0)); anything else is (0, 0, 0)."""
    if isinstance(v, int) and not isinstance(v, bool):
        return (v, 0, 0)
    m = SEMVER_RE.match(str(v).strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else (0, 0, 0)


def version_text(v: Any) -> str:
    return ".".join(map(str, version_tuple(v)))


InputType = Literal["string", "text", "bool", "int", "list", "secret", "choice"]


class Input(BaseModel):
    type: InputType = "string"
    label: str = ""
    help: str = ""
    default: Any = None
    options: list[str] = Field(default_factory=list)  # for type: choice
    required: bool = False
    placeholder: str = ""
    min: float | None = None  # int: lowest value; string/text: shortest length
    max: float | None = None  # int: highest value; string/text: longest length
    # string/list: every value must match this regular expression (full match);
    # text: every line that is not empty or a # comment must match
    pattern: str = ""


class Port(BaseModel):
    """A port the module opens on the guest. Informational: shown in the UI and the docs."""
    port: int = Field(ge=1, le=65535)
    proto: Literal["tcp", "udp"] = "tcp"
    label: str = ""


class Module(BaseModel):
    id: str
    name: str
    description: str = ""
    notes: str = ""  # longer explanation shown on the module page (plain text, blank lines = paragraphs)
    category: str = "Other"
    icon: str = ""  # one of the UI's icon names (box, globe, database, ...); empty = by category
    homepage: str = ""
    # MAJOR.MINOR.PATCH (what the hub uses); a whole number, as modules had up to 0.12, is still read
    version: int | str = 1
    min_proxer: str = ""  # oldest Proxer version this module works with (MAJOR.MINOR.PATCH); empty = any
    os: list[str] = Field(default_factory=lambda: ["ubuntu", "debian"])
    requires: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)  # must not be on the same VM
    order: int = 50  # lower runs first, after `requires`
    ports: list[Port] = Field(default_factory=list)
    inputs: dict[str, Input] = Field(default_factory=dict)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    handlers: dict[str, dict[str, Any]] = Field(default_factory=dict)
    # What proves that the service answers (engine/servicechecks.py); asked after a run and then periodically
    checks: list[dict[str, Any]] = Field(default_factory=list)
    # The input that tells several copies of the module on one machine apart (e.g. name); empty = one copy only
    instances: str = ""
    # What takes the module off a machine again (same format as steps); empty = Proxer cannot remove it
    remove: list[dict[str, Any]] = Field(default_factory=list)
    source: str = "workspace"  # where it was loaded from; always the workspace (modules/<id>/) since the hub
    path: str = ""
    errors: list[str] = Field(default_factory=list)
    # What is odd in the file but keeps nothing from working. Not a field: a file may have a key of this name
    _warnings: list[str] = PrivateAttr(default_factory=list)

    @property
    def warnings(self) -> list[str]:
        return self._warnings

    @field_validator("version", mode="before")
    @classmethod
    def _version(cls, v: Any) -> Any:
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            return v
        if isinstance(v, str) and SEMVER_RE.match(v.strip()):
            return v.strip()
        raise ValueError("version must be MAJOR.MINOR.PATCH like 1.2.0 (in quotes when it would read as a "
                         "number), or a whole number")

    @field_validator("min_proxer", mode="before")
    @classmethod
    def _min_proxer(cls, v: Any) -> Any:
        if v in (None, ""):
            return ""
        if isinstance(v, str) and SEMVER_RE.match(v.strip()):
            return v.strip()
        raise ValueError("min_proxer must be a Proxer version like 0.13.0")

    @property
    def role(self) -> str:
        return self.id.replace("-", "_")

    def secret_key(self, key: str) -> str:
        """The older flat name of a secret input (<module>_<key>, as in .proxer/secrets.yml up to 0.3).
        Not unique across modules; the vault stores inputs per module id and key."""
        return f"{self.role}_{key}"

    def public(self, explain: bool = False) -> dict:
        """The module for the UI. ``effects``: what it changes on a machine, read from its steps (explain.py).
        ``explain``: every step also in words, with its parameters, its template and the inputs it reads."""
        from .explain import Explainer, input_use

        d = self.model_dump(exclude={"steps", "handlers", "remove", "path"})
        d["warnings"] = self.warnings
        d["steps"] = [describe_step(s) for s in self.steps]
        d["step_info"] = [step_info(s) for s in self.steps if isinstance(s, dict)]
        d["remove"] = [describe_step(s) for s in self.remove if isinstance(s, dict)]
        d["handlers"] = {k: step_info(v) for k, v in self.handlers.items() if isinstance(v, dict)}
        words = Explainer(self, Path(self.path) if explain and self.path else None)
        d["effects"] = words.sum()
        if explain:
            told = [words.step(s) for s in self.steps if isinstance(s, dict)]
            for info, more in zip(d["step_info"], told, strict=True):
                info.update(more)
            for name, info in d["handlers"].items():
                info.update(words.handler(self.handlers[name]))
            d["input_use"] = input_use(self, d["step_info"], d["handlers"])
        return d

    def spec(self) -> dict:
        """The module as it is written in module.yaml (what the editor works on)."""
        return self.model_dump(mode="json", exclude={"source", "path", "errors"})


SPEC_ORDER = ["id", "name", "description", "notes", "category", "icon", "homepage", "version", "min_proxer", "os",
              "requires", "conflicts", "order", "ports", "instances", "inputs", "steps", "handlers", "checks", "remove"]
STEP_KEY_ORDER = ["name", "when", "loop"]


def step_info(raw: dict) -> dict:
    """A step as structured data for the UI: type, label, main parameter and its flags."""
    kind = step_kind(raw)
    body = raw.get(kind) if kind else None
    body = body if isinstance(body, dict) else {}
    main = next((body.get(k) for k in ("name", "dest", "path", "cmd", "url", "src") if body.get(k)), "")
    if isinstance(main, list):
        main = ", ".join(map(str, main))
    notify = raw.get("notify")
    return {
        "kind": kind, "label": describe_step(raw), "main": str(main).splitlines()[0][:120] if main else "",
        "when": str(raw["when"]) if "when" in raw else "", "loop": "loop" in raw,
        "notify": [notify] if isinstance(notify, str) else list(notify or []),
        "register": str(raw.get("register") or ""),
        "guarded": kind != "command" or any(body.get(k) for k in ("creates", "unless", "onlyif")),
    }


class _Dumper(yaml.SafeDumper):
    pass


def _str_presenter(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_Dumper.add_representer(str, _str_presenter)


def clean_spec(spec: dict) -> dict:
    """Key order as in the docs, defaults left out, so files written by the UI read like handwritten ones."""
    defaults = Module(id="x", name="x").spec()
    out: dict[str, Any] = {}
    for key in [*SPEC_ORDER, *[k for k in spec if k not in SPEC_ORDER]]:
        if key not in spec or key in ("source", "path", "errors"):
            continue
        v = spec[key]
        if key not in ("id", "name") and v == defaults.get(key, object()):
            continue
        if key == "inputs" and isinstance(v, dict):
            dflt = Input().model_dump()
            v = {k: {ik: iv for ik, iv in (i or {}).items() if ik == "type" or dflt.get(ik, object()) != iv}
                 for k, i in v.items()}
        elif key in ("steps", "checks", "remove") and isinstance(v, list):
            v = [_order_step(x) for x in v]
        elif key == "handlers" and isinstance(v, dict):
            v = {k: _order_step(x) for k, x in v.items()}
        elif key == "ports" and isinstance(v, list):
            v = [{pk: pv for pk, pv in p.items() if pv not in ("", None) and not (pk == "proto" and pv == "tcp")}
                 for p in v if isinstance(p, dict)]
        out[key] = v
    return out


def _order_step(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return raw
    first = [k for k in STEP_KEY_ORDER if k in raw]
    return {k: raw[k] for k in [*first, *[k for k in raw if k not in first]]}


def dump_module(spec: dict) -> str:
    return yaml.dump(clean_spec(spec), Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=110)


def describe_step(raw: dict) -> str:
    kind = step_kind(raw)
    if raw.get("name"):
        return str(raw["name"])
    body = raw.get(kind)
    body = body if isinstance(body, dict) else {}  # lint names the mistake; the page still has to show the module
    main = next((body.get(k) for k in ("name", "dest", "path", "cmd", "url") if body.get(k)), "")
    return f"{kind} {main}".strip()


def step_kind(raw: dict) -> str:
    kinds = [k for k in raw if k in STEP_TYPES]
    return kinds[0] if len(kinds) == 1 else ""


def lint(mod: Module, folder: Path) -> list[str]:
    errors = []
    labelled = [*((f"step {i}", x) for i, x in enumerate(mod.steps, 1)),
                *((f"handler '{k}'", x) for k, x in mod.handlers.items()),
                *((f"remove step {i}", x) for i, x in enumerate(mod.remove, 1))]
    for label, raw in labelled:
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
        known = {p["key"] for p in STEP_SCHEMA[kinds[0]]["params"]} | ({"path"} if kinds[0] == "file" else set())
        bad = sorted(k for k in body if k not in known)
        if bad:
            errors.append(f"{label}: unknown parameter{'s' if len(bad) > 1 else ''} {', '.join(bad)} for "
                          f"{kinds[0]} (known: {', '.join(sorted(known))})")
        mode = body.get("mode")
        if mode is not None and "{{" not in str(mode) and not re.fullmatch(r"[0-7]{3,4}", str(mode)):
            errors.append(f"{label}: mode '{mode}' is not an octal file mode like '0644'")
        for kind_, sub in (("file", "files"), ("template", "templates")):
            src = body.get("src")
            if kinds[0] != kind_ or not src or "{{" in str(src):
                continue
            try:
                if not module_asset(folder, sub, src).is_file():
                    errors.append(f"{label}: {kind_} {src} not found in {sub}/")
            except ValueError as e:
                errors.append(f"{label}: {e}")
        n = raw.get("notify")
        for h in ([n] if isinstance(n, str) else n or []):
            if h not in mod.handlers:
                errors.append(f"{label}: notifies unknown handler '{h}'")
    errors.extend(lint_checks(mod.checks, {k for k, v in mod.inputs.items() if v.type == "secret"}))
    for key, spec in mod.inputs.items():
        if not re.match(r"^[a-z_][a-z0-9_]*$", key):
            errors.append(f"input '{key}': use lowercase letters, digits and _ (it is used as inputs.{key})")
        if spec.pattern:
            if len(spec.pattern) > MAX_PATTERN:
                errors.append(f"input '{key}': pattern is longer than {MAX_PATTERN} characters")
                continue
            try:
                re.compile(spec.pattern)
            except re.error as e:
                errors.append(f"input '{key}': pattern is not a valid regular expression ({e})")
                continue
        if spec.type == "choice" and not spec.options:
            errors.append(f"input '{key}': a choice needs options")
        if spec.type == "secret" and spec.default not in (None, ""):
            errors.append(f"input '{key}': a secret cannot have a default (module files are in git); "
                          "leave it empty, or use secret('name', generate=True) in the steps")
        if spec.default not in (None, "") and spec.type != "secret":
            errors.extend(f"input '{key}' default: {e}" for e in _check_value(spec, spec.default))
    if mod.instances and (mod.instances not in mod.inputs or mod.inputs[mod.instances].type != "string"):
        errors.append(f"instances: '{mod.instances}' is not a string input of this module (it names the input that "
                      "tells several copies on one machine apart)")
    for other in [*mod.requires, *mod.conflicts]:
        if other == mod.id:
            errors.append(f"'{mod.id}' cannot require or conflict with itself")
    if set(mod.requires) & set(mod.conflicts):
        errors.append(f"requires and conflicts overlap: {', '.join(sorted(set(mod.requires) & set(mod.conflicts)))}")
    return errors


def parse_ref_options(opts: str | None) -> dict[str, str]:
    """'generate,length=24,env=apps' -> {'generate': 'true', 'length': '24', 'env': 'apps'}."""
    out: dict[str, str] = {}
    for part in (opts or "").split(","):
        part = part.strip()
        if part:
            k, _, v = part.partition("=")
            out[k.strip()] = v.strip() if v else "true"
    return out


def check_secret_refs(value: Any) -> list[str]:
    """Syntax of every ${secret:...} reference in a value (strings, lists, dicts)."""
    from ..vault import CHARSETS, ENV_RE, valid_name

    errors: list[str] = []
    for text in _strings(value):
        if SECRET_REF not in text:
            continue
        for m in SECRET_REF_RE.finditer(text):
            name, field, opts = m.group(1), m.group(2), parse_ref_options(m.group(3))
            if not valid_name(name):
                errors.append(f"'{m.group(0)}': '{name}' is not a valid secret name")
            if field is not None and not re.match(r"^[a-z][a-z0-9_]{0,63}$", field):
                errors.append(f"'{m.group(0)}': '#{field}' is not a field name")
            for k, v in opts.items():
                if k not in REF_OPTIONS:
                    errors.append(f"'{m.group(0)}': unknown option '{k}' (use {', '.join(sorted(REF_OPTIONS))})")
                elif k == "length" and not (v.isdigit() and 8 <= int(v) <= 256):
                    errors.append(f"'{m.group(0)}': length must be 8 to 256")
                elif k == "charset" and v not in CHARSETS:
                    errors.append(f"'{m.group(0)}': charset must be one of {', '.join(CHARSETS)}")
                elif k == "kind" and v not in ("password", "token", "ssh-key"):
                    errors.append(f"'{m.group(0)}': kind must be password, token or ssh-key")
                elif k == "env" and not ENV_RE.match(v):
                    errors.append(f"'{m.group(0)}': '{v}' is not an environment id")
        if text.count(SECRET_REF) != len(SECRET_REF_RE.findall(text)):
            errors.append(f"an unfinished ${{secret:...}} reference in '{text[:60]}'")
    return errors


def secret_refs(value: Any) -> list[dict[str, Any]]:
    """Every ${secret:...} reference in a value: [{name, field, generate, env, ...}]."""
    out: list[dict[str, Any]] = []
    for text in _strings(value):
        for m in SECRET_REF_RE.finditer(text) if SECRET_REF in text else []:
            opts = parse_ref_options(m.group(3))
            out.append({"name": m.group(1), "field": m.group(2), "generate": opts.get("generate") == "true",
                        "env": opts.get("env"), "ref": m.group(0)})
    return out


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [s for x in value for s in _strings(x)]
    if isinstance(value, dict):
        return [s for x in value.values() for s in _strings(x)]
    return []


def resolve_refs(value: Any, resolve: Callable[[str, str | None, dict[str, str]], str]) -> Any:
    """``value`` with every ${secret:...} replaced by what ``resolve(name, field, options)`` returns."""
    if isinstance(value, str):
        if SECRET_REF not in value:
            return value
        return SECRET_REF_RE.sub(lambda m: resolve(m.group(1), m.group(2), parse_ref_options(m.group(3))), value)
    if isinstance(value, list):
        return [resolve_refs(x, resolve) for x in value]
    if isinstance(value, dict):
        return {k: resolve_refs(x, resolve) for k, x in value.items()}
    return value


def _check_value(spec: Input, v: Any) -> list[str]:
    if isinstance(v, str) and SECRET_REF in v:
        return check_secret_refs(v)  # the value itself is checked once the job has read it
    if isinstance(v, list) and any(isinstance(x, str) and SECRET_REF in x for x in v):
        refs = [x for x in v if isinstance(x, str) and SECRET_REF in x]
        return check_secret_refs(refs) + _check_value(spec, [x for x in v if x not in refs])
    if spec.type == "secret" and isinstance(v, str) and v.startswith(VAULT_REF):
        # A reference to a vault entry; the value is checked once it is read at run time.
        return [] if VAULT_NAME_RE.match(v[len(VAULT_REF):]) else [f"'{v}' is not a valid vault entry name"]
    if spec.type == "int":
        try:
            n = int(v)
        except (TypeError, ValueError):
            return [f"'{v}' is not a whole number"]
        if spec.min is not None and n < spec.min:
            return [f"{n} is below the minimum {spec.min:g}"]
        if spec.max is not None and n > spec.max:
            return [f"{n} is above the maximum {spec.max:g}"]
        return []
    if spec.type == "bool":
        return [] if isinstance(v, bool) or str(v).lower() in ("1", "0", "true", "false", "yes", "no", "on", "off") \
            else [f"'{v}' is not true or false"]
    if spec.type == "choice":
        return [] if str(v) in spec.options else [f"'{v}' is not one of {', '.join(spec.options)}"]
    values = v if isinstance(v, list) else [x.strip() for x in str(v).replace("\n", ",").split(",") if x.strip()] \
        if spec.type == "list" else [v]
    out = []
    for x in values:
        x = str(x)
        if spec.type in ("string", "list") and ("\n" in x or "\r" in x):
            # One-line inputs end up in config lines and shell words: a line break would add directives.
            out.append("must be a single line")
        if spec.type == "secret" and x and len(x) < MIN_SECRET:
            # Short values cannot be hidden in logs without hiding ordinary words too.
            out.append(f"secrets need at least {MIN_SECRET} characters")
        if spec.type in ("string", "text", "secret"):
            if spec.min is not None and len(x) < spec.min:
                out.append(f"shorter than {spec.min:g} characters")
            if spec.max is not None and len(x) > spec.max:
                out.append(f"longer than {spec.max:g} characters")
        if spec.pattern and spec.type in ("string", "list", "secret") and x and not pattern_matches(spec.pattern, x):
            out.append(f"'{x if spec.type != 'secret' else '***'}' does not match {spec.pattern}")
        if spec.pattern and spec.type == "text":
            # Multi-line inputs: every line that is not empty or a # comment must match.
            for n, line in enumerate(x.splitlines(), 1):
                t = line.strip()
                if t and not t.startswith("#") and not pattern_matches(spec.pattern, t):
                    out.append(f"line {n} '{t[:60]}' does not match {spec.pattern}")
    return out


def check_inputs(mod: Module, given: dict[str, Any], secrets_set: set[str] | None = None,
                 resolved: bool = False) -> list[str]:
    """Input values against the module's input specs. ``secrets_set``: secret keys already stored."""
    errors = []  # values for inputs the module does not have are ignored (left over from older versions)
    for key, spec in mod.inputs.items():
        v = given.get(key) if key in given else (None if resolved else spec.default)
        empty = v is None or v == "" or v == []
        if spec.type == "secret" and empty and secrets_set is not None and f"{mod.id}/{key}" in secrets_set:
            continue
        if empty:
            if spec.required and (resolved or spec.type != "secret"):
                errors.append(f"{mod.id}: {spec.label or key} is required")
            continue
        errors.extend(f"{mod.id}: {spec.label or key}: {e}" for e in _check_value(spec, v))
    return errors


def unknown_keys(data: Any, known: Iterable[str], where: str = "") -> list[str]:
    """A warning per key that nothing reads, with the key that was probably meant. Not an error: the file may be
    written for a newer Proxer, and it loaded without a word before."""
    if not isinstance(data, dict):
        return []
    known = list(known)
    out = []
    for key in data:
        if key not in known:
            near = difflib.get_close_matches(str(key), [k for k in known if k not in data], n=1, cutoff=0.75)
            out.append(f"{where}unknown key '{str(key)[:60]}' is ignored"
                       + (f": is '{near[0]}' meant?" if near else ""))
    return out


def input_warnings(inputs: Any, what: str = "input", spec: type[Input] = Input) -> list[str]:
    """``unknown_keys`` of every input of a module, or question of an app set."""
    return [w for key, given in (inputs.items() if isinstance(inputs, dict) else [])
            for w in unknown_keys(given, spec.model_fields, f"{what} '{key}': ")]


def module_warnings(data: dict) -> list[str]:
    """What a module.yaml has that Proxer does not read."""
    ports = data.get("ports")
    return [*unknown_keys(data, SPEC_ORDER), *input_warnings(data.get("inputs")),
            *(w for i, p in enumerate(ports if isinstance(ports, list) else [], 1)
              for w in unknown_keys(p, Port.model_fields, f"port {i}: "))]


def load_module(folder: Path, source: str) -> Module:
    meta = folder / "module.yaml"
    try:
        data = yamlcache.load(meta.read_text()) or {}
        data.setdefault("id", folder.name)
        data.setdefault("name", folder.name)
        mod = Module(**data, source=source, path=str(folder))
    except (yaml.YAMLError, ValidationError, TypeError, OSError) as e:
        return Module(id=folder.name, name=folder.name, source=source, path=str(folder), errors=[str(e)])
    if mod.id != folder.name:
        mod.errors.append(f"id '{mod.id}' must match the folder name '{folder.name}'")
    mod.errors.extend(lint(mod, folder))
    mod._warnings = module_warnings(data)
    return mod


# Modules that are part of Proxer (proxer/builtin/<id>/): found by their id, but in no list, no hub and no editor.
BUILTIN = Path(__file__).resolve().parent.parent / "builtin"
USERS_MODULE = "proxer-users"  # the area Users of the baseline and of a machine (Store.selections)
OWN_USERS = f"{USERS_MODULE}{COPY_SEP}own"
BUILTIN_IDS = (USERS_MODULE,)


@functools.cache
def builtin_module(mid: str) -> Module:
    return load_module(BUILTIN / mid, "proxer")


class ModuleMap(dict[str, Module]):
    """The modules by id. A lookup with the key of a copy (``compose-app@paperless``) gives that module with the
    key as its id and the copy's name as the default of the input named by ``instances``; iterating yields the
    modules themselves only."""

    def __contains__(self, key: object) -> bool:
        base = base_id(key) if isinstance(key, str) else key
        return dict.__contains__(self, base) or base in BUILTIN_IDS

    def __missing__(self, key: str) -> Module:
        base, sep, name = str(key).partition(COPY_SEP)
        if dict.__contains__(self, base) and sep:
            mod = dict.__getitem__(self, base)
        elif base in BUILTIN_IDS:
            mod = builtin_module(base)
        else:
            raise KeyError(key)
        if not sep:
            return mod
        spec = mod.inputs.get(mod.instances)
        if spec is None:
            return mod.model_copy(update={"id": key, "errors": [
                *mod.errors, f"'{base}' can be on a machine only once (it has no `instances`)"]})
        return mod.model_copy(update={"id": key, "inputs": {
            **mod.inputs, mod.instances: spec.model_copy(update={"default": name})}})

    def get(self, key: str, default: Any = None) -> Any:
        return self[key] if key in self else default


def same_copies(selections: list[tuple[str, dict]], mods: dict[str, Module]) -> list[str]:
    """Why these copies of a module cannot be on one machine: two with the same value for the input that tells
    them apart would write over each other's files."""
    seen: dict[tuple[str, str], str] = {}
    out = []
    for key, given in selections:
        mod = mods.get(key)
        if mod is None or not mod.instances or mod.instances not in mod.inputs:
            continue
        value = given.get(mod.instances)
        value = str(mod.inputs[mod.instances].default if value is None else value).strip()
        first = seen.setdefault((base_id(key), value), key)
        if first != key:
            out.append(f"'{first}' and '{key}' are the same copy: both have {mod.instances} '{value}'")
    return out


def load_modules(workspace_dir: Path | None = None) -> ModuleMap:
    """The modules of a workspace (``modules/<id>/``). Proxer ships none itself: they are installed from the
    hub (docs/hub.md) or written here."""
    mods = ModuleMap()
    if workspace_dir and workspace_dir.is_dir():
        for d in sorted(workspace_dir.iterdir()):
            if d.is_dir() and (d / "module.yaml").exists():
                mods[d.name] = load_module(d, "workspace")
    return mods


NFS_IN_CONTAINER = ("an LXC container cannot mount NFS shares: Proxmox does not allow it in an unprivileged one. "
                    "Use a VM for this")


def place_warnings(selections: Iterable[tuple[str, dict[str, Any]]], container: bool) -> list[str]:
    """Modules that cannot work on this machine. ``container``: one made by Proxer, which is always unprivileged."""
    return [f"'{key}': {NFS_IN_CONTAINER}" for key, inputs in selections
            if container and base_id(key) == "nfs" and inputs.get("mounts")]


def order_modules(ids: list[str], mods: dict[str, Module]) -> tuple[list[str], list[str]]:
    """Run order: `requires` first, then `order`, then the order on the VM. Returns (order, warnings)."""
    warnings: list[str] = []
    chosen = [i for i in ids if i in mods]
    for i in ids:
        if i not in mods:
            warnings.append(f"module '{i}' does not exist")
    copies: dict[str, list[str]] = {}  # requires and conflicts name modules, whichever copies there are
    for i in chosen:
        copies.setdefault(base_id(i), []).append(i)
    for i in chosen:
        for r in mods[i].requires:
            if r not in copies:
                warnings.append(f"'{i}' expects '{r}' on the same VM")
        for x in mods[i].conflicts:
            if x in copies and f"'{x}' and '{base_id(i)}' conflict" not in " ".join(warnings):
                warnings.append(f"'{base_id(i)}' and '{x}' conflict; do not put both on one VM")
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
        for r in sorted(mods[m].requires, key=lambda x: (mods[x].order if x in mods else 0,
                                                             min((pos[c] for c in copies.get(x, [])), default=0))):
            for c in copies.get(r, []):
                visit(c)
        visiting.discard(m)
        out.append(m)

    for m in sorted(chosen, key=lambda x: (mods[x].order, pos[x])):
        visit(m)
    return out, warnings


class SecretLookupError(Exception):
    """A vault entry a module needs does not exist (the message names it, never a value)."""


def resolve_inputs(mod: Module, given: dict[str, Any], secrets: dict[str, Any],
                   lookup: Callable[[str], str] | None = None,
                   refs: Callable[[str, str | None, dict[str, str]], str] | None = None) -> dict[str, Any]:
    """Input values with defaults and types applied. ``secrets``: this module's stored secret inputs
    ({key: value}). Secret inputs: a ``vault:<name>`` reference (read with ``lookup``; left as it is
    without one), else the stored value, else the given one. ``${secret:...}`` references in any input
    are replaced through ``refs`` (left as they are without it, e.g. for the preview)."""
    out: dict[str, Any] = {}
    if refs is not None:
        given = {k: resolve_refs(v, refs) for k, v in given.items()}
        secrets = {k: resolve_refs(v, refs) for k, v in secrets.items()}
    for key, spec in mod.inputs.items():
        if spec.type == "secret":
            g = given.get(key)
            if isinstance(g, str) and g.startswith(VAULT_REF):
                v = lookup(g[len(VAULT_REF):]) if lookup else g
            else:
                v = secrets.get(key, given.get(key, spec.default))
                if isinstance(v, str) and v.startswith(VAULT_REF) and lookup:
                    v = lookup(v[len(VAULT_REF):])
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


def _sql_ident(v: Any, style: str = "mysql") -> str:
    """A quoted SQL identifier: `name` for MariaDB/MySQL, "name" for PostgreSQL."""
    if style in ("pg", "postgres", "postgresql"):
        return '"' + str(v).replace('"', '""') + '"'
    return "`" + str(v).replace("`", "``") + "`"


def _lines(v: Any) -> list[str]:
    """Non-empty lines of a text input, stripped, without # comments."""
    return [t for t in (x.strip() for x in str(v or "").splitlines()) if t and not t.startswith("#")]


def _words(v: Any) -> list[str]:
    return str(v or "").split()


def _regex_escape(v: Any) -> str:
    """Escape a value for an extended regular expression (grep -E, the `line` step's regexp)."""
    return re.sub(r"([\\.^$|?*+()\[\]{}])", r"\\\1", str(v))


def _iface(v: Any) -> ipaddress.IPv4Interface:
    return ipaddress.IPv4Interface(str(v).strip())


def _nth_host(v: Any, n: int) -> str:
    """'10.10.0.1/24' | nth_host(100) -> '10.10.0.100' (counted from the network address)."""
    return str(_iface(v).network[int(n)])


NET_FILTERS = {
    "ip_address": lambda v: str(_iface(v).ip),  # '10.0.0.1/24' -> '10.0.0.1'
    "ip_network": lambda v: str(_iface(v).network),  # -> '10.0.0.0/24'
    "ip_netmask": lambda v: str(_iface(v).netmask),  # -> '255.255.255.0'
    "ip_prefix": lambda v: _iface(v).network.prefixlen,  # -> 24
    "nth_host": _nth_host,
}


def _no_secret(name: str, *args: Any, **kwargs: Any) -> str:
    raise TemplateError(f"secret('{name}') is only available while a job runs")


def make_env(folder: Path | None, secret: Callable[..., str] | None = None) -> Environment:
    # Sandboxed: a module (possibly copied from somewhere) must not reach Python internals through
    # its templates, e.g. {{ cycler.__init__.__globals__.os }} (security review #7).
    env = ImmutableSandboxedEnvironment(loader=FileSystemLoader(str(folder / "templates")) if folder else None,
                                        undefined=StrictUndefined, keep_trailing_newline=True, autoescape=False)
    env.filters.update(quote=q, sql=_sql, sql_ident=_sql_ident, to_json=json.dumps,
                       to_yaml=lambda v: yaml.safe_dump(v, sort_keys=False).rstrip("\n"),
                       lines=_lines, words=_words, regex_escape=_regex_escape, **NET_FILTERS)
    # secret('name'), secret('name', generate=True, length=24), secret('name', field='private_key')
    env.globals["secret"] = secret or _no_secret
    return env


class SecretAccess:
    """What a run may read from the vault: ``secret()`` in templates and ``vault:<name>`` inputs.
    Every value read is added to the run's masker; generated entries are recorded as created by the job."""

    def __init__(self, vault: Any, actor: str, masker: MaskingReporter,
                 check: Callable[[str, str], str | None] | None = None):
        self.vault, self.actor, self.masker = vault, actor, masker
        self._cache: dict[str, dict] = {}
        self._check, self.module = check, ""

    def for_module(self, module_id: str) -> SecretAccess:
        """The same access (one cache, one masker) on behalf of this module: ``check`` is asked for it."""
        mine = copy.copy(self)
        mine.module = module_id
        return mine

    def allow(self, name: str) -> None:
        """Raise unless the module this access is for has an approval for the secret (grants.py). Comes
        before anything else, so a refusal does not tell whether the entry exists."""
        why = self._check(self.module, name) if self._check else None
        if why:
            if self.vault is not None and hasattr(self.vault, "audit"):
                self.vault.audit("refused", name, self.actor, module=self.module)
            raise SecretLookupError(why)

    def _jobs_may_use(self, env_id: str | None) -> bool:
        env = self.vault.env(env_id) if env_id and hasattr(self.vault, "env") else None
        return env is None or bool(env.get("jobs"))

    def _entry(self, name: str) -> dict:
        self.allow(name)
        if name not in self._cache:
            env_id = self.vault.env_of(name) if self.vault is not None and hasattr(self.vault, "env_of") else None
            if env_id and not self._jobs_may_use(env_id):
                raise SecretLookupError(f"vault entry '{name}' is in the environment '{env_id}', which jobs "
                                        "may not use (allow it on the Secrets page)")
            e = self.vault.get_entry(name, actor=self.actor) if self.vault is not None else None
            if e is None:
                raise SecretLookupError(f"vault entry '{name}' does not exist")
            self._cache[name] = e
            self.masker.add(e["value"], *e.get("fields", {}).values())
        return self._cache[name]

    def lookup(self, name: str) -> str:
        return self._entry(name)["value"]

    def ref(self, name: str, field: str | None, opts: dict[str, str]) -> str:
        """A ${secret:...} reference in an input. Errors become SecretLookupError (the module fails)."""
        try:
            return self.secret(name, generate=opts.get("generate") == "true", length=int(opts.get("length") or 32),
                               kind=opts.get("kind") or "password", field=field, env=opts.get("env"),
                               charset=opts.get("charset") or "alnum", description=opts.get("description") or "")
        except TemplateError as e:
            raise SecretLookupError(str(e)) from None

    def secret(self, name: str, generate: bool = False, length: int = 32, kind: str = "password",
               field: str | None = None, env: str | None = None, charset: str = "alnum",
               description: str = "") -> str:
        name = str(name)
        try:
            self.allow(name)
            if generate and name not in self._cache and self.vault is not None and not self.vault.exists(name):
                if env and not self._jobs_may_use(env):
                    raise SecretLookupError(f"cannot generate '{name}': jobs may not use the environment '{env}'")
                kw = {"env": env, "charset": str(charset), "description": description} \
                    if hasattr(self.vault, "envs") else {}
                self.masker.add(self.vault.ensure(name, length=int(length), kind=str(kind), source=self.actor,
                                                  **kw))
            e = self._entry(name)
        except (SecretLookupError, ValueError) as err:
            raise TemplateError(str(err)) from None
        if field:
            if field not in e.get("fields", {}):
                raise TemplateError(f"vault entry '{name}' has no field '{field}'")
            return e["fields"][field]
        return e["value"]


# --- the VM and its network cards in the module context --------------------------------------
IFNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")


def _ids(keys: Iterable[str]) -> list[str]:
    """The modules behind these selection keys, each once however many copies there are."""
    return list(dict.fromkeys(base_id(k) for k in keys))


def vm_context(vm: Any, host: str | None, pve_config: dict | None = None,
               modules: list[str] | None = None, assigned: list[str] | None = None) -> dict[str, Any]:
    """``vm`` as modules see it: the spec plus ``kind`` (vm | container | host), ``address``,
    ``networks[i].index`` and ``.mac``
    (from Proxmox when the spec does not fix one), ``network`` (= networks[0]), ``all_modules`` (the
    modules of this run) and ``machine_modules`` (``assigned``: every module the machine has in its
    spec, baseline included, whatever this run executes; left out, the run's own list is used)."""
    from .vms import nic_mac  # late import: vms imports nothing from here, but keep the engine layering flat

    data = vm.model_dump(mode="json")
    data["kind"] = "host" if isinstance(vm, Host) else vm.type
    cfg = pve_config or {}
    nets = []
    for i, n in enumerate(data.get("networks") or []):
        mac = n.get("mac") or (nic_mac(cfg[f"net{i}"]) if cfg.get(f"net{i}") else None)
        nets.append({**n, "index": i, "mac": mac})
    data.update(networks=nets, network=nets[0] if nets else {}, address=host,
                all_modules=_ids(modules if modules is not None else [m["id"] for m in data.get("modules", [])]))
    data["data_disks"], data["filesystems"] = disk_context(data.get("disks"))
    if assigned is not None or modules is not None:
        data["machine_modules"] = _ids(assigned if assigned is not None else modules or [])
    return data


def disk_context(disks: list[dict] | None) -> tuple[list[dict], list[dict]]:
    """``vm.data_disks`` and ``vm.filesystems`` for the module `disks`: every data disk with its device on
    the guest (Proxmox names a SCSI disk after its slot), and every partition of them in the order they are
    made. ``rest``: the partition takes what is left of the disk (and grows with it)."""
    from ..models import DATA_DISK_SLOT

    out: list[dict] = []
    fss: list[dict] = []
    for i, d in enumerate(disks or []):
        slot = f"scsi{DATA_DISK_SLOT + i}"
        dev = f"/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-{slot}"
        parts = d.get("partitions") or []
        out.append({"index": i, "slot": slot, "device": dev, "size_gb": d.get("size_gb"), "partitions": len(parts)})
        fixed = sum(p.get("size_gb") or 0 for p in parts)
        for n, p in enumerate(parts, 1):
            # the last partition also takes the rest when the sizes add up to the whole disk: the
            # partition table itself needs a little room, so the full size would not fit
            rest = n == len(parts) and (p.get("size_gb") is None or fixed >= (d.get("size_gb") or 0))
            fss.append({"disk": i, "slot": slot, "device": dev, "number": n, "size_gb": p.get("size_gb"),
                        "rest": rest, "fs": p.get("fs", "ext4"), "mount": p.get("mount"),
                        "options": p.get("options") or "defaults", "label": p.get("label")})
    return out, fss


class NicResolver:
    """``nic(1)`` -> the guest's interface name for the VM's second card (by MAC, else by position);
    ``nic('ens19')`` -> 'ens19'. ``nic_address(1)`` -> its IPv4 in CIDR form ('' if it has none)."""

    def __init__(self, vm: dict, facts: dict, preview: bool = False):
        self.vm, self.facts, self.preview = vm, facts, preview

    def _ifaces(self) -> list[dict]:
        return [i for i in (self.facts.get("interfaces") or []) if i.get("name") != "lo"]

    def _index(self, which: Any) -> int | None:
        s = str(which).strip()
        return int(s) if s.isdigit() else None

    def name(self, which: Any) -> str:
        i = self._index(which)
        if i is None:
            name = str(which).strip()
            if not IFNAME_RE.match(name):
                raise ValueError(f"not an interface name: {name!r}")
            return name
        nets = self.vm.get("networks") or []
        if self.vm.get("kind") == "host":
            raise ValueError(f"{self.vm.get('name')} is a physical host: use the name of the interface (e.g. "
                             f"eth0) instead of a card number")
        if i >= len(nets):
            raise ValueError(f"the VM has no network card {i} (it has {len(nets)})")
        if self.preview:
            return f"<nic{i}>"
        mac = (nets[i].get("mac") or "").lower()
        ifaces = self._ifaces()
        hit = next((x["name"] for x in ifaces if mac and str(x.get("mac", "")).lower() == mac), None)
        if hit is None and not mac and i < len(ifaces):
            hit = ifaces[i]["name"]  # no MAC known: interfaces in kernel order (= PCI order of the cards)
        if hit is None or not IFNAME_RE.match(str(hit)):
            raise ValueError(f"cannot find the interface of network card {i} (MAC {mac or 'unknown'}) on the guest")
        return str(hit)

    def address(self, which: Any) -> str:
        i = self._index(which)
        nets = self.vm.get("networks") or []
        if i is not None and i < len(nets) and nets[i].get("mode") == "static" and nets[i].get("address"):
            return str(nets[i]["address"])
        if self.preview:
            return ""
        name = self.name(which)
        x = next((x for x in self._ifaces() if x.get("name") == name), None)
        return next((a for a in (x or {}).get("addresses", []) if ":" not in a), "")

    def helpers(self) -> dict[str, Any]:
        return {"nic": self.name, "nic_address": self.address}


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


def module_asset(folder: Path, sub: str, src: Any) -> Path:
    """A file under the module's files/ or templates/ folder. Anything that resolves outside it
    (absolute path, '..', a symlink pointing elsewhere) is refused, so a module can never read
    controller files such as /etc/proxer/secrets.env and copy them to a guest."""
    base = (folder / sub).resolve()
    path = (base / str(src)).resolve()
    if str(src).startswith("/") or not path.is_relative_to(base):
        raise ValueError(f"{src} is outside the module's {sub}/ folder")
    return path


def build_step(raw: dict, env: Environment, ctx: dict, folder: Path) -> Step:
    kind = step_kind(raw)
    params = render_value(env, dict(raw[kind]), ctx)
    if kind == "template":
        module_asset(folder, "templates", params["src"])
        params["content"] = env.get_template(str(params["src"])).render(**ctx)
    elif kind == "file" and params.get("src") and "content" not in params:
        params["content"] = module_asset(folder, "files", params["src"]).read_bytes()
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
ip -j addr show 2>/dev/null | tr -d '\n' || printf '[]'
printf '\n'
'''


def parse_interfaces(text: str) -> list[dict]:
    """`ip -j addr` -> [{name, mac, addresses: ['10.0.0.5/24', ...]}]."""
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return []
    out = []
    for x in data if isinstance(data, list) else []:
        if not isinstance(x, dict) or not x.get("ifname"):
            continue
        addrs = [f"{a['local']}/{a.get('prefixlen', 32)}" for a in x.get("addr_info") or []
                 if isinstance(a, dict) and a.get("local") and a.get("family") in ("inet", "inet6")]
        out.append({"name": str(x["ifname"]), "mac": str(x.get("address") or "").lower(), "addresses": addrs})
    return out


# How long a run waits for the SSH server of a machine that is still starting. The guest agent reports the
# address of a new VM in the same second in which sshd starts, sometimes before it.
SSH_START_WAIT = 90
_STARTING = ("connection refused", "connection reset", "connection closed", "booting up")


def _still_starting(r: Result) -> bool:
    """The machine is there, but nobody can log in yet. 255 is OpenSSH's own failure, not the script's."""
    return r.rc == 255 and any(s in r.err.lower() for s in _STARTING)


def gather_facts(conn: Connection, sleep: Callable[[float], None] = time.sleep,
                 on_wait: Callable[[], None] | None = None,
                 stop: Callable[[], bool] = lambda: False) -> dict[str, Any]:
    """``on_wait``: wait for an SSH server that is still starting, and call this once before. ``stop``: asked while
    it waits, ends the waiting."""
    r = conn.run(FACTS_SCRIPT, timeout=960)
    for i in range(SSH_START_WAIT // 3 if on_wait else 0):
        if not _still_starting(r):
            break
        if i == 0 and on_wait:
            on_wait()
        if stop():
            break
        sleep(3)
        r = conn.run(FACTS_SCRIPT, timeout=960)
    if not r.ok:
        if "host key verification failed" in r.err.lower():
            raise StepError(f"cannot reach {conn.host}: its SSH host key is not the one Proxer remembers. Either "
                            "another machine answers on this address, or the guest was rebuilt outside Proxer (user "
                            "guide, Troubleshooting: Host key verification failed)")
        raise StepError(f"cannot reach {conn.host}: {(r.err or r.out).strip()[-300:]}")
    keys = ["os_id", "os_version", "codename", "arch", "hostname", "cpus", "memory_mb"]
    lines = r.out.strip().splitlines()
    vals = (lines + [""] * len(keys))[:len(keys)]
    facts: dict[str, Any] = dict(zip(keys, vals, strict=True))
    for k in ("cpus", "memory_mb"):
        facts[k] = int(facts[k]) if str(facts[k]).isdigit() else 0
    facts["interfaces"] = parse_interfaces(lines[len(keys)] if len(lines) > len(keys) else "")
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
    # {module id: [check with its result]} of the modules that were applied without an error (not in check mode)
    service_checks: dict[str, list[dict]] = field(default_factory=dict)
    error: str = ""
    reached: bool = True  # whether anybody could log in
    # The modules that ran to their end (also one that is not for this system), and of the others the handlers that
    # are still owed: a step changed something and the restart that belongs to it did not come.
    done: set[str] = field(default_factory=set)
    owed: dict[str, list[str]] = field(default_factory=dict)
    cancelled: bool = False

    @property
    def failed(self) -> bool:
        return bool(self.error) or any(r.status == "failed" for r in self.results)

    def counts(self) -> dict[str, int]:
        c: dict[str, int] = {}
        for r in self.results:
            c[r.status] = c.get(r.status, 0) + 1
        return c


class MaskingReporter:
    """Replaces secret values with •••• in every log line and event (they can surface in command
    output, error tails and file diffs)."""

    def __init__(self, inner: Reporter, secrets: list[str]):
        self.inner = inner
        self.secrets = sorted({x for x in secrets if len(x) >= MIN_MASKED}, key=len, reverse=True)

    def add(self, *values: str) -> None:
        """More values to hide (read from the vault while the run goes on). Multi-line values (keys,
        certificates) also hide each of their longer lines, in case one is printed on its own."""
        new = {str(v) for v in values if v is not None and len(str(v)) >= MIN_MASKED}
        new |= {ln.strip() for v in list(new) if "\n" in v for ln in v.splitlines() if len(ln.strip()) >= 16}
        if new - set(self.secrets):
            self.secrets = sorted({*self.secrets, *new}, key=len, reverse=True)

    def mask(self, v: Any) -> Any:
        if isinstance(v, str):
            for x in self.secrets:
                v = v.replace(x, "••••")
            return v
        if isinstance(v, dict):
            return {k: self.mask(x) for k, x in v.items()}
        if isinstance(v, list):
            return [self.mask(x) for x in v]
        return v

    def log(self, line: str) -> None:
        self.inner.log(self.mask(line))

    def event(self, etype: str, **data: Any) -> None:
        self.inner.event(etype, **self.mask(data))


def run_modules(conn: Connection, vm: dict, selections: list[tuple[str, dict]], mods: dict[str, Module],
                secrets: dict[str, dict[str, Any]], report: Reporter, check_only: bool = False, vault: Any = None,
                actor: str = "job", check: Callable[[str, str], str | None] | None = None,
                stored: dict[str, list[str]] | None = None,
                sleep: Callable[[float], None] = time.sleep, remove: bool = False,
                stop: bool = False, owed: dict[str, list[str]] | None = None) -> RunResult:
    """Apply (or with ``check_only`` just check) the modules on one guest. ``secrets``: stored secret
    inputs per module ({module id: {key: value}}, see Store.run_secrets). ``vault`` serves ``secret()``
    and ``vault:<name>`` inputs; ``actor`` (job:<id>) is recorded for what the run reads or generates.
    ``check(module, secret)``: why a module may not use a secret, None when it may (Grants.checker);
    ``stored``: the vault names behind ``secrets``, asked about before a module gets them.
    ``remove`` runs the modules' `remove` steps instead, the last module first.
    ``stop``: after a module that failed, the others do not run (the modules of an app build on each other).
    ``owed``: the handlers a run before this one left out ({module id: [handler]}, see RunResult.owed); they run now.
    A cancel takes effect before the next step.
    At the end the service checks of the applied modules run; one that does not succeed fails its module.
    The result (errors, step labels, details) is masked like the log, so drift.json and the job keep
    no secret either."""
    values = [str(v) for mine in secrets.values() if isinstance(mine, dict) for v in mine.values()
              if isinstance(v, str | int)]
    for mid, inp in selections:
        mod = mods.get(mid)
        for k, spec in (mod.inputs.items() if mod else []):
            if spec.type == "secret" and inp.get(k) and not str(inp[k]).startswith(VAULT_REF):
                values.append(str(inp[k]))
    masker = MaskingReporter(report, values)
    access = SecretAccess(vault, actor, masker, check)
    res = RunResult(vm=vm.get("name", conn.host))
    try:
        _run_all(conn, vm, selections, mods, secrets, masker, check_only, access, res, stored or {}, remove,
                 stop, sleep, owed or {})
        if not check_only and not remove and not res.error and not res.cancelled:
            _service_checks(conn, vm, selections, mods, res, masker, sleep)
            res.cancelled = res.failed and cancelled(report)
    except Exception as e:  # noqa: BLE001 - anything unexpected: never let a secret out in the message
        raise StepError(masker.mask(f"{type(e).__name__}: {e}")) from None
    finally:
        res.error = masker.mask(res.error)
        for r in res.results:
            r.step, r.detail = masker.mask(r.step), masker.mask(r.detail)
        res.service_checks = masker.mask(res.service_checks)
    return res


def _run_all(conn: Connection, vm: dict, selections: list[tuple[str, dict]], mods: dict[str, Module],
             secrets: dict[str, dict[str, Any]], report: MaskingReporter, check_only: bool, access: SecretAccess,
             res: RunResult, stored: dict[str, list[str]], remove: bool = False,
             stop: bool = False, sleep: Callable[[float], None] = time.sleep,
             owed: dict[str, list[str]] | None = None) -> None:
    name = res.vm
    given = dict(selections)
    order, warnings = order_modules([s[0] for s in selections], mods)
    warnings += place_warnings(selections, vm.get("kind") == "container" and not vm.get("imported"))
    vm = _with_modules(vm, order)
    for w in [] if remove else warnings:
        report.log(f"! {name}: {w}")
    try:
        # a run that only looks says at once that nobody can log in
        res.facts = gather_facts(conn, sleep, None if check_only else
                                 lambda: report.log(f"… {name}: waiting for its SSH server"),
                                 stop=lambda: cancelled(report.inner))
    except StepError as e:
        res.error, res.reached = str(e), False
        report.log(f"✘ {name}: {e}")
        report.event("host", vm=name, status="unreachable", error=str(e))
        return
    f = res.facts
    report.log(f"… {name}: {f['os_id']} {f['os_version']} ({f['arch']}), {len(order)} module(s)"
               + (" [check only]" if check_only else " [remove]" if remove else ""))
    seen: dict[tuple[str, str], str] = {}
    todo = list(reversed(order) if remove else order)
    for at, mid in enumerate(todo):
        mod = mods[mid]
        if cancelled(report.inner):
            res.cancelled = True
            left = [i for i in todo if i not in res.done]
            report.log(f"■ {name}: cancelled before {mid}" + (f"; left out: {', '.join(todo[at:])}" if at else ""))
            res.results += [StepResult(i, "module", "skipped", "cancelled before it") for i in todo[at:]]
            res.owed |= {i: h for i, h in (owed or {}).items() if i in left}
            return
        if stop and res.failed:
            res.results.append(StepResult(mid, "module", "skipped", "a module before it failed"))
            report.log(f"! {name} · {mid}: skipped, a module before it failed")
            continue
        if mod.errors:
            res.results.append(StepResult(mid, "module", "failed", "; ".join(mod.errors)))
            report.log(f"✘ {name} · {mid}: invalid module: {'; '.join(mod.errors)}")
            continue
        if mod.os and f["os_id"] not in mod.os:
            res.results.append(StepResult(mid, "module", "skipped", f"not for {f['os_id']}"))
            report.log(f"! {name} · {mid}: skipped, supports {', '.join(mod.os)} only")
            res.done.add(mid)
            continue
        mine = access.for_module(mid)
        try:
            for entry in stored.get(mid, []):
                mine.allow(entry)
            inputs = resolve_inputs(mod, given.get(mid, {}), secrets.get(mid) or {}, mine.lookup, mine.ref)
        except SecretLookupError as e:
            res.results.append(StepResult(mid, "module", "failed", str(e)))
            report.log(f"✘ {name} · {mid}: {e}")
            continue
        except (ValueError, TypeError) as e:  # e.g. an int input that is not a number
            res.results.append(StepResult(mid, "module", "failed", f"invalid input: {e}"))
            report.log(f"✘ {name} · {mid}: invalid input: {e}")
            continue
        bad = check_inputs(mod, inputs, resolved=True)
        if mod.instances:
            value = str(inputs[mod.instances])
            first = seen.setdefault((base_id(mid), value), mid)
            if first != mid:
                bad.append(f"{mid}: '{first}' on this machine has the same {mod.instances} '{value}'")
        if bad:
            res.results.append(StepResult(mid, "module", "failed", "; ".join(bad)))
            report.log(f"✘ {name} · {mid}: {'; '.join(bad)}")
            continue
        # by its key: a module that is there more than once has one for each copy
        due = [h for h in (owed or {}).get(mid, []) if h in mod.handlers] if not remove else []
        finished, left_over = _run_module(conn, vm, mod, inputs, f, res, report, check_only, mine.secret, remove, due)
        if finished:
            res.done.add(mid)
        elif not check_only and left_over:
            res.owed[mid] = left_over


class _NotYet(Exception):
    """A step that reads a secret by itself is not built before it is its turn."""


def _not_yet(*_: Any, **__: Any) -> str:
    raise _NotYet


def _with_modules(vm: dict, order: list[str]) -> dict:
    """The machine as its modules see it: which modules run with them, whatever the number of copies."""
    ids = _ids(order)
    return {"machine_modules": ids, **vm, "all_modules": ids}


def _run_module(conn: Connection, vm: dict, mod: Module, inputs: dict, facts: dict, res: RunResult,
                report: Reporter, check_only: bool, secret: Callable[..., str] | None = None,
                remove: bool = False, due: list[str] | None = None) -> tuple[bool, list[str]]:
    """``due``: handlers that are owed from an earlier run. Returns whether the module ran to its end, and the
    handlers that are owed when it did not."""
    folder = Path(mod.path)
    env = make_env(folder, secret)
    ctx: dict[str, Any] = {"inputs": inputs, "vm": vm, "facts": facts, "registered": {},
                           **NicResolver(vm, facts).helpers()}
    notified: list[str] = list(due or [])
    name = vm.get("name", conn.host)
    inner = getattr(report, "inner", report)
    steps = mod.remove if remove else mod.steps
    now: Step | None = None  # the step that is being checked
    items: list[Any] = [None]  # of its loop
    item_at = 0  # and which of them it is
    at = len(steps)  # its place in the module; a handler has none

    def built(raw: dict, env: Environment, item: Any) -> Step | None:
        """The step for this item, None when its condition does not hold."""
        local = {**ctx, "item": item}
        cond = raw.get("when", True)
        if not (cond if isinstance(cond, bool) else env.compile_expression(str(cond))(**local)):
            return None
        return build_step(raw, env, local, folder)

    def items_of(raw: dict, env: Environment) -> list[Any]:
        loop = raw["loop"]
        return list((render_value(env, loop, ctx) if isinstance(loop, str) else loop) or [])

    def ahead() -> Iterator[Step | None]:
        """The step that is being checked and the ones that follow, for the checks that go to the guest together.
        Only a guess: when it is their turn they are built again. It reads no secret and generates none, and
        says nothing about a step that depends on what an earlier one did."""
        yield now
        guess = make_env(folder, _not_yet)
        for i in range(at, len(steps)):
            raw = steps[i]
            if "registered" in str(raw):
                yield None
                continue
            try:
                todo = islice(items, item_at + 1, None) if i == at else \
                    items_of(raw, guess) if raw.get("loop") is not None else [None]
                for item in todo:
                    try:
                        if step := built(raw, guess, item):
                            yield step
                    except _NotYet:
                        yield None
            except _NotYet:
                yield None
            except Exception:  # noqa: BLE001 - it fails when it is its turn, and nothing follows
                return

    asks = Bundle(conn, ahead, check_only)

    def stopped() -> bool:
        """Asked before every step: a cancel lets the step that is going finish, and no other one start."""
        if not cancelled(inner):
            return False
        if not res.cancelled:
            res.cancelled = True
            report.log(f"■ {name} · {mod.id}: cancelled, the steps after this one are left out")
        return True

    def one(raw: dict, label: str, item: Any = None) -> bool:
        nonlocal now
        try:
            step = now = built(raw, env, item)
            if step is None:
                return True
        except (TemplateError, UndefinedError, SecurityError, KeyError, OSError, TypeError, ValueError) as e:
            _record(res, report, name, mod.id, label, "failed", f"cannot render: {e}")
            return False
        try:
            diff = step.check(asks)
            if diff is None:
                _record(res, report, name, mod.id, label, "ok")
                return True
            if check_only:
                if not step.unguarded:
                    _record(res, report, name, mod.id, label, "drift", diff)
                return True
            asks.changed()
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
        except Exception as e:  # an unexpected error fails this step, not the whole job
            log.debug("%s · %s: unexpected %s in a step", name, mod.id, type(e).__name__, exc_info=True)
            _record(res, report, name, mod.id, label, "failed", f"{type(e).__name__}: {e}")
            return False

    for at, raw in enumerate(steps):  # noqa: B007 - ahead() looks at it
        if stopped():
            return False, notified
        label = describe_step(raw)
        items, item_at = [None], 0
        if raw.get("loop") is not None:
            try:
                items = items_of(raw, env)
            except (TemplateError, UndefinedError, SecurityError, KeyError, TypeError, ValueError) as e:
                _record(res, report, name, mod.id, label, "failed", f"cannot render loop: {e}")
                report.log(f"✘ {name} · {mod.id}: stopped after a failed step")
                return False, notified
            ok = True
            for item_at, it in enumerate(items):
                if item_at and stopped():
                    return False, notified
                if not (ok := one(raw, f"{label} ({_item_label(it)})", it)):
                    break
        else:
            ok = one(raw, label)
        if not ok:
            report.log(f"✘ {name} · {mod.id}: stopped after a failed step")
            return False, notified
    at = len(steps)
    if check_only:
        for h in due or []:  # not a difference in a file: something was changed and never took effect
            _record(res, report, name, mod.id, f"handler {h}", "drift", "still to run, an earlier run left it out")
        return True, []
    left: list[str] = []
    for i, h in enumerate(notified):
        if stopped():
            return False, [*left, *notified[i:]]
        if not one(mod.handlers[h], f"handler {h}"):
            left.append(h)
    return not left, left


def with_checks(mods: dict[str, Module], more: dict[str, list[dict]]) -> dict[str, Module]:
    """The modules with these checks added to their own (those an app set brings)."""
    out = ModuleMap(mods)
    for key, checks in more.items():
        if checks and key in out:
            out[key] = out[key].model_copy(update={"checks": [*out[key].checks, *checks]})
    return out


def render_checks(mod: Module, given: dict, vm: dict, facts: dict) -> tuple[list[dict], list[tuple[str, str]]]:
    """(the module's service checks for this machine, [(name, why it cannot be asked)]). Secret inputs do not
    exist here, and a value that refers to a secret is refused: checks are stored and shown as they are."""
    env = make_env(None)
    inputs = {k: v for k, v in resolve_inputs(mod, given, {}).items() if mod.inputs[k].type != "secret"}
    ctx = {"inputs": inputs, "vm": vm, "facts": facts, "registered": {}, **NicResolver(vm, facts).helpers()}
    out: list[dict] = []
    bad: list[tuple[str, str]] = []
    names: set[str] = set()
    for raw in mod.checks:
        label = check_label(raw)
        try:
            loop = raw.get("loop")
            items = [None] if loop is None else \
                list((render_value(env, loop, ctx) if isinstance(loop, str) else loop) or [])
            for item in items:
                local = {**ctx, "item": item}
                cond = raw.get("when", True)
                if not (cond if isinstance(cond, bool) else env.compile_expression(str(cond))(**local)):
                    continue
                spec = render_value(env, {k: v for k, v in raw.items() if k not in ("when", "loop")}, local)
                if any(SECRET_REF in t or t.startswith(VAULT_REF) for t in _strings(spec)):
                    raise CheckError("it uses an input whose value is a secret")
                if loop is not None and spec.get("name") and spec["name"] == raw.get("name"):
                    spec["name"] = f"{spec['name']} ({_item_label(item)})"
                check = normalize(spec)
                base, n = check["name"], 2
                while check["name"] in names:  # the name is the check's identity
                    check["name"], n = f"{base} #{n}", n + 1
                names.add(check["name"])
                out.append(check)
        except (TemplateError, UndefinedError, SecurityError, KeyError, TypeError, ValueError) as e:
            bad.append((label, str(e)))
    return out, bad


def _service_checks(conn: Connection, vm: dict, selections: list[tuple[str, dict]], mods: dict[str, Module],
                    res: RunResult, report: MaskingReporter, sleep: Callable[[float], None]) -> None:
    """The checks of every module that was applied, after the last one: a later module may restart or shut out
    an earlier one's service."""
    broken = {r.module for r in res.results if r.status in ("failed", "skipped")}
    order, _ = order_modules([s[0] for s in selections], mods)
    given = dict(selections)
    vm = _with_modules(vm, order)
    todo: list[tuple[str, dict]] = []
    for mid in order:
        if mid in broken:
            continue
        specs, bad = render_checks(mods[mid], given.get(mid, {}), vm, res.facts)
        for label, why in bad:
            _record(res, report, res.vm, mid, f"check: {label}", "failed", f"cannot be asked: {why}")
        res.service_checks[mid] = []
        todo += [(mid, c) for c in specs]
    if not todo:
        return
    report.log(f"… {res.vm}: {len(todo)} service check(s)")
    found = ask_all(conn, [c for _, c in todo], sleep=sleep, stop=lambda: cancelled(report.inner),
                    waiting=lambda c, r: report.log(f"… {res.vm} · {c['name']}: {r['reason']}, asking again for "
                                                    f"up to {c['wait']} s"))
    for (mid, c), got in zip(todo, found, strict=True):
        res.service_checks[mid].append({**c, **got})
        ok = got["status"] == "ok"
        _record(res, report, res.vm, mid, f"check: {c['name']}", "ok" if ok else "failed",
                "" if ok else got["reason"] if c["type"] == "command" else f"{c['target']}: {got['reason']}")


def _item_label(item: Any) -> str:
    """A loop item as a short label: lists as words, dicts by their first value."""
    if isinstance(item, list | tuple):
        text = " ".join(str(x) for x in item)
    elif isinstance(item, dict):
        text = str(next(iter(item.values()), ""))
    else:
        text = str(item)
    return text if len(text) <= 80 else text[:77] + "..."


def _record(res: RunResult, report: Reporter, vm: str, module: str, step: str, status: str, detail: str = "") -> None:
    res.results.append(StepResult(module, step, status, detail))
    mark = {"ok": "✔", "changed": "↻", "drift": "≠", "failed": "✘", "skipped": "-"}[status]
    if status != "ok":
        lines = detail.splitlines() or [""]
        first = lines[0]
        if status == "failed" and first.endswith(":") and len(lines) > 1:  # the reason a command gave comes last
            first += f" {lines[-1].strip()[:300]}"
        report.log(f"{mark} {vm} · {module} · {step}" + (f": {first}" if first else ""))
    report.event("task", vm=vm, module=module, step=step, status=status, detail=detail)


PREVIEW_FACTS: dict[str, Any] = {"os_id": "ubuntu", "os_version": "24.04", "codename": "noble", "arch": "amd64",
                                 "cpus": 0, "memory_mb": 0, "interfaces": []}


def plan_lines(mod: Module, inputs: dict, vm: dict) -> list[str]:
    """Steps as they would run, for the preview in the VM editor (no guest needed)."""
    env = make_env(Path(mod.path))
    facts = {**PREVIEW_FACTS, "hostname": vm.get("name", "")}
    ctx = {"inputs": inputs, "vm": vm, "facts": facts, "registered": {}, "item": None,
           **NicResolver(vm, facts, preview=True).helpers()}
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


def check_lines(mod: Module, given: dict, vm: dict) -> list[str]:
    """The service checks that follow the steps, for the same preview."""
    if not mod.checks:
        return []
    facts = {**PREVIEW_FACTS, "hostname": vm.get("name", "")}
    checks, _ = render_checks(mod, given, vm, facts)
    return [f"  ? {c['name']}  ({c['type']} {c['target']})" for c in checks]
