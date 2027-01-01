import { memoryShares, type MachineItem } from '../pages/machineItems'
import type { NodeUsage } from '../pages/dashboardUtils'
import { fmtBytes } from './LiveStatus'
import { KIND_LOOK } from './looks'

const OTHER = 'Proxmox itself, the ZFS cache, machines Proxer does not manage, and memory a VM has freed but the node still holds'

/**
 * What the memory of a node is used for right now: one part per running machine, one for everything else on the node
 * and one for what is free. Every part is a measured use, so together they are the node. What the machines may take at
 * most is another kind of number and stands in the text only: in the bar it would make a node with room look full.
 */
export function NodeMemory({ node, items }: { node?: NodeUsage; items: MachineItem[] }) {
  if (!node?.online || !node.maxmem) return null
  const shares = memoryShares(items, node.node)
  const most = shares.reduce((n, s) => n + s.max, 0)
  const running = shares.filter((s) => s.used > 0)
  const own = running.reduce((n, s) => n + s.used, 0)
  const other = Math.max(0, node.mem - own)
  const free = Math.max(0, node.maxmem - node.mem)
  // machines that share memory can report more together than the node has in use
  const whole = own + other + free
  const width = (bytes: number) => ({ flexBasis: `${(bytes / whole) * 100}%` })
  const text = `${fmtBytes(free)} of ${fmtBytes(node.maxmem)} memory free`
  return (
    <div className="mem">
      <p className="mem-text">{text}. Proxer's machines use {fmtBytes(own)} and may take <span className={most > node.maxmem ? 'warn-text' : undefined}>up to {fmtBytes(most)}</span>, <span title={OTHER}>everything else uses {fmtBytes(other)}</span>.</p>
      <div className="mem-bar" role="img" aria-label={`${text}. In use: ${[...running.map((s) => `${s.name} ${fmtBytes(s.used)}`), `everything else ${fmtBytes(other)}`].join(', ')}`}>
        {running.map((s) => (
          <span key={s.name} className={`mem-part c-${KIND_LOOK[s.kind][1]}`} style={width(s.used)}
            title={`${s.name}: uses ${fmtBytes(s.used)} of ${fmtBytes(s.max)}`}>{s.used / whole > 0.1 ? s.name : ''}</span>
        ))}
        {other / whole > 0.005 && <span className="mem-part other" style={width(other)} title={`Everything else on ${node.node} uses ${fmtBytes(other)}: ${OTHER}`}>{other / whole > 0.2 ? 'everything else' : ''}</span>}
        {free / whole > 0.005 && <span className="mem-part free" style={width(free)} title={`Free on ${node.node}: ${fmtBytes(free)}`}>{free / whole > 0.1 ? 'free' : ''}</span>}
      </div>
    </div>
  )
}
