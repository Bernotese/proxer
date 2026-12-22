import { memoryShares, type MachineItem } from '../pages/machineItems'
import type { NodeUsage } from '../pages/dashboardUtils'
import { fmtBytes } from './LiveStatus'
import { KIND_LOOK } from './looks'

/**
 * How the memory of a node is given out: one part per machine, filled while it runs. Two numbers, as they say different
 * things: what Proxer's machines may take at most, and what the node has free now. What the rest of the node uses (machines
 * Proxer does not manage, Proxmox, the ZFS cache) has a part of its own, or the bar would promise room that is not there.
 */
export function NodeMemory({ node, items }: { node?: NodeUsage; items: MachineItem[] }) {
  if (!node?.online || !node.maxmem) return null
  const shares = memoryShares(items, node.node)
  const given = shares.reduce((n, s) => n + s.bytes, 0)
  const own = items.reduce((n, m) => n + (m.node === node.node && m.st?.status === 'running' ? m.st.mem ?? 0 : 0), 0)
  const other = Math.max(0, node.mem - own)
  const whole = Math.max(given + other, node.maxmem)
  const text = `${fmtBytes(given)} of ${fmtBytes(node.maxmem)} memory given to Proxer's machines`
  return (
    <div className="mem">
      <p className="mem-text"><span className={given > node.maxmem ? 'warn-text' : undefined}>{text}</span>, everything else uses {fmtBytes(other)}, {fmtBytes(Math.max(0, node.maxmem - node.mem))} free right now</p>
      <div className="mem-bar" role="img" aria-label={`${text}: ${shares.map((s) => `${s.name} ${fmtBytes(s.bytes)}`).join(', ')}; everything else ${fmtBytes(other)}`}>
        {shares.map((s) => (
          <span key={s.name} className={`mem-part c-${KIND_LOOK[s.kind][1]}${s.running ? '' : ' off'}`} style={{ flexBasis: `${(s.bytes / whole) * 100}%` }}
            title={`${s.name}: ${fmtBytes(s.bytes)}${s.running ? '' : ', not running'}`}>{s.bytes / whole > 0.1 ? s.name : ''}</span>
        ))}
        {other / whole > 0.005 && <span className="mem-part other" style={{ flexBasis: `${(other / whole) * 100}%` }} title={`Everything else on ${node.node}: ${fmtBytes(other)} in use`}>{other / whole > 0.2 ? 'everything else' : ''}</span>}
      </div>
    </div>
  )
}
