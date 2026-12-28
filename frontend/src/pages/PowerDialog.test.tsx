import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { emptyVM, type VM } from '../types'
import { PowerDialog, type PowerAction } from '../components/PowerDialog'

// Every call of the dialog. One that a test did not set never answers.
const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', () => ({
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))

/** What the API client throws for 409 "another job is still running" (see api.ts). */
const busyRunner = () => Object.assign(
  new Error('Another job is still running: deploy web02. Wait for it or cancel it. [run abc123]'),
  { status: 409, job: { id: 'abc123', action: 'deploy', target: 'web02' } },
)
const web01 = (started = true): VM => ({ ...emptyVM(), name: 'web01', image: 'debian-13', started })

let root: Root
let box: HTMLElement
let specChanged: ReturnType<typeof vi.fn<() => void>>
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
const render = async (vm: VM, action: PowerAction) => {
  await act(async () => root.render(<PowerDialog vm={vm} action={action} onClose={() => {}} onSpecChange={specChanged} />))
  await flush()
}
const dialog = () => document.querySelector<HTMLElement>('[role="dialog"]')!
/** A button of the dialog's foot (the segmented control above has a "Shut down" too). */
const button = (text: string) => [...dialog().querySelectorAll('.modal-foot button')].find((b) => b.textContent === text) as HTMLElement
const click = async (el: HTMLElement) => { await act(async () => { el.click() }); await flush() }
const step = (name: 'save' | 'run') => dialog().querySelector(`[data-step="${name}"]`)?.textContent ?? null

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  window.history.replaceState(null, '', '#/machines')
  for (const k of Object.keys(calls)) delete calls[k]
  specChanged = vi.fn<() => void>()
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
})
afterEach(() => { act(() => root.unmount()); box.remove(); vi.unstubAllGlobals() })

describe('PowerDialog', () => {
  it('saves the spec, then starts the run and opens it', async () => {
    const order: string[] = []
    calls.saveVm = vi.fn(async () => { order.push('save'); return {} })
    calls.startJob = vi.fn(async () => { order.push('run'); return { id: 'f00' } })
    await render(web01(), 'shutdown')
    await click(dialog().querySelector<HTMLInputElement>('input[type="checkbox"]')!)
    await click(button('Shut down'))
    expect(order).toEqual(['save', 'run'])
    expect(calls.saveVm).toHaveBeenCalledWith(expect.objectContaining({ name: 'web01', started: false }))
    expect(calls.startJob).toHaveBeenCalledWith('power', 'web01', { action: 'shutdown' })
    expect(window.location.hash).toBe('#/jobs/f00')
  })

  it('says that the spec is saved when the runner is busy, links the run in the way, and repeats only the run', async () => {
    calls.saveVm = vi.fn(async () => ({}))
    calls.startJob = vi.fn(async () => { throw busyRunner() })
    await render(web01(), 'shutdown')
    await click(dialog().querySelector<HTMLInputElement>('input[type="checkbox"]')!)
    await click(button('Shut down'))

    expect(step('save')).toContain('Spec saved: it now says started: false')
    expect(step('run')).toContain('Run not started: Another job is still running: deploy web02.')
    expect(dialog().querySelector('[data-step="run"] a')!.getAttribute('href')).toBe('#/jobs/abc123')
    expect(specChanged).toHaveBeenCalledTimes(1) // the list shows the new desired state
    expect(dialog().querySelector('input[type="checkbox"]')).toBeNull() // nothing left to save
    expect(window.location.hash).toBe('#/machines')

    calls.startJob = vi.fn(async () => ({ id: 'f01' }))
    await click(button('Shut down again'))
    expect(calls.saveVm).toHaveBeenCalledTimes(1)
    expect(calls.startJob).toHaveBeenCalledTimes(1)
    expect(window.location.hash).toBe('#/jobs/f01')
  })

  it('starts no power run when the spec could not be saved', async () => {
    calls.saveVm = vi.fn(async () => { throw new Error('vms/web01.yml: disk is full') })
    calls.startJob = vi.fn(async () => ({ id: 'f02' }))
    await render(web01(false), 'start')
    await click(dialog().querySelector<HTMLInputElement>('input[type="checkbox"]')!)
    await click(button('Start'))

    expect(step('save')).toContain('Spec not saved: vms/web01.yml: disk is full')
    expect(step('save')).toContain('No run was started')
    expect(calls.startJob).not.toHaveBeenCalled()
    expect(specChanged).not.toHaveBeenCalled()

    // trying again does both missing steps
    calls.saveVm = vi.fn(async () => ({}))
    await click(button('Start again'))
    expect(calls.saveVm).toHaveBeenCalledWith(expect.objectContaining({ started: true }))
    expect(calls.startJob).toHaveBeenCalledTimes(1)
    expect(window.location.hash).toBe('#/jobs/f02')
  })

  it('leaves the spec alone without the checkbox, and still links the run in the way', async () => {
    calls.saveVm = vi.fn(async () => ({}))
    calls.startJob = vi.fn(async () => { throw busyRunner() })
    await render(web01(), 'reboot')
    await click(button('Reboot'))
    expect(calls.saveVm).not.toHaveBeenCalled()
    expect(step('save')).toBeNull()
    expect(step('run')).toContain('Run not started')
    expect(dialog().querySelector('[data-step="run"] a')!.getAttribute('href')).toBe('#/jobs/abc123')
  })
})
