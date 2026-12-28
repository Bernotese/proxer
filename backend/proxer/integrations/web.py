"""Any web address or TCP port, only watched (provider "web"): an app on the NAS, an NFS server (port 2049), a printer.

Nothing is managed there and nothing is logged in to, so it has no credentials. A web address is asked with one GET,
without reading the page; a redirect is an answer and is not followed. A port only has to take the connection.
"""
from __future__ import annotations

import socket
from typing import ClassVar
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ..models import Integration
from . import IntegrationError, Provider, register
from .http import Http, connect_error, origin

CONNECT_TIMEOUT = 8.0


class WebConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: int | None = Field(None, ge=100, le=599, description="the HTTP status a web address has to answer with; "
                                                                 "empty = any from 200 to 399")


def _stay(response: httpx.Response) -> None:
    """Only the status counts: httpx reads where a redirect leads even when it does not follow it, and fails on an
    address that is none."""
    response.headers.pop("location", None)


@register
class WebAddress(Provider):
    type = "web"
    label = "Web address or port"
    capabilities: ClassVar[frozenset[str]] = frozenset({"watch"})
    products = ("Anything with a web address or an open TCP port. Proxer only asks whether it answers: it does not log "
                "in and changes nothing there.")
    default_endpoint = "https://photos.lab.example"
    schemes = ("http", "https", "tcp")
    takes_credentials = False
    Config = WebConfig
    config: WebConfig

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        super().__init__(integration, None, None, transport)
        self.http = None if integration.endpoint.lower().startswith("tcp://") else \
            Http(integration, transport, headers={"User-Agent": "Proxer"})
        if self.http is not None:
            self.http.client.event_hooks["response"].append(_stay)

    def close(self) -> None:
        if self.http is not None:
            self.http.close()

    def test(self) -> str:
        return self._port() if self.http is None else self._page(self.http)

    def _port(self) -> str:
        u = urlsplit(self.integration.endpoint)
        assert u.hostname and u.port  # the model checks it
        where = origin(self.integration.endpoint)
        try:
            socket.create_connection((u.hostname, u.port), timeout=CONNECT_TIMEOUT).close()
        except TimeoutError as e:
            raise IntegrationError(f"{where} did not answer in time (timeout)", kind="timeout") from e
        except (OSError, UnicodeError) as e:  # UnicodeError: a host name no resolver takes
            raise connect_error(where, e) from e
        return f"port {u.port} is open"

    def _page(self, http: Http) -> str:
        want = self.config.status
        try:
            with http.client.stream("GET", self.integration.endpoint) as resp:
                code = resp.status_code
        except httpx.TimeoutException as e:
            raise IntegrationError(f"{http.origin} did not answer in time (timeout)", kind="timeout") from e
        except httpx.TransportError as e:
            raise connect_error(http.origin, e) from e
        if code == want or want is None and 200 <= code < 400:
            return f"answers with HTTP {code}"
        if code == 429:  # it answers, and wants to be asked less often: the monitor waits longer
            raise IntegrationError(f"{http.origin} limits requests right now (HTTP 429)", kind="rate", status=code)
        raise IntegrationError(f"{http.origin} answers with HTTP {code}, wanted is {want or '200 to 399'}", kind="http",
                               status=code)
