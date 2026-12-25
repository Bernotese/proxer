"""A verified download into the storage Proxer shares with the Proxmox host."""
from __future__ import annotations

import hashlib
import lzma
import shutil
from pathlib import Path

import httpx

from . import EngineError, Reporter


def fetch(url: str, dest: Path, algo: str, digest: str, label: str, report: Reporter,
          http: httpx.Client | None = None, https_only: bool = True, unpack: bool = False) -> None:
    """Stream the file into the shared storage and check it before Proxmox ever sees it. ``unpack``: the file is a
    qcow2 disk packed with xz; it is unpacked after the check (the checksum is that of the packed file)."""
    report.log(f"… {label}: downloading {url}")
    part = dest.with_name(f".{dest.name}.part")  # hidden, and with another ending: Proxmox ignores it
    h = hashlib.new(algo)
    own = http is None
    http = http or httpx.Client(timeout=httpx.Timeout(60, connect=20), follow_redirects=True)
    size, next_note = 0, 256 * 2**20
    try:
        with http.stream("GET", url) as r:
            r.raise_for_status()
            if https_only and not str(r.url).startswith("https://"):
                raise EngineError(f"{url} redirected to a non-https URL ({r.url})")
            with part.open("wb") as f:
                for chunk in r.iter_bytes(2**20):
                    f.write(chunk)
                    h.update(chunk)
                    size += len(chunk)
                    if size >= next_note:
                        report.log(f"… {label}: {size // 2**20} MiB")
                        next_note += 256 * 2**20
    except (httpx.HTTPError, OSError) as e:
        part.unlink(missing_ok=True)
        raise EngineError(f"cannot download {url}: {e}") from e
    finally:
        if own:
            http.close()
    if h.hexdigest() != digest:
        part.unlink(missing_ok=True)
        raise EngineError(f"{label}: checksum mismatch for {url} ({algo} {h.hexdigest()[:16]}… instead of "
                          f"{digest[:16]}…); the download was deleted")
    if unpack:
        report.log(f"… {label}: verified, unpacking")
        part = unpack_disk(part, dest.with_name(f".{dest.name}.raw.part"), label)
    part.chmod(0o644)
    part.replace(dest)
    report.log(f"✔ {label}: downloaded and verified ({size // 2**20} MiB, {algo})")


def unpack_disk(packed: Path, raw: Path, label: str) -> Path:
    """The qcow2 disk out of an .xz file. The packed file is deleted, whatever comes of it."""
    try:
        with lzma.open(packed) as src, raw.open("wb") as out:
            head = src.read(4)
            if head != b"QFI\xfb":
                raise EngineError(f"{label}: the downloaded .xz file holds no qcow2 disk")
            out.write(head)
            shutil.copyfileobj(src, out, 2**20)
    except (lzma.LZMAError, EOFError, OSError) as e:
        raw.unlink(missing_ok=True)
        raise EngineError(f"{label}: cannot unpack the download: {e}") from e
    except EngineError:
        raw.unlink(missing_ok=True)
        raise
    finally:
        packed.unlink(missing_ok=True)
    return raw
