# Proxer user guide

This guide covers day-to-day use of Proxer: installing it, connecting it to Proxmox, building
images, creating and changing VMs, configuring them with modules, handling drift, and keeping
Proxer itself backed up and up to date.

For your very first deployment, the short checklist in [first-deploy.md](first-deploy.md) is
enough. The module format is described in [modules.md](modules.md), and the internals in
[architecture.md](architecture.md).

## Contents

1. [How Proxer works](#1-how-proxer-works)
2. [Installation](#2-installation)
3. [First login](#3-first-login)
4. [Settings and the Proxmox connection](#4-settings-and-the-proxmox-connection)
5. [Images](#5-images)
6. [Machines](#6-machines)
7. [Modules](#7-modules)
8. [Drift: adopt, revert, fix](#8-drift-adopt-revert-fix)
9. [Jobs: pipelines, runs and history](#9-jobs-pipelines-runs-and-history)
10. [Checks and schedules](#10-checks-and-schedules)
11. [The workspace and the Code page](#11-the-workspace-and-the-code-page)
12. [API, tokens and CLI](#12-api-tokens-and-cli)
13. [Backups and restore](#13-backups-and-restore)
14. [Updating Proxer](#14-updating-proxer)
15. [Security notes](#15-security-notes)
16. [Troubleshooting](#16-troubleshooting)
17. [External services: DNS records for your machines](#17-external-services-dns-records-for-your-machines)
18. [External services: Nginx Proxy Manager](#18-external-services-nginx-proxy-manager)
19. [Physical hosts](#19-physical-hosts)
20. [External services: TrueNAS](#20-external-services-truenas)
21. [Backups of the machines](#21-backups-of-the-machines)
22. [Energy: what your servers use and cost](#22-energy-what-your-servers-use-and-cost)
23. [AI mode and chat](#23-ai-mode-and-chat)

---

## 1. How Proxer works

Proxer runs in one unprivileged LXC container on your Proxmox host. It keeps the **desired
state** of your VMs and LXC containers as YAML files in a git repository, the *workspace*. Proxmox holds the
**actual state**. Proxer compares the two, and it changes Proxmox and the guests until they
match.

| Term | Meaning |
|---|---|
| **Spec** | The YAML files in the workspace: `vms/<name>.yaml`, `images/<id>.yaml`, `modules/<id>/`, `jobs/<id>.yaml`, `baseline.yaml`, `proxer.yaml`. Every save in the UI is a git commit. |
| **Plan** | A read-only comparison of the spec with Proxmox. It lists changes such as `create`, `update`, `resize`, `start`, `stop`, `replace`, `destroy` and `unmanaged`. |
| **Roll out** | Brings the spec onto Proxmox and into the machines. The button on the Rollout page does both parts; this is the one you use most. The engine, the CLI and the YAML of a job call it `deploy`. |
| **Infrastructure only** (`apply`) | The first part: carries out the plan on Proxmox. It clones templates and sets CPU, memory, disk, network, cloud-init and power state. |
| **Software only** (`configure`) | The second part: runs the machine's modules over SSH inside the guest. They install packages, write files and start services. |
| **Check** | Runs the modules in check mode. It reports what would change and changes nothing. |
| **Drift** | Differences between the spec and reality, for example when someone changed a VM by hand in Proxmox. |
| **Run** | One execution of an action (plan, apply, deploy, configure, check, drift, image build, power, updates, upgrade) or of a job definition, with a live log. Runs that [cannot get in each other's way](#several-runs-at-once) go at the same time. |
| **Job** | A job definition: a saved pipeline in `jobs/<id>.yaml` that you run by hand, on a schedule or from a webhook. |

The full list of terms is in the [glossary](#glossary) below.

Proxer only touches VMs that carry the Proxmox tag `proxer`, and containers that carry `proxer` **and**
`proxer-ct` (Proxer's own container has only the first one, so Proxer never touches itself). It never
changes or destroys a machine without them. In this guide "VM" also covers containers unless a
text tells them apart; what is different is in [Containers (LXC)](#containers-lxc). To stop managing a VM without deleting it, remove the tag in Proxmox.

There is no state file. Proxer finds each VM by the VM ID that it writes back into
`vms/<name>.yaml` after creating the VM.

### Glossary

The UI, the API and this guide use these words in one meaning each.

| Word | Meaning |
|---|---|
| **Job** (job definition) | A saved pipeline, `jobs/<id>.yaml`: stages of steps, with triggers. Listed under Activity > Jobs, in the card **Job definitions**. API: `/api/job-defs`. |
| **Run** | One execution with a log and a status (`queued`, `running`, `succeeded`, `failed`, `cancelled`). Runs that cannot get in each other's way go at the same time; any other waits for its turn (**waiting**). Either a run of a job definition or an **ad-hoc run** of a single action started from a page, the CLI or the API. API: `/api/jobs` (the API calls a run a "job" for historical reasons). |
| **Plan** | What an apply would change on Proxmox, computed without changing anything. Shown as stage 2 of the Rollout page; also `proxer plan` and `GET /api/plan`. There is no separate Plan button. |
| **Roll out** | The word of the web UI for bringing the spec onto Proxmox and into the machines. The button **Roll out** does everything; **More options** limits it to **Infrastructure only** or **Software only**. Runs carry these words in their titles ("Roll out web01 (software only)"), and so do the steps of a job in the job editor. The CLI, the API and the YAML of a job keep the names of the engine: `deploy`, `apply`, `configure` (the next three rows). |
| **Apply** (`apply`) | Carry out the plan on Proxmox; nothing runs inside the machines. In the web UI: **Infrastructure only**. |
| **Configure** (`configure`) | Run the modules inside the guests (check each step, fix what differs); nothing changes on Proxmox. In the web UI: **Software only**; on a machine or host the button is **Roll out software**. |
| **Deploy** (`deploy`) | Apply, then configure. In the web UI: the button **Roll out**. |
| **State** | What is to be done about a machine or an app, in one word: Ready, Incomplete, Changes open and so on ([States](#states-of-machines-and-apps)). |
| **Rollout** | Getting a change from the spec onto Proxmox and into the guests; the **Rollout page** shows it stage by stage and starts it. **Review and roll out** in the [bar with open changes](#changes-not-rolled-out) opens that page; opening it changes nothing. |
| **Check** | A configure in check mode: logs in and reports what the modules would change, changes nothing. Rollout page: **Check without changing** with "Software on the machines"; on a machine or host the button is **Check software**. Not the same as the *update check* (Updates page) or the *readiness checks* (Settings, `proxer doctor`). |
| **Drift** | A difference between the spec and reality, on Proxmox (infrastructure) or in a guest. |
| **Drift check** | The read-only run that finds drift: a plan plus a check on the guests that opted in. "Check drift" starts one, and so does **Check without changing** with "Proxmox and software" on the Rollout page; stage 4 "Verify" of the Rollout page shows the last one. |
| **Revert** | Resolve infrastructure drift by putting the spec's value back on Proxmox (an apply; you review it on the Rollout page first). |
| **Adopt** | Resolve infrastructure drift the other way: write Proxmox's value into the spec (a commit). |
| **Fix** | Resolve guest drift: a configure run on that machine. |
| **App** | A finished application on a machine, made of modules, `apps/<id>.yaml`. What it is made from comes from the hub or is your own, `sets/<id>/<version>/` ([app-sets.md](app-sets.md)). |
| **Connection** | One external application Proxer manages over its API (a DNS server, Nginx Proxy Manager, TrueNAS, Proxmox Backup Server) or reads from (Home Assistant), `integrations/<id>.yaml`. Listed under External services; its records or proxy hosts are under Network, NAS shares and backups under Storage and backups. |
| **Take over** | Make a DNS record, a proxy host or a dataset or share on a NAS that exists already, and that Proxer did not create, one of Proxer's, so an apply may change it. |
| **Proxy host** | One entry of Nginx Proxy Manager: a set of domain names forwarded to a target. Proxer identifies it by its domain names. |

---

## 2. Installation

### Requirements

- Proxmox VE **8.4 or newer**, or 9. Image builds need the `import` content type, which arrived in
  8.4. On 8.0 to 8.3 you can only clone existing templates.
- A current 8.4: install the updates of the host first. 8.4.0 as it is on the installation medium does not know the
  Debian 13 of Proxer's container, and the installer says so. Tested with 8.4.21 and 9.3.
- `default_node` in Settings selects the node, by default the one Proxer runs on. In a cluster see
  [Proxmox cluster](#proxmox-cluster).
- Internet access from the host and from the container: Debian and Ubuntu mirrors, cloud images,
  and nodejs.org for the one-time UI build.
- Guests: Ubuntu or Debian (apt and systemd).

### Proxmox cluster

Proxer runs in a cluster, tested with two nodes on Proxmox VE 9.3. Install it on one node. Everything on that
node works as on a single host. For a machine on another node, set **Node** on its page, and mind this:

- **VMs need shared storage.** Image templates are on the default node, and Proxmox clones a template to another
  node only from a storage both nodes have (NFS, Ceph). Choose it as the default storage and build the image again.
- **Allow the storage.** The installer gives Proxer access only to the storages it knows. For one you added later,
  on the host: `pveum acl modify /storage/<storage> --users proxer@pve --roles Proxer`, and the same with
  `--tokens 'proxer@pve!proxer'` in place of `--users proxer@pve`.
- **Containers need the template on that node.** Proxer's own storage exists on its node only. Load the template
  once: `pveam download <storage> <file>`, on a storage Proxer may read. The error message names the file.
- **Proxer does not move machines.** Move them in Proxmox, by hand or through high availability. Proxer finds the
  machine on its new node and keeps configuring it. The plan shows the node as different: press **Adopt** under
  **Rollout > Drift**. Rolling it out instead would build the machine again, which needs the **Allow replacing** tick.

### Run the installer

Run this as root on the Proxmox host:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Bernotese/proxer/main/install/proxer.sh)"
```

The repository is public, so this needs no credentials. You can also clone it and run the installer
from the checkout; it then takes the repository from the checkout
([first-deploy.md](first-deploy.md#1-install-proxer-on-the-proxmox-host) has the variants):

```bash
apt install -y git
git clone https://github.com/Bernotese/proxer.git /root/proxer
bash /root/proxer/install/proxer.sh
```

A private fork needs an access token that can read it: clone with
`https://x-access-token:<TOKEN>@github.com/<owner>/<repo>.git`, or enter the token in the form
(line "Access token") or as `PROXER_REPO_TOKEN`.

The installer shows **one settings form** in the terminal: every setting with its value. Select a
line and press Enter to change it (the cursor then moves on to the next line), and choose
**Install** at the bottom when everything is right; with the defaults that is one press of Enter.
Nothing on the host changes before that. A problem (an ID in use, a static address without a
gateway, a repository that cannot be read with the token) is shown in the form instead of ending
the run. Every setting can also be given as an environment variable, which then is the value the
form starts with:

| Setting in the form | Default | Environment variable |
|---|---|---|
| Container ID | next free ID | `PROXER_CTID` |
| Hostname | `proxer` | `PROXER_HOSTNAME` |
| CPU cores / Memory (MiB) / Disk (GiB) | 2 / 3072 / 8 | `PROXER_CORES`, `PROXER_RAM` (at least 1024), `PROXER_DISK` (at least 4) |
| Disk storage | first storage with `rootdir` | `PROXER_STORAGE` |
| Template storage (the Debian LXC template) | first storage with `vztmpl` | `PROXER_TEMPLATE_STORAGE` |
| Bridge / VLAN tag | `vmbr0` / none | `PROXER_BRIDGE`, `PROXER_VLAN` |
| IPv4 address / Gateway | `dhcp` | `PROXER_IP` (CIDR, e.g. `192.168.1.20/24`) and `PROXER_GW` |
| HTTPS port (the web UI) | `8443` | `PROXER_HTTPS_PORT` (`443` works too, see below) |
| HTTP port (redirects to HTTPS) | `8080` | `PROXER_PORT` (`80` works too) |
| VM pool (Proxmox pool for Proxer's VMs) | `proxer` | `PROXER_POOL` |
| VM storage (default for new VMs) | first storage with `images` | `PROXER_VM_STORAGE` |
| API token (create the Proxmox user and token) | yes | `PROXER_TOKEN=yes\|no` |
| Version | latest release (the form lists the releases) | `PROXER_VERSION` (`latest` or `X.Y.Z`) |
| Repository | the origin of the checkout, else the main repository | `PROXER_REPO` |
| Access token (private repository) | the one the checkout was cloned with | `PROXER_REPO_TOKEN` |
| Backups | encrypted | `PROXER_BACKUP_ENCRYPT=yes\|no` |
| Restore tests | the bridge `vmbrtest`, which leads nowhere, and a card on it for the container | `PROXER_RESTORE_NET=yes\|no` |
| Other machines (Proxer may read all VMs and containers) | yes | `PROXER_READ_ALL=yes\|no` |

Only as environment variables: `PROXER_TLS=no` (plain HTTP on `PROXER_PORT`), `PROXER_STORAGE_ID`
and `PROXER_STORAGE_PATH` (the shared storage, default `proxer` at `/var/lib/proxer-storage`),
`PROXER_VERIFY` (the check of a release against its signed manifest, `auto`, `require` or `no`;
[reference](reference.md#verified-installation)) and `PROXER_REF` (development: a branch instead
of a release).

The ports can be the standard ones (HTTPS `443`, HTTP `80`). The service still runs as its own user
`proxer`, not as root: for a port below 1024 its systemd unit gets the one capability to bind it
(`CAP_NET_BIND_SERVICE`) and no other. If the service does not come up at the end of an install,
the installer prints the state of `proxer.service` and its last 50 log lines.

The access token is stored in the container's git remote (`/opt/proxer/src`, root only), so that
updates can fetch new releases. The form, the summary and the installer's output never show it.

For an unattended install, use `-y` together with the variables, for example:

```bash
PROXER_CTID=150 PROXER_IP=192.168.1.20/24 PROXER_GW=192.168.1.1 bash proxer.sh -y
```

`proxer.sh --help` lists every option.

### What the installer creates

On the **host**:

- A directory storage `proxer` at `/var/lib/proxer-storage` with the content types `snippets`,
  `import` and `vztmpl`. Proxmox cannot upload cloud-init snippets through its API, so Proxer writes them
  here. Cloud images and container templates are downloaded into the same storage.
- An unprivileged Debian LXC (`nesting=1`, starts on boot, tag `proxer`). The storage above is
  bind-mounted into it at `/mnt/proxer-storage`.
- A Proxmox user `proxer@pve`, a role `Proxer`, a pool `proxer` and a privilege separated API
  token `proxer@pve!proxer`. If a token with that name already exists, it is replaced, and an
  older Proxer that still uses it stops working.
- The role is granted only on `/pool/proxer`, on every storage that can hold VM disks or container volumes, on the
  Proxer storage, on `/nodes/<node>` and on `/sdn/zones/localnetwork` (the bridges). It holds
  `VM.Allocate`, `VM.Clone`, `VM.Config.*`, `VM.PowerMgmt`, `VM.Audit`, `VM.GuestAgent.Audit`
  (on PVE 8: `VM.Monitor`), `Datastore.AllocateSpace`, `Datastore.Audit`, `SDN.Use`,
  `Sys.Audit` and `Pool.Audit`. There is no `Sys.Modify`, no console and no guest-agent exec:
  Proxer cannot change VMs outside its pool. A VM disk on a storage added later needs the
  role on `/storage/<id>` as well (re-run `proxer.sh --fix-permissions <CTID>`).
- A second role `ProxerRead` that only reads (`VM.Audit`, `Pool.Audit`), granted on `/vms` and `/pool`, so that the page Machines can show
  [what else is on Proxmox](#machines-that-are-not-in-proxer). Say no in the form (`PROXER_READ_ALL=no`) and Proxer
  sees its own pool only.
- The cluster CA, copied to `/etc/proxer/pve-ca.pem`, so the container verifies the Proxmox
  certificate. The token is bound to the host's endpoint (`PROXMOX_VE_ENDPOINT`).

Inside the **container**:

| Path | Content |
|---|---|
| `/opt/proxer/src`, `/opt/proxer/venv` | Source code and Python environment |
| `/etc/proxer/secrets.env` | `PROXMOX_VE_API_TOKEN=…` (mode 600) |
| `/etc/proxer/ssh/id_ed25519` | Proxer's SSH key for the VMs |
| `/etc/proxer/admin.hash`, `session.key`, `api-tokens.json` | Login and API tokens |
| `/etc/proxer/vault.key` | Key of the secret store (created on first start, mode 600) |
| `/etc/proxer/proxer.env` | Service environment (an update rewrites the installer's lines and keeps the ones you added) |
| `/var/lib/proxer/workspace` | The workspace (git repository) |
| `/var/lib/proxer/backups` | Daily backups |
| `/var/lib/proxer/acme` | Certbot's data for [certificates](#certificates): ACME account keys and its own copies (mode 700; not in backups, re-created when missing) |
| `/etc/proxer/backup.pass` | Passphrase the backups are encrypted with (mode 600, never part of a backup) |
| `/etc/proxer/tls/` | Self-signed certificate of the web UI (`proxer.crt`, `proxer.key`) |
| `/etc/proxer/pve-ca.pem` | Proxmox cluster CA the API certificate is verified against |

Services: `proxer.service` (web UI, API, scheduler) and `proxer-backup.timer` (daily backup).

At the end, the installer prints the URL, the admin password, the **backup passphrase** and a
readiness report (`proxer doctor`). Both are shown once: store the backup passphrase somewhere
else right away ([section 13](#13-backups-and-restore)).

The installer installs the latest release. `PROXER_VERSION=X.Y.Z` picks another one
([section 14](#14-updating-proxer)).

---

## 3. First login

Open `https://<container-ip>:8443` (`http://…:8080` redirects there) and sign in as `admin` with
the password from the installer output. The certificate is self-signed, so the browser warns once;
to use your own, open **Settings > Proxer service** ([below](#proxer-service)). The installer shows the password once and does not keep it; set a new one with
`pct exec <CTID> -- proxer passwd`.

**A new workspace** has no modules and no images. The first login of an admin or operator therefore
opens *Set up this workspace*: it offers the **Base setup** (the modules every machine
should have) and one image (the newest Ubuntu is preselected). **Install it and add the image** does both, each as one commit:
the modules also go into the baseline, and the image becomes the default image when none is
set, so a first machine can be created right away. **Not now** closes it for this browser. Everything it offers stays available: the base setup at
the baseline on the Modules page, the images under Images → From the hub. It never shows in a workspace that already has a module or an image. An appliance (a
finished system such as Home Assistant OS) is not offered as the image new machines start from, here or as the
default image in the settings.

Until the first machine exists, the overview keeps the way as a list that is ticked off: **Add an OS image**,
**Create the first machine**, **Roll it out**, with the next step as a link. The page of an image build that
succeeded also leads on to the new machine.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/setup-dark.png">
  <img src="screenshots/setup-light.png" alt="The setup step of a new workspace: the base setup and an image">
</picture>

- **Change the password:** Settings > Your account (8 to 1024 characters; the same limits hold for every account, in the UI, the API and the CLI). Changing it logs out
  every other session. In the container, `proxer passwd` does the same. Use
  `echo "$PW" | proxer passwd --stdin` from a script.
- **Forgot the password:** run `pct exec <CTID> -- proxer passwd` on the host.
- **Lockout:** After 5 wrong passwords from one address, that address is locked for 15 minutes.
  Logins sent at the same time count too: an address gets two password checks at once, all
  addresses together eight; one more is answered with "try again in a moment" (HTTP 429).
  Setting the password of `admin` (`proxer passwd`) or restarting the service (`systemctl restart proxer`)
  lifts the lockout.
- **Session:** A login is valid for 12 hours. "Log out" is at the foot of the side bar (on a phone: under **More**).
  When the session ends while you work (after 12 hours, a password change, a logout in another
  tab), a **Session expired** dialog opens on top of the page instead of the login page: sign in
  again and the page is exactly as you left it, including unsaved input in an editor. What the page
  was loading is loaded again; a save or another action that was refused is not repeated for you:
  press the button again. Signing in as a different user reloads Proxer (the page showed the
  previous user's view), and so does **Leave to the login page**; both discard unsaved input and
  the dialog says so. The lockout applies here too.
- **Login provider:** People can also sign in through an OpenID Connect provider, see
  [Login provider](#login-provider).
- **External login:** If a reverse proxy with its own login (Authelia, Authentik) sits in front,
  you can turn off the built-in login: add the line `PROXER_AUTH=off` to `/etc/proxer/proxer.env`
  in the container (an update keeps it) and restart the service (`systemctl restart proxer`). Only
  do that if the port cannot be reached any other way.

If no password is set yet, the login page tells you to run `proxer passwd` in the container.

### The overview

After the login Proxer opens the **Overview** (`#/`, the first entry of the navigation, the logo,
or the key `D`). Its heading answers "is everything all right?": it names the one thing that is wrong, or says how
many there are. The page changes nothing itself; every part opens the page behind it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/dashboard-dark.png">
  <img src="screenshots/dashboard-light.png" alt="The overview: what needs you, the machines with their services and backups, where there is room, and the day">
</picture>

- **What needs you**, the worst first: Proxmox unreachable or without a token, [deletions that wait for your
  approval](#deletions-that-need-your-approval), machines that are not as specified,
  failed runs of the last 24 hours, hardware whose last connection check failed, services that do not answer, security
  updates, pending reboots, disks that are almost full, certificates that failed or expire, missing or damaged backups, schedules that cannot run,
  drift, and workspace files that do not load. A failed run is gone from here once a later run of the same job on the
  same target has succeeded. Without anything to show the list is not there.
- **Apps:** every [app](#apps-finished-applications): whether it answers, its last 24 hours, its machine and the last
  backup of that machine. Without an app this part is not there.
- **Machines:** VMs, containers and hardware with their state, the answers of their services in the last 24 hours, load,
  last backup and what there is to do. **Now** says how the machine is, **To do** lists everything that waits for you there: a
  rollout, a reboot, updates, drift, a service that is down, a missing backup, a disk that is almost full. Each entry leads to
  the place where it is done. What needs a look comes first. A grey word in place of a value says why there is none: *no checks*
  (none of its modules has a service check), *not checked* (an appliance), *not needed* (the backup server itself is not
  backed up), *unknown* (a storage could not be read). The bar of **CPU** turns amber above 80%, that of **RAM** only for a container:
  Proxmox counts the file cache of a VM as used, so nearly full is normal there. [Optimization](#optimization-does-a-machine-have-the-right-size) knows what a VM really uses.
- **Where there is room:** what the memory of each Proxmox node is used for and how much of it is free, and the
  free space of the storages that hold their disks.
- **Today:** what is still scheduled, and what ran since midnight. The same check with the same result is one line with
  its number.

Each part loads on its own, so the page also works without a Proxmox token or while one source
fails; it then says what is missing. The live state is read every 5 seconds, the runs every 10, most of the
rest every 30, and what is slow to read, such as backups and disk space, every 5 minutes. The
list of all machines is the **Machines** page (`#/machines`).

### The map

**Overview > Map** (`#/map`) shows everything that is deployed and what depends on what. It draws itself from the workspace:
a new app stands there as soon as it is saved, and its state follows without a reload.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/map-dark.png">
  <img src="screenshots/map-light.png" alt="The map: a proxy and a DNS server at the left, the machines with their apps in the middle, a NAS and a backup server at the right, and lines between them">
</picture>

- **In the middle** is a sheet for each Proxmox node and one for hardware. An app stands in the box of its machine, and so does a
  database server. Machines with nothing on them and no problem are folded, with their number.
- **Access** at the left has the proxy and the DNS server, **Storage and backup** at the right the NAS and the backup server.
  *Other services* are only watched.
- **A line** leads from a part to what it needs. It is red and dashed when that does not answer. The lines of DNS and backups, and
  those from a service to the machine it runs on, are dotted. They show for the selected part, or for all with **Show DNS and backup lines**.
- **Select a part** to see all it needs and all that needs it, also through other parts: which apps stop when I switch off
  this machine? A backup is not a need, it has a line of its own. `Escape` ends the selection.
- When an app does not answer and something it needs has a problem, the panel says what to **look at first**.
- **Needs attention** leaves only the machines with a problem on them, and all machines of a node that is offline.

The map asks again every 10 seconds, every 5 while something is being installed. It starts no check: how an app is comes from its
last [service check](#service-checks-does-it-really-answer), and an answer that is too old shows as *not asked lately*, never as fine. A part Proxer
does not know about is not there, such as an app you set up by hand. On a phone the parts stand below each other, with
what they need in words. An account limited to some machines sees those, without the external services. The same
answer is `GET /api/map`.

### The dashboard

**Dashboard** in the side bar (`#/dashboard`) is the start page for your services: a tile for each, with a link and its
state. The [overview](#the-overview) says what needs you in Proxer, the dashboard is for opening what runs on it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/services-dark.png">
  <img src="screenshots/services-light.png" alt="The dashboard in its own tab: a title, a clock, and tiles for the services in groups with their state">
</picture>

The tiles make themselves:

| Tile | Opens | State |
|------|-------|-------|
| An app | Its address | Its last [service check](#service-checks-does-it-really-answer) |
| An external service | Its web page | The last check of the connection |
| An app of a connected [deployz](#deployz-its-apps-on-your-dashboard) | Its address | What deployz says about it |
| A proxy host that belongs to no app | Its first domain | *not watched*: Proxer does not ask it |
| Proxmox | Its web interface | Whether it answers |
| A link of your own | What you entered | none |

What has no web page, such as a watched port, is hidden until you show it. A name with a wildcard gets no tile.
The lamp of a tile says how the service is; what is not fine says so in words, too. Next to the title stands *All services answer*,
or *All 6 watched services answer* when there are tiles nobody asks. **Find a service** filters while you type, `Enter`
opens the first tile that is left.

**Edit** (operators and admins) turns the page into a board you arrange freely:

- Drag anything to where it belongs and pull its corner to resize it. What is in the way makes room. A heading takes along
  what stands under it, and a tile belongs to the group whose heading it stands under. On a touch screen, drag by the handle at the
  top left. With the keyboard: arrow keys move, with `Shift` they resize, `Enter` edits, `Delete` takes it off.
- The menu of a tile changes its name, address, logo and colour, or hides it.
- **Add** has [widgets](#widgets), headings, services that are hidden, and links of your own. To see whether such an address
  answers, add it under [External services](#17-external-services-dns-records-for-your-machines) as *Web address or port* instead: it then has a tile
  with a state.
- **Theme** changes the whole look: *Proxer*, *Aurora* (glass over light), *Blocks* (each service in its own colour), *Rack*
  (front plates with lamps), *Blueprint*, *Terminal* and *E-ink* (black and white, for such a display). The first three follow light and
  dark, the others are always the same. An accent colour of your own goes with all but the last.
- **Close gaps** moves everything up, **Arrange by group** starts over with Proxer's own arrangement, **Undo** takes back one step.

On a narrow screen the same things stand below each other. Only what you change is saved, in `dashboard.yaml` in the workspace, for all accounts.
A new app still shows up by itself, under the heading of its group.

#### Widgets

A widget shows something about Proxer itself. It reads results that are there already and starts no check; how often each is
renewed is on the page [Checks](#checks).

| Widget | Shows |
|--------|-------|
| Needs attention | What the overview would like you to look at |
| Runs | Failed runs of the last day, and the latest ones |
| Drift, Open changes | Differences between workspace and reality; what is saved but not rolled out |
| Updates, Certificates, Backups | Pending updates; days until the next certificate expires; the last backup |
| Service checks, Checks | How many services answer, with the last 24 hours; every check that repeats |
| Machines, Proxmox load, Disk space | What runs; CPU, memory and storage; the fullest disks |
| Energy | The watts your [smart plugs](#22-energy-what-your-servers-use-and-cost) measure now, and the cost of this month (kWh without a price) |
| Clock, Note | The time; a text of your own |

The larger a widget is, the more it shows.

#### Logos

Proxer finds the logo of a service by itself: by its name in the public collection
[Dashboard Icons](https://github.com/homarr-labs/dashboard-icons), else it takes the icon the service gives a browser. For this the
container asks `cdn.jsdelivr.net` and the services themselves, once every 30 days, and keeps the pictures. A name is only asked for when the
collection has it, and your addresses are not sent there. What has no logo keeps the icon of its kind. Pick another logo or an icon
in the menu of the tile, or switch the search off under **Edit**, **Theme**, *Find logos by themselves*.

#### On a screen of its own

- **Open in a new tab** is the kiosk mode (`#/dashboard/kiosk`): the dashboard alone, with a button for full screen and
  one for light or dark. It grows with the screen as long as everything fits.
  It asks again every 15 seconds and says so when Proxer does not answer.
  It needs a login like every page, and that ends after 12 hours.
- **Lasting link** (admins) makes an address that always shows the kiosk, without a login and without an end, for example for a
  screen on the wall. It opens nothing else of Proxer: no other page, nothing that changes something, no hidden tile and no details
  of a failure. Whoever has the address sees the names, addresses and states of your services, and your notes, so treat it like a key.
  Of the widgets about Proxer it has the numbers only: how many runs failed, not which. To keep a tile or a widget from it,
  take away *Show it behind the lasting link* in its dialog.
  The link is shown once, when it is made. There is one at a time: **Make a new link** ends the old one, **Switch off** ends it
  without a new one, and every screen that shows it stops at its next question.

An account limited to some machines sees the apps on them and nothing else, and of the widgets only the clock. The same answer is `GET /api/dashboard`.

### The search

**Search** at the top of the side bar (`Ctrl K`, on a Mac `⌘ K`, or `/`) jumps to a page, to a place inside one
(a card of the settings such as *This Proxer* for the log level, the hub, the baseline, the API tokens), to a
machine, an app, an image, a module, a job, a connection or a secret, and it starts *New machine*, *New job* and the
like. Pages are found by other words too: `subnet` finds *Addresses*, `vault` finds *Secrets*. Several words narrow
the list. When nothing in the workspace matches, **Search the hub for it** opens the hub with the same words.

With the [AI mode](#23-ai-mode-and-chat) on, the search also takes a whole sentence, such as "restart gateway": see
[Ask from the search](#ask-from-the-search).

### What needs what

Many functions rest on another part: an app update makes a backup first, a certificate needs a DNS connection. The page
**Overview > Requirements** (`#/requirements`) lists every function with what it needs, whether that is there, and the way
to set up what is missing.

| Group | Meaning |
|---|---|
| Something is missing | You use the function, but it cannot work until the missing part is there. The overview counts these |
| Could not be checked | Proxmox did not answer |
| Works, with something left to set up | Only optional parts are missing |
| Not set up | Nothing waits for it. Set up what you want to use |
| Ready | Everything is there |

The pages say it too: **Good to know** below the title opens what the functions of that page need and what to know before
you rely on them. When something you use lacks a part that is set up on another page, a line says so without a click.

| Function | Needs | Without it |
|---|---|---|
| [New virtual machines](#create-a-machine) | Proxmox connected, an image that is built or a static template | A rollout stops: there is nothing to create the machine from. |
| [New LXC containers](#containers-lxc) | Proxmox connected, a storage that holds container templates (the installer sets it up) | A new container cannot be created. Existing ones are not affected. |
| [App updates](#apps-finished-applications) | One connected backup server that Proxmox can use | The update stops before it changes anything, unless you take the tick at the backup away. |
| [Addresses for apps](#apps-finished-applications) | Nothing. Optional: a DNS connection for the name, a proxy connection for an address without a port, both for a certificate | The app is reached at the address and port of its machine. |
| [Update and vulnerability checks](#updates-packages-and-containers) | Nothing. Optional: a check on a schedule, a notification channel | Works, with less: see the optional parts. |
| [Newer versions of container images](#take-over-a-newer-image-version) | One connected backup server that Proxmox can use | The update stops before anything changes on the machine, unless you take the tick at the backup away. |
| [DNS records](#17-external-services-dns-records-for-your-machines) | A connection to your DNS server | Proxer sets no records. |
| [Proxy hosts](#18-external-services-nginx-proxy-manager) | A connection to Nginx Proxy Manager. Optional: a DNS connection for the names | Proxer sets up no proxy hosts. |
| [Certificates](#certificates) | A DNS connection that can set TXT records (Cloudflare, Technitium). Optional: the module `ssl`, a notification channel | No certificate can be issued or renewed. |
| [Free addresses](#subnets-and-addresses) | A subnet with a range for Proxer | You type static addresses yourself, or machines use DHCP. |
| [Backups of the machines](#21-backups-of-the-machines) | A backup server that Proxmox can use, a job on a schedule. Optional: a notification channel | Your machines have no backup from Proxer, and app updates stop before they begin. |
| [Restore tests](#restore-test-does-the-backup-really-work) | A storage in Proxmox that holds backups, the isolated test network on Proxmox. Optional: a job on a schedule | No restore test can run. The backups themselves are not affected. |
| [Backups of Proxer itself](#13-backups-and-restore) | Nothing. Optional: a passphrase, a copy on another machine, a notification channel | Works, with less: see the optional parts. |
| [Folders and shares on the NAS](#20-external-services-truenas) | A connection to TrueNAS 25.10 or newer. Optional: the module `nfs` to mount shares | Proxer creates no folders or shares. Machines can still mount shares you made yourself. |
| [Warning before a disk is full](#space-check-warn-before-a-disk-is-full) | A job on a schedule (**Switch on** on the page [Checks](#10-checks-and-schedules)). Optional: a notification channel | Nobody is warned when a disk runs full. |
| [Right size of the machines](#optimization-does-a-machine-have-the-right-size) | The look at the memory of the machines, which is on at first (page [Checks](#10-checks-and-schedules)) | Memory that a VM does not need is not found. |
| [Energy and costs](#22-energy-what-your-servers-use-and-cost) | A connection to Home Assistant, a device with its plug. Optional: the price of a kWh | Nothing is measured. |
| [AI mode and chat](#23-ai-mode-and-chat) | Room for the model in Proxer's container: 3 GB of memory, 2 GB of free disk | There is no chat, and the daily summary has no opening sentences. |
| [Notifications](#notifications) | A channel. Optional: the public URL, for links in the messages | Failures are only visible in Proxer. |
| [Daily summary](#daily-summary) | A channel with the event Daily summary. Optional: the update check and the space check on a schedule | No summary is sent. |
| [Drift checks](#8-drift-adopt-revert-fix) | A check on a schedule (on by default). Optional: a notification channel | Changes made by hand are found only when you start a check yourself. |
| [Service checks](#service-checks-does-it-really-answer) | A check every few minutes (on by default). Optional: software that brings checks, a notification channel | Services are asked only during runs, so a failure in between goes unnoticed. |
| [Watching external services](#external-services-do-they-answer) | A check every few minutes (on by default), a connection. Optional: a notification channel | An external service that is down is noticed when the next run fails. |
| [Mirror of the workspace](#mirror-the-workspace-in-a-private-git-repository) | A private repository that knows Proxer's SSH key | The history of the workspace is only on this machine and in Proxer's own backups. |
| [Documentation in a vault](#keep-the-notes-in-a-vault-on-a-machine) | A machine with the folder of the vault, or a private git repository. Optional: a notification channel | You download the notes as a ZIP and unpack them yourself. |

- **Two backup servers:** a backup in front of an update names no storage. With more than one connected backup server it cannot
  choose and the update stops. Switch off all connections but one. A job can name the storage in its backup step.
- **A connection counts** when it is switched on and did not fail when Proxer [asked it last](#external-services-do-they-answer). Proxer does not ask the other
  application when you open the page.
- An account limited to some machines sees the functions for its machines, without the names of storages and jobs.

Over the API it is `GET /api/needs` (`?fresh=true` asks Proxmox again), for agents the tool `get_needs`. Whether Proxer itself
is ready for the first machine is a different question: [Ready to roll out?](#ready-to-roll-out).

### Documentation for Obsidian

**Overview > Documentation** (`#/documentation`) writes your homelab down as linked notes: an overview with a diagram of
what depends on what, and one page for each machine, app, external service, subnet and job. The page shows every note as
it will be; **Download ZIP** gives you all of them as Markdown files. They are made for [Obsidian](https://obsidian.md),
and any other program that reads Markdown can open them too.

**Open the ZIP in Obsidian**

1. Download the ZIP and unpack it. It holds one folder, `Homelab`.
2. Move `Homelab` to the top of your vault. Without a vault: make an empty folder, move `Homelab` into it, and choose
   **Open folder as vault** in Obsidian.
3. Open `Homelab/Overview`. The links lead to the other pages, and Obsidian draws the diagram.

For a newer version delete the folder `Homelab` in your vault and put the new one in its place. Or let Proxer keep the
pages up to date by itself: [in a folder on a machine](#keep-the-notes-in-a-vault-on-a-machine) or [in a git
repository](#keep-the-notes-in-a-git-repository).

**Your own notes** belong outside of `Homelab`, because Proxer writes the pages in it. Each page links to a note of yours,
such as `Homelab notes/Machines/git`. Proxer never writes it: Obsidian creates it when you click the link, and it stays
connected to the page.

What to know:

- The pages come from what is **saved** in Proxer. A machine or app that is not rolled out yet says so on its page. Whether something
  runs, answers or has updates is not in them, and neither is the time they were made: without a change in Proxer you
  get the same files again. Only a new address from DHCP can change which machine a DNS record or proxy host leads to.
- An address from DHCP is not written down, only that it comes from DHCP.
- **Left out on purpose:** secrets, the inputs of modules, the answers given to an app, commands and URLs of job steps,
  and webhook addresses.
- **A page is held back** when a text on it, such as a description, holds a value of the [secret
  store](#secrets-the-secret-store). It is then missing in the ZIP as well. The page lists it with the name of the secret; take the
  value out of the text. A password Proxer does not know cannot be found this way, so read the pages before you share them.
- In Proxer the diagram is shown as its source text.
- Accounts and tokens limited to [machine groups](#machine-groups) cannot open the documentation: it is about everything.

Over the API it is `GET /api/documentation` (`?text=true` for the texts, `?page=` for one page) and
`GET /api/documentation/zip`, for agents the tool `get_documentation`.

#### Keep the notes in a vault on a machine

Proxer can write the pages into a folder on one of your machines, a VM, a container or a physical host, and keep them up to date after
every change. Something else brings the folder to your own devices: Syncthing, a share of your NAS or Obsidian Sync, see below.

1. Make the folder of the vault on the machine, owned by the account that works with it, for example
   `sudo install -d -o sam -g sam /srv/notes/vault`. Proxer does not create it.
2. **Overview > Documentation > Choose a vault > Folder on a machine**: pick the machine and enter the full path. **Test** looks at the folder and writes
   nothing. **Switch on** tests it as well and then writes the pages. Only an admin can do this.

The machine needs `python3`; most images of Debian and Ubuntu have it.

**When it writes.** A few seconds after a saved change, a changed secret or the end of a run, several changes together. Without a difference the machine is not
asked at all. **Write now** compares every page. While a run works on the machine Proxer waits. When the machine cannot be
reached it tries again after 1, 5 and 15 minutes and then every hour, sooner after a change or a run, and tells the
[channels](#notifications) with the event *Documentation not written* once.

**What it leaves alone**

- Proxer writes only in `Homelab`, as the owner of the vault folder and with the rights that folder has. It follows no links. A folder of
  `root` is used only when no other account can change it or a folder above it.
- **A page you changed** stays as it is, and so does a file that was there before. The page Documentation lists it: **Use Proxer's version**
  writes Proxer's page and moves yours to `Homelab/Archive`. **Keep mine** leaves it alone until you take that back.
- **A page you deleted** stays away and is listed too: **Use Proxer's version** brings it back, **Leave it out** settles it.
- **A machine or app you removed from Proxer:** its page moves to `Homelab/Archive`, unless you changed it. Proxer deletes nothing there, and never
  touches a page in the archive again. While a file of the workspace does not load, nothing is moved.
- **A page that is held back** because of a secret is not written. If an older version lies in the vault, it stays there and may hold the
  value: Proxer says so, delete it yourself. Programs like Syncthing and Obsidian may keep further versions.
- **The folder is missing, or none of the pages is there any more:** Proxer writes nothing, because probably a share is not mounted. If you did
  empty the folder on purpose, **Write all pages again** starts over.
- Another machine or another path starts afresh there. The old folder stays as it is.

**With Syncthing.** Add the module `syncthing` from the hub to the machine:

1. *Account* is the owner of the vault (`sam`), *Folders* the vault itself (`/srv/notes/vault`). The module can also make the folder. Run Configure
   before you switch the notes on.
2. Install [Syncthing](https://syncthing.net/downloads) on your device, copy its device ID (*Actions > Show ID*) and enter it under *Devices*, as
   `phone=ABCDEFG-…`. Run Configure again.
3. Add the machine on your device. Its ID is in the output of the step *Folders, devices and settings*. The device then offers the folder:
   accept it, and open it as a vault in Obsidian.

The page of Syncthing itself answers only on the machine; the notes of the module say how to reach it. The files Proxer writes for a
moment begin with `.syncthing.`, which Syncthing never syncs. A Syncthing you installed yourself works as well, as long as it runs as the
account that owns the vault.

**On a share of the NAS.** Mount the share on a machine, for example with the module `nfs`, and give Proxer the folder of the vault below the mount point. Use a
folder inside the share and not the mount point itself: when the share is not mounted, that folder is missing and Proxer stops. On an NFS
share the owner of the folder on the NAS has to be allowed to write from this machine. Your devices open the
same folder over SMB or NFS.

**With Obsidian Sync.** [Obsidian Headless](https://obsidian.md/help/headless) is a command line program of Obsidian (open beta) that keeps a folder in
step with Obsidian Sync, without the app. It needs a subscription to Obsidian Sync and Node.js 22 or later. Proxer does not set it up. As the owner of the folder:

```bash
npm install -g obsidian-headless
ob login
cd /srv/notes/vault
ob sync-list-remote                 # the names of your vaults
ob sync-setup --vault "My Vault"
ob sync                             # once; `ob sync --continuous` keeps running
```

Make a backup of the vault first, and do not use the Sync of the desktop app on the same machine. To keep it running, start
`ob sync --continuous` from a systemd service of that account.

#### Keep the notes in a git repository

Without a machine for the vault: Proxer commits the pages to a private git repository, and your devices get them with git, for example
with the Obsidian plugin [Git](https://github.com/Vinzent03/obsidian-git). It is one or the other, a folder on a machine or a repository.

1. Make a private repository, on GitHub, GitLab, Forgejo or any server with SSH. It can be empty, or be the vault you already keep in git.
   Do not take the [mirror of the workspace](#mirror-the-workspace-in-a-private-git-repository): Proxer refuses it.
2. **Overview > Documentation > Choose a vault > Git repository** shows a public key. Add it to the repository as a deploy key **with
   write access**. It is a key of its own and not the one of the mirror.
3. Enter the SSH address, such as `git@github.com:sam/vault.git`, and the branch. When the vault is a folder inside the repository, enter
   that too. **Test** fetches the repository and tries whether the key may push, without changing anything. **Switch on** then writes the pages.
4. On your devices clone the repository and open it as a vault in Obsidian. Pull before you write, or let the plugin do it.

What is said [above](#keep-the-notes-in-a-vault-on-a-machine) about pages you changed, deleted or keep holds here as well. Also:

- Every update is one commit by `Proxer` that changes only files in `Homelab`. The rest of the repository stays as it is.
- Proxer never overwrites commits. When you pushed in between, it starts again from yours.
- A branch that does not exist is created only in an empty repository.
- **Git keeps old versions.** When a page held a secret once, deleting the page is not enough: change the secret.
- The first contact stores the host key of the git server. Compare the fingerprint shown in the dialog with the one the server publishes.
- Proxer keeps a copy of the newest commit in `/var/lib/proxer/documentation-git`, so it needs about as much space there as the vault.

Over the API: `GET` and `PUT /api/documentation/folder`, `POST` to `.../test`, `.../write`, `.../choice` and `.../key`, and `DELETE .../host-keys`. The setting is `documentation` in `proxer.yaml`.

### Users and roles

The installer creates the owner account `admin`. Under **Settings > Users** an admin adds further
logins (or in the container: `proxer user add NAME --role operator`, `proxer user list`,
`proxer user remove NAME`, `proxer passwd --user NAME`). Each user has one role:

| Role | May do |
|---|---|
| admin | Everything: users, API tokens, settings, every secret environment |
| operator | Change machines, images, modules and jobs and run them; secrets only where an environment grants it |
| viewer | Look at everything and read run logs; secrets only where an environment grants it |

The UI follows the role: a viewer sees every page without its write actions (no save, run, power
or delete buttons; forms are read-only and say "Read-only: your role is viewer"), and only
admins can change Settings. The API enforces the same rules whatever the UI shows; a refused
call answers 403 "Your role (viewer) may not do this."

The login page asks for user name and password (`admin` is filled in). A new role, a new password
or disabling a user logs that user out at once. Everyone changes their own password under
Settings > Your account (a click on your name in the side bar opens it). The owner `admin` cannot be deleted or demoted.

### Login provider

Optional. With an OpenID Connect provider (Authelia, Authentik, Keycloak, ...) people sign in with the
account they have there, and its groups decide their role in Proxer. Without it, nothing changes.

1. At the provider, create a client for Proxer: authorization code flow, PKCE with S256, and the redirect URI
   `https://<address of Proxer>/api/auth/oidc/callback`. Let it send the groups of the user.
2. In Proxer, open **Settings > Users > Login provider > Set up**. Enter the address of Proxer, the issuer, the
   client ID and secret, and the groups for each role. **Test** reads the provider's configuration.
3. Save. The login page now has a button for the provider.

How accounts and sessions behave:

- **Identity.** The first login creates an account. From then on it is found by the provider and the user's ID there
  (issuer and subject). A new e-mail address or user name at the provider changes nothing, and a login never takes
  over an account made in Proxer: if the name is taken, the new account gets a number (`olga_2`).
- **Role.** It is set at every login from the groups; the highest one counts. Without a mapped group nobody gets in.
  You cannot change the role or set a password for such a user in Proxer.
- **Taking access away.** A group removed at the provider counts at the next login, at the latest when the
  session runs out (**Session length**, 1 to 12 hours). To end access at once, disable the user in Proxer.
- **Logout** ends the session in Proxer, not the one at the provider.
- **The owner `admin`** and the other local accounts keep their passwords. If the provider is down or set up
  wrongly, log in as `admin`; if you lost that password, run `proxer passwd` in the container.
- Turning the provider off, removing it or entering another issuer signs its users out.
- API tokens do not depend on the provider: revoke them yourself when somebody leaves.

New accounts reach every machine within their role until you put them into a [machine group](#machine-groups).

### Machine groups

A role says what somebody may do, a **machine group** says on which machines. Without groups every
account and every API token reaches every machine, as before. Under **Settings > Users > Machine
groups** an admin puts machines into a group and gives accounts or tokens rights on it:

| Right | Allows, on the machines of the group |
|---|---|
| read | See the machine, its status, updates, findings and runs |
| run | Change its spec and start runs on it; includes read |
| delete | Take it out of the spec, destroy or replace the VM; includes read |

- Whoever is named in a group is **limited** from then on: they see and change only the machines of
  their groups, in the UI, over the API and through the MCP server. Removing them from a group, or
  deleting the group, takes these machines away and gives no others. To lift the limit, use
  **every machine…** next to the account.
- A right never adds to the role: a viewer with `run` still starts nothing. Admins are never limited.
- A run is checked as a whole before it starts. When one of its machines is outside the groups,
  nothing runs.
- These stay with accounts that reach every machine: adding machines; a machine's name, VM ID, node,
  network, login and tags; modules, the baseline, images, job definitions, integrations, schedules,
  the history and the files of the workspace. A limited account may run an existing job when all the
  machines it works on are theirs.
- To remove a VM completely, a limited account destroys it first and then removes it from the spec.
- Schedules run as they were set up, whatever the limits of the people who can see them.
- A deleted account, token or machine leaves its groups, so a new one with the same name starts without
  its rights.

---

## 4. Settings and the Proxmox connection

**Settings** saves to `proxer.yaml`. **Save & commit** writes the file and creates a git commit. A save sends only what
you changed on the page, on top of what is stored by then.

The settings area has these pages:

| Page | What is there |
|---|---|
| Settings | The readiness checks, the Proxmox connection, defaults of new machines, the [AI mode](#23-ai-mode-and-chat), the runs, Proxer's own address and log level, the git remote, the hub, the Proxmox resources with the static templates, whose logos are shown. `#/settings/runs` opens a section directly |
| Proxer service (admins) | How the service in the container runs, the certificate of the web UI, and the button to restart Proxer: [below](#proxer-service) |
| Notifications | The channels, and the automatic check for updates and vulnerabilities with its alerts |
| Users (admins) | Accounts, API tokens, the login provider, machine groups |
| Your account | Your own password. An account limited to some machines finds only this page here |
| Proxer update | A newer release, what changes with it, and the update ([section 14](#14-updating-proxer)) |
| System log (admins) | What Proxer itself did |

### Proxer service

**Settings** is about what Proxer does with your machines. It is in `proxer.yaml`, in git. **Proxer service** is about the
service in this container: `/etc/proxer/proxer.env` and the web UI's certificate. That is not in git and not part of
the workspace. Only admins see the page, and no API token can use it.

| What you can change | Meaning |
|---|---|
| Trusted reverse proxies | The addresses or networks of the reverse proxies in front of Proxer (`PROXER_FORWARDED_ALLOW_IPS`). Only they may say who is calling. `*` and networks that hold every address are refused. While you use Proxer through such a proxy, the entry cannot be emptied |
| Log format | Text, or one JSON object per line (`PROXER_LOG_FORMAT`). How much is logged is the *Log level* under Settings > This Proxer |
| Author of Proxer's own commits | Name and e-mail of workspace commits that no account made (`PROXER_GIT_NAME`, `PROXER_GIT_EMAIL`). Counts at once |
| Certificate of the web UI | **Replace…** takes a certificate (PEM, with its intermediate certificates) and its private key |

A saved value that is not in use yet says so, with the value that is. To go back to a default, type the default. The
values survive an update of Proxer. Below, the page shows what is only set elsewhere, and how: version, ports, HTTPS,
paths, the login switch `PROXER_AUTH`, and which secrets are set (never what they are).

**The certificate.** Proxer checks it before it saves anything: the key belongs to it and has no password, it is valid now,
made for a web server and names an address. RSA keys from 2048 bits and the curves P-256 and P-384 work in browsers. Then
it shows the names, the expiry and what to think about, for example when it is not valid for the address you are using.
The certificate before it is kept beside it (`proxer.crt.previous`). When Proxer finds at a start that certificate and key
cannot be used, or one of them is gone, it takes that one again, keeps the bad files as `*.refused` and says so in the log. Proxer does not renew
this certificate. Browsers remember that an address had a trusted certificate: after that, they accept no untrusted one
for the same name (HSTS). Open Proxer by its IP address then.

**Restart Proxer.** The service stops in an orderly way and systemd starts it again. The page waits and says when Proxer is
back, after about five seconds. Logins stay valid. The button is refused while runs are going or waiting, while an [update](#update-in-the-web-ui) goes on, and where nothing would start
Proxer again (a development server, a changed systemd unit); the page says why.

### Proxmox connection

| Field | Meaning |
|---|---|
| API endpoint | `https://<host>:8006/`. The installer fills in the host's IP. |
| Skip certificate verification | `proxmox_insecure`, off by default. Only used while no CA is pinned; shown in red when on. See [Security notes](#15-security-notes). |

**Test connection** uses the *saved* settings and shows the Proxmox version. While the address or the
certificate switch differs from what is saved, the button waits: save first, then test.

**The token is bound to its endpoint.** `secrets.env` also holds `PROXMOX_VE_ENDPOINT`, and
Proxer sends the token to no other address, whatever `proxer.yaml` says. The endpoint field is
read-only in the UI once it is bound. Older installs are bound to their current endpoint on the
first start after the update. To move to another Proxmox, run `proxer trust --endpoint URL` in the
container.

**The certificate is verified.** The installer copies the cluster CA (`/etc/pve/pve-root-ca.pem`)
to `/etc/proxer/pve-ca.pem`. On an existing install run `proxer trust` in the container: it shows
the SHA-256 fingerprint of the certificate Proxmox presents (compare it with Datacenter > node >
System > Certificates), pins it, and then fetches the cluster CA over the verified connection.
Without a CA Proxer uses the system CAs, which is right for a certificate from Let's Encrypt.

The API token itself is never stored in the workspace. It lives in `/etc/proxer/secrets.env` in
the container:

```
PROXMOX_VE_API_TOKEN=proxer@pve!proxer=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
```

If you skipped the token during installation, create one in Proxmox (Datacenter > Permissions >
API Tokens, user `proxer@pve`, privilege separated, and grant it the role `Proxer` on the paths
listed above). Then put it into that file, owned by `proxer` with
mode 600. No restart is needed, because Proxer reads the file on every call. As long as the token is
missing, the connection status in the side bar shows a warning.

### Defaults for new machines

Node, storage and bridge are lists of what Proxmox has. A saved value that Proxmox does not know stays in
the list, marked *not on Proxmox*; while Proxmox does not answer they are text fields.

| Field | Used for |
|---|---|
| Node | The node for new VMs (`default_node`) |
| Storage | The disk storage for new VMs (`default_storage`, e.g. `local-lvm`) |
| Bridge | The network bridge for new VMs (`default_bridge`, e.g. `vmbr0`) |
| Default image | The image a new machine starts with in the editor, and the image of a `vms/*.yaml` file or an API request that names none (`default_image`). One of your images or static templates; "none" leaves the choice to each machine. |
| Default disk layout | What a new machine starts with (`default_layout`): the size of its boot disk (`root_gb`) and its data disks with partitions, file systems and mount points. See [Disks and partitions](#disks-and-partitions). |
| Default SSH public keys | One per line. Used for machines that have no keys of their own. |

Changing the default image never changes an existing machine: every spec Proxer writes names its
image. (Up to 0.7 a file without `image` meant `ubuntu-24.04`; on the first start of 0.8 Proxer
writes that image into such files, in one commit, so they keep it.) A file without `image` that
you add later follows the setting; if no default image is set, it does not load and the Machines
page says why.

Proxer's own public key, shown on the Settings page, is **always** added to every VM, so that
Proxer can configure the guest. Add your own key here too, so that you can log in with
`ssh proxer@<vm-ip>`.

### Runs

| Field | Default | Meaning |
|---|---|---|
| Machines checked at once | 4 | On how many machines a run that only reads works at the same time (`parallel_machines`, 1 to 16), see [Runs](#several-machines-at-once); `1`: one after the other |
| Runs at the same time | 2 | How many runs go at once when they cannot get in each other's way (`parallel_runs`, 1 to 8), see [Runs](#several-runs-at-once); `1`: one run at a time |
| Runs kept | 200 | How many runs are kept with their log (`keep_runs`, 20 to 2000) |
| Days the output of steps is kept | 30 | See [the page of a run](#the-page-of-a-run) (`keep_output_days`, 0 to 365) |
| Backup before a VM is replaced | Show the last backup and warn | What Proxer does about backups before it replaces a VM (`replace_backup`: `warn`, `block`, `off`), see [the last backup before a replace](#the-last-backup-before-a-replace) |
| Current means at most (hours) | 24 | How old the newest backup may be to count (`replace_backup_max_age_hours`) |

### This Proxer

| Field | Default | Meaning |
|---|---|---|
| Public URL | empty | How people reach Proxer (e.g. `https://proxer.lab:8443`); links in notifications |
| ACME account e-mail | empty | Contact for the Let's Encrypt accounts of certificates that name none (`acme_email`) |
| Log level | default (info) | How much Proxer writes to its own log: `debug`, `info`, `warning` or `error`. Applies when you save. See [Troubleshooting](#16-troubleshooting) |

Port, certificate and restart of the service itself are on [Settings > Proxer service](#proxer-service).

### Proxmox resources

Folded, because the installer sets these and they rarely change.

| Field | Default | Meaning |
|---|---|---|
| Proxer storage | `proxer` | Directory storage with `snippets` and `import` |
| Mounted in the container at | `/mnt/proxer-storage` | Where that storage is mounted inside the LXC |
| Proxmox pool | `proxer` (set by the installer) | The pool new VMs and templates are put in (`proxmox_pool`); Proxer's role is granted on it |
| Template VM IDs from / to | 9000–9999 | Range for image build VMs and templates |
| Static templates | none | Existing cloud-init templates on Proxmox that machines can be cloned from |

### Hub

| Field | Default | Meaning |
|---|---|---|
| Indexes | the official hub | Where modules, apps and images are installed from (`hub.sources`): one address of an `index.json` per line, searched in this order. Empty = no hub |
| Fetched again every (hours) | 24 | How often Proxer reads the indexes again (`hub.refresh_hours`). 0 = only when somebody presses **Refresh** on the hub page |

### Saving

The page is long, so while something is unsaved a bar stays at the lower edge: **Save & commit**, **Discard**
(reads the saved settings again) and, when a save is refused, the reason.

### Git remote

*Settings › Git remote* mirrors the workspace in a private git repository: add Proxer's public key
there as a deploy key with write access, enter the SSH address, save. From then on every commit is
pushed in the background. The details are in
[Mirror the workspace in a private git repository](#mirror-the-workspace-in-a-private-git-repository).

### Notifications

*Settings › Notifications* (admins change it) holds the channels Proxer reports problems and news to by itself.
Nothing is sent until you add one. **+ Discord**, **+ Telegram**, **+ ntfy**, **+ E-mail** or **+ Webhook** adds a
channel, **Send test** tries it with the values on the page, **Save & commit** switches it on.

For Discord: copy the webhook URL (channel settings → Integrations → Webhooks → *New webhook*), press
**+ Discord**, paste it, **Store and use**, **Send test**, **Save & commit**.

For Telegram: write to [@BotFather](https://t.me/BotFather), send `/newbot` and copy the token it answers with. Open the
new bot and press *Start*, or add it to a group and write something there: a bot cannot write to you first. Then press **+ Telegram**,
paste the token, **Store and use**, **Find the chat**, pick yours, **Send test**, **Save & commit**.

| Channel | What it needs |
|---|---|
| Discord | A webhook URL, pasted here or picked from the secret store (kind *URL*), optionally a mention. Only Discord's own addresses are accepted |
| Telegram | The token of a bot, pasted here or picked from the secret store (kind *Token*), and the ID of the chat. *Find the chat* lists who wrote to the bot in the last 24 hours; it does not work while another program receives the messages of the same bot |
| ntfy | The server (`https://ntfy.sh` or your own, also on a private address), a topic and, if the server has access control, the name of a secret with an access token. On a public server the topic is the only protection: tick **Keep the topic in the secret store** |
| E-mail | Mail server, security (STARTTLS, TLS or none), sender and recipients; for a login the user name and the name of the secret with the password. Without encryption there is no login |
| Webhook | Any address that takes a JSON POST: n8n, Home Assistant, your own script. Optionally the name of a secret with a token and the header it is sent in. The format is in the [reference](reference.md#notification-webhook) |

Credentials are always entries of the [secret store](#secrets-the-secret-store); the settings hold
only their names. For a self-signed certificate paste its CA under **TLS certificate**.

| Event | When |
|---|---|
| Any run failed | Every failed run: started by hand, by a schedule, over the API, as a job, or cut short by a restart of Proxer. Cancelled runs are not reported. A drift or update check that keeps failing on its schedule is reported once, until it worked again |
| Image build failed, Certificate renewal failed, Backup failed | The same for this kind of work only, also when a job lets the step fail and goes on. *Backup failed* covers Proxer's own nightly backup too |
| Restore test failed | A [restore test](#restore-test-does-the-backup-really-work) found something wrong, or could not be carried out |
| Schedule missed | A scheduled job waited more than 30 minutes for another run (only with one run at a time or a full queue), or could not start. The same schedule is reported at most every 12 hours; a drift check that had to wait is not reported |
| Git mirror failed | The first background push to the [git remote](#git-remote) that fails, until one works again |
| 1Password not in step | The first time Proxer cannot reach [1Password](#keep-the-secrets-in-1password) or write to it, until it works again. A reached request limit is not reported |
| Documentation not written | The first time the [folder of the documentation](#keep-the-notes-in-a-vault-on-a-machine) cannot be written, until it works again. A machine that is switched off on purpose is not reported |
| Login locked | An address was locked out after five failed logins; at most one message in 15 minutes |
| Deletion waits for approval | An API token asked to delete something and [a person has to decide](#deletions-that-need-your-approval). Sent once per request |
| Service does not answer | A [service check](#service-checks-does-it-really-answer) that was good fails, or its machine cannot be reached any more; one more message when it answers again |
| Disk almost full | A [space check](#space-check-warn-before-a-disk-is-full) found a machine or a storage of Proxmox over the limit. Told once, until there is space again |
| New drift | A drift check found something the check before did not have. The same drift is not repeated; drift that was gone and comes back is new. VMs and physical hosts count alike; a machine that cannot be reached is not drift |
| New vulnerabilities | An update check found something new, from the severity set on this page under *New vulnerabilities* |
| New release of Proxer | The [daily check](#new-releases) found one. Told once per version |
| Daily summary * | Once a day: [what is urgent, what comes up soon, what is news](#daily-summary) |
| Message of an assistant * | An AI agent or a script sent one [through Proxer](#daily-summary) |
| New updates * | An update check found packages or container images the check before did not have |
| Machine created, replaced or deleted * | A run did that on Proxmox, whatever the run ended with |
| Certificate issued or renewed * | It worked |
| Run succeeded * | Every job, and runs by hand that change something. Checks started by hand or by Proxer's own schedules are left out |

Events with * are news, not problems, and are off in a new channel. A channel without any event gets
only the runs of [jobs that name it](#notifications-of-a-job).

One run sends at most one such message per channel. When two Discord channels hold the same webhook and a job
names one of them, only that one gets the message. A message has names, status, counts and (with
a **Public URL**) a link, never log output. Sending happens in the background and is tried once: a
failure shows up on the channel and in the system log, and never changes a run.

### Daily summary

Once a day Proxer can send one message that says how the homelab is. Switch it on under *Settings › Notifications › Daily
summary*: the time (local time of the Proxer container), the language (English or German) and the channels.
**Show it now** displays today's text without sending anything, **Send now** sends it with the saved settings.

Fixed rules decide what goes where. While the [AI mode](#23-ai-mode-and-chat) is on, its model writes one or two sentences
in front of the list. Proxer checks them against the facts and leaves them out when a number, a name or the most urgent
point is wrong. The list itself never comes from a model.

| | What |
|---|---|
| 🔴 Urgent | Proxmox or a node does not answer, Proxer cannot log in to a machine, a machine is not completely set up, a service or an external service is down, an alert of the NAS with a high level, an app of [deployz](#deployz-its-apps-on-your-dashboard) that does not run, a failed run or backup of the last 24 hours that nothing has made good since, a backup that did not pass its verification, a disk over its limit (85% unless your job says otherwise) or full in about two days, a **critical** vulnerability with a fix, a certificate that could not be renewed, a failed restore test |
| 🟡 Soon | Vulnerabilities of **high** severity with a fix, security updates, a restart after an update, a disk that is full within 30 days if it goes on like this, an overdue backup, drift, a conflict on a connection, other alerts of the NAS, a problem deployz has with itself |
| ⚪ Good to know | Other updates, new major versions of container images (read their release notes first), machines without a backup, a new release of Proxer, and what is **not checked** |

- It tells what the last checks found and starts none. Switch the checks for updates and disk space on under
  [Checks](#10-checks-and-schedules); a check that is off, or older than eight days, is listed as not checked.
- *Full in about 12 days* needs at least six days of measurements and steady growth in all of them: one big download is no
  trend. For machines they come from the [space check](#space-check-warn-before-a-disk-is-full), for the storages of Proxmox
  also from the summary itself.
- With **Only when something needs me** nothing is sent on a day without anything urgent or soon.
- Was Proxer off at that time, the summary comes when it is back, up to six hours late.

**A second opinion from an AI agent.** The rules know severities and numbers, no release notes. Claude, Hermes or another
agent on the [MCP server](#mcp-server-for-ai-agents) reads the same facts with `get_summary`, can look at release notes and your setup, and sends its own
assessment with `send_message` to every channel with the event **Message of an assistant**. That needs a `write` token. A
message says who sent it, is refused when it holds a value of the secret store, and there are at most 20 in an hour.
Scripts use `GET /api/summary` and `POST /api/messages` (`{"title", "text", "level"}`).

### Ready to roll out?

This card runs the same checks as `proxer doctor`: SSH client and key, admin password, shared
storage mounted and writable, API token present, Proxmox reachable, node, storage and bridge
exist, the `proxer` storage has `snippets` and `import`, and at least one built image or static
template exists. What is missing is listed with a hint for fixing it, what passed is folded below. While there is no machine yet,
the Machines page shows the failing checks too, with links to Settings and Images.

### Static templates

You only need these if you already have cloud-init templates on Proxmox, for example from
`install/proxer-template.sh`. Add a key (e.g. `ubuntu-legacy`), its VM ID and,
optionally, its node. A VM can then use `image: ubuntu-legacy`. Normally you build images instead
(next section).

### API tokens

They are on the Users page. See [section 12](#12-api-tokens-and-cli).

---

## 5. Images

An *image* is an OS cloud image that Proxer turns into a ready-to-clone Proxmox
template. New VMs are always cloned from the **newest** template of their image.

Proxer itself brings no image definitions. They come from the [hub](hub.md) (**From the hub**, see
below), or you write your own (**Own image**). The official hub offers `ubuntu-26.04`, `ubuntu-24.04`,
`ubuntu-22.04`, `debian-13` and `debian-12` (all amd64), `ubuntu-24.04-ai-host` (the same Ubuntu with
the CPU type `host`, for the app *AI host*), and `home-assistant-os`, which is an
[appliance](#appliances-home-assistant-os).

### Build an image

A rollout that creates a machine from an image that is not built yet builds it first; when that fails, the machine is not
created and the run says why. **Images > Build now** (or `proxer image build ubuntu-24.04` in the container) does it
beforehand, or again. The run:

1. reads the checksum from the image's `SHA256SUMS` or `SHA512SUMS` file,
2. downloads the image into `proxer:import/` and verifies it (skipped if the same file is already
   there). Proxer downloads it itself through the mounted storage; only when that directory is
   not writable does it ask Proxmox to download the file,
3. writes a cloud-init vendor snippet into the shared storage: install packages, upgrade, enable
   the guest agent, empty the machine-id, power off,
4. creates a build VM with an ID from the template range, which imports the disk and boots once,
5. waits until the VM powers itself off (at most 40 minutes),
6. turns it into the template named like the image, with dots as dashes (`ubuntu-24-04`), tagged
   `proxer-image` and `img-<image id>`. The build time is in the template's notes,
7. deletes the template of the build before.

There is one template per image. A rebuild builds the new template next to the old one, renames the
old one to `<image>-old`, gives the new one the name and only then deletes the old one, so a failed
build leaves the working template in place. Machines are full clones and do not depend on their
template: deleting it changes nothing for them. A template that Proxmox refuses to delete (for
example because you made linked clones of it by hand) stays as `<image>-old`, the run log says so,
and the next build tries again. The first build after an update from Proxer 0.10 or older also
removes the templates it left (`<image>-<YYYYmmdd-HHMM>`, two per image).

If the build fails, the build VM is kept so that you can look at its console. The next build of the
same image removes it.

The Images page shows the built template (VM ID and name) for every image.

### Image fields

| Field | Meaning |
|---|---|
| ID | Lowercase letters, digits, dots and dashes. VMs refer to it as `image: <id>`. |
| Name | Display name |
| Image URL | A cloud image (`.img` or `.qcow2`), also a `.qcow2` packed with xz (`.qcow2.xz`): Proxer checks the packed file, then unpacks it |
| Appliance | `appliance`: a finished system that is not configured from outside, see [Appliances](#appliances-home-assistant-os) |
| Web interface | `web`, e.g. `http://{address}:8123`. The page of a machine links there once its address is known. |
| Checksum file URL | `SHA256SUMS` or `SHA512SUMS` next to the image. Proxer finds the line for the file name. |
| …or fixed checksum | `sha256:<hex>`, if there is no checksum file |
| OS | `ubuntu`, `debian` or `other` |
| Packages baked in | Comma separated. Keep `qemu-guest-agent`, otherwise DHCP VMs cannot report their address. |
| Upgrade | Upgrade all packages during the build |
| Build disk (GB) | Size of the build VM's disk (`build_disk_gb`). It must hold the image plus the packages and the upgrade; raise it when a build runs out of space. |
| Rebuild schedule (cron) | e.g. `0 4 * * 0` (Sundays 04:00). Empty means manual builds only. |
| Node / storage | Where the template is built. Defaults come from Settings. |
| Description | Shown on the card and in the template's notes on Proxmox |
| Build VM: vCPUs, memory, CPU type | The VM that boots once for the build (default 2 / 2048 MB / `x86-64-v2-AES`) |
| Machine, firmware | `q35` or `pc` (i440fx); BIOS (SeaBIOS) or UEFI (OVMF, adds an EFI disk). Clones keep both. |
| Extra Proxmox tags | Added to every template of the image (next to `proxer-image` and `img-<id>`) |
| Timezone, locale | e.g. `Europe/Berlin`, `de_DE.UTF-8` |
| Packages to remove | e.g. `snapd` (purged, then `apt-get autoremove`) |
| Commands | One shell line each, run as root after the packages. One that fails fails the build: the build VM stays up and is kept so you can look at it. |
| Files | Path, mode, owner and content, written into the template |
| Extra cloud-config | Further cloud-init keys as JSON (e.g. `{"ntp": {"enabled": true}}`). `runcmd`, `packages` and `write_files` there are added to Proxer's own. |
| New machines | vCPUs, memory, disk and modules a new machine starts with in the editor when it picks this image |

### Appliances (Home Assistant OS)

An *appliance* is a finished system you set up in its own web interface, for example Home Assistant OS. Proxer creates
its VM and looks after it as a VM: size, network card, start, stop, backup, restore, delete. It leaves the system in it
alone. The image says so (`appliance: true`), and every machine made from it is one.

To get Home Assistant:

1. **Images > From the hub**: add *Home Assistant OS*, then **Build now**. Proxer downloads the disk from the Home
   Assistant project (about 500 MB), checks it against the published checksum, unpacks it and makes the template. There
   is no first boot, so this takes a few minutes at most on a normal connection. The Proxer storage needs about 1.5 GB
   of free space for it.
2. **Machines > New machine**: pick the image. It starts with 2 vCPU, 4 GB of memory and a 32 GB disk, UEFI without
   Secure Boot, machine type q35: what the Proxmox community script for Home Assistant uses as well.
3. Save, then **Roll out**. When the VM has an address, its page shows the link **Web interface**
   (`http://<address>:8123`). The first start takes some minutes, until then Home Assistant shows that it is preparing.
   Current versions send the browser on from there to port 80.

What is different from other machines:

- There is no user, no SSH key and no cloud-init. Modules, the baseline and apps are not offered, and updates, the
  vulnerability scan, the space check, service checks and restore tests leave it out. A job for "all machines" skips
  it; its machines can still be backed up by the same job.
- The address comes from DHCP. For a fixed one reserve it in the router, or set it in Home Assistant itself. Proxer
  reads the address from the guest agent the system brings, so DNS records and proxy hosts work.
- Updates of Home Assistant are made in Home Assistant. A newer version of the image only changes what new machines
  start with.
- No data disks: make the boot disk larger, the system uses the space after its next start.
- USB sticks (Zigbee, Z-Wave) are passed through in Proxmox itself (VM > Hardware > Add > USB Device). Proxer keeps
  what you add there.

A Home Assistant VM, or any other system that is there already, can be
[linked as an appliance](#link-one-as-an-appliance).

### Images from the hub

**From the hub** lists the images of the [hub](hub.md), each with the version of its definition.
**Add** writes one to `images/` as it is; **Customise a copy** starts your own image from it
(another ID, your packages and commands). **Duplicate**, in the menu (**…**) of an image, does the same for one you already
have; **Remove…** is there, too. The **cloud-init** tab shows the vendor data a build would use.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/images-hub-dark.png">
  <img src="screenshots/images-hub-light.png" alt="The images of the hub with their versions">
</picture>

Every image card carries a label: **hub** (from the hub, unchanged), **modified** (from the hub,
changed here) or **own image**. When the hub has a newer definition, the card shows **update
x.y.z** and the button **Update to x.y.z…**. It opens the diff of the YAML first; for a modified
image you choose between *Take the new version* and *Keep mine*. An update changes the definition
only: the template on Proxmox stays as it is until the next build.

The search (`Ctrl+K`) finds an image by its name and by its ID and opens the page at that image
(`#/images/<id>`); the address can be kept as a link to one image.

**Remove** only deletes the image definition. Templates that were already built stay on
Proxmox. An image that a machine still uses cannot be removed (the API answers 409 and names the
machines): move those machines to another image first. The same goes for the **default image**
(Settings > Defaults for new machines): pick another default first.

---

## 6. Machines

The **Machines** page lists everything Proxer looks after: virtual machines and containers, grouped by
Proxmox node, and below them the [hardware](#19-physical-hosts) it reaches over SSH. Each row shows the
[state](#states-of-machines-and-apps) with its next step, whether it runs, the address, the size, CPU and memory in use, drift,
pending updates and how old the last backup is.

The tile in front of the name says what it is: blue for a virtual machine, teal for a container, orange for hardware;
the parts of the memory bar have the same colours. The small marks beside the number of modules show what is installed.
Colours like these only tell things apart. How something is doing is always a dot with a word. Some modules and systems
show the logo of their project; whose logos these are is listed under **Settings > Logos**.

The bar at the top of a node shows what its memory is used for right now: one part per running machine that Proxer
manages, a hatched one for everything else, and an empty one for what is free. **Everything else** is what the node
reports as in use minus what Proxer's machines report: Proxmox itself, the ZFS cache, machines Proxer does not manage,
and memory a VM has freed but the node still holds. The text above the bar also says how much your machines **may take**
at most, which is the memory set for them, stopped ones included. It is orange when that is more than the node has. An
account that sees only some machines does not get the bar.

The **three dots** at the end of a row hold what you can do with it: edit, review the rollout (while it has open
changes), check or apply its software, start, reboot or shut down, and for hardware check the connection. For a VM or
container there is also **Duplicate…** and [**Remove…**](#delete-a-machine), and for every machine [**Rename…**](#rename-a-machine). An entry with "…" asks first.

**Open in Proxmox** and **Console** lead to the page and the console of the machine in the web interface of Proxmox, in
a new tab. The page of the machine has the same links under *On Proxmox*. They use the address of the
[Proxmox connection](#proxmox-connection), so your browser has to reach it, and Proxmox asks for its own login.

#### Machines that are not in Proxer

**Not in Proxer**, at the end of the list, shows the other VMs and containers on Proxmox: name, state, ID, node and size.
They are there to look at. Proxer has no code that changes, starts, stops, backs up or deletes one of them; the only
entry that is always there is **Open in Proxmox**. From the three dots you can also

- [**Link as an appliance…**](#link-one-as-an-appliance): Proxer knows it and leaves it alone.
- [**Import…**](#import-vms-that-already-exist-on-proxmox): it becomes a machine Proxer can set up, after a hand-over.

The search and the switch between VMs and containers count for them too, the other filters do not. An account that is
limited to machine groups does not see them.

**Left on Proxmox** lists machines that were removed from Proxer and still exist there. Only the
[rollout](#rollout-plan-apply-configure-deploy) removes them, after a question.

An older installation sees its own pool only. The list then says so, and shows an admin the command that changes it. Run
it as root on the Proxmox host:

```bash
pveum role add ProxerRead --privs VM.Audit,Pool.Audit 2>/dev/null || pveum role modify ProxerRead --privs VM.Audit,Pool.Audit
pveum acl modify /vms --users proxer@pve --roles ProxerRead
pveum acl modify /vms --tokens 'proxer@pve!proxer' --roles ProxerRead
pveum acl modify /pool --users proxer@pve --roles ProxerRead
pveum acl modify /pool --tokens 'proxer@pve!proxer' --roles ProxerRead
```

`PROXER_READ_ALL=yes bash proxer.sh --fix-permissions <CTID>` does the same. The role lets Proxer read the
configuration and the state of a VM and which pool it is in, nothing else. What Proxer may do with the machines of its
own pool stays as it was.

A role that somebody gave Proxer by hand on `/` is the exception: on `/vms` Proxmox then takes the closer `ProxerRead`
instead of it, so machines outside the pool can only be read. Such an instance sees every machine already and needs no
command; the list shows none.

To take it back:

```bash
pveum acl delete /vms --users proxer@pve --roles ProxerRead
pveum acl delete /vms --tokens 'proxer@pve!proxer' --roles ProxerRead
pveum acl delete /pool --users proxer@pve --roles ProxerRead
pveum acl delete /pool --tokens 'proxer@pve!proxer' --roles ProxerRead
pveum role delete ProxerRead
```

Deleting only the role ends the right as well, but leaves entries without a role, and `pveum` warns about them.

#### Link one as an appliance

For a system you set up in its own interface, such as a NAS, a router or a Home Assistant that was there before Proxer.
Operators and admins find it under **Not in Proxer**. The dialog asks for:

| Field | What it is for |
| --- | --- |
| Name in Proxer | how jobs, records and the map call it |
| IP address | for a VM: Proxer cannot ask it before the hand-over. Of a container Proxmox tells the address |
| Web interface | a link on the list and on its page; `{address}` stands for its IP address |
| Check that it answers | asks the web interface every few minutes, under [External services](#17-external-services-dns-records-for-your-machines) |
| DNS record, Proxy host | written into the jobs *DNS records* and *Proxy hosts*, made with their next run |

This writes `vms/<name>.yaml` and changes nothing on Proxmox. Proxer never logs in to the machine: no modules, updates or
scans. Until an admin [hands it over](#import-vms-that-already-exist-on-proxmox), Proxer does not start, stop, back up
or change it either. Backups by Proxer need the hand-over, and for it the machine has to be in Proxer's pool.

#### Find machines

**All**, **Virtual machines**, **Containers** and **Hardware** above the list show one kind only (while
there is more than one).

The counters beside the title (running, stopped, incomplete, with open changes, with drift, with updates and
so on) are switches: click one and the list shows only those machines, click it again to take the
filter off. One state at a time; "with drift" and "with updates" add to it. The numbers always
count all machines.

The search field looks at the **name**, the **IP address**, the **VM ID** and the **tags**. Several
words must all match; `#prod` looks at tags only. Search and counters combine, for example
"with drift" plus `web`.

While a filter is set, a line says how many machines are shown and **Reset filter** takes
everything off. The filter stays for the browser tab: it is still set when you come back from a
machine, a run or another page. It only narrows the list: **Check drift** still covers all
machines. "No machine matches the filter" means
the filter is too narrow; an empty inventory shows "Create the first machine" instead.

### States of machines and apps

Every machine and every app is in exactly one state, the same on every page. Whether a machine is switched on stands
beside it. An app that is ready shows whether it answers in place of the word *Ready*.

| State | What it means | Next step |
|---|---|---|
| **Not rolled out** | Saved, not on Proxmox yet (an app: not installed yet) | **Roll out** opens the plan |
| **Incomplete** | A run did not get to its end: something failed, somebody cancelled it, or Proxer stopped. The reason names the module and the step, **see the run** opens its log | **Continue** rolls it out again. The machine is not created again, and what is done already stays |
| **No access** | It is on Proxmox and runs, but Proxer could not log in the last time | **Try again** logs in and compares the software, it changes nothing |
| **Changes open** | Something is saved that is [not rolled out](#changes-not-rolled-out) | **Roll out** |
| **Not handed over** | [Imported](#import-vms-that-already-exist-on-proxmox), and Proxer leaves it alone so far | **Hand over** |
| **Only on Proxmox** | Out of the spec, but still there | **Review** the rollout that removes it |
| **Ready** | Everything that is saved is rolled out | |

**Reboot needed** is no state but something to do, and stands beside whatever state the machine is in: new cores or memory count with
the next start, or installed updates ask for it, such as a kernel that is newer than the running one. The button **Reboot…** asks first. The Overview, the
machines, Updates and the map all take it from the same place, so a machine waits for a reboot on all of them or on none. Updates
leaves out a machine that waits only for a change of its size. In the API such a machine has the state `restart`, and the field `restart` says why.

While a run works on a machine, the row says so instead, with a link to the run. The states come from what runs left
behind and from the list of Proxmox: showing them asks no machine. `GET /api/states` has the same.

If Proxer stops at the very moment it makes a VM, the VM may be there without Proxer's tag. Proxer notes which one it
was making, recognises it by a mark in its description and puts the tag on with the next start or rollout. A VM without
that mark is never touched.

### Create a machine

**+ New machine** leads through four steps: **Basics** (name, image, size), **Network & access**,
**Modules** and **Preview**. **Next** (or `Ctrl+Enter`) goes on, a step you have been to
can be opened again from the row of steps. The card **Your machine** on the right sums up what you
have chosen. **Show blueprint** there (key `B`) opens the live preview of what saving would mean:
the YAML file, the Proxmox settings, and the module steps in run order. The last step shows the
blueprint together with the plan: what a rollout would do on Proxmox. For a new machine
**Save & review rollout** (or `Ctrl+Enter`) writes the file and opens the Rollout page for the machine,
**Save only** writes the file and stays out of Proxmox. For a machine that exists the button is
**Save & commit**. A field the API refuses (an address without its prefix, for example) is named in
the preview and on top of the page; nothing is saved until it is fixed. A size card never shrinks the
disk of a machine that exists: it says "keeps its N GB disk" and changes cores and memory only.

The last step begins with **This will be created**: the image when it has to be built first, the machine with its size and
disks, the network, the users and what the baseline and the modules bring. An image that is not built yet stops nothing:
the form says so at the field, and the rollout [builds it first](#build-an-image).

**Drafts.** What you type is kept as a draft on the server a moment later, so you can leave the page, reload it or go on in another
browser. The list of machines has unfinished ones under **Drafts**; **Discard draft** throws one away, and saving the machine ends it. A new app
([Apps](#apps-finished-applications)) has the same. A draft is no part of the workspace: it is not in git, no rollout
sees it, and nothing exists of it on Proxmox. **Passwords are not kept**: the form names the ones to type again.
References to the secret store stay. Every account that may write sees the drafts of the others; an account limited to some machines has none.

### The page of a machine

A machine that exists opens on **Overview**. On top are its state, what to do next, its address and the links into Proxmox.
Below:

- **What runs here:** its apps, then its modules in the order a rollout does them, each with where it comes from (the baseline, an
  app, the machine itself), whether it is not rolled out yet, and **Change**. A module has no job of its own: change it, then roll
  out.
- **What happens when:** the jobs that work on it, its backup and the checks, with the next time. It also says when nothing but
  you rolls it out.
- **Last runs**, **Users** ([more](#users-and-proxers-own-login)), its services, and the DNS records, proxy hosts and NAS folders that belong
  to it.

A physical host has the same page, and the page of an app has **What happens when** and the last runs too.

The other tabs are the settings, the same four areas as for a new machine, in any order. There **Preview** shows the plan only while you have
edits that are not saved: what they would do on Proxmox, together with what is saved and not rolled out yet. Once the
machine is saved it is one line, whether something is left to roll out, with the way to the
[Rollout page](#rollout-plan-apply-configure-deploy), which has the plan. When only this machine has open changes, the
[bar at the top](#changes-not-rolled-out) already names them.

**Basics**

| Field | Note |
|---|---|
| Type | **Virtual machine** or **Container (LXC)**, see [Containers](#containers-lxc). Fixed once the machine is saved. |
| Name | Lowercase letters, digits and dashes, must start with a letter, at most 63 characters. It becomes the file name and the VM name. To change it later, see [Rename a machine](#rename-a-machine). |
| Description | Shown as the VM's notes in Proxmox |
| Image | An image id, or a static template key. A new VM starts with the default image; without one, with the first image that is built, or the first image defined. A container takes a system template instead ([Containers](#containers-lxc)). Changing it on an existing VM **replaces the VM**: it is destroyed and built again and all data on its disks is lost. That only happens in a run with the "Allow replacing" tick (see [Change a machine](#change-a-machine)). |
| Node | Empty means `default_node`. Changing it on an existing VM replaces the VM in the same way. |
| VM ID | Empty means the next free ID. Proxer writes the ID into the file after creating the VM. Locked once the VM exists on Proxmox. |
| Tags | Comma separated. `proxer` is always added. |
| Further DNS names (step Network & access) | `dns_names`: names this machine gets on your DNS connections next to `<name>.<zone>`, see [section 17](#17-external-services-dns-records-for-your-machines). |
| Running | Desired power state |
| Start when the Proxmox host boots | `onboot` |
| Check the modules on the guest during drift checks (step Modules) | `guest_drift`, see [section 8](#8-drift-adopt-revert-fix) |

**Size:** Small (2 vCPU, 2 GB, 32 GB disk), Medium (4 vCPU, 4 GB, 64 GB) or Large (8 vCPU, 16 GB,
128 GB), or **Custom** for your own CPU cores, memory (MiB) and disk size (GB). Containers have smaller
sizes: Small (1 vCPU, 512 MB, 8 GB), Medium (2, 2 GB, 16 GB), Large (4, 4 GB, 32 GB). This is the boot disk; a new
machine starts with the size of the default layout. Further disks with their partitions are under
**Data disks** ([Disks and partitions](#disks-and-partitions)). Disks can only **grow**.
Shrinking shows an error in the plan. The storage is used when the VM is created; changing it
later does not move the disk of an existing VM.

**Network:** bridge (with a list of existing bridges), VLAN tag, and **DHCP** or **Static**. Static
needs an address in CIDR form (`192.168.1.50/24`) and usually a gateway. With a
[subnet](#subnets-and-addresses) you pick the network and Proxer fills in a free address. Proxer refuses
two VMs with the same static address and two VMs with the same VM ID.

With DHCP, Proxer learns the address from the QEMU guest agent. Images built by Proxer contain it.

**Access:** the user that cloud-init creates (default `proxer`) and SSH public keys. Empty means the
default keys from Settings. Proxer's own key is always added.

**Modules:** tick the modules for this VM and fill in their inputs (see [section 7](#7-modules)).

**Save & commit** writes `vms/<name>.yaml` and commits it. Nothing changes on Proxmox yet.
The editor asks before you leave it with unsaved changes (so do the job editor, the module
editor and Settings); the save button shows a dot while there are any.

### Duplicate a machine

**Duplicate…** in the menu of a machine, or **Duplicate** on its page, opens the editor for a new machine with the same
settings: size, disks, image, network cards, tags and modules. Nothing is saved before you save it. The page lists
what the copy does not take over:

- **Name, VM ID and MAC address** are new. The name counts on (`web01` → `web02`); change it as you like.
- **A fixed address** is never copied. In a known [subnet](#subnets-and-addresses) the card gets the next free address,
  otherwise you type one. Further DNS names are left out as well.
- **Data and apps** stay on the original. The copy starts with empty disks, and an [app](#apps-finished-applications)
  is not set up twice.
- **Secret inputs** stored for the original are not copied: enter them for the copy. Where a module input refers to a
  secret of the store, the copy names the same one. That gives it no access by itself: the page names these secrets, and
  saving approves them for the copy only as far as your own rights go
  (see [approvals](#secrets-the-secret-store)).
- **Jobs** that go by tag, or run on every machine, reach the copy too. Jobs that name the original do not. The page
  lists both.

Physical hosts cannot be duplicated.

### Disks and partitions

Every VM has its **boot disk** (`disk`): it comes from the image, keeps the image's partitions, and
its root file system grows to the size you set. Next to it a machine can have up to eight **data
disks** (`disks`, Basics → Data disks), each with its own partitions:

| Field | Meaning |
|---|---|
| Size (GB) | Size of the disk. It only grows. |
| Storage | Where the disk is created. Empty = the default storage. An existing disk is never moved. |
| Mount point | Where the partition is mounted, e.g. `/var/lib/docker`, `/var/log`, `/home`, `/srv`, `/data`. Not `/` and nothing the system needs before a data disk is there (`/boot`, `/etc`, `/usr`, `/bin`, `/sbin`, `/lib`, `/root`, …). |
| File system | `ext4`, `xfs` or `swap` (swap has no mount point) |
| Size (GB) of a partition | Empty on the last partition = the rest of the disk; that partition then grows with the disk. |
| Mount options, Label | As in `/etc/fstab` (default `defaults`); an optional file system label |

```yaml
disk: {size_gb: 32}
disks:
  - size_gb: 100
    partitions:
      - {mount: /var/log, size_gb: 20}
      - {fs: swap, size_gb: 4}
      - {mount: /var/lib/docker, fs: xfs, options: "defaults,noatime"}   # the rest
  - size_gb: 500
    storage: tank
    partitions: [{mount: /srv/backup}]
```

The editor and the API refuse a layout that cannot work: partitions that need more than the disk
has, a mount point used twice (on one disk or across disks), a mount point that belongs to the
system, a partition "rest of the disk" that is not the last one.

Two things make a layout real. A rollout (its part on Proxmox, `apply`) adds the disks on Proxmox (slots `scsi10`, `scsi11`, … in
the order of the list, so a disk you attached by hand is never taken for one) and grows them. The
module **`disks`** ("Disks and file systems", part of the *Base setup*) sets them up on the guest:
GPT partition table, partitions, file systems, an `/etc/fstab` entry by UUID, mount. It has no
inputs: the layout of the machine is its input. A machine with partitions but without that module
shows a warning.

Proxer only ever **adds** here:

- A disk is partitioned only while it is empty, and a partition that holds a file system is never
  formatted again. A partition with another file system than the layout names is an error of the
  run, not a reason to format.
- A disk grows, never shrinks (a smaller size is an error in the plan). The last partition and its
  file system grow with it. New partitions can be added at the end while there is room.
- A disk or partition you take out of the layout **stays** on Proxmox and on the guest, with its
  data. Remove it yourself when you mean it.
- A mount point that already has content on the boot disk (e.g. `/var/log`) is moved: the content
  is copied to the new file system first. Programs with open files there keep the old place until
  they restart, so the machine then asks for a reboot.
- Replacing a VM (another image, storage or node, with "Allow replacing") destroys it **with its
  data disks**. The plan and the confirmation list every disk that goes, and the newest backup of
  the VM ([the last backup before a replace](#the-last-backup-before-a-replace)).

**The default layout** (Settings → Defaults for new machines → Default disk layout, `default_layout` in
`proxer.yaml`) is what a new machine starts with: the editor fills it in, and a `vms/*.yaml` file or
an API request that names no `disk` or no `disks` gets it. Every machine can deviate from it, and
once saved its layout is its own: changing the default later changes no machine that exists. (On
the first start of 0.12 Proxer writes the layout they had, 32 GB unless the file said otherwise and
no data disks, into the machine files that named none, in one commit.) Imported VMs and physical
hosts get no data disks from the default.

### Containers (LXC)

A container shares the kernel of the Proxmox host. It starts in seconds and needs far less memory and
disk than a VM; a VM is separated better and can run its own kernel. Everything else works the same way: the file is
`vms/<name>.yaml`, the plan, rollout, modules, updates, drift, DNS records and jobs treat both alike.

```yaml
name: dns01
type: container             # left out = vm
image: debian-13-standard   # a system template of Proxmox; left out = debian-13-standard
cores: 1
memory_mb: 512
disk: {size_gb: 8}          # the root disk; left out = 8 GB
container:
  swap_mb: 512
  nesting: true
  volumes:
    - {mount: /srv, size_gb: 50, storage: tank, backup: true}
networks:
  - {mode: static, address: 192.168.1.53/24, gateway: 192.168.1.1}
```

| Field | Note |
|---|---|
| Template (`image`) | One of the Debian and Ubuntu system templates Proxmox offers, not an image from the Images page. Proxer downloads the newest version when the first container needs it and checks it against the SHA-512 of Proxmox's own list. Changing it on an existing container is a **replace**, like the image of a VM. |
| Volumes | Further disks, each mounted at one path. Proxmox formats and mounts them, so the module `disks` is not needed. A volume is known by its mount point: it can be added and grow, and one you take out of the list stays on the container with its data. **Backup** decides whether it is part of the container's backups. |
| Swap | Host swap the container may use on top of its memory, 0 = none |
| Nesting | Needed by Docker and by the systemd of current Debian and Ubuntu, so it is on by default |

**Login.** A container has no cloud-init. Proxmox puts the SSH keys into root's account when it creates
the container, and Proxer's first run then sets up the user of the spec with `sudo`. A later change
of SSH keys in the spec does not reach a container that exists; list people under
[Users](#users-and-proxers-own-login) for that.

**Address.** With DHCP, Proxer reads the address from Proxmox. No guest agent is needed.

**Limits.**

- Containers made by Proxer are always **unprivileged**. Proxmox lets an API token set no feature
  but nesting, so FUSE, NFS mounts inside the container, bind mounts of host folders and device passthrough are
  not in the spec. If you set one by hand in Proxmox, Proxer leaves it as it is.
- A container runs the kernel of the host: modules that change kernel settings or load kernel modules
  can fail in it. Modules for a router or an NFS server belong into a VM.
- There is no hard **reset**; use reboot or stop and start.
- An installation from before containers needs its storage prepared once. Running the
  [installer](#14-updating-proxer) again on the host does it as part of the update; `proxer.sh --fix-permissions <CTID>` does only that.
  **Settings > Ready to roll out?** says when it is missing.

### Network cards

A machine has one to eight network cards (Network & access). Card 0 (`net0`) is the primary one: it
usually carries the default gateway, and Proxer connects to its address (the static one, or what
the guest agent reports for that card). Further cards are `net1`, `net2`, … on Proxmox, each with
its own bridge, VLAN tag and DHCP or static address (cloud-init `ipconfig<N>`). Give a gateway only
to the card that should carry the default route; leave it empty on the others. The gateway is the address
of your router. Proxer refuses the machine's own address there: such a machine still looks half online when your
network has IPv6, but whatever has only IPv4, GitHub for example, cannot be reached.

Adding or removing a card is a normal change in the plan (Proxmox hot-plugs virtio cards), never a
replace. Moving cards up or down moves the settings between the slots; each slot keeps its MAC
address, so the guest's interface names stay stable. Under Advanced you can pin a MAC address or
set the Proxmox firewall flag of a card. Address changes take effect after a reboot (cloud-init).
Files from before 0.4 with a single `network:` are read as `networks: [ … ]` and written back in
the new form on the next save.

### Subnets and addresses

**Network → Addresses** holds your networks (`subnets/<id>.yaml`): which addresses Proxer may assign, and who uses
which one. The bar of a subnet shows where its ranges and the used addresses lie; the list below names each user and
the DNS names that point there.

1. **New subnet**, or **Create this subnet** next to a network Proxer found on a bridge of the node. Enter the
   network (`192.168.1.0/24`), its gateway, and the bridge and VLAN tag when they are not the default.
2. **Proxer assigns from:** one or more ranges, e.g. `192.168.1.50-99`. Take addresses your router does not
   hand out.
3. **DHCP range of your router:** Proxer never assigns from there and warns about static addresses inside it.

**A machine gets an address** in the editor: Network & access → **Static IP** → **Subnet**. The card is filled with
the next free address, the gateway (first card only), bridge and VLAN. **Next free address** takes another one. This
works the same for VMs and containers. Over the API a card `{"mode": "static", "subnet": "lan"}` without an address
gets one when the machine is saved; two saves at the same time never get the same.

The address stands in the machine's own file and nowhere else, so there is no list that can go stale. An address
counts as **taken** when it belongs to a machine or physical host, is the gateway, is reserved, was last seen on a
machine with DHCP, belongs to a Proxmox node, a connection or a guest that Proxer's token can see, or answered the
last scan. Before Proxer
assigns an address it also asks the network (ping, ARP, TCP 22, 80 and 443) and skips one that answers.

- **Reserve address** keeps an address or a range for a printer, a switch or a virtual IP. A machine cannot take it
  until you release it.
- **Scan** asks every address of a private subnet (up to 1024) once. Devices nobody wrote down appear as *found by
  the scan* and are not assigned; **Reserve** gives them a name.
- **Conflicts** are marked in the list: an address used twice, or a static one inside the DHCP range.

A device that is switched off and not reserved is invisible to Proxer, and Proxer does not configure your router:
the DHCP range you enter is a note for Proxer. Changing or removing a subnet changes no machine. Only IPv4.

### Changes not rolled out

Saving changes the workspace, nothing else. As long as something saved is not rolled out, a bar at the top of every
page says how many changes there are and on which machines: a new or removed machine, a field Proxmox does not have
yet ("cores 2 → 4"), a module that is new or has new settings, a new version or a new secret. **Review and roll out**
opens the rollout: of that machine when it is the only one, otherwise of all.

Without the bar there is nothing to roll out, and the buttons for it are gone as well. The Rollout page stays
reachable under **Machines > Rollout**.

- A run on one machine takes only the changes of that machine off the list, an apply only those on Proxmox, a
  configure only the modules. What failed stays.
- Setting a value back to what is rolled out takes the change away again.
- The bar asks neither Proxmox nor a guest. It compares the spec with what was rolled out last. Something changed by
  hand on a machine is [drift](#8-drift-adopt-revert-fix) and does not show up here.
- A module taken out of a list is no change: what it set up stays on the machine and a run does nothing about it.
  The same goes for modules of a machine that is not to run, and for hosts and imported machines that are not
  handed over yet.
- DNS records, proxy hosts, shares, certificates and images have runs of their own and are not counted.
- After an update from a version without this bar the modules of existing machines count as rolled out. Differences
  on Proxmox show up with the first plan or drift check.

`GET /api/open-changes` has the same list.

### Rollout: plan, apply, configure, deploy

**Review and roll out** in the bar with open changes, or **Review rollout** in the editor of one machine, opens the
**Rollout** page (always there under **Machines** in the navigation; the list at its top picks one machine or all).

On the page of all machines the card **What to roll out** comes first. It has everything that is open, by where it comes from:

| Group | What is in it | What a rollout of it does |
|---|---|---|
| **Baseline** | The machines the [baseline](#baseline-what-every-machine-gets) reaches, those where something of it is not rolled out yet marked *outdated*, and what changed. Any machine can be picked, also one that is up to date. | Sets up only the modules of the baseline there |
| **Apps** | Apps that are not installed, have changes or were not finished | Installs or updates the app |
| **Machines** | New machines, machines with changes of their own (Proxmox and modules), and those a run did not finish, each with the cause | A new machine is created and gets everything; an existing one only what is its own |

What is open is ticked. **Check selection** says what the modules would change and changes nothing; **Roll out selection** starts one
run per group. They go in the right order and wait for each other where they meet on a machine. A machine that would be rebuilt or
destroyed cannot be ticked there: that is confirmed in the plan below, or on the page of that machine.

After a change of the baseline the Modules page has the same as a button: **Roll out to N machines**.

Below that the page shows how a change travels, in four stages:

| Stage | What it is | Run by |
|---|---|---|
| **1 Spec** | The desired state in git. The page lists the commits since the last rollout. | (always the source) |
| **2 Proxmox** | VMs, disks, networks, power: what would be created, changed, grown, replaced or destroyed, read live from Proxmox. | apply, deploy |
| **3 Guests** | Software: per machine the modules that would run, in order, baseline first. Each step checks first and fixes only what differs. With many machines only those with something special are in sight (new, drift, skipped, a warning), the others are folded below. | configure, check, deploy |
| **4 Verify** | The last drift check: does Proxmox and every guest still match the spec? | drift |

Below the diagram is the button **Roll out** (`deploy`): stage 2, then stage 3, for everything at once. When stage 2 fails for one machine (it cannot be created, say), the others still get their software; the run counts
as failed and names the machines it left out.

**More options** keeps the rollout to one part, and the button then says which:

- **Infrastructure only** (`apply`): stage 2. Nothing runs inside the guests.
- **Software only** (`configure`): stage 3 on the running guests. The VMs stay as they are. A physical host has only this
  part, so there **Roll out** does it and there are no more options.

**Check without changing** starts nothing that changes a machine. You pick what is compared:

| Compared | What it does | Where the result is |
|---|---|---|
| **Software on the machines** (`check`) | Stage 3 in check mode, on the machine you picked or on all that run: what would the modules change? Proxmox is not compared. | On the page of the run |
| **Proxmox and software, all machines** (`drift`) | The [drift check](#8-drift-adopt-revert-fix), stage 4: compares Proxmox with the spec, and the software of the machines where that is ticked on their page. Always all machines, so an account limited to some does not have it. | Under **Rollout > Drift** |

The stages that light up are those of the part you used last.

The page itself is the plan: it is read-only until you click the run button. While Proxmox is
not reachable or the plan has an error, the run button of the actions that touch Proxmox
(deploy, apply) is disabled and the page says why; **Software only** and the checks still work. The run's own
page shows the same stage line and lights each stage as the run gets there. **Check drift** is also a
button under **Drift**, the second side of this page. The API behind the page is `GET /api/rollout[?vm=NAME]`.

#### Does it fit?

Before a run fails in Proxmox, stage 2 of the Rollout page and the card **Your machine** / **This machine** in the
editor say what does not fit. These are warnings: they lock no button and stop no run. What holds for several
machines, like the memory of their node, is said once on the Rollout page, with the names of all of them.

| Warning | When |
|---|---|
| **Memory** | The machines that run on the node, with this one, have more memory than the node. Stopped machines do not count. A machine that is not part of the plan counts with what it has now, or with its spec when it is yet to be created. |
| **Disk** | A machine needs more on a storage than is free there; an existing disk counts with what it grows by. On the Rollout page also when only all machines of the plan together need more. |
| **Cores** | A machine has more cores than the node. Proxmox does not start such a VM. |
| **Address** | A new static address belongs to another machine, host, Proxmox guest or node, or something answers on it. |

Only what a plan changes is checked, so a machine that runs as it is gives no warning on a full node. When Proxmox does
not say how large a node or a storage is, the warning says that it is **unknown** whether the machine fits. Two limits:
guests outside Proxer's pool are invisible to its token and missing in the memory of the node, and on a thin storage a
disk that is larger than the free space can still be created; it is a problem once it fills up.

What an apply does for a **new** VM: it clones the newest template of the image (a full clone) to
the target storage, sets CPU, memory, tags, `onboot`, the network, the cloud-init user and the SSH
keys, grows the disk, starts the VM, waits up to 5 minutes for the guest agent to report an
address, and writes the VM ID into the spec.

For an **existing** VM, it changes only the differing fields. Changes to CPU, memory, IP
configuration, user or SSH keys on a running VM take effect **after a reboot**. The plan notes this.

Destructive changes need an explicit tick on the rollout page:

| Plan line | Cause | Needed |
|---|---|---|
| `destroy` | A VM that is tagged `proxer` on Proxmox but is no longer in the spec | **Allow destroying `<names>`**: the tick names the VMs (with their VM IDs) it covers, then a second confirmation that lists each VM, every disk that is deleted with it and its newest backup, and has the name typed (as for a replace; a missing backup does not stop a destroy). This only works with an apply for *all* VMs, not for one. |
| `replace` | The spec names another **image**, another **storage** for the disk, or another **node** than the VM has. An existing VM cannot change these in place: it is destroyed and built again. **All data on its disks is lost.** | **Allow replacing `<names>`**, then a second confirmation that lists each VM, the reason and every disk that is deleted with it; the name of the machine (or "2 machines") has to be typed before it goes on. The run is bound to exactly that: when the plan it makes at its start replaces anything else, it fails before it changes anything |
| `error` | E.g. the disk would shrink, the image is in neither the workspace nor the static templates, or the VM ID belongs to a VM without the `proxer` tag | Fix the spec |
| `unmanaged` | An [imported](#import-vms-that-already-exist-on-proxmox) VM that does not carry the `proxer` tag yet. Not an error: runs skip it. | Nothing, or hand it over on its machine page |

**What a replace does, step by step.** (1) Before anything is touched, Proxer checks that the new
VM can be built: the image has a template and the node exists. If not, the plan shows an error
and the old VM stays. (2) The old VM is stopped and destroyed with its disks, only if it carries
the `proxer` tag and is not a template. (3) A new VM is cloned from the newest template of the
image onto the storage and node of the spec, with the **same VM ID and name**; network cards
keep their MAC address where the spec fixes one (otherwise Proxmox generates a new one, so a DHCP
lease may change). (4) The SSH host key Proxer remembered for the machine
(`.proxer/ssh/known_hosts/<name>-<vmid>`) and its last known address are forgotten, so the
rebuilt guest is accepted. (5) With **Roll out** (`deploy`) the modules then run on the new
guest as on any new machine; after **Infrastructure only** (`apply`) run **Software only**.
Without the tick the VM is left as it is and the run ends as failed ("not replaced"), so a
deploy never configures the old guest with the new spec.

How Proxer knows the image of a VM: it records it on the VM itself, as the Proxmox tag
`proxer-from-<image id>` (next to `proxer`). VMs created before 0.8 get the tag with the next
apply (plan line `update image`, nothing else changes); until then their image counts as unknown
and never causes a replace. A storage only causes a replace when the machine names one: with
the Storage field empty the disk stays where it is, whatever the default storage is now.

### Several machines at once

Tick the boxes in front of the machines, or **Select all**. A bar then offers:

| Button | What it does |
|---|---|
| **Start…**, **Shut down…** | A power action on each, one after the other. |
| **Check for updates…** | Reads the pending updates. Installs nothing. |
| **Roll out software…** | Runs the modules of each machine. |
| **Tags…** | Adds and removes tags on all of them, in one commit. |
| **Remove…** | Takes the VMs and containers among them [out of the spec](#delete-a-machine), one commit each. Nothing is destroyed by that. |

Each one asks first. It names the machines it will work on, and those it leaves out with the reason: a stopped machine
cannot be shut down, a physical host cannot be started. The actions that start something are one run. A machine that fails does not hold
back the others, but the run then counts as failed. **Remove…** is no run: it deletes one spec file after the
other and stops at the first that fails, and says which were removed until then.

Only machines in sight count: when a filter hides a ticked one, the action leaves it alone. An account that is
[limited to some machines](#machine-groups) can tick those it may start runs on, and cannot change tags.

### Power and modules from the list

The menu of a machine's row (three dots) has **Shut down…** and **Reboot…**, or **Start**, and two entries for its software:

| Entry | Run | What it does |
|---|---|---|
| **Check software** | `check` | Reports what the modules would change on this machine. Changes nothing. |
| **Roll out software** | `configure` | Runs the modules on this machine and changes what differs. |

Both start a run and open its log. Viewers see neither. The preview of everything that is not rolled out yet is behind
**Review and roll out** in the [bar with open changes](#changes-not-rolled-out).

A power action is one-off: it does not change the spec. Shut down and Reboot ask first
(the dialog of Shut down also offers **Stop (hard)**). If the spec says *Running* and you shut the machine
down, it then shows "should be running", counts as drift, and the next deploy or apply starts
it again. The dialog therefore offers **Also set `started: false` in the spec** (one commit);
starting a machine whose spec says stopped offers the reverse.

With that box ticked the dialog does two things, the commit and then the run, and reports them
apart. If the spec cannot be saved, no power run starts. If the spec is saved but the run cannot
start (too many runs wait already), the dialog stays open and says so: "Spec saved: it now says
`started: false`" and "Run not started", with a link to the run that is in the way. The list
already shows the new desired state. **Shut down again** then starts only the run; the spec is
not saved a second time.

When another run is in the way, a new one waits for it (see [The Jobs page](#the-jobs-page)). Only when 20 runs
wait already it cannot start; the message then names the run in the way and links to it
("Another job is still running: drift. Open that run").

**Configure** without a target (from the CLI or a schedule) only runs on VMs that are marked
*Running* and have modules.

### Change a machine

Open it, change something, and click **Save & commit**. Then click **Review rollout**, which appears
as soon as there is something to roll out: the
rollout page shows the effect, and **Roll out** carries it out.

Three fields behave differently once the VM exists on Proxmox, and the editor says so next to
each:

| Field | On an existing VM |
|---|---|
| VM ID | Locked. Another ID would create a second VM on the next apply and leave the old one behind as an orphan. |
| Image, Storage, Node | **Replace the VM**: it is destroyed and built again from the image (see [the plan table](#rollout-plan-apply-configure-deploy)). The editor warns in red as soon as the edited values mean a replace, asks before saving, and keeps the warning while the replace is pending. Nothing happens to the VM until an apply or deploy runs with the "Allow replacing" tick; back up its data first. To keep the VM, set the value back or **Adopt** it from the drift list. |

### Rename a machine

**Rename…** in the menu of a machine or on its page gives a VM, a container or a physical host another name. It happens
in two steps:

1. **In Proxer, one commit:** the file of the machine, the jobs, apps, connections, certificates and the baseline that
   name it, its secrets with their approvals, the machine groups, and what Proxer remembers of it (drift, updates,
   service checks, backups). Its older runs keep the old
   name in their title; started again, they work on the renamed machine.
2. **The run `vm-rename`:** the VM or container gets the new name on Proxmox, and the DNS records made from the name
   move along. When a record that Proxer does not own has the new name already, the run fails and the old record stays,
   so the machine can still be reached by its old name.

If something cuts the rename off, nothing has to be repaired: start the same rename again, or restart Proxer, and it
goes on where it stopped. Until then Proxer changes nothing else and starts no run, so that no new machine can take one
of the two names. When only the run failed, start it again from its page.

What to expect:

- The **host name inside** a VM or container changes when it restarts. A physical host keeps its own host name.
- **Programs that go by the host name** see a new machine: `restic-backup` starts a new series of backups, and a
  monitoring system may list the machine twice. Backups by Proxmox go by the VM ID and are not affected.
- **Free text is left alone**, such as an address typed into a module input or a URL in a job. When the old name
  still stands in one, the dialog lists the places.
- A rename has to wait until no run is going, and is only for accounts that reach every machine.

### Import VMs that already exist on Proxmox

**Machines > Import from Proxmox** (operator or admin) takes VMs and containers that were made by hand, or by
another tool, into the spec:

1. **Pick.** The list shows every VM Proxmox shows to Proxer's API token (templates left out).
   When one is missing, Proxer sees [its own pool only](#machines-that-are-not-in-proxer). VMs that are already in
   the spec, matched by VM ID, are folded under "N in Proxer already" and cannot be picked; neither can Proxer's own container.
2. **Review.** For each VM the preview shows what would be written: VM ID, name, node, cores,
   memory, boot disk (size and storage), every network card (bridge, VLAN, MAC, address), user,
   SSH keys, tags, running state. Below it, what a spec **cannot hold or what is missing**: extra
   disks, passthrough and other hardware, no cloud-init drive, no guest agent, an unknown image,
   tags the spec does not accept. And **conflicts**, which block the import: the name or VM ID is
   already used in the spec, the name is not a valid machine name (type another one; Proxer
   suggests one), a MAC or static address of another machine, no boot disk or network card.
   For a container: volumes are taken over, bind mounts, devices and other features are only listed.
3. **Confirm.** Proxer writes `vms/<name>.yaml` for each VM in one commit, with `imported: true`
   and the VM ID. All or nothing: with a conflict in any picked VM, nothing is written.

**The import changes nothing on Proxmox**, and afterwards the VM is still not Proxer's: the
engine only touches VMs that carry the `proxer` tag. An imported VM without it shows as
`unmanaged` ("not managed: tag missing") in the plan; apply, deploy, configure, updates, power
and destroy leave it alone and do not fail because of it. To hand it over, an **admin** opens the
machine and chooses **Let Proxer manage this VM…** (operators can import, but not widen what
Proxer may change or destroy). The machine has to be in Proxer's pool for that: add it in Proxmox under
Datacenter > Pools > proxer > Members, which changes nothing on it. The hand-over adds the `proxer` tag on Proxmox (one more
confirmation, nothing else changes); a container gets `proxer-ct` as well. From then on the plan compares the VM with its spec and an
apply changes it like any other machine: typically it adds Proxer's SSH key to the cloud-init
keys and removes tags the spec does not list. Review the plan first. The key reaches the guest at
its next boot, so **reboot the VM once** before you configure software on it; cloud-init also
creates new SSH host keys then, which your own SSH client will notice. To take a VM back, remove
the tag in Proxmox. An imported container needs an SSH server and Proxer's public key in
`/root/.ssh/authorized_keys`; the first run then sets up the user. Without a reboot, the **Login script** on the machine's page does
the same.

An imported machine stays marked `imported: true`. Proxer did not build it, so there is no
image to build it from: **it is never replaced**, whatever Image, Storage or Node say (a node
that differs is a plan error; adopt it). Baseline modules are switched off for it (`baseline:
false`); switch them on in the editor once Proxer may configure the guest, which needs Proxer's
SSH key on it. Importing the same VM again is refused: it is already in the spec. Removing an
imported machine from the spec leaves the VM on Proxmox; if it carries the `proxer` tag by then,
the plan lists it as `destroy` like any other VM that left the spec.

### What runs where

**Overview > Map > What runs where** (`#/map/list`) shows every machine with all that Proxer puts on it or points at it, and where each part is
written down, so you know which job to open when you want to change it. From four machines on, each is one line until you open it
(**Open all** opens every one); a search shows what it finds opened:

| Part | What is listed | Where it can come from |
| --- | --- | --- |
| Apps | apps on the machine, also those that only have their database there | the app |
| Software | modules, and the jobs that apply them | the machine, the baseline, an app, or a job with its own module list |
| DNS records | names that lead to the machine, aliases included | a job, an app, or the DNS connection |
| Proxy hosts | domains a reverse proxy forwards to it | a job, an app, or the proxy connection |
| NAS folders | NFS shares the machine may mount | a job, or the NAS connection |
| Backup | the newest backup and the jobs that make one | jobs with a `vm-backup` step |
| Other jobs | everything else that works on it, such as updates | jobs |

**Not about a machine** below holds records, proxy hosts and folders that lead to something Proxer has no machine for, such as
a printer. The search looks at everything: a domain, an app, a module or a job.

The page shows what the workspace wants. Whether it is so already is on the page of each part (Rollout, DNS records, Proxy,
Storage); only the time of the newest backup is read from Proxmox. A machine is found by its address, so an entry with an address Proxer does not know
stands below. The same list is `GET /api/what-runs` (`?machine=` for one of them); the backups come from
`GET /api/backups`.

### What depends on a machine, module or job

The page of a module names the machines it is on right under its title.

The pages of a machine, a module and a job have a card **References** with two linked lists. **Used by**:
which jobs reach a machine (by name, by tag or because they run on every machine), which DNS and proxy
connections point to it, who uses a module, which certificate starts a job. **Uses**: the modules, image,
machines, connections and secrets it needs itself. A reference that leads nowhere, for example a
job that names a removed machine, is red and says "not found". Secrets appear by name, never with a value.

The lists are read from the workspace each time, so they follow every change. Things your
account may not see are left out. When you remove a machine or a module, the question shows what still uses it.

### Delete a machine

1. Take it out of the spec: **Remove…** in the menu of its row on the Machines page, **Remove…** in the bar for
   several ticked machines, or **Remove** in its editor. The question names what still uses the machine. This only
   removes the file from the spec, and the VM keeps running on Proxmox. It is no longer on the Machines page.
2. Open the **Rollout** page (**Review rollout** in the dialog; the editor takes you there). It says that the VM
   still exists, stage 2 shows `destroy <name>` with its disks and its newest backup, and **Infrastructure only** is
   chosen under **More options**, so the run destroys the machine and runs no software on the others.
   Tick **Allow destroying…**, click **Roll out: infrastructure only** and confirm the list of what is deleted.
   Proxer stops the VM and deletes it including its disks.

To keep the VM but stop managing it, remove the `proxer` tag in Proxmox before step 2.

### Optimization: does a machine have the right size?

**Machines > Optimization** compares what every VM and container has with what it used in the last 30 days, and suggests
a better size where there is one. The small charts show the highest load over that time; their full height is what the
machine has today, the dashed line is the suggested size. The machines whose size fits are folded at the end, with their
number; one that is not known yet stays in sight.

Tick what you want and press **Take over**. That saves the new sizes in one commit. They count after the next rollout,
and a VM needs a restart for it. A container takes a new size while it runs.

**Where the numbers come from**

- **CPU:** from the history Proxmox keeps anyway, so it is there at once.
- **Memory of a VM:** Proxmox counts the file cache of the guest as used memory, and a VM that reads many files looks
  full although it is not. So Proxer asks each VM itself every 15 minutes over SSH how much it really needs
  (`MemAvailable`) and keeps the highest value of every six hours for a month. Until there is a week of these values,
  a VM only gets a suggestion for its memory when the number of Proxmox is low even with the cache.
- **Memory of a container:** Proxmox leaves the cache out there, so its history is good enough.

**When something is suggested**

| Suggestion | When |
|---|---|
| Less memory | The highest use in 30 days plus 30% and 256 MB is at most three quarters of what it has, and 512 MB or more become free |
| More memory | It was over 90% full more than once, or a program was ended because the memory was full |
| Fewer CPU | The highest minutes need fewer cores, with a fifth to spare. Never below 2: cores that idle cost next to nothing |
| More CPU | The cores are over 80% busy for a tenth of the time. Never more than the node has |

Nothing becomes smaller before a week of running time. An app or a module that asks for a minimum (the size its
template names, for example) is never given less, and the page says so. When a program was ended for want of memory,
the memory is not reduced.

An appliance has no login for Proxer, so only the number of Proxmox counts there. Physical hosts are not on the page.
On Proxmox VE 8 the history is coarser (steps of 12 hours instead of 30 minutes), which makes the suggestions for the CPU
more careful. What a machine needs only once a year is not in the last 30 days: you know that better than Proxer.

### Updates: packages and containers

The **Updates** page shows, per machine, what could be updated. Proxer reads it over the same
SSH connection it uses for modules; nothing is installed on the guests for this.

**What is to do comes first.** The card on top lists the machines where something is pending, or where the check failed or
could not read everything. The most urgent ones are at the top: failed checks and security updates, then reboots, then other
updates. Below it, folded with their number, are the machines that are **up to date** and those that were **not checked**
(with the reason). Each row has only the buttons that apply to it: **Reboot…** when it needs one, **Update…** when something
can be installed. The rest is in its menu (three dots).

Below the machines, the **Hub** card lists the modules and images of the workspace that have a
newer version in the hub: the version here, the version there and the state (hub or modified). It is folded while there is
nothing new, and so is the card of the NAS.
**Review & update…** opens the same preview with the diff as on the Modules and Images pages;
**Check the hub** reads the hub again now. See [The hub](#the-hub-install-update-remove).

- **apt:** Proxer runs `apt-get update` and a *simulated* `apt-get upgrade --with-new-pkgs`, so
  the list is exactly what an update would install: package, installed version, candidate
  version and the pocket it comes from. Packages from a `-security` pocket get a red
  **security** badge. Packages apt holds back (phased Ubuntu updates, or upgrades that would
  remove something) are listed separately. **Reboot needed** comes from
  `/var/run/reboot-required`, with the packages that asked for it, or from a kernel that is newer than the
  running one (Debian does not write that file by itself). When a package mirror does not answer, the check says so
  instead of comparing with the old package lists.
- **Docker** (only if docker is installed): every running container with its image, grouped by
  compose project. For each image tag Proxer asks the registry for the current digest
  (`docker buildx imagetools inspect`) and compares it with the local image. Nothing is pulled.
  States: *up to date*, *update available*, *newer image pulled* (the tag was already pulled but
  the container still runs the old image), *pinned* (by digest), *local build*, and *unknown*
  (the registry could not be asked, e.g. a Docker Hub rate limit or a private registry).
- **Newer versions of fixed tags:** an image like `immich-server:v4.0.1` never changes, so Proxer also
  reads the list of tags from the registry and shows higher versions of the same kind: the newest with
  the same first number, and the newest of all marked *(major)*. See
  [Take over a newer image version](#take-over-a-newer-image-version).

Beside the title are the sums over all machines: how many were checked, and what is pending of packages, security updates,
reboots, outdated container images and newer image versions. A pending sum of zero is left out. Click a sum to see only the
machines it is about, click it again to see all. A machine whose package list,
Docker or image registry could not be read counts as *checked only in part*. Click a row for the details. The rows of the
Machines page show the same data as a small badge (`↑ 12 updates`, red when security updates are
among them); a reboot stands there as `reboot needed`.

**Check all for updates** (or **Check for updates** in the menu of a row) starts an `updates` run. If that
run fails or is cancelled, the page says so and links to it. If the page cannot reach Proxer while
the run is in progress, it keeps the run and its link, shows **connection lost, retrying…**, asks
again with a growing pause (2 seconds up to 30) and reloads the results once the run has ended; the
run itself is not affected and no second one is started. Only VMs that are in the
spec, created, started and running on Proxmox, and have an address are checked; the others are
listed as skipped with the reason. The result is kept in `.proxer/updates.json` (not in git).

**Update…** opens a dialog for one machine:

- **apt packages:** `apt-get upgrade --with-new-pkgs`, non-interactive (`DEBIAN_FRONTEND=
  noninteractive`, `NEEDRESTART_MODE=a`, keep changed config files). New dependencies such as a
  new kernel are installed, but nothing is removed, unlike `dist-upgrade`.
- **Docker compose stacks**, each on its own: `docker compose pull` and `docker compose up -d
  --remove-orphans` in the stack's directory, then optionally `docker image prune -f`.
  Containers outside a compose stack are shown but not updated.
- **Reboot if required:** reboots only when `/var/run/reboot-required` exists or a newer kernel waits afterwards, and
  waits up to five minutes for the guest to come back (a physical host: 15 minutes).

This starts an `upgrade` run, which checks the machine again at the end. To update on a
schedule, create a job with an `upgrade` step and a cron schedule (see
[section 9](#9-jobs-pipelines-runs-and-history)); **Checks > Schedules** only lists schedules. An
automatic update check runs every 6 hours on a new installation (an instance that exists keeps
what it had, which is off unless it was switched on; the Updates page says so). Change it under **Activity > [Checks](#10-checks-and-schedules)**
(see [below](#known-vulnerabilities)) or schedule a job with an `updates` step.

#### Reboot what needs it

**Reboot…** is on the row of every machine that needs a reboot, and on the note about its kernel under *Linux kernel*. The
dialog says why it is needed. The run installs nothing: it restarts the machine, waits until it is back, and checks it again,
so the note is gone afterwards. A machine you name this way restarts in any case, also without
`/var/run/reboot-required` (job option `force_reboot`). It counts as restarted only when it answers with a new boot ID.

**Reboot all…** is there when at least two machines need it. They restart one after the other like in a
[staged update](#staged-updates): the one you pick first, then each once the services of the one before are up again. Only
the machines the dialog lists are in it, and one that no longer needs a reboot by then is left running.

**A physical host is only ever rebooted on its own.** Everything on it goes down with it; on a Proxmox host that is every VM
and container, and only those set to start at boot come back by themselves. Runs over several machines (**Update all…**,
**Reboot all…**, `all`, `machines`, `pilot`) therefore update a host and leave its reboot to you; the log says so. A job step
without a pilot takes its machines one by one, so there *reboot if required* also counts for a host in its scope. When Proxer
runs on that host, it goes down too: the run ends as interrupted, and you check the host for updates again once Proxer is back.

#### Take over a newer image version

**Take over…** next to a newer version opens a dialog that shows which images change from which
version to which, and where: Proxer writes the version to the place in the workspace the image comes
from.

| The image comes from | What is saved | The run that follows |
| --- | --- | --- |
| an app | `images` in `apps/<id>.yaml`, a version of its own for this app; it counts until the app's version from the hub has the same or a higher one | installs the app again |
| a module of the machine (compose file, its `.env`, or an image field) | only the tag in that input; comments and everything else stay | configures the machine |
| a job step | the same, in the job | runs the job, on every machine it is for; the backup covers all of them |

Images of the same stack that come from the same publisher in the same version, such as the server
and the machine learning part of Immich, move together. **Back up … first** is ticked: when the backup
fails, nothing is updated. It needs a [backup server](#21-backups-of-the-machines); the dialog says when there is none.
Proxmox cannot back up a physical host, so do that yourself. Read the release notes before
you start, above all for a major version: Proxer does not know them.

After the run the version is gone from the list; the registries are asked again with the next check for updates.

Not offered: a new major version of a database (PostgreSQL, MariaDB, MySQL, MongoDB; its data has to
be moved), images pinned by digest, and tags without a version such as `latest`. A version set in the
baseline is changed under **Modules > Baseline**, because every machine gets it. Proxer asks the registries
itself, without a login, over HTTPS, at most every six hours per image. The registry may be in your own network, but it
cannot send Proxer to another address in there. For an image of a private registry the
page says that newer versions are not known.

#### Staged updates

**Update all…** updates every running machine in one run, but not all at once: a package that
breaks something should hit one machine, not all of them. You pick a **pilot machine** (one whose
failure hurts least; only machines the last check reached are offered) and a time limit for the
health check.

1. The pilot is updated and checked again.
2. Proxer asks the pilot every 5 seconds whether its services are up, until two answers in a row
   are clean or the time limit (default 120 seconds) is over. Clean means: the system has finished
   starting, no systemd unit failed or keeps restarting that was fine before the update, and every
   container that ran before runs again and is not `unhealthy`, and every
   [service check](#service-checks-does-it-really-answer) that was good before is good again. Units that had failed before the
   update do not count.
3. Only when the pilot is healthy do the other machines follow, in the order of the spec, one at
   a time and each with the same check. Each machine is updated at most once per run.
4. The first machine whose update or health check fails stops the run. The run ends as failed, the
   machines after it are not touched, and the run page names them.

The run page shows a **Staged update** card with one line per machine: *healthy*, *failed* with
what was wrong, *not updated*, or *waiting*. **Cancel** stops the run before the next machine; a
health check in progress stops asking. After a stopped run, fix or roll back the machine that failed
and start **Update all…** again: machines that are already up to date have nothing left to install.

With **Reboot if required** the machine reboots before its health check, and the check waits for it
to come back. Without it, a new kernel or library is installed but not running yet, so the check
only sees what was running before; the card says *a reboot is still due* for such a machine. If the
pilot is not running or cannot be reached when the run starts, no machine is updated.

In a job, an `upgrade` step becomes staged when you fill in **Pilot machine** in the step editor
(options `pilot` and `health_timeout`). The host scope of the step picks the machines, and the pilot
has to be one of them. The pipeline shows the pilot as failed and the machines that were left alone
as skipped. `pilot` can be a `${param}` of the job.

### Known vulnerabilities

The same `updates` run also scans every checked machine for **known vulnerabilities** (turn it
off with the job option `vulns: false`):

1. Over SSH Proxer reads the installed packages (`dpkg-query`, with their source package, or
   `apk` on Alpine) and, for every image a running container uses, the same list inside one of
   its containers (`docker exec`). Images without a shell or package database (distroless,
   scratch) are listed as not scannable. Nothing is installed on the guest.
2. Proxer matches the lists against [OSV.dev](https://osv.dev), the open database that collects
   the Debian, Ubuntu and Alpine security trackers. Only package names and versions leave the
   container, nothing else. Advisory details are cached for a day in `.proxer/osv/`.
3. Each finding gets a severity (Ubuntu's priority or Debian's "unimportant", else the CVSS v3 score, else Debian's
   urgency) and a fix state:

| Fix state | Meaning | What to do |
|---|---|---|
| **update available** | The distribution fixed it and apt offers the fixed version now | Install it (below) |
| **fix released, not installable yet** | Fixed upstream, but not in your mirror yet (or a phased update) | Wait for the next check |
| **no fix yet** | The distribution has not fixed it | Nothing, or remove the package |
| **newer image available** | The image's tag has a newer image in the registry | Update its compose stack |
| **fixed upstream, image not rebuilt yet** | The image's base has a fix, but the publisher has not rebuilt the image | Wait, or use another tag |
| **reboot needed** | A kernel with the fix is installed, the old one still runs | [Reboot the machine](#reboot-what-needs-it) |

**The Linux kernel is judged on its own.** A kernel is never upgraded in place: a fix arrives as a
new kernel package that the kernel meta package (`linux-image-generic`, `linux-image-virtual`,
`linux-image-amd64`, `linux-image-cloud-amd64`, ...) pulls in, and it counts after a reboot. Old kernels stay installed next
to the running one. So Proxer only reports the kernel that is running (`uname -r`), once per
advisory, and calls a finding *update available* when the meta package would install a kernel
that has the fix; the proposed update then upgrades the meta package. A machine without a meta
package gets a note, because it never receives a new kernel by itself. Packages that are only the kernel's
headers (`linux-libc-dev`, `linux-headers-...`) do not count on a machine. `summary.kernel` in the API is the number of
kernel findings.

A kernel that is no package of the distribution, such as the one of Proxmox VE or one you built, is **not assessed**
(`kernel.assessed: false`): Proxer does not know its vulnerabilities, which is not the same as having none.

**Automatic checks and alerts.** *Activity › Checks* sets how often Proxer runs the
update and vulnerability check by itself (`updates_interval_hours`; the installer sets 6 for a new
installation, an older instance keeps its value, off unless it was changed; it shows up
under *Checks › Schedules*), *Settings › Notifications › New vulnerabilities* from which severity on new findings are
told (`alerts.min_severity`). After a check, one
message to every [channel](#notifications) with the event **New vulnerabilities** lists per machine the findings at the chosen severity or worse that the last scan of that
machine did not have (`new` in the report); kernel advisories without a fix are left out of the
message. The first scan of a machine reports everything it
finds. A message that cannot be sent never fails the check.

While the automatic check is off, an admin finds **Check every 6 hours** on the Updates page: it switches the check on and
starts one. While it is on, the page says how often it runs and when the next one is due. An open Updates page shows the
result of a check that ran in the background without a reload, within seconds after the run has ended. A check only looks:
nothing is installed by it.

On the Updates page the numbers stand in columns by severity: critical, high, medium, and everything lower together
(point at that number for its parts). An amber lamp means that you can do something, a hollow ring that only waiting
helps. A click on a row shows the single advisories.

- **Known vulnerabilities** has the totals for packages and images. Click one to filter the findings.
- **Proposed updates** has one row per machine with an update that closes vulnerabilities. Opened, it lists each update:
  package, installed → fixed version, the CVEs, and the module that installed the package.
- **Linux kernel** has one row for all machines that run the same kernel with the same result, and says what to do: install the
  new kernel, reboot into it, or wait for a fix.
- **Findings** lists the packages, with filters. The same version with the same findings on several machines is one row.

**Install N fixes…** opens a
confirmation for one machine; nothing is installed before that. It starts an `upgrade` job that
upgrades only the chosen packages (`apt-get install --only-upgrade …`, job option `packages`) and
the chosen compose stacks, optionally reboots, and then checks and scans the machine again. The
result is kept in `.proxer/vulns.json`; the API is `GET /api/vulns[?severity=high&fixable=true]`.

---

## 7. Modules

Modules configure the inside of a guest. They are installed from the **hub** or written in the
workspace. The **Modules** page has two tabs: **In the workspace** (what you have) and **Hub**
(what you can install, see [below](#the-hub-install-update-remove)); the Hub tab carries a badge
with the number of updates. *In the workspace* gives an overview first:

- Beside the title: how many modules are in use, have an update, or are invalid or drift on a machine. A click shows only those.
- The **Baseline** line: the modules every machine gets, in their order (see below).
- One row with the search (name, description, input keys), what to show (*In use*, *Unused*, *Baseline*,
  *Own*, *Modified*, *Update available*, *Needs attention*, each with its number; what has none is left out) and the category.
- Three views:
  - **Catalog**: compact cards grouped by category. Each card shows the icon, name and id, a
    one-line description, how many machines use it, where it comes from (**hub**, **modified** or **own
    module**), **update x.y.z** when the hub has a newer version, baseline, invalid or drift badges, its ports, and what it needs or
    conflicts with. One line says what it sets up: the software it installs, the services it runs, how many files it writes.
  - **By machine**: a row per machine, a column per module in use. **B** = the module
    comes from the baseline, a dot = the machine lists it itself (blue when that replaces the
    baseline's values), the small number = values set (not defaults), an amber ring = drift,
    **!** = invalid or a required value is missing. Hover a cell for its values.
  - **Dependencies**: a map; modules on the left run first, arrows point to what a module needs,
    dashed red arcs mark conflicts.

Click a module for its page. A bar at the top jumps to its sections:

- **What it does**: the description, then everything the module changes on a machine: packages, containers, services, users,
  files, folders, package sources, commands and ports, each by name. *Only if …* names the input a thing depends on, and a
  name with a dashed line under it is set per machine. The list is read from the steps, so it is never out of date. What a
  command does cannot be read that way: it is listed by its name, with a link to its step. Below are the notes and the homepage.
- **Steps**: every step in its order as a sentence, with its condition. Click one to see what is checked before anything is
  changed, its parameters, the command, the template or the content of the file (as written in the module; values are not
  filled in, secrets are never shown), the inputs it reads and the handler it calls. Commands that run every time are marked.
  *At the end* lists the handlers.
- **Inputs**: a table with label and key, type, default and the rules (required, options,
  min/max, pattern), and the steps and service checks that read it. The copy button next to a key copies `{{ inputs.<key> }}` for templates.
- **Values on machines**: every input in rows, the default, the baseline and each machine that
  runs the module in columns, coloured by where the value comes from. A column header leads to
  the machine or the baseline, where you change it.
- **Files**: `module.yaml`, templates and files (folded in).
- On the side: category, systems, run order, version, source, ports, dependencies, and the
  machines that use it (shield = from the baseline, amber = drift).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/module-page-dark.png">
  <img src="screenshots/module-page-light.png" alt="The page of a module: what it does on the machine, and its steps with one opened">
</picture>

The same list is behind **What it does on the machine** wherever you pick a module: on the *Modules* tab of a machine and in
the baseline editor.

`#/modules/~baseline` opens the baseline editor directly (the Variables page links there).

### The hub: install, update, remove

The hub is the public catalog Proxer installs modules, apps and images from
([hub.md](hub.md) has the details). **Modules → Hub** shows the modules; apps are under
[Apps](#apps-finished-applications), images under [Images](#images-from-the-hub):

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/modules-hub-dark.png">
  <img src="screenshots/modules-hub-light.png" alt="The Hub tab of the Modules page: search, categories and the modules of the hub">
</picture>

- The line at the top names each hub and when it was last read. When a hub cannot be reached,
  Proxer shows what it read last, or the snapshot it carries, and says so. **Refresh** reads it now.
- **Several modules at once**, when the hub has some that belong together: **Install … parts…** lists what is missing and
  installs it. Tick *Put them into the baseline* there to give them to every machine.
- When the search finds an app, a line leads to the page Apps.
- The search, the choice *Not installed*, *In the workspace* or *Update available*, and the category
  narrow the list.  A card shows the newest version, the version in the workspace with
  its label, and what the module needs. A module that needs a newer Proxer says so and cannot be
  installed.

**Preview & install** opens a version before anything is written:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/hub-install-dark.png">
  <img src="screenshots/hub-install-light.png" alt="The preview of a hub module: what it does on a machine">
</picture>

- **What it does**: what the module would change on a machine, as on [its page](#7-modules).
- **Steps**: the steps in order; click one for its check, its parameters and its code.
- **Commands on guests**: every shell line of its command steps, as written. They run as root
  on the machines that use the module.
- **Files**: the files it writes to `modules/<id>/`.
- When the module needs others that are missing, the dialog names them; they are installed too.
- With several versions in the hub, a select at the top switches between them.

After the install the page offers the next step: **Add to a machine…** lists the machines (one that runs
the module already and an appliance cannot be picked) and opens the editor of the one you choose on its
modules, with the new module ticked. Fill in its values and save there; nothing is saved before that, and
the next rollout installs it. The same button is the main action on the page of a module.

**Install** writes the module and commits it. Nothing happens on a machine until a machine (or
the baseline) lists the module and you roll out.

**Labels.** Every module in the workspace carries one:

| Label | Meaning |
|---|---|
| **hub** | from the hub, unchanged |
| **modified** | from the hub, changed here (you edited it) |
| **own module** | written in this workspace |

**Updates.** A module with a newer version in the hub shows **update x.y.z** on its card, the
Modules page says how many there are, and the Updates page lists them. **Update to x.y.z…** (on
the module's page, the hub card or the Updates page) opens the preview on the tab **Changes**:
the diff of every file from your version to the new one.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/hub-update-dark.png">
  <img src="screenshots/hub-update-light.png" alt="The update of a modified module: the diff and the choice between the new version and yours">
</picture>

For a module with the label *hub* the button updates it. For a *modified* module you choose first:
**Take the new version** (the files become the hub's; your changes are dropped but stay in the
git history) or **Keep mine** (no file changes; the module only counts as the new version, so the
hint goes away). An own module has no updates.
A *modified* module that is at the hub's version already can be put back: open it in the hub,
look at *Changes*, and **Drop my changes** makes the files the hub's again.

**Remove** (on the module's page) deletes the module from the workspace. While a machine, a
physical host, the baseline, a job or an image's *New machines* defaults still names it, the
dialog lists where it is used instead of removing it, by kind and name (machine, host, baseline,
job, image), each with a link. What a module set up on a machine stays.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/hub-remove-dark.png">
  <img src="screenshots/hub-remove-light.png" alt="Remove refused: the dialog lists the machines that still use the module">
</picture>

**Upload archive** (Hub tab) installs a module from a `.tar.gz` on your computer, in the form the
hub publishes: one folder named like the module with `module.yaml` and, if needed, `README.md`,
`templates/` and `files/`. Proxer checks the archive before it writes anything. When a module
with that id exists, the dialog asks before it replaces it.

**Features that need a module.** Some features work through a module: certificates on a machine
(`ssl`), data disks (`disks`) and the import of Docker Compose stacks found on a physical host
(`compose-app`). When that module is not in the workspace, the place where you use the feature
says so and offers **Install from the hub…**, with the same preview as on the Hub tab. The hint
is on the certificate's page under *Use it on machines*, in the machine editor under *Data disks*
and in a host's application analysis above the stacks. There the import of stacks stays locked, with
the reason beside the button, until `compose-app` is installed.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/needs-module-dark.png">
  <img src="screenshots/needs-module-light.png" alt="A certificate's page says that the module ssl is missing and offers its install from the hub">
</picture>

### Create and edit modules in the UI

**New module** opens the editor; **Edit source** and **Duplicate** open it for an existing one. Editing
a module from the hub changes your copy in the workspace: it becomes *modified*. Tabs:

| Tab | What you set |
|---|---|
| General | Name, id, description, notes, category, icon, run order, systems, *Needs* and *Conflicts with* (pick other modules), ports, homepage |
| Inputs | The settings a machine fills in: key, type (string, text, int, bool, list, choice, secret), label, default, help, required, and validation (pattern, min/max, options) |
| Steps | The steps in order. *Add step* offers the ten step types; each step gets a form with its parameters, and *Conditions, loop and handlers* for `when`, `loop`, `notify` and `register`. Move, duplicate and delete steps. |
| Handlers | Steps that run once at the end when a notifying step changed something (e.g. reload nginx) |
| Service checks | What has to answer when the module works, see [below](#service-checks-does-it-really-answer) |
| Removal | The steps that take the module off a machine again, see [below](#removing-a-module-from-a-machine) |
| Templates & files | The `templates/*.j2` and `files/*` of the module |
| YAML | The `module.yaml` the form produces. *Edit as YAML* lets you write it by hand; *Apply to form* reads it back, or save it as written (comments are kept). |

The right side shows a live preview, the checks (the same lint as `modules:lint`: unknown step
types and parameters, missing templates, unknown handlers, bad patterns), what the module does on a machine and the run order.
**Save & commit** is only enabled when the module is valid; it writes `modules/<id>/` in the
workspace and commits it. A module that is still used cannot be removed.
When only another module needs it, the dialog warns and leaves the choice to you.

A key that Proxer does not know, at the top of the file, in an input or in a port, is ignored. The checks and the page of the
module show a warning with the key that was probably meant; the module stays valid.

A new module or a duplicate cannot take the id of an existing one; to change a module from the
hub, open it and use **Edit source**. While you edit the YAML by hand, the other tabs
are locked until you apply or discard it, and the checks and Save use exactly that YAML. Save
stays disabled while the checks run and when an input or handler name is used twice. Files the
editor cannot show (binary, larger than 256 KiB, in a subfolder) are listed under *Templates &
files* and kept as they are when you save.

Input values are checked when a machine is saved (pattern, min/max, choice, required) and again
before a run, so a typo in a port or a database name is caught before it reaches a guest.

### Users, and Proxer's own login

**Users** are the accounts of people, and of programs that log in. There is a list in the baseline, for every machine that gets the
baseline, and one on each machine; the same name on the machine wins there. Each has a name, any number of SSH public keys and a tick for
`sudo` without a password. Nobody gets a password: they log in with a key.

- A rollout sets them up on the running machine, without a restart. After a change of the baseline that is
  **Roll out to N machines** on the Modules page.
- A key you take out of the list is taken off the machine with the next rollout. Proxer only ever removes keys it was given
  in this list; a key somebody added by hand stays, and so do the accounts it does not know.
- A user you remove can no longer log in. An account Proxer made is deleted, its home directory stays; one that was there
  before only loses these keys and the right to use `sudo`. When programs of that user are still running, the run fails and says so.
- A machine that leaves the baseline keeps the accounts it has.

**Proxer's own login** is something else: the account `proxer`, with Proxer's key and `sudo`. It is the same on every
machine and cannot be changed, listed as a user or taken away with one. cloud-init creates it on a new VM, the first run on a new
container, the [bootstrap package](#19-physical-hosts) on a physical host.

A machine from before 0.26 may still have another name there. It goes on working. **Move it to proxer** on its page logs in with the
old account, creates `proxer`, tests login and `sudo`, and only then switches; when that fails, everything stays as it was. The old
account stays on the machine. Look first whether a module on it uses the login's name, such as the group of Docker or files in its
home directory: with the next rollout those go to `proxer`.

On an imported VM without Proxer's key, **Login script** on its page downloads what the run cannot do from outside. Run it there once
with `sudo bash`; it holds Proxer's public key and no secret.

The hub module `users` still works, for example for extra groups or another shell. Do not list the same person in both.

### Baseline: what every machine gets

The baseline (`baseline.yaml` in the workspace) is a list of modules, with values, that every
machine gets **before its own modules**. It is empty until you fill it. The setup at the first login
and the button **Add the base setup** on the Modules page install the modules every machine should have and put them in; what the
baseline has already stays as it is. One module per concern: **Disks and file systems**, **QEMU guest agent**, **Timezone**, **APT packages**, **Unattended upgrades**,
**SSH hardening** and **Journal (journald)**. Edit it with **Edit baseline** on the Modules page:
tick modules, set their values, switch the baseline off, or exclude machines. A machine can also
opt out in its editor (Modules tab, *This machine gets the baseline*). When a machine lists a
baseline module itself, the machine's values win, for that module only.

The modules an [app](#apps-finished-applications) brings run on its machine too. The Modules tab of the machine lists them under
**From apps**, by app, with a link to the app: their values are set there, not on the machine. A module that is
ticked on the machine as well runs with the machine's values when it is the same copy (the same module and the
same name of the copy); another copy of the module runs beside it.

After saving, the card says on how many machines the change is not there yet, with **Roll out to N machines**. The
[Rollout page](#rollout-plan-apply-configure-deploy) lets you pick them, and the job template **Roll out the baseline** does it from a
job, by hand or on a schedule. A module that leaves the baseline stays installed on the machines: Proxer takes nothing off by itself.
Remove it on the machine's page if it should go.

Configure, check and guest drift all include the baseline, so a machine without any modules of
its own still gets its base configuration. Nothing configures a guest outside of modules: what a
machine gets is the baseline's list plus its own.

Up to 0.11 the base setup was the single module `base`, and one `router` module did everything a
router does. Both are split up. A workspace from an older version is changed over when Proxer
starts: every list that names `base` (baseline, machines, hosts, the module lists of jobs, the
module defaults of images) gets the modules of the base setup in its place with the old values under their new
names, and a `router` entry becomes `router` plus the modules for what was switched on (DHCP, DNS,
firewall, port forwards). The guests end up configured as before; the change is one commit in the
workspace (History). A module `base` or `router` of your own in `modules/` is left as it is.

### Modules of the hub

Proxer ships no modules itself. They are installed from the hub ([hub.md](hub.md)) into `modules/` of
your workspace, one by one or as a set (`base` is the base setup below, `router` the router modules,
`gitlab` GitLab with a runner, `ai-host` a machine for AI coding projects).
A workspace that was created with Proxer 0.12 or older keeps the modules it uses: the upgrade copies
them into `modules/` once, unchanged. These are the modules of the official hub:

| Module | What it does | Inputs |
|---|---|---|
| `disks` | Sets up the data disks of the machine as its layout says: partition table, partitions, ext4/xfs/swap, fstab entry, mount. Only adds, never formats again. Does nothing without data disks. Part of the set `base`. See [Disks and partitions](#disks-and-partitions). | none (the layout of the machine) |
| `qemu-guest-agent` | The guest agent Proxmox reads addresses through; on dracut guests (Ubuntu 26.04+) no networking in the initramfs. Does nothing on a physical host. Part of the set `base`. | none |
| `timezone` | The machine's timezone. Part of the set `base`. | `timezone` |
| `chrony` | Keeps the clock exact and serves the time to your network (NTP, 123/udp); replaces systemd-timesyncd | `sources`, `nts`, `dhcp_sources`, `allow` (networks, empty = no server), `serve_offline` |
| `apt` | Packages to install and to remove, an APT proxy, extra package sources, recommended packages on or off, optional package upgrade on every run (`upgrade`, off by default: updates are rolled out from the Updates page or an `upgrade` job). Part of the set `base`. | `packages`, `absent`, `upgrade`, `proxy`, `install_recommends`, `sources` |
| `unattended-upgrades` | Daily automatic security updates, optionally all updates, with optional automatic reboot, held-back packages and a mail report. Part of the set `base`. | `enabled`, `all_updates`, `auto_reboot`, `reboot_time`, `remove_unused_kernels`, `remove_unused_dependencies`, `blacklist`, `mail`, `mail_only_on_error` |
| `ssh-hardening` | SSH logins with keys only, no root password login (`/etc/ssh/sshd_config.d/10-proxer.conf`). Part of the set `base`; for everything else about sshd see `ssh`. | `enabled` |
| `journald` | Limits of the systemd journal: size, free space, retention time, storage, compression, forwarding to syslog. Only what is set is written. Part of the set `base`. | `max_use`, `keep_free`, `max_file_size`, `retention`, `storage`, `compress`, `forward_to_syslog` |
| `remove-snap` | Removes snapd from an Ubuntu VM and blocks it in APT. Stops without changing anything when snaps are installed (Ubuntu 22.04 ships LXD as one), until `remove_installed` allows deleting them with their data. | `remove_installed`, `block` |
| `logrotate` | Global logrotate defaults (how often, how many old files, compression) and rotation of your own log files; checked with `logrotate -d` | `frequency`, `rotate`, `compress`, `dateext`, `paths`, `paths_frequency`, `paths_rotate`, `paths_max_size`, `copytruncate` |
| `sudo` | Who may use sudo with or without a password, own sudoers rules and sudo's defaults in `/etc/sudoers.d/60-proxer-sudo`, checked with `visudo` before it is put in place; Proxer's own login always keeps its access | `admins`, `nopasswd_admins`, `rules`, `timestamp_timeout`, `log_commands`, `use_pty`, `passwd_tries` |
| `firewall` | ufw: deny incoming except SSH and the listed ports, optionally only from one network | `allow` (e.g. 80/tcp), `allow_from` (CIDR) |
| `docker` | Docker Engine and the compose plugin from the official repository, with log rotation | `users` (empty = the machine's user), `log_rotation`, `log_max_size`, `log_max_files` |
| `compose-app` | One Docker Compose stack in `/opt/stacks/<name>`; checks that all services run. Needs `docker`. | `name`, `compose` (compose.yaml), `env` (.env file, in git), `env_secret` (vault entry of kind text holding the .env with passwords), `check_url` (page that must answer) |
| `container` | One container with `docker run`, no compose file; recreated when an input changes, started when it is not running. Needs `docker`. | `name`, `image`, `ports`, `volumes`, `env`, `restart`, `check_url` (page that must answer) |
| `nginx` | Nginx with a static site or a reverse proxy (with WebSocket support). Conflicts with `apache`. | `server_name`, `proxy_pass`, `max_body_size` |
| `apache` | Apache with a static site or a reverse proxy. Conflicts with `nginx`. | `server_name`, `proxy_pass` |
| `caddy` | Caddy as reverse proxy or static web server, one `name = target` per line, with automatic HTTPS (Let's Encrypt), its own authority for internal names, or a certificate of the `ssl` module; checked with `caddy validate` before it is used. Conflicts with `nginx` and `apache`. | `sites`, `https` (public, internal, files, off), `email`, `cert_path`, `key_path`, `insecure_targets`, `compress`, `extra` |
| `postgresql` | PostgreSQL with one database and its owner | `db_name`, `db_user`, `db_password` (secret), `listen_all`, `allow_from` |
| `mariadb` | MariaDB with one database and user. Conflicts with `mysql`. | `db_name`, `db_user`, `db_password` (secret, required), `listen_all` |
| `mysql` | MySQL (LTS) from the official MySQL repository with one database and user, amd64 only. Conflicts with `mariadb`. | `release`, `db_name`, `db_user`, `db_password` (secret, required), `listen_all` |
| `postgresql-database` | A database and its user for an app on a PostgreSQL server that is there already; Proxer adds it for apps | `name`, `password` (secret, required), `client`, `container`, `port`, `extensions`, `min_version` |
| `mysql-database` | The same on a MariaDB or MySQL server | `name`, `password` (secret, required), `client`, `container`, `port`, `min_version` |
| `proxmox-backup-server` | Proxmox Backup Server with a datastore on an NFS share, for a Debian 13 machine of its own; set up from the Backups page | `datastore`, `nfs`, `password` (secret, required), `storage_password` (secret, required), `subscription` |
| `database-dumps` | Finds every PostgreSQL, MariaDB and MySQL server of the machine and of its running Docker containers and dumps each database once a day into `/var/backups/databases` | `time`, `keep_days`, `directory`, `containers`, `exclude` |
| `restic-backup` | Encrypted daily backup of folders (the dumps included) to a NAS folder, S3, SFTP or a REST server, with retention and a weekly check | `repository`, `password` (secret, required), `access_key`, `secret_key` (secret), `paths`, `exclude`, `time`, `keep_daily`, `keep_weekly`, `keep_monthly`, `check`, `allow_local` |
| `node-exporter` | Prometheus node exporter for host metrics, port 9100 | `port`, `listen_address`, `collectors`, `disabled_collectors`, `extra_args` |
| `postgres-exporter` | Prometheus metrics of the PostgreSQL on the same machine, port 9187. Needs `postgresql`. | `port`, `listen_address`, `extra_args` |
| `mysql-exporter` | Prometheus metrics of the MariaDB or MySQL on the same machine, port 9104 | `port`, `listen_address`, `socket`, `table_sizes`, `extra_args` |
| `cadvisor` | Prometheus metrics of every Docker container (cAdvisor), port 9338. Needs `docker`. | `port`, `listen_address`, `version`, `interval` |
| `prometheus` | Prometheus server from the distribution: scrape targets, retention, alertmanagers, rule files; the configuration is checked with `promtool` before Prometheus restarts | `port`, `listen_address`, `external_url`, `retention`, `retention_size`, `scrape_interval`, `scrape_self`, `node_targets`, `jobs`, `alertmanagers`, `rule_files`, `extra_scrape_configs` |
| `grafana` | Grafana from the official Grafana repository, with an optional Prometheus data source and plugins | `edition`, `port`, `listen_address`, `domain`, `root_url`, `admin_user`, `admin_password` (secret, first start only), `allow_sign_up`, `anonymous`, `prometheus_url`, `plugins` |
| `router` | IPv4 forwarding and NAT between two network cards (WAN = net0, LAN = net1), nftables table `inet proxer_router`. See [Router](#a-router-between-an-internal-bridge-and-your-network). | `wan`, `lan`, `nat` |
| `dhcp-server` | DHCP server on one network of the machine (dnsmasq), e.g. the LAN of a router: range, lease time, gateway, DNS servers, static leases | `interface`, `start`, `end`, `lease`, `gateway`, `dns`, `static_leases` |
| `dns-forwarder` | Caching DNS forwarder on one network of the machine (dnsmasq), with a local domain for the names of DHCP clients | `interface`, `upstream`, `local_domain`, `cache_size` |
| `router-firewall` | Firewall of a router (nftables table `inet proxer_router_fw`): forwarding dropped except LAN to WAN, replies, port forwards and allowed networks; the router's own ports limited. Needs `router`. | `wan`, `lan`, `trust_lan`, `input_allow`, `allow_from_wan` |
| `port-forward` | Port forwards from the WAN to machines in the LAN (nftables table `inet proxer_portfwd`). Needs `router`. | `wan`, `lan`, `forwards` (`8080/tcp=10.10.0.10:80`) |
| `nfs` | Mounts NFS shares through /etc/fstab (optionally as systemd automounts); `remove` unmounts and deletes entries | `name`, `mounts` (one `server:/export /mnt/point [options]` per line), `options`, `version`, `automount`, `idle_timeout`, `remove` |
| `syncthing` | Syncthing as the service of one account: folders in step with your other devices, for example the [notes for Obsidian](#keep-the-notes-in-a-vault-on-a-machine) | `user`, `folders`, `devices` (`name=device ID`), `internet`, `ignore`, `web_on_network`, `web_port`, `web_user`, `web_password` |
| `ssl` | A TLS certificate from the secret store (certificate, chain, private key 0600) at paths you choose; reloads or restarts the services that use it when a file changed. See [Certificates](#certificates). | `certificate`, `private_key`, `chain` (secret references), `fullchain_path`, `key_path`, `cert_path`, `chain_path`, `owner`, `group`, `key_mode`, `cert_mode`, `reload`, `restart`, `command` |
| `ssh` | OpenSSH server settings in a drop-in that wins over the others, checked with `sshd -t` before it is used; never locks Proxer out | `port` (+ `confirm_port`), `password_auth`, `pubkey_only`, `permit_root_login`, `allow_users`, `allow_groups`, forwarding toggles, `modern_crypto`, `banner`, `authorized_keys` |
| `motd` | Removes the vendor login message and installs a fast, colourful status screen (system, storage, network, updates, reboot, Docker, last login, Proxer modules) | `banner`, `banner_text`, `colors`, `accent`, `compact`, `message`, `show_docker`, `disable_vendor` |
| `users` | Login users with SSH keys, groups and optional sudo; deletes the accounts you list as removed (their home directories stay) | `users`, `ssh_keys`, `sudo`, `groups`, `shell`, `absent` |
| `zsh` | zsh with autosuggestions, syntax highlighting, fzf and a fast git-aware prompt for every user; good for the baseline | `users`, `prompt`, `fzf`, `starship`, `history_size`, `aliases`, `extra_aliases`, `extra` |
| `claude-code` | Claude Code from Anthropic's apt repository; every user signs in once with `claude` | `channel`, `settings` (managed settings, JSON) |
| `codex` | OpenAI's Codex for every user of the machine, with daily updates; every user signs in once with `codex login --device-auth` | `version`, `auto_update`, `config` (TOML) |
| `docker-sandboxes` | Docker Sandboxes (`sbx`): coding agents each in a microVM of its own. Ubuntu 24.04 or newer in a VM with the CPU type `host` (nested virtualization), not in a container. A sandbox stops when its last session ends; `sbx run -d` keeps it running. | `user`, `docker_id`, `docker_token`, `network` |
| `hermes-agent` | Hermes Agent as a service, with its web app on port 9120 (local, or with a password on the network). Needs 4 GB of memory. | `webapp`, `port`, `webapp_user`, `webapp_password`, `public_url`, `trusted_proxies`, `auto_update` |
| `ai-projects` | A list of projects for coding agents, each with a sandbox that keeps running (Claude Code and Codex in it) and a Hermes agent of its own. Ubuntu only. Needs `docker-sandboxes` and `hermes-agent`; all three are the app *AI host*. | `projects` (one per line), `cpus`, `memory_gb`, `provider`, `model`, `model_url` and `model_key` (your own model server), `claude_token`, `claude_api_key`, `openai_api_key` (secrets) |
| `ollama` | Language models on this machine, for the agents of the *AI host* and other programs. Open to the network only on request, because Ollama has no login. See [Models of your own](#models-of-your-own-for-the-ai-host). | `models` (one per line), `network`, `port`, `context_length`, `keep_alive`, `version`, `sha256` |
| `gitlab-ce` | GitLab Community Edition: git, issues, CI/CD, optionally a container registry. For a machine of its own with 4 GB of memory at least, better 8 GB. Updates stop at the versions GitLab must not skip. | `external_url` (empty = the machine's address), `http_port`, `trusted_proxies`, `certificate`, `certificate_key`, `root_password` (secret, first run only), `root_email`, `sign_up`, `ssh_port`, `registry_url`, `registry_port`, `memory`, `extra_config` |
| `gitlab-runner` | Runs GitLab's CI/CD jobs in Docker containers or a shell. Next to `gitlab-ce` it registers itself (app *GitLab*), for another GitLab enter its address and a runner token. | `url`, `token` (secret), `name`, `tags`, `run_untagged`, `executor`, `image`, `concurrent`, `privileged`, `volumes`, `extra_hosts`, `ca_file` |

Modules run in this order: `requires` first, then `order` (the base setup 0 to 2, ssh and sudo 3, firewall 5,
docker and users 10, the router modules 20 to 24, nfs 30, databases, `ssl`, GitLab and the AI tools 40, modules that name
no order, such as the web servers and `compose-app`, 50, Syncthing and the exporters for databases and containers 60,
database dumps and zsh 80, restic and motd 90), then the order on the VM. If a module needs
another one that is not ticked, the machine editor shows "Needs the … module too" with a button to
add it; conflicting modules are flagged.

Unticking a module on a machine stops Proxer from managing that part; it does not undo what the
module set up ([Removing a module from a machine](#removing-a-module-from-a-machine) is the other way). Where a module has an *Enabled* switch (`unattended-upgrades`, `ssh-hardening`),
switch it off and run Configure once to have its files removed, then take the module off.

### Monitoring: node exporter, Prometheus, Grafana

1. Add **Node exporter** to the baseline (or to the machines you want to watch). Every machine then
   serves its metrics on port 9100.
2. One machine gets **Prometheus**. List the watched machines under *Node exporter targets*
   (`web01.lab`, `192.168.1.20`; port 9100 is added when left out). Other exporters go under
   *Further scrape jobs*, one per line: `docker=10.0.0.5:9323,10.0.0.6:9323`.
3. The same or another machine gets **Grafana** with *Prometheus URL* `http://127.0.0.1:9090` (or
   the Prometheus machine's address). Open `http://<machine>:3000`, log in, and import a dashboard
   (for the node exporter: dashboard ID 1860 from grafana.com).

Prometheus has no login: keep port 9090 inside your network (firewall module, or its *Listen
address*). With the `firewall` module on a watched machine, allow `9100/tcp` there.

### Models of your own for the AI host

The Hermes agents of the app *AI host* can use a language model that runs in your network instead of a provider's.

1. Decide where the model runs. A computer with a graphics card is what makes it usable: a gaming PC with
   [Ollama](https://ollama.com) or LM Studio, or a machine with the module `ollama` and a card passed through to it. Without a card every step of an agent
   takes minutes.
2. Make it reachable and give it enough context. Module: switch on *Reachable from the network*; the context is 64000 already. Gaming PC:
   allow the network in the settings of Ollama or LM Studio, and set the context length to 64000. Hermes refuses less.
3. In the app *AI host*, enter *Address of your own model server*, for example `http://192.0.2.10:11434/v1`, and under *Model of the Hermes agents* the
   name as the server knows it, for example `qwen3:8b`. Roll the app out.

The model has to be able to use tools. When the computer is off, the agents have no model. Claude Code and Codex in the sandboxes keep
their own models, because a sandbox does not reach your network. Ollama has no login: whoever is in your network can use it, so never forward its port
from the internet.

### A router between an internal bridge and your network

The router modules turn a small Debian or Ubuntu machine into the gateway of an internal Proxmox
network. Each part is its own module, so you add only what the router should do:

| Module | Part |
|---|---|
| `router` | Forwarding and NAT (always needed) |
| `dhcp-server` | Hands out addresses, gateway and DNS servers in the LAN |
| `dns-forwarder` | Answers DNS queries from the LAN |
| `router-firewall` | Drops forwarding except LAN to WAN, limits the router's own ports |
| `port-forward` | Forwards ports from the WAN to LAN machines |

Example: your home network is 192.168.1.0/24 on `vmbr0`, the internal network is 10.10.0.0/24 on
`vmbr1`.

1. **Proxmox:** create the internal bridge once (node → System → Network → Create → Linux Bridge
   `vmbr1`, no bridge ports, no IP; or an SDN Simple zone with a VNet). Proxer does not create
   bridges.
2. **Router machine:** new machine `router01`, 1 core, 512–1024 MB. Network & access:
   - `net0`: bridge `vmbr0`, DHCP (or static 192.168.1.2/24 with gateway 192.168.1.1),
   - Add network card → `net1`: bridge `vmbr1`, static `10.10.0.1/24`, **no gateway**.
   Modules: tick **Router (forwarding and NAT)**. Defaults: WAN = card 0, LAN = card 1, NAT on.
   Tick **DHCP server** and/or **DNS forwarder** if the LAN machines should get addresses and names
   from the router (both use card 1 by default). Save, then roll out.
3. **LAN machines:** `net0` on `vmbr1`, static `10.10.0.20/24` with gateway `10.10.0.1`, or DHCP
   with the DHCP server module on the router (the router hands out itself as gateway, and as DNS
   server when it has the DNS forwarder module too).
4. **Let Proxer reach the LAN:** Proxer runs on your home network and connects to every machine
   over SSH. Add a route for 10.10.0.0/24 via the router's WAN address, on your home router (best,
   then every device can reach the LAN) or in the Proxer container
   (`ip route add 10.10.0.0/24 via 192.168.1.2`, made persistent in the container's network
   config). With the Router firewall module, also list Proxer's address under "Allowed from the WAN"
   (e.g. `192.168.1.20/32`). Without the route, Proxer can create the LAN machines but not
   configure them.

What each module sets up:

- `router`: `net.ipv4.ip_forward = 1` (/etc/sysctl.d/90-proxer-router.conf) and the nftables table
  `inet proxer_router` in /etc/proxer/router.nft, loaded by `proxer-router.service`.
- `dhcp-server`: /etc/dnsmasq.d/proxer-dhcp.conf. `dns-forwarder`: /etc/dnsmasq.d/proxer-dns.conf.
  dnsmasq listens on the LAN interface only and does not touch systemd-resolved's 127.0.0.53.
  Without the DNS forwarder module the DHCP server keeps dnsmasq's DNS part off.
- `router-firewall`: table `inet proxer_router_fw` in /etc/proxer/router-firewall.nft
  (`proxer-router-firewall.service`). It drops forwarded traffic except LAN → WAN, replies, port
  forwards and the "Allowed from the WAN" networks, and limits the router's own ports to SSH (the
  machine's SSH port, always), DHCP and DNS from the LAN (or everything from the LAN with "Allow
  everything from the LAN") and the ports you list.
- `port-forward`: table `inet proxer_portfwd` in /etc/proxer/port-forward.nft
  (`proxer-port-forward.service`). Forwards are written `8080/tcp=10.10.0.10:80`.

Every module replaces only its own nftables table or dnsmasq file, so ufw, other rules and the
other router modules stay as they are. With the `firewall` (ufw) module on the router as well, ufw
also filters forwarded traffic; the router modules then add the `ufw route allow` rules for
LAN → WAN and the port forwards and the ufw rules for DHCP and DNS.

Check on the router: `nft list ruleset | grep -A8 proxer_`, `sysctl net.ipv4.ip_forward`,
`systemctl status proxer-router dnsmasq`, and from a LAN machine `ping 1.1.1.1`, `getent hosts
example.org`.

### Secrets

Inputs of type *secret* (for example database passwords) are never written into
`vms/*.yaml`. Proxer keeps them in its encrypted secret store (see [Secrets](#secrets-the-secret-store)),
as entry `inputs/<machine>/<module id>/<key>` (one of several copies: `inputs/<machine>/<module id>/<copy>/<key>`). In the editor, a stored secret shows `•••••••• (set)`.
Leave the field empty to keep it. To share one secret between machines, type `vault:<name>`
(for example `vault:db/main`) instead of the value: the machine then uses that vault entry.

### Secrets: the secret store

The **Secrets** page holds passwords, API tokens, certificates, SSH keys, URLs and other secret
values, for you, your team, AI agents and jobs.

**Environments.** Every secret lives in one environment: a group with its own access rules, shown
as cards at the top of the page (name, number of secrets, who has access, whether jobs may use it).
Two exist from the start: *General* (`default`) and *Module inputs* (`modules`, secret module inputs
Proxer stores for you). While these two are all there is, the page shows a line with **Show the environments**
in place of the cards. An admin creates more with **+ Environment**, for example *Admin only*
(jobs off, no grants) or *AI agents* (a `secrets` token with write access). Per environment:

- **Jobs may use these secrets:** whether module inputs, pipelines and `|generate` may read and
  create secrets in it.
- **Access:** admins always have full access. Grant a role (every operator, every viewer), a user or
  an API token one of **list** (names and details), **read** (also the values) or **write** (also
  create, change, delete). Without a grant an environment and its secrets are invisible.

Only an empty environment can be removed. The question before lists the machines, apps, jobs and modules that still
name it as the place to generate a secret in (`${secret:…|generate,env=…}`): their runs fail until they name another one.

**Entries** are grouped by the `/` in their names (`db/main`, `certs/example.org`); filter by
environment, kind, name or creator. Badges show the kind and who created an entry: a user, an API
token, or a job (linked to the job). Each entry shows where it is used (machines, baseline, jobs,
modules) and copyable references.

- **New secret:** name, kind, environment, value (or **Generate**: length and character set),
  description, tags. A certificate takes the certificate, private key and chain; the list then
  shows its subject and expiry. An SSH key can be generated (ed25519); its public key is shown
  without revealing. Changing the environment of an entry moves it.
- **Show** reveals the value for 30 seconds; **Copy** puts it on the clipboard. Revealing needs read
  access to the environment and is written to the audit log.
- **Access log** (a tab; the audit log of everything else is under *Activity > History*) lists every create, change, generate, read by a job, reveal, move and delete, and
  changes to environments and users: who and when, never values.

**The short way.** Type the value into a secret field of a module on a machine: Proxer keeps it in the secret
store (environment *Module inputs*) and never in git. The secret store itself is for a value that several places
use, and for what jobs and tokens read.

**Using secrets in machines and pipelines.** Any module input (of a machine, the baseline or a job
step) and any job parameter can contain a reference; the key button next to an input inserts one:

| Reference | Means |
|---|---|
| `${secret:apps/db}` | The value of `apps/db`; the module fails if it does not exist |
| `${secret:apps/db\|generate}` | Generated (32 letters and digits) and stored on the first run, the same value later |
| `${secret:apps/db\|generate,length=24,charset=symbols,kind=password,env=apps}` | With length, characters (`alnum`, `symbols`, `hex`), kind (`password`, `token`, `ssh-key`) and the environment it is created in |
| `${secret:certs/web#private_key}` | A field of the entry |

Example, a container's admin password: in the *Docker container* module set *Environment* to
`MARIADB_ROOT_PASSWORD=${secret:apps/mariadb-root|generate}`. The first deploy generates the
password and stores it in the vault (created by the job), every later run uses it. The spec in git
holds only the reference. Inside a module's own templates use `{{ secret('app/db', generate=True) }}`
(see [modules.md](modules.md)). Values a job reads are masked in its log.

**Approvals.** A run gives a module a secret only while that use is approved. An approval is for one
place (a machine, the baseline or a job), one secret and one version of the module, and it counts for
every run, also scheduled ones. Usually you notice nothing:

- Saving a machine, the baseline or a job approves the secrets you add, if you may read them yourself.
- Changing a module approves the new version for the secrets you may read. For all others the module
  has to be looked at again by somebody who may.
- Updating a module from the hub keeps its approvals.
- After the update to the first version with approvals, everything that is set up is approved.
- The steps `command` and `http` of a job use secrets themselves. Such a step is treated like a module: its approval ends when
  the step changes, and is renewed when the person who saves the change may read the secret.

What is left shows as a number on the tab **Approvals** of the Secrets page: *not approved* (added by
somebody without access to the secret, or by editing the workspace files by hand), *changed* (the module or the step)
or *withdrawn*. Runs fail at that module until somebody with read access to the secret presses
**Approve**. Look at the module first: it receives the value. **Withdraw** takes an approval back
from the next run step on, and only **Approve** brings it back. A module that computes the name of a
secret can read every secret jobs may use; only admins can allow that. A token needs the scope **write**, **secrets** or
**admin** to approve or withdraw: with **read** it only sees the list.

**AI agents and scripts.** Create an API token with scope **secrets** (Settings > Users > API tokens); it
reaches only the secret store (`/api/secrets`, `/api/secret-envs`, `/api/secret-approvals`). Grant it access in one or more
environments. It can then list, read (`POST /api/secrets/<name>/reveal`) or write secrets there and
nothing else. Other tokens are limited the same way: only admin tokens see every environment. A token with scope **read**
never changes or deletes a secret, even where an environment grants it *write*: it can list, read and preview a generated value.

The store is one file, `workspace/.proxer/vault.enc`, encrypted with AES-256-GCM; the environments
and their rules are in the same encrypted file. The key is `/etc/proxer/vault.key`. Without the key
the secrets cannot be read: it is part of every backup (which is why backups are encrypted with
their own passphrase, see [section 13](#13-backups-and-restore)).

To keep the secrets in 1Password instead, see [below](#keep-the-secrets-in-1password).

Note: the MariaDB, MySQL and PostgreSQL modules create the user once. Changing the password afterwards
does not change it in the database yet.

#### Keep the secrets in 1Password

Optional. All secrets then live in a vault of your 1Password account: you see and change them there, and what you change there
reaches Proxer. Only admins can set this up.

1. In 1Password make a vault that is only for Proxer, or two (see [below](#one-vault-or-two)).
2. Create a [service account](https://developer.1password.com/docs/service-accounts/get-started/) with the rights to **read
   and write** in these vaults. 1Password does not let you change its vaults or rights afterwards: for another vault you need
   a new service account. It cannot reach your personal vault.
3. **Secrets > 1Password > Set up**: paste the token, **Connect**, choose the vault, **Move the secrets to 1Password**. Proxer
   first creates, reads and deletes a small item to see that it may.

The secrets you have are transferred in the background; the card counts them. From then on:

- **Proxer keeps an encrypted working copy** (`vault.enc`, as before). Runs, schedules and restarts need it when 1Password cannot
  be reached or its request limit is used up. It is not a store of its own: 1Password is what counts.
- **A change in Proxer** is in 1Password a few seconds later. **A change in 1Password** is in Proxer after 10 minutes at most, or at
  once with **Sync now**. When both changed in between, the one from Proxer wins; 1Password keeps the other in the item's history.
- **Items have clear names and types**, such as *GitLab – Root password*, a Login with user name and address. See
  [Names and types in 1Password](#names-and-types-in-1password). You can rename an item there: your title stays, and Proxer still
  knows which secret it is.
- **A new item in 1Password** becomes a secret when its title is a valid name such as `apps/db` (lowercase). Others are listed
  under *Items Proxer does not use* and stay as they are.
- **An item deleted or archived in 1Password** is not deleted in Proxer, because runs may need it. It is listed under *Gone in
  1Password*: **Put back** or **Delete here too**. A secret you delete in Proxer is deleted in 1Password as well.
- **When 1Password refuses something**, the other secrets go on. What it did not take is listed under *Only in Proxer*, an item it does
  not let go under *Old items still in 1Password*, each with the reason. **Sync now** tries both again at once, otherwise Proxer
  does so every hour. *Last error* is for what stops everything, such as a lost connection: it says what Proxer asked for and what
  1Password answered, with secrets, ids and addresses taken out. An agent or script with a *read* token sees the same through
  `get_secret_store_status` or `GET /api/secret-store`, with the names of only those secrets it may list. It cannot change anything there.
- **Passwords a run generates**, secret inputs of modules and certificates go there too. The token of the service account, the
  Proxmox token and the SSH key do not.
- **Limits.** 1Password counts requests per hour and day; personal and family accounts have the smallest limits. Proxer
  asks with one request every 10 minutes, and waits an hour when a limit is reached. Secrets you save meanwhile are
  transferred afterwards.
- **Switch off** brings back Proxer's own store with all secrets. The items in 1Password stay and can be deleted there.

Backups of Proxer hold the working copy and the token of the service account. If a backup gets lost, revoke the token in 1Password.

##### Names and types in 1Password

Proxer makes the title, the type and the other fields of an item from what it knows about the secret: the connection that logs in with
it, or the app, module, notification channel or certificate it belongs to.

| The secret is | Type in 1Password | Filled in |
|---|---|---|
| A password with a known user name, also the password of a connection (Nginx Proxy Manager, AdGuard Home, ...) | Login | User name; website for connections and apps |
| An API token or API key | API Credential | User name and host, where there are any |
| The password of a PostgreSQL, MariaDB or MySQL database that Proxer sets up | Database | Server, port, database, user name |
| An SSH key (Ed25519 or RSA, without a passphrase) | SSH Key | 1Password works out the public key |
| A password nothing more is known about | Password | |
| Anything else: certificates, texts, webhook addresses | Secure Note | |

- **The title** names the app, service or machine first, then what the secret is. A name you chose yourself is written out:
  `shop/api-token` becomes *Shop – API token*. Two that would have the same title get an addition in brackets.
- **The name in Proxer** is in the item, in the section *Proxer*. Leave that section as it is: after a new installation it tells
  which secret the item is.
- **What you change in 1Password stays**: a title, a user name or a website Proxer filled in, fields you added. User name, server
  and so on that Proxer filled in are there for you; changing them in the item does not change anything in Proxer.

**Items from before.** Items made by Proxer 0.33 to 0.35 have the internal name as their title and mostly the type *Password*. They
stay that way until you change them under **Secrets > 1Password > Names and types in 1Password**:

1. **Show what would change** lists title and type now and then, and what gets filled in. Nothing has changed yet.
2. Untick what should stay as it is, then **Change items**. It runs in the background, and goes on after an interruption or a restart.

1Password cannot change the type of an item. Where the list says *new item*, Proxer makes a new one, reads it back, compares the
value, and only then moves the old one to the archive of 1Password, with its history. An item with a file or a field that cannot be
copied keeps its type. Items you made yourself in 1Password are not in the list.

Secrets in Proxer, and everything that uses them, stay the same. Only what reads the items past Proxer needs a look: a reference such as
`op://Proxer/shop-login/password` contains the title, so it has to be changed by hand.

The same button later shows items that could say more by now, for example because you connected a service after you saved its password.

##### One vault or two

**One vault.** Access stays as it is: the environments say who may read what, and a token with the scope *admin* reads everything.

**Two vaults.** One holds the secrets that AI agents may read, for example to debug something. In the other they can only create secrets
and set new values. An agent is every API token, also over the [MCP server](#mcp-server-for-ai-agents); people who log
in are not affected.

| | Shared with agents | Not shared |
|---|---|---|
| Names and descriptions | yes | yes |
| Read the value | yes | **no**, not even with the scope *admin* |
| Create, set a new value | yes | yes |
| Move, delete | yes | no |
| Add it to a machine, app, job or connection | yes | only when the agent set the present value itself |

This is for tokens with the scope *write*, *secrets* or *admin*. A token with the scope *read*, or one limited to a machine group, gets
what an environment grants it, and never more than this table.

Nothing is shared until you choose it, per deployment or one by one:

- **An app or a machine:** *Agents may read the secrets of this app* (or machine) on its page, and in the form of a new app. It counts
  for all passwords that belong to it, also later ones.
- **A secret:** the same switch on the secret. It goes before the one of the app or machine.
- **An environment:** in its dialog, for every secret in it that has no choice of its own.

Sharing an app, a machine or an environment leaves a secret alone that you kept from agents one by one. Taking it away from agents
also takes the secrets in it that were shared one by one.

A change moves the item to the other vault. Taking a secret away from agents does not make them forget it: set a new value.

Only people can change what is shared and the connection to 1Password. While two vaults are in use, a token also cannot
manage users and the login provider, or change the sources of the hub, since each of these would lead to the secrets.

**What this does not do.** An agent that may change machines can run things on them, and a password that is in use is in some
file there. If that matters, give the agent a token with the scope *secrets* or *read*, or a
[machine group](#machine-groups).

For an agent that should read from 1Password directly, without Proxer, create a second service account with access to the shared
vault only. Never give it the one Proxer uses. 1Password itself has no right to write without reading, so the rule
for the second vault holds only for what goes through Proxer.

### Certificates

The **Certificates** page (Network) manages Let's Encrypt certificates from the request to the
machines that use them: Proxer has [Certbot](https://certbot.eff.org/) issue a certificate, keeps
it in the secret store, renews it before it expires and, if you want, starts a job that rolls the
new files out.

**How the proof works (DNS-01).** Let's Encrypt only issues a certificate for a name whose owner
can put a given value into the TXT record `_acme-challenge.<name>`. Proxer sets that record through
one of your **DNS connections** (page External services): any connection whose provider can set TXT
records, such as Cloudflare or Technitium. The names must be in a zone that connection manages, and
the zone must be answered by name servers that Let's Encrypt can reach from the internet; the
machines themselves need not be reachable, and wildcards (`*.example.org`) work. After setting the
record Proxer waits *DNS wait* seconds, then asks the zone's own name servers until all of them
return the value (up to 3 minutes), and only then lets the CA check. Afterwards the record is
removed. `*.example.org` and `example.org` use the same record name with two values; both are set
at once. Not supported: a `_acme-challenge` name that is a CNAME into another zone (the wait is then
only the fixed time).

**Define one.** *New certificate*:

| Field | Meaning |
|---|---|
| ID | File `certificates/<id>.yaml`; also Certbot's name for the certificate. |
| Domains | One per line, the first is the common name. A wildcard does not cover the bare domain: list both. |
| DNS connection | `dns`: which connection sets the challenge record. |
| Use Let's Encrypt staging | `staging`. On for a new certificate: see below. |
| Key type | `key_type`: `ecdsa` (P-256, default) or `rsa` (2048 bit). A new key is made at every renewal. |
| Profile | `profile`: empty = the CA's default (90 days today, 64 days from February 2027, 45 days from February 2028); `tlsserver` (45 days) and `shortlived` (6 days) are available now. |
| Renew days before expiry | `renew_days_before`, default 30. At most half the certificate's lifetime is used, so short-lived certificates are not renewed on every check. |
| DNS wait | `propagation_seconds`, default 10. |
| Advanced: ACME server | `server`: the directory URL (https) of another ACME CA, e.g. step-ca, ZeroSSL, Buypass or a test server such as Pebble. Empty = Let's Encrypt; not together with staging. Each server has its own account and folder. |
| Advanced: CA of the ACME server | `server_ca`: the PEM certificate of the CA that signed the ACME server's own TLS certificate, for a private CA. Certbot then trusts only this CA for the run. Never a private key. |
| Advanced: ask the name servers | `propagation_check`, default on: after the DNS wait Proxer asks every authoritative name server of the zone until all answer the record (3 minutes at most). When the zone's name servers cannot be found or reached from the container (an internal zone), it only waits. Switch it off when the name servers answer differently for Proxer than for the CA (split-horizon DNS). |
| Account e-mail | `email`, optional; empty = *ACME account e-mail* from Settings (`acme_email`). Let's Encrypt has not sent expiry mails since June 2025; Proxer shows expiry itself. |
| Target secret | `secret`, default `certs/<id>`; `secret_env` is the environment a new entry is created in. Jobs must be allowed to use that environment, and you need write access to it to save the definition. |
| After a renewal, run the job | `deploy`: a job definition, see "Roll out" below. |
| Renew automatically | `enabled`. Off: the nightly check skips it; *Issue now* still works. |

Saving writes the file and commits; it issues nothing. **Issue now** in the menu of its row (or *Save & issue*) starts a
run of the action `certificate`; its log shows Certbot's command line and output and what the DNS
hooks did.

**Staging first.** Let's Encrypt's staging environment issues certificates that no browser trusts,
with limits you will not hit (30,000 per week for the same names). Leave the switch on until a run
succeeds, then switch it off and press *Issue now*: the next run gets the real certificate into the
same secret. The production limits are strict: **5 certificates per week for the same set of
names**, 50 per week per registered domain, 300 new orders per account in 3 hours, and **5 failed
validations per name and hour**. Renewals of the same names do not count against the per-domain
limit. A forced renewal (*Renew now* on a valid certificate) counts like any other, so the button
asks first. Staging and production have separate accounts and never share a certificate.

**What is stored where.** After a successful run the secret (kind *certificate*) holds the
certificate as its value and the fields `private_key` and `chain` (the intermediate certificates),
written in one step, so nobody ever reads a new certificate with the old key. The Secrets page shows
subject, names and expiry and links back to the certificate. A run that fails changes nothing: the
entry keeps the last valid certificate, the page shows *failed* with the reason, and
`proxer doctor` reports it. Certbot's own files (the ACME account key and its copies of every
certificate and key) are in `/var/lib/proxer/acme/production` and `…/staging` (`…/server-<host>-<hash>` for an own ACME
server), readable only by
the `proxer` user (folders 0700, keys 0600); nothing of it is in git.

**Renewal.** While at least one certificate has *Renew automatically* on, a built-in schedule
("Certificate renewal" under **Checks > Schedules**) starts a `certificate` run every night at 03:43. It
renews every certificate that is inside its renewal window, and for the others asks Certbot, which
renews earlier when the CA asks for it (ACME Renewal Information) or when a third of the lifetime
is left. One certificate that fails does not stop the others; the run then ends as failed and the
next night tries again. `proxer cert renew` does the same by hand, `proxer cert issue <id>
[--force]` one certificate, `proxer cert list` prints state and expiry. A job step with the action
*Certificate* can do it inside a pipeline.

**Put it on machines: the `ssl` module.** The module writes the files from a secret and reloads
services when one changed. Its three inputs are references to the same entry:

```yaml
# vms/web01.yaml and vms/web02.yaml (or once in baseline.yaml for every machine)
modules:
  - id: nginx
    inputs: {server_name: "example.org www.example.org"}
  - id: ssl
    inputs:
      certificate: ${secret:certs/web}
      private_key: ${secret:certs/web#private_key}
      chain: ${secret:certs/web#chain}
      fullchain_path: /etc/ssl/proxer/fullchain.pem   # certificate + chain: what nginx wants
      key_path: /etc/ssl/proxer/privkey.pem           # 0600 root:root by default
      reload: [nginx]
```

Further inputs: `cert_path` and `chain_path` (separate files, e.g. for Apache), `owner`, `group`,
`key_mode` (`0600`; `0640` with a `group` for a service that does not run as root), `cert_mode`,
`restart` (services to restart instead of reload) and `command` (your own command, run last).
Services get `systemctl try-reload-or-restart` (or `try-restart`), which leaves a stopped service
stopped. Only a changed file triggers the reload, once per run, so the module is safe in every
configure run and in the baseline. The key never appears in a run's log, in events or in drift
reports (the file steps are marked sensitive and every value read from the secret store is masked).
The module does not edit your web server's configuration: point `ssl_certificate` and
`ssl_certificate_key` (nginx) at the two paths yourself, for example with your own module or the
`nginx` module's site template in a workspace copy. A machine can carry the module once; for a
second certificate on the same machine use a job step with its own module list, or a copy of the
module under another id.

**Roll out after a renewal.** Create a job that configures the machines which use the certificate,
for example one step *Configure* on the tag `web` with the module list `ssl` (inputs as above), and
select it as *After a renewal, run the job*. When a run issued or renewed the certificate, that job
starts as soon as the run has ended (and no other run is in the way; it is not lost across a
restart). Its run shows success or failure per machine like every job, and a
[notification](#notifications-of-a-job) tells you when a machine did not get the new certificate. The job does not start when
nothing changed or the renewal failed. Without a deploy job the machines get the new files with
their next configure run.

The same job is how a renewed certificate reaches **Nginx Proxy Manager**: give it a *Proxy apply*
step (`proxy-apply`) on the proxy connection whose hosts name the secret as their `certificate`.
The step uploads the new certificate from the secret store and moves the proxy hosts to it
([section 18](#18-external-services-nginx-proxy-manager)). One deploy job can do both: a *Configure*
step with `ssl` for the machines, then *Proxy apply*.

**Backups.** The certificate definitions are in git and the certificates in the secret store, so
both are in every backup. Certbot's folder `/var/lib/proxer/acme` is not (it consists of symbolic
links, which a backup cannot hold) and does not need to be: after a restore the certificates in
the secret store stay in use, and the first renewal that is due registers a new ACME account and
issues a fresh certificate.

### What a module run does

1. Proxer connects over SSH as the VM's user, with `sudo` if that user is not root.
2. It waits for cloud-init to finish and gathers facts (OS, version, architecture, CPUs, RAM).
3. Each step is **checked** first. If the guest already matches, the step is `ok`. Otherwise it is
   fixed and reported as `changed`, together with what differed.
4. A failed step stops that module. The other modules still run.
5. Handlers (e.g. "reload nginx") run once at the end, only if a step changed something.

Modules whose `os` list does not include the guest's OS are skipped.

### The same module more than once

Some modules can be on a machine several times, for example one *Docker Compose app* per stack. Tick the module, then
**Add another** below its values and give the copy a name. Each copy has its own values, secrets, service checks and
results, and is shown as `compose-app@paperless`. The module's page says under *Per machine* whether it can do that.

### Removing a module from a machine

There are two ways, and they differ in what happens on the machine:

- **Remove from the machine…** (machine › *Modules*, below the values of the module) starts a run that undoes what the
  module set up. The question before it lists the steps. When they have succeeded, the module leaves the machine's
  spec, together with its stored secrets. When one fails, the spec stays as it is and you can start the run again.
  **Data usually stays**: the module's notes say what is kept, and where.
- **Unticking** it and saving only means that Proxer no longer looks after it. What it set up stays as it is.

The button is there for modules that say how they are removed (*Removal* on the module's page). A module that another one
on the machine needs, or one that comes from the baseline, cannot be removed this way.

### Apps: finished applications

An *app* is a finished application on a machine, made of modules ([app-sets.md](app-sets.md)). The page **Apps** (`#/apps`) lists them: does the app answer, did it all day, where does
it run, and how old is the last backup.

**Add app** lists what the hub and your workspace have. **Look inside** shows the modules, files and containers of an app
before anything is written; **Choose** opens its form, and fetches it from the hub first when it is not here. **Upload
archive** takes one from a file. The form asks for

- the **machine**. The one that fits best is at the top, with what speaks against the others. **Look at the machines**
  reads over SSH what is there: free space and memory, Docker, database servers, mounted disks and shares. It changes
  nothing and only runs when you press it. **A new machine** at the end of the list makes one
  for the app: name, image, size and address, the rest as in Settings. Both are saved in one commit, and **Create and
  install** makes the machine, sets up its baseline and then installs the app, in one run.
- the **settings** of the app, for example where the data lives: a folder next to the app, a mounted share, or a folder
  you name.
- the **database**, when the app needs one: in a container of the app, on a server that is there, or on a new one. The
  machine, the ID and the database cannot be changed after the first save.
- the **address**. Type the DNS name, and Proxer suggests the DNS connection, the proxy and a certificate that fit it.
  Without a name the app is reached at the address and port of its machine.

*What will happen* (*This will be created* with a new machine) next to it follows every change: errors, what is set up where, the containers with their ports, and
what the DNS and proxy connections have for the name already. If something else has the address, you decide whether
Proxer may take it over.

**Already on this machine** appears when the machine has modules of this app in its own list, for example GitLab from
before there was an app for it. The app takes them over with their values and passwords; nothing is installed again. A
value the app has no question for is listed, and each needs your yes ([details](app-sets.md#take-over-what-runs-already)).

**Save and install** starts the run, **Save only** leaves the machine as it is.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/app-dark.png">
  <img src="screenshots/app-light.png" alt="The page of an app that does not answer: the chain from its address to its backup, cut before the app">
</picture>

**The page of an app** starts with a chain: address, proxy, app, database server, machine, node, backup. Each part says
how it is, and the line is cut before a part that is broken. So a proxy that does not get through looks different from
an app that is down. Below it are the service checks, what the app is made of, what happens when, and the last runs.

- **Change** opens the form again. What you save is on the machine only after the next install.
- **Update to ...** appears when the hub or the workspace has a newer version. Saving it changes nothing on the machine
  yet; **Install ...** then backs up the machine and updates the app. Without a backup it stops, unless you take the tick
  away. So it needs a [backup server](#21-backups-of-the-machines). When there is none, or Proxmox cannot use it, the dialog
  says so before you start. An app on a physical host is updated without a backup, because Proxmox cannot make one: back it up
  yourself first.
- **Set up again** checks every part and repairs what differs.
- **Remove** takes the app off its machine with its DNS record and proxy host. Folders, volumes, the database and the
  generated passwords stay.
- **Forget** only takes the app out of Proxer. It keeps running.

An account limited to some machines sees and changes the apps on them. Giving an app a DNS name, or fetching one from
the hub, needs an account that reaches everything.

The same without the UI:

```bash
curl -s -H "$H" $P/api/app-sets/notes                                   # its questions
curl -s -H "$H" -X POST $P/api/apps/preview -d '{"id": "notes", "set": "notes", "machine": "docker01", "values": {}}'
curl -s -H "$H" -X POST $P/api/apps -d '{"app": {"id": "notes", "set": "notes", "machine": "docker01", "values": {}}}'
proxer app install notes        # in the container; `proxer app list` shows every app
proxer app remove notes         # its data and generated passwords stay
```

An app can have its own DNS name, proxy host and certificate, new ones or some that are there already
([the address of an app](app-sets.md#the-address-of-an-app)).

An app of your own starts from a compose file or from one that runs in Docker already, and can be given to others
([how](app-sets.md#make-a-template-of-your-own)).

The machine's module list shows what an app brings. You change it in the app, not on the machine.

### Service checks: does it really answer?

A run that installed everything without an error does not yet mean that the service works. Modules can therefore
bring **service checks**: a web page that must answer, a port that must be open, a unit that must run, or a
command that must succeed ([format](modules.md#service-checks)). The module's page lists its checks.

- **At the end of every run** that applies modules, Proxer asks them on the machine. A service may take a while to
  start, so a check is asked again for a minute (or as long as the module says). If there is still no answer, the
  module and the run fail, with the reason in the log.
- **Every 5 minutes** after that (*Activity › Checks*, `service_check_interval_min`; off: only in runs). Machines a run is working on
  are left out. These checks do not show up as runs.
- **When you want:** **Check now** on the machine, `proxer services [MACHINE]`, or a **Service check** step in a job.
  A run like this fails when a service does not answer.

The page of a machine or a physical host has a **Services** card: what answers, how fast, since when, the reason if
not, and the last 24 hours. A service that does not answer is also at the top of the overview, and the
event **Service does not answer** reports it to your [notification channels](#notifications).

*Not known* means that Proxer could not ask, for example because the machine does not answer over SSH.

Proxer asks what was **rolled out last**. On a machine that was set up before its modules had checks, they start with
the next **Roll out software**; the card names these modules.

### Your own modules

Use the editor above, or put a folder `modules/<id>/` with a `module.yaml` into the workspace
with git. The format, all ten step types
and a complete example are in [modules.md](modules.md). Errors in a module appear on the Modules
page; a VM with an invalid module reports that module as failed.

---

### Variables: every value in one place

The **Variables** page (`GET /api/variables`) shows, read-only, every value the modules get and
where it comes from:

| Source | Meaning |
|---|---|
| module default | Set nowhere; the `default` in `module.yaml` |
| baseline | Set in `baseline.yaml` (for modules that come from the baseline) |
| machine | Set in `vms/<name>.yaml` or `hosts/<name>.yaml`; wins. If a machine lists a baseline module itself, only its own values count |
| app | Set by an [app](#apps-finished-applications) on the machine; change it in the app |
| unset | No value; a required one is flagged as missing |

Views:

- **By machine**: every machine with its modules (baseline ones first) and the effective value
  of each input, its source, a link to where it is set (**edit** opens the machine on its modules, **edit the
  app** the form of the app a value comes from), and the template expression with a copy button. With several
  machines the blocks start closed and say how many values are set on the machine itself; a search or a
  filter shows only the machines where it finds something, opened.
- **By module**: per module a table of inputs × (default, baseline, every machine).
- **All values**: one flat table (scope, where, module, key, value, source, expression) to search
  and filter.
- **Settings & templates**: the settings in `proxer.yaml`, what a module can read in templates
  (`inputs.*`, `vm.*`, `facts.*`, `registered.*`, `item`, `secret('name')`) and the `vm.*`
  values of one machine.

Filter chips narrow the list by source, *secrets* shows only secret inputs, and *Only values set
somewhere* hides the defaults. Secret values are never shown (the page reads only the secret
store's entry names): only *set* or *not set* and the entry that holds the value
(`inputs/<machine>/<module>/<key>` for the machine's own modules, `inputs/_baseline/<module>/<key>` for baseline ones, or the entry a `vault:<name>` value
points to), with a link to it on the Secrets page. Each machine also lists dependency and conflict
warnings for the modules it really gets (baseline included, exclusions respected).

---

## 8. Drift: adopt, revert, fix

A drift check compares two things:

- **Infrastructure:** Proxmox against the spec, the same comparison as a plan. Examples: someone
  changed the memory in the Proxmox UI, the VM was stopped, a tag was removed, or the VM was
  deleted on Proxmox (`missing`).
- **Guest:** only for VMs with *Check the modules on the guest during drift checks* ticked. The
  modules run in check mode, so a changed config file or a stopped service shows up. Steps without
  a real check (plain commands without `creates`/`unless`/`onlyif`, and restarts) are left out.

It runs every 15 minutes (change it under Activity > Checks) and on **Check drift**. Results appear in
**Machines > Rollout > Drift** and as a badge on each machine, which leads to its differences (`#/rollout/~drift/<name>`).
The list goes machine by machine. The numbers above it ("on Proxmox", "in the software of a machine") show only those
rows, and **What differs** opens the diff of a changed file.

Settings have the names of the editor ("Memory 2 → 8 GB"): the old value first, then the new one. What was added to a list has a
**+**, what was removed a **−**. Hold the pointer on a name to see the field in the workspace (`memory_mb`). In the diff of a file
each line has its number and its sign, the words that changed are marked, and long parts that are equal are folded. The plan, the
history and the updates from the hub show changes the same way.

For each item you can:

| Button | Effect |
|---|---|
| **Adopt** | Copies the value that Proxmox has into the spec, and commits it. This works for cores, memory, disk size, swap, nesting and volume sizes of a container, bridge, VLAN, tags, description, start on boot, running state, user and IP configuration, and for a pending replace: adopting image, storage or node sets the spec back to what the VM has, so it is kept. SSH keys cannot be adopted. Proxer adopts **the value you saw**: it reads Proxmox again, and if the value changed since the drift check (or no longer differs), nothing is written and the message says what Proxmox has now. Run **Check drift** again and decide anew. |
| **Revert…** | Opens the Rollout page for this VM. It shows everything an apply would change on it (the drifted value and any spec change you saved but did not roll out yet); **Infrastructure only** (under **More options**) then puts Proxmox back to the spec. Nothing is applied before you start it there. |
| **Fix** | Runs configure for this VM (all its modules), so that the guest goes back to what the modules describe. |

Rows that are not a single setting have no Revert: a VM that is on Proxmox but no longer in the
spec (`destroy`), or in the spec but gone from Proxmox (`missing`). **Open rollout** takes you to
the plan, where such a VM is destroyed (with the tick) or created again. The page reads the
report again after an adopt and every 30 seconds.

---

## 9. Jobs: pipelines, runs and history

A **job** (job definition) is a pipeline you define once and run many times: by hand, on a
schedule, or from a webhook. It lives in `jobs/<id>.yaml` (one file per job, committed like
everything else). Each execution is a **run**; the single actions you start from other pages
(a deploy from the Rollout page, a power button, an update check) are **ad-hoc runs**. The API
lists all runs under `/api/jobs` and the definitions under `/api/job-defs`.

```
 stage 1: configure            stage 2: verify
 ┌───────────────────────┐     ┌──────────────────────┐
 │ web servers  #web     │ ──▶ │ check all  (all)     │
 │ database     db01     │     │ plan                 │
 └───────────────────────┘     └──────────────────────┘
```

- **Stages** run in order. The **steps** of a stage run one after the other.
- Each step is one **action** on a **host scope**: `configure`, `check`, `deploy`, `apply`, `plan`,
  `drift`, `service-check`, `space-check` ([how full are the disks](#space-check-warn-before-a-disk-is-full)), `updates`, `upgrade`, `power`, `image-build`, `backup` (Proxer's own files), `vm-backup` (the machines),
  `vm-restore` ([puts one back to a backup](#restore-a-machine); never in a job), `vm-rename` ([brings a new name to
  Proxmox and DNS](#rename-a-machine); never in a job),
  `restore-test` ([tests their backups](#restore-test-does-the-backup-really-work)),
  `dns-check`, `dns-apply`, `dns-record` (one record), `dns-machines` (records for machines), `proxy-check`, `proxy-apply`, `proxy-host` (one proxy host),
  `nas-check`, `nas-apply`, `nas-share` (one folder on a NAS), `pbs-check` or `pbs-apply` (these
  work on a connection instead of machines, see [section 17](#17-external-services-dns-records-for-your-machines),
  [section 18](#18-external-services-nginx-proxy-manager), [section 20](#20-external-services-truenas) and
  [section 21](#21-backups-of-the-machines)), `certificate` (issues or renews certificates,
  see [Certificates](#certificates)), or a step of your own: `command`, `http` and `wait`, see
  [Steps of your own](#steps-of-your-own-commands-a-url-waiting).
- A step that rolls software out (`configure`, `check`, `deploy`) does everything a machine has, or a part: only the baseline
  (`part: baseline`), all but the baseline (`part: own`), certain modules (`only: [nginx]`) or one app (`app: wiki`), as options
  of the step. Or it runs a list of modules with values of its own (`modules`).
- **Host scope:** *all machines*, or machines by name and/or tag, minus *except*. The editor shows
  which machines match right now. Machines that are not started in the spec are skipped, unless
  you named them.
- **Modules** (configure, check, deploy): *Each machine's own* runs the modules every machine has in its
  spec (baseline first), like the Configure button. *These modules* runs exactly the modules you
  list, with the inputs you set, on every matched machine, like an Ansible playbook against the
  inventory. Secret inputs of such a list are stored in the secret store
  (`inputs/_job.<id>/<module>/<key>`), never in the job file.
- A failing step stops the run; the rest is shown as *skipped*. Tick **continue the pipeline when
  this step fails** for steps that may fail (shown dashed); they do not fail the run.
- **Parameters** are variables a run can set (in the run dialog, the API or the webhook body). Use
  them as `${name}` in module inputs and step options. Only declared names are accepted.
- Options are strict: `reboot: "false"` (a string) is refused instead of read as "yes".
- **A job never destroys or replaces VMs.** The options `allow_destroy`, `destroy_vmids` and
  `allow_replace` are refused in job steps (saving such a job fails; the editor shows them locked),
  and there is no `destroy` step. A replace deletes the VM and its disk, and a job runs unattended.
  An `apply` or `deploy` step skips VMs that left the spec, and fails with "not replaced" when the
  image, storage or node of a VM changed: confirm both on the [Rollout page](#rollout-plan-apply-configure-deploy).
  Jobs from before 0.10 that had `allow_replace` lose the option when Proxer starts (a commit in the
  workspace); a file that gets it by hand later is listed on the Jobs page as not loading.

### Start from a template

**New job** starts with an empty job or with a template. The **ID** (the file name) follows the **Name** until you type one of your own. A template fills in the editor and saves nothing: change what you
like, then save it like any other job.

| Template | Steps | Runs |
|---|---|---|
| Nightly update check | `updates` on all machines | every day at 05:00 |
| Weekly upgrade with a pilot machine | `space-check` (machines only, 85%), then `upgrade` of all machines with a pilot ([staged](#staged-updates)), no reboot | Sundays at 06:00 |
| Backup of all machines with a restore test | `vm-backup` of all machines, then `restore-test` of the one that has waited longest | every day at 01:00 |
| Renew certificates and roll them out | `certificate` (all that are due), then `configure` on the machines with the module `ssl` and `proxy-apply` | every day at 03:15 |
| Disk space | `space-check` of all machines and the storages of Proxmox, 85% | every hour |

The card **Still open** lists what the job lacks in your workspace. Without a pilot machine (or your decision to go without
one), or without machines for the certificate, it cannot be saved. The rest are hints: no notification channel that tells you
about it, no place for backups, a job that does the same already.

- The certificate template picks the machines that have `ssl` in their spec or through the baseline when you choose it. A
  machine that gets the module later has to be added. `configure` runs all modules of these machines, so it also rolls
  out other saved changes to them. The step for the reverse proxy is left out without a proxy connection.
- The message about new updates comes from a channel with the event **New updates** ([Notifications](#notifications)). A
  channel picked in the job only says how the run ended.

The actions of a step are grouped in the list: Machines, Software, Updates, Network, Storage and backups, Own steps.

### Steps of your own: commands, a URL, waiting

Three actions are for what no other one does. They exist in jobs only, not as a single run.

| Action | In the editor | What it does |
| --- | --- | --- |
| `command` | Own commands | Runs your commands with bash, as root, on every machine of the step |
| `http` | Call a URL | Proxer sends one request and looks at the answer |
| `wait` | Wait for a service | Proxer asks a port or a URL again and again until it answers |

Example: stop an app, copy its data to the NAS, start it, wait until it is back, then tell another service.

```yaml
id: copy-photos
name: Copy the photos
params:
  folder: {default: photos}
stages:
  - name: copy
    steps:
      - name: Copy
        action: command
        hosts: {names: [media01]}
        options:
          run: |
            systemctl stop photos
            trap 'systemctl start photos' EXIT
            rsync -a "/srv/$folder/" "/mnt/nas/$folder/"
          timeout: 1800                       # seconds per machine, 300 when left out
      - name: Is it back
        action: wait
        options: {host: media01, port: 8080, timeout: 120}      # or url: https://photos.example.com
      - name: Tell the monitoring
        action: http
        options:
          url: https://status.example.com/api/done/${folder}
          method: POST
          headers: {Authorization: "Bearer ${secret:status/token}"}
          expect: [2xx]                       # which answers are good
```

- **Commands** stop at the first one that fails, and the step fails then. They get no input, so nothing can ask a question.
  Their output is in the log of the run once they are done (the last 400 lines). When the time is over they are stopped.
  What they left running in the background is ended with them: start a service for something that should stay.
  A machine that is switched off or not started in the spec is handled as in a `configure` step.
- **Commands run every time.** Unlike a module, a command does not look first whether there is something to do. For the state a
  machine should *have*, write a [module](modules.md); a command is for something that should *happen*.
- **Parameters** of the job are variables in the commands: `"$folder"`, with quotes. Their values never become part of the
  commands themselves. In a URL they work behind the host only, so a parameter cannot decide where a request goes.
- **Secrets** go into `env` (*More variables* in the editor) for commands: `TOKEN: ${secret:name}`, used as `"$TOKEN"`. For a
  request they may be in the URL, the headers and the body. They are masked in the log. Each use needs an
  [approval](#secrets-the-secret-store), which you give by saving the job if you may read the secret. Changing the step, also its machines,
  ends it: your save renews it if you may read the secret, otherwise somebody who may has to approve it.
  A URL that is a secret can go on behind it with a path: `${secret:hooks/base}/${folder}`.
- **A request** never follows a redirect, and what the server answers is not shown: the log has the status code only. *Text in the answer*
  makes the step fail when the text is missing. Proxer's own container (`localhost` and its own addresses) and link-local addresses are refused.
- **Waiting** for a URL accepts 2xx and 3xx unless `expect` says otherwise. When the time is over the step fails.

### The Runs page

**Activity > Runs** lists every run by day, newest first, whatever started it: a job, a schedule, a button on another
page or the API. Narrow it to what is running, what waits for its turn or what failed (`#/runs/going`, `#/runs/waiting`,
`#/runs/failed`), or search for an action, a machine, a job or a person. Click a run to open it.

### The Jobs page

- **Job definitions:** one row per job with its last 10 runs as coloured bars (newest right),
  the next scheduled run, its triggers (schedule, API), the channels it names and a **Run** button.
- **Job detail** (click a job): the pipeline as stage columns, the triggers with the next three
  times, the curl command for the webhook, and the history of runs (status, trigger, who,
  duration) with **Rerun**.
- **Run view:** the page of a run, [below](#the-page-of-a-run).

#### The page of a run

**Result** has one line per machine (or connection, certificate): done with the number of changes, nothing to do, or
failed with the step and the reason the run gave. Beside a machine that is not in order stands its state *now* and the
button for the next step, such as **Continue**. The failure of a step that may fail is marked *allowed to fail*. A job run
has its pipeline below, with a lamp per stage, step and machine; click one to see only its part of the log.

**Log** lists every step by machine and module, also those where everything was as wanted (they are folded), with the time
and how long it took. A step that changed something opens to its **command**, everything it **printed** and its exit code.
A step that is still going is open and shows what it has printed so far. **Text** is the log as plain lines with their
time; the filter works on both, and **log** beside a failure jumps to its steps.

- Secrets are replaced by `••••` before anything is saved or shown, also where a command prints them quoted, URL-encoded,
  in base64 or in hex. Of a step that writes a file, the content is not in the log. When a secret has fewer than 4
  characters, the output of the steps that get it is not kept at all.
- Of one step up to 256 KB are kept, of a longer output its beginning and its end; of one run about 8 MB.
- **Settings > Runs** says how many runs are kept (`keep_runs`) and for how many days the output of their steps
  (`keep_output_days`; `0`: only while the run goes). All outputs together never take more than 512 MB, the oldest go
  first. They are in `workspace/.proxer/run-output/` and not part of Proxer's own backup; the log of a run is.
- Runs from before version 0.26 have neither times nor outputs. The output of what Proxmox itself does, such as a clone,
  is in the task log of Proxmox. The commands of a job step show their output when they are finished.

**Cancel** stops the run [before its next step](#cancel-a-run); **Rerun** starts it again (a job definition as it is now,
with the same parameters).

#### Runs that wait

Up to two runs go at the same time, but only when they [cannot get in each other's way](#several-runs-at-once). Any
other run waits: its page and the **Runs** page say **waiting**, for which run and why, and it starts by itself when its
turn comes, first come, first served. It works with the machines and settings that are saved when it starts. Only the steps of a job
are those it had when you pressed the button; an edit counts for the next run. **Take back** removes it from the queue; nothing of it was
done. Pressing the same button twice does not make it wait twice. Up to 20 runs can wait; one more
is refused with "Another job is still running" and a link to the run that is in the way. The queue does not survive a restart of Proxer: a run that
still waited then is shown as failed, and its log says that it had not started; one from a schedule starts again. Over the API a run waits
only with `"queue": true`; without it the answer is 409 with the run in the way as `job`, and a job's trigger
token always gets that answer.

A run ends in one of five ways: **succeeded**, **with notes** (it worked, but left something out or has something to look
at: the lines of the log that begin with `!`), **nothing to do** (everything was as it should be already), **cancelled** or
**failed**. Over the API that is `outcome` (`succeeded`, `notes`, `nothing`, `cancelled`, `failed`); `status` is
`succeeded` for the first three. A run on a machine that is not in the spec is refused. Runs are kept in `workspace/.proxer/jobs/` (the last 200, `keep_runs` in the settings; of the successful
runs of one schedule, such as the drift check, the newest 10) and survive
restarts; a run that was going when Proxer stopped is shown as failed. A run only counts as succeeded when everything in
it did: a skipped replacement, a plan with errors, a drift check that could not reach Proxmox or
a failed git commit afterwards all fail it.

#### Cancel a run

**Cancel** lets the step in work finish and stops before the next one. What was done stays done; the machine is
[Incomplete](#states-of-machines-and-apps) then, and **Continue** goes on from there.

If the step takes too long, **End now…** ends it as well. What it was doing on the machine stops halfway, such as an
installation of packages; the next rollout repairs that first. A task on Proxmox itself, such as a clone, is still waited
for: stopping it would leave half a disk behind.

#### Several runs at once

| These go at the same time | These wait for each other |
|---|---|
| Runs that only read: plan, check, drift, updates, space, service checks | A change and a run that looks at the same machine, or at all of them |
| Changes to different machines: apply software, rollout, power, updates | Two changes to the same machine |
| A backup of one machine and a check of another | A backup and any change |

Everything else goes alone: destroying, replacing or restoring a machine, image builds, certificates, renames, apps, DNS
records, proxy hosts and NAS shares, a rollout of all machines, and changes to a physical host or to a machine others rely
on (the one behind a connection, such as your DNS server). When Proxer is not sure, a run goes alone. A machine that is
named in the settings of another one's software is not changed while that one is.

*Settings › Runs › Runs at the same time* changes the number (1 to 8); `1` is one run after the other. Nobody jumps
the queue: a new run does not start before one that waits already and works on the same machines.

The drift check and the update check that Proxer starts by its own [interval](#checks) go in the background: they do not
count towards that number, and while one waits for a change to end, other runs may start before it. After 15 minutes of
waiting it has its place in the queue like any other run. A check you start yourself, and one in a job, keep their place
from the beginning. While a check is running, changes to the machines it looks at still wait for it.

#### Several machines at once

A run that only reads works on up to four machines at the same time: check, drift check, update check (with the
vulnerability scan), space check and service check, also as a step of a job. *Settings › Runs › Machines checked at
once* changes the number; `1` takes one after the other. Then the log of a machine appears in one piece when that
machine is done, so the order is the one in which they finish. After **Cancel** no further machine starts, and those in
work finish their step. A run that changes something (configure, deploy, upgrade, backup, restore) always takes one machine
after the other.

### Triggers

**Schedules:** any number of cron expressions per job (minute hour day month weekday, or
`@hourly`, `@daily`, `@weekly`, `@monthly`), in the container's local time. The editor shows the
expression in words and the next runs.

**API trigger:** tick *Allow starting this job with its trigger token*, save, then **Create
token**. The token (`pxj_…`) is shown once; Proxer only keeps a hash. **Rotate** replaces it,
**Revoke** removes it. The token starts this one job and nothing else, needs no login, and the
endpoint is rate-limited (too many calls or bad tokens answer 429):

```bash
# from CI, a cron job elsewhere, a Git hook ...
curl -X POST -H "X-Proxer-Token: pxj_…" https://proxer.lab:8443/api/hooks/jobs/nightly
# with parameters (only declared ones)
curl -X POST -H "X-Proxer-Token: pxj_…" -H 'Content-Type: application/json' \
  -d '{"params": {"version": "1.4.2"}}' https://proxer.lab:8443/api/hooks/jobs/deploy-app
# the token in the URL, for senders that cannot set headers
curl -X POST "https://proxer.lab:8443/api/hooks/jobs/nightly?token=pxj_…"
```

A body that is not JSON but a form, as some git servers send their webhooks, is not read: the run starts without
parameters.

With a login or an API token (scope `write`) the normal endpoint works too:
`POST /api/job-defs/<id>/run` with `{"params": {...}}`.

### Notifications of a job

To hear about every failed run, use the channels on the [Notifications](#notifications) page.
The *Notifications* card of a job adds messages about this job alone:

- Tick one of the channels from the Notifications page (Discord, ntfy, e-mail or webhook) and choose when:
  `failure` (also a cancelled run), `success` or `always`. A channel that is told about the run
  anyway gets one message, not two. A channel that a job names cannot be removed or renamed
  until the job lets go of it.

The card also says which channels hear of the runs of every job anyway, through their events. For a Discord
channel that is only about this job, add a channel on the Notifications page, untick all its events, and name it
here. Whoever names a channel without events in a job needs read access to its secret. The mention (`@here`, `<@&role id>`) belongs to the channel.

The message has the job name, status, duration, trigger, the failed steps and machines and, if
**Public URL** is set in Settings, a link to the run. If it cannot be sent, the channel shows it and the run's
status does not change.

**Coming from 0.23 or older.** A job could have a Discord webhook of its own (`notify.discord`), and there was one for
new vulnerabilities (`alerts.discord_webhook_secret`, with `alerts.mention`). Since 0.24 these fields are gone:

- Files that still have them load as before, but **nothing is sent to these webhooks any more**. If one holds a value, the
  system log names the file and the field at every start. Saving the job or the settings drops the field.
- The API, `proxer set` and the MCP tools refuse a value in them (HTTP 422) and say what to use instead. Empty or `null`
  is accepted.
- What to do: add a Discord channel on the Notifications page with the same secret, which is still in the secret store.
  For new vulnerabilities leave **only** the event *New vulnerabilities* ticked: a new channel comes with others, such as
  failed runs. For a job untick all events and tick the channel in the job.
- Do it before the next update check. Vulnerabilities found while no channel has the event are not sent later; they are
  on the Updates page.

An installation that was started once with 0.21, 0.22 or 0.23 has such channels already: those versions made them,
except when the list of channels was full (20, in the settings or in the job). The warning in the system log tells:
without one, nothing is left to do.

### Space check: warn before a disk is full

The page **Storage** shows how full the disks of your machines are. To be warned, press
**Switch on** in the row *Disk space* of the page [Checks](#10-checks-and-schedules). That creates the job
`disk-space`: every hour it looks at every machine and at every storage of Proxmox, and fails when one is at least 85% full. Nothing is
installed on the machines, and nothing is changed there.

The job is an ordinary one with the step **Space check** (`space-check`). In its editor you choose the machines, the
limit (**Warn when used**, `max_used`) and whether the storages of Proxmox count too (`storages`). For another limit on
some machines add a second step. A step that fails stops the job, so a space check in front of an upgrade keeps it from
running on a full disk.

- To be told, add a channel under [Notifications](#notifications) with the event **Disk almost full** (a channel from
  before this existed gets the message as *Any run failed*). A disk is reported once, and again only after it was two
  points below the limit in between. A scheduled job that finds only what it found before fails quietly.
- Counted are local disks, network shares are not. The space of a pool shared by several datasets counts once.
- Machines that are off in the spec are left out. One that should run and cannot be asked fails the step.
- *Check now* on the page Storage does the same at once, with the limit of 85%.

### History

**Activity > History** shows, under **Changes**, the last 30 git commits of the workspace: every save, every adopt, the VM IDs
written after a create, and a commit after each run. The author is `user-<name>` for a change
made by a logged-in user, `token-<name>` for one made with an API token, and `Proxer` for what
Proxer does itself (start, schedules).

Click a commit's hash to see its files (added, modified, deleted) and what changed in each. When
something breaks after a run, this is where you see which fields changed before it: every run
remembers the commit it started from, its page links to that commit ("from commit …"), and the
commit names the runs that started from it. Each file of a commit has links: to the page that edits it (the
machine, the job, the module…), to **the file as it is now** on the page Code, and to the **history of this file**
(`#/history/file/<path>`: only the commits that changed it; `GET /api/history?path=…`). The commit named after a
save links to that commit. What it shows is bounded and cleaned:

- values that look like credentials (passwords, tokens, private keys) and every value that is in
  the secret store are masked as `***`;
- files under `.proxer/` and a `secrets.yml` of an old workspace are only counted, never shown;
- a binary file is listed without content, and a large change is cut (400 lines per file, 50 files
  with a diff per commit); `git show <hash>` in the workspace has all of it.

#### Bring an older version back

The file of a machine, a physical host, a job or the baseline can go back to the version a commit left
(`GET /api/history/<hash>/restore?path=…` shows what that would do, `POST /api/history/<hash>/restore` with
`{"path": "vms/web01.yaml"}` does it; the MCP tools are `preview_restore` and `restore_file`). It is a save of today
with the older content. On the page History, open a commit and choose **Restore this version…** under the file: the
dialog shows what would change and what stops it, and after the save it leads to the rollout.

- **The history only grows.** The result is one new commit, "proxer: restore vms/web01.yaml as of 1a2b3c4", under your
  name. No commit is changed or removed, so you can go back to the version from before in the same way.
- **Every check of a save holds.** A name or an address that is taken by now, a module that is no longer in the
  workspace: the preview names it under `problems` for a machine, a job and the baseline. The save checks everything
  again and refuses as it would on the page, also what only it can know (a host, a secret you may not refer to). A version that no longer loads with today's format is refused too.
- **Nothing is rolled out.** Saving is not rolling out: the bar with the open changes leads to the rollout, where you
  see what Proxmox and the machines would get.
- **Nothing is removed.** A file the commit did not have stays; remove the machine or the job on its page.
- **The VM ID of today stays.** It is what Proxmox gave the machine, not a setting: an older version never points
  the spec at another VM. A machine that is not in the spec today comes back without an ID.
- **No stored secret is deleted.** If a secret input has a value of its own today and the older version names another
  secret for it, saving would delete that value. The restore stops and says so; change the input on the page.
- **Secrets and data are not in the history.** Secret inputs live in the secret store and were deleted with a
  machine that was removed; a secret the older version refers to may be gone (the preview lists the missing ones for
  an admin). The file of a machine that was destroyed brings back its definition, not its disks: the next rollout
  builds a new machine. For the data, [restore a backup](#restore-a-machine).

Other files (settings, modules, app sets, connections) are not offered yet: the page Code shows any file as it is
now and the commit shows what changed, so a value can be copied back by hand.

After a save the editor shows the commit next to the button; it links to this page. If git cannot
commit (a lock file left behind, a full disk), the save still counts: the files are written and in
use, and the editor says **Saved locally, commit pending** instead of naming a commit. History
lists what is waiting above the commits. Proxer commits it, under the same author, with the next
save, run or start, so saving the same thing again is safe and creates nothing twice. Scripts see
the same in the `X-Proxer-Commit` header of a save's answer (the short hash, `unchanged` or
`pending`) and in `GET /api/history/pending`.

---

### Audit log

**Activity > History**, switched to **Audit log** at the top (`#/audit`, admins only), says who changed or started what, newest first. The same done several times in a row is one line that
opens, as on the page **Runs**; what failed or was refused always has a line of its own. Each line names the person or
API token, the way it came (web UI, API, MCP, command line, trigger token, schedule), what was done and to what.
A change in the workspace links to its commit, a run to its page. Filter by person and by area, or search; the search
covers the whole log.

Recorded are:

- a [deletion a token asked for](#deletions-that-need-your-approval) (**waits**), who approved or rejected it, and the deletion itself;
- everything that is saved, removed, taken over or approved, also what is not in git: users, API tokens, machine
  groups, the login provider, secrets (created, changed, revealed);
- every run and how it ended. A run on a schedule that only looks (drift, update and service checks, a plan) is
  left out: it would bury the rest. The Runs page has it;
- logins, failed logins (also through the login provider), and requests refused for lack of rights (**refused**: it did not happen);
- the commands `proxer passwd`, `user`, `token`, `set`, `trust` and `restore`.

A request that saved a part and then met an error is **failed**. A run whose end nobody wrote down and that is no longer
among the saved runs is **unknown**.

Not recorded: what only reads or previews, a request that was wrong and changed nothing, files changed by hand
in the workspace (**Changes** shows them) and each secret a run reads (the
secret store has its own trail). The log holds names, never values. A failed login for an account that does not exist is
listed as **unknown account**, without what was typed.

The log is `workspace/.proxer/audit.jsonl`, one JSON object per line, readable for the service only. At 8 MiB it moves to
`audit.jsonl.1`, which replaces the one before. It is part of Proxer's own backup, so a restore puts the backup's log
back. Scripts read it with `GET /api/audit?actor=token:ci&area=machine&limit=100` and an admin token.
Whoever is root in the container can change the file.

## 10. Checks and schedules

### Checks

**Activity > Checks** is the one place for what Proxer looks at again and again: whether it is on, how often, when it
last ran, what it found, and which notification channels are told. A change there is saved at once, with a commit.

| Check | Switched by | At first |
|---|---|---|
| Drift | The interval (`drift_interval_min`) | every 15 minutes |
| Updates and vulnerabilities | The interval (`updates_interval_hours`) | every 6 hours on a new installation; an instance that exists keeps its value (off unless changed) |
| Service checks | The interval (`service_check_interval_min`) | every 5 minutes |
| Proxer itself | The interval (`release_check_hours`): is there a [new release](#new-releases)? | every day |
| External services | The interval (`connection_check_interval_min`), see [below](#external-services-do-they-answer) | every 5 minutes |
| Load of the machines | The interval (`sizing_interval_min`): how much memory does every machine need, for [Optimization](#optimization-does-a-machine-have-the-right-size) | every 15 minutes |
| Disk space | A job with the step *Space check*. **Switch on** creates `disk-space` | off |
| Certificates | Nothing: it runs every night while there is a certificate that renews itself | automatic |
| Backups | A job with the step *Backup*. The [setup](#21-backups-of-the-machines) creates it | off |
| Restore tests | A job with the step *Restore test*. **Switch on** creates `restore-test` | off |

- *another interval…* in the list takes any number. An interval is a setting, so only an admin can change it. Whoever may edit jobs can switch a job on and off.
- A job may do more than the check. The page says so, and switching it off stops all of it.
- A job with the step for a check counts too: a nightly job with *Drift check* is in the row Drift.
- **Last result** says when it covers only a part: machines that were never checked, or an image whose registry did
  not answer, are named and the lamp is amber.
- **Who is told** are the channels with an event for this check, and those the job names for a failure (a channel
  named for *success* alone does not count). *nobody* in amber means:
  it is on, but you only see the result here. For disk space, certificates, backups and restore tests a channel with
  *Any run failed* counts as well, because a finding fails the run.
- Accounts limited to some machines do not see the page.

Scripts read it with `GET /api/checks`. Everything is stored where it always was: in the settings and in the jobs.

### External services: do they answer?

Proxer looks at every connection that is switched on (DNS server, proxy, NAS, backup server, Home Assistant) by itself, also when no run
uses it. It only reads.

- **Every 5 minutes: does it answer?** Proxer logs in and reads something small. deployz is asked every minute. The state and the time of this look are on
  *External services* and on the page of the service. A state that is too old is shown as such, never as *reachable*.
- **One failure is no outage.** Proxer asks again after a minute, and only when that fails as well, the service counts as
  down: it is on the overview, and the notification event **External service** is sent. It is sent once more
  when the service answers again.
- **Refused credentials** are tried again after 15 minutes and then once an hour, because AdGuard Home and others
  lock out an address that keeps failing. After you changed the connection or its secret, Proxer asks at once. So does **Test connection**.
- **Once an hour: is it as wanted?** The same comparison as **Check**, without a run. A new **conflict** (something that is not
  Proxer's has the name) is told once and stays on the overview until it is settled. Differences wait for you: nothing is applied.
- **Alerts of the NAS** (from *warning* up) and about the apps of [deployz](#deployz-its-apps-on-your-dashboard) are on the overview and are told once, with the same event. When they cannot be
  read, the last ones stay and Proxer says so.
- While a run works on a connection, or on the machine behind it, Proxer waits.
- The trail of the secret store has one line per connection and start of Proxer for these looks, not one every 5 minutes.
  The comparison of a proxy reads the certificates its hosts use, with their keys: each of these reads has a line.
- Existing notification channels do not have the new event. Tick it under *Settings › Notifications*.

### Schedules

**Activity > Checks > Schedules** (`#/checks/schedules`) is the timetable of all runs that start by themselves, jobs and image rebuilds
included. It lists every cron trigger, next run first, with its last run and result (and, for a run that failed to start or was missed, the reason). The page is a read-only list;
schedules are edited where they belong:

- the schedules of your jobs (edit them in the job),
- image rebuilds (`image:<id>`, from each image's *schedule* on the Images page),
- the drift check (`drift`, from the page Checks; an interval that does not fit a cron, like 90 minutes,
  runs as a true interval),
- the automatic update and vulnerability check (`updates`, when it is switched on under
  *Checks*),
- the nightly certificate renewal (`certificates`, 03:43; present while a certificate with
  automatic renewal exists, see [Certificates](#certificates)).

A due trigger that cannot start because another run is in the way waits in the queue like any other run; after a
restart of Proxer it starts again when it was due less than 30 minutes ago. With one run at a time (*Runs at the same
time* is `1`), or when the queue is full, it waits outside of it for up to 30 minutes and goes before the runs that were
started after it was due; after that it is recorded as *missed*. A job that is disabled while it waits is not
started.

**From Proxer 0.3:** the entries of `schedules.yaml` are moved into job definitions on the first
start (one job per entry, one step, the cron as its schedule). An entry with options that are not
valid (e.g. `reboot: "yes"`) becomes a disabled job without those options; the job's description
says what was dropped. Since 0.8 the file is then **removed** from the workspace (in a commit; the
empty file that 0.4 to 0.7 left behind is removed the same way) and Proxer no longer creates it. A
`schedules.yaml` that does not load is left alone and reported in the system log. `PUT
/api/schedules` is gone: create or change a job with `PUT /api/job-defs/<id>`; `GET /api/schedules`
still lists every trigger.

---

## 11. The workspace and the Code page

The workspace (`/var/lib/proxer/workspace`) is an ordinary git repository:

```
proxer.yaml        settings
vms/<name>.yaml    one file per VM or container
hosts/<name>.yaml  one file per physical host
images/<id>.yaml   one file per image
modules/<id>/      modules, installed from the hub or your own
hub.lock.yaml      what was installed from the hub
sets/<id>/<version>/  what apps are made from
apps/<id>.yaml     apps
integrations/<id>.yaml  connections
certificates/<id>.yaml  certificate definitions
subnets/<id>.yaml  subnets
baseline.yaml      modules every machine gets before its own
dashboard.yaml     what is arranged on the dashboard
energy.yaml        the price of a kWh, and which smart plug measures what
jobs/<id>.yaml     job definitions (pipelines with their schedules and triggers)
AGENTS.md          guide for people and AI agents (rewritten on every start)
.proxer/           runtime data, not in git: runs, drift, updates, vulnerabilities, addresses,
                   the encrypted secret store, SSH known hosts
```

The **Code** page shows every file except `.proxer/` and `secrets.yml`. It is read-only; above a file are the links
to the page that edits it and to the history of this file. **Find a file** narrows the list by a part of the path; on a narrow
screen the list opens with **Other files**.

You can edit the files by hand, because the UI reads them on every request. Afterwards, commit
the change yourself, or wait: Proxer commits everything (`git add -A`) after every run and on
start, as "Proxer". A save in the UI or through the API is a commit of its own: it holds only the
files that save wrote, under the name of who saved, and leaves your edits (staged or not) alone.

```bash
pct enter <CTID>
su - proxer -s /bin/bash
cd /var/lib/proxer/workspace
vim vms/web01.yaml
git commit -am "web01: 4 GB RAM"
```

JSON Schemas for every file type are at `/api/schema/vm`, `/api/schema/image`,
`/api/schema/host`, `/api/schema/module`, `/api/schema/settings`, `/api/schema/baseline`,
`/api/schema/job`, `/api/schema/integration`, `/api/schema/certificate`, `/api/schema/subnet`,
`/api/schema/app` and `/api/schema/app-set`.

A broken YAML file in `vms/` is left out until you fix it: the machine is missing from the lists, and the overview
names the file. A broken `proxer.yaml` or `baseline.yaml` makes most pages fail. Use the API where you can, because it
validates input first.

### Mirror the workspace in a private git repository

The workspace lives in the container. *Settings › Git remote* gives it a second home: a private
repository on GitHub, GitLab, Gitea, Forgejo or any server you reach over SSH. Proxer pushes every
commit there by itself, so the full history of your homelab is also outside the container.

1. **Create an empty private repository** (no README, no licence file: Proxer never overwrites
   what is already there).
2. **Copy Proxer's public key** from the card and add it to that repository as a **deploy key
   with write access** (GitHub: *Settings › Deploy keys › Add deploy key › Allow write access*;
   GitLab: *Settings › Repository › Deploy keys*, *Grant write permissions*). Proxer created this key
   pair for the git remote and uses it for nothing else.
3. **Enter the SSH address**, e.g. `git@github.com:you/homelab.git` or
   `ssh://git@git.example:2222/you/homelab.git`, and the branch (default `main`). **Save & commit**.
4. **Test connection** reaches the remote, signs in and checks that the branch could take the
   workspace's history. It sends nothing.

From now on a push follows every commit: a save in the UI, the end of a run, a commit you made by
hand in the shell is pushed with the next one. The request that made the commit does not wait for
it; several commits in a row go out together. The card shows where things stand:

| Line | Meaning |
|---|---|
| Last push | when the remote last took the history, and up to which commit |
| Not pushed yet | commits the remote does not have yet |
| Last error | why the last push failed |
| Host key | the fingerprint of the remote's SSH host key that Proxer stored |

**Sync now** pushes at once and waits for the result. **New key** replaces the key pair: add the
new public key at the remote and remove the old one. Only admins change the address and use the
buttons; everyone who can open the settings sees the status.

What to know:

- **Only SSH addresses.** HTTPS addresses, local paths and other transports are refused.
- **Proxer only pushes, and never with force.** If the branch on the remote has commits that the
  workspace does not have (somebody pushed there, or the repository was not empty), the push is
  refused, *Last error* says so, and nothing on the remote changes. Use an empty repository or a
  branch of its own, or bring the two histories together by hand in the container
  (`git pull --rebase <address> <branch>` in the workspace, as the `proxer` user with Proxer's key).
  Proxer never pulls: changes made on the remote do not come back by themselves.
- **The host key is trusted at the first contact** and stored. Compare the fingerprint on the card
  with the one your git server publishes (GitHub and GitLab list theirs in their documentation).
  When the remote shows another host key later, Proxer stops pushing and tells you. **Forget host
  key** removes the stored one, and the next contact stores the new one: do that only when you know
  why it changed.
- **A push that failed on the network is tried again** every 15 minutes and with the next commit.
  Other failures (key not accepted, push refused) wait for the next commit or **Sync now**.
- **No secrets are pushed.** `.proxer/` (the encrypted secret store, runs, state) is not part of the
  repository; the files hold only references to secrets. Machine names, addresses and your modules
  are in the repository, which is why it should be private.
- The key pair and the stored host key are in `/etc/proxer/git-sync/` and part of `proxer backup`.
  The private key never leaves the container: it is in no API answer and no log.

The mirror is not a backup of Proxer: it has no secret store and no login data. Keep
[backups](#13-backups-and-restore) as well.

---

## 12. API, tokens and CLI

### API tokens

Create a token under **Settings > Users > API tokens**, or with `pct exec <CTID> -- proxer token create
laptop`. It is shown **once**. Use it as a bearer token:

```bash
export PROXER=https://192.168.1.20:8443 TOKEN=pxr_…   # add -k (or --cacert) for the self-signed cert
curl -s -H "Authorization: Bearer $TOKEN" $PROXER/api/vms
```

Every token has a **scope** and can **expire**:

| Scope | May |
|---|---|
| `read` | `GET` everything except what is for admins (users, tokens, the system log, the audit log, notification tests, machine groups, the login provider, the configuration of Proxer itself) or needs `write` (the import of machines from Proxmox, the proxy hosts read from a proxy), plus the POSTs that change nothing: `/api/preview`, `/api/plan/preview`, `/api/images/preview`, `/api/image-updates/preview`, `/api/job-defs/preview-hosts`, `/api/cron/preview`, `/api/hub/refresh`, `/api/apps/preview`, `/api/app-sets/check`, `/api/secrets/generate` and `/api/secrets/<name>/reveal`. It never changes or deletes a secret, whatever an environment grants it, and does not decide about the use of one (`/api/secret-approvals`). `POST /api/modules/validate` is **not** among them: validating a module draft needs `write`. |
| `write` (default) | Everything a deploy needs: VMs, images, modules, jobs, runs. Not users, tokens, the system log, the audit log or `PUT /api/settings` |
| `admin` | Everything |
| `secrets` | Only the secret store (`/api/secrets*`, `/api/secret-envs`, `/api/secret-approvals`), within the environments the token is granted; for agents and CI that only fetch secrets |

In the secret store every scope is further limited by the environments' access rules
([Secrets: the secret store](#secrets-the-secret-store)). With [two vaults in 1Password](#one-vault-or-two) no scope
reads a secret that is not shared with agents, not even `admin`.

**Changed after 0.24.0:** up to that version, a token with scope `read` could change and delete secrets where an environment
granted it *write*. That now needs the scope `write`, `secrets` or `admin`, and so does approving or withdrawing
the use of a secret. The answer is 403 "the token
'x' has scope 'read', which does not allow PUT /api/secrets/…". The scope of a token cannot be changed: create a new token with
the scope `secrets`, grant it the environment and revoke the old one.

```bash
proxer token create dashboard --scope read
proxer token create ci --scope write --expires-days 90 --deletes alone   # nobody watches it
proxer token create vault-reader --scope secrets
```

Tokens from before scopes existed count as `write`. Give each script or agent its own token, so
that you can revoke them one by one. The Users page shows the scope, the expiry and when each token was
last used. Revoke a token there, or with `proxer token revoke NAME`. Changing the password can
revoke all tokens at once (the CLI's own token `cli` is kept).

Logging out ends the session on the server too: a copied session cookie stops working.

### Deletions that need your approval

A token can have the property **Deletions need approval**. It then creates and changes on its own, but what deletes is
kept until a person approves it. That is meant for AI agents.

**Where you decide:** **Machines > Rollout > Deletions** (`#/rollout/~deletions`). **Approve and delete** asks once more with the list of what goes. The switch to it is there from the first request on; before
that the search and the link on the token card lead to it. A waiting request is also shown on the pages Machines and Rollout, under
*What needs you* on the overview, and a [notification channel](#notifications) can tell you (*Deletion waits for approval*). The page
shows what goes, which disks or data are lost, which token asked and when the request ends.

- **Approve and delete** sends exactly the stored request, once, with the rights of its token.
- **Reject** drops it. Without an answer it ends after 24 hours.
- Before it runs, Proxer looks again. If it would delete something else by now, for example because the machine has
  another disk, nothing happens and the request is dropped.
- While another run is in the way, the request keeps waiting; approve it again later. An approved run never goes into the
  queue: the runs before it could change what it deletes.
- You can decide what you could delete yourself: admins and operators, and for a secret whoever may write in its
  environment. Who may not list that environment does not see the request. Accounts limited to
  [machine groups](#machine-groups) cannot decide, and no token can.

**What counts as deleting**

| Area | Needs approval |
|---|---|
| Runs | `destroy`, `vm-restore`, `module-remove`, `app-remove`, `pbs-apply` (retention); `apply` and `deploy` with `allow_destroy` or `allow_replace`; `dns-apply`, `proxy-apply` and `nas-apply`, unless `delete` is `false`; `app-install` when it takes a switched off part of the app off |
| Workspace | Removing a machine, host, module, image, app, version of an app, job, subnet, certificate or connection, releasing an address, and replacing your own changes with the hub's version |
| Secret store and keys | Deleting a secret or an environment, withdrawing an approval, revoking a job's trigger token, forgetting a host key |
| Jobs | Starting (or repeating) a job with such a step. Saving one that starts by itself: with a schedule, a trigger token, or after a certificate renewal. Removing a step that declares a DNS record, proxy host or share, giving it another name or domain, and other retention rules for a backup server |

Creating, changing, deploying, updating and power on or off do not ask.

**Which tokens ask**

- **New tokens do**, unless you switch it off: the box in the form, or `--deletes alone`. `read` tokens delete nothing, so
  they have it off.
- **Tokens from before this version do not**, so no script stops working after an update. Switch it on per token
  under **Settings > Users > API tokens**, or with `proxer token set NAME --deletes ask`.
- People who are logged in, schedules, trigger tokens and the CLI in the container are not asked.

Such a token cannot change accounts, tokens, machine groups or the login provider, even with the scope `admin`: it could give
itself a token without the property.

**For scripts:** the answer is `202` with `status: waiting_for_approval`, an `id` and the `page`: a link when
**Settings > This Proxer > Public URL** is set, otherwise just *Machines > Rollout > Deletions*. Nothing has been deleted then.
`GET /api/deletions/{id}` has the decision: `waiting`, `running`, `done` (with the `run` it started), `failed`, `rejected`,
`expired` or `changed`. An apply that has nothing to delete answers `409`: send it with `delete: false`, or without
`allow_destroy` and `allow_replace`. At most 20 requests of a token wait at a time.

**What it does not catch.** Proxer looks at its own actions, not at what a script does. A module or a `command` step can delete
with shell commands of its own. An entry that a token drops from a machine, app or connection it saves can make a later
apply by a schedule remove the DNS record, proxy host or share that belonged to it. Limit such a token to some machines
if that is too much, and keep [backups](#21-backups-of-the-machines).

### MCP server for AI agents

Proxer is also an **MCP server** (Model Context Protocol), so an AI agent such as Claude Code, Codex,
Hermes Agent, Claude Desktop or any other MCP client can drive it as a set of tools. Endpoint:
`https://<proxer>:8443/api/mcp` (Streamable HTTP, JSON answers), authenticated with an API token.

```bash
# Claude Code (the container's self-signed certificate: trust it, or use NODE_EXTRA_CA_CERTS)
claude mcp add --transport http proxer https://192.168.1.20:8443/api/mcp \
  --header "Authorization: Bearer pxr_…"
```

Any other client takes the same two values: the URL, and the header `Authorization: Bearer pxr_…`.
A complete setup with Hermes Agent, its permissions and how to look for errors with it: [hermes.md](hermes.md).

**What an agent can do.** Everything the UI can, except managing accounts: the 220 tools cover every
route of the API that is not on the short list below.

| Area | Tools |
|---|---|
| Orientation | `guide`, `whoami`, `proxer_info`, `doctor`, `proxmox_check`, `get_proxmox_connection`, `proxer_update_check`, `get_schema`, `list_actions` |
| Machines | `get_what_runs`, `get_map`, `get_dashboard`, `save_dashboard`, `find_dashboard_logos`, `get_documentation`, `get_documentation_folder`, `test_documentation_folder`, `set_documentation_folder`, `write_documentation`, `choose_documentation_version`, `new_documentation_key`, `forget_documentation_host_keys`, `get_needs`, `list_vms`, `get_vm`, `status`, `get_vm_status`, `save_vm`, `preview_vm`, `plan_vm`, `get_login_script`, `copy_vm`, `rename_machine`, `tag_machines`, `delete_vm`, `open_changes`, `rollout_preview`, `plan`, `get_drift`, `adopt_drift`, `list_nodes`, `list_container_templates` |
| Physical hosts | `list_hosts`, `get_host`, `save_host`, `preview_host`, `delete_host`, `get_host_bootstrap`, `check_host`, `forget_host_key`, `get_host_analysis`, `analyze_host`, `import_host_apps` |
| Subnets and addresses | `list_subnets`, `get_subnet`, `save_subnet`, `delete_subnet`, `next_free_address`, `reserve_address`, `release_address`, `scan_subnet` |
| Import of Proxmox VMs | `import_candidates`, `import_preview`, `import_vms`, `manage_imported_vm`, `list_foreign_guests`, `link_appliance` |
| Modules and baseline | `list_modules`, `get_module`, `list_step_types`, `validate_module`, `save_module`, `delete_module`, `get_baseline`, `save_baseline`, `get_variables`, `get_usage` |
| Apps | `list_apps`, `get_app`, `get_survey`, `make_survey`, `app_offers`, `preview_app`, `save_app`, `forget_app`, `list_app_sets`, `get_app_set`, `check_app_set`, `save_app_set`, `delete_app_set`, `list_running_apps`, `draft_app_set`, `share_app_set`, `submit_app_set` |
| Hub | `hub_search`, `hub_list`, `hub_refresh`, `hub_updates`, `hub_preview`, `hub_install`, `hub_update`, `hub_remove`, `hub_install_set`, `hub_app_set_preview`, `hub_install_app_set`, `hub_image_preview`, `hub_add_image`, `hub_update_image` |
| Images | `list_images`, `image_catalog`, `preview_image`, `save_image`, `delete_image` |
| States | `list_states` |
| Runs | `start_job`, `get_job`, `get_job_output`, `list_jobs`, `cancel_job`, `rerun_job` |
| Deletions that wait for a person | `list_deletions`, `get_deletion` |
| Job definitions and schedules | `list_job_defs`, `get_job_def`, `save_job_def`, `change_job_step`, `delete_job_def`, `run_job_def`, `preview_hosts`, `list_checks`, `get_summary`, `send_message`, `list_schedules`, `cron_preview` |
| Updates and services | `get_updates`, `get_vm_updates`, `preview_image_update`, `save_image_update`, `get_vulnerabilities`, `get_service_checks`, `get_space`, `get_sizing`, `set_sizes` |
| Connections | `list_integrations`, `list_integration_types`, `get_integration`, `save_integration`, `delete_integration`, `test_integration`, `add_dns_record`, `add_dns_machines`, `move_dns_to_job`, `adopt_dns_record`, `get_proxy`, `get_proxy_options`, `add_proxy_host`, `move_proxy_to_job`, `adopt_proxy_host`, `list_proxy_import`, `preview_proxy_import`, `import_proxy_hosts`, `get_nas`, `get_nas_overview`, `adopt_nas_item`, `list_nas_shares`, `share_nas_folder`, `add_nas_folder`, `move_nas_to_job`, `list_nas_updates` |
| Energy | `get_energy`, `get_energy_history`, `get_energy_config`, `save_energy_config`, `list_energy_sensors` |
| Backups of Proxer itself | `get_own_backup`, `run_own_backup`, `set_own_backup_target` |
| Backups | `list_backups`, `get_backup_server`, `get_backup_setup`, `create_backup_setup`, `sync_backup_jobs` |
| Restore tests | `list_restore_tests`, `get_restore_test`, `look_at_restore_copy`, `add_restore_note`, `finish_restore_test` |
| Certificates | `list_certificates`, `get_certificate`, `save_certificate`, `delete_certificate` |
| Secret store | `list_secrets`, `get_secret`, `reveal_secret`, `put_secret`, `delete_secret`, `generate_secret`, `list_secret_envs`, `secrets_usage`, `secrets_audit`, `list_secret_approvals`, `approve_secret_use`, `revoke_secret_approval`, `list_discord_webhooks`, `test_discord_webhook` |
| Workspace and history | `list_files`, `read_file`, `history`, `get_commit`, `preview_restore`, `restore_file`, `pending_commits`, `get_git_remote`, `get_settings`, `get_secret_store_status` |
| Admin token only | `save_settings`, `list_notification_events`, `get_logs`, `get_audit_log`, `test_git_remote`, `sync_git_remote`, `new_git_remote_key`, `forget_git_remote_host_keys` |

**How an agent learns to use it.** It needs no knowledge of Proxer in advance:

- The server's `instructions` (sent at `initialize`) describe the cycle every change follows: read, change
  the spec, preview, run, verify.
- `guide` explains the concepts and has one topic per kind of work, each a step list that names the tools in
  order: `start`, `machines`, `addresses`, `software`, `apps`, `contribute` (a module or app of your own into the
  hub), `images`, `runs`, `updates`, `import`, `connections`, `backups`, `restore-tests`, `jobs`,
  `secrets`, `safety`, `files` (every workspace file format) and `limits`. The same texts are MCP
  resources (`proxer://guide/<topic>`).
- `get_schema` gives the JSON Schema of every workspace file, `list_actions` every action of a run with
  what its target is and the schema of its options.
- `get_job` with `wait` (seconds, at most 55) answers when the run has ended, so an agent follows a run
  without a stream.
- Every tool carries the MCP annotations `readOnlyHint` and `destructiveHint`, which clients use to ask
  for confirmation. Tools that need a person's consent say so and take `confirm: true`.

**What it may do.** Each tool is one REST call made **with the agent's own token**, so nothing new is
allowed: a `read` token only sees and can only use the reading tools, a `write` token also the ones that
change the spec and start runs, a `secrets` token only the secret-store tools (within the environments it
was granted), and every change is a git commit with the token's name as author. Machine groups limit a
token to some machines here as everywhere. If the token's [deletions need
approval](#deletions-that-need-your-approval), a call that deletes answers that it waits, and `get_deletion` has the decision.
The tools of the last row need an `admin` token, and so do `manage_imported_vm`, `submit_app_set` and
`set_own_backup_target`. Give each agent its own token so you can revoke it alone.

**What has no tool, on purpose** (`guide('limits')` gives an agent the same list):

- Approving or rejecting a deletion.
- Accounts and access: users, API tokens, machine groups, the OpenID Connect login, who may reach a
  secret environment, and a job's trigger token. An agent with an admin token could otherwise give itself
  more rights. These stay with a person, in the UI or the CLI.
- Testing a notification channel (Notifications page), uploading a module archive (an agent writes a module with
  `save_module`), logging in and out, the configuration of Proxer itself (Settings > Proxer service), and its update
  (`proxer_update_check` only reads).

### Common API calls

| Method and path | Purpose |
|---|---|
| `GET /api/vms`, `GET /api/vms/{name}` | Spec, stored secret names, address, drift count |
| `PUT /api/vms/{name}` | Create or change a VM (validated, committed) |
| `DELETE /api/vms/{name}` | Remove a VM from the spec |
| `GET /api/vms/{name}/login-script` | The script that sets up [Proxer's login](#users-and-proxers-own-login) on a VM Proxer cannot get into |
| `GET /api/vms/{name}/copy` | A draft for another machine like this one, with notes on what it leaves out. Saves nothing |
| `POST /api/machines/{name}/rename` | Another name, everywhere: `{"name": "shop"}`. Starts the run `vm-rename`; `"run": false` does not |
| `POST /api/machines/tags` | Tags of several machines in one commit: `{"machines": ["web01", "web02"], "add": ["prod"], "remove": []}` |
| `POST /api/preview` | What a VM spec would mean (YAML, Proxmox settings, module steps) |
| `GET /api/plan` | Current plan |
| `GET /api/open-changes` | What is saved but not rolled out yet, per machine |
| `GET /api/states` | The one state of every machine and app, the reason and the next step ([States](#states-of-machines-and-apps)) |
| `GET /api/documentation`, `GET /api/documentation/zip` | The homelab as notes for Obsidian: the pages, and all of them as a ZIP |
| `GET /api/rollout[?vm=]` | Rollout preview by stage (spec, Proxmox, guests, verify) |
| `POST /api/mcp` | MCP server (JSON-RPC) for AI agents, see above |
| `POST /api/jobs` | Start an ad-hoc run: `{"action": "deploy", "target": "web01", "options": {}}`. 409 when another run is in the way; the body names it (`job: {id, action, target}`). With `"queue": true` the run waits instead (`waiting`, `position`, `waits_for`, `waits_why`); 409 then only when 20 runs wait already |
| `GET /api/jobs/{id}`, `GET /api/jobs/{id}/stream` | Result of a run (`status`: `queued`, `running`, `succeeded`, `failed`, `cancelled`), live log (Server-Sent Events) |
| `GET /api/jobs/{id}/output/{n}` | What one step of a run did in full: command, output, exit code. `n` is in the step's event |
| `POST /api/jobs/{id}/cancel`, `POST /api/jobs/{id}/rerun` | Cancel a run (it stops before its next step, with `{"now": true}` the step in work is ended too; a waiting one never starts); start it again |
| `GET /api/job-defs`, `PUT /api/job-defs/{id}`, `POST /api/job-defs/{id}/run` | Job definitions; create or change one; start a run of it |
| `GET /api/secret-store` | How the exchange with 1Password goes: last look, last error, what waits or was refused. A token with the scope *read* is enough; no values, no vault names |
| `GET /api/secrets`, `POST /api/secrets` | Secret store: metadata of every entry; create one (`{"name": "db/main", "kind": "password", "generate": true}`) |
| `POST /api/secrets/{name}/reveal` | The value (needs read access to the entry's environment; every reveal is audited) |
| `GET /api/drift`, `POST /api/drift/adopt` | Drift report; adopt one field: `{"vm": …, "field": …, "expected": <the item's current>}`. 409 with `current` when Proxmox has another value by now |
| `GET /api/drafts`, `GET/PUT/DELETE /api/drafts/{id}` | [Drafts](#create-a-machine) of new machines and apps: `{"kind": "machine", "data": {…}}`; `left_out` names the passwords that were not kept |
| `POST /api/plan/preview` | The Proxmox plan for one VM spec as given (unsaved): `changes`, `replace`, `unmanaged`, `warnings` ([what does not fit](#does-it-fit)) |
| `GET /api/guests` | VMs and containers on Proxmox that are not in Proxer, to look at; `sees_all` = whether Proxmox shows Proxer all of them, `command` = what gives it that right |
| `POST /api/guests/{vmid}/appliance` | Link one of them as an appliance: `{"name": "nas", "address": "192.0.2.20", "web": "https://{address}"}`. Needs write access. Nothing on Proxmox changes |
| `GET /api/import/vms`, `POST /api/import/vms/preview`, `POST /api/import/vms` | Import existing Proxmox VMs: list, preview (`{"vmids": [101], "names": {"101": "web"}}`), write the spec files (`"confirm": true`). Needs write access. Nothing on Proxmox changes |
| `POST /api/vms/{name}/manage` | Hand an imported VM over: adds the `proxer` tag on Proxmox (`{"vmid": 101, "confirm": true}`); admins only |
| `GET /api/updates`, `GET /api/vms/{name}/updates` | Last update check (apt packages, reboot, docker stacks and images) |
| `POST /api/image-updates/preview`, `POST /api/image-updates` | A newer version of a container's image: what changes where; save it |
| `GET /api/vulns` | Known vulnerabilities from the last scan (`?severity=`, `?fixable=true`) |
| `GET /api/images`, `PUT /api/images/{id}`, `DELETE /api/images/{id}` | Images and built versions (all of them; there is no GET for one image); create or change one; remove one (409 while a machine uses it) |
| `GET /api/modules`, `GET /api/modules/{id}` | Modules (with errors, YAML and files) |
| `GET /api/variables` | Every variable: settings, baseline inputs, effective inputs per machine with their source (secrets only as set/unset), template context |
| `GET/PUT /api/settings`, `GET /api/schedules` | Settings (PUT: admins); every cron trigger with next and last run |
| `GET /api/status`, `GET /api/nodes` | Live state from Proxmox |
| `GET /api/subnets`, `PUT /api/subnets/{id}`, `POST /api/subnets/{id}/scan` | Subnets with every address in use; create or change one; look for unknown devices |
| `GET /api/subnets/{id}/next`, `POST /api/subnets/{id}/reservations` | The next free address (only a look); reserve one (`{"note": "Printer"}`, optionally `address`) |
| `GET /api/container-templates` | The system templates a container can be made from (its `image`) |
| `GET /api/doctor`, `GET /api/proxmox/check` | Readiness checks, connection test |
| `GET /api/history`, `GET /api/files`, `GET /api/files/content?path=…` | Git history and workspace files |
| `GET /api/history/<hash>` | One commit: files, diff, runs that started from it |
| `GET /api/history/<hash>/restore?path=…`, `POST /api/history/<hash>/restore` | What bringing a file back to its version of that commit would do; do it (a machine, a host, a job, the baseline; one new commit) |
| `GET /api/history/pending` | Changes that are saved but not committed yet |

Job actions: `plan`, `apply`, `deploy`, `configure`, `check`, `image-build` (target:
image id), `power` (target: VM, `options.action`: `start`, `stop`, `shutdown`, `reboot` or
`reset`), `drift` (option `guests`, default true: also check the modules on the guests that
opted in), `updates` (target: VM or none; option `vulns`, default true: also scan for known
vulnerabilities), `upgrade` (target: VM, or `options.all: true`, or `options.machines`; options `apt`, `packages` (only
these apt packages), `docker`, `stacks` (list of names, or `null` for all), `prune`, `reboot`
(when the machine asks for it), `force_reboot` (in any case, only with a target),
and for a [staged update](#staged-updates) `pilot` (a machine name) and `health_timeout` (seconds, 10 to
1800, default 120)),
and `destroy` (needs a target, or `options.all: true` for every VM in the spec). Options for
`apply` and `deploy` are `allow_destroy`, `destroy_vmids`, `allow_replace` and `replace_vms`. These
are the options of ad-hoc runs; in the steps of a job definition they are refused.
`configure`, `check`, `power`, `updates` and `upgrade` also take several machines: no target, and
`options.machines: ["web01", "web02"]` (a step of a job has its host scope for this).
The other actions a job step can have ([section 9](#9-jobs-pipelines-runs-and-history)), such as
`vm-backup`, `restore-test`, `certificate` or `dns-apply`, can be started the same way. Only in jobs
are `backup` (or `proxer backup`), `dns-record`, `dns-machines`, `proxy-host`, `nas-share`, `command`, `http` and `wait`.

With `allow_replace`, pass the replacements you checked in the plan as `replace_vms` (the UI does):
one entry per VM, `{"vmid": 120, "changes": [{"field", "current", "desired", "loses"}]}`, with the
`replace` changes of `GET /api/plan` as they are. A run plans again when it starts. When that plan
would replace a VM that is not in the list, or one of them for another reason or with other disks
(`loses` names every disk of the VM), the run fails before it changes anything and its log says what
differs: look at the plan again and confirm what it shows now. An entry without `changes` holds for
the VM ID alone. Without `replace_vms` a replace needs a target machine (`"target": "web01"`): a run
over everything with only `allow_replace` replaces nothing and fails. Starting the same run again
keeps its list, so it can only replace what was confirmed for it.

With `allow_destroy`, pass the VM IDs you checked in the plan as `destroy_vmids` (the UI does). Add
`destroy_vms`, one entry `{"vmid": 130, "loses": [...]}` per machine with the `loses` of its `destroy` change:
a machine that has another disk by the time the run gets to it is kept, and the run fails.
Nothing is destroyed while a file under `vms/` does not load: fix the file first (the plan lists it
as an error).
The same holds while two files under `vms/` describe the same VM (the same `vmid` or the same
`name`, which a hand edit in git can produce): the plan shows an error with both file names, these
machines are left alone, and nothing is destroyed or replaced until one of the files is removed.
Without the list Proxer destroys at most 3 VMs that left the spec, and none when the spec has no
VMs at all, so a wrong or empty workspace cannot wipe the cluster.

The interactive OpenAPI page is at `/api/docs` (the "API docs" link beside the API tokens), the schema at
`/api/openapi.json`. Both need a login.

Example: create a VM with Docker and deploy it.

```bash
curl -s -H "Authorization: Bearer $TOKEN" -X PUT $PROXER/api/vms/web01 \
  -H 'Content-Type: application/json' \
  -d '{"name": "web01", "image": "ubuntu-24.04", "cores": 2, "memory_mb": 2048,
       "modules": [{"id": "docker"}]}'
curl -s -H "Authorization: Bearer $TOKEN" -X POST $PROXER/api/jobs \
  -H 'Content-Type: application/json' -d '{"action": "deploy", "target": "web01"}'
```

For AI agents, the workspace's `AGENTS.md` explains the layout and the rules.

### CLI in the container

Run these as root in the container (`pct enter <CTID>`) or from the host with `pct exec <CTID> --
proxer …`. The commands run as the `proxer` user.

| Command | Purpose |
|---|---|
| `proxer doctor` | Readiness checks |
| `proxer plan` | Show the plan |
| `proxer apply [VM] [--allow-destroy] [--allow-replace [--replace-vmid ID]...]` | Apply. `--allow-replace` needs the VM by name (`proxer apply web01 --allow-replace`) or the VM IDs from `proxer plan` (`--replace-vmid 120 --replace-vmid 121`); alone it replaces nothing and the run fails (up to 0.12 it replaced whatever the plan held when the run started) |
| `proxer deploy [VM] [--allow-destroy] [--allow-replace [--replace-vmid ID]...]` | Apply and configure, with the same rule |
| `proxer configure [VM] [--check]` | Run the modules (or check them) |
| `proxer drift` | Drift check |
| `proxer app list`, `proxer app install ID`, `proxer app remove ID` | Apps: every app and whether it answers; set one up on its machine; take it off again (data stays) |
| `proxer services [VM]` | Do the services answer? Asks the service checks of one machine or of all |
| `proxer image build ID` | Build an image |
| `proxer hub list [--installed] [--updates]`, `proxer hub install ID[@VERSION]` / `--set ID` / `--app-set ID`, `proxer hub update [ID] [--keep\|--replace]`, `proxer hub remove ID`, `proxer hub refresh` | The [hub](hub.md): what it offers, install, update, remove |
| `proxer dns check [CONNECTION]`, `proxer dns apply [CONNECTION] [--keep]` | Check or apply the DNS records of one connection, or of every enabled DNS connection (`--keep`: do not remove records that are no longer wanted) |
| `proxer proxy check [CONNECTION]`, `proxer proxy apply [CONNECTION] [--keep]` | Check or apply the proxy hosts and certificates of one proxy connection, or of every enabled one (`--keep`: do not remove hosts and certificate uploads that are no longer wanted) |
| `proxer nas check [CONNECTION]`, `proxer nas apply [CONNECTION] [--keep]` | Check or apply the datasets, volumes and shares of one NAS connection, or of every enabled one (`--keep`: do not remove shares that are no longer wanted) |
| `proxer vm-backup [MACHINE] [--storage NAME]` | Back up one machine, or every one, with Proxmox |
| `proxer pbs check [CONNECTION]`, `proxer pbs apply [CONNECTION]` | Check or apply retention, garbage collection and verification of one backup connection, or of every enabled one |
| `proxer cert issue ID [--force]`, `proxer cert renew [--force]`, `proxer cert list` | Issue or renew one certificate, renew every certificate that is due, list state and expiry |
| `proxer token create NAME [--scope read\|write\|admin\|secrets] [--expires-days N] [--deletes ask\|alone]`, `proxer token set NAME --deletes ask\|alone`, `proxer token list`, `proxer token revoke NAME` | API tokens |
| `proxer user add NAME [--role admin\|operator\|viewer] [--stdin]`, `proxer user list`, `proxer user remove NAME` | Further logins with a role |
| `proxer set KEY VALUE` | Change one setting in `proxer.yaml` (validated and committed), e.g. `proxer set drift_interval_min 30` |
| `proxer trust [--endpoint URL] [--ca FILE] [-y]` | Bind the Proxmox token to an endpoint and pin its certificate |
| `proxer passwd [--stdin] [--user NAME]` | Set the password of `admin`, or of the user NAME |
| `proxer backup [--dest DIR] [--keep N]`, `proxer backup --set-passphrase [--stdin] [--force]`, `proxer restore FILE [--force] [--passphrase-file FILE] [--backup-token]` | Backups ([section 13](#13-backups-and-restore)); FILE can also be a copy on the NAS: `server:/share` (the newest) or `server:/share/<archive>` |
| `proxer version` | Version |
| `proxer-update` | Update Proxer (saves a rollback point first) |
| `proxer-rollback` | Go back to the state before the last update (`--list` shows the rollback points) |

The job commands talk to the running service and print its log. They use `$PROXER_TOKEN`, or a
token named `cli` that is created on first use and stored in `/etc/proxer/cli.token`.

---

## 13. Backups and restore

`proxer-backup.timer` runs `proxer backup` every day and keeps 14 archives in
`/var/lib/proxer/backups/`. You can also create a job with a `backup` step and a cron schedule
([section 9](#9-jobs-pipelines-runs-and-history)), run `proxer backup` by hand, or press **Back up now** on the page
**Backups** (card *Proxer itself*).

An archive contains the **whole workspace**, including git history, job logs and the encrypted
secret store, and `/etc/proxer`, including the Proxmox token, the SSH private key, the login, the
API tokens and the **secret store's key**. Vault and key are always saved together, so a restore
opens the vault again (`proxer restore` warns if it does not, and `proxer doctor` checks the key).
Because the key is inside, an archive is as sensitive as all your secrets.

The backup does not contain your VMs: [Backups of the machines](#21-backups-of-the-machines) covers those. It also leaves
out Certbot's working folder `/var/lib/proxer/acme`: the certificates themselves are in the secret
store, and the folder is re-created by the next renewal ([Certificates](#certificates)).

### Copies on the NAS

The archives are on the disk of the container: when it is lost, so are they. Proxer can put every backup on an **NFS share**
as well. **Backups > Proxer itself > Copy to the NAS…** offers two ways (the button is locked, with the reason, while
the backups are not encrypted):

- **On a connected TrueNAS** ([section 20](#20-external-services-truenas)): name a dataset (`tank/proxer`). Proxer creates it and
  a share that only Proxer's own address may mount, and makes the first copy.
- **A share that is there already**, on any NAS: `nas.lab:/mnt/tank/proxer`. It has to let the address of the Proxer
  container in and give it the rights of root (`no_root_squash`, on TrueNAS "maproot user: root").

From then on every backup is copied: the nightly one, those of a job and those by hand (not with `--dest`). Proxer reads
each copy back and compares it before it gets its name. Then it removes the oldest copies beyond **Copies to keep**
(30; 0 = all). It only touches files that are named like its own archives. The setting is `own_backup` in `proxer.yaml`:

```yaml
own_backup:
  nfs: nas.lab:/mnt/tank/proxer     # empty = no copies
  keep: 30
```

- **Only encrypted archives are copied.** NFS is not encrypted, and an archive holds all secrets. Set a passphrase first
  ([below](#encrypted-backups)).
- When a copy fails, the archive in the container is still there. The card says why, `proxer backup` ends with an error, and
  the event *backup failed* goes to your notification channels.
- Nothing is mounted: an unprivileged container may not mount NFS. Proxer speaks NFS version 3 itself, so the server has to
  offer version 3 (TrueNAS does by default).
- When the container gets another address, open **Change…** and save again: the new address replaces the old one. For a share
  you made yourself, correct it on the NAS.
- **One folder per Proxer.** Proxer marks the folder with a file `.proxer-owner` and refuses one that another Proxer uses:
  each would remove the other's copies. The mark is part of the backup, so a restored Proxer goes on with its folder. A share
  that lets others in as well is refused too when Proxer is to manage it.

### The last backup before a replace

A replace deletes the VM with all its disks before the new one is cloned, and neither `proxer backup`
nor a rollback point of the Proxer container holds guest data. So Proxer looks for the newest
finished backup of the VM on the backup storages of its Proxmox node (vzdump on a directory, NFS or
Proxmox Backup Server storage) and says what it found: in the plan next to the `replace` change, in
the confirmation on the Rollout page, and in the log of the run right before the VM is stopped.

| Found | Meaning |
|---|---|
| `current` | A backup that is at most "Current means at most (hours)" old, with time and storage |
| `stale` | The newest backup is older than that |
| `missing` | The backup storages were read and hold no backup of this VM |
| `unknown` | A backup storage, or the list of storages, could not be read. That is no proof either way |

A backup whose verification failed (Proxmox Backup Server) does not count. This check only reads: it
creates no backup, restores nothing and does not test whether the backup can be restored. A
[restore test](#restore-test-does-the-backup-really-work) does that.

The rule is a setting (Settings, or `proxer set replace_backup block`):

- `warn` (default): the replace you confirmed happens; the log line starts with `!` unless the backup
  is current.
- `block`: without a `current` backup the VM is not replaced. The run asks again right before it
  would stop the VM and fails for this machine with "not replacing: no current backup"; the old VM
  is kept as it is. `unknown` blocks too.
- `off`: no check.

A machine can have a rule of its own: **Backup before this VM is replaced** (or *container*) under Basics on its page
(`replace_backup: block`, `warn` or `off` in its file) holds for that machine instead of the setting. So the one machine whose data must not be lost is never replaced without a current backup
while the rest only warn, or the other way round a test machine is let through. The plan says which rule holds
(`backup.rule`). A machine that was removed from the spec has no file any more: for its destroy the setting counts,
and a destroy is never blocked by this rule, only shown with the last backup.

Proxer's API token needs read access for this: `Datastore.Audit` on the backup storage
(`/storage/<id>`), and Proxmox shows the backups of a VM only to a token that may back up that VM
(`VM.Backup`) or manage the storage. The role the installer creates is limited to Proxer's pool and
does not include a backup storage, so the answer is `unknown` until you grant that.

### Encrypted backups

Backups are encrypted when the passphrase file `/etc/proxer/backup.pass` exists (mode 600, owned
by the `proxer` user; another path with `PROXER_BACKUP_PASSPHRASE_FILE` in `proxer.env`). The
archive is then called `proxer-YYYYmmdd-HHMMSS.tar.gz.enc`; without the file it is a plain
`proxer-YYYYmmdd-HHMMSS.tar.gz`. `--keep` counts both kinds together.

- A **new install** creates the file with a random passphrase and shows it once at the end of the
  installation (`PROXER_BACKUP_ENCRYPT=no` skips this).
- An **existing install** keeps writing plain archives after an update, and `proxer doctor` (and
  Settings > "Ready to roll out?") warns that backups are unencrypted. Turn encryption on with:

  ```bash
  proxer backup --set-passphrase            # random passphrase, printed exactly once
  proxer backup --set-passphrase --stdin    # or your own (one line, at least 12 characters)
  ```

  `--force` replaces an existing passphrase file; archives made before still need the old
  passphrase. Old plain archives stay restorable; delete them once an encrypted one exists if
  they should not lie around.

**Store the passphrase somewhere else**, for example in a password manager. It is independent of
the secret store's key, it is never written into an archive, and the passphrase file is left out
of the backup. Whoever has an archive but not the passphrase cannot read it; that includes you
after the container is lost. While the container exists, the passphrase can be read from
`/etc/proxer/backup.pass`.

Copy the archives off the host, for example with `scp` or onto a mounted share. A plain archive
must be treated like a password file. Alternatively, back up the whole container with vzdump or
PBS (that copy contains the passphrase file and is not encrypted by Proxer).

How it is encrypted: the key is derived from the passphrase with scrypt (N=2^17, r=8, p=1, random
salt), and the tar.gz is encrypted in 1 MiB pieces with AES-256-GCM. Every piece is authenticated
together with the file's header and its position, so a changed, shortened or reordered file is
refused. The exact layout is described at the top of `backend/proxer/backup.py`.

### Restore

You need the archive and its passphrase. After losing the container:

1. Install Proxer again ([section 2](#2-installation)). A new install already has a small workspace
   and its own login; the restore replaces both (that is what `--force` is for).
2. Copy the archive into the container, to a place the `proxer` user can read. The `proxer` command
   always runs as that user, so a file in `/root` does not work. On the Proxmox host:

   ```bash
   pct push <CTID> proxer-20261213-030000.tar.gz.enc /var/lib/proxer/restore.tar.gz.enc
   pct exec <CTID> -- chown proxer:proxer /var/lib/proxer/restore.tar.gz.enc
   ```
3. Restore inside the container (`pct enter <CTID>`):

   ```bash
   systemctl stop proxer
   proxer restore /var/lib/proxer/restore.tar.gz.enc --force
   systemctl start proxer
   rm /var/lib/proxer/restore.tar.gz.enc
   proxer doctor
   ```

With copies on the NAS, steps 2 and 3 need no file: `proxer restore nas.lab:/mnt/tank/proxer --force` takes the newest copy,
`proxer restore nas.lab:/mnt/tank/proxer/<archive> --force` that one. The share has to let the address of the new container in. From a share only encrypted archives are
restored: the passphrase proves that they are yours.

`proxer restore` recognises an encrypted archive by itself. It takes the passphrase from
`--passphrase-file FILE`, else from this machine's passphrase file if that one opens the archive,
else it asks for it in the terminal. The archive is checked completely before anything is touched:
a wrong passphrase or a damaged or cut off file gives an error and changes nothing. It also refuses
to run while the Proxer service is running.

What is different after a restore into a new container:

- **Login:** users, passwords and API tokens are those of the backup. The admin password that the
  new installation showed no longer works.
- **Proxmox API token:** the new container keeps its own token and Proxmox CA. The host installer
  creates a new token and removes the old one, so the token in the archive no longer works. If you
  did not let the installer create a token, the one from the archive is restored.
  `--backup-token` takes the archive's token (and CA) in any case.
- **Proxmox address:** it comes from the backup, like all settings. If the host has a new address,
  `proxer doctor` says that the token is bound to another endpoint: run `proxer trust --endpoint URL` with the new one.
- **Backup passphrase:** the new container has its own (or none), because the file is never part of
  a backup. To keep using yours for new backups, run
  `proxer backup --set-passphrase --stdin --force` and type it in.
- **Certificate of the web UI:** it is the old one, with the old name and IP address. For a new
  self-signed one, delete `/etc/proxer/tls/proxer.crt` and `proxer.key` and run
  `proxer-update`.
- **`proxer.env`:** it is not in the backup. Add what you had changed there (Settings > Proxer service,
  or by hand) again.

A restore that fails half-way puts the previous workspace and config files back. A backup refuses
a workspace or config folder that holds symbolic links or special files and names them, because a
restore would not accept them.

Afterwards, open the **Rollout** page (or run `proxer plan`) and read the plan. Proxer finds the
VMs again by their VM IDs.

Be careful with an *empty* or outdated workspace. VMs that are tagged `proxer` but missing from
the spec appear as `destroy` in the plan. Never tick "Allow destroying" until the plan looks right.

---

## 14. Updating Proxer

Proxer is installed as a **release**: a tag `vX.Y.Z` of the repository. An install or update
takes exactly that source and exactly the dependency versions recorded in it: the Python packages
from `backend/requirements.lock` (every file is checked against its SHA-256 hash, wheels only) and
the UI's packages from `frontend/package-lock.json` (`npm ci`).

### New releases

Proxer looks for a new release once a day. When there is one, admins see **Update X.Y.Z** at the foot of the side bar (on
a phone in the line on top), and channels with the event *New release of Proxer* get one message per version. Nothing is
installed by itself. The interval is under **Activity > [Checks](#10-checks-and-schedules)**; *off* stops the look. It asks
the repository for its tags and, for one on github.com, for the release notes, and sends nothing about your installation.

### Update in the web UI

**Settings > Proxer update** shows the new version, its **breaking changes** first, and what changes in every release from
yours to the newest. Every account that is not limited to some machines can read it; an admin starts the update with **Update now**:

1. The dialog looks once more and names both versions. With breaking changes you tick that you have read them. When the
   notes of a release could not be read, they are **not known**, which is not "none", and you confirm that instead.
2. The page shows each step with the log. Proxer is offline for about a minute; the page waits and then loads the new
   version by itself. You can close it, the update goes on without it.
3. If the update fails, Proxer goes back to the version before by itself. The page says so, with the reason and the log.

Your machines are not touched. Proxer saves a [rollback point](#run-the-update-in-a-terminal) first, but **no snapshot of the
container**: only the Proxmox host can take one. Make it there first, or use the installer below, if you want one.

It cannot start while a run is going or waiting, and no run starts until it is done; schedules that are due wait. The page says
why when it is not possible at all:

- The installation is pinned to a version, follows a branch or came from a local checkout. Such an installation is updated in a
  terminal, because the button only knows "the newest release".
- The repository is not a public one on github.com.
- There is too little free disk space.
- **The first time:** an update from 0.23 or older is made in a terminal once. It installs the part that runs the updates.

The web service has no rights to update anything: it leaves a request with a version, and a program of root's checks it and
runs the update. Only releases with a valid signature are installed this way. An API token cannot start it, an AI agent
neither. If the page shows no progress for minutes, `journalctl -u proxer-self-update` in the container says what is
going on.

### Check before you update

The same page shows what an update would do on this installation.

| Line | What it shows | Where it comes from |
|---|---|---|
| Installed | version, commit and the repository (or "a local source checkout") | the running program and `/opt/proxer/src` |
| An update installs | the version `proxer-update` would install: the newest release, the pinned release, or the branch | what the install follows is read from `/usr/local/bin/proxer-update` (the file is read, never run); the newest release from the repository |
| Free disk space | free and total space of the container's file system, red when it is less than about 1 GiB plus the size of the last rollback point (a rule of thumb) | the file system |
| Last rollback point | version, date and size | `/opt/proxer/rollback-points`, a list the installer writes with every rollback point from this release on (the points themselves are readable by root only) |
| Container snapshot and host storage | always "not available" | they belong to the Proxmox host; `proxer.sh` reports them when it runs |
| What changes | the releases after the installed one up to the one an update installs, with their notes | release notes from the public API of github.com, for a repository there |

Opening the page reads local facts and the last answer of the repository. **Check for updates** asks the repository for its
releases (one `git ls-remote`, and the release notes for a repository on github.com); every
click asks again. What the page cannot read is marked "not available" with the reason,
never guessed:

- **Up to date** and **update available**: the installed and the newest (or pinned) release are compared.
- **Offline**, or a private repository whose access token only root has: the releases could not
  be read; the local lines stay.
- **A local source checkout** (`proxer.sh --source`): there is no repository to ask; an update
  installs the checkout you pass.
- **Rollback point not available**: the install was last updated by an installer before this
  release. `proxer-rollback --list` (as root in the container) shows the points.

The same answer is `GET /api/update` (`?lookup=true` asks the repository) and the MCP tool
`proxer_update_check`.

### Run the update in a terminal

This way also takes a snapshot of the container. The simplest is to **run the installer again** on the Proxmox host, exactly as for the first
install:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Bernotese/proxer/main/install/proxer.sh)"   # variant a
bash /root/proxer/install/proxer.sh                       # installed with variant b (the container clones)
bash /root/proxer/install/proxer.sh --source /root/proxer # installed with variant c (after `git pull` or a checkout of the tag)
```

It finds the container tagged `proxer` and offers to update it instead of creating a new one;
the dialog also lets you choose another release than the latest
(`-y` updates without asking; `PROXER_CTID` picks one of several, `--new` creates another install,
`PROXER_VERSION=X.Y.Z` names the release; without it the container gets the latest release and
follows releases from then on, also when it was pinned to one before). Then it

1. takes a snapshot of the container, `proxer-pre-update-<date>` (the two newest are kept,
   `PROXER_SNAPSHOT=no` skips it). When Proxmox takes none, the update goes on and the script says
   why, with the message of `pct snapshot`: a storage of the container without snapshots (a
   directory storage with a raw disk, plain LVM), a bind or device mount among the container's
   mount points, or anything else. A container installed until 0.12.0 has the shared storage as the
   bind mount `mp0`, which alone rules a snapshot out; the script first rewrites it as an
   `lxc.mount.entry` line (same mount, no restart),
2. fetches and builds the new version while the old one keeps running; the new web UI is built beside
   the installed one,
3. stops Proxer and saves a **rollback point** inside the container: the installed program and web
   UI, `/etc/proxer` (settings, secrets, keys), `/var/lib/proxer` (workspace, secret store, run
   history; not the backup archives), the systemd units and the wrappers,
4. installs the new version and starts it. Proxer is offline for about a minute.

If a step before the rollback point fails, or the update is interrupted there (also by a power loss), the
installed Proxer stays as it is. (After a power loss in the short moment in which `proxer.sh --source` exchanges the
source folder, the web UI is missing until you run the update again.) If any step after the rollback point fails, or
the new version does not answer, the installer puts the rollback point back by itself and the old version runs again.

A power loss, or a container that is stopped hard, can cut an update off. What to do then depends on how far it was.
After an update from the web UI, the page *Proxer update* says which case it is:

| The update was cut off | What to do |
|---|---|
| before its rollback point | Nothing was changed. Start the update again. **Do not run `proxer-rollback`:** the newest rollback point is then from an earlier update, and everything saved since would be replaced. |
| after its rollback point | Repeat the update with `proxer-update`, or go back with `proxer-rollback <name>`. The page names the rollback point of this update. If Proxer does not start any more, there is no page: `proxer-rollback` without a name takes that point too. |
| not known (for example, another update ran in a terminal since) | Repeat the update with `proxer-update`. Before you go back, look at the version and the date of the rollback point. |

When you repeat an update that was cut off after its rollback point, the new rollback point holds the half installed
Proxer. It is kept because of its data, `--list` marks it as "half installed", and `proxer-rollback` without a
name takes the one before it.

To go back by hand after an update that went through:

```bash
pct exec <CTID> -- proxer-rollback --list     # the rollback points (the two newest are kept)
pct exec <CTID> -- proxer-rollback            # back to the newest rollback point (names its version and date, asks first)
pct rollback <CTID> proxer-pre-update-<date>  # the whole container, also the system packages
```

`proxer-rollback` replaces everything written since the rollback point (spec changes, secrets, settings)
with the saved state; before it does, it adds the current state to the normal backups
(`/var/lib/proxer/backups`), which a rollback never touches. VMs on Proxmox are not changed by a
rollback. The rollback points are in `/var/lib/proxer-rollback` (root only, because they hold the
secrets and keys of the install, like `/etc/proxer` itself). An update and a rollback never run at the
same time: the second one stops with "is running already" and changes nothing.

The same update, with the same rollback point, runs from inside the container when it cloned the
repository itself (installation variant a or b):

```bash
pct exec <CTID> -- proxer-update                              # what this install follows
pct exec <CTID> -- env PROXER_VERSION=X.Y.Z proxer-update     # this release, and stay on it
pct exec <CTID> -- env PROXER_VERSION=latest proxer-update    # newest release, follow releases again
```

By default an install follows the latest release: `proxer-update` looks up the newest tag,
fetches it, lets the installer of that release rebuild the UI and reinstall the backend, and
restarts the service. The workspace, settings, secrets and login stay. After
`PROXER_VERSION=X.Y.Z` the install is pinned: a plain `proxer-update` reinstalls that version
until you name another one or `latest`. Going back to an older release works the same way, but
releases before 0.8 bring their own installer without the lockfile (to leave such a release
again, name the target as `PROXER_REF=vX.Y.Z proxer-update` once), and Proxer does not migrate a
workspace backwards: restore a backup from that version if needed.

`PROXER_VERSION` works the same for a new install (`PROXER_VERSION=X.Y.Z bash proxer.sh`).
`PROXER_REF=<branch>` installs a development branch instead of a release; the dependencies still
come from that branch's lockfile.

**Coming from 0.7 or older:** those installs follow the `main` branch. Run
`env PROXER_VERSION=latest proxer-update` once to move to releases (a plain `proxer-update` keeps
following `main` and says so). Backups stay unencrypted until you run
`proxer backup --set-passphrase` ([section 13](#13-backups-and-restore)).

If you installed from a local checkout (variant c), there is no git remote in the container.
Check out the release you want and copy it in:

```bash
cd /root/proxer && git fetch --tags && git checkout vX.Y.Z
tar -czf /tmp/proxer-src.tar.gz --exclude=.git --exclude=node_modules .
pct push <CTID> /tmp/proxer-src.tar.gz /root/proxer-src.tar.gz
pct push <CTID> install/proxer-install.sh /root/proxer-install.sh
pct exec <CTID> -- env PROXER_SOURCE_TARBALL=/root/proxer-src.tar.gz bash /root/proxer-install.sh
```

The tarball is installed as it is (it is your copy of the source); its `requirements.lock` and
`package-lock.json` pin the dependencies in the same way.

The rollback point and `proxer-rollback` come with the installer of 0.10.1: an update *to* an
older release has only the container snapshot.

To fix the Proxmox
role (after an upgrade from PVE 8 to 9, after adding a storage, or to move an install from before
0.3 to the least-privilege setup), run `bash proxer.sh --fix-permissions <CTID>` on the host. It
narrows the role to the pool and the paths above, makes the token privilege separated, moves the
VMs and templates tagged `proxer` or `proxer-image` into the pool, copies the cluster CA and
restarts Proxer.

The update to 0.3 moves the UI to `https://<ip>:8443` with a self-signed certificate; the old
`http://<ip>:8080` redirects there. `PROXER_TLS=no proxer-update` keeps plain HTTP.

An existing install keeps its ports and its TLS setting on every update.

---

## 15. Security notes

Proxer is built for a trusted home network. Know these points:

- **HTTPS with a self-signed certificate.** Replace it with your own, or put a reverse proxy
  with a real certificate in front and name its address, both under [Proxer service](#proxer-service).
  Do not expose the port to the internet.
- **TLS to Proxmox** is verified against the pinned CA (`/etc/proxer/pve-ca.pem`). The doctor
  warns when verification is off, and the token only ever goes to the endpoint it is bound to.
- **The Proxmox token is limited to the pool.** The `Proxer` role is granted on the pool, the
  storages, the node (audit only) and the bridges; other VMs it can read at most (`ProxerRead`), never change, and it
  cannot run commands in guests. Anyone who controls the container still controls Proxer's VMs.
  Keep the container updated and keep shell access to yourself.
- **The service is sandboxed by systemd** (read-only system, private `/tmp`, no capability but
  `CAP_NET_BIND_SERVICE` for a port below 1024); it only writes `/var/lib/proxer`, `/etc/proxer` and
  the shared storage. For an [update from the web UI](#update-in-the-web-ui)
  it can ask root for one thing: a newer release with a valid signature.
- **API tokens have scopes, users have roles.** Only an admin (role or token scope) can manage
  users and tokens, read the system log and change the settings. [Machine groups](#machine-groups)
  limit an account or a token to some machines. Nothing in the UI or the API can send the Proxmox token to another host.
- **Notification channels can point into your network.** ntfy and mail servers and webhooks may have
  private addresses, so only admins can add, change or test a channel. Redirects are not followed and the
  answer of the other side is never shown, only a general reason.
- **Logs hide secrets.** Values of `secret` inputs are masked as `••••`, and files with a private
  mode (`0600`, for example `.env` of a compose stack) never show a diff.
- **Secrets:** the secret store is encrypted (AES-256-GCM), but its key sits next to it in
  `/etc/proxer/vault.key`: this protects copies of the workspace, not a compromised container.
  The Proxmox token and the SSH key are stored unencrypted with mode 600. All of them are in
  every backup (see the backup point below). Who may list, reveal or change a secret is decided per environment: a user or a
  token reveals a value only with read access to the entry's environment, whatever the role or
  scope; admins have access everywhere. Every reveal is written to the audit trail. With
  [1Password](#keep-the-secrets-in-1password) as the store, this file stays as Proxer's working copy, and the token of the
  service account is in it.
- **A reference needs the author's own read access.** A run reads secrets with the job's rights, so
  the check happens when a spec is saved: whoever saves a machine, the baseline, a job or a module
  may only add a reference (`${secret:...}`, `vault:<name>`, `secret('name')`, a Discord webhook)
  to a secret they could read themselves, and `|generate` only where they could write. References
  that were already in the saved spec stay, so an operator can still edit a machine an admin gave a
  secret to. `secret(...)` with a computed name can only be saved by an admin, and a secret
  reference cannot be passed as a param when a run is started. Admins are not restricted. Masking
  in logs only catches the exact value, and what a module writes to a guest is readable there:
  keep secrets that only admins should ever use in an environment with *jobs may use* off.
- **Host keys belong to the machine.** Proxer remembers a guest's SSH host key under the machine's
  name and VM ID, not its address, so a guest that reports another machine's address is refused.
  The first contact with a new machine is trusted (it was just created from your image). After Proxer
  changed the SSH keys or the address of a VM, cloud-init creates new host keys at the next
  boot: Proxer then accepts one new key.
- **The git remote** (*Settings › Git remote*) is reached with a key pair of its own and only over
  SSH; git and ssh get no other configuration than Proxer's. The remote's host key is stored at the
  first contact and a changed one stops the push. Proxer pushes without force and never pulls, so the
  remote cannot change the workspace. Whoever can read the remote repository reads your whole spec:
  keep it private.
- **Limits against overload.** One password check runs at a time (each needs 128 MiB), request
  bodies over 8 MiB (counted as they arrive, with or without a declared length) and guest output
  over 32 MiB are refused, and input patterns that could take forever are matched with a 2 s limit.
- **Only the owner changes the owner's password**: from the owner's own login, or with
  `proxer passwd` in the container. Another admin or an admin token cannot.
- **Backups contain everything**: the secret store together with its key, the SSH key and the
  Proxmox token. They are encrypted with a separate passphrase when `/etc/proxer/backup.pass`
  exists (new installs; older ones after `proxer backup --set-passphrase`, until then
  `proxer doctor` warns). The passphrase file sits in the container, so encryption protects the
  copies you move elsewhere, not a compromised container. Keep the passphrase outside the
  container too, and treat a plain archive like a password file.
- **Installs are pinned.** A release installs the dependency versions recorded in its lockfiles,
  each Python package checked against its hash, so an install made later gets the same code as
  one made on release day. From 0.13.0 on a release comes with a signed manifest, and by default
  (`PROXER_VERIFY=auto`) the installers check the fetched source against it before they use it.
  Releases up to 0.12.0 and branches are not signed: they pass with a warning (`require` refuses
  them, `no` skips the check; [reference](reference.md#verified-installation)).
- **AI agents (MCP):** give an agent a `read` token unless it really must start runs. What guests
  print (logs, package names) reaches the agent as text and could contain instructions.
- **Workspace modules run with Proxer's rights on the guests.** Their templates run in a Jinja2
  sandbox, so they cannot reach the Proxer container itself, but their commands run as root on
  the VMs. Only add modules from sources you trust.

---

## 16. Troubleshooting

First run `pct exec <CTID> -- proxer doctor`, then look at the service log: the **System log** page
(admins), or `pct exec <CTID> -- journalctl -u proxer -n 100`.

### The system log

Proxer writes one line per event, with a level:

| Level | What you see |
|---|---|
| `error` | Something failed that should not: an unhandled error (with traceback), an internal job error |
| `warning` | Things an admin should look at: failed logins and lockouts, refused requests (403), failed jobs, missed schedules, workspace files that do not load, failed notifications, Proxmox or SSH connection errors |
| `info` (default) | What happened: start and stop, logins, every changing API request with who made it, jobs started and finished, schedules |
| `debug` | How it happened: every request, every Proxmox API call, every SSH run with its duration |

- **System log page** (under **Settings** in the navigation, admins only): the last 2000 lines since the start, with a level filter,
  a text filter and "follow". `GET /api/logs?level=warning` gives the same to scripts.
- **Journal:** the full log. `journalctl -u proxer -p warning` shows only warnings and errors,
  `journalctl -u proxer -f` follows.
- **Level:** Settings > This Proxer > Log level (applies at once, no restart), or `PROXER_LOG_LEVEL` in
  `/etc/proxer/proxer.env` as the default. Use `debug` while you hunt a problem and go back to
  `info` afterwards: debug writes a line for every request of the UI.
- **Settings > Proxer service > Log format** (`PROXER_LOG_FORMAT=json`) writes one JSON object per line (for Loki, Vector, ...), and
  `PROXER_LOG_FILE=/var/lib/proxer/proxer.log` writes to a file as well (rotated at 5 MB, 5 kept).

Log lines never contain secrets: request bodies, query strings, SSH scripts and their output are not
logged, and every line is filtered for tokens, passwords, webhook URLs and private keys before it is
written. The log of a single run (what a job did on which machine) is on the run's page (**Activity > Runs**).

| Symptom | Cause and fix |
|---|---|
| Side bar: "No Proxmox token" | Add `PROXMOX_VE_API_TOKEN=…` to `/etc/proxer/secrets.env` (owner `proxer`, mode 600). |
| Test connection: "rejected the API token (401)" | Token wrong or deleted. Create a new one for `proxer@pve` and replace it in `secrets.env`. |
| 403 from Proxmox | The token lacks a privilege, or the VM, template or storage is outside the pool and paths the role is granted on. Run `bash proxer.sh --fix-permissions <CTID>` on the host, or check the `Proxer` role and ACLs under Datacenter > Permissions. |
| "not the one the API token is bound to" | The endpoint in Settings differs from `PROXMOX_VE_ENDPOINT` in `secrets.env`. Run `proxer trust --endpoint URL` in the container. |
| "certificate verify failed" | The Proxmox certificate does not match the pinned CA. Run `proxer trust` (or copy `/etc/pve/pve-root-ca.pem` to `/etc/proxer/pve-ca.pem`). |
| Plan error: "no template for image …" | Proxer has no image and no static template of that id. Pick another image, or add it under Images. An image that is only not built yet is built by the rollout. |
| Plan error: "VM … exists but is not managed by Proxer" | The VM ID in the spec belongs to a VM without the `proxer` tag. Pick another ID, or add the tag in Proxmox. |
| Plan error: "disks can only grow" | Set the disk size back, or recreate the VM. |
| Module `disks`: "disk … not found on the machine" | The disk is in the layout but not attached yet: run **apply** first (a full rollout does both in order). |
| Module `disks`: "… already holds a … file system" | The partition has another file system than the layout names. Proxer never formats it: set the layout to what is there, or empty the partition yourself. |
| Image build: "cannot write the cloud-init snippet" | `/mnt/proxer-storage/snippets` is missing or not writable. Check `pct config <CTID>` for the `lxc.mount.entry` line (`mp0` in older installs) and the owner ([first-deploy.md](first-deploy.md), step 1). |
| Image build: `download-url` 400, "wrong content type" | Storage `proxer` lacks `import` (`pvesm set proxer --content snippets,import`) or PVE is older than 8.4. |
| Image build: "did not power off" | The build VM could not reach the package mirrors (bridge, VLAN, DHCP). Open its console in Proxmox. It is kept for debugging. |
| Deploy: "no address yet" | No guest agent (static template) or DHCP failed. Use an image built by Proxer, or set a static IP. |
| Configure: "cannot reach …" | SSH failed. Check that the VM's user matches, that Proxer's key is in the VM, and the firewall. Test with `sudo -u proxer ssh -i /etc/proxer/ssh/id_ed25519 proxer@<ip>` in the container. |
| `Host key verification failed` after recreating a VM | Proxer forgets the key itself when it creates, replaces or destroys a VM. For a VM rebuilt outside Proxer, delete `workspace/.proxer/ssh/known_hosts/<name>-<vmid>` in the container. |
| Plan: "not managed: tag missing" | An imported VM that Proxer may not touch yet. Open the machine and choose **Let Proxer manage this VM…**, or leave it read-only. |
| "another job is still running" | The new run cannot go [at the same time](#several-runs-at-once) as one that is going or waiting. In the UI a new run waits, so this means that 20 runs wait already; over the API send `"queue": true` to wait, and with a full queue try again later or take a waiting run back. The message links to the run that is in the way: wait for it or cancel it. |
| A run shows "interrupted" | Proxer restarted during the run. Open the Rollout page (or run `proxer plan`) to see where things stand, then start it again. |
| A page shows an internal error after a hand edit | `proxer.yaml` or `baseline.yaml` in the workspace is invalid. Check `git -C /var/lib/proxer/workspace diff` and fix or revert it. |
| Login locked | Wait 15 minutes, or run `systemctl restart proxer` in the container. `proxer passwd` sets a new password. |
| Web UI does not load | `systemctl status proxer` and `journalctl -u proxer -n 50` in the container. Check the port in `/etc/proxer/proxer.env`. |

---

<a id="17-integrations-dns-records-for-your-machines"></a>

## 17. External services: DNS records for your machines

Proxer can manage applications outside the guests over their API. The first kind is DNS: Proxer
creates and updates the DNS records of your machines on the DNS server you already run, so
`web01.lab.example` resolves without anyone editing a list by hand.

- A **connection** is one application Proxer talks to: its address, a **secret** with the
  credentials, TLS options and what Proxer should manage there. It is a file,
  `integrations/<id>.yaml`, committed like everything else. The credentials are never in that file:
  it only names an entry of the [secret store](#secrets-the-secret-store).
- A **provider** is the part of Proxer that speaks one product's API. The list below says which
  products and versions each provider works with.

### The page External services

**External services** in the side bar lists everything that runs outside of Proxer and works together with it, wherever it
runs: an Nginx Proxy Manager on the NAS, a Pi-hole on another computer, Cloudflare. The page has its own place in the menu;
the addresses `#/integrations` and `#/integrations/<id>` are the same as before.

| Column | What it says |
|---|---|
| Service | Its name, whether it answers ([how Proxer asks](#external-services-do-they-answer)), the reason when it does not, and the alerts of a NAS |
| Address | The product, and where Proxer reaches it |
| What depends on it | How many DNS records, proxy hosts or folders Proxer wants there and for how many machines, or how many plugs it reads (the link opens the page where you work with them), the apps, certificates and jobs that use it, and whether Proxer's own backups are copied there |
| As wanted | The result of the last comparison |
| Asked | When Proxer looked last |

What depends on a service is worked out from the workspace, so it is there while the service is down. For a service that is
switched off Proxer wants nothing, so the numbers are gone and what names it is left:
apps, certificates, jobs, and Proxer's own backups on a NAS.

**It runs already? Connect it instead of installing it.** Some of this software can also be installed from the
hub (AdGuard Home, Nginx Proxy Manager, Proxmox Backup Server). Beside the install button, and on the page of the module,
**Already running? Connect it** leads to the form for your existing one.

### Watch anything else: a web address or a port

**Connect a service > Web address or port** is for what Proxer has no connection for: an app on the NAS, an NFS server
that is no TrueNAS, a printer, a page on the internet. Proxer only asks whether it answers. It does not log in, needs no
credentials and changes nothing there. An outage is on the overview and is told like that of every other service.

- **Web address:** `http://` or `https://`, with a path if you like (`https://photos.lab.example/health`). Proxer asks for the
  page and looks at the status only. Any status from 200 to 399 counts as an answer, or exactly the one you enter
  (for example 401 for a page behind a login). A redirect is an answer too, and is not followed. The TLS certificate is checked
  as for the other connections: paste the CA of a private one, or switch the verification off.
- **Port:** a host and a TCP port. It is enough that the port takes a connection. Usual ones: 2049 NFS, 445 SMB, 22 SSH,
  53 DNS (over TCP), 5432 PostgreSQL, 3306 MySQL and MariaDB. UDP cannot be watched.

In the file it is `type: web`, with the endpoint as a URL or as `tcp://nas.lab.example:2049` and the status in `config.status`.

### deployz: its apps on your dashboard

deployz deploys apps from their Git repositories, with an environment for development (DEV) and one for production (PROD).
Connected to Proxer, these apps are on the [dashboard](#the-dashboard) like everything else you open. Proxer only reads
and changes nothing there: you deploy in deployz.

You need **deployz 0.2.0 or newer**. Its hub module **deployz** installs it; one that runs already is connected the same way.

1. In deployz: **System > create a token**, name `proxer`, role **status**, for all apps. The token starts with `dz_` and is
   shown once. The role opens the state of the apps and nothing else. With a token for one app, Proxer sees only that one.
2. In Proxer: put it into the secret store (**Secrets > New secret**, kind token, e.g. `deployz/token`).
3. **External services > Connect a service > deployz**. The endpoint is the address of its dashboard with `https://`, such as
   `https://deployz.lab.example`. **Test connection** says the version and how many apps it sees.

**What you see**

- **On the dashboard** a tile for each app and environment, with its state, its version and its logo. PROD is in the group *Apps*,
  DEV in *Apps (dev)*. An app without an address has no tile until you show it. Arrange, rename or hide them like all others.
- **On the page of the connection** all apps with environment, version, last deployment, a newer version that is ready, and
  the way to the app in deployz.
- **deployz itself** has a tile with its own state and version.

| deployz says | Proxer shows |
|---|---|
| `running` | running. When the last deployment failed and the version before still runs, the tile says so when you point at its lamp |
| `deploying` | being deployed |
| `degraded` | does not answer, with the reason |
| `failed` | does not run |
| `stopped` | stopped |
| `unknown` | not known |

**How often.** Proxer asks deployz every minute, unless the checks of the external services are switched off. When deployz does not
answer twice in a row, the state of its apps is *not known*: they may well run.

**What is told.** An app in PROD that does not run or does not answer for two looks in a row is an alert: it is on the overview
and is sent with the notification event **External service**, and so is the moment it runs again. The same goes for a problem deployz has with
itself. DEV is shown, but nobody is told about it. The [lasting link](#on-a-screen-of-its-own) shows the tiles without versions.

| Message | What to do |
|---|---|
| the credentials were refused | The token was deleted in deployz or is not complete. Make a new one |
| allow the network of Proxer | The proxy in front of deployz only lets the networks through that its setup names. Add the one Proxer is in |
| no status API | deployz is older than 0.2.0, does not run, or the address is another service |

### Add a connection

1. Store the credentials under **Secrets** first (kind token or password; what exactly, see the
   table below), in an environment that jobs may use.
2. **External services > Connect a service.** Pick the product, give the connection an ID, enter the
   **endpoint** (the address of the product's web interface or API, `http://` or `https://`) and
   pick the secret with the key button.
3. **TLS.** For `https` endpoints Proxer verifies the certificate. A self-signed or private
   certificate is trusted by pasting its CA (or the certificate itself) into **CA certificate**.
   Switching verification off works too, but then anyone on the network path could read the
   credentials.
4. **Test connection** logs in and reads the version. A failed test says why in plain words:
   "certificate of https://… is not trusted: add its CA to the connection or switch verification
   off", "the credentials were refused (HTTP 401)", "the token lacks the permission for … (HTTP
   403)". The same messages appear in the log of a run.
5. Set the **zone**, leave **A record for every machine** on if you want that (next section), then **Connect**. Proxer opens the
   **DNS records** page.

Whoever saves a connection needs read access to the secret it names, and the secret's environment
must allow jobs. Changing the endpoint, the type or the TLS rules of a connection (certificate check
on or off, another CA) counts as naming the secret anew, so nobody can point a connection, and with
it the credentials, at another server without being allowed to read them. The same holds for the
certificates a proxy connection takes from the secret store. A new display name or other settings
need no such access. Proxer never follows a redirect from an endpoint and sends credentials only to the
address in the connection.

### Which records Proxer wants

All of a DNS connection's records live in one **zone** (a domain such as `lab.example`). Proxer
never reads or touches records outside it.

Each wish is a **step of a job**, so the job shows what is set up where. What you add on the page **Network > DNS records**
becomes a step of the job **dns-records** (made when there is none); you can put such steps into any other job too.

- **Records for machines** (action `dns-machines`). Every machine in the step's host
  scope (all, or by name and tag, minus except) gets a record
  from the **name pattern**, by default `{name}.{zone}`: `web01` becomes `web01.lab.example`. A
  machine's **Further DNS names** (machine editor, `dns_names`) add more names for the same
  address: `git` becomes `git.<zone>` on every DNS connection that covers the machine, a full name
  like `git.lab.example` is used only by the connection with that zone.
- **The address** is the static address of the machine's first network card. For a DHCP machine it
  is the address Proxer last saw (from the guest agent, after an apply or a status check). A
  machine without a known address gets **no record**; the check lists it under "Left out" instead
  of guessing.
- **A single record** (action `dns-record`): a name that points to an address (`nas` → `192.168.1.20`, IPv4 or IPv6), to
  another name (a `CNAME`), or to a machine, whose address it follows. Add it with **New record**, change it in the menu of
  its row. A name without the zone is relative to it, `@` is the zone itself. A single record wins over a machine record with
  the same name.

```yaml
id: web
name: Web server
stages:
  - name: Machine
    steps:
      - {name: Install, action: deploy, hosts: {names: [web01]}}
  - name: Name
    steps:
      - name: www
        action: dns-record
        target: lab-dns             # the connection
        options: {name: www, vm: web01}       # or value: 192.168.1.20; ttl is optional
      - name: Every machine
        action: dns-machines
        target: lab-dns
        hosts: {all: true, exclude: [test01]}
        options: {pattern: "{name}.{zone}"}
```

- **The step sets its own records only** and leaves everything else in the zone to **Apply**. It fails when a record is in
  conflict, and `dns-record` also when its machine has no known address. `dns-machines` leaves such a machine out and says so in the log.
- **When you delete the step or its job**, nothing wants the record any more: the check shows it as *to remove*, and the next
  **Apply** removes it if it is Proxer's.
- A name can be wanted in one place only: one job, the connection, or an app. A connection has one rule for machines.
  Parameters (`${name}`) are not possible in these steps.

**Records in the connection.** Up to 0.18 they were kept in the connection. These go on working as they are.
**Move into a job…** on the page turns them into steps of the job `dns-records`; nothing changes on the DNS server.

The TTL is optional; empty means the server's default. Not every product stores one (see the table).

### Check and apply

Two runs work on DNS connections. Both are on the page **Network > DNS records**, in job definitions (actions
**DNS check** and **DNS apply**, so they can run on a schedule or after a deploy), in the CLI
(`proxer dns check`, `proxer dns apply`) and in the API (`dns-check`, `dns-apply`; the target is
the connection, empty means every enabled DNS connection).

- **Check** reads the zone and compares. It changes nothing. Differences do not fail the run;
  only errors do (the server is unreachable, the credentials are refused).
- **Apply** creates missing records, updates Proxer's records that differ and removes Proxer's
  records that nothing wants any more (`--keep`, or the option `delete: false`, leaves those).

One broken connection does not stop the others: each connection reports for itself, and the run
fails at the end if any had an error. The page shows the wanted
records of every connection with the state of the last check. With several connections, a switch shows one alone
(`#/dns/<id>`). The numbers above the list are filters, and when something is open, the records that are as wanted are
folded below it. The proxy hosts and the folders of a NAS work the same way.

| State | Meaning | An apply |
|---|---|---|
| ok | The record is there with the wanted value | does nothing |
| missing | No record with this name and type | creates it |
| different | A record of Proxer's has another value or TTL | updates it |
| conflict | A record with this name exists, has another value and is **not Proxer's** | leaves it alone |
| to remove | A record Proxer created that is no longer wanted | removes it |
| not checked | Added or changed since the last check | depends on what the server has |
| foreign | Any other record in the zone (hidden until you ask for them) | never touches it |

Applying twice with the same wanted records changes nothing the second time: a record that is
there already is "ok", it is never created again.

### Conflicts and ownership

Proxer only ever changes or deletes records it **owns**. It owns a record when it created it or
when you took it over. That is recorded per connection in `.proxer/integrations.json` (runtime
data, part of the backup), and where the product has a comment per record (Technitium,
Cloudflare) Proxer also writes `managed by Proxer` there, so ownership survives a lost state file.

- A record with a wanted name that exists with **another value** and is not Proxer's is a
  **conflict**. The page shows both values. Nothing happens to it, whatever you run.
- **Take over** (in the menu of that row; `POST /api/integrations/<id>/dns/adopt`) makes the record
  Proxer's. Proxer reads the record again first and refuses when it changed meanwhile. Taking over
  changes nothing on the server; the next apply sets the wanted value.
- A record that exists with **exactly the wanted value** is "ok" and stays foreign (marked "not
  Proxer's"): Proxer will not change or remove it later, also not when the machine goes away.
- Removing a connection changes nothing on the server. Its records stay.

### Supported products

| Type | Product and versions | What Proxer manages | Credentials and rights |
|---|---|---|---|
| `pihole` | **Pi-hole v6.0 or newer** (the REST API of FTL v6; checked against FTL v6.0 to v6.9). Pi-hole v5 has another API and is not supported. | Local DNS records (A, AAAA) and local CNAME records. No TTL for A/AAAA. | The web interface password or an **app password**; no user name. An app password may only change records when `webserver.api.app_sudo` is on (Settings > All settings > Webserver and API). |
| `adguard` | **AdGuard Home v0.107.30 or newer**, including v1.x (checked against v0.107.67 and v1.0.2). Older 0.107 versions work; an update is then remove + add. | DNS rewrites (an address is an A/AAAA rewrite, a host name a CNAME). No TTL. | User name and password of an AdGuard Home user. Every user may change rewrites. |
| `technitium` | **Technitium DNS Server 9.0 or newer** (API tokens; checked against the API of 15.6). | A, AAAA and CNAME records of a primary zone that exists; TXT records for certificates. | An **API token** (Administration > Sessions > Create Token), best of a user of its own. That user needs View, Modify and Delete on the zone. |
| `unifi` | **UniFi OS consoles and gateways with UniFi Network 9.0.114 or newer** (API keys). From Network 10.1 Proxer uses Ubiquiti's official API (DNS policies); on 9.0 to 10.0 the older `static-dns` API, which Ubiquiti does not document. A self-hosted Network Server without UniFi OS is not supported. | Local DNS records (A, AAAA, CNAME) of a site (`site`, default `default`). | An **API key** created on the console itself (Settings > Control Plane > Integrations); a key from unifi.ui.com does not work. The admin who created it needs at least Site Admin. |
| `cloudflare` | **Cloudflare DNS**, API v4, public zones on every plan. Endpoint: `https://api.cloudflare.com/client/v4`. | A, AAAA and CNAME records of a zone; TXT records for certificates. New records are DNS-only unless `proxied` is on. | An **API token** (not the Global API Key) with Zone > DNS > Edit and Zone > Zone > Read for the zone. With the zone ID in the connection (`zone_id`), DNS > Edit is enough. |

Things to know per product:

- **Pi-hole** restarts its DNS service (FTL) whenever a CNAME record changes; address records do
  not need that. Pi-hole's certificate is self-signed and renewed with a new CA, so pinning the CA
  breaks on renewal: use a certificate of your own or switch verification off for it.
- **AdGuard Home** blocks an address for some minutes after several failed logins and then refuses
  correct credentials too. Fix the secret, wait, test again.
- **UniFi** and **Pi-hole** and **AdGuard Home** have no comment per record, so ownership lives in
  Proxer's own record only. Keep it in your backups.
- **Cloudflare** is public DNS: records of private addresses are visible to everyone who asks.

Nothing of this was tested against the real products, only against the vendors' API descriptions
and fakes built from them. Test a new connection with one record first.

### API

```bash
curl -s -H "$H" $P/api/integrations/types                 # providers, versions, config schema
curl -s -H "$H" -X PUT $P/api/integrations/lab-dns -d '{
  "id": "lab-dns", "type": "technitium", "endpoint": "http://dns.lab.example:5380",
  "credentials": {"secret": "dns/technitium"},
  "config": {"zone": "lab.example"}}'
curl -s -H "$H" -X POST $P/api/integrations/lab-dns/dns/machines -d '{"hosts": {"all": true}}'   # a record for every machine
curl -s -H "$H" -X POST $P/api/integrations/lab-dns/dns/records -d '{"name": "nas", "value": "192.168.1.20"}'
curl -s -H "$H" -X POST $P/api/integrations/lab-dns/test  # {"ok": true, "message": "… reachable"}
curl -s -H "$H" -X POST $P/api/jobs -d '{"action": "dns-check", "target": "lab-dns"}'
curl -s -H "$H" $P/api/integrations/lab-dns               # last check: dns.items, owned, desired
curl -s -H "$H" -X POST $P/api/jobs -d '{"action": "dns-apply", "target": "lab-dns"}'
```

DNS differences are not part of the drift check or the Rollout page; schedule a job with a
**DNS check** or **DNS apply** step (for example as the last stage of your deploy job).

---

<a id="18-integrations-nginx-proxy-manager"></a>

## 18. External services: Nginx Proxy Manager

Proxer can manage the proxy hosts of an **Nginx Proxy Manager** (NPM) you already run: which domain
goes to which machine, with which certificate. The wanted proxy hosts are steps of your
jobs (committed); NPM is read live, like Proxmox.

Supported: **Nginx Proxy Manager 2.9 or newer** (the API was checked against the API schema of
2.9.22, 2.10.4, 2.11.3, 2.12.6, 2.13.5 and 2.17.1). Proxer manages **proxy hosts**, uploads
**custom certificates** and refers to **access lists** by name.

Out of scope, and never changed by Proxer: redirection hosts, 404 hosts, streams, the custom
locations of a proxy host, "trust forwarded proto", access lists themselves, users and settings,
and certificates NPM issues itself with Let's Encrypt (Proxer can assign them, NPM renews them).

### Connect

1. In NPM, create a user for Proxer (Users > Add User) with an e-mail address and a password, and
   **no two-factor authentication**. Either make it an administrator, or give it these permissions:
   item visibility **All Items**, **Manage** on Proxy Hosts and on Certificates, at least **View**
   on Access Lists. Only an administrator may set a proxy host's advanced configuration.
2. Put the password into the secret store (**Secrets > New secret**, kind password, e.g. `npm/password`).
3. **External services > Connect a service**, *Nginx Proxy Manager*. Endpoint: the address of NPM's
   admin interface (port 81 by default, e.g. `http://npm.lab.example:81`). User name: the e-mail
   address. Secret: the entry from step 2. **Test connection** logs in and reads the proxy hosts.

Proxer logs in with e-mail address and password, gets a token that is valid for a day, and logs in
again when the token runs out or NPM refuses it. Over plain `http` the password crosses the network
unencrypted; put NPM's admin interface behind https where you can.

### Proxy hosts

Each proxy host is one step **Proxy host** of a job. **New proxy host** on the page **Network > Proxy** adds it to the job
**proxy-hosts** (made when there is none); you can put such a step into any other job too, for example after the one that
installs the machine:

```yaml
      - name: git.example.com
        action: proxy-host
        target: npm                   # the connection
        options:
          domains: [git.example.com, www.git.example.com]
          scheme: http                # how NPM talks to the target: http or https
          vm: web01                   # a machine of this workspace ...
          # forward_host: 192.168.1.20  # ... or a literal host name or address (exactly one of the two)
          forward_port: 3000
          certificate: certs/example  # see Certificates; leave out for http only
          ssl_forced: true            # the switches: ssl_forced, http2, hsts, hsts_subdomains,
          websockets: true            #   block_exploits, websockets, caching (all off by default)
          access_list: staff          # an access list of NPM, by its name (optional)
          advanced_config: ""         # extra nginx configuration (optional)
          enabled: true
```

- **The step sets its own host only**, with the certificate it needs. It fails when the host is in conflict or cannot be
  worked out. Splitting one host into two, or making one of two, needs an **Apply**: a step takes no domain from another host. When you delete the step or its job, the check shows the host as *to remove*, and the next **Apply** removes it
  if it is Proxer's.
- A domain can be wanted in one place only: one job, the connection, or an app. Parameters (`${name}`) are not possible in
  this step.
- **Proxy hosts in the connection.** Up to 0.18 they were kept there (`config.proxy_hosts`). These go on working as they are.
  **Move into a job…** on the page turns them into steps of the job `proxy-hosts`; nothing changes on the proxy.

- **The target** is a machine (`vm`) or a literal host. For a machine Proxer looks up its address
  at every check and apply the way the DNS records do: the first network card's static address,
  else the address Proxer last saw. A machine without a known address is an error of that host;
  nothing is guessed. Proxy hosts are always listed explicitly: there is no "one proxy host per
  machine" pattern as DNS has it.
- **The identity of a proxy host is its set of domain names.** Proxer finds a host again by its
  domains, not by NPM's number. When you add or remove a domain of a host Proxer owns, the host is
  changed in place.
- `ssl_forced` and `http2` need a certificate, `hsts` needs `ssl_forced`, `hsts_subdomains` needs
  `hsts`: NPM switches them off otherwise, so Proxer refuses the combination when you save.

**Check** and **Apply** are runs, like for DNS: buttons on the Proxy page, the actions
**Proxy check** and **Proxy apply** in job definitions, `proxer proxy check|apply` in the CLI and
`proxy-check` / `proxy-apply` in the API (target = the connection, empty = every enabled proxy
connection). The check changes nothing. For every wanted host it says:

| State | Meaning | Apply |
|---|---|---|
| ok | On the proxy as wanted. | nothing |
| missing | No proxy host has any of these domains. | creates it |
| different | A host Proxer owns differs (the row lists the settings). | updates it |
| conflict | A host Proxer does **not** own has these domains (or some of them) with other settings. | leaves it alone |
| error | Proxer cannot work the host out: unknown machine or address, certificate or access list. | leaves it alone; the run fails |
| to remove | A host Proxer owns that is no longer wanted. | removes it (not with `--keep` / `delete: false`) |
| foreign | Any other proxy host. | never touched |

Applying twice changes nothing the second time. Errors stay with their host: the other hosts are
still applied, and the run fails at the end.

**Ownership.** Proxer changes and removes only proxy hosts it created, imported or took over. That
is recorded per connection in `.proxer/integrations.json` (NPM's number of the host together with
its domains) and as a marker in the host's `meta` in NPM, so ownership survives a lost state file.
A host that was there before with exactly the wanted settings is *ok* and stays foreign. A host
with other settings is a **conflict**: **Take over** in the menu of that row
(`POST /api/integrations/<id>/proxy/adopt`) makes it Proxer's, after reading it again; the next
apply then changes it. Settings Proxer does not manage (custom locations) stay as they are.

### Certificates

A proxy host's `certificate` is one of:

- **the name of a certificate in Proxer's secret store** (kind *certificate*: the value is the
  certificate PEM, the field `private_key` its key, the optional field `chain` the intermediates).
  An apply uploads it to NPM as a custom certificate named `proxer:<secret name>` and assigns it to
  every host that names it. When the secret store later holds **another certificate** under that
  name (a renewal), the check shows the certificate as *to renew* and its hosts as *different*; the
  apply uploads the new one, moves the hosts to it and removes the older upload once no proxy host
  uses it any more. Which upload is current is kept in the state (its SHA-256 fingerprint and
  expiry); without the state Proxer recognises its upload by name and expiry, so no duplicates
  pile up.
- **`npm:<id>` or `npm:<name>`**: a certificate NPM holds itself, for example one it issued with
  Let's Encrypt. Proxer only assigns it; NPM keeps and renews it.
- nothing: the host is served over http only.

Whoever saves a proxy host with a certificate from the secret store needs read access to that
entry (it is sent to NPM with its private key), and the entry's environment must allow jobs. The
private key is passed to NPM and nowhere else: it is in no log, no run, no report and not in git.

**Renewed certificates automatically.** Create a job definition with one step **Proxy apply** on
the connection and start it whenever the certificate in the secret store changes: from the
certificate's rollout hook when Proxer issues and renews it (Let's Encrypt), from a schedule (a
daily Proxy apply is cheap: it writes nothing when nothing changed), or with the job's trigger
token after you replaced the entry by hand or over the API. The step picks up whatever certificate
the store holds at that moment.

### Import what NPM already has

**Import from the proxy** on the Proxy page reads every proxy host and shows what an import
would do; the same over the API:

```bash
curl -s -H "$H" $P/api/integrations/npm/proxy/import                 # candidates and what is left out
curl -s -H "$H" -X POST $P/api/integrations/npm/proxy/import/preview -d '{"host_ids": [1, 2]}'
curl -s -H "$H" -X POST $P/api/integrations/npm/proxy/import -d '{"host_ids": [1, 2], "confirm": true}'
```

The preview shows per host the entry that would be written, what **cannot be mapped** (custom
locations, "trust forwarded proto"; these stay on the proxy as they are and Proxer does not manage
them) and **conflicts**, with which a host cannot be imported: one of its domains is already in
another wanted proxy host, its certificate or access list is not visible to Proxer's NPM user, or
its target is not a plain host. Redirection hosts, 404 hosts and streams are listed as not imported.

Confirming makes a step of the job `proxy-hosts` from each host (one commit) and records that the hosts are
Proxer's. **Nothing changes in NPM**: an apply right after the import finds everything as wanted.
Certificates NPM issued are referenced as `npm:<id>`, not copied; their keys stay in NPM. A
certificate Proxer uploaded from the secret store is mapped back to its secret. Importing a host
again maps it onto the entry with the same domains, in its job or in the connection (no duplicates), and takes NPM's current settings
into it; the dialog preselects only hosts that are new.

### Good to know

- Proxer was built against NPM's published API schema and source and is tested with a simulated
  NPM. The API has been stable since 2.9 and Proxer sends only fields that exist in all of these
  versions; if a release behaves differently, the run's log names the request that failed.
- NPM applies a change to nginx when a proxy host is saved. A renewed certificate is therefore
  uploaded as a new certificate and the hosts are moved to it, instead of overwriting the files
  of the old one.
- When NPM was set up anew (other numbers for the same hosts), run a check: hosts with Proxer's
  marker are recognised, others show as conflict or foreign and can be imported or taken over.
- Proxy differences are not part of the drift check or the Rollout page; schedule a job with a
  **Proxy check** or **Proxy apply** step.

## 19. Physical hosts

A Raspberry Pi, a thin client or a server that runs already can be managed next to your VMs. Proxer
reaches such a host over SSH only. Modules, updates, vulnerability checks, drift and DNS records work
like on a VM; creating, resizing, starting, stopping and destroying do not exist for it.

Do not add the Proxmox host that runs Proxer itself: a module or an update there affects everything on it.

**Supported:** Debian 12 and 13 (with 64-bit Raspberry Pi OS), Ubuntu 22.04, 24.04 and 26.04, and 32-bit
Raspberry Pi OS with limits (no vulnerability scan, some modules have no 32-bit packages);
architectures amd64, arm64 and armhf. The bootstrap script stops on anything else unless you pass `--force`.

### Connect a host

1. **Machines → Add hardware:** name, address, SSH port and the user Proxer logs in as (default `proxer`). This
   writes `hosts/<name>.yaml` and touches nothing. Hosts and VMs share one set of names.
2. **Download the bootstrap package**, copy it to the host and run it there:

   ```bash
   tar xzf proxer-bootstrap-pi.tar.gz && cd proxer-bootstrap-pi
   sudo bash bootstrap.sh --check     # only shows what it would do
   sudo bash bootstrap.sh
   ```

   It installs `openssh-server` and `sudo` if they are missing, creates the user without a password, adds
   Proxer's public key and allows it to use sudo without a password. It changes no other user, key or SSH
   setting. The package holds no secret. `sudo bash bootstrap.sh --remove` takes the login away again.
3. **Check connection:** Proxer logs in once and shows distribution, architecture and hardware. Compare the
   host key fingerprint with the one the script printed. From the first success on the host is *connected*.

Until then every run leaves the host out ("not connected yet"). After that it is a target like any VM: it is
part of the scope *all machines* of your jobs, so look at scheduled upgrades before you connect it, or set
`enabled: false`. Another address, port or user needs a new check.

The baseline is **off** for a new host. The machine existed before, and the baseline would change its SSH
settings and automatic updates without being asked. Switch it on per host when you want it.

After a reinstall the host has a new host key and the login is refused. Run the bootstrap package again,
then use **Forget host key** and check the connection again.

Removing a host deletes its file, its stored secret inputs and its check results. The login on the machine
stays until you run `bootstrap.sh --remove` there.

### Users on a host

Like on a VM: list them under **Users** on the host's page, see [Users, and Proxer's own login](#users-and-proxers-own-login).

### Find and import applications

**Analyse applications** looks at what runs on a connected host: software a module of the hub covers, Docker
Compose stacks, other containers, open ports and enabled services. It only reads, and it only runs when you
press the button: adding a host, the bootstrap, connection checks, updates and schedules never start it.

**Import** takes what you select into the spec. Nothing changes on the host until the next configure run.

- Found software becomes a module with its **default inputs**. Set the inputs, then run **Check software** and read
  what would change: a module writes its own configuration and can replace the one that is there.
- A Compose stack becomes a module of its own (`<host>-<stack>`) with the compose file. Its `.env` goes to
  the secret store as `hosts/<host>/<stack>-env`, never into git. The stack runs from `/opt/stacks/<stack>`
  afterwards; the old folder stays.
- A stack is refused, with the reason, when it would not survive that move or would put a password into git:
  paths relative to its folder, `build`, `extends` or `include`, several compose files, or a password
  written in the compose file itself.

### API

| Call | Purpose |
|---|---|
| `GET/POST /api/hosts`, `GET/PUT/DELETE /api/hosts/{name}` | Inventory with connection state; `support` lists systems |
| `GET /api/hosts/{name}/bootstrap` | The bootstrap package (`.tar.gz`) |
| `POST /api/hosts/{name}/check` | Connection check |
| `POST /api/hosts/{name}/forget-key {"confirm": true}` | Forget the SSH host key |
| `POST /api/hosts/{name}/analyze`, `GET .../analysis` | Analyse applications now; the last result |
| `POST /api/hosts/{name}/import {"modules": [], "stacks": [], "confirm": true}` | Import into the spec |

`configure`, `check`, `updates` and `upgrade` (`POST /api/jobs`) take a host as `target`.

---

<a id="20-integrations-truenas"></a>

## 20. External services: TrueNAS

Proxer can show the state of a **TrueNAS** next to your Proxmox and manage the storage your machines use on it:
datasets, volumes (zvols), NFS and SMB shares. The connection says where the NAS is. The folders and shares Proxer wants
there are steps of jobs, so you see under **Jobs** what is set up, like for everything else. The NAS is read live.

Supported: **TrueNAS 25.10 or newer**. Proxer uses TrueNAS' WebSocket API; the REST API of older versions is not
used.

These stay in the TrueNAS web interface: creating pools, users and the permissions on files, snapshots, installing
updates, and **deleting datasets and volumes**. Proxer deletes no data on the NAS, with one exception: when it copies its own
backups there, it removes the oldest of these copies ([Copies on the NAS](#copies-on-the-nas)).

### Connect

1. In TrueNAS, create a user for Proxer (Credentials > Users > Add), allow **TrueNAS Access** and pick the role
   **Sharing Admin**. It can create datasets and shares, but cannot delete datasets, install updates or restart the
   NAS. For a connection that only shows the state, **Readonly Admin** is enough.
2. Select the user in the list and add an **API key** for it (Access > Add API Key). TrueNAS shows the key once. Put
   it into the secret store (**Secrets > New secret**, kind token, e.g. `truenas/api-key`).
3. **External services > Connect a service**, *TrueNAS*. Endpoint: the address of the web interface, with
   **https**. User name: the user from step 1. Secret: the entry from step 2.
4. **The certificate.** A new TrueNAS has a self-signed certificate for the name `localhost`, which no client can
   verify under the address of the NAS. Best is a certificate of your own for its name (TrueNAS: Credentials >
   Certificates, then System > General Settings > GUI); with a private CA, paste the CA into the connection. Until
   then switch **Verify the TLS certificate** off, and know that Proxer then cannot tell the NAS from somebody who
   poses as it.
5. **Test connection** logs in and reads the version and the pools.

**If the key is revoked after the first test:** TrueNAS revokes an API key that reaches it unencrypted. Proxer therefore
refuses an `http` endpoint, but it cannot see what a reverse proxy in between does: when the proxy forwards to TrueNAS over
`http`, the key is revoked although the endpoint says `https`, and so is every new key. Fix it in this order:

1. Use the `https` address of TrueNAS itself as the endpoint, or make the proxy forward to TrueNAS over `https`. TrueNAS
   serves `https` (port 443) next to `http` from the start, with the self-signed certificate from step 4.
2. Only then create a new API key and put it into the secret store. A revoked key stays revoked.

### Storage

The page **Storage** (area *Storage and backups*) starts with the storages of your Proxmox node: what each holds, how much
is free, and whether it can be reached. Below it is every connected NAS, with **Check** and **Apply**. `#/storage/<id>`
shows one alone; the settings of the connection stay under **External services**.

A NAS is shown as it is now: pools with their state, capacity (what can be stored
after parity, not the raw size) and last scrub, CPU and memory of the last minute, every disk with pool,
temperature and throughput (behind the line with the number of disks), open alerts, and whether TrueNAS has an update. It is read when you open the page and with
**Refresh**; only the answer about updates is kept. A part the user may not read is named, the rest is shown.

**Updates of TrueNAS** are on the page **Updates** (card *NAS*: installed version, new version, release notes) and on the
start page. Proxer asks when somebody opens one of these pages and the last answer is older than six hours, or with
**Check the NAS**. It only shows them: you install an update in TrueNAS.

### Datasets, volumes and shares

Each folder is one step **NAS share** of a job: its dataset and how it is shared. The page **Storage** lists them all
below the state of the NAS, with the job each comes from. A new dataset or share made there becomes a step of the job
**nas-shares** (made when there is none); the NAS gets it when that job runs, or with **Apply**. A new volume is saved in the
connection and needs **Apply**. You can put such a step into any other job too, for example
before the step that installs the machine which needs the share:

```yaml
id: media
name: Media server
stages:
  - name: NAS
    steps:
      - name: Films and music
        action: nas-share
        target: nas                 # the connection
        options:
          path: /mnt/tank/media
          dataset: true             # create the dataset when there is none (default); false = a folder in a dataset
          comment: Films and music
          quota_gib: 500
          nfs: {machines: [web01], access: root}
          smb: {name: Media}
  - name: Machine
    steps:
      - {name: Install, action: deploy, hosts: {names: [web01]}}
```

- The step creates what is missing and changes the share to what it says. Run it as often as you like: nothing happens
  when all is there. The run fails when it cannot do its part.
- **A dataset that exists stays as it is**, with its data and settings; only the share is added. A share that exists with
  other settings and is not Proxer's is a conflict: take it over first.
- **The step never deletes.** When you delete it or its job, the dataset and the share stay on the NAS; the
  Storage page then lists the share as not managed. Remove it in TrueNAS if you do not want it any more.
- A share can be wanted once only, by one job or by the connection, and a dataset can have only one quota and compression. Parameters (`${name}`) are not possible in this step.

**Datasets and shares in the connection.** Up to 0.17 they were kept in the connection. These go on working as they are.
**Move into a job…** on the Storage page turns them into steps of the job `nas-shares`; nothing changes on the NAS.
Volumes (block devices) always stay in the connection. In its file:

```yaml
config:
  datasets:
    - name: tank/media              # pool/name; everything above it has to exist or be listed too
      comment: Films and music
      compression: inherit          # inherit | off | lz4 | zstd
      quota_gib: 500                # the most it may take; leave out for no limit
      preset: multiprotocol         # generic | nfs | smb | multiprotocol: the permission model, only at creation
    - name: tank/vm-disk
      kind: volume                  # a block device
      size_gib: 100                 # only ever grows
      sparse: true                  # take space when it is written (only at creation)
  nfs:
    - path: /mnt/tank/media
      machines: [web01]             # machines of this workspace: their current addresses are used
      networks: [192.168.10.0/24]   # and/or networks, and/or clients: [192.168.1.50]
      readonly: false
      access: squash                # squash | root | all (with map_user, map_group)
  smb:
    - name: Media
      path: /mnt/tank/media
      purpose: multiprotocol        # default | multiprotocol | timemachine, only at creation
  manage_services: true             # start the NFS or SMB service when a share needs it
```

- **An NFS share has to say who may mount it.** An empty list would open it to the whole network, so that takes an
  explicit `everyone: true`. A machine without a known address is an error of that share; nothing is guessed. When a
  machine gets another address, the next apply updates the share.
- **A new share without its dataset**: when there is no dataset at the path, the dialog offers to create it too.
- **`access`** decides what root on a client may do: `squash` (the default) turns it into nobody, `root` keeps it
  root, which backups and containers often need, `all` lets everybody act as one user of the NAS.
- **Who may open an SMB share** is decided by the users and permissions on the NAS.
- **Deduplication** is not offered: ZFS needs a lot of memory for it and it cannot be undone for data that is
  written. Set it on the NAS if you want it; Proxer leaves it as it is.

### Shares for your machines

The module `nfs` mounts shares on a machine. When you pick it for a machine, a host or a job, the form lists the **NFS shares
of every connected NAS** above the field *Shares*:

- **Add** writes the line (`nas.lab:/mnt/tank/media /mnt/media`). Change the mount point in the field if you want another.
- **Open to web01 and add**: the share does not let this machine in yet. Proxer adds the machine to the share in the
  job or connection that describes it and applies it on the NAS at once. A share Proxer does not manage has to be taken over first.
- **New share…** creates a share only this machine may mount, with its dataset when there is none, as a step of the job
  `nas-shares`. Root on the machine stays root on this share.

**Not in an LXC container.** Proxmox does not let an unprivileged container mount NFS, and Proxer makes no others. The form
and the page of the machine say so. Use a VM for what needs a share.

The machine has to be saved and needs a known address. The machine itself changes with its next rollout. The share with the
backups of Proxer is not in the list.

### Check and apply

**Check** and **Apply** are runs: buttons on the page, **NAS check** and **NAS apply** in job definitions,
`proxer nas check|apply` in the CLI, `nas-check` / `nas-apply` in the API (target = the connection, empty = every
enabled NAS connection). They cover all folders of a NAS, those from jobs and those from the connection. The check changes nothing.

| State | Meaning | Apply |
|---|---|---|
| ok | On the NAS as wanted. | nothing |
| missing | Not there. | creates it |
| different | Proxer's, with other settings; or a service that a share needs does not run. | changes only these settings |
| conflict | It exists with other settings and is **not** Proxer's. | leaves it alone |
| error | Not possible: no such pool or parent, a volume that would shrink, a machine without address. | leaves it alone; the run fails |
| to remove | A **share** from the connection that Proxer owns and that is no longer wanted there. | removes the share, its files stay (not with `--keep` / `delete: false`) |
| foreign | Everything else. | never touched |

Applying twice changes nothing the second time. When something in a run fails, no share is removed in that run: its
replacement may be what failed.

**What is there already.** Click **Show … not managed by Proxer** and pick **Take over…** in the menu of a row: the dataset or share is written into
the job `nas-shares` as it is (one commit; a volume into the connection) and is Proxer's from then on; nothing changes on the NAS. Settings Proxer does
not know stay as they are and are listed. Something with settings an entry cannot hold (another compression, say)
cannot be taken over.

**Stop managing.** Removing a dataset or volume from the list leaves it on the NAS with all its data. The connection can
be removed any time; everything on the NAS stays.

What Proxer owns is kept in `.proxer/integrations.json` together with the ID of the NAS. When another TrueNAS answers
under the same address, nothing on it counts as Proxer's.

### API

```bash
curl -s -H "$H" $P/api/integrations/nas/nas/overview      # pools, disks, alerts, utilisation: read now
curl -s -H "$H" -X POST $P/api/jobs -d '{"action": "nas-check", "target": "nas"}'
curl -s -H "$H" $P/api/integrations/nas/nas               # last check: report.items
curl -s -H "$H" -X POST $P/api/integrations/nas/nas/adopt -d '{"kind": "dataset", "key": "tank/media"}'
curl -s -H "$H" "$P/api/nas-shares?machine=web01"         # the NFS shares of every NAS, and whether web01 may mount them
curl -s -H "$H" -X POST $P/api/integrations/nas/nas/share -d '{"path": "/mnt/tank/media", "machines": ["web01"]}'
curl -s -H "$H" -X POST $P/api/integrations/nas/nas/folder \
  -d '{"path": "/mnt/tank/media", "nfs": {"machines": ["web01"]}}'    # a new step of the job nas-shares
curl -s -H "$H" -X POST $P/api/integrations/nas/nas/to-job            # move what is in the connection into that job
curl -s -H "$H" $P/api/nas-updates                        # is there an update for TrueNAS itself
```

NAS differences are not part of the drift check or the Rollout page; schedule a job with a **NAS check** step.

---

## 21. Backups of the machines

The page **Backups** (area *Storage and backups*) shows for every machine how old its newest backup is, those that need
somebody first, and which jobs back them up when. It also builds what is needed for it: a **Proxmox Backup Server** in a small VM, whose data is on your NAS.

```
 Proxmox VE ──backup──▶ Proxmox Backup Server (VM "pbs") ──NFS──▶ dataset on the NAS
     ▲                       ▲   retention, garbage collection, verification
     └──── Proxer: starts the backups, sets the rules, watches ────┘
```

The backup server cuts every disk into blocks and stores equal ones once, over all machines and all days. Leave the
deduplication of ZFS on the NAS **off**: it finds nothing more in this data and costs memory.

### Set it up

Two things work together. The **NAS** only holds the files. The **backup server** is a new VM on Proxmox that Proxer creates
and installs. You need a free fixed address for that VM and a place for the data:

- **a new share on TrueNAS** ([section 20](#20-external-services-truenas)). It does not have to exist: Proxer creates the dataset
  and an NFS share that lets only the backup server in. Or
- **an NFS share that exists**, on any NAS. Proxer changes nothing there. It has to be empty and allow root of the backup server (`no_root_squash`,
  on TrueNAS "maproot user: root"): the server hands the folder to its own account.

**Backups > Set up a backup server…** asks for these, for the time of the nightly backup and for how many backups to
keep. Next to the form you read what will happen, where and in which job. **Create and start now** writes a machine with
the hub module `proxmox-backup-server`, a connection of the type *Proxmox Backup Server* and two jobs, then starts the
first one, **backup-setup**. **Create the jobs only** starts nothing: you look at the job first and run it yourself.

| Job | When | Steps |
|---|---|---|
| `backup-setup` | once; again whenever you change something in it | the template (when missing), the share on the NAS, the VM with its software, the rules of the backup server |
| `backup-machines` | every night | the backup of all machines |

The page lists every step and checks it again
every few seconds:

1. **Dataset and share** on the NAS.
2. **The machine**: created and installed. A new datastore starts with 65536 folders; on a NAS with hard disks this
   can take from some minutes up to an hour, once. When the job ends before that, run it again: it goes on where it was.
3. **Backup server**: Proxer reads its certificate over SSH, pins it in the connection and sets retention, garbage
   collection and verification.
4. **Storage in Proxmox**. This is the one step you do yourself, because only root on the Proxmox host may add a storage.
   Copy the command from the page, run it in the host's shell and paste the password (also copied from the page) when
   it asks. The command contains no secret. It creates the role `ProxerBackup` (`VM.Backup`,
   `Datastore.AllocateSpace`, `Datastore.Audit`), gives it to Proxer's account and token for Proxer's pool and this one
   storage only, and adds the backup server with its fingerprint.
5. **Schedule**: the job **backup-machines** backs up all machines every night. Change it under Jobs like any other.
6. **First backup**: start it with the button.

**A backup server of your own.** Connect it under **External services > Connect a service**, *Proxmox Backup Server*:
the address with port 8007, an account with its realm (`proxer@pbs`) with the role *DatastoreAdmin* on the datastore
and *Audit* on `/system`, and its password as a secret (or an API token, user name `proxer@pbs!name`). Paste its
certificate as the CA, or its name must match a real one. The page Backups then shows the remaining steps.

### Without a backup server

A backup server is the better way, but not required. Proxmox can write backups to any of its storages that may hold them:
a folder on a disk, an NFS or an SMB share. While no backup server is connected, the page Backups has the card
**Without a backup server** for this.

1. **Allow backups on a storage.** In Proxmox under **Datacenter > Storage**, edit a storage of the type Directory, NFS
   or SMB/CIFS and add **Backup** to its content. Best take one that is not on the disk the machines are on.
2. **Give Proxer the right.** Proxmox hides a storage from Proxer that it may not use, so enter the ID of the storage on the
   card (under **Another storage?** when it lists one already). It shows a command: run it once as root on the Proxmox
   host. It creates the role `ProxerBackup` and gives it to Proxer for the machines in its pool and this one storage.
   When no pool is set under **Settings**, it covers every machine on Proxmox, and the card says so.
3. **Back up all now**, or **Back up now** in the menu of a machine. With several storages you choose one on the card. In a
   cluster a machine can only go to a storage that its node has.
4. **On a schedule:** **Back up every night to `<storage>`** on the card creates the job *Nightly backup* (all
   machines, 01:00) in one step; change it like every other job. For another time or only some machines, create a
   job with the step **Machine backup** and enter the storage there (option `storage`). Once a job backs machines
   up, the card names it in place of the button.

What is different from a backup server:

- Every backup is a whole archive (compressed with zstd), so it needs a multiple of the space.
- Nothing verifies the backups. The [restore test](#restore-test-does-the-backup-really-work) works here too.
- **Nothing thins them out.** Proxer never deletes a backup, and a full storage makes the next one fail. Do it in Proxmox, for
  example with `pvesm prune-backups <storage> --keep-last 7` as a cron job of root on the host. This covers every
  backup on the storage, also those of machines Proxer does not manage.
- [App updates](#apps-finished-applications) and updates of container images still ask for a connected backup server
  for the backup they start with.

### The backup job in Proxmox

Every run backs up its machines in **one task per node**: one entry in the task history of Proxmox and one mail, however
many machines there are.

Proxer can also keep a real backup job in Proxmox, the kind you see under **Datacenter > Backup**. Proxmox then
starts the backup itself at the time of the job in Proxer, also while Proxer is down or being updated. A new Proxer may not
write such jobs, so this takes one command:

1. Open **Backups**. The card **Schedules** has **Set up the backup job in Proxmox** (admins only).
2. Run the command shown there once as root on the Proxmox host.
3. Choose **I ran it, check**. The card then says *started by Proxmox* behind the schedule, and the job
   `proxer-<job>` is in Proxmox.

**What the command allows.** Proxmox has no right for backup jobs alone. It asks for *Sys.Modify* on `/` and for
*Datastore.Allocate* on the storage of the backups. The first is given for `/` only and is not handed down, so nodes and
other machines are not part of it, but other settings of the datacenter, such as its firewall, are. The second covers the
settings of that one storage and the backups on it. On a backup server the account of Proxmox still cannot remove any
backup; on a plain storage this right would allow it, though Proxer has no function for that. Without the command
Proxer starts the backups itself, as before.

**How it works from then on:**

- **Change the job in Proxer, not in Proxmox.** Time, machines, storage, mode and on/off follow the job within a minute;
  what is changed there in these fields is set back. Everything else, such as who gets the mail, the bandwidth or
  fleecing, is yours to set in Proxmox and stays.
- The run in Proxer is still there at the same time. It follows the task of Proxmox and shows the result per machine, so
  messages and the overview work as before. A cancel in Proxer does not stop the task: stop it in Proxmox.
- When Proxmox does not start its job within three minutes, or a machine is not in it yet, Proxer makes that backup itself.
- **Run now** in Proxer starts a task of Proxer's own.
- Only a job whose single step is *Machine backup* is handed over. One with more steps is started by Proxer, and so is one
  with a schedule Proxmox has no words for (a day of the month together with a weekday). The card says why.
- Proxmox shows the time with `UTC` when the clock of Proxer's container is on UTC and that of the host is not. It is the
  same moment as in Proxer.
- Jobs you made in Proxmox yourself are not touched. When you remove Proxer, delete its `proxer-…` jobs in Proxmox.

**Without a job in Proxmox** on the card removes it and lets Proxer start the backups again (`proxmox_backup_jobs: false`
in `proxer.yaml`).

### What a backup covers

- VMs and containers Proxer manages (tag `proxer`, containers also `proxer-ct`) are backed up, one after the other, while
  they run. Of a container's volumes only those with **Backup** switched on are part of it. A failed one does not stop
  the others; the run is then failed and the event *Backup failed* goes to your notification channels.
- **The backup server itself is left out.** It cannot store its own frozen disk. Its data is on the NAS; when the VM is
  lost, run the job **backup-setup** again: Proxer creates it anew and it takes over the datastore with all backups. It
  has a new certificate then, so run the command for the Proxmox host from the page once more.
- Physical hosts and folders on the NAS are not covered: use a module like `restic-backup` for the first, snapshots and
  replication of the NAS for the second. One copy in the same house is not enough for data you cannot lose.

| State | Meaning |
|-------|---------|
| backed up | the newest backup is younger than *warn hours* of the connection (48) |
| overdue | it is older |
| damaged | the newest backup did not pass the verification |
| no backup | none on any storage Proxer can see |
| unknown | a storage could not be read, or there is none |

With a backup connection, machines without a recent backup also show up on the overview.

Updates of [apps](#apps-finished-applications) and of [container images](#take-over-a-newer-image-version) make a backup first,
so they wait for this setup too.

### Retention, and who can delete backups

How many backups of each machine stay (default: 7 daily, 4 weekly, 3 monthly) is set in the step **Backup server apply** of the
job `backup-setup`: change it there and run the job. A setup made with 0.17 or older, or a backup server you
connected yourself, has the numbers in the connection; they count as long as no job sets them. When you
delete the job, its numbers go back into the connection, so the retention stays the same. The connection also holds when the server
thins out, frees space and verifies; the step can set these too (`prune_schedule`, `gc_schedule`, `verify_schedule`,
`verify_days`, `verify_new`). The page Backups shows both with the state of the server. **Check** there compares
these rules with the server, **Apply** sets it. Proxer changes only its
own two jobs there (`proxer-<datastore>`); another retention job on the same datastore is reported, because the smaller
numbers win.

Proxer never removes a backup itself. The account Proxmox uses (`pve@pbs`) can write and read backups, but not remove
them, so somebody who takes over the Proxmox host cannot delete them. Whoever controls Proxer can change the retention.

### Restore a machine

**Restore…** in the menu of a machine on the **Backups** page puts it back to one of its backups. Choose the backup,
type the name of the machine, and the run does the rest:

1. It looks first. Whatever can be known to go wrong is refused while the machine still runs.
2. It shuts the machine down and backs up its current state. That backup is in the list afterwards ("before a restore"), so
   you can go back to it the same way. If it fails, nothing is overwritten and the machine starts again. Leave it out only
   for a machine that is broken anyway.
3. It restores the backup in place. The VM ID stays; name, network cards and hardware are those of the backup, because the
   settings inside the machine go by them. From here on a cancel waits for the end.
4. It starts the machine, logs in and asks the [service checks](#service-checks-does-it-really-answer). A machine that was
   off, and that the spec wants off, stays off.
5. It compares the machine with the workspace, which stays as it is. What is newer there than the backup shows up in the
   open changes; the next run on the machine applies it. An app that was updated since the backup runs in its old version
   again, and Proxer knows it: it stays there until `app-install` updates it, with a backup first. To keep the old version,
   save the app with it.

What was written to the machine after the backup is gone from it, and so are its snapshots in Proxmox. Data on a NAS is not
part of a backup and stays.

- **Disks that are not in the backup:** a VM keeps them, attached as before. Of a container Proxmox would delete such a
  volume, so the restore is refused: include the volume in the backups first.
- **After a restore that failed** (a broken backup, a full storage) the machine is off and incomplete, or gone if it is a
  container. The run names the backup of the state before: restore that one, without backing up the current state.
- **When Proxer itself stops in between** (an update, a restart, a crash), Proxmox goes on with the restore. Proxer's run is
  then marked as interrupted, and the next start of Proxer begins a new one (source `resume`) that finishes the work.
  When the restore had not begun yet, that run starts the machine again as it was.
- **A machine that somebody deleted in Proxmox** is no longer in Proxer's pool, and Proxmox then shows its backups to root
  only. Restore it there with the same VM ID (the storage > Backups > Restore) and put it into the pool again.
- **Refused:** a machine with a device or folder of the host (only root may restore it: in Proxmox, the storage > Backups >
  Restore), one that is protected in Proxmox or locked, the backup server itself, and a backup that did not pass the
  verification.

A limited account needs the right to delete on the machine. A job on a schedule can never restore.

### Restore test: does the backup really work?

A backup that was never restored is a hope. A restore test restores the newest backup of a machine as a **copy next to
it**, starts the copy, asks it what a person would ask, writes a report and deletes the copy. The machine keeps running
and is only read.

The copy cannot get in the way: it runs on the bridge `vmbrtest`, which leads nowhere. It keeps its name and addresses, but
it reaches neither your network nor the internet nor the Proxmox host, and nobody reaches it except Proxer.

**What is checked:** the backup can be restored; the machine starts and Proxer can log in; no system service failed; the
disks of `/etc/fstab` are mounted; Docker and its containers run; the databases answer; and the
[service checks](#service-checks-does-it-really-answer) of its modules.

| Result | Meaning |
|---|---|
| passed | everything that was asked is fine |
| passed, with gaps | nothing failed, but some things make no sense in a copy without a network, or do not work on the machine itself either |
| failed | the backup cannot be restored, the copy does not start, or something in it does not work. The report says what |
| not carried out | no backup, no space, the network is missing, ... This says nothing about the backup |

The report also names disks that are **not in the backup**, because Proxmox was told to leave them out.

**Start one:** with **Test the backup…** in the menu of the machine on the **Backups** page, as a run (`restore-test` with the machine as its
target), from an agent through [MCP](#mcp-server-for-ai-agents), or in a job
on a schedule. It takes as long as reading the whole backup, and other runs wait meanwhile. It needs room for the disks on
the default storage and free memory for the machine (`memory_mb` gives the copy less).

| Option | Meaning |
|---|---|
| `backup` | the volume ID of an older backup; left out = the newest. Not in a job |
| `storage`, `memory_mb` | where the copy goes and how much memory it gets |
| `boot_min` | minutes until somebody can log in, before the copy counts as broken (10) |
| `hold_min` | keep the copy that long (at most 60) for a look at it. Not in a job |
| `count` | without a target, or in a job: test only so many machines, those that have waited longest |

The reports are on the same page, under **Restore tests**. A report can be copied as Markdown.

**On a schedule** it is off until you press **Switch on** in the row *Restore tests* of the page
[Checks](#10-checks-and-schedules). That makes an ordinary job,
which you can change: two machines every Sunday, those that have waited longest. As a file it looks like this:

```yaml
id: restore-test
name: Restore test
stages:
  - name: Test
    steps:
      - {name: Two machines, action: restore-test, hosts: {all: true}, options: {count: 2}}
triggers: {schedules: ["0 4 * * 0"]}
```

**Looking into a kept copy** is read-only: services, logs, disks, ports, containers, and the names and sizes of files. There
is no shell in it, for you or for an agent. What somebody finds goes into the report as a note, next to the measured
result, which stays as it is. The copy goes when its time is up, or earlier with **Delete the copy now**.

**The network.** A new installation makes it unless you say no (`PROXER_RESTORE_NET=no`). For an older one,
the Backups page (and `GET /api/restore-tests`) says what is missing and gives the command root runs once on the Proxmox host. It adds the
bridge to `/etc/network/interfaces`, without a port and without an address, and a second network card `restore0` for
Proxer's container. In the container a firewall lets the copies answer Proxer and nothing more. Without the bridge, or when it
has a port or an address, no test runs. The rights are those of the [guided setup](#21-backups-of-the-machines).

**What it cannot test:** a machine with a device of the host (PCI or USB passthrough, a folder of the host, a privileged
container), because only root may restore it. A machine that needs another one to start, such as an app with its
database elsewhere, shows that as failed or not checkable. Data itself is not compared with the original.

Copies have VM IDs from 99000 to 99099 and the tag `proxer-restore-test`. Proxer deletes a machine here only when the
VM ID, the note of the test in its description and its own report agree. After a crash or a restart the copy is found and
deleted.

### API

```bash
curl -s -H "$H" $P/api/backups                            # machines, state, newest backups, jobs
curl -s -H "$H" $P/api/backups/setup                      # the steps with their state
curl -s -H "$H" $P/api/restore-tests                      # restore tests, and whether the network is there
curl -s -H "$H" $P/api/restore-tests/0123456789ab         # one report; .markdown is the same as text
curl -s -H "$H" -X POST $P/api/jobs -d '{"action": "restore-test", "target": "web01"}'
curl -s -H "$H" -X POST $P/api/backups/proxmox-jobs -d '{}' # compare the backup jobs in Proxmox now
curl -s -H "$H" $P/api/backups/servers/pbs                # space, deduplication, last and next runs
curl -s -H "$H" -X POST $P/api/jobs -d '{"action": "vm-backup", "target": "web01"}'
curl -s -H "$H" -X POST $P/api/jobs -d '{"action": "vm-restore", "target": "web01", "options": {"backup": "pbs:backup/vm/101/2026-12-20T01:00:00Z", "allow_overwrite": true}}'
curl -s -H "$H" -X POST $P/api/jobs -d '{"action": "pbs-apply", "target": "pbs"}'
```

---

## 22. Energy: what your servers use and cost

**Overview > Energy** (`#/energy`) shows the power your servers, your NAS and other devices take now, the energy they used
today, this month and this year, and what that costs. The values come from smart plugs in **Home Assistant**.

Proxer only reads. It never switches a plug, calls no service of Home Assistant and writes nothing there.

### What you need

- Home Assistant, reachable from Proxer's container. Proxer was tried with version 2026.12.
- A plug that measures, with **one** device behind it. What else hangs on the plug is counted as well. A device with two
  power supplies on two plugs gets two entries.
- For the plug, a sensor for the power (W or kW), a counter for the energy (Wh, kWh or MWh), or best both.

### Connect Home Assistant

1. In Home Assistant, add a user for Proxer under *Settings > People > Users*. It needs no administrator rights: such
   a user can read the states and the history of the sensors.
2. Log in as this user, open its profile, and create a **long-lived access token** under *Security*. It is shown once and is
   valid for ten years.
3. In Proxer, keep it as an entry of the [secret store](#secrets-the-secret-store), for example `homeassistant/token`.
4. **External services > Connect a service > Home Assistant**: enter the address (`https://home.lab.example` or
   `http://192.168.1.30:8123`) and the name of the secret. **Test connection** says what is wrong when it does not work.
5. Proxer then opens the page where you assign the plugs.

**The token can do more than Proxer does.** Home Assistant has no tokens that only read: whoever has this one can also switch
the devices this user can reach. So keep it in the secret store only, use `https://` where you can, and protect the plugs of
your servers. Many plugs can be locked against switching, in Home Assistant or in the app of their maker, and at their button.

A token that is refused is tried again after 15 minutes only, because Home Assistant can block an address that keeps failing
(`ip_ban_enabled`).

### Assign the plugs, and set the price

**Energy > Plugs and price** (`#/energy/devices`):

- **Price per kWh** and the currency. There is one price, and it is used for the past as well. Without one the page shows
  kWh only.
- **Add a plug**: choose what is behind it (a node of Proxmox, a physical host, an external service such as the NAS, or something else
  with a name of your own), then its sensors. When you choose the power sensor and Home Assistant has exactly one matching energy
  counter, Proxer fills it in. Check it. A sensor belongs to one plug, so nothing is counted twice.

Everything is saved in `energy.yaml` in the workspace. An account limited to some machines does not see the page.

### Read the page

| Part | What it says |
|---|---|
| Now | The power of the last reading, asked every 10 seconds while the page is open |
| Today, this month, this year | Since midnight, the first of the month and January 1, in the time zone of Home Assistant. The hour that is going on is not in it yet |
| The chart | The last 48 hours, 31 days or 12 months, for all devices or one. A lighter bar is a day or month that is not over. A dash means that nothing was measured. **As a table** has the same as numbers |
| By device | The same per device, the one that used the most first |

Proxer never fills a gap with a guess:

- **not known, not measured:** there is no value. The reason stands below the name. It is not a zero, and it is in no sum: *4 of 5
  devices* says how many a sum has.
- **kWh calculated from the power:** the plug has no energy counter (or Home Assistant keeps no statistics of it), so Proxer takes the mean
  power of every hour that Home Assistant kept. This is close, but not a meter reading.
- **3 hours missing:** for these hours Home Assistant has no value, for example because the plug was offline. The real sum can
  be higher; a counter often adds what it missed to the next hour. An hour in which the counter jumped (it fell, or rose by more than 25 kWh, which no plug delivers) counts as missing
  as well. This happens when a plug is replaced or reset.
- **since …:** the plug was added after the period began.

The sum is what is behind your plugs, not the use of your whole home. The cost is energy times price: basic fees and prices that change
over the day are not in it.

When Home Assistant does not answer, the page says so. The watts are gone then, and the sums stay as they were read last.

### Where the history is

In Home Assistant. It keeps one value per hour for good (*long-term statistics*) for sensors with a `state_class`; the sensors
of a plug normally have one. Proxer stores none of it and holds what it read in memory for ten minutes. When a sensor has no history, the
form says so.

### API

```bash
curl -s -H "$H" $P/api/energy                             # watts now, kWh and cost per device and in total
curl -s -H "$H" "$P/api/energy/history?period=month"      # kWh per device: hour (48), day (31) or month (12)
curl -s -H "$H" $P/api/integrations/homeassistant/energy/sensors   # the sensors to choose from
curl -s -H "$H" -X PUT $P/api/energy/config -d '{"price": 0.32, "currency": "EUR", "meters": [
  {"id": "pve", "connection": "homeassistant", "power": "sensor.server_plug_power", "energy": "sensor.server_plug_energy",
   "measures": {"kind": "node", "id": "pve"}}]}'
```

`null` means *not known*. For agents there is the tool `get_energy`.

## 23. AI mode and chat

The AI mode is a chat with a small language model that runs inside Proxer's own container. You ask about your machines, or
say what to change, in English or German. Nothing leaves your network, and no other machine is made for it.

### Switch it on

**Settings > AI mode > Switch on** (admins). There is nothing to choose. Proxer downloads the model and starts it; the card
shows how far it is:

| | |
|---|---|
| Downloads | The program [llama.cpp](https://github.com/ggml-org/llama.cpp) and the model, 1.3 GB, from GitHub. Both have a fixed version and are checked against their SHA-256 |
| Memory | At least 1.7 GB free in Proxer's container when it is switched on. After five minutes without a question the model leaves the memory |
| Disk | At least 2 GB free in Proxer's container |
| Processor | 64-bit Intel or AMD. A graphics card is not needed. The model uses up to 4 cores and has low priority, so the web UI goes first |

When the card says *Ready*, **Chat** is in the side bar for everybody who can log in.

**The container is too small.** Proxer has no right to change its own container, so the card shows the command for the Proxmox
host instead, for example `pct set 120 --memory 3072`. It counts at once, without a restart, and the button can then be
used. Installations from before 0.34 have 2 GB of memory unless you chose more.

The model is a service of its own (`proxer-ai.service`) with its own user, who cannot read Proxer's data or secrets. When the
container runs out of memory, the model ends first and Proxer stays up. **Switch off** ends the conversations and deletes
the model again. A backup of Proxer's container on Proxmox holds the model too; Proxer's own backups do not.

**From Proxer 0.33.** That version made a container, `proxer-ai`, for the model. It goes on working after the update. **Move
into Proxer** on the card loads the model into Proxer's own container and stops the other one. Proxer does not delete it: do
that on its page.

### How fast it answers

| | 2 cores | 4 cores |
|---|---|---|
| A question about your machines, the model is loaded | 1 to 5 seconds | 1 to 3 seconds |
| Loading the model and reading the list of your machines | about 25 seconds | about 15 seconds |

Measured on two and four cores of an Intel Core i9-12900H with 10 machines. Older processors and more machines take longer.

- **Loading happens when you open the chat**, while you still type. A question you send before it is done waits for the rest.
- **Keep the model in memory** (Settings > AI mode) leaves the model loaded when nobody asks. That takes 1.7 GB of memory all the
  time. Proxer reads the list of your machines when somebody opens the chat, so the very first answer can still take a moment.
- **More cores.** With fewer than 4, the card shows the command for the Proxmox host, for example `pct set 120 --cores 4`. It
  counts at once: the model notices and starts anew. Proxer cannot do this itself, because it has no right to change its own
  container. An update of Proxer does not change it either.

Simple questions, such as "Are updates open?" or "How much memory does web01 have?", are answered by Proxer in a fixed
sentence as soon as the model has chosen what to look up.

### Ask

The model reads the same things you see: the machines with their addresses and software, open updates, current problems,
backups, proxy hosts, runs, energy and the hub. Lists and numbers below an answer come from Proxer itself and never went
through the model. When the two differ, the list is right.

For a question on how something is done the chat shows the sections of this guide that fit, in English.

Ask for one thing at a time, and name the machine. It remembers your last question and its answer, so "and restart it" works.
**New chat** starts over. A conversation is yours alone, lives in memory and is gone after a day or a restart of Proxer.

### Change something

What you want to change comes as a card. Nothing happens before you press its button.

| You say | What the button does |
|---|---|
| "New container test-1 with 2 GB" | Creates the machine, with software from the hub if you named some |
| "Install Paperless on docs-1" | Installs a module at once. An app opens its form, filled in as far as possible |
| "Give photos 2 more cores", "make the disk of db-1 64 GB" | Changes cores, memory or disk. A disk only grows |
| "Restart gateway", "stop test-1" | Starts, shuts down or restarts the machine |
| "Back up db-1", "update all machines" | Starts the backup or the update |
| "Open cloud.example.org on web-1" | Adds a proxy host on your proxy connection |
| "Delete test-1" | Deletes the machine and its disks. You type its name first |

- Each value says whether it is **from you** or **from Proxer**, and you can change it on the card. A change shows the old value
  and the new one.
- Two steps for one machine come as two cards, and the second waits for the first.
- The button starts a normal run, with a link to it. The change is a commit in the history, and the audit log says `chat`.
- Something the hub does not have gets a card that says so, with a [prompt for a large model](#when-the-hub-does-not-have-it).

### When the hub does not have it

The small model cannot write a module. A large one can, so the card *Not in the hub* has a finished prompt for Claude or Codex.
**Copy the prompt**, and paste it there.

- It works best when the large model is [connected to Proxer over MCP](#mcp-server-for-ai-agents): it then checks its draft against
  Proxer and can save it when you say yes. Without that, it gives you the files, and you paste the module into
  **Building blocks > Modules > New module**, tab *YAML*, which shows errors before anything is saved.
- The prompt asks for a draft first. Nothing is saved, installed or started before you agree.
- It is a fixed text from Proxer, not one the small model wrote. In it are your words, the machine you named with its type, its
  system and what it has from the hub, what the hub has that is near your wish, and where the rules for a module are.
- **It goes to another provider when you paste it there.** Proxer never puts a stored secret or an address in. From your own words it
  takes out addresses, names that end in `.lan`, `.local` and the like, and what looks like a password. It cannot recognise
  everything: the whole text is on the card, so read it, and change or delete what you do not want to send.

### Ask from the search

You do not have to open the chat. Open the search (`Ctrl K`), type what you want, for example "give photos 2 more cores", and
press Enter on **Ask the model**. The answer or the card appears in the search, with the same buttons and the same checks as in the
chat.

- The search itself works as before. Typing never asks the model, only choosing that entry does. What the search finds comes
  first, and a single word that finds nothing is not sent before you pick the entry.
- The entry is there when the model is ready.
- After a pause the model is loaded first, and the search shows how long it has been at it. You can close the search meanwhile: the
  answer is in the chat.
- The question and its answer join your conversation in the chat, and nothing of that is lost. The model does not get
  what was said there before, because you do not see it in the search: name the machine instead of saying "it". A second
  question without closing the search follows on the first one.
- When you ask for the same change again, the new card takes the place of the open one in the chat.
- While your last question is still being answered, the next one waits for it. Closing the search then drops the one that waits.

### What it may do

The chat does what the person who is logged in may do. A viewer gets answers, but no buttons. An account that is limited to
some [machines](#machine-groups) hears about those only. API tokens cannot use the chat: agents have the MCP server.

Before a card is shown, Proxer checks the proposal: a machine has to exist and be named in your message, a number has to
be in it, and a machine is never built anew. What does not pass goes back to the model, and you see nothing of it.

It is a small model. It can misunderstand you, so read the card before you press the button. It does not know your
passwords, never sees a secret, and cannot run commands.

### When it does not answer

The card in the settings says why, with the run. **Set up again** repeats the installation; what is there already is kept.
On the container, `systemctl status proxer-ai` and `journalctl -u proxer-ai` show the program. It listens on `127.0.0.1:9001`
only, and Proxer reaches it over its own SSH connection.
