# Development

How to run Proxer from a checkout. The conventions of the code base and the rules for changes are in
[CLAUDE.md](../CLAUDE.md), the checks that run for every pull request in [ci.md](ci.md), the design of the
UI in [ui-design.md](ui-design.md).

```bash
# backend
(cd backend && python3 -m venv .venv && .venv/bin/pip install -e '.[dev]')
make passwd             # set the admin password for the dev backend (stored in ./dev-config)
make dev-backend        # http://localhost:8080 (API), workspace in ./workspace

# frontend
(cd frontend && npm install)
make dev-frontend       # http://localhost:5173, proxies /api

make test               # backend tests
make build              # UI into backend/proxer/static, then `proxer serve` serves everything on :8080
```

Runs need `ssh` on the PATH and a Proxmox API token in `secrets.env`: with `make dev-backend` that is
`./secrets.env` in the repository root (the file is set by `PROXER_SECRETS`; without it, `secrets.env` in `PROXER_CONFIG_DIR`, which defaults to `/etc/proxer`; the file in the repository root is git-ignored):

```
PROXMOX_VE_API_TOKEN=proxer@pve!proxer=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
```

Changes go through pull requests against `main`; they are merged once the checks are green. Run the local
equivalents first ([ci.md](ci.md#running-the-checks-locally)).

## Tests and their modules

Proxer ships no modules and no images: a new workspace is empty, and everything comes from the hub
([hub.md](hub.md)). Tests run without network, so the modules, images and base set Proxer carried up
to 0.12 live on as fixtures in `backend/tests/hub012/` (`modules/<id>/`, `images/<id>.yaml`,
`sets/<id>.yaml`). `backend/tests/hub012.py` installs from there:

```python
import hub012

hub012.install_modules(workspace, "docker", "nginx")   # into <workspace>/modules/
hub012.hub_modules()                                   # every module, loaded where it lies
hub012.seed(store)                                     # all modules and images, set `base` as baseline
```

`conftest.py` seeds every workspace a test creates, so a test of the engine or the API finds the
modules it names. A test of the empty workspace itself carries `@pytest.mark.empty_workspace`.
The modules people install live in the hub repository and are tested there. The tests of the hub
client use their own small hub (`backend/tests/hub/`, published by `fakehub.py`).
