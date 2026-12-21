import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { JobFull } from '../types'

const job = vi.fn<(id: string) => Promise<JobFull>>()
vi.mock('../api', () => ({ api: { job: (id: string) => job(id) } }))

const { default: Jobs } = await import('./Jobs')

/** The event stream of a run; the test sends its messages. */
class Stream extends EventTarget {
  static last: Stream
  onmessage = null
  onerror = null
  constructor() { super(); Stream.last = this }
  close() {}
}
const run = (status: string) => ({
  id: 'j1', action: 'apply', target: null, status, source: 'ui', created: 1, started: null, finished: null, options: {}, params: {}, log: [], events: [], pipeline: null,
}) as unknown as JobFull

let root: Root
let host: HTMLElement
const pill = () => host.querySelector('h1 .badge')?.textContent
const button = (text: string) => [...host.querySelectorAll('button')].find((b) => b.textContent!.includes(text))

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('EventSource', Stream)
  vi.useFakeTimers()
  job.mockReset()
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})
afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('the state of a run that was just started', () => {
  it('claims nothing before the first answer, then says queued, running and the result', async () => {
    let answer!: (j: JobFull) => void
    job.mockReturnValueOnce(new Promise((r) => { answer = r }))
    await act(async () => root.render(<Jobs route={['j1']} />))
    expect(pill()).toBeUndefined()
    expect(button('Rerun')).toBeUndefined()

    await act(async () => answer(run('queued')))
    expect(pill()).toBe('queued')
    expect(host.querySelector('.run-running')).toBeNull()
    expect(button('Cancel')).toBeDefined()

    job.mockResolvedValue(run('running'))
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(pill()).toBe('running')
    expect(host.querySelector('.run-running')).not.toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(job).toHaveBeenCalledTimes(2)  // from here on the stream tells

    // an answer that is older than the end of the run does not bring "running" back
    await act(async () => { Stream.last.dispatchEvent(new MessageEvent('done', { data: 'succeeded' })) })
    expect(pill()).toBe('succeeded')
    expect(button('Rerun')).toBeDefined()
  })
})
