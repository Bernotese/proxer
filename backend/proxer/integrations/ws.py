"""A WebSocket to an application, for providers whose API is JSON messages with an ``id`` (TrueNAS, Home Assistant).

The rules of http.py hold here too: the connection's TLS options, no redirects, readable errors without credentials.
"""
from __future__ import annotations

import asyncio
import json
import logging
import socket
import ssl
import time
from collections.abc import Callable, Coroutine
from typing import Any
from urllib.parse import SplitResult, urlsplit

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus, WebSocketException

from ..models import Integration
from . import IntegrationError
from .http import MAX_DETAIL, connect_error, origin, tls_verify

log = logging.getLogger(__name__)
CONNECT_TIMEOUT = 10.0
MAX_MESSAGE = 32 * 1024 * 1024


class Socket:
    """One connection: connects on creation. For one thread at a time, and not from inside a running event loop.
    ``api`` names the API in an error message, ``missing`` says what an HTTP status instead of a WebSocket means."""

    def __init__(self, integration: Integration, path: str, *, api: str, missing: Callable[[int], str],
                 redact: list[str | None]):
        self.origin = origin(integration.endpoint)
        self.redact = [s for s in redact if s and len(s) >= 4]
        u = urlsplit(self.origin)
        ctx: ssl.SSLContext | None = None
        if u.scheme == "https":
            verify = tls_verify(integration)
            ctx = verify if isinstance(verify, ssl.SSLContext) else ssl.create_default_context()
            if verify is False:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
        # The asyncio client on a loop of its own, never the library's threaded one: that one reads and writes
        # the same TLS socket from two threads, and a server's TLS 1.3 session ticket can then block both.
        self._loop = asyncio.new_event_loop()
        try:
            self._ws = self._run(self._connect(u, path, ctx), CONNECT_TIMEOUT)
        except InvalidStatus as e:
            code = e.response.status_code
            raise IntegrationError(f"{self.origin} {missing(code)}", kind="not_found", status=code) from e
        except TimeoutError as e:
            raise IntegrationError(f"{self.origin} did not answer in time (timeout)", kind="timeout") from e
        except (OSError, WebSocketException) as e:
            if isinstance(e, InvalidHandshake) and not isinstance(e.__cause__, OSError):
                raise IntegrationError(f"{self.origin} does not speak {api} (no WebSocket)", kind="api") from e
            raise connect_error(self.origin, e) from e
        except ValueError as e:
            raise IntegrationError(f"{self.origin} answers with a redirect, which Proxer does not follow: enter the "
                                   "address it leads to as the endpoint", kind="redirect") from e
        finally:
            if not hasattr(self, "_ws"):
                self._loop.close()

    async def _connect(self, u: SplitResult, path: str, ctx: ssl.SSLContext | None) -> ClientConnection:
        # An own socket: the library then refuses to follow a redirect (ValueError)
        port = u.port or (443 if ctx else 80)
        sock = await asyncio.to_thread(socket.create_connection, (u.hostname or "", port), CONNECT_TIMEOUT)
        sock.setblocking(False)
        tls: dict[str, Any] = {"ssl": ctx, "server_hostname": u.hostname} if ctx else {}
        try:
            return await connect(f"{'wss' if ctx else 'ws'}://{self.origin.split('://', 1)[1]}{path}", sock=sock,
                                 open_timeout=CONNECT_TIMEOUT, close_timeout=2, max_size=MAX_MESSAGE, proxy=None,
                                 ping_interval=None, **tls).__aenter__()
        except BaseException:
            sock.close()
            raise

    def _run(self, what: Coroutine[Any, Any, Any], timeout: float) -> Any:
        return self._loop.run_until_complete(asyncio.wait_for(what, timeout))

    def close(self) -> None:
        if self._loop.is_closed():
            return
        try:
            self._run(self._ws.close(), 5)
        except (OSError, TimeoutError, WebSocketException) as e:
            log.debug("%s: close failed: %s", self.origin, type(e).__name__)
        finally:
            self._loop.run_until_complete(self._loop.shutdown_default_executor())
            self._loop.close()

    def clean(self, text: str) -> str:
        text = " ".join(str(text).split())
        for s in self.redact:
            text = text.replace(s, "***")
        return text[:MAX_DETAIL]

    def exchange(self, message: dict[str, Any] | None, answers: Callable[[dict[str, Any]], bool], what: str,
                 timeout: float) -> dict[str, Any]:
        """Send ``message`` (None: only listen) and return the first message that ``answers`` it. Anything else is a
        notification, or the late answer of a call that timed out."""
        end = time.monotonic() + timeout
        try:
            if message is not None:
                self._run(self._ws.send(json.dumps(message)), timeout)
            while True:
                msg = json.loads(self._run(self._ws.recv(), max(0.0, end - time.monotonic())))
                if isinstance(msg, dict) and answers(msg):
                    return msg
        except TimeoutError as e:
            raise IntegrationError(f"{what}: {self.origin} did not answer in time (timeout)", kind="timeout") from e
        except ConnectionClosed as e:
            raise IntegrationError(f"{what}: {self.origin} closed the connection", kind="connect") from e
        except ValueError as e:
            raise IntegrationError(f"{what}: {self.origin} answered with something that is not JSON",
                                   kind="api") from e
        except OSError as e:
            raise connect_error(self.origin, e) from e
