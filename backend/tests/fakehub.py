"""A small hub for the tests: the sources in tests/hub/ (modules, images, sets), published into a folder
the way the hub's own build does it (index.json and one archive per version), and served to the hub
client through its ``fetch`` hook. No network."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import shutil
import tarfile
from pathlib import Path

import yaml

from proxer.hub import HubError, module_files

SRC = Path(__file__).parent / "hub"
URL = "https://hub.test/site/index.json"
META = ("name", "description", "category", "icon", "homepage", "os", "requires", "conflicts", "min_proxer")


def tar_gz(entries: list[tuple[tarfile.TarInfo, bytes]]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for info, data in entries:
            info.size = len(data) if info.isreg() else 0
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data) if info.isreg() else None)
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as gz:
        gz.write(raw.getvalue())
    return out.getvalue()


def archive_of(folder: Path, top: str | None = None) -> bytes:
    """<id>/... as tar.gz, like the hub builds it."""
    return tar_gz([(tarfile.TarInfo(f"{top or folder.name}/{p.relative_to(folder).as_posix()}"), p.read_bytes())
                   for p in module_files(folder)])


class FakeHub:
    def __init__(self, site: Path, url: str = URL):
        self.site, self.url = site, url
        self.work = site.parent / f"{site.name}-work"
        self.index: dict = {"format": 1, "name": "Test Hub", "homepage": "https://hub.test", "modules": {},
                            "images": {}, "sets": {}, "app_sets": {}}
        self.down = False
        self.fetched: list[str] = []
        site.mkdir(parents=True, exist_ok=True)
        for p in sorted((SRC / "images").glob("*.yaml")):
            self.image(p.stem)
        for p in sorted((SRC / "sets").glob("*.yaml")):
            data = yaml.safe_load(p.read_text())
            self.index["sets"][p.stem] = {k: data[k] for k in ("name", "description", "modules", "images")}
        self.write()

    def image(self, image_id: str, version: str = "1.0.0", **changes) -> None:
        data = {**yaml.safe_load((SRC / "images" / f"{image_id}.yaml").read_text()), **changes}
        data.pop("version")
        min_proxer = data.pop("min_proxer", "")
        self.index["images"][image_id] = {"version": version, "min_proxer": min_proxer, "name": data["name"],
                                          "description": data.get("description", ""), "os": data.get("os", "other"),
                                          "image": data}
        self.write()

    def publish(self, module_id: str, version: str = "1.0.0", files: dict[str, str] | None = None,
                sha256: str | None = None, archive: bytes | None = None, **meta) -> dict:
        """Publish a version of tests/hub/modules/<id>: ``files`` adds or replaces files of that version,
        ``meta`` changes keys of module.yaml, ``sha256``/``archive`` publish something broken on purpose."""
        folder = self.work / version / module_id
        if folder.exists():
            shutil.rmtree(folder)
        shutil.copytree(SRC / "modules" / module_id, folder)
        data = {**yaml.safe_load((folder / "module.yaml").read_text()), "version": version, **meta}
        (folder / "module.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
        for rel, text in (files or {}).items():
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_text(text)
        blob = archive if archive is not None else archive_of(folder)
        rel = f"modules/{module_id}/{module_id}-{version}.tar.gz"
        (self.site / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.site / rel).write_bytes(blob)
        entry = {"version": version, **{k: data.get(k, [] if k in ("os", "requires", "conflicts") else "")
                                         for k in META},
                 "archive": rel, "sha256": sha256 or hashlib.sha256(blob).hexdigest(), "size": len(blob)}
        rec = self.index["modules"].setdefault(module_id, {"latest": version, "versions": []})
        rec["versions"] = sorted([v for v in rec["versions"] if v["version"] != version] + [entry],
                                 key=lambda v: tuple(int(x) for x in v["version"].split(".")), reverse=True)
        rec["latest"] = rec["versions"][0]["version"]
        self.write()
        return entry

    def publish_app_set(self, set_id: str, version: str = "1.0.0", files: dict[str, str] | None = None,
                        archive: bytes | None = None, **meta) -> dict:
        """Publish a version of tests/hub/app-sets/<id>, changed like a module in ``publish``."""
        folder = self.work / "app-sets" / version / set_id
        if folder.exists():
            shutil.rmtree(folder)
        shutil.copytree(SRC / "app-sets" / set_id, folder)
        data = {**yaml.safe_load((folder / "set.yaml").read_text()), "version": version, **meta}
        (folder / "set.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
        for name, text in (files or {}).items():
            (folder / name).write_text(text)
        blob = archive if archive is not None else archive_of(folder)
        rel = f"app-sets/{set_id}/{set_id}-{version}.tar.gz"
        (self.site / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.site / rel).write_bytes(blob)
        entry = {"version": version, **{k: data.get(k, "") for k in ("name", "description", "category", "min_proxer")},
                 "modules": [m["id"] for m in data["modules"]], "images": ["example/notes:1.0"],
                 "machine": data.get("machine"), "database": None,
                 "archive": rel, "sha256": hashlib.sha256(blob).hexdigest(), "size": len(blob)}
        rec = self.index["app_sets"].setdefault(set_id, {"versions": []})
        rec["versions"] = [entry] + [v for v in rec["versions"] if v["version"] != version]
        rec["latest"] = version
        self.write()
        return entry

    def write(self) -> None:
        (self.site / "index.json").write_text(json.dumps(self.index, indent=2, sort_keys=True))

    def fetch(self, url: str, limit: int) -> bytes:
        self.fetched.append(url)
        base = self.url.rsplit("/", 1)[0] + "/"
        if self.down or not url.startswith(base):
            raise HubError(f"{url}: not reachable", 502)
        path = self.site / url[len(base):]
        if not path.is_file():
            raise HubError(f"{url}: HTTP 404", 502)
        return path.read_bytes()
