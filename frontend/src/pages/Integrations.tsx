import { useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { Badge, Card, Empty, ErrorBox, Led, type Tone } from '../components/ui'
import { connectionLook, IconTile } from '../components/looks'
import { go, takeFlash } from '../router'
import { useRole } from '../me'
import type { DnsCounts, IntegrationOut, PbsCounts } from '../types'
import { NasSummary } from './IntegrationNas'
import { ProxySummary } from './IntegrationProxy'
import { when } from './jobUtils'

/** The lamp of a connection: off when disabled, dashed while never checked, else the last check or test. */
export function connectionState(i: Pick<IntegrationOut, 'enabled' | 'status'>): { tone: Tone | 'none'; text: string } {
  if (!i.enabled) return { tone: 'off', text: 'disabled' }
  if (!i.status) return { tone: 'none', text: 'not checked yet' }
  return i.status.ok ? { tone: 'ok', text: 'reachable' } : { tone: 'bad', text: 'error' }
}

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

/** Connections to external applications Proxer manages over their API (DNS servers first). */
export default function Integrations() {
  const { canWrite } = useRole()
  const [rows, setRows] = useState(() => seen<{ integrations: IntegrationOut[] }>('/api/integrations')?.integrations ?? null)
  const [broken, setBroken] = useState(() => seen<{ broken: Record<string, string> }>('/api/integrations')?.broken ?? {})
  const [error, setError] = useState<string | null>(null)
  const [flash] = useState(takeFlash)
  useEffect(() => {
    api.integrations().then((r) => { setRows(r.integrations); setBroken(r.broken) }).catch((e) => setError(e.message))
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
          <p className="muted">Applications Proxer manages over their API. A connection names the endpoint and a secret with the credentials; DNS connections keep the <a href="#/dns">records</a> of your machines up to date, a proxy connection (Nginx Proxy Manager) its <a href="#/proxy">proxy hosts</a> and certificates, a NAS connection (TrueNAS) <a href="#/storage">datasets and shares</a>, a backup connection (Proxmox Backup Server) the retention and verification of your <a href="#/backups">backups</a>.</p>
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
      <ErrorBox error={error} />
      {flash && <p className="warn" role="status">{flash}</p>}
      {Object.entries(broken).map(([file, why]) => <div key={file} className="error" role="alert"><code>{file}</code> does not load and is ignored: {why}</div>)}
      {rows && rows.length === 0 ? (
        <Empty title="No connection yet" action={canWrite ? <button className="primary" onClick={() => go('/integrations/new')}>+ New connection</button> : undefined}>
          Connect a DNS server (Pi-hole, AdGuard Home, Technitium, UniFi or Cloudflare) and Proxer creates and updates the DNS records of your machines; connect Nginx Proxy Manager and Proxer manages its proxy hosts and their certificates; connect TrueNAS to see its pools and disks and to manage datasets, volumes and shares.
        </Empty>
      ) : rows && (
        <Card>
          <table className="table fold">
              <thead><tr><th>Connection</th><th>Type</th><th>Endpoint</th><th>Last check</th><th>Checked</th></tr></thead>
              <tbody>
                {rows.map((i) => {
                  const st = connectionState(i)
                  return (
                    <tr key={i.id}>
                      <td>
                        <span className="row gap center"><IconTile look={connectionLook(i.capabilities)} size={14} /><Led tone={st.tone} label={st.text} /><a href={`#/integrations/${i.id}`}><strong>{i.name || i.id}</strong></a></span>
                        <div className="muted small integ-sub">{i.status && !i.status.ok ? <span className="bad-text">{i.status.message}</span> : st.text}</div>
                      </td>
                      <td>{i.label}</td>
                      <td className="mono small token">{i.endpoint}</td>
                      <td>{i.capabilities.includes('dns') ? <DnsSummary counts={i.dns_counts} /> : i.capabilities.includes('proxy') ? <ProxySummary counts={i.proxy_counts} /> : i.capabilities.includes('nas') ? <NasSummary counts={i.nas_counts} /> : i.capabilities.includes('backup') ? <BackupSummary counts={i.pbs_counts} /> : '—'}</td>
                      <td className="small">{i.status && <><span className="fold-word muted">checked </span>{when(i.status.checked)}</>}</td>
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
