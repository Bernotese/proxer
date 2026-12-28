import { act, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Module, ModuleSelection } from '../types'
import { workspaceModule } from './hubFixtures'
import { pickable } from '../modules'
import ModuleSelector, { byApp } from './ModuleSelector'

const calls = vi.hoisted(() => ({ startJob: vi.fn() }))
vi.mock('../api', () => ({ api: calls }))

const input = (type: string, dflt: unknown = '') => ({ type, label: '', help: '', default: dflt, options: [], required: false })
const app = { ...workspaceModule('app', 'App', { state: 'hub', version: '1.0.0', source: null, update: null }),
  instances: 'name', remove: ['Stop it', 'Delete the settings'], inputs: { name: input('string', 'app'), password: input('secret') } } as unknown as Module
const plain = { ...workspaceModule('motd', 'Motd', { state: 'hub', version: '1.0.0', source: null, update: null }) } as Module

let root: Root
let box: HTMLElement
let now: ModuleSelection[]
const saved: ModuleSelection[] = [{ id: 'app', instance: 'one', inputs: {} }]

function Page({ dirty }: { dirty: boolean }) {
  const [modules, setModules] = useState<ModuleSelection[]>([...saved, { id: 'motd', inputs: {} }])
  now = modules
  return <ModuleSelector name="web" modules={modules} getsBaseline={false} baseline={null} catalog={[app, plain]} secretsSet={['app@one/password']}
    saved={saved} dirty={dirty} onChange={(p) => p.modules && setModules(p.modules)} />
}
const show = (dirty = false) => act(async () => root.render(<Page dirty={dirty} />))
const button = (text: string) => Array.from(box.querySelectorAll('button')).find((b) => b.textContent?.includes(text))
const click = (el?: Element | null) => { if (!el) throw new Error('nothing to click'); return act(async () => { (el as HTMLElement).click() }) }
const type = (el: HTMLInputElement, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event('input', { bubbles: true }))
})

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  calls.startJob.mockReset().mockResolvedValue({ id: 'run1' })
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
})
afterEach(async () => {
  await act(async () => root.unmount())
  box.remove()
  vi.unstubAllGlobals()
})

describe('modules Proxer adds by itself', () => {
  it('are no choice, unless one was chosen before', () => {
    const helper = { ...plain, id: 'postgresql-database', helper_for: ['postgresql'] } as Module
    expect(pickable([plain, helper]).map((m) => m.id)).toEqual(['motd'])
    expect(pickable([plain, helper], [{ id: 'postgresql-database' }]).map((m) => m.id)).toEqual(['motd', 'postgresql-database'])
  })
})

describe('several copies of a module', () => {
  it('adds a named copy and keeps the values of each apart', async () => {
    await show()
    expect(Array.from(box.querySelectorAll('button')).filter((b) => b.textContent?.includes('Add another'))).toHaveLength(1)
    await click(button('Add another App'))
    const name = box.querySelector<HTMLInputElement>('[aria-label="Name of the copy"]')!
    await type(name, 'one')
    expect(box.textContent).toContain('There is a copy with this name already.')
    await type(name, 'two')
    await click(button('Add'))
    expect(now.map((m) => [m.id, m.instance])).toEqual([['app', 'one'], ['motd', undefined], ['app', 'two']])
    const blocks = Array.from(box.querySelectorAll('.app-vars')).filter((b) => b.querySelector('strong.mono'))
    expect(blocks.map((b) => b.querySelector('strong')!.textContent)).toEqual(['one', 'two'])
    const text = blocks[1].querySelector<HTMLInputElement>('input')!
    await type(text, 'second')
    expect(now.find((m) => m.instance === 'two')!.inputs).toEqual({ name: 'second' })
    expect(now.find((m) => m.instance === 'one')!.inputs).toEqual({})
    await click(blocks[0].querySelector('button.icon-btn'))
    expect(now.map((m) => m.instance)).toEqual([undefined, 'two'])
  })
})

describe('removing a module from the machine', () => {
  it('asks with the steps and starts the run for that copy', async () => {
    const confirm = vi.fn(() => false)
    vi.stubGlobal('confirm', confirm)
    await show()
    await click(button('Remove from the machine'))
    expect(confirm.mock.calls.flat().join()).toContain('- Stop it\n- Delete the settings')
    expect(calls.startJob).not.toHaveBeenCalled()
    confirm.mockReturnValue(true)
    await click(button('Remove from the machine'))
    expect(calls.startJob).toHaveBeenCalledExactlyOnceWith('module-remove', 'web', { module: 'app@one' })
    expect(window.location.hash).toBe('#/jobs/run1')
  })
  it('waits until changes are saved', async () => {
    await show(true)
    expect((button('Remove from the machine') as HTMLButtonElement).disabled).toBe(true)
  })
})

describe('the modules an app brings', () => {
  const EFFECTIVE = [{ id: 'chrony', source: 'baseline' }, { id: 'nginx', source: 'vm' }, { id: 'docker', source: 'app:wiki' }, { id: 'compose@wiki', source: 'app:wiki' }]

  it('are grouped by app', () => {
    expect(byApp(EFFECTIVE)).toEqual([['wiki', ['docker', 'compose@wiki']]])
    expect(byApp()).toEqual([])
  })

  it('are shown with the way to the app, and nothing without an app', async () => {
    const render = (fromApps: typeof EFFECTIVE) => act(async () => root.render(
      <ModuleSelector name="web01" modules={[]} getsBaseline baseline={null} catalog={[]} secretsSet={[]} fromApps={fromApps} onChange={() => {}} />))
    await render(EFFECTIVE)
    expect(box.textContent).toContain('From apps')
    expect([...box.querySelectorAll('a')].map((a) => a.getAttribute('href'))).toEqual(['#/apps/wiki', '#/modules/docker', '#/modules/compose'])
    await render(EFFECTIVE.slice(0, 2))
    expect(box.textContent).not.toContain('From apps')
  })
})

describe('a module that needs another one', () => {
  const needy = (requires: string[]) => ({ ...plain, id: 'site', name: 'Site', requires }) as Module
  const render = (mod: Module) => act(async () => root.render(
    <ModuleSelector name="web" modules={[{ id: 'site', inputs: {} }]} getsBaseline={false} baseline={null} catalog={[mod, plain]} secretsSet={[]} onChange={() => {}} />))
  it('offers to add one the workspace has, and the hub for one it has not', async () => {
    await render(needy(['motd']))
    expect(button('Add motd')).toBeDefined()
    await render(needy(['nginx']))
    expect(button('Add nginx')).toBeUndefined()
    expect(box.querySelector('a[href="#/modules/~hub"]')!.textContent).toBe('get it from the hub')
  })
})
