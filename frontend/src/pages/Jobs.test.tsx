import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { JobFull } from '../types'

const job = vi.fn<(id: string) => Promise<JobFull>>()
const cancelJob = vi.fn<(id: string, how?: { waiting?: boolean; now?: boolean }) => Promise<{ ok: boolean }>>()
const jobs = vi.fn(async () => [])
const vms = vi.fn(async () => [{ vm: { name: 'box', type: 'container' } }, { vm: { name: 'web', type: 'vm' } }])
const hosts = vi.fn(async () => ({ hosts: [{ host: { name: 'pi' } }] }))
const openChanges = vi.fn(async () => ({ count: 0, machines: [] }))
vi.mock('../api', () => ({ api: { jobs: () => jobs(), vms: () => vms(), hosts: () => hosts(), openChanges: () => openChanges(), job: (id: string) => job(id), cancelJob: (id: string, how?: object) => cancelJob(id, how), states: async () => ({ proxmox: true, machines: [], apps: [] }) } }))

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
const card = (title: string) => [...host.querySelectorAll('.card')].find((c) => c.querySelector('h2')?.textContent === title)!

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('EventSource', Stream)
  vi.useFakeTimers()
  job.mockReset()
  jobs.mockClear()
  openChanges.mockClear()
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
    expect(jobs).toHaveBeenCalledTimes(2)  // for the side bar: queued, then running

    expect(openChanges).not.toHaveBeenCalled()
    // an answer that is older than the end of the run does not bring "running" back
    await act(async () => { Stream.last.dispatchEvent(new MessageEvent('done', { data: 'succeeded' })) })
    expect(pill()).toBe('succeeded')
    expect(button('Rerun')).toBeDefined()
    expect(openChanges).toHaveBeenCalledTimes(1)  // what it rolled out leaves the bar at once
  })

  it('says that a cancelled run stops after its current step, as soon as Cancel is clicked', async () => {
    job.mockResolvedValue(run('running'))
    await act(async () => root.render(<Jobs route={['j1']} />))
    expect(host.textContent).not.toContain('step in work')
    cancelJob.mockResolvedValue({ ok: true })
    await act(async () => { button('Cancel')!.click() })
    expect(cancelJob).toHaveBeenCalledWith('j1', { waiting: false })
    expect(button('Cancelling…')!.disabled).toBe(true)
    expect(host.textContent).toContain('Stops after the step in work.')
    vi.stubGlobal('confirm', () => true)
    await act(async () => { button('End now…')!.click() })
    expect(cancelJob).toHaveBeenLastCalledWith('j1', { now: true })
    expect(host.textContent).toContain('The step in work is being ended.')
    expect(button('End now…')!.disabled).toBe(true)
    await act(async () => { Stream.last.dispatchEvent(new MessageEvent('done', { data: 'cancelled' })) })
    expect(host.textContent).not.toContain('step in work')
  })

  it('says what a waiting run waits for, asks again after a failed question, and takes the run back', async () => {
    const waits = (position: number, over = {}) => ({ ...run('queued'), waiting: true, position, waits_for: { id: 'a1', action: 'deploy', target: 'web01' }, waits_why: 'both work on web01', ...over }) as JobFull
    job.mockResolvedValueOnce(waits(2)).mockRejectedValueOnce(new Error('no network')).mockResolvedValue(waits(1, { waits_for: null, waits_why: null }))
    await act(async () => root.render(<Jobs route={['j1']} />))
    const line = () => host.querySelector('[role="status"]')?.textContent
    expect(pill()).toBe('waiting')
    expect(line()).toContain('Waits for Roll out web01 (both work on web01), number 2 in the queue')
    expect(host.querySelector('[role="status"] a')!.getAttribute('href')).toBe('#/jobs/a1')
    expect(host.textContent).toContain('not started')
    expect(button('Cancel')).toBeUndefined()

    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(host.textContent).toContain('no network')
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(host.textContent).not.toContain('no network')
    expect(line()).toContain('Waits for another run, it is the next one')  // one this account may not see

    cancelJob.mockResolvedValue({ ok: true })
    await act(async () => button('Take back')!.click())
    expect(cancelJob).toHaveBeenCalledExactlyOnceWith('j1', { waiting: true })
    job.mockResolvedValue({ ...run('cancelled'), finished: 9, never_started: true })
    await act(async () => { Stream.last.dispatchEvent(new MessageEvent('done', { data: 'cancelled' })) })
    expect(pill()).toBe('cancelled')
    expect(host.textContent).toContain('not started')
    expect(line()).toBeUndefined()
  })

  it('says when a run that worked had notes or nothing to do', async () => {
    for (const [outcome, word] of [['notes', 'with notes'], ['nothing', 'nothing to do'], ['succeeded', 'succeeded']]) {
      job.mockResolvedValue({ ...run('succeeded'), outcome } as JobFull)
      await act(async () => root.render(<Jobs key={outcome} route={['j1']} />))
      expect(pill()).toBe(word)
    }
  })

  it('names the kind of a machine, not the event it comes from', async () => {
    const events = [['vm', 'box', 'unchanged'], ['host', 'web', 'unreachable'], ['host', 'pi', 'unreachable'], ['vm', 'gone', 'failed']].map(([type, vm, status]) => ({ type, vm, status, t: 1 }))
    job.mockResolvedValue({ ...run('failed'), events } as unknown as JobFull)
    await act(async () => root.render(<Jobs route={['j1']} />))
    // the stream sends the events
    await act(async () => { for (const e of events) Stream.last.dispatchEvent(new MessageEvent('ev', { data: JSON.stringify(e) })) })
    expect([...card('Results').querySelectorAll('.task-row')].map((r) => r.textContent!.trim())).toEqual([
      'unchangedbox · container', 'unreachableweb · VM', 'unreachablepi · host', 'failedgone · machine'])
  })

  it('says on top of a failed run what failed where and why, and opens that part of the log', async () => {
    const events = [
      { type: 'vm-backup', vm: 'web01', status: 'succeeded', t: 1, ctx: { stage: 0, step: 0, host: 'web01' } },
      { type: 'vm-backup', vm: 'db01', status: 'failed', error: 'storage pbs is not reachable', t: 2, ctx: { stage: 0, step: 0, host: 'db01' } },
    ]
    const pipeline = { name: 'nightly', stages: [{ name: 'main', status: 'failed', steps: [
      { name: 'Back up', action: 'vm-backup', hosts: ['web01', 'db01'], skipped_hosts: [], modules: null, continue_on_error: false, status: 'failed', host_status: { web01: 'succeeded', db01: 'failed' } }] }] }
    const log = ['▶ web01', '✔ web01: backed up', '▶ db01', '✘ db01: storage pbs is not reachable', '✘ 1 of 2 backups failed']
    const sections = [{ type: 'section', stage: 0, step: 0, host: 'web01', line: 0, t: 1 }, { type: 'section', stage: 0, step: 0, host: 'db01', line: 2, t: 2 }, { type: 'section', stage: null, step: null, host: null, line: 4, t: 3 }]
    job.mockResolvedValue({ ...run('failed'), action: 'pipeline', job_def: 'nightly', events: [...sections, ...events], log, pipeline } as unknown as JobFull)
    await act(async () => root.render(<Jobs route={['j1']} />))
    await act(async () => { Stream.last.dispatchEvent(new Event('error')); (Stream.last as unknown as { onerror: () => void }).onerror?.() })  // no stream: the page reads the whole run
    await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
    const failed = card('What failed')
    expect(failed.querySelector('.bad-text')!.textContent).toBe('1 of 2 backups failed')
    expect([...failed.querySelectorAll('.task-row')].map((r) => r.textContent!.trim())).toEqual(['faileddb01 · Back up: backup logstorage pbs is not reachable'])
    // a filter typed before would hide the lines: the button clears it and shows the machine's part of the step
    const filter = host.querySelector<HTMLInputElement>('.log-filter')!
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(filter, 'web01')
      filter.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => { [...failed.querySelectorAll('button')].find((b) => b.textContent === 'log')!.click() })
    expect(filter.value).toBe('')
    const shown = card('Log').textContent!
    expect(shown).toContain('✘ db01: storage pbs is not reachable')
    expect(shown).not.toContain('✔ web01: backed up')
  })

  it('says what comes after an image that was built', async () => {
    job.mockResolvedValue({ ...run('succeeded'), action: 'image-build' } as unknown as JobFull)
    await act(async () => root.render(<Jobs route={['j1']} />))
    expect(host.textContent).toContain('The template is on Proxmox')
  })

  it('has no such card on a run that succeeded', async () => {
    job.mockResolvedValue({ ...run('succeeded'), events: [{ type: 'vm-backup', vm: 'db01', status: 'failed', error: 'x', t: 2 }] } as unknown as JobFull)
    await act(async () => root.render(<Jobs route={['j1']} />))
    expect([...host.querySelectorAll('.card h2')].map((h) => h.textContent)).not.toContain('What failed')
  })
})
