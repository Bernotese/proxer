import { askedText, useDeletions } from '../deletions'
import { useRole } from '../me'
import { Led } from './ui'

type View = [path: string, label: string]

/** The sides of one page, as a switch in its head. Each has an address of its own. */
function Views({ label, views, at }: { label: string; views: View[]; at: string }) {
  if (views.length < 2) return null
  return (
    <nav className="segmented" aria-label={label}>
      {views.map(([path, text]) => <a key={path} href={`#/${path}`} className={path === at ? 'active' : undefined} aria-current={path === at ? 'page' : undefined}>{text}</a>)}
    </nav>
  )
}

/** The map, and the same as a list. */
export const MapViews = ({ at }: { at: 'map' | 'map/list' }) => <Views label="Views of the map" at={at} views={[['map', 'Map'], ['map/list', 'What runs where']]} />

/** What is used, and which plug measures what. */
export const EnergyViews = ({ at }: { at: 'energy' | 'energy/devices' }) => <Views label="Energy" at={at} views={[['energy', 'Consumption'], ['energy/devices', 'Plugs and price']]} />

/** What Proxer looks at by itself, and when anything starts by itself. */
export const CheckViews = ({ at }: { at: 'checks' | 'checks/schedules' }) => <Views label="Checks and schedules" at={at} views={[['checks', 'Checks'], ['checks/schedules', 'Schedules']]} />

/** What to roll out, what differs, and what tokens want to delete: the last only when one ever asked. `vm`: for one machine. */
export function RolloutViews({ at, vm }: { at: 'rollout' | 'drift' | 'deletions'; vm?: string }) {
  const rows = useDeletions()
  const one = vm ? `/${encodeURIComponent(vm)}` : ''
  const paths = { rollout: `rollout${one}`, drift: `rollout/~drift${one}`, deletions: 'rollout/~deletions' }
  const waiting = rows.filter((d) => d.status === 'waiting').length
  const views: View[] = [[paths.rollout, 'Rollout'], [paths.drift, 'Drift']]
  if (rows.length > 0 || at === 'deletions') views.push([paths.deletions, waiting ? `Deletions (${waiting})` : 'Deletions'])
  return <Views label="Rollout, drift and deletions" at={paths[at]} views={views} />
}

/** On the pages where machines are looked after: a token wants something deleted, and this person can decide. */
export function DeletionsWait() {
  const rows = useDeletions()
  const { limited } = useRole()
  const asked = limited ? null : askedText(rows)
  if (!asked) return null
  return (
    <p className="status-line wait-line" role="status"><Led tone="warn" /><span><strong>{asked.text}</strong> <span className="muted">{asked.detail}</span></span>
      <a className="btn-link" href="#/rollout/~deletions">Decide</a></p>
  )
}
