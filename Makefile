.PHONY: dev-backend dev-frontend build test passwd lock lock-upgrade hub-snapshot

dev-backend:  ## API on :8080 with a local ./workspace
	cd backend && PROXER_WORKSPACE=../workspace PROXER_CONFIG_DIR=../dev-config PROXER_SECRETS=../secrets.env .venv/bin/uvicorn proxer.main:app --reload --port 8080

dev-frontend: ## Vite dev server on :5173, proxies /api to :8080
	cd frontend && npm run dev

passwd:       ## Set the admin password for the dev backend
	cd backend && PROXER_CONFIG_DIR=../dev-config .venv/bin/proxer passwd

build:        ## Build the UI into backend/proxer/static
	cd frontend && npm ci && npm run build

test:
	cd backend && .venv/bin/pytest -q -n auto

# backend/requirements.lock: every runtime dependency (and setuptools, which builds the package)
# with its exact version and hashes. The installer installs exactly these.
UV ?= $(shell command -v uv || echo backend/.venv/bin/uv)
LOCK = cd backend && $(abspath $(UV)) pip compile -q --universal --python-version 3.11 --generate-hashes \
	--custom-compile-command "make lock" pyproject.toml requirements-build.in -o requirements.lock

lock:         ## Bring the lockfile in line with pyproject.toml (versions already locked stay)
	$(LOCK)

lock-upgrade: ## Move every locked dependency to its newest version
	$(LOCK) --upgrade

# backend/proxer/hub_snapshot/: the copy of the official hub every build carries (docs/hub.md, section 6).
# Downloads the published index and the latest archive of every module and verifies every checksum.
hub-snapshot: ## Refresh the bundled hub snapshot from the official hub (needs network)
	cd backend && .venv/bin/python -m proxer.hub
