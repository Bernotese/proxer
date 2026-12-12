import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { Badge, Card, ErrorBox } from '../components/ui'
import RunButtons from '../components/RunButtons'
import { go } from '../router'
import type { Job } from '../types'

const tone = (s: Job['status']) => (s === 'succeeded' ? 'ok' : s === 'failed' ? 'bad' : 'busy')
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
          <h1>Runs</h1>
          <p className="muted">Terraform and Ansible runs inside this container. One run at a time.</p>
        </div>
        <RunButtons withDestroy />
      </header>
      <ErrorBox error={error} />
      <div className="split code-split">
        <Card>
          {jobs.length === 0 && <p className="muted">No runs yet.</p>}
          {jobs.map((j) => (
            <button key={j.id} className={j.id === selected ? 'job-row active' : 'job-row'} onClick={() => go(`/jobs/${j.id}`)}>
              <strong>{j.action}</strong> <Badge tone={tone(j.status)}>{j.status}</Badge>
              <div className="muted small">{time(j.created)}</div>
            </button>
          ))}
        </Card>
        {selected ? <JobLog key={selected} id={selected} /> : <Card><p className="muted">Pick a run to see its log.</p></Card>}
      </div>
    </>
  )
}

function JobLog({ id }: { id: string }) {
  const [lines, setLines] = useState<string[]>([])
  const [status, setStatus] = useState<string>('running')
  const ref = useRef<HTMLPreElement>(null)

  useEffect(() => {
    const es = new EventSource(`/api/jobs/${id}/stream`)
    es.onmessage = (e) => setLines((l) => [...l, e.data])
    es.addEventListener('done', (e) => { setStatus((e as MessageEvent).data); es.close() })
    es.onerror = () => { es.close(); api.job(id).then((j) => { setLines(j.log); setStatus(j.status) }).catch(() => setStatus('unknown')) }
    return () => es.close()
  }, [id])

  useEffect(() => { ref.current?.scrollTo(0, ref.current.scrollHeight) }, [lines])

  return (
    <Card title={`Run ${id}`} actions={<Badge tone={tone(status as Job['status'])}>{status}</Badge>}>
      <pre ref={ref} className="code log">{lines.join('\n')}</pre>
    </Card>
  )
}
