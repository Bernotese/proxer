import { act } from 'react'
import { takeRemoval } from './rolloutHints'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import { MeContext } from '../me'
import { emptyVM, type BackupOverview, type ForeignGuest, type ForeignGuests, type HostOut, type Job, type MachineState, type Me, type Settings, type StatusReport, type UpdateReport, type VMOut } from '../types'
import VmList from './VmList'

const NOW = Date.now() / 1000
const admin: Me = { kind: 'user', name: 'admin', role: 'admin', scope: 'admin', admin: true }
const viewer: Me = { kind: 'user', name: 'guest', role: 'viewer', scope: 'read', admin: false }
const vm = (name: string, vmid: number, over: Partial<VMOut> = {}, tags: string[] = []): VMOut =>
  ({ vm: { ...emptyVM(), name, vmid, tags }, secrets_set: [], address: `10.0.0.${vmid - 90}`, drift: 0, modules_effective: [], module_warnings: [], ...over })
/** Stopped in the spec too, so the machine is "stopped" and not "not as specified". */
const stopped = (v: VMOut): VMOut => ({ ...v, vm: { ...v.vm, started: false } })
const FLEET = [vm('gateway', 101, { drift: 2 }, ['edge']), vm('web-01', 103, { drift: 1 }, ['prod']), stopped(vm('web-02', 104, {}, ['prod'])), vm('db-01', 102, {}, ['prod', 'db'])]
const running = (vmid: number, status = 'running') => ({ found: true, vmid, node: 'pve', status, ipv4: [`10.0.0.${vmid - 90}`], tags: ['proxer'] })
const LIVE = {
  configured: true, ok: true, error: null, checked: NOW,
  vms: { gateway: running(101), 'web-01': running(103), 'web-02': running(104, 'stopped'), 'db-01': running(102) },
} as unknown as StatusReport

const NOBODY: ForeignGuests = { ok: true, error: null, sees_all: true, command: 'pveum role add ProxerRead', guests: [] }
const guest = (name: string, vmid: number, over: Partial<ForeignGuest> = {}): ForeignGuest => ({ vmid, name, node: 'pve', type: 'qemu', suggested_name: name.toLowerCase(), pool: null,
  uptime: 60, disk_gb: 32, status: 'running', tags: [], tagged: false, cores: 2, memory_mb: 2048, reason: '', linkable: true, ...over })

let root: Root
let box: HTMLDivElement
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
const render = async (me: Me = admin) => { await act(async () => { root.render(<MeContext.Provider value={me}><VmList /></MeContext.Provider>) }); await flush() }
const remount = async () => { await act(async () => root.unmount()); root = createRoot(box); await render() }
const rows = () => [...box.querySelectorAll('.mrow')].map((r) => r.getAttribute('aria-label'))
const counter = (label: string) => [...box.querySelectorAll<HTMLButtonElement>('.fact-switch')].find((b) => b.textContent!.endsWith(label))!
const search = () => box.querySelector<HTMLInputElement>('input[type="search"]')!
const click = (b: HTMLElement) => act(async () => { b.click() })
const type = (value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(search(), value)
  search().dispatchEvent(new Event('input', { bubbles: true }))
})
const text = () => box.textContent ?? ''

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  window.sessionStorage.clear()
  window.history.replaceState(null, '', '#/machines')
  vi.spyOn(api, 'vms').mockResolvedValue(FLEET)
  vi.spyOn(api, 'status').mockResolvedValue(LIVE)
  vi.spyOn(api, 'modules').mockResolvedValue([])
  vi.spyOn(api, 'states').mockResolvedValue({ proxmox: true, machines: [], apps: [] })
  vi.spyOn(api, 'updates').mockResolvedValue({ vms: { 'db-01': { summary: { packages: 4, security: 0, images_outdated: 0, reboot: false } } as UpdateReport } })
  vi.spyOn(api, 'drift').mockResolvedValue({ checked: null, ok: true, items: [] })
  vi.spyOn(api, 'guests').mockResolvedValue(NOBODY)
  vi.spyOn(api, 'hosts').mockResolvedValue({ hosts: [], broken: {}, support: { os: [], arch: [] } })
  vi.spyOn(api, 'nodes').mockResolvedValue({ ok: true, nodes: [] })
  vi.spyOn(api, 'backups').mockRejectedValue(new Error('no backups'))
  vi.spyOn(api, 'doctor').mockResolvedValue([])
  vi.spyOn(api, 'settings').mockResolvedValue({ proxmox_endpoint: 'https://pve.lab:8006/' } as Settings)
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('Machines: the one state', () => {
  const own = (name: string, over: Partial<MachineState>): MachineState => ({ name, kind: 'vm', appliance: false, power: 'running', module: null, step: null, state: 'ready', reason: '', next: null, busy: null, run: null, ...over })
  const row = (name: string) => box.querySelector<HTMLElement>(`.mrow[aria-label="${name}"]`)!
  it('shows the state with its reason and the next step, and filters by it', async () => {
    vi.mocked(api.states).mockResolvedValue({ proxmox: true, apps: [], machines: [
      own('gateway', { state: 'incomplete', next: 'continue', reason: 'docker, Packages failed', run: 'r1', module: 'docker' }), own('web-01', {}),
      own('web-02', { state: 'changes', next: 'rollout', reason: '1 change not rolled out' }), own('db-01', { state: 'incomplete', next: 'continue', busy: { run: 'r2', action: 'deploy' } })] })
    const start = vi.spyOn(api, 'startJob').mockResolvedValue({ id: 'n1' } as Job)
    await render()
    expect(row('gateway').textContent).toContain('Incomplete')
    expect(row('gateway').querySelector('.state-why a')!.getAttribute('href')).toBe('#/jobs/r1')
    expect(row('web-01').querySelector('.mrow-status')!.textContent).toContain('Ready')
    expect(row('web-02').querySelector('.btn-link')!.getAttribute('href')).toBe('#/rollout/web-02')
    // a run works on it: that, and no button beside it
    expect(row('db-01').querySelector('.mrow-status a')!.getAttribute('href')).toBe('#/jobs/r2')
    expect(row('db-01').querySelector('.mrow-status button')).toBeNull()
    await click(counter('with open changes'))
    expect(rows()).toEqual(['web-02'])
    await click(counter('incomplete'))
    expect(rows()).toEqual(['gateway', 'db-01'])
    await click(row('gateway').querySelector<HTMLButtonElement>('.mrow-status button')!)
    expect(start).toHaveBeenCalledWith('deploy', 'gateway', {})
  })
  it('shows the reboot as something to do, once, beside any state', async () => {
    const due = { reason: 'kernel 2 is installed, 1 is still running', updates: 'kernel 2 is installed, 1 is still running' }
    const waits = { summary: { packages: 0, security: 0, images_outdated: 0, reboot: true } } as UpdateReport
    vi.mocked(api.updates).mockResolvedValue({ vms: { gateway: waits, 'db-01': waits } })
    vi.mocked(api.states).mockResolvedValue({ proxmox: true, apps: [], machines: [own('gateway', { state: 'restart', next: 'restart', reason: due.reason, restart: due }), own('db-01', { state: 'incomplete', restart: due })] })
    await render()
    const badges = (name: string) => [...row(name).querySelectorAll('.badge')].map((b) => b.textContent)
    expect(row('gateway').querySelector('.mrow-state')!.textContent).toBe('Ready')
    expect(badges('gateway')).toEqual(['reboot needed', '2 drift'])
    expect(row('gateway').textContent).toContain('Kernel 2 is installed')
    expect([...row('gateway').querySelectorAll('button')].map((b) => b.textContent)).toContain('Reboot…')
    expect(badges('db-01')).toEqual(['reboot needed'])
    await click(counter('to reboot'))
    expect(rows()).toEqual(['gateway', 'db-01'])
  })
  it('has no next step for somebody who only looks', async () => {
    vi.mocked(api.states).mockResolvedValue({ proxmox: true, apps: [], machines: [own('gateway', { state: 'incomplete', next: 'continue' })] })
    await render(viewer)
    expect(row('gateway').textContent).toContain('Incomplete')
    expect(row('gateway').querySelector('.mrow-status button')).toBeNull()
  })
})

describe('Machines: not in Proxer', () => {
  const others = () => box.querySelector<HTMLElement>('[aria-label="Not in Proxer"]')
  const menu = async (name: string) => { await click(others()!.querySelector<HTMLButtonElement>(`.mrow[aria-label="${name}"] button`)!); return [...document.querySelectorAll('[role="menuitem"]')].map((e) => e.textContent) }
  beforeEach(() => { vi.mocked(api.guests).mockResolvedValue({ ...NOBODY, guests: [guest('NAS', 120, { tags: ['old'] }), guest('dhcp', 121, { type: 'lxc' })] }) })

  it('lists them apart, to look at: no tick box, no state of Proxer, no counter', async () => {
    await render()
    expect(others()!.querySelectorAll('.mrow')).toHaveLength(2)
    expect(others()!.querySelector('input[type="checkbox"]')).toBeNull()
    expect(counter('running').textContent).toBe('3 running')
    const entries = await menu('NAS')
    expect(entries.map((e) => e!.split('…')[0].slice(0, 15))).toEqual(['Link as an appl', 'Import', 'Open in Proxmox'])
  })
  it('goes with the search and the kind, and not with a counter', async () => {
    await render()
    await type('#old')
    expect(rows()).toEqual(['NAS'])
    expect(text()).not.toContain('No machine matches')
    await type('')
    await click(counter('running'))
    expect(others()).toBeNull()
  })
  it('gives somebody who only looks the way to Proxmox and nothing else', async () => {
    await render(viewer)
    expect(await menu('NAS')).toEqual(['Open in Proxmox'])
  })
  it('says how to see the rest, to an admin only', async () => {
    vi.mocked(api.guests).mockResolvedValue({ ...NOBODY, sees_all: false })
    await render()
    expect(others()!.textContent).toContain('pveum role add ProxerRead')
    await act(async () => root.unmount()); root = createRoot(box)
    await render(viewer)
    expect(others()).toBeNull()
  })
  it('shows a machine that left Proxer and is still on Proxmox', async () => {
    vi.mocked(api.states).mockResolvedValue({ proxmox: true, apps: [], machines: [
      { name: 'gone', kind: 'vm', appliance: false, power: 'running', module: null, step: null, state: 'leftover', reason: 'removed from Proxer', next: null, busy: null, run: null, vmid: 109 }] })
    await render()
    expect(box.querySelector('[aria-label="Left on Proxmox"]')!.textContent).toContain('gone')
    expect(box.querySelector('[aria-label="Left on Proxmox"]')!.textContent).toContain('VM 109')
  })
})

describe('Machines: filter', () => {
  it('shows every machine and the counters as switches that are off', async () => {
    await render()
    expect(rows()).toEqual(['gateway', 'web-01', 'web-02', 'db-01'])
    expect(counter('running').textContent).toBe('3 running')
    expect(counter('stopped').textContent).toBe('1 stopped')
    expect(counter('with drift').textContent).toBe('2 with drift')
    expect(counter('with updates').textContent).toBe('1 with updates')
    expect([...box.querySelectorAll('.fact-switch')].every((b) => b.getAttribute('aria-pressed') === 'false')).toBe(true)
    expect(text()).not.toContain('Reset filter')
  })

  it('filters by a counter, shows it as active, and a second click takes the filter off', async () => {
    await render()
    await click(counter('with drift'))
    expect(rows()).toEqual(['gateway', 'web-01'])
    expect(counter('with drift').getAttribute('aria-pressed')).toBe('true')
    expect(counter('with drift').classList.contains('active')).toBe(true)
    expect(text()).toContain('2 of 4 machines')
    // the counters keep counting all machines
    expect(counter('stopped').textContent).toBe('1 stopped')
    await click(counter('with drift'))
    expect(rows()).toHaveLength(4)
  })

  it('combines the search with the drift counter', async () => {
    await render()
    await click(counter('with drift'))
    await type('web')
    expect(rows()).toEqual(['web-01'])
    await type('10.0.0.11')
    expect(rows()).toEqual(['gateway'])
    await type('#prod')
    expect(rows()).toEqual(['web-01'])
    await click(counter('with drift'))
    expect(rows()).toEqual(['web-01', 'web-02', 'db-01'])
    await type('102')
    expect(rows()).toEqual(['db-01'])
  })

  it('switches between states: one state at a time', async () => {
    await render()
    await click(counter('stopped'))
    expect(rows()).toEqual(['web-02'])
    await click(counter('running'))
    expect(rows()).toEqual(['gateway', 'web-01', 'db-01'])
    expect(counter('stopped').getAttribute('aria-pressed')).toBe('false')
  })

  it('tells no match apart from an empty inventory, and resets', async () => {
    await render()
    await type('nothing-like-this')
    expect(rows()).toEqual([])
    expect(text()).toContain('No machine matches the filter')
    expect(text()).toContain('None of the 4 machines fits the search “nothing-like-this”')
    expect(text()).not.toContain('Create the first machine')
    const reset = [...box.querySelectorAll('button')].filter((b) => b.textContent === 'Reset filter')
    expect(reset).toHaveLength(1)
    await click(reset[0])
    expect(rows()).toHaveLength(4)
    expect(search().value).toBe('')
  })

  it('shows the first steps, and no filter, on an empty inventory', async () => {
    vi.spyOn(api, 'vms').mockResolvedValue([])
    await render()
    expect(text()).toContain('Create the first machine')
    expect(text()).not.toContain('No machine matches')
    expect(search()).toBeNull()
  })

  it('keeps the filter when the page is left and opened again', async () => {
    await render()
    await click(counter('with drift'))
    await type('web')
    await remount()
    expect(rows()).toEqual(['web-01'])
    expect(search().value).toBe('web')
    expect(counter('with drift').getAttribute('aria-pressed')).toBe('true')
  })
})

describe('Machines: one list for everything', () => {
  const host = (name: string, connected: boolean, over: Partial<HostOut> = {}) => ({
    host: { name, address: '192.0.2.10', ssh_port: 2222, enabled: true, description: 'In the rack', tags: ['lab'], modules: [{ id: 'docker' }] },
    connection: { connected, ok: connected || null, checked: null, error: null, note: null, facts: connected ? { os_name: 'Debian 13', arch: 'arm64', cpus: 4, memory_mb: 7900 } : null },
    drift: 0, modules_effective: [{ id: 'docker', source: 'host' }], ...over,
  }) as unknown as HostOut
  const withHosts = (...hosts: HostOut[]) => vi.spyOn(api, 'hosts').mockResolvedValue({ hosts, broken: {}, support: { os: [], arch: [] } })
  const container = vm('dns', 110)
  container.vm = { ...container.vm, type: 'container' }
  const row = (name: string) => box.querySelector<HTMLElement>(`.mrow[aria-label="${name}"]`)!
  const menu = async (name: string) => {
    await click(row(name).querySelector<HTMLElement>('.row-menu > button')!)
    return [...row(name).querySelectorAll<HTMLElement>('[role=menuitem]')]
  }
  const labels = (items: HTMLElement[]) => items.map((x) => x.querySelector('span > span')!.textContent)
  const section = () => [...box.querySelectorAll('.mlist h2')].map((x) => x.textContent)

  it('groups by node, with the hardware last, and filters by kind', async () => {
    vi.spyOn(api, 'vms').mockResolvedValue([...FLEET, container])
    withHosts(host('pi', true))
    await render()
    expect(section()).toEqual(['pve', 'Hardware'])
    expect(rows()).toEqual(['gateway', 'web-01', 'web-02', 'db-01', 'dns', 'pi'])
    expect(row('pi').textContent).toContain('4 CPU, 7.7 GB')
    expect(row('pi').textContent).toContain('port 2222')
    const kinds = () => [...box.querySelectorAll<HTMLButtonElement>('.segmented button')]
    expect(kinds().map((b) => b.textContent)).toEqual(['All 6', 'Virtual machines 4', 'Containers 1', 'Hardware 1'])
    await click(kinds()[2])
    expect(rows()).toEqual(['dns'])
    expect(kinds()[2].getAttribute('aria-pressed')).toBe('true')
    // "connected" is a state of its own: a host does not count as running
    expect(counter('running').textContent).toBe('3 running')
    expect(counter('connected').textContent).toBe('1 connected')
  })

  it('opens for hardware only, and explains it while there is none', async () => {
    withHosts(host('pi', false))
    await act(async () => { root.render(<MeContext.Provider value={admin}><VmList kind="host" /></MeContext.Provider>) }); await flush()
    expect(rows()).toEqual(['pi'])
    withHosts()
    await act(async () => root.unmount()); root = createRoot(box)
    await act(async () => { root.render(<MeContext.Provider value={admin}><VmList kind="host" /></MeContext.Provider>) }); await flush()
    expect(text()).toContain('No hardware yet')
    expect(text()).toContain('Run the bootstrap package')
    expect(text()).not.toContain('No machine matches')
  })

  it('has the actions of a machine in its menu, by what it is and what the account may do', async () => {
    vi.spyOn(api, 'vms').mockResolvedValue([{ ...FLEET[0], modules_effective: [{ id: 'nginx', source: 'baseline' }] } as VMOut, FLEET[2], vm('new', 0)])
    withHosts(host('pi', true), host('nas', false))
    await render()
    expect(labels(await menu('gateway'))).toEqual(['Edit', 'Check software', 'Roll out software', 'Reboot…', 'Shut down…', 'Duplicate…', 'Rename…', 'Remove…', 'Open in Proxmox', 'Console'])
    expect(labels(await menu('web-02'))).toEqual(['Edit', 'Start…', 'Duplicate…', 'Rename…', 'Remove…', 'Open in Proxmox', 'Console'])
    expect(labels(await menu('new'))).toEqual(['Edit', 'Duplicate…', 'Rename…', 'Remove…'])
    expect(labels(await menu('pi'))).toEqual(['Edit', 'Check software', 'Roll out software', 'Rename…'])
    expect(labels(await menu('nas'))).toEqual(['Edit', 'Check connection', 'Rename…'])
    await act(async () => root.unmount()); root = createRoot(box)
    await render(viewer)
    expect(labels(await menu('gateway'))).toEqual(['Open', 'Open in Proxmox', 'Console'])
  })

  it('starts the run that the entry names, and checks a connection in place', async () => {
    vi.spyOn(api, 'vms').mockResolvedValue([{ ...FLEET[0], modules_effective: [{ id: 'nginx', source: 'baseline' }] } as VMOut])
    withHosts(host('nas', false))
    const start = vi.spyOn(api, 'startJob').mockResolvedValue({ id: 'j1' } as never)
    const check = vi.spyOn(api, 'checkHost').mockResolvedValue(host('nas', true))
    await render()
    await click((await menu('nas'))[1])
    expect(check).toHaveBeenCalledWith('nas')
    expect(row('nas').textContent).toContain('connected')
    expect(row('nas').textContent).not.toContain('not connected')
    await click((await menu('gateway'))[2])
    expect(start).toHaveBeenCalledWith('configure', 'gateway', {})
  })

  it('moves in the menu with the arrow keys, and Escape gives the focus back', async () => {
    await render()
    const items = await menu('gateway')
    const press = (key: string) => act(async () => { document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true })) })
    expect(document.activeElement).toBe(items[0])
    await press('ArrowDown')
    expect(document.activeElement).toBe(items[1])
    await press('End')
    expect(document.activeElement).toBe(items.at(-1))
    await press('ArrowDown')
    expect(document.activeElement).toBe(items[0])
    await press('Escape')
    expect(row('gateway').querySelector('[role=menu]')).toBeNull()
    expect(document.activeElement).toBe(row('gateway').querySelector('.row-menu > button'))
  })

  it('shows what the memory of a node is used for, but not to somebody who sees only some machines', async () => {
    const GB = 1024 ** 3
    vi.spyOn(api, 'nodes').mockResolvedValue({ ok: true, nodes: [{ node: 'pve', status: 'online', maxmem: 32 * GB, mem: 12 * GB }] })
    vi.spyOn(api, 'status').mockResolvedValue({ ...LIVE, vms: { gateway: { ...running(101), maxmem: 8 * GB, mem: 3 * GB }, 'web-02': { ...running(104, 'stopped'), maxmem: 4 * GB } } } as unknown as StatusReport)
    await render()
    expect(box.querySelector('.mem-text')!.textContent).toBe("20 GB of 32 GB memory free. Proxer's machines use 3.0 GB and may take up to 12 GB, everything else uses 9.0 GB.")
    // parts of what is in use and free; the stopped machine uses nothing and has none
    expect([...box.querySelectorAll<HTMLElement>('.mem-part')].map((x) => [x.className, x.style.flexBasis])).toEqual(
      [['mem-part c-blue', '9.375%'], ['mem-part other', '28.125%'], ['mem-part free', '62.5%']])
    await act(async () => root.unmount()); root = createRoot(box)
    await render({ ...viewer, machines: { gateway: ['read'] } })
    expect(box.querySelector('.mem')).toBeNull()
  })

  it('marks an old backup only where there is a backup server', async () => {
    const backups = (connections: unknown[]) => ({ checked: NOW, error: null, warn_hours: 48, storages: [], connections,
      machines: [{ name: 'gateway', state: 'overdue', last: { time: NOW - 3 * 86400 } }, { name: 'web-01', state: 'missing', last: null }] }) as unknown as BackupOverview
    vi.spyOn(api, 'backups').mockResolvedValue(backups([{}]))
    await render()
    const link = (name: string) => row(name).querySelector('a[href="#/backups"]')!
    expect(link('gateway').textContent).toBe('backup 3 d ago')
    expect(link('gateway').className).toContain('warn-text')
    vi.spyOn(api, 'backups').mockResolvedValue(backups([]))
    await remount()
    expect(link('web-01').textContent).toBe('no backup')
    expect(link('web-01').className).not.toContain('warn-text')
  })
})

const tick = (name: string) => click(box.querySelector<HTMLInputElement>(`[aria-label="Select ${name}"]`)!)
const press = (label: string, within: ParentNode = document) => click([...within.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent === label)!)
const dialog = () => document.querySelector<HTMLElement>('[role="dialog"]')!
const menu = async (name: string) => {
  await click(box.querySelector<HTMLButtonElement>(`[aria-label="Actions for ${name}"]`)!)
  return [...box.querySelectorAll<HTMLElement>('[role="menuitem"]')]
}

describe('Machines: several at once', () => {
  it('runs an action on the ticked machines it fits, and says which are left out', async () => {
    const start = vi.spyOn(api, 'startJob').mockResolvedValue({ id: 'r1' } as Job)
    await render()
    expect(box.querySelector('.bulk-bar')).toBeNull()
    await tick('web-01'); await tick('web-02')
    expect(box.querySelector('.bulk-bar')!.textContent).toContain('2 selected')
    await press('Shut down…')
    expect(dialog().textContent).toContain('web-02: does not run')
    expect(dialog().textContent).toContain('started: true')  // the spec says something else afterwards
    await press('Shut down', dialog())
    expect(start).toHaveBeenCalledWith('power', null, { machines: ['web-01'], action: 'shutdown' })
    expect(window.location.hash).toBe('#/jobs/r1')
  })

  it('takes the ticked machines out of the spec in place, says who still uses them, and leads to the rollout', async () => {
    const gone = vi.spyOn(api, 'deleteVm').mockResolvedValue({ ok: true })
    vi.spyOn(api, 'usage').mockImplementation(async (_kind, id) => ({ uses: [], used_by: id === 'web-01' ? [{ kind: 'job', id: 'nightly', how: ['hosts'] }] : [] }) as never)
    await render()
    await tick('web-01'); await tick('web-02')
    await press('Remove…'); await flush()
    expect(dialog().textContent).toContain('Still used by: job nightly (hosts)')
    expect(dialog().textContent).toContain('stay on Proxmox until a rollout with “Allow destroying” ticked')
    await press('Remove from the spec', dialog())
    expect(gone.mock.calls.map((c) => c[0])).toEqual(['web-01', 'web-02'])
    expect(window.location.hash).not.toBe('#/rollout')  // the list stays
    expect(dialog().textContent).toContain('web-01, web-02 are no longer in the spec')
    await press('Review rollout', dialog())
    expect(window.location.hash).toBe('#/rollout')
    expect(takeRemoval()).toBe(true)
  })

  it('does not promise an update check that the run would leave out', async () => {
    vi.spyOn(api, 'vms').mockResolvedValue([FLEET[1], { ...FLEET[3], vm: { ...FLEET[3].vm, started: false } }])
    await render()
    await tick('web-01'); await tick('db-01')
    await press('Check for updates…')
    expect(dialog().textContent).toContain('db-01: its spec says stopped')
  })

  it('never reaches a ticked machine that a filter hides', async () => {
    const start = vi.spyOn(api, 'startJob').mockResolvedValue({ id: 'r1' } as Job)
    await render()
    await click([...box.querySelectorAll('label')].find((l) => l.textContent === 'Select all')!.querySelector('input')!)
    await type('web')
    expect(box.querySelector('.bulk-bar')!.textContent).toContain('2 selected')
    await press('Check for updates…'); await press('Check for updates', dialog())
    expect(start).toHaveBeenCalledWith('updates', null, { machines: ['web-01'] })
  })

  it('adds and removes tags in one call', async () => {
    const tag = vi.spyOn(api, 'tagMachines').mockResolvedValue({ changed: ['web-01'] })
    await render()
    await tick('web-01'); await tick('db-01')
    await press('Tags…')
    expect(dialog().textContent).toContain('#db on 1 of 2')
    await click(dialog().querySelector<HTMLInputElement>('input[type="checkbox"]')!)
    const add = dialog().querySelector<HTMLInputElement>('input:not([type="checkbox"])')!
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(add, 'nightly')
      add.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await press('Save & commit', dialog())
    expect(tag).toHaveBeenCalledWith(['web-01', 'db-01'], ['nightly'], ['db'])
    expect(document.querySelector('[role="dialog"]')).toBeNull()
  })

  it('offers a limited account only its machines, and no tags, copy or rename', async () => {
    await render({ kind: 'user', name: 'kim', role: 'operator', scope: 'write', admin: false, machines: { 'web-01': ['read', 'run'], 'db-01': ['read'] } } as Me)
    expect([...box.querySelectorAll('.mrow-tick input')].map((i) => i.getAttribute('aria-label'))).toEqual(['Select web-01'])
    await tick('web-01')
    expect(box.querySelector('.bulk-bar')!.textContent).not.toContain('Tags')
    const labels = (await menu('web-01')).map((e) => e.textContent!)
    expect(labels.some((l) => l.startsWith('Duplicate') || l.startsWith('Rename'))).toBe(false)
  })

  it('shows a viewer no boxes', async () => {
    await render(viewer)
    expect(box.querySelector('.mrow-tick')).toBeNull()
  })
})

describe('Machines: the menu of a row', () => {
  it('links to the machine and its console in Proxmox, in a new tab', async () => {
    await render()
    const [page, console] = (await menu('web-01')).slice(-2) as HTMLAnchorElement[]
    expect(page.getAttribute('href')).toBe('https://pve.lab:8006/#v1:0:=qemu%2F103:4:::::::')
    expect(console.getAttribute('href')).toBe('https://pve.lab:8006/?console=kvm&novnc=1&vmid=103&vmname=web-01&node=pve&resize=off')
    expect([page.target, page.rel]).toEqual(['_blank', 'noreferrer'])
  })

  it('duplicates into the editor', async () => {
    await render()
    const entry = (await menu('web-01')).find((e) => e.textContent!.startsWith('Duplicate'))!
    expect(entry.getAttribute('href')).toBe('#/vms/new/web-01')
  })

  it('renames, shows where the old name is left, then opens the run', async () => {
    const rename = vi.spyOn(api, 'renameMachine').mockResolvedValue({ files: [], mentions: ['jobs/a.yaml: url'], run: { id: 'r9' } as Job })
    await render()
    await click((await menu('web-01')).find((e) => e.textContent!.startsWith('Rename'))!)
    const input = dialog().querySelector('input')!
    const submit = () => [...dialog().querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent === 'Rename')!
    const name = (v: string) => act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, v)
      input.dispatchEvent(new Event('input', { bubbles: true }))
    })
    expect(submit().disabled).toBe(true)
    await name('-no'); expect(submit().disabled).toBe(true)
    await name('shop'); await click(submit())
    expect(rename).toHaveBeenCalledWith('web-01', 'shop')
    expect(dialog().textContent).toContain('jobs/a.yaml: url')
    await press('Open the run', dialog())
    expect(window.location.hash).toBe('#/jobs/r9')
  })
})
