import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { planText, storeState } from '../onepassword'
import type { OnePasswordStatus } from '../types'
import { AgentSecrets, OnePasswordCard } from './OnePassword'

const OFF = { on: false, mode: null, vault: null, shared: null, entries: 3, sharing: { owners: {}, envs: {} } } as unknown as OnePasswordStatus
const ON = { ...OFF, on: true, mode: 'two', vault: { id: 'v1', title: 'Main' }, shared: { id: 'v2', title: 'Agents' }, pending: 0, waiting_deletes: 0,
  last_sync: '2027-01-01T00:00:00Z', missing: [], failed: [], ignored: [], sharing: { owners: { web01: true }, envs: {} } } as unknown as OnePasswordStatus
const calls = vi.hoisted(() => ({ list: [] as unknown[][], status: null as unknown, yes: true }))
vi.mock('../me', () => ({ useMe: () => ({ admin: true }) }))
vi.mock('./Confirm', () => ({ ask: () => Promise.resolve(calls.yes) }))
vi.mock('../api', () => ({ api: {
  onepassword: () => Promise.resolve(calls.status),
  checkOnePassword: (t: string | null) => { calls.list.push(['check', t]); return Promise.resolve({ vaults: [{ id: 'v1', title: 'Main', items: 0 }, { id: 'v2', title: 'Agents', items: 2 }] }) },
  connectOnePassword: (b: unknown) => { calls.list.push(['connect', b]); return Promise.resolve(calls.status) },
  resolveOnePassword: (n: string, a: string) => { calls.list.push(['resolve', n, a]); return Promise.resolve(calls.status) },
  onePasswordLooks: () => Promise.resolve({ items: [
    { name: 'web/one', title: 'web/one', new_title: 'Shop – Admin', type: 'Password', new_type: 'Login', fields: [{ label: 'username', value: 'admin' }], new_item: true, note: '' },
    { name: 'web/two', title: 'web/two', new_title: 'Web – Two', type: 'SecureNote', new_type: 'SecureNote', fields: [], new_item: false, note: 'A remark' }] }),
  tidyOnePassword: (n: string[]) => { calls.list.push(['tidy', n]); return Promise.resolve(calls.status) },
  shareSecrets: (...a: unknown[]) => { calls.list.push(['share', ...a]); return Promise.resolve(calls.status) },
} }))

let root: Root, host: HTMLElement
const button = (text: string) => Array.from(host.querySelectorAll('button')).find((b) => b.textContent === text)!
const show = (el: React.ReactNode) => act(async () => root.render(el))
const type = (el: HTMLInputElement | HTMLSelectElement, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }))
})

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  Object.assign(calls, { list: [], status: ON, yes: true })
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(async () => { await act(async () => root.unmount()); host.remove() })

describe('1Password', () => {
  it('is set up with two different vaults', async () => {
    const got = vi.fn()
    await show(<OnePasswordCard status={OFF} onStatus={got} />)
    await act(async () => button('Set up').click())
    expect(button('Connect').disabled).toBe(true)
    await type(host.querySelector('input[type=password]')!, ' ops_x ')
    await act(async () => button('Connect').click())
    expect(calls.list).toEqual([['check', 'ops_x']])
    await act(async () => host.querySelectorAll<HTMLInputElement>('input[type=radio]')[1].click())
    await type(host.querySelectorAll('select')[0], 'v1')
    expect(button('Move the secrets to 1Password').disabled).toBe(true)  // the second one is not chosen
    expect(Array.from(host.querySelectorAll('select')[1].options).map((o) => o.value)).toEqual(['', 'v2'])
    await type(host.querySelectorAll('select')[1], 'v2')
    await act(async () => button('Move the secrets to 1Password').click())
    expect(calls.list[1]).toEqual(['connect', { token: 'ops_x', vault: 'v1', shared: 'v2' }])
    expect(got).toHaveBeenCalledWith(ON)
  })

  it('lists what 1Password does not let go, apart from what is not written yet', async () => {
    const left = { ...ON, leftover: [{ title: 'Shop – Admin', vault: 'Main', why: 'a reason' }], waiting_deletes: 2 }
    await show(<OnePasswordCard status={left} onStatus={vi.fn()} />)
    expect(storeState(left)).toEqual({ tone: 'warn', label: 'needs a look' })
    expect(host.textContent).toContain('Not written yetnothing')
    expect(host.textContent).toContain('Old items to remove2')
    expect(host.textContent).toContain('Shop – Admin in Main: a reason')
  })

  it('asks before a secret that is gone there goes here too', async () => {
    await show(<OnePasswordCard status={{ ...ON, missing: ['db/main'] }} onStatus={() => {}} />)
    calls.yes = false
    await act(async () => button('Delete here too').click())
    expect(calls.list).toEqual([])
    await act(async () => button('Put back').click())
    expect(calls.list).toEqual([['resolve', 'db/main', 'restore']])
  })

  it('changes only the chosen items, after showing them', async () => {
    const got = vi.fn()
    await show(<OnePasswordCard status={{ ...ON, tidy: { old: 2, waiting: 0, failed: [] } }} onStatus={got} />)
    expect(host.textContent).toContain('2 items still have the internal name')
    await act(async () => button('Show what would change').click())
    expect(calls.list).toEqual([])
    for (const text of ['Shop – Admin', 'Login · new item', 'Secure note', 'A remark', 'username admin']) expect(host.textContent).toContain(text)
    await act(async () => host.querySelector<HTMLInputElement>('input[aria-label="web/two"]')!.click())
    await act(async () => button('Change 1 item').click())
    expect(calls.list).toEqual([['tidy', ['web/one']]])
    expect(got).toHaveBeenCalledWith(ON)
    await show(<OnePasswordCard status={{ ...ON, tidy: { old: 1, waiting: 1, failed: [] } }} onStatus={got} />)
    expect(host.textContent).toContain('One item is being changed')
    expect(storeState({ ...ON, tidy: { old: 1, waiting: 1, failed: [] } })).toEqual({ tone: 'busy', label: 'changing 1 item' })
  })

  it('offers sharing only where there are two vaults', async () => {
    await show(<AgentSecrets owner="web01" what="the secrets of this machine" />)
    const box = host.querySelector<HTMLInputElement>('input[type=checkbox]')!
    expect(box.checked).toBe(true)
    await act(async () => box.click())
    expect(calls.list).toEqual([['share', 'owner', 'web01', false]])
    calls.status = { ...ON, mode: 'one', shared: null }
    await show(<AgentSecrets key="again" owner="web01" what="the secrets of this machine" />)
    expect(host.textContent).toBe('')
  })

  it('says how it is and what a choice does', () => {
    expect(storeState(OFF).label).toBe('off')
    expect(storeState(ON)).toEqual({ tone: 'ok', label: 'in step' })
    expect(storeState({ ...ON, pending: 1 }).label).toBe('2 of 3 secrets transferred')
    expect(storeState({ ...ON, missing: ['a'] }).tone).toBe('warn')
    expect(planText(OFF, { title: 'Main', items: 0 }, null)).toHaveLength(1)
    expect(planText(OFF, { title: 'Main', items: 0 }, { title: 'Agents', items: 2 })[1]).toContain('“Agents” holds 2 items already')
    expect(planText(ON, { title: 'Main', items: 9 }, null)).toHaveLength(1)  // the vault in use: its items are the secrets
  })
})
