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
  capabilities: ['dns'], status: { ok: true, message: 'fine', checked: 1 }, health: null, alerts: [], config: { zone: 'lab.example', records: [], machines: { enabled: true } }, dns: null, desired: [], owned: [], notes: [], ...over,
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
const pick = (el: HTMLSelectElement, value: string) => act(async () => { el.value = value; el.dispatchEvent(new Event('change', { bubbles: true })) })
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
  it('shows an outage that begins while the page is open', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      connections(LAB)
      await show(<Dns />)
      expect(box.textContent).not.toContain('refused the connection')
      connections({ ...LAB, health: { state: 'down', kind: 'connect', message: 'refused the connection', checked: 2, since: 2, last_ok: 1, stale: false, next: null } })
      await act(async () => { vi.advanceTimersByTime(30_000) }); await flush()
      expect(box.textContent).toContain('refused the connection')
    } finally { vi.useRealTimers() }
  })
  it('shows every connection, and one alone by its address', async () => {
    connections(LAB, conn('public', { enabled: false }), conn('npm', { capabilities: ['proxy'] }))
    await show(<Dns />)
    expect([...box.querySelectorAll('.net-conn')].map((s) => s.getAttribute('aria-label'))).toEqual(['LAB', 'PUBLIC'])
    // a disabled connection has no runs
    expect([...box.querySelectorAll('.net-conn')].map((s) => s.textContent!.includes('Apply'))).toEqual([true, false])
    await show(<Dns only="public" />)
    expect(box.querySelectorAll('.net-conn')).toHaveLength(1)
  })
  it('makes a new record a step of a job: a value or a machine', async () => {
    connections(LAB)
    calls.machines = async () => [{ name: 'web01', kind: 'vm', address: '192.0.2.21', tags: [] }]
    const add = vi.fn(async () => LAB); calls.addDnsRecord = add as never
    await show(<Dns />)
    await click(button('New record'))
    await type(document.querySelector<HTMLInputElement>('[role=dialog] input.mono')!, ' Printer ')
    const [mode, machine] = [...document.querySelectorAll<HTMLSelectElement>('[role=dialog] select')]
    await pick(machine, 'web01')
    await pick(mode, 'value')
    await type(document.querySelectorAll<HTMLInputElement>('[role=dialog] input.mono')[1], '192.0.2.5')
    await click([...document.querySelectorAll('button')].find((b) => b.textContent === 'Add record')!)
    expect(add).toHaveBeenCalledWith('lab', { name: 'printer', value: '192.0.2.5' })
    expect(document.querySelector('[role=dialog]')).toBeNull()
  })
  it('changes and removes a record in the job that has it, and leaves the rest of the job alone', async () => {
    const step = (options: object) => ({ action: 'dns-record', target: 'lab', options })
    const mine = conn('lab', { config: { zone: 'lab.example', records: [] }, machines_job: 'names', desired: [{ ...want('nas.lab.example', '192.0.2.10', 'record'), job: 'names' }] })
    connections(mine)
    const job = { id: 'names', stages: [{ name: 's', steps: [step({ name: 'nas', value: '192.0.2.10' }), step({ name: 'tv', value: '192.0.2.12' })] }] }
    calls.jobDef = async () => ({ job: structuredClone(job) })
    const change = vi.fn(async () => ({})); calls.changeJobStep = change as never
    await show(<Dns />)
    expect(row('nas.lab.example').textContent).toContain('job names')
    expect(button('Move into a job…')).toBeUndefined()
    expect(button('Add records for machines…')).toBeUndefined()
    await click((await menu('nas.lab.example'))[0])
    await type(document.querySelectorAll<HTMLInputElement>('[role=dialog] input.mono')[1], '192.0.2.11')
    await click([...document.querySelectorAll('button')].find((b) => b.textContent === 'Save')!)
    expect(change).toHaveBeenLastCalledWith('names', job.stages[0].steps[0], { name: 'nas', value: '192.0.2.11' })
    const items = await menu('nas.lab.example')
    await click(items[items.length - 1])
    expect(change).toHaveBeenLastCalledWith('names', job.stages[0].steps[0], null)
  })
  it('keeps a type that is written down when only the TTL changes', async () => {
    connections(conn('lab', { config: { zone: 'lab.example', records: [{ name: 'alias', type: 'CNAME', value: '123' }] }, desired: [{ ...want('alias.lab.example', '123', 'record'), type: 'CNAME' }] }))
    const save = vi.fn(async (_c: unknown) => LAB); calls.saveIntegration = save as never
    await show(<Dns />)
    await click((await menu('alias.lab.example'))[0])
    await type(document.querySelector<HTMLInputElement>('[role=dialog] input.num')!, '60')
    await click([...document.querySelectorAll('button')].find((b) => b.textContent === 'Save')!)
    expect((save.mock.calls[0][0] as { config: { records: unknown[] } }).config.records).toEqual([{ name: 'alias', type: 'CNAME', value: '123', ttl: 60 }])
  })
  it('moves what is written in a connection into a job and saves the connection without the answer around it', async () => {
    connections(LAB)
    calls.dnsToJob = async () => ({ ...conn('lab', { config: { zone: 'lab.example', records: [{ name: 'x', type: 'A', value: '192.0.2.1' }] }, desired: [want('x.lab.example', '192.0.2.1', 'record')] }), job: 'dns-records', moved: 3 })
    const save = vi.fn(async (c: unknown) => ({ ...LAB, ...(c as object) })); calls.saveIntegration = save as never
    await show(<Dns />)
    await click(button('Move into a job…'))
    expect(box.textContent).toContain('3 entries moved into the job')
    const items = await menu('x.lab.example')
    await click(items[items.length - 1])
    expect(Object.keys(save.mock.calls[0][0] as object).sort()).toEqual(['config', 'credentials', 'enabled', 'endpoint', 'id', 'name', 'tls', 'type'])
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
  it('folds the records that are as wanted, and filters by state', async () => {
    const names = ['a', 'b', 'c', 'd'].map((n) => `${n}.lab.example`)
    connections(conn('lab', { config: { zone: 'lab.example', records: [{ name: 'nas', type: 'A', value: '192.0.2.10' }] },
      desired: [want('nas.lab.example', '192.0.2.10', 'record'), ...names.map((n) => want(n, '192.0.2.20', `vm:${n[0]}`))],
      dns: { ...LAB.dns!, items: [item('nas.lab.example', 'conflict', '192.0.2.10', '192.0.2.9'), ...names.map((n) => item(n, 'ok', '192.0.2.20', '192.0.2.20', { source: `vm:${n[0]}` }))] } }))
    await show(<Dns />)
    expect(row('nas.lab.example')).toBeTruthy()
    expect(row('a.lab.example')).toBeUndefined()
    expect(box.querySelector('.fold-row')!.textContent).toContain('4 as wanted')
    await click([...box.querySelectorAll<HTMLElement>('.fact-switch')].find((b) => b.textContent!.includes('ok'))!)
    expect(row('a.lab.example')).toBeTruthy()
    expect(row('nas.lab.example')).toBeUndefined()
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

it('lists the proxy hosts of jobs and apps, and changes only those of jobs', async () => {
  const host = (d: string) => ({ domains: [d], scheme: 'http', vm: 'git', forward_port: 3000, enabled: true, certificate: null, key: d, address: '192.0.2.21', error: null })
  connections(conn('npm', { type: 'npm', capabilities: ['proxy'], config: { proxy_hosts: [] } }))
  calls.proxy = async () => ({ id: 'npm', report: null, desired: [{ ...host('git.lab.example'), job: 'web' }, { ...host('wiki.lab.example'), app: 'wiki' }], owned: [], certificates: {} })
  calls.jobDef = async () => ({ job: { id: 'web', stages: [{ name: 's', steps: [{ action: 'proxy-host', target: 'npm', options: { domains: ['GIT.lab.example'], vm: 'git', forward_port: 3000 } }] }] } })
  const change = vi.fn(async () => ({})); calls.changeJobStep = change as never
  await show(<Proxy />)
  expect(row('wiki.lab.example').textContent).toContain('app wiki')
  expect(row('wiki.lab.example').querySelector('.row-menu')).toBeNull()
  expect(row('git.lab.example').textContent).toContain('job web')
  const again = calls.proxy
  calls.proxy = async () => { throw new Error('offline') }
  await click((await menu('git.lab.example'))[1])
  expect(change).toHaveBeenCalledWith('web', expect.objectContaining({ action: 'proxy-host' }), null)
  // saved, but the page shows what was before: nothing can be changed on top of it
  expect(box.textContent).toContain('It is saved')
  expect(row('git.lab.example').querySelector('.row-menu')).toBeNull()
  calls.proxy = again
})

it('stops changes when the page still has hosts that were moved', async () => {
  const npm = conn('npm', { type: 'npm', capabilities: ['proxy'], config: { proxy_hosts: [{ domains: ['a.lab.example'], scheme: 'http', forward_host: 'x', forward_port: 80, enabled: true }] } })
  connections(npm)
  calls.proxy = async () => ({ id: 'npm', report: null, desired: [], owned: [], certificates: {} })
  calls.proxyToJob = async () => ({ job: 'proxy-hosts', moved: 1 })
  await show(<Proxy />)
  calls.integration = async () => { throw new Error('offline') }
  await click(button('Move into a job…'))
  expect(box.textContent).toContain('Reload it before you change something')
  expect(row('a.lab.example').querySelector('.row-menu')).toBeNull()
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
