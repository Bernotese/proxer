"""Step types for modules. Each one can *check* (read-only) and *fix* (make it so).

A check returns ``None`` when the guest already matches, or a short text that says what
differs. That text is the plan line during a run and the drift item during a drift check.
Steps target Debian/Ubuntu (apt, systemd). Every value is shell-quoted before it is sent.
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import json
import re
import shlex
from dataclasses import dataclass, field
from typing import Any, ClassVar

from .ssh import Connection, Result

APT_ENV = ("export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a NEEDRESTART_SUSPEND=1\n"
           "APT_OPTS='-y -q -o DPkg::Lock::Timeout=600 -o Dpkg::Options::=--force-confdef "
           "-o Dpkg::Options::=--force-confold'\n")
# A run that was ended in the middle of apt leaves packages half set up, and apt refuses everything until that is done.
DPKG_REPAIR = ("if [ -n \"$(dpkg --audit 2>/dev/null)$(ls -A /var/lib/dpkg/updates 2>/dev/null)\" ]; then "
               "dpkg --force-confdef --force-confold --configure -a; fi\n")


class StepError(Exception):
    pass


def q(v: Any) -> str:
    return shlex.quote(str(v))


def as_list(v: Any) -> list:
    if v is None:
        return []
    return list(v) if isinstance(v, list | tuple) else [v]


def run(conn: Connection, script: str, what: str) -> Result:
    r = conn.run("set -euo pipefail\n" + script)
    if not r.ok:
        tail = "\n".join((r.err or r.out).strip().splitlines()[-12:])
        raise StepError(f"{what} failed (exit {r.rc})" + (f":\n{tail}" if tail else ""))
    return r


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


@dataclass
class Step:
    """Base class. ``params`` are already rendered (no Jinja left)."""
    params: dict[str, Any]
    kind: ClassVar[str] = ""
    required: ClassVar[tuple[str, ...]] = ()
    # Steps without a real check (plain commands, restarts) are not reported as drift.
    unguarded: bool = field(default=False, init=False)
    # A check that asks with a script from the module: the outcome (ok, fail) that means the step will change something.
    changes_on: str = field(default="", init=False)

    def __post_init__(self) -> None:  # subclasses set `unguarded` here
        pass

    def p(self, key: str, default: Any = None) -> Any:
        return self.params.get(key, default)

    def check(self, conn: Connection) -> str | None:
        raise NotImplementedError

    def more(self) -> list[str]:
        """What ``check`` may ask after its first question, as far as it does not depend on the answer: these
        questions can go to the guest together (bundle.py)."""
        return []

    def fix(self, conn: Connection) -> str:
        raise NotImplementedError

    def command(self) -> str:
        """What ``fix`` runs, for a person to read. Empty where that says nothing, such as for a file."""
        return ""


# --- packages ------------------------------------------------------------------------------
class Package(Step):
    kind = "package"
    required = ("name",)

    def names(self) -> list[str]:
        return [str(n) for n in as_list(self.p("name")) if str(n).strip()]

    def _installed(self, conn: Connection) -> set[str]:
        script = "for p in " + " ".join(q(n) for n in self.names()) + "; do\n" \
                 "  s=$(dpkg-query -W -f='${db:Status-Status}' \"$p\" 2>/dev/null || true)\n" \
                 "  [ \"$s\" = installed ] && echo \"$p\"\ndone; true\n"
        r = run(conn, script, "dpkg-query")
        return set(r.out.split())

    def check(self, conn: Connection) -> str | None:
        have = self._installed(conn)
        if self.p("state", "present") == "absent":
            extra = [n for n in self.names() if n in have]
            return f"installed: {', '.join(extra)}" if extra else None
        missing = [n for n in self.names() if n not in have]
        return f"not installed: {', '.join(missing)}" if missing else None

    def fix(self, conn: Connection) -> str:
        names = " ".join(q(n) for n in self.names())
        if self.p("state", "present") == "absent":
            run(conn, APT_ENV + DPKG_REPAIR + f"apt-get $APT_OPTS remove {names}", "apt-get remove")
            return f"removed {', '.join(self.names())}"
        update = ""
        if self.p("update", True):
            update = ("if [ -z \"$(find /var/lib/apt/lists -maxdepth 1 -name '*_Packages*' -mmin -60 "
                      "2>/dev/null | head -n1)\" ]; then apt-get -q -o DPkg::Lock::Timeout=600 update; fi\n")
        run(conn, APT_ENV + DPKG_REPAIR + update + f"apt-get $APT_OPTS install {names}", "apt-get install")
        return f"installed {', '.join(self.names())}"

    def command(self) -> str:
        what = "remove" if self.p("state", "present") == "absent" else "install"
        return f"apt-get {what} {' '.join(q(n) for n in self.names())}"


class AptRepo(Step):
    """A third-party apt repository: signing key from a URL plus a deb822 .sources file."""
    kind = "apt_repo"
    required = ("name", "uri", "key_url")

    def paths(self) -> tuple[str, str]:
        n = str(self.p("name"))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", n) or ".." in n:
            raise StepError(f"apt_repo name {n!r}: letters, digits, _ . - only (it becomes a file name)")
        return f"/etc/apt/keyrings/{n}.asc", f"/etc/apt/sources.list.d/{n}.sources"

    def _one_line(self, *values: Any) -> None:
        for v in values:
            if any(c in str(v) for c in "\r\n"):
                raise StepError(f"apt_repo: {str(v)[:40]!r} must be one line (a line break adds .sources fields)")

    def sources(self) -> str:
        key, _ = self.paths()
        self._one_line(self.p("uri"), self.p("arch") or "", *as_list(self.p("suites")),
                       *as_list(self.p("components", ["main"])))
        lines = ["# Managed by Proxer", "Types: deb", f"URIs: {self.p('uri')}",
                 f"Suites: {' '.join(str(s) for s in as_list(self.p('suites')))}",
                 f"Components: {' '.join(str(c) for c in as_list(self.p('components', ['main'])))}"]
        if self.p("arch"):
            lines.append(f"Architectures: {self.p('arch')}")
        lines.append(f"Signed-By: {key}")
        return "\n".join(lines) + "\n"

    def check(self, conn: Connection) -> str | None:
        key, src = self.paths()
        want = hashlib.sha256(self.sources().encode()).hexdigest()
        r = run(conn, f"[ -s {q(key)} ] && echo key; [ -f {q(src)} ] && sha256sum {q(src)} || true", "check repo")
        if not r.out.startswith("key"):
            return f"signing key {key} missing"
        if want not in r.out:
            return f"{src} missing or different"
        return None

    def fix(self, conn: Connection) -> str:
        key, src = self.paths()
        script = (f"install -d -m 0755 /etc/apt/keyrings\n"
                  f"tmp=$(mktemp)\ncurl -fsSL --retry 3 -o \"$tmp\" {q(self.p('key_url'))}\n"
                  f"install -m 0644 \"$tmp\" {q(key)}\nrm -f \"$tmp\"\n"
                  f"printf '%s' {q(b64(self.sources().encode()))} | base64 -d > {q(src)}\nchmod 0644 {q(src)}\n"
                  "rm -f " + q(f"/etc/apt/sources.list.d/{self.p('name')}.list") + "\n"
                  "apt-get -q -o DPkg::Lock::Timeout=600 update\n")
        run(conn, script, "add apt repository")
        return f"added repository {self.p('name')}"


# --- files ---------------------------------------------------------------------------------
def _mode(v: Any, default: str) -> int:
    return int(str(v if v is not None else default), 8)


class File(Step):
    kind = "file"
    required = ("dest",)
    MAX_DIFF = 64 * 1024

    def content(self) -> bytes:
        c = self.p("content")
        if isinstance(c, bytes):
            return c
        return str(c if c is not None else "").encode()

    def _stat(self, conn: Connection) -> tuple[str, str, int, str] | None:
        d = q(self.p("dest"))
        r = run(conn, f"if [ -e {d} ]; then stat -c '%U %G %a %F' {d}; sha256sum {d} 2>/dev/null | "
                      f"cut -d' ' -f1 || echo -; fi", "stat")
        lines = r.out.strip().splitlines()
        if not lines:
            return None
        user, group, mode, *ftype = lines[0].split(" ")
        is_file = " ".join(ftype) in ("regular file", "regular empty file")
        digest = (lines[1] if len(lines) > 1 else "-") if is_file else "not-a-file"
        return user, group, int(mode, 8), digest

    def check(self, conn: Connection) -> str | None:
        st = self._stat(conn)
        absent = self.p("state", "present") == "absent"
        if absent:
            return f"{self.p('dest')} exists" if st else None
        if st is None:
            return f"{self.p('dest')} missing"
        user, group, mode, digest = st
        issues, lines = [], ""  # the lines of the file come last: what follows them would read as one of them
        data = self.content()
        if digest != hashlib.sha256(data).hexdigest():
            issues.append("content differs")
            lines = "" if self.sensitive() else self._diff(conn, data)
        if user != self.p("owner", "root") or group != self.p("group", "root"):
            issues.append(f"owner {user}:{group} → {self.p('owner', 'root')}:{self.p('group', 'root')}")
        if mode != _mode(self.p("mode"), "0644"):
            issues.append(f"mode {mode:o} → {_mode(self.p('mode'), '0644'):o}")
        return "; ".join(issues) + lines or None

    def sensitive(self) -> bool:
        """No diff in logs for secrets: ``sensitive: true`` or a mode private to the owner (0600, 0400)."""
        if self.p("sensitive"):
            return True
        return not _mode(self.p("mode"), "0644") & 0o077

    def _diff(self, conn: Connection, want: bytes) -> str:
        if len(want) > self.MAX_DIFF:
            return ""
        r = conn.run(f"head -c {self.MAX_DIFF} {q(self.p('dest'))}")
        try:
            have, new = r.out.splitlines(), want.decode().splitlines()
        except UnicodeDecodeError:
            return ""
        lines = list(difflib.unified_diff(have, new, "current", "desired", lineterm="", n=1))[:60]
        return ("\n" + "\n".join(lines)) if lines else ""

    def fix(self, conn: Connection) -> str:
        d = q(self.p("dest"))
        if self.p("state", "present") == "absent":
            run(conn, f"rm -f {d}", "remove file")
            return f"removed {self.p('dest')}"
        mode = f"{_mode(self.p('mode'), '0644'):04o}"
        script = (f"dir=$(dirname {d}); [ -d \"$dir\" ] || install -d -m 0755 \"$dir\"\n"
                  f"tmp=$(mktemp \"$dir/.proxer.XXXXXX\")\n"
                  f"printf '%s' {q(b64(self.content()))} | base64 -d > \"$tmp\"\n"
                  f"chown {q(self.p('owner', 'root'))}:{q(self.p('group', 'root'))} \"$tmp\"\n"
                  f"chmod {mode} \"$tmp\"\nmv -fT \"$tmp\" {d}\n")
        run(conn, script, f"write {self.p('dest')}")
        return f"wrote {self.p('dest')}"


class Template(File):
    """Like ``file``; the runner renders ``src`` from the module's templates/ into ``content``."""
    kind = "template"
    required = ("src", "dest")


class Directory(Step):
    kind = "directory"
    required = ("path",)

    def check(self, conn: Connection) -> str | None:
        r = run(conn, f"[ -d {q(self.p('path'))} ] && stat -c '%U %G %a' {q(self.p('path'))} || true", "stat")
        if not r.out.strip():
            return f"{self.p('path')} missing"
        user, group, mode = r.out.split()
        want = (self.p("owner", "root"), self.p("group", "root"), _mode(self.p("mode"), "0755"))
        if (user, group, int(mode, 8)) != want:
            return f"{user}:{group} {mode} → {want[0]}:{want[1]} {want[2]:o}"
        return None

    def fix(self, conn: Connection) -> str:
        path, owner, group = q(self.p("path")), q(self.p("owner", "root")), q(self.p("group", "root"))
        mode = f"{_mode(self.p('mode'), '0755'):04o}"
        run(conn, f"install -d {path}\nchown {owner}:{group} {path}\nchmod {mode} {path}", "create directory")
        return f"created {self.p('path')}"


LINE_EDIT = r'''
import json, os, re, sys
a = json.loads(sys.argv[1])
p = a["path"]
lines = open(p).read().splitlines() if os.path.exists(p) else []
rx = re.compile(a["regexp"]) if a.get("regexp") else None
if a["state"] == "absent":
    out = [l for l in lines if not ((rx and rx.search(l)) or l == a["line"])]
else:
    out, done = [], False
    for l in lines:
        if (rx and rx.search(l)) or l == a["line"]:
            if not done:
                out.append(a["line"]); done = True
            continue
        out.append(l)
    if not done:
        out.append(a["line"])
open(p, "w").write("\n".join(out) + "\n")
'''


class Line(Step):
    """One line in a file: present (optionally replacing what ``regexp`` matches) or absent."""
    kind = "line"
    required = ("path", "line")

    def _others(self) -> str:
        path, line = q(self.p("path")), q(self.p("line"))
        return f"grep -E -- {q(self.p('regexp'))} {path} | grep -vxF -- {line}"

    def more(self) -> list[str]:
        return [self._others()] if self.p("regexp") and self.p("state", "present") != "absent" else []

    def check(self, conn: Connection) -> str | None:
        path, line, rx = q(self.p("path")), q(self.p("line")), self.p("regexp")
        if self.p("state", "present") == "absent":
            cond = f"grep -qE -- {q(rx)} {path}" if rx else f"grep -qxF -- {line} {path}"
            r = conn.run(f"[ -f {path} ] && {cond}")
            return f"line present in {self.p('path')}" if r.ok else None
        r = conn.run(f"grep -qxF -- {line} {path}")
        if not r.ok:
            return f"line missing in {self.p('path')}: {self.p('line')}"
        if rx:
            r = conn.run(self._others())
            if r.ok and r.out.strip():
                return f"other lines match {rx} in {self.p('path')}"
        return None

    def fix(self, conn: Connection) -> str:
        args = json.dumps({"path": self.p("path"), "line": str(self.p("line")), "regexp": self.p("regexp"),
                           "state": self.p("state", "present")})
        run(conn, f"python3 -c {q(LINE_EDIT)} {q(args)}", f"edit {self.p('path')}")
        return f"updated {self.p('path')}"


class Download(Step):
    kind = "download"
    required = ("url", "dest")

    def check(self, conn: Connection) -> str | None:
        d = q(self.p("dest"))
        sha = self.p("sha256")
        r = conn.run(f"[ -f {d} ] && sha256sum {d}")
        if not r.ok:
            return f"{self.p('dest')} missing"
        if sha and sha.lower() not in r.out:
            return f"{self.p('dest')} has a different checksum"
        return None

    def fix(self, conn: Connection) -> str:
        d, sha = q(self.p("dest")), self.p("sha256")
        verify = f"echo {q(str(sha).lower())}'  '\"$tmp\" | sha256sum -c --quiet -\n" if sha else ""
        script = (f"dir=$(dirname {d}); [ -d \"$dir\" ] || install -d \"$dir\"; tmp=$(mktemp \"$dir/.proxer.XXXXXX\")\n"
                  f"curl -fsSL --retry 3 -o \"$tmp\" {q(self.p('url'))}\n{verify}"
                  f"chown {q(self.p('owner', 'root'))}:{q(self.p('group', 'root'))} \"$tmp\"\n"
                  f"chmod {_mode(self.p('mode'), '0644'):04o} \"$tmp\"\nmv -fT \"$tmp\" {d}\n")
        run(conn, script, f"download {self.p('url')}")
        return f"downloaded {self.p('dest')}"


# --- system --------------------------------------------------------------------------------
class Service(Step):
    kind = "service"
    required = ("name",)

    def __post_init__(self) -> None:
        self.unguarded = self.p("state") in ("restarted", "reloaded")

    def _enabled(self) -> str:
        return f"systemctl is-enabled --quiet {q(self.p('name'))}"

    def more(self) -> list[str]:
        return [self._enabled()] if self.p("enabled") is not None else []

    def check(self, conn: Connection) -> str | None:
        n = q(self.p("name"))
        state, enabled = self.p("state", "started"), self.p("enabled")
        if state in ("restarted", "reloaded"):
            return f"will be {state}"
        issues = []
        active = conn.run(f"systemctl is-active --quiet {n}").ok
        if state == "started" and not active:
            issues.append("not running")
        if state == "stopped" and active:
            issues.append("running")
        if enabled is not None:
            is_enabled = conn.run(self._enabled()).ok
            if bool(enabled) != is_enabled:
                issues.append("not enabled" if enabled else "enabled")
        return f"{self.p('name')}: {', '.join(issues)}" if issues else None

    def fix(self, conn: Connection) -> str:
        n = q(self.p("name"))
        state, enabled = self.p("state", "started"), self.p("enabled")
        cmds = []
        if self.p("daemon_reload"):
            cmds.append("systemctl daemon-reload")
        if enabled is not None:
            cmds.append(f"systemctl {'enable' if enabled else 'disable'} {n}")
        verb = {"started": "start", "stopped": "stop", "restarted": "restart", "reloaded": "reload"}[state]
        cmds.append(f"systemctl {verb} {n}")
        run(conn, "\n".join(cmds), f"systemctl {verb} {self.p('name')}")
        return f"{self.p('name')} {state}"


class User(Step):
    kind = "user"
    required = ("name",)

    def check(self, conn: Connection) -> str | None:
        n = q(self.p("name"))
        r = conn.run(f"id -nG {n} && getent passwd {n} | cut -d: -f7")
        if not r.ok:
            return f"user {self.p('name')} missing"
        lines = r.out.strip().splitlines()
        groups, shell = set(lines[0].split()), (lines[1] if len(lines) > 1 else "")
        issues = []
        missing = [g for g in as_list(self.p("groups")) if g not in groups]
        if missing:
            issues.append(f"not in {', '.join(missing)}")
        if self.p("shell") and shell != self.p("shell"):
            issues.append(f"shell {shell} → {self.p('shell')}")
        return f"user {self.p('name')}: {'; '.join(issues)}" if issues else None

    def fix(self, conn: Connection) -> str:
        n = q(self.p("name"))
        groups = ",".join(str(g) for g in as_list(self.p("groups")))
        opts = []
        if self.p("shell"):
            opts += ["-s", q(self.p("shell"))]
        create = ["useradd", "-m", *(["-r"] if self.p("system") else []), *opts]
        if self.p("home"):
            create += ["-d", q(self.p("home"))]
        script = f"id -u {n} >/dev/null 2>&1 || {' '.join(create)} {n}\n"
        if opts:
            script += f"usermod {' '.join(opts)} {n}\n"
        if groups:
            script += f"usermod -a -G {q(groups)} {n}\n"
        run(conn, script, f"user {self.p('name')}")
        return f"user {self.p('name')} configured"


class Command(Step):
    """Escape hatch. Use ``creates``, ``unless`` or ``onlyif`` so it only runs when needed."""
    kind = "command"
    required = ("cmd",)

    def __post_init__(self) -> None:
        self.unguarded = not any(self.p(k) for k in ("creates", "unless", "onlyif"))
        if not self.p("creates"):
            self.changes_on = "fail" if self.p("unless") else "ok" if self.p("onlyif") else ""

    def _prefix(self) -> str:
        env = "".join(f"export {k}={q(v)}\n" for k, v in (self.p("env") or {}).items())
        return env + (f"cd {q(self.p('chdir'))}\n" if self.p("chdir") else "")

    def check(self, conn: Connection) -> str | None:
        if self.p("creates"):
            if conn.run(f"[ -e {q(self.p('creates'))} ]").ok:
                return None
            return f"{self.p('creates')} missing"
        if self.p("unless"):
            return None if conn.run(self._prefix() + str(self.p("unless"))).ok else "condition not met"
        if self.p("onlyif"):
            return "condition met" if conn.run(self._prefix() + str(self.p("onlyif"))).ok else None
        return "runs every time"

    def fix(self, conn: Connection) -> str:
        r = run(conn, self._prefix() + str(self.p("cmd")), "command")
        tail = "\n".join(r.out.strip().splitlines()[-5:])
        return "ran" + (f": {tail}" if tail else "")

    def command(self) -> str:
        chdir = f"cd {q(self.p('chdir'))}\n" if self.p("chdir") else ""
        env = "".join(f"# {k} is set\n" for k in self.p("env") or {})  # its value may be a password
        return env + chdir + str(self.p("cmd")).strip()


STEP_TYPES: dict[str, type[Step]] = {
    cls.kind: cls for cls in (Package, AptRepo, File, Template, Directory, Line, Download, Service, User, Command)
}
COMMON_KEYS = {"name", "when", "notify", "loop", "register"}


# --- schema for editors and lint ---------------------------------------------------------------
def _p(key: str, type_: str = "string", help_: str = "", required: bool = False, default: Any = None,
       options: list[str] | None = None) -> dict[str, Any]:
    return {"key": key, "type": type_, "help": help_, "required": required, "default": default,
            "options": options or []}


_OWNER = [_p("owner", default="root", help_="File owner"), _p("group", default="root", help_="File group")]

# What each step type takes. The module editor renders its forms from this, lint uses it to catch
# misspelled parameters. Types: string, text (multi-line), bool, int, list, choice, mode, map.
STEP_SCHEMA: dict[str, dict[str, Any]] = {
    "package": {"label": "Package", "help": "Install or remove apt packages.", "params": [
        _p("name", "list", "Package name, a list, or an expression giving a list", required=True),
        _p("state", "choice", default="present", options=["present", "absent"]),
        _p("update", "bool", "Refresh apt lists first when older than 1 h", default=True)]},
    "apt_repo": {"label": "Apt repository", "help": "Signing key from a URL plus a deb822 .sources file.",
                 "params": [
                     _p("name", help_="File name under /etc/apt/sources.list.d/ and keyrings/", required=True),
                     _p("uri", help_="Repository URL", required=True),
                     _p("key_url", help_="URL of the signing key (ASCII armored)", required=True),
                     _p("suites", "list", "e.g. {{ facts.codename }}"),
                     _p("components", "list", default=["main"]),
                     _p("arch", help_="e.g. amd64 (optional)")]},
    "file": {"label": "File", "help": "A file with exact content, owner and mode.", "params": [
        _p("dest", help_="Path on the guest", required=True),
        _p("content", "text", "The content (Jinja allowed)"),
        _p("src", help_="Or a file from the module's files/ folder"),
        *_OWNER, _p("mode", "mode", default="0644"),
        _p("state", "choice", default="present", options=["present", "absent"]),
        _p("sensitive", "bool", "Never show a content diff (automatic for modes like 0600)", default=False)]},
    "template": {"label": "Template", "help": "A Jinja2 template from templates/ rendered to a file.", "params": [
        _p("src", help_="Template file in templates/", required=True),
        _p("dest", help_="Path on the guest", required=True),
        *_OWNER, _p("mode", "mode", default="0644"),
        _p("sensitive", "bool", "Never show a content diff (automatic for modes like 0600)", default=False)]},
    "directory": {"label": "Directory", "help": "A directory with owner and mode.", "params": [
        _p("path", required=True), *_OWNER, _p("mode", "mode", default="0755")]},
    "line": {"label": "Line in file", "help": "Make sure one line is (or is not) in a file.", "params": [
        _p("path", required=True), _p("line", required=True),
        _p("regexp", help_="Replace lines matching this regular expression"),
        _p("state", "choice", default="present", options=["present", "absent"])]},
    "download": {"label": "Download", "help": "Fetch a file with curl, optionally verified.", "params": [
        _p("url", required=True), _p("dest", required=True), _p("sha256", help_="Expected checksum"),
        *_OWNER, _p("mode", "mode", default="0644")]},
    "service": {"label": "Service", "help": "A systemd unit started, stopped or restarted.", "params": [
        _p("name", required=True),
        _p("state", "choice", default="started", options=["started", "stopped", "restarted", "reloaded"]),
        _p("enabled", "bool", "Start at boot"), _p("daemon_reload", "bool", "systemctl daemon-reload first")]},
    "user": {"label": "User", "help": "A local user; groups are added, never removed.", "params": [
        _p("name", required=True), _p("groups", "list"), _p("shell"), _p("home"),
        _p("system", "bool", "System account")]},
    "command": {"label": "Command", "help": "Run a bash script. Give it a guard so it only runs when needed.",
                "params": [
                    _p("cmd", "text", "Bash script", required=True),
                    _p("creates", help_="Skip when this path exists"),
                    _p("unless", help_="Skip when this check succeeds (exit 0)"),
                    _p("onlyif", help_="Run only when this check succeeds"),
                    _p("chdir", help_="Working directory"),
                    _p("env", "map", "Environment variables")]},
}
