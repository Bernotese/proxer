# Proxer architecture

## Goal

One LXC container on Proxmox that is the brain and base layer of the homelab: define, build,
deploy, configure, observe and repair VMs and LXC containers from one web UI, one API and one git repository.
Since 0.2 Proxer has its own engine. It talks to the Proxmox API directly and configures
guests over SSH with lightweight modules. Terraform and Ansible are gone. The plan and the
reasons are in [engine-plan.md](engine-plan.md).

## Stack

| Part | Choice | Why |
|---|---|---|
| API | Python 3.11+, FastAPI, Pydantic | Typed models for every workspace file; OpenAPI at `/api/docs`. |
| UI | React + TypeScript + Vite | Built to static files and served by the API: one service in the LXC. |
| Proxmox | httpx client on the REST API (`proxer/proxmox.py`) | No provider in between; Proxmox VE 8.4+ and 9. |
| Guests | OpenSSH client + bash scripts (`proxer/engine/ssh.py`) | No agent on the guests; one shared connection per guest. Why: [guest-agent-decision.md](guest-agent-decision.md). |
| Config | Modules: `module.yaml` with ten step types (`proxer/engine/modules.py`, `steps.py`) | Role-like, check-then-fix, readable for people and AIs. |
| Storage | A git repository on disk (the "workspace") | No database and no state file. The repo is the desired state; Proxmox is the actual state. |

## Data flow

```
 UI / API / file edit ──▶ vms/web01.yaml  (desired state)  ──git commit
                                │
              Plan: read Proxmox (cluster/resources, VM config) ─▶ typed changes
                                │      create · update · resize · start · stop · replace · destroy
              Apply: clone template ─▶ set config ─▶ grow disk ─▶ start ─▶ guest agent IP
                                │      (VM ID is written back into vms/web01.yaml)
              Configure: SSH ─▶ facts ─▶ each module step: check ─▶ fix if needed ─▶ handlers
```

Every run is a job with a live log and structured events (`plan`, `change`, `task`, `drift`,
`image`), streamed to the UI over Server-Sent Events.

## Workspace layout (`/var/lib/proxer/workspace`)

```
proxer.yaml           settings: endpoint, node/storage/bridge/image defaults, shared storage, drift interval
vms/<name>.yaml       one VM: hardware, network, image, modules and their inputs
images/<id>.yaml      one OS image: source URL, checksum URL, baked packages, schedule
hosts/<name>.yaml     one physical host: address, login, modules
modules/<id>/         modules: installed from the hub (docs/hub.md) or your own
baseline.yaml         modules every machine gets before its own
dashboard.yaml        what is arranged on the dashboard of the services (only what differs)
energy.yaml           the price of a kWh, and which smart plug measures which device
jobs/<id>.yaml        job definitions: stages of steps (action + host scope + modules), triggers, Discord
integrations/<id>.yaml  connections to external applications: endpoint, secret reference, TLS, provider config
certificates/<id>.yaml  Let's Encrypt certificates: domains, DNS connection, target secret, deploy job
subnets/<id>.yaml     networks: ranges Proxer assigns from, DHCP ranges, reservations
apps/<id>.yaml        apps: finished applications on a machine, with the answers to their questions (docs/app-sets.md)
sets/<id>/<version>/  the templates apps are made from: set.yaml and its files
hub.lock.yaml         what was installed from the hub: version, source, checksums (docs/hub.md)
AGENTS.md             guide for people and AIs; rewritten on every start
.proxer/              runtime, git-ignored: jobs/ (runs), drift.json, updates.json, vulns.json, space.json, space-history.json, sizing.json, service-checks/,
                      outputs.json (addresses), rolled-out.json (what of the spec is rolled out),
                      drafts.json (new machines and apps not saved yet, without passwords),
                      restores/ (a restore that is under way), rename.json (a rename that is under way),
                      schedules.json (trigger state), hosts.json (connection checks), job-tokens.json
                      (hashes of the jobs' trigger tokens), vault.enc (secret store),
                      vault-audit.jsonl, audit.jsonl (audit log),
                      integrations.json (DNS records, proxy hosts and NAS items Proxer owns,
                      certificate uploads, last checks),
                      osv/ (advisory cache), ssh/, certificates.json (per certificate: last
                      attempt, result, error, expiry, pending deploy job), subnet-scans.json
                      (addresses that answered the last scan), hub/ (cached indexes), restore-tests/ (reports),
                      apps.json (published addresses), apps-running.json, survey.json, analysis.json, git-sync.json, notify.json,
                      summary.json (when the daily summary was sent), onepassword.json (the last look at 1Password),
                      documentation.json (hashes of the pages in the vault, and what waits there),
                      own-backup.json (how the last copy on the NAS went), deletions.json (deletions that wait
                      for a person, and the last 100 decided ones; the stored request is encrypted),
                      pending-commits.json (saved, but not committed yet), releases.json and self-update.json
                      (releases of Proxer, its last update), hub-migrated (marker), own-backup-id
```

Next to the workspace, `/var/lib/proxer/acme/{production,staging,server-<host>-<hash>}/{config,work,logs}`
(`PROXER_ACME_DIR`) is Certbot's own data: ACME account keys and its copies of certificates and
keys (0700). It is not in git and not in backups (its `live/` folder is symbolic links); the
certificates in use are in the secret store and the folder is re-created by the next renewal.

Rules:

- **Ownership.** A VM is Proxer's when it carries the `proxer` tag, a container when it carries `proxer` and
  `proxer-ct` (`vms.is_managed`; Proxer's own container has only `proxer`, so it is never planned, imported or destroyed). VMs without it are never
  changed, powered on/off or destroyed (the tag is checked live on Proxmox, not taken from the spec). Templates Proxer built carry `proxer-image` and `img-<image id>`.
- **Destructive changes need a flag.** A VM removed from the spec is shown as `destroy`, and a
  change of image, disk storage or node as `replace` (destroy, clone again with the same VM ID,
  name and fixed MACs, forget the SSH host key; then the modules run again); apply skips both
  unless `allow_destroy` / `allow_replace` is set. A replace is bound to what was confirmed:
  `replace_vms` holds the VM IDs and the plan values a person saw (reason, from, to, and every disk
  that goes with the VM), the run compares them with the plan it makes at its start and stops before
  the first write when a VM, a reason or a disk is not among them; without the list a replace needs
  one target machine. Before a replace the newest backup of the VM is looked up on the backup storages
  of its node (`last_backup()`: current, stale, missing, or unknown when a storage cannot be read);
  the plan shows it, and with `replace_backup: block` the VM is not replaced without a current one
  (asked again right before the VM is stopped). The image a VM was built from is recorded on
  the VM as the tag `proxer-from-<image id>`; without it (older VMs, imported VMs) the image is
  unknown and never a reason to replace. `disk.storage` is only compared when the spec sets it.
- **Data disks only grow.** The disks of `disks` are the slots `scsi10` and up, so a disk attached by
  hand is never taken for one. Apply adds a missing one and grows a smaller one; a disk the spec no
  longer lists stays attached, a disk on another storage than the spec names is not moved. On the
  guest the module `disks` partitions only an empty disk and never formats a partition that holds a
  file system. A spec without `disk` / `disks` gets `settings.default_layout` when it is read.
- **Imported VMs** (`imported: true`, written by `/api/import/vms`) were not built by Proxer:
  they are never replaced, and without the `proxer` tag the plan lists them as `unmanaged` and
  every run skips them, guest included. The tag is added only by `POST /api/vms/{name}/manage`.
  While any `vms/*.yaml` does not load, nothing is destroyed (its VM would look like an orphan).
  Two spec files that claim the same VM (the same VM ID, also a remembered one or one found by name,
  or the same machine name) are an error for both: the plan names the files, those machines are left
  alone and the run neither destroys nor replaces anything until one file is gone.
  A replace first checks that the new VM can be built (template, node) and keeps the old one
  otherwise. Templates are never destroyed by VM actions. Disks only grow.
- **Module files stay in the module.** `file.src` and `template.src` must resolve inside the
  module's `files/` / `templates/` folder (no absolute paths, `..` or symlinks out), so a module
  cannot read controller files such as `/etc/proxer/secrets.env`.
- **Root never runs service-owned files.** `/etc/proxer` belongs to the `proxer` user; the root
  `proxer` wrapper drops to that user before reading `proxer.env`, the backup timer runs as
  `proxer`, and the installer writes inside `/etc/proxer` only as `proxer`.
- **The Proxmox token is bound to one endpoint** (`PROXMOX_VE_ENDPOINT` in `secrets.env`) and the
  certificate is verified against the pinned cluster CA (`pve-ca.pem`); API tokens have scopes
  (read, write, admin, secrets). Users, API tokens, the system log, the audit log, notifications, machine groups, the
  login provider, the service's own configuration, starting an update of Proxer, writing settings and the git remote,
  the target of Proxer's own backups, handing over an imported VM, submitting an app
  and managing secret environments need the admin role or an admin token. Revealing a vault value does not
  depend on the role alone: it needs read access to the entry's environment, for a user and for
  a token alike (admins have it in every environment).
- **Secrets never enter git.** The Proxmox token is in `/etc/proxer/secrets.env`
  (`PROXMOX_VE_API_TOKEN=…`). Everything else secret lives in the secret store (below): module
  secret inputs (e.g. a database password), shared passwords, tokens, certificates and keys.
- **Proxer's SSH key** (`/etc/proxer/ssh/id_ed25519.pub`) is added to every VM next to your keys.

## Git remote (`backend/proxer/gitsync.py`)

`proxer.yaml` `git_remote: {url, branch}` names a private repository that mirrors the workspace. The
model accepts SSH addresses only (`ssh://[user@]host[:port]/path` or `user@host:path`, no leading `-`,
no whitespace, no other transport).

- `Store._git` calls `store.on_commit` after every `git commit`; that only sets an event. One
  background thread (`git-sync`) waits for 2 quiet seconds and then runs
  `git push --porcelain -- <url> <head>:refs/heads/<branch>`, one push at a time, with a timeout.
  Never `--force`; nothing is fetched or pulled.
- git runs with `GIT_SSH_COMMAND` (`ssh -F /dev/null -i <key> -o IdentitiesOnly=yes -o BatchMode=yes
  -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=<own file> -o GlobalKnownHostsFile=/dev/null`
  …), `GIT_ALLOW_PROTOCOL=ssh`, `GIT_TERMINAL_PROMPT=0` and without the repository's hooks.
- Key pair (ed25519, created on first use, `0600`) and `known_hosts` are in `/etc/proxer/git-sync/`,
  outside the workspace. The state (`last_sync`, `last_error`) is in `.proxer/git-sync.json`.
- A failure is classified (`rejected` = non-fast-forward, `remote_rejected`, `host_key`, `read_only`,
  `auth`, `network`, `timeout`, `error`) and shown with a fixed sentence plus git's own line, cleaned
  (no control characters, no local paths, 300 characters). `network` and `timeout` are tried again
  after 15 minutes; everything else waits for the next commit or *Sync now*.

## Secret store (`backend/proxer/vault.py`)

One file, `.proxer/vault.enc`, holds every entry, encrypted as a whole with AES-256-GCM (fresh
96-bit nonce per write, associated data `proxer-vault-v1`). The 256-bit key is
`/etc/proxer/vault.key` (0600, created on first start; `PROXER_VAULT_KEY_FILE`), so the workspace
alone reveals nothing. Writes are atomic (temp file + rename) under a thread lock and an `flock`, so
the API, the scheduler and the CLI can share it. A vault without its key is an error, never a new
empty vault.

An entry has a `name` (`^[a-z0-9][a-z0-9._/-]{0,127}$`, `/` builds a tree), a `kind` (`password`,
`token`, `certificate`, `ssh-key`, `text`, `url`), the `value`, optional named `fields` (a
certificate's `private_key` and `chain`, an SSH key's `public_key`), `description`, `tags`,
`created`/`updated`, `created_by`/`updated_by` (`user`, `token:<name>`, `job:<id>`, `migration`), a
`version` that counts value changes, and `info` derived from it (certificate subject, issuer, SANs,
validity). Metadata never carries values; values never go into logs, exceptions or job files.
Every create, change, generate, job read, reveal and delete is appended to `.proxer/vault-audit.jsonl`
(who, what, when; never a value).

Secret module inputs are entries `inputs/<vm>/<module id>/<key>` (`inputs/_baseline/…` for the
baseline); `.proxer/secrets.yml` from 0.3 is moved in on start and removed once every value reads
back (and 0.4.0's flat `inputs/<vm>/<module>_<key>` names are renamed when the module is clear).
A run only gets the stored inputs of modules that run on the VM, each from its own scope
(`Store.run_secrets`: baseline modules from `_baseline`, the VM's own modules from the VM). During a run the Jinja global `secret(name, generate=False, length=32, kind='password',
field=None)` and `vault:<name>` input references read the vault; generated entries record
`job:<id>`, and every value read is added to the run's masker.

### 1Password as the store (`backend/proxer/onepassword.py`)

Optional. The entries live in one or two vaults of a 1Password account, reached with the official SDK and the token of a
service account. `vault.enc` stays as the working copy, so nothing that reads a secret waits for the network: runs, the CLI and a start
without internet work as before. The connection (token, vaults) and the sharing rules are in the encrypted
state; `.proxer/onepassword.json` has only times, versions and errors.

- **Each entry knows its item** (`op`: vault, item, time there, a digest of what was last the same on both sides). Digest differs from
  the entry = not written yet. This is the whole queue: a crash between two steps loses nothing.
- **A pass** (`Sync.sync`): one request lists the vaults with their content versions; only a vault with another version, or once an hour
  every one, is listed. Changed items are fetched in groups of 50, then open entries are written and deleted items
  removed. It runs two seconds after a change here and every 10 minutes; after a failure it waits 5, 15, then 60 minutes.
- **Who wins:** an entry with an unwritten change, otherwise the item. An item that is gone only marks the entry (`missing`).
- **Errors:** a request about several items that fails as a whole is halved until it is clear which one it is about (`Client._each`,
  `Sync._create`). That one is listed (`failed`, `leftover`, `ignored`) and tried again after an hour; only what is not about one item
  ends a pass (`last_error`). Before a delete the list says what is still there. The SDK's text is shown as `told()` leaves it.
- **What an item looks like** is `onepassword_looks.py`: title, type and the standard fields of that type, from the workspace (connections, apps,
  modules, channels, certificates), never from a guess. `op.look` and `op.title` are what Proxer wrote last: what differs from them in
  the item was changed by a person and stays. Fields filled in from the workspace are named in the item (`filled in`) and never read
  back into the entry. The item is found by its id, a new installation goes by the field `name` in the section *Proxer*.
- **A type 1Password refuses** is written as the neutral one (`op.plain`), so a look never keeps a secret from being saved.
- **Older items** have no `op.look` and keep their title and type until an admin picks them (`Sync.preview`, `Sync.tidy`). The choice is a
  mark in the store (`op.tidy`), done by the next passes. 1Password cannot change a type, so that takes a new item: create, note it
  (`op.next`), read it back and compare, point the entry to it, archive the old one. A new item whose note got lost says itself which one it
  replaces (`replaces`), so a pass that was cut off goes on without a second copy.
- **Agents.** With two vaults `vault.is_shared` decides the vault of an entry: its own `agents`, else the rule of its owner (`web01`,
  `_app.<id>`, `_job.<id>`, `_baseline`), else that of its environment, else no. `Levels` in `main.py` turns it into the level
  of a token: `write` on shared entries, `put` (names, create, new value) on the others. 1Password cannot enforce this, since there writing
  includes reading.

### Approvals (`backend/proxer/grants.py`)

A run reads secrets with the rights of a job, not with those of whoever wrote the spec. So each use of
a secret by a module needs an approval, and `SecretAccess` asks for it before it reads or generates
anything (and before a module gets its stored secret inputs), for runs started by hand, by a
schedule, a webhook or the CLI alike. An approval is bound to

- the **place** the module is selected in: a machine, `_baseline` (every machine that gets it) or
  `_job.<id>` (the own module list of a job);
- the **secret** by name; `*` stands for a module that computes the name (`secret('a/' ~ x)`), which only
  an admin can approve;
- the **version** of the module, a hash of all its files. A run works on a copy of the module folder and
  checks the hash of that copy, so a save in the middle of a run changes nothing. Approvals from when
  modules were part of Proxer (version `builtin`) move to the copies the hub migration makes.

A job step that uses secrets itself (`command`, `http`) is treated like a module called `step:<step name>` in the place
`_job.<id>`. Its version is a hash of its action, options and host scope, so a changed step needs a new approval.

```
save (API) ──▶ Grants.saving: uses before / after ──▶ added + author may read it ─▶ approved
                                                  └─▶ otherwise: open row on Secrets › Approvals
module saved ─▶ approvals of the old version: carried over as far as the author may read the secret
hub version  ─▶ carried over (source chosen by an admin, archive checked); new names as above
run ──▶ Grants.checker(place, module, secret): approved | missing | changed | revoked ─▶ step refused, audited
```

What secrets a module uses is read from the parsed Jinja templates; the check at run time does not
depend on that list being complete, a name that is not on it is refused. A withdrawn approval stays
withdrawn until somebody approves it again; saving the machine does not bring it back. The list is
part of the encrypted vault file, so an edit in the workspace's git repository cannot approve itself. A
vault without the list (first start with this version, restored older backup) gets approvals for what
the workspace holds at that moment, so existing jobs keep running.

## Engine (`backend/proxer/engine/`)

| File | Job |
|---|---|
| `vms.py` | Desired vs. actual per VM, plan, apply (`VMApplier`), replace, destroy, adopt. |
| `containers.py` | What differs for an LXC container (`type: container`): reads and writes its config in the fields of a VM, system templates (`aplinfo`, download with SHA-512), volumes by mount point, the first login (`ensure_login`: the user is set up as root with the hosts' `bootstrap.sh`). Always unprivileged; `nesting` is the only feature an API token may set. |
| `pveconf.py`, `download.py` | Parsing of Proxmox config strings; the verified download images and templates share. |
| `importer.py` | First import of existing Proxmox VMs: candidates, mapping to a spec with notes and conflicts, the hand-over (tag). |
| `modules.py` | Loads and lints modules, orders them (`requires`, `order`), runs check/fix, handlers, facts. |
| `steps.py` | Step types: `package`, `apt_repo`, `file`, `template`, `directory`, `line`, `download`, `service`, `user`, `command`. |
| `images.py` | Cloud image → Proxer downloads and verifies it into `<storage>/import/` (Proxmox `download-url` only as a fallback) → build VM with `import-from` → one boot with vendor data → template `<id with dashes>`; one per image, a rebuild replaces it. An appliance (`appliance: true`) becomes the template without boot and cloud-init; `.qcow2.xz` is unpacked after the check. |
| `updates.py` | Pending updates over SSH (apt simulation, reboot-required, docker images vs. registry digests) and the upgrade (apt or single packages, compose stacks, reboot). |
| `imageversions.py` | Newer versions of images with a fixed tag: compares tags of the same shape, reads them from the registry (anonymous, HTTPS, kept 6 hours), rewrites only the tag in a compose file, its `.env` or an image input. |
| `freesteps.py` | Job steps for what no other action does: `command` (over SSH), `http` and `wait` (sent by Proxer). Params become environment variables, or are encoded in a URL and escaped in a JSON body; the address of a host is looked up and checked once (no loopback, no link-local) and that one is asked. |
| `bundle.py` | The checks of a module in few SSH calls: sends the questions of the following steps along with the first one, each in a bash of its own, and forgets the answers as soon as a step changes something. A missing answer is asked for by itself. |
| `parallel.py` | Several machines at once for what only reads: the thread pool, and the buffer that keeps each machine's log in one piece. |
| `vulns.py` | Vulnerability scan: package inventory of the guest and of running images, OSV.dev matching (querybatch + cached advisories), dpkg version compare, CVSS v3 score, fix state. |
| `dns.py` | DNS records on connections: wanted records from the spec, diff with ownership, apply, take over (see Integrations). |
| `proxy.py` | Proxy hosts on a proxy connection (Nginx Proxy Manager): wanted hosts, diff with ownership, certificates from the secret store, apply, take over, import (see Integrations). |
| `nas.py` | Datasets, volumes, NFS and SMB shares on a NAS connection (TrueNAS): diff with ownership, apply, take over (see Integrations). |
| `backups.py` | Backups of the machines: settings of a backup server's datastore (check, apply, certificate pinning), vzdump runs, what is backed up when. |
| `certs.py` | Let's Encrypt certificates: when one is due, the Certbot run, the DNS-01 hooks, the write to the secret store, the deploy job afterwards. |
| `dnscheck.py` | A minimal DNS client: is a TXT record on every authoritative name server of its zone? |
| `restore.py`, `restoretest.py`, `restore-net.sh` | Restore of a machine in place, restore tests and the network for them (see Integrations). |
| `servicechecks.py`, `explain.py` | The service checks of a module (see [Service checks](#service-checks)); what a module does in words, read from its steps. |
| `hosts.py`, `analyze.py`, `bootstrap.sh` | Physical hosts: bootstrap package, connection check, application analysis and its import. |
| `appsets.py`, `appupdate.py`, `setdraft.py`, `setshare.py`, `survey.py`, `offers.py`, `publish.py`, `takeover.py` | Apps: format of their templates and derived modules, updates, a draft from a compose file, sharing, what is on the machines and what of it fits, the address of an app, taking over modules a machine has. |
| `declared.py` | Job steps whose options are the desired state (see Integrations): find, add, move. |
| `space.py` | Space check: disks of the machines and storages of Proxmox. |
| `ssh.py` | The OpenSSH client wrapper, one shared connection per guest. |
| `cron.py` | Five-field cron plus `@hourly/@daily/@weekly/@monthly`. |
| `service.py` | The `Engine` object that jobs, the scheduler and the API call. |

`jobs.py` starts the runs (which go together: [below](#runs-at-the-same-time)) and keeps the last 200 runs (`keep_runs`; log and events) across restarts; of the runs a
schedule started that succeeded, only the newest 10 per schedule, so a check every few minutes does not push the
last rollout out. A run
(`/api/jobs`, a "job" in the API) is an ad-hoc action or a run of a job definition
(`action: pipeline`); it ends as `succeeded`, `failed` or `cancelled`. Options are validated per
action with strict models (`models.check_options`); a skipped replacement, plan errors, a failed
drift check or a failed git commit afterwards fail the run. Cancel is cooperative (between
machines and steps, and before every further VM a run would destroy; the destroy that already
started is finished). Starting a run while another one is in the way answers 409 with
`{"detail": "another job is still running", "job": {id, action, target}}`.

What the steps printed is not in the run but in a file beside it (`engine/steplog.py`): the connection a step works with
is wrapped (`recorded(...)`), an event `doing` with a number `n` says that it began, and the event at its end has the
same `n`. `GET /api/jobs/{id}/output/{n}` reads it, from memory while the step goes. Everything goes through
`engine/masking.py` first and is cut only after that.

With `queue: true` (what every button of the UI sends) that run waits instead: status `queued`, `waiting: true`,
`position` (1 = first), `waits_for`, the run it waits for, and `waits_why` (both null when the account may not see that
one; no reason with one run at a time, where it is always the run right in front).
The queue is first in, first out and holds 20 runs (`MAX_WAITING`); one more gets the 409. A run that does the
same as one that waits is answered with the waiting one, whoever started that, unless another run on the same target
waits in between or the job definition was changed. When the turn of a run comes, the account has to exist and to have
its rights still, and the machines of the run are worked out again: they are what the rights are checked against and
what decides who sees the run. A job definition runs as it was
when the run was started, and not at all when it was deleted meanwhile. Everything else is read when the run starts, as
always. Cancel takes a waiting run out of the queue; with `waiting: true` it does only that and answers 409 when the run
has started meanwhile. The queue does not survive a restart: its runs end as failed, with
a line that says they had not started. Those a schedule or a changed certificate had started are due again. Trigger tokens
do not queue. With one run at a time the scheduler and the certificates' deploy jobs do not either: when a run ends, `JobRunner.idle` has its turn before the next waiting run: the deploy job of a changed
certificate goes first, and so does a schedule that was due before the first waiting run was started. Without that the
queue would leave the scheduler no gap. With several runs at once there may never be a moment without a run, so both queue
like everybody else.

#### Runs at the same time

`parallel_runs` in proxer.yaml (default 2, 1 to 8) says how many runs go at once; `1` is one after the other. `claims.py`
works out what a run has for itself (`Claim`), and two runs go together only when it is certain that they do not meet:

| Run | Goes together with |
|---|---|
| reads: `plan`, `check`, `drift`, `updates`, `service-check`, `space-check`, `dns-`, `proxy-`, `nas-`, `pbs-check`, the step `wait` | everything that reads, and changes to machines it does not look at. Without a target, or when it is about a connection, it looks at all of them. Two drift checks do not go together (one report), nor two update checks of one machine (apt locks its lists) |
| changes named machines: `configure`, `apply`, `deploy`, `power`, `upgrade`, the step `command` | changes to other machines |
| `vm-backup` of named machines | what reads other machines. Not with a change: the backup storage may be on the machine that is changed |
| everything else | nothing |

Alone go therefore: every action not named here (`destroy`, `*-apply`, restore, restore test, image build, certificates,
rename, apps, module removal, the steps `http` and `backup`), a change without a target or with `allow_destroy` /
`allow_replace`, a change to a physical host or to the machine behind a connection, and an `apply` or `deploy` step on all
machines. The other machine of an app, and one whose name or address is in the module inputs, count as looked at. What
cannot be worked out goes alone, and so does a new action until it is in a table.

The queue keeps its order between runs that meet: a run starts when there is room and it is in conflict neither with one
that is going nor with an earlier one that waits. So a run that needs everything is not passed for ever by small ones. A
claim is worked out when a run is about to start and holds until it ends; a job definition whose machines are others by the
time it begins stops with an error.

Two checks look at every machine and are started by their own schedule all day: `drift` and `updates`
(`jobs.BACKGROUND`, source `schedule`, not a job definition with such a step). They go in the background: they take no
room of `parallel_runs`, and while one waits, a later run may start although the two are in conflict. What a claim allows
is not changed by it: a check and a change of the same machine never go at once, and a check that is going holds up every
change until it ends. When it has waited for 15 minutes (`BACKGROUND_WAIT`) it has its place in the queue like any run, so
it is not passed for ever. The same goes from the moment somebody asks for the same check and is answered with the one that
waits. With one run at a time there is no background.

What runs share has a lock: the state files and the git commits (`Store.lock`), the notes of `openchanges.py`, the
notifications (`Engine._telling`), a free VM ID from the question to the request that takes it (`vms._NEW_VMID`), the
download of a container template. A rename still needs a moment without any run (`JobRunner.quiet`). The commit at the end
of a run takes everything that differs, so it may hold a file another run has just written.

Inside a run, what only reads takes several machines at once (`engine/parallel.py`, `parallel_machines` in proxer.yaml,
default 4): the loops of `Engine.updates_check`, `space`, `services` and `configure(check_only=True)` (so `drift` too)
and the per-machine steps `check`, `updates`, `space-check` and `service-check` of a job. Each machine has a thread and
talks to a `Buffer` instead of the run; the run's own thread writes the buffer to the log in one block when the machine
is done, with the events at the time they happened. Only `step_host: running` is said at once. Results keep the order
of the machines. A machine that raises does not stop the others, its error is raised at the end, after the notifications. What the threads
share is locked: the state files, the vault, the notes of `openchanges.py`, the callbacks for notifications
(`Engine._telling`), one question per repository to a registry, six per moment to OSV.dev. A new check that is to run
this way must not write anything the machines share without such a lock. Everything that changes something passes a
limit of 1.

`pipelines.py` runs a job definition. A job definition can never destroy or replace VMs: the
options `allow_destroy`, `destroy_vmids` and `allow_replace` are refused in job steps, and the runner
never passes them on. It emits a `pipeline` event with the structure (stages, steps, resolved hosts), then `stage`, `step` and `step_host` events with a status each, and a `section`
event (stage, step, host, line index) whenever the log switches to another box, so the UI can draw
the graph and show one box's log. Events from the engine inside a step carry `ctx: {stage, step,
host}`. It also holds the host-scope resolution, the per-job trigger tokens
(`.proxer/job-tokens.json`, SHA-256 only) and the rate limiter of `POST /api/hooks/jobs/{id}`.
`notify.py` sends to a Discord webhook (URL from the vault, Discord hosts only, 10 s timeout, no
redirects, URL never logged).

`notifications.py` holds the global channels (`notifications` in `proxer.yaml`: Discord, ntfy over
its JSON API, Telegram's Bot API, SMTP, a webhook that takes JSON) and decides who hears about what. `JobRunner` calls it at the end of every run
(also for runs a restart cut short), `Engine.drift` after every check, `updates_check` with new
findings. One worker thread sends with 10 s timeouts, so a run only queues its message; there is no
retry, the result goes to the system log and to `GET /api/notifications/status`. Messages are built
from names, statuses and counts, never from log lines. New drift is what is not in `drift_known`
(`.proxer/notify.json`); items a check could not compare (Proxmox or a machine not reachable, a
cancelled run) stay known. A Discord channel is skipped when a channel the job names already posts to the
same webhook. `notify.discord` of a job and `alerts.discord_webhook_secret` with its `alerts.mention`, which named a
webhook without a channel, are gone since 0.24: a file with them loads, `Store.warn_old_discord()` logs a warning at every
start, and the API refuses a value in them (422).

The events are listed once, in `models.NOTIFY_EVENTS` (label, hint, on in a new channel or not); the
model, the JSON Schema and the UI follow from it. To add one: an entry there, and
`notifier.emit("<event>", Message(title, lines, path, level, data=...))` where it happens. `emit`
only queues and never raises. The scheduler, the git mirror, the login limiter and the update check
do it through a callback that `main.py` sets, so they do not know the notifier. What a run ended with
is read from its events in `run_events` instead, so that one run stays one message. A job can name
channels itself (`notify.channels`). The nightly `proxer backup` runs outside the service and sends
its own failure.

`summary.py` makes the daily summary. `Collector` turns what checks and runs left behind into facts by fixed rules: a level, a
kind and one finished sentence, in English or German (`TEXTS`). It asks only Proxmox, and a part that breaks becomes "not
checked". `DailySummaries.tick` hangs on the scheduler and sends the event `summary`, once a day and not as a run. `brief()`
is the form for a language model ([reference](reference.md#facts-of-the-daily-summary)); `message(report, intro)` has the
place for a sentence of one, which may only repeat numbers and names of the facts. Trends come from `space-history.json`
(`engine/space.py`): the median growth of 14 days, and only when every third of that time shows it.

`scheduler.py` starts due triggers: job schedules, image `schedule:` fields, the nightly certificate renewal, the drift interval
(`@every <n>m` when it does not fit a cron) and the update check interval. Waiting triggers are kept in `.proxer/schedules.json`
(status `pending`) across restarts; a started trigger gets its run's final status.

### Integrations (`backend/proxer/integrations/`, `engine/dns.py`)

```
 integrations/lab-dns.yaml ──▶ provider (type) ──▶ the product's API (httpx, no redirects)
   endpoint, tls, config            ▲
   credentials.secret ──▶ secret store (read as the run's actor, audited)

 dns-check / dns-apply:
   wanted  = steps dns-record of all jobs + config.records + apps' addresses
             + (step dns-machines, or config.machines: host scope × pattern, VM dns_names, VM address)
   actual  = provider.list_records(zone)
   owned   = .proxer/integrations.json  ∪  records with the marker in their comment
   diff    ─▶ ok · create · update · conflict · delete · foreign ─▶ apply: delete, update, create
 dns-record, dns-machines (one job step): the same with its own records only, fails on a conflict; removes nothing but
   Proxer's own record that a CNAME cannot stand next to
```

**Where the wish is kept** (`engine/declared.py`, for DNS, proxy and NAS alike). A record, a proxy host or a folder is a step of
a job whose options are the desired state; the connection says where the server is. `wanted()` joins the steps of all jobs
with the older entries of the connection, which go on working, and with the addresses of apps. A name may be wanted once
only: saving a job, a connection or an app refuses a second one. A record or host whose step is gone is removed by the next
`dns-apply` or `proxy-apply`, but nothing is removed while a job file does not load. The pages write into the jobs `dns-records` and
`proxy-hosts`; `.../to-job` moves the entries of a connection there in one commit.

A **connection** (`models.Integration`) is one external application. A **provider** is a class
registered in `integrations/__init__.py` with a `type`, `capabilities` (`dns`, `txt`, `proxy`, `nas`, `backup`), the supported
`products` and a Pydantic `Config` for the connection's `config`. Other code uses only
`provider_types()`, `open_provider(store, vault, id, actor)` (resolves the secret, audited; refuses a
disabled connection and a secret whose environment jobs may not use), `txt_provider(...)` (a provider
with `set_txt`/`delete_txt`, for ACME DNS-01), `capabilities_of(store, id)` and `IntegrationError`,
whose message is safe to log and show. `integrations/http.py` is the one HTTP client: timeouts, the
connection's CA or `verify: false`, never a redirect (so credentials never reach a host the
connection does not name), and TLS failures, 401, 403, 404, timeouts and refused connections as
readable messages with the credentials cut out of anything the product sent back.

`web.py` (type `web`, capability `watch`) manages nothing: one GET whose status counts, or a TCP connect (`tcp://host:port`), without
credentials. It is never compared.

`apps.py` is the contract for a system that deploys apps itself (capability `apps`, `AppsProvider.look()`), `deployz.py` its one
provider: `GET /api/v1/status/system` and `/apps` with a token that can do nothing else, https only, nothing is ever written there.
What comes back is cleaned (only http(s) links, bounded texts, known states). `deployedapps.py` turns the last look, kept as
`deployed` in `.proxer/integrations.json`, into states, tiles (`deployed:<connection>:<id>`) and alerts; the `ConnectionMonitor` asks
every minute. The apps are not in the workspace and not on the map: the other system says what there is. Faked in `tests/fakedeployz.py`.

Providers: `pihole.py` (Pi-hole v6 session API, `dns.hosts` and `dns.cnameRecords`), `adguard.py`
(DNS rewrites, Basic auth), `technitium.py` (zone records, token in the form body; TXT),
`unifi.py` (official DNS policy API from Network 10.1, `static-dns` before; API key) and
`cloudflare.py` (API v4, token; TXT). Each has a fake of its API in `tests/fakedns.py`.

`engine/dns.py` owns the logic, providers only list and write. **Ownership:** Proxer changes and
deletes only records it created or took over (`owned` in `.proxer/integrations.json`) and records
that carry `managed by Proxer` in the product's comment field. A
foreign record with the wanted value is `ok` and stays foreign; one with another value is a
`conflict` and is left alone until `POST /api/integrations/{id}/dns/adopt` (which reads the record
again and answers 409 when it changed). Errors stay per connection: a run goes through every
connection and fails at the end if one had an error; differences and conflicts are not errors.
DNS differences are not part of the drift report or the rollout preview (both would need a call to
every DNS server); they have their own runs.

**Proxy (`integrations/proxy.py`, `integrations/npm.py`, `engine/proxy.py`, `proxy_api.py`).**
Capability `proxy` follows the same split: `ProxyProvider` lists and writes proxy hosts, custom
certificates and access lists; `engine/proxy.py` decides. The provider `npm` speaks Nginx Proxy
Manager's REST API (2.9+; `POST /api/tokens` with identity and secret, bearer token, a new login
when it expires or is refused; `/api/nginx/proxy-hosts`, `/api/nginx/certificates` with the
multipart `upload`, `/api/nginx/access-lists`), faked in `tests/fakenpm.py`.

```
 proxy-check / proxy-apply:
   wanted  = steps proxy-host of all jobs + config.proxy_hosts + apps' addresses (target = forward_host or the VM's address; certificate = none,
             npm:<id|name>, or a secret-store entry of kind certificate)
   actual  = provider.list_hosts() + list_certificates() + list_access_lists()
   owned   = proxy_hosts in .proxer/integrations.json (id + domains)  ∪  hosts with the marker in meta
   diff    → ok | create | update | conflict | error | delete | foreign      (identity = set of domains)
   certs   → ok | upload | replace (store fingerprint ≠ proxy_certs[secret].fingerprint) | remove
 proxy-host (one job step): the same with its own host and certificate only, removes nothing, fails on a conflict and when a
   domain would have to come from another host (merged or split hosts need a proxy-apply)
```

A proxy host's identity is its set of domain names; the product's id is a handle that only counts
together with a domain the host had (an id alone could be another host after NPM was set up anew).
An owned host that holds some of a wanted host's domains is updated in place; a foreign one is a
conflict until `POST /api/integrations/{id}/proxy/adopt`. A store certificate is uploaded as a new
custom certificate `proxer:<secret name>` (uploading into an existing NPM certificate rewrites its
files without reloading nginx), the hosts are moved to it, and uploads that are neither current nor
used by a host are deleted. `proxy_certs` in the state maps the secret to the id, SHA-256
fingerprint and expiry of its current upload; without it an upload is recognised by name and expiry.
The private key is read from the secret store (audited as the run), handed to the provider and
appears in no log, report, event or state. Errors stay per host (`error` items, failed changes),
the run goes on and fails at the end. The import (`ProxyImport`: candidates, preview, confirm; the
pattern of `engine/importer.py`) maps hosts to `ProxyHostSpec`, lists what cannot be mapped, refuses
hosts whose import would later take something away (invisible certificate or access list, a domain
already wanted elsewhere), writes the job `proxy-hosts` in one commit and records ownership without
changing NPM.

**NAS (`integrations/nas.py`, `integrations/truenas.py`, `engine/nas.py`, `nas_api.py`).**
Capability `nas`, the same split again. `NasProvider` has no method that deletes a dataset or volume. The provider
`truenas` speaks JSON-RPC 2.0 over a WebSocket (`wss://<host>/api/current`, TrueNAS 25.10+): one connection and login
(`auth.login_ex`, user name and API key) per operation, https only, redirects refused. It uses the asyncio client
of `websockets` on a private event loop; the library's threaded client can deadlock on TLS 1.3. `/api/current` and not a
pinned version, because 25.10.9 fails on its own older versions. Faked in `tests/faketruenas.py` with a real TLS WebSocket.

```
 nas-check / nas-apply:
   wanted  = steps nas-share of all jobs + config.datasets, config.nfs (machines → addresses), config.smb
   actual  = pools, datasets, shares, services
   owned   = nas_owned in .proxer/integrations.json (host id of the NAS; dataset names; share id + path or name)
   diff    → ok | create | update | conflict | error | delete (shares only) | foreign
   order   = datasets by depth, shares, services, then the removal of shares (skipped when anything failed)
 nas-share (one job step): the same with its own folder only, removes nothing, fails on a conflict
```

**Where the wish is kept.** A folder is a step `nas-share` of a job (`NasShareOpts`); the connection only says where the NAS
is. `wanted()` joins the steps of all jobs with the older entries of the connection, which go on working. A share may be
wanted once only (checked when a job or a connection is saved). A share a job wanted is marked in `nas_owned`
and is never removed by Proxer: deleting a job must not take a share away from machines that use it. An existing
dataset is no part of the step's diff. Volumes stay in the connection. The page, the form of the module `nfs` and the take-over write
into the job `nas-shares`.

Identities are the full dataset name, the path of an NFS share and the name of an SMB share. Ownership is saved after
every step and is void when the NAS reports another host id. The overview is read live and cached for ten seconds; a part
that fails is null and named in `notes`.

`GET /api/nas-shares` joins the shares on the NAS with the wanted ones and says per machine whether its address is let in;
the form of the module `nfs` builds its choices from it. `POST .../nas/share` only changes the job or the connection, a `nas-apply` run
does the rest. `GET /api/nas-updates` keeps its answer in the connection's state for six hours.

**The configuration of the service itself (`ownconfig.py`, `webcert.py`, `restart.py`, `ownconfig_api.py`).**
`/etc/proxer/proxer.env` is read by systemd, sourced as shell by the `proxer` wrapper and written anew by the installer. So
the API writes only the names in `ENTRIES`, each in its own narrow format, line by line, into a new file that replaces the old
one; a link or a value over several lines is refused. What the installer resets (`INSTALLER`) can never be an entry, a test compares
both with the script. A name waits for a restart when its value in the file differs from the one at the start. A certificate
and its key are two files that cannot be replaced at one moment: the pair before stays beside them, and `settle()` puts it back before the
web server starts when the pair in place does not load. The restart needs no right: uvicorn is told to stop and the process ends with exit
code 75, which `Restart=on-failure` answers with a start (`systemctl show` says beforehand whether it will). From the yes to the end
`JobRunner.held` keeps new runs away; `Restarter.holds` takes further reasons to refuse.

**Copies of Proxer's own backup (`nasbackup.py`, `nfs3.py`, `own_backup_api.py`).** An unprivileged container cannot mount
NFS, so `nfs3.py` is a small NFSv3 client: portmap, mountd and nfsd over TCP, `AUTH_SYS` as root, from a source port below
1024 (servers demand one), which is why the services and the `proxer` command keep `CAP_NET_BIND_SERVICE`. A copy is written
as `<name>.part`, read back, compared by SHA-256 and renamed; then the oldest beyond `keep` go, matched by the strict name of
an archive. A plain archive is never sent, and none is restored from a share. A lock
(`.proxer/own-backup.lock`) keeps service and command apart, the file `.proxer-owner` on the share two installations. The result is in `.proxer/own-backup.json`. Faked in `tests/fakenfs.py` with real
sockets.

**Backups (`integrations/pbs.py`, `engine/backups.py`, `backups_api.py`).**
Capability `backup`; the provider `pbs` speaks the REST API of Proxmox Backup Server 4 (ticket login or API token). It has
no method that removes a backup or a datastore. Faked in `tests/fakepbs.py`.

```
 pbs-check / pbs-apply (connection):
   apply only: certificate of config.machine over SSH → pinned in tls.ca (one commit)
   wanted = options of the job step pbs-apply, else config: keep, schedules      actual = /config/datastore, /config/prune, /config/verify
   diff   → ok | create | update | conflict (a foreign retention job) | foreign; own jobs: proxer-<datastore>
 vm-backup (machines):
   per machine: tag proxer? → per node one POST /nodes/<n>/vzdump (all VM IDs, remove=0) → follow the task, its log
   says how each machine went; cancel stops it
   started by a schedule that Proxmox keeps: find the task of root@pam with these VM IDs, follow it; what it does not hold,
   or all when there is none within 3 minutes, as above
 backup jobs in Proxmox (engine/backupjobs.py, after every commit and once an hour):
   job definitions with one step vm-backup → /cluster/backup proxer-<job>: create, change (FIELDS only), delete own ones
   no Sys.Modify on / or Datastore.Allocate on the storage: nothing is written, Proxer starts the backups
   left out: the machine the backup server runs on
 GET /api/backups: storages with content "backup" → backups by VM ID → state; jobs that cover the machine
```

**Restore (`engine/restore.py`).**

```
 vm-restore (machine, options.backup, allow_overwrite, save = true, storage):
   prepare    tag proxer, no lock, no protection → backup → extractconfig; refuse what reaches into the host, a disk
              no backup holds and Proxmox would delete, a missing or full storage
   save       shutdown → vzdump → its volume ID; on a failure or a cancel: start again, nothing overwritten;
              the same when its disks changed meanwhile
   overwrite  POST qemu {archive, force=1} | lxc {ostemplate, restore=1, force=1}; no cancel from here on
   tidy       Proxer's tags; disks of the VM the backup does not hold: unused → attached again
   run again  forget the host key → start → log in (the guest has to have the machine's MAC address) → service checks → plan and check → open changes
```

Proxmox frees a VM's old disk before it writes the new one, so a restore that breaks off leaves an incomplete machine. The
error then names the backup of the state before. The workspace is never changed by a restore, and a job definition has no
such step. Proxmox restores on when Proxer stops or loses contact, so a note in `.proxer/restores/<machine>.json` holds the
task's ID and everything `tidy` needs. On the next start Proxer submits a run with the source `resume` that waits for the
task and does the rest.

**Restore tests (`engine/restoretest.py`, `restoretests.py`, `restore_api.py`).**

```
 restore-test (machine):
   report .proxer/restore-tests/<id>.json, written before anything is made on Proxmox
   prepare   bridge vmbrtest without port and address, card restore0 → newest backup → extractconfig
             refuse what reaches into the host; space, memory
   restore   POST qemu {archive} | lxc {restore=1}: VM ID 99000-99099, own MAC addresses on vmbrtest, onboot=0,
             description "proxer-restore-test <id>" → follow the task; stop it on cancel or a full storage
   isolate   tag proxer-restore-test instead of proxer → read the config back: every card on vmbrtest, every disk its
             own, else delete it unstarted
   check     ssh <user>@fe80::<EUI-64 of the MAC>%restore0 → units, fstab, containers, databases, service checks;
             a fault the machine itself has too, or that comes from the missing network, is `skipped`
   end       delete, or keep for hold_min (state held); the thread in restoretests.py deletes what is left over
```

Name and MAC addresses stay, because netplan and cloud-init go by them: with others the copy would have a "first boot".
A delete needs the VM ID range, the test's id in the description and no machine of the spec with this VM ID.
`engine/restore-net.sh` makes the network; `install/proxer.sh` carries a copy of it. `proxer-restore-net.service` in the
container drops everything on `restore0` that Proxer did not ask for.

A `tls.ca` that holds only the server's own certificate (CA:FALSE) is pinned: exactly this certificate is accepted,
whatever name it carries. Proxer's token needs `VM.Backup` on its pool and `Datastore.AllocateSpace` and `Datastore.Audit`
on the one storage. The installer does not grant them; `host_command()` builds the command for root, without a secret in
it. Without a backup server, `vm-backup` takes the option `storage` (any storage with the content "backup"), and
`grant_command()` is the same command without the backup server. `POST /api/backups/setup` only writes the workspace, through the same functions as the single routes.

**Energy (`integrations/energy.py`, `integrations/homeassistant.py`, `energy.py`, `energy_api.py`).** `homeassistant` has the
capability `energy`: which sensors are there (`GET /api/states`), what they say now (`GET /api/states/<entity>`), and the mean power or
the energy of every hour (`recorder/statistics_during_period` over the WebSocket API; Home Assistant converts the units). It has no code that
calls a service or writes a state, and a test looks for it. The token of a user without administrator rights is enough for all of
this. `integrations/ws.py` is the WebSocket client it shares with TrueNAS. `Energy` keeps what was read in memory only: readings for
8 seconds, hours for ten minutes. The whole year is read once a day, after that the last three days. A sum is made of measured hours and says how
many are missing; an hour in which the counter fell or rose by more than 25 kWh is one of them. The widget of the dashboard never waits: `latest()` answers
from the last report and lets a thread make the next. Faked in `tests/fakehass.py`.

**AI mode (`ai/`).** A small language model (Qwen3.5-2B, trained for Proxer, Apache-2.0) in Proxer's own container, asked by the
chat and by the daily summary on 127.0.0.1. The web service has no right to install or start anything, so `here.py` only writes a
file with a random mark, `/run/proxer-ai/on`. `proxer-ai.path` sees it and starts `install/proxer-ai.py` as the user `proxer-ai`: it
downloads the program and the model (fixed versions, SHA-256), runs them, writes how it goes into `/var/lib/proxer-ai/status.json`,
and deletes everything when the file is gone. A mark that ends with `-keep` (`ai.keep_loaded`) has the model stay in memory. It starts
the model anew when the container got more cores. `here.py` also says before that whether memory and disk are enough; the
token has no right to change Proxer's own container, so the page shows the `pct` command. Under memory pressure the kernel ends the
model first (`OOMScoreAdjust`). An update of Proxer stops the model while the web UI is built.

Proxer 0.33 made a machine for the model. `ai.machine` in `proxer.yaml` names it as long as the model is still there:
`Store.selections` then gives it the builtin module `proxer-ai`, and `model.py` asks with `curl` over SSH. `POST /api/ai/on` moves the
model, stops that machine and keeps its name in `ai.old_machine`, until somebody deletes it.

```
 question -> view.look()      the homelab, through the API as the person who asks
          -> chat.respond()   up to five rounds: the model calls a tool of contract.py
               reading tool   -> view.Reader: an API request; the page gets the same data as a list
                                 simple question -> direct.py: one sentence from it, no further round
               propose_...    -> guard.py (is it there, did the person say it) -> cards.py (names, sizes, plan/preview) -> a card
 confirm  -> cards.confirm()  the values of the card, never the model again -> the same API requests the forms make -> a run
```

`contract.py` (prompt and tools), `guard.py` and the prompt in `intro.py` belong to the trained model: it was measured with exactly
these texts, and a change there needs a new measurement. The model never gets a secret, a log or a shell. All its requests to Proxer
go through `mcp.asgi_call` with the cookie of the person, so role, machine groups, commits and audit log (`via: chat`) are the usual
ones. Conversations live in memory (`Chats`), are never logged, and only the last turn goes back to the model. For a question about the
manual the sections themselves are shown (`manual.py`), the model does not retell them. For a simple question whose every part was
read, `direct.py` writes the sentence; a word it does not know for certain sends the question on to the model.
`POST /api/ai/chat/warm` (the page sends it when it is opened) has the model loaded and the prompt with the inventory read ahead: that is
most of the time of a first answer. The search (`CommandPalette.tsx`) asks with `alone: true`: the question joins the same conversation,
but the model and `guard.py` get nothing of what was said before, and a new card replaces an open one for the same proposal. Nothing is
loaded ahead there. `conversation.ts` is the one place in the UI that talks to the chat.
`wish.py` writes the prompt on the card *Not in the hub* (`prompt` of a card), which a person copies into a large model. It is fixed text that
leaves the network: `public()` takes addresses and passwords out of the words of the person, and a new field in it needs that question asked. `intro.py` writes the first sentences of the
daily summary and drops them when they break a rule.

### Rename

```
 POST /api/machines/web01/rename {name: shop}   (rename.py; only while no run is going or waiting, under the store's lock)
   check      name free, valid, the spec loads
   journal    .proxer/rename.json {old, new, ...}
   roll on    state files → secrets and approvals → files of the workspace → ONE commit → machine groups → old runs
              each step sees for itself whether it is done; the journal goes last, after the run was started
 run vm-rename (target = new name, options.old)
   Proxmox    config name / hostname, cloud-init drive again   → DNS: records of the old name out, of the new one in
```

A machine's name is a key in files that cannot change in one atomic step. So nothing is rolled back: a rename that was
cut off goes on when it is sent again or when Proxer starts, before anything else reads the workspace. Until it is
finished, `Renamer.blocked()` refuses every other change (409) and every run. A run remembers what its machines are named
now (`Job.renamed`), so starting it again means the same machine. An approval of a job
step is bound to the step's content; `rename.py` carries it over only when the name was the only change. Texts in which
the name may mean something else are not touched but reported as `mentions`.

### Certificates

```
 certificates/web.yaml ──▶ run "certificate" (nightly 03:43, Issue now, CLI, job step)
        │   due? renew_days_before (max. half the lifetime), changed names/key type/profile/CA, force
        │   check: target secret is a certificate in an environment jobs may write; DNS connection can do TXT
        ▼
 certbot certonly --manual --preferred-challenges dns --manual-auth-hook/--manual-cleanup-hook
        │   --config-dir/--work-dir/--logs-dir below /var/lib/proxer/acme/<production|staging>,
        │   --cert-name <id>, --force-renewal when due, else --keep-until-expiring (Certbot asks ARI)
        │   own CA: --server <url>, REQUESTS_CA_BUNDLE=<folder>/server-ca.pem when server_ca is set
        ├──▶ per name: `proxer acme-hook auth`  (PROXER_ACME_CERT=<id> in the environment, no secret)
        │        integrations.txt_provider(dns).set_txt(_acme-challenge.<name>, value)
        │        wait propagation_seconds, then until every authoritative name server answers it
        ├──▶ CA validates, Certbot writes live/<id>/{cert,chain,privkey}.pem
        └──▶ per name: `proxer acme-hook cleanup` ─▶ delete_txt
        ▼
 key matches certificate, names match ─▶ ONE vault.put(secret, cert, fields {private_key, chain})
        ▼
 .proxer/certificates.json (result, expiry) ─▶ deploy job, when the entry changed (after the run)
```

Certbot is a Python dependency (pinned with hashes in `requirements.lock`, pure-Python wheels plus
`cryptography`), so it is installed with Proxer into the same virtualenv and runs as the `proxer`
user: no distribution package, no root, nothing in `/etc/letsencrypt`. `engine/certs.py` starts
`<venv>/bin/certbot` (`PROXER_CERTBOT` overrides it) as a subprocess with umask 077 and a
20-minute limit and copies its output into the run's log. The hooks are separate processes started
by Certbot; they find the certificate id in `PROXER_ACME_CERT`, read the definition from the
workspace and the DNS connection's credentials from the vault, and refuse names that are not in
the definition. Certbot continues when an auth hook fails (it only logs it), so Proxer opens the
DNS connection once before Certbot starts: a broken connection then costs no failed validation at
the CA. A failed run never touches the vault entry. The entry is replaced only when Certbot's
certificate has another serial than the stored one, which is also what starts the `deploy` job:
`certs.start_pending_deploys` runs when a run ends (`JobRunner.idle`) and on every scheduler tick,
so the job is queued behind the current run and survives a restart.

### Copies and removal of modules

What tells the modules of a machine apart is their key: the id, or `<id>@<instance>` for a module that names an
`instances` input. `load_modules` returns a `ModuleMap`, whose lookup with such a key gives the module with the key as its
id and the copy's name as the default of that input, so the runner, approvals, checks and drift need no special case.
`requires`, `conflicts`, usage and the hub work with the id alone (`base_id`).

`Engine.remove_module` (action `module-remove`) has no state of its own: the module is in the spec until its `remove`
steps have succeeded on the machine, then one commit takes it out, with its secret inputs, approvals, checks and drift
entries. It refuses modules of the baseline, those without `remove`, and those another module on the machine requires.
A job definition cannot run it.

### Users and Proxer's own login (`builtin/proxer-users`, `Engine.service_user`)

`users` of the baseline, a machine or a host is worked off by a module that is part of the package, `proxer-users`. `ModuleMap` finds
it by its id but lists it nowhere, and `Store.selections` adds it: once for the baseline, once as `proxer-users@own` for the machine.
So runs, plans, drift and open changes need no special case. What it was given stands on the machine, in `/var/lib/proxer/users`: only keys
and accounts noted there are ever taken away.

The login is `SERVICE_USER` (`proxer`). It is written to cloud-init when a VM is made and is no part of the comparison afterwards.
The action `service-user` moves a machine from before 0.26: log in with a name that works, run the bootstrap script, test the
new login and `sudo`, then save the spec.

### Apps (`engine/appsets.py`, `apps_api.py`)

`Store.selections` adds the modules of a machine's apps to its own (origin `app:<id>`), worked out by `appsets.derive`
from its template and the answers. Everything that asks for a machine's modules so knows them: runs, drift, checks, the
rollout, variables. Their secrets are references into the scope `inputs/_app.<id>/`, which is also the place of their
approvals; whoever saves the app approves its own secrets, others need the usual rights. `Engine.install_app` and
`remove_app` run a part of the machine's modules (`configure(only=...)`); the service checks of the rest are kept.
A new app can take modules over from the machine's own list (`takeover.py`): it works out answers, secrets and what would
change, and the save writes app, list and secrets together or not at all. The format and the rules are in [app-sets.md](app-sets.md).

### Service checks

`checks` in module.yaml (`engine/servicechecks.py`): http, tcp, service and command, asked over SSH on the machine.
`run_modules` asks them after the last module; a check that fails fails its module. What was asked is then stored,
rendered, in `.proxer/service-checks/<machine>.json` together with the results and 24 hours of history in 15-minute
steps. `ServiceMonitor` (`servicechecks.py`, its own thread, not a run) asks the **stored** checks again every
`service_check_interval_min` minutes, four machines at a time. So a change in the workspace never runs anything on a
machine before it is rolled out, and secrets, which checks cannot use, are never in the file. It skips a machine
a changing run works on, and drops answers that a run started in between may have spoiled. Changes of a
result go to the notification event `service`. The checks are kept per source: the machine's own modules, or
`job:<id>` for the module list of a job. Deleting, destroying or replacing a machine forgets them.

### Sizes of the machines

`engine/sizing.py` decides whether a VM or container has too much or too little: pure functions over the load of 30
days. The CPU comes from Proxmox (`rrddata`, `AVERAGE` and `MAX`; steps of 30 minutes on VE 9, 12 hours on VE 8). The
memory of a VM does not: Proxmox takes total minus free, which counts the file cache as used, so there its number is only an
upper limit. `SizingMonitor` (`sizing.py`, its own thread, not a run) reads `MemAvailable`, the swap and the number of
programs the kernel ended, every `sizing_interval_min` minutes, and keeps the highest value of six hours each in
`.proxer/sizing.json`. For a container the number of Proxmox leaves the cache out and is used as it is.
The history of Proxmox is asked when the page is opened and kept for ten minutes. A suggestion is written by
`POST /api/sizing`, one commit for all; nothing is changed by itself. Deleting, destroying or replacing a machine forgets
its numbers.

### Documentation (`documentation.py`, `markdown.py`, `pagesecrets.py`)
`Documentation(...).build()` turns the workspace into Markdown files (path to text) and knows nothing of where they go. What
stands where comes from `whatruns.py`, what depends on what from `labmap.connections()`, the note "not rolled out" from
`openchanges.py`. No time and no live state is written, so the same workspace gives the same files.
One thing they use is not in git: the addresses noted from DHCP (`.proxer/outputs.json`). They are not written down, but a
DNS record or proxy host set to such an address leads to its machine, so a new note can change that link.

- **Every value on a page is named in the code.** There is no loop over the fields of a model, so a new field is not
  published by accident. Module inputs, app values, commands, URLs of steps and webhooks are not read.
- **Every value goes through `markdown.py`:** `text()` for free text, `name()` for ids, `link()`, `table()`, `front_matter()`,
  `label()` for the diagram. They escape what Markdown, HTML, Obsidian and Mermaid would act on. File names are valid on every system Obsidian
  runs on and differ in more than upper and lower case.
- **Every page is compared with the secret store** (`pagesecrets.py`), also URL, hex, base64 and JSON encoded. A page with a
  hit is held back, and other pages do not repeat its texts. Free text is compared strictly; an id that happens to be a
  plain word is not a leak. Without a readable store nothing is given out. The log names the page and never the secret.

**The folder on a machine** (`notesfolder.py`, setting `documentation`). `NotesFolderWriter` is a thread like the one of the git remote: woken by a commit, a changed
secret and the end of a run, 5 seconds of quiet, then one SSH call with what differs, or none. It waits for a run that changes the machine
(`ServiceMonitor.worked_on`). `.proxer/documentation.json` has per machine and path the hash of each page as written, up to ten earlier ones (`older`: such
a version is Proxer's own as well, and can be back after a power cut or with a backup of the machine), what waits for a person, and what a person keeps. The file is in Proxer's backup; an older one leads to conflicts, never to an overwritten page.

On the machine `notesfolder_remote.py` runs under `python3 -I`; program and data travel in base64, so no name or text is shell. The rules
it holds:

- It opens every folder of the path one after the other with `O_NOFOLLOW` and works relative to the open folders, so a swap for a link leads nowhere.
- It gives up root before it reads or writes in the vault and becomes the owner of the folder. A folder of root is written as root
  only when it and all folders above it can be changed by root alone.
- A page is replaced only when its hash is a known one, and when its inode, size and times are the same right before the `rename`. A
  new page and a move to the archive use `RENAME_NOREPLACE`; a file system without that gets an empty file created with `O_EXCL` first. Between the
  last look and the `rename` microseconds remain in which a change by somebody else is lost.
- None of the pages that were there before exists: it stops (`gone`).
- The answer has only paths and one word for each. Text from the machine is not logged and not shown.

**The git repository** (`notesgit.py`, `documentation.url`). `NotesRepo.open()` fetches the newest commit of the branch into a bare repository
(`<data>/documentation-git`, depth 1), reads it into the index and puts `Homelab/` out of it into a temporary folder. There the same program compares
and writes as on a machine. `send()` adds `Homelab/`, makes one commit from the index and pushes it without force. So the rest of the vault is
never on the disk as files and cannot change. Hashes count only after the push; a push that is refused because of a newer commit starts again, three times.
Key pair and known hosts are in `/etc/proxer/documentation-git` (`gitsync.GitSsh`, shared with the mirror). `info/attributes` switches off the filters and
line endings of the repository's own `.gitattributes`, so a page has the same bytes on both sides.

### Watching the connections

`ConnectionMonitor` (`connectionchecks.py`, its own thread, not a run) asks every enabled connection each
`connection_check_interval_min` minutes with the provider's own `test()`, and a NAS for its alerts. Once an hour it makes the comparison of a check
(`one(..., apply=False, save=False)` of the runners) and stores the report, unless somebody else made one meanwhile. It writes nothing on
a service and no ownership.

What it knows is next to the runs' reports in `.proxer/integrations.json`: `health` (`ok`, `failing` = one failure, `down` = a
second one at least 45 seconds later), `nas_alerts` and `told`. `health.target` is a hash of the connection and the version of its secret, so
an answer about yesterday's address never counts today. Runs and connection tests report through `heard()` as well, and only the monitor tells: it
compares what is known with `told` and sends what is new to the notification event `connection`. Refused credentials
are tried after 15 minutes, then hourly (a product may lock the address out); HTTP 429 is an answer, not a failure.
It skips a connection a run uses, or whose machine a run changes, and drops an answer that such a run may have spoiled.

### Drift

- **Infrastructure:** a plan without applying. Each difference is an item with spec value and
  Proxmox value. Default every 15 minutes (`drift_interval_min`).
  The update and vulnerability check can run on its own interval too (`updates_interval_hours`), and
  channels with the event `vulns` get one message per check for findings the last scan did not have, from
  `alerts.min_severity` on.
- **Guests:** modules in check mode over SSH for VMs with `guest_drift: true`. Commands without
  a guard (`creates`/`unless`/`onlyif`) and restarts are not counted as drift.
- Each infrastructure item can be **reverted** (an apply puts the spec value back; the UI sends
  you to the rollout page of that machine to review the plan first) or **adopted**
  (`POST /api/drift/adopt` copies the Proxmox value into the spec and commits it). Guest items
  are **fixed** by a configure run.

### Updates

Agentless, over the module SSH connection. The job `updates` runs one script per guest:
`apt-get update`, a simulated `apt-get upgrade --with-new-pkgs` (the `Inst` lines are parsed;
a `-security` origin flags the package), `/var/run/reboot-required(.pkgs)` or an installed kernel newer than the running one, and if docker runs,
`docker inspect` of the running containers and their images plus `docker compose ls`. For image
tags not decided locally a second script asks the registry with `docker buildx imagetools
inspect` (no pull) and compares the digest with the image's `RepoDigests`; registry errors make
that image `unknown`. The job `upgrade` runs `apt-get upgrade --with-new-pkgs` (no removals),
`docker compose pull` + `up -d --remove-orphans` per selected stack, `docker image prune -f`, an
optional reboot when required (`reboot`) or in any case (`force_reboot`, one named machine, never in a job step), and checks
again. A run that only reboots also counts a newer kernel the last scan found beside the running one. The reboot is done when
`/proc/sys/kernel/random/boot_id` is another one. A physical host never reboots in a call for several machines: its guests
could go down in the middle of their own updates. Results per VM: `.proxer/updates.json`.

With the option `pilot` the upgrade is staged (`Engine.update` → `_staged_update`): the pilot
machine first, then the other machines in spec order, one at a time. After each update
`wait_healthy` asks the guest every 5 seconds, at most `health_timeout` seconds (default 120),
until two answers in a row are clean: `systemctl is-system-running` is past `starting`, no unit is
`failed` or in `auto-restart` that was not before the update, and every container that ran before
runs again and is not `unhealthy`. The reading from before the update is the baseline, so old
problems are not held against the update. The first machine whose update or check fails ends the
run as failed; the machines after it are not connected to at all. A pilot that is not among the
machines of the run, or cannot be updated now, fails the run before any machine is touched. Events:
`rollout` (status `running`, `succeeded`, `paused`, `failed`, `cancelled`; `pilot`, `group`,
`failed`, `problems`, `untouched`) and `rollout_host` per machine (`running`, `healthy`, `failed`,
`untouched`; `problems`, `reboot_due`). In a job step the machines also get their `step_host` status
(`skipped` with a note for the ones left alone).

### Proxer itself (`updatecheck.py`, `releasenotes.py`, `selfupdate.py`)

The service cannot become root (no capability but the one to bind a port below 1024, no sudo, a read-only system), and the update from the web UI does not
change that. It writes one file, `/run/proxer/update-request`, with a version. `proxer-self-update.path` sees it and starts a
oneshot of root's, `proxer-self-update.py`, in a unit of its own, because the update stops `proxer.service`.

- **The request is untrusted.** Root opens it without following links, takes only a plain file of the service's user, 32
  bytes at most and ten minutes old at most, and only `X.Y.Z`: newer than what is installed, on an install that follows
  the latest release of a repository on github.com. No option, path or address comes from the service.
- **What it runs** is `proxer-update` with `PROXER_VERIFY=require`: a release whose signature is missing or wrong is
  refused, also where a person at the terminal gets a warning. So the worst a broken-in service can do is to install a
  newer genuine release.
- **State** is in `/var/lib/proxer-update`, written by root only: `status.json` and the log without control characters and
  secrets. It is outside of what a rollback puts back. A `running` whose process is gone reads as `interrupted`.
  `point` names the rollback point of the update: the installer writes it to the disk before it replaces anything, so
  after an interruption the page knows whether anything was changed. The installer adds `done` to it at its end, `proxer-rollback` `undone`.
- **A request is carried out once.** It is taken away before the update starts, `/run` is empty after a boot, and the
  service takes back one that nobody answered for a minute.
- **No run starts** from the request to the end of the update (`JobRunner.held`), and none may be going at its start.
- **The page** keeps asking `GET /api/update/run` while the service is away and loads itself anew after a success.

`ReleaseWatch` looks for a release every `release_check_hours` hours on the scheduler's tick, tells the channels with the
event `proxer_release` once per version, and writes the end of an update into the audit log.

### Images

The host installer creates the directory storage `proxer` (`/var/lib/proxer-storage`, content
`snippets,import,vztmpl`) and bind-mounts it at `/mnt/proxer-storage`. Proxmox cannot upload snippets
through the API, so Proxer writes the cloud-init vendor data for build VMs there. Proxer ships no
images: they are added from the hub ([hub.md](hub.md)), which offers Ubuntu 26.04, 24.04 and 22.04 and
Debian 13 and 12 and Home Assistant OS, or defined in the workspace. A VM's `image` clones the newest
template of that image; static templates in Settings (`templates:`) still work.

## API (all JSON; cookie session or `Authorization: Bearer pxr_…`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/info`, `/api/health` | Version, SSH public key; `instance` of `/api/health` changes with every start of the service |
| GET | `/api/update` `?lookup=true` | Before an update of Proxer itself, read-only: installed version and source, what the install follows, the version an update installs, the releases in between, free disk space, rollback points, the commands root runs. `lookup` asks the repository, each time (an answer of the last ten seconds is taken again). What cannot be read (host data, root-only rollback points) is `available: false` with a `reason`. `changes.breaking`: `none`, `some` or `unknown`, with a `mark` for this very list. `start`: whether an admin can start it here, and why not |
| POST | `/api/update/start` | Admins in the web UI only, never a token: `{version, seen, accept_breaking}` (`seen`: the `mark`). Looks again, then asks root's program for the update. 409 while runs go or when this install cannot be updated from here |
| GET | `/api/update/run` | Admins: how that update goes or went (`state`, `from`, `to`, `step`, `error`, `rollback`, `installed`, the end of its `log`) |
| GET | `/api/auth/status` | Is the login on, is a password set, is this request logged in and as whom, the login provider's name (`sso`), minimum password length (public) |
| GET | `/api/auth/oidc/login`, `/api/auth/oidc/callback` | Login through the provider: to it, and back from it (public, for the browser) |
| GET, PUT, DELETE | `/api/oidc` | The login provider's configuration, without the client secret (admin) |
| POST | `/api/oidc/test` | Read the provider's configuration and keys with these settings, save nothing (admin) |
| POST | `/api/auth/login`, `/api/auth/logout`, `/api/auth/password` | Log in (`username`, `password`; sets the session cookie), log out, change your own password |
| GET | `/api/schema/{vm,host,image,module,settings,baseline,job,integration,certificate,subnet,app,app-set}` | JSON Schema of each file type |
| GET/PUT | `/api/settings` | `proxer.yaml` (PUT: admin role or admin token; the endpoint stays the bound one; `default_image` must be an image or a static template, or empty; secrets of new or changed `notifications` channels must exist and fit) |
| GET | `/api/notifications/events` | What a channel can subscribe to: `[{id, label, hint, default}]` (admin) |
| POST | `/api/notifications/telegram/chats` `{secret}` | The chats a Telegram bot heard from in the last 24 hours, for the chat ID of a channel (admin) |
| GET | `/api/summary` `?language=en\|de` | The facts of the daily summary now, with their levels; starts no check |
| POST | `/api/summary/send` | Send it now to the channels with the event `summary` (admin) |
| POST | `/api/messages` `{title, text, level}` | Send a text of an agent or a script to the channels with the event `message`; at most 20 in an hour, refused with a value of the secret store in it |
| GET | `/api/notifications/status` | Last delivery per notification channel since the start: `{name: {at, ok, error}}` (admin) |
| POST | `/api/notifications/test` `{channel}` | Send a test message to a channel, saved or not (admin); 502 with a general reason, never the other side's answer |
| GET | `/api/settings/connection` | Endpoint the Proxmox token is bound to, TLS mode (`ca`, `system`, `off`) |
| GET | `/api/git-remote` | The workspace's git remote: saved address and branch, Proxer's public key for it, stored host keys (fingerprints), last push (`at`, `commit`), `pending` commits, `syncing`, last error (`kind`, `message`). Never the private key |
| POST | `/api/git-remote/test` | A push that sends nothing (`git push --dry-run`): `{ok, kind, message, status}` (admin) |
| POST | `/api/git-remote/sync` | Push now and wait; 502 with the reason when it fails, 422 without a remote (admin) |
| POST | `/api/git-remote/key` | Replace the key pair (admin) |
| DELETE | `/api/git-remote/host-keys` | Forget the stored host keys (admin) |
| GET | `/api/modules`, `/api/modules/{id}` | Modules with inputs, steps as data, `effects` (what it changes on a machine, read from its steps), usage (`used_by`, `in_baseline`, `drift_on`) where they came from (`hub`: state, version, source, update), and `helper_for` for a module Proxer adds by itself, which the lists in the UI leave out; one module with its YAML, spec and templates, every step also in words (`text`, `check`, `when_text`, `params`, `source`, `inputs`) and `input_use` (which steps read an input) |
| PUT, DELETE | `/api/modules/{id}` | Create or replace a workspace module (`spec` or raw `yaml`, plus `templates`/`files`; files the editor cannot edit are kept, `GET` lists them as `kept_files`; `?create=true` answers 409 when the id exists); delete it (409 while a machine uses it) |
| POST | `/api/modules/validate` | Lint a draft without saving: errors, warnings, normalized YAML (needs write access: not usable with the read scope or the viewer role) |
| GET | `/api/step-types` | Step types with their parameters (drives the module editor) |
| GET, PUT | `/api/baseline` | Modules every machine gets (`baseline.yaml`) |
| GET | `/api/variables` | Read-only: settings, baseline inputs, per machine × module the effective input values with their source (`default`, `baseline`, `machine`, `unset`), `vm.*` per machine, documented `facts.*`; secrets only as set/unset and the vault entry that holds them (names only, nothing is decrypted); dependency warnings per machine |
| GET | `/api/vms`, `/api/vms/{name}[?live=true]` | VMs with address (`live`: asked from Proxmox now, not the recorded one), secret keys set, drift count, `modules_effective` (what runs: baseline modules unless excluded, then its own, in run order, with `source`) and `module_warnings` (missing `requires`, conflicts) |
| POST | `/api/vms` | Create a VM spec; 409 when the name exists. A spec without `image` (here and in PUT) gets `settings.default_image` |
| PUT/DELETE | `/api/vms/{name}` | Create/update/remove the spec (and commit) |
| POST | `/api/preview` | Spec YAML, desired Proxmox settings and module steps for an unsaved VM |
| GET | `/api/plan` | What an apply would change right now |
| GET | `/api/drift`, POST `/api/drift/adopt` | Last drift report; adopt one field into the spec. The body carries `expected` (the value on Proxmox the user saw); Proxmox is read again and a different value answers 409 with `current` |
| POST | `/api/plan/preview` | The Proxmox plan of one unsaved VM spec: `changes`, `replace` (would destroy and rebuild it), `unmanaged`, `warnings` (what does not fit, `capacity.py`). Read-only; the editor's replace warning and the notes in its summary |
| GET | `/api/guests` | VMs and containers on Proxmox that are not in the workspace, read-only; `sees_all` and the `command` that gives the right to see all. Closed to accounts with machine groups |
| POST | `/api/guests/{vmid}/appliance` | `{name, address?, web?}`: write `vms/<name>.yaml` as an imported appliance, one commit. Changes nothing on Proxmox |
| GET | `/api/import/vms` | VMs on Proxmox (no templates): `managed_by` (in the spec, matched by VM ID) or `importable`. Write scope |
| POST | `/api/import/vms/preview` | For `vmids` (optional `names` per VM ID): the spec that would be written, `unmapped` (what a spec cannot hold or what is missing) and `conflicts` (name or VM ID taken, invalid name, MAC or address clash). Read-only towards the workspace and Proxmox |
| POST | `/api/import/vms` | With `confirm: true`: write `vms/<name>.yaml` (`imported: true`, the VM ID) in one commit; 409 and nothing written when any VM has a conflict. Changes nothing on Proxmox |
| GET | `/api/vms/{name}/login-script` | The script that sets up Proxer's login `proxer` on a VM it cannot get into; holds the public key only |
| GET | `/api/vms/{name}/copy` | A draft for a copy (`machines_api.py`): `vm` without VM ID, MAC, fixed addresses and DNS names, a card in a known subnet with `subnet`; `notes` on secrets, jobs and apps. Saves nothing. Not for limited accounts |
| POST | `/api/machines/{name}/rename` `{name, run}` | Another name for a VM, container or host (see [Rename](#rename)). `files`, `mentions` (free text with the old name) and the `run`. 409 while a run is going. Not for limited accounts |
| POST | `/api/machines/tags` `{machines, add, remove}` | Tags of several machines in one commit, all or none. Not for limited accounts |
| POST | `/api/vms/{name}/manage` | Hand an imported VM over: add the `proxer` tag on Proxmox (`{vmid, confirm: true}`; the VM ID must match the spec). Admins only |
| GET | `/api/updates`, `/api/vms/{name}/updates` | Last update check per VM (apt, reboot, docker stacks and images); `newer` of a container: higher versions than its fixed tag |
| POST | `/api/image-updates/preview`, `/api/image-updates` | `{machine, container, tag}`: write a newer version (one of `newer`) to where the workspace has the image. Answer: `place` (app, machine or job, `changes`, `also` = other machines of the job), `run` to start next, `backup` (that run backs up first), `back_up` (the machines it changes that can be backed up). With `place` of the preview the save is refused when it would be another one by now. 409 with the reason when Proxer does not manage it |
| GET | `/api/images` | Images with their built template (`versions`; there is no GET for one image) |
| PUT, DELETE | `/api/images/{id}` | Create or change an image; remove it (409 while a machine uses it or it is the default image) |
| GET, POST | `/api/hosts` | Physical hosts with `connection` (last check, facts, host key fingerprints); create. `support`: distributions and architectures; `broken`: files that do not load |
| GET, PUT, DELETE | `/api/hosts/{name}` | One host. A new address, port or user needs a new connection check. Delete touches nothing on the machine |
| POST | `/api/hosts/{name}/preview` | The spec file and module steps of an unsaved host; read-only |
| GET | `/api/hosts/{name}/bootstrap` | The bootstrap package (`bootstrap.sh`, `README.txt`): Proxer's public key, no secret |
| POST | `/api/hosts/{name}/check`, `/forget-key` | Log in once and read the facts (the first success connects the host); forget the SSH host key (`confirm`) |
| GET, POST | `/api/hosts/{name}/analysis`, `/analyze`, `/import` | Application analysis, started by a person only: no run or schedule calls it. The import writes modules, the host file and secrets, all or nothing |
| GET | `/api/certificates`, `/api/certificates/{id}` | Certificate definitions with `status` (`state`: valid, expiring, expired, failed, never; expiry, last attempt, result, error, next renewal); `broken` lists files that do not load |
| PUT, DELETE | `/api/certificates/{id}` | Create or change a definition (`?create=true`: 409 when it exists; the DNS connection must be able to set TXT records, the deploy job must exist, the author needs write access to the target secret's environment and jobs must be allowed there); remove it (the secret stays). Issuing is the job action `certificate` |
| GET | `/api/checks` | Every check that repeats (drift, updates, service checks, disk space, certificates, backups, restore tests, releases of Proxer): on or off, where that is set, last result, channels that are told (`checks.py`; stores nothing) |
| GET | `/api/schedules` | All cron triggers (jobs, images, drift, update check, certificate renewal) with next and last run (read-only: schedules are triggers of job definitions) |
| GET | `/api/status`, `/api/vms/{name}/status`, `/api/nodes` | Live status, node usage, storages, bridges |
| GET | `/api/container-templates` | System templates for containers, read live (`?node=`): `id` (a container's `image`), version, `downloaded` |
| GET | `/api/doctor`, `/api/proxmox/check` | Readiness checks |
| GET/POST/PUT/DELETE | `/api/tokens`, `/api/tokens/{name}` | API tokens with `scope` (read, write, admin, secrets), `expires_days` and `approve_deletes` (PUT changes only this one) (admin role or admin token) |
| GET | `/api/deletions`, `/api/deletions/{id}` | What tokens with `approve_deletes` asked to delete: `title`, `lines`, `notes`, `status`, `run`, `can_decide`. A token sees its own requests |
| POST | `/api/deletions/{id}/approve`, `/reject` | Decide (a login with the rights for it, never a token) |
| GET, POST | `/api/secrets` | Vault entries as metadata (`?prefix=`, `?kind=`); create one (`value`/`fields`, or `generate: true` with `length`, `charset`) |
| GET, PUT, DELETE | `/api/secrets/{name}` | One entry's metadata; create or change it (no `value` = metadata only); delete it. A token with scope `read` never creates, changes or deletes one |
| POST | `/api/secrets/{name}/reveal` | Value and fields (read access to the entry's environment; audited) |
| POST | `/api/secrets/generate` | A random password or SSH key for the form; stores nothing |
| GET | `/api/secrets/audit` | Who did what to which entry, newest first (`?name=`); non-admins see their environments only |
| GET | `/api/secrets/usage` | Where each entry is referenced (machines, baseline, jobs, modules) |
| GET | `/api/secret-approvals` | Every use of a secret by a module with its state (`approved`, `missing`, `changed`, `revoked`), the module version and `can_approve`; uses of secrets you may not list are left out |
| POST | `/api/secret-approvals/approve`, `/revoke` `{place, module, secret, version}` | Decide about one use (read access to the secret; `*` needs an admin; not with a token of scope `read`). Approve answers 409 when the module is another version than the one given |
| GET, POST | `/api/secret-envs` | Environments you may list (with your level); create one (admin) |
| PUT, DELETE | `/api/secret-envs/{id}` | Change name, colour, `jobs`, `access` grants; remove an empty one (admin) |
| GET | `/api/secret-store` | How the exchange with 1Password goes, for everybody who may read: `on`, `last_sync`, `last_error`, numbers (`pending`, `missing`, `failed`, `waiting_deletes`, `leftover`, `unused_items`), and by name the secrets this account may list. Never a value, a vault or an account |
| GET | `/api/onepassword` | 1Password as the secret store: `on`, `mode` (`one`, `two`), the vaults, `pending`, `missing`, `failed`, `leftover`, `ignored`, `tidy`, last look and error, `sharing` (admin) |
| POST | `/api/onepassword/check` `{token}` | The vaults a service account reaches; saves nothing (admin, not with a token) |
| PUT, DELETE | `/api/onepassword` `{token, vault, shared}` | Switch it on or change it (`token: null` keeps the stored one, `shared` = the second vault); switch it off (admin, not with a token) |
| POST | `/api/onepassword/sync` | Fetch and write now; 502 with the reason when it fails; a token may once in five minutes, else 429 (admin) |
| POST | `/api/onepassword/resolve` `{name, action}` | A secret whose item is gone there: `restore` or `delete` (admin, not with a token) |
| GET | `/api/onepassword/tidy` | What the titles and types of the items would become: `items` with `title`, `new_title`, `type`, `new_type`, `fields`, `new_item`, `note`; changes nothing (admin) |
| POST | `/api/onepassword/tidy` `{names}` | Change these items in the background; `tidy` of the status counts them (admin, not with a token) |
| PUT | `/api/onepassword/sharing` `{kind, key, shared}` | Whether agents may read a secret, those of an owner (`web01`, `_app.<id>`) or of an environment; `null` = no choice of its own (admin, not with a token) |
| GET | `/api/secret-envs/subjects` | Users, roles and tokens an environment can grant access to |
| GET | `/api/secret-envs/{id}/uses` | What still names the environment as the place to generate a secret in (`${secret:...\|generate,env=<id>}`, `secret(..., env='<id>')`): machines, baseline, apps, jobs, modules. Asked before it is removed (admin) |
| GET, POST | `/api/users` | Logins and roles (admin) |
| PUT, DELETE | `/api/users/{name}` | Role, display name, disabled, new password; delete (admin) |
| GET | `/api/auth/me` | Who the request is: user and role, or token and scope, and the machines it is limited to (`machines`, null = every machine); `approve_deletes` of a token |
| GET | `/api/what-runs` | Per machine: `apps`, `modules`, `dns`, `proxy`, `nas`, `jobs`, each entry with `by` (the job, app, connection, machine or baseline it is written in; apps and jobs have their own `id` instead); `elsewhere` for what leads to no machine. From the workspace alone. `?machine=` = this one only |
| GET | `/api/map` | The lab as a map (`labmap.py`): `parts` (nodes, machines, apps, database servers, external services), `connections` between them (`from` needs `to`; `kind` runs-on, database, proxy, dns, nas, backup; `reason`) and `states` per part. The connections come from the workspace alone (`labmap.connections(store)`, always in the same order). The states come from what is known already: the list of Proxmox (kept for 3 seconds; when it does not answer, for 10), the service checks, the connection checks and the last run of an app. No check is started, and what is not known or too old is `none`, never `ok`. `unread`: files that do not load. The page Map asks every 10 seconds, every 5 while a part is `busy` |
| GET, PUT | `/api/dashboard` | The dashboard of the services (`dashboard.py`): `title`, `groups`, `tiles` (`id`, `kind` app, service, deployed, host, proxmox or link, `name`, `url`, `version`, `description`, `icon`, `color`, `group`, `hidden`, `own` = without the changes, `own_hidden` = not shown unless listed, `state` as on the map, null = not watched, `logo` = its picture for a light and a dark ground, `signed_in_only`), `theme`, `accent`, `layout` (`id`, `x`, `y`, `w`, `h` on 12 columns, empty = by group), `widgets` and what they say in `data` (`widgets.py`; `?all_widgets=true`: of every kind), `config` = `dashboard.yaml`, `error` when it does not load. PUT takes the whole file, as one commit. Starts no check. Limited accounts get the apps on their machines, no links, no widget but the clock and no `config`, and cannot save |
| GET | `/api/dashboard/logos`, `/api/dashboard/logos/{name}` | Names of logos that hold `q`, and the picture of one (`logos.py`). They come from the collection Dashboard Icons or from the service's own page, are kept in `.proxer/logos/` and are served with a policy that runs nothing |
| GET, POST, DELETE | `/api/dashboard/link` | The lasting link to the dashboard (`kiosk.py`), admins only: whether there is one (`active`, `created`, `by`), make it (`key`, in this answer only; one there was before ends), switch it off. Only its SHA-256 is kept in `.proxer/kiosk.json` |
| GET | `/api/kiosk` | The dashboard without a login, for the key of the lasting link in the header `X-Proxer-Kiosk`: `title`, `groups`, the look, the shown `tiles` with the fields the page draws, the widgets with their numbers (no names, no lists), `instance`. The key opens this route and `/api/kiosk/logos/{name}`, the logos of these tiles |
| GET | `/api/documentation` | The homelab as notes for Obsidian (`documentation.py`): `pages` (`path`, `kind`, `id`, `title`; with `?text=true` the `text` too, `?page=` = one page with its text), `folder`, `own_folder`, `held` (pages that are not given out: `path`, `kind`, `id`, `leak`, and the names of the `secrets` if the caller may see them), `unread`. From the workspace alone, not for accounts limited to machines |
| GET | `/api/documentation/zip` | The same pages as a ZIP. The same workspace and noted DHCP addresses give the same bytes |
| GET | `/api/documentation/folder` | The vault the pages are written to: `enabled`, `machine` and `path`, or `url`, `branch` and `path` of a git repository, `public_key` and `host_keys` for it (admin), `last` (`at`, `ok`, `kind`, `message`, `written`, `archived`, `errors`), `next` attempt, `writing`, `pending`, `waiting` (`path`, `why`: changed, there, deleted, gone), `mine`, `left` (older versions of held pages), `machines` (admins only) |
| PUT | `/api/documentation/folder` | Set `enabled`, and `machine` and `path` or `url`, `branch` and `path`; 422 for a machine Proxer leaves alone and for the mirror of the workspace (admin) |
| POST | `/api/documentation/folder/test` | Look at `machine` and `path` or at `url`, `branch` and `path`, write nothing: `ok`, `message`, `owner`, `obsidian`, `empty`, `homelab` (admin) |
| POST | `/api/documentation/folder/write` | Compare and write now; `again`: also what is gone. 502 with the reason, 409 while a run works there (admin) |
| POST | `/api/documentation/folder/choice` | `paths` and `keep`: leave the user's version, or write Proxer's and archive the other (admin) |
| POST | `/api/documentation/folder/key` | A new key pair for the git repository (admin) |
| DELETE | `/api/documentation/folder/host-keys` | Forget the stored host key of the git server (admin) |
| GET | `/api/needs` | What each function needs (`needs.py`): `state` (ready, partly, missing, unused, unknown), `needs` with their state and where to set them up, `without`, `notes`, `doc`. From the workspace and one look at Proxmox, kept for 15 seconds (`?fresh=true` asks again); other applications are not asked |
| GET | `/api/energy` | What the devices behind smart plugs use (`energy.py`): per meter `watts` (null with `problem`), and for `today`, `month`, `year` `kwh`, `cost`, `missing` hours and `since`; `calculated`, `until`, `total`, `connections` with their errors. `?fresh=true` asks the source again. Closed to limited accounts |
| GET | `/api/energy/history?period=hour\|day\|month` | The kWh per meter of the last 48 hours, 31 days or 12 months (null = nothing measured, `running` = not over) |
| GET, PUT | `/api/energy/config` | `energy.yaml`: `price`, `currency`, `meters` (`id`, `name`, `connection`, `power`, `energy`, `measures`) |
| GET | `/api/integrations/{id}/energy/sensors` | The power and energy sensors of a connection, read now |
| GET | `/api/ai` | The AI mode: `enabled`, `state` (off, stopping, starting, ready, failed), `step`, `error`, `blocked` (`text`, `command`: why the model cannot run here), `machine` and `old_machine` (the container 0.33 made), `run`, `keep_loaded`, `slow` (`text`, `command`: more cores would help). `?check=false` does not ask the model: `state` is off or on |
| POST | `/api/ai/on`, `/api/ai/off` | Switch it, without a body. On loads the model into Proxer's own container, 409 when there is no room; off deletes it (admin, no token) |
| POST | `/api/ai/keep` | `{keep}`: whether the model stays in memory when nobody asks (admin, no token) |
| GET, POST | `/api/ai/chat` | The own conversation (`entries`, `busy`), and a question `{text, alone}`. The answer comes later in the GET; `alone`: the model does not get the question before it (no token) |
| POST | `/api/ai/chat/warm` | Somebody is about to ask: load the model and have it read the list of the machines, in the background (no token) |
| POST | `/api/ai/chat/new` | Start over; 409 while a question is being answered |
| POST | `/api/ai/chat/cards/{id}/confirm`, `.../form`, `.../dismiss` | Do what a card shows, with changed `values` and for a deletion the `name`; go on in the form (`href`); drop it |
| GET | `/api/usage/{kind}/{id}` | What refers to a `machine`, `module` or `job` (`used_by`) and what it refers to (`uses`): `{kind, id, how, missing}`. Worked out on every call; hidden machines, jobs and connections are left out, secrets appear by name only |
| GET | `/api/machine-groups` | Machine groups and the accounts and tokens they limit (admin) |
| PUT, DELETE | `/api/machine-groups/{id}` | Save a group `{name, machines, access: [{subject, rights}]}`, or delete it (admin) |
| POST | `/api/machine-groups/limit` | `{subject, limited}`: limit an account to its groups, or give it every machine again (admin) |
| GET | `/api/images/catalog` | The hub's images to add or start from (each a full image definition plus `version`, `source`, `added`) |
| GET, PUT, DELETE | `/api/subnets`, `/api/subnets/{id}` | Subnets (`ipam.py`): ranges, reservations, and every address in use, worked out from the machines, Proxmox and the last scan. There is no lease list. `subnet` on a network card of `POST/PUT /api/vms` becomes a concrete address under one lock; it is never stored. |
| GET, POST, DELETE | `/api/subnets/{id}/next`, `.../reservations`, `.../scan` | Next free address (probed), reserve and release, look for unknown devices |
| GET | `/api/hub`, `/api/hub/search`, `/api/hub/updates` | The hub ([hub.md](hub.md)): modules, apps and images of the configured sources, what is installed and in which state (`hub`, `modified`, `own`), available updates; `search` narrows the catalog down (`q`, `kind`, `category`, `installed`) and answers in a short form with the categories counted. Reads the cached indexes (`.proxer/hub/`) or the bundled snapshot; no network |
| POST | `/api/hub/refresh` | Fetch every source's index now |
| GET | `/api/hub/modules/{id}[?version=]`, `/api/hub/images/{id}` | Preview before installing: the module's inputs, steps and shell lines, and the diff of every file against the workspace |
| POST | `/api/hub/modules/{id}/install`, `.../update`, `/api/hub/sets/{id}/install`, `/api/hub/images/{id}/add`, `.../update`, `/api/hub/upload` | Install (with requirements), update (`mode: replace` or `keep` for a module changed here), modules that belong together, an image, an uploaded archive. Checksum and archive rules apply; each action is one commit and updates `hub.lock.yaml` |
| GET, POST | `/api/hub/app-sets/{id}[?version=]`, `.../install` | Preview an app of the hub before installing; write a version of it into the workspace |
| DELETE | `/api/hub/modules/{id}` | Remove a hub module; 409 with `used_by` while a machine, host, the baseline, a job definition or an image's defaults names it |
| POST | `/api/images/preview` | The cloud-init vendor data a build of the posted image would use (empty for an appliance) |
| GET | `/api/docs`, `/api/openapi.json` | Swagger UI and the OpenAPI schema (login required) |
| GET | `/api/files`, `/api/files/content?path=`, `/api/history` | Workspace files and git log |
| GET | `/api/history/{hash}` | One commit: `files` (`path`, `status`, `added`, `deleted`, `binary`, a bounded `diff` with credentials masked, `truncated`), `hidden` (files on protected paths, not shown) and `runs` (the runs that started from it; a run carries `commit`). Read-only |
| GET, POST | `/api/history/{hash}/restore` | Bring one file back to its version of that commit (`history_api.py`): GET with `?path=` is the preview (`change` create, modify or same; `diff` from now to then; `problems` that stop it; `warnings`), POST `{path}` saves the older content through the save function of its kind, as one new commit. Only `vms/*.yaml`, `hosts/*.yaml`, `jobs/*.yaml` and `baseline.yaml`; nothing is removed, the history is never rewritten |
| GET | `/api/history/pending` | Changes that are saved but that git could not commit yet (`message`, `author`, `paths`). Every route that saves to the workspace answers with the header `X-Proxer-Commit`: the short hash of the commit, `unchanged`, or `pending` |
| GET | `/api/logs[?level=&after=&limit=&q=]` | The service log (admins): last 2000 lines in memory, redacted (`proxer/logs.py`); level from `log_level` in `proxer.yaml` or `PROXER_LOG_LEVEL` |
| GET | `/api/audit[?limit=&before=&actor=&area=&via=&q=]` | The audit log (admins, `proxer/auditlog.py`): who changed or started what, newest first; `more`, `actors`. The outermost middleware records each request that changes something, `JobRunner` each run with its result. A new writing route needs a line in `auditlog.ACTIONS`, or in `NOT_RECORDED` with the reason (a test checks it) |
| GET | `/api/open-changes` | What is saved but not rolled out yet, per machine (`proxer/openchanges.py`): the spec against the note of the last rollout in `.proxer/rolled-out.json`, which runs, plans and guest checks keep. Asks no machine |
| GET | `/api/states` | The one state of every machine and app (`proxer/states.py`), worked out from the same note, the runs and the last list of machines. Asks no machine |
| GET | `/api/rollout[?vm=]` | Rollout preview by stage: spec commits since the last rollout, Proxmox plan with `warnings` (what does not fit), modules per guest, last drift check, and which stages each action runs |
| GET, POST | `/api/sizing` | The load of every VM and container in 30 days and a better size (`suggested`, `reasons`, `state`); POST `{machines: {name: {cores, memory_mb}}}` saves sizes in one commit, for limited accounts with the right `run` |
| GET | `/api/space` | Disks of the machines and storages of Proxmox at the last space check: size, used, free, percent, limit, `low`; `jobs` with a `space-check` step |
| GET | `/api/service-checks[?history=true]` | Service checks per machine: last result, reason, answer time, since when, modules whose checks start with the next configure run (`waiting`); with `history` the last 24 hours |
| GET | `/api/vulns[?severity=&fixable=]` | Last vulnerability scan per VM (`engine/vulns.py`: dpkg/apk inventory over SSH, host and container images, matched against OSV.dev, fix state from the apt candidates and registry digests) |
| GET | `/api/integrations`, `/api/integrations/types` | Connections with provider label, capabilities, `health` (does it answer: `state` ok, failing, down or unknown, `kind`, `message`, `checked`, `since`, `last_ok`, `stale`, `next`), the `alerts` of a NAS (`alerts_error`: why they could not be read last time), and per kind the counts and time of the last comparison (`{integrations, broken}`); `status` is how the last run or test ended; with `?uses=true` also `uses`, what depends on each (connectionuse.py); a type names in `hub_modules` and `hub_app_sets` what installs it; the providers with supported products, credentials help and the JSON Schema of their `config` |
| GET, PUT, DELETE | `/api/integrations/{id}` | One connection with its last DNS check (`dns`), the records Proxer owns (`owned`) and wants (`desired`); create or change it (`config` checked by the provider; the author needs read access to a new secret reference, also when the endpoint, the type or the TLS rules change; the secret's environment must allow jobs; `?create=true` answers 409 when the id exists); remove it (409 while a job step names it; nothing changes on the application) |
| POST | `/api/integrations/{id}/test` | Connection test of the saved connection, or of the connection in the body (nothing saved; needs read access to its secret): `{ok, message, kind}` |
| POST | `/api/integrations/{id}/dns/records` | The options of a step `dns-record`: adds it to the job `dns-records`. One commit, nothing on the server before the job or an apply runs. 422 when the name is wanted already |
| POST | `/api/integrations/{id}/dns/machines` | `{hosts, pattern, ttl}`: a step `dns-machines` in that job; one per connection |
| POST | `/api/integrations/{id}/dns/to-job` | Move the records and the rule for machines of the connection into that job. What is wanted stays the same; 409 when there is nothing to move |
| POST | `/api/integrations/{id}/dns/adopt` | Take over a conflicting record `{name, type, expected}`: Proxer owns it from then on. Reads the record again, 409 when it no longer has `expected`. Changes nothing on the DNS server |
| GET | `/api/integrations/{id}/proxy` | Proxy connection, without asking the proxy: the last check or apply (`report`: `items`, `certificates`, `counts`), the wanted hosts with resolved targets (`desired`), owned hosts and uploaded certificates |
| GET | `/api/integrations/{id}/proxy/options` | Read from the proxy now: its certificates (`ref` = `npm:<id>`, never key material) and access list names, for the host editor. Write scope (it logs in at the proxy) |
| POST | `/api/integrations/{id}/proxy/hosts` | The options of a step `proxy-host`: adds it to the job `proxy-hosts`. One commit, nothing on the proxy before the job or an apply runs |
| POST | `/api/integrations/{id}/proxy/to-job` | Move the proxy hosts of the connection into that job; 409 when there is nothing to move |
| POST | `/api/integrations/{id}/proxy/adopt` | Take over a conflicting proxy host `{host_id, domains}`: reads it again, 409 when its domains changed. Changes nothing on the proxy |
| GET | `/api/integrations/{id}/proxy/import` | Every proxy host with what an import would do (`action`: add, update, same, conflict) and `not_imported` (redirection hosts, 404 hosts, streams). Read-only, write scope |
| POST | `/api/integrations/{id}/proxy/import/preview`, `/api/integrations/{id}/proxy/import` | `{host_ids}`: per host the entry (`host`), the replaced one (`current`), `unmapped` and `conflicts`; with `confirm: true` new hosts become steps of the job `proxy-hosts` and wanted ones are changed where they stand (one commit) and ownership is recorded; 409 and nothing written when any host has a conflict. Nothing changes on the proxy |
| POST | `/api/mcp` | MCP server (Streamable HTTP, JSON-RPC: initialize, tools/list, tools/call, resources/list, resources/read). Each tool is one in-process REST call with the caller's token (`proxer/mcp.py`), so scopes and secret-store rules apply unchanged; `tools/list` shows only what the scope allows. Every route of this table is a tool or listed in `NOT_TOOLS` with the reason (accounts and access stay with a person); the tool `guide` and the resources `proxer://guide/<topic>` carry the workflows (`proxer/mcp_guide.py`). `GET /api/mcp` answers 405 (no server-initiated stream) |
| GET | `/api/integrations/{id}/nas` | NAS connection, without asking the NAS: the last check or apply (`report`: `items`, `counts`) and the wanted NFS shares with their machines resolved (`nfs`), the folders from jobs (`steps`) |
| GET | `/api/integrations/{id}/nas/overview` | Read from the NAS now (at most ten seconds old): `system`, `pools`, `disks`, `alerts`, `load`, `update`; null parts are explained in `notes` |
| POST | `/api/integrations/{id}/nas/adopt` | Take over a dataset or share `{kind, key, id}`: a conflict becomes Proxer's, anything else is also written into the job `nas-shares`, a volume into the connection (one commit). 409 when it is gone, 422 when an entry cannot hold its settings. Changes nothing on the NAS |
| GET | `/api/nas-shares[?machine=NAME]` | NFS shares of every enabled NAS: `source`, `state`, `managed`, and with `machine` whether it may mount it (`open`: yes, pending, no, unknown). `nas`: the connections, with `error` when one did not answer |
| POST | `/api/integrations/{id}/nas/share` | `{path, machines}`: let machines mount a share, or want a new one with its dataset. One commit, nothing on the NAS before `nas-apply`. 409 for a share that is not Proxer's or a machine without address |
| POST | `/api/integrations/{id}/nas/folder` | The options of a step `nas-share`: adds it to the job `nas-shares`. One commit, nothing on the NAS before the job runs |
| POST | `/api/integrations/{id}/nas/to-job` | Move datasets and shares of the connection into that job. The NAS stays as it is; 409 when there is nothing to move |
| GET | `/api/nas-updates[?fresh=true]` | Per NAS: installed version, available update, release notes. Asked at most every six hours; Proxer never installs one |
| GET | `/api/own-backup` | Backups of Proxer itself: `local`, `encrypted`, `target`, how the `last` copy went |
| GET, PUT | `/api/own-config` | Admins in the web UI, no API token: the configuration of the service itself. `entries` (value in effect, `saved`, `source`, `pending`), `facts` (only shown), `certificate`, `restart` (`problem`, `runs`). PUT `{values: {NAME: value or null}}` changes the entries of `ownconfig.ENTRIES` and nothing else |
| POST | `/api/own-config/certificate/check`, `/api/own-config/certificate` | `{certificate, key}` (PEM): what it says and `warnings`, or 422 with the reason; the second one also puts it in place |
| POST | `/api/own-config/restart` | Restart Proxer. 409 with the reason while runs are going or waiting and where nothing would start it again; `GET /api/health` then has another `instance` |
| POST | `/api/own-backup/run` | Back up now and copy. 502 when only the copy failed |
| POST | `/api/own-backup/target` | Admin: `{nas, dataset}` or `{nfs}`, and `keep`. With a NAS, the answer's `apply` is the connection to run `nas-apply` for |
| GET | `/api/backups[?fresh=true]` | Machines with `state` (ok, overdue, failed, missing, unknown, none), newest backups and covering jobs; backup storages and connections. At most ten seconds old. Limited accounts see their machines only |
| POST | `/api/backups/proxmox-jobs` `{enabled?}` | Compare the backup jobs in Proxmox with the schedules now; `enabled` switches them on or off for good. Answer: `proxmox_jobs` of `GET /api/backups` (`state` ok, off, none, rights, error; `jobs`, `own`, `command`). Admins only |
| GET | `/api/backups/servers/{id}` | A backup server, read now: `version`, `node`, `datastore` (space, `dedup`), `runs` (gc, prune, verify), last `report`, the `command` for the Proxmox host |
| GET | `/api/restore-tests[?machine=]` | Restore tests, newest first; `network`: what is missing before one can run, with the `command` for the Proxmox host |
| GET | `/api/restore-tests/{id}` | One report with steps, checks, notes and `markdown` |
| POST | `/api/restore-tests/{id}/look` `{what, name, lines}`, `.../notes` `{text}`, `.../finish` | A kept copy: ask one of a fixed list of read-only questions; add a note; delete it now |
| GET, POST | `/api/backups/setup` | The guided setup: each step with `state` and `action`, and without a backup connection `storage_commands` (what lets Proxer write to a plain storage; `?storage=` asks for one Proxer cannot see); POST writes everything for a new backup server into the workspace (409 when a name is taken) and starts nothing |
| GET, POST | `/api/apps`, `/api/apps/{id}`, `/api/apps/preview` | Apps with status, problem, update and last run; save a new one (`{app, new_machine, install_modules, take_over, take_over_modules, drop_values}`; `new_machine` = the spec of a machine made with it, in the same commit); what it would set up. PUT changes, DELETE only forgets ([app-sets.md](app-sets.md)). Limited accounts: those on their machines |
| GET, POST | `/api/survey` | What the last look at the machines found (Docker, database servers, storage); POST looks now, at a physical host only when it is named |
| GET, PUT, DELETE | `/api/drafts`, `/api/drafts/{id}` `{kind, data}` | New machines and apps that were begun and not saved; kept outside of git, without passwords (`left_out`). For the forms of the UI |
| POST | `/api/apps/offers` `{set, version, machine, name}` | What of it an app can use, the suggestion first; with a DNS `name` also what the connections have for it |
| GET, PUT, DELETE | `/api/app-sets`, `/api/app-sets/{id}`; POST `/api/app-sets/check` | The templates of apps in the workspace, one folder per version |
| POST | `/api/app-sets/running`, `/api/app-sets/draft` | What runs in Docker on a machine; a template made from it or from a compose file, saved nowhere and without its passwords |
| GET, POST | `/api/app-sets/{id}/share`, `.../archive`, `.../submit` | What others would get, the archive for another Proxer, the pull request to the hub (admins) |
| POST | `/api/jobs` `{action, target, options, queue}` | Start an ad-hoc run: `plan`, `apply`, `deploy`, `configure`, `check`, `destroy`, `drift`, `service-check`, `space-check` (options `max_used`, `storages`), `module-remove` (target = machine, `options.module`), `app-install` (`options.backup`, `options.delete`), `app-remove` (target = app id), `image-build`, `power`, `updates`, `upgrade`, `dns-check`, `dns-apply`, `proxy-check`, `proxy-apply`, `nas-check`, `nas-apply`, `pbs-check`, `pbs-apply` (target = connection id), `vm-backup` (target = machine or none = every one, `options.storage`, `options.mode`), `vm-restore` (target = machine; `options.backup`, `options.allow_overwrite`), `restore-test` (target = machine, or `options.count` machines), `certificate` (target = certificate id or none = every enabled one, `options.force`). 409 with the `job` that is in the way when it cannot start now. `configure`, `check`, `power` and `updates` take several machines as `options.machines` instead of a target; `vm-rename` (target = the new name, `options.old`) is started by the rename |
| GET | `/api/jobs`, `/api/jobs/{id}`, `/api/jobs/{id}/stream` | Runs, one run with log (`log_times`: when each line was written), events and pipeline state, live SSE. A waiting run has `position`, `waits_for` and `waits_why` |
| GET | `/api/jobs/{id}/output/{n}` | What one step did in full: command, output, exit code; of a step that is going, what it printed so far. `n` is in its event |
| POST | `/api/jobs/{id}/cancel`, `/api/jobs/{id}/rerun` | Cooperative cancel before the next step (`{now}`: the step in work is ended too), or take a waiting run out of the queue (`{waiting}`: only that); run again (`{queue}`) |
| GET/PUT/DELETE | `/api/job-defs`, `/api/job-defs/{id}` | Job definitions with last runs, next run, token state |
| POST | `/api/job-defs/{id}/step` `{step, options}` | Change the options of one declaring step (`step`: as it is now), or remove it (`options: null`), without touching the rest; 409 when the job does not have it any more |
| POST | `/api/job-defs/{id}/run` `{params, queue}` | Start a run (operator or admin, or a write token) |
| POST/DELETE | `/api/job-defs/{id}/token` | Create/rotate (shown once) or revoke the job's trigger token |
| POST | `/api/hooks/jobs/{id}` | Start a run with `X-Proxer-Token` (or `?token=`); no session; rate-limited |
| POST | `/api/job-defs/preview-hosts`, `/api/cron/preview` | Which machines a scope matches; a cron's next runs (read-only) |
| GET/POST | `/api/discord/webhooks`, POST `/api/discord/test` | Discord webhook URLs in the vault (names only); send a test |

## Authentication

Several users, each with a role: `admin` (everything), `operator` (changes the spec and starts
runs) and `viewer` (reads). The owner account is `admin`: `proxer passwd` writes its scrypt hash to
`/etc/proxer/admin.hash`. Further users live in `/etc/proxer/users.json` and are created under
Users or with `proxer user add`. A role maps to a token scope (`admin` → admin, `operator` →
write, `viewer` → read), so users and tokens pass the same check (`main._scope_allows`).

**Login provider** (`oidc.py`, `oidc_api.py`, configuration in `/etc/proxer/oidc.json`): authorization code flow
with PKCE, state and nonce; Authlib and joserfc check the ID token (asymmetric signatures only). State, nonce and
verifier travel in a signed cookie that lives ten minutes. An account in `users.json` has `sso` (issuer and
subject) instead of a password hash; `Auth.sso_login` finds it by these two only and sets the role from the mapped
groups. A changed or withdrawn role bumps the account's epoch, and `Auth.role` returns nothing for accounts
of an issuer that is not the configured one, so their sessions end. The configuration is outside the
workspace on purpose: who may edit the workspace must not decide who becomes an admin.

**Machine groups** (`access.py`, stored in `/etc/proxer/machine-groups.json`) limit a user or token to
some machines, with the rights `read`, `run` and `delete`. They come on top of the role and never
apply to admins. There are three gates: `check_request` runs for every API request and refuses what is not on its
list, so **a new route is closed to limited accounts until it is added there** (a route that is added must filter
its answer by `main._machines`); `check_run` is called by `JobRunner.submit` for every
start of a run and needs the rights on all of its machines; `changed_fields` names what a limited account
may not change on a machine (what identifies it or decides which jobs reach it). `pipelines.py` checks the
hosts again when a job runs, because the inventory may have changed since. A file that cannot be read
limits everybody but admins to nothing.

A login sets an HttpOnly, SameSite=Strict cookie holding
`<user>-<account id>-<epoch>-<random hex>.<expiry>.<HMAC-SHA256>` (the owner's:
`admin-0-<random hex>.…`), signed with `/etc/proxer/session.key`; sessions last 12 hours and
survive restarts. The account id is a random value written to `users.json` when the account is
created and never used again, so a session belongs to exactly one account: it ends when the
account is deleted and stays ended when a new account gets the same name. Accounts created
before account ids existed get theirs at the next login; session cookies of further users from
before that update are not accepted, so those users log in once again (the owner's sessions keep
working). Logging out puts the session on a revocation list
(`sessions-revoked.json`) until it would expire. Changing the owner's password rotates the key,
which ends every session; changing another user's password or role, or disabling them, bumps that
user's epoch, which ends only their sessions. Old password hashes (scrypt N=2^14) are re-hashed
with N=2^17 on the next login.

In the UI (`frontend/src/api.ts`, `components/SessionExpired.tsx`) a 401 on any call outside
`/api/auth/` while the app is open means the session ended: the app keeps the page mounted and
shows a login dialog on top. A GET that got the 401 (and every GET started while the dialog is
open) waits for the login and is then sent again, one per URL; any other method fails with
"session expired" and is never repeated automatically, the user presses the button again. A login
as the same user resumes; a login as another user, or leaving the dialog, reloads the app.

API tokens (`pxr_…`, stored as SHA-256) carry a scope and an optional expiry: `read` tokens GET
(plus a few POSTs that change no file of the spec and no machine: `/api/preview`, `/api/plan/preview`,
`/api/images/preview`, `/api/apps/preview`, `/api/image-updates/preview`, `/api/app-sets/check`, `/api/job-defs/preview-hosts`,
`/api/cron/preview`, `/api/secrets/generate`, `/api/hub/refresh`; not the Proxmox import and not the
`GET`s below `/api/integrations/{id}/proxy/`), `write` tokens may
not touch the admin-only routes (see *Rules* above), `admin` tokens may do everything, and
`secrets` tokens reach only the secret store (and `/api/auth/me`, their own requests under `/api/deletions`, and the MCP server). Every response carries a CSP and `X-Frame-Options: DENY` (not `/api/docs`, whose
Swagger UI loads from a CDN). Writes with a foreign `Origin` header are refused
(CSRF), and five failed logins lock that client out for 15 minutes or until the owner's password is set anew. `PROXER_AUTH=off` hands
login to a reverse proxy.

**Deletions that need approval** (`deletions.py`, `deletions_api.py`): a token with `approve_deletes` is stopped in the login
guard, after scope and machine group and before the route, so REST and MCP behave alike. `Judge` says whether the request
deletes and describes it; the answer is 202 and the request is stored with its body encrypted by the key of the secret store.
An approval looks again, compares the fingerprint of what would go, and sends the stored request once in-process under the token's
identity, so its scope and groups of that moment apply. Every writing route is in one table (`DELETES`,
`MAY_DELETE`, `KEEPS`, `ACCOUNTS`) and every action in `RUN_DELETES`, `RUN_MAY_DELETE` or `RUN_KEEPS`; a test checks that none
is missing, and a route in no table is refused. When nobody can say what would be deleted (Proxmox does not answer), the call
fails with 503 and nothing is stored. A restart during an approved request marks it failed; it is never sent again.

## Next milestones

See "Current roadmap" in [engine-plan.md](engine-plan.md): what was done, what is still open and what
was decided against.
