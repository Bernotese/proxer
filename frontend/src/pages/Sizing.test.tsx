import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { forget } from '../answers'
import { MeContext } from '../me'
import { area, shares, sumText } from '../sizing'
import type { Me, SizingMachine, SizingReport } from '../types'
import Sizing from './Sizing'

const api = vi.hoisted(() => ({ sizing: vi.fn(), setSizes: vi.fn(), needs: vi.fn() }))
vi.mock('../api', () => ({ api }))

const GB = 1024 ** 3
const machine = (name: string, more: Partial<SizingMachine> = {}): SizingMachine => ({
  name, type: 'vm', node: 'pve', state: 'fits', cores: 6, memory_mb: 12288, suggested: null, reasons: [], days: 30,
  cpu: { mean: 0.1, high: 0.6, busy: 0 }, memory: { mean: 2 * GB, high: 3 * GB, exact: true, days: 30 }, memory_open: false,
  measured: { at: 1, error: null }, problem: null, history: [[0, 0.1, 0.6, 3], [1, null, null, null]], ...more,
})
const big = machine('big', { state: 'smaller', suggested: { cores: 2, memory_mb: 5120 }, reasons: ['Uses 0.6 of its 6 CPU at the most.'] })
const tight = machine('tight', { state: 'larger', cores: 2, memory_mb: 4096, suggested: { cores: null, memory_mb: 6144 } })
const report = (machines: SizingMachine[]): SizingReport => ({
  error: null, window_days: 30, min_days: 7, interval_min: 15, machines, free: { memory_mb: 0, cores: 0 }, more: { memory_mb: 0, cores: 0 } })

let root: Root, box: HTMLElement
const show = async (me: Partial<Me> = {}) => act(async () => root.render(
  <MeContext.Provider value={{ kind: 'user', name: 'x', role: 'admin', scope: 'admin', admin: true, ...me } as Me}><Sizing /></MeContext.Provider>))
const primary = () => box.querySelector<HTMLButtonElement>('button.primary')
const row = (name: string) => [...box.querySelectorAll('tbody tr')].find((r) => r.querySelector('a')!.textContent === name)!

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  forget()
  for (const f of Object.values(api)) f.mockReset()
  api.needs.mockResolvedValue({ features: [] })
  box = document.body.appendChild(document.createElement('div')); root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('takes over what is ticked, and only what the suggestion changes', async () => {
  api.sizing.mockResolvedValue(report([big, tight, machine('calm')]))
  api.setSizes.mockResolvedValue({ changed: ['tight'] })
  await show()
  expect(box.querySelector('.sz-sum')!.textContent).toBe('This frees 7 GB of memory and 4 CPU, and takes 2 GB of memory more.')
  expect(row('tight').textContent).toContain('too small')
  expect(row('calm').textContent).toContain('Fits')
  await act(async () => row('big').querySelector('input')!.click())
  expect(primary()!.textContent).toBe('Take over 1 suggestion')
  await act(async () => primary()!.click())
  expect(api.setSizes).toHaveBeenCalledWith({ tight: { memory_mb: 6144 } })
  expect(box.querySelector('[role="status"]')!.textContent).toContain('Saved for tight')
})

it('says what is not known instead of guessing', async () => {
  api.sizing.mockResolvedValue(report([
    machine('young', { state: 'early', days: 3.4 }),
    machine('cache', { memory: { mean: GB, high: 11 * GB, exact: false, days: 30 }, memory_open: true }),
    machine('off', { state: 'unknown', cpu: null, memory: null, history: [] }),
  ]))
  await show()
  expect(row('young').textContent).toContain('3 of 7 days seen')
  expect(row('cache').textContent).toContain('with the file cache'); expect(row('cache').textContent).toContain('memory not known')
  expect(row('off').textContent).toContain('not known')
  expect(box.textContent).not.toContain('Every machine has the size it needs')
  expect(primary()).toBeNull()
})

it('offers nothing to somebody who only reads', async () => {
  api.sizing.mockResolvedValue(report([big]))
  await show({ role: 'viewer', scope: 'read', admin: false } as Partial<Me>)
  expect(row('big').textContent).toContain('5 GB')
  expect(box.querySelector('input')).toBeNull(); expect(primary()).toBeNull()
})

it('draws gaps where nothing is known', () => {
  expect(shares(big, 'cpu')[0]).toBeCloseTo(0.1); expect(shares(big, 'cpu')[1]).toBeNull()
  expect(shares(big, 'memory')).toEqual([0.25, null])
  expect(area([0.5, null], 10, 20)).toBe('M0.0 20v-10h5.0V20z')
  expect(sumText([])).toBe('')
})

it('folds the machines that fit, and keeps in sight what is not known', async () => {
  api.sizing.mockResolvedValue(report([big, machine('calm'), machine('calm2'), machine('young', { state: 'early', days: 3 })]))
  await show()
  const fold = box.querySelector<HTMLDetailsElement>('details.card-fold')!
  expect(fold.open).toBe(false)
  expect(fold.querySelector('summary')!.textContent).toContain('2 machines')
  expect(fold.contains(row('calm'))).toBe(true)
  expect(fold.contains(row('young'))).toBe(false)
})
