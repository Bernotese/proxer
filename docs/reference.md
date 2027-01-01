# Reference

The details behind the [README](../README.md): what the installer does, where things live, logins and
roles, the API, the environment variables and the CLI. Step by step for a first install:
[first-deploy.md](first-deploy.md). Day-to-day use: [user-guide.md](user-guide.md).

## Features in full

- **Native engine.** No Terraform, no Ansible, no state file: Proxmox is read live, the spec in
  git is the desired state. Proxmox VE 8.4+ and 9, Ubuntu and Debian guests.
- **VMs and LXC containers.** Both are machines with the same plan, modules, updates and drift;
  containers come from Proxmox's system templates, unprivileged, with volumes.
- **Images.** Ubuntu 26.04/24.04/22.04 and Debian 13/12 cloud images become templates, one per image,
  with the guest agent baked in, customised (packages, files, commands) and rebuilt on a schedule
  if you like. Home Assistant OS comes as an appliance: a VM Proxer builds but never logs in to.
- **Modules.** Installed from the [hub](hub.md): the base setup (`disks`, `qemu-guest-agent`, `timezone`, `apt`, `unattended-upgrades`,
  `ssh-hardening`, `journald`), `logrotate`, `remove-snap`, `sudo`, `users`, `ssh`, `firewall`, `motd`, `zsh`, `docker`,
  `compose-app`, `container`, `nginx`, `apache`, `caddy`, `chrony`, `postgresql`, `mariadb`, `mysql`,
  `mysql-database`, `postgresql-database`,
  `database-dumps`, `restic-backup`, `nfs`, `ssl`, `proxmox-backup-server`, the router modules (`router`, `dhcp-server`, `dns-forwarder`,
  `router-firewall`, `port-forward`), `node-exporter`, `postgres-exporter`, `mysql-exporter`, `cadvisor`,
  `prometheus`, `grafana`, the coding agents (`claude-code`, `codex`, `docker-sandboxes`, `hermes-agent`) and `ai-projects`, `gitlab-ce`, `gitlab-runner`, and your own in a
  few lines of YAML ([modules.md](modules.md)).
- **Rollout page.** One place that shows what a change does, stage by stage (spec, Proxmox,
  guests, drift check), before you run it.
- **Jobs (pipelines).** Job definitions in `jobs/*.yaml` with stages and steps, run by hand, on a
  cron schedule or from a webhook, with messages of their own;
  failed runs, missed schedules, new drift, new vulnerabilities and more reach you over Discord, ntfy,
  e-mail or a webhook.
- **Secret store.** An encrypted vault with environments and per-user access; specs only hold
  references.
- **Updates and vulnerabilities.** Pending apt packages, newer container images and known
  vulnerabilities (OSV.dev) per machine; upgrades run as jobs.
- **Users and roles** (admin, operator, viewer), **API tokens** with scopes, and an **MCP server**
  for AI agents. Everything in the UI is also in the API.
- **Git remote.** The workspace is mirrored in a private git repository: every commit is pushed there
  over SSH with a key of its own, never with force.
- **Drift, schedules, live status, system log.**

## What the installer does

Run on the Proxmox VE host (8.4+ or 9) as root:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Bernotese/proxer/main/install/proxer.sh)"
```

It shows one settings form in the terminal (ID, hostname, CPU/RAM/disk, storages, bridge, VLAN,
static IP, ports, pool, API token, version, repository and access token, backup encryption,
restore tests): select a line to change it, then **Install**. After that it:

1. creates the directory storage `proxer` (`/var/lib/proxer-storage`, content `snippets`,
   `import` and `vztmpl`) for cloud-init snippets, image and container template downloads,
2. creates an unprivileged Debian LXC (`nesting=1`, starts on boot, tag `proxer`) with that
   storage bind-mounted at `/mnt/proxer-storage` (an `lxc.mount.entry` line in the container's
   config, not a mount point `mpN`: Proxmox takes no snapshot of a container that has a bind
   mount as mount point),
3. creates the Proxmox user `proxer@pve`, a role `Proxer` with only the privileges the engine
   needs, the pool `proxer` (every VM and template Proxer creates goes there) and a privilege
   separated API token. The role is granted on that pool, the VM storages, the node and the
   bridges, not on `/`. A second role, `ProxerRead` with `VM.Audit` and `Pool.Audit` alone, is granted on `/vms` and `/pool`, so that the page
   Machines can show the other VMs and containers too (unless switched off, `PROXER_READ_ALL=no`). The token is stored in `/etc/proxer/secrets.env` together with the
   endpoint it is bound to, and the cluster CA goes to `/etc/proxer/pve-ca.pem`,
4. builds the UI and installs Proxer as `proxer.service`, generates Proxer's SSH key
   (`/etc/proxer/ssh/id_ed25519`) and seeds the settings (endpoint, node, storage, bridge),
5. creates a self-signed certificate (the UI is served over HTTPS on port 8443; port 8080 only
   redirects), sets a random admin password, creates a backup passphrase and installs a daily
   timer for encrypted backups, and prints the URL, the password and the backup passphrase (once
   each: store the passphrase somewhere else) and a `proxer doctor` readiness report,
6. prepares the network for restore tests (unless switched off, `PROXER_RESTORE_NET=no`): the bridge
   `vmbrtest` in `/etc/network/interfaces`, without a port and without an address, and a second network
   card `restore0` on it for the container. If network changes are waiting in Proxmox, this is skipped with a warning:
   apply or revert them, then run the command the page Backups shows.

An install from before 0.3 is brought to the same least-privilege setup with
`bash proxer.sh --fix-permissions <CTID>` on the host.

Then build the `ubuntu-24.04` image under **Images** and create your first VM.

Unattended: `bash proxer.sh -y` with `PROXER_*` variables (see `proxer.sh --help`), e.g.
`PROXER_CTID=150 PROXER_IP=192.168.1.20/24 PROXER_GW=192.168.1.1`. From a local checkout
(also works when the repository is private): `bash install/proxer.sh --source .`. For a private
repository, run the installer from a checkout cloned with an access token (it takes repository and
token from there), or set the token in the form or as `PROXER_REPO_TOKEN`.

The installer installs the latest release (tag `vX.Y.Z`; `PROXER_VERSION=X.Y.Z` picks one) with
the dependency versions recorded in it (`backend/requirements.lock` with hashes,
`frontend/package-lock.json`). To update, run the installer again: it finds the container, takes a
snapshot, saves a rollback point and installs the new version; a failed update is put back
automatically and `proxer-rollback` goes back by hand. Inside the container: `proxer-update` updates to the latest
release, `PROXER_VERSION=X.Y.Z proxer-update` pins one (workspace and secrets stay), `proxer passwd` changes the admin password, logs are in `journalctl -u proxer`.

### Verified installation

Every release is published with a manifest, `SHA256SUMS`, and its signature by the release key,
`SHA256SUMS.sig`. The installers carry the public key and check before they use anything they
downloaded: the signature of the manifest, then the host script the in-container installer and
the in-container installer every file of the release tag ([which files](ci.md#release-files)).
A release that does not pass is refused and nothing changes; on an update the installed version
keeps running.

| Setting | Meaning |
|---|---|
| `PROXER_VERIFY=auto` | Default. A signed release must pass. A release from before releases were signed (up to 0.12.0), a branch, and a repository whose release files are not known pass with a warning. From the first signed version on, a release without a valid signature is refused |
| `PROXER_VERIFY=require` | Only a signed release whose files all match |
| `PROXER_VERIFY=no` | No check |
| `PROXER_RELEASE_URL` | Where the release files are, for a repository that is not on github.com: `<this>/vX.Y.Z/SHA256SUMS` |

The quick start pipes `install/proxer.sh` from `main` into a shell, and that first script cannot
check itself. To check it before it runs, take it from a release and verify it with tools the
Proxmox host already has (`ssh-keygen`, `sha256sum`):

```bash
base=https://github.com/Bernotese/proxer/releases/latest/download
curl -fsSL -O "$base/proxer.sh" -O "$base/SHA256SUMS" -O "$base/SHA256SUMS.sig"

# the release key (compare it with the fingerprint below)
echo 'release@proxer namespaces="proxer-release" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEYqL1EUdnfzHC5UXr8YeAGdt3vD1tZ4CK3F0u0iGEJ3' > proxer-release-signers

ssh-keygen -Y verify -f proxer-release-signers -I release@proxer -n proxer-release \
  -s SHA256SUMS.sig < SHA256SUMS            # Good "proxer-release" signature for release@proxer ...
sha256sum -c --ignore-missing SHA256SUMS    # proxer.sh: OK
PROXER_VERIFY=require bash proxer.sh
```

Run the installer only when both checks say so. The `Good ... signature` line ends with the
fingerprint of the key that signed, which must be this one:

```
SHA256:SZahR/rTR5M2j36AI/OT0wnCl7is821kuNDbO4wqw0g
```

In a clone of the repository, git checks the tag of a release (signed from 0.28.0 on) with the same key:

```bash
echo 'release@proxer namespaces="git" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEYqL1EUdnfzHC5UXr8YeAGdt3vD1tZ4CK3F0u0iGEJ3' > proxer-tag-signers
git -c gpg.format=ssh -c gpg.ssh.allowedSignersFile="$PWD/proxer-tag-signers" tag -v v0.28.0
```

It prints the tag, which must name the version you asked for, and a line `Good "git" signature` with the fingerprint above.
GitHub itself shows the tag as "Unverified", because the key belongs to no GitHub account.

The first signed release is 0.13.0; older ones have no signature, and the commands above have
nothing to verify there. The fingerprint is in the README too. The key is independent of the
download when you take it from another place than the release itself: this page in a checkout or
at an earlier tag, or the copy in an installer you already trust (`install/release-signers`). How
the key is changed, and what happens when it leaks, is in [CI/CD](ci.md#signing-key).

## Paths

| Path | What |
|---|---|
| `/opt/proxer/{src,venv}` | source and Proxer venv |
| `/opt/proxer/rollback-points` | names, versions, dates and sizes of the rollback points, written by the installer for the page *Proxer update* (the points are in `/var/lib/proxer-rollback`, root only) |
| `/run/proxer` | where the service puts its request for an update (`update-request`, a version and nothing else); gone with every restart |
| `/usr/local/lib/proxer-self-update.py` | root's program that checks this request and runs `proxer-update`, started by `proxer-self-update.path` |
| `/run/proxer-ai/on` | says that the model of the AI mode is wanted; written by the service, seen by `proxer-ai.path` |
| `/usr/local/lib/proxer-ai.py` | loads and runs the model as the user `proxer-ai` (`proxer-ai.service`) |
| `/var/lib/proxer-ai` | the model and its program, 1.3 GB, while the AI mode is on, and `status.json` |
| `/var/lib/proxer-update` | how the last update from the web UI went: `status.json` and `update.log`, written by root, readable for the service |
| `/etc/proxer/` | `proxer.env`, `secrets.env` (Proxmox token), `ssh/`, `admin.hash`, `users.json`, `machine-groups.json` (who is limited to which machines), `oidc.json` (login provider with its client secret), `api-tokens.json`, `cli.token` (the CLI's own token), `session.key`, `sessions-revoked.json`, `tls/` (the web UI's certificate and key), `pve-ca.pem`, `vault.key` (key of the secret store), `backup.pass` (backup passphrase), `git-sync/` (key pair and known hosts of the workspace's git remote), `documentation-git/` (the same for the git repository of the documentation) |
| `/var/lib/proxer/workspace` | the git repo: `vms/`, `hosts/`, `images/`, `modules/`, `jobs/`, `integrations/`, `certificates/`, `subnets/`, `apps/`, `sets/`, `baseline.yaml`, `dashboard.yaml`, `energy.yaml`, `proxer.yaml`, `hub.lock.yaml`; runtime data in `.proxer/` (not in git) |
| `/var/lib/proxer/backups` | archives of `proxer backup` |
| `/var/lib/proxer/documentation-git` | Proxer's copy of the git repository the documentation is written to |
| `/var/lib/proxer/acme` | Certbot's account keys and copies of certificates |
| `/mnt/proxer-storage` | the host's `proxer` storage (snippets, image imports, container templates) |

## Login and roles

The UI and API are behind a login with a user name and a password. The owner account is `admin`:
set its password inside the container with `proxer passwd` (or
`echo "$PW" | proxer passwd --stdin` from a script). Further users with a role are created under
**Users** or with `proxer user add NAME --role admin|operator|viewer`:

| Role | May |
|---|---|
| admin | everything, including users, API tokens, settings, secret environments, the system log and the audit log |
| operator | change the spec and start runs (machines, images, modules, jobs, rollouts, updates) |
| viewer | read only; the UI shows its pages without the write actions |

What a user sees of the secret store is set per secret environment, not by the role alone.

Everyone changes their own password under Settings > Your account. The scrypt hash of the owner is stored in
`/etc/proxer/admin.hash`, further users in `/etc/proxer/users.json`, and sessions are signed with
`/etc/proxer/session.key` (all mode 600). Changing a password logs out that user's sessions
(changing the owner's logs out everyone). Deleting a user ends their sessions for good: a new
account with the same name is a different account, and an old session is not valid for it. After 5 wrong passwords from one address, login is
locked for that address for 15 minutes; `proxer passwd` for `admin` lifts that.

People can also sign in through an OpenID Connect provider
([user guide](user-guide.md#login-provider)); the owner's password keeps working.

If a reverse proxy with its own login (Authelia, Authentik, …) sits in front of Proxer, you can
turn the built-in login off with `PROXER_AUTH=off`. Never do that on a port others can reach.

## API

Everything the UI does goes through the REST API (OpenAPI at `/api/docs`). For scripts and AI
agents, create a token (Settings > Users > API tokens, or `proxer token create NAME` in the container):

```bash
export PROXER=https://192.168.1.20:8443 TOKEN=pxr_…   # add --cacert or -k for the self-signed certificate
curl -s -H "Authorization: Bearer $TOKEN" $PROXER/api/plan
curl -s -H "Authorization: Bearer $TOKEN" -X PUT $PROXER/api/vms/web01 \
  -H 'Content-Type: application/json' \
  -d '{"name": "web01", "image": "ubuntu-24.04", "cores": 2, "memory_mb": 2048,
       "modules": [{"id": "docker"}]}'
curl -s -H "Authorization: Bearer $TOKEN" -X POST $PROXER/api/jobs \
  -H 'Content-Type: application/json' -d '{"action": "deploy", "target": "web01"}'
```

JSON Schemas for every file type:
`/api/schema/{vm,host,image,module,settings,baseline,job,integration,certificate,subnet,app,app-set}`. The
workspace's `AGENTS.md` explains the layout and rules for AI agents.

## Notification webhook

A channel of type *Webhook* ([user guide](user-guide.md#notifications)) gets one `POST` per message,
with `Content-Type: application/json`:

```json
{
  "version": 1,
  "source": "proxer",
  "event": "run_failed",
  "level": "error",
  "time": "2026-12-21T03:00:12Z",
  "title": "Run failed: Nightly",
  "message": "Run: Nightly\nStatus: failed\nTrigger: schedule (scheduler)\nDuration: 12s",
  "text": "Run failed: Nightly\nRun: Nightly\n...\nhttps://proxer.lab/#/jobs/3f2a9c",
  "link": "https://proxer.lab/#/jobs/3f2a9c",
  "data": {
    "events": ["run_failed"],
    "run": {"id": "3f2a9c", "action": "pipeline", "target": "nightly", "job": "nightly", "name": "Nightly",
            "status": "failed", "trigger": "schedule", "actor": "scheduler", "started": 1797822000.1,
            "finished": 1797822012.4, "failed_steps": ["configure › web"], "failed_hosts": ["web01"]}
  }
}
```

- `event` is one of the ids of `GET /api/notifications/events`, `run_cancelled` (only for a job that
  names the channel) or `test`. `level` is `error`, `warning` or `info`.
- `text` is title, message and link in one, for receivers that show a single text.
- `link` is `null` without a **Public URL** in Settings.
- `data` depends on the event: `run` and `events` for everything a run ended with (plus `machines` or
  `certificates` when it changed some), names and counts for the rest. Never output, values or secrets.
  Fields are only added; `version` changes when one is removed or changes its meaning.

Any 2xx status counts as delivered. Redirects are not followed, the timeout is 10 seconds and there is
no second try. With a token, the request has `Authorization: Bearer <token>`, or the token alone in
the header you name.

## Facts of the daily summary

The [daily summary](user-guide.md#daily-summary) as data: `data` of the webhook event `summary`, and what a language model
is given. It is made for a small model: finished sentences, nothing to calculate, at most ten facts (a webhook gets 25).

```json
{
  "version": 1,
  "language": "en",
  "date": "2026-12-31",
  "quiet": false,
  "counts": {"bad": 1, "soon": 2, "info": 1},
  "facts": [
    {"level": "bad", "kind": "backup", "machine": "web01", "text": "The backup “Nightly” failed for web01."},
    {"level": "soon", "kind": "disk", "machine": "db01", "text": "db01: disk / will be full in about 12 days, 81% now."},
    {"level": "soon", "kind": "update", "machine": null, "text": "31 security updates on 8 machines: app01, db01, ..."},
    {"level": "info", "kind": "unchecked", "machine": null, "text": "Not checked: restore tests."}
  ],
  "more": 0
}
```

- `level`: `bad` (urgent), `soon` (can wait for days) or `info`. The facts are sorted by it, then by `kind`, in this order:
  `proxmox`, `machine`, `service`, `connection`, `backup`, `disk`, `job`, `vulnerability`, `certificate`, `restore_test`,
  `update`, `restart`, `drift`, `version`, `release`, `unchecked`.
- `machine` is `null` when the fact is about none, or about several: more than three with the same share one sentence.
- `text` is in `language` (`en` or `de`) and holds every number. `counts` counts all facts, `more` those left out.
- `quiet`: nothing is `bad` or `soon`. There can still be `info`.

`GET /api/summary` has all facts, each with `href` (its page in the web UI), and `title`, `at`, `next`, `last` and `channels`.

With the [AI mode](user-guide.md#23-ai-mode-and-chat) on, Proxer's own model gets this form and writes the opening of the summary.

## Environment variables

They are in `/etc/proxer/proxer.env`, which systemd reads at every start of the service. Admins change four of them in the
web UI, under [Settings > Proxer service](user-guide.md#proxer-service): `PROXER_FORWARDED_ALLOW_IPS`,
`PROXER_LOG_FORMAT`, `PROXER_GIT_NAME` and `PROXER_GIT_EMAIL`. The page shows the others that matter. A line you add to the file by hand counts
after a restart (`systemctl restart proxer`). An update writes the file anew: it resets the paths, the listen address
(`PROXER_HOST`, back to `0.0.0.0`), the ports and the certificate files, keeps the variables the installer does not set
itself, and drops comments.

Environment variables: `PROXER_WORKSPACE` (default `./workspace`), `PROXER_CONFIG_DIR`
(default `/etc/proxer`), `PROXER_SECRETS` (default `$PROXER_CONFIG_DIR/secrets.env`),
`PROXER_SSH_KEY`, `PROXER_TOKENS_FILE`, `PROXER_AUTH` (`on`/`off`), `PROXER_HOST` (default
`0.0.0.0`), `PROXER_PORT` (default `8080`), `PROXER_TLS_CERT` and `PROXER_TLS_KEY` (serve HTTPS),
`PROXER_HTTP_REDIRECT_PORT` (plain HTTP that only redirects to HTTPS), `PROXER_LOG_LEVEL`
(`debug`, `info` (default), `warning`, `error`; the Log level setting in the UI wins),
`PROXER_LOG_FORMAT` (`text` or `json`), `PROXER_LOG_FILE` (also log to this file, rotated),
`PROXER_FORWARDED_ALLOW_IPS` (reverse proxies whose `X-Forwarded-*` headers are trusted, default
`127.0.0.1`), `PROXER_BACKUP_DIR` (default: `backups/` next to the workspace), `PROXER_BACKUP_PASSPHRASE_FILE`
(default: `backup.pass` in `$PROXER_CONFIG_DIR`; backups are encrypted when it exists),
`PROXER_VAULT_KEY_FILE`, `PROXER_PASSWORD_FILE`, `PROXER_SESSION_KEY_FILE` (default: `vault.key`,
`admin.hash`, `session.key` in `$PROXER_CONFIG_DIR`), `PROXER_GIT_SYNC_DIR` (default: `git-sync/` in
`$PROXER_CONFIG_DIR`; key pair and known hosts of the workspace's git remote), `PROXER_STATIC` (directory of the built
UI), `PROXER_GIT_NAME` and `PROXER_GIT_EMAIL` (author of the workspace commits), `PROXER_ACME_DIR`
(Certbot's data, default `acme/` next to the workspace), `PROXER_CERTBOT` (another certbot executable), `PROXER_HUB_INDEX` (another index for `make hub-snapshot`). For the CLI's
job commands: `PROXER_URL` (default: the local service) and `PROXER_TOKEN` (an API token; by
default the CLI keeps its own in `$PROXER_CONFIG_DIR/cli.token`). The access to Proxmox is in `secrets.env`:
`PROXMOX_VE_API_TOKEN`, `PROXMOX_VE_ENDPOINT` and `PROXMOX_VE_CA` (the pinned certificate, default `pve-ca.pem` next to it).

### Change the ports

The installer sets the ports and remembers them for every update, so they are changed by running it again as root in the
container, with a copy, because it replaces its own source. It installs the version you name (without
`PROXER_VERSION` the latest release) and saves a rollback point first, like an update:

```bash
install -m 700 /opt/proxer/src/install/proxer-install.sh /root/proxer-install.sh
PROXER_HTTPS_PORT=443 PROXER_PORT=80 PROXER_VERSION=X.Y.Z bash /root/proxer-install.sh
```

If the service does not come up on the new port, the installer puts the state before it back. `PROXER_VERSION=X.Y.Z` also pins the install to
that release; `PROXER_VERSION=latest` follows releases.

## CLI

| Command | What |
|---|---|
| `proxer serve [--host H] [--port P]` | run the web UI and API (default) |
| `proxer passwd [--stdin] [--user NAME]` | set the password of `admin` (or of NAME) |
| `proxer user add NAME [--role R] [--stdin]`, `proxer user list`, `proxer user remove NAME` | further logins with a role |
| `proxer token create NAME [--scope read\|write\|admin\|secrets] [--expires-days N] [--deletes ask\|alone]`, `proxer token set NAME --deletes ask\|alone`, `proxer token list`, `proxer token revoke NAME` | API tokens. `--deletes ask`: what the token deletes [waits for a person's approval](user-guide.md#deletions-that-need-your-approval) (default of a new token, except with the scope `read`) |
| `proxer doctor` | readiness checks |
| `proxer trust [--endpoint URL] [--ca FILE] [-y]` | bind the Proxmox token to an endpoint and pin its certificate |
| `proxer set KEY VALUE` | change one setting in `proxer.yaml` (validated and committed) |
| `proxer plan`, `proxer apply [VM]`, `proxer deploy [VM]` (`--allow-destroy`, `--allow-replace` with a VM name or `--replace-vmid ID`), `proxer configure [VM] [--check]`, `proxer drift`, `proxer image build ID` | start a run through the local API and follow its log |
| `proxer services [VM]` | ask the service checks of the modules now, through the local API |
| `proxer dns check\|apply [CONNECTION]`, `proxer proxy check\|apply [CONNECTION]`, `proxer nas check\|apply [CONNECTION]`, `proxer pbs check\|apply [CONNECTION]` | compare or apply DNS records, proxy hosts, NAS datasets and shares, and a backup server's retention and checks ([user guide](user-guide.md#17-external-services-dns-records-for-your-machines)); `apply --keep` (DNS, proxy, NAS) removes nothing |
| `proxer vm-backup [VM] [--storage S]` | back up machines with Proxmox |
| `proxer cert issue ID [--force]`, `proxer cert renew [--force]`, `proxer cert list` | Let's Encrypt certificates |
| `proxer app list`, `proxer app install ID`, `proxer app remove ID` | apps ([app-sets.md](app-sets.md)), through the local API: list them, set one up on its machine, take it off again |
| `proxer hub list [--installed\|--updates]`, `proxer hub install ID[@VERSION] ...`, `proxer hub install --set ID [--images]`, `proxer hub install --app-set ID[@VERSION]`, `proxer hub update [ID ...] [--keep\|--replace]`, `proxer hub remove ID`, `proxer hub refresh` | modules, apps and images from the hub ([hub.md](hub.md)), through the local API: list what the hub offers and what is installed, install (with requirements), update (all with an update when none is named; `--keep` / `--replace` decide for a module that was changed here), remove (refused while used), fetch the indexes now |
| `make hub-snapshot` (repository) | refresh the copy of the official hub inside the package (`backend/proxer/hub_snapshot/`) |
| `proxer backup [--dest DIR] [--keep N]`, `proxer restore FILE [--force] [--passphrase-file FILE] [--backup-token]` | archive and restore workspace and `/etc/proxer` (encrypted when a passphrase file exists); a backup is copied to the NFS share in `own_backup`, and FILE can be `server:/share[/archive]` |
| `proxer backup --set-passphrase [--stdin] [--force]` | create the passphrase file that makes backups encrypted (prints a generated passphrase once) |
| `proxer version` | print the version |
