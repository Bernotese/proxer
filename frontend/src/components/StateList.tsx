import type { ReactNode } from 'react'
import type { useStateList } from '../stateList'
import { Led, type Tone } from './ui'

/** A state a row can have, with its lamp and word, and how many rows have it. */
export type ListState<S extends string = string> = { id: S; tone: Tone | 'none'; word: string; n: number; help?: string }

/** The numbers above a list. Each is a switch that shows only its rows; with one state there is nothing to choose. */
export function StateFacts<S extends string>({ of, states, filter, onFilter }: {
  /** what the rows are: "records" */
  of: string; states: ListState<S>[]; filter: S | null; onFilter: (s: S | null) => void
}) {
  const there = states.filter((s) => s.n > 0)
  return (
    <div className="page-facts list-facts" role="group" aria-label={`Filter the ${of} by state`}>
      {there.map((s) => {
        const text = <><Led tone={s.tone} /><strong>{s.n}</strong> {s.word}</>
        return there.length < 2 ? <span key={s.id} className="fact" title={s.help}>{text}</span> : (
          <button key={s.id} type="button" className={`fact fact-switch${filter === s.id ? ' active' : ''}`} aria-pressed={filter === s.id}
            title={filter === s.id ? 'Show all again' : s.help ?? `Show only these ${of}`} onClick={() => onFilter(filter === s.id ? null : s.id)}>{text}</button>
        )
      })}
    </div>
  )
}

/** The line of a table behind which the rows that are fine are folded. They follow it, in the same columns. */
export function FoldRow({ cols, open, onToggle, children }: { cols: number; open: boolean; onToggle: () => void; children: ReactNode }) {
  return <tr className="fold-row"><td colSpan={cols}><button type="button" aria-expanded={open} onClick={onToggle}><span aria-hidden="true">{open ? '▾' : '▸'}</span>{children}</button></td></tr>
}

/** The rows of a table: what is open, and the line behind which the rest is. `fine`: what the rest is, "as wanted". */
export function StateRows<T>({ list, cols, fine, row }: {
  list: Pick<ReturnType<typeof useStateList<T, string>>, 'rows' | 'fine' | 'unfolded' | 'toggle'>; cols: number; fine: string; row: (r: T) => ReactNode
}) {
  return <>
    {list.rows.map(row)}
    {list.fine.length > 0 && <FoldRow cols={cols} open={list.unfolded} onToggle={list.toggle}>{list.fine.length} {fine}</FoldRow>}
    {list.unfolded && list.fine.map(row)}
  </>
}

/** A card with what needs nobody: closed, with its number. */
export function FoldCard({ id, title, note, children }: { id?: string; title: ReactNode; note?: ReactNode; children: ReactNode }) {
  return <section id={id} className="card"><details className="card-fold"><summary><h2>{title}</h2>{note != null && <span className="muted small">{note}</span>}</summary>{children}</details></section>
}
