# Proxer engine plan: from Terraform + Ansible to a native engine

Status: accepted (replaces the recommendation in `decision-engine.md`) · 2026-12-12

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
   (`create`, `update`, `resize`, `reboot`, `start`, `stop`, `replace`, `destroy`). The UI,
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
| Proxmox driver | `proxer/pve.py` | Typed API client: tasks (UPID wait), VM config, clone, resize, power, agent, storage, download-url. |
| VM reconciler | `proxer/engine/vms.py` | Desired (spec) vs. actual (API) → plan → apply. Also drift and adopt. |
| Module runner | `proxer/engine/modules.py`, `proxer/engine/steps.py`, `proxer/engine/ssh.py` | Loads modules, renders steps, runs check/fix over SSH, handlers, facts. |
| Image builder | `proxer/engine/images.py` | Cloud image → verified download → build VM → bake → template; versions and retention. |
| Scheduler | `proxer/scheduler.py` | Cron-style schedules for image builds, drift checks, configure runs, backups. |
| Jobs | `proxer/jobs.py` | One mutating job at a time, persisted logs and events, SSE stream. |

## 3. Workspace layout

```
proxer.yaml              settings: endpoint, defaults, storage names
vms/<name>.yaml          one VM: hardware, network, image, modules + inputs
images/<id>.yaml         one OS image: source URL, checksum, bake steps, retention
modules/<id>/            your own modules (override or extend the built-in ones)
jobs/<id>.yaml           job definitions (pipelines, cron and API triggers)
AGENTS.md                generated guide for AIs: formats, commands, rules
.proxer/                 git-ignored runtime: jobs/, drift.json, secrets.yml, known_hosts
```

## 4. VMs: reconciler

**Ownership.** A VM is managed when it carries the `proxer` tag. Its VM ID is written back
into `vms/<name>.yaml` right after creation, so the spec alone identifies it. VMs without the
tag are never changed or destroyed; they can be *adopted* (import into a spec file).

**Fields and how a change is applied** (Proxmox 9 API):

| Spec field | Proxmox | Change type |
|---|---|---|
| `cores`, `memory_mb` | `cores`, `memory` | update, takes effect after reboot (marked "reboot required") unless hotplug is on |
| `disk.size_gb` | `scsi0` size | resize (grow only; shrink is refused) |
| `network.bridge/vlan` | `net0` (MAC kept) | update |
| `network.mode/address/gateway`, `user`, `ssh_keys` | `ipconfig0`, `ciuser`, `sshkeys` | update + cloud-init regenerate (applies on next boot) |
| `tags`, `description`, `on_boot` | `tags`, `description`, `onboot` | update |
| `started` | status | start / stop |
| `image`, `node`, `disk.storage` | clone source / location | replace (destroy + create): needs `allow_replace` |
| spec file deleted | VM still tagged | destroy: needs `allow_destroy` |

**Apply order:** create missing VMs (clone → configure → resize → start → wait for the guest
agent's IP) → update existing → power changes → destroy (only when allowed). Every Proxmox
call that returns a task ID is awaited, and its log tail is attached to the event on failure.

## 5. Modules: the role-like format

A module is a folder: `module.yaml` plus optional `templates/` and `files/`. Built-in
modules ship in the package; a folder in the workspace `modules/` with the same id wins.

```yaml
# modules/nginx/module.yaml
id: nginx
name: Nginx
description: Nginx web server with an optional reverse proxy site.
category: Web
version: 1
os: [ubuntu, debian]          # checked against facts before running
requires: [base]              # run after these modules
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
| `user` | user with groups, shell, `append` |
| `download` | file from URL with sha256 check |
| `command` | escape hatch with `creates`, `unless` or `onlyif` guards so it stays idempotent |

Common keys on every step: `name`, `when` (Jinja expression), `notify`, `become` (default
true), `loop` (list; `item` in templates). Template context: `inputs` (this module's
inputs), `vm` (the spec), `facts` (`os_id`, `os_version`, `codename`, `arch`, `hostname`),
`secret(...)` for secret inputs.

**Why this is AI-friendly:** one file per module, a fixed small vocabulary, a JSON Schema
(`GET /api/schema/module`), a generated `AGENTS.md`, and a dry-run that shows exactly what a
module would change on a VM (`POST /api/vms/{name}/configure?check=true`).

## 6. Drift detection

Two levels, both read-only:

- **Infrastructure:** the VM plan with no changes applied. Each difference is a drift item:
  field, spec value, actual value. Runs on a schedule (default every 15 min) and after every
  apply.
- **Guest:** module checks in check mode over SSH (default every 6 h, opt-in per VM). Each
  failed check is a drift item: module, step, what differs.

For each drift item the UI offers **Revert** (apply the spec) or **Adopt** (write the actual
value into the spec and commit it), for infrastructure fields. Results are stored in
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
keep: 2                        # template versions to keep
build_disk_gb: 6               # build VM disk; room for the first upgrade
schedule: "0 4 * * 0"          # optional: weekly rebuild
```

Build pipeline (all through the API plus the shared storage):

1. Read the checksum from `checksum_url`.
2. `POST /nodes/{node}/storage/proxer/download-url` (content `import`) with the checksum.
3. Write a cloud-init vendor snippet (`packages`, upgrade, clean-up, power off) into
   `proxer:snippets/`.
4. Create the build VM with `scsi0: <storage>:0,import-from=proxer:import/<file>`,
   a cloud-init drive, serial console, guest agent on, `cicustom: vendor=…`.
5. Start it, wait until it powers itself off, drop `cicustom`, convert to a template.
6. Name `ubuntu-24.04-20261212`, tags `proxer-image` and `img-ubuntu-24-04`. VMs that use
   `image: ubuntu-24.04` clone the newest version. Older versions beyond `keep` are deleted.

Shipped images: Ubuntu 24.04, Ubuntu 22.04, Debian 12, Debian 13.

## 8. Schedules

Since 0.4, schedules are cron triggers on job definitions (`jobs/<id>.yaml`, `triggers.schedules`);
entries from the old `schedules.yaml` are migrated into job definitions once and the file is left
empty. The scheduler starts due jobs (queued if one is running), records the last run and result,
and shows the next run in the UI. Image `schedule:` fields and the drift interval stay built in.

## 9. UI, API and code parity

- REST API for everything; OpenAPI at `/api/docs`.
- **API tokens** (`proxer token create <name>`) for scripts and AIs: `Authorization: Bearer …`.
- CLI in the container: `proxer plan`, `proxer apply`, `proxer drift`, `proxer image build`
  (talk to the local API).
- UI pages: Machines (live stats, drift badges, actions), VM editor (plan preview),
  Images (versions, build now, schedule), Modules (inputs, docs), Jobs (structured plan
  and task tree), Schedules, Settings, Code, History.

## 10. Proxmox VE 9 and Ubuntu specifics

- **Privileges:** PVE 9 dropped `VM.Monitor`; agent calls need `VM.GuestAgent.Audit`
  (IPs) and `VM.GuestAgent.Unrestricted`. The installer already filters unknown names.
  Image builds need `Datastore.AllocateTemplate` and `Sys.Modify` for `download-url`.
- **Storage:** the installer creates a directory storage `proxer` (content `snippets,import`)
  at `/var/lib/proxer-storage` on the host and bind-mounts it into the LXC. The API cannot
  upload snippets, and cloud-init vendor data is how the guest agent gets in.
- **Disk import:** PVE 8.4+/9 accept `import-from` on disk options and `.qcow2` names for the
  `import` content type. Ubuntu `.img` files are qcow2 and are stored as `.qcow2`.
- **VM defaults:** `machine: q35`, `cpu: x86-64-v2-AES`, `scsihw: virtio-scsi-single`,
  `serial0: socket` + `vga: serial0` (Ubuntu cloud images expect a serial console), `agent: 1`.
- **Ubuntu guests:** wait for `cloud-init status --wait` before modules run (apt lock),
  apt with `DEBIAN_FRONTEND=noninteractive`, needrestart set to automatic.

## 11. What was missing from the list (and is now planned)

| Topic | Why it matters | When |
|---|---|---|
| Secrets | DB passwords, tokens: kept out of git, injected at runtime | v0.2 (exists, carried over) |
| Snapshots before risky changes | one-click rollback when an apply or module run breaks a VM | v0.3 |
| Backups of VMs (vzdump/PBS jobs) | the brain should also own backup policy | v0.4 |
| Notifications (ntfy, email, webhook) | drift found, build failed, schedule missed | v0.3 |
| IP address management | avoid collisions, hand out static IPs from a range | v0.4 |
| DNS records (Pi-hole/AdGuard/Technitium) | `web01.lab` resolves without manual edits | v0.5 |
| LXC guests | many homelab services run better as containers | v0.5 |
| Multi-node and HA | node picker, migrate, shared storage awareness | v0.4 |
| Dependencies between VMs | DB before app; outputs of one module as inputs of another | v0.4 |
| Audit log | who changed what, through UI/API/token (git author per action) | v0.3 |
| Health checks per module | "is nginx answering on :80?" shown in the UI | v0.3 |
| Patch management | scheduled `apt upgrade` window with reboot policy | v0.3 (via schedules + base module) |
| Git remote push | off-box copy of the spec (GitLab) | v0.3 |
| Importing existing VMs | adopt what already runs on the cluster | v0.3 |

## 12. Migration from the Terraform/Ansible version

- `vms/*.yaml` keeps its shape. `template:` becomes `image:` (old key still read).
  `apps:` becomes `modules:` (old key still read); app vars map 1:1 to module inputs.
- The five catalog apps are ported to modules: base, docker, nginx, postgresql, node-exporter.
- Templates built by `install/proxer-template.sh` keep working as *static templates*
  (`settings.templates`), so nothing needs rebuilding.
- VMs created by Terraform already carry the `proxer` tag; their VM IDs are read from the old
  `.proxer/outputs.json` or matched by name, and written into the spec on first plan.
- Terraform, Ansible, the `terraform/` and `ansible/` folders, and their installer steps are
  removed. Old folders in an existing workspace are left alone and can be deleted by hand.

## 13. Milestones

- **v0.2 (this change):** Proxmox driver, VM reconciler (plan/apply/destroy/drift/adopt),
  module runner with the step types above, five ported modules, image builder with Ubuntu and
  Debian images, scheduler, API tokens, UI for plan, drift, images, modules and schedules,
  installer and doctor updated for PVE 9.
- **v0.3:** snapshots before apply, notifications, health checks, audit log, git push,
  import existing VMs, more modules (mysql/mariadb, apache, docker-compose stacks, caddy).
- **Done after v0.2:** update status and updates per machine (apt packages with security flag,
  reboot-required, Docker images vs. registry digests per compose stack), jobs `updates` and
  `upgrade`, schedulable. Next: notify when security updates are pending.
- **v0.4:** multi-node, IPAM, dependencies/outputs between VMs, vzdump/PBS policies.
- **v0.5:** LXC guests, DNS integration.
