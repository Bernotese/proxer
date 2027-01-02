import { act } from 'react'
import { workspaceModule } from './hubFixtures'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { hasUnsavedChanges, setLeaveGuard } from '../router'
import { setOpenChanges } from '../openChanges'
import { setLastSave } from '../saveState'
import { emptyVM, type OpenMachine, type PlanPreview, type Settings, type VM, type VMOut } from '../types'
import VmEditor from './VmEditor'

// Every call of the editor and of the components inside it. One that a test did not set never answers.
const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', () => {
  class ApiError extends Error {
    status: number
    constructor(message: string, status: number) { super(message); this.status = status }
  }
  return {
    api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
    ApiError,
  }
})
const { ApiError } = await import('../api')

const SETTINGS = {
  default_node: 'pve', default_storage: 'local-lvm', default_bridge: 'vmbr0', default_ssh_keys: [],
  default_image: 'debian-13', templates: {}, replace_backup: 'warn',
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
/** The page of a machine opens on its overview: most tests are about the settings behind it. */
const render = async (name?: string, at = 'Basics') => { await act(async () => root.render(<VmEditor name={name} />)); await flush(); if (name && at) { const t = tab(at); if (t) await click(t) } }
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
/** Lets the debounced questions (preview 300 ms, plan 400 ms) go out. */
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 450)) })
const REPLACE = { vm: 'web01', kind: 'replace', field: 'node', spec_field: 'node', current: 'pve', desired: 'pve2', note: '', destructive: true, vmid: 100 }
const tab = (label: string) => [...box.querySelectorAll<HTMLElement>('[role="tab"]')].find((b) => b.textContent!.startsWith(label))!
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
  setLastSave(null)
  setOpenChanges(null)
  vi.unstubAllGlobals()
})

describe('saving an existing machine', () => {
  it('gives a machine a backup rule of its own, and takes it away again', async () => {
    const saveVm = vi.fn(async (vm: VM) => out(vm))
    calls.saveVm = saveVm as never
    await render('web01')
    const rule = [...box.querySelectorAll('.field-label')].find((s) => s.textContent === 'Backup before this VM is replaced')!.closest('.field')!.querySelector('select')!
    // without a rule of its own the machine follows the setting, which the first choice names
    expect(rule.value).toBe('')
    expect(rule.options[0].textContent).toBe('As in Settings (show the last backup and warn)')
    const choose = (value: string) => act(async () => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(rule, value)
      rule.dispatchEvent(new Event('change', { bubbles: true }))
    })
    await choose('block')
    await click(button('Save & commit'))
    await flush()
    expect(saveVm.mock.calls[0][0].replace_backup).toBe('block')
    await choose('')
    await click(button('Save & commit'))
    await flush()
    expect(saveVm.mock.calls[1][0].replace_backup).toBeNull()
  })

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

  it('offers the commit with a link to the history only once the save is committed', async () => {
    // the API layer takes the result from the answer's X-Proxer-Commit header (see api.test.ts)
    calls.saveVm = async () => { setLastSave({ commit: 'abc1234', pending: false }); return out(web01()) }
    await render('web01')
    expect(box.querySelector('a[href^="#/history"]')).toBeNull()
    await type(field('Description'), 'second')
    await click(button('Save & commit'))
    await flush()
    expect(button('Save').textContent).toBe('Saved ✓')
    expect(box.querySelector('a[href^="#/history"]')!.textContent).toBe('abc1234')
    await type(field('Description'), 'third')  // edited again: the commit is not the one of this draft
    expect(box.querySelector('a[href^="#/history"]')).toBeNull()
  })

  it('says "Saved locally" and names no commit while git could not commit the save', async () => {
    calls.saveVm = async () => { setLastSave({ commit: null, pending: true }); return out(web01()) }
    await render('web01')
    await type(field('Description'), 'second')
    await click(button('Save & commit'))
    await flush()
    expect(button('Save').textContent).toBe('Saved locally')
    expect(box.querySelector('a[href^="#/history"]')).toBeNull()
    expect(hasUnsavedChanges()).toBe(false)  // it is saved: leaving the page loses nothing
    // the same save again (PUT, never a second create) once git works: now there is a commit
    calls.saveVm = async () => { setLastSave({ commit: 'abc1234', pending: false }); return out(web01()) }
    await click(button('Saved locally'))
    await flush()
    expect(button('Save').textContent).toBe('Saved ✓')
    expect(box.querySelector('a[href^="#/history"]')!.textContent).toBe('abc1234')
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
    // Ctrl+Enter on the last step is the main button: save, then the rollout of this machine
    expect(window.location.hash).toBe('#/rollout/web02')
    expect(hasUnsavedChanges()).toBe(false)
  })

  it('offers the rollout as the main button of the last step, and saving alone beside it', async () => {
    await render()
    await type(field('Name'), 'web02')
    for (let i = 0; i < 3; i++) await ctrlEnter()
    expect(button('Save & review rollout').className).toBe('primary')
    expect(button('Save only').className).toBe('')
  })
})

describe('the plan of the machine as edited', () => {
  it('says what the API refused about the draft, and does not blame Proxmox for it', async () => {
    await render('web01')
    await settle()
    calls.planPreview = async () => { throw new ApiError('nics.0.ip: an address needs its prefix, like 10.0.0.5/24', 422) }
    await type(field('Node'), 'pve2')
    await settle()
    expect(box.textContent).toContain('nics.0.ip: an address needs its prefix')
    expect(box.textContent).not.toContain('could not be read from Proxmox')
  })

  it('keeps the disk of an existing machine when a size with a smaller one is picked', async () => {
    const big = { ...web01(), cores: 8, memory_mb: 16384, disk: { ...web01().disk, size_gb: 128 } }
    calls.vm = async () => out(big)
    calls.vmStatus = async () => ({ configured: true, ok: true, error: null, checked: 1, vms: { web01: {
      found: true, vmid: 100, node: 'pve', status: 'running', uptime: 60, cpu: 0, cpus: 8, mem: 1, maxmem: 2, maxdisk: 0, netin: 0, netout: 0, lock: null, ipv4: [] } } })
    const saveVm = vi.fn(async (vm: VM) => out(vm))
    calls.saveVm = saveVm as never
    calls.planPreview = async () => NO_CHANGE
    await render('web01')
    await settle()
    const small = [...box.querySelectorAll<HTMLElement>('.size-card')].find((b) => b.textContent!.startsWith('Small'))!
    expect(small.textContent).toContain('keeps its 128 GB disk')
    await click(small)
    await settle()
    await click(button('Save & commit'))
    await settle()
    expect(saveVm.mock.calls[0][0]).toMatchObject({ cores: 2, memory_mb: 2048, disk: { size_gb: 128 } })
  })

  it('shows only the answer to the latest question, whatever order the answers come in', async () => {
    await render('web01')
    await settle()
    const asked: { vm: VM; answer: ReturnType<typeof deferred<PlanPreview>> }[] = []
    calls.planPreview = ((vm: VM) => { const answer = deferred<PlanPreview>(); asked.push({ vm, answer }); return answer.promise }) as never

    await type(field('Node'), 'pve2')
    await settle()
    await type(field('Node'), '')
    await settle()
    expect(asked.map((a) => a.vm.node)).toEqual(['pve2', null])

    // the answer for the node that is back to the default comes first, the older one (a replace) after it
    await act(async () => asked[1].answer.resolve(NO_CHANGE))
    await act(async () => asked[0].answer.resolve({ ...NO_CHANGE, replace: [REPLACE], changes: [REPLACE] }))
    await flush()
    expect(box.textContent).not.toContain('means the VM is replaced')

    // and the other way round: the latest answer is the replace, a late "no change" does not take the warning away
    await type(field('Node'), 'pve2')
    await settle()
    await type(field('Node'), 'pve3')
    await settle()
    await act(async () => asked[3].answer.resolve({ ...NO_CHANGE, replace: [REPLACE], changes: [REPLACE] }))
    await act(async () => asked[2].answer.resolve(NO_CHANGE))
    await flush()
    expect(box.textContent).toContain('Saving this change means the VM is replaced')
  })

  it('says the effect is unknown when Proxmox cannot be asked, and asks again on request', async () => {
    const planPreview = vi.fn(async (): Promise<PlanPreview> => { throw new Error('502: Proxmox is not reachable') })
    calls.planPreview = planPreview
    await render('web01')
    await settle()
    expect(box.textContent).toContain('Effect unknown')
    await type(field('Description'), 'second')  // the plan is there for an edit, a saved machine has one line
    await click(tab('Preview'))
    await settle()
    expect(box.textContent).toContain('The plan could not be read from Proxmox')
    expect(box.textContent).not.toContain('Proxmox already matches this spec.')

    planPreview.mockImplementation(async () => NO_CHANGE)
    await click(button('Check again'))
    await settle()
    expect(box.textContent).not.toContain('Effect unknown')
    expect(box.textContent).toContain('Proxmox already matches this spec.')
  })

  it('saves without the check only when the user chooses to', async () => {
    calls.planPreview = async () => { throw new Error('502') }
    const saveVm = vi.fn(async (vm: VM) => out(vm))
    calls.saveVm = saveVm as never
    const confirm = vi.fn(() => false)
    vi.stubGlobal('confirm', confirm)
    await render('web01')
    await type(field('Description'), 'second')

    await click(button('Save & commit'))
    await flush()
    expect(confirm).toHaveBeenCalledTimes(1)
    expect(confirm.mock.calls[0]).toEqual([expect.stringContaining('may replace')])
    expect(confirm.mock.calls[0]).toEqual([expect.stringContaining('all data on its disks is lost')])
    expect(saveVm).not.toHaveBeenCalled()
    expect(field('Description').value).toBe('second')
    expect(box.textContent).toContain('Effect unknown')

    confirm.mockReturnValue(true)
    await click(button('Save & commit'))
    await flush()
    expect(saveVm).toHaveBeenCalledTimes(1)
  })

  it('asks again for a data disk, and for every edit once the review step shows the plan', async () => {
    const planPreview = vi.fn(async (_vm: VM) => NO_CHANGE)
    calls.planPreview = planPreview as never
    await render('web01')
    await settle()
    expect(planPreview).toHaveBeenCalledTimes(1)

    await type(field('Description'), 'cannot change Proxmox')
    await settle()
    expect(planPreview).toHaveBeenCalledTimes(1)

    await click(button('Add data disk'))
    await settle()
    expect(planPreview).toHaveBeenCalledTimes(2)
    expect(planPreview.mock.calls[1][0].disks).toHaveLength(1)

    await click(button('Large'))  // more cores and memory: does it still fit?
    await settle()
    expect(planPreview).toHaveBeenCalledTimes(3)
    expect(planPreview.mock.calls[2][0].cores).toBeGreaterThan(2)
    await click(tab('Preview'))
    await settle()
    expect(planPreview).toHaveBeenCalledTimes(4)
  })

  it('says beside the form what does not fit, for a new machine as soon as it has a name', async () => {
    const text = 'it gets 512 GB of memory, the node pve has 32 GB'
    const planPreview = vi.fn(async (): Promise<PlanPreview> => ({ ...NO_CHANGE, exists: false, warnings: [{ vm: 'new01', kind: 'memory', unknown: false, text }] }))
    calls.planPreview = planPreview
    await render()
    await settle()
    expect(planPreview).not.toHaveBeenCalled()
    await type(field('Name'), 'new01')
    await settle()
    const side = box.querySelector('.wizard-side')!
    expect(side.textContent).toContain(`Memory: ${text}`)
    expect(button('Next').disabled).toBe(false)  // a warning, not a refusal

    // no answer is not "it fits", and no alarm about a replace either: nothing exists yet
    planPreview.mockImplementation(async () => { throw new Error('502') })
    await click(button('Large'))
    await settle()
    expect(side.textContent).not.toContain(text)
    expect(side.textContent).toContain('whether the machine fits is unknown')
    expect(box.textContent).not.toContain('Effect unknown')
  })
})

describe('the blueprint', () => {
  it('shows the files of the latest draft when an older answer comes late', async () => {
    const asked: { vm: VM; answer: ReturnType<typeof deferred<Record<string, string>>> }[] = []
    calls.preview = ((vm: VM) => { const answer = deferred<Record<string, string>>(); asked.push({ vm, answer }); return answer.promise }) as never
    await render('web01')
    await click(button('Show blueprint'))
    await settle()
    await type(field('Description'), 'second')
    await settle()
    expect(asked.map((a) => a.vm.description)).toEqual(['first', 'second'])
    await act(async () => asked[1].answer.resolve({ 'vms/web01.yaml': 'description: second' }))
    await act(async () => asked[0].answer.resolve({ 'vms/web01.yaml': 'description: first' }))
    await flush()
    expect(box.querySelector('pre')!.textContent).toContain('description: second')
  })
})

describe('first load', () => {
  const skeleton = () => box.querySelector('.editor-skeleton')

  it('shows the title and still placeholders until both the machine and the settings are here', async () => {
    const machine = deferred<VMOut>()
    const settings = deferred<Settings>()
    calls.vm = () => machine.promise
    calls.settings = () => settings.promise
    await render('web01')
    expect(box.querySelector('h1')!.textContent).toBe('web01')
    expect(box.querySelector('[role=status]')!.textContent).toBe('Loading…')
    expect(skeleton()!.getAttribute('aria-hidden')).toBe('true')
    expect(skeleton()!.querySelectorAll('button, input, [role=tab]')).toHaveLength(0)
    await act(async () => machine.resolve(out(web01())))
    expect(skeleton()).not.toBeNull()
    await act(async () => settings.resolve(SETTINGS))
    expect(skeleton()).toBeNull()
    expect(box.textContent).not.toContain('Loading…')
    await click(tab('Basics'))
    expect(field('Description').value).toBe('first')
  })

  it.each(['vm', 'settings'])('shows the error instead of placeholders when "%s" cannot be read', async (call) => {
    calls[call] = async () => { throw new Error('gateway timeout') }
    await render('web01')
    expect(box.querySelector('[role=alert]')!.textContent).toContain('gateway timeout')
    expect(skeleton()).toBeNull()
    expect(box.textContent).not.toContain('Loading…')
    expect(box.querySelector('a[href="#/machines"]')).not.toBeNull()
  })

  it('keeps loading when only the module list fails, and says so', async () => {
    const machine = deferred<VMOut>()
    calls.vm = () => machine.promise
    calls.modules = async () => { throw new Error('no modules') }
    await render('web01')
    expect(box.querySelector('[role=alert]')!.textContent).toContain('no modules')
    expect(skeleton()).not.toBeNull()
    await act(async () => machine.resolve(out(web01())))
    expect(skeleton()).toBeNull()
    await click(tab('Basics'))
    expect(field('Description').value).toBe('first')
  })

  it('never covers the form again: not while saving, not while Proxmox is asked, not when that fails', async () => {
    calls.saveVm = () => new Promise(() => {})
    await render('web01')
    const input = field('Description')
    await type(input, 'second')
    calls.planPreview = () => new Promise(() => {})
    await settle()
    expect(skeleton()).toBeNull()
    calls.planPreview = async () => { throw new Error('offline') }
    vi.stubGlobal('confirm', () => true)
    await click(button('Save & commit'))
    await flush()
    expect(button('Saving…')).toBeDefined()
    expect(skeleton()).toBeNull()
    expect(field('Description')).toBe(input)  // the same element: focus and cursor stay
  })
})

describe('tabs of an existing machine', () => {
  it('opens on what runs there and when, and leads to where it is changed', async () => {
    calls.vm = async () => ({ ...out({ ...web01(), users: [{ name: 'alice', ssh_keys: ['ssh-ed25519 AAAA'], sudo: true }] }),
      modules_effective: [{ id: 'apt', source: 'baseline' }, { id: 'nginx', source: 'vm' }, { id: 'compose@pics', source: 'app:pics' }] })
    calls.whatRuns = async () => ({ elsewhere: { dns: [], proxy: [], nas: [] }, unread: [], machines: [{ name: 'web01', kind: 'vm', address: null, started: true, tags: [], dns: [], proxy: [], nas: [],
      apps: [{ id: 'pics', name: 'Pictures', set: 'pics', part: 'app' }], modules: [{ id: 'nginx', name: 'Nginx', by: { kind: 'machine', id: '', name: '' } }],
      jobs: [{ id: 'save', name: 'Save', actions: ['vm-backup'], enabled: true, schedules: ['0 3 * * *'] }] }] })
    calls.schedules = async () => [{ id: 's', job_def: 'save', enabled: true, next: Date.now() / 1000 + 7200, action: 'pipeline', name: 'Save' }]
    calls.jobs = async () => [{ id: 'r1', action: 'deploy', target: null, machines: ['web01'], status: 'succeeded', created: 1 }, { id: 'r2', action: 'deploy', target: 'other', machines: ['other'], status: 'failed', created: 2 }]
    await render('web01', '')
    expect(tab('Overview').getAttribute('aria-selected')).toBe('true')
    expect(button('Save & commit')).toBeUndefined()
    const order = [...box.querySelectorAll('.mo-order li')].map((l) => l.textContent)
    expect(order).toEqual(['1aptfrom the baselineChange', '2Nginxof this machineChange', '3compose: picsfrom the app PicturesChange'])
    expect(box.textContent).toContain('Only when you start one')
    expect([...box.querySelectorAll('li')].find((l) => l.textContent!.startsWith('Save'))!.textContent).toContain('in 2 h')
    expect(box.querySelector('a[href="#/jobs/r1"]')).not.toBeNull()
    expect(box.querySelector('a[href="#/jobs/r2"]')).toBeNull()
    expect(box.textContent).toContain('1 SSH key · sudo · from this machine')
    await click(box.querySelector<HTMLElement>('[aria-label="Change Nginx"]')!)
    expect(tab('Modules').getAttribute('aria-selected')).toBe('true')
  })

  it('switches the tab and its content at once and slides only the pill', async () => {
    // happy-dom has no layout: every tab is 100 px wide and stands beside the one before
    const index = (el: HTMLElement) => [...el.parentElement!.children].indexOf(el)
    const left = vi.spyOn(HTMLElement.prototype, 'offsetLeft', 'get').mockImplementation(function (this: HTMLElement) { return index(this) * 100 })
    const width = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(100)
    const top = vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockReturnValue(4)
    try {
      await render('web01', '')
      expect(box.querySelector('.gliding')).toBeNull()  // nothing moves on the first load
      const modules = tab('Modules')
      modules.focus()
      await click(modules)
      expect(modules.getAttribute('aria-selected')).toBe('true')
      expect(tab('Basics').getAttribute('aria-selected')).toBe('false')
      expect(box.textContent).toContain('Check the modules on the guest during drift checks')
      expect(document.activeElement).toBe(modules)
      expect(box.querySelectorAll('.gliding')).toHaveLength(1)
      expect(modules.classList.contains('gliding')).toBe(true)
      expect(modules.style.getPropertyValue('--glide-x')).toBe('-300px')

      // tabs on two lines: the pill is simply there
      top.mockImplementation(function (this: HTMLElement) { return index(this) > 1 ? 46 : 4 })
      await click(tab('Basics'))
      expect(tab('Basics').getAttribute('aria-selected')).toBe('true')
      expect(box.querySelector('.gliding')).toBeNull()
    } finally { left.mockRestore(); width.mockRestore(); top.mockRestore() }
  })
})

describe('the preview', () => {
  const CORES = { vm: 'web01', kind: 'update', field: 'cores', spec_field: 'cores', current: 2, desired: 4, note: '', destructive: false, vmid: 100 }
  const web: OpenMachine = { name: 'web01', kind: 'changed', type: 'vm', changes: [{ area: 'proxmox', field: 'cores', from: 2, to: 4 }] }
  const db: OpenMachine = { name: 'db01', kind: 'new', type: 'vm', changes: [] }
  const show = async (machines: OpenMachine[], plan: Partial<PlanPreview> = {}) => {
    calls.planPreview = async () => ({ ...NO_CHANGE, ...plan })
    setOpenChanges({ count: machines.length, machines })
    await render('web01')
    await click(tab('Preview'))
    await settle()
  }
  const line = () => box.querySelector('.saved-state [role=status]')?.textContent

  it('shows the plan of an edit, and one line instead once it is saved', async () => {
    calls.saveVm = async (vm) => out(vm as VM)
    await show([], { changes: [CORES] as PlanPreview['changes'] })
    await click(tab('Basics'))
    await type(field('Description'), 'second')
    await click(tab('Preview'))
    await settle()
    expect(line()).toBeUndefined()
    expect(box.textContent).toContain('What happens on Proxmox')
    expect(box.querySelector('.form table')!.textContent).toContain('cores')
    await act(async () => setOpenChanges({ count: 2, machines: [web, db] }))
    await click(button('Save & commit'))
    await settle()
    expect(box.querySelector('.form table')).toBeNull()
    expect(line()).toBe('Saved, not rolled out yet: CPU cores 2 → 4.')
    await click(button('Open the rollout'))
    expect(window.location.hash).toBe('#/rollout/web01')
  })

  it('leaves it to the bar when only this machine has open changes', async () => {
    await show([web], { changes: [CORES] as PlanPreview['changes'] })
    expect(line()).toBe('Saved, not rolled out yet. The bar at the top says what is open.')
    expect(button('Open the rollout')).toBeUndefined()
  })

  it('says that nothing is left, also when another machine has open changes', async () => {
    await show([db])
    expect(line()).toBe('Nothing is left to roll out.')
    expect(button('Open the rollout')).toBeDefined()
  })

  it('does not call it done when Proxmox differs, has an error or did not answer', async () => {
    await show([], { changes: [CORES] as PlanPreview['changes'] })
    expect(line()).toContain('Proxmox differs from it now')
    await act(async () => root.unmount()); root = createRoot(box)
    await show([web], { changes: [{ ...CORES, kind: 'error', note: 'the disk would shrink' }] as PlanPreview['changes'] })
    expect(line()).toBe('The plan has an error: the disk would shrink')
    expect(button('Open the rollout')).toBeDefined()
    await act(async () => root.unmount()); root = createRoot(box)
    calls.planPreview = async () => { throw new Error('502') }
    setOpenChanges({ count: 0, machines: [] })
    await render('web01'); await click(tab('Preview')); await settle()
    expect(line()).toBe('Whether something is left to roll out is not known.')
  })

  it('offers no rollout for a machine that was not handed over', async () => {
    await show([], { unmanaged: true })
    expect(line()).toContain('Proxer only reads this machine')
    expect(button('Open the rollout')).toBeUndefined()
  })

  it('keeps the warning of a replace that is saved', async () => {
    await show([web], { replace: [REPLACE] as PlanPreview['replace'] })
    expect(box.textContent).toContain('This machine is waiting to be replaced')
  })

  it('of a new machine is the plan, with the way to the rollout beside the save', async () => {
    calls.planPreview = async () => ({ ...NO_CHANGE, exists: false, changes: [{ ...CORES, vm: 'new01', kind: 'create', field: null }] as PlanPreview['changes'] })
    await render()
    await type(field('Name'), 'new01')
    for (let i = 0; i < 3; i++) await ctrlEnter()
    await settle()
    expect(line()).toBeUndefined()
    expect(box.querySelector('.form table')!.textContent).toContain('new01')
    expect(button('Save & review rollout')).toBeDefined()
  })
})

describe('coming from a module ("Add to a machine…")', () => {
  const open = async (addModule: string) => {
    calls.modules = async () => [workspaceModule('nginx', 'Nginx', { state: 'hub', version: '1.0.0', source: null, update: null })]
    await act(async () => root.render(<VmEditor name="web01" addModule={addModule} />)); await flush()
  }
  it('ticks the module in the draft, shows the modules and saves nothing by itself', async () => {
    const saveVm = vi.fn(async (vm: VM) => out(vm))
    calls.saveVm = saveVm as never
    calls.planPreview = async () => NO_CHANGE
    await open('nginx')
    expect(tab('Modules').getAttribute('aria-selected')).toBe('true')
    expect(box.textContent).toContain('Nginx is ticked below')
    expect(hasUnsavedChanges()).toBe(true)
    expect(saveVm).not.toHaveBeenCalled()
    await click(button('Save & commit'))
    await settle()
    expect(saveVm.mock.calls[0][0].modules).toEqual([{ id: 'nginx', inputs: {} }])
  })

  it('changes nothing when the machine has the module, or is an appliance', async () => {
    calls.vm = async () => out({ ...web01(), modules: [{ id: 'nginx', inputs: { port: 8080 } }] })
    await open('nginx')
    expect(box.textContent).toContain('Nginx is on this machine already.')
    expect(hasUnsavedChanges()).toBe(false)
    await act(async () => root.unmount())
    root = createRoot(box)
    calls.vm = async () => out({ ...web01(), appliance: true })
    await open('nginx')
    expect(box.textContent).toContain('is an appliance')
    expect(hasUnsavedChanges()).toBe(false)
  })

  it('ticks nothing for a module the machine has from the baseline or an app, or for a helper of an app', async () => {
    calls.vm = async () => ({ ...out(web01()), modules_effective: [{ id: 'nginx@shop', source: 'app:shop' as const }] })
    await open('nginx')
    expect(box.textContent).toContain('Nginx runs on this machine already, from an app')
    expect(hasUnsavedChanges()).toBe(false)
    await act(async () => root.unmount())
    root = createRoot(box)
    calls.vm = async () => out(web01())
    calls.modules = async () => [{ ...workspaceModule('nginx', 'Nginx', { state: 'hub', version: '1.0.0', source: null, update: null }), helper_for: ['postgres'] }]
    await act(async () => root.render(<VmEditor name="web01" addModule="nginx" />)); await flush()
    expect(box.textContent).toContain('Nginx is added by Proxer with an app that needs it')
    expect(hasUnsavedChanges()).toBe(false)
  })

  it('says so when the workspace has no module at all', async () => {
    calls.modules = async () => []
    await act(async () => root.render(<VmEditor name="web01" addModule="nginx" />)); await flush()
    expect(box.textContent).toContain('There is no module “nginx” in the workspace')
  })

  it('drops the note with the tick and with the save, and ticks a second module asked for on the open page', async () => {
    calls.saveVm = (async (vm: VM) => out(vm)) as never
    calls.planPreview = async () => NO_CHANGE
    calls.modules = async () => [workspaceModule('nginx', 'Nginx', { state: 'hub', version: '1.0.0', source: null, update: null }),
      workspaceModule('docker', 'Docker', { state: 'hub', version: '1.0.0', source: null, update: null })]
    await act(async () => root.render(<VmEditor name="web01" addModule="nginx" />)); await flush()
    expect(box.textContent).toContain('Nginx is ticked below')
    expect(window.location.hash).toBe('#/vms/web01')
    await act(async () => root.render(<VmEditor name="web01" addModule="docker" />)); await flush()
    expect(box.textContent).toContain('Docker is ticked below')
    await click(button('Save & commit'))
    await settle()
    expect(box.textContent).not.toContain('is ticked below')
  })

  it('ticks nothing for a module the workspace does not have', async () => {
    await open('gone')
    expect(box.textContent).toContain('There is no module “gone” in the workspace')
    expect(hasUnsavedChanges()).toBe(false)
  })
})

describe('a container', () => {
  const TEMPLATES = {
    ok: true, default: 'debian-13-standard',
    templates: [{ id: 'debian-13-standard', os: 'debian', os_version: '13', version: '13.6-1', file: 'debian-13-standard_13.6-1_amd64.tar.zst', downloaded: true }],
  }
  const ct01 = (): VM => ({
    ...emptyVM(), name: 'ct01', type: 'container', image: 'debian-13-standard', disk: { size_gb: 8 },
    container: { swap_mb: 512, nesting: true, volumes: [{ mount: '/srv', size_gb: 10, storage: null, backup: true }] },
  })

  it('is chosen for a new machine and gets its own template, size and options', async () => {
    calls.containerTemplates = async () => TEMPLATES
    const createVm = vi.fn(async (vm: VM) => out(vm))
    calls.createVm = createVm as never
    await render()
    await click(button('Container (LXC)'))
    await flush()
    await type(field('Name'), 'ct01')
    expect(box.textContent).toContain('debian-13-standard (13.6-1, downloaded)')
    expect(box.textContent).not.toContain('Data disks')
    await click(button('Add volume'))
    expect(box.textContent).toContain('Volume 1: needs a mount point')
    await type(box.querySelector<HTMLInputElement>('[aria-label="Mount point of volume 1"]')!, '/srv')
    expect(box.textContent).not.toContain('needs a mount point')
    await click([...box.querySelectorAll<HTMLElement>('.step')].at(-1)!)
    await click(button('Save only'))
    await flush()
    expect(createVm.mock.calls[0][0]).toMatchObject({
      name: 'ct01', type: 'container', image: 'debian-13-standard', cores: 1, memory_mb: 512, disk: { size_gb: 8 }, disks: [],
      container: { swap_mb: 512, nesting: true, volumes: [{ mount: '/srv', size_gb: 8 }] },
    })
  })

  it('goes back to a VM without anything of the container left', async () => {
    calls.containerTemplates = async () => TEMPLATES
    const preview = vi.fn(async (_vm: VM) => ({}))
    calls.preview = preview as never
    await render()
    await click(button('Container (LXC)'))
    await click(button('Virtual machine'))
    await settle()
    expect(preview.mock.lastCall![0]).toMatchObject({ type: 'vm', container: null, image: 'debian-13', disk: { size_gb: 32 } })
  })

  it('has a fixed type once it exists and names it in the texts', async () => {
    calls.containerTemplates = async () => TEMPLATES
    calls.vm = async () => out(ct01())
    calls.planPreview = async () => ({ ...NO_CHANGE, vmid: 101, replace: [{ ...REPLACE, vm: 'ct01' }] })
    await render('ct01')
    await settle()
    expect(button('Virtual machine')).toBeUndefined()
    expect(box.textContent).toContain('destroys container 101 and builds it again from the template')
    expect(box.querySelector<HTMLInputElement>('[aria-label="Size of volume 1 in GB"]')!.value).toBe('10')
  })
})

describe('an appliance (Home Assistant OS)', () => {
  const IMAGES = [
    { id: 'debian-13', name: 'Debian 13', versions: [{ vmid: 9000, name: 'debian-13', node: 'pve' }] },
    { id: 'haos', name: 'Home Assistant OS', appliance: true, web: 'http://{address}:8123', versions: [], vm_defaults: { cores: 2, memory_mb: 4096, disk_gb: 32, modules: [] } },
  ]
  const pick = async (label: string, value: string) => {
    const select = [...box.querySelectorAll('.field-label')].find((s) => s.textContent === label)!.closest('.field')!.querySelector('select')!
    await act(async () => { select.value = value; select.dispatchEvent(new Event('change', { bubbles: true })) })
  }

  it('has no modules, no login and no fixed address, and is saved without them', async () => {
    calls.settings = async () => ({ ...SETTINGS, default_layout: { root_gb: 20, disks: [{ size_gb: 10, partitions: [] }] } })
    calls.images = async () => ({ images: IMAGES })
    const createVm = vi.fn(async (vm: VM) => out(vm))
    calls.createVm = createVm as never
    await render()
    expect(box.textContent).toContain('Data disks')
    await pick('Image', 'haos')
    await type(field('Name'), 'home')
    expect(box.textContent).not.toContain('Further disks next to the boot disk')
    expect([...box.querySelectorAll('.step')].map((s) => s.textContent)).toEqual(['1Basics', '2Network & access', '3Preview'])
    await click(button('Next: Network'))
    expect(box.textContent).not.toContain('SSH public keys')
    expect(button('Static IP')).toBeUndefined()
    await click(button('Next: Preview'))
    await click(button('Save only'))
    expect(createVm.mock.calls[0][0]).toMatchObject({ image: 'haos', memory_mb: 4096, disk: { size_gb: 32 }, disks: [], modules: [] })
  })

  it('gives the default data disks back when another image is picked', async () => {
    calls.settings = async () => ({ ...SETTINGS, default_layout: { root_gb: 20, disks: [{ size_gb: 10, partitions: [] }] } })
    calls.images = async () => ({ images: IMAGES })
    const preview = vi.fn(async (_vm: VM) => ({}))
    calls.preview = preview as never
    await render()
    await pick('Image', 'haos')
    await pick('Image', 'debian-13')
    await settle()
    expect(preview.mock.lastCall![0].disks).toHaveLength(1)
    expect(box.querySelectorAll('.step')).toHaveLength(4)
  })

  it('gives an existing machine its modules, disks and address back when the choice is undone', async () => {
    calls.settings = async () => ({ ...SETTINGS, templates: { golden: { label: 'Golden', vmid: 900 } } })
    calls.images = async () => ({ images: IMAGES })
    const mine = { ...web01(), image: 'debian-13', modules: [{ id: 'docker', inputs: {} }], disks: [{ size_gb: 10, partitions: [] }], networks: [{ mode: 'static' as const, address: '10.0.0.5/24', gateway: '10.0.0.1' }] }
    calls.vm = async () => out(mine as never)
    const preview = vi.fn(async (_vm: VM) => ({}))
    calls.preview = preview as never
    await render('web01')
    await pick('Image', 'haos')
    await settle()
    expect(preview.mock.lastCall![0]).toMatchObject({ disks: [], modules: [], networks: [{ mode: 'dhcp', address: null }] })
    await pick('Image', 'debian-13')
    await settle()
    expect(preview.mock.lastCall![0]).toMatchObject({ disks: mine.disks, modules: mine.modules, networks: mine.networks })
  })

  it('is none any more with a template from Settings', async () => {
    calls.settings = async () => ({ ...SETTINGS, templates: { golden: { label: 'Golden', vmid: 900 } } })
    calls.images = async () => ({ images: IMAGES })
    calls.vm = async () => out({ ...web01(), image: 'haos', appliance: true })
    await render('web01')
    expect(box.textContent).toContain('An appliance:')
    await pick('Image', 'golden')
    expect(box.textContent).not.toContain('An appliance:')
  })

  it('leaves the modules step when the images arrive later than the click', async () => {
    let arrive = (_: unknown) => {}
    calls.settings = async () => ({ ...SETTINGS, default_image: 'haos' })
    calls.images = () => new Promise((r) => { arrive = r })
    await render()
    await type(field('Name'), 'home')
    await click(button('Next: Network'))
    await click(button('Next: Modules'))
    await act(async () => { arrive({ images: IMAGES }) })
    expect(box.textContent).toContain('Step 2 of 3')
  })

  it('links to its web interface at the address Proxer knows it by', async () => {
    calls.images = async () => ({ images: IMAGES })
    calls.vm = async () => ({ ...out({ ...web01(), image: 'haos', appliance: true }), address: '192.168.1.40' })
    calls.vmStatus = async () => ({ configured: true, ok: true, error: null, checked: 1, vms: { web01: {
      found: true, vmid: 100, node: 'pve', status: 'running', uptime: 60, cpu: 0, cpus: 2, mem: 1, maxmem: 2, maxdisk: 0, netin: 0, netout: 0, lock: null,
      ipv4: ['172.30.32.1', '192.168.1.40'] } } })
    await render('web01')
    expect(box.querySelector('.live-facts a')?.getAttribute('href')).toBe('http://192.168.1.40:8123')
  })
})

describe('a copy', () => {
  it('of an imported container starts with a container template', async () => {
    calls.settings = async () => ({ ...SETTINGS, default_image: 'debian-13' })
    calls.copyVm = async () => ({ vm: { ...web01(), name: 'ct02', type: 'container', image: '', container: null }, notes: [] })
    calls.containerTemplates = async () => ({ ok: true, default: 'debian-12-standard', templates: [] })
    const create = vi.fn(async (v: unknown) => out(v as VM))
    calls.createVm = create
    await act(async () => root.render(<VmEditor from="ct01" />)); await flush(); await flush()
    await click([...box.querySelectorAll<HTMLButtonElement>('.step')].at(-1)!)
    await click(button('Save only') ?? button('Create'))
    expect((create.mock.calls[0][0] as VM).image).toBe('debian-12-standard')
  })

  it('starts from the draft, takes a free address of the subnet and is saved as a new machine', async () => {
    const draft = { ...web01(), name: 'web02', cores: 6, networks: [{ mode: 'static', bridge: 'vmbr1', gateway: '10.0.0.1', subnet: 'lan' }] }
    calls.copyVm = async () => ({ vm: draft, notes: ['Apps are not copied: shop.'] })
    calls.nextAddress = async () => ({ addresses: ['10.0.0.23/24'], gateway: '10.0.0.1', bridge: 'vmbr1', vlan: null, answered: [] })
    // a default layout is for new machines, the copy keeps the disks of the original
    calls.settings = async () => ({ ...SETTINGS, default_layout: { root_gb: 99, disks: [] } })
    await act(async () => root.render(<VmEditor from="web01" />)); await flush(); await flush()
    expect(box.textContent).toContain('Copy of web01')
    expect(box.textContent).toContain('Apps are not copied: shop.')
    expect(field('Name').value).toBe('web02')
    const create = vi.fn(async (v: unknown) => out(v as VM))
    calls.createVm = create
    await click([...box.querySelectorAll<HTMLButtonElement>('.step')].at(-1)!)
    await click(button('Save only') ?? button('Create'))
    expect(create).toHaveBeenCalledTimes(1)
    const sent = create.mock.calls[0][0] as VM
    expect(sent).toMatchObject({ name: 'web02', cores: 6, disk: { size_gb: 32 } })
    expect(sent.networks).toEqual([{ mode: 'static', bridge: 'vmbr1', gateway: '10.0.0.1', address: '10.0.0.23/24' }])
  })
})

describe('the draft of a new machine', () => {
  const kept: { id: string; data: VM }[] = []
  const wait = () => act(async () => { await new Promise((r) => setTimeout(r, 750)) })
  const newOne = async (props: { draft?: string } = {}) => { await act(async () => root.render(<VmEditor {...props} />)); await flush() }
  beforeEach(() => {
    kept.length = 0
    window.history.replaceState(null, '', '#/vms/new')
    calls.images = async () => ({ images: [{ id: 'debian-13', name: 'Debian 13', versions: [] }, { id: 'ubuntu', name: 'Ubuntu', versions: [{ vmid: 9000 }] }] })
    calls.saveDraft = async (id, _kind, data) => { kept.push({ id: String(id), data: data as VM }); return { id, updated: 1, left_out: [] } }
    calls.deleteDraft = async (id) => { kept.push({ id: `gone ${id}`, data: emptyVM() }); return { ok: true } }
  })

  it('is kept while it is typed, under an address of its own, without a question on the way out', async () => {
    await newOne()
    await wait()
    expect(kept).toHaveLength(0)  // nothing was typed yet
    await type(field('Name'), 'web')
    expect(hasUnsavedChanges()).toBe(true)
    await type(field('Name'), 'web07')
    await wait()
    expect(kept.map((k) => k.data.name)).toEqual(['web07'])
    expect(window.location.hash).toBe(`#/vms/draft/${kept[0].id}`)
    expect(hasUnsavedChanges()).toBe(false)
    expect(box.textContent).toContain('Draft, saved')
    // left in the middle of a word: the last text is kept too
    await type(field('Name'), 'web08')
    await act(async () => root.unmount())
    await flush()
    root = createRoot(box)
    expect(kept.map((k) => k.data.name)).toEqual(['web07', 'web08'])
    expect(kept[1].id).toBe(kept[0].id)
  })

  it('stays a question when it could not be kept', async () => {
    calls.saveDraft = async () => { throw new Error('offline') }
    await newOne()
    await type(field('Name'), 'web07')
    await wait()
    expect(box.textContent).toContain('The draft could not be saved')
    expect(hasUnsavedChanges()).toBe(true)
  })

  it('opens again, says which passwords are missing, and ends with the save', async () => {
    calls.draft = async () => ({ id: 'd1', kind: 'machine', data: { name: 'db01', cores: 6, image: 'debian-13' }, left_out: ['PostgreSQL: db_password'], updated: 5 })
    calls.createVm = async (vm) => { expect((vm as VM).cores).toBe(6); return out(vm as VM) }
    await newOne({ draft: 'd1' })
    expect(field('Name').value).toBe('db01')
    expect(box.textContent).toContain('Type this one again: PostgreSQL: db_password')
    expect(box.textContent).toContain('The rollout builds it first')
    for (let i = 0; i < 3; i++) await ctrlEnter()
    expect(box.textContent).toContain('This will be created')
    expect(box.querySelector('.will-create')!.textContent).toContain('Debian 13 built first')
    await ctrlEnter()
    await flush()
    expect(kept.map((k) => k.id)).toEqual(['gone d1'])
    expect(window.location.hash).toBe('#/rollout/db01')
  })
})
