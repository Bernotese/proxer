import { useEffect, useMemo, useState } from 'react'
import { api, type ApiError } from '../api'
import { Badge, Card, ErrorBox, ErrorText, Led, Modal } from '../components/ui'
import { Icon } from '../components/icons'
import RunButtons from '../components/RunButtons'
import SoftwareButtons from '../components/SoftwareButtons'
import { show } from '../components/PlanTable'
import { MiniUsage, fmtUptime, liveState, useLiveStatus } from '../components/LiveStatus'
import { moduleKey, moduleLabel } from '../modules'
import { go } from '../router'
import { useRole } from '../me'
import type { Check, Drift, Module, UpdateReport, VM, VMOut } from '../types'
import { UpdateBadges } from './Updates'
import { isContainer, nounOf } from './machineSteps'
import { NO_FILTER, hasUpdates, isFiltered, loadFilter, matches, saveFilter, type MachineFilter } from './machineFilter'

const gb = (mb: number) => `${(mb / 1024).toFixed(mb % 1024 ? 1 : 0)} GB`

export default function VmList() {
  const [vms, setVms] = useState<VMOut[] | null>(null)
  const [mods, setMods] = useState<Record<string, Module>>({})
  const [error, setError] = useState<string | null>(null)
  const [updates, setUpdates] = useState<Record<string, UpdateReport>>({})
  const [power, setPower] = useState<{ vm: VM; action: PowerAction } | null>(null)
  const [filter, setFilterState] = useState<MachineFilter>(loadFilter)
  const live = useLiveStatus()
  const { canWrite, can, limited } = useRole()
  const setFilter = (f: MachineFilter) => { setFilterState(f); saveFilter(f) }

  const load = () => api.vms().then(setVms).catch((e) => setError(e.message))
  useEffect(() => {
    load()
    api.modules().then((c) => setMods(Object.fromEntries(c.map((a) => [a.id, a])))).catch(() => {})
    api.updates().then((u) => setUpdates(u.vms)).catch(() => {})
  }, [])

  const job = async (action: 'power' | 'configure' | 'check', target: string, options: Record<string, unknown> = {}) => {
    try { const j = await api.startJob(action, target, options); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }

  // What the filter looks at, from the data the page has loaded anyway: live state, drift count, update report.
  const facts = useMemo(() => (vms ?? []).map((v) => {
    const st = live?.vms[v.vm.name]
    const vmid = st?.vmid ?? v.vm.vmid ?? null
    return {
      v, name: v.vm.name, ips: [...(st?.ipv4 ?? []), ...(v.address ? [v.address] : [])], vmid, tags: v.vm.tags,
      state: liveState(st, v.vm, live).tone as string, drift: v.drift, updates: hasUpdates(updates[v.vm.name]),
    }
  }), [vms, live, updates])
  const filtered = isFiltered(filter)
  const shown = filtered ? facts.filter((m) => matches(m, filter)).map((m) => m.v) : vms ?? []
  const total = vms?.length ?? 0

  // one list per Proxmox node, in the order the machines come
  const groups: [string, VMOut[]][] = []
  for (const v of shown) {
    const node = live?.vms[v.vm.name]?.node ?? v.vm.node ?? ''
    const r = groups.find(([n]) => n === node)
    if (r) r[1].push(v); else groups.push([node, [v]])
  }
  // machines without a known node (not created yet) go into the only list, if there is just one node
  const unplaced = groups.findIndex(([n]) => n === '')
  if (unplaced >= 0 && groups.length === 2) {
    const [, list] = groups.splice(unplaced, 1)[0]
    groups[0][1].push(...list)
  }

  return (
    <>
      <header className="page-head">
        <div>
          <div className="title-row">
            <h1>Machines</h1>
            {vms && vms.length > 0 && <MachineCounters facts={facts} shown={shown.length} noStatus={live?.ok === false} filter={filter} onFilter={setFilter} />}
          </div>
          <p>Each machine is a file in <code>vms/</code>. Proxer creates it through the Proxmox API and configures the guest with modules.</p>
        </div>
        <div className="row gap wrap">
          {canWrite && <button title="Take VMs and containers that already exist on Proxmox into the spec. The import changes nothing on Proxmox." onClick={() => go('/import')}>Import from Proxmox</button>}
          {canWrite && <button onClick={() => go('/vms/new')}><Icon name="plus" />New machine</button>}
          <RunButtons />
        </div>
      </header>
      <ErrorBox error={error} />
      {live && !live.ok && <p className="status-line warn-text" role="status">Live status unavailable: {live.error}</p>}
      {total > 0 && (
        <div className="toolbar mfilter">
          <input className="search" type="search" aria-label="Search machines" placeholder="Search name, IP, VM ID, #tag" value={filter.q}
            onChange={(e) => setFilter({ ...filter, q: e.target.value })} />
          {filtered && <>
            <span className="muted small" role="status">
              Showing {shown.length} of {total} {total === 1 ? 'machine' : 'machines'}.
              {' '}{canWrite ? '“Check drift” and “Review rollout”' : '“Review rollout”'} still {canWrite ? 'cover' : 'covers'} all {total}.
            </span>
            <button className="small" onClick={() => setFilter(NO_FILTER)}><Icon name="x" />Reset filter</button>
          </>}
        </div>
      )}
      {total > 0 && shown.length === 0 && (
        <section className="card stack-gap" aria-label="No machine matches">
          <div className="empty">
            <h3>No machine matches the filter</h3>
            <p className="muted">None of the {total} {total === 1 ? 'machine' : 'machines'} fits {describe(filter)}. “Reset filter” above shows all again.</p>
          </div>
        </section>
      )}
      {vms && vms.length === 0 && limited && <p className="muted">No machine group gives you access to a machine yet. An admin sets this up under Users.</p>}
      {vms && vms.length === 0 && !limited && (
        <section className="card" aria-label="No machines yet">
          <div className="empty">
            <h3>Create the first machine</h3>
            <p className="muted">Build an OS image under Images, then create a machine: size it, pick an image and the modules to install.</p>
            <Readiness />
            <div className="row gap">
              {canWrite && <button className="primary" onClick={() => go('/vms/new')}><Icon name="plus" />Create a machine</button>}
              <button onClick={() => go('/images')}>Go to images</button>
            </div>
          </div>
        </section>
      )}
      {groups.map(([node, list]) => (
        <section key={node} className="mlist" aria-label={node ? `Node ${node}` : 'Machines'}>
          <div className="mlist-head">
            <span>{node ? `Node ${node}` : 'Machines'}</span>
            <span>{list.length} {list.length === 1 ? 'machine' : 'machines'}</span>
          </div>
          <div className="mlist-rows">
            {list.map(({ vm, address, drift, modules_effective }) => {
              const st = live?.vms[vm.name]
              // Baseline modules count too: a machine without its own modules still gets them (B-14).
              const fromBaseline = (modules_effective ?? []).filter((m) => m.source === 'baseline')
              const hasModules = (modules_effective?.length ?? vm.modules.length) > 0
              const ip = st?.ipv4[0] ?? address
              const running = st?.status === 'running'
              const state = liveState(st, vm, live)
              return (
                <article key={vm.name} className="mrow" aria-label={vm.name}>
                  <Led tone={state.tone} label={state.text} size="lg" />
                  <div className="mrow-id">
                    <div className="mrow-name">
                      <a className="mrow-label" href={`#/vms/${vm.name}`}>{vm.name}</a>
                      <span className={`mrow-state ${state.tone}`}>
                        {state.text}{running && st?.uptime ? ` ${fmtUptime(st.uptime)}` : ''}{state.hint ? `, ${state.hint}` : ''}
                      </span>
                      {drift > 0 && <Badge tone="drift" title="Differences between spec and reality, see Drift below">{drift} drift</Badge>}
                      <UpdateBadges report={updates[vm.name]} />
                    </div>
                    {vm.description && <div className="mrow-desc" title={vm.description}>{vm.description}</div>}
                    {(hasModules || vm.tags.length > 0) && (
                      <div className="chips small">
                        {vm.modules.map((a) => <a key={moduleKey(a)} className="chip" href={`#/modules/${a.id}`}>{moduleLabel(moduleKey(a), mods[a.id]?.name)}</a>)}
                        {fromBaseline.length > 0 && <a className="chip" href="#/modules" title={`From the baseline: ${fromBaseline.map((m) => mods[m.id]?.name ?? m.id).join(', ')}`}>+{fromBaseline.length} baseline</a>}
                        {vm.tags.map((t) => <span key={t} className="chip tag">#{t}</span>)}
                      </div>
                    )}
                  </div>
                  <div className="mrow-hw">
                    <div className="spec-line" title="vCPU, memory, disk">
                      <span><b>{vm.cores}</b> vCPU</span><span><b>{gb(vm.memory_mb)}</b></span><span><b>{vm.disk.size_gb}</b> GB</span>
                    </div>
                    <div className="sub-line" title={isContainer(vm) ? 'Container template' : 'Image'}>{vm.image}</div>
                  </div>
                  <div className="mrow-net">
                    {ip ? <span className="ip">{ip}</span> : <span className="sub-line">no address yet</span>}
                    <span className="sub-line">{st?.vmid ?? vm.vmid ? `${isContainer(vm) ? 'CT' : 'VM'} ${st?.vmid ?? vm.vmid}` : isContainer(vm) ? 'container, no ID' : 'no VM ID'}</span>
                  </div>
                  <div className="mrow-load">
                    {running ? <MiniUsage st={st} /> : <span className="sub-line">{st?.found ? 'not running' : ''}</span>}
                  </div>
                  <div className="mrow-actions vm-actions">
                    {can(vm.name) && st?.found && (running
                      ? <>
                          <button className="icon-btn" title="Shut down…" aria-label={`Shut down ${vm.name}`} onClick={() => setPower({ vm, action: 'shutdown' })}><Icon name="power" /></button>
                          <button className="icon-btn" title="Reboot…" aria-label={`Reboot ${vm.name}`} onClick={() => setPower({ vm, action: 'reboot' })}><Icon name="reboot" /></button>
                        </>
                      : <button className="icon-btn" title="Start…" aria-label={`Start ${vm.name}`} onClick={() => (vm.started ? job('power', vm.name, { action: 'start' }) : setPower({ vm, action: 'start' }))}><Icon name="play" /></button>)}
                    {can(vm.name) && st?.found && hasModules && <SoftwareButtons target={vm.name} onRun={(action) => job(action, vm.name)} />}
                    <button className="icon-btn" title={can(vm.name) ? 'Edit' : 'Open'} aria-label={`${can(vm.name) ? 'Edit' : 'Open'} ${vm.name}`} onClick={() => go(`/vms/${vm.name}`)}><Icon name={can(vm.name) ? 'edit' : 'eye'} /></button>
                  </div>
                </article>
              )
            })}
          </div>
        </section>
      ))}
      <DriftCard onChange={load} />
      {power && <PowerDialog vm={power.vm} action={power.action} onClose={() => setPower(null)} onSpecChange={load} />}
    </>
  )
}

export type PowerAction = 'start' | 'shutdown' | 'stop' | 'reboot'
const POWER_WORD: Record<PowerAction, string> = { start: 'Start', shutdown: 'Shut down', stop: 'Stop', reboot: 'Reboot' }

/**
 * Asks before a power action and says what it does not do: the spec stays as it is. For start and
 * shutdown/stop it offers to write `started` into the spec too (PUT /api/vms/<name>), so the next deploy agrees.
 * These are two steps and the dialog reports them apart: the spec can be saved while the run did not start
 * (409, another run is in the way). Trying again then does only the step that is missing.
 */
export function PowerDialog({ vm, action, onClose, onSpecChange }: { vm: VM; action: PowerAction; onClose: () => void; onSpecChange: () => void }) {
  const [act, setAct] = useState<PowerAction>(action)
  const wantStarted = act === 'start'
  const differs = act !== 'reboot' && vm.started !== wantStarted
  const [alsoSpec, setAlsoSpec] = useState(false)
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [failed, setFailed] = useState<{ step: 'save' | 'run'; message: string } | null>(null)
  const run = async () => {
    setBusy(true); setFailed(null)
    if (differs && alsoSpec && !saved) {
      // not saved means no power run either: the spec and the machine would disagree without a word
      try { await api.saveVm({ ...vm, started: wantStarted }) } catch (e) {
        setFailed({ step: 'save', message: (e as Error).message }); setBusy(false)
        return
      }
      setSaved(true); onSpecChange()
    }
    try {
      const j = await api.startJob('power', vm.name, { action: act })
      go(`/jobs/${j.id}`)
    } catch (e) { setFailed({ step: 'run', message: (e as Error).message }); setBusy(false) }
  }
  const word = POWER_WORD[act]
  return (
    <Modal className="narrow" title={`${word} ${vm.name}?`} onClose={onClose}>
      <div className="stack">
        {act !== 'start' && act !== 'reboot' && (
          <div className="segmented" role="radiogroup" aria-label="How to stop">
            <button className={act === 'shutdown' ? 'active' : ''} onClick={() => setAct('shutdown')} title="Ask the guest to shut down cleanly">Shut down</button>
            <button className={act === 'stop' ? 'active' : ''} onClick={() => setAct('stop')} title="Cut the power: unsaved data in the guest is lost">Stop (hard)</button>
          </div>
        )}
        <p>
          {act === 'reboot' ? 'The guest restarts now; services on it are interrupted.'
            : act === 'start' ? `The ${nounOf(vm)} is started on Proxmox now.`
              : act === 'stop' ? `The ${nounOf(vm)} is switched off at once, like pulling the plug.`
                : 'The guest is asked to shut down cleanly.'}
          {!saved && ' This is a one-off action: the spec is not changed.'}
        </p>
        {differs && !saved && (
          <>
            <p className="warn small">
              <Icon name="alert" size={13} />
              <span>The spec says <code>started: {String(vm.started)}</code>, so the machine will show as “should be {vm.started ? 'running' : 'stopped'}”, count as drift,
                and the next deploy or apply will {vm.started ? 'start it again' : 'stop it again'}.</span>
            </p>
            <label className="check">
              <input type="checkbox" checked={alsoSpec} onChange={(e) => setAlsoSpec(e.target.checked)} />
              <span>Also set <code>started: {String(wantStarted)}</code> in the spec (one commit)</span>
            </label>
          </>
        )}
        {(saved || failed) && (
          <div className="stack small">
            {saved && <p data-step="save" role="status"><Led tone="ok" label="done" /> Spec saved: it now says <code>started: {String(wantStarted)}</code> (one commit).</p>}
            {failed?.step === 'save' && (
              <p data-step="save" role="alert"><Led tone="bad" label="failed" /> Spec not saved: <ErrorText error={failed.message} /> No run was started, the machine is as it was.</p>
            )}
            {failed?.step === 'run' && (
              <p data-step="run" role="alert"><Led tone="bad" label="failed" /> Run not started: <ErrorText error={failed.message} />
                {saved && <> The machine itself is unchanged; “{word} again” starts only the run.</>}</p>
            )}
            {busy && saved && <p data-step="run"><Led tone="busy" label="in progress" /> Starting the run…</p>}
          </div>
        )}
      </div>
      <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
        <button onClick={onClose}>{saved ? 'Close' : 'Cancel'}</button>
        <button className={act === 'start' ? 'primary' : 'danger'} disabled={busy} onClick={run}>{failed ? `${word} again` : word}</button>
      </div>
    </Modal>
  )
}

/** First run: the checks of Settings > Readiness that still fail, with the place to fix each. */
function Readiness() {
  const [checks, setChecks] = useState<Check[] | null>(null)
  useEffect(() => { api.doctor().then(setChecks).catch(() => setChecks(null)) }, [])
  if (!checks) return null
  const open = checks.filter((c) => !c.ok)
  const where = (c: Check) => (c.id === 'images' ? ['#/images', 'Images'] : ['#/settings', 'Settings'])
  if (open.length === 0) return <p className="small"><Led tone="ok" /> All {checks.length} readiness checks pass. Proxer can create machines.</p>
  return (
    <div className="readiness">
      <div className="small"><strong>{open.filter((c) => !c.warn_only).length} of {checks.length} readiness checks fail</strong> <span className="muted">(all checks: <a href="#/settings">Settings</a>)</span></div>
      <ul>
        {open.map((c) => {
          const [href, label] = where(c)
          return (
            <li key={c.id}>
              <Led tone={c.warn_only ? 'warn' : 'bad'} /> <span><strong>{c.label}</strong>{c.detail ? `: ${c.detail}` : ''}
                {c.hint && <span className="muted"> · {c.hint}</span>} · <a href={href}>Open {label}</a></span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

const STATE_WORD: Record<string, string> = { ok: 'running', off: 'stopped', busy: 'busy', warn: 'not as specified', bad: 'in an unknown state', none: 'not created' }

/** The filter in words, for the note when nothing matches. */
function describe(f: MachineFilter) {
  const parts = [
    f.q.trim() && `the search “${f.q.trim()}”`, f.state && `“${STATE_WORD[f.state] ?? f.state}”`, f.drift && '“with drift”', f.updates && '“with updates”',
  ].filter(Boolean)
  return parts.join(' and ')
}

/**
 * The counters beside the page title: how many machines, what runs, what needs a look. Each one is a switch that
 * filters the list to those machines. The numbers always count all machines, so a set filter does not hide what else there is.
 */
function MachineCounters({ facts, shown, noStatus, filter, onFilter }: {
  facts: { state: string; drift: number; updates: boolean }[]; shown: number; noStatus: boolean; filter: MachineFilter; onFilter: (f: MachineFilter) => void
}) {
  const n = (t: string) => facts.filter((m) => m.state === t).length
  const drifting = facts.filter((m) => m.drift > 0).length
  const pending = facts.filter((m) => m.updates).length
  const states = (['ok', 'off', 'busy', 'warn', 'bad', 'none'] as const)
    .map((tone, i) => ({ tone, count: n(tone), label: tone === 'none' && noStatus ? 'without status' : STATE_WORD[tone], always: i === 0 }))
    .filter((s) => s.count > 0 || s.always || filter.state === s.tone)
  const counter = (key: string, tone: string, count: number, label: string, on: boolean, toggle: MachineFilter) => (
    <button key={key} type="button" className={`fact fact-switch${on ? ' active' : ''}`} aria-pressed={on}
      title={on ? `Showing only machines ${label}. Click to show all again.` : `Show only the machines ${label}`} onClick={() => onFilter(toggle)}>
      <Led tone={tone as 'ok'} /><strong>{count}</strong> {label}
    </button>
  )
  return (
    <span className="page-facts" role="group" aria-label="Filter machines by state">
      <span className="fact" role="status"><strong>{isFiltered(filter) ? `${shown} of ${facts.length}` : facts.length}</strong> {facts.length === 1 ? 'machine' : 'machines'}</span>
      {states.map((s) => counter(s.tone, s.tone, s.count, s.label, filter.state === s.tone, { ...filter, state: filter.state === s.tone ? null : s.tone }))}
      {(drifting > 0 || filter.drift) && counter('drift', 'drift', drifting, 'with drift', filter.drift, { ...filter, drift: !filter.drift })}
      {(pending > 0 || filter.updates) && counter('updates', 'warn', pending, 'with updates', filter.updates, { ...filter, updates: !filter.updates })}
    </span>
  )
}

/** Drift rows that are not a setting to put back: a VM without a spec, or a spec without its VM. */
const ORPHAN = ['destroy', 'missing']

/** `only`: the drift of these machines, and nothing at all while they have none. */
export function DriftCard({ onChange, only }: { onChange: () => void; only?: string[] }) {
  const [report, setDrift] = useState<Drift | null>(null)
  const [error, setError] = useState<string | null>(null)
  const { can } = useRole()
  const load = () => api.drift().then(setDrift).catch((e) => setError(e.message))
  // a drift check that ends elsewhere (schedule, another tab) shows up here without a reload
  useEffect(() => { load(); const t = window.setInterval(load, 30000); return () => window.clearInterval(t) }, [])

  const adopt = async (vm: string, field: string, expected: unknown) => {
    setError(null)
    // The value shown in the row goes along: if Proxmox has another one by now, the API adopts nothing (409)
    // and says what it is. The API drops the adopted row from the stored report; read it again.
    try { await api.adopt(vm, field, expected); await load(); onChange() } catch (e) {
      const stale = (e as ApiError).status === 409
      setError(`${(e as Error).message}${stale ? ' Run “Check drift” again to see the current state.' : ''}`); load()
    }
  }
  const fix = async (vm: string) => {
    try { const j = await api.startJob('configure', vm); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }

  const drift = report && only ? { ...report, items: report.items.filter((i) => only.includes(i.vm)) } : report
  if (!drift || (only && !drift.items.length)) return null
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
                        {can(it.vm) && it.level === 'infra' && it.field && <button title="Adopt: write what Proxmox has into the spec (one commit)" onClick={() => adopt(it.vm, it.field!, it.current)}>Adopt</button>}
                        {it.level === 'infra' && !ORPHAN.includes(it.kind) && <button title="Revert: open the rollout page for this machine, review the plan, then apply the spec to Proxmox" onClick={() => go(`/rollout/${encodeURIComponent(it.vm)}`)}>Revert…</button>}
                        {it.level === 'infra' && ORPHAN.includes(it.kind) && <button title={it.kind === 'destroy' ? 'This VM is on Proxmox but no longer in the spec: destroy it from the rollout page, or add it to the spec again' : 'This VM is in the spec but not on Proxmox: see the plan on the rollout page'} onClick={() => go('/rollout')}>Open rollout</button>}
                        {can(it.vm) && it.level === 'guest' && <button title={`Fix: apply software on ${it.vm} (runs all its modules, job configure)`} onClick={() => fix(it.vm)}>Fix</button>}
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
