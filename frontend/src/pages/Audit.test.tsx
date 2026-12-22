import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { AuditEntry, AuditPage } from '../types'
import Audit from './Audit'

const srv = vi.hoisted(() => ({ asked: [] as Record<string, string>[], answer: null as unknown as (f: Record<string, string>) => unknown }))
vi.mock('../api', () => ({ api: { audit: async (f: Record<string, string>) => { srv.asked.push(f); return srv.answer(f) } } }))

const entry = (id: string, over: Partial<AuditEntry> = {}): AuditEntry =>
  ({ id, t: new Date(2026, 4, 9, 12).getTime() / 1000, actor: 'user:ada', via: 'ui', area: 'machine', what: 'Saved machine', target: 'web', outcome: 'ok', ...over })
const page = (entries: AuditEntry[], more = false): AuditPage => ({ entries, more, actors: ['cli', 'token:ci', 'user:ada'] })

let root: Root, box: HTMLElement
const flush = (ms = 5) => act(async () => { await new Promise((r) => setTimeout(r, ms)) })
const show = async (answer: typeof srv.answer) => { srv.answer = answer; await act(async () => root.render(<Audit />)); await flush() }
const rows = () => [...box.querySelectorAll('.audit-row')]

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  srv.asked = []
  box = document.body.appendChild(document.createElement('div')); root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('says who did what from where, and links to the commit and the run', async () => {
  await show(() => page([
    entry('a', { commits: ['abc1234def56'] }),
    entry('b', { actor: 'token:ci', via: 'mcp', area: 'run', what: 'Started power', detail: 'stop', run: 'r1', outcome: 'failed' }),
    entry('c', { actor: 'scheduler', via: 'schedule', area: 'run', what: 'Started job', target: 'nightly' }),
    entry('d', { actor: 'cli', via: 'cli', area: 'account', what: 'Created user', target: 'bob' }),
  ]))
  expect(rows().map((r) => r.querySelector('.run-what .small')!.textContent)).toEqual(['ada, web UI', 'token ci, MCP, stop', 'schedule', 'command line'])
  expect(rows()[0].querySelector('strong')!.textContent).toBe('Saved machine web')
  expect(rows()[0].querySelector('a')!.getAttribute('href')).toBe('#/history/abc1234def56')
  expect(rows()[1].querySelector('a')!.getAttribute('href')).toBe('#/jobs/r1')
  // only what did not simply work carries a state
  expect(rows().map((r) => r.querySelector('.badge')?.textContent)).toEqual([undefined, 'failed', undefined, undefined])
})

it('asks the server for a filter and for older entries', async () => {
  await show((f) => page([entry(f.before ? 'old' : 'new')], !f.before))
  const older = [...box.querySelectorAll('button')].find((b) => b.textContent === 'Show older entries')!
  await act(async () => older.click()); await flush()
  expect(rows()).toHaveLength(2)
  expect(srv.asked[1].before).toBe('new')
  expect(box.querySelector('button')).toBeNull()
  const sel = box.querySelector<HTMLSelectElement>('select[aria-label="Who"]')!
  expect([...sel.options].map((o) => o.textContent)).toEqual(['Everybody', 'command line', 'token ci', 'ada'])
  srv.answer = () => page([])
  await act(async () => { sel.value = 'token:ci'; sel.dispatchEvent(new Event('change', { bubbles: true })) }); await flush()
  expect(srv.asked[2]).toMatchObject({ actor: 'token:ci', q: '', area: '' })
  expect(box.textContent).toContain('No entry matches.')
  expect(box.querySelector('select')).not.toBeNull()  // the way back stays
})

it('says so when nothing is recorded, and when the log cannot be read', async () => {
  await show(() => page([]))
  expect(box.textContent).toContain('Nothing recorded yet')
  await act(async () => root.render(<div />))
  await show(() => { throw new Error('not allowed') })
  expect(box.querySelector('.error')!.textContent).toContain('not allowed')
})
