import { useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { Badge, Card, Empty, ErrorBox, Led } from '../components/ui'
import { connectionLook, IconTile } from '../components/looks'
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

/** Connections to external applications Proxer manages over their API (DNS servers first). */
export default function Integrations() {
  const { canWrite } = useRole()
  const [rows, setRows] = useState(() => seen<{ integrations: IntegrationOut[] }>('/api/integrations')?.integrations ?? null)
  const [broken, setBroken] = useState(() => seen<{ broken: Record<string, string> }>('/api/integrations')?.broken ?? {})
  const [error, setError] = useState<string | null>(null)
  const [unread, setUnread] = useState<string | null>(null)  // the list: gone with the next answer, unlike what a click got
  const [flash] = useState(takeFlash)
  useEffect(() => {
    // the states move on by themselves: ask again while the page is looked at
    const load = () => api.integrations().then((r) => { setRows(r.integrations); setBroken(r.broken); setUnread(null) }).catch((e) => setUnread(e.message))
    load()
    const timer = window.setInterval(() => { if (!document.hidden) load() }, POLL_MS)
    return () => window.clearInterval(timer)
  }, [])
  const run = async (action: 'dns-check' | 'dns-apply' | 'proxy-check' | 'nas-check') => {
    setError(null)
    try { const job = await api.startJob(action); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  const dns = (rows ?? []).filter((i) => i.enabled && i.capabilities.includes('dns'))
  const storage = (rows ?? []).filter((i) => i.enabled && i.capabilities.includes('nas'))
  const proxies = (rows ?? []).filter((i) => i.enabled && i.capabilities.includes('proxy'))

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Connections</h1>
          <p className="muted">Applications Proxer works with over their API: <a href="#/dns">DNS servers</a>, <a href="#/proxy">reverse proxies</a>, a <a href="#/storage">NAS</a>, a <a href="#/backups">backup server</a>.</p>
        </div>
        {canWrite && (
          <div className="row gap wrap">
            {dns.length > 0 && <button title="Compare the records of every enabled DNS connection with what Proxer wants (changes nothing)" onClick={() => run('dns-check')}>Check DNS</button>}
            {proxies.length > 0 && <button title="Compare the proxy hosts of every enabled proxy connection with what Proxer wants (changes nothing)" onClick={() => run('proxy-check')}>Check proxies</button>}
            {storage.length > 0 && <button title="Compare the datasets and shares of every enabled NAS connection with what Proxer wants (changes nothing)" onClick={() => run('nas-check')}>Check NAS</button>}
            <button className="primary" onClick={() => go('/integrations/new')}>+ New connection</button>
          </div>
        )}
      </header>
      <ErrorBox error={error ?? unread} />
      {flash && <p className="warn" role="status">{flash}</p>}
      {Object.entries(broken).map(([file, why]) => <div key={file} className="error" role="alert"><code>{file}</code> does not load and is ignored: {why}</div>)}
      {rows && rows.length === 0 ? (
        <Empty title="No connection yet" action={canWrite ? <button className="primary" onClick={() => go('/integrations/new')}>+ New connection</button> : undefined}>
          Connect a DNS server (Pi-hole, AdGuard Home, Technitium, UniFi or Cloudflare) and Proxer creates and updates the DNS records of your machines; connect Nginx Proxy Manager and Proxer manages its proxy hosts and their certificates; connect TrueNAS to see its pools and disks and to manage datasets, volumes and shares.
        </Empty>
      ) : rows && (
        <Card>
          <table className="table fold">
              <thead><tr><th>Connection</th><th>Type</th><th>Address</th><th>As wanted</th><th>Asked</th></tr></thead>
              <tbody>
                {rows.map((i) => {
                  const st = connectionState(i)
                  return (
                    <tr key={i.id}>
                      <td>
                        <span className="row gap center"><IconTile look={connectionLook(i.capabilities)} size={14} /><Led tone={st.tone} label={st.text} /><a href={`#/integrations/${i.id}`}><strong>{i.name || i.id}</strong></a></span>
                        <div className="muted small integ-sub"><span className={st.tone === 'bad' || st.tone === 'warn' ? `${st.tone}-text` : undefined}>{st.text}</span>{st.why && <>. {st.why}</>}</div>
                        {i.enabled && i.alerts.map((a) => <div key={a.id ?? a.text} className="small integ-sub warn-text">Alert: {a.text}</div>)}
                        {i.enabled && i.alerts_error && <div className="small integ-sub warn-text">Its alerts could not be read: {i.alerts_error}</div>}
                      </td>
                      <td>{i.label}</td>
                      <td className="mono small token">{i.endpoint}</td>
                      <td title={compared(i) ? `compared ${when(compared(i))}` : undefined}>{i.capabilities.includes('dns') ? <DnsSummary counts={i.dns_counts} /> : i.capabilities.includes('proxy') ? <ProxySummary counts={i.proxy_counts} /> : i.capabilities.includes('nas') ? <NasSummary counts={i.nas_counts} /> : i.capabilities.includes('backup') ? <BackupSummary counts={i.pbs_counts} /> : '—'}</td>
                      <td className="small">{i.health && <span title={when(i.health.checked)}><span className="fold-word muted">asked </span>{ago(i.health.checked)}</span>}</td>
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
