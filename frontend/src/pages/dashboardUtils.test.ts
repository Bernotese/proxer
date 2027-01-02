import { describe, expect, it } from 'vitest'
import type { CertificateOut, Drift, HostOut, IntegrationOut, Job, ScheduleRow, ServiceMachine, StatusReport, UpdateReport, VMOut, VMStatus } from '../types'
import { emptyHost, emptyVM } from '../types'
import { connectionState } from './connections'
import { attention, failedRuns, headline, mergedHistory, nextSchedules, nodeUsage, todaysRuns, until, type DashboardData } from './dashboardUtils'
import { pendingUpdates } from '../todo'

const NOW = 1_800_000_000
const vm = (name: string, over: Partial<VMOut['vm']> = {}, drift = 0): VMOut =>
  ({ vm: { ...emptyVM(), name, ...over }, secrets_set: [], address: null, drift, modules_effective: [], module_warnings: [] })
const st = (status: string | null, over: Partial<VMStatus> = {}): VMStatus =>
  ({ found: true, vmid: 100, node: 'pve', status, uptime: 60, cpu: 0.1, cpus: 2, mem: 1, maxmem: 2, maxdisk: 0, netin: 0, netout: 0, ipv4: [], lock: null, ...over })
const live = (vms: Record<string, VMStatus>): StatusReport => ({ configured: true, ok: true, error: null, checked: NOW, vms })
const job = (id: string, status: Job['status'], over: Partial<Job> = {}): Job => ({
  id, action: 'configure', target: 'web', options: {}, source: 'ui', status, created: NOW - 600, finished: status === 'running' || status === 'queued' ? null : NOW - 500,
  lines: 0, job_def: null, actor: 'admin', params: {}, rerun_of: null, started: NOW - 590, cancel_requested: false, stages: [], ...over,
})
const report = (name: string, summary: Partial<NonNullable<UpdateReport['summary']>>, over: Partial<UpdateReport> = {}): UpdateReport =>
  ({ vm: name, checked: NOW, summary: { packages: 0, security: 0, reboot: false, images_outdated: 0, images_unknown: 0, ...summary }, ...over })
const host = (name: string, ok: boolean | null, enabled = true): HostOut => ({
  host: { ...emptyHost(), name, enabled },
  connection: { connected: ok === true, checked: NOW, ok, error: ok === false ? 'timed out' : null, last_ok: null, facts: null, note: null, fingerprints: [] },
  secrets_set: [], drift: 0, modules_effective: [], module_warnings: [],
})
const data = (over: Partial<DashboardData> = {}): DashboardData =>
  ({ live: live({}), vms: [], hosts: [], jobs: [], updates: {}, drift: null, services: [], certificates: [], schedules: [], broken: {}, ...over })

const service = (over: Partial<IntegrationOut> = {}): IntegrationOut => ({
  id: 'home', name: 'AdGuard', type: 'adguard', endpoint: 'http://dns', credentials: {}, tls: { verify: true }, enabled: true, config: {}, label: 'AdGuard Home', capabilities: ['dns'], status: null, alerts: [],
  health: { state: 'ok', kind: null, message: 'fine', checked: NOW, since: NOW, last_ok: NOW, stale: false, next: NOW + 300 },
  dns_counts: null, dns_checked: null, proxy_counts: null, proxy_checked: null, nas_counts: null, nas_checked: null, pbs_counts: null, pbs_checked: null, ...over,
})

describe('external services', () => {
  const health = (state: 'ok' | 'failing' | 'down', over = {}) => ({ state, kind: 'connect', message: 'refused the connection', checked: NOW, since: NOW, last_ok: null, stale: false, next: null, ...over })
  it('names what does not answer, conflicts, differences and alerts, each with its page', () => {
    const counts = { ok: 1, create: 1, update: 1, conflict: 2, delete: 0, foreign: 5 }
    const items = attention(data({ connections: [service({ health: health('down'), dns_counts: counts }),
      service({ id: 'nas', name: 'NAS', capabilities: ['nas'], alerts: [{ level: 'critical', text: 'Pool degraded', since: NOW }] })] }), NOW)
    expect(items.map((i) => [i.tone, i.text, i.href])).toEqual([
      ['bad', 'AdGuard does not answer', '#/integrations/home'], ['bad', 'NAS has an alert', '#/storage/nas'],
      ['warn', '2 conflicts on AdGuard', '#/dns/home'], ['drift', 'AdGuard: 2 things not as wanted', '#/dns/home']])
  })
  it('does not tell a failed check of a service that is down twice', () => {
    const jobs = [job('c1', 'failed', { action: 'dns-check', target: 'home', finished: NOW - 60 }), job('c2', 'failed', { action: 'dns-check', target: 'other', finished: NOW - 60 })]
    expect(attention(data({ jobs, connections: [service({ health: health('down') })] }), NOW).map((i) => i.key)).toEqual(['run-c2', 'conn-home'])
  })
  it('tells a check that failed before the service was last there, for that is another reason', () => {
    const jobs = [job('c1', 'failed', { action: 'dns-check', target: 'home', created: NOW - 600, finished: NOW - 500 })]
    expect(attention(data({ jobs, connections: [service({ health: health('down', { last_ok: NOW - 100 }) })] }), NOW).map((i) => i.key)).toEqual(['run-c1', 'conn-home'])
  })
  it('counts what the connection is for now, and says when alerts could not be read', () => {
    const old = { ok: 0, create: 0, update: 0, conflict: 3, delete: 0, foreign: 0 }
    expect(attention(data({ connections: [service({ capabilities: ['nas'], dns_counts: old, alerts_error: 'no permission' })] }), NOW)
      .map((i) => [i.text, i.detail])).toEqual([['The alerts of AdGuard could not be read', 'no permission']])
  })
  it('is silent about one failure, a service that is switched off and one that is fine', () => {
    expect(attention(data({ connections: [service({ health: health('failing') }), service({ enabled: false, health: health('down') }), service()] }), NOW)).toEqual([])
  })
  it('never calls an old answer reachable', () => {
    expect(connectionState(service())).toEqual({ tone: 'ok', text: 'reachable' })
    expect(connectionState(service({ health: { ...service().health!, checked: Date.now() / 1000 - 7300, stale: true } }))).toEqual({ tone: 'none', text: 'not known, last asked 2 h ago' })
    expect(connectionState(service({ health: health('failing') }))).toEqual({ tone: 'warn', text: 'does not answer, is asked again', why: 'refused the connection' })
    expect(connectionState(service({ health: health('down', { kind: 'auth', stale: true }) })).text).toBe('refuses the credentials')
    expect(connectionState(service({ health: null })).tone).toBe('none')
  })
})

describe('pendingUpdates', () => {
  it('adds packages and container images, and is 0 for a failed or missing report', () => {
    expect(pendingUpdates(report('a', { packages: 4, images_outdated: 2 }))).toBe(6)
    expect(pendingUpdates(report('a', { packages: 4 }, { error: 'unreachable' }))).toBe(0)
    expect(pendingUpdates(undefined)).toBe(0)
  })
})

describe('runs', () => {
  it('lists the day: what is going, then each thing once with its number, a failure apart from the successes', () => {
    const noon = new Date(2026, 5, 10, 12).getTime() / 1000
    const at = (id: string, status: Job['status'], finished: number, over: Partial<Job> = {}) => job(id, status, { created: finished - 60, finished, ...over })
    const drift = { action: 'drift', target: null } as Partial<Job>
    const jobs = [at('d1', 'succeeded', noon - 3600, drift), at('d2', 'succeeded', noon - 1800, drift), at('d3', 'failed', noon - 5400, drift),
      job('run', 'running', { created: noon - 30, target: 'db' }), at('yesterday', 'succeeded', noon - 13 * 3600), at('c', 'succeeded', noon - 60)]
    expect(todaysRuns(jobs, noon).map((r) => [r.job.id, r.times])).toEqual([['run', 1], ['c', 1], ['d2', 2], ['d3', 1]])
  })
  it('keeps a failure only while no later run of the same job and target succeeded', () => {
    const jobs = [
      job('f1', 'failed', { finished: NOW - 4000 }), job('ok1', 'succeeded', { finished: NOW - 3000 }),
      job('f2', 'failed', { target: 'db', finished: NOW - 2000 }),
      job('f3', 'failed', { action: 'pipeline', job_def: 'nightly', target: null, finished: NOW - 1000 }),
      job('c', 'cancelled', { action: 'pipeline', job_def: 'nightly', target: null, finished: NOW - 10 }),
      job('old', 'failed', { target: 'cache', finished: NOW - 2 * 86400 }),
    ]
    expect(failedRuns(jobs, NOW).map((j) => j.id)).toEqual(['f3', 'f2'])
  })
})

describe('attention', () => {
  it('is empty when everything is as it should be', () => {
    const d = data({ live: live({ a: st('running') }), vms: [vm('a')], jobs: [job('1', 'succeeded')], hosts: [host('nas', true)], updates: { a: report('a', {}) } })
    expect(attention(d, NOW)).toEqual([])
  })
  it('names the disks that are almost full instead of the check that found them', () => {
    const disk = (name: string, percent: number) => ({ name, type: 'ext4', size: 100, used: percent, free: 100 - percent, percent, limit: 85, low: percent >= 85 })
    const found = (error: string | null, ...disks: ReturnType<typeof disk>[]) => ({ checked: NOW, read: NOW, error, disks })
    const failed = job('1', 'failed', { action: 'space-check', target: null })
    const d = data({ jobs: [failed], space: { machines: [{ name: 'db', ...found(null, disk('/', 92), disk('/srv', 10)) }], storages: found(null, disk('local', 87)), jobs: [] } })
    expect(attention(d, NOW)).toEqual([expect.objectContaining({ key: 'space', tone: 'warn', text: '2 disks are almost full', detail: 'db / (92%), storage local (87%)' })])
    d.space!.machines[0].error = 'not reachable'
    expect(attention(d, NOW).map((i) => i.key)).toEqual(['run-1', 'space'])
  })
  it('asks for the deletions this account may decide on, and only for those', () => {
    const del = (id: string, can_decide = true) => ({ id, status: 'waiting' as const, title: `Destroy ${id} on Proxmox`, lines: [], notes: [], request: '', token: 'agent', created: NOW, expires: NOW + 60, decided: null, decided_by: null, run: null, error: null, can_decide })
    expect(attention(data({ deletions: [del('web'), del('db', false)] }), NOW)).toEqual([expect.objectContaining({ key: 'deletions', text: 'Waits for you: Destroy web on Proxmox', href: '#/rollout/~deletions' })])
    expect(attention(data({ deletions: [del('web'), del('db')] }), NOW)[0].text).toBe('2 deletions wait for your approval')
    expect(attention(data({ deletions: [del('db', false)] }), NOW)).toEqual([])
  })
  it('says that the token is missing, and does not blame the machines for it', () => {
    const d = data({ live: { configured: false, ok: false, error: 'no token', checked: NOW, vms: {} }, vms: [vm('a')] })
    expect(attention(d, NOW)).toEqual([expect.objectContaining({ key: 'proxmox', tone: 'warn', href: '#/settings/proxmox' })])
  })
  it('reports an unreachable Proxmox as a failure', () => {
    const d = data({ live: { configured: true, ok: false, error: 'connection refused', checked: NOW, vms: {} } })
    expect(attention(d, NOW)[0]).toMatchObject({ key: 'proxmox', tone: 'bad', detail: 'connection refused' })
  })
  it('collects what needs a person, worst first, each with the page that deals with it', () => {
    const cert = (id: string, state: string, days: number | null) => ({ id, enabled: true, status: { state, days_left: days, error: state === 'failed' ? 'DNS timeout' : '' } }) as unknown as CertificateOut
    const drift: Drift = { checked: NOW, ok: true, items: [{ level: 'infra', vm: 'a', kind: 'update' }, { level: 'guest', vm: 'a', kind: 'changed' }, { level: 'infra', vm: 'b', kind: 'update' }] }
    const d = data({
      live: live({ a: st('stopped'), b: st('running') }),
      vms: [vm('a'), vm('b')],
      jobs: [job('9', 'failed')],
      hosts: [host('nas', false), host('old', false, false)],
      updates: { a: report('a', { packages: 5, security: 2 }), b: report('b', { images_outdated: 1 }) },
      states: { proxmox: true, apps: [], machines: [{ name: 'b', kind: 'vm', state: 'restart', busy: null, restart: { reason: 'installed updates ask for it', updates: 'installed updates ask for it' } }] } as unknown as DashboardData['states'],
      drift,
      certificates: [cert('wild', 'failed', null), cert('web', 'expiring', 6), cert('fine', 'valid', 60)],
      schedules: [{ id: 's1', name: 'nightly', enabled: true, error: 'bad cron' } as ScheduleRow],
      broken: { hosts: { 'hosts/x.yml': 'not YAML' }, certificates: {} },
    })
    const items = attention(d, NOW)
    expect(items.map((i) => [i.tone, i.key])).toEqual([
      ['bad', 'broken-hosts'], ['bad', 'run-9'], ['bad', 'host-nas'], ['bad', 'cert-wild'], ['bad', 'security'],
      ['warn', 'vm-a'], ['warn', 'cert-web'], ['warn', 'reboot'], ['warn', 'updates'], ['warn', 'schedule-s1'],
      ['drift', 'drift'],
    ])
    const by = Object.fromEntries(items.map((i) => [i.key, i]))
    expect(by['run-9']).toMatchObject({ text: 'Run failed: Roll out web (software only)', href: '#/jobs/9' })
    expect(by['vm-a']).toMatchObject({ text: 'a is stopped', detail: 'should be running', href: '#/vms/a' })
    expect(by['host-nas']).toMatchObject({ detail: 'timed out', href: '#/hosts/nas' })
    expect(by.security).toMatchObject({ text: '2 security updates pending', detail: 'a', href: '#/updates' })
    expect(by.updates).toMatchObject({ text: '1 update pending', detail: 'b' })
    expect(by.reboot).toMatchObject({ text: 'b needs a reboot', detail: 'Installed updates ask for it', href: '#/updates' })
    expect(by['cert-web'].text).toBe('Certificate web expires in 6 days')
    expect(by.drift).toMatchObject({ text: '3 differences between spec and reality', detail: 'a, b', href: '#/rollout/~drift' })
  })
})

describe('schedules and nodes', () => {
  it('gives the next enabled triggers, soonest first', () => {
    const rows = [{ id: 'a', enabled: true, next: NOW + 900 }, { id: 'b', enabled: false, next: NOW + 10 }, { id: 'c', enabled: true, next: null }, { id: 'd', enabled: true, next: NOW + 60 }] as ScheduleRow[]
    expect(nextSchedules(rows, 5).map((r) => r.id)).toEqual(['d', 'a'])
  })
  it('says when a trigger is due', () => {
    expect([30, 300, 7300, 3 * 86400].map((s) => until(NOW + s, NOW))).toEqual(['in under a minute', 'in 5 min', 'in 2 h', 'in 3 d'])
  })
  it('reads the node rows of Proxmox and survives an offline node without figures', () => {
    expect(nodeUsage([{ node: 'pve2', status: 'offline' }, { node: 'pve1', status: 'online', cpu: 0.25, maxcpu: 8, mem: 4, maxmem: 16, disk: 1, maxdisk: 10, uptime: 99 }])).toEqual([
      { node: 'pve1', online: true, cpu: 0.25, cpus: 8, mem: 4, maxmem: 16, disk: 1, maxdisk: 10, uptime: 99 },
      { node: 'pve2', online: false, cpu: 0, cpus: 0, mem: 0, maxmem: 0, disk: 0, maxdisk: 0, uptime: 0 },
    ])
  })
})

describe('headline', () => {
  const item = (tone: 'bad' | 'warn' | 'drift', text: string) => ({ key: text, tone, text, href: '#/', action: 'Open' })
  it('names the one thing that is wrong, else says how much there is', () => {
    expect(headline([])).toBe('Everything is as it should be')
    expect(headline([item('bad', 'Host nas is away'), item('warn', 'x')])).toBe('Host nas is away')
    expect(headline([item('bad', 'a'), item('bad', 'b')])).toBe('2 things are wrong')
    expect(headline([item('warn', 'a'), item('drift', 'b')])).toBe('Nothing is broken, 2 things to look at')
    expect(headline([item('warn', '3 updates pending')])).toBe('3 updates pending')
  })
})

describe('mergedHistory', () => {
  it('adds up the checks of a machine per step', () => {
    const check = (history: [number, number, number, number, number | null][]) => ({ history }) as ServiceMachine['checks'][number]
    expect(mergedHistory({ name: 'a', checked: NOW, error: null, waiting: [], checks: [check([[900, 3, 0, 0, 5], [0, 3, 0, 0, 5]]), check([[900, 1, 2, 0, 9]])] }))
      .toEqual([[0, 3, 0, 0, null], [900, 4, 2, 0, null]])
  })
})

describe('attention: the state of machines', () => {
  const own = (over: object) => ({ name: 'web', kind: 'vm', appliance: false, power: 'running', module: null, step: null, state: 'incomplete', reason: 'docker failed', next: 'continue', busy: null, run: 'r1', ...over }) as never
  const items = (machine: never) => attention(data({ vms: [vm('web')], live: live({ web: st('running') }), jobs: [job('r1', 'failed')], states: { proxmox: true, machines: [machine], apps: [] } }), NOW)
  it('tells an incomplete machine once, instead of the run that left it so', () => {
    expect(items(own({})).map((i) => [i.key, i.text, i.detail])).toEqual([['state-web', 'web is incomplete', 'docker failed']])
    expect(items(own({ run: 'r0' })).map((i) => i.key)).toEqual(['state-web', 'run-r1'])
    expect(items(own({ state: 'no_access' }))[0].text).toBe('Proxer cannot log in to web')
  })
  it('is quiet while a run is at it', () => {
    expect(items(own({ busy: { run: 'r2', action: 'deploy' } })).map((i) => i.key)).toEqual(['run-r1'])
  })
})

describe('attention: one cause is told once', () => {
  const answer = (name: string, status: string, module = 'nginx') => ({ name, status, module, source: '', reason: 'refused' }) as unknown as ServiceMachine['checks'][number]
  const asked = (checks: ServiceMachine['checks'], over: Partial<ServiceMachine> = {}): ServiceMachine => ({ name: 'web', checked: NOW - 10, error: null, waiting: [], checks, ...over })
  const failed = job('c', 'failed', { action: 'service-check', target: null })
  const keys = (over: Partial<DashboardData>) => attention(data({ jobs: [failed], ...over }), NOW).map((i) => i.key)
  it('names the service that is down, not the check that found it too', () => {
    expect(keys({ services: [asked([answer('Page', 'failed')])] })).toEqual(['services-web'])
    expect(keys({ services: [asked([answer('Page', 'ok')])] })).toEqual([])  // it answers again
  })
  it('keeps the failed check when the services do not say why', () => {
    expect(keys({})).toEqual(['run-c'])
    expect(keys({ services: [asked([answer('Page', 'ok')], { checked: NOW - 5000 })] })).toEqual(['run-c'])
    expect(keys({ services: [asked([answer('Page', 'unknown')])] })).toEqual(['run-c'])
    expect(attention(data({ jobs: [{ ...failed, target: 'db' }], services: [asked([answer('Page', 'ok')])] }), NOW).map((i) => i.key)).toEqual(['run-c'])
  })
  it('does not say of a machine that is stopped that its services could not be asked', () => {
    const services = [asked([answer('Page', 'unknown')], { error: 'not reachable' })]
    expect(attention(data({ vms: [vm('web')], live: live({ web: st('stopped') }), services }), NOW).map((i) => i.key)).toEqual(['vm-web'])
    expect(attention(data({ vms: [vm('web')], live: live({ web: st('running') }), services }), NOW).map((i) => i.key)).toEqual(['services-web'])
  })
  it('puts the apps only a proxy keeps away below that proxy', () => {
    const app = (id: string, down: string[]) => ({ app: { id, machine: 'web', version: '1', address: { proxy: 'npm' } }, name: id, running: '1', problem: '', status: 'failed', last_run: null, modules: [id],
      checks: ['Page', 'Address'].map((n) => ({ ...answer(n, down.includes(n) ? 'failed' : 'ok', id), machine: 'web', since: null })) }) as unknown as NonNullable<DashboardData['apps']>[number]
    const npm = (state: 'ok' | 'down') => service({ id: 'npm', name: 'NPM', capabilities: ['proxy'], health: { ...service().health!, state, kind: 'connect', message: 'refused' } })
    const items = attention(data({ apps: [app('docs', ['Address']), app('wiki', ['Page', 'Address'])], connections: [npm('down')] }), NOW)
    expect(items.map((i) => [i.key, i.detail])).toEqual([['app-wiki', 'Page: refused; Address: refused'], ['conn-npm', 'refused; not reached through it: docs']])
    expect(attention(data({ apps: [app('docs', ['Address'])], connections: [npm('ok')] }), NOW).map((i) => i.key)).toEqual(['app-docs'])
  })
})
