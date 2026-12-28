import { useEffect, useRef, useState } from 'react'
import { ask } from '../components/Confirm'
import MachineOverview from '../components/MachineOverview'
import GlideTabs from '../components/GlideTabs'
import { ServiceLogin, UsersEditor } from '../components/UsersEditor'
import { api } from '../api'
import { Card, CodeBlock, ErrorBox, Field, FormArea, ListInput, ReadOnlyNote, Led } from '../components/ui'
import { useRole } from '../me'
import { savedLabel, useLastSave } from '../saveState'
import { SaveNote } from '../components/SaveNote'
import RenameMachine from '../components/RenameMachine'
import StateLine, { NextStep } from '../components/StateLine'
import { machineState, useStates } from '../states'
import UsageCard from '../components/UsageCard'
import { usageQuestion } from '../usage'
import { addModuleDraft } from '../machines'
import { go, replaceAddress, setFlash, useDirtyGuard } from '../router'
import { emptyHost, type Baseline, type Host, type HostOut, type HostSupport, type Module } from '../types'
import HostAnalysis from './HostAnalysis'
import HostConnectionPanel from './HostConnection'
import ModuleSelector from './ModuleSelector'

const BASELINE_NOTE = 'Off by default on a host: the baseline would change how the machine is set up (SSH settings, automatic updates). Run a check first.'

/** #/hosts/new and #/hosts/<name>: the spec of a physical host, its connection, and the applications found on it. */
export default function HostEditor({ name, addModule, modulesFirst }: { name?: string; addModule?: string; modulesFirst?: boolean }) {
  const isNew = !name
  const [host, setHost] = useState<Host | null>(isNew ? emptyHost() : null)
  const [out, setOut] = useState<HostOut | null>(null)
  const [clean, setClean] = useState(() => JSON.stringify(host))
  const [catalog, setCatalog] = useState<Module[]>([])
  const [catalogRead, setCatalogRead] = useState(false)  // an empty catalog is an answer too
  const [baseline, setBaseline] = useState<Baseline | null>(null)
  const [support, setSupport] = useState<HostSupport | null>(null)
  const [tab, setTab] = useState<'overview' | 'general' | 'modules'>(modulesFirst ? 'modules' : name ? 'overview' : 'general')
  const [preview, setPreview] = useState<Record<string, string>>({})
  const [previewFile, setPreviewFile] = useState(0)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const lastSave = useLastSave()
  const [renaming, setRenaming] = useState(false)
  const states = useStates(), own = name ? machineState(states, name) : undefined
  const { can, canWrite: canRename, limited, role } = useRole()
  const canWrite = can(name)
  const dirty = !!host && JSON.stringify(host) !== clean
  const leave = useDirtyGuard(dirty && canWrite)

  const take = (o: HostOut) => { setOut(o); setHost(o.host); setClean(JSON.stringify(o.host)) }
  useEffect(() => {
    api.modules().then((c) => { setCatalog(c); setCatalogRead(true) }).catch((e) => setError(e.message))
    api.baseline().then((r) => setBaseline(r.baseline)).catch(() => {})
    api.hosts().then((r) => setSupport(r.support)).catch(() => {})
    if (name) api.host(name).then(take).catch((e) => setError(e.message))
  }, [name])

  // Live preview of the spec file and the module steps, debounced. The API needs an address to accept it.
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => {
    if (!host?.address) return
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => {
      api.previewHost({ ...host, name: host.name || 'new-host' }).then(setPreview).catch(() => {})
    }, 300)
    return () => window.clearTimeout(timer.current)
  }, [host])

  // Came from a module ("Add to a machine…"): its box is ticked in the draft and the modules are shown. Saving is the person's.
  // `ticked`: the module this was done for, so another one asked for on the open page is ticked too. The note about a
  // ticked module goes with the tick: unticked or saved, it has nothing to say any more.
  const ticked = useRef<string | null>(null)
  const [tickedNote, setTickedNote] = useState<{ text: string; module?: string } | null>(null)
  useEffect(() => {
    if (!addModule || ticked.current === addModule || !out || !host || isNew || !catalogRead) return
    ticked.current = addModule
    // the address is the machine's own again: a reload does not tick a second time
    replaceAddress(`/hosts/${encodeURIComponent(out.host.name)}`)
    const draft = addModuleDraft(addModule, catalog, host.modules, out.modules_effective ?? [])
    if (draft.show) setTab('modules')
    if (!draft.tick) { setTickedNote({ text: draft.note }); return }
    setSaved(false)
    setHost((h) => (h ? { ...h, modules: [...h.modules, { id: addModule, inputs: {} }] } : h))
    const label = catalog.find((m) => m.id === addModule)?.name
    setTickedNote({ text: `${label} is ticked below. Fill in its values, then save; “Roll out software” installs it.`, module: addModule })
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- the draft is read once per module asked for, not on every edit
  }, [out, addModule, catalog, catalogRead])

  if (!host) return <><ErrorBox error={error} />{!error && <p className="muted">Loading…</p>}</>

  const set = (patch: Partial<Host>) => { setSaved(false); setHost((h) => (h ? { ...h, ...patch } : h)) }
  const save = async () => {
    setSaving(true); setError(null)
    try {
      const o = isNew ? await api.createHost(host) : await api.saveHost(host)
      take(o); setSaved(true); setTickedNote((n) => (n?.module ? null : n))
      if (isNew) { leave(); go(`/hosts/${o.host.name}`) }
    } catch (e) { setError((e as Error).message) } finally { setSaving(false) }
  }
  const remove = async () => {
    if (!name || !await ask(`Remove ${name} from the inventory?\n\nIts spec file, stored module secrets and check results are deleted. The machine is not touched. Proxer’s login stays on it until you run “sudo bash bootstrap.sh --remove” there. Download the bootstrap package first if you no longer have it.${await usageQuestion('machine', name)}`, { action: 'Remove', danger: true })) return
    try {
      const r = await api.deleteHost(name)
      setFlash(`${name} was removed. ${r.note ?? ''}`)
      leave(); go('/machines')
    } catch (e) { setError((e as Error).message) }
  }
  const was = out?.host
  const moved = !!was && out!.connection.connected && (was.address !== host.address || was.ssh_port !== host.ssh_port || was.user !== host.user)
  const files = Object.keys(preview)
  const connection = <HostConnectionPanel out={out} dirty={dirty} support={support} onChange={setOut} />

  return (
    <>
      <header className="page-head">
        <div>
          <a className="muted small" href="#/machines">← Machines</a>
          <div className="title-row"><h1>{isNew ? 'New host' : name}</h1>{own && <span className="page-facts" role="status"><StateLine s={own} /></span>}</div>
        </div>
        <div className="row gap wrap">
          {own && !dirty && own.state !== 'no_access' && own.state !== 'new' && <NextStep s={own} />}
          {name && canRename && <button disabled={dirty} title={dirty ? 'Save or drop your changes first' : 'Another name, everywhere at once'} onClick={() => setRenaming(true)}>Rename…</button>}
          {can(name, 'delete') && !isNew && <button className="danger" title="Remove the host from the inventory. The machine itself is not touched." onClick={remove}>Remove</button>}
          {canWrite
            ? (tab !== 'overview' || dirty) && <button className={isNew || dirty ? 'primary' : undefined} disabled={saving || !host.name || !host.address} onClick={save}>{saving ? 'Saving…' : dirty ? 'Save & commit •' : saved ? savedLabel(lastSave?.pending) : 'Save & commit'}</button>
            : <ReadOnlyNote role={role} />}
          {saved && !dirty && !saving && <SaveNote />}
        </div>
      </header>
      <ErrorBox error={error} />
      {tickedNote && (!tickedNote.module || host.modules.some((m) => m.id === tickedNote.module)) && <p className="status-line" role="status"><Led tone="busy" />{tickedNote.text}</p>}
      {renaming && name && <RenameMachine name={name} kind="host" onClose={() => setRenaming(false)} />}
      {limited && canWrite && <p className="muted small">You can change the description and the software. The rest needs access to every machine.</p>}
      {moved && <div className="warn" role="status">After saving, runs leave {name} alone until a new connection check has worked.</div>}
      {out?.module_warnings.map((w) => <div key={w} className="warn small">{w}</div>)}
      <div className="stack">
        {!isNew && connection}
        <GlideTabs active={tab} onSelect={setTab} tabs={[...(isNew ? [] : [{ id: 'overview' as const, label: 'Overview' }]), { id: 'general', label: 'General' },
          { id: 'modules', label: <>Modules{host.modules.length ? <span className="tab-count">{host.modules.length}</span> : null}</> }]} />
        {tab === 'overview' && out ? <MachineOverview name={out.host.name} kind="host" modules={out.modules_effective ?? []} users={out.host.users ?? []} user={out.host.user} baseline={baseline}
          onModules={() => setTab('modules')} onUsers={() => setTab('general')} /> : <div className="split">
          <Card>
            <FormArea readOnly={!canWrite}>
              {tab === 'general' && (
                <div className="form">
                  <Field label="Name" hint={isNew ? 'The name in Proxer. The machine keeps its own host name.' : canRename ? 'To change it, use “Rename…” above.' : undefined}>
                    <input value={host.name} disabled={!isNew} placeholder="pi-kitchen" onChange={(e) => set({ name: e.target.value.toLowerCase() })} />
                  </Field>
                  <Field label="Description"><input value={host.description} onChange={(e) => set({ description: e.target.value })} /></Field>
                  <Field label="Address" hint="IP address or DNS name, without port. It should not change.">
                    <input className="mono" value={host.address} placeholder="192.168.1.60" onChange={(e) => set({ address: e.target.value.trim() })} />
                  </Field>
                  <Field label="SSH port">
                    <input type="number" className="narrow" min={1} max={65535} value={host.ssh_port || ''} onChange={(e) => set({ ssh_port: Number(e.target.value) })} onBlur={() => { if (!host.ssh_port) set({ ssh_port: 22 }) }} />
                  </Field>
                  <Field label="Tags" hint="Comma separated. Jobs can pick machines by tag.">
                    <ListInput value={host.tags} onChange={(tags) => set({ tags })} />
                  </Field>
                  <Field label="Further DNS names" hint="Comma separated. Needs an IP address above and a DNS connection.">
                    <ListInput className="mono" value={host.dns_names} placeholder="dns, print.lab.example" onChange={(dns_names) => set({ dns_names })} />
                  </Field>
                  <label className="check"><input type="checkbox" checked={host.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled: runs on all machines include this host</label>
                  <label className="check"><input type="checkbox" checked={host.guest_drift} onChange={(e) => set({ guest_drift: e.target.checked })} /> Check the modules on this host during drift checks</label>
                  <h2 className="form-section">Users</h2>
                  <UsersEditor value={host.users} onChange={(users) => set({ users })} baseline={host.baseline ? baseline : null} name={host.name} />
                  <h2 className="form-section">Proxer’s login</h2>
                  <ServiceLogin name={isNew ? null : host.name} user={host.user} />
                </div>
              )}
              {tab === 'modules' && (
                <ModuleSelector name={host.name} modules={host.modules} getsBaseline={host.baseline} baseline={baseline} catalog={catalog}
                  secretsSet={out?.secrets_set ?? []} note={BASELINE_NOTE} saved={canWrite ? out?.host.modules : undefined} dirty={dirty} fromApps={out?.modules_effective} onError={setError} onChange={set} />
              )}
            </FormArea>
          </Card>
          <Card title="Preview" actions={<span className="muted small">live: spec file, module steps</span>}>
            {!host.address ? <p className="muted small">Enter an address to see the file Proxer will write.</p> : <>
              <div className="tabs">
                {files.map((f, i) => <button key={f} className={previewFile === i ? 'tab active' : 'tab'} onClick={() => setPreviewFile(i)}>{f.split('/').pop()}</button>)}
              </div>
              <CodeBlock code={preview[files[previewFile]] ?? ''} />
            </>}
          </Card>
        </div>}
        {isNew && connection}
        {!isNew && out && tab !== 'overview' && <UsageCard kind="machine" id={out.host.name} refresh={out} />}
        {!isNew && out && tab === 'overview' && <HostAnalysis name={out.host.name} connected={out.connection.connected} saved={out.host.modules.map((m) => m.id)} dirty={dirty}
          // an imported stack is a new module of the workspace: the module list needs it too
          onImported={(o) => { take(o); api.modules().then(setCatalog).catch(() => {}) }} />}
      </div>
    </>
  )
}
