import { useEffect, useState } from 'react'
import { api } from '../api'
import { Badge, Card, ErrorBox, Led } from '../components/ui'
import { Icon } from '../components/icons'
import RunButtons from '../components/RunButtons'
import { show } from '../components/PlanTable'
import { MiniUsage, fmtUptime, liveState, useLiveStatus } from '../components/LiveStatus'
import { go } from '../router'
import type { Drift, Module, StatusReport, UpdateReport, VMOut } from '../types'
import { UpdateBadges } from './Updates'

const gb = (mb: number) => `${(mb / 1024).toFixed(mb % 1024 ? 1 : 0)} GB`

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

  // one rack per Proxmox node, in the order the machines come
  const racks: [string, VMOut[]][] = []
  for (const v of vms ?? []) {
    const node = live?.vms[v.vm.name]?.node ?? v.vm.node ?? ''
    const r = racks.find(([n]) => n === node)
    if (r) r[1].push(v); else racks.push([node, [v]])
  }
  // machines without a known node (not created yet) go into the only rack, if there is just one node
  const unplaced = racks.findIndex(([n]) => n === '')
  if (unplaced >= 0 && racks.length === 2) {
    const [, list] = racks.splice(unplaced, 1)[0]
    racks[0][1].push(...list)
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Machines</h1>
          <p>Each machine is a file in <code>vms/</code>. Proxer creates it through the Proxmox API and configures the guest with modules.</p>
        </div>
        <div className="row gap wrap">
          <RunButtons />
          <button className="primary" onClick={() => go('/vms/new')}><Icon name="plus" />New machine</button>
        </div>
      </header>
      <ErrorBox error={error} />
      {vms && vms.length > 0 && <RackBar vms={vms} live={live} updates={updates} />}
      {vms && vms.length === 0 && (
        <section className="rack" aria-label="Empty rack">
          <div className="rack-head"><span>No machines yet</span><span className="mono">0 units</span></div>
          <div className="rack-units">
            <div className="unit-blank rack-empty">
              <div className="empty">
                <h3>Put the first machine in the rack</h3>
                <p className="muted">Build an OS image under Images, then create a machine: size it, pick an image and the modules to install.</p>
                <div className="row gap">
                  <button className="primary" onClick={() => go('/vms/new')}><Icon name="plus" />Create a machine</button>
                  <button onClick={() => go('/images')}>Go to images</button>
                </div>
              </div>
            </div>
            <div className="unit-blank" aria-hidden="true" />
            <div className="unit-blank" aria-hidden="true" />
          </div>
        </section>
      )}
      {racks.map(([node, list]) => (
        <section key={node} className="rack" aria-label={node ? `Node ${node}` : 'Machines'}>
          <div className="rack-head">
            <span>{node ? <>Node <span className="mono">{node}</span></> : 'Machines'}</span>
            <span className="mono">{list.length} {list.length === 1 ? 'unit' : 'units'}</span>
          </div>
          <div className="rack-units">
            {list.map(({ vm, address, drift, modules_effective }) => {
              const st = live?.vms[vm.name]
              // Baseline modules count too: a machine without its own modules still gets them (B-14).
              const fromBaseline = (modules_effective ?? []).filter((m) => m.source === 'baseline')
              const hasModules = (modules_effective?.length ?? vm.modules.length) > 0
              const ip = st?.ipv4[0] ?? address
              const running = st?.status === 'running'
              const state = liveState(st, vm, live)
              return (
                <article key={vm.name} className="unit" aria-label={vm.name}>
                  <Led tone={state.tone} label={state.text} size="lg" />
                  <div className="unit-id">
                    <div className="unit-name">
                      <a className="unit-label" href={`#/vms/${vm.name}`}>{vm.name}</a>
                      <span className={`unit-state ${state.tone}`}>
                        {state.text}{running && st?.uptime ? ` ${fmtUptime(st.uptime)}` : ''}{state.hint ? `, ${state.hint}` : ''}
                      </span>
                      {drift > 0 && <Badge tone="drift" title="Differences between spec and reality, see Drift below">{drift} drift</Badge>}
                      <UpdateBadges report={updates[vm.name]} />
                    </div>
                    {vm.description && <div className="unit-desc" title={vm.description}>{vm.description}</div>}
                    {(hasModules || vm.tags.length > 0) && (
                      <div className="chips small">
                        {vm.modules.map((a) => <a key={a.id} className="chip" href={`#/modules/${a.id}`}>{mods[a.id]?.name ?? a.id}</a>)}
                        {fromBaseline.length > 0 && <a className="chip" href="#/modules" title={`From the baseline: ${fromBaseline.map((m) => mods[m.id]?.name ?? m.id).join(', ')}`}>+{fromBaseline.length} baseline</a>}
                        {vm.tags.map((t) => <span key={t} className="chip tag">#{t}</span>)}
                      </div>
                    )}
                  </div>
                  <div className="unit-hw">
                    <div className="spec-line" title="vCPU, memory, disk">
                      <span><b>{vm.cores}</b> vCPU</span><span><b>{gb(vm.memory_mb)}</b></span><span><b>{vm.disk.size_gb}</b> GB</span>
                    </div>
                    <div className="sub-line" title="Image">{vm.image}</div>
                  </div>
                  <div className="unit-net">
                    {ip ? <span className="ip">{ip}</span> : <span className="sub-line">no address yet</span>}
                    <span className="sub-line mono">{st?.vmid ?? vm.vmid ? `#${st?.vmid ?? vm.vmid}` : 'no VM ID'}</span>
                  </div>
                  <div className="unit-load">
                    {running ? <MiniUsage st={st} /> : <span className="sub-line">{st?.found ? 'not running' : ''}</span>}
                  </div>
                  <div className="unit-actions vm-actions">
                    {st?.found && (running
                      ? <>
                          <button className="icon-btn" title="Shut down" aria-label={`Shut down ${vm.name}`} onClick={() => job('power', vm.name, { action: 'shutdown' })}><Icon name="power" /></button>
                          <button className="icon-btn" title="Reboot" aria-label={`Reboot ${vm.name}`} onClick={() => job('power', vm.name, { action: 'reboot' })}><Icon name="reboot" /></button>
                        </>
                      : <button className="icon-btn" title="Start" aria-label={`Start ${vm.name}`} onClick={() => job('power', vm.name, { action: 'start' })}><Icon name="play" /></button>)}
                    {st?.found && hasModules && <>
                      <button title="Run the modules on this machine" onClick={() => job('configure', vm.name)}><Icon name="wrench" />Configure</button>
                      <button title="Check the modules without changing anything" onClick={() => job('check', vm.name)}><Icon name="eye" />Check</button>
                    </>}
                    <button className="icon-btn" title="Edit" aria-label={`Edit ${vm.name}`} onClick={() => go(`/vms/${vm.name}`)}><Icon name="edit" /></button>
                  </div>
                </article>
              )
            })}
          </div>
        </section>
      ))}
      <DriftCard onChange={load} />
    </>
  )
}

/** A one-line census of the rack: what runs, what is off, what needs a look. */
function RackBar({ vms, live, updates }: { vms: VMOut[]; live: StatusReport | null; updates: Record<string, UpdateReport> }) {
  const states = vms.map(({ vm }) => liveState(live?.vms[vm.name], vm, live))
  const n = (t: string) => states.filter((s) => s.tone === t).length
  const drifting = vms.filter((v) => v.drift > 0).length
  const pending = vms.filter(({ vm }) => { const s = updates[vm.name]?.summary; return s && (s.packages + s.images_outdated > 0 || s.reboot) }).length
  const items: [string, number, string][] = [
    ['ok', n('ok'), 'running'], ['off', n('off'), 'stopped'], ['busy', n('busy'), 'busy'], ['warn', n('warn'), 'not as specified'],
    ['bad', n('bad'), 'in an unknown state'], ['none', n('none'), live?.ok === false ? 'without status' : 'not created'],
  ]
  return (
    <div className="rack-bar" role="status">
      {items.filter(([, c], i) => c > 0 || i < 2).map(([tone, c, label]) => (
        <span key={label} className="count"><Led tone={tone as 'ok'} /><strong>{c}</strong> {label}</span>
      ))}
      {drifting > 0 && <span className="count"><Led tone="drift" /><strong>{drifting}</strong> with drift</span>}
      {pending > 0 && <a className="count" href="#/updates"><Led tone="warn" /><strong>{pending}</strong> with updates</a>}
      {live && !live.ok && <span className="rack-bar-note warn-text">Live status unavailable: {live.error}</span>}
      {live?.ok && <span className="rack-bar-note small">live, updated {new Date(live.checked * 1000).toLocaleTimeString()}</span>}
    </div>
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
  const title = <span className="row gap center"><Led tone={drift.items.length ? 'drift' : drift.checked ? 'ok' : 'none'} />Drift</span>
  return (
    <Card title={title} actions={<span className="muted small">{drift.checked ? `checked ${new Date(drift.checked * 1000).toLocaleString()}` : 'not checked yet'}</span>}>
      <ErrorBox error={error ?? (drift.ok ? null : drift.error ?? 'Drift check failed')} />
      {drift.items.length === 0
        ? <p className="muted">{drift.checked ? 'Proxmox and the guests match the spec.' : 'Run “Check drift” to compare Proxmox and the guests with the spec.'}</p>
        : (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Machine</th><th>Where</th><th>What</th><th>Spec → actual</th><th /></tr></thead>
              <tbody>
                {drift.items.map((it, i) => (
                  <tr key={i}>
                    <td><code>{it.vm}</code></td>
                    <td><Badge tone="drift">{it.level}</Badge> <span className="muted small">{it.kind}</span></td>
                    <td className="small">{it.level === 'guest' ? `${it.module} / ${it.step}` : it.spec_field ?? ''}<div className="muted small" style={{ whiteSpace: 'pre-wrap' }}>{it.note}</div></td>
                    <td className="small mono">{it.field ? <>{show(it.desired)} → <strong>{show(it.current)}</strong></> : ''}</td>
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
          </div>
        )}
    </Card>
  )
}
