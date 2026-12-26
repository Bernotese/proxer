import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MeContext } from '../me'
import type { Me, RestoreTest, RestoreTestBrief, RestoreTestList } from '../types'
import { RestoreReport, RestoreTestsCard, TestDialog } from './RestoreTests'

const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))
const copied: string[] = []
vi.mock('../copy', () => ({ copyText: async (t: string) => { copied.push(t) } }))

const NOW = Date.now() / 1000
const brief = (over: Partial<RestoreTestBrief> = {}): RestoreTestBrief => ({
  id: 'a1', machine: 'web01', state: 'done', result: 'passed', summary: 'The copy started and 5 of 5 checks are fine', started: NOW - 600, finished: NOW - 60,
  ready_seconds: 95, hold_until: null, leftover: null, job: 'ab12', actor: 'admin', backup_time: NOW - 7200, ...over,
})
const report = (over: Partial<RestoreTest> = {}): RestoreTest => ({
  ...brief(), backup: { time: NOW - 7200, storage: 'pbs' }, copy: { vmid: 99000 }, missing_disks: [], steps: [{ name: 'Restore', status: 'ok', detail: '', seconds: 80 }],
  checks: [{ name: 'nginx: page', status: 'ok', detail: 'HTTP 200' }, { name: 'app: login', status: 'skipped', detail: 'it needs the network' }], notes: [], markdown: '# Report', ...over,
})
const list = (over: Partial<RestoreTestList> = {}): RestoreTestList => ({ network: null, command: null, tests: [brief()], ...over })

let root: Root
let box: HTMLElement
const said: unknown[][] = []
const text = () => document.body.textContent ?? ''
const button = (label: string) => [...document.querySelectorAll('button')].find((b) => b.textContent === label)
const click = (label: string) => act(async () => { button(label)!.click() })
const show = (page: React.ReactNode, me: Partial<Me> | null = null) => act(async () => { root.render(<MeContext.Provider value={me as Me | null}>{page}</MeContext.Provider>) })
const set = (el: HTMLSelectElement | HTMLTextAreaElement | HTMLInputElement, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }))
})

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  for (const k of Object.keys(calls)) delete calls[k]
  said.length = 0; copied.length = 0
  calls.jobDefs = async () => ({ jobs: [], broken: {} })
  for (const k of ['saveJobDef', 'startJob', 'addRestoreNote', 'finishRestoreTest']) calls[k] = async (...a) => { said.push([k, ...a]); return { id: 'j1' } }
  box = document.body.appendChild(document.createElement('div'))
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

describe('the card', () => {
  const card = (data = list(), limited = false) => <RestoreTestsCard data={data} limited={limited} onTest={() => said.push(['test'])} />

  it('says whether tests run by themselves, and leads to the switch', async () => {
    await show(card())
    expect(text()).toContain('No backup is tested by itself yet')
    expect(document.querySelector('a[href="#/checks"]')).toBeTruthy()
    const job = { id: 'mine', name: 'My tests', enabled: true, stages: [{ name: 's', steps: [{ action: 'restore-test' }] }], triggers: { schedules: ['0 3 * * *'], api: false } }
    calls.jobDefs = async () => ({ jobs: [{ job }, { job: { ...job, id: 'off', name: 'Other', enabled: false } }], broken: {} })
    await act(async () => root.unmount())
    root = createRoot(box)
    await show(card())
    expect(text()).toContain('My tests daily at 03:00')
    expect(text()).not.toContain('Other')
  })

  it('gives the command while the network is missing, and starts nothing', async () => {
    await show(card(list({ network: 'the bridge vmbrtest does not exist', command: 'bash <<X' })))
    expect(text()).toContain('No test can run yet: the bridge vmbrtest does not exist')
    expect(button('Test a backup…')).toBeUndefined()
    await click('Copy the command')
    expect(copied).toEqual(['bash <<X'])
  })

  it('has no schedule for an account limited to some machines', async () => {
    await show(card(list(), true))
    expect(document.querySelector('a[href="#/checks"]')).toBeNull()
    expect(text()).toContain('passed')
    expect(text()).toContain('1m 35s')
  })
})

it('starts a test with the options that were chosen', async () => {
  await show(<TestDialog machines={['db', 'web01']} machine="web01" onClose={() => {}} />)
  await set(document.querySelectorAll('select')[1], '30')
  await click('Start the test')
  expect(said).toEqual([['startJob', 'restore-test', 'web01', { hold_min: 30 }]])
})

describe('the report', () => {
  it('shows checks, what is missing and copies the text', async () => {
    calls.restoreTest = async () => report({ result: 'partial', missing_disks: ['scsi1 (500G)'] })
    await show(<RestoreReport id="a1" />)
    expect(text()).toContain('passed, with gaps')
    expect(text()).toContain('scsi1 (500G)')
    expect(text()).toContain('not checked')
    expect(button('Delete the copy now')).toBeUndefined()
    await click('Copy as Markdown')
    expect(copied).toEqual(['# Report'])
  })

  it('asks a kept copy, takes a note and deletes the copy', async () => {
    calls.restoreTest = async () => report({ state: 'held', hold_until: NOW + 900 })
    calls.lookAtCopy = async (...a) => { said.push(['look', ...a]); return { what: 'files', text: 'index.html' } }
    await show(<RestoreReport id="a1" />)
    await set(document.querySelector('select')!, 'files')
    expect(button('Show')!.disabled).toBe(true)
    await set(document.querySelector<HTMLInputElement>('.look-form input')!, '/srv')
    await click('Show')
    expect(text()).toContain('index.html')
    await set(document.querySelector('textarea')!, ' looks good ')
    await click('Add')
    await click('Delete the copy now')
    expect(said).toEqual([['look', 'a1', { what: 'files', name: '/srv' }], ['addRestoreNote', 'a1', 'looks good'], ['finishRestoreTest', 'a1']])
  })

  it('offers a reader nothing to change', async () => {
    calls.restoreTest = async () => report({ state: 'held', hold_until: NOW + 900 })
    await show(<RestoreReport id="a1" />, { role: 'viewer', scope: 'read', admin: false })
    expect(button('Delete the copy now')).toBeUndefined()
    expect(document.querySelector('textarea, .look-form')).toBeNull()
  })
})
