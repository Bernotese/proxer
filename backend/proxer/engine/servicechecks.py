"""Service checks: does what a module set up really answer?

``checks`` in module.yaml, next to ``steps``. A check never changes anything; it runs on the guest itself, so it
also reaches a service that listens on 127.0.0.1 or sits behind a firewall::

    checks:
      - {name: Web page, http: "http://127.0.0.1:{{ inputs.port }}/login", expect: 200}
      - {name: Database port, tcp: 5432}
      - {name: Unit, service: nginx}
      - {name: Accepts connections, command: pg_isready -q}

After a run has applied a machine's modules, the checks of these modules run (each is asked again for up to
``wait`` seconds). They are then stored as they were rendered (proxer/servicechecks.py) and asked again every
few minutes. So the periodic check always asks for what was rolled out last, not for what somebody has changed
in the workspace since, and it needs no secret.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from .ssh import Connection
from .steps import q

# type -> the options it takes besides the common ones
CHECK_TYPES: dict[str, set[str]] = {
    "http": {"expect", "contains", "verify", "address"},
    "tcp": {"host"},
    "service": set(),
    "command": set(),
}
# isolated: false = it needs another machine or the internet, so a restore test does not ask it in its copy
COMMON = {"name", "when", "loop", "timeout", "wait", "isolated"}
TIMEOUT, WAIT = 5, 60  # seconds: one attempt; how long a run keeps asking after it applied the module
LIMITS = {"timeout": (1, 60), "wait": (0, 900)}
MAX_REASON = 200
UNIT_RE = re.compile(r"^[A-Za-z0-9@._:\\-]{1,200}\Z")
HOST_RE = re.compile(r"^[A-Za-z0-9._:-]{1,253}\Z")
CODE_RE = re.compile(r"^[1-5](xx|[0-9]{2})\Z")
MARK = "@@check"


class CheckError(ValueError):
    """A check that cannot be asked as it is written."""


def check_type(raw: dict) -> str:
    kinds = [k for k in raw if k in CHECK_TYPES]
    return kinds[0] if len(kinds) == 1 else ""


def check_label(raw: dict) -> str:
    kind = check_type(raw)
    return str(raw.get("name") or f"{kind} {raw.get(kind, '')}".strip())


def lint_checks(checks: list[Any], secret_inputs: set[str]) -> list[str]:
    errors = []
    for i, raw in enumerate(checks):
        label = f"check {i + 1}"
        if not isinstance(raw, dict):
            errors.append(f"{label}: must be a mapping")
            continue
        kinds = [k for k in raw if k in CHECK_TYPES]
        if len(kinds) != 1:
            errors.append(f"{label}: needs exactly one of {', '.join(CHECK_TYPES)}"
                          + (f", found {', '.join(kinds)}" if kinds else ""))
            continue
        kind = kinds[0]
        if raw[kind] in (None, "") or isinstance(raw[kind], dict | list | bool):
            errors.append(f"{label}: '{kind}' needs a value")
            continue
        known = COMMON | CHECK_TYPES[kind] | {kind}
        if bad := sorted(str(k) for k in raw if k not in known):
            errors.append(f"{label}: unknown key{'s' if len(bad) > 1 else ''} {', '.join(bad)} for {kind} "
                          f"(known: {', '.join(sorted(known))})")
        text = str({k: v for k, v in raw.items()})
        if used := sorted(k for k in secret_inputs if re.search(rf"inputs\.{k}\b|inputs\[\\?['\"]{k}\\?['\"]", text)):
            errors.append(f"{label}: uses the secret input {', '.join(used)}; a check is stored and shown, so it "
                          "works without secrets")
        if re.search(r"\bsecret\(|\$\{secret:", text):
            errors.append(f"{label}: secrets are not available in a check")
        if "{{" not in text and "{%" not in text and not errors:
            try:
                normalize(raw)
            except CheckError as e:
                errors.append(f"{label}: {e}")
    return errors


def _number(raw: dict, key: str, default: int) -> int:
    v = raw.get(key)
    if v in (None, ""):
        return default
    low, high = LIMITS[key]
    try:
        n = int(str(v))
    except ValueError:
        raise CheckError(f"{key} '{v}' is not a whole number") from None
    if not low <= n <= high:
        raise CheckError(f"{key} must be {low} to {high} seconds")
    return n


def _port(v: Any) -> int:
    s = str(v).strip()
    if not s.isdigit() or not 1 <= int(s) <= 65535:
        raise CheckError(f"'{v}' is not a port (1 to 65535)")
    return int(s)


def _host(v: Any) -> str:
    s = str(v).strip().strip("[]")
    if not HOST_RE.match(s):
        raise CheckError(f"'{v}' is not a host name or an address")
    return s


def normalize(raw: dict) -> dict[str, Any]:
    """A rendered check as it is stored and asked: name, type, target and what the type needs."""
    kind = check_type(raw)
    value = str(raw[kind]).strip()
    if not value:
        raise CheckError(f"'{kind}' is empty")
    out: dict[str, Any] = {"name": " ".join(check_label(raw).split())[:100], "type": kind, "target": value,
                           "timeout": _number(raw, "timeout", TIMEOUT), "wait": _number(raw, "wait", WAIT)}
    if raw.get("isolated") is not None and str(raw["isolated"]).lower() in ("false", "no", "0"):
        out["isolated"] = False
    if kind == "http":
        try:
            u = urlsplit(value)
            port = u.port
        except ValueError:
            raise CheckError(f"'{value}' is not a valid URL") from None
        if u.scheme not in ("http", "https") or not u.hostname or re.search(r"[\s\x00-\x1f]", value) or u.username:
            raise CheckError(f"'{value}' is not a URL like http://127.0.0.1:8080/ (without a login in it)")
        _host(u.hostname)
        out["port"] = port or (443 if u.scheme == "https" else 80)
        expect = raw.get("expect")
        if expect not in (None, "", "any", []):
            codes = [str(c).strip().lower() for c in (expect if isinstance(expect, list) else [expect])]
            if not all(CODE_RE.match(c) for c in codes):
                raise CheckError(f"expect '{expect}': a status code (200), a class (2xx), a list of them, or any")
            out["expect"] = [int(c) if c.isdigit() else c for c in codes]
        elif expect == "any":
            out["expect"] = "any"
        if raw.get("contains") not in (None, ""):
            out["contains"] = str(raw["contains"])[:500]
        if raw.get("verify") is not None and str(raw["verify"]).lower() in ("false", "no", "0"):
            out["verify"] = False
        if raw.get("address"):
            out["address"] = _host(raw["address"])
    elif kind == "tcp":
        out["port"] = _port(value)
        out["host"] = _host(raw.get("host") or "127.0.0.1")
        out["target"] = f"{out['host']}:{out['port']}"
    elif kind == "service" and not UNIT_RE.match(value):
        raise CheckError(f"'{value}' is not the name of a systemd unit")
    return out


# --- asking ----------------------------------------------------------------------------------------
# The clock of bash itself: `date +%3N` of the Rust coreutils (Ubuntu 25.10+) leaves out leading zeros.
_HEAD = """export LC_ALL=C
S=${EPOCHREALTIME/./}
say() { printf '%s %s %s %s\\n' '""" + MARK + """' "$1" "$(( (${EPOCHREALTIME/./} - S) / 1000 ))" "$2"; exit 0; }
"""
_CONNECT_ERRORS = """case "$err" in
  *refused*) say failed "connection refused" ;;
  *"No route"*|*unreachable*) say failed "no route to the host" ;;
  *esolve*|*"not known"*|*"No address"*) say failed "host name not found" ;;
  *) say failed "cannot connect" ;;
esac
"""


def script(c: dict[str, Any]) -> str:
    t = int(c["timeout"])
    late = f'say failed "no answer within {t} s"'
    if c["type"] == "tcp":
        return _HEAD + (f"err=$(timeout {t} bash -c 'exec 3<>\"/dev/tcp/$0/$1\"' {q(c['host'])} {c['port']} "
                        "2>&1 </dev/null); rc=$?\n"
                        '[ "$rc" = 0 ] && say ok ""\n'
                        f'[ "$rc" = 124 ] && {late}\n') + _CONNECT_ERRORS
    if c["type"] == "service":
        return _HEAD + (f"st=$(systemctl is-active -- {q(c['target'])} 2>/dev/null </dev/null | head -n1)\n"
                        'case "$st" in active|reloading) say ok "" ;; esac\n'
                        'say failed "the unit is ${st:-unknown}"\n')
    if c["type"] == "command":
        # The reason is the last line the command printed.
        return _HEAD + (f"out=$(timeout -k 2 {t} bash -c {q(c['target'])} 2>&1 </dev/null | tail -c 2000 "
                        '| tr -d "\\000"; exit "${PIPESTATUS[0]}"); rc=$?\n'
                        '[ "$rc" = 0 ] && say ok ""\n'
                        f'{{ [ "$rc" = 124 ] || [ "$rc" = 137 ]; }} && {late}\n'
                        'last=$(printf "%s\\n" "$out" | grep -v "^[[:space:]]*$" | tail -n1)\n'
                        'say failed "${last:-the command ended with $rc}"\n')
    return _HEAD + _http(c, t, late)


def _http(c: dict[str, Any], t: int, late: str) -> str:
    u = urlsplit(c["target"])
    host = str(u.hostname)
    opts = ["-sS", "-i", "--noproxy", "'*'", "-m", str(t), "-A", "Proxer"]
    if c.get("verify") is False:
        opts.append("-k")
    if c.get("address"):
        addr = c["address"]
        opts += ["--connect-to", q(f"::{f'[{addr}]' if ':' in addr else addr}:{c['port']}")]
    path = q((u.path or "/") + (f"?{u.query}" if u.query else ""))
    at = f"{f'[{host}]' if ':' in host else host}" + (f":{c['port']}" if u.port else "")
    # A machine without curl (small container templates): plain HTTP goes through bash itself.
    plain = (f"  out=$(timeout {t} bash -c 'exec 3<>\"/dev/tcp/$0/$1\" || exit 7; "
             "printf \"GET %s HTTP/1.0\\r\\nHost: %s\\r\\nUser-Agent: Proxer\\r\\nConnection: close\\r\\n\\r\\n\" "
             f"\"$2\" \"$3\" >&3; head -c 2097152 <&3' {q(c.get('address') or host)} {c['port']} {path} {q(at)} "
             "2>\"$tmp\" </dev/null | tr -d '\\000'; exit \"${PIPESTATUS[0]}\"); rc=$?\n"
             if u.scheme == "http" else '  rm -f "$tmp"; say unknown "curl is not installed on the machine"\n')
    return ("tmp=$(mktemp)\n"
            "if command -v curl >/dev/null 2>&1; then\n"
            f"  out=$(curl {' '.join(opts)} --url {q(c['target'])} 2>\"$tmp\" </dev/null | head -c 2097152 "
            "| tr -d '\\000'; exit \"${PIPESTATUS[0]}\"); rc=$?\n"
            "else\n" + plain + "fi\n"
            'err=$(tail -n1 "$tmp" | cut -c1-200); rm -f "$tmp"\n'
            "code=$(printf '%s' \"$out\" | head -n1 | tr -d '\\r' | "
            "awk '$1 ~ /^HTTP\\// && $2 ~ /^[0-9]+$/ {print $2}')\n"
            'if [ -n "$code" ]; then\n'
            "  body=${out#*$'\\r\\n\\r\\n'}\n"
            f"  case \"$body\" in *{q(c.get('contains') or '')}*) say answer \"$code 1\" ;; esac\n"
            '  say answer "$code 0"\n'
            "fi\n"
            f'case "$rc" in 28|124) {late} ;; 0|52) say failed "no HTTP answer" ;; '
            '60) say failed "the certificate is not trusted: ${err#curl: }" ;; esac\n'
            'case "$err" in *"onnect"*|*esolve*|*"not known"*) ;; *) say failed "${err:-no HTTP answer}" ;; esac\n'
            + _CONNECT_ERRORS)


def ask(conn: Connection, c: dict[str, Any]) -> dict[str, Any]:
    """Ask one check once: {status: ok | failed | unknown, reason, ms}. ``unknown``: it could not be asked."""
    r = conn.run(script(c), timeout=int(c["timeout"]) + 30)
    line = next((x for x in reversed(r.out.splitlines()) if x.startswith(MARK + " ")), None)
    if line is None:
        why = ((r.err or r.out).strip().splitlines() or ["no answer"])[-1]
        return {"status": "unknown", "reason": f"the machine did not answer: {why}"[:MAX_REASON], "ms": None,
                "lost": True}
    _, status, ms, text = (line + " ").split(" ", 3)
    text, took = text.strip()[:MAX_REASON], int(ms) if ms.isdigit() else None
    if status != "answer":
        return {"status": status, "reason": text, "ms": took}
    code, found = (int(x) for x in text.split())
    expect = c.get("expect")
    good = expect == "any" or (code in expect or f"{code // 100}xx" in expect if expect else code < 400)
    if not good:
        want = ", ".join(map(str, expect)) if expect else "below 400"
        return {"status": "failed", "reason": f"HTTP {code}, expected {want}", "ms": took}
    if c.get("contains") and not found:
        return {"status": "failed", "reason": f"HTTP {code}, but the answer does not contain '{c['contains'][:80]}'",
                "ms": took}
    return {"status": "ok", "reason": f"HTTP {code}", "ms": took}


def ask_all(conn: Connection, checks: list[dict[str, Any]], wait: int | None = None,
            sleep: Callable[[float], None] = time.sleep, stop: Callable[[], bool] = lambda: False,
            waiting: Callable[[dict, dict], None] = lambda c, r: None) -> list[dict[str, Any]]:
    """The result of every check, in order. One that does not succeed is asked again: for ``wait`` seconds, or
    for as long as the check itself says. ``waiting`` is told about each one the first time that happens."""
    results: list[dict[str, Any]] = [{} for _ in checks]
    start, slept, pause = time.monotonic(), 0.0, 2.0
    todo = list(range(len(checks)))
    first = True
    while todo:
        again = []
        lost: dict[str, Any] | None = None
        for i in todo:
            res = lost or ask(conn, checks[i])
            if res.pop("lost", False):
                lost = dict(res)  # the others would only wait for the same connection
            results[i] = {**res, "checked": time.time()}
            limit = checks[i]["wait"] if wait is None else wait
            if res["status"] != "ok" and max(slept, time.monotonic() - start) < limit:
                again.append(i)
                if first:
                    waiting(checks[i], res)
        first = False
        if not again or stop():
            break
        sleep(pause)
        slept += pause
        pause = min(pause + 1, 5.0)
        todo = again
    return results
