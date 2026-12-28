import { useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { connectionLook, IconTile } from '../components/looks'
import { ErrorBox, ReadOnlyNote } from '../components/ui'
import { useRole } from '../me'
import type { IntegrationType } from '../types'

/** What a kind of service is for, in the order of the page. The first capability a type has names its group. */
const GROUPS: [capability: string, title: string, what: string][] = [
  ['dns', 'DNS server', 'Proxer keeps the names of your machines and apps on it, and leaves every other record alone.'],
  ['proxy', 'Reverse proxy', 'Proxer publishes your apps on it, with their certificates. Existing proxy hosts can be taken over.'],
  ['nas', 'NAS', 'See pools, disks and alerts, and share folders with your machines.'],
  ['backup', 'Backup server', 'The backups of your machines, their retention and their checks.'],
  ['watch', 'Anything else', 'An app on the NAS, an NFS server, a printer: Proxer asks whether it answers and says when it stops. No credentials.'],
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
          <p className="muted">What runs already? It does not matter where: on your NAS, on another computer or in the cloud. Nothing is installed or changed on it by connecting.</p>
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
