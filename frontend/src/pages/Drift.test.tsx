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
