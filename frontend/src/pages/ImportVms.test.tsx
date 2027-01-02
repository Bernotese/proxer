import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { ImportCandidate } from '../types'
import ImportVms from './ImportVms'

const api = vi.hoisted(() => ({ importCandidates: vi.fn() }))
vi.mock('../api', () => ({ api }))
vi.mock('../me', () => ({ useRole: () => ({ can: () => true, canWrite: true, admin: true, role: 'admin' }) }))

const row = (vmid: number, name: string, more: Partial<ImportCandidate> = {}): ImportCandidate =>
  ({ vmid, name, node: 'pve', type: 'qemu', status: 'running', tags: [], tagged: false, cores: 2, memory_mb: 2048, managed_by: null, importable: true, reason: '', ...more })
let root: Root, box: HTMLElement
beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); box = document.body.appendChild(document.createElement('div')); root = createRoot(box) })
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('shows what can be imported, and why something cannot, and folds what Proxer has already', async () => {
  api.importCandidates.mockResolvedValue({ vms: [row(101, 'web01', { managed_by: 'web01', importable: false, reason: 'in the spec' }), row(120, 'media'), row(121, 'odd', { importable: false, reason: 'a template' })] })
  await act(async () => root.render(<ImportVms />))
  const ids = () => [...box.querySelectorAll('tbody td.mono')].map((c) => c.textContent).filter((t) => /^\d+$/.test(t!))
  expect(ids()).toEqual(['120', '121'])
  expect(box.textContent).toContain('1 to import')
  const fold = box.querySelector<HTMLButtonElement>('.fold-row button')!
  expect(fold.textContent).toContain('1 in Proxer already')
  await act(async () => fold.click())
  expect(ids()).toEqual(['120', '121', '101'])
})
