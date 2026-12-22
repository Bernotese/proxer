"""The HTTP client every provider uses: timeouts, the connection's TLS options, no redirects, and
failures turned into IntegrationError messages a person can act on.

Rules that hold for every provider:

- only http and https endpoints (the model checks it; private addresses are fine, an admin or operator
  configured the endpoint);
- a redirect is never followed, so credentials are never sent to a host the connection does not name;
- an error message never contains credentials: the URL is shown without query string, and the values
  given as ``redact`` are cut out of whatever text the product sent back.
"""
from __future__ import annotations

import base64
import logging
import re
import ssl
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..models import Integration
from . import IntegrationError

log = logging.getLogger(__name__)
TIMEOUT = httpx.Timeout(20.0, connect=8.0)
MAX_DETAIL = 240


def origin(url: str) -> str:
    """scheme://host[:port] of a URL: what error messages show (never path secrets or a query)."""
    u = urlsplit(url)
    host = f"[{u.hostname}]" if u.hostname and ":" in u.hostname else (u.hostname or "")
    return f"{u.scheme}://{host}" + (f":{u.port}" if u.port else "")


def ca_context(pem: str) -> ssl.SSLContext:
    """Trust these certificates and no others. Raises ssl.SSLError when the text is not PEM."""
    ctx = ssl.create_default_context(cadata=pem)
    # Python 3.13 refuses a CA without the key usage extension, and that is what `openssl req -x509` makes: the CA
    # of many a homelab. Somebody entered exactly this one, so its form does not matter.
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    # No CA among them (CA:FALSE): this is the server's own certificate. Then only the server that has its key can
    # answer with it, and the name in it, often just "localhost", does not matter.
    if (n := ctx.cert_store_stats())["x509"] and not n["x509_ca"]:
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        ctx.check_hostname = False
    return ctx


def tls_verify(integration: Integration) -> Any:
    if not integration.endpoint.lower().startswith("https://"):
        return True
    if integration.tls.ca:
        try:
            return ca_context(integration.tls.ca)
        except ssl.SSLError as e:
            raise IntegrationError("the CA certificate of the connection is not a valid PEM certificate",
                                   kind="config") from e
    return bool(integration.tls.verify)


_PEM_CERT = re.compile(r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", re.S)


def tls_rules(integration: Integration) -> tuple:
    """What decides which server certificate this connection accepts, in a form that compares equal exactly
    when `tls_verify` would act the same: nothing for a plain http endpoint, the set of CA certificates (however
    the PEM text is wrapped or ordered) when one is given, else whether certificates are verified at all."""
    if not integration.endpoint.lower().startswith("https://"):
        return ("plain",)
    if integration.tls.ca:
        try:
            certs = frozenset(base64.b64decode("".join(block.split()), validate=True)
                              for block in _PEM_CERT.findall(integration.tls.ca))
        except ValueError:
            certs = frozenset()
        # text that is not readable PEM is compared as it is: it then counts as changed with every edit
        return ("ca", certs or " ".join(integration.tls.ca.split()))
    return ("verify", bool(integration.tls.verify))


def same_target(integration: Integration, was: Integration | None) -> bool:
    """Does ``integration`` send what it sends to the same, equally well identified server as ``was``: same
    provider type, same endpoint, same TLS rules. Only then do the secret references a stored connection
    already has stay allowed for someone who could not add them (a new name or other settings change
    nothing about where a secret goes)."""
    return was is not None and was.type == integration.type \
        and was.endpoint.rstrip("/") == integration.endpoint.rstrip("/") \
        and tls_rules(was) == tls_rules(integration)


def _chain(e: BaseException) -> list[BaseException]:
    out, seen = [], set()
    cur: BaseException | None = e
    while cur is not None and id(cur) not in seen:
        out.append(cur)
        seen.add(id(cur))
        cur = cur.__cause__ or cur.__context__
    return out


def connect_error(origin: str, e: BaseException, can_skip: bool = True) -> IntegrationError:
    """The IntegrationError for a connection that could not be made (TLS, refused, unknown name). ``can_skip``: the
    verification can be switched off there."""
    skip = " or switch verification off" if can_skip else ""
    chain = _chain(e)
    text = " ".join(str(x) for x in chain)
    cert = next((x for x in chain if isinstance(x, ssl.SSLCertVerificationError)), None)
    if cert is not None or "CERTIFICATE_VERIFY_FAILED" in text:
        if "Hostname mismatch" in text or "IP address mismatch" in text or "doesn't match" in text:
            return IntegrationError(
                f"the certificate of {origin} is for another name (hostname mismatch): use the name the "
                f"certificate was issued for as the endpoint{',' if skip else ''}{skip}", kind="tls")
        return IntegrationError(f"certificate of {origin} is not trusted: add its CA to the connection"
                                + skip, kind="tls")
    if any(isinstance(x, ssl.SSLError) for x in chain) or "SSL" in text or "TLS" in text.upper().split():
        return IntegrationError(f"TLS handshake with {origin} failed: is the endpoint really https?",
                                kind="tls")
    if any(isinstance(x, ConnectionRefusedError) for x in chain) or "refused" in text.lower():
        return IntegrationError(f"{origin} refused the connection: check address and port", kind="connect")
    if "Name or service not known" in text or "getaddrinfo" in text or "resolution" in text.lower():
        return IntegrationError(f"the host name of {origin} cannot be resolved", kind="connect")
    return IntegrationError(f"cannot reach {origin} ({type(e).__name__})", kind="connect")


class Http:
    """One connection's HTTP session. ``detail`` turns a product's error body into a short text."""

    def __init__(self, integration: Integration, transport: httpx.BaseTransport | None = None,
                 headers: dict[str, str] | None = None, auth: Any = None,
                 redact: list[str | None] | None = None,
                 detail: Callable[[httpx.Response], str] | None = None):
        self.base = integration.endpoint.rstrip("/")
        self.origin = origin(self.base)
        self.redact = [s for s in (redact or []) if s and len(s) >= 4]
        self.detail = detail
        kwargs: dict[str, Any] = {"timeout": TIMEOUT, "follow_redirects": False, "headers": headers or {},
                                  "auth": auth, "trust_env": False}
        if transport is not None:
            kwargs["transport"] = transport
        else:
            kwargs["verify"] = tls_verify(integration)
        self.client = httpx.Client(**kwargs)

    def close(self) -> None:
        self.client.close()

    def clean(self, text: str) -> str:
        """Text from the other side, safe to show: one line, short, without the credentials."""
        text = " ".join(str(text).split())
        for s in self.redact:
            text = text.replace(s, "***")
        return text[:MAX_DETAIL]

    def request(self, method: str, path: str, *, what: str = "", allow: tuple[int, ...] = (),
                **kwargs: Any) -> httpx.Response:
        """Send one request. 2xx and the statuses in ``allow`` come back; anything else raises
        IntegrationError. ``what`` names the operation for the message ("reading the DNS records")."""
        url = self.base + path
        try:
            resp = self.client.request(method, url, **kwargs)
        except httpx.TimeoutException as e:
            raise IntegrationError(f"{self.origin} did not answer in time (timeout)", kind="timeout") from e
        except httpx.TransportError as e:
            raise connect_error(self.origin, e) from e
        if resp.status_code in allow or 200 <= resp.status_code < 300:
            return resp
        raise self.error(resp, what)

    def json(self, resp: httpx.Response, what: str = "") -> Any:
        try:
            return resp.json()
        except ValueError as e:
            raise IntegrationError(f"{self.origin} answered{' ' + what if what else ''} with something that is "
                                   "not JSON: is the endpoint the product's API address?", kind="api") from e

    def error(self, resp: httpx.Response, what: str = "") -> IntegrationError:
        """The IntegrationError for an answer with an error status."""
        code = resp.status_code
        detail = ""
        if self.detail is not None:
            try:
                detail = self.clean(self.detail(resp) or "")
            except Exception as e:  # noqa: BLE001 - an odd error body must not hide the status
                log.debug("error body of %s not understood: %s", self.origin, type(e).__name__)
        tail = f": {detail}" if detail else ""
        op = what or "this request"
        if 300 <= code < 400:
            target = resp.headers.get("location", "")
            to = origin(target) if "://" in target else self.clean(target.split("?")[0])
            return IntegrationError(f"{self.origin} redirects to {to or 'another address'} (HTTP {code}); Proxer "
                                    "does not follow redirects: put the final address into the connection",
                                    kind="redirect", status=code)
        if code == 401:
            return IntegrationError(f"the credentials were refused (HTTP 401){tail}", kind="auth", status=code)
        if code == 403:
            return IntegrationError(f"the token lacks the permission for {op} (HTTP 403){tail}",
                                    kind="permission", status=code)
        if code == 404:
            return IntegrationError(f"{op}: not found at {self.origin} (HTTP 404){tail}; check the endpoint and "
                                    "the product version", kind="not_found", status=code)
        if code == 429:
            return IntegrationError(f"{self.origin} limits requests right now (HTTP 429){tail}; try again later",
                                    kind="rate", status=code)
        return IntegrationError(f"{op} failed at {self.origin} (HTTP {code}){tail}", kind="http", status=code)
