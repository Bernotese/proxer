import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import SubnetPick from '../components/SubnetPick'
import { setLeaveGuard } from '../router'
import type { Network, SubnetList, SubnetOut } from '../types'
import Subnets from './Subnets'

const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', () => ({
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))

const LAN: SubnetOut = {
  id: 'lan', name: 'Home', description: '', cidr: '192.168.1.0/24', gateway: '192.168.1.1', bridge: 'vmbr0', vlan: null,
  ranges: ['192.168.1.50-192.168.1.59'], dhcp: [], reserved: [{ address: '192.168.1.60-192.168.1.69', note: 'Cameras' }],
  netmask: '255.255.255.0', usage: { size: 10, used: 1, free: 9, next: '192.168.1.51' }, scan: null,
  addresses: [
    { address: '192.168.1.50', uses: [{ kind: 'machine', name: 'web01', note: 'net0' }, { kind: 'proxmox', name: 'old', note: 'VM ID 300' }], in_range: true, in_dhcp: false, problem: 'used twice: old, web01' },
    { address: '192.168.1.77', uses: [{ kind: 'answers', name: 'unknown device', note: '' }], in_range: false, in_dhcp: false, problem: null },
  ],
}
const DATA: SubnetList = {
  subnets: [LAN], broken: {}, outside: [{ machine: 'away', card: 0, address: '172.16.5.9/24' }],
  suggestions: [{ cidr: '10.0.0.0/24', gateway: '10.0.0.1', bridge: 'vmbr1', vlan: null }], proxmox: { ok: true, error: null },
}

let root: Root
let box: HTMLElement
const show = async (el: React.ReactElement) => {
  await act(async () => root.render(el))
  await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
}
const button = (text: string) => [...box.querySelectorAll('button')].find((b) => b.textContent!.includes(text))!
const click = (b: HTMLElement) => act(async () => { b.click() })

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  window.history.replaceState(null, '', '#/subnets')
  for (const k of Object.keys(calls)) delete calls[k]
  calls.subnets = async () => DATA
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
})
afterEach(async () => {
  await act(async () => root.unmount())
  box.remove()
  setLeaveGuard(null)
  vi.unstubAllGlobals()
})

it('shows who uses which address, conflicts and what is free', async () => {
  await show(<Subnets route={[]} />)
  const text = box.textContent!
  for (const part of ['9 of 10 free, next 192.168.1.51', 'used twice: old, web01', 'Cameras', '10.0.0.0/24', '172.16.5.9/24']) expect(text).toContain(part)
  expect(box.querySelector('a[href="#/vms/web01"]')).toBeTruthy()
})

it('releases a reserved range after asking', async () => {
  const release = vi.fn(async () => ({ ok: true }))
  calls.releaseAddress = release
  vi.stubGlobal('confirm', () => true)
  await show(<Subnets route={[]} />)
  await click(button('Release'))
  expect(release).toHaveBeenCalledWith('lan', '192.168.1.60-192.168.1.69')
})

it('starts a new subnet from a suggestion', async () => {
  await show(<Subnets route={['new', '10.0.0.0/24']} />)
  const values = [...box.querySelectorAll('input')].map((i) => i.value)
  expect(values).toContain('10.0.0.0/24')
  expect(values).toContain('10.0.0.1')
})

it('fills a card with the next free address, without those of the other cards', async () => {
  const next = vi.fn(async () => ({ addresses: ['192.168.1.52/24'], gateway: '192.168.1.1', bridge: 'vmbr0', vlan: null, answered: ['192.168.1.51'] }))
  calls.nextAddress = next as never
  const onPick = vi.fn()
  const nets: Network[] = [{ mode: 'static', address: '192.168.1.50/24' }, { mode: 'static' }]
  await show(<SubnetPick nets={nets} index={1} onPick={onPick} />)
  const select = box.querySelector('select')!
  await act(async () => { select.value = 'lan'; select.dispatchEvent(new Event('change', { bubbles: true })) })
  expect(next).toHaveBeenCalledWith('lan', ['192.168.1.50'])
  // the second card gets no default route
  expect(onPick).toHaveBeenCalledWith({ address: '192.168.1.52/24', gateway: null, bridge: 'vmbr0', vlan: null })
  expect(box.textContent).toContain('something answers there: 192.168.1.51')
})
