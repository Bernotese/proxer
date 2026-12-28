import { ModIcon } from '../components/looks'
import { CatalogFilter } from '../components/CatalogFilter'
import { Fragment, useEffect, useState, type ReactNode } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { Badge, Card, CodeBlock, Empty, ErrorBox, Led, Modal } from '../components/ui'
import { HubStateBadge, HubUpdateBadge } from '../components/HubBits'
import { hubOf, plural, sourceLabel, useHubSources } from '../hub'
import { Icon, categoryLook } from '../components/icons'
import { InputField } from '../components/ModuleInputs'
import { ConnectInstead, useConnectable } from '../components/ConnectInstead'
import { EffectList, StepLink, StepTimeline, WhatItDoes, setsUp } from '../components/ModuleWork'
import UsageCard from '../components/UsageCard'
import { machineHref } from '../machines'
import { baseId, isStored, moduleKey, moduleLabel, pickable } from '../modules'
import { go } from '../router'
import { useRole } from '../me'
import AddToMachine from '../components/AddToMachine'
import DocsLink from '../components/DocsLink'
import { UsersEditor } from '../components/UsersEditor'
import { RollOutBaseline } from '../components/RolloutParts'
import type { Baseline, InputUse, Module, ModuleDetail, ModuleSelection, Variables } from '../types'
import { BaseSetup, HubModuleDialog, HubView, RemoveModuleDialog } from './Hub'
import { CopyExpr, ModuleValuesTable, SourceTag, ValueView, fmtValue, moduleColumns, varMachineHref, type ValueColumn } from './Variables'

/** Modules: the workspace's modules (baseline, cards, dependency map), the hub, and one module's page. */
export default function Modules({ selected }: { selected?: string }) {
  const [mods, setMods] = useState(() => seen<Module[]>('/api/modules'))
  const [error, setError] = useState<string | null>(null)
  const load = () => api.modules().then(setMods).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])
  // #/modules/~baseline opens the baseline editor, #/modules/~hub the hub (module ids cannot start with ~)
  // the area Users is part of Proxer, not a module with a page: it is edited with the baseline
  if (selected?.startsWith('proxer-users')) return <Overview mods={mods} error={error} reload={load} editBaseline />
  if (selected && !selected.startsWith('~')) return <ModulePage key={selected} id={selected} all={mods ?? []} />
  return <Overview mods={mods} error={error} reload={load} editBaseline={selected === '~baseline'} hub={selected === '~hub'} />
}

// --- overview -------------------------------------------------------------------------------
const CHECK_KINDS = ['http', 'tcp', 'service', 'command']
type Filter = 'all' | 'used' | 'unused' | 'baseline' | 'own' | 'modified' | 'updates' | 'issues'
type View = 'catalog' | 'matrix' | 'map'
const FILTERS: [Filter, string, (m: Module) => boolean][] = [
  ['all', 'All', () => true],
  ['used', 'In use', (m) => m.used_by.length > 0],
  ['unused', 'Unused', (m) => m.used_by.length === 0],
  ['baseline', 'Baseline', (m) => m.in_baseline],
  ['own', 'Own', (m) => hubOf(m).state === 'own'],
  ['modified', 'Modified', (m) => hubOf(m).state === 'modified'],
  ['updates', 'Update available', (m) => !!hubOf(m).update],
  ['issues', 'Needs attention', (m) => m.errors.length > 0 || m.drift_on.length > 0],
]

const VIEWS: [View, string, string][] = [['catalog', 'grid', 'Catalog'], ['matrix', 'server', 'By machine'], ['map', 'map', 'Dependencies']]

function Overview({ mods, error, reload, editBaseline, hub }: { mods: Module[] | null; error: string | null; reload: () => void; editBaseline?: boolean; hub?: boolean }) {
  const { canWrite, limited } = useRole()  // the hub is about every machine: closed to a limited account (access.py)
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('')
  const [filter, setFilter] = useState<Filter>('all')
  const [view, setView] = useState<View>('catalog')
  const every = mods ?? []
  // what Proxer adds by itself is no choice: a card only when there is something to do about it
  const list = every.filter((m) => !m.helper_for?.length || m.errors.length > 0 || m.drift_on.length > 0 || !!hubOf(m).update)
  const categories = [...new Set(list.map((m) => m.category))].sort()
  const test = FILTERS.find(([f]) => f === filter)![2]
  const matches = (m: Module) => test(m) && (!category || m.category === category)
    && (!query || `${m.name} ${m.id} ${m.description} ${m.category} ${Object.keys(m.inputs).join(' ')}`.toLowerCase().includes(query.toLowerCase()))
  const shown = list.filter(matches)
  const updates = list.filter((m) => hubOf(m).update).length
  const facts: { f: Filter; tone: 'ok' | 'warn' | 'bad'; count: number; label: string }[] = [
    { f: 'used', tone: 'ok', count: list.filter((m) => m.used_by.length).length, label: 'in use' },
    { f: 'updates', tone: 'warn', count: updates, label: updates === 1 ? 'with an update' : 'with updates' },
    { f: 'issues', tone: 'bad', count: list.filter((m) => m.errors.length > 0 || m.drift_on.length > 0).length, label: 'invalid or with drift' },
  ]
  const groups = [...new Set(shown.map((m) => m.category))].sort()

  return (
    <>
      <header className="page-head">
        <div>
          <div className="title-row">
            <h1>Modules</h1>
            {!hub && list.length > 0 && (
              <span className="page-facts" role="group" aria-label="Filter modules by state">
                {facts.filter((x) => x.count > 0 || filter === x.f).map((x) => (
                  <button key={x.f} type="button" className={`fact fact-switch${filter === x.f ? ' active' : ''}`} aria-pressed={filter === x.f}
                    title={filter === x.f ? 'Click to show all again.' : `Show only the modules ${x.label}`} onClick={() => setFilter(filter === x.f ? 'all' : x.f)}>
                    <Led tone={x.tone} /><strong>{x.count}</strong> {x.label}
                  </button>
                ))}
              </span>
            )}
          </div>
          <p>What sets up software on your machines. <DocsLink to="modules" /></p>
        </div>
        {canWrite && <button className="primary" onClick={() => go('/modules/new')}><Icon name="plus" /> New module</button>}
      </header>
      <ErrorBox error={error} />
      <div className="tabs" role="tablist">
        <a role="tab" aria-selected={!hub} className={hub ? 'tab' : 'tab active'} href="#/modules">In the workspace <span className="tab-count">{list.length}</span></a>
        {!limited && <a role="tab" aria-selected={!!hub} className={hub ? 'tab active' : 'tab'} href="#/modules/~hub"><Icon name="cloud" size={14} /> Hub
          {updates > 0 && <span className="badge upd-avail" title={`${plural(updates, 'module')} in the workspace ${updates === 1 ? 'has' : 'have'} a newer version in the hub`}>{plural(updates, 'update')}</span>}</a>}
      </div>
      {hub && !limited ? <HubView onChanged={reload} /> : <>
      {mods && !list.length && (
        <Card>
          <Empty title="No modules yet" action={!limited && <button onClick={() => go('/modules/~hub')}><Icon name="cloud" /> Browse the hub</button>}>
            Install them from the hub or write your own. Every machine should have the base setup below.
          </Empty>
        </Card>
      )}

      <BaselineCard mods={list} ready={!!mods} onSaved={reload} startEditing={editBaseline} />

      {list.length > 0 && (
        <CatalogFilter query={query} onQuery={setQuery} label="Search the modules" placeholder="Search name, description, input…"
          show={filter} onShow={(f) => setFilter(f as Filter)} options={FILTERS.map(([f, label, fn]) => [f, label, list.filter(fn).length])}
          category={category} onCategory={setCategory} categories={categories}>
          <div className="segmented" role="group" aria-label="View">
            {VIEWS.map(([v, icon, label]) => <button key={v} className={view === v ? 'active' : ''} aria-pressed={view === v} onClick={() => setView(v)}><Icon name={icon} size={14} /> {label}</button>)}
          </div>
        </CatalogFilter>
      )}

      {mods === null && <p className="muted">Loading…</p>}
      {mods && list.length > 0 && !shown.length && <p className="muted">No module matches. <button className="link" onClick={() => { setQuery(''); setFilter('all'); setCategory('') }}>Reset the filters</button></p>}
      {view === 'catalog' && groups.map((g) => {
        const [icon, color] = categoryLook(g)
        const inGroup = shown.filter((m) => m.category === g).sort((x, y) => x.name.localeCompare(y.name))
        return (
          <section key={g} className="mod-group">
            <h3 className="mod-group-head"><span className={`dot c-${color}`} /><Icon name={icon} size={14} /> {g} <span className="muted">{inGroup.length}</span></h3>
            <div className="mod-grid compact">{inGroup.map((m) => <ModuleCard key={m.id} m={m} />)}</div>
          </section>
        )
      })}
      {view === 'matrix' && <ModuleMatrix mods={every.filter(matches)} />}
      {view === 'map' && shown.length > 0 && <Card><DependencyMap mods={every.filter(matches)} /></Card>}
      </>}
    </>
  )
}

function SourceBadges({ m }: { m: Module }) {
  return (
    <>
      <HubStateBadge state={hubOf(m).state} />
      {hubOf(m).update && <HubUpdateBadge version={hubOf(m).update!} />}
      {m.in_baseline && <Badge tone="ok">baseline</Badge>}
      {m.errors.length > 0 && <Badge tone="bad">invalid</Badge>}
      {m.drift_on.length > 0 && <span className="badge drift">drift on {m.drift_on.length}</span>}
    </>
  )
}

/** A compact catalog entry: what it is, where it comes from, who uses it. */
function ModuleCard({ m }: { m: Module }) {
  const does = setsUp(m)
  const used = m.used_by.length
  return (
    <a className={m.errors.length ? 'mod-card compact invalid' : 'mod-card compact'} href={`#/modules/${encodeURIComponent(m.id)}`}>
      <div className="mod-card-head">
        <ModIcon m={m} size={16} />
        <div className="grow">
          <div className="row gap center"><strong className="ellipsis">{m.name}</strong><span className="muted small mono ellipsis">{m.id}</span></div>
          <div className="mod-line" title={m.description}>{m.description || <span className="muted">No description.</span>}</div>
        </div>
        <span className={used ? 'used-count' : 'used-count none'} title={used ? `Used by ${m.used_by.join(', ')}` : 'Not used by any machine'}>
          <Icon name="server" size={12} /> {used}
        </span>
      </div>
      {does && <div className="mod-does" title={does}>{does}</div>}
      <div className="mod-meta">
        <SourceBadges m={m} />
        {m.requires.map((r) => <span key={r} className="chip">needs {r}</span>)}
        {m.conflicts.map((r) => <span key={r} className="chip conflict">not with {r}</span>)}
        <span className="grow" />
        {m.ports.length > 0 && <span title="Ports"><Icon name="plug" size={12} />{m.ports.map((p) => p.port).join(', ')}</span>}
      </div>
    </a>
  )
}

// --- machines × modules ------------------------------------------------------------------------
/** Who runs what: a row per machine, a column per module in use; baseline vs own, values set, drift, problems. */
function ModuleMatrix({ mods }: { mods: Module[] }) {
  const [data, setData] = useState<Variables | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.variables().then(setData).catch((e) => setError(e.message)) }, [])
  if (error) return <ErrorBox error={error} />
  if (!data) return <p className="muted">Loading…</p>
  const cols = mods.filter((m) => m.used_by.length).sort((a, b) => a.order - b.order || a.name.localeCompare(b.name))
  const unused = mods.length - cols.length
  if (!data.machines.length) return <Card><p className="muted">No machines yet.</p></Card>
  return (
    <Card>
      <div className="matrix-legend muted small">
        <span><span className="mx-cell mx-baseline">B</span> from the baseline</span>
        <span><span className="mx-cell mx-vm">●</span> the machine's own</span>
        <span><span className="mx-cell mx-replaces">●</span> own, replaces the baseline's values</span>
        <span><span className="mx-cell mx-vm"><sup>2</sup></span> values set (not defaults)</span>
        <span><span className="mx-cell mx-vm drift">●</span> drift</span>
        <span><span className="mx-cell mx-vm bad">!</span> invalid or missing value</span>
      </div>
      <div className="var-scroll">
        <table className="matrix">
          <thead>
            <tr>
              <th className="mx-corner">Machine</th>
              {cols.map((m) => (
                <th key={m.id} className="mx-col"><a href={`#/modules/${encodeURIComponent(m.id)}`} title={m.description}>
                  <span className="mx-col-label">{m.name}</span></a></th>
              ))}
              <th className="mx-col"><span className="mx-col-label muted">modules</span></th>
            </tr>
          </thead>
          <tbody>
            {data.machines.map((vm) => (
              <tr key={vm.name}>
                <th className="mx-row"><a href={varMachineHref(vm)}>{vm.name}</a>
                  {vm.warnings.length > 0 && <span className="warn-text" title={vm.warnings.join('\n')}> <Icon name="alert" size={12} /></span>}
                  {!vm.baseline && <div className="muted small" title={vm.baseline_note}>no baseline</div>}</th>
                {cols.map((m) => {
                  const sels = vm.modules.filter((x) => baseId(x.module) === m.id)
                  const sel = sels.length > 1 ? { ...sels[0], inputs: sels.flatMap((x) => x.inputs), errors: sels.flatMap((x) => x.errors), drift: sels.reduce((n, x) => n + (x.drift ?? 0), 0) } : sels[0]
                  if (!sel) return <td key={m.id} className="mx-empty" />
                  const set = sel.inputs.filter((i) => i.source === 'machine' || i.source === 'baseline')
                  const bad = sel.errors.length > 0 || sel.inputs.some((i) => i.missing)
                  const kind = sel.origin === 'baseline' ? 'mx-baseline' : sel.overrides_baseline ? 'mx-replaces' : 'mx-vm'
                  const title = [`${m.name} on ${vm.name}${sels.length > 1 ? ` (${sels.length} copies)` : ''}`, sel.origin === 'baseline' ? 'from the baseline' : sel.overrides_baseline ? "machine's own, replaces the baseline" : "machine's own",
                    ...set.map((i) => `${i.key} = ${i.secret ? '(secret, set)' : fmtValue(i.value)} [${i.source}]`),
                    ...(sel.drift ? [`${plural(sel.drift, 'step')} drifted`] : []), ...sel.errors].join('\n')
                  return (
                    <td key={m.id}>
                      <a className={`mx-cell ${kind}${sel.drift ? ' drift' : ''}${bad ? ' bad' : ''}`} title={title}
                        href={`#/modules/${encodeURIComponent(m.id)}`}>
                        {bad ? '!' : sel.origin === 'baseline' ? 'B' : '●'}{set.length > 0 && <sup>{set.length}</sup>}
                      </a>
                    </td>
                  )
                })}
                <td className="muted small center-text">{vm.modules.length}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {unused > 0 && <p className="muted small">{unused} module{unused === 1 ? '' : 's'} in the filter {unused === 1 ? 'is' : 'are'} not used by any machine and not shown.</p>}
      <p className="muted small">Hover a cell for its values. All of them are under <a className="accent" href="#/variables/machine">Variables</a>.</p>
    </Card>
  )
}

// --- dependency map ---------------------------------------------------------------------------
/** Modules in columns by dependency depth, arrows from a module to what it needs. */
function DependencyMap({ mods }: { mods: Module[] }) {
  const byId = new Map(mods.map((m) => [m.id, m]))
  const depth = new Map<string, number>()
  const level = (id: string, seen: Set<string> = new Set()): number => {
    if (depth.has(id)) return depth.get(id)!
    if (seen.has(id)) return 0
    seen.add(id)
    const reqs = (byId.get(id)?.requires ?? []).filter((r) => byId.has(r))
    const d = reqs.length ? 1 + Math.max(...reqs.map((r) => level(r, seen))) : 0
    depth.set(id, d)
    return d
  }
  mods.forEach((m) => level(m.id))
  const cols: Module[][] = []
  mods.forEach((m) => { (cols[depth.get(m.id) ?? 0] ??= []).push(m) })
  cols.forEach((c) => c.sort((a, b) => a.order - b.order || a.name.localeCompare(b.name)))
  const W = 200, H = 46, GX = 90, GY = 16, PAD = 16
  const pos = new Map<string, { x: number; y: number }>()
  cols.forEach((c, ci) => c.forEach((m, ri) => pos.set(m.id, { x: PAD + ci * (W + GX), y: PAD + ri * (H + GY) })))
  const width = PAD * 2 + Math.max(1, cols.length) * W + Math.max(0, cols.length - 1) * GX + 60
  const height = PAD * 2 + Math.max(1, ...cols.map((c) => c.length)) * (H + GY) - GY
  const edges = mods.flatMap((m) => m.requires.filter((r) => pos.has(r)).map((r) => ({ from: m.id, to: r, kind: 'requires' })))
  const conflicts = mods.flatMap((m) => m.conflicts.filter((r) => pos.has(r) && m.id < r).map((r) => ({ from: m.id, to: r, kind: 'conflict' })))
  if (!mods.length) return <p className="muted">No modules.</p>
  return (
    <div className="dep-map">
      <div className="muted small dep-legend">
        <span><span className="legend-line" /> needs</span>
        <span><span className="legend-line dashed" /> conflicts</span>
        <span>Columns: modules on the left run first.</span>
      </div>
      <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`}>
        <defs>
          <marker id="arrowhead" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M0 0 10 5 0 10z" fill="var(--muted)" />
          </marker>
        </defs>
        {[...edges, ...conflicts].map((e) => {
          const a = pos.get(e.from)!, b = pos.get(e.to)!
          if (e.kind === 'conflict') {
            // A dashed arc on the right side of the boxes, so it never runs under them.
            const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x + W, y2 = b.y + H / 2
            const out = Math.max(x1, x2) + 28 + Math.abs(y2 - y1) / 10
            return <path key={`${e.from}-${e.to}-c`} d={`M${x1} ${y1} C${out} ${y1}, ${out} ${y2}, ${x2} ${y2}`} className="dep-edge conflict" />
          }
          const x1 = a.x, y1 = a.y + H / 2, x2 = b.x + W, y2 = b.y + H / 2
          const mx = (x1 + x2) / 2
          return <path key={`${e.from}-${e.to}`} d={`M${x1} ${y1} C${mx} ${y1}, ${mx} ${y2}, ${x2 + 2} ${y2}`} className="dep-edge" markerEnd="url(#arrowhead)" />
        })}
        {mods.map((m) => {
          const p = pos.get(m.id)!
          const [, color] = categoryLook(m.category, m.icon)
          return (
            <a key={m.id} href={`#/modules/${encodeURIComponent(m.id)}`}>
              <g className={`dep-node c-${color}`} transform={`translate(${p.x},${p.y})`}>
                <rect width={W} height={H} rx={9} />
                <rect width={5} height={H} rx={2} className="dep-accent" />
                <text x={16} y={19} className="dep-title">{m.name.length > 24 ? m.name.slice(0, 23) + '…' : m.name}</text>
                <text x={16} y={35} className="dep-sub">{m.category} · {m.used_by.length} machine{m.used_by.length === 1 ? '' : 's'}{m.in_baseline ? ' · baseline' : ''}</text>
              </g>
            </a>
          )
        })}
      </svg>
    </div>
  )
}

// --- baseline -------------------------------------------------------------------------------
function BaselineCard({ mods, ready, onSaved, startEditing }: { mods: Module[]; ready: boolean; onSaved: () => void; startEditing?: boolean }) {
  const { canWrite, limited } = useRole()
  const [b, setB] = useState<Baseline | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [secretsSet, setSecretsSet] = useState<string[]>([])
  const [editing, setEditing] = useState(!!startEditing)
  const load = () => api.baseline().then((r) => { setB(r.baseline); setSecretsSet(r.secrets_set) }).catch(() => {})
  useEffect(() => { load() }, [])
  if (!b || !ready || (!mods.length && !b.modules.length && !b.users?.length && !editing && (!canWrite || limited))) return null
  const byId = new Map(mods.map((m) => [m.id, m]))
  const ordered = [...b.modules].sort((x, y) => (byId.get(x.id)?.order ?? 50) - (byId.get(y.id)?.order ?? 50))
  return (
    <section className={b.enabled ? 'card baseline' : 'card baseline off'}>
      <div className="baseline-row">
        <h2><Icon name="shield" size={16} /> Baseline <span className="muted small">modules for every machine</span></h2>
        {!b.enabled && <Badge>off</Badge>}
        <div className="flow grow">
          {ordered.map((sel) => {
            const m = byId.get(sel.id)
            const set = Object.keys(sel.inputs).length
            return (
              <a key={moduleKey(sel)} className="chip" href={`#/modules/${encodeURIComponent(sel.id)}`} title={set ? `${plural(set, 'value')} set in the baseline` : undefined}>
                {m ? <ModIcon m={m} size={12} /> : <Icon name="alert" size={12} />} {moduleLabel(moduleKey(sel), m?.name)}
                {!m && <span className="warn-text">unknown module</span>}
              </a>
            )
          })}
          {!!b.users?.length && <button type="button" className="chip" onClick={() => canWrite && setEditing(true)}><Icon name="users" size={12} /> {plural(b.users.length, 'user')}</button>}
          <span className="muted small">{!b.enabled ? 'Machines get only their own modules.'
            : ordered.length ? 'on every machine, in this order, before its own'
              : 'No modules yet. Add those every machine should have.'}
            {b.exclude.length > 0 && <> Not on: {b.exclude.join(', ')}.</>}</span>
        </div>
        {canWrite && !limited && <BaseSetup inBaseline={b.modules.map((m) => m.id)} onDone={(m) => { setNote(m); load(); onSaved() }} />}
        {canWrite && <button className="small" onClick={() => setEditing(true)}><Icon name="edit" size={14} /> Edit baseline</button>}
      </div>
      {note && <p className="status-line ok-text" role="status"><Led tone="ok" /><span>{note}</span></p>}
      {!limited && <RollOutBaseline />}
      {editing && <BaselineEditor initial={b} mods={mods} secretsSet={secretsSet} onClose={() => { setEditing(false); if (startEditing) window.history.replaceState(null, '', '#/modules') }}
        onSaved={(nb, ss) => { setB(nb); setSecretsSet(ss); setEditing(false); if (startEditing) window.history.replaceState(null, '', '#/modules'); onSaved() }} />}
    </section>
  )
}

function BaselineEditor({ initial, mods, secretsSet, onClose, onSaved }: {
  initial: Baseline; mods: Module[]; secretsSet: string[]; onClose: () => void; onSaved: (b: Baseline, s: string[]) => void
}) {
  const [b, setB] = useState<Baseline>(structuredClone(initial))
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(initial.modules[0]?.id ?? null)
  const [machines, setMachines] = useState<string[]>([])
  useEffect(() => { api.machines().then((r) => setMachines(r.map((x) => x.name))).catch(() => {}) }, [])
  const has = (id: string) => b.modules.some((m) => m.id === id)
  const toggle = (id: string) => {
    setB({ ...b, modules: has(id) ? b.modules.filter((m) => m !== b.modules.find((x) => x.id === id)) : [...b.modules, { id, inputs: {} }] })
    if (!has(id)) setOpen(id)
  }
  const gone = initial.modules.filter((m) => !b.modules.some((x) => moduleKey(x) === moduleKey(m))).map((m) => moduleLabel(moduleKey(m), mods.find((x) => x.id === m.id)?.name))
  const setInput = (sel: ModuleSelection, key: string, v: unknown) =>
    setB({ ...b, modules: b.modules.map((m) => (m === sel ? { ...m, inputs: { ...m.inputs, [key]: v } } : m)) })
  const save = async () => {
    setError(null)
    try { const r = await api.saveBaseline(b); onSaved(r.baseline, r.secrets_set) } catch (e) { setError((e as Error).message) }
  }
  return (
    <Modal title="Edit baseline" onClose={onClose}>
        <p className="muted small">Every machine gets these modules. One that a machine lists itself is replaced there, with the machine's values. <DocsLink to="baseline" /></p>
        <ErrorBox error={error} />
        <label className="check"><input type="checkbox" checked={b.enabled} onChange={(e) => setB({ ...b, enabled: e.target.checked })} /> Baseline on</label>
        <h3 className="muted">Users</h3>
        <UsersEditor value={b.users} onChange={(users) => setB({ ...b, users })} />
        <h3 className="muted">Modules</h3>
        <div className="apps">
          {pickable(mods, initial.modules).map((m) => {
            const sel = b.modules.find((x) => x.id === m.id)
            const inputs = Object.entries(m.inputs)
            return (
              <div key={m.id} className={sel ? 'app selected' : 'app'}>
                <div className="app-head">
                  <input type="checkbox" checked={!!sel} onChange={() => toggle(m.id)} />
                  <ModIcon m={m} size={14} />
                  <div className="grow" onClick={() => sel && setOpen(open === m.id ? null : m.id)}>
                    <strong>{m.name}</strong> <span className="muted small">{m.category}</span>
                    <div className="muted small">{m.description}</div>
                  </div>
                  {sel && inputs.length > 0 && <button className="link small" onClick={() => setOpen(open === m.id ? null : m.id)}>{open === m.id ? 'Hide values' : `Values (${inputs.length})`}</button>}
                </div>
                <WhatItDoes m={m} />
                {sel && open === m.id && inputs.length > 0 && (
                  <div className="app-vars">
                    {inputs.map(([key, spec]) => (
                      <InputField key={key} name={key} module={sel.id} spec={spec} value={sel.inputs[key]}
                        isSet={isStored(secretsSet, sel, key)} onChange={(v) => setInput(sel, key, v)} />
                    ))}
                  </div>
                )}
              </div>
            )
          })}
        </div>
        {gone.length > 0 && <p className="status-line"><Led tone="warn" /><span>{gone.join(', ')} {gone.length === 1 ? 'stays' : 'stay'} installed where {gone.length === 1 ? 'it is' : 'they are'}. Leaving the baseline takes nothing off a machine. <DocsLink to="baseline" /></span></p>}
        {machines.length > 0 && <>
          <h3 className="muted">Not on these machines</h3>
          <div className="chips">
            {machines.map((n) => {
              const out = b.exclude.includes(n)
              return <button key={n} className={out ? 'pill active' : 'pill'} onClick={() => setB({ ...b, exclude: out ? b.exclude.filter((x) => x !== n) : [...b.exclude, n] })}>{out ? '✕ ' : ''}{n}</button>
            })}
          </div>
        </>}
        <div className="row gap modal-foot">
          <span className="grow" />
          <button onClick={onClose}>Cancel</button>
          <button className="primary" onClick={save}>Save & commit</button>
        </div>
    </Modal>
  )
}

// --- one module ---------------------------------------------------------------------------------
function ModulePage({ id, all }: { id: string; all: Module[] }) {
  const { canWrite, writes, limited } = useRole()
  const sources = useHubSources(limited)
  const connectable = useConnectable()
  const [m, setM] = useState<ModuleDetail | null>(null)
  const [vars, setVars] = useState<Variables | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [file, setFile] = useState('module.yaml')
  const [removing, setRemoving] = useState(false)
  const [updating, setUpdating] = useState(false)
  const [adding, setAdding] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const load = () => api.module(baseId(id)).then(setM).catch((e) => setError(e.message))
  useEffect(() => {
    load()
    api.variables().then(setVars).catch(() => {})
  }, [id])
  if (!m) return <><a className="muted small" href="#/modules">← Modules</a><ErrorBox error={error} />{!error && <p className="muted">Loading…</p>}</>

  const neededBy = all.filter((x) => x.requires.includes(m.id))
  const inputs = Object.entries(m.inputs)
  const handlers = Object.entries(m.handlers)
  const usage = vars ? moduleColumns(vars).get(m.id) : undefined
  const vaultRefs = usage?.meta.vault_refs ?? []
  const files: Record<string, string> = { 'module.yaml': m.yaml, ...Object.fromEntries(Object.entries(m.templates).map(([k, v]) => [`templates/${k}`, v])),
    ...Object.fromEntries(Object.entries(m.static_files).map(([k, v]) => [`files/${k}`, v])) }
  const hub = hubOf(m)
  const openStep = (n: number) => {
    const el = document.getElementById(`mod-step-${n}`) as HTMLDetailsElement | null
    if (!el) return
    el.open = true
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    el.querySelector('summary')?.focus({ preventScroll: true })
  }
  const sections: [string, string][] = [['about', 'What it does'], ['steps', `Steps (${m.step_info.length})`],
    ['inputs', `Inputs (${inputs.length})`], ['values', `Values on machines (${m.used_by.length})`], ...(m.checks?.length ? [['checks', `Service checks (${m.checks.length})`] as [string, string]] : []), ...(m.remove?.length ? [['remove', 'Removal'] as [string, string]] : []), ['files', 'Files']]
  return (
    <>
      <header className="page-head">
        <div className="mod-title">
          <a className="muted small" href="#/modules">← Modules</a>
          <div className="row gap center">
            <ModIcon m={m} size={24} />
            <div>
              <h1>{m.name}</h1>
              <div className="chips"><span className="muted small mono">{m.id}</span><SourceBadges m={m} /><ConnectInstead type={connectable('module', m.id)} /></div>
            </div>
          </div>
        </div>
        <div className="row gap wrap">
          {canWrite && <>
          <button onClick={() => go(`/modules/new/${encodeURIComponent(m.id)}`)} title="A new module that starts as a copy of this one"><Icon name="copy" size={14} /> Duplicate</button>
          <button className="danger" onClick={() => setRemoving(true)}><Icon name="trash" size={14} /> Remove</button>
          {hub.update && <button onClick={() => setUpdating(true)} title="Shows what changes before anything is written"><Icon name="download" size={14} /> Update to {hub.update}…</button>}
          <button onClick={() => go(`/modules/${encodeURIComponent(m.id)}/edit`)} title="Change the files of the module. One from the hub then counts as modified">
            <Icon name="edit" size={14} /> Edit source
          </button>
          </>}
          {/* one machine is enough for this: an account with some machines picks among its own */}
          {writes && !m.helper_for?.length && <button className="primary" onClick={() => setAdding(true)}><Icon name="plus" size={14} /> Add to a machine…</button>}
        </div>
      </header>
      {m.used_by.length > 0 && <RunsOn m={m} cols={usage?.cols ?? []} />}
      <ErrorBox error={error} />
      {note && <p className="status-line ok-text" role="status"><Led tone="ok" />{note}</p>}
      {hub.update && <p className="status-line warn-text"><Led tone="warn" />Version {hub.update} is in the hub; the workspace has {hub.version ?? m.version}.
        {canWrite ? <> <button className="link" onClick={() => setUpdating(true)}>See what changes</button></> : null}</p>}
      {adding && <AddToMachine module={m} onClose={() => setAdding(false)} />}
      {removing && <RemoveModuleDialog m={m} onClose={() => setRemoving(false)} onRemoved={() => go('/modules')} />}
      {updating && <HubModuleDialog id={m.id} version={hub.update ?? undefined} sources={sources} onClose={() => setUpdating(false)}
        onDone={(msg) => { setUpdating(false); setNote(msg); load() }} />}
      {m.errors.length > 0 && <div className="error">{m.errors.map((e) => <div key={e}>{e}</div>)}</div>}
      {m.warnings?.map((w) => <div key={w} className="warn small">{w}</div>)}
      <nav className="section-nav">
        {sections.map(([a, label]) => <a key={a} href={`#/modules/${encodeURIComponent(m.id)}`} onClick={(e) => { e.preventDefault(); document.getElementById(`mod-${a}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }}>{label}</a>)}
      </nav>

      <div className="mod-layout">
        <div className="stack">
          <section id="mod-about" className="card">
            <p className="lead">{m.description}</p>
            <h2>What it does on the machine</h2>
            <EffectList effects={m.effects ?? []} ports={m.ports} onStep={openStep} />
            {(m.effects ?? []).some((e) => e.kind === 'command' || e.kind === 'container') && <p className="muted small">A command can change more than its name says; the step shows it in full.</p>}
            {m.notes && <><h2>Notes</h2>{m.notes.split(/\n\s*\n/).map((para, i) => <p key={i} className="muted token">{para}</p>)}</>}
            {m.helper && <p className="muted">Apps can use this server: each gets a database and a user of its own, through the module {all.some((x) => x.id === m.helper) ? <a className="accent" href={`#/modules/${m.helper}`}>{m.helper}</a> : m.helper}. <DocsLink to="databaseModule" /></p>}
            {!!m.helper_for?.length && <p className="muted">Proxer adds it by itself. It belongs to {m.helper_for.map((id, i) => <Fragment key={id}>{i > 0 && ', '}{all.some((x) => x.id === id) ? <a className="accent" href={`#/modules/${id}`}>{id}</a> : id}</Fragment>)}.</p>}
            {m.homepage && <p className="small token"><Icon name="link" size={13} /> <a className="accent" href={m.homepage} target="_blank" rel="noreferrer">{m.homepage}</a></p>}
            <p className="muted small">{hub.state === 'hub' ? <>From the hub, unchanged.</>
              : hub.state === 'modified' ? <>From the hub, changed here. An update asks which version to keep.</>
                : <>A module of your own, in <code>modules/{m.id}/</code>.</>}</p>
          </section>

          <section id="mod-steps" className="card">
            <header className="card-head"><h2>How it runs</h2><span className="muted small">in this order; click a step for its code</span></header>
            <StepTimeline steps={m.step_info} inputs={m.inputs} anchor="mod-step" />
            {handlers.length > 0 && <>
              <h3 className="muted">At the end <span className="small">(only after a change)</span></h3>
              <StepTimeline steps={handlers.map(([k, s]) => ({ ...s, label: k }))} inputs={m.inputs} handler />
            </>}
          </section>

          <section id="mod-inputs" className="card">
            <header className="card-head"><h2>Inputs</h2><span className="muted small">set per machine or in the baseline; <Icon name="copy" size={11} /> copies <code>{'{{ inputs.<key> }}'}</code></span></header>
            {inputs.length === 0 ? <p className="muted small">No inputs: the module always does the same.</p> : (
              <div className="var-scroll">
                <table className="table var-table">
                  <thead><tr><th>Input</th><th>Type</th><th>Default</th><th>Rules</th><th>Used by</th></tr></thead>
                  <tbody>
                    {inputs.map(([k, v]) => {
                      const expr = `{{ inputs.${k} }}`
                      return (
                        <tr key={k}>
                          <td><div className="var-key">{v.label || k}{v.required && <span className="bad-text" title="required"> *</span>}</div>
                            <span className="nowrap"><code className="muted small" title={`In templates: ${expr}`}>{k}</code><CopyExpr expr={expr} /></span>{v.help && <div className="muted small">{v.help}</div>}</td>
                          <td><span className="type-tag">{v.type}</span>{v.type === 'secret' && <div className="muted small">outside git</div>}</td>
                          <td>{v.type === 'secret' ? <span className="muted small">—</span> : <ValueView value={v.default} />}</td>
                          <td className="small">
                            {v.required && <div>required</div>}
                            {v.options.length > 0 && <div>one of {v.options.map((o) => <code key={o}>{o}</code>).reduce<ReactNode[]>((acc, x, i) => (i ? [...acc, ' ', x] : [x]), [])}</div>}
                            {(v.min != null || v.max != null) && <div>{v.type === 'int' ? 'value' : 'length'} {v.min != null ? `≥ ${v.min}` : ''}{v.min != null && v.max != null ? ', ' : ''}{v.max != null ? `≤ ${v.max}` : ''}</div>}
                            {v.pattern && <div>matches <code className="rule-code">{v.pattern}</code></div>}
                            {!v.required && !v.options.length && v.min == null && v.max == null && !v.pattern && <span className="muted">—</span>}
                          </td>
                          <td className="small">{m.input_use && <UsedBy use={m.input_use[k]} onStep={openStep} />}</td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {vaultRefs.length > 0 && <p className="small muted"><Icon name="shield" size={12} /> Also reads from the secret store: {vaultRefs.map((r) => <code key={r}>{r}</code>)} · <a className="accent" href="#/secrets">Secrets</a></p>}
          </section>

          <section id="mod-values" className="card">
            <header className="card-head"><h2>Values on machines</h2><a className="muted small" href="#/variables/module">All variables</a></header>
            {!m.used_by.length && <p className="muted small">No machine uses this module yet. {writes && !m.helper_for?.length
              ? <><button className="link" onClick={() => setAdding(true)}>Add it to a machine</button>{m.in_baseline || !canWrite ? '' : <>, or put it in the <a href="#/modules/~baseline">baseline</a></>}.</>
              : <>It is added under Machines → a machine → Modules.</>}</p>}
            {usage && inputs.length > 0 && <>
              <ModuleValuesTable meta={usage.meta} cols={usage.cols} />
              <div className="var-legend muted small"><SourceTag source="default" /><SourceTag source="baseline" /><SourceTag source="machine" /><span>To change a value, click its column header.</span></div>
            </>}
            {usage && !inputs.length && <p className="muted small">The module has no inputs.</p>}
          </section>

          {!!m.checks?.length && (
            <section id="mod-checks" className="card">
              <header className="card-head"><h2>Service checks</h2><span className="muted small">asked after a run and then every few minutes</span></header>
              <ul className="svc-list">
                {m.checks.map((c, i) => {
                  const kind = CHECK_KINDS.find((k) => k in c) ?? ''
                  return <li key={i}><strong>{String(c.name ?? kind)}</strong> <span className="chip">{kind}</span> <code>{String(c[kind] ?? '')}</code></li>
                })}
              </ul>
            </section>
          )}

          {!!m.remove?.length && (
            <section id="mod-remove" className="card">
              <header className="card-head"><h2>Removal</h2><span className="muted small">what takes it off a machine</span></header>
              <ol className="small">{m.remove.map((s, i) => <li key={i}>{s}</li>)}</ol>
            </section>
          )}

          <section id="mod-files" className="card">
            <details>
              <summary className="card-head files-summary"><h2>Files</h2><span className="muted small">{Object.keys(files).length} file{Object.keys(files).length === 1 ? '' : 's'} · click to show</span></summary>
              <div className="tabs">
                {Object.keys(files).map((f) => <button key={f} className={file === f ? 'tab active' : 'tab'} onClick={() => setFile(f)}>{f}</button>)}
              </div>
              <CodeBlock code={files[file] ?? ''} />
            </details>
          </section>
        </div>

        <div className="stack sticky">
          <Card title="At a glance">
            <dl className="facts">
              <dt>Category</dt><dd>{m.category}</dd>
              <dt>Systems</dt><dd>{m.os.length ? m.os.join(', ') : 'any'}</dd>
              <dt>Run order</dt><dd>{m.order} <span className="muted small">(lower runs first)</span></dd>
              <dt>Version</dt><dd>{hub.version ?? m.version}{hub.update && <> <HubUpdateBadge version={hub.update} /></>}</dd>
              <dt>Source</dt><dd>{sourceLabel(hub.source, sources)} <HubStateBadge state={hub.state} /></dd>
              <dt>Per machine</dt><dd>{m.instances ? <>several copies, told apart by <code>{m.instances}</code></> : 'one copy'}</dd>
              {m.requires.length > 0 && <><dt>Needs</dt><dd className="chips">{m.requires.map((r) => <a key={r} className="chip" href={`#/modules/${r}`}>{r}</a>)}</dd></>}
              {neededBy.length > 0 && <><dt>Needed by</dt><dd className="chips">{neededBy.map((r) => <a key={r.id} className="chip" href={`#/modules/${r.id}`}>{r.id}</a>)}</dd></>}
              {m.conflicts.length > 0 && <><dt>Not with</dt><dd className="chips">{m.conflicts.map((c) => <a key={c} className="chip conflict" href={`#/modules/${c}`}>{c}</a>)}</dd></>}
            </dl>
          </Card>

          <Card title={`Used by (${m.used_by.length})`}>
            {m.used_by.length === 0 && <p className="muted small">No machine yet.</p>}
            <div className="chips">
              {m.used_by.map((n) => {
                const col = usage?.cols.find((c) => c.scope === 'machine' && c.label === n)
                const origin = col?.m.origin
                return <a key={n} className={m.drift_on.includes(n) ? 'chip drift-chip' : 'chip'} href={col?.href ?? machineHref(n)} title={origin === 'baseline' ? 'from the baseline' : origin?.startsWith('app:') ? `from the app ${origin.slice(4)}` : "the machine's own"}>
                  <Icon name={origin === 'baseline' ? 'shield' : origin?.startsWith('app:') ? 'grid' : 'server'} size={12} /> {n}{m.drift_on.includes(n) ? ' · drift' : ''}</a>
              })}
            </div>
            {m.in_baseline && <p className="muted small">In the baseline (<a className="accent" href="#/modules/~baseline">edit</a>).</p>}
          </Card>
          <UsageCard kind="module" id={m.id} title="Other references" quiet skip={['vm', 'host', 'module']} />
        </div>
      </div>
    </>
  )
}

const SHOWN = 8
/** The machines a module is on, by name, right under its title: the first thing somebody asks who came from a machine. */
function RunsOn({ m, cols }: { m: Module; cols: ValueColumn[] }) {
  const [all, setAll] = useState(false)
  const list = all ? m.used_by : m.used_by.slice(0, SHOWN), more = m.used_by.length - list.length
  return (
    <p className="runs-on"><span className="muted">On {plural(m.used_by.length, 'machine')}:</span>{' '}
      {list.map((n, i) => <span key={n}>{i > 0 && ', '}<a href={cols.find((c) => c.scope === 'machine' && c.label === n)?.href ?? machineHref(n)}>{n}</a>{m.drift_on.includes(n) && <span className="muted"> (<a href={`#/rollout/~drift/${encodeURIComponent(n)}`}>drift</a>)</span>}</span>)}
      {more > 0 && <> and <button className="link" onClick={() => setAll(true)}>{more} more</button></>}
    </p>
  )
}

/** Where a value goes: the steps, handlers and service checks that read this input. */
function UsedBy({ use, onStep }: { use?: InputUse; onStep: (n: number) => void }) {
  if (!use || !(use.steps.length || use.handlers.length || use.checks.length || use.remove)) return <span className="muted">no step reads it</span>
  return (
    <>
      {use.steps.map((n) => <div key={n}><StepLink n={n} onStep={onStep} /></div>)}
      {use.handlers.map((h) => <div key={h} className="muted">at the end: {h}</div>)}
      {use.checks.length > 0 && <div className="muted" title={use.checks.join('\n')}>{plural(use.checks.length, 'service check')}</div>}
      {use.remove && !use.steps.length && <div className="muted">removal</div>}
    </>
  )
}
