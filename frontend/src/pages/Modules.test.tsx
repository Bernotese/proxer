import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MeContext } from '../me'
import type { Me, Module } from '../types'
import { workspaceModule } from './hubFixtures'
import Modules from './Modules'

const calls = vi.hoisted(() => ({ modules: vi.fn(), baseline: vi.fn(), machines: vi.fn(), variables: vi.fn(), module: vi.fn(), usage: vi.fn(), hub: vi.fn(), integrationTypes: vi.fn() }))
vi.mock('../api', () => ({ api: calls, ApiError: class extends Error {} }))

const me: Me = { kind: 'user', name: 'ops', role: 'operator', scope: 'write', admin: false }
const mod = (id: string, more: Partial<Module>): Module => workspaceModule(id, id, undefined, more)
let root: Root
let host: HTMLElement
const show = () => act(async () => root.render(<MeContext.Provider value={me}><Modules /></MeContext.Provider>))
const cards = () => [...document.querySelectorAll('.mod-card strong')].map((x) => x.textContent)
const choose = (label: string, value: string) => act(async () => {
  const el = document.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`)!
  el.value = value
  el.dispatchEvent(new Event('change', { bubbles: true }))
})

beforeEach(() => {
  host = document.body.appendChild(document.createElement('div'))
  root = createRoot(host)
  calls.hub.mockResolvedValue({ sets: [], modules: [] })
  calls.modules.mockResolvedValue([mod('docker', { category: 'Containers', used_by: ['web'] }), mod('nginx', { category: 'Web', drift_on: ['web'], used_by: ['web'] }), mod('ufw', { category: 'Security' })])
  calls.baseline.mockResolvedValue({ baseline: { enabled: true, modules: [{ id: 'ufw', inputs: { ports: [80] } }], exclude: ['pi'] }, secrets_set: [] })
})
afterEach(async () => { await act(async () => root.unmount()); host.remove() })

describe('modules overview', () => {
  it('filters by the counters of the title, by state and by category', async () => {
    await show()
    expect(cards()).toEqual(['docker', 'ufw', 'nginx'])
    const inUse = [...document.querySelectorAll<HTMLButtonElement>('.fact-switch')].find((b) => b.textContent === '2 in use')!
    await act(async () => inUse.click())
    expect(cards()).toEqual(['docker', 'nginx'])
    expect(inUse.getAttribute('aria-pressed')).toBe('true')
    await choose('Show', 'issues')
    expect(cards()).toEqual(['nginx'])
    await choose('Show', 'all')
    await choose('Category', 'Security')
    expect(cards()).toEqual(['ufw'])
  })

  it('offers only what there is something of', async () => {
    await show()
    const options = [...document.querySelectorAll('select[aria-label="Show"] option')].map((o) => o.textContent)
    expect(options[0]).toBe('All (3)')
    expect(options.some((o) => /\(0\)/.test(o ?? ''))).toBe(false)
  })

  it('asks for the baseline together with the modules, and names a module of it that is missing', async () => {
    calls.baseline.mockResolvedValue({ baseline: { enabled: true, modules: [{ id: 'gone', inputs: {} }], exclude: [] }, secrets_set: [] })
    let answer = (_: Module[]) => {}
    calls.modules.mockReturnValue(new Promise<Module[]>((r) => { answer = r }))
    calls.baseline.mockClear()
    await show()
    expect(calls.baseline).toHaveBeenCalledTimes(1)
    expect(document.querySelector('.card.baseline')).toBeNull()
    await act(async () => answer([mod('ufw', { category: 'Security' })]))
    expect(document.querySelector('.card.baseline a.chip')!.textContent).toContain('unknown module')
  })

  it('has the baseline in one line, with the machines it leaves out', async () => {
    await show()
    const line = document.querySelector('.card.baseline')!
    expect(line.querySelector('a.chip')?.getAttribute('href')).toBe('#/modules/ufw')
    expect(line.textContent).toContain('Not on: pi.')
  })
})

describe('the page of a module', () => {
  it('shows the keys of its file that nothing reads, and does not call it invalid', async () => {
    const warning = "unknown key 'require' is ignored: is 'requires' meant?"
    const odd = { ...mod('odd', { warnings: [warning] }), yaml: '', files: [], spec: {}, templates: {}, static_files: {} }
    calls.modules.mockResolvedValue([odd])
    calls.module.mockResolvedValue(odd)
    calls.usage.mockResolvedValue({ uses: [], used_by: [] })
    calls.machines.mockResolvedValue([])
    calls.hub.mockResolvedValue({ sources: [] })
    calls.integrationTypes.mockResolvedValue([])
    calls.variables.mockRejectedValue(new Error('not asked here'))
    await act(async () => root.render(<MeContext.Provider value={me}><Modules selected="odd" /></MeContext.Provider>))
    expect(document.querySelector('.warn')?.textContent).toBe(warning)
    expect(document.querySelector('.error')).toBeNull()
  })
})
