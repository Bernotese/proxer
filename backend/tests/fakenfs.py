"""A fake NFS 3 server (portmapper, mountd and nfsd on one TCP port), as far as proxer/nfs3.py uses it. The answers have
the shape of Linux' own server, which the client was tested against."""
from __future__ import annotations

import socketserver
import struct
import threading


def opaque(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data + b"\0" * (-len(data) % 4)


class FakeNfs:
    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.exports = {"/mnt/tank/proxer": "ok"}  # path -> ok, or closed
        self.fail: dict[int, list[int]] = {}  # procedure -> the status of its next answers
        self.short = 0  # the server takes at most this much per write
        self.damage = False  # what is read differs from what was written
        self.restart = False  # the server restarted between the writes and the commit
        self.modes: dict[str, int] = {}
        self.calls: list[int] = []
        self.plain_list = False  # a server that leaves the attributes out of a listing
        fake = self

        class Handler(socketserver.BaseRequestHandler):
            def read(self, n: int) -> bytes:
                out = b""
                while len(out) < n:
                    part = self.request.recv(n - len(out))
                    if not part:
                        raise EOFError
                    out += part
                return out

            def handle(self):
                try:
                    while True:
                        n = struct.unpack(">I", self.read(4))[0] & 0x7FFFFFFF
                        out = fake.answer(self.read(n))
                        cut = len(out) // 8 * 4  # in two fragments
                        self.request.sendall(struct.pack(">I", cut) + out[:cut]
                                             + struct.pack(">I", 0x80000000 | (len(out) - cut)) + out[cut:])
                except (EOFError, ConnectionError):
                    pass

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def answer(self, msg: bytes) -> bytes:
        xid, kind, rpc, prog, _, proc, flavor, n = struct.unpack(">8I", msg[:32])
        assert (kind, rpc, flavor) == (0, 2, 1)
        args = msg[32 + n + 8:]
        head = struct.pack(">6I", xid, 1, 0, 0, 0, 0)
        if prog == 100000:
            return head + struct.pack(">I", self.port)
        if prog == 100005:
            path = args[4:4 + struct.unpack(">I", args[:4])[0]].decode()
            state = self.exports.get(path)
            if state != "ok":
                return head + struct.pack(">I", 13)
            return head + struct.pack(">I", 0) + opaque(b"ROOT") + struct.pack(">II", 1, 1)
        self.calls.append(proc)
        if self.fail.get(proc):
            return head + struct.pack(">III", self.fail[proc].pop(0), 0, 0)
        return head + getattr(self, f"proc_{proc}")(args)

    # --- pieces -------------------------------------------------------------------------------------
    @staticmethod
    def take(args: bytes) -> tuple[bytes, bytes]:
        n = struct.unpack(">I", args[:4])[0]
        return args[4:4 + n], args[4 + n + -n % 4:]

    def named(self, args: bytes) -> tuple[str, bytes]:
        fh, rest = self.take(args)
        assert fh == b"ROOT"
        name, rest = self.take(rest)
        return name.decode(), rest

    def attr(self, size: int, kind: int = 1) -> bytes:
        return struct.pack(">5I", kind, 0o600, 1, 0, 0) + struct.pack(">QQ", size, size) + b"\0" * 24 \
            + struct.pack(">6I", 1, 0, 1_800_000_000, 0, 1, 0)

    WCC = struct.pack(">II", 0, 0)

    def proc_1(self, args):
        return struct.pack(">I", 0) + self.attr(len(self.files[self.take(args)[0].decode()]))

    def proc_3(self, args):
        name, _ = self.named(args)
        if name not in self.files:
            return struct.pack(">II", 2, 0)
        return struct.pack(">I", 0) + opaque(name.encode()) + struct.pack(">II", 0, 0)

    def proc_6(self, args):
        fh, rest = self.take(args)
        offset, count = struct.unpack(">QI", rest)
        data = self.files[fh.decode()]
        part = data[offset:offset + count]
        if self.damage:
            part = b"?" + part[1:]
        return struct.pack(">II", 0, 1) + self.attr(len(data)) \
            + struct.pack(">II", len(part), offset + count >= len(data)) + opaque(part)

    def proc_7(self, args):
        fh, rest = self.take(args)
        offset, count, stable = struct.unpack(">QII", rest[:16])
        data = self.take(rest[16:])[0]
        assert len(data) == count and len(self.files[fh.decode()]) == offset
        data = data[:self.short or None]
        self.files[fh.decode()] += data
        return struct.pack(">I", 0) + self.WCC + struct.pack(">II", len(data), stable) + b"verifier"

    def proc_8(self, args):
        name, rest = self.named(args)
        how, has_mode, mode, uid, gid, has_size, size, atime, mtime = struct.unpack(">IIIIIIQII", rest)
        assert (how, has_mode, uid, gid, has_size, size, atime, mtime) == (0, 1, 0, 0, 1, 0, 0, 0)
        self.files[name], self.modes[name] = b"", mode
        return struct.pack(">II", 0, 1) + opaque(name.encode()) + struct.pack(">I", 0) + self.WCC

    def proc_12(self, args):
        name, _ = self.named(args)
        if self.files.pop(name, None) is None:
            return struct.pack(">I", 2) + self.WCC
        return struct.pack(">I", 0) + self.WCC

    def proc_14(self, args):
        old, rest = self.named(args)
        new, _ = self.named(rest)
        self.files[new] = self.files.pop(old)
        return struct.pack(">I", 0) + self.WCC * 2

    def proc_17(self, args):
        """Three entries per answer, so that a listing takes several."""
        _, rest = self.take(args)
        cookie = struct.unpack(">Q", rest[:8])[0]
        rows = [(".", None), ("..", None), ("folder", None), *((n, len(d)) for n, d in sorted(self.files.items()))]
        out = struct.pack(">II", 0, 0) + b"12345678"
        part = rows[cookie:cookie + 3]
        for i, (name, size) in enumerate(part, cookie + 1):
            out += struct.pack(">IQ", 1, i) + opaque(name.encode()) + struct.pack(">Q", i)
            if size is None:
                out += struct.pack(">I", 1) + self.attr(0, 2) + struct.pack(">I", 0)
            elif self.plain_list:
                out += struct.pack(">II", 0, 0)
            else:
                out += struct.pack(">I", 1) + self.attr(size) + struct.pack(">I", 1) + opaque(name.encode())
        return out + struct.pack(">II", 0, cookie + 3 >= len(rows))

    def proc_21(self, args):
        return struct.pack(">I", 0) + self.WCC + (b"restart!" if self.restart else b"verifier")
