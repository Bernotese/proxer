"""The configuration of Proxer's own service: ``/etc/proxer/proxer.env`` (page Settings > Proxer service).

The settings in the workspace (proxer.yaml, in git) say how Proxer works with the homelab. This file says how the
service in this container runs. systemd reads it as an EnvironmentFile at every start, and the ``proxer`` wrapper and
the installer read it as well:

- the wrapper *sources* it, so a value is shell code there. Only the names in ``ENTRIES`` can be written, each value
  only in its own narrow format, and always inside double quotes when it holds more than plain characters.
- the installer writes it anew on every update. It resets the names in ``INSTALLER`` and keeps all other lines, so
  nothing of ``INSTALLER`` may ever be in ``ENTRIES`` (a test reads the list from install/proxer-install.sh).
"""
from __future__ import annotations

import ipaddress
import logging
import os
import re
import shlex
import stat
import tempfile
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

FILE_NAME = "proxer.env"
MAX_SIZE = 64 * 1024
LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
PLAIN_RE = re.compile(r"[A-Za-z0-9@%+:,./_-]*")
# What `configure()` of install/proxer-install.sh sets itself.
INSTALLER = frozenset({
    "PROXER_WORKSPACE", "PROXER_SECRETS", "PROXER_CONFIG_DIR", "PROXER_SSH_KEY", "PROXER_STATIC", "PROXER_HOST",
    "PROXER_PORT", "HOME", "PATH", "PROXER_BACKUP_DIR", "PROXER_TLS_CERT", "PROXER_TLS_KEY",
    "PROXER_HTTP_REDIRECT_PORT"})


class ConfigError(ValueError):
    """The value is refused, or the file cannot be changed. The text is for the person who asked."""


# --- the formats ----------------------------------------------------------------------------------
def _log_format(v: str) -> str:
    if v not in ("text", "json"):
        raise ConfigError("must be text or json")
    return v


def _proxies(v: str) -> str:
    out: list[str] = []
    for part in (p.strip() for p in v.split(",")):
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part)
        except ValueError:
            raise ConfigError(f"'{part[:60]}' is not an IP address or network (like 192.168.1.5 or 10.0.0.0/24)"
                              ) from None
        if net.prefixlen == 0:
            raise ConfigError("that would trust everybody: name the addresses of the reverse proxies")
        if "%" in part:
            raise ConfigError("an address with a zone (%) does not work here")
        text = str(net) if "/" in part else str(net.network_address)
        if text not in out:
            out.append(text)
    if not out or len(out) > 32:
        raise ConfigError("name 1 to 32 addresses or networks")
    return ",".join(out)


def _name(v: str) -> str:
    v = unicodedata.normalize("NFC", v).strip()
    if not 1 <= len(v) <= 60 or not v[0].isalnum() or not all(c.isalpha() or c.isdigit() or c in " ._-'" for c in v):
        raise ConfigError("up to 60 letters, digits, spaces and . _ - ' (it starts with a letter or digit)")
    return v


def _email(v: str) -> str:
    v = v.strip()
    if len(v) > 254 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
                                        r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*", v):
        raise ConfigError("must be an e-mail address (like proxer@localhost)")
    return v


@dataclass(frozen=True)
class Entry:
    name: str
    default: str
    check: Callable[[str], str]
    live: bool = False  # read from the environment each time it is used: a new value counts at once


# Everything the UI and the API may write.
ENTRIES = {e.name: e for e in (
    Entry("PROXER_FORWARDED_ALLOW_IPS", "127.0.0.1", _proxies),
    Entry("PROXER_LOG_FORMAT", "text", _log_format),
    Entry("PROXER_GIT_NAME", "Proxer", _name, live=True),
    Entry("PROXER_GIT_EMAIL", "proxer@localhost", _email, live=True),
)}


# --- the file -------------------------------------------------------------------------------------
def _unquote(raw: str) -> str:
    """The value as systemd sees it, for one line."""
    raw = raw.strip()
    try:
        words = shlex.split(raw)
    except ValueError:
        raise ConfigError("a value has an open quote") from None
    return raw if len(words) > 1 else words[0] if words else ""


def _quote(value: str) -> str:
    """For systemd and for a shell alike. The formats above leave nothing that is special in double quotes; this is
    the second lock on that door."""
    if any(c in value for c in '"$`\\!') or any(unicodedata.category(c).startswith("C") for c in value):
        raise ConfigError("this value cannot be stored")
    return value if PLAIN_RE.fullmatch(value) else f'"{value}"'


def parse(text: str) -> dict[str, str]:
    """name -> value; of several lines with one name the last counts, as for systemd and the shell. A file with a value
    over several lines is refused: changing it line by line could tear it apart."""
    out: dict[str, str] = {}
    for n, line in enumerate(text.split("\n"), 1):
        if line.rstrip("\r").endswith("\\"):
            raise ConfigError(f"line {n} goes on in the next one")
        if line.lstrip().startswith(("#", ";")) or not (m := LINE_RE.match(line)):
            continue
        try:
            out[m[1]] = _unquote(m[2])
        except ConfigError as e:
            raise ConfigError(f"line {n}: {e}") from None
    return out


def changed_text(text: str, values: dict[str, str | None]) -> str:
    """The file with these values; None takes a name out. Every other line stays as it is, byte for byte."""
    lines = text.split("\n")
    where: dict[str, list[int]] = {}
    for i, line in enumerate(lines):
        if m := LINE_RE.match(line):
            where.setdefault(m[1], []).append(i)
    drop: set[int] = set()
    new: list[str] = []
    for name, value in values.items():
        at = where.get(name, [])
        if value is None:
            drop.update(at)
            continue
        line = f"{name}={_quote(value)}"
        if at:
            lines[at[-1]] = line
            drop.update(at[:-1])
        else:
            new.append(line)
    kept = [line for i, line in enumerate(lines) if i not in drop]
    if new:
        if not kept[-1:] or kept[-1] == "":  # the end of the last line
            kept = kept[:-1]
        kept += [*new, ""]
    return "\n".join(kept)


class OwnConfig:
    """``environ``: what this process runs with. What the file held at the start is remembered: a name whose value in
    the file is another one by now waits for a restart, whoever changed it."""

    def __init__(self, path: Path, environ: dict[str, str] | None = None):
        self.path = path
        self.environ = os.environ if environ is None else environ
        self._lock = threading.Lock()
        try:
            self._started = parse(self._read())
        except (OSError, ConfigError) as e:
            self._started = {}
            if not isinstance(e, FileNotFoundError):
                log.warning("%s cannot be read: %s", path, e)

    def _read(self) -> str:
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_SIZE:
                raise ConfigError("it is not a plain small file")
            try:
                return f.read().decode("utf-8")
            except UnicodeDecodeError:
                raise ConfigError("it is not UTF-8 text") from None

    def _problem(self) -> tuple[str | None, dict[str, str]]:
        """Why nothing can be saved (None: it can), and what the file says."""
        try:
            now = parse(self._read())
        except FileNotFoundError:
            return f"There is no {self.path}: this Proxer was not set up by the installer.", {}
        except OSError as e:
            return f"{self.path} cannot be read ({e.strerror}). A link in its place is not followed.", {}
        except ConfigError as e:
            return f"{self.path} has to be changed by hand: {e}.", {}
        if not os.access(self.path.parent, os.W_OK):
            return f"Proxer may not write in {self.path.parent}.", now
        return None, now

    def source(self, name: str, now: dict[str, str]) -> str:
        if name in now:
            return "installer" if name in INSTALLER else "file"
        return "environment" if name in self.environ and name not in self._started else "default"

    def pending(self) -> list[str]:
        """Names whose value in the file only counts after a restart."""
        problem, now = self._problem()
        if problem and not now:
            return []
        return sorted(n for n in {*now, *self._started} if now.get(n) != self._started.get(n))

    def report(self) -> dict:
        problem, now = self._problem()
        waiting = self.pending()

        def saved(name: str) -> str | None:
            if name in now:
                return now[name]
            return None if name in self._started else self.environ.get(name)  # from elsewhere, like a drop-in
        entries = [{
            "name": e.name, "default": e.default, "source": self.source(e.name, now),
            "value": self.environ.get(e.name) or e.default, "saved": saved(e.name) or e.default,
            "pending": e.name in waiting, "live": e.live} for e in ENTRIES.values()]
        return {"file": str(self.path), "writable": problem is None, "problem": problem, "entries": entries,
                "others": sorted(n for n in now if n not in ENTRIES and n not in INSTALLER), "pending": waiting}

    def save(self, values: dict[str, str | None]) -> list[str]:
        """Write these; None or "" = back to the default. Returns the names that changed."""
        clean: dict[str, str | None] = {}
        for name, value in values.items():
            entry = ENTRIES.get(name)
            if entry is None:
                raise ConfigError(f"{name[:60]} cannot be changed here")
            if value is not None and value.strip() and len(value) > 2000:
                raise ConfigError(f"{name}: too long")
            try:
                clean[name] = entry.check(value) if value is not None and value.strip() else None
            except ConfigError as e:
                raise ConfigError(f"{name}: {e}") from None
        with self._lock:
            problem, now = self._problem()
            if problem:
                raise ConfigError(problem)
            clean = {n: v for n, v in clean.items() if now.get(n) != v}
            if not clean:
                return []
            text = changed_text(self._read(), clean)
            want = {n: v for n, v in {**now, **clean}.items() if v is not None}
            if parse(text) != want:  # nothing but these may change
                raise ConfigError(f"{self.path} has to be changed by hand: it is written in an unusual way")
            data = text.encode()
            if len(data) > MAX_SIZE:  # it could not be read again
                raise ConfigError(f"{self.path} would be too large: shorten it by hand first")
            write_atomic(self.path, data, like=self.path)
            for name, value in clean.items():
                if ENTRIES[name].live:
                    for d in (self.environ, self._started):
                        if value is None:
                            d.pop(name, None)
                        else:
                            d[name] = value
            return sorted(clean)


def write_atomic(path: Path, data: bytes, mode: int = 0o600, like: Path | None = None) -> None:
    """The whole new file or the old one, never a part of it. A new file under a name of its own takes the place of
    ``path``, so a link there is replaced and not followed. ``like``: mode and owner of that file."""
    if like is not None:
        st = os.stat(like, follow_symlinks=False)
        mode = stat.S_IMODE(st.st_mode)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if like is not None and (st.st_uid, st.st_gid) != (os.geteuid(), os.getegid()):
                try:
                    os.fchown(f.fileno(), st.st_uid, st.st_gid)
                except OSError:  # it was root's (an old install): it belongs to the service from now on
                    log.info("%s belongs to the service user now", path)
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
