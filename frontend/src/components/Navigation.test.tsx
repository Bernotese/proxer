import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { isDetail, navFor, pageOf, type NavAccess } from '../nav'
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
    expect([...paths].sort()).toEqual(['', 'account', 'apps', 'audit', 'backups', 'certificates', 'checks', 'code', 'deletions', 'dns', 'drift', 'history', 'images', 'integrations', 'jobs', 'logs', 'machines',
      'modules', 'notifications', 'proxy', 'requirements', 'rollout', 'runs', 'schedules', 'secrets', 'settings', 'storage', 'subnets', 'updates', 'users', 'variables', 'what-runs'])
  })

  it('shows the pages of the open area as tabs and marks both', async () => {
    await show(['updates'])
    expect(tabs()).toEqual(['Machines', 'What runs where', 'Updates', 'Images'])
    expect(host.querySelector('.area-tabs [aria-current="page"]')?.textContent).toBe('Updates')
    expect(marked()?.textContent).toBe('Machines')
    expect(marked()?.getAttribute('aria-current')).toBe('true')
  })

  it('keeps the area marked on a page about one thing, without tabs', async () => {
    await show(['vms', 'db-01'])
    expect(tabs()).toEqual([])
    expect(marked()?.textContent).toBe('Machines')
    expect([pageOf(['import']), isDetail(['jobs', 'abc']), isDetail(['modules', '~hub']), isDetail(['subnets', 'lan'])]).toEqual(['machines', true, false, false])
  })

  it('leaves out what an account cannot use, and an area without a page', async () => {
    await show(['settings'], { admin: false, limited: false })
    expect(tabs()).toEqual(['Settings', 'Connections', 'Notifications', 'Your account'])
    await show(['modules'], { admin: false, limited: true })
    expect(side().map((a) => a.textContent)).toEqual(['Overview', 'Apps', 'Machines', 'Storage and backups', 'Activity', 'Building blocks', 'Settings'])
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
