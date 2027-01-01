"""Logos for the tiles of the dashboard, found by themselves.

Proxer carries no logos of the services: it fetches the ones a dashboard needs, once, and keeps them in
``.proxer/logos/`` (outside of git). Two places are asked, by a thread, so that no page waits for them:

* the collection Dashboard Icons (github.com/homarr-labs/dashboard-icons, over jsDelivr), by the name of the product.
  Its list is loaded first and searched here, so only names that are in it are asked for;
* the service's own page: the icon it gives a browser. Only the host of the tile's address is asked, and the one it
  sends a browser on to.

``logos: false`` in dashboard.yaml switches both off. What comes back is an image by its first bytes or it is thrown
away, and it is served with a policy that runs nothing (``HEADERS``), because an SVG can hold a script.
"""
from __future__ import annotations

import base64
import binascii
import colorsys
import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

log = logging.getLogger(__name__)

SOURCE = "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons"
MAX_LOGO, MAX_PAGE, MAX_INDEX = 512 * 1024, 512 * 1024, 4 * 2**20
KEEP = 30 * 86400.0  # a logo is fetched again after this, and the list too
RETRY, RETRY_INDEX = 86400.0, 3600.0  # after nothing was found, and after the list could not be loaded
RETRY_PICKER = 60.0  # when somebody is looking at it
TYPES = {"svg": "image/svg+xml", "png": "image/png", "webp": "image/webp", "ico": "image/x-icon", "gif": "image/gif",
         "jpg": "image/jpeg"}
HEADERS = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox",
           "X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=86400"}
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,80}\Z")

# What a connection leads to, when the product has another name in the collection.
PRODUCTS = {"pihole": "pi-hole", "adguard": "adguard-home", "npm": "nginx-proxy-manager",
            "pbs": "proxmox-backup-server", "homeassistant": "home-assistant", "monitoring": "grafana"}
# Names that say what something is for and not which product it is: then its own page knows better.
GENERIC = {"admin", "ai", "api", "app", "apps", "auth", "backup", "blog", "books", "chat", "cloud", "code", "dashboard",
           "db", "demo", "dev", "dns", "docs", "documents", "files", "git", "home", "intern", "intranet", "lab",
           "login", "mail", "media", "monitoring", "movies", "music", "nas", "notes", "photos", "pictures", "portal",
           "proxy", "router", "server", "shop", "status", "storage", "test", "tv", "video", "vpn", "web", "wiki", "www"}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def kind_of(data: bytes) -> str | None:
    """The kind of image by its content; None when it is none a browser draws in an ``<img>``."""
    head = data[:16]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith(b"\x00\x00\x01\x00"):
        return "ico"
    text = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return "svg" if text.startswith((b"<svg", b"<?xml", b"<!--", b"<!doctype svg")) and b"<svg" in data[:8192] else None


# --- does it stand out? -----------------------------------------------------------------------------------
_COLOR = re.compile(r"#([0-9a-f]{6}|[0-9a-f]{3})\b|\b(black|white)\b", re.I)
_SHAPE = re.compile(r"<(?:path|rect|circle|ellipse|polygon)\b[^>]*>", re.I)


def _luminance(color: str) -> float:
    color = {"black": "000000", "white": "ffffff"}.get(color.lower(), color)
    if len(color) == 3:
        color = "".join(c * 2 for c in color)
    parts = [int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    r, g, b = (c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in parts)
    return .2126 * r + .7152 * g + .0722 * b


def stands_out(svg: str, dark: bool) -> float:
    """How much of a drawing can be seen on a dark or a light ground, as far as its colours say: 0 to 1."""
    seen = [_luminance(a or b) for a, b in _COLOR.findall(svg)]
    # a shape that says nothing about its colour is black
    if not re.search(r"fill\s*[:=]", re.sub(r"<(?:path|rect|circle|ellipse|polygon)\b[^>]*>", "", svg, flags=re.I)):
        seen += [0.0 for s in _SHAPE.findall(svg) if not re.search(r"fill\s*[:=]|class|stroke\s*[:=]", s, re.I)]
    if not seen:
        return 1.0
    ground = _luminance("182228" if dark else "ffffff")
    return sum(1 for c in seen if (max(c, ground) + .05) / (min(c, ground) + .05) >= 2) / len(seen)


# The colours a tile can have (models.TILE_COLORS), by their angle on the colour wheel.
HUES = {"red": 2, "coral": 17, "amber": 38, "green": 140, "teal": 182, "blue": 217, "purple": 265, "pink": 325}


def hue_of(svg: str) -> str:
    """The colour of a tile that goes with a drawing: the one most of its strong colours are near. Empty: none."""
    count: dict[str, float] = {}
    for a, _ in _COLOR.findall(svg):
        if a:
            a = a if len(a) == 6 else "".join(c * 2 for c in a)
            h, s, v = colorsys.rgb_to_hsv(*(int(a[i:i + 2], 16) / 255 for i in (0, 2, 4)))
            if s >= .3 and v >= .2:
                near = min(HUES, key=lambda k: abs((h * 360 - HUES[k] + 180) % 360 - 180))
                count[near] = count.get(near, 0) + s * v
    return max(count, key=lambda k: count[k]) if count else ""


# --- the icon of a page -----------------------------------------------------------------------------------
class _Icons(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[int, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        rel = a.get("rel", "").lower().split()
        if tag != "link" or not a.get("href") or not {"icon", "apple-touch-icon"} & {*rel}:
            return
        size = max((int(n) for n in re.findall(r"(\d+)x", a.get("sizes", "").lower())), default=0)
        if "svg" in a.get("type", "") or a["href"].split("?")[0].endswith(".svg"):
            size = 1000
        self.found.append((size or (180 if "apple-touch-icon" in rel else 32), a["href"]))


def page_icons(html: str) -> list[str]:
    """The addresses of the icons a page names, the largest first."""
    p = _Icons()
    try:
        p.feed(html)
    except (AssertionError, ValueError):
        log.debug("a page that cannot be read as HTML")
    return [href for _, href in sorted(p.found, key=lambda x: -x[0])]


class Logos:
    """``wanted()``: the tiles that want a logo, for the thread. ``transport``: for tests."""

    def __init__(self, path: Path, transport: httpx.BaseTransport | None = None):
        self.path, self.transport = path, transport
        self._lock = threading.Lock()
        self._missed: dict[str, float] = {}  # what was asked for in vain, and when
        self._queue: dict[str, Callable[[], None]] = {}
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._names: tuple[float, dict[str, list[str]], dict[str, str]] | None = None
        self._looks: dict[tuple[str, float], tuple[float, float, str]] = {}

    # --- the thread ---------------------------------------------------------------------------------------
    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="proxer-logos")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait()
            self._wake.clear()
            self.work()

    def work(self) -> None:
        """Fetch what was asked for since the last time."""
        while not self._stop.is_set():
            with self._lock:
                if not self._queue:
                    return
                key = next(iter(self._queue))
                do = self._queue[key]
            try:
                do()
            except Exception as e:  # the next one may work
                log.warning("a logo could not be fetched: %s", type(e).__name__, exc_info=True)
            finally:
                with self._lock:
                    self._queue.pop(key, None)

    def _want(self, key: str, do: Callable[[], None], retry: float = RETRY) -> None:
        with self._lock:
            if key in self._queue or time.time() - self._missed.get(key, 0) < retry:
                return
            self._queue[key] = do
        self._wake.set()

    # --- what is there ------------------------------------------------------------------------------------
    def file(self, key: str) -> Path | None:
        if not KEY_RE.match(key):
            return None
        return next((p for e in TYPES if (p := self.path / f"{key}.{e}").is_file()), None)

    def _have(self, key: str, fetch: Callable[[], None]) -> bool:
        """Whether the logo is there; when it is not, or old, it is asked for."""
        there = self.file(key)
        if there is None or time.time() - there.stat().st_mtime > KEEP:
            self._want(key, fetch)
        return there is not None

    def _visible(self, key: str) -> tuple[float, float, str]:
        """(on light, on dark, colour) of a logo that is there."""
        p = self.file(key)
        if p is None or p.suffix != ".svg":
            return 1.0, 1.0, ""
        mark = (key, p.stat().st_mtime)
        if mark not in self._looks:
            text = p.read_text(errors="replace")
            self._looks[mark] = stands_out(text, False), stands_out(text, True), hue_of(text)
        return self._looks[mark]

    # --- the collection -----------------------------------------------------------------------------------
    def names(self) -> tuple[dict[str, list[str]], dict[str, str]]:
        """({name: the kinds of file there are}, {another name: name}); empty until the list was loaded."""
        p = self.path / "index.json"
        at = p.stat().st_mtime if p.exists() else 0.0
        if not at or time.time() - at > KEEP:
            self._want("index", self._load_index, RETRY_INDEX)
        if not at:
            return {}, {}
        if self._names is None or self._names[0] != at:
            try:
                data = json.loads(p.read_text())
                files, also = dict(data["files"]), dict(data["also"])
            except (OSError, ValueError, KeyError, TypeError) as e:
                log.warning("the list of logos does not load, it is fetched again: %s", type(e).__name__)
                p.unlink(missing_ok=True)
                return {}, {}
            self._names = at, files, also
        return self._names[1], self._names[2]

    def _load_index(self) -> None:
        try:
            tree = json.loads(self._get(f"{SOURCE}/tree.json", MAX_INDEX)[0])
            meta = json.loads(self._get(f"{SOURCE}/metadata.json", MAX_INDEX)[0])
            files: dict[str, list[str]] = {}
            for kind in ("svg", "webp", "png"):
                for name in tree.get(kind) or []:
                    key = str(name).rpartition(".")[0]
                    if KEY_RE.match(key):
                        files.setdefault(key, []).append(kind)
            also: dict[str, str] = {}
            for name, m in meta.items():
                for a in (m.get("aliases") or []) if name in files else []:
                    if (key := slug(str(a))) and key not in files:
                        also.setdefault(key, name)
            if not files:
                raise ValueError("no names")
        except (httpx.HTTPError, ValueError, AttributeError, TypeError) as e:
            log.info("the list of logos could not be loaded: %s", type(e).__name__)
            self._missed["index"] = time.time()
            return
        self._write("index.json", json.dumps({"files": files, "also": also}).encode())

    def search(self, q: str, limit: int = 60) -> list[str]:
        """Names of the collection for a picker: those that begin with ``q`` first. Variants for one ground are left
        out: which one fits is found out here."""
        files, also = self.names()
        q = slug(q)
        base = [n for n in files if not (n.endswith(("-light", "-dark")) and n.rpartition("-")[0] in files)]
        hits = [n for n in base if q in n] + [n for a, n in also.items() if q and q in a]
        return list(dict.fromkeys(sorted(hits, key=lambda n: (n != q, not n.startswith(q), len(n), n))))[:limit]

    def fetch(self, name: str) -> None:
        """Get one of the collection now, for a picker. Nothing else is asked for."""
        if time.time() - self._missed.get(name, 0) < RETRY_PICKER or self.file(name) is not None:
            return
        if kinds := self.names()[0].get(name):
            self._save(name, [f"{SOURCE}/{kind}/{name}.{kind}" for kind in kinds])

    def _from_collection(self, name: str) -> dict[str, Any] | None:
        """The logo ``name`` for each ground, once it is there. ``name`` is in the list."""
        files, _ = self.names()
        keys = [k for k in (name, f"{name}-light", f"{name}-dark") if k in files]

        def fetch(key: str) -> Callable[[], None]:
            return lambda: self._save(key, [f"{SOURCE}/{kind}/{key}.{kind}" for kind in files[key]])

        # every variant is asked for, not only the first that is missing
        there = [k for k in keys if self._have(k, fetch(k))]
        if not there:
            return None
        looks = {k: self._visible(k) for k in there}
        light = max(there, key=lambda k: looks[k][0])
        dark = max(there, key=lambda k: looks[k][1])
        return self._found(light, dark, looks[light][0] < .5, looks[dark][1] < .5,
                           looks[light][2] or looks[dark][2])

    @staticmethod
    def _found(light: str, dark: str, light_plate: bool = False, dark_plate: bool = False,
               hue: str = "") -> dict[str, Any]:
        return {"light": light, "dark": dark, "hue": hue,
                "plate": [g for g, p in (("light", light_plate), ("dark", dark_plate)) if p]}

    # --- one tile ------------------------------------------------------------------------------------------
    def of(self, chosen: str, products: list[str], names: list[str], url: str) -> dict[str, Any] | None:
        """The logo of a tile, None while there is none: ``light`` and ``dark`` = which one for which ground, ``plate``
        = the grounds it cannot be seen on without one, ``hue`` = the colour of a tile that goes with it. ``chosen``:
        the name somebody picked. ``products``: what Proxer knows it is; ``names``: what it is called, a guess."""
        files, also = self.names()

        def known(name: str) -> str | None:
            key = PRODUCTS.get(slug(name), slug(name))
            return key if key in files else also.get(key)

        if chosen:
            return self._from_collection(chosen) if chosen in files else None
        for p in products:
            if hit := known(p):
                return self._from_collection(hit)
        if not files:
            return None  # the list comes first: else every page would be asked before it is known what is needless
        sure = [n for n in names if slug(n) not in GENERIC]
        for n in sure:
            if hit := known(n):
                return self._from_collection(hit)
        if url:
            u = urlsplit(url)
            key = "site-" + hashlib.sha256(f"{u.scheme}://{u.netloc}".encode()).hexdigest()[:16]
            if self._have(key, lambda: self._save_page(key, url)):
                return self._found(key, key, hue=self._visible(key)[2])
            if key not in self._missed:
                return None
        for n in names:
            if hit := known(n):
                return self._from_collection(hit)
        return None

    # --- fetching ------------------------------------------------------------------------------------------
    def _get(self, url: str, most: int, verify: bool = True) -> tuple[bytes, str]:
        """(content, final address)"""
        with httpx.Client(timeout=8, verify=verify, follow_redirects=True, max_redirects=4, transport=self.transport,
                          headers={"User-Agent": "Mozilla/5.0 (compatible; dashboard)"}, trust_env=verify) as c, \
                c.stream("GET", url) as r:
            r.raise_for_status()
            out = b""
            for part in r.iter_bytes():
                out += part
                if len(out) > most:
                    raise ValueError("too large")
            return out, str(r.url)

    def _write(self, name: str, data: bytes) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        tmp = self.path / f"{name}.new"
        tmp.write_bytes(data)
        tmp.replace(self.path / name)

    def _keep(self, key: str, data: bytes) -> bool:
        kind = kind_of(data)
        if kind is None:
            return False
        old = self.file(key)
        self._write(f"{key}.{kind}", data)
        if old and old.suffix != f".{kind}":
            old.unlink(missing_ok=True)
        self._missed.pop(key, None)
        return True

    def _save(self, key: str, urls: list[str], verify: bool = True) -> bool:
        for url in urls:
            try:
                if self._keep(key, self._get(url, MAX_LOGO, verify)[0]):
                    return True
            except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
                log.debug("no logo at %s: %s", urlsplit(url).hostname, type(e).__name__)
        self._missed[key] = time.time()
        return False

    def _save_page(self, key: str, url: str) -> None:
        """The icon of a web page. Nothing is sent but the request, and a homelab signs its certificates itself: they
        are not checked here."""
        hrefs, base = [], url
        try:
            page, base = self._get(url, MAX_PAGE, verify=False)
            hrefs = page_icons(page.decode(errors="replace"))
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
            log.debug("the page of a service gives no icon: %s", type(e).__name__)
        urls = []
        for href in hrefs[:6]:
            if href.startswith("data:image/"):
                head, _, body = href.partition(",")
                try:
                    if head.endswith(";base64") and self._keep(key, base64.b64decode(body)[:MAX_LOGO]):
                        return
                except (binascii.Error, ValueError):
                    log.debug("an icon inside a page that cannot be read")
                continue
            urls.append(urljoin(base, href))
        urls.append(urljoin(base, "/favicon.ico"))
        hosts = {urlsplit(url).hostname, urlsplit(base).hostname}  # its own host, and where it sends a browser
        self._save(key, [u for u in urls if urlsplit(u).scheme in ("http", "https") and urlsplit(u).hostname in hosts],
                   verify=False)
