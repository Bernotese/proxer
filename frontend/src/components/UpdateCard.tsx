import { useEffect, useState } from 'react'
import { api } from '../api'
import type { UpdateStatus } from '../types'
import { Card, ErrorBox } from './ui'
import { headline, updateRows } from './updateCheck'

const TONE = { ok: 'ok', warn: 'warn-item', bad: 'bad', none: '' } as const
const MARK = { ok: 'ok', warn: 'attention', bad: 'problem', none: 'no status' } as const

/**
 * Before an update of Proxer itself: what is installed, what an update would install, what changes, free
 * space and the rollback point. It only reads (GET /api/update); the update is run by root with the
 * commands it lists.
 */
export function UpdateCard() {
  const [st, setSt] = useState<UpdateStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const load = async (lookup: boolean) => {
    setBusy(true); setError(null)
    try { setSt(await api.updateStatus(lookup)) } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  useEffect(() => { api.updateStatus().then(setSt).catch((e) => setError(e.message)) }, [])
  const head = st ? headline(st) : null
  return (
    <Card id="s-update" title="Proxer update" actions={st?.remote.possible
      ? <button onClick={() => load(true)} disabled={busy} title="Asks the repository for its releases. Nothing is installed.">{busy ? 'Checking…' : 'Check for updates'}</button>
      : undefined}>
      <ErrorBox error={error} />
      {st && head && (
        <>
          <p className={`small ${head.tone === 'ok' ? 'ok-text' : head.tone === 'warn' ? 'warn-text' : 'muted'}`}>
            {head.text}{st.remote.at && <span className="muted"> · checked {new Date(st.remote.at).toLocaleString()}</span>}
          </p>
          <ul className="checks">
            {updateRows(st).map((r) => (
              <li key={r.id} className={TONE[r.tone]}>
                <span className="mark" aria-label={MARK[r.tone]}>{MARK[r.tone]}</span>
                <div>
                  <div>{r.label}{r.value && <span className="muted">: {r.value}</span>}</div>
                  {r.hint && <div className="muted small">{r.hint}</div>}
                </div>
              </li>
            ))}
          </ul>
          <h4>Changes</h4>
          {!st.changes.available
            ? <p className="muted small">Not available. {st.changes.reason}</p>
            : st.changes.releases.length === 0
              ? <p className="muted small">No release between the installed version and the one an update installs.</p>
              : (
                <>
                  {st.changes.releases.map((r) => (
                    <div key={r.version} className="small">
                      <strong>{r.url ? <a href={r.url} target="_blank" rel="noreferrer">Proxer {r.version}</a> : `Proxer ${r.version}`}</strong>
                      {r.published && <span className="muted"> · {new Date(r.published).toLocaleDateString()}</span>}
                      {r.notes.length > 0
                        ? <ul>{r.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
                        : <p className="muted">{r.notes_available ? 'This release lists no changes.' : 'Release notes not available.'}</p>}
                    </div>
                  ))}
                  {st.changes.reason && <p className="muted small">{st.changes.reason}</p>}
                  {st.changes.compare_url && <p className="small"><a href={st.changes.compare_url} target="_blank" rel="noreferrer">Every change in the repository</a></p>}
                </>
              )}
          <h4>How to update</h4>
          <p className="muted small">This page only checks. An update is run by root in a terminal; Proxer is offline for about a minute.</p>
          <ul className="checks">
            {st.procedure.steps.map((p) => (
              <li key={p.command}>
                <div>
                  <div><code>{p.command}</code></div>
                  <div className="muted small">{p.where}: {p.what}.</div>
                </div>
              </li>
            ))}
          </ul>
          <p className="small"><a href={st.procedure.docs} target="_blank" rel="noreferrer">Updating Proxer in the user guide</a></p>
        </>
      )}
    </Card>
  )
}
