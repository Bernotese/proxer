# Proxer

Click together VMs on Proxmox, get clean Terraform + Ansible.

Proxer runs in one LXC container on your Proxmox host. The web UI writes a declarative
spec (`vms/*.yaml`), renders it into a Terraform + Ansible repository, commits every
change to git, and runs `terraform apply` / `ansible-playbook` for you.

See [docs/architecture.md](docs/architecture.md) for the design and [docs/ci.md](docs/ci.md) for CI and the branch workflow.

## Status

MVP of the web UI: machines list, VM builder (hardware, network, cloud-init access, apps),
live IaC preview, IaC browser, git history, settings, and plan/deploy/configure runs with
live logs. The LXC installer script is the next milestone.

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

CLI: `proxer serve` (default), `proxer passwd [--stdin]`, `proxer version`.
