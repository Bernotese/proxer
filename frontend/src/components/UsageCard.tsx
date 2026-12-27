import { useEffect, useState } from 'react'
import { api } from '../api'
import type { Usage, UsageKind, UsageRef } from '../types'
import { usageHref, usageLabel } from '../usage'
import { Card } from './ui'

/** What refers to a machine, module or job, and what it refers to. `skip`: kinds the page shows elsewhere.
 * `quiet`: no card at all while there is nothing to show. A changed `refresh` loads it again, for a page that stays open after a save. */
export default function UsageCard({ kind, id, title = 'References', skip = [], refresh, quiet }: { kind: UsageKind; id: string; title?: string; skip?: UsageRef['kind'][]; refresh?: unknown; quiet?: boolean }) {
  const [usage, setUsage] = useState<Usage | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let current = true
    api.usage(kind, id).then((u) => { if (current) { setUsage(u); setError(null) } }).catch((e) => { if (current) setError((e as Error).message) })
    return () => { current = false }
  }, [kind, id, refresh])
  const shown = (refs: UsageRef[]) => refs.filter((r) => !skip.includes(r.kind))
  if (quiet && !error && (!usage || !(shown(usage.used_by).length + shown(usage.uses).length))) return null
  return (
    <Card title={title}>
      {error ? <p className="muted small">{error}</p> : !usage ? <span className="skel skel-label" /> : (
        <div className="stack tight">
          <Refs title="Used by" refs={shown(usage.used_by)} none="Nothing refers to it." />
          <Refs title="Uses" refs={shown(usage.uses)} none="Nothing." />
        </div>
      )}
    </Card>
  )
}

function Refs({ title, refs, none }: { title: string; refs: UsageRef[]; none: string }) {
  return (
    <div>
      <h3 className="muted">{title}</h3>
      {!refs.length && <p className="muted small">{none}</p>}
      <div className="chips">
        {refs.map((r) => {
          const text = <>{usageLabel(r)}{r.how.length > 0 && <span className="muted"> · {r.how.join(', ')}</span>}</>
          // a secret that is not there or that this account may not see: the API does not say which
          return r.missing
            ? <span key={`${r.kind}/${r.id}`} className="chip conflict" title={r.kind === 'secret' ? 'There is no such secret, or you may not see it' : 'This reference leads nowhere'}>{text} · {r.kind === 'secret' ? 'not visible' : 'not found'}</span>
            : <a key={`${r.kind}/${r.id}`} className="chip" href={usageHref(r)}>{text}</a>
        })}
      </div>
    </div>
  )
}
