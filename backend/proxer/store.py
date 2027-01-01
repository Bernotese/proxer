"""The workspace: a git repository that holds the whole desired state as YAML.

    proxer.yaml        settings
    vms/<name>.yaml    VMs
    images/<id>.yaml   OS images that become templates
    modules/<id>/      modules: installed from the hub (docs/hub.md) or written here
    baseline.yaml      modules every machine gets
    energy.yaml        the price of electricity and which plug measures what (no file: nothing)
    dashboard.yaml     what somebody arranged on the dashboard of the services (no file: nothing)
    jobs/<id>.yaml     job definitions: pipelines of stages and steps, with triggers and notifications
    integrations/<id>.yaml  connections to external applications (DNS servers, ...)
    subnets/<id>.yaml  networks and the address ranges Proxer assigns from
    apps/<id>.yaml     apps: an app set on a machine, with the answers to its questions
    sets/<id>/<version>/  the app sets they are made from
    AGENTS.md          how the files fit together (for people and AIs); rewritten on start
    .proxer/           runtime data, git-ignored: jobs, drift, secrets, addresses, SSH state
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from . import yamlcache
from .engine import appsets, appupdate
from .engine.appsets import AppSetError, LoadedSet, load_set, secret_name
from .engine.modules import (
    AI_MODULE,
    OWN_USERS,
    SECRET_REF,
    SEMVER_RE,
    USERS_MODULE,
    Module,
    load_modules,
    version_tuple,
)
from .engine.sizing import SizingState
from .engine.space import SpaceState
from .grants import Grants
from .models import (
    BASELINE_MODULES,
    GONE_JOB_FIELDS,
    GONE_SETTINGS,
    ID_RE,
    INSTANCE_RE,
    LEGACY_BASELINE_MODULES,
    LEGACY_DEFAULT_IMAGE,
    NAME_RE,
    VM,
    App,
    Baseline,
    Certificate,
    Dashboard,
    Disk,
    DiskLayout,
    EnergyConfig,
    Host,
    HostScope,
    Image,
    ImageVMDefaults,
    Integration,
    JobDef,
    LoginUser,
    Machine,
    ModuleSelection,
    PipelineStep,
    Settings,
    Stage,
    Subnet,
    Triggers,
    gone_fields,
)
from .statefile import load_json
from .vault import Vault, VaultError

GITIGNORE = """\
# Managed by Proxer
.proxer/
"""

AGENTS_MD = Path(__file__).parent / "AGENTS.workspace.md"
HUB_MIGRATED = "hub-migrated"  # in .proxer/: migrate_hub() ran for this workspace (or it was created without modules)
BASELINE_SECRETS = "_baseline"  # scope of the baseline's secret inputs (VM names start with a letter)
INPUTS_PREFIX = "inputs/"  # vault entries of secret module inputs: inputs/<vm or _baseline>/<module id>/<key>
VAULT_REF = "vault:"  # a secret input with the value vault:<name> uses that vault entry
JOB_SECRETS = "_job."  # + job id: scope of the secret inputs of a job's own module lists
COMMIT_RE = re.compile(r"^[0-9a-f]{4,40}\Z")  # a commit hash, short or full: the only way to name a commit
# Limits of Store.commit_detail(): files that get a diff, lines per file, characters of all diffs together.
DIFF_MAX_FILES, DIFF_MAX_LINES, DIFF_MAX_BYTES = 50, 400, 256 * 1024
PENDING_COMMITS = "pending-commits.json"  # in .proxer/: changes that are saved but not committed yet
log = logging.getLogger(__name__)
_BOOL = TypeAdapter(bool)
FILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")


class _OldSchedule(BaseModel):
    """One entry of schedules.yaml (Proxer 0.3). Only read by Store.migrate_schedules()."""
    id: str
    cron: str
    action: Literal["image-build", "drift", "configure", "apply", "backup", "updates", "upgrade"]
    target: str | None = None  # image id for image-build, VM name for the others (empty = all)
    enabled: bool = True
    options: dict[str, Any] = Field(default_factory=dict)


# Store.planned(): per request, never seen by a run or by another request
_PLANNED: ContextVar[VM | None] = ContextVar("planned_machine", default=None)


class Store:
    def __init__(self, root: Path, vault: Vault | None = None):
        self.root = root
        self.vms_dir = root / "vms"
        self.hosts_dir = root / "hosts"
        self.images_dir = root / "images"
        self.modules_dir = root / "modules"
        self.jobs_dir = root / "jobs"
        self.integrations_dir = root / "integrations"
        self.certificates_dir = root / "certificates"
        self.subnets_dir = root / "subnets"
        self.apps_dir = root / "apps"
        self.sets_dir = root / "sets"
        self.state_dir = root / ".proxer"  # runtime data, not committed
        # Read-modify-write of secrets.yml, outputs.json, updates.json and VM files: API requests run in
        # parallel threads (security review #18).
        self.lock = threading.RLock()
        # Called after every commit, whichever way it was made (see _git): the git remote pushes then.
        # Must not block or raise.
        self.on_commit: Callable[[], None] | None = None
        self.catching_up = False  # the commit being made is an earlier change's, not the caller's
        if vault is None:
            from . import config

            vault = Vault(self.state_dir / "vault.enc", config.VAULT_KEY_FILE)
        self.vault = vault
        self.grants = Grants(self)

    # --- setup -----------------------------------------------------------
    def init(self) -> None:
        # A new workspace starts empty: no modules, no images, an empty baseline, no default image. All of
        # them come from the hub (docs/hub.md). One that exists keeps what it had up to 0.12.
        fresh = not (self.root / "proxer.yaml").exists()
        self.root.mkdir(parents=True, exist_ok=True)
        for d in (self.vms_dir, self.images_dir, self.modules_dir, self.jobs_dir, self.state_dir):
            d.mkdir(exist_ok=True)
        if not (self.root / "proxer.yaml").exists():
            self.save_settings(Settings(), commit=False)
        if not (self.root / "baseline.yaml").exists():
            # An older workspace without the file had the seven modules of its time by default: it keeps them.
            ids = BASELINE_MODULES if fresh else LEGACY_BASELINE_MODULES
            _write_yaml(self.root / "baseline.yaml", Baseline(modules=[ModuleSelection(id=i) for i in ids])
                        .model_dump(mode="json", exclude_none=True))
        for d in (self.modules_dir, self.jobs_dir, self.integrations_dir, self.hosts_dir):
            d.mkdir(exist_ok=True)
            keep = d / ".gitkeep"
            if not keep.exists():
                keep.write_text("")
        gi = self.root / ".gitignore"
        if not gi.exists():
            gi.write_text(GITIGNORE)
        if AGENTS_MD.exists():
            (self.root / "AGENTS.md").write_text(AGENTS_MD.read_text())
        if not (self.root / ".git").exists():
            self._git("init", "-q", "-b", "main")
            self.commit("proxer: initialize workspace")
        self.warn_old_discord()  # first: a migration could write the file without the fields
        self.migrate_schedules()
        self.migrate_job_replace()
        self.migrate_default_image()
        self.migrate_default_layout()
        self.migrate_split_modules()
        # After the migrations that change which modules the workspace names, before the one that reads the
        # modules (migrate_secret_names).
        self.migrate_hub(fresh)
        self.migrate_secrets()
        self.migrate_secret_names()
        if self.vault.path.exists() or self.vault.key_file.exists():  # no secret store yet: the server makes it first
            self.grants.load()  # the first start with approvals: what the workspace holds is approved

    def migrate_hub(self, fresh: bool = False) -> dict[str, list[str]] | None:
        """Up to 0.12 the modules were part of Proxer and five images were written into every workspace.
        Now both come from a hub (docs/hub.md, section 7). Once per workspace, without network, from the
        snapshot inside Proxer, in one commit:

        - every module the workspace names (machines, physical hosts, the baseline, job definitions, the
          ``vm_defaults`` of images) that has no folder ``modules/<id>/`` is unpacked there, unchanged, and
          recorded in hub.lock.yaml;
        - a folder that exists is not touched: with an id of the snapshot it is recorded too, so the hub
          shows it as changed here (or as unchanged when it is identical);
        - images stay as they are, the ones the snapshot has are recorded;
        - a baseline.yaml without ``modules`` gets the list it had by default written out.

        What the installation does stays the same. Entries hub.lock.yaml has already are kept: that file may
        exist before this ran (a hub action of a Proxer that still carried the modules), so the marker
        ``.proxer/hub-migrated`` says whether it did, not the file. A new workspace only gets the marker.
        Returns what was done (``copied``, ``recorded``, ``images``, ``failed``), None when there was nothing
        to do. When a module could not be copied, the rest is done and the next start tries again."""
        marker = self.state_dir / HUB_MIGRATED
        if marker.exists():
            return None
        if fresh:
            marker.write_text("new workspace\n")
            return None
        from .hub import (  # hub.py imports this module
            BUNDLED,
            HubError,
            copy_snapshot_module,
            read_lock,
            snapshot_image_entry,
            snapshot_index,
            snapshot_module_entry,
            tree_hash,
            write_lock,
        )

        index = snapshot_index()
        if index is None:
            log.error("the hub snapshot inside Proxer does not read: the modules this workspace uses were not "
                      "copied into it; the next start tries again")
            return None
        done: dict[str, list[str]] = {"copied": [], "recorded": [], "images": [], "failed": []}
        with self.lock:
            self._baseline_keeps_its_modules()
            lock = read_lock(self.root)
            known = {*index["modules"], *index["retired"]}
            for mid in sorted(self._named_modules() & known):
                if (self.modules_dir / mid).exists():
                    continue
                try:
                    lock["modules"][mid] = copy_snapshot_module(self.root, mid)
                    done["copied"].append(mid)
                except (HubError, OSError) as e:
                    log.error("module %s could not be copied from the hub snapshot: %s", mid,
                              str(e).splitlines()[0][:200])
                    done["failed"].append(mid)
            own = sorted(d.name for d in self.modules_dir.iterdir() if (d / "module.yaml").exists())
            # approvals for the modules Proxer carried go on for their copies (also after a start that stopped
            # half way: what counts is that the files are those of the snapshot)
            self.grants.adopt_builtin({m for m in own if (e := lock["modules"].get(m)) and e["source"] == BUNDLED
                                       and e["sha256"] == tree_hash(self.modules_dir / m)})
            for mid in own:
                if mid in known and mid not in lock["modules"]:
                    try:
                        entry = snapshot_module_entry(mid)
                    except (HubError, OSError) as e:
                        log.warning("module %s: its version in the hub snapshot does not read (%s)", mid,
                                    type(e).__name__)
                        continue
                    if entry:
                        lock["modules"][mid] = entry
                        done["recorded"].append(mid)
            for f in sorted(self.images_dir.glob("*.yaml")):
                entry = snapshot_image_entry(f.stem) if f.stem not in lock["images"] else None
                if entry:
                    lock["images"][f.stem] = entry
                    done["images"].append(f.stem)
            if lock["modules"] or lock["images"]:
                write_lock(self.root, lock)
            self.commit("proxer: modules and images come from the hub"
                        + (f" (copied into the workspace: {', '.join(done['copied'])})" if done["copied"] else ""))
            if not done["failed"]:
                marker.write_text("migrated\n")
        log.info("hub migration: %d modules copied into the workspace, %d existing ones and %d images recorded"
                 "%s", len(done["copied"]), len(done["recorded"]), len(done["images"]),
                 f", {len(done['failed'])} failed" if done["failed"] else "")
        return done

    def _baseline_keeps_its_modules(self) -> None:
        """Up to 0.12 a baseline.yaml without ``modules`` meant the seven modules of the base setup. Now it
        would mean none, so the list is written out."""
        p = self.root / "baseline.yaml"
        try:
            data = yamlcache.load(p.read_text()) if p.exists() else None
        except (yaml.YAMLError, OSError):
            return  # a file that does not load stays as it is
        if data is None and p.exists():
            data = {}
        if isinstance(data, dict) and "modules" not in data:
            _write_yaml(p, {**data, "modules": [{"id": i} for i in LEGACY_BASELINE_MODULES]})

    def _named_modules(self) -> set[str]:
        """Every module id a file of the workspace names: machines, physical hosts, the baseline, the module
        lists of job definitions, the ``vm_defaults`` of images. Read from the raw YAML, so a file that
        does not fit its model still counts; one that is not YAML is skipped."""
        def load(path: Path) -> Any:
            try:
                return yamlcache.load(path.read_text())
            except (yaml.YAMLError, OSError, UnicodeDecodeError):
                return None

        def ids(entries: Any) -> set[str]:
            out = set()
            for e in entries if isinstance(entries, list) else []:
                mid = e.get("id") if isinstance(e, dict) else e
                if isinstance(mid, str):
                    out.add(mid)
            return out

        named: set[str] = set()
        files = [*self.vms_dir.glob("*.yaml"), *self.hosts_dir.glob("*.yaml"), self.root / "baseline.yaml"]
        for f in files:
            data = load(f) if f.exists() else None
            if isinstance(data, dict):
                named |= ids(data.get("modules"))
        for f in self.jobs_dir.glob("*.yaml"):
            data = load(f)
            for stage in (data.get("stages") if isinstance(data, dict) else None) or []:
                for step in (stage.get("steps") if isinstance(stage, dict) else None) or []:
                    if isinstance(step, dict):
                        named |= ids(step.get("modules"))
        for f in self.images_dir.glob("*.yaml"):
            data = load(f)
            defaults = data.get("vm_defaults") if isinstance(data, dict) else None
            if isinstance(defaults, dict):
                named |= ids(defaults.get("modules"))
        return named

    def migrate_secrets(self) -> int:
        """Move .proxer/secrets.yml (Proxer up to 0.3) into the vault; the file is removed once every
        value reads back from the vault. Returns the number of values moved."""
        p = self.state_dir / "secrets.yml"
        if not p.exists():
            return 0
        with self.lock:
            old = yamlcache.parse(p.read_text()) or {}  # secrets: nothing of them is kept
            items = {f"{INPUTS_PREFIX}{scope}/{key}": str(v) for scope, keys in old.items()
                     if isinstance(keys, dict) for key, v in keys.items() if v not in (None, "")}
            self.vault.put_many(items, kind="password", source="migration",
                                description="secret module input (moved from secrets.yml)")
            stored = self.vault.values(INPUTS_PREFIX)
            if any(stored.get(n) != v for n, v in items.items()):
                raise VaultError("moving secrets.yml into the vault failed; secrets.yml is kept")
            p.unlink()
        return len(items)

    def migrate_secret_names(self) -> int:
        """Proxer 0.4.0 named secret inputs inputs/<scope>/<module>_<key>, where different modules and keys
        could give the same name. Rename each to inputs/<scope>/<module id>/<key> when exactly one secret
        input of the modules in that scope matches; ambiguous or unknown ones stay (and are not used)."""
        flat = [e["name"] for e in self.vault.list(INPUTS_PREFIX) if e["name"].count("/") == 2]
        if not flat:
            return 0
        mods = self.modules()
        baseline = self.load_baseline()
        moved = 0
        for name in flat:
            scope, key = name[len(INPUTS_PREFIX):].split("/", 1)
            vm = self.get_machine(scope) if scope != BASELINE_SECRETS else None
            in_scope = {m.key for m in (baseline.modules if scope == BASELINE_SECRETS else vm.modules if vm else [])}
            hits = [(m.id, k) for m in mods.values() for k, spec in m.inputs.items()
                    if spec.type == "secret" and m.secret_key(k) == key]
            own = [h for h in hits if h[0] in in_scope]
            hit = own[0] if len(own) == 1 else hits[0] if len(hits) == 1 and not own else None
            if hit and self.vault.rename(name, input_secret_name(scope, *hit), source="migration"):
                moved += 1
        return moved

    # --- settings --------------------------------------------------------
    def load_settings(self) -> Settings:
        data = yamlcache.load((self.root / "proxer.yaml").read_text()) or {}
        return Settings(**data)

    def save_settings(self, s: Settings, commit: bool = True) -> None:
        _write_yaml(self.root / "proxer.yaml", s.model_dump(mode="json"))
        if commit:
            self.commit("proxer: update settings")

    # --- modules -----------------------------------------------------------
    def modules(self) -> dict[str, Module]:
        return load_modules(self.modules_dir)

    def save_module(self, module_id: str, yaml_text: str, templates: dict[str, str] | None,
                    files: dict[str, str] | None) -> Path:
        """Write modules/<id>/. ``templates``/``files`` replace those folders when given (None keeps them)."""
        folder = self.modules_dir / module_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "module.yaml").write_text(yaml_text if yaml_text.endswith("\n") else yaml_text + "\n")
        for sub, content in (("templates", templates), ("files", files)):
            if content is None:
                continue
            d = folder / sub
            if d.exists():
                for old in d.iterdir():
                    # Only files the editor could show are replaced; binary and large ones stay.
                    if old.is_file() and old.name not in content and editable_file(old) is not None:
                        old.unlink()
            for fname, text in content.items():
                if not FILE_NAME_RE.match(fname):
                    raise ValueError(f"{sub}/{fname}: plain file names only (letters, digits, . _ -)")
                d.mkdir(exist_ok=True)
                (d / fname).write_text(text)
            if d.exists() and not any(d.iterdir()):
                d.rmdir()
        return folder

    def delete_module(self, module_id: str) -> bool:
        folder = self.modules_dir / module_id
        if not (folder / "module.yaml").exists():
            return False
        shutil.rmtree(folder)
        return True

    # --- baseline ------------------------------------------------------------
    def load_baseline(self) -> Baseline:
        p = self.root / "baseline.yaml"
        if not p.exists():
            return Baseline(enabled=False, modules=[])
        return Baseline(**(yamlcache.load(p.read_text()) or {}))

    def save_baseline(self, b: Baseline, actor: str = "user") -> None:
        """Like save_vm: secret inputs go to the vault under ``inputs/_baseline/``."""
        with self.lock:
            b = b.model_copy(deep=True)
            _drop_unknown_inputs(b.modules, self.modules())
            self._split_secrets(BASELINE_SECRETS, b.modules, actor)
            _write_yaml(self.root / "baseline.yaml", b.model_dump(mode="json", exclude_none=True))

    # --- dashboard -----------------------------------------------------------
    def load_dashboard(self) -> Dashboard:
        p = self.root / "dashboard.yaml"
        return Dashboard(**(yamlcache.load(p.read_text()) or {})) if p.exists() else Dashboard()

    def save_dashboard(self, d: Dashboard) -> None:
        _write_yaml(self.root / "dashboard.yaml", d.model_dump(mode="json", exclude_defaults=True))

    # --- energy --------------------------------------------------------------
    def load_energy(self) -> EnergyConfig:
        p = self.root / "energy.yaml"
        return EnergyConfig(**(yamlcache.load(p.read_text()) or {})) if p.exists() else EnergyConfig()

    def save_energy(self, e: EnergyConfig) -> None:
        _write_yaml(self.root / "energy.yaml", e.model_dump(mode="json", exclude_defaults=True))

    def _split_secrets(self, scope: str, selections: list, actor: str) -> None:
        """Take secret input values out of the selections and into the vault. An empty value keeps the
        stored one; a ``vault:<name>`` or ``${secret:...}`` reference stays in the spec (it is not a secret)
        and replaces it."""
        mods = self.modules()
        for sel in selections:
            mod = mods.get(sel.key)
            for key, spec in (mod.inputs.items() if mod else []):
                if spec.type != "secret":
                    continue
                name = input_secret_name(scope, sel.key, key)
                value = sel.inputs.pop(key, None)
                if isinstance(value, str) and (value.startswith(VAULT_REF) or value.startswith("${secret:")):
                    sel.inputs[key] = value
                    self.vault.delete(name, actor)
                elif value not in (None, ""):
                    self.vault.put(name, str(value), "password", f"input {key} of module {sel.key} ({scope})", actor)

    def selections(self, vm: Machine, baseline: Baseline | None = None) -> list[tuple[str, dict, str]]:
        """The modules that run on a VM: (key, inputs, 'baseline'|'vm'|'app:<id>'), baseline ones first, those of
        its apps last. The key is the module's id, or ``<id>@<instance>`` for one of several copies. An app that
        does not work out (app_problems) has no modules here. An appliance has none at all."""
        if vm.appliance:
            return []
        b = baseline if baseline is not None else self.load_baseline()
        gets = b.enabled and vm.baseline and vm.name not in b.exclude
        mine = {u.name for u in vm.users or []}
        users = [] if vm.users is None else [_users(OWN_USERS, "own", "vm", vm.users, [
            u.name for u in (b.users or [] if gets else []) if u.name not in mine])]
        own = users + [(m.key, m.inputs, "vm") for m in vm.modules]
        if vm.name == self.load_settings().ai.machine:
            own.append((AI_MODULE, {}, "vm"))
        taken = {m.key for m in vm.modules}
        for app in self.list_apps(vm.name):
            try:
                parts = self.app_modules(app).on(vm.name)
            except AppSetError:
                continue
            own += [(m.key, m.inputs, f"app:{app.id}") for m in parts if m.key not in taken]
            taken |= {m.key for m in parts}
        if not gets:
            return own
        shared = [] if b.users is None else [_users(USERS_MODULE, "baseline", "baseline", [
            u for u in b.users if u.name not in mine], sorted(mine))]
        return shared + [(m.key, m.inputs, "baseline") for m in b.modules if m.key not in taken] + own

    def run_secrets(self, vm: Machine | str, baseline: Baseline | None = None) -> dict[str, dict[str, str]]:
        """Stored secret inputs of the modules that run on a VM: {module id: {key: value}}. A module from
        the baseline gets the baseline's secrets, the VM's own modules get the VM's: nothing else (a
        disabled baseline, an excluded VM or a module the VM overrides gets no baseline secret)."""
        if isinstance(vm, str):
            found = self.get_machine(vm)
            if found is None:
                return {}
            vm = found
        stored = self.load_secrets()
        out: dict[str, dict[str, str]] = {}
        for mid, _, source in self.selections(vm, baseline):
            if source.startswith("app:"):  # they name their secrets themselves (appsets.derive)
                continue
            scope = BASELINE_SECRETS if source == "baseline" else vm.name
            mine = stored.get(scope, {}).get(mid)
            if mine:
                out[mid] = dict(mine)
        return out

    def drop_module(self, name: str, key: str, actor: str = "user") -> bool:
        """Take one module out of a machine's own list, with its stored secret inputs. False when it is not there."""
        with self.lock:
            vm = self.get_machine(name)
            if vm is None or key not in {m.key for m in vm.modules}:
                return False
            vm.modules = [m for m in vm.modules if m.key != key]
            (self.save_host if isinstance(vm, Host) else self.save_vm)(vm, actor)
            mod = self.modules().get(key)
            for k in mod.inputs if mod else []:
                self.vault.delete(input_secret_name(name, key, k), actor)
        return True

    # --- vms ---------------------------------------------------------------
    def list_vms(self) -> list[VM]:
        """Every VM spec that loads. A broken file (hand edit) is skipped, not fatal: see broken_vms()."""
        return [vm for _, vm in self.vm_files()]

    def vm_files(self) -> list[tuple[str, VM]]:
        """Every VM spec that loads, with its file (``vms/<file>.yaml``). The file's name and the name
        inside are not tied to each other after a hand edit: the plan needs both to name a conflict."""
        out = []
        for p in sorted(self.vms_dir.glob("*.yaml")):
            try:
                out.append((f"vms/{p.name}", self._read_vm(p)))
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
                continue
        return out

    def broken_vms(self) -> dict[str, str]:
        """vms/*.yaml files that do not load, with the reason."""
        bad = {}
        for p in sorted(self.vms_dir.glob("*.yaml")):
            try:
                self._read_vm(p)
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
                bad[f"vms/{p.name}"] = str(e).splitlines()[0][:200]
        return bad

    def get_vm(self, name: str) -> VM | None:
        """The VM, or None when there is no such file. Raises for a file that does not load."""
        if not NAME_RE.match(name or ""):
            return None  # never build a path from something that is not a VM name
        p = self.vms_dir / f"{name}.yaml"
        if not p.exists() and (vm := _PLANNED.get()) and vm.name == name:
            return vm.model_copy(deep=True)
        return self._read_vm(p) if p.exists() else None

    @contextmanager
    def planned(self, vm: VM) -> Iterator[None]:
        """In here ``vm`` is found by its name although it is not saved yet: for an app that is previewed or saved
        together with the machine it runs on. It is in no list, and its file counts as soon as there is one."""
        token = _PLANNED.set(vm)
        try:
            yield
        finally:
            _PLANNED.reset(token)

    def try_vm(self, name: str) -> VM | None:
        """Like get_vm, but None also for a file that does not load (see broken_vms())."""
        try:
            return self.get_vm(name)
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
            return None

    def save_vm(self, vm: VM, actor: str = "user") -> None:
        """Secret module inputs are split out into the vault so they never reach git."""
        with self.lock:
            vm = vm.model_copy(deep=True)
            _drop_unknown_inputs(vm.modules, self.modules())
            self._split_secrets(vm.name, vm.modules, actor)
            _write_yaml(self.vms_dir / f"{vm.name}.yaml", vm.model_dump(mode="json", exclude_none=True))

    def set_vmid(self, name: str, vmid: int) -> None:
        with self.lock:
            vm = self.get_vm(name)
            if vm and vm.vmid != vmid:
                vm.vmid = vmid  # as read: a file without `image` gets the default image written into it
                _write_yaml(self.vms_dir / f"{name}.yaml", vm.model_dump(mode="json", exclude_none=True))

    def load_secrets(self) -> dict[str, dict[str, dict[str, str]]]:
        """Stored secret inputs: {<vm or _baseline>: {<module id>: {<key>: value}}}."""
        out: dict[str, dict[str, dict[str, str]]] = {}
        for name, value in self.vault.values(INPUTS_PREFIX).items():
            parts = name[len(INPUTS_PREFIX):].split("/")
            if len(parts) in (3, 4):  # <scope>/<module>/<key>, or <scope>/<module>/<instance>/<key>
                out.setdefault(parts[0], {}).setdefault("@".join(parts[1:-1]), {})[parts[-1]] = value
        return out

    def secret_keys(self, name: str) -> list[str]:
        """Secret inputs stored for a VM (or ``_baseline``): ``<module id>/<key>``
        (``<module id>@<instance>/<key>`` for a copy), plus the older
        ``<module>_<key>`` form the UI still checks."""
        prefix = f"{INPUTS_PREFIX}{name}/"
        out: set[str] = set()
        for e in self.vault.list(prefix):
            rest = e["name"][len(prefix):]
            if rest.count("/") == 1:
                mid, key = rest.split("/")
                out |= {rest, f"{mid.replace('-', '_')}_{key}"}
            elif rest.count("/") == 2:
                out.add(rest.replace("/", "@", 1))
        return sorted(out)

    def delete_vm(self, name: str, actor: str = "user") -> bool:
        with self.lock:
            p = self.vms_dir / f"{name}.yaml"
            if not p.exists():
                return False
            p.unlink()
            self.forget_update(name)
            self.vault.delete_prefix(f"{INPUTS_PREFIX}{name}/", actor)
        return True

    # --- hosts (physical machines) and machines (VMs + hosts) -----------------------
    def list_hosts(self) -> list[Host]:
        """Every host that loads. A broken file is skipped: see broken_hosts()."""
        out = []
        for p in sorted(self.hosts_dir.glob("*.yaml")):
            try:
                out.append(self._read_host(p))
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
                continue
        return out

    def broken_hosts(self) -> dict[str, str]:
        """hosts/*.yaml files that do not load (or use the name of a VM), with the reason."""
        bad = {}
        for p in sorted(self.hosts_dir.glob("*.yaml")):
            try:
                self._read_host(p)
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
                bad[f"hosts/{p.name}"] = str(e).splitlines()[0][:200]
        return bad

    def get_host(self, name: str) -> Host | None:
        """The host, or None when there is no such file. Raises for a file that does not load."""
        if not NAME_RE.match(name or ""):
            return None
        p = self.hosts_dir / f"{name}.yaml"
        return self._read_host(p) if p.exists() else None

    def try_host(self, name: str) -> Host | None:
        try:
            return self.get_host(name)
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
            return None

    def _read_host(self, p: Path) -> Host:
        host = Host(**(yamlcache.load(p.read_text()) or {}))
        if host.name != p.stem:
            raise ValueError(f"name: the file is called {p.name}, the host in it {host.name}")
        if (self.vms_dir / p.name).exists():  # secrets, scopes and state go by name: one machine per name
            raise ValueError(f"name: there is a VM named {host.name} as well")
        return host

    def save_host(self, host: Host, actor: str = "user") -> None:
        """Like save_vm: secret module inputs go to the vault."""
        with self.lock:
            host = host.model_copy(deep=True)
            _drop_unknown_inputs(host.modules, self.modules())
            self._split_secrets(host.name, host.modules, actor)
            _write_yaml(self.hosts_dir / f"{host.name}.yaml", host.model_dump(mode="json", exclude_none=True))

    def delete_host(self, name: str, actor: str = "user") -> bool:
        with self.lock:
            p = self.hosts_dir / f"{name}.yaml"
            if not NAME_RE.match(name or "") or not p.exists():
                return False
            p.unlink()
            self.forget_update(name)
            self.save_host_state(name, None)
            self.save_analysis(name, None)
            self.vault.delete_prefix(f"{INPUTS_PREFIX}{name}/", actor)
        return True

    def load_host_states(self) -> dict:
        """Result of the connection checks: {host: {connected, endpoint, checked, ok, error, facts, ...}}."""
        data = self._json("hosts.json", {})
        return data if isinstance(data, dict) else {}

    def save_host_state(self, name: str, state: dict | None) -> None:
        with self.lock:
            data = self.load_host_states()
            if state is None:
                if data.pop(name, None) is None:
                    return
            else:
                data[name] = state
            self._save_json("hosts.json", data)

    def load_analysis(self, name: str) -> dict | None:
        """The last application analysis of a host (.proxer/analysis.json), or None."""
        data = self._json("analysis.json", {})
        return data.get(name) if isinstance(data, dict) else None

    def save_analysis(self, name: str, report: dict | None) -> None:
        with self.lock:
            data = self._json("analysis.json", {})
            data = data if isinstance(data, dict) else {}
            if report is None:
                if data.pop(name, None) is None:
                    return
            else:
                data[name] = report
            self._save_json("analysis.json", data)

    def host_connected(self, host: Host) -> bool:
        """True once a connection check with this address, port and user has succeeded."""
        st = self.load_host_states().get(host.name) or {}
        return bool(st.get("connected")) and st.get("endpoint") == host.endpoint

    def list_machines(self) -> list[Machine]:
        """Everything modules, updates and job scopes work on: the VMs, then the physical hosts."""
        return [*self.list_vms(), *self.list_hosts()]

    def get_machine(self, name: str) -> Machine | None:
        return self.get_vm(name) or self.get_host(name)

    def try_machine(self, name: str) -> Machine | None:
        return self.try_vm(name) or self.try_host(name)

    def name_taken(self, name: str) -> str | None:
        """'vm' or 'host' when a file with this machine name exists (also one that does not load)."""
        if not NAME_RE.match(name):
            return None
        if (self.vms_dir / f"{name}.yaml").exists():
            return "vm"
        return "host" if (self.hosts_dir / f"{name}.yaml").exists() else None

    def _read_vm(self, p: Path) -> VM:
        vm = VM(**(yamlcache.load(p.read_text()) or {}))
        if vm.uses_default_image:
            vm.image = self.default_image()
            if not vm.image:
                raise ValueError("no image: the file names none and no default image is set (Settings)")
        self.settle_appliance(vm)
        if any(vm.uses_default_layout):
            vm.with_layout(self.default_layout())
        for i, n in enumerate(vm.networks):
            if n.subnet and not n.address:  # silently DHCP would be worse
                raise ValueError(f"network card {i}: `subnet` only works in API requests; a file holds the address")
        return vm

    def settle_appliance(self, vm: VM) -> VM:
        """Whether the VM is an appliance is up to its image (in place; returns ``vm``). What the file or request says
        counts for an imported VM, and while the image is not there. Size that was left out comes from the image too:
        such a system has a disk of its own size, which the default layout does not know."""
        image_id = self.default_image() if vm.uses_default_image else vm.image
        if vm.is_container or vm.imported or not ID_RE.match(image_id or ""):
            return vm
        try:  # every read of a machine comes by here: only the two keys, not the whole image
            data = yamlcache.load((self.images_dir / f"{image_id}.yaml").read_text())
        except (yaml.YAMLError, OSError, ValueError):
            return vm
        if not isinstance(data, dict):
            return vm
        try:  # read as the model reads them: "true" in a file somebody wrote is true there as well
            vm.appliance = _BOOL.validate_python(data.get("appliance", False)) or None
            start = ImageVMDefaults.model_validate(data.get("vm_defaults") or {})
        except ValidationError:  # the image does not load either
            return vm
        if vm.appliance:
            for key in ("cores", "memory_mb"):
                if key not in vm.model_fields_set and getattr(start, key):
                    setattr(vm, key, getattr(start, key))
            if "disk" not in vm.model_fields_set and start.disk_gb:
                vm.disk = Disk(size_gb=start.disk_gb)
        return vm

    def default_layout(self) -> DiskLayout:
        """settings.default_layout; the built-in one when proxer.yaml does not load."""
        try:
            return self.load_settings().default_layout
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
            log.debug("default layout not available: proxer.yaml does not load (%s)", type(e).__name__)
            return DiskLayout()

    def default_image(self) -> str:
        """settings.default_image; empty when there is none or proxer.yaml does not load."""
        try:
            return self.load_settings().default_image
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
            log.debug("default image not available: proxer.yaml does not load (%s)", type(e).__name__)
            return ""

    # --- images ---------------------------------------------------------------
    def list_images(self) -> list[Image]:
        """Every image that loads. A broken file (hand edit) is skipped, not fatal: see broken_images()."""
        out = []
        for p in sorted(self.images_dir.glob("*.yaml")):
            try:
                out.append(self._read_image(p))
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
                continue
        return out

    def broken_images(self) -> dict[str, str]:
        """images/*.yaml files that do not load, with the reason."""
        bad = {}
        for p in sorted(self.images_dir.glob("*.yaml")):
            try:
                self._read_image(p)
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
                bad[f"images/{p.name}"] = str(e).splitlines()[0][:200]
        return bad

    def _read_image(self, p: Path) -> Image:
        data = yamlcache.load(p.read_text()) or {}
        data.setdefault("id", p.stem)
        return Image(**data)

    def get_image(self, image_id: str) -> Image | None:
        return next((i for i in self.list_images() if i.id == image_id), None)

    def image_data(self, img: Image) -> dict:
        """What goes into images/<id>.yaml: the basic keys always, the build and customisation options only
        when they differ from the defaults (so a plain image stays a short file)."""
        data = img.model_dump(mode="json", exclude_none=True)
        lean = img.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        always = {"id", "name", "url", "checksum_url", "checksum", "os", "packages", "upgrade", "keep",
                  "build_disk_gb", "schedule", "node", "storage"}
        return {k: v for k, v in data.items() if k in always or k in lean}

    def image_text(self, img: Image) -> str:
        """The text save_image() writes (the hub's preview diffs against it)."""
        return _yaml_text(self.image_data(img))

    def save_image(self, img: Image) -> None:
        _write_yaml(self.images_dir / f"{img.id}.yaml", self.image_data(img))

    def delete_image(self, image_id: str) -> bool:
        p = self.images_dir / f"{image_id}.yaml"
        if not p.exists():
            return False
        p.unlink()
        return True

    # --- subnets (subnets/<id>.yaml; the folder appears with the first one) -----------------
    def list_subnets(self) -> list[Subnet]:
        return [s for s in self._subnet_files() if isinstance(s, Subnet)]

    def broken_subnets(self) -> dict[str, str]:
        return dict(s for s in self._subnet_files() if not isinstance(s, Subnet))

    def _subnet_files(self) -> Iterator[Subnet | tuple[str, str]]:
        """Every subnet, or (file, reason) for one that does not load."""
        for p in sorted(self.subnets_dir.glob("*.yaml")):
            try:
                yield self._read_subnet(p)
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
                yield f"subnets/{p.name}", " ".join(str(e).split())[:300]

    def get_subnet(self, subnet_id: str) -> Subnet | None:
        """None when there is no such file. Raises for a file that does not load."""
        p = self.subnets_dir / f"{subnet_id}.yaml"
        return self._read_subnet(p) if ID_RE.match(subnet_id) and p.exists() else None

    def _read_subnet(self, p: Path) -> Subnet:
        return Subnet(**{**(yamlcache.load(p.read_text()) or {}), "id": p.stem})

    def save_subnet(self, subnet: Subnet) -> None:
        data = subnet.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        _write_yaml(self.subnets_dir / f"{subnet.id}.yaml", data)

    def delete_subnet(self, subnet_id: str) -> bool:
        p = self.subnets_dir / f"{subnet_id}.yaml"
        if not ID_RE.match(subnet_id) or not p.exists():
            return False
        p.unlink()
        return True

    def load_subnet_scans(self) -> dict:
        """Per subnet id: ``cidr``, ``at`` and ``found`` of its last scan (ipam.py)."""
        return self._json("subnet-scans.json", {})  # type: ignore[return-value]

    def save_subnet_scan(self, subnet_id: str, scan: dict | None) -> None:
        with self.lock:
            data = self.load_subnet_scans()
            data.pop(subnet_id, None)
            if scan:
                data[subnet_id] = scan
            self._save_json("subnet-scans.json", data)

    # --- what is on the machines (engine/survey.py) --------------------------------------------------
    def load_survey(self) -> dict[str, dict]:
        """The last look at each machine (.proxer/survey.json): {machine: {asked, ...}}."""
        data = self._json("survey.json", {})
        return data if isinstance(data, dict) else {}

    def save_survey(self, found: dict[str, dict]) -> None:
        with self.lock:
            here = {m.name for m in self.list_machines()}
            self._save_json("survey.json", {k: v for k, v in (self.load_survey() | found).items() if k in here})

    # --- apps (apps/<id>.yaml) and the sets they are made from (sets/<id>/<version>/) --------
    def list_apps(self, machine: str | None = None) -> list[App]:
        """All apps, or those with modules on this machine (they run on it, or have their database there)."""
        return [a for a in self._app_files() if isinstance(a, App) and (machine is None or machine in a.machines)]

    def broken_apps(self) -> dict[str, str]:
        return dict(a for a in self._app_files() if not isinstance(a, App))

    def _app_files(self) -> Iterator[App | tuple[str, str]]:
        """Every app, or (file, reason) for one that does not load."""
        for p in sorted(self.apps_dir.glob("*.yaml")):
            try:
                yield self._read_app(p)
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
                yield f"apps/{p.name}", " ".join(str(e).split())[:300]

    def get_app(self, app_id: str) -> App | None:
        """None when there is no such file. Raises for a file that does not load."""
        p = self.apps_dir / f"{app_id}.yaml"
        return self._read_app(p) if INSTANCE_RE.match(app_id) and p.exists() else None

    def _read_app(self, p: Path) -> App:
        return App(**{**(yamlcache.load(p.read_text()) or {}), "id": p.stem})

    def save_app(self, app: App, actor: str = "user") -> None:
        """Secret answers go to the vault under ``inputs/_app.<id>/``; an empty one keeps the stored value."""
        app = app.model_copy(deep=True)
        found = self.get_set(app.set, app.version)
        for key, spec in (found.spec.ask if found and found.spec else {}).items():
            if spec.type != "secret":
                continue
            value = app.values.pop(key, None)
            if isinstance(value, str) and value.startswith((VAULT_REF, SECRET_REF)):
                app.values[key] = value
                self.vault.delete(secret_name(app.id, key), actor)
            elif value not in (None, ""):
                self.vault.put(secret_name(app.id, key), str(value), "password", f"{key} of the app {app.id}", actor)
        with self.lock:
            _write_yaml(self.apps_dir / f"{app.id}.yaml", app.model_dump(mode="json", exclude_defaults=True))

    @contextmanager
    def all_or_nothing(self, app: App, machines: list[str]) -> Iterator[None]:
        """Around the write of an app with changes to machines: when one step fails, the files, their secrets and the
        approvals are as they were before."""
        files = [self.apps_dir / f"{app.id}.yaml", self.certificates_dir / f"{app.id}.yaml",
                 *(d / f"{name}.yaml" for name in machines for d in (self.vms_dir, self.hosts_dir))]
        scopes = [appsets.APP_SECRETS + app.id, *machines]
        with self.lock:
            before = {f: f.read_bytes() if f.exists() else None for f in files}
            secrets = self.vault.part([f"{INPUTS_PREFIX}{s}/" for s in scopes], scopes)
            try:
                yield
            except BaseException:
                for f, data in before.items():
                    if data is None:
                        f.unlink(missing_ok=True)
                    elif not f.exists() or f.read_bytes() != data:
                        f.write_bytes(data)
                self.vault.put_back(secrets)
                raise

    def delete_app(self, app_id: str, actor: str = "user") -> bool:
        """Take the app out of the spec, with the secrets a person typed in. Those Proxer generated stay in the
        vault: the data on the machine may need them (the password of a database), and an app with the same id gets
        them again."""
        p = self.apps_dir / f"{app_id}.yaml"
        if not INSTANCE_RE.match(app_id) or not p.exists():
            return False
        with self.lock:
            app = self.try_app(app_id)
            found = self.get_set(app.set, app.version) if app else None
            p.unlink()
            for key, spec in (found.spec.ask if found and found.spec else {}).items():
                if spec.type == "secret":
                    self.vault.delete(secret_name(app_id, key), actor)
        return True

    def try_app(self, app_id: str) -> App | None:
        try:
            return self.get_app(app_id)
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
            return None

    def address_of(self, machine: str) -> str | None:
        """Where a machine is reached, from the spec or as last seen (Engine.address asks Proxmox too)."""
        vm = self.try_machine(machine)
        return self.vm_address(vm) if vm else None

    def vm_address(self, vm: Machine) -> str | None:
        if isinstance(vm, Host):
            return vm.address
        if vm.network.mode == "static" and vm.network.address:
            return vm.network.address.split("/")[0]
        cached = self.load_outputs().get(vm.name) or {}
        if vm.vmid and cached.get("vm_id") not in (None, vm.vmid):
            return None  # recorded for an older VM with the same name
        return cached.get("ipv4")

    def nas_address(self, connection: str) -> str | None:
        try:
            integ = self.get_integration(connection) if ID_RE.match(connection) else None
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
            return None  # its file does not load: named in broken_integrations()
        return urlsplit(integ.endpoint).hostname if integ and integ.type == "truenas" else None

    def app_modules(self, app: App) -> appsets.Derived:
        """Its own modules and the shared ones it needs, each with its machine. Raises AppSetError with the reason."""
        found = self.get_set(app.set, app.version)
        if found is None:
            raise AppSetError(f"{app.set} {app.version} is not in the workspace")
        if found.spec is None or found.errors:
            raise AppSetError(f"{app.set} {app.version}: {'; '.join(found.errors)}")
        prefix = secret_name(app.id, "")
        stored = {e["name"][len(prefix):] for e in self.vault.list(prefix)} \
            if any(s.type == "secret" for s in found.spec.ask.values()) else set()
        return appsets.derive(found.spec, Path(found.path), app, stored, self)

    def app_port(self, app: App) -> tuple[int, appsets.SetPublish]:
        """The port the app answers on, and what its set says about it. Raises AppSetError."""
        found = self.get_set(app.set, app.version)
        if found is None or found.spec is None or found.errors:
            raise AppSetError(f"{app.set} {app.version} does not load")
        if found.spec.publish is None:
            raise AppSetError("address: this set does not say what to publish")
        return appsets.port_of(found.spec, appsets.answers(found.spec, app)), found.spec.publish

    def app_places(self, app_id: str) -> list[dict]:
        """Where the app's address has been set up (.proxer/apps.json): [{kind, connection, name}]."""
        return self._json("apps.json", {}).get(app_id) or []  # type: ignore[attr-defined]

    def save_app_places(self, app_id: str, places: list[dict]) -> None:
        with self.lock:
            data: dict = self._json("apps.json", {})  # type: ignore[assignment]
            data.pop(app_id, None)
            self._save_json("apps.json", data | ({app_id: places} if places else {}))

    def app_running(self, app_id: str) -> dict[str, Any] | None:
        """What the last app-install that worked has set up (engine/appupdate.py), or the update it is at."""
        return self._json("apps-running.json", {}).get(app_id)  # type: ignore[attr-defined]

    def save_app_running(self, app_id: str, data: dict[str, Any]) -> None:
        with self.lock:
            every: dict = self._json("apps-running.json", {})  # type: ignore[assignment]
            self._save_json("apps-running.json", every | {app_id: appupdate.replaced(every.get(app_id) or {}, data)})

    def app_leftovers(self, app: App, found: appsets.Derived | None = None) -> list[appsets.Placed]:
        """Modules of the app that its answers have switched off and that are still on the machine. One that the machine
        or the baseline has too is theirs now. Raises AppSetError."""
        found = found or self.app_modules(app)
        running = self.app_running(app.id)
        left = appupdate.leftovers(app, found, running)
        if left and running and "parts" not in running and (was := self.get_set(app.set, running["version"])) \
                and was.spec:  # the record is from before there were parts: only what that version had can be there
            left = [p for p in left if p.module.id in {m.id for m in was.spec.modules}]
        vm = self.try_machine(app.machine) if left else None
        others = {key for key, _, origin in self.selections(vm) if origin != f"app:{app.id}"} if vm else set()
        return [p for p in left if p.module.key not in others]

    def switched_off(self, app: App) -> list[appsets.Placed]:
        """``app_leftovers``, none of an app that does not work out."""
        try:
            return self.app_leftovers(app)
        except AppSetError:
            return []

    def app_problems(self, machine: str) -> list[str]:
        """Why apps of a machine have no modules, or not all of them."""
        out = []
        vm = self.try_machine(machine)
        taken = {m.key: f"the module list of {machine}" for m in vm.modules} if vm else {}
        for app in self.list_apps(machine):
            try:
                for m in self.app_modules(app).on(machine):
                    if m.key in taken:
                        out.append(f"app '{app.id}': '{m.key}' is in {taken[m.key]} too")
                    taken.setdefault(m.key, f"the app '{app.id}'")
            except AppSetError as e:
                out.append(f"app '{app.id}': {e}")
        return out

    def list_sets(self) -> list[LoadedSet]:
        """Every version of every set, the newest version of each first."""
        out = []
        for d in sorted(p for p in self.sets_dir.glob("*") if p.is_dir() and INSTANCE_RE.match(p.name)):
            versions = [v for v in d.iterdir() if v.is_dir() and SEMVER_RE.match(v.name)]
            out += [load_set(v) for v in sorted(versions, key=lambda v: version_tuple(v.name), reverse=True)]
        return out

    def get_set(self, set_id: str, version: str = "") -> LoadedSet | None:
        """One version of a set, the newest without ``version``."""
        if not INSTANCE_RE.match(set_id) or (version and not SEMVER_RE.match(version)):
            return None
        if not version:
            names = [v.name for v in (self.sets_dir / set_id).glob("*") if v.is_dir() and SEMVER_RE.match(v.name)]
            if not names:
                return None
            version = max(names, key=version_tuple)
        folder = self.sets_dir / set_id / version
        return load_set(folder) if folder.is_dir() else None

    def save_set(self, set_id: str, version: str, yaml_text: str, files: dict[str, str]) -> None:
        """Write ``sets/<id>/<version>/``; it holds exactly these files afterwards."""
        folder = self.sets_dir / set_id / version
        folder.mkdir(parents=True, exist_ok=True)
        for p in folder.iterdir():
            if p.is_file() and p.name not in files:
                p.unlink()
        for name, text in {**files, appsets.SET_FILE: yaml_text}.items():
            (folder / name).write_text(text if text.endswith("\n") or not text else text + "\n")

    def delete_set(self, set_id: str, version: str) -> bool:
        folder = self.sets_dir / set_id / version
        if self.get_set(set_id, version) is None:
            return False
        shutil.rmtree(folder)
        if not any(folder.parent.iterdir()):
            folder.parent.rmdir()
        return True

    # --- certificates (certificates/<id>.yaml; the folder appears with the first one) -------
    def list_certificates(self) -> list[Certificate]:
        out = []
        for p in sorted(self.certificates_dir.glob("*.yaml")):
            try:
                out.append(self._read_certificate(p))
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
                continue
        return out

    def broken_certificates(self) -> dict[str, str]:
        bad = {}
        for p in sorted(self.certificates_dir.glob("*.yaml")):
            try:
                self._read_certificate(p)
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
                bad[f"certificates/{p.name}"] = str(e).splitlines()[0][:200]
        return bad

    def get_certificate(self, cert_id: str) -> Certificate | None:
        if not ID_RE.match(cert_id):
            return None
        p = self.certificates_dir / f"{cert_id}.yaml"
        return self._read_certificate(p) if p.exists() else None

    def _read_certificate(self, p: Path) -> Certificate:
        data = yamlcache.load(p.read_text()) or {}
        data.setdefault("id", p.stem)
        return Certificate(**data)

    def save_certificate(self, cert: Certificate) -> None:
        data = cert.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        _write_yaml(self.certificates_dir / f"{cert.id}.yaml",
                    {"id": cert.id, "domains": cert.domains, "dns": cert.dns, **data})

    def delete_certificate(self, cert_id: str) -> bool:
        p = self.certificates_dir / f"{cert_id}.yaml"
        if not ID_RE.match(cert_id) or not p.exists():
            return False
        p.unlink()
        return True

    def load_certificate_state(self) -> dict:
        """Per certificate: last attempt, result, error, expiry, next renewal (see engine/certs.py)."""
        return self._json("certificates.json", {})  # type: ignore[return-value]

    def save_certificate_state(self, data: dict) -> None:
        self._save_json("certificates.json", data)

    # --- job definitions -----------------------------------------------------------
    def list_jobdefs(self) -> list[JobDef]:
        out = []
        for p in sorted(self.jobs_dir.glob("*.yaml")):
            try:
                out.append(self._read_jobdef(p))
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
                continue
        return out

    def broken_jobdefs(self) -> dict[str, str]:
        bad = {}
        for p in sorted(self.jobs_dir.glob("*.yaml")):
            try:
                self._read_jobdef(p)
            except ValidationError as e:  # the first line of str(e) is only "1 validation error for JobDef"
                err = e.errors()[0]
                bad[f"jobs/{p.name}"] = f"{'.'.join(map(str, err['loc']))}: {err['msg']}"[:300]
            except (yaml.YAMLError, TypeError, ValueError, OSError) as e:
                bad[f"jobs/{p.name}"] = str(e).splitlines()[0][:200]
        return bad

    def get_jobdef(self, job_id: str) -> JobDef | None:
        if not ID_RE.match(job_id):
            return None
        p = self.jobs_dir / f"{job_id}.yaml"
        return self._read_jobdef(p) if p.exists() else None

    def _read_jobdef(self, p: Path) -> JobDef:
        data = yamlcache.load(p.read_text()) or {}
        data.setdefault("id", p.stem)
        return JobDef(**data)

    def save_jobdef(self, jd: JobDef, actor: str = "user") -> None:
        """Like save_vm: secret inputs of the job's own module lists go to the vault
        (``inputs/_job.<id>/``)."""
        with self.lock:
            jd = jd.model_copy(deep=True)
            sels = [sel for stage in jd.stages for step in stage.steps for sel in step.modules or []]
            self._split_secrets(JOB_SECRETS + jd.id, sels, actor)
            self.jobs_dir.mkdir(exist_ok=True)
            _write_yaml(self.jobs_dir / f"{jd.id}.yaml", jd.model_dump(mode="json", exclude_none=True))

    def delete_jobdef(self, job_id: str, actor: str = "user") -> bool:
        with self.lock:
            p = self.jobs_dir / f"{job_id}.yaml"
            if not ID_RE.match(job_id) or not p.exists():
                return False
            p.unlink()
            self.vault.delete_prefix(f"{INPUTS_PREFIX}{JOB_SECRETS}{job_id}/", actor)
        return True

    def job_secrets(self, job_id: str) -> dict:
        return self.load_secrets().get(JOB_SECRETS + job_id, {})

    # --- integrations (connections to external applications) ------------------------------------
    def list_integrations(self) -> list[Integration]:
        """Every connection that loads. A broken file is skipped: see broken_integrations()."""
        out = []
        for p in sorted(self.integrations_dir.glob("*.yaml")):
            try:
                out.append(self._read_integration(p))
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
                continue
        return out

    def broken_integrations(self) -> dict[str, str]:
        bad = {}
        for p in sorted(self.integrations_dir.glob("*.yaml")):
            try:
                self._read_integration(p)
            except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
                bad[f"integrations/{p.name}"] = str(e).splitlines()[0][:200]
        return bad

    def get_integration(self, integration_id: str) -> Integration | None:
        """The connection, or None when there is no such file. Raises for a file that does not load."""
        if not ID_RE.match(integration_id or ""):
            return None
        p = self.integrations_dir / f"{integration_id}.yaml"
        return self._read_integration(p) if p.exists() else None

    def _read_integration(self, p: Path) -> Integration:
        data = yamlcache.load(p.read_text()) or {}
        data.setdefault("id", p.stem)
        return Integration(**data)

    def save_integration(self, integration: Integration) -> None:
        """Write integrations/<id>.yaml. Only the reference to the credentials is in it, never a secret."""
        with self.lock:
            _write_yaml(self.integrations_dir / f"{integration.id}.yaml",
                        integration.model_dump(mode="json", exclude_none=True))

    def delete_integration(self, integration_id: str) -> bool:
        """Remove the file and the connection's runtime state (ownership record, last check)."""
        with self.lock:
            p = self.integrations_dir / f"{integration_id}.yaml"
            if not ID_RE.match(integration_id) or not p.exists():
                return False
            p.unlink()
            state = self.load_integration_state()
            if state.pop(integration_id, None) is not None:
                self._save_json("integrations.json", state)
        return True

    def load_integration_state(self) -> dict:
        """Runtime state per connection (.proxer/integrations.json): ``owned`` (the DNS records Proxer
        created or took over: [{name, type, value}]), ``status`` (last connection test) and ``dns`` (last
        check or apply); for proxy connections ``proxy_hosts`` (the hosts Proxer owns: [{id, domains}]),
        ``proxy_certs`` (its certificate uploads: {secret: {id, fingerprint, not_after}}) and ``proxy``
        (last check or apply); for NAS connections ``nas_owned`` (the datasets and shares Proxer owns, and
        the id of the NAS they are on) and ``nas`` (last check or apply); for backup connections ``pbs`` (last
        check or apply). Never key material."""
        return self._json("integrations.json", {})  # type: ignore[return-value]

    def integration_state(self, integration_id: str) -> dict:
        return dict(self.load_integration_state().get(integration_id) or {})

    def update_integration_state(self, integration_id: str, **values: Any) -> dict:
        """Set keys of one connection's state (read-modify-write under the store lock)."""
        with self.lock:
            state = self.load_integration_state()
            entry = dict(state.get(integration_id) or {})
            entry.update(values)
            state[integration_id] = entry
            self._save_json("integrations.json", state)
            return entry

    def migrate_schedules(self) -> list[str]:
        """Proxer 0.3 kept cron schedules in schedules.yaml. Each entry becomes a job definition with one
        step and a cron trigger, then the file is removed (in a commit). A file that does not load is left
        alone and logged. Returns the new job ids."""
        p = self.root / "schedules.yaml"
        if not p.exists():
            return []
        try:
            data = yamlcache.load(p.read_text()) or {}
            old = [_OldSchedule(**sc) for sc in (data.get("schedules") or [])]
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, AttributeError, OSError) as e:
            log.warning("schedules.yaml does not load and is left as it is (schedules live in jobs/ now; move "
                        "its entries there by hand and delete the file): %s", str(e).splitlines()[0][:200])
            return []
        made = []
        state = self.load_schedule_state()
        for sc in old:
            base = re.sub(r"[^a-z0-9.-]+", "-", sc.id.lower()).strip("-.")[:40] or "schedule"
            jid, n = base, 2
            while (self.jobs_dir / f"{jid}.yaml").exists():
                jid, n = f"{base}-{n}", n + 1
            image = sc.action == "image-build"
            hosts = HostScope(all=True) if image or not sc.target else HostScope(names=[sc.target])
            note = "Moved from schedules.yaml"
            if sc.action == "apply" and sc.options.pop("allow_replace", None):
                note += "; allow_replace was removed (a job never replaces VMs)"
            try:
                step = PipelineStep(name=sc.action, action=sc.action, hosts=hosts,
                                    target=sc.target if image else None, options=dict(sc.options))
            except ValidationError as e:  # loose options (e.g. reboot: "yes"): drop them, keep it disabled
                step = PipelineStep(name=sc.action, action=sc.action, hosts=hosts, target=sc.target if image else None)
                note += f"; options {dict(sc.options)} were not valid and were dropped ({e.errors()[0]['msg']})"
                sc.enabled = False
            jd = JobDef(id=jid, name=sc.id, description=note, enabled=sc.enabled,
                        stages=[Stage(name="run", steps=[step])], triggers=Triggers(schedules=[sc.cron]))
            self.save_jobdef(jd)
            if sc.id in state:  # keep the last run, so a schedule that just ran does not run again
                state[f"job:{jid}:0"] = state.pop(sc.id)
            made.append(jid)
        if made:
            self.save_schedule_state(state)
        p.unlink()
        self.commit("proxer: move schedules.yaml entries into jobs/" if made
                    else "proxer: remove the empty schedules.yaml")
        if made:
            log.info("schedules.yaml: %d schedule(s) moved into jobs/ (%s), file removed", len(made), ", ".join(made))
        return made

    def migrate_job_replace(self) -> list[str]:
        """Up to 0.9 an apply or deploy step of a job could carry ``allow_replace``; the model refuses it now
        (a job never replaces VMs). Remove the option from such files, in a commit, so the jobs and their
        schedules keep loading. Returns the changed job ids."""
        changed = []
        with self.lock:
            for f in sorted(self.jobs_dir.glob("*.yaml")):
                try:
                    data = yamlcache.load(f.read_text())
                    found = [st["options"] for stage in data["stages"] for st in stage["steps"]
                             if st.get("action") in ("apply", "deploy")
                             and "allow_replace" in (st.get("options") or {})]
                except (yaml.YAMLError, KeyError, TypeError, AttributeError, ValueError, OSError):
                    continue  # a broken file stays as it is (see broken_jobdefs())
                if found:
                    for options in found:
                        del options["allow_replace"]
                    _write_yaml(f, data)
                    changed.append(f.stem)
            if changed:
                self.commit(f"proxer: remove allow_replace from jobs ({', '.join(changed)})")
                log.warning("allow_replace removed from the job(s) %s: a job never replaces VMs, confirm a "
                            "replacement on the Rollout page", ", ".join(changed))
        return changed

    def warn_old_discord(self) -> None:
        """Say which files still name a Discord webhook outside of the channels (models.GONE_JOB_FIELDS and
        GONE_SETTINGS): nothing is sent there any more. The files and the secrets stay as they are."""
        for p, gone in [(self.root / "proxer.yaml", GONE_SETTINGS),
                        *((f, GONE_JOB_FIELDS) for f in sorted(self.jobs_dir.glob("*.yaml")))]:
            try:
                found = gone_fields(yamlcache.load(p.read_text()), gone)
            except (yaml.YAMLError, ValueError, OSError):
                continue  # whoever reads the file says what is wrong with it
            for text in found:
                log.warning("%s: %s", p.relative_to(self.root), text)

    def same_webhook(self, a: str, b: str) -> bool:
        """Whether two secret-store entries hold the same webhook. The value is compared, never returned."""
        if a == b:
            return True
        if not self.vault.path.exists() or not self.vault.key_file.exists():
            return False
        try:
            url = self.vault.get(a)
            return bool(url) and url == self.vault.get(b)
        except VaultError as e:
            log.debug("webhooks not compared: %s", type(e).__name__)
            return False

    def migrate_default_image(self) -> list[str]:
        """Up to 0.7 a machine without ``image`` got ubuntu-24.04; since 0.8 it gets settings.default_image.
        Once, for a workspace whose proxer.yaml has no ``default_image`` yet: every vms/*.yaml without an
        image gets the old default written into it (so it keeps its image whatever the setting becomes) and
        the setting is added (empty when the workspace has no ubuntu-24.04). Returns the changed VM files."""
        p = self.root / "proxer.yaml"
        try:
            raw = yamlcache.load(p.read_text()) or {}
        except (yaml.YAMLError, OSError) as e:
            log.warning("proxer.yaml does not load, default image not migrated: %s", str(e).splitlines()[0][:200])
            return []
        if not isinstance(raw, dict) or "default_image" in raw:
            return []
        changed = []
        with self.lock:
            for f in sorted(self.vms_dir.glob("*.yaml")):
                try:
                    data = yamlcache.load(f.read_text())
                except (yaml.YAMLError, OSError):
                    continue  # a broken file stays as it is (see broken_vms())
                if isinstance(data, dict) and not data.get("image"):
                    _write_yaml(f, {**data, "image": LEGACY_DEFAULT_IMAGE})
                    changed.append(f.stem)
            templates = raw.get("templates") or {}
            known = (self.images_dir / f"{LEGACY_DEFAULT_IMAGE}.yaml").exists() or LEGACY_DEFAULT_IMAGE in templates
            raw["default_image"] = LEGACY_DEFAULT_IMAGE if known else ""
            _write_yaml(p, raw)
            self.commit("proxer: default image as a setting"
                        + (f" (image written into {', '.join(changed)})" if changed else ""))
        return changed

    def migrate_default_layout(self) -> list[str]:
        """Up to 0.11 a machine had one disk, 32 GB unless its file said otherwise. Since 0.12 a file without
        ``disk`` or ``disks`` gets settings.default_layout. Once, for a workspace whose proxer.yaml has no
        ``default_layout`` yet: every vms/*.yaml gets what it had written into it (the old 32 GB where it
        named no disk, and no data disks), so it keeps its layout whatever the setting becomes, and the
        setting is added. Returns the changed VM files."""
        p = self.root / "proxer.yaml"
        try:
            raw = yamlcache.load(p.read_text()) or {}
        except (yaml.YAMLError, OSError) as e:
            log.warning("proxer.yaml does not load, default layout not migrated: %s", str(e).splitlines()[0][:200])
            return []
        if not isinstance(raw, dict) or "default_layout" in raw:
            return []
        changed = []
        with self.lock:
            for f in sorted(self.vms_dir.glob("*.yaml")):
                try:
                    data = yamlcache.load(f.read_text())
                except (yaml.YAMLError, OSError):
                    continue  # a broken file stays as it is (see broken_vms())
                if not isinstance(data, dict) or ("disk" in data and "disks" in data):
                    continue
                data.setdefault("disk", {"size_gb": 32})
                data.setdefault("disks", [])
                _write_yaml(f, data)
                changed.append(f.stem)
            raw["default_layout"] = DiskLayout().model_dump(mode="json", exclude_none=True)
            _write_yaml(p, raw)
            self._baseline_gets_disks()
            self.commit("proxer: default disk layout as a setting"
                        + (f" (layout written into {', '.join(changed)})" if changed else ""))
        return changed

    def _baseline_gets_disks(self) -> None:
        """The module that sets the data disks up on the guest joins a baseline written before it existed
        (it does nothing on a machine without data disks). Not when the baseline still names ``base``
        (migrate_split_modules() adds it then) or the workspace has its own module ``disks``."""
        p = self.root / "baseline.yaml"
        try:
            data = yamlcache.load(p.read_text()) if p.exists() else None
        except (yaml.YAMLError, OSError):
            return
        mods = data.get("modules") if isinstance(data, dict) else None
        if not isinstance(mods, list) or (self.modules_dir / "disks" / "module.yaml").exists():
            return
        ids = [m.get("id") for m in mods if isinstance(m, dict)]
        if "disks" in ids or "base" in ids:
            return
        data["modules"] = [{"id": "disks"}, *mods]
        _write_yaml(p, data)

    def migrate_split_modules(self) -> list[str]:
        """Up to 0.11 the module ``base`` held the whole base setup and ``router`` every part of a router.
        Both are split into one module per concern (see SPLIT_MODULES). Every list of modules in the
        workspace (baseline.yaml, vms/, hosts/, the module lists of jobs/, vm_defaults of images/) that names
        an old module gets the new ones in its place, with the old values under their new names, so the
        guests end up configured as before. An old id the workspace has its own module for
        (``modules/base/``) is left alone: that module still exists. Returns the changed files."""
        own = {d.name for d in self.modules_dir.iterdir() if (d / "module.yaml").exists()} \
            if self.modules_dir.is_dir() else set()
        old_ids = set(SPLIT_MODULES) - own
        changed: list[str] = []
        with self.lock:
            files = [self.root / "baseline.yaml", *sorted(self.vms_dir.glob("*.yaml")),
                     *sorted(self.hosts_dir.glob("*.yaml")), *sorted(self.jobs_dir.glob("*.yaml")),
                     *sorted(self.images_dir.glob("*.yaml"))]
            for f in files:
                try:
                    data = yamlcache.load(f.read_text())
                except (yaml.YAMLError, OSError):
                    continue  # a broken or missing file stays as it is
                if not isinstance(data, dict):
                    continue
                try:
                    lists = [data] if f.parent != self.jobs_dir else \
                        [st for stage in data.get("stages") or [] if isinstance(stage, dict)
                         for st in stage.get("steps") or [] if isinstance(st, dict)]
                except TypeError:
                    continue  # stages or steps that are no lists: a broken file, see broken_jobdefs()
                hit = False
                for holder in lists:
                    if isinstance(holder.get("modules"), list):
                        new = split_selections(holder["modules"], old_ids)
                        if new != holder["modules"]:
                            holder["modules"], hit = new, True
                defaults = data.get("vm_defaults") if f.parent == self.images_dir else None
                if isinstance(defaults, dict) and isinstance(defaults.get("modules"), list):
                    ids = [s["id"] for s in split_selections([{"id": i} for i in defaults["modules"]], old_ids)]
                    if ids != defaults["modules"]:
                        defaults["modules"], hit = ids, True
                if hit:
                    _write_yaml(f, data)
                    changed.append(str(f.relative_to(self.root)))
            if changed:
                self.commit("proxer: one module per concern (base and router split up) in " + ", ".join(changed))
                log.info("modules base and router were split up: %d file(s) now list the new modules (%s)",
                         len(changed), ", ".join(changed))
        return changed

    # --- runtime state -------------------------------------------------------
    def _json(self, name: str, default: object) -> object:
        # A corrupt file is moved aside (<name>.corrupt-<timestamp>) and logged, never silently replaced.
        return load_json(self.state_dir / name, default, kind=type(default))

    def _save_json(self, name: str, data: object) -> None:
        self.state_dir.mkdir(exist_ok=True)
        tmp = self.state_dir / f".{name}.{threading.get_ident()}.tmp"
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(self.state_dir / name)

    def load_outputs(self) -> dict:
        """Last known VM ID and guest addresses per VM (a cache; Proxmox is the truth)."""
        return self._json("outputs.json", {})  # type: ignore[return-value]

    def save_outputs(self, outputs: dict) -> None:
        self._save_json("outputs.json", outputs)

    def record_address(self, name: str, vmid: int, ips: list[str]) -> None:
        with self.lock:
            out = self.load_outputs()
            out[name] = {"vm_id": vmid, "ipv4": ips[0] if ips else None}
            self.save_outputs(out)

    def load_drift(self) -> dict:
        return self._json("drift.json", {})  # type: ignore[return-value]

    def save_drift(self, drift: dict) -> None:
        self._save_json("drift.json", drift)

    def load_notify_state(self) -> dict:
        """``drift_known``: the drift items the last checks saw (proxer/notifications.py)."""
        return self._json("notify.json", {})  # type: ignore[return-value]

    def save_notify_state(self, data: dict) -> None:
        self._save_json("notify.json", data)

    def load_updates(self) -> dict:
        """Last update check per VM: {name: report} (see engine/updates.py)."""
        return self._json("updates.json", {})  # type: ignore[return-value]

    def save_update(self, name: str, report: dict) -> None:
        with self.lock:
            data = self.load_updates()
            data[name] = report
            self._save_json("updates.json", data)

    def forget_update(self, name: str) -> None:
        with self.lock:
            for f in ("updates.json", "vulns.json"):
                data = self._json(f, {})
                if data.pop(name, None) is not None:  # type: ignore[union-attr]
                    self._save_json(f, data)
            (self.state_dir / "service-checks" / f"{name}.json").unlink(missing_ok=True)
        SpaceState(self.state_dir / "space.json").forget(name)
        SizingState(self.state_dir / "sizing.json").forget(name)

    def load_vulns(self) -> dict:
        """Last vulnerability scan per VM: {name: report} (see engine/vulns.py)."""
        return self._json("vulns.json", {})  # type: ignore[return-value]

    def save_vulns(self, name: str, report: dict) -> None:
        with self.lock:
            data = self.load_vulns()
            data[name] = report
            self._save_json("vulns.json", data)

    def load_schedule_state(self) -> dict:
        return self._json("schedules.json", {})  # type: ignore[return-value]

    def save_schedule_state(self, data: dict) -> None:
        self._save_json("schedules.json", data)

    # --- git -------------------------------------------------------------
    def commit(self, message: str, author: str | None = None, paths: list[str] | None = None) -> bool:
        """Commit the workspace. Without ``paths`` everything that differs is committed (``git add -A``):
        that is for Proxer's own commits (start, migrations, the end of a run). With ``paths`` only those
        are committed; other local changes, staged or not, stay as they are. What a person saves through
        the API goes through change() instead, which finds the paths itself."""
        # One commit at a time: API threads and the job thread would otherwise meet at git's index.lock.
        with self.lock:
            self._commit_pending()
            if paths is not None:
                return self._commit_paths(paths, message, author) is not None
            self._git("add", "-A")
            # Only what is staged counts: another thread may write a file after the add (its own commit follows).
            if not self._git("diff", "--cached", "--name-only").strip():
                return False
            self._git(*self._commit_args(message, author))
            return True

    @contextmanager
    def change(self, message: str, author: str | None = None) -> Iterator[Change]:
        """Write and commit as one step: ``with store.change(...): store.save_vm(...)``. The lock is held
        from before the first write until after the commit, and the commit holds exactly the files the
        block changed, so two people saving at the same time get one commit each, with their own files
        and their own name. Changes somebody made by hand in the workspace are not part of it (staged
        ones stay staged). ``message`` can still be set on the yielded Change inside the block.

        A git failure is not an error of the block: the files are written, the change is remembered in
        .proxer/pending-commits.json and committed, under its own author, before the next commit."""
        with self.lock:
            ch = Change(message=message, author=author)
            earlier = self._commit_pending()
            try:
                before: dict[str, str | None] | None = self._dirty()
            except (subprocess.CalledProcessError, OSError):
                before = None  # git does not answer: write anyway, the next full commit takes the files
            yield ch
            if before is None:
                ch.pending = True
                log.warning("%r is saved but not committed yet; the next full commit includes it", ch.message)
                return
            try:
                ch.paths = sorted(p for p, digest in self._dirty().items() if before.get(p, "") != digest)
                if ch.paths:
                    ch.commit = self._commit_paths(ch.paths, ch.message, ch.author)
                if ch.commit is None and self._pending():
                    ch.pending = True  # nothing new, but what was saved before is still not committed
                elif ch.commit is None and earlier:
                    ch.commit = earlier[-1]  # the same save again: the pending one is the commit that holds it
            except (subprocess.CalledProcessError, OSError) as e:
                ch.pending = True
                log.warning("%r is saved but not committed yet (%s); it is committed before the next commit",
                            ch.message, type(e).__name__)
                if ch.paths:
                    self._save_json(PENDING_COMMITS, [*self._pending(), {
                        "message": ch.message, "author": ch.author, "paths": ch.paths}])

    def pending_commits(self) -> list[dict]:
        """Changes that are saved but could not be committed yet: [{message, author, paths}], oldest first."""
        with self.lock:
            return self._pending()

    def _pending(self) -> list[dict]:
        data = self._json(PENDING_COMMITS, [])
        return [e for e in data if isinstance(e, dict) and e.get("paths")] if isinstance(data, list) else []

    def _commit_pending(self) -> list[str]:
        """Commit what an earlier change() could not, each under its own author. Stops at the first one
        git refuses (the rest stay remembered). Returns the short hashes of the commits made."""
        todo = self._pending()
        if not todo:
            return []
        left, made = list(todo), []
        for entry in todo:
            self.catching_up = True
            try:
                made.append(self._commit_paths([str(p) for p in entry["paths"]],
                                               str(entry.get("message") or "proxer: update"),
                                               entry.get("author") or None))
            except (subprocess.CalledProcessError, OSError) as e:
                log.warning("a saved change is still not committed (%s)", type(e).__name__)
                break
            finally:
                self.catching_up = False
            left.remove(entry)
        if len(left) != len(todo):
            self._save_json(PENDING_COMMITS, left)
        return [h for h in made if h]

    def _dirty(self) -> dict[str, str | None]:
        """Every path that differs from the last commit (untracked ones too, ignored ones not), with a
        digest of the file as it is now (None: the file is gone)."""
        out = self._git("status", "--porcelain", "-z", "-uall", "--no-renames")
        return {e[3:]: _digest(self.root / e[3:]) for e in out.split("\0") if len(e) > 3}

    def _commit_paths(self, paths: list[str], message: str, author: str | None) -> str | None:
        """Commit these paths (files or folders; a deleted one counts) and nothing else. Returns the short
        hash, or None when none of them differs from the last commit."""
        changed = [p for p in self._git("status", "--porcelain", "-z", "-uall", "--no-renames", "--", *paths)
                   .split("\0") if len(p) > 3]
        if not changed:
            return None
        files = [p[3:] for p in changed]
        self._git("add", "-A", "--", *files)
        staged = [p for p in self._git("diff", "--cached", "--name-only", "--no-renames", "-z", "--", *files)
                  .split("\0") if p]
        if not staged:
            return None
        # --only: what somebody staged by hand next to it stays staged and is not part of this commit.
        self._git(*self._commit_args(message, author), "--only", "--", *staged)
        return self._git("rev-parse", "--short", "HEAD").strip()

    @staticmethod
    def _commit_args(message: str, author: str | None) -> list[str]:
        args = ["commit", "-q", "-m", message]
        if author:
            args += ["--author", f"{author} <{author}@proxer>"]
        return args

    def history(self, limit: int = 30, path: str | None = None) -> list[dict]:
        """The last commits, newest first; with ``path`` only those that changed that file (a path the file
        browser shows; a deleted file still has its commits)."""
        only = ["--", f":(literal){path}"] if path else []
        out = self._git("log", f"-{limit}", "--pretty=format:%h%x1f%an%x1f%aI%x1f%s", *only)
        rows = []
        for line in out.splitlines():
            h, author, date, subject = line.split("\x1f", 3)
            rows.append({"hash": h, "author": author, "date": date, "subject": subject})
        return rows

    def head(self) -> str | None:
        """The full hash of the last commit (None: no commit yet, or git does not answer)."""
        try:
            return self._git("rev-parse", "--verify", "--quiet", "HEAD", warn=False).strip() or None
        except (subprocess.CalledProcessError, OSError):
            return None

    def commit_detail(self, ref: str, scrub: Callable[[str], str] = lambda text: text) -> dict | None:
        """One commit with its files and their diff against the first parent (the first commit: against
        nothing). None when ``ref`` is not a commit hash of this workspace. Read-only and bounded:

        - paths the file browser does not show either (``.proxer/``, ``secrets.yml``) are only counted
          (``hidden``), never named or shown;
        - a binary file is listed without content; the diff of a file stops after DIFF_MAX_LINES lines and
          all diffs together after DIFF_MAX_BYTES; only the first DIFF_MAX_FILES files get one at all
          (``truncated`` says so per file);
        - every diff passes ``scrub`` (the caller masks credentials) before it leaves the store."""
        if not COMMIT_RE.match(ref):
            return None
        try:
            meta = self._git("show", "-s", "--format=%H%x1f%h%x1f%an%x1f%aI%x1f%s%x1f%P", f"{ref}^{{commit}}",
                             warn=False).rstrip("\n").split("\x1f")
        except (subprocess.CalledProcessError, OSError):
            return None
        full, short, author, date, subject, parents = meta
        base = parents.split()[0] if parents.split() else self._git("hash-object", "-t", "tree", os.devnull).strip()
        diff = ("diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color")
        status = self._git(*diff, "--name-status", "-z", base, full).split("\0")
        kinds = dict(zip(status[1::2], status[0::2], strict=False))
        files: list[dict] = []
        hidden, budget = 0, DIFF_MAX_BYTES
        for entry in self._git(*diff, "--numstat", "-z", base, full).split("\0"):
            if entry.count("\t") < 2:
                continue
            added, deleted, path = entry.split("\t", 2)
            if not visible_path(path):
                hidden += 1
                continue
            binary = added == "-"
            f = {"path": path, "status": {"A": "added", "D": "deleted"}.get(kinds.get(path, "M"), "modified"),
                 "binary": binary, "added": 0 if binary else int(added), "deleted": 0 if binary else int(deleted),
                 "diff": None, "truncated": False}
            files.append(f)
            if binary:
                continue
            if len(files) > DIFF_MAX_FILES or budget <= 0:
                f["truncated"] = True
                continue
            patch = self._git(*diff, "-U3", base, full, "--", f":(literal){path}")
            lines = patch[patch.find("\n@@") + 1:].splitlines() if "\n@@" in patch else []
            if len(lines) > DIFF_MAX_LINES:
                lines, f["truncated"] = lines[:DIFF_MAX_LINES], True
            text = scrub("\n".join(lines))
            if len(text) > budget:
                text, f["truncated"], budget = text[:budget].rsplit("\n", 1)[0], True, 0  # the last one shown
            budget -= len(text)
            f["diff"] = text
        return {"id": full, "hash": short, "author": author, "date": date, "subject": subject, "files": files,
                "hidden": hidden}

    def file_at(self, ref: str, path: str) -> tuple[str, str | None] | None:
        """A file as one commit left it: (the commit's short hash, its text). The text is None when the commit has no
        such file, or one that is no text of at most 256 KiB. None: ``ref`` is no commit of this workspace, or the
        path is one the file browser does not show. Read-only."""
        if not COMMIT_RE.match(ref) or not visible_path(path) or path.startswith(("/", "-")) \
                or ".." in path.split("/"):
            return None
        try:
            short = self._git("rev-parse", "--short", "--verify", "--quiet", f"{ref}^{{commit}}", warn=False).strip()
            if not short:
                return None
            kind = self._git("ls-tree", short, "--", f":(literal){path}", warn=False).split()
            if len(kind) < 3 or kind[0] != "100644" or kind[1] != "blob":
                return short, None  # not there, or a link, a folder, a program
            if int(self._git("cat-file", "-s", kind[2], warn=False).strip() or 0) > 256 * 1024:
                return short, None
            return short, self._git("cat-file", "blob", kind[2], warn=False)
        except (subprocess.CalledProcessError, OSError, ValueError):
            return None

    def _git(self, *args: str, warn: bool = True) -> str:
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": os.environ.get("PROXER_GIT_NAME", "Proxer"),
            "GIT_AUTHOR_EMAIL": os.environ.get("PROXER_GIT_EMAIL", "proxer@localhost"),
        }
        env.setdefault("GIT_COMMITTER_NAME", env["GIT_AUTHOR_NAME"])
        env.setdefault("GIT_COMMITTER_EMAIL", env["GIT_AUTHOR_EMAIL"])
        try:
            res = subprocess.run(["git", *args], cwd=self.root, env=env, capture_output=True, text=True, check=True)
        except subprocess.CalledProcessError as e:
            if not warn:  # the caller expects that this can fail (a hash somebody typed)
                raise
            # Only the subcommand and git's own message: never the arguments (commit messages, authors).
            log.warning("git %s failed in %s (exit %s): %s", args[0] if args else "", self.root, e.returncode,
                        " ".join((e.stderr or "").split())[:300])
            raise
        if args and args[0] == "commit" and self.on_commit:
            self.on_commit()
        return res.stdout


def _base_split(inp: dict) -> list[tuple[str, dict]]:
    """The modules that replace ``base`` and their inputs, from the inputs of a ``base`` entry."""
    def take(pairs: dict[str, str]) -> dict:
        return {new: inp[old] for old, new in pairs.items() if old in inp}
    return [
        ("disks", {}),
        ("qemu-guest-agent", {}),
        ("timezone", take({"timezone": "timezone"})),
        ("apt", take({"extra_packages": "packages", "upgrade": "upgrade"})),
        ("unattended-upgrades", take({"unattended_upgrades": "enabled", "auto_reboot": "auto_reboot",
                                      "reboot_time": "reboot_time"})),
        ("ssh-hardening", take({"ssh_hardening": "enabled"})),
        ("journald", take({"journal_max": "max_use"})),
    ]


def _router_split(inp: dict) -> list[tuple[str, dict]]:
    """The modules that replace the all-in-one ``router`` and their inputs. The optional parts (DHCP, DNS,
    firewall, port forwards) become a module only where they were switched on."""
    def take(pairs: dict[str, str]) -> dict:
        return {new: inp[old] for old, new in pairs.items() if old in inp}
    out = [("router", take({"wan": "wan", "lan": "lan", "nat": "nat"}))]
    if _on(inp.get("dns_forwarder")):
        out.append(("dns-forwarder", take({"lan": "interface", "upstream_dns": "upstream",
                                           "local_domain": "local_domain"})))
    if _on(inp.get("dhcp")):
        dhcp = take({"lan": "interface", "dhcp_start": "start", "dhcp_end": "end", "dhcp_lease": "lease",
                     "dhcp_gateway": "gateway", "dhcp_dns": "dns", "static_leases": "static_leases"})
        upstream = inp.get("upstream_dns")
        if not dhcp.get("dns") and not _on(inp.get("dns_forwarder")) and isinstance(upstream, list) and upstream:
            # Without the forwarder the old module handed out the upstream servers (port left off).
            dhcp["dns"] = [str(u).replace("#53", "") for u in upstream]
        out.append(("dhcp-server", dhcp))
    if _on(inp.get("firewall")):
        out.append(("router-firewall", take({"wan": "wan", "lan": "lan", "trust_lan": "trust_lan",
                                             "input_allow": "input_allow", "allow_from_wan": "allow_from_wan"})))
    if inp.get("port_forwards"):
        out.append(("port-forward", take({"wan": "wan", "lan": "lan", "port_forwards": "forwards"})))
    return out


def _on(value: Any) -> bool:
    """A switch as a hand-edited file may hold it. An expression (``${param}``) counts as on: the module
    is then on the machine and reads the value."""
    return value is True or (isinstance(value, str) and value.strip().lower() not in ("", "false", "no", "0", "off"))


# Old module id -> (what replaces an entry of it, the inputs only the old module had).
SPLIT_MODULES: dict[str, tuple[Any, frozenset[str]]] = {
    "base": (_base_split, frozenset({"extra_packages", "unattended_upgrades", "ssh_hardening", "journal_max",
                                     "timezone", "upgrade", "auto_reboot", "reboot_time"})),
    "router": (_router_split, frozenset({"dhcp", "dns_forwarder", "firewall", "port_forwards", "dhcp_start",
                                         "dhcp_end", "dhcp_lease", "dhcp_gateway", "dhcp_dns", "static_leases",
                                         "upstream_dns", "local_domain", "trust_lan", "input_allow",
                                         "allow_from_wan"})),
}


def split_selections(selections: list, old_ids: set[str] | None = None) -> list:
    """A list of module entries (``{id, inputs}``) with every entry of a split-up module replaced by the
    modules that took over, in its place. A ``router`` entry that is already the new, smaller module (none
    of the old inputs) and modules the list names itself already stay as they are."""
    old_ids = set(SPLIT_MODULES) if old_ids is None else old_ids
    present = {s.get("id") for s in selections if isinstance(s, dict)}
    out: list = []
    for sel in selections:
        mid = sel.get("id") if isinstance(sel, dict) else None
        if mid not in old_ids:
            out.append(sel)
            continue
        split, old_keys = SPLIT_MODULES[mid]
        inputs = sel.get("inputs") if isinstance(sel.get("inputs"), dict) else {}
        if mid == "router" and not (old_keys & set(inputs)):
            out.append(sel)  # nothing of the old module in it
            continue
        for new_id, new_inputs in split(inputs):
            if new_id != mid and new_id in present:
                continue  # the list sets that module itself: its entry wins
            out.append({"id": new_id, **({"inputs": new_inputs} if new_inputs else {})})
    return out


def input_secret_name(scope: str, module_id: str, key: str) -> str:
    """Vault entry of one secret module input: inputs/<vm or _baseline>/<module id>/<key>, with the copy's name
    between module and key for ``<module id>@<instance>``."""
    return f"{INPUTS_PREFIX}{scope}/{module_id.replace('@', '/', 1)}/{key}"


def _users(key: str, scope: str, origin: str, users: list[LoginUser], keep: list[str]) -> tuple[str, dict, str]:
    """The area Users of the baseline or of a machine as a selection of Proxer's own module (builtin/proxer-users).
    ``keep``: accounts the other of the two lists has, which this one must not take away."""
    return key, {"users": [u.model_dump(mode="json") for u in users], "keep": keep, "scope": scope}, origin


def _drop_unknown_inputs(selections: list, mods: dict[str, Module]) -> None:
    """Values for inputs a module does not have do nothing, and could be secrets of an older version of
    it: they are not written to git. Selections of unknown modules are kept as they are."""
    for sel in selections:
        mod = mods.get(sel.key)
        if mod and not mod.errors:
            for key in [k for k in sel.inputs if k not in mod.inputs]:
                sel.inputs.pop(key)


def visible_path(rel: str) -> bool:
    """May the UI and the API show this workspace path (file browser, history)? Not git's own files, not
    the runtime data in .proxer/ and no secrets.yml of an old workspace."""
    parts = Path(rel).parts
    return bool(parts) and "\0" not in rel and not {".git", ".proxer"} & {*parts} and parts[-1] != "secrets.yml"


def editable_file(f: Path) -> str | None:
    """The text of a module's templates/ or files/ entry if the editor can edit it (plain name, UTF-8,
    up to 256 KiB), else None. Saving a module from the editor replaces only these."""
    if not f.is_file() or f.is_symlink() or not FILE_NAME_RE.match(f.name) or f.stat().st_size > 256 * 1024:
        return None
    try:
        return f.read_text()
    except (UnicodeDecodeError, OSError):
        return None


@dataclass
class Change:
    """What Store.change() did: ``commit`` is the short hash of the commit that holds the change (None:
    nothing differed, or git failed), ``pending`` says files are written but not committed yet (this
    change, or an earlier one git still refuses), ``paths`` are the files of the change."""
    message: str
    author: str | None = None
    commit: str | None = None
    pending: bool = False
    paths: list[str] = field(default_factory=list)


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None  # gone (or a folder, a broken link): only "is it the same as before" matters


def _write_yaml(path: Path, data: dict) -> None:
    """Atomic: a crash or a parallel reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
    tmp.write_text(_yaml_text(data))
    tmp.replace(path)


def _yaml_text(data: dict) -> str:
    return ("# Managed by Proxer. Safe to edit by hand; the UI reads this file.\n"
            + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
