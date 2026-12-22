import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import CodeBrowser from './CodeBrowser'
import Variables from './Variables'

const input = (key: string, source: string) => ({ key, label: key, type: 'string', required: false, secret: false, set: true, value: `${key}-value`, default: '', source, expr: `{{ inputs.${key} }}`, help: '', missing: false, templated: false, stored: null, vault_entry: null })
const machine = (name: string, key: string, source: string) => ({ name, description: '', baseline: true, baseline_note: '', warnings: [], vm: [],
  modules: [{ module: 'web', name: 'Web', category: 'web', icon: '', errors: [], vault_refs: [], origin: 'machine', overrides_baseline: false, inputs: [input(key, source)] }] })
vi.mock('../api', () => ({ api: {
  variables: () => Promise.resolve({ settings: [], context: [], facts: [], baseline: { modules: [] }, machines: [machine('db-01', 'port', 'machine'), machine('web-01', 'domain', 'default')] }),
  files: () => Promise.resolve(['proxer.yaml', 'vms/db-01.yaml', 'vms/web-01.yaml']),
  file: (f: string) => Promise.resolve({ content: `# ${f}` }),
} }))

let root: Root, host: HTMLElement
beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); host = document.createElement('div'); document.body.append(host); root = createRoot(host) })
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals() })
const type = (el: HTMLInputElement, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event('input', { bubbles: true }))
})

describe('Variables by machine', () => {
  it('starts with closed machines, and a search opens what it finds', async () => {
    await act(async () => root.render(<Variables />))
    expect(host.querySelectorAll('.var-machine')).toHaveLength(2)
    expect(host.querySelector('.var-table')).toBeNull()
    expect(host.textContent).toContain('1 set here')
    const toggle = host.querySelector<HTMLButtonElement>('[aria-label="Values of db-01"]')!
    await act(async () => toggle.click())
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    expect(host.textContent).toContain('port-value')
    await type(host.querySelector<HTMLInputElement>('.search')!, 'domain')
    expect([...host.querySelectorAll('.var-machine h3')].map((h) => h.textContent)).toEqual(['web-01'])
    expect(host.textContent).toContain('domain-value')
  })
})

describe('Code', () => {
  it('finds a file by a part of its path', async () => {
    await act(async () => root.render(<CodeBrowser initial="" />))
    await type(host.querySelector<HTMLInputElement>('.search')!, 'VMS/db')
    expect([...host.querySelectorAll('.tree-file')].map((b) => b.textContent?.trim())).toEqual(['db-01.yaml'])
  })
})
