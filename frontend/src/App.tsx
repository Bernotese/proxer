import { useEffect, useState } from 'react'
import { api } from './api'
import { useRoute } from './router'
import type { Info } from './types'
import VmList from './pages/VmList'
import VmEditor from './pages/VmEditor'
import CodeBrowser from './pages/CodeBrowser'
import Jobs from './pages/Jobs'
import History from './pages/History'
import SettingsPage from './pages/Settings'

const NAV = [
  ['', 'Machines'],
  ['code', 'Infrastructure code'],
  ['jobs', 'Runs'],
  ['history', 'History'],
  ['settings', 'Settings'],
] as const

export default function App() {
  const route = useRoute()
  const [info, setInfo] = useState<Info | null>(null)
  useEffect(() => { api.info().then(setInfo).catch(() => setInfo(null)) }, [])
  const section = route[0] === 'vms' ? '' : route[0] ?? ''

  let page
  switch (route[0]) {
    case 'vms': page = <VmEditor key={route[1]} name={route[1] === 'new' ? undefined : route[1]} />; break
    case 'code': page = <CodeBrowser initial={route.slice(1).join('/')} />; break
    case 'jobs': page = <Jobs selected={route[1]} />; break
    case 'history': page = <History />; break
    case 'settings': page = <SettingsPage />; break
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
          <div className="muted small">v{info?.version ?? '…'}</div>
        </div>
      </aside>
      <main className="content">{page}</main>
    </div>
  )
}
