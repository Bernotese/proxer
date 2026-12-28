import { useEffect, useState } from 'react'
import { api } from '../api'
import { machineHref } from '../machines'
import type { SecretApproval } from '../types'
import { Badge, Card, ErrorBox } from './ui'

const STATE: Record<SecretApproval['state'], { text: string; tone: 'ok' | 'bad' | 'busy'; why: string }> = {
  approved: { text: 'approved', tone: 'ok', why: '' },
  missing: { text: 'not approved', tone: 'bad', why: 'Added by somebody who may not read this secret, or by a hand edit in the workspace.' },
  changed: { text: 'changed', tone: 'busy', why: 'The module or the step is not the one that was approved. Look at it first.' },
  revoked: { text: 'withdrawn', tone: 'bad', why: 'Somebody took the approval back.' },
}
const key = (a: SecretApproval) => `${a.place} ${a.module} ${a.secret}`

function Place({ place, host }: SecretApproval) {
  if (place === '_baseline') return <a href="#/modules">baseline</a>
  if (place.startsWith('_job.')) return <a href={`#/jobs/def/${place.slice(5)}`}>job {place.slice(5)}</a>
  if (place.startsWith('_app.')) return <a href={`#/apps/${place.slice(5)}`}>app {place.slice(5)}</a>
  return <a href={machineHref(place, host ? 'host' : 'vm')}>{place}</a>
}

/** Which module may use which secret, and where. A run gets a secret only while its use is approved. */
export function SecretApprovals({ onOpen }: { onOpen: (count: number) => void }) {
  const [rows, setRows] = useState<SecretApproval[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [all, setAll] = useState(false)

  const load = () => api.secretApprovals().then((x) => {
    setRows(x)
    onOpen(x.filter((a) => a.state !== 'approved').length)
  })
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { load().catch((e) => setError(e.message)) }, [])

  const change = async (what: 'approve' | 'revoke', a: SecretApproval) => {
    setBusy(true); setError(null)
    let failed: string | null = null
    try { await api.decideSecretUse(what, a) } catch (e) { failed = (e as Error).message }
    try { await load() } catch (e) { failed ??= (e as Error).message }
    setError(failed); setBusy(false)
  }

  const open = (rows ?? []).filter((a) => a.state !== 'approved')
  const shown = all ? rows ?? [] : open
  return (
    <Card title="Approvals" actions={
      <div className="segmented">
        <button className={all ? '' : 'active'} aria-pressed={!all} onClick={() => setAll(false)}>Needs a decision ({open.length})</button>
        <button className={all ? 'active' : ''} aria-pressed={all} onClick={() => setAll(true)}>All ({rows?.length ?? 0})</button>
      </div>
    }>
      <ErrorBox error={error} />
      <p className="muted small">A run gives a module a secret only while that use is approved, for one place and one version of the module. The steps “Own commands” and “Call a URL” of a job are treated like a module. Saving a machine, the baseline or a job approves what you add, as far as you may read the secret yourself. Runs with an open row fail at that module.</p>
      {rows === null ? !error && <p className="muted">Loading…</p> : shown.length === 0 ? <p className="muted">{all ? 'No module uses a secret yet.' : 'Every use of a secret is approved.'}</p> : (
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th>Secret</th><th>Module</th><th>Used for</th><th>State</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>
              {shown.map((a) => (
                <tr key={key(a)}>
                  <td>{a.secret === '*' ? <span title="The module computes the name">any secret jobs may use</span> : <a className="mono" href={`#/secrets/${a.secret}`}>{a.secret}</a>}</td>
                  <td>{a.module.startsWith('step:') ? <span title="A step of the job uses it itself, without a module">step {a.module.slice(5)}</span> : <a href={`#/modules/${a.module}`}>{a.module}</a>}</td>
                  <td><Place {...a} /></td>
                  <td><Badge tone={STATE[a.state].tone} title={a.by ? `By ${a.by}` : undefined}>{STATE[a.state].text}</Badge>
                    {STATE[a.state].why && <div className="muted small">{STATE[a.state].why}</div>}</td>
                  <td>{a.can_approve && (a.state === 'approved'
                    ? <button disabled={busy} onClick={() => change('revoke', a)}>Withdraw</button>
                    : <button className="primary" disabled={busy} onClick={() => change('approve', a)}>Approve</button>)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}
