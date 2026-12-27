import type { ReactNode } from 'react'
import { Badge, Led } from '../components/ui'
import type { Job } from '../types'
import { stepLabel } from '../runWords'
import { duration, startedBy, stateWord, tone, when, type GraphStage, type Sel } from './jobUtils'

/** A run state as lamp + word. */
export function StatusPill({ status, children }: { status?: string; children?: ReactNode }) {
  const t = tone(status)
  return <Badge tone={t === 'none' ? 'neutral' : t}>{children ?? status ?? 'pending'}</Badge>
}

/** The last runs as small coloured bars, newest on the right. */
export function RunStrip({ runs, max = 10 }: { runs: Job[]; max?: number }) {
  const list = runs.slice(0, max).reverse()
  return (
    <span className="run-strip" role="group" aria-label="last runs">
      {Array.from({ length: max - list.length }).map((_, i) => <span key={`e${i}`} className="run-dot slot" />)}
      {list.map((r) => (
        <a key={r.id} href={`#/jobs/${r.id}`} className={`run-dot rt-${tone(stateWord(r))}`}
          title={`${stateWord(r)} · ${when(r.created)} · ${startedBy(r)}`} />
      ))}
    </span>
  )
}

export function PipelineGraph({ stages, sel, onSelect }: { stages: GraphStage[]; sel?: Sel; onSelect?: (s: Sel) => void }) {
  return (
    <div className="pl-graph">
      {stages.map((stage, si) => (
        <div key={si} className="pl-col-wrap">
          {si > 0 && <div className="pl-link" aria-hidden />}
          <div className={`pl-col rt-${tone(stage.status)}`}>
            <div className="pl-col-head">
              {stage.status && <Led tone={tone(stage.status)} label={stage.status} />}
              <strong>{stage.name}</strong>
              <span className="muted small">stage {si + 1}</span>
            </div>
            {stage.steps.map((st, sj) => {
              const active = sel && sel.stage === si && sel.step === sj
              const hosts = st.hosts ?? []
              return (
                <div key={sj} className={`pl-box rt-${tone(st.status)}${active && !sel?.host ? ' active' : ''}${st.allowed_failure ? ' allowed' : ''}`}
                  onClick={() => onSelect?.(active && !sel?.host ? null : { stage: si, step: sj })} role={onSelect ? 'button' : undefined}>
                  <div className="pl-box-head">
                    {st.status && <Led tone={tone(st.status)} label={st.allowed_failure ? 'failed (allowed)' : st.status} />}
                    <span className="pl-box-name">{st.name}</span>
                    <span className="chip" title={st.action}>{stepLabel(st.action)}</span>
                  </div>
                  {st.detail && <div className="muted small pl-box-detail">{st.detail}</div>}
                  {(st.started || st.continue_on_error) && (
                    <div className="muted small">
                      {st.started ? duration(st.started, st.finished) : ''}
                      {st.continue_on_error ? `${st.started ? ' · ' : ''}may fail` : ''}
                    </div>
                  )}
                  {hosts.length > 0 && (
                    <div className="pl-hosts">
                      {hosts.map((h) => {
                        const hs = st.host_status?.[h]
                        const on = active && sel?.host === h
                        return (
                          <button key={h} className={`pl-host rt-${tone(hs)}${on ? ' active' : ''}`} title={`${h}: ${hs ?? 'pending'}`}
                            onClick={(e) => { e.stopPropagation(); onSelect?.(on ? { stage: si, step: sj } : { stage: si, step: sj, host: h }) }}>
                            <Led tone={tone(hs)} /> {h}
                          </button>
                        )
                      })}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        </div>
      ))}
    </div>
  )
}

