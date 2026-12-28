import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import type { ForeignGuest, IntegrationOut } from '../types'
import { webParts } from '../foreign'
import LinkAppliance from './LinkAppliance'

const GUEST: ForeignGuest = { vmid: 120, name: 'NAS', node: 'pve', type: 'qemu', suggested_name: 'nas', pool: null, uptime: 60, disk_gb: 32, status: 'running', tags: [], tagged: false, cores: 2, memory_mb: 2048, reason: '', linkable: true }
const conn = (id: string, capability: string) => ({ id, name: id, enabled: true, capabilities: [capability], config: { zone: 'lab.example' } }) as unknown as IntegrationOut

let root: Root
let box: HTMLDivElement
const linked = vi.fn()
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
const field = (label: string) => [...document.querySelectorAll('.field-label')].find((s) => s.textContent === label)!.closest('.field')!
const set = (el: HTMLInputElement | HTMLSelectElement, value: string) => act(async () => {
  const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype
  Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }))
})
const fill = (label: string, value: string) => set(field(label).querySelector('input')!, value)
const choose = (label: string, value: string) => set(field(label).querySelector('select')!, value)
const submit = () => document.querySelector<HTMLButtonElement>('button[type="submit"]')!
const text = () => document.body.textContent ?? ''

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  window.history.replaceState(null, '', '#/machines')
  linked.mockReset()
  vi.spyOn(api, 'integrations').mockResolvedValue({ integrations: [conn('dns', 'dns'), conn('npm', 'proxy')] } as never)
  vi.spyOn(api, 'linkAppliance').mockResolvedValue({} as never)
  vi.spyOn(api, 'saveIntegration').mockResolvedValue({} as never)
  vi.spyOn(api, 'addDnsRecord').mockResolvedValue({} as never)
  vi.spyOn(api, 'addProxyHost').mockResolvedValue({} as never)
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
  await act(async () => { root.render(<LinkAppliance guest={GUEST} onClose={() => {}} onLinked={linked} />) })
  await flush()
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('webParts', () => {
  it('reads scheme and port, and refuses what is no web address', () => {
    expect(webParts('https://{address}')).toEqual({ scheme: 'https', port: 443 })
    expect(webParts('http://nas.lab.example:8080/ui')).toEqual({ scheme: 'http', port: 8080 })
    expect(webParts('javascript:alert(1)')).toBeNull()
    expect(webParts('nas')).toBeNull()
  })
})

describe('Link as an appliance', () => {
  it('needs a name only, and opens the machine then', async () => {
    await act(async () => { submit().click() }); await flush()
    expect(api.linkAppliance).toHaveBeenCalledWith(120, { name: 'nas', address: null, web: null })
    expect(api.saveIntegration).not.toHaveBeenCalled()
    expect(linked).toHaveBeenCalled()
    expect(window.location.hash).toBe('#/vms/nas')
  })
  it('asks for the address before a DNS record or a proxy host', async () => {
    await choose('DNS record', 'dns')
    expect(submit().disabled).toBe(true)
    expect(text()).toContain('need the IP address')
    await fill('IP address', '192.0.2.20')
    expect(submit().disabled).toBe(false)
  })
  it('makes the check, the record and the proxy host, and one that fails does not stop the next', async () => {
    vi.mocked(api.addDnsRecord).mockRejectedValue(new Error('the record exists'))
    await fill('IP address', '192.0.2.20'); await fill('Web interface', 'https://{address}:8443')
    await choose('DNS record', 'dns'); await choose('Proxy host', 'npm')
    await act(async () => { submit().click() }); await flush()
    expect(vi.mocked(api.saveIntegration).mock.calls[0][0]).toMatchObject({ id: 'nas', type: 'web', endpoint: 'https://192.0.2.20:8443' })
    expect(api.addDnsRecord).toHaveBeenCalledWith('dns', { name: 'nas.lab.example', vm: 'nas' })
    expect(vi.mocked(api.addProxyHost).mock.calls[0][1]).toMatchObject({ domains: ['nas.lab.example'], vm: 'nas', scheme: 'https', forward_port: 8443 })
    expect(text()).toContain('not saved. the record exists')
    expect([...document.querySelectorAll('a')].map((a) => a.getAttribute('href'))).toContain('#/jobs/def/proxy-hosts')
    expect([...document.querySelectorAll('a')].map((a) => a.getAttribute('href'))).not.toContain('#/jobs/def/dns-records')
  })
  it('stays open with the reason when the machine cannot be linked', async () => {
    vi.mocked(api.linkAppliance).mockRejectedValue(new Error('there is a machine nas'))
    await act(async () => { submit().click() }); await flush()
    expect(text()).toContain('there is a machine nas')
    expect(linked).not.toHaveBeenCalled()
  })
})
