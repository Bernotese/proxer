"""Give a machine another name, everywhere the workspace and Proxer's own notes know it by the old one.

A name is a key in many places: the file of the machine, the jobs, apps and connections that name it, its secrets
and what they are approved for, the machine groups, and the state files in ``.proxer``. They cannot all change in
one atomic step, so the change is written down first (``.proxer/rename.json``) and then rolled forward. Every step
finds out for itself whether it is done already, so one that was cut off is finished by doing the same again: at
the next start of Proxer, or when somebody sends the same rename once more. Nothing is ever rolled back.

Only the workspace changes here, in one commit. Proxmox and the DNS servers follow in a run (``vm-rename``, see
Engine.renamed), which can be repeated as well.

Free text is left alone: an address typed into a module's input may be meant exactly as it stands. ``mentions``
lists where the old name still appears in one.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from . import yamlcache
from .access import Access
from .engine.freesteps import steps_named, version_of_step
from .engine.service import Engine
from .engine.vms import find_row
from .jobs import JobRunner
from .models import NAME_RE, RESERVED_NAMES, Host, JobDef, Machine
from .notesfolder import NotesFolderWriter
from .proxmox import ProxmoxError
from .store import INPUTS_PREFIX, JOB_SECRETS, Store, _write_yaml

log = logging.getLogger(__name__)

JOURNAL = "rename.json"
FOLDERS = ("vms", "hosts", "apps", "jobs", "integrations", "certificates")
# Fields whose text says nothing about which machine is meant
NOT_A_MENTION = {"description", "name", "id", "tags", "image", "type", "action", "ssh_keys", "note"}
MAX_MENTIONS = 50
SECRET_BY_NAME = re.compile(r"\bsecret\s*\([^)]*\bvm\.name")


class RenameError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def _swap(names: Any, old: str, new: str) -> Any:
    if not isinstance(names, list) or old not in names:
        return names
    return list(dict.fromkeys(new if n == old else n for n in names))


def _set(data: Any, key: str, old: str, new: str) -> None:
    if isinstance(data, dict):
        if data.get(key) == old:
            data[key] = new
        elif isinstance(data.get(key), list):
            data[key] = _swap(data[key], old, new)


def _dicts(v: Any) -> Iterator[dict]:
    yield from (d for d in v if isinstance(d, dict)) if isinstance(v, list) else ()


def _scope(scope: Any, old: str, new: str) -> None:
    for key in ("names", "exclude"):
        _set(scope, key, old, new)


def _secret_names(v: Any, old: str, new: str) -> Any:
    """References to the machine's stored secret inputs (vault:inputs/<name>/..., ${secret:inputs/<name>/...})."""
    if isinstance(v, str):
        return _inputs_of(old).sub(f"{INPUTS_PREFIX}{new}/", v)
    if isinstance(v, dict):
        return {k: _secret_names(x, old, new) for k, x in v.items()}
    return [_secret_names(x, old, new) for x in v] if isinstance(v, list) else v


def _inputs_of(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9_./-]){re.escape(INPUTS_PREFIX + name)}/")


def rewrite(rel: str, data: Any, old: str, new: str) -> Any:
    """The content of a workspace file with every reference to the machine changed. Doing it twice changes nothing
    more. Read as plain data, so what a newer or older version wrote there stays."""
    data = _secret_names(data, old, new)
    if not isinstance(data, dict):
        return data
    folder = rel.partition("/")[0]
    if rel in (f"vms/{old}.yaml", f"hosts/{old}.yaml"):
        data["name"] = new
    elif rel == "baseline.yaml":
        _set(data, "exclude", old, new)
    elif rel == "proxer.yaml":
        _set(data.get("documentation"), "machine", old, new)
        _set(data.get("ai"), "machine", old, new)
        _set(data.get("ai"), "old_machine", old, new)
    elif rel == "energy.yaml":
        for meter in _dicts(data.get("meters")):
            measures = meter.get("measures")
            if isinstance(measures, dict) and measures.get("kind") == "machine":
                _set(measures, "id", old, new)
    elif folder == "apps":
        _set(data, "machine", old, new)
        needs = data.get("needs")
        _set(needs.get("database") if isinstance(needs, dict) else None, "machine", old, new)
    elif folder == "jobs":
        for step in (s for stage in _dicts(data.get("stages")) for s in _dicts(stage.get("steps"))):
            _scope(step.get("hosts"), old, new)
            options = step.get("options")
            if isinstance(options, dict):
                for key in ("pilot", "vm", "host"):
                    _set(options, key, old, new)
                _set(options.get("nfs"), "machines", old, new)
    elif folder == "integrations":
        config = data.get("config")
        if isinstance(config, dict):
            for host in _dicts(config.get("proxy_hosts")):
                _set(host, "vm", old, new)
            for share in _dicts(config.get("nfs")):
                _set(share, "machines", old, new)
            _set(config, "machine", old, new)
            rule = config.get("machines")
            _scope(rule.get("hosts") if isinstance(rule, dict) else None, old, new)
    return data


def mentions(rel: str, data: Any, name: str) -> list[str]:
    """Where a free text of a file still has the name as a word: ``jobs/x.yaml: params.host.default``. The place
    only, never the text."""
    word = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])")
    out: list[str] = []

    def walk(v: Any, path: str) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                if k not in NOT_A_MENTION or isinstance(x, (dict, list)) and k != "tags":
                    walk(x, f"{path}.{k}" if path else str(k))
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(x, f"{path}[{i}]")
        elif isinstance(v, str) and word.search(v):
            out.append(f"{rel}: {path}")

    walk(data, "")
    return out


class Renamer:
    def __init__(self, store: Store, engine: Engine, runner: JobRunner, access: Access):
        self.store, self.engine, self.runner, self.access = store, engine, runner, access
        self.notes: NotesFolderWriter | None = None  # the documentation's folder on a machine
        self._cut_off: tuple[str, str] | None = None  # a rename that began and stopped, until it is finished

    def blocked(self) -> str | None:
        """Why nothing may be changed and no run may start now: with half of a rename done, a new machine could take
        one of the two names, and its file would be overwritten."""
        if not self._cut_off:
            return None
        old, new = self._cut_off
        return (f"the rename of {old} to {new} was cut off: rename {old} to {new} once more, or restart Proxer. Until "
                "it is finished nothing else can be changed")

    @property
    def journal(self) -> Path:
        return self.store.state_dir / JOURNAL

    def pending(self) -> dict[str, Any] | None:
        """The rename that was cut off, if there is one."""
        data = self.store._json(JOURNAL, {})
        good = isinstance(data, dict) and all(NAME_RE.match(str(data.get(k) or "")) for k in ("old", "new"))
        return data if good else None  # type: ignore[return-value]

    def _files(self) -> Iterator[tuple[str, Path]]:
        for p in [*(self.store.root / f"{f}.yaml" for f in ("baseline", "proxer", "energy")),
                  *(p for d in FOLDERS for p in sorted((self.store.root / d).glob("*.yaml")))]:
            if p.is_file():
                yield p.relative_to(self.store.root).as_posix(), p

    # --- what a person asks for -----------------------------------------------------------------------
    def rename(self, old: str, new: str, actor: str,
               commit: Callable[[str], AbstractContextManager[Any]], run: bool = True,
               source: str = "ui") -> dict[str, Any]:
        """Returns {name, files, mentions, job} (the run ``vm-rename``, None without ``run``). Raises RenameError with
        nothing changed; any other exception means the rename has begun and is finished by calling this again (or by
        the next start)."""
        with self.store.lock:
            cut_off = self.pending()
            if cut_off and (cut_off["old"], cut_off["new"]) != (old, new):
                self._finish(cut_off, commit)
                cut_off = None
            if cut_off is None:
                cut_off = self._begin(old, new, actor, run, source)
            return self._finish(cut_off, commit)

    def resume(self) -> None:
        """At the start of Proxer, before anything reads the workspace: finish what was cut off."""
        with self.store.lock:
            if j := self.pending():
                log.warning("the rename of %s to %s was interrupted: going on with it", j["old"], j["new"])
                self._finish(j, None)

    def _finish(self, j: dict[str, Any], commit: Callable[[str], AbstractContextManager[Any]] | None
                ) -> dict[str, Any]:
        """The journal stays until the run is there, so that neither gets lost."""
        self._cut_off = (j["old"], j["new"])
        out = self._forward(j, commit)
        self._cut_off = None  # the names are settled, whatever becomes of the run
        job = None
        if j.get("run"):
            try:
                job = self.runner.submit("vm-rename", j["new"], {"old": j["old"]}, source=str(j.get("source") or "ui"),
                                         actor=j.get("actor"))
            except Exception as e:  # an apply and a dns-apply do the same
                log.warning("the run for the new name %s did not start: %s", j["new"], e)
                if commit is not None:  # somebody is there to be told
                    self.journal.unlink(missing_ok=True)
                    raise RenameError(f"{j['old']} is named {j['new']} now, but the run for Proxmox and DNS did not "
                                      f"start ({e}): roll the machine out instead", 409) from e
        self.journal.unlink(missing_ok=True)
        return {**out, "job": job}

    def _begin(self, old: str, new: str, actor: str, run: bool, source: str) -> dict[str, Any]:
        kind = self.store.name_taken(old)
        if kind is None:
            raise RenameError(f"no machine named {old}", 404)
        if not NAME_RE.match(new) or new in RESERVED_NAMES:
            raise RenameError("the new name: lowercase letters, digits and dashes, starting with a letter, at most 63 "
                              "characters, and not 'new' or 'edit'")
        if new == old:
            raise RenameError(f"the machine is named {old} already")
        if self.store.name_taken(new):
            raise RenameError(f"a machine named {new} already exists", 409)
        machine = self.store.try_machine(old)
        if machine is None:
            raise RenameError(f"{kind}s/{old}.yaml does not load: repair it first")
        if (self.store.state_dir / "restores" / f"{old}.json").exists():
            raise RenameError(f"a restore of {old} was interrupted and is not finished: restore it once more first",
                              409)
        self._know_vmid(machine)
        vault = self.store.vault
        if vault.path.exists() and vault.list(f"{INPUTS_PREFIX}{new}/"):
            raise RenameError(f"the secret store has entries of a machine named {new} already "
                              f"({INPUTS_PREFIX}{new}/...): delete them first, or take another name", 409)
        word = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(old)}(?![A-Za-z0-9_-])")
        files, versions = [], {}
        for rel, path in self._files():
            text = path.read_text()
            try:
                before = yamlcache.load(text)
                after = rewrite(rel, yamlcache.load(text), old, new)
            except yaml.YAMLError:
                if word.search(text):
                    raise RenameError(f"{rel} does not load and names {old}: repair it first") from None
                continue
            if after == before:
                continue
            files.append(rel)
            if rel.startswith("jobs/") and (moved := self._step_versions(before, after)):
                versions[JOB_SECRETS + path.stem] = moved
        self._readable()
        # What is left of an earlier machine with the new name must not become this one's.
        self._forget(new)
        j = {"kind": kind, "old": old, "new": new, "actor": actor, "vmid": getattr(machine, "vmid", None),
             "run": run, "source": source, "files": [*files, f"{kind}s/{new}.yaml"], "versions": versions}
        self.store._save_json(JOURNAL, j)
        return j

    def _readable(self) -> None:
        """The state files are read forgivingly everywhere, and one that cannot be read counts as empty. Here that
        would leave the old name in it, so look first."""
        try:
            self.access.check()
            for p in self.store.state_dir.glob("*.json"):
                p.read_text()
        except (OSError, ValueError) as e:
            raise RenameError(f"a state file of Proxer cannot be read ({e}): nothing was renamed", 500) from None

    def _know_vmid(self, vm: Machine) -> None:
        """A machine whose VM ID is written down nowhere is found on Proxmox by its name: under another name it
        would be built a second time. So its VM ID goes into the file first."""
        if isinstance(vm, Host) or vm.vmid or vm.name in self.engine.known_vmids():
            return
        c = self.engine._client_or_none()
        if c is None:
            raise RenameError(f"Proxmox cannot be asked now, and the VM ID of {vm.name} is not known yet: under "
                              "another name it could be built a second time. Repair the connection first", 409)
        try:
            row = find_row(vm, c.get("/cluster/resources", type="vm") or [])
        except ProxmoxError as e:
            raise RenameError(f"Proxmox does not answer, and the VM ID of {vm.name} is not known yet: {e}",
                              502) from None
        finally:
            c.close()
        if row:
            self.store.set_vmid(vm.name, int(row["vmid"]))
            vm.vmid = int(row["vmid"])

    @staticmethod
    def _step_versions(before: dict, after: dict) -> dict[str, list[str]]:
        """{step: [version before, after]} of the steps that use secrets themselves: an approval holds for what a
        step does and on which machines, and that is the same as before, under another name."""
        try:
            was, now = steps_named(JobDef(**before)), steps_named(JobDef(**after))
        except (ValidationError, TypeError, ValueError):
            return {}
        both = {k: [version_of_step(was[k]), version_of_step(now[k])] for k in was if k in now}
        return {k: v for k, v in both.items() if v[0] != v[1]}

    # --- rolling forward ------------------------------------------------------------------------------
    def _forward(self, j: dict[str, Any], commit: Callable[[str], AbstractContextManager[Any]] | None
                 ) -> dict[str, Any]:
        old, new, kind = j["old"], j["new"], j["kind"]
        message, actor = f"proxer: rename {kind} {old} to {new}", str(j.get("actor") or "user")
        self._state(old, new, j.get("vmid"))
        self._secrets(old, new, j.get("versions") or {}, actor)
        with commit(message) if commit else nullcontext():
            left = self._workspace(kind, old, new)
        try:  # what an earlier attempt had written is not in the commit above
            self.store.commit(message, author=actor.replace(":", "-"), paths=[str(f) for f in j["files"]])
        except (subprocess.CalledProcessError, OSError) as e:
            log.warning("%r is saved but not committed yet: %s", message, type(e).__name__)
        self.access.rename(old, new)
        self.runner.renamed(old, new)
        log.info("machine %s is now named %s (%d files)", old, new, len(j["files"]))
        return {"name": new, "files": sorted(set(j["files"]) - {f"{kind}s/{old}.yaml"}), "mentions": left}

    def _workspace(self, kind: str, old: str, new: str) -> list[str]:
        left: list[str] = []
        mine = f"{kind}s/{old}.yaml"
        for rel, path in list(self._files()):
            try:
                data = yamlcache.load(path.read_text())
            except yaml.YAMLError:
                continue
            after = rewrite(rel, yamlcache.load(path.read_text()), old, new)
            if rel == mine:
                rel, path = f"{kind}s/{new}.yaml", path.with_name(f"{new}.yaml")
            if after != data:
                _write_yaml(path, after)
            left += mentions(rel, after, old)
        (self.store.root / mine).unlink(missing_ok=True)
        # A module that names the entry itself: its files belong to whoever wrote it
        for p in sorted(self.store.modules_dir.rglob("*")):
            try:
                if not p.is_file() or p.stat().st_size > 1_000_000:
                    continue
                text, rel = p.read_text(), p.relative_to(self.store.root).as_posix()
                if _inputs_of(old).search(text):
                    left.append(f"{rel}: a secret of {old}")
                if SECRET_BY_NAME.search(text):
                    left.append(f"{rel}: a secret that is named after the machine")
            except (OSError, UnicodeDecodeError):
                continue
        return left[:MAX_MENTIONS]

    def _secrets(self, old: str, new: str, versions: dict[str, dict[str, list[str]]], actor: str) -> None:
        """The machine's stored inputs and what is approved for it. Nothing is approved that was not before."""
        if not self.store.vault.path.exists():
            return
        self.store.grants.load()  # the first list, from the names as they are

        def grants(table: dict[str, Any]) -> None:
            if old in table:
                table[new] = table.pop(old)
            for place, mods in table.items():
                for key, names in mods.items():
                    if move := (versions.get(place) or {}).get(key):
                        for e in names.values():
                            if e.get("version") == move[0]:
                                e["version"] = move[1]
                    for name in [n for n in names if n.startswith(f"{INPUTS_PREFIX}{old}/")]:
                        names[INPUTS_PREFIX + new + name[len(INPUTS_PREFIX + old):]] = names.pop(name)

        self.store.vault.rename_prefix(f"{INPUTS_PREFIX}{old}/", f"{INPUTS_PREFIX}{new}/", grants, actor)

    def _forget(self, name: str) -> None:
        self.access.forget(machine=name)
        self.store.forget_update(name)
        for f in ("outputs.json", "hosts.json", "analysis.json", "survey.json"):
            data = self.store._json(f, {})
            if isinstance(data, dict) and data.pop(name, None) is not None:
                self.store._save_json(f, data)
        self.engine.open.renamed(name, None)
        if self.notes:
            self.notes.forget(name)
        if self.store.vault.path.exists() and name in (self.store.vault.grants() or {}):
            with self.store.vault.edit_grants() as table:
                table.pop(name, None)

    def _state(self, old: str, new: str, vmid: int | None) -> None:
        store = self.store
        for p in store.state_dir.glob("*.json"):
            p.read_text()  # raises, see _readable

        def own(v: Any) -> Any:
            """Entries say whose they are."""
            if isinstance(v, dict):
                return {k: new if k in ("vm", "machine") and x == old else own(x) for k, x in v.items()}
            return [own(x) for x in v] if isinstance(v, list) else v

        for f in ("outputs.json", "updates.json", "vulns.json", "hosts.json", "analysis.json", "survey.json",
                  "drift.json", "integrations.json", "drafts.json"):
            data = store._json(f, {})
            after = own(data)
            if isinstance(after, dict) and old in after and f not in ("drift.json", "integrations.json", "drafts.json"):
                after[new] = after.pop(old)
            if after != data:
                store._save_json(f, after)
        self._told(old, new)
        self.engine.open.renamed(old, new)
        self.engine.service_state.rename(old, new)
        self.engine.space_state.rename(old, new)
        self.engine.sizing_state.rename(old, new)
        self.engine.restores.rename(old, new)
        if self.notes:
            self.notes.renamed(old, new)
        ssh, a, b = store.state_dir / "ssh", f"{old}-{vmid or 0}", f"{new}-{vmid or 0}"
        for folder in ("known_hosts", "rekey"):
            src = ssh / folder / a
            if not src.exists():
                continue
            if folder == "known_hosts":  # the file is this machine's alone, and its lines name the old alias
                lines = [f"{b} {line.partition(' ')[2]}" for line in src.read_text().splitlines() if " " in line]
                tmp = src.with_name(f".{b}.tmp")
                tmp.write_text("".join(f"{line}\n" for line in lines))
                tmp.replace(src)
            src.replace(ssh / folder / b)

    def _told(self, old: str, new: str) -> None:
        """What the notifications know, so that the same news is not sent again under the new name."""
        state = self.store.load_notify_state()
        after = dict(state)
        if isinstance(state.get("updates_known"), dict):
            after["updates_known"] = {new if k == old else k: v for k, v in state["updates_known"].items()}
        if isinstance(state.get("drift_known"), list):
            def key(text: str) -> str:
                try:
                    parts = json.loads(text)
                except ValueError:
                    return text
                if not isinstance(parts, list) or len(parts) < 2 or parts[1] != old:
                    return text
                return json.dumps([parts[0], new, *parts[2:]], sort_keys=True, default=str)
            after["drift_known"] = sorted(key(str(k)) for k in state["drift_known"])
        if after != state:
            self.store.save_notify_state(after)
