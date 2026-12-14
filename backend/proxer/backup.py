"""Backups of everything Proxer cannot re-create: the workspace repo (spec, modules,
drift and job logs, the encrypted secret store) and the config dir (Proxmox token, SSH key,
login, and the secret store's key).

An archive therefore holds the vault *and* its key: treat it like a password file (it is
written 0600 into a 0700 folder). Both come from the same moment, so a restore can always
open the vault again.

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

SKIP_CONFIG = {"proxer.env"}


def default_dest(workspace: Path) -> Path:
    return Path(os.environ.get("PROXER_BACKUP_DIR", workspace.parent / "backups"))


def create_backup(workspace: Path, config_dir: Path, dest: Path, keep: int = 14,
                  vault_key: Path | None = None) -> Path:
    """``vault_key``: the secret store's key when it is not ``config_dir/vault.key`` (it is then
    stored in the archive as config/vault.key)."""
    key = vault_key or config_dir / "vault.key"
    if (workspace / ".proxer" / "vault.enc").exists() and not key.exists():
        raise FileNotFoundError(f"the secret store's key {key} is missing; a backup without it could not "
                                "be restored")
    bad = unrestorable(workspace) + [p for p in unrestorable(config_dir) if p.name not in SKIP_CONFIG]
    if bad:
        # restore refuses links and special files, so an archive with one could never be restored
        shown = ", ".join(str(p) for p in bad[:5]) + (f" and {len(bad) - 5} more" if len(bad) > 5 else "")
        raise ValueError(f"cannot back up symbolic links or special files (a restore would refuse them): {shown}")
    extra_key = vault_key is not None and vault_key.exists() and config_dir not in vault_key.resolve().parents
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o700)
    name = f"proxer-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
    out = dest / name
    tmp = dest / f".{name}.part"

    def skip_cfg(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = Path(info.name).parts
        return None if len(parts) > 1 and parts[1] in SKIP_CONFIG else info

    old_umask = os.umask(0o077)
    try:
        # dereference: hard links are stored as plain files (restore refuses link entries);
        # symbolic links were refused above
        with tarfile.open(tmp, "w:gz", dereference=True) as tar:
            if workspace.exists():
                tar.add(workspace, arcname="workspace")
            if config_dir.exists():
                tar.add(config_dir, arcname="config", filter=skip_cfg)
            if extra_key:
                tar.add(vault_key, arcname="config/vault.key")  # type: ignore[arg-type]
        tmp.replace(out)
    finally:
        os.umask(old_umask)
    for old in sorted(dest.glob("proxer-*.tar.gz"))[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
    return out


def unrestorable(root: Path) -> list[Path]:
    """Symbolic links and special files (sockets, devices, pipes) below ``root``."""
    out: list[Path] = []
    for dirpath, dirs, files in os.walk(root):
        for name in dirs + files:
            p = Path(dirpath) / name
            if p.is_symlink() or not (p.is_dir() or p.is_file()):
                out.append(p)
    return sorted(out)


def restore_backup(archive: Path, workspace: Path, config_dir: Path, force: bool = False) -> None:
    """Make the workspace exactly the backup's, and put the backup's config files in place.

    Everything is extracted into staging folders first, so a broken archive changes nothing.
    Overwriting goes by rename: git objects are read-only, so writing over them fails.
    What is replaced is set aside next to the workspace until the restore is through; when it
    fails half-way, the previous workspace and config files are put back.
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
        if not any(Path(m.name).parts[:1] == ("workspace",) and len(Path(m.name).parts) > 1 for m in members):
            # Restoring makes the workspace exactly the backup's: an archive without one would empty it.
            raise ValueError("this archive holds no workspace; nothing was changed")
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
            old_ws = Path(tempfile.mkdtemp(prefix=".restore-old-workspace-", dir=workspace.parent))
            old_cfg = Path(tempfile.mkdtemp(prefix=".restore-old-config-", dir=workspace.parent))
            staged["old-workspace"], staged["old-config"] = old_ws, old_cfg
            moved_in: list[Path] = []          # new workspace entries
            cfg_new: list[Path] = []           # config files and folders that did not exist before
            cfg_old: list[tuple[Path, Path]] = []  # (kept copy, original place)
            try:
                for child in list(workspace.iterdir()):
                    shutil.move(child, old_ws / child.name)
                for child in list(staged["workspace"].iterdir()):
                    moved_in.append(workspace / child.name)
                    shutil.move(child, workspace / child.name)
                # Config: replace what the backup has, keep the rest (proxer.env is the installer's).
                for n, src in enumerate(sorted(staged["config"].rglob("*"))):
                    dst = config_dir / src.relative_to(staged["config"])
                    if src.is_dir():
                        if not dst.exists():
                            cfg_new.append(dst)
                        dst.mkdir(exist_ok=True)
                        os.chmod(dst, src.stat().st_mode & 0o7777)
                    else:
                        if dst.exists() or dst.is_symlink():
                            keep = old_cfg / str(n)
                            shutil.move(dst, keep)
                            cfg_old.append((keep, dst))
                        else:
                            cfg_new.append(dst)
                        shutil.move(src, dst)
            except BaseException:
                _put_back(workspace, old_ws, moved_in, cfg_new, cfg_old)
                raise
        finally:
            for stage in staged.values():
                shutil.rmtree(stage, ignore_errors=True)


def _put_back(workspace: Path, old_ws: Path, moved_in: list[Path], cfg_new: list[Path],
              cfg_old: list[tuple[Path, Path]]) -> None:
    """Undo a restore that failed half-way: the previous workspace and config files return."""
    def rm(p: Path) -> None:
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)

    for p in moved_in:
        rm(p)
    for child in list(old_ws.iterdir()):
        shutil.move(child, workspace / child.name)
    for keep, dst in cfg_old:
        rm(dst)
        shutil.move(keep, dst)
    for p in reversed(cfg_new):
        rm(p)
