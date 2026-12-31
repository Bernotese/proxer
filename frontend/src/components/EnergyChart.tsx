import { useState, type CSSProperties, type KeyboardEvent } from 'react'
import { barLabel, barName, barsOf, costText, kwhText, SPANS, ticksOf, type Bar } from '../energy'
import type { EnergyBar, EnergySpan } from '../types'

const DEVICES_SHOWN = 6

/**
 * The energy over time, one bar per hour, day or month. What nobody measured has no bar but a dash, a day or month that
 * is not over is lighter. The bar under the pointer, or chosen with the arrow keys, says its numbers; the table below
 * the chart has all of them.
 */
export default function EnergyChart({ span, bars, meters, price, currency }: {
  span: EnergySpan; bars: EnergyBar[]; meters: { id: string; name: string }[]; price: number | null; currency: string
}) {
  const [at, setAt] = useState<number | null>(null)
  const rows = barsOf(bars, meters.map((m) => m.id))
  const ticks = ticksOf(Math.max(0, ...rows.map((b) => b.kwh ?? 0))), top = ticks[ticks.length - 1]
  const cost = (kwh: number) => (price === null ? null : costText(kwh * price, currency))
  const shown = at === null ? null : rows[at]
  const key = (e: KeyboardEvent) => {
    const last = rows.length - 1
    const to = e.key === 'ArrowLeft' ? Math.max(0, (at ?? rows.length) - 1) : e.key === 'ArrowRight' ? Math.min(last, (at ?? -1) + 1)
      : e.key === 'Home' ? 0 : e.key === 'End' ? last : e.key === 'Escape' ? null : undefined
    if (to === undefined) return
    e.preventDefault(); setAt(to)
  }
  if (rows.every((b) => b.kwh === null)) return <p className="muted">Nothing was measured in this time.</p>
  return (
    <>
      <div className="en-chart">
        <div className="en-axis" aria-hidden="true">{ticks.map((t) => <span key={t} style={{ bottom: `${t / top * 100}%` }}>{t.toLocaleString()}{t === top && ' kWh'}</span>)}</div>
        <div className="en-plot" role="group" tabIndex={0} aria-label="Energy over time. The arrow keys go from bar to bar." onKeyDown={key} onBlur={() => setAt(null)} onPointerLeave={() => setAt(null)}>
          {ticks.map((t) => <i key={t} className="en-grid" style={{ bottom: `${t / top * 100}%` }} />)}
          {rows.map((b, i) => (
            // the same hour comes twice when the clocks go back
            <span key={i} className={`en-slot${i === at ? ' on' : ''}`} onPointerEnter={() => setAt(i)} onPointerDown={() => setAt(i)}>
              {b.kwh === null ? <i className="en-none" /> : <i className={`en-bar${b.running ? ' running' : ''}`} style={{ height: `${b.kwh / top * 100}%` }} />}
            </span>
          ))}
          {shown && <Tip b={shown} left={((at ?? 0) + 0.5) / rows.length * 100} meters={meters} cost={cost} />}
        </div>
        <div className="en-labels" aria-hidden="true">
          {rows.map((b, i) => {
            const l = barLabel(b.key, i, rows.length)
            return l && <span key={i} className={l.minor ? 'minor' : undefined} style={{ left: `${(i + 0.5) / rows.length * 100}%` }}>{l.text}</span>
          })}
        </div>
      </div>
      {rows.some((b) => b.kwh === null) && <p className="muted small en-legend"><i className="en-none" /> nothing was measured</p>}
      <details className="en-data">
        <summary>As a table</summary>
        <table className="table">
          <thead><tr><th>{SPANS.find((s) => s.id === span)!.every}</th><th className="en-num">Energy</th>{price !== null && <th className="en-num">Cost</th>}</tr></thead>
          <tbody>{rows.map((b, i) => (
            <tr key={i}><td>{barName(b.key)}{b.running && <span className="muted"> so far</span>}</td><td className="en-num">{b.kwh === null ? <span className="muted">not measured</span> : kwhText(b.kwh)}</td>
              {price !== null && <td className="en-num">{b.kwh !== null && cost(b.kwh)}</td>}</tr>
          )).reverse()}</tbody>
        </table>
      </details>
    </>
  )
}

function Tip({ b, left, meters, cost }: { b: Bar; left: number; meters: { id: string; name: string }[]; cost: (kwh: number) => string | null }) {
  const parts = [...b.parts].sort((x, y) => (y.kwh ?? -1) - (x.kwh ?? -1))
  return (
    <div className="en-tip" role="status" style={{ '--at': `${left}%` } as CSSProperties}>
      <span className="muted small">{barName(b.key)}{b.running && ', so far'}</span>
      <strong>{b.kwh === null ? 'Nothing was measured' : [kwhText(b.kwh), cost(b.kwh)].filter(Boolean).join(', ')}</strong>
      {meters.length > 1 && b.kwh !== null && (
        <dl>
          {parts.slice(0, DEVICES_SHOWN).map((p) => <div key={p.id}><dt>{meters.find((m) => m.id === p.id)?.name}</dt><dd>{p.kwh === null ? <span className="muted">not measured</span> : kwhText(p.kwh)}</dd></div>)}
          {parts.length > DEVICES_SHOWN && <div><dt className="muted">and {parts.length - DEVICES_SHOWN} more</dt><dd /></div>}
        </dl>
      )}
    </div>
  )
}
