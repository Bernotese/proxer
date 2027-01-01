"""Every variable in one place, read-only: settings, baseline inputs, the effective module inputs per
machine with where each value comes from, and what templates can read (``vm.*``, ``facts.*``).

Secret values never leave this module: a secret input is reported as set or unset and where it is
stored, nothing more.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import yamlcache
from .engine.appsets import APP_SECRETS
from .engine.modules import BUILTIN_IDS, Module, base_id, check_inputs, order_modules, secret_refs
from .models import Baseline, Host, Machine, ModuleSelection, Settings
from .store import BASELINE_SECRETS, VAULT_REF, Store, input_secret_name

SETTINGS_HELP: dict[str, str] = {
    "proxmox_endpoint": "Proxmox VE API URL; the token is bound to it",
    "proxmox_insecure": "Skip TLS verification while no CA is pinned",
    "default_node": "Node for machines and images without their own",
    "default_storage": "Disk storage for machines without their own",
    "default_bridge": "Network bridge for NICs without their own",
    "default_ssh_keys": "SSH keys of a machine that has none of its own, next to Proxer's key",
    "proxer_storage": "Directory storage for snippets and imported images",
    "storage_mount": "Where proxer_storage is mounted in the container (set by the installer)",
    "template_vmid_min": "Lowest VM ID for built templates",
    "template_vmid_max": "Highest VM ID for built templates",
    "drift_interval_min": "Minutes between drift checks (0 = off)",
    "connection_check_interval_min": "Minutes between checks of the connections (0 = off)",
    "sizing_interval_min": "Minutes between looks at the memory of the machines, for the page Optimization (0 = off)",
    "parallel_machines": "Machines a run that only reads works on at once (1 = one after the other)",
    "parallel_runs": "Runs that may go at the same time when they cannot meet (1 = one at a time)",
    "default_image": "Image of a machine that names none (new machines start with it)",
    "templates": "Static templates that already exist on Proxmox",
}

# What module templates and `when:` expressions can read besides `inputs`.
FACTS: list[dict[str, str]] = [
    {"key": "facts.os_id", "type": "string", "help": "Distribution id from /etc/os-release, e.g. ubuntu, debian"},
    {"key": "facts.os_version", "type": "string", "help": "VERSION_ID, e.g. 24.04 or 12"},
    {"key": "facts.codename", "type": "string", "help": "VERSION_CODENAME, e.g. noble or bookworm"},
    {"key": "facts.arch", "type": "string", "help": "dpkg architecture, e.g. amd64 or arm64"},
    {"key": "facts.hostname", "type": "string", "help": "Hostname of the guest"},
    {"key": "facts.cpus", "type": "int", "help": "Number of CPUs (nproc)"},
    {"key": "facts.memory_mb", "type": "int", "help": "Total memory in MiB"},
]
CONTEXT: list[dict[str, str]] = [
    {"key": "inputs.<name>", "type": "any", "help": "The module's resolved input values (see the tables)"},
    {"key": "vm.<field>", "type": "any", "help": "The machine spec (vms/ or hosts/<name>.yaml) plus vm.address"},
    {"key": "vm.kind", "type": "string", "help": "vm, container, or host for a physical machine"},
    {"key": "vm.address", "type": "string", "help": "The address Proxer reaches the guest on"},
    {"key": "registered.<name>", "type": "bool", "help": "True when a step with `register: <name>` changed something"},
    {"key": "item", "type": "any", "help": "The current element inside a step with `loop:`"},
]

SECRET_REF_RE = re.compile(r"""secret\(\s*['"]([a-z0-9][a-z0-9._/-]{0,127})['"]""")


def _flatten(prefix: str, value: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(value, dict) and value:
        for k, v in value.items():
            _flatten(f"{prefix}.{k}", v, out)
    elif isinstance(value, list) and value and all(isinstance(x, dict) for x in value):
        for i, v in enumerate(value):
            _flatten(f"{prefix}[{i}]", v, out)
    else:
        out.append({"key": prefix, "value": value})


def module_texts(mod: Module) -> list[str]:
    """Every string of a module that can hold an expression: the values of module.yaml (parsed, so YAML
    quoting does not hide a name) and its templates."""
    folder = Path(mod.path) if mod.path else None
    texts: list[str] = []
    for p in [folder / "module.yaml", *sorted((folder / "templates").glob("*"))] if folder and folder.is_dir() else []:
        try:
            if not p.is_file() or p.stat().st_size > 256 * 1024:
                continue
            text = p.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        texts.extend(yaml_strings(text) if p.name == "module.yaml" else [text])
    return texts


def yaml_strings(text: str) -> list[str]:
    """The string values of a YAML document (the text itself when it does not parse)."""
    import yaml

    def walk(v: Any) -> list[str]:
        if isinstance(v, str):
            return [v]
        if isinstance(v, list):
            return [s for x in v for s in walk(x)]
        if isinstance(v, dict):
            return [s for x in v.values() for s in walk(x)]
        return []

    try:
        return walk(yamlcache.load(text))
    except yaml.YAMLError:
        return [text]


def vault_refs(mod: Module) -> list[str]:
    """Names a module reads from the secret store with ``secret('name')`` (module.yaml and templates)."""
    return sorted({m for t in module_texts(mod) for m in SECRET_REF_RE.findall(t)})


def _templated(v: Any) -> bool:
    return isinstance(v, str) and ("{{" in v or "{%" in v)


def _inputs(mod: Module, given: dict[str, Any], given_source: str, scope: str,
            exists: Callable[[str], bool]) -> list[dict[str, Any]]:
    """Each input of ``mod`` with its effective value and source. ``given_source``: who wrote ``given``
    (machine or baseline); ``scope``: whose stored secret inputs the module gets (the VM's name for its own
    modules, ``_baseline`` for baseline ones, as in Store.run_secrets). ``exists``: whether a vault entry
    exists (metadata only, no value is read)."""
    rows = []
    for key, spec in mod.inputs.items():
        row: dict[str, Any] = {
            "key": key, "label": spec.label or key, "type": spec.type, "required": spec.required,
            "help": spec.help, "expr": f"{{{{ inputs.{key} }}}}", "secret": spec.type == "secret",
        }
        if spec.type == "secret":
            own = input_secret_name(scope, mod.id, key)
            g = given.get(key)
            entry = ""
            if isinstance(g, str) and g.startswith(VAULT_REF):
                entry = g[len(VAULT_REF):]
                source, stored, is_set = given_source, f"vault: {entry}", exists(entry)
            elif exists(own):
                entry = own
                source, stored, is_set = given_source, f"vault: {entry}", True
            elif refs := secret_refs(g):  # ${secret:<name>}, maybe with text around it
                entry = next((r["name"] for r in refs if exists(r["name"])), "")
                source, is_set = given_source, all(r["generate"] or exists(r["name"]) for r in refs)
                stored = "vault: " + ", ".join(
                    r["name"] + ("" if exists(r["name"]) or not r["generate"] else " (the first run generates it)")
                    for r in refs)
            elif g:
                source, stored, is_set = given_source, "spec file (move it to the secret store)", True
            elif spec.default not in (None, ""):
                source, stored, is_set = "default", "module.yaml", True
            else:
                source, stored, is_set = "unset", "", False
            row.update(value=None, set=is_set, source=source if is_set else "unset", stored=stored,
                       secret_key=f"{mod.id}/{key}", vault_entry=entry, default=None, templated=False)
        else:
            if key in given:
                value, source = given[key], given_source
            else:
                value, source = spec.default, "default"
            row.update(value=value, source=source, default=spec.default, templated=_templated(value),
                       differs=key in given and given[key] != spec.default)
        empty = row.get("value") in (None, "", []) if not row["secret"] else not row["set"]
        row["missing"] = bool(spec.required and empty)
        rows.append(row)
    return rows


def collect(store: Store) -> dict[str, Any]:
    mods = store.modules()
    settings: Settings = store.load_settings()
    baseline: Baseline = store.load_baseline()
    # Names only (vault metadata): no secret value is decrypted for this view.
    entries = {e["name"] for e in store.vault.list()}
    exists = entries.__contains__
    base_keys = set(store.secret_keys(BASELINE_SECRETS))
    drift: dict[tuple[str, str], int] = {}
    for it in store.load_drift().get("items", []):
        if it.get("level") == "guest" and it.get("module"):
            k = (str(it.get("vm")), str(it["module"]))
            drift[k] = drift.get(k, 0) + 1

    base_ids = {m.key for m in baseline.modules}
    def selection(sel: ModuleSelection | tuple[str, dict, str], scope: str,
                  keys: set[str], given_source: str, vm: str | None = None) -> dict[str, Any]:
        mid, given = (sel.key, sel.inputs) if isinstance(sel, ModuleSelection) else (sel[0], sel[1])
        mod = mods.get(mid)
        out: dict[str, Any] = {"module": mid, "name": mod.name if mod else mid, "category": mod.category if mod else "",
                               "icon": mod.icon if mod else "", "exists": mod is not None}
        if not mod:
            out.update(inputs=[], errors=[f"module '{mid}' does not exist"], vault_refs=[])
            return out
        out["inputs"] = _inputs(mod, given or {}, given_source, scope, exists)
        out["errors"] = check_inputs(mod, dict(given or {}), keys)
        out["vault_refs"] = vault_refs(mod)
        if vm is not None:
            out["drift"] = drift.get((vm, mid), 0)
        return out

    settings_rows = [{"key": k, "value": v, "help": SETTINGS_HELP.get(k, "")}
                     for k, v in settings.model_dump(mode="json").items()]

    base_out = {
        "enabled": baseline.enabled, "exclude": baseline.exclude,
        "modules": [selection(s, BASELINE_SECRETS, base_keys, "baseline") for s in baseline.modules],
    }

    machines = []
    for vm in store.list_machines():
        vm_keys = set(store.secret_keys(vm.name))
        gets_baseline = baseline.enabled and vm.baseline and vm.name not in baseline.exclude
        why = "" if gets_baseline else "baseline is off" if not baseline.enabled else \
            "opted out (baseline: false)" if not vm.baseline else "excluded in baseline.yaml"
        mods_out = []
        for mid, given, origin in store.selections(vm, baseline):
            if base_id(mid) in BUILTIN_IDS:  # the area Users has no values to look up
                continue
            # A module from the baseline gets the baseline's values; one the VM lists gets the VM's only.
            # Secrets too: a baseline module gets the baseline's stored secrets, the VM's own modules its own.
            if origin == "baseline":
                entry = selection((mid, given, origin), BASELINE_SECRETS, base_keys, "baseline", vm=vm.name)
            elif origin.startswith("app:"):  # its secrets are references in the inputs
                entry = selection((mid, given, origin), APP_SECRETS + origin[4:], set(), "app", vm=vm.name)
            else:
                entry = selection((mid, given, origin), vm.name, vm_keys, "machine", vm=vm.name)
            entry["origin"] = origin
            entry["overrides_baseline"] = origin == "vm" and gets_baseline and mid in base_ids
            mods_out.append(entry)
        props: list[dict[str, Any]] = []
        _flatten("vm", _vm_context(vm, store), props)
        _, warnings = order_modules([m["module"] for m in mods_out], mods)
        machines.append({"name": vm.name, "description": vm.description, "baseline": gets_baseline,
                         "baseline_note": why, "modules": mods_out, "warnings": warnings, "vm": props})

    return {"settings": settings_rows, "baseline": base_out, "machines": machines,
            "context": CONTEXT, "facts": FACTS}


def _vm_context(vm: Machine, store: Store) -> dict[str, Any]:
    """What modules see as ``vm`` (engine/service.py passes the spec plus ``address``)."""
    out = store.load_outputs().get(vm.name) or {}
    data = vm.model_dump(mode="json")
    data["kind"] = "host" if isinstance(vm, Host) else vm.type
    if isinstance(vm, Host):
        data.pop("modules", None)
        return data
    data.pop("modules", None)  # shown in the module tables instead
    nets = data.get("networks") or [data.get("network") or {}]
    first = nets[0] if nets else {}
    static = first.get("mode") == "static" and first.get("address")
    data["address"] = str(first["address"]).split("/")[0] if static else out.get("ipv4")
    return data
