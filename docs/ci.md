# CI/CD

The checks are a GitHub Actions workflow, `.github/workflows/ci.yml`, on GitHub's hosted runners
(`ubuntu-latest`) with Python 3.12 and Node 26.

| Stage | Job | What it checks |
|---|---|---|
| lint | `backend:lint` | `ruff check` on the backend |
| lint | `frontend:lint` | `oxlint` and the TypeScript compiler |
| lint | `backend:lock` | `backend/requirements.lock` is what `make lock` writes for `pyproject.toml` |
| lint | `install:lint` | `shellcheck` on the installers in `install/`, the engine's shell scripts (`backend/proxer/engine/*.sh`) and `.github/scripts/*.sh`; then `.github/scripts/host-test.sh`: the storage mount and the update snapshot of `install/proxer.sh` against stand-ins for `pct` and `pvesh`; and `.github/scripts/release-test.sh`: the release manifest, its signature and their check in both installers, with a key made for the run (a matching release, changed and added files, a changed manifest, another key, another namespace, a missing signature) |
| audit | `deps:python` | `pip-audit` on `backend/requirements.lock`: known vulnerabilities in the locked Python dependencies |
| audit | `deps:npm` | `npm audit` on `frontend/package-lock.json`: known high or critical vulnerabilities in the locked npm dependencies |
| test | `backend:test` | `pytest` against a mocked Proxmox API and a local SSH stand-in, one worker per CPU (JUnit report as artifact `backend-test-report`) |
| test | `frontend:test` | `vitest` on the UI's logic (session expiry and retry in `api.ts`, router, run and job helpers, formatting) and on its pages and components (JUnit report as artifact `frontend-test-report`) |
| test | `install:test` | A complete fresh install from the checkout in a Debian 13 container with systemd (`.github/scripts/install-test.sh`): HTTPS on port 443, the redirect on port 80, the service runs as its own user and answers |
| test | `update:test` | The update from the web UI in such a container (`.github/scripts/update-test.sh`), with signed test releases on a stand-in for github.com: refused requests, a power loss in the middle, an update that works, one that fails and is rolled back |
| test | `modules:lint` | Loads every module of the test fixtures (`backend/tests/hub012/`) and fails on any error (unknown step type, missing parameter, missing template, unknown handler) |
| build | `package` | Builds the UI into `backend/proxer/static` (step `frontend:build`), then the Python wheel with the UI and the hub snapshot inside it, and adds the other release files and the manifest `SHA256SUMS` with `.github/scripts/release-manifest.sh` (artifact `dist`) |
| release | `release:upload` | On a branch `release/X.Y.Z`: checks the files against the manifest, signs the manifest with the release key (`SHA256SUMS.sig`), checks the signature against `install/release-signers`, creates the tag `vX.Y.Z` signed with the same key (`.github/scripts/release-tag.sh`), publishes the GitHub release with all of it and removes the branch. Without the key it fails: there is no unsigned release |

The workflow runs for pull requests, for pushes to `main`, for branches `release/X.Y.Z`, and once a week on
`main` (for the dependency audits).

## Workflow

- `main` stays green. Work goes on a branch, then a pull request, and is merged once the checks pass.
- To release, bump `__version__` in `backend/proxer/__init__.py` (and `pyproject.toml`), merge,
  then push that commit of `main` as the branch `release/X.Y.Z`:
  `git push origin origin/main:refs/heads/release/X.Y.Z`. The workflow runs every check once more, creates the signed
  tag, publishes the GitHub release and removes the branch.
- **Never push a tag `vX.Y.Z` by hand.** It would be unsigned and without release files, and installs that look for the
  newest tag would find it and refuse it. When the release job stops halfway, run the job again: a signed tag of the same
  commit is kept, any other tag is refused.
- The tag **is** the release: the installer and `proxer-update` install the newest tag `vX.Y.Z`
  (or the one named with `PROXER_VERSION`), build the UI with `npm ci` and install the Python
  dependencies from that tag's `backend/requirements.lock`. Never move a tag once it is pushed.

## Breaking changes in the release notes

The page **Proxer update** reads the notes of a release and has the admin confirm its breaking changes. So a change that
makes somebody do something after the update, or takes something away, must be named there:

- Give its pull request the label **`breaking-change`**, and write the title so that it says what changes for the user.
  `.github/release.yml` puts it into the section "Breaking changes" of the notes GitHub writes.
- Notes written by hand need a section `## Breaking changes` with one list item per change. Without breaking changes leave
  it out, or write "None".
- Notes that cannot be read count as "not known", and the admin has to confirm that.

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

## Dependency audits

`deps:python` and `deps:npm` look the locked dependencies up in the public advisory databases
(`.github/scripts/deps-audit.sh python|npm`). They only read the lock files. Nothing else waits
for them, and they are not a condition of `release:upload`: an advisory published overnight
shows as one red job, with the package, the advisory and the fixed version in its log, while
lint, tests and build keep their own result.

| Exit code | Meaning | What to do |
|---|---|---|
| 0 | Nothing known (npm: nothing `high` or `critical`; lower ones are listed as a notice) | |
| 1 | Vulnerable dependencies, listed in the log | Python: raise the package in `backend/pyproject.toml`, `make lock`. npm: `npm audit fix` in `frontend/`. Commit the lock file |
| 2 | The scanner did not finish: no answer from PyPI or the npm registry, a broken lock file, a package it could not look up | Run the job again |

A failed scanner is never read as "no findings". When an advisory service stays down, the last
finished run of the job (the weekly one on `main` at the latest) is the state that is known; a
pull request may be merged with a red `deps:*` job when its log shows exit code 2 and the
change does not touch a lock file. Before a release, both jobs must have finished with 0 on the
commit that gets the tag. A finding without a fixed version stays red until there is one; say so
in the pull request that is merged anyway.

## Release files

`release:upload` publishes these files per version as assets of the GitHub release `vX.Y.Z`
(`https://github.com/Bernotese/proxer/releases`):

| File | What it is |
|---|---|
| `SHA256SUMS` | The manifest: the SHA-256 of every other file here |
| `SHA256SUMS.sig` | The signature of the manifest by the release key (`ssh-keygen -Y sign`, namespace `proxer-release`) |
| `proxer-X.Y.Z-source.sha256` | The SHA-256 of every file of the tag, which is what the installer fetches and builds from |
| `proxer.sh`, `proxer-install.sh` | The two installers as they are in the tag |
| `proxer-X.Y.Z-py3-none-any.whl` | The wheel, with UI and hub snapshot inside |
| `requirements.lock` | The dependency versions it was built with |

`.github/scripts/release-manifest.sh` writes them from the commit (not from the working tree).
The version is part of the names of the wheel and of the source list, so the manifest of one
release does not pass for another.

The installers check what they download against the manifest, and the manifest against its
signature (from the release after 0.12.0 on; `PROXER_VERIFY` in the
[reference](reference.md#verified-installation)):

- `install/proxer.sh` on the host takes the in-container installer from the release tag (for
  `latest`: from the newest tag) and compares it with its line in `SHA256SUMS` before it is
  pushed into the container.
- `install/proxer-install.sh` in the container fetches the tag, then compares every file of it
  with `proxer-X.Y.Z-source.sha256` (and that list with `SHA256SUMS`), and refuses a tag that
  holds a file the list does not name. This happens before the installed source is replaced and
  before the installer of the new release takes over; a release that fails changes nothing.
- Both first check `SHA256SUMS.sig` with `ssh-keygen -Y verify` in the one function
  `verify_manifest_signature`. The keys that count are the ones the installer itself carries,
  never anything from the download. A signature that is wrong, by another key or for another
  namespace is a refusal in every mode but `PROXER_VERIFY=no`; so is a missing signature from the
  first signed version on, so that leaving the signature away does not pass for an old release.

The git tag is signed too, from 0.28.0 on, with the same key in git's own namespace (`git`). It is for people who work
with a clone ([how to check it](reference.md#verified-installation)). The installers do not ask for it: the signed manifest
names the version and every file of the tag, which says more than the tag's signature.

## Signing key

`install/release-signers` lists the public keys that sign releases, in the `allowed_signers`
format of OpenSSH, and names the first signed version (`# signed-since: X.Y.Z`). Both installers
carry a copy of the file between two marker lines; `.github/scripts/release-signers.sh sync`
writes the copies, and `install:lint` fails when one differs. The private key exists in one place
that CI reads, the Actions secret `RELEASE_SIGNING_KEY`, and `.github/scripts/release-sign.sh`
writes it to a file only for the one `ssh-keygen` call.

Setting up the first key (done once for this repository; a fork does the same, and until then its tags fail in
`release:upload` while normal CI is green):

```bash
ssh-keygen -t ed25519 -N '' -C proxer-release -f proxer-release-key   # on a machine you trust
ssh-keygen -lf proxer-release-key.pub                                 # the fingerprint to publish
```

1. Store the content of `proxer-release-key` as the repository's Actions secret
   `RELEASE_SIGNING_KEY` (Settings, Secrets and variables, Actions), keep a copy offline, and
   delete the file. It has no passphrase, because CI cannot type one.
2. In `install/release-signers` add the line
   `release@proxer namespaces="proxer-release,git" ssh-ed25519 AAAA...` (the first two fields of
   `proxer-release-key.pub`) and set `# signed-since:` to the version of the next release.
3. Run `.github/scripts/release-signers.sh sync`, put the same line and the fingerprint into
   [the reference](reference.md#verified-installation) and the README, and merge that before the tag.

Changing the key (planned):

1. Create the new key, add its line **below** the old one in `install/release-signers`, `sync`,
   and release once with the old key still in the secret. Installs now learn the new key from a
   release the old key vouches for.
2. Replace the secret with the new private key. Releases are signed with it from now on, and
   both keys are accepted.
3. Remove the old line a few releases later, and update the published fingerprint. An install that skipped
   every release from step 1 to here only knows the old key and refuses the update: it updates to
   a release from in between first (`PROXER_VERSION=X.Y.Z proxer-update`), or the host installer
   of the current release is checked by hand (reference) and run again.

A key that leaked or may have:

1. Delete the secret, and create a new key as above. Do not sign anything with the old one again.
2. Remove the old line from `install/release-signers` at once (not "a few releases later"), add
   the new one, `sync`, and release, signed with the new key. Every release the old key could
   have signed after the leak is not to be trusted: compare the files of the affected GitHub
   releases with their tags, delete what does not fit, and say in the release notes which
   versions and which fingerprint are affected.
3. Existing installs only know the old key and refuse the new release. That is the wanted
   result: the way on is the manual check of the host installer against the **new** fingerprint
   from the README (reference), then running it again, which brings the new keys into the container.

To install the wheel by hand, check it first:

```bash
sha256sum -c SHA256SUMS
pip install --require-hashes --only-binary :all: -r requirements.lock
pip install --no-deps proxer-<version>-py3-none-any.whl
```

## Running the checks locally

```bash
cd backend && ruff check . && pytest -q -n auto
make -C .. lock && git diff --exit-code requirements.lock     # the lockfile is up to date
python -c "from pathlib import Path; from proxer.engine.modules import load_modules; print({k: v.errors for k, v in load_modules(Path('tests/hub012/modules')).items() if v.errors})"
cd ../frontend && npm run lint && npx tsc -b && npm test && npm run build
shellcheck install/*.sh backend/proxer/engine/*.sh .github/scripts/*.sh && .github/scripts/host-test.sh && .github/scripts/release-test.sh
pip install pip-audit && .github/scripts/deps-audit.sh python && .github/scripts/deps-audit.sh npm
```
