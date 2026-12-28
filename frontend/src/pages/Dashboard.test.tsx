import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import { MeContext } from '../me'
import { emptyVM, type Job, type Me, type VMOut } from '../types'
import Dashboard from './Dashboard'

const NOW = Date.now() / 1000
const vm = (name: string): VMOut => ({ vm: { ...emptyVM(), name }, secrets_set: [], address: '10.0.0.5', drift: 0, modules_effective: [], module_warnings: [] })
const failed: Job = {
  id: 'abc123', action: 'configure', target: 'web', options: {}, source: 'ui', status: 'failed', created: NOW - 300, finished: NOW - 200, lines: 3,
  job_def: null, actor: 'admin', params: {}, rerun_of: null, started: NOW - 290, cancel_requested: false, stages: [],
}
const viewer: Me = { kind: 'user', name: 'guest', role: 'viewer', scope: 'read', admin: false }
const admin: Me = { kind: 'user', name: 'admin', role: 'admin', scope: 'admin', admin: true }

let root: Root
let box: HTMLDivElement
const render = (me: Me) => act(async () => { root.render(<MeContext.Provider value={me}><Dashboard /></MeContext.Provider>) })
const text = () => box.textContent ?? ''
const title = () => box.querySelector('h1')?.textContent
const rows = () => [...box.querySelectorAll('.over-machines tbody tr')]

/** Every endpoint the page reads, answering like an instance without anything on it. */
function emptyApi() {
  vi.spyOn(api, 'status').mockResolvedValue({ configured: true, ok: true, error: null, checked: NOW, vms: {} })
  vi.spyOn(api, 'vms').mockResolvedValue([])
  vi.spyOn(api, 'images').mockResolvedValue({ error: null, images: [] })
  vi.spyOn(api, 'hosts').mockResolvedValue({ hosts: [], broken: {}, support: { os: [], arch: [] } })
  vi.spyOn(api, 'jobs').mockResolvedValue([])
  vi.spyOn(api, 'updates').mockResolvedValue({ vms: {} })
  vi.spyOn(api, 'drift').mockResolvedValue({ checked: null, ok: true, items: [] })
  vi.spyOn(api, 'serviceChecks').mockResolvedValue({ interval_min: 5, machines: [], summary: { ok: 0, failed: 0, unknown: 0 } })
  vi.spyOn(api, 'nodes').mockResolvedValue({ ok: true, nodes: [] })
  vi.spyOn(api, 'certificates').mockResolvedValue({ certificates: [], broken: {} })
  vi.spyOn(api, 'schedules').mockResolvedValue([])
  vi.spyOn(api, 'apps').mockResolvedValue({ apps: [], broken: {} })
  vi.spyOn(api, 'integrations').mockResolvedValue({ integrations: [], broken: {} })
  vi.spyOn(api, 'appSets').mockResolvedValue({ sets: [] })
  vi.spyOn(api, 'restoreTests').mockResolvedValue({ network: null, command: null, tests: [] })
  vi.spyOn(api, 'backups').mockResolvedValue({ checked: NOW, error: null, warn_hours: 48, machines: [], storages: [], connections: [] })
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  box = document.createElement('div')
  root = createRoot(box)
  emptyApi()
})
afterEach(async () => { await act(async () => root.unmount()) })

describe('Dashboard', () => {
  it('leads to the images first while none is built, and to the new machine once one is', async () => {
    const main = () => box.querySelector('.empty button.primary')?.textContent
    vi.spyOn(api, 'images').mockResolvedValue({ error: null, images: [{ id: 'debian-13', versions: [] }] } as never)
    await render(admin)
    expect(main()).toBe('Build an image first')
    // the way as a list: what is done is ticked, the next step is the link
    const steps = () => [...box.querySelectorAll('.first-steps li:not(.first-steps-also)')].map((li) => `${li.className || 'later'}: ${li.querySelector('strong')!.textContent}`)
    expect(steps()).toEqual(['done: Add an OS image', 'next: Build it once', 'later: Create the first machine'])
    expect(box.querySelector('.first-steps li.next a')!.getAttribute('href')).toBe('#/images')
    await act(async () => root.unmount())
    root = createRoot(box)
    vi.spyOn(api, 'images').mockResolvedValue({ error: null, images: [{ id: 'debian-13', versions: [{ vmid: 9000 }] }] } as never)
    await render(admin)
    expect(main()).toBe('Create a machine')
    expect(steps()).toEqual(['done: Add an OS image', 'done: Build it once', 'next: Create the first machine'])
  })

  it('shows the first steps on an empty instance, the create button only to who may write', async () => {
    await render(viewer)
    expect(title()).toBe('Nothing here yet')
    expect(text()).not.toContain('Create a machine')
    expect(text()).not.toContain('Check drift')
    await act(async () => root.unmount())
    root = createRoot(box)
    await render(admin)
    expect(text()).toContain('Create a machine')
    expect(text()).toContain('Check drift')
  })

  it('says in the heading what is wrong, then the machines, the room and the day', async () => {
    vi.spyOn(api, 'vms').mockResolvedValue([vm('web'), vm('db')])
    vi.spyOn(api, 'status').mockResolvedValue({ configured: true, ok: true, error: null, checked: NOW, vms: {
      web: { found: true, vmid: 101, node: 'pve', status: 'running', uptime: 7200, cpu: 0.2, cpus: 2, mem: 1, maxmem: 4, maxdisk: 0, netin: 0, netout: 0, ipv4: ['10.0.0.11'], lock: null },
      db: { found: true, vmid: 102, node: 'pve', status: 'stopped', uptime: 0, cpu: 0, cpus: 2, mem: 0, maxmem: 4, maxdisk: 0, netin: 0, netout: 0, ipv4: [], lock: null },
    } })
    vi.spyOn(api, 'jobs').mockResolvedValue([failed])
    vi.spyOn(api, 'nodes').mockResolvedValue({ ok: true, nodes: [{ node: 'pve', status: 'online', cpu: 0.5, maxcpu: 8, mem: 8, maxmem: 16, disk: 1, maxdisk: 4, uptime: 3600 }], storages: [{ storage: 'local-lvm', content: 'images,rootdir', disk: 25, maxdisk: 100 }, { storage: 'iso', content: 'iso', disk: 1, maxdisk: 2 }] })
    vi.spyOn(api, 'serviceChecks').mockResolvedValue({ interval_min: 5, summary: { ok: 1, failed: 0, unknown: 0 }, machines: [{ name: 'web', checked: NOW, error: null, waiting: [],
      checks: [{ module: 'nginx', source: 'module', name: 'Website', type: 'http', target: ':80', status: 'ok', reason: '', ms: 4, checked: NOW, since: NOW, history: [[Math.floor(NOW / 900) * 900, 3, 0, 0, 4]] }] }] })
    await render(admin)
    // the failed run is the one thing that is broken; db is stopped although the spec says started
    expect(title()).toBe('Run failed: Roll out web (software only)')
    expect(text()).toContain('1 of 2 machines run')
    expect(text()).not.toContain('Nothing here yet')
    expect([...box.querySelectorAll('.over-needs a')].map((a) => a.getAttribute('href'))).toEqual(['#/jobs/abc123', '#/vms/db'])
    expect(text()).toContain('db is stopped')
    expect(rows().map((r) => r.querySelector('a')?.getAttribute('href'))).toEqual(['#/vms/db', '#/vms/web'])
    expect(rows()[1].textContent).toContain('10.0.0.11')
    expect(rows()[1].textContent).toContain('Website answers')
    expect(rows()[1].querySelector('.svc-history i.ok')).not.toBeNull()
    expect(api.serviceChecks).toHaveBeenCalledWith(true)  // without it the API leaves the history out
    const node = box.querySelector('.dash-node')?.textContent
    expect(node).toContain('pve')
    expect(node).toContain('CPU at 50%')
    expect(node).toContain("memory given to Proxer's machines")
    // only what holds the disks of machines says whether another one fits
    expect([...box.querySelectorAll('.over-disks strong')].map((s) => s.textContent)).toEqual(['local-lvm'])
  })

  it('works without a Proxmox token: says so, and every other part still shows', async () => {
    vi.spyOn(api, 'status').mockResolvedValue({ configured: false, ok: false, error: 'no token', checked: NOW, vms: {} })
    vi.spyOn(api, 'nodes').mockResolvedValue({ ok: false, error: 'no Proxmox API token' })
    vi.spyOn(api, 'vms').mockResolvedValue([vm('web')])
    await render(admin)
    expect(text()).toContain('No Proxmox token yet')
    expect(text()).toContain('No data from Proxmox: no Proxmox API token')
    expect(rows()[0].textContent).toContain('no token')
    expect(text()).toContain('No runs yet')
  })

  it('keeps the page when one part fails to load', async () => {
    vi.spyOn(api, 'updates').mockRejectedValue(new Error('500 Internal Server Error'))
    vi.spyOn(api, 'vms').mockResolvedValue([vm('web')])
    await render(admin)
    expect(text()).toContain('Cannot load the updates: 500 Internal Server Error')
    expect(rows()).toHaveLength(1)
    // and it does not claim that all is well
    expect(title()).not.toContain('as it should be')
  })
})
