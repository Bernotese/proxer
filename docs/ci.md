# CI/CD

The pipeline is in `.gitlab-ci.yml` and needs a GitLab Runner with the **Docker executor**.
It pulls `python:3.12`, `node:22-alpine`, `hashicorp/terraform:1.17` and `curlimages/curl`.
`terraform init` also needs to reach registry.terraform.io.

| Stage | Job | What it checks |
|---|---|---|
| lint | `backend:lint` | `ruff check` on the backend |
| lint | `frontend:lint` | `oxlint` and the TypeScript compiler |
| test | `backend:test` | `pytest` (results shown in the MR's test report) |
| test | `iac:render` | Renders a sample workspace that uses every catalog app |
| test | `iac:terraform` | `terraform fmt -check`, `init -backend=false`, `validate` on the generated code |
| test | `iac:ansible` | `ansible-playbook --syntax-check` and `ansible-lint` (production profile) |
| build | `frontend:build` | Builds the UI into `backend/proxer/static` |
| build | `package` | Builds the Python wheel with the UI inside it (artifact `dist/`) |
| release | `release:upload` | On tags `vX.Y.Z`: uploads the wheel to the project's Generic Package Registry |

Pipelines run for merge requests, for pushes to branches without an open MR, and for tags.

## Workflow

- `main` stays green. Work goes on a branch, then a merge request, and is merged once the pipeline passes.
- To release, bump `__version__` in `backend/proxer/__init__.py` (and `pyproject.toml`), merge,
  then tag `vX.Y.Z` on `main`. The pipeline uploads the wheel to the package registry. The
  installer still builds from git; install a release with `PROXER_REF=vX.Y.Z`.

## Running the checks locally

```bash
cd backend && ruff check . && pytest -q   # tests/test_flow.py runs the whole deploy flow with fake terraform/ansible
python scripts/render_sample.py /tmp/sample
terraform -chdir=/tmp/sample/terraform fmt -check -recursive
(cd /tmp/sample/ansible && ansible-playbook --syntax-check site.yml && ansible-lint --offline site.yml roles/)
cd ../frontend && npm run lint && npm run build
```
