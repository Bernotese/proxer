import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api'
import type { Job } from '../types'
import Updates from './Updates'

// Every call of the page and of the components inside it. One that a test did not set never answers.
const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))
vi.mock('../me', () => ({ useRole: () => ({ canWrite: true, admin: true, role: 'admin' }) }))

const run = (status: string) => ({ id: '0a1b2c3d4e5f', action: 'updates', target: null, status }) as unknown as Job

let root: Root
let box: HTMLElement
/** The answers of GET /api/jobs/0a1b2c3d4e5f, in order; the last one is repeated. */
let answers: (() => Promise<Job>)[]
let asked: number
let started: number
let loads: number

const button = (text: string) => [...box.querySelectorAll('button')].find((b) => b.textContent!.startsWith(text))!
const link = () => box.querySelector<HTMLAnchorElement>('a[href="#/jobs/0a1b2c3d4e5f"]')
const lostBadge = () => [...box.querySelectorAll('.badge')].find((b) => b.textContent === 'connection lost, retrying…')
const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const startCheck = async () => { await act(async () => { button('Check all for updates').click() }); await wait(0) }
const offline = () => Promise.reject(new TypeError('Failed to fetch'))

beforeEach(async () => {
  vi.useFakeTimers()
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  for (const k of Object.keys(calls)) delete calls[k]
  answers = [async () => run('running')]
  asked = started = loads = 0
  Object.assign(calls, {
    machines: async () => { loads++; return [{ name: 'web01', kind: 'vm' }] },
    updates: async () => ({ vms: {} }), vulns: async () => ({ vms: {} }),
    startJob: async () => { started++; return run('queued') },
    job: () => answers[Math.min(asked++, answers.length - 1)](),
  })
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
  await act(async () => root.render(<Updates />))
  await wait(0)
})

afterEach(() => {
  act(() => root.unmount())
  box.remove()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('update check on the Updates page', () => {
  it('keeps the run and its link through a lost connection and reloads when the run has ended', async () => {
    answers = [async () => run('running'), offline, offline, async () => run('running'), async () => run('succeeded')]
    await startCheck()
    await wait(2000) // 1st answer: running
    expect(lostBadge()).toBeUndefined()
    await wait(2000) // 2nd question fails
    expect(asked).toBe(2)
    expect(link()).not.toBeNull()
    expect(lostBadge()).toBeDefined()
    expect(button('Check all for updates').disabled).toBe(true)
    expect(box.querySelector('[role="alert"]')).toBeNull()
    await wait(2000) // 3rd question fails as well: the next pause is 4 s
    expect(asked).toBe(3)
    await wait(2000)
    expect(asked).toBe(3)
    await wait(2000) // connected again, the run is still in progress
    expect(asked).toBe(4)
    expect(lostBadge()).toBeUndefined()
    expect(link()).not.toBeNull()
    const before = loads
    await wait(2000) // back to the normal pause: the run has ended
    expect(asked).toBe(5)
    expect(link()).toBeNull()
    expect(loads).toBe(before + 1)
    expect(button('Check all for updates').disabled).toBe(false)
    expect(box.querySelector('[role="alert"]')).toBeNull()
    expect(started).toBe(1)
    await wait(60000)
    expect(asked).toBe(5)
  })

  it('doubles the pause up to 30 seconds while the connection stays lost', async () => {
    answers = [offline]
    await startCheck()
    const at: number[] = []
    let seen = 0
    for (let s = 2; s <= 130; s += 2) {
      await wait(2000)
      if (asked > seen) { seen = asked; at.push(s) }
    }
    expect(at).toEqual([2, 4, 8, 16, 32, 62, 92, 122])
    expect(link()).not.toBeNull()
    expect(started).toBe(1)
  })

  it.each([['failed', 'failed'], ['cancelled', 'was cancelled']])('links to a %s run after a lost connection', async (status, words) => {
    answers = [offline, async () => run(status)]
    await startCheck()
    await wait(2000)
    expect(lostBadge()).toBeDefined()
    await wait(2000)
    const alert = box.querySelector('[role="alert"]')!
    expect(alert.textContent).toContain(`The update check ${words}.`)
    expect(alert.querySelector('a')!.getAttribute('href')).toBe('#/jobs/0a1b2c3d4e5f')
    expect(lostBadge()).toBeUndefined()
    expect(button('Check all for updates').disabled).toBe(false)
  })

  it('never asks twice at the same time', async () => {
    let open = 0
    let most = 0
    answers = [() => { open++; most = Math.max(most, open); return new Promise<Job>((res) => setTimeout(() => { open--; res(run('running')) }, 5000)) }]
    await startCheck()
    await wait(30000)
    expect(most).toBe(1)
    expect(asked).toBeGreaterThan(2)
  })

  it('stops when the run is no longer known', async () => {
    answers = [() => Promise.reject(new ApiError('job not found', 404))]
    await startCheck()
    await wait(2000)
    expect(box.querySelector('[role="alert"]')!.textContent).toContain('no longer in the list of runs')
    expect(box.querySelector('[role="alert"] a')!.getAttribute('href')).toBe('#/jobs/0a1b2c3d4e5f')
    await wait(60000)
    expect(asked).toBe(1)
  })

  it('stops asking when the page is left', async () => {
    answers = [offline]
    await startCheck()
    await wait(2000)
    expect(asked).toBe(1)
    act(() => root.unmount())
    await wait(120000)
    expect(asked).toBe(1)
    expect(vi.getTimerCount()).toBe(0)
    root = createRoot(box)
  })
})
