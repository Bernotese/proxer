# First deploy

A checklist from an empty Proxmox host (VE 8.4+ or 9, single node) to a configured Ubuntu VM.
Every step can be re-run.

## 1. Install Proxer on the Proxmox host

The repository is public, so no credentials are needed. Use one of these, as root on the Proxmox
host.

```bash
# a) The one-liner: downloads the installer and runs it.
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Bernotese/proxer/main/install/proxer.sh)"

# b) Clone, then run the installer. The container clones the repository itself, from the origin
#    of this checkout, so `proxer-update` keeps working.
apt install -y git
git clone https://github.com/Bernotese/proxer.git /root/proxer
bash /root/proxer/install/proxer.sh

# c) From the checkout only, no git remote in the container (it then cannot fetch updates itself).
bash /root/proxer/install/proxer.sh --source /root/proxer
```

A private fork needs an access token that can read it. Clone it with
`https://x-access-token:<TOKEN>@github.com/<owner>/<repo>.git` (the container then uses the same
token, stored in its git remote `/opt/proxer/src`, root only), or enter the token in the form (line
"Access token") or give it as `PROXER_REPO_TOKEN`.

The installer shows one settings form in the terminal (container ID, hostname, resources,
storages, bridge and VLAN, address, ports, version, repository, access token): select a line to
change it, then **Install**. `-y` with `PROXER_*` variables runs it without the form
([user guide, section 2](user-guide.md#2-installation)).

Running `proxer.sh` again later **updates** the container it finds (tag `proxer`) instead of
creating a second one: it takes a snapshot, saves a rollback point and installs the new version
([user guide, section 14](user-guide.md#14-updating-proxer)). With (c), pass the updated checkout
again (`--source /root/proxer`), because `proxer-update` cannot fetch anything (there is no git
remote in the container). The same by hand:

```bash
cd /root/proxer && git fetch --tags && git checkout vX.Y.Z   # the release to install
tar -czf /tmp/proxer-src.tar.gz --exclude=.git --exclude=node_modules .
pct push <CTID> /tmp/proxer-src.tar.gz /root/proxer-src.tar.gz
pct push <CTID> install/proxer-install.sh /root/proxer-install.sh
pct exec <CTID> -- env PROXER_SOURCE_TARBALL=/root/proxer-src.tar.gz bash /root/proxer-install.sh
```

Options (a) and (b) are easier to keep up to date: `pct exec <CTID> -- proxer-update`.

Which version: (a) and (b) install the **latest release** (the newest tag `vX.Y.Z`), or the one
chosen in the form or named with `PROXER_VERSION=X.Y.Z`; `proxer-update` later follows the latest release or stays on the
pinned one ([user guide, section 14](user-guide.md#14-updating-proxer)). (c) installs the checkout
as it is, so check out the tag you want first (`git checkout vX.Y.Z`). Either way the Python and
npm dependencies are installed exactly as recorded in that source (`backend/requirements.lock`
with hashes, `frontend/package-lock.json`).

After **Install** it:

- creates the directory storage `proxer` at `/var/lib/proxer-storage` (content `snippets`,
  `import` and `vztmpl`) and bind-mounts it into the LXC at `/mnt/proxer-storage` (with an `lxc.mount.entry`
  line in `/etc/pve/lxc/<CTID>.conf`, see below),
- creates the LXC, the Proxmox user `proxer@pve` with the role `Proxer` on the pool `proxer` (plus
  the storages, the node and the bridges, not on `/`), the right to read the other VMs
  (role `ProxerRead`, `PROXER_READ_ALL=no` leaves it out), a privilege separated API token bound to
  the host's endpoint, and copies the cluster CA into the container,
- installs Proxer, makes `/mnt/proxer-storage/snippets` writable for the container's `proxer`
  user, and ends with a `proxer doctor` report, the admin password and the backup passphrase.
  Both are shown once. **Store the backup passphrase outside the container** (password manager):
  backups are encrypted with it and it is in no backup,
- unless switched off in the form (`PROXER_RESTORE_NET=no`), adds the bridge `vmbrtest` (no port, no
  address) to `/etc/network/interfaces` and a second network card on it to the container, for restore
  tests. If network changes are waiting in Proxmox, the installer warns and skips this: apply or revert them, then run
  the command the page Backups shows.

Why the shared storage: Proxmox cannot upload cloud-init snippets through its API. Proxer
writes the vendor data that bakes `qemu-guest-agent` into images there, and downloads the
cloud images into the same storage (`import` content).

If you already have a storage called `proxer`, the installer adds the missing content types
and mounts its path. To set it up by hand on an existing container:

```bash
pvesm add dir proxer --path /var/lib/proxer-storage --content snippets,import,vztmpl
mkdir -p /var/lib/proxer-storage/{snippets,import,template/cache}
echo 'lxc.mount.entry: /var/lib/proxer-storage mnt/proxer-storage none bind,create=dir 0 0' \
  >> /etc/pve/lxc/<CTID>.conf     # a container without snapshots; then: pct reboot <CTID>
uid=$(pct exec <CTID> -- id -u proxer); gid=$(pct exec <CTID> -- id -g proxer)
chown $((100000+uid)):$((100000+gid)) /var/lib/proxer-storage/{snippets,template/cache}
```

The mount is a raw `lxc.mount.entry` line and not a mount point (`pct set <CTID> -mp0 ...`) on
purpose: Proxmox refuses a snapshot of a container that has a bind mount as mount point
("snapshot feature is not available"), on every storage. The line does not show under
*Resources* in the Proxmox UI; `pct config <CTID>` lists it. It belongs to the current config, so
in a container that has snapshots it goes above the first `[section]` of the file, not at the end.
Until 0.12.0 the installer used `mp0`; running `proxer.sh` again on the host rewrites that (the
container is not restarted, the mount stays as it is).

## 2. API token for scripts and AIs (optional)

The UI logs in with a user name and a password: the owner account is `admin`, with the
password the installer printed (further users with a role: **Users**, or `proxer user add`). For `curl`, scripts or an AI agent create a token
(shown once) under **Settings > Users > API tokens**, with `pct exec <CTID> -- proxer token create
laptop`, or through the API:

```bash
curl -sk -X POST https://<ip>:8443/api/tokens -H 'Content-Type: application/json' \
  --cookie "proxer_session=…" -d '{"name": "laptop"}'
export PROXER_TOKEN=pxr_…
curl -sk -H "Authorization: Bearer $PROXER_TOKEN" https://<ip>:8443/api/plan
```

## 3. Check readiness

Open the web UI (`https://<container-ip>:8443`, self-signed certificate), log in, and look at **Settings > Ready to
deploy?**. The same checks run on the CLI with `pct exec <CTID> -- proxer doctor`:

- OpenSSH client, Proxer SSH key, admin password
- shared storage mounted and writable at `/mnt/proxer-storage`
- API token present, Proxmox API reachable
- default node, storage (holds disk images) and bridge exist
- storage `proxer` has `snippets` and `import` content
- at least one built image (or a static template)

## 4. Build the Ubuntu 24.04 image

A new Proxer has no modules and no images: both come from the hub ([hub.md](hub.md)). Install the
base setup (it becomes your baseline) and add the image `ubuntu-24.04` from the hub first.
Pick it as the default image under Settings, so a new machine starts with it.

**Images > Ubuntu 24.04 > Build now** (or `POST /api/jobs {"action": "image-build", "target":
"ubuntu-24.04"}`). The run:

1. reads the checksum from `SHA256SUMS`, then downloads the cloud image into `proxer:import/`
   and verifies it (Proxer does this itself through the mounted storage; Proxmox downloads it
   only when that directory is not writable),
2. creates a build VM (ID from 9000–9999) that imports the disk, boots once with vendor data
   (upgrade, `qemu-guest-agent`, new machine-id) and powers itself off,
3. turns it into the template `ubuntu-24-04` tagged `proxer-image`, `img-ubuntu-24.04`.

It takes a few minutes. There is one template per image: a rebuild replaces it. Add a schedule
on the image (e.g. `0 4 * * 0`, Sundays 04:00) to rebuild it weekly.

## 5. First VM

1. **Machines > New machine.** Image `ubuntu-24.04`, DHCP, a module such as `docker` (install it from the hub first; the base setup comes from the baseline).
2. Save. The spec lands in `vms/<name>.yaml` and is committed (History page). The preview shows
   the Proxmox settings and the module steps.
3. **Review rollout** opens the Rollout page. Stage 2 is the plan: it lists the changes
   (`create web01`). Nothing is changed yet.
4. **Roll out web01** (the `deploy` action) clones the template, sets CPU/RAM/network/cloud-init, grows the disk, starts the
   VM, waits for the guest agent to report an address, writes the VM ID back into the spec,
   then runs the modules over SSH (after cloud-init has finished).

Proxer's own SSH key (`/etc/proxer/ssh/id_ed25519.pub`, shown in Settings) is always added to
every VM next to your keys, so Proxer can log in even when a machine has its own keys.

## Proxmox VE 9 notes

- PVE 9 dropped the `VM.Monitor` privilege; reading guest IPs needs `VM.GuestAgent.Audit`. The
  installer only grants privileges your version knows, so `proxer.sh --fix-permissions <CTID>`
  fixes the role after an upgrade from 8.
- Disk import from the `import` content type (`import-from=`) needs PVE 8.4 or newer.
- VMs and build VMs use `q35`, CPU `x86-64-v2-AES`, `virtio-scsi-single`, a serial console
  (Ubuntu cloud images expect it) and the guest agent.
- Proxer works with one `default_node` (Settings), the node it was installed on. In a cluster see
  [Proxmox cluster](user-guide.md#proxmox-cluster).

## Safety nets

- **No state file.** Proxmox is read live on every plan. VMs are found by their VM ID (written
  into `vms/<name>.yaml` after creation) and must carry the `proxer` tag to be changed.
- **Destructive changes need a flag.** A VM removed from the spec shows up as `destroy`; it is
  only destroyed by an apply with the **Allow destroying** tick on the Rollout page. Changing the
  image, the disk storage or the node of an existing VM is a `replace` (destroyed and built again,
  its data is lost) and needs the **Allow replacing** tick. Job definitions can
  never destroy VMs. Disks never shrink. Remove the `proxer` tag in Proxmox to stop
  managing a VM without deleting it.
- **Drift checks** run every 15 minutes (Settings: `drift_interval_min`) and show what was
  changed outside Proxer. Adopt a value into the spec, or revert it (review and apply on the
  Rollout page).
- **Backups**: `proxer backup` writes `/var/lib/proxer/backups/proxer-<date>.tar.gz.enc` with the
  workspace (git history, module secrets, job logs) and `/etc/proxer` (API token, SSH key,
  login), encrypted with the passphrase in `/etc/proxer/backup.pass`. A systemd timer runs it
  daily and keeps 14. Let Proxer copy them to a NAS as well (page **Backups**, card *Proxer itself*,
  [user guide](user-guide.md#copies-on-the-nas)), or back up the whole container with vzdump.
  Without the passphrase file (an install from before 0.8) the archive is a plain `.tar.gz` and
  `proxer doctor` warns; `proxer backup --set-passphrase` turns encryption on.
- **Restore** into a fresh container: copy the archive to a place the `proxer` user can read, then
  `systemctl stop proxer; proxer restore <file> --force; systemctl start proxer`. It asks for the
  passphrase (or takes `--passphrase-file`). Step by step:
  [user guide, section 13](user-guide.md#restore).
- **Run logs** are saved under `workspace/.proxer/jobs/` and survive restarts. A run that was
  in progress when Proxer stopped is shown as failed; read the plan on the Rollout page (or
  `proxer plan`) before starting it again.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Installer: "too old for containers with a current Debian", or `unsupported debian version` | Proxmox VE 8.4 without its updates. Set up a package source of Proxmox on the host (without a subscription: `pve-no-subscription`), then `apt update && apt full-upgrade`, and run the installer again. |
| Image build: `cannot write the cloud-init snippet` | `/mnt/proxer-storage/snippets` is missing or not writable. Check `pct config <CTID>` for the `lxc.mount.entry` line (`mp0` in older installs) and fix the owner (step 1). |
| Image build: `download-url` 400 / "wrong content type" | Storage `proxer` lacks `import` content (`pvesm set proxer --content snippets,import,vztmpl`) or PVE is older than 8.4. |
| Image build: "did not power off" | The build VM could not reach the package mirrors (bridge/VLAN/DHCP). Open its console; it is kept for debugging. |
| No address after deploy, configure says "no address yet" | No guest agent in the template (static templates), or DHCP failed. Use an image built by Proxer or give the VM a static IP. |
| `Host key verification failed` after recreating a VM outside Proxer | Delete `workspace/.proxer/ssh/known_hosts/<name>-<vmid>` (inside the container). |
| 403 from Proxmox | The token lacks a privilege, or the VM or storage is outside the pool and paths the role is granted on. Run `proxer.sh --fix-permissions <CTID>` on the host. |
| `VM <id> exists but is not managed by Proxer` | The VM ID in the spec belongs to a VM without the `proxer` tag. Pick another ID or tag it. |
| Login locked | 5 wrong passwords lock that address for 15 min. `proxer passwd` sets a new password for `admin` and lifts the lock. |
