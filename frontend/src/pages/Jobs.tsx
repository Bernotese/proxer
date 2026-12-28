import { useEffect, useMemo, useRef, useState, useReducer } from 'react'
import { plural } from '../hub'
import { api } from '../api'
import DocsLink from '../components/DocsLink'
import { Badge, Card, Empty, ErrorBox, Led, Modal } from '../components/ui'
import { ask } from '../components/Confirm'
import { Icon } from '../components/icons'
import UsageCard from '../components/UsageCard'
import PlanTable from '../components/PlanTable'
import { go } from '../router'
import { useRole } from '../me'
import { loadOpenChanges } from '../openChanges'
import { loadStates } from '../states'
import type { Change, JobDefOut, JobEvent, JobFull, PipelineState } from '../types'
import JobEditor from './JobEditor'
import { failures, lastWord, type Failure } from './runFailures'
import { RunStages } from './Rollout'
import { PipelineGraph, RunStrip, StatusPill } from './JobParts'
import {
  applyEvent, ago, curlFor, describeCron, duration, graphFromDef, graphFromState, neverStarted, runTitle, stagedUpdates, startedBy, stateWord, tone, when,
  type Sel, type StagedState,
} from './jobUtils'

/** #/jobs, #/jobs/new, #/jobs/def/<id>, #/jobs/def/<id>/edit, #/jobs/<run id> */
export default function Jobs({ route }: { route: string[] }) {
  if (route[0] === 'new') return <JobEditor key="new" />
  if (route[0] === 'def' && route[1]) {
    return route[2] === 'edit' ? <JobEditor key={`edit-${route[1]}`} id={route[1]} /> : <JobDetail key={route[1]} id={route[1]} />
  }
  if (route[0]) return <RunView key={route[0]} id={route[0]} />
  return <JobsHome />
}

function usePoll<T>(load: () => Promise<T>, ms: number, deps: unknown[] = []): [T | null, string | null, () => void] {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const ref = useRef(load)
  useEffect(() => { ref.current = load })
  const [tick, setTick] = useState(0)
  const [, beat] = useReducer((n: number) => n + 1, 0)  // durations go on while nothing else changes
  useEffect(() => {
    let stop = false
    const run = () => { if (!document.hidden) ref.current().then((d) => { if (!stop) { setData(d); beat(); setError(null) } }).catch((e) => { if (!stop) setError(e.message) }) }
    run()
    const t = window.setInterval(run, ms)
    return () => { stop = true; window.clearInterval(t) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ms, tick, ...deps])
  return [data, error, () => setTick((x) => x + 1)]
}

// --- list ------------------------------------------------------------------------------------------
function TriggerIcons({ out }: { out: JobDefOut }) {
  const j = out.job
  return (
    <span className="chips small">
      {j.triggers.schedules.length > 0 && <span className="chip" title={j.triggers.schedules.map(describeCron).join('\n')}><Icon name="clock" /> {j.triggers.schedules.length === 1 ? describeCron(j.triggers.schedules[0]) : `${j.triggers.schedules.length} schedules`}</span>}
      {j.triggers.api && <span className="chip" title={out.token ? 'API trigger with token' : 'API trigger on, but no token yet'}><Icon name="link" /> API{out.token ? '' : ' (no token)'}</span>}
      {j.notify.channels.map((c) => <span key={c.channel} className="chip" title={`Channel ${c.channel} on ${c.on.join(', ')}`}><Icon name="bell" /> {c.channel}</span>)}
    </span>
  )
}

function JobsHome() {
  const { canWrite, writes } = useRole()
  const [defs, defsError, reloadDefs] = usePoll(() => api.jobDefs(), 3000)
  const [jobs] = usePoll(() => api.jobs(), 3000)
  const [error, setError] = useState<string | null>(null)
  const busy = (jobs ?? []).some((j) => j.status === 'running' || j.status === 'queued')

  const runNow = async (id: string, hasParams: boolean) => {
    if (hasParams) { go(`/jobs/def/${id}`); return }
    setError(null)
    try { const j = await api.runJobDef(id); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message); reloadDefs() }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Jobs</h1>
          <p className="muted">Steps that run by hand, on a schedule or from a webhook. <DocsLink to="jobs" /></p>
        </div>
        {canWrite && <button className="primary" onClick={() => go('/jobs/new')}><Icon name="plus" />New job</button>}
      </header>
      <ErrorBox error={error ?? defsError} />
      {defs && Object.keys(defs.broken).length > 0 && (
        <div className="warn small stack-gap">Files that do not load: {Object.entries(defs.broken).map(([f, e]) => <div key={f}><code>{f}</code>: {e}</div>)}</div>
      )}
      <div className="stack">
        <Card title="Job definitions" actions={busy ? <Badge tone="busy">a run is in progress</Badge> : undefined}>
          {defs && defs.jobs.length === 0 && (
            <Empty title="No jobs yet" action={canWrite ? <button className="primary" onClick={() => go('/jobs/new')}><Icon name="plus" />New job</button> : undefined}>
              “New job” starts with a template, such as a nightly backup or a weekly upgrade, or with an empty job.
            </Empty>
          )}
          <div className="jobdef-list">
            {(defs?.jobs ?? []).map((o) => {
              const last = o.runs[0]
              return (
                <div key={o.job.id} className={`jobdef-row${o.job.enabled ? '' : ' off'}`}>
                  <a className="jobdef-main" href={`#/jobs/def/${o.job.id}`}>
                    <div className="row gap center">
                      <strong>{o.job.name || o.job.id}</strong>
                      {!o.job.enabled && <Badge>disabled</Badge>}
                      {o.running ? <Badge tone="busy">running</Badge> : o.waiting && <Badge tone="off">waiting</Badge>}
                    </div>
                    <div className="muted small">
                      <code>{o.job.id}</code> · {o.job.stages.length} stage(s), {o.job.stages.reduce((n, s) => n + s.steps.length, 0)} step(s)
                      {o.job.description && <> · {o.job.description}</>}
                    </div>
                  </a>
                  <TriggerIcons out={o} />
                  <div className="jobdef-runs">
                    <RunStrip runs={o.runs} />
                    <div className="muted small">
                      {last ? <>last: <span className={`status-${last.waiting ? 'waiting' : last.status}`}>{stateWord(last)}</span> {ago(last.created)}</> : 'never ran'}
                      {o.next && <> · next {when(o.next)}</>}
                    </div>
                  </div>
                  {/* a limited account is only shown the jobs that stay on its machines */}
                  {writes && <div className="row gap">
                    <button title={busy ? 'Another run is in progress: this one waits for it' : 'Start a run of this job now'} onClick={() => runNow(o.job.id, Object.keys(o.job.params).length > 0)}><Icon name="play" />Run</button>
                    {canWrite && <button onClick={() => go(`/jobs/def/${o.job.id}/edit`)}>Edit</button>}
                  </div>}
                </div>
              )
            })}
          </div>
        </Card>
      </div>
    </>
  )
}

// --- detail ------------------------------------------------------------------------------------------
function RunDialog({ out, onClose }: { out: JobDefOut; onClose: () => void }) {
  const params = Object.entries(out.job.params)
  const [values, setValues] = useState<Record<string, unknown>>(() => Object.fromEntries(params.map(([k, p]) => [k, p.default ?? ''])))
  const [error, setError] = useState<string | null>(null)
  const start = async () => {
    setError(null)
    try { const j = await api.runJobDef(out.job.id, values); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }
  return (
    <Modal title={`Run ${out.job.name || out.job.id}`} onClose={onClose} className="upd-modal">
      <ErrorBox error={error} />
      <div className="stack tight">
        {params.map(([k, p]) => (
          <label key={k} className="field">
            <span className="field-label"><code>{k}</code></span>
            {typeof p.default === 'boolean'
              ? <input type="checkbox" checked={!!values[k]} onChange={(e) => setValues({ ...values, [k]: e.target.checked })} />
              : <input value={String(values[k] ?? '')} onChange={(e) => setValues({ ...values, [k]: e.target.value })} />}
            {p.description && <span className="field-hint">{p.description}</span>}
          </label>
        ))}
      </div>
      <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
        <button onClick={onClose}>Cancel</button>
        <button className="primary" onClick={start}><Icon name="play" />Run</button>
      </div>
    </Modal>
  )
}

function JobDetail({ id }: { id: string }) {
  const { canWrite, writes, canOn } = useRole()
  const [out, error, reload] = usePoll(() => api.jobDef(id), 3000, [id])
  const [err, setErr] = useState<string | null>(null)
  const [running, setRunning] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)

  if (!out) return <ErrorBox error={error} />
  const j = out.job
  const names = j.stages.some((s) => s.steps.some((x) => ['dns-record', 'dns-machines', 'proxy-host'].includes(x.action)))
  const hasParams = Object.keys(j.params).length > 0
  const run = async () => {
    if (hasParams) { setRunning(true); return }
    setErr(null)
    try { const r = await api.runJobDef(id); go(`/jobs/${r.id}`) } catch (e) { setErr((e as Error).message) }
  }
  const remove = async () => {
    try { await api.deleteJobDef(id); go('/jobs') } catch (e) { setErr((e as Error).message) }
  }
  const rerun = async (rid: string) => {
    setErr(null)
    try { const r = await api.rerunJob(rid); go(`/jobs/${r.id}`) } catch (e) { setErr((e as Error).message); reload() }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <div className="muted small"><a href="#/jobs">Jobs</a> /</div>
          <h1>{j.name || j.id} {!j.enabled && <Badge>disabled</Badge>}</h1>
          <p className="muted">{j.description || <code>jobs/{j.id}.yaml</code>}</p>
        </div>
        {writes && <div className="row gap">
          {canWrite && (confirmDelete
            ? <><span className="muted small">Delete this job? Its runs stay.{names && ' The DNS records and proxy hosts it describes go away with the next DNS or proxy apply.'}</span><button onClick={() => setConfirmDelete(false)}>Keep</button><button className="danger" onClick={remove}>Delete</button></>
            : <button onClick={() => setConfirmDelete(true)}>Delete</button>)}
          {canWrite && <button onClick={() => go(`/jobs/def/${id}/edit`)}>Edit</button>}
          <button className="primary" title={out.running ? 'A run of this job is in progress: another one waits for it' : 'Start a run of this job now'} onClick={run}><Icon name="play" />Run</button>
        </div>}
      </header>
      <ErrorBox error={err ?? error} />
      {running && <RunDialog out={out} onClose={() => setRunning(false)} />}
      <div className="stack">
        <Card title="Pipeline">
          <PipelineGraph stages={graphFromDef(j)} />
        </Card>
        <div className="split">
          <Card title="Triggers">
            <div className="stack tight">
              <div>
                <h3 className="muted">Schedules</h3>
                {(out.schedules ?? []).length === 0 ? <p className="muted small">None: runs only by hand{j.triggers.api ? ' or via the API' : ''}.</p> : (out.schedules ?? []).map((s) => (
                  <div key={s.cron} className="small">
                    <Icon name="clock" /> <code>{s.cron}</code> {describeCron(s.cron) !== s.cron && <span>({describeCron(s.cron)})</span>}
                    {s.error ? <span className="bad-text"> {s.error}</span> : <div className="muted">next: {s.next.map((t) => when(t)).join(' · ')}</div>}
                  </div>
                ))}
              </div>
              <div>
                <h3 className="muted">API trigger</h3>
                {!j.triggers.api ? <p className="muted small">Off. Turn it on in the editor.</p> : (
                  <>
                    <p className="small">{out.token ? <>Token created {when(out.token.created)}, last used {when(out.token.last_used)}.</> : <span className="bad-text">No token yet: create one in the editor.</span>}</p>
                    <pre className="code small">{curlFor(j.id)}</pre>
                  </>
                )}
              </div>
              <div>
                <h3 className="muted">Notifications</h3>
                {j.notify.channels.map((c) => <p key={c.channel} className="small"><Icon name="bell" /> Channel <strong>{c.channel}</strong> on {c.on.join(', ')}</p>)}
                {j.notify.channels.length === 0 && <p className="muted small">None of its own; failures go to the <a href="#/notifications">channels</a> that ask for them.</p>}
              </div>
            </div>
          </Card>
          <Card title="Parameters">
            {Object.keys(j.params).length === 0 ? <p className="muted small">None. <DocsLink to="jobParameters" /></p> : (
              <table className="table">
                <thead><tr><th>Name</th><th>Default</th><th>Description</th></tr></thead>
                <tbody>{Object.entries(j.params).map(([k, p]) => <tr key={k}><td><code>{k}</code></td><td>{String(p.default ?? '—')}</td><td className="small muted">{p.description}</td></tr>)}</tbody>
              </table>
            )}
          </Card>
        </div>
        <UsageCard kind="job" id={id} />
        <Card title={`Runs (${out.runs.length})`}>
          {out.runs.length === 0 ? <p className="muted">No runs yet.</p> : (
            <div><table className="table fold">
              <thead><tr><th>Status</th><th>Run</th><th>Stages</th><th>Trigger</th><th>Started</th><th>Duration</th><th><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>
                {out.runs.map((r) => (
                  <tr key={r.id} className="click" onClick={() => go(`/jobs/${r.id}`)}>
                    <td><StatusPill status={stateWord(r)} /></td>
                    <td><a href={`#/jobs/${r.id}`}><code>{r.id}</code></a>{r.rerun_of && <span className="muted small"> rerun</span>}</td>
                    <td><span className="run-strip">{r.stages.map((s, i) => <span key={i} className={`run-dot rt-${tone(s.status)}`} title={`${s.name}: ${s.status}`} />)}</span></td>
                    <td className="small">{startedBy(r, ' · ')}</td>
                    <td className="small">{when(r.started ?? r.created)}</td>
                    <td className="small">{neverStarted(r) ? '—' : duration(r.started ?? r.created, r.finished)}</td>
                    <td className="fold-end">{canOn(r.machines) && r.action !== 'vm-restore' && r.status !== 'running' && r.status !== 'queued' && <button className="small" onClick={(e) => { e.stopPropagation(); rerun(r.id) }}>↻ Rerun</button>}</td>
                  </tr>
                ))}
              </tbody>
            </table></div>
          )}
        </Card>
      </div>
    </>
  )
}

// --- one run ---------------------------------------------------------------------------------------
type Section = { stage: number | null; step: number | null; host: string | null; line: number }

function RunView({ id }: { id: string }) {
  const { canOn } = useRole()
  const [job, setJob] = useState<JobFull | null>(null)
  const [lines, setLines] = useState<string[]>([])
  const [events, setEvents] = useState<JobEvent[]>([])
  const [pipeline, setPipeline] = useState<PipelineState | null>(null)
  // What the API said last; undefined until the first answer, so the page never claims a state it does not know.
  const [status, setStatus] = useState<string>()
  const [ended, setEnded] = useState(false)  // the whole log is here
  const [error, setError] = useState<string | null>(null)
  const [sel, setSel] = useState<Sel>(null)
  const [filter, setFilter] = useState('')
  const [, setNow] = useState(0)

  const [conn, setConn] = useState<'live' | 'polling' | 'lost'>('live')

  useEffect(() => {
    let stop = false
    let timer: number | undefined
    let done = false
    let queued = false
    // The stream has no message for "queued → running", so a queued run is asked again until it runs. It may wait
    // long: a question that fails is asked again too.
    const meta = () => api.job(id).then((j) => {
      if (stop) return
      setJob(j)
      if (queued) setError(null)
      if (done) return
      setStatus(j.status)
      queued = j.status === 'queued'
      if (queued) timer = window.setTimeout(meta, 1000)
    }).catch((e) => {
      if (stop) return
      setError(e.message)
      if (queued && !done) timer = window.setTimeout(meta, 5000)
    })
    const replace = (j: JobFull) => { setJob(j); setLines(j.log); setEvents(j.events); setPipeline(j.pipeline); setStatus(j.status); setEnded(j.status !== 'running' && j.status !== 'queued') }
    // After a stream hiccup: poll the whole run until it ends (each answer replaces the state, so
    // nothing is shown twice), with a growing pause; never just freeze (review B-16).
    const poll = (wait: number) => {
      api.job(id).then((j) => {
        if (stop) return
        replace(j)
        setConn('polling')
        if (j.status === 'running' || j.status === 'queued') timer = window.setTimeout(() => poll(2000), 2000)
        else setConn('live')
      }).catch(() => {
        if (stop) return
        setConn('lost')
        timer = window.setTimeout(() => poll(Math.min(wait * 2, 30000)), wait)
      })
    }
    meta()
    const es = new EventSource(`/api/jobs/${id}/stream`)
    es.onmessage = (e) => setLines((l) => [...l, e.data])
    es.addEventListener('ev', (e) => {
      try {
        const ev = JSON.parse((e as MessageEvent).data) as JobEvent
        setEvents((x) => [...x, ev])
        setPipeline((p) => applyEvent(p, ev))
      } catch { /* ignore */ }
    })
    es.addEventListener('done', (e) => { done = true; window.clearTimeout(timer); setStatus((e as MessageEvent).data); setEnded(true); es.close(); meta() })
    es.onerror = () => { es.close(); done = true; window.clearTimeout(timer); if (!stop) poll(2000) }
    const t = window.setInterval(() => setNow((x) => x + 1), 1000)
    return () => { stop = true; es.close(); window.clearInterval(t); window.clearTimeout(timer) }
  }, [id])
  // A short run can begin and end between two looks at the list of runs: the bar on top would still name what it rolled out.
  useEffect(() => { if (ended) { loadOpenChanges(); void loadStates() } }, [ended])
  // the side bar says the same as this page: it takes the answer (src/runs.ts)
  useEffect(() => { if (status) api.jobs().catch(() => {}) }, [status])

  const sections = useMemo(() => events.filter((e) => e.type === 'section') as unknown as Section[], [events])
  const running = status === 'running' || status === 'queued'
  const waiting = status === 'queued' && !!job?.waiting
  // The run stops between two machines or steps, not in the middle of one: say so until its status changes.
  const [cancelling, setCancelling] = useState(false)
  useEffect(() => { if (!running) { setCancelling(false); setEnding(false) } }, [running])
  const [ending, setEnding] = useState(false)  // "End now" was asked for on this page
  const cancel = async (now = false) => {
    if (now && !await ask('End the step in work now? What it does on the machine stops halfway, such as an installation of packages or a copy of files.\n\nThe machine is “Incomplete” then, and the next rollout goes on from there. A task on Proxmox itself is still waited for.', { action: 'End now', danger: true })) return
    if (now) setEnding(true); else setCancelling(true)
    try { await api.cancelJob(id, now ? { now } : { waiting }) } catch (e) { setCancelling(false); setEnding(false); setError((e as Error).message) }
  }
  const endingNow = ending || !!job?.end_now
  const stopping = running && !waiting && (cancelling || !!job?.cancel_requested)
  const rerun = async () => { try { const r = await api.rerunJob(id); go(`/jobs/${r.id}`) } catch (e) { setError((e as Error).message) } }
  const title = job ? (job.job_def ? pipeline?.name || job.job_def : runTitle(job)) : `Run ${id}`

  return (
    <>
      <header className="page-head">
        <div>
          <div className="muted small">
            <a href="#/runs">Runs</a> / {job?.job_def && <><a href={`#/jobs/def/${job.job_def}`}>{job.job_def}</a> / </>}run <code>{id}</code>
          </div>
          <h1>{title} {status && <StatusPill status={job && job.status === status ? stateWord(job) : status} />} {conn !== 'live' && <Badge tone={conn === 'lost' ? 'bad' : 'busy'}>{conn === 'lost' ? 'connection lost, retrying…' : 'reconnected (polling)'}</Badge>}</h1>
          {job && (
            <p className="muted small">
              {startedBy(job, ' · ')} · {waiting || neverStarted(job) ? <>asked for {when(job.created)}, not started</> : <>started {when(job.started ?? job.created)} · {duration(job.started ?? job.created, running ? null : job.finished)}</>}
              {job.commit && <> · from commit <a href={`#/history/${job.commit}`} title="The workspace commit this run started from"><code>{job.commit.slice(0, 7)}</code></a></>}
              {job.rerun_of && <> · rerun of <a href={`#/jobs/${job.rerun_of}`}><code>{job.rerun_of}</code></a></>}
              {Object.keys(job.params ?? {}).length > 0 && <> · params <code>{JSON.stringify(job.params)}</code></>}
            </p>
          )}
        </div>
        {job && canOn(job.machines) && status && <div className="row gap">
          {stopping && <span className="muted small" role="status">{endingNow ? 'The step in work is being ended.' : 'Stops after the step in work.'}</span>}
          {running && <button disabled={cancelling || job?.cancel_requested} title={waiting ? 'It has not started: take it out of the queue' : undefined} onClick={() => void cancel()}>{waiting ? 'Take back' : stopping ? 'Cancelling…' : '■ Cancel'}</button>}
          {stopping && <button className="danger" disabled={endingNow} onClick={() => void cancel(true)}>End now…</button>}
          {!running && job.action !== 'vm-restore' && <button title="Start a new run with the same action, target and options" onClick={rerun}>↻ Rerun</button>}
        </div>}
      </header>
      <ErrorBox error={error} />
      {waiting && job && (
        <p className="status-line" role="status"><Led tone="off" /><span>
          Waits for {job.waits_for ? <a href={`#/jobs/${job.waits_for.id}`}>{runTitle(job.waits_for)}</a> : job.waits_why ? 'a free slot' : 'another run'}{job.waits_why ? ` (${job.waits_why})` : ''}
          {(job.position ?? 1) > 1 ? `, number ${job.position} in the queue` : ', it is the next one'}. It starts by itself{job.job_def ? ', with the steps the job had when it was started' : ' and works with what is saved then'}.
        </span></p>
      )}
      <div className="stack">
        {status === 'succeeded' && job?.action === 'image-build' && (
          <p className="status-line ok-text"><Led tone="ok" /><span>The template is on Proxmox. Next: <a href="#/vms/new">create a machine</a> from this image.</span></p>
        )}
        {status === 'failed' && <WhatFailed events={events} lines={lines} pipeline={pipeline} onOpen={(at) => { setSel(at); setFilter(''); document.getElementById('run-log')?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }} />}
        {pipeline && (
          <Card title="Pipeline" actions={sel ? <button className="link small" onClick={() => setSel(null)}>show all</button> : <span className="muted small">click a step or a host to see its log</span>}>
            <PipelineGraph stages={graphFromState(pipeline)} sel={sel} onSelect={setSel} />
          </Card>
        )}
        {!pipeline && job && status && !waiting && <RunStages job={job} status={status} events={events} />}
        {job && <AdhocResults events={events} />}
        {stagedUpdates(events).map((st, i) => <StagedUpdate key={i} state={st} />)}
        {!waiting && <Card id="run-log" title="Log" actions={<input className="log-filter" placeholder="filter lines…" value={filter} onChange={(e) => setFilter(e.target.value)} />}>
          <LogView lines={lines} sections={sections} pipeline={pipeline} sel={sel} filter={filter} follow={!ended} />
        </Card>}
      </div>
    </>
  )
}

/**
 * On top of a failed run: what failed where, and the reason the run gave, so nobody has to find the line in the log.
 * Only what the events and the last line of the log say; without either, the card says that the log has it.
 */
function WhatFailed({ events, lines, pipeline, onOpen }: {
  events: JobEvent[]; lines: string[]; pipeline: PipelineState | null; onOpen: (at: NonNullable<Failure['at']>) => void
}) {
  const rows = useMemo(() => failures(events, pipeline), [events, pipeline])
  const last = useMemo(() => lastWord(lines), [lines])
  const MAX = 20
  return (
    <Card title="What failed">
      {last && <p className="bad-text">{last}</p>}
      {rows.slice(0, MAX).map((f, i) => (
        <div key={i} className="task-row">
          <span className={f.allowed ? 'status-skipped' : 'status-failed'} title={f.allowed ? 'The step may fail: this did not stop the run' : undefined}>{f.allowed ? 'failed (allowed)' : 'failed'}</span>
          <span>
            {f.where && <><code>{f.where}</code> · </>}{f.what}
            {f.at && <> <button className="link small" title="Show this part of the log" onClick={() => onOpen(f.at!)}>log</button></>}
            {f.why ? <pre>{f.why}</pre> : <span className="muted"> the reason is in the log</span>}
          </span>
        </div>
      ))}
      {rows.length > MAX && <p className="muted small">and {rows.length - MAX} more, all in the log below.</p>}
      {!rows.length && !last && <p className="muted">The run did not say in one line why it failed. The end of the log below has it.</p>}
    </Card>
  )
}

function LogView({ lines, sections, pipeline, sel, filter, follow }: {
  lines: string[]; sections: Section[]; pipeline: PipelineState | null; sel: Sel; filter: string; follow: boolean
}) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => { if (follow) ref.current?.scrollTo(0, ref.current.scrollHeight) }, [lines, follow])
  const groups = useMemo(() => {
    const out: { key: string; ctx: Section | null; from: number; lines: string[] }[] = []
    let si = 0
    let ctx: Section | null = null
    lines.forEach((line, i) => {
      while (si < sections.length && sections[si].line <= i) { ctx = sections[si]; si++ }
      const run = !ctx || ctx.stage === null
      const key = run ? 'run' : `${ctx!.stage}/${ctx!.step}/${ctx!.host ?? ''}`
      const last = out[out.length - 1]
      if (last && last.key === key) last.lines.push(line)
      else out.push({ key, ctx: run ? null : ctx, from: i, lines: [line] })
    })
    return out
  }, [lines, sections])
  const q = filter.trim().toLowerCase()
  const shown = groups
    .filter((g) => !sel || (g.ctx && g.ctx.stage === sel.stage && g.ctx.step === sel.step && (!sel.host || g.ctx.host === sel.host)))
    .map((g) => ({ ...g, lines: q ? g.lines.filter((l) => l.toLowerCase().includes(q)) : g.lines }))
    .filter((g) => g.lines.length > 0)

  if (!pipeline) {
    return <div ref={ref} className="code log">{shown.flatMap((g) => g.lines).join('\n')}</div>
  }
  const label = (c: Section | null) => {
    if (!c || c.stage === null || c.step === null) return { text: 'run', status: undefined }
    const stage = pipeline.stages[c.stage]
    const st = stage?.steps[c.step]
    const status = c.host ? st?.host_status?.[c.host] : st?.status
    return { text: `${stage?.name ?? c.stage} › ${st?.name ?? c.step}${c.host ? ` › ${c.host}` : ''}`, status }
  }
  return (
    <div ref={ref} className="log-sections">
      {shown.length === 0 && <p className="muted small">{lines.length ? 'No lines match.' : 'Waiting for output…'}</p>}
      {shown.map((g) => {
        const l = label(g.ctx)
        return (
          <details key={`${g.key}@${g.from}`} open={!!sel || !!q || l.status !== 'succeeded' || g.lines.length < 30} className="log-section">
            <summary><Led tone={tone(l.status)} /> {l.text} <span className="muted small">{plural(g.lines.length, 'line')}</span></summary>
            <pre className="code log-body">{g.lines.join('\n')}</pre>
          </details>
        )
      })}
    </div>
  )
}

const STAGED_WORD = { pending: 'waiting', running: 'updating', healthy: 'healthy', failed: 'failed', untouched: 'not updated' } as const
const STAGED_CLASS = { pending: '', running: 'status-running', healthy: 'status-succeeded', failed: 'status-failed', untouched: 'status-skipped' } as const

/** A staged update: the pilot, then the other machines, each with the result of its health check. */
export function StagedUpdate({ state }: { state: StagedState }) {
  const rest = state.untouched.join(', ')
  return (
    <Card title="Staged update">
      <p className={state.status === 'paused' || state.status === 'failed' ? 'bad-text' : 'muted'} role={state.status === 'paused' || state.status === 'failed' ? 'alert' : undefined}>
        {state.status === 'running' && <>The pilot <code>{state.pilot}</code> goes first. The other machines follow one by one once it is healthy{state.timeout ? ` (health check: at most ${state.timeout} s per machine)` : ''}.</>}
        {state.status === 'succeeded' && <>Every machine was updated and is healthy.</>}
        {state.status === 'paused' && <>Paused: <code>{state.failed}</code>{state.failed === state.pilot ? ' (the pilot)' : ''} failed its update or its health check. {rest ? `Not updated: ${rest}.` : 'No machine was left to update.'}</>}
        {state.status === 'failed' && <>Not started: {state.reason}. No machine was updated.</>}
        {state.status === 'cancelled' && <>Cancelled. {rest ? `Not updated: ${rest}.` : ''}</>}
      </p>
      {state.hosts.map((h) => (
        <div key={h.vm} className="task-row">
          <span className={STAGED_CLASS[h.status]}>{STAGED_WORD[h.status]}</span>
          <span>
            <code>{h.vm}</code> {h.role === 'pilot' && <Badge>pilot</Badge>}
            {h.problems.length > 0 && <> <span className="bad-text">{h.problems.join('; ')}</span></>}
            {h.status === 'healthy' && h.rebootDue && <> <span className="muted">a reboot is still due: the check ran on what was running before the update</span></>}
          </span>
        </div>
      ))}
    </Card>
  )
}

/** What each machine is. The events `vm` and `host` are named after where they come from, not after the kind of the machine. */
function useMachineKinds(wanted: boolean) {
  const [kinds, setKinds] = useState<Record<string, string>>({})
  useEffect(() => {
    if (!wanted) return
    let gone = false
    const add = (more: [string, string][]) => { if (!gone) setKinds((k) => ({ ...k, ...Object.fromEntries(more) })) }
    api.vms().then((l) => add(l.map(({ vm }) => [vm.name, vm.type === 'container' ? 'container' : 'VM']))).catch(() => {})
    api.hosts().then((l) => add(l.hosts.map(({ host }) => [host.name, 'host']))).catch(() => {})
    return () => { gone = true }
  }, [wanted])
  return kinds
}

/** Structured results of an ad-hoc run: plan, VM changes, module steps, drift. */
function AdhocResults({ events }: { events: JobEvent[] }) {
  const kinds = useMachineKinds(events.some((e) => e.type === 'vm' || e.type === 'host'))
  const plan = [...events].reverse().find((e) => e.type === 'plan') as (JobEvent & { changes: Change[] }) | undefined
  const tasks = events.filter((e) => e.type === 'task' && e.status !== 'ok')
  const okCount = events.filter((e) => e.type === 'task' && e.status === 'ok').length
  const applied = events.filter((e) => e.type === 'change' || e.type === 'vm' || e.type === 'image' || e.type === 'host')
  const drift = [...events].reverse().find((e) => e.type === 'drift') as (JobEvent & { items: { vm: string; note?: string; spec_field?: string; step?: string; level: string }[] }) | undefined
  if (!plan && !applied.length && !tasks.length && !okCount && !drift) return null
  return (
    <Card title="Results">
      {plan && <><h3 className="muted">Plan</h3><PlanTable changes={plan.changes} /></>}
      {applied.length > 0 && (
        <>
          <h3 className="muted">Changes</h3>
          {applied.map((e, i) => (
            <div key={i} className="task-row">
              <span className={`status-${e.status}`}>{String(e.status ?? '')}</span>
              <span>
                {e.type === 'image' ? <>image <code>{String(e.image)}</code> · {String(e.step)}{e.vmid ? ` · VM ${e.vmid}` : ''}</>
                  : <><code>{String(e.vm)}</code> · {e.type === 'change' ? String(e.kind ?? '') : kinds[String(e.vm)] ?? 'machine'} {e.spec_field ? String(e.spec_field) : ''} {e.note ? <span className="muted">{String(e.note)}</span> : null} {e.error ? <span className="bad-text">{String(e.error)}</span> : null}</>}
              </span>
            </div>
          ))}
        </>
      )}
      {(tasks.length > 0 || okCount > 0) && (
        <>
          <h3 className="muted">Module steps <span className="small">({okCount} already as wanted)</span></h3>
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
          <h3 className="muted">Drift ({drift.items.length})</h3>
          {drift.items.length === 0 ? <p className="muted">Everything matches the spec.</p> : drift.items.map((it, i) => (
            <div key={i} className="task-row"><span className="status-drift">{it.level}</span>
              <span><code>{it.vm}</code> · {it.spec_field ?? it.step ?? ''} <span className="muted">{it.note}</span></span></div>
          ))}
        </>
      )}
    </Card>
  )
}
