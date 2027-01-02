"""From a proposal of the model to a card, and from a confirmed card to requests to Proxer's own API.

The model names what the person said. Everything else on a card is worked out here: a name that is free, the image, the
size, the numbers of a change, the port. A field says where its value is from (``by``: you, or proxer), and most can be
changed before the card is confirmed. What a person confirms is exactly what the card shows: the values are taken from
the card, never from the model again.

``Refused``: the proposal makes no sense (a machine that is off is to be stopped, a disk is to shrink). The model gets
the reason and answers with it; no card is shown.
"""
from __future__ import annotations

import ipaddress
import re
import secrets
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Literal
from urllib.parse import quote

from ..models import DEFAULT_CONTAINER_GB, DEFAULT_CONTAINER_TEMPLATE, DEFAULT_IMAGE, NAME_RE
from . import guard, hubsearch, wish
from .view import Api, ApiError, Reader, View, gb, machine_href, port_of, when

State = Literal["open", "working", "running", "done", "failed", "dismissed", "info"]
BY_YOU, BY_PROXER = "you", "proxer"


class Refused(Exception):
    """Why a proposal becomes no card. The model reads it."""


class CardError(Exception):
    """Why a card cannot be confirmed. The person reads it."""


@dataclass
class Field:
    key: str
    label: str
    value: Any
    by: str = BY_PROXER
    kind: Literal["text", "number", "choice"] = "text"
    options: list[dict[str, str]] = field(default_factory=list)
    editable: bool = False
    was: Any = None  # the value now, for a change
    unit: str = ""


@dataclass
class Card:
    kind: str
    title: str
    action: str = ""  # the words on its button
    machine: str | None = None
    fields: list[Field] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    links: list[dict[str, str]] = field(default_factory=list)
    danger: bool = False  # the name has to be typed
    form: bool = False  # it can go on in the form of the machine or the app
    only_form: bool = False  # and it has to: there are questions no card can ask
    state: State = "open"
    error: str = ""
    run: str | None = None
    href: str = ""  # where the result is
    prompt: str = ""  # for a large model, to copy: what this one cannot do (wish.py)
    id: str = field(default_factory=lambda: secrets.token_hex(6))
    plan: dict[str, Any] = field(default_factory=dict)  # what the card does with its values; not shown

    def public(self) -> dict[str, Any]:
        out = asdict(self)
        del out["plan"]
        return out

    def value(self, key: str) -> Any:
        return next((f.value for f in self.fields if f.key == key), None)


def _by(args: dict[str, Any], key: str) -> str:
    return BY_YOU if args.get(key) not in (None, "", []) else BY_PROXER


def take(card: Card, values: dict[str, Any]) -> None:
    """The values the person changed on the card."""
    known = {f.key: f for f in card.fields if f.editable}
    for key, value in values.items():
        f = known.get(key)
        if f is None:
            raise CardError(f"{key} cannot be changed on this card")
        if f.kind == "number":
            if value in (None, "") and f.value in (None, ""):
                continue
            if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < 1e9:
                raise CardError(f"{f.label}: a number above 0")
            if f.key != "memory_gb" and value != int(value):
                raise CardError(f"{f.label}: a whole number")
        elif not isinstance(value, str) or len(value) > 300:
            raise CardError(f"{f.label}: a text")
        elif f.kind == "choice" and value not in {o["value"] for o in f.options}:
            raise CardError(f"{f.label}: not one of the choices")
        value = value.strip() if isinstance(value, str) else value
        if value != f.value:
            f.value, f.by = value, BY_YOU


def _options(values: list[str] | dict[str, str]) -> list[dict[str, str]]:
    pairs = values.items() if isinstance(values, dict) else ((v, v) for v in values)
    return [{"value": k, "label": v} for k, v in pairs]


def typed(question: dict[str, Any], value: Any) -> Any:
    """An answer of the model in the type a question has; None when it is none."""
    kind, text = question.get("type"), str(value).strip()
    if kind == "bool":
        return value if isinstance(value, bool) else text.lower() in ("true", "yes", "ja", "1", "on", "an")
    if kind == "int":
        found = re.search(r"-?\d+", text)
        return int(found[0]) if found else None
    if kind == "list":
        return [str(v) for v in value] if isinstance(value, list) else [v.strip() for v in text.split(",") if v.strip()]
    if kind == "choice":
        return next((o for o in question.get("options") or [] if str(o).lower() == text.lower()), None)
    return (
        text if kind in ("string", "text") else None
    )  # a secret is never said in a chat, storage is picked in the form


class Cards:
    """Makes the cards of one question and carries out the ones that are confirmed."""

    def __init__(self, api: Api, view: View, reader: Reader, question: str = ""):
        self.api, self.view, self.reader, self.question = api, view, reader, question

    async def make(self, name: str, args: dict[str, Any]) -> Card:
        maker = getattr(self, f"_{name}", None)
        if maker is None:
            raise Refused("unknown tool")
        try:
            card = await maker(args)
        except ApiError as e:
            raise Refused(str(e)[:200]) from e
        card.plan["asked"] = (name, args)
        return card

    def _machine(self, name: Any, virtual: str = "") -> dict[str, Any]:
        """``virtual``: what a physical host cannot do, so it is refused."""
        m = self.view.by.get(str(name or ""))
        if m is None:
            raise Refused("no such machine")
        if virtual and m["type"] == "host":
            raise Refused(f"{m['name']} is a physical host: Proxer cannot {virtual}")
        return m

    async def _spec(self, name: str) -> dict[str, Any]:
        return (await self.api.get(f"/api/vms/{quote(name)}"))["vm"]

    # --- a new machine ------------------------------------------------------------------------------------
    def _free(self, stem: str) -> str:
        stem = re.sub(r"[^a-z0-9-]+", "-", stem.lower()).strip("-")[:50]
        stem = re.sub(r"^[^a-z]+", "", stem) or "machine"
        name, i = stem, 2
        while name in self.view.by:
            name, i = f"{stem}-{i}", i + 1
        return name

    @staticmethod
    def _match_os(wanted: str, offered: dict[str, str]) -> str | None:
        """The image meant by "debian", "Debian 13" or "ubuntu 24": all words have to fit, the newest wins."""
        parts = re.findall(r"[a-z]+|\d+(?:\.\d+)?", wanted.lower().replace("linux", ""))
        fits = [i for i, name in offered.items() if parts and all(
            re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z])", f"{i} {name}".lower()) for p in parts)]
        return max(fits, key=lambda i: ([float(x) for x in re.findall(r"\d+(?:\.\d+)?", i)], -len(i)), default=None)

    async def _propose_create_machine(self, a: dict[str, Any]) -> Card:
        settings = await self.api.get("/api/settings")
        recipe = None
        if a.get("recipe"):
            recipe = next((e for e in self.reader.offers if e["id"] == a["recipe"]), None) \
                or hubsearch.named(self.reader.offers, str(a["recipe"]))
            if recipe is None:
                raise Refused(f"the hub has no recipe {a['recipe']}; use search_hub")
        modules: list[tuple[dict, dict]] = []
        notes, wanted = [], [str(s) for s in a.get("software") or [] if str(s).strip()]
        for text in wanted:
            hit = hubsearch.named([e for e in self.reader.offers if e["kind"] != "image"], text)
            if hit is None:
                notes.append(f"The hub has nothing for “{text}”. It is left out.")
            elif hit["kind"] == "app" and recipe is None and len(wanted) == 1:
                recipe = hit
            elif hit["kind"] == "app":
                notes.append(f"{hit['name']} is an app of its own. Add it after the machine is there.")
            else:
                modules.append((hit, {}))
        if wanted and not modules and recipe is None:
            return await self._report_missing({"what": ", ".join(wanted)}, wish.Place(
                "", "container" if a.get("type") == "container" else "virtual machine", str(a.get("os") or "")))
        if recipe and recipe["kind"] == "app":
            return await self._app(recipe, a, None, a.get("answers") or {}, settings)
        if recipe and recipe["kind"] == "module":
            modules.insert(0, (recipe, a.get("answers") or {}))

        container = a.get("type") == "container" and not (recipe and recipe["kind"] == "image")
        install: list[dict] = []
        if container:
            offered = {t["id"]: f"{t['os']} {t['os_version']}" for t in (
                await self.api.maybe("/api/container-templates")).get("templates") or []}
            default = DEFAULT_CONTAINER_TEMPLATE
        else:
            there = (await self.api.maybe("/api/images")).get("images") or []
            offered = {i["id"]: i["name"] for i in there if not i.get("appliance")}
            hub_images = {e["id"]: e for e in self.reader.offers if e["kind"] == "image"}
            default = settings["default_image"] if settings["default_image"] in offered else next(
                iter(offered), DEFAULT_IMAGE)
            if recipe and recipe["kind"] == "image":
                default = recipe["id"]
                offered.setdefault(recipe["id"], recipe["name"])
            elif a.get("os") and not self._match_os(a["os"], offered):
                offered |= {i: e["name"] for i, e in hub_images.items() if self._match_os(a["os"], {i: e["name"]})}
            if default not in offered and default in hub_images:
                offered[default] = hub_images[default]["name"]
            have = {i["id"] for i in there}
            install += [hub_images[i] for i in offered if i not in have and i in hub_images]
        image = self._match_os(a["os"], offered) if a.get("os") else None
        if a.get("os") and not image:
            notes.append(f"There is no image for “{a['os']}”. This is the one Proxer uses otherwise.")
        if not offered and not container:
            raise Refused("there is no image to create a machine from; add one on the page Images")
        offered.setdefault(default, default)
        image = image or default

        questions: list[str] = []
        picked = []
        for entry, answers in modules:
            asks = await self.reader.questions(entry)
            given = {k: v for k in answers if k in asks and (v := typed(asks[k], answers[k])) is not None}
            questions += [f"{entry['name']}: {q.get('label') or k}" for k, q in asks.items()
                          if q.get("required") and k not in given and q.get("default") in (None, "", [])]
            picked.append({"id": entry["id"], "inputs": given})
            if not entry["installed"]:
                install.append(entry)
        fields = self._size_fields(a, settings, container)
        fields[0].value = a.get("name") or self._free(
            modules[0][0]["id"] if modules else recipe["id"] if recipe else "container" if container else "vm")
        fields.insert(1, Field("image", "System", image, BY_YOU if a.get("os") and not any(
            "There is no image" in n for n in notes) else BY_PROXER, "choice", _options(offered), True))
        if modules:
            fields.append(Field("software", "Software", ", ".join(e["name"] for e, _ in modules), BY_YOU))
        for (entry, _), got in zip(modules, picked, strict=True):
            asks = await self.reader.questions(entry) if got["inputs"] else {}
            fields += [Field(f"answer-{entry['id']}-{k}", str(asks[k].get("label") or k), str(v), BY_YOU)
                       for k, v in got["inputs"].items()]
        card = Card(
            "create",
            "New container" if container else "New virtual machine",
            "Create",
            fields=fields,
            notes=notes,
            form=True,
            plan={
                "type": "container" if container else "vm",
                "modules": picked,
                "install": [{"id": e["id"], "kind": e["kind"]} for e in install],
            },
        )
        if questions:
            card.only_form = True
            card.notes.append(f"More is asked in the form: {', '.join(questions)}.")
        if any(e["kind"] != "image" for e in install):
            card.notes.append("Comes from the hub first: " + ", ".join(
                e["name"] for e in install if e["kind"] != "image") + ".")
        await self._fits(card, settings)
        return card

    def _size_fields(self, a: dict[str, Any], settings: dict, container: bool, size: dict | None = None) -> list[Field]:
        size = size or {}
        root = DEFAULT_CONTAINER_GB if container else (settings.get("default_layout") or {}).get("root_gb") or 20
        out = [
            Field("name", "Name", "", _by(a, "name"), editable=True),
            Field(
                "cores",
                "Cores",
                a.get("cores") or size.get("cores") or (1 if container else 2),
                _by(a, "cores"),
                "number",
                editable=True,
            ),
            Field(
                "memory_gb",
                "Memory",
                a.get("memory_gb") or gb(size.get("memory_mb") or (1024 if container else 2048)),
                _by(a, "memory_gb"),
                "number",
                editable=True,
                unit="GB",
            ),
            Field(
                "disk_gb",
                "Disk",
                a.get("disk_gb") or max(size.get("root_gb") or 0, root),
                _by(a, "disk_gb"),
                "number",
                editable=True,
                unit="GB",
            ),
            Field(
                "node",
                "Node",
                a.get("node") or settings["default_node"],
                _by(a, "node"),
                "choice",
                _options(sorted({*self.view.nodes, settings["default_node"]})),
                True,
            ),
            Field(
                "storage", "Storage", a.get("storage") or settings["default_storage"], _by(a, "storage"), editable=True
            ),
        ]
        if a.get("id"):
            out.append(Field("vmid", "VM ID", a["id"], BY_YOU, "number", editable=True))
        return out

    @staticmethod
    def _machine_spec(card: Card) -> dict[str, Any]:
        v = {f.key: f.value for f in card.fields}
        if not NAME_RE.match(str(v["name"])):
            raise CardError("Name: lowercase letters, digits and hyphens, and it starts with a letter")
        return {
            "name": v["name"],
            "type": card.plan["type"],
            "cores": int(v["cores"]),
            "memory_mb": round(float(v["memory_gb"]) * 1024),
            "disk": {"size_gb": int(v["disk_gb"]), "storage": v["storage"] or None},
            "node": v["node"],
            **({"image": v["image"]} if v.get("image") else {}),
            **({"vmid": int(v["vmid"])} if v.get("vmid") else {}),
            "modules": card.plan.get("modules") or [],
        }

    async def _fits(self, card: Card, settings: dict) -> None:
        """Too little memory, a full storage: on the card before somebody confirms it."""
        try:
            plan = await self.api.send("POST", "/api/plan/preview", self._machine_spec(card) | {"modules": []})
            card.warnings += [w["text"] for w in plan.get("warnings") or []]
        except (ApiError, CardError):
            pass  # the run says it too

    async def _install(self, card: Card) -> dict[str, Any]:
        """What the card needs from the hub and is not here yet. Returns the answers by id."""
        out = {}
        image = card.value("image")
        for e in card.plan.get("install") or []:
            if e["kind"] == "image":
                if e["id"] == image:
                    out[e["id"]] = await self.api.send("POST", f"/api/hub/images/{e['id']}/add", {})
            else:
                kind = "app-sets" if e["kind"] == "app" else "modules"
                out[e["id"]] = await self.api.send("POST", f"/api/hub/{kind}/{e['id']}/install", {})
        return out

    async def _do_create(self, card: Card) -> None:
        spec = self._machine_spec(card)
        await self._install(card)
        await self.api.send("POST", "/api/vms", spec)
        card.plan["saved"] = True
        card.machine, card.href = spec["name"], machine_href(spec["name"], "vm")
        await self._start(card, "deploy", spec["name"])

    # --- an app ---------------------------------------------------------------------------------------------
    async def _app(self, entry: dict, a: dict[str, Any], machine: str | None, answers: dict, settings: dict) -> Card:
        """An app asks more than fits on a card (passwords, storage, a database): its card opens the form, filled in."""
        asks = await self.reader.questions(entry)
        given = {k: v for k in answers if k in asks and (v := typed(asks[k], answers[k])) is not None}
        fields = []
        if machine:
            fields.append(Field("machine", "Machine", machine, BY_YOU))
        else:
            detail = await self.api.maybe(f"/api/app-sets/{entry['id']}") or await self.api.maybe(
                f"/api/hub/app-sets/{entry['id']}")
            fields = self._size_fields(
                a, settings, a.get("type") == "container", (detail.get("set") or {}).get("machine")
            )
            fields[0].value = a.get("name") or self._free(entry["id"])
            fields[0].label = "New machine"
        fields += [Field(f"answer-{k}", str(asks[k].get("label") or k), str(v), BY_YOU) for k, v in given.items()]
        rest = [str(q.get("label") or k) for k, q in asks.items() if k not in given]
        card = Card(
            "app",
            f"Add {entry['name']}",
            "Continue in the form",
            machine,
            fields,
            form=True,
            only_form=True,
            plan={
                "app": entry["id"],
                "name": entry["name"],
                "values": given,
                "type": a.get("type") or "vm",
                "install": [] if entry["installed"] else [{"id": entry["id"], "kind": "app"}],
            },
        )
        if rest:
            card.notes.append(f"The form also asks: {', '.join(rest[:8])}{', ...' if len(rest) > 8 else ''}.")
        if not machine:
            await self._fits(card, settings)
        return card

    async def _propose_install_app(self, a: dict[str, Any]) -> Card:
        m = self._machine(a.get("machine"))
        entry = hubsearch.named([e for e in self.reader.offers if e["kind"] != "image"], str(a.get("app") or ""))
        if entry is None:
            raise Refused(f"the hub has nothing for {a.get('app')}; use search_hub, then report_missing")
        if entry["kind"] == "app":
            return await self._app(entry, {}, m["name"], {}, await self.api.get("/api/settings"))
        where = "hosts" if m["type"] == "host" else "vms"
        data = await self.api.get(f"/api/{where}/{quote(m['name'])}")
        if any(x["id"] == entry["id"] for x in data.get("modules_effective") or []):
            raise Refused(f"{entry['name']} is already on {m['name']}")
        asks = await self.reader.questions(entry)
        missing = [str(q.get("label") or k) for k, q in asks.items()
                   if q.get("required") and q.get("default") in (None, "", [])]
        card = Card("install", f"Install {entry['name']} on {m['name']}", "Install", m["name"], [
            Field("app", "Software", entry["name"], BY_YOU), Field("machine", "Machine", m["name"], BY_YOU)], notes=[
                "All its settings are the defaults. You can change them on the page of the machine."],
            href=machine_href(m["name"], m["type"]), plan={
                "module": entry["id"], "where": where,
                "install": [] if entry["installed"] else [{"id": entry["id"], "kind": "module"}]})
        if missing:
            card.only_form, card.form, card.action = True, True, "Continue on the machine's page"
            card.notes = [f"It needs more than a card can ask: {', '.join(missing)}."]
        return card

    async def _do_install(self, card: Card) -> None:
        await self._install(card)
        path = f"/api/{card.plan['where']}/{quote(card.machine or '')}"
        data = await self.api.get(path)
        spec = data.get("vm") or data.get("host")
        spec["modules"] = [*spec["modules"], {"id": card.plan["module"], "inputs": {}}]
        await self.api.send("PUT", path, spec)
        card.plan["saved"] = True
        await self._start(card, "configure", card.machine, {"only": [card.plan["module"]]})

    # --- a machine that is there ----------------------------------------------------------------------------
    async def _propose_change_machine(self, a: dict[str, Any]) -> Card:
        m = self._machine(a.get("name"), "change its size")
        what, mode, value = a.get("what"), a.get("mode"), a.get("value")
        labels = {"cores": ("Cores", ""), "memory_gb": ("Memory", "GB"), "disk_gb": ("Disk", "GB")}
        if what not in labels or mode not in ("set_to", "increase_by", "decrease_by") or not isinstance(value, int):
            raise Refused("what, mode and value are needed")
        spec = await self._spec(m["name"])
        now = self._size(spec, what)
        new = value if mode == "set_to" else now + value if mode == "increase_by" else now - value
        if new == now:
            raise Refused(f"{m['name']} already has {now} {labels[what][1] or 'cores'}".strip())
        if new <= 0:
            raise Refused(f"{m['name']} has only {now}, so {new} is not possible")
        if what == "disk_gb" and new < now:
            raise Refused(f"a disk can only grow; the one of {m['name']} has {now} GB")
        card = Card(
            "change",
            f"Change {m['name']}",
            "Change",
            m["name"],
            [
                Field(
                    what,
                    labels[what][0],
                    new,
                    BY_YOU,
                    "number",
                    editable=True,
                    was=now,
                    unit=labels[what][1],
                )
            ],
            href=machine_href(m["name"], m["type"]),
            plan={"what": what},
        )
        plan = await self.api.send("POST", "/api/plan/preview", self._resized(spec, what, new))
        if plan.get("replace"):
            raise Refused("this would delete the machine and build it again; it has to be done on its page")
        if bad := next((c for c in plan.get("changes") or [] if c["kind"] == "error"), None):
            raise Refused(bad.get("note") or "Proxmox does not allow this")
        if plan.get("unmanaged"):
            raise Refused(f"{m['name']} was imported and is not managed by Proxer yet")
        card.notes += list(dict.fromkeys(c["note"] for c in plan.get("changes") or [] if c.get("note")))
        others = [c["field"] for c in plan.get("changes") or [] if c.get("field") and c.get("spec_field") not in (
            "cores", "memory_mb", "disk") and c["field"] not in ("cores", "memory_mb", "disk_gb")]
        if others:
            card.notes.append(f"Saved earlier and not rolled out yet, so it changes too: {', '.join(others)}.")
        card.warnings += [w["text"] for w in plan.get("warnings") or []]
        return card

    @staticmethod
    def _size(spec: dict[str, Any], what: str) -> int | float:
        return (
            spec["cores"]
            if what == "cores"
            else gb(spec["memory_mb"])
            if what == "memory_gb"
            else spec["disk"]["size_gb"]
        )

    @staticmethod
    def _resized(spec: dict[str, Any], what: str, value: float) -> dict[str, Any]:
        return {**spec, **({"cores": int(value)} if what == "cores" else {"memory_mb": round(value * 1024)}
                           if what == "memory_gb" else {"disk": {**spec["disk"], "size_gb": int(value)}})}

    async def _do_change(self, card: Card) -> None:
        what, name = card.plan["what"], card.machine or ""
        spec, f = await self._spec(name), card.fields[0]
        if self._size(spec, what) != f.was:
            raise CardError(f"{name} was changed in the meantime. Ask again.")
        if what == "disk_gb" and f.value < f.was:
            raise CardError("a disk can only grow")
        new = self._resized(spec, what, f.value)
        if (await self.api.send("POST", "/api/plan/preview", new)).get("replace"):
            raise CardError("this would delete the machine and build it again; do it on its page")
        await self.api.send("PUT", f"/api/vms/{quote(name)}", new)
        card.plan["saved"] = True
        await self._start(card, "apply", name)

    async def _propose_power(self, a: dict[str, Any]) -> Card:
        m = self._machine(a.get("name"), "switch it")
        words = {"start": ("Start", "start"), "stop": ("Shut down", "shutdown"), "restart": ("Restart", "reboot")}
        if a.get("action") not in words:
            raise Refused("action is start, stop or restart")
        label, action = words[a["action"]]
        card = Card("power", f"{label} {m['name']}", label, m["name"], href=machine_href(m["name"], m["type"]),
                    plan={"action": action})
        if action != "start" and m["apps"]:
            card.notes.append(f"{', '.join(m['apps'])} {'is' if len(m['apps']) == 1 else 'are'} not reachable "
                              f"{'until it is back' if action == 'reboot' else 'then'}.")
        return card

    async def _do_power(self, card: Card) -> None:
        await self._start(card, "power", card.machine, {"action": card.plan["action"]})

    async def _propose_delete_machine(self, a: dict[str, Any]) -> Card:
        m = self._machine(a.get("name"), "delete it. Remove it on its page")
        spec = await self._spec(m["name"])
        backups = await self.api.maybe("/api/backups")
        mine = next((b for b in backups.get("machines") or [] if b["name"] == m["name"]), {})
        disks = [spec["disk"]["size_gb"], *(d["size_gb"] for d in spec.get("disks") or [])]
        usage = await self.api.maybe(f"/api/usage/machine/{quote(m['name'])}")
        users = [f"{u['kind']} {u['id']}" for u in usage.get("used_by") or []
                 if u["kind"] in ("app", "certificate", "integration", "job")
                 and not {"every machine", "DNS record"} & set(u.get("how") or [])]  # what follows by itself
        last = when((mine.get("last") or {}).get("time"))
        card = Card("delete", f"Delete {m['name']}", "Delete for good", m["name"], [
            Field("vmid", "VM ID", spec["vmid"] or "not on Proxmox"),
            Field("disks", "Disks", ", ".join(f"{d} GB" for d in disks)),
            Field("backup", "Last backup", last or ("not known" if backups.get("error") or not backups else "none"))],
            danger=True, warnings=["The machine and all data on its disks are deleted on Proxmox."],
            plan={"vmid": spec["vmid"]}, href="#/machines")
        if m["apps"]:
            card.fields.append(Field("apps", "Runs on it", ", ".join(m["apps"])))
        if users:
            card.warnings.append(f"Used by: {', '.join(users)}.")
        if spec.get("imported"):
            card.notes.append("It was imported: when Proxer does not manage it yet, it stays on Proxmox.")
        return card

    async def _do_delete(self, card: Card) -> None:
        name, vmid = card.machine or "", card.plan["vmid"]
        if (await self._spec(name))["vmid"] != vmid:
            raise CardError(f"{name} is another machine by now. Ask again.")
        await self.api.send("DELETE", f"/api/vms/{quote(name)}")
        card.plan["saved"] = True
        if vmid:
            await self._start(card, "apply", name, {"allow_destroy": True, "destroy_vmids": [vmid]})
        else:
            card.state = "done"

    async def _propose_update(self, a: dict[str, Any]) -> Card:
        report = (await self.api.get("/api/updates")).get("vms") or {}
        known = {n: v["summary"] for n, v in report.items() if v.get("ok") and n in self.view.by}
        open_ = {n: s for n, s in known.items() if s["packages"] or s.get("images_outdated")}
        if a.get("name"):
            name = self._machine(a["name"])["name"]
            if name in known and name not in open_:
                raise Refused(f"{name} has no open updates")
            s = known.get(name)
            return Card("update", f"Update {name}", "Update", name, [Field("packages", "Packages", (
                f"{s['packages']}, {s['security']} of them for security" if s else "not checked yet"))], notes=[
                    "The machine is not restarted. A backup first is a good idea before a big update."],
                href="#/updates", plan={"options": {}})
        if known and not open_ and len(known) == len(self.view.by):
            raise Refused("no machine has open updates")
        return Card(
            "update",
            "Update all machines",
            "Update all",
            None,
            [
                Field(n, n, f"{s['packages']} packages, {s['security']} for security")
                for n, s in sorted(open_.items())[:20]
            ],
            notes=["One machine after the other. None is restarted."],
            href="#/updates",
            plan={"options": {"all": True}},
        )

    async def _do_update(self, card: Card) -> None:
        await self._start(card, "upgrade", card.machine, card.plan["options"])

    async def _propose_backup(self, a: dict[str, Any]) -> Card:
        m = self._machine(a.get("name"), "back it up through Proxmox")
        report = await self.api.maybe("/api/backups")
        if (
            report
            and not report.get("error")
            and not [s for s in report.get("storages") or [] if s.get("enabled", True)]
        ):
            raise Refused("no storage for backups is set up; see the page Backups")
        mine = next((b for b in report.get("machines") or [] if b["name"] == m["name"]), {})
        return Card("backup", f"Back up {m['name']}", "Back up now", m["name"], [
            Field("last", "Last backup", when((mine.get("last") or {}).get("time")) or "none")], href="#/backups")

    async def _do_backup(self, card: Card) -> None:
        await self._start(card, "vm-backup", card.machine)

    # --- a proxy host ------------------------------------------------------------------------------------------
    async def _propose_proxy_host(self, a: dict[str, Any]) -> Card:
        found = (await self.api.get("/api/integrations")).get("integrations") or []
        proxies = {
            i["id"]: i["name"] or i["id"] for i in found if i["enabled"] and "proxy" in i.get("capabilities", [])
        }
        if not proxies:
            raise Refused("no reverse proxy is connected; it is added under External services")
        domain = str(a.get("domain") or "").lower().rstrip(".")
        if any(h["domain"] == domain for h in await self.reader.proxy_hosts()):
            raise Refused(f"there already is a proxy entry for {domain}")
        target = str(a.get("target") or "").strip()
        m = self.view.by.get(target)
        if m is None:
            try:
                ipaddress.ip_address(target)
            except ValueError:
                raise Refused(f"no machine {target}, and it is no IP address") from None
        port = a.get("port") or (await self._port(m, domain) if m else None)
        certs = [c for c in (await self.api.maybe("/api/secrets", kind="certificate")) or [] if isinstance(c, dict)]
        offered = {"": "none (http)"} | {c["name"]: c["name"] for c in certs}
        best = await self._certificate(domain, set(offered))
        fields = [Field("domain", "Domain", domain, BY_YOU, editable=True),
                  Field("target", "Leads to", target, BY_YOU),
                  Field("port", "Port", port, _by(a, "port"), "number", editable=True),
                  Field("certificate", "Certificate", best, kind="choice", options=_options(offered), editable=True)]
        if len(proxies) > 1:
            fields.append(
                Field("proxy", "On", next(iter(proxies)), kind="choice", options=_options(proxies), editable=True)
            )
        card = Card("proxy", f"Open {domain}", "Add", m["name"] if m else None, fields, notes=[
            f"The name {domain} has to lead to the proxy. Set it on your DNS server, or on the page DNS records."],
            href="#/proxy", plan={"proxy": next(iter(proxies)), "vm": m["name"] if m else None})
        if not port:
            card.notes.insert(0, "Proxer does not know the port. Enter it.")
        return card

    async def _port(self, m: dict[str, Any], domain: str) -> int | None:
        """The port of what runs there: of the application the domain is named after, its web address, an entry on the
        proxy, or the one port its modules open."""
        opens = {app: {p["port"] for p in (await self.api.maybe(f"/api/modules/{app}")).get("ports") or []}
                 for app in m["apps"]}
        if len(same := next((p for app, p in opens.items() if app in domain), set())) == 1:
            return same.pop()
        if m["type"] != "host" and (p := port_of((await self._spec(m["name"])).get("web"))):
            return p
        if known := next((h["port"] for h in await self.reader.proxy_hosts() if h["machine"] == m["name"]), None):
            return known
        ports = set().union(*opens.values())
        return ports.pop() if len(ports) == 1 else None

    async def _certificate(self, domain: str, there: set[str]) -> str:
        """A certificate of the secret store that is for this domain, by the certificates Proxer renews."""
        found = (await self.api.maybe("/api/certificates")).get("certificates") or []
        parent = "*." + domain.partition(".")[2]
        for c in found:
            c = c.get("certificate") or c
            entry = c.get("secret") or f"certs/{c.get('id')}"
            if entry in there and {domain, parent} & set(c.get("domains") or []):
                return entry
        return ""

    async def _do_proxy(self, card: Card) -> None:
        v = {f.key: f.value for f in card.fields}
        if not v["port"]:
            raise CardError("Port: enter the port of the application")
        proxy, cert = v.get("proxy") or card.plan["proxy"], v.get("certificate") or None
        vm = card.plan["vm"]
        await self.api.send("POST", f"/api/integrations/{proxy}/proxy/hosts", {
            "domains": [v["domain"]], **({"vm": vm} if vm else {"forward_host": v["target"]}),
            "forward_port": int(v["port"]), "certificate": cert, "ssl_forced": bool(cert), "http2": bool(cert),
            "websockets": True})
        card.plan["saved"] = True
        await self._start(card, "proxy-apply", proxy, {"delete": False})

    # --- what it cannot do ------------------------------------------------------------------------------------
    async def _propose_energy_measure(self, a: dict[str, Any]) -> Card:
        raise Refused("Proxer knows no energy saving measures for this homelab yet")

    async def _report_missing(self, a: dict[str, Any], new: wish.Place | None = None) -> Card:
        """``new``: the machine that was to be made for it."""
        what = str(a.get("what") or "this")[:120]
        said = self.question.lower()
        named = [m for m in self.view.machines if guard.has(said, m["name"])][:3]
        places = [await self._place(m) for m in named] or ([new] if new else [])
        blocks = [b for b in wish.BLOCKS if any(e["id"] == b for e in self.reader.offers)]
        near = hubsearch.search([e for e in self.reader.offers if e["id"] not in blocks], what, 4, 2)
        return Card(
            "missing",
            f"Not in the hub: {what}",
            state="info",
            notes=[
                "This small model only uses what is there. A large model can write it: copy this text into Claude or "
                "Codex. That works best when they are connected to Proxer through MCP."
            ],
            links=[
                {"label": "Connect an agent", "doc": "agents"},
                {"label": "Write a module", "href": "#/modules/new"},
            ],
            prompt=wish.prompt(what, self.question, places, near, blocks),
        )

    async def _place(self, m: dict[str, Any]) -> wish.Place:
        """A machine as somebody has to know it who writes a module for it."""
        host = m["type"] == "host"
        data = await self.api.maybe(f"/api/{'hosts' if host else 'vms'}/{quote(m['name'])}")
        vm = data.get("vm") or {}
        if host:
            system = ((data.get("connection") or {}).get("facts") or {}).get("os_name")
        else:  # what the last look at its updates found there, before what it was made from
            seen = ((await self.api.maybe("/api/updates")).get("vms") or {}).get(m["name"]) or {}
            system = seen.get("os") or (None if vm.get("imported") else vm.get("image"))
        offered = {e["id"] for e in self.reader.offers}
        kind = {"host": "physical machine", "container": "container"}.get(m["type"], "virtual machine")
        return wish.Place(m["name"], kind, str(system or ""), [x for x in m["apps"] if x in offered],
                          bool(vm.get("appliance")))

    # --- doing it ---------------------------------------------------------------------------------------------
    async def _start(self, card: Card, action: str, target: str | None, options: dict | None = None) -> None:
        job = await self.api.send("POST", "/api/jobs", {"action": action, "target": target, "options": options or {},
                                                        "queue": True})
        card.run, card.state = job["id"], "running"

    async def confirm(self, card: Card) -> None:
        """Carry out what the card shows. Raises CardError or ApiError when it cannot be started; ``plan.saved`` says
        whether the workspace was changed before that."""
        await getattr(self, f"_do_{card.kind}")(card)
        if card.state == "working":
            card.state = "done"

    async def open_form(self, card: Card) -> str:
        """The same in the form of the page, filled in and not saved. Returns its address."""
        await self._install(card)
        if card.kind == "install":
            return f"{machine_href(card.machine or '', 'host' if card.plan['where'] == 'hosts' else 'vm')}" \
                   f"/add-module/{card.plan['module']}"
        new = None if card.kind == "app" and card.machine else self._machine_spec(card)
        if card.kind == "create":
            kind, data = "machine", new
        else:
            app = card.plan["app"]
            detail = await self.api.get(f"/api/app-sets/{app}")
            taken = {x["app"]["id"] for x in (await self.api.get("/api/apps"))["apps"]} | {"new"}
            ident, i = app[:28], 2
            while ident in taken:
                ident, i = f"{app[:28]}-{i}", i + 1
            if new:
                new.pop("modules")
                new.setdefault("image", (await self.api.get("/api/settings"))["default_image"])
            kind, data = "app", {"id": ident, "name": card.plan["name"], "set": app, "version": detail["version"],
                                 "machine": card.machine or new["name"], "values": card.plan["values"],
                                 **({"new_machine": new} if new else {})}
        draft = f"{int(time.time()):x}{secrets.token_hex(4)}"
        await self.api.send("PUT", f"/api/drafts/{draft}", {"kind": kind, "data": data})
        return f"#/{'apps' if kind == 'app' else 'vms'}/draft/{draft}"
