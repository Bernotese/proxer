import { liveState } from '../components/LiveStatus'
import { machineHref } from '../machines'
import type { BackupOverview, CertificateOut, Drift, HostOut, Job, ScheduleRow, ServiceMachine, StatusReport, UpdateReport, VMOut } from '../types'
import { runTitle } from './jobUtils'

/** Pending package and container image updates of one machine. */
export const pendingUpdates = (r?: UpdateReport) => (r?.summary && !r.error ? r.summary.packages + r.summary.images_outdated : 0)

export type MachineStats = {
  total: number; running: number; stopped: number; busy: number
  /** running although the spec says stopped, or the other way round, or paused */
  offSpec: number
  /** a state Proxmox reports that is neither running, stopped nor paused */
  unknown: number
  /** not on Proxmox yet, or no live status at all */
  missing: number
  drifting: number; withUpdates: number
}

/** The key figures of the machines, in the same words the Machines page uses. */
export function machineStats(vms: VMOut[], live: StatusReport | null, updates: Record<string, UpdateReport>): MachineStats {
  const tones = vms.map(({ vm }) => liveState(live?.vms[vm.name], vm, live).tone)
  const n = (t: string) => tones.filter((x) => x === t).length
  return {
    total: vms.length, running: n('ok'), stopped: n('off'), busy: n('busy'), offSpec: n('warn'), unknown: n('bad'), missing: n('none'),
    drifting: vms.filter((v) => v.drift > 0).length,
    withUpdates: vms.filter(({ vm }) => { const r = updates[vm.name]; return pendingUpdates(r) > 0 || !!r?.summary?.reboot }).length,
  }
}

const DAY = 86400
const active = (j: Job) => j.status === 'running' || j.status === 'queued'
/** What a run was about: runs with the same key replace each other's result. */
const runKey = (j: Job) => `${j.action}|${j.job_def ?? ''}|${j.target ?? ''}`

/** The runs that are going (oldest first, as they will finish), then the last finished ones (newest first). */
export function recentRuns(jobs: Job[], limit: number): Job[] {
  const going = jobs.filter(active).sort((a, b) => a.created - b.created)
  const done = jobs.filter((j) => !active(j)).sort((a, b) => (b.finished ?? b.created) - (a.finished ?? a.created))
  return [...going, ...done].slice(0, Math.max(limit, going.length))
}

/**
 * Failed runs of the last 24 hours that still stand: a later run of the same job on the same target
 * that succeeded settles the earlier failure. Newest first, one per job and target.
 */
export function failedRuns(jobs: Job[], now: number): Job[] {
  const latest = new Map<string, Job>()
  for (const j of jobs) {
    if (active(j) || j.status === 'cancelled') continue
    const seen = latest.get(runKey(j))
    if (!seen || (j.finished ?? j.created) > (seen.finished ?? seen.created)) latest.set(runKey(j), j)
  }
  return [...latest.values()]
    .filter((j) => j.status === 'failed' && now - (j.finished ?? j.created) <= DAY)
    .sort((a, b) => (b.finished ?? b.created) - (a.finished ?? a.created))
}

export type AttentionTone = 'bad' | 'warn' | 'drift'
export type AttentionItem = { key: string; tone: AttentionTone; text: string; detail?: string; href: string }

export type DashboardData = {
  live: StatusReport | null
  vms: VMOut[]
  hosts: HostOut[]
  jobs: Job[]
  updates: Record<string, UpdateReport>
  drift: Drift | null
  services: ServiceMachine[]
  certificates: CertificateOut[]
  schedules: ScheduleRow[]
  backups?: BackupOverview | null
  /** workspace files Proxer cannot read: kind → file → error */
  broken: Record<string, Record<string, string>>
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`
const names = (list: string[], max = 3) => (list.length > max ? `${list.slice(0, max).join(', ')} and ${list.length - max} more` : list.join(', '))
const ORDER: Record<AttentionTone, number> = { bad: 0, warn: 1, drift: 2 }

/** Everything that needs a person, worst first. Each item links to the page where it is dealt with. */
export function attention(d: DashboardData, now: number): AttentionItem[] {
  const items: AttentionItem[] = []
  const { live } = d
  if (live && !live.ok) {
    items.push(live.configured
      ? { key: 'proxmox', tone: 'bad', text: 'Proxmox is unreachable', detail: live.error ?? undefined, href: '#/settings/proxmox' }
      : { key: 'proxmox', tone: 'warn', text: 'No Proxmox token yet', detail: 'Proxer cannot read or change VMs until the token is set.', href: '#/settings/proxmox' })
  }
  for (const [kind, files] of Object.entries(d.broken)) {
    const list = Object.keys(files)
    if (list.length) items.push({ key: `broken-${kind}`, tone: 'bad', text: `${plural(list.length, 'file')} in ${kind}/ cannot be read`, detail: names(list), href: '#/code' })
  }
  for (const j of failedRuns(d.jobs, now)) {
    items.push({ key: `run-${j.id}`, tone: 'bad', text: `Run failed: ${runTitle(j)}`, href: `#/jobs/${j.id}` })
  }
  if (live?.ok) {
    for (const { vm } of d.vms) {
      const s = liveState(live.vms[vm.name], vm, live)
      if (s.tone === 'bad') items.push({ key: `vm-${vm.name}`, tone: 'bad', text: `${vm.name} is in an unknown state`, detail: s.text, href: machineHref(vm.name) })
      else if (s.tone === 'warn') items.push({ key: `vm-${vm.name}`, tone: 'warn', text: `${vm.name} is ${s.text}`, detail: s.hint, href: machineHref(vm.name) })
    }
  }
  for (const { host, connection } of d.hosts) {
    if (host.enabled && connection.ok === false) {
      items.push({ key: `host-${host.name}`, tone: 'bad', text: `Host ${host.name}: the last connection check failed`, detail: connection.error ?? undefined, href: machineHref(host.name, 'host') })
    }
  }
  for (const m of d.services) {
    const kind = d.hosts.some((h) => h.host.name === m.name) ? 'host' : undefined
    const down = m.checks.filter((c) => c.status === 'failed')
    if (down.length) items.push({ key: `services-${m.name}`, tone: 'bad', text: `${m.name}: ${down.length === 1 ? `${down[0].name} does not answer` : `${down.length} services do not answer`}`, detail: down.length === 1 ? down[0].reason : names(down.map((c) => c.name)), href: machineHref(m.name, kind) })
    else if (m.error) items.push({ key: `services-${m.name}`, tone: 'warn', text: `${m.name}: the services could not be checked`, detail: m.error, href: machineHref(m.name, kind) })
  }
  for (const c of d.certificates) {
    const s = c.status
    if (!c.enabled) continue
    if (s.state === 'failed' || s.state === 'expired') {
      items.push({ key: `cert-${c.id}`, tone: 'bad', text: `Certificate ${c.id} ${s.state === 'expired' ? 'has expired' : 'could not be issued'}`, detail: s.error || undefined, href: `#/certificates/${encodeURIComponent(c.id)}` })
    } else if (s.state === 'expiring') {
      items.push({ key: `cert-${c.id}`, tone: 'warn', text: `Certificate ${c.id} expires${s.days_left != null ? ` in ${plural(s.days_left, 'day')}` : ' soon'}`, href: `#/certificates/${encodeURIComponent(c.id)}` })
    }
  }
  // only once there is a backup server: without one, "no backup" is a choice and not a fault
  if (d.backups?.connections.length && !d.backups.error) {
    const of = (...s: string[]) => d.backups!.machines.filter((m) => s.includes(m.state)).map((m) => m.name)
    const bad = of('failed')
    const none = of('missing', 'overdue')
    if (bad.length) items.push({ key: 'backup-failed', tone: 'bad', text: `The newest backup of ${plural(bad.length, 'machine')} is damaged`, detail: names(bad), href: '#/backups' })
    if (none.length) items.push({ key: 'backup-missing', tone: 'warn', text: `${plural(none.length, 'machine')} without a recent backup`, detail: names(none), href: '#/backups' })
  }
  const reports = Object.values(d.updates)
  const security = reports.filter((r) => !r.error && (r.summary?.security ?? 0) > 0)
  if (security.length) {
    const total = security.reduce((n, r) => n + (r.summary?.security ?? 0), 0)
    items.push({ key: 'security', tone: 'bad', text: `${plural(total, 'security update')} pending`, detail: names(security.map((r) => r.vm)), href: '#/updates' })
  }
  const reboot = reports.filter((r) => !r.error && r.summary?.reboot)
  if (reboot.length) items.push({ key: 'reboot', tone: 'warn', text: `${plural(reboot.length, 'machine')} ${reboot.length === 1 ? 'asks' : 'ask'} for a reboot`, detail: names(reboot.map((r) => r.vm)), href: '#/updates' })
  const other = reports.filter((r) => pendingUpdates(r) > 0 && !(r.summary?.security ?? 0))
  if (other.length) {
    const total = other.reduce((n, r) => n + pendingUpdates(r), 0)
    items.push({ key: 'updates', tone: 'warn', text: `${plural(total, 'update')} pending`, detail: names(other.map((r) => r.vm)), href: '#/updates' })
  }
  for (const s of d.schedules) {
    if (s.enabled && s.error) items.push({ key: `schedule-${s.id}`, tone: 'warn', text: `Schedule ${s.name || s.id} cannot run`, detail: s.error, href: '#/schedules' })
  }
  if (d.drift) {
    if (!d.drift.ok && d.drift.checked) items.push({ key: 'drift-error', tone: 'warn', text: 'The last drift check failed', detail: d.drift.error ?? undefined, href: '#/drift' })
    const drifting = [...new Set(d.drift.items.map((i) => i.vm))]
    if (drifting.length) {
      items.push({ key: 'drift', tone: 'drift', text: `${plural(d.drift.items.length, 'difference')} between spec and reality`, detail: names(drifting), href: '#/drift' })
    }
  }
  return items.sort((a, b) => ORDER[a.tone] - ORDER[b.tone])
}

/** The next triggers that are due, soonest first. */
export function nextSchedules(rows: ScheduleRow[], limit: number): ScheduleRow[] {
  return rows.filter((r) => r.enabled && r.next != null).sort((a, b) => (a.next ?? 0) - (b.next ?? 0)).slice(0, limit)
}

/** A Proxmox node as `/cluster/resources` reports it; every figure may be missing while the node is offline. */
export type NodeUsage = { node: string; online: boolean; cpu: number; cpus: number; mem: number; maxmem: number; disk: number; maxdisk: number; uptime: number }
const num = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : 0)
export function nodeUsage(rows: Record<string, unknown>[]): NodeUsage[] {
  return rows.map((r) => ({
    node: String(r.node ?? r.id ?? ''), online: r.status === 'online',
    cpu: num(r.cpu), cpus: num(r.maxcpu), mem: num(r.mem), maxmem: num(r.maxmem), disk: num(r.disk), maxdisk: num(r.maxdisk), uptime: num(r.uptime),
  })).sort((a, b) => a.node.localeCompare(b.node))
}

/** "in 5 min", "in 3 h", "in 2 d": when a trigger is due. */
export function until(t: number, now: number): string {
  const s = Math.max(0, t - now)
  if (s < 60) return 'in under a minute'
  if (s < 3600) return `in ${Math.floor(s / 60)} min`
  if (s < DAY) return `in ${Math.floor(s / 3600)} h`
  return `in ${Math.floor(s / DAY)} d`
}
