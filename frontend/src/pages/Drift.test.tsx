import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { DriftItem } from '../types'
import Drift from './Drift'

const calls = vi.hoisted(() => ({ drift: vi.fn(), machines: vi.fn(), deletions: () => Promise.resolve([]) }))
vi.mock('../api', () => ({ api: calls }))
vi.mock('../components/GoodToKnow', () => ({ default: () => null }))
vi.mock('../me', () => ({ useRole: () => ({ can: () => true, canWrite: true, admin: true, limited: false }) }))

const item = (field: string, spec_field: string): DriftItem => ({ level: 'infra', vm: 'web01', kind: 'update', field, spec_field, current: 'a', desired: 'b', note: '' })
let root: Root
let box: HTMLElement

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('offers Adopt only for what can be adopted, and says what to do about the rest', async () => {
  calls.machines.mockResolvedValue([])
  calls.drift.mockResolvedValue({ checked: 1, ok: false, items: [item('cores', 'cores'), item('sshkeys', 'ssh_keys'), item('name', 'name')] })
  await act(async () => root.render(<Drift />))
  const rows = [...box.querySelectorAll('tbody tr')]
  const adopt = rows.map((r) => [...r.querySelectorAll('button')].some((b) => b.textContent === 'Adopt'))
  expect(adopt).toEqual([true, false, false])
  expect(rows[1].textContent).toContain('SSH public keys')
  expect(rows[2].textContent).toContain('rename the machine')
})

it('sorts by machine, filters by where it differs, and shows the diff of a file only when it is opened', async () => {
  calls.machines.mockResolvedValue([])
  const soft = { ...item('x', ''), level: 'guest', vm: 'db01', kind: 'drift', module: 'journald', step: 'Settings', current: null, desired: null, note: 'content differs\n--- a\n+++ b\n@@ -1 +1 @@\n-old\n+new' } as unknown as DriftItem
  calls.drift.mockResolvedValue({ checked: 1, ok: false, items: [item('cores', 'cores'), soft] })
  await act(async () => root.render(<Drift />))
  const names = () => [...box.querySelectorAll('tbody tr')].map((r) => r.querySelector('td')!.textContent)
  expect(names()).toEqual(['db01', 'web01'])
  const diff = box.querySelector<HTMLDetailsElement>('tbody details')!
  expect(diff.open).toBe(false)
  expect(diff.textContent).toContain('+new')
  expect(diff.previousElementSibling!.textContent).toBe('content differs')
  await act(async () => [...box.querySelectorAll<HTMLButtonElement>('.fact-switch')].find((b) => b.textContent!.includes('on Proxmox'))!.click())
  expect(names()).toEqual(['web01'])
})
