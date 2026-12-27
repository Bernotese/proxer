/**
 * The navigation: areas in the side bar, and the pages of an area as tabs at the top of each of them.
 * Every page has exactly one place here. Add a page by adding a line to its area.
 */

/** One page: its path (#/<path>), its label and its icon. */
export type NavPage = { path: string; label: string; icon: string }
export type NavArea = { id: string; label: string; icon: string; pages: NavPage[] }
/** What decides which pages an account sees. `limited`: it reaches only some machines (access.py). */
export type NavAccess = { admin: boolean; limited: boolean
  /** false: nothing ever waited for an approval here, so the page Deletions gets no tab (the search still finds it) */
  deletions?: boolean }

const page = (path: string, label: string, icon: string): NavPage => ({ path, label, icon })

const HOME: NavArea = { id: 'overview', label: 'Overview', icon: 'dashboard', pages: [
  page('', 'Overview', 'dashboard'),
  page('requirements', 'Requirements', 'list'),
] }
/** The digit keys 1, 2, ... jump to these, in this order. */
const AREAS: NavArea[] = [
  { id: 'apps', label: 'Apps', icon: 'grid', pages: [page('apps', 'Apps', 'grid')] },
  { id: 'machines', label: 'Machines', icon: 'machines', pages: [
    page('machines', 'Machines', 'machines'),
    page('rollout', 'Rollout', 'play'),
    page('drift', 'Drift', 'eye'),
    page('what-runs', 'What runs where', 'map'),
    page('updates', 'Updates', 'updates'),
    page('images', 'Images', 'image'),
  ] },
  { id: 'network', label: 'Network', icon: 'network', pages: [
    page('subnets', 'Addresses', 'network'),
    page('dns', 'DNS records', 'globe'),
    page('proxy', 'Proxy', 'router'),
    page('certificates', 'Certificates', 'shield'),
  ] },
  { id: 'storage', label: 'Storage and backups', icon: 'database', pages: [
    page('backups', 'Backups', 'disc'),
    page('storage', 'Storage', 'database'),
  ] },
  { id: 'activity', label: 'Activity', icon: 'activity', pages: [
    page('runs', 'Runs', 'activity'),
    page('jobs', 'Jobs', 'jobs'),
    page('checks', 'Checks', 'check'),
    page('schedules', 'Schedules', 'clock'),
    page('deletions', 'Deletions', 'trash'),
    page('history', 'History', 'history'),
  ] },
  { id: 'blocks', label: 'Building blocks', icon: 'modules', pages: [
    page('modules', 'Modules', 'modules'),
    page('variables', 'Variables', 'variables'),
    page('secrets', 'Secrets', 'key'),
    page('code', 'Code', 'code'),
  ] },
]
const SETTINGS: NavArea = { id: 'settings', label: 'Settings', icon: 'settings', pages: [
  page('settings', 'Settings', 'settings'),
  page('service', 'Proxer service', 'power'),
  page('integrations', 'Connections', 'plug'),
  page('notifications', 'Notifications', 'bell'),
  page('users', 'Users', 'users'),
  page('account', 'Your account', 'key'),
  page('proxer-update', 'Proxer update', 'updates'),
  page('logs', 'System log', 'log'),
] }

/** Pages only admins can use. */
const ADMIN_PAGES = new Set(['users', 'logs', 'service'])
/** Pages about every machine at once: closed to somebody who is limited to some (access.py). */
const WHOLE_PAGES = new Set(['deletions', 'variables', 'checks', 'schedules', 'code', 'history', 'integrations', 'certificates', 'subnets', 'dns', 'proxy', 'storage', 'settings', 'notifications', 'proxer-update'])

/** What this account sees: pages it cannot use are left out, and an area without a page as well. */
export function navFor({ admin, limited, deletions = true }: NavAccess): { home: NavArea; areas: NavArea[]; settings: NavArea } {
  const open = (a: NavArea): NavArea => ({ ...a, pages: a.pages.filter((p) => (admin || !ADMIN_PAGES.has(p.path)) && !(limited && WHOLE_PAGES.has(p.path))
    && (deletions || p.path !== 'deletions')) })
  return { home: HOME, areas: AREAS.map(open).filter((a) => a.pages.length > 0), settings: open(SETTINGS) }
}

/** Where an area's entry leads: its first page. */
export const areaPath = (a: NavArea) => a.pages[0].path

/** Addresses without a line of their own, and the page they belong to. The audit log is a side of the page History. */
const PART_OF: Record<string, string> = { vms: 'machines', hosts: 'machines', import: 'machines', audit: 'history' }
/** The page of the navigation a route belongs to. */
export const pageOf = (route: string[]) => PART_OF[route[0]] ?? route[0] ?? ''

/** The pages as entries of the search (Ctrl K). The audit log is found by its name too, by those who may read it. */
export function searchPages({ home, areas, settings }: ReturnType<typeof navFor>, admin: boolean) {
  const all = [home, ...areas, settings].flatMap((a) => a.pages.map((p) => (
    { label: p.label, hint: a.pages.length > 1 ? a.label : 'Page', icon: p.icon, path: `/${p.path}`, also: p.path === '' ? 'dashboard start' : undefined })))
  const at = all.findIndex((p) => p.path === '/history')
  if (admin && at >= 0) all.splice(at + 1, 0, { label: 'Audit log', hint: all[at].hint, icon: 'list', path: '/audit', also: undefined })
  return all
}

/** Pages whose sub-pages stand alone, with their own way back: there the tabs of the area make room. */
const WITH_DETAILS = new Set(['hosts', 'jobs', 'modules', 'integrations'])
export const isDetail = (route: string[]) =>
  route[0] === 'vms' || route[0] === 'import' || (WITH_DETAILS.has(route[0] ?? '') && route.length > 1 && !(route[0] === 'modules' && route[1].startsWith('~')))
