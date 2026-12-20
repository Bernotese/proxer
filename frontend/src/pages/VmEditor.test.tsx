import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { hasUnsavedChanges, setLeaveGuard } from '../router'
import { emptyVM, type PlanPreview, type Settings, type VM, type VMOut } from '../types'
import VmEditor from './VmEditor'

// Every call of the editor and of the components inside it. One that a test did not set never answers.
const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', () => ({
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))

const SETTINGS = {
  default_node: 'pve', default_storage: 'local-lvm', default_bridge: 'vmbr0', ssh_user: 'proxer', default_ssh_keys: [],
  default_image: 'debian-13', templates: {},
} as unknown as Settings
const web01 = (): VM => ({ ...emptyVM(), name: 'web01', image: 'debian-13', description: 'first' })
const out = (vm: VM) => ({ vm, secrets_set: [] }) as unknown as VMOut
const NO_CHANGE: PlanPreview = { exists: true, vmid: 100, changes: [], replace: [], unmanaged: false }

/** A call whose answer the test gives later. */
function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: Error) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

let root: Root
let box: HTMLElement
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
const render = async (name?: string) => { await act(async () => root.render(<VmEditor name={name} />)); await flush() }
const field = (label: string) => {
  const span = [...box.querySelectorAll('.field-label')].find((s) => s.textContent === label)
  return span!.closest('.field')!.querySelector('input')!
}
const button = (text: string) => [...box.querySelectorAll('button')].find((b) => b.textContent!.startsWith(text))!
/** Type into a field the way React sees it. */
const type = (input: HTMLInputElement, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value)
  input.dispatchEvent(new Event('input', { bubbles: true }))
})
const click = (b: HTMLElement) => act(async () => { b.click() })
const ctrlEnter = () => act(async () => { window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true })) })

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('scrollTo', () => {})
  window.history.replaceState(null, '', '#/vms/web01')
  for (const k of Object.keys(calls)) delete calls[k]
  Object.assign(calls, {
    settings: async () => SETTINGS, modules: async () => [], images: async () => ({ images: [] }),
    vm: async () => out(web01()), preview: async () => ({}), planPreview: async () => NO_CHANGE,
  })
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
})
afterEach(async () => {
  await act(async () => root.unmount())
  box.remove()
  setLeaveGuard(null)
  vi.unstubAllGlobals()
})

describe('saving an existing machine', () => {
  it('keeps what is typed while the save is on its way, and keeps it unsaved', async () => {
    const answer = deferred<VMOut>()
    const saveVm = vi.fn((_vm: VM) => answer.promise)
    calls.saveVm = saveVm as never
    await render('web01')
    await type(field('Description'), 'second')
    await click(button('Save & commit'))
    await flush()
    expect(saveVm).toHaveBeenCalledTimes(1)
    expect(saveVm.mock.calls[0][0].description).toBe('second')
    expect(field('Description').disabled).toBe(false)

    await type(field('Description'), 'third')
    await act(async () => answer.resolve(out({ ...web01(), description: 'second' })))
    await flush()
    expect(field('Description').value).toBe('third')
    expect(button('Save').textContent).toBe('Save & commit •')
    expect(hasUnsavedChanges()).toBe(true)

    // the next save sends the newer draft and, with nothing typed since, settles it
    calls.saveVm = vi.fn(async (vm: VM) => out(vm)) as never
    await click(button('Save & commit'))
    await flush()
    expect(calls.saveVm).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ description: 'third' }))
    expect(button('Save').textContent).toBe('Saved ✓')
    expect(hasUnsavedChanges()).toBe(false)
  })

  it('takes the answer as the draft when nothing was typed meanwhile', async () => {
    calls.saveVm = async () => out({ ...web01(), description: 'as the server stored it' })
    await render('web01')
    await type(field('Description'), 'second')
    expect(hasUnsavedChanges()).toBe(true)
    await click(button('Save & commit'))
    await flush()
    expect(field('Description').value).toBe('as the server stored it')
    expect(button('Save').textContent).toBe('Saved ✓')
    expect(hasUnsavedChanges()).toBe(false)
  })

  it('keeps the input and the unsaved mark when the save fails', async () => {
    const answer = deferred<VMOut>()
    calls.saveVm = () => answer.promise
    await render('web01')
    await type(field('Description'), 'second')
    await click(button('Save & commit'))
    await flush()
    await type(field('Description'), 'third')
    await act(async () => answer.reject(new Error('422: no such bridge')))
    await flush()
    expect(field('Description').value).toBe('third')
    expect(box.textContent).toContain('422: no such bridge')
    expect(button('Save').textContent).toBe('Save & commit •')
    expect(hasUnsavedChanges()).toBe(true)
  })

  it('saves once when Ctrl+Enter is pressed again before the answer', async () => {
    const answer = deferred<VMOut>()
    const saveVm = vi.fn(() => answer.promise)
    calls.saveVm = saveVm
    await render('web01')
    await type(field('Description'), 'second')
    await ctrlEnter()
    await ctrlEnter()
    await flush()
    await ctrlEnter()
    await flush()
    expect(saveVm).toHaveBeenCalledTimes(1)
  })
})

describe('creating a machine', () => {
  it('locks the fields until the machine is created, then leaves the page', async () => {
    const answer = deferred<VMOut>()
    const createVm = vi.fn((_vm: VM) => answer.promise)
    calls.createVm = createVm as never
    window.history.replaceState(null, '', '#/vms/new')
    await render()
    await type(field('Name'), 'web02')
    for (let i = 0; i < 3; i++) await ctrlEnter()  // basics → network → modules → review
    await ctrlEnter()
    await flush()
    expect(createVm).toHaveBeenCalledTimes(1)
    expect(createVm.mock.calls[0][0].name).toBe('web02')

    await click([...box.querySelectorAll<HTMLElement>('button.step')].find((b) => b.textContent!.endsWith('Basics'))!)
    expect(box.querySelector<HTMLFieldSetElement>('fieldset.form-area')!.disabled).toBe(true)
    await ctrlEnter()
    expect(createVm).toHaveBeenCalledTimes(1)

    await act(async () => answer.resolve(out({ ...emptyVM(), name: 'web02' })))
    await flush()
    expect(window.location.hash).toBe('#/vms/web02')
    expect(hasUnsavedChanges()).toBe(false)
  })
})
