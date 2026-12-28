import { useCallback, useEffect, useRef, useState } from 'react'
import { ask } from '../components/Confirm'
import DocsLink from '../components/DocsLink'
import { seen } from '../answers'
import { api } from '../api'
import { Icon } from '../components/icons'
import { Badge, Card, Empty, ErrorBox, PageSkeleton, type Tone } from '../components/ui'
import { RolloutViews } from '../components/Views'
import type { Deletion } from '../types'

const POLL_MS = 10000
const STATE: Record<Deletion['status'], { text: string; tone: Tone }> = {
  waiting: { text: 'waits', tone: 'warn' },
  running: { text: 'is carried out', tone: 'busy' },
  done: { text: 'approved', tone: 'ok' },
  failed: { text: 'approved, but failed', tone: 'bad' },
  rejected: { text: 'rejected', tone: 'off' },
  expired: { text: 'expired', tone: 'off' },
  changed: { text: 'dropped', tone: 'warn' },
}
const when = (t: number) => new Date(t * 1000).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
const who = (actor: string | null) => (actor ?? '').replace(/^user:/, '')

/** What tokens want to delete: a person approves or rejects it, and what was decided stays to be read. */
export default function Deletions() {
  const [rows, setRows] = useState<Deletion[] | null>(() => seen<Deletion[]>('/api/deletions'))
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const asked = useRef(0) // an answer that was overtaken by a decision or a newer one is not shown
  const load = useCallback(() => {
    const mine = ++asked.current
    return api.deletions().then((r) => { if (mine === asked.current) setRows(r); return null }, (e: Error) => e.message)
  }, [])
  useEffect(() => {
    load().then(setError)
    const t = window.setInterval(() => { if (!document.hidden) load() }, POLL_MS)
    return () => window.clearInterval(t)
  }, [load])

  const decide = async (what: 'approve' | 'reject', d: Deletion) => {
    // the same second look a person gets for their own deletion: what goes, line by line
    if (what === 'approve' && !await ask(`${d.title}?\n\nAsked for by the token ${d.token}. It is deleted now and cannot be taken back:\n${d.lines.map((x) => (x.startsWith("  ") ? `   ${x.trim()}` : `- ${x}`)).join('\n')}`, { action: 'Approve and delete', danger: true })) return
    setBusy(d.id); setError(null); asked.current++
    let failed: string | null = null
    try {
      const r = await api.decideDeletion(what, d.id)
      if (r.error) failed = `${d.title}: ${r.error}. ${r.status === 'changed' ? 'Nothing was deleted; the request is dropped.' : ''}`
    } catch (e) { failed = (e as Error).message }
    const unread = await load()
    setError(failed ?? unread); setBusy(null)
  }

  if (rows === null && !error) return <PageSkeleton title="Deletions" />
  const waiting = (rows ?? []).filter((d) => d.status === 'waiting' || d.status === 'running')
  const decided = (rows ?? []).filter((d) => !waiting.includes(d))
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Deletions</h1>
          <p>What an API token wants to delete. Approving does it, once. <DocsLink to="deletions" /></p>
        </div>
        <RolloutViews at="deletions" />
      </header>
      <ErrorBox error={error} />
      <div className="stack">
        {rows && waiting.length === 0 && <Card><Empty title="Nothing waits for you">Which tokens have to ask is set under <a href="#/users/tokens">Users</a>.</Empty></Card>}
        {waiting.map((d) => (
          <Card key={d.id} title={d.title} className="deletion">
            <p className="muted small">Asked for by the token <strong>{d.token}</strong>, {when(d.created)}. Ends without an answer {when(d.expires)}.</p>
            <ul className="deletion-lines">{d.lines.map((x, i) => <li key={i} className={x.startsWith('  ') ? 'in' : undefined}>{x.trim()}</li>)}</ul>
            {d.notes.length > 0 && <ul className="deletion-lines muted">{d.notes.map((x) => <li key={x}>{x}</li>)}</ul>}
            <div className="row gap center wrap deletion-foot">
              <code className="small muted">{d.request}</code>
              {d.status === 'running' ? <Badge tone="busy">{STATE.running.text}</Badge> : d.can_decide ? (
                <span className="row gap">
                  <button disabled={busy !== null} onClick={() => decide('reject', d)}>Reject</button>
                  <button className="danger" disabled={busy !== null} onClick={() => decide('approve', d)}><Icon name="trash" />{busy === d.id ? 'Working…' : 'Approve and delete'}</button>
                </span>
              ) : <span className="muted small">Your role cannot decide this.</span>}
            </div>
          </Card>
        ))}
        {decided.length > 0 && (
          <Card title="Decided">
            <table className="table fold">
              <thead><tr><th>What</th><th>Token</th><th>Result</th><th>When</th></tr></thead>
              <tbody>
                {decided.map((d) => (
                  <tr key={d.id}>
                    <td><strong title={d.lines.join('\n')}>{d.title}</strong>{d.error && <div className="muted small">{d.error}</div>}</td>
                    <td><span className="fold-word muted">asked for by </span>{d.token}</td>
                    <td><Badge tone={STATE[d.status].tone}>{STATE[d.status].text}</Badge>{d.decided_by && <span className="muted small"> by {who(d.decided_by)}</span>}{d.run && <> <a href={`#/jobs/${d.run}`}>Open run</a></>}</td>
                    <td className="small muted">{when(d.decided ?? d.created)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        )}
      </div>
    </>
  )
}
