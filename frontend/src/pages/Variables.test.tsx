import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { VarInput, VarSource } from '../types'
import Variables from './Variables'

const calls = vi.hoisted(() => ({ variables: vi.fn() }))
vi.mock('../api', () => ({ api: calls }))

const input = (key: string, source: VarSource): VarInput => ({
  key, label: key, type: 'string', required: false, help: '', expr: `{{ inputs.${key} }}`, secret: false, value: source, source, missing: false,
} as VarInput)
let root: Root
let box: HTMLElement

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('keeps the values of an app when only those set somewhere are shown', async () => {
  const module = { module: 'compose-app', name: 'Compose', category: '', icon: '', exists: true, errors: [], vault_refs: [] }
  calls.variables.mockResolvedValue({ settings: [], facts: [], context: [], baseline: { enabled: true, exclude: [], modules: [] }, machines: [{
    name: 'web01', description: '', baseline: true, baseline_note: '', warnings: [], vm: [],
    modules: [{ ...module, origin: 'app:notes', inputs: [input('by_app', 'app'), input('by_machine', 'machine'), input('by_default', 'default'), input('nobody', 'unset')] }],
  }] })
  await act(async () => root.render(<Variables view="all" />))
  const shown = () => ['by_app', 'by_machine', 'by_default', 'nobody'].filter((k) => box.querySelector('table')!.textContent!.includes(`inputs.${k} `))
  expect(shown()).toHaveLength(4)
  await act(async () => box.querySelector<HTMLInputElement>('input[type=checkbox]')!.click())
  expect(shown()).toEqual(['by_app', 'by_machine'])
})

it('lists the machines closed, the one that misses a value first', async () => {
  const one = (name: string, missing: boolean) => ({ name, description: '', baseline: true, baseline_note: '', warnings: [], vm: [],
    modules: [{ module: 'docker', name: 'Docker', category: '', icon: '', exists: true, errors: [], vault_refs: [], origin: 'machine', inputs: [{ ...input('port', 'unset'), missing }] }] })
  calls.variables.mockResolvedValue({ settings: [], facts: [], context: [], baseline: { enabled: true, exclude: [], modules: [] }, machines: [one('calm', false), one('lacks', true)] })
  await act(async () => root.render(<Variables />))
  expect([...box.querySelectorAll('.var-machine h2')].map((h) => h.textContent)).toEqual(['lacks', 'calm'])
  expect(box.querySelector('.var-machine')!.textContent).toContain('1 missing')
  expect(box.querySelector('.var-block')).toBeNull()
})
