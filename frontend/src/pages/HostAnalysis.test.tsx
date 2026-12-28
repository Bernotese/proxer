import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { HostAnalysis as Analysis, Module } from '../types'
import HostAnalysis from './HostAnalysis'
import { composePreview, workspaceModule } from './hubFixtures'

const calls = vi.hoisted(() => ({
  integrationTypes: vi.fn(async () => [] as unknown[]), hostAnalysis: vi.fn(), modules: vi.fn(), hub: vi.fn(), hubModule: vi.fn(), hubInstall: vi.fn(), importHostApps: vi.fn(),
}))
vi.mock('../api', () => {
  class ApiError extends Error {
    status: number
    constructor(message: string, status: number) { super(message); this.status = status }
  }
  return { api: calls, ApiError }
})

const ANALYSIS: Analysis = {
  analyzed: 1766230000, by: 'ops', error: null,
  modules: [{ id: 'nginx', name: 'Nginx', packages: ['nginx'], in_spec: false }],
  stacks: [{ name: 'paperless', services: [{ name: 'paperless-web', image: 'paperless:2', state: 'running' }], folder: '/opt/paperless',
    files: ['/opt/paperless/compose.yaml'], env_file: false, importable: true, conflicts: [], module: 'stack-paperless', in_spec: false } as Analysis['stacks'][number]],
  containers: [], ports: [], services: [],
}
const mod = (id: string): Module => workspaceModule(id, id, { state: 'hub', version: '1.0.0', source: null, update: null })

let root: Root
let host: HTMLElement
const show = () => act(async () => root.render(<HostAnalysis name="nas" saved={[]} connected dirty={false} onImported={() => {}} />))
const click = (el: Element | null | undefined) => { if (!el) throw new Error('nothing to click'); return act(async () => { (el as HTMLElement).click() }) }
const button = (label: string | RegExp) => Array.from(document.querySelectorAll<HTMLButtonElement>('button'))
  .find((b) => (typeof label === 'string' ? b.textContent?.trim() === label : label.test(b.textContent ?? '')))
const tick = (name: string) => click(Array.from(document.querySelectorAll('.host-found label')).find((l) => l.textContent?.includes(name))?.querySelector('input'))
const importButton = () => document.querySelector<HTMLButtonElement>('.host-import button')!

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  Object.values(calls).forEach((c) => c.mockReset())
  calls.hostAnalysis.mockResolvedValue(ANALYSIS)
  calls.hub.mockResolvedValue({ sources: [], modules: [], images: [], sets: [], updates: 0 })
  const overlays = document.createElement('div')
  overlays.id = 'overlays'
  host = document.createElement('div')
  document.body.append(host, overlays)
  root = createRoot(host)
})
afterEach(async () => {
  await act(async () => root.unmount())
  document.body.innerHTML = ''
})

describe('import of stacks found on a host', () => {
  it('is locked, with the reason beside the button, while compose-app is not in the workspace', async () => {
    calls.modules.mockResolvedValue([mod('nginx')])
    await show()
    expect(document.querySelector('.needs-module')?.textContent).toContain('The module compose-app is not in the workspace yet.')
    await tick('paperless')
    expect(importButton().textContent).toContain('Import 1 stack')
    expect(importButton().disabled).toBe(true)
    expect(importButton().title).toContain('Install the module compose-app first')
    expect(document.getElementById(importButton().getAttribute('aria-describedby')!)?.textContent).toContain('Stacks cannot be imported yet')
    // modules alone do not need compose-app
    await tick('paperless')
    await tick('Nginx')
    expect(importButton().disabled).toBe(false)
  })

  it('unlocks without a reload once compose-app was installed from the hint', async () => {
    calls.modules.mockResolvedValue([])
    calls.hubModule.mockResolvedValue({ ...composePreview, requires_missing: [] })
    calls.hubInstall.mockResolvedValue({ installed: [{ id: 'compose-app', version: '1.0.0' }], commit: 'abc' })
    await show()
    await tick('paperless')
    expect(importButton().disabled).toBe(true)
    await click(button('Install from the hub…'))
    await click(button('Install 1.0.0'))
    expect(calls.hubInstall).toHaveBeenCalledWith('compose-app', '1.0.0')
    expect(importButton().disabled).toBe(false)
    expect(document.getElementById('import-locked')).toBeNull()
    expect(calls.modules).toHaveBeenCalledTimes(2)  // once by the page, once by the hint: no reload after the install
  })

  it('is open when compose-app is there, and shows the reason when the API refuses the import all the same', async () => {
    calls.modules.mockResolvedValue([mod('compose-app')])
    calls.importHostApps.mockRejectedValue(new Error('The module compose-app is not installed: install it from the hub first.'))
    await show()
    expect(document.querySelector('.needs-module')).toBeNull()
    await tick('paperless')
    expect(importButton().disabled).toBe(false)
    await click(importButton())
    await click(button('Import into the spec'))
    expect(calls.importHostApps).toHaveBeenCalledWith('nas', [], ['paperless'])
    expect(document.querySelector('.modal [role="alert"]')?.textContent).toContain('The module compose-app is not installed')
    expect(button('Import into the spec')?.disabled).toBe(false)
  })

  it('leaves the decision to the API when the module list cannot be read', async () => {
    calls.modules.mockRejectedValue(new Error('offline'))
    await show()
    await tick('paperless')
    expect(importButton().disabled).toBe(false)
  })
})
