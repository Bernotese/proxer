import { useEffect, useState } from 'react'
import { api, UNAUTHORIZED } from './api'
import { useRoute } from './router'
import type { AuthStatus, Info } from './types'
import Login from './pages/Login'
import VmList from './pages/VmList'
import VmEditor from './pages/VmEditor'
import CodeBrowser from './pages/CodeBrowser'
import Jobs from './pages/Jobs'
import History from './pages/History'
import SettingsPage from './pages/Settings'
import Images from './pages/Images'
import Modules from './pages/Modules'
import ModuleEditor from './pages/ModuleEditor'
import Schedules from './pages/Schedules'
import Updates from './pages/Updates'
import Secrets from './pages/Secrets'

const NAV = [
  ['', 'Machines'],
  ['updates', 'Updates'],
  ['images', 'Images'],
  ['modules', 'Modules'],
  ['secrets', 'Secrets'],
  ['schedules', 'Schedules'],
  ['jobs', 'Jobs'],
  ['code', 'Code'],
  ['history', 'History'],
  ['settings', 'Settings'],
] as const

export default function App() {
  const [auth, setAuth] = useState<AuthStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const check = () => api.authStatus().then((a) => { setAuth(a); setError(null) }).catch((e) => setError(e.message))

  useEffect(() => {
    check()
    const onUnauthorized = () => setAuth((a) => (a ? { ...a, logged_in: false } : a))
    window.addEventListener(UNAUTHORIZED, onUnauthorized)
    return () => window.removeEventListener(UNAUTHORIZED, onUnauthorized)
  }, [])

  if (!auth) return <div className="login-wrap">{error ? <div className="error">Cannot reach Proxer: {error}</div> : null}</div>
  if (!auth.logged_in) return <Login configured={auth.configured} onLogin={check} />
  return <Shell authEnabled={auth.auth_enabled} onLogout={async () => { await api.logout().catch(() => {}); check() }} />
}

function Shell({ authEnabled, onLogout }: { authEnabled: boolean; onLogout: () => void }) {
  const route = useRoute()
  const [info, setInfo] = useState<Info | null>(null)
  useEffect(() => { api.info().then(setInfo).catch(() => setInfo(null)) }, [])
  const section = route[0] === 'vms' ? '' : route[0] ?? ''

  let page
  switch (route[0]) {
    case 'vms': page = <VmEditor key={route[1]} name={route[1] === 'new' ? undefined : route[1]} />; break
    case 'code': page = <CodeBrowser initial={route.slice(1).join('/')} />; break
    case 'jobs': page = <Jobs selected={route[1]} />; break
    case 'images': page = <Images />; break
    case 'modules':
      if (route[1] === 'new') page = <ModuleEditor key={`new-${route[2] ?? ''}`} from={route[2]} />
      else if (route[2] === 'edit') page = <ModuleEditor key={`edit-${route[1]}`} id={route[1]} />
      else page = <Modules key={route[1] ?? ''} selected={route[1]} />
      break
    case 'schedules': page = <Schedules />; break
    case 'updates': page = <Updates />; break
    case 'secrets': page = <Secrets selected={route.slice(1).join('/') || undefined} />; break
    case 'history': page = <History />; break
    case 'settings': page = <SettingsPage authEnabled={authEnabled} />; break
    default: page = <VmList />
  }

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand"><span className="logo">P</span> Proxer</div>
        <nav>
          {NAV.map(([path, label]) => (
            <a key={path} href={`#/${path}`} className={section === path ? 'active' : ''}>{label}</a>
          ))}
        </nav>
        <div className="sidebar-foot">
          {info && !info.secrets_present && (
            <div className="warn small">No Proxmox token yet. Add it to <code>{info.secrets_file}</code>.</div>
          )}
          <div className="row between center">
            <span className="muted small">v{info?.version ?? '…'}</span>
            {authEnabled && <button className="link small" onClick={onLogout}>Log out</button>}
          </div>
        </div>
      </aside>
      <main className="content">{page}</main>
    </div>
  )
}
