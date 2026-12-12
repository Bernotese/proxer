.PHONY: dev-backend dev-frontend build test

dev-backend:  ## API on :8080 with a local ./workspace
	cd backend && PROXER_WORKSPACE=../workspace PROXER_SECRETS=../secrets.env .venv/bin/uvicorn proxer.main:app --reload --port 8080

dev-frontend: ## Vite dev server on :5173, proxies /api to :8080
	cd frontend && npm run dev

build:        ## Build the UI into backend/proxer/static
	cd frontend && npm ci && npm run build

test:
	cd backend && .venv/bin/pytest -q
