import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { age, forget, keep } from '../answers'
import { api } from '../api'
import { MeContext } from '../me'
import type { Job, MapReport, MapState, Me } from '../types'
import LabMap from './LabMap'

const admin: Me = { kind: 'user', name: 'admin', role: 'admin', scope: 'admin', admin: true }
const at = (name: string, over = {}) => ({ id: `machine:${name}`, kind: 'machine' as const, name, type: 'vm', node: 'pve', address: null, ...over })
const base = (states: Record<string, MapState> = {}): MapReport => {
  const parts: MapReport['parts'] = [
    { id: 'node:pve', kind: 'node', name: 'pve' }, at('build'), at('db-01'), at('documents'),
    { id: 'app:paperless', kind: 'app', name: 'Paperless', machine: 'documents', set: 'paperless-ngx', category: '', icon: 'file' },
    { id: 'database:db-01:postgresql', kind: 'database', name: 'PostgreSQL', machine: 'db-01', engine: 'postgresql', container: '' },
    { id: 'service:npm', kind: 'service', name: 'Proxy Manager', role: 'proxy', type: 'npm', label: 'NPM', capabilities: ['proxy'] },
    { id: 'service:pbs', kind: 'service', name: 'Backup server', role: 'backup', type: 'pbs', label: 'PBS', capabilities: ['backup'] },
  ]
  return {
    checked: 1000, proxmox: { ok: true, error: null }, parts, unread: [],
    connections: [
      { from: 'app:paperless', to: 'machine:documents', kind: 'runs-on', reason: 'runs on it' }, { from: 'database:db-01:postgresql', to: 'machine:db-01', kind: 'runs-on', reason: 'runs on it' },
      { from: 'app:paperless', to: 'database:db-01:postgresql', kind: 'database', reason: 'its database' }, { from: 'app:paperless', to: 'service:npm', kind: 'proxy', reason: 'docs.lab.example' },
      { from: 'machine:documents', to: 'service:pbs', kind: 'backup', reason: 'job Nightly' },
    ],
    states: Object.fromEntries(parts.map((p) => [p.id, states[p.id] ?? { state: 'ok', text: 'fine' }])),
  }
}
let root: Root
let box: HTMLDivElement
let jobs: Job[]
const show = async (me: Me = admin) => { await act(async () => root.render(<MeContext.Provider value={me}><LabMap /></MeContext.Provider>)); await wait(0) }
const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const part = (id: string) => box.querySelector<HTMLButtonElement>(`[data-id="${id}"]`)
const panel = () => box.querySelector<HTMLElement>('.map-info')
const click = (el: Element, detail = 1) => act(async () => { el.dispatchEvent(new MouseEvent('click', { bubbles: true, detail })) })
const press = (name: string) => click([...box.querySelectorAll('button')].find((b) => b.textContent === name)!)
const ids = () => [...box.querySelectorAll<HTMLElement>('[data-id]')].map((e) => e.dataset.id)

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.useFakeTimers()
  forget()
  jobs = []
  vi.spyOn(api, 'jobs').mockImplementation(async () => jobs)
  vi.spyOn(api, 'map').mockResolvedValue(base())
  box = document.createElement('div'); document.body.append(box); root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('shows every machine with its apps, and folds the ones without', async () => {
  await show()
  expect(box.querySelector('.page-facts')?.textContent).toBe('1 app3 machines')
  expect(part('app:paperless')?.closest('[data-box]')?.getAttribute('aria-label')).toBe('documents')
  expect(box.querySelector('summary')?.textContent).toBe('1 machine without apps')
  expect(part('machine:build')).toBeNull()
  // what a line shows is there as words too
  expect(part('app:paperless')?.textContent).toContain('needs PostgreSQL on db-01, Proxy Manager')
})

it('says what the selected part needs, what needs it and where it is backed up', async () => {
  await show()
  await click(part('machine:db-01')!)
  expect(part('machine:db-01')?.getAttribute('aria-pressed')).toBe('true')
  expect(panel()?.textContent).toContain('Needed byPostgreSQL on db-01 runs on itPaperless through PostgreSQL on db-01')
  expect(part('service:npm')?.className).toContain('dim')
  expect(part('app:paperless')?.className).not.toContain('dim')
  await click(part('machine:documents')!)
  expect(panel()?.textContent).toContain('Backed up onBackup server job Nightly')
  expect(panel()?.textContent).not.toContain('Needs')
  expect(panel()?.querySelector('a')?.getAttribute('href')).toBe('#/vms/documents')
  await click(part('service:pbs')!)
  expect(panel()?.textContent).toContain('Backs updocuments job Nightly')
  await click(part('service:pbs')!)
  expect(panel()).toBeNull()
})

it('works with the keyboard: Enter goes to the panel, Escape back to the part', async () => {
  await show()
  part('app:paperless')!.focus()
  await click(part('app:paperless')!, 0)  // a click from Enter has no position
  expect(document.activeElement).toBe(panel())
  await click([...panel()!.querySelectorAll('button.link')].find((b) => b.textContent === 'db-01')!)
  expect(panel()?.querySelector('h2')?.textContent).toBe('db-01')
  expect(document.activeElement).toBe(panel())
  await act(async () => { document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })) })
  expect(panel()).toBeNull()
  expect(document.activeElement).toBe(part('machine:db-01'))
})

it('names what to look at first when an app does not answer', async () => {
  vi.mocked(api.map).mockResolvedValue(base({ 'app:paperless': { state: 'bad', text: 'does not answer' }, 'database:db-01:postgresql': { state: 'bad', text: 'does not answer' }, 'machine:db-01': { state: 'warn', text: 'stopped, should be running' } }))
  await show()
  expect(box.querySelector('.page-facts')?.textContent).toContain('1 app has a problem')
  await click(part('app:paperless')!)
  expect(panel()?.textContent).toContain('Look at db-01 first: stopped, should be running.')
})

it('shows only what needs attention, and all of it again for a part that is fine', async () => {
  await show()
  await press('Needs attention')
  expect(box.textContent).toContain('Nothing needs attention')
  await press('Everything')
  vi.mocked(api.map).mockResolvedValue(base({ 'app:paperless': { state: 'bad', text: 'does not answer' } }))
  await wait(10_000)
  await press('Needs attention')
  expect(ids()).toEqual(['service:npm', 'machine:documents', 'app:paperless', 'service:pbs'])
  await click(part('app:paperless')!)
  await click([...panel()!.querySelectorAll('button.link')].find((b) => b.textContent === 'db-01')!)
  expect(part('machine:db-01')).not.toBeNull()
})

it('follows an installation without a reload, faster while it goes', async () => {
  await show()
  const asked = () => vi.mocked(api.map).mock.calls.length
  const before = ids()
  const now = base()
  now.parts.push(at('wiki'), { id: 'app:outline', kind: 'app', name: 'Outline', machine: 'wiki', set: 'outline', category: '', icon: '' })
  now.states['machine:wiki'] = { state: 'ok', text: 'running' }
  now.states['app:outline'] = { state: 'warn', text: 'not installed yet' }
  vi.mocked(api.map).mockResolvedValue(structuredClone(now))
  await wait(10_000)
  expect(part('app:outline')?.textContent).toContain('not installed yet')
  expect(part('machine:wiki')?.closest('.map-m')?.className).toContain('map-new')
  expect(part('app:paperless')?.closest('.map-m')?.className).not.toContain('map-new')
  expect(ids().filter((id) => before.includes(id))).toEqual(before)  // nothing moved
  now.states['app:outline'] = { state: 'busy', text: 'being installed', run: 'r1' }
  vi.mocked(api.map).mockResolvedValue(structuredClone(now))
  await wait(10_000)
  const n = asked()
  await wait(5_000)
  expect(asked()).toBe(n + 1)
  await click(part('app:outline')!)
  expect([...panel()!.querySelectorAll('a')].map((a) => a.getAttribute('href'))).toEqual(['#/jobs/r1', '#/apps/outline'])
  expect(part('app:outline')?.querySelector('.led-busy')).not.toBeNull()
})

it('asks at once when a run starts or ends, and again when an older request was still on its way', async () => {
  await show()
  const asked = () => vi.mocked(api.map).mock.calls.length
  const runs = (list: Partial<Job>[]) => act(async () => { keep('/api/jobs', JSON.stringify(list), age()); await vi.advanceTimersByTimeAsync(0) })
  let n = asked()
  await runs([{ id: 'r1', status: 'running' }])
  expect(asked()).toBe(n + 1)
  expect(box.querySelector('.page-facts')?.textContent).toContain('1 run going')
  let answer = (_: MapReport) => {}
  vi.mocked(api.map).mockImplementationOnce(() => new Promise((r) => { answer = r }))
  await wait(10_000)
  n = asked()
  await runs([])  // while the answer from before is still missing
  expect(asked()).toBe(n)
  await act(async () => answer(base()))
  expect(asked()).toBe(n + 1)
})

it('opens the hardware page for a database on hardware', async () => {
  const r = base()
  Object.assign(r.parts.find((p) => p.id === 'machine:db-01')!, { type: 'host', node: null })
  vi.mocked(api.map).mockResolvedValue(r)
  await show()
  await click(part('database:db-01:postgresql')!)
  expect(panel()?.querySelector('a')?.getAttribute('href')).toBe('#/hosts/db-01')
})

it('gives the focus to the filter when the selected part is no longer in sight', async () => {
  vi.mocked(api.map).mockResolvedValue(base({ 'app:paperless': { state: 'bad', text: 'does not answer' } }))
  await show()
  await press('Needs attention')
  await click(part('app:paperless')!, 0)
  vi.mocked(api.map).mockResolvedValue(base())
  await wait(10_000)
  expect(part('app:paperless')).toBeNull()
  await act(async () => { document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })) })
  expect(document.activeElement?.textContent).toBe('Needs attention')
})

it('says so when Proxmox is away, when a refresh fails and when there is nothing', async () => {
  vi.mocked(api.map).mockResolvedValue({ ...base(), proxmox: { ok: false, error: 'connection refused' }, unread: [{ kind: 'app', id: 'x', name: 'x', error: 'bad yaml' }] })
  await show()
  expect([...box.querySelectorAll('.error')].map((e) => e.textContent)).toEqual([expect.stringContaining('Proxmox does not answer'), expect.stringContaining('The app x')])
  await press('Needs attention')
  expect(box.textContent).toContain('No problem is known')  // and not that all is well
  await press('Everything')
  vi.mocked(api.map).mockRejectedValue(new Error('no answer'))
  await wait(10_000)
  expect(box.textContent).toMatch(/could not be refreshed, it shows how it was at .+: no answer/)
  expect(part('app:paperless')).not.toBeNull()
  vi.mocked(api.map).mockResolvedValue({ ...base(), parts: [], connections: [], states: {} })
  await wait(10_000)
  expect(box.textContent).toContain('Nothing is deployed yet')
  expect(box.querySelector('.empty a')?.getAttribute('href')).toBe('#/vms/new')
})

it('starts with an error when there never was an answer', async () => {
  vi.mocked(api.map).mockRejectedValue(new Error('no answer'))
  await show()
  expect(box.querySelector('[role="alert"]')?.textContent).toBe('no answer')
})
