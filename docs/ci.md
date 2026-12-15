# CI/CD

The pipeline is in `.gitlab-ci.yml` and needs a GitLab Runner with the **Docker executor**.
It pulls `python:3.12`, `node:22-alpine`, `koalaman/shellcheck-alpine` and `curlimages/curl`.

| Stage | Job | What it checks |
|---|---|---|
| lint | `backend:lint` | `ruff check` on the backend |
| lint | `frontend:lint` | `oxlint` and the TypeScript compiler |
| lint | `backend:lock` | `backend/requirements.lock` is what `make lock` writes for `pyproject.toml` |
| lint | `install:lint` | `shellcheck` on the installers in `install/` and the host bootstrap script |
| test | `backend:test` | `pytest` against a mocked Proxmox API and a local SSH stand-in (results in the MR's test report) |
| test | `frontend:test` | `vitest` on the UI's logic: session expiry and retry in `api.ts`, router, run and job helpers, formatting (results in the MR's test report) |
| test | `modules:lint` | Loads every built-in module and fails on any error (unknown step type, missing parameter, missing template, unknown handler) |
| build | `frontend:build` | Builds the UI into `backend/proxer/static` |
| build | `package` | Builds the Python wheel with the UI and the built-in modules inside it, and adds `requirements.lock` and `SHA256SUMS` (artifact `dist/`) |
| release | `release:upload` | On tags `vX.Y.Z`: uploads the wheel, `requirements.lock` and `SHA256SUMS` to the project's Generic Package Registry |

Pipelines run for merge requests, for pushes to branches without an open MR, and for tags.

## Workflow

- `main` stays green. Work goes on a branch, then a merge request, and is merged once the pipeline passes.
- To release, bump `__version__` in `backend/proxer/__init__.py` (and `pyproject.toml`), merge,
  then tag `vX.Y.Z` on `main`. The pipeline uploads the wheel to the package registry.
- The tag **is** the release: the installer and `proxer-update` install the newest tag `vX.Y.Z`
  (or the one named with `PROXER_VERSION`), build the UI with `npm ci` and install the Python
  dependencies from that tag's `backend/requirements.lock`. Never move a tag once it is pushed.

## Dependency lockfile

`backend/requirements.lock` pins every runtime dependency of the backend (and `setuptools`, which
builds the package) to one version, with the SHA-256 hashes of its files. It is written by
[uv](https://docs.astral.sh/uv/) from `backend/pyproject.toml` and `backend/requirements-build.in`:

```bash
pip install uv            # once, e.g. into backend/.venv (CI uses the version in UV_VERSION)
make lock                 # after changing dependencies in pyproject.toml; locked versions stay
make lock-upgrade         # move everything to the newest versions (then run the tests)
```

Commit the result with the change. `backend:lock` runs `make lock` and fails when the file would
change, and the test jobs install from the lockfile, so the tests run against what gets shipped.
If `backend:lock` fails without a change to `pyproject.toml`, upstream added files to a locked
version (new wheels): run `make lock` and commit the new hashes.

The installer uses it like this (`install_app` in `install/proxer-install.sh`):

```bash
pip install --require-hashes --only-binary :all: -r backend/requirements.lock
pip install --no-deps --no-build-isolation --no-index backend/
```

The UI is pinned by `frontend/package-lock.json` (`npm ci`); update it with `npm install` in
`frontend/`.

## Release files

`release:upload` publishes three files per version under
`<gitlab>/api/v4/projects/<id>/packages/generic/proxer/<version>/`: the wheel (UI and modules
inside), the `requirements.lock` it was built with, and `SHA256SUMS` over both. The installer
does not download them (it builds from the git tag); to install the wheel by hand, check it first:

```bash
sha256sum -c SHA256SUMS
pip install --require-hashes --only-binary :all: -r requirements.lock
pip install --no-deps proxer-<version>-py3-none-any.whl
```

## Running the checks locally

```bash
cd backend && ruff check . && pytest -q
make -C .. lock && git diff --exit-code requirements.lock     # the lockfile is up to date
python -c "from proxer.engine.modules import load_modules; print({k: v.errors for k, v in load_modules().items()})"
cd ../frontend && npm run lint && npx tsc -b && npm test && npm run build
shellcheck install/*.sh backend/proxer/engine/bootstrap.sh
```
