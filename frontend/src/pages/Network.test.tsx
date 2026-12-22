import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MeContext } from '../me'
import { mapOf } from '../subnets'
import type { DnsItem, IntegrationDetail, Me } from '../types'
import Dns from './Dns'
import { dnsRows, fullName, namesByAddress } from './dnsRows'
import Proxy from './Proxy'

const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', () => ({
  api: new globalThis.Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))

const item = (name: string, status: DnsItem['status'], want: string | null, have: string | null, over: Partial<DnsItem> = {}): DnsItem =>
  ({ name, type: 'A', status, want, want_ttl: null, have, have_ttl: null, owned: status !== 'foreign' && status !== 'conflict', source: 'record', note: '', ...over })
const want = (name: string, value: string, source: string) => ({ name, type: 'A' as const, value, ttl: null, source })
const conn = (id: string, over: Record<string, unknown> = {}) => ({
  id, name: id.toUpperCase(), type: 'pihole', endpoint: 'http://192.0.2.53', credentials: { secret: 'dns/pi' }, tls: { verify: true }, enabled: true, label: 'Pi-hole',
  capabilities: ['dns'], status: { ok: true, message: 'fine', checked: 1 }, config: { zone: 'lab.example', records: [], machines: { enabled: true } }, dns: null, desired: [], owned: [], notes: [], ...over,
}) as unknown as IntegrationDetail
const LAB = conn('lab', {
  config: { zone: 'lab.example', records: [{ name: 'nas', type: 'A', value: '192.0.2.10' }, { name: 'tv', type: 'A', value: '192.0.2.12' }, { name: 'web', type: 'A', value: '192.0.2.99' }] },
  desired: [want('nas.lab.example', '192.0.2.10', 'record'), want('tv.lab.example', '192.0.2.12', 'record'), want('web.lab.example', '192.0.2.99', 'record'), want('db.lab.example', '192.0.2.20', 'vm:db')],
  dns: { checked: 5, mode: 'check', ok: true, error: null, zone: 'lab.example', notes: [], changed: 0, failed: 0, counts: { ok: 1, create: 0, update: 0, conflict: 1, delete: 0, foreign: 1 }, items: [
    item('nas.lab.example', 'conflict', '192.0.2.10', '192.0.2.9'), item('tv.lab.example', 'ok', '192.0.2.11', '192.0.2.11'), item('db.lab.example', 'ok', '192.0.2.20', '192.0.2.20', { source: 'vm:db' }),
    item('gone.lab.example', 'ok', '192.0.2.30', '192.0.2.30'), item('other.lab.example', 'foreign', null, '192.0.2.40')] },
})

let root: Root, box: HTMLElement
const me = (role: string): Me => ({ kind: 'user', name: 'x', role, scope: role === 'viewer' ? 'read' : role, admin: role === 'admin' }) as Me
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
const show = async (el: React.ReactElement, role = 'admin') => { await act(async () => root.render(<MeContext.Provider value={me(role)}>{el}</MeContext.Provider>)); await flush(); await flush() }
const button = (text: string) => [...box.querySelectorAll('button')].find((b) => b.textContent === text)!
const click = async (b: HTMLElement) => { await act(async () => { b.click() }); await flush() }
const row = (name: string) => [...box.querySelectorAll('tbody tr')].find((r) => r.textContent!.includes(name))!
const menu = async (name: string) => { await click(row(name).querySelector<HTMLElement>('.row-menu > button')!); return [...row(name).querySelectorAll<HTMLElement>('[role=menuitem]')] }
const type = (el: HTMLInputElement, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event('input', { bubbles: true }))
})
const connections = (...list: IntegrationDetail[]) => {
  calls.integrations = async () => ({ integrations: list, broken: {} })
  calls.integration = async (id) => list.find((d) => d.id === id)
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); vi.stubGlobal('confirm', () => true)
  for (const k of Object.keys(calls)) delete calls[k]
  calls.machines = async () => []
  box = document.createElement('div'); document.body.append(box); root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

describe('DNS rows', () => {
  it('has the state of the last check only where the wanted value is still the same', () => {
    const states = Object.fromEntries(dnsRows(LAB).map((r) => [r.name.split('.')[0], r.status]))
    // tv was changed since, web was added since, nothing wants gone any more
    expect(states).toEqual({ nas: 'conflict', gone: 'delete', tv: 'unchecked', web: 'unchecked', db: 'ok', other: 'foreign' })
  })
  it('keeps a record that the server leaves out, with the reason, so it can be changed', () => {
    const d = conn('x', { config: { zone: 'lab.example', records: [{ name: 'bad_', type: 'A', value: 'x' }] }, notes: [{ name: 'bad_.lab.example', note: 'not an address' }] })
    expect(dnsRows(d)).toMatchObject([{ name: 'bad_.lab.example', status: 'unchecked', index: 0, note: 'not an address' }])
  })
  it('reads a name like the server does', () => {
    expect(['@', 'nas', 'NAS.lab.example.', 'a.b'].map((n) => fullName(n, 'lab.example'))).toEqual(['lab.example', 'nas.lab.example', 'nas.lab.example', 'a.b.lab.example'])
  })
  it('knows the names of an address, without those of a disabled connection', () => {
    expect(namesByAddress([LAB, conn('off', { enabled: false, desired: [want('x.org', '192.0.2.20', 'record')] })]).get('192.0.2.20')).toEqual(['db.lab.example'])
  })
})

describe('DNS records', () => {
  it('shows every connection, and one alone by its address', async () => {
    connections(LAB, conn('public', { enabled: false }), conn('npm', { capabilities: ['proxy'] }))
    await show(<Dns />)
    expect([...box.querySelectorAll('.net-conn')].map((s) => s.getAttribute('aria-label'))).toEqual(['LAB', 'PUBLIC'])
    // a disabled connection has no runs
    expect([...box.querySelectorAll('.net-conn')].map((s) => s.textContent!.includes('Apply'))).toEqual([true, false])
    await show(<Dns only="public" />)
    expect(box.querySelectorAll('.net-conn')).toHaveLength(1)
  })
  it('adds a record to its connection and keeps the rest of the file', async () => {
    connections(LAB)
    const save = vi.fn(async (c: unknown) => ({ ...LAB, ...(c as object) })); calls.saveIntegration = save as never
    await show(<Dns />)
    await click(button('New record'))
    const [name, value] = [...document.querySelectorAll<HTMLInputElement>('[role=dialog] input.mono')]
    await type(name, ' Printer '); await type(value, '192.0.2.5')
    await click([...document.querySelectorAll('button')].find((b) => b.textContent === 'Add record')!)
    const sent = save.mock.calls[0][0] as { config: { zone: string; records: unknown[] } }
    expect(sent.config.records).toHaveLength(4)
    expect(sent.config.records[3]).toEqual({ name: 'printer', type: 'A', value: '192.0.2.5', ttl: null })
    expect(Object.keys(sent).sort()).toEqual(['config', 'credentials', 'enabled', 'endpoint', 'id', 'name', 'tls', 'type'])
    expect(document.querySelector('[role=dialog]')).toBeNull()
  })
  it('offers what fits a record: take over, edit and remove, nothing for one of a machine', async () => {
    connections(LAB)
    const save = vi.fn(async (c: unknown) => ({ ...LAB, ...(c as object) })); calls.saveIntegration = save as never
    await show(<Dns />)
    const items = await menu('nas.lab.example')
    expect(items.map((i) => i.textContent)).toEqual(['Take over…Proxer may change this record from then on.', 'Edit', 'Remove…'])
    expect(row('db.lab.example').querySelector('.row-menu')).toBeNull()
    await click(items[2])
    expect((save.mock.calls[0][0] as { config: { records: { name: string }[] } }).config.records.map((r) => r.name)).toEqual(['tv', 'web'])
  })
  it('changes nothing for somebody who may only read', async () => {
    connections(LAB)
    await show(<Dns />, 'viewer')
    expect(row('nas.lab.example')).toBeTruthy()
    expect(box.querySelectorAll('.row-menu')).toHaveLength(0)
    expect(['New record', 'Check', 'Apply'].filter((t) => button(t))).toEqual([])
  })
  it('names what to connect while there is nothing, and shows the others when one connection fails', async () => {
    connections(conn('npm', { capabilities: ['proxy'] }))
    await show(<Dns />)
    expect(box.textContent).toContain('No DNS server connected')
    await act(async () => root.unmount()); root = createRoot(box)
    connections(LAB, conn('bad'))
    const ok = calls.integration
    calls.integration = async (id) => { if (id === 'bad') throw new Error('bad.yaml does not load'); return ok(id) }
    await show(<Dns />)
    expect(box.textContent).toContain('bad.yaml does not load')
    expect(row('nas.lab.example')).toBeTruthy()
  })
})

it('has the proxy hosts with their target and a menu, and starts the runs of that connection', async () => {
  const host = { domains: ['git.lab.example'], scheme: 'http', vm: 'git', forward_port: 3000, enabled: true, certificate: null }
  connections(conn('npm', { type: 'npm', capabilities: ['proxy'], config: { proxy_hosts: [host] } }))
  calls.proxy = async () => ({ id: 'npm', report: null, desired: [{ ...host, key: 'git.lab.example', address: '192.0.2.21', error: null }], owned: [], certificates: {} })
  const start = vi.fn(async () => ({ id: 'j' })); calls.startJob = start as never
  await show(<Proxy />)
  expect(row('git.lab.example').textContent).toContain('http://git:3000')
  expect(row('git.lab.example').textContent).toContain('192.0.2.21')
  expect((await menu('git.lab.example')).map((i) => i.textContent)).toEqual(['Edit', 'Remove…'])
  await click(button('Check'))
  expect(start).toHaveBeenCalledWith('proxy-check', 'npm')
})

it('draws a subnet: areas and addresses where they lie', () => {
  const use = (kind: string) => [{ kind, name: 'x', note: '' }]
  const { parts, ticks } = mapOf({ cidr: '192.0.2.0/24', ranges: ['192.0.2.64-127'], dhcp: [], reserved: [], addresses: [
    { address: '192.0.2.128', uses: use('machine'), in_range: false, in_dhcp: false, problem: null }, { address: '192.0.2.129', uses: use('answers'), in_range: false, in_dhcp: false, problem: null },
    { address: '192.0.2.130', uses: use('reserved'), in_range: false, in_dhcp: false, problem: null }, { address: '192.0.2.131', uses: use('machine'), in_range: false, in_dhcp: false, problem: 'used twice' }] })
  expect(parts.map((p) => [p.kind, p.left])).toEqual([['assigns', 25], ['used', 50], ['unknown', 50.390625], ['reserved', 50.78125], ['problem', 51.171875]])
  expect(parts[0].width).toBe(25)
  expect(ticks).toEqual(['.0', '.64', '.128', '.192', '.255'])
})
