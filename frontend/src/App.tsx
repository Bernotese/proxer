import { useEffect, useMemo, useState } from 'react'
import { api, ApiError, sessionRestored, UNAUTHORIZED } from './api'
import { useRoute } from './router'
import { useTheme } from './theme'
import type { AuthStatus, Info, Me } from './types'
import { MeContext } from './me'
import Users from './pages/Users'
import { Icon } from './components/icons'
import { Led } from './components/ui'
import CommandPalette, { type PaletteItem } from './components/CommandPalette'
import Login from './pages/Login'
import SessionExpired from './components/SessionExpired'
import VmList from './pages/VmList'
import VmEditor from './pages/VmEditor'
import Hosts from './pages/Hosts'
import HostEditor from './pages/HostEditor'
import CodeBrowser from './pages/CodeBrowser'
import Jobs from './pages/Jobs'
import History from './pages/History'
import Logs from './pages/Logs'
import SettingsPage from './pages/Settings'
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

/** Sidebar navigation: [path, label, icon] per group. Add a page by adding a line to its group. */
const NAV: { group: string; items: [string, string, string][] }[] = [
  { group: 'Infrastructure', items: [
    ['', 'Machines', 'machines'],
    ['hosts', 'Hosts', 'host'],
    ['rollout', 'Rollout', 'play'],
    ['images', 'Images', 'image'],
    ['updates', 'Updates', 'updates'],
  ] },
  { group: 'Automation', items: [
    ['jobs', 'Jobs', 'jobs'],
    ['schedules', 'Schedules', 'clock'],
  ] },
  { group: 'Configuration', items: [
    ['modules', 'Modules', 'modules'],
    ['secrets', 'Secrets', 'key'],
    ['integrations', 'Integrations', 'plug'],
    ['certificates', 'Certificates', 'shield'],
    ['variables', 'Variables', 'variables'],
    ['code', 'Code', 'code'],
  ] },
  { group: 'System', items: [
    ['history', 'History', 'history'],
    ['logs', 'System log', 'log'],
    ['users', 'Users', 'users'],
    ['settings', 'Settings', 'settings'],
  ] },
]
/** Pages only admins can use. */
const ADMIN_PAGES = new Set(['users', 'logs'])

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
  if (!auth.logged_in) return <Login configured={auth.configured} onLogin={() => { sessionRestored(); setExpired(false); check() }} />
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

const THEME_LABEL = { system: 'Theme: follows the system', light: 'Theme: light', dark: 'Theme: dark' } as const
const THEME_ICON = { system: 'auto', light: 'sun', dark: 'moon' } as const

function Shell({ authEnabled, minPassword, onLogout, expired, onResumed }: {
  authEnabled: boolean; minPassword: number; onLogout: () => Promise<void>; expired: boolean; onResumed: () => void
}) {
  const route = useRoute()
  const [info, setInfo] = useState<Info | null>(null)
  const [me, setMe] = useState<Me | null>(null)
  const [menu, setMenu] = useState(false)
  const [palette, setPalette] = useState(false)
  const [theme, nextTheme] = useTheme()
  const [logoutError, setLogoutError] = useState<string | null>(null)
  const [loggingOut, setLoggingOut] = useState(false)
  const logout = async () => {
    setLoggingOut(true); setLogoutError(null)
    try { await onLogout() } catch (e) { setLogoutError((e as Error).message) } finally { setLoggingOut(false) }
  }
  useEffect(() => { api.info().then(setInfo).catch(() => setInfo(null)) }, [])
  useEffect(() => { api.me().then(setMe).catch(() => setMe(null)) }, [])
  const nav = useMemo(() => NAV.map((g) => ({ ...g, items: g.items.filter(([p]) => !ADMIN_PAGES.has(p) || me?.admin) })), [me])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = e.target instanceof HTMLElement && (e.target.closest('input, textarea, select, [contenteditable]') !== null)
      if ((e.key === 'k' && (e.metaKey || e.ctrlKey)) || (e.key === '/' && !typing)) { e.preventDefault(); setPalette(true) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  const section = route[0] === 'vms' || route[0] === 'import' ? '' : route[0] ?? ''
  const pages = useMemo<PaletteItem[]>(() => nav.flatMap((g) => g.items.map(([path, label, icon]) => ({ label, hint: g.group, icon, path: `/${path}` }))), [nav])

  let page
  switch (route[0]) {
    case 'vms': page = <VmEditor key={route[1]} name={route[1] === 'new' ? undefined : route[1]} />; break
    case 'hosts':
      page = route[1] ? <HostEditor key={route[1]} name={route[1] === 'new' ? undefined : route[1]} /> : <Hosts />
      break
    case 'code': page = <CodeBrowser initial={route.slice(1).join('/')} />; break
    case 'jobs': page = <Jobs route={route.slice(1)} />; break
    case 'images': page = <Images />; break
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
    case 'variables': page = <Variables key={route[1] ?? ''} view={route[1]} />; break
    case 'updates': page = <Updates />; break
    case 'secrets': page = <Secrets selected={route.slice(1).join('/') || undefined} />; break
    case 'history': page = <History />; break
    case 'logs': page = <Logs />; break
    case 'users': page = <Users />; break
    case 'settings': page = <SettingsPage authEnabled={authEnabled} minPassword={minPassword} />; break
    default: page = <VmList />
  }

  return (
    <MeContext.Provider value={me}>
    <div className={menu ? 'shell menu-open' : 'shell'} inert={expired}>
      <a className="skip-link" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById('main')?.focus() }}>Skip to content</a>
      <header className="topbar">
        <button className="icon-btn" aria-label="Menu" aria-expanded={menu} onClick={() => setMenu((m) => !m)}><Icon name={menu ? 'x' : 'menu'} size={20} /></button>
        <a href="#/" className="brand"><span className="brand-tape">Proxer</span></a>
        <button className="icon-btn" aria-label="Search" onClick={() => setPalette(true)}><Icon name="search" size={20} /></button>
      </header>
      <aside className="sidebar">
        <a href="#/" onClick={() => setMenu(false)} className="brand"><span className="brand-tape">Proxer</span><span className="brand-sub">homelab control</span></a>
        <button className="search-btn" onClick={() => setPalette(true)}>
          <Icon name="search" /><span className="grow">Go to…</span><kbd>Ctrl K</kbd>
        </button>
        <nav aria-label="Main">
          {nav.map((g) => (
            <div key={g.group} className="nav-group">
              <div className="nav-title" id={`nav-${g.group}`}>{g.group}</div>
              <ul aria-labelledby={`nav-${g.group}`}>
                {g.items.map(([path, label, icon]) => (
                  <li key={path}>
                    <a href={`#/${path}`} onClick={() => setMenu(false)} className={section === path ? 'active' : ''} aria-current={section === path ? 'page' : undefined}>
                      <Icon name={icon} />{label}
                    </a>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </nav>
        <div className="sidebar-foot">
          {info && (
            (info.token_present ?? info.secrets_present)
              ? <div className="conn"><Led tone="ok" /> <span>Proxmox token set</span></div>
              : <div className="conn warn-conn"><Led tone="warn" /><span>No Proxmox token yet. Add it to <code>{info.secrets_file}</code>.</span></div>
          )}
          {me && authEnabled && (
            <div className="foot-user" title={me.kind === 'token' ? `API token ${me.name}` : `Signed in as ${me.name}`}>
              <Icon name="user" /><span className="grow ellipsis mono">{me.name}</span>
              <span className={`role-chip role-${me.role ?? 'viewer'}`}>{me.role ?? me.scope}</span>
            </div>
          )}
          <div className="foot-row">
            <span className="muted small mono">v{info?.version ?? '…'}</span>
            <span className="grow" />
            <button className="icon-btn" onClick={nextTheme} title={THEME_LABEL[theme]} aria-label={THEME_LABEL[theme]}><Icon name={THEME_ICON[theme]} /></button>
            {authEnabled && <button className="icon-btn" onClick={logout} disabled={loggingOut} title="Log out" aria-label="Log out"><Icon name="logout" /></button>}
          </div>
        </div>
      </aside>
      <div className="scrim" onClick={() => setMenu(false)} />
      <main className="content" id="main" tabIndex={-1}>
        {logoutError && <div className="error" role="alert"><Icon name="alert" /><span className="grow">{logoutError}</span><button onClick={logout}>Try again</button></div>}
        {page}
      </main>
      {palette && <CommandPalette pages={pages} onClose={() => { setPalette(false); setMenu(false) }} />}
    </div>
    {expired && <SessionExpired user={me?.kind === 'user' ? me.name : null}
      onResumed={() => { onResumed(); api.me().then(setMe).catch(() => {}) }} />}
    </MeContext.Provider>
  )
}
