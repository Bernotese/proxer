import { fieldLabel, partsOfChange, shared, type Part } from '../changes'
import { TextDiff } from './DiffView'

/** What a setting is called; its name in the files is in the tooltip. */
export function FieldName({ field }: { field: string }) {
  return <span className="fd-name" title={field}>{fieldLabel(field)}</span>
}

/** A changed setting: old → new, or what was added to a list and removed from it. `field`: its name in the spec or on Proxmox. */
export default function FieldDiff({ field, from, to }: { field: string; from: unknown; to: unknown }) {
  return <span className="fd">{partsOfChange(field, from, to).map((p, i) => <PartView key={i} p={p} />)}</span>
}

function PartView({ p }: { p: Part }) {
  if (p.kind === 'text') return <TextDiff from={p.from} to={p.to} />
  if (p.kind === 'changed') {
    const [from, to] = shared(p.from, p.to)
    return <span className="fd-row">{p.name && <span className="fd-part">{p.name} </span>}<span className="fd-old">{from}</span> <span aria-hidden="true">→ </span><span className="sr-only">becomes </span><strong>{to}</strong></span>
  }
  if (p.kind === 'list') {
    return (
      <span className="fd-row">
        {p.removed.map((x, i) => <Entry key={`-${i}`} kind="removed">{x}</Entry>)}
        {p.added.map((x, i) => <Entry key={`+${i}`} kind="added">{x}</Entry>)}
        {p.note && <span>{p.note}</span>}
        {p.same > 0 && <span className="muted">{p.same} unchanged</span>}
      </span>
    )
  }
  return <span className="fd-row"><Entry kind={p.kind}>{p.kind}: {p.value}</Entry></span>
}

const Entry = ({ kind, children }: { kind: 'added' | 'removed'; children: React.ReactNode }) => (
  <span className={`fd-entry ${kind}`}><span aria-hidden="true">{kind === 'added' ? '+' : '−'} </span><span className="sr-only">{kind} </span>{children}</span>
)
