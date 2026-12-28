import { useMemo } from 'react'
import { useStates } from '../states'
import { machineHref } from '../machines'
import type { JobEvent, PipelineState } from '../types'
import { failures, lastWord, type Failure } from '../pages/runFailures'
import { machineResults, silentSteps, type MachineResult, type RunStep } from '../pages/runSteps'
import StateLine, { NextStep } from './StateLine'
import { Card, Led } from './ui'

const LAMP: Record<MachineResult['status'], 'ok' | 'bad' | 'busy' | 'warn' | 'off' | 'none'> = { ok: 'ok', changed: 'ok', failed: 'bad', drift: 'warn', skipped: 'off', running: 'busy', open: 'none' }
const WORD: Record<MachineResult['status'], string> = { ok: 'nothing to do', changed: 'done', failed: 'failed', drift: 'differs', skipped: 'left alone', running: 'in work', open: 'not reached' }
const MAX = 3

/** The run in short: a line per machine with what came out, why something failed and what to do about it now. */
export default function RunResult({ events, lines, steps, pipeline, machines, status, onOpen }: {
  events: JobEvent[]; lines: string[]; steps: RunStep[]; pipeline: PipelineState | null; machines?: string[] | null; status: string
  onOpen: (at: NonNullable<Failure['at']> | null, where: string) => void
}) {
  const states = useStates()
  const running = status === 'running' || status === 'queued'
  const failed = useMemo(() => failures(events, pipeline), [events, pipeline])
  const silent = status === 'succeeded' && !pipeline
  const rows = useMemo(() => machineResults([...steps, ...silentSteps(steps, events, pipeline)], failed, machines, running, silent), [steps, events, pipeline, failed, machines, running, silent])
  const loose = failed.filter((f) => !f.where)
  const last = useMemo(() => (status === 'failed' ? lastWord(lines) : ''), [lines, status])
  if (!rows.length && !loose.length && !last && status !== 'failed') return null
  return (
    <Card title="Result">
      {last && <p className="bad-text">{last}</p>}
      {rows.map((r) => {
        const now = states?.machines.find((m) => m.name === r.name)
        return (
          <div key={r.name} className="rr-row">
            <span className="rr-state"><Led tone={LAMP[r.status]} /> {running && r.status === 'open' ? 'waiting' : WORD[r.status]}</span>
            <div className="rr-main">
              {now ? <a href={machineHref(r.name, now.kind === 'host' ? 'host' : undefined)}><strong>{r.name}</strong></a> : <strong>{r.name}</strong>}
              {r.text && <span className="muted"> {r.text}</span>}
              {r.failures.slice(0, MAX).map((f, i) => <Reason key={i} f={f} onOpen={onOpen} />)}
              {r.failures.length > MAX && <div className="muted small">and {r.failures.length - MAX} more, all in the log</div>}
            </div>
            {!running && now && (now.state !== 'ready' || r.status === 'failed') && (
              <div className="rr-next"><span className="muted small">Now</span> <StateLine s={now} reason={false} /> <NextStep s={now} small /></div>
            )}
          </div>
        )
      })}
      {loose.map((f, i) => <div key={i} className="rr-row"><span className="rr-state"><Led tone="bad" /> failed</span><div className="rr-main"><Reason f={f} onOpen={onOpen} /></div></div>)}
      {status === 'failed' && !failed.length && !last && <p className="muted">The run did not say in one line why it failed. The end of the log has it.</p>}
    </Card>
  )
}

function Reason({ f, onOpen }: { f: Failure; onOpen: (at: NonNullable<Failure['at']> | null, where: string) => void }) {
  return (
    <div className="rr-why">
      {f.what}{f.allowed && <span className="muted"> (allowed to fail)</span>}{' '}
      <button className="link small" title="Show this part of the log" onClick={() => onOpen(f.at ?? null, f.where)}>log</button>
      {f.why ? <pre>{f.why}</pre> : <span className="muted"> the reason is in the log</span>}
    </div>
  )
}
