import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MeContext } from '../me'
import type { BackupMachine, BackupOverview, BackupSetup, BackupStep, Me, ProxmoxJobs } from '../types'
import Backups from './Backups'
import { attention } from './dashboardUtils'

const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))
const copied: string[] = []
vi.mock('../copy', () => ({ copyText: async (t: string) => { copied.push(t) } }))

const NOW = Date.now() / 1000
const backup = (over = {}) => ({ vmid: 101, time: NOW - 7200, storage: 'pbs', volid: 'pbs:backup/vm/101/1', size: 2 ** 32, verified: 'ok' as const, protected: false, notes: 'web01', ...over })
const machine = (over: Partial<BackupMachine>): BackupMachine => ({ name: 'web01', vmid: 101, state: 'ok', server: false, last: backup(), count: 1, backups: [backup()], jobs: [{ id: 'backup-machines', name: 'All', schedules: ['0 2 * * *'] }], ...over })
const overview = (machines: BackupMachine[], over: Partial<BackupOverview> = {}): BackupOverview => ({
  checked: NOW, error: null, warn_hours: 48, machines, storages: [{ storage: 'pbs', node: 'pve', type: 'pbs', enabled: true, active: true, total: 1, used: 0, error: null }],
  connections: [{ id: 'pbs', name: 'Backup server', storage: 'pbs', datastore: 'backup', machine: 'pbs', endpoint: 'https://10.0.0.50:8007' }], ...over,
})
const step = (id: string, state: BackupStep['state'], action: BackupStep['action'] = null): BackupStep => ({ id, where: 'NAS', title: `Step ${id}`, state, note: '', action })
const place = { node: 'pve', storage: 'local-lvm', bridge: 'vmbr0', image: 'debian-13', image_ready: false }
const setup = (steps: BackupStep[]): BackupSetup => ({ place, nas: [], setups: [{ id: 'pbs', name: 'Backup server', job: 'backup-setup', steps, done: steps.every((s) => s.state === 'done') }] })

let root: Root
let box: HTMLElement
const ran: unknown[][] = []
const text = () => document.body.textContent ?? ''
const button = (label: string) => [...document.querySelectorAll('button')].find((b) => (b.getAttribute('aria-label') ?? b.textContent) === label)
const click = (label: string) => act(async () => { button(label)!.click() })
const pick = async (machine: string, label: string) => {
  await click(`Actions for ${machine}`)
  await act(async () => { [...document.querySelectorAll<HTMLElement>('[role=menuitem]')].find((b) => b.textContent?.startsWith(label))!.click() })
}
const field = (label: string) => [...document.querySelectorAll('label')].find((l) => l.textContent?.startsWith(label))!.querySelector('input')!
const type = (label: string, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(field(label), value)
  field(label).dispatchEvent(new Event('input', { bubbles: true }))
})
const show = (me: Partial<Me> | null = null) => act(async () => { root.render(<MeContext.Provider value={me as Me | null}><Backups /></MeContext.Provider>) })

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  for (const k of Object.keys(calls)) delete calls[k]
  ran.length = 0; copied.length = 0
  Object.assign(calls, {
    backups: async () => overview([machine({})]),
    restoreTests: async () => ({ network: null, command: null, tests: [] }),
    jobDefs: async () => ({ jobs: [], broken: {} }),
    backupSetup: async () => setup([step('server', 'done')]),
    startJob: async (...a: unknown[]) => { ran.push(a); return { id: 'j1' } },
    runJobDef: async (...a: unknown[]) => { ran.push(['job', ...a]); return { id: 'j2' } },
  })
  box = document.body.appendChild(document.createElement('div'))
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

describe('the backup job in Proxmox', () => {
  const jobs = (over: Partial<ProxmoxJobs>): ProxmoxJobs => ({ enabled: true, state: 'ok', error: null, checked: NOW, command: 'pveum role add X', own: [],
    jobs: [{ id: 'proxer-backup-machines', job: 'backup-machines', schedule: '02:00', storage: 'pbs', machines: ['web01'], enabled: true }], ...over })
  const withJobs = (over: Partial<ProxmoxJobs>) => { calls.backups = async () => overview([machine({})], { proxmox_jobs: jobs(over) }) }
  const admin = { role: 'admin', admin: true } as Partial<Me>

  it('says who starts a schedule', async () => {
    withJobs({})
    await show(admin)
    expect(text()).toContain('web01, started by Proxmox')
    expect(text()).toContain('proxer-backup-machines')
  })
  it('shows the command while a right is missing, and checks again', async () => {
    withJobs({ state: 'rights', jobs: [] })
    const asked: unknown[] = []
    calls.syncBackupJobs = async (...a) => { asked.push(a[0]); withJobs({}); return jobs({}) }
    await show(admin)
    expect(text()).toContain('pveum role add X')
    await click('I ran it, check')
    expect(asked).toEqual([undefined])
    expect(text()).toContain('started by Proxmox')
  })
  it('gives the reason why Proxer starts one itself', async () => {
    withJobs({ jobs: [], own: [{ job: 'backup-machines', why: 'it has other steps as well' }] })
    await show(admin)
    expect(text()).toContain('started by Proxer: it has other steps as well')
  })
  it('is not for operators to change', async () => {
    withJobs({})
    await show({ role: 'operator', admin: false } as Partial<Me>)
    expect(button('Compare now')).toBeUndefined()
  })
})

describe('restore', () => {
  it('offers the good backups and starts only after the name is typed', async () => {
    const old = backup({ time: NOW - 90000, volid: 'pbs:backup/vm/101/0', notes: 'web01: before a restore' })
    calls.backups = async () => overview([machine({ count: 3, backups: [backup({ volid: 'pbs:backup/vm/101/2', verified: 'failed' }), backup(), old] })])
    await show()
    await pick('web01', 'Restore…')
    const select = document.querySelector<HTMLSelectElement>('.modal select')!
    expect([...select.options].map((o) => o.value)).toEqual(['pbs:backup/vm/101/1', 'pbs:backup/vm/101/0'])
    expect(text()).toContain('before a restore')
    expect(button('Restore')!.disabled).toBe(true)
    await type('Type web01', 'web0')
    expect(button('Restore')!.disabled).toBe(true)
    await type('Type web01', 'web01')
    calls.startJob = (...a: unknown[]) => { ran.push(a); return new Promise(() => {}) }
    await click('Restore')
    await click('Starting…')  // no second run while the first one starts
    expect(ran).toEqual([['vm-restore', 'web01', { backup: 'pbs:backup/vm/101/1', save: true, allow_overwrite: true }]])
  })

  it('is not there without the right to delete, a backup, or for the backup server', async () => {
    calls.backups = async () => overview([machine({}), machine({ name: 'db', backups: [], count: 0, last: null, state: 'missing' }), machine({ name: 'pbs', server: true })])
    await show({ scope: 'write', machines: { web01: ['read', 'run'], db: ['read', 'run', 'delete'], pbs: ['read', 'run', 'delete'] } } as Partial<Me>)
    await click('Actions for web01')
    expect(text()).toContain('Back up now')
    expect(text()).not.toContain('Restore…')
  })
})

describe('machines', () => {
  it('folds what is backed up, but not without a job or after a failed test', async () => {
    calls.backups = async () => overview([...['a', 'b', 'c', 'd'].map((name) => machine({ name })), machine({ name: 'nojob', jobs: [] }), machine({ name: 'broken' }), machine({ name: 'late', state: 'overdue' })])
    calls.restoreTests = async () => ({ network: null, command: null, tests: [{ id: 't', machine: 'broken', state: 'done', result: 'failed', summary: '', started: 1, finished: 2 }] })
    await show()
    const names = () => [...document.querySelectorAll('td.token strong')].map((e) => e.textContent)
    expect(names().slice(0, 3)).toEqual(['late', 'broken', 'nojob'])
    expect(names()).not.toContain('a')
    await act(async () => document.querySelector<HTMLButtonElement>('.fold-row button')!.click())
    expect(names()).toEqual(expect.arrayContaining(['a', 'b', 'c', 'd']))
  })
  it('says how good the backups are and starts one', async () => {
    calls.backups = async () => overview([machine({}), machine({ name: 'db', vmid: 102, state: 'missing', last: null, count: 0, backups: [], jobs: [] }), machine({ name: 'pbs', state: 'none', server: true, last: null, count: 0, backups: [], jobs: [] })])
    await show()
    expect(text()).toContain('backed up')
    expect(text()).toContain('2 h ago, 4.0 GB · verified')
    expect(text()).toContain('1 no backup')
    expect(text()).toContain('the backup server itself')
    expect(button('Actions for pbs')).toBeUndefined()
    await pick('db', 'Back up now')
    expect(ran).toEqual([['vm-backup', 'db']])
    await click('1 backup ▾')
    expect(document.querySelectorAll('.backup-list li').length).toBe(1)
  })

  it('shows the last test that says something, and starts one only when the network is there', async () => {
    const t = (id: string, result: string) => ({ id, machine: 'web01', state: 'done', result, summary: '', started: NOW, finished: NOW, ready_seconds: null, hold_until: null, leftover: null, job: null, actor: null })
    const tests = [t('b', 'error'), t('a', 'failed')]
    calls.restoreTests = async () => ({ network: null, command: null, tests })
    await show()
    expect(document.querySelector('td a[href="#/backups/test/a"]')!.textContent).toBe('failed')
    await click('Actions for web01')
    expect(text()).toContain('Test the backup…')
    calls.restoreTests = async () => ({ network: 'no bridge', command: 'x', tests })
    await click('Refresh')
    expect(text()).toContain('Back up now')
    expect(text()).not.toContain('Test the backup…')
  })

  it('puts what needs somebody first and says which job backs up what', async () => {
    const nightly = [{ id: 'backup-machines', name: 'All', schedules: ['0 2 * * *'] }]
    calls.backups = async () => overview([machine({ name: 'a' }), machine({ name: 'b', state: 'overdue', jobs: nightly }), machine({ name: 'c', state: 'failed', jobs: [{ id: 'weekly', name: '', schedules: ['0 5 * * 0'] }] })])
    await show()
    expect([...document.querySelectorAll('tbody tr td:first-child')].map((x) => x.textContent)).toEqual(['c', 'b', 'a'])
    const plans = [...document.querySelectorAll('.nas-alerts li')].map((x) => x.textContent)
    expect(plans[0]).toMatch(/All.*2 machines/)
    expect(plans[1]).toMatch(/weekly.*c$/)
  })

  it('checks and applies the settings of the backup server', async () => {
    calls.integration = async () => ({ id: 'pbs', enabled: true, config: {} })
    calls.backupServer = async () => ({ keep: { last: 0, daily: 14, weekly: 4, monthly: 3, yearly: 0 }, rules_job: 'backup-setup', version: '4.2', runs: { prune: null, gc: null, verify: null }, node: {}, report: null, datastore: { name: 'backup', total: 10, used: 5, dedup: null } })
    await show()
    expect(text()).toContain('14 days, 4 weeks, 3 months set in the job backup-setup')
    await click('Check')
    await click('Apply')
    expect(ran).toEqual([['pbs-check', 'pbs'], ['pbs-apply', 'pbs']])
    await show({ scope: 'read', admin: false } as Partial<Me>)
    expect(button('Apply')).toBeUndefined()
  })

  it('a limited account asks for its machines only', async () => {
    const asked = vi.fn(async () => setup([]))
    calls.backupSetup = asked
    calls.backups = async () => overview([machine({})], { connections: [], storages: [] })
    await show({ scope: 'write', admin: false, machines: { web01: ['read', 'run'] } } as Partial<Me>)
    expect(asked).not.toHaveBeenCalled()
    await click('Actions for web01')
    expect(text()).toContain('Back up now')
    expect(button('Back up all now')).toBeUndefined()
  })
})

describe('setup', () => {
  it('goes from the form to the first run', async () => {
    const sent: unknown[] = []
    calls.backups = async () => overview([], { connections: [], storages: [] })
    calls.backupSetup = async () => ({ setups: [], place, nas: [{ id: 'nas', name: 'NAS', pools: ['tank'] }] })
    calls.createBackupSetup = async (b) => { sent.push(b); return { id: 'pbs', machine: 'pbs', job: 'backup-setup', schedule_job: 'backup-machines' } }
    await show()
    await click('Set up a backup server…')
    calls.nodes = async () => ({ ok: true })
    expect(button('Create and start now')!.disabled).toBe(true)
    await type('Fixed address', '10.0.0.50/24')
    await type('Days', '14')
    const plan = document.querySelector('.setup-plan')!.textContent!
    for (const line of ['Builds the template Debian 13', 'Creates /mnt/tank/pbs on NAS with an NFS share only 10.0.0.50 may mount', 'Creates the VM pbs on the node pve, disk on local-lvm', 'Keeps 14 days, 4 weeks, 3 months', 'One command as root', 'daily at 02:00']) expect(plan).toContain(line)
    await click('Create and start now')
    expect(sent).toEqual([{ machine: { name: 'pbs', address: '10.0.0.50/24', gateway: null }, schedule: '0 2 * * *', keep: { last: 0, daily: 14, weekly: 4, monthly: 3, yearly: 0 }, nas: 'nas', dataset: 'tank/pbs', quota_gib: null }])
    expect(ran).toEqual([['job', 'backup-setup']])
  })

  it('says that an existing share has to be there, and can stop at the jobs', async () => {
    calls.backups = async () => overview([], { connections: [], storages: [] })
    calls.backupSetup = async () => ({ setups: [], place: { ...place, image_ready: true }, nas: [] })
    calls.createBackupSetup = async () => ({ id: 'pbs', machine: 'pbs', job: 'backup-setup', schedule_job: 'backup-machines' })
    await show()
    await click('Set up a backup server…')
    await type('Address of the share', 'nas:/mnt/tank/pbs')
    await type('Fixed address', '10.0.0.50/24')
    const plan = document.querySelector('.setup-plan')!.textContent!
    expect(plan).toContain('Nothing. nas:/mnt/tank/pbs has to be there')
    expect(plan).not.toContain('template')
    await click('Create the jobs only')
    expect(ran).toEqual([])
    expect(window.location.hash).toBe('#/jobs/def/backup-setup')
  })

  it('builds what Proxer can build in one run', async () => {
    calls.backupSetup = async () => setup([step('machine', 'todo', { kind: 'run', action: 'deploy', target: 'pbs' }), step('proxmox', 'waiting')])
    await show()
    expect(button('Create the machine')).toBeUndefined()
    await click('Build it')
    expect(ran).toEqual([['job', 'backup-setup']])
  })

  it('shows the command for the host and copies the password without showing it', async () => {
    calls.revealSecret = async (name) => ({ name, value: 'very-secret' })
    calls.backupSetup = async () => setup([step('server', 'done'), step('proxmox', 'todo', { kind: 'command', command: 'pvesm add pbs pbs', secret: 'pbs/proxmox' })])
    await show()
    expect(text()).toContain('pvesm add pbs pbs')
    await click('1. Copy the command')
    await click('2. Copy the password')
    expect(copied).toEqual(['pvesm add pbs pbs', 'very-secret'])
    expect(text()).not.toContain('very-secret')
  })
})

it('the dashboard speaks up only once there is a backup server', () => {
  const base = { live: null, vms: [], hosts: [], jobs: [], updates: {}, drift: null, certificates: [], schedules: [], services: [], broken: {} }
  const none = [machine({ name: 'db', state: 'missing' }), machine({ name: 'x', state: 'failed' })]
  expect(attention({ ...base, backups: overview(none, { connections: [] }) }, NOW)).toEqual([])
  expect(attention({ ...base, backups: overview(none) }, NOW).map((i) => [i.tone, i.key])).toEqual([['bad', 'backup-failed'], ['warn', 'backup-missing']])
})

describe('without a backup server', () => {
  const none = (over: Partial<BackupOverview> = {}) => overview([machine({ state: 'missing', last: null, count: 0, backups: [], jobs: [] })], { connections: [], ...over })
  const dir = (storage: string, active = true) => ({ storage, node: 'pve', type: 'dir', enabled: true, active, total: 1, used: 0, error: null })
  beforeEach(() => { calls.backupSetup = async () => ({ place, nas: [], setups: [], storage_commands: { nas: 'pveum acl modify /storage/nas' } }) })

  it('backs up to a storage of Proxmox that may hold backups', async () => {
    calls.backups = async () => none({ storages: [dir('old', false), dir('local'), dir('nas')] })
    await show()
    const select = [...document.querySelectorAll('label')].find((l) => l.textContent?.startsWith('Storage'))!.querySelector('select')!
    expect([...select.options].map((o) => o.value)).toEqual(['local', 'nas'])
    await act(async () => { select.value = 'nas'; select.dispatchEvent(new Event('change', { bubbles: true })) })
    expect(text()).toContain('pveum acl modify /storage/nas')
    await click('Back up all now')
    await pick('web01', 'Back up now')
    expect(ran).toEqual([['vm-backup', null, { storage: 'nas' }], ['vm-backup', 'web01', { storage: 'nas' }]])
  })

  it('creates the job for every night in one step, and names it once it is there', async () => {
    const saved: unknown[][] = []
    let jobs: { id: string; name: string; schedules: string[] }[] = []
    calls.backups = async () => overview([machine({ state: 'missing', last: null, count: 0, backups: [], jobs })], { connections: [], storages: [dir('nas')] })
    calls.saveJobDef = async (...args) => { saved.push(args); jobs = [{ id: 'nightly-backup', name: 'Nightly backup', schedules: ['0 1 * * *'] }]; return {} }
    await show()
    await click('Back up every night to nas')
    expect(saved[0][1]).toBe(true)  // a new job: never over one that exists
    expect(saved[0][0]).toMatchObject({ id: 'nightly-backup', triggers: { schedules: ['0 1 * * *'] },
      stages: [{ steps: [{ action: 'vm-backup', hosts: { all: true }, options: { storage: 'nas' } }] }] })
    expect(text()).toContain('On a schedule: Nightly backup')
    expect(text()).not.toContain('Back up every night')
  })

  it('keeps the offer while a job backs up only some machines', async () => {
    const some = [{ id: 'db-backup', name: 'DB backup', schedules: ['0 2 * * *'] }]
    calls.backups = async () => overview([machine({ jobs: some }), machine({ name: 'web02', vmid: 102, jobs: [] })], { connections: [], storages: [dir('nas')] })
    await show()
    expect(text()).toContain('On a schedule: DB backup, but not for 1 machine')
    expect(text()).toContain('Back up every night to nas')
  })

  it('backs up each machine to a storage its node has', async () => {
    const of = (name: string, node: string) => machine({ name, node, state: 'missing', last: null, count: 0, backups: [], jobs: [] })
    calls.backups = async () => ({ ...none({ storages: [{ ...dir('one'), nodes: ['pve'] }, { ...dir('two'), node: 'pve2', nodes: ['pve2'] }] }), machines: [of('web01', 'pve'), of('web02', 'pve2')] })
    await show()
    expect(button('Back up all now')).toBeUndefined()  // no storage fits both
    expect(text()).toContain('Only pve can use one')
    expect(text()).toContain('Another storage?')  // one Proxmox hides can be asked for here too
    expect(button('Show the command')).toBeDefined()
    await pick('web02', 'Back up now')
    expect(ran).toEqual([['vm-backup', 'web02', { storage: 'two' }]])
  })

  it('says how to allow backups on a storage when there is none', async () => {
    calls.backups = async () => none({ storages: [] })
    await show()
    expect(text()).toContain('Proxer sees no storage that may hold backups')
    calls.storageCommand = async (s) => `pveum acl modify /vms --for ${String(s)}`
    const input = document.querySelector<HTMLInputElement>('[aria-label="ID of the storage in Proxmox"]')!
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'nas')
      input.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => { button('Show the command')!.closest('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })) })
    expect(text()).toContain('--for nas')
    expect(text()).toContain('It covers every machine on Proxmox')
    expect(button('Back up all now')).toBeUndefined()
  })
})

describe('the way without a backup server', () => {
  it('keeps its place and what was typed when a refresh finds the last good backup overdue', async () => {
    let state: BackupMachine['state'] = 'ok'
    const storages = [{ storage: 'nfs', node: 'pve', type: 'nfs', enabled: true, active: true, total: 1, used: 0, error: null }]
    Object.assign(calls, {
      backups: async () => overview([machine({ state })], { connections: [], storages }),
      backupSetup: async () => ({ place, nas: [], setups: [], storage_commands: {} }),
    })
    await show()
    const details = [...document.querySelectorAll('details')].find((d) => d.textContent!.startsWith('Another storage?'))!
    const input = details.querySelector('input')!
    state = 'overdue'
    await click('Refresh')
    expect(text()).toContain('1 overdue')
    expect(input.isConnected).toBe(true)
  })
})
