import { askedText } from '../deletions'
import { liveState } from '../components/LiveStatus'
import { machineHref } from '../machines'
import { pendingUpdates, rebootDue, sentence } from '../todo'
import { ADDRESS_CHECK, appHref, appState, waitingVersion } from '../apps'
import type { AppOut, BackupOverview, CertificateOut, Deletion, Drift, HostOut, IntegrationOut, Job, NasUpdate, ScheduleRow, ServiceMachine, SpaceReport, States, StatusReport, UpdateReport, VMOut } from '../types'
import { problemWord } from './connections'
import { runTitle } from './jobUtils'

const DAY = 86400
const active = (j: Job) => j.status === 'running' || j.status === 'queued'
/** What a run was about: runs with the same key replace each other's result. */
const runKey = (j: Job) => `${j.action}|${j.job_def ?? ''}|${j.target ?? ''}`

/** What ran today: runs of the same thing with the same end are one line, with the newest of them and their number. */
export type TodayRun = { job: Job; times: number }
export function todaysRuns(jobs: Job[], now: number): TodayRun[] {
  const midnight = startOfDay(now)
  const at = (j: Job) => (active(j) ? Infinity : j.finished ?? j.created)
  const groups = new Map<string, TodayRun>()
  for (const j of jobs.filter((x) => active(x) || at(x) >= midnight).sort((a, b) => at(b) - at(a) || b.created - a.created)) {
    const key = active(j) ? j.id : `${runKey(j)}|${j.status}`
    const g = groups.get(key)
    if (g) g.times++
    else groups.set(key, { job: j, times: 1 })
  }
  return [...groups.values()]
}

/** Midnight before (or, with `days`, after) a moment, in the time zone of the browser. */
export function startOfDay(now: number, days = 0): number {
  const d = new Date(now * 1000)
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + days).getTime() / 1000
}

/** The heading of the overview: the one thing that is wrong, or how many, or that nothing is. */
export function headline(items: AttentionItem[]): string {
  const bad = items.filter((i) => i.tone === 'bad')
  if (bad.length === 1) return bad[0].text
  if (bad.length) return `${bad.length} things are wrong`
  if (items.length) return items.length === 1 ? items[0].text : `Nothing is broken, ${items.length} things to look at`
  return 'Everything is as it should be'
}

/** The checks of all services of a machine as one history: a step is bad when one of them failed in it. */
export function mergedHistory(m: ServiceMachine): NonNullable<ServiceMachine['checks'][number]['history']> {
  const steps = new Map<number, [number, number, number, number, number | null]>()
  for (const c of m.checks) for (const [t, ok, bad, unknown] of c.history ?? []) {
    const s = steps.get(t) ?? [t, 0, 0, 0, null]
    s[1] += ok; s[2] += bad; s[3] += unknown
    steps.set(t, s)
  }
  return [...steps.values()].sort((a, b) => a[0] - b[0])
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
/** `action`: what the link does, in two or three words. */
export type AttentionItem = { key: string; tone: AttentionTone; text: string; detail?: string; href: string; action: string }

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
  /** updates of the NAS itself */
  nas?: NasUpdate[]
  apps?: AppOut[]
  /** what tokens want to delete */
  deletions?: Deletion[]
  /** the external services: whether they answer, what is on them that should not be, the alerts of a NAS */
  connections?: IntegrationOut[]
  /** what the last space check found */
  space?: SpaceReport | null
  /** workspace files Proxer cannot read: kind → file → error */
  broken: Record<string, Record<string, string>>
  /** the one state of every machine and app */
  states?: States | null
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`
const names = (list: string[], max = 3) => (list.length > max ? `${list.slice(0, max).join(', ')} and ${list.length - max} more` : list.join(', '))
/** Levels of a NAS alert that mean something is broken (connectionchecks.BAD_LEVELS). */
const BAD_ALERTS = new Set(['error', 'critical', 'alert', 'emergency'])
const CONNECTION_CHECKS = new Set(['dns-check', 'proxy-check', 'nas-check', 'pbs-check'])
const ORDER: Record<AttentionTone, number> = { bad: 0, warn: 1, drift: 2 }

/** Whether the services say by now what a failed service check found: they were all asked since it began, and each has an answer. */
function toldByServices(j: Job, services: ServiceMachine[]): boolean {
  const about = services.filter((m) => m.checks.length && (j.machines ? j.machines.includes(m.name) : !j.target || j.target === m.name))
  return about.length > 0 && about.every((m) => (m.checked ?? 0) >= (j.started ?? j.created) && (m.error || m.checks.every((c) => c.status === 'ok' || c.status === 'failed')))
}

/** Everything that needs a person, worst first. Each item links to the page where it is dealt with. */
export function attention(d: DashboardData, now: number): AttentionItem[] {
  const items: AttentionItem[] = []
  const { live } = d
  const asked = askedText(d.deletions ?? [])
  if (asked) items.push({ key: 'deletions', tone: 'warn', ...asked, href: '#/rollout/~deletions', action: 'Decide' })
  if (live && !live.ok) {
    items.push(live.configured
      ? { key: 'proxmox', tone: 'bad', text: 'Proxmox is unreachable', detail: live.error ?? undefined, href: '#/settings/proxmox', action: 'Check the connection' }
      : { key: 'proxmox', tone: 'warn', text: 'No Proxmox token yet', detail: 'Proxer cannot read or change VMs until the token is set.', href: '#/settings/proxmox', action: 'Check the connection' })
  }
  for (const [kind, files] of Object.entries(d.broken)) {
    const list = Object.keys(files)
    if (list.length) items.push({ key: `broken-${kind}`, tone: 'bad', text: `${plural(list.length, 'file')} in ${kind}/ cannot be read`, detail: names(list), href: '#/code', action: 'Open the code' })
  }
  const full = [...(d.space?.machines ?? []).flatMap((m) => m.disks.filter((x) => x.low).map((x) => `${m.name} ${x.name} (${x.percent}%)`)),
    ...(d.space?.storages?.disks ?? []).filter((x) => x.low).map((x) => `storage ${x.name} (${x.percent}%)`)]
  if (full.length) items.push({ key: 'space', tone: 'warn', text: full.length === 1 ? 'A disk is almost full' : `${full.length} disks are almost full`, detail: names(full), href: '#/storage', action: 'See the storage' })
  const unread = [...(d.space?.machines ?? []), d.space?.storages].some((x) => x?.error)
  const stuck = (d.states?.machines ?? []).filter((m) => !m.busy && (m.state === 'incomplete' || m.state === 'no_access'))
  for (const m of stuck) {
    items.push({ key: `state-${m.name}`, tone: 'bad', text: m.state === 'incomplete' ? `${m.name} is incomplete` : `Proxer cannot log in to ${m.name}`, detail: m.reason, href: machineHref(m.name, m.kind === 'host' ? 'host' : undefined), action: m.state === 'incomplete' ? 'Go on with it' : 'Open the machine' })
  }
  for (const j of failedRuns(d.jobs, now)) {
    if (stuck.some((m) => m.run === j.id)) continue  // told by the machine it left behind
    if (j.action === 'space-check' && full.length && !unread) continue  // told with the disks
    if (j.action === 'service-check' && toldByServices(j, d.services)) continue
    if (CONNECTION_CHECKS.has(j.action) && d.connections?.some((c) => c.id === j.target && c.enabled && c.health?.state === 'down' && j.created > (c.health.last_ok ?? 0))) continue  // it failed after the last answer: told by the service
    if (j.action.startsWith('app-') && d.apps?.some((a) => a.last_run?.id === j.id && appState(a).tone === 'bad')) continue  // told by the app
    items.push({ key: `run-${j.id}`, tone: 'bad', text: `Run failed: ${runTitle(j)}`, href: `#/jobs/${j.id}`, action: 'See the run' })
  }
  if (live?.ok) {
    for (const { vm } of d.vms) {
      const s = liveState(live.vms[vm.name], vm, live)
      if (s.tone === 'bad') items.push({ key: `vm-${vm.name}`, tone: 'bad', text: `${vm.name} is in an unknown state`, detail: s.text, href: machineHref(vm.name), action: 'Open the machine' })
      else if (s.tone === 'warn') items.push({ key: `vm-${vm.name}`, tone: 'warn', text: `${vm.name} is ${s.text}`, detail: s.hint, href: machineHref(vm.name), action: 'Open the machine' })
    }
  }
  for (const { host, connection } of d.hosts) {
    if (host.enabled && connection.ok === false && !stuck.some((m) => m.name === host.name)) {
      items.push({ key: `host-${host.name}`, tone: 'bad', text: `Host ${host.name}: the last connection check failed`, detail: connection.error ?? undefined, href: machineHref(host.name, 'host'), action: 'Open the machine' })
    }
  }
  // an app that is down is told as the app; its checks are then not told again as those of its machine
  const told = new Set<string>()
  const behind = new Map<string, string[]>()  // proxy that is down -> the apps only it keeps from answering
  for (const a of d.apps ?? []) {
    const s = appState(a), down = a.checks.filter((c) => c.status === 'failed'), way = a.app.address?.proxy
    if (way && a.running && !a.problem && down.length > 0 && down.every((c) => c.name === ADDRESS_CHECK) && d.connections?.some((c) => c.id === way && c.enabled && c.health?.state === 'down')) {
      behind.set(way, [...(behind.get(way) ?? []), a.name])
      for (const c of down) told.add(`${c.machine}|${c.module}`)
      continue
    }
    if (s.tone === 'bad' || s.tone === 'warn') items.push({ key: `app-${a.app.id}`, tone: s.tone, text: `${a.name}${s.text.startsWith('does') ? '' : ':'} ${s.text}`, detail: s.detail ?? (a.running ? undefined : `on ${a.app.machine}`), href: appHref(a.app.id), action: 'Open the app' })
    else if (waitingVersion(a)) items.push({ key: `app-${a.app.id}`, tone: 'warn', text: `${a.name}: version ${waitingVersion(a)} is not installed`, detail: `${a.running} runs`, href: appHref(a.app.id), action: 'Open the app' })
    if (s.tone === 'bad') for (const c of a.checks) told.add(`${c.machine}|${c.module}`)
  }
  for (const m of d.services) {
    const kind = d.hosts.some((h) => h.host.name === m.name) ? 'host' : undefined
    const down = m.checks.filter((c) => c.status === 'failed' && (c.source || !told.has(`${m.name}|${c.module}`)))
    if (down.length) items.push({ key: `services-${m.name}`, tone: 'bad', text: `${m.name}: ${down.length === 1 ? `${down[0].name} does not answer` : `${down.length} services do not answer`}`, detail: down.length === 1 ? down[0].reason : names(down.map((c) => c.name)), href: machineHref(m.name, kind), action: 'Look into it' })
    else if (m.error && !items.some((i) => [`state-${m.name}`, `vm-${m.name}`, `host-${m.name}`].includes(i.key))) items.push({ key: `services-${m.name}`, tone: 'warn', text: `${m.name}: the services could not be checked`, detail: m.error, href: machineHref(m.name, kind), action: 'Look into it' })
  }
  for (const c of (d.connections ?? []).filter((x) => x.enabled)) {
    const name = c.name || c.id
    if (c.health?.state === 'down') items.push({ key: `conn-${c.id}`, tone: 'bad', text: `${name} ${problemWord(c.health.kind)}`, detail: [c.health.message, behind.has(c.id) && `not reached through it: ${names(behind.get(c.id)!)}`].filter(Boolean).join('; '), href: `#/integrations/${encodeURIComponent(c.id)}`, action: 'See the service' })
    const counts: Partial<Record<string, number>> = (c.capabilities.includes('dns') ? c.dns_counts : c.capabilities.includes('proxy') ? c.proxy_counts : c.capabilities.includes('nas') ? c.nas_counts : c.pbs_counts) ?? {}
    const nas = c.capabilities.includes('nas')
    const page = c.capabilities.includes('apps') ? `#/integrations/${encodeURIComponent(c.id)}` : c.capabilities.includes('backup') ? '#/backups' : `#/${c.capabilities.includes('dns') ? 'dns' : c.capabilities.includes('proxy') ? 'proxy' : 'storage'}/${encodeURIComponent(c.id)}`
    if (counts.conflict) items.push({ key: `conn-conflict-${c.id}`, tone: 'warn', text: `${plural(counts.conflict, 'conflict')} on ${name}`, detail: 'Something that is not Proxer’s is there with other values', href: page, action: 'Settle it' })
    const open = ['create', 'update', 'delete', 'error'].reduce((n, k) => n + (counts[k] ?? 0), 0)
    if (open) items.push({ key: `conn-open-${c.id}`, tone: 'drift', text: `${name}: ${plural(open, 'thing')} not as wanted`, href: page, action: 'Compare' })
    const bad = c.alerts.some((a) => BAD_ALERTS.has(a.level))
    if (c.alerts.length) items.push({ key: `conn-alert-${c.id}`, tone: bad ? 'bad' : 'warn', text: c.alerts.length === 1 ? `${name} has an alert` : `${name} has ${c.alerts.length} alerts`, detail: names(c.alerts.map((a) => a.text), 2), href: page, action: nas ? 'See the NAS' : 'See the service' })
    if (c.alerts_error) items.push({ key: `conn-unread-${c.id}`, tone: 'warn', text: `The alerts of ${name} could not be read`, detail: c.alerts_error, href: page, action: nas ? 'See the NAS' : 'See the service' })
  }
  for (const c of d.certificates) {
    const s = c.status
    if (!c.enabled) continue
    if (s.state === 'failed' || s.state === 'expired') {
      items.push({ key: `cert-${c.id}`, tone: 'bad', text: `Certificate ${c.id} ${s.state === 'expired' ? 'has expired' : 'could not be issued'}`, detail: s.error || undefined, href: `#/certificates/${encodeURIComponent(c.id)}`, action: 'Open the certificate' })
    } else if (s.state === 'expiring') {
      items.push({ key: `cert-${c.id}`, tone: 'warn', text: `Certificate ${c.id} expires${s.days_left != null ? ` in ${plural(s.days_left, 'day')}` : ' soon'}`, href: `#/certificates/${encodeURIComponent(c.id)}`, action: 'Open the certificate' })
    }
  }
  // only once there is a backup server: without one, "no backup" is a choice and not a fault
  if (d.backups?.connections.length && !d.backups.error) {
    const of = (...s: string[]) => d.backups!.machines.filter((m) => s.includes(m.state)).map((m) => m.name)
    const bad = of('failed')
    const none = of('missing', 'overdue')
    if (bad.length) items.push({ key: 'backup-failed', tone: 'bad', text: `The newest backup of ${plural(bad.length, 'machine')} is damaged`, detail: names(bad), href: '#/backups', action: 'See the backups' })
    if (none.length) items.push({ key: 'backup-missing', tone: 'warn', text: `${plural(none.length, 'machine')} without a recent backup`, detail: names(none), href: '#/backups', action: 'See the backups' })
  }
  const reports = Object.values(d.updates)
  const security = reports.filter((r) => !r.error && (r.summary?.security ?? 0) > 0)
  if (security.length) {
    const total = security.reduce((n, r) => n + (r.summary?.security ?? 0), 0)
    items.push({ key: 'security', tone: 'bad', text: `${plural(total, 'security update')} pending`, detail: names(security.map((r) => r.vm)), href: '#/updates', action: 'Review the updates' })
  }
  const reboot = (d.states?.machines ?? []).filter((m) => rebootDue(m))
  if (reboot.length) {
    const [one] = reboot, single = reboot.length === 1
    // the page Updates reboots what installed updates wait for; a change of the spec is taken over from the page of the machine
    const href = reboot.every((m) => m.restart!.updates) ? '#/updates' : single ? machineHref(one.name) : '#/machines'
    items.push({ key: 'reboot', tone: 'warn', text: single ? `${one.name} needs a reboot` : `${reboot.length} machines need a reboot`, detail: single ? sentence(one.restart!.reason) : names(reboot.map((m) => m.name)), href, action: single ? 'See the machine' : 'See the machines' })
  }
  const other = reports.filter((r) => pendingUpdates(r) > 0 && !(r.summary?.security ?? 0))
  if (other.length) {
    const total = other.reduce((n, r) => n + pendingUpdates(r), 0)
    items.push({ key: 'updates', tone: 'warn', text: `${plural(total, 'update')} pending`, detail: names(other.map((r) => r.vm)), href: '#/updates', action: 'Review the updates' })
  }
  const nas = (d.nas ?? []).filter((n) => n.available)
  if (nas.length) items.push({ key: 'nas-update', tone: 'warn', text: `Update for ${names(nas.map((n) => n.name))}`, detail: names(nas.map((n) => n.available!)), href: '#/updates', action: 'See the update' })
  for (const s of d.schedules) {
    if (s.enabled && s.error) items.push({ key: `schedule-${s.id}`, tone: 'warn', text: `Schedule ${s.name || s.id} cannot run`, detail: s.error, href: '#/checks/schedules', action: 'See the schedules' })
  }
  if (d.drift) {
    if (!d.drift.ok && d.drift.checked) items.push({ key: 'drift-error', tone: 'warn', text: 'The last drift check failed', detail: d.drift.error ?? undefined, href: '#/rollout/~drift', action: 'Compare' })
    const drifting = [...new Set(d.drift.items.map((i) => i.vm))]
    if (drifting.length) {
      items.push({ key: 'drift', tone: 'drift', text: `${plural(d.drift.items.length, 'difference')} between spec and reality`, detail: names(drifting), href: '#/rollout/~drift', action: 'Compare' })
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
