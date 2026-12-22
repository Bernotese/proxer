import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import { api, ApiError, sessionRestored, UNAUTHORIZED } from './api'
import { go, useRoute } from './router'
import { dialogOpen, isTyping, searchKey } from './shortcuts'
import { useTheme } from './theme'
import type { AuthStatus, Info, Job, Me, StatusReport } from './types'
import { MeContext } from './me'
import Users from './pages/Users'
import { Icon } from './components/icons'
import { Led, Modal } from './components/ui'
import CommandPalette, { type PaletteItem } from './components/CommandPalette'
import Login from './pages/Login'
import SessionExpired from './components/SessionExpired'
import { PendingCommitBar } from './components/SaveNote'
import Dashboard from './pages/Dashboard'
import Setup from './components/Setup'
import VmList from './pages/VmList'
import VmEditor from './pages/VmEditor'
import Hosts from './pages/Hosts'
import HostEditor from './pages/HostEditor'
import CodeBrowser from './pages/CodeBrowser'
import Jobs from './pages/Jobs'
import History from './pages/History'
import Logs from './pages/Logs'
import SettingsPage from './pages/Settings'
import Backups from './pages/Backups'
import Images from './pages/Images'
import Integrations from './pages/Integrations'
import IntegrationEditor from './pages/IntegrationEditor'
import Modules from './pages/Modules'
import ModuleEditor from './pages/ModuleEditor'
import Schedules from './pages/Schedules'
import Updates from './pages/Updates'
import Secrets from './pages/Secrets'
import Variables from './pages/Variables'
import RolloutPage from './pages/Rollout'
import ImportVms from './pages/ImportVms'
import Certificates from './pages/Certificates'
import Subnets from './pages/Subnets'

/** One entry of the navigation: [path, label, icon]. */
type NavItem = [string, string, string]
/** The start page: the first entry of the island and where the logo leads. Its key is D. */
const HOME: NavItem = ['', 'Dashboard', 'dashboard']
/**
 * The navigation island: the dashboard, then ten areas in three groups. The digit keys 1-9 and 0 jump to
 * the areas in this order. Add an area by adding a line to its group (an eleventh has no digit key).
 */
const NAV: { group: string; items: NavItem[] }[] = [
  { group: 'Build', items: [
    ['machines', 'Machines', 'machines'],
    ['images', 'Images', 'image'],
    ['modules', 'Modules', 'modules'],
    ['variables', 'Variables', 'variables'],
    ['secrets', 'Secrets', 'key'],
  ] },
  { group: 'Run', items: [
    ['jobs', 'Jobs', 'jobs'],
    ['schedules', 'Schedules', 'clock'],
    ['updates', 'Updates', 'updates'],
  ] },
  { group: 'Trace', items: [
    ['code', 'Code', 'code'],
    ['history', 'History', 'history'],
  ] },
]
/** The pages behind "More" at the end of the island. */
const MORE: NavItem[] = [
  ['backups', 'Backups', 'disc'],
  ['hosts', 'Hosts', 'host'],
  ['rollout', 'Rollout', 'play'],
  ['subnets', 'Subnets', 'network'],
  ['integrations', 'Integrations', 'plug'],
  ['certificates', 'Certificates', 'shield'],
  ['users', 'Users', 'users'],
  ['logs', 'System log', 'log'],
]
const SETTINGS: NavItem = ['settings', 'Settings', 'settings']
/** Pages only admins can use. */
const ADMIN_PAGES = new Set(['users', 'logs'])
/** Pages about every machine at once: closed to somebody who is limited to some (access.py). */
const WHOLE_PAGES = new Set(['variables', 'schedules', 'code', 'history', 'integrations', 'certificates', 'subnets'])
const AREAS = NAV.flatMap((g) => g.items)
/**
 * The destinations that stay in the island on a narrow screen, each with its label. The others move into
 * the menu at its end, which lists them by group (see "Narrow screens" in docs/ui-design.md).
 */
const PRIMARY = new Set(['', 'machines', 'jobs', 'updates'])
const DIGITS = '1234567890'
const LABELS = Object.fromEntries([HOME, ...AREAS, ...MORE, SETTINGS].map(([path, label]) => [path, label]))
/** The areas a narrow screen shows in the menu instead of the island, by group. */
const menuAreas = NAV.map((g) => ({ group: g.group, items: g.items.filter(([p]) => !PRIMARY.has(p)) })).filter((g) => g.items.length > 0)
const SUB_LABELS: Record<string, string> = { new: 'New', edit: 'Edit', '~hub': 'Hub', '~baseline': 'Baseline' }

/** The path shown beside the logo: the area, then what is open inside it. */
function crumbs(route: string[]): { label: string; href?: string }[] {
  const [head, ...rest] = route
  if (head === 'vms') return [{ label: 'Machines', href: '#/machines' }, { label: rest[0] === 'new' ? 'New machine' : rest[0] ?? '' }]
  if (head === 'import') return [{ label: 'Machines', href: '#/machines' }, { label: 'Import from Proxmox' }]
  const area = { label: LABELS[head ?? ''] ?? head ?? HOME[1], href: `#/${head ?? ''}` }
  if (!rest.length) return [{ label: area.label }]
  return [area, ...rest.map((seg, i) => ({
    label: SUB_LABELS[seg] ?? seg,
    href: i < rest.length - 1 && head !== 'code' && head !== 'secrets' ? `#/${[head, ...rest.slice(0, i + 1)].map(encodeURIComponent).join('/')}` : undefined,
  }))]
}

const POLL_MS = 15000
/** What the top line shows about the system: can Proxer reach Proxmox, and which runs are going. */
function useSystemStatus() {
  const [conn, setConn] = useState<StatusReport | null>(null)
  const [runs, setRuns] = useState<Job[]>([])
  useEffect(() => {
    let stop = false
    let timer: number | undefined
    const tick = () => {
      if (!document.hidden) {
        api.status().then((r) => { if (!stop) setConn(r) })
          .catch((e) => { if (!stop) setConn({ configured: true, ok: false, error: (e as Error).message, checked: Date.now() / 1000, vms: {} }) })
        api.jobs().then((j) => { if (!stop) setRuns(j.filter((x) => x.status === 'running' || x.status === 'queued')) }).catch(() => {})
      }
      timer = window.setTimeout(tick, POLL_MS)
    }
    tick()
    return () => { stop = true; window.clearTimeout(timer) }
  }, [])
  return { conn, runs }
}

export default function App() {
  const [auth, setAuth] = useState<AuthStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  // The session ended while the app was in use: the login dialog goes on top, the page stays (see SessionExpired).
  const [expired, setExpired] = useState(false)
  const check = () => api.authStatus().then((a) => { setAuth(a); setError(null) }).catch((e) => setError(e.message))

  useEffect(() => {
    check()
    const onUnauthorized = () => setExpired(true)
    window.addEventListener(UNAUTHORIZED, onUnauthorized)
    return () => window.removeEventListener(UNAUTHORIZED, onUnauthorized)
  }, [])

  if (!auth) return <div className="login-wrap">{error ? <div className="error">Cannot reach Proxer: {error}</div> : null}</div>
  // No session on arrival, or after "Log out": the login page. A 401 that came in meanwhile needs no dialog.
  if (!auth.logged_in) return <Login configured={auth.configured} sso={auth.sso} onLogin={() => { sessionRestored(); setExpired(false); check() }} />
  const logout = async () => {
    try {
      // 401: the session is already over, which is what a logout wants
      await api.logout().catch((e) => { if (!(e instanceof ApiError && e.status === 401)) throw e })
      setAuth((a) => (a ? { ...a, logged_in: false } : a))
      check()
    } catch (e) {
      // the session may still be valid on the server: say so instead of pretending
      throw new Error(`Logout failed, the session may still be active: ${(e as Error).message}`)
    }
  }
  return <Shell authEnabled={auth.auth_enabled} minPassword={auth.min_password} onLogout={logout}
    expired={expired} onResumed={() => setExpired(false)} />
}

const SHORTCUTS: [string[], string][] = [
  [['Ctrl K', '/'], 'Search and jump to a page, machine, host, image or module'],
  [['D'], 'Open the dashboard'],
  [['1', '…', '9', '0'], 'Open an area of the navigation, in its order'],
  [[','], 'Open the settings'],
  [['T'], 'Switch between light and dark'],
  [['?'], 'Show this overview'],
  [['Ctrl Enter'], 'Machine editor: next step, or save'],
  [['B'], 'Machine editor: show or hide the blueprint (YAML)'],
  [['Esc'], 'Close a dialog'],
]

function Shell({ authEnabled, minPassword, onLogout, expired, onResumed }: {
  authEnabled: boolean; minPassword: number; onLogout: () => Promise<void>; expired: boolean; onResumed: () => void
}) {
  const route = useRoute()
  const [info, setInfo] = useState<Info | null>(null)
  const [me, setMe] = useState<Me | null>(null)
  const [node, setNode] = useState('')
  const [more, setMore] = useState(false)
  const [palette, setPalette] = useState(false)
  const [help, setHelp] = useState(false)
  const [theme, toggleTheme] = useTheme()
  const { conn, runs } = useSystemStatus()
  const [logoutError, setLogoutError] = useState<string | null>(null)
  const [loggingOut, setLoggingOut] = useState(false)
  const moreBox = useRef<HTMLDivElement>(null)
  const logout = async () => {
    setLoggingOut(true); setLogoutError(null)
    try { await onLogout() } catch (e) { setLogoutError((e as Error).message) } finally { setLoggingOut(false) }
  }
  useEffect(() => { api.info().then(setInfo).catch(() => setInfo(null)) }, [])
  useEffect(() => { api.me().then(setMe).catch(() => setMe(null)) }, [])
  useEffect(() => { api.settings().then((s) => setNode(s.default_node ?? '')).catch(() => {}) }, [])
  const limited = !!me?.machines
  const moreItems = useMemo(() => MORE.filter(([p]) => (!ADMIN_PAGES.has(p) || me?.admin) && !(limited && WHOLE_PAGES.has(p))), [me, limited])
  const nav = useMemo(() => NAV.map((g) => ({ ...g, items: g.items.filter(([p]) => !(limited && WHOLE_PAGES.has(p))) })).filter((g) => g.items.length > 0), [limited])
  // keyboard: Ctrl/Cmd+K and "/" search, D the dashboard, digits jump to the areas, "," settings, T theme, ? the overview
  const keys = useRef({ toggleTheme, limited })
  useEffect(() => { keys.current = { toggleTheme, limited } })
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // a dialog on top (the search itself included) keeps the keyboard: no search and no shortcut behind it
      const search = searchKey(e)
      if (search) {
        if (search === 'open') { e.preventDefault(); setPalette(true) }
        return
      }
      if (isTyping(e) || e.metaKey || e.ctrlKey || e.altKey || dialogOpen()) return
      const digit = e.key.length === 1 ? DIGITS.indexOf(e.key) : -1
      if (digit >= 0 && AREAS[digit] && !(keys.current.limited && WHOLE_PAGES.has(AREAS[digit][0]))) { e.preventDefault(); go(`/${AREAS[digit][0]}`) }
      else if (e.key === 'd' || e.key === 'D') { e.preventDefault(); go('/') }
      else if (e.key === ',') { e.preventDefault(); go('/settings') }
      else if (e.key === 't' || e.key === 'T') { e.preventDefault(); keys.current.toggleTheme() }
      else if (e.key === '?') { e.preventDefault(); setHelp(true) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  // the "More" menu closes on Escape, on a click outside and when the page changes
  useEffect(() => {
    if (!more) return
    const onDown = (e: MouseEvent) => { if (!moreBox.current?.contains(e.target as Node)) setMore(false) }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setMore(false) }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey) }
  }, [more])
  const section = route[0] === 'vms' || route[0] === 'import' ? 'machines' : route[0] ?? ''
  const pages = useMemo<PaletteItem[]>(() => [
    { label: HOME[1], hint: 'Start page', icon: HOME[2], path: '/' },
    ...nav.flatMap((g) => g.items.map(([path, label, icon]) => ({ label, hint: g.group, icon, path: `/${path}` }))),
    ...[...moreItems, SETTINGS].map(([path, label, icon]) => ({ label, hint: 'More', icon, path: `/${path}` })),
  ], [moreItems, nav])
  const trail = crumbs(route)
  const tokenSet = info ? (info.token_present ?? info.secrets_present) : true
  const connTone = !tokenSet ? 'warn' : !conn ? 'none' : conn.ok ? 'ok' : conn.configured ? 'bad' : 'warn'
  const connNode = Object.values(conn?.vms ?? {}).find((v) => v.node)?.node ?? node
  const connText = !tokenSet ? 'No Proxmox token' : !conn ? 'Connecting…' : conn.ok ? (connNode || 'Proxmox') : conn.configured ? 'Proxmox unreachable' : 'No Proxmox token'
  const connTitle = !tokenSet && info ? `No Proxmox token yet. Add it to ${info.secrets_file}.`
    : conn?.ok ? `Connected to Proxmox${connNode ? `, node ${connNode}` : ''}` : conn?.error ?? connText
  const themeLabel = theme === 'dark' ? 'Switch to light (T)' : 'Switch to dark (T)'

  let page
  switch (route[0]) {
    case 'vms': page = <VmEditor key={route[1]} name={route[1] === 'new' ? undefined : route[1]} />; break
    case 'hosts':
      page = route[1] ? <HostEditor key={route[1]} name={route[1] === 'new' ? undefined : route[1]} /> : <Hosts />
      break
    case 'code': page = <CodeBrowser initial={route.slice(1).join('/')} />; break
    case 'jobs': page = <Jobs route={route.slice(1)} />; break
    case 'backups': page = <Backups />; break
    case 'images': page = <Images focus={route[1]} />; break
    case 'integrations':
      page = route[1] ? <IntegrationEditor key={route[1]} id={route[1] === 'new' ? undefined : route[1]} /> : <Integrations />
      break
    case 'import': page = <ImportVms />; break
    case 'rollout': page = <RolloutPage key={route[1] ?? ''} vm={route[1]} />; break
    case 'modules':
      if (route[1] === 'new') page = <ModuleEditor key={`new-${route[2] ?? ''}`} from={route[2]} />
      else if (route[2] === 'edit') page = <ModuleEditor key={`edit-${route[1]}`} id={route[1]} />
      else page = <Modules key={route[1] ?? ''} selected={route[1]} />
      break
    case 'schedules': page = <Schedules />; break
    case 'certificates': page = <Certificates key={route[1] ?? ''} route={route.slice(1)} />; break
    case 'subnets': page = <Subnets key={route[1] ?? ''} route={route.slice(1)} />; break
    case 'variables': page = <Variables key={route[1] ?? ''} view={route[1]} />; break
    case 'updates': page = <Updates />; break
    case 'secrets': page = <Secrets selected={route.slice(1).join('/') || undefined} />; break
    case 'history': page = <History open={route[1]} />; break
    case 'logs': page = <Logs />; break
    case 'users': page = <Users />; break
    case 'settings': page = <SettingsPage authEnabled={authEnabled} minPassword={minPassword} />; break
    case 'machines': page = <VmList />; break
    default: page = <Dashboard />
  }

  return (
    <MeContext.Provider value={me}>
    <div className="shell" inert={expired}>
      <a className="skip-link" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById('main')?.focus() }}>Skip to content</a>
      <header className="topbar">
        <a href="#/" className="brand" aria-label="Proxer, to the dashboard"><span className="orb" aria-hidden="true" />PROXER</a>
        <nav className="crumbs" aria-label="Breadcrumb">
          <ol>
            {trail.map((c, i) => (
              <li key={`${i}-${c.label}`}>
                {c.href && i < trail.length - 1 ? <a href={c.href}>{c.label}</a> : <span aria-current="page">{c.label}</span>}
              </li>
            ))}
          </ol>
        </nav>
        <div className="top-tools">
          <button className="search-btn" onClick={() => setPalette(true)} aria-label="Search and jump (Ctrl K)">
            <Icon name="search" /><span className="grow">Search and jump</span><kbd>Ctrl K</kbd>
          </button>
          <a className="conn-pill" href="#/settings" title={connTitle} role="status">
            <Led tone={connTone} /><span>{connText}</span>
          </a>
          {runs.length > 0 && (
            <a className="conn-pill" href={`#/jobs/${runs[0].id}`} title="Open the run that is going">
              <Led tone="busy" /><span>{runs.length} {runs.length === 1 ? 'run' : 'runs'}</span>
            </a>
          )}
          <button className="icon-btn" onClick={toggleTheme} title={themeLabel} aria-label={themeLabel}><Icon name={theme === 'dark' ? 'sun' : 'moon'} size={18} /></button>
          <a className={section === 'settings' ? 'icon-btn active' : 'icon-btn'} href="#/settings" title="Settings (,)" aria-label="Settings"
            aria-current={section === 'settings' ? 'page' : undefined}><Icon name="settings" size={18} /></a>
          <button className="version-btn" onClick={() => setHelp(true)} title="Version and keyboard shortcuts (?)">v{info?.version ?? '…'}</button>
          {me && authEnabled && (
            <span className="who" title={me.kind === 'token' ? `API token ${me.name}` : `Signed in as ${me.name}`}>
              <span className="who-name">{me.name}</span>
              <span className={`role-chip role-${me.role ?? 'viewer'}`}>{me.role ?? me.scope}</span>
            </span>
          )}
          {authEnabled && <button className="icon-btn" onClick={logout} disabled={loggingOut} title="Log out" aria-label="Log out"><Icon name="logout" size={18} /></button>}
        </div>
      </header>
      <div className="island-wrap">
        <nav className="island" aria-label="Main">
          <div className="island-scroll">
            <ul aria-label="Start">
              <li className="nav-primary">
                <a href="#/" className={section === '' ? 'island-home active' : 'island-home'} aria-label={HOME[1]} aria-current={section === '' ? 'page' : undefined}
                  title={`${HOME[1]} (D)`} aria-keyshortcuts="D">
                  <Icon name={HOME[2]} size={17} /><span>{HOME[1]}</span>
                </a>
              </li>
            </ul>
            {nav.map((g, gi) => (
              <Fragment key={g.group}>
                {gi > 0 && <span className="island-sep" aria-hidden="true" />}
                <ul aria-label={g.group}>
                  {g.items.map(([path, label, icon]) => {
                    const key = DIGITS[AREAS.findIndex(([p]) => p === path)]
                    return (
                      <li key={path} className={PRIMARY.has(path) ? 'nav-primary' : undefined}>
                        <a href={`#/${path}`} className={section === path ? 'active' : ''} aria-current={section === path ? 'page' : undefined}
                          title={`${label} (${key})`} aria-keyshortcuts={key}>
                          <Icon name={icon} size={17} /><span>{label}</span>
                        </a>
                      </li>
                    )
                  })}
                </ul>
              </Fragment>
            ))}
          </div>
          <span className="island-sep" aria-hidden="true" />
          <div ref={moreBox}>
            <button className={`island-more${moreItems.some(([p]) => p === section) ? ' active' : ''}${menuAreas.some((g) => g.items.some(([p]) => p === section)) ? ' active-narrow' : ''}`}
              aria-haspopup="true" aria-expanded={more} title="More pages" onClick={() => setMore((m) => !m)}>
              <Icon name="more" size={17} /><span className="more-wide">More</span><span className="more-narrow">Menu</span>
            </button>
            {more && (
              <div className="menu">
                {/* shown on a narrow screen only: the areas that have no room in the island there */}
                <div className="menu-narrow">
                  {menuAreas.map((g) => (
                    <Fragment key={g.group}>
                      <div className="menu-group">{g.group}</div>
                      {g.items.map(([path, label, icon]) => (
                        <a key={path} href={`#/${path}`} className={section === path ? 'active' : ''} aria-current={section === path ? 'page' : undefined}
                          onClick={() => setMore(false)}>
                          <Icon name={icon} size={17} /><span>{label}</span>
                        </a>
                      ))}
                    </Fragment>
                  ))}
                  <div className="menu-group">More</div>
                </div>
                {moreItems.map(([path, label, icon]) => (
                  <a key={path} href={`#/${path}`} className={section === path ? 'active' : ''} aria-current={section === path ? 'page' : undefined}
                    onClick={() => setMore(false)}>
                    <Icon name={icon} size={17} /><span>{label}</span>
                  </a>
                ))}
              </div>
            )}
          </div>
        </nav>
      </div>
      <main className="content" id="main" tabIndex={-1}>
        {logoutError && <div className="error" role="alert"><Icon name="alert" /><span className="grow">{logoutError}</span><button onClick={logout}>Try again</button></div>}
        <PendingCommitBar />
        {page}
      </main>
      <div id="overlays" />
      {me && <Setup />}
      {palette && <CommandPalette pages={pages} onClose={() => setPalette(false)} />}
      {help && (
        <Modal className="narrow" title="Proxer" onClose={() => setHelp(false)}>
          <div className="about-line">
            <span>Version <strong>{info?.version ?? '…'}</strong></span>
            <span className="row gap center"><Led tone={connTone} />{connText}</span>
          </div>
          <h4 className="keys-title">Keyboard shortcuts</h4>
          <dl className="keys">
            {SHORTCUTS.map(([k, what]) => (
              <Fragment key={what}>
                <dt>{k.map((x) => (x === '…' ? <span key={x} className="muted">…</span> : <kbd key={x}>{x}</kbd>))}</dt>
                <dd>{what}</dd>
              </Fragment>
            ))}
          </dl>
        </Modal>
      )}
    </div>
    {expired && <SessionExpired user={me?.kind === 'user' ? me.name : null}
      onResumed={() => { onResumed(); api.me().then(setMe).catch(() => {}) }} />}
    </MeContext.Provider>
  )
}
