"""The certificate of Proxer's own web UI: what it says, another one in its place, and a start that survives a bad one.

A certificate and its key are two files, and the service cannot start with two that do not belong together. So a new
pair is loaded the way the server loads it before anything is touched, the pair in use stays beside it as
``<file>.previous``, and ``settle()`` puts that one back at the start when the files in place cannot be used.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import re
import shutil
import ssl
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .ownconfig import write_atomic

log = logging.getLogger(__name__)

PEM_RE = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.S)
MAX_CERT, MAX_KEY = 128 * 1024, 32 * 1024
_lock = threading.Lock()


class CertError(ValueError):
    """The pair is refused, or cannot be replaced here. Never holds a part of a key."""


def _previous(path: Path) -> Path:
    return path.with_name(path.name + ".previous")


def _loads(cert: Path, key: Path) -> str | None:
    """Why the web server could not use these two files; None: it can."""
    def no_password() -> str:
        raise ValueError("the key has a password")
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key, no_password)
    except (OSError, ValueError) as e:  # ssl.SSLError is an OSError
        return getattr(e, "reason", None) or getattr(e, "strerror", None) or str(e) or type(e).__name__
    return None


def info(pem: str) -> dict[str, Any] | None:
    """What the first certificate says; None when there is none."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes

    m = PEM_RE.search(pem)
    try:
        cert = x509.load_pem_x509_certificate(m[0].encode()) if m else None
        if cert is None:
            return None
        names: list[str] = []
        try:
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            names = [*san.get_values_for_type(x509.DNSName), *map(str, san.get_values_for_type(x509.IPAddress))]
        except x509.ExtensionNotFound:
            pass
        return {"names": names, "subject": cert.subject.rfc4514_string(), "issuer": cert.issuer.rfc4514_string(),
                "self_signed": cert.issuer == cert.subject, "not_before": cert.not_valid_before_utc.timestamp(),
                "not_after": cert.not_valid_after_utc.timestamp(),
                "sha256": cert.fingerprint(hashes.SHA256()).hex(":").upper()}
    except ValueError:
        return None


def _covers(names: list[str], host: str) -> bool:
    host = host.lower().rstrip(".")
    try:
        ip = str(ipaddress.ip_address(host))
    except ValueError:
        return any(n.lower() == host or n.startswith("*.") and n[1:].lower() == host[host.find("."):] for n in names)
    return ip in names


def checked(cert_pem: str, key_pem: str, host: str = "") -> tuple[bytes, bytes, dict[str, Any], list[str]]:
    """The pair as it would be stored, what the certificate says, and what to think about before using it. ``host``: the
    name this browser reached Proxer by. CertError when browsers or the server could not work with it."""
    from cryptography import x509
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec, rsa

    if len(cert_pem) > MAX_CERT or len(key_pem) > MAX_KEY:
        raise CertError("that is too long for a certificate and its key")
    try:
        chain = [x509.load_pem_x509_certificate(b.encode()) for b in PEM_RE.findall(cert_pem)]
    except (ValueError, UnsupportedAlgorithm):
        raise CertError("the certificate cannot be read") from None
    if not chain:
        raise CertError("the certificate must be PEM text (-----BEGIN CERTIFICATE-----)")
    try:
        key = serialization.load_pem_private_key(key_pem.strip().encode(), None)
    except TypeError:
        raise CertError("the key has a password: store it without one (openssl pkey -in key.pem -out plain.pem)"
                        ) from None
    except (ValueError, UnsupportedAlgorithm):
        raise CertError("the key cannot be read: it must be PEM text (-----BEGIN PRIVATE KEY-----)") from None
    if isinstance(key, rsa.RSAPrivateKey):
        if key.key_size < 2048:
            raise CertError("an RSA key needs at least 2048 bits")
    elif not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name not in ("secp256r1", "secp384r1"):
        raise CertError("browsers accept RSA keys and the curves P-256 and P-384 only")

    def public(k: Any) -> bytes:
        return k.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    own = next((c for c in chain if public(c.public_key()) == public(key.public_key())), None)
    if own is None:
        raise CertError("the key does not belong to this certificate")
    chain = [own, *(c for c in chain if c != own)]
    now = datetime.now(UTC)
    if own.not_valid_after_utc <= now:
        raise CertError(f"the certificate expired on {own.not_valid_after_utc:%Y-%m-%d}")
    if own.not_valid_before_utc > now:
        raise CertError(f"the certificate is only valid from {own.not_valid_before_utc:%Y-%m-%d %H:%M} UTC on")
    try:
        usage = own.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if x509.ExtendedKeyUsageOID.SERVER_AUTH not in usage:
            raise CertError("the certificate is not made for a web server (extended key usage)")
    except x509.ExtensionNotFound:
        pass
    pem = b"".join(c.public_bytes(serialization.Encoding.PEM) for c in chain)
    said = info(pem.decode())
    if not said or not said["names"]:
        raise CertError("the certificate names no address (subject alternative name): browsers refuse it")
    plain = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption())
    warnings = []
    if host and not _covers(said["names"], host):
        warnings.append(f"It is not valid for {host}, the address you use now: open Proxer by one of its names.")
    if said["self_signed"]:
        warnings.append("It is self-signed: browsers warn until you trust it.")
    elif len(chain) == 1:
        warnings.append("It comes without the certificates of its issuer. If browsers do not trust it, add the "
                        "intermediate certificates below it (often called fullchain).")
    if said["not_after"] - time.time() < 30 * 86400:
        warnings.append("It expires in less than 30 days. Proxer does not renew it.")
    return pem, plain, said, warnings


class WebCert:
    """``cert`` and ``key``: the files the service was started with (PROXER_TLS_CERT and PROXER_TLS_KEY), None without
    HTTPS. ``home``: Proxer's config folder; files anywhere else belong to somebody else and are only shown."""

    def __init__(self, cert: str | None, key: str | None, home: Path):
        self.cert, self.key = (Path(cert), Path(key)) if cert and key else (None, None)
        self.home = home
        self._started = self._chain()

    def _chain(self) -> list[str]:
        """Every certificate in the file, without line breaks: new intermediate certificates are a change as well."""
        try:
            return ["".join(b.split()) for b in PEM_RE.findall(self.cert.read_text())] if self.cert else []
        except (OSError, ValueError):
            return []

    def _now(self) -> dict[str, Any] | None:
        try:
            return info(self.cert.read_text()) if self.cert else None
        except (OSError, ValueError):
            return None

    def problem(self) -> str | None:
        """Why the certificate cannot be replaced here."""
        if self.cert is None or self.key is None:
            return "Proxer runs without HTTPS."
        for p in (self.cert, self.key):
            if p.is_symlink() or p.resolve() != p.absolute() or not p.is_relative_to(self.home):
                return f"{p} is a link or outside {self.home}: replace it where it comes from."
        return None if os.access(self.cert.parent, os.W_OK) else f"Proxer may not write in {self.cert.parent}."

    @property
    def pending(self) -> bool:
        now = self._chain()
        return bool(now and self._started and now != self._started)

    def report(self) -> dict[str, Any] | None:
        if self.cert is None:
            return None
        return {"file": str(self.cert), "key_file": str(self.key), "info": self._now(), "pending": self.pending,
                "problem": self.problem()}

    def replace(self, cert_pem: str, key_pem: str) -> None:
        pem, key, _, _ = checked(cert_pem, key_pem)
        with _lock:
            if why := self.problem():
                raise CertError(why)
            assert self.cert and self.key
            with tempfile.TemporaryDirectory(prefix=".new-", dir=self.cert.parent) as tmp:
                a, b = Path(tmp) / "crt", Path(tmp) / "key"
                write_atomic(a, pem)
                write_atomic(b, key)
                if why := _loads(a, b):
                    raise CertError(f"the web server cannot use this pair ({why})")
            # The one that is kept is the one in use: a second replacement before the restart does not push it out.
            kept = self.pending and _loads(_previous(self.cert), _previous(self.key)) is None
            if not kept and _loads(self.cert, self.key) is None:
                _put(self.cert.read_bytes(), self.key.read_bytes(), _previous(self.cert), _previous(self.key))
            _put(pem, key, self.cert, self.key)


def _put(pem: bytes, key: bytes, cert_file: Path, key_file: Path) -> None:
    write_atomic(key_file, key, 0o600)
    write_atomic(cert_file, pem, 0o644)


def settle(cert: str, key: str) -> None:
    """Before the web server starts: when the pair in place cannot be used (a replacement that was cut off, a file
    copied by hand, one that is gone), the one before it is put back, and the bad files stay as ``<file>.refused``."""
    c, k = Path(cert), Path(key)
    why = _loads(c, k)
    if why is None:
        return
    old_c, old_k = _previous(c), _previous(k)
    if _loads(old_c, old_k) is not None:
        log.error("the web UI's certificate %s cannot be used with its key: %s", c, why)
        return
    try:
        for p in (p for p in (c, k) if p.exists()):
            shutil.copy2(p, p.with_name(p.name + ".refused"), follow_symlinks=False)
        _put(old_c.read_bytes(), old_k.read_bytes(), c, k)
    except OSError as e:
        log.error("the previous certificate of the web UI cannot be put back: %s", e)
        return
    log.warning("the web UI's certificate cannot be used with its key (%s): the previous one is back, the files are "
                "kept as %s.refused and %s.refused", why, c, k)


def local_trust(cert: str) -> ssl.SSLContext:
    """For the CLI, which talks to the service at 127.0.0.1: exactly the web UI's certificate, whatever names it has,
    and the one before it, which the service has until it is restarted."""
    pems = []
    for p in (Path(cert), _previous(Path(cert))):
        try:
            if m := PEM_RE.search(p.read_text()):
                pems.append(m[0])
        except (OSError, ValueError):
            continue
    ctx = ssl.create_default_context(cadata="\n".join(pems) or None)
    ctx.check_hostname = False
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx
