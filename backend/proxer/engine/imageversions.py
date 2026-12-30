"""Newer versions of container images with a fixed tag, and writing one into the workspace.

``immich-server:v4.0.1`` never changes, so comparing its digest finds nothing. Here the registry is asked for all tags
of the repository, and those that look like the one in use (same prefix, same number of parts, same suffix) and are
higher count as newer. Proxer asks the registry itself, without a login; a private repository stays without an answer.

A version is taken over where the workspace has the image: in the input of a module (a compose file, its .env, or an
input that is the image itself), or, for an app, as an entry of ``images`` in its file.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any, NamedTuple
from urllib.parse import urljoin, urlsplit

import httpx

log = logging.getLogger(__name__)

DOCKER_HUB = "registry-1.docker.io"
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}\Z")
VERSION = re.compile(r"^(v?)(\d+(?:\.\d+)*)(.*)$")
NUMBER = re.compile(r"\d+")
MAX_PAGES = 60
MAX_BYTES = 8 * 2**20  # one page
CACHE_FOR = 6 * 3600
LOOK_FOR = 60  # seconds for all of one repository's answers
CALVER = 1900  # a tag like 20260101 is no higher version of 3
DATABASES = re.compile(r"postgres|pgvector|postgis|timescale|mariadb|mysql|mongo|percona")
PG = re.compile(r"\bpg(\d+)")


class RegistryError(Exception):
    """Why the tags could not be read, in words for a person."""


class Ref(NamedTuple):
    registry: str
    repo: str
    tag: str
    digest: str

    @property
    def name(self) -> str:
        """The image without its tag, the short way: immich-app/x of Docker Hub, ghcr.io/immich-app/x of others."""
        if self.registry != DOCKER_HUB:
            return f"{self.registry}/{self.repo}"
        return self.repo.removeprefix("library/")


def parse_ref(image: str) -> Ref | None:
    image, _, digest = image.strip().partition("@")
    head, _, rest = image.partition("/")
    if rest and ("." in head or ":" in head or head == "localhost"):
        registry, path = head, rest
    else:
        registry, path = DOCKER_HUB, image
    if registry in ("docker.io", "index.docker.io"):
        registry = DOCKER_HUB
    repo, _, tag = path.partition(":")
    if registry == DOCKER_HUB and repo and "/" not in repo:
        repo = f"library/{repo}"
    if not re.match(r"^[a-z0-9]+(?:[._/-]+[a-z0-9]+)*\Z", repo) or (tag and not TAG_RE.match(tag)) \
            or not re.match(r"^[A-Za-z0-9.-]+(:\d{1,5})?\Z", registry):
        return None
    return Ref(registry, repo, tag, digest)


# --- comparing tags ----------------------------------------------------------------------------------
def _version(tag: str) -> tuple[tuple[str, int, str], tuple[int, ...], tuple[int, ...]] | None:
    """(what has to be the same, the version, the numbers in the suffix), None for a tag without a version."""
    m = VERSION.match(tag)
    if not m:
        return None
    parts = tuple(int(x) for x in m[2].split("."))
    suffix = m[3]
    if suffix and suffix[0] not in "-_.+":  # 3a91bc: a commit, not a version
        return None
    return (m[1], len(parts), NUMBER.sub("#", suffix)), parts, tuple(int(x) for x in NUMBER.findall(suffix))


def is_newer(tag: str, than: str) -> bool:
    """A higher version of the same kind of tag: v4.0.2 of v4.0.1, 1.29-alpine of 1.27-alpine."""
    a, b = _version(tag), _version(than)
    if a is None or b is None or a[0] != b[0] or (a[1][0] >= CALVER > b[1][0]):
        return False
    return a[1:] > b[1:]


def newer(image: str, tags: Iterable[str]) -> list[dict[str, Any]]:
    """The versions to offer, [{tag, major}]: the newest with the same first number, and the newest of all when that is
    another one. A database keeps its first number, because its data does not move by itself."""
    ref = parse_ref(image)
    now = _version(ref.tag) if ref else None
    if ref is None or now is None or ref.digest:
        return []
    database = DATABASES.search(ref.repo.rsplit("/", 1)[-1])
    if database:  # pgvector:0.8.0-pg17 runs PostgreSQL 17
        tags = [t for t in tags if PG.findall(t) == PG.findall(ref.tag)]
    found = sorted(((v[1:], t) for t in set(tags) if is_newer(t, ref.tag) and (v := _version(t))), reverse=True)
    same = next((t for v, t in found if v[0][0] == now[1][0]), None)
    out = [{"tag": same, "major": False}] if same else []
    if found and found[0][1] != same and not database:
        out.append({"tag": found[0][1], "major": True})
    return out


def has_version(image: str) -> bool:
    ref = parse_ref(image)
    return bool(ref and not ref.digest and _version(ref.tag))


# --- the registry --------------------------------------------------------------------------------------
def _addresses(host: str, port: int) -> list[str]:
    try:
        return list(dict.fromkeys(str(i[4][0]) for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    except (OSError, UnicodeError):
        raise RegistryError("registry not found") from None


class _Call:
    """The requests for one repository, with one time limit for all of them."""

    def __init__(self, client: httpx.Client, registry: str, stop: Callable[[], bool]):
        self.client, self.registry, self.stop = client, registry, stop
        self.ends = time.monotonic() + LOOK_FOR

    def check(self) -> None:
        if self.stop():
            raise RegistryError("cancelled")
        if time.monotonic() > self.ends:
            raise RegistryError("registry did not answer in time")


class Registry:
    """Reads the tags of a repository (OCI distribution API), anonymously and over HTTPS only. The name of the registry
    comes from a machine, and where it sends Proxer from the registry: ``_where`` says which addresses may be asked.
    ``addresses``: looks up a host name; a transport of a test needs none."""

    def __init__(self, transport: httpx.BaseTransport | None = None,
                 addresses: Callable[[str, int], list[str]] | None = None):
        self.transport = transport
        self.addresses = addresses or (_addresses if transport is None else None)
        self._cache: dict[tuple[str, str], tuple[float, list[str]]] = {}
        self._locks: dict[tuple[str, str], threading.Lock] = {}

    def tags(self, ref: Ref, stop: Callable[[], bool] = lambda: False) -> list[str]:
        """Machines that are checked at once often run the same images: one asks, the others take its answer."""
        key = (ref.registry, ref.repo)
        with self._locks.setdefault(key, threading.Lock()):
            return self._tags(key, ref, stop)

    def _tags(self, key: tuple[str, str], ref: Ref, stop: Callable[[], bool]) -> list[str]:
        if (hit := self._cache.get(key)) and time.time() - hit[0] < CACHE_FOR:
            return hit[1]
        try:
            with httpx.Client(transport=self.transport, timeout=httpx.Timeout(20, connect=8), follow_redirects=False,
                              headers={"User-Agent": "proxer-image-versions"}) as c:
                tags = self._read(_Call(c, urlsplit(f"https://{ref.registry}").netloc, stop), ref)
        except httpx.TimeoutException:
            raise RegistryError("registry did not answer in time") from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
            raise RegistryError(f"registry not readable ({type(e).__name__})") from None
        self._cache[key] = (time.time(), tags)
        return tags

    def _where(self, url: str, call: _Call) -> tuple[str, dict[str, Any]]:
        """(the URL with the address to ask, what the request needs for it). The registry an image names may be in the
        private network; where it sends Proxer on another host has to be public. Never this container or a link-local
        address. The address looked at is the one that is asked."""
        u = httpx.URL(url)
        if self.addresses is None:
            return url, {}
        for a in (found := self.addresses(u.host, u.port or 443)):
            ip = ipaddress.ip_address(a.partition("%")[0])
            ip = getattr(ip, "ipv4_mapped", None) or ip
            if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or \
                    (not ip.is_global and u.netloc.decode() != call.registry):
                raise RegistryError("the registry leads to an address Proxer does not ask")
        if not found:
            raise RegistryError("registry not found")
        return str(u.copy_with(host=found[0])), {"headers": {"Host": u.netloc.decode()},
                                                 "extensions": {"sni_hostname": u.host}}

    def _get(self, call: _Call, url: str, token: str | None) -> tuple[int, httpx.Headers, bytes]:
        """One answer of limited size. Redirects are followed over HTTPS, and the token stays with its registry."""
        first = urlsplit(url).netloc
        for _ in range(4):
            if urlsplit(url).scheme != "https":
                raise RegistryError("registry without HTTPS")
            call.check()
            target, more = self._where(url, call)
            head = {"Authorization": f"Bearer {token}"} if token and urlsplit(url).netloc == first else {}
            with call.client.stream("GET", target, headers=head | more.get("headers", {}),
                                    extensions=more.get("extensions")) as r:
                if r.is_redirect and r.headers.get("location"):
                    url = urljoin(url, r.headers["location"])
                    continue
                body = b""
                for chunk in r.iter_bytes():
                    call.check()
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise RegistryError("the registry's answer is too large")
                return r.status_code, r.headers, body
        raise RegistryError("too many redirects")

    def _token(self, c: _Call, challenge: str, ref: Ref) -> str | None:
        kind, _, rest = challenge.partition(" ")
        fields = dict(re.findall(r'(\w+)="([^"]*)"', rest))
        if kind.lower() != "bearer" or not fields.get("realm"):
            return None
        params = {"scope": f"repository:{ref.repo}:pull"}
        if fields.get("service"):
            params["service"] = fields["service"]
        status, _, body = self._get(c, str(httpx.URL(fields["realm"], params=params)), None)
        data = _object(body) if status == 200 else {}
        return str(data.get("token") or data.get("access_token") or "") or None

    def _read(self, c: _Call, ref: Ref) -> list[str]:
        base = f"https://{ref.registry}"
        url = f"{base}/v2/{ref.repo}/tags/list?n=1000"
        token, tags = None, []
        for _ in range(MAX_PAGES):
            status, head, body = self._get(c, url, token)
            if status == 401 and token is None:
                token = self._token(c, head.get("www-authenticate", ""), ref)
                if token is None:
                    raise RegistryError("no access to the registry (private image?)")
                status, head, body = self._get(c, url, token)
            if status in (401, 403):
                raise RegistryError("no access to the registry (private image?)")
            if status == 404:
                raise RegistryError("the registry does not have this image")
            if status == 429:
                raise RegistryError("registry rate limit reached")
            if status != 200:
                raise RegistryError(f"the registry answered HTTP {status}")
            listed = _object(body).get("tags") or []
            if not isinstance(listed, list):
                raise RegistryError("the registry's list is not readable")
            tags += [t for t in listed if isinstance(t, str) and TAG_RE.match(t)]
            more = re.search(r'<([^>]+)>\s*;\s*rel="?next"?', head.get("link", ""))
            if not more:
                break
            url = urljoin(url, more[1])
            if urlsplit(url).netloc != ref.registry:
                raise RegistryError("the registry's list goes on somewhere else")
        else:
            log.warning("%s has more tags than Proxer reads; a newer version may be missed", ref.name)
        return tags


def _object(body: bytes) -> dict[str, Any]:
    data = json.loads(body)
    return data if isinstance(data, dict) else {}


def look(containers: list[Any], registry: Registry, stop: Callable[[], bool] = lambda: False) -> None:
    """Set ``newer`` (and ``version_note``: why there is no answer) on the containers whose tag is a version."""
    done: dict[str, tuple[list[dict[str, Any]], str]] = {}
    for c in containers:
        if stop():
            return
        if c.status == "local" or not has_version(c.image):
            continue
        if c.image not in done:
            ref = parse_ref(c.image)
            assert ref is not None
            try:
                done[c.image] = newer(c.image, registry.tags(ref, stop)), ""
            except RegistryError as e:
                done[c.image] = [], str(e)
        c.newer, c.version_note = done[c.image]


# --- writing a version -----------------------------------------------------------------------------------
IMAGE_LINE = re.compile(r"""^(?P<head>\s*(?:-\s+)?image:\s*)(?P<q>["']?)"""
                        r"""(?P<image>[^\s"'#]+)(?P=q)(?P<tail>\s*(?:\#.*)?)$""")
VAR = re.compile(r"\$\{(\w+)(?::?-([^}]*))?\}|\$(\w+)")


def _env(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        key, eq, value = line.partition("=")
        if eq and not key.lstrip().startswith("#"):
            out[key.strip().removeprefix("export ").strip()] = value.strip().strip("\"'")
    return out


def resolve(image: str, env: dict[str, str]) -> str:
    return VAR.sub(lambda m: env.get(m[1] or m[3]) or m[2] or "", image)


def resolve_in(image: str, inputs: dict[str, Any]) -> str:
    """The image of a compose file with the variables of its .env filled in; as it is while one has no value."""
    env = _env(inputs["env"]) if isinstance(inputs.get("env"), str) else {}
    return image if any(not env.get(m[1] or m[3]) and not m[2] for m in VAR.finditer(image)) else resolve(image, env)


def _same_tag(image: str, wanted: dict[str, tuple[str, str]]) -> str | None:
    """The new tag when this image (its variables filled in) is one that is to be raised."""
    ref = parse_ref(image)
    old_new = wanted.get(ref.name) if ref and not ref.digest else None
    return old_new[1] if ref and old_new and (ref.tag or "latest") == old_new[0] else None


def images_in(text: str, env: str = "") -> list[str]:
    """The images of a compose file, line by line, with the variables of its .env filled in."""
    known = _env(env)
    return [resolve(m["image"], known) for line in text.splitlines() if (m := IMAGE_LINE.match(line))]


def _raise_line(image: str, new: str, known: dict[str, str]) -> tuple[str, str, str]:
    """(the image with this tag, a variable of the .env to change instead, its value). A tag can be text, a variable,
    or both: v${VERSION}-alpine."""
    raw = image.rsplit("/", 1)[-1].partition(":")[2]
    if not raw:
        return image, "", ""
    front = image[:-len(raw)]
    found = list(VAR.finditer(raw))
    if len(found) == 1:
        m = found[0]
        before, after = raw[:m.start()], raw[m.end():]
        value = new[len(before):len(new) - len(after)]
        if value and before + value + after == new:
            name = m[1] or m[3]
            if known.get(name):
                return image, name, value
            if m[2]:
                return front + raw[:m.start(2)] + value + raw[m.end(2):], "", ""
    return front + new, "", ""


def rewrite(text: str, env: str, wanted: dict[str, tuple[str, str]]) -> tuple[str, str]:
    """(compose file, .env) with these images ({name: (old tag, new tag)}) raised. Only their tags change; comments
    and everything else stay. A tag that is a variable changes where its value is: in the .env, else its default. When
    something else uses the variable too, the image gets the tag itself."""
    known, lines = _env(env), text.splitlines(keepends=True)
    plan: dict[int, tuple[re.Match[str], str, tuple[str, str, str]]] = {}
    for n, line in enumerate(lines):
        m = IMAGE_LINE.match(line.rstrip("\r\n"))
        if m and (new := _same_tag(resolve(m["image"], known), wanted)):
            plan[n] = m, new, _raise_line(m["image"], new, known)

    def alone(name: str, value: str) -> bool:
        uses = re.compile(rf"\$\{{?{re.escape(name)}(?!\w)")
        return not uses.search(env) and all(
            n in plan and plan[n][2][1:] == (name, value) and len(uses.findall(line)) == 1
            for n, line in enumerate(lines) if uses.search(line) and not line.lstrip().startswith("#"))

    for n, (m, new, (image, name, value)) in plan.items():
        if name and alone(name, value):
            env = re.sub(rf"(?m)^(\s*(?:export\s+)?{re.escape(name)}\s*=\s*)([\"']?)[^\r\n\"']*\2[ \t]*$",
                         lambda x, value=value: f"{x[1]}{x[2]}{value}{x[2]}", env)
        elif name:
            image = image[:-len(image.rsplit("/", 1)[-1].partition(":")[2])] + new
        end = lines[n][len(lines[n].rstrip("\r\n")):]
        lines[n] = f"{m['head']}{m['q']}{image}{m['q']}{m['tail']}{end}"
    return "".join(lines), env


def raise_inputs(inputs: dict[str, Any], wanted: dict[str, tuple[str, str]]) -> tuple[dict[str, Any], list[dict]]:
    """A module's inputs with these images raised, and what changed: [{image, from, to}]. An input is a compose file
    (its .env in the input ``env``) or the image itself."""
    out, changes = dict(inputs), []
    env = inputs.get("env") if isinstance(inputs.get("env"), str) else ""
    for key, value in inputs.items():
        if key == "env" or not isinstance(value, str):
            continue
        if "\n" not in value and (new := _same_tag(value, wanted)):
            out[key] = value.rpartition(":")[0] + f":{new}"
            pairs = [(value, out[key])]
        elif "services:" in value:
            out[key], env_now = rewrite(value, env, wanted)
            if env_now != env:
                out["env"] = env_now
            pairs = list(zip(images_in(value, env), images_in(out[key], env_now), strict=True))
        else:
            continue
        for a, b in pairs:
            old, now = parse_ref(a), parse_ref(b)
            if a != b and old and now:
                changes.append({"image": old.name, "from": old.tag, "to": now.tag})
    return out, changes


def raise_tags(inputs: dict[str, Any], images: dict[str, str]) -> dict[str, Any]:
    """The inputs with the versions an app has of its own ({image: tag}), wherever that is newer than what is there:
    a set that has caught up wins."""
    if not images:
        return inputs
    env = inputs.get("env") if isinstance(inputs.get("env"), str) else ""
    wanted = {}
    for value in inputs.values():
        if not isinstance(value, str):
            continue
        for image in images_in(value, env) if "services:" in value else [value] if "\n" not in value else []:
            ref = parse_ref(image)
            if ref and not ref.digest and ref.name in images and is_newer(images[ref.name], ref.tag):
                wanted[ref.name] = (ref.tag, images[ref.name])
    return raise_inputs(inputs, wanted)[0] if wanted else inputs
