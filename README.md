# Proxer

Manage the VMs and LXC containers of your Proxmox homelab, their OS images and the software on them from one web UI,
with everything kept as plain YAML in a git repository.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/dashboard-dark.png">
  <img src="docs/screenshots/dashboard-light.png" alt="The overview: what needs you, and every machine with its state, services, load and last backup">
</picture>

## What it does

- **Machines.** Click a VM or LXC container together and see the plan before anything changes on Proxmox. Physical
  Linux machines can be looked after too.
- **Software.** Docker, Nginx, PostgreSQL, a firewall and more are modules from the [hub](docs/hub.md), ticked per
  machine; your own is a few lines of YAML. Under **Apps**, [finished applications](docs/app-sets.md) such as GitLab, Paperless-ngx and Immich
  are set up with a few questions, with their address and backup.
- **Network.** Addresses, DNS records, reverse proxy hosts and Let's Encrypt certificates, on the systems you already
  run (Pi-hole, AdGuard Home, Technitium, UniFi, Cloudflare, Nginx Proxy Manager).
- **Storage and backups.** Backups to a Proxmox Backup Server with restore tests, and shares on TrueNAS.
- **Staying healthy.** Service checks, drift, pending updates and known vulnerabilities per machine, jobs on a
  schedule or from a webhook, and a message when something fails.
- **Infrastructure as code.** Every change in the UI is a commit of readable YAML in git. The same can be done through
  the REST API, the CLI or an AI agent (MCP server).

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

To update, run the same command again. The walk-through with every step and what to do when
something fails is in [docs/first-deploy.md](docs/first-deploy.md).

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
