"""Backups of everything Proxer cannot re-create: the workspace repo (spec, modules,
drift and job logs, the encrypted secret store) and the config dir (Proxmox token, SSH key,
login, and the secret store's key).

An archive therefore holds the vault *and* its key: treat it like a password file (it is
written 0600 into a 0700 folder). Both come from the same moment, so a restore can always
open the vault again.

With a passphrase file (``PROXER_BACKUP_PASSPHRASE_FILE``, default CONFIG_DIR/backup.pass) the
archive is encrypted. The passphrase is independent of the vault key and is never part of an
archive, so it has to be kept somewhere else as well: without it the archive cannot be read.

    proxer backup [--dest DIR] [--keep N]     -> DIR/proxer-YYYYmmdd-HHMMSS.tar.gz[.enc]
    proxer backup --set-passphrase [--stdin] [--force]
    proxer restore FILE [--force] [--passphrase-file FILE] [--backup-token]

Encrypted archive (``.tar.gz.enc``), all integers big-endian:

    header (36 bytes)
      8  magic "PROXERBK"
      1  format version (1)
      1  KDF (1 = scrypt)
      1  log2(N)   1  r   1  p        scrypt cost
     16  salt
      7  nonce prefix
      4  chunk size (plain bytes per frame)
    frames, until one is marked final
      4  length of the ciphertext that follows
      n  AES-256-GCM(key, nonce, chunk of the tar.gz) with its 16 byte tag

The key is scrypt(passphrase, salt). A frame's nonce is the prefix, the frame's number (4 bytes)
and one byte that is 1 for the last frame; the header is the associated data of every frame.
So frames cannot be changed, reordered, dropped or cut off at the end without the restore
noticing, and neither can the header.
"""
from __future__ import annotations

import base64
import copy
import fcntl
import gzip
import logging
import os
import secrets
import shutil
import stat
import struct
import tarfile
import tempfile
import time
import zlib
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .auditlog import FILE_NAME as AUDIT_LOG
from .auditlog import AuditLog

log = logging.getLogger(__name__)

# backup.pass: the passphrase must not travel with the archive it protects
SKIP_CONFIG = {"proxer.env", "backup.pass"}

MAGIC = b"PROXERBK"
ENC_SUFFIX = ".enc"
_VERSION = 1
_KDF_SCRYPT = 1
_HEADER = struct.Struct(">8sBBBBB16s7sI")
_TAG = 16
_CHUNK = 1024 * 1024
# OWASP's minimum for scrypt (as for logins, see auth.py): N=2^17, r=8, p=1, 128 MiB.
_LOG2_N, _R, _P = 17, 8, 1
MIN_PASSPHRASE = 12


class PassphraseRequired(ValueError):
    """The archive is encrypted and no passphrase was given."""


class WrongPassphrase(ValueError):
    """The passphrase does not open the archive."""


class WorkspaceInUse(OSError):
    """The service runs on this workspace, or a restore is replacing it."""


def lock_workspace(workspace: Path, exclusive: bool = False) -> int | None:
    """Lock the workspace folder itself (flock, so no lock file and nothing left after a crash): the
    service holds a shared lock while it runs, a restore an exclusive one. Returns the open file
    descriptor that holds the lock, None on a file system without locks."""
    workspace.mkdir(parents=True, exist_ok=True)
    fd = os.open(workspace, os.O_RDONLY)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise WorkspaceInUse("Proxer is running: stop it first (systemctl stop proxer); nothing was changed"
                             if exclusive else f"a restore is replacing {workspace}; start Proxer when it is "
                                               "through") from None
    except OSError as e:
        log.warning("%s cannot be locked (%s): a restore will not notice a running service", workspace, e)
        os.close(fd)
        return None
    return fd


def _derive(passphrase: str, salt: bytes, log2_n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=2 ** log2_n, r=r, p=p).derive(passphrase.encode())


def _nonce(prefix: bytes, counter: int, final: bool) -> bytes:
    return prefix + struct.pack(">IB", counter, 1 if final else 0)


class _EncryptingWriter:
    """File-like object for tarfile: encrypts what is written, frame by frame, into ``raw``."""

    def __init__(self, raw: BinaryIO, passphrase: str) -> None:
        salt, self._prefix = os.urandom(16), os.urandom(7)
        self._header = _HEADER.pack(MAGIC, _VERSION, _KDF_SCRYPT, _LOG2_N, _R, _P, salt, self._prefix, _CHUNK)
        self._aead = AESGCM(_derive(passphrase, salt, _LOG2_N, _R, _P))
        self._raw, self._buf, self._counter, self._pos = raw, bytearray(), 0, 0
        raw.write(self._header)

    def _frame(self, plain: bytes, final: bool) -> None:
        if self._counter >= 2 ** 32:
            raise ValueError("backup too large for the archive format")
        data = self._aead.encrypt(_nonce(self._prefix, self._counter, final), plain, self._header)
        self._raw.write(struct.pack(">I", len(data)) + data)
        self._counter += 1

    def write(self, data: bytes) -> int:
        self._buf += data
        self._pos += len(data)
        while len(self._buf) > _CHUNK:
            self._frame(bytes(self._buf[:_CHUNK]), final=False)
            del self._buf[:_CHUNK]
        return len(data)

    def tell(self) -> int:
        return self._pos

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self._frame(bytes(self._buf), final=True)
        self._buf.clear()


def is_encrypted(archive: Path) -> bool:
    with open(archive, "rb") as f:
        return f.read(len(MAGIC)) == MAGIC


def decrypt_archive(src: BinaryIO, dst: BinaryIO, passphrase: str) -> None:
    """Write the tar.gz inside an encrypted archive to ``dst``. Raises ValueError when the file is
    not a complete, unchanged archive, WrongPassphrase when the passphrase does not open it."""
    header = src.read(_HEADER.size)
    if len(header) != _HEADER.size or not header.startswith(MAGIC):
        raise ValueError("not an encrypted Proxer backup")
    _, version, kdf, log2_n, r, p, salt, prefix, chunk = _HEADER.unpack(header)
    if version != _VERSION or kdf != _KDF_SCRYPT:
        raise ValueError(f"encrypted backup of format {version}.{kdf}: this Proxer version cannot read it")
    # limits: a changed header must not make the restore take gigabytes of memory
    if not (10 <= log2_n <= 20 and 1 <= r <= 16 and 1 <= p <= 4 and 1 <= chunk <= 16 * 1024 * 1024):
        raise ValueError("the encrypted backup has a damaged header")
    aead = AESGCM(_derive(passphrase, salt, log2_n, r, p))
    counter = 0
    while True:
        head = src.read(4)
        if len(head) != 4:
            raise ValueError("the encrypted backup is cut off; nothing was changed")
        (n,) = struct.unpack(">I", head)
        data = src.read(n) if _TAG <= n <= chunk + _TAG else b""
        if len(data) != n or n < _TAG:
            raise ValueError("the encrypted backup is damaged or cut off; nothing was changed")
        try:
            plain = aead.decrypt(_nonce(prefix, counter, False), data, header)
            final = False
        except InvalidTag:
            try:
                plain = aead.decrypt(_nonce(prefix, counter, True), data, header)
                final = True
            except InvalidTag:
                if counter == 0:
                    raise WrongPassphrase("wrong passphrase (or the start of the archive is damaged); "
                                          "nothing was changed") from None
                raise ValueError("the encrypted backup is damaged or was changed; nothing was changed") from None
        dst.write(plain)
        counter += 1
        if final:
            if src.read(1):
                raise ValueError("the encrypted backup has data after its end; nothing was changed")
            return


def read_passphrase(path: Path) -> str:
    """The passphrase in a passphrase file: its first line."""
    lines = path.read_text().splitlines()
    passphrase = lines[0].strip() if lines else ""
    if not passphrase:
        raise ValueError(f"the passphrase file {path} is empty")
    return passphrase


def generate_passphrase() -> str:
    """150 random bits as six groups of five letters and digits (no 0/1/8/9, easy to copy by hand)."""
    text = base64.b32encode(secrets.token_bytes(20)).decode()[:30]
    return "-".join(text[i:i + 5] for i in range(0, 30, 5))


def set_passphrase(path: Path, passphrase: str | None = None, force: bool = False) -> str:
    """Create the passphrase file (0600); without ``passphrase`` a random one. Returns it."""
    if path.exists() and not force:
        raise FileExistsError(f"{path} exists; archives made with it need the passphrase in it. "
                              "Pass --force to replace it")
    if passphrase is None:
        passphrase = generate_passphrase()
    passphrase = passphrase.strip()
    if len(passphrase) < MIN_PASSPHRASE or "\n" in passphrase:
        raise ValueError(f"a backup passphrase is one line of at least {MIN_PASSPHRASE} characters")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.part")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(passphrase + "\n")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return passphrase


def archives(dest: Path) -> list[Path]:
    """Plain and encrypted archives in ``dest``, oldest first."""
    found = [*dest.glob("proxer-*.tar.gz"), *dest.glob(f"proxer-*.tar.gz{ENC_SUFFIX}")]
    return sorted(found, key=lambda p: (p.name.removesuffix(ENC_SUFFIX), p.name))


def default_dest(workspace: Path) -> Path:
    return Path(os.environ.get("PROXER_BACKUP_DIR", workspace.parent / "backups"))


def create_backup(workspace: Path, config_dir: Path, dest: Path, keep: int = 14,
                  vault_key: Path | None = None, passphrase_file: Path | None = None) -> Path:
    """``vault_key``: the secret store's key when it is not ``config_dir/vault.key`` (it is then
    stored in the archive as config/vault.key).

    ``passphrase_file``: when this file exists, the archive is encrypted with the passphrase in
    it (``.tar.gz.enc``). The file itself never goes into an archive. ``keep`` counts plain and
    encrypted archives together.
    """
    passphrase = None
    skip_paths: set[Path] = set()
    if passphrase_file is not None:
        skip_paths.add(passphrase_file.absolute())
        if passphrase_file.exists():
            passphrase = read_passphrase(passphrase_file)  # an unreadable or empty file is an error,
            # never a silent plain archive
    key = vault_key or config_dir / "vault.key"
    if (workspace / ".proxer" / "vault.enc").exists() and not key.exists():
        raise FileNotFoundError(f"the secret store's key {key} is missing; a backup without it could not "
                                "be restored")
    bad = unrestorable(workspace) + [p for p in unrestorable(config_dir)
                                     if p.name not in SKIP_CONFIG and p.absolute() not in skip_paths]
    if bad:
        # restore refuses links and special files, so an archive with one could never be restored
        shown = ", ".join(str(p) for p in bad[:5]) + (f" and {len(bad) - 5} more" if len(bad) > 5 else "")
        raise ValueError(f"cannot back up symbolic links or special files (a restore would refuse them): {shown}")
    extra_key = vault_key is not None and vault_key.exists() and \
        vault_key.absolute() != (config_dir / "vault.key").absolute()
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o700)
    name = f"proxer-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz" + (ENC_SUFFIX if passphrase else "")
    out = dest / name
    tmp = dest / f".{name}.part"

    def skip_cfg(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = Path(info.name).parts
        if extra_key and parts[1:] == ("vault.key",):  # one from before: the archive holds the right one there
            return None
        if len(parts) > 1 and (parts[1] in SKIP_CONFIG or config_dir.joinpath(*parts[1:]).absolute() in skip_paths):
            return None
        return info

    def fill(tar: tarfile.TarFile) -> None:
        if workspace.exists():
            state = workspace / ".proxer"
            tar.add(workspace, arcname="workspace", filter=lambda i: None if i.name == "workspace/.proxer" else i)
            if state.is_dir():
                tar.add(state, arcname="workspace/.proxer", recursive=False)
                # The audit log may move on to its next file while the archive is written.
                for p in sorted(state.iterdir()):
                    # what the steps of runs printed can be large and is not worth restoring; their logs are in it
                    if p.name not in (AUDIT_LOG, f"{AUDIT_LOG}.1", "run-output"):
                        tar.add(p, arcname=f"workspace/.proxer/{p.name}")
                for name, f in AuditLog(state / AUDIT_LOG).open_files():
                    with f:
                        tar.addfile(tar.gettarinfo(arcname=f"workspace/.proxer/{name}", fileobj=f), f)
        if config_dir.exists():
            tar.add(config_dir, arcname="config", filter=skip_cfg)
        if extra_key:
            tar.add(vault_key, arcname="config/vault.key")  # type: ignore[arg-type]

    old_umask = os.umask(0o077)
    try:
        # dereference: hard links are stored as plain files (restore refuses link entries);
        # symbolic links were refused above
        if passphrase:
            # streamed: the tar.gz is encrypted frame by frame while it is written, never held in memory
            with open(tmp, "wb") as raw:
                writer = _EncryptingWriter(raw, passphrase)
                with tarfile.open(fileobj=writer, mode="w|gz", dereference=True) as tar:  # type: ignore[call-overload]
                    fill(tar)
                writer.close()
        else:
            with tarfile.open(tmp, "w:gz", dereference=True) as tar:
                fill(tar)
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
        os.umask(old_umask)
    if keep > 0:
        # the new archive always stays, also when a plain and an encrypted one share a second
        others = [p for p in archives(dest) if p != out]
        for old in others[:max(len(others) - (keep - 1), 0)]:
            old.unlink(missing_ok=True)
    return out


def unrestorable(root: Path) -> list[Path]:
    """Symbolic links and special files (sockets, devices, pipes) below ``root``."""
    out: list[Path] = []
    for dirpath, dirs, files in os.walk(root):
        for name in dirs + files:
            p = Path(dirpath) / name
            try:
                mode = p.lstat().st_mode
            except FileNotFoundError:  # gone since the folder was listed
                continue
            if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                out.append(p)
    return sorted(out)


def _proxmox_token(secrets_env: Path) -> str:
    from .jobs import load_env_file

    return load_env_file(secrets_env).get("PROXMOX_VE_API_TOKEN", "")


def restore_backup(archive: Path, workspace: Path, config_dir: Path, force: bool = False,
                   passphrase: str | None = None, backup_token: bool = False) -> bool:
    """Make the workspace exactly the backup's, and put the backup's config files in place.

    Everything is extracted into staging folders first, so a broken archive changes nothing.
    Overwriting goes by rename: git objects are read-only, so writing over them fails.
    What is replaced is set aside next to the workspace until the restore is through; when it
    fails half-way, the previous workspace and config files are put back.

    An encrypted archive needs ``passphrase``. It is decrypted and checked as a whole into a
    private temporary file before anything is touched, so a wrong passphrase or a changed file
    changes nothing.

    A machine that has a Proxmox API token keeps it, with its pve-ca.pem: the host installer makes
    a new token for a new container and removes the old one, so the archive's is dead by then.
    ``backup_token`` takes the archive's anyway. Returns True when a different token was kept.

    Refused while the service runs (WorkspaceInUse).
    """
    if workspace.exists() and any(workspace.iterdir()) and not force:
        raise FileExistsError(f"{workspace} is not empty; stop proxer and pass --force to overwrite it")
    encrypted = is_encrypted(archive)
    if encrypted and not passphrase:
        raise PassphraseRequired(f"{archive} is encrypted: its passphrase is needed")
    lock = lock_workspace(workspace, exclusive=True)
    try:
        if encrypted:
            return _restore_encrypted(archive, workspace, config_dir, passphrase or "", backup_token)
        return _restore_plain(archive, workspace, config_dir, backup_token)
    finally:
        if lock is not None:
            os.close(lock)


def _restore_encrypted(archive: Path, workspace: Path, config_dir: Path, passphrase: str,
                       backup_token: bool) -> bool:
    # next to the workspace (not /tmp): private to the service user, and on a disk rather than in memory
    fd, name = tempfile.mkstemp(prefix=".restore-plain-", suffix=".tar.gz", dir=workspace.parent)
    try:
        with os.fdopen(fd, "wb") as plain, open(archive, "rb") as src:
            decrypt_archive(src, plain, passphrase)
        return _restore_plain(Path(name), workspace, config_dir, backup_token)
    finally:
        Path(name).unlink(missing_ok=True)


def _check_gzip(archive: Path) -> None:
    """Read a plain archive to its end, which also compares the checksum."""
    try:
        with gzip.open(archive, "rb") as f:
            while f.read(_CHUNK):
                pass
        with tarfile.open(archive, "r:gz") as tar:
            tar.getmembers()
    except (EOFError, zlib.error, gzip.BadGzipFile, tarfile.TarError) as e:
        raise ValueError(f"not a Proxer backup, or damaged or cut off ({e}); nothing was changed") from None


def _restore_plain(archive: Path, workspace: Path, config_dir: Path, backup_token: bool) -> bool:
    _check_gzip(archive)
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
                    if m.isdir():  # the data filter leaves folders to the umask: 0750 came back as 0755
                        os.chmod(stage / m.name, (m.mode & 0o755) | 0o700)
            # This machine's own Proxmox token and CA stay (see restore_backup).
            own, theirs = (_proxmox_token(d / "secrets.env") for d in (config_dir, staged["config"]))
            if own and not backup_token:
                for name in ("secrets.env", "pve-ca.pem"):
                    if (config_dir / name).exists():
                        (staged["config"] / name).unlink(missing_ok=True)
            # The CLI's token of this machine is not in the backup's token list: without the file the
            # CLI makes itself a new one.
            stale_cli = (staged["config"] / "api-tokens.json").exists() \
                and not (staged["config"] / "cli.token").exists()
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
                if stale_cli and (config_dir / "cli.token").exists():
                    keep = old_cfg / "cli.token"
                    shutil.move(config_dir / "cli.token", keep)
                    cfg_old.append((keep, config_dir / "cli.token"))
            except BaseException:
                _put_back(workspace, old_ws, moved_in, cfg_new, cfg_old)
                raise
            return bool(own and theirs and own != theirs and not backup_token)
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
