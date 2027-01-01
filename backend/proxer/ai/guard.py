"""What is checked before a proposal becomes a card: a proposal that names something the person did not say, or
something that is not there, goes back to the model with the reason, and nothing is shown. The model was measured
together with these rules and with exactly these reasons (it was trained to react to them): a change here needs a new
measurement."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .view import View

WORDS = {1: "ein|eine|einen|einem|eines|eins|one|a", 2: "zwei|two|doppel|double|dual", 3: "drei|three",
         4: "vier|four|quad", 5: "fünf|five", 6: "sechs|six", 7: "sieben|seven", 8: "acht|eight", 9: "neun|nine",
         10: "zehn|ten", 12: "zwölf|twelve", 16: "sechzehn|sixteen", 20: "zwanzig|twenty",
         32: "zweiunddreißig|thirty-two", 50: "fünfzig|fifty", 100: "hundert|hundred"}
ENDING = r"(?:er|kern\w*|core\w*)?(?![a-zäöüß])"  # "Achtkerner" is an 8, "Achtung" is none, and "and" is no "a"
ON_A_MACHINE = ("propose_change_machine", "propose_power", "propose_delete_machine", "propose_install_app",
                "propose_backup", "propose_update")
NUMBERS = ("cores", "memory_gb", "disk_gb", "id", "port", "value")
AGAIN = "not shown, because another call was wrong; send all again"


def is_card(name: str) -> bool:
    return name == "report_missing" or name.startswith("propose_")


def has(text: str, x: Any) -> bool:
    return re.search(rf"(?<![\w.-]){re.escape(str(x).lower())}(?![\w-]|\.\w)", text) is not None


def number(text: str, v: int) -> bool:
    """Whether the text has this number: as digits, as a word, or as GB for MB and the other way round."""
    return bool(re.search(rf"(?<!\d){v}(?!\d)", text) or v in WORDS and re.search(rf"\b({WORDS[v]}){ENDING}", text)
                or v and v % 1024 == 0 and number(text, v // 1024)
                or re.search(rf"(?<!\d)({v * 1024}|{v * 1000})(?!\d)", text))


def guard(view: View, said: str, n: str, a: dict[str, Any]) -> str | None:
    """Why this call is not shown, or None. ``said``: everything the person and the assistant wrote so far."""
    t = said.lower()
    m = a.get("machine") if n == "propose_install_app" else a.get("name")
    if n in ON_A_MACHINE and m:
        if m not in view.by:
            return f"no machine {m} in the inventory"
        if not has(t, m) and not any(x.lower() in t for x in view.by[m]["apps"]):
            return f"the user does not mention {m}; take the machine they mean"
    if n == "propose_power" and m:
        on = view.by[m]["on"]
        if a.get("action") == "start" and on:
            return f"{m} is already on. If the user wants it on, tell them; else it is stop or restart"
        if a.get("action") in ("stop", "restart") and not on:
            return f"{m} is already off. If the user wants it on, use start; else tell them that it is off"
    if n == "propose_proxy_host" and not has(t, a.get("domain", "")):
        return "this domain is not in the message; copy it exactly"
    if n == "propose_create_machine":
        if a.get("node") and a["node"] not in view.nodes:
            return f"no node {a['node']}; the nodes are {', '.join(view.nodes)}"
        if a.get("name") and not has(t, a["name"]):
            return "this name is not in the message; leave it out if the user gave none"
        if not a.get("recipe") and not a.get("software"):
            # without words that hold a digit, and without the name of the new machine: "git-01" asks for no Git
            names = r"[\w-]*\d[\w-]*" + (f"|{re.escape(str(a['name']).lower())}" if a.get("name") else "")
            rest = re.sub(names, " ", t).replace("-", " ")
            for ident, name in view.services:
                if has(rest, name.lower().replace("-", " ")):
                    return f"the hub has {ident}; use search_hub and recipe"
    for k in NUMBERS:
        if isinstance(a.get(k), int) and not isinstance(a[k], bool) and not number(t, a[k]):
            return f"{k} {a[k]} is not in the message; only values the user gave"
    if n == "propose_change_machine" and a.get("what") == "memory_gb" and isinstance(a.get("value"), int) \
            and a["value"] > view.largest_memory:
        return f"no node has {a['value']} GB of RAM; is the disk meant?"
    return None


def repair(said: str, n: str, a: dict[str, Any]) -> dict[str, Any]:
    """A word of the sentence in front of the domain ("point cloud.example at vm"): the domain of the message counts."""
    if n == "propose_proxy_host":
        for d in re.findall(r"(?<![\w.-])[a-z0-9-]+(?:\.[a-z0-9-]+)+", said.lower()):
            if str(a.get("domain", "")).lower().endswith("." + d):
                return a | {"domain": d}
    return a


def completed(view: View, said: str, calls: list[tuple[str, dict]], text: str) -> str:
    """Lists come from Proxer, not from the model: how everything is, and the machines of a node."""
    names, t = {c[0] for c in calls}, said.lower()
    if {"get_problems", "get_updates"} <= names:
        def told(rows: list[dict], key: str) -> str:
            return ", ".join(dict.fromkeys(str(r[key]) for r in rows if r[key])) or "no / keine"
        text += (f" [running: {', '.join(m['name'] for m in view.machines if m['on'])}; "
                 f"problems: {told(view.problems, 'machine')}; updates: {told(view.updates, 'name')}]")
    for node in view.nodes:
        on = [m["name"] for m in view.machines if m["node"] == node]
        if not calls and has(t, node) and sum(has(text.lower(), x) for x in on) >= 2:
            text += f" [{node}: {', '.join(on)}]"
    return text
