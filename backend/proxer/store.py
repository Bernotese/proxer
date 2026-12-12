"""The workspace is a git repository holding the desired state (spec) and the generated IaC."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import yaml

from .catalog import load_catalog
from .models import VM, Settings

GITIGNORE = """\
# Managed by Proxer
terraform/.terraform/
terraform/*.tfstate
terraform/*.tfstate.*
terraform/.terraform.lock.hcl.bak
.proxer/
ansible/host_vars/*/secrets.yml
*.retry
"""


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.vms_dir = root / "vms"
        self.state_dir = root / ".proxer"  # runtime data, not committed

    # --- setup -----------------------------------------------------------
    def init(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.vms_dir.mkdir(exist_ok=True)
        self.state_dir.mkdir(exist_ok=True)
        if not (self.root / "proxer.yaml").exists():
            self.save_settings(Settings(), commit=False)
        gi = self.root / ".gitignore"
        if not gi.exists():
            gi.write_text(GITIGNORE)
        if not (self.root / ".git").exists():
            self._git("init", "-q", "-b", "main")
            self.commit("proxer: initialize workspace")

    # --- settings --------------------------------------------------------
    def load_settings(self) -> Settings:
        data = yaml.safe_load((self.root / "proxer.yaml").read_text()) or {}
        return Settings(**data)

    def save_settings(self, s: Settings, commit: bool = True) -> None:
        _write_yaml(self.root / "proxer.yaml", s.model_dump(mode="json"))
        if commit:
            self.commit("proxer: update settings")

    # --- vms ---------------------------------------------------------------
    def list_vms(self) -> list[VM]:
        return [self._read_vm(p) for p in sorted(self.vms_dir.glob("*.yaml"))]

    def get_vm(self, name: str) -> VM | None:
        p = self.vms_dir / f"{name}.yaml"
        return self._read_vm(p) if p.exists() else None

    def save_vm(self, vm: VM) -> None:
        """Secret app vars are split out into .proxer/secrets.yml so they never reach git."""
        catalog = load_catalog()
        secrets = self.load_secrets()
        mine = secrets.get(vm.name, {})
        vm = vm.model_copy(deep=True)
        for sel in vm.apps:
            app = catalog.get(sel.id)
            for var in (app.vars if app else []):
                if var.type != "secret":
                    continue
                value = sel.vars.pop(var.key, None)
                if value:  # empty means "keep the stored value"
                    mine[app.var_name(var.key)] = value
        if mine:
            secrets[vm.name] = mine
        self._save_secrets(secrets)
        _write_yaml(self.vms_dir / f"{vm.name}.yaml", vm.model_dump(mode="json", exclude_none=True))

    def load_secrets(self) -> dict[str, dict]:
        p = self.state_dir / "secrets.yml"
        return (yaml.safe_load(p.read_text()) or {}) if p.exists() else {}

    def secret_keys(self, name: str) -> list[str]:
        return sorted(self.load_secrets().get(name, {}))

    def _save_secrets(self, secrets: dict) -> None:
        p = self.state_dir / "secrets.yml"
        p.write_text(yaml.safe_dump(secrets))
        p.chmod(0o600)

    def delete_vm(self, name: str) -> bool:
        p = self.vms_dir / f"{name}.yaml"
        if not p.exists():
            return False
        p.unlink()
        secrets = self.load_secrets()
        if secrets.pop(name, None) is not None:
            self._save_secrets(secrets)
        return True

    # --- runtime state -------------------------------------------------------
    def load_outputs(self) -> dict:
        p = self.state_dir / "outputs.json"
        return json.loads(p.read_text()) if p.exists() else {}

    def save_outputs(self, outputs: dict) -> None:
        (self.state_dir / "outputs.json").write_text(json.dumps(outputs, indent=2))

    def _read_vm(self, p: Path) -> VM:
        return VM(**(yaml.safe_load(p.read_text()) or {}))

    # --- git -------------------------------------------------------------
    def commit(self, message: str) -> bool:
        self._git("add", "-A")
        if not self._git("status", "--porcelain").strip():
            return False
        self._git("commit", "-q", "-m", message)
        return True

    def history(self, limit: int = 30) -> list[dict]:
        out = self._git("log", f"-{limit}", "--pretty=format:%h%x1f%an%x1f%aI%x1f%s")
        rows = []
        for line in out.splitlines():
            h, author, date, subject = line.split("\x1f", 3)
            rows.append({"hash": h, "author": author, "date": date, "subject": subject})
        return rows

    def _git(self, *args: str) -> str:
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": os.environ.get("PROXER_GIT_NAME", "Proxer"),
            "GIT_AUTHOR_EMAIL": os.environ.get("PROXER_GIT_EMAIL", "proxer@localhost"),
        }
        env.setdefault("GIT_COMMITTER_NAME", env["GIT_AUTHOR_NAME"])
        env.setdefault("GIT_COMMITTER_EMAIL", env["GIT_AUTHOR_EMAIL"])
        res = subprocess.run(["git", *args], cwd=self.root, env=env, capture_output=True, text=True, check=True)
        return res.stdout


def _write_yaml(path: Path, data: dict) -> None:
    path.write_text("# Managed by Proxer. Safe to edit by hand; the UI reads this file.\n"
                    + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
