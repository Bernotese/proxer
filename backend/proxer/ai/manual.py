"""The user guide, cut into its sections, for questions on how something is done."""
from __future__ import annotations

import functools
import logging
import re
from pathlib import Path
from typing import NamedTuple

log = logging.getLogger(__name__)
GUIDE = Path(__file__).parent / "user-guide.md"  # docs/user-guide.md: a link in the repository, a copy in a package
LENGTH = 900  # characters of a section the model gets
# The guide is in English, the question often is not
GERMAN = {word: english for english, _, words in (part.partition(": ") for part in (
    "backup: sicherung sichern backups; restore: wiederherstellen; machine: maschine maschinen; create: anlegen "
    "erstellen; delete: löschen; change: ändern; rename: umbenennen; network: netzwerk; address: adresse "
    "adressen; certificate: zertifikat zertifikate; user: benutzer; password: passwort; storage: speicher; "
    "disk: platte festplatte; update: aktualisieren aktualisierung updates; import: importieren; image: abbild; "
    "template: vorlage; schedule: zeitplan; notification: benachrichtigung benachrichtigungen; secret: "
    "geheimnis; connection: verbindung; settings: einstellungen; login: anmeldung; energy: strom "
    "stromverbrauch; map: karte; check: prüfung; summary: zusammenfassung; overview: überblick; groups: "
    "gruppen; rights: berechtigung; share: freigabe"
).split("; ")) for word in words.split()}
STOP = set(
    "the a an of to for and or in on with is how do does i can what my your it be from at by ein eine einen der die "
    "das den dem und oder wie mache macht man kann ich was mein meine ist mit auf für von zu im am proxer".split()
)


class Section(NamedTuple):
    title: str
    text: str
    title_words: frozenset[str]
    words: frozenset[str]


def _words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-zäöüß0-9]+", text.lower()):
        w = GERMAN.get(w, w)
        out.add(w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w)
    return out - STOP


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
    out = []
    for part in re.split(r"(?m)^(?=#{2,3} )", text)[1:]:
        head, _, body = part.partition("\n")
        title = re.sub(r"^#+ (\d+\. )?", "", head).strip()
        if title != "Contents" and (body := _plain(body)):
            out.append(Section(title, body, frozenset(_words(title)), frozenset(_words(body))))
    return tuple(out)


def search(query: str, limit: int = 2) -> list[dict[str, str]]:
    wanted = _words(query)
    hits = []
    for i, s in enumerate(sections()):
        points = 4 * len(wanted & s.title_words) + len(wanted & s.words) - len(s.title_words - wanted) / 4
        if wanted & (s.title_words | s.words):
            hits.append((-points, i, s))
    return [{"title": s.title, "text": s.text if len(s.text) <= LENGTH else s.text[:LENGTH].rsplit(" ", 1)[0] + " ..."}
            for _, _, s in sorted(hits)[:limit]]
