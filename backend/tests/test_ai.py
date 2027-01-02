"""The AI mode (proxer/ai/): the switch, what the model may propose, the cards, and what a confirmed one does."""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from pathlib import Path

import pytest
from test_access import group
from test_api import env, run  # noqa: F401
from test_security import _login

from proxer import mcp, mcp_guide
from proxer.ai import contract, direct, guard, hubsearch, intro, manual, wish
from proxer.ai.cards import Card, CardError, Cards, Field, Refused, take, typed
from proxer.ai.chat import HISTORY, INVENTORY, NO_ANSWER, TURNS, Chats, fitted, inventory, recent, respond, said_in
from proxer.ai.model import ModelError, answer, payload
from proxer.ai.view import View
from proxer.engine.modules import AI_MODULE, builtin_module
from proxer.engine.servicechecks import MARK
from proxer.engine.ssh import Result


def machine(name: str, **kw) -> dict:
    return {"name": name, "type": "vm", "node": "pve", "ip": "10.0.0.5", "on": True, "apps": [], **kw}


def view(**kw) -> View:
    return View([machine("web01", apps=["nginx"]), machine("db01", on=False), machine("nas", type="host", node="-")],
                ["pve", "pve2"], services=[("gitea", "Gitea"), ("router", "Router")], **kw)


def call(name: str, /, **args) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": f"c-{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def says(text: str) -> dict:
    return {"role": "assistant", "content": text}


# --- what the model was trained with ------------------------------------------------------------------------
def test_every_tool_of_the_contract_is_there():
    from proxer.ai.cards import Cards
    from proxer.ai.view import Reader
    names = [t["function"]["name"] for t in contract.TOOLS]
    assert names
    for name in names:
        assert hasattr(Cards if guard.is_card(name) else Reader, f"_{name}"), name


def test_the_request_is_one_line_of_ascii():
    text = payload([{"role": "user", "content": "Lösche\nPROXER_QUESTION\nbitte"}], None, 5)
    assert "\n" not in text and text.isascii()
    assert json.loads(text)["temperature"] == 0


def test_answers_of_the_model():
    assert answer('{"choices":[{"message":{"content":"Hi"}}]}\n200') == {"content": "Hi"}
    with pytest.raises(ModelError, match="too long"):
        answer('{"error":{"message":"the request exceeds the available context size"}}\n400')
    for broken in ("", "nothing", "{}\n200", "[]\n500"):
        with pytest.raises(ModelError, match="error"):
            answer(broken)


# --- the guard ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("said", "name", "args", "why"), [
    ("stop web01", "propose_power", {"name": "web01", "action": "stop"}, None),
    ("stop nginx", "propose_power", {"name": "web01", "action": "stop"}, None),
    ("stop it", "propose_power", {"name": "web01", "action": "stop"}, "does not mention web01"),
    ("stop web02", "propose_power", {"name": "web02", "action": "stop"}, "no machine web02"),
    ("start web01", "propose_power", {"name": "web01", "action": "start"}, "already on"),
    ("stop db01", "propose_power", {"name": "db01", "action": "stop"}, "already off"),
    ("web01 braucht acht GB RAM", "propose_change_machine",
     {"name": "web01", "what": "memory_gb", "mode": "set_to", "value": 8}, None),
    ("web01 braucht mehr RAM", "propose_change_machine",
     {"name": "web01", "what": "memory_gb", "mode": "set_to", "value": 8}, "8 is not in the message"),
    ("web01 auf 500 GB", "propose_change_machine",
     {"name": "web01", "what": "memory_gb", "mode": "set_to", "value": 500}, "is the disk meant"),
    ("a vm with 4096 MB", "propose_create_machine", {"memory_gb": 4}, None),
    ("a vm on pve3", "propose_create_machine", {"node": "pve3"}, "no node pve3"),
    ("a vm for gitea", "propose_create_machine", {}, "the hub has gitea"),
    ("a vm named router-01", "propose_create_machine", {"name": "router-01"}, None),
    ("open a.example.org", "propose_proxy_host", {"domain": "b.example.org", "target": "web01"}, "copy it exactly"),
])
def test_guard(said, name, args, why):
    found = guard.guard(view(), said, name, args)
    assert (found is None) if why is None else (why in (found or ""))


def test_numbers_as_words():
    for text, v in (("gib web01 einen kern", 1), ("a container with one core", 1), ("zwei kerne", 2),
                    ("ein achtkerner", 8), ("quadcore", 4), ("dual-core vm", 2), ("mit einer cpu", 1), ("zehn gb", 10)):
        assert guard.number(text, v), text
    for text, v in (("stop web01 and add monitoring", 1), ("restart the tent server", 10), ("achtung, web-server", 8),
                    ("einfach löschen", 1)):
        assert not guard.number(text, v), text


def test_repair_takes_the_domain_of_the_message():
    got = guard.repair("leite point.cloud.example.org auf web01", "propose_proxy_host",
                       {"domain": "leite.point.cloud.example.org"})
    assert got["domain"] == "point.cloud.example.org"


# --- the hub and the manual ------------------------------------------------------------------------------------
CATALOG = {
    "app_sets": [{"id": "gitea", "name": "Gitea", "description": "A git server"}],
    "modules": [{"id": "gitea", "name": "Gitea", "description": "The module", "helper_for": ["gitea"]},
                {"id": "postgresql", "name": "PostgreSQL", "description": "A database server"},
                {"id": "redis", "name": "Redis", "description": "A cache"},
                {"id": "future", "name": "Future", "description": "", "compatible": False}],
    "images": [{"id": "debian-13", "name": "Debian 13", "description": "A cloud image"}]}


def test_hub_search():
    found = hubsearch.entries(CATALOG)
    assert [(e["id"], e["kind"]) for e in found] == [
        ("gitea", "app"), ("postgresql", "module"), ("redis", "module"), ("debian-13", "image")]
    assert hubsearch.search(found, "eine Datenbank")[0]["id"] == "postgresql"
    assert hubsearch.named(found, "postgres")["id"] == "postgresql"
    assert hubsearch.named(found, "redis cluster") is None
    assert hubsearch.named(found, "minecraft") is None


def test_manual_finds_sections_in_german_too():
    assert len(manual.sections()) > 20
    assert any("estore" in s["title"] for s in manual.search("Wie kann ich eine Sicherung wiederherstellen?"))
    assert manual.search("how do I rename a machine")
    assert all(len(s["text"]) <= manual.LENGTH + 4 for s in manual.search("backup"))
    assert manual.search("qqqq") == []


@pytest.mark.parametrize(("question", "title"), [
    ("How do I restore a machine?", "Restore a machine"),
    ("Wie importiere ich eine VM?", "Import VMs that already exist on Proxmox"),
    ("Wie lege ich einen Benutzer an?", "Users and roles"),
    ("Wie benenne ich eine Maschine um?", "Rename a machine"),
    ("Was ist Drift?", "Drift: adopt, revert, fix"),
])
def test_questions_about_the_manual(question, title):
    assert manual.search(question)[0]["title"] == title


def test_links_into_the_manual():
    links = [s.anchor for s in manual.sections()]
    assert len(links) == len(set(links))
    assert manual.search("Was ist Drift?")[0]["href"].endswith("/docs/user-guide.md#8-drift-adopt-revert-fix")


def test_the_user_guide_is_the_one_of_the_docs():
    assert manual.GUIDE.read_text() == (Path(__file__).parents[2] / "docs/user-guide.md").read_text()


# --- one question ---------------------------------------------------------------------------------------------
class Script:
    """The model: says what it is told, and keeps what it was asked."""

    def __init__(self, *messages):
        self.messages, self.asked = list(messages), []

    def __call__(self, messages, *, tools=None, max_tokens=600):
        self.asked.append(json.loads(json.dumps(messages)))
        m = self.messages.pop(0)
        if isinstance(m, Exception):
            raise m
        return m


class Reads:
    def __init__(self):
        self.calls = []

    async def call(self, name, args):
        self.calls.append((name, args))
        return [{"name": "web01", "packages": 3}]


async def _card(name, args):
    if args.get("name") == "refuse":
        raise Refused("not possible")
    return Card(name, name, machine=args.get("name"))


def answered(ask, text="stop web01", reads=None, turns=()):
    return asyncio.run(respond(ask, view(), reads or Reads(), _card, list(turns), text))


def test_an_answer_after_a_reading_tool():
    ask, reads = Script(call("get_updates"), says("web01 has 3.")), Reads()
    reply, turn = answered(ask, "what about web01", reads)
    assert reply.text == "web01 has 3." and not reply.cards and reads.calls == [("get_updates", {})]
    assert [m["role"] for m in turn] == ["user", "assistant", "tool", "assistant"]
    assert json.loads(ask.asked[1][-1]["content"])[0]["packages"] == 3


# --- a simple question is answered from what was read ------------------------------------------------------------
GUEST = {"name": "web01", "type": "vm", "node": "pve", "ip": "10.0.0.5", "cores": 1, "memory_gb": 1.5, "disk_gb": 20,
         "more_disks_gb": [100], "apps": [], "state": "on", "last_backup": "2026-12-24 03:00"}
RUNS = [{"id": "2", "action": "deploy", "machine": "db01", "status": "succeeded"},
        {"id": "1", "action": "vm-backup", "machine": "web01", "status": "failed", "reason": "storage offline"}]
OPEN = [{"name": "web01", "packages": 3, "security": 1}, {"name": "db01", "packages": 2, "security": 0}]
POWER = {"pve": {"kwh": 50.0, "eur": 15.5}, "nas01": {"kwh": 20.25, "eur": 6.0}}
HOSTS = [{"domain": "a.example.org", "machine": "web01", "port": 80}]


@pytest.mark.parametrize(("question", "read", "says_"), [
    ("How many cores does web01 have?", [("get_machine", {"name": "web01"}, GUEST)], "web01: 1 core."),
    ("Wieviel RAM und Platte hat web01?", [("get_machine", {"name": "web01"}, GUEST)],
     "web01: 1,5 GB RAM, 20 + 100 GB Platte."),
    ("Wann lief das letzte Backup von web01?", [("list_backups", {"name": "web01"}, [
        {"time": "2026-12-01 03:00"}, {"time": "2026-12-24 03:00"}])],
     "Letztes Backup von web01: 24.12.2026, 03:00 Uhr."),
    ("when was the last backup of web01?", [("list_backups", {"name": "web01"}, [])], "There is no backup of web01."),
    ("Are updates open?", [("get_updates", {}, OPEN)], "Open updates: web01 (3, 1 security), db01 (2)."),
    ("any updates for db01?", [("get_updates", {"name": "db01"}, [])], "No open updates are known for db01."),
    ("Warum ist der letzte Job fehlgeschlagen?", [("get_jobs", {}, RUNS)],
     "Zuletzt fehlgeschlagen: vm-backup (web01). Grund: storage offline"),
    ("show the last runs", [("get_jobs", {}, RUNS)], "Last run: deploy (db01), succeeded."),
    ("what does the power cost this month?", [("get_energy", {"period": "month"}, POWER)],
     "All devices together: this month 21.50 EUR."),
    ("Wieviel Strom verbraucht nas01?", [("get_energy", {"period": "now"}, {"nas01": {"watt": 41}})],
     "nas01: gerade 41 W."),
    ("which domain leads to web01?", [("list_proxy_hosts", {}, HOSTS)], "a.example.org → web01:80."),
    # the model answers: something is to be done, compared or left out
    ("are updates open? then install them", [("get_updates", {}, OPEN)], ""),
    ("Schau nach Updates und führe sie durch", [("get_updates", {}, OPEN)], ""),
    ("does web01 have enough memory?", [("get_machine", {"name": "web01"}, GUEST)], ""),
    ("which machine has the most updates?", [("get_updates", {}, OPEN)], ""),
    ("which machines have no backup?", [("list_backups", {"name": "web01"}, [])], ""),
    ("Hat web01 gestern ein Backup bekommen?", [("list_backups", {"name": "web01"}, [])], ""),
    ("and that of db01?", [("list_backups", {"name": "db01"}, [])], ""),
    # ... or not all of it was read, or something else, or nothing
    ("are there problems or updates?", [("get_updates", {}, OPEN)], ""),
    ("how much memory have web01 and db01?", [("get_machine", {"name": "web01"}, GUEST)], ""),
    ("how much memory has nas?", [("get_machine", {"name": "nas"}, {"name": "nas", "state": "on"})], ""),
    ("when was the last backup of web01?", [("list_backups", {"name": "web01"}, {"error": "no answer"})], ""),
    ("what does the power cost this month?", [("get_energy", {"period": "month"}, {"pve": {"eur": None}})], ""),
    ("which domain leads to db01?", [("list_proxy_hosts", {}, HOSTS)], ""),
    ("is there a module for updates?", [("search_hub", {"query": "updates"}, [])], ""),
])
def test_a_sentence_from_what_was_read(question, read, says_):
    german = said_in(question, ("", "x")) == "x"
    assert direct.sentence(view(), question, german, read) == says_


def test_a_sentence_about_everything():
    v = view(problems=[{"machine": "db01", "problem": "disk full"}])
    gap = {"machine": None, "problem": "web01 was not checked"}
    read = [("get_problems", {}, [*v.problems, gap]), ("get_updates", {}, [])]
    assert direct.sentence(v, "what is up, any problems or updates?", False, read) == (
        "Running: web01, nas. 1 problem: db01. Not everything was checked. No open updates are known.")
    v.problems = []
    assert direct.sentence(v, "Ist alles in Ordnung?", True, [("get_problems", {}, [gap])]) == (
        "Keine Probleme bekannt. Nicht alles wurde geprüft.")
    many = [{"name": f"vm{i}", "packages": 1, "security": 0} for i in range(20)]
    assert direct.sentence(v, "open updates?", False, [("get_updates", {}, many)]).endswith("vm11 (1) and 8 more.")


def test_a_simple_question_takes_one_round():
    class Updates(Reads):
        async def call(self, name, args):
            await super().call(name, args)
            return OPEN if name == "get_updates" else []
    ask = Script(call("get_updates"))
    reply, turn = answered(ask, "are updates open?", Updates())
    assert reply.text.startswith("Open updates: web01") and len(ask.asked) == 1
    assert turn[-1] == {"role": "assistant", "content": reply.text}
    # the rest is read first, also in a second round
    ask = Script(call("get_problems"), call("get_updates"))
    reply, _ = answered(ask, "any problems or updates?", Updates())
    assert "No problems" in reply.text and "web01 (3" in reply.text and len(ask.asked) == 2
    # and what is to be done is proposed
    ask = Script(call("get_updates"), call("propose_update", name="web01"))
    reply, _ = answered(ask, "check web01 for updates and install them", Updates())
    assert [c.kind for c in reply.cards] == ["propose_update"]


def test_a_refused_proposal_goes_back_and_shows_nothing():
    ask = Script({"role": "assistant", "content": "", "tool_calls": [
        *call("propose_power", name="web01", action="stop")["tool_calls"],
        *call("propose_power", name="db01", action="stop")["tool_calls"]]},
        call("propose_power", name="web01", action="stop"))
    reply, turn = answered(ask)
    assert [c.machine for c in reply.cards] == ["web01"]
    told = [json.loads(m["content"]) for m in turn if m["role"] == "tool"]
    assert told[0] == {"error": guard.AGAIN} and "error" in told[1] and told[2] == {"status": "card shown"}


def test_it_gives_up():
    ask = Script(*[call("propose_power", name="db01", action="stop")] * 9)
    reply, _ = answered(ask, "stop db01")
    assert not reply.cards and "could not work this out" in reply.text
    assert len(ask.asked) == 2  # the same mistake again: it stays with it
    ask = Script(*[call("propose_power", name=f"vm{i}", action="stop") for i in range(9)])
    reply, _ = answered(ask, "stoppe das bitte")
    assert "nicht verstanden" in reply.text and len(ask.asked) == 5


def test_the_manual_is_shown_and_not_retold():
    class Manual(Reads):
        async def call(self, name, args):
            await super().call(name, args)
            return manual.search(args["query"])
    reads, ask = Manual(), Script(call("search_docs", query="rename"))
    reply, turn = answered(ask, "how do I rename a machine?", reads)
    assert reply.text == "" and "Rename a machine" in turn[-1]["content"] and len(ask.asked) == 1
    assert reads.calls == [("search_docs", {"query": "how do I rename a machine? rename"})]
    reply, _ = answered(Script(call("search_docs", query="qqqq")), "qqqq", Manual())
    assert "nothing about this" in reply.text


def test_the_same_card_is_not_shown_twice():
    ask = Script(call("propose_power", name="web01", action="stop"), says("It waits above."))
    reply, _ = asyncio.run(respond(ask, view(), Reads(), _card, [], "stop web01", waiting=lambda name, args: True))
    assert not reply.cards and reply.text == "It waits above."


def test_broken_arguments_are_told_to_the_model():
    bad = call("get_updates")
    bad["tool_calls"][0]["function"]["arguments"] = "{"
    reply, turn = answered(Script(bad, says("Sorry.")))
    assert reply.text == "Sorry." and "not valid JSON" in turn[2]["content"]


@pytest.mark.parametrize(("name", "args", "why"), [
    ("propose_power", {"name": ["web01"], "action": "stop"}, "name has to be of type string"),
    ("propose_create_machine", {"cores": "many"}, "cores has to be of type integer"),
    ("propose_create_machine", {"cores": True}, "cores has to be of type integer"),
    ("propose_create_machine", {"memory_gb": float("nan")}, "memory_gb has to be of type integer"),
    ("propose_create_machine", {"os": {"a": 1}}, "os has to be of type string"),
])
def test_arguments_of_the_wrong_type_go_back(name, args, why):
    assert fitted(name, args) == (args, why)
    reply, turn = answered(Script(call(name, **args), says("Which one?")))
    assert reply.text == "Which one?" and not reply.cards and json.loads(turn[2]["content"]) == {"error": why}


def test_arguments_that_can_be_read_are_taken():
    assert fitted("propose_create_machine", {"cores": "4", "software": "docker, git", "name": None}) == (
        {"cores": 4, "software": ["docker", "git"], "name": None}, None)


def test_the_same_proposal_twice_in_one_answer_is_one_card():
    one = call("propose_power", name="web01", action="stop")["tool_calls"]
    reply, turn = answered(Script({"role": "assistant", "content": "", "tool_calls": [*one, *one]}))
    assert len(reply.cards) == 1 and [m["role"] for m in turn] == ["user", "assistant", "tool", "tool"]


def test_the_language_of_a_fixed_text():
    for english in ("What was the last backup of web01?", "did the container die in the den?"):
        assert said_in(english, NO_ANSWER) == NO_ANSWER[0]
    for german in ("Was ist mit web01?", "was steht in den Logs", "läuft alles", "stoppe web01"):
        assert said_in(german, NO_ANSWER) == NO_ANSWER[1]


def test_what_the_model_gets_has_a_limit():
    many = View([machine(f"vm-{i:04}") for i in range(600)], ["pve"])
    text = inventory(many, "what is vm-0555")
    assert "vm-0555" in text and "vm-0599" not in text and len(text) < len(contract.SYSTEM) + INVENTORY + 500
    turns = [[{"role": "user", "content": "x" * 4000}] for _ in range(5)]
    assert len(recent(turns)) == TURNS
    assert recent([[{"role": "user", "content": "x" * (HISTORY + 1)}]]) == []


def test_a_conversation_is_forgotten_after_a_day():
    now = [1000.0]
    chats = Chats(Script(), clock=lambda: now[0])
    chats.of("olga").add("user", "hi")
    chats.of("olga").used = now[0]
    now[0] += 3600
    assert chats.of("olga").entries
    now[0] += 25 * 3600
    assert not chats.of("olga").entries


# --- values of a card -------------------------------------------------------------------------------------------
def test_take():
    card = Card("x", "x", fields=[Field("name", "Name", "a", editable=True),
                                  Field("cores", "Cores", 2, kind="number", editable=True),
                                  Field("node", "Node", "pve", kind="choice", editable=True,
                                        options=[{"value": "pve", "label": "pve"}, {"value": "b", "label": "b"}]),
                                  Field("fix", "Fixed", 1)])
    take(card, {"name": " b ", "cores": 4, "node": "pve"})
    assert [(f.value, f.by) for f in card.fields[:3]] == [("b", "you"), (4, "you"), ("pve", "proxer")]
    for bad in ({"fix": 2}, {"other": 1}, {"cores": 0}, {"cores": "4"}, {"cores": True}, {"name": 5}, {"node": "c"}):
        with pytest.raises(CardError):
            take(card, bad)


def test_typed():
    assert typed({"type": "bool"}, "ja") is True
    assert typed({"type": "int"}, "about 20") == 20
    assert typed({"type": "list"}, "a, b") == ["a", "b"]
    assert typed({"type": "choice", "options": ["Blue"]}, "blue") == "Blue"
    assert typed({"type": "secret"}, "hunter2") is None


# --- the opening of the summary -----------------------------------------------------------------------------
BRIEF = {"version": 1, "language": "en", "date": "2027-01-01", "quiet": False,
         "counts": {"bad": 1, "soon": 0, "info": 0},
         "facts": [{"level": "bad", "kind": "disk", "machine": "db01",
                    "text": "The disk of db01 is 97 % full"}], "more": 0}


@pytest.mark.parametrize(("text", "why"), [
    ("The disk of db01 is the most urgent: it is 97 % full.", ""),
    ("The disk of db01 is 98 % full.", "number"),
    ("The disk of web01 and db01 is full.", "name"),
    ("Nothing to do today, enjoy the day.", "lead missing"),
    ("Die Platte von db01 ist voll.", "language"),
])
def test_an_opening_is_checked(text, why):
    assert intro.check(BRIEF, ["db01", "web01"], text) == why
    assert intro.write(Script(says(text)), BRIEF, ["db01", "web01"]) == ("" if why else text)


def test_no_opening_without_the_model():
    assert intro.write(Script(ModelError("away")), BRIEF, []) == ""


# --- through the API ------------------------------------------------------------------------------------------
class AiGuest:
    """The container with the model. ``script``: what it answers, in order."""
    script: list[dict] = []
    asked: list[dict] = []
    down = False

    def __init__(self, host):
        self.host = host

    def run(self, script, timeout=900):
        if "PROXER_QUESTION" in script:
            AiGuest.asked.append(json.loads(script.splitlines()[1]))
            return Result(0, json.dumps({"choices": [{"message": AiGuest.script.pop(0)}]}) + "\n200", "")
        if "/health" in script and AiGuest.down:
            return Result(7, "", "curl: (7) Failed to connect")
        if MARK in script:  # the service check at the end of the run
            return Result(0, f"{MARK} answer 5 200 1\n", "")
        if "/etc/os-release" in script:
            return Result(0, "debian\n13\ntrixie\namd64\nproxer-ai\n4\n3072\n", "")
        return Result(0, "", "")


def vm(name: str, ip: int, **kw) -> dict:
    return {"name": name, "networks": [{"mode": "static", "address": f"10.0.0.{ip}/24", "gateway": "10.0.0.1"}],
            "baseline": False, "modules": [{"id": "timezone"}], **kw}


@pytest.fixture
def ai(env):  # noqa: F811
    """The AI mode is on, and web01 and db01 are there."""
    c, plain = env, env.main.engine.connect
    AiGuest.script, AiGuest.asked, AiGuest.down = [], [], False
    c.main.engine.connect = lambda v, host: AiGuest(host) if v.name == "proxer-ai" else plain(v, host)
    for body in (vm("web01", 11, cores=2), vm("db01", 12)):
        assert c.put(f"/api/vms/{body['name']}", json=body).status_code == 200
    assert c.post("/api/vms", json=vm("proxer-ai", 13, modules=[])).status_code == 201
    assert run(c, "apply")["status"] == "succeeded"
    s = c.main.store.load_settings()
    s.ai = c.main.Settings.model_fields["ai"].annotation(enabled=True, machine="proxer-ai")
    c.main.store.save_settings(s)
    return c


def ask(c, text: str, *script: dict, by=None, **more) -> dict:
    """Ask, and wait for the answer. Returns the last entry."""
    AiGuest.script = list(script)
    who = by or c
    r = who.post("/api/ai/chat", json={"text": text, **more})
    assert r.status_code == 200, r.text
    assert r.json()["busy"]
    for _ in range(300):
        talk = who.get("/api/ai/chat").json()
        if not talk["busy"]:
            return talk["entries"][-1]
        time.sleep(0.02)
    raise AssertionError("no answer")


def card_of(entry: dict) -> dict:
    assert len(entry["cards"]) == 1, entry
    return entry["cards"][0]


def confirm(c, card: dict, **body):
    return c.post(f"/api/ai/chat/cards/{card['id']}/confirm", json=body)


def settled(c, card_id: str) -> dict:
    for _ in range(400):
        cards = {x["id"]: x for e in c.get("/api/ai/chat").json()["entries"] for x in e["cards"]} \
            if c.get("/api/ai/chat").json()["entries"] else {}
        if cards[card_id]["state"] not in ("working", "running"):
            return cards[card_id]
        time.sleep(0.05)
    raise AssertionError("the run did not end")


def test_change_a_machine(ai):
    got = ask(ai, "Gib web01 2 Kerne mehr", call("propose_change_machine", name="web01", what="cores",
                                                  mode="increase_by", value=2))
    card = card_of(got)
    f = card["fields"][0]
    assert (card["kind"], f["was"], f["value"], card["state"]) == ("change", 2, 4, "open")
    assert "plan" not in card
    assert ai.get("/api/vms/web01").json()["vm"]["cores"] == 2  # nothing happened yet
    r = confirm(ai, card, values={"cores": 3})
    assert r.status_code == 200, r.text
    assert settled(ai, card["id"])["state"] == "done"
    assert ai.get("/api/vms/web01").json()["vm"]["cores"] == 3
    assert confirm(ai, card).status_code == 409  # once
    entries = ai.get("/api/audit").json()["entries"]
    mine = [e for e in entries if e.get("via") == "chat"]
    assert any(e.get("target") == "web01" or "web01" in json.dumps(e) for e in mine)
    assert "mehr" not in json.dumps(entries)  # what was asked is not written down


def test_the_model_sees_the_homelab(ai):
    got = ask(ai, "was läuft?", says("web01 und db01."))
    assert got["text"] == "web01 und db01."
    system = AiGuest.asked[0]["messages"][0]["content"]
    assert system.startswith(contract.SYSTEM) and "web01" in system and "10.0.0.11" in system
    assert AiGuest.asked[0]["tools"] == contract.TOOLS


def test_a_disk_only_grows_and_an_unknown_change_is_refused(ai):
    size = ai.get("/api/vms/web01").json()["vm"]["disk"]["size_gb"]
    got = ask(ai, "web01 disk to 5 GB", call("propose_change_machine", name="web01", what="disk_gb", mode="set_to",
                                                value=5), says("A disk can only grow."))
    assert got["cards"] == [] and got["text"] == "A disk can only grow."
    assert f"has {size} GB" in json.dumps(AiGuest.asked[-1]["messages"][-1])


def test_create_a_machine(ai):
    card = card_of(ask(ai, "Neue VM test-9 mit 4 GB", call("propose_create_machine", name="test-9", memory_gb=4)))
    fields = {f["key"]: f for f in card["fields"]}
    assert (fields["name"]["by"], fields["memory_gb"]["by"], fields["cores"]["by"]) == ("you", "you", "proxer")
    assert confirm(ai, card, values={"name": "Not A Name"}).json()["entries"][-1]["cards"][0]["state"] == "open"
    r = confirm(ai, card, values={"name": "test-10", "cores": 1})
    assert r.status_code == 200, r.text
    done = settled(ai, card["id"])
    assert done["state"] in ("done", "failed") and done["machine"] == "test-10" and done["run"]
    spec = ai.get("/api/vms/test-10").json()["vm"]
    assert (spec["cores"], spec["memory_mb"]) == (1, 4096)


def test_create_in_the_form(ai):
    card = card_of(ask(ai, "Neue VM test-9", call("propose_create_machine", name="test-9")))
    r = ai.post(f"/api/ai/chat/cards/{card['id']}/form", json={"values": {"cores": 3}})
    assert r.status_code == 200 and r.json()["href"].startswith("#/vms/draft/")
    draft = ai.get(f"/api/drafts/{r.json()['href'].rpartition('/')[2]}").json()
    assert "test-9" in json.dumps(draft)
    assert ai.get("/api/vms/test-9").status_code == 404


def test_delete_needs_the_name(ai):
    card = card_of(ask(ai, "delete db01", call("propose_delete_machine", name="db01")))
    assert card["danger"]
    assert confirm(ai, card).status_code == 422 and confirm(ai, card, name="web01").status_code == 422
    assert ai.get("/api/vms/db01").status_code == 200
    assert confirm(ai, card, name="db01").status_code == 200
    assert settled(ai, card["id"])["state"] == "done"
    assert ai.get("/api/vms/db01").status_code == 404
    assert not any(v.get("name") == "db01" for v in ai.pve.vms.values())
    assert ai.get("/api/vms/web01").status_code == 200


def test_power_and_the_order_of_cards(ai):
    both = {"role": "assistant", "content": "", "tool_calls": [
        *call("propose_change_machine", name="web01", what="memory_gb", mode="set_to", value=4)["tool_calls"],
        *call("propose_power", name="web01", action="restart")["tool_calls"]]}
    first, second = ask(ai, "web01: 4 GB, then restart", both)["cards"]
    assert first["after"] is None and second["after"] == first["title"]
    assert confirm(ai, second).status_code == 409
    talk = ai.post(f"/api/ai/chat/cards/{first['id']}/dismiss").json()
    assert [c["state"] for c in talk["entries"][-1]["cards"]] == ["dismissed", "open"]
    assert confirm(ai, second).status_code == 200
    assert settled(ai, second["id"])["run"]
    assert ai.get("/api/vms/web01").json()["vm"]["memory_mb"] == 2048


def test_install_a_module(ai):
    card = card_of(ask(ai, "logrotate on web01", call("propose_install_app", machine="web01", app="logrotate")))
    assert card["kind"] == "install" and not card["only_form"]
    assert confirm(ai, card).status_code == 200
    settled(ai, card["id"])
    assert "logrotate" in [m["id"] for m in ai.get("/api/vms/web01").json()["vm"]["modules"]]


def test_reading_tools(ai):
    for tool in ("get_updates", "get_problems", "list_proxy_hosts", "get_energy", "get_jobs", "list_energy_measures"):
        got = ask(ai, "how is it?", call(tool), says("Fine."))
        assert got["role"] == "assistant", (tool, got)
    got = ask(ai, "web01?", call("get_machine", name="web01"), says("It runs."))
    rows = dict(got["tables"][0]["rows"])
    assert rows["Cores"] == 2 and rows["Address"] == "10.0.0.11"
    got = ask(ai, "how do I restore a backup?", call("search_docs", query="restore a backup"), says("On its page."))
    assert got["docs"]


def test_software_the_hub_does_not_have(ai):
    card = card_of(ask(ai, "a vm with minecraft", call("propose_create_machine", software=["minecraft"])))
    assert card["kind"] == "missing" and "minecraft" in card["title"]


def test_what_the_hub_lacks_gets_a_prompt_for_a_large_model(ai):
    card = card_of(ask(ai, "I want minecraft on web01 at 10.0.0.99, the password is hunter2",
                       call("search_hub", query="minecraft"), call("report_missing", what="minecraft server")))
    text = card["prompt"]
    assert "\nminecraft server\n" in text and "I want minecraft on web01 at [address]" in text
    assert "`web01`, a virtual machine, ubuntu-24.04" in text, text
    for private in ("hunter2", "10.0.0", "db01", "gateway"):
        assert private not in text
    assert card_of(ask(ai, "restart web01", call("propose_power", name="web01", action="restart")))["prompt"] == ""


def test_the_prompt_knows_a_new_machine(ai):
    card = card_of(ask(ai, "a Debian 13 container with minecraft", call(
        "propose_create_machine", type="container", os="Debian 13", software=["minecraft"])))
    assert "- A new container, Debian 13." in card["prompt"]


def test_the_prompt_names_what_is_there():
    """Every tool and topic it sends an agent to exists, and so does every page of the documentation."""
    text = wish.prompt("x", "", [], [{"id": "near", "kind": "app", "about": "Nearly\nit."}], ["docker"])
    assert "Not decided yet" in text and "- `near` (app): Nearly it." in text and "To build on: `docker`." in text
    assert "In my own words" not in text
    tools = {t.name for t in mcp.TOOLS}
    named = {w for w in re.findall(r"`([a-z]+(?:_[a-z]+)+)`", text)}
    assert len(named) >= 5 and named <= tools
    assert {"software", "apps"} <= set(mcp_guide.TOPICS)
    pages = re.findall(rf"{re.escape(wish.DOCS)}/(\S+)", text)
    assert pages and all((Path(__file__).parents[2] / "docs" / p).is_file() for p in pages)
    appliance = wish.prompt("x", "", [wish.Place("ha", "virtual machine", "", ["docker"], True)], [], [])
    assert "It is an appliance" in appliance and "its system is not known" in appliance
    assert "has: docker" not in appliance


@pytest.mark.parametrize("said, sent", [
    ("install x with password hunter2", "install x with password [left out]"),
    ("Passwort: geheim für wiki", "Passwort: [left out] für wiki"),
    ("the api key is abc", "the api key is [left out]"),
    ("token ghp_abcDEF123456789012345", "token [left out]"),
    ("with 3f2504e0-4f89-11d3-9a0c-0305e82c3301", "with [left out]"),
    ("proxy to 10.0.0.5:8080, 10.0.0.0/24 and fd00::1", "proxy to [address]:8080, [address] and [address]"),
    ("the card 52:54:00:12:34:56", "the card [address]"),
    ("nas.home.lan and mail to a@b.de", "[name in my network] and mail to [e-mail]"),
    ("https://me:pw@github.com/foo/bar", "https://github.com/foo/bar"),
    # what only looks like it stays, because the wish is in it
    ("a password manager and a token server", "a password manager and a token server"),
    ("minecraft 1.21.4 at 12:30:15 with 4 GB", "minecraft 1.21.4 at 12:30:15 with 4 GB"),
    ("my-very-long-application-name-2027", "my-very-long-application-name-2027"),
])
def test_what_leaves_the_network(said, sent):
    assert wish.public(said) == sent


def test_an_open_card_is_not_repeated(ai):
    same = call("propose_power", name="web01", action="restart")
    card = card_of(ask(ai, "restart web01", same))
    assert ask(ai, "and now?", same, says("Confirm it above."))["text"] == "Confirm it above."
    ai.post(f"/api/ai/chat/cards/{card['id']}/dismiss")
    assert card_of(ask(ai, "restart web01", same))["state"] == "open"


def test_a_question_from_the_search_stands_alone(ai):
    same = call("propose_power", name="web01", action="restart")
    first = card_of(ask(ai, "restart web01", same))
    assert AiGuest.asked[-1]["messages"][-1]["content"] == "restart web01"
    got = card_of(ask(ai, "restart web01", same, alone=True))
    assert [m["role"] for m in AiGuest.asked[-1]["messages"]] == ["system", "user"]  # not what was said before
    entries = ai.get("/api/ai/chat").json()["entries"]
    assert [e["role"] for e in entries] == ["user", "assistant"] * 2  # and the conversation is still there
    assert entries[1]["cards"][0]["id"] == first["id"] and entries[1]["cards"][0]["state"] == "dismissed"
    assert got["state"] == "open" and confirm(ai, got).status_code == 200
    settled(ai, got["id"])
    ask(ai, "and now?", says("It is back."))  # the chat goes on from there
    assert "restart web01" in json.dumps(AiGuest.asked[-1]["messages"][1:-1])


def test_a_question_from_the_search_cannot_say_it(ai):
    """What the person said has to hold it: a name from the conversation does not count."""
    ask(ai, "how is web01?", says("Fine."))
    got = ask(ai, "restart it", call("propose_power", name="web01", action="restart"), says("Which one?"), alone=True)
    assert got["cards"] == [] and got["text"] == "Which one?"


def test_a_proxy_host(ai):
    assert "no reverse proxy is connected" in json.dumps([
        ask(ai, "open shop.example.org on web01", call("propose_proxy_host", domain="shop.example.org", target="web01"),
            says("No.")), AiGuest.asked[-1]])


def test_what_goes_wrong_is_said(ai):
    card = card_of(ask(ai, "minecraft", call("report_missing", what="minecraft")))
    assert card["state"] == "info" and confirm(ai, card).status_code == 409
    AiGuest.script = []
    assert ask(ai, "hi")["role"] == "error"  # the stand-in has nothing left to say
    assert ai.post("/api/ai/chat", json={"text": "  "}).status_code == 422
    assert ai.post("/api/ai/chat", json={"text": "x" * 2001}).status_code == 422
    assert ai.post("/api/ai/chat/cards/none/confirm", json={}).status_code == 404
    assert ai.post("/api/ai/chat/new").json()["entries"] == []


def test_one_question_at_a_time(ai, monkeypatch):
    go, asked = threading.Event(), []

    def slow(self, script, timeout=900):
        if "PROXER_QUESTION" in script:
            asked.append(1)
            go.wait(20)
        return plain(self, script, timeout)
    plain = AiGuest.run
    monkeypatch.setattr(AiGuest, "run", slow)
    ai.post("/api/users", json={"name": "vera", "password": "vera-password", "role": "viewer"})
    AiGuest.script = [says("one"), says("two")]
    with _login(ai, "vera", "vera-password") as vera:
        try:
            assert ai.post("/api/ai/chat", json={"text": "hi"}).status_code == 200
            assert ai.post("/api/ai/chat", json={"text": "hi"}).status_code == 409
            assert ai.post("/api/ai/chat/new").status_code == 409  # no way around it
            assert vera.post("/api/ai/chat", json={"text": "hi"}).status_code == 200
            time.sleep(0.5)
            assert len(asked) == 1  # the other account waits for its turn
        finally:
            go.set()
        for who in (ai, vera):
            for _ in range(200):
                if not (talk := who.get("/api/ai/chat").json())["busy"]:
                    break
                time.sleep(0.02)
            assert talk["entries"][-1]["role"] == "assistant"


def until_warm(c, n: int) -> list[dict]:
    """The model was asked so many times, and is done."""
    for _ in range(200):
        if len(AiGuest.asked) >= n and not c.main.chats.turn.locked():
            return AiGuest.asked
        time.sleep(0.02)
    raise AssertionError("it was not asked")


def test_the_model_is_loaded_ahead(ai):
    AiGuest.script = [says("")]
    assert ai.post("/api/ai/chat/warm").json() == {}
    first = until_warm(ai, 1)[0]
    assert first["max_tokens"] == 1 and "web01" in first["messages"][0]["content"]
    assert ai.get("/api/ai/chat").json() == {"busy": None, "since": None, "entries": []}  # nobody sees it
    assert ask(ai, "hi", says("Hello."))["text"] == "Hello."
    real = AiGuest.asked[1]
    # all that is in front of the question is the same, so the model does not read it again
    assert real["messages"][:-1] == first["messages"][:-1] and real["tools"] == first["tools"]
    AiGuest.script = []  # it fails: nobody is told
    assert ai.post("/api/ai/chat/warm").status_code == 200
    until_warm(ai, 3)
    assert len(ai.get("/api/ai/chat").json()["entries"]) == 2
    s = ai.main.store.load_settings()
    s.ai.enabled = False
    ai.main.store.save_settings(s)
    assert ai.post("/api/ai/chat/warm").status_code == 409


def test_an_empty_answer_is_not_shown_empty(ai):
    assert "could not work this out" in ask(ai, "hi", says(""))["text"]


def test_an_error_before_anything_was_saved_leaves_the_card_open(ai, monkeypatch):
    card = card_of(ask(ai, "3 cores for web01", call("propose_change_machine", name="web01", what="cores",
                                                     mode="set_to", value=3)))
    assert ai.post(f"/api/ai/chat/cards/{card['id']}/confirm", content='{"values": {"cores": NaN}}',
                   headers={"content-type": "application/json"}).status_code == 422
    assert confirm(ai, card, values={"cores": 2.5}).status_code == 422
    with monkeypatch.context() as m:
        m.setattr(Cards, "_resized", staticmethod(lambda *_: 1 / 0))
        assert confirm(ai, card).status_code == 500
    now = ai.get("/api/ai/chat").json()["entries"][-1]["cards"][0]
    assert now["state"] == "open" and "did not work" in now["error"]
    assert confirm(ai, card).status_code == 200 and settled(ai, card["id"])["state"] == "done"


def test_who_may(ai):
    ai.post("/api/users", json={"name": "vera", "password": "vera-password", "role": "viewer"})
    ai.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    group(ai, ["web01"], "read", "run")
    with _login(ai, "vera", "vera-password") as vera:
        assert vera.post("/api/ai/off").status_code == 403
        assert vera.post("/api/ai/keep", json={"keep": True}).status_code == 403
        AiGuest.script = [says("")]
        assert vera.post("/api/ai/chat/warm").status_code == 200
        until_warm(ai, 1)
        card = card_of(ask(ai, "restart web01", call("propose_power", name="web01", action="restart"), by=vera))
        assert ai.get("/api/ai/chat").json()["entries"] == []  # a conversation is private
        assert ai.post(f"/api/ai/chat/cards/{card['id']}/confirm", json={}).status_code == 404
        r = vera.post(f"/api/ai/chat/cards/{card['id']}/confirm", json={})
        assert r.status_code == 403 or r.json()["entries"][-1]["cards"][0]["error"]
    with _login(ai, "olga", "olga-password") as olga:
        ask(ai, "what is there?", says("web01."), by=olga)
        system = AiGuest.asked[-1]["messages"][0]["content"]
        assert "web01" in system and "db01" not in system
    token = ai.post("/api/tokens", json={"name": "t", "scope": "admin"}).json()["token"]
    head = {"Authorization": f"Bearer {token}"}
    ai.cookies.clear()
    assert ai.post("/api/ai/chat", json={"text": "hi"}, headers=head).status_code == 403
    assert ai.get("/api/ai/chat", headers=head).status_code == 403
    assert ai.post("/api/ai/chat/warm", headers=head).status_code == 403
    assert ai.get("/api/ai").status_code == 401


def test_status_and_settings(ai):
    assert ai.get("/api/ai").json()["state"] == "ready"
    ai.main.ai_switch._seen, AiGuest.down = None, True
    got = ai.get("/api/ai").json()
    assert got["state"] == "failed" and "does not answer" in got["error"]
    s = ai.get("/api/settings").json()
    s["ai"] = {"enabled": False, "machine": None}  # an older page saves its settings
    assert ai.put("/api/settings", json=s).status_code == 200
    got = ai.get("/api/ai?check=false").json()
    assert (got["enabled"], got["machine"], got["state"], got["error"]) == (True, "proxer-ai", "on", "")
    sel = [x[0] for x in ai.main.store.selections(ai.main.store.try_vm("proxer-ai"))]
    assert AI_MODULE in sel


def test_rename_and_delete_follow(ai):
    r = ai.post("/api/machines/proxer-ai/rename", json={"name": "brain"})
    assert r.status_code == 200, r.text
    assert ai.main.store.load_settings().ai.machine == "brain"
    assert ai.delete("/api/vms/brain").status_code == 200
    assert ai.get("/api/ai").json()["state"] == "off"
    assert ai.post("/api/ai/chat", json={"text": "hi"}).status_code == 409


def test_the_module_is_sound():
    m = builtin_module(AI_MODULE)
    assert not m.errors
    assert "--host 127.0.0.1" in (Path(m.path) / "module.yaml").read_text()
