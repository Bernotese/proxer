import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { api } from '../api'
import DocsLink from '../components/DocsLink'
import { Card, ErrorBox } from '../components/ui'
import { copyText } from '../copy'
import { machineHref } from '../machines'
import { Icon, categoryLook } from '../components/icons'
import { baseId, moduleLabel } from '../modules'
import type { VarInput, VarMachine, VarModule, VarSource, Variables as VarsData } from '../types'

/** Variables: every value modules and templates see, where it comes from, read-only. */

type View = 'machine' | 'module' | 'all' | 'context'
type Scope = 'machine' | 'baseline' | 'settings'
const SOURCES: VarSource[] = ['default', 'baseline', 'machine', 'app', 'unset']
const SOURCE_LABEL: Record<VarSource, string> = { default: 'module default', baseline: 'baseline', machine: 'machine', app: 'app', unset: 'unset' }

/** A flat row of the "All values" table. */
type Row = {
  scope: Scope; owner: string; module: string; moduleName: string; input?: VarInput
  key: string; value: unknown; source: VarSource | 'setting'; expr: string; help: string; edit: string
}

// --- shared bits (also used on the module pages) --------------------------------------------
export function fmtValue(v: unknown): string {
  if (v === null || v === undefined || v === '') return ''
  if (Array.isArray(v)) return v.map((x) => (typeof x === 'object' ? JSON.stringify(x) : String(x))).join(', ')
  if (typeof v === 'object') return Object.keys(v).length ? JSON.stringify(v) : ''
  return String(v)
}

/** A value as it is used, or the secret's state. Long and multi-line values are cut, the full text is in the tooltip. */
export function ValueView({ input, value }: { input?: VarInput; value?: unknown }) {
  if (input?.secret) {
    return input.set
      ? <span className="var-secret" title={input.stored ? `Stored in ${input.stored}` : undefined}><Icon name="shield" size={12} /> set</span>
      : <span className={input.missing ? 'var-secret bad-text' : 'var-secret muted'}><Icon name="alert" size={12} /> {input.missing ? 'missing' : 'not set'}</span>
  }
  const v = input ? input.value : value
  const s = fmtValue(v)
  if (!s) return <span className={input?.missing ? 'bad-text small' : 'muted small'}>{input?.missing ? 'missing' : 'empty'}</span>
  const first = s.split('\n')[0]
  const cut = first.length > 70 ? `${first.slice(0, 68)}…` : first !== s ? `${first} …` : s
  return <code className={input?.templated ? 'var-val templated' : 'var-val'} title={s}>{cut}</code>
}

export function SourceTag({ source }: { source: VarSource | 'setting' }) {
  return <span className={`src src-${source}`}>{source === 'setting' ? 'setting' : SOURCE_LABEL[source]}</span>
}

export function CopyExpr({ expr }: { expr: string }) {
  const [done, setDone] = useState(false)
  return (
    <button className="icon-btn copy-expr" title={`Copy ${expr}`} onClick={(e) => {
      e.preventDefault(); e.stopPropagation()
      copyText(expr).then(() => { setDone(true); setTimeout(() => setDone(false), 1200) })
    }}>
      <Icon name={done ? 'check' : 'copy'} size={13} />
    </button>
  )
}

function ModBadge({ m }: { m: Pick<VarModule, 'category' | 'icon' | 'name' | 'module'> }) {
  const [icon, color] = categoryLook(m.category || 'other', m.icon)
  return (
    <a className="var-mod" href={`#/modules/${encodeURIComponent(m.module)}`}>
      <span className={`mod-icon c-${color}`} style={{ width: 24, height: 24 }}><Icon name={icon} size={13} /></span>
      <strong>{m.name}</strong> <span className="muted small mono">{m.module}</span>
    </a>
  )
}

const kindOf = (m: VarMachine) => (m.vm.some((f) => f.key === 'vm.kind' && f.value === 'host') ? 'host' : 'vm')
/** The editor of the machine these values belong to: a VM's or a physical host's page. */
export const varMachineHref = (m: VarMachine) => machineHref(m.name, kindOf(m))

/** Where a value is changed: the modules of its machine, the form of its app, the baseline. */
const editLink = (scope: Scope, owner: VarMachine | null, origin?: VarModule['origin']) =>
  origin?.startsWith('app:') ? `#/apps/${encodeURIComponent(origin.slice(4))}/edit`
    : scope === 'machine' && owner ? `${varMachineHref(owner)}/modules` : scope === 'baseline' ? '#/modules/~baseline' : '#/settings'

function flatten(d: VarsData): Row[] {
  const rows: Row[] = d.settings.map((s) => ({
    scope: 'settings', owner: 'proxer.yaml', module: '', moduleName: '', key: s.key, value: s.value, source: 'setting',
    expr: '', help: s.help, edit: '#/settings',
  }))
  const add = (scope: Scope, owner: string, m: VarModule, machine: VarMachine | null = null) => m.inputs.forEach((i) => rows.push({
    scope, owner, module: m.module, moduleName: m.name, input: i, key: i.key, value: i.value, source: i.source,
    expr: i.expr, help: i.help || i.label, edit: editLink(i.source === 'baseline' ? 'baseline' : scope, machine, i.source === 'app' ? m.origin : undefined),
  }))
  d.baseline.modules.forEach((m) => add('baseline', 'baseline.yaml', m))
  d.machines.forEach((vm) => vm.modules.forEach((m) => add('machine', vm.name, m, vm)))
  return rows
}

const matches = (q: string, ...parts: unknown[]) => !q || parts.map(fmtValue).join(' ').toLowerCase().includes(q.toLowerCase())

/** Where a value comes from. The last one that says something wins: default, baseline, machine. */
const SOURCE_HELP: Record<VarSource, string> = {
  default: "Not set anywhere: the module's default", baseline: 'Set in baseline.yaml', machine: "Set in the machine's file in vms/ or hosts/. Wins over the baseline",
  app: 'Set by an app', unset: 'No value at all',
}

// --- page -------------------------------------------------------------------------------------
export default function Variables({ view: initial }: { view?: string }) {
  const [data, setData] = useState<VarsData | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [view, setViewState] = useState<View>((['machine', 'module', 'all', 'context'] as View[]).includes(initial as View) ? initial as View : 'machine')
  const [query, setQuery] = useState('')
  const [sources, setSources] = useState<Set<VarSource>>(new Set())
  const [onlyOverrides, setOnlyOverrides] = useState(false)
  const [secretsOnly, setSecretsOnly] = useState(false)
  useEffect(() => { api.variables().then(setData).catch((e) => setError(e.message)) }, [])
  const setView = (v: View) => { setViewState(v); window.history.replaceState(null, '', `#/variables/${v}`) }

  const rows = useMemo(() => (data ? flatten(data) : []), [data])
  const keep = (i: VarInput, ...context: unknown[]) =>
    (!sources.size || sources.has(i.source)) && (!onlyOverrides || (i.source !== 'default' && i.source !== 'unset'))
    && (!secretsOnly || i.secret) && matches(query, i.key, i.label, i.secret ? '' : i.value, ...context)

  const counts = useMemo(() => {
    const c: Record<string, number> = { default: 0, baseline: 0, machine: 0, app: 0, unset: 0, secret: 0, missing: 0 }
    rows.forEach((r) => { if (r.input) { c[r.input.source]++; if (r.input.secret) c.secret++; if (r.input.missing) c.missing++ } })
    return c
  }, [rows])

  const toggleSource = (s: VarSource) => {
    const n = new Set(sources)
    if (n.has(s)) n.delete(s); else n.add(s)
    setSources(n)
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Variables</h1>
          <p className="muted">Every value your modules get, and where it is set. <DocsLink to="variables" /></p>
        </div>
      </header>
      <ErrorBox error={error} />
      {!data && !error && <p className="muted">Loading…</p>}
      {data && <>
        <div className="toolbar var-toolbar">
          <div className="segmented">
            {([['machine', 'server', 'By machine'], ['module', 'puzzle', 'By module'], ['all', 'list', 'All values'], ['context', 'code', 'Settings & templates']] as const).map(([v, icon, label]) => (
              <button key={v} className={view === v ? 'active' : ''} onClick={() => setView(v)}><Icon name={icon} size={14} /> {label}</button>
            ))}
          </div>
          {view !== 'context' && <>
            <input className="search" aria-label="Search the variables" placeholder="Search key, value, machine…" value={query} onChange={(e) => setQuery(e.target.value)} />
            <div className="chips">
              {SOURCES.filter((s) => counts[s] > 0 || sources.has(s)).map((s) => (
                <button key={s} title={SOURCE_HELP[s]} aria-pressed={sources.has(s)} className={sources.has(s) ? 'pill active' : 'pill'} onClick={() => toggleSource(s)}>
                  <span className={`dot src-dot-${s}`} /> {SOURCE_LABEL[s]} <span className="muted">{counts[s]}</span>
                </button>
              ))}
              <button className={secretsOnly ? 'pill active' : 'pill'} onClick={() => setSecretsOnly(!secretsOnly)}><Icon name="shield" size={12} /> secrets <span className="muted">{counts.secret}</span></button>
              <label className="check small"><input type="checkbox" checked={onlyOverrides} onChange={(e) => setOnlyOverrides(e.target.checked)} /> Only values set somewhere</label>
            </div>
            <details className="var-sources small muted">
              <summary>What the sources mean</summary>
              <ul className="plain-list">{SOURCES.map((s) => <li key={s}><strong>{SOURCE_LABEL[s]}:</strong> {SOURCE_HELP[s]}</li>)}</ul>
            </details>
          </>}
        </div>
        {counts.missing > 0 && view !== 'context' && (
          <p className="warn small"><Icon name="alert" size={13} /> {counts.missing} required value{counts.missing === 1 ? ' is' : 's are'} missing. Filter for <button className="link small" onClick={() => { setSources(new Set(['unset'])); setOnlyOverrides(false) }}>unset</button> to find {counts.missing === 1 ? 'it' : 'them'}.</p>
        )}

        {view === 'machine' && <ByMachine data={data} keep={keep} filtered={!!query || sources.size > 0 || onlyOverrides || secretsOnly} />}
        {view === 'module' && <ByModule data={data} keep={keep} />}
        {view === 'all' && <AllValues rows={rows.filter((r) => (r.input ? keep(r.input, r.owner, r.module, r.moduleName)
          : !sources.size && !onlyOverrides && !secretsOnly && matches(query, r.key, r.value, r.owner, r.help)))} />}
        {view === 'context' && <Context data={data} />}
      </>}
    </>
  )
}

// --- by machine -------------------------------------------------------------------------------
function InputTable({ inputs, scope, owner, origin }: { inputs: VarInput[]; scope: Scope; owner: VarMachine; origin?: VarModule['origin'] }) {
  return (
    <table className="table fold var-table">
      <thead><tr><th>Input</th><th>Value</th><th>Source</th><th className="var-expr-col">Use in templates</th></tr></thead>
      <tbody>
        {inputs.map((i) => (
          <tr key={i.key}>
            <td><div className="var-key">{i.label}{i.required && <span className="bad-text"> *</span>}</div><code className="muted small">{i.key}</code> <span className="type-tag">{i.type}</span></td>
            <td><ValueView input={i} />
              {i.secret && i.set && i.stored && <div className="muted small">in <code>{i.stored}</code>{i.vault_entry && <> · <a className="accent" href={`#/secrets/${i.vault_entry}`}>open</a></>}</div>}
              {!i.secret && i.source !== 'default' && i.default !== null && i.default !== '' && <div className="muted small">default <code>{fmtValue(i.default)}</code></div>}
            </td>
            <td><SourceTag source={i.source} /> {i.source !== 'default' && i.source !== 'unset' && <a className="muted small" href={editLink(i.source === 'baseline' ? 'baseline' : scope, owner, i.source === 'app' ? origin : undefined)}>{i.source === 'app' ? 'edit the app' : 'edit'}</a>}</td>
            <td className="var-expr-col"><code className="small">{i.expr}</code><CopyExpr expr={i.expr} /></td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function ModuleBlock({ m, inputs, scope, owner, note }: { m: VarModule; inputs: VarInput[]; scope: Scope; owner: VarMachine; note?: ReactNode }) {
  return (
    <div className="var-block">
      <div className="var-block-head">
        <ModBadge m={m} />
        {note}
        {m.drift ? <span className="badge drift">≠ drift {m.drift}</span> : null}
        {m.vault_refs.length > 0 && <a className="chip" href="#/secrets" title="Read from the secret store with secret('…')"><Icon name="shield" size={11} /> {m.vault_refs.join(', ')}</a>}
        <span className="grow" />
        <span className="muted small">{m.inputs.length} input{m.inputs.length === 1 ? '' : 's'}{inputs.length !== m.inputs.length ? `, ${inputs.length} shown` : ''}</span>
      </div>
      {m.errors.length > 0 && <div className="error inline small">{m.errors.join('; ')}</div>}
      {inputs.length > 0 && <div className="var-scroll"><InputTable inputs={inputs} scope={scope} owner={owner} origin={m.origin} /></div>}
    </div>
  )
}

/** One block for each machine. A list of several starts closed, with what is set there in the header; a filter opens what it finds. */
function ByMachine({ data, keep, filtered }: { data: VarsData; keep: (i: VarInput, ...ctx: unknown[]) => boolean; filtered: boolean }) {
  const [flipped, setFlipped] = useState<Set<string>>(new Set())  // the blocks somebody opened or closed by hand
  const [was, setWas] = useState(filtered)
  if (was !== filtered) { setWas(filtered); setFlipped(new Set()) }
  const openFirst = filtered || data.machines.length === 1
  const toggle = (name: string) => {
    const n = new Set(flipped)
    if (n.has(name)) n.delete(name); else n.add(name)
    setFlipped(n)
  }
  if (!data.machines.length) return <Card><p className="muted">No machines yet. Values appear here once a machine has modules.</p></Card>
  const lacking = (vm: VarMachine) => vm.modules.reduce((n, m) => n + m.inputs.filter((i) => i.missing).length, 0)
  const machines = [...data.machines].sort((a, b) => Number(lacking(b) > 0) - Number(lacking(a) > 0))
  return (
    <div className="card var-list">
      {machines.map((vm) => {
        const mods = vm.modules.map((m) => ({ m, inputs: m.inputs.filter((i) => keep(i, vm.name, m.module, m.name)) }))
        const shown = mods.filter((x) => x.inputs.length || !x.m.inputs.length)
        const total = mods.reduce((n, x) => n + x.inputs.length, 0)
        if (filtered && !total) return null
        const collapsed = flipped.has(vm.name) === openFirst
        const own = vm.modules.reduce((n, m) => n + m.inputs.filter((i) => i.source === 'machine').length, 0)
        const missing = lacking(vm)
        return (
          <section key={vm.name} className="var-machine">
            <header className="var-machine-head">
              <Icon name={kindOf(vm) === 'host' ? 'host' : 'server'} size={18} />
              <a href={varMachineHref(vm)}><h2>{vm.name}</h2></a>
              {vm.description && <span className="muted small ellipsis">{vm.description}</span>}
              <span className="grow" />
              {missing > 0 && <span className="badge bad">{missing} missing</span>}
              {!vm.baseline && <span className="badge" title={vm.baseline_note}>no baseline · {vm.baseline_note}</span>}
              <span className="muted small">{vm.modules.length} module{vm.modules.length === 1 ? '' : 's'} · {total} value{total === 1 ? '' : 's'}{own > 0 && ` · ${own} set here`}</span>
              <button className="icon-btn" aria-expanded={!collapsed} aria-label={`Values of ${vm.name}`} title={collapsed ? 'Show the values' : 'Hide the values'} onClick={() => toggle(vm.name)}><Icon name={collapsed ? 'down' : 'up'} size={16} /></button>
            </header>
            {!collapsed && <>
              {vm.warnings.length > 0 && <div className="warn small">{vm.warnings.map((w) => <div key={w}><Icon name="alert" size={12} /> {w}</div>)}</div>}
              {!vm.modules.length && <p className="muted small">No modules on this machine.</p>}
              {shown.map(({ m, inputs }) => (
                <ModuleBlock key={m.module} m={m} inputs={inputs} scope="machine" owner={vm}
                  note={m.origin === 'baseline' ? <span className="badge ok">from baseline</span>
                    : m.overrides_baseline ? <span className="badge busy" title="This machine lists the module itself: its values replace the baseline's">replaces baseline</span> : null} />
              ))}
              {vm.modules.length > 0 && !shown.length && <p className="muted small">Nothing matches the filter.</p>}
            </>}
          </section>
        )
      })}
      {filtered && !machines.some((vm) => vm.modules.some((m) => m.inputs.some((i) => keep(i, vm.name, m.module, m.name)))) && <p className="muted">Nothing matches the filter.</p>}
    </div>
  )
}

// --- by module --------------------------------------------------------------------------------
export type ValueColumn = { label: string; href: string; scope: Scope; m: VarModule }

/** Columns for one module: the baseline (when it is in there) and every machine that runs it. */
export function moduleColumns(data: VarsData): Map<string, { meta: VarModule; cols: ValueColumn[] }> {
  const groups = new Map<string, { meta: VarModule; cols: ValueColumn[] }>()
  const add = (label: string, href: string, scope: Scope, m: VarModule) => {
    const id = baseId(m.module)
    const g = groups.get(id) ?? { meta: { ...m, module: id }, cols: [] }
    g.cols.push({ label: moduleLabel(m.module.replace(id, label), label), href, scope, m })
    groups.set(id, g)
  }
  data.baseline.modules.forEach((m) => add('baseline', '#/modules/~baseline', 'baseline', m))
  data.machines.forEach((vm) => vm.modules.forEach((m) => add(vm.name, varMachineHref(vm), 'machine', m)))
  return groups
}

/** Rows are a module's inputs, columns its default, the baseline and every machine that runs it. */
export function ModuleValuesTable({ meta, cols, keys }: { meta: VarModule; cols: ValueColumn[]; keys?: string[] }) {
  const shown = keys ?? meta.inputs.map((i) => i.key)
  return (
    <div className="var-scroll">
      <table className="table var-table var-matrix">
        <thead>
          <tr>
            <th>Input</th><th>Default</th>
            {cols.map((c) => <th key={c.label}><a href={c.href}>{c.scope === 'baseline' && <><Icon name="shield" size={12} /> </>}{c.label}</a></th>)}
          </tr>
        </thead>
        <tbody>
          {shown.map((k) => {
            const spec = meta.inputs.find((i) => i.key === k)!
            return (
              <tr key={k}>
                <td className="var-matrix-key"><div className="var-key">{spec.label}</div><span className="nowrap"><code className="muted small">{k}</code><CopyExpr expr={spec.expr} /></span></td>
                <td>{spec.secret ? <span className="muted small">—</span> : <span className="muted"><ValueView value={spec.default} /></span>}</td>
                {cols.map((c) => {
                  const i = c.m.inputs.find((x) => x.key === k)
                  return <td key={c.label} className={i ? `cell-${i.source}` : ''}>{i ? <ValueView input={i} /> : ''}</td>
                })}
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function ByModule({ data, keep }: { data: VarsData; keep: (i: VarInput, ...ctx: unknown[]) => boolean }) {
  const list = [...moduleColumns(data).values()].sort((a, b) => a.meta.name.localeCompare(b.meta.name))
  if (!list.length) return <Card><p className="muted">No module is in use yet.</p></Card>
  return (
    <div className="stack">
      {list.map(({ meta, cols }) => {
        const keys = meta.inputs.map((i) => i.key).filter((k) => cols.some((c) => {
          const i = c.m.inputs.find((x) => x.key === k)
          return i && keep(i, c.label, meta.module, meta.name)
        }))
        if (meta.inputs.length && !keys.length) return null
        const machines = new Set(cols.filter((c) => c.scope === 'machine').map((c) => c.href)).size
        return (
          <section key={meta.module} className="card">
            <div className="var-block-head">
              <ModBadge m={meta} />
              <span className="grow" />
              <span className="muted small">on {machines} machine{machines === 1 ? '' : 's'}</span>
            </div>
            {!meta.inputs.length ? <p className="muted small">No inputs.</p> : <ModuleValuesTable meta={meta} cols={cols} keys={keys} />}
          </section>
        )
      })}
    </div>
  )
}

// --- all values -------------------------------------------------------------------------------
function AllValues({ rows }: { rows: Row[] }) {
  const [limit, setLimit] = useState(300)
  return (
    <Card>
      <div className="var-scroll">
        <table className="table fold var-table">
          <thead><tr><th>Scope</th><th>Where</th><th>Module</th><th>Key</th><th>Value</th><th>Source</th><th>Expression</th><th><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>
            {rows.slice(0, limit).map((r, n) => (
              <tr key={n}>
                <td><span className={`scope scope-${r.scope}`}>{r.scope}</span></td>
                <td className="small">{r.scope === 'machine' ? <a className="accent" href={r.edit}>{r.owner}</a> : <code>{r.owner}</code>}</td>
                <td className="small">{r.module ? <a href={`#/modules/${encodeURIComponent(r.module)}`}>{moduleLabel(r.module, r.moduleName)}</a> : null}</td>
                <td><code>{r.key}</code>{r.help && <div className="muted small">{r.help}</div>}</td>
                <td>{r.input ? <ValueView input={r.input} /> : <ValueView value={r.value} />}</td>
                <td><SourceTag source={r.source} /></td>
                <td>{r.expr && <span className="nowrap"><code className="small">{r.expr}</code><CopyExpr expr={r.expr} /></span>}</td>
                <td><a className="muted small" href={r.input?.secret ? `#/secrets/${r.input.vault_entry ?? ''}` : r.edit}>{r.input?.secret ? 'secrets' : 'edit'}</a></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!rows.length && <p className="muted">Nothing matches.</p>}
      {rows.length > limit && <button className="link small" onClick={() => setLimit(limit + 300)}>Show more ({rows.length - limit} left)</button>}
      <p className="muted small">{rows.length} value{rows.length === 1 ? '' : 's'}</p>
    </Card>
  )
}

// --- settings and template context ------------------------------------------------------------
function Context({ data }: { data: VarsData }) {
  const [machine, setMachine] = useState<string>(data.machines[0]?.name ?? '')
  const vm: VarMachine | undefined = data.machines.find((m) => m.name === machine)
  const doc = (k: string) => `{{ ${k} }}`
  return (
    <div className="split">
      <div className="stack">
        <Card title="What a module can read" actions={<a className="muted small" href="#/modules">Modules</a>}>
          <p className="muted small">In <code>module.yaml</code> and in <code>templates/*.j2</code>.</p>
          <div className="var-scroll"><table className="table var-table">
            <tbody>
              {[...data.context, ...data.facts].map((c) => (
                <tr key={c.key}>
                  <td className="nowrap"><code>{c.key}</code>{!c.key.includes('<') && <CopyExpr expr={doc(c.key)} />}</td>
                  <td><span className="type-tag">{c.type}</span></td>
                  <td className="muted small">{c.help}</td>
                </tr>
              ))}
              <tr>
                <td className="nowrap"><code>secret('name')</code><CopyExpr expr="{{ secret('name') }}" /></td>
                <td><span className="type-tag">string</span></td>
                <td className="muted small">A value from the secret store (<a className="accent" href="#/secrets">Secrets</a>); never written to logs</td>
              </tr>
            </tbody>
          </table></div>
          <p className="muted small">Facts are read from the guest at the start of every run.</p>
        </Card>
        <Card title="Settings" actions={<a className="muted small" href="#/settings">Edit settings</a>}>
          <p className="muted small">From <code>proxer.yaml</code>.</p>
          <div className="var-scroll"><table className="table var-table">
            <tbody>
              {data.settings.map((s) => (
                <tr key={s.key}>
                  <td><code>{s.key}</code><div className="muted small">{s.help}</div></td>
                  <td><ValueView value={s.value} /></td>
                </tr>
              ))}
            </tbody>
          </table></div>
        </Card>
      </div>
      <Card title="vm.* per machine" actions={data.machines.length > 0 && (
        <select className="narrow-select" value={machine} onChange={(e) => setMachine(e.target.value)}>
          {data.machines.map((m) => <option key={m.name}>{m.name}</option>)}
        </select>)}>
        {!vm && <p className="muted small">No machines yet.</p>}
        {vm && <>
          <p className="muted small">What <code>vm</code> holds on <a className="accent" href={varMachineHref(vm)}>{vm.name}</a>: its spec plus <code>vm.address</code>.</p>
          <div className="var-scroll"><table className="table var-table">
            <tbody>
              {vm.vm.map((p) => {
                const expr = `{{ ${p.key} }}`
                return (
                  <tr key={p.key}>
                    <td className="nowrap"><code>{p.key}</code><CopyExpr expr={expr} /></td>
                    <td><ValueView value={p.value} /></td>
                  </tr>
                )
              })}
            </tbody>
          </table></div>
        </>}
      </Card>
    </div>
  )
}
