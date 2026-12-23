import { useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { Meter, fmtBytes } from '../components/LiveStatus'
import { Card, Led } from '../components/ui'
import { IconTile } from '../components/looks'
import { useRole } from '../me'
import type { NodesInfo, ProxmoxStorage } from '../types'
import ConnectionPage from './ConnectionPage'
import { connOf, useConnections } from './connections'
import NasSection, { NasOverviewPanel } from './IntegrationNas'

/** The storage machines use: the storages of Proxmox with their space, and every NAS with its state, datasets and shares. */
export default function Storage({ only }: { only?: string }) {
  const { canWrite } = useRole()
  const data = useConnections('nas')
  return (
    <ConnectionPage title="Storage" path="storage" only={only} data={data} kind="nas"
      intro="Where the disks of your machines are, and the datasets and shares on your NAS. A change on the NAS is saved first and reaches it with the next apply."
      empty={{ title: 'No NAS connected', text: 'Connect TrueNAS, and Proxer shows its state here and manages the datasets, volumes and shares your machines use.' }}
      help={{ check: 'Compare the datasets and shares on the NAS with what Proxer wants. Changes nothing.', apply: 'Create and update the datasets, volumes and shares; remove Proxer’s own shares that are no longer wanted (their files stay). Conflicts are left alone, data is never deleted.' }}
      before={only ? undefined : <ProxmoxStorages />}>
      {(d) => <div className="stack"><NasOverviewPanel id={d.id} said={d.status?.message} /><NasSection conn={connOf(d)} said={d.status?.message} canWrite={canWrite} onSaved={data.replace} /></div>}
    </ConnectionPage>
  )
}

const HOLDS: Record<string, string> = {
  images: 'VM disks', rootdir: 'container volumes', backup: 'backups', iso: 'ISO images', vztmpl: 'container templates', import: 'disk images to import', snippets: 'snippets',
}
const holds = (content?: string) => (content ?? '').split(',').filter(Boolean).map((c) => HOLDS[c] ?? c).join(', ')

/** The storages of the default node. How full they are decides whether another machine fits. */
function ProxmoxStorages() {
  const [info, setInfo] = useState(() => seen<NodesInfo>('/api/nodes'))
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.nodes().then(setInfo).catch((e) => setError((e as Error).message)) }, [])
  const problem = error ?? (info && !info.ok ? info.error ?? 'no answer' : null)
  const list = [...(info?.storages ?? [])].sort((a, b) => a.storage.localeCompare(b.storage))
  const node = list.find((s) => s.node)?.node
  return (
    <Card title={node ? `Proxmox storages on ${node}` : 'Proxmox storages'} className="store-card">
      {problem ? <p className="status-line warn-text"><Led tone="warn" />Proxmox unavailable: {problem}</p>
        : !info ? <p className="muted" role="status">Reading Proxmox…</p>
          : list.length === 0 ? <p className="muted">Proxmox shows Proxer no storage.</p>
            : <ul className="store-list">{list.map((s) => <StorageRow key={s.storage} s={s} />)}</ul>}
    </Card>
  )
}

function StorageRow({ s }: { s: ProxmoxStorage }) {
  const away = !!s.status && s.status !== 'available'
  const pct = s.maxdisk ? Math.round(((s.disk ?? 0) / s.maxdisk) * 100) : null
  return (
    <li>
      <Led tone={away ? 'bad' : 'ok'} label={away ? 'not reachable' : 'reachable'} />
      <IconTile look={[/images|rootdir/.test(s.content ?? '') ? 'disc' : 'folder', 'coral']} size={14} /><div className="store-name"><strong>{s.storage}</strong>{s.plugintype && <span className="muted small"> {s.plugintype}{s.shared ? ', shared' : ''}</span>}<div className="muted small">{holds(s.content) || 'holds nothing'}</div></div>
      {away ? <span className="bad-text small">not reachable</span>
        : pct == null ? <span className="muted small">size unknown</span>
          : <Meter label={`${fmtBytes(s.maxdisk! - (s.disk ?? 0))} free`} value={pct} text={`${fmtBytes(s.disk ?? 0)} of ${fmtBytes(s.maxdisk!)}`} title={`${s.storage}: ${pct}% used`} />}
    </li>
  )
}
