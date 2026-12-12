.PHONY: dev-backend dev-frontend build test passwd

dev-backend:  ## API on :8080 with a local ./workspace
	cd backend && PROXER_WORKSPACE=../workspace PROXER_CONFIG_DIR=../dev-config PROXER_SECRETS=../secrets.env .venv/bin/uvicorn proxer.main:app --reload --port 8080

dev-frontend: ## Vite dev server on :5173, proxies /api to :8080
	cd frontend && npm run dev

passwd:       ## Set the admin password for the dev backend
	cd backend && PROXER_CONFIG_DIR=../dev-config .venv/bin/proxer passwd

build:        ## Build the UI into backend/proxer/static
	cd frontend && npm ci && npm run build

test:
	cd backend && .venv/bin/pytest -q
