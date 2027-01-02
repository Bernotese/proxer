import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { JobFull, StepOutput } from '../types'

const job = vi.fn<(id: string) => Promise<JobFull>>()
const cancelJob = vi.fn<(id: string, how?: { waiting?: boolean; now?: boolean }) => Promise<{ ok: boolean }>>()
const jobOutput = vi.fn<(id: string, n: number) => Promise<StepOutput>>()
const jobs = vi.fn(async () => [])
const openChanges = vi.fn(async () => ({ count: 0, machines: [] }))
vi.mock('../api', () => ({ api: { jobs: () => jobs(), openChanges: () => openChanges(), job: (id: string) => job(id), jobOutput: (id: string, n: number) => jobOutput(id, n), cancelJob: (id: string, how?: object) => cancelJob(id, how), states: async () => ({ proxmox: true, machines: [], apps: [] }) } }))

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
  jobOutput.mockReset()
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

  it('has a line per machine, the steps by module, and the output of one that is still going', async () => {
    const send = (e: object) => Stream.last.dispatchEvent(new MessageEvent('ev', { data: JSON.stringify(e) }))
    job.mockResolvedValue({ ...run('running'), action: 'deploy', machines: ['web', 'db', 'late'] } as unknown as JobFull)
    jobOutput.mockResolvedValue({ n: 2, command: 'apt-get install nginx', output: 'Unpacking', exit: null, cut: false, seconds: 3, running: true })
    await act(async () => root.render(<Jobs route={['j1']} />))
    await act(async () => {
      send({ type: 'task', vm: 'web', module: 'base', step: 'time zone', status: 'ok', detail: '', seconds: 0.1, t: 10 })
      send({ type: 'doing', vm: 'web', module: 'nginx', step: 'install', n: 2, t: 11 })
      send({ type: 'host', vm: 'db', status: 'unreachable', error: 'no route to host', t: 12 })
    })
    const rows = () => [...card('Result').querySelectorAll('.rr-row')].map((r) => r.textContent!.replace(/\s+/g, ' ').trim())
    expect(rows()).toEqual(['in workweb nginx · install', 'faileddbnot reachable over SSH logno route to host', 'waitinglate not its turn yet'])
    expect(jobOutput).toHaveBeenCalledWith('j1', 2)
    expect(card('Log').textContent).toContain('Unpacking')
    expect(card('Log').textContent).toContain('apt-get install nginx')
    expect(card('Log').textContent).not.toContain('time zone')  // what fits is one click away
    await act(async () => { host.querySelector<HTMLElement>('.rs-group > summary')!.click() })
    expect(card('Log').textContent).toContain('as wantedtime zone< 1s')

    jobOutput.mockResolvedValue({ n: 2, command: 'apt-get install nginx', output: 'Unpacking\nDone', exit: 0, cut: false, seconds: 9, running: false })
    await act(async () => { send({ type: 'task', vm: 'web', module: 'nginx', step: 'install', status: 'changed', detail: 'installed', seconds: 9, n: 2, output: true, t: 20 }) })
    expect(rows()[0]).toBe('doneweb 1 changed, 1 as wanted')
    const calls = jobOutput.mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(jobOutput.mock.calls.length).toBe(calls)  // it is over: nobody asks again
    const step = [...host.querySelectorAll<HTMLElement>('.rs-step > summary')].find((x) => x.textContent!.includes('install'))!
    await act(async () => { step.click() })
    expect(card('Log').textContent).toContain('exit code 0')
    jobOutput.mockRejectedValue(new Error('gone'))
    await act(async () => { step.click() })
    await act(async () => { step.click() })
    expect(card('Log').textContent).toContain('not kept any more')
    expect(card('Log').textContent).toContain('installed')
  })

  it('shows the text of the log with its times, of an old run without', async () => {
    job.mockResolvedValue(run('running'))
    await act(async () => root.render(<Jobs route={['j1']} />))
    await act(async () => {
      for (const [data, lastEventId] of [['first', '1700000000.5'], ['second', '0']]) (Stream.last as unknown as { onmessage: (e: object) => void }).onmessage({ data, lastEventId })
    })
    const lines = [...card('Log').querySelectorAll('.log > div')].map((x) => x.textContent)
    expect(lines[0]).toMatch(/^\d\d:\d\d:\d\d first$/)
    expect(lines[1]).toBe('second')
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
    const failed = card('Result')
    expect(failed.querySelector('.bad-text')!.textContent).toBe('1 of 2 backups failed')
    expect([...failed.querySelectorAll('.rr-row')].map((r) => r.textContent!.replace(/\s+/g, ' ').trim())).toEqual(['doneweb01 backup', 'faileddb01Back up: backup logstorage pbs is not reachable'])
    // a filter typed before would hide the lines: the button clears it and shows the machine's part of the step
    const filter = host.querySelector<HTMLInputElement>('.log-filter')!
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(filter, 'web01')
      filter.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => { [...failed.querySelectorAll('button')].find((b) => b.textContent === 'log')!.click() })
    expect(filter.value).toBe('')
    expect(card('Log').textContent).toContain('failedbackup')
    await act(async () => button('Text')!.click())
    const shown = card('Log').textContent!
    expect(shown).toContain('✘ db01: storage pbs is not reachable')
    expect(shown).not.toContain('✔ web01: backed up')
  })

  it('says what comes after an image that was built', async () => {
    job.mockResolvedValue({ ...run('succeeded'), action: 'image-build' } as unknown as JobFull)
    await act(async () => root.render(<Jobs route={['j1']} />))
    expect(host.textContent).toContain('The template is on Proxmox')
  })

  it('counts what may fail without a word about the whole run', async () => {
    job.mockResolvedValue({ ...run('succeeded') } as unknown as JobFull)
    await act(async () => root.render(<Jobs route={['j1']} />))
    expect([...host.querySelectorAll('.card h2')].map((h) => h.textContent)).not.toContain('Result')
  })
})

describe('the drift report of a run', () => {
  it('says settings in words and shows the changed lines of a file as a diff', async () => {
    job.mockResolvedValue({ ...run('succeeded'), action: 'drift', finished: 2 } as unknown as JobFull)
    const report = { type: 'drift', t: 2, items: [
      { level: 'infra', vm: 'web01', kind: 'update', field: 'memory', spec_field: 'memory_mb', current: 2048, desired: 8192, note: 'takes effect after a reboot' },
      { level: 'guest', vm: 'db01', kind: 'drift', module: 'journald', step: 'Journal settings', note: 'content differs\n--- current\n+++ desired\n@@ -1,2 +1,2 @@\n [Journal]\n-SystemMaxUse=4G\n+SystemMaxUse=300M' },
    ] }
    await act(async () => root.render(<Jobs route={['j1']} />))
    await act(async () => { Stream.last.dispatchEvent(new MessageEvent('ev', { data: JSON.stringify(report) })) })
    const text = card('Drift (2)').textContent!
    expect(text).toContain('Memory')
    expect(text).not.toContain('memory_mb')
    expect(text).toContain('takes effect after a reboot')
    expect(card('Drift (2)').querySelector('.fd')!.textContent).toMatch(/2.*8 GB/)
    expect(text).not.toContain('@@')
    expect(card('Drift (2)').querySelectorAll('.df-row.add, .df-row.del')).toHaveLength(2)
  })
})
