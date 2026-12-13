# CI/CD

The pipeline is in `.gitlab-ci.yml` and needs a GitLab Runner with the **Docker executor**.
It pulls `python:3.12`, `node:22-alpine`, `koalaman/shellcheck-alpine` and `curlimages/curl`.

| Stage | Job | What it checks |
|---|---|---|
| lint | `backend:lint` | `ruff check` on the backend |
| lint | `frontend:lint` | `oxlint` and the TypeScript compiler |
| lint | `install:lint` | `shellcheck` on the installers in `install/` |
| test | `backend:test` | `pytest` against a mocked Proxmox API and a local SSH stand-in (results in the MR's test report) |
| test | `modules:lint` | Loads every built-in module and fails on any error (unknown step type, missing parameter, missing template, unknown handler) |
| build | `frontend:build` | Builds the UI into `backend/proxer/static` |
| build | `package` | Builds the Python wheel with the UI and the built-in modules inside it (artifact `dist/`) |
| release | `release:upload` | On tags `vX.Y.Z`: uploads the wheel to the project's Generic Package Registry |

Pipelines run for merge requests, for pushes to branches without an open MR, and for tags.

## Workflow

- `main` stays green. Work goes on a branch, then a merge request, and is merged once the pipeline passes.
- To release, bump `__version__` in `backend/proxer/__init__.py` (and `pyproject.toml`), merge,
  then tag `vX.Y.Z` on `main`. The pipeline uploads the wheel to the package registry. The
  installer still builds from git; install a release with `PROXER_REF=vX.Y.Z`.

## Running the checks locally

```bash
cd backend && ruff check . && pytest -q
python -c "from proxer.engine.modules import load_modules; print({k: v.errors for k, v in load_modules().items()})"
cd ../frontend && npm run lint && npx tsc -b && npm run build
shellcheck install/*.sh
```
