import { useEffect, useId, useState } from 'react'
import { api } from '../api'
import { DnsMachinesFields, DnsRecordFields } from '../components/DnsFields'
import DocsLink from '../components/DocsLink'
import { CommandFields, HttpFields, WaitFields } from '../components/FreeStepFields'
import { HostPicker } from '../components/HostPicker'
import { InputField } from '../components/ModuleInputs'
import { FolderFields } from '../components/NasFolder'
import { ProxyHostFields } from '../components/ProxyHostFields'
import { Badge, Card, ErrorBox, Field, FormArea, Led, ReadOnlyNote } from '../components/ui'
import { ACTION_GROUPS, CONNECTION, actionInfo, newStep } from '../jobActions'
import { JOB_TEMPLATES, jobFrom, openPoints, type JobTemplate, type Known } from '../jobTemplates'
import { AddCopy, inputOf, isStored, moduleKey, moduleLabel, pickable } from '../modules'
import { go, useDirtyGuard } from '../router'
import { useRole } from '../me'
import { useNeeds } from '../needs'
import type { AppOut, CommandOpts, DnsMachinesOpts, DnsRecordOpts, HttpOpts, ImageOut, IntegrationOut, JobDef, JobDefAction, MachineRef, Module, NasFolder, NotifyChannel, NotifyOn, PbsKeep, PipelineStep, ProxyHostOpts, Stage, WaitOpts } from '../types'
import { KeepFields } from './Backups'
import { PipelineGraph } from './JobParts'
import { KEEP_DEFAULT, copy, curlFor, describeCron, graphFromDef, when } from './jobUtils'

/** Steps that say what is wanted: they are about one connection, which has to be picked. */
const DECLARES: JobDefAction[] = ['dns-record', 'dns-machines', 'proxy-host', 'nas-share']
const SCOPED: JobDefAction[] = ['configure', 'check', 'deploy', 'apply', 'updates', 'upgrade', 'power', 'service-check', 'space-check', 'vm-backup', 'restore-test', 'command']
const MODULES: JobDefAction[] = ['configure', 'check', 'deploy']

const emptyJob = (): JobDef => ({
  id: '', name: '', description: '', enabled: true, stages: [{ name: 'configure', steps: [newStep()] }],
  triggers: { schedules: [], api: false }, notify: { channels: [] }, params: {},
})

function move<T>(list: T[], i: number, d: number): T[] {
  const j = i + d
  if (j < 0 || j >= list.length) return list
  const out = [...list]
  ;[out[i], out[j]] = [out[j], out[i]]
  return out
}

/** A name as the ID of a job: what its file may be called. */
const idFrom = (name: string) => name.toLowerCase().normalize('NFKD').replace(/[^a-z0-9.]+/g, '-').replace(/^[-.]+|[-.]+$/g, '').slice(0, 60)

export default function JobEditor({ id }: { id?: string }) {
  const [jd, setJd] = useState<JobDef | null>(id ? null : emptyJob())
  const [apps, setApps] = useState<AppOut[]>([])
  const [secretsSet, setSecretsSet] = useState<string[]>([])
  const [token, setToken] = useState<{ created: number; last_used: number | null } | null>(null)
  const [vms, setVms] = useState<MachineRef[]>([])
  const [mods, setMods] = useState<Module[]>([])
  const [images, setImages] = useState<ImageOut[]>([])
  const [connections, setConnections] = useState<IntegrationOut[]>([])
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  // the job as loaded (or the empty one): anything else is an unsaved change
  const [clean, setClean] = useState(() => JSON.stringify(jd))
  const [template, setTemplate] = useState<JobTemplate | null>(null)
  const [known, setKnown] = useState<Known>({})
  // a template is fitted to the machines, connections and jobs: it can be picked once they were read, or could not be
  const [ready, setReady] = useState(false)
  const { canWrite, role } = useRole()
  const dirty = !!jd && JSON.stringify(jd) !== clean
  const leave = useDirtyGuard(dirty && canWrite)

  useEffect(() => {
    if (id) api.jobDef(id).then((o) => { setJd(o.job); setClean(JSON.stringify(o.job)); setSecretsSet(o.secrets_set); setToken(o.token) }).catch((e) => setError(e.message))
    const learn = (k: Known) => setKnown((was) => ({ ...was, ...k }))
    const machines = api.machines().then((machines) => { setVms(machines); learn({ machines }) }).catch(() => {})
    api.modules().then(setMods).catch(() => {})
    api.apps().then((r) => setApps(r.apps)).catch(() => {})
    api.images().then((r) => setImages(r.images)).catch(() => {})
    const integrations = api.integrations().then((r) => { setConnections(r.integrations); learn({ connections: r.integrations }) }).catch(() => {})
    if (id) return
    // what a template is fitted to
    const jobs = api.jobDefs().then((r) => learn({ jobs: r.jobs })).catch(() => {})
    void Promise.all([machines, integrations, jobs]).then(() => setReady(true))
    api.settings().then((settings) => learn({ settings })).catch(() => {})
    api.certificates().then((r) => learn({ certificates: r.certificates })).catch(() => {})
  }, [id])

  if (!jd) return <ErrorBox error={error} />
  // a new job gets its ID from its name, as long as the ID is empty or still the one the name gave
  const named = (name: string) => (!id && (!jd.id || jd.id === idFrom(jd.name)) ? { name, id: idFrom(name) } : { name })
  const blocked = !!template && openPoints(template, jd, known).some((p) => p.must)
  const set = (patch: Partial<JobDef>) => setJd({ ...jd, ...patch })
  const setStage = (i: number, s: Stage) => set({ stages: jd.stages.map((x, j) => (j === i ? s : x)) })

  const start = (t: JobTemplate | null) => {
    if (dirty && !window.confirm('Start again from this? What you changed in this job is lost.')) return
    const next = t ? jobFrom(t, known) : emptyJob()
    setTemplate(t); setJd(next); setClean(JSON.stringify(next)); setError(null)
  }

  const save = async () => {
    setSaving(true); setError(null)
    try {
      const o = await api.saveJobDef({ ...jd, name: jd.name || jd.id }, !id)
      leave(); go(`/jobs/def/${o.job.id}`)
    } catch (e) { setError((e as Error).message) } finally { setSaving(false) }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <div className="muted small"><a href="#/jobs">Jobs</a> / {id ? <><a href={`#/jobs/def/${id}`}>{id}</a> / edit</> : 'new'}</div>
          <h1>{id ? `Edit ${jd.name || id}` : 'New job'}</h1>
          <p className="muted">Stages and their steps run one after the other. <DocsLink to="jobs" /></p>
        </div>
        <div className="row gap">
          <button onClick={() => go(id ? `/jobs/def/${id}` : '/jobs')}>{canWrite ? 'Cancel' : 'Back'}</button>
          {canWrite
            ? <button className="primary" disabled={saving || !jd.id || blocked} onClick={save}
                title={!jd.id ? 'Give the job a name first' : blocked ? 'Something under “Still open” has to be set before saving' : undefined}>{saving ? 'Saving…' : dirty ? 'Save & commit •' : 'Save & commit'}</button>
            : <ReadOnlyNote role={role} />}
        </div>
      </header>
      <ErrorBox error={error} />
      <FormArea readOnly={!canWrite}>
      <div className="stack">
        {!id && canWrite && <TemplateCard picked={template} ready={ready} onPick={start} />}
        {template && <OpenPoints template={template} jd={jd} known={known} onChange={setJd} />}
        <Card title="Job">
          <div className="row gap">
            <Field label="Name"><input value={jd.name} placeholder={jd.id || 'Nightly configuration'} onChange={(e) => set(named(e.target.value))} /></Field>
            <Field label="ID" hint={id ? 'The file name; cannot change' : 'Lowercase letters, digits, dots and dashes'}>
              <input value={jd.id} disabled={!!id} placeholder="nightly-config" onChange={(e) => set({ id: e.target.value.toLowerCase() })} />
            </Field>
          </div>
          <Field label="Description"><input value={jd.description} onChange={(e) => set({ description: e.target.value })} /></Field>
          <label className="check"><input type="checkbox" checked={jd.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled (schedules and the API trigger only start enabled jobs)</label>
        </Card>

        <Card title="Pipeline preview">
          <PipelineGraph stages={graphFromDef(jd)} />
        </Card>

        {jd.stages.map((stage, si) => (
          <Card key={si} title={`Stage ${si + 1}`} actions={
            <div className="row gap">
              <button className="small" disabled={si === 0} onClick={() => set({ stages: move(jd.stages, si, -1) })}>←</button>
              <button className="small" disabled={si === jd.stages.length - 1} onClick={() => set({ stages: move(jd.stages, si, 1) })}>→</button>
              <button className="small" disabled={jd.stages.length === 1} onClick={() => set({ stages: jd.stages.filter((_, j) => j !== si) })}>Remove stage</button>
            </div>
          }>
            <Field label="Stage name"><input value={stage.name} onChange={(e) => setStage(si, { ...stage, name: e.target.value })} /></Field>
            <div className="stack tight">
              {stage.steps.map((step, sj) => (
                <StepEditor key={sj} params={Object.keys(jd.params)} step={step} index={sj} count={stage.steps.length} vms={vms} mods={mods} images={images} connections={connections}
                  apps={apps} secretsSet={secretsSet}
                  onChange={(s) => setStage(si, { ...stage, steps: stage.steps.map((x, j) => (j === sj ? s : x)) })}
                  onMove={(d) => setStage(si, { ...stage, steps: move(stage.steps, sj, d) })}
                  onRemove={() => setStage(si, { ...stage, steps: stage.steps.filter((_, j) => j !== sj) })} />
              ))}
            </div>
            <button style={{ marginTop: 10 }} onClick={() => setStage(si, { ...stage, steps: [...stage.steps, newStep(stage.steps.length + 1)] })}>+ Add step</button>
          </Card>
        ))}
        <div><button onClick={() => set({ stages: [...jd.stages, { name: `stage ${jd.stages.length + 1}`, steps: [newStep()] }] })}>+ Add stage</button></div>

        <div className="split">
          <SchedulesCard jd={jd} set={set} />
          <ApiCard jd={jd} set={set} saved={!!id} token={token} setToken={setToken} />
        </div>
        <div className="split">
          <NotifyCard jd={jd} set={set} />
          <ParamsCard jd={jd} set={set} />
        </div>
      </div>
      </FormArea>
    </>
  )
}

// --- templates ----------------------------------------------------------------------------------------
function TemplateCard({ picked, ready, onPick }: { picked: JobTemplate | null; ready: boolean; onPick: (t: JobTemplate | null) => void }) {
  const options = [{ t: null, title: 'Empty job', text: 'One step, the rest is up to you.' }, ...JOB_TEMPLATES.map((t) => ({ t, title: t.title, text: t.text }))]
  return (
    <Card title="Start from">
      <fieldset className="choices job-templates" disabled={!ready}>
        <legend className="muted">Fills in the job below. Nothing is saved yet.</legend>
        {options.map((o) => (
          <label key={o.title} className={picked === o.t ? 'choice picked' : 'choice'}>
            <input type="radio" name="job-template" checked={picked === o.t} onChange={() => onPick(o.t)} />
            <span><span>{o.title}</span><span className="choice-note">{o.text}</span></span>
          </label>
        ))}
      </fieldset>
    </Card>
  )
}

/** What the job of a template still needs. */
function OpenPoints({ template, jd, known, onChange }: { template: JobTemplate; jd: JobDef; known: Known; onChange: (jd: JobDef) => void }) {
  const { features } = useNeeds()
  const points = openPoints(template, jd, { ...known, features })
  if (points.length === 0) return null
  return (
    <Card title="Still open">
      <ul className="need-list">
        {points.map((p) => (
          <li key={p.text}>
            <Led tone={p.must ? 'warn' : 'off'} label={p.must ? 'before saving' : 'good to know'} />
            <span>{p.text}</span>
            {p.href && <a className="need-go text-link" href={p.href}>{p.action}</a>}
            {p.instead && <button type="button" className="link small need-go" onClick={() => onChange(p.instead!.job)}>{p.instead.label}</button>}
          </li>
        ))}
      </ul>
    </Card>
  )
}

// --- one step ----------------------------------------------------------------------------------------
function StepEditor({ params, step, index, count, vms, mods, images, connections, apps, secretsSet, onChange, onMove, onRemove }: {
  params: string[]
  step: PipelineStep; index: number; count: number; vms: MachineRef[]; mods: Module[]; images: ImageOut[]; connections: IntegrationOut[]; apps: AppOut[]; secretsSet: string[]
  onChange: (s: PipelineStep) => void; onMove: (d: number) => void; onRemove: () => void
}) {
  const set = (patch: Partial<PipelineStep>) => onChange({ ...step, ...patch })
  const opt = (k: string, v: unknown) => set({ options: { ...step.options, [k]: v } })
  const o = step.options
  const lockedId = useId()
  const pilots = useId()
  // as the backend has it (UpgradeOptions.from_dict): only these packages means no containers, unless asked for
  const some = (v: unknown) => Array.isArray(v) && v.length > 0
  const targeted = some(o.packages) && !some(o.stacks)
  const connection = CONNECTION[step.action]
  const fitting = (a: JobDefAction) => connections.filter((i) => CONNECTION[a] && i.capabilities.includes(CONNECTION[a].capability))
  const declares = DECLARES.includes(step.action)
  const isShare = step.action === 'nas-share'
  const targetFor = (a: JobDefAction) => {
    const same = !!CONNECTION[a] && CONNECTION[a].capability === CONNECTION[step.action]?.capability
    return (same && step.target) || (DECLARES.includes(a) ? fitting(a)[0]?.id ?? null : null)
  }
  // the datasets the NAS has, to pick a folder from
  const [paths, setPaths] = useState<string[]>([])
  useEffect(() => {
    if (!isShare || !step.target) return
    let gone = false
    api.nas(step.target).then((d) => { if (!gone) setPaths((d.report?.items ?? []).filter((i) => i.kind === 'dataset' && i.type === 'filesystem' && i.path && i.status !== 'create').map((i) => i.path!)) }).catch(() => {})
    return () => { gone = true }
  }, [isShare, step.target])
  return (
    <div className="step-edit">
      <div className="row gap center between">
        <strong>Step {index + 1}</strong>
        <div className="row gap">
          <button className="small" disabled={index === 0} onClick={() => onMove(-1)}>↑</button>
          <button className="small" disabled={index === count - 1} onClick={() => onMove(1)}>↓</button>
          <button className="small" onClick={onRemove} disabled={count === 1}>Remove</button>
        </div>
      </div>
      <div className="row gap">
        <Field label="Name"><input value={step.name} onChange={(e) => set({ name: e.target.value })} /></Field>
        <Field label="Action" hint={actionInfo(step.action)?.more}>
          <select value={step.action} onChange={(e) => {
            const a = e.target.value as JobDefAction
            set({ action: a, modules: MODULES.includes(a) ? step.modules : null, options: {}, target: targetFor(a) })
          }}>
            {ACTION_GROUPS.map((g) => (
              <optgroup key={g.group} label={g.group}>{g.actions.map((a) => <option key={a.id} value={a.id}>{a.label}: {a.line}</option>)}</optgroup>
            ))}
          </select>
        </Field>
      </div>
      {SCOPED.includes(step.action) && <HostPicker scope={step.hosts} vms={vms} onChange={(hosts) => set({ hosts })} />}
      {step.action === 'dns-machines' && <HostPicker about scope={step.hosts} vms={vms} onChange={(hosts) => set({ hosts })} />}
      {['apply', 'deploy', 'power', 'vm-backup', 'restore-test'].includes(step.action) && vms.some((v) => v.kind === 'host') && (
        <p className="muted small">{step.action === 'deploy' ? 'On physical hosts this only runs the modules.' : 'Physical hosts have no VM on Proxmox: this step leaves them out.'}</p>
      )}
      {step.action === 'image-build' && (
        <Field label="Image">
          <select value={step.target ?? ''} onChange={(e) => set({ target: e.target.value || null })}>
            <option value="">every image</option>
            {images.map((i) => <option key={i.id} value={i.id}>{i.name} ({i.id})</option>)}
          </select>
        </Field>
      )}
      {connection && (
        <Field label={isShare ? 'NAS' : 'Connection'} hint="Set up under External services.">
          <select value={step.target ?? ''} onChange={(e) => set({ target: e.target.value || null, ...(!e.target.value && step.action === 'pbs-apply' && { options: {} }) })}>
            <option value="">{declares ? 'choose…' : `every enabled ${connection.word} connection`}</option>
            {fitting(step.action).map((i) => <option key={i.id} value={i.id}>{i.name || i.id} ({i.label})</option>)}
          </select>
        </Field>
      )}
      {isShare && <FolderFields folder={o as NasFolder} vms={vms} paths={paths} onChange={(f) => set({ options: { ...f } })} />}
      {step.action === 'dns-record' && <DnsRecordFields record={o as DnsRecordOpts} zone={String(connections.find((i) => i.id === step.target)?.config.zone ?? '')} vms={vms} onChange={(r) => set({ options: { ...r } })} />}
      {step.action === 'dns-machines' && <DnsMachinesFields rule={o as DnsMachinesOpts} zone={String(connections.find((i) => i.id === step.target)?.config.zone ?? '')} onChange={(r) => set({ options: { ...r } })} />}
      {step.action === 'proxy-host' && <ProxyHostFields key={step.target} conn={step.target} host={o as ProxyHostOpts} vms={vms} onChange={(h) => set({ options: { ...h } })} />}
      {step.action === 'command' && <CommandFields o={o as CommandOpts} params={params} onChange={(c) => set({ options: { ...c } })} />}
      {step.action === 'http' && <HttpFields o={o as HttpOpts} onChange={(h) => set({ options: { ...h } })} />}
      {step.action === 'wait' && <WaitFields o={o as WaitOpts} vms={vms} onChange={(w) => set({ options: { ...w } })} />}
      {step.action === 'pbs-apply' && (step.target
        ? <>
          <label className="check"><input type="checkbox" checked={!!o.keep} onChange={(e) => { const { keep: _k, ...rest } = o; set({ options: e.target.checked ? { ...rest, keep: KEEP_DEFAULT } : rest }) }} /> <span>Set here how many backups stay. Otherwise the numbers of the connection count.</span></label>
          {!!o.keep && <KeepFields value={{ ...KEEP_DEFAULT, ...(o.keep as Partial<PbsKeep>) }} onChange={(keep) => opt('keep', keep)} />}
        </>
        : <p className="muted small">Pick one connection to set here how many backups stay.</p>)}
      {step.action === 'proxy-apply' && (
        <label className="check"><input type="checkbox" checked={o.delete !== false} onChange={(e) => opt('delete', e.target.checked)} /> remove proxy hosts Proxer owns that are no longer wanted, and superseded certificate uploads</label>
      )}
      {step.action === 'space-check' && (
        <div className="stack tight">
          <Field label="Warn when used (%)" hint="A disk or storage this full fails the step">
            <input type="number" min={1} max={99} value={typeof o.max_used === 'number' ? o.max_used : ''} placeholder="85" onChange={(e) => {
              const { max_used: _m, ...rest } = o
              set({ options: e.target.value ? { ...rest, max_used: Number(e.target.value) } : rest })
            }} />
          </Field>
          <label className="check"><input type="checkbox" checked={o.storages !== false} onChange={(e) => opt('storages', e.target.checked)} /> also check the storages of Proxmox</label>
        </div>
      )}
      {step.action === 'vm-backup' && (
        <div className="row gap">
          <Field label="Storage in Proxmox" hint="Empty = the storage of the backup connection">
            <input className="mono" value={typeof o.storage === 'string' ? o.storage : ''} placeholder="pbs" onChange={(e) => {
              const { storage: _s, ...rest } = o
              set({ options: e.target.value.trim() ? { ...rest, storage: e.target.value.trim() } : rest })
            }} />
          </Field>
          <Field label="Mode" hint="Only Snapshot keeps the machine running">
            <select value={typeof o.mode === 'string' ? o.mode : 'snapshot'} onChange={(e) => opt('mode', e.target.value)}>
              <option value="snapshot">Snapshot</option><option value="suspend">Suspend</option><option value="stop">Stop</option>
            </select>
          </Field>
        </div>
      )}
      {step.action === 'restore-test' && (
        <div className="row gap wrap">
          {([['count', 'Machines per run', 'Those that have waited longest for a test. Empty = all of them', 1, 50],
            ['memory_mb', 'Memory of a copy (MB)', 'Empty = as much as the machine has', 128, 1 << 20]] as const).map(([key, label, hint, min, max]) => (
            <Field key={key} label={label} hint={hint}>
              <input type="number" min={min} max={max} value={typeof o[key] === 'number' ? o[key] : ''} onChange={(e) => {
                const rest = { ...o }
                delete rest[key]
                set({ options: e.target.value ? { ...rest, [key]: Number(e.target.value) } : rest })
              }} />
            </Field>
          ))}
        </div>
      )}
      {step.action === 'nas-apply' && (
        <label className="check"><input type="checkbox" checked={o.delete !== false} onChange={(e) => opt('delete', e.target.checked)} /> remove shares Proxer owns that are no longer wanted (their files stay)</label>
      )}
      {step.action === 'dns-apply' && (
        <label className="check"><input type="checkbox" checked={o.delete !== false} onChange={(e) => opt('delete', e.target.checked)} /> remove records Proxer created that are no longer wanted</label>
      )}
      {step.action === 'certificate' && (
        <div className="row gap">
          <Field label="Certificate ID" hint="Empty = every enabled certificate that is due">
            <input className="mono" value={step.target ?? ''} placeholder="every certificate that is due" onChange={(e) => set({ target: e.target.value.trim() || null })} />
          </Field>
          <label className="check"><input type="checkbox" checked={!!o.force} onChange={(e) => opt('force', e.target.checked)} /> renew even when not due</label>
        </div>
      )}
      {step.action === 'upgrade' && (
        <div className="stack tight">
          <div className="row gap wrap">
            {(['apt', 'docker', 'prune', 'reboot'] as const).map((k) => (
              <label key={k} className="check"><input type="checkbox" checked={o[k] === undefined ? k !== 'reboot' && !(k === 'docker' && targeted) : !!o[k]} onChange={(e) => opt(k, e.target.checked)} /> {k === 'reboot' ? 'reboot if required' : k === 'prune' ? 'prune old images' : k}</label>
            ))}
          </div>
          <div className="row gap wrap">
            <Field label="Pilot machine" hint="Goes first; the others follow one by one once it is healthy. Empty = all without a health check.">
              <input className="mono" list={pilots} value={typeof o.pilot === 'string' ? o.pilot : ''} placeholder={o.pilot === '' ? 'name a machine' : 'none'} onChange={(e) => {
                const rest = { ...o }
                delete rest.pilot
                delete rest.health_timeout
                const v = e.target.value.trim()
                set({ options: v ? { ...o, pilot: v } : rest })
              }} />
              <datalist id={pilots}>{vms.map((v) => <option key={v.name} value={v.name} />)}</datalist>
            </Field>
            {!!o.pilot && (
              <Field label="Health check (seconds)" hint="How long a machine may take until its services are up again (10 to 1800)">
                <input type="number" min={10} max={1800} value={typeof o.health_timeout === 'number' ? o.health_timeout : 120} onChange={(e) => opt('health_timeout', Number(e.target.value) || 120)} />
              </Field>
            )}
          </div>
        </div>
      )}
      {(step.action === 'apply' || step.action === 'deploy') && (
        <div className="stack tight">
          <label className="check locked"><input type="checkbox" checked={false} disabled aria-describedby={lockedId} /> allow replacing VMs whose image, storage or node changed</label>
          <label className="check locked"><input type="checkbox" checked={false} disabled aria-describedby={lockedId} /> allow destroying VMs that left the spec</label>
          <p id={lockedId} className="field-hint">Never in a job: both delete the VM and its disks. Confirm them on the <a href="#/rollout">Rollout page</a>.</p>
        </div>
      )}
      {step.action === 'drift' && (
        <label className="check"><input type="checkbox" checked={o.guests !== false} onChange={(e) => opt('guests', e.target.checked)} /> also check modules on guests with guest drift on</label>
      )}
      {step.action === 'power' && (
        <Field label="Power action">
          <select value={String(o.action ?? 'start')} onChange={(e) => opt('action', e.target.value)}>
            {['start', 'shutdown', 'stop', 'reboot', 'reset'].map((a) => <option key={a}>{a}</option>)}
          </select>
        </Field>
      )}
      {MODULES.includes(step.action) && <ModulePicker step={step} mods={mods} apps={apps} secretsSet={secretsSet} onChange={set} />}
      <label className="check small"><input type="checkbox" checked={step.continue_on_error} onChange={(e) => set({ continue_on_error: e.target.checked })} /> continue the pipeline when this step fails</label>
    </div>
  )
}

const PICKS = [
  ['all', 'Everything', 'All modules each machine has, baseline first.'],
  ['baseline', 'Only the baseline', 'What the baseline puts on each machine, not its own modules.'],
  ['own', 'Everything but the baseline', "Each machine's own modules and apps."],
  ['only', 'Certain modules', 'On the machines that have them, with the values they have there.'],
  ['app', 'One app', 'The modules of the app, on its machine.'],
  ['modules', 'Modules with values from here', 'On every matched machine, whether it lists them or not.'],
] as const

/** What of its machines a rollout step is about: `part`, `only` and `app` in its options, or `modules` of its own. */
function ModulePicker({ step, mods, apps, secretsSet, onChange }: {
  step: PipelineStep; mods: Module[]; apps: AppOut[]; secretsSet: string[]; onChange: (p: Partial<PipelineStep>) => void
}) {
  const list = step.modules
  const byId = Object.fromEntries(mods.map((m) => [m.id, m]))
  const o = step.options
  const only = Array.isArray(o.only) ? o.only.map(String) : null
  const now = list !== null ? 'modules' : o.part ? String(o.part) : only ? 'only' : o.app !== undefined ? 'app' : 'all'
  const setModules = (modules: PipelineStep['modules']) => onChange({ modules })
  const pick = (to: string) => {
    const { part: _p, only: _o, app: _a, ...rest } = o
    onChange({
      modules: to === 'modules' ? list ?? [] : null,
      options: { ...rest, ...(to === 'baseline' || to === 'own' ? { part: to } : to === 'only' ? { only: [] } : to === 'app' ? { app: apps[0]?.app.id ?? '' } : {}) },
    })
  }
  return (
    <div className="module-picker">
      <Field label="What to roll out" hint={PICKS.find(([id]) => id === now)?.[2]}>
        <select value={now} onChange={(e) => pick(e.target.value)}>
          {PICKS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
      </Field>
      {now === 'app' && (
        <Field label="App">
          <select value={String(o.app)} onChange={(e) => onChange({ options: { ...o, app: e.target.value } })}>
            {!apps.some((a) => a.app.id === o.app) && <option value={String(o.app)}>{o.app ? `${String(o.app)} (unknown)` : 'No app yet'}</option>}
            {apps.map((a) => <option key={a.app.id} value={a.app.id}>{a.name}</option>)}
          </select>
        </Field>
      )}
      {only && (
        <div className="chips">
          {only.map((id) => <button key={id} type="button" className="pill active" title="Take it out" onClick={() => onChange({ options: { ...o, only: only.filter((x) => x !== id) } })}>{byId[id]?.name ?? id} ✕</button>)}
          <select aria-label="Add a module" value="" onChange={(e) => e.target.value && onChange({ options: { ...o, only: [...only, e.target.value] } })}>
            <option value="">+ add module</option>
            {pickable(mods).filter((m) => !only.includes(m.id)).map((m) => <option key={m.id} value={m.id}>{m.name} ({m.id})</option>)}
          </select>
        </div>
      )}
      {list !== null && (
        <>
          {list.map((sel, i) => {
            const mod = byId[sel.id]
            const inputs = Object.entries(mod?.inputs ?? {})
            return (
              <div key={moduleKey(sel)} className="app selected">
                <div className="row between center">
                  <span><strong>{moduleLabel(moduleKey(sel), mod?.name)}</strong> <code>{moduleKey(sel)}</code>{!mod && <Badge tone="bad">unknown</Badge>}</span>
                  <span className="row gap">
                    <button className="small" disabled={i === 0} onClick={() => { const n = [...list]; [n[i - 1], n[i]] = [n[i], n[i - 1]]; setModules(n) }}>↑</button>
                    <button className="small" onClick={() => setModules(list.filter((_, j) => j !== i))}>Remove</button>
                  </span>
                </div>
                {inputs.length > 0 && (
                  <div className="app-vars">
                    {inputs.map(([key]) => (
                      <InputField key={key} name={key} module={sel.id} spec={inputOf(mod, sel, key)} value={sel.inputs[key]} isSet={isStored(secretsSet, sel, key)}
                        onChange={(v) => setModules(list.map((x, j) => (j === i ? { ...x, inputs: { ...x.inputs, [key]: v } } : x)))} />
                    ))}
                  </div>
                )}
                {mod?.instances && <AddCopy mod={mod} taken={list.map(moduleKey)} onAdd={(n) => setModules([...list.slice(0, i + 1), n, ...list.slice(i + 1)])} />}
              </div>
            )
          })}
          <select value="" onChange={(e) => e.target.value && setModules([...list, { id: e.target.value, inputs: {} }])}>
            <option value="">+ add module</option>
            {pickable(mods).filter((m) => !list.some((s) => s.id === m.id)).map((m) => <option key={m.id} value={m.id}>{m.name} ({m.id})</option>)}
          </select>
        </>
      )}
    </div>
  )
}

// --- triggers & notifications -------------------------------------------------------------------------
function CronRow({ cron, onChange, onRemove }: { cron: string; onChange: (v: string) => void; onRemove: () => void }) {
  const [info, setInfo] = useState<{ error: string | null; next: number[] } | null>(null)
  useEffect(() => {
    const t = window.setTimeout(() => api.cronPreview(cron).then(setInfo).catch(() => setInfo(null)), 300)
    return () => window.clearTimeout(t)
  }, [cron])
  return (
    <div className="cron-row">
      <div className="row gap center">
        <input className="mono" value={cron} onChange={(e) => onChange(e.target.value)} />
        <button className="small" onClick={onRemove}>Remove</button>
      </div>
      <div className="small">
        {info?.error ? <span className="bad-text">{info.error}</span> : <>
          {describeCron(cron) !== cron && <strong>{describeCron(cron)}</strong>}
          {info && <span className="muted"> · next: {info.next.map((t) => when(t)).join(' · ')}</span>}
        </>}
      </div>
    </div>
  )
}

type CardProps = { jd: JobDef; set: (p: Partial<JobDef>) => void }

function SchedulesCard({ jd, set }: CardProps) {
  const s = jd.triggers.schedules
  const put = (list: string[]) => set({ triggers: { ...jd.triggers, schedules: list } })
  return (
    <Card title="Schedules" actions={<button className="small" onClick={() => put([...s, '0 3 * * *'])}>+ Add</button>}>
      {s.length === 0 && <p className="muted small">No schedule: the job runs when you start it (or via the API).</p>}
      {s.map((c, i) => <CronRow key={i} cron={c} onChange={(v) => put(s.map((x, j) => (j === i ? v : x)))} onRemove={() => put(s.filter((_, j) => j !== i))} />)}
      <p className="muted small">minute hour day month weekday, or @hourly, @daily, @weekly, @monthly. <DocsLink to="schedules" /></p>
    </Card>
  )
}

function ApiCard({ jd, set, saved, token, setToken }: CardProps & { saved: boolean; token: { created: number; last_used: number | null } | null; setToken: (t: { created: number; last_used: number | null } | null) => void }) {
  const [shown, setShown] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const rotate = async () => {
    setError(null)
    try { const r = await api.rotateJobToken(jd.id); setShown(r.token); setToken({ created: r.created, last_used: null }) } catch (e) { setError((e as Error).message) }
  }
  const revoke = async () => {
    try { await api.revokeJobToken(jd.id); setToken(null); setShown(null) } catch (e) { setError((e as Error).message) }
  }
  const example = curlFor(jd.id || '<id>', shown ?? '<token>', Object.keys(jd.params).length ? Object.fromEntries(Object.entries(jd.params).map(([k, p]) => [k, p.default ?? ''])) : undefined)
  return (
    <Card title="API trigger">
      <ErrorBox error={error} />
      <label className="check"><input type="checkbox" checked={jd.triggers.api} onChange={(e) => set({ triggers: { ...jd.triggers, api: e.target.checked } })} /> Allow starting this job with its trigger token (no login needed)</label>
      {jd.triggers.api && (
        <div className="stack tight" style={{ marginTop: 10 }}>
          {!saved ? <p className="muted small">Save the job first, then create its token here.</p> : (
            <>
              <div className="row gap center">
                <span className="small">{token ? <>Token created {when(token.created)}{token.last_used ? `, last used ${when(token.last_used)}` : ', never used'}</> : 'No token yet.'}</span>
                <button className="small" onClick={rotate}>{token ? 'Rotate' : 'Create token'}</button>
                {token && <button className="small" onClick={revoke}>Revoke</button>}
              </div>
              {shown && <div className="warn small">Copy the token now; it is not shown again: <code className="break">{shown}</code></div>}
            </>
          )}
          <pre className="code small">{example}</pre>
          <div><button className="small" onClick={async () => { setCopied(await copy(example)); window.setTimeout(() => setCopied(false), 1500) }}>{copied ? 'Copied ✓' : 'Copy curl'}</button></div>
          <p className="muted small">Other ways to start it: <DocsLink to="jobTrigger" /></p>
        </div>
      )}
    </Card>
  )
}

const ON: NotifyOn[] = ['failure', 'success', 'always']

function NotifyOnChecks({ on, onChange }: { on: NotifyOn[]; onChange: (on: NotifyOn[]) => void }) {
  return ON.map((k) => (
    <label key={k} className="check"><input type="checkbox" checked={on.includes(k)} onChange={(e) => onChange(ON.filter((x) => (x === k ? e.target.checked : on.includes(x))))} /> {k}</label>
  ))
}

/** Which channels tell about a run of this job: those it names, and those that hear of every run by their events. */
export function NotifyCard({ jd, set }: CardProps) {
  const picked = jd.notify.channels
  const [channels, setChannels] = useState<NotifyChannel[]>([])
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.settings().then((s) => setChannels(s.notifications)).catch((e) => setError((e as Error).message)) }, [])
  const putChannel = (channel: string, on: NotifyOn[] | null) =>
    set({ notify: { ...jd.notify, channels: on === null ? picked.filter((c) => c.channel !== channel) : picked.some((c) => c.channel === channel) ? picked.map((c) => (c.channel === channel ? { ...c, on } : c)) : [...picked, { channel, on }] } })
  const names = [...channels.map((c) => c.name), ...picked.map((c) => c.channel).filter((n) => !channels.some((c) => c.name === n))]
  return (
    <Card title="Notifications">
      <ErrorBox error={error} />
      <p className="muted small">Which <a href="#/notifications">channels</a> are told when a run of this job ends.</p>
      {names.length === 0 && !error && <p className="muted small">There is no channel yet. Add one under <a href="#/notifications">Notifications</a>.</p>}
      {names.map((n) => {
        const c = picked.find((x) => x.channel === n)
        const events = channels.find((x) => x.name === n)?.events
        const anyway = [events?.includes('run_failed') && 'failed', events?.includes('run_succeeded') && 'successful'].filter(Boolean)
        return (
          <div key={n} className="row gap center wrap">
            <label className="check"><input type="checkbox" checked={!!c} onChange={(e) => putChannel(n, e.target.checked ? ['failure'] : null)} /> <strong>{n}</strong></label>
            {c && <NotifyOnChecks on={c.on} onChange={(on) => putChannel(n, on)} />}
            {anyway.length > 0 && <span className="muted small">hears of {anyway.join(' and ')} runs of every job anyway</span>}
            {channels.length > 0 && !events && <span className="bad-text small">no longer in the settings</span>}
          </div>
        )
      })}
    </Card>
  )
}

function ParamsCard({ jd, set }: CardProps) {
  const entries = Object.entries(jd.params)
  const [newName, setNewName] = useState('')
  const put = (params: JobDef['params']) => set({ params })
  return (
    <Card title="Parameters">
      <p className="muted small">Values a run can set, used as <code>{'${name}'}</code> in module inputs and options. <DocsLink to="jobParameters" /></p>
      {entries.map(([k, p]) => (
        <div key={k} className="row gap center">
          <code>{k}</code>
          <Field label="Default"><input value={String(p.default ?? '')} onChange={(e) => put({ ...jd.params, [k]: { ...p, default: e.target.value } })} /></Field>
          <Field label="Description"><input value={p.description} onChange={(e) => put({ ...jd.params, [k]: { ...p, description: e.target.value } })} /></Field>
          <button className="small" onClick={() => { const n = { ...jd.params }; delete n[k]; put(n) }}>Remove</button>
        </div>
      ))}
      <div className="row gap center">
        <input aria-label="Name of the new parameter" placeholder="name, e.g. version" value={newName} onChange={(e) => setNewName(e.target.value.toLowerCase())} />
        <button className="small" disabled={!/^[a-z_][a-z0-9_]*$/.test(newName) || newName in jd.params} onClick={() => { put({ ...jd.params, [newName]: { description: '', default: '' } }); setNewName('') }}>+ Add</button>
      </div>
    </Card>
  )
}
