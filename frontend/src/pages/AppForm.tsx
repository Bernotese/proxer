import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { api } from '../api'
import { appHref, freeId, mountPath, suggestAddress } from '../apps'
import { AppIcon } from '../components/AppParts'
import { ConnectInstead, useConnectable } from '../components/ConnectInstead'
import DocsLink from '../components/DocsLink'
import { discard, DraftNote, LeftOut } from '../components/Drafts'
import { AppLook } from '../components/HubApps'
import { HubUpdateBadge } from '../components/HubBits'
import { Icon } from '../components/icons'
import { InputField } from '../components/ModuleInputs'
import { Badge, Card, CodeBlock, Empty, ErrorBox, Field, Led } from '../components/ui'
import NewMachineFields, { machineFor } from '../components/NewMachineFields'
import { useOnePassword } from '../onepassword'
import WillCreate from '../components/WillCreate'
import { useDraft } from '../drafts'
import { useHub } from '../hub'
import { useRole } from '../me'
import { go, setFlash, useDirtyGuard } from '../router'
import { emptyAddress, type AppAddress, type AppOffers, type AppOut, type AppPreview, type AppSetDetail, type AppSetOut, type AppSpec, type AppTakeOver, type Baseline, type Draft, type HubAppSet, type ImageOut, type Module, type ModuleInput, type Settings, type VM } from '../types'
import { NAME_OK } from './machineSteps'
import { HubSources, UploadDialog } from './Hub'

/** The first step of a new app: what it should be. What is in the workspace first, then what the hub has besides. */
export function PickSet() {
  const { canWrite, writes, limited } = useRole()
  const connectable = useConnectable()
  const { hub, error: hubError, load, refresh, refreshing } = useHub()
  const [sets, setSets] = useState<AppSetOut[] | null>(null)
  const [query, setQuery] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [look, setLook] = useState<string | null>(null)
  const [upload, setUpload] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const loadSets = () => { api.appSets().then((r) => setSets(r.sets)).catch((e) => { setSets((s) => s ?? []); setError((e as Error).message) }) }
  useEffect(loadSets, [])
  const offered = hub?.app_sets ?? []
  const newest = (sets ?? []).filter((s, i, all) => all.findIndex((x) => x.id === s.id) === i)
  const q = query.trim().toLowerCase()
  const match = (s: { name: string; id: string; description: string; category: string }) => !q || `${s.name} ${s.id} ${s.description} ${s.category}`.toLowerCase().includes(q)
  const here = newest.filter(match), there = offered.filter((h) => !newest.some((s) => s.id === h.id) && match(h))
  const done = (message: string) => { setLook(null); setUpload(false); setNote(message); loadSets(); void load() }
  const fetchSet = async (s: HubAppSet) => {
    setBusy(s.id); setError(null)
    try { await api.hubInstallAppSet(s.id, s.latest); go(`/apps/new/${s.id}`) } catch (e) { setError((e as Error).message); setBusy('') }
  }
  const card = (s: AppSetOut | HubAppSet, state: ReactNode, action: ReactNode, update?: string | null) => (
    <li key={s.id} className="mod-card compact app-pick">
      <div className="mod-card-head"><AppIcon set={s} size={18} /><div className="grow"><strong>{s.name || s.id}</strong>{s.category && <div className="muted small">{s.category}</div>}</div>{update && <HubUpdateBadge version={update} />}</div>
      <p className="small">{s.description}</p>
      <div className="row gap center wrap">{action}<button onClick={() => setLook(s.id)}>{update ? `Look at ${update}` : 'Look inside'}<span className="sr-only"> {s.name || s.id}</span></button><span className="muted small">{state}</span></div>
      <ConnectInstead type={connectable('app-set', s.id)} />
    </li>
  )
  return (
    <>
      <header className="page-head"><div><a className="muted small" href="#/apps">← Apps</a><h1>Add an app</h1><p>What should it be? <DocsLink to="apps" /></p></div></header>
      <ErrorBox error={error} />
      {hub && !limited && <div className="row gap center wrap hub-bar">
        <div className="grow"><HubSources hub={hub} /></div>
        <button onClick={() => void refresh()} disabled={refreshing} title="Read every hub index again now"><Icon name="loop" size={14} /> {refreshing ? 'Reading…' : 'Refresh'}</button>
        {canWrite && <button onClick={() => setUpload(true)} title="Add an app or a module from an archive (.tar.gz) on this computer"><Icon name="up" size={14} /> Upload archive</button>}
      </div>}
      {note && <p className="status-line ok-text" role="status"><Led tone="ok" /><span>{note}</span></p>}
      {newest.length + offered.length > 6 && <div className="toolbar"><input className="search" type="search" aria-label="Search the apps" placeholder="Search" value={query} onChange={(e) => setQuery(e.target.value)} /></div>}
      {!sets && <p className="muted" role="status">Loading the apps…</p>}
      <ul className="mod-grid app-picks">
        {here.map((s) => card(s, s.errors.length ? <span className="bad-text">{s.errors[0]}</span> : `version ${s.version}${s.used_by.length ? `, used by ${s.used_by.join(', ')}` : ''}`,
          <button className="primary" disabled={!writes || s.errors.length > 0} onClick={() => go(`/apps/new/${s.id}`)}>Choose<span className="sr-only"> {s.name || s.id}</span></button>,
          offered.find((h) => h.id === s.id)?.update))}
        {there.map((s) => card(s, s.compatible ? `version ${s.latest} from the hub` : `needs Proxer ${s.min_proxer}`,
          <button className="primary" disabled={!canWrite || !s.compatible || !!busy} onClick={() => void fetchSet(s)}>{busy === s.id ? 'Getting…' : <>Choose<span className="sr-only"> {s.name}</span></>}</button>))}
      </ul>
      {hubError && canWrite && <p className="muted small" role="status">The hub could not be read: {hubError}</p>}
      {sets && here.length + there.length === 0 && <Card><Empty title={q ? 'Nothing matches' : 'No apps to choose from'}>{q ? 'Try another word.' : <>They come from the hub, set under <a href="#/settings/hub">Settings &gt; Hub</a>, or you write one yourself.</>}</Empty></Card>}
      {look && <AppLook id={look} hub={offered.find((h) => h.id === look)} versions={(sets ?? []).filter((s) => s.id === look)} onClose={() => setLook(null)} onDone={done} />}
      {upload && <UploadDialog onClose={() => setUpload(false)} onDone={done} />}
    </>
  )
}

/** A value of a module, short enough for one line. */
const shortly = (v: unknown) => (v === '' || v == null || (Array.isArray(v) && !v.length) ? 'empty' : v === true ? 'on' : v === false ? 'off' : Array.isArray(v) ? v.join(', ') : String(v))
const PASSWORD = {
  kept: 'The app keeps using the stored password.',
  new: 'No password is stored, so Proxer generates one. If the software keeps its old one, enter that in the secret store.',
  earlier: 'The app uses the stored password of an earlier app with this ID.',
}

/** The machine has the software already, from its own module list: what the app takes over, and what it does not keep. */
export function TakeOver({ from, names, on, agreed, onChange }: { from: AppTakeOver; names: Record<string, string>; on: boolean; agreed: string[]; onChange: (on: boolean, agreed: string[]) => void }) {
  const name = (m: string) => names[m] ?? m
  const what = [...new Set(from.modules.map((m) => name(m.module)))].join(' and '), where = [...new Set(from.modules.map((m) => m.machine))].join(' and ')
  const mark = (row: AppTakeOver['changes'][number]) => (
    <>{name(row.module)}: {row.label}, {row.secret ? 'a stored secret' : <><span className="mono break">{shortly(row.old)}</span> becomes <span className="mono break">{shortly(row.new)}</span></>}</>
  )
  return (
    <Card title="Already on this machine">
      <p>{what} {from.modules.length === 1 ? 'is' : 'are'} in the module list of {where}. The app can take {from.modules.length === 1 ? 'it' : 'them'} over, without installing anything again.</p>
      <label className="check"><input type="checkbox" checked={on} onChange={(e) => onChange(e.target.checked, agreed)} /> Make {from.modules.length === 1 ? 'it' : 'them'} part of this app</label>
      {[...new Set(from.secrets.map((s) => s.state))].map((s) => <p key={s} className={s === 'kept' ? 'muted small' : 'warn-text small'}>{PASSWORD[s]}</p>)}
      {from.confirm.length > 0 && <fieldset className="choices"><legend>The app does not keep these values. Agree to each:</legend>
        {from.changes.filter((c) => c.confirm).map((c) => (
          <label key={c.name} className="check"><input type="checkbox" checked={agreed.includes(c.name)} onChange={(e) => onChange(on, e.target.checked ? [...agreed, c.name] : agreed.filter((x) => x !== c.name))} /><span>{mark(c)}</span></label>
        ))}</fieldset>}
      {from.changes.some((c) => !c.confirm) && <details><summary>Other values that change</summary><ul className="plain-list small">{from.changes.filter((c) => !c.confirm).map((c) => <li key={c.name}>{mark(c)}</li>)}</ul></details>}
    </Card>
  )
}

const CHOICES = 4
/** A choice between things that are there: radio buttons with a line of notes under each. */
function Choices<T>({ legend, options, picked, onPick, disabled, always }: { legend: string; disabled?: boolean; always?: string; picked: (v: T) => boolean; onPick: (v: T) => void
  options: { key: string; value: T; label: ReactNode; notes: string[]; ok: boolean }[] }) {
  const name = useId()
  const [all, setAll] = useState(false)
  // the suggestions come first; a long list starts short, with what is picked always in it
  const shown = all || options.length <= CHOICES + 1 ? options : options.filter((o, i) => i < CHOICES || picked(o.value) || o.key === always)
  return (
    <fieldset className="choices" disabled={disabled}>
      <legend>{legend}</legend>
      {shown.map((o) => (
        <label key={o.key} className={picked(o.value) ? 'choice picked' : 'choice'}>
          <input type="radio" name={name} checked={picked(o.value)} disabled={!o.ok && !picked(o.value)} onChange={() => onPick(o.value)} />
          <span><span>{o.label}</span>{o.notes.length > 0 && <span className={o.ok ? 'choice-note' : 'choice-note warn-text'}>{o.notes.join('. ')}</span>}</span>
        </label>
      ))}
      {shown.length < options.length && <button type="button" className="link small" onClick={() => setAll(true)}>Show {options.length - shown.length} more</button>}
    </fieldset>
  )
}

/** Where a kind of data of the app lives: a folder that is offered, or one the person names. */
function StorageField({ name, spec, value, app, offers, onChange }: { name: string; spec: Omit<ModuleInput, 'type'>; value: unknown; app: string; offers: AppOffers['storage'][string]; onChange: (v: string) => void }) {
  const text = String(value ?? spec.default ?? '')
  const known = offers.find((o) => o.value !== '' && (text === o.value || text.startsWith(`${o.value.replace(/\/$/, '')}/`)))
  const [own, setOwn] = useState(false)
  const at = own ? '~own' : known?.value ?? (text ? '~own' : '')
  const picked = offers.find((o) => o.value === at)
  return (
    <div className="storage-field">
      <Field label={(spec.label || name) + (spec.required ? ' *' : '')} hint={spec.help}>
        <select value={at} onChange={(e) => { const v = e.target.value; setOwn(v === '~own'); if (v !== '~own') onChange(mountPath(v, app)) }}>
          {!offers.some((o) => o.value === '') && <option value="">A folder of the app on the machine's disk</option>}
          {offers.map((o) => <option key={o.value} value={o.value} disabled={!o.ok}>{o.label}</option>)}
          <option value="~own">Another folder or share</option>
        </select>
      </Field>
      {at !== '' && <input className="mono" aria-label={`${spec.label || name}: folder or share`} value={text} placeholder="/srv/data or nas:/share" onChange={(e) => onChange(e.target.value)} />}
      {picked && picked.notes.length > 0 && <span className={picked.ok ? 'field-hint' : 'field-hint warn-text'}>{picked.notes.join('. ').replace('<app>', app).replace('<question>', name)}</span>}
    </div>
  )
}

const STATUS = { ok: 'is there', create: 'will be created', update: 'will be changed', conflict: 'is taken by something else', error: 'cannot be read' } as Record<string, string>

/** Add an app (`set`: which one, or `draft`: one that was begun earlier), or change one (`id`, with `version` to move it to another version). */
export default function AppForm({ set: setId, id, version, draft: draftId }: { set?: string; id?: string; version?: string; draft?: string }) {
  const { writes, canWrite, canOn, limited } = useRole()
  const isNew = !id
  const [spec, setSpec] = useState<AppSpec | null>(null)
  const [old, setOld] = useState<AppOut | null>(null)
  const [set, setSet] = useState<AppSetDetail | null>(null)
  const [taken, setTaken] = useState<string[]>([])
  const [offers, setOffers] = useState<AppOffers | null>(null)
  const [preview, setPreview] = useState<AppPreview | null>(null)
  const [checking, setChecking] = useState(false)
  const [takeOver, setTakeOver] = useState(false)
  const [modules, setModules] = useState<{ on: boolean; agreed: string[] }>({ on: false, agreed: [] })
  const [looking, setLooking] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [dirty, setDirty] = useState(false)
  const [round, setRound] = useState(0)  // counts the looks at the machines: each brings new offers
  const touched = useRef({ id: false, address: false, machine: false, database: false })
  // a machine that is made together with the app
  const [vm, setVm] = useState<VM | null>(null)
  const [opened, setOpened] = useState<Draft | null>(null)
  const draft = useDraft('app', isNew && canWrite && spec ? { ...spec, new_machine: vm } : null, dirty, opened)
  const leave = useDirtyGuard(dirty && !(isNew && draft.state === 'saved'))
  // what the choice "a new machine" needs: only for who may make one
  const [parts, setParts] = useState<{ settings: Settings; images: ImageOut[]; baseline: Baseline | null; catalog: Module[] } | null>(null)
  useEffect(() => {
    if (!isNew || !canWrite) return
    let gone = false
    Promise.all([api.settings(), api.images().then((r) => r.images), api.baseline().then((r) => r.baseline).catch(() => null), api.modules().catch(() => [])])
      .then(([settings, images, baseline, catalog]) => { if (!gone) setParts({ settings, images, baseline, catalog }) }).catch(() => {})
    return () => { gone = true }
  }, [isNew, canWrite])

  useEffect(() => {
    let gone = false
    const start = async () => {
      if (id) {
        const a = await api.app(id)
        const s = await api.appSet(a.app.set, version ?? a.app.version)
        if (gone) return
        setOld(a); setSet(s); setSpec({ ...a.app, version: s.version, address: { ...emptyAddress(), ...a.app.address } }); setDirty(s.version !== a.app.version)
      } else {
        const d = draftId ? await api.draft(draftId) : null
        const from = d?.data as (Partial<AppSpec> & { new_machine?: VM | null }) | undefined
        // the version of the draft may be gone by now: then it goes on with the newest
        const load = () => api.appSet(from?.set ?? setId!, from?.version).catch((e) => { if (from?.version) return api.appSet(from.set!); throw e })
        const [s, all] = await Promise.all([load(), api.apps()])
        if (gone) return
        const ids = ['new', ...all.apps.map((a) => a.app.id), ...Object.keys(all.broken)]
        setTaken(ids); setSet(s)
        const fresh: AppSpec = { id: freeId(s.id, ids), name: s.name || s.id, set: s.id, version: s.version, machine: '', values: {}, needs: {}, address: emptyAddress() }
        if (from) {
          touched.current = { id: true, address: !!from.address?.name, machine: !!from.machine, database: !!from.needs?.database }
          setOpened(d); setVm(from.new_machine ?? null)
        }
        setSpec({ ...fresh, ...from && { ...Object.fromEntries(Object.entries(from).filter(([k]) => k !== 'new_machine')), version: s.version, address: { ...emptyAddress(), ...from.address } } })
      }
    }
    start().catch((e) => { if (!gone) setError((e as Error).message) })
    return () => { gone = true }
  }, [id, setId, version, draftId])

  const change = useCallback((patch: Partial<AppSpec>) => { setSpec((s) => (s ? { ...s, ...patch } : s)); setDirty(true) }, [])
  const address = (patch: Partial<AppAddress>) => { touched.current.address = true; setSpec((s) => (s ? { ...s, address: { ...s.address, ...patch } } : s)); setDirty(true) }

  // what is there that the app can use; the answer fills in what the person has not chosen
  const vmBody = vm && NAME_OK.test(vm.name) ? JSON.stringify(vm) : ''
  const ready = !!spec && (!vm || !!vmBody), machine = spec?.machine ?? '', name = spec?.address.name ?? '', setKey = spec?.set, setVersion = spec?.version
  useEffect(() => {
    if (!ready || !setKey) return
    let gone = false
    const t = window.setTimeout(() => {
      api.appOffers({ set: setKey, version: setVersion, machine: machine || undefined, name: /\.[a-z]{2,}$/i.test(name) ? name : '', ...(vmBody && { new_machine: JSON.parse(vmBody) as VM }) }).then((o) => {
        if (gone) return
        setOffers(o)
        if (!isNew) return
        setSpec((s) => {
          if (!s) return s
          const next = { ...s }, done = touched.current
          if (!next.machine && !done.machine && o.machine) next.machine = o.machine
          const db = o.needs.database
          if (db && !done.database) next.needs = { database: (db.find((d) => d.ok) ?? db[0])?.choice ?? null }
          if (next.address.name && !done.address && o.address) next.address = suggestAddress(next.address, o.address)
          return JSON.stringify(next) === JSON.stringify(s) ? s : next
        })
      }).catch((e) => { if (!gone) setError((e as Error).message) })
    }, 400)
    return () => { gone = true; window.clearTimeout(t) }
  }, [ready, setKey, setVersion, machine, name, isNew, round, vmBody])

  // what saving would mean, asked again a moment after the last change
  const body = spec && spec.machine && spec.id && (!vm || vmBody) ? JSON.stringify(vm ? { ...spec, new_machine: vm } : spec) : ''
  useEffect(() => {
    if (!body) { setPreview(null); return }
    let gone = false
    setChecking(true)
    const t = window.setTimeout(() => {
      api.previewApp(JSON.parse(body)).then((p) => { if (!gone) { setPreview(p); setError(null) } })
        .catch((e) => { if (!gone) { setPreview(null); setError((e as Error).message) } }).finally(() => { if (!gone) setChecking(false) })
    }, 600)
    return () => { gone = true; window.clearTimeout(t) }
  }, [body])

  const takes = preview?.takes_over ?? null
  useEffect(() => setModules({ on: false, agreed: [] }), [machine])  // the yes was for what that machine has
  const survey = async () => {
    setLooking(true); setError(null)
    try { await api.survey(null); setRound((r) => r + 1) } catch (e) { setError((e as Error).message) } finally { setLooking(false) }
  }
  const [store] = useOnePassword()
  const two = isNew && store?.mode === 'two'
  const [agents, setAgents] = useState(false)
  const save = async (install: boolean) => {
    if (!spec) return
    setSaving(true); setError(null)
    try {
      // before the first secret of the app is made, so that it never is in the other vault
      if (two && agents !== !!store?.sharing.owners[`_app.${spec.id}`]) await api.shareSecrets('owner', `_app.${spec.id}`, agents)
      const r = await api.saveApp(spec, isNew, takeOver, takes && { drop: takes.confirm }, vm)
      if (isNew) void draft.drop()
      leave(); setDirty(false)
      if (r.warnings.length) setFlash(r.warnings.join('\n'))
      // an update goes through the page of the app: it asks about the backup first
      if (!install) { go(`/apps/${spec.id}`); return }
      try { go(`/jobs/${(await api.startJob('app-install', spec.id, {})).id}`) } catch (e) { setFlash(`Saved, but the installation did not start: ${(e as Error).message}`); go(`/apps/${spec.id}`) }
    } catch (e) { setError((e as Error).message); setSaving(false) }
  }

  const back = <a className="muted small" href={id ? appHref(id) : '#/apps/new'}>← {id ? old?.name ?? id : 'Other app'}</a>
  if (!spec || !set) return <>{back}{error ? <ErrorBox error={error} /> : <p className="muted" role="status">Loading…</p>}</>

  const update = !!old?.running && old.running !== spec.version
  const mayInstall = writes && canOn([spec.machine])
  const conflicts = preview?.address.conflicts ?? []
  const gone = preview?.modules.filter((m) => m.state === 'remove') ?? []
  const undecided = !!takes && !(modules.on && takes.confirm.every((c) => modules.agreed.includes(c)))
  const kept = (name: string) => !!takes?.secrets.some((s) => s.state === 'kept' && s.name === name)
  const good = !!preview?.ok && !checking && (!conflicts.length || takeOver) && !undecided
  const ask = Object.entries(set.set?.ask ?? {})
  const db = offers?.needs.database, dbNow = spec.needs.database
  const sameDb = (a: unknown) => JSON.stringify(Object.entries(a ?? {}).filter(([, v]) => v).sort()) === JSON.stringify(Object.entries(dbNow ?? {}).filter(([, v]) => v).sort())
  const net = offers?.address, a = spec.address
  const unseen = isNew && offers?.machines.some((m) => !m.asked && m.kind !== 'host')
  const size = offers?.new_machine
  // the machine of the app and, when it is on the same one, of its database
  const place = (next: VM | null, name: string) => {
    touched.current.machine = true
    setVm(next)
    const at = spec.needs.database
    const follows = touched.current.database && !!vm && !!next && at?.machine === spec.machine
    if (!follows) touched.current.database = false
    change({ machine: name, needs: follows ? { database: { ...at!, machine: name } } : {} })
  }
  const NEW = '~new'
  const keep = (list: string[], v: string) => (v && !list.includes(v) ? [v, ...list] : list)
  return (
    <>
      <header className="page-head">
        <div className="app-title"><AppIcon set={set} size={22} /><div>{back}<h1>{isNew ? `Add ${set.name || set.id}` : update ? `Update ${old!.name} to ${spec.version}` : `Change ${old?.name ?? id}`}</h1><p>{set.description}</p>{isNew && <DraftNote draft={draft} />}</div></div>
        {isNew && draft.state !== 'none' && <button onClick={async () => { if (await discard(spec.name)) { await draft.drop(); leave(); go('/apps') } }}>Discard draft</button>}
      </header>
      {isNew && <LeftOut names={opened?.left_out ?? []} />}
      <ErrorBox error={error} />
      <div className="wizard">
        <div className="stack">
          <Card title="Name and place">
            <div className="form">
              <Field label="Name"><input value={spec.name} maxLength={80} onChange={(e) => {
                const text = e.target.value, slug = text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
                change({ name: text, ...(isNew && !touched.current.id ? { id: freeId(slug || spec.set, taken) } : {}) })
              }} /></Field>
              {isNew && <Field label="ID" hint={taken.includes(spec.id) ? 'An app has this ID already.' : 'Names its folder and passwords. Fixed after saving.'}>
                <input className="mono" value={spec.id} maxLength={32} aria-invalid={taken.includes(spec.id)} onChange={(e) => { touched.current.id = true; change({ id: e.target.value.toLowerCase() }) }} /></Field>}
              {two && <label className="check"><input type="checkbox" checked={agents} onChange={(e) => setAgents(e.target.checked)} /> Agents may read the secrets of this app</label>}
              {!isNew ? <p className="muted small">Runs on <strong>{spec.machine}</strong>. This cannot be changed.</p> : <>
                {offers && (offers.machines.length > 0 || canWrite) && <Choices legend="Machine" picked={(m: string) => (vm ? m === NEW : m === spec.machine)}
                  onPick={(m) => {
                    if (m !== NEW) place(null, m)
                    else if (!vm && parts) { const next = machineFor(spec.id, offers.machines.map((x) => x.machine), size, parts.settings, parts.images); place(next, next.name) }
                  }}
                  always={canWrite ? NEW : undefined}
                  options={[...offers.machines.map((m) => ({ key: m.machine, value: m.machine, ok: true,
                    label: <><strong>{m.machine}</strong> {!m.fits && <Badge tone="warn">too small</Badge>}</>,
                    notes: [m.fits && [m.docker && `Docker ${m.docker}`, m.free_gb != null && `${m.free_gb} GB free`, m.memory_free_mb != null && `${(m.memory_free_mb / 1024).toFixed(1)} GB of memory free`].filter(Boolean).join(', '), ...m.notes].filter((n): n is string => !!n) })),
                  ...(canWrite ? [{ key: NEW, value: NEW, ok: !!parts, label: <strong>A new machine</strong>, notes: [size ? `Proxer creates it. The app needs at least ${size.cores} vCPU, ${size.memory_mb / 1024} GB of memory and ${size.root_gb} GB of disk` : 'Proxer creates it'] }] : [])]} />}
                {vm && parts && <NewMachineFields vm={vm} images={parts.images} settings={parts.settings} onChange={(next) => (next.name === vm.name ? (setVm(next), setDirty(true)) : place(next, next.name))} />}
                {offers?.machines.length === 0 && !canWrite && <p>There is no machine yet that could run it.</p>}
                <div className="row gap center wrap">
                  {unseen && writes && <button type="button" disabled={looking} onClick={() => void survey()}><Icon name="search" />{looking ? 'Looking…' : 'Look at the machines'}</button>}
                </div>
                {unseen && <p className="field-hint">Reads over SSH what is there. Nothing is changed.</p>}
              </>}
            </div>
          </Card>

          {takes && preview && <TakeOver from={takes} names={Object.fromEntries(preview.modules.map((m) => [m.module, m.name]))} {...modules} onChange={(on, agreed) => setModules({ on, agreed })} />}

          {ask.length > 0 && <Card title="Settings">
            <div className="form">{ask.map(([key, q]) => {
              const value = key in spec.values ? spec.values[key] : takes?.values[key]
              const put = (v: unknown) => change({ values: { ...spec.values, [key]: v } })
              return q.type === 'storage'
                ? <StorageField key={key} name={key} spec={q} value={value} app={spec.id} offers={offers?.storage[key] ?? []} onChange={put} />
                : <InputField key={key} name={key} spec={q as ModuleInput} value={value} isSet={!!old?.secrets_set.includes(key) || !!takes?.secrets.some((s) => s.state === 'kept' && s.name.endsWith(`/${key}`))} onChange={put} />
            })}</div>
          </Card>}

          {set.set?.needs.database && <Card title="Database" actions={<DocsLink to="databaseModule" />}>
            {!isNew ? <p className="muted small">{dbNow?.use === 'bundled' || !dbNow ? 'In a container of the app.' : `On ${dbNow.machine}.`} This cannot be changed.</p>
              : db?.length ? <Choices legend="Where its data is kept" picked={sameDb} onPick={(c) => { touched.current.database = true; change({ needs: { database: c } }) }}
                options={db.map((d) => ({ key: JSON.stringify(d.choice), value: d.choice, label: d.label, notes: d.notes, ok: d.ok }))} />
                : <p className="muted small" role="status">Choose a machine first.</p>}
          </Card>}

          {net && <Card title="Address" actions={<DocsLink to="appAddress" />}>
            <div className="form">
              <Field label="DNS name" hint={a.name ? undefined : 'Without one: the address and port of the machine.'}>
                <input className="mono" value={a.name} placeholder={net.dns[0] ? `${spec.id}.${net.dns[0].zone}` : 'docs.example.com'} onChange={(e) => {
                  const n = e.target.value.trim().toLowerCase()
                  change({ address: n ? { ...a, name: n } : emptyAddress() }); if (!n) touched.current.address = false
                }} /></Field>
              {a.name && <>
                <div className="app-pair">
                  <Field label="DNS record"><select value={a.dns} onChange={(e) => address({ dns: e.target.value })}>
                    <option value="">None from Proxer</option>{keep(net.dns.map((d) => d.connection), a.dns).map((c) => <option key={c} value={c}>on {c}</option>)}</select></Field>
                  <Field label="Reverse proxy"><select value={a.proxy} onChange={(e) => address({ proxy: e.target.value, ...(e.target.value ? {} : { certificate: '', access_list: null }) })}>
                    <option value="">None</option>{keep(net.proxy.map((p) => p.connection), a.proxy).map((c) => <option key={c} value={c}>through {c}</option>)}</select></Field>
                </div>
                {a.proxy && <Field label="Certificate" hint={a.certificate ? undefined : 'Without one the connection is not encrypted (http).'}><select value={a.certificate} onChange={(e) => address({ certificate: e.target.value })}>
                  <option value="">None</option>
                  {net.certificates.filter((c) => !c.proxy || c.proxy === a.proxy).map((c) => <option key={c.certificate} value={c.certificate}>{c.name} ({c.domains.join(', ')})</option>)}
                  {a.certificate && a.certificate !== 'new' && !net.certificates.some((c) => c.certificate === a.certificate) && <option value={a.certificate}>{a.certificate}</option>}
                  {(net.new_certificate.length > 0 || a.certificate === 'new') && <option value="new">Have a new one issued (Let's Encrypt)</option>}
                </select></Field>}
                {!net.dns.length && <p className="muted small">No DNS connection covers this name: set the record yourself. <a href="#/integrations/new">Add a connection</a></p>}
                {!net.proxy.length && <p className="muted small">No proxy is connected: the port stays in the address, without a certificate. <a href="#/integrations/new">Add a connection</a></p>}
                {a.proxy && !net.certificates.some((c) => !c.proxy || c.proxy === a.proxy) && !net.new_certificate.length && <p className="muted small">No certificate covers this name. A new one needs a DNS connection that can set TXT records, such as Cloudflare or Technitium.</p>}
                {[...net.dns, ...net.proxy].filter((x) => x.error).map((x) => <p key={x.connection} className="warn-text small">{x.connection} cannot be read: {x.error}</p>)}
                <details className="more-fields"><summary>More</summary><div className="form">
                  <Field label="Record points to" hint="Empty: the proxy, or without one the machine."><input className="mono" value={a.target} onChange={(e) => address({ target: e.target.value.trim() })} /></Field>
                  {a.proxy && <Field label="Access list" hint="Its name on the proxy. Empty: open to everyone who reaches it."><input value={a.access_list ?? ''} onChange={(e) => address({ access_list: e.target.value || null })} /></Field>}
                </div></details>
              </>}
            </div>
          </Card>}
          {!net && limited && set.set?.publish && <p className="muted small">{a.name ? `Its address is ${a.name}. ` : ''}Only an administrator can give it a DNS name.</p>}
        </div>

        <aside className="wizard-side" aria-label="What will happen">
          <Card title={isNew ? 'This will be created' : 'What will happen'}>
            {!body ? <p className="muted small">Choose a machine to see what is set up on it.</p> : !preview ? <p className="muted small" role="status">{checking ? 'Checking…' : 'No preview.'}</p> : <div className={checking ? 'app-plan checking' : 'app-plan'}>
              {preview.errors.length > 0 && <ul className="plan-notes" role="alert">{preview.errors.map((e) => <li key={e} className="bad-text"><Led tone="bad" />{e}</li>)}</ul>}
              {preview.warnings.length > 0 && <ul className="plan-notes">{preview.warnings.map((e) => <li key={e} className="warn-text"><Led tone="warn" />{e}</li>)}</ul>}
              {vm && parts && <WillCreate vm={preview.new_machine ?? vm} {...parts} />}
              <dl className="app-facts">
                {preview.address.url && <><dt>Address</dt><dd className="break">{preview.address.url}</dd></>}
                {preview.address.dns && <><dt>DNS</dt><dd>record {STATUS[preview.address.dns.status] ?? preview.address.dns.status}</dd></>}
                {preview.address.proxy && <><dt>Proxy</dt><dd>host {STATUS[preview.address.proxy.status] ?? preview.address.proxy.status}</dd></>}
                <dt>Set up</dt><dd><ul className="plain-list">{preview.modules.filter((m) => m.state !== 'remove' && m.state !== 'stays').map((m) => <li key={`${m.machine}-${m.module}`}>{m.name} <span className="muted">on {m.machine}{m.state === 'present' ? ', is there' : m.from_hub ? ', from the hub' : ''}</span></li>)}</ul></dd>
                {gone.length > 0 && <><dt>Take off</dt><dd><ul className="plain-list">{gone.map((m) => <li key={m.module}>{m.name} <span className="muted">on {m.machine}</span></li>)}</ul></dd></>}
                {preview.services.length > 0 && <><dt>Containers</dt><dd><ul className="plain-list">{preview.services.map((s) => <li key={`${s.module}-${s.service}`} title={s.image}>{s.service}{s.ports.length > 0 && <span className="muted"> port {s.ports.join(', ')}</span>}{s.risks.map((r) => <span key={r} className="warn-text"> {r}</span>)}</li>)}</ul></dd></>}
                {preview.secrets.length > 0 && <><dt>Passwords</dt><dd>{preview.secrets.filter((s) => s.generate && !s.exists && !kept(s.name)).length || 'none'} generated, kept in the secret store</dd></>}
              </dl>
              <details><summary>The file apps/{spec.id}.yaml</summary><CodeBlock code={preview.file} /></details>
            </div>}
            {conflicts.length > 0 && <label className="check"><input type="checkbox" checked={takeOver} onChange={(e) => setTakeOver(e.target.checked)} /> Take over what has this address now</label>}
            <div className="app-save">
              {!update && mayInstall && <button className="primary" disabled={!good || saving} onClick={() => void save(true)}><Icon name="play" />{saving ? 'Saving…' : vm ? 'Create and install' : 'Save and install'}</button>}
              <button className={update || !mayInstall ? 'primary' : undefined} disabled={!good || saving || !mayInstall || (!isNew && !dirty)} onClick={() => void save(false)}>{update ? `Save version ${spec.version}` : 'Save only'}</button>
            </div>
            {preview?.ok && undecided && <p className="warn-text small">Agree under <em>Already on this machine</em> first, or choose another machine.</p>}
            <p className="field-hint">{update ? 'Nothing changes on the machine yet. You install the version on the next page, after a backup.' : '“Save only” changes no machine.'}</p>
          </Card>
          {set.set?.notes && <Card title="Good to know"><p className="small set-notes">{set.set.notes.replace(/`/g, '').replace(/(\S)\n(?=[^\s*-])/g, '$1 ')}</p></Card>}
        </aside>
      </div>
    </>
  )
}
