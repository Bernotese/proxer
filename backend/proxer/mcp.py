"""MCP server: Proxer's API as tools for AI agents (Model Context Protocol, Streamable HTTP).

Endpoint: ``POST /api/mcp`` with ``Authorization: Bearer <API token>``. It speaks JSON-RPC 2.0 and answers
every request with a single JSON response (no server-sent stream, no sessions): ``initialize``,
``ping``, ``tools/list`` and ``tools/call``.

Every tool is a thin wrapper around one REST endpoint, and a tool call *is* that REST call, made
in-process with the caller's own token. So the token's scope (read, write, admin, secrets), the secret
store's environment rules, the audit log and the engine's safety rules apply exactly as they do for
the API; this module adds no permission of its own. ``tools/list`` only shows the tools the token's
scope can use.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)
SERVER_INFO = {"name": "proxer", "title": "Proxer homelab control"}
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = (
    "Proxer manages a Proxmox homelab: VMs (vms/*.yaml), OS images, software on the guests through modules, "
    "pipelines (jobs) and a secret store. The workspace in git is the desired state, Proxmox is read live. "
    "Typical flow: read with list_vms / get_vm / get_schema('vm'), change the spec with save_vm, look at "
    "rollout_preview (what a deploy would do, stage by stage), then start_job('deploy') and follow it with "
    "get_job. Jobs run one at a time. Destroying or recreating VMs needs explicit options and is refused "
    "otherwise. Secret values are only returned by reveal_secret and every reveal is audited."
)
MAX_TEXT = 60_000  # characters of one tool result (job logs are cut from the front)


def _q(v: Any) -> str:
    return quote(str(v), safe="")


@dataclass
class Tool:
    name: str
    description: str
    method: str
    path: Callable[[dict], str]
    props: dict[str, dict] = field(default_factory=dict)
    required: list[str] = field(default_factory=list)
    body: Callable[[dict], Any] | None = None
    query: Callable[[dict], dict] | None = None
    sample: str = ""  # a concrete path for the scope check in tools/list
    read_only: bool = True
    destructive: bool = False
    post: Callable[[Any, dict], Any] | None = None  # shape the answer

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description,
                "inputSchema": {"type": "object", "properties": self.props, "required": self.required,
                                "additionalProperties": False},
                "annotations": {"readOnlyHint": self.read_only, "destructiveHint": self.destructive,
                                "openWorldHint": False}}


S = {"type": "string"}
OBJ = {"type": "object"}


def _job_tail(data: Any, args: dict) -> Any:
    """A job with only the last ``tail`` log lines (default 200) and without the raw event stream."""
    if not isinstance(data, dict):
        return data
    n = int(args.get("tail") or 200)
    log = data.get("log") or []
    out = {k: v for k, v in data.items() if k not in ("log", "events")}
    out["log_lines"] = len(log)
    out["log"] = log[-n:]
    keep = ("plan", "change", "vm", "drift", "host", "upgrade")
    results = [e for e in data.get("events") or [] if e.get("type") in keep
               or (e.get("type") == "task" and e.get("status") != "ok")]
    out["results"] = results[-200:]
    return out


def _recent(data: Any, args: dict) -> Any:
    return data[: int(args.get("limit") or 20)] if isinstance(data, list) else data


TOOLS: list[Tool] = [
    # --- overview ----------------------------------------------------------------------------
    Tool("whoami", "Who this token is: name, scope (read/write/admin/secrets) and secret-store access.",
         "GET", lambda a: "/api/auth/me", sample="/api/auth/me"),
    Tool("proxer_info", "Proxer version, workspace path and whether the Proxmox token and SSH key are set.",
         "GET", lambda a: "/api/info", sample="/api/info"),
    Tool("proxer_update_check", "Before an update of Proxer itself (read-only, starts nothing): installed version, "
         "what an update installs, releases in between, free disk space, rollback points, the commands root runs. "
         "lookup=true also asks the repository for its releases.",
         "GET", lambda a: "/api/update" + ("?lookup=true" if a.get("lookup") else ""),
         {"lookup": {"type": "boolean"}}, sample="/api/update"),
    Tool("get_schema", "JSON Schema of a workspace file type, to build valid input for save_vm and others.",
         "GET", lambda a: f"/api/schema/{_q(a['kind'])}",
         {"kind": {"type": "string", "enum": ["vm", "host", "image", "module", "settings", "baseline", "job",
                                              "certificate"]}},
         ["kind"], sample="/api/schema/vm"),
    Tool("history", "The last commits of the workspace (every spec change is one).", "GET",
         lambda a: "/api/history", sample="/api/history"),
    # --- machines ----------------------------------------------------------------------------
    Tool("list_vms", "Every VM in the spec with its settings, modules, VM ID and last known address.",
         "GET", lambda a: "/api/vms", sample="/api/vms"),
    Tool("get_vm", "One VM from the spec.", "GET", lambda a: f"/api/vms/{_q(a['name'])}",
         {"name": S}, ["name"], sample="/api/vms/x"),
    Tool("status", "Live state from Proxmox: power, CPU, memory, uptime, addresses and drift per VM.",
         "GET", lambda a: "/api/status", sample="/api/status"),
    Tool("save_vm", "Create or replace a VM spec (vms/<name>.yaml, committed to git). Changes nothing on "
                    "Proxmox until a job runs. Get the format with get_schema('vm').",
         "PUT", lambda a: f"/api/vms/{_q(a['vm'].get('name', ''))}", {"vm": OBJ}, ["vm"],
         body=lambda a: a["vm"], sample="/api/vms/x", read_only=False),
    Tool("delete_vm", "Remove a VM from the spec. The VM keeps running on Proxmox until an apply with "
                      "allow_destroy removes it.", "DELETE", lambda a: f"/api/vms/{_q(a['name'])}",
         {"name": S}, ["name"], sample="/api/vms/x", read_only=False, destructive=True),
    Tool("list_hosts", "Physical hosts (machines Proxmox does not know, reached over SSH) with their modules, the "
                       "result of the last connection check and the supported systems.", "GET",
         lambda a: "/api/hosts", sample="/api/hosts"),
    Tool("save_host", "Create or replace a physical host (hosts/<name>.yaml, committed to git). Changes nothing on "
                      "the machine. Get the format with get_schema('host'). A new host needs its bootstrap package "
                      "run by a person, then check_host.",
         "PUT", lambda a: f"/api/hosts/{_q(a['host'].get('name', ''))}", {"host": OBJ}, ["host"],
         body=lambda a: a["host"], sample="/api/hosts/x", read_only=False),
    Tool("check_host", "Log in to a physical host once and read distribution, architecture and hardware. The first "
                       "success connects it: from then on runs include the host.",
         "POST", lambda a: f"/api/hosts/{_q(a['name'])}/check", {"name": S}, ["name"], sample="/api/hosts/x/check",
         read_only=False),
    Tool("rollout_preview", "What a deploy would do, stage by stage, without changing anything: spec commits since "
                            "the last rollout, Proxmox changes (create/update/resize/replace/destroy), the modules "
                            "each guest would run, and the last drift check. Optional vm limits it to one machine.",
         "GET", lambda a: "/api/rollout", {"vm": S}, query=lambda a: {"vm": a["vm"]} if a.get("vm") else {},
         sample="/api/rollout"),
    Tool("plan", "The Proxmox plan only: what an apply would change right now.", "GET", lambda a: "/api/plan",
         sample="/api/plan"),
    Tool("get_drift", "The last drift check: where Proxmox or a guest differs from the spec.", "GET",
         lambda a: "/api/drift", sample="/api/drift"),
    Tool("adopt_drift", "Write the value Proxmox has for one drifted field into the spec (one commit) instead of "
                        "reverting Proxmox. field and expected come from get_drift or plan (field, current). "
                        "Proxmox is read again: if the value is no longer the expected one, nothing is written and "
                        "the answer (409) carries the value it has now.",
         "POST", lambda a: "/api/drift/adopt",
         {"vm": S, "field": S, "expected": {"description": "the item's `current` value, exactly as returned"}},
         ["vm", "field", "expected"],
         body=lambda a: {"vm": a["vm"], "field": a["field"], "expected": a.get("expected")},
         sample="/api/drift/adopt", read_only=False),
    # --- import of existing Proxmox VMs --------------------------------------------------------
    Tool("import_candidates", "VMs on Proxmox (templates left out): already in the spec (managed_by) or importable.",
         "GET", lambda a: "/api/import/vms", sample="/api/import/vms"),
    Tool("import_preview", "What importing these VM IDs would write: the spec per VM, what cannot be mapped or is "
                           "missing (unmapped) and conflicts (name or VM ID taken, invalid name). names maps a VM ID "
                           "to another machine name. Changes nothing.",
         "POST", lambda a: "/api/import/vms/preview", {"vmids": {"type": "array", "items": {"type": "integer"}},
                                                        "names": OBJ}, ["vmids"],
         body=lambda a: {"vmids": a["vmids"], "names": a.get("names") or {}}, sample="/api/import/vms/preview"),
    Tool("import_vms", "Import VMs into the spec (vms/<name>.yaml, one commit), linked by VM ID. Needs confirm=true "
                       "after import_preview. Changes nothing on Proxmox: an imported VM stays read-only for Proxer "
                       "until manage_imported_vm adds the 'proxer' tag.",
         "POST", lambda a: "/api/import/vms", {"vmids": {"type": "array", "items": {"type": "integer"}},
                                                "names": OBJ, "confirm": {"type": "boolean"}}, ["vmids", "confirm"],
         body=lambda a: {"vmids": a["vmids"], "names": a.get("names") or {}, "confirm": a.get("confirm") is True},
         sample="/api/import/vms", read_only=False),
    Tool("manage_imported_vm", "Hand an imported VM over to Proxer: adds the 'proxer' tag to the VM on Proxmox. From "
                               "then on apply, configure, power and destroy act on it. vmid must be the VM's ID; "
                               "needs confirm=true. Ask the user first.",
         "POST", lambda a: f"/api/vms/{_q(a['name'])}/manage",
         {"name": S, "vmid": {"type": "integer"}, "confirm": {"type": "boolean"}}, ["name", "vmid", "confirm"],
         body=lambda a: {"vmid": a["vmid"], "confirm": a.get("confirm") is True},
         sample="/api/vms/x/manage", read_only=False, destructive=True),
    # --- images, modules ---------------------------------------------------------------------
    Tool("list_images", "OS images (cloud image to template) and their built versions.", "GET",
         lambda a: "/api/images", sample="/api/images"),
    Tool("list_modules", "Modules (software a VM can get: docker, nginx, postgresql, ...) with inputs and usage.",
         "GET", lambda a: "/api/modules", sample="/api/modules"),
    Tool("get_module", "One module: inputs, steps, templates.", "GET", lambda a: f"/api/modules/{_q(a['id'])}",
         {"id": S}, ["id"], sample="/api/modules/x"),
    # --- hub ---------------------------------------------------------------------------------
    Tool("hub_list", "The hub: modules, images and sets that can be installed, what is installed here (state hub, "
                     "modified or own) and which updates are available.",
         "GET", lambda a: "/api/hub", sample="/api/hub"),
    Tool("hub_preview", "A module version of the hub before installing it: inputs, steps, every shell line it runs, "
                        "the diff of each file against the installed module, and missing requirements.",
         "GET", lambda a: f"/api/hub/modules/{_q(a['id'])}", {"id": S, "version": S}, ["id"],
         query=lambda a: {"version": a["version"]} if a.get("version") else {}, sample="/api/hub/modules/x"),
    Tool("hub_install", "Install a module from the hub into the workspace (modules/<id>/, one commit). Modules it "
                        "requires are installed with it unless with_requires is false.",
         "POST", lambda a: f"/api/hub/modules/{_q(a['id'])}/install",
         {"id": S, "version": S, "with_requires": {"type": "boolean"}}, ["id"],
         body=lambda a: {k: a[k] for k in ("version", "with_requires") if a.get(k) is not None},
         sample="/api/hub/modules/x/install", read_only=False),
    Tool("hub_update", "Update an installed hub module (default: to the newest version this Proxer can run). A module "
                       "that was changed here needs mode: replace (take the new version, drop the local changes) or "
                       "keep (leave the files, only record the new version).",
         "POST", lambda a: f"/api/hub/modules/{_q(a['id'])}/update",
         {"id": S, "version": S, "mode": {"type": "string", "enum": ["replace", "keep"]}}, ["id"],
         body=lambda a: {k: a[k] for k in ("version", "mode") if a.get(k) is not None},
         sample="/api/hub/modules/x/update", read_only=False, destructive=True),
    Tool("hub_remove", "Remove a module from the workspace. Refused while a machine, a physical host, the baseline, a "
                       "job definition or an image's defaults uses it (the answer lists them).",
         "DELETE", lambda a: f"/api/hub/modules/{_q(a['id'])}", {"id": S}, ["id"],
         sample="/api/hub/modules/x", read_only=False, destructive=True),
    # --- certificates ------------------------------------------------------------------------
    Tool("list_certificates", "Let's Encrypt certificates Proxer issues and renews (DNS-01): domains, DNS connection, "
                              "target secret and status (state valid/expiring/expired/failed/never, expiry, last "
                              "result and error, next renewal).",
         "GET", lambda a: "/api/certificates", sample="/api/certificates"),
    Tool("get_certificate", "One certificate definition with its status.", "GET",
         lambda a: f"/api/certificates/{_q(a['id'])}", {"id": S}, ["id"], sample="/api/certificates/x"),
    Tool("save_certificate", "Create or replace a certificate definition (certificates/<id>.yaml, committed). Issues "
                             "nothing: use start_job('certificate', id) afterwards. See get_schema('certificate'); "
                             "try staging: true first (Let's Encrypt's production limits are strict).",
         "PUT", lambda a: f"/api/certificates/{_q(a['id'])}", {"id": S, "certificate": OBJ}, ["id", "certificate"],
         body=lambda a: {**a["certificate"], "id": a["id"]}, sample="/api/certificates/x", read_only=False),
    Tool("delete_certificate", "Remove a certificate definition. Its entry in the secret store stays.", "DELETE",
         lambda a: f"/api/certificates/{_q(a['id'])}", {"id": S}, ["id"], sample="/api/certificates/x",
         read_only=False, destructive=True),
    # --- updates -----------------------------------------------------------------------------
    Tool("get_updates", "Last update check per VM: pending apt packages (security ones marked), reboot needed, "
                        "Docker images and compose stacks with newer versions.",
         "GET", lambda a: "/api/updates", sample="/api/updates"),
    Tool("get_vulnerabilities", "Known vulnerabilities per VM from the last scan (runs with start_job('updates')): "
                                "advisory, CVE, severity, package, installed and fixed version, and fix: fixable (an "
                                "apt update fixes it; install with start_job('upgrade', target, {packages: [...]}), "
                                "which upgrades only these apt packages and leaves compose stacks alone), "
                                "pending, none, image-update, rebuild.",
         "GET", lambda a: "/api/vulns",
         {"severity": {"type": "string", "enum": ["critical", "high", "medium", "low", "negligible", "unknown"]},
          "fixable": {"type": "boolean"}},
         query=lambda a: {k: a[k] for k in ("severity", "fixable") if k in a}, sample="/api/vulns"),
    # --- jobs --------------------------------------------------------------------------------
    Tool("start_job", "Start a run. Actions: plan, apply (Proxmox), configure (modules on guests), check (modules, "
                      "read-only), deploy (apply + configure), drift, updates (check), upgrade (install updates; "
                      "options.pilot = a machine name stages it: that machine first, a health check of at most "
                      "options.health_timeout seconds, then the others one by one, stopping at the first failure), "
                      "image-build (target = image id), power (options.action = start|stop|shutdown|reboot|reset), "
                      "destroy, dns-check (DNS records of the connections: what is missing, different or in "
                      "conflict; read-only) and dns-apply (create and update them; target = connection id), "
                      "proxy-check and proxy-apply (proxy hosts and certificates of a proxy connection, the same "
                      "way), "
                      "nas-check and nas-apply (datasets, volumes and shares of a NAS connection, the same way). "
                      "certificate (issue or renew a Let's Encrypt certificate: target = certificate id, "
                      "or none for every enabled one that is due; options.force). "
                      "apply/deploy take options allow_destroy, allow_replace (replace = a VM whose image, "
                      "disk storage or node changed is destroyed and built again: its disks are lost; ask the "
                      "user first). allow_replace needs replace_vms = [{vmid, changes}] with the replace changes "
                      "of the plan tool the user confirmed (field, current, desired, loses), or one target machine: "
                      "the run stops before it changes anything when its own plan replaces something else. "
                      "Only here: the steps of a job definition refuse both. Returns the job; follow it "
                      "with get_job.",
         "POST", lambda a: "/api/jobs",
         {"action": {"type": "string", "enum": ["plan", "apply", "configure", "check", "deploy", "destroy", "drift",
                                                "image-build", "power", "updates", "upgrade", "dns-check",
                                                "dns-apply", "proxy-check", "proxy-apply", "nas-check",
                                                "nas-apply", "certificate"]},
          "target": {"type": "string", "description": "VM name (image id; connection id for dns-*, proxy-* and "
                                                      "nas-*; "
                                                      "certificate id); omit for all"},
          "options": OBJ}, ["action"],
         body=lambda a: {"action": a["action"], "target": a.get("target"), "options": a.get("options") or {}},
         sample="/api/jobs", read_only=False, destructive=True),
    Tool("list_jobs", "The most recent runs (newest first).", "GET", lambda a: "/api/jobs",
         {"limit": {"type": "integer", "minimum": 1, "maximum": 200}}, post=_recent, sample="/api/jobs"),
    Tool("get_job", "One run: status, stages, structured results and the last log lines.", "GET",
         lambda a: f"/api/jobs/{_q(a['id'])}", {"id": S, "tail": {"type": "integer", "minimum": 1, "maximum": 5000}},
         ["id"], post=_job_tail, sample="/api/jobs/x"),
    Tool("cancel_job", "Ask a running job to stop after its current step.", "POST",
         lambda a: f"/api/jobs/{_q(a['id'])}/cancel", {"id": S}, ["id"], body=lambda a: {},
         sample="/api/jobs/x/cancel", read_only=False),
    Tool("list_job_defs", "Job definitions (pipelines of stages and steps) with their last runs.", "GET",
         lambda a: "/api/job-defs", sample="/api/job-defs"),
    Tool("run_job_def", "Run a job definition (pipeline) now, with optional params.", "POST",
         lambda a: f"/api/job-defs/{_q(a['id'])}/run", {"id": S, "params": OBJ}, ["id"],
         body=lambda a: {"params": a.get("params") or {}}, sample="/api/job-defs/x/run", read_only=False),
    # --- integrations ------------------------------------------------------------------------
    Tool("list_integrations", "Connections to external applications (DNS servers: Pi-hole, AdGuard Home, Technitium, "
                              "UniFi, Cloudflare; Nginx Proxy Manager; TrueNAS) with capabilities, last status "
                              "and the counts of the last check.", "GET",
         lambda a: "/api/integrations", sample="/api/integrations"),
    Tool("list_integration_types", "The providers a connection can use: type, capabilities, supported products and "
                                   "versions, what the credentials must be and the JSON Schema of `config`.", "GET",
         lambda a: "/api/integrations/types", sample="/api/integrations/types"),
    Tool("get_integration", "One connection with its last DNS check (items: ok, create, update, conflict, delete, "
                            "foreign), the records Proxer owns and the records it wants.", "GET",
         lambda a: f"/api/integrations/{_q(a['id'])}", {"id": S}, ["id"], sample="/api/integrations/x"),
    Tool("save_integration", "Create or replace a connection (integrations/<id>.yaml, committed). credentials.secret "
                             "names a secret-store entry you can read; the secret itself never goes into the file. "
                             "Changes nothing on the application until a dns-apply, proxy-apply or nas-apply job "
                             "runs.", "PUT",
         lambda a: f"/api/integrations/{_q(a['integration'].get('id', ''))}", {"integration": OBJ}, ["integration"],
         body=lambda a: a["integration"], sample="/api/integrations/x", read_only=False),
    Tool("delete_integration", "Remove a connection from the workspace. Records on the application stay.", "DELETE",
         lambda a: f"/api/integrations/{_q(a['id'])}", {"id": S}, ["id"], sample="/api/integrations/x",
         read_only=False, destructive=True),
    Tool("test_integration", "Connection test of a saved connection: log in and read the version. Returns "
                             "{ok, message}; TLS and permission problems are named in the message.", "POST",
         lambda a: f"/api/integrations/{_q(a['id'])}/test", {"id": S}, ["id"], body=lambda a: None,
         sample="/api/integrations/x/test", read_only=False),
    Tool("adopt_dns_record", "Take over a DNS record that is in conflict (it exists and is not Proxer's): Proxer may "
                             "change it from then on. expected = the value the record has now (from get_integration). "
                             "Changes nothing on the DNS server until the next dns-apply; ask the user first.", "POST",
         lambda a: f"/api/integrations/{_q(a['id'])}/dns/adopt",
         {"id": S, "name": S, "type": {"type": "string", "enum": ["A", "AAAA", "CNAME"]}, "expected": S},
         ["id", "name", "type", "expected"],
         body=lambda a: {"name": a["name"], "type": a["type"], "expected": a["expected"]},
         sample="/api/integrations/x/dns/adopt", read_only=False),
    Tool("get_proxy", "The proxy hosts of a proxy connection (Nginx Proxy Manager): the last check (items: ok, "
                      "create, update, conflict, error, delete, foreign; certificates), the wanted hosts with "
                      "their targets resolved and what Proxer owns. The wanted hosts are config.proxy_hosts of "
                      "the connection (save_integration); start a proxy-check job for fresh data.", "GET",
         lambda a: f"/api/integrations/{_q(a['id'])}/proxy", {"id": S}, ["id"], sample="/api/integrations/x/proxy"),
    Tool("adopt_proxy_host", "Take over a proxy host that is in conflict (it exists on the proxy and is not "
                             "Proxer's): Proxer may change it from then on. host_id and domains = what the check "
                             "showed. Changes nothing on the proxy until the next proxy-apply; ask the user first.",
         "POST", lambda a: f"/api/integrations/{_q(a['id'])}/proxy/adopt",
         {"id": S, "host_id": {"type": "integer"}, "domains": {"type": "array", "items": S}},
         ["id", "host_id", "domains"], body=lambda a: {"host_id": a["host_id"], "domains": a["domains"]},
         sample="/api/integrations/x/proxy/adopt", read_only=False),
    Tool("preview_proxy_import", "What an import of existing proxy hosts into a proxy connection would write: per "
                                 "host the entry, the settings that cannot be mapped and conflicts. "
                                 "Read-only.",
         "POST", lambda a: f"/api/integrations/{_q(a['id'])}/proxy/import/preview",
         {"id": S, "host_ids": {"type": "array", "items": {"type": "integer"}}}, ["id", "host_ids"],
         body=lambda a: {"host_ids": a["host_ids"]}, sample="/api/integrations/x/proxy/import/preview"),
    Tool("import_proxy_hosts", "Write existing proxy hosts into the connection's proxy_hosts (one commit) and mark "
                               "them as Proxer's. Changes nothing on the proxy. Review preview_proxy_import and ask "
                               "the user first.",
         "POST", lambda a: f"/api/integrations/{_q(a['id'])}/proxy/import",
         {"id": S, "host_ids": {"type": "array", "items": {"type": "integer"}}}, ["id", "host_ids"],
         body=lambda a: {"host_ids": a["host_ids"], "confirm": True}, sample="/api/integrations/x/proxy/import",
         read_only=False),
    Tool("get_nas", "The datasets, volumes, NFS and SMB shares of a NAS connection (TrueNAS): the last check (items: "
                    "ok, create, update, conflict, error, delete, foreign). The wanted ones are config.datasets, "
                    "config.nfs and config.smb of the connection (save_integration); start a nas-check job for "
                    "fresh data.", "GET",
         lambda a: f"/api/integrations/{_q(a['id'])}/nas", {"id": S}, ["id"], sample="/api/integrations/x/nas"),
    Tool("get_nas_overview", "The state of a NAS, read now: pools with capacity and health, disks with temperatures, "
                             "alerts, utilisation and whether an update is available.", "GET",
         lambda a: f"/api/integrations/{_q(a['id'])}/nas/overview", {"id": S}, ["id"],
         sample="/api/integrations/x/nas/overview"),
    Tool("adopt_nas_item", "Take over a dataset, volume or share on a NAS that is not Proxer's. A wanted one "
                           "(conflict) may be changed by the next nas-apply; any other is written into the connection "
                           "as it is. kind, key and share_id = what the check showed (kind, key, id). Changes "
                           "nothing on the NAS; ask the user first.",
         "POST", lambda a: f"/api/integrations/{_q(a['id'])}/nas/adopt",
         {"id": S, "kind": {"type": "string", "enum": ["dataset", "nfs", "smb"]}, "key": S,
          "share_id": {"type": "integer"}}, ["id", "kind", "key"],
         body=lambda a: {"kind": a["kind"], "key": a["key"], "id": a.get("share_id")},
         sample="/api/integrations/x/nas/adopt", read_only=False),
    # --- secret store ------------------------------------------------------------------------
    Tool("list_secrets", "Secret-store entries you may list: name, kind, environment, description, where used. "
                         "Never values.", "GET", lambda a: "/api/secrets",
         {"prefix": S, "env": S, "kind": S},
         query=lambda a: {k: a[k] for k in ("prefix", "env", "kind") if a.get(k)}, sample="/api/secrets"),
    Tool("get_secret", "Metadata of one entry (no value).", "GET", lambda a: f"/api/secrets/{a['name']}",
         {"name": S}, ["name"], sample="/api/secrets/x"),
    Tool("reveal_secret", "The value (and fields) of one entry. Needs read access to its environment; audited.",
         "POST", lambda a: f"/api/secrets/{a['name']}/reveal", {"name": S}, ["name"], body=lambda a: {},
         sample="/api/secrets/x/reveal"),
    Tool("put_secret", "Create or change an entry. value, or generate=true (with length) for a random password. "
                       "env only when creating (default: default).", "PUT", lambda a: f"/api/secrets/{a['name']}",
         {"name": S, "value": S, "kind": S, "description": S, "env": S, "generate": {"type": "boolean"},
          "length": {"type": "integer", "minimum": 8, "maximum": 256}}, ["name"],
         body=lambda a: {k: v for k, v in a.items() if k != "name"}, sample="/api/secrets/x", read_only=False),
    Tool("delete_secret", "Delete an entry from the secret store.", "DELETE", lambda a: f"/api/secrets/{a['name']}",
         {"name": S}, ["name"], sample="/api/secrets/x", read_only=False, destructive=True),
]
BY_NAME = {t.name: t for t in TOOLS}


class Rpc(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class McpServer:
    """Stateless JSON-RPC dispatcher. ``call_api(method, path, query, body)`` makes the in-process REST call
    with the caller's credentials and returns (status, json); ``allowed(method, path)`` is the scope check."""

    def __init__(self, version: str):
        self.version = version

    def visible(self, allowed: Callable[[str, str], bool]) -> list[Tool]:
        return [t for t in TOOLS if allowed(t.method, t.sample)]

    async def handle(self, msg: Any, allowed: Callable[[str, str], bool],
                     call_api: Callable[..., Any]) -> dict | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid JSON-RPC request")
        mid, method, params = msg.get("id"), msg["method"], msg.get("params")
        if "id" not in msg:  # a notification (initialized, cancelled, ...): nothing to answer
            return None
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _error(mid, -32602, "params must be an object")
        try:
            result = await self._dispatch(method, params, allowed, call_api)
        except Rpc as e:
            return _error(mid, e.code, e.message)
        except Exception as e:  # noqa: BLE001 - a JSON-RPC client gets a JSON-RPC error, never HTTP 500
            log.exception("MCP %s failed: %s", method, type(e).__name__)
            return _error(mid, -32603, "internal error")
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    async def _dispatch(self, method: str, params: dict, allowed, call_api) -> dict:
        if method == "initialize":
            asked = params.get("protocolVersion")
            return {"protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {**SERVER_INFO, "version": self.version}, "instructions": INSTRUCTIONS}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [t.spec() for t in self.visible(allowed)]}
        if method == "tools/call":
            return await self._call(params, call_api)
        if method in ("resources/list", "prompts/list"):
            return {method.split("/")[0]: []}
        raise Rpc(-32601, f"method not found: {method}")

    async def _call(self, params: dict, call_api) -> dict:
        tool = BY_NAME.get(str(params.get("name")))
        if tool is None:
            raise Rpc(-32602, f"unknown tool: {params.get('name')}")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            raise Rpc(-32602, "arguments must be an object")
        missing = [k for k in tool.required if k not in args]
        unknown = [k for k in args if k not in tool.props]
        if missing or unknown:
            return _text(f"invalid arguments: missing {missing or 'nothing'}, unknown {unknown or 'nothing'}", True)
        bad = [why for k, v in args.items() if (why := _type_error(k, v, tool.props[k]))]
        if bad:
            raise Rpc(-32602, "invalid arguments: " + "; ".join(bad))
        if tool.name == "save_vm" and not isinstance(args.get("vm"), dict):
            return _text("vm must be an object (see get_schema('vm'))", True)
        if "name" in tool.props and tool.name.endswith("_secret") and ".." in str(args.get("name", "")):
            return _text("invalid secret name", True)
        status, data = await call_api(tool.method, tool.path(args), tool.query(args) if tool.query else None,
                                      tool.body(args) if tool.body else None)
        if status >= 400:
            detail = data.get("detail") if isinstance(data, dict) else data
            return _text(f"HTTP {status}: {detail if isinstance(detail, str) else json.dumps(detail)}", True)
        if tool.post:
            data = tool.post(data, args)
        return _text(json.dumps(data, ensure_ascii=False, default=str), False, data)


_JSON_TYPES: dict[str, tuple[type, ...]] = {"string": (str,), "integer": (int,), "number": (int, float),
                                            "boolean": (bool,), "object": (dict,), "array": (list,)}


def _type_error(key: str, value: Any, prop: dict) -> str | None:
    """Why ``value`` does not fit the tool's input schema for ``key`` (type, enum, minimum, maximum)."""
    want = prop.get("type")
    types = _JSON_TYPES.get(want) if isinstance(want, str) else None
    if types and (not isinstance(value, types) or (isinstance(value, bool) and want != "boolean")):
        return f"{key} must be {'an' if want[0] in 'aeio' else 'a'} {want}"
    if isinstance(prop.get("enum"), list) and value not in prop["enum"]:
        return f"{key} must be one of {', '.join(map(str, prop['enum']))}"
    if want in ("integer", "number"):
        if "minimum" in prop and value < prop["minimum"]:
            return f"{key} must be at least {prop['minimum']}"
        if "maximum" in prop and value > prop["maximum"]:
            return f"{key} must be at most {prop['maximum']}"
    return None


def _text(text: str, is_error: bool, data: Any = None) -> dict:
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f"\n… cut at {MAX_TEXT} characters"
        data = None
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if isinstance(data, dict):
        out["structuredContent"] = data
    return out


def _error(mid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


async def asgi_call(app: Any, headers: dict[str, str], method: str, path: str, query: dict | None,
                    body: Any) -> tuple[int, Any]:
    """One REST call into ``app`` itself, with the given (auth) headers, through the full middleware."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://proxer.internal") as c:
        r = await c.request(method, path, params=query or None, json=body, headers=headers, timeout=120)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, r.text
