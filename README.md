# Proxer

Click together VMs on Proxmox, get clean Terraform + Ansible.

Proxer runs in one LXC container on your Proxmox host. The web UI writes a declarative
spec (`vms/*.yaml`), renders it into a Terraform + Ansible repository, commits every
change to git, and runs `terraform apply` / `ansible-playbook` for you.

**Deploying for the first time? Follow [docs/first-deploy.md](docs/first-deploy.md).**
See [docs/architecture.md](docs/architecture.md) for the design and [docs/ci.md](docs/ci.md) for CI and the branch workflow.

## Install on Proxmox

Run this on the Proxmox VE host (8 or 9) as root:

```bash
bash -c "$(curl -fsSL https://github.com/Bernotese/proxer/-/raw/main/install/proxer.sh)"
```

It asks for default or advanced settings (ID, hostname, CPU/RAM/disk, storage, bridge,
VLAN, static IP, port), then:

1. creates an unprivileged Debian LXC (`nesting=1`, starts on boot, tag `proxer`),
2. creates the Proxmox user `proxer@pve`, a role `Proxer` with the privileges Terraform
   needs, and an API token, and stores the token in `/etc/proxer/secrets.env` in the container,
3. installs Terraform (official release, checksum-verified), Ansible (`ansible-core` in a
   venv), builds the UI and installs Proxer as `proxer.service`,
4. generates an SSH key for Ansible (`/etc/proxer/ssh/id_ed25519`) and seeds the settings
   (Proxmox endpoint, node, storage, bridge, that SSH key),
5. sets a random admin password, installs a daily backup timer, downloads the Terraform provider,
6. offers to build the cloud-init templates 9000/9001 (`install/proxer-template.sh`), and prints
   the URL, the password and a `proxer doctor` readiness report.

Unattended: `bash proxer.sh -y` with `PROXER_*` variables (see `proxer.sh --help`), e.g.
`PROXER_CTID=150 PROXER_IP=192.168.1.20/24 PROXER_GW=192.168.1.1`. From a local checkout
(also works when the repository is private): `bash install/proxer.sh --source .`. See
[docs/first-deploy.md](docs/first-deploy.md) for installing from the private repository.

Inside the container: `proxer-update` updates to the latest `main` (workspace and secrets
stay), `proxer passwd` changes the admin password, logs are in `journalctl -u proxer`.

| Path | What |
|---|---|
| `/opt/proxer/{src,venv,ansible}` | source, Proxer venv, Ansible venv |
| `/etc/proxer/` | `proxer.env`, `secrets.env` (API token), `ssh/`, `admin.hash` |
| `/var/lib/proxer/workspace` | the git repo with the specs and generated Terraform + Ansible |

## Status

Web UI: machines list with live status from Proxmox, VM builder (hardware, network,
cloud-init access, apps), live IaC preview, IaC browser, git history, settings with
readiness checks, admin login, and plan/deploy/configure/destroy runs with live logs that
survive restarts. Installer `install/proxer.sh`, template builder `install/proxer-template.sh`,
daily backups. Not yet tested against a real Proxmox; see the open points in
[docs/architecture.md](docs/architecture.md).

## Development

```bash
# backend
cd backend && python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
make passwd             # set the admin password for the dev backend (stored in ./dev-config)
make dev-backend        # http://localhost:8080 (API), workspace in ./workspace

# frontend
cd frontend && npm install
make dev-frontend       # http://localhost:5173, proxies /api

make test               # backend tests
make build              # UI into backend/proxer/static, then `proxer serve` serves everything on :8080
```

Runs need `terraform` and `ansible-playbook` on the PATH and a Proxmox API token in
`/etc/proxer/secrets.env` (override with `PROXER_SECRETS`):

```
PROXMOX_VE_API_TOKEN=terraform@pve!proxer=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
```

## Login

The UI and API are behind a single admin password. Set it inside the container with
`proxer passwd` (or `echo "$PW" | proxer passwd --stdin` from a script); change it later under
Settings. The scrypt hash is stored in `/etc/proxer/admin.hash` and sessions are signed with
`/etc/proxer/session.key` (both mode 600). Changing the password logs out every session.
After 5 wrong passwords from one address, login is locked for that address for 15 minutes.

If a reverse proxy with its own login (Authelia, Authentik, …) sits in front of Proxer, you can
turn the built-in login off with `PROXER_AUTH=off`. Never do that on a port others can reach.

## Configuration

Environment variables: `PROXER_WORKSPACE` (default `./workspace`), `PROXER_CONFIG_DIR`
(default `/etc/proxer`), `PROXER_SECRETS` (default `$PROXER_CONFIG_DIR/secrets.env`),
`PROXER_AUTH` (`on`/`off`), `PROXER_HOST` (default `0.0.0.0`), `PROXER_PORT` (default `8080`).

CLI: `proxer serve` (default), `proxer passwd [--stdin]`, `proxer doctor` (readiness checks),
`proxer backup [--dest DIR] [--keep N]`, `proxer restore FILE [--force]`, `proxer version`.
