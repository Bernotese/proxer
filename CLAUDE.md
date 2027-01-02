# CLAUDE.md

Guidance for Claude Code (and other AI agents) working in this repository.

## What Proxer is

A single LXC container on a Proxmox VE host (8.4+ / 9) that manages a homelab: VMs, LXC containers, OS images
(cloud image → template) and software on the guests, from one web UI, one REST API and one git
repository (the "workspace"). Since v0.2 it has its **own engine**: Proxmox is driven through its
REST API, guests are configured over SSH with small YAML modules. There is no Terraform, no
Ansible, no database and no state file. The workspace in git is the desired state, Proxmox is
read live as the actual state.

Read first: [docs/architecture.md](docs/architecture.md) (design, data flow, API table),
[docs/engine-plan.md](docs/engine-plan.md) (plan and roadmap, section 14 = what is done, open and decided against),
[docs/modules.md](docs/modules.md) (module format), [docs/hub.md](docs/hub.md) (the hub: contract of index, lock file,
API and migration),
[docs/app-sets.md](docs/app-sets.md) (apps and what they are made from), [docs/hermes.md](docs/hermes.md) (Hermes Agent on the MCP server;
a new writing tool may need a rule there, a test checks it), [docs/user-guide.md](docs/user-guide.md),
[docs/first-deploy.md](docs/first-deploy.md), [docs/reference.md](docs/reference.md) (installer, paths,
environment variables, CLI), [docs/development.md](docs/development.md), [docs/ci.md](docs/ci.md).
The README is the short overview with screenshots; details belong in `docs/`.

## Layout

```
backend/                 Python 3.11+ package `proxer` (FastAPI + Pydantic), pyproject.toml
  proxer/main.py         FastAPI app, all /api routes, serves the built UI from proxer/static/
  proxer/models.py       Pydantic models for every workspace file (VM, Host, Image, Baseline, JobDef, Integration,
                         Certificate, Subnet, App, EnergyConfig, Settings)
                         and the strict option models per action (check_options)
  proxer/yamlcache.py    YAML reading for the workspace: a text that was read before is not parsed again (no secrets)
  proxer/store.py        Workspace git repo: read/write YAML, commit, migrations of old workspaces
  proxer/gitsync.py      Mirror of the workspace in a private git repository: own SSH key, push after every commit
                         (background thread), status; gitsync_api.py: its routes (/api/git-remote)
  proxer/vault.py        Secret store: .proxer/vault.enc (AES-256-GCM), environments, access levels, audit
  proxer/onepassword.py  1Password as the secret store (optional): vault.enc stays the working copy, a thread keeps both the same;
                         with two vaults API tokens read only what is shared (`vault.is_shared`, `Levels` in main.py), a new route that
                         could lead a token to a secret needs a look there; onepassword_api.py: its routes (/api/onepassword)
  proxer/onepassword_looks.py  Title, type, user name and address of the items there, from what the workspace says and never a guess. A new
                         provider whose secret is an API token sets `token = True`
  proxer/grants.py       Approvals: which module (in which version) may use which secret where; asked by every run
  proxer/proxmox.py      httpx client for the Proxmox REST API
  proxer/jobs.py         JobRunner: the runs, several at once when they cannot meet, a queue for those that wait (`queue`), log + structured events, the last ones kept (`keep_runs`; successful scheduled runs: 10 per schedule), SSE
  proxer/claims.py       What a run has for itself while it goes, and which runs go together (`parallel_runs`). A new action goes
                         alone until it is in one of the tables there (a test lists those that do)
  proxer/pipelines.py    Runs a job definition (stages, steps, host scopes, params), trigger tokens, hook limiter
  proxer/certificates_api.py  Routes of the certificate definitions (/api/certificates)
  proxer/import_api.py   Routes of the Proxmox import (/api/import/..., /api/vms/{name}/manage, /api/plan/preview) and of the
                         machines that are not Proxer's (/api/guests: listed to look at, linked as an appliance)
  proxer/image_api.py    Routes for newer image versions (/api/image-updates): where the workspace has the image, save it
  proxer/history_api.py  An older version of a file back as a save of today, one new commit (/api/history/{commit}/restore): only
                         machines, hosts, jobs and the baseline, nothing is removed, the history is never rewritten
  proxer/machines_api.py  Routes for machines as a whole: rename, the draft for a copy, tags of several (/api/machines/...)
  proxer/rename.py       Another name for a machine, everywhere Proxer knows it by the old one; journal .proxer/rename.json, only ever
                         rolled forward. A new state file or field that holds a machine's name = a line there
  proxer/hosts_api.py    Routes of the physical hosts (/api/hosts): inventory, bootstrap package, check, import
  proxer/rollout.py      Rollout preview by stage (spec, Proxmox, guests, verify) for GET /api/rollout
  proxer/capacity.py     What of a plan does not fit on Proxmox (memory, cores, disk, a taken address): warnings for
                         /api/plan/preview and /api/rollout, they stop nothing
  proxer/openchanges.py  What is saved but not rolled out (GET /api/open-changes, the bar on every page): the note
                         .proxer/rolled-out.json, kept by runs, plans and guest checks
  proxer/sizing.py       The page Optimization (/api/sizing): load of 30 days and a better size; the thread that asks the machines for their
                         real memory (Proxmox counts the file cache of a VM as used)
  proxer/states.py       The one state of every machine and app, with the reason and the next step (GET /api/states); src/states.ts has the
                         words. Every page takes it from there
  proxer/ai/             The AI mode: a small language model in Proxer's own container (here.py), the chat and the opening of the
                         daily summary. contract.py, guard.py and the prompt in intro.py belong to the trained model: change them only with a
                         new measurement. view.py: what it reads; cards.py: from a proposal to a card, and what a confirmed one
                         does (a new kind = `_propose_<x>` and `_do_<kind>`); direct.py: a simple question answered from what was
                         read, without a second round (when in doubt: ""); wish.py: the prompt for a large model
                         when the hub has nothing (it leaves the network); manual.py: sections of the user guide; switch.py, api.py
  proxer/servicechecks.py  Results and 24 h history of the modules' service checks, and the thread that asks them again
  proxer/connectionchecks.py  Do the external services behind the connections answer, are they as wanted, has the NAS an alert: the
                         thread that asks, what is known (`health` in integrations.json) and what is news. Reads only
  proxer/deployedapps.py  The apps another system deploys (deployz): the last look, their states and alerts; never in the workspace
  proxer/connectionuse.py  What depends on each connection (GET /api/integrations?uses=true, the page External services): counts from
                         whatruns.py, and the jobs, apps and certificates that name it
  proxer/scheduler.py    Starts due triggers (job schedules, image `schedule:`, drift and update check intervals, certificate renewal)
  proxer/notify.py       Sending to a Discord webhook, and the summary of new findings
  proxer/notifications.py  Global channels (Discord, Telegram, ntfy, SMTP, webhook) and their events, sent by one worker thread; a new
                         event = an entry in models.NOTIFY_EVENTS + `notifier.emit(...)`;
                         notifications_api.py: status, test message, checks of the channels' secrets
  proxer/summary.py      The daily summary (GET /api/summary, event `summary`): facts with a level by fixed rules, in English and German
                         (`TEXTS`, a test compares them), when it is sent, and messages of agents (POST /api/messages). Its short
                         form is a contract with a language model (docs/reference.md): fields are only added
  proxer/variables.py    Every input value per machine and its source (GET /api/variables)
  proxer/ipam.py         Subnets: who uses which address, the next free one (probed), `subnet` of a network card ->
                         address; ipam_api.py: its routes (/api/subnets)
  proxer/usage.py        What uses what: direct references of machines, modules and jobs (GET /api/usage/{kind}/{id})
  proxer/whatruns.py     What runs where: per machine its apps, modules, DNS records, proxy hosts, NAS folders and jobs, each
                         with where it is written down (GET /api/what-runs)
  proxer/labmap.py       The map (GET /api/map): `connections(store)` = what depends on what, from the workspace alone and in a fixed
                         order; `States` = how each part is, from results that are there already. The two do not mix
  proxer/dashboard.py    The dashboard of the services (GET, PUT /api/dashboard): tiles made from the parts of the map, the proxy hosts
                         and Proxmox, arranged by dashboard.yaml, which holds only what differs
  proxer/widgets.py      What the widgets on it say about Proxer, from results that are there; `OPEN` = what of it the lasting link shows.
                         A new widget = a method `_w_<kind>`, models.WIDGET_KINDS, WIDGETS in serviceDashboard.ts and WIDGET in board.ts
  proxer/energy.py       What the devices behind smart plugs use and cost (energy.yaml, GET /api/energy): sums and history from the hours
                         Home Assistant keeps, in memory only; what is not known stays null, never a guess. energy_api.py: its routes
  proxer/logos.py        The logos of its tiles: fetched by a thread, kept in .proxer/logos/; none is part of the repository
  proxer/kiosk.py        The lasting link to that dashboard (GET /api/kiosk, no login, one key; GET, POST, DELETE /api/dashboard/link):
                         `shared` names every field it shows
  proxer/documentation.py  The homelab as notes for Obsidian (path -> text), from the workspace alone; each field on a page is
                         named there, nothing is written that is not. markdown.py: escaping, links, tables, file names;
                         pagesecrets.py: is a value of the secret store on a page; documentation_api.py: its routes
                         (/api/documentation)
  proxer/notesfolder.py  Those pages in a vault folder on a machine (`documentation` in proxer.yaml): the thread that writes, what is
                         known (.proxer/documentation.json), choices of the user; notesfolder_remote.py: the program that runs on
                         the machine as the owner of the folder (standard library, Python 3.8+)
  proxer/notesgit.py     The same in a private git repository (`documentation.url`): a checkout of `Homelab/` for one attempt, one
                         commit, never forced; key and known hosts through gitsync.GitSsh
  proxer/needs.py        What each function needs and what is missing (GET /api/needs, the page Requirements, "Good to know" on
                         the pages): texts in FEATURES, one `needs_<id>` per function; a new function that rests on another part =
                         an entry there and a row in the user guide (a test compares them)
  proxer/checks.py       The checks that repeat (GET /api/checks, the page Checks): switch, last result, who is told. A new check
                         = an entry in CHECKS and a method for its result
  proxer/updatecheck.py  Read-only check before an update of Proxer itself (GET /api/update); it starts nothing
  proxer/releasenotes.py  The notes of a GitHub release as plain text, its breaking changes apart
  proxer/selfupdate.py   The update from the web UI: whether it can start, the request to root's program, how it goes (/api/update/start,
                         /run), and the daily look for a release. The page of the old version reads the answer of the new one: keep its names
  proxer/integrations/   Connections to external applications: registry + Provider/DnsProvider/TxtProvider
                         (__init__.py, dns.py), ProxyProvider (proxy.py), NasProvider (nas.py), the shared HTTP client
                         (http.py) and WebSocket (ws.py), EnergyProvider (energy.py), the backup server (pbs.py), one file per provider (pihole, adguard, technitium, unifi, cloudflare, npm,
                         truenas, homeassistant = only read, deployz = its apps, read only (contract in apps.py), web = any address or port, only watched); certificates set their TXT records through txt_provider()
  proxer/hub.py          Hub client (docs/hub.md): indexes and their cache, archive rules, hub.lock.yaml, states,
                         install / update / remove, images, sets, upload; hub_api.py: the /api/hub routes
  proxer/hub_snapshot/   Copy of the official hub inside the package (index.json + archives); `make hub-snapshot`
  proxer/apps_api.py     Routes of the apps and of their templates, called app sets in files and routes (/api/apps, /api/app-sets); docs/app-sets.md
  proxer/dns_api.py      Routes of the DNS records of a connection (/api/integrations/{id}/dns/...: add, move into a job, take over)
  proxer/proxy_api.py    Routes of the proxy hosts of a connection (/api/integrations/{id}/proxy...: last check,
                         editor options, take over, import with preview)
  proxer/nas_api.py      Routes of a NAS connection (/api/integrations/{id}/nas...: last check, live overview, take over),
                         the NFS shares for machines (/api/nas-shares), updates of the NAS (/api/nas-updates)
  proxer/nasbackup.py    Copies of Proxer's own backups on an NFS share (`own_backup` in proxer.yaml): copy, compare, thin
                         out, fetch; nfs3.py: the small NFSv3 client (an unprivileged container cannot mount);
                         own_backup_api.py: its routes (/api/own-backup)
  proxer/ownconfig.py    The configuration of the service itself (/etc/proxer/proxer.env): the entries the UI may write, each with
                         its format (the file is sourced as shell); webcert.py: the web UI's certificate; restart.py: runs the web
                         server and restarts it through systemd; ownconfig_api.py: their routes (/api/own-config)
  proxer/backups_api.py  Routes of the machine backups (/api/backups: overview, backup server, guided setup)
  proxer/restoretests.py  Reports of the restore tests, and the thread that deletes leftover copies; restore_api.py: its
                         routes (/api/restore-tests)
  proxer/mcp.py          MCP server (POST /api/mcp): each tool is one in-process REST call. A new route needs a
                         tool there or an entry in NOT_TOOLS with the reason (a test checks it); mcp_guide.py:
                         the workflow texts of the `guide` tool, update them with a new feature
  proxer/drafts.py       New machines and apps that were begun and not saved (/api/drafts), outside of git; passwords are taken out here,
                         not in the browser. src/drafts.ts keeps a form while it is filled in
  proxer/deletions.py    Deletions of a token with `approve_deletes` wait for a person: what deletes, in tables. A new writing
                         route or action needs an entry there (a test checks it); deletions_api.py: its routes
                         (/api/deletions) and the hook in the login guard
  proxer/access.py       Machine groups: which account or token reaches which machines (request gate, run gate);
                         a new route is closed to limited accounts until it is listed there; access_api.py: its routes
  proxer/oidc.py         Login through an OpenID Connect provider (optional); oidc_api.py: its routes
  proxer/auth.py         Users and roles (scrypt), signed session cookie, API tokens with scopes, lockout
  proxer/cli.py          `proxer serve|passwd|user|token|doctor|trust|set|plan|apply|deploy|configure|
                         drift|services|dns check|dns apply|proxy check|proxy apply|nas check|nas apply|
                         pbs check|pbs apply|vm-backup|app list|install|remove|image build|cert issue|renew|list|
                         hub list|install|update|remove|refresh|backup|restore|version` (+ `acme-hook`, called by Certbot)
  proxer/logs.py         Logging setup: levels, redaction of secrets, in-memory buffer for /api/logs
  proxer/auditlog.py     Audit log (.proxer/audit.jsonl): who changed or started what. A new writing route needs a line in
                         ACTIONS or, when it changes nothing, in NOT_RECORDED (a test checks it); what the path does not
                         name, the handler adds with `auditlog.note(...)`, never a value; audit_api.py: its route
  proxer/doctor.py, backup.py, config.py
  proxer/statefile.py    The small JSON state files (users, tokens, ...): a corrupt one is moved aside and not read; the caller gets the default, so e.g. no API token works until it is recovered
  proxer/builtin/        Modules that are part of Proxer and in no list: proxer-users (the area Users), proxer-ai (the model, on a machine 0.33 made); Store.selections adds them
  proxer/AGENTS.workspace.md  Copied to the workspace as AGENTS.md on every start
  proxer/engine/
    vms.py               Desired vs actual per VM (incl. data disks on scsi10+), plan, VMApplier, replace, destroy,
                         adopt
    containers.py        LXC containers (`type: container`): config, system templates, volumes, first login
    pveconf.py, download.py  Proxmox config strings; the verified download
    importer.py          First import of existing Proxmox VMs (candidates, preview, hand-over)
    hosts.py             Physical hosts: bootstrap package (bootstrap.sh) and connection check
    analyze.py           What runs on a physical host, and its import (only when a person asks)
    modules.py           Load + lint modules, ordering (requires/order), check/fix, handlers, facts
    explain.py           What a module does, in words, read from its steps (GET /api/modules): effects, a sentence per step, which
                         input goes where. Nothing is rendered or guessed; a new step type or parameter = a case there
    steps.py             The ten step types: package, apt_repo, file, template, directory, line,
                         download, service, user, command
    appsets.py           Apps: format of their templates (`set.yaml`), lint, from an app to its modules (Store.selections), what a compose file starts
    appupdate.py         What an app-install changes about an app that runs; no jump of a database's major version
    setdraft.py          A draft of an app's template from a compose file or from what runs in Docker on a machine
    setshare.py          An app for others: private values out, archive, pull request to a hub on GitHub
    takeover.py          A new app takes modules over from the machine's own list: answers, secrets, what would change
    survey.py            What is on a machine that an app could use: Docker, database servers, storage (reads only)
    offers.py            Which of it fits an app, with reasons (POST /api/apps/offers)
    publish.py           The address of an app: its DNS record, proxy host and certificate (added to dns.py and proxy.py)
    images.py            Cloud image → verified download → build VM (import-from) → template, one per image
    steplog.py           What each step of a run printed (`.proxer/run-output/<run>.jsonl`, route /api/jobs/{id}/output/{n}), also while it
                         goes: whatever changes something on a machine runs it through `recorded(...)`
    masking.py           Secrets out of a text before it is logged, saved or shown: plain, quoted, base64, hex, wrapped over lines
    freesteps.py         Job steps of one's own: command, http, wait; where params and secrets may go in them
    declared.py          What job steps declare (nas-share, dns-record, dns-machines, proxy-host): find it in all jobs, add, move
    dns.py               DNS records on connections: wanted records, diff with ownership, apply, take over
    proxy.py             Proxy hosts on Nginx Proxy Manager: diff with ownership, store certificates (upload,
                         renewal, cleanup), apply, take over, import of existing hosts
    nas.py               Datasets, volumes, NFS and SMB shares on a NAS (TrueNAS): diff with ownership, apply, take over
    backups.py           Machine backups: a backup server's settings (check, apply), vzdump runs (one task per node), overview per machine
    backupjobs.py        The backup jobs in Proxmox (Datacenter > Backup) that Proxer keeps like the job definitions, when it may
    restore.py           Restore a machine in place from one of its backups, after a backup of its current state
    restoretest.py       Restore test: a backup as an isolated copy, checked and deleted; restore-net.sh: its network
                         (install/proxer.sh carries a copy, a test compares them)
    updates.py           Pending apt/docker updates over SSH, the upgrade run
    imageversions.py     Newer versions of container images with a fixed tag: compare tags, ask the registry, write one
    vulns.py             Vulnerability scan: package inventory matched against OSV.dev
    certs.py             Let's Encrypt: Certbot run (DNS-01 with hooks), renewal timing, vault entry, deploy job
    dnscheck.py          Minimal DNS client: is a TXT record on the zone's authoritative name servers
    space.py             Space check: disks of the machines (df) and storages of Proxmox, the last result, and trends from its history
    sizing.py            What counts as too large or too small, the probe of the memory, its history (.proxer/sizing.json)
    servicechecks.py     Service checks of a module (http, tcp, service, command): lint, script, asking
    bundle.py            The checks of a module in few SSH calls; a step's questions beyond the first: `Step.more()`
    parallel.py          Several machines at once (`each`), only for what reads; `Settings.parallel_machines`
    ssh.py               OpenSSH client wrapper, one shared connection per guest (LocalConnection for tests)
    cron.py              Cron parser; service.py: the Engine object used by API, jobs and scheduler
  tests/                 pytest; fakepve.py = in-memory Proxmox VE 9 API via httpx.MockTransport;
                         hub012/ = the modules and images Proxer 0.12 carried, as fixtures: hub012.py installs
                         from it, conftest.py fills every workspace a test creates (`@pytest.mark.empty_workspace`: not);
                         fakedns.py = fakes of the DNS products' APIs, fakenpm.py = Nginx Proxy Manager,
                         fakepbs.py = Proxmox Backup Server, faketruenas.py = TrueNAS (a real WebSocket server), fakedeployz.py = deployz, fakehass.py = Home Assistant, fakeonepassword.py = 1Password, fakenfs.py = an NFSv3 server;
                         fakehub.py = a hub published from tests/hub/,
                         fakesmtp.py = a mail server; workspace012/ = a workspace as 0.12 left it (migration test)
frontend/                React 19 + TypeScript + Vite; builds into backend/proxer/static/
  src/api.ts             Typed fetch wrapper for every endpoint (holds GETs while the session is expired);
                         src/types.ts mirrors the Pydantic models
  src/nav.ts             The areas of the side bar and their pages (tabs); components/Navigation.tsx draws them. A new page
                         = a line there, an address that
                         moves = a line in MOVED; components/Views.tsx: the switch between the sides of one page
  src/lazyPages.tsx      Every page is a file of its own, loaded when it is opened or when the browser is idle. A new page = a line there
  src/answers.ts         The last answers of the lists: `seen(url)` is what a page starts with, forgotten with every write
  src/motion.ts          The sliding marker of tabs and side bar, the fade of a new page
  src/router.ts          Tiny hash router (no react-router), useDirtyGuard for unsaved changes
  src/docTargets.json    Every page of the documentation the UI links to; docs.ts reads it, components/DocsLink.tsx is the link.
                         A text that explains belongs there, not on the page (docs/ui-design.md, "Texts and the documentation")
  src/hub.ts             Hub helpers (state of a module, version compare, useHub); the hub UI is pages/Hub.tsx
                         (catalog view, preview/update/remove/upload dialogs) and components/Setup.tsx (first login)
  src/jobActions.json    The actions of a job step in groups, one line each; src/jobTemplates.json: the templates of "New job"
                         (backend/tests/test_job_templates.py saves each through the API). A new action = a line in the first
  src/changes.ts         A changed setting in words: LABELS, units, lists, hidden secrets; components/FieldDiff.tsx draws it. A new field = a line there
  src/textDiff.ts        The lines of a diff: numbers, marked words, folded parts; components/DiffView.tsx draws it
  src/openChanges.ts     The changes that are not rolled out, one answer for the whole app; components/OpenChangesBar.tsx
  src/pages/rolloutParts.ts  What is open, by baseline, apps and machines, and the runs a selection takes; components/RolloutParts.tsx
  src/pages/runSteps.ts  The steps and the line per machine of a run, from its events; components/RunResult.tsx, RunSteps.tsx
  src/todo.ts            What there is to do about a machine or an app, each with its link (the column To do, the badges of the machines). A new
                         task = a line there, never a word of its own on one page; components/Todo.tsx draws it
  src/stateList.ts       useStateList(): the rows of a list that need somebody, and those that are fine, folded; components/StateList.tsx draws it
  src/updateList.ts      The page Updates without its looks: what is open on a machine, how urgent, why it needs a reboot; components/RebootDialog.tsx
  src/vulnList.ts        The vulnerabilities without their looks: which machines and packages share a row, the order, what to do; pages/Vulns.tsx
  src/runs.ts            useActiveRuns(): the runs in the side bar, from every answer of the list of runs whoever asked
  src/labmap.ts          The page Map without its looks: what stands where, needs and needed by, what to look at first, the lines
  src/aiMode.ts          The AI mode without its looks: is it on (side bar), values of a card; pages/Chat.tsx, components/ChatCard.tsx, AiCard.tsx (the switch)
  src/conversation.ts    useConversation(): the own conversation with the model, for the chat and for the search (components/CommandPalette.tsx, PaletteAnswer.tsx)
  src/board.ts           Where things stand on that dashboard: 12 columns, moving, resizing, making room, narrow screens. Pure functions
  src/dashboard.css      Its looks, one block per theme; components/Board.tsx draws tiles and widgets, pages/DashboardEditor.tsx arranges them
  src/serviceDashboard.ts  The dashboard of the services without its looks: groups, themes, widgets, what a change writes; pages/ServiceDashboard.tsx
                         (`#/dashboard`, `#/dashboard/kiosk` without the shell, `#/kiosk/<key>` = the lasting link, without a login). pages/Dashboard.tsx is the overview
  src/proxerUpdate.ts    The newer release of Proxer for the line in the side bar (admins)
  src/reconnect.ts       For what restarts Proxer while its page is open: keep asking, notice the new process
  src/login.ts           useLoginForm(): state of the login page and of the "session expired" dialog
  src/me.ts              Who is logged in; useRole() gives canWrite / admin / can(machine, right) for hiding
                         write actions
  src/pages/*.tsx        One page per area: Dashboard (start page, `#/`), Requirements, Documentation, VmList (`#/machines`: VMs, containers and hosts), LabMap + WhatRuns (`#/map`, `#/map/list`), Energy + EnergyDevices (`#/energy`, helpers in src/energy.ts), VmEditor, HostEditor (+ Host*), Rollout + Drift + Deletions, Sizing (`#/sizing`, "Optimization", helpers in src/sizing.ts), Checks + Schedules,
                         Images, Updates + Vulns, Jobs + JobEditor, ImportVms, Apps (`#/apps`: list and the page of an app) + AppForm (add and change; the helpers and the chain are in src/apps.ts), the network area (Subnets = Addresses, Dns, Proxy, Certificates; ConnectionPage), Storage (Proxmox storages, NAS) + Backups + RestoreTests, Runs, Modules + ModuleEditor + Hub, Secrets,
                         Integrations (= External services) + PickService + IntegrationEditor, Variables, CodeBrowser,
                         HistoryPage (the switch over History and Audit), Logs, Users, Account, Service (`#/service`: the service itself), Settings + Notifications (one file, settingsDraft.ts), ProxerUpdate, Login
  src/workspacePaths.ts  From a file of the workspace to the page that edits it (the links of History and Code)
  src/components/        Shared UI (ui.tsx, icons.tsx, CatalogFilter, ModuleInputs, PlanTable, RunButtons, LiveStatus,
                         SecretRef, CommandPalette, SessionExpired; looks.tsx: the one map of things to icon, hue and logo;
                         ModuleWork.tsx: what a module does, and its steps; Markdown.tsx: the small renderer of the notes;
                         MachineOverview.tsx: what runs on a machine, what happens when, last runs, users (first tab of its page);
                         Confirm.tsx: `ask()`, the one question before something goes; Saved.tsx: `saved()` for what is
                         saved the moment it is chosen)
install/                 Bash installers in the style of the Proxmox community scripts
  proxer.sh              Runs on the PVE host: storage, LXC, PVE user/role/token, then calls the next one.
                         Run again, it updates the existing container (snapshot, then `proxer-update`).
                         The storage is mounted by an `lxc.mount.entry` line: a bind mount as `mpN` blocks snapshots
  proxer-install.sh      Runs inside the container: build UI, venv, proxer.service, SSH key, backup timer;
                         on an update it saves a rollback point first and puts it back when a step fails
  proxer-self-update.py  Root's side of an update from the web UI, started by proxer-self-update.path: checks the service's
                         request as untrusted input and runs `proxer-update`; standard library only
  proxer-ai.py           The model of the AI mode as the user proxer-ai, started by proxer-ai.path when the service asks for it: downloads,
                         runs and deletes it; standard library only
  proxer-rollback.sh     Installed as `proxer-rollback`: puts a rollback point back
  release-signers        Public keys that sign releases; both installers carry a copy (release-signers.sh sync)
  proxer-template.sh
docs/                    English user and design docs
```

## Commands

```bash
# backend (from backend/)
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/ruff check .                 # lint (line length 120, rules E F W I B UP)
.venv/bin/pytest -q -n auto            # tests, one worker per CPU; needs git user.name/email configured
.venv/bin/pytest -q tests/test_vms.py -k plan   # single file / test

# dependency lockfile (repo root; needs uv: backend/.venv/bin/pip install uv)
make lock                              # after changing dependencies in backend/pyproject.toml; commit requirements.lock
make lock-upgrade                      # move all locked versions to the newest
make hub-snapshot                      # refresh backend/proxer/hub_snapshot/ from the official hub (network); commit it

# module lint of the test fixtures (what CI's modules:lint runs, from backend/)
.venv/bin/python -c "from pathlib import Path; from proxer.engine.modules import load_modules; print({k: v.errors for k, v in load_modules(Path('tests/hub012/modules')).items() if v.errors})"

# frontend (from frontend/)
npm ci
npm run lint                           # oxlint
npx tsc -b                             # type check
npm test                               # Vitest (src/**/*.test.ts(x), happy-dom); npx vitest = watch mode
npm run build                          # tsc + vite build into backend/proxer/static
npm run docs:check                     # do the linked pages of the documentation exist (network, or a path to its dist)

# dev servers (repo root)
make passwd                            # admin password for the dev backend (./dev-config)
make dev-backend                       # API on :8080, workspace in ./workspace
make dev-frontend                      # Vite on :5173, proxies /api to :8080

shellcheck install/*.sh backend/proxer/engine/*.sh .github/scripts/*.sh   # installers
.github/scripts/host-test.sh           # install/proxer.sh: storage mount and update snapshot, pct/pvesh stand-ins
.github/scripts/release-test.sh        # release manifest, its signature and their check in both installers
.github/scripts/release-signers.sh sync   # after changing install/release-signers: copies into the installers
.github/scripts/deps-audit.sh python   # known vulnerabilities in the lock files (needs pip-audit); also: npm
.github/scripts/install-test.sh        # a complete fresh install in a Debian 13 container (docker, ~5 min)
.github/scripts/update-test.sh         # the update from the web UI, with rollback, in such a container (docker, ~15 min)
```

## CI (`.github/workflows/ci.yml`, GitHub Actions)

`backend:lint` (ruff) · `backend:lock` (`backend/requirements.lock` matches `pyproject.toml`) ·
`frontend:lint` (oxlint + tsc) · `backend:test` (pytest, JUnit report) ·
`frontend:test` (Vitest, JUnit report) ·
`install:lint` (shellcheck, `host-test.sh`, `release-test.sh`) · `deps:python` and `deps:npm` (known
vulnerabilities in the lock files; nothing waits for them) · `install:test` (a fresh install in a Debian 13 container with systemd,
HTTPS on port 443) · `update:test` (an update from the web UI there, and one that is rolled back) · `modules:lint` (every module of the test fixtures loads without errors) · `package`
(UI build, then the wheel incl. UI and the hub snapshot, and the release manifest `SHA256SUMS`) · `release:upload` on
a branch `release/X.Y.Z` (signs the manifest and the tag with the secret `RELEASE_SIGNING_KEY`, GitHub release; fails without a key).
The workflow runs for pull requests, for pushes to `main`, for release branches, and weekly on `main`. Run the local equivalents
above before pushing.

Release: bump `__version__` in `backend/proxer/__init__.py` **and** `version` in
`backend/pyproject.toml`, merge, then push that commit as the branch `release/X.Y.Z`; CI creates
the signed tag `vX.Y.Z` (never push one by hand). The tag is what installs and
`proxer-update` fetch (newest tag by default, `PROXER_VERSION` pins one), with the Python
dependencies from `backend/requirements.lock` (hashes) and the UI's from `package-lock.json`.

**Breaking changes:** a pull request after which somebody has to do something, or that takes something away, gets the
label `breaking-change`; the generated release notes list it under "Breaking changes", and the page *Proxer update* has
the admin confirm it. Release notes written by hand need that section too ([docs/ci.md](docs/ci.md)).

## Conventions

- **Models first.** Every workspace file has a Pydantic model in `models.py`; the JSON Schema at
  `/api/schema/...` is generated from it. When a model changes, update `frontend/src/types.ts`,
  `AGENTS.workspace.md` and the relevant docs in the same change.
- **Everything in the UI goes through the API.** No UI-only logic that changes state.
- **Every spec change is a git commit** in the workspace (`Store` does this). Secrets never go
  into git: Proxmox token in `/etc/proxer/secrets.env`, secret module inputs and every other
  secret in the encrypted secret store (`.proxer/vault.enc`, key in `/etc/proxer/vault.key`).
- **Safety rules of the engine must hold:** only VMs tagged `proxer` are touched, and containers only with
  `proxer-ct` as well (Proxer's own container has just `proxer`); `destroy` and
  `replace` need `allow_destroy` / `allow_replace`; imported VMs (`imported: true`) are never replaced
  and stay untouched until they carry the tag; a job definition can never destroy or replace
  VMs (`allow_destroy` / `destroy_vmids` / `allow_replace` are refused in job steps); disks only grow; templates are
  tagged `proxer-image` + `img-<id>`. An appliance (`VM.appliance`, from its image) is never logged in to: whatever
  connects to a guest asks `Engine.hands_off()` first. A physical host is left alone until its first successful connection
  check, and nothing but a person's own call starts its application analysis. On DNS connections Proxer changes and
  deletes only records it
  owns (created or taken over); a foreign record is a conflict, never overwritten. The same holds for
  proxy hosts on a proxy connection (owned = created, imported or taken over); a certificate's private
  key goes to the provider and nowhere else (no log, report, event or state). On a NAS connection only owned datasets
  and shares are changed, only shares are ever removed, a volume only grows: there is no code that deletes data there, except for the oldest copies of
  Proxer's own backups (`nasbackup.py`: files named exactly like its archives, in the folder set as `own_backup`).
  Of the backup jobs in Proxmox only Proxer's own (`proxer-<job>`) are changed or deleted.
  A backup is never removed by Proxer: thinning out is the backup server's own job. A restore test deletes only its own
  copy (VM ID 99000-99099, the test's id in the description, not in the spec) and never starts one whose network cards
  are not all on `vmbrtest`. A restore (`vm-restore`) overwrites one named machine with one named backup, only with
  `allow_overwrite` and never from a job definition; it refuses to delete a disk no backup holds.
- **Modules:** check-then-fix, idempotent. Every `command` step needs `creates`, `unless` or
  `onlyif`; quote shell values with `| quote`. Proxer ships no modules: they live in the hub repository
  ([docs/hub.md](docs/hub.md)) and are installed into the workspace. `backend/tests/hub012/` holds fixtures only.
- **Tests** use `tests/fakepve.py` for Proxmox and `LocalConnection` / fake results for SSH;
  never a real host. Add a test with every engine or API change.
- **Logging:** `log = logging.getLogger(__name__)` per module (see `logs.py` for what each level
  means). Never log request bodies, SSH scripts, command output or anything from the secret store.
  A swallowed exception gets at least a `log.warning`/`log.debug` line.
- Python: type hints, `from __future__ import annotations`, ruff clean. TypeScript:
  oxlint clean, plain CSS in `index.css`.
- **Words:** there are *modules* and *apps*; "app set" and "set" stay in files, routes, CLI options and tool names and are not shown to
  people. A *job* is a job definition, a *run* is one execution (glossary in
  [docs/user-guide.md](docs/user-guide.md#glossary)); keep button labels and docs to it.
- **UI:** follow [docs/ui-design.md](docs/ui-design.md) (tokens, status lamps, shared classes,
  `useRole()` for write actions, `useDirtyGuard()` in editors);
  use CSS tokens, never raw colours, and keep fonts self-hosted (the CSP allows only 'self').
- Repo docs, code comments, commit messages and pull request texts are in **English**.
- Installer scripts are bash, `set -Eeuo pipefail`, shellcheck clean, must keep working
  unattended (`proxer.sh -y` with `PROXER_*` variables).

## Working rules for agents

- **Work through pull requests.** Branch from `main` (`feature/…`, `fix/…`, `docs/…`), commit,
  push and open a pull request. It is merged once the checks are green.
- **Read your own diff critically once more before you merge.** Green checks are what a merge needs; no review by an
  external service is asked for.
- `main` stays green. Never push directly to `main`, never force-push `main`.
- **On a real Proxmox host, touch only test VMs.** Do not stop, change, destroy or reconfigure
  other VMs/CTs, their storage or the host network. Test VMs must carry the `proxer` tag and be
  clearly test-named. Ask before anything on Proxmox that cannot be undone.
- **Never print secrets.** Do not `cat`, echo or log anything from `~/.secrets`,
  `/etc/proxer/secrets.env`, `.proxer/secrets.yml`, API tokens or SSH private keys; read them
  only into variables or pass them by file path.
- Several agents may work in parallel (e.g. live tests on Proxmox): use your own branch and
  worktree, don't reuse another agent's test VMs or jobs, and don't run `git stash pop`.
- Before fixing a finding from a review, check whether it is still open on `main`.
