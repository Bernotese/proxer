"""Job steps for what no other action does: ``command`` (own commands on machines), ``http`` (call a URL) and
``wait`` (until a service answers). They exist in job definitions only, never as a run of their own.

- **Params** of the job never become code: a command gets them as environment variables, a URL gets them encoded and
  only behind its host, a JSON body gets them escaped.
- **Secrets** are references (``${secret:name}``) in ``env``, ``url``, ``headers`` and ``body``. Each use needs an
  approval for this step (grants.py), which ends when the step changes.
- ``http`` and ``wait`` ask from Proxer itself. Addresses of this container and link-local ones are refused, redirects
  are not followed, and what a server answers is never shown.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import socket
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

import httpx
from jinja2 import TemplateError

from ..models import FREE, JobDef, PipelineStep
from . import EngineError, cancelled
from .modules import SECRET_REF_RE, MaskingReporter, SecretAccess, SecretLookupError, parse_ref_options
from .steplog import END, recorded
from .steps import q

if TYPE_CHECKING:
    from .service import Engine

STEP = "step:"  # what a step is called in the approvals, where a module has its id
MAX_LINES, MAX_LINE = 400, 2000
MAX_ANSWER = 2**20
PLACEHOLDER = re.compile(SECRET_REF_RE.pattern + r"|\$\{([a-z_][a-z0-9_]{0,39})\}")
CONTROL = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x08\x0b-\x1f\x7f]")
TRANSPORT: httpx.BaseTransport | None = None  # tests put an httpx.MockTransport here


# --- approvals ---------------------------------------------------------------------------------------
def steps_named(jd: JobDef) -> dict[str, list[PipelineStep]]:
    """The free steps of a job by their name in the approvals."""
    out: dict[str, list[PipelineStep]] = {}
    for step in (st for stage in jd.stages for st in stage.steps if st.action in FREE):
        out.setdefault(STEP + step.name, []).append(step)
    return out


def version_of_step(steps: list[PipelineStep]) -> str:
    """What an approval is bound to: what the step does, and on which machines."""
    said = [[s.action, s.options, s.hosts.model_dump(mode="json")] for s in steps]
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


# --- filling in ------------------------------------------------------------------------------------------
Ref = Callable[[str, str | None, dict[str, str]], str]


def fill(text: str, params: dict[str, Any], ref: Ref, encode: Callable[[Any], str] = lambda v: _text(v)) -> str:
    """``${secret:...}`` and ``${param}`` in one pass, so that no value is read as a reference again.
    A secret goes in as it is, except in JSON: a quote in it must not end the text it stands in."""
    def one(m: re.Match) -> str:
        if m[4] is None:
            value = ref(m[1], m[2], parse_ref_options(m[3]))
            return _json(value) if encode is _json else value
        return encode(params[m[4]]) if m[4] in params else m[0]
    return PLACEHOLDER.sub(one, text)


def _text(v: Any) -> str:
    return "" if v is None else str(v).lower() if isinstance(v, bool) else str(v)


def _json(v: Any) -> str:
    return json.dumps(v)[1:-1] if isinstance(v, str) else json.dumps(v)


def _url(v: Any) -> str:
    return quote(_text(v), safe="")


class Filler:
    """Fills in the options of one step of one run and hides the secrets it read in what the step logs."""

    def __init__(self, engine: Engine, rep: Any, jd: JobDef, step: PipelineStep, params: dict[str, Any]):
        self.log, self.params = MaskingReporter(rep, []), params
        key = STEP + step.name
        check = engine.store.grants.step_checker(jd, key)
        self.access = SecretAccess(engine.store.vault, f"job:{rep.id}", self.log, check).for_module(key)

    def __call__(self, text: str, encode: Callable[[Any], str] = _text) -> str:
        try:
            return fill(text, self.params, self.access.ref, encode)
        except (SecretLookupError, TemplateError) as e:
            raise EngineError(str(e)) from None


# --- command ------------------------------------------------------------------------------------------------
def command_script(run: str, env: dict[str, str], timeout: int) -> str:
    """bash stops at the first command that fails. The commands get no input, and end with the time limit.
    What they left running in the background ends with them (``timeout`` leads a process group of its own): it would
    hold the output open and go on without anybody looking."""
    sets = "".join(f"export {k}={q(v)}\n" for k, v in env.items())
    return (f"{sets}cd / || exit 1\n"
            f"{{ timeout -k 5 {timeout} bash -eo pipefail -c {q(run)} </dev/null 2>&1 & g=$!; wait $g; rc=$?\n"
            "  kill -TERM -- -$g 2>/dev/null && { sleep 1; kill -KILL -- -$g 2>/dev/null; }\n"
            "  exit $rc; } | tail -c 200000\n"
            f'printf "\\n{END} %s\\n" "${{PIPESTATUS[0]}}"\n')


def command(engine: Engine, rep: Any, host: str, opts: dict[str, Any], filled: Filler) -> str:
    """Run the commands on one machine: succeeded, failed or skipped. Their output goes to the log."""
    vm = engine.store.try_machine(host)
    if vm is None:
        raise EngineError(f"no machine named {host} in the spec")
    c = engine._client_or_none()
    try:
        left_alone, down = engine._not_now(vm, c)
        if left_alone:
            rep.log(f"– {host}: skipped, {left_alone}")
            return "skipped"
        address = None if down else engine.address(vm, c)
    finally:
        if c:
            c.close()
    if not address:
        raise EngineError(down or "no address yet (static IP, or a running guest agent, is needed)")
    timeout = int(opts.get("timeout", 300))
    env = {k: _text(v) for k, v in filled.params.items()} | {k: filled(v) for k, v in (opts.get("env") or {}).items()}
    script, t0 = command_script(opts["run"], env, timeout), time.time()
    # the command as the job has it: a value a param or the environment brings is not in it
    with recorded(engine.connect(vm, str(address)), rep, filled.log.masks, opts["run"],
                  lambda n: rep.event("doing", vm=host, module="command", step="commands", n=n)) as (wire, seen):
        res = wire.run(script, timeout=timeout + 30)
    out, _, end = res.out.rpartition(f"\n{END} ")
    if not end.strip().isdigit():
        raise EngineError("the connection to the machine ended before the commands did" if res.rc in (0, 255)
                          else (res.err.strip().splitlines() or ["the commands could not be started"])[-1][:300])
    lines = [CONTROL.sub("", ln)[:MAX_LINE] for ln in filled.log.mask(out).splitlines()]
    if len(lines) > MAX_LINES:
        rep.log(f"  … {len(lines) - MAX_LINES} earlier lines left out")
    for line in lines[-MAX_LINES:]:
        rep.log(f"  {line}")
    rc = int(end)
    rep.event("command", vm=host, status="failed" if rc else "succeeded", exit=rc,
              seconds=round(time.time() - t0, 1), **seen)
    if rc in (124, 137):
        rep.log(f"✘ {host}: not finished within {timeout} seconds, stopped")
    else:
        rep.log(f"✔ {host}: done" if rc == 0 else f"✘ {host}: ended with exit code {rc}")
    return "succeeded" if rc == 0 else "failed"


# --- http ------------------------------------------------------------------------------------------------------
def addresses(host: str, port: int) -> list[str]:
    """The addresses of a host that may be asked. Raises for one that leads back to Proxer's own container."""
    try:
        found = list(dict.fromkeys(str(i[4][0]) for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    except (OSError, UnicodeError):
        raise OSError("host name not found") from None
    for a in found:
        ip = ipaddress.ip_address(a.partition("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or _own(ip):
            raise EngineError(f"{host} is an address of Proxer's own container or a link-local one, which steps may "
                              "not ask")
    return found


def _own(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether a network card of this container has the address: only then a socket can be bound to it."""
    try:
        with socket.socket(socket.AF_INET if ip.version == 4 else socket.AF_INET6, socket.SOCK_DGRAM) as s:
            s.bind((str(ip), 0))
    except OSError:
        return False
    return True


def expected(status: int, expect: Any, default: list[Any]) -> bool:
    codes = expect if expect not in (None, []) else default
    return any(str(status) == str(c) or (str(c).endswith("xx") and str(status)[0] == str(c)[0]) for c in codes)


def ask(url: str, method: str = "GET", headers: dict[str, str] | None = None, body: str | None = None,
        verify: bool = True, timeout: float = 30, contains: str | None = None) -> tuple[int, bool]:
    """(status, whether the answer holds ``contains``). Raises OSError with a reason that names no secret."""
    try:
        u = urlsplit(url)
        host, port = u.hostname or "", u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        raise EngineError("not a valid URL") from None
    if u.scheme not in ("http", "https") or not host or u.username is not None or re.search(r"[\s\x00-\x1f]", url):
        raise EngineError("not a URL like https://example.com/path (without a login in it)")
    # the address that was looked at is the one that is asked: a name can point elsewhere a moment later
    target = addresses(host, port)[0]
    parts = httpx.URL(url)
    content = body.encode() if body is not None else None
    head = {"User-Agent": "Proxer", **(headers or {}), "Host": parts.netloc.decode()}
    try:
        with httpx.Client(transport=TRANSPORT, timeout=timeout, follow_redirects=False, trust_env=False,
                          verify=verify) as c, \
                c.stream(method, parts.copy_with(host=target), headers=head, content=content,
                         extensions={"sni_hostname": host}) as r:
            if contains is None:
                return r.status_code, True
            got, ends = b"", time.monotonic() + timeout
            for chunk in r.iter_bytes():
                got += chunk
                if contains.encode() in got:
                    return r.status_code, True
                if len(got) > MAX_ANSWER or time.monotonic() > ends:
                    break
            return r.status_code, False
    except httpx.TimeoutException:
        raise OSError(f"no answer within {timeout:g} seconds") from None
    except httpx.ConnectError as e:
        raise OSError("the certificate is not trusted" if "certificate" in str(e).lower() else
                      "cannot connect") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, UnicodeError) as e:
        raise OSError(f"the request failed ({type(e).__name__})") from None


def http(rep: Any, opts: dict[str, Any], filled: Filler) -> bool:
    method, body = opts.get("method", "GET"), opts.get("body")
    # as it is written in the job: a secret or a param in it is not shown
    rep.log(f"{method} {opts['url']}")
    if body is not None:
        body = filled(body, _json if body.lstrip()[:1] in ("{", "[") else _text)
    headers = {k: filled(v) for k, v in (opts.get("headers") or {}).items()}
    if any(re.search(r"[\r\n\x00]", v) for v in headers.values()):
        raise EngineError("a header value has a line break in it")
    try:
        status, there = ask(filled(opts["url"], _url), method, headers, body, opts.get("verify") is not False,
                            opts.get("timeout", 30), opts.get("contains"))
    except OSError as e:
        rep.log(f"✘ {e}")
        return False
    if not expected(status, opts.get("expect"), ["2xx"]):
        rep.log(f"✘ answered HTTP {status}" + (" (redirects are not followed)" if 300 <= status < 400 else ""))
        return False
    if not there:
        rep.log(f"✘ answered HTTP {status}, but without the expected text")
        return False
    rep.log(f"✔ answered HTTP {status}")
    return True


# --- wait --------------------------------------------------------------------------------------------------------
def wait(engine: Engine, rep: Any, opts: dict[str, Any], filled: Filler) -> bool:
    limit, pause = int(opts.get("timeout", 300)), int(opts.get("interval", 5))
    url = filled(opts["url"], _url) if opts.get("url") else None
    host, port = filled(str(opts.get("host") or "")), int(opts.get("port") or 0)
    if url is None and not re.match(r"^[A-Za-z0-9._:-]{1,253}\Z", host):
        raise EngineError(f"'{host}' is not a machine, a host name or an address")
    what = opts["url"] if url else f"{host}, port {port}"
    rep.log(f"waiting up to {limit} seconds for {what}")
    started = time.monotonic()
    vm = engine.store.try_machine(host) if host else None
    while True:
        left = max(0.1, limit - (time.monotonic() - started))
        try:
            if url:
                status, _ = ask(url, verify=opts.get("verify") is not False, timeout=min(10, left))
                good, why = expected(status, opts.get("expect"), ["2xx", "3xx"]), f"HTTP {status}"
            else:
                _connect(_address_of(engine, vm) if vm else host, port, min(5, left))
                good, why = True, "too late"
        except OSError as e:
            good, why = False, str(e)
        if good and time.monotonic() - started <= limit:
            break
        if time.monotonic() - started + pause > limit:
            rep.log(f"✘ {what} did not answer within {limit} seconds ({why})")
            return False
        until = time.monotonic() + pause
        while time.monotonic() < until:
            if cancelled(rep):
                rep.log("! cancelled while waiting")
                return False
            time.sleep(min(0.5, max(0.0, until - time.monotonic())))
    rep.log(f"✔ {what} answers, after {time.monotonic() - started:.0f} seconds")
    return True


def _address_of(engine: Engine, vm: Any) -> str:
    c = engine._client_or_none()
    try:
        address = engine.address(vm, c)
    finally:
        if c:
            c.close()
    if not address:
        raise OSError("the machine has no address yet")
    return str(address)


def _connect(host: str, port: int, timeout: float) -> None:
    target = addresses(host, port)[0]
    try:
        socket.create_connection((target, port), timeout=timeout).close()
    except TimeoutError:
        raise OSError("no answer") from None
    except ConnectionRefusedError:
        raise OSError("connection refused") from None
    except OSError as e:
        raise OSError(f"cannot connect ({e.strerror or type(e).__name__})") from None
