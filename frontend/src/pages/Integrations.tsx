import { useEffect, useState, type ReactNode } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import DocsLink from '../components/DocsLink'
import { Icon } from '../components/icons'
import { Badge, Card, Empty, ErrorBox, Led } from '../components/ui'
import { connectionLook, IconTile } from '../components/looks'
import { plural } from '../hub'
import { go, takeFlash } from '../router'
import { useRole } from '../me'
import type { DnsCounts, IntegrationOut, PbsCounts } from '../types'
import { NasSummary } from './IntegrationNas'
import { ProxySummary } from './IntegrationProxy'
import { connectionState } from './connections'
import { ago, when } from './jobUtils'

/** "12 ok · 2 missing · 1 conflict": the counts of the last DNS check as badges. */
export function DnsSummary({ counts }: { counts: DnsCounts | null }) {
  if (!counts) return <span className="muted small">no check yet</span>
  return (
    <span className="row gap wrap center">
      <Badge tone="ok">{counts.ok} ok</Badge>
      {counts.create > 0 && <Badge tone="warn">{counts.create} missing</Badge>}
      {counts.update > 0 && <Badge tone="drift">{counts.update} different</Badge>}
      {counts.conflict > 0 && <Badge tone="bad">{counts.conflict} conflict{counts.conflict > 1 ? 's' : ''}</Badge>}
      {counts.delete > 0 && <Badge tone="warn">{counts.delete} to remove</Badge>}
    </span>
  )
}

function BackupSummary({ counts }: { counts: PbsCounts | null }) {
  if (!counts) return <span className="muted small">no check yet</span>
  const open = counts.create + counts.update
  return (
    <span className="row gap wrap center">
      <Badge tone="ok">{counts.ok} ok</Badge>
      {open > 0 && <Badge tone="drift">{open} different</Badge>}
      {counts.conflict > 0 && <Badge tone="bad">{counts.conflict} conflict{counts.conflict > 1 ? 's' : ''}</Badge>}
    </span>
  )
}

/** When it was compared last with what is wanted on it. */
const compared = (i: IntegrationOut) => i.dns_checked ?? i.proxy_checked ?? i.nas_checked ?? i.pbs_checked
const POLL_MS = 30000
const URL = '/api/integrations?uses=true'
type Answer = { integrations: IntegrationOut[]; broken: Record<string, string> }

/** Names with their links, the first few of them; the rest is a number. */
function Named({ what, rows, href }: { what: string; rows: { id: string; name: string }[]; href: string }) {
  if (!rows.length) return null
  return <li>{what}{rows.length > 1 ? 's' : ''}{' '}
    {rows.slice(0, 3).map((r, i) => <span key={r.id}>{i > 0 && ', '}<a href={`${href}${encodeURIComponent(r.id)}`}>{r.name}</a></span>)}
    {rows.length > 3 && <span className="muted" title={rows.slice(3).map((r) => r.name).join(', ')}> and {rows.length - 3} more</span>}</li>
}

/** What hangs on a service, and the page where it is worked with. */
function Depends({ i }: { i: IntegrationOut }) {
  const u = i.uses, id = encodeURIComponent(i.id), can = (c: string) => i.capabilities.includes(c as never)
  // nothing is wanted of a service that is switched off, and settings that do not load say nothing: a zero would read as "nobody uses it"
  const n = (count: number | undefined, one: string) => i.enabled && u && !u.unread ? plural(count ?? 0, one) : `${one}s`
  const page: ReactNode = can('dns') ? <a href={`#/dns/${id}`}>{n(u?.dns, 'DNS record')}</a> : can('proxy') ? <a href={`#/proxy/${id}`}>{n(u?.proxy, 'proxy host')}</a>
    : can('nas') ? <a href={`#/storage/${id}`}>{n(u?.nas, 'folder')}</a> : can('backup') ? <a href="#/backups">Machine backups</a>
    : can('apps') && i.deployed ? <a href={`#/integrations/${id}`}>{plural(i.deployed.items.length, 'app')} on it</a> : can('energy') ? <a href="#/energy">{n(u?.meters, 'plug')}</a> : null
  return (
    <ul className="depends small">
      {page && <li>{page}{!!u?.machines.length && !can('backup') && <span className="muted" title={u.machines.join(', ')}> for {plural(u.machines.length, 'machine')}</span>}</li>}
      {u?.unread && <li className="warn-text">How many is not known: {u.unread}</li>}
      {!u && <li className="muted">What depends on it could not be worked out.</li>}
      {u?.backups && <li><a href="#/backups">Proxer's own backups</a></li>}
      {u && <><Named what="app" rows={u.apps} href="#/apps/" /><Named what="certificate" rows={u.certificates} href="#/certificates/" /><Named what="job" rows={u.jobs} href="#/jobs/def/" /></>}
    </ul>
  )
}

/** Every external service: does it answer, what depends on it, and is it as wanted. */
export default function Integrations() {
  const { canWrite } = useRole()
  const [rows, setRows] = useState(() => seen<Answer>(URL)?.integrations ?? null)
  const [broken, setBroken] = useState(() => seen<Answer>(URL)?.broken ?? {})
  const [error, setError] = useState<string | null>(null)
  const [unread, setUnread] = useState<string | null>(null)  // the list: gone with the next answer, unlike what a click got
  const [flash] = useState(takeFlash)
  useEffect(() => {
    // the states move on by themselves: ask again while the page is looked at
    const load = () => api.integrationUses().then((r) => { setRows(r.integrations); setBroken(r.broken); setUnread(null) }).catch((e) => setUnread(e.message))
    load()
    const timer = window.setInterval(() => { if (!document.hidden) load() }, POLL_MS)
    return () => window.clearInterval(timer)
  }, [])
  const run = async (action: 'dns-check' | 'proxy-check' | 'nas-check') => {
    setError(null)
    try { const job = await api.startJob(action); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  const on = (rows ?? []).filter((i) => i.enabled), able = (c: string) => on.some((i) => i.capabilities.includes(c as never))
  const states = on.map(connectionState)
  const count = (tone: string) => states.filter((s) => s.tone === tone).length
  const alerts = on.reduce((n, i) => n + i.alerts.length, 0)
  const connect = <button className="primary" onClick={() => go('/integrations/new')}><Icon name="plus" />Connect a service</button>

  return (
    <>
      <header className="page-head">
        <div>
          <h1>External services</h1>
          {rows && rows.length > 0 ? <div className="page-facts" role="status">
            {count('ok') > 0 && <span className="fact"><Led tone="ok" /><strong>{count('ok')}</strong> reachable</span>}
            {count('bad') > 0 && <span className="fact"><Led tone="bad" /><strong>{count('bad')}</strong> with a problem</span>}
            {count('warn') > 0 && <span className="fact"><Led tone="warn" /><strong>{count('warn')}</strong> asked again</span>}
            {count('none') > 0 && <span className="fact"><Led tone="none" /><strong>{count('none')}</strong> not known</span>}
            {alerts > 0 && <span className="fact"><Led tone="warn" /><strong>{alerts}</strong> {alerts > 1 ? 'alerts' : 'alert'}</span>}
          </div> : <p className="muted">DNS server, reverse proxy, NAS, backup server. <DocsLink to="services" /></p>}
        </div>
        {canWrite && (
          <div className="row gap wrap">
            {able('dns') && <button title="Compare the records of every enabled DNS server with what Proxer wants (changes nothing)" onClick={() => run('dns-check')}>Check DNS</button>}
            {able('proxy') && <button title="Compare the proxy hosts of every enabled reverse proxy with what Proxer wants (changes nothing)" onClick={() => run('proxy-check')}>Check proxies</button>}
            {able('nas') && <button title="Compare the datasets and shares of every enabled NAS with what Proxer wants (changes nothing)" onClick={() => run('nas-check')}>Check NAS</button>}
            {rows && rows.length > 0 && connect}
          </div>
        )}
      </header>
      <ErrorBox error={error ?? unread} />
      {flash && <p className="warn" role="status">{flash}</p>}
      {Object.entries(broken).map(([file, why]) => <div key={file} className="error" role="alert"><code>{file}</code> does not load and is ignored: {why}</div>)}
      {rows && rows.length === 0 ? (
        <Card><Empty title="No external service yet" action={canWrite ? connect : undefined}>
          Connect what runs in your network already. Proxer says when it stops answering, and can keep DNS records, proxy hosts and shares on it.
        </Empty></Card>
      ) : rows && (
        <Card>
          <table className="table fold services">
            <thead><tr><th>Service</th><th>Address</th><th>What depends on it</th><th>As wanted</th><th>Asked</th></tr></thead>
            <tbody>
              {rows.map((i) => {
                const st = connectionState(i)
                return (
                  <tr key={i.id}>
                    <td>
                      <span className="row gap center"><IconTile look={connectionLook(i.capabilities)} size={14} /><Led tone={st.tone} label={st.text} /><a href={`#/integrations/${encodeURIComponent(i.id)}`}><strong>{i.name || i.id}</strong></a></span>
                      <div className="muted small integ-sub"><span className={st.tone === 'bad' || st.tone === 'warn' ? `${st.tone}-text` : undefined}>{st.text}</span>{st.why && <>. {st.why}</>}</div>
                      {i.enabled && i.alerts.map((a) => <div key={a.id ?? a.text} className="small integ-sub warn-text">Alert: {a.text}</div>)}
                      {i.enabled && i.alerts_error && <div className="small integ-sub warn-text">Its alerts could not be read: {i.alerts_error}</div>}
                    </td>
                    <td>{i.label}{i.deployed && ` ${i.deployed.version}`}<div className="mono small muted token">{i.endpoint.replace(/^(https?|tcp):\/\//, '')}</div></td>
                    <td><Depends i={i} /></td>
                    <td title={compared(i) ? `compared ${when(compared(i))}` : undefined}>{i.capabilities.includes('dns') ? <DnsSummary counts={i.dns_counts} /> : i.capabilities.includes('proxy') ? <ProxySummary counts={i.proxy_counts} /> : i.capabilities.includes('nas') ? <NasSummary counts={i.nas_counts} /> : i.capabilities.includes('backup') ? <BackupSummary counts={i.pbs_counts} /> : i.capabilities.includes('watch') || i.capabilities.includes('apps') ? <span className="muted small">only watched</span> : i.capabilities.includes('energy') ? <span className="muted small">only read</span> : '—'}</td>
                    <td className="small nowrap">{i.health && <span title={when(i.health.checked)}><span className="fold-word muted">asked </span>{ago(i.health.checked)}</span>}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </Card>
      )}
    </>
  )
}
