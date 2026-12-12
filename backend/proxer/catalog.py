"""App catalog: each folder in catalog/ is an Ansible role plus an app.yaml describing its UI form."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

CATALOG_DIR = Path(__file__).parent / "catalog"


class AppVar(BaseModel):
    key: str
    label: str
    type: str = "string"  # string | bool | int | list | secret
    default: Any = None


class App(BaseModel):
    id: str
    name: str
    description: str = ""
    category: str = "Other"
    order: int = 50  # playbook order; lower runs first
    vars: list[AppVar] = []

    @property
    def role(self) -> str:
        return self.id.replace("-", "_")

    def var_name(self, key: str) -> str:
        return f"{self.role}_{key}"

    def resolved_vars(self, overrides: dict[str, Any]) -> dict[str, Any]:
        out = {}
        for v in self.vars:
            out[self.var_name(v.key)] = overrides.get(v.key, v.default)
        return out


@lru_cache
def load_catalog() -> dict[str, App]:
    apps: dict[str, App] = {}
    for d in sorted(CATALOG_DIR.iterdir()):
        meta = d / "app.yaml"
        if d.is_dir() and meta.exists():
            data = yaml.safe_load(meta.read_text()) or {}
            apps[d.name] = App(id=d.name, **data)
    return apps
