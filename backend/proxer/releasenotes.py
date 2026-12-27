"""The text of a GitHub release as plain data: its sections, and what it says about breaking changes.

Two kinds of text are read: the list GitHub writes itself (``--generate-notes``; .github/release.yml puts pull requests
with the label ``breaking-change`` into a section "Breaking changes") and one a person wrote. Everything comes back as
text without markup, to be shown as text. What is in a section about breaking changes and cannot be read as text is
still reported: a section that is there is never taken for "none".
"""
from __future__ import annotations

import re
from typing import Any

HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*$")
ITEM = re.compile(r"^(\s*)(?:[*+-]|\d+[.)])\s+(.*)$")
BREAKING = re.compile(r"\bbreaking\b", re.I)
# "Breaking: ..." or "**Breaking change** ..." at the start of a line in any other section
FENCE = re.compile(r"\s*(`{3,}|~{3,})(.*)$")
BREAKING_ITEM = re.compile(r"^breaking(\s+changes?\b|(?=\s*[:!–-]))[\s:!–-]*", re.I)
BOLD_LINE = re.compile(r"^(\*\*|__)([^*_]+)\1\s*:?$")  # used like a heading
BOLD = 7  # its level: below every real heading
NOTHING = re.compile(r"(none|nothing|n/a|-|(there are )?no( known| new)? breaking changes?)"
                     r"( in this (release|version))?[.!]?", re.I)
CREDIT = re.compile(r"\s+by @\S+(\s+in https?://\S+)?\s*$")
MAX_SECTIONS, MAX_ITEMS, MAX_TEXT = 30, 100, 2000
NOT_READ = "This release has a section on breaking changes that cannot be shown here in full. Read the release notes."


def plain(text: str) -> str:
    """A piece of Markdown as text: links keep their words, marks go."""
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"</?[A-Za-z][^<>]*>", "", text)
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*([^*\s][^*]*?)\*(?![\w*])", r"\1", text)
    return " ".join(text.replace("`", "").split())


def parse(body: str) -> dict[str, Any]:
    """``sections``: [{title, items: [{text, item}]}] in their order, without the one about breaking changes and
    without GitHub's footer (``item``: a list item, else a paragraph). ``breaking``: what the text says about breaking
    changes, [] when it names none."""
    body = re.sub(r"<!--.*?-->", "", body or "", flags=re.S)
    sections: list[dict[str, Any]] = []
    breaking: list[str] = []
    current: dict[str, Any] = {"title": "", "items": [], "breaking": False}
    level = 0  # of the heading that opened a section about breaking changes; 0 = not in one
    fresh = True  # the next line starts a paragraph of its own
    code = ""  # the fence that opened a code block; "" = not in one
    more = False  # there is more about breaking changes than is shown

    def close() -> None:
        nonlocal more
        if current["breaking"]:
            breaking.extend(i["text"] for i in current["items"] if not NOTHING.fullmatch(i["text"]))
            more = more or not current["items"]
        elif current["items"]:
            sections.append({"title": current["title"], "items": current["items"]})

    for line in body.splitlines():
        fence = FENCE.match(line)
        if fence and not code:
            code, fresh = fence[1], True
            continue
        if fence and fence[1].startswith(code) and not fence[2].strip():  # the same mark, at least as long
            code, fresh = "", True
            continue
        head = None if code else HEADING.match(line.strip())
        bold = None if code or head else BOLD_LINE.match(line.strip())
        if head or bold and (level == BOLD or BREAKING.search(bold[2])):
            depth, title = (len(head[1]), plain(head[2])) if head else (BOLD, plain(bold[2]).rstrip(": "))
            if level and depth > level:  # a part of the section about breaking changes
                current["items"].append({"text": title, "item": False})
                fresh = True
                continue
            close()
            about = bool(BREAKING.search(title)) and not re.match(r"(no|non|not)\b", title, re.I)
            level = depth if about else 0
            current, fresh = {"title": title, "items": [], "breaking": about}, True
            continue
        text = plain(line)
        if not text or re.fullmatch(r"[-*_=|: ]+", text):
            fresh = True
            continue
        if text.startswith("Full Changelog"):
            continue
        item = None if code else ITEM.match(line)
        if item:
            text = plain(CREDIT.sub("", item[2]))
            if not text:
                continue
            current["items"].append({"text": text, "item": True})
        elif fresh or code or not current["items"]:
            current["items"].append({"text": text, "item": False})
        else:  # the paragraph or the item goes on
            last = current["items"][-1]
            last["text"] = f"{last['text']} {text}"
        fresh = bool(code)
    close()
    for s in sections:
        breaking.extend(i["text"] for i in s["items"] if (m := BREAKING_ITEM.match(i["text"]))
                        and not NOTHING.fullmatch(i["text"][m.end():]) and i["text"] not in breaking)
    # the limits come last: what they cut off from the breaking changes is said
    more = more or len(breaking) > MAX_ITEMS or any(len(t) > MAX_TEXT for t in breaking)
    return {"sections": [{"title": s["title"][:MAX_TEXT],
                          "items": [{**i, "text": i["text"][:MAX_TEXT]} for i in s["items"][:MAX_ITEMS]]}
                         for s in sections[:MAX_SECTIONS]],
            "breaking": [t[:MAX_TEXT] for t in breaking[:MAX_ITEMS]] + ([NOT_READ] if more else [])}
