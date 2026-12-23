import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MeContext } from '../me'
import type { IntegrationDetail, Me, NodesInfo, SpaceReport } from '../types'
import Storage from './Storage'

const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', () => ({
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))

const conn = (id: string, capabilities = ['nas']) => ({
  id, name: id.toUpperCase(), type: 'truenas', endpoint: 'https://192.0.2.10', credentials: {}, tls: { verify: true }, enabled: true, label: 'TrueNAS', capabilities,
  status: { ok: true, message: 'fine', checked: 1 }, config: { datasets: [{ name: `${id}/media`, kind: 'filesystem', comment: '' }] },
}) as unknown as IntegrationDetail
const nodes = (over: Partial<NodesInfo> = {}): NodesInfo => ({ ok: true, storages: [
  { storage: 'tank-vm', node: 'pve', status: 'available', plugintype: 'zfspool', content: 'images,rootdir', disk: 2 ** 30, maxdisk: 4 * 2 ** 30 },
  { storage: 'away', node: 'pve', status: 'unknown', plugintype: 'nfs', shared: 1, content: 'backup' }], ...over })

let root: Root, box: HTMLElement
const show = async (only?: string, role = 'admin') => {
  const me = { kind: 'user', name: 'x', role, scope: role === 'viewer' ? 'read' : role, admin: role === 'admin' } as Me
  await act(async () => root.render(<MeContext.Provider value={me}><Storage only={only} /></MeContext.Provider>))
  for (let i = 0; i < 3; i++) await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
}
const button = (label: string) => [...box.querySelectorAll('button')].find((b) => b.textContent === label)
const sections = () => [...box.querySelectorAll('.net-conn')].map((s) => s.getAttribute('aria-label'))

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  for (const k of Object.keys(calls)) delete calls[k]
  const list = [conn('a'), conn('b'), conn('dns', ['dns'])]
  calls.nodes = async () => nodes()
  calls.integrations = async () => ({ integrations: list, broken: {} })
  calls.integration = async (id) => list.find((d) => d.id === id)
  calls.startJob = vi.fn(async () => ({ id: 'j1' }))
  box = document.body.appendChild(document.createElement('div')); root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

describe('storage', () => {
  it('shows the space of Proxmox and every NAS, and one alone by its address', async () => {
    await show()
    const rows = [...box.querySelectorAll('.store-list li')].map((l) => l.textContent)
    expect(rows[0]).toMatch(/away nfs, shared.*backups.*not reachable/)
    expect(rows[1]).toMatch(/tank-vm.*VM disks, container volumes.*free/)
    expect(sections()).toEqual(['A', 'B'])
    expect(box.textContent).toContain('a/media')
    await show('b')
    expect(sections()).toEqual(['B'])
    expect(box.querySelector('.store-list')).toBeNull()
  })

  it('starts the check of one NAS, but not for a viewer', async () => {
    await show('b')
    await act(async () => { button('Check')!.click() })
    expect(calls.startJob).toHaveBeenCalledWith('nas-check', 'b')
    await show('b', 'viewer')
    expect(button('Check')).toBeUndefined()
    expect(button('New NFS share')).toBeUndefined()
  })

  it('says why there is nothing to see', async () => {
    calls.nodes = async () => ({ ok: false, error: 'connection refused' })
    calls.integrations = async () => ({ integrations: [], broken: {} })
    await show()
    expect(box.textContent).toContain('Proxmox unavailable: connection refused')
    expect(box.textContent).toContain('No NAS connected')
  })

  const space = (over: Partial<SpaceReport> = {}): SpaceReport => ({ storages: null, jobs: [], machines: [
    { name: 'db', checked: Date.now() / 1000, read: Date.now() / 1000, error: 'not reachable over SSH', disks: [] },
    { name: 'web', checked: Date.now() / 1000, read: Date.now() / 1000, error: null, disks: [
      { name: '/', type: 'ext4', size: 10 * 2 ** 30, used: 9 * 2 ** 30, free: 2 ** 30, percent: 90, limit: 85, low: true }] }], ...over })

  it('shows the disks of the machines, and creates the job that warns', async () => {
    let now = space()
    calls.space = async () => now
    calls.saveJobDef = vi.fn(async () => { now = space({ jobs: [{ id: 'disk-space', name: 'Disk space', enabled: true, schedules: ['0 * * * *'] }] }); return {} })
    await show()
    const rows = [...box.querySelectorAll('.store-list')][1].querySelectorAll('li')
    expect(rows[0].textContent).toMatch(/web.*\/.*free/)
    expect(rows[0].querySelector('.led-warn')).not.toBeNull()
    expect(rows[1].textContent).toMatch(/db.*not reachable over SSH/)
    await act(async () => { button('Warn me')!.click() })
    expect(calls.saveJobDef).toHaveBeenCalledWith(expect.objectContaining({ id: 'disk-space', triggers: { schedules: ['0 * * * *'], api: false } }), true)
    expect(button('Warn me')).toBeUndefined()
    expect(box.textContent).toContain('Watched by Disk space (every hour at :00)')
  })

  it('says when a check failed without a finding, with its run', async () => {
    calls.space = async () => space({ machines: [] })
    calls.startJob = async () => ({ id: '0a1b2c', status: 'failed' })
    await show()
    await act(async () => { button('Check now')!.click() })
    expect(box.querySelector('[role="alert"] a')!.getAttribute('href')).toBe('#/jobs/0a1b2c')
  })

  it('a viewer sees the disks but starts nothing', async () => {
    calls.space = async () => space()
    await show(undefined, 'viewer')
    expect(box.textContent).toContain('Disks of the machines')
    expect(button('Warn me')).toBeUndefined()
    expect(button('Check now')).toBeUndefined()
  })
})
