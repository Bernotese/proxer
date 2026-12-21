import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MeContext, useRole } from '../me'
import type { Me } from '../types'
import { MachineGroups } from './MachineGroups'

const calls = vi.hoisted(() => ({ groups: vi.fn(), save: vi.fn(), limit: vi.fn() }))
vi.mock('../api', () => ({ api: {
  machineGroups: calls.groups, saveMachineGroup: calls.save, limitMachines: calls.limit,
  machines: () => Promise.resolve([{ name: 'test01', kind: 'vm' }, { name: 'prod01', kind: 'vm' }]),
  envSubjects: () => Promise.resolve({ users: [{ name: 'admin', role: 'admin' }, { name: 'olga', role: 'operator' }], roles: [], tokens: [{ name: 'ci', scope: 'write' }] }),
} }))
let root: Root
let box: HTMLElement
const button = (text: string) => [...document.querySelectorAll('button')].find((b) => b.textContent === text)!

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.clearAllMocks()
  box = document.createElement('div')
  box.id = 'overlays'
  document.body.append(box)
  root = createRoot(box.appendChild(document.createElement('div')))
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('saves a group with the picked machines and separate rights', async () => {
  const group = { id: 'test', name: 'Test', machines: ['test01'], access: [{ subject: 'user:olga', rights: ['read'] }] }
  calls.groups.mockResolvedValue({ limited: ['user:olga'], groups: [group] })
  calls.save.mockResolvedValue({ limited: ['user:olga'], groups: [group] })
  await act(async () => root.render(<MachineGroups />))
  await act(async () => button('Edit').click())
  const options = [...document.querySelectorAll('option')].map((o) => o.textContent)
  expect(options).toContain('token ci')
  expect(options).not.toContain('admin')
  await act(async () => document.querySelector<HTMLInputElement>('[aria-label="olga: run"]')!.click())
  await act(async () => button('Save').click())
  expect(calls.save).toHaveBeenCalledWith({ ...group, access: [{ subject: 'user:olga', rights: ['read', 'run'] }] })
})

it('answers per machine for a limited account', async () => {
  const me: Me = { kind: 'user', name: 'olga', role: 'operator', scope: 'write', admin: false, machines: { test01: ['read', 'run'], test02: ['read'] } }
  let r: ReturnType<typeof useRole> | undefined
  const Probe = () => { r = useRole(); return null }
  const as = (m: Me) => act(async () => root.render(<MeContext.Provider value={m}><Probe /></MeContext.Provider>))
  await as(me)
  expect([r!.canWrite, r!.can('test01'), r!.can('test01', 'delete'), r!.can('test02'), r!.can('prod01'), r!.can(undefined)]).toEqual([false, true, false, false, false, false])
  expect([r!.canOn(['test01']), r!.canOn(['test01', 'test02']), r!.canOn(null), r!.canOn([])]).toEqual([true, false, false, false])
  await as({ ...me, scope: 'read' })
  expect(r!.can('test01')).toBe(false)
  await as({ ...me, machines: null })
  expect([r!.canWrite, r!.can('prod01'), r!.can(undefined), r!.canOn(null)]).toEqual([true, true, true, true])
})
