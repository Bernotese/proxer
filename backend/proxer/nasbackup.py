"""A second place for the backups of Proxer itself: every new archive is copied to an NFS share (settings
``own_backup``: nfs and keep), usually on the NAS, without mounting it (see nfs3.py).

Used by everything that makes such a backup: the nightly timer (``proxer backup``), the ``backup`` step of a job and
the page Backups. An archive holds the secret store with its key and NFS is plain text, so only encrypted archives
are copied. A copy is written under another name, read back and compared, and only then gets its name. After that
the oldest copies beyond ``keep`` are removed; only files named like Proxer's own archives count and are ever removed.

    .proxer/own-backup.json   the last copy: {target, checked, ok, error, file, size, copies}
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

from . import yamlcache
from .backup import ENC_SUFFIX, archives, create_backup, default_dest
from .models import OwnBackup
from .nfs3 import NfsError, Share, split

log = logging.getLogger(__name__)
STATE = "own-backup.json"
ARCHIVE_RE = re.compile(r"^proxer-\d{8}-\d{6}\.tar\.gz\.enc$")
PART_RE = re.compile(r"^\.proxer-\d{8}-\d{6}\.tar\.gz\.enc\.part$")
PART_AGE = 24 * 3600


class CopyError(ValueError):
    """The archive was written, but its copy was not. ``archive``: the one on this machine."""

    def __init__(self, text: str, archive: Path):
        super().__init__(text)
        self.archive = archive


def settings(workspace: Path) -> OwnBackup:
    """``own_backup`` of the workspace's settings. Read from the file: the nightly backup runs outside the service.
    Raises ValueError when it cannot be read."""
    try:
        data = yamlcache.load((workspace / "proxer.yaml").read_text())
    except FileNotFoundError:
        return OwnBackup()
    except (OSError, yaml.YAMLError) as e:
        raise ValueError(f"proxer.yaml cannot be read ({type(e).__name__})") from None
    return OwnBackup.model_validate((data or {}).get("own_backup") or {})


def last(workspace: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((workspace / ".proxer" / STATE).read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _remember(workspace: Path, state: dict[str, Any]) -> None:
    folder = workspace / ".proxer"
    try:
        folder.mkdir(exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{STATE}.", dir=folder)
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
        os.replace(tmp, folder / STATE)
    except OSError as e:
        log.warning("the result of the backup copy was not saved: %s", e.strerror)


def copy(archive: Path, conf: OwnBackup) -> dict[str, Any]:
    """Put one archive on the share and thin out there. Returns {file, size, copies}; raises NfsError or OSError."""
    if not ARCHIVE_RE.match(archive.name):
        raise ValueError("the backup is not encrypted, so it stays on this machine: run `proxer backup "
                         "--set-passphrase` in the container first")
    part, digest = f".{archive.name}.part", hashlib.sha256()
    with Share(*split(conf.nfs)) as share:
        with open(archive, "rb") as f:
            size = share.write(part, f)
            f.seek(0)
            while block := f.read(1024 * 1024):
                digest.update(block)
        back = hashlib.sha256()
        for block in share.read(part):
            back.update(block)
        if back.digest() != digest.digest():
            raise NfsError("the copy on the share differs from the backup")
        share.rename(part, archive.name)
        files = share.list()
        copies = [e.name for e in files if ARCHIVE_RE.match(e.name)]
        old = [n for n in copies if n != archive.name][:max(len(copies) - conf.keep, 0)] if conf.keep else []
        # what an interrupted copy left behind (by the age in its name: the clocks may differ)
        limit = time.strftime(".proxer-%Y%m%d-%H%M%S", time.localtime(time.time() - PART_AGE))
        stale = [e.name for e in files if PART_RE.match(e.name) and e.name < limit]
        for name in old + stale:
            share.remove(name)
    return {"file": archive.name, "size": size, "copies": len(copies) - len(old)}


def back_up(workspace: Path, config_dir: Path, keep: int = 14, vault_key: Path | None = None,
            passphrase_file: Path | None = None) -> tuple[Path, dict[str, Any] | None]:
    """A backup of Proxer in its usual folder and, when a share is set, a copy there. Returns the archive and the
    copy's state (None: no share). Raises what create_backup raises, CopyError when only the copy failed."""
    out = create_backup(workspace, config_dir, default_dest(workspace), keep, vault_key=vault_key,
                        passphrase_file=passphrase_file)
    state: dict[str, Any] = {"target": "", "checked": time.time(), "ok": False, "error": None, "file": None,
                             "size": None, "copies": None}
    try:
        conf = settings(workspace)
        if not conf.nfs:
            return out, None
        state["target"] = conf.nfs
        state |= copy(out, conf) | {"ok": True}
    except (OSError, ValueError) as e:
        state["error"] = str(e)
        log.warning("the backup was not copied to %s: %s", state["target"] or "the share", e)
        _remember(workspace, state)
        raise CopyError(f"the backup is on this machine only, the copy to {state['target'] or 'the share'} failed: {e}",
                        out) from None
    _remember(workspace, state)
    log.info("backup %s copied to %s", out.name, conf.nfs)
    return out, state


def local(workspace: Path) -> dict[str, Any]:
    """The archives on this machine."""
    dest = default_dest(workspace)
    found = archives(dest) if dest.is_dir() else []
    newest = None
    if found:
        st = found[-1].stat()
        newest = {"file": found[-1].name, "time": st.st_mtime, "size": st.st_size,
                  "encrypted": found[-1].name.endswith(ENC_SUFFIX)}
    return {"folder": str(dest), "count": len(found), "newest": newest}


def is_source(archive: str) -> bool:
    """Whether ``proxer restore`` was given a file or folder on an NFS server instead of a local file."""
    return ":/" in archive and not Path(archive).exists()


def fetch(source: str, folder: Path) -> Path:
    """Copy an archive from ``server:/share/file`` into ``folder``; ``server:/share`` = the newest one there."""
    host, path = split(source)
    share_path, name = path, ""
    if ARCHIVE_RE.match(os.path.basename(path)):
        share_path, name = os.path.split(path)
    with Share(host, share_path) as share:
        if not name:
            names = [e.name for e in share.list() if ARCHIVE_RE.match(e.name)]
            if not names:
                raise ValueError(f"{source} holds no backup of Proxer")
            name = names[-1]
        fd, tmp = tempfile.mkstemp(prefix=".restore-", suffix=f"-{name}", dir=folder)
        try:
            with os.fdopen(fd, "wb") as f:
                for block in share.read(name):
                    f.write(block)
        except BaseException:
            os.unlink(tmp)
            raise
    log.info("fetched %s from %s:%s", name, host, share_path)
    return Path(tmp)
