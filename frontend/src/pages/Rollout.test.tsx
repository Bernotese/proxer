import { act } from 'react'
import { noteRemoval } from './rolloutHints'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Change, Rollout } from '../types'
import { ConfirmHost } from '../components/Confirm'

const rollout = vi.fn<(vm?: string) => Promise<Rollout>>()
const startJob = vi.fn<(action: string, target?: string | null, options?: Record<string, unknown>) => Promise<{ id: string }>>()
const vms = vi.fn<() => Promise<unknown[]>>()
const hosts = vi.fn<() => Promise<{ hosts: unknown[] }>>()
vi.mock('../api', () => ({
  api: {
    rollout: (vm?: string) => rollout(vm), startJob: (...a: Parameters<typeof startJob>) => startJob(...a),
    vms: () => vms(), hosts: () => hosts(), deletions: () => Promise.resolve([]),
  },
}))
const role = { me: null, canWrite: true, can: (() => true) as (machine?: unknown) => boolean, limited: false, admin: true, role: 'admin' }
const ADMIN = { ...role }
// has a test of its own
vi.mock('../components/RolloutParts', () => ({ default: () => null }))
vi.mock('../me', () => ({ useRole: () => role }))

const { default: RolloutPage } = await import('./Rollout')

const change = (vm: string, kind: string, vmid: number | null = null): Change =>
  ({ vm, kind, field: kind === 'replace' ? 'image' : null, spec_field: null, current: 'a', desired: 'b', note: '', destructive: true, vmid })
const plan = (changes: Change[]): Rollout => ({
  target: null,
  actions: { deploy: ['proxmox', 'guests'], apply: ['proxmox'], configure: ['guests'], check: ['guests'], drift: ['verify'] },
  spec: { head: null, since_last_rollout: [], last_rollout: null, vms: 2, broken: {} },
  proxmox: { checked: 1, summary: {}, changes, error: null },
  guests: { vms: [], last_configure: null },
  verify: { checked: null, ok: null, infra: 0, guest: 0 },
})

let root: Root
let host: HTMLElement
const render = (vm?: string) => act(async () => root.render(<RolloutPage vm={vm} />))
const button = (text: string) => [...host.querySelectorAll('button')].find((b) => b.textContent?.trim().startsWith(text))
const ticks = () => [...host.querySelectorAll<HTMLInputElement>('input[type=checkbox]')]
const radio = (action: string) => [...host.querySelectorAll<HTMLInputElement>('input[type=radio]')].find((r) => r.closest('label')!.querySelector('code')!.textContent === action)
const lit = () => [...host.querySelectorAll('.ro-node.on .ro-title')].map((e) => e.textContent!.trim())
const click = (el: Element | undefined) => act(async () => { (el as HTMLElement).click() })

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  window.history.replaceState(null, '', '#/rollout')
  Object.assign(role, ADMIN)
  rollout.mockReset(); startJob.mockReset(); vms.mockReset(); hosts.mockReset()
  vms.mockResolvedValue(['web01', 'web02', 'db01'].map((name) => ({ vm: { name } }))); hosts.mockResolvedValue({ hosts: [{ host: { name: 'nas01' } }] })
  startJob.mockResolvedValue({ id: 'j1' })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})
afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  vi.unstubAllGlobals()
})

describe('what does not fit', () => {
  it('is named per machine and does not lock the run', async () => {
    const r = plan([change('web01', 'create')])
    r.proxmox.warnings = [
      { vm: 'web01', kind: 'disk', unknown: false, text: 'it needs 61 GB more on local-lvm, 60 GB are free' },
      { vm: 'db01', kind: 'memory', unknown: true, text: 'whether the machine fits is unknown' },
    ]
    rollout.mockResolvedValueOnce(r)
    await render()
    const rows = [...host.querySelectorAll('.fit-warnings li')].map((x) => x.textContent)
    expect(rows).toEqual(['web01 Disk: it needs 61 GB more on local-lvm, 60 GB are free', 'db01 Memory: whether the machine fits is unknown'])
    expect(button('Roll out')!.disabled).toBe(false)
  })
})

describe('what does not fit for several machines', () => {
  const memory = (vm: string, own: number) => ({ vm, kind: 'memory' as const, unknown: false, text: `44 GB together, ${own} GB of it this one`, together: '44 GB together' })
  const shown = async (warnings: Rollout['proxmox']['warnings']) => {
    const r = plan([change('web01', 'create')])
    r.proxmox.warnings = warnings
    rollout.mockResolvedValueOnce(r)
    await render()
    return [host.querySelector('.fit-warnings > strong')!.textContent, ...[...host.querySelectorAll('.fit-warnings li')].map((x) => x.textContent)]
  }
  it('is said once, with the names of all of them', async () => {
    expect(await shown([memory('db01', 2), { vm: 'db01', kind: 'cores', unknown: false, text: 'too many' }, memory('web01', 16)]))
      .toEqual(['It does not fit', 'db01, web01 Memory: 44 GB together', 'db01 Cores: too many'])
  })
  it('keeps the share of a machine that is alone with it', async () => {
    expect(await shown([memory('db01', 2)])).toEqual(['It does not fit', 'db01 Memory: 44 GB together, 2 GB of it this one'])
  })
  it('names a taken address as that', async () => {
    expect((await shown([{ vm: 'db01', kind: 'address', unknown: false, text: '10.0.0.30 belongs to web01' }]))[0]).toBe('An address is taken')
  })
})

describe('destroying a machine that left the spec', () => {
  it('asks once more with the disks and the last backup, and starts nothing on a no', async () => {
    const asked: string[] = []
    let answer = false
    vi.stubGlobal('confirm', (q: string) => { asked.push(q); return answer })
    rollout.mockResolvedValueOnce(plan([{ ...change('old01', 'destroy', 101), loses: ['scsi0: 20 GB on local-lvm'],
      backup: { state: 'missing', time: null, storage: null, volid: null, text: 'none found' } }]))
    await render()
    expect(host.textContent).toContain('Deleted with it: scsi0: 20 GB on local-lvm')
    expect(host.textContent).toContain('Last backup: none found')
    await click(ticks()[0])
    await click(button('Roll out'))
    expect(asked[0]).toContain('old01 (#101)')
    expect(asked[0]).toContain('deleted with it: scsi0: 20 GB on local-lvm')
    expect(asked[0]).toContain('last backup: none found')
    expect(startJob).not.toHaveBeenCalled()
    answer = true
    await click(button('Roll out'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('deploy', null, { allow_destroy: true, allow_replace: false, destroy_vmids: [101],
      destroy_vms: [{ vmid: 101, loses: ['scsi0: 20 GB on local-lvm'] }] })
  })

  describe('in the dialog', () => {
    const renderWithDialog = () => act(async () => root.render(<><RolloutPage /><ConfirmHost /></>))
    const dialog = () => document.querySelector<HTMLElement>('[role="dialog"]')
    const go = (text: string) => [...dialog()!.querySelectorAll('button')].find((b) => b.textContent === text)!
    const typeName = (value: string) => act(async () => {
      const el = dialog()!.querySelector('input')!
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value)
      el.dispatchEvent(new Event('input', { bubbles: true }))
    })
    const gone = (name: string, vmid: number) => ({ ...change(name, 'destroy', vmid), loses: [] })

    it('wants the name of the one machine typed, and starts only then', async () => {
      rollout.mockResolvedValueOnce(plan([gone('old01', 101)]))
      await renderWithDialog()
      await click(ticks()[0])
      await click(button('Roll out'))
      expect(go('Destroy').disabled).toBe(true)
      await typeName('old02')
      expect(go('Destroy').disabled).toBe(true)
      await act(async () => { dialog()!.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })) })
      expect(startJob).not.toHaveBeenCalled()
      await typeName('old01')
      await click(go('Destroy'))
      expect(startJob).toHaveBeenCalledOnce()
    })

    it('wants the number typed for several, and both questions answered when a machine is replaced too', async () => {
      rollout.mockResolvedValueOnce(plan([gone('old01', 101), gone('old02', 102), { ...change('web01', 'replace', 103), loses: [] }]))
      await renderWithDialog()
      for (const t of ticks().slice(0, 2)) await click(t)
      await click(button('Roll out'))
      expect(dialog()!.querySelector('h2')!.textContent).toBe('Destroy and rebuild this machine?')
      await typeName('web01')
      await click(go('Destroy and rebuild'))
      expect(startJob).not.toHaveBeenCalled()  // the second question is still open
      expect(dialog()!.querySelector('h2')!.textContent).toBe('Destroy these 2 machines?')
      await typeName('old01')
      expect(go('Destroy').disabled).toBe(true)
      await typeName('2 machines')
      await click(go('Destroy'))
      expect(startJob).toHaveBeenCalledOnce()
    })
  })

  it('opens on “Infrastructure only” right after a removal', async () => {
    noteRemoval()
    rollout.mockResolvedValueOnce(plan([change('old01', 'destroy', 101)]))
    await render()
    expect(host.querySelector<HTMLDetailsElement>('details.ro-more')!.open).toBe(true)
    await click(button('Roll out'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('apply', null, expect.objectContaining({ destroy_vmids: [101] }))
  })
})

describe('approvals of a plan that is read again', () => {
  it('drops the ticks at once and locks deploy until a new plan is here', async () => {
    rollout.mockResolvedValueOnce(plan([change('old01', 'destroy', 101), change('web01', 'replace', 102)]))
    await render()
    for (const t of ticks()) await click(t)
    expect(ticks().map((t) => t.checked)).toEqual([true, true])
    expect(button('Roll out')!.disabled).toBe(false)

    // the refresh hangs: the approvals are gone before any answer
    let fail!: (e: Error) => void
    rollout.mockReturnValueOnce(new Promise((_, reject) => { fail = reject }))
    await click(button('Refresh'))
    expect(ticks().map((t) => [t.checked, t.disabled])).toEqual([[false, true], [false, true]])
    expect(button('Roll out')!.disabled).toBe(true)
    await click(button('Roll out'))
    expect(startJob).not.toHaveBeenCalled()

    // then it fails: the old plan stays readable, with its time and a retry, but starts nothing
    await act(async () => fail(new Error('gateway timeout')))
    expect(host.textContent).toContain('Could not read the rollout again: gateway timeout')
    expect(host.textContent).toContain('Showing the last state, read just now')
    expect(host.textContent).toContain('old01')
    expect(button('Roll out')!.disabled).toBe(true)
    await click(button('Roll out'))
    expect(startJob).not.toHaveBeenCalled()

    // a retry that succeeds unlocks it, with nothing approved until it is ticked again
    rollout.mockResolvedValueOnce(plan([change('old01', 'destroy', 101)]))
    await click(button('Retry'))
    expect(button('Retry')).toBeUndefined()
    expect(ticks().map((t) => [t.checked, t.disabled])).toEqual([[false, false]])
    await click(button('Roll out'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('deploy', null, { allow_destroy: false, allow_replace: false, destroy_vmids: [101] })
  })

  it('still runs what does not touch Proxmox from the last state', async () => {
    rollout.mockResolvedValueOnce(plan([]))
    await render()
    rollout.mockRejectedValueOnce(new Error('offline'))
    await click(button('Refresh'))
    await click(radio('configure'))
    expect(button('Roll out: software only')!.disabled).toBe(false)
    await click(button('Roll out: software only'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('configure', null, {})
  })

  it('offers a retry when the first read fails', async () => {
    rollout.mockRejectedValueOnce(new Error('offline'))
    await render()
    expect(host.textContent).toContain('offline')
    rollout.mockResolvedValueOnce(plan([]))
    await click(button('Retry'))
    expect(button('Roll out')!.disabled).toBe(false)
  })
})

describe('what the start button says about unticked changes', () => {
  const hints = () => [...host.querySelectorAll('.ro-hint')].map((e) => e.textContent ?? '')

  it('explains destroy and replace on their own, per action, and follows the ticks', async () => {
    rollout.mockResolvedValueOnce(plan([change('old01', 'destroy', 101), change('web01', 'replace', 102)]))
    await render()
    expect(hints()).toHaveLength(2)
    expect(hints()[0]).toContain('old01 (#101) is left as it is')
    expect(hints()[1]).toContain('web01 (#102) is not replaced and the run fails')
    expect(hints()[1]).toContain('none is installed or configured on it')
    await click(radio('apply'))
    expect(hints()[1]).toContain('the spec is not applied for it')
    await click(ticks()[0])
    expect(hints()).toHaveLength(1)
    expect(hints()[0]).toContain('web01')
  })

  it('says nothing about replacements for software only', async () => {
    rollout.mockResolvedValueOnce(plan([change('web01', 'replace', 102)]))
    await render()
    await click(radio('configure'))
    expect(hints()).toEqual([])
    expect(host.querySelector('.ro-go')!.textContent).not.toMatch(/replac|tick/i)
  })
})

const one = (name: string, kind: 'vm' | 'host'): Rollout => {
  const r = plan([])
  r.target = name
  r.spec.vms = 1
  r.guests.vms = [{ vm: name, vmid: null, kind, exists: true, new: false, started: true, runs: true, reason: '', modules: [], warnings: [], drift: 0 }]
  return r
}
const radios = (of: string) => [...host.querySelectorAll(`[role=radiogroup][aria-label="${of}"] label`)].map((l) => l.querySelector('strong')!.textContent)

describe('rolling out', () => {
  it('has one main button for everything, with the other two behind "More options"', async () => {
    rollout.mockResolvedValueOnce(one('web01', 'vm'))
    await render('web01')
    expect([...host.querySelectorAll('.ro-card button.primary')].map((b) => b.textContent!.trim())).toEqual(['Roll out web01'])
    expect(lit()).toEqual(['Spec', 'Proxmox', 'Guests'])
    const more = host.querySelector<HTMLDetailsElement>('details.ro-more')!
    expect(more.open).toBe(false)
    expect([...more.querySelectorAll('strong')].map((e) => e.textContent)).toEqual(['Everything', 'Infrastructure only', 'Software only'])
    await click(button('Roll out web01'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('deploy', 'web01', expect.objectContaining({ allow_destroy: false, allow_replace: false }))
  })

  it('names on the button what it is kept to, and lights the stages of it', async () => {
    rollout.mockResolvedValueOnce(one('web01', 'vm'))
    await render('web01')
    await click(radio('apply'))
    expect(lit()).toEqual(['Spec', 'Proxmox'])
    await click(button('Roll out web01: infrastructure only'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('apply', 'web01', expect.objectContaining({ allow_destroy: false }))
  })

  it('is the software for a physical host, with nothing else to pick', async () => {
    rollout.mockResolvedValueOnce(one('nas01', 'host'))
    await render('nas01')
    expect(host.querySelector('details.ro-more')).toBeNull()
    expect(lit()).toEqual(['Spec', 'Guests'])
    await click(button('Roll out nas01'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('configure', 'nas01', {})
  })
})

describe('checking without changing', () => {
  it('compares the software of the machine that is picked', async () => {
    rollout.mockResolvedValueOnce(one('web01', 'vm'))
    await render('web01')
    expect(radios('What to compare')).toEqual(['Software on web01', 'Proxmox and software, all 4 machines'])
    // the click alone lights its stages, also in a browser that gives a clicked button no focus
    expect(lit()).toEqual(['Spec', 'Proxmox', 'Guests'])
    await click(button('Check without changing'))
    expect(lit()).toEqual(['Spec', 'Guests'])
    expect(startJob).toHaveBeenCalledExactlyOnceWith('check', 'web01', {})
  })

  it('lights the stages of the rollout again when that is started after a check', async () => {
    rollout.mockResolvedValueOnce(one('web01', 'vm'))
    await render('web01')
    await click(radio('drift'))
    expect(lit()).toEqual(['Spec', 'Verify'])
    await click(button('Roll out web01'))
    expect(lit()).toEqual(['Spec', 'Proxmox', 'Guests'])
  })

  it.each([['web01', 'vm'], ['nas01', 'host']] as const)('checks Proxmox and software for every machine, also from the page of %s', async (name, kind) => {
    rollout.mockResolvedValueOnce(one(name, kind))
    await render(name)
    await click(radio('drift'))
    expect(lit()).toEqual(['Spec', 'Verify'])
    await click(button('Check without changing'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('drift', null, { guests: true })
  })

  it('gives no number when the inventory could not be read', async () => {
    hosts.mockRejectedValue(new Error('offline'))
    rollout.mockResolvedValueOnce(plan([]))
    await render()
    expect(radios('What to compare')).toEqual(['Software on the machines', 'Proxmox and software, all machines'])
  })

  it('needs neither a fresh plan nor an approval, and leaves the rollout as it was', async () => {
    rollout.mockResolvedValueOnce(plan([change('old01', 'destroy', 101)]))
    await render()
    rollout.mockRejectedValueOnce(new Error('offline'))
    await click(button('Refresh'))
    await click(radio('drift'))
    expect(button('Roll out')!.disabled).toBe(true)
    expect(ticks()).toHaveLength(1)
    await click(button('Check without changing'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('drift', null, { guests: true })
  })

  it('locks both buttons and the choices while one of them starts', async () => {
    rollout.mockResolvedValueOnce(plan([]))
    await render()
    startJob.mockReturnValueOnce(new Promise(() => {}))
    await click(button('Check without changing'))
    expect(button('Starting')!.className).toBe('starting')
    expect(button('Roll out')!.disabled).toBe(true)
    expect(radio('apply')!.disabled).toBe(true)
    await click(button('Roll out'))
    expect(startJob).toHaveBeenCalledTimes(1)
  })
})

describe('what an account may do', () => {
  it('offers no check of every machine to an account that is limited to some', async () => {
    Object.assign(role, { limited: true, canWrite: false, admin: false, can: (m: unknown) => m === 'web01' })
    rollout.mockResolvedValueOnce(one('web01', 'vm'))
    await render('web01')
    expect(radio('drift')).toBeUndefined()
    expect(host.querySelector('.ro-check')!.textContent).toContain('Software on web01')
    await click(button('Check without changing'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('check', 'web01', {})
  })

  it('shows the plan and no button to somebody who only reads', async () => {
    Object.assign(role, { canWrite: false, admin: false, role: 'viewer', can: () => false })
    rollout.mockResolvedValueOnce(plan([]))
    await render()
    expect(button('Roll out')).toBeUndefined()
    expect(button('Check without changing')).toBeUndefined()
    expect(host.textContent).toContain('you can read the plan but not run it')
  })
})

it('offers every machine to pick, so that one without open changes can be rolled out too', async () => {
  rollout.mockResolvedValueOnce(plan([]))
  await render()
  const pick = host.querySelector('select')!
  expect([...pick.options].map((o) => o.textContent)).toEqual(['All machines', 'db01', 'nas01', 'web01', 'web02'])
  await act(async () => { pick.value = 'db01'; pick.dispatchEvent(new Event('change', { bubbles: true })) })
  expect(window.location.hash).toBe('#/rollout/db01')
})

describe('starting the run', () => {
  /** The API call as the test ends it. */
  const pending = () => {
    let resolve!: (v: { id: string }) => void
    let reject!: (e: Error) => void
    startJob.mockReturnValueOnce(new Promise((res, rej) => { resolve = res; reject = rej }))
    return { resolve, reject }
  }

  it('says "Starting…" at once and starts one run only, however often it is pressed', async () => {
    rollout.mockResolvedValueOnce(plan([]))
    await render()
    const call = pending()
    const b = button('Roll out')!
    b.focus()
    // twice in the same tick, before React rendered anything
    await act(async () => { b.click(); b.click() })
    expect(b.textContent!.trim()).toBe('Starting…')
    // the other label keeps its place in the width of the button
    expect(b.querySelector('.swap-label')!.getAttribute('data-other')).toBe('Roll out')
    expect(b.getAttribute('aria-disabled')).toBe('true')
    expect(host.querySelector('.sr-only[role=status]')!.textContent).toBe('Starting the run…')
    expect(document.activeElement).toBe(b)
    await click(b)
    expect(startJob).toHaveBeenCalledTimes(1)
    expect(window.location.hash).toBe('#/rollout')

    await act(async () => call.resolve({ id: 'j1' }))
    expect(window.location.hash).toBe('#/jobs/j1')
    // still locked until the run's page is there
    await click(b)
    expect(startJob).toHaveBeenCalledTimes(1)
  })

  it('is usable again after a failed start, with the reason and the same approvals', async () => {
    vi.stubGlobal('confirm', () => true)
    rollout.mockResolvedValueOnce(plan([change('old01', 'destroy', 101), change('web01', 'replace', 102)]))
    await render()
    await click(ticks()[1])
    const call = pending()
    await click(button('Roll out'))
    expect(ticks().map((t) => t.checked)).toEqual([false, true])
    await act(async () => call.reject(new Error('Another job is still running: apply. [run abc123]')))
    expect(host.querySelector('.ro-error [role=alert]')!.textContent).toContain('Another job is still running')
    expect(host.querySelector('.ro-error a')!.getAttribute('href')).toBe('#/jobs/abc123')
    expect(ticks().map((t) => t.checked)).toEqual([false, true])
    expect(button('Starting')).toBeUndefined()
    expect(button('Roll out')!.getAttribute('aria-disabled')).toBeNull()

    await click(button('Roll out'))
    expect(host.querySelector('.ro-error')).toBeNull()
    expect(startJob).toHaveBeenCalledTimes(2)
    expect(startJob.mock.calls[1]).toEqual(startJob.mock.calls[0])
    expect(startJob.mock.calls[1][2]).toMatchObject({ allow_destroy: false, allow_replace: true })
  })

  it('shows "Starting…" only after the last question, and not when it is answered with no', async () => {
    const seen: string[] = []
    let answer = false
    vi.stubGlobal('confirm', () => { seen.push(host.querySelector('.ro-go > button')!.textContent!.trim()); return answer })
    rollout.mockResolvedValueOnce(plan([change('web01', 'replace', 102)]))
    await render()
    await click(ticks()[0])
    await click(button('Roll out'))
    expect(startJob).not.toHaveBeenCalled()
    expect(button('Roll out')!.getAttribute('aria-disabled')).toBeNull()
    answer = true
    pending()
    await click(button('Roll out'))
    expect(seen).toEqual(['Roll out', 'Roll out'])
    expect(button('Starting')).toBeDefined()
  })
})

it('keeps the machines with something special in sight and folds the rest of many', async () => {
  const guest = (vm: string, more = {}) => ({ vm, kind: 'vm', runs: true, reason: '', new: false, drift: 0, modules: [], warnings: [], ...more })
  const p = plan([])
  p.guests.vms = [guest('db01', { drift: 1 }), guest('off01', { runs: false, reason: 'stopped' }), guest('warn01', { warnings: ['no address'] }),
    ...[1, 2, 3, 4, 5].map((i) => guest(`calm0${i}`))] as unknown as Rollout['guests']['vms']
  rollout.mockResolvedValue(p)
  await render()
  const stage = host.querySelector('#ro-guests')!
  const fold = [...stage.querySelectorAll('details')].find((d) => d.textContent!.includes('no drift known'))!
  expect(fold.querySelector('summary')!.textContent).toBe('5 more machines, no drift known')
  expect([...stage.querySelectorAll('.ro-guest')].filter((g) => !fold.contains(g)).map((g) => g.querySelector('strong')!.textContent)).toEqual(['db01', 'off01', 'warn01'])
})
