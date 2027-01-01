"""The answer to a simple question without a second round with the model: it chose what to read, and Proxer says in one
sentence what was read. That is faster, and no name and no number goes through the model.

Only for a question whose every part is known here. Whatever asks for something to be done, for a comparison or for
something that was not read goes back to the model, as before: a sentence too few costs seconds, a wrong one trust."""
from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from .guard import has

if TYPE_CHECKING:
    from .view import View

LONGEST = 160  # characters of a question that is simple
NAMES = 12  # of a list in a sentence; the page shows all
ASKS = re.compile(r"\?\s*$|^\s*(was|wann|wie\w*|welche\w*|wo|gibt|ist|sind|hat|haben|muss|zeig\w*|sag|nenn\w*|what|"
                  r"when|how|which|where|is|are|does|do|did|has|have|any|show|tell|list|current|status)\b", re.I)
# What a sentence about what was read does not answer: something to do, a condition, a comparison, an exception, a
# time of one's own, a reason. Too many words here only mean that the model answers.
MORE = re.compile(
    r"\b(mach\w*|start\w*|stopp?\w*|restart\w*|reboot\w*|neustart\w*|installier\w*|install|führ\w*|aktualisiere|bring\w*|"
    r"erstell\w*|leg\w*|anlegen|create|add|lösch\w*|delete|remove|entfern\w*|setz\w*|set|gib|give|änder\w*|change|"
    r"erhöh\w*|increase|verdoppel\w*|double|update|upgrade|apply|run|fix\w*|behebe?\w*|repar\w*|schalt\w*|turn|switch|"
    r"fahr\w*|shut\w*|nimm|take|make|sicher[en]?|plan\w*|bitte|please|them|it|sie|"
    r"dann|danach|then|after\w*|vorher|before|nachdem|bevor|wenn|falls|if|ob|whether|sonst|otherwise|"
    r"mehr|more|weniger|less|fewer|meisten|most|wenigsten|least|größ\w*|larg\w*|big\w*|klein\w*|small\w*|ält\w*|old\w*|"
    r"höchst\w*|highest|niedrigst\w*|lowest|genug|enough|reicht|vergl\w*|compare\w*|than|als|durchschnitt\w*|average|"
    r"soll\w*|should|könn\w*|kann\w*|can|could|würd\w*|would|empfehl\w*|recommend\w*|"
    r"kein\w*|ohne|without|not|nicht|never|nie|außer|except|no|only|nur|"
    r"gestern|yesterday|woche\w*|week\w*|jahr\w*|year\w*|seit|since|nächste\w*|next|"
    r"frei\w*|free|voll|full|belegt|used|usage|auslast\w*|load|why|warum|wieso|weshalb|woran|grund|reason)\b", re.I)
# Only these may ask for a reason: a failed run has one
WHY = re.compile(r"\b(why|warum|wieso|weshalb|woran|grund|reason|nicht|not)\b", re.I)
TOPICS = {
    "updates": r"updates\b|aktualisier|patches|packages|pakete",
    "problems": r"problem|fehler|issues?\b|broken|kaputt|störung|in ordnung|all ?right|kümmern|wrong\b|alerts?\b|"
                r"warnung",
    "backups": r"back(ed|ing)?[ -]?ups?\b|gesichert|sicherung",
    "runs": r"\bjobs?\b|\bruns\b|auftr[aä]g|fehlgeschlagen|failed|failure|schiefge",
    "energy": r"strom|watt|kwh|energi|energy|power|electric|verbrauch",
    "proxy": r"domain|proxy|\burls?\b",
    "cores": r"kerne?\b|cores?\b|\bv?cpus?\b|prozessor",
    "memory": r"\bram\b|arbeitsspeicher|memory|speicher\b",
    "disk": r"festplatte|\bplatte|\bdisks?\b|speicherplatz",
    "ip": r"\bips?\b|ip-?adress|\baddress|\badresse",
    "on": r"\bläuft\b|\blaufen\b|\bon\b|\ban ist\b|\ban sind\b|running|\bup\b|online|eingeschaltet|zustand|\bstate\b",
}
# What each tool answers of it
COVERS = {"get_updates": {"updates"}, "get_problems": {"problems"}, "list_backups": {"backups"}, "get_jobs": {"runs"},
          "get_energy": {"energy"}, "list_proxy_hosts": {"proxy"},
          "get_machine": {"cores", "memory", "disk", "ip", "on", "backups"}}
ONE_MACHINE = {"get_machine", "list_backups"}


def _names(names: list[str], german: bool) -> str:
    more = len(names) - NAMES
    return ", ".join(names[:NAMES]) + (f" {'und' if german else 'and'} {more} {'weitere' if german else 'more'}"
                                       if more > 0 else "")


def _time(text: str, german: bool) -> str:
    if not german:
        return text
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M").strftime("%d.%m.%Y, %H:%M Uhr")
    except ValueError:
        return text


def _number(v: float, german: bool, digits: int | None = None) -> str:
    text = str(v) if digits is None else f"{v:.{digits}f}"
    return text.replace(".", ",") if german else text


def _last_backup(name: str, at: str | None, de: bool) -> str:
    if not at:
        return f"Von {name} gibt es kein Backup." if de else f"There is no backup of {name}."
    return f"Letztes Backup von {name}: {_time(at, de)}." if de else f"Last backup of {name}: {_time(at, de)}."


def _machine(a: dict, about: set[str], de: bool) -> str:
    def size(key: str, one: str, many: str) -> str:
        return f"{_number(a[key], de)} {one if a[key] == 1 else many}"
    parts = []
    if about & {"cores", "memory", "disk"} and "cores" not in a:
        return ""  # a physical host: its size is not known here
    if "cores" in about:
        parts.append(size("cores", "Kern", "Kerne") if de else size("cores", "core", "cores"))
    if "memory" in about:
        parts.append(size("memory_gb", "GB RAM", "GB RAM"))
    if "disk" in about:
        disks = [a["disk_gb"], *(a.get("more_disks_gb") or [])]
        parts.append(" + ".join(_number(d, de) for d in disks) + (" GB Platte" if de else " GB disk"))
    if "ip" in about:
        parts.append(str(a["ip"]))
    if "on" in about:
        parts.append(("ist an" if a["state"] == "on" else "ist aus") if de else f"is {a['state']}")
    text = f"{a['name']}: {', '.join(parts)}." if parts else ""
    if "backups" in about:
        last = a.get("last_backup")
        text += (" " if text else "") + _last_backup(a["name"], None if last == "never" else last, de)
    return text


def _updates(name: str | None, rows: list[dict], de: bool) -> str:
    if not rows:
        return ("Keine offenen Updates bekannt" if de else "No open updates are known") + (
            (f" für {name}." if de else f" for {name}.") if name else ".")
    each = [f"{r['name']} ({r['packages']}" + (f", {r['security']} {'sicherheitsrelevant' if de else 'security'})"
                                               if r["security"] else ")") for r in rows]
    return f"{'Offene Updates' if de else 'Open updates'}: {_names(each, de)}."


def _problems(rows: list[dict], known: list[dict], de: bool) -> str:
    # the reader adds one row that says what was not checked; it is no problem, but all is not well either
    gap = len(rows) > len(known)
    if known:
        where = _names(list(dict.fromkeys(str(r["machine"]) for r in known if r["machine"])), de)
        n = len(known)
        what = ("Problem" if n == 1 else "Probleme") if de else ("problem" if n == 1 else "problems")
        text = f"{n} {what}{': ' + where if where else ''}."
    else:
        text = "Keine Probleme bekannt." if de else "No problems are known."
    if gap:
        text += " Nicht alles wurde geprüft." if de else " Not everything was checked."
    return text


def _runs(failed: bool, rows: list[dict], de: bool) -> str:
    row = next((r for r in rows if r["status"] == "failed"), None) if failed else next(iter(rows), None)
    if row is None:
        if failed:
            return "Kein Lauf ist fehlgeschlagen." if de else "No run has failed."
        return "Es gibt noch keine Läufe." if de else "There are no runs yet."
    what = f"{row['action']} ({row['machine']})"
    if row["status"] == "failed":
        return (f"Zuletzt fehlgeschlagen: {what}. Grund: {row['reason']}" if de
                else f"The last one that failed: {what}. Reason: {row['reason']}")
    return f"Letzter Lauf: {what}, erfolgreich." if de else f"Last run: {what}, succeeded."


def _energy(question: str, period: str, rows: dict[str, dict], currency: str, de: bool) -> str:
    named = [d for d in rows if has(question, d)]
    asked = named or list(rows)
    key = "watt" if period == "now" else "eur" if re.search(r"kost|cost|euro|€|bill|rechnung|geld|money", question) \
        else "kwh"
    values = [rows[d].get(key) for d in asked]
    if not values or any(v is None for v in values):
        return ""  # something was not measured: no sum of the rest
    total = sum(v for v in values if v is not None)
    amount = f"{_number(round(total), de)} W" if key == "watt" else (
        f"{_number(total, de, 1)} kWh" if key == "kwh" else f"{_number(total, de, 2)} {currency}")
    when = {"now": ("gerade", "now"), "day": ("heute", "today"), "month": ("in diesem Monat", "this month")}[period]
    who = ", ".join(named) if named else ("Alle Geräte zusammen" if de else "All devices together")
    return f"{who}: {when[0] if de else when[1]} {amount}."


def _proxy(question: str, rows: list[dict], view: View, de: bool) -> str:
    named = [r for r in rows if has(question, r["domain"]) or r["machine"] and has(question, r["machine"])]
    if not named:
        if re.search(r"[\w-]+\.[a-z]{2,}\b", question) or any(has(question, m) for m in view.by):
            return ""  # it is about one that is not in the list
        return f"{len(rows)} {'Proxy-Einträge' if de else 'proxy hosts'}." if len(rows) != 1 else (
            "1 Proxy-Eintrag." if de else "1 proxy host.")
    return _names([f"{r['domain']} → {r['machine']}:{r['port']}" for r in named], de) + "."


def sentence(view: View, question: str, german: bool, read: list[tuple[str, dict[str, Any], Any]]) -> str:
    """What was read, as an answer, or "" when the model has to say it. ``read``: (tool, arguments, answer)."""
    t = question.lower()
    about = {k for k, words in TOPICS.items() if re.search(words, t)}
    covered: set[str] = set().union(*(COVERS.get(n, set()) for n, *_ in read))
    everything = {"get_problems", "get_updates"} <= {n for n, *_ in read}
    if everything:
        covered = covered | {"on"}  # which machines run is in the inventory
    rest = WHY.sub(" ", t) if about == {"runs"} else t
    for m in sorted(view.by, key=len, reverse=True):
        if len(m) > 2:  # a machine may be called "backup" or "small-1"
            rest = re.sub(rf"(?<![\w.-]){re.escape(m.lower())}(?![\w-])", " ", rest)
    if len(question) > LONGEST or not ASKS.search(t) or MORE.search(rest) or not about or about - covered:
        return ""
    if any(n not in COVERS or not COVERS[n] & (about | ({"problems", "updates"} if everything else set()))
           or isinstance(a, dict) and "error" in a for n, _, a in read):
        return ""
    named = {m for m in view.by if has(t, m)}
    if named - {str(args.get("name")) for _, args, _ in read} and about - {"energy", "proxy"}:
        return ""  # it read about another machine, or about all
    out = []
    if everything and "on" in about:
        on = [m["name"] for m in view.machines if m["on"]]
        out.append(f"{'Es laufen' if german else 'Running'}: "
                   f"{_names(on, german) or ('keine' if german else 'none')}.")
    for name, args, a in read:
        if name == "get_machine":
            said = _machine(a, about, german)
        elif name == "list_backups":
            said = _last_backup(args["name"], max((r["time"] for r in a), default=None), german)
        elif name == "get_updates":
            said = _updates(args.get("name"), a, german)
        elif name == "get_problems":
            said = _problems(a, view.problems, german)
        elif name == "get_jobs":
            failed = args.get("only_failed") or re.search(r"fehl|fail|schief|nicht|not\b", t)
            said = _runs(bool(failed), a, german)
        elif name == "get_energy":
            said = _energy(t, args.get("period") or "now", a, view.currency, german)
        else:
            said = _proxy(t, a, view, german)
        if not said:
            return ""
        out.append(said)
    return " ".join(dict.fromkeys(out))
