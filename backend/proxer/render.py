"""Turns the desired state (Settings + VMs) into Terraform and Ansible files.

Rendering is deterministic: the same spec always produces byte-identical files, so
`git diff` on the workspace shows exactly what a change in the UI did.
"""
from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .catalog import CATALOG_DIR, App, load_catalog
from .models import VM, Settings

HEADER = "# Managed by Proxer. Changes here are overwritten; edit vms/*.yaml or use the UI.\n"


def hcl(value: Any) -> str:
    """Render a Python value as an HCL literal (JSON is a subset of HCL expressions, minus ${})."""
    return json.dumps(value).replace("${", "$${").replace("%{", "%%{")


_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    undefined=StrictUndefined,
    keep_trailing_newline=True,
    trim_blocks=False,
)
_env.filters["hcl"] = hcl


_ASSIGN = re.compile(r"^(\s*)([A-Za-z_][A-Za-z0-9_-]*)\s*=\s(.*)$")


def align_hcl(text: str) -> str:
    """Align `=` in runs of single-line attributes, like `terraform fmt` does."""
    lines = text.split("\n")
    out: list[str] = []
    run: list[tuple[str, str, str]] = []

    def flush() -> None:
        width = max((len(k) for _, k, _ in run), default=0)
        out.extend(f"{ind}{k.ljust(width)} = {v}" for ind, k, v in run)
        run.clear()

    for line in lines:
        m = _ASSIGN.match(line)
        if m and not m.group(3).rstrip().endswith(("{", "[", "(")) and (not run or run[0][0] == m.group(1)):
            run.append((m.group(1), m.group(2), m.group(3)))
            continue
        flush()
        m2 = _ASSIGN.match(line)
        if m2 and not m2.group(3).rstrip().endswith(("{", "[", "(")):
            run.append((m2.group(1), m2.group(2), m2.group(3)))
        else:
            out.append(line)
    flush()
    return "\n".join(out)


class _IndentDumper(yaml.SafeDumper):
    """Indent list items under their key, as yamllint / ansible-lint expect."""

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        return super().increase_indent(flow, False)


def _yaml(data: Any) -> str:
    return "---\n" + HEADER + yaml.dump(data, Dumper=_IndentDumper, sort_keys=False, allow_unicode=True)


def _render_tf(name: str, **ctx: Any) -> str:
    return align_hcl(_env.get_template(name).render(**ctx))


@dataclass
class RenderedVM:
    terraform: str
    host_vars: str


class UnknownTemplate(ValueError):
    pass


def vm_ssh_keys(vm: VM, s: Settings, proxer_key: str | None = None) -> list[str]:
    """The VM's own keys (or the defaults), plus Proxer's key so Ansible can always log in."""
    keys = list(vm.ssh_keys or s.default_ssh_keys)
    if proxer_key:
        keys.append(proxer_key)
    seen: set[str] = set()
    out = []
    for k in (k.strip() for k in keys):
        ident = " ".join(k.split()[:2])  # ignore the comment when comparing
        if k and ident not in seen:
            seen.add(ident)
            out.append(k)
    return out


def render_vm(vm: VM, s: Settings, proxer_key: str | None = None) -> RenderedVM:
    template = s.templates.get(vm.template)
    if template is None:
        raise UnknownTemplate(f"VM {vm.name}: unknown template '{vm.template}'")
    tf = _render_tf("vm.tf.j2",
        vm=vm,
        node=vm.node or s.default_node,
        storage=vm.disk.storage or s.default_storage,
        bridge=vm.network.bridge or s.default_bridge,
        template=template,
        tags=sorted({"proxer", *vm.tags}),
        ssh_keys=vm_ssh_keys(vm, s, proxer_key),
    )
    return RenderedVM(terraform=tf, host_vars=_yaml(host_vars(vm, s)))


def host_vars(vm: VM, s: Settings) -> dict[str, Any]:
    catalog = load_catalog()
    hv: dict[str, Any] = {"ansible_user": vm.user or s.ansible_user, "proxer_apps": [a.id for a in vm.apps]}
    for sel in vm.apps:
        app = catalog.get(sel.id)
        if app:
            hv.update(app.resolved_vars(sel.vars))
    return hv


def inventory(vms: list[VM], outputs: dict[str, Any]) -> dict[str, Any]:
    """Static IPs come from the spec; DHCP addresses from the last `terraform output`."""
    hosts: dict[str, Any] = {}
    for vm in vms:
        if vm.network.mode == "static" and vm.network.address:
            addr = vm.network.address.split("/")[0]
        else:
            addr = (outputs.get(vm.name) or {}).get("ipv4")
        hosts[vm.name] = {"ansible_host": addr} if addr else {}
    groups: dict[str, Any] = {}
    for vm in vms:
        for tag in vm.tags:
            groups.setdefault(tag.replace("-", "_"), {"hosts": {}})["hosts"][vm.name] = None
    return {"all": {"hosts": hosts, "children": groups}}


def playbook(apps: list[App]) -> list[dict[str, Any]]:
    plays: list[dict[str, Any]] = [
        {
            "name": "Wait for hosts",
            "hosts": "all",
            "gather_facts": False,
            "tasks": [
                {"name": "Wait for SSH", "ansible.builtin.wait_for_connection": {"timeout": 300}},
                {
                    # Fresh clones run apt in cloud-init; roles would otherwise fight over the dpkg lock.
                    "name": "Wait for cloud-init to finish",
                    "ansible.builtin.command": "cloud-init status --wait",
                    "register": "proxer_cloud_init",
                    "changed_when": False,
                    "failed_when": "proxer_cloud_init.rc not in [0, 2]",
                },
            ],
        }
    ]
    for app in apps:
        plays.append({
            "name": app.name,
            "hosts": "all",
            "become": True,
            "tasks": [{
                "name": f"Apply {app.name}",
                "ansible.builtin.include_role": {"name": app.role},
                "when": f"'{app.id}' in proxer_apps",
            }],
        })
    return plays


def render_workspace(
    root: Path,
    s: Settings,
    vms: list[VM],
    outputs: dict[str, Any] | None = None,
    secrets: dict[str, dict[str, Any]] | None = None,
    proxer_key: str | None = None,
) -> list[str]:
    """Write all generated files. Returns the list of written paths (relative)."""
    outputs = outputs or {}
    secrets = secrets or {}
    catalog = load_catalog()
    tf_dir, an_dir = root / "terraform", root / "ansible"
    files: dict[str, str] = {}

    files["terraform/versions.tf"] = _render_tf("versions.tf.j2", s=s)
    files["terraform/outputs.tf"] = _render_tf("outputs.tf.j2", vms=vms)
    for vm in vms:
        r = render_vm(vm, s, proxer_key)
        files[f"terraform/vm_{vm.name}.tf"] = r.terraform
        files[f"ansible/host_vars/{vm.name}.yml"] = r.host_vars

    used = sorted((catalog[i] for i in {a.id for vm in vms for a in vm.apps} if i in catalog),
                  key=lambda a: (a.order, a.id))
    files["ansible/ansible.cfg"] = _env.get_template("ansible.cfg.j2").render()
    files["ansible/inventory.yml"] = _yaml(inventory(vms, outputs))
    files["ansible/site.yml"] = _yaml(playbook(used))
    files["ansible/requirements.yml"] = _yaml({"collections": [
        {"name": "community.general"}, {"name": "community.postgresql"},
    ]})

    # Clear previously generated files so deleted VMs/apps disappear from the IaC too.
    for d in (tf_dir, an_dir / "host_vars", an_dir / "roles"):
        if d.exists():
            for p in d.iterdir():
                if p.is_file() and (p.suffix in {".tf", ".yml"}):
                    p.unlink()
                elif p.is_dir() and d.name == "roles":
                    shutil.rmtree(p)

    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)

    for app in used:
        dest = an_dir / "roles" / app.role
        shutil.copytree(CATALOG_DIR / app.id, dest, ignore=shutil.ignore_patterns("app.yaml"))
        (dest / "defaults").mkdir(exist_ok=True)
        (dest / "defaults" / "main.yml").write_text(_yaml(app.resolved_vars({})))
        files[f"ansible/roles/{app.role}/"] = ""

    # Secrets go next to host_vars but are git-ignored (see .gitignore).
    for vm in vms:
        if secrets.get(vm.name):
            d = an_dir / "host_vars" / vm.name
            d.mkdir(parents=True, exist_ok=True)
            sp = d / "secrets.yml"
            sp.write_text(_yaml(secrets[vm.name]))
            sp.chmod(0o600)
    (an_dir / "host_vars").mkdir(parents=True, exist_ok=True)
    for d in (an_dir / "host_vars").iterdir():
        if d.is_dir() and d.name not in {vm.name for vm in vms}:
            shutil.rmtree(d)
    return sorted(files)


def preview_vm(vm: VM, s: Settings, proxer_key: str | None = None) -> dict[str, str]:
    r = render_vm(vm, s, proxer_key)
    return {f"terraform/vm_{vm.name}.tf": r.terraform, f"ansible/host_vars/{vm.name}.yml": r.host_vars}
