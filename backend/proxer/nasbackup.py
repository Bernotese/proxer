"""A second place for the backups of Proxer itself: every new archive is copied to an NFS share (settings
``own_backup``: nfs and keep), usually on the NAS, without mounting it (see nfs3.py).

Used by everything that makes such a backup: the nightly timer (``proxer backup``), the ``backup`` step of a job and
the page Backups. An archive holds the secret store with its key and NFS is plain text, so only encrypted archives
are copied. A copy is written under another name, read back and compared, and only then gets its name. After that
the oldest copies beyond ``keep`` are removed; only files named like Proxer's own archives count and are ever removed.

    .proxer/own-backup.json   the last copy: {target, checked, ok, error, file, size, copies}
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import io
import json
import logging
import os
import re
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from . import yamlcache
from .backup import ENC_SUFFIX, archives, create_backup, default_dest
from .models import OwnBackup
from .nfs3 import NfsError, Share, split

log = logging.getLogger(__name__)
STATE = "own-backup.json"
ARCHIVE_RE = re.compile(r"^proxer-\d{8}-\d{6}\.tar\.gz\.enc\Z")
PART_RE = re.compile(r"^\.proxer-\d{8}-\d{6}\.tar\.gz\.enc\.part\Z")
OWNER = ".proxer-owner"  # in the folder on the share: which Proxer's copies are there
ID_FILE = "own-backup-id"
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


def _identity(workspace: Path) -> str:
    """Names this Proxer on the share. It is part of the workspace, so a restored Proxer goes on with its copies."""
    file = workspace / ".proxer" / ID_FILE
    with contextlib.suppress(FileNotFoundError):
        if have := file.read_text().strip():
            return have
    file.parent.mkdir(exist_ok=True)
    file.write_text((new := uuid.uuid4().hex) + "\n")
    return new


@contextlib.contextmanager
def _alone(workspace: Path) -> Iterator[None]:
    """One backup at a time, also between the service and the command: each would thin out the other's copy."""
    (workspace / ".proxer").mkdir(exist_ok=True)
    with open(workspace / ".proxer" / "own-backup.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _claim(share: Share, owner: str) -> None:
    """The folder is for the copies of one Proxer: another one would thin out what is not its own."""
    if any(e.name == OWNER for e in share.list()):
        have = b"".join(share.read(OWNER)).decode(errors="replace").strip()
        if have == owner:
            return
        if have:  # empty: writing it was interrupted
            raise NfsError("another Proxer keeps its backups in this folder: use a folder of its own for each. If that "
                           f"Proxer is gone, delete the file {OWNER} there; its copies then count as this one's")
    share.write(OWNER, io.BytesIO(f"{owner}\n".encode()))


def copy(archive: Path, conf: OwnBackup, owner: str) -> dict[str, Any]:
    """Put one archive on the share and thin out there. Returns {file, size, copies, error}: ``error`` when the copy
    is there but old ones could not be removed. Raises NfsError or OSError when there is no copy."""
    if not ARCHIVE_RE.match(archive.name):
        raise ValueError("the backup is not encrypted, so it stays on this machine: run `proxer backup "
                         "--set-passphrase` in the container first")
    part, digest = f".{archive.name}.part", hashlib.sha256()
    with Share(*split(conf.nfs)) as share:
        _claim(share, owner)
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
        done = {"file": archive.name, "size": size, "copies": None, "error": None}
        try:
            done["copies"] = _thin_out(share, archive.name, conf.keep)
        except (OSError, ValueError) as e:
            done["error"] = f"the copy is there, but old ones were not removed: {e}"
            log.warning("backup %s copied to %s, but old copies were not removed: %s", archive.name, conf.nfs, e)
        return done


def _thin_out(share: Share, new: str, keep: int) -> int:
    """Remove the oldest copies beyond ``keep`` and what interrupted ones left. Returns how many stay."""
    files = share.list()
    copies = [e.name for e in files if ARCHIVE_RE.match(e.name)]
    old = [n for n in copies if n != new][:max(len(copies) - keep, 0)] if keep else []
    # what an interrupted copy left behind (by the age in its name: the clocks may differ)
    limit = time.strftime(".proxer-%Y%m%d-%H%M%S", time.localtime(time.time() - PART_AGE))
    stale = [e.name for e in files if PART_RE.match(e.name) and e.name < limit]
    for name in old + stale:
        share.remove(name)
    return len(copies) - len(old)


def back_up(workspace: Path, config_dir: Path, keep: int = 14, vault_key: Path | None = None,
            passphrase_file: Path | None = None) -> tuple[Path, dict[str, Any] | None]:
    """A backup of Proxer in its usual folder and, when a share is set, a copy there. Returns the archive and the
    copy's state (None: no share). Raises what create_backup raises, CopyError when only the copy failed."""
    with contextlib.suppress(OSError):
        _identity(workspace)  # before the archive, which is to hold it
    out = create_backup(workspace, config_dir, default_dest(workspace), keep, vault_key=vault_key,
                        passphrase_file=passphrase_file)
    state: dict[str, Any] = {"target": "", "checked": time.time(), "ok": False, "error": None, "file": None,
                             "size": None, "copies": None}
    try:
        conf = settings(workspace)
        if not conf.nfs:
            return out, None
        state["target"] = conf.nfs
        with _alone(workspace):
            state |= copy(out, conf, _identity(workspace)) | {"ok": True}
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
    if ":/" not in archive:
        return False
    try:
        return not Path(archive).exists()
    except OSError:  # started in a folder the user proxer may not read, like /root: then it is no file for it either
        return True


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
