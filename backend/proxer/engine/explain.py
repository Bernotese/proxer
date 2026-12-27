"""What a module does, in words: read from its steps, never written by hand and never guessed.

``explain(mod)`` gives the sum of it (packages, files, services, ... with their names and the condition under which each
applies), ``explain_step`` one step as a sentence with what is checked first, its parameters and the inputs it reads.

Nothing is rendered: a value of an input, a fact or a secret is not known here and never shown. What a step takes from
one is named between ‹ and ›, e.g. ``/opt/stacks/‹Stack name›/compose.yaml``. An expression this file cannot read is
shown as it is written, between backticks (conditions), or by the inputs it reads (names).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jinja2 import Environment, TemplateError, nodes

from .steps import STEP_SCHEMA, _mode

if TYPE_CHECKING:
    from .modules import Module

log = logging.getLogger(__name__)

MAX_NAME = 200
MAX_SOURCE = 64 * 1024  # a longer template or file is not sent along with its step
MAX_LOOP = 20  # a literal loop with more entries is not listed one by one
UNKNOWN = "‹set per machine›"
BY_VALUES = "the values ask for it"  # an expression decides, and words for it would be a guess
# Filters that change how a value is written, not which value it is
PLAIN = {"quote", "string", "list", "regex_escape", "sql", "sql_ident", "unique", "sort", "safe"}
# Filters behind which it is still the value of the input, but a word written in the module may become another one
CHANGING = {"trim", "lower", "upper", "int", "default", "d", "lines", "words", "join", "replace"}
# Filters that leave empty what is empty, and filled what is filled in
SAME_TRUTH = ("trim", "lower", "upper", "lines", "words")
LISTS = {"list", "lines", "words", "unique", "sort"}  # what comes out of these is a list
FACTS = {"os_id": "system", "os_version": "system version", "codename": "release name of the system",
         "arch": "processor type", "hostname": "host name", "cpus": "number of CPUs", "memory_mb": "memory"}
KINDS = {"vm": "a VM", "container": "a container", "host": "a physical host"}
_ENV = Environment()
_COMPOSE_UP = re.compile(r"\bdocker[ -]compose\b[^\n;&|]*\sup\b")
_DOCKER_RUN = re.compile(r"\bdocker (?:container )?(?:run|create)\b")
_WORD = r"""(?:"[^"]*"|'[^']*'|[^\s"'<>|&;()]+)"""
_ONLY_FAILS = re.compile(rf"(?:\s*(?:echo|printf)(?:[ \t]+{_WORD})*[ \t]*(?:>&2)?[ \t]*(?:;|\n|&&))*"
                         r"\s*exit [1-9]\d*\s*")
_IMAGE = re.compile(r"^\s*(?:-\s+)?image:\s*[\"']?((?:\{\{.*?\}\}|[^\s\"'#{])+)", re.M)
_SYSTEMCTL = re.compile(r"\bsystemctl\s+(?:--\S+\s+)*(restart|reload|try-restart|reload-or-restart)\s+([\w@.-]+)")


@lru_cache(maxsize=4096)
def _parse(text: str) -> nodes.Template | None:
    try:
        return _ENV.parse(text)
    except (TemplateError, RecursionError):
        return None


@lru_cache(maxsize=4096)
def _parse_expr(text: str) -> nodes.Node | None:
    tree = _parse("{{ (" + text + ") }}")
    out = tree.body[0] if tree is not None and len(tree.body) == 1 else None
    return out.nodes[0] if isinstance(out, nodes.Output) and len(out.nodes) == 1 else None


def _pure(value: str) -> nodes.Node | None:
    """The expression of a value that is nothing but one ``{{ ... }}``."""
    s = value.strip()
    return _parse_expr(s[2:-2]) if s.startswith("{{") and s.endswith("}}") and s.count("{{") == 1 else None


def _mark(text: str) -> str:
    return "‹" + text.replace("‹", "").replace("›", "") + "›"


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_NAME else text[:MAX_NAME - 1] + "…"


def _member(node: nodes.Node) -> tuple[str, str] | None:
    """``inputs.port`` / ``inputs['port']`` -> ("inputs", "port")."""
    if isinstance(node, nodes.Getattr) and isinstance(node.node, nodes.Name):
        return node.node.name, node.attr
    if isinstance(node, nodes.Getitem) and isinstance(node.node, nodes.Name) and isinstance(node.arg, nodes.Const):
        return node.node.name, str(node.arg.value)
    return None


def _strip(node: nodes.Node, also: tuple[str, ...] = ()) -> nodes.Node:
    while isinstance(node, nodes.Filter) and node.node is not None and (
            node.name in PLAIN or node.name in also or _empty_default(node)):
        node = node.node
    return node


def _empty_default(node: nodes.Filter) -> bool:
    """``| default([])``: nothing instead of nothing."""
    if node.name not in ("default", "d") or len(node.args) != 1:
        return False
    x = node.args[0]
    return isinstance(x, nodes.Const) and not x.value or isinstance(x, nodes.List) and not x.items


@dataclass
class Reader:
    """Reads the expressions of one module."""
    mod: Module
    registered: dict[str, str] = field(default_factory=dict)  # name -> label of the step that sets it
    item: str = "‹entry›"

    # --- names ----------------------------------------------------------------------------------
    def label(self, key: str) -> str:
        """The label of an input without a note in brackets at its end: ``Proxy (optional)`` -> ``Proxy``."""
        spec = self.mod.inputs.get(key)
        text = " ".join((spec.label if spec and spec.label else key).split())
        return re.sub(r"\s*\([^()]*\)$", "", text) or text

    def unknown(self, node: nodes.Node) -> str:
        """An expression that gives no plain value: the inputs it reads say where the value comes from."""
        parts = [_member(x) for x in [node, *node.find_all((nodes.Getattr, nodes.Getitem))]]
        found = [m[1] for m in parts if m and m[0] == "inputs"]
        labels = [self.label(k) for k in dict.fromkeys(found)]
        more = f" and {len(labels) - 2} more" if len(labels) > 3 else ""
        return _mark("from " + ", ".join(labels[:2] if more else labels) + more) if labels else UNKNOWN

    def value(self, node: nodes.Node) -> str:
        """One value of an expression, as text."""
        node = _strip(node)
        if isinstance(node, nodes.Filter) and node.name in CHANGING:
            inner = _strip(node, tuple(CHANGING))
            m = _member(inner)  # the words for an input stay true, a word of the module does not: 'curl' | replace(...)
            return self.value(inner) if m and m[0] in ("inputs", "facts", "vm") else self.unknown(node)
        if isinstance(node, nodes.Const):
            return str(node.value)
        if isinstance(node, nodes.Concat):
            return "".join(self.value(x) for x in node.nodes)
        if isinstance(node, nodes.Add) and any(isinstance(x, nodes.Const) and isinstance(x.value, str)
                                               for x in (node.left, node.right)):
            return self.value(node.left) + self.value(node.right)  # a text can only be added to a text
        if isinstance(node, nodes.CondExpr):
            a, b = self.value(node.expr1), self.value(node.expr2) if node.expr2 else ""
            return self.unknown(node) if "‹" in a + b else _mark(" or ".join(x for x in (a, b) if x))
        if isinstance(node, nodes.Name) and node.name == "item":
            return self.item
        m = _member(node)
        if m and m[0] == "inputs":
            return _mark(self.label(m[1]))
        if m and m[0] == "facts" and m[1] in FACTS:
            return _mark(FACTS[m[1]])
        if m and m[0] == "vm":
            return _mark("login user of the machine" if m[1] == "user" else f"{m[1].replace('_', ' ')} of the machine")
        if m and m[0] == "item":
            return _mark(f"{self.item}: {f'part {int(m[1]) + 1}' if m[1].isdecimal() else m[1]}")
        if isinstance(node, nodes.Call) and isinstance(node.node, nodes.Name):
            arg = self.value(node.args[0]) if node.args else ""
            if node.node.name == "nic":
                return _mark(f"interface of {arg}")
            if node.node.name == "secret":
                return _mark(f"secret {arg}")
        return self.unknown(node)

    def text(self, value: Any) -> str:
        """A string of a step with its expressions replaced by what they stand for."""
        s = str(value)
        if "{{" not in s and "{%" not in s:
            return _short(s)
        tree = _parse(s)
        if tree is None:
            return UNKNOWN
        out = []
        for part in tree.body:
            if not isinstance(part, nodes.Output):
                out.append(UNKNOWN if not isinstance(part, nodes.Assign) else "")
                continue
            out += [x.data if isinstance(x, nodes.TemplateData) else self.value(x) for x in part.nodes]
        return _short("".join(out))

    def names(self, value: Any) -> list[tuple[str, str]]:
        """The names a list parameter gives, each with the condition it depends on."""
        if isinstance(value, list | tuple):
            return [n for v in value for n in self.names(v)]
        s = str(value if value is not None else "")
        if (node := _pure(s)) is not None:
            return [(_short(n), w) for n, w in self._items(node)]
        return [(self.text(s), "")] if s.strip() else []

    def _items(self, node: nodes.Node) -> list[tuple[str, str]]:
        node = _strip(node)
        if isinstance(node, nodes.List | nodes.Tuple):
            return [n for x in node.items for n in self._items(x)]
        if isinstance(node, nodes.Add) and self._is_list(node):
            parts: list[nodes.Node] = []
            while isinstance(node, nodes.Add):  # a + b + c is a tree that leans to the left
                parts.insert(0, node.right)
                node = node.left
            return [n for x in [node, *parts] for n in self._items(x)]
        if isinstance(node, nodes.Or):  # `inputs.users or [vm.user]`: the second only when the first is empty
            return [*self._items(node.left), *self._with(self._items(node.right), self.cond(node.left, True))]
        if isinstance(node, nodes.CondExpr):
            other = self._items(node.expr2) if node.expr2 else []
            return [*self._with(self._items(node.expr1), self.cond(node.test)),
                    *self._with(other, self.cond(node.test, True))]
        return [(self.value(node), "")]

    def _is_list(self, node: nodes.Node) -> bool:
        """Whether an expression is a list for sure. One list in a sum is enough: Python adds lists only to lists."""
        todo = [node]
        while todo:
            x = todo.pop()
            m = _member(x)
            if isinstance(x, nodes.List | nodes.Tuple) or isinstance(x, nodes.Filter) and x.name in LISTS or \
                    m and m[0] == "inputs" and m[1] in self.mod.inputs and self.mod.inputs[m[1]].type == "list":
                return True
            if isinstance(x, nodes.Add):
                todo += [x.left, x.right]
            elif isinstance(x, nodes.CondExpr):
                todo.append(x.expr1)
        return False

    @staticmethod
    def _with(items: list[tuple[str, str]], when: str | None) -> list[tuple[str, str]]:
        extra = BY_VALUES if when is None else when
        return [(n, both(extra, w)) for n, w in items]

    # --- conditions -----------------------------------------------------------------------------
    def when(self, value: Any) -> tuple[str, bool]:
        """A ``when`` in words; ``(text, False)`` with the expression itself where words would be a guess."""
        s = str(value).strip()
        if s.startswith("{{") and s.endswith("}}"):
            s = s[2:-2].strip()
        node = _parse_expr(s)
        try:
            words = self.cond(node) if node is not None else None
        except RecursionError:
            words = None
        return (words, True) if words else ("`" + " ".join(s.split()).replace("`", "'") + "`", False)

    def cond(self, node: nodes.Node, neg: bool = False) -> str | None:
        """An expression as a condition in words, or its opposite; None when it cannot be read."""
        if isinstance(node, nodes.Not):
            return self.cond(node.node, not neg)
        if isinstance(node, nodes.And | nodes.Or):
            parts: list[str | None] = []
            todo, kind = [node.left, node.right], type(node)
            while todo:  # a or b or c is a tree of pairs
                x = todo.pop(0)
                if type(x) is kind:
                    todo[:0] = [x.left, x.right]
                    continue
                t = self.cond(x, neg)
                parts.append(f"({t})" if t and isinstance(x, nodes.And | nodes.Or) else t)
            word = " and " if isinstance(node, nodes.And) != neg else " or "
            return None if None in parts else word.join(p for p in parts if p)
        if isinstance(node, nodes.Test) and node.name in ("defined", "undefined"):
            m = _member(node.node)
            return self._registered(m[1], neg != (node.name == "undefined")) if m and m[0] == "registered" else None
        if isinstance(node, nodes.Compare) and len(node.ops) == 1:
            return self._compare(node.expr, node.ops[0].op, node.ops[0].expr, neg)
        return self._truth(node, neg)

    def _registered(self, name: str, neg: bool) -> str:
        return f"the step “{self.registered.get(name, name)}” changed {'nothing' if neg else 'something'}"

    def _truth(self, node: nodes.Node, neg: bool) -> str | None:
        """``when: inputs.x``: on, filled in, not zero, by the type of the input."""
        length = isinstance(node, nodes.Filter) and node.name in ("length", "count")
        m = _member(_strip(node, ("length", "count", *SAME_TRUTH)))
        if not m:
            return None
        if m[0] == "registered":
            return self._registered(m[1], neg)
        if m[0] == "inputs" and m[1] in self.mod.inputs:
            kind = self.mod.inputs[m[1]].type
            if kind == "bool" and not length:
                return f"“{self.label(m[1])}” is {'off' if neg else 'on'}"
            if kind == "int" and not length:
                return f"“{self.label(m[1])}” is {'0' if neg else 'not 0'}"
            return f"“{self.label(m[1])}” is {'empty' if neg else 'filled in'}"
        if m[0] == "vm" and m[1] in ("filesystems", "data_disks"):
            what = "partitions on data disks" if m[1] == "filesystems" else "data disks"
            return f"the machine has {'no ' if neg else ''}{what}"
        return None

    def _subject(self, node: nodes.Node) -> str | None:
        m = _member(_strip(node, ("trim", "int")))
        if isinstance(node, nodes.Name) and node.name == "item":
            return "the entry"
        if isinstance(node, nodes.Call) and isinstance(node.node, nodes.Name) and node.node.name == "nic" and node.args:
            card = self._subject(node.args[0])
            return f"the interface of {card}" if card else None
        if not m:
            return None
        if m[0] == "inputs" and m[1] in self.mod.inputs:
            return f"“{self.label(m[1])}”"
        if m[0] == "facts" and m[1] in FACTS:
            return f"the {FACTS[m[1]]}"
        if m[0] == "vm" and m[1] in ("name", "user", "os"):
            return f"the {'login user' if m[1] == 'user' else m[1]} of the machine"
        return None

    def _compare(self, left: nodes.Node, op: str, right: nodes.Node, neg: bool) -> str | None:
        if op in ("ne", "notin"):
            op, neg = {"ne": "eq", "notin": "in"}[op], not neg
        no = "not " if neg else ""
        if op == "in":
            subject = self._subject(left)
            if subject and isinstance(right, nodes.List | nodes.Tuple) and \
                    all(isinstance(x, nodes.Const) for x in right.items):
                return f"{subject} is {no}one of {', '.join(str(x.value) for x in right.items)}"
            where = self._subject(right)
            text = str(left.value) if isinstance(left, nodes.Const) else subject
            return f"{text} is {no}in {where}" if text and where else None
        length = isinstance(left, nodes.Filter) and left.name in ("length", "count")
        const = right.value if isinstance(right, nodes.Const) else None
        if length and isinstance(right, nodes.Const) and (op, const) in (("gt", 0), ("eq", 0), ("gteq", 1), ("lt", 1)):
            return self._truth(left, neg != (op in ("eq", "lt")))
        if length:
            return None
        if op == "eq" and _member(left) == ("vm", "kind") and const in KINDS:
            return f"the machine is {no}{KINDS[const]}"
        if op == "eq" and isinstance(right, nodes.Const):
            m = _member(_strip(left, SAME_TRUTH))
            kind = self.mod.inputs[m[1]].type if m and m[0] == "inputs" and m[1] in self.mod.inputs else ""
            if const == "" and kind in ("string", "text", "secret", "choice") or \
                    isinstance(const, bool) and kind == "bool":  # only here "is this" and "is there" are the same
                return self._truth(left, neg != (not const))
            if const in ("", None) or isinstance(const, bool):
                return None
            subject = self._subject(left)
            return f"{subject} is {no}{const}" if subject else None
        a, b = self._subject(left), self._subject(right) or (str(const) if const is not None else None)
        words = {"eq": ("is", "is not"), "gt": ("is above", "is at most"), "gteq": ("is at least", "is below"),
                 "lt": ("is below", "is at least"), "lteq": ("is at most", "is above")}.get(op)
        return f"{a} {words[neg]} {b}" if a and b and words else None


def both(a: str, b: str) -> str:
    """Two conditions that must both hold."""
    parts = [f"({x})" if " or " in x and a and b else x for x in (a, b) if x]
    return " and ".join(parts)


# --- which inputs a text reads --------------------------------------------------------------------
def inputs_read(value: Any, known: list[str]) -> list[str]:
    """The inputs the expressions in a value read. One that takes ``inputs`` as a whole reads all of them."""
    found: set[str] = set()

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list | tuple):
            for x in v:
                walk(x)
        elif isinstance(v, str) and "inputs" in v:
            if "{{" not in v and "{%" not in v:
                return
            taken = set()
            try:
                tree = _parse(v)
                members = list(tree.find_all((nodes.Getattr, nodes.Getitem))) if tree else []
                names = list(tree.find_all(nodes.Name)) if tree else []
            except RecursionError:  # an expression nested deeper than Python goes
                tree = None
            if tree is None:  # not readable for Jinja: the plain spelling still tells
                found.update(re.findall(r"\binputs\.([a-z_][a-z0-9_]*)", v))
                return
            for node in members:
                if (m := _member(node)) and m[0] == "inputs":
                    found.add(m[1])
                    taken.add(id(node.node))
            if any(n.name == "inputs" and id(n) not in taken for n in names):
                found.update(known)

    walk(value)
    return [k for k in known if k in found]


def _expr(value: Any) -> Any:
    """``when`` is an expression without braces."""
    s = str(value)
    return s if "{{" in s else "{{ " + s + " }}"


# --- one step ---------------------------------------------------------------------------------------
@dataclass
class StepText:
    text: str  # the sentence
    check: str  # what is asked before anything changes
    effects: list[dict[str, Any]] = field(default_factory=list)


def _state(r: Reader, value: Any, default: str) -> list[tuple[str, str]]:
    """``state`` as [(state, condition)]: one pair, or two when an expression picks one of two words."""
    s = str(value if value is not None else default)
    node = _pure(s)
    if node is None:
        return [(s, "")] if "{" not in s else [("", "")]
    node = _strip(node)
    if isinstance(node, nodes.CondExpr) and isinstance(node.expr1, nodes.Const) and isinstance(node.expr2, nodes.Const):
        yes, no = r.cond(node.test), r.cond(node.test, True)
        return [(str(node.expr1.value), yes or BY_VALUES),
                (str(node.expr2.value), no or BY_VALUES)]
    return [("", "")]


def _listed(names: list[tuple[str, str]], most: int = 6) -> str:
    words = [f"{n} (if {w})" if w else n for n, w in names]
    more = len(words) - most
    if more > 1:
        return f"{', '.join(words[:most])} and {more} more"
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def _switch(states: list[tuple[str, str]], present: str, absent: str, unknown: str) -> str:
    """A sentence for a step that puts something there or takes it away."""
    words = {"present": present, "absent": absent}
    if any(s not in words for s, _ in states):
        return unknown
    if len(states) == 1:
        return words[states[0][0]] + "."
    states = sorted(states, key=lambda x: x[0] == "absent")
    other = words[states[1][0]]
    return f"{words[states[0][0]]} if {states[0][1]}; otherwise {other[0].lower()}{other[1:]}."


def _guard(r: Reader, body: dict) -> str:
    """What is asked first. The first of the three that is set counts, as in ``Command.check``."""
    always = "Nothing is asked first: it runs whenever this step applies."
    if body.get("creates"):
        return f"Skipped when {r.text(body['creates'])} exists."
    if body.get("unless"):
        return always if str(body["unless"]).strip() == "false" else "Skipped when the check below succeeds."
    if body.get("onlyif"):
        return always if str(body["onlyif"]).strip() == "true" else "Runs only when the check below succeeds."
    return "Nothing is asked first: it runs every time, and the drift check leaves it out."


def _requirement(body: dict) -> bool:
    """A command that says why and fails, and does nothing else: a condition the machine has to meet."""
    cmd = re.sub(r"\{\{.*?\}\}", "x", str(body.get("cmd") or "")).replace("\\\n", " ")
    return len(cmd) < 4000 and "$(" not in cmd and "`" not in cmd and bool(_ONLY_FAILS.fullmatch(cmd))


def _describe(r: Reader, kind: str, body: dict, label: str, images: dict[str, list[str]]) -> StepText:
    eff: list[dict[str, Any]] = []

    def add(kind_: str, name: str, does: str, when: str = "", **more: Any) -> None:
        eff.append({"kind": kind_, "name": name, "does": does, "when": when, **more})

    def switched(kind_: str, name: str, states: list[tuple[str, str]], there: str) -> None:
        for s, w in states:
            add(kind_, name, {"present": there, "absent": "removed"}.get(s, f"{there} or removed"), w,
                **({"switch": True} if len(states) == 2 else {}))

    if kind == "package":
        names, states = r.names(body.get("name")), _state(r, body.get("state"), "present")
        node = _pure(str(body.get("name") or ""))
        either = isinstance(node := _strip(node) if node else None, nodes.CondExpr) and len(names) == 2 and all(
            n for n, _ in names)  # one or the other, so one of them is there in any case
        for n, w in names:
            for s, sw in states:
                does = {"present": "installed", "absent": "removed"}.get(s, "installed or removed")
                add("package", n, does, both(sw, w), **({"either": True} if either and len(states) == 1 else {}),
                    **({"switch": True} if len(states) == 2 and not w else {}))
        one = len(names) == 1 and "‹" not in names[0][0]
        what = f"{'the package' if one else 'the packages'} {_listed(names)}"
        there = [s for s, _ in states] == ["present"]
        return StepText(_switch(states, f"Installs {what}", f"Removes {what}", f"Installs or removes {what}."),
                        "Asks dpkg what is installed and " + ("installs only what is missing." if there else
                                                               "acts only on what differs."), eff)
    if kind == "apt_repo":
        uri = r.text(body.get("uri") or "")
        add("repository", uri, "added")
        return StepText(f"Adds the package source {uri} with its signing key from {r.text(body.get('key_url') or '')}.",
                        "Skipped when the key and the same entry are there.", eff)
    if kind in ("file", "template"):
        dest, states = r.text(body.get("dest") or body.get("path") or ""), _state(r, body.get("state"), "present")
        switched("file", dest, states, "written")
        src = f" from the {kind} {r.text(body['src'])}" if body.get("src") else ""
        only_absent = [s for s, _ in states] == ["absent"]
        return StepText(_switch(states, f"Writes {dest}{src}", f"Removes {dest}", f"Writes or removes {dest}{src}."),
                        "Skipped when the file is not there." if only_absent else
                        "Compares content, owner and mode; written only when something differs.", eff)
    if kind == "directory":
        path = r.text(body.get("path") or "")
        add("folder", path, "created")
        return StepText(f"Creates the folder {path}.", "Skipped when it exists with this owner and mode.", eff)
    if kind == "line":
        path, line = r.text(body.get("path") or ""), r.text(body.get("line") or "")
        states = _state(r, body.get("state"), "present")
        for s, w in states:
            add("file", path, "a line is removed" if s == "absent" else "one line is set", w,
                **({"switch": True} if len(states) == 2 else {}))
        rest = ", in place of every line that matches a pattern" if body.get("regexp") else ""
        if [s for s, _ in states] == ["absent"] and body.get("regexp"):
            return StepText(f"Removes lines from {path} that match a pattern.", "Skipped when no line matches.", eff)
        return StepText(_switch(states, f"Sets the line “{line}” in {path}{rest}",
                                f"Removes the line “{line}” from {path}",
                                f"Sets or removes the line “{line}” in {path}."),
                        "Skipped when the file is like that already.", eff)
    if kind == "download":
        dest = r.text(body.get("dest") or "")
        add("file", dest, "downloaded")
        return StepText(f"Downloads {r.text(body.get('url') or '')} to {dest}.",
                        "Skipped when the file is there with the expected checksum; another download is refused."
                        if body.get("sha256") else "Skipped when the file is there. No checksum is compared.", eff)
    if kind == "service":
        name = r.text(body.get("name") or "")
        states, boot = _state(r, body.get("state"), "started"), body.get("enabled")
        now = {"started": "runs", "stopped": "stopped", "restarted": "restarted", "reloaded": "reloaded"}
        after = {True: ", starts at boot", False: ", does not start at boot"}.get(boot, "") \
            if isinstance(boot, bool) else ""
        for s, w in states:
            add("service", name, now.get(s, "state set") + after, w)
        verb = {"started": "Starts", "stopped": "Stops", "restarted": "Restarts", "reloaded": "Reloads"}
        s0 = states[0][0]
        if len(states) > 1 or s0 not in verb:
            return StepText(f"Sets whether the service {name} runs.", "Skipped when its state is right already.", eff)
        tail = {True: " and has it start at boot", False: " and keeps it from starting at boot"}.get(boot, "") \
            if isinstance(boot, bool) else ""
        return StepText(f"{verb[s0]} the service {name}{tail}.",
                        "Asks systemd; skipped when it is like that already." if s0 in ("started", "stopped")
                        else "Nothing is asked first: this happens every time the step runs.", eff)
    if kind == "user":
        names, groups = r.names(body.get("name")), r.names(body.get("groups"))
        in_groups = f"the group{'s' if len(groups) > 1 else ''} {_listed(groups)}" if groups else ""
        for n, w in names:
            add("user", n, f"in {in_groups}" if groups else "created", w)
        shell = " and this shell" if body.get("shell") else ""
        return StepText(f"Creates the user {_listed(names)}{f' and adds it to {in_groups}' if groups else ''}.",
                        f"Skipped when the user is there with these groups{shell}. Other groups are left alone.", eff)
    if kind == "command":
        cmd = str(body.get("cmd") or "")[:MAX_SOURCE // 4]  # the patterns below are not for a whole book
        if _requirement(body):
            add("requirement", label, "or the module stops")
            return StepText("Stops the module with a message. This step changes nothing: it is a condition to be met.",
                            _guard(r, body), eff)
        if _COMPOSE_UP.search(cmd):
            where = r.text(body.get("chdir") or "")
            for image in images.get(where) or [label]:
                add("container", image, "runs with Docker Compose")
            return StepText(f"Starts the containers of the Compose stack{f' in {where}' if where else ''}.",
                            _guard(r, body), eff)
        if _DOCKER_RUN.search(cmd):
            add("container", label, "runs with Docker")
            return StepText("Starts a container with Docker.", _guard(r, body), eff)
        add("command", label, "runs when needed" if any(body.get(k) for k in ("creates", "unless", "onlyif"))
            else "runs every time")
        lines = len([x for x in cmd.strip().splitlines() if x.strip()])
        return StepText("Runs a shell command." if lines <= 1 else f"Runs a shell script of {lines} lines.",
                        _guard(r, body), eff)
    return StepText("Proxer does not know this kind of step.", "")


def _private(body: dict) -> bool:
    """Whether the content is kept out of every report for sure (``File.sensitive``): not when a value decides."""
    flag, mode = body.get("sensitive"), body.get("mode")
    if flag and (flag is True or "{" not in str(flag)):
        return True
    try:
        return mode is not None and not _mode(mode, "0644") & 0o077
    except ValueError:  # an expression, or no mode at all
        return False


def _source(kind: str, body: dict, folder: Path | None) -> str | None:
    """The text of the template or file a step writes, as it is in the module (nothing filled in)."""
    from .modules import module_asset

    src = body.get("src")
    if folder is None or not src or kind not in ("file", "template") or "{{" in str(src):
        return None
    try:
        path = module_asset(folder, "templates" if kind == "template" else "files", src)
        return path.read_text() if path.is_file() and path.stat().st_size <= MAX_SOURCE else None
    except (OSError, ValueError):  # missing (lint says so), outside of the module, or not text
        return None


def _params(kind: str, body: dict) -> list[dict[str, Any]]:
    """The parameters as they are written, then the defaults that apply."""
    def text(v: Any) -> str:
        if isinstance(v, bool):
            return "yes" if v else "no"
        if isinstance(v, dict):
            return "\n".join(f"{k}={x}" for k, x in v.items())
        return ", ".join(map(str, v)) if isinstance(v, list | tuple) else str(v)

    given = [{"key": str(k), "value": text(v), "default": False} for k, v in body.items()]
    gone = body.get("state") == "absent"
    return given + [{"key": p["key"], "value": text(p["default"]), "default": True}
                    for p in STEP_SCHEMA.get(kind, {}).get("params", [])
                    if p["key"] not in body and p["default"] not in (None, False)
                    and not (gone and p["key"] in ("owner", "group", "mode", "update"))]


class Explainer:
    """The steps of one module in words. ``folder``: read templates and files too (what they contain and use)."""

    def __init__(self, mod: Module, folder: Path | None = None):
        from .modules import describe_step, step_kind

        self.mod, self.folder, self.known = mod, folder, list(mod.inputs)
        self._label, self._kind = describe_step, step_kind
        self.reader = Reader(mod)
        self.images: dict[str, list[str]] = {}  # folder of a compose file -> the images in it
        for raw in mod.steps:
            if isinstance(raw, dict):
                try:
                    self._prepare(raw)
                except Exception as e:  # noqa: BLE001 - the step stays without words
                    log.debug("module %s: a step could not be read (%s)", mod.id, type(e).__name__)

    def _prepare(self, raw: dict) -> None:
        """What later steps need to know of this one: its label, the images of a compose file."""
        mod = self.mod
        if raw.get("register"):
            self.reader.registered[str(raw["register"])] = self._label(raw)
        kind = self._kind(raw)
        body = raw.get(kind) if kind in ("file", "template") else None
        dest = self.reader.text(body.get("dest") or "") if isinstance(body, dict) else ""
        if re.search(r"compose[^/]*\.ya?ml$", dest):
            text = str(body.get("content") or _source(kind, body, Path(mod.path) if mod.path else None) or "")
            found = [self.reader.text(x) for x in dict.fromkeys(_IMAGE.findall(text))]
            self.images[dest.rpartition("/")[0]] = [_mark(f"every service in {self.reader.text(text)}")] \
                if _pure(text) else found

    def _loop(self, raw: dict) -> tuple[list[str], str]:
        """What ``item`` stands for: every entry of a short literal list, else one name for all of them."""
        if "loop" not in raw:
            return [""], ""
        loop = raw["loop"]
        if isinstance(loop, list) and len(loop) <= MAX_LOOP and all(isinstance(x, str | int) for x in loop):
            return [str(x) for x in loop], ", ".join(map(str, loop))
        for source, one in (("vm.data_disks", "data disk"), ("vm.filesystems", "partition")):
            if source in str(loop):
                return [_mark(f"every {one}")], f"every {one} of the machine"
        found = dict.fromkeys(n for n, _ in self.reader.names(loop))
        words = " or ".join(n.replace("‹from ", "‹") for n in found if n != UNKNOWN)
        return [_mark(words or "entry")], f"every entry of {words}" if words else "every entry"

    def step(self, raw: dict) -> dict[str, Any]:
        """The fields a step gets on top of ``step_info``. A step nobody could foresee stays without words: it must not
        take the other modules of a list with it."""
        try:
            return self._step(raw)
        except Exception as e:  # noqa: BLE001 - see above
            log.debug("module %s: a step could not be explained (%s)", self.mod.id, type(e).__name__)
            when = "`" + " ".join(str(raw["when"]).split()).replace("`", "'") + "`" if "when" in raw else ""
            kind = self._kind(raw)
            body = raw.get(kind) if kind else None
            return {"text": "This step could not be put into words.", "check": "", "when_text": when,
                    "when_clear": False, "each": "", "effects": [], "source": None, "inputs": [], "sensitive": False,
                    "params": [{"key": str(k), "value": str(v), "default": False} for k, v in body.items()]
                    if isinstance(body, dict) else []}

    def _step(self, raw: dict) -> dict[str, Any]:
        kind = self._kind(raw)
        body = raw.get(kind) if kind else None
        body = body if isinstance(body, dict) else {}
        when, clear = self.reader.when(raw["when"]) if "when" in raw else ("", True)
        items, each = self._loop(raw)
        label, effects = _short((self._label(raw).splitlines() or [""])[0]), []
        for it in items:
            self.reader.item = it or "‹entry›"
            told = _describe(self.reader, kind, body, label, self.images)
            effects += told.effects
        if len(items) != 1:  # the sentence speaks of all of them
            self.reader.item = "‹entry›"
            told = _describe(self.reader, kind, body, label, self.images)
        if not items:
            told = StepText("Does nothing: the list it goes through is empty.", told.check)
        # one expression picks the state: the two effects are the two sides of it
        switch = [e.pop("switch", False) for e in effects]
        if switch == [True, True] and "when" not in raw and effects[0]["name"] == effects[1]["name"]:
            here, gone = sorted(effects, key=lambda e: e["does"] in ("removed", "a line is removed"))
            effects = [{**here, "otherwise": gone["does"]}]
        for e in effects:
            e["when"] = both(when, e["when"])
            if when:
                e.pop("either", None)
        source = _source(kind, body, self.folder)
        reads = inputs_read([body, _expr(raw.get("when", "")), raw.get("loop"), source or ""], self.known)
        return {"text": told.text, "check": told.check, "when_text": when, "when_clear": clear,
                "each": each, "effects": effects, "params": _params(kind, body), "source": source, "inputs": reads,
                "sensitive": kind in ("file", "template") and _private(body)}

    def handler(self, raw: dict) -> dict[str, Any]:
        """A handler in words: it waits for a step that names it."""
        out = self.step(raw)
        after = self._after(raw)
        if after and self._kind(raw) == "command":
            verbs = {"reloaded": "Reloads", "restarted": "Restarts"}
            what = "; ".join(f"{verbs[does.split()[0]]} the service {name}" for name, does in after)
            out["text"] = f"{what}, with a shell command."
        out["check"] = "Runs once at the end of the module, only when a step that names it changed something."
        return out

    def sum(self) -> list[dict[str, Any]]:
        """Everything the module changes, each thing once, with the numbers of the steps that do it."""
        out: dict[tuple, dict[str, Any]] = {}
        for n, raw in enumerate(self.mod.steps, 1):
            if isinstance(raw, dict):
                for e in self.step(raw)["effects"]:
                    key = (e["kind"], e["name"], e["does"], e["when"], e.get("otherwise"))
                    hit = out.setdefault(key, {**e, "steps": []})
                    if n not in hit["steps"]:
                        hit["steps"].append(n)
        for raw in self.mod.handlers.values():
            for name, does in self._after(raw) if isinstance(raw, dict) else []:
                own = next((e for e in out.values() if e["kind"] == "service" and e["name"].removesuffix(".service")
                            == name.removesuffix(".service") and not e["when"]), None)
                if own is None:
                    out.setdefault(("service", name, does), {"kind": "service", "name": name, "does": does, "when": "",
                                                             "steps": []})
                elif does not in own["does"]:
                    own["does"] += f", {does}"
        return list(out.values())

    def _after(self, raw: dict) -> list[tuple[str, str]]:
        """The services a handler restarts or reloads."""
        try:
            return self._restarts(raw)
        except Exception as e:  # noqa: BLE001 - the handler is left out
            log.debug("module %s: a handler could not be read (%s)", self.mod.id, type(e).__name__)
            return []

    def _restarts(self, raw: dict) -> list[tuple[str, str]]:
        kind = self._kind(raw)
        body = raw.get(kind) if kind in ("service", "command") else None
        if not isinstance(body, dict):
            return []
        if kind == "service":
            state = str(body.get("state") or "started")
            return [(self.reader.text(body.get("name") or ""), f"{state} after a change")] \
                if state in ("restarted", "reloaded") and "loop" not in raw else []
        return [(name, f"{'reloaded' if 'reload' in verb else 'restarted'} after a change")
                for verb, name in _SYSTEMCTL.findall(str(body.get("cmd") or ""))]


def input_use(mod: Module, steps: list[dict], handlers: dict[str, dict]) -> dict[str, dict[str, Any]]:
    """Per input, where it goes: the numbers of the steps, the handlers, the service checks, the removal."""
    known = list(mod.inputs)

    def reads(raw: Any) -> list[str]:
        return inputs_read([raw, _expr(raw.get("when", ""))], known) if isinstance(raw, dict) else []

    checks = [(str(c.get("name") or next(iter(c), "check")), reads(c)) for c in mod.checks if isinstance(c, dict)]
    gone = {k for raw in mod.remove for k in reads(raw)}
    return {k: {"steps": [n for n, s in enumerate(steps, 1) if k in s["inputs"]],
                "handlers": [h for h, s in handlers.items() if k in s["inputs"]],
                "checks": [name for name, used in checks if k in used],
                "remove": k in gone} for k in known}
