import { blocker, missing, useNeeds } from '../needs'
import type { Feature, Need } from '../types'
import DocsLink from './DocsLink'
import { Led } from './ui'

const lamp = (n: Need) => (n.state === 'ok' ? 'ok' : n.state === 'unknown' ? 'none' : n.required ? 'warn' : 'off')
const word = (n: Need) => (n.state === 'ok' ? 'there' : n.state === 'unknown' ? 'not known' : n.required ? 'missing' : 'optional, not set up')

/** What a function needs, each with its state and the way to set it up. */
export function NeedList({ needs }: { needs: Need[] }) {
  return (
    <ul className="need-list">
      {needs.map((n) => (
        <li key={n.text}>
          <Led tone={lamp(n)} label={word(n)} />
          <span>{n.text}{!n.required && n.state !== 'ok' && <span className="muted"> (optional)</span>}
            {n.detail && <span className="need-detail">{n.detail}</span>}</span>
          {n.state === 'missing' && n.href && n.href !== window.location.hash && <a className="need-go" href={n.href}>{n.action}</a>}
        </li>
      ))}
    </ul>
  )
}

/** Everything there is to know about a function: its needs, what happens without them, the notes, the guide. */
export function FeatureFacts({ f }: { f: Feature }) {
  return (
    <div className="need-facts">
      <div><h4>What it needs</h4><NeedList needs={f.needs} />{f.without && <p className="muted small">Without it: {f.without}</p>}</div>
      <div><h4>Good to know</h4><ul className="need-notes">{f.notes.map((n) => <li key={n}>{n}</li>)}</ul>
                <p className="small"><DocsLink href={f.doc} about={f.title} /></p></div>
    </div>
  )
}

/**
 * One line under the head of a page that opens to what its functions need and what to know before relying on them.
 * `warn`: also say it above, without a click, when a function is in use and something it needs is missing. A page
 * that shows this itself leaves it out. `after`: ask again when this changes, for what a run finds.
 */
export default function GoodToKnow({ ids, warn, after }: { ids: string[]; warn?: boolean; after?: unknown }) {
  const { features, error } = useNeeds(after)
  const mine = ids.map((id) => features?.find((f) => f.id === id)).filter((f) => f !== undefined)
  // an account limited to some machines does not get every function
  if (error || (features && !mine.length)) return null
  const open = new Set(mine.flatMap((f) => missing(f).map((n) => n.text))).size
  return (
    <>
      {warn && mine.filter((f) => f.state === 'missing').map((f) => {
        const n = blocker(f)!
        return (
          <div key={f.id} className="needs-module" role="note">
            <Led tone="warn" />
            <span className="grow"><strong>{f.title}</strong>: something is missing. {n.text}{n.detail && ` (${n.detail})`}. {f.without}</span>
            {n.href && <a className="small accent" href={n.href}>{n.action}</a>}
          </div>
        )
      })}
      <details className="good-to-know">
        <summary>Good to know{open > 0 && <span className="muted">, {open} {open === 1 ? 'thing' : 'things'} not set up</span>}</summary>
        {!features ? <p className="muted small" role="status">Loading…</p> : mine.map((f) => (
          <section key={f.id} aria-label={f.title}>{mine.length > 1 && <h3>{f.title}</h3>}<FeatureFacts f={f} /></section>
        ))}
      </details>
    </>
  )
}

/** In a dialog that backs up first: says so before the start when that backup cannot work. */
export function NoBackupPlace({ need }: { need: Need }) {
  return (
    <div className="needs-module" role="alert">
      <Led tone="warn" />
      <span className="grow">Backups are not ready{need.detail && ` (${need.detail})`}, so this update would stop before it changes anything. Set them up first, or take the tick away and update without a way back.</span>
      {need.href && <a className="small accent" href={need.href}>{need.action}</a>}
    </div>
  )
}
