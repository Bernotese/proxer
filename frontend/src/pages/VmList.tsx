import { useEffect, useMemo, useState } from 'react'
import FirstSteps from '../components/FirstSteps'
import { seen } from '../answers'
import { api } from '../api'
import GoodToKnow from '../components/GoodToKnow'
import { ErrorBox, ErrorText, Led, Modal } from '../components/ui'
import { Icon } from '../components/icons'
import { IconTile, KIND_LOOK, ModIcon, OsLogo } from '../components/looks'
import { NodeMemory } from '../components/NodeMemory'
import RowMenu, { type MenuEntry } from '../components/RowMenu'
import RenameMachine from '../components/RenameMachine'
import { MiniUsage, fmtUptime, useLiveStatus } from '../components/LiveStatus'
import { moduleLabel } from '../modules'
import { proxmoxLinks } from '../proxmoxLinks'
import { useOpenChanges } from '../openChanges'
import { go, takeFlash } from '../router'
import { useRole } from '../me'
import type { BackupOverview, Check, HostList, Module, NodesInfo, UpdateReport, VM, VMOut } from '../types'
import { nodeUsage } from './dashboardUtils'
import HostIntro from './HostIntro'
import { BulkBar } from './MachineBulk'
import RemoveMachines, { notRemovable } from './RemoveMachines'
import { UpdateBadges } from './Updates'
import { nounOf } from './machineSteps'
import { NO_FILTER, isFiltered, loadFilter, matches, saveFilter, type MachineFilter, type MachineKind } from './machineFilter'
import { backupText, byNode, hostItem, vmItem, type MachineItem } from './machineItems'

const KIND: Record<MachineKind, { label: string; one: string }> = {
  vm: { label: 'Virtual machines', one: 'Virtual machine' },
  container: { label: 'Containers', one: 'Container' },
  host: { label: 'Hardware', one: 'Physical host' },
}

const byId = (list: Module[] | null) => Object.fromEntries((list ?? []).map((m) => [m.id, m]))

/** Every machine in one list: VMs and containers by Proxmox node, then the physical hosts. `kind`: opened for one kind (#/hosts). */
export default function VmList({ kind }: { kind?: MachineKind }) {
  const [vms, setVms] = useState(() => seen<VMOut[]>('/api/vms'))
  const [fresh, setFresh] = useState(false)  // the power dialog can save the spec it was opened with: never one from the last answer
  const [hosts, setHosts] = useState(() => seen<HostList>('/api/hosts'))
  const [nodes, setNodes] = useState(() => seen<NodesInfo>('/api/nodes'))
  const [backups, setBackups] = useState(() => seen<BackupOverview>('/api/backups'))
  const [mods, setMods] = useState<Record<string, Module>>(() => byId(seen<Module[]>('/api/modules')))
  const [error, setError] = useState<string | null>(null)
  const [updates, setUpdates] = useState(() => seen<{ vms: Record<string, UpdateReport> }>('/api/updates')?.vms ?? {})
  const [power, setPower] = useState<{ vm: VM; action: PowerAction } | null>(null)
  const [renaming, setRenaming] = useState<MachineItem | null>(null)
  const [removing, setRemoving] = useState<MachineItem[] | null>(null)
  const [ticked, setTicked] = useState<string[]>([])
  const [proxmox, setProxmox] = useState('')  // the address of Proxmox, for the links to its own pages
  const [checking, setChecking] = useState<string | null>(null)
  const [flash] = useState(takeFlash)
  const [filter, setFilterState] = useState<MachineFilter>(() => (kind ? { ...NO_FILTER, kind } : loadFilter()))
  const live = useLiveStatus()
  const { canWrite, can, limited } = useRole()
  const mayDelete = (name: string) => can(name, 'delete')
  const open = useOpenChanges()
  const setFilter = (f: MachineFilter) => { setFilterState(f); saveFilter(f) }

  const load = () => {
    api.vms().then((v) => { setVms(v); setFresh(true) }).catch((e) => setError(e.message))
    api.hosts().then(setHosts).catch((e) => setError(e.message))
  }
  useEffect(() => {
    load()
    api.modules().then((c) => setMods(byId(c))).catch(() => {})
    api.updates().then((u) => setUpdates(u.vms)).catch(() => {})
    api.nodes().then(setNodes).catch(() => {})
    api.backups().then(setBackups).catch(() => {})
    api.settings().then((s) => setProxmox(s.proxmox_endpoint)).catch(() => {})
  }, [])

  const job = async (action: 'power' | 'configure' | 'check', target: string, options: Record<string, unknown> = {}) => {
    setError(null)
    try { const j = await api.startJob(action, target, options); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }
  const checkHost = async (name: string) => {
    setError(null); setChecking(name)
    try {
      const out = await api.checkHost(name)
      setHosts((d) => d && { ...d, hosts: d.hosts.map((h) => (h.host.name === name ? out : h)) })
    } catch (e) { setError((e as Error).message) } finally { setChecking(null) }
  }

  // both halves at once, so the list does not grow under the pointer; one that failed does not hold back the other
  const settled = (!!vms && !!hosts) || !!error
  const items = useMemo(() => (!settled ? [] : [
    ...(vms ?? []).map((v) => vmItem(v, live, updates[v.vm.name])),
    ...(hosts?.hosts ?? []).map((h) => hostItem(h, updates[h.host.name])),
  ]), [settled, vms, hosts, live, updates])
  const total = items.length
  const loaded = !!vms && !!hosts
  const filtered = isFiltered(filter)
  const shown = filtered ? items.filter((m) => matches(m, filter)) : items
  const groups = byNode(shown.filter((m) => m.kind !== 'host'))
  const hardware = shown.filter((m) => m.kind === 'host')
  // only what is in sight: a filter must not hide a machine that an action would reach
  const tickable = shown.filter((m) => can(m.name))
  const picked = tickable.filter((m) => ticked.includes(m.name))
  const usage = nodeUsage(nodes?.nodes ?? [])
  // the only thing in the way is the kind, and there is nothing of that kind at all
  const noHosts = filter.kind === 'host' && hosts?.hosts.length === 0

  /** What can be done with a machine, and what the account may do. */
  const actions = (m: MachineItem): MenuEntry[] => {
    const may = can(m.name)
    const out: MenuEntry[] = [{ label: may ? 'Edit' : 'Open', icon: may ? 'edit' : 'eye', href: m.href }]
    if (open?.machines.some((x) => x.name === m.name)) out.push({ label: 'Review rollout', icon: 'play', note: 'The plan of its open changes. Starts nothing.', href: `#/rollout/${encodeURIComponent(m.name)}` })
    const links = proxmoxLinks(proxmox, m.st, { type: m.kind === 'container' ? 'container' : 'vm', name: m.name })
    const inProxmox: MenuEntry[] = links ? [{ label: 'Open in Proxmox', icon: 'link', note: 'Its page in the web interface of Proxmox.', href: links.page, external: true },
      { label: 'Console', icon: 'terminal', note: 'The console in Proxmox, which asks for its own login.', href: links.console, external: true }] : []
    const vm = m.vm?.vm
    // the right to delete stands by itself: an account may have it without the right to run
    const remove: MenuEntry[] = vm && can(m.name, 'delete') ? [{ label: 'Remove…', icon: 'trash', note: 'Out of the spec. It stays on Proxmox until a rollout destroys it.', onPick: () => setRemoving([m]) }] : []
    if (!may) return [...out, ...remove, ...inProxmox]
    const hasModules = m.modules.length + m.baseline.length > 0
    const reachable = m.host ? m.host.connection.connected && m.state === 'up' : !!m.st?.found
    if (reachable && hasModules) {
      out.push({ label: 'Check software', icon: 'eye', note: 'Reports what the modules would change.', onPick: () => job('check', m.name) },
        { label: 'Roll out software', icon: 'wrench', note: 'Runs the modules and changes what differs.', onPick: () => job('configure', m.name) })
    }
    if (m.host && !reachable) {
      out.push({ label: checking === m.name ? 'Checking…' : 'Check connection', icon: 'plug', note: 'Logs in once and reads the system’s facts.', disabled: checking !== null, onPick: () => checkHost(m.name) })
    }
    if (vm && m.st?.found) {
      if (m.st.status === 'running') {
        out.push({ label: 'Reboot…', icon: 'reboot', disabled: !fresh, onPick: () => setPower({ vm, action: 'reboot' }) },
          { label: 'Shut down…', icon: 'power', disabled: !fresh, onPick: () => setPower({ vm, action: 'shutdown' }) })
      } else out.push({ label: vm.started ? 'Start' : 'Start…', icon: 'power', disabled: !fresh, onPick: () => (vm.started ? job('power', vm.name, { action: 'start' }) : setPower({ vm, action: 'start' })) })
    }
    if (canWrite) {
      if (vm) out.push({ label: 'Duplicate…', icon: 'copy', note: 'A new machine with the same settings, without its data.', href: `#/vms/new/${encodeURIComponent(m.name)}` })
      out.push({ label: 'Rename…', icon: 'edit', onPick: () => setRenaming(m) })
    }
    return [...out, ...remove, ...inProxmox]
  }
  const rows = (list: MachineItem[]) => (
    <div className="mlist-rows">
      {list.map((m) => <MachineRow key={m.name} m={m} mods={mods} backups={backups} checking={checking === m.name} entries={actions(m)}
        ticked={ticked.includes(m.name)} onTick={can(m.name) ? (on) => setTicked((t) => (on ? [...t, m.name] : t.filter((n) => n !== m.name))) : undefined} />)}
    </div>
  )
  const count = (n: number) => `${n} ${n === 1 ? 'machine' : 'machines'}`

  return (
    <>
      <header className="page-head">
        <div>
          <div className="title-row">
            <h1>Machines</h1>
            {total > 0 && <MachineCounters facts={items} shown={shown.length} noStatus={live?.ok === false} filter={filter} onFilter={setFilter} />}
          </div>
          <p>What runs on Proxmox, and hardware reached over SSH.</p>
        </div>
        {canWrite && (
          <div className="row gap wrap">
            <button title="Take VMs and containers that already exist on Proxmox into the spec. The import changes nothing on Proxmox." onClick={() => go('/import')}>Import from Proxmox</button>
            <button title="A Linux machine that already runs, such as a Raspberry Pi: Proxer manages its software over SSH." onClick={() => go('/hosts/new')}><Icon name="plus" />Add hardware</button>
            <button className="primary" onClick={() => go('/vms/new')}><Icon name="plus" />New machine</button>
          </div>
        )}
      </header>
      <ErrorBox error={error} />
      <GoodToKnow ids={['machines', 'containers', 'service_checks']} warn />
      {flash && <p className="warn" role="status"><Icon name="alert" size={14} /> <span>{flash}</span></p>}
      {Object.entries(hosts?.broken ?? {}).map(([file, why]) => <div key={file} className="error" role="alert"><Icon name="alert" /><span><code>{file}</code> does not load and is ignored: {why}</span></div>)}
      {live && !live.ok && <p className="status-line warn-text" role="status">Live status unavailable: {live.error}</p>}
      {(total > 0 || (settled && filter.kind)) && (
        <div className="toolbar mfilter">
          <KindSwitch items={items} value={filter.kind} onChange={(k) => setFilter({ ...filter, kind: k })} />
          <input className="search" type="search" aria-label="Search machines" placeholder="Search name, IP, VM ID, #tag" value={filter.q}
            onChange={(e) => setFilter({ ...filter, q: e.target.value })} />
          {filtered && <>
            <span className="muted small" role="status">Showing {shown.length} of {count(total)}.</span>
            <button className="small" onClick={() => setFilter(NO_FILTER)}><Icon name="x" />Reset filter</button>
          </>}
          {tickable.length > 1 && (
            <label className="check small"><input type="checkbox" checked={picked.length === tickable.length} onChange={(e) => setTicked(e.target.checked ? tickable.map((m) => m.name) : [])} />
              <span>Select all{filtered ? ' shown' : ''}</span></label>
          )}
        </div>
      )}
      {picked.length > 0 && <BulkBar picked={picked} tags={canWrite} onClear={() => setTicked([])} onTagged={load}
        onRemove={picked.some((m) => !notRemovable(m, mayDelete)) ? () => setRemoving(picked) : undefined} />}
      {loaded && noHosts && <div className="stack"><HostIntro support={hosts.support} /></div>}
      {total > 0 && shown.length === 0 && !noHosts && (
        <section className="card stack-gap" aria-label="No machine matches">
          <div className="empty">
            <h2>No machine matches the filter</h2>
            <p className="muted">None of the {count(total)} fits {describe(filter)}. “Reset filter” above shows all again.</p>
          </div>
        </section>
      )}
      {loaded && total === 0 && limited && <p className="muted">No machine group gives you access to a machine yet. An admin sets this up under Users.</p>}
      {loaded && total === 0 && !limited && !noHosts && (
        <section className="card" aria-label="No machines yet">
          <div className="empty">
            <h2>Create the first machine</h2>
            <p className="muted">Build an OS image under Images, then create a machine: size it, pick an image and the modules to install.</p>
            <Readiness />
            <FirstSteps />
          </div>
        </section>
      )}
      {groups.map(([node, list]) => (
        <section key={node} className="mlist" aria-label={node ? `Node ${node}` : 'Machines'}>
          <div className="mlist-head"><h2>{node || 'Not created yet'}</h2><span>{count(list.length)}</span></div>
          {/* somebody who sees only some machines would read a wrong sum */}
          {!limited && <NodeMemory node={usage.find((n) => n.node === node)} items={items} />}
          {rows(list)}
        </section>
      ))}
      {hardware.length > 0 && (
        <section className="mlist" aria-label="Hardware">
          <div className="mlist-head"><h2>Hardware</h2><span>{count(hardware.length)}, reached over SSH</span></div>
          {rows(hardware)}
        </section>
      )}
      {power && <PowerDialog vm={power.vm} action={power.action} onClose={() => setPower(null)} onSpecChange={load} />}
      {removing && <RemoveMachines picked={removing} may={mayDelete} onClose={() => setRemoving(null)} onRemoved={() => { setTicked([]); load() }} />}
      {renaming && <RenameMachine name={renaming.name} kind={renaming.kind} onClose={() => setRenaming(null)} onRenamed={load} />}
    </>
  )
}

function MachineRow({ m, mods, backups, checking, entries, ticked, onTick }: {
  m: MachineItem; mods: Record<string, Module>; backups: BackupOverview | null; checking: boolean; entries: MenuEntry[]; ticked: boolean; onTick?: (on: boolean) => void
}) {
  const names = (ids: string[]) => ids.map((k) => moduleLabel(k, mods[k.split('@')[0]]?.name)).join(', ')
  const backup = backupText(backups?.machines.find((b) => b.name === m.name), backups)
  const n = m.modules.length + m.baseline.length
  const marks = [...new Set(m.modules.map((k) => mods[k.split('@')[0]]))].filter((x) => !!x).slice(0, 5)
  return (
    <article className={onTick ? 'mrow tickable' : 'mrow'} aria-label={m.name}>
      {onTick && <label className="mrow-tick"><input type="checkbox" aria-label={`Select ${m.name}`} checked={ticked} onChange={(e) => onTick(e.target.checked)} /></label>}
      <span className="mrow-kind" title={KIND[m.kind].one}><IconTile look={KIND_LOOK[m.kind]} size={16} /><span className="sr-only">{KIND[m.kind].one}</span></span>
      <div className="mrow-id">
        <a className="mrow-label" href={m.href}>{m.name}</a>
        {m.description && <div className="mrow-desc" title={m.description}>{m.description}</div>}
        {(n > 0 || m.tags.length > 0) && (
          <div className="chips small">
            {marks.length > 0 && <span className="mod-stack" aria-hidden="true">{marks.map((mod) => <ModIcon key={mod.id} m={mod} size={12} />)}</span>}
            {n > 0 && <a className="chip" href={m.href} title={[m.modules.length && names(m.modules), m.baseline.length && `from the baseline: ${names(m.baseline)}`].filter(Boolean).join('; ')}>{n} {n === 1 ? 'module' : 'modules'}</a>}
            {m.tags.map((t) => <span key={t} className="chip tag">#{t}</span>)}
          </div>
        )}
      </div>
      <div className="mrow-status">
        <span className={`mrow-state ${m.tone}`}><Led tone={checking ? 'busy' : m.tone} />
          <span>{checking ? 'checking…' : m.text}{m.st?.status === 'running' && m.st.uptime ? ` ${fmtUptime(m.st.uptime)}` : ''}{m.hint ? `, ${m.hint}` : ''}</span></span>
        {m.error && <span className="sub-line wrap">{m.error}</span>}
        {m.drift > 0 && <a className="badge drift" href={`#/drift/${encodeURIComponent(m.name)}`} title="Differences between spec and reality: see them and decide">{m.drift} drift</a>}
        <UpdateBadges report={m.report} />
      </div>
      <div className="mrow-net">
        {m.address ? <span className="ip">{m.address}</span> : <span className="sub-line">no address yet</span>}
        {m.addressNote && <span className="sub-line">{m.addressNote}</span>}
      </div>
      <div className="mrow-hw">
        {m.size && <span className="mrow-size">{m.size}</span>}
        <span className="sub-line" title={m.sizeNote}><OsLogo image={m.vm?.vm.image ?? m.host?.connection.facts?.os_id ?? ''} />{m.sizeNote}</span>
      </div>
      <div className="mrow-load">
        <MiniUsage st={m.st} vm={m.kind === 'vm'} />
        {backup.text && <a className={`sub-line${backup.tone ? ` ${backup.tone}-text` : ''}`} href="#/backups">{backup.text}</a>}
      </div>
      <div className="mrow-actions"><RowMenu of={m.name} entries={entries} /></div>
    </article>
  )
}

/** All machines or one kind of them, with their number. Not there while there is only one kind. */
function KindSwitch({ items, value, onChange }: { items: MachineItem[]; value: MachineKind | null; onChange: (k: MachineKind | null) => void }) {
  const kinds = (Object.keys(KIND) as MachineKind[]).map((k) => ({ k, n: items.filter((m) => m.kind === k).length })).filter((x) => x.n > 0 || x.k === value)
  if (kinds.length < 2 && !value) return null
  return (
    <div className="segmented" role="group" aria-label="Kind of machine">
      <button className={value ? '' : 'active'} aria-pressed={!value} onClick={() => onChange(null)}>All {items.length}</button>
      {kinds.map(({ k, n }) => <button key={k} className={value === k ? 'active' : ''} aria-pressed={value === k} onClick={() => onChange(k)}>{KIND[k].label} {n}</button>)}
    </div>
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
                and the next “Roll out” or “Infrastructure only” will {vm.started ? 'start it again' : 'stop it again'}.</span>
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
  const failing = open.filter((c) => !c.warn_only).length
  if (open.length === 0) return <p className="small"><Led tone="ok" /> All {checks.length} readiness checks pass. Proxer can create machines.</p>
  return (
    <div className="readiness">
      <div className="small">{failing > 0
        ? <strong>{failing} of {checks.length} readiness checks fail</strong>
        : <><Led tone="ok" /> <strong>No readiness check fails.</strong> {open.length} {open.length === 1 ? 'warning' : 'warnings'} to look at</>} <span className="muted">(all checks: <a href="#/settings">Settings</a>)</span></div>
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

const STATE_WORD: Record<string, string> = { ok: 'running', off: 'stopped', busy: 'busy', warn: 'not as specified', bad: 'in an unknown state', none: 'not created',
  up: 'connected', away: 'not connected', lost: 'not reachable' }
/** The lamp of a state: those of a host have their own names, as "connected" is not "running". */
const STATE_TONE: Record<string, string> = { up: 'ok', away: 'none', lost: 'bad' }

/** The filter in words, for the note when nothing matches. */
function describe(f: MachineFilter) {
  const parts = [
    f.kind && `“${KIND[f.kind].label}”`, f.q.trim() && `the search “${f.q.trim()}”`, f.state && `“${STATE_WORD[f.state] ?? f.state}”`, f.drift && '“with drift”', f.updates && '“with updates”',
  ].filter(Boolean)
  return parts.join(' and ')
}

/**
 * The counters beside the page title: how many machines, what runs, what needs a look. Each one is a switch that
 * filters the list to those machines. The numbers always count all machines, so a set filter does not hide what else there is.
 */
function MachineCounters({ facts, shown, noStatus, filter, onFilter }: {
  facts: { kind: MachineKind; state: string; drift: number; updates: boolean }[]; shown: number; noStatus: boolean; filter: MachineFilter; onFilter: (f: MachineFilter) => void
}) {
  const n = (t: string) => facts.filter((m) => m.state === t).length
  const drifting = facts.filter((m) => m.drift > 0).length
  const pending = facts.filter((m) => m.updates).length
  const states = (['ok', 'off', 'busy', 'warn', 'bad', 'none', 'up', 'away', 'lost'] as const)
    .map((tone, i) => ({ tone, count: n(tone), label: tone === 'none' && noStatus ? 'without status' : STATE_WORD[tone], always: i === 0 && facts.some((m) => m.kind !== 'host') }))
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
      {states.map((s) => counter(s.tone, STATE_TONE[s.tone] ?? s.tone, s.count, s.label, filter.state === s.tone, { ...filter, state: filter.state === s.tone ? null : s.tone }))}
      {(drifting > 0 || filter.drift) && counter('drift', 'drift', drifting, 'with drift', filter.drift, { ...filter, drift: !filter.drift })}
      {(pending > 0 || filter.updates) && counter('updates', 'warn', pending, 'with updates', filter.updates, { ...filter, updates: !filter.updates })}
    </span>
  )
}
