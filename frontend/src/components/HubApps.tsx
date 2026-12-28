import { useEffect, useState } from 'react'
import { api } from '../api'
import type { AppSetDetail, AppSetOut, HubAppSet, HubAppSetPreview } from '../types'
import { ConnectInstead, useConnectable } from './ConnectInstead'
import { ask } from './Confirm'
import { useRole } from '../me'
import { Badge, CodeBlock, ErrorBox, Modal, ReadOnlyNote } from './ui'

const DATABASE: Record<string, string> = {
  bundled: 'in a container of its own', existing: 'on a server you have already', new: 'on a new server other apps can use too',
}

/**
 * A look inside an application before it is used: what it asks, what it starts and its files, from the hub when it is
 * there (`hub`), else from the workspace. `versions`: those in the workspace, the unused ones can go.
 */
export function AppLook({ id, hub, versions, onClose, onDone }: {
  id: string; hub?: HubAppSet; versions: AppSetOut[]; onClose: () => void
  /** `ready`: a version that just came from the hub, so an app can be made from it. */
  onDone: (message: string, ready?: string) => void
}) {
  const { canWrite, writes, role } = useRole()
  const connectable = useConnectable()
  const [p, setP] = useState<HubAppSetPreview | null>(null)
  const [own, setOwn] = useState<AppSetDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const fromHub = !!hub
  useEffect(() => {
    let stale = false
    const asked = fromHub ? api.hubAppSet(id).then((r) => { if (!stale) setP(r) }) : api.appSet(id).then((r) => { if (!stale) setOwn(r) })
    asked.catch((e) => { if (!stale) setError((e as Error).message) })
    return () => { stale = true }
  }, [id, fromHub])
  const name = p?.set.name ?? own?.name ?? hub?.name ?? id
  const set = p?.set ?? own?.set
  const reset = p?.installed?.state === 'modified'
  const fetches = !!p && !!hub?.compatible && (!p.installed || reset)
  const work = async (what: () => Promise<void>) => {
    setBusy(true); setError(null)
    try { await what() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const get = () => work(async () => {
    const r = await api.hubInstallAppSet(id, p!.version, reset)
    onDone(`${name} ${r.version} is in the workspace.`, r.version)
  })
  const remove = (version: string) => work(async () => {
    if (!await ask(`Remove ${name} ${version} from the workspace? No app uses this version. Its files stay in the git history.`, { action: 'Remove', danger: true })) return
    await api.deleteAppSet(id, version)
    onDone(`${name} ${version} is no longer in the workspace.`)
  })
  const texts = Object.entries(p?.texts ?? {}).filter(([file]) => file !== 'README.md')
  return (
    <Modal title={p || own ? `${name} ${p?.version ?? own!.version}` : name} onClose={onClose} className="wide">
      <ErrorBox error={error} />
      {!set && !error && <p className="muted">Loading the app…</p>}
      {set && <>
        <p>{p?.set.description ?? own?.description}</p>
        {set.notes && <p className="muted small" style={{ whiteSpace: 'pre-line' }}>{set.notes}</p>}
        {!!p?.services.length && <>
          <h3>Containers</h3>
          <ul className="hub-set-list">
            {p.services.map((s) => (
              <li key={s.service}>
                <span className="grow"><strong>{s.service}</strong> <span className="muted small mono">{s.image}</span>
                  {s.risks.map((r) => <div key={r} className="warn-text small">{r}</div>)}</span>
              </li>
            ))}
          </ul>
        </>}
        {set.needs.database && <p className="small">Database: {set.needs.database.options.map((o) => DATABASE[o] ?? o).join(', or ')}.</p>}
        {Object.keys(set.ask).length > 0 && <>
          <h3>What it asks</h3>
          <ul className="small">
            {Object.entries(set.ask).map(([key, q]) => <li key={key}>{q.label || key}{q.help && <span className="muted"> {q.help}</span>}</li>)}
          </ul>
        </>}
        {p && <p className="small">Modules: {p.modules.map((m) => m.id + (m.optional ? ' (only when an answer asks for it)' : '') + (m.installed ? '' : m.in_hub ? ' (comes from the hub with the first app)' : ' (not in the hub)')).join(', ')}</p>}
        {texts.length > 0 && <>
          <h3>Files</h3>
          {texts.map(([file, text]) => <details key={file}><summary className="mono small">{file}</summary><CodeBlock code={text} /></details>)}
        </>}
      </>}
      {versions.length > 0 && <>
        <h3>In the workspace</h3>
        <ul className="hub-set-list app-versions">
          {versions.map((v) => (
            <li key={v.version}>
              <span className="grow"><a className="mono" href={`#/code/sets/${encodeURIComponent(id)}/${v.version}/set.yaml`}>{v.version}</a>{' '}
                <span className="muted small">{v.used_by.length ? `used by ${v.used_by.join(', ')}` : 'no app uses it'}</span>
                {v.errors.length > 0 && <div className="bad-text small">{v.errors[0]}</div>}</span>
              {writes && !v.used_by.length && <button className="small" disabled={busy} onClick={() => void remove(v.version)}>Remove<span className="sr-only"> version {v.version}</span></button>}
            </li>
          ))}
        </ul>
      </>}
      <div className="row gap modal-foot center">
        {!canWrite ? <ReadOnlyNote role={role} /> : fetches ? <span className="muted small">{reset ? 'This version was changed here. Your changes are lost.' : 'This writes its files into the workspace. No machine is touched.'}</span>
          : hub && !hub.compatible && <Badge tone="warn">needs Proxer {hub.min_proxer}</Badge>}
        <ConnectInstead type={connectable('app-set', id)} />
        <span className="grow" />
        <button onClick={onClose}>Close</button>
        {canWrite && fetches && <button className="primary" disabled={busy} onClick={() => void get()}>{busy ? 'Getting…' : reset ? "Put back the hub's version" : `Get ${p!.version}`}</button>}
      </div>
    </Modal>
  )
}
