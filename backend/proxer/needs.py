"""What each function of Proxer needs before it works, and whether that is there (GET /api/needs).

One entry per function: what it does, its needs with their state, what happens without them, and what is good to know
before somebody relies on it. The texts are in ``FEATURES``, the checks in ``Checker``. The UI shows an entry on the
page of the function and all of them on the page Requirements; an agent reads the same through MCP. The section "What
needs what" of docs/user-guide.md has the same functions (a test compares them).

Most answers come from the workspace. Proxmox is asked for a few things (storages, rights, the test network); when it
does not answer they are ``unknown``, never ``missing``. Other applications are not asked: what their last check said
counts.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from . import connectionchecks, nasbackup
from .engine import EngineError
from .engine.backups import backup_storages, connections, covering_jobs, pbs_config
from .engine.modules import base_id
from .engine.restoretest import network_problem
from .integrations import IntegrationError, provider_class
from .models import VM, Host, Integration, JobDef
from .proxmox import ProxmoxError

if TYPE_CHECKING:
    from .engine.service import Engine

log = logging.getLogger(__name__)
DOCS = "https://github.com/Bernotese/proxer/blob/main/docs/user-guide.md"
TTL = 15.0


class Feature(NamedTuple):
    title: str
    area: str
    text: str  # what it does, one sentence
    href: str  # its page in the UI
    without: str  # what happens when a required need is missing
    notes: tuple[str, ...]  # good to know before relying on it
    doc: str  # the anchor in the user guide


FEATURES: dict[str, Feature] = {
    "machines": Feature(
        "New virtual machines", "Machines", "Creates VMs on Proxmox from an image.", "#/machines",
        "A rollout stops: there is nothing to create the machine from.",
        ("An image has to be built once before the first machine can use it. Containers need none.",
         "A VM with DHCP is reached at the address its guest agent reports. A static address works without it.",
         "Changing the image, the node or the storage of the first disk builds the VM anew. Its disks are lost, and "
         "Proxer asks before."),
        "create-a-machine"),
    "containers": Feature(
        "New LXC containers", "Machines", "Creates containers from the system templates of Proxmox.", "#/machines",
        "A new container cannot be created. Existing ones are not affected.",
        ("Containers are always unprivileged, so they cannot mount NFS shares and are no place for a router or a file "
         "server. Use a VM for those.",
         "A later change of the user or the SSH keys does not reach a container that exists: use the module users."),
        "containers-lxc"),
    "app_updates": Feature(
        "App updates", "Apps", "Installs a newer version of an app, after a backup of its machines.", "#/apps",
        "The update stops before it changes anything, unless you take the tick at the backup away.",
        ("The backup comes first: when it fails, the app stays as it is.",
         "Proxmox cannot back up a physical host. Back it up yourself and take the tick away.",
         "The backup holds whole machines. Going back to it also takes back everything else on them, and data on a NAS "
         "is not part of it.",
         "A new major version of the database (such as PostgreSQL 17 to 18) is refused, because it could not read the "
         "old data."),
        "apps-finished-applications"),
    "app_address": Feature(
        "Addresses for apps", "Apps", "Gives an app a DNS name, a proxy host and a certificate.", "#/apps",
        "The app is reached at the address and port of its machine.",
        ("Each part is optional: a DNS name also works without a proxy, then the port stays in the address.",
         "A certificate needs the proxy. A new one also needs a DNS connection that can prove the name to "
         "Let's Encrypt.",
         "A record or proxy host Proxer did not create is left alone until you take it over."),
        "apps-finished-applications"),
    "updates": Feature(
        "Update and vulnerability checks", "Machines", "Reads pending packages, newer container images and known "
        "vulnerabilities on every running machine.", "#/updates",
        "",
        ("A check only reads. Nothing is installed until you start an update.",
         "Machines that are off or cannot be reached are left out, and the page says so.",
         "Updating packages makes no backup first. Start one before a big update, or put a backup step in front of it "
         "in a job.",
         "Images from a private registry are not compared: Proxer asks registries without a login."),
        "updates-packages-and-containers"),
    "image_updates": Feature(
        "Newer versions of container images", "Machines", "Writes a newer version of an image into the workspace and "
        "rolls it out, after a backup.", "#/updates",
        "The update stops before anything changes on the machine, unless you take the tick at the backup away.",
        ("New versions are found by the update check, so run that first.",
         "Read the release notes before a new major version: Proxer does not know them.",
         "A new major version of a database is never offered, because its data has to be moved."),
        "take-over-a-newer-image-version"),
    "dns": Feature(
        "DNS records", "Network", "Sets the DNS records of your machines on your DNS server.", "#/dns",
        "Proxer sets no records.",
        ("Saving a record changes nothing on the DNS server. The job or Apply does.",
         "A machine without a known address gets no record. With DHCP that is until Proxer has seen it once.",
         "Records Proxer did not create are never changed until you take them over."),
        "17-integrations-dns-records-for-your-machines"),
    "proxy": Feature(
        "Proxy hosts", "Network", "Sets up which domain leads to which machine on Nginx Proxy Manager.", "#/proxy",
        "Proxer sets up no proxy hosts.",
        ("Proxer does not install the proxy, it manages one that runs.",
         "A proxy host needs a DNS record that points to the proxy. Proxer sets it only with a DNS connection.",
         "The account on the proxy must not use two-factor authentication.",
         "Proxy hosts are not part of the drift check. Put a proxy check into a job on a schedule to watch them."),
        "18-integrations-nginx-proxy-manager"),
    "certificates": Feature(
        "Certificates", "Network", "Gets certificates from Let's Encrypt and renews them.", "#/certificates",
        "No certificate can be issued or renewed.",
        ("The domain has to be yours and its zone answered on the internet. The machines need not be reachable.",
         "Start with the staging switch on. Let's Encrypt allows 5 certificates per week for the same names.",
         "A certificate in the secret store is on no machine yet: the module ssl or a proxy host brings it there, and "
         "the job under After a renewal does it again each time."),
        "certificates"),
    "subnets": Feature(
        "Free addresses", "Network", "Gives new machines the next free static address.", "#/subnets",
        "You type static addresses yourself, or machines use DHCP.",
        ("Proxer does not configure your router. Enter a range its DHCP server does not hand out.",
         "A device that is switched off and not reserved looks free. Reserve its address."),
        "subnets-and-addresses"),
    "machine_backups": Feature(
        "Backups of the machines", "Storage and backups", "Backs up whole VMs and containers through Proxmox.",
        "#/backups", "Your machines have no backup from Proxer, and app updates stop before they begin.",
        ("Physical hosts and folders on the NAS are not part of it. Use the module restic-backup for hosts, and the "
         "snapshots of the NAS.",
         "The backup server is not backed up itself. Proxer can build it again, its data is on the NAS.",
         "A container's volume is only in the backup when its Backup switch is on.",
         "Proxer never deletes a backup. The backup server thins them out by the retention you set.",
         "It works without a backup server too: a job step can name a Proxmox storage that may hold backups. App "
         "updates need the backup server."),
        "21-backups-of-the-machines"),
    "restore_tests": Feature(
        "Restore tests", "Storage and backups", "Restores a backup as an isolated copy and checks that it works.",
        "#/backups", "No restore test can run. The backups themselves are not affected.",
        ("The copy needs room for all disks on the default storage and free memory.",
         "Other runs wait until the test is over, and it reads the whole backup. Choose a quiet time.",
         "Machines with a device or folder of the host cannot be tested, because only root may restore them."),
        "restore-test-does-the-backup-really-work"),
    "own_backup": Feature(
        "Backups of Proxer itself", "Storage and backups", "Saves the workspace, the settings and the secrets every "
        "night.", "#/backups", "",
        ("Keep the passphrase outside of Proxer. Without it nobody can read an encrypted backup.",
         "Only encrypted backups are copied to the NAS, because they hold every secret.",
         "It does not hold your machines, and the backups of the machines do not hold it."),
        "13-backups-and-restore"),
    "nas": Feature(
        "Folders and shares on the NAS", "Storage and backups", "Creates datasets and shares on TrueNAS and opens them "
        "to your machines.", "#/storage", "Proxer creates no folders or shares. Machines can still mount shares "
        "you made yourself.",
        ("Works with TrueNAS 25.10 or newer, over https.",
         "LXC containers cannot mount NFS shares. Use a VM.",
         "Proxer never deletes a dataset. Remove it in TrueNAS when you no longer need it."),
        "20-integrations-truenas"),
    "space": Feature(
        "Warning before a disk is full", "Storage and backups", "Looks at the disks of the machines and the storages "
        "of Proxmox on a schedule.", "#/storage", "Nobody is warned when a disk runs full.",
        ("Network shares are not counted.",
         "A machine that should run and cannot be asked fails the check too."),
        "space-check-warn-before-a-disk-is-full"),
    "notifications": Feature(
        "Notifications", "Activity", "Tells you about failed runs, services that do not answer and more.",
        "#/notifications", "Failures are only visible in Proxer.",
        ("Each channel has its own list of events. News such as available updates are off in a new channel.",
         "A message is sent once. When the channel is down it is not repeated."),
        "notifications"),
    "drift": Feature(
        "Drift checks", "Machines", "Finds differences between the workspace and Proxmox.", "#/drift",
        "Changes made by hand are found only when you start a check yourself.",
        ("The software on a machine is only compared when that is ticked on the page of the machine.",
         "A check changes nothing. You decide whether to adopt, revert or fix."),
        "8-drift-adopt-revert-fix"),
    "service_checks": Feature(
        "Service checks", "Activity", "Asks every few minutes whether the services on your machines answer.",
        "#/machines", "Services are asked only during runs, so a failure in between goes unnoticed.",
        ("The checks come with the modules and app sets. A module without checks is not watched.",
         "A new check counts after the next run on the machine."),
        "service-checks-does-it-really-answer"),
    "connection_checks": Feature(
        "Watching external services", "Activity", "Asks every few minutes whether the DNS servers, proxies, NAS and "
        "backup servers you connected answer, and compares them once an hour with what Proxer wants on them.",
        "#/integrations", "An external service that is down is noticed when the next run fails.",
        ("One failure is no outage: you are told when the next try fails as well.",
         "Refused credentials are tried again after 15 minutes and then once an hour at most, so that the service does "
         "not lock Proxer out.",
         "Nothing is changed. Differences wait for you to apply them."),
        "external-services-do-they-answer"),
    "git_remote": Feature(
        "Mirror of the workspace", "Settings", "Pushes every change to a private git repository.", "#/settings/git",
        "The history of the workspace is only on this machine and in Proxer's own backups.",
        ("The mirror holds no secrets, so it does not replace Proxer's own backup.",
         "Proxer only pushes. Changes made in the repository do not come back."),
        "mirror-the-workspace-in-a-private-git-repository"),
}

# What an account that is limited to some machines reads: the functions it can use, without details of the rest.
LIMITED = ("app_updates", "image_updates", "updates", "machine_backups", "restore_tests")


def need(ok: bool | None, text: str, detail: str = "", href: str = "", *, optional: bool = False,
         action: str = "") -> dict[str, Any]:
    """``ok`` None: it could not be found out. ``href`` and ``action``: where to set it up and what the link says."""
    return {"text": text, "state": "unknown" if ok is None else "ok" if ok else "missing", "required": not optional,
            "detail": detail, "href": href, "action": action}


def state_of(needs: list[dict[str, Any]], used: bool) -> str:
    """ready, partly (something optional is missing), missing (it is in use and cannot work), unused (not set up, and
    nothing waits for it) or unknown."""
    required = [n["state"] for n in needs if n["required"]]
    if "missing" in required:
        return "missing" if used else "unused"
    if "unknown" in required:
        return "unknown"
    return "partly" if any(n["state"] == "missing" for n in needs) else "ready"


@dataclass
class Live:
    """What Proxmox said. ``error``: a question it did not answer; what was not asked after it is None or empty."""
    error: str = ""
    storages: list[dict] | None = None
    may_backup: bool | None = None
    templates: bool = False
    test_network: str | None = None
    built: list[str] | None = None


def ask_proxmox(engine: Engine) -> Live:
    s, live = engine.store.load_settings(), Live()
    try:
        c = engine.client(timeout=10)
        try:
            live.storages = backup_storages(c)
            perms = c.get("/access/permissions") or {}
            live.may_backup = any("VM.Backup" in (v or {}) for k, v in perms.items()
                                  if k in ("/", "/vms", f"/pool/{s.proxmox_pool}"))
            live.templates = any("vztmpl" in str(x.get("content") or "").split(",")
                                 for x in c.get(f"/nodes/{s.default_node}/storage") or [])
            live.test_network = network_problem(c, s.default_node)
        finally:
            c.close()
        live.built = sorted(i for i, versions in engine.image_versions().items() if versions)
    except (ProxmoxError, EngineError) as e:
        log.debug("needs: Proxmox did not answer: %s", type(e).__name__)
        live.error = str(e)  # what it said before that still counts
    return live


class Checker:
    """The needs of every function, checked once. ``sees``: the machines the account may see."""

    def __init__(self, engine: Engine, live: Live, passphrase_file: Path, sees: Callable[[str], bool]):
        self.engine, self.store, self.live = engine, engine.store, live
        self.settings = self.store.load_settings()
        self.passphrase_file = passphrase_file
        self.machines = [m for m in self.store.list_machines() if sees(m.name)]
        self.apps = [a for a in self.store.list_apps() if all(sees(n) for n in a.machines)]
        self.jobs = [j for j in self.store.list_jobdefs() if j.enabled]
        self.integrations = self.store.list_integrations()

    # --- parts several functions share -------------------------------------------------------------
    def with_step(self, action: str) -> list[JobDef]:
        return [j for j in self.jobs if any(st.action == action for stage in j.stages for st in stage.steps)]

    def scheduled(self, action: str) -> list[JobDef]:
        return [j for j in self.with_step(action) if j.triggers.schedules]

    def told(self, *events: str, jobs: list[JobDef] | None = None, what: str = "") -> dict[str, Any]:
        """Does somebody hear of it? A job can name channels of its own."""
        names = [c.name for c in self.settings.notifications if {*events} & {*c.events}]
        own = [j.name or j.id for j in jobs or [] if j.notify.discord or j.notify.channels]
        return need(bool(names or own), f"A notification channel that tells you {what}",
                    ", ".join(names) or (f"set in the job {', '.join(own)}" if own else ""),
                    "#/notifications", optional=True, action="Add a channel")

    def of_kind(self, capability: str) -> list[Integration]:
        out = []
        for i in self.integrations:
            try:
                if capability in provider_class(i).capabilities:
                    out.append(i)
            except IntegrationError:
                continue  # the page Connections says what is wrong with it
        return out

    def connection(self, capability: str, text: str, *, optional: bool = False) -> dict[str, Any]:
        """A connection that is switched on and whose last contact did not fail."""
        rows = self.of_kind(capability)
        on = [i for i in rows if i.enabled]
        if not on:
            if rows:
                return need(False, text, f"{', '.join(i.id for i in rows)} is switched off",
                            f"#/integrations/{rows[0].id}", optional=optional, action="Open the connection")
            return need(False, text, "", "#/integrations/new", optional=optional, action="Add a connection")
        failed = []
        for i in on:
            state = self.store.integration_state(i.id)
            health = connectionchecks.view(self.store, i, state, self.settings.connection_check_interval_min)
            last, note = state.get("status"), ""
            if health and (health["state"] == "down" or health["last_ok"]):  # one failure after an answer is no outage
                last = {"ok": health["state"] != "down", "message": health["message"]}
                note = ", not asked lately" if health["stale"] else ""
            if not last or last.get("ok"):
                return need(True, text, (i.name or i.id) + note, f"#/integrations/{i.id}", optional=optional)
            failed.append((i, str(last.get("message") or "the last check failed")))
        i, why = failed[0]
        return need(False, text, f"{i.name or i.id}: {why}", f"#/integrations/{i.id}", optional=optional,
                    action="Open the connection")

    def module(self, module_id: str, text: str) -> dict[str, Any]:
        there = module_id in self.store.modules()
        return need(there, text, "", f"#/modules/{module_id}" if there else "#/modules/~hub", optional=True,
                    action="Open the hub")

    def proxmox(self) -> dict[str, Any]:
        token = bool(self.engine.status.token())
        return need(bool(token and not self.live.error), "Proxmox answers",
                    self.live.error if token else "no API token yet", "#/settings/proxmox", action="Check the settings")

    def backup_place(self, storages: set[str] | None = None) -> dict[str, Any]:
        """Where backups go: to ``storages``, or without them where a backup goes that names no storage, as
        VmBackup.storage() picks it."""
        text = "A connected backup server that Proxmox can use"

        def say(ok: bool | None, detail: str, action: str = "Open Backups") -> dict[str, Any]:
            return need(ok, text, detail, "#/backups", action=action)

        names = sorted(storages or {c.storage for _, c in connections(self.store)})
        if not names:
            off = [i.id for i in self.integrations if not i.enabled and pbs_config(i) is not None]
            if off:
                return need(False, text, f"{', '.join(off)} is switched off", f"#/integrations/{off[0]}",
                            action="Open the connection")
            there = sorted({s["storage"] for s in self.live.storages or [] if s["type"] == "pbs"})
            return say(False, f"Proxmox has the storage {', '.join(there)}, but no connection here belongs to it"
                       if there else "", "Set up backups")
        if len(names) > 1 and not storages:
            return need(False, text, f"there are several ({', '.join(names)}), and a backup before an update cannot "
                        "choose. Switch off all but one", "#/integrations",
                        action="Open the connections")
        if self.live.storages is None:
            return say(None, f"Proxmox did not say: {self.live.error}")
        for name in names:
            rows = [s for s in self.live.storages if s["storage"] == name]
            if not rows:
                return say(False, f"the storage {name} is not in Proxmox yet", "Finish the setup")
            if not any(s["enabled"] and s["active"] for s in rows):
                return say(False, f"Proxmox cannot use the storage {name} right now")
        if self.live.may_backup is None:
            return say(None, f"Proxmox did not say: {self.live.error}")
        if not self.live.may_backup:
            return say(False, "Proxer's account on Proxmox may not back up machines yet", "Finish the setup")
        return say(True, ", ".join(names))

    # --- one method per function: (its needs, is it in use) --------------------------------------------
    def needs_machines(self) -> tuple[list, bool]:
        built, static = self.live.built, sorted(self.settings.templates)
        text = "An image that is built, or a static template"
        if static or built:
            image = need(True, text, ", ".join([*(built or []), *static]), "#/images")
        elif built is None:
            image = need(None, text, "Proxmox did not say which images are built", "#/images")
        else:
            image = need(False, text, "no image is built yet" if self.store.list_images() else "there is no image yet",
                         "#/images", action="Open Images")
        waiting = any(isinstance(m, VM) and not m.is_container and not m.vmid for m in self.machines)
        return [self.proxmox(), image], waiting

    def needs_containers(self) -> tuple[list, bool]:
        text = "A storage in Proxmox that holds container templates"
        if self.live.error:
            place = need(None, text, "Proxmox did not say", "#/settings/ready")
        else:
            place = need(self.live.templates, text, "" if self.live.templates else
                         "run the installer again on the Proxmox host, or proxer.sh --fix-permissions",
                         "#/settings/ready", action="See the checks")
        return [self.proxmox(), place], any(m.is_container and not m.vmid for m in self.machines
                                            if not isinstance(m, Host))

    def needs_app_updates(self) -> tuple[list, bool]:
        virtual = {m.name for m in self.machines if not isinstance(m, Host)}
        return [self.backup_place()], any(virtual & {*a.machines} for a in self.apps)

    def needs_app_address(self) -> tuple[list, bool]:
        return [self.connection("dns", "A DNS connection, for the name", optional=True),
                self.connection("proxy", "A proxy connection, for an address without a port", optional=True),
                self.connection("txt", "A DNS connection that can prove a name to Let's Encrypt, for new certificates",
                                optional=True)], False

    def needs_updates(self) -> tuple[list, bool]:
        jobs, every = self.scheduled("updates"), self.settings.updates_interval_hours
        alerts = self.settings.alerts.discord_webhook_secret
        told = self.told("vulns", "updates", jobs=jobs, what="about new vulnerabilities or updates")
        if alerts and told["state"] != "ok":
            told.update(state="ok", detail="Discord")
        return [need(bool(every or jobs), "A check on a schedule",
                     f"every {every} hours" if every else ", ".join(j.name or j.id for j in jobs),
                     "#/checks", optional=True, action="Switch it on"), told], bool(self.machines)

    def needs_image_updates(self) -> tuple[list, bool]:
        found = self.store.load_updates()
        virtual = [m.name for m in self.machines if not isinstance(m, Host)]
        used = any(c.get("newer") for n in virtual for c in (found.get(n) or {}).get("containers") or [])
        return [self.backup_place()], used

    def needs_dns(self) -> tuple[list, bool]:
        return [self.connection("dns", "A connection to your DNS server")], bool(self.of_kind("dns"))

    def needs_proxy(self) -> tuple[list, bool]:
        return [self.connection("proxy", "A connection to Nginx Proxy Manager"),
                self.connection("dns", "A DNS connection, so that the names lead to the proxy", optional=True),
                ], bool(self.of_kind("proxy"))

    def needs_certificates(self) -> tuple[list, bool]:
        return [self.connection("txt", "A DNS connection that can set TXT records, such as Cloudflare or Technitium"),
                self.module("ssl", "The module ssl, to put a certificate on a machine"),
                self.told("certificate_failed", "run_failed", what="when a renewal fails"),
                ], bool(self.store.list_certificates())

    def needs_subnets(self) -> tuple[list, bool]:
        nets = self.store.list_subnets()
        return [need(bool(nets), "A subnet with the range Proxer may use", ", ".join(n.name or n.id for n in nets),
                     "#/subnets" if nets else "#/subnets/new", action="Add a subnet")], False

    def needs_machine_backups(self) -> tuple[list, bool]:
        servers = {c.machine for _, c in connections(self.store)}
        mine = [m for m in self.machines if not isinstance(m, Host) and m.vmid and m.name not in servers]
        covered = covering_jobs(self.jobs, self.machines)
        left = [m.name for m in mine if m.name not in covered]
        text = "A job that backs up every machine on a schedule"
        if mine and not left:
            plan = need(True, text, ", ".join(sorted({j["name"] for m in mine for j in covered[m.name]})), "#/jobs")
        elif len(left) < len(mine):
            plan = need(False, text, f"not in any: {', '.join(left)}", "#/jobs", action="Open Jobs", optional=True)
        else:
            plan = need(bool(covered), text, "", "#/jobs", action="Open Jobs")
        # a step can name its storage, then it needs no connection
        steps = [st for j in self.scheduled("vm-backup") for stage in j.stages for st in stage.steps
                 if st.action == "vm-backup"]
        own = {str(st.options["storage"]) for st in steps if st.options.get("storage")}
        return [self.backup_place(own if own and all(st.options.get("storage") for st in steps) else None), plan,
                self.told("backup_failed", "run_failed", jobs=self.scheduled("vm-backup"), what="when a backup fails"),
                ], bool(mine)

    def needs_restore_tests(self) -> tuple[list, bool]:
        text = "The isolated test network on Proxmox"
        if self.live.error:
            net = need(None, text, "Proxmox did not say", "#/backups")
        else:
            net = need(not self.live.test_network, text, self.live.test_network or "", "#/backups",
                       action="Open Backups")
        plan = self.scheduled("restore-test")
        # a test reads the newest backup from any storage, so no connection to a backup server is needed
        there = sorted({s["storage"] for s in self.live.storages or [] if s["enabled"] and s["active"]})
        source = need(None if self.live.storages is None else bool(there), "A storage in Proxmox that holds backups",
                      "Proxmox did not say" if self.live.storages is None else ", ".join(there), "#/backups",
                      action="Set up backups")
        return [source, net,
                need(bool(plan), "A job that tests on a schedule", ", ".join(j.name or j.id for j in plan), "#/checks",
                     optional=True, action="Switch it on")], bool(self.with_step("restore-test"))

    def needs_own_backup(self) -> tuple[list, bool]:
        target = self.settings.own_backup.nfs
        last = nasbackup.last(self.store.root) if target else None
        failed = bool(last and last.get("target") == target and not last.get("ok"))
        return [need(self.passphrase_file.exists(), "A passphrase, so that the backups are encrypted",
                     "" if self.passphrase_file.exists() else
                     "run `proxer backup --set-passphrase` in the container", "#/backups", optional=True,
                     action="Open Backups"),
                need(bool(target) and not failed, "A copy on another machine",
                     f"the last copy to {target} failed" if failed else target or
                     "the backups are lost together with the disk of the container", "#/backups", optional=True,
                     action="Open Backups"),
                self.told("backup_failed", what="when a backup fails")], True

    def needs_nas(self) -> tuple[list, bool]:
        return [self.connection("nas", "A connection to TrueNAS"),
                self.module("nfs", "The module nfs, to mount a share on a machine")], bool(self.of_kind("nas"))

    def needs_space(self) -> tuple[list, bool]:
        jobs = self.scheduled("space-check")
        return [need(bool(jobs), "A job that checks on a schedule", ", ".join(j.name or j.id for j in jobs),
                     "#/checks", action="Switch it on"),
                self.told("space_low", "run_failed", jobs=jobs, what="when a disk is almost full")], False

    def needs_notifications(self) -> tuple[list, bool]:
        rows = self.settings.notifications
        return [need(bool(rows), "A channel: Discord, ntfy, e-mail or a webhook", ", ".join(c.name for c in rows),
                     "#/notifications", action="Add a channel"),
                need(bool(self.settings.public_url), "The public URL of Proxer, for links in the messages",
                     self.settings.public_url or "", "#/settings/proxer", optional=True, action="Set it")], False

    def needs_drift(self) -> tuple[list, bool]:
        every, jobs = self.settings.drift_interval_min, self.scheduled("drift")
        return [need(bool(every or jobs), "A check on a schedule", f"every {every} minutes" if every else
                     ", ".join(j.name or j.id for j in jobs), "#/checks", action="Switch it on"),
                self.told("drift", what="about new drift")], False

    def needs_service_checks(self) -> tuple[list, bool]:
        every, mods = self.settings.service_check_interval_min, self.store.modules()
        baseline = self.store.load_baseline()
        watched = sum(any((m := mods.get(base_id(i))) and m.checks for i, _, _ in self.store.selections(vm, baseline))
                      for vm in self.machines)
        return [need(bool(every), "A check every few minutes", f"every {every} minutes" if every else "switched off",
                     "#/checks", action="Switch it on"),
                need(bool(watched), "Software with service checks", f"on {watched} of {len(self.machines)} machines"
                     if watched else "", "#/modules", optional=True, action="Open Modules"),
                self.told("service", what="when a service does not answer")], bool(watched)

    def needs_connection_checks(self) -> tuple[list, bool]:
        every = self.settings.connection_check_interval_min
        on = [i for i in self.store.list_integrations() if i.enabled]
        return [need(bool(every), "A check every few minutes", f"every {every} minutes" if every else "switched off",
                     "#/checks", action="Switch it on"),
                need(bool(on), "A connection to an external service", ", ".join(i.name or i.id for i in on),
                     "#/integrations/new", action="Add a connection"),
                self.told("connection", what="when a service does not answer")], bool(on)

    def needs_git_remote(self) -> tuple[list, bool]:
        url = self.settings.git_remote.url
        return [need(bool(url), "A private repository that knows Proxer's SSH key", url or "", "#/settings/git",
                     action="Set it up")], False


def report(checker: Checker, limited: bool = False) -> list[dict[str, Any]]:
    out = []
    for ident, f in FEATURES.items():
        if limited and ident not in LIMITED:
            continue
        needs, used = getattr(checker, f"needs_{ident}")()
        if limited:  # names of storages, jobs and channels, and pages that are closed to this account
            needs = [{**n, "detail": "", "href": "", "action": ""} for n in needs]
        out.append({"id": ident, "title": f.title, "area": f.area, "text": f.text, "href": f.href,
                    "state": state_of(needs, used), "used": used, "needs": needs, "without": f.without,
                    "notes": list(f.notes), "doc": f"{DOCS}#{f.doc}"})
    return out


class Needs:
    """Keeps what Proxmox said for a moment: several pages ask at the same time."""

    def __init__(self, engine: Engine, passphrase_file: Path):
        self.engine, self.passphrase_file = engine, passphrase_file
        self._lock = threading.Lock()
        self._live: tuple[float, str | None, Live] | None = None

    def live(self, fresh: bool = False) -> Live:
        with self._lock:
            head = self.engine.store.head()  # changed settings lead to another Proxmox
            if fresh or self._live is None or self._live[1] != head or time.monotonic() - self._live[0] > TTL:
                self._live = (time.monotonic(), head, ask_proxmox(self.engine))
            return self._live[2]

    def report(self, sees: Callable[[str], bool], limited: bool = False, fresh: bool = False) -> list[dict[str, Any]]:
        return report(Checker(self.engine, self.live(fresh), self.passphrase_file, sees), limited)
