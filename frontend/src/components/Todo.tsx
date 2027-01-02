import type { ReactNode } from 'react'
import type { Todo } from '../todo'

/** What there is to do, each a link to where it is done (src/todo.ts). `empty`: a cell that says so when there is nothing. */
export default function TodoList({ items, empty }: { items: Todo[]; empty?: boolean }) {
  if (!items.length) return empty ? <NoValue why="Nothing to do, as far as the last checks know">nothing</NoValue> : null
  return <span className="chips todo">{items.map((t) => <a key={t.key} className={`badge ${t.tone}`} href={t.href} title={t.title}>{t.text}</a>)}</span>
}

/** In place of an empty cell: whether something does not apply, is missing or is not known. `why` says more. */
export const NoValue = ({ children, why }: { children: ReactNode; why?: string }) => <span className="no-value" title={why}>{children}</span>
