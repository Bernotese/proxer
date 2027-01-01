import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { isDetail, movedTo, navFor, pageOf, searchPages, type NavAccess } from '../nav'
import { AreaTabs, SideNav } from './Navigation'

let root: Root, host: HTMLDivElement
const show = (route: string[], access: NavAccess = { admin: true, limited: false }) => act(async () => {
  const nav = navFor(access)
  root.render(<><SideNav nav={nav} route={route} onSearch={() => {}} status={null} foot={null} /><AreaTabs nav={nav} route={route} /></>)
})
const side = () => [...host.querySelectorAll<HTMLAnchorElement>('#side .nav-link')]
const tabs = () => [...host.querySelectorAll<HTMLAnchorElement>('.area-tabs a')].map((a) => a.textContent)
const marked = () => side().find((a) => a.hasAttribute('aria-current'))

beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); host = document.createElement('div'); document.body.append(host); root = createRoot(host) })
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals() })

describe('navigation', () => {
  it('has one place for every page', () => {
    const { home, areas, settings } = navFor({ admin: true, limited: false })
    const paths = [home, ...areas, settings].flatMap((a) => a.pages.map((p) => p.path))
    expect([...paths].sort()).toEqual(['', 'account', 'apps', 'backups', 'certificates', 'checks', 'code', 'dashboard', 'dns', 'documentation', 'energy', 'history', 'images', 'integrations', 'jobs', 'logs', 'machines', 'map',
      'modules', 'notifications', 'proxer-update', 'proxy', 'requirements', 'rollout', 'runs', 'secrets', 'service', 'settings', 'sizing', 'storage', 'subnets', 'updates', 'users', 'variables'])
  })

  it('has the chat only while the AI mode is on', () => {
    const ids = (chat: boolean, limited = false) => navFor({ admin: false, limited, chat }).areas.map((a) => a.id)
    expect(ids(false)).not.toContain('chat')
    expect(ids(true).at(-1)).toBe('chat')
    expect(ids(true, true)).toContain('chat')  // it shows a limited account its own machines
  })

  it('finds the pages that became a part of another one, and knows their old addresses', () => {
    const found = (access: NavAccess) => searchPages(navFor(access), access.admin, access.limited).map((p) => p.path)
    const parts = ['/map/list', '/rollout/~drift', '/rollout/~deletions', '/checks/schedules']
    expect(found({ admin: true, limited: false })).toEqual(expect.arrayContaining(parts))
    expect(found({ admin: false, limited: true }).filter((p) => parts.includes(p))).toEqual(['/map/list', '/rollout/~drift'])
    expect(movedTo(['drift', 'web01'])).toEqual(['rollout', '~drift', 'web01'])
    expect([movedTo(['what-runs']), movedTo(['deletions']), movedTo(['schedules'])]).toEqual([['map', 'list'], ['rollout', '~deletions'], ['checks', 'schedules']])
    expect([movedTo([]), movedTo(['rollout', 'web01']), movedTo(['toString'])]).toEqual([null, null, null])
  })

  it('shows the pages of the open area as tabs and marks both', async () => {
    await show(['updates'])
    expect(tabs()).toEqual(['Machines', 'Rollout', 'Updates', 'Optimization', 'Images'])
    expect(host.querySelector('.area-tabs [aria-current="page"]')?.textContent).toBe('Updates')
    expect(marked()?.textContent).toBe('Machines')
    expect(marked()?.getAttribute('aria-current')).toBe('true')
  })

  it('has the map right after the start page, and What runs where as its second side', async () => {
    for (const [route, label] of [[['map'], 'Map'], [['map', 'list'], 'Map'], [[], 'Overview']] as const) {
      await show([...route])
      expect(tabs().slice(0, 3)).toEqual(['Overview', 'Map', 'Energy'])
      expect(host.querySelector('.area-tabs [aria-current="page"]')?.textContent).toBe(label)
      expect(marked()?.textContent).toBe('Overview')
    }
    const icons = navFor({ admin: true, limited: false }).home.pages.map((p) => p.icon)
    expect(new Set(icons).size).toBe(icons.length)
    // it shows a limited account its own machines
    expect(navFor({ admin: false, limited: true }).home.pages.map((p) => p.path)).toContain('map')
    const found = (word: string) => searchPages(navFor({ admin: true, limited: false }), true).filter((p) => p.also?.includes(word)).map((p) => p.path)
    expect(found('topology')).toEqual(['/map'])
  })

  it('keeps the area marked on a page about one thing, without tabs', async () => {
    await show(['vms', 'db-01'])
    expect(tabs()).toEqual([])
    expect(marked()?.textContent).toBe('Machines')
    expect([pageOf(['import']), isDetail(['jobs', 'abc']), isDetail(['modules', '~hub']), isDetail(['subnets', 'lan'])]).toEqual(['machines', true, false, false])
  })

  it('has the rollout and drift with the machines, and one entry for the history', async () => {
    for (const route of [['rollout'], ['rollout', 'web01'], ['rollout', '~drift', 'web01']]) {
      await show(route)
      expect(marked()?.textContent).toBe('Machines')
      expect(host.querySelector('.area-tabs [aria-current="page"]')?.textContent).toBe('Rollout')
    }
    // the old address of the audit log leads to the same tab
    for (const route of [['history'], ['history', 'abc123'], ['audit']]) {
      await show(route)
      expect(tabs()).toEqual(['Runs', 'Jobs', 'Checks', 'History'])
      expect(host.querySelector('.area-tabs [aria-current="page"]')?.textContent).toBe('History')
    }
    // somebody without admin rights has the same tabs, an account limited to some machines no history
    await show(['runs'], { admin: false, limited: false })
    expect(tabs()).toEqual(['Runs', 'Jobs', 'Checks', 'History'])
    await show(['runs'], { admin: false, limited: true })
    expect(tabs()).toEqual(['Runs', 'Jobs'])
    await show(['rollout'], { admin: false, limited: true })
    expect(tabs()).toEqual(expect.arrayContaining(['Rollout']))
  })

  it('has the external services in the side bar, at their old address', async () => {
    for (const route of [['integrations'], ['integrations', 'npm'], ['integrations', 'new', 'npm']]) {
      await show(route)
      expect(marked()?.textContent).toBe('External services')
      expect(marked()?.getAttribute('href')).toBe('#/integrations')
    }
    // about every machine at once: not for an account limited to some
    await show([], { admin: false, limited: true })
    expect(side().map((a) => a.textContent)).not.toContain('External services')
  })

  it('finds pages by other words, and the places inside them', () => {
    const found = (word: string, access: NavAccess = { admin: true, limited: false }) =>
      searchPages(navFor(access), access.admin).filter((p) => `${p.label} ${p.hint} ${p.also ?? ''}`.toLowerCase().includes(word)).map((p) => p.path)
    expect(found('subnet')).toEqual(['/subnets'])
    expect(found('log level')).toEqual(['/settings', '/settings/proxer'])
    expect(found('baseline')).toEqual(['/modules', '/modules/~baseline'])
    expect(found('vault')).toEqual(['/secrets'])
    expect(found('obsidian')).toEqual(['/documentation'])
    expect(found('obsidian', { admin: false, limited: true })).toEqual([])  // about every machine at once
    expect(found('connections')).toEqual(['/integrations', '/integrations/new'])
    // what an account has no page for is not offered inside one either
    expect(found('log level', { admin: false, limited: true })).toEqual([])
  })

  it('finds the audit log in the search, for admins only', () => {
    const labels = (access: NavAccess) => searchPages(navFor(access), access.admin).map((p) => `${p.label} ${p.path}`)
    expect(labels({ admin: true, limited: false })).toContain('Audit log /audit')
    expect(labels({ admin: false, limited: false })).toContain('History /history')
    expect(labels({ admin: false, limited: false })).not.toContain('Audit log /audit')
  })

  it('leaves out what an account cannot use, and an area without a page', async () => {
    await show(['settings'], { admin: false, limited: false })
    expect(tabs()).toEqual(['Settings', 'Notifications', 'Your account', 'Proxer update'])
    await show(['modules'], { admin: false, limited: true })
    expect(side().map((a) => a.textContent)).toEqual(['Overview', 'Dashboard', 'Apps', 'Machines', 'Storage and backups', 'Activity', 'Building blocks', 'Settings'])
    expect(tabs()).toEqual(['Modules', 'Secrets'])
    // of the settings only the own account is left
    expect(side().at(-1)?.getAttribute('href')).toBe('#/account')
  })

  it('opens the whole menu from the bottom bar, closes it on Escape and on a new page', async () => {
    await show([])
    const more = host.querySelector<HTMLButtonElement>('.bottom-bar button')!
    await act(async () => more.click())
    expect(more.getAttribute('aria-expanded')).toBe('true')
    expect(document.activeElement).toBe(side()[0])
    await act(async () => { document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })) })
    expect(more.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(more)
    await act(async () => more.click())
    await show(['secrets'])
    expect(more.getAttribute('aria-expanded')).toBe('false')
    expect(more.className).toContain('active')
  })
})
