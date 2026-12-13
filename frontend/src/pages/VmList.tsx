import { useEffect, useState } from 'react'
import { api } from '../api'
import { Badge, Card, ErrorBox } from '../components/ui'
import RunButtons from '../components/RunButtons'
import { show } from '../components/PlanTable'
import { MiniUsage, StateBadge, useLiveStatus } from '../components/LiveStatus'
import { go } from '../router'
import type { Drift, Module, UpdateReport, VMOut } from '../types'
import { UpdateBadges } from './Updates'

export default function VmList() {
  const [vms, setVms] = useState<VMOut[] | null>(null)
  const [mods, setMods] = useState<Record<string, Module>>({})
  const [error, setError] = useState<string | null>(null)
  const [updates, setUpdates] = useState<Record<string, UpdateReport>>({})
  const live = useLiveStatus()

  const load = () => api.vms().then(setVms).catch((e) => setError(e.message))
  useEffect(() => {
    load()
    api.modules().then((c) => setMods(Object.fromEntries(c.map((a) => [a.id, a])))).catch(() => {})
    api.updates().then((u) => setUpdates(u.vms)).catch(() => {})
  }, [])

  const job = async (action: 'power' | 'configure' | 'check', target: string, options: Record<string, unknown> = {}) => {
    try { const j = await api.startJob(action, target, options); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Machines</h1>
          <p className="muted">Each machine is a file in <code>vms/</code>. Proxer applies it straight through the Proxmox API and configures the guest with modules.</p>
        </div>
        <div className="row gap">
          <RunButtons />
          <button className="primary" onClick={() => go('/vms/new')}>+ New machine</button>
        </div>
      </header>
      <ErrorBox error={error} />
      {live && !live.ok && vms && vms.length > 0 && <p className="muted status-line">Live status unavailable: {live.error}</p>}
      {vms && vms.length === 0 && (
        <Card>
          <div className="empty">
            <h3>No machines yet</h3>
            <p className="muted">Build an image under Images, then click together your first VM: size it and pick the modules to install.</p>
            <button className="primary" onClick={() => go('/vms/new')}>Create a machine</button>
          </div>
        </Card>
      )}
      {vms && vms.length > 0 && (
        <div className="grid">
          {vms.map(({ vm, address, drift }) => {
            const st = live?.vms[vm.name]
            const ip = st?.ipv4[0] ?? address
            const running = st?.status === 'running'
            return (
              <div key={vm.name} className="vm-card">
                <div className="row between">
                  <a href={`#/vms/${vm.name}`}><h3>{vm.name}</h3></a>
                  <div className="row gap center">
                    {drift > 0 && <span className="badge drift" title="Differences between spec and reality">≠ {drift} drift</span>}
                    <UpdateBadges report={updates[vm.name]} />
                    {ip && <Badge>{ip}</Badge>}
                    <StateBadge st={st} vm={vm} report={live} />
                  </div>
                </div>
                {vm.description && <p className="muted small">{vm.description}</p>}
                <div className="specs">
                  <span>{vm.cores} vCPU</span><span>{(vm.memory_mb / 1024).toFixed(vm.memory_mb % 1024 ? 1 : 0)} GB RAM</span>
                  <span>{vm.disk.size_gb} GB disk</span><span>{vm.image}</span>{vm.vmid && <span>#{vm.vmid}</span>}
                </div>
                <div className="chips">
                  {vm.modules.map((a) => <span key={a.id} className="chip">{mods[a.id]?.name ?? a.id}</span>)}
                  {vm.tags.map((t) => <span key={t} className="chip tag">#{t}</span>)}
                </div>
                <MiniUsage st={st} />
                {st?.found && (
                  <div className="vm-actions">
                    {running
                      ? <>
                          <button onClick={() => job('power', vm.name, { action: 'shutdown' })}>Shut down</button>
                          <button onClick={() => job('power', vm.name, { action: 'reboot' })}>Reboot</button>
                        </>
                      : <button onClick={() => job('power', vm.name, { action: 'start' })}>Start</button>}
                    {vm.modules.length > 0 && <button onClick={() => job('configure', vm.name)}>Configure</button>}
                    {vm.modules.length > 0 && <button onClick={() => job('check', vm.name)}>Check modules</button>}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}
      <DriftCard onChange={load} />
    </>
  )
}

function DriftCard({ onChange }: { onChange: () => void }) {
  const [drift, setDrift] = useState<Drift | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = () => api.drift().then(setDrift).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])

  const adopt = async (vm: string, field: string) => {
    setError(null)
    try { await api.adopt(vm, field); load(); onChange() } catch (e) { setError((e as Error).message) }
  }
  const revert = async (vm: string) => {
    try { const j = await api.startJob('apply', vm); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }
  const fix = async (vm: string) => {
    try { const j = await api.startJob('configure', vm); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }

  if (!drift) return null
  return (
    <div style={{ marginTop: 16 }}>
      <Card title="Drift" actions={<span className="muted small">{drift.checked ? `checked ${new Date(drift.checked * 1000).toLocaleString()}` : 'not checked yet'}</span>}>
        <ErrorBox error={error ?? (drift.ok ? null : drift.error)} />
        {drift.items.length === 0
          ? <p className="muted">{drift.checked ? 'Everything matches the spec.' : 'Run “Check drift” to compare Proxmox and the guests with the spec.'}</p>
          : (
            <table className="table">
              <thead><tr><th>Machine</th><th>Where</th><th>What</th><th>Spec → actual</th><th /></tr></thead>
              <tbody>
                {drift.items.map((it, i) => (
                  <tr key={i}>
                    <td><code>{it.vm}</code></td>
                    <td><Badge>{it.level}</Badge> <span className="muted small">{it.kind}</span></td>
                    <td className="small">{it.level === 'guest' ? `${it.module} · ${it.step}` : it.spec_field ?? ''}<div className="muted small" style={{ whiteSpace: 'pre-wrap' }}>{it.note}</div></td>
                    <td className="small">{it.field ? <>{show(it.desired)} → <strong>{show(it.current)}</strong></> : ''}</td>
                    <td>
                      <div className="vm-actions">
                        {it.level === 'infra' && it.field && <button title="Write what Proxmox has into the spec" onClick={() => adopt(it.vm, it.field!)}>Adopt</button>}
                        {it.level === 'infra' && <button title="Apply the spec to Proxmox again" onClick={() => revert(it.vm)}>Revert</button>}
                        {it.level === 'guest' && <button title="Run the modules on this machine" onClick={() => fix(it.vm)}>Fix</button>}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
      </Card>
    </div>
  )
}
