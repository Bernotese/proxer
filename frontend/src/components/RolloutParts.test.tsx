import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { setOpenChanges } from '../openChanges'

const open = { count: 2, machines: [{ name: 'web01', kind: 'changed', type: 'vm', changes: [{ area: 'guest', module: 'users', what: 'inputs', part: 'baseline' }] }, { name: 'new01', kind: 'new', type: 'vm', changes: [] }],
  baseline: { machines: ['web01', 'web02'], outdated: ['web01'] } }
const startJob = vi.fn()
vi.mock('../api', () => ({
  api: {
    openChanges: () => Promise.resolve(open), apps: () => Promise.resolve({ apps: [{ app: { id: 'wiki' }, name: 'Wiki', problem: '' }], broken: {} }),
    states: () => Promise.resolve({ proxmox: true, machines: [], apps: [{ id: 'wiki', machine: 'new01', state: 'new', reason: '', next: null, busy: null, run: null }] }),
    startJob: (...a: unknown[]) => startJob(...a),
  },
}))
vi.mock('../me', () => ({ useRole: () => ({ can: () => true, writes: true }) }))
const { default: RolloutParts, RollOutBaseline } = await import('./RolloutParts')
const { api } = await import('../api')

let root: Root
let host: HTMLElement
const button = (text: string) => [...host.querySelectorAll('button')].find((b) => b.textContent!.includes(text))!
const tick = (text: string) => [...host.querySelectorAll('label')].find((l) => l.textContent!.includes(text))!.querySelector('input')!
const click = (el: HTMLElement) => act(async () => { el.click() })
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  setOpenChanges(null)
  startJob.mockReset().mockResolvedValue({ id: 'r1' })
  host = document.body.appendChild(document.createElement('div'))
  root = createRoot(host)
})
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals() })

it('starts what is ticked, and an app takes its new machine along', async () => {
  await act(async () => root.render(<RolloutParts changes={[]} />))
  expect(host.textContent).toContain('outdated on 1 of 2 machines')
  await click(tick('new01'))
  expect(tick('Wiki').checked).toBe(false)
  await click(tick('Wiki'))
  expect(tick('new01').checked).toBe(true)
  await click(button('Roll out selection'))
  expect(startJob.mock.calls).toEqual([
    ['deploy', null, { machines: ['new01'] }], ['configure', null, { part: 'baseline', machines: ['web01'] }], ['app-install', 'wiki', {}]])
  expect(window.location.hash).toBe('#/runs')
})

it('says how far it came when a start is refused', async () => {
  startJob.mockResolvedValueOnce({ id: 'r1' }).mockRejectedValueOnce(new Error('the queue is full'))
  await act(async () => root.render(<RolloutParts changes={[]} />))
  await click(button('Roll out selection'))
  expect(host.textContent).toContain('1 of 3 runs were started, then: the queue is full')
})

it('has the baseline as one button where it is edited', async () => {
  setOpenChanges(open as never)
  await act(async () => root.render(<RollOutBaseline />))
  await click(button('Roll out to 1 machine'))
  expect(startJob).toHaveBeenCalledWith('configure', null, { part: 'baseline', machines: ['web01'] })
  expect(window.location.hash).toBe('#/jobs/r1')
})

it('says what differs on Proxmox when nothing of the spec is open', async () => {
  const was = { ...open }
  Object.assign(open, { count: 0, machines: [], baseline: { machines: [], outdated: [] } })
  vi.spyOn(api, 'apps').mockResolvedValue({ apps: [], broken: {} } as never)
  try {
    const change = (vm: string, kind: string) => ({ vm, kind, field: 'memory' }) as never
    await act(async () => root.render(<RolloutParts changes={[change('web01', 'update'), change('old', 'unmanaged'), change('db', 'replace')]} />))
    expect(host.textContent).toContain('Everything saved is rolled out.')
    expect(host.textContent).toContain('On Proxmox web01 differs from what is saved. A rollout sets it back.')
  } finally { Object.assign(open, was); vi.restoreAllMocks() }
})
