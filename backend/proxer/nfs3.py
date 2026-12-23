"""A small NFS 3 client in user space: puts files on an NFS share, reads them back, lists and removes them.

Proxer's container is unprivileged, and such a container cannot mount NFS. Its own backups go to the NAS
without a mount: this speaks the protocol itself (RFC 1813 over ONC RPC, RFC 5531, on TCP) and does only what
nasbackup.py needs. NFS 3 has no login: the server decides by the address, and usually takes requests only from
a port below 1024. The service may open one (CAP_NET_BIND_SERVICE); without that right a high port is tried.

What travels is neither encrypted nor signed. nasbackup.py sends encrypted archives only.
"""
from __future__ import annotations

import errno
import itertools
import os
import random
import socket
import struct
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO

PORTMAP, MOUNT, NFS = (100000, 2), (100005, 3), (100003, 3)
PORTMAP_PORT = 111
TIMEOUT = 20.0
CHUNK = 64 * 1024  # every server takes this much in one request
MAX_REPLY = 4 * 1024 * 1024
JUKEBOX = 10008  # "later": the server is busy, for example right after its start
FILE = 1  # ftype3
ERRORS = {1: "not permitted", 2: "no such file or folder", 5: "input/output error", 13: "access denied",
          17: "exists already", 20: "not a folder", 21: "is a folder", 27: "too large", 28: "no space left",
          30: "the share is read-only", 69: "the quota is used up", 70: "the file handle is out of date",
          10004: "not supported", 10006: "the server has an internal error", JUKEBOX: "the server is busy"}


class NfsError(OSError):
    """An answer of the server that is no success (``code``: its status, 0 = none), or no usable answer."""

    def __init__(self, text: str, code: int = 0):
        super().__init__(text)
        self.code = code


@dataclass
class Entry:
    name: str
    size: int
    mtime: float


# --- XDR (RFC 4506) ----------------------------------------------------------------------------------
def _opaque(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data + b"\0" * (-len(data) % 4)


class _Reader:
    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def take(self, n: int) -> bytes:
        out = self.data[self.pos:self.pos + n]
        if len(out) != n:
            raise NfsError("the server's answer is cut off")
        self.pos += n
        return out

    def u32(self) -> int:
        return struct.unpack(">I", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack(">Q", self.take(8))[0]

    def opaque(self) -> bytes:
        n = self.u32()
        out = self.take(n)
        self.take(-n % 4)
        return out

    def attr(self) -> tuple[int, int, float]:
        """fattr3 as (type, size, mtime)."""
        kind = self.u32()
        self.take(16)  # mode, nlink, uid, gid
        size = self.u64()
        self.take(8 + 8 + 8 + 8 + 8)  # used, rdev, fsid, fileid, atime
        mtime = self.u32() + self.u32() / 1e9
        self.take(8)  # ctime
        return kind, size, mtime

    def post_attr(self) -> tuple[int, int, float] | None:
        return self.attr() if self.u32() else None

    def wcc(self) -> None:
        if self.u32():
            self.take(8 + 8 + 8)  # size, mtime, ctime before the change
        self.post_attr()


# --- RPC ----------------------------------------------------------------------------------------------
def _connect(host: str, port: int, low: bool) -> socket.socket:
    """A TCP connection; ``low``: from a port below 1024 when this process may open one."""
    error: OSError | None = None
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise NfsError(f"the name {host} cannot be looked up") from e
    for family, kind, proto, _, address in found:
        for own in ([*random.sample(range(600, 1023), 5), 0] if low else [0]):
            sock = socket.socket(family, kind, proto)
            sock.settimeout(TIMEOUT)
            try:
                if own:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    try:
                        sock.bind(("", own))
                    except OSError as e:  # no right to (then the next one is the high port), or in use
                        sock.close()
                        error = e
                        continue
                sock.connect(address)
                return sock
            except OSError as e:
                sock.close()
                error = e
                if not own or e.errno != errno.EADDRNOTAVAIL:  # this pair of ports is in use: the next one
                    break
    if isinstance(error, TimeoutError):
        raise NfsError(f"{host} does not answer on port {port}") from error
    raise NfsError(f"no connection to {host} port {port}: {error and (error.strerror or error)}") from error


class _Rpc:
    """One program on one TCP connection."""

    def __init__(self, host: str, port: int, program: tuple[int, int], low: bool = True):
        self.host, self.program = host, program
        self.sock = _connect(host, port, low)
        self.xids = itertools.count(random.getrandbits(30))

    def close(self) -> None:
        self.sock.close()

    def _read(self, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            part = self.sock.recv(n - len(out))
            if not part:
                raise NfsError(f"{self.host} closed the connection")
            out += part
        return bytes(out)

    def _reply(self) -> bytes:
        out = bytearray()
        while True:
            head = struct.unpack(">I", self._read(4))[0]
            if len(out) + (head & 0x7FFFFFFF) > MAX_REPLY:
                raise NfsError(f"{self.host} sent an answer that is too large")
            out += self._read(head & 0x7FFFFFFF)
            if head & 0x80000000:
                return bytes(out)

    def call(self, proc: int, args: bytes = b"") -> _Reader:
        xid = next(self.xids) & 0xFFFFFFFF
        # AUTH_SYS as root: what the share makes of root is the server's decision
        cred = struct.pack(">I", int(time.time()) & 0xFFFFFFFF) + _opaque(b"proxer") + struct.pack(">III", 0, 0, 0)
        msg = struct.pack(">IIIIII", xid, 0, 2, *self.program, proc) + struct.pack(">I", 1) + _opaque(cred) \
            + struct.pack(">II", 0, 0) + args
        try:
            self.sock.sendall(struct.pack(">I", 0x80000000 | len(msg)) + msg)
            while True:
                r = _Reader(self._reply())
                if r.u32() == xid:
                    break
        except TimeoutError as e:
            raise NfsError(f"{self.host} did not answer in time") from e
        except NfsError:
            raise
        except OSError as e:
            raise NfsError(f"the connection to {self.host} broke: {e.strerror or e}") from e
        if r.u32() != 1:
            raise NfsError(f"{self.host} sent something that is not an answer")
        if r.u32() != 0:
            raise NfsError(f"{self.host} refuses the request (it may ask for Kerberos)", 13)
        r.u32()
        r.opaque()  # the server's verifier
        if status := r.u32():
            raise NfsError(f"{self.host} does not offer NFS 3" if status in (1, 2)
                           else f"{self.host} did not understand the request ({status})", 10004)
        return r


def _port(host: str, program: tuple[int, int], what: str) -> int:
    rpc = _Rpc(host, PORTMAP_PORT, PORTMAP, low=False)
    try:
        port = rpc.call(3, struct.pack(">IIII", *program, socket.IPPROTO_TCP, 0)).u32()
    finally:
        rpc.close()
    if not port:
        raise NfsError(f"{host} does not offer {what}: is the NFS service running, with NFS 3 switched on?")
    return port


# --- the share -----------------------------------------------------------------------------------------
class Share:
    """The top folder of an NFS share. A context manager; every method raises NfsError."""

    def __init__(self, host: str, path: str):
        self.host, self.path = host, path
        rpc = _Rpc(host, _port(host, MOUNT, "NFS mounts"), MOUNT)
        try:
            own, port = rpc.sock.getsockname()[:2]
            r = rpc.call(1, _opaque(path.encode()))
            if status := r.u32():
                why = {2: "there is no such share", 13: f"there is no such share, or it is not open to this address "
                                                        f"({own})"}.get(status, ERRORS.get(status, f"error {status}"))
                if port >= 1024 and status == 13:
                    why += "; Proxer also may not use a port below 1024 here, which most servers ask for"
                raise NfsError(f"{host}:{path}: {why}", status)
            self.root = r.opaque()
        finally:
            rpc.close()
        self.rpc = _Rpc(host, _port(host, NFS, "NFS 3"), NFS)

    def __enter__(self) -> Share:
        return self

    def __exit__(self, *_: object) -> None:
        self.rpc.close()

    def _call(self, proc: int, args: bytes, what: str) -> _Reader:
        for wait in (1, 2, 4, 8, 0):
            r = self.rpc.call(proc, args)
            status = r.u32()
            if status != JUKEBOX or not wait:
                break
            time.sleep(wait)
        if status:
            raise NfsError(f"{what}: {ERRORS.get(status, f'error {status}')}", status)
        return r

    def _name(self, name: str) -> bytes:
        return _opaque(self.root) + _opaque(name.encode())

    def _lookup(self, name: str) -> bytes:
        return self._call(3, self._name(name), name).opaque()

    def list(self) -> list[Entry]:
        """The files of the folder (no folders, no links)."""
        out, cookie, verifier = [], 0, b"\0" * 8
        while True:
            args = _opaque(self.root) + struct.pack(">Q", cookie) + verifier + struct.pack(">II", 8192, 32768)
            r = self._call(17, args, f"reading {self.path}")
            r.post_attr()
            verifier = r.take(8)
            more = False
            while r.u32():
                more = True
                r.u64()
                name = r.opaque().decode(errors="replace")
                cookie = r.u64()
                attr = r.post_attr()
                if r.u32():
                    r.opaque()
                if attr is None and name not in (".", ".."):  # the server may leave them out
                    a = self._call(1, _opaque(self._lookup(name)), name)
                    attr = a.attr()
                if attr and attr[0] == FILE:
                    out.append(Entry(name, attr[1], attr[2]))
            if r.u32() or not more:
                return sorted(out, key=lambda e: e.name)

    def write(self, name: str, src: BinaryIO) -> int:
        """Write a file (mode 0600), replacing one of that name. It is on the server's disk afterwards. Returns its
        size."""
        sattr = struct.pack(">IIIIIQII", 1, 0o600, 0, 0, 1, 0, 0, 0)  # mode; no uid, no gid; size 0; no times
        r = self._call(8, self._name(name) + struct.pack(">I", 0) + sattr, f"creating {name}")
        fh = r.opaque() if r.u32() else self._lookup(name)
        offset, verifiers = 0, set()
        while chunk := src.read(CHUNK):
            while chunk:
                args = _opaque(fh) + struct.pack(">QII", offset, len(chunk), 0) + _opaque(chunk)
                r = self._call(7, args, f"writing {name}")
                r.wcc()
                done = r.u32()
                r.u32()
                verifiers.add(r.take(8))
                if not 0 < done <= len(chunk):
                    raise NfsError(f"writing {name}: the server took {done} of {len(chunk)} bytes")
                offset, chunk = offset + done, chunk[done:]
        r = self._call(21, _opaque(fh) + struct.pack(">QI", 0, 0), f"writing {name}")
        r.wcc()
        verifiers.add(r.take(8))
        if len(verifiers) > 1:  # it restarted in between: what it had only in memory is gone
            raise NfsError(f"writing {name}: the server restarted meanwhile")
        return offset

    def read(self, name: str) -> Iterator[bytes]:
        fh, offset = self._lookup(name), 0
        while True:
            r = self._call(6, _opaque(fh) + struct.pack(">QI", offset, CHUNK), f"reading {name}")
            r.post_attr()
            r.u32()
            eof = r.u32()
            data = r.opaque()
            offset += len(data)
            if data:
                yield data
            if eof:
                return
            if not data:
                raise NfsError(f"reading {name}: the server stopped before the end of the file")

    def rename(self, old: str, new: str) -> None:
        self._call(14, self._name(old) + self._name(new), f"renaming {old}")

    def remove(self, name: str) -> None:
        self._call(12, self._name(name), f"removing {name}")


def split(source: str) -> tuple[str, str]:
    """``server:/path`` as (server, path)."""
    host, sep, path = source.partition(":/")
    if source.startswith("["):  # [2001:db8::1]:/path
        host, sep, path = source[1:].partition("]:/")
    if not sep or not host or "/" in host or any(c.isspace() for c in source):
        raise ValueError("an NFS share is written as server:/path")
    return host, os.path.normpath("/" + path)


def own_address(host: str) -> str:
    """The address of this machine a server at ``host`` sees (no packet is sent)."""
    family, kind, proto, _, address = socket.getaddrinfo(host, 2049, type=socket.SOCK_DGRAM)[0]
    with socket.socket(family, kind, proto) as s:
        s.connect(address)
        return s.getsockname()[0]
