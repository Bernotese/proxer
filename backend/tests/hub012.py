"""The modules, images and base set Proxer carried up to 0.12 (tests/hub012/), as fixtures, without network.

Proxer ships no modules and no images. A new workspace is empty, and most tests of the engine and the
API need some. They get them from here:

- ``install_modules(root, "docker", "nginx")`` copies modules into ``<root>/modules/``.
- ``add_images(store)`` writes the images.
- ``seed(store)`` makes a new workspace look like an installation that took everything from the hub:
  every module, every image, the set ``base`` as its baseline and ``ubuntu-24.04`` as its default image.

``conftest.py`` seeds every workspace a test creates. A test that needs the workspace as Proxer makes
it, empty, carries ``@pytest.mark.empty_workspace``.

Not to be confused with tests/hub/ and fakehub.py: that is a small published hub for the tests of the
hub client itself.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from proxer.engine.modules import Module, load_modules
from proxer.models import Baseline, Image, ModuleSelection
from proxer.store import Store

HUB = Path(__file__).parent / "hub012"
MODULES = HUB / "modules"
DEFAULT_IMAGE = "ubuntu-24.04"


def module_ids() -> list[str]:
    return sorted(d.name for d in MODULES.iterdir() if (d / "module.yaml").exists())


def set_modules(set_id: str = "base") -> list[str]:
    return list(yaml.safe_load((HUB / "sets" / f"{set_id}.yaml").read_text())["modules"])


def images() -> list[Image]:
    """The image definitions of the fixtures (``version`` belongs to the hub, not to the Image model)."""
    out = []
    for f in sorted((HUB / "images").glob("*.yaml"), reverse=True):
        data = yaml.safe_load(f.read_text())
        data.pop("version", None)
        out.append(Image(**data))
    return out


def install_modules(root: Path, *ids: str, overwrite: bool = False) -> list[str]:
    """Copy modules of the fixtures into ``<root>/modules/``; without ids, all of them. One that is there
    stays as it is unless ``overwrite`` is set."""
    done = []
    for mid in ids or module_ids():
        target = Path(root) / "modules" / mid
        if target.exists() and not overwrite:
            continue
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(MODULES / mid, target)
        done.append(mid)
    return done


def add_images(store: Store, *ids: str) -> None:
    for img in images():
        if (not ids or img.id in ids) and not (store.images_dir / f"{img.id}.yaml").exists():
            store.save_image(img)


def seed(store: Store, commit: bool = True) -> None:
    """Every module and image of the fixtures into a workspace, the set ``base`` as baseline, a default image."""
    install_modules(store.root)
    add_images(store)
    path = store.root / "baseline.yaml"
    data = yaml.safe_load(path.read_text()) or {} if path.exists() else {}
    if not data.get("modules"):
        base = Baseline(modules=[ModuleSelection(id=i) for i in set_modules("base")])
        path.write_text(yaml.safe_dump(base.model_dump(mode="json", exclude_none=True), sort_keys=False))
    settings = store.load_settings()
    if not settings.default_image:
        settings.default_image = DEFAULT_IMAGE
        store.save_settings(settings, commit=False)
    if commit:
        store.commit("fixtures: modules, images, baseline, default image")


def hub_modules() -> dict[str, Module]:
    """Every module of the fixtures, loaded where it lies (for tests that need no workspace)."""
    return load_modules(MODULES)
