import { useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import DocsLink from '../components/DocsLink'
import { connectionLook, IconTile } from '../components/looks'
import { ErrorBox, ReadOnlyNote } from '../components/ui'
import { useRole } from '../me'
import type { IntegrationType } from '../types'

/** What a kind of service is for, in the order of the page. The first capability a type has names its group. */
const GROUPS: [capability: string, title: string, what: string][] = [
  ['dns', 'DNS server', 'Names for your machines and apps. Other records are left alone.'],
  ['proxy', 'Reverse proxy', 'Addresses for your apps, with their certificates.'],
  ['nas', 'NAS', 'Pools, disks and alerts, and folders for your machines.'],
  ['backup', 'Backup server', 'The backups of your machines, their retention and their checks.'],
  ['apps', 'App platform', 'The apps it deploys, on your dashboard with their state and version. Proxer only reads.'],
  ['energy', 'Energy', 'What your servers use and cost, measured by smart plugs. Proxer only reads.'],
  ['watch', 'Anything else', 'Proxer asks whether it answers and says when it stops. No credentials.'],
]

/** The first step of connecting something that runs already: what is it? */
export function PickService() {
  const { canWrite, role } = useRole()
  const [types, setTypes] = useState(() => seen<IntegrationType[]>('/api/integrations/types'))
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.integrationTypes().then(setTypes).catch((e) => setError((e as Error).message)) }, [])
  const groups = GROUPS.map(([c, title, what]) => ({ c, title, what, types: (types ?? []).filter((t) => GROUPS.find(([x]) => t.capabilities.includes(x as never))?.[0] === c) }))
  return (
    <>
      <header className="page-head">
        <div>
          <p className="muted small"><a href="#/integrations">External services</a> /</p>
          <h1>Connect a service</h1>
          <p className="muted">What runs already, here or in the cloud? Connecting changes nothing on it. <DocsLink to="services" /></p>
        </div>
      </header>
      <ErrorBox error={error} />
      {!types && !error && <p className="muted" role="status">Loading…</p>}
      {!canWrite && <ReadOnlyNote role={role} />}
      {groups.filter((g) => g.types.length > 0).map((g) => (
        <section key={g.c} className="mod-group">
          <h2 className="service-group">{g.title}</h2>
          <p className="muted small">{g.what}</p>
          <ul className="mod-grid app-picks">
            {g.types.map((t) => (
              <li key={t.type}>
                {canWrite
                  ? <a className="mod-card compact service-pick" href={`#/integrations/new/${t.type}`}><IconTile look={connectionLook(t.capabilities)} /><strong>{t.label}</strong></a>
                  : <span className="mod-card compact service-pick"><IconTile look={connectionLook(t.capabilities)} /><strong>{t.label}</strong></span>}
              </li>
            ))}
          </ul>
        </section>
      ))}
    </>
  )
}
