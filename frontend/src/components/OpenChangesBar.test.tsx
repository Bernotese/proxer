import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '../api'
import { MeContext } from '../me'
import { changeText, loadOpenChanges, setOpenChanges, useOpenChangesWatch } from '../openChanges'
import { noteSave } from '../saveState'
import type { Me, OpenChanges, OpenMachine } from '../types'
import OpenChangesBar from './OpenChangesBar'

const viewer: Me = { kind: 'user', name: 'guest', role: 'viewer', scope: 'read', admin: false }
const cores: OpenMachine = { name: 'web-01', kind: 'changed', type: 'vm', changes: [{ area: 'proxmox', field: 'cores', from: 2, to: 4 }] }
const fresh = (name: string): OpenMachine => ({ name, kind: 'new', type: 'vm', changes: [] })
const of = (...machines: OpenMachine[]): OpenChanges => ({ count: machines.reduce((n, m) => n + (m.changes.length || 1), 0), machines })

let root: Root
let box: HTMLElement
const render = (route: string[] = ['machines'], me: Me | null = null) =>
  act(async () => root.render(<MeContext.Provider value={me}><OpenChangesBar route={route} /></MeContext.Provider>))
const press = () => act(async () => box.querySelector('button')!.click())

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  setOpenChanges(null)
  box = document.createElement('div')
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); setOpenChanges(null); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('is not there while nothing is open, while that is not known, and on the rollout page', async () => {
  await render()
  expect(box.textContent).toBe('')
  await act(async () => setOpenChanges(of()))
  expect(box.textContent).toBe('')
  await act(async () => setOpenChanges(of(cores)))
  expect(box.textContent).not.toBe('')
  await render(['rollout'])
  expect(box.textContent).toBe('')
})

it('says how many changes there are and what they are, and opens the rollout of the only machine', async () => {
  setOpenChanges(of(cores))
  await render()
  expect(box.querySelector('strong')!.textContent).toBe('1 change not rolled out')
  expect(box.querySelector('li')!.textContent).toBe('web-01 CPU cores 2 → 4')
  await press()
  expect(window.location.hash).toBe('#/rollout/web-01')
})

it('opens the rollout of everything for several machines, and for one that left the spec', async () => {
  setOpenChanges(of(cores, fresh('a'), fresh('b'), fresh('c'), fresh('d')))
  await render()
  expect([...box.querySelectorAll('li')].map((x) => x.textContent)).toEqual(['web-01 CPU cores 2 → 4', 'a new', 'b new', 'and 2 more machines'])
  await press()
  expect(window.location.hash).toBe('#/rollout')
  window.location.hash = '#/machines'
  await act(async () => setOpenChanges(of({ ...fresh('old'), kind: 'removed' })))
  await press()
  expect(window.location.hash).toBe('#/rollout')
})

it('stays on the page of the machine it is about, where the preview leaves the changes to it', async () => {
  setOpenChanges(of(cores))
  await render(['vms', 'web-01'])
  expect(box.querySelector('li')!.textContent).toBe('web-01 CPU cores 2 → 4')
})

it('offers a viewer the review only', async () => {
  setOpenChanges(of(cores))
  await render(['machines'], viewer)
  expect(box.querySelector('button')!.textContent).toBe('Review')
})

it('names changes in plain words', () => {
  expect(changeText({ area: 'proxmox', field: 'on_boot', from: true, to: false })).toBe('start on boot On → Off')
  expect(changeText({ area: 'proxmox', field: 'memory_mb', from: 2048, to: 8192 })).toBe('memory 2 → 8 GB')
  expect(changeText({ area: 'proxmox', field: 'networks[0]' })).toBe('network card 1')
  expect(changeText({ area: 'proxmox', field: 'disks[1].size_gb' })).toBe('data disk 2')
  expect(changeText({ area: 'guest', module: 'nginx', what: 'added' })).toBe('add nginx')
  expect(changeText({ area: 'guest', module: 'nginx', what: 'inputs' })).toBe('nginx settings')
})

it('asks again after a save and when a run ends, and forgets the answer when the question fails', async () => {
  const ask = vi.spyOn(api, 'openChanges').mockResolvedValue(of(cores))
  const Watch = ({ runs }: { runs: string }) => { useOpenChangesWatch(runs); return <OpenChangesBar route={[]} /> }
  await act(async () => root.render(<Watch runs="r1" />))
  expect(ask).toHaveBeenCalledTimes(1)
  expect(box.textContent).toContain('1 change not rolled out')
  await act(async () => noteSave(new Headers({ 'X-Proxer-Commit': 'abc1234' })))
  expect(ask).toHaveBeenCalledTimes(2)
  await act(async () => root.render(<Watch runs="" />))
  expect(ask).toHaveBeenCalledTimes(3)
  ask.mockRejectedValue(new Error('down'))
  await act(async () => { await loadOpenChanges() })
  expect(box.textContent).toBe('')
})
