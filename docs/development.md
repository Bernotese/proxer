# Development

How to run Proxer from a checkout. The conventions of the code base and the rules for changes are in
[CLAUDE.md](../CLAUDE.md), the checks that run for every pull request in [ci.md](ci.md), the design of the
UI in [ui-design.md](ui-design.md).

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

Changes go through pull requests against `main`; they are merged once the checks are green. Run the local
equivalents first ([ci.md](ci.md#running-the-checks-locally)).
