import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import { MeContext } from '../me'
import { emptyVM, type Me, type StatusReport, type UpdateReport, type VMOut } from '../types'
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
  vi.spyOn(api, 'updates').mockResolvedValue({ vms: { 'db-01': { summary: { packages: 4, security: 0, images_outdated: 0, reboot: false } } as UpdateReport } })
  vi.spyOn(api, 'drift').mockResolvedValue({ checked: null, ok: true, items: [] })
  vi.spyOn(api, 'doctor').mockResolvedValue([])
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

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

  it('says that the fleet-wide actions still cover all machines', async () => {
    await render()
    await click(counter('stopped'))
    expect(text()).toContain('Showing 1 of 4 machines. “Check drift” and “Review rollout” still cover all 4.')
    await act(async () => root.unmount()); root = createRoot(box)
    await render(viewer)
    expect(text()).toContain('Showing 1 of 4 machines. “Review rollout” still covers all 4.')
  })
})
