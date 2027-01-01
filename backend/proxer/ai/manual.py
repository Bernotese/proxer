"""The user guide, cut into its sections, for questions on how something is done. The chat shows the sections
themselves, with a link: the small model is not good at retelling a page, and a made-up button helps nobody."""
from __future__ import annotations

import functools
import logging
import math
import re
from pathlib import Path
from typing import NamedTuple

from .. import __version__

log = logging.getLogger(__name__)
PAGE = f"https://github.com/Bernotese/proxer/blob/v{__version__}/docs/user-guide.md"  # of this release
GUIDE = Path(__file__).parent / "user-guide.md"  # docs/user-guide.md: a link in the repository, a copy in a package
LENGTH = 420  # characters of a section, on the page
GOOD = 0.5  # a second section is shown when it fits at least half as well as the first
# The guide is in English, the question often is not. A word that ends with "*" is the beginning of one.
GERMAN = {word: english for english, _, words in (part.partition(": ") for part in (
    "machine: vm vms lxc; memory: ram arbeitsspeicher*; schedule: night nightly daily; backup: sicherung* sichern "
    "datensicherung*; restore: wiederherst* wieder; machine: maschine*; create: anleg* erstell* lege anlegen neue "
    "neuen neuer; delete: lösch* entfern*; change: änder* veränder*; rename: umbenenn* benenn*; network: "
    "netzwerk*; address: adresse*; certificate: zertifikat*; user: benutzer* nutzer*; password: passwort* "
    "kennwort*; storage: speicher*; disk: platte* festplatte*; update: aktualisier* updaten update*; import: "
    "importier*; install: installier*; image: abbild*; template: vorlage*; schedule: zeitplan* zeitpläne* nacht* "
    "täglich*; notification: benachrichtig*; secret: geheimnis*; connection: verbindung*; connect: verbinde*; "
    "settings: einstellung*; login: anmeld* einlogg*; energy: strom*; map: karte; check: prüf*; summary: "
    "zusammenfass*; overview: überblick übersicht; groups: gruppe*; rights: berechtigung* rechte; share: "
    "freigabe*; container: container*; module: modul*; job: jobs aufgabe*; app: apps anwendung*; cost: kosten; "
    "move: umzieh* verschieb*"
).split("; ")) for word in words.split()}
WHOLE = {w: e for w, e in GERMAN.items() if not w.endswith("*")}
BEGIN = sorted(((w[:-1], e) for w, e in GERMAN.items() if w.endswith("*")), key=lambda x: -len(x[0]))
STOP = set(
    "the a an of to for and or in on with is how do does i can what my your it be from at by make that "
    "every where when get have ein eine einen einer der die das den dem und oder wie mache macht man kann ich was mein "
    "meine ist mit auf für von zu im am proxer wo her aus bekommen ein es wird werden".split()
)


class Section(NamedTuple):
    title: str
    anchor: str
    text: str
    title_words: frozenset[str]
    words: frozenset[str]


VAGUE = {"create", "change", "machine"}  # in many questions, and seldom what one is about


def _word(w: str) -> str:
    if w in WHOLE:
        return WHOLE[w]
    for start, english in BEGIN:
        if w.startswith(start):
            return english
    return w[:-1] if len(w) > 2 and w.endswith("s") and w[-2] not in "sui" else w


def _words(text: str) -> set[str]:
    return {_word(w) for w in re.findall(r"[a-zäöüß0-9]+", text.lower()) if w not in STOP}


def _plain(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("|"))
    return re.sub(r"\s+", " ", re.sub(r"[*`]", "", text)).strip()


@functools.cache
def sections() -> tuple[Section, ...]:
    try:
        text = GUIDE.read_text(encoding="utf-8")
    except OSError as e:
        log.warning("the user guide is not there, so the chat cannot look things up in it: %s", type(e).__name__)
        return ()
    out: list[Section] = []
    for part in re.split(r"(?m)^(?=#{2,4} )", text)[1:]:
        head, _, body = part.partition("\n")
        head = head.lstrip("# ").strip()
        title = re.sub(r"^\d+\. ", "", head)
        if title == "Contents" or not (body := _plain(body)):
            continue
        anchor = re.sub(r"[^\w -]", "", head.lower()).replace(" ", "-")
        if same := sum(s.anchor.rstrip("-0123456789") == anchor for s in out):
            anchor = f"{anchor}-{same}"  # as GitHub tells two headings with the same words apart
        out.append(Section(title, anchor, body, frozenset(_words(title)), frozenset(_words(body))))
    return tuple(out)


@functools.cache
def _rare() -> dict[str, float]:
    """How much a word says: one that is in every section says nothing."""
    count: dict[str, int] = {}
    for s in sections():
        for w in s.title_words | s.words:
            count[w] = count.get(w, 0) + 1
    return {w: math.log(len(sections()) / n) / (2 if w in VAGUE else 1) for w, n in count.items()}


def search(query: str, limit: int = 3) -> list[dict[str, str]]:
    """The sections that fit best: {title, text, href}."""
    wanted, rare = _words(query), _rare()
    hits = []
    for i, s in enumerate(sections()):
        points = sum(rare[w] * (4 if w in s.title_words else 1) for w in wanted & (s.title_words | s.words))
        # a short heading that is all about it, before a long one that names it too
        points -= sum(rare[w] for w in s.title_words - wanted) / 3
        if points > 0:
            hits.append((-points, i, s))
    hits.sort()
    return [{"title": s.title, "text": s.text if len(s.text) <= LENGTH else s.text[:LENGTH].rsplit(" ", 1)[0] + " ...",
             "href": f"{PAGE}#{s.anchor}"} for p, _, s in hits[:limit] if p <= hits[0][0] * GOOD]
