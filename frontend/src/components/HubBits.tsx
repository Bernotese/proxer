import { HUB_STATES, diffLineClass } from '../hub'
import type { HubState } from '../types'
import { Badge } from './ui'

/** The state mark: "hub", "modified" or "own module"; `what` names an image's own state ("own image"). */
export function HubStateBadge({ state, what = 'module' }: { state: HubState; what?: 'module' | 'image' }) {
  const s = HUB_STATES[state]
  return <Badge tone={s.tone} title={what === 'image' ? s.title.replace('module', 'image') : s.title}>{state === 'own' ? `own ${what}` : s.label}</Badge>
}

/** "update 1.1.0": the hub has a newer version this Proxer can run. */
export function HubUpdateBadge({ version, href }: { version: string; href?: string }) {
  const title = `Version ${version} is in the hub`
  return href ? <a className="badge upd-avail" href={href} title={title}>update {version}</a>
    : <span className="badge upd-avail" title={title}>update {version}</span>
}

/** A unified diff: added lines green, removed lines red, on the console surface. */
export function DiffView({ diff }: { diff: string }) {
  const lines = diff.replace(/\n$/, '').split('\n')
  return <pre className="code diff"><code>{lines.map((l, i) => <span key={i} className={diffLineClass(l)}>{l}{'\n'}</span>)}</code></pre>
}
