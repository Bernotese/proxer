import type { Change } from '../types'
import FieldDiff, { FieldName } from './FieldDiff'
import { Badge } from './ui'

const KIND_TONE: Record<string, 'ok' | 'bad' | 'busy' | 'neutral'> = {
  create: 'ok', update: 'busy', resize: 'busy', start: 'ok', stop: 'busy', replace: 'bad', destroy: 'bad', error: 'bad', missing: 'bad', unmanaged: 'neutral',
}

/** The list of typed changes a plan (or a drift check) found. */
export default function PlanTable({ changes, empty = 'Nothing to change.' }: { changes: Change[]; empty?: string }) {
  if (!changes.length) return <p className="muted">{empty}</p>
  return (
    <div className="table-wrap"><table className="table">
      <thead><tr><th>Change</th><th>Machine</th><th>Field</th><th>Now → wanted</th><th>Note</th></tr></thead>
      <tbody>
        {changes.map((c, i) => (
          <tr key={i}>
            <td><Badge tone={KIND_TONE[c.kind] ?? 'neutral'}>{c.kind}</Badge>{c.status && <span className="muted small"> {c.status}</span>}</td>
            <td><code>{c.vm}</code>{c.vmid ? <span className="muted small"> #{c.vmid}</span> : null}</td>
            <td>{c.field && <FieldName field={c.spec_field ?? c.field} />}</td>
            <td className="small">{c.field && <FieldDiff field={c.spec_field ?? c.field} from={c.current} to={c.desired} />}</td>
            <td className="muted small">{c.note}</td>
          </tr>
        ))}
      </tbody>
    </table></div>
  )
}
