import { useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { Badge, Card, ErrorBox } from '../components/ui'
import { Icon } from '../components/icons'
import { go } from '../router'
import { useRole } from '../me'
import type { ScheduleRow } from '../types'
import { describeCron, when } from './jobUtils'

/** Every cron trigger in one place: job schedules, image rebuilds and the drift check. Edited where they live. */
export default function Schedules() {
  const [rows, setRows] = useState(() => seen<ScheduleRow[]>('/api/schedules') ?? [])
  const [error, setError] = useState<string | null>(null)
  const { canWrite } = useRole()
  useEffect(() => {
    const load = () => api.schedules().then(setRows).catch((e) => setError(e.message))
    load()
    const t = window.setInterval(load, 10000)
    return () => window.clearInterval(t)
  }, [])
  const sorted = [...rows].sort((a, b) => (a.next ?? Infinity) - (b.next ?? Infinity))
  const where = (r: ScheduleRow) =>
    r.job_def ? <a href={`#/jobs/def/${r.job_def}`}>{r.name || r.job_def}</a>
      : r.action === 'image-build' ? <a href="#/images">{r.name || r.target}</a>
        : r.action === 'certificate' ? <a href="#/certificates">{r.name || r.id}</a>
        : <a href={r.action === 'drift' ? '#/settings/engine' : '#/notifications'}>{r.name || r.id}</a>

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Schedules</h1>
          <p className="muted">All cron triggers, next run first. Job schedules are edited in the job, image rebuilds on the Images page, the renewal of certificates under Certificates, the drift check in the Settings, the check for updates under Notifications.</p>
        </div>
        {canWrite && <button className="primary" onClick={() => go('/jobs/new')}><Icon name="plus" />New job</button>}
      </header>
      <ErrorBox error={error} />
      <Card>
        {rows.length === 0 ? <p className="muted">No schedules.</p> : (
          <table className="table fold">
            <thead><tr><th>What</th><th>When</th><th>Next run</th><th>Last run</th></tr></thead>
            <tbody>
              {sorted.map((r) => (
                <tr key={r.id}>
                  <td>
                    {where(r)} {r.builtin && <Badge>auto</Badge>} {!r.enabled && <Badge>off</Badge>}
                    <div className="muted small">{r.job_def ? 'job' : r.action}</div>
                  </td>
                  <td>
                    <code>{r.cron}</code> {describeCron(r.cron) !== r.cron && <span className="small">{describeCron(r.cron)}</span>}
                    {r.error && <div className="bad-text small">{r.error}</div>}
                  </td>
                  <td className="small">{r.enabled && <><span className="fold-word">next </span>{when(r.next)}</>}</td>
                  <td className="small">
                    {r.last ? <>
                      <span className={`status-${r.last.status}`}>{r.last.status}</span> {when(r.last.at)}
                      {r.last.job && <> · <a href={`#/jobs/${r.last.job}`}>run</a></>}
                      {r.last.error && <div className="bad-text small">{r.last.error}</div>}
                    </> : <span className="muted">never ran</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </>
  )
}
