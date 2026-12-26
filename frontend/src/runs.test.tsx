import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { age, forget, keep } from './answers'
import { useActiveRuns } from './runs'

const srv = vi.hoisted(() => ({ jobs: [] as unknown[], asked: 0 }))
vi.mock('./api', async () => {
  const { age, keep } = await import('./answers')
  return { api: { jobs: async () => { srv.asked++; return keep('/api/jobs', JSON.stringify(srv.jobs), age()) } } }
})

const run = (id: string, status: string) => ({ id, status, waiting: status === 'queued' })
let root: Root, box: HTMLElement, drawn = 0
function Bar() { drawn++; return <>{useActiveRuns().map((r) => `${r.id} ${r.waiting ? 'waits' : 'goes'}`).join(', ')}</> }
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.useFakeTimers()
  forget(); srv.jobs = [run('old', 'succeeded')]; srv.asked = 0; drawn = 0
  box = document.body.appendChild(document.createElement('div')); root = createRoot(box)
  await act(async () => root.render(<Bar />))
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.useRealTimers(); vi.unstubAllGlobals() })

describe('the runs in the side bar', () => {
  it('takes what a page asked for, and does not ask beside it', async () => {
    expect([box.textContent, srv.asked]).toEqual(['', 1])
    for (let i = 0; i < 5; i++) {
      await pass(4000)
      await act(async () => { keep('/api/jobs', JSON.stringify([run('a', 'running'), run('b', 'queued')]), age()) })
      expect(box.textContent).toBe('a goes, b waits')
    }
    expect(srv.asked).toBe(1)
    expect(drawn).toBeLessThanOrEqual(3)  // the same answer again draws nothing
  })

  it('asks after a write, sooner while a run is going, and seldom without one', async () => {
    srv.jobs = [run('a', 'running')]
    await act(async () => { forget() })
    expect([box.textContent, srv.asked]).toEqual(['a goes', 2])
    srv.jobs = [run('a', 'succeeded')]
    await pass(5000)
    expect([box.textContent, srv.asked]).toEqual(['', 3])
    await pass(14000)
    expect(srv.asked).toBe(3)
    await pass(1000)
    expect(srv.asked).toBe(4)
  })

  it('leaves out an answer that is older than a write', async () => {
    const before = age()
    await act(async () => { forget() })
    await act(async () => { keep('/api/jobs', JSON.stringify([run('a', 'running')]), before) })
    expect(box.textContent).toBe('')
  })
})
