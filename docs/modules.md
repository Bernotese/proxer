# Modules

A module configures something inside a guest: install Docker, run a Compose stack, set up
PostgreSQL. It is a folder with one `module.yaml` and, if needed, `templates/` and `files/`.
It works like a small Ansible role, with a fixed vocabulary of ten step types.

```
modules/<id>/
  module.yaml        metadata, inputs, steps, handlers
  templates/*.j2     Jinja2 templates for `template` steps
  files/*            static files for `file` steps with `src` (a `src` must stay inside files/ or templates/: no absolute paths, `..` or symlinks out)
```

Proxer ships no modules itself. Every module is a folder `modules/<id>/` in the workspace: installed
from the hub ([hub.md](hub.md)) or written by you. The official hub has the base setup (`disks`,
`qemu-guest-agent`, `timezone`, `apt`, `unattended-upgrades`, `ssh-hardening`, `journald`), `logrotate`, `remove-snap`,
`sudo`, `users`, `ssh`, `firewall`, `docker`, `compose-app`, `container`, `nginx`, `apache`, `caddy`,
`chrony`, `postgresql`, `mariadb`, `mysql`, `postgresql-database`, `mysql-database`, `database-dumps`, `proxmox-backup-server`, `restic-backup`, `node-exporter`,
`postgres-exporter`, `mysql-exporter`, `cadvisor`, `prometheus`, `grafana`, the router modules (`router`,
`dhcp-server`, `dns-forwarder`, `router-firewall`, `port-forward`), `nfs`, `ssl`, `motd`, `zsh`, the coding agents
(`claude-code`, `codex`, `docker-sandboxes`, `hermes-agent`, `ai-projects`), `gitlab-ce`, `gitlab-runner` (the user
guide's "Modules of the hub" table says what each does). The easiest way to write or change one is the
module editor in the UI (Modules → New module, or Edit); it writes the same files. A module from the
hub that you change stays yours: the hub shows it as modified and asks before an update replaces it.

Modules listed in `baseline.yaml` run on every machine before its own modules (see the user guide,
"Baseline").

Targets: Debian and Ubuntu (apt, systemd). Steps run as root (through `sudo -n` when the SSH
user is not root).

## How a run works

1. Proxer connects over SSH, waits for `cloud-init status --wait`, and gathers **facts**.
2. Modules are ordered: `requires` first, then `order` (lower first), then the order on the VM.
3. Every step is rendered (Jinja2), then **checked**. If the guest already matches, the step is
   `ok`. If not, the step is **fixed** and reported as `changed`, with what differed.
4. A failed step stops that module (`failed`); the other modules still run.
5. Handlers that were notified by a changed step run once each at the end of the module.
6. After the last module, the [service checks](#service-checks) of every module that was applied run: does the
   service really answer? A check that does not succeed in time makes its module `failed`.

In **check mode** (job `check`, and guest drift checks) nothing is fixed: a differing step is
reported as `drift`. Steps without a real check are left out of drift reports: plain
`command` steps without `creates`/`unless`/`onlyif`, and `service` steps with
`state: restarted|reloaded`.

Step results are `ok`, `changed`, `drift`, `failed` or `skipped` and show up per VM, module
and step in the job view.

## module.yaml reference

```yaml
id: myapp                 # must equal the folder name
name: My app              # shown in the UI
description: One line about what it does.
notes: |                  # optional longer text for the module page; blank line = new paragraph
  What it sets up and what to watch out for.
category: Web             # groups modules in the UI
icon: globe               # optional: server, box, layers, globe, database, activity, shield, terminal, ...
homepage: https://example.org
version: 1.0.0            # MAJOR.MINOR.PATCH (a whole number from older modules is still read)
min_proxer: 0.13.0        # optional: the oldest Proxer version the module works with
os: [ubuntu, debian]      # facts.os_id must be one of these, else the module is skipped
requires: [docker]        # run after these (they must be on the same VM; a warning otherwise)
conflicts: [apache]       # must not be on the same VM (a warning in the plan and the editor)
order: 50                 # lower runs first (the base setup is 0 to 2, firewall 5, docker 10)
ports:                    # informational, shown in the UI
  - {port: 8080, proto: tcp, label: Web UI}
inputs: {}                # see below
steps: []                 # see below
handlers: {}              # name -> one step
checks: []                # does it really answer? see "Service checks"
instances: ""             # optional: the input that tells several copies apart, see "Several copies on one machine"
remove: []                # optional: the steps that take it off a machine again, see "Removal"
```

### Inputs

```yaml
inputs:
  port:     {type: int, default: 8080, label: Port}
  domain:   {type: string, default: "", label: Domain, help: "e.g. app.lab"}
  users:    {type: list, default: [proxer], label: Users}
  debug:    {type: bool, default: false, label: Debug logging}
  config:   {type: text, default: "", label: Extra config}      # multi-line text area
  edition:  {type: choice, options: [community, pro], default: community}
  password: {type: secret, label: Admin password, required: true}
```

Types: `string`, `text`, `int`, `bool`, `list`, `choice`, `secret`. Values set on the VM
override defaults.

Validation (checked when a VM or the baseline is saved, and again before a run):

```yaml
  port:   {type: int, default: 8080, min: 1024, max: 65535}
  name:   {type: string, default: app, pattern: "[a-z0-9][a-z0-9_-]*", max: 63}   # full match; max = length
  ports:  {type: list, default: [], pattern: "[0-9]+/(tcp|udp)"}                 # every element must match
  host:   {type: string, default: "", placeholder: app.lab}
  mounts: {type: text, default: "", pattern: "\\S+:/\\S*\\s+/\\S+"}            # text: every line must match
```

For `text` inputs the pattern is checked per line; empty lines and lines starting with `#` are
skipped (use the `lines` filter below to read them the same way).

`required: true` makes an empty value an error (secrets: at run time, since they are stored
separately). Values that are Jinja expressions are checked when they are rendered. Input keys
must be lowercase letters, digits and `_`. A `list` given as text is split on commas and newlines. **Secret** inputs
are never written into `vms/*.yaml`: the API moves them into the secret store (encrypted, entry
`inputs/<vm>/<module id>/<key>`, the baseline's under `inputs/_baseline/`) and passes them to the module at
run time. Leaving a secret empty in the UI keeps the stored one. A secret input may instead **reference**
a vault entry: the value `vault:<name>` (for example `vault:db/main`) stays in the spec (it is not a
secret) and is read from the vault when the job runs; a missing entry fails the module with its name.
A secret input cannot have a `default` (module files are in git; use `secret('name', generate=True)`
instead), and a secret value needs at least 6 characters, so it can be masked in logs. A machine only
gets the stored secrets of modules that run on it: baseline secrets go to modules that come from the
baseline, never to a machine that opted out, is excluded, or has the module itself. Values for inputs a
module does not have are dropped when the machine is saved.

### Steps

Each step is a mapping with exactly one step type plus optional common keys:

| Key | Meaning |
|---|---|
| `name` | Label in logs and the UI (default: type and main parameter) |
| `when` | Jinja expression; the step is skipped when it is false, e.g. `when: inputs.listen_all` |
| `notify` | Handler name (or list) to run at the end of the module if this step changed something |
| `loop` | List (or an expression giving one); the step runs once per element as `item` |
| `register` | Name; `registered.<name>` is true in later steps when this step changed something |

#### Step types

| Type | Parameters | Check / fix |
|---|---|---|
| `package` | `name` (string or list), `state: present\|absent`, `update: true` | dpkg status; `apt-get install/remove` (apt lists refreshed if older than 1 h) |
| `apt_repo` | `name`, `uri`, `key_url`, `suites`, `components: [main]`, `arch` | key in `/etc/apt/keyrings/<name>.asc` and a deb822 `/etc/apt/sources.list.d/<name>.sources`; then `apt-get update` |
| `file` | `dest` (or `path`), `content` or `src` (from `files/`), `owner: root`, `group: root`, `mode: "0644"`, `state: present\|absent` | sha256, owner and mode; shows a diff of the content |
| `template` | `src` (from `templates/`), `dest`, `owner`, `group`, `mode` | like `file`, the content is the rendered template |
| `directory` | `path`, `owner: root`, `group: root`, `mode: "0755"` | exists with owner and mode |
| `line` | `path`, `line`, `regexp`, `state: present\|absent` | the exact line is present (and nothing else matches `regexp`), or absent |
| `download` | `url`, `dest`, `sha256`, `owner`, `group`, `mode` | file exists (with that checksum); `curl`, verify, move into place |
| `service` | `name`, `state: started\|stopped\|restarted\|reloaded`, `enabled`, `daemon_reload` | `systemctl is-active` / `is-enabled`; restarted/reloaded always act |
| `user` | `name`, `groups` (added, never removed), `shell`, `home`, `system` | `id`, `getent`; `useradd` / `usermod -aG` |
| `command` | `cmd`, `creates`, `unless`, `onlyif`, `chdir`, `env` | runs `cmd` with bash only when `creates` is missing, `unless` fails or `onlyif` succeeds; without a guard it runs every time |

A `mode` works with and without quotes: `mode: 0644` means the same as `mode: "0644"`.

Always give a `command` a guard. That keeps runs idempotent and drift reports meaningful.

The checks of a module go to the guest together, in one SSH call where possible, each in a bash of its own. So a guard
(`unless`, `onlyif`) must only look and never change anything: in a check run it is asked even when a step before it
would change something. When modules are applied, a guard is asked after the steps before it are done, as you would
expect, and after every change the following checks are asked again. A check that takes longer than a minute is stopped
and then asked once more by itself.

### Templates and values

Every string in a step is a Jinja2 template. Undefined names are errors (typos do not pass
silently). A value that is a single expression keeps its type, so
`name: "{{ ['git'] + inputs.packages }}"` is a list and `when`-style booleans stay booleans.

Context:

| Name | What |
|---|---|
| `inputs` | This module's inputs with defaults applied |
| `vm` | The machine's spec (`vm.kind`: `vm`, `container` or `host`, so a step can skip a container with `when: "vm.kind != 'container'"`; `vm.name`, `vm.cores`, `vm.tags`, `vm.user`, `vm.ssh_port`, …) plus `vm.address` (where Proxer connects), `vm.networks` (each card with `index`, `bridge`, `vlan`, `mode`, `address`, `gateway`, `mac`; the MAC comes from Proxmox when the spec does not fix one), `vm.network` (= `vm.networks[0]`), `vm.all_modules` (ids of every module of this run, in run order) and `vm.machine_modules` (ids of every module the machine has in its spec, baseline included, also when a job runs only some of them: use it for "is module X on this machine", e.g. `'dns-forwarder' in vm.machine_modules`). For disks: `vm.data_disks` (each data disk with `index`, `slot` like `scsi10`, `device` = its stable path on the guest, `size_gb`, `partitions` = how many) and `vm.filesystems` (every partition of them in order: `disk`, `slot`, `device`, `number`, `size_gb`, `rest` = takes what is left of the disk, `fs`, `mount`, `options`, `label`); both are empty lists on a machine without data disks and on a physical host |
| `facts` | `os_id`, `os_version`, `codename`, `arch`, `hostname`, `cpus`, `memory_mb` and `interfaces` (from `ip -j addr`: `[{name, mac, addresses: ['10.0.0.5/24', …]}]`) from the guest |
| `nic(x)` | Interface name on the guest: `nic(1)` (or `nic('1')`) is the VM's second card, found by its MAC (by position when no MAC is known); a name like `nic('ens19')` is returned as it is. Fails when the card does not exist |
| `nic_address(x)` | That card's IPv4 in CIDR form: the static address from the spec, else the guest's, else `''` |
| `item` | The current element inside a `loop` |
| `registered` | Names set by `register` on steps that changed something |

Function `secret()` reads the secret store (only while a job runs; the preview shows an error):

| Call | Gives |
|---|---|
| `secret('db/main')` | The value of entry `db/main`; the step fails if it does not exist |
| `secret('app/db', generate=True, length=24)` | The value, generated first (letters and digits) and stored if missing. The entry is recorded as created by `job:<id>` |
| `secret('ssh/deploy', generate=True, kind='ssh-key')` | A new ed25519 key pair; the value is the private key, `field='public_key'` the public one |
| `secret('certs/web', field='private_key')` | A named field of an entry (certificates: `private_key`, `chain`) |
| `secret('apps/x', generate=True, env='apps', charset='symbols')` | Generated into the environment `apps` (it must allow jobs) |

Users of a module do not need `secret()`: any input value may contain `${secret:name}`,
`${secret:name#field}` or `${secret:name|generate,length=24,env=apps}`, resolved when the job runs
(see the user guide, "Secrets"). Pattern and length checks of an input apply to the value read,
not to the reference. A job can only read or generate secrets in environments with *jobs* allowed.

Generated secrets keep their value across runs, so a module can create a database password on the
first run and use the same one later. Every value read from the vault during a run is masked in
the job's log and events, like secret inputs. Entry names: lowercase letters, digits and `. _ / -`.

The **Variables** page (Settings & templates view, or `GET /api/variables`) lists the actual
`vm.*` values of each machine and every input value with where it comes from, each with a button
that copies the expression.

Filters: `quote` (shell-quote), `sql` (SQL string literal, `'` doubled), `sql_ident` (SQL identifier:
`` `name` `` for MariaDB, `sql_ident('pg')` gives `"name"` for PostgreSQL), `to_json`, `to_yaml`,
`lines` (non-empty lines of a text input without `#` comments), `words` (split on whitespace),
`regex_escape` (for `line` regexps and `grep -E`), and for addresses `ip_address`, `ip_network`,
`ip_netmask`, `ip_prefix` (`'10.0.0.1/24' | ip_netmask` → `255.255.255.0`) and `nth_host(n)`
(`'10.0.0.1/24' | nth_host(100)` → `10.0.0.100`), plus the Jinja2 built-ins. Use `| quote` for every value that goes into a shell command, and give inputs that
become names a `pattern`.

Templates run in Jinja2's immutable sandbox: they can read `inputs`, `vm`, `facts` and call the filters,
but not reach Python internals (attributes starting with `_`) or change lists and dicts in place
(`list.append` fails; build a new list with `+` instead). One-line inputs (`string`, `list`) never
accept a line break.

A `file` or `template` step whose mode gives no rights to group and others (`0600`, `0400`, ...) or
that sets `sensitive: true` never shows a content diff in job logs or drift reports, and values of
`secret` inputs and of everything read with `secret()` are masked as `••••` in every log line of the VM.

A certificate entry is distributed by the module `ssl` (install it from the hub): its secret inputs `certificate`,
`private_key` and `chain` take `${secret:certs/web}`, `${secret:certs/web#private_key}` and
`${secret:certs/web#chain}`, it writes them to `fullchain_path`, `key_path` (0600) and, if set,
`cert_path` and `chain_path`, and its handler reloads the services in `reload` only when a file
changed. It is also the pattern for your own modules that ship secret files: `file` steps with
`sensitive: true`, content from secret inputs, one handler (user guide, "Certificates").

### How the UI explains your steps

The page of a module, the hub's preview, the module editor and the module list of a machine say what a module does. That
text is read from the steps; there is nothing to write for it, but a few habits make it better:

- **Give every step a `name`** that says what is true afterwards ("Allow SSH"). For a `command` it is the only thing the
  summary can say; the command itself is one click away.
- **Give inputs a `label`.** Conditions and paths are shown with it: `when: inputs.listen_all` becomes *Only if "Listen on
  all interfaces" is on*, `/opt/{{ inputs.name }}/` becomes `/opt/` and a marked *Stack name*. A note in brackets at the end of
  the label is left out there.
- **Prefer the specific step types** to a `command`: the packages, files, services and users of a script are not listed.
  Known from a command are only containers (`docker compose up`, `docker run`), the images of a `compose.yaml` the module
  writes, and the services a handler restarts or reloads.
- A command that can only end with `exit 1` is shown as a **condition**: without it the module stops.
- A condition the UI has no words for is shown as you wrote it. Nothing is guessed, no value of a machine is filled in, and a
  secret is only ever named.

### Handlers

```yaml
handlers:
  reload:
    command: {cmd: nginx -t && systemctl reload nginx}
  restart:
    service: {name: myapp, state: restarted}
```

A handler is one step (same types and keys). It runs once at the end of the module, only when a
step that notified it changed something.

### Service checks

A step says that something is set up; a check says that it **answers**. Checks run on the machine itself, so they
also reach what listens only on `127.0.0.1` or sits behind a firewall, and they change nothing.

```yaml
checks:
  - {name: Web page, http: "http://127.0.0.1:{{ inputs.port }}/login", expect: 200, contains: Sign in}
  - {name: Database port, tcp: 5432}
  - {name: Unit, service: nginx}
  - {name: Accepts connections, command: pg_isready -q}
```

Each check has exactly one type:

| Type | Good when | Options |
|---|---|---|
| `http: URL` | The status is below 400 (redirects are not followed) | `expect`: a status code (`200`), a class (`2xx`), a list of them or `any`; `contains`: text the answer must have; `verify: false`: do not check the TLS certificate; `address`: connect there instead of looking the host name up |
| `tcp: PORT` | The port takes a connection | `host` (default `127.0.0.1`) |
| `service: UNIT` | The systemd unit is active | |
| `command: SHELL` | It ends with exit code 0; otherwise its last line is the reason | |

And these keys, all optional:

| Key | Meaning |
|---|---|
| `name` | What the UI and messages call it; name what a person would miss ("Web page", not "curl") |
| `when`, `loop` | As in steps |
| `timeout` | Seconds for one attempt, 1 to 60 (default 5) |
| `wait` | Seconds a run keeps asking before it calls the service down, 0 to 900 (default 60); raise it for slow starters |
| `isolated` | `false`: it needs another machine or the internet, so a [restore test](user-guide.md#restore-test-does-the-backup-really-work) does not ask it in its copy. An `http` or `tcp` check of another address is left out there anyway |

- Values are templates with `inputs`, `vm` and `facts`, but **without secrets**: a check is stored and shown as it is.
  For a page behind a login, expect the status it gives without one (`expect: [200, 401]`); for "anything but a server
  error", as behind a reverse proxy, `expect: [2xx, 3xx, 4xx]`.
- A `command` runs as root every few minutes: it must only look. Prefer the other types.
- `http` uses curl. Without curl on the machine, plain HTTP still works, HTTPS cannot be asked.
- After the run Proxer keeps the checks as they were rolled out and asks them again every few minutes
  ([user guide](user-guide.md#service-checks-does-it-really-answer)). A change to a module or an input takes effect with
  the next **Roll out software**.
- Check mode (job `check`) and the drift check do not run them.

### Several copies on one machine

A module is on a machine once, unless it names the input that tells its copies apart:

```yaml
instances: name           # a `string` input of this module
inputs:
  name: {type: string, default: app, pattern: "[a-z0-9][a-z0-9_-]*"}
```

The machine then lists the module as often as needed, each with its own `instance`:

```yaml
modules:
  - {id: compose-app, instance: paperless, inputs: {compose: "..."}}
  - {id: compose-app, instance: immich, inputs: {compose: "..."}}
```

- The name of the copy is the default of that input: `inputs.name` is `paperless` in the first one. An `instance` has
  lowercase letters, digits and dashes, at most 32 characters.
- Runs, service checks, drift, secrets and approvals call a copy `<module id>@<instance>`; `id: compose-app@paperless` is
  the short form in a spec. Its secret inputs are stored under `inputs/<vm>/<module id>/<instance>/<key>`.
- An entry without `instance` can stand next to named ones. Two copies with the same value for that input are refused.
- Every path, unit, container or database the module makes must contain the input, otherwise the copies overwrite each
  other. That is why a module without `instances` cannot be listed twice.
- `requires` and `conflicts` name modules, not copies. `vm.all_modules` and `vm.machine_modules` have each id once.

### Removal

`remove` holds the steps that undo the module, in the format of `steps`:

```yaml
remove:
  - name: Stop the service
    service: {name: myapp, state: stopped, enabled: false}
  - name: Unit
    file: {dest: /etc/systemd/system/myapp.service, state: absent}
    notify: daemon-reload
```

The action `module-remove` (*Remove from the machine* in the UI) runs them on the machine and then takes the module out
of its spec, with its stored secret inputs. If a step fails, the spec stays as it is and the run can be repeated, so
write the steps like all others: check first, and fine when it is already gone.

- **Keep the user's data** (databases, uploads, volumes) and say in `notes` where it stays.
- Remove only what is the module's alone: a package or repository that other software may use stays.
- A module without `remove` cannot be removed this way; taking it out of the list leaves everything in place.
- Older versions of Proxer ignore `instances` and `remove`; they need no higher `min_proxer`.

## Complete example

```yaml
# modules/uptime-kuma/module.yaml
id: uptime-kuma
name: Uptime Kuma
description: Uptime Kuma monitoring in Docker, optionally behind nginx.
category: Monitoring
requires: [docker]
inputs:
  port: {type: int, default: 3001, label: Port}
  version: {type: string, default: "1", label: Image tag}
steps:
  - name: Data folder
    directory: {path: /opt/uptime-kuma, mode: "0750"}
  - name: compose.yaml
    template: {src: compose.yaml.j2, dest: /opt/uptime-kuma/compose.yaml, mode: "0640"}
    notify: up
  - name: Running
    command:
      cmd: docker compose up -d
      chdir: /opt/uptime-kuma
      unless: test -n "$(docker compose ps -q --status running)"
handlers:
  up:
    command: {cmd: docker compose pull -q && docker compose up -d, chdir: /opt/uptime-kuma}
checks:
  - {name: Web page, http: "http://127.0.0.1:{{ inputs.port }}/", wait: 120}
```

```yaml
# modules/uptime-kuma/templates/compose.yaml.j2
# Managed by Proxer
services:
  kuma:
    image: louislam/uptime-kuma:{{ inputs.version }}
    ports: ["{{ inputs.port }}:3001"]
    volumes: ["./data:/app/data"]
    restart: unless-stopped
```

## Write a new module in 5 minutes

1. Create `modules/<id>/module.yaml` in the workspace (in the UI with Modules → New module, or with
   git/an editor; `id` must equal the folder name).
2. List the inputs the user should fill in, with defaults.
3. Write steps from the table above: packages first, then repos/files/templates, then services.
   Notify a handler from config files instead of restarting every time.
4. Say with `checks` what must answer afterwards (a page, a port), so a run that ends green means it works.
5. Check it: the editor shows problems live; `POST /api/modules/validate` does the same for a
   draft, `GET /api/modules/<id>` lists errors of a saved module (unknown step type or parameter,
   missing parameter, missing template, unknown handler, bad pattern). A key nothing reads, like `require` for `requires`, is a
   warning: the module works, without what the key was meant to do. `GET /api/schema/module`
   is the JSON Schema, `GET /api/step-types` lists every step type with its parameters.
6. Add it to a VM and run **Check software** (job `check`, nothing is changed) to see what it would do,
   then **Roll out software** (job `configure`).

A module that others could use belongs in the hub: its repository's
[AGENTS.md](https://github.com/Bernotese/proxer-hub/blob/main/AGENTS.md) says what it needs on top (a version, notes,
checks, a README and a test) and how it gets in.

Tips: keep one module per service or concern (the hub's base setup and router are split that way), and give
each its own configuration file so one can change without the others; make every
`command` guarded; use `secret` inputs for passwords; `when: facts.os_id == 'ubuntu'` for
distro differences.
