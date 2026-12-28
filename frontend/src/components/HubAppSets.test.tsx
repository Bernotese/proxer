// @vitest-environment happy-dom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { HubAppSet, HubAppSetPreview } from '../types'
import { HubAppSets } from './HubAppSets'

const calls = vi.hoisted(() => ({ integrationTypes: vi.fn(async () => [] as unknown[]), hubAppSet: vi.fn(), hubInstallAppSet: vi.fn() }))
vi.mock('../api', async (load) => ({ ...(await load<object>()), api: calls }))
vi.mock('../me', () => ({ useRole: () => ({ canWrite: true, role: 'admin' }) }))

const notes: HubAppSet = {
  id: 'notes', name: 'Notes', description: 'Keeps notes.', category: 'Documents', icon: '', homepage: '', min_proxer: '0.14.0',
  modules: ['docker', 'compose-app'], images: ['notes:1.0'], latest: '1.1.0', versions: ['1.1.0', '1.0.0'], compatible: true,
  source: 'x', installed: [{ version: '1.0.0', state: 'hub' }], update: '1.1.0',
}
const preview: HubAppSetPreview = {
  id: 'notes', version: '1.1.0', source: 'x', installed: null, compared_with: '1.0.0', files: [],
  set: { name: 'Notes', description: 'Keeps notes.', notes: '', ask: { port: { label: 'Port', help: '', type: 'int' } }, needs: { database: { engine: ['postgresql'], options: ['bundled', 'existing'] } } },
  texts: { 'set.yaml': 'id: notes', 'README.md': '# Notes' }, modules: [{ id: 'docker', installed: true, in_hub: true }],
  services: [{ module: 'compose-app@notes', service: 'web', image: 'notes:1.0', ports: [], risks: ['controls Docker itself'] }],
}
let root: Root
const button = (label: string) => [...document.querySelectorAll('button')].find((b) => b.textContent === label)!
beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  document.body.innerHTML = '<div id="r"></div>'
  root = createRoot(document.getElementById('r')!)
  calls.hubAppSet.mockResolvedValue(preview)
  calls.hubInstallAppSet.mockResolvedValue({ id: 'notes', version: '1.1.0', commit: 'abc' })
})
afterEach(() => act(async () => root.unmount()))

it('shows containers, risks and questions before a new version goes in next to the old one', async () => {
  const done = vi.fn()
  await act(async () => root.render(<HubAppSets sets={[notes]} query="" onDone={done} />))
  expect(document.body.textContent).toContain('update 1.1.0')
  await act(async () => button('Look at 1.1.0').click())
  for (const part of ['notes:1.0', 'controls Docker itself', 'Port', 'on a server you have already', 'set.yaml']) expect(document.body.textContent).toContain(part)
  await act(async () => button('Install 1.1.0').click())
  expect(calls.hubInstallAppSet).toHaveBeenCalledWith('notes', '1.1.0', false)
  expect(done).toHaveBeenCalledWith('App set Notes 1.1.0 is in the workspace.')
})

it('is searched with the hub and gone when nothing matches', async () => {
  await act(async () => root.render(<HubAppSets sets={[notes]} query="docum" onDone={() => {}} />))
  expect(document.querySelectorAll('.hub-app-set')).toHaveLength(1)
  await act(async () => root.render(<HubAppSets sets={[notes]} query="nginx" onDone={() => {}} />))
  expect(document.querySelectorAll('.hub-app-set')).toHaveLength(0)
})
