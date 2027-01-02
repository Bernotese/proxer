import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { plural } from '../hub'
import { STEP_WORD, stepGroups, type RunStep } from '../pages/runSteps'
import type { StepOutput } from '../types'
import { clock, duration, type Sel } from '../pages/jobUtils'
import { splitDiff } from '../textDiff'
import DiffView from './DiffView'
import { Led } from './ui'

const LAMP: Record<RunStep['status'], 'ok' | 'bad' | 'busy' | 'warn' | 'off' | 'none'> = { ok: 'none', changed: 'ok', done: 'ok', failed: 'bad', drift: 'warn', skipped: 'off', running: 'busy' }
const took = (s?: number) => (s === undefined ? '' : s < 1 ? '< 1s' : duration(1, 1 + s))
const sum = (steps: RunStep[]) => steps.reduce((n, s) => n + (s.seconds ?? 0), 0)

/** Every step of a run, by machine and module. A step opens to its command and everything it printed. */
export default function RunSteps({ run, steps, sel, filter }: { run: string; steps: RunStep[]; sel: Sel; filter: string }) {
  const q = filter.trim().toLowerCase()
  const groups = useMemo(() => stepGroups(steps.filter((s) =>
    (!sel || (s.ctx?.stage === sel.stage && s.ctx.step === sel.step && (!sel.host || s.vm === sel.host)))
    && (!q || `${s.vm} ${s.group} ${s.name} ${STEP_WORD[s.status]} ${s.detail}`.toLowerCase().includes(q)))), [steps, sel, q])
  if (!groups.length) return <p className="muted small">{steps.length ? 'No step matches.' : 'No step yet.'}</p>
  return (
    <div className="rs">
      {groups.map((g) => {
        const n = (s: RunStep['status']) => g.steps.filter((x) => x.status === s).length
        const worst = (['failed', 'running', 'drift', 'changed', 'done', 'ok', 'skipped'] as const).find((s) => n(s))!
        return (
          <Fold key={`${g.key}${q || sel ? 'f' : ''}`} open={!!q || !!sel || worst !== 'ok'} className="rs-group" head={<>
            <Led tone={LAMP[worst]} label={STEP_WORD[worst]} /><span className="rs-title"><code>{g.vm}</code> {g.group}</span>
            <span className="muted small">{plural(g.steps.length, 'step')}{n('changed') ? `, ${n('changed')} changed` : ''}{n('failed') ? `, ${n('failed')} failed` : ''}{sum(g.steps) >= 1 ? ` · ${took(sum(g.steps))}` : ''}</span>
          </>}>
            {g.steps.map((s) => <Step key={s.key} run={run} s={s} />)}
          </Fold>
        )
      })}
    </div>
  )
}

/** A <details> that follows `open` until somebody clicks it. */
function Fold({ open, head, children, className }: { open: boolean; head: React.ReactNode; children: React.ReactNode; className: string }) {
  const [mine, setMine] = useState<boolean | null>(null)
  const on = mine ?? open
  return (
    <details open={on} className={className}>
      <summary onClick={(e) => { e.preventDefault(); setMine(!on) }}>{head}</summary>
      {on && children}
    </details>
  )
}

function Step({ run, s }: { run: string; s: RunStep }) {
  const head = <>
    <time className="rs-time">{clock(s.t)}</time>
    <span className={`rs-word rs-${s.status}`}>{STEP_WORD[s.status]}</span>
    <span className="rs-name">{s.name}</span>
    <span className="rs-took">{s.status === 'running' ? duration(s.t) : took(s.seconds)}</span>
  </>
  if (!s.output && !s.detail) return <div className="rs-step">{head}</div>
  return (
    <Fold open={s.status === 'running' || s.status === 'failed'} className="rs-step" head={head}>
      {s.output && s.n !== undefined ? <Output run={run} n={s.n} going={s.status === 'running'} detail={s.detail} /> : <Detail text={s.detail} />}
    </Fold>
  )
}

/** What a step said; the diff of a file in it as a diff. */
function Detail({ text }: { text: string }) {
  const [said, diff] = splitDiff(text)
  return <>{said && <pre className="rs-out">{said}</pre>}{diff && <DiffView diff={diff} legend={['on the machine now', 'wanted']} />}</>
}

function Output({ run, n, going, detail }: { run: string; n: number; going: boolean; detail: string }) {
  const [out, setOut] = useState<StepOutput | null>(null)
  const [gone, setGone] = useState(false)
  const box = useRef<HTMLPreElement>(null)
  // the end is what counts: where it is now, or why it stopped
  useEffect(() => { if (box.current && (going || out?.exit)) box.current.scrollTop = box.current.scrollHeight }, [out, going])
  useEffect(() => {
    let stop = false
    let timer = 0
    const look = () => api.jobOutput(run, n).then((o) => { if (!stop) { setOut(o); setGone(false) } }, () => { if (!stop && !going) setGone(true) })
      .finally(() => { if (!stop && going) timer = window.setTimeout(look, 1500) })
    void look()
    return () => { stop = true; window.clearTimeout(timer) }
  }, [run, n, going])
  return (
    <div className="rs-body">
      {out?.command && <><div className="muted small">Command</div><pre className="rs-out">{out.command}</pre></>}
      {out && <div className="muted small">Output{going ? ' so far' : out.exit !== null ? `, exit code ${out.exit}` : ''}{out.cut && ' · shortened'}</div>}
      {out && <pre ref={box} className="rs-out">{out.output || (going ? 'nothing yet' : 'it printed nothing')}</pre>}
      {gone && <><p className="muted small">The full output is not kept any more.</p>{detail && <Detail text={detail} />}</>}
    </div>
  )
}
