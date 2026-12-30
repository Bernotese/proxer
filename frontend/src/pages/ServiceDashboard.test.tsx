import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { forget } from '../answers'
import { api, ApiError } from '../api'
import { MeContext } from '../me'
import { configOf, draftOf, linkId, place, renameGroup, sections, sharedKey, sharedUrl, step, stepGroup, summary, urlProblem } from '../serviceDashboard'
import type { DashboardReport, DashboardTile, Me, SharedDashboard } from '../types'
import ServiceDashboard, { Kiosk, SharedKiosk } from './ServiceDashboard'

const tile = (id: string, name: string, group: string, over: Partial<DashboardTile> = {}): DashboardTile => {
  const own = { name, url: `https://${name.toLowerCase()}.lab.example`, description: '', icon: '', color: '', group }
  return { id, kind: id.split(':')[0] as DashboardTile['kind'], ...own, hidden: false, own_hidden: false, own, state: null, ...over }
}
const report = (over: Partial<DashboardReport> = {}): DashboardReport => ({
  checked: 1000, error: null, title: '', groups: ['Media', 'Infrastructure'],
  tiles: [tile('app:photos', 'Photos', 'Media', { state: { state: 'ok', text: 'answers', ms: 12 } }), tile('app:music', 'Music', 'Media', { state: { state: 'bad', text: 'does not answer' } }),
    tile('service:nas', 'NAS', 'Infrastructure'), tile('service:port', 'Port', 'Infrastructure', { url: '', hidden: true, own_hidden: true })],
  config: { title: '', groups: [], tiles: [{ id: 'app:gone', hidden: false, name: 'Gone' }] }, ...over,
})

describe('what a change writes', () => {
  const d = draftOf(report())
  it('names only what differs, and keeps the entries of what is not there now', () => {
    expect(configOf(renameGroup(d, 'Media', 'Family'), report().config)).toEqual({
      title: '', groups: ['Family', 'Infrastructure'],
      tiles: [{ id: 'app:photos', hidden: false, group: 'Family' }, { id: 'app:music', hidden: false, group: 'Family' }, { id: 'service:nas', hidden: false }, { id: 'app:gone', hidden: false, name: 'Gone' }],
    })
  })
  it('moves tiles and groups', () => {
    const names = (x: typeof d) => sections(x, '', true).map((s) => [s.name, ...s.tiles.map((t) => t.name)])
    expect(names(step(d, 'app:photos', 1))[0]).toEqual(['Media', 'Music', 'Photos'])
    expect(names(step(d, 'app:music', -1))[0]).toEqual(['Media', 'Music', 'Photos'])
    expect(step(d, 'app:photos', -1)).toBe(d)
    expect(names(place(d, 'app:photos', 'Infrastructure', 'service:port'))).toEqual([['Media', 'Music'], ['Infrastructure', 'NAS', 'Photos', 'Port']])
    expect(names(stepGroup(d, 'Infrastructure', -1))[0][0]).toBe('Infrastructure')
    expect(names(renameGroup(d, 'Media', 'Infrastructure'))).toHaveLength(1)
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
    expect(names()).toEqual(['Photos', 'Music', 'NAS', 'Port'])
    await press('Actions for NAS'); await press('Hide')
    await press('Add a link')
    const [name, url] = document.querySelectorAll<HTMLInputElement>('.modal input')
    await type(name, 'Router'); await type(url, 'ftp://x')
    expect(document.querySelector<HTMLButtonElement>('.modal .primary')!.disabled).toBe(true)
    await type(url, 'https://192.0.2.254')
    await act(async () => { document.querySelector('.modal form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })) })
    await press('Save')
    const sent = save.mock.calls[0][0]
    expect(sent.tiles).toContainEqual({ id: 'service:nas', hidden: true })
    expect(sent.tiles).toContainEqual({ id: 'link:router', hidden: false, name: 'Router', url: 'https://192.0.2.254', group: 'Links' })
    expect(box.querySelector('h1')?.textContent).toBe('Saved')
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
      const { own: _o, own_hidden: _h, hidden: _s, ...port } = tile('app:port', 'Port', 'Media', { url: '' })
      const answer: SharedDashboard = { checked: 1000, title: 'Home', groups: ['Media'], instance: 'a', tiles: [port] }
      const asked = vi.spyOn(api, 'sharedDashboard').mockResolvedValue(answer)
      await show(<SharedKiosk link="k3y" />)
      expect(asked).toHaveBeenCalledWith('k3y')
      expect(names()).toEqual(['Port'])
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
  expect(box.textContent).toContain('not watched')
  expect(box.querySelectorAll('.sd-tile.down')).toHaveLength(0)
  vi.spyOn(api, 'dashboard').mockResolvedValue(report())
  await show(<ServiceDashboard key="2" />)
  expect(box.querySelector('.sd-tile.down strong')?.textContent).toBe('Music')
})
