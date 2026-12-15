"""Is a TXT record visible on the zone's authoritative name servers? (DNS-01, see certs.py)

A very small DNS client (UDP, TCP when the answer is truncated) so no resolver library is needed:
find the zone's name servers through the system resolver (/etc/resolv.conf), then ask each of them
directly, without recursion and so without caches. Let's Encrypt validates the same way.
"""
from __future__ import annotations

import logging
import secrets
import socket
import struct
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)
A, NS, CNAME, TXT = 1, 2, 5, 16
RESOLV_CONF = Path("/etc/resolv.conf")
Query = Callable[[str, str, int, bool], "Answer"]


class DnsError(Exception):
    pass


class Answer:
    """The answer section of one response: (owner name, type, value) with names in lowercase."""

    def __init__(self, rcode: int, records: list[tuple[str, int, object]]):
        self.rcode, self.records = rcode, records

    def values(self, name: str, rtype: int) -> list:
        name = name.lower().rstrip(".")
        return [v for n, t, v in self.records if t == rtype and n == name]


def _encode_name(name: str) -> bytes:
    out = b""
    for label in name.rstrip(".").split("."):
        raw = label.encode("ascii")
        if not 0 < len(raw) < 64:
            raise DnsError(f"not a DNS name: {name}")
        out += bytes([len(raw)]) + raw
    return out + b"\0"


def _read_name(data: bytes, pos: int) -> tuple[str, int]:
    labels, end, hops = [], None, 0
    while True:
        if pos >= len(data):
            raise DnsError("truncated DNS message")
        n = data[pos]
        if n == 0:
            pos += 1
            break
        if n & 0xC0 == 0xC0:  # compression pointer
            if pos + 1 >= len(data) or hops > 20:
                raise DnsError("bad DNS name compression")
            if end is None:
                end = pos + 2
            pos = ((n & 0x3F) << 8) | data[pos + 1]
            hops += 1
            continue
        labels.append(data[pos + 1:pos + 1 + n].decode("ascii", "replace"))
        pos += 1 + n
    return ".".join(labels).lower(), end if end is not None else pos


def build_query(name: str, rtype: int, recurse: bool, qid: int) -> bytes:
    return struct.pack(">HHHHHH", qid, 0x0100 if recurse else 0, 1, 0, 0, 0) + _encode_name(name) + \
        struct.pack(">HH", rtype, 1)


def parse_response(data: bytes, qid: int) -> tuple[Answer, bool]:
    """(answer, truncated)."""
    if len(data) < 12:
        raise DnsError("short DNS message")
    rid, flags, qd, an, _, _ = struct.unpack(">HHHHHH", data[:12])
    if rid != qid:
        raise DnsError("DNS answer does not match the query")
    pos = 12
    for _ in range(qd):
        _, pos = _read_name(data, pos)
        pos += 4
    records: list[tuple[str, int, object]] = []
    for _ in range(an):
        owner, pos = _read_name(data, pos)
        if pos + 10 > len(data):
            raise DnsError("truncated DNS message")
        rtype, _, _, rdlen = struct.unpack(">HHIH", data[pos:pos + 10])
        pos += 10
        rdata = data[pos:pos + rdlen]
        if rtype in (NS, CNAME):
            records.append((owner, rtype, _read_name(data, pos)[0]))
        elif rtype == TXT:
            parts, i = [], 0
            while i < len(rdata):
                parts.append(rdata[i + 1:i + 1 + rdata[i]])
                i += 1 + rdata[i]
            records.append((owner, rtype, b"".join(parts).decode("utf-8", "replace")))
        pos += rdlen
    return Answer(flags & 0x000F, records), bool(flags & 0x0200)


def query(server: str, name: str, rtype: int, recurse: bool = False, timeout: float = 3.0) -> Answer:
    """One question to one server (an IP address)."""
    qid = secrets.randbelow(65536)
    msg = build_query(name, rtype, recurse, qid)
    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            s.sendto(msg, (server, 53))
            data, _ = s.recvfrom(4096)
        ans, truncated = parse_response(data, qid)
        if truncated:
            with socket.create_connection((server, 53), timeout=timeout) as t:
                t.sendall(struct.pack(">H", len(msg)) + msg)
                buf = b""
                while len(buf) < 2 or len(buf) < 2 + struct.unpack(">H", buf[:2])[0]:
                    chunk = t.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
            ans, _ = parse_response(buf[2:], qid)
        return ans
    except (OSError, struct.error, IndexError) as e:
        raise DnsError(f"{server}: {type(e).__name__}") from None


def system_resolvers() -> list[str]:
    try:
        lines = RESOLV_CONF.read_text().splitlines()
    except OSError:
        return []
    return [p[1].split("%")[0] for p in (ln.split() for ln in lines) if len(p) > 1 and p[0] == "nameserver"]


def authoritative_servers(fqdn: str, ask: Query = query, resolvers: list[str] | None = None,
                          resolve: Callable[[str], list[str]] | None = None) -> list[str]:
    """Addresses of the name servers of the zone that holds ``fqdn`` ([] when they cannot be found)."""
    resolvers = system_resolvers() if resolvers is None else resolvers
    labels = fqdn.lower().rstrip(".").split(".")
    for i in range(len(labels) - 1):  # never ask for the TLD's servers
        zone = ".".join(labels[i:])
        for r in resolvers:
            try:
                hosts = ask(r, zone, NS, True).values(zone, NS)
            except DnsError as e:
                log.debug("NS lookup for %s failed: %s", zone, e)
                continue
            if hosts:
                out: list[str] = []
                for h in hosts:
                    out += (resolve or _addresses)(str(h))
                return sorted(set(out))
            break  # this resolver answered: no NS at this name, go one label up
    return []


def _addresses(host: str) -> list[str]:
    try:
        return sorted({str(a[4][0]) for a in socket.getaddrinfo(host, 53, type=socket.SOCK_DGRAM)})
    except OSError:
        return []


def wait_for_txt(fqdn: str, value: str, min_wait: float = 0, timeout: float = 180, interval: float = 5,
                 ask: Query = query, servers: list[str] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> tuple[bool | None, str]:
    """Wait ``min_wait`` seconds, then until every authoritative server answers ``value`` for ``fqdn``.

    (True, …) all servers have it; (False, …) the timeout passed; (None, …) it could not be checked
    (no resolver, no name server found or reachable, or the name is a CNAME): only ``min_wait`` was waited."""
    start = clock()
    if min_wait > 0:
        sleep(min_wait)
    if servers is None:
        servers = authoritative_servers(fqdn, ask)
    if not servers:
        return None, "the zone's name servers could not be determined"
    missing = list(servers)
    while True:
        missing, reachable = [], 0
        for s in servers:
            try:
                ans = ask(s, fqdn, TXT, False)
            except DnsError as e:
                log.debug("TXT lookup for %s failed: %s", fqdn, e)
                continue  # e.g. no IPv6 route from here: the other servers decide
            reachable += 1
            if ans.values(fqdn, CNAME):
                return None, f"{fqdn} is a CNAME (delegated challenge)"
            if value not in ans.values(fqdn, TXT):
                missing.append(s)
        if not reachable:
            return None, "none of the zone's name servers answered"
        if not missing:
            return True, f"visible on {reachable} name server(s) after {clock() - start:.0f} s"
        if clock() - start >= timeout:
            return False, f"still missing on {', '.join(missing)} after {timeout:.0f} s"
        sleep(interval)
