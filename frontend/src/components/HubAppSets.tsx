import { useEffect, useState } from 'react'
import { api } from '../api'
import { plural } from '../hub'
import { useRole } from '../me'
import { ModIcon } from './looks'
import type { HubAppSet, HubAppSetPreview } from '../types'
import { HubStateBadge, HubUpdateBadge } from './HubBits'
import { ConnectInstead, useConnectable } from './ConnectInstead'
import { Icon } from './icons'
import { Badge, CodeBlock, ErrorBox, Modal, ReadOnlyNote } from './ui'

const DATABASE: Record<string, string> = {
  bundled: 'in a container of its own', existing: 'on a server you have already', new: 'on a new server other apps can use too',
}

/** The app sets of the hub: finished applications, each with a look inside before it goes into the workspace. */
export function HubAppSets({ sets, query, onDone }: { sets: HubAppSet[]; query: string; onDone: (message: string) => void }) {
  const [open, setOpen] = useState<HubAppSet | null>(null)
  const connectable = useConnectable()
  const q = query.trim().toLowerCase()
  const shown = sets.filter((s) => !q || `${s.name} ${s.id} ${s.description} ${s.category}`.toLowerCase().includes(q))
  if (!shown.length) return null
  return (
    <section className="mod-group">
      <h3 className="mod-group-head"><Icon name="grid" size={14} /> App sets <span className="muted">{shown.length}</span></h3>
      <div className="mod-grid compact">
        {shown.map((s) => {
          const newest = s.installed[0]
          return (
            <div key={s.id} className="mod-card compact hub-app-set">
              <div className="mod-card-head">
                <ModIcon m={s} size={16} />
                <div className="grow">
                  <div className="row gap center"><strong className="ellipsis">{s.name}</strong><span className="muted small mono ellipsis">{s.id}</span></div>
                  <div className="mod-line" title={s.description}>{s.description}</div>
                </div>
                <span className="muted small mono" title={`Versions in the hub: ${s.versions.join(', ')}`}>{s.latest}</span>
              </div>
              <div className="mod-meta">
                {newest ? <><HubStateBadge state={newest.state} what="app set" /><span title="Versions in the workspace">{s.installed.map((i) => i.version).join(', ')}</span></> : <Badge>not in the workspace</Badge>}
                {s.update && <HubUpdateBadge version={s.update} />}
                {!s.compatible && <Badge tone="warn">needs Proxer {s.min_proxer}</Badge>}
                <span className="grow" />
                <span>{plural(s.images.length, 'container')}</span>
                <ConnectInstead type={connectable('app-set', s.id)} />
                {s.compatible && <button className="small" onClick={() => setOpen(s)}>{s.update ? `Look at ${s.update}` : newest ? 'Show' : 'Preview & install'}</button>}
                {newest && <a className="btn-link small" href={`#/apps/new/${s.id}`}>Set up an app</a>}
              </div>
            </div>
          )
        })}
      </div>
      {open && <AppSetDialog set={open} onClose={() => setOpen(null)} onDone={(m) => { setOpen(null); onDone(m) }} />}
    </section>
  )
}

function AppSetDialog({ set, onClose, onDone }: { set: HubAppSet; onClose: () => void; onDone: (message: string) => void }) {
  const { canWrite, role } = useRole()
  const connectable = useConnectable()
  const [p, setP] = useState<HubAppSetPreview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let stale = false
    api.hubAppSet(set.id).then((r) => { if (!stale) setP(r) }).catch((e) => { if (!stale) setError((e as Error).message) })
    return () => { stale = true }
  }, [set.id])
  const reset = p?.installed?.state === 'modified'
  const run = async () => {
    if (!p) return
    setBusy(true); setError(null)
    try {
      const r = await api.hubInstallAppSet(set.id, p.version, reset)
      onDone(`App set ${set.name} ${r.version} is in the workspace.`)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const db = p?.set.needs.database
  return (
    <Modal title={p ? `${p.set.name} ${p.version}` : set.name} onClose={onClose} className="wide">
      <ErrorBox error={error} />
      {!p && !error && <p className="muted">Fetching the app set from the hub…</p>}
      {p && <>
        <p>{p.set.description}</p>
        {p.set.notes && <p className="muted small" style={{ whiteSpace: 'pre-line' }}>{p.set.notes}</p>}
        <h3>Containers</h3>
        <ul className="hub-set-list">
          {p.services.map((s) => (
            <li key={s.service}>
              <span className="grow"><strong>{s.service}</strong> <span className="muted small mono">{s.image}</span>
                {s.risks.map((r) => <div key={r} className="warn-text small">{r}</div>)}</span>
            </li>
          ))}
        </ul>
        {db && <p className="small">Database: {db.options.map((o) => DATABASE[o] ?? o).join(', or ')}.</p>}
        <h3>What it asks</h3>
        <ul className="small">
          {Object.entries(p.set.ask).map(([key, q]) => <li key={key}>{q.label || key}{q.help && <span className="muted"> {q.help}</span>}</li>)}
        </ul>
        <p className="small">Modules: {p.modules.map((m) => m.id + (m.installed ? '' : m.in_hub ? ' (comes from the hub with the first app)' : ' (not in the hub)')).join(', ')}</p>
        <h3>Files</h3>
        {Object.entries(p.texts).filter(([name]) => name !== 'README.md').map(([name, text]) => (
          <details key={name}><summary className="mono small">{name}</summary><CodeBlock code={text} /></details>
        ))}
      </>}
      <div className="row gap modal-foot center">
        {canWrite ? p && (!p.installed || reset) && <span className="muted small">{reset ? 'This version was changed here. Your changes are lost.' : 'This writes the set into the workspace. No machine is touched.'}</span> : <ReadOnlyNote role={role} />}
        <ConnectInstead type={connectable('app-set', set.id)} />
        <span className="grow" />
        <button onClick={onClose}>Close</button>
        {canWrite && p && (!p.installed || reset) && <button className="primary" disabled={busy} onClick={run}>{busy ? 'Installing…' : reset ? "Put back the hub's version" : `Install ${p.version}`}</button>}
      </div>
    </Modal>
  )
}
