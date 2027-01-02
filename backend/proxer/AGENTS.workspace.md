# AGENTS.md: working in a Proxer workspace

This git repository is the desired state of a Proxmox homelab managed by Proxer. Proxer
rewrites this file on every start; do not edit it. Edit the YAML files below, or (better)
use the API, which validates input and commits for you. An MCP client can use the same API as
tools at `POST /api/mcp` (with an API token): the tool `guide` explains the workflows step by step,
`rollout_preview` shows what a deploy would do.

## Layout

| Path | What | Edit? |
|---|---|---|
| `proxer.yaml` | Settings: `proxmox_endpoint`, `proxmox_insecure` (skip TLS verification; only used while no CA is pinned), `proxmox_pool` (pool for new VMs and templates), `default_node`, `default_storage`, `default_bridge`, `default_image` (the image of a VM file or API request without `image`: an image id or a `templates` key, empty = none, which a new workspace starts with), `default_layout` (`{root_gb, disks: [...]}`: boot disk size and data disks, written like `disks` of a VM, for a VM file or API request that names no `disk` / no `disks`; machines that exist keep theirs), `default_ssh_keys`, `proxer_storage`, `storage_mount`, `template_vmid_min/max`, `drift_interval_min`, `service_check_interval_min` (how often the modules' service checks are asked, default 5, 0 = only in runs), `connection_check_interval_min` (the same for the connections, default 5), `sizing_interval_min` (how often the machines are asked how much memory they need, for `GET /api/sizing`, default 15, 0 = off), `parallel_machines` (on how many machines a run that only reads works at once: check, drift, updates, service and space check; 1 to 16, default 4), `parallel_runs` (how many runs go at the same time when they cannot get in each other's way: those that only read, and changes to different machines; 1 to 8, default 2, 1 = one run at a time), `keep_runs` (how many runs are kept, 20 to 2000, default 200), `keep_output_days` (how long the full output of their steps is kept, default 30, 0 = only while the run goes), `replace_backup` (`warn`, `block` or `off`: what happens before a VM is replaced when its newest backup on Proxmox is older than `replace_backup_max_age_hours`, missing or not readable), `updates_interval_hours` (update and vulnerability check every N hours, 0 = off), `proxmox_backup_jobs` (keep a backup job in Proxmox for every job whose only step is `vm-backup` and that has a schedule, so that Proxmox starts it; default true, works once root has run the `command` of `proxmox_jobs` in `GET /api/backups`; never edit those jobs in Proxmox), `release_check_hours` (look for a new release of Proxer itself every N hours, default 24, 0 = off), `alerts` (`{min_severity}`: from which severity on channels with the event `vulns` hear of vulnerabilities the last scan did not have), `notifications` (global notification channels, see below), `public_url` (link base for notifications), `acme_email` (ACME account contact for certificates that name none; optional), `log_level` (`debug`, `info`, `warning`, `error`; unset = `PROXER_LOG_LEVEL`, default info), `hub` (`{sources: [index URLs, searched in this order], refresh_hours}`: where modules and images are installed from; 0 hours = never fetch), `git_remote` (`{url, branch}`: a private git repository that mirrors this workspace; an SSH address like `git@host:owner/repo.git` or `ssh://git@host:2222/owner/repo.git`, null = off; branch default `main`. Proxer pushes every commit there with its own key, never with force, and never pulls), `templates` (static templates: key -> `{label, vmid, node}`) | yes |
| `vms/<name>.yaml` | One VM or LXC container each (fields below) | yes |
| `hosts/<name>.yaml` | One physical host each (fields below) | yes |
| `images/<id>.yaml` | OS images: `id`, `name`, `url`, `checksum_url` or `checksum`, `os`, `packages`, `upgrade`, `schedule` (cron), `node`, `storage`; build VM: `build_disk_gb`, `cores`, `memory_mb`, `cpu`, `machine`, `bios`; customisation: `timezone`, `locale`, `remove_packages`, `files` (`[{path, content, mode, owner}]`), `commands`, `cloud_config`, `tags`; `vm_defaults` (`{cores, memory_mb, disk_gb, modules}` a new machine starts with); `appliance: true` = a finished system such as Home Assistant OS (no first boot, no cloud-init, nothing is customised; its machines get no modules, no login, DHCP only); `web` (`http://{address}:8123`: the machine page links there); `description`. Full list: `/api/schema/image` | yes (or `PUT /api/images/<id>`) |
| `modules/<id>/module.yaml` | Modules: installed from the hub or your own (Proxer ships none). Format: `GET /api/modules/<id>` for an example, `/api/schema/module`, step types: `GET /api/step-types` | yes (or `PUT /api/modules/<id>`) |
| `hub.lock.yaml` | What came from a hub: `modules` / `images`: `<id>: {source, version, sha256}`, `app_sets`: the same under `<id>/<version>`. Written by every hub action (`POST /api/hub/...`, `proxer hub ...`). A module or image with an entry is `hub` while its files match the checksum and `modified` once they differ; without an entry it is `own` | no (edit the module or image itself; the state follows) |
| `baseline.yaml` | `enabled`, `modules: [{id, inputs}]`, `exclude: [vm names]`, `users: [{name, ssh_keys, sudo}]`: modules and accounts every VM gets before its own. Empty in a new workspace; the hub's set `base` is the base setup, one module per concern: `disks` (sets up the data disks of a VM's `disks`; does nothing without any), `qemu-guest-agent`, `timezone`, `apt`, `unattended-upgrades`, `ssh-hardening`, `journald` (there is no module `base` any more; a router is `router` plus `dhcp-server`, `dns-forwarder`, `router-firewall`, `port-forward` as needed) | yes (or `PUT /api/baseline`) |
| `dashboard.yaml` | The dashboard of the services: `title`, `theme` (`proxer`, `aurora`, `blocks`, `rack`, `blueprint`, `terminal`, `eink`), `accent` (`blue`, `teal`, …), `groups` (their order), `tiles: [{id, name, url, description, icon, color, group, hidden, signed_in_only}]`, `widgets: [{id: widget:<id>, kind, title, text, signed_in_only}]` (`clock`, `note`, `attention`, `runs`, `drift`, `changes`, `updates`, `backups`, `certificates`, `services`, `machines`, `nodes`, `space`, `checks`, `energy`), `layout: [{id, x, y, w, h}]` (12 columns; also `group:<name>` for headings; without it everything stands group after group). `icon` is an icon of the UI or `logo:<name>`; without one the logo is found by itself (`logos: false` switches that off). Tiles of apps (`app:<id>`), external services (`service:<id>`), apps of deployz (`deployed:<connection>:<id>`), proxy hosts (`host:<domain>`) and `proxmox` come by themselves: list one only to change, order or hide it. `link:<id>` is a link of your own with `name` and `url` (http or https). `/api/schema/dashboard` | yes (or `PUT /api/dashboard`) |
| `energy.yaml` | What electricity costs and which smart plug measures what: `price` (per kWh, empty = no costs), `currency` (`EUR`), `meters: [{id, name, connection, power, energy, measures: {kind, id}}]`. `connection` = a connection to Home Assistant; `power` and `energy` = its sensors (`sensor.…`; one is enough, without `energy` the kWh are calculated from the power); `measures.kind` = `node`, `connection`, `machine` (each with `id`) or `other` (needs a `name`). A sensor belongs to one meter. Read only: Proxer never switches a plug. Values: `GET /api/energy`; `/api/schema/energy` | yes (or `PUT /api/energy/config`) |
| `jobs/<id>.yaml` | Job definitions (pipelines), see below; `/api/schema/job` | yes (or `PUT /api/job-defs/<id>`) |
| `integrations/<id>.yaml` | Connections to external applications (DNS servers, Nginx Proxy Manager, TrueNAS, Proxmox Backup Server, Home Assistant), see below; `/api/schema/integration`, provider configs: `GET /api/integrations/types` | yes (or `PUT /api/integrations/<id>`) |
| `certificates/<id>.yaml` | Let's Encrypt certificates (Certbot, DNS-01), see below; `/api/schema/certificate` | yes (or `PUT /api/certificates/<id>`) |
| `subnets/<id>.yaml` | Networks and the address ranges Proxer assigns from, see below; `/api/schema/subnet` | yes (or `PUT /api/subnets/<id>`) |
| `apps/<id>.yaml` | Apps: finished applications on a machine (`set`, `version`, `machine`, `values`), see below; `/api/schema/app` | yes (or `POST/PUT /api/apps`) |
| `sets/<id>/<version>/` | App sets: `set.yaml` and its files; `/api/schema/app-set`. From the hub: `POST /api/hub/app-sets/<id>/install` | yes (or `PUT /api/app-sets/<id>`; give a changed set a higher version) |
| `.proxer/` | Runtime (git-ignored): `integrations.json` (DNS records, proxy hosts and NAS items Proxer owns per connection, uploaded certificates, last checks), `certificates.json` (last attempt and expiry per certificate), runs (`jobs/`), drift report, how the last copy of Proxer's own backup went (`own-backup.json`), pages in the vault (`documentation.json`), update status (`updates.json`), vulnerability scan (`vulns.json`), service checks and their results (`service-checks/`), addresses, the encrypted secret store (`vault.enc`) and its audit log, the general audit log (`audit.jsonl`), deletions that wait for approval (`deletions.json`), the last look at 1Password (`onepassword.json`), SSH known hosts | **no** |

## Notification channels (`proxer.yaml`, `notifications`)

```yaml
notifications:              # empty = nothing is sent; only admins can change the settings through the API
  - type: ntfy
    name: phone             # unique
    url: https://ntfy.lab.example   # the server's root URL, default https://ntfy.sh
    topic: proxer           # or topic_secret: <vault entry that holds the topic>, never both
    secret: ntfy/token      # vault entry with an access token; optional
    events: [run_failed, image_failed, certificate_failed, backup_failed, restore_failed, schedule_missed, git_failed,
             onepassword_failed, documentation_failed, login_locked, service, connection, drift, vulns, deletion_waiting, space_low, proxer_release]
                                           # = the default; also: updates, machine_changed,
                                           #   certificate_issued, run_succeeded, summary, message; [] = only jobs that name it
  - type: smtp
    name: mail
    host: mail.lab.example
    port: 587
    security: starttls      # starttls | tls | none (none: no login)
    username: proxer        # username and secret together, or neither
    secret: mail/password
    sender: proxer@lab.example
    to: [me@lab.example]
  - type: discord
    name: ops
    secret: discord/ops     # vault entry (kind url) with the webhook URL
    mention: null
  - type: telegram
    name: telegram
    secret: telegram/bot    # vault entry (kind token) with the token of the bot
    chat_id: "-1001234567890"   # the number of the chat, or @name of a public channel
  - type: webhook           # any address that takes a JSON POST (n8n, Home Assistant, a script)
    name: automation
    secret: webhook/n8n     # vault entry (kind url) with the URL
    token_secret: null      # vault entry with a token; optional
    token_header: Authorization   # Authorization: sent as "Bearer <token>"; any other header: the token alone
```

`secret`, `topic_secret` and `token_secret` are names of secret-store entries, never the values. ntfy, smtp and webhook also take
`tls: {verify: true, ca: null}`. `drift` reports only drift the last check did not have; `vulns` uses
`alerts.min_severity`. `summary` is the daily summary, switched on with `summary: {enabled: true, time: "07:30", language: en,
only_problems: false}` in `proxer.yaml` (local time of the container; `language`: en or de), readable at any time with
`GET /api/summary`. `message` is what an agent sends with `POST /api/messages`. A channel with `events: []` hears only of the jobs that name it.

## VM file (`vms/<name>.yaml`)

```yaml
name: web01                 # = file name; lowercase, digits, dashes; not "new" or "edit"
type: vm                    # vm | container (LXC, see below); fixed once the machine exists
description: ""
image: ubuntu-24.04         # an images/<id>.yaml id, or a key of proxer.yaml `templates`; left out = settings.default_image
vmid: 105                   # leave out for new VMs; Proxer writes it back after creating the VM
node: null                  # default: settings.default_node (single node for now)
cores: 2
memory_mb: 2048
disk: {size_gb: 32, storage: null}          # the boot disk; disks only grow; left out = settings.default_layout.root_gb
disks:                      # 0-8 data disks (Proxmox scsi10, scsi11, ...); left out = settings.default_layout.disks
  - size_gb: 50             # only grows; a disk taken out of the list stays on Proxmox with its data
    storage: null           # where it is created (default: settings.default_storage); never moved
    partitions:             # 0-8, set up on the guest by the module `disks` (from the hub; put it in the baseline)
      - {mount: /var/log, fs: ext4, size_gb: 10, options: defaults, label: null}
      - {fs: swap, size_gb: 2}                 # swap has no mount
      - {mount: /var/lib/docker, fs: xfs}      # no size_gb = the rest of the disk (last partition only)
                            # refused: mount "/" or a system path (/boot /etc /usr /bin /sbin /lib /root ...),
                            # a mount point used twice, partitions larger than the disk
networks:                   # 1-8 cards: net0, net1, ... (old files with one `network:` still load)
  - {bridge: null, vlan: null, mode: dhcp, address: null, gateway: null, mac: null, firewall: null}
                            # static: mode: static, address: 192.168.1.50/24, gateway: 192.168.1.1
                            # API only: {mode: static, subnet: lan} without address gets the next free
                            #   address of subnets/lan.yaml; in a file write the address itself
                            # net0 is primary (default route, Proxer connects to it); gateway only there
  # - {bridge: vmbr1, mode: static, address: 10.10.0.1/24}   # second card, e.g. the LAN of a router
user: proxer                # Proxer's own login, always this name (an older machine: the run `service-user` moves it)
users:                      # accounts of people; also in baseline.yaml. Left out = none; [] = take off those that were here
  - {name: alice, ssh_keys: ["ssh-ed25519 AAAA... alice"], sudo: true}
ssh_port: 22                # the port Proxer connects to (change after the ssh module listens there)
ssh_keys: []                # Proxer's own key is always added
tags: [web]                 # the tag `proxer` is always added
started: true
on_boot: true
guest_drift: false          # also check modules on the guest during drift runs
baseline: true              # also run the modules from baseline.yaml (first)
imported: false             # true: taken over from Proxmox (POST /api/import/vms): `image` unused, never replaced,
                            #   left alone until it carries the `proxer` tag (POST /api/vms/<name>/manage)
appliance: null             # true: a finished system Proxer runs but does not configure (no modules, no login, no
                            #   updates, DHCP, no `disks`). Follows the image; set it by hand only with `imported`
web: null                   # where its web interface is, a link on its page: https://{address}:8443 (wins over the
                            #   image's `web`)
replace_backup: null        # block | warn | off for this machine alone, instead of the setting
dns_names: []               # further DNS names next to the one a DNS connection builds ({name}.{zone}):
                            #   "git" = git.<zone> on every DNS connection that covers this VM,
                            #   "git.lab.example" = only where the zone fits
modules:                    # the baseline's modules run first; list one here only to give it other values
  - id: nginx
    inputs: {server_name: web01.lab, proxy_pass: "http://127.0.0.1:3000"}
  - id: compose-app         # a module with `instances` in module.yaml can be there several times:
    instance: paperless     #   the name of this copy; everything else calls it compose-app@paperless
    inputs: {compose: "..."}
```

A **container** (`type: container`) has the same fields except `disks`. Its `image` is a system template of Proxmox
(`GET /api/container-templates`; left out = `debian-13-standard`), `disk` its root disk (left out = 8 GB), and it adds:

```yaml
container:
  swap_mb: 512
  nesting: true             # needed by Docker and by systemd of current Debian/Ubuntu
  volumes:                  # 0-16, known by their mount point; only added and grown, never removed
    - {mount: /srv, size_gb: 50, storage: null, backup: true}
```

Containers are always unprivileged. `user` and `ssh_keys` are set up once, when the container is new. Besides
`proxer` they carry the tag `proxer-ct`; one without it is not touched. Modules see `vm.kind == 'container'`.

## Host file (`hosts/<name>.yaml`)

A physical machine Proxmox does not know (Raspberry Pi, existing server), reached over SSH only. Names are
shared with the VMs.

```yaml
name: pi                    # = file name
description: ""
address: 192.168.1.60       # IP address or DNS name
ssh_port: 22
user: proxer                # the login the bootstrap package sets up, always this name
tags: [edge]
enabled: true               # false: runs leave it out
modules: []                 # like on a VM; in templates vm.kind is "host" (a VM: "vm")
guest_drift: false
baseline: false             # off by default, unlike a VM
dns_names: []
```

A new host needs its bootstrap package (`GET /api/hosts/<name>/bootstrap`), run by a person on the machine, then
`POST /api/hosts/<name>/check`. Until that has worked, runs skip the host. `apply`, `destroy` and `power` do not
exist for it. `POST /api/hosts/<name>/analyze` and `.../import` (take over applications) only when the user asks
for it: never start them on your own.

## Job file (`jobs/<id>.yaml`)

```yaml
id: nightly                 # = file name
name: Nightly config
description: ""
enabled: true
stages:                     # run in order; the steps of a stage one after the other
  - name: configure
    steps:
      - name: web servers
        action: configure     # configure|check|deploy|apply|plan|drift|updates|upgrade|power|image-build|certificate|
                              #   service-check|space-check|dns-check|dns-apply|dns-record|dns-machines|proxy-check|proxy-apply|proxy-host|
                              #   nas-check|nas-apply|nas-share|
                              #   pbs-check|pbs-apply|vm-backup|restore-test|backup (Proxer's own backup)|
                              #   command|http|wait (free steps, see below)
        hosts: {all: false, names: [], tags: [web], exclude: []}
        modules: null         # null = each VM's own modules (+ baseline); a list = exactly these, on every host:
                              #   [{id: nginx, inputs: {server_name: "${domain}"}}]  (secret inputs via the API only)
                              # or a part of its own modules in options, one of: {part: baseline}, {part: own} (all but the
                              #   baseline), {only: [nginx]}, {app: <app id>}; for configure, check and deploy
        target: null          # image-build: the image id (null = every image); certificate: the certificate
                              #   id (null = every enabled certificate that is due); dns-*, proxy-*, nas-*, pbs-*:
                              #   the connection id (null = every enabled one of that kind); else not allowed
        options: {}           # strict per action: upgrade {apt, packages, docker, stacks, prune, reboot,
                              #   pilot, health_timeout} (pilot: that machine first, the others only after
                              #   its health check; the first machine that fails stops the step),
                              #   updates {vulns}, drift {guests}, power {action},
                              #   certificate {force}, dns-record, dns-machines, proxy-host, nas-share and pbs-apply
                              #   {keep, ...} (see below);
                              #   booleans are true/false. allow_destroy, destroy_vmids and allow_replace
                              #   are refused here (apply/deploy take no options)
        continue_on_error: false
triggers:
  schedules: ["0 3 * * *"]   # cron, any number
  api: false                 # allow POST /api/hooks/jobs/<id> with the job's trigger token
notify:
  channels: [{channel: phone, on: [failure]}]   # notification channels of proxer.yaml by name; on: failure | success | always
params:                      # variables a run may set; used as ${name} in module inputs and options
  domain: {description: "", default: web.lab}
```

**Free steps**, for what no other action does. In jobs only, not as a single run:

```yaml
- name: Copy
  action: command                 # bash, as root, on every machine of the host scope; stops at the first failure
  hosts: {names: [media01]}
  options:
    run: 'rsync -a "/srv/$domain/" /mnt/nas/'   # job params are environment variables: "$domain", quoted; never ${secret:...} here
    env: {TOKEN: "${secret:app/token}"}         # optional: more variables, with ${secret:name} and ${param}
    timeout: 300                                # optional, seconds per machine
- name: Tell
  action: http                    # one request, sent by Proxer; redirects are not followed, the answer is not shown
  options: {url: "https://example.com/x/${domain}", method: POST, headers: {Authorization: "Bearer ${secret:app/token}"},
            body: '{"site": "${domain}"}', expect: [2xx], contains: ok, verify: true, timeout: 30}   # only url is needed
- name: Is it back
  action: wait                    # until it answers, else the step fails
  options: {host: media01, port: 8080, timeout: 300, interval: 5}   # or {url: ..., expect: [200], verify: true}
```

A command runs every time: for the state a machine should have, write a module instead. The host of a URL is written out (no
`${param}` in it); a param is encoded in a URL and escaped in a JSON body. Proxer's own addresses (also localhost) and link-local ones
are refused. What a command leaves running in the background is ended with it.
A secret in a step needs an approval for `step:<step name>` in the place `_job.<id>`; changing the step ends it
(a save through the API by somebody who may read the secret renews it).

## Connection file (`integrations/<id>.yaml`)

One external application each. Types (`GET /api/integrations/types`: `config` schema, versions, rights):
`pihole`, `adguard`, `technitium`, `unifi`, `cloudflare`: all DNS; `technitium` and `cloudflare` can
also set TXT records (capability `txt`). `npm` = Nginx Proxy Manager (capability `proxy`) and
`truenas` = TrueNAS (capability `nas`), `pbs` = Proxmox Backup Server (capability `backup`), see below.
`deployz` (capability `apps`): only read, its apps become tiles of the dashboard; token with the role status, no config, https only.
`web`: only watched, no credentials; endpoint a URL or `tcp://host:port`, config `status` = expected HTTP status.

```yaml
id: lab-dns                 # = file name
name: Lab DNS
type: technitium            # the provider
endpoint: http://dns.lab.example:5380       # http or https; redirects are never followed
credentials:
  secret: dns/technitium    # NAME of a secret-store entry (API token, API key or password); never the value
  username: null            # only where the product logs in with a user name (adguard)
tls: {verify: true, ca: null}               # ca: PEM of the CA that signed the endpoint's certificate
enabled: true
config:                     # checked by the provider; DNS providers share these keys
  zone: lab.example         # records outside this zone are never read or touched
  # records and machines: how it was up to 0.18. They still work; new ones belong into a job (below)
  records:                  # explicit records; name relative to the zone ("nas"), full, or "@"
    - {name: nas, type: A, value: 192.168.1.20, ttl: null}      # type: A, AAAA or CNAME
  machines:                 # records from the VM files
    enabled: true
    hosts: {all: true, names: [], tags: [], exclude: []}        # a host scope, as in job steps
    pattern: "{name}.{zone}"                # plus each VM's dns_names
    ttl: null
  # unifi: site: default, api: auto|official|legacy    cloudflare: zone_id, proxied
```

**New records belong into a job**, one step per record and one for the machines:

```yaml
- name: www
  action: dns-record
  target: lab-dns                 # the connection, required
  options: {name: www, vm: web01}           # or value: <address or full name> (the type follows from it); optional: ttl
- name: Every machine
  action: dns-machines            # one per connection
  target: lab-dns
  hosts: {all: true}              # a host scope
  options: {pattern: "{name}.{zone}"}       # optional: pattern, ttl
```

`POST /api/integrations/<id>/dns/records` with the options of `dns-record`, `POST .../dns/machines` with `{hosts, pattern, ttl}`
add the step to the job `dns-records`; run the job then. `POST .../dns/to-job` moves the entries of the connection there. The
step sets only its own records and fails on a conflict (`dns-record` also on an unknown address; `dns-machines` leaves such a machine out). Without the step the next `dns-apply` removes
the record, if it is Proxer's. A name may be wanted in one place only (job, connection or app). No `${param}` in it.

The address of a VM's records is the first card's static address, else the address Proxer last saw;
a VM without a known address gets no record and the check says so. Runs: `dns-check` (what is missing,
different or in conflict; changes nothing and only fails on errors) and `dns-apply` (creates and
updates; removes records Proxer created that are no longer wanted, unless `options.delete: false`);
`target` = connection id, empty = every enabled DNS connection. **Ownership:** Proxer only changes or
deletes records it created or took over (`.proxer/integrations.json`, plus the marker `managed by
Proxer` in the record's comment on Technitium and Cloudflare). A record with a wanted name that
exists with another value and is not Proxer's is a **conflict**: shown with both values and left alone
until someone takes it over (`POST /api/integrations/<id>/dns/adopt {name, type, expected}`; ask the
user first). Never edit `.proxer/integrations.json` by hand.

### Proxy connection (`type: npm`, Nginx Proxy Manager 2.9+)

```yaml
id: npm
type: npm
endpoint: http://npm.lab.example:81         # NPM's admin interface
credentials:
  username: proxer@lab.example              # e-mail address of an NPM user without 2FA
  secret: npm/password                      # NAME of the secret-store entry with its password
config:
  proxy_hosts:                              # how it was up to 0.18; still works, new ones belong into a job (below)
    - domains: [git.example.com]            # the set of domains is the host's identity (unique per connection)
      scheme: http                          # http | https, how NPM talks to the target
      vm: web01                             # a machine of this workspace (its address is looked up per run) ...
      # forward_host: 192.168.1.20          # ... or a literal host/address: exactly one of vm and forward_host
      forward_port: 3000
      certificate: certs/example            # NAME of a secret-store entry of kind certificate (value = PEM,
                                            #   fields private_key and chain), or npm:<id or name> for a
                                            #   certificate NPM holds itself, or left out
      ssl_forced: false                     # needs a certificate; also: http2 (needs a certificate),
      hsts: false                           #   hsts (needs ssl_forced), hsts_subdomains (needs hsts),
      block_exploits: false                 #   websockets, caching
      access_list: staff                    # an NPM access list by name (optional)
      advanced_config: ""                   # extra nginx configuration (NPM: administrators only)
      enabled: true
```

**New proxy hosts belong into a job**, one step per host:

```yaml
- name: git.example.com
  action: proxy-host
  target: npm                     # the connection, required
  options: {domains: [git.example.com], vm: git, forward_port: 3000, certificate: certs/example}   # keys as above
```

`POST /api/integrations/<id>/proxy/hosts` with these options adds the step to the job `proxy-hosts`; run the job then.
`POST .../proxy/to-job` moves the entries of the connection there. The step sets only its own host and fails on a conflict.
Without the step the next `proxy-apply` removes the host, if it is Proxer's. A domain may be wanted in one place only (job,
connection or app). No `${param}` in it.

Runs: `proxy-check` (changes nothing) and `proxy-apply` (creates and updates hosts, uploads a store
certificate as `proxer:<secret name>` and replaces it when the store holds another one, removes hosts
Proxer owns that are no longer wanted and superseded uploads, unless `options.delete: false`);
`target` = connection id, empty = every enabled proxy connection. Item states: `ok`, `create`,
`update`, `conflict`, `error` (unknown machine/address, certificate or access list: the run fails,
other hosts are still applied), `delete`, `foreign`. **Ownership:** Proxer only changes or deletes
proxy hosts it created, imported or took over (`.proxer/integrations.json`, plus a marker in the
host's `meta`). A host with wanted domains that is not Proxer's and differs is a **conflict**: left
alone until `POST /api/integrations/<id>/proxy/adopt {host_id, domains}` (ask the user first).
Existing hosts come in with `POST /api/integrations/<id>/proxy/import/preview {host_ids}` and
`POST /api/integrations/<id>/proxy/import {host_ids, confirm: true}` (makes steps of the job `proxy-hosts`, changes
nothing in NPM; a host that is wanted already is changed where it stands). A job definition with a
`proxy-apply` step is how a renewed certificate reaches NPM (start it from the certificate's rollout
hook or a schedule). Never put a certificate or key into the connection file.

### NAS connection (`type: truenas`, TrueNAS 25.10+)

```yaml
id: nas
type: truenas
endpoint: https://truenas.lab.example       # https only; not through a reverse proxy that forwards over http:
                                            #   TrueNAS then revokes the API key at the first login
credentials:
  username: proxer                          # a TrueNAS user with the role Sharing Admin
  secret: truenas/api-key                   # NAME of the secret-store entry with that user's API key
config:
  datasets:                                 # Proxer never deletes a dataset or volume
    - {name: tank/media, comment: "", compression: inherit, quota_gib: 500, preset: nfs}
                                            # compression: inherit|off|lz4|zstd; preset (only at creation):
                                            #   generic|nfs|smb|multiprotocol; every parent must exist or be listed
    - {name: tank/disk1, kind: volume, size_gib: 100, sparse: true}         # only grows
  nfs:
    - path: /mnt/tank/media                 # identity; at least one of machines, clients, networks,
      machines: [web01]                     #   or everyone: true
      clients: [192.168.1.50]
      networks: [192.168.10.0/24]
      readonly: false
      access: squash                        # squash | root | all (needs map_user; optional map_group)
  smb:
    - {name: Media, path: /mnt/tank/media, purpose: default, readonly: false, browsable: true}
                                            # purpose (only at creation): default|multiprotocol|timemachine
  manage_services: true                     # start NFS/SMB when a share needs it; never stopped
```

**New folders and shares belong into a job**, one step per folder; the entries above still work, but only volumes have to
be there:

```yaml
- name: Films and music
  action: nas-share
  target: nas                     # the connection, required
  options:
    path: /mnt/tank/media
    dataset: true                 # create the dataset when missing (default); an existing one stays as it is
    comment: Films and music      # also: quota_gib, compression, preset (new datasets only)
    nfs: {machines: [web01], access: root}   # keys as above without path and comment; or left out
    smb: {name: Media}
```

`POST /api/integrations/<id>/nas/folder` with these options adds the step to the job `nas-shares`; run the job then. The step
never deletes: without it, dataset and share stay on the NAS. A share may be wanted in one place only. No `${param}` in it.
`POST /api/integrations/<id>/nas/to-job` moves the entries of the connection into that job.

Runs: `nas-check` (changes nothing) and `nas-apply` (creates and updates; removes **shares** Proxer owns that are no longer
wanted, unless `options.delete: false`; their files stay); `target` = connection id, empty = every enabled NAS
connection. Item states as for proxy hosts. A dataset or share that is not Proxer's and differs is a **conflict**, left
alone until `POST /api/integrations/<id>/nas/adopt {kind: dataset|nfs|smb, key, id}` (ask the user first); the same call
on a `foreign` item writes it into the job `nas-shares` as it is (a volume into the connection). `GET /api/integrations/<id>/nas/overview` reads pools,
disks, alerts and utilisation. Pools, users, permissions, snapshots and deleting data: only in TrueNAS itself.

To mount a share on a machine: `GET /api/nas-shares?machine=<name>` gives `source` for a line of the module `nfs`
(`<source> <mount point>`) and `open`. When it is `no`, or for a new share: `POST /api/integrations/<id>/nas/share {path,
machines}`, then the run `nas-apply` with `options.delete: false`. `GET /api/nas-updates`: updates of TrueNAS itself, shown only.

The AI mode is `ai: {enabled, keep_loaded, machine, old_machine}` in `proxer.yaml`. Do not edit it: the switches are in the settings (`POST
/api/ai/on`, `/off`, `/keep`, people only). `keep_loaded`: the model stays in memory when nobody asks. The model runs in Proxer's own container; `machine` and `old_machine` name a container that Proxer 0.33 made for it.

Copies of Proxer's own backups go to `own_backup: {nfs: "server:/path", keep: 30}` in `proxer.yaml` (`nfs: ""` = none, `keep:
0` = all). Set it with `POST /api/own-backup/target` (admin): `{nas, dataset}` only writes the wanted dataset and share, so
run `nas-apply` for the connection in the answer's `apply` with `options.delete: false` and wait for it; `{nfs}` names a share
that is there (`apply` is null: no run). Then `POST /api/own-backup/run` makes the first copy. `GET /api/own-backup` says how
the last copy went. The share is for one Proxer alone. Only encrypted archives are copied.

### Backup connection (`type: pbs`, Proxmox Backup Server 4)

```yaml
id: pbs
type: pbs
endpoint: https://192.168.1.50:8007         # https only
credentials: {username: proxer@pbs, secret: pbs/proxer}
tls: {verify: true, ca: "-----BEGIN ..."}   # the server's own certificate; pbs-apply fills it when machine is set
config:
  datastore: backup
  storage: pbs                              # its name as a storage in Proxmox VE
  storage_user: pve@pbs                     # what Proxmox logs in with; storage_secret: NAME of its password
  machine: pbs                              # the machine it runs on (never backed up itself), or left out
  keep: {last: 0, daily: 7, weekly: 4, monthly: 3, yearly: 0}   # see below: a job may set this and the schedules
  prune_schedule: "04:30"                   # calendar events of Proxmox, not cron
  gc_schedule: "sat 05:30"
  verify_schedule: "sun 06:30"
  verify_days: 30
  verify_new: true
  warn_hours: 48                            # older = overdue
```

A step `pbs-apply` of a job may set `keep`, `prune_schedule`, `gc_schedule`, `verify_schedule`, `verify_days` and `verify_new` in
its `options`; they win over the connection (one job per connection). The guided setup writes `keep` into the job
`backup-setup`: change it there, then run the job.

Runs: `pbs-check` (changes nothing), `pbs-apply` (sets this on the server), `vm-backup` (backs up one machine, or every one;
options `storage`, `mode`: snapshot|suspend|stop). For a new backup server use the guided setup instead of writing the
files: `GET /api/backups/setup` lists the steps, `POST /api/backups/setup` with `{machine: {name, address, gateway}, nas +
dataset | nfs, schedule, keep}` writes everything, then run the job `backup-setup`. One step is a command a person runs as
root on the Proxmox host. Without a backup server, `vm-backup` needs the option `storage`: a storage of Proxmox with the
content "backup" (`storages` in `GET /api/backups`); app updates still need the server. `GET /api/backups` says which machine has no good backup. Proxer never removes a backup.

`vm-restore` overwrites a machine with one of its backups: target = machine, options `backup` (a `volid` of `GET /api/backups`)
and `allow_overwrite: true` are required; `save: false` goes without a backup of the current state, `storage` puts the disks
elsewhere. It is not an action of a job. Ask the user before every restore: what was written since the backup is gone.

`restore-test` restores the newest backup of a machine as a copy on a network that leads nowhere, checks it, writes a report
(`GET /api/restore-tests`) and deletes the copy; the machine is not touched. Options: `backup` (an older backup; only by hand), `storage`, `memory_mb`,
`boot_min`, `hold_min` (keep the copy for a look; only by hand), `count` (in a job: only so many machines, longest untested first).

## Subnet file (`subnets/<id>.yaml`)

```yaml
id: lan                     # = file name
name: Home network
cidr: 192.168.1.0/24        # IPv4, /8 to /30; subnets do not overlap
gateway: 192.168.1.1        # goes to the first card of a machine
bridge: null                # null = settings.default_bridge
vlan: null
ranges: [192.168.1.50-192.168.1.99]     # Proxer assigns from here, in this order; none = only shown
dhcp: [192.168.1.100-192.168.1.199]     # what the router hands out: never assigned, a note for Proxer
reserved:                   # devices Proxer does not manage; an address or a range
  - {address: 192.168.1.5, note: Printer}
```

There is no list of leases: a machine's address stands in `vms/<name>.yaml` only. To give a machine one, save it
through the API with `subnet` on the card; do not pick a free address by reading these files, since devices on
the network and guests outside Proxer are only checked by the API. For anything that is not a machine:
`POST /api/subnets/<id>/reservations {"note": "..."}`. `GET /api/subnets` shows every address in use and conflicts.

## App file (`apps/<id>.yaml`) and its template (`sets/<id>/<version>/`)

```yaml
id: notes                   # = file name; its modules run as compose-app@notes
set: notes
version: 1.0.0
machine: docker01           # fixed; a VM, container or physical host
values: {port: 8000, files: "nas:truenas:/mnt/tank/notes"}   # answers to the questions (`ask`) of the app; secret ones as
                            # vault:<name>; storage: a folder, nas:<connection>:<NFS path>, or empty = with the app
needs:                      # only when the template asks for it; fixed after the first save
  database: {use: existing, machine: db01, engine: postgresql, port: 5432}   # or {use: bundled}, {use: new, machine: ...}
address: {name: notes.example.com, dns: cf, proxy: npm, certificate: certs/wildcard}   # optional; dns, proxy = connection ids
images: {ghcr.io/example/notes: v1.2.0}   # optional: image versions newer than the template's; ignored once it caught up
```

The app's modules come from the template on every run: do not add them to the machine. Shared modules (docker) belong
into its list; the API adds them. See `POST /api/apps/preview`. An app with
a machine of its own: add `new_machine` (a VM spec) to the body, `app-install` makes both. `address` gives the app a DNS record and a proxy host with the next `app-install`: do not write them
into the connections. Through the API `certificate: new` has one issued. Runs: `app-install` and `app-remove` (target = app id). Deleting the file only makes Proxer
forget the app.
Modules the machine has already: `takes_over` in the preview, then `POST /api/apps` with `take_over_modules: true` and
`drop_values` (each name in `confirm`; ask the user). A template:

```yaml
id: notes
name: Notes
version: 1.0.0              # with the id the folder name
ask: {port: {type: int, default: 8000, label: Port}, backup: {type: bool, default: true}}   # like module inputs
secrets: {session_key: {length: 40}}                      # generated once per app
needs: {database: {engine: postgresql, options: [bundled, existing, new], min_version: "14"}}
publish: {port: "{{ values.port }}"}                      # what the address leads to; also scheme, websockets, max_upload_mb
modules:
  - {id: docker, shared: true}
  - {id: backup, when: values.backup}   # only with this answer; switched off, the next app-install runs its `remove` steps
  - {id: compose-app, inputs: {compose: {template: compose.yaml}, env: "DB_PASSWORD={{ needs.database.password }}"}}
```

Its strings know `app.id`, `app.name`, `app.machine`, `values.<question>`, `secrets.<key>`, `address.{url,host,name}` and
`needs.database.{use,engine,host,port,name,user,password}` (`host` is `database` when it is bundled). No commands, no `secret()`, no names
of other secrets; fixed image versions. Raise the version for a change apps should not get by themselves.

## Certificate file (`certificates/<id>.yaml`)

```yaml
id: web                     # = file name; also Certbot's certificate name
domains: [example.org, "*.example.org"]   # first = common name; a wildcard does not cover the bare domain
dns: cloudflare             # id of a DNS connection (integrations/) whose provider can set TXT records
staging: true               # Let's Encrypt staging: untrusted test certificates, generous limits. Try this
                            #   first; production allows 5 certificates a week for the same names
secret: certs/web           # vault entry (kind certificate) that receives the result; default certs/<id>.
                            #   value = certificate, fields private_key and chain; updated at every renewal
secret_env: default         # environment for a new entry (jobs must be allowed to use it)
key_type: ecdsa             # ecdsa | rsa
profile: null               # ACME profile: classic | tlsserver | shortlived; null = the CA's default
renew_days_before: 30       # at most half the lifetime is used
propagation_seconds: 10     # wait after the TXT record is set, before the name servers are asked
propagation_check: true     # false: only wait (split-horizon DNS); an internal zone is detected by itself
server: null                # directory URL (https) of another ACME CA (step-ca, ZeroSSL, Pebble); null = Let's Encrypt
server_ca: null             # PEM of the CA that signed that server's TLS certificate (private CA); only with server
email: null                 # ACME account contact; null = settings.acme_email
enabled: true               # false: the nightly renewal (03:43) skips it
deploy: null                # job definition to start after the certificate was issued or renewed
```

Saving issues nothing. Issue or renew with `POST /api/jobs {"action": "certificate", "target": "web"}`
(`"options": {"force": true}` renews before it is due; no target = every enabled certificate that is
due). `GET /api/certificates` shows state, expiry and the last error. To put it on machines use the
module `ssl` with the inputs `certificate: ${secret:certs/web}`,
`private_key: ${secret:certs/web#private_key}`, `chain: ${secret:certs/web#chain}` and
`reload: [nginx]`. Never write a private key into a YAML file.

## Rules

- **Never put secrets in git.** Inputs of type `secret` (passwords, tokens) must be sent
  through the API or UI (`PUT /api/vms/<name>`); Proxer stores them in its encrypted secret
  store (vault entry `inputs/<vm>/<module id>/<key>`). Shared secrets, certificates and keys go into
  the vault with `POST /api/secrets` (`{name, kind, value | generate: true, fields, description}`;
  kinds: password, token, certificate, ssh-key, text, url). Reference one from a secret input as
  `vault:<name>`, or read it in a module template with `{{ secret('name') }}` /
  `{{ secret('name', generate=True, length=24) }}`. In **any** module input or job param use
  `${secret:name}`, `${secret:name#field}` or `${secret:name|generate,length=24,env=apps}` (created on
  the first run when missing); only the reference goes into git. `GET /api/secrets` lists metadata
  only; values come only from `POST /api/secrets/<name>/reveal`.
  Saving a spec with a new reference needs read access to that secret (write access to the
  environment for `|generate`), otherwise the API answers 403; admins are not restricted.
- **Approvals.** A run gives a module a secret only while that use is approved: per machine (or
  baseline, or job), per secret, for one version of the module's files. Saving through the API approves
  what you add, as far as you may read the secret; **a hand edit of these files approves nothing**, and a
  changed module needs a new approval. A run then fails with "may not use the secret ...". See
  `GET /api/secret-approvals` (`state`); approve with `POST /api/secret-approvals/approve` only when your
  human asked for it, otherwise tell them (Secrets > Approvals).
- **Secret environments.** Every entry is in an environment (`GET /api/secret-envs`): admins see
  all, other users and tokens only the environments that grant them `list`, `read` or `write`.
  Create entries with `env` in the body; jobs can only use environments with `jobs: true`. A token
  with scope `secrets` reaches only the secret store. If you get 403/404 on a secret, ask a human
  admin for a grant; do not try another token.
- **Secrets kept in 1Password.** With two vaults there, `GET /api/secrets` says per entry whether it is `shared` with agents. The others
  (`access: put`) you can create and give a new value, never read: a person decides that, so do not look for a way around it.
  Send `shared: true` when you create one that you need to read again.
- **Machine groups.** An account or token can be limited to some machines (`machines` in
  `GET /api/auth/me`; null = every machine) with the rights `read`, `run` and `delete`. Other machines do not
  appear in any list, and calls about them answer 403. Name, VM ID, network, login and tags of a machine,
  new machines and everything shared (modules, baseline, images, job definitions) then need an account that
  reaches every machine. If you get such a 403, tell your human; do not try another token.
- **Deletions may need a person's approval** (`approve_deletes` in `GET /api/auth/me`). A call that deletes then answers
  202 with `status: waiting_for_approval`, an `id` and the page: nothing was deleted yet. Tell your human what waits and why,
  and read the decision with `GET /api/deletions/<id>`. Do not send it again and do not look for another way to delete it.
  To create and change only, give `delete: false` to `dns-apply`, `proxy-apply` and `nas-apply` and leave out
  `allow_destroy` and `allow_replace`: then nothing waits.
- **Ownership is the `proxer` tag.** Proxer only changes, powers or destroys VMs tagged `proxer`.
  A `vms/*.yaml` that does not load blocks every destroy until it is fixed: validate YAML before
  committing. Two files with the same `vmid` or the same `name` are an error for both and block every
  destroy and replace: one file per machine, and the file is named `vms/<name>.yaml`.
  Templates it built are tagged `proxer-image` and `img-<image id>`.
- **Removing a VM file does not delete the VM.** It shows up as `destroy` in the plan and is
  only destroyed by an apply with `options.allow_destroy: true` plus
  `options.destroy_vmids: [<the VM IDs from the plan>]`. `destroy` jobs need a `target`.
  Disks cannot shrink.
- **Changing `image`, `disk.storage` or `node` of an existing VM means replace**: the VM is
  destroyed and built again (same VM ID and name), all data on its disk is lost. The plan shows
  `replace`; it only happens in an ad-hoc run with `options.allow_replace: true`, never in a job. Ask the user before you set it,
  and pass what they confirmed as `options.replace_vms` (`[{vmid, changes: [{field, current, desired, loses}]}]`,
  the plan's `replace` changes as they are): the run stops before it changes anything when its own plan
  replaces another VM, or one of these for another reason or with other disks. Without the list a
  replace needs one target machine.
  `POST /api/plan/preview` with a VM body tells you before saving (`replace: [...]`). Its
  `warnings` (also in `GET /api/rollout` under `proxmox`) say what does not fit: memory, cores, disk, a taken address;
  `unknown: true` = Proxmox does not say. They stop nothing: tell the user before you go on. To keep the
  VM, set the value back or adopt it. The image a VM was built from is the tag
  `proxer-from-<image id>` on Proxmox; do not remove or edit it.
- **A machine on Proxmox that is not Proxer's is only to look at** (`GET /api/guests`). To give one a name for DNS records,
  proxy hosts and checks, link it: `POST /api/guests/<vmid>/appliance {"name", "address", "web"}`. It changes nothing on
  Proxmox and stays read-only until an admin hands it over.
- **Existing Proxmox VMs are imported, not hand-written:** `GET /api/import/vms`, then
  `POST /api/import/vms/preview {"vmids": [...]}` (read `unmapped` and `conflicts`), then
  `POST /api/import/vms {"vmids": [...], "confirm": true}`. The import changes nothing on Proxmox,
  and the VM stays read-only (plan: `unmanaged`) until `POST /api/vms/<name>/manage
  {"vmid": N, "confirm": true}` adds the `proxer` tag. That step needs an admin token and is the user's decision.
- **Tokens have scopes.** A `write` token (the usual one for agents) cannot manage users or
  tokens, read the system log or the audit log or change settings; a `read` token only reads, also in the secret store whatever its
  environments grant (it cannot use
  `POST /api/modules/validate` either: linting a draft needs `write`). Ask the user for more
  instead of working around it.
- **Words.** A *job* is a job definition (`jobs/<id>.yaml`, `/api/job-defs`); a *run* is one
  execution (`/api/jobs`, which also lists ad-hoc runs of single actions). Run statuses: `queued`,
  `running`, `succeeded`, `failed`, `cancelled`; `outcome` says how it ended (`notes`, `nothing` to do).
- **A job (job definition) can never destroy or replace VMs.** The options `allow_destroy`,
  `destroy_vmids` and `allow_replace` are refused in job steps, and there is no `destroy` step; only
  an ad-hoc `apply`/`deploy`/`destroy` run (`POST /api/jobs`, the Rollout page) can. Options are strict: `"false"` as
  a string is refused. A run fails when anything in it failed or was skipped for safety (e.g. a
  replacement without `allow_replace`).
- **Always plan first** (`GET /api/plan`) and read the changes before an apply.
- Modules: every `command` step should have `creates`, `unless` or `onlyif`; quote shell values
  with `| quote`. See docs/modules.md in the Proxer repository.
- **Say in a module what must answer:** `checks:` next to `steps:`, each with one of `http` (URL), `tcp` (port),
  `service` (systemd unit) or `command`, plus `name`, `expect`, `contains`, `wait`. They run on the machine after a
  configure run (one that fails fails the run) and then every few minutes; no secrets in them. A run that ended well
  is no proof for a module without checks; look at `GET /api/service-checks`.
- **Taking a module off a machine** is the run `module-remove`, not an edit: deleting it from `modules:` only stops
  Proxer from looking after it, and what it set up stays. Write `remove:` steps for your own modules; they keep data.
- Hand edits to files are picked up immediately; commit them with a clear message.

## API (Bearer token)

```bash
P=https://<proxer>:8443; H="Authorization: Bearer $PROXER_TOKEN"; J='Content-Type: application/json'  # curl -k: self-signed
curl -s -H "$H" $P/api/vms                                   # VMs with address and drift count
curl -s -H "$H" -H "$J" -X POST $P/api/vms -d @web01.json       # create (409 if the name exists)
curl -s -H "$H" -H "$J" -X PUT $P/api/vms/web01 -d @web01.json   # update (JSON of the VM file)
curl -s -H "$H" -H "$J" -X POST $P/api/jobs -d '{"action":"deploy","target":"web01"}'
curl -s -H "$H" $P/api/jobs/<id>                             # log + structured events
curl -s -H "$H" "$P/api/hub/search?q=postgres&kind=modules"  # find something in the hub: short hits, and the categories counted; also category=, installed=true|false, limit=, offset=
curl -s -H "$H" $P/api/hub                                   # the whole hub at once: modules, apps and images, what is installed, updates
curl -s -H "$H" $P/api/hub/modules/docker                    # preview: inputs, shell lines, diff against the workspace
curl -s -H "$H" -X POST $P/api/hub/modules/docker/install    # into modules/docker/ (with its requirements), one commit
curl -s -H "$H" -H "$J" -X POST $P/api/hub/modules/docker/update -d '{"mode":"keep"}'   # mode only for a module changed here: keep | replace
curl -s -H "$H" $P/api/what-runs                               # per machine: apps, modules, DNS, proxy hosts, NAS, jobs; `by` = where each is written; ?machine=<name>
curl -s -H "$H" $P/api/map                                     # what depends on what, with states
curl -s -H "$H" $P/api/needs                                   # what each function needs (backups, app updates, DNS, ...) and what is missing
curl -s -H "$H" $P/api/usage/machine/web01                   # what refers to it and what it refers to (also module/, job/): look before you remove
curl -s -H "$H" $P/api/vms/web01/copy                        # draft for a machine like this one, and what it leaves out; saves nothing
curl -s -H "$H" -H "$J" -X POST $P/api/machines/web01/rename -d '{"name":"shop"}'   # never rename a file by hand: secrets, jobs and notes go by the name
curl -s -H "$H" -H "$J" -X POST $P/api/machines/tags -d '{"machines":["web01","web02"],"add":["prod"]}'
curl -s -H "$H" $P/api/variables                             # every input value per VM and where it comes from
curl -s -H "$H" -H "$J" -X POST $P/api/drift/adopt -d '{"vm":"web01","field":"memory","expected":4096}'   # expected = the item's `current`; 409 if Proxmox changed
curl -s -H "$H" -H "$J" -X POST $P/api/jobs -d '{"action":"image-build","target":"ubuntu-24.04"}'
curl -s -H "$H" -H "$J" -X POST $P/api/jobs -d '{"action":"updates"}'            # check pending updates
curl -s -H "$H" -H "$J" -X POST $P/api/jobs -d '{"action":"upgrade","target":"web01","options":{"apt":true,"docker":true,"reboot":false}}'
curl -s -H "$H" -H "$J" -X POST $P/api/jobs -d '{"action":"upgrade","target":"web01","options":{"apt":false,"docker":false,"force_reboot":true}}'   # only a reboot, in any case; `reboot` = only when the machine asks for it. A physical host goes down with everything on it
curl -s -H "$H" -H "$J" -X PUT $P/api/job-defs/nightly -d @nightly.json   # create/update a job
curl -s -H "$H" -H "$J" -X POST $P/api/job-defs/nightly/run -d '{"params":{}}'
curl -s -X POST -H "X-Proxer-Token: pxj_..." $P/api/hooks/jobs/nightly   # webhook (job's own token)
```

| Endpoint | Purpose |
|---|---|
| `GET /api/schema/{vm,host,image,module,settings,baseline,job,integration,certificate,subnet,app,app-set}` | JSON Schema of each file type |
| `GET/PUT /api/settings` | settings |
| `GET /api/git-remote`, `POST /api/git-remote/{test,sync,key}`, `DELETE /api/git-remote/host-keys` | the workspace's git remote: status (public key, last push, pending commits, last error), connection test, push now, new key pair, forget host keys (all but the GET: admin) |
| `GET/PUT /api/documentation/folder`, `POST /api/documentation/folder/{test,write,choice,key}` | a vault that gets the documentation: a folder on a machine, or a git repository (all but the GET: admin) |
| `GET /api/modules`, `GET /api/modules/{id}` | modules, inputs, lint errors, YAML, usage |
| `PUT/DELETE /api/modules/{id}`, `POST /api/modules/validate`, `GET /api/step-types` | write and lint workspace modules |
| `GET/PUT /api/baseline` | modules every VM gets |
| `GET/POST /api/vms`, `GET/PUT/DELETE /api/vms/{name}`, `POST /api/preview` | VMs |
| `GET/POST /api/hosts`, `GET/PUT/DELETE /api/hosts/{name}`, `GET .../bootstrap`, `POST .../check`, `POST .../forget-key` | physical hosts |
| `POST /api/hosts/{name}/analyze`, `GET .../analysis`, `POST .../import {modules, stacks, confirm}` | what runs on a host, and taking it into the spec (manual only) |
| `GET /api/plan`, `POST /api/plan/preview`, `GET /api/drift`, `POST /api/drift/adopt` | plan (all, or one unsaved VM) and drift |
| `GET /api/guests`, `POST /api/guests/<vmid>/appliance` | machines on Proxmox that are not in Proxer; link one as an appliance |
| `GET /api/import/vms`, `POST /api/import/vms/preview`, `POST /api/import/vms`, `POST /api/vms/<name>/manage` | import existing Proxmox VMs; hand one over (adds the `proxer` tag) |
| `GET /api/rollout[?vm=]` | what a deploy would do, by stage: commits since the last rollout, Proxmox plan, modules per guest, last drift check |
| `GET /api/sizing` | what each VM and container used in 30 days and a better size (`suggested`); `POST` with `{machines: {name: {cores, memory_mb}}}` saves sizes in one commit |
| `GET /api/space` | how full the disks of the machines and the storages of Proxmox were at the last `space-check`, and the jobs that check it |
| `GET /api/service-checks[?history=true]` | do the services answer: last result of every service check per machine |
| `GET /api/vulns[?severity=&fixable=]` | known vulnerabilities from the last scan (part of the `updates` run) |
| `GET /api/updates`, `GET /api/vms/{name}/updates` | last update check (apt, reboot, docker) |
| `GET /api/images`, `PUT/DELETE /api/images/{id}` | images with built versions (DELETE: 409 while a VM uses the image or it is `default_image`) |
| `GET /api/images/catalog`, `POST /api/images/preview` | images of the hub to add; the cloud-init vendor data a build of the posted image would use |
| `GET/POST /api/secrets`, `GET/PUT/DELETE /api/secrets/{name}`, `POST /api/secrets/{name}/reveal`, `POST /api/secrets/generate`, `GET /api/secrets/audit`, `GET /api/secrets/usage` | secret store: metadata, create/change/delete, value (needs read access to the entry's environment), random value, audit trail, where entries are used |
| `GET /api/secret-approvals`, `POST /api/secret-approvals/{approve,revoke}` | which module may use which secret where: state of every use; decide about one (`{place, module, secret, version}`) |
| `GET/POST /api/secret-envs`, `PUT/DELETE /api/secret-envs/{id}` | secret environments (writing: admin) |
| `GET/PUT/DELETE /api/onepassword`, `POST /api/onepassword/{check,sync,resolve}`, `PUT /api/onepassword/sharing`, `GET/POST /api/onepassword/tidy` | 1Password as the secret store (admin; a token may only look and sync) |
| `GET/POST /api/users`, `PUT/DELETE /api/users/{name}` | logins and roles (admin) |
| `GET /api/auth/me` | who this token is, its scope, and whether its deletions need approval |
| `GET /api/deletions`, `GET /api/deletions/{id}` | what this token asked to delete and what a person decided |
| `GET /api/schedules` | every cron trigger (jobs, image rebuilds, drift) with next/last run; read-only, a schedule is a `triggers.schedules` entry of a job |
| `GET/PUT/DELETE /api/job-defs/{id}`, `POST /api/job-defs/{id}/run` | job definitions and runs (`{"params": {...}}`) |
| `POST /api/job-defs/{id}/step` | change or remove one step like `dns-record` or `proxy-host`: `{step, options}`, `step` as it is now, `options: null` removes it |
| `POST/DELETE /api/job-defs/{id}/token` | the job's trigger token (shown once) for `POST /api/hooks/jobs/{id}` |
| `POST /api/job-defs/preview-hosts`, `POST /api/cron/preview` | which hosts a scope matches; next cron runs |
| `GET/POST /api/discord/webhooks`, `POST /api/discord/test` | Discord webhook URLs in the vault (names only) |
| `GET /api/integrations`, `GET /api/integrations/types`, `GET/PUT/DELETE /api/integrations/{id}` | connections to external applications, each with `health` (does it answer) and `alerts`; one DNS connection comes with its last DNS check (`dns.items`: `ok`, `create`, `update`, `conflict`, `delete`, `foreign`), the records Proxer owns and the ones it wants |
| `POST /api/integrations/{id}/test`, `POST /api/integrations/{id}/dns/adopt` | connection test (`{ok, message}`; body = an unsaved connection to test that instead); take over a conflicting DNS record |
| `POST .../dns/records`, `POST .../dns/machines`, `POST .../dns/to-job`, `POST .../proxy/hosts`, `POST .../proxy/to-job` | a record, records for machines or a proxy host as a new step of the job `dns-records` or `proxy-hosts`; move the entries of the connection there |
| `GET /api/integrations/{id}/proxy`, `GET .../proxy/options`, `POST .../proxy/adopt`, `GET .../proxy/import`, `POST .../proxy/import/preview`, `POST .../proxy/import` | proxy connection: last check (`report.items`, `report.certificates`), wanted hosts and what Proxer owns; NPM's certificates and access lists for references; take over a conflicting host; import existing hosts (candidates, preview, confirm) |
| `GET /api/status`, `GET /api/vms/{name}/status`, `GET /api/nodes` | live status |
| `GET /api/doctor` | readiness checks |
| `GET /api/integrations/{id}/nas`, `GET .../nas/overview`, `POST .../nas/adopt` | NAS connection: last check (`report.items`); live state (pools, disks, alerts, load); take over a dataset or share |
| `POST .../nas/folder`, `POST .../nas/to-job` | a folder as a new step of the job `nas-shares`; move the entries of the connection there |
| `GET/POST /api/apps`, `GET/PUT/DELETE /api/apps/{id}`, `POST /api/apps/preview`, `GET /api/app-sets`, `GET/PUT/DELETE /api/app-sets/{id}`, `POST /api/app-sets/check`, `/api/app-sets/draft` (a template from a compose file or a running app) | apps and their templates |
| `POST /api/backups/proxmox-jobs {enabled?}` | compare the backup jobs in Proxmox with the schedules now, or switch them on or off (admins) |
| `GET /api/backups`, `GET /api/backups/servers/{id}`, `GET/POST /api/backups/setup` | backups per machine with a state; a backup server read now; the guided setup |
| `GET /api/restore-tests`, `GET /api/restore-tests/{id}`, `POST .../look`, `.../notes`, `.../finish` | restore tests with their reports; a kept copy: look (read-only), note, delete |
| `POST /api/jobs {action, target, options}` | `plan`, `apply`, `deploy`, `configure`, `check`, `destroy`, `drift`, `space-check` (how full are disks and storages; options `max_used` percent, `storages`), `service-check` (ask the service checks of a machine, empty = all), `service-user` (move Proxer's login on a machine to `proxer`), `module-remove` (target machine, `options.module` = id or `<id>@<instance>`: runs the module's `remove` steps, then takes it out of the spec), `app-install` (option `backup`: an update of the app backs up its machines first, false = without), `app-remove` (target = app id), `image-build`, `power` (`options.action`: start, stop, shutdown, reboot, reset), `updates` (option `vulns`), `upgrade` (target VM or `options.all`; options `apt`, `packages`, `docker`, `stacks`, `prune`, `reboot`, and `pilot` + `health_timeout` for a staged update), `dns-check`, `dns-apply` (target connection id or empty; option `delete`), `proxy-check`, `proxy-apply` (the same for proxy connections), `nas-check`, `nas-apply` (the same for NAS connections), `pbs-check`, `pbs-apply` (the same for backup connections, no option), `vm-backup` (target machine or empty = every one; options `storage`, `mode`), `restore-test` (target machine; options see Backup connection), `certificate` (target certificate id, empty = every due one; option `force`); `apply`/`deploy` options: `allow_destroy` + `destroy_vmids`, `allow_replace`; `apply`, `deploy`, `configure`, `check`, `power`, `updates` and `upgrade` take `options.machines` (a list) instead of a target; `configure`, `check` and `deploy` take one of `part` (`baseline`, `own`), `only` (module ids) and `app` (id) to do only that |
| `GET /api/states` | the one state of every machine and app, with `reason` and `next` (what to do about it); `restart` says why a machine has to be rebooted, whatever its state |
| `GET /api/jobs`, `GET /api/jobs/{id}`, `GET /api/jobs/{id}/stream`, `GET /api/jobs/{id}/output/{n}`, `POST /api/jobs/{id}/cancel\|rerun` | runs (SSE stream; `pipeline` = stage/step/host status; `output/{n}` = command and full output of the step whose event has this `n`) |
| `GET /api/files`, `GET /api/history`, `GET /api/history/{hash}` | workspace files, git log, one commit (files, a bounded diff each, the runs started from it) |
| `GET`, `POST /api/history/{hash}/restore` | `?path=`: preview; POST `{path}`: a machine, host, job or baseline file as it was then, as a new commit |
| `GET /api/audit` | who changed or started what, newest first (admin token; filters `actor`, `area`, `via`, `q`) |
| `GET /api/history/pending` | saved but not committed yet (git failed); a save answers with the header `X-Proxer-Commit`: short hash, `unchanged` or `pending` |

Runs that only read, and changes to different machines, go at the same time (up to `parallel_runs`). When another run is
in the way, `POST /api/jobs` (or a job run, or a rerun) answers 409 until that has ended. With `"queue": true` in the body
it waits for its turn instead (status `queued`, `waiting: true`, `position`, `waits_for`, `waits_why`); cancelling takes it out of the queue. The drift
and update checks of the settings' intervals do not count towards `parallel_runs`, and later runs may pass one that waits
(for 15 minutes at most). A full queue (20 runs) still answers 409. Its body names the run in the way (`job`: `{id, action, target}`).
