# Proxer engine plan: from Terraform + Ansible to a native engine

Status: accepted · 2026-12-12

> **Status as of 0.10.** This is the design plan the native engine was built from in v0.2. It is
> kept as a record of the reasoning; sections 1 to 12 were corrected where the code went another
> way, and each such place says so. What the code does today is described in
> [architecture.md](architecture.md) and [user-guide.md](user-guide.md).
>
> Built since the plan: the engine itself (v0.2); least-privilege Proxmox role, pool and pinned
> certificate, update status and upgrades (v0.3); job definitions (pipelines) with schedules,
> webhooks and Discord notifications, the module editor, baseline (v0.4); the secret store with
> environments and an audit trail, users and roles, image customisation (v0.5); the rollout page,
> the MCP server, the vulnerability scan (v0.6); the system log (v0.7); see
> [Current roadmap](#14-current-roadmap) for what came with 0.8 and later. Modules added: ssh,
> firewall, motd, zsh, compose-app, container, apache, mariadb, nfs, router. With 0.12 the
> base setup and the router were split into one module per concern, and apt, sudo, journald, logrotate,
> unattended-upgrades, prometheus, grafana and portainer were added.
>
> Not built, although planned here: see [Current roadmap](#14-current-roadmap).

Proxer becomes the brain and base layer of the homelab: one place to define, build, deploy,
configure, observe and repair Proxmox VMs. Terraform and Ansible are replaced by a native
engine that talks to the Proxmox API directly and configures guests over SSH with lightweight
modules. The spec stays plain YAML in git, so it is still clean, diffable IaC that a person
or an AI can read and write.

## 1. Principles

1. **The spec is the code.** Everything Proxer manages is a YAML file in the workspace git
   repo (`vms/`, `images/`, `modules/`, `jobs/`). No hidden state file: the actual
   state is always read live from Proxmox and from the guests.
2. **Plan before apply, always.** Every change is computed as a list of typed changes
   (`create`, `update`, `resize`, `start`, `stop`, `replace`, `destroy`; a change that needs a
   reboot is an `update` with the note "takes effect after a reboot"). The UI,
   the API and the CLI show the same plan. Destructive changes need an explicit flag.
3. **Every action is check-then-fix.** VM fields and module steps both have a read-only
   *check* and a *fix*. That gives drift detection for free: drift = run only the checks.
4. **UI, API and code are equal.** The UI uses only the public REST API. Anything you can
   click you can `curl` or put in a file. OpenAPI at `/api/docs`, JSON Schema for every file.
5. **Structured events, not log text.** Jobs emit typed events (change, task, progress,
   log). The UI renders them; the log is a by-product.
6. **Small, boring dependencies.** Python + FastAPI + httpx + OpenSSH client + Jinja2.
   No agents on the guests, no database, no external binaries beyond `ssh`.

## 2. Architecture

```
            ┌──────────────── Proxer LXC ────────────────────────────────────────┐
 Browser ──▶│ React UI ──▶ REST API (FastAPI) ──▶ Engine                          │
 curl/AI ──▶│                 │                    ├─ VM reconciler ───────┐      │
 CLI     ──▶│                 │                    ├─ Image builder ───────┤      │
            │                 │                    ├─ Module runner ──SSH──┼──▶ guests
            │                 ▼                    ├─ Drift monitor        │      │
            │      workspace (git): spec YAML      └─ Scheduler            ▼      │
            │      .proxer/: jobs, drift, cache          Proxmox driver ──HTTPS──▶ Proxmox API
            │      /mnt/proxer-storage (bind mount) ◀── snippets + import ──────▶ host storage "proxer"
            └─────────────────────────────────────────────────────────────────────┘
```

| Component | File(s) | Job |
|---|---|---|
| Proxmox driver | `proxer/proxmox.py` | Typed API client: tasks (UPID wait), VM config, clone, resize, power, agent, storage, download-url. |
| VM reconciler | `proxer/engine/vms.py` | Desired (spec) vs. actual (API) → plan → apply. Also drift and adopt. |
| Module runner | `proxer/engine/modules.py`, `proxer/engine/steps.py`, `proxer/engine/ssh.py` | Loads modules, renders steps, runs check/fix over SSH, handlers, facts. |
| Image builder | `proxer/engine/images.py` | Cloud image → verified download → build VM → bake → template; one per image, replaced by a rebuild. |
| Scheduler | `proxer/scheduler.py` | Starts due triggers: schedules of job definitions, image `schedule:` fields, the drift interval. (A backup runs as a step of a job definition, not as a schedule of its own.) |
| Jobs | `proxer/jobs.py` | The runs: several at once when they cannot meet (`parallel_runs`), else a queue; persisted logs and events, SSE stream. |

## 3. Workspace layout

```
proxer.yaml              settings: endpoint, defaults, storage names
vms/<name>.yaml          one VM: hardware, network, image, modules + inputs
images/<id>.yaml         one OS image: source URL, checksum, bake steps, schedule
modules/<id>/            modules: installed from the hub or your own
jobs/<id>.yaml           job definitions (pipelines, cron and API triggers)
AGENTS.md                generated guide for AIs: formats, commands, rules
baseline.yaml            modules every machine gets before its own
dashboard.yaml           what is arranged on the dashboard of the services
energy.yaml              the price of a kWh, and which smart plug measures what
.proxer/                 git-ignored runtime: jobs/, drift.json, vault.enc (secret store), ssh/known_hosts, …
```

## 4. VMs: reconciler

**Ownership.** A VM is managed when it carries the `proxer` tag. Its VM ID is written back
into `vms/<name>.yaml` right after creation, so the spec alone identifies it. VMs without the
tag are never changed or destroyed. Since 0.8 such a VM can be *imported* into a spec file
(`imported: true`); it stays read-only until the user adds the tag in a separate step. "Adopt"
means copying one drifted field of a managed VM into its spec.

**Fields and how a change is applied** (Proxmox 9 API):

| Spec field | Proxmox | Change type |
|---|---|---|
| `cores`, `memory_mb` | `cores`, `memory` | update, takes effect after a reboot (the plan says so) |
| `disk.size_gb` | `scsi0` size | resize (grow only; shrink is refused) |
| `networks[].bridge/vlan` | `net0`, `net1`, … (MAC kept) | update |
| `networks[].mode/address/gateway`, `ssh_keys` (`user` only when the VM is made) | `ipconfig0`, `ipconfig1`, …, `sshkeys` (`ciuser`) | update + cloud-init regenerate (applies on next boot) |
| `tags`, `description`, `on_boot` | `tags`, `description`, `onboot` | update |
| `started` | status | start / stop |
| `node` | location | replace (destroy + create): needs `allow_replace` |
| `image`, `disk.storage` | tag `proxer-from-<image>` / storage of the boot disk | replace (destroy + create): needs `allow_replace`. Unknown image (no tag) or no `disk.storage` in the spec: no change. Never for `imported` VMs |
| spec file deleted | VM still tagged | destroy: needs `allow_destroy` |

**Apply order:** create missing VMs (clone → configure → resize → start → wait for the guest
agent's IP) → update existing → power changes → destroy (only when allowed). Every Proxmox
call that returns a task ID is awaited, and its log tail is attached to the event on failure.

## 5. Modules: the role-like format

A module is a folder: `module.yaml` plus optional `templates/` and `files/`. Proxer ships
none: they are installed from the hub ([hub.md](hub.md)) into the workspace's `modules/` or written there.

```yaml
# modules/nginx/module.yaml
id: nginx
name: Nginx
description: Nginx web server with an optional reverse proxy site.
category: Web
version: 1
os: [ubuntu, debian]          # checked against facts before running
requires: [docker]            # run after these modules
inputs:
  server_name: {type: string, default: "_", label: Server name}
  proxy_pass:  {type: string, default: "", label: Reverse proxy target}
steps:
  - name: Install nginx
    package: {name: nginx}
  - name: Default site
    template: {src: site.conf.j2, dest: /etc/nginx/sites-available/default}
    notify: reload
  - name: Running
    service: {name: nginx, state: started, enabled: true}
handlers:
  reload: {service: {name: nginx, state: reloaded}}
```

Step types (each has a check and a fix; all idempotent):

| Step | Does |
|---|---|
| `package` | apt install/remove (names or list), optional `update: true` |
| `apt_repo` | keyring from URL + deb822 source file |
| `file` | content/`src` file with owner, group, mode; `state: absent` |
| `template` | Jinja2 file from the module's `templates/` |
| `directory` | directory with owner, group, mode |
| `line` | ensure a line (optionally replacing a regex) in a file |
| `service` | systemd started/stopped/restarted/reloaded, enabled/disabled |
| `user` | user with groups (added, never removed), shell, home, `system` |
| `download` | file from URL with sha256 check |
| `command` | escape hatch with `creates`, `unless` or `onlyif` guards so it stays idempotent |

Common keys on every step: `name`, `when` (Jinja expression), `notify`, `loop` (list; `item`
in templates) and `register`. Steps always run as root (the planned `become` key was not
built). The current format is in [modules.md](modules.md). Template context: `inputs` (this module's
inputs), `vm` (the spec), `facts` (`os_id`, `os_version`, `codename`, `arch`, `hostname`, `cpus`,
`memory_mb`, `interfaces`), `secret(...)` for secret inputs.

**Why this is AI-friendly:** one file per module, a fixed small vocabulary, a JSON Schema
(`GET /api/schema/module`), a generated `AGENTS.md`, and a dry-run that shows exactly what a
module would change on a VM (a `check` run: `POST /api/jobs` with `{"action": "check",
"target": "<vm>"}`).

## 6. Drift detection

Two levels, both read-only:

- **Infrastructure:** the VM plan with no changes applied. Each difference is a drift item:
  field, spec value, actual value. Runs on the drift interval (default every 15 min). It does
  not run by itself after an apply.
- **Guest:** module checks in check mode over SSH, opt-in per VM (`guest_drift: true`), in the
  same interval run (there is no separate 6 h guest interval). Each failed check is a drift
  item: module, step, what differs.

For an infrastructure field the UI offers **Revert** (review and apply the spec on the rollout
page) or **Adopt** (write the actual value into the spec and commit it); for a guest item,
**Fix** (a configure run). Results are stored in
`.proxer/drift.json`, shown as badges on the machine list and served at `GET /api/drift`.

## 7. Images and templates

```yaml
# images/ubuntu-24.04.yaml
id: ubuntu-24.04
name: Ubuntu 24.04 LTS
url: https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img
checksum_url: https://cloud-images.ubuntu.com/noble/current/SHA256SUMS
packages: [qemu-guest-agent]   # baked into the template
upgrade: true
build_disk_gb: 6               # build VM disk; room for the first upgrade
schedule: "0 4 * * 0"          # optional: weekly rebuild
```

Build pipeline (all through the API plus the shared storage):

1. Read the checksum from `checksum_url`.
2. Download the image into `<storage mount>/import/` and verify the checksum. Proxer does this
   itself when the import directory is writable (the normal case); only otherwise it asks
   Proxmox with `POST /nodes/{node}/storage/proxer/download-url`.
3. Write a cloud-init vendor snippet (`packages`, upgrade, clean-up, power off) into
   `proxer:snippets/`.
4. Create the build VM with `scsi0: <storage>:0,import-from=proxer:import/<file>`,
   a cloud-init drive, serial console, guest agent on, `cicustom: vendor=…`.
5. Start it, wait until it powers itself off, drop `cicustom`, convert to a template.
6. Name `ubuntu-24-04` (id with dots as dashes), tags `proxer-image` and `img-ubuntu-24.04`; the
   build time is in the description. VMs that use `image: ubuntu-24.04` clone it. One template per
   image: the one of the build before is renamed `ubuntu-24-04-old` and deleted once the new one is
   ready (0.11; before that, `keep` versions named `<id>-<YYYYmmdd-HHMM>`).

Proxer ships no images; the hub has Ubuntu 26.04, 24.04 and 22.04, Debian 13 and 12, and Home Assistant OS.

## 8. Schedules

Since 0.4, schedules are cron triggers on job definitions (`jobs/<id>.yaml`, `triggers.schedules`);
entries from the old `schedules.yaml` are migrated into job definitions on start and the file is
removed (0.8). The scheduler starts due jobs (queued when a run is in the way), records the last run and result,
and shows the next run in the UI. Image `schedule:` fields and the drift interval stay built in.

## 9. UI, API and code parity

- REST API for everything; OpenAPI at `/api/docs`.
- **API tokens** (`proxer token create <name>`) for scripts and AIs: `Authorization: Bearer …`.
- CLI in the container: `proxer plan`, `proxer apply`, `proxer deploy`, `proxer configure`,
  `proxer drift`, `proxer image build` (talk to the local API).
- UI pages: Machines (live stats, drift badges, actions), VM editor (plan preview),
  Images (versions, build now, schedule), Modules (inputs, docs), Jobs (structured plan
  and task tree), Schedules, Settings, Code, History.

## 10. Proxmox VE 9 and Ubuntu specifics

- **Privileges:** PVE 9 dropped `VM.Monitor`; reading the guest's IPs from the agent needs
  `VM.GuestAgent.Audit` there (`VM.Monitor` on PVE 8). The installer filters names the PVE
  version does not know. The role the installer creates (`ROLE_PRIVS` in `install/proxer.sh`)
  is the reference: it has no `Sys.Modify`, no `Datastore.AllocateTemplate` and no guest-agent
  exec, because Proxer downloads images itself instead of using `download-url` (see section 7).
  (The plan listed `Sys.Modify`, `Datastore.AllocateTemplate` and
  `VM.GuestAgent.Unrestricted`; none is granted.)
- **Storage:** the installer creates a directory storage `proxer` (content `snippets,import,vztmpl`)
  at `/var/lib/proxer-storage` on the host and bind-mounts it into the LXC. The API cannot
  upload snippets, and cloud-init vendor data is how the guest agent gets in.
- **Disk import:** PVE 8.4+/9 accept `import-from` on disk options and `.qcow2` names for the
  `import` content type. Ubuntu `.img` files are qcow2 and are stored as `.qcow2`.
- **VM defaults:** `machine: q35`, `cpu: x86-64-v2-AES`, `scsihw: virtio-scsi-single`,
  `serial0: socket` + `vga: serial0` (Ubuntu cloud images expect a serial console), `agent: 1`.
- **Ubuntu guests:** wait for `cloud-init status --wait` before modules run (apt lock),
  apt with `DEBIAN_FRONTEND=noninteractive`, needrestart set to automatic.

## 11. What was missing from the list

The "State" column is brought up to date as of 0.16; the version numbers the plan once gave are gone.

| Topic | Why it matters | State |
|---|---|---|
| Secrets | DB passwords, tokens: kept out of git, injected at runtime | done: the secret store (v0.5) |
| Snapshots before risky changes | one-click rollback when an apply or module run breaks a VM | decided against (2026-12): see the list in section 14 |
| Backups of VMs (vzdump/PBS jobs) | the brain should also own backup policy | done after 0.13 |
| Notifications (ntfy, email, webhook) | drift found, build failed, schedule missed | done: global channels (Discord, ntfy, e-mail, webhook), which a job can also name for itself, for failed runs, image builds, certificates and backups, missed schedules, the git mirror, locked logins, new drift, findings and updates, changed machines and successful runs |
| IP address management | avoid collisions, hand out static IPs from a range | done: subnets (Network > Addresses) |
| DNS records (Pi-hole/AdGuard/Technitium) | `web01.lab` resolves without manual edits | built in 0.9: connections under External services (Pi-hole, AdGuard Home, Technitium, UniFi, Cloudflare), `dns-check` / `dns-apply` |
| LXC guests | many homelab services run better as containers | done: `type: container` |
| Multi-node and HA | node picker, migrate, shared storage awareness | not planned (one list per node is shown; a node change replaces the VM) |
| Dependencies between VMs | DB before app; outputs of one module as inputs of another | decided against (2026-12): apps declare what they need |
| Audit log | who changed what, through UI/API/token | done: the audit log on the page History and `GET /api/audit`, besides the git author per commit, the audit trail of the secret store and the system log |
| Health checks per module | "is nginx answering on :80?" shown in the UI | done: service checks of modules |
| Patch management | `apt upgrade` window with reboot policy | done: update status, upgrade runs with an optional reboot, `upgrade` steps in scheduled jobs, and the automatic update and vulnerability check (`updates_interval_hours`, 0.8) |
| Git remote push | off-box copy of the spec (a git remote) | done: git mirror over SSH |
| Importing existing VMs | adopt what already runs on the cluster | done in 0.8 (`engine/importer.py`, issue #4) |

## 12. Migration from the Terraform/Ansible version

Historical: the old keys below were read up to 0.11.1; later versions no longer load a workspace
written by 0.1.

- `vms/*.yaml` keeps its shape. `template:` becomes `image:`. `apps:` becomes `modules:`; app vars
  map 1:1 to module inputs.
- The five catalog apps are ported to modules: base, docker, nginx, postgresql, node-exporter.
- Templates built by `install/proxer-template.sh` keep working as *static templates*
  (`settings.templates`), so nothing needs rebuilding.
- VMs created by Terraform already carry the `proxer` tag; their VM IDs are read from the old
  `.proxer/outputs.json` or matched by name, and written into the spec on first plan.
- Terraform, Ansible, the `terraform/` and `ansible/` folders, and their installer steps are
  removed. Old folders in an existing workspace are left alone and can be deleted by hand.

## 13. Milestones (historical)

What the plan set out, and what became of it:

- **v0.2:** Proxmox driver, VM reconciler (plan/apply/destroy/drift/adopt), module runner with
  the step types above, five ported modules, image builder with Ubuntu and Debian images,
  scheduler, API tokens, UI for plan, drift, images, modules and schedules, installer and doctor
  updated for PVE 9. Done.
- **Planned for v0.3:** snapshots before apply, notifications, health checks, audit log, git
  push, import of existing VMs, more modules. Done from that list: Discord notifications, the
  modules mariadb, apache and compose-app. The rest moved to the roadmap below.
- **Planned for v0.4:** multi-node, IPAM, dependencies/outputs between VMs, vzdump/PBS policies.
  Not built; v0.4 became job definitions, the module editor and the baseline instead.
- **Planned for v0.5:** LXC guests, DNS integration. Not built; v0.5 became the secret store,
  users and roles, and image customisation.

## 14. Current roadmap

Done in 0.8: secret references checked against the author's rights at save time, kernel findings
judged against the running kernel and the meta package, the automatic update and vulnerability
check with Discord alerts on new findings, image or storage change as a real replace, adopt with
the expected value, import of existing Proxmox VMs, encrypted backups, installs pinned to
releases with a dependency lockfile, the default image as a setting, session expiry as a dialog.

Done in 0.9 (integrations): connections to external applications under External services
(`integrations/<id>.yaml`), with DNS records for VMs on Pi-hole, AdGuard Home, Technitium, UniFi
and Cloudflare (`dns-check` / `dns-apply`, #5); Let's Encrypt certificates over DNS-01 with
Certbot, stored as certificate secrets, renewed every night and rolled out by the `ssl` module
or a job (#2); Nginx Proxy Manager with proxy hosts and certificates from the secret store
(`proxy-check` / `proxy-apply`, #6). Tested live against Technitium, Pi-hole, AdGuard Home,
Nginx Proxy Manager and the ACME test server Pebble; UniFi and Cloudflare only against fakes.

Done in 0.10: physical Linux hosts in the inventory (`hosts/<name>.yaml`), connected with a bootstrap
package, as targets for modules, updates, vulnerability checks and drift; application analysis and import
on demand (#3); a `users` module; global notifications over Discord, ntfy and
e-mail (failed run, image build, certificate, backup step, new drift, new vulnerabilities).
Jobs can no longer replace a VM, and a restore into a fresh container keeps its Proxmox token. Tested
live with a VM as stand-in for a physical host and with the import of an untagged VM; ARM hardware and
a real mail provider are not tested.

Done after 0.13: TrueNAS as a connection (`nas-check` / `nas-apply`): state of pools and disks, datasets, volumes, NFS
and SMB shares. Tested live against TrueNAS in a VM. Later added: NFS shares offered in the module `nfs`, updates of TrueNAS
(shown only), copies of Proxer's own backup on the NAS. LXC containers as machines (`type: container`), with
system templates, volumes and import.
Backups of the machines on a Proxmox Backup Server (`vm-backup`, `pbs-check` / `pbs-apply`, page Backups with a guided
setup). Folders and shares on a NAS (`nas-share`), DNS records (`dns-record`, `dns-machines`) and proxy hosts (`proxy-host`) as steps of jobs, and the retention of the backup server in its job. Restore tests (`restore-test`): the newest backup as an isolated copy, checked and deleted again. A restore
in place (`vm-restore`), after a backup of the current state. Steps of your own in a job (`command`, `http`, `wait`).
A page that shows what runs where and which job is behind it.
Also since then, from the earlier open list: a git mirror of the workspace, service checks of modules, IP address
management (subnets), the caddy module in the hub, signed release manifests, and apps with the pages for them.

Done in 0.20 to 0.23: the page Requirements, space checks and newer versions of container images, appliances (Home Assistant OS),
capacity warnings, a queue and runs at the same time, deletions of API tokens that wait for approval, renaming and duplicating
machines, the page Checks, modules explained in words. Done in 0.24: the configuration of the service and the update of
Proxer in the web UI, external services watched in the background with a page of their own, one question dialog for what
deletes, machines removed from the list, and the round of small things from the workflow review.
Done in 0.25: the page Map and the homelab as notes for Obsidian, only modules and apps in the web UI (an app takes over
what a machine has already, a part of an app can depend on an answer), an older version of a file back from the History,
a backup rule per machine, shorter texts with links to the documentation.

Done in 0.26: one state per machine and app with the reason and the next step, the rollout page by baseline, apps and
machines, users apart from Proxer's own login, a page per machine, a result and a full log per run, drafts, images built
by the rollout, an app with a new machine in one save, the other machines of Proxmox to look at and to link, fewer pages,
scheduled checks in the background.

Done in 0.27: the dashboard of the services (`dashboard.py`, `dashboard.yaml`) in the side bar, in the style of Homarr and
Dashy. The tiles come from apps, external services, proxy hosts and Proxmox, with links of one's own beside them. The kiosk
mode shows it alone in a new tab, with the normal login.

Done in 0.28: a lasting link to the dashboard (`kiosk.py`), which needs no login and opens nothing else. Signed
release tags: CI creates them after all checks, from a branch `release/X.Y.Z`. The notes for Obsidian in a git
repository (`notesgit.py`) as well as in a folder on a machine. In the hub: `syncthing`, and models of one's own for the
agents of the AI host (`ollama`, or any server with the interface of OpenAI).

Done in 0.29: an app that is ready shows whether it answers, in place of a second state. The kiosk grows with the screen,
the overview tells findings with one cause once, and the rollout page tells drift apart from saved changes.

Done in 0.30: the dashboard is a free board with seven themes, widgets about Proxer (`widgets.py`) and logos that are
found by themselves (`logos.py`).

Done in 0.31: machine backups are one task per node, and Proxer keeps a backup job in Proxmox for a job definition that
only makes backups (`engine/backupjobs.py`).

Done in 0.32: deployz as an external service (`deployedapps.py`): its apps on the dashboard, read only. The daily
summary (`summary.py`), and Telegram as a channel for notifications. The page Energy (`energy.py`, `energy.yaml`): what
the devices behind smart plugs use and cost, read through a connection to Home Assistant
(`integrations/homeassistant.py`). It only reads.

Done in 0.33: the AI mode (`ai/`): a small language model on a container of its own, a chat with cards to confirm, and the
opening sentences of the daily summary. 1Password as the secret store (`onepassword.py`), with one or two vaults.

Done in 0.34: the model of the AI mode runs in Proxer's own container (`ai/here.py`, `install/proxer-ai.py`), no longer on a
machine of its own. The page Optimization (`sizing.py`): a better size for a machine, from 30 days of its load.

Done in 0.35: the chat answers faster: the model is loaded when the page is opened, and simple questions take one round
(`ai/direct.py`).

Done in 0.36: items in 1Password have clear titles, the fitting type, and user name and address (`onepassword_looks.py`); older
ones are changed on request.

Done in 0.36.1: one item 1Password refuses, or that is gone there, does not stop the others; errors say what was asked for and why
it failed.

Open: suggestions for saving energy on Proxmox and the NAS, made from what is measured.

Decided against for now (2026-12):

- Snapshots before apply: settings are put back through the configuration in git. That does not undo what a module did on a
  guest (remove the module, or restore a backup).
- Dependencies between VMs: apps declare what they need; for your own jobs, the order of the steps does.
- Migration between nodes and failover of several nodes.
