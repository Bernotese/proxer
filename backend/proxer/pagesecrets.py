"""Finds values of the secret store in text that is about to leave Proxer as documentation (documentation.py).

The pages are built from an allow list of fields, so a secret gets there only when somebody wrote it into a free text
or a name. This is the check behind it. It answers with the names of the entries, never with a value.

A name (of a machine, a domain, a path) may equal a stored value by chance: people keep user names in the store, and
short words such as ``media``. There a value counts only when it does not look like such a word. In a free text every
value counts.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import unicodedata
from collections.abc import Collection, Iterable
from typing import Any, NamedTuple
from urllib.parse import parse_qsl, quote, quote_plus, unquote, urlsplit

from .engine.modules import MIN_MASKED

SHORT = 8  # a shorter value counts only as a word of its own, and with its upper and lower case
LONG_LINE = 16  # a line of a key or certificate, or a part of a stored URL, that counts on its own
PUBLIC_FIELDS = {"username", "user", "login", "public_key", "certificate", "cert", "chain", "fullchain", "ca"}
# what a name has in common with a stored value by chance: words such as media or web-01, a DNS name, an address
WORD_RE = re.compile(r"[a-z]+\d{0,3}([.-][a-z]+\d{0,3})*|\d{1,3}(\.\d{1,3}){3}")

# the same with paths, ports and plain numbers: a name that is a stored value as a whole, such as /mnt/tank/media
PLAIN_RE = re.compile(r"[^a-z0-9]*([a-z]+\d{0,3}|\d+)([^a-z0-9]+([a-z]+\d{0,3}|\d+))*[^a-z0-9]*")


class Needle(NamedTuple):
    text: str
    entry: str
    word: re.Pattern[str] | None  # for a short value


def clean(text: str) -> str:
    """One line without control, direction and private characters: nothing hides in it and nothing breaks a page."""
    kept = (" " if c.isspace() or unicodedata.category(c) == "Cc" else c for c in unicodedata.normalize("NFC", text)
            if c.isspace() or unicodedata.category(c) not in ("Cf", "Co", "Cs", "Cn"))
    return " ".join("".join(kept).split())


def _forms(value: str) -> set[str]:
    """The value as it may be written: as it is, in a URL, in JSON, in hex and inside base64."""
    out = {value, quote(value, safe=""), quote(value), quote_plus(value), unquote(value), json.dumps(value)[1:-1]}
    if len(value) >= SHORT:
        raw = value.encode()
        out |= {binascii.hexlify(raw).decode()}
        for skip in range(3):  # base64 of a longer text looks different by where the value starts in it
            part = raw[(3 - skip) % 3:]
            part = part[:len(part) // 3 * 3]
            if len(part) >= 6:
                out |= {base64.b64encode(part).decode(), base64.urlsafe_b64encode(part).decode()}
    return {clean(x) for x in out}


def _parts(entry: dict[str, Any]) -> Iterable[str]:
    """What of an entry is secret: its value (not a certificate, which is public) and its fields."""
    values = [v for k, v in (entry.get("fields") or {}).items() if k not in PUBLIC_FIELDS]
    if entry.get("kind") != "certificate" or "PRIVATE KEY" in entry["value"]:
        values.append(entry["value"])
    for v in values:
        yield v
        lines = [ln.strip() for ln in v.splitlines()]
        if len(lines) > 1:
            yield from (ln for ln in lines if len(ln) >= LONG_LINE and not ln.startswith("-----"))
        if "://" in v:  # a webhook: the token in its path is what counts
            try:
                u = urlsplit(v.strip())
                pieces = [u.password or "", *u.path.split("/"), *(x for _, x in parse_qsl(u.query))]
            except ValueError:
                continue
            yield from (p for i, p in enumerate(pieces) if len(p) >= (MIN_MASKED if i == 0 else LONG_LINE))


class SecretCheck:
    """``entries``: the entries of the store with their values; ``names``: words that are no secret anywhere, the user
    names Proxer logs in with."""

    def __init__(self, entries: Iterable[dict[str, Any]], names: Collection[str] = ()):
        harmless = {n.casefold() for n in names}
        found: set[tuple[str, str]] = set()
        for e in entries:
            for part in _parts(e):
                if len(clean(part)) >= MIN_MASKED and clean(part).casefold() not in harmless:
                    found |= {(f, e["name"]) for f in _forms(part) if len(f) >= MIN_MASKED}
        self.needles = [Needle(t, n, re.compile(rf"(?<![^\W_]){re.escape(t)}(?![^\W_])")) if len(t) < SHORT
                        else Needle(t.casefold(), n, None) for t, n in sorted(found)]

    def text(self, text: str) -> set[str]:
        """The entries whose value stands in a free text."""
        low = text.casefold()
        return {n.entry for n in self.needles if (n.word.search(text) if n.word else n.text in low)}

    def name(self, text: str) -> set[str]:
        """The same for a name: one that has plain words in common with a value, or is one of plain words as a whole, is
        chance. One that looks made up is not."""
        low = text.casefold()
        words = set(re.split(r"[^a-z0-9]+", low)) | {low}
        return {n.entry for n in self.needles
                if (n.word.search(text) if n.word else n.text in low)
                and not (n.text.casefold() == low and PLAIN_RE.fullmatch(low))
                and not (WORD_RE.fullmatch(n.text.casefold()) and _in_words(n.text.casefold(), words, low))}

    def page(self, text: str) -> set[str]:
        """The same for a whole page, whose own words ("Virtual machine", "backup") are no hit: the last look."""
        low = text.casefold()
        return {n.entry for n in self.needles if not n.word and n.text in low and re.search(r"[^a-z -]", n.text)}


def _in_words(value: str, words: set[str], low: str) -> bool:
    """Whether the value is one or several whole words of the name."""
    return value in words or bool(re.search(rf"(?<![a-z0-9]){re.escape(value)}(?![a-z0-9])", low))
