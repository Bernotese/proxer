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
make dev-backend        # http://localhost:8080 (API), workspace in ./workspace

# frontend
cd frontend && npm install
make dev-frontend       # http://localhost:5173, proxies /api

make test               # backend tests
make build              # UI into backend/proxer/static, then `proxer` serves everything on :8080
```

Runs need `terraform` and `ansible-playbook` on the PATH and a Proxmox API token in
`/etc/proxer/secrets.env` (override with `PROXER_SECRETS`):

```
PROXMOX_VE_API_TOKEN=terraform@pve!proxer=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
```

Environment variables: `PROXER_WORKSPACE` (default `./workspace`), `PROXER_SECRETS`,
`PROXER_HOST` (default `0.0.0.0`), `PROXER_PORT` (default `8080`).
