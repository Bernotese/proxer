import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import NeedsModule from '../components/NeedsModule'
import Setup, { SETUP_SEEN } from '../components/Setup'
import { cmpVersion, diffLineClass, moduleUse, sourceLabel } from '../hub'
import { MeContext } from '../me'
import type { Me } from '../types'
import { BaseSetup, HubModuleDialog, HubView, RemoveModuleDialog, UploadDialog } from './Hub'
import { catalog, composePreview, dockerPreview, emptyCatalog, INDEX_URL, nginxPreview, workspaceModule } from './hubFixtures'

const calls = vi.hoisted(() => ({
  integrationTypes: vi.fn(async () => [] as unknown[]), hub: vi.fn(), hubRefresh: vi.fn(), hubModule: vi.fn(), hubInstall: vi.fn(), hubUpdate: vi.fn(), hubRemove: vi.fn(),
  hubInstallSet: vi.fn(), hubAddImage: vi.fn(), hubUpload: vi.fn(), deleteModule: vi.fn(), modules: vi.fn(), images: vi.fn(), machines: vi.fn(), usage: vi.fn(), vms: vi.fn(), hosts: vi.fn(),
}))
vi.mock('../api', () => {
  class ApiError extends Error {
    status: number
    usedBy?: string[]
    constructor(message: string, status: number) { super(message); this.status = status }
  }
  return { api: calls, ApiError }
})
const { ApiError } = await import('../api')

let root: Root
let host: HTMLElement
const operator: Me = { kind: 'user', name: 'ops', role: 'operator', scope: 'write', admin: false }
const viewer: Me = { kind: 'user', name: 'eve', role: 'viewer', scope: 'read', admin: false }
const show = (ui: ReactNode, me: Me = operator) => act(async () => root.render(<MeContext.Provider value={me}>{ui}</MeContext.Provider>))
const text = () => document.body.textContent ?? ''
const button = (label: string | RegExp) => Array.from(document.querySelectorAll<HTMLButtonElement>('button'))
  .find((b) => (typeof label === 'string' ? b.textContent?.trim() === label : label.test(b.textContent ?? '')))
const click = (el: Element | undefined | null) => { if (!el) throw new Error('nothing to click'); return act(async () => { (el as HTMLElement).click() }) }
const cards = () => Array.from(document.querySelectorAll('.hub-card strong')).map((x) => x.textContent)
const choose = (label: string, value: string) => act(async () => {
  const el = document.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`)!
  el.value = value
  el.dispatchEvent(new Event('change', { bubbles: true }))
})
const type = (el: HTMLInputElement, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event('input', { bubbles: true }))
})

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  Object.values(calls).forEach((c) => c.mockReset())
  calls.hub.mockResolvedValue(catalog)
  calls.machines.mockResolvedValue([])
  calls.usage.mockResolvedValue({ used_by: [], uses: [] })
  localStorage.clear()
  const overlays = document.createElement('div')
  overlays.id = 'overlays'
  host = document.createElement('div')
  document.body.append(host, overlays)
  root = createRoot(host)
})
afterEach(async () => {
  await act(async () => root.unmount())
  document.body.innerHTML = ''
})

describe('hub helpers', () => {
  it('compares versions by their numbers, a whole number counting as n.0.0', () => {
    expect(cmpVersion('1.10.0', '1.9.3')).toBeGreaterThan(0)
    expect(cmpVersion('1.0.0', '1.0.0')).toBe(0)
    expect(cmpVersion(2, '2.0.0')).toBe(0)
    expect(cmpVersion('0.9.9', 1)).toBeLessThan(0)
  })
  it('names a source: the hub by its name, the snapshot, an upload', () => {
    expect(sourceLabel(INDEX_URL, catalog.sources)).toBe('Proxer Hub')
    expect(sourceLabel(INDEX_URL)).toBe('raw.githubusercontent.com')
    expect(sourceLabel('bundled')).toBe('the snapshot inside Proxer')
    expect(sourceLabel('upload')).toBe('an uploaded archive')
    expect(sourceLabel(null)).toBe('this workspace')
  })
  it('reads a used_by entry as kind, name and where to go', () => {
    expect(moduleUse('vm:web-01')).toEqual({ kind: 'Machine', name: 'web-01', href: '#/vms/web-01', icon: 'server' })
    expect(moduleUse('host:nas')).toMatchObject({ kind: 'Host', name: 'nas', href: '#/hosts/nas' })
    expect(moduleUse('job:nightly')).toMatchObject({ kind: 'Job', name: 'nightly', href: '#/jobs/def/nightly' })
    expect(moduleUse('image:ubuntu-24.04')).toMatchObject({ kind: 'Image', name: 'ubuntu-24.04', href: '#/images' })
    expect(moduleUse('baseline')).toMatchObject({ kind: 'Baseline', href: '#/modules/~baseline' })
    // a form this UI does not know is shown as it came
    expect(moduleUse('pool:x')).toEqual({ kind: '', name: 'pool:x', icon: 'link' })
  })
  it('classes the lines of a unified diff', () => {
    expect(['--- a', '+++ b', '@@ -1 +1 @@', '+new', '-old', ' same'].map(diffLineClass))
      .toEqual(['diff-file', 'diff-file', 'diff-hunk', 'diff-add', 'diff-del', undefined])
  })
})

describe('hub view', () => {
  it('lists the hub by category with the state of what is in the workspace', async () => {
    await show(<HubView onChanged={() => {}} />)
    expect(cards()).toHaveLength(catalog.modules.length)
    const docker = Array.from(document.querySelectorAll('.hub-card')).find((c) => c.textContent?.includes('Docker Engine'))!
    expect(docker.textContent).toContain('hub')
    expect(docker.textContent).toContain('update 1.1.0')
    expect(docker.querySelector('button')?.textContent).toBe('Update to 1.1.0')
    const nginx = Array.from(document.querySelectorAll('.hub-card')).find((c) => c.textContent?.includes('reverse proxy'))!
    expect(nginx.textContent).toContain('modified')
    const motd = Array.from(document.querySelectorAll('.hub-card')).find((c) => c.textContent?.includes('greeting'))!
    expect(motd.textContent).toContain('own module')
    // a module this Proxer cannot run says why and offers nothing
    const wg = Array.from(document.querySelectorAll('.hub-card')).find((c) => c.textContent?.includes('WireGuard'))!
    expect(wg.textContent).toContain('needs Proxer 0.20.0')
    expect(wg.querySelector('button')).toBeNull()
    expect(text()).toContain('Proxer Hub')
  })

  it('searches and filters by category and by state', async () => {
    await show(<HubView onChanged={() => {}} />)
    await type(document.querySelector<HTMLInputElement>('input.search')!, 'compose')
    expect(cards()).toEqual(['Docker', 'Compose app'].sort((a, b) => a.localeCompare(b)))
    await type(document.querySelector<HTMLInputElement>('input.search')!, '')
    await choose('Category', 'Web')
    expect(cards()).toEqual(['Caddy', 'Nginx'])
    await choose('Show', 'updates')
    expect(cards()).toEqual(['Nginx'])
    await choose('Category', '')
    expect(cards()).toEqual(['Docker', 'Nginx'])
    await type(document.querySelector<HTMLInputElement>('input.search')!, 'nothing-like-this')
    expect(text()).toContain('No module in the hub matches')
  })

  it('says when the snapshot stands in for a hub that cannot be reached', async () => {
    calls.hub.mockResolvedValue({ ...catalog, sources: [{ ...catalog.sources[0], ok: false, error: 'timed out', bundled: true, fetched_at: null }] })
    await show(<HubView onChanged={() => {}} />)
    expect(text()).toContain('could not be reached: timed out')
    expect(text()).toContain('snapshot inside Proxer stands in')
  })

  it('reads the hub again on Refresh', async () => {
    calls.hubRefresh.mockResolvedValue({ ...catalog, modules: catalog.modules.slice(0, 2) })
    await show(<HubView onChanged={() => {}} />)
    await click(button(/Refresh/))
    expect(calls.hubRefresh).toHaveBeenCalledTimes(1)
    expect(cards()).toHaveLength(2)
  })

  it('shows steps and commands before an install and installs the previewed version', async () => {
    const changed = vi.fn()
    calls.hubModule.mockResolvedValue(composePreview)
    calls.hubInstall.mockResolvedValue({ installed: [{ id: 'docker', version: '1.1.0' }, { id: 'compose-app', version: '1.0.0' }], commit: 'abc' })
    await show(<HubView onChanged={changed} />)
    await click(button('Preview & install'))
    expect(calls.hubModule).toHaveBeenCalledWith('compose-app', undefined)
    expect(text()).toContain('/opt/stacks/Stack name')
    await click(button(/^Steps/))
    expect(text()).toContain('Start the stack')
    expect(text()).toContain('Needs docker, not in the workspace yet')
    await click(button(/^Commands on guests/))
    expect(document.querySelector('.modal pre.code')?.textContent).toContain('docker compose up -d')
    await click(button('Install 1.0.0'))
    expect(calls.hubInstall).toHaveBeenCalledWith('compose-app', '1.0.0')
    expect(document.querySelector('.modal')).toBeNull()
    expect(text()).toContain('Installed Compose app 1.0.0, and what it needs: docker.')
    expect(changed).toHaveBeenCalledTimes(1)
    expect(calls.hub).toHaveBeenCalledTimes(2)

    // the next thing after an install: a machine to put the module on
    calls.vms.mockResolvedValue([
      { vm: { name: 'web01' }, modules_effective: [] }, { vm: { name: 'shop' }, modules_effective: [{ id: 'compose-app' }] },
      { vm: { name: 'home', appliance: true }, modules_effective: [] }])
    calls.hosts.mockResolvedValue({ hosts: [{ host: { name: 'pi' }, modules_effective: [] }] })
    await click(button('Add to a machine…'))
    const radios = () => Array.from(document.querySelectorAll<HTMLInputElement>('.modal input[type=radio]'))
    expect(radios().map((r) => r.disabled)).toEqual([false, true, true, false])
    expect(document.querySelector('.modal')!.textContent).toContain('runs it already')
    expect(button('Open its modules')!.disabled).toBe(true)
    await click(radios()[3])
    await click(button('Open its modules'))
    expect(window.location.hash).toBe('#/hosts/pi/add-module/compose-app')
    expect(document.querySelector('.modal')).toBeNull()
  })

  it('installs several modules at once and lists what is missing first', async () => {
    calls.hubInstallSet.mockResolvedValue({ installed: [], images: ['debian-13'], commit: 'abc' })
    await show(<HubView onChanged={() => {}} />)
    expect(text()).not.toMatch(/\bsets?\b/i)
    expect(text()).not.toContain('Base setup')  // the baseline offers it
    await click(button('Install 1 part…'))
    const rows = Array.from(document.querySelectorAll('.hub-set-list li')).map((li) => li.textContent)
    expect(rows.find((r) => r?.includes('Docker Engine'))).toContain('in the workspace (1.0.0)')
    await click(button('Install 1 part'))
    // the baseline is an offer, off unless ticked
    expect(calls.hubInstallSet).toHaveBeenCalledWith('web', { images: true, baseline: false })
    expect(text()).toContain('Web server: installed 1 image (debian-13).')
    expect(text()).not.toContain('baseline:')
  })

  it('has no section for that when only the base setup is left', async () => {
    calls.hub.mockResolvedValue({ ...catalog, sets: catalog.sets.filter((s) => s.id === 'base') })
    await show(<HubView onChanged={() => {}} />)
    expect(text()).not.toContain('Several modules at once')
  })

  it('says where an application is that somebody searches here', async () => {
    calls.hub.mockResolvedValue({ ...catalog, app_sets: [{ id: 'immich', name: 'Immich', description: 'Photos', images: [], installed: [], versions: [] }] })
    await show(<HubView onChanged={() => {}} />)
    expect(text()).not.toContain('Immich')
    await type(document.querySelector<HTMLInputElement>('input[type="search"], .search')!, 'immi')
    expect(text()).toContain('Immich is an app: set it up under Apps.')
  })

  it('adds the base setup to the baseline, and is gone when everything is in it', async () => {
    calls.hubInstallSet.mockResolvedValue({ installed: [{ id: 'disks', version: '1.0.0' }], images: [], baseline: ['disks', 'ssh-hardening'], commit: 'abc' })
    const done = vi.fn()
    await show(<BaseSetup inBaseline={['timezone', 'apt']} onDone={done} />)
    await click(button('Add the base setup'))
    const rows = Array.from(document.querySelectorAll('.hub-set-list li')).map((li) => li.textContent)
    expect(rows.find((r) => r?.includes('Timezone'))).toContain('in the baseline')
    expect(rows.find((r) => r?.includes('Data disks'))).toContain('installs 1.0.0')
    await click(button('Install and put into the baseline'))
    expect(calls.hubInstallSet).toHaveBeenCalledWith('base', { images: false, baseline: true })
    expect(done).toHaveBeenCalledWith('Base setup: installed 1 module (disks). Put into the baseline: disks, ssh-hardening.')
    await show(<BaseSetup inBaseline={['timezone', 'apt', 'disks', 'ssh-hardening']} onDone={done} />)
    expect(button('Add the base setup')).toBeUndefined()
  })

  it('gives a viewer the preview but no button that writes', async () => {
    calls.hubModule.mockResolvedValue(composePreview)
    await show(<HubView onChanged={() => {}} />, viewer)
    expect(button(/Upload archive/)).toBeUndefined()
    await click(button('Preview & install'))
    expect(text()).toContain('Read-only')
    expect(button('Install 1.0.0')).toBeUndefined()
  })
})

describe('update of a hub module', () => {
  it('opens on the diff and updates an unchanged module without a question', async () => {
    const done = vi.fn()
    calls.hubModule.mockResolvedValue(dockerPreview)
    calls.hubUpdate.mockResolvedValue({ id: 'docker', version: '1.1.0', state: 'hub', commit: 'abc' })
    await show(<HubModuleDialog id="docker" version="1.1.0" onClose={() => {}} onDone={done} />)
    expect(calls.hubModule).toHaveBeenCalledWith('docker', '1.1.0')
    expect(document.querySelectorAll('.diff-add').length).toBeGreaterThan(0)
    expect(document.querySelectorAll('.diff-del').length).toBe(1)
    expect(text()).toContain('1 file unchanged: README.md')
    expect(document.querySelector('.hub-choice')).toBeNull()
    await click(button('Update to 1.1.0'))
    expect(calls.hubUpdate).toHaveBeenCalledWith('docker', { version: '1.1.0' })
    expect(done).toHaveBeenCalledWith('Docker is now version 1.1.0.')
  })

  it('asks a modified module which version to keep before it does anything', async () => {
    const done = vi.fn()
    calls.hubModule.mockResolvedValue(nginxPreview)
    calls.hubUpdate.mockResolvedValue({ id: 'nginx', version: '1.2.0', state: 'modified', commit: 'abc' })
    await show(<HubModuleDialog id="nginx" onClose={() => {}} onDone={done} />)
    expect(text()).toContain('You changed this module')
    expect(button('Update to 1.2.0')?.disabled).toBe(true)
    const [replace, keep] = Array.from(document.querySelectorAll<HTMLInputElement>('.hub-choice input'))
    await click(replace)
    expect(button('Update to 1.2.0')?.disabled).toBe(false)
    await click(keep)
    await click(button('Keep mine, mark as 1.2.0'))
    expect(calls.hubUpdate).toHaveBeenCalledWith('nginx', { version: '1.2.0', mode: 'keep' })
    expect(done).toHaveBeenCalledWith('Kept your Nginx; it now counts as version 1.2.0.')
  })

  it('names the hub a version comes from when the page did not load the catalog', async () => {
    calls.hubModule.mockResolvedValue(dockerPreview)
    await show(<HubModuleDialog id="docker" onClose={() => {}} onDone={() => {}} />)
    expect(text()).toContain('From Proxer Hub')
  })

  it('puts a modified module back as the hub delivered its version', async () => {
    const done = vi.fn()
    calls.hubModule.mockResolvedValue({ ...nginxPreview, installed: { version: nginxPreview.version, state: 'modified' } })
    calls.hubUpdate.mockResolvedValue({ id: 'nginx', version: '1.2.0', state: 'hub', installed: [], commit: 'abc' })
    await show(<HubModuleDialog id="nginx" onClose={() => {}} onDone={done} />)
    expect(text()).toContain('This version is in the workspace, with your changes')
    await click(button("Drop my changes, back to the hub's 1.2.0"))
    expect(calls.hubUpdate).toHaveBeenCalledWith('nginx', { version: '1.2.0', mode: 'replace' })
    expect(done).toHaveBeenCalledWith('Nginx is back as the hub delivered 1.2.0.')
  })

  it('names the requirements an update brought', async () => {
    const done = vi.fn()
    calls.hubModule.mockResolvedValue(dockerPreview)
    calls.hubUpdate.mockResolvedValue({ id: 'docker', version: '1.1.0', state: 'hub', installed: [{ id: 'apt', version: '1.0.0' }], commit: 'abc' })
    await show(<HubModuleDialog id="docker" onClose={() => {}} onDone={done} />)
    await click(button('Update to 1.1.0'))
    expect(done).toHaveBeenCalledWith('Docker is now version 1.1.0. Also installed, because it needs them: apt.')
  })

  it('keeps the dialog open and shows why when the update is refused', async () => {
    calls.hubModule.mockResolvedValue(dockerPreview)
    calls.hubUpdate.mockRejectedValue(new ApiError('another job is still running', 409))
    await show(<HubModuleDialog id="docker" onClose={() => {}} onDone={() => { throw new Error('not done') }} />)
    await click(button('Update to 1.1.0'))
    expect(document.querySelector('[role="alert"]')?.textContent).toContain('another job is still running')
    expect(button('Update to 1.1.0')?.disabled).toBe(false)
  })

  it('offers nothing for a module of your own with the same id', async () => {
    calls.hubModule.mockResolvedValue({ ...composePreview, installed: { version: '3.0.0', state: 'own' } })
    await show(<HubModuleDialog id="compose-app" onClose={() => {}} onDone={() => {}} />)
    expect(text()).toContain('A module of your own with the id compose-app')
    expect(document.querySelector('.modal button.primary')).toBeNull()
  })
})

describe('remove', () => {
  const hubState = { state: 'hub' as const, version: '1.0.0', source: INDEX_URL, update: null }
  it('removes an unused hub module through the hub', async () => {
    const removed = vi.fn()
    calls.hubRemove.mockResolvedValue({ removed: 'docker', commit: 'abc' })
    await show(<RemoveModuleDialog m={workspaceModule('docker', 'Docker', hubState)} onClose={() => {}} onRemoved={removed} />)
    expect(text()).toContain('It stays in the hub and can be installed again.')
    await click(button(/Remove & commit/))
    expect(calls.hubRemove).toHaveBeenCalledWith('docker')
    expect(calls.deleteModule).not.toHaveBeenCalled()
    expect(removed).toHaveBeenCalled()
  })

  it('names a job that still lists a module of your own, and leaves the choice', async () => {
    calls.usage.mockResolvedValue({ uses: [], used_by: [{ kind: 'vm', id: 'web-01', how: [] }, { kind: 'job', id: 'nightly', how: ['step 1'] }] })
    await show(<RemoveModuleDialog m={workspaceModule('mine', 'Mine', { state: 'own', version: null, source: null, update: null })} onClose={() => {}} onRemoved={() => {}} />)
    expect(document.querySelector('.hub-used')?.textContent).toBe('job nightlystep 1')
    expect(document.querySelector('.hub-used a')?.getAttribute('href')).toBe('#/jobs/def/nightly')
    expect(button(/Remove & commit/)).toBeTruthy()
  })

  it('warns about a module that needs it, and leaves the choice', async () => {
    calls.usage.mockResolvedValue({ uses: [], used_by: [{ kind: 'module', id: 'compose-app', how: ['requires it'] }] })
    await show(<RemoveModuleDialog m={workspaceModule('docker', 'Docker', hubState)} onClose={() => {}} onRemoved={() => {}} />)
    expect(document.querySelector('.modal .warn')?.textContent).toBe('A module needs Docker: a machine with compose-app lacks what it builds on until Docker is back.')
    expect(button(/Remove & commit/)).toBeTruthy()
  })

  it('offers no hub to an account that is limited to some machines', async () => {
    calls.modules.mockResolvedValue([])
    await show(<NeedsModule id="ssl">It needs ssl.</NeedsModule>, { ...operator, machines: { 'web-01': ['read'] } })
    expect(document.querySelector('.needs-module')?.textContent).toContain('ssl')
    expect(document.querySelector('.needs-module a, .needs-module button')).toBeNull()
  })

  it('shows where a module is used instead of a remove button', async () => {
    calls.machines.mockResolvedValue([{ kind: 'vm', name: 'web-01', tags: [], address: null }, { kind: 'host', name: 'nas', tags: [], address: '10.0.0.9' }])
    await show(<RemoveModuleDialog m={workspaceModule('docker', 'Docker', hubState, { used_by: ['web-01', 'nas'], in_baseline: true })} onClose={() => {}} onRemoved={() => {}} />)
    expect(Array.from(document.querySelectorAll('.hub-used li')).map((li) => li.textContent)).toEqual(['Baselineevery machine that takes it', 'Machineweb-01', 'Hostnas'])
    expect(Array.from(document.querySelectorAll('.hub-used a')).map((a) => a.getAttribute('href'))).toEqual(['#/modules/~baseline', '#/vms/web-01', '#/hosts/nas'])
    expect(button(/Remove & commit/)).toBeUndefined()
    expect(calls.hubRemove).not.toHaveBeenCalled()
  })

  it('lists what the API names when it refuses (a job, an image)', async () => {
    const err = new ApiError('module docker is still in use', 409)
    err.usedBy = ['vm:web-01', 'host:nas', 'baseline', 'job:nightly', 'image:ubuntu-24.04']
    calls.hubRemove.mockRejectedValue(err)
    const removed = vi.fn()
    await show(<RemoveModuleDialog m={workspaceModule('docker', 'Docker', hubState)} onClose={() => {}} onRemoved={removed} />)
    await click(button(/Remove & commit/))
    expect(document.querySelector('[role="alert"]')).toBeNull()
    expect(Array.from(document.querySelectorAll('.hub-used li')).map((li) => li.textContent))
      .toEqual(['Machineweb-01', 'Hostnas', 'Baselineevery machine that takes it', 'Jobnightly', 'Imageubuntu-24.04'])
    expect(Array.from(document.querySelectorAll('.hub-used a')).map((a) => a.getAttribute('href')))
      .toEqual(['#/vms/web-01', '#/hosts/nas', '#/modules/~baseline', '#/jobs/def/nightly', '#/images'])
    expect(removed).not.toHaveBeenCalled()
    expect(button(/Remove & commit/)).toBeUndefined()
  })

  it('deletes a module of your own through the modules route', async () => {
    calls.deleteModule.mockResolvedValue({ ok: true, note: '' })
    await show(<RemoveModuleDialog m={workspaceModule('motd', 'MOTD', { state: 'own', version: null, source: null, update: null })} onClose={() => {}} onRemoved={() => {}} />)
    await click(button(/Remove & commit/))
    expect(calls.deleteModule).toHaveBeenCalledWith('motd')
    expect(calls.hubRemove).not.toHaveBeenCalled()
  })
})

describe('upload', () => {
  const pick = (file: File) => act(async () => {
    const input = document.querySelector<HTMLInputElement>('input[type="file"]')!
    Object.defineProperty(input, 'files', { value: [file], configurable: true })
    input.dispatchEvent(new Event('change', { bubbles: true }))
  })
  it('uploads the archive, and replaces an existing module only after a tick', async () => {
    const done = vi.fn()
    const file = new File(['x'], 'motd-1.0.0.tar.gz', { type: 'application/gzip' })
    calls.hubUpload.mockRejectedValueOnce(new ApiError('module motd exists', 409))
      .mockResolvedValueOnce({ installed: [{ id: 'motd', version: '1.0.0' }], commit: 'abc' })
    await show(<UploadDialog onClose={() => {}} onDone={done} />)
    expect(button('Upload & install')?.disabled).toBe(true)
    await pick(file)
    await click(button('Upload & install'))
    expect(calls.hubUpload).toHaveBeenLastCalledWith(file, false)
    expect(text()).toContain('module motd exists')
    expect(button('Replace & commit')?.disabled).toBe(true)
    await click(document.querySelector('.modal input[type="checkbox"]'))
    await click(button('Replace & commit'))
    expect(calls.hubUpload).toHaveBeenLastCalledWith(file, true)
    expect(done).toHaveBeenCalledWith('Installed from the archive: motd 1.0.0.')
  })

  it('shows what is wrong with an archive the API refuses', async () => {
    calls.hubUpload.mockRejectedValue(new ApiError('archive has a link: motd/evil', 400))
    await show(<UploadDialog onClose={() => {}} onDone={() => { throw new Error('not done') }} />)
    await pick(new File(['x'], 'bad.tar.gz'))
    await click(button('Upload & install'))
    expect(text()).toContain('archive has a link: motd/evil')
    expect(document.querySelector('.modal input[type="checkbox"]')).toBeNull()
  })
})

describe('a feature that needs a module', () => {
  it('says nothing while the module is in the workspace', async () => {
    calls.modules.mockResolvedValue([workspaceModule('ssl', 'TLS certificate', undefined)])
    await show(<NeedsModule id="ssl">A certificate gets onto a machine through the module ssl.</NeedsModule>)
    expect(text()).toBe('')
  })

  it('offers the install from the hub in place, with the preview, and says when it is done', async () => {
    const installed = vi.fn()
    calls.modules.mockResolvedValue([workspaceModule('motd', 'MOTD', undefined)])
    calls.hubModule.mockResolvedValue({ ...composePreview, id: 'ssl', requires_missing: [], module: { ...composePreview.module, id: 'ssl', name: 'TLS certificate' } })
    calls.hubInstall.mockResolvedValue({ installed: [{ id: 'ssl', version: '1.0.0' }], commit: 'abc' })
    await show(<NeedsModule id="ssl" onInstalled={installed}>A certificate gets onto a machine through the module ssl.</NeedsModule>)
    expect(document.querySelector('[role="note"]')?.textContent).toContain('The module ssl is not in the workspace yet.')
    await click(button('Install from the hub…'))
    expect(calls.hubModule).toHaveBeenCalledWith('ssl', undefined)
    expect(calls.hubInstall).not.toHaveBeenCalled()
    await click(button('Install 1.0.0'))
    expect(calls.hubInstall).toHaveBeenCalledWith('ssl', '1.0.0')
    expect(installed).toHaveBeenCalledTimes(1)
    expect(document.querySelector('[role="note"]')).toBeNull()
    expect(document.querySelector('[role="status"]')?.textContent).toBe('Installed TLS certificate 1.0.0.')
  })

  it('points a viewer to the hub instead of offering the install', async () => {
    calls.modules.mockResolvedValue([])
    await show(<NeedsModule id="disks">Data disks are set up by the module disks.</NeedsModule>, viewer)
    expect(button('Install from the hub…')).toBeUndefined()
    expect(document.querySelector('[role="note"] a')?.getAttribute('href')).toBe('#/modules/~hub')
  })

  it('stays quiet when the module list cannot be read', async () => {
    calls.modules.mockRejectedValue(new Error('offline'))
    await show(<NeedsModule id="disks">Data disks are set up by the module disks.</NeedsModule>)
    expect(text()).toBe('')
  })
})

describe('setup step', () => {
  const empty = () => { calls.modules.mockResolvedValue([]); calls.images.mockResolvedValue({ images: [], error: null }); calls.hub.mockResolvedValue(emptyCatalog) }

  it('offers the base setup and an image in an empty workspace and does both with one click', async () => {
    empty()
    calls.hubInstallSet.mockResolvedValue({ installed: emptyCatalog.sets[0].modules.map((id) => ({ id, version: '1.0.0' })), images: [], baseline: emptyCatalog.sets[0].modules, commit: 'abc' })
    calls.hubAddImage.mockResolvedValue({ id: 'ubuntu-24.04', version: '1.1.0', default: true, commit: 'def' })
    await show(<Setup />)
    expect(text()).toContain('Set up this workspace')
    expect(text()).toContain('Base setup')
    expect(document.querySelector<HTMLInputElement>('.setup-image.active input')?.checked).toBe(true)
    expect(document.querySelector('.setup-image.active')?.textContent).toContain('Ubuntu 24.04')
    await click(button('Install it and add the image'))
    expect(calls.hubInstallSet).toHaveBeenCalledWith('base', { baseline: true })
    expect(calls.hubAddImage).toHaveBeenCalledWith('ubuntu-24.04', true)
    expect(text()).toContain('Installed 4 modules from the hub and put them into the baseline.')
    expect(text()).toContain('it is the default image')
    expect(localStorage.getItem(SETUP_SEEN)).toBe('1')
    await click(button('Open Images'))
    expect(window.location.hash).toBe('#/images')
    expect(document.querySelector('.modal')).toBeNull()
  })

  it('says what was done when the image fails after the base setup', async () => {
    empty()
    calls.hubInstallSet.mockResolvedValue({ installed: [{ id: 'disks', version: '1.0.0' }], images: [], commit: 'abc' })
    calls.hubAddImage.mockRejectedValue(new ApiError('no route to the hub', 502))
    await show(<Setup />)
    await click(button('Install it and add the image'))
    expect(document.querySelector('[role="alert"]')?.textContent).toContain('The base setup is installed (1 module), but the image was not added: no route to the hub')
  })

  it('is put off with "Not now" and does not come back', async () => {
    empty()
    await show(<Setup />)
    await click(button('Not now'))
    expect(document.querySelector('.modal')).toBeNull()
    expect(localStorage.getItem(SETUP_SEEN)).toBe('1')
    await act(async () => root.unmount())
    root = createRoot(host)
    await show(<Setup />)
    expect(document.querySelector('.modal')).toBeNull()
  })

  it('stays away from a workspace that has modules or images, and from a viewer', async () => {
    empty()
    calls.modules.mockResolvedValue([workspaceModule('motd', 'MOTD', undefined)])
    await show(<Setup />)
    expect(document.querySelector('.modal')).toBeNull()
    empty()
    calls.hub.mockClear()
    await act(async () => root.unmount())
    root = createRoot(host)
    await show(<Setup />, viewer)
    expect(document.querySelector('.modal')).toBeNull()
    expect(calls.hub).not.toHaveBeenCalled()
  })
})

describe('modules Proxer adds by itself', () => {
  it('are in the hub list only with an update', async () => {
    const helper = { ...catalog.modules[0], id: 'postgresql-database', name: 'Database for an app', helper_for: ['postgresql'], installed: null, update: null }
    calls.hub.mockResolvedValue({ ...catalog, modules: [...catalog.modules, helper] })
    await show(<HubView onChanged={() => {}} />)
    expect(cards()).toHaveLength(catalog.modules.length)
    await act(async () => root.unmount())
    root = createRoot(host)
    calls.hub.mockResolvedValue({ ...catalog, modules: [...catalog.modules, { ...helper, installed: { version: '1.0.0', state: 'hub' }, update: '1.1.0' }] })
    await show(<HubView onChanged={() => {}} />)
    expect(cards()).toContain('Database for an app')
  })
})
