import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ConnectInstead, useConnectable } from '../components/ConnectInstead'
import { MeContext } from '../me'
import type { IntegrationType, Me } from '../types'
import IntegrationEditor from './IntegrationEditor'
import Integrations from './Integrations'

const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', () => ({
  api: new globalThis.Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))

const type = (t: string, label: string, capability: string, over: Partial<IntegrationType> = {}) => ({
  type: t, label, capabilities: [capability], products: `${label} 1 or newer.`, credentials_help: '', permissions: '', needs_username: true, default_endpoint: `http://${t}.lab.example`,
  https_only: false, schemes: ['http', 'https'], takes_credentials: true, hub_modules: [], hub_app_sets: [], config_schema: { properties: {} }, ...over,
}) as IntegrationType
const TYPES = [type('adguard', 'AdGuard Home', 'dns', { hub_modules: ['adguard-home'] }), type('npm', 'Nginx Proxy Manager', 'proxy', { hub_app_sets: ['nginx-proxy-manager'] }), type('truenas', 'TrueNAS', 'nas')]
const service = (id: string, capability: string, over: Record<string, unknown> = {}) => ({
  id, name: id.toUpperCase(), type: 'npm', label: 'Nginx Proxy Manager', endpoint: `http://${id}.lab.example:81`, credentials: {}, tls: { verify: true }, enabled: true, capabilities: [capability], config: {},
  status: null, health: { state: 'ok', kind: null, message: 'answers', checked: Date.now() / 1000, since: 1, last_ok: 1, stale: false, next: null }, alerts: [],
  dns_counts: null, proxy_counts: null, nas_counts: null, pbs_counts: null, ...over,
})
const NOTHING = { dns: 0, proxy: 0, nas: 0, machines: [], jobs: [], apps: [], certificates: [], backups: false, unread: null }

let root: Root, host: HTMLDivElement
const show = (page: React.ReactNode, me: Partial<Me> = { scope: 'write', admin: true } as Partial<Me>) => act(async () => { root.render(<MeContext.Provider value={me as Me}>{page}</MeContext.Provider>) })
beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); host = document.createElement('div'); document.body.append(host); root = createRoot(host); calls.integrationTypes = async () => TYPES })
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); for (const k of Object.keys(calls)) delete calls[k] })
const links = () => [...host.querySelectorAll('a')].map((a) => `${a.textContent} ${a.getAttribute('href')}`)

describe('external services', () => {
  it('say what depends on each and lead to the page where it is worked with', async () => {
    calls.integrationUses = async () => ({ broken: {}, integrations: [
      service('proxy', 'proxy', { uses: { ...NOTHING, proxy: 2, machines: ['web01'], apps: [{ id: 'docs', name: 'Documents' }], jobs: ['a', 'b', 'c', 'd'].map((x) => ({ id: x, name: `Job ${x}` })) } }),
      service('nas', 'nas', { uses: { ...NOTHING, nas: 1, backups: true }, alerts: [{ id: '1', level: 'WARNING', text: 'Pool is full.' }] }),
      service('old', 'dns', { uses: NOTHING, health: { state: 'down', kind: 'connect', message: 'no route', checked: 1, since: 1, last_ok: null, stale: false, next: null } })] })
    await show(<Integrations />)
    expect(links()).toEqual(expect.arrayContaining(['2 proxy hosts #/proxy/proxy', 'Documents #/apps/docs', 'Job a #/jobs/def/a', '1 folder #/storage/nas', "Proxer's own backups #/backups"]))
    expect(host.textContent).toContain('for 1 machine')
    expect(host.textContent).toContain('and 1 more')
    expect(host.querySelector('.page-facts')?.textContent).toBe('2 reachable1 with a problem1 alert')
    expect(host.textContent).toContain('does not answer. no route')
  })

  it('never show a number that is not known', async () => {
    calls.integrationUses = async () => ({ broken: {}, integrations: [service('a', 'dns', { uses: { ...NOTHING, unread: 'zone: not a name' } }), service('b', 'proxy', { uses: null })] })
    await show(<Integrations />)
    expect(links()).toEqual(expect.arrayContaining(['DNS records #/dns/a', 'proxy hosts #/proxy/b']))
    expect(host.textContent).toContain('How many is not known: zone: not a name')
    expect(host.textContent).toContain('What depends on it could not be worked out')
  })

  it('start with what runs already, then ask for its address', async () => {
    calls.integrations = async () => ({ integrations: [service('npm', 'proxy')], broken: { 'integrations/npm-2.yaml': 'x' } })
    await show(<IntegrationEditor />)
    expect([...host.querySelectorAll('h2')].map((h) => h.textContent)).toEqual(['DNS server', 'Reverse proxy', 'NAS'])
    expect(links()).toContain('Nginx Proxy Manager #/integrations/new/npm')
    await show(<IntegrationEditor key="npm" type="npm" />)
    expect(host.querySelector('h1')?.textContent).toBe('Connect Nginx Proxy Manager')
    expect(host.querySelector<HTMLInputElement>('input.mono')?.value).toBe('npm-3')  // free, and not the one of a file that does not load
    await show(<IntegrationEditor key="x" type="nothing" />)
    expect(host.textContent).toContain('cannot connect "nothing"')
  })

  it('can be a port that is only watched, without credentials', async () => {
    const saved: unknown[] = []
    calls.integrationTypes = async () => [type('web', 'Web address or port', 'watch', { takes_credentials: false })]
    calls.integrations = async () => ({ integrations: [], broken: {} })
    calls.saveIntegration = async (c: unknown) => { saved.push(c); return { ...service('web', 'watch'), type: 'web' } }
    await show(<IntegrationEditor type="web" />)
    expect(host.textContent).not.toContain('Secret')
    const button = () => [...host.querySelectorAll('button')].find((b) => b.textContent === 'Connect')!
    await act(async () => host.querySelectorAll<HTMLInputElement>('input[type=radio]')[1].click())
    const type_ = (label: string, value: string) => act(async () => {
      const input = [...host.querySelectorAll('label')].find((l) => l.textContent?.startsWith(label))!.querySelector('input')!
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value)
      input.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await type_('Host', 'fd00::5')
    expect(button().disabled).toBe(true)
    await type_('Port', '2049')
    const radio = (n: number) => act(async () => host.querySelectorAll<HTMLInputElement>('input[type=radio]')[n].click())
    await radio(0)
    await radio(1)
    await act(async () => button().click())
    expect(saved).toEqual([expect.objectContaining({ id: 'web', type: 'web', endpoint: 'tcp://[fd00::5]:2049', credentials: { secret: null, username: null } })])
    // written as an address: it lands in the two fields
    await show(<IntegrationEditor key="again" type="web" />)
    await type_('Web address', 'tcp://nas.lab.example:2049')
    await type_('Port', '445')
    await act(async () => button().click())
    expect(saved[1]).toMatchObject({ endpoint: 'tcp://nas.lab.example:445' })
  })

  it('are offered beside software of the hub that runs somewhere already', async () => {
    const Probe = () => { const find = useConnectable(); return <><ConnectInstead type={find('module', 'adguard-home')} /><ConnectInstead type={find('app-set', 'nginx-proxy-manager')} /><ConnectInstead type={find('module', 'nginx-proxy-manager')} /></> }
    await show(<Probe />)
    expect(links()).toEqual(['Connect it #/integrations/new/adguard', 'Connect it #/integrations/new/npm'])
    await show(<Probe key="read" />, { scope: 'read' } as Partial<Me>)
    expect(host.textContent).toBe('')
  })
})
