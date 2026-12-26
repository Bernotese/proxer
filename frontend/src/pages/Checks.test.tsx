import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { forget } from '../answers'
import { MeContext } from '../me'
import type { CheckRow, JobDef, Me } from '../types'
import Checks, { everyText } from './Checks'

const api = vi.hoisted(() => ({ checks: vi.fn(), settings: vi.fn(), saveSettings: vi.fn(), jobDef: vi.fn(), saveJobDef: vi.fn() }))
vi.mock('../api', () => ({ api }))

const row = (id: string, more: Partial<CheckRow> = {}): CheckRow => ({
  id, title: `Title ${id}`, text: '', href: '#/drift', on: false, automatic: false, setting: null, jobs: [], actions: ['vm-backup'], next: null, last: null, result: null, events: [], channels: [], ...more,
})
const drift = row('drift', { on: true, setting: { key: 'drift_interval_min', value: 45, unit: 'minutes', max: 10080 }, channels: ['phone'],
  last: { at: Date.now() / 1000 - 120, run: 'r1', status: 'succeeded' }, result: { state: 'warn', text: '2 differences on 1 machine' } })
const backups = row('backups', { on: true, jobs: [{ id: 'nightly', name: 'Nightly', enabled: true, schedules: ['0 3 * * *'], also: ['upgrade'] }], last: { at: 1, run: 'r2', status: 'failed' } })

let root: Root, box: HTMLElement
const show = async (rows: CheckRow[], role = 'admin') => {
  api.checks.mockResolvedValue({ checks: rows })
  const me = { kind: 'user', name: 'x', role, scope: role === 'viewer' ? 'read' : role, admin: role === 'admin' } as Me
  await act(async () => root.render(<MeContext.Provider value={me}><Checks /></MeContext.Provider>))
}
const line = (n: number) => box.querySelectorAll('tbody tr')[n]

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  forget()
  for (const f of Object.values(api)) f.mockReset()
  api.saveSettings.mockResolvedValue({}); api.saveJobDef.mockResolvedValue({})
  box = document.body.appendChild(document.createElement('div')); root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('names an interval in words', () => {
  expect([everyText(0, 'hours'), everyText(45, 'minutes'), everyText(60, 'minutes'), everyText(6, 'hours'), everyText(24, 'hours'), everyText(168, 'hours'), everyText(48, 'hours')])
    .toEqual(['off', 'every 45 minutes', 'every hour', 'every 6 hours', 'every day', 'every week', 'every 2 days'])
})

it('changes an interval in the settings, on top of what is stored there', async () => {
  await show([drift])
  expect(line(0).textContent).toContain('2 differences on 1 machine')
  expect(line(0).textContent).toContain('phone')
  expect(line(0).querySelector('a[href="#/jobs/r1"]')).toBeTruthy()
  const select = line(0).querySelector('select')!
  expect(select.value).toBe('45')  // a value that is no choice of the list stays as it is
  api.settings.mockResolvedValue({ drift_interval_min: 45, default_node: 'pve-07' })
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(select, '0')
    select.dispatchEvent(new Event('change', { bubbles: true }))
  })
  expect(api.saveSettings).toHaveBeenCalledWith({ drift_interval_min: 0, default_node: 'pve-07' })
  expect(box.querySelector('[role=status]')!.textContent).toContain('saved')
})

it('switches a job on and off and says what else it does', async () => {
  await show([backups])
  expect(line(0).textContent).toContain('which also does upgrade')
  expect(line(0).textContent).toContain('the last run failed')
  expect(line(0).textContent).toContain('nobody')
  const step = (action: string) => ({ steps: [{ action }] })
  const job = { id: 'nightly', enabled: true, stages: [step('vm-backup'), step('upgrade')], triggers: { schedules: ['0 3 * * *'] } }
  // not the job the row shows any more: nothing is saved
  for (const other of [{ ...job, stages: [step('upgrade')] }, { ...job, stages: [step('vm-backup')] }, { ...job, triggers: { schedules: [] } }]) {
    api.jobDef.mockResolvedValue({ job: other })
    await act(async () => line(0).querySelector('input')!.click())
    expect(box.querySelector('[role=alert]')!.textContent).toContain('changed meanwhile')
  }
  expect(api.saveJobDef).not.toHaveBeenCalled()
  api.jobDef.mockResolvedValue({ job })
  await act(async () => line(0).querySelector('input')!.click())
  expect(api.saveJobDef).toHaveBeenCalledWith({ ...job, enabled: false })
})

it('creates the job of a check that has none, and leads to the setup of backups', async () => {
  await show([row('space'), row('restore-tests'), row('backups', { href: '#/backups' })])
  const on = [...box.querySelectorAll('button')].filter((b) => b.textContent === 'Switch on')
  expect(on).toHaveLength(2)
  await act(async () => on[0].click())
  await act(async () => on[1].click())
  const [space, restore] = api.saveJobDef.mock.calls as [JobDef, boolean][]
  expect(space).toMatchObject([{ id: 'disk-space', triggers: { schedules: ['0 * * * *'] }, stages: [{ steps: [{ action: 'space-check', options: { max_used: 85 } }] }] }, true])
  expect(restore).toMatchObject([{ id: 'restore-test', triggers: { schedules: ['0 4 * * 0'] }, stages: [{ steps: [{ action: 'restore-test', options: { count: 2 } }] }] }, true])
  expect(line(2).querySelector('a[href="#/backups"]')).toBeTruthy()
})

it('says what is automatic, and shows a viewer no switch that works', async () => {
  await show([drift, backups, row('certificates', { automatic: true }), row('space')], 'viewer')
  expect(line(2).textContent).toContain('automatic, once there is a certificate')
  expect(box.querySelector('select')).toBeNull()
  expect(line(0).textContent).toContain('every 45 minutes')
  expect(line(1).querySelector('input')!.disabled).toBe(true)
  expect(box.querySelector('button')).toBeNull()
})

it('shows why a change was not saved', async () => {
  await show([row('space')])
  api.saveJobDef.mockRejectedValue(new Error("a job with the id 'disk-space' already exists"))
  await act(async () => box.querySelector('button')!.click())
  expect(box.querySelector('[role=alert]')!.textContent).toContain('already exists')
})

it('takes an interval that is not in the list', async () => {
  await show([row('drift', { setting: { key: 'drift_interval_min', value: 0, unit: 'minutes', max: 10080 } })])
  api.settings.mockResolvedValue({ drift_interval_min: 0 })
  const put = (el: HTMLElement, value: string, kind: string) => act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')!.set!.call(el, value)
    el.dispatchEvent(new Event(kind, { bubbles: true }))
  })
  await put(line(0).querySelector('select')!, 'own', 'change')
  await put(line(0).querySelector('input')!, '45', 'input')
  await act(async () => [...box.querySelectorAll('button')].find((b) => b.textContent === 'Save')!.click())
  expect(api.saveSettings).toHaveBeenCalledWith({ drift_interval_min: 45 })
  expect(line(0).querySelector('select')).toBeTruthy()
})

it('forgets that the list did not load once it does', async () => {
  vi.useFakeTimers()
  try {
    await show([row('space')])
    api.checks.mockRejectedValueOnce(new Error('no connection'))
    await act(async () => { await vi.advanceTimersByTimeAsync(15000) })
    expect(box.querySelector('[role=alert]')!.textContent).toContain('no connection')
    await act(async () => { await vi.advanceTimersByTimeAsync(15000) })
    expect(box.querySelector('[role=alert]')).toBeNull()
  } finally { vi.useRealTimers() }
})
