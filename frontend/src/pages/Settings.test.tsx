import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Settings as SettingsT } from '../types'
import Account from './Account'
import Notifications from './Notifications'
import Settings from './Settings'

const SETTINGS = {
  proxmox_endpoint: 'https://pve.example:8006/', proxmox_insecure: false, default_node: 'pve', default_storage: 'local-lvm',
  default_bridge: 'vmbr0', ssh_user: 'proxer', default_ssh_keys: [], proxer_storage: 'proxer', storage_mount: '/mnt/proxer-storage',
  proxmox_pool: null, template_vmid_min: 9000, template_vmid_max: 9999, drift_interval_min: 15, parallel_machines: 4, parallel_runs: 2, updates_interval_hours: 0,
  alerts: { discord_webhook_secret: null, mention: null, min_severity: 'high' }, notifications: [], acme_email: null,
  default_image: '', default_layout: { root_gb: 32, disks: [] }, public_url: null, log_level: null, templates: {}, git_remote: { url: null, branch: 'main' },
  hub: { sources: ['https://hub.example/index.json', 'https://mirror.example/index.json'], refresh_hours: 6 },
} as unknown as SettingsT

const saved = vi.hoisted(() => ({ bodies: [] as unknown[], elsewhere: {} as Record<string, unknown> }))
const me = vi.hoisted(() => ({ limited: false }))
vi.mock('../api', () => {
  const known: Record<string, (...a: unknown[]) => Promise<unknown>> = {
    settings: () => Promise.resolve({ ...structuredClone(SETTINGS), ...saved.elsewhere }),
    saveSettings: (s) => { saved.bodies.push(s); return Promise.resolve(s) },
    images: () => Promise.resolve({ images: [], error: null }),
  }
  // everything else the page's cards ask for stays unanswered: this test is about the form
  return { api: new Proxy(known, { get: (t, k: string) => t[k] ?? (() => new Promise(() => {})) }) }
})
vi.mock('../me', () => ({
  useRole: () => ({ me: { admin: true }, limited: me.limited, canWrite: true, admin: !me.limited, role: 'admin' }),
  useMe: () => ({ kind: 'user', name: 'admin', role: 'admin', scope: 'admin', admin: true }),
}))

let root: Root
let host: HTMLElement
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  saved.bodies = []; saved.elsewhere = {}; me.limited = false
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})
afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
})

describe('Settings: the hub sources', () => {
  it('are sent back as they came when the form is saved, though it has no field for them', async () => {
    await act(async () => root.render(<Settings />))
    const node = Array.from(document.querySelectorAll<HTMLInputElement>('input')).find((i) => i.value === 'pve')
    if (!node) throw new Error('no field with the default node')
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(node, 'pve-02')
      node.dispatchEvent(new Event('input', { bubbles: true }))
    })
    const save = Array.from(document.querySelectorAll('button')).find((b) => b.textContent?.includes('Save & commit'))
    if (!save) throw new Error('no save button')
    // meanwhile a channel was saved on another page: this one has the old list and must not put it back
    saved.elsewhere = { notifications: [{ name: 'ops' }], default_bridge: 'vmbr9' }
    await act(async () => { save.click() })
    expect(saved.bodies).toHaveLength(1)
    expect(saved.bodies[0]).toMatchObject({ default_node: 'pve-02', default_bridge: 'vmbr9', notifications: [{ name: 'ops' }], hub: SETTINGS.hub })
  })
})

describe('Settings: the connection test', () => {
  it('waits for the save while the address differs from the saved one', async () => {
    await act(async () => root.render(<Settings />))
    const test = () => Array.from(document.querySelectorAll('button')).find((b) => b.textContent === 'Test connection')!
    expect(test().disabled).toBe(false)
    const endpoint = Array.from(document.querySelectorAll<HTMLInputElement>('input')).find((i) => i.value === SETTINGS.proxmox_endpoint)!
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(endpoint, 'https://other.example:8006/')
      endpoint.dispatchEvent(new Event('input', { bubbles: true }))
    })
    expect(test().disabled).toBe(true)
    expect(host.textContent).toContain('Save the settings to test this address')
  })
})

describe('Notifications', () => {
  it('saves its own part of the settings on top of what is stored', async () => {
    await act(async () => root.render(<Notifications />))
    const level = Array.from(document.querySelectorAll('select')).find((x) => x.textContent?.includes('critical only'))!
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(level, 'low')
      level.dispatchEvent(new Event('change', { bubbles: true }))
    })
    saved.elsewhere = { default_node: 'pve-07' }
    await act(async () => { Array.from(document.querySelectorAll('button')).find((b) => b.textContent?.includes('Save & commit'))!.click() })
    expect(saved.bodies[0]).toMatchObject({ alerts: { min_severity: 'low' }, default_node: 'pve-07' })
  })
})

describe('Your account', () => {
  it('lets everybody change the password, and only admins revoke the tokens with it', async () => {
    await act(async () => root.render(<Account authEnabled minPassword={8} />))
    expect(document.querySelectorAll('input[type=password]')).toHaveLength(3)
    expect(document.body.textContent).toContain('revoke all API tokens')
    me.limited = true
    await act(async () => root.render(<Account key="limited" authEnabled minPassword={8} />))
    expect(document.querySelectorAll('input[type=password]')).toHaveLength(3)
    expect(document.body.textContent).not.toContain('revoke all API tokens')
  })
})
