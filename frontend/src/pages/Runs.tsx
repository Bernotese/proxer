import { useEffect, useState, useReducer } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import DocsLink from '../components/DocsLink'
import { AlikeRows } from '../components/AlikeRows'
import { Card, Empty, ErrorBox } from '../components/ui'
import { Icon } from '../components/icons'
import { IconTile, runLook } from '../components/looks'
import { useRole } from '../me'
import { go } from '../router'
import type { Job } from '../types'
import { StatusPill } from './JobParts'
import { duration, neverStarted, runTitle, startedBy, stateWord, waitText } from './jobUtils'
import { alike, groupTitle, isGoing, matchesRun, RUN_FILTERS, runsByDay, sameRun, type RunFilter } from './runList'

const POLL_MS = 3000
const PAGE = 50
const startOf = (j: Job) => j.started ?? j.created
const WORD: Record<RunFilter, string> = { all: 'All', going: 'Running', waiting: 'Waiting', failed: 'Failed' }

/** Every run, newest first, whatever started it. The state in the address (#/runs/failed) narrows the list, so other pages can link to it. */
export default function Runs({ state }: { state?: string }) {
  const [runs, setRuns] = useState(() => seen<Job[]>('/api/jobs'))
  const [error, setError] = useState<string | null>(null)
  const [q, setQ] = useState('')
  const [max, setMax] = useState(PAGE)
  const [, beat] = useReducer((n: number) => n + 1, 0)  // the duration of a run goes on while nothing else changes
  useEffect(() => {
    let gone = false
    const load = () => { if (!document.hidden) api.jobs().then((j) => { if (!gone) { setRuns(j); beat(); setError(null) } }).catch((e) => { if (!gone) setError((e as Error).message) }) }
    load()
    const t = window.setInterval(load, POLL_MS)
    return () => { gone = true; window.clearInterval(t) }
  }, [])
  const takeBack = async (id: string) => {
    setError(null)
    try { await api.cancelJob(id, { waiting: true }) } catch (e) { setError((e as Error).message) }
    api.jobs().then(setRuns).catch(() => {})  // also when it had started meanwhile: the row says so
  }
  const filter: RunFilter = RUN_FILTERS.find((f) => f === state) ?? 'all'
  const all = runs ?? []
  const found = all.filter((j) => matchesRun(j, filter, q))
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Runs</h1>
          <p>What Proxer did, newest first. <DocsLink to="runs" /></p>
        </div>
      </header>
      <ErrorBox error={error} />
      {all.length > 0 && (
        <div className="toolbar">
          <div className="segmented" role="group" aria-label="State of the run">
            {RUN_FILTERS.map((f) => (
              <button key={f} className={filter === f ? 'active' : ''} aria-pressed={filter === f} onClick={() => go(f === 'all' ? '/runs' : `/runs/${f}`)}>{WORD[f]} {all.filter((j) => matchesRun(j, f, '')).length}</button>
            ))}
          </div>
          <input className="search" type="search" aria-label="Search runs" placeholder="Search action, machine, job, person" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
      )}
      {runs?.length === 0 && <Card><Empty title="No runs yet">A run starts from the rollout page, a job, a schedule or a button such as “Check drift”.</Empty></Card>}
      {all.length > 0 && found.length === 0 && <p className="muted" role="status">{filter === 'going' && !q ? 'Nothing is running right now.' : filter === 'waiting' && !q ? 'No run is waiting.' : 'No run matches.'}</p>}
      {runsByDay(found.slice(0, max)).map(([day, list]) => (
        <section key={day} className="run-day" aria-label={day}>
          <h2>{day}</h2>
          <ul className="run-list">{alike(list, q ? () => null : sameRun).map((g) => (g.length === 1 ? <RunRow key={g[0].id} j={g[0]} onTakeBack={takeBack} /> : (
            <AlikeRows key={g[g.length - 1].id} look={runLook(g[0].action)} title={groupTitle(g[0])} names={[...new Set(g.flatMap((j) => j.target && j.action !== 'pipeline' ? [j.target] : []))]} by={startedBy(g[0])}
              from={startOf(g[g.length - 1])} to={startOf(g[0])} n={g.length} word="run" state={<StatusPill status="succeeded" />}>
              {g.map((j) => <RunRow key={j.id} j={j} onTakeBack={takeBack} />)}
            </AlikeRows>)))}</ul>
        </section>
      ))}
      {found.length > max && <button onClick={() => setMax(max + PAGE)}><Icon name="down" />Show older runs ({found.length - max})</button>}
    </>
  )
}

function RunRow({ j, onTakeBack }: { j: Job; onTakeBack: (id: string) => void }) {
  const { canOn } = useRole()
  const start = new Date((j.started ?? j.created) * 1000)
  return (
    <li>
      <a href={`#/jobs/${j.id}`}>
        <span className="run-time" title={start.toLocaleString()}>{start.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}</span>
        <IconTile look={runLook(j.action)} size={14} />
        <span className="run-what"><strong>{runTitle(j)}</strong><span className="muted small">{startedBy(j)}{j.waiting ? `, ${waitText(j)}` : ''}</span></span>
        <span className="run-state"><StatusPill status={stateWord(j)} /></span>
        <span className="run-took">{j.status === 'queued' || neverStarted(j) ? '' : duration(j.started ?? j.created, isGoing(j) ? null : j.finished)}</span>
      </a>
      {j.waiting && canOn(j.machines) && <button className="small" title="It has not started: take it out of the queue" onClick={() => onTakeBack(j.id)}>Take back<span className="sr-only"> {runTitle(j)}</span></button>}
    </li>
  )
}
