import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Change, Rollout } from '../types'

const rollout = vi.fn<(vm?: string) => Promise<Rollout>>()
const startJob = vi.fn<(action: string, target?: string | null, options?: Record<string, unknown>) => Promise<{ id: string }>>()
const vms = vi.fn<() => Promise<unknown[]>>()
const hosts = vi.fn<() => Promise<{ hosts: unknown[] }>>()
vi.mock('../api', () => ({
  api: {
    rollout: (vm?: string) => rollout(vm), startJob: (...a: Parameters<typeof startJob>) => startJob(...a),
    vms: () => vms(), hosts: () => hosts(),
  },
}))
vi.mock('../me', () => ({ useRole: () => ({ me: null, canWrite: true, can: () => true, limited: false, admin: true, role: 'admin' }) }))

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
const click = (el: Element | undefined) => act(async () => { (el as HTMLElement).click() })

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  window.history.replaceState(null, '', '#/rollout')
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
    expect(button('Deploy')!.disabled).toBe(false)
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

describe('approvals of a plan that is read again', () => {
  it('drops the ticks at once and locks deploy until a new plan is here', async () => {
    rollout.mockResolvedValueOnce(plan([change('old01', 'destroy', 101), change('web01', 'replace', 102)]))
    await render()
    for (const t of ticks()) await click(t)
    expect(ticks().map((t) => t.checked)).toEqual([true, true])
    expect(button('Deploy')!.disabled).toBe(false)

    // the refresh hangs: the approvals are gone before any answer
    let fail!: (e: Error) => void
    rollout.mockReturnValueOnce(new Promise((_, reject) => { fail = reject }))
    await click(button('Refresh'))
    expect(ticks().map((t) => [t.checked, t.disabled])).toEqual([[false, true], [false, true]])
    expect(button('Deploy')!.disabled).toBe(true)
    await click(button('Deploy'))
    expect(startJob).not.toHaveBeenCalled()

    // then it fails: the old plan stays readable, with its time and a retry, but starts nothing
    await act(async () => fail(new Error('gateway timeout')))
    expect(host.textContent).toContain('Could not read the rollout again: gateway timeout')
    expect(host.textContent).toContain('Showing the last state, read just now')
    expect(host.textContent).toContain('old01')
    expect(button('Deploy')!.disabled).toBe(true)
    await click(button('Deploy'))
    expect(startJob).not.toHaveBeenCalled()

    // a retry that succeeds unlocks it, with nothing approved until it is ticked again
    rollout.mockResolvedValueOnce(plan([change('old01', 'destroy', 101)]))
    await click(button('Retry'))
    expect(button('Retry')).toBeUndefined()
    expect(ticks().map((t) => [t.checked, t.disabled])).toEqual([[false, false]])
    await click(button('Deploy'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('deploy', null, { allow_destroy: false, allow_replace: false, destroy_vmids: [101] })
  })

  it('still runs what does not touch Proxmox from the last state', async () => {
    rollout.mockResolvedValueOnce(plan([]))
    await render()
    rollout.mockRejectedValueOnce(new Error('offline'))
    await click(button('Refresh'))
    await click(host.querySelectorAll('input[type=radio]')[2])
    expect(button('Configure')!.disabled).toBe(false)
    await click(button('Configure'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('configure', null, {})
  })

  it('offers a retry when the first read fails', async () => {
    rollout.mockRejectedValueOnce(new Error('offline'))
    await render()
    expect(host.textContent).toContain('offline')
    rollout.mockResolvedValueOnce(plan([]))
    await click(button('Retry'))
    expect(button('Deploy')!.disabled).toBe(false)
  })
})

describe('what the start button says about unticked changes', () => {
  const hints = () => [...host.querySelectorAll('.ro-hint')].map((e) => e.textContent ?? '')
  const pick = (n: number) => click(host.querySelectorAll('input[type=radio]')[n])

  it('explains destroy and replace on their own, per action, and follows the ticks', async () => {
    rollout.mockResolvedValueOnce(plan([change('old01', 'destroy', 101), change('web01', 'replace', 102)]))
    await render()
    expect(hints()).toHaveLength(2)
    expect(hints()[0]).toContain('old01 (#101) is left as it is')
    expect(hints()[1]).toContain('web01 (#102) is not replaced and the run fails')
    expect(hints()[1]).toContain('no software is installed or configured')
    await pick(1) // apply
    expect(hints()[1]).toContain('the spec is not applied for it')
    await click(ticks()[0])
    expect(hints()).toHaveLength(1)
    expect(hints()[0]).toContain('web01')
  })

  it('says nothing about replacements for software only', async () => {
    rollout.mockResolvedValueOnce(plan([change('web01', 'replace', 102)]))
    await render()
    await pick(2) // configure
    expect(hints()).toEqual([])
    expect(host.querySelector('.ro-go')!.textContent).not.toMatch(/replac|tick/i)
  })
})

describe('the reach of the drift check', () => {
  const pickDrift = () => click(host.querySelectorAll('input[type=radio]')[host.querySelectorAll('input[type=radio]').length - 1])
  const one = (name: string, kind: 'vm' | 'host'): Rollout => {
    const r = plan([])
    r.target = name
    r.spec.vms = 1
    r.guests.vms = [{ vm: name, vmid: null, kind, exists: true, new: false, started: true, runs: true, reason: '', modules: [], warnings: [], drift: 0 }]
    return r
  }

  it('names every machine on the button of one VM, and sends no target', async () => {
    rollout.mockResolvedValueOnce(one('web01', 'vm'))
    await render('web01')
    expect(button('Deploy')!.textContent).toContain('Deploy web01')
    await pickDrift()
    const confirm = vi.fn(() => true)
    vi.stubGlobal('confirm', confirm)
    expect(button('Check drift')!.textContent!.trim()).toBe('Check drift on all 4 machines')
    await click(button('Check drift'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('drift', null, { guests: true })
    expect(confirm).not.toHaveBeenCalled()
  })

  it('does the same for a physical host', async () => {
    rollout.mockResolvedValueOnce(one('nas01', 'host'))
    await render('nas01')
    await pickDrift()
    expect(button('Check drift')!.textContent!.trim()).toBe('Check drift on all 4 machines')
    await click(button('Check drift'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('drift', null, { guests: true })
  })

  it('gives no number when the inventory could not be read', async () => {
    hosts.mockRejectedValue(new Error('offline'))
    rollout.mockResolvedValueOnce(one('web01', 'vm'))
    await render('web01')
    await pickDrift()
    expect(button('Check drift')!.textContent!.trim()).toBe('Check drift on all machines')
  })

  it('keeps the plain label on the fleet page', async () => {
    rollout.mockResolvedValueOnce(plan([]))
    await render()
    await pickDrift()
    expect(button('Check drift')!.textContent!.trim()).toBe('Check drift')
    await click(button('Check drift'))
    expect(startJob).toHaveBeenCalledExactlyOnceWith('drift', null, { guests: true })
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
    const b = button('Deploy')!
    b.focus()
    // twice in the same tick, before React rendered anything
    await act(async () => { b.click(); b.click() })
    expect(b.textContent!.trim()).toBe('Starting…')
    // the other label keeps its place in the width of the button
    expect(b.querySelector('.swap-label')!.getAttribute('data-other')).toBe('Deploy')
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
    await click(button('Deploy'))
    expect(ticks().map((t) => t.checked)).toEqual([false, true])
    await act(async () => call.reject(new Error('Another job is still running: apply. [run abc123]')))
    expect(host.querySelector('.ro-error [role=alert]')!.textContent).toContain('Another job is still running')
    expect(host.querySelector('.ro-error a')!.getAttribute('href')).toBe('#/jobs/abc123')
    expect(ticks().map((t) => t.checked)).toEqual([false, true])
    expect(button('Starting')).toBeUndefined()
    expect(button('Deploy')!.getAttribute('aria-disabled')).toBeNull()

    await click(button('Deploy'))
    expect(host.querySelector('.ro-error')).toBeNull()
    expect(startJob).toHaveBeenCalledTimes(2)
    expect(startJob.mock.calls[1]).toEqual(startJob.mock.calls[0])
    expect(startJob.mock.calls[1][2]).toMatchObject({ allow_destroy: false, allow_replace: true })
  })

  it('shows "Starting…" only after the last question, and not when it is answered with no', async () => {
    const seen: string[] = []
    let answer = false
    vi.stubGlobal('confirm', () => { seen.push(host.querySelector('.ro-go .primary')!.textContent!.trim()); return answer })
    rollout.mockResolvedValueOnce(plan([change('web01', 'replace', 102)]))
    await render()
    await click(ticks()[0])
    await click(button('Deploy'))
    expect(startJob).not.toHaveBeenCalled()
    expect(button('Deploy')!.getAttribute('aria-disabled')).toBeNull()
    answer = true
    pending()
    await click(button('Deploy'))
    expect(seen).toEqual(['Deploy', 'Deploy'])
    expect(button('Starting')).toBeDefined()
  })
})
