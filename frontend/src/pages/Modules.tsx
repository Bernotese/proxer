import { useEffect, useState } from 'react'
import { api } from '../api'
import { Badge, Card, CodeBlock, ErrorBox } from '../components/ui'
import { Icon, categoryLook, stepLook } from '../components/icons'
import { InputField } from '../components/ModuleInputs'
import { go } from '../router'
import type { Baseline, Module, ModuleDetail, StepInfo } from '../types'

/** Modules: overview (baseline, cards, dependency map) and one module's page. */
export default function Modules({ selected }: { selected?: string }) {
  const [mods, setMods] = useState<Module[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = () => api.modules().then(setMods).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])
  if (selected) return <ModulePage key={selected} id={selected} all={mods ?? []} />
  return <Overview mods={mods} error={error} reload={load} />
}

// --- overview -------------------------------------------------------------------------------
function Overview({ mods, error, reload }: { mods: Module[] | null; error: string | null; reload: () => void }) {
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('')
  const [view, setView] = useState<'cards' | 'map'>('cards')
  const list = mods ?? []
  const categories = [...new Set(list.map((m) => m.category))].sort()
  const shown = list.filter((m) => (!category || m.category === category)
    && (!query || `${m.name} ${m.id} ${m.description} ${m.category}`.toLowerCase().includes(query.toLowerCase())))
  const machines = new Set(list.flatMap((m) => m.used_by))
  const yours = list.filter((m) => m.source === 'workspace').length
  const invalid = list.filter((m) => m.errors.length).length
  const drifting = list.filter((m) => m.drift_on.length).length

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Modules</h1>
          <p className="muted">Building blocks that configure software on your machines. Each step checks first and only changes what differs, so a module can run again and again. Built-in modules ship with Proxer; yours live in the workspace under <code>modules/</code>.</p>
        </div>
        <button className="primary" onClick={() => go('/modules/new')}><Icon name="plus" /> New module</button>
      </header>
      <ErrorBox error={error} />

      <div className="tiles">
        <Tile label="Modules" value={list.length} sub={`${list.length - yours} built-in · ${yours} yours`} icon="puzzle" />
        <Tile label="In use" value={list.filter((m) => m.used_by.length).length} sub={`on ${machines.size} machine${machines.size === 1 ? '' : 's'}`} icon="server" />
        <Tile label="Baseline" value={list.filter((m) => m.in_baseline).length} sub="modules every machine gets" icon="shield" />
        <Tile label="Attention" value={invalid + drifting} sub={`${invalid} invalid · ${drifting} with drift`} icon="alert" tone={invalid + drifting ? 'warn' : undefined} />
      </div>

      <BaselineCard mods={list} onSaved={reload} />

      <div className="toolbar">
        <input className="search" placeholder="Search modules…" value={query} onChange={(e) => setQuery(e.target.value)} />
        <div className="chips">
          <button className={!category ? 'pill active' : 'pill'} onClick={() => setCategory('')}>All <span className="muted">{list.length}</span></button>
          {categories.map((c) => {
            const [icon, color] = categoryLook(c)
            return (
              <button key={c} className={category === c ? 'pill active' : 'pill'} onClick={() => setCategory(category === c ? '' : c)}>
                <span className={`dot c-${color}`} /> <Icon name={icon} size={13} /> {c} <span className="muted">{list.filter((m) => m.category === c).length}</span>
              </button>
            )
          })}
        </div>
        <div className="segmented">
          <button className={view === 'cards' ? 'active' : ''} onClick={() => setView('cards')}><Icon name="grid" size={14} /> Cards</button>
          <button className={view === 'map' ? 'active' : ''} onClick={() => setView('map')}><Icon name="map" size={14} /> Dependencies</button>
        </div>
      </div>

      {mods === null && <p className="muted">Loading…</p>}
      {view === 'cards' && (
        <div className="mod-grid">
          {shown.map((m) => <ModuleCard key={m.id} m={m} />)}
          {mods && !shown.length && <p className="muted">No module matches.</p>}
        </div>
      )}
      {view === 'map' && <Card><DependencyMap mods={shown} /></Card>}
    </>
  )
}

function Tile({ label, value, sub, icon, tone }: { label: string; value: number; sub: string; icon: string; tone?: 'warn' }) {
  return (
    <div className={tone ? `tile ${tone}` : 'tile'}>
      <div className="tile-icon"><Icon name={icon} size={18} /></div>
      <div>
        <div className="tile-value">{value}</div>
        <div className="tile-label">{label}</div>
        <div className="muted small">{sub}</div>
      </div>
    </div>
  )
}

export function ModIcon({ m, size = 20 }: { m: Pick<Module, 'category' | 'icon'>; size?: number }) {
  const [icon, color] = categoryLook(m.category, m.icon)
  return <span className={`mod-icon c-${color}`} style={{ width: size + 16, height: size + 16 }}><Icon name={icon} size={size} /></span>
}

function SourceBadges({ m }: { m: Module }) {
  return (
    <>
      {m.source === 'builtin' ? <Badge>built-in</Badge> : m.overrides ? <Badge tone="busy">your override</Badge> : <Badge tone="busy">yours</Badge>}
      {m.in_baseline && <Badge tone="ok">baseline</Badge>}
      {m.errors.length > 0 && <Badge tone="bad">invalid</Badge>}
      {m.drift_on.length > 0 && <span className="badge drift">drift on {m.drift_on.length}</span>}
    </>
  )
}

export function StepStrip({ steps }: { steps: StepInfo[] }) {
  return (
    <div className="step-strip" title={steps.map((s, i) => `${i + 1}. ${s.label}`).join('\n')}>
      {steps.map((s, i) => <span key={i} className={`seg c-${stepLook(s.kind)[1]}`} />)}
    </div>
  )
}

function ModuleCard({ m }: { m: Module }) {
  const inputs = Object.keys(m.inputs).length
  return (
    <a className="mod-card" href={`#/modules/${encodeURIComponent(m.id)}`}>
      <div className="mod-card-head">
        <ModIcon m={m} />
        <div className="grow">
          <strong>{m.name}</strong>
          <div className="muted small mono">{m.id}</div>
        </div>
      </div>
      <div className="chips"><SourceBadges m={m} /></div>
      <p className="mod-desc">{m.description || <span className="muted">No description.</span>}</p>
      <StepStrip steps={m.step_info} />
      <div className="mod-meta">
        <span><Icon name="list" size={13} />{m.step_info.length} step{m.step_info.length === 1 ? '' : 's'}</span>
        <span>{inputs} input{inputs === 1 ? '' : 's'}</span>
        {m.ports.length > 0 && <span><Icon name="plug" size={13} />{m.ports.map((p) => p.port).join(', ')}</span>}
        <span className="grow" />
        <span title={m.used_by.join(', ')}><Icon name="server" size={13} />{m.used_by.length}</span>
      </div>
      {(m.requires.length > 0 || m.conflicts.length > 0) && (
        <div className="chips small">
          {m.requires.map((r) => <span key={r} className="chip">needs {r}</span>)}
          {m.conflicts.map((r) => <span key={r} className="chip conflict">not with {r}</span>)}
        </div>
      )}
    </a>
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
function BaselineCard({ mods, onSaved }: { mods: Module[]; onSaved: () => void }) {
  const [b, setB] = useState<Baseline | null>(null)
  const [secretsSet, setSecretsSet] = useState<string[]>([])
  const [editing, setEditing] = useState(false)
  const load = () => api.baseline().then((r) => { setB(r.baseline); setSecretsSet(r.secrets_set) }).catch(() => {})
  useEffect(() => { load() }, [])
  if (!b) return null
  const byId = new Map(mods.map((m) => [m.id, m]))
  const ordered = [...b.modules].sort((x, y) => (byId.get(x.id)?.order ?? 50) - (byId.get(y.id)?.order ?? 50))
  return (
    <section className={b.enabled ? 'card baseline' : 'card baseline off'}>
      <div className="baseline-head">
        <div className="baseline-title">
          <span className="mod-icon c-green" style={{ width: 36, height: 36 }}><Icon name="shield" size={20} /></span>
          <div>
            <h3>Baseline</h3>
            <div className="muted small">{b.enabled ? 'Every machine gets these modules first, before its own.' : 'Off: machines only get their own modules.'}
              {b.exclude.length > 0 && <> Not on: {b.exclude.join(', ')}.</>}</div>
          </div>
        </div>
        <div className="row gap center">
          <Badge tone={b.enabled ? 'ok' : 'neutral'}>{b.enabled ? 'on' : 'off'}</Badge>
          <button onClick={() => setEditing(true)}><Icon name="edit" size={14} /> Edit baseline</button>
        </div>
      </div>
      <div className="flow">
        {ordered.map((sel, i) => {
          const m = byId.get(sel.id)
          const set = Object.keys(sel.inputs).length
          return (
            <div key={sel.id} className="flow-item">
              {i > 0 && <span className="flow-arrow"><Icon name="arrow" size={16} /></span>}
              <a className="flow-node" href={`#/modules/${encodeURIComponent(sel.id)}`}>
                {m ? <ModIcon m={m} size={14} /> : <Icon name="alert" />}
                <div>
                  <strong>{m?.name ?? sel.id}</strong>
                  <div className="muted small">{m ? `${m.step_info.length} steps` : 'unknown module'}{set ? ` · ${set} value${set === 1 ? '' : 's'} set` : ''}</div>
                </div>
              </a>
            </div>
          )
        })}
        {!ordered.length && <span className="muted small">No modules yet. Add the ones every machine should have, e.g. Base system.</span>}
      </div>
      {editing && <BaselineEditor initial={b} mods={mods} secretsSet={secretsSet} onClose={() => setEditing(false)}
        onSaved={(nb, ss) => { setB(nb); setSecretsSet(ss); setEditing(false); onSaved() }} />}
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
  useEffect(() => { api.vms().then((r) => setMachines(r.map((x) => x.vm.name))).catch(() => {}) }, [])
  const has = (id: string) => b.modules.some((m) => m.id === id)
  const toggle = (id: string) => {
    setB({ ...b, modules: has(id) ? b.modules.filter((m) => m.id !== id) : [...b.modules, { id, inputs: {} }] })
    if (!has(id)) setOpen(id)
  }
  const setInput = (id: string, key: string, v: unknown) =>
    setB({ ...b, modules: b.modules.map((m) => (m.id === id ? { ...m, inputs: { ...m.inputs, [key]: v } } : m)) })
  const save = async () => {
    setError(null)
    try { const r = await api.saveBaseline(b); onSaved(r.baseline, r.secrets_set) } catch (e) { setError((e as Error).message) }
  }
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="card modal" onClick={(e) => e.stopPropagation()}>
        <header className="card-head"><h3>Edit baseline</h3><button className="link" onClick={onClose}>Close</button></header>
        <p className="muted small">Saved to <code>baseline.yaml</code>. When a machine lists one of these modules itself, its own values win. A machine opts out under Machines → Modules.</p>
        <ErrorBox error={error} />
        <label className="check"><input type="checkbox" checked={b.enabled} onChange={(e) => setB({ ...b, enabled: e.target.checked })} /> Baseline on</label>
        <h4 className="muted">Modules</h4>
        <div className="apps">
          {mods.map((m) => {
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
                {sel && open === m.id && inputs.length > 0 && (
                  <div className="app-vars">
                    {inputs.map(([key, spec]) => (
                      <InputField key={key} name={key} spec={spec} value={sel.inputs[key]}
                        isSet={secretsSet.includes(`${m.id.replace(/-/g, '_')}_${key}`)} onChange={(v) => setInput(m.id, key, v)} />
                    ))}
                  </div>
                )}
              </div>
            )
          })}
        </div>
        {machines.length > 0 && <>
          <h4 className="muted">Not on these machines</h4>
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
      </div>
    </div>
  )
}

// --- one module ---------------------------------------------------------------------------------
function ModulePage({ id, all }: { id: string; all: Module[] }) {
  const [m, setM] = useState<ModuleDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [file, setFile] = useState('module.yaml')
  useEffect(() => { api.module(id).then(setM).catch((e) => setError(e.message)) }, [id])
  if (!m) return <><a className="muted small" href="#/modules">← Modules</a><ErrorBox error={error} />{!error && <p className="muted">Loading…</p>}</>

  const neededBy = all.filter((x) => x.requires.includes(m.id))
  const inputs = Object.entries(m.inputs)
  const handlers = Object.entries(m.handlers)
  const files: Record<string, string> = { 'module.yaml': m.yaml, ...Object.fromEntries(Object.entries(m.templates).map(([k, v]) => [`templates/${k}`, v])),
    ...Object.fromEntries(Object.entries(m.static_files).map(([k, v]) => [`files/${k}`, v])) }
  const remove = async () => {
    const msg = m.overrides ? `Delete your override of ${m.id}? The built-in module is used again.` : `Delete module ${m.id} from the workspace?`
    if (!confirm(msg)) return
    try { await api.deleteModule(m.id); go('/modules') } catch (e) { setError((e as Error).message) }
  }
  return (
    <>
      <header className="page-head">
        <div className="mod-title">
          <a className="muted small" href="#/modules">← Modules</a>
          <div className="row gap center">
            <ModIcon m={m} size={24} />
            <div>
              <h1>{m.name}</h1>
              <div className="chips"><span className="muted small mono">{m.id}</span><SourceBadges m={m} /></div>
            </div>
          </div>
        </div>
        <div className="row gap">
          <button onClick={() => go(`/modules/new/${encodeURIComponent(m.id)}`)} title="A new module that starts as a copy of this one"><Icon name="copy" size={14} /> Duplicate</button>
          {m.source === 'workspace' && <button className="danger" onClick={remove}><Icon name="trash" size={14} /> Delete</button>}
          <button className="primary" onClick={() => go(`/modules/${encodeURIComponent(m.id)}/edit`)}>
            <Icon name="edit" size={14} /> {m.source === 'builtin' ? 'Customize' : 'Edit'}
          </button>
        </div>
      </header>
      <ErrorBox error={error} />
      {m.errors.length > 0 && <div className="error">{m.errors.map((e) => <div key={e}>{e}</div>)}</div>}
      {m.source === 'builtin' && <p className="muted small status-line">Built-in module. <em>Customize</em> saves your copy under the same id in the workspace, which then replaces the built-in one.</p>}

      <div className="mod-layout">
        <div className="stack">
          <Card>
            <p className="lead">{m.description}</p>
            {m.notes && m.notes.split(/\n\s*\n/).map((para, i) => <p key={i} className="muted">{para}</p>)}
            {m.homepage && <p className="small"><Icon name="link" size={13} /> <a className="accent" href={m.homepage} target="_blank" rel="noreferrer">{m.homepage}</a></p>}
          </Card>

          <Card title="How it runs" actions={<span className="muted small">{m.step_info.length} steps, in this order</span>}>
            <StepTimeline steps={m.step_info} />
            {handlers.length > 0 && <>
              <h4 className="muted">Handlers <span className="small">(run once at the end, only when a step that notifies them changed something)</span></h4>
              <StepTimeline steps={handlers.map(([k, s]) => ({ ...s, label: `${k}: ${s.label}` }))} handler />
            </>}
          </Card>

          <Card title="Files" actions={<span className="muted small">{Object.keys(files).length} file{Object.keys(files).length === 1 ? '' : 's'}</span>}>
            <div className="tabs">
              {Object.keys(files).map((f) => <button key={f} className={file === f ? 'tab active' : 'tab'} onClick={() => setFile(f)}>{f}</button>)}
            </div>
            <CodeBlock code={files[file] ?? ''} />
          </Card>
        </div>

        <div className="stack">
          <Card title="At a glance">
            <dl className="facts">
              <dt>Category</dt><dd>{m.category}</dd>
              <dt>Systems</dt><dd>{m.os.length ? m.os.join(', ') : 'any'}</dd>
              <dt>Run order</dt><dd>{m.order} <span className="muted small">(lower runs first)</span></dd>
              <dt>Version</dt><dd>{m.version}</dd>
              {m.ports.length > 0 && <><dt>Ports</dt><dd className="chips">{m.ports.map((p) => <span key={`${p.port}${p.proto}`} className="chip">{p.port}/{p.proto ?? 'tcp'}{p.label ? ` ${p.label}` : ''}</span>)}</dd></>}
            </dl>
          </Card>

          <Card title="Dependencies">
            <div className="dep-mini">
              <div className="dep-col">
                <span className="muted small">Needs</span>
                {m.requires.length ? m.requires.map((r) => <a key={r} className="chip" href={`#/modules/${r}`}>{r}</a>) : <span className="muted small">nothing</span>}
              </div>
              <Icon name="arrow" />
              <div className="dep-col center-col"><ModIcon m={m} size={14} /><strong className="small">{m.id}</strong></div>
              <Icon name="arrow" />
              <div className="dep-col">
                <span className="muted small">Needed by</span>
                {neededBy.length ? neededBy.map((r) => <a key={r.id} className="chip" href={`#/modules/${r.id}`}>{r.id}</a>) : <span className="muted small">nothing</span>}
              </div>
            </div>
            {m.conflicts.length > 0 && <p className="small">Not together with: {m.conflicts.map((c) => <a key={c} className="chip conflict" href={`#/modules/${c}`}>{c}</a>)}</p>}
          </Card>

          <Card title={`Inputs (${inputs.length})`}>
            {inputs.length === 0 && <p className="muted small">No inputs: the module always does the same.</p>}
            <div className="input-list">
              {inputs.map(([k, v]) => (
                <div key={k} className="input-row">
                  <div className="row between center">
                    <span><strong>{v.label || k}</strong>{v.required && <span className="bad-text"> *</span>}</span>
                    <span className="type-tag">{v.type}</span>
                  </div>
                  <div className="muted small"><code>{k}</code>{v.type !== 'secret' && v.default !== null && v.default !== '' && <> · default <code>{JSON.stringify(v.default).slice(0, 50)}</code></>}</div>
                  {v.help && <div className="muted small">{v.help}</div>}
                  {(v.pattern || v.min != null || v.max != null || v.options.length > 0) && (
                    <div className="muted small">
                      {v.options.length > 0 && <>one of {v.options.join(', ')} </>}
                      {v.min != null && <>min {v.min} </>}{v.max != null && <>max {v.max} </>}
                      {v.pattern && <>pattern <code>{v.pattern}</code></>}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </Card>

          <Card title={`Used by (${m.used_by.length})`}>
            {m.used_by.length === 0 && <p className="muted small">No machine uses this module yet. Add it under Machines → a machine → Modules{m.in_baseline ? '' : ', or put it in the baseline'}.</p>}
            <div className="chips">
              {m.used_by.map((n) => <a key={n} className={m.drift_on.includes(n) ? 'chip drift-chip' : 'chip'} href={`#/vms/${n}`}><Icon name="server" size={12} /> {n}{m.drift_on.includes(n) ? ' · drift' : ''}</a>)}
            </div>
            {m.in_baseline && <p className="muted small">In the baseline, so every machine gets it.</p>}
          </Card>
        </div>
      </div>
    </>
  )
}

export function StepTimeline({ steps, handler }: { steps: StepInfo[]; handler?: boolean }) {
  return (
    <ol className={handler ? 'timeline handlers' : 'timeline'}>
      {steps.map((s, i) => {
        const [icon, color] = stepLook(s.kind)
        return (
          <li key={i}>
            <span className={`tl-icon c-${color}`}><Icon name={icon} size={14} /></span>
            <div className="tl-body">
              <div className="row gap center wrap">
                <strong>{s.label}</strong>
                <span className="type-tag">{s.kind || '?'}</span>
                {s.when && <span className="flag" title="Runs only when this is true"><Icon name="filter" size={11} /> when {s.when}</span>}
                {s.loop && <span className="flag"><Icon name="loop" size={11} /> loop</span>}
                {s.notify.map((n) => <span key={n} className="flag"><Icon name="bell" size={11} /> {n}</span>)}
                {!s.guarded && <span className="flag warn-flag" title="A command without creates/unless/onlyif runs every time and is not checked for drift"><Icon name="alert" size={11} /> runs every time</span>}
              </div>
              {s.main && s.main !== s.label && <code className="tl-main">{s.main}</code>}
            </div>
          </li>
        )
      })}
    </ol>
  )
}
