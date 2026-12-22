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
const tile = (label: string) => [...box.querySelectorAll<HTMLAnchorElement>('.dash-tile')].find((t) => t.textContent?.includes(label))

/** Every endpoint the page reads, answering like an instance without anything on it. */
function emptyApi() {
  vi.spyOn(api, 'status').mockResolvedValue({ configured: true, ok: true, error: null, checked: NOW, vms: {} })
  vi.spyOn(api, 'vms').mockResolvedValue([])
  vi.spyOn(api, 'hosts').mockResolvedValue({ hosts: [], broken: {}, support: { os: [], arch: [] } })
  vi.spyOn(api, 'jobs').mockResolvedValue([])
  vi.spyOn(api, 'updates').mockResolvedValue({ vms: {} })
  vi.spyOn(api, 'drift').mockResolvedValue({ checked: null, ok: true, items: [] })
  vi.spyOn(api, 'serviceChecks').mockResolvedValue({ interval_min: 5, machines: [], summary: { ok: 0, failed: 0, unknown: 0 } })
  vi.spyOn(api, 'nodes').mockResolvedValue({ ok: true, nodes: [] })
  vi.spyOn(api, 'certificates').mockResolvedValue({ certificates: [], broken: {} })
  vi.spyOn(api, 'schedules').mockResolvedValue([])
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  box = document.createElement('div')
  root = createRoot(box)
  emptyApi()
})
afterEach(async () => { await act(async () => root.unmount()) })

describe('Dashboard', () => {
  it('shows the first steps on an empty instance, the create button only to who may write', async () => {
    await render(viewer)
    expect(text()).toContain('Nothing here yet')
    expect(text()).toContain('Nothing needs attention')
    expect(text()).not.toContain('Create a machine')
    expect(text()).not.toContain('Check drift')
    await act(async () => root.unmount())
    root = createRoot(box)
    await render(admin)
    expect(text()).toContain('Create a machine')
    expect(text()).toContain('Check drift')
  })

  it('shows key figures, machines, runs and nodes, each linked to its page', async () => {
    vi.spyOn(api, 'vms').mockResolvedValue([vm('web'), vm('db')])
    vi.spyOn(api, 'status').mockResolvedValue({ configured: true, ok: true, error: null, checked: NOW, vms: {
      web: { found: true, vmid: 101, node: 'pve', status: 'running', uptime: 7200, cpu: 0.2, cpus: 2, mem: 1, maxmem: 4, maxdisk: 0, netin: 0, netout: 0, ipv4: ['10.0.0.11'], lock: null },
      db: { found: true, vmid: 102, node: 'pve', status: 'stopped', uptime: 0, cpu: 0, cpus: 2, mem: 0, maxmem: 4, maxdisk: 0, netin: 0, netout: 0, ipv4: [], lock: null },
    } })
    vi.spyOn(api, 'jobs').mockResolvedValue([failed])
    vi.spyOn(api, 'nodes').mockResolvedValue({ ok: true, nodes: [{ node: 'pve', status: 'online', cpu: 0.5, maxcpu: 8, mem: 8, maxmem: 16, disk: 1, maxdisk: 4, uptime: 3600 }] })
    await render(admin)
    expect(tile('machines')?.textContent).toContain('2')
    expect(tile('machines')?.getAttribute('href')).toBe('#/machines')
    expect(tile('running')?.textContent).toContain('1')
    expect(tile('failed run')?.getAttribute('href')).toBe('#/jobs/abc123')
    expect(text()).not.toContain('Nothing here yet')
    // db is stopped although the spec says started: it leads the list and is named under "Needs attention"
    expect([...box.querySelectorAll('.dash-machine')].map((a) => a.getAttribute('href'))).toEqual(['#/vms/db', '#/vms/web'])
    expect(text()).toContain('db is stopped')
    expect(text()).toContain('Run failed: configure web')
    expect(text()).toContain('10.0.0.11')
    expect(box.querySelector('.dash-node')?.textContent).toContain('pve')
    expect(box.querySelector('.dash-node')?.textContent).toContain('50%')
  })

  it('works without a Proxmox token: says so, and every other part still shows', async () => {
    vi.spyOn(api, 'status').mockResolvedValue({ configured: false, ok: false, error: 'no token', checked: NOW, vms: {} })
    vi.spyOn(api, 'nodes').mockResolvedValue({ ok: false, error: 'no Proxmox API token' })
    vi.spyOn(api, 'vms').mockResolvedValue([vm('web')])
    await render(admin)
    expect(text()).toContain('No Proxmox token yet')
    expect(text()).toContain('No data from Proxmox: no Proxmox API token')
    expect(box.querySelector('.dash-machine')?.textContent).toContain('no token')
    expect(text()).toContain('No runs yet')
  })

  it('keeps the page when one part fails to load', async () => {
    vi.spyOn(api, 'updates').mockRejectedValue(new Error('500 Internal Server Error'))
    vi.spyOn(api, 'vms').mockResolvedValue([vm('web')])
    await render(admin)
    expect(text()).toContain('Cannot load the updates: 500 Internal Server Error')
    expect(box.querySelector('.dash-machine')).not.toBeNull()
  })
})
