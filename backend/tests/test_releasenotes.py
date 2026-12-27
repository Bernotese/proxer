"""Release texts as data (proxer/releasenotes.py), above all: breaking changes are never lost."""
from __future__ import annotations

import pytest

from proxer.releasenotes import NOT_READ, parse

GENERATED = """<!-- Release notes generated using configuration in .github/release.yml at v1.0.0 -->

## What's Changed
### Breaking changes
* Drop Proxmox VE 8 by @someone in https://github.com/x/y/pull/1
* Tokens: `write` no longer `delete`s by @someone in https://github.com/x/y/pull/2
### Changes
* A new page by @someone in https://github.com/x/y/pull/3

## New Contributors
* @someone made their first contribution in https://github.com/x/y/pull/3

**Full Changelog**: https://github.com/x/y/compare/v0.9.0...v1.0.0
"""


def test_the_list_github_writes():
    got = parse(GENERATED)
    assert got["breaking"] == ["Drop Proxmox VE 8", "Tokens: write no longer deletes"]
    assert got["sections"][0] == {"title": "Changes", "items": [{"text": "A new page", "item": True}]}


def test_a_text_a_person_wrote():
    got = parse("""## New

**One way.** The page [Rollout](https://x.example/y) has
one button.

- *Bookmarks* keep working
  over two lines

## Breaking changes

The API answers differently.
Scripts need a change.

### Who is affected

1. Whoever uses `GET /api/x`

## Good to know
Nothing <script>alert(1)</script> else
""")
    assert [s["title"] for s in got["sections"]] == ["New", "Good to know"]
    assert got["sections"][0]["items"] == [
        {"text": "One way. The page Rollout has one button.", "item": False},
        {"text": "Bookmarks keep working over two lines", "item": True}]
    assert got["breaking"] == ["The API answers differently. Scripts need a change.", "Who is affected",
                               "Whoever uses GET /api/x"]


@pytest.mark.parametrize("body", [
    "", "## New\n- A page", "## Breaking changes\nNone.", "## Breaking changes\n- No breaking changes\n\n## New\n- x",
    "## No breaking changes\n- x", "- Breaking changes: none", "- Shows breaking changes before an update"])
def test_none(body: str):
    assert parse(body)["breaking"] == []


@pytest.mark.parametrize(("body", "found"), [
    ("## ⚠️ BREAKING CHANGES\n- x", ["x"]),
    ("**Breaking changes**\n- x\n- y\n\n## New\n- z", ["x", "y"]),
    ("Breaking changes\n----------------\n- x", ["Breaking changes"]),
    ("## Fixed\n- **Breaking:** the port is another one", ["Breaking: the port is another one"]),
    ("## Breaking changes\n```\nold: 1\nnew: 2\n```", ["old: 1", "new: 2"]),
    ("## Breaking changes\n![table](https://x.example/t.png)", ["table"]),
    ("## Breaking changes\n\n## New\n- x", [NOT_READ]),  # a section without a word is still one
    ("## Breaking changes\n![](https://x.example/t.png)\n## New", [NOT_READ])])
def test_some(body: str, found: list[str]):
    assert parse(body)["breaking"] == found


def test_nothing_is_cut_off_silently():
    got = parse("## Breaking changes\n" + "\n".join(f"- change {i}" for i in range(150)))
    assert len(got["breaking"]) == 101 and got["breaking"][-1] == NOT_READ
    # neither a long text, nor one that stands where the page shows no more
    got = parse("## Breaking changes\n- " + "word " * 1000 + "at last: do this")
    assert len(got["breaking"][0]) == 2000 and got["breaking"][1] == NOT_READ
    got = parse("## Changes\n" + "\n".join(f"- change {i}" for i in range(150)) + "\n- Breaking: the port")
    assert len(got["sections"][0]["items"]) == 100 and got["breaking"] == ["Breaking: the port"]
    got = parse("\n".join(f"## Part {i}\n- x" for i in range(40)) + "\n- Breaking: the port")
    assert len(got["sections"]) == 30 and got["breaking"] == ["Breaking: the port"]


def test_a_code_block_ends_with_its_own_mark():
    got = parse("## Changes\n~~~\n```\n## Breaking changes\n~~~\n- x\n\n````\n```\n## Breaking changes\n````\n- y")
    assert got["breaking"] == [] and len(got["sections"]) == 1
    assert [i["text"] for i in got["sections"][0]["items"] if i["item"]] == ["x", "y"]
