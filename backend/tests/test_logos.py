"""Logos for the tiles of the dashboard (logos.py): where they come from, and what is not taken."""
from __future__ import annotations

import json
import time

import httpx
import pytest
from test_api import env  # noqa: F401 - pytest fixture
from test_labmap import lab, team  # noqa: F401 - pytest fixtures

from proxer import models
from proxer.logos import HUES, Logos, hue_of, kind_of, page_icons, stands_out

BLACK, WHITE = '<svg><path fill="#000" d=""/></svg>', '<svg><path fill="#fff" d=""/></svg>'
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20
FILES = {"jellyfin": "<svg><path fill='#a4c'/></svg>", "github": BLACK, "github-light": WHITE, "pi-hole": WHITE,
         "home-assistant": WHITE, "docs": BLACK, "ink": BLACK}


class Net:
    """The collection and a few services; ``asked`` = every address that was asked for."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.up = True
        self.pages: dict[str, httpx.Response] = {}

    def __call__(self, r: httpx.Request) -> httpx.Response:
        url = str(r.url)
        self.asked.append(url)
        if r.url.host == "cdn.jsdelivr.net":
            if not self.up:
                raise httpx.ConnectError("away", request=r)
            name = r.url.path.rpartition("/")[2]
            if name == "tree.json":
                return httpx.Response(200, json={"svg": [f"{k}.svg" for k in FILES], "png": ["plain.png", "../x.png"]})
            if name == "metadata.json":
                return httpx.Response(200, json={"home-assistant": {"aliases": ["HASS", "Pi Hole"]}, "x": {}})
            key = name.rpartition(".")[0]
            return httpx.Response(200, text=FILES[key]) if key in FILES else httpx.Response(404)
        return self.pages.get(url) or httpx.Response(404)


@pytest.fixture
def net():
    return Net()


@pytest.fixture
def logos(net, tmp_path):
    return Logos(tmp_path / "logos", httpx.MockTransport(net))


def settle(logos, *args):
    """The answer once everything it asked for was fetched."""
    for _ in range(4):
        got = logos.of(*args)
        logos.work()
    return got


def test_a_known_product_has_its_logo(logos, net):
    assert logos.of("", ["pihole"], ["DNS"], "") is None and net.asked == []  # no page waits for the internet
    assert settle(logos, "", ["pihole"], ["DNS"], "https://10.0.0.1") == {
        "light": "pi-hole", "dark": "pi-hole", "hue": "", "plate": ["light"]}
    assert all("jsdelivr" in u for u in net.asked)
    n = len(net.asked)
    assert settle(logos, "", ["pihole"], ["DNS"], "") and len(net.asked) == n  # kept


def test_the_variant_that_can_be_seen(logos):
    assert settle(logos, "", [], ["GitHub"], "") == {"light": "github", "dark": "github-light", "hue": "", "plate": []}
    assert settle(logos, "", [], ["Ink"], "")["plate"] == ["dark"]
    assert settle(logos, "", [], ["HASS"], "")["dark"] == "home-assistant"  # another name of it


def test_a_name_that_says_little_asks_the_page_first(logos, net):
    net.pages["http://docs.lab/"] = httpx.Response(200, text='<link rel="icon" href="/i.png" sizes="32x32">')
    net.pages["http://docs.lab/i.png"] = httpx.Response(200, content=PNG)
    got = settle(logos, "", [], ["Docs"], "http://docs.lab/")
    assert got["light"].startswith("site-") and logos.file(got["light"]).suffix == ".png"
    assert settle(logos, "", [], ["Docs"], "http://other.lab/")["light"] == "docs"  # its page has none


def test_only_the_host_of_the_service_is_asked(logos, net):
    net.pages["http://a.lab/"] = httpx.Response(200, text='<link rel="icon" href="http://169.254.169.254/x.png">'
                                                          '<link rel="icon" href="file:///etc/passwd">')
    net.pages["http://a.lab/favicon.ico"] = httpx.Response(200, text="<html>not an image</html>")
    assert settle(logos, "", [], ["Aaa"], "http://a.lab/") is None
    assert {httpx.URL(u).host for u in net.asked} == {"cdn.jsdelivr.net", "a.lab"}
    n = len(net.asked)
    assert settle(logos, "", [], ["Aaa"], "http://a.lab/") is None and len(net.asked) == n  # not again and again


def test_without_the_internet_nothing_is_asked_twice(logos, net):
    net.up = False
    assert settle(logos, "", ["pihole"], [], "http://a.lab/") is None
    assert len(net.asked) == 1 and logos.search("pi") == []


def test_the_picker(logos, net):
    logos.names()
    logos.work()
    assert logos.search("git") == ["github"] and logos.search("hass") == ["home-assistant"]
    logos.fetch("jellyfin")
    logos.fetch("../../etc/passwd")
    assert logos.file("jellyfin") and logos.file("../index") is None and logos.file("nothing") is None
    assert "x" not in json.loads((logos.path / "index.json").read_text())["files"]


def test_the_picker_tries_again_after_a_failure(logos, net, monkeypatch):
    logos.names()
    logos.work()
    net.up = False
    logos.fetch("jellyfin")
    n = len(net.asked)
    net.up = True
    logos.fetch("jellyfin")
    assert logos.file("jellyfin") is None and len(net.asked) == n  # not at once
    now = time.time()
    monkeypatch.setattr("proxer.logos.time.time", lambda: now + 61)
    logos.fetch("jellyfin")
    assert logos.file("jellyfin")


def test_what_is_an_image():
    assert [kind_of(x) for x in (PNG, b"GIF89a..", b"\xff\xd8\xff\xe0", b"RIFF1234WEBP", b"\x00\x00\x01\x00",
                                 b" <?xml version='1.0'?><svg/>")] == ["png", "gif", "jpg", "webp", "ico", "svg"]
    assert kind_of(b"<html><svg/></html>") is None and kind_of(b"") is None
    assert page_icons('<link rel=icon href=a.ico><link rel="apple-touch-icon" href=b><link rel=icon href=c.svg>'
                      '<link rel=stylesheet href=d>') == ["c.svg", "b", "a.ico"]
    assert stands_out('<svg><path d="M0"/></svg>', dark=True) == 0 and stands_out("<svg/>", dark=True) == 1


def test_a_picture_runs_nothing_and_needs_a_login(lab, net):  # noqa: F811
    lab.main.logos.transport = httpx.MockTransport(net)
    lab.get("/api/dashboard")
    lab.main.logos.work()
    assert lab.get("/api/dashboard/logos", params={"q": "jelly"}).json() == {"ready": True, "names": ["jellyfin"]}
    r = lab.get("/api/dashboard/logos/jellyfin")
    assert r.status_code == 200 and r.headers["content-type"] == "image/svg+xml"
    assert "sandbox" in r.headers["content-security-policy"] and "default-src 'none'" in \
        r.headers["content-security-policy"]
    assert lab.get("/api/dashboard/logos/nothing").status_code == 404
    lab.put("/api/dashboard", json={"logos": False})
    assert lab.get("/api/dashboard/logos/pi-hole").status_code in (200, 404)
    assert all(t["logo"] is None for t in lab.get("/api/dashboard").json()["tiles"])


def test_a_tile_takes_the_colour_of_its_logo():
    assert {*HUES} == {*models.TILE_COLORS} - {"gray"}
    assert hue_of('<path fill="#e57000"/><path fill="#fff"/><path fill="#000"/>') == "amber"
    assert hue_of('<path fill="#38f"/><path style="fill:#1b50c8"/><path fill="#d0312d"/>') == "blue"
    assert hue_of(BLACK) == hue_of('<path fill="#888"/>') == ""
