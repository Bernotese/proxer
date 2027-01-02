import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { AlikeRows } from '../components/AlikeRows'
import { Icon } from '../components/icons'
import { AUDIT_LOOK, IconTile } from '../components/looks'
import { Badge, Card, Empty, ErrorBox } from '../components/ui'
import type { AuditArea, AuditEntry, AuditPage, AuditVia } from '../types'
import { alike, byDay } from './runList'

const AREA: Record<AuditArea, string> = {
  run: 'Runs', machine: 'Machines', app: 'Apps', module: 'Modules', image: 'Images', job: 'Jobs', network: 'Network', connection: 'Connections', secret: 'Secrets', backup: 'Backups',
  settings: 'Settings', account: 'Accounts and tokens', login: 'Logins',
}
const VIA: Record<AuditVia, string> = { ui: 'web UI', chat: 'chat', api: 'API', mcp: 'MCP', cli: '', hook: '', schedule: '', system: '' }
const NOBODY: Record<string, string> = { scheduler: 'schedule', hook: 'trigger token', cli: 'command line', system: 'Proxer', unknown: 'unknown account' }
const OUTCOME = { refused: 'warn', failed: 'bad', running: 'busy', cancelled: 'warn', waiting: 'warn', unknown: 'warn' } as const

/** Who it was, in words: "user:ada" is ada, "token:ci" is token ci. */
const who = (actor: string) => {
  const [kind, name] = [actor.split(':')[0], actor.slice(actor.indexOf(':') + 1)]
  return kind === 'user' ? name : NOBODY[actor] ?? `${kind} ${name}`
}

const fromWhere = (e: AuditEntry) => [who(e.actor), VIA[e.via], e.detail].filter(Boolean).join(', ')
/** The same done by the same person in the same way. What did not simply work is never in a group. */
const sameEntry = (e: AuditEntry) => (e.outcome === 'ok' ? [e.area, e.what, fromWhere(e), e.client].join('|') : null)

/** Who changed or started what (admins). The server filters, so a search reaches the whole log and not only what is loaded. */
export default function Audit() {
  const [data, setData] = useState<AuditPage | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [q, setQ] = useState('')
  const [actor, setActor] = useState('')
  const [area, setArea] = useState<AuditArea | ''>('')
  const [loading, setLoading] = useState(false)
  const [current, setCurrent] = useState(false)  // what is shown answers the filter that is set
  const asked = useRef(0)  // an answer to a filter that has changed since is dropped

  useEffect(() => {
    const mine = ++asked.current
    setCurrent(false)
    const wait = setTimeout(() => {
      api.audit({ q, actor, area }).then((r) => { if (mine === asked.current) { setData(r); setCurrent(true); setError(null) } }).catch((e) => { if (mine === asked.current) setError((e as Error).message) })
    }, q ? 300 : 0)
    return () => clearTimeout(wait)
  }, [q, actor, area])

  const older = async () => {
    if (!data || loading || !current) return
    const mine = asked.current
    setLoading(true)
    try {
      const r = await api.audit({ q, actor, area, before: data.entries[data.entries.length - 1]?.id })
      if (mine === asked.current) { setData({ entries: [...data.entries, ...r.entries], more: r.more, actors: r.actors }); setError(null) }
    } catch (e) { if (mine === asked.current) setError((e as Error).message) } finally { setLoading(false) }
  }

  const filtered = !!(q || actor || area)
  return (
    <>
      <ErrorBox error={error} />
      {(filtered || !!data?.entries.length) && (
        <div className="toolbar audit-tools">
          <select aria-label="Who" value={actor} onChange={(e) => setActor(e.target.value)}>
            <option value="">Everybody</option>
            {(data?.actors ?? []).map((a) => <option key={a} value={a}>{who(a)}</option>)}
          </select>
          <select aria-label="About" value={area} onChange={(e) => setArea(e.target.value as AuditArea | '')}>
            <option value="">Everything</option>
            {(Object.keys(AREA) as AuditArea[]).map((a) => <option key={a} value={a}>{AREA[a]}</option>)}
          </select>
          <input className="search" type="search" aria-label="Search the audit log" placeholder="Search action, name, person" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
      )}
      {data?.entries.length === 0 && (filtered
        ? <p className="muted" role="status">No entry matches.</p>
        : <Card><Empty title="Nothing recorded yet">The next change, login or run is the first entry.</Empty></Card>)}
      {byDay(data?.entries ?? [], (e) => e.t).map(([day, list]) => (
        <section key={day} className="run-day" aria-label={day}>
          <h2>{day}</h2>
          <ul className="run-list">{alike(list, q ? () => null : sameEntry).map((g) => (g.length === 1 ? <Row key={g[0].id} e={g[0]} /> : (
            <AlikeRows key={g[g.length - 1].id} look={AUDIT_LOOK[g[0].area] ?? AUDIT_LOOK.settings} title={g[0].what} names={[...new Set(g.flatMap((e) => e.target ? [e.target] : []))]} by={fromWhere(g[0])}
              from={g[g.length - 1].t} to={g[0].t} n={g.length} word="time">{g.map((e) => <Row key={e.id} e={e} />)}</AlikeRows>)))}</ul>
        </section>
      ))}
      {data?.more && <button onClick={older} aria-disabled={loading || !current}><Icon name="down" />{loading ? 'Loading…' : 'Show older entries'}</button>}
    </>
  )
}

function Row({ e }: { e: AuditEntry }) {
  const at = new Date(e.t * 1000)
  const from = fromWhere(e)
  return (
    <li className="audit-row">
      <span className="run-time" title={at.toLocaleString()}>{at.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}</span>
      <IconTile look={AUDIT_LOOK[e.area] ?? AUDIT_LOOK.settings} size={14} />
      <span className="run-what">
        <strong title={e.names?.join(', ')}>{e.what} {e.target}</strong>
        <span className="muted small" title={e.client ? `From ${e.client}` : undefined}>{from}</span>
      </span>
      <span className="run-state">{e.outcome !== 'ok' && <Badge tone={OUTCOME[e.outcome]}>{e.outcome}</Badge>}</span>
      <span className="audit-links">
        {e.run && <a href={`#/jobs/${e.run}`}>Open run</a>}
        {e.commits?.map((c) => <a key={c} href={`#/history/${c}`} title="Show what changed" aria-label={`Commit ${c.slice(0, 7)}`}><code>{c.slice(0, 7)}</code></a>)}
      </span>
    </li>
  )
}
