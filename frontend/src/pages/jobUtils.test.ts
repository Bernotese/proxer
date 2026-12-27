import { execFileSync } from 'node:child_process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { HostScope, Job, JobEvent, PipelineState, PipelineStep } from '../types'
import { ago, applyEvent, curlFor, describeCron, duration, graphFromState, runTitle, scopeText, stagedUpdates, startedBy, stepDetail, tone } from './jobUtils'

const scope = (s: Partial<HostScope> = {}): HostScope => ({ all: false, names: [], tags: [], exclude: [], ...s })

describe('tone', () => {
  it.each([
    ['succeeded', 'ok'], ['failed', 'bad'], ['running', 'busy'], ['queued', 'busy'], ['skipped', 'warn'],
    ['cancelled', 'off'], ['pending', 'none'], [undefined, 'none'],
  ])('%s is %s', (status, want) => expect(tone(status)).toBe(want))
})

describe('times', () => {
  const NOW = 1_800_000_000
  beforeEach(() => { vi.useFakeTimers({ now: NOW * 1000 }) })
  afterEach(() => { vi.useRealTimers() })

  it.each([
    [-30, 'just now'], // the server's clock is ahead
    [59, 'just now'], [60, '1 min ago'], [3599, '59 min ago'], [3600, '1 h ago'], [86399, '23 h ago'], [86400, '1 d ago'],
  ])('%d seconds back: %s', (s, want) => expect(ago(NOW - s)).toBe(want))

  it.each([[59, '59s'], [60, '1m 0s'], [3599, '59m 59s'], [3600, '1h 0m'], [7325, '2h 2m']])('%d seconds last %s', (s, want) =>
    expect(duration(NOW, NOW + s)).toBe(want))

  it('counts a run without an end up to now, and knows no time at all', () => {
    expect(duration(NOW - 90)).toBe('1m 30s')
    expect(duration(null, NOW)).toBe('—')
    expect(ago(null)).toBe('—')
  })
})

it('runTitle names the job definition, else the action and its target', () => {
  const run = (j: Partial<Job>) => runTitle(j as Job)
  expect(run({ action: 'pipeline', job_def: 'nightly', target: 'x' })).toBe('nightly')
  expect(run({ action: 'deploy', target: 'web01' })).toBe('Roll out web01')
  expect(run({ action: 'drift', target: null })).toBe('Drift check')
})

it('runTitle uses the words of the Rollout page, not the names of the engine', () => {
  const run = (j: Partial<Job>) => runTitle(j as Job)
  expect(run({ action: 'apply', target: 'web01' })).toBe('Roll out web01 (infrastructure only)')
  expect(run({ action: 'configure', target: null, options: { machines: ['a', 'b'] } })).toBe('Roll out a, b (software only)')
  expect(run({ action: 'check', target: 'web01' })).toBe('Check web01')
  expect(run({ action: 'vm-backup', target: 'web01' })).toBe('Machine backup web01')
  expect(run({ action: 'something-new' as Job['action'], target: 'x' })).toBe('something-new x')
})

it('startedBy says how a run was started and by whom, in words', () => {
  expect(startedBy({ source: 'ui', actor: 'user:admin' })).toBe('by hand, admin')
  expect(startedBy({ source: 'schedule', actor: null })).toBe('on schedule')
  expect(startedBy({ source: 'api', actor: 'token:ci' }, ' · ')).toBe('over the API · token ci')
  expect(startedBy({ source: 'hook', actor: 'hook' })).toBe('by webhook')
  expect(startedBy({ source: 'later', actor: null })).toBe('later')
})

describe('describeCron', () => {
  it.each([
    ['* * * * *', 'every minute'],
    ['*/15 * * * *', 'every 15 minutes'],
    ['5 * * * *', 'every hour at :05'],
    ['0 */6 * * *', 'every 6 hours at :00'],
    ['30 3 * * *', 'daily at 03:30'],
    ['0 4 * * 0', 'every Sunday at 04:00'],
    ['0 4 * * 7', 'every Sunday at 04:00'],
    ['0 4 * * 1-5', 'weekdays at 04:00'],
    ['0 4 1 * *', 'monthly on day 1 at 04:00'],
    // the times of PRESETS in backend/proxer/engine/cron.py
    ['@hourly', 'every hour at :00'],
    ['@daily', 'daily at 03:00'],
    ['@weekly', 'every Sunday at 04:00'],
    ['@monthly', 'monthly on day 1 at 04:00'],
  ])('%s: %s', (expr, want) => expect(describeCron(expr)).toBe(want))

  it.each(['0 4 1 * 1', '0 4 1 6 *', '*/15 8-17 * * *', '0 4', 'nonsense'])(
    'shows %s as it is rather than describing it wrongly', (expr) => expect(describeCron(expr)).toBe(expr))
})

describe('steps in words', () => {
  const step = (s: Partial<PipelineStep>): PipelineStep =>
    ({ name: 's', action: 'configure', hosts: scope({ all: true }), modules: null, options: {}, continue_on_error: false, ...s })

  it('names every part of a scope, including what it leaves out', () => {
    expect(scopeText(scope({ names: ['a', 'b'], tags: ['web'], exclude: ['c'] }))).toBe('a, b + #web except c')
    expect(scopeText(scope({ all: true }))).toBe('all machines')
    expect(scopeText(scope())).toBe('no hosts')
  })

  it("tells each machine's own modules from a fixed list and from none", () => {
    expect(stepDetail(step({}))).toBe("all machines · each machine's own modules")
    expect(stepDetail(step({ modules: [{ id: 'nginx', vars: {} }] as unknown as PipelineStep['modules'] }))).toBe('all machines · modules: nginx')
    expect(stepDetail(step({ modules: [] }))).toBe('all machines · no modules')
  })

  it('shows no machines for a step that does not run on machines', () => {
    expect(stepDetail(step({ action: 'image-build' }))).toBe('every image')
    expect(stepDetail(step({ action: 'certificate', target: 'wildcard' }))).toBe('wildcard')
    expect(stepDetail(step({ action: 'backup' }))).toBe('')
  })
})

describe('applyEvent', () => {
  const ev = (type: string, data: object = {}) => ({ type, t: 0, ...data }) as JobEvent
  const stepOf = (name: string, hosts: string[]) =>
    ({ name, action: 'configure', hosts, skipped_hosts: [], modules: null, continue_on_error: false })
  const start = () => applyEvent(null, ev('pipeline', {
    name: 'nightly', stages: [{ name: 'one', steps: [stepOf('a', ['h1', 'h2']), stepOf('b', [])] }, { name: 'two', steps: [stepOf('c', ['h1'])] }],
  }))!

  it('starts with everything pending', () => {
    const p = start()
    expect(p.stages.map((s) => s.status)).toEqual(['pending', 'pending'])
    expect(p.stages[0].steps[0]).toMatchObject({ status: 'pending', host_status: { h1: 'pending', h2: 'pending' } })
  })

  it('changes only the stage, step and host an event names, without touching the old state', () => {
    const p = start()
    const before = structuredClone(p)
    let q: PipelineState | null = applyEvent(p, ev('stage', { stage: 0, status: 'running' }))
    q = applyEvent(q, ev('step', { stage: 0, step: 0, status: 'running', started: 5 }))
    q = applyEvent(q, ev('step_host', { stage: 0, step: 0, host: 'h2', status: 'failed' }))
    q = applyEvent(q, ev('step', { stage: 0, step: 0, status: 'failed', finished: 9, allowed_failure: true }))
    expect(q!.stages[0].status).toBe('running')
    expect(q!.stages[0].steps[0]).toMatchObject({
      status: 'failed', started: 5, finished: 9, allowed_failure: true, host_status: { h1: 'pending', h2: 'failed' },
    })
    expect(q!.stages[0].steps[1]).toEqual(before.stages[0].steps[1])
    expect(q!.stages[1]).toEqual(before.stages[1])
    expect(p).toEqual(before)
  })

  it('ignores events that are not about the pipeline, or come before it or for an unknown stage', () => {
    const p = start()
    expect(applyEvent(p, ev('task', { stage: 0, status: 'failed' }))).toBe(p)
    expect(applyEvent(null, ev('stage', { stage: 0, status: 'running' }))).toBeNull()
    expect(applyEvent(p, ev('stage', { stage: 7, status: 'running' }))).toEqual(p)
  })

  it('feeds the graph with the hosts and their states', () => {
    const p = applyEvent(start(), ev('step_host', { stage: 1, step: 0, host: 'h1', status: 'succeeded' }))!
    expect(graphFromState(p)[1].steps[0]).toMatchObject({ name: 'c', hosts: ['h1'], host_status: { h1: 'succeeded' } })
  })
})

describe('curlFor', () => {
  /** The arguments a shell passes to curl for the command the UI offers to copy. */
  const argv = (cmd: string) =>
    execFileSync('sh', ['-c', `curl() { for a in "$@"; do printf '%s\\0' "$a"; done; }\n${cmd}`]).toString().split('\0').slice(0, -1)

  it('sends no body without parameters', () => {
    const args = argv(curlFor('nightly', 'tok', {}))
    expect(args).toContain('X-Proxer-Token: tok')
    expect(args.at(-1)).toMatch(/\/api\/hooks\/jobs\/nightly$/)
    expect(args).not.toContain('-d')
  })

  it('survives the shell whatever the parameter values hold', () => {
    const params = { note: `it's "quoted" $HOME \`id\``, count: 2 }
    const args = argv(curlFor('nightly', 'tok', params))
    expect(JSON.parse(args[args.indexOf('-d') + 1])).toEqual({ params })
  })
})

describe('stagedUpdates', () => {
  const ev = (type: string, data: Record<string, unknown>) => ({ type, t: 1, ...data }) as JobEvent
  const started = ev('rollout', { status: 'running', pilot: 'web01', group: ['app01', 'db02'], health_timeout: 60 })
  const host = (vm: string, status: string, more: Record<string, unknown> = {}) => ev('rollout_host', { vm, status, role: vm === 'web01' ? 'pilot' : 'group', ...more })

  it('is empty for a run without a staged update', () => {
    expect(stagedUpdates([ev('upgrade', { vm: 'web01', part: 'apt', status: 'ok' })])).toEqual([])
  })

  it('lists the pilot first and the others as waiting while the pilot is updated', () => {
    const [st] = stagedUpdates([started, host('web01', 'running')])
    expect(st.status).toBe('running')
    expect(st.timeout).toBe(60)
    expect(st.hosts.map((h) => [h.vm, h.role, h.status])).toEqual([['web01', 'pilot', 'running'], ['app01', 'group', 'pending'], ['db02', 'group', 'pending']])
  })

  it('names the failed pilot, its problems and the machines that were not updated', () => {
    const [st] = stagedUpdates([started, host('web01', 'running'), host('web01', 'failed', { problems: ['unit nginx.service failed'] }),
      ev('rollout', { status: 'paused', pilot: 'web01', group: ['app01', 'db02'], failed: 'web01', problems: ['unit nginx.service failed'], untouched: ['app01', 'db02'] }),
      host('app01', 'untouched'), host('db02', 'untouched')])
    expect(st.status).toBe('paused')
    expect(st.failed).toBe('web01')
    expect(st.untouched).toEqual(['app01', 'db02'])
    expect(st.hosts.map((h) => h.status)).toEqual(['failed', 'untouched', 'untouched'])
    expect(st.hosts[0].problems).toEqual(['unit nginx.service failed'])
  })

  it('keeps every machine healthy after a run that went through, with the reboot that is still due', () => {
    const [st] = stagedUpdates([started, host('web01', 'healthy', { reboot_due: true }), host('app01', 'healthy'), host('db02', 'healthy'),
      ev('rollout', { status: 'succeeded', pilot: 'web01', group: ['app01', 'db02'], untouched: [] })])
    expect(st.status).toBe('succeeded')
    expect(st.hosts.map((h) => [h.status, h.rebootDue])).toEqual([['healthy', true], ['healthy', false], ['healthy', false]])
  })

  it('shows a run that never started because its pilot was missing', () => {
    const [st] = stagedUpdates([ev('rollout', { status: 'failed', pilot: 'ghost', group: ['app01'], reason: 'the pilot ghost is not among the machines of this run', untouched: ['app01'] }), host('app01', 'untouched')])
    expect(st.status).toBe('failed')
    expect(st.reason).toContain('ghost')
    expect(st.hosts.map((h) => [h.vm, h.status])).toEqual([['app01', 'untouched']])
  })

  it('keeps two staged steps of one job apart', () => {
    const all = stagedUpdates([started, host('web01', 'healthy'), ev('rollout', { status: 'succeeded', pilot: 'web01', group: [], untouched: [] }),
      ev('rollout', { status: 'running', pilot: 'app01', group: [] }), host('app01', 'running')])
    expect(all.map((s) => [s.pilot, s.status])).toEqual([['web01', 'succeeded'], ['app01', 'running']])
  })
})
