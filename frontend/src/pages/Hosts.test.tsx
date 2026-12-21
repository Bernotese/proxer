import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { HostOut } from '../types'
import Hosts from './Hosts'

const LONG = 'a-host-with-a-very-long-name-that-has-to-wrap-on-a-narrow-screen'
const host = (name: string, connected: boolean, modules: string[] = []) => ({
  host: { name, address: '192.0.2.10', ssh_port: 22, enabled: true, description: 'In the rack', tags: ['lab'], modules: modules.map((id) => ({ id })) },
  connection: { connected, ok: connected ? true : null, checked: null, error: null, facts: null, note: null },
  drift: 0,
  modules_effective: modules.map((id) => ({ id, source: 'host' })),
}) as unknown as HostOut

const data = vi.hoisted(() => ({ hosts: [] as unknown[], started: [] as string[] }))
vi.mock('../api', () => ({
  api: {
    hosts: () => Promise.resolve({ hosts: data.hosts, broken: {}, support: { os: [], arch: [] } }),
    modules: () => Promise.resolve([]),
    updates: () => Promise.resolve({ vms: {} }),
    drift: () => Promise.resolve(null),
    startJob: (action: string, target: string) => { data.started.push(`${action} ${target}`); return Promise.resolve({ id: 'abc' }) },
  },
}))

let root: Root
let box: HTMLElement
const items = () => Array.from(document.querySelectorAll<HTMLElement>('.host-list > .host-item'))
const click = (el: Element) => act(async () => { (el as HTMLElement).click() })

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  data.hosts = [host('pi', true, ['docker']), host(LONG, false)]
  data.started = []
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
  await act(async () => root.render(<Hosts />))
})
afterEach(async () => {
  await act(async () => root.unmount())
  box.remove()
})

describe('Hosts: the compact list of a narrow screen', () => {
  it('shows name, state and the main action of every host without opening anything', () => {
    const [pi, long] = items()
    expect(pi.querySelector('.host-item-name a')?.getAttribute('href')).toBe('#/hosts/pi')
    expect(pi.querySelector('.host-item-id')?.textContent).toContain('connected')
    expect(Array.from(pi.querySelectorAll('.vm-actions button')).map((b) => b.textContent)).toEqual(['Check software', 'Apply software', ''])
    expect(long.querySelector('.host-item-name a')?.textContent).toBe(LONG)
    expect(long.querySelector('.host-item-id')?.textContent).toContain('not connected')
    expect(long.querySelector('.vm-actions button')?.textContent).toBe('Check connection')
  })

  it('keeps the details closed until asked, one host at a time', async () => {
    const [pi, long] = items()
    const toggle = pi.querySelector('.host-item-toggle')!
    const details = document.getElementById(toggle.getAttribute('aria-controls')!)!
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    expect(details.hidden).toBe(true)
    await click(toggle)
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    expect(details.hidden).toBe(false)
    expect(Array.from(details.querySelectorAll('dt')).map((d) => d.textContent)).toEqual(['Address', 'System', 'Modules', 'State', 'About'])
    expect(details.textContent).toContain('192.0.2.10')
    expect(long.querySelector<HTMLElement>('.host-item-details')?.hidden).toBe(true)
    await click(toggle)
    expect(details.hidden).toBe(true)
  })

  it('reaches every control with the keyboard: links and buttons, nothing else', () => {
    for (const el of items()[0].querySelectorAll('.host-item-head a, .host-item-toggle, .vm-actions button')) {
      expect(['A', 'BUTTON']).toContain(el.tagName)
      expect(el.getAttribute('tabindex')).toBeNull()
    }
  })

  it('starts the same run as the table', async () => {
    await click(items()[0].querySelector('.vm-actions button')!)
    expect(data.started).toEqual(['check pi'])
  })

  it('leaves the table of a wide screen in place', () => {
    expect(document.querySelectorAll('.host-wide .host-table tbody tr').length).toBe(2)
  })
})
