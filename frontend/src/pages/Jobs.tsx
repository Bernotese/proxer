import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { Badge, Card, ErrorBox } from '../components/ui'
import RunButtons from '../components/RunButtons'
import PlanTable from '../components/PlanTable'
import { go } from '../router'
import type { Change, Job, JobEvent } from '../types'

const tone = (s: string) => (s === 'succeeded' ? 'ok' : s === 'failed' ? 'bad' : 'busy')
const time = (t: number) => new Date(t * 1000).toLocaleString()

export default function Jobs({ selected }: { selected?: string }) {
  const [jobs, setJobs] = useState<Job[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const load = () => api.jobs().then(setJobs).catch((e) => setError(e.message))
    load()
    const t = window.setInterval(load, 2000)
    return () => window.clearInterval(t)
  }, [])

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Jobs</h1>
          <p className="muted">Engine runs: plans, applies, module runs, drift checks and image builds. One at a time.</p>
        </div>
        <RunButtons />
      </header>
      <ErrorBox error={error} />
      <div className="split code-split">
        <Card>
          {jobs.length === 0 && <p className="muted">No jobs yet.</p>}
          {jobs.map((j) => (
            <button key={j.id} className={j.id === selected ? 'job-row active' : 'job-row'} onClick={() => go(`/jobs/${j.id}`)}>
              <strong>{j.action}</strong>{j.target && <span className="muted"> {j.target}</span>} <Badge tone={tone(j.status)}>{j.status}</Badge>
              <div className="muted small">{time(j.created)}{j.source !== 'ui' && ` · ${j.source}`}</div>
            </button>
          ))}
        </Card>
        {selected ? <JobView key={selected} id={selected} /> : <Card><p className="muted">Pick a job to see what it did.</p></Card>}
      </div>
    </>
  )
}

function JobView({ id }: { id: string }) {
  const [lines, setLines] = useState<string[]>([])
  const [events, setEvents] = useState<JobEvent[]>([])
  const [status, setStatus] = useState<string>('running')
  const [title, setTitle] = useState(`Job ${id}`)
  const ref = useRef<HTMLPreElement>(null)

  useEffect(() => {
    api.job(id).then((j) => setTitle(`${j.action}${j.target ? ` ${j.target}` : ''}`)).catch(() => {})
    const es = new EventSource(`/api/jobs/${id}/stream`)
    es.onmessage = (e) => setLines((l) => [...l, e.data])
    es.addEventListener('ev', (e) => { try { const ev = JSON.parse((e as MessageEvent).data); setEvents((x) => [...x, ev]) } catch { /* ignore */ } })
    es.addEventListener('done', (e) => { setStatus((e as MessageEvent).data); es.close() })
    es.onerror = () => {
      es.close()
      api.job(id).then((j) => { setLines(j.log); setEvents(j.events); setStatus(j.status) }).catch(() => setStatus('unknown'))
    }
    return () => es.close()
  }, [id])

  useEffect(() => { ref.current?.scrollTo(0, ref.current.scrollHeight) }, [lines])

  const plan = [...events].reverse().find((e) => e.type === 'plan') as (JobEvent & { changes: Change[] }) | undefined
  const tasks = events.filter((e) => e.type === 'task' && e.status !== 'ok')
  const okCount = events.filter((e) => e.type === 'task' && e.status === 'ok').length
  const applied = events.filter((e) => e.type === 'change' || e.type === 'vm' || e.type === 'image' || e.type === 'host')
  const drift = [...events].reverse().find((e) => e.type === 'drift') as (JobEvent & { items: { vm: string; note?: string; spec_field?: string; step?: string; level: string }[] }) | undefined

  return (
    <div className="stack">
      <Card title={title} actions={<Badge tone={tone(status)}>{status}</Badge>}>
        {plan && <><h4 className="muted">Plan</h4><PlanTable changes={plan.changes} /></>}
        {applied.length > 0 && (
          <>
            <h4 className="muted">Results</h4>
            {applied.map((e, i) => (
              <div key={i} className="task-row">
                <span className={`status-${e.status}`}>{String(e.status ?? '')}</span>
                <span>
                  {e.type === 'image' ? <>image <code>{String(e.image)}</code> · {String(e.step)}{e.vmid ? ` · VM ${e.vmid}` : ''}</>
                    : <><code>{String(e.vm)}</code> · {e.type === 'change' ? String(e.kind ?? '') : String(e.type)} {e.spec_field ? String(e.spec_field) : ''} {e.note ? <span className="muted">{String(e.note)}</span> : null} {e.error ? <span className="bad-text">{String(e.error)}</span> : null}</>}
                </span>
              </div>
            ))}
          </>
        )}
        {(tasks.length > 0 || okCount > 0) && (
          <>
            <h4 className="muted">Module steps <span className="small">({okCount} already as wanted)</span></h4>
            {tasks.map((e, i) => (
              <div key={i} className="task-row">
                <span className={`status-${e.status}`}>{String(e.status)}</span>
                <span><code>{String(e.vm)}</code> · {String(e.module)} · {String(e.step)}
                  {e.detail ? <pre>{String(e.detail)}</pre> : null}
                </span>
              </div>
            ))}
          </>
        )}
        {drift && (
          <>
            <h4 className="muted">Drift ({drift.items.length})</h4>
            {drift.items.length === 0 ? <p className="muted">Everything matches the spec.</p> : drift.items.map((it, i) => (
              <div key={i} className="task-row"><span className="status-drift">{it.level}</span>
                <span><code>{it.vm}</code> · {it.spec_field ?? it.step ?? ''} <span className="muted">{it.note}</span></span></div>
            ))}
          </>
        )}
        {!plan && !applied.length && !tasks.length && !okCount && !drift && <p className="muted small">No structured results (yet). See the log below.</p>}
      </Card>
      <Card title="Log">
        <pre ref={ref} className="code log">{lines.join('\n')}</pre>
      </Card>
    </div>
  )
}
