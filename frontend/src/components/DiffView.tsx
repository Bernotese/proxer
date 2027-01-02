import { useMemo, useState } from 'react'
import { plural } from '../hub'
import { diffRows, folded, textRows, type DiffRow, type LineRow } from '../textDiff'

/** A unified diff: a column with + and −, the changed words of a line marked, long lines wrapped. `legend`: what − and + stand for. */
export default function DiffView({ diff, legend }: { diff: string; legend?: [string, string] }) {
  const rows = useMemo(() => diffRows(diff), [diff])
  return <Rows rows={rows} legend={legend} />
}

/** Two long values compared line by line. */
export function TextDiff({ from, to }: { from: string; to: string }) {
  const rows = useMemo(() => textRows(from, to), [from, to])
  return <Rows rows={rows} />
}

function Rows({ rows, legend }: { rows: DiffRow[]; legend?: [string, string] }) {
  const numbers = rows.some((r) => 'n' in r && r.n !== null)
  return (
    <div className={numbers ? 'df' : 'df df-plain'}>
      {legend && <div className="df-legend"><span className="df-key del">− {legend[0]}</span><span className="df-key add">+ {legend[1]}</span></div>}
      {folded(rows).map((r, i) => (Array.isArray(r) ? <Fold key={i} rows={r} /> : <Row key={i} r={r} />))}
    </div>
  )
}

function Fold({ rows }: { rows: DiffRow[] }) {
  const [open, setOpen] = useState(false)
  return <>
    <button type="button" className="df-fold" aria-expanded={open} onClick={() => setOpen(!open)}><span aria-hidden="true">{open ? '▾' : '▸'}</span> {plural(rows.length, 'unchanged line')}</button>
    {open && rows.map((r, i) => <Row key={i} r={r} />)}
  </>
}

const SIGN = { add: '+', del: '-', same: ' ' } as const
const WORD = { add: 'added', del: 'removed', same: '' } as const

function Row({ r }: { r: DiffRow }) {
  if (r.kind === 'gap') return <div className="df-gap" title={r.raw}>{r.text}</div>
  if (r.kind === 'file' || r.kind === 'note') return <div className={`df-${r.kind}`}>{r.text}</div>
  return <Line r={r} />
}

function Line({ r }: { r: LineRow }) {
  const Text = r.kind === 'add' ? 'ins' : r.kind === 'del' ? 'del' : 'span'
  return (
    <div className={`df-row ${r.kind}`}>
      <span className="df-n" data-n={r.n ?? ''} />
      <span className="df-sign" aria-label={WORD[r.kind] || undefined} role={WORD[r.kind] ? 'img' : undefined}>{SIGN[r.kind]}</span>
      <Text className="df-text">{r.pieces.map((p, i) => (p.hit ? <mark key={i}>{p.text}</mark> : p.text))}</Text>
    </div>
  )
}
