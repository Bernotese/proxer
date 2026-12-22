# App sets and apps

A module sets up one thing on a machine. An **app set** combines modules into a finished application: it asks a few
questions, generates the passwords and says which modules run with which values. An **app** is one installation of a
set on a machine.

Status: sets live in the workspace and are written there through the API or MCP. The hub does not offer any yet, and
there is no page for them in the UI. The sets of the hub's index today (`base`, `router`) are something else: plain
lists of modules.

## The app

```yaml
# apps/paperless.yaml
id: paperless           # = file name; also the name of its module copies (compose-app@paperless)
set: paperless
version: 1.0.0          # stays until somebody moves the app to another version
machine: docker01       # VM, container or physical host; fixed
values: {address: docs.example.com, port: 8000}     # answers to the questions of the set
```

This file is all there is. The modules are worked out from the set and the answers on every run, the way the modules
of the baseline are, and are written nowhere. They run in every configure, check and drift check of the machine.

- **The app's own modules** run as copies named after the app, so two apps with `compose-app` fit on one machine.
- **Shared modules** such as `docker` belong to the machine. Saving an app adds the missing ones to the machine's own
  list, with the set's values; one that is there keeps its values. Removing the app leaves them.

| Step | API | What happens |
|---|---|---|
| Look | `POST /api/apps/preview` | Modules with their steps, what comes from the hub, containers and their risks, secrets, and everything that is wrong. Changes nothing |
| Save | `POST /api/apps` `{app}` | Installs missing modules from the hub, then one commit: `apps/<id>.yaml` and the machine's shared modules |
| Install | run `app-install`, target = app id | The app's modules and those they need. The machine's other modules do not run |
| Change | `PUT /api/apps/<id>`, then `app-install` | New answers, or another `version` of the set |
| Remove | run `app-remove`, target = app id | The `remove` steps of the app's own modules, then its file goes |
| Forget | `DELETE /api/apps/<id>` | Only the file goes. What the app set up keeps running |

**Removing an app deletes no data.** Its folders and volumes stay, and so do the passwords Proxer generated for it
(`inputs/_app.<id>/...` in the secret store), because the data may need them: an app with the same id gets them again.
Secrets a person typed in are deleted. A removal that fails leaves the app in the workspace and can be repeated.

An app whose set is missing or broken has no modules. The machine's other modules run as usual, and the run, the
machine and `GET /api/apps` say what is wrong.

## The set

A folder `sets/<id>/<version>/` with `set.yaml` and the files it uses, side by side.

```yaml
id: paperless
name: Paperless-ngx
version: 1.0.0
category: Documents
machine: {cores: 2, memory_mb: 4096, root_gb: 32}   # what a new machine for it should have

ask:
  port: {type: int, default: 8000, min: 1, max: 65535, label: Port}
  mail_password: {type: secret, label: Password of the mailbox}
secrets:
  db_password: {length: 40}

modules:
  - {id: docker, shared: true}
  - id: compose-app
    inputs:
      compose: {template: compose.yaml}
      env: |
        DB_PASSWORD={{ secrets.db_password }}
        MAIL_PASSWORD={{ values.mail_password }}
```

| Key | Meaning |
|---|---|
| `id`, `version` | Folder names. The id has up to 32 lowercase letters, digits and dashes, the version is `MAJOR.MINOR.PATCH` |
| `name`, `description`, `notes`, `category`, `icon`, `homepage`, `min_proxer` | As in a module |
| `ask` | The questions, written like the inputs of a module ([modules.md](modules.md#inputs)): type, label, default, `required`, limits, `pattern` |
| `secrets` | Generated once per app on the first run, never asked: `length` (32), `charset` (`alnum`) |
| `machine` | A suggestion: `cores`, `memory_mb`, `root_gb` |
| `modules` | `id`, `inputs`, `shared: true` for a module of the machine, `once: true` for an own module that cannot be there several times (it has no `instances`) |

**Values.** A string in `inputs` is a template with `app.id`, `app.name`, `app.machine`, `values.<question>` and
`secrets.<key>`, and the filters of modules. `{template: <file>}` is a file of the set filled in the same way,
`{file: <file>}` one taken as it is. A secret appears as a reference, so it reaches neither git nor the preview.

**What a set cannot do.** It holds no commands: those are in modules, which you can read before you install them. It
cannot name a secret of the store, and an app may use only its own secrets. Somebody who answers a question with
`vault:<name>` or `${secret:<name>}` needs read access to that secret.

**Risks of a compose file.** The preview lists the containers it starts and marks privileged ones, those that control
Docker or reach folders of the system, extra rights, and images without a fixed version. It looks for the usual cases
and is no proof that a container is harmless.

**Versions.** An app stays on its version until it is saved with another one; `update` in `GET /api/apps` names a newer
one in the workspace. Changing a set without raising its version changes the apps on it with their next run. When a new
version drops a module, what that module set up stays on the machine; the preview says so.

| Method | Route | |
|---|---|---|
| GET | `/api/app-sets`, `/api/app-sets/{id}[?version=]` | every version with the apps on it; one with questions and files |
| POST | `/api/app-sets/check` `{yaml \| spec, files}` | is it written correctly; saves nothing |
| PUT | `/api/app-sets/{id}[?create=true]` | the same body; writes the version named in it |
| DELETE | `/api/app-sets/{id}?version=` | 409 while an app uses it |

Schemas: `GET /api/schema/app`, `GET /api/schema/app-set`.
