# CI/CD

The checks are a GitHub Actions workflow, `.github/workflows/ci.yml`, on GitHub's hosted runners
(`ubuntu-latest`) with Python 3.12 and Node 22.

| Stage | Job | What it checks |
|---|---|---|
| lint | `backend:lint` | `ruff check` on the backend |
| lint | `frontend:lint` | `oxlint` and the TypeScript compiler |
| lint | `backend:lock` | `backend/requirements.lock` is what `make lock` writes for `pyproject.toml` |
| lint | `install:lint` | `shellcheck` on the installers in `install/` and the host bootstrap script; then `.github/scripts/host-test.sh`: the storage mount and the update snapshot of `install/proxer.sh` against stand-ins for `pct` and `pvesh` |
| test | `backend:test` | `pytest` against a mocked Proxmox API and a local SSH stand-in (JUnit report as artifact `backend-test-report`) |
| test | `frontend:test` | `vitest` on the UI's logic: session expiry and retry in `api.ts`, router, run and job helpers, formatting (JUnit report as artifact `frontend-test-report`) |
| test | `install:test` | A complete fresh install from the checkout in a Debian 13 container with systemd (`.github/scripts/install-test.sh`): HTTPS on port 443, the redirect on port 80, the service runs as its own user and answers |
| test | `modules:lint` | Loads every module of the test fixtures (`backend/tests/hub012/`) and fails on any error (unknown step type, missing parameter, missing template, unknown handler) |
| build | `package` | Builds the UI into `backend/proxer/static` (step `frontend:build`), then the Python wheel with the UI inside it, and adds `requirements.lock` and `SHA256SUMS` (artifact `dist`) |
| release | `release:upload` | On tags `vX.Y.Z`: creates the GitHub release of the tag with the wheel, `requirements.lock` and `SHA256SUMS` |

The workflow runs for pull requests, for pushes to `main`, and for tags `vX.Y.Z`.

## Workflow

- `main` stays green. Work goes on a branch, then a pull request, and is merged once the checks pass.
- To release, bump `__version__` in `backend/proxer/__init__.py` (and `pyproject.toml`), merge,
  then tag `vX.Y.Z` on `main`. The workflow publishes the wheel as a GitHub release.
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

`release:upload` publishes three files per version as assets of the GitHub release
`vX.Y.Z` (`https://github.com/Bernotese/proxer/releases`): the wheel (UI and modules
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
shellcheck install/*.sh backend/proxer/engine/bootstrap.sh && .github/scripts/host-test.sh
```
