import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import MachineOverview from './MachineOverview'

vi.mock('../api', () => ({ api: new Proxy({}, { get: () => () => new Promise(() => {}) }) }))
const changes = vi.hoisted(() => ({ machines: [] as unknown[] }))
vi.mock('../openChanges', () => ({ useOpenChanges: () => changes }))

let root: Root, box: HTMLElement
beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); box = document.body.appendChild(document.createElement('div')); root = createRoot(box) })
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('folds what comes from the baseline, except what is not rolled out yet, and keeps the place in the order', async () => {
  changes.machines = [{ name: 'web', kind: 'changed', changes: [{ area: 'guest', module: 'b2' }] }]
  const modules = [...['b1', 'b2', 'b3', 'b4', 'b5'].map((id) => ({ id, source: 'baseline' })), { id: 'nginx', source: 'machine' }] as never
  await act(async () => root.render(<MachineOverview name="web" kind="vm" modules={modules} users={[]} user="proxer" baseline={null} onModules={() => {}} onUsers={() => {}} />))
  const fold = [...box.querySelectorAll('details')].find((d) => d.textContent!.includes('from the baseline'))!
  expect(fold.querySelector('summary')!.textContent).toBe('4 from the baseline')
  const seen = [...box.querySelectorAll('.mo-order li')].filter((l) => !fold.contains(l)).map((l) => l.querySelector('.mo-no')!.textContent)
  expect(seen).toEqual(['2', '6'])
})
