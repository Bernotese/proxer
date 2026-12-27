import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { api } from '../api'
import { Badge, Card, ErrorBox, Field, ListInput, ReadOnlyNote, textToList } from '../components/ui'
import { ICON_NAMES, Icon, categoryLook, stepLook } from '../components/icons'
import { go, useDirtyGuard } from '../router'
import { useRole } from '../me'
import type { InputType, Module, ModuleCheck, ModuleInput, ModuleSpec, Port, RawStep, StepParam, StepTypes } from '../types'
import { ModIcon } from '../components/looks'
import { EffectList, StepTimeline } from '../components/ModuleWork'

type Draft = {
  id: string; name: string; description: string; notes: string; category: string; icon: string; homepage: string
  version: number | string; min_proxer: string; os: string[]; requires: string[]; conflicts: string[]; order: number; ports: Port[]
  inputs: [string, ModuleInput][]; steps: RawStep[]; handlers: [string, RawStep][]; checks: RawStep[]
  instances: string; remove: RawStep[]
}
type Tab = 'general' | 'inputs' | 'steps' | 'handlers' | 'checks' | 'remove' | 'files' | 'yaml'
const COMMON = ['name', 'when', 'loop', 'notify', 'register']
const INPUT_TYPES: InputType[] = ['string', 'text', 'int', 'bool', 'list', 'choice', 'secret']
const OSES = ['ubuntu', 'debian']

const blank = (): Draft => ({
  id: '', name: '', description: '', notes: '', category: 'Other', icon: '', homepage: '', version: '1.0.0', min_proxer: '', os: ['ubuntu', 'debian'],
  requires: [], conflicts: [], order: 50, ports: [], inputs: [], steps: [], handlers: [], checks: [], instances: '', remove: [],
})
const newInput = (): ModuleInput => ({ type: 'string', label: '', help: '', default: '', options: [], required: false })

function fromSpec(s: ModuleSpec): Draft {
  return {
    ...blank(), ...s, description: s.description ?? '', notes: s.notes ?? '', category: s.category ?? 'Other', icon: s.icon ?? '',
    homepage: s.homepage ?? '', version: s.version ?? 1, min_proxer: s.min_proxer ?? '', os: s.os ?? [], requires: s.requires ?? [], conflicts: s.conflicts ?? [],
    order: s.order ?? 50, ports: s.ports ?? [], inputs: Object.entries(s.inputs ?? {}), steps: s.steps ?? [],
    handlers: Object.entries(s.handlers ?? {}), checks: s.checks ?? [], instances: s.instances ?? '', remove: s.remove ?? [],
  }
}
function toSpec(d: Draft): ModuleSpec {
  return { ...d, inputs: Object.fromEntries(d.inputs), handlers: Object.fromEntries(d.handlers) }
}
const kindOf = (raw: RawStep, types: StepTypes) => Object.keys(raw).find((k) => k in types) ?? ''
const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 42)

/** Viewers get the module page instead: the editor validates on every keystroke, which needs write access. */
export default function ModuleEditor({ id, from }: { id?: string; from?: string }) {
  const { canWrite, role } = useRole()
  if (canWrite) return <ModuleEditorForm id={id} from={from} />
  const back = id ?? from
  return (
    <>
      <a className="muted small" href={back ? `#/modules/${encodeURIComponent(back)}` : '#/modules'}>← {back ?? 'Modules'}</a>
      <header className="page-head"><div><h1>{id ? `Edit ${id}` : 'New module'}</h1></div><ReadOnlyNote role={role} what="modules are edited by operators and admins" /></header>
      <p className="muted">{back ? <>The steps, inputs and files of this module are on <a href={`#/modules/${encodeURIComponent(back)}`}>its page</a>.</> : <>All modules are listed under <a href="#/modules">Modules</a>.</>}</p>
    </>
  )
}

function ModuleEditorForm({ id, from }: { id?: string; from?: string }) {
  const [draft, setDraft] = useState<Draft | null>(id || from ? null : blank())
  const [templates, setTemplates] = useState<Record<string, string>>({})
  const [files, setFiles] = useState<Record<string, string>>({})
  const [types, setTypes] = useState<StepTypes>({})
  const [mods, setMods] = useState<Module[]>([])
  const [fromHub, setFromHub] = useState(false)
  const [tab, setTab] = useState<Tab>('general')
  const [check, setCheck] = useState<ModuleCheck | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [idTouched, setIdTouched] = useState(!!id)
  const [yamlEdit, setYamlEdit] = useState<string | null>(null)
  const [openStep, setOpenStep] = useState<number | null>(0)
  const [kept, setKept] = useState<string[]>([])
  const [checkedKey, setCheckedKey] = useState('')

  useEffect(() => {
    api.stepTypes().then(setTypes).catch((e) => setError(e.message))
    api.modules().then(setMods).catch(() => {})
    const src = id ?? from
    if (src) api.module(src).then((m) => {
      const d = fromSpec(m.spec)
      if (from) { d.id = `${m.id}-copy`; d.name = `${m.name} (copy)` }
      setDraft(d); setTemplates(m.templates); setFiles(m.static_files); setFromHub(!!id && m.hub?.state === 'hub'); setKept(m.kept_files ?? [])
    }).catch((e) => setError(e.message))
  }, [id, from])

  // Live validation, debounced. It checks exactly what Save would send (the YAML while it is being edited,
  // else the form), and an answer to an older request never overwrites a newer one.
  const seq = useRef(0)
  const contentKey = useMemo(() => JSON.stringify([draft, templates, files, yamlEdit]), [draft, templates, files, yamlEdit])
  const validating = checkedKey !== contentKey
  // what was loaded (or the blank module): anything else is an unsaved change
  const [cleanKey, setCleanKey] = useState<string | null>(null)
  if (draft && cleanKey === null) setCleanKey(contentKey)
  const dirty = cleanKey !== null && cleanKey !== contentKey
  const leave = useDirtyGuard(dirty)
  useEffect(() => {
    if (!draft) return
    const n = ++seq.current
    const t = window.setTimeout(() => {
      const body = yamlEdit !== null ? { yaml: yamlEdit, templates, files }
        : { spec: toSpec({ ...draft, id: draft.id || 'new-module', name: draft.name || 'New module' }), templates, files }
      api.validateModule(body)
        .then((r) => { if (n === seq.current) setCheck(r) })
        .catch((e) => { if (n === seq.current) setCheck({ ok: false, parsed: false, errors: [e.message], warnings: [], yaml: '', spec: toSpec(draft), module: null as never }) })
        .finally(() => { if (n === seq.current) setCheckedKey(contentKey) })
    }, 350)
    return () => window.clearTimeout(t)
  }, [contentKey]) // eslint-disable-line react-hooks/exhaustive-deps

  const categories = useMemo(() => [...new Set(['System', 'Containers', 'Web', 'Databases', 'Monitoring', 'Security', ...mods.map((m) => m.category)])], [mods])
  if (!draft) return <><a className="muted small" href="#/modules">← Modules</a><ErrorBox error={error} />{!error && <p className="muted">Loading…</p>}</>

  const set = (patch: Partial<Draft>) => setDraft({ ...draft, ...patch })
  const isNew = !id
  const others = mods.filter((m) => m.id !== draft.id)
  const handlerNames = draft.handlers.map(([k]) => k)
  // Inputs and handlers are pairs in the form but a mapping in module.yaml: a repeated name would silently
  // drop the earlier definition, so it blocks saving.
  const dups = (names: string[]) => [...new Set(names.filter((k, i) => names.indexOf(k) !== i))]
  const local = yamlEdit !== null ? [] : [
    ...dups(draft.inputs.map(([k]) => k)).map((k) => `input '${k}' is defined more than once`),
    ...(draft.inputs.some(([k]) => !k.trim()) ? ['an input has no key'] : []),
    ...dups(draft.handlers.map(([k]) => k)).map((k) => `handler '${k}' is defined more than once`),
    ...(draft.handlers.some(([k]) => !k.trim()) ? ['a handler has no name'] : []),
  ]
  const errors = [...local, ...(check?.errors ?? [])]
  const canSave = !saving && !validating && check !== null && check.ok && local.length === 0
  const missingTemplates = [...draft.steps, ...draft.remove].flatMap((s) => {
    const t = (s.template as Record<string, unknown> | undefined)?.src
    return typeof t === 'string' && t && !(t in templates) ? [t] : []
  })

  const save = async () => {
    if (!draft.id) { setError('Give the module an id.'); setTab('general'); return }
    setSaving(true); setError(null)
    try {
      const body = yamlEdit !== null ? { yaml: yamlEdit, templates, files } : { spec: toSpec(draft), templates, files }
      const target = yamlEdit !== null ? (check?.spec?.id || draft.id) : draft.id
      const r = await api.saveModule(target, body, isNew)
      leave(); go(`/modules/${encodeURIComponent(r.id)}`)
    } catch (e) { setError((e as Error).message) } finally { setSaving(false) }
  }
  const applyYaml = async () => {
    if (yamlEdit === null) return
    try {
      const r = await api.validateModule({ yaml: yamlEdit, templates, files })
      if (!r.parsed) { setCheck(r); return }
      setDraft(fromSpec(r.spec)); setYamlEdit(null); setCheck(r)
    } catch (e) { setError((e as Error).message) }
  }

  const stepCount = draft.steps.length
  const TABS: [Tab, string, number | null][] = [['general', 'General', null], ['inputs', 'Inputs', draft.inputs.length], ['steps', 'Steps', stepCount],
    ['handlers', 'Handlers', draft.handlers.length], ['checks', 'Service checks', draft.checks.length], ['remove', 'Removal', draft.remove.length], ['files', 'Templates & files', Object.keys(templates).length + Object.keys(files).length], ['yaml', 'YAML', null]]

  return (
    <>
      <header className="page-head">
        <div>
          <a className="muted small" href={id ? `#/modules/${encodeURIComponent(id)}` : '#/modules'}>← {id ? draft.name : 'Modules'}</a>
          <h1>{isNew ? (from ? 'Duplicate module' : 'New module') : `Edit ${draft.name}`}</h1>
          {!isNew && fromHub && <p className="muted small">This module is from the hub. Saving a change marks it as modified: an update from the hub then asks whether to take the new version or keep yours.</p>}
        </div>
        <div className="row gap center">
          {validating ? <Badge>checking…</Badge> : check && (errors.length === 0 ? <Badge tone="ok">✓ valid</Badge> : <Badge tone="bad">{errors.length} problem{errors.length === 1 ? '' : 's'}</Badge>)}
          <button onClick={() => go(id ? `/modules/${encodeURIComponent(id)}` : '/modules')}>Cancel</button>
          <button className="primary" disabled={!canSave} title={validating ? 'Checking the module…' : undefined} onClick={save}>{saving ? 'Saving…' : dirty ? 'Save & commit •' : 'Save & commit'}</button>
        </div>
      </header>
      <ErrorBox error={error} />

      <div className="editor-layout">
        <Card>
          <div className="tabs">
            {TABS.map(([t, l, n]) => (
              <button key={t} className={tab === t ? 'tab active' : 'tab'} disabled={yamlEdit !== null && t !== 'yaml'}
                title={yamlEdit !== null && t !== 'yaml' ? 'Apply the YAML to the form or discard it first' : undefined} onClick={() => { setTab(t); if (t === 'remove') setOpenStep(null) }}>{l}{n ? <span className="tab-count">{n}</span> : null}</button>
            ))}
          </div>

          {tab === 'general' && (
            <div className="form">
              <div className="row gap">
                <Field label="Name" hint="Shown in the UI">
                  <input value={draft.name} placeholder="Uptime Kuma" onChange={(e) => set({ name: e.target.value, ...(isNew && !idTouched ? { id: slug(e.target.value) } : {}) })} />
                </Field>
                <Field label="ID" hint={isNew ? 'Folder name: lowercase, digits, dashes' : 'Cannot be changed; duplicate to use another id'}>
                  <input className="mono" value={draft.id} disabled={!isNew} placeholder="uptime-kuma" onChange={(e) => { setIdTouched(true); set({ id: e.target.value.toLowerCase() }) }} />
                </Field>
              </div>
              <Field label="Description" hint="One line about what it does">
                <input value={draft.description} onChange={(e) => set({ description: e.target.value })} />
              </Field>
              <Field label="Notes" hint="Longer explanation for the module page. Blank lines start a new paragraph.">
                <textarea rows={4} className="prose" value={draft.notes} onChange={(e) => set({ notes: e.target.value })} />
              </Field>
              <div className="row gap">
                <Field label="Category">
                  <input list="mod-categories" value={draft.category} onChange={(e) => set({ category: e.target.value })} />
                  <datalist id="mod-categories">{categories.map((c) => <option key={c} value={c} />)}</datalist>
                </Field>
                <Field label="Run order" hint="Lower runs first (base 0, firewall 5, docker 10, apps 50)">
                  <input type="number" value={draft.order} onChange={(e) => set({ order: Number(e.target.value) })} />
                </Field>
                <Field label="Version" hint="MAJOR.MINOR.PATCH">
                  <input className="mono" placeholder="1.0.0" value={String(draft.version)}
                    onChange={(e) => set({ version: /^\d+$/.test(e.target.value) ? Number(e.target.value) : e.target.value })} />
                </Field>
              </div>
              <Field label="Icon">
                <div className="icon-picker">
                  <button className={!draft.icon ? 'active' : ''} title="By category" onClick={() => set({ icon: '' })}><ModIcon m={{ category: draft.category, icon: '' }} size={14} /></button>
                  {ICON_NAMES.map((n) => <button key={n} className={draft.icon === n ? 'active' : ''} title={n} onClick={() => set({ icon: n })}><Icon name={n} /></button>)}
                </div>
              </Field>
              <Field label="Systems" hint="The module is skipped on other systems">
                <div className="chips">
                  {OSES.map((o) => <label key={o} className="check"><input type="checkbox" checked={draft.os.includes(o)} onChange={(e) => set({ os: e.target.checked ? [...draft.os, o] : draft.os.filter((x) => x !== o) })} /> {o}</label>)}
                </div>
              </Field>
              <Field label="Several copies on one machine" hint="The text input that tells the copies apart, for example the name of a stack. Every file and service of the module must carry it.">
                <select value={draft.instances} onChange={(e) => set({ instances: e.target.value })}>
                  <option value="">No, one per machine</option>
                  {draft.inputs.filter(([k, i]) => i.type === 'string' || k === draft.instances).map(([k, i]) => <option key={k} value={k}>Told apart by {i.label || k}</option>)}
                </select>
              </Field>
              <Field label="Needs" hint="Modules that must be on the same machine; they run first">
                <ModulePicker mods={others} value={draft.requires} onChange={(requires) => set({ requires, conflicts: draft.conflicts.filter((c) => !requires.includes(c)) })} />
              </Field>
              <Field label="Conflicts with" hint="Modules that must not be on the same machine (e.g. two web servers on port 80)">
                <ModulePicker mods={others} value={draft.conflicts} onChange={(conflicts) => set({ conflicts, requires: draft.requires.filter((c) => !conflicts.includes(c)) })} tone="conflict" />
              </Field>
              <Field label="Ports" hint="Informational: what the module opens on the machine">
                <div className="stack tight">
                  {draft.ports.map((p, i) => (
                    <div key={i} className="row gap center">
                      <input className="num" type="number" value={p.port} onChange={(e) => set({ ports: draft.ports.map((x, j) => j === i ? { ...x, port: Number(e.target.value) } : x) })} />
                      <select className="narrow" value={p.proto ?? 'tcp'} onChange={(e) => set({ ports: draft.ports.map((x, j) => j === i ? { ...x, proto: e.target.value as 'tcp' | 'udp' } : x) })}><option>tcp</option><option>udp</option></select>
                      <input placeholder="Label, e.g. Web UI" value={p.label ?? ''} onChange={(e) => set({ ports: draft.ports.map((x, j) => j === i ? { ...x, label: e.target.value } : x) })} />
                      <button className="icon-btn" title="Remove" onClick={() => set({ ports: draft.ports.filter((_, j) => j !== i) })}><Icon name="trash" size={14} /></button>
                    </div>
                  ))}
                  <button className="add-btn" onClick={() => set({ ports: [...draft.ports, { port: 8080, proto: 'tcp', label: '' }] })}><Icon name="plus" size={14} /> Add port</button>
                </div>
              </Field>
              <Field label="Homepage"><input value={draft.homepage} placeholder="https://…" onChange={(e) => set({ homepage: e.target.value })} /></Field>
            </div>
          )}

          {tab === 'inputs' && <InputsEditor inputs={draft.inputs} onChange={(inputs) => set({ inputs })} />}

          {tab === 'steps' && (
            <div className="stack tight">
              <p className="muted small">Steps run top to bottom. Every value can use Jinja: <code>{'{{ inputs.port }}'}</code>, <code>{'{{ facts.codename }}'}</code>, <code>{'{{ vm.name }}'}</code>. Quote shell values with <code>{'| quote'}</code>.</p>
              <StepList steps={draft.steps} types={types} handlers={handlerNames} open={openStep} onOpen={setOpenStep} onChange={(steps) => set({ steps })} />
              {!draft.steps.length && <p className="muted">No steps yet. Pick a step type below.</p>}
              <StepPalette types={types} onAdd={(kind) => { set({ steps: [...draft.steps, { [kind]: {} }] }); setOpenStep(draft.steps.length) }} />
            </div>
          )}

          {tab === 'handlers' && (
            <div className="stack tight">
              <p className="muted small">A handler is one step that runs once at the end of the module, only when a step that notifies it changed something. Typical: reload a service after its config file changed.</p>
              {draft.handlers.map(([name, raw], i) => (
                <div key={i} className="handler-box">
                  <div className="row gap center">
                    <Field label="Handler name"><input className="mono" value={name} onChange={(e) => {
                      const nn = e.target.value
                      set({
                        handlers: draft.handlers.map((h, j) => (j === i ? [nn, h[1]] : h)),
                        steps: draft.steps.map((s) => renameNotify(s, name, nn)),
                      })
                    }} /></Field>
                    <button className="icon-btn" title="Remove handler" onClick={() => set({ handlers: draft.handlers.filter((_, j) => j !== i) })}><Icon name="trash" size={14} /></button>
                  </div>
                  <StepCard index={i} raw={raw} types={types} handlers={[]} open handler onToggle={() => {}}
                    onChange={(r) => set({ handlers: draft.handlers.map((h, j) => (j === i ? [h[0], r] : h)) })} />
                </div>
              ))}
              <StepPalette types={types} label="Add handler" onAdd={(kind) => {
                let n = kind === 'service' ? 'restart' : 'reload'
                while (handlerNames.includes(n)) n += '2'
                set({ handlers: [...draft.handlers, [n, { [kind]: kind === 'service' ? { state: 'restarted' } : {} }]] })
              }} />
            </div>
          )}

          {tab === 'checks' && (
            <div className="stack tight">
              <p className="muted small">A service check asks whether the service really answers. It runs on the machine at the end of a run (a check that fails fails the run) and then every few minutes. It changes nothing and cannot use secrets.</p>
              {draft.checks.map((raw, i) => (
                <CheckRow key={i} raw={raw} onChange={(c) => set({ checks: draft.checks.map((x, j) => (j === i ? c : x)) })}
                  onRemove={() => set({ checks: draft.checks.filter((_, j) => j !== i) })} />
              ))}
              <div><button onClick={() => set({ checks: [...draft.checks, { name: '', http: '' }] })}><Icon name="plus" size={14} />Add check</button></div>
            </div>
          )}

          {tab === 'remove' && (
            <div className="stack tight">
              <p className="muted small">The steps that take the module off a machine again; afterwards it also leaves the machine's spec. Undo what the steps set up, in reverse. Keep the user's data and say in the notes where it stays. Without steps here Proxer cannot remove the module from a machine.</p>
              <StepList steps={draft.remove} types={types} handlers={handlerNames} open={openStep} onOpen={setOpenStep} onChange={(remove) => set({ remove })} />
              <StepPalette types={types} onAdd={(kind) => { set({ remove: [...draft.remove, { [kind]: {} }] }); setOpenStep(draft.remove.length) }} />
            </div>
          )}

          {tab === 'files' && (
            <div className="stack">
              {missingTemplates.length > 0 && <div className="warn small">Steps use templates that do not exist yet: {missingTemplates.join(', ')}.
                <button className="link small" onClick={() => setTemplates({ ...templates, ...Object.fromEntries(missingTemplates.map((t) => [t, '# Managed by Proxer\n'])) })}> Create them</button></div>}
              <FileSet title="templates/" hint="Jinja2 templates for template steps, rendered with inputs, vm and facts." files={templates} onChange={setTemplates} placeholder="site.conf.j2" />
              <FileSet title="files/" hint="Static files for file steps with src (text files only here)." files={files} onChange={setFiles} placeholder="logo.txt" />
              {kept.length > 0 && <p className="muted small">Kept as they are (binary, larger than 256 KiB or in a subfolder; change them in the workspace with git): {kept.map((f) => <code key={f}>{f}</code>).reduce<ReactNode[]>((a, x, i) => (i ? [...a, ' ', x] : [x]), [])}{from ? '. A duplicate does not copy them.' : ''}</p>}
            </div>
          )}

          {tab === 'yaml' && (
            <div className="stack tight">
              <div className="row between center">
                <span className="muted small">{yamlEdit === null ? 'This is the module.yaml the form produces.' : 'Editing as YAML. Apply it to the form, or save it as written (comments kept).'}</span>
                <div className="row gap">
                  {yamlEdit === null
                    ? <button onClick={() => setYamlEdit(check?.yaml ?? '')}><Icon name="code" size={14} /> Edit as YAML</button>
                    : <><button onClick={() => setYamlEdit(null)}>Discard</button><button onClick={applyYaml}>Apply to form</button></>}
                </div>
              </div>
              <textarea className="mono yaml-area" rows={28} spellCheck={false} readOnly={yamlEdit === null} value={yamlEdit ?? check?.yaml ?? ''}
                onChange={(e) => setYamlEdit(e.target.value)} />
            </div>
          )}
        </Card>

        <div className="stack sticky">
          <Card title="Preview">
            <div className="preview-head">
              <ModIcon m={draft} />
              <div>
                <strong>{draft.name || 'New module'}</strong>
                <div className="muted small mono">{draft.id || 'id'}</div>
              </div>
            </div>
            <p className="small">{draft.description || <span className="muted">No description yet.</span>}</p>
            <div className="chips small">
              <span className="chip">{draft.category}</span>
              {draft.requires.map((r) => <span key={r} className="chip">needs {r}</span>)}
              {draft.conflicts.map((r) => <span key={r} className="chip conflict">not with {r}</span>)}
              {draft.ports.map((p) => <span key={`${p.port}${p.proto}`} className="chip">{p.port}/{p.proto ?? 'tcp'}</span>)}
            </div>
          </Card>
          <Card title="Checks">
            {!check && <p className="muted small">Checking…</p>}
            {check && !validating && errors.length === 0 && !check.warnings.length && <p className="ok-text small">✓ The module is valid.</p>}
            {yamlEdit !== null && <p className="muted small">Checking the YAML you are editing; Save writes it as written.</p>}
            <ul className="problems">
              {errors.map((e) => <li key={e} className="bad-text"><Icon name="alert" size={13} /> {e}</li>)}
              {check?.warnings.map((w) => <li key={w} className="warn-text"><Icon name="alert" size={13} /> {w}</li>)}
            </ul>
          </Card>
          {check?.module && check.module.step_info.length + check.module.ports.length > 0 && (
            <Card title="What it does on the machine"><EffectList effects={check.module.effects ?? []} ports={check.module.ports} /></Card>
          )}
          {check?.module && check.module.step_info.length > 0 && (
            <Card title="Run order"><StepTimeline steps={check.module.step_info} inputs={check.module.inputs} /></Card>
          )}
        </div>
      </div>
    </>
  )
}

function renameNotify(s: RawStep, from: string, to: string): RawStep {
  const n = s.notify
  if (n === from) return { ...s, notify: to }
  if (Array.isArray(n)) return { ...s, notify: n.map((x) => (x === from ? to : x)) }
  return s
}

function ModulePicker({ mods, value, onChange, tone }: { mods: Module[]; value: string[]; onChange: (v: string[]) => void; tone?: 'conflict' }) {
  return (
    <div className="chips">
      {mods.map((m) => {
        const on = value.includes(m.id)
        return (
          <button key={m.id} className={on ? `pill active${tone ? ' ' + tone : ''}` : 'pill'} onClick={() => onChange(on ? value.filter((x) => x !== m.id) : [...value, m.id])}>
            <Icon name={categoryLook(m.category, m.icon)[0]} size={13} /> {m.name}
          </button>
        )
      })}
      {value.filter((v) => !mods.some((m) => m.id === v)).map((v) => <span key={v} className="pill active">{v} (unknown)</span>)}
    </div>
  )
}

// --- inputs --------------------------------------------------------------------------------------
function InputsEditor({ inputs, onChange }: { inputs: [string, ModuleInput][]; onChange: (v: [string, ModuleInput][]) => void }) {
  const [open, setOpen] = useState<number | null>(inputs.length ? 0 : null)
  const upd = (i: number, k: string, spec: ModuleInput) => onChange(inputs.map((x, j) => (j === i ? [k, spec] : x)))
  return (
    <div className="stack tight">
      <p className="muted small">Inputs are the settings a machine fills in for this module. Use them in steps as <code>{'{{ inputs.<key> }}'}</code>. Secrets are stored outside git.</p>
      {inputs.map(([key, spec], i) => (
        <div key={i} className={open === i ? 'step-card open' : 'step-card'}>
          <div className="step-head" onClick={() => setOpen(open === i ? null : i)}>
            <span className="step-num">{i + 1}</span>
            <strong className="mono">{key || 'new_input'}</strong>
            <span className="type-tag">{spec.type}</span>
            <span className="muted small grow">{spec.label}{spec.required ? ' · required' : ''}</span>
            <button className="icon-btn" title="Up" onClick={(e) => { e.stopPropagation(); if (i > 0) { const n = [...inputs];[n[i - 1], n[i]] = [n[i], n[i - 1]]; onChange(n) } }}><Icon name="up" size={14} /></button>
            <button className="icon-btn" title="Down" onClick={(e) => { e.stopPropagation(); if (i < inputs.length - 1) { const n = [...inputs];[n[i + 1], n[i]] = [n[i], n[i + 1]]; onChange(n) } }}><Icon name="down" size={14} /></button>
            <button className="icon-btn" title="Remove" onClick={(e) => { e.stopPropagation(); onChange(inputs.filter((_, j) => j !== i)) }}><Icon name="trash" size={14} /></button>
          </div>
          {open === i && (
            <div className="step-body form">
              <div className="row gap">
                <Field label="Key" hint="Used as inputs.<key>"><input className="mono" value={key} onChange={(e) => upd(i, e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, '_'), spec)} /></Field>
                <Field label="Type">
                  <select value={spec.type} onChange={(e) => upd(i, key, { ...spec, type: e.target.value as InputType, default: { bool: false, int: 0, list: [] }[e.target.value as 'bool'] ?? '' })}>
                    {INPUT_TYPES.map((t) => <option key={t}>{t}</option>)}
                  </select>
                </Field>
                <Field label="Label"><input value={spec.label} onChange={(e) => upd(i, key, { ...spec, label: e.target.value })} /></Field>
              </div>
              {spec.type === 'choice' && <Field label="Options" hint="Comma separated"><ListInput value={spec.options} onChange={(v) => upd(i, key, { ...spec, options: v })} /></Field>}
              {spec.type !== 'secret' && <DefaultField spec={spec} onChange={(v) => upd(i, key, { ...spec, default: v })} />}
              <Field label="Help text"><input value={spec.help} onChange={(e) => upd(i, key, { ...spec, help: e.target.value })} /></Field>
              <div className="row gap">
                {(spec.type === 'string' || spec.type === 'list') && <Field label="Pattern" hint="Regular expression every value must match"><input className="mono" value={spec.pattern ?? ''} placeholder="[a-z0-9-]+" onChange={(e) => upd(i, key, { ...spec, pattern: e.target.value })} /></Field>}
                {(spec.type === 'int' || spec.type === 'string' || spec.type === 'text') && <>
                  <Field label={spec.type === 'int' ? 'Minimum' : 'Min length'}><input type="number" value={spec.min ?? ''} onChange={(e) => upd(i, key, { ...spec, min: e.target.value === '' ? null : Number(e.target.value) })} /></Field>
                  <Field label={spec.type === 'int' ? 'Maximum' : 'Max length'}><input type="number" value={spec.max ?? ''} onChange={(e) => upd(i, key, { ...spec, max: e.target.value === '' ? null : Number(e.target.value) })} /></Field>
                </>}
                {(spec.type === 'string' || spec.type === 'secret') && <Field label="Placeholder"><input value={spec.placeholder ?? ''} onChange={(e) => upd(i, key, { ...spec, placeholder: e.target.value })} /></Field>}
              </div>
              <label className="check"><input type="checkbox" checked={spec.required} onChange={(e) => upd(i, key, { ...spec, required: e.target.checked })} /> Required</label>
            </div>
          )}
        </div>
      ))}
      <button className="add-btn" onClick={() => { let k = 'setting'; let n = 1; while (inputs.some(([x]) => x === k)) k = `setting_${++n}`; onChange([...inputs, [k, newInput()]]); setOpen(inputs.length) }}>
        <Icon name="plus" size={14} /> Add input
      </button>
    </div>
  )
}

function DefaultField({ spec, onChange }: { spec: ModuleInput; onChange: (v: unknown) => void }) {
  const v = spec.default
  switch (spec.type) {
    case 'bool': return <label className="check"><input type="checkbox" checked={!!v} onChange={(e) => onChange(e.target.checked)} /> On by default</label>
    case 'int': return <Field label="Default"><input type="number" value={Number(v ?? 0)} onChange={(e) => onChange(Number(e.target.value))} /></Field>
    case 'list': return <Field label="Default" hint="One per line"><ListInput rows={3} value={v} onChange={onChange} /></Field>
    case 'text': return <Field label="Default"><textarea className="mono" rows={6} value={String(v ?? '')} onChange={(e) => onChange(e.target.value)} /></Field>
    case 'choice': return <Field label="Default"><select value={String(v ?? '')} onChange={(e) => onChange(e.target.value)}><option value="" />{spec.options.map((o) => <option key={o}>{o}</option>)}</select></Field>
    default: return <Field label="Default"><input value={String(v ?? '')} onChange={(e) => onChange(e.target.value)} /></Field>
  }
}

// --- steps ----------------------------------------------------------------------------------------
function StepPalette({ types, onAdd, label = 'Add step' }: { types: StepTypes; onAdd: (kind: string) => void; label?: string }) {
  return (
    <div className="palette">
      <span className="muted small">{label}</span>
      <div className="palette-grid">
        {Object.entries(types).map(([k, t]) => {
          const [icon, color] = stepLook(k)
          return (
            <button key={k} className="palette-item" title={t.help} onClick={() => onAdd(k)}>
              <span className={`tl-icon c-${color}`}><Icon name={icon} size={14} /></span>
              <span><strong>{t.label}</strong><span className="muted small block">{t.help}</span></span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

function StepList({ steps, types, handlers, open, onOpen, onChange }: {
  steps: RawStep[]; types: StepTypes; handlers: string[]; open: number | null; onOpen: (i: number | null) => void; onChange: (s: RawStep[]) => void
}) {
  return steps.map((raw, i) => (
    <StepCard key={i} index={i} raw={raw} types={types} handlers={handlers} open={open === i}
      onToggle={() => onOpen(open === i ? null : i)}
      onChange={(r) => onChange(steps.map((x, j) => (j === i ? r : x)))}
      onRemove={() => onChange(steps.filter((_, j) => j !== i))}
      onDuplicate={() => { onChange([...steps.slice(0, i + 1), structuredClone(raw), ...steps.slice(i + 1)]); onOpen(i + 1) }}
      onMove={(d) => {
        const j = i + d
        if (j < 0 || j >= steps.length) return
        const s = [...steps];[s[i], s[j]] = [s[j], s[i]]; onChange(s); onOpen(j)
      }} />
  ))
}

function StepCard({ index, raw, types, handlers, open, handler, onToggle, onChange, onRemove, onDuplicate, onMove }: {
  index: number; raw: RawStep; types: StepTypes; handlers: string[]; open: boolean; handler?: boolean; onToggle: () => void
  onChange: (r: RawStep) => void; onRemove?: () => void; onDuplicate?: () => void; onMove?: (d: number) => void
}) {
  const kind = kindOf(raw, types)
  const t = types[kind]
  const body = (raw[kind] && typeof raw[kind] === 'object' ? raw[kind] : {}) as Record<string, unknown>
  const [icon, color] = stepLook(kind)
  const setParam = (k: string, v: unknown) => {
    const b = { ...body }
    if (v === undefined || v === '' || (Array.isArray(v) && !v.length)) delete b[k]
    else b[k] = v
    onChange({ ...raw, [kind]: b })
  }
  const setCommon = (k: string, v: unknown) => {
    const r = { ...raw }
    if (v === undefined || v === '' || (Array.isArray(v) && !v.length)) delete r[k]
    else r[k] = v
    onChange(r)
  }
  const known = new Set(t?.params.map((p) => p.key) ?? [])
  const extra = Object.keys(body).filter((k) => !known.has(k) && !(kind === 'file' && k === 'path'))
  const notify = typeof raw.notify === 'string' ? [raw.notify] : (raw.notify as string[] | undefined) ?? []
  const main = t?.params.find((p) => p.required)?.key
  const summary = main ? String(Array.isArray(body[main]) ? (body[main] as unknown[]).join(', ') : body[main] ?? '').split('\n')[0] : ''

  return (
    <div className={open ? 'step-card open' : 'step-card'}>
      {!handler && (
        <div className="step-head" onClick={onToggle}>
          <span className="step-num">{index + 1}</span>
          <span className={`tl-icon c-${color}`}><Icon name={icon} size={14} /></span>
          <strong>{String(raw.name || '') || t?.label || 'Step'}</strong>
          <span className="type-tag">{kind || 'unknown'}</span>
          <code className="muted small grow ellipsis">{summary}</code>
          {'when' in raw && <span className="flag"><Icon name="filter" size={11} /> when</span>}
          {'loop' in raw && <span className="flag"><Icon name="loop" size={11} /> loop</span>}
          {notify.length > 0 && <span className="flag"><Icon name="bell" size={11} /> {notify.join(', ')}</span>}
          <button className="icon-btn" title="Move up" onClick={(e) => { e.stopPropagation(); onMove?.(-1) }}><Icon name="up" size={14} /></button>
          <button className="icon-btn" title="Move down" onClick={(e) => { e.stopPropagation(); onMove?.(1) }}><Icon name="down" size={14} /></button>
          <button className="icon-btn" title="Duplicate" onClick={(e) => { e.stopPropagation(); onDuplicate?.() }}><Icon name="copy" size={14} /></button>
          <button className="icon-btn" title="Remove" onClick={(e) => { e.stopPropagation(); onRemove?.() }}><Icon name="trash" size={14} /></button>
        </div>
      )}
      {open && (
        <div className="step-body form">
          {!t && <p className="warn small">This step has no known type. Fix it in the YAML tab.</p>}
          {t && <p className="muted small">{t.help}</p>}
          {!handler && <Field label="Step name" hint="Shown in logs and the job view"><input value={String(raw.name ?? '')} placeholder={t?.label} onChange={(e) => setCommon('name', e.target.value)} /></Field>}
          <div className="param-grid">
            {t?.params.map((p) => <ParamField key={p.key} p={p} value={kind === 'file' && p.key === 'dest' && body.dest === undefined ? body.path : body[p.key]} onChange={(v) => setParam(p.key, v)} />)}
          </div>
          {extra.length > 0 && <p className="warn small">Unknown parameters: {extra.join(', ')}. Remove or fix them in the YAML tab.</p>}
          {!handler && (
            <details className="advanced" open={'when' in raw || 'loop' in raw || 'register' in raw || notify.length > 0}>
              <summary>Conditions, loop and handlers</summary>
              <div className="form">
                <Field label="Only when" hint="Jinja expression, e.g. inputs.listen_all or facts.os_id == 'ubuntu'"><input className="mono" value={String(raw.when ?? '')} onChange={(e) => setCommon('when', e.target.value)} /></Field>
                <Field label="Loop over" hint="A list or an expression, e.g. {{ inputs.users }}; the element is item">
                  <RawField className="mono" value={raw.loop} format={listOrExprText} parse={(t) => (t.includes('{{') ? t : textToList(t))} onChange={(v) => setCommon('loop', v)} />
                </Field>
                <Field label="Notify handlers" hint={handlers.length ? 'Run these at the end when this step changed something' : 'Add a handler in the Handlers tab first'}>
                  <div className="chips">
                    {handlers.map((h) => (
                      <button key={h} className={notify.includes(h) ? 'pill active' : 'pill'} onClick={() => {
                        const n = notify.includes(h) ? notify.filter((x) => x !== h) : [...notify, h]
                        setCommon('notify', n.length === 1 ? n[0] : n)
                      }}><Icon name="bell" size={12} /> {h}</button>
                    ))}
                  </div>
                </Field>
                <Field label="Register as" hint="registered.<name> is true in later steps when this one changed something"><input className="mono" value={String(raw.register ?? '')} onChange={(e) => setCommon('register', e.target.value)} /></Field>
              </div>
            </details>
          )}
          {Object.keys(raw).filter((k) => !COMMON.includes(k) && k !== kind).length > 0 && <p className="warn small">Unknown keys: {Object.keys(raw).filter((k) => !COMMON.includes(k) && k !== kind).join(', ')}</p>}
        </div>
      )}
    </div>
  )
}

function ParamField({ p, value, onChange }: { p: StepParam; value: unknown; onChange: (v: unknown) => void }) {
  const label = p.key + (p.required ? ' *' : '')
  const hint = [p.help, p.default !== null && p.default !== undefined && p.default !== '' ? `default ${JSON.stringify(p.default)}` : ''].filter(Boolean).join(' · ')
  const str = value === undefined || value === null ? '' : String(value)
  switch (p.type) {
    case 'text':
      return <div className="span-2"><Field label={label} hint={hint}><textarea className="mono" rows={Math.min(14, Math.max(3, str.split('\n').length + 1))} spellCheck={false} value={str} onChange={(e) => onChange(e.target.value)} /></Field></div>
    case 'bool':
      return <Field label={label} hint={hint}>
        <select value={value === undefined ? '' : typeof value === 'boolean' ? String(value) : str} onChange={(e) => onChange(e.target.value === '' ? undefined : e.target.value === 'true' ? true : e.target.value === 'false' ? false : e.target.value)}>
          <option value="">(default)</option><option value="true">yes</option><option value="false">no</option>
          {typeof value === 'string' && value && <option value={value}>{value}</option>}
        </select>
      </Field>
    case 'int':
      return <Field label={label} hint={hint}><input value={str} onChange={(e) => onChange(/^\d+$/.test(e.target.value) ? Number(e.target.value) : e.target.value)} /></Field>
    case 'list':
      return <Field label={label} hint={hint || 'Comma separated, or an expression'}>
        <RawField className="mono" value={value} format={listOrExprText} onChange={onChange}
          parse={(t) => (t.includes('{{') || !/[,\n]/.test(t) ? t : textToList(t))} />
      </Field>
    case 'choice':
      return <Field label={label} hint={hint}>
        <input className="mono" list={`opts-${p.key}`} value={str} placeholder={String(p.default ?? '')} onChange={(e) => onChange(e.target.value)} />
        <datalist id={`opts-${p.key}`}>{p.options.map((o) => <option key={o} value={o} />)}</datalist>
      </Field>
    case 'map': {
      const obj = (value && typeof value === 'object' ? value : {}) as Record<string, unknown>
      return <div className="span-2"><Field label={label} hint={`${hint} · KEY=value, one per line`}>
        <RawField className="mono" rows={3} value={obj} format={(v) => Object.entries((v ?? {}) as Record<string, unknown>).map(([k, x]) => `${k}=${x}`).join('\n')}
          parse={(t) => {
            const o: Record<string, string> = {}
            t.split('\n').forEach((l) => { const i = l.indexOf('='); if (i > 0) o[l.slice(0, i).trim()] = l.slice(i + 1) })
            return Object.keys(o).length ? o : undefined
          }} onChange={onChange} />
      </Field></div>
    }
    default:
      return <Field label={label} hint={hint}><input className="mono" value={str} placeholder={p.type === 'mode' ? String(p.default ?? '') : ''} onChange={(e) => onChange(e.target.value)} /></Field>
  }
}

/** A field whose text is kept as typed while it has focus (an incomplete KEY= line or a trailing comma
 * would otherwise vanish on the next render); the parsed value goes to onChange on every keystroke. */
function RawField({ value, format, parse, onChange, rows, className }: {
  value: unknown; format: (v: unknown) => string; parse: (t: string) => unknown; onChange: (v: unknown) => void; rows?: number; className?: string
}) {
  const [text, setText] = useState(() => format(value))
  const [focused, setFocused] = useState(false)
  const shown = focused ? text : format(value)
  const common = {
    className, value: shown, onFocus: () => { setText(format(value)); setFocused(true) }, onBlur: () => setFocused(false),
  }
  const change = (t: string) => { setText(t); onChange(parse(t)) }
  return rows ? <textarea rows={rows} spellCheck={false} {...common} onChange={(e) => change(e.target.value)} />
    : <input {...common} onChange={(e) => change(e.target.value)} />
}
const listOrExprText = (v: unknown) => (Array.isArray(v) ? v.join(', ') : v === undefined || v === null ? '' : String(v))

// --- service checks --------------------------------------------------------------------------------------
const CHECK_KINDS: Record<string, { label: string; hint: string; placeholder: string }> = {
  http: { label: 'HTTP answer', hint: 'A URL as the machine itself reaches it', placeholder: 'http://127.0.0.1:{{ inputs.port }}/' },
  tcp: { label: 'Open port', hint: 'A TCP port on the machine', placeholder: '{{ inputs.port }}' },
  service: { label: 'Running unit', hint: 'The name of a systemd unit', placeholder: 'nginx' },
  command: { label: 'Command', hint: 'Good when it ends with exit code 0; its last line is the reason otherwise', placeholder: 'pg_isready -q' },
}
/** One check: what is asked, plus the options most checks need. Other options (loop, address, ...) stay as they are in the YAML. */
function CheckRow({ raw, onChange, onRemove }: { raw: RawStep; onChange: (c: RawStep) => void; onRemove: () => void }) {
  const kind = Object.keys(CHECK_KINDS).find((k) => k in raw) ?? 'http'
  const put = (key: string, v: unknown) => {
    const c = { ...raw, [key]: v }
    if (v === '' || v === undefined) delete c[key]
    onChange(key === kind ? { ...raw, [key]: v } : c)
  }
  const swap = (to: string) => {
    const c: RawStep = { ...raw, [to]: raw[kind] ?? '' }
    for (const k of [kind, 'expect', 'contains', 'verify', 'address', 'host']) delete c[k]
    onChange(c)
  }
  return (
    <div className="handler-box">
      <div className="split">
        <Field label="Name"><input value={String(raw.name ?? '')} placeholder="Web page" onChange={(e) => put('name', e.target.value)} /></Field>
        <Field label="Asks for"><select value={kind} onChange={(e) => swap(e.target.value)}>{Object.entries(CHECK_KINDS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}</select></Field>
        <Field label={CHECK_KINDS[kind].label} hint={CHECK_KINDS[kind].hint}><input className="mono" value={String(raw[kind] ?? '')} placeholder={CHECK_KINDS[kind].placeholder} onChange={(e) => put(kind, e.target.value)} /></Field>
        <Field label="Only when" hint="Jinja expression, optional"><input className="mono" value={String(raw.when ?? '')} placeholder="inputs.enabled" onChange={(e) => put('when', e.target.value)} /></Field>
        {kind === 'http' && <>
          <Field label="Expected status" hint="A code (200) or class (2xx), several with commas, or any; empty = everything below 400">
            <RawField value={raw.expect} format={listOrExprText} parse={(t) => {
              const list = t.split(',').map((x) => x.trim()).filter(Boolean).map((x) => (/^\d+$/.test(x) ? Number(x) : x))
              return list.length > 1 ? list : list[0]
            }} onChange={(v) => put('expect', v)} className="mono" />
          </Field>
          <Field label="Answer contains" hint="Optional text"><input value={String(raw.contains ?? '')} onChange={(e) => put('contains', e.target.value)} /></Field>
        </>}
      </div>
      <button className="icon-btn" title="Remove check" aria-label="Remove check" onClick={onRemove}><Icon name="trash" size={14} /></button>
    </div>
  )
}

// --- templates and files ------------------------------------------------------------------------------
function FileSet({ title, hint, files, onChange, placeholder }: { title: string; hint: string; files: Record<string, string>; onChange: (f: Record<string, string>) => void; placeholder: string }) {
  const names = Object.keys(files)
  const [sel, setSel] = useState<string | null>(names[0] ?? null)
  const [newName, setNewName] = useState('')
  const current = sel && sel in files ? sel : names[0] ?? null
  return (
    <div className="fileset">
      <div className="row between center"><strong className="mono">{title}</strong><span className="muted small">{hint}</span></div>
      <div className="fileset-body">
        <div className="fileset-list">
          {names.map((n) => (
            <div key={n} className={n === current ? 'tree-file active row between center' : 'tree-file row between center'} onClick={() => setSel(n)}>
              <span className="ellipsis">{n}</span>
              <button className="icon-btn" title="Delete" onClick={(e) => { e.stopPropagation(); const f = { ...files }; delete f[n]; onChange(f) }}><Icon name="trash" size={12} /></button>
            </div>
          ))}
          <div className="row gap center">
            <input className="mono" value={newName} placeholder={placeholder} onChange={(e) => setNewName(e.target.value)} />
            <button className="icon-btn" title="Add file" disabled={!/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(newName) || newName in files}
              onClick={() => { onChange({ ...files, [newName]: '' }); setSel(newName); setNewName('') }}><Icon name="plus" size={14} /></button>
          </div>
        </div>
        {current
          ? <textarea className="mono yaml-area" rows={16} spellCheck={false} value={files[current]} onChange={(e) => onChange({ ...files, [current]: e.target.value })} />
          : <p className="muted small">No files.</p>}
      </div>
    </div>
  )
}
