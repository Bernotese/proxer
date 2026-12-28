# The hub

Modules and images are not part of Proxer. They are installed from a **hub**: a public repository
whose published index Proxer reads, in the way Ansible Galaxy or the Terraform registry work. The
official hub is [github.com/Bernotese/proxer-hub](https://github.com/Bernotese/proxer-hub).

This page is the contract between the hub repository, the backend, the UI and the migration of
existing workspaces. All of it exists: the hub repository, the backend (`backend/proxer/hub.py`, the
routes, the CLI and the MCP tools of section 5, the snapshot of section 6), the migration of
section 7 and the UI (`frontend/src/pages/Hub.tsx`). A requirement counts as met only by a
module of the workspace, and a module that is in use cannot be removed.

## 1. The hub repository

```
modules/<id>/module.yaml      the module, as in docs/modules.md
modules/<id>/templates/       Jinja templates (optional)
modules/<id>/files/           static files (optional)
modules/<id>/README.md        what the module does, its inputs
images/<id>.yaml              an image definition
sets/<id>.yaml                modules (and images) that belong together, such as the base setup
app-sets/<id>/set.yaml        an app, as in docs/app-sets.md
app-sets/<id>/README.md       what the application is and how to start with it
app-sets/<id>/<file>          the files set.yaml names, for example compose.yaml (no folders)
tools/hub.py                  a new module to start from, validate, version check, build of index and archives
AGENTS.md                     the working order for whoever contributes, written for AI agents
tests/                        tests of the modules (pytest, with Proxer installed from main)
```

Nothing else belongs in a module folder. Ids are lowercase letters, digits and dashes; the folder
or file name is the id.

`images/<id>.yaml` holds the fields of the `Image` model plus `version` (required) and `min_proxer`
(optional). `node`, `storage` and `schedule` are not allowed there (they belong to an installation).

`sets/<id>.yaml`:

```yaml
id: base
name: Base setup
description: What every machine should have.
modules: [disks, qemu-guest-agent, timezone, apt, unattended-upgrades, ssh-hardening, journald]
images: []            # optional
```

The web UI shows `base` as the *Base setup*, at the first login and at the baseline. Any other file here appears in the Hub
view under *Several modules at once*. A finished application is an app, not such a list.

How a module or an app of your own gets into the official hub is in that repository's
[AGENTS.md](https://github.com/Bernotese/proxer-hub/blob/main/AGENTS.md) (`python tools/hub.py new <id>` writes one to
start from); an AI agent on Proxer's MCP server reads `guide('contribute')`.

The folder `app-sets/` holds the **apps**: whole applications with questions, secrets and files
([app-sets.md](app-sets.md)). An app has versions like a module, and in the hub it needs `min_proxer`, `description` and
`category`.

## 2. Additions to module.yaml

```yaml
version: 1.0.0        # MAJOR.MINOR.PATCH; required in the hub. A whole number (modules up to 0.12) is still read
min_proxer: 0.13.0    # oldest Proxer version the module works with; required in the hub, optional elsewhere
```

Both are in the `Module` model since PR #13 (`version: int | str`, `min_proxer: str`), with
`version_tuple()` and `version_text()` in `engine/modules.py` to compare them. A whole number `n`
counts as `n.0.0`. The hub's CI refuses a module that changed without a higher version.

## 3. What the hub publishes

The branch `gh-pages` of the hub repository, written by its CI on every merge to `main`:

```
index.json
modules/<id>/<id>-<version>.tar.gz     one per published version, never changed or removed
modules/<id>/<version>.json            the hub's own record of that version (not read by Proxer)
app-sets/<id>/<id>-<version>.tar.gz    the same for apps, with <version>.json next to it
```

Stable URLs (no token needed):

- Index: `https://raw.githubusercontent.com/Bernotese/proxer-hub/gh-pages/index.json`
- Archive: the `archive` of a version, **relative to the index URL**, for example
  `https://raw.githubusercontent.com/Bernotese/proxer-hub/gh-pages/modules/docker/docker-1.0.0.tar.gz`.
  An `archive` that starts with `https://` is used as it is.

`index.json` (keys sorted, no timestamps, so an unchanged hub gives the same file):

```json
{
  "format": 1,
  "name": "Proxer Hub",
  "homepage": "https://github.com/Bernotese/proxer-hub",
  "modules": {
    "docker": {
      "latest": "1.1.0",
      "versions": [
        {
          "version": "1.1.0",
          "name": "Docker",
          "description": "Docker Engine and the compose plugin from the official Docker repository, with log rotation.",
          "category": "Containers",
          "icon": "box",
          "homepage": "https://docs.docker.com/engine/install/",
          "os": ["ubuntu", "debian"],
          "requires": [],
          "conflicts": [],
          "min_proxer": "0.13.0",
          "archive": "modules/docker/docker-1.1.0.tar.gz",
          "sha256": "<sha256 of the archive file, hex>",
          "size": 1234
        },
        {"version": "1.0.0", "...": "the same keys"}
      ]
    }
  },
  "images": {
    "ubuntu-24.04": {
      "version": "1.0.0",
      "min_proxer": "0.13.0",
      "name": "Ubuntu 24.04 LTS (Noble)",
      "description": "The official Ubuntu Server cloud image, amd64.",
      "os": "ubuntu",
      "image": {"id": "ubuntu-24.04", "name": "Ubuntu 24.04 LTS (Noble)", "description": "...", "os": "ubuntu",
                "url": "https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img",
                "checksum_url": "https://cloud-images.ubuntu.com/noble/current/SHA256SUMS"}
    }
  },
  "sets": {
    "base": {"name": "Base setup", "description": "...", "modules": ["disks", "..."], "images": []}
  },
  "app_sets": {
    "paperless-ngx": {
      "latest": "1.0.0",
      "versions": [
        {"version": "1.0.0", "name": "Paperless-ngx", "description": "...", "category": "Documents", "icon": "file",
         "homepage": "https://docs.paperless-ngx.com", "min_proxer": "0.14.0",
         "modules": ["docker", "compose-app"], "images": ["ghcr.io/paperless-ngx/paperless-ngx:3.6.3"],
         "machine": {"cores": 2, "memory_mb": 4096, "root_gb": 32},
         "database": {"engine": ["postgresql"], "options": ["bundled", "existing", "new"], "default": "bundled"},
         "archive": "app-sets/paperless-ngx/paperless-ngx-1.0.0.tar.gz", "sha256": "...", "size": 1234}
      ]
    }
  }
}
```

- `versions` is sorted newest first; `latest` is `versions[0].version`.
- `image` is what goes into `images/<id>.yaml` (fields of the `Image` model only). Images have one
  version in the index, the current one.
- `app_sets` came later and is optional: a Proxer from before it does not look at the key. `images` there are the
  container images with the default answers, `database` is `needs.database` of the app or null.
- Proxer refuses an index whose `format` is higher than it knows (1).

**Archive:** a gzip-compressed tar with one top folder `<id>/` holding the module's files. Proxer
refuses an archive (from the hub or uploaded) with: an absolute path or `..`, anything but regular
files and folders (no links, devices), a top folder other than one `<id>/`, entries other than
`module.yaml`, `README.md`, `templates/`, `files/`, a file above 1 MiB or more than 5 MiB in all,
or a `module.yaml` whose `id` is not `<id>`. Also refused: a file or folder whose name starts with
a dot and `__pycache__` (the tree hash leaves them out, so they would be content nobody checked),
more than 2000 entries, and an archive above 6 MiB compressed. After unpacking, the module must load
without errors (`load_module`) and carry the version the index names. An `archive` that is neither
a relative path nor an `https://` URL is not followed. Nothing reaches the workspace before every
archive of an action passed all of this. The archive of an app follows the same rules, but its folder holds
`set.yaml` and plain files of up to 256 KiB, no folders.

## 4. hub.lock.yaml

In the workspace root, committed with every hub action. It records what came from a hub:

```yaml
modules:
  docker:
    source: https://raw.githubusercontent.com/Bernotese/proxer-hub/gh-pages/index.json
    version: 1.0.0
    sha256: <tree hash of the module as the hub delivered that version>
images:
  ubuntu-24.04:
    source: bundled
    version: 1.0.0
    sha256: <definition hash of the image as the hub delivered that version>
app_sets:                      # only when there is one; a key per version
  paperless-ngx/1.0.0:
    source: https://raw.githubusercontent.com/Bernotese/proxer-hub/gh-pages/index.json
    version: 1.0.0
    sha256: <tree hash of sets/paperless-ngx/1.0.0/>
```

`source` is the index URL, `bundled` (the snapshot inside Proxer, section 6) or `upload` (an
archive uploaded in the UI).

**Tree hash** of a module folder: SHA-256 over, for every file below the folder in the order of
its POSIX relative path (files and folders starting with `.` and `__pycache__` left out), the bytes
`<relative path>\0` followed by the 32 raw bytes of the SHA-256 of the file's contents. File modes
and times do not count.

**Definition hash** of an image: SHA-256 of
`json.dumps(Image(**definition).model_dump(mode="json"), sort_keys=True, separators=(",", ":"))`.
Fields that came after the first images (`appliance`, `web`) are left out of it while they are not set, so an image
installed before that keeps its hash.

**State** of a module `modules/<id>/` or image `images/<id>.yaml` in the workspace:

| State | Meaning | Derived from |
|---|---|---|
| `hub` | from the hub, unchanged | a lock entry, and the current hash equals its `sha256` |
| `modified` | from the hub, changed here | a lock entry, and the current hash differs |
| `own` | written here | no lock entry |

For an image the fields that belong to an installation (`node`, `storage`, `schedule`) do not
count: they are left out of the hash that is compared with the lock, so a rebuild schedule does not
make a hub image `modified`, and an update keeps them.

A lock entry whose module, image or app is gone from the workspace is dropped with the next hub action
(and by `DELETE /api/modules/{id}`, `DELETE /api/images/{id}` and `DELETE /api/app-sets/{id}`).
An **update is available** when the index of a source has a version higher than the lock's
`version` (for images: the index version) that this Proxer can run (`min_proxer`).

## 5. Settings and API

`proxer.yaml`:

```yaml
hub:
  sources:                       # index URLs, searched in this order; the first one that has an id wins
    - https://raw.githubusercontent.com/Bernotese/proxer-hub/gh-pages/index.json
  refresh_hours: 24              # how often the scheduler fetches the indexes again; 0 = never
```

A source is an `http(s)://` URL; at most ten. The fetched indexes are cached outside git
(`.proxer/hub/`, with the downloaded archives). A source that cannot be reached keeps its last cached
index; without a cache the bundled snapshot stands in for the official hub. Reading never fetches:
only `POST /api/hub/refresh` and the scheduler do (every `refresh_hours`, counted from the last
attempt, so the first one comes shortly after the first start). Archives are downloaded when a
version is previewed or installed.

All routes need a login; the ones that change the workspace need write access (`POST
/api/hub/refresh` does not change it and works with read access). Every change is one commit, and
`commit` in an answer is its short hash (`""` when nothing changed). A refusal answers
`{detail, ...}` with the status named below.

| Method | Route | Body | Answer |
|---|---|---|---|
| GET | `/api/hub` | | the catalog, see below |
| GET | `/api/hub/search?q=&kind=&category=&installed=&limit=&offset=` | | the catalog narrowed down and in a short form, see below |
| POST | `/api/hub/refresh` | | fetches every index now, then the catalog |
| GET | `/api/hub/updates` | | `{checked_at, modules: [{id, name, installed, latest, state}], images: [{id, name, installed, latest, state}], app_sets: [{...the same}]}` |
| GET | `/api/hub/modules/{id}?version=` | | preview of a version (default: latest), see below |
| POST | `/api/hub/modules/{id}/install` | `{version?, with_requires?: true}` | `{installed: [{id, version}], commit}`; 409 when the module exists |
| POST | `/api/hub/modules/{id}/update` | `{version?, mode?: "replace" \| "keep"}` | `{id, version, state, installed: [{id, version}], commit}` (`installed`: requirements the new version brought) |
| DELETE | `/api/hub/modules/{id}` | | `{removed: id, commit, warnings}`; 409 `{detail, used_by: [..]}` while in use; 409 for a module with the state `own` |
| POST | `/api/hub/sets/{id}/install` | `{images?: false, baseline?: false}` | `{installed: [{id, version}], images: [id], baseline: [id], commit}`; what is there already is skipped |
| GET | `/api/hub/app-sets/{id}?version=` | | preview: `{id, version, source, set, texts: {file: text}, files, compared_with, services, modules: [{id, installed, in_hub}], installed}` |
| POST | `/api/hub/app-sets/{id}/install` | `{version?, replace?: false}` | `{id, version, commit}`; 409 when that version is there (changed here: `replace` puts the hub's back) |
| GET | `/api/hub/images/{id}` | | `{id, version, image, installed, update, diff}` (`installed` and `update` as in the catalog; `diff`: unified diff of the YAML, `""` when not installed) |
| POST | `/api/hub/images/{id}/add` | `{default?: false}` | `{id, version, default, commit}`; 409 when the image exists |
| POST | `/api/hub/images/{id}/update` | `{mode?: "replace" \| "keep"}` | `{id, version, state, commit}` |
| POST | `/api/hub/upload` | multipart `file` (the archive of a module or an app), `?replace=true` | `{installed: [{id, version}], commit}`, for an app also `kind: app-set`; lock source `upload` for a module, an uploaded app counts as your own; 409 when it exists (without `replace`), 422 for a refused archive |
| GET | `/api/images/catalog` | | as before, from the hub: `[{...image, version, source, added}]` |

**Catalog** (`GET /api/hub`):

```json
{
  "sources": [{"url": "https://…/index.json", "name": "Proxer Hub", "ok": true, "error": "",
               "fetched_at": 1766230000, "bundled": false}],
  "modules": [{"id": "docker", "name": "Docker", "description": "…", "category": "Containers", "icon": "box",
               "homepage": "…", "os": ["ubuntu", "debian"], "requires": [], "conflicts": [],
               "latest": "1.1.0", "versions": ["1.1.0", "1.0.0"], "min_proxer": "0.13.0", "compatible": true,
               "source": "https://…/index.json",
               "installed": {"version": "1.0.0", "state": "hub"}, "update": "1.1.0",
               "helper_for": [], "helper": null}],
  "images": [{"id": "ubuntu-24.04", "name": "…", "description": "…", "os": "ubuntu", "version": "1.0.0",
              "min_proxer": "0.13.0", "compatible": true, "source": "bundled", "image": {},
              "installed": null, "update": null}],
  "sets": [{"id": "base", "name": "Base setup", "description": "…", "modules": ["disks"], "images": [],
            "missing": ["disks"]}],
  "app_sets": [{"id": "paperless-ngx", "name": "Paperless-ngx", "description": "…", "category": "Documents", "icon": "file",
                "homepage": "…", "modules": ["docker", "compose-app"], "images": ["ghcr.io/…:3.6.3"],
                "machine": {"cores": 2, "memory_mb": 4096, "root_gb": 32}, "database": {}, "latest": "1.0.0",
                "versions": ["1.0.0"], "min_proxer": "0.14.0", "compatible": true, "source": "https://…/index.json",
                "installed": [{"version": "1.0.0", "state": "hub"}], "update": null}],
  "updates": 1
}
```

- `sources[].bundled` is true when the snapshot stands in; `fetched_at` is Unix seconds or null.
- `helper_for` lists the servers a module belongs to that Proxer adds by itself for apps (`postgresql-database`,
  `mysql-database`), `helper` names it on such a server. Proxer knows them; the index has no such key. The UI leaves
  them out of its lists unless one has an update.
- `installed` is null or `{version, state}` with the state of section 4; a module of the workspace
  with the same id but no lock entry gives `{version: <its own>, state: "own"}`, and no `update`.
- `latest`, `min_proxer` and `compatible` describe the newest version this Proxer can run;
  `compatible: false` means there is none, and install answers 409.
- `update` is the version an update would install, or null. `updates` counts modules and images
  with one. An app has every installed version in `installed`, newest first; its `update` is not counted in
  `updates`, because installing it changes no app. `sets[].missing` lists the modules and images of the set that are not in the workspace.

**Search** (`GET /api/hub/search`): the same catalog for a caller that cannot take all of it at once, such as an AI
agent. No parameter is needed.

| Parameter | Meaning |
|---|---|
| `q` | Words; a hit has every one of them in its id, name, description or category, whatever the case |
| `kind` | `modules`, `images`, `sets` or `app_sets`; left out: all four |
| `category` | Only this category (as in `categories`, whatever the case) |
| `installed` | `true`: only what is in the workspace (a set of modules: all of it); `false`: only what is not |
| `limit`, `offset` | At most `limit` hits (1 to 100, default 25), from the hit number `offset` on |

```json
{"total": 3, "offset": 0,
 "hits": [{"id": "postgresql", "kind": "modules", "name": "PostgreSQL", "description": "…", "category": "Databases",
           "latest": "1.2.0", "installed": {"version": "1.1.0", "state": "hub"}, "update": "1.2.0",
           "compatible": true, "requires": []}],
 "kinds": {"modules": 2, "app_sets": 1},
 "categories": [{"category": "Databases", "count": 2}, {"category": "Documents", "count": 1}]}
```

Every hit has the keys of the example, whatever its kind. `installed` and `update` are as in the catalog (an app: its newest version in the
workspace; a set of modules: `null`). `requires` are the modules a module needs, or the modules of an app or a set.
A set of modules also has `images` and `missing`, and is `compatible` when all its modules are; a helper module has
`helper_for`. An image has no category. The best hits
come first: the id itself, then what has every word in its id or name, then the rest. `total` and `kinds` count every
match, also those beyond `limit`. `categories` counts the matches before the `category` filter, so a call without `q`
lists what the hub has. The web UI filters the catalog itself and does not use this route.

**Preview** (`GET /api/hub/modules/{id}`): downloads the archive (checksum and archive rules
apply) and answers

```json
{"id": "docker", "version": "1.1.0", "source": "https://…/index.json",
 "module": {"…": "Module.public(): inputs, steps, step_info, handlers, ports, …"},
 "commands": ["every shell line of its steps, handlers, `remove` steps and checks, as written"],
 "files": [{"path": "module.yaml", "status": "changed", "diff": "unified diff"},
           {"path": "templates/site.conf.j2", "status": "added", "diff": "…"}],
 "requires_missing": ["docker"],
 "installed": {"version": "1.0.0", "state": "hub"}}
```

`files[].status` is `added`, `changed`, `removed` or `same` against the module in the workspace
(all `added` when it is not installed); the diff is from the workspace's file to the new one.

In `/api/hub/updates`, `installed` and `latest` are version strings (`latest` is the version an
update would install).

**Install** verifies the checksum, unpacks, validates, installs missing `requires` first (with
`with_requires`, the default; without it 409 names them in `requires_missing`), writes
`modules/<id>/` and the lock. A requirement that is neither there nor in a hub is a 409 too. A
version that needs a newer Proxer answers 409, an unknown id or version 404, a wrong checksum or a
refused archive 422.

**Update:** state `hub`: replaces the folder. State `modified`: `mode` is required (409 without
it): `replace` takes the new version and drops the local changes, `keep` leaves the files alone and
only moves the lock to the new version (the module stays `modified`, the update hint goes away).
State `own`: 409. Without `version` the target is the newest version this Proxer can run, and 409
when that is not newer than the installed one. A named `version` may be any the hub has; naming
the installed version with `mode: replace` puts a `modified` module back as the hub delivered it.
Requirements the new version brings are installed in the same commit.

**Upload** has no preview: the archive is validated like one from a hub before anything is
written. The module's version comes from its `module.yaml`. The body may also be the archive itself
(any other content type than multipart).

**Apps** (`app-sets/`) are never updated in place: installing a newer version writes it next to the others, and an app moves
to it when it is saved with that version. Their modules are installed when an app is saved. `services` in the
preview are the containers with the default answers and what is risky about them; `files` compares with the same
version in the workspace, else with the newest there (`compared_with`).

**Sets:** `baseline: true` also puts the set's modules into `baseline.yaml` (entries that are there
stay as they are, with their inputs; a missing file is written, switched on). **Images:**
`default: true` makes the added image `default_image` in `proxer.yaml` when the settings name none
(or one that does not exist); `default` in the answer says whether it is the default now. Both
belong to the same commit.

**Remove** is for modules that came from a hub (state `hub` or `modified`); one written here is
deleted with `DELETE /api/modules/{id}`. It is refused while a machine, a physical host, the
baseline, a job definition, an image's `vm_defaults` or an app names the module; `used_by` lists them as
strings: `vm:<name>`, `host:<name>`, `baseline`, `job:<id>`, `image:<id>`, `app:<id>`.
A module that another one has in its `requires` can be removed: `warnings` names each module that needs it, the dialog says so
before, and `proxer hub remove` prints it.
`DELETE /api/modules/{id}` keeps working, drops the lock entry too and answers with the same `warnings`.

**Other routes:** every item of `GET /api/modules` and `GET /api/modules/{id}` gains
`"hub": {"state": "hub" | "modified" | "own", "version": "1.0.0" | null, "source": "…" | null, "update": "1.1.0" | null}`.
The badge on the Modules page is the number of items with `hub.update` (the same number as
`modules.length` of `/api/hub/updates`); the Updates page lists `/api/hub/updates`. Every item of
`GET /api/images` gains the same `hub` field. It is derived from the lock, not from the index: an
image or module stays `hub` or `modified` when its id is gone from the hub (`update` is then null).

CLI: `proxer hub list [--installed|--updates]`, `proxer hub install <id>[@version] ...`,
`proxer hub install --set <id> [--images]`, `proxer hub update [<id> ...] [--keep|--replace]`,
`proxer hub install --app-set <id>[@version]`, `proxer hub remove <id>`, `proxer hub refresh`. The CLI
talks to the running service (like `proxer plan`), so each action is the same commit as from the UI;
`proxer hub update` without ids updates every module and image that has an update. MCP tools:
`hub_search`, `hub_list`, `hub_refresh`, `hub_updates`, `hub_preview`, `hub_install`, `hub_update`, `hub_remove`,
`hub_install_set`, `hub_app_set_preview`, `hub_install_app_set`, `hub_image_preview`, `hub_add_image`, `hub_update_image`, each one REST call.

## 6. The bundled snapshot

Every Proxer build carries a copy of the official hub for installs without network:

```
backend/proxer/hub_snapshot/index.json
backend/proxer/hub_snapshot/modules/<id>/<id>-<version>.tar.gz     the latest version of every module
backend/proxer/hub_snapshot/app-sets/<id>/<id>-<version>.tar.gz    the latest version of every app
```

It is the published layout of section 3, cut down to the latest versions, with relative `archive`
paths, so the same code reads it and a fetched index. It is committed to the repository (an install
builds from the git tag), listed in `package-data`, and refreshed with `make hub-snapshot`, which
downloads the official index and archives, verifies every checksum and unpacks every archive under
the rules of section 3 (`PROXER_HUB_INDEX` names another index). A module that the hub has dropped since the last
refresh stays in the snapshot, under `retired` in its index (the same form as `modules`): the catalog does not
offer it, only the migration of section 7 uses it. Its source name is `bundled`. Proxer never installs from it by itself, apart from the migration of section 7: it is
what the catalog shows when a source cannot be reached and has no cached index.

## 7. Existing workspaces

Up to 0.12 the modules shipped inside Proxer (`backend/proxer/modules/`) and five images were
seeded into the workspace. With the hub they are gone from the package: `load_modules()` reads the
workspace only, a new workspace starts with no modules, no images, an empty baseline and no default
image, and the first login offers the base setup and an image.

A workspace from 0.12 or older is migrated once on start (`Store.migrate_hub()`), without network,
from the bundled snapshot, in one commit. It runs after the older migrations that change which modules
the workspace names (the split of `base` and `router`) and before the one that reads the modules (the
names of secret inputs):

1. **Used modules are copied.** Every module id named by a machine (`vms/*.yaml`), a physical host
   (`hosts/*.yaml`), the baseline, a job definition or an image's `vm_defaults`, that is in the
   snapshot and has no folder `modules/<id>/` in the workspace, is unpacked into `modules/<id>/`
   unchanged and recorded in the lock (`source: bundled`, the snapshot's version and tree hash).
   Modules nobody uses are not copied; they are in the hub.
2. **Overrides stay.** A folder `modules/<id>/` that exists is not touched. When its id is in the
   snapshot it is recorded in the lock with the snapshot's version and tree hash, so it shows as
   `modified` (or `hub` when it happens to be identical). Other ids stay `own`.
3. **Images stay.** Every `images/<id>.yaml` is kept as it is; one whose id is in the snapshot is
   recorded in the lock with the snapshot's version and definition hash.
4. **Baseline and default image stay.** A workspace without `baseline.yaml`, or with one that has no
   `modules` key, gets the seven modules it had by default until now written out (they are copied by
   rule 1); `default_image` in `proxer.yaml` is written out the same way when it was left to the old
   default.
5. **Once.** The marker `.proxer/hub-migrated` says that the migration ran; a new workspace gets the
   marker when it is created. `hub.lock.yaml` is not the sign: a Proxer that already had the hub but
   still carried the modules may have written it before the migration. Lock entries that exist are
   kept, the migration only adds the missing ones.
6. **Approvals go on.** An approval to use a secret (Secrets > Approvals) that was given to a module
   while it was part of Proxer holds for its copy, as long as the copy is the one of the snapshot.
   Withdrawn approvals stay withdrawn.
7. **A module that cannot be copied** (a damaged snapshot) is logged, the rest is done, and the next
   start tries again; the marker is written when nothing failed.

The marker is runtime state, not part of git. A workspace that arrives without `.proxer/` (a clone of
its git remote on a new installation) is migrated again, which changes nothing but two things: a
module it names and does not have is copied from the snapshot, and a module with an id of the
snapshot and no lock entry is recorded as coming from it.

What an existing installation does must not change by the upgrade.

Features that need a certain module say so and offer its install in place instead of assuming it:
data disks (`disks`), certificates on a machine (`ssl`), the application import of a physical host
(`compose-app` and the modules of its package map).
