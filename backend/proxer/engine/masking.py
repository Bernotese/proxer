"""Secrets out of a text, however a command may have written them: as they are, quoted, escaped, in base64 or hex, on
one line or wrapped over several. Whatever a run logs or keeps goes through here before it is saved or shown."""
from __future__ import annotations

import base64
import html
import json
import re
import shlex
from collections.abc import Iterable
from urllib.parse import quote, quote_plus

HIDDEN = "••••"
MIN_MASKED = 4  # a shorter value is part of too many words
MIN_LINE = 16  # of a value with several lines: a line this long is hidden on its own too
# Lines of nothing but base64 or hex, one after the other: a long value that was wrapped.
_BLOCK = re.compile(r"(?:^[ \t]*[A-Za-z0-9+/_-]{16,}={0,2}[ \t]*\r?\n)*"
                    r"^[ \t]*[A-Za-z0-9+/_-]{4,}={0,2}[ \t]*\r?$", re.M)


def _base64(raw: bytes) -> set[str]:
    """The value inside base64 text, wherever it starts there: only the characters that depend on nothing else."""
    out = set()
    for before in range(3):
        code = base64.b64encode(b"\0" * before + raw).decode()
        code = code[-(-before * 8 // 6):(before + len(raw)) * 8 // 6]
        out |= {code, code.replace("+", "-").replace("/", "_")}
    return out


def _encoded(value: str) -> set[str]:
    raw = value.encode(errors="surrogatepass")
    return {*_base64(raw), raw.hex(), raw.hex().upper()}


def _written(value: str) -> set[str]:
    """The value as a shell, a URL, JSON or HTML holds it."""
    safe = value.encode(errors="replace").decode()
    shell = shlex.quote(value)
    return {value, shell[1:-1] if shell != value else value, quote(safe, safe=""), quote(safe), quote_plus(safe),
            json.dumps(value)[1:-1],
            json.dumps(value, ensure_ascii=False)[1:-1], html.escape(value)}


class Masks:
    """The values to hide in one run. ``weak``: one of them is too short to be found, so a text that may hold it (a
    command, its output) is not to be kept at all."""

    def __init__(self, values: Iterable[object] = ()):
        self.values: set[str] = set()
        self.weak = False
        self._plain: list[str] = []
        self._codes: list[str] = []
        self.add(*values)

    def add(self, *values: object) -> None:
        texts = {str(v) for v in values if v is not None and str(v).strip()}
        self.weak = self.weak or any(len(t) < MIN_MASKED for t in texts)
        new = {t for t in texts if len(t) >= MIN_MASKED} - self.values
        if not new:
            return
        self.values |= new
        plain, codes = set(self._plain), set(self._codes)
        for v in new:
            # a file is often read without the line break at its end
            for one in {v, v.strip()}:
                if len(one) >= MIN_MASKED:
                    plain |= _written(one)
                    codes |= {c for c in _encoded(one) if len(c) > MIN_MASKED}
            if "\n" in v:
                for line in (ln.strip() for ln in v.splitlines()):
                    if len(line) >= MIN_LINE:
                        plain |= _written(line)
        self._plain = sorted(plain, key=len, reverse=True)
        self._codes = sorted(codes, key=len, reverse=True)

    def text(self, text: str) -> str:
        for x in self._plain:
            if x in text:
                text = text.replace(x, HIDDEN)
        for x in self._codes:
            if x in text:
                text = text.replace(x, HIDDEN)
        return _BLOCK.sub(self._block, text) if "\n" in text and self._codes else text

    def unfinished(self, text: str) -> str:
        """``text`` without the first lines of a value with several lines at its end: the rest may still come."""
        for v in self.values:
            lines = v.splitlines(keepends=True) if "\n" in v else []
            for n in range(len(lines) - 1, 0, -1):
                if text.endswith(start := "".join(lines[:n])):
                    return text[:-len(start)]
        return text

    def _block(self, m: re.Match) -> str:
        """A block that holds a value over several lines, or a line that is a piece of one, goes as a whole."""
        lines = m[0].split()
        if len(lines) == 1 and len(lines[0]) < MIN_LINE:
            return m[0]
        joined = "".join(lines)
        if any(c in joined for c in self._codes) or any(
                len(ln) >= MIN_LINE and ln.rstrip("=") in c for ln in lines for c in self._codes):
            return HIDDEN + ("\r" if m[0].endswith("\r") else "")
        return m[0]

    def any(self, v: object) -> object:
        """``v`` with every text in it masked: in dicts and lists too."""
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, dict):
            return {k: self.any(x) for k, x in v.items()}
        if isinstance(v, list):
            return [self.any(x) for x in v]
        return v
