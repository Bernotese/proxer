import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { forget } from '../answers'
import { api, ApiError } from '../api'
import { move, places } from '../board'
import { MeContext } from '../me'
import { addWidget, configOf, draftOf, find, laid, linkId, put, renameGroup, sharedKey, sharedUrl, summary, takeOff, urlProblem } from '../serviceDashboard'
import type { DashboardReport, DashboardTile, Me, SharedDashboard } from '../types'
import ServiceDashboard, { Kiosk, SharedKiosk } from './ServiceDashboard'

const tile = (id: string, name: string, group: string, over: Partial<DashboardTile> = {}): DashboardTile => {
  const own = { name, url: `https://${name.toLowerCase()}.lab.example`, description: '', icon: '', color: '', group }
  return { id, kind: id.split(':')[0] as DashboardTile['kind'], ...own, hidden: false, own_hidden: false, signed_in_only: false, own, state: null, logo: null, ...over }
}
const LOOK = { theme: 'proxer' as const, accent: '', layout: [] }
const report = (over: Partial<DashboardReport> = {}): DashboardReport => ({
  checked: 1000, error: null, title: '', ...LOOK, logos: true, widgets: [], data: {}, groups: ['Media', 'Infrastructure'],
  tiles: [tile('app:photos', 'Photos', 'Media', { state: { state: 'ok', text: 'answers', ms: 12 } }), tile('app:music', 'Music', 'Media', { state: { state: 'bad', text: 'does not answer' } }),
    tile('service:nas', 'NAS', 'Infrastructure'), tile('service:port', 'Port', 'Infrastructure', { url: '', hidden: true, own_hidden: true })],
  config: { title: '', ...LOOK, logos: true, widgets: [], groups: [], tiles: [{ id: 'app:gone', hidden: false, signed_in_only: false, name: 'Gone' }] }, ...over,
})

describe('what a change writes', () => {
  const d = draftOf(report())
  it('names only what differs, and keeps the entries of what is not there now', () => {
    expect(configOf(renameGroup(d, 'Media', 'Family'), report().config)).toEqual({
      title: '', ...LOOK, logos: true, widgets: [], groups: ['Family', 'Infrastructure'],
      tiles: [...['app:photos', 'app:music'].map((id) => ({ id, hidden: false, signed_in_only: false, group: 'Family' })), { id: 'service:nas', hidden: false, signed_in_only: false }, { id: 'app:gone', hidden: false, signed_in_only: false, name: 'Gone' }],
    })
  })
  it('puts a tile into the group it is dragged under, and keeps the place of what is away', () => {
    const at = places(d), nas = at.find((p) => p.id === 'group:Infrastructure')!, next = laid(d, move(at, 'app:music', nas.x, nas.y + 1))
    expect(next.tiles.map((t) => [t.name, t.group]).slice(0, 3)).toEqual([['Photos', 'Media'], ['Music', 'Infrastructure'], ['NAS', 'Infrastructure']])
    const before = { ...report().config!, layout: [{ id: 'app:gone', x: 0, y: 9, w: 3, h: 2 }, { id: 'group:Old', x: 0, y: 8, w: 3, h: 1 }] }
    expect(configOf(next, before).layout.map((p) => p.id)).toEqual([...next.layout.map((p) => p.id), 'app:gone'])
    expect(configOf(d, before).layout).toEqual([])
  })
  it('puts two groups together under one heading', () => {
    const both = renameGroup(laid(d, places(d)), 'Media', 'Infrastructure')
    expect(both.groups).toEqual(['Infrastructure'])
    expect(both.layout.filter((p) => p.id.startsWith('group:'))).toHaveLength(1)
  })
  it('adds widgets, takes things off and finds them again', () => {
    const [one] = addWidget(d, 'runs'), [two, id] = addWidget(one, 'runs')
    expect([two.widgets.map((w) => w.id), id]).toEqual([['widget:runs', 'widget:runs-2'], 'widget:runs-2'])
    expect(takeOff(two, id).widgets).toHaveLength(1)
    const off = takeOff(d, 'service:nas')
    expect(find(off, '')).toHaveLength(2)
    expect(find(put(off, { ...off.tiles[2], hidden: false }), 'infra').map((t) => t.name)).toEqual(['NAS'])
  })
  it('makes ids and refuses what is no web address', () => {
    expect(linkId('Müller’s Router!', [])).toBe('link:mu-ller-s-router')
    expect(linkId('Router', ['link:router'])).toBe('link:router-2')
    expect(linkId('日本', [])).toBe('link:link')
    expect([urlProblem('javascript:alert(1)'), urlProblem('https://a:b@x.example'), urlProblem('nas')].every(Boolean)).toBe(true)
    expect([urlProblem(''), urlProblem('http://192.0.2.1:8080/x')]).toEqual([null, null])
  })
  it('counts only what is watched and shown', () => {
    const s = summary(report().tiles)
    expect([s.ok, s.watched, s.look.map((t) => t.name)]).toEqual([1, 2, ['Music']])
  })
})

let root: Root, box: HTMLDivElement
const admin: Me = { kind: 'user', name: 'admin', role: 'admin', scope: 'admin', admin: true }
const show = (page = <ServiceDashboard />, me: Me = admin) => act(async () => root.render(<MeContext.Provider value={me}>{page}</MeContext.Provider>))
const press = (name: string) => act(async () => { [...document.querySelectorAll<HTMLElement>('button, [role=menuitem]')].find((b) => b.textContent === name || b.getAttribute('aria-label') === name)!.click() })
const type = (el: HTMLInputElement, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event('input', { bubbles: true }))
})
const names = () => [...box.querySelectorAll('.sd-tile strong')].map((e) => e.textContent)

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  forget()
  vi.spyOn(api, 'dashboard').mockResolvedValue(report())
  vi.spyOn(api, 'dashboardToEdit').mockResolvedValue(report())
  box = document.createElement('div'); document.body.append(box); root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('the page', () => {
  it('shows the services by group, with their state, and opens them in a new tab', async () => {
    await show()
    expect(names()).toEqual(['Photos', 'Music', 'NAS'])
    const photos = box.querySelector<HTMLAnchorElement>('a.sd-tile')!
    expect([photos.href, photos.target, photos.rel]).toEqual(['https://photos.lab.example/', '_blank', 'noreferrer'])
    expect(photos.textContent).toContain('answers in 12 ms')
    expect(box.querySelector('.page-facts')?.textContent).toBe('Music needs a look')
    expect(box.querySelector<HTMLAnchorElement>('.page-head a.btn-link')?.getAttribute('href')).toBe('#/dashboard/kiosk')
  })
  it('filters while one types, and Enter opens the first', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    await show()
    await type(box.querySelector('input[type=search]')!, 'infra')
    expect(names()).toEqual(['NAS'])
    await act(async () => { box.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })) })
    expect(open).toHaveBeenCalledWith('https://nas.lab.example', '_blank', 'noopener,noreferrer')
  })
  it('hides a tile and adds a link in one save', async () => {
    const save = vi.spyOn(api, 'saveDashboard').mockResolvedValue(report({ title: 'Saved' }))
    await show()
    await press('Edit')
    await press('Actions for NAS'); await press('Hide')
    expect(names()).toEqual(['Photos', 'Music'])
    await press('Undo')
    expect(names()).toEqual(['Photos', 'Music', 'NAS'])
    await press('Actions for NAS'); await press('Hide')
    await press('Add'); await press('A link')
    const [name, url] = document.querySelectorAll<HTMLInputElement>('.modal input')
    await type(name, 'Router'); await type(url, 'ftp://x')
    expect(document.querySelector<HTMLButtonElement>('.modal .primary')!.disabled).toBe(true)
    await type(url, 'https://192.0.2.254')
    await act(async () => { document.querySelector('.modal form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })) })
    await press('Save')
    const sent = save.mock.calls[0][0]
    expect(sent.tiles).toContainEqual({ id: 'service:nas', hidden: true, signed_in_only: false })
    expect(sent.tiles).toContainEqual({ id: 'link:router', hidden: false, signed_in_only: false, name: 'Router', url: 'https://192.0.2.254', group: 'Links' })
    expect(box.querySelector('h1')?.textContent).toBe('Saved')
  })
  it('moves and resizes with the keys, picks a theme and adds a widget', async () => {
    const save = vi.spyOn(api, 'saveDashboard').mockResolvedValue(report())
    await show()
    await press('Edit')
    const key = (id: string, key: string, shiftKey = false) => act(async () => { box.querySelector(`[data-id="${id}"]`)!.dispatchEvent(new KeyboardEvent('keydown', { key, shiftKey, bubbles: true, cancelable: true })) })
    await key('service:nas', 'ArrowRight'); await key('service:nas', 'ArrowDown', true)
    expect(box.querySelector('[role=status].sr-only')?.textContent).toBe('NAS: 3 columns wide, 3 rows high')
    await press('Theme'); await press('Rack')
    expect(box.querySelector('.sd-canvas.editing')?.getAttribute('data-look')).toBe('rack')
    await press('Add')
    await act(async () => { [...box.querySelectorAll<HTMLElement>('.sd-picks button')].find((b) => b.textContent!.startsWith('Drift'))!.click() })
    await press('Save')
    const sent = save.mock.calls[0][0]
    expect([sent.theme, sent.widgets.map((w) => w.kind)]).toEqual(['rack', ['drift']])
    expect(sent.layout.find((p) => p.id === 'service:nas')).toMatchObject({ x: 7, w: 3, h: 3 })
    expect(sent.layout.some((p) => p.id === 'widget:drift')).toBe(true)
  })
  it('shows what a widget says, with the way to it', async () => {
    const w = { id: 'widget:runs', kind: 'runs' as const, title: '', text: '', signed_in_only: false }
    vi.spyOn(api, 'dashboard').mockResolvedValue(report({ widgets: [w], data: { runs: { state: 'bad', label: 'failed runs', value: 2, href: '#/jobs', items: [{ state: 'bad', text: 'Backup', href: '#/jobs/1', at: 900 }] } } }))
    await show()
    const el = box.querySelector('.sd-widget')!
    expect([el.getAttribute('data-state'), el.querySelector('.sd-value')?.textContent, el.querySelector('a')?.getAttribute('href')]).toEqual(['bad', '2', '#/jobs/1'])
  })
  it('has no editor for a viewer and for an account limited to some machines', async () => {
    await show(undefined, { ...admin, role: 'viewer', scope: 'read', admin: false })
    expect([...box.querySelectorAll('button')].some((b) => b.textContent === 'Edit')).toBe(false)
    vi.spyOn(api, 'dashboard').mockResolvedValue(report({ config: null }))
    await show(<ServiceDashboard key="2" />)
    expect([...box.querySelectorAll('button')].some((b) => b.textContent === 'Edit')).toBe(false)
  })
})

it('the kiosk has the clock and no editor, and says when Proxer is away', async () => {
  vi.useFakeTimers()
  try {
    await show(<Kiosk />)
    expect(box.querySelector('time')).not.toBeNull()
    expect(names()).toEqual(['Photos', 'Music', 'NAS'])
    expect(document.title).toBe('Dashboard')
    vi.spyOn(api, 'dashboard').mockRejectedValue(new Error('away'))
    await act(async () => { await vi.advanceTimersByTimeAsync(16_000) })
    expect(box.textContent).toContain('Proxer does not answer. What you see is from')
    expect(names()).toHaveLength(3)
  } finally { vi.useRealTimers() }
})

describe('the lasting link', () => {
  it('is an address behind the #, and no other page is taken for one', () => {
    expect(sharedKey(new URL(sharedUrl('a_b-1')).hash)).toBe('a_b-1')
    expect([sharedKey('#/dashboard/kiosk'), sharedKey(''), sharedKey('#/kiosk/'), sharedKey('#/kiosk/ä b')]).toEqual([null, null, '', ''])
  })
  it('is made by an admin and shown once', async () => {
    vi.spyOn(api, 'dashboardLink').mockResolvedValue({ active: false, created: null, by: null })
    vi.spyOn(api, 'makeDashboardLink').mockResolvedValue({ active: true, created: 1000, by: 'admin', key: 'k3y' })
    await show()
    await press('Lasting link'); await press('Make the link')
    expect(document.querySelector<HTMLInputElement>('.modal input')!.value).toMatch(/#\/kiosk\/k3y$/)
  })
  it('is not offered to an operator', async () => {
    await show(undefined, { ...admin, role: 'operator', scope: 'write', admin: false })
    expect([...box.querySelectorAll('button')].some((b) => b.textContent === 'Lasting link')).toBe(false)
  })
  it('shows the tiles, leads nowhere into Proxer, and goes dark once it is switched off', async () => {
    vi.useFakeTimers()
    try {
      const { own: _o, own_hidden: _h, hidden: _s, signed_in_only: _l, ...port } = tile('app:port', 'Port', 'Media', { url: '' })
      const answer: SharedDashboard = { checked: 1000, title: 'Home', groups: ['Media'], instance: 'a', tiles: [port], ...LOOK, theme: 'eink',
        widgets: [{ id: 'widget:drift', kind: 'drift', title: '', text: '' }], data: { drift: { state: 'warn', label: 'differences', value: 3 } } }
      const asked = vi.spyOn(api, 'sharedDashboard').mockResolvedValue(answer)
      await show(<SharedKiosk link="k3y" />)
      expect(asked).toHaveBeenCalledWith('k3y')
      expect(names()).toEqual(['Drift', 'Port'])
      expect(box.querySelector('.sd-canvas')?.getAttribute('data-look')).toBe('eink')
      expect(box.querySelectorAll('a')).toHaveLength(0)
      asked.mockRejectedValue(new ApiError('This link does not work any more.', 401))
      await act(async () => { await vi.advanceTimersByTimeAsync(16_000) })
      expect(names()).toEqual([])
      expect(box.textContent).toContain('This link does not work any more.')
    } finally { vi.useRealTimers() }
  })
})

it('marks what is down, and does not claim that a proxy host nobody asks answers', async () => {
  const fine = tile('app:photos', 'Photos', 'Media', { state: { state: 'ok', text: 'answers' } }), host = tile('host:www', 'Www', 'Media')
  vi.spyOn(api, 'dashboard').mockResolvedValue(report({ tiles: [fine, host] }))
  await show()
  expect(box.querySelector('.page-facts')?.textContent).toBe('The watched service answers')
  expect(box.querySelectorAll('.sd-lamp')).toHaveLength(1)
  expect(box.querySelectorAll('[data-state=bad]')).toHaveLength(0)
  vi.spyOn(api, 'dashboard').mockResolvedValue(report())
  await show(<ServiceDashboard key="2" />)
  expect(box.querySelector('[data-state=bad] strong')?.textContent).toBe('Music')
})
