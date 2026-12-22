import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import { api, ApiError, sessionRestored, UNAUTHORIZED } from './api'
import { areaPath, navFor } from './nav'
import { go, useRoute } from './router'
import { dialogOpen, isTyping, searchKey } from './shortcuts'
import { useTheme } from './theme'
import type { AuthStatus, Info, Job, Me, StatusReport } from './types'
import { MeContext } from './me'
import Users from './pages/Users'
import Account from './pages/Account'
import Notifications from './pages/Notifications'
import { Icon } from './components/icons'
import { Led, Modal } from './components/ui'
import { AreaTabs, SideNav } from './components/Navigation'
import CommandPalette, { type PaletteItem } from './components/CommandPalette'
import Login from './pages/Login'
import SessionExpired from './components/SessionExpired'
import { PendingCommitBar } from './components/SaveNote'
import OpenChangesBar from './components/OpenChangesBar'
import { useOpenChangesWatch } from './openChanges'
import Dashboard from './pages/Dashboard'
import Setup from './components/Setup'
import Apps, { AppPage } from './pages/Apps'
import AppForm, { PickSet } from './pages/AppForm'
import VmList from './pages/VmList'
import VmEditor from './pages/VmEditor'
import HostEditor from './pages/HostEditor'
import CodeBrowser from './pages/CodeBrowser'
import Jobs from './pages/Jobs'
import History from './pages/History'
import Logs from './pages/Logs'
import SettingsPage from './pages/Settings'
import Backups from './pages/Backups'
import { RestoreReport } from './pages/RestoreTests'
import DriftPage from './pages/Drift'
import Runs from './pages/Runs'
import Storage from './pages/Storage'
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
import Dns from './pages/Dns'
import Proxy from './pages/Proxy'

const POLL_MS = 15000
/** What the side bar shows about the system: can Proxer reach Proxmox, and which runs are going. */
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
  [['Ctrl K', '/'], 'Search and jump to a page, app, machine, host, image or module'],
  [['D'], 'Open the overview'],
  [['1', '…', '6'], 'Open an area of the side bar, in its order'],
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
  const [palette, setPalette] = useState(false)
  const [help, setHelp] = useState(false)
  const [theme, toggleTheme] = useTheme()
  const { conn, runs } = useSystemStatus()
  useOpenChangesWatch(runs.map((r) => r.id).join())
  const [logoutError, setLogoutError] = useState<string | null>(null)
  const [loggingOut, setLoggingOut] = useState(false)
  const logout = async () => {
    setLoggingOut(true); setLogoutError(null)
    try { await onLogout() } catch (e) { setLogoutError((e as Error).message) } finally { setLoggingOut(false) }
  }
  useEffect(() => { api.info().then(setInfo).catch(() => setInfo(null)) }, [])
  useEffect(() => { api.me().then(setMe).catch(() => setMe(null)) }, [])
  useEffect(() => { api.settings().then((s) => setNode(s.default_node ?? '')).catch(() => {}) }, [])
  const nav = useMemo(() => navFor({ admin: !!me?.admin, limited: !!me?.machines }), [me])
  // keyboard: Ctrl/Cmd+K and "/" search, D the overview, digits jump to the areas, "," settings, T theme, ? the overview
  const keys = useRef({ toggleTheme, nav })
  useEffect(() => { keys.current = { toggleTheme, nav } })
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // a dialog on top (the search itself included) keeps the keyboard: no search and no shortcut behind it
      const search = searchKey(e)
      if (search) {
        if (search === 'open') { e.preventDefault(); setPalette(true) }
        return
      }
      if (isTyping(e) || e.metaKey || e.ctrlKey || e.altKey || dialogOpen()) return
      const area = /^[1-9]$/.test(e.key) ? keys.current.nav.areas[Number(e.key) - 1] : undefined
      if (area) { e.preventDefault(); go(`/${areaPath(area)}`) }
      else if (e.key === 'd' || e.key === 'D') { e.preventDefault(); go('/') }
      else if (e.key === ',') { e.preventDefault(); go('/settings') }
      else if (e.key === 't' || e.key === 'T') { e.preventDefault(); keys.current.toggleTheme() }
      else if (e.key === '?') { e.preventDefault(); setHelp(true) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  const pages = useMemo<PaletteItem[]>(() => [nav.home, ...nav.areas, nav.settings].flatMap((a) => a.pages.map((p) => (
    { label: p.label, hint: a.pages.length > 1 ? a.label : 'Page', icon: p.icon, path: `/${p.path}`, also: p.path === '' ? 'dashboard start' : undefined }))), [nav])
  const tokenSet = info ? (info.token_present ?? info.secrets_present) : true
  const connTone = !tokenSet ? 'warn' : !conn ? 'none' : conn.ok ? 'ok' : conn.configured ? 'bad' : 'warn'
  const connNode = Object.values(conn?.vms ?? {}).find((v) => v.node)?.node ?? node
  const connText = !tokenSet ? 'No Proxmox token' : !conn ? 'Connecting…' : conn.ok ? (connNode || 'Proxmox') : conn.configured ? 'Proxmox unreachable' : 'No Proxmox token'
  const connTitle = !tokenSet && info ? `No Proxmox token yet. Add it to ${info.secrets_file}.`
    : conn?.ok ? `Connected to Proxmox${connNode ? `, node ${connNode}` : ''}` : conn?.error ?? connText
  const themeLabel = theme === 'dark' ? 'Switch to light (T)' : 'Switch to dark (T)'

  const account = <Account authEnabled={authEnabled} minPassword={minPassword} />
  // an account limited to some machines finds its own login where the others find the settings (access.py)
  const at = me?.machines && route[0] === 'settings' ? ['account'] : route
  let page
  switch (route[0]) {
    case 'vms': page = <VmEditor key={route[1]} name={route[1] === 'new' ? undefined : route[1]} />; break
    case 'hosts':
      page = route[1] ? <HostEditor key={route[1]} name={route[1] === 'new' ? undefined : route[1]} /> : <VmList key="hosts" kind="host" />
      break
    case 'apps':
      if (!route[1]) page = <Apps />
      else if (route[1] === 'new') page = route[2] ? <AppForm key={`new-${route[2]}`} set={route[2]} /> : <PickSet />
      else page = route[2] === 'edit' ? <AppForm key={`edit-${route[1]}`} id={route[1]} version={route[3]} /> : <AppPage key={route[1]} id={route[1]} />
      break
    case 'code': page = <CodeBrowser initial={route.slice(1).join('/')} />; break
    case 'jobs': page = <Jobs route={route.slice(1)} />; break
    case 'backups': page = route[1] === 'test' && route[2] ? <RestoreReport key={route[2]} id={route[2]} /> : <Backups />; break
    case 'storage': page = <Storage only={route[1]} />; break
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
    case 'runs': page = <Runs state={route[1]} />; break
    case 'drift': page = <DriftPage only={route[1]} />; break
    case 'schedules': page = <Schedules />; break
    case 'certificates': page = <Certificates key={route[1] ?? ''} route={route.slice(1)} />; break
    case 'dns': page = <Dns only={route[1]} />; break
    case 'proxy': page = <Proxy only={route[1]} />; break
    case 'subnets': page = <Subnets key={route[1] ?? ''} route={route.slice(1)} />; break
    case 'variables': page = <Variables key={route[1] ?? ''} view={route[1]} />; break
    case 'updates': page = <Updates />; break
    case 'secrets': page = <Secrets selected={route.slice(1).join('/') || undefined} />; break
    case 'history': page = <History open={route[1]} />; break
    case 'logs': page = <Logs />; break
    case 'users': page = <Users section={route[1]} />; break
    case 'settings': page = me?.machines ? account : <SettingsPage section={route[1]} />; break
    case 'notifications': page = <Notifications />; break
    case 'account': page = account; break
    case 'machines': page = <VmList key="machines" />; break
    default: page = <Dashboard />
  }

  return (
    <MeContext.Provider value={me}>
    <div className="shell" inert={expired}>
      <a className="skip-link" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById('main')?.focus() }}>Skip to content</a>
      <SideNav nav={nav} route={at} onSearch={() => setPalette(true)} status={(
        <>
          <a className="side-line" href="#/settings/proxmox" title={connTitle}><Led tone={connTone} /><span>{connText}</span></a>
          {runs.length > 0 && (
            <a className="side-line" href={`#/jobs/${runs[0].id}`} title="Open the run that is going">
              <Led tone="busy" /><span>{runs.length} {runs.length === 1 ? 'run' : 'runs'} going</span>
            </a>
          )}
        </>
      )} foot={(
        <div className="side-account">
          {me && authEnabled && (
            <a className="who" href="#/account" title={me.kind === 'token' ? `API token ${me.name}` : `Signed in as ${me.name}`}>
              <span className="who-name">{me.name}</span><span className="muted small">{me.role ?? me.scope}</span>
            </a>
          )}
          <button className="icon-btn" onClick={toggleTheme} title={themeLabel} aria-label={themeLabel}><Icon name={theme === 'dark' ? 'sun' : 'moon'} size={18} /></button>
          {authEnabled && <button className="icon-btn" onClick={logout} disabled={loggingOut} title="Log out" aria-label="Log out"><Icon name="logout" size={18} /></button>}
          <button className="version-btn" onClick={() => setHelp(true)} title="Version and keyboard shortcuts (?)">v{info?.version ?? '…'}</button>
        </div>
      )} />
      <main className="content" id="main" tabIndex={-1}>
        {logoutError && <div className="error" role="alert"><Icon name="alert" /><span className="grow">{logoutError}</span><button onClick={logout}>Try again</button></div>}
        <PendingCommitBar />
        <OpenChangesBar route={route} />
        <AreaTabs nav={nav} route={at} />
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
