import { describe, expect, it } from 'vitest'
import { appTodos, machineTodos, rebootDue, urgency } from './todo'
import { stateLook } from './states'
import { rebootReason, updateRow } from './updateList'
import { backupCell, type MachineItem } from './pages/machineItems'
import { isIn } from './pages/machineFilter'
import type { AppOut, BackupMachine, BackupOverview, MachineState, ServiceMachine, UpdateReport, VulnReport } from './types'

const KERNEL = 'kernel 6.12.9 is installed, 6.12.8 is still running'
const own = (over: Partial<MachineState> = {}): MachineState => ({ name: 'web', kind: 'vm', appliance: false, power: 'running', module: null, step: null, state: 'ready', reason: '', next: null, busy: null, run: null, restart: null, ...over })
const waits = (updates: string | null = KERNEL): Partial<MachineState> => ({ state: 'restart', next: 'restart', reason: updates ?? 'cores', restart: { reason: updates ?? 'cores: taken over with the next start', updates } })
const report = (summary: Partial<NonNullable<UpdateReport['summary']>> = {}, over: Partial<UpdateReport> = {}) => ({ vm: 'web', summary: { packages: 0, security: 0, reboot: false, images_outdated: 0, images_unknown: 0, ...summary }, ...over }) as UpdateReport
const item = (over: Partial<MachineItem> = {}): MachineItem => ({ name: 'web', kind: 'vm', href: '#/vms/web', tone: 'ok', text: 'running', drift: 0, own: own(), ...over }) as MachineItem
const keys = (m: MachineItem, x = {}) => machineTodos(m, x).map((t) => t.key)

describe('what there is to do about a machine', () => {
  it('has the reboot as a task, and the machine reads as ready', () => {
    const m = item({ own: own(waits()) })
    expect(stateLook(m.own!)).toEqual({ tone: 'ok', text: 'Ready' })
    expect(machineTodos(m)).toEqual([{ key: 'reboot', tone: 'warn', text: 'reboot', href: '#/vms/web', title: 'Kernel 6.12.9 is installed, 6.12.8 is still running' }])
  })
  it('leads to the page that has the button for it', () => {
    const href = (m: MachineItem) => machineTodos(m).find((t) => t.key === 'reboot')!.href
    expect(href(item({ kind: 'host', href: '#/hosts/web', own: own({ kind: 'host', ...waits() }) }))).toBe('#/updates')
    // another state has the button of the page of the machine
    expect(href(item({ own: own({ ...waits(), state: 'changes', next: 'rollout' }) }))).toBe('#/updates')
    expect(href(item({ own: own({ ...waits(null), state: 'changes', next: 'rollout' }) }))).toBe('#/vms/web')
  })
  it('lists everything, what is wrong first', () => {
    const services = { name: 'web', checks: [{ name: 'Website', status: 'failed' }, { name: 'SSH', status: 'ok' }] } as unknown as ServiceMachine
    const m = item({ own: own({ ...waits(), state: 'changes', changes: 2 }), report: report({ packages: 3, security: 1 }), drift: 1 })
    const list = machineTodos(m, { services, backup: { text: 'backup 3 d ago', tone: 'warn' }, full: ['/'] })
    expect(list.map((t) => `${t.tone} ${t.text}`)).toEqual(['bad 1 service down', 'bad 3 updates', 'warn 2 changes', 'warn reboot', 'warn disk almost full', 'warn backup overdue', 'drift 1 drift'])
    expect(urgency(list)).toBe(0)
    expect(urgency([])).toBe(3)
  })
  it('asks for nothing where nothing is to be done, or while a run is at it', () => {
    expect(keys(item({ report: report() }), { backup: { text: 'backup 2 h ago', tone: '' } })).toEqual([])
    expect(keys(item({ own: own({ ...waits(), busy: { run: 'r1', action: 'upgrade' } }) }))).toEqual([])
    expect(rebootDue(undefined)).toBeNull()
  })
  it('does not read a failed check for updates as nothing to do', () => {
    expect(machineTodos(item({ report: report({ packages: 3 }, { error: 'timed out' }) })).map((t) => t.text)).toEqual(['update check failed'])
    expect(keys(item({ report: report({}, { skipped: 'stopped' }) }))).toEqual([])
  })
})

describe('what there is to do about an app', () => {
  const app = (over = {}) => ({ app: { id: 'wiki', version: '1.0.0' }, running: '1.0.0', update: null, checks: [], problem: null, ...over }) as unknown as AppOut
  it('has a check that fails as something to do, like its machine', () => {
    expect(appTodos(app({ checks: [{ name: 'Address', status: 'failed' }] })).map((t) => `${t.tone} ${t.text}`)).toEqual(['bad 1 service down'])
  })
  it('names a newer version once', () => {
    expect(appTodos(app())).toEqual([])
    expect(appTodos(app({ update: '1.2.0' }), undefined, '1.2.0').map((t) => t.text)).toEqual(['version 1.2.0 is there'])
    expect(appTodos(app({ running: '0.9.0' })).map((t) => t.text)).toEqual(['1.0.0 not installed'])
  })
})

describe('a reboot is the same on every page', () => {
  const scan = { kernel: { running: 'a', version: '1', installed: [], newest: '2', candidate: null, meta: [], reboot: true } } as unknown as VulnReport
  it('the page Updates believes the state, and the reports only without it', () => {
    expect(rebootReason(report(), undefined, own(waits()))).toBe('Kernel 6.12.9 is installed, 6.12.8 is still running')
    expect(rebootReason(report({ reboot: true }), scan, own())).toBeNull()  // started again since
    expect(rebootReason(report(), scan)).toBe('Kernel 2 is installed, 1 is still running')
    expect(rebootReason(report(), undefined, own(waits(null)))).toBeNull()  // no update waits for it
    expect(updateRow({ name: 'web', kind: 'vm' } as never, report({}, { error: 'timed out' }), undefined, own(waits())).counts.reboot).toBe(1)
  })
  it('the filter finds it beside another state', () => {
    expect(isIn({ is: 'changes', reboot: true }, 'restart')).toBe(true)
    expect(isIn({ is: 'changes', reboot: true }, 'changes')).toBe(true)
    expect(isIn({ is: 'ready', reboot: false }, 'restart')).toBe(false)
  })
})

describe('the backup of a machine in a table', () => {
  const all = { error: null, connections: [{}], machines: [] } as unknown as BackupOverview
  const b = (over: Partial<BackupMachine>) => ({ name: 'pbs', state: 'none', server: false, last: null, ...over }) as BackupMachine
  it('says why there is none instead of nothing', () => {
    expect(backupCell(b({ server: true }), all)).toMatchObject({ text: 'not needed', tone: '', none: true })
    expect(backupCell(b({}), all)).toMatchObject({ text: 'not created yet', none: true })
    expect(backupCell(b({ state: 'unknown' }), all)).toMatchObject({ text: 'unknown', none: true })
    expect(backupCell(undefined, all, 'host')).toMatchObject({ text: 'not covered', none: true })
    expect(backupCell(b({ state: 'missing' }), all)).toEqual({ text: 'no backup', tone: 'warn' })
  })
})
