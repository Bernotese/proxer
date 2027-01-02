import { useState } from 'react'

/** From this many rows on, those that are fine are folded. Fewer are read faster than unfolded. */
const MANY = 3

/**
 * The rows of a list by what is to be done: `rows` are in sight, `fine` are folded with their number. While nothing is open, or
 * only few rows are fine, all are in sight. A filter shows one state, and ends by itself when no row has it any more.
 */
export function useStateList<T, S extends string>(rows: T[], state: (row: T) => S, isFine: (state: S) => boolean) {
  const [wanted, setFilter] = useState<S | null>(null)
  const [unfolded, setUnfolded] = useState(false)
  const filter = wanted !== null && rows.some((r) => state(r) === wanted) ? wanted : null
  const of = (s: S) => rows.filter((r) => state(r) === s)
  const fine = filter ? [] : rows.filter((r) => isFine(state(r)))
  const folds = fine.length > MANY && fine.length < rows.length
  return {
    filter, setFilter, unfolded, count: (s: S) => of(s).length,
    rows: filter ? of(filter) : folds ? rows.filter((r) => !isFine(state(r))) : rows,
    fine: folds ? fine : [],
    toggle: () => setUnfolded((v) => !v),
  }
}
