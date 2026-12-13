# First deploy

A checklist from an empty Proxmox host to a configured VM. Every step can be re-run.

## 1. Install Proxer on the Proxmox host

The repository is private, so the `curl | bash` one-liner from the README does not work
without credentials. Use one of these, as root on the Proxmox host:

```bash
# a) From a checkout (simplest). Use a GitLab personal or deploy token with read_repository.
git clone https://oauth2:<TOKEN>@github.com/Bernotese/proxer.git /root/proxer
bash /root/proxer/install/proxer.sh --source /root/proxer

# b) Let the container clone it itself, so `proxer-update` keeps working.
#    The token is then stored in the container's git remote (/opt/proxer/src, root only).
git clone https://oauth2:<TOKEN>@github.com/Bernotese/proxer.git /root/proxer
PROXER_REPO=https://oauth2:<TOKEN>@github.com/Bernotese/proxer.git \
  bash /root/proxer/install/proxer.sh
```

With (a), `proxer-update` cannot fetch anything (there is no git remote in the container), and
re-running `proxer.sh` would create a second container. To update, copy the
new source in and re-run the in-container installer:

```bash
cd /root/proxer && git pull
tar -czf /tmp/proxer-src.tar.gz --exclude=.git --exclude=node_modules .
pct push <CTID> /tmp/proxer-src.tar.gz /root/proxer-src.tar.gz
pct push <CTID> install/proxer-install.sh /root/proxer-install.sh
pct exec <CTID> -- env PROXER_SOURCE_TARBALL=/root/proxer-src.tar.gz bash /root/proxer-install.sh
```

Option (b) is easier to keep up to date: `pct exec <CTID> -- proxer-update`.

The installer asks for defaults or advanced settings, creates the LXC, the `proxer@pve`
API token, installs everything, offers to build the cloud-init templates (step 2), and ends
with a `proxer doctor` report and the admin password.

## 2. Cloud-init templates

New VMs are full clones of a template. Proxer's default settings expect:

| Key | VM ID | Image |
|---|---|---|
| `debian-12` | 9000 | Debian 12 genericcloud |
| `ubuntu-24.04` | 9001 | Ubuntu 24.04 server cloudimg |

If you skipped it in the installer, run on the host:

```bash
bash /root/proxer/install/proxer-template.sh            # both
bash /root/proxer/install/proxer-template.sh debian-13 --id 9002
```

It verifies the image checksum, installs `qemu-guest-agent` into the image with
`virt-customize` (installs `libguestfs-tools` once), and creates the template. The guest
agent matters: for DHCP machines Terraform learns the IP address from it, and Ansible needs
that address. Without it, `apply` waits for the agent and times out.

Using your own templates is fine: change the VM IDs under Settings > Templates. They need
cloud-init, a cloud-init drive and the guest agent.

## 3. Check readiness

Open the web UI (`http://<container-ip>:8080`), log in, and look at **Settings > Ready to
deploy?**. The same checks run on the CLI with `pct exec <CTID> -- proxer doctor`:

- Terraform and Ansible installed, Ansible SSH key present, admin password set
- API token present, Proxmox API reachable
- default node, storage (holds disk images) and bridge exist
- each template VM ID exists and is a template

## 4. First VM

1. Machines > New machine. Keep `debian-12`, DHCP, and the `base` app.
2. Save. The spec lands in `vms/<name>.yaml` and the generated Terraform/Ansible in the
   workspace; both are committed (History page).
3. **Plan** shows what Terraform would do. **Deploy** runs `terraform apply`, reads the guest
   addresses (`terraform output`), writes them into the Ansible inventory, and runs the
   playbook. The playbook first waits for SSH and for cloud-init to finish.

Proxer's own SSH key (`/etc/proxer/ssh/id_ed25519.pub`, shown in Settings) is always added to
every VM, next to your keys, so Ansible can log in even when a machine has its own keys.

## Safety nets

- **Terraform state**: `workspace/terraform/terraform.tfstate` (not in git). A copy goes to
  `workspace/.proxer/state-backups/` before every apply and destroy; the newest 30 are kept.
- **Backups**: `proxer backup` writes `/var/lib/proxer/backups/proxer-<date>.tar.gz` with the
  workspace (git history, state, app secrets, job logs) and `/etc/proxer` (API token, SSH key,
  login). A systemd timer runs it daily and keeps 14. Copy them off the host, or back up the
  whole container with Proxmox's vzdump.
- **Restore** into a fresh container: `systemctl stop proxer; proxer restore <file> --force;
  systemctl start proxer`.
- **Job logs** are saved under `workspace/.proxer/jobs/` and survive restarts. A job that was
  running when Proxer stopped is shown as failed; check the state with Plan before re-running.
- **Removing a VM** from the spec destroys it on Proxmox at the next Deploy/Apply. Terraform's
  plan in the log shows `destroy` lines first; run Plan if unsure.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `apply` hangs, then times out waiting for the agent | Template without `qemu-guest-agent`. Rebuild with `proxer-template.sh --replace`. |
| 403 from Proxmox | Token lacks a privilege. Re-run the installer's role step or check the `Proxer` role. |
| Ansible: `UNREACHABLE` | No address yet (DHCP + no agent), wrong VLAN/bridge, or the VM has no route to the container. |
| `ansible-galaxy` fails | Galaxy unreachable. Not fatal: the installer pre-installs the collections. |
| Login locked | 5 wrong passwords lock that address for 15 min. `proxer passwd` resets the password. |
