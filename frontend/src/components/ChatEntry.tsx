import { Fragment } from 'react'
import type { ChatCell, ChatEntry as Entry_, ChatTable } from '../types'
import { ChatCard } from './ChatCard'
import { Icon } from './icons'
import { ErrorBox } from './ui'

/** One thing that was said: a question, or an answer with its cards, lists and sections of the user guide. `next`: the card to settle first. */
export function ChatEntry({ e, readOnly, next, act }: { e: Entry_; readOnly: boolean; next?: string; act: Parameters<typeof ChatCard>[0]['act'] }) {
  if (e.role === 'user') return <p className="chat-you"><span className="sr-only">You: </span>{e.text}</p>
  if (e.role === 'error') return <ErrorBox error={e.text} />
  return (
    <div className="chat-answer">
      {e.text && <p>{e.text.split(/\*\*(.+?)\*\*/g).map((t, i) => i % 2 ? <strong key={i}>{t}</strong> : t)}</p>}
      {e.cards.map((c) => <ChatCard key={c.id} card={c} readOnly={readOnly} first={c.id === next} act={act} />)}
      {e.tables?.map((t) => <Table key={t.title} t={t} />)}
      {!!e.docs?.length && <section className="card chat-table">
        <header className="card-head"><h2>From the user guide</h2></header>
        {e.docs.map((d) => <div key={d.href} className="chat-doc"><a href={d.href} target="_blank" rel="noreferrer">{d.title} <Icon name="external" size={12} /></a><p className="muted small">{d.text}</p></div>)}
      </section>}
    </div>
  )
}

const Cell = ({ c }: { c: ChatCell }) => c === null ? null : typeof c === 'object' ? <a href={c.href}>{c.text}</a> : <>{c}</>

/** The list an answer is about, straight from Proxer: no number in it went through the model. */
function Table({ t }: { t: ChatTable }) {
  return (
    <section className="card chat-table">
      <header className="card-head"><h2>{t.href ? <a href={t.href}>{t.title}</a> : t.title}</h2></header>
      {t.rows.length > 0 && (t.columns.length === 0
        ? <dl className="facts">{t.rows.map((r, i) => <Fragment key={i}><dt><Cell c={r[0]} /></dt><dd><Cell c={r[1]} /></dd></Fragment>)}</dl>
        : <div className="table-wrap"><table className="table"><thead><tr>{t.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
          <tbody>{t.rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}><Cell c={c} /></td>)}</tr>)}</tbody></table></div>)}
      {t.note && <p className="muted small">{t.note}</p>}
    </section>
  )
}
