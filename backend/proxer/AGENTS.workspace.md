# AGENTS.md: working in a Proxer workspace

This git repository is the desired state of a Proxmox homelab managed by Proxer. Proxer
rewrites this file on every start; do not edit it. Edit the YAML files below, or (better)
use the API, which validates input and commits for you.

## Layout

| Path | What | Edit? |
|---|---|---|
| `proxer.yaml` | Settings: `proxmox_endpoint`, `default_node`, `default_storage`, `default_bridge`, `ssh_user`, `default_ssh_keys`, `proxer_storage`, `storage_mount`, `template_vmid_min/max`, `drift_interval_min`, `templates` (static templates: key -> `{label, vmid, node}`) | yes |
| `vms/<name>.yaml` | One VM each (fields below) | yes |
| `images/<id>.yaml` | OS images: `id`, `name`, `url`, `checksum_url` or `checksum`, `os`, `packages`, `upgrade`, `keep`, `schedule` (cron), `node`, `storage` | yes |
| `modules/<id>/module.yaml` | Your own modules; same id as a built-in replaces it. Format: `GET /api/modules/<id>` for an example, `/api/schema/module`, step types: `GET /api/step-types` | yes (or `PUT /api/modules/<id>`) |
| `baseline.yaml` | `enabled`, `modules: [{id, inputs}]`, `exclude: [vm names]`: modules every VM gets before its own | yes (or `PUT /api/baseline`) |
| `schedules.yaml` | `schedules: [{id, cron, action: image-build\|drift\|configure\|apply\|updates\|upgrade\|backup, target, enabled, options}]` (`options` e.g. `{reboot: true}` for `upgrade`) | yes |
| `.proxer/` | Runtime (git-ignored): jobs, drift report, update status (`updates.json`), addresses, the encrypted secret store (`vault.enc`) and its audit log, SSH known hosts | **no** |

## VM file (`vms/<name>.yaml`)

```yaml
name: web01                 # = file name; lowercase, digits, dashes; not "new" or "edit"
description: ""
image: ubuntu-24.04         # an images/<id>.yaml id, or a key of proxer.yaml `templates`
vmid: 105                   # leave out for new VMs; Proxer writes it back after creating the VM
node: null                  # default: settings.default_node (single node for now)
cores: 2
memory_mb: 2048
disk: {size_gb: 32, storage: null}          # disks only grow
network: {bridge: null, vlan: null, mode: dhcp, address: null, gateway: null}
                            # static: mode: static, address: 192.168.1.50/24, gateway: 192.168.1.1
user: proxer                # cloud-init user, also used for SSH
ssh_keys: []                # Proxer's own key is always added
tags: [web]                 # the tag `proxer` is always added
started: true
on_boot: true
guest_drift: false          # also check modules on the guest during drift runs
baseline: true              # also run the modules from baseline.yaml (first)
modules:
  - id: base
  - id: nginx
    inputs: {server_name: web01.lab, proxy_pass: "http://127.0.0.1:3000"}
```

## Rules

- **Never put secrets in git.** Inputs of type `secret` (passwords, tokens) must be sent
  through the API or UI (`PUT /api/vms/<name>`); Proxer stores them in its encrypted secret
  store (vault entry `inputs/<vm>/<module id>/<key>`). Shared secrets, certificates and keys go into
  the vault with `POST /api/secrets` (`{name, kind, value | generate: true, fields, description}`;
  kinds: password, token, certificate, ssh-key, text, url). Reference one from a secret input as
  `vault:<name>`, or read it in a module template with `{{ secret('name') }}` /
  `{{ secret('name', generate=True, length=24) }}`. `GET /api/secrets` lists metadata only; values
  come only from `POST /api/secrets/<name>/reveal`, which needs an `admin` token or the UI login.
- **Ownership is the `proxer` tag.** Proxer only changes, powers or destroys VMs tagged `proxer`.
  A `vms/*.yaml` that does not load blocks every destroy until it is fixed: validate YAML before
  committing.
  Templates it built are tagged `proxer-image` and `img-<image id>`.
- **Removing a VM file does not delete the VM.** It shows up as `destroy` in the plan and is
  only destroyed by an apply with `options.allow_destroy: true` plus
  `options.destroy_vmids: [<the VM IDs from the plan>]`. `destroy` jobs need a `target`.
  Moving nodes needs `allow_replace`. Disks cannot shrink.
- **Tokens have scopes.** A `write` token (the usual one for agents) cannot manage tokens or
  change settings; a `read` token only reads. Ask the user for more instead of working around it.
- **Always plan first** (`GET /api/plan`) and read the changes before an apply.
- Modules: every `command` step should have `creates`, `unless` or `onlyif`; quote shell values
  with `| quote`. See docs/modules.md in the Proxer repository.
- Hand edits to files are picked up immediately; commit them with a clear message.

## API (Bearer token)

```bash
P=https://<proxer>:8443; H="Authorization: Bearer $PROXER_TOKEN"; J='Content-Type: application/json'  # curl -k: self-signed
curl -s -H "$H" $P/api/vms                                   # VMs with address and drift count
curl -s -H "$H" $P/api/plan                                  # what an apply would change
curl -s -H "$H" -H "$J" -X PUT $P/api/vms/web01 -d @web01.json   # create/update (JSON of the VM file)
curl -s -H "$H" -H "$J" -X POST $P/api/jobs -d '{"action":"deploy","target":"web01"}'
curl -s -H "$H" $P/api/jobs/<id>                             # log + structured events
curl -s -H "$H" $P/api/drift                                 # last drift report
curl -s -H "$H" $P/api/variables                             # every input value per VM and where it comes from
curl -s -H "$H" -H "$J" -X POST $P/api/drift/adopt -d '{"vm":"web01","field":"memory"}'
curl -s -H "$H" -H "$J" -X POST $P/api/jobs -d '{"action":"image-build","target":"ubuntu-24.04"}'
curl -s -H "$H" -H "$J" -X POST $P/api/jobs -d '{"action":"updates"}'            # check pending updates
curl -s -H "$H" $P/api/updates                               # apt packages, reboot, docker images per VM
curl -s -H "$H" -H "$J" -X POST $P/api/jobs -d '{"action":"upgrade","target":"web01","options":{"apt":true,"docker":true,"reboot":false}}'
```

| Endpoint | Purpose |
|---|---|
| `GET /api/schema/{vm,image,module,settings,schedules,baseline}` | JSON Schema of each file type |
| `GET/PUT /api/settings` | settings |
| `GET /api/modules`, `GET /api/modules/{id}` | modules, inputs, lint errors, YAML, usage |
| `PUT/DELETE /api/modules/{id}`, `POST /api/modules/validate`, `GET /api/step-types` | write and lint workspace modules |
| `GET/PUT /api/baseline` | modules every VM gets |
| `GET /api/vms`, `GET/PUT/DELETE /api/vms/{name}`, `POST /api/preview` | VMs |
| `GET /api/plan`, `GET /api/drift`, `POST /api/drift/adopt` | plan and drift |
| `GET /api/updates`, `GET /api/vms/{name}/updates` | last update check (apt, reboot, docker) |
| `GET /api/images`, `PUT/DELETE /api/images/{id}` | images with built versions |
| `GET/PUT /api/schedules` | schedules with next/last run |
| `GET /api/status`, `GET /api/vms/{name}/status`, `GET /api/nodes` | live status |
| `GET /api/doctor` | readiness checks |
| `POST /api/jobs {action, target, options}` | `plan`, `apply`, `deploy`, `configure`, `check`, `destroy`, `drift`, `image-build`, `power` (`options.action`: start, stop, shutdown, reboot, reset), `updates`, `upgrade` (target VM or `options.all`; options `apt`, `docker`, `stacks`, `prune`, `reboot`) |
| `GET /api/jobs`, `GET /api/jobs/{id}`, `GET /api/jobs/{id}/stream` | jobs (SSE stream) |
| `GET /api/files`, `GET /api/history` | workspace files, git log |

Only one job runs at a time; a second `POST /api/jobs` answers 409 until the first finishes.
