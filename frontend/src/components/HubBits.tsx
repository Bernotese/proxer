import { HUB_STATES } from '../hub'
import type { HubState } from '../types'
import { Badge } from './ui'

/** The state mark: "hub", "modified" or "own module"; `what` names an image's own state ("own image"). */
export function HubStateBadge({ state, what = 'module' }: { state: HubState; what?: 'module' | 'image' }) {
  const s = HUB_STATES[state]
  return <Badge tone={s.tone} title={s.title.replace('module', what)}>{state === 'own' ? `own ${what}` : s.label}</Badge>
}

/** "update 1.1.0": the hub has a newer version this Proxer can run. */
export function HubUpdateBadge({ version, href }: { version: string; href?: string }) {
  const title = `Version ${version} is in the hub`
  return href ? <a className="badge upd-avail" href={href} title={title}>update {version}</a>
    : <span className="badge upd-avail" title={title}>update {version}</span>
}
