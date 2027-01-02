import { act, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { takeHubQuery } from '../hub'
import { searchKey } from '../shortcuts'
import CommandPalette, { type PaletteItem } from './CommandPalette'
import { Modal } from './ui'

const lists = vi.hoisted(() => ({ vms: [] as { vm: { name: string } }[], images: [] as { id: string; name?: string }[], jobs: [] as { job: { id: string; name: string } }[] }))
const ai = vi.hoisted(() => ({ state: 'ready', chat: { busy: null, since: null, entries: [] } as unknown, say: (() => null) as (text: string, alone: boolean) => unknown, calls: [] as unknown[][] }))
vi.mock('../api', () => ({
  ApiError: class extends Error { status = 409 }, AI_SWITCH: '/api/ai?check=false',
  api: {
    vms: () => Promise.resolve(lists.vms),
    hosts: () => Promise.resolve({ hosts: [] }),
    images: () => Promise.resolve({ images: lists.images }),
    modules: () => Promise.resolve([]),
    apps: () => Promise.resolve({ apps: [], broken: {} }),
    jobDefs: () => Promise.resolve({ jobs: lists.jobs, broken: {} }),
    integrations: () => Promise.resolve({ integrations: [{ id: 'lab', name: 'Lab DNS', label: 'Pi-hole' }], broken: {} }),
    secrets: () => Promise.reject(new Error('403')),
    ai: () => Promise.resolve({ enabled: true, state: ai.state }),
    chat: () => Promise.resolve(ai.chat),
    chatSay: async (text: string, alone: boolean) => { ai.calls.push(['say', text, alone]); return ai.say(text, alone) },
    chatConfirm: async (...a: unknown[]) => { ai.calls.push(['confirm', ...a]); return ai.chat },
  },
}))

const PAGES: PaletteItem[] = [
  { label: 'Machines', hint: 'Manage', icon: 'server', path: '/' },
  { label: 'Images', hint: 'Manage', icon: 'image', path: '/images' },
  { label: 'Settings', hint: 'More', icon: 'settings', path: '/settings' },
]

/** A page with a search button and, on request, a dialog under the search. */
function Page({ dialog, model }: { dialog?: boolean; model?: boolean }) {
  const [search, setSearch] = useState(false)
  const [under, setUnder] = useState(dialog ?? false)
  return (
    <>
      <button id="trigger" onClick={() => setSearch(true)}>Search</button>
      {under && <Modal title="Under" onClose={() => setUnder(false)}><button>OK</button></Modal>}
      {search && <CommandPalette pages={PAGES} ai={model} onClose={() => setSearch(false)} />}
    </>
  )
}

let root: Root
let host: HTMLElement
const $ = <T extends HTMLElement>(sel: string) => document.querySelector<T>(sel)
const field = () => $<HTMLInputElement>('.cmdk input')!
const options = () => Array.from(document.querySelectorAll('.cmdk [role="option"]')).map((o) => o.textContent)
const active = () => $('.cmdk li.active')?.textContent
/** A key pressed where the focus is; false when the page took the key (preventDefault). */
const press = async (key: string, init: KeyboardEventInit = {}) => {
  let free = true
  await act(async () => {
    free = (document.activeElement ?? document.body).dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init }))
  })
  return free
}
const type = (text: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(field(), text)
  field().dispatchEvent(new Event('input', { bubbles: true }))
})
const open = async (dialog = false, model = false) => {
  await act(async () => root.render(<Page dialog={dialog} model={model} />))
  $('#trigger')!.focus()
  await act(async () => $('#trigger')!.click())
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  window.history.replaceState(null, '', '#/')
  Object.assign(ai, { state: 'ready', chat: { busy: null, since: null, entries: [] }, calls: [], say: () => ai.chat })
  lists.vms = []
  lists.images = []
  lists.jobs = []
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})
afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
})

describe('search: keyboard focus', () => {
  it('takes the focus, keeps Tab and Shift+Tab inside and gives the focus back on Escape', async () => {
    await open()
    expect(document.activeElement).toBe(field())
    expect(await press('Tab')).toBe(false)
    expect(document.activeElement).toBe(field())
    expect(await press('Tab', { shiftKey: true })).toBe(false)
    expect(document.activeElement).toBe(field())
    await press('Escape')
    expect($('.cmdk')).toBeNull()
    expect(document.activeElement).toBe($('#trigger'))
  })

  it('brings a focus that got outside back with the next Tab', async () => {
    await open()
    $('#trigger')!.focus()
    expect(await press('Tab')).toBe(false)
    expect(document.activeElement).toBe(field())
  })

  it('closes only the topmost layer on Escape', async () => {
    await open(true)
    expect(document.querySelectorAll('[role="dialog"]').length).toBe(2)
    await press('Escape')
    expect($('.cmdk')).toBeNull()
    expect($('.modal')).not.toBeNull()
    await press('Escape')
    expect($('.modal')).toBeNull()
  })
})

describe('search: list', () => {
  it('moves with the arrow keys and opens the selected entry with Enter (empty search)', async () => {
    await open()
    expect(options()).toEqual(['MachinesManage', 'ImagesManage', 'SettingsMore', 'Lab DNSConnection · Pi-hole'])
    await press('ArrowDown')
    await press('ArrowDown')
    await press('ArrowUp')
    expect(active()).toBe('ImagesManage')
    expect(field().getAttribute('aria-activedescendant')).toBe('cmdk-1')
    await press('Enter')
    expect(window.location.hash).toBe('#/images')
    expect($('.cmdk')).toBeNull()
  })

  it('filters while typing, with the loaded machines in the list', async () => {
    lists.vms = [{ vm: { name: 'web-01' } }, { vm: { name: 'db-01' } }]
    await open()
    await type('01')
    expect(options()).toEqual(['web-01Machine', 'db-01Machine'])
    await press('ArrowDown')
    await press('Enter')
    expect(window.location.hash).toBe('#/vms/db-01')
  })

  it('says so when nothing matches, and Enter then does nothing', async () => {
    await open()
    await type('nothing-like-this')
    expect($('.cmdk-empty')?.textContent).toContain('Nothing here matches')
    await press('Enter')
    expect($('.cmdk')).not.toBeNull()
    expect(window.location.hash).toBe('#/')
  })
})

describe('search: more than pages', () => {
  it('finds jobs and connections, takes several words, and puts a hit in the name first', async () => {
    lists.jobs = [{ job: { id: 'nightly', name: 'Nightly update check' } }]
    lists.vms = [{ vm: { name: 'lab-01' } }]
    await open()
    await type('nightly')
    expect(options()).toEqual(['Nightly update checkJob'])
    await type('check update')
    expect(options()).toEqual(['Nightly update checkJob'])
    await type('lab')
    expect(options()).toEqual(['lab-01Machine', 'Lab DNSConnection · Pi-hole'])
  })

  it('sends words it does not find on to the hub', async () => {
    await open()
    await type('jellyfin')
    await act(async () => $<HTMLButtonElement>('.cmdk-empty button')!.click())
    expect(window.location.hash).toBe('#/modules/~hub')
    expect(takeHubQuery()).toBe('jellyfin')
    expect($('.cmdk')).toBeNull()
  })
})

describe('search: the model', () => {
  const CARD = { id: 'c1', kind: 'power', title: 'Restart web-01', action: 'Restart', machine: 'web-01', fields: [], notes: [], warnings: [], links: [], danger: false, form: false, only_form: false, state: 'open', error: '', run: null, href: '', after: null }
  const answered = (text: string, ...cards: unknown[]) => ({ busy: null, since: null, entries: [
    { role: 'user', text: 'old', at: 1, cards: [] }, { role: 'assistant', text: 'An old answer', at: 2, cards: [] },
    { role: 'user', text: 'new', at: 3, cards: [] }, { role: 'assistant', text, at: 4, cards }] })
  const pane = () => $('.cmdk-answer')
  const ASK = (text: string) => `Ask the model: “${text}”AI mode`

  it('is not offered when the AI mode is off or not ready', async () => {
    await open()
    await type('restart web-01')
    expect(options()).toEqual([])
    await press('Escape')
    ai.state = 'failed'
    await open(false, true)
    await type('restart web-01')
    expect(options()).toEqual([])
    await press('Enter')
    expect(ai.calls).toEqual([])
  })

  it('stays behind the hits, and one word is never sent by accident', async () => {
    lists.jobs = [{ job: { id: 'nightly', name: 'Nightly update' } }]
    await open(false, true)
    expect(options()).not.toContain(ASK(''))
    await type('nightly')
    expect(options()).toEqual(['Nightly updateJob'])
    await type('nightly update')
    expect(options()).toEqual(['Nightly updateJob', ASK('nightly update')])
    expect(active()).toBe('Nightly updateJob')
    await type('jellyfin')
    expect(options()).toEqual([ASK('jellyfin')])
    expect(active()).toBeUndefined()
    await press('Enter')
    expect(ai.calls).toEqual([])
    await press('ArrowDown')
    await press('Enter')
    expect(ai.calls).toEqual([['say', 'jellyfin', true]])
  })

  it('asks with Enter, shows only its own answer, and does what the card says', async () => {
    await open(false, true)
    ai.say = () => { ai.chat = answered('', CARD); return ai.chat }
    await type('restart web-01')
    expect(ai.calls).toEqual([])  // typing alone asks nothing
    await press('Enter')
    await vi.waitFor(() => expect(pane()?.textContent).toContain('Restart web-01'))
    expect(pane()?.textContent).not.toContain('An old answer')
    await press('Enter')  // once is enough, and it confirms nothing
    expect(ai.calls.length).toBe(1)
    await act(async () => $<HTMLButtonElement>('.cmdk-answer .chat-actions button')!.click())
    expect(ai.calls[1]).toEqual(['confirm', 'c1', {}, ''])
    await type('and db-01')
    expect(pane()).toBeNull()
    await press('Enter')
    expect(ai.calls[2]).toEqual(['say', 'and db-01', false])  // the second question follows on the first
  })

  it('waits while the last question is still answered, and asks nothing once it is closed', async () => {
    vi.useFakeTimers()
    const { ApiError } = await import('../api')
    await open(false, true)
    ai.say = () => { throw new ApiError('busy', 409) }
    ai.chat = { busy: 'Thinks', since: 1, entries: [] }
    await type('restart web-01')
    await press('Enter')
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    expect(pane()?.textContent).toContain('Finishes your last question first')
    ai.say = () => { ai.chat = answered('Done.'); return ai.chat }
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(pane()?.textContent).toContain('Done.')
    ai.calls = []; ai.say = () => { throw new ApiError('busy', 409) }; ai.chat = { busy: 'Thinks', since: 1, entries: [] }
    await type('stop web-01')
    await press('Enter')
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    await press('Escape')
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(ai.calls.length).toBe(1)
    vi.useRealTimers()
  })

  it('says what went wrong and asks again with Enter', async () => {
    await open(false, true)
    ai.say = () => { throw new Error('no connection') }
    await type('restart web-01')
    await press('Enter')
    expect($('.cmdk')?.textContent).toContain('no connection')
    await press('Enter')
    expect(ai.calls.length).toBe(2)
  })
})

describe('search: images', () => {
  const SAME = [{ id: 'ubuntu-24', name: 'Ubuntu' }, { id: 'ubuntu-24-custom', name: 'Ubuntu' }, { id: 'debian-13' }]

  it('leads to the image itself, also for two images with the same name', async () => {
    lists.images = SAME
    await open()
    await type('ubuntu')
    expect(options()).toEqual(['UbuntuImage · ubuntu-24', 'UbuntuImage · ubuntu-24-custom'])
    await press('ArrowDown')
    await press('Enter')
    expect(window.location.hash).toBe('#/images/ubuntu-24-custom')
  })

  it('finds an image by its ID when the name says something else', async () => {
    lists.images = [{ id: 'noble-base', name: 'Ubuntu LTS' }, ...SAME]
    await open()
    await type('noble')
    expect(options()).toEqual(['Ubuntu LTSImage · noble-base'])
    await press('Enter')
    expect(window.location.hash).toBe('#/images/noble-base')
  })

  it('keeps the Images page itself in the list', async () => {
    lists.images = SAME
    await open()
    await type('images')
    await press('Enter')
    expect(window.location.hash).toBe('#/images')
  })
})

describe('search keys', () => {
  const key = (init: KeyboardEventInit, target: Element = document.body) => {
    let got: ReturnType<typeof searchKey> = null
    const on = (e: KeyboardEvent) => { got = searchKey(e) }
    window.addEventListener('keydown', on)
    target.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, ...init }))
    window.removeEventListener('keydown', on)
    return got
  }

  it('open the search with Ctrl+K, Cmd+K and "/" outside a field', async () => {
    await act(async () => root.render(<input id="f" />))
    expect(key({ key: 'k', ctrlKey: true })).toBe('open')
    expect(key({ key: 'k', metaKey: true }, $('#f')!)).toBe('open')
    expect(key({ key: '/' })).toBe('open')
    expect(key({ key: '/' }, $('#f')!)).toBeNull()
    expect(key({ key: 'k' })).toBeNull()
  })

  it('open nothing while a dialog is on top', async () => {
    await act(async () => root.render(<Page dialog />))
    expect(key({ key: 'k', ctrlKey: true })).toBe('blocked')
    expect(key({ key: '/' })).toBe('blocked')
  })

  it('open nothing while the search itself is open', async () => {
    await open()
    expect(key({ key: 'k', ctrlKey: true }, field())).toBe('blocked')
  })
})
