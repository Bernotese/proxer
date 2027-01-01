/**
 * The navigation: areas in the side bar, and the pages of an area as tabs at the top of each of them.
 * Every page has exactly one place here. Add a page by adding a line to its area.
 */

/** One page: its path (#/<path>), its label and its icon. */
export type NavPage = { path: string; label: string; icon: string }
export type NavArea = { id: string; label: string; icon: string; pages: NavPage[] }
/** What decides which pages an account sees. `limited`: it reaches only some machines (access.py). `chat`: the AI mode is on. */
export type NavAccess = { admin: boolean; limited: boolean; chat?: boolean }

const page = (path: string, label: string, icon: string): NavPage => ({ path, label, icon })

const HOME: NavArea = { id: 'overview', label: 'Overview', icon: 'dashboard', pages: [
  page('', 'Overview', 'dashboard'),
  page('map', 'Map', 'map'),
  page('energy', 'Energy', 'bolt'),
  page('requirements', 'Requirements', 'list'),
  page('documentation', 'Documentation', 'file'),
] }
/** The digit keys 1, 2, ... jump to these, in this order. */
const AREAS: NavArea[] = [
  { id: 'dashboard', label: 'Dashboard', icon: 'screen', pages: [page('dashboard', 'Dashboard', 'screen')] },
  { id: 'apps', label: 'Apps', icon: 'grid', pages: [page('apps', 'Apps', 'grid')] },
  { id: 'machines', label: 'Machines', icon: 'machines', pages: [
    page('machines', 'Machines', 'machines'),
    page('rollout', 'Rollout', 'play'),
    page('updates', 'Updates', 'updates'),
    page('sizing', 'Optimization', 'gauge'),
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
  { id: 'services', label: 'External services', icon: 'plug', pages: [page('integrations', 'External services', 'plug')] },
  { id: 'activity', label: 'Activity', icon: 'activity', pages: [
    page('runs', 'Runs', 'activity'),
    page('jobs', 'Jobs', 'jobs'),
    page('checks', 'Checks', 'check'),
    page('history', 'History', 'history'),
  ] },
  { id: 'blocks', label: 'Building blocks', icon: 'modules', pages: [
    page('modules', 'Modules', 'modules'),
    page('variables', 'Variables', 'variables'),
    page('secrets', 'Secrets', 'key'),
    page('code', 'Code', 'code'),
  ] },
  { id: 'chat', label: 'Chat', icon: 'chat', pages: [page('chat', 'Chat', 'chat')] },
]
const SETTINGS: NavArea = { id: 'settings', label: 'Settings', icon: 'settings', pages: [
  page('settings', 'Settings', 'settings'),
  page('service', 'Proxer service', 'power'),
  page('notifications', 'Notifications', 'bell'),
  page('users', 'Users', 'users'),
  page('account', 'Your account', 'key'),
  page('proxer-update', 'Proxer update', 'updates'),
  page('logs', 'System log', 'log'),
] }

/** Pages only admins can use. */
const ADMIN_PAGES = new Set(['users', 'logs', 'service'])
/** Pages about every machine at once: closed to somebody who is limited to some (access.py). */
const WHOLE_PAGES = new Set(['energy', 'documentation', 'variables', 'checks', 'code', 'history', 'integrations', 'certificates', 'subnets', 'dns', 'proxy', 'storage', 'settings', 'notifications', 'proxer-update'])

/** What this account sees: pages it cannot use are left out, and an area without a page as well. */
export function navFor({ admin, limited, chat }: NavAccess): { home: NavArea; areas: NavArea[]; settings: NavArea } {
  const open = (a: NavArea): NavArea => ({ ...a, pages: a.pages.filter((p) => (admin || !ADMIN_PAGES.has(p.path)) && !(limited && WHOLE_PAGES.has(p.path))) })
  return { home: open(HOME), areas: AREAS.filter((a) => chat || a.id !== 'chat').map(open).filter((a) => a.pages.length > 0), settings: open(SETTINGS) }
}

/** Where an area's entry leads: its first page. */
export const areaPath = (a: NavArea) => a.pages[0].path

/** Addresses without a line of their own, and the page they belong to. The audit log is a side of the page History. */
const PART_OF: Record<string, string> = { vms: 'machines', hosts: 'machines', import: 'machines', audit: 'history' }
/** Pages that became a part of another one: old links, bookmarks and messages still lead there (router.ts). */
const MOVED: Record<string, string[]> = { 'what-runs': ['map', 'list'], drift: ['rollout', '~drift'], deletions: ['rollout', '~deletions'], schedules: ['checks', 'schedules'] }
/** The address a route has today, or null when it is up to date. */
export const movedTo = (route: string[]): string[] | null => (Object.hasOwn(MOVED, route[0] ?? '') ? [...MOVED[route[0]], ...route.slice(1)] : null)
/** The page of the navigation a route belongs to. */
export const pageOf = (route: string[]) => PART_OF[route[0]] ?? route[0] ?? ''

/** Other words a page is found by in the search: what people call it, and what is on it. */
const ALSO: Record<string, string> = {
  '': 'start home', dashboard: 'services links tiles start homepage homarr dashy kiosk bookmarks', map: 'topology diagram dependencies graph live status systems', energy: 'power watts kwh electricity consumption cost price smart plug home assistant', requirements: 'needs missing setup', documentation: 'docs obsidian markdown notes wiki export zip', machines: 'vms containers lxc hosts hardware inventory',
  rollout: 'deploy apply plan roll out',
  sizing: 'rightsizing size cpu ram memory load usage waste resources optimize optimise',
  updates: 'apt upgrade packages container images', images: 'templates cloud image build',
  subnets: 'subnet ipam ip address network range', dns: 'records names zone', proxy: 'nginx proxy manager hosts reverse',
  certificates: 'tls ssl lets encrypt acme', backups: 'pbs vzdump restore test', storage: 'nas truenas nfs smb datasets',
  runs: 'history log output queue', jobs: 'pipeline schedule cron webhook templates', checks: 'drift interval service checks space vulnerabilities',
  history: 'git commits changes',
  modules: 'baseline hub software', variables: 'inputs values', secrets: 'vault password token key environment',
  code: 'yaml files workspace git', settings: 'proxmox defaults log level public url hub', service: 'port certificate restart https',
  chat: 'ai assistant ask question model llm talk',
  integrations: 'integration connections pihole adguard technitium unifi cloudflare npm truenas pbs home assistant',
  notifications: 'discord telegram ntfy mail smtp webhook channel daily summary', users: 'accounts roles groups api tokens oidc sso login',
  account: 'password', 'proxer-update': 'version release upgrade', logs: 'log journal debug',
}
/** Places inside a page that people look for by name, and the things one starts from the search. */
const INSIDE: { label: string; hint: string; icon: string; path: string; page: string; also?: string; whole?: boolean }[] = [
  { label: 'What runs where', hint: 'Map', icon: 'machines', path: '/map/list', page: 'map', also: 'services ports where list' },
  { label: 'Plugs and electricity price', hint: 'Energy', icon: 'bolt', path: '/energy/devices', page: 'energy', also: 'assign sensors devices kwh cost', whole: true },
  { label: 'Dashboard alone (kiosk)', hint: 'Dashboard', icon: 'external', path: '/dashboard/kiosk', page: 'dashboard', also: 'wall screen tablet full screen' },
  { label: 'Drift', hint: 'Rollout', icon: 'eye', path: '/rollout/~drift', page: 'rollout', also: 'differences adopt revert' },
  { label: 'Deletions', hint: 'Rollout', icon: 'trash', path: '/rollout/~deletions', page: 'rollout', also: 'approval approve tokens', whole: true },
  { label: 'Schedules', hint: 'Checks', icon: 'clock', path: '/checks/schedules', page: 'checks', also: 'cron next runs timetable' },
  { label: 'Hub', hint: 'Modules', icon: 'layers', path: '/modules/~hub', page: 'modules', also: 'install catalog store' },
  { label: 'Baseline', hint: 'Modules', icon: 'shield', path: '/modules/~baseline', page: 'modules', also: 'modules for every machine' },
  { label: 'New machine', hint: 'Machines', icon: 'plus', path: '/vms/new', page: 'machines', also: 'create add vm container' },
  { label: 'Import from Proxmox', hint: 'Machines', icon: 'plus', path: '/import', page: 'machines', also: 'existing vms take over' },
  { label: 'New job', hint: 'Jobs', icon: 'plus', path: '/jobs/new', page: 'jobs', also: 'create add schedule template' },
  { label: 'New app', hint: 'Apps', icon: 'plus', path: '/apps/new', page: 'apps', also: 'install add' },
  { label: 'Connect a service', hint: 'External services', icon: 'plus', path: '/integrations/new', page: 'integrations', also: 'add new connections integration dns proxy nas watch monitor url port nfs' },
  { label: 'Proxmox connection', hint: 'Settings', icon: 'settings', path: '/settings/proxmox', page: 'settings', also: 'endpoint address token tls' },
  { label: 'Defaults for new machines', hint: 'Settings', icon: 'settings', path: '/settings/defaults', page: 'settings', also: 'node storage bridge user ssh key image disk' },
  { label: 'AI mode', hint: 'Settings', icon: 'chat', path: '/settings/ai', page: 'settings', also: 'chat assistant model llm switch on' },
  { label: 'Runs', hint: 'Settings', icon: 'settings', path: '/settings/runs', page: 'settings', also: 'parallel at once backup before replace engine' },
  { label: 'This Proxer', hint: 'Settings', icon: 'settings', path: '/settings/proxer', page: 'settings', also: 'log level public url acme e-mail' },
  { label: 'Git remote', hint: 'Settings', icon: 'settings', path: '/settings/git', page: 'settings', also: 'mirror push repository ssh' },
  { label: 'Hub indexes', hint: 'Settings', icon: 'settings', path: '/settings/hub', page: 'settings', also: 'sources index url refresh' },
  { label: 'Proxmox resources', hint: 'Settings', icon: 'settings', path: '/settings/resources', page: 'settings', also: 'pool storage static templates vm ids' },
  { label: 'API tokens', hint: 'Users', icon: 'key', path: '/users/tokens', page: 'users', also: 'token mcp cli script' },
]

/** The pages as entries of the search (Ctrl K), then what is inside them. The audit log is found by its name too, by those who may read it. */
export function searchPages({ home, areas, settings }: ReturnType<typeof navFor>, admin: boolean, limited = false) {
  const all: { label: string; hint: string; icon: string; path: string; also?: string }[] = [home, ...areas, settings].flatMap((a) => a.pages.map((p) => (
    { label: p.label, hint: a.pages.length > 1 ? a.label : 'Page', icon: p.icon, path: `/${p.path}`, also: ALSO[p.path] })))
  const at = all.findIndex((p) => p.path === '/history')
  if (admin && at >= 0) all.splice(at + 1, 0, { label: 'Audit log', hint: all[at].hint, icon: 'list', path: '/audit', also: 'who changed started' })
  const open = new Set(all.map((p) => p.path.slice(1)))
  // `whole`, and the hub: about every machine, not for an account with some of them
  return [...all, ...INSIDE.filter((x) => open.has(x.page) && !(limited && (x.whole || x.path.startsWith('/modules/~hub')))).map(({ label, hint, icon, path, also }) => ({ label, hint, icon, path, also }))]
}

/** Pages whose sub-pages stand alone, with their own way back: there the tabs of the area make room. */
const WITH_DETAILS = new Set(['hosts', 'jobs', 'modules', 'integrations'])
export const isDetail = (route: string[]) =>
  route[0] === 'vms' || route[0] === 'import' || (WITH_DETAILS.has(route[0] ?? '') && route.length > 1 && !(route[0] === 'modules' && route[1].startsWith('~')))
