import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MeContext } from '../me'
import type { Drift, Job, Me } from '../types'
import DriftPage from './Drift'
import Runs from './Runs'
import { matchesRun, runsByDay } from './runList'

const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', () => ({
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))

const at = (day: number, hour = 12) => new Date(2026, 4, day, hour).getTime() / 1000
const run = (id: string, over: Partial<Job> = {}) => ({ id, action: 'configure', target: 'web', status: 'succeeded', source: 'ui', actor: 'user:ada', created: at(9), started: null, finished: at(9) + 5, job_def: null, ...over }) as Job

let root: Root, box: HTMLElement
const show = async (el: React.ReactElement, me: Partial<Me> = { scope: 'write', admin: true }) => {
  await act(async () => root.render(<MeContext.Provider value={me as Me}>{el}</MeContext.Provider>))
  await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
}
const button = (label: string) => [...box.querySelectorAll('button')].find((b) => b.textContent!.trim().startsWith(label))
const click = async (label: string) => { await act(async () => { button(label)!.click() }) }

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  for (const k of Object.keys(calls)) delete calls[k]
  window.location.hash = ''
  box = document.body.appendChild(document.createElement('div')); root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

describe('the list of runs', () => {
  it('puts runs under the day they started', () => {
    const days = runsByDay([run('a', { created: at(10, 1) }), run('b', { created: at(9, 23) }), run('c', { created: at(9, 1) }), run('d', { created: at(1) })], new Date(2026, 4, 10, 15))
    expect(days.map(([d, l]) => [d, l.map((j) => j.id)]).slice(0, 2)).toEqual([['Today', ['a']], ['Yesterday', ['b', 'c']]])
    expect(days[2][0]).toContain('2026')
  })

  it('finds a run by every word, wherever it is', () => {
    const j = run('x1', { job_def: 'nightly', action: 'pipeline', status: 'failed' })
    expect(['nightly ada', 'X1', 'nightly bob'].map((q) => matchesRun(j, 'all', q))).toEqual([true, true, false])
    // by the words the list shows for who started it, and by the name the API has for it
    const byHand = run('x2', { source: 'ui' })
    expect(['by hand', 'ui', 'schedule'].map((q) => matchesRun(byHand, 'all', q))).toEqual([true, true, false])
    expect([matchesRun(j, 'failed', ''), matchesRun(j, 'going', ''), matchesRun(run('y', { status: 'queued' }), 'going', '')]).toEqual([true, false, true])
    const w = run('z', { status: 'queued', waiting: true })
    expect([matchesRun(w, 'going', ''), matchesRun(w, 'waiting', ''), matchesRun(j, 'waiting', '')]).toEqual([false, true, false])
  })

  it('shows runs of jobs and by hand together, and those of the state in the address', async () => {
    calls.jobs = async () => [run('a'), run('b', { action: 'pipeline', job_def: 'nightly', status: 'failed' }), ...Array.from({ length: 55 }, (_, i) => run(`o${i}`, { action: i % 2 ? 'apply' : 'configure' }))]
    await show(<Runs />)
    expect(box.querySelectorAll('.run-list li').length).toBe(50)
    await click('Show older runs (7)')
    expect(box.querySelectorAll('.run-list li').length).toBe(57)
    await click('Failed 1')
    expect(window.location.hash).toBe('#/runs/failed')
    await show(<Runs state="failed" />)
    expect([...box.querySelectorAll('.run-list a')].map((a) => a.getAttribute('href'))).toEqual(['#/jobs/b'])
    await show(<Runs state="going" />)
    expect(box.textContent).toContain('Nothing is running right now.')
    await show(<Runs state="waiting" />)
    expect(box.textContent).toContain('No run is waiting.')
  })

  it('puts runs of a kind that went well on one line, and leaves the others on their own', async () => {
    calls.jobs = async () => [run('a', { target: 'web' }), run('b', { target: 'db' }), run('c', { target: 'git' }), run('bad', { target: 'mail', status: 'failed' }), run('d'), run('e')]
    await show(<Runs />)
    const links = () => [...box.querySelectorAll('.run-list a')].map((a) => a.getAttribute('href'))
    expect(links()).toEqual(['#/jobs/bad', '#/jobs/d', '#/jobs/e'])
    const group = box.querySelector<HTMLButtonElement>('.run-group')!
    expect(group.textContent).toContain('web, db, git')
    expect(group.textContent).toContain('3 runs')
    await act(async () => group.click())
    expect(links().slice(0, 3)).toEqual(['#/jobs/a', '#/jobs/b', '#/jobs/c'])
  })

  it('shows a run that waits with what it waits for, and takes it back', async () => {
    const waits = run('w', { status: 'queued', finished: null, waiting: true, position: 1, waits_for: { id: 'a', action: 'pipeline', target: 'nightly' }, waits_why: 'one of the two goes alone' })
    const said: unknown[] = []
    calls.jobs = async () => (said.length ? [run('w', { status: 'cancelled', never_started: true })] : [waits, run('a', { status: 'running', finished: null })])
    calls.cancelJob = async (...a) => { said.push(a); return { ok: true } }
    await show(<Runs />)
    expect([button('Running'), button('Waiting')].map((b) => b!.textContent)).toEqual(['Running 1', 'Waiting 1'])
    const row = box.querySelector('.run-list li')!
    expect(row.textContent).toContain('waits for nightly (one of the two goes alone)')
    expect(row.querySelector('.run-state')!.textContent).toBe('waiting')
    expect(row.querySelector('.run-took')!.textContent).toBe('')
    expect([...box.querySelectorAll('.run-list button')].length).toBe(1)
    await click('Take back')
    expect(said).toEqual([['w', { waiting: true }]])  // only out of the queue: a run that has started goes on
    expect(box.querySelector('.run-list button')).toBeNull()
    expect(box.querySelector('.run-took')!.textContent).toBe('')

    calls.jobs = async () => [waits]
    await show(<Runs key="viewer" />, { scope: 'read' })
    expect(box.querySelector('.run-list')!.textContent).toContain('waits for nightly')
    expect(button('Take back')).toBeUndefined()
  })
})

describe('drift', () => {
  const drift = (over: Partial<Drift> = {}): Drift => ({ checked: 1000, ok: true, items: [
    { level: 'infra', vm: 'web', kind: 'update', field: 'memory', spec_field: 'memory_mb', desired: 2048, current: 4096 },
    { level: 'guest', vm: 'pi', kind: 'step', module: 'docker', step: 'config' },
    { level: 'infra', vm: 'old', kind: 'destroy' }] as Drift['items'], ...over })
  const rows = () => [...box.querySelectorAll('tbody tr')]
  beforeEach(() => {
    calls.drift = async () => drift()
    calls.machines = async () => [{ name: 'web', kind: 'vm' }, { name: 'pi', kind: 'host' }]
  })

  it('offers what fits each difference and leads to the machine', async () => {
    await show(<DriftPage />)
    expect(rows().map((r) => [r.querySelector('a')?.getAttribute('href'), [...r.querySelectorAll('button')].map((b) => b.textContent)])).toEqual([
      [undefined, ['Open rollout']], ['#/hosts/pi', ['Fix']], ['#/vms/web', ['Adopt', 'Revert…']]])  // by machine
    expect(box.textContent).toContain('3 differences on 3 machines')
    calls.adopt = vi.fn(async () => ({}))
    await click('Adopt')
    expect(calls.adopt).toHaveBeenCalledWith('web', 'memory', 4096)
  })

  it('shows one machine by its address', async () => {
    await show(<DriftPage only="pi" />)
    expect(rows().length).toBe(1)
    await show(<DriftPage only="db" />)
    expect(box.textContent).toContain('db matches its spec.')
  })

  it('does not call everything fine when the check failed, and changes nothing for a viewer', async () => {
    calls.drift = async () => drift({ ok: false, error: 'no route to host', items: [] })
    await show(<DriftPage />)
    expect(box.textContent).toContain('no route to host')
    expect(box.textContent).not.toContain('match the spec.')
    calls.drift = async () => drift()
    await act(async () => root.render(null))
    await show(<DriftPage />, { scope: 'read', admin: false })
    expect(button('Adopt')).toBeUndefined()
    expect(button('Fix')).toBeUndefined()
    expect(button('Check drift')).toBeUndefined()
  })
})
