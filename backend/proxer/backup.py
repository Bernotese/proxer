"""Backups of everything Proxer cannot re-create: the workspace repo (spec, modules,
drift and job logs, module secrets) and the config dir (API token, SSH key, login).

    proxer backup [--dest DIR] [--keep N]     -> DIR/proxer-YYYYmmdd-HHMMSS.tar.gz
    proxer restore FILE [--force]
"""
from __future__ import annotations

import copy
import os
import shutil
import tarfile
import tempfile
import time
from pathlib import Path

# Re-created by the installer or by `terraform init`; not worth backing up.
SKIP_PARTS = {".terraform"}
SKIP_CONFIG = {"proxer.env"}


def default_dest(workspace: Path) -> Path:
    return Path(os.environ.get("PROXER_BACKUP_DIR", workspace.parent / "backups"))


def create_backup(workspace: Path, config_dir: Path, dest: Path, keep: int = 14) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o700)
    name = f"proxer-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
    out = dest / name
    tmp = dest / f".{name}.part"

    def skip_ws(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        return None if SKIP_PARTS & set(Path(info.name).parts) else info

    def skip_cfg(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = Path(info.name).parts
        return None if len(parts) > 1 and parts[1] in SKIP_CONFIG else info

    old_umask = os.umask(0o077)
    try:
        with tarfile.open(tmp, "w:gz") as tar:
            if workspace.exists():
                tar.add(workspace, arcname="workspace", filter=skip_ws)
            if config_dir.exists():
                tar.add(config_dir, arcname="config", filter=skip_cfg)
        tmp.replace(out)
    finally:
        os.umask(old_umask)
    for old in sorted(dest.glob("proxer-*.tar.gz"))[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
    return out


def restore_backup(archive: Path, workspace: Path, config_dir: Path, force: bool = False) -> None:
    """Make the workspace exactly the backup's, and put the backup's config files in place.

    Everything is extracted into staging folders first, so a broken archive changes nothing.
    Overwriting goes by rename: git objects are read-only, so writing over them fails.
    """
    if workspace.exists() and any(workspace.iterdir()) and not force:
        raise FileExistsError(f"{workspace} is not empty; stop proxer and pass --force to overwrite it")
    workspace.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        for m in members:
            top = Path(m.name).parts[0] if m.name else ""
            if top not in {"workspace", "config"} or m.issym() or m.islnk() or ".." in Path(m.name).parts:
                raise ValueError(f"unexpected entry in backup: {m.name}")
        staged: dict[str, Path] = {}
        try:
            for top, target in (("workspace", workspace), ("config", config_dir)):
                target.mkdir(parents=True, exist_ok=True)
                # next to the workspace: the service user cannot create folders in /etc
                stage = Path(tempfile.mkdtemp(prefix=f".restore-{top}-", dir=workspace.parent))
                staged[top] = stage
                for m in members:
                    parts = Path(m.name).parts
                    if parts[0] != top or len(parts) == 1:
                        continue
                    m = copy.copy(m)
                    m.name = str(Path(*parts[1:]))
                    try:
                        tar.extract(m, stage, filter="data")
                    except TypeError:  # Python without extraction filters; entries were checked above
                        tar.extract(m, stage)
            # The workspace becomes the backup (no files left over from after it was made).
            for child in list(workspace.iterdir()):
                shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
            for child in staged["workspace"].iterdir():
                shutil.move(child, workspace / child.name)
            # Config: replace what the backup has, keep the rest (proxer.env is the installer's).
            for src in sorted(staged["config"].rglob("*")):
                dst = config_dir / src.relative_to(staged["config"])
                if src.is_dir():
                    dst.mkdir(exist_ok=True)
                    os.chmod(dst, src.stat().st_mode & 0o7777)
                else:
                    dst.unlink(missing_ok=True)
                    shutil.move(src, dst)
        finally:
            for stage in staged.values():
                shutil.rmtree(stage, ignore_errors=True)
