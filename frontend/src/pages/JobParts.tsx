import type { ReactNode } from 'react'
import type { Job } from '../types'
import { duration, statusIcon, when, type GraphStage, type Sel } from './jobUtils'

export function StatusPill({ status, children }: { status?: string; children?: ReactNode }) {
  return <span className={`pl-pill pl-${status ?? 'pending'}`}>{statusIcon(status)} {children ?? status}</span>
}

/** The last runs as small coloured bars, newest on the right. */
export function RunStrip({ runs, max = 10 }: { runs: Job[]; max?: number }) {
  const list = runs.slice(0, max).reverse()
  return (
    <span className="run-strip" aria-label="last runs">
      {Array.from({ length: max - list.length }).map((_, i) => <span key={`e${i}`} className="run-dot empty" />)}
      {list.map((r) => (
        <a key={r.id} href={`#/jobs/${r.id}`} className={`run-dot pl-${r.status}`}
          title={`${r.status} · ${when(r.created)} · ${r.source}`} />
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
          <div className={`pl-col pl-${stage.status ?? 'none'}`}>
            <div className="pl-col-head">
              {stage.status && <span className={`pl-ico pl-${stage.status}`}>{statusIcon(stage.status)}</span>}
              <strong>{stage.name}</strong>
              <span className="muted small">stage {si + 1}</span>
            </div>
            {stage.steps.map((st, sj) => {
              const active = sel && sel.stage === si && sel.step === sj
              const hosts = st.hosts ?? []
              return (
                <div key={sj} className={`pl-box pl-${st.status ?? 'none'}${active && !sel?.host ? ' active' : ''}${st.allowed_failure ? ' allowed' : ''}`}
                  onClick={() => onSelect?.(active && !sel?.host ? null : { stage: si, step: sj })} role={onSelect ? 'button' : undefined}>
                  <div className="pl-box-head">
                    {st.status && <span className={`pl-ico pl-${st.status}`}>{statusIcon(st.status)}</span>}
                    <span className="pl-box-name">{st.name}</span>
                    <span className="chip">{st.action}</span>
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
                          <button key={h} className={`pl-host pl-${hs ?? 'pending'}${on ? ' active' : ''}`} title={`${h}: ${hs ?? 'pending'}`}
                            onClick={(e) => { e.stopPropagation(); onSelect?.(on ? { stage: si, step: sj } : { stage: si, step: sj, host: h }) }}>
                            {statusIcon(hs)} {h}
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

