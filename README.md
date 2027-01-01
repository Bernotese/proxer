# Proxer

Manage the VMs and LXC containers of your Proxmox homelab, their OS images and the software on them from one web UI,
with everything kept as plain YAML in a git repository.

**[Documentation](https://bernotese.github.io/proxer-docs/)** ·
[Quick start](https://bernotese.github.io/proxer-docs/start/quickstart/) ·
[Install](https://bernotese.github.io/proxer-docs/setup/install/) ·
[Update](https://bernotese.github.io/proxer-docs/operate/update/) ·
[Hub: modules, images and apps](https://bernotese.github.io/proxer-hub/)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/dashboard-dark.png">
  <img src="docs/screenshots/dashboard-light.png" alt="The overview: what needs you, and every machine with its state, services, load and last backup">
</picture>

## What it does

- **Machines.** Click a VM or LXC container together and see the plan before anything changes on Proxmox. Physical
  Linux machines can be looked after too.
- **Software.** Docker, Nginx, PostgreSQL, a firewall and more are modules from the [hub](https://bernotese.github.io/proxer-hub/), ticked per
  machine; your own is a few lines of YAML. Under **Apps**, [finished applications](https://bernotese.github.io/proxer-docs/software/apps/) such as GitLab, Paperless-ngx and Immich
  are set up with a few questions, with their address and backup.
- **Network.** Addresses, DNS records, reverse proxy hosts and Let's Encrypt certificates, on the systems you already
  run (Pi-hole, AdGuard Home, Technitium, UniFi, Cloudflare, Nginx Proxy Manager).
- **Storage and backups.** Backups to a Proxmox Backup Server with restore tests, and shares on TrueNAS.
- **Energy.** What your servers use and cost, measured by smart plugs in Home Assistant.
- **AI mode.** A chat with a small language model inside Proxer's container: ask about your machines, or change them in your
  own words. Nothing changes before you confirm it.
- **Staying healthy.** Service checks, drift, pending updates and known vulnerabilities per machine, jobs on a
  schedule or from a webhook, and a message when something fails.
- **Infrastructure as code.** Every change in the UI is a commit of readable YAML in git. The same can be done through
  the REST API, the CLI or an [AI agent](https://bernotese.github.io/proxer-docs/ai/overview/) (MCP server).

Proxer runs in one LXC container on the Proxmox host (Proxmox VE 8.4+ and 9) and manages Ubuntu and
Debian guests. The full list of features is in the [reference](docs/reference.md#features-in-full).

## Quick start

Run this on the Proxmox VE host as root:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Bernotese/proxer/main/install/proxer.sh)"
```

1. Check the settings form in the terminal (container ID, storage, bridge, address) and choose
   **Install**. At the end the installer prints the URL, the admin password and the backup
   passphrase. Store the passphrase somewhere else.
2. Open the URL, log in as `admin`, take the base setup and an image from the hub (Proxer ships no
   modules and no images itself) and build the image under **Images**.
3. Create your first machine under **Machines** with **New machine**, then **Review rollout**.

In the UI, `Ctrl K` searches everything and `?` lists the keyboard shortcuts.

The [quick start](https://bernotese.github.io/proxer-docs/start/quickstart/) walks through every step, and
[Install Proxer](https://bernotese.github.io/proxer-docs/setup/install/) explains the settings form and what to do
when something fails.

To [update](https://bernotese.github.io/proxer-docs/operate/update/), open **Settings > Proxer update** and choose
**Update now**, or run the same command again on the Proxmox host. From 0.23 or older, the first update has to be the
command.

The command above runs the installer straight from `main`. Releases get a signed manifest, and
the installer checks everything it downloads against it. To check the installer itself before it
runs as root, download it from the release and verify it first; the commands and the key are in
[Verified installation](docs/reference.md#verified-installation). Releases are signed from 0.13.0 on, by
the key with the fingerprint `SHA256:SZahR/rTR5M2j36AI/OT0wnCl7is821kuNDbO4wqw0g`.

## A short tour

<table>
  <tr>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/machines-dark.png">
        <img src="docs/screenshots/machines-light.png" alt="The Machines page: every machine with its state, size, address and load">
      </picture>
      <b>Machines.</b> VMs, containers and hardware in one list.
    </td>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/app-dark.png">
        <img src="docs/screenshots/app-light.png" alt="The page of an app: its address, proxy, machine and backup, and whether it answers">
      </picture>
      <b>Apps.</b> From the address to the backup on one page, and whether the app answers.
    </td>
  </tr>
  <tr>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/modules-dark.png">
        <img src="docs/screenshots/modules-light.png" alt="The Modules page">
      </picture>
      <b>Modules.</b> The software you can put on a machine, from the hub or your own.
    </td>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/code-dark.png">
        <img src="docs/screenshots/code-light.png" alt="The Code page with the YAML file of a machine">
      </picture>
      <b>Code.</b> The git repository behind the UI: one YAML file per machine, image, module and job.
    </td>
  </tr>
</table>

## How it works

The git repository (the workspace) is the desired state, and Proxmox is read live as the actual
state. Proxer compares the two, shows the difference as a plan and applies it through the Proxmox
API. The guests are then configured over SSH by the modules, which check first and change only
what differs. There is no Terraform, no Ansible, no database and no state file. Details:
[docs/architecture.md](docs/architecture.md).

```mermaid
flowchart LR
  you([Web UI, API, CLI]) --> ws[(Workspace<br>YAML in git)]
  ws --> engine[Proxer engine]
  engine -->|REST API| pve[Proxmox VE]
  engine -->|SSH, modules| guests[Guests]
  pve -. actual state .-> engine
```

## More

The [documentation](https://bernotese.github.io/proxer-docs/) is the place to start: runbooks, a guide for every
part and the reference. Its source is in [proxer-docs](https://github.com/Bernotese/proxer-docs). Some of its pages:

- [What Proxer is](https://bernotese.github.io/proxer-docs/start/what-is-proxer/) and
  [what it needs](https://bernotese.github.io/proxer-docs/setup/requirements/)
- [Machines](https://bernotese.github.io/proxer-docs/machines/create/),
  [modules](https://bernotese.github.io/proxer-docs/software/modules/),
  [apps](https://bernotese.github.io/proxer-docs/software/apps/) and
  [jobs](https://bernotese.github.io/proxer-docs/automation/jobs/)
- [Write a module](https://bernotese.github.io/proxer-docs/software/write-a-module/) and offer it to the
  [hub repository](https://github.com/Bernotese/proxer-hub)
- [Back up](https://bernotese.github.io/proxer-docs/operate/backup/),
  [update](https://bernotese.github.io/proxer-docs/operate/update/) and
  [roll back](https://bernotese.github.io/proxer-docs/operate/rollback/) Proxer itself
- [Security](https://bernotese.github.io/proxer-docs/operate/security/) and
  [troubleshooting](https://bernotese.github.io/proxer-docs/operate/troubleshooting/)

The files in this repository go with the code:

- [First deploy](docs/first-deploy.md): install, first image, first VM, troubleshooting
- [User guide](docs/user-guide.md): every page and setting, backups, updating,
  [security notes](docs/user-guide.md#15-security-notes)
- [Reference](docs/reference.md): what the installer does, paths, login and roles, API,
  environment variables, CLI
- [Modules](docs/modules.md): the module format and how to write your own
- [Apps](docs/app-sets.md): finished applications, and how to make your own
- [Hermes Agent](docs/hermes.md): let an AI agent run the homelab through Proxer, with the right permissions
- [The hub](docs/hub.md): where modules and images are installed from, versions and updates
- [Architecture](docs/architecture.md) and [plan and roadmap](docs/engine-plan.md)
- [Development](docs/development.md), [CI](docs/ci.md) and [UI design](docs/ui-design.md)

## License

Proxer is licensed under the [Apache License 2.0](LICENSE).
