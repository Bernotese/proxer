import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { useRole } from '../me'
import { ago } from '../pages/jobUtils'
import type { ServiceCheck, ServiceMachine } from '../types'
import { useStateList } from '../stateList'
import { StateRows } from './StateList'
import { Card, ErrorBox, Led, type Tone } from './ui'
import { stampOf } from '../time'

const POLL_MS = 30000
const TONE: Record<ServiceCheck['status'], Tone | 'none'> = { ok: 'ok', failed: 'bad', unknown: 'none' }
/** What needs somebody first. */
const RANK: ServiceCheck['status'][] = ['failed', 'unknown', 'ok']
const WORD: Record<ServiceCheck['status'], string> = { ok: 'answers', failed: 'does not answer', unknown: 'not known' }

/** Whether the services of one machine answer: every service check of its modules with its last result. `only`: the
 *  modules of one app, by their key. */
export default function ServiceChecks({ name, only, title = 'Services' }: { name: string; only?: string[]; title?: string }) {
  const { can } = useRole()
  const [state, setState] = useState<{ row: ServiceMachine | null; interval: number } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [asking, setAsking] = useState(false)
  const load = useCallback(() => api.serviceChecks(true)
    .then((r) => { setState({ row: r.machines.find((m) => m.name === name) ?? null, interval: r.interval_min }); setError(null) })
    .catch((e) => setError((e as Error).message)), [name])
  useEffect(() => {
    load()
    const t = window.setInterval(() => { if (!document.hidden) load() }, POLL_MS)
    return () => window.clearInterval(t)
  }, [load])
  const ask = async () => {
    setAsking(true)
    try {
      let job = await api.startJob('service-check', name)
      while (job.status === 'queued' || job.status === 'running') {
        await new Promise((r) => setTimeout(r, 1000))
        job = await api.job(job.id)
      }
      await load()
    } catch (e) { setError((e as Error).message) }
    setAsking(false)
  }

  const found = state?.row
  const row = found && only ? { ...found, checks: found.checks.filter((c) => !c.source && only.includes(c.module)), waiting: found.waiting.filter((w) => only.includes(w)) } : found
  const list = useStateList([...(row?.checks ?? [])].sort((a, b) => RANK.indexOf(a.status) - RANK.indexOf(b.status)), (c) => c.status, (c) => c.status === 'ok')
  if (!row && !error) return null
  return (
    <Card title={title} actions={<>
      {row?.checked && <span className="muted small">asked {ago(row.checked)}{state!.interval ? `, every ${state!.interval} min` : ''}</span>}
      {row && row.checks.length > 0 && can(name, 'run') && <button disabled={asking} onClick={ask}>{asking ? 'Asking…' : 'Check now'}</button>}
    </>}>
      <ErrorBox error={error} />
      {row?.error && <p className="warn-text small" role="status">The machine could not be asked: {row.error}</p>}
      {row && row.checks.length > 0 && (
        <div className="table-wrap services-wrap">
          <table className="table services">
            <thead><tr><th>Service</th><th>State</th><th>Answer time</th><th>Last 24 hours</th></tr></thead>
            <tbody>
              <StateRows list={list} cols={4} fine="more, they answer" row={(c) => (
                <tr key={`${c.source}/${c.module}/${c.name}`}>
                  <td><strong>{c.name}</strong><div className="muted small">{c.module}{c.source ? ` · ${c.source}` : ''} · <span className="mono" title={c.target}>{c.target.includes('\n') ? 'a script' : c.target}</span></div></td>
                  <td><span className="row gap center"><Led tone={TONE[c.status]} />{WORD[c.status]}</span>
                    {c.status !== 'ok' && c.reason && !row.error && <div className="muted small">{c.reason}</div>}
                    {c.since && <div className="muted small nowrap">since {stampOf(c.since)}</div>}</td>
                  <td>{c.status === 'ok' && c.ms != null ? `${c.ms} ms` : '–'}</td>
                  <td className="svc-day"><History rows={c.history ?? []} /></td>
                </tr>
              )} />
            </tbody>
          </table>
        </div>
      )}
      {row && row.waiting.length > 0 && (
        <p className="muted small">{row.waiting.join(', ')}: {row.waiting.length === 1 ? 'the module has' : 'these modules have'} service checks that start with the next <strong>Roll out software</strong>.</p>
      )}
    </Card>
  )
}

const STEP = 1800, STEPS = 48
/** 24 hours in half-hour steps: red when a check failed in it, hollow when nothing was asked. */
export function History({ rows }: { rows: NonNullable<ServiceCheck['history']> }) {
  const [end] = useState(() => Math.floor(Date.now() / 1000 / STEP) * STEP)
  const cells = Array.from({ length: STEPS }, (_, i) => {
    const from = end - (STEPS - 1 - i) * STEP
    const mine = rows.filter((r) => r[0] >= from && r[0] < from + STEP)
    const sum = (k: 1 | 2 | 3) => mine.reduce((n, r) => n + r[k], 0)
    return { from, ok: sum(1), failed: sum(2), unknown: sum(3) }
  })
  const failed = cells.reduce((n, c) => n + c.failed, 0), all = cells.reduce((n, c) => n + c.failed + c.ok, 0)
  return (
    <span className="svc-history" role="img" aria-label={all ? `${all - failed} of ${all} answers were good` : 'no answers yet'}>
      {cells.map((c) => <i key={c.from} className={c.failed ? 'bad' : c.ok ? 'ok' : c.unknown ? 'unknown' : ''}
        title={`${new Date(c.from * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}: ${c.failed ? `${c.failed} of ${c.failed + c.ok} failed` : c.ok ? 'answered' : c.unknown ? 'could not be asked' : 'not asked'}`} />)}
    </span>
  )
}
