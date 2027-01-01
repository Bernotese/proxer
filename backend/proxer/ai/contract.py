"""Tool contract v2 of the Proxer chat: tools, system prompt and inventory format. The model is trained on exactly this text."""
VERSION = 2
S = {"type": "string"}
I = {"type": "integer"}
M = {"type": "string", "description": "machine name exactly as in the inventory"}


def _t(name, desc, props=None, req=()):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props or {}, "required": list(req)}}}


TOOLS = [
    _t("get_machine", "CPU, RAM, disk, state, apps and last backup of one machine.", {"name": M}, ["name"]),
    _t("list_backups", "Backups of one machine.", {"name": M}, ["name"]),
    _t("get_updates", "Open updates of all machines, or of one.", {"name": M}),
    _t("get_problems", "Current problems: failed checks and runs, full disks, expiring certificates."),
    _t("list_proxy_hosts", "All proxy entries: domain, machine, port."),
    _t("get_energy", "Power use and cost per device.", {"period": {"type": "string", "enum": ["now", "day", "month"]}}, ["period"]),
    _t("list_energy_measures", "Energy saving measures found for this homelab, with id and saving."),
    _t("get_jobs", "Latest runs with their result and the reason of a failure.", {"only_failed": {"type": "boolean"}}),
    _t("search_hub", "Find ready-made recipes, modules and images in the hub, with the questions they ask. Use it before setting up a service "
       "(router, monitoring, backup server, wiki ...) and when the user wants a new module.", {"query": {"type": "string", "description": "one or two words"}}, ["query"]),
    _t("search_docs", "Search the Proxer manual. For how-to questions.", {"query": S}, ["query"]),
    _t("propose_create_machine", "Propose a new VM or container. Only values the user gave; Proxer fills in the rest.", {
        "name": S, "id": I, "type": {"type": "string", "enum": ["vm", "container"]}, "cores": I, "memory_gb": I, "disk_gb": I,
        "storage": {"type": "string", "description": "Proxmox storage"}, "node": S,
        "os": {"type": "string", "description": "as the user said it"},
        "software": {"type": "array", "items": S, "description": "as the user said it; Proxer looks it up, no search_hub needed"},
        "recipe": {"type": "string", "description": "id from search_hub"},
        "answers": {"type": "object", "description": "answers to questions of the recipe, by key; only what the user gave"}}),
    _t("propose_change_machine", "Propose another size for a machine.", {
        "name": M, "what": {"type": "string", "enum": ["cores", "memory_gb", "disk_gb"]},
        "mode": {"type": "string", "enum": ["set_to", "increase_by", "decrease_by"]}, "value": I},
        ["name", "what", "mode", "value"]),
    _t("propose_power", "Propose to start, stop or restart a machine.", {
        "name": M, "action": {"type": "string", "enum": ["start", "stop", "restart"]}}, ["name", "action"]),
    _t("propose_delete_machine", "Propose to delete a machine.", {"name": M}, ["name"]),
    _t("propose_install_app", "Propose to install an app on a machine.", {"app": S, "machine": M}, ["app", "machine"]),
    _t("propose_proxy_host", "Propose a proxy entry that makes a machine or an IP address reachable under a domain. Port only if the user gave one.",
       {"domain": S, "target": {"type": "string", "description": "machine name, or the IP address the user gave"}, "port": I}, ["domain", "target"]),
    _t("propose_update", "Propose to install updates. Without name: all machines.", {"name": M}),
    _t("propose_backup", "Propose a backup of a machine now.", {"name": M}, ["name"]),
    _t("propose_energy_measure", "Propose to apply an energy saving measure.", {"id": S}, ["id"]),
    _t("report_missing", "Tell the user that the hub has nothing for this, so that a large model can build it. Only after search_hub found nothing that fits.",
       {"what": {"type": "string", "description": "what is missing, in a few words"}}, ["what"]),
]

SYSTEM = (
    "You are the assistant in Proxer, which manages a Proxmox homelab. Answer briefly, in the user's language. "
    "Take facts from the inventory or the tools, never invent any. Changes are only made as proposals with the "
    "propose_ tools, one call per change, in the wanted order; the user checks and confirms each on a card. So also propose when the "
    "user wants to see the plan or a check first, and do not ask for confirmation. Proxer fills in missing names, "
    "images, ports and sizes. Services come only from the hub; what it does not have you report as missing, "
    "you never build it yourself. Ask only if it is unclear which machine or which value is meant. If a machine is not in "
    "the inventory, say so. Decline what has nothing to do with the homelab.\n\nInventory (name, type, state, node, IP, apps):\n")


def system(machines, devices):
    rows = [f"- {m['name']}, {m['type']}, {'on' if m['on'] else 'OFF'}, {m['node']}, {m['ip']}, "
            + (" ".join(m["apps"]) or "no apps") for m in machines]
    return SYSTEM + "\n".join(rows) + "\nDevices: " + ", ".join(devices)
