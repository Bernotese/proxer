// @vitest-environment happy-dom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { RunsMachine, WhatRuns as Report } from '../types'
import WhatRuns from './WhatRuns'

const api = vi.hoisted(() => ({ whatRuns: vi.fn(), backups: vi.fn() }))
const role = vi.hoisted(() => ({ limited: false }))
vi.mock('../api', () => ({ api }))
vi.mock('../me', () => ({ useRole: () => role }))
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })

const job = { kind: 'job', id: 'names', name: 'Names' } as const
const machine = (name: string, more: Partial<RunsMachine> = {}): RunsMachine => ({
  name, kind: 'vm', address: '10.0.0.1', started: true, tags: [], apps: [], modules: [], dns: [], proxy: [], nas: [], jobs: [], ...more,
})
const report: Report = {
  machines: [
    machine('web01', {
      modules: [{ id: 'docker', name: 'Docker', by: { kind: 'baseline', id: '', name: '' } }, { id: 'compose-app@pics', name: 'Compose app', by: { kind: 'app', id: 'pics', name: 'Pictures' } }],
      dns: [{ name: 'a.lab.example', type: 'A', value: '10.0.0.1', by: job }, { name: 'b.lab.example', type: 'CNAME', value: 'a.lab.example', by: job }],
      jobs: [{ id: 'nightly', name: 'Nightly', actions: ['configure', 'updates'], enabled: true, schedules: [] }, { id: 'save', name: 'Save', actions: ['vm-backup'], enabled: false, schedules: ['0 3 * * *'] }],
    }),
    machine('pi', { kind: 'host' }),
  ],
  elsewhere: { dns: [{ name: 'printer.lab.example', type: 'A', value: '10.0.0.9', by: { kind: 'connection', id: 'dns', name: 'DNS' } }], proxy: [], nas: [] },
  unread: [{ id: 'nas', name: 'NAS', error: 'pool missing' }],
}
let root: Root
const row = (name: string) => document.querySelector(`article[aria-label="${name}"]`)
const cell = (name: string, title: string) => [...row(name)!.querySelectorAll('.wr-cell')].find((c) => c.querySelector('h3')!.textContent === title)

beforeEach(async () => {
  role.limited = false
  api.whatRuns.mockResolvedValue(report); api.backups.mockRejectedValue(new Error('offline'))
  const box = document.body.appendChild(document.createElement('div'))
  root = createRoot(box)
  await act(async () => root.render(<WhatRuns />))
})
afterEach(() => { act(() => root.unmount()); document.body.innerHTML = '' })

it('shows each part of a machine with where it comes from', () => {
  const dns = cell('web01', 'DNS records')!
  expect(dns.querySelectorAll('li')).toHaveLength(2)
  expect(dns.querySelectorAll('a[href="#/jobs/def/names"]')).toHaveLength(1)  // said once for both
  expect(cell('web01', 'Software')!.textContent).toBe('SoftwareCompose app: picsapp Pictures1 from the baselineDockerbaseline of every machineapplied by Nightly (without a schedule)')
  expect(cell('web01', 'Backup')!.textContent).toBe('Backupjob Save (switched off)')
  expect(cell('web01', 'Other jobs')!.textContent).toContain('updates')
  expect(cell('web01', 'Proxy hosts')).toBeUndefined()
  expect(cell('pi', 'Backup')).toBeUndefined()  // Proxmox cannot back up hardware
  expect(document.querySelector('[role=alert]')!.textContent).toContain('pool missing')
})

it('finds a machine by anything that is on it', async () => {
  const input = document.querySelector('input')!
  const type = (v: string) => act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, v)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await type('Pictures')
  expect(row('web01')).toBeTruthy(); expect(row('pi')).toBeNull()
  expect(document.body.textContent).not.toContain('printer.lab.example')
  await type('printer')
  expect(row('web01')).toBeNull()
  expect(document.body.textContent).toContain('printer.lab.example')
  await type('nothing like it')
  expect(document.body.textContent).toContain('Nothing here contains')
})

it('does not claim that no job exists when some can be hidden', async () => {
  const m = machine('db01', { modules: [{ id: 'docker', name: 'Docker', by: { kind: 'machine', id: '', name: '' } }] })
  api.whatRuns.mockResolvedValue({ ...report, machines: [m] })
  const show = async () => { await act(async () => root.render(<WhatRuns key={String(role.limited)} />)); return row('db01')!.textContent }
  await act(async () => root.render(null))
  expect(await show()).toContain('No job backs it up')
  role.limited = true
  const text = await show()
  expect(text).toContain('No job you can see backs it up'); expect(text).toContain('by no job you can see')
})

it('has one line for each of many machines, opens one or all, and shows what a search finds', async () => {
  api.whatRuns.mockResolvedValue({ ...report, machines: [...report.machines, machine('m3'), machine('m4')] })
  await act(async () => root.render(<WhatRuns key="many" />))
  expect(row('web01')!.classList.contains('brief')).toBe(true)
  expect(row('web01')!.textContent).toContain('2 DNS records, 2 jobs')
  expect(row('m3')!.textContent).toContain('no modules')
  await act(async () => document.querySelector<HTMLButtonElement>('[aria-label="All about web01"]')!.click())
  expect(cell('web01', 'DNS records')).toBeTruthy()
  expect(row('m3')!.classList.contains('brief')).toBe(true)
  await act(async () => [...document.querySelectorAll('button')].find((b) => b.textContent === 'Open all')!.click())
  expect(document.querySelector('.brief')).toBeNull()
  await act(async () => [...document.querySelectorAll('button')].find((b) => b.textContent === 'Close all')!.click())
  const input = document.querySelector('input')!
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'Pictures'); input.dispatchEvent(new Event('input', { bubbles: true })) })
  expect(cell('web01', 'Software')).toBeTruthy()
})
