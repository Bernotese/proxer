import { useState, type ReactNode } from 'react'
import { plural } from '../hub'
import { IconTile, type Look } from './looks'

const clock = (t: number) => new Date(t * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })

/** "web01, db01, git01 and 17 more" */
const some = (names: string[]) => (names.length > 4 ? `${names.slice(0, 3).join(', ')} and ${names.length - 3} more` : names.join(', '))

/** Entries of a log that say the same about several things, as one line that opens. `from`, `to`: the first and the last moment. */
export function AlikeRows({ look, title, names, by, from, to, n, word, state, children }: {
  look: Look; title: string; names: string[]; by: string; from: number; to: number; n: number; word: string; state?: ReactNode; children: ReactNode
}) {
  const [open, setOpen] = useState(false)
  const [first, last] = [clock(from), clock(to)]
  return (
    <li>
      <div>
        <button type="button" className="run-group" aria-expanded={open} onClick={() => setOpen(!open)}>
          <span className="run-time">{first === last ? last : `${first}–${last}`}</span>
          <IconTile look={look} size={14} />
          <span className="run-what"><strong>{title}</strong><span className="muted small">{[some(names), by].filter(Boolean).join(' · ')}</span></span>
          <span className="run-state">{state}</span>
          <span className="run-took">{plural(n, word)} <span aria-hidden="true">{open ? '▴' : '▾'}</span></span>
        </button>
        {open && <ul className="run-list">{children}</ul>}
      </div>
    </li>
  )
}
