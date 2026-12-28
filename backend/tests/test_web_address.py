"""The connection type "web": a web address or a TCP port that is only watched (integrations/web.py)."""
from __future__ import annotations

import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError
from test_api import env  # noqa: F401 - pytest fixture

from proxer import claims, integrations
from proxer.connectionchecks import ConnectionMonitor
from proxer.integrations import IntegrationError, check_integration, instantiate
from proxer.models import Integration


def web(endpoint: str, **config) -> Integration:
    return Integration(id="photos", type="web", endpoint=endpoint, config=config)


def ask(endpoint: str, answer: httpx.Response | Exception, **config) -> str:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and "authorization" not in request.headers
        if isinstance(answer, Exception):
            raise answer
        return answer

    with instantiate(web(endpoint, **config), None, transport=httpx.MockTransport(handler)) as p:
        return p.test()


def test_the_status_of_a_web_address_counts():
    assert ask("https://photos.lab.example/health", httpx.Response(200)) == "answers with HTTP 200"
    # a redirect is an answer, and it is not followed
    assert "302" in ask("http://photos.lab.example", httpx.Response(302, headers={"location": "http://other.example"}))
    assert "302" in ask("http://photos.lab.example", httpx.Response(302, headers={"location": "http://other:bad/"}))
    assert "401" in ask("http://photos.lab.example", httpx.Response(401), status=401)
    # a page behind a login is no refused login: that would be asked again only once an hour
    for status, config in ((401, {}), (502, {}), (200, {"status": 204})):
        with pytest.raises(IntegrationError, match=f"HTTP {status}, wanted is") as e:
            ask("http://photos.lab.example", httpx.Response(status), **config)
        assert e.value.kind == "http"
    with pytest.raises(IntegrationError, match="refused the connection") as e:
        ask("http://photos.lab.example", httpx.ConnectError("[Errno 111] Connection refused"))
    assert e.value.kind == "connect"


def test_a_path_is_asked_as_it_is_written():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200 if request.url.path == "/health/" else 404)

    with instantiate(web("http://photos.lab.example/health/"), None, transport=httpx.MockTransport(handler)) as p:
        assert p.test() == "answers with HTTP 200"
    assert web("http://photos.lab.example/").endpoint == "http://photos.lab.example"
    dns = Integration(id="x", type="adguard", endpoint="http://dns.lab.example/base/")
    assert dns.endpoint == "http://dns.lab.example/base"  # the base of an API


def test_asked_too_often_is_an_answer(env, monkeypatch):  # noqa: F811
    c = env
    codes = [200, 429]
    monkeypatch.setattr(integrations, "TEST_TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(codes.pop(0))))
    body = {"id": "app", "name": "App", "type": "web", "endpoint": "http://app.lab.example"}
    assert c.put("/api/integrations/app", json=body).status_code == 200
    m, now = ConnectionMonitor(c.main.store, c.main.engine, SimpleNamespace(all=lambda: [])), time.time()
    assert m.run_due(now) == ["app"] == m.run_due(now + 300)
    health = c.get("/api/integrations").json()["integrations"][0]["health"]
    assert health["state"] == "ok" and health["next"] >= now + 300 + 900


def test_a_long_page_is_not_read():
    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"x")  # and then nothing, without closing
            done.wait(20)

        def log_message(self, *a):
            pass

    done, server = threading.Event(), HTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with instantiate(web(f"http://127.0.0.1:{server.server_port}"), None) as p:
            assert p.test() == "answers with HTTP 200"
    finally:
        done.set()
        server.shutdown()
        server.server_close()


def test_a_port_only_has_to_take_the_connection():
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
        with instantiate(web(f"tcp://127.0.0.1:{port}"), None) as p:
            assert p.test() == f"port {port} is open"
    with instantiate(web(f"tcp://127.0.0.1:{port}"), None) as p, \
            pytest.raises(IntegrationError, match=f"tcp://127.0.0.1:{port} refused the connection") as e:
        p.test()
    assert e.value.kind == "connect"


@pytest.mark.parametrize("bad", ["tcp://nas", "tcp://nas:2049/x", "tcp://user@nas:2049", "tcp://nas:99999", "udp://nas:53",
                                 "tcp://nas:0", "file:///etc/passwd"])
def test_addresses_that_are_none(bad):
    with pytest.raises(ValidationError):
        web(bad)


def test_what_the_type_refuses():
    check_integration(web("tcp://nas:2049"))
    with pytest.raises(IntegrationError, match="needs an http:// or https:// address"):
        check_integration(Integration(id="x", type="pihole", endpoint="tcp://pi:80", config={"zone": "lab.example"}))
    with pytest.raises(IntegrationError, match="takes none"):
        check_integration(web("http://a.example").model_copy(update={
            "credentials": Integration.model_fields["credentials"].default_factory().model_copy(
                update={"secret": "x"})}))
    with pytest.raises(IntegrationError, match="status"):
        check_integration(web("http://a.example", status=42))


def test_it_is_watched_and_never_compared(env):  # noqa: F811
    c = env
    with socket.create_server(("127.0.0.1", 0)) as s:
        body = {"id": "nfs", "name": "NFS", "type": "web", "endpoint": f"tcp://127.0.0.1:{s.getsockname()[1]}"}
        assert c.put("/api/integrations/nfs", json=body).status_code == 200
        told: list[dict] = []
        monitor = ConnectionMonitor(c.main.store, c.main.engine, SimpleNamespace(all=lambda: []))
        monitor.on_changes = told.extend
        assert monitor.run_due() == ["nfs"]
    row = c.get("/api/integrations?uses=true").json()["integrations"][0]
    assert (row["capabilities"], row["health"]["state"], row["dns_checked"]) == (["watch"], "ok", None)
    assert row["uses"]["machines"] == []
    # nothing in Proxer relies on a machine that is only watched
    assert claims._relied_on(c.main.store, c.main.store.list_machines()) == set()
    now = row["health"]["checked"]
    monitor.run_due(now + 300)
    monitor.run_due(now + 360)
    assert [(t["what"], t["page"]) for t in told] == [("down", "integrations/nfs")]
