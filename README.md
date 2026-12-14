# Proxer

The brain of your Proxmox homelab: VMs, OS images and the software on them, from one web UI,
one API and one git repository.

Proxer runs in one LXC container on your Proxmox host. You click a VM together (or write
`vms/web01.yaml`, or call the API), Proxer shows a plan of what will change on Proxmox, then
applies it through the Proxmox API and configures the guest over SSH with small, readable
modules. Every change is a git commit. Drift checks show what was changed by hand.

- **Native engine.** No Terraform, no Ansible, no state file: Proxmox is read live, the spec in
  git is the desired state. Proxmox VE 8.4+ and 9, Ubuntu and Debian guests.
- **Images.** Ubuntu 24.04/22.04 and Debian 13/12 cloud images become versioned templates with
  the guest agent baked in, rebuilt on a schedule if you like.
- **Modules.** `base`, `docker`, `compose-app`, `container`, `nginx`, `apache`, `postgresql`, `mariadb`,
  `node-exporter`, and your own in a few lines of YAML ([docs/modules.md](docs/modules.md)).
- **Drift, schedules, live status, API tokens.** Everything in the UI is also in the API.

**Deploying for the first time? Follow [docs/first-deploy.md](docs/first-deploy.md).**
Day-to-day use (settings, images, machines, modules, drift, API, backups, updates):
[docs/user-guide.md](docs/user-guide.md).
Design: [docs/architecture.md](docs/architecture.md), plan and roadmap:
[docs/engine-plan.md](docs/engine-plan.md), CI: [docs/ci.md](docs/ci.md).

## Install on Proxmox

Run this on the Proxmox VE host (8.4+ or 9) as root:

```bash
bash -c "$(curl -fsSL https://github.com/Bernotese/proxer/-/raw/main/install/proxer.sh)"
```

It asks for default or advanced settings (ID, hostname, CPU/RAM/disk, storage, bridge,
VLAN, static IP, port), then:

1. creates the directory storage `proxer` (`/var/lib/proxer-storage`, content `snippets` and
   `import`) for cloud-init snippets and image downloads,
2. creates an unprivileged Debian LXC (`nesting=1`, starts on boot, tag `proxer`) with that
   storage bind-mounted at `/mnt/proxer-storage`,
3. creates the Proxmox user `proxer@pve`, a role `Proxer` with only the privileges the engine
   needs, the pool `proxer` (every VM and template Proxer creates goes there) and a privilege
   separated API token. The role is granted on that pool, the VM storages, the node and the
   bridges, not on `/`. The token is stored in `/etc/proxer/secrets.env` together with the
   endpoint it is bound to, and the cluster CA goes to `/etc/proxer/pve-ca.pem`,
4. builds the UI and installs Proxer as `proxer.service`, generates Proxer's SSH key
   (`/etc/proxer/ssh/id_ed25519`) and seeds the settings (endpoint, node, storage, bridge),
5. creates a self-signed certificate (the UI is served over HTTPS on port 8443; port 8080 only
   redirects), sets a random admin password, installs a daily backup timer, and prints the URL,
   the password (once) and a `proxer doctor` readiness report.

An install from before 0.3 is brought to the same least-privilege setup with
`bash proxer.sh --fix-permissions <CTID>` on the host.

Then build the `ubuntu-24.04` image under **Images** and create your first VM.

Unattended: `bash proxer.sh -y` with `PROXER_*` variables (see `proxer.sh --help`), e.g.
`PROXER_CTID=150 PROXER_IP=192.168.1.20/24 PROXER_GW=192.168.1.1`. From a local checkout
(also works when the repository is private): `bash install/proxer.sh --source .`.

Inside the container: `proxer-update` updates to the latest `main` (workspace and secrets
stay), `proxer passwd` changes the admin password, logs are in `journalctl -u proxer`.

| Path | What |
|---|---|
| `/opt/proxer/{src,venv}` | source and Proxer venv |
| `/etc/proxer/` | `proxer.env`, `secrets.env` (Proxmox token), `ssh/`, `admin.hash`, `api-tokens.json`, `vault.key` (key of the secret store) |
| `/var/lib/proxer/workspace` | the git repo: `vms/`, `images/`, `modules/`, `schedules.yaml`, `proxer.yaml` |
| `/mnt/proxer-storage` | the host's `proxer` storage (snippets, image imports) |

## API

Everything the UI does goes through the REST API (OpenAPI at `/api/docs`). For scripts and AI
agents, create a token (Settings > API tokens, or `proxer token create NAME` in the container):

```bash
export PROXER=https://192.168.1.20:8443 TOKEN=pxr_…   # add --cacert or -k for the self-signed certificate
curl -s -H "Authorization: Bearer $TOKEN" $PROXER/api/plan
curl -s -H "Authorization: Bearer $TOKEN" -X PUT $PROXER/api/vms/web01 \
  -H 'Content-Type: application/json' \
  -d '{"name": "web01", "image": "ubuntu-24.04", "cores": 2, "memory_mb": 2048,
       "modules": [{"id": "base"}, {"id": "docker"}]}'
curl -s -H "Authorization: Bearer $TOKEN" -X POST $PROXER/api/jobs \
  -H 'Content-Type: application/json' -d '{"action": "deploy", "target": "web01"}'
```

JSON Schemas for every file type: `/api/schema/{vm,image,module,settings,schedules}`. The
workspace's `AGENTS.md` explains the layout and rules for AI agents.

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

Runs need `ssh` on the PATH and a Proxmox API token in `/etc/proxer/secrets.env` (override
with `PROXER_SECRETS`):

```
PROXMOX_VE_API_TOKEN=proxer@pve!proxer=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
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
`PROXER_SSH_KEY`, `PROXER_TOKENS_FILE`, `PROXER_AUTH` (`on`/`off`), `PROXER_HOST` (default
`0.0.0.0`), `PROXER_PORT` (default `8080`), `PROXER_TLS_CERT` and `PROXER_TLS_KEY` (serve HTTPS),
`PROXER_HTTP_REDIRECT_PORT` (plain HTTP that only redirects to HTTPS), `PROXER_LOG_LEVEL`
(`debug`, `info` (default), `warning`, `error`; the Log level setting in the UI wins),
`PROXER_LOG_FORMAT` (`text` or `json`), `PROXER_LOG_FILE` (also log to this file, rotated).

CLI: `proxer serve` (default), `proxer passwd [--stdin]`, `proxer doctor` (readiness checks),
`proxer token create|list|revoke`, `proxer trust`, `proxer set KEY VALUE`, `proxer backup [--dest DIR] [--keep N]`,
`proxer restore FILE [--force]`, `proxer version`.
