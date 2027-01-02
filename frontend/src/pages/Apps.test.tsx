import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { AppNow } from '../components/AppParts'
import { appLook, appState, chain, freeId, mountPath, suggestAddress, waitingVersion } from '../apps'
import { MeContext } from '../me'
import { emptyAddress, type AppOffers, type AppOut, type AppPreview, type AppSetDetail, type AppSpec, type BackupOverview, type Me, type ServiceCheck, type StatusReport, type VM } from '../types'
import AppForm, { PickSet } from './AppForm'
import Apps, { AppPage } from './Apps'
import { attention, type DashboardData } from './dashboardUtils'

const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))

const NOW = Date.now() / 1000
const spec = (over: Partial<AppSpec> = {}): AppSpec => ({
  id: 'docs', name: 'Paperless', set: 'paperless', version: '1.0.0', machine: 'docker01', values: {}, needs: { database: { use: 'bundled' } },
  address: { ...emptyAddress(), name: 'docs.example.com', dns: 'pi', proxy: 'npm' }, ...over,
})
const check = (name: string, status: ServiceCheck['status'] = 'ok'): AppOut['checks'][number] => ({
  module: 'compose-app@docs', source: '', name, type: 'http', target: 'http://x', status, reason: status === 'ok' ? 'HTTP 200' : 'refused', ms: status === 'ok' ? 12 : null, checked: NOW, since: NOW - 60, machine: 'docker01',
})
const app = (over: Partial<AppOut> = {}): AppOut => ({
  app: spec(), name: 'Paperless', running: '1.0.0', url: 'https://docs.example.com', problem: '', modules: ['compose-app@docs'], shared: ['docker'], update: null, secrets_set: [],
  status: 'ok', checks: [check('Page'), check('Address')], last_run: null, ...over,
})
const run = (status: 'queued' | 'running' | 'failed' | 'succeeded', action: 'app-install' | 'app-remove' = 'app-install') => ({ id: 'r1', action, status, created: NOW })
const live = { configured: true, ok: true, error: null, checked: NOW, vms: { docker01: { found: true, status: 'running', node: 'pve' } } } as unknown as StatusReport
const backups = { checked: NOW, error: null, warn_hours: 48, storages: [], connections: [{}], machines: [{ name: 'docker01', state: 'ok', last: { time: NOW - 3600, storage: 'pbs' } }] } as unknown as BackupOverview
const around = { live, nodes: { pve: true }, backups, look: { url: '', name: '', dns: { status: 'ok' }, proxy: { status: 'ok' } }, hosts: [] }
const tones = (a: AppOut, x: Partial<Parameters<typeof chain>[1]> = {}) => chain(a, { ...around, ...x }).map((n) => `${n.kind} ${n.tone}`)

describe('how an app is', () => {
  it('says what happens now first, then what is wrong', () => {
    expect(appState(app())).toMatchObject({ tone: 'ok', text: 'answers in 12 ms' })
    expect(appState(app({ last_run: run('running') }))).toMatchObject({ tone: 'busy', text: 'being installed' })
    expect(appState(app({ last_run: run('running', 'app-remove') })).text).toBe('being removed')
    expect(appState(app({ last_run: { ...run('queued'), waiting: true } }))).toMatchObject({ tone: 'off', text: 'installation waits for another run' })
    expect(appState(app({ problem: 'no set' }))).toMatchObject({ tone: 'bad', detail: 'no set' })
    expect(appState(app({ running: null, status: 'none', checks: [] }))).toMatchObject({ tone: 'warn', text: 'not installed yet' })
    expect(appState(app({ running: null, status: 'none', checks: [], last_run: run('failed') }))).toMatchObject({ tone: 'bad', text: 'installation failed' })
    expect(appState(app({ status: 'failed', checks: [check('Page', 'failed')] }))).toMatchObject({ tone: 'bad', detail: 'Page: refused' })
    expect(appState(app({ status: 'unknown', checks: [check('Page', 'unknown')] })).tone).toBe('none')
    expect([waitingVersion(app()), waitingVersion(app({ app: spec({ version: '1.1.0' }) }))]).toEqual([null, '1.1.0'])
  })

  it('says the one state of an app, and beside it whether it answers', () => {
    const own = (state: string, over = {}) => ({ id: 'x', machine: 'web', state, reason: 'docker failed', next: null, busy: null, run: 'r1', ...over }) as never
    expect(appLook(app(), own('ready'))).toMatchObject({ tone: 'ok', text: 'Ready', sub: { text: 'answers in 12 ms' } })
    // a failed update: incomplete although it answers; down: the worse of the two counts
    expect(appLook(app({ last_run: run('failed') }), own('incomplete'))).toMatchObject({ tone: 'bad', text: 'Incomplete', detail: 'docker failed', sub: { tone: 'ok' } })
    expect(appLook(app({ status: 'failed', checks: [check('Page', 'failed')] }), own('ready'))).toMatchObject({ tone: 'bad', text: 'Ready', sub: { tone: 'bad' } })
    expect(appLook(app({ running: null, checks: [] }), own('new'))).toEqual({ tone: 'none', text: 'Not rolled out', detail: 'docker failed' })
    expect(appLook(app({ last_run: run('running') }), own('incomplete')).tone).toBe('busy')
    expect(appLook(app())).toEqual(appState(app()))  // the states are not known yet
  })

  it('shows the chain from the address to the backup', () => {
    expect(tones(app())).toEqual(['Address ok', 'Proxy ok', 'App ok', 'Machine ok', 'Node ok', 'Backup ok'])
    const db = app({ app: spec({ needs: { database: { use: 'existing', machine: 'db-01' } } }) })
    expect(tones(db)).toContain('Database none')
  })

  it('blames the proxy only when the app answers behind it', () => {
    expect(tones(app({ status: 'failed', checks: [check('Page'), check('Address', 'failed')] })).slice(1, 3)).toEqual(['Proxy bad', 'App ok'])
    expect(tones(app({ status: 'failed', checks: [check('Page', 'failed'), check('Address', 'failed')] })).slice(1, 3)).toEqual(['Proxy ok', 'App bad'])
  })

  it('does not call something fine that nobody looked at', () => {
    expect(tones(app({ checks: [], status: 'none' }), { live: null, nodes: {}, backups: null, look: null })).toEqual(['Address none', 'Proxy none', 'App none', 'Machine none'])
  })

  it('is told once on the overview, not again as its machine or its run', () => {
    const down = app({ status: 'failed', checks: [check('Page', 'failed')] })
    const data = { live: null, vms: [], hosts: [], jobs: [], updates: {}, drift: null, certificates: [], schedules: [], broken: {}, apps: [down],
      services: [{ name: 'docker01', checked: NOW, error: null, waiting: [], checks: down.checks }] } as DashboardData
    expect(attention(data, NOW).map((i) => i.href)).toEqual(['#/apps/docs'])
    const failed = app({ running: null, status: 'none', checks: [], last_run: run('failed') })
    const job = { id: 'r1', action: 'app-install', target: 'docs', status: 'failed', created: NOW - 9, finished: NOW - 5 } as unknown as DashboardData['jobs'][number]
    expect(attention({ ...data, apps: [failed], services: [], jobs: [job] }, NOW).map((i) => i.text)).toEqual(['Paperless: installation failed'])
  })
})

it('suggests an id, a folder and an address', () => {
  expect([freeId('docs', []), freeId('docs', ['docs', 'docs-2']), freeId('a'.repeat(40), ['a'.repeat(32)])]).toEqual(['docs', 'docs-3', `${'a'.repeat(30)}-2`])
  expect([mountPath('/mnt/nas/', 'docs'), mountPath('', 'docs'), mountPath('nas:/tank', 'docs')]).toEqual(['/mnt/nas/docs', '', 'nas:/tank'])
  const o = { dns: [{ connection: 'broken', error: 'x' }, { connection: 'pi', error: '' }], proxy: [{ connection: 'npm', error: '' }],
    certificates: [{ certificate: 'npm:3', proxy: 'other' }, { certificate: 'certs/wild', proxy: null }], new_certificate: [] } as unknown as NonNullable<AppOffers['address']>
  expect(suggestAddress({ ...emptyAddress(), name: 'a.b.c' }, o)).toMatchObject({ dns: 'pi', proxy: 'npm', certificate: 'certs/wild' })
  expect(suggestAddress(emptyAddress(), { ...o, certificates: [], new_certificate: [{ dns: 'pi', zone: 'b.c' }] }).certificate).toBe('new')
  expect(suggestAddress(emptyAddress(), { ...o, proxy: [] }).certificate).toBe('')
})

let root: Root
let box: HTMLElement
const said: unknown[][] = []
const kept: Record<string, unknown>[] = [], dropped: string[] = []
const text = () => document.body.textContent ?? ''
const button = (label: string) => [...document.querySelectorAll('button')].find((b) => b.textContent === label)
const click = (label: string) => act(async () => { button(label)!.click() })
// in steps: a render in between starts the next timer
const wait = async (ms: number) => { for (let t = 0; t < ms; t += 250) await act(async () => { await vi.advanceTimersByTimeAsync(250) }) }
const limited: Me = { kind: 'user', name: 'x', role: 'operator', scope: 'write', admin: false, machines: { docker01: ['read', 'run'] } } as unknown as Me
const viewer = { kind: 'user', name: 'x', role: 'viewer', scope: 'read', admin: false } as Me
const show = (page: React.ReactNode, me: Me | null = null) => act(async () => { root.render(<MeContext.Provider value={me}>{page}</MeContext.Provider>) })
const field = (label: string) => [...document.querySelectorAll('label')].find((l) => l.textContent?.startsWith(label))!.querySelector<HTMLInputElement>('input,select')!
const type = (label: string, value: string) => act(async () => {
  const el = field(label)
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event('input', { bubbles: true }))
})

const aset = (over: Partial<AppSetDetail> = {}): AppSetDetail => ({
  id: 'paperless', version: '1.0.0', errors: [], used_by: [], state: 'hub', name: 'Paperless', description: 'Documents', category: 'Documents', icon: 'file', homepage: '', min_proxer: '', versions: ['1.0.0'],
  set: { notes: '', ask: { port: { type: 'int', label: 'Port', help: '', default: 8000, options: [], required: false } }, needs: { database: { engine: ['postgresql'], options: ['bundled', 'existing'] } }, publish: {}, secrets: {}, machine: null } as unknown as AppSetDetail['set'],
  ...over,
})
const place = (machine: string, fits = true) => ({ machine, kind: 'vm' as const, docker: null, free_gb: 40, memory_free_mb: 4096, asked: NOW, fits, runs: false, notes: [] })
const offers = (over: Partial<AppOffers> = {}): AppOffers => ({
  machine: 'docker01', machines: [place('docker01'), place('small', false)], new_machine: null, storage: {},
  needs: { database: [{ choice: { use: 'bundled' }, label: 'In a container', ok: true, notes: [] }, { choice: { use: 'existing', machine: 'db-01' }, label: 'On db-01', ok: true, notes: [] }] },
  address: { dns: [{ connection: 'pi', zone: 'example.com', have: [], error: '' }], proxy: [{ connection: 'npm', address: null, host: null, error: '' }], certificates: [], new_certificate: [] }, ...over,
})
const preview = (over: Partial<AppPreview> = {}): AppPreview => ({
  app: spec(), set: { id: 'paperless', version: '1.0.0', name: 'Paperless' }, ok: true, errors: [], warnings: [], modules: [], address: { url: 'http://x', name: '' }, certificate: null, install_from_hub: [], services: [], secrets: [], file: 'id: docs', ...over,
})

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.useFakeTimers({ shouldAdvanceTime: true })
  for (const k of Object.keys(calls)) delete calls[k]
  said.length = 0; kept.length = 0; dropped.length = 0
  Object.assign(calls, {
    saveDraft: async (id: unknown, kind: unknown, data: unknown) => { kept.push(data as Record<string, unknown>); return { id, kind, data, left_out: [], by: 'user:x', created: NOW, updated: NOW } },
    deleteDraft: async (id: unknown) => { dropped.push(String(id)); return { ok: true } }, drafts: async () => ({ drafts: [] }),
    settings: async () => ({ default_image: 'debian-13', templates: {}, default_node: 'pve', default_storage: 'local-lvm', default_bridge: 'vmbr0' }),
    images: async () => ({ images: [{ id: 'debian-13', name: 'Debian 13', versions: [] }] }), modules: async () => [], subnets: async () => ({ subnets: [{ id: 'lan', name: 'LAN', cidr: '10.0.0.0/24', ranges: ['x'] }] }),
    baseline: async () => ({ baseline: { enabled: true, exclude: [], modules: [{ id: 'ssh', inputs: {} }] } }),
    apps: async () => ({ apps: [], broken: {} }), app: async () => app(), appSets: async () => ({ sets: [aset()] }), appSet: async (_: unknown, v: string) => aset(v ? { version: v } : {}), hub: async () => ({ sources: [], app_sets: [] }),
    appOffers: async () => offers(), previewApp: async () => preview(), saveApp: async (...a: unknown[]) => { said.push(['save', ...a]); return { ...app(), warnings: [] } },
    startJob: async (...a: unknown[]) => { said.push(['run', ...a]); return { id: 'j9' } }, jobs: async () => [],
  })
  window.location.hash = '#/apps'
  box = document.body.appendChild(document.createElement('div'))
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.useRealTimers(); vi.unstubAllGlobals() })

describe('the pages', () => {
  it('lists the apps, what is wrong first, and names a file that cannot be read', async () => {
    calls.apps = async () => ({ apps: [app({ name: 'Fine' }), app({ name: 'Down', app: spec({ id: 'down' }), status: 'failed', checks: [check('Page', 'failed')] })], broken: { odd: 'no machine' } })
    await show(<Apps />)
    expect([...document.querySelectorAll('.over-name')].map((a) => a.textContent)).toEqual(['Down', 'Fine'])
    expect(text()).toContain('apps/odd.yaml cannot be read')
    expect(button('Add app')).toBeTruthy()
    await show(<Apps />, viewer)
    expect(button('Add app')).toBeUndefined()
  })

  it('says what is switched off and still there, and takes it off', async () => {
    calls.app = async () => app({ switched_off: ['dhcp'] })
    await show(<AppPage id="docs" />)
    expect(text()).toContain('Switched off, but still on docker01: dhcp')
    await click('Set up again')
    expect(said).toEqual([['run', 'app-install', 'docs', {}]])
  })

  it('offers only what fits the state, and nothing to a viewer', async () => {
    calls.app = async () => app({ running: null, status: 'none', checks: [] })
    await show(<AppPage id="docs" />)
    await click('Install')
    expect(said).toEqual([['run', 'app-install', 'docs', {}]])
    expect(window.location.hash).toBe('#/jobs/j9')
    await show(<AppPage key="v" id="docs" />, viewer)
    expect(text()).toContain('not installed yet')
    expect([button('Install'), button('Change')]).toEqual([undefined, undefined])
  })

  it('backs up before an update unless told not to', async () => {
    calls.app = async () => app({ app: spec({ version: '1.1.0' }) })
    await show(<AppPage id="docs" />)
    await click('Install 1.1.0')
    const tick = document.querySelector<HTMLInputElement>('.modal input[type=checkbox]')!
    expect(tick.checked).toBe(true)
    await act(async () => tick.click())
    await click('Update')
    expect(said).toEqual([['run', 'app-install', 'docs', { backup: false }]])
  })

  it('gets a newer version from the hub and goes on with the update', async () => {
    calls.hub = async () => ({ sources: [], app_sets: [{ ...aset(), latest: '1.2.0', update: '1.2.0', compatible: true }] })
    calls.hubInstallAppSet = async (...a) => { said.push(a); return {} }
    calls.apps = async () => ({ apps: [app()], broken: {} })
    await show(<Apps />)
    expect(text()).toContain('version 1.2.0 is there')
    await show(<AppPage id="docs" />)
    await click('Update to 1.2.0')
    expect(said).toEqual([['paperless', '1.2.0']])
    expect(window.location.hash).toBe('#/apps/docs/edit/1.2.0')
  })

  it('removes a version no app uses, from the look inside', async () => {
    vi.stubGlobal('confirm', () => true)
    const older = aset({ version: '0.9.0' })
    calls.appSets = async () => ({ sets: [aset({ used_by: ['docs'] }), older] })
    calls.deleteAppSet = async (...a) => { said.push(a); return { ok: true } }
    await show(<PickSet />)
    await click('Look inside Paperless')
    expect(text()).toContain('used by docs')
    expect(button('Remove version 1.0.0')).toBeUndefined()
    await click('Remove version 0.9.0')
    expect(said).toEqual([['paperless', '0.9.0']])
    expect(text()).toContain('Paperless 0.9.0 is no longer in the workspace.')
  })

  it('fetches an app from the hub before the form', async () => {
    calls.appSets = async () => ({ sets: [] })
    calls.hub = async () => ({ sources: [], app_sets: [{ ...aset(), latest: '1.0.0', compatible: true }] })
    calls.hubInstallAppSet = async (...a) => { said.push(a); return {} }
    await show(<PickSet />)
    await act(async () => { document.querySelector<HTMLButtonElement>('.app-pick button')!.click() })
    expect(said).toEqual([['paperless', '1.0.0']])
    expect(window.location.hash).toBe('#/apps/new/paperless')
  })
})

describe('the form', () => {
  it('fills in what fits and saves and installs it', async () => {
    await show(<AppForm set="paperless" />)
    await wait(1500)
    expect(document.querySelector<HTMLInputElement>('.choice.picked input')!.checked).toBe(true)
    await type('Name', 'My papers')
    await type('DNS name', 'docs.example.com')
    await wait(1500)
    await click('Save and install')
    expect(said[0].slice(0, 4)).toEqual(['save', expect.objectContaining({
      id: 'my-papers', machine: 'docker01', needs: { database: { use: 'bundled' } }, address: expect.objectContaining({ name: 'docs.example.com', dns: 'pi', proxy: 'npm' }),
    }), true, false])
    expect(said[1]).toEqual(['run', 'app-install', 'my-papers', {}])
  })

  it('makes a machine for the app, in one save', async () => {
    calls.appOffers = async (b: unknown) => offers({ machine: (b as { machine?: string }).machine ?? 'docker01', new_machine: { cores: 4, memory_mb: 4096, root_gb: 40 } })
    await show(<AppForm set="paperless" />)
    await wait(1500)
    await act(async () => { [...document.querySelectorAll('.choice')].find((l) => l.textContent?.startsWith('A new machine'))!.querySelector('input')!.click() })
    expect(field('Name of the machine').value).toBe('paperless')
    expect(text()).toContain('The rollout builds it first')
    await type('Name of the machine', 'docs01')
    await wait(1500)
    expect(text()).toContain('This will be created')
    const facts = Object.fromEntries([...document.querySelectorAll('.will-create dt')].map((dt) => [dt.textContent, dt.nextElementSibling!.textContent]))
    expect(facts).toMatchObject({ Image: 'Debian 13 built first, which takes some minutes', 'From the baseline': 'ssh', 'Virtual machine': expect.stringContaining('4 vCPU · 4 GB · 40 GB') })
    await click('Create and install')
    const [, app, , , , machine] = said[0] as [string, AppSpec, boolean, boolean, null, VM]
    expect([app.machine, machine.name, machine.memory_mb, machine.image]).toEqual(['docs01', 'docs01', 4096, 'debian-13'])
    expect(said[1]).toEqual(['run', 'app-install', 'paperless', {}])
    // the draft held the machine too, and is gone with the save
    expect((kept.at(-1)!.new_machine as VM).name).toBe('docs01')
    expect(dropped).toHaveLength(1)
  })

  it('goes on with a draft and asks for its passwords again', async () => {
    calls.draft = async () => ({ id: 'd1', kind: 'app', data: { ...spec({ id: 'papers', name: 'Papers', set: 'paperless', machine: 'docker01', address: emptyAddress() }), new_machine: null }, left_out: ['Mail password'], by: 'user:x', created: NOW, updated: NOW })
    await show(<AppForm draft="d1" />)
    await wait(1500)
    expect(field('Name').value).toBe('Papers')
    expect(text()).toContain('Type this one again: Mail password')
    expect(kept).toHaveLength(0)  // opening it changes nothing
    await click('Save only')
    expect(said[0][1]).toMatchObject({ id: 'papers', machine: 'docker01' })
    expect(dropped).toEqual(['d1'])
  })

  it('keeps what is taken off apart from what is set up', async () => {
    const row = (name: string, state: 'app' | 'remove') => ({ module: name, machine: 'docker01', name, state, from_hub: false, steps: [] })
    calls.previewApp = async () => preview({ modules: [row('Core', 'app'), row('DHCP', 'remove')] })
    await show(<AppForm set="paperless" />)
    await wait(1500)
    const facts = Object.fromEntries([...document.querySelectorAll('.app-plan dt')].map((dt) => [dt.textContent, dt.nextElementSibling!.textContent]))
    expect(facts).toMatchObject({ 'Set up': 'Core on docker01', 'Take off': 'DHCP on docker01' })
  })

  it('does not save with an error, nor over something else without a yes', async () => {
    calls.previewApp = async () => preview({ ok: false, errors: ['port 8000 is taken'] })
    await show(<AppForm set="paperless" />)
    await wait(1500)
    expect(text()).toContain('port 8000 is taken')
    expect(button('Save only')!.disabled).toBe(true)
    calls.previewApp = async () => preview({ address: { url: '', name: 'x', conflicts: ['belongs to somebody'] } })
    await type('Name', 'Other')
    await wait(1500)
    expect(button('Save only')!.disabled).toBe(true)
    await act(async () => { [...document.querySelectorAll('label')].find((l) => l.textContent?.includes('Take over'))!.querySelector('input')!.click() })
    await click('Save only')
    expect(said).toHaveLength(1)
    expect(said[0][3]).toBe(true)
  })

  it('saves an update without starting it', async () => {
    await show(<AppForm id="docs" version="1.1.0" />)
    await wait(1500)
    expect(button('Save and install')).toBeUndefined()
    await click('Save version 1.1.0')
    expect(said).toEqual([['save', expect.objectContaining({ id: 'docs', version: '1.1.0' }), false, false, null, null]])
    expect(window.location.hash).toBe('#/apps/docs')
  })

  it('takes a module of the machine over only with a yes for each value it does not keep', async () => {
    const takes = {
      modules: [{ module: 'git', machine: 'docker01' }], values: { port: 8080 }, confirm: ['git/registry_url'],
      changes: [{ name: 'git/registry_url', module: 'git', input: 'registry_url', label: 'Registry', old: 'https://reg.lab', new: '', secret: false, confirm: true },
        { name: 'git/jobs', module: 'git', input: 'jobs', label: 'Jobs', old: 1, new: 2, secret: false, confirm: false }],
      secrets: [{ name: 'inputs/_app.paperless/root', module: 'git', input: 'root', state: 'kept' as const }],
    }
    calls.previewApp = async () => preview({ takes_over: takes, modules: [{ module: 'git', machine: 'docker01', name: 'Git', state: 'app', from_hub: false, steps: [] }] })
    await show(<AppForm set="paperless" />)
    await wait(1500)
    expect(text()).toContain('Git is in the module list of docker01.')
    expect(text()).toContain('Registry https://reg.lab → becomes not set')
    expect(text()).toContain('keeps using the stored password')
    expect(document.querySelector<HTMLInputElement>('input[type=number]')!.value).toBe('8080')  // what the machine has is filled in
    const tick = (label: string) => act(async () => { [...document.querySelectorAll('label')].find((l) => l.textContent?.includes(label))!.querySelector('input')!.click() })
    await tick('part of this app')
    expect(button('Save only')!.disabled).toBe(true)
    await tick('Registry')
    await click('Save only')
    expect(said[0].slice(2)).toEqual([true, false, { drop: ['git/registry_url'] }, null])
  })

  it('has no address for an account that reaches only some machines', async () => {
    calls.appOffers = async () => offers({ address: null, machines: [place('docker01')] })
    await show(<AppForm set="paperless" />, limited)
    await wait(1500)
    expect(text()).toContain('Only an administrator can give it a DNS name')
    expect(button('Save and install')!.disabled).toBe(false)
  })
})

it('shows one state: that it does not answer, without a green "Ready" above it', () => {
  const own = (state: string) => ({ id: 'x', machine: 'web', state, reason: '', next: null, busy: null, run: null }) as never
  const text = (a: AppOut, state: string) => renderToStaticMarkup(<AppNow s={appLook(a, own(state))} own={own(state)} />).replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim()
  expect(text(app({ status: 'failed', checks: [{ ...check('Page', 'failed'), since: null }] }), 'ready')).toBe('does not answer')
  expect(text(app(), 'ready')).toBe('answers in 12 ms')
  expect(text(app(), 'changes')).toBe('Changes open answers in 12 ms')
  expect(text(app({ status: 'none', checks: [] }), 'ready')).toBe('Ready installed, nothing checks it')
})
