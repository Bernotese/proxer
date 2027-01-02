"""The prompt for a large model when the hub has nothing for a wish: fixed text around what was asked for. The person
copies it into Claude or Codex, which may be connected to Proxer through MCP or not, so it has to make sense either way.

It goes to somebody else's service. So it holds only what a module is written from: the wish, the machine with its
system, and what the hub has. Addresses, names of the own network and what looks like a password are taken out of the
words of the person, who reads and can change the text before copying it. The model of the AI mode writes none of this.
"""
from __future__ import annotations

import ipaddress
import re
from typing import Any, NamedTuple

from .. import __version__

REPO = "https://github.com/Bernotese/proxer"
DOCS = f"{REPO}/blob/v{__version__}/docs"  # of this release
HUB_RULES = f"{REPO}-hub/blob/main/AGENTS.md"
WORDS = 600  # characters of what the person wrote
BLOCKS = ("docker", "compose-app", "container")  # what a module for something in a container is built on

LEFT_OUT, ADDRESS, NAME, MAIL = "[left out]", "[address]", "[name in my network]", "[e-mail]"
_SECRET = re.compile(
    r"(?i)\b((?:\w*(?:passwor[dt]|passwd|passphrase|kennwort)|(?:\w+[-_ ])?(?:token|secret|api[-_ ]?key|schlüssel|pin))"
    r"(?:\s*[:=]\s*|\s+(?:is|ist|lautet|heißt)\s+|\s+(?=\S*\d))|\bkey\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|\S+)")
_LOGIN = re.compile(r"(?<=://)[^\s/@]+@")
_MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_V4 = re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?(?!\w|\.\d)")
_COLONS = re.compile(r"(?<![\w:])[0-9a-f]*(?::[0-9a-f]*){2,}(?:/\d{1,3})?(?![\w:])", re.I)
_LOCAL = re.compile(r"(?i)(?<![\w.-])(?:[\w-]+\.)+(?:lan|local|localdomain|home|internal|intern|private|lab|home\.arpa|"
                    r"fritz\.box)(?![\w-]|\.\w)")
_RANDOM = re.compile(r"(?i)\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b|\b(?=\w*[a-z])(?=(?:\w*\d){3})\w{16,}\b")


class Place(NamedTuple):
    """Where it is to run: a machine that is there, or the one that was asked for."""
    name: str  # "" for a new one
    kind: str  # "virtual machine"
    system: str  # "Debian 13", "" when it is not known
    software: list[str] = []  # the modules and apps of the hub it has
    appliance: bool = False


def _colons(m: re.Match[str]) -> str:
    text = m[0].partition("/")[0]
    if re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", text):  # of a network card
        return ADDRESS
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return m[0]  # a time, for example
    return ADDRESS


def public(text: str) -> str:
    """One line of it without what belongs to this network alone. Not a promise: the person reads it as well."""
    text = _LOGIN.sub("", " ".join(text.split()))
    text = _SECRET.sub(rf"\1{LEFT_OUT}", text)
    text = _V4.sub(ADDRESS, _COLONS.sub(_colons, _MAIL.sub(MAIL, text)))
    text = _RANDOM.sub(LEFT_OUT, _LOCAL.sub(NAME, text))
    return text if len(text) <= WORDS else text[:WORDS].rsplit(" ", 1)[0] + " ..."


def _place(p: Place) -> str:
    what = f"`{p.name}`, a {p.kind}" if p.name else f"A new {p.kind}"
    out = f"- {what}, {p.system or 'its system is not known to me right now'}."
    if p.appliance:
        out += " It is an appliance: Proxer never logs in to it, so no module can run there. It needs another machine."
    elif p.software:
        out += f" From the hub it has: {', '.join(p.software)}."
    return out


def prompt(what: str, question: str, places: list[Place], related: list[dict[str, Any]], blocks: list[str]) -> str:
    """The text to copy. ``related``: entries of the hub that could be near it; ``blocks``: those of BLOCKS it has."""
    what, question = public(what), public(question)
    own = f'\nIn my own words: "{question}"\n' if question and question != what else ""
    where = "\n".join(map(_place, places)) or "Not decided yet. Ask me when it makes a difference."
    near = "".join(f"\n- `{e['id']}` ({e['kind']}): {' '.join(e['about'].split())[:160]}" for e in related)
    hub = f"Perhaps near it:{near}" if near else "A search found nothing near it."
    if blocks:
        hub += f"\nTo build on: {', '.join(f'`{b}`' for b in blocks)}."
    return f"""\
I manage my homelab with Proxer ({REPO}). It installs software on Debian and Ubuntu machines with modules: YAML files \
whose steps check first and change only what differs. Its hub has nothing for what I want. Please write a draft of a \
module or an app for it. Nothing is to be installed or changed before I agree. Answer in the language of my own \
words below.

# What I want

{what}
{own}
# Where it is to run

{where}

# What the hub has

{hub}

That was a simple search by words. If you know that one of these, or something else in the hub, does what I want, \
tell me that instead of writing something new.

# Rules

Read these first. If you cannot open them, say so and ask me for the text; do not guess the format.
- Modules: {DOCS}/modules.md
- Apps, which are a compose file with questions around it: {DOCS}/app-sets.md
- What the hub expects: {HUB_RULES}

The most important ones:
- A module for one service. A finished application that runs in containers is an app on `docker` and `compose-app`.
- A second run changes nothing. Every `command` step has `creates`, `unless` or `onlyif`, and values in a shell line \
are quoted with `| quote`.
- Steps run as root. No `curl | sh`: take packages from a repository with its key, or downloads with a checksum. Fixed \
versions, never `latest`.
- No password, token or key in a file, and do not ask me for one. It is an input of type `secret`, and I fill it \
in in Proxer.
- `checks` say what has to answer afterwards. `remove` takes the software away and never my data.

# How to go on

If you are connected to Proxer through MCP (you have tools such as `hub_search` and `validate_module`):
1. Call `guide` with the topic `software` (for an app `apps`), and `hub_search` for what I want.
2. Write the draft and check it with `validate_module` (an app: `check_app_set`) until there are no errors. Both save \
nothing.
3. Show me the draft, and say in plain words what each step does.
4. Only when I say yes: `save_module` (an app: `save_app_set`). Then ask me for a test machine, and start with a run \
of `check`, which changes nothing.

If you are not connected:
1. Give me every file complete, with its path, for example `modules/<id>/module.yaml`.
2. I paste it in Proxer under Building blocks > Modules > New module, tab YAML, which shows errors before anything is \
saved, and send you back what it says.
3. When it is an application in containers, a compose file is enough for the start: the module `compose-app` has an \
input for it.

Either way, tell me what you are not sure about and what nobody has tried yet.
"""
