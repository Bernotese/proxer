# Apps

A module sets up one thing on a machine. An **app** is a finished application on a machine, made of modules: it asks a
few questions, generates the passwords and knows which modules run with which values.

What an app is made from is its **template**. Templates come from the [hub](https://bernotese.github.io/proxer-hub/app-sets/)
or are written in the workspace, and one template can be used for several apps. Both are on the page **Apps**
([user guide](user-guide.md#apps-finished-applications)), in the API and in MCP. A template of your own is written as files or
through the API; there is no page for that yet.

The web UI says *app* for both. Files, routes and tools call the template `app-set` or `set`.

## From the hub to a running app

1. `POST /api/hub/app-sets/paperless-ngx/install` (or `proxer hub install --app-set paperless-ngx`) writes the template to
   `sets/paperless-ngx/<version>/`. `GET /api/hub/app-sets/paperless-ngx` shows it first, with its files, questions and
   containers.
2. `POST /api/survey`, then `POST /api/apps/offers`: what is there already that the app can use.
3. `POST /api/apps/preview`, `POST /api/apps`: check and save the app. Missing modules come from the hub.
4. The run `app-install`.

A newer version in the hub is installed next to the one you have. The apps stay where they are until each is saved with
the new version. A version nobody uses is removed with `DELETE /api/app-sets/<id>?version=`. The module descriptions,
checksums and archive rules of [hub.md](hub.md) apply to templates too.

## The app

```yaml
# apps/paperless.yaml
id: paperless           # = file name; also the name of its module copies (compose-app@paperless)
set: paperless
version: 1.0.0          # stays until somebody moves the app to another version
machine: docker01       # VM, container or physical host; fixed
values: {port: 8000, documents: /data/paperless}    # answers to the questions of the template
```

A template that needs a database adds where it is, see [What is there already](#what-is-there-already).

This file is all there is. The modules are worked out from the template and the answers on every run, the way the modules
of the baseline are, and are written nowhere. They run in every configure, check and drift check of the machine.

- **The app's own modules** run as copies named after the app, so two apps with `compose-app` fit on one machine.
- **Shared modules** such as `docker` belong to the machine. Saving an app adds the missing ones to the machine's own
  list, with the template's values; one that is there keeps its values. Removing the app leaves them.

| Step | API | What happens |
|---|---|---|
| Look | `POST /api/apps/preview` | Modules with their steps, what comes from the hub, containers and their risks, secrets, and everything that is wrong. Changes nothing |
| Save | `POST /api/apps` `{app}` | Installs missing modules from the hub, then one commit: `apps/<id>.yaml` and the machine's shared modules |
| Install | run `app-install`, target = app id | The app's modules and those they need. The machine's other modules do not run |
| Change | `PUT /api/apps/<id>`, then `app-install` | New answers, or another `version` of the template |
| Update | `PUT /api/apps/<id>` with the new `version`, then `app-install` | See [Updates](#updates) |
| Remove | run `app-remove`, target = app id | The `remove` steps of the app's own modules, then its file goes |
| Forget | `DELETE /api/apps/<id>` | Only the file goes. What the app set up keeps running |

**With a new machine.** `POST /api/apps` (and `.../preview`, `.../offers`) take `new_machine`, the spec of a machine that does
not exist yet; the app names it as its `machine`. Both files are one commit. `app-install` then creates the machine (and
builds its image first when needed), sets up its baseline and its own modules, and installs the app. When the machine cannot
be made, the app is not installed and the run says why.

**Removing an app deletes no data.** Its folders and volumes stay, and so do the passwords Proxer generated for it
(`inputs/_app.<id>/...` in the secret store), because the data may need them: an app with the same id gets them again.
Secrets a person typed in are deleted. A removal that fails leaves the app in the workspace and can be repeated.

### Take over what runs already

A machine that has a module of the app in its own list, for example `gitlab-ce` from the time before there was an app for
it, can hand it to a new app. Nothing is installed again. Only a new app can do this, and only on the machine it is for.

- **The preview says what moves** (`takes_over`): the modules, the answers read from their values (`values`), and what
  becomes of each secret. A password the app would generate stays the one in use.
- **`changes` are values that become others.** Those in `confirm` were set by hand and the app has no question for them:
  each needs a yes, or nothing is saved. A default nobody chose is shown and needs none.
- **Saving is one commit**: the modules leave the machine's list, the app has them, the secrets move along. When a step
  fails, everything is as before. On the machine nothing changes until the next `app-install`.
- **A part that can be switched off** is on when the machine has its module. Answer no, and it stays in the machine's list.
- A module of the baseline and one another app has cannot be taken over. Shared modules such as `docker` stay with the
  machine.

`POST /api/apps` with `take_over_modules: true` and `drop_values: [<names from confirm>]`; without it the answer is 409.

### Parts that can be switched off

A template can make a module depend on an answer (`when`, see [The template](#the-template)): a router with or without its
DHCP server. Change the answer and run `app-install`:

- **Switched on**, the module is set up like the others.
- **Switched off**, its `remove` steps run first, with the inputs it was set up with. Then the modules of the app run and put
  back what they shared with it. What the steps leave, usually the data, stays.
- **The preview says so before** (`state: remove`, and a warning). A module without `remove` steps is only no longer looked
  after: what it set up stays on the machine, and the preview says that too.
- **It is refused** while another module on the machine needs the one that would go (`requires`).
- **Nothing is forgotten.** `switched_off` in `GET /api/apps` names what is off and still on the machine. It stays in that
  list when a removal fails, and until an `app-install` has taken it off; a rollout or `configure` leaves it and says so in the log.
  `app-remove` takes it along.
- A module the machine or the baseline has in its own list as well stays there: it is theirs. Shared modules are never taken off.

For a token whose [deletions need approval](user-guide.md#deletions-that-need-your-approval), such an `app-install` waits for it.
The option `delete: false` leaves on the machine what is switched off, and then nothing waits.

### Updates

`update` in `GET /api/apps` names a newer version of the template in the workspace, `running` the one that is installed. Save
the app with the new version, read the preview, then run `app-install`. Changing an image in a template of your own is an
update too.

- **An image can be ahead of the template.** `images: {ghcr.io/example/notes: v1.2.0}` in the app's file raises the version of
  that image for this app. The [Updates page](user-guide.md#take-over-a-newer-image-version) writes it. An entry counts
  only while it is newer than what the template says, so a template that caught up wins. Then it is an update like any other.
- **A backup comes first.** The run backs up the app's machines with Proxmox, like `vm-backup`, the one with its database
  too. No backup, no update: without a backup storage, or when the backup fails, nothing changes. The option
  `backup: false` goes without one. A physical host needs it, because Proxmox cannot back that up. The backup goes to the
  storage of the one connected backup server; with two of them the run cannot choose and stops
  ([what needs what](user-guide.md#what-needs-what)).
- **Only `app-install` updates.** A rollout or `configure` of the machine leaves an app whose update waits as it is and
  says so in the log.
- **The backup holds whole machines.** Restoring one also takes back everything else on it. Data on a NAS is not part of
  it; the preview names it.
- **When the update fails**, the log says how to go back ([restore](user-guide.md#restore-a-machine) the machines, save the app
  with the version before). Proxer does not restore anything by itself. Repeating the run
  within a day keeps the backup from before the update and makes no second one.
- **The database keeps its major version.** An update that would start PostgreSQL 18 on data of PostgreSQL 17 is refused:
  the server could not read it. The same holds for MariaDB, MySQL and MongoDB, up and down. Proxer reads the version
  from the tag of the image; one without a version in its tag is not noticed.

### Does it answer?

An app is set up when it answers, not when its containers have started. `app-install` ends with the
[service checks](modules.md#service-checks) of the app and fails when one of them does; Proxer asks them again every few
minutes. `status` in `GET /api/apps` sums them up, `checks` has each one with its reason. There are three kinds, in the
order of the way a request takes:

1. **The modules' own**, for example whether all containers of the compose file run and the page answers on the machine.
2. **The template's own** (`checks` in `set.yaml`), for example a page only a working application delivers.
3. **`Address`**, for an app with a DNS name and a proxy: does the name answer through the proxy? It is asked on the app's
   machine and goes straight to the proxy, so it says nothing about DNS. The certificate is checked too when Proxer
   issued it.

So when only the third one fails, the application is fine and the proxy is the place to look.

```yaml
# in set.yaml
checks:
  - {name: Login page, http: "http://127.0.0.1:{{ values.port }}/login", expect: 200, contains: Sign in}
  - {name: Mail, tcp: "{{ values.mail_port }}", when: values.mail}
```

The format is that of a module, with what the template's files know, but without `loop`, `command` and secrets.

The modules of an app build on each other, so its runs stop at the first one that fails. The log has the reason, and
the run can be repeated.

An app whose template is missing or broken has no modules. The machine's other modules run as usual, and the run, the
machine and `GET /api/apps` say what is wrong.

## What is there already

Before an app is set up, Proxer can look for what it could use. `POST /api/survey` asks the machines over SSH and only
reads: Docker and its free space, database servers with version and extensions, installed or in a container, disks and
mounted shares. It asks every running VM and LXC container Proxer manages, and a physical host only when the request
names it. Nothing asks by itself, and no password leaves a machine.

`POST /api/apps/offers` `{set, version, machine}` then says what fits, the suggestion first. What does not fit is listed
too, with the reason.

**The database.** The template says what is possible, the app which one it uses:

```yaml
# in apps/<id>.yaml
needs:
  database: {use: existing, machine: db01, engine: postgresql, port: 5432}
```

| `use` | What happens |
|---|---|
| `bundled` | A container of the app |
| `existing` | A server Proxer has found gets a database and a user for this app, both named after the app. Its other databases are not touched. `container` names the container when the server is in one; its port has to be published |
| `new` | The module `postgresql`, `mariadb` or `mysql` sets a server up on `machine` (default: the app's), then as above. Other apps can use it afterwards |

The choice is fixed with the first save, because Proxer does not move data. The app gets a module of its own for it,
`postgresql-database` or `mysql-database`, on the machine of the server; `app-install` runs that one first.
Nobody has to pick these two: the lists of modules and the hub leave them out, and the pages of `postgresql`, `mariadb`
and `mysql` say what they do.

A server that answers on its own machine only has to listen on the network for the app. The preview says so. The server
restarts once. PostgreSQL then lets the app's user in from the address of the app's machine only, or, when both are
on one machine, from the networks of that machine. MariaDB and MySQL do the same with the user's host; for an app
on the same machine it is `%`, because the address of a container is not known before. A firewall on the machine has to
be opened by hand.

Removing the app keeps its database and locks the user.

**Storage.** A question of type `storage` is answered with a folder of the machine (`/data/paperless`), with an NFS share
of a NAS connection (`nas:<connection>:/mnt/tank/documents`), or with nothing: then the folder is
`/opt/stacks/<app>/<question>`. For a share, Proxer mounts it with the module `nfs` under `/mnt/<app>/<question>`. The share
has to be open to the machine already, and the user the app runs as needs write access on the NAS.

**Docker** that comes from the distribution (`docker.io`) is replaced with Docker's own packages when an app brings the
module `docker` to a machine. Images, volumes and containers stay; the preview says so.

## The address of an app

An app whose template says what it publishes can have a DNS name, with a record on a DNS connection, a host on a proxy
connection and a certificate. All of it is optional; without it the app is at the address and port of its machine.

```yaml
# in apps/<id>.yaml
address: {name: docs.example.com, dns: cloudflare, proxy: npm, certificate: certs/wildcard}
```

| Key | Meaning |
|---|---|
| `name` | The full DNS name |
| `dns` | The DNS connection that gets the record. Empty: Proxer makes none, for example because a wildcard record covers the name |
| `proxy` | The proxy connection that gets a host for the name. Empty: the name leads to the machine, and the port stays in the URL |
| `certificate` | A certificate of the secret store, `npm:<id or name>` for one the proxy has, or `new`: Proxer writes a [certificate definition](user-guide.md) with the app's id and issues it over the DNS connection. Empty: plain HTTP. With one, the proxy sends HTTP on to HTTPS |
| `target` | Where the record points instead of to the proxy (or the machine): an address or another name. Needed when the proxy is reached from outside through another address |
| `access_list` | An access list of the proxy, by its name |

`POST /api/apps/offers` with a `name` shows what there is for it: the zones it fits and their records, a proxy host that has
it already, certificates that cover it (a wildcard covers one level) and the connections that can prove it for a new
one. The preview asks the connections too and says for the record and the host whether they are missing, right,
different or in the way.

- `app-install` sets the address up last: certificate, proxy host, DNS record. It changes only what belongs to this app;
  other differences on the connections wait for `dns-apply` and `proxy-apply`.
- **What Proxer did not create stays as it is.** A record or proxy host with the same name is a conflict and the run
  fails. Saving the app with `take_over: true` makes it Proxer's own, and the next run changes it. An access list it
  has is kept. A proxy host that serves other names too is not taken over this way.
- Another name, or none: the next `app-install` removes the old record and host, once the new ones work. `app-remove` removes both first. A
  certificate definition stays and is renewed until you delete it.
- A renewed certificate is brought to the proxy by the run that renews it.
- The entries belong to the app: they are in no job and in no list of a connection, and a job step cannot want the same name. An app whose template does not load keeps its address.
- After `DELETE /api/apps/<id>` nobody wants the record and the host any more: the next `dns-apply` and `proxy-apply`
  remove them.
- Accounts limited to some machines cannot give an app an address or change it.

## The template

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
  documents: {type: storage, label: Where the documents live}
needs:
  database: {engine: postgresql, options: [bundled, existing, new], default: bundled, min_version: "14"}
publish: {port: "{{ values.port }}", max_upload_mb: 0}
secrets:
  secret_key: {length: 64}

modules:
  - {id: docker, shared: true}
  - id: compose-app
    inputs:
      compose: {template: compose.yaml}
      env: |
        DB_PASSWORD={{ needs.database.password }}
        SECRET_KEY={{ secrets.secret_key }}
        MAIL_PASSWORD={{ values.mail_password }}
        PAPERLESS_URL={{ address.url }}
```

| Key | Meaning |
|---|---|
| `id`, `version` | Folder names. The id has up to 32 lowercase letters, digits and dashes, the version is `MAJOR.MINOR.PATCH` |
| `name`, `description`, `notes`, `category`, `icon`, `homepage`, `min_proxer` | As in a module |
| `ask` | The questions, written like the inputs of a module ([modules.md](modules.md#inputs)): type, label, default, `required`, limits, `pattern`. Also `storage`: in templates it is the folder |
| `needs.database` | `engine` (one or a list), `options` out of `bundled`, `existing`, `new`, `default`, `min_version`, `max_version` (`17` allows 17.x; with several engines `{postgresql: 14, mariadb: "10.5"}`), `extensions` of PostgreSQL. Without it the app has no database Proxer knows of |
| `publish` | What people open: `port` on the machine (a number or a template with `values`), `scheme` (`http`), and for a proxy `websockets`, `max_upload_mb` (0 = no limit), `timeout_seconds`. Without it an app of the template has no address |
| `secrets` | Generated once per app on the first run, never asked: `length` (32), `charset` (`alnum`) |
| `machine` | A suggestion: `cores`, `memory_mb`, `root_gb` |
| `checks` | What proves that the application answers, see [Does it answer?](#does-it-answer) |
| `modules` | `id`, `inputs`, `shared: true` for a module of the machine, `once: true` for an own module that cannot be there several times (it has no `instances`), `when: <expression>` for one that is only there with a certain answer, like `values.dhcp` ([Parts that can be switched off](#parts-that-can-be-switched-off)). It cannot depend on a secret, and one own module has to be there always |

**Values.** A string in `inputs` is a template with `app.id`, `app.name`, `app.machine`, `values.<question>` and
`secrets.<key>`, and the filters of modules. `{template: <file>}` is a file of the template filled in the same way,
`{file: <file>}` one taken as it is. A secret appears as a reference, so it reaches neither git nor the preview.

**The address in templates** is `address` with `url` (what people type, also without a DNS name), `host` and `name` (empty
without one). It is there when the template has `publish`.

**The database in templates** is `needs.database` with `use`, `engine`, `host`, `port`, `name`, `user` and `password`. With
`bundled` the compose file starts it as a service named `database`, which is then the `host`:

```yaml
services:
  app:
    environment: {DB_HOST: "{{ needs.database.host }}", DB_PORT: "{{ needs.database.port }}"}
{% if needs.database.use == 'bundled' %}
  database:
    image: postgres:17.6
{% endif %}
```

**What a template cannot do.** It holds no commands: those are in modules, which you can read before you install them. It
cannot name a secret of the store, and an app may use only its own secrets. Somebody who answers a question with
`vault:<name>` or `${secret:<name>}` needs read access to that secret.

**Risks of a compose file.** The preview lists the containers it starts and marks privileged ones, those that control
Docker or reach folders of the system, extra rights, and images without a fixed version. It looks for the usual cases
and is no proof that a container is harmless.

**Versions.** An app stays on its version until it is saved with another one; `update` in `GET /api/apps` names a newer
one in the workspace. Changing a template without raising its version changes the apps on it with their next run. When a new
version drops a module, what that module set up stays on the machine; the preview says so.

## Make a template of your own

**From a compose file.** `POST /api/app-sets/draft` `{id, name, compose, env}` turns one into a template. **From an app that
runs already:** the same with `{id, machine, app}`; `POST /api/app-sets/running` `{machine}` lists what runs in Docker
there, compose projects and single containers. Both read only and save nothing.

| In the compose file | In the draft |
|---|---|
| Published port | A question; the web port also becomes `publish` |
| Folder of the machine | A question of type `storage`. System paths such as `/etc/localtime` stay |
| Password, key, token | A secret Proxer generates. One that another service issued (mail, API keys) is a question of type `secret` |
| PostgreSQL, MariaDB, MySQL | `needs.database`, with everything that talks to it. The official images also get `existing` and `new` |
| The app's own URL or name | `address` |
| Time zone, user ID, mail address, addresses of your network | A question |
| Container names, Traefik labels, external networks | Gone |

`variables` in the answer says for each variable what became of it. Send the names back in `ask` to make more of them
questions, or in `keep` to leave them as they are. `notes` lists what needs a look, for example an image without a fixed
version. Passwords of the compose file are not in the draft.

It is a draft: a compose file does not say everything. Read it, fill in description and category, save it with
`PUT /api/app-sets/{id}` and try it with an app. An app of the template starts empty; the data of the one that runs is not
copied. A compose file that builds its image, or is made of several files, cannot be used; the output of
`docker compose config` can.

**Give it to others.** `GET /api/app-sets/{id}/share` shows the template the way others would get it. Private addresses, DNS
names Proxer knows from your apps, certificates and connections, and mail addresses are replaced with examples
(`changes`). `check` names lines you should read, such as a machine's name or something that looks like a password. A value
of the secret store in a file is a `problem`, and nothing is given out until it is gone. **Proxer cannot know everything that
is private: read the files.**

- **Another Proxer:** `GET /api/app-sets/{id}/archive` is a `.tar.gz` for *Upload archive* under *Apps > Add app* there.
- **The public hub:** `POST /api/app-sets/{id}/submit` `{digest, token_secret}` opens a pull request on GitHub, where
  the hub checks it. `digest` comes from `share`, so nothing goes out that was not shown. `token_secret` names an entry of
  the secret store with a GitHub token; it has to be a
  [classic one](https://github.com/settings/tokens/new?scopes=public_repo&description=Proxer) with the scope
  `public_repo`, because the others cannot open pull requests in repositories of somebody else. Without write access
  to the hub Proxer makes a fork in your account first. The pull request is public under your GitHub name. Only
  admins can submit.

What the hub expects of a template is in its [README](https://github.com/Bernotese/proxer-hub#contributing-an-app-set)
and, step by step, in its [AGENTS.md](https://github.com/Bernotese/proxer-hub/blob/main/AGENTS.md).

## Routes

| Method | Route | |
|---|---|---|
| GET | `/api/hub/app-sets/{id}[?version=]` | one version of the hub before it is installed |
| POST | `/api/hub/app-sets/{id}/install` `{version?, replace?}` | write it into the workspace; 409 when it is there |
| GET | `/api/app-sets`, `/api/app-sets/{id}[?version=]` | every version with the apps on it; one with questions and files |
| POST | `/api/app-sets/check` `{yaml \| spec, files}` | is it written correctly; saves nothing. A key of a question that nothing reads is in `warnings` |
| PUT | `/api/app-sets/{id}[?create=true]` | the same body; writes the version named in it |
| DELETE | `/api/app-sets/{id}?version=` | 409 while an app uses it |
| POST | `/api/app-sets/running` `{machine}` | what runs in Docker on a machine |
| POST | `/api/app-sets/draft` `{id, name, compose, env \| machine, app, ask, keep}` | a template made from it; saves nothing |
| GET | `/api/app-sets/{id}/share[?version=]` | what others would get: `files`, `changes`, `check`, `problems`, `digest` |
| GET | `/api/app-sets/{id}/archive[?version=]` | the same as a `.tar.gz`; `POST /api/hub/upload` takes it |
| POST | `/api/app-sets/{id}/submit` `{version?, digest, token_secret, repository?, text?}` | pull request to the hub; admins |

Schemas: `GET /api/schema/app`, `GET /api/schema/app-set`.
