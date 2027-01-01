"""The opening of the daily summary, written by the model from the facts of summary.brief(). The prompt is the one it
was trained with. What it writes is checked against the facts; an opening that names a number or a machine that is not
in them, that calls a day calm on which something was not checked, or that leaves out what is urgent is not sent. The
summary itself never depends on it."""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from .model import Ask, ModelError

log = logging.getLogger(__name__)
SUM_SYSTEM = (
    "You write the opening of the daily summary of a homelab: one or two short sentences in the language given. Start "
    "with what is most urgent. Use only the given facts, copy names and numbers exactly. The full list follows below, "
    "so do not repeat all of it. If something was not checked, never say that everything is fine."
)
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
GAP = re.compile(
    r"nicht geprüft|ungeprüft|not checked|unchecked|nicht überprüft|not been checked|weren't checked", re.I
)
CALM = re.compile(r"alles (ist )?(in ordnung|ok|gut)|everything is (fine|ok)|all (is )?(good|fine)", re.I)
ALARM = re.compile(r"dringend(?!es| )|urgent issue|kritisch", re.I)
GERMAN = re.compile(r"\b(ist|sind|der|die|das|und|nicht|keine?|nichts|auf|für|alles|braucht)\b")


def check(b: dict[str, Any], machines: list[str], x: str) -> str:
    """Why an opening is refused, or ""."""
    source, y = json.dumps(b, ensure_ascii=False), x.replace("**", "")
    numbers = {*NUMBER.findall(source), str(b["counts"]["bad"] + b["counts"]["soon"])}
    if set(NUMBER.findall(y)) - numbers:
        return "number"
    if any(re.search(rf"(?<![\w-]){re.escape(m)}(?![\w-])", y) and m not in source for m in machines):
        return "name"
    if not 10 < len(y) < 300 or "\n" in y or len(re.findall(r"[.!?](?:\s|$)", y)) > 3:
        return "length"
    gap = any(f["kind"] == "unchecked" for f in b["facts"])
    if gap and b["quiet"] and not GAP.search(y):
        return "gap not named"
    if gap and CALM.search(y):
        return "too calm"
    lead = [f for f in b["facts"] if f["level"] == ("bad" if b["counts"]["bad"] else "soon")]

    def words(text: str) -> set[str]:
        return set(re.findall(r"\w{5,}", text.lower()))

    if lead and not any(f["machine"] and f["machine"] in y or len(words(f["text"]) & words(y)) >= 2 for f in lead):
        return "lead missing"
    if b["quiet"] and ALARM.search(y):
        return "alarm"
    if (b["language"] == "de") != bool(GERMAN.search(y)):
        return "language"
    return ""


def write(ask: Ask, brief: dict[str, Any], machines: list[str]) -> str:
    """The opening, or "" when there is none to send."""
    try:
        text = str(ask([{"role": "system", "content": SUM_SYSTEM},
                        {"role": "user", "content": json.dumps(brief, ensure_ascii=False)}], max_tokens=200)
                   .get("content") or "").strip()
    except ModelError as e:
        log.warning("daily summary without an opening: %s", e)
        return ""
    if why := check(brief, machines, text):
        log.info("daily summary without an opening: what the model wrote was refused (%s)", why)
        return ""
    return text.replace("**", "")
