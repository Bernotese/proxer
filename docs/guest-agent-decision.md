# Decision: an agent on the guests?

Status: **in effect**. Written in December 2026 as a proposal; Proxer works as option A describes.

## Question

Should Proxer install its own agent on every VM, for configuration, drift monitoring and update
status, instead of (or next to) the current agentless approach?

## How Proxer reaches guests today

| Channel | Used for | Needs on the guest |
|---|---|---|
| Proxmox API + `qemu-guest-agent` | IP addresses, power state, live status | `qemu-guest-agent` (a default package of an image, also the module `qemu-guest-agent`) |
| SSH from the container (`engine/ssh.py`) | Module runs (`configure`, `check`), guest drift, update status and upgrades | `sshd`, the `proxer` user with Proxer's public key and passwordless sudo (cloud-init; a container gets it at its first start, a physical host from the bootstrap package) |

Everything is **push**: the container connects out when a job runs (by hand, on a schedule, or
every `drift_interval_min` minutes). Guests hold no credentials for Proxer and expose nothing
new. One SSH connection is shared per guest and run (ControlMaster), so a check of all modules
is one TCP connection.

## Options

### A. Stay agentless (SSH push), extend scheduled checks — **recommended**

Keep the current model. Guest drift (`check`), update status (`updates`) and upgrades (`upgrade`)
are actions of jobs that run over SSH, each with a cron schedule and results in `.proxer/`.

- **+** Nothing to install, version or secure on the guests; works on any Debian/Ubuntu VM with
  SSH, including VMs adopted later.
- **+** One source of truth: the same step code does apply, check and drift. No second
  implementation that can disagree.
- **+** Smallest attack surface. A compromised guest cannot talk to Proxer at all; the container
  only ever makes outbound connections.
- **−** Drift is seen at the next check, not the moment it happens (default every 15 minutes for
  infrastructure; guest checks when enabled per VM or scheduled).
- **−** Proxer must reach each guest on port 22. Fine in a homelab LAN; not for guests behind
  NAT or on other sites.
- **−** Cost grows linearly with the number of guests. At homelab scale (tens of VMs) a full
  check takes seconds to a few minutes; it works on several machines at once (`parallel_machines`).

### B. Small custom pull agent (systemd timer on each guest)

A script or small binary on each guest wakes up on a timer, downloads its desired modules from
the Proxer API, checks/applies locally and posts results back (the Puppet/Salt-minion model).

- **+** Works through NAT, scales to many guests, drift can be checked every minute cheaply.
- **−** Every guest needs a credential for the Proxer API (a per-VM token). A compromised guest
  can then read at least its own spec and secrets, and the API becomes reachable from all guests.
  That turns the API, which today only browsers, scripts and AI agents with a token talk to, into a
  fleet-facing service (rate limits, a token per guest).
- **−** Two places run module code (container and guest), so the guest needs Python/Jinja or
  Proxer must ship pre-rendered steps. Agent upgrades, version skew and bootstrap become new
  problems.
- **−** "Apply now" from the UI needs a push channel anyway (or waits for the next timer).

### C. Push agent with a listening port

A daemon on each guest that Proxer calls (like an exporter with commands).

- **−** Adds a listening, privileged service on every VM: more attack surface than SSH, which is
  already there and battle-tested. No real gain over A.

### D. Use `qemu-guest-agent` exec instead of SSH

Proxmox can run commands in the guest through the guest agent (`/agent/exec`).

- **+** No network path to the guest needed, no SSH key.
- **−** Needs `VM.GuestAgent.Unrestricted` (PVE 9) on the Proxer token, which is root-equivalent
  in every guest via the Proxmox API; output size is limited and polled; slower; and it routes
  every guest command through the Proxmox host. Useful as a **fallback** for a guest without a
  working SSH (bootstrap, broken network), not as the main channel.

### E. Existing agents (Prometheus node exporter, Netdata, osquery, Wazuh)

Good at metrics and inventory, not at desired state. Monitoring is a separate concern: the
`node-exporter` module of the hub installs one, and `cadvisor`, `prometheus` and `grafana` are there
too. They do not replace module checks.

## Recommendation

**Option A.** Do not build an agent now.

1. Keep SSH push as the only configuration channel. It already does apply, check and drift with
   one code path.
2. Guest work is schedulable and visible: scheduled `check` (guest drift), `updates`
   (status) and `upgrade` jobs; results per VM in the UI. This covers "monitor drift" and
   "update status" without anything new on the guests.
3. Keep `qemu-guest-agent` for addresses and status only. Consider guest-agent exec later as an
   opt-in **rescue** channel, not by default, because of the privilege it needs.
4. Revisit a pull agent (B) only if one of these becomes true: guests that Proxer cannot reach
   on SSH (other sites, NAT), more than ~100 guests, or a need for near-real-time drift alerts.
   If so, the agent should be a thin wrapper that runs the same module engine (`proxer` wheel in
   a venv) with a per-VM, read-only-scoped token and HTTPS only.

## How this serves the other work

- **Modules and the baseline:** modules stay the single definition of guest state; the
  baseline applies over the same SSH run, so no agent version has to understand new step types.
- **Application updates:** apt and Docker update status are read over SSH by a scheduled job;
  upgrades are a normal job with a log. Nothing extra runs on the guests between jobs.
