# Proxer architecture

## Goal

One LXC container on Proxmox. Inside it, a web UI where you click together VMs and the
software on them. Under the hood every click becomes plain Terraform and Ansible in a git
repository, so the setup stays reviewable, diffable and usable without Proxer.

## Stack

| Part | Choice | Why |
|---|---|---|
| API | Python 3.11+, FastAPI | Ansible is Python; a small typed API with Pydantic validation; one process. |
| UI | React + TypeScript + Vite | Built to static files and served by the API, so the LXC runs one service. |
| Provisioning | Terraform + `bpg/proxmox` provider | The most complete, actively maintained Proxmox provider (clone, cloud-init, tags). |
| Configuration | Ansible (roles from a built-in catalog) | Idempotent installs; roles are readable and editable. |
| Storage | A git repository on disk (the "workspace") | No database. The repo *is* the state; history is `git log`. |

## Data flow

```
 UI form ──PUT /api/vms/web01──▶ vms/web01.yaml   (desired state, hand-editable)
                                      │ render (deterministic)
                                      ▼
                     terraform/vm_web01.tf   ansible/host_vars/web01.yml
                     ansible/inventory.yml   ansible/site.yml, roles/…
                                      │ git commit "proxer: add vm web01"
                                      ▼
 Deploy ─▶ terraform apply ─▶ terraform output (guest IPs) ─▶ inventory ─▶ ansible-playbook
```

## Workspace layout (`/var/lib/proxer/workspace`)

```
proxer.yaml                 settings: Proxmox endpoint, defaults, templates
vms/<name>.yaml             one file per VM: the source of truth the UI edits
terraform/                  generated: versions.tf, vm_<name>.tf, outputs.tf
ansible/                    generated: inventory.yml, site.yml, host_vars/, roles/
.proxer/                    runtime only, git-ignored: outputs.json, secrets.yml
```

Rules:

- Generated files carry a `Managed by Proxer` header and are rewritten on every change.
  To customise, edit `vms/*.yaml` (by hand or UI) or add an app to the catalog.
- Secrets never enter git. The Proxmox token lives in `/etc/proxer/secrets.env`
  (`PROXMOX_VE_API_TOKEN=…`). Secret app fields (e.g. a DB password) are stored in
  `.proxer/secrets.yml` and rendered to git-ignored `ansible/host_vars/<vm>/secrets.yml`.
- Terraform state is local in `terraform/terraform.tfstate` and git-ignored. A remote
  backend can be added later.

## App catalog

Each folder in `backend/proxer/catalog/` is an Ansible role plus an `app.yaml` that
describes its form fields. Variables are namespaced `<role>_<key>` (e.g. `nginx_proxy_pass`).
Adding an app = adding a folder; the UI picks it up automatically.

Shipped: Base system, Docker, Nginx, PostgreSQL, Node exporter.

## Live status

`proxmox.py` reads (never writes) the Proxmox API with the same token Terraform uses.
`GET /cluster/resources?type=vm` gives state, CPU, memory and uptime for every VM in one
call; guest IPs come from the QEMU guest agent for running VMs only. A spec VM is matched by
its `vmid`, else by the `vm_id` Terraform reported, else by name (preferring its node).
The token needs at least `VM.Audit` (plus `VM.Monitor` for guest-agent IPs). The UI polls
every 5 s and shows a hint when the real state differs from `started` in the spec.

## API (all JSON)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/auth/status`, `/api/health` | Public: login state, liveness |
| POST | `/api/auth/login`, `/api/auth/logout`, `/api/auth/password` | Admin session; every other `/api/*` route needs it |
| GET/PUT | `/api/settings` | Settings (`proxer.yaml`) |
| GET | `/api/catalog` | Available apps and their fields |
| GET | `/api/vms`, `/api/vms/{name}` | VMs with deployed address |
| PUT/DELETE | `/api/vms/{name}` | Create/update/remove, then render + commit |
| POST | `/api/preview` | Render one VM without writing (live preview) |
| GET | `/api/files`, `/api/files/content?path=` | Browse the generated IaC |
| GET | `/api/history` | git log of the workspace |
| GET | `/api/status`, `/api/vms/{name}/status` | Live state from the Proxmox API (read-only, cached ~3 s) |
| GET | `/api/proxmox/check` | Connection test: Proxmox version with the configured endpoint and token |
| POST | `/api/jobs` `{action: plan\|apply\|configure\|deploy\|destroy}` | Start a run |
| GET | `/api/jobs/{id}/stream` | Live log (Server-Sent Events) |

## Authentication

One admin account. `proxer passwd` writes a scrypt hash to `/etc/proxer/admin.hash`. A login
sets an HttpOnly, SameSite=Strict cookie holding `admin.<expiry>.<HMAC-SHA256>`, signed with
`/etc/proxer/session.key`; sessions last 12 hours and survive restarts. Changing the password
rotates the key, which ends every session. Writes with a foreign `Origin` header are refused
(CSRF), and five failed logins lock that client out for 15 minutes. `PROXER_AUTH=off` hands
login to a reverse proxy.

## Safety nets

- Terraform state stays local (`terraform/terraform.tfstate`, git-ignored). Before every apply
  and destroy the runner copies it to `.proxer/state-backups/` (30 kept).
- Job logs are written to `.proxer/jobs/<id>.json` (100 kept) and loaded at start-up; a job
  that was running when the service stopped is marked failed.
- After a destroy the recorded guest addresses are cleared and the inventory re-rendered.
- Proxer's own SSH public key is always added to each VM's cloud-init keys.
- `proxer backup` / `proxer restore` archive the workspace and `/etc/proxer`; a systemd timer
  runs the backup daily.
- `GET /api/doctor` and `proxer doctor` check tools, token, API, node, storage, bridge and templates.

## Open points (after the first real deploy)

Done since the MVP: the LXC installer (`install/proxer.sh` on the host +
`install/proxer-install.sh` in the container, see "Installer" below) and live VM status.

1. Proxmox realm login (PAM/PVE users) as an alternative to the single admin password.
2. Node/storage/bridge pickers from the Proxmox API in the VM editor and Settings.
3. Template builder in the UI (today: `install/proxer-template.sh` on the host).
4. Optional push of the workspace repo to a remote (GitHub/Gitea) and drift detection.
5. Show the plan as a structured diff (`terraform show -json`) and ask before destroys.
6. Remote Terraform state (e.g. on a Proxmox-hosted S3/MinIO or the GitLab state backend).

## Installer

`install/proxer.sh` runs on the Proxmox host. It creates the LXC with `pct`, creates the
`proxer@pve` user, `Proxer` role (privileges intersected with what the PVE version knows)
and API token with `pveum`, pushes the token into `/etc/proxer/secrets.env`, then pushes and
runs `install/proxer-install.sh` inside the container. That script is idempotent and is
what `proxer-update` re-runs: apt packages, a `proxer` system user, Terraform from
releases.hashicorp.com (SHA256-checked), `ansible-core` in `/opt/proxer/ansible`, the UI
built with a temporary Node.js (removed afterwards), the backend in `/opt/proxer/venv`,
and `proxer.service` running as `proxer`. The workspace is seeded once and never touched
by updates.
