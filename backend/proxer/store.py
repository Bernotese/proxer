"""The workspace: a git repository that holds the whole desired state as YAML.

    proxer.yaml        settings
    vms/<name>.yaml    VMs
    images/<id>.yaml   OS images that become templates
    modules/<id>/      your own modules (override built-in ones with the same id)
    schedules.yaml     cron schedules
    AGENTS.md          how the files fit together (for people and AIs); rewritten on start
    .proxer/           runtime data, git-ignored: jobs, drift, secrets, addresses, SSH state
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import yaml

from .engine.modules import Module, load_modules
from .models import VM, Image, Schedules, Settings

GITIGNORE = """\
# Managed by Proxer
.proxer/
"""

AGENTS_MD = Path(__file__).parent / "AGENTS.workspace.md"


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.vms_dir = root / "vms"
        self.images_dir = root / "images"
        self.modules_dir = root / "modules"
        self.state_dir = root / ".proxer"  # runtime data, not committed

    # --- setup -----------------------------------------------------------
    def init(self) -> None:
        from .engine.images import BUILTIN_IMAGES

        self.root.mkdir(parents=True, exist_ok=True)
        for d in (self.vms_dir, self.images_dir, self.modules_dir, self.state_dir):
            d.mkdir(exist_ok=True)
        if not (self.root / "proxer.yaml").exists():
            self.save_settings(Settings(), commit=False)
        if not any(self.images_dir.glob("*.yaml")) and not (self.state_dir / "images-seeded").exists():
            for img in BUILTIN_IMAGES:
                self.save_image(img)
            (self.state_dir / "images-seeded").write_text("1")
        if not (self.root / "schedules.yaml").exists():
            self.save_schedules(Schedules())
        keep = self.modules_dir / ".gitkeep"
        if not keep.exists():
            keep.write_text("")
        gi = self.root / ".gitignore"
        if not gi.exists() or "terraform" in gi.read_text():
            gi.write_text(GITIGNORE + ("\n# Left over from Proxer 0.1\nterraform/.terraform/\nterraform/*.tfstate*\n"
                                       "ansible/host_vars/*/secrets.yml\n" if (self.root / "terraform").exists()
                                       else ""))
        if AGENTS_MD.exists():
            (self.root / "AGENTS.md").write_text(AGENTS_MD.read_text())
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

    # --- modules -----------------------------------------------------------
    def modules(self) -> dict[str, Module]:
        return load_modules(self.modules_dir)

    # --- vms ---------------------------------------------------------------
    def list_vms(self) -> list[VM]:
        return [self._read_vm(p) for p in sorted(self.vms_dir.glob("*.yaml"))]

    def get_vm(self, name: str) -> VM | None:
        p = self.vms_dir / f"{name}.yaml"
        return self._read_vm(p) if p.exists() else None

    def save_vm(self, vm: VM) -> None:
        """Secret module inputs are split out into .proxer/secrets.yml so they never reach git."""
        mods = self.modules()
        secrets = self.load_secrets()
        mine = secrets.get(vm.name, {})
        vm = vm.model_copy(deep=True)
        for sel in vm.modules:
            mod = mods.get(sel.id)
            for key, spec in (mod.inputs.items() if mod else []):
                if spec.type != "secret":
                    continue
                value = sel.inputs.pop(key, None)
                if value:  # empty means "keep the stored value"
                    mine[mod.secret_key(key)] = value  # type: ignore[union-attr]
        if mine:
            secrets[vm.name] = mine
        self._save_secrets(secrets)
        _write_yaml(self.vms_dir / f"{vm.name}.yaml", vm.model_dump(mode="json", exclude_none=True))

    def set_vmid(self, name: str, vmid: int) -> None:
        vm = self.get_vm(name)
        if vm and vm.vmid != vmid:
            data = yaml.safe_load((self.vms_dir / f"{name}.yaml").read_text()) or {}
            data["vmid"] = vmid
            _write_yaml(self.vms_dir / f"{name}.yaml", VM(**data).model_dump(mode="json", exclude_none=True))

    def load_secrets(self) -> dict[str, dict]:
        p = self.state_dir / "secrets.yml"
        return (yaml.safe_load(p.read_text()) or {}) if p.exists() else {}

    def secret_keys(self, name: str) -> list[str]:
        return sorted(self.load_secrets().get(name, {}))

    def _save_secrets(self, secrets: dict) -> None:
        self.state_dir.mkdir(exist_ok=True)
        p = self.state_dir / "secrets.yml"
        p.write_text(yaml.safe_dump(secrets))
        p.chmod(0o600)

    def delete_vm(self, name: str) -> bool:
        p = self.vms_dir / f"{name}.yaml"
        if not p.exists():
            return False
        p.unlink()
        self.forget_update(name)
        secrets = self.load_secrets()
        if secrets.pop(name, None) is not None:
            self._save_secrets(secrets)
        return True

    def _read_vm(self, p: Path) -> VM:
        return VM(**(yaml.safe_load(p.read_text()) or {}))

    # --- images ---------------------------------------------------------------
    def list_images(self) -> list[Image]:
        out = []
        for p in sorted(self.images_dir.glob("*.yaml")):
            data = yaml.safe_load(p.read_text()) or {}
            data.setdefault("id", p.stem)
            out.append(Image(**data))
        return out

    def get_image(self, image_id: str) -> Image | None:
        return next((i for i in self.list_images() if i.id == image_id), None)

    def save_image(self, img: Image) -> None:
        _write_yaml(self.images_dir / f"{img.id}.yaml", img.model_dump(mode="json", exclude_none=True))

    def delete_image(self, image_id: str) -> bool:
        p = self.images_dir / f"{image_id}.yaml"
        if not p.exists():
            return False
        p.unlink()
        return True

    # --- schedules --------------------------------------------------------------
    def load_schedules(self) -> Schedules:
        p = self.root / "schedules.yaml"
        data = (yaml.safe_load(p.read_text()) or {}) if p.exists() else {}
        return Schedules(**data)

    def save_schedules(self, s: Schedules) -> None:
        _write_yaml(self.root / "schedules.yaml", s.model_dump(mode="json", exclude_none=True))

    # --- runtime state -------------------------------------------------------
    def _json(self, name: str, default: object) -> object:
        p = self.state_dir / name
        try:
            return json.loads(p.read_text()) if p.exists() else default
        except (ValueError, OSError):
            return default

    def _save_json(self, name: str, data: object) -> None:
        self.state_dir.mkdir(exist_ok=True)
        tmp = self.state_dir / f".{name}.tmp"
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(self.state_dir / name)

    def load_outputs(self) -> dict:
        """Last known VM ID and guest addresses per VM (a cache; Proxmox is the truth)."""
        return self._json("outputs.json", {})  # type: ignore[return-value]

    def save_outputs(self, outputs: dict) -> None:
        self._save_json("outputs.json", outputs)

    def record_address(self, name: str, vmid: int, ips: list[str]) -> None:
        out = self.load_outputs()
        out[name] = {"vm_id": vmid, "ipv4": ips[0] if ips else None}
        self.save_outputs(out)

    def load_drift(self) -> dict:
        return self._json("drift.json", {})  # type: ignore[return-value]

    def save_drift(self, drift: dict) -> None:
        self._save_json("drift.json", drift)

    def load_updates(self) -> dict:
        """Last update check per VM: {name: report} (see engine/updates.py)."""
        return self._json("updates.json", {})  # type: ignore[return-value]

    def save_update(self, name: str, report: dict) -> None:
        data = self.load_updates()
        data[name] = report
        self._save_json("updates.json", data)

    def forget_update(self, name: str) -> None:
        data = self.load_updates()
        if data.pop(name, None) is not None:
            self._save_json("updates.json", data)

    def load_schedule_state(self) -> dict:
        return self._json("schedules.json", {})  # type: ignore[return-value]

    def save_schedule_state(self, data: dict) -> None:
        self._save_json("schedules.json", data)

    # --- git -------------------------------------------------------------
    def commit(self, message: str, author: str | None = None) -> bool:
        self._git("add", "-A")
        if not self._git("status", "--porcelain").strip():
            return False
        args = ["commit", "-q", "-m", message]
        if author:
            args += ["--author", f"{author} <{author}@proxer>"]
        self._git(*args)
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
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Managed by Proxer. Safe to edit by hand; the UI reads this file.\n"
                    + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
