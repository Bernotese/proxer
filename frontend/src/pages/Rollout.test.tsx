import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Change, Rollout } from '../types'

const rollout = vi.fn<(vm?: string) => Promise<Rollout>>()
const startJob = vi.fn<(action: string, target?: string | null, options?: Record<string, unknown>) => Promise<{ id: string }>>()
vi.mock('../api', () => ({ api: { rollout: (vm?: string) => rollout(vm), startJob: (...a: Parameters<typeof startJob>) => startJob(...a) } }))
vi.mock('../me', () => ({ useRole: () => ({ me: null, canWrite: true, admin: true, role: 'admin' }) }))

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
  rollout.mockReset(); startJob.mockReset()
  startJob.mockResolvedValue({ id: 'j1' })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})
afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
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
