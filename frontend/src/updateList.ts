import { sentence } from './todo'
import type { MachineRef, MachineState, UpdateReport, VulnReport } from './types'

/** The page Updates without its looks: what is open on a machine, how urgent it is, and what the numbers in the head filter. */

/** What an update of the machine installs: packages and newer images of the same tag. */
export const installable = (r?: UpdateReport) => (r?.summary ? r.summary.packages + r.summary.images_outdated : 0)
/** The same with the newer versions of fixed tags, which are taken over one by one. */
export const pending = (r?: UpdateReport) => installable(r) + (r?.summary?.images_newer ?? 0)

/** Why installed updates need a reboot; null when they do not. The state of the machine knows it, as on every page; the reports only
 *  until the states are there. A reboot for a change of the spec is not among the updates. */
export function rebootReason(r?: UpdateReport, v?: VulnReport, own?: MachineState): string | null {
  if (r?.skipped) return null
  if (own) return own.restart?.updates ? sentence(own.restart.updates) : null
  if (!r?.summary || r.error) return null
  if (r.summary.reboot) {
    const by = r.reboot_packages ?? []
    return by.length ? `Asked for by ${by.slice(0, 4).join(', ')}${by.length > 4 ? ` and ${by.length - 4} more` : ''}` : 'Installed updates ask for it'
  }
  const k = v?.kernel
  return k?.reboot ? `Kernel ${k.newest} is installed, ${k.version ?? k.running} is still running` : null
}

export type UpdateFilter = 'packages' | 'security' | 'reboot' | 'images' | 'versions' | 'failed' | 'partly'
export type UpdateRow = {
  m: MachineRef; r?: UpdateReport; reboot: string | null
  /** where it stands on the page: something is open, nothing is, or nobody could look */
  group: 'open' | 'fine' | 'unchecked'
  /** 0 failed or security, 1 reboot, 2 other updates, 3 only something that could not be read */
  urgency: number
  /** how much it adds to each number in the head */
  counts: Record<UpdateFilter, number>
}

export function updateRow(m: MachineRef, r?: UpdateReport, v?: VulnReport, own?: MachineState): UpdateRow {
  const s = r?.error || r?.skipped ? undefined : r?.summary
  const reboot = rebootReason(r, v, own)
  const broken = !!s && !!(r!.apt_error || r!.docker_error)
  const counts = {
    packages: s?.packages ?? 0, security: s?.security ?? 0, reboot: reboot ? 1 : 0, images: s?.images_outdated ?? 0, versions: s?.images_newer ?? 0,
    failed: r?.error && !r.skipped ? 1 : 0, partly: broken || (s?.images_unknown ?? 0) > 0 ? 1 : 0,
  }
  const open = Object.values(counts).some((n) => n > 0)
  return {
    m, r, reboot, counts, group: open ? 'open' : s ? 'fine' : 'unchecked',
    urgency: counts.failed || counts.security || broken ? 0 : reboot ? 1 : counts.packages + counts.images + counts.versions ? 2 : 3,
  }
}

/** All machines, the most urgent first, by name within the same urgency. */
export const updateRows = (machines: MachineRef[], reports: Record<string, UpdateReport>, vulns: Record<string, VulnReport>, states: MachineState[] = []) =>
  machines.map((m) => updateRow(m, reports[m.name], vulns[m.name], states.find((s) => s.name === m.name))).sort((a, b) => a.urgency - b.urgency || a.m.name.localeCompare(b.m.name))

/** What goes down with a physical host, as far as Proxer can tell. `endpoint`: the address Proxer reaches Proxmox at. */
export function hostKind(m: MachineRef, endpoint?: string): { proxmox: boolean; ours: boolean } {
  let at = ''
  try { at = endpoint ? new URL(endpoint).hostname.toLowerCase() : '' } catch { /* not an address */ }
  const ours = !!at && at === (m.address ?? '').toLowerCase()
  return { ours, proxmox: ours || /-pve$/.test(m.kernel ?? '') }
}
