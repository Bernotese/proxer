import { Fragment, Suspense, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { api, ApiError, sessionRestored, UNAUTHORIZED } from './api'
import { areaPath, navFor, searchPages } from './nav'
import { go, useRouting } from './router'
import { dialogOpen, isTyping, MOD, searchKey } from './shortcuts'
import { usePageFade } from './motion'
import { sharedKey } from './serviceDashboard'
import { useTheme } from './theme'
import type { AuthStatus, Info, Me, StatusReport } from './types'
import { MeContext } from './me'
import { Icon } from './components/icons'
import { Led, Modal, PageSkeleton } from './components/ui'
import { AreaTabs, SideNav } from './components/Navigation'
import CommandPalette, { type PaletteItem } from './components/CommandPalette'
import Login from './pages/Login'
import * as P from './lazyPages'
import SessionExpired from './components/SessionExpired'
import { ConfirmHost, forgetQuestion } from './components/Confirm'
import { SavedHost } from './components/Saved'
import { PendingCommitBar } from './components/SaveNote'
import OpenChangesBar from './components/OpenChangesBar'
import { useOpenChangesWatch } from './openChanges'
import { useActiveRuns } from './runs'
import { useAiMode } from './aiMode'
import { isAway } from './reconnect'
import { useNewRelease, useReleaseWatch } from './proxerUpdate'
import Setup from './components/Setup'

const POLL_MS = 15000, AWAY_POLL_MS = 3000
/** What the side bar shows about the system: can Proxer reach Proxmox, and which runs are going. */
function useSystemStatus() {
  const [conn, setConn] = useState<StatusReport | null>(null)
  const [away, setAway] = useState(false)  // Proxer itself does not answer (a restart, an update): that says nothing about Proxmox
  useEffect(() => {
    let stop = false
    let timer: number | undefined
    let lost = false
    const tick = () => {
      if (!document.hidden) {
        api.status().then((r) => { lost = false; if (!stop) { setConn(r); setAway(false) } }, (e) => {
          lost = isAway(e)
          if (stop) return
          setAway(lost)
          if (!lost) setConn({ configured: true, ok: false, error: (e as Error).message, checked: Date.now() / 1000, vms: {} })
        })
      }
      timer = window.setTimeout(tick, lost ? AWAY_POLL_MS : POLL_MS)
    }
    tick()
    return () => { stop = true; window.clearTimeout(timer) }
  }, [])
  return { conn, away, runs: useActiveRuns() }
}

const onHash = (changed: () => void) => { window.addEventListener('hashchange', changed); return () => window.removeEventListener('hashchange', changed) }

/** The lasting link to the dashboard stands before everything else: it needs no login, and nothing of the app is asked for. */
export default function App() {
  const key = useSyncExternalStore(onHash, () => sharedKey(window.location.hash))
  if (key === null) return <SignedIn />
  return <main className="kiosk" id="main"><Suspense fallback={<PageSkeleton />}><P.SharedKiosk key={key} link={key} /></Suspense></main>
}

function SignedIn() {
  const [auth, setAuth] = useState<AuthStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  // The session ended while the app was in use: the login dialog goes on top, the page stays (see SessionExpired).
  const [expired, setExpired] = useState(false)
  const check = () => api.authStatus().then((a) => { setAuth(a); setError(null) }).catch((e) => setError(e.message))

  useEffect(() => {
    check()
    const onUnauthorized = () => { forgetQuestion(); setExpired(true) }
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
  [[`${MOD} K`, '/'], 'Search and jump to a page, app, machine, host, image or module'],
  [['D'], 'Open the overview'],
  [['1', '…', '9'], 'Open an area of the side bar, in its order'],
  [[','], 'Open the settings'],
  [['T'], 'Switch between light and dark'],
  [['?'], 'Show this overview'],
  [[`${MOD} Enter`], 'Machine editor: next step, or save'],
  [['B'], 'Machine editor: show or hide the blueprint (YAML)'],
  [['Esc'], 'Close a dialog'],
]

function Shell({ authEnabled, minPassword, onLogout, expired, onResumed }: {
  authEnabled: boolean; minPassword: number; onLogout: () => Promise<void>; expired: boolean; onResumed: () => void
}) {
  const { route, leaving } = useRouting()
  const [info, setInfo] = useState<Info | null>(null)
  const [me, setMe] = useState<Me | null>(null)
  const [node, setNode] = useState('')
  const [palette, setPalette] = useState(false)
  const [help, setHelp] = useState(false)
  const [theme, toggleTheme] = useTheme()
  const { conn, away, runs } = useSystemStatus()
  const going = runs.filter((r) => !r.waiting), waiting = runs.length - going.length
  useEffect(P.loadAll, [])
  const pageBox = useRef<HTMLDivElement>(null)
  usePageFade(pageBox, route.slice(0, 2).join('/'))
  useOpenChangesWatch(runs.map((r) => r.id).join())
  useReleaseWatch(!!me?.admin)
  const release = useNewRelease()
  const [logoutError, setLogoutError] = useState<string | null>(null)
  const [loggingOut, setLoggingOut] = useState(false)
  const logout = async () => {
    setLoggingOut(true); setLogoutError(null)
    try { await onLogout() } catch (e) { setLogoutError((e as Error).message) } finally { setLoggingOut(false) }
  }
  useEffect(() => { api.info().then(setInfo).catch(() => setInfo(null)) }, [])
  // the admin pages rest on the answer, so a failed question is asked again
  useEffect(() => {
    let timer: number | undefined, stop = false
    const ask = () => { api.me().then((m) => { if (!stop) setMe(m) }).catch(() => { if (!stop) timer = window.setTimeout(ask, 5000) }) }
    ask()
    return () => { stop = true; window.clearTimeout(timer) }
  }, [])
  useEffect(() => { api.settings().then((s) => setNode(s.default_node ?? '')).catch(() => {}) }, [])
  const kiosk = route[0] === 'dashboard' && route[1] === 'kiosk'  // the dashboard alone: nothing around it, and no key leads away
  const chat = useAiMode()
  const access = useMemo(() => ({ admin: !!me?.admin, limited: !!me?.machines, chat }), [me, chat])
  const nav = useMemo(() => navFor(access), [access])
  // keyboard: Ctrl/Cmd+K and "/" search, D the overview, digits jump to the areas, "," settings, T theme, ? the overview
  const keys = useRef({ toggleTheme, nav, kiosk })
  useEffect(() => { keys.current = { toggleTheme, nav, kiosk } })
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (keys.current.kiosk) return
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
  const pages = useMemo<PaletteItem[]>(() => searchPages(navFor(access), !!me?.admin, access.limited), [access, me])
  const tokenSet = info ? (info.token_present ?? info.secrets_present) : true
  const connTone = away ? 'warn' : !tokenSet ? 'warn' : !conn ? 'none' : conn.ok ? 'ok' : conn.configured ? 'bad' : 'warn'
  const connNode = Object.values(conn?.vms ?? {}).find((v) => v.node)?.node ?? node
  const connText = away ? 'Proxer does not answer' : !tokenSet ? 'No Proxmox token' : !conn ? 'Connecting…' : conn.ok ? (connNode || 'Proxmox') : conn.configured ? 'Proxmox unreachable' : 'No Proxmox token'
  const connTitle = away ? 'Proxer itself does not answer at the moment. The page asks again every few seconds.'
    : !tokenSet && info ? `No Proxmox token yet. Add it to ${info.secrets_file}.`
    : conn?.ok ? `Connected to Proxmox${connNode ? `, node ${connNode}` : ''}` : conn?.error ?? connText
  const themeLabel = theme === 'dark' ? 'Switch to light (T)' : 'Switch to dark (T)'

  const account = <P.Account authEnabled={authEnabled} minPassword={minPassword} />
  // an account limited to some machines finds its own login where the others find the settings (access.py)
  const at = me?.machines && route[0] === 'settings' ? ['account']
    : route[0] === 'settings' && route[1] === 'update' ? ['proxer-update'] : route  // its address before it was a page of its own
  let page
  switch (at[0]) {
    case 'vms':
      if (route[1] === 'draft') { page = <P.VmEditor key={`draft/${route[2]}`} draft={route[2]} />; break }
      page = <P.VmEditor key={route[1] === 'new' ? `new/${route[2] ?? ''}` : route[1]} name={route[1] === 'new' ? undefined : route[1]} from={route[1] === 'new' ? route[2] : undefined}
      addModule={route[1] !== 'new' && route[2] === 'add-module' ? route[3] : undefined} modulesFirst={route[1] !== 'new' && route[2] === 'modules'} />; break
    case 'hosts':
      page = route[1] ? <P.HostEditor key={route[1]} name={route[1] === 'new' ? undefined : route[1]} addModule={route[1] !== 'new' && route[2] === 'add-module' ? route[3] : undefined} modulesFirst={route[1] !== 'new' && route[2] === 'modules'} /> : <P.VmList key="hosts" kind="host" />
      break
    case 'apps':
      if (!route[1]) page = <P.Apps />
      else if (route[1] === 'draft') page = <P.AppForm key={`draft-${route[2]}`} draft={route[2]} />
      else if (route[1] === 'new') page = route[2] ? <P.AppForm key={`new-${route[2]}`} set={route[2]} /> : <P.PickSet />
      else page = route[2] === 'edit' ? <P.AppForm key={`edit-${route[1]}`} id={route[1]} version={route[3]} /> : <P.AppPage key={route[1]} id={route[1]} />
      break
    case 'chat': page = <P.Chat />; break
    case 'map': page = route[1] === 'list' ? <P.WhatRuns /> : <P.LabMap />; break
    case 'sizing': page = <P.Sizing />; break
    case 'energy': page = route[1] === 'devices' ? <P.EnergyDevices /> : <P.Energy />; break
    case 'dashboard': page = <P.ServiceDashboard />; break
    case 'documentation': page = <P.Documentation at={route.slice(1).join('/')} />; break
    case 'requirements': page = <P.Requirements />; break
    case 'code': page = <P.CodeBrowser initial={route.slice(1).join('/')} />; break
    case 'jobs': page = <P.Jobs route={route.slice(1)} />; break
    case 'backups': page = route[1] === 'test' && route[2] ? <P.RestoreReport key={route[2]} id={route[2]} /> : <P.Backups />; break
    case 'storage': page = <P.Storage only={route[1]} />; break
    case 'images': page = <P.Images focus={route[1]} />; break
    case 'integrations':
      if (route[1] === 'new') page = <P.IntegrationEditor key={`new/${route[2] ?? ''}`} type={route[2]} />
      else page = route[1] ? <P.IntegrationEditor key={`id/${route[1]}`} id={route[1]} /> : <P.Integrations />
      break
    case 'import': page = <P.ImportVms key={route[1] ?? ''} pick={Number(route[1]) || undefined} />; break
    case 'rollout': page = route[1] === '~drift' ? <P.DriftPage only={route[2]} /> : route[1] === '~deletions' ? <P.Deletions /> : <P.RolloutPage key={route[1] ?? ''} vm={route[1]} />; break
    case 'modules':
      if (route[1] === 'new') page = <P.ModuleEditor key={`new-${route[2] ?? ''}`} from={route[2]} />
      else if (route[2] === 'edit') page = <P.ModuleEditor key={`edit-${route[1]}`} id={route[1]} />
      else page = <P.Modules key={route[1] ?? ''} selected={route[1]} />
      break
    case 'runs': page = <P.Runs state={route[1]} />; break
    case 'checks': page = route[1] === 'schedules' ? <P.Schedules /> : <P.Checks />; break
    case 'certificates': page = <P.Certificates key={route[1] ?? ''} route={route.slice(1)} />; break
    case 'dns': page = <P.Dns only={route[1]} />; break
    case 'proxy': page = <P.Proxy only={route[1]} />; break
    case 'subnets': page = <P.Subnets key={route[1] ?? ''} route={route.slice(1)} />; break
    case 'variables': page = <P.Variables key={route[1] ?? ''} view={route[1]} />; break
    case 'updates': page = <P.Updates />; break
    case 'secrets': page = <P.Secrets selected={route.slice(1).join('/') || undefined} />; break
    case 'history': page = route[1] === 'file' && route[2]
      ? <P.History key={`file/${route.slice(2).join('/')}`} side="changes" file={route.slice(2).join('/')} />
      : <P.History key="all" side="changes" open={route[1]} />; break
    case 'audit': page = <P.History side="audit" />; break
    case 'logs': page = <P.Logs />; break
    case 'users': page = <P.Users section={route[1]} minPassword={minPassword} />; break
    case 'settings': page = <P.SettingsPage section={route[1]} />; break
    case 'proxer-update': page = <P.ProxerUpdate />; break
    case 'service': page = <P.Service />; break
    case 'notifications': page = <P.Notifications />; break
    case 'account': page = account; break
    case 'machines': page = <P.VmList key="machines" />; break
    default: page = <P.Dashboard />
  }

  const login = expired && <SessionExpired user={me?.kind === 'user' ? me.name : null}
    onResumed={() => { onResumed(); api.me().then(setMe).catch(() => {}) }} />
  if (kiosk) return (
    <MeContext.Provider value={me}>
      <main className="kiosk" id="main" inert={expired}><Suspense fallback={<PageSkeleton />}><P.Kiosk /></Suspense></main>
      {login}
    </MeContext.Provider>
  )
  return (
    <MeContext.Provider value={me}>
    <div className="shell" inert={expired}>
      <a className="skip-link" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById('main')?.focus() }}>Skip to content</a>
      <SideNav nav={nav} route={at} onSearch={() => setPalette(true)} status={(
        <>
          <a className="side-line" href="#/settings/proxmox" title={connTitle}><Led tone={connTone} /><span>{connText}</span></a>
          {runs.length > 0 && (
            <a className="side-line" href={`#/jobs/${(going[0] ?? runs[0]).id}`} title="Open the run that is going">
              <Led tone={going.length ? 'busy' : 'off'} /><span>{going.length > 0 && `${going.length} ${going.length === 1 ? 'run' : 'runs'} going`}{waiting > 0 && `${going.length ? ', ' : ''}${waiting} waiting`}</span>
            </a>
          )}
          {me?.admin && release && at[0] !== 'proxer-update' && (
            <a className="side-line" href="#/proxer-update" title={`Proxer ${release} is available: what changes, and the update`}>
              <Led tone="warn" /><span>Update<span className="side-more"> {release}</span></span>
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
        <div ref={pageBox} inert={leaving}>
          <Suspense fallback={<PageSkeleton />}>{page}</Suspense>
        </div>
      </main>
      <div id="overlays" />
      {me && <Setup />}
      {palette && <CommandPalette pages={pages} ai={chat} onClose={() => setPalette(false)} />}
      <ConfirmHost />
      <SavedHost />
      {help && (
        <Modal className="narrow" title="Proxer" onClose={() => setHelp(false)}>
          <div className="about-line">
            <span>Version <strong>{info?.version ?? '…'}</strong></span>
            <span className="row gap center"><Led tone={connTone} />{connText}</span>
          </div>
          <h3 className="keys-title">Keyboard shortcuts</h3>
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
    {login}
    </MeContext.Provider>
  )
}
