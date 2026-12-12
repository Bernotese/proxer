import { useEffect, useState } from 'react'
import { api } from '../api'
import { Badge, Card, ErrorBox } from '../components/ui'
import RunButtons from '../components/RunButtons'
import { MiniUsage, StateBadge, useLiveStatus } from '../components/LiveStatus'
import { go } from '../router'
import type { CatalogApp, VMOut } from '../types'

export default function VmList() {
  const [vms, setVms] = useState<VMOut[] | null>(null)
  const [catalog, setCatalog] = useState<Record<string, CatalogApp>>({})
  const [error, setError] = useState<string | null>(null)
  const live = useLiveStatus()

  useEffect(() => {
    api.vms().then(setVms).catch((e) => setError(e.message))
    api.catalog().then((c) => setCatalog(Object.fromEntries(c.map((a) => [a.id, a])))).catch(() => {})
  }, [])

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Machines</h1>
          <p className="muted">Each machine is a file in <code>vms/</code>. Changes are committed and become Terraform and Ansible code.</p>
        </div>
        <div className="row gap">
          <RunButtons withDestroy />
          <button className="primary" onClick={() => go('/vms/new')}>+ New machine</button>
        </div>
      </header>
      <ErrorBox error={error} />
      {live && !live.ok && vms && vms.length > 0 && <p className="muted status-line">Live status unavailable: {live.error}</p>}
      {vms && vms.length === 0 && (
        <Card>
          <div className="empty">
            <h3>No machines yet</h3>
            <p className="muted">Click together your first VM: pick a template, size it, and choose the apps to install.</p>
            <button className="primary" onClick={() => go('/vms/new')}>Create a machine</button>
          </div>
        </Card>
      )}
      {vms && vms.length > 0 && (
        <div className="grid">
          {vms.map(({ vm, address }) => {
            const st = live?.vms[vm.name]
            const ip = st?.ipv4[0] ?? address
            return (
            <a key={vm.name} className="vm-card" href={`#/vms/${vm.name}`}>
              <div className="row between">
                <h3>{vm.name}</h3>
                <div className="row gap center">
                  {ip && <Badge>{ip}</Badge>}
                  <StateBadge st={st} vm={vm} report={live} />
                </div>
              </div>
              {vm.description && <p className="muted small">{vm.description}</p>}
              <div className="specs">
                <span>{vm.cores} vCPU</span><span>{(vm.memory_mb / 1024).toFixed(vm.memory_mb % 1024 ? 1 : 0)} GB RAM</span>
                <span>{vm.disk.size_gb} GB disk</span><span>{vm.template}</span>
              </div>
              <div className="chips">
                {vm.apps.map((a) => <span key={a.id} className="chip">{catalog[a.id]?.name ?? a.id}</span>)}
                {vm.tags.map((t) => <span key={t} className="chip tag">#{t}</span>)}
              </div>
              <MiniUsage st={st} />
            </a>
            )
          })}
        </div>
      )}
    </>
  )
}
