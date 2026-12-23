import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Integration, NasDetail, NasFolder, NasItem, NasOverview } from '../types'
import NasSection, { NasOverviewPanel } from './IntegrationNas'

// Every call of the component. One that a test did not set never answers.
const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))

const item = (over: Partial<NasItem>): NasItem => ({ kind: 'dataset', key: 'tank/media', status: 'ok', id: null, owned: true, changes: [], note: '', unmapped: [], type: 'filesystem', path: '/mnt/tank/media', ...over })
const detail = (items: NasItem[], nfs: NasDetail['nfs'] = []): NasDetail => ({
  id: 'nas', nfs, report: { checked: 1_800_000_000, mode: 'check', ok: true, error: null, items, changed: 0, failed: 0, counts: { ok: 1, create: 0, update: 0, conflict: 0, error: 0, delete: 0, foreign: 1 } },
})
const conn = (config: Record<string, unknown> = {}): Integration => ({
  id: 'nas', name: 'NAS', type: 'truenas', endpoint: 'https://nas.lab', credentials: { secret: 'k', username: 'proxer' }, tls: { verify: true, ca: null }, enabled: true, config,
})
const dataset = { name: 'tank/media', kind: 'filesystem', comment: '', compression: 'inherit', quota_gib: null, sparse: true, preset: 'generic' }

let root: Root
let box: HTMLElement
const saved: Integration[] = []
const added: NasFolder[] = []
const text = () => document.body.textContent ?? ''
const button = (label: string) => [...document.querySelectorAll('button')].find((b) => (b.getAttribute('aria-label') ?? b.textContent) === label)
const click = (label: string) => act(async () => { button(label)!.click() })
/** The entries of a row's menu, opened. */
const menu = async (of: string) => { await click(`Actions for ${of}`); return [...document.querySelectorAll<HTMLElement>('[role=menuitem]')] }
const pick = async (of: string, label: string) => { const e = (await menu(of)).find((x) => x.textContent!.startsWith(label))!; await act(async () => { e.click() }) }
const type = (el: Element, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event('input', { bubbles: true }))
})
const render = (config = {}, props = {}) => act(async () => { root.render(<NasSection conn={conn(config)} canWrite onSaved={() => {}} {...props} />) })

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('confirm', vi.fn(() => true))
  for (const k of Object.keys(calls)) delete calls[k]
  saved.length = 0; added.length = 0
  Object.assign(calls, {
    nas: async () => detail([item({})]),
    machines: async () => [{ name: 'web01', kind: 'vm', address: '10.0.0.5' }],
    addNasFolder: async (_: unknown, f: unknown) => { added.push(f as NasFolder); return detail([item({})]) },
    saveIntegration: async (i: unknown) => { saved.push(i as Integration); return i },
  })
  box = document.body.appendChild(document.createElement('div'))
  box.id = 'overlays'
  const app = box.appendChild(document.createElement('div'))
  root = createRoot(app)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

describe('datasets and shares', () => {
  it('shows what the last check said and hides what Proxer does not manage', async () => {
    calls.nas = async () => detail([item({}), item({ key: 'tank/theirs', status: 'foreign', owned: false })])
    await render({ datasets: [dataset] })
    expect(text()).toContain('tank/media')
    expect(text()).not.toContain('tank/theirs')
    await click('Show 1 not managed by Proxer')
    expect(text()).toContain('tank/theirs')
    expect((await menu('tank/theirs')).map((e) => e.textContent)).toEqual([expect.stringContaining('Take over')])
  })

  it('takes over a conflict with the kind, key and id of the check', async () => {
    const adopt = vi.fn(async () => detail([item({})]))
    Object.assign(calls, {
      nas: async () => detail([item({ kind: 'smb', key: 'Media', id: 7, status: 'conflict', owned: false, changes: [{ field: 'readonly', have: false, want: true }] })]),
      adoptNasItem: adopt, integration: async () => conn(),
    })
    await render({ smb: [{ name: 'media', path: '/mnt/tank/media', comment: '', readonly: true, browsable: true, purpose: 'default', enabled: true }] })
    expect(text()).toContain('readonly: is off, wanted on')
    await pick('media', 'Take over')
    expect(adopt).toHaveBeenCalledWith('nas', { kind: 'smb', key: 'Media', id: 7 })
  })

  it('adds an NFS share only when it says who may mount it', async () => {
    await render({ datasets: [dataset] })
    await click('New NFS share')
    await type(document.querySelector('input[placeholder="/mnt/tank/media"]')!, '/mnt/tank/media')
    expect(button('Add NFS share')!.disabled).toBe(true)
    await act(async () => { [...document.querySelectorAll('label')].find((l) => l.textContent!.includes('web01'))!.querySelector('input')!.click() })
    expect(button('Add NFS share')!.disabled).toBe(false)
    await click('Add NFS share')
    expect(added).toMatchObject([{ path: '/mnt/tank/media', dataset: false, nfs: { machines: ['web01'], everyone: false } }])
    expect(added[0].nfs).not.toHaveProperty('path')
    expect(saved).toEqual([])  // the connection stays as it is
    expect(text()).toContain('is a step of the job nas-shares now')
  })

  it('creates the missing dataset of a new share too, unless it is unticked', async () => {
    const add = async (untick: boolean) => {
      await click('New NFS share')
      await type(document.querySelector('input[placeholder="/mnt/tank/media"]')!, '/mnt/tank/photos')
      const box = (label: string) => [...document.querySelectorAll('label')].find((l) => l.textContent!.includes(label))!.querySelector('input')!
      await act(async () => { box('web01').click() })
      if (untick) await act(async () => { box('Create the dataset').click() })
      await click('Add NFS share')
    }
    await render({ datasets: [dataset] })
    await add(false)
    await add(true)
    expect(added.map((f) => f.dataset)).toEqual([true, false])
  })

  it('keeps the dialog open with the reason when saving fails', async () => {
    calls.addNasFolder = async () => { throw new Error('datasets: not allowed') }
    await render()
    await click('New dataset or volume')
    await type(document.querySelector('input[placeholder="tank/media"]')!, 'tank/new')
    await click('Add dataset')
    expect(text()).toContain('datasets: not allowed')
    expect(button('Add dataset')).toBeTruthy()
  })

  it('shows what the jobs want, with the way to the job', async () => {
    const share = item({ kind: 'nfs', key: '/mnt/tank/pbs', id: 3, job: 'backup-setup', clients: ['10.0.0.50'] })
    calls.nas = async () => ({
      ...detail([share, item({ key: 'tank/pbs', job: 'backup-setup' }), item({ key: 'tank/old', status: 'foreign', owned: false })]),
      steps: [{ job: 'backup-setup', step: 'share', options: { path: '/mnt/tank/pbs', nfs: { machines: ['pbs'] } } },
        { job: 'nas-shares', step: 'new', options: { path: '/mnt/tank/new', dataset: false, smb: { name: 'New' } } },
        { job: 'nas-shares', step: 'old', options: { path: '/mnt/tank/old' } }],
    })
    await render()
    expect(text()).toContain('from the job backup-setup')
    const rows = [...document.querySelectorAll('tbody tr')].map((r) => r.textContent!)
    expect(rows.length).toBe(3)
    expect(rows.find((r) => r.includes('New'))).toContain('not checked')
    expect((await menu('/mnt/tank/pbs')).map((e) => e.textContent)).toEqual(['Edit in the job backup-setup'])
    expect(button('Move into a job…')).toBeUndefined()
  })

  it('moves the entries of the connection into a job', async () => {
    const move = vi.fn(async () => ({ ...detail([]), job: 'nas-shares', moved: 1 }))
    Object.assign(calls, { nasToJob: move, integration: async () => conn() })
    await render({ datasets: [dataset] })
    await click('Move into a job…')
    expect(move).toHaveBeenCalledWith('nas')
    expect(text()).toContain('One entry moved into the job nas-shares')
  })

  it('says that removing a dataset keeps its data', async () => {
    await render({ datasets: [dataset] })
    await pick('tank/media', 'Remove')
    expect(vi.mocked(window.confirm).mock.calls[0][0]).toContain('never deletes a dataset')
    expect(saved[0].config.datasets).toEqual([])
  })

  it('offers no change to a viewer', async () => {
    await render({ datasets: [dataset] }, { canWrite: false })
    expect(button('Actions for tank/media')).toBeUndefined()
    expect(button('New NFS share')).toBeUndefined()
  })
})

describe('overview', () => {
  it('shows the parts it has and names the ones it could not read', async () => {
    const o: NasOverview = {
      read: 1_800_000_000, version: 'TrueNAS-25.10.9', notes: ['reading the alerts: no permission'], alerts: null, load: null, system: null,
      pools: [{ name: 'tank', status: 'DEGRADED', healthy: false, warning: true, detail: 'One disk is missing', used: 3 * 2 ** 30, available: 2 ** 30, raw_size: 8 * 2 ** 30, raw_allocated: 0, fragmentation: 0, scan: null }],
      disks: [{ name: 'sda', model: 'WD RED', serial: 'S1', size: 2 ** 40, type: 'HDD', pool: null, temperature: 41 }], update: { available: '25.10.10', url: null, error: null },
    }
    calls.nasOverview = async () => o
    await act(async () => { root.render(<NasOverviewPanel id="nas" />) })
    for (const s of ['degraded', 'One disk is missing', '(75%)', '41 °C', 'unused', 'update 25.10.10', 'no permission']) expect(text()).toContain(s)
  })
})
