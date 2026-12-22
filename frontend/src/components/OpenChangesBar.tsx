import { useOpenChanges, machineText } from '../openChanges'
import { useRole } from '../me'
import { go } from '../router'
import { Icon } from './icons'

const SHOWN = 3

/** On top of every page while something is saved but not rolled out: how much, what, and the way to the rollout. The
 *  rollout page itself shows all of it, read live, so the bar stays away there. */
export default function OpenChangesBar({ route }: { route: string[] }) {
  const open = useOpenChanges()
  const { writes } = useRole()
  if (!open?.count || route[0] === 'rollout') return null
  const list = open.machines.length > SHOWN + 1 ? open.machines.slice(0, SHOWN) : open.machines
  const rest = open.machines.length - list.length
  // One machine: its own rollout. One that left the spec has none, only the rollout of all shows it.
  const only = open.machines.length === 1 && open.machines[0].kind !== 'removed' ? open.machines[0].name : null
  return (
    <section className="open-changes" aria-label="Changes not rolled out">
      <div className="open-changes-text">
        <strong role="status">{open.count} {open.count === 1 ? 'change' : 'changes'} not rolled out</strong>
        {/* a phone has no room for the list of several machines: their number instead */}
        {open.machines.length > 1 && <span className="open-changes-short muted small">on {open.machines.length} machines</span>}
        <ul className={open.machines.length > 1 ? 'many' : undefined}>
          {list.map((m) => <li key={m.name}><span className="open-changes-name">{m.name}</span> {machineText(m)}</li>)}
          {rest > 0 && <li>and {rest} more machines</li>}
        </ul>
      </div>
      <button className="primary" title="Open the plan for Proxmox and the modules for the guests. Opening it changes nothing."
        onClick={() => go(only ? `/rollout/${encodeURIComponent(only)}` : '/rollout')}>
        <Icon name="play" />{writes ? 'Review and roll out' : 'Review'}
      </button>
    </section>
  )
}
