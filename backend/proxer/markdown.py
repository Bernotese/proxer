"""Writes Markdown for Obsidian out of text that nobody checked: names and descriptions of the workspace.

Every value goes through ``Marks``, which escapes it and marks where it came from with two private characters around
it. So the finished page can still be asked which of its words are somebody's own (``spans``), and ``bare`` takes the
marks out again. Nothing in here knows what a page is about.
"""
from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable, Sequence

from .pagesecrets import clean

TEXT, NAME, END = "\ue000", "\ue001", "\ue002"  # ``clean`` takes private characters out of every value
SPAN_RE = re.compile(f"([{TEXT}{NAME}])([^{END}]*){END}")
# Punctuation that means something in Markdown or in Obsidian (#tag, ==mark==, %%comment%%, $math$, ^block)
SPECIAL_RE = re.compile(r"([\\`*_\[\]#|~=$%^!{}])")
USERINFO_RE = re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s?#]*@")
URL_RE = re.compile(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?(/[A-Za-z0-9._~/%+-]*)?")
# File names no Windows takes, whatever follows the dot
RESERVED = {"con", "prn", "aux", "nul", *(f"{d}{i}" for d in ("com", "lpt") for i in range(10))}


def tidy(value: object) -> str:
    """One clean line, without the login in an address."""
    return USERINFO_RE.sub(r"\1", clean(str(value)))


def escape(value: str) -> str:
    """Plain words in Markdown, also inside a table. What starts a list or a quote does not when it starts a line."""
    out = SPECIAL_RE.sub(r"\\\1", value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"^([-+]|\d+[.)](?=\s|$))", lambda m: m[1][:-1] + "\\" + m[1][-1], out)


def text(value: object) -> str:
    """Somebody's own words."""
    v = tidy(value)
    return f"{TEXT}{escape(v)}{END}" if v else ""


def name(value: object) -> str:
    """A name, an address, a number: something with a form of its own."""
    v = tidy(value)
    return f"{NAME}{escape(v)}{END}" if v else ""


def code(value: object) -> str:
    """The same in the letters of code. Dataview runs code that starts with = or $=, so that is written as words."""
    v = tidy(value)
    if not v or "`" in v or v.startswith(("=", "$=")):
        return name(v)
    return f"`{NAME}{v}{END}`"


def link(path: str, shown: str, free: bool = False) -> str:
    """A wikilink with the full path; ``table`` escapes its pipe. ``free``: ``shown`` is somebody's own words.
    Inside a wikilink there is no escaping, so what would end it is replaced."""
    v = tidy(shown).translate(str.maketrans("[]|<>`\\", "()/‹›'/"))
    v = re.sub(r"([%=$])(?=\1)", r"\1 ", v)  # two of them would start a comment, a mark or a formula
    return f"[[{path}|{TEXT if free else NAME}{v or path.rsplit('/', 1)[-1]}{END}]]"


def url(address: str, shown: str) -> str:
    """A link to a web page; only the words for an address that is not plainly one."""
    a = tidy(address)
    return f"[{shown}](<{TEXT}{a}{END}>)" if URL_RE.fullmatch(a) else shown


def table(head: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    """No line at all without rows. A column that is empty in every row is left out. A pipe in a cell (of a wikilink, in
    code) is escaped here, and only here: outside of a table the backslash would be part of the link."""
    rows = [[re.sub(r"(?<!\\)\|", r"\|", c) for c in r] for r in rows]
    if not rows:
        return []
    keep = [i for i in range(len(head)) if any(r[i] for r in rows)]
    line = "| {} |".format
    return [line(" | ".join(head[i] for i in keep)), line(" | ".join("---" for _ in keep)),
            *(line(" | ".join(r[i] for i in keep)) for r in rows), ""]


def front_matter(values: dict[str, object]) -> list[str]:
    """Properties: a text or a list of texts, always in quotes, so that no value is read as something else."""
    def put(v: object) -> str:
        v = tidy(v).replace("[[", "[ [")  # Obsidian makes a link of it here as well
        return f'"{NAME}{json.dumps(v, ensure_ascii=False)[1:-1]}{END}"'

    out = ["---"]
    for k, v in values.items():
        if isinstance(v, list | tuple):
            out += [f"{k}:", *(f"  - {put(x)}" for x in v)] if v else []
        elif isinstance(v, bool | int):
            out.append(f"{k}: {json.dumps(v)}")
        elif v:
            out.append(f"{k}: {put(v)}")
    return [*out, "---", ""]


def label(value: object, free: bool = False) -> str:
    """The text of a box in a Mermaid diagram: what is no letter, digit or harmless sign becomes its code."""
    v = re.sub(r"[^\w .:/()-]", lambda m: f"#{ord(m[0])};", tidy(value))
    return f'"{TEXT if free else NAME}{v}{END}"'


def spans(page: str) -> list[tuple[bool, str]]:
    """What is not ours on a page, as it was before the escaping: (somebody's own words?, value)."""
    return [(m[1] == TEXT, plain(m[2])) for m in SPAN_RE.finditer(page)]


def ours(page: str) -> str:
    """The rest of the page."""
    return plain(SPAN_RE.sub(" ", page))


def plain(escaped: str) -> str:
    out = re.sub(r"(?<!\\)#(\d+);", lambda m: chr(int(m[1])), escaped)
    return html.unescape(re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", out))


def bare(page: str) -> str:
    return re.sub(f"[{TEXT}{NAME}{END}]", "", page)


def file_names(idents: Iterable[str]) -> dict[str, str]:
    """A file name (without .md) for each id, valid on every system and in a link, and different also where upper and
    lower case are the same. An id that is one already keeps it."""
    out: dict[str, str] = {}
    taken: set[str] = set()
    todo = []
    for i in sorted(set(idents)):
        if re.fullmatch(r"[a-z0-9]([a-z0-9_-]*[a-z0-9])?", i) and i not in RESERVED:
            out[i] = i
            taken.add(i)
        else:
            todo.append(i)
    for i in todo:
        base = re.sub(r"[^A-Za-z0-9_-]+", "-", i).strip("-_ ")[:80] or "page"
        if base.lower() in RESERVED:
            base += "-page"
        n, found = 1, base
        while found.lower() in taken:
            n += 1
            found = f"{base}-{n}"
        out[i] = found
        taken.add(found.lower())
    return out
