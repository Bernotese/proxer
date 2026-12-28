"""Secrets out of whatever a run logs or keeps, however a command wrote them."""
from __future__ import annotations

import base64
import html
import json
import shlex
import textwrap
from urllib.parse import quote, quote_plus

import pytest

from proxer.engine.masking import HIDDEN, Masks

PASSWORD = "p@ss w'rd&\"<é>/1"
KEY = "\n".join(["-----BEGIN KEY-----", *(f"{i}abcdefghijklmnopqrstuvwxyz+/{i}" * 2 for i in range(6)), "short==",
                 "-----END KEY-----", ""])


@pytest.mark.parametrize("written", [
    PASSWORD, shlex.quote(PASSWORD), quote(PASSWORD), quote(PASSWORD, safe=""), quote_plus(PASSWORD),
    json.dumps(PASSWORD), json.dumps(PASSWORD, ensure_ascii=False), html.escape(PASSWORD), PASSWORD.encode().hex(),
    PASSWORD.encode().hex().upper(),
])
def test_quoted_escaped_and_encoded(written):
    out = Masks([PASSWORD]).text(f"before {written} after")
    assert HIDDEN in out and out.startswith("before ") and out.endswith(" after")
    assert written.strip("'\"") not in out


@pytest.mark.parametrize("before", ["", "a", "ab", "user:", "admin:x"])
@pytest.mark.parametrize("code", [base64.b64encode, base64.urlsafe_b64encode])
def test_inside_base64(before, code):
    """Basic auth and Docker's config.json: the value stands anywhere in the encoded text."""
    text = code(f"{before}{PASSWORD}\n".encode()).decode()
    out = Masks([PASSWORD]).text(f"Authorization: Basic {text}")
    assert HIDDEN in out
    left = out.removeprefix("Authorization: Basic ").replace(HIDDEN, "")
    assert len(left) <= len(text) - len(PASSWORD.encode()) * 8 // 6 + 2


@pytest.mark.parametrize("width", [20, 60, 64, 76])
@pytest.mark.parametrize("coded", [base64.b64encode(b"some: head\n" + KEY.encode() + b"tail").decode(),
                                   KEY.encode().hex()])
def test_wrapped_over_lines(width, coded):
    text = "\n".join(textwrap.wrap(coded, width))
    out = Masks([KEY]).text(f"$ base64 key\n{text}\n$ next command\n")
    assert out == f"$ base64 key\n{HIDDEN}\n$ next command\n"
    # and while it is still being printed: no line of it alone
    middle = text.splitlines()[3]
    assert middle not in Masks([KEY]).text(f"x\n{middle}\ny\n")


def test_values_with_several_lines():
    m = Masks([KEY])
    assert m.text(f"a\n{KEY}b") == f"a\n{HIDDEN}b"
    assert m.text("a\n" + KEY.strip()) == f"a\n{HIDDEN}"
    assert m.text(json.dumps({"key": KEY})) == f'{{"key": "{HIDDEN}"}}'
    indented = textwrap.indent(KEY, "    ")  # each longer line by itself
    assert not any(ln in m.text(indented) for ln in KEY.splitlines() if len(ln) >= 16)
    lines = KEY.splitlines(keepends=True)
    assert m.unfinished("a\n" + "".join(lines[:3])) == "a\n"
    assert m.unfinished("a\nb\n") == "a\nb\n"


def test_the_first_values_get_the_same_care_as_later_ones():
    late = Masks()
    late.add(KEY)
    line = KEY.splitlines()[2]
    assert Masks([KEY]).text(line) == late.text(line) == HIDDEN


def test_what_is_no_secret_stays():
    m = Masks([PASSWORD, KEY, "", None, "   "])
    text = "Reading package lists...\nabcdefghijklmnopqrstuvwxyz0123456789\ndone\n" + "a" * 64 + "\n" + "b" * 64 + "\n"
    assert m.text(text) == text and not m.weak
    assert Masks(["abc"]).weak and Masks([42]).weak and Masks(["abc"]).text("abc") == "abc"
    assert m.any({"a": [PASSWORD, 3], "b": {"c": PASSWORD}}) == {"a": [HIDDEN, 3], "b": {"c": HIDDEN}}
